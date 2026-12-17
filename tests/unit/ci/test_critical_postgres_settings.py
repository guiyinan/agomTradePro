"""An explicit test database identity is required before guarded PG cleanup."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from django.core.exceptions import ImproperlyConfigured

SETTINGS_PATH = Path(__file__).resolve().parents[3] / "core/settings/critical_postgres_test.py"
WORKFLOW_PATH = Path(__file__).resolve().parents[3] / ".github/workflows/nightly-tests.yml"


def _load_settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str | None,
    engine: str = "django.db.backends.postgresql",
    source: str = "critical_source",
) -> dict[str, Any]:
    """Execute the real adapter with an isolated inherited settings module."""
    inherited = ModuleType("core.settings.development")
    vars(inherited)["DATABASES"] = {"default": {"ENGINE": engine, "NAME": source}}
    monkeypatch.setitem(sys.modules, inherited.__name__, inherited)
    if name is None:
        monkeypatch.delenv("AGOM_CRITICAL_TEST_DB_NAME", raising=False)
    else:
        monkeypatch.setenv("AGOM_CRITICAL_TEST_DB_NAME", name)
    return runpy.run_path(
        str(SETTINGS_PATH), run_name="core.settings._critical_postgres_test_probe"
    )


def test_explicit_postgres_test_identity_keeps_source_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The adapter identifies the disposable test target without switching NAME."""
    monkeypatch.delenv("AGOM_CRITICAL_USE_MIGRATED_TEMPLATE", raising=False)
    values = _load_settings(monkeypatch, name="test_critical_source")

    assert values["DATABASES"]["default"] == {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "critical_source",
        "TEST": {"NAME": "test_critical_source"},
    }


def test_migrated_template_only_seeds_a_distinct_disposable_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGOM_CRITICAL_USE_MIGRATED_TEMPLATE", "1")
    template = "agomtradepro_critical_migrated_template"
    database = _load_settings(monkeypatch, name="test_critical_source")["DATABASES"]["default"]
    assert database["NAME"] == "critical_source"
    assert database["TEST"] == {"NAME": "test_critical_source", "TEMPLATE": template}
    with pytest.raises(ImproperlyConfigured, match="template must differ"):
        _load_settings(monkeypatch, name=template)
    with pytest.raises(ImproperlyConfigured, match="template must differ"):
        _load_settings(monkeypatch, name="test_critical_source", source=template)


@pytest.mark.parametrize("name", [None, "", " ", " test_critical_source", "test_critical_source "])
def test_missing_or_ambiguous_test_name_fails_before_database_use(
    monkeypatch: pytest.MonkeyPatch,
    name: str | None,
) -> None:
    """A test name is never inferred from a missing or whitespace input."""
    with pytest.raises(ImproperlyConfigured, match="must name the isolated"):
        _load_settings(monkeypatch, name=name)


def test_test_database_cannot_equal_source_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicitly repeated source identity remains a configuration error."""
    with pytest.raises(ImproperlyConfigured, match="must differ from the source"):
        _load_settings(monkeypatch, name="critical_source")


def test_non_postgres_engine_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guarded PostgreSQL job cannot silently run with SQLite settings."""
    with pytest.raises(ImproperlyConfigured, match="require PostgreSQL"):
        _load_settings(
            monkeypatch,
            name="test_critical_source",
            engine="django.db.backends.sqlite3",
        )


