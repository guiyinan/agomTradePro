"""Selected component browsers need their Python runtime before pytest starts."""

from __future__ import annotations

import json
from pathlib import Path

import yaml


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
