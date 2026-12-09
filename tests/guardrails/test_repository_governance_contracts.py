"""Repository-level contracts for documentation inventory and generated artifacts."""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_agents_routes_app_inventory_to_machine_governance_source() -> None:
    """Keep AGENTS as a route to the machine baseline, not a second inventory."""

    agents_text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    baseline = json.loads(
        (REPO_ROOT / "governance" / "governance_baseline.json").read_text(encoding="utf-8")
    )

    assert "governance/governance_baseline.json" in agents_text
    assert baseline["module_shape_minimums"]
    assert "├── apps/" not in agents_text
    assert "├── shared/" not in agents_text
    assert "Market Data 模块" not in agents_text


def test_sqlite_test_databases_are_not_written_to_repository_root() -> None:
    """Keep per-process test databases in the operating-system temp directory."""

    settings_text = (REPO_ROOT / "core" / "settings" / "development_sqlite.py").read_text(
        encoding="utf-8"
    )
    assert "tempfile.gettempdir()" in settings_text
    assert "os.path.join(BASE_DIR, f'test_db_" not in settings_text


def test_generated_workspace_artifacts_are_ignored_and_cleanable() -> None:
    """Require durable ignore rules and an explicit cleanup command."""

    generated_paths = [
        "test_db_123.sqlite3",
        "artifacts/nested/run.log",
        "tmp/generated-result.json",
        "nested/crash.stackdump",
    ]
    source_paths = ["apps/account/application/use_case.py", "docs/GIT_WORKFLOW.md"]
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin", "-z"],
        cwd=REPO_ROOT,
        input="\0".join([*generated_paths, *source_paths]) + "\0",
        text=True,
        capture_output=True,
        check=True,
    )
    assert set(result.stdout.rstrip("\0").split("\0")) == set(generated_paths)
    assert (REPO_ROOT / "scripts" / "clean-workspace-artifacts.ps1").is_file()


def test_mypy_debt_is_precisely_governed_without_broad_ignores() -> None:
    """Keep legacy errors explicit and enforce their per-file, per-code ceiling in CI."""

    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        overrides = tomllib.load(handle)["tool"]["mypy"]["overrides"]
    ignored_modules = {
        module
        for override in overrides
        if override.get("ignore_errors") is True
        for module in override["module"]
    }

    assert ignored_modules == set()

    error_baseline = json.loads(
        (REPO_ROOT / "governance" / "mypy_error_baseline.json").read_text(encoding="utf-8")
    )["modules"]
    assert all(path.endswith(".py") for path in error_baseline)
    assert all(
        error_counts
        and all(isinstance(count, int) and count > 0 for count in error_counts.values())
        for error_counts in error_baseline.values()
    )
    assert "apps/task_monitor/application/interface_services.py" not in error_baseline

    workflow_text = (REPO_ROOT / ".github" / "workflows" / "ci-fast-feedback.yml").read_text(
        encoding="utf-8"
    )
    assert "python scripts/check_mypy_regression.py" in workflow_text
    assert "python scripts/check_mypy_debt_ceiling.py" in workflow_text
    assert '--reference-ref "${{ needs.detect-tests.outputs.base-ref }}"' in workflow_text

    full_baseline = json.loads(
        (REPO_ROOT / "governance" / "mypy_debt_baseline.json").read_text(encoding="utf-8")
    )
    assert full_baseline["scope"] == {
        "targets": ["apps", "core", "shared"],
        "exclude": r"(^|[\\/])(tests|migrations)([\\/]|$)",
        "follow_imports": "skip",
    }
    governed_error_count = sum(
        sum(error_counts.values()) for error_counts in full_baseline["modules"].values()
    )
    assert full_baseline["summary"]["errors"] == governed_error_count
    assert full_baseline["summary"]["files_with_errors"] == len(full_baseline["modules"])

    nightly_text = (REPO_ROOT / ".github" / "workflows" / "nightly-tests.yml").read_text(
        encoding="utf-8"
    )
    assert "python scripts/check_mypy_debt_ceiling.py" in nightly_text


def test_fast_feedback_installs_node_playwright_browser() -> None:
    """Keep Node browser tests runnable on a clean GitHub Actions runner."""

    workflow_text = (REPO_ROOT / ".github" / "workflows" / "ci-fast-feedback.yml").read_text(
        encoding="utf-8"
    )
    verify_step = workflow_text.split("- name: Verify TUI Runtime bundles", maxsplit=1)[1].split(
        "- name:", maxsplit=1
    )[0]

    install_position = verify_step.index("npx playwright install chromium")
    assert "npx playwright install --with-deps chromium" not in verify_step
    test_position = verify_step.index("npm run test:tui-js")
    assert install_position < test_position