def test_critical_step_binds_the_precreated_database() -> None:
    """The guarded test identity matches the clone created by the same job."""
    workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["critical-postgres"]["steps"]
    prepare = next(
        step
        for step in steps
        if step.get("name") == "Prepare pre-migrated PostgreSQL test database"
    )
    critical = next(
        step for step in steps if step.get("name") == "Run PostgreSQL critical reliability tests"
    )
    assert critical["env"]["DJANGO_SETTINGS_MODULE"] == "core.settings.critical_postgres_test"
    test_name = critical["env"]["AGOM_CRITICAL_TEST_DB_NAME"]
    assert test_name == "test_agomtradepro_critical"
    assert f"CREATE DATABASE {test_name} TEMPLATE " in prepare["run"]

    for step_name, expected_name in (
        ("Run PostgreSQL migration integrity tests", test_name),
        (
            "Run full-registry transaction cleanup regressions on PostgreSQL",
            "test_agomtradepro_critical_aud05_flush",
        ),
        (
            "Run current-data contract manifest on PostgreSQL",
            "test_agomtradepro_critical_aud05",
        ),
        (
            "Run Celery task contract manifest on PostgreSQL",
            "test_agomtradepro_critical_celery",
        ),
        (
            "Run backfill coverage and retention control-plane evidence on PostgreSQL",
            test_name,
        ),
        ("Run PostgreSQL retention and Qlib admission concurrency evidence", test_name),
    ):
        step = next(step for step in steps if step.get("name") == step_name)
        assert step["env"]["DJANGO_SETTINGS_MODULE"] == ("core.settings.critical_postgres_test")
        assert step["env"]["AGOM_CRITICAL_TEST_DB_NAME"] == expected_name
        if "aud05" in expected_name:
            assert step["env"]["AGOM_AUD05_PG_CONCURRENCY_EVIDENCE"] == "1"
            assert step["env"]["AGOM_CRITICAL_USE_MIGRATED_TEMPLATE"] == "1"
            assert "--create-db" in step["run"]

    names = [step.get("name") for step in steps]
    freeze = names.index("Freeze the migrated schema before seeding the CI catalog")
    assert names.index("Apply full migration graph to empty PostgreSQL database") < freeze
    assert freeze < names.index("Initialize and verify runtime Data Center catalog")
    for suite in (
        "Run financial numeric catalog native PostgreSQL contracts",
        "Run C2 financial availability PostgreSQL contracts",
        "Run native financial source and capture evidence",
        "Run native calendar PostgreSQL safety and browser journeys",
        "Run Celery task contract manifest on PostgreSQL",
    ):
        step = steps[names.index(suite)]
        assert freeze < names.index(suite)
        assert step["env"]["AGOM_CRITICAL_USE_MIGRATED_TEMPLATE"] == "1"
        assert "--no-migrations" not in step["run"]
    assert (
        "CREATE DATABASE agomtradepro_critical_migrated_template TEMPLATE agomtradepro_critical ALLOW_CONNECTIONS false"
        in steps[freeze]["run"]
    )

    celery = next(
        step
        for step in steps
        if step.get("name") == "Run Celery task contract manifest on PostgreSQL"
    )
    assert celery["env"]["REDIS_URL"] == "redis://127.0.0.1:6379/11"
    assert "--no-migrations" not in celery["run"]

    browser_install_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Install Python browser runtime for current-data contracts"
    )
    current_data_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Run current-data contract manifest on PostgreSQL"
    )
    cleanup_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Run full-registry transaction cleanup regressions on PostgreSQL"
    )
    assert browser_install_index < cleanup_index < current_data_index
    assert (
        steps[browser_install_index]["run"].strip()
        == "python -m playwright install --with-deps chromium"
    )

    cleanup = next(
        step
        for step in steps
        if step.get("name") == "Run full-registry transaction cleanup regressions on PostgreSQL"
    )
    cleanup_run = cleanup["run"]
    assert cleanup["timeout-minutes"] == "10"
    assert cleanup["env"]["PYTHONFAULTHANDLER"] == "1"
    assert "-o faulthandler_timeout=0" in cleanup_run
    assert "--timeout=300" in cleanup_run
    assert "--timeout-method=thread" in cleanup_run
    assert "--create-db --reuse-db --maxfail=1" in cleanup_run
    assert "authority-generation-flush.xml" in cleanup_run
    cleanup_test_files = tuple(
        line.strip().removesuffix("\\").strip()
        for line in cleanup_run.splitlines()
        if line.strip().startswith("tests/")
    )
    assert cleanup_test_files == (
        "tests/component/data_center/test_audited_price_sync_transaction.py",
        "tests/component/data_center/test_audited_macro_sync_transaction.py",
        "tests/component/config_center/test_aud05_atomic_activation.py",
        "tests/component/data_center/test_audited_quote_sync_transaction.py",
        "tests/component/data_center/test_current_publication_staging.py",
        "tests/component/data_center/test_financial_source_time_audit_claim.py",
    )


def test_nightly_component_step_keeps_full_suite_and_fixed_two_worker_contract() -> None:
    """The component suite parallelizes within its original bounded nightly step."""
    workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["nightly-component"]["steps"]
    component = next(step for step in steps if step.get("name") == "Run Component Tests")
    run = component["run"]

    assert component["timeout-minutes"] == "60"
    assert "python -m pytest tests/component/ -vv -ra" in run
    assert "-n 2" in run
    assert "--dist=load" in run
    assert "--max-worker-restart=0" in run
    assert "-p no:cacheprovider" in run
    assert "-o faulthandler_timeout=0" in run
    assert "--timeout=300" in run
    assert "--timeout-method=thread" in run
    assert "--durations=20" in run
    assert "--cov" in run
    assert "--cov-config=.coveragerc" in run
    assert "--cov-append" in run
    assert "--cov-report=" in run.split()
    assert "--junitxml=reports/quality/nightly-component.xml" in run
    assert "--no-migrations" not in run
    assert "--dist=loadfile" not in run


