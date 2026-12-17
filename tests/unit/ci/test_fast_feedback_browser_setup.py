"""Selected component browsers need their Python runtime before pytest starts."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import yaml

from scripts.run_fast_tests import build_pytest_command


def test_python_chromium_is_installed_before_any_runtime_pytest_step() -> None:
    """Account component journeys run even when the TUI change flag is false."""
    path = Path(__file__).resolve().parents[3] / ".github/workflows/ci-fast-feedback.yml"
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    for job in workflow["jobs"].values():
        if any("playwright install" in step.get("run", "") for step in job["steps"]):
            assert job["runs-on"] == "ubuntu-24.04"
    steps = workflow["jobs"]["fast-feedback"]["steps"]
    browser_index, browser_step = next(
        (index, step)
        for index, step in enumerate(steps)
        if "python -m playwright install chromium" in step.get("run", "")
    )
    pytest_indexes = [index for index, step in enumerate(steps) if "pytest" in step.get("run", "")]
    assert pytest_indexes
    assert browser_index < min(pytest_indexes)
    assert "if" not in browser_step


def test_targeted_pytest_uses_bounded_xdist_without_changing_selection() -> None:
    """Runtime targets keep the same selector under bounded xdist workers."""
    path = Path(__file__).resolve().parents[3] / ".github/workflows/ci-fast-feedback.yml"
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["fast-feedback"]
    assert job["timeout-minutes"] == "75"
    targeted_step = next(
        step for step in job["steps"] if step.get("name") == "Run targeted pytest suite"
    )
    run = targeted_step["run"]
    assert "python -m pytest -p django" in run
    assert all(not line.lstrip().startswith("pytest -p django") for line in run.splitlines())
    assert "-p tests.support.api_migrations_xdist" in run
    assert "-n 2 --dist=load --max-worker-restart=0" in run
    assert "-p no:cacheprovider" in run
    assert "--durations=15" in run
    assert "${{ needs.detect-tests.outputs.test-paths }}" in run
    assert run.count("${{ needs.detect-tests.outputs.test-paths }}") == 1
    assert "--junitxml" not in run
    assert "--nomigrations" not in run
    assert "--no-migrations" not in run
    assert run.count("python -m pytest") == 1
    assert " -m " not in run.replace("python -m pytest", "")
    assert " -k " not in run

    selector_step = next(
        step
        for step in workflow["jobs"]["detect-tests"]["steps"]
        if step.get("name") == "Select pytest targets"
    )
    assert "--profile logic_guardrails" in selector_step["run"]


def test_no_database_suite_uses_two_workers_and_keeps_full_inventory_budget() -> None:
    """The no-database run uses the full governed inventory within its fixed budget."""
    root = Path(__file__).resolve().parents[3]
    workflow = yaml.load(
        (root / ".github/workflows/ci-fast-feedback.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    step = next(
        item
        for item in workflow["jobs"]["fast-tdd"]["steps"]
        if item.get("name") == "Run fast suite without creating a test database"
    )
    assert step["run"] == (
        "python scripts/run_fast_tests.py -- -n 2 --dist=load "
        "--max-worker-restart=0 -p no:cacheprovider"
    )
    assert "--confcutdir" not in step["run"]
    assert " -k " not in step["run"]
    assert " -m " not in step["run"]
    assert "--inventory" not in step["run"]
    assert "--list" not in step["run"]

    inventory = json.loads(
        (root / "governance/test_tier_inventory.json").read_text(encoding="utf-8")
    )
    fast_files = inventory["fast_files"]
    assert fast_files
    assert len(fast_files) == inventory["counts"]["fast"]
    assert len(set(fast_files)) == len(fast_files)
    baseline = json.loads(
        (root / "governance/testing_quality_baseline.json").read_text(encoding="utf-8")
    )
    assert baseline["fast_suite"]["maximum_seconds"] == 120

    runner_source = (root / "scripts/run_fast_tests.py").read_text(encoding="utf-8")
    assert (
        'DEFAULT_INVENTORY = REPO_ROOT / "governance" / "test_tier_inventory.json"' in runner_source
    )
    assert (
        'DEFAULT_BASELINE = REPO_ROOT / "governance" / "testing_quality_baseline.json"'
        in runner_source
    )
    assert "files = load_fast_files(args.inventory)" in runner_source
    assert "*files" in runner_source


def test_fast_suite_collects_only_the_pinned_inventory_once(tmp_path: Path) -> None:
    """Run real pytest collection, including stale inventory and database rejection."""
    root = Path(__file__).resolve().parents[3]
    unit = tmp_path / "tests" / "unit"
    nested = unit / "nested"
    nested.mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (unit / "test_other.py").write_text("raise AssertionError('not selected')", encoding="utf-8")
    selected = nested / "test_selected.py"
    selected.write_text("def test_read(): pass\n", encoding="utf-8")
    files = ["tests/unit/nested/test_selected.py"]
    inventory = tmp_path / "inventory.json"

    def collect(*, stale: bool = False) -> subprocess.CompletedProcess[str]:
        inventory.write_text(json.dumps({"fast_files": files}), encoding="utf-8")
        command = build_pytest_command(files, ["--collect-only"], inventory=inventory)
        assert "tests/unit" in command and files[0] not in command
        if stale:
            inventory.write_text(json.dumps({"fast_files": files[:-1]}), encoding="utf-8")
        return subprocess.run(
            command,
            cwd=tmp_path,
            env={
                **os.environ,
                "PYTHONPATH": str(root),
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                "PYTEST_ADDOPTS": "",
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )

    result = collect()
    assert result.returncode == 0, result.stdout
    assert result.stdout.count("::test_read") == 1
    files.append("tests/unit/test_missing.py")
    result = collect()
    assert result.returncode != 0 and "test_missing.py" in result.stdout
    result = collect(stale=True)
    assert result.returncode != 0 and "inventory changed" in result.stdout
    files.pop()
    other = unit / "test_other.py"
    other.write_text("def test_extra(): pass\n", encoding="utf-8")
    # Explicit paths under a selected directory can be deduplicated by pytest.
    # Force a second file into collection through a higher-priority plugin.
    plugin = unit / "conftest.py"
    plugin.write_text(
        "import pytest\n\n"
        "@pytest.hookimpl(tryfirst=True)\n"
        "def pytest_ignore_collect(collection_path):\n"
        "    if collection_path.name == 'test_other.py':\n"
        "        return False\n",
        encoding="utf-8",
    )
    result = collect()
    assert result.returncode != 0, result.stdout
    assert "Fast inventory mismatch" in result.stdout and "test_other.py" in result.stdout
    plugin.unlink()
    selected.write_text("def test_read(db): pass\n", encoding="utf-8")
    result = collect()
    assert result.returncode != 0 and "fixtures=db" in result.stdout
