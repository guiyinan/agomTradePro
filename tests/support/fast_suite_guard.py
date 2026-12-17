"""Pytest plugin that prevents database-bound tests from entering the fast suite."""

from __future__ import annotations

from collections.abc import Iterable
from inspect import signature
from pathlib import Path

import pytest

from scripts.run_fast_tests import fast_files_digest, load_fast_files

FORBIDDEN_FIXTURES = frozenset(
    {
        "admin_client",
        "admin_user",
        "authenticated_client",
        "async_client",
        "client",
        "db",
        "django_assert_num_queries",
        "django_db_blocker",
        "django_db_reset_sequences",
        "django_user_model",
        "live_server",
        "transactional_db",
    }
)


def pytest_addoption(parser: pytest.Parser) -> None:
    """Expose the runner's pinned file list to each xdist worker."""
    parser.addoption("--fast-inventory", type=Path)
    parser.addoption("--fast-inventory-digest")


def pytest_configure(config: pytest.Config) -> None:
    """Install directory selection only for a manifest-driven invocation."""
    inventory = config.getoption("fast_inventory")
    digest = config.getoption("fast_inventory_digest")
    if inventory is None and digest is None:
        return
    if inventory is None or digest is None:
        raise pytest.UsageError("Fast inventory and digest must be supplied together")
    files = load_fast_files(inventory)
    if fast_files_digest(files) != digest:
        raise pytest.UsageError("Fast inventory changed after launching pytest")
    config.pluginmanager.register(_FastSelection(config.rootpath, files))


class _FastSelection:
    """Traverse each selected directory once, then verify actual collected files."""

    def __init__(self, root: Path, files: list[str]) -> None:
        self.expected = {root / name for name in files}
        if len(self.expected) != len(files):
            raise pytest.UsageError("Duplicate fast inventory paths")
        self.paths = self.expected | {parent for path in self.expected for parent in path.parents}

    def pytest_ignore_collect(self, collection_path: Path) -> bool | None:
        """Leave normal pytest and conftest rules in place for selected paths."""
        return None if collection_path in self.paths else True

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        """Fail before execution if discovery lost or added any test file."""
        actual = {item.path for item in items}
        if actual != self.expected:
            missing = sorted(str(p) for p in self.expected - actual)
            extra = sorted(str(p) for p in actual - self.expected)
            raise pytest.UsageError(f"Fast inventory mismatch: missing={missing}, extra={extra}")


def pytest_collection_modifyitems(items: Iterable[pytest.Item]) -> None:
    """Reject database markers and fixtures before pytest-django creates a database."""
    violations: list[str] = []
    for item in items:
        test_callable = getattr(item, "obj", None)
        fixture_names = (
            set(signature(test_callable).parameters) if callable(test_callable) else set()
        )
        forbidden = sorted(fixture_names & FORBIDDEN_FIXTURES)
        has_django_db = item.get_closest_marker("django_db") is not None
        if forbidden or has_django_db:
            details = []
            if forbidden:
                details.append(f"fixtures={','.join(forbidden)}")
            if has_django_db:
                details.append("marker=django_db")
            violations.append(f"{item.nodeid} ({'; '.join(details)})")
    if violations:
        formatted = "\n".join(f"- {violation}" for violation in violations)
        raise pytest.UsageError(f"Fast suite contains database-bound tests:\n{formatted}")