def test_financial_postgres_contracts_run_on_the_native_nightly_job() -> None:
    """SQLite's explicit nodeid selection delegates the native financial suites to PostgreSQL."""
    workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    sqlite = {step.get("name"): step for step in workflow["jobs"]["sqlite-contracts"]["steps"]}
    native = {step.get("name"): step for step in workflow["jobs"]["critical-postgres"]["steps"]}
    sqlite_manifest = sqlite["Run registered current-data contract nodeids"]["run"].split()
    native_suite = native["Run C2 financial availability PostgreSQL contracts"]["run"].split()
    delegated = {
        arg.removeprefix("--pytest-arg=--deselect=")
        for arg in sqlite_manifest
        if arg.startswith("--pytest-arg=--deselect=")
    }
    assert delegated == {
        "tests/component/data_center/test_financial_numeric_origin_snapshot_pg.py",
        "tests/component/data_center/test_financial_v3_current_uow_postgres.py",
        "tests/component/data_center/test_financial_v3_e1_repository_postgres.py",
        "tests/component/data_center/test_financial_native_capacity_postgres.py",
    }
    assert delegated.issubset(native_suite)
    native_manifest = native["Run current-data contract manifest on PostgreSQL"]["run"]
    assert "scripts/run_current_data_contract_tests.py" in native_manifest
    assert "--deselect" not in native_manifest


def test_native_publication_contracts_bind_the_empty_database_and_latency_case() -> None:
    """Enforce native execution and run the latency assertion once without tracer overhead."""
    workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = {step.get("name"): step for step in workflow["jobs"]["critical-postgres"]["steps"]}
    step = steps["Run native financial publication and snapshot contracts"]
    assert step["env"]["AGOM_EVID06_POSTGRES_TEST"] == "1"
    run = step["run"]
    assert "CREATE DATABASE agom_release_rehearsal_ci TEMPLATE template0" in run
    assert (
        'AGOM_EVID06_POSTGRES_TEST_DATABASE_URL="${DATABASE_URL%/*}/agom_release_rehearsal_ci"'
        in run
    )
    assert 'python -m pytest "$latency_case" "${args[@]}" --no-cov' in run
    assert '"--deselect=$latency_case" --cov --cov-config=.coveragerc --cov-append' in run
    assert 'case.find("skipped")' in run


def test_nightly_api_migrations_keep_bounded_xdist_and_junit_contract() -> None:
    """API/migration parallelism stays inside its current budget and quality artifact."""
    workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["nightly-api-migrations"]["steps"]
    api_migrations = next(
        step for step in steps if step.get("name") == "Run API And Migration Tests"
    )
    run = api_migrations["run"]

    assert api_migrations["timeout-minutes"] == "35"
    pytest_django = run.find("-p django")
    api_plugin = run.find("-p tests.support.api_migrations_xdist")
    assert pytest_django >= 0 and api_plugin > pytest_django
    assert "-p pytest_django.plugin" not in run
    assert "tests/api/ tests/migrations/ -v -ra" in run
    assert "-n 2" in run
    assert "--dist=load" in run
    assert "--max-worker-restart=0" in run
    assert "-p no:cacheprovider" in run
    assert api_migrations["env"]["PYTHONFAULTHANDLER"] == "1"
    assert "-o faulthandler_timeout=0" in run
    assert "--timeout=300" in run
    assert "--timeout-method=thread" in run
    assert "--durations=20" in run
    assert "--cov" in run
    assert "--cov-config=.coveragerc" in run
    assert "--cov-append" in run
    assert "--cov-report=" in run.split()
    assert "--junitxml=reports/quality/nightly-api-migrations.xml" in run
    assert "--no-migrations" not in run
    assert "--dist=loadfile" not in run

    quality_upload = next(
        step
        for step in workflow["jobs"]["nightly"]["steps"]
        if step.get("name") == "Upload Quality Report"
    )
    assert quality_upload["with"]["path"] == "reports/quality/"
    shard_upload = next(
        step for step in steps if step.get("name") == "Upload shard measurements for this run"
    )
    assert "reports/quality/nightly-api-migrations.xml" in shard_upload["with"]["path"].splitlines()
    shard_download = next(
        step
        for step in workflow["jobs"]["nightly"]["steps"]
        if step.get("name") == "Download api-migrations shard measurements from this run"
    )
    assert shard_download["with"]["path"] == "reports/quality"