def test_postgres_current_data_contracts_run_with_migration_seed_evidence() -> None:
    """Recreate a migrated PostgreSQL test DB and preserve it for later evidence steps."""

    workflow_text = (REPO_ROOT / ".github" / "workflows" / "nightly-tests.yml").read_text(
        encoding="utf-8"
    )
    current_data_step = workflow_text.split(
        "- name: Run current-data contract manifest on PostgreSQL", maxsplit=1
    )[1].split("- name:", maxsplit=1)[0]

    assert "python scripts/run_current_data_contract_tests.py" in current_data_step
    assert "--pytest-arg=--create-db" in current_data_step
    assert "--pytest-arg=--reuse-db" in current_data_step
    assert "--pytest-arg=--no-migrations" not in current_data_step


def test_fast_feedback_matrix_has_slow_candidate_headroom() -> None:
    """Keep the Python matrix from expiring after its tests have already passed."""

    workflow = yaml.load(
        (REPO_ROOT / ".github/workflows/ci-fast-feedback.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )

    assert workflow["jobs"]["fast-feedback"]["timeout-minutes"] == "75"


def test_fast_feedback_production_check_has_postgres_configuration() -> None:
    """Keep production checks aligned with the mandatory PostgreSQL policy."""

    workflow_text = (REPO_ROOT / ".github" / "workflows" / "ci-fast-feedback.yml").read_text(
        encoding="utf-8"
    )
    production_step = workflow_text.split("- name: Production static sanity check", maxsplit=1)[1]

    assert "DJANGO_SETTINGS_MODULE: core.settings.production" in production_step
    assert "DATABASE_URL: postgresql://" in production_step


def test_fast_feedback_manual_cumulative_scope_requires_a_valid_ancestor_sha() -> None:
    """Allow exact candidate reruns across several commits without accepting arbitrary refs."""

    workflow_text = (REPO_ROOT / ".github" / "workflows" / "ci-fast-feedback.yml").read_text(
        encoding="utf-8"
    )

    assert "base_ref:" in workflow_text
    assert "Optional full ancestor SHA for cumulative candidate validation" in workflow_text
    assert "REQUESTED_BASE: ${{ inputs.base_ref }}" in workflow_text
    assert 'REQUESTED_BASE="${{ inputs.base_ref }}"' not in workflow_text
    assert '[[ ! "${REQUESTED_BASE}" =~ ^[0-9a-f]{40}$ ]]' in workflow_text
    assert 'git cat-file -e "${REQUESTED_BASE}^{commit}"' in workflow_text
    assert 'git merge-base --is-ancestor "${REQUESTED_BASE}" "${HEAD_REF}"' in workflow_text


def test_required_workflows_emit_checks_for_docs_only_changes() -> None:
    """Required checks must exist even when a candidate changes only documentation."""

    for workflow_name in ("ci-fast-feedback.yml", "architecture-layer-guard.yml"):
        workflow_text = (REPO_ROOT / ".github" / "workflows" / workflow_name).read_text(
            encoding="utf-8"
        )
        assert "paths-ignore:" not in workflow_text
        assert "${{ github.event_name }}-${{ github.ref }}" in workflow_text


def test_prose_fast_path_preserves_governance_and_full_release_validation() -> None:
    """Only runtime suites may be omitted; release callers must force them back on."""

    workflow = yaml.load(
        (REPO_ROOT / ".github/workflows/ci-fast-feedback.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    jobs = workflow["jobs"]
    condition = "needs.detect-tests.outputs.runtime-required == 'true'"
    for key in ("fast-tdd", "fast-feedback"):
        assert jobs[key]["needs"] == "detect-tests"
        assert jobs[key]["if"] == condition
    quality = jobs["incremental-quality"]
    assert "if" not in quality
    for step in quality["steps"]:
        if step.get("name") == "Enforce full-production mypy debt ceiling":
            assert step["if"] == condition
        elif "inventory" in step.get("name", ""):
            assert "if" not in step
    scope = next(
        step for step in jobs["detect-tests"]["steps"] if step.get("id") == "runtime-scope"
    )
    assert "set -euo pipefail" in scope["run"]
    assert "--profile runtime-inputs" in scope["run"]
    assert '"$EVENT_NAME" != "push" && "$EVENT_NAME" != "pull_request"' in scope["run"]
    assert '"$FULL_VALIDATION" == "true"' in scope["run"]
    assert workflow["on"]["workflow_call"]["inputs"]["full_validation"]["default"] == "true"
    rc = yaml.load(
        (REPO_ROOT / ".github/workflows/rc-gate.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert rc["jobs"]["fast"]["with"]["full_validation"] == "true"