def test_data02_closure_step_uses_an_isolated_loopback_database_and_required_junit() -> None:
    """DATA-02 PostgreSQL evidence runs without the migrated critical database."""
    workflow = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["critical-postgres"]["steps"]
    step = next(
        step
        for step in steps
        if step.get("name") == "Run DATA-02 closure evidence on isolated PostgreSQL"
    )
    prepare_index = next(
        index
        for index, candidate in enumerate(steps)
        if candidate.get("name") == "Prepare pre-migrated PostgreSQL test database"
    )
    data02_index = steps.index(step)
    critical_index = next(
        index
        for index, candidate in enumerate(steps)
        if candidate.get("name") == "Run PostgreSQL critical reliability tests"
    )
    run = step["run"]

    assert step["timeout-minutes"] == "10"
    assert prepare_index < data02_index < critical_index
    assert step["env"]["DJANGO_SETTINGS_MODULE"] == "core.settings.critical_postgres_test"
    assert step["env"]["AGOM_CRITICAL_TEST_DB_NAME"] == "test_agomtradepro_critical"
    assert step["env"]["AGOM_DATA02_POSTGRES_TEST"] == "1"
    assert step["env"]["AGOM_DATA02_SCALE_TEST"] == "1"
    assert "127.0.0.1:5432/agomtradepro_critical" in run
    assert "CREATE DATABASE data02_closure_test TEMPLATE template0 OWNER agomtradepro" in run
    assert '"${DATABASE_URL%/*}/data02_closure_test"' in run
    assert "tests/component/data_center/test_data02_postgres_closure.py" in run
    assert "--timeout=300" in run
    assert "--timeout-method=thread" in run
    assert "--junitxml=reports/quality/postgres/data02-closure.xml" in run
    assert "required_tests" in run
    assert "data_center.core_current_publication_rebuild" in run
    assert '("skipped", "failure", "error")' in run
    assert "--create-db" not in run
    assert "--reuse-db" not in run
    assert "--no-migrations" not in run

    quality_upload = next(
        candidate
        for candidate in steps
        if candidate.get("name") == "Upload PostgreSQL backup and restore evidence"
    )
    assert "reports/quality/postgres/" in quality_upload["with"]["path"]


def test_owner_live_server_files_execute_on_isolated_postgres_with_junit() -> None:
    """Route the browser journeys to one isolated native job and require their receipts."""
    jobs = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["jobs"]
    main = next(s for s in jobs["nightly-suites"]["steps"] if s.get("id") == "integration")
    steps = {s.get("name"): s for s in jobs["critical-postgres"]["steps"]}
    browser = steps["Run owner order and fee browser journeys on PostgreSQL"]
    assert browser["env"]["DJANGO_SETTINGS_MODULE"] == "core.settings.critical_postgres_test"
    assert browser["env"]["AGOM_CRITICAL_TEST_DB_NAME"] == "test_simulated_owner_browser"
    assert (
        "python -m playwright install"
        in steps["Install Python browser runtime for current-data contracts"]["run"]
    )
    assert list(steps).index("Install Python browser runtime for current-data contracts") < list(
        steps
    ).index("Run owner order and fee browser journeys on PostgreSQL")
    for module in (
        "test_fee_correction_confirmation_browser",
        "test_owner_order_matching_browser",
        "test_owner_order_operations_browser",
    ):
        path = f"tests/integration/simulated_trading/{module}.py"
        assert "--ignore=" + path in main["run"]
        assert path in browser["run"].split()
    assert "reports/quality/postgres/owner-browser.xml" in browser["run"]
    assert "('skipped', 'error', 'failure')" in browser["run"]


def test_owner_provenance_contracts_use_an_isolated_native_database() -> None:
    """Check the ownership ledger database and the receipt consumed by the coverage gate."""
    jobs = yaml.load(WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["jobs"]
    steps = {item.get("name"): item for item in jobs["critical-postgres"]["steps"]}
    selected = steps["Exercise native account ownership and provenance ledgers"]
    assert selected["env"]["AGOM_EVID06_POSTGRES_TEST"] == "1"
    assert "CREATE DATABASE evid06_authority_test TEMPLATE template0" in selected["run"]
    assert '"${DATABASE_URL%/*}/evid06_authority_test"' in selected["run"]
    assert "--cov-append" in selected["run"]
    assert "--junitxml=reports/quality/postgres/owner-provenance.xml" in selected["run"]
    gate = steps["Verify PostgreSQL coverage input"]["run"]
    assert "owner-provenance.xml" in gate
    assert "financial-publication-snapshots.xml" in gate
    assert "publication-activation-latency.xml" in gate
