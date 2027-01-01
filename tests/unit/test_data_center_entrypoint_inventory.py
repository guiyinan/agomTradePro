"""Tests for the deterministic Data Center entrypoint inventory."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

from scripts.check_data_center_legacy_entrypoints import _script_imports

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "data_center_entrypoint_inventory.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("data_center_entrypoint_inventory", SCRIPT)
    if spec is None or spec.loader is None:
        raise AssertionError("Data Center entrypoint inventory script cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def inventory_payload() -> tuple[ModuleType, dict[str, object]]:
    """Build the repository-wide AST inventory once for this test module."""

    inventory = _load_script()
    return inventory, inventory.build_inventory()


def test_inventory_covers_every_governed_invocation_category(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    inventory, payload = inventory_payload

    assert inventory.validate_inventory(payload) == []
    assert set(payload["counts"]["by_category"]) == (
        inventory.REQUIRED_CATEGORIES - inventory.OPTIONAL_EMPTY_CATEGORIES
    )
    assert payload["counts"]["by_category"].get("system_settings_compatibility", 0) == 0
    assert set(payload["counts"]["by_status"]) == {
        "active_public",
        "adjacent_operational",
        "compatibility",
        "retired_blocked",
        "candidate-review",
    }


def test_inventory_preserves_unreviewed_discovery_and_evidence(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    _inventory, first = inventory_payload

    ids = [entry["id"] for entry in first["entries"]]
    assert len(ids) == len(set(ids))
    assert all(entry["evidence"] for entry in first["entries"])
    assert all(
        entry["target"]
        for entry in first["entries"]
        if entry["category"]
        in {
            "beat_schedule",
            "celery_dispatch_edge",
            "celery_task",
            "dynamic_import_edge",
            "management_command_edge",
            "operational_dispatch_edge",
            "scheduler_writer",
            "workflow_step",
        }
    )


def test_semantic_entrypoint_identities_ignore_lines_and_workflow_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whitespace and workflow display labels must not churn governance identity."""

    inventory = _load_script()
    _write_source(
        tmp_path,
        "apps/data_center/management/commands/verify_canonical_schema.py",
        "class Command:\n    pass\n",
    )
    workflow = ".github/workflows/check.yml"
    script = "scripts/check.py"
    _write_source(
        tmp_path,
        workflow,
        "steps:\n  - name: Prepare database\n    run: python manage.py migrate\n",
    )
    _write_source(tmp_path, script, "run = 'manage.py verify_canonical_schema'\n")
    monkeypatch.setattr(inventory, "ROOT", tmp_path)

    before = inventory._stabilize_semantic_identities(
        inventory._discover_workflow_steps() + inventory._discover_orchestration_entries()
    )
    _write_source(
        tmp_path,
        workflow,
        "\n\nsteps:\n  - name: Apply schema with a clearer label\n"
        "    run: python manage.py migrate\n",
    )
    _write_source(
        tmp_path,
        script,
        "# unrelated source movement\n\nrun = 'manage.py verify_canonical_schema'\n",
    )
    after = inventory._stabilize_semantic_identities(
        inventory._discover_workflow_steps() + inventory._discover_orchestration_entries()
    )

    assert before == after
    assert all(not str(entry["locator"]).startswith("line:") for entry in after)


def test_semantic_entrypoint_identities_change_for_real_dispatch_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing the governed operation must still change generated identity."""

    inventory = _load_script()
    workflow = ".github/workflows/check.yml"
    _write_source(
        tmp_path,
        workflow,
        "steps:\n  - name: Database operation\n    run: python manage.py migrate\n",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    before = inventory._stabilize_semantic_identities(inventory._discover_workflow_steps())

    _write_source(
        tmp_path,
        workflow,
        "steps:\n  - name: Database operation\n" "    run: python manage.py backup_database\n",
    )
    after = inventory._stabilize_semantic_identities(inventory._discover_workflow_steps())

    assert [entry["id"] for entry in before] != [entry["id"] for entry in after]
    assert before[0]["target"] == "django:migrate"
    assert after[0]["target"] == "django:backup_database"


def test_duplicate_semantic_entrypoints_use_stable_occurrences() -> None:
    """Repeated equivalent operations remain unique without source positions."""

    inventory = _load_script()
    entries = [
        inventory._entry(
            category="workflow_step",
            path=".github/workflows/check.yml",
            symbol=label,
            locator=f"line:{line}",
            target="django:migrate",
            status="active_public",
            evidence="test evidence",
        )
        for label, line in (("First label", 10), ("Second label", 80))
    ]

    stabilized = inventory._stabilize_semantic_identities(entries)

    assert [entry["symbol"] for entry in stabilized] == ["django:migrate"] * 2
    assert [entry["locator"] for entry in stabilized] == [
        "semantic:django:migrate:occurrence:1",
        "semantic:django:migrate:occurrence:2",
    ]
    assert len({entry["id"] for entry in stabilized}) == 2


def test_data_center_script_imports_remain_candidate_review_after_registration(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Script import review remains separate from explicit operational ownership."""

    _inventory, payload = inventory_payload

    candidate_script_entries = [
        entry
        for entry in payload["entries"]
        if entry["status"] == "candidate-review" and entry["category"] == "script"
    ]
    assert [entry["path"] for entry in candidate_script_entries] == [
        "scripts/build_first_financial_batch_report.py",
        "scripts/build_release_rehearsal_manifest.py",
        "scripts/calendar_gateway_task.py",
        "scripts/decode_research_nav_primary.py",
        "scripts/prepare_financial_hundred_scope.py",
        "scripts/prepare_s6_candidate_source_snapshot.py",
        "scripts/read_personal_market.py",
        "scripts/reconcile_financial_issuer_holds.py",
        "scripts/reconcile_financial_source_dates.py",
        "scripts/refresh_s6_isolated_market_graph.py",
        "scripts/reopen_financial_followup_filings.py",
        "scripts/reopen_financial_market_filings.py",
        "scripts/reopen_research_nav.py",
        "scripts/replay_ref05_public_evidence.py",
        "scripts/review_financial_hundred_dates.py",
        "scripts/review_financial_issuer_documents.py",
        "scripts/review_personal_etf_close.py",
        "scripts/review_personal_financial.py",
        "scripts/review_personal_l1.py",
        "scripts/review_personal_listing_audit.py",
        "scripts/review_personal_listing_binding.py",
        "scripts/review_personal_listing_transport.py",
        "scripts/review_personal_quote.py",
        "scripts/review_personal_valuation.py",
        "scripts/review_personal_window.py",
        "scripts/run_cal03_snapshot_walk_forward.py",
        "scripts/run_cal03_synthetic_walk_forward.py",
        "scripts/run_calendar_gateway.py",
        "scripts/s6_isolated_market_graph_receipt.py",
        "scripts/screen_financial_expansion.py",
        "scripts/validate_release_rehearsal.py",
    ]
    for path in (
        "scripts/decode_research_nav_primary.py",
        "scripts/read_personal_market.py",
        "scripts/reopen_research_nav.py",
        "scripts/review_personal_listing_audit.py",
        "scripts/review_personal_listing_binding.py",
        "scripts/review_personal_listing_transport.py",
    ):
        assert not _script_imports(ROOT / path)
        assert not any(
            entry["path"] == path and entry["category"] == "operational_script"
            for entry in payload["entries"]
        )
    for path in (
        "scripts/calendar_gateway_task.py",
        "scripts/prepare_financial_hundred_scope.py",
        "scripts/reconcile_financial_issuer_holds.py",
        "scripts/reconcile_financial_source_dates.py",
        "scripts/reopen_financial_followup_filings.py",
        "scripts/reopen_financial_market_filings.py",
        "scripts/review_financial_hundred_dates.py",
        "scripts/review_financial_issuer_documents.py",
        "scripts/run_calendar_gateway.py",
        "scripts/screen_financial_expansion.py",
    ):
        assert [
            entry["status"]
            for entry in payload["entries"]
            if entry["path"] == path and entry["category"] == "operational_script"
        ] == ["active_public"]
    for path in (
        "scripts/build_first_financial_batch_report.py",
        "scripts/build_release_rehearsal_manifest.py",
        "scripts/prepare_s6_candidate_source_snapshot.py",
        "scripts/refresh_s6_isolated_market_graph.py",
        "scripts/s6_isolated_market_graph_receipt.py",
        "scripts/validate_release_rehearsal.py",
    ):
        assert any(
            entry["path"] == path
            and entry["category"] == "operational_script"
            and entry["status"] == "active_public"
            for entry in payload["entries"]
        )
    assert sorted(
        entry["path"]
        for entry in payload["entries"]
        if entry["category"] == "operational_script"
        and entry["path"]
        in {
            "scripts/build_first_financial_batch_report.py",
            "scripts/build_release_rehearsal_manifest.py",
            "scripts/prepare_s6_candidate_source_snapshot.py",
            "scripts/refresh_s6_isolated_market_graph.py",
            "scripts/s6_isolated_market_graph_receipt.py",
            "scripts/validate_release_rehearsal.py",
        }
    ) == [
        "scripts/build_first_financial_batch_report.py",
        "scripts/build_release_rehearsal_manifest.py",
        "scripts/prepare_s6_candidate_source_snapshot.py",
        "scripts/refresh_s6_isolated_market_graph.py",
        "scripts/s6_isolated_market_graph_receipt.py",
        "scripts/validate_release_rehearsal.py",
    ]


def test_phase_four_candidate_surfaces_remain_unapproved(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Keep new dynamic-import and PostgreSQL evidence surfaces visible for review."""

    _inventory, payload = inventory_payload
    expected_identities = (
        (
            "dynamic_import_edge",
            "apps/data_center/interface/calendar_session_request_claim.py",
            "import_string",
        ),
        (
            "test_evidence",
            "tests/component/data_center/test_calendar_authority_revocation_postgres.py",
            "test_calendar_authority_revocation_postgres",
        ),
        (
            "test_evidence",
            "tests/component/data_center/test_instrument_reference_retry_postgres.py",
            "test_instrument_reference_retry_postgres",
        ),
        (
            "test_evidence",
            "tests/component/data_center/test_formal_calendar_publication_postgres.py",
            "test_formal_calendar_publication_postgres",
        ),
    )
    entries_by_identity = {
        (entry["category"], entry["path"], entry["symbol"]): entry for entry in payload["entries"]
    }

    for identity in expected_identities:
        entry = entries_by_identity.get(identity)
        assert entry is not None, identity
        assert entry["status"] == "candidate-review"
        assert entry["evidence"]


def test_management_command_discovery_ignores_generated_and_agent_temp_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generated and ignored agent copies must not make inventory host-dependent."""

    inventory = _load_script()
    real_command = tmp_path / "apps" / "data_center" / "management" / "commands" / "real.py"
    copied_command = (
        tmp_path
        / "output"
        / "pytest-run"
        / "apps"
        / "data_center"
        / "management"
        / "commands"
        / "copied.py"
    )
    agent_copy = (
        tmp_path
        / ".codex_tmp"
        / "clean-checkout"
        / "apps"
        / "data_center"
        / "management"
        / "commands"
        / "agent_copy.py"
    )
    evidence_copy = (
        tmp_path
        / "artifacts"
        / "projection-checkout"
        / "apps"
        / "data_center"
        / "management"
        / "commands"
        / "evidence_copy.py"
    )
    local_snapshot = (
        tmp_path
        / "tmp"
        / "snapshot"
        / "apps"
        / "data_center"
        / "management"
        / "commands"
        / "copy.py"
    )
    local_snapshot.parent.mkdir(parents=True)
    local_snapshot.write_text("from apps.data_center.application import public\n", encoding="utf-8")
    real_command.parent.mkdir(parents=True)
    copied_command.parent.mkdir(parents=True)
    agent_copy.parent.mkdir(parents=True)
    evidence_copy.parent.mkdir(parents=True)
    real_command.write_text("from apps.data_center.application import public\n", encoding="utf-8")
    copied_command.write_text("from apps.data_center.application import public\n", encoding="utf-8")
    agent_copy.write_text("from apps.data_center.application import public\n", encoding="utf-8")
    evidence_copy.write_text("from apps.data_center.application import public\n", encoding="utf-8")
    monkeypatch.setattr(inventory, "ROOT", tmp_path)

    commands = inventory._discover_management_commands()

    assert [command["path"] for command in commands] == [
        "apps/data_center/management/commands/real.py"
    ]


def test_operational_script_discovery_ignores_agent_root_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Agent-local root scripts cannot become governed operational entrypoints."""

    inventory = _load_script()
    real_script = tmp_path / "backup.py"
    agent_script = tmp_path / ".codex-vps-backup.py"
    real_script.write_text("postgres backup\n", encoding="utf-8")
    agent_script.write_text("postgres backup\n", encoding="utf-8")
    monkeypatch.setattr(inventory, "ROOT", tmp_path)

    paths = [
        path.relative_to(tmp_path).as_posix() for path in inventory._operational_script_files()
    ]

    assert paths == ["backup.py"]


def test_inventory_keeps_bound_public_and_compatibility_ports_visible(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Facade splitting must not silently remove bound callables from governance."""

    _inventory, payload = inventory_payload
    entries = payload["entries"]
    public_symbols = {entry["symbol"] for entry in entries if entry["category"] == "public_port"}
    compatibility_symbols = {
        entry["symbol"] for entry in entries if entry["category"] == "compatibility_facade"
    }

    assert "get_published_valuation_facts" in public_symbols
    assert "make_sync_quote_use_case" in compatibility_symbols


def test_operational_lifecycles_correct_legacy_and_adjacent_tasks(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Keep the retention compatibility seam separate from Task Monitor ownership."""

    _inventory, payload = inventory_payload
    entries = payload["entries"]

    cleanup = next(
        entry
        for entry in entries
        if entry["category"] == "celery_task"
        and entry["path"] == "apps/data_center/application/retention_tasks.py"
        and entry["symbol"] == "cleanup_expired_raw_payloads_task"
    )
    assert cleanup["status"] == "compatibility"
    assert cleanup["target"] == "apps.data_center.application.tasks.plan_retention_task"

    backup_tasks = {
        entry["symbol"]: entry["status"]
        for entry in entries
        if entry["category"] == "celery_task"
        and entry["path"] == "apps/task_monitor/application/backup_tasks.py"
        and entry["symbol"] in {"backup_database_task", "verify_backup_task"}
    }
    assert backup_tasks == {
        "backup_database_task": "adjacent_operational",
        "verify_backup_task": "adjacent_operational",
    }


def test_inventory_classifies_known_operational_surfaces(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Pin representative script, workflow, evidence, runbook, and skill lifecycles."""

    _inventory, payload = inventory_payload
    entries = payload["entries"]

    expected = {
        (
            "operational_script",
            "scripts/check_migration_graph.py",
            "active_public",
        ),
        (
            "operational_script",
            "scripts/manage_vps_migrations.py",
            "active_public",
        ),
        (
            "script",
            "scripts/manage_vps_migrations.py",
            "adjacent_operational",
        ),
        ("operational_script", "scripts/vps-backup.sh", "adjacent_operational"),
        (
            "migration_evidence",
            "apps/data_center/migrations/0064_retention_exact_plan_members.py",
            "active_public",
        ),
        ("runbook", "docs/deployment/VPS_BUNDLE_DEPLOYMENT.md", "compatibility"),
        (
            "agent_skill",
            ".agents/skills/backup-vps-postgres/SKILL.md",
            "adjacent_operational",
        ),
    }
    actual = {(entry["category"], entry["path"], entry["status"]) for entry in entries}
    assert expected <= actual
    assert any(
        entry["category"] == "workflow_step"
        and entry["path"] == ".github/workflows/nightly-tests.yml"
        and entry["status"] == "active_public"
        for entry in entries
    )


def test_migration_runner_private_import_is_exact() -> None:
    """Keep the canonical runner's scoped Data Center capability exact."""

    assert _script_imports(ROOT / "scripts" / "manage_vps_migrations.py") == [
        "apps.data_center.infrastructure.isolated_write_rehearsal_runner",
        "apps.data_center.infrastructure.candidate_raw_audit_manifest_models",
    ]


def test_inventory_includes_internal_consumers_admin_and_config_compatibility(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Prevent the unified inventory from regressing to external routes only."""

    _inventory, payload = inventory_payload
    entries = payload["entries"]
    entry_keys = {
        (
            entry["category"],
            entry["path"],
            entry["symbol"],
            entry["locator"],
        )
        for entry in entries
    }

    assert any(
        category == "application_consumer"
        and path == "apps/equity/infrastructure/fundamentals_repository.py"
        for category, path, _symbol, _locator in entry_keys
    )
    assert any(
        category == "application_consumer"
        and path == "apps/alpha/management/commands/sync_alpha_price_coverage.py"
        and symbol == "AlphaPriceCoverageReportProtocol"
        for category, path, symbol, _locator in entry_keys
    )
    assert (
        "admin_surface",
        "apps/data_center/interface/admin.py",
        "ProviderConfigAdmin",
        "ProviderConfigModel",
    ) in entry_keys
    assert (
        "runtime_config_key",
        "governance/runtime_config_contracts.json",
        "data_center.provider.failover_tolerance",
        "canonical_only_fail_closed",
    ) in entry_keys
    assert not any(
        category == "system_settings_compatibility"
        for category, _path, _symbol, _locator in entry_keys
    )
    assert any(
        category == "scheduler_writer"
        and path == "apps/macro/management/commands/setup_macro_daily_sync.py"
        for category, path, _symbol, _locator in entry_keys
    )
    assert (
        "orchestration_entry",
        "scripts/setup_celery_beat.py",
        "init_scheduler_defaults",
        "semantic:init_scheduler_defaults",
    ) in entry_keys
    assert any(
        category == "management_command" and path == "core/management/commands/warmup_cache.py"
        for category, path, _symbol, _locator in entry_keys
    )
    assert any(
        entry["category"] == "script"
        and entry["path"] == "scripts/verify_postgres_backup_restore.py"
        and entry["status"] == "active_public"
        for entry in entries
    )


def test_generated_data_center_actions_resolve_to_two_active_semantic_aliases(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Published aliases stay bound to IA targets while new routes remain review-only."""

    inventory, payload = inventory_payload
    generated = json.loads(
        (ROOT / "config/tui/generated/tui_operation_graph.generated.json").read_text(
            encoding="utf-8"
        )
    )
    published = json.loads(
        (ROOT / "config/tui/published/tui_operation_graph.published.json").read_text(
            encoding="utf-8"
        )
    )
    information_architecture = json.loads(
        (ROOT / "config/tui/ia/tui_information_architecture.v1.json").read_text(encoding="utf-8")
    )
    generated_actions = inventory._tui_actions(generated)
    published_actions = inventory._tui_actions(published)
    data_center_actions = {
        key: item
        for key, item in generated_actions.items()
        if str(item.get("endpoint", "")).startswith("/api/data-center")
    }

    expected_aliases = {
        "data-center.status-summary": ("/api/data-center/", "auto_safe_read_candidate"),
        "data-center.provider-list": (
            "/api/data-center/providers/",
            "read_data_center_providers",
        ),
    }
    generated_aliases = {
        key: item
        for key, item in data_center_actions.items()
        if item.get("source") == "approved:semantic-alias"
    }
    published_aliases = {
        key: item
        for key, item in published_actions.items()
        if item.get("source") == "approved:semantic-alias"
        and str(item.get("endpoint", "")).startswith("/api/data-center")
    }
    assert set(generated_aliases) == set(expected_aliases)
    assert set(published_aliases) == set(expected_aliases)
    for key, (endpoint, intent) in expected_aliases.items():
        generated_action = generated_aliases[key]
        published_action = published_aliases[key]
        assert generated_action.get("method", "GET") == "GET"
        assert published_action.get("method", "GET") == "GET"
        assert generated_action["endpoint"] == endpoint
        assert published_action["endpoint"] == endpoint
        assert generated_action["intent"] == intent
        assert published_action["intent"] == intent
        assert generated_action["screen_key"] == "api-library.data-center"
        assert published_action["screen_key"] == "api-library.data-center"
        assert inventory._tui_action_signature(generated_action) == inventory._tui_action_signature(
            published_action
        )
        assert inventory._resolve_published_action(key, generated_action, published_actions) == (
            key,
            published_action,
        )

    expected_review_candidates = {
        "auto.api.get.api.data-center.exchange-calendars.current": (
            "/api/data-center/exchange-calendars/current/"
        ),
        "auto.api.get.api.data-center.exchange-calendars.workbench.current": (
            "/api/data-center/exchange-calendars/workbench/current/"
        ),
        "auto.api.get.api.data-center.exchange-calendars.workbench.scope": (
            "/api/data-center/exchange-calendars/workbench/scope/"
        ),
        "auto.api.get.api.data-center.qmt-bridge.bindings": (
            "/api/data-center/qmt-bridge/bindings/"
        ),
    }
    review_candidates = {
        key: item
        for key, item in data_center_actions.items()
        if item.get("source") == "api-collector:candidate"
    }
    unpublished_data_center_actions = {
        key: item for key, item in data_center_actions.items() if key not in published_actions
    }
    assert set(unpublished_data_center_actions) == set(expected_review_candidates)
    assert {key: item["endpoint"] for key, item in review_candidates.items()} == (
        expected_review_candidates
    )
    assert set(review_candidates).isdisjoint(published_actions)
    assert all(
        item.get("method", "GET") == "GET"
        and item["intent"] == "auto_safe_read_candidate"
        and item["screen_key"] == "api-library.system"
        and inventory._resolve_published_action(key, item, published_actions) is None
        for key, item in review_candidates.items()
    )

    ia_screens = {screen["key"]: screen for screen in information_architecture["published_screens"]}
    published_screens = {screen["key"]: screen for screen in published.get("screens", [])}
    assert "api-library.system" not in ia_screens
    assert "api-library.system" not in published_screens
    ia_data_center_screen = ia_screens["api-library.data-center"]
    published_data_center_screen = published_screens["api-library.data-center"]
    expected_panel_targets = {
        "data-center-status": "data-center.status-summary",
        "data-center-providers": "data-center.provider-list",
    }
    assert {
        panel["key"]: panel.get("action_key")
        for panel in ia_data_center_screen.get("dashboard_panels", [])
        if panel.get("key") in expected_panel_targets
    } == expected_panel_targets
    assert set(expected_aliases).issubset(inventory._nested_strings(published_data_center_screen))
    assert ia_data_center_screen["status"] == "online"
    assert ia_data_center_screen["audience"] == "admin"

    entries = payload["entries"]
    terminal_entries = [entry for entry in entries if entry["category"] == "terminal_tui"]
    alias_entries = {
        entry["symbol"]: entry for entry in terminal_entries if entry["symbol"] in expected_aliases
    }
    assert {key: (entry["target"], entry["status"]) for key, entry in alias_entries.items()} == {
        key: (endpoint, "active_public") for key, (endpoint, _intent) in expected_aliases.items()
    }
    candidate_entries = {
        entry["symbol"]: entry
        for entry in terminal_entries
        if entry["symbol"] in expected_review_candidates
    }
    assert {
        key: (entry["target"], entry["status"]) for key, entry in candidate_entries.items()
    } == {
        key: (endpoint, "candidate-review") for key, endpoint in expected_review_candidates.items()
    }


def test_semantic_alias_resolution_fails_closed_on_missing_screen_or_ambiguity() -> None:
    """Semantic aliases require one non-empty screen-bound contract match."""

    inventory = _load_script()
    generated = {
        "endpoint": "/api/data-center/",
        "method": "GET",
        "intent": "read_data_center",
    }
    alias = {
        **generated,
        "screen_key": "api-library.data-center",
        "source": "approved:semantic-alias",
    }

    assert inventory._resolve_published_action("generated", generated, {"alias": alias}) is None

    generated["screen_key"] = "api-library.data-center"
    assert (
        inventory._resolve_published_action(
            "generated",
            generated,
            {"alias.one": alias, "alias.two": dict(alias)},
        )
        is None
    )


def test_inventory_expands_command_edges_and_publishes_full_task_targets(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Keep second-order command and scheduler dispatch machine-verifiable."""

    _inventory, payload = inventory_payload
    entries = payload["entries"]
    scheduler_commands = {
        "setup_macro_daily_sync",
        "setup_equity_valuation_sync",
        "setup_decision_quote_refresh",
        "setup_workspace_snapshot_refresh",
        "setup_account_risk_tasks",
        "setup_auto_advisor_weekly_report",
        "setup_personal_readiness_daily",
        "setup_sentiment_refresh",
        "setup_full_market_publications",
    }
    expanded = {
        entry["symbol"]
        for entry in entries
        if entry["category"] == "management_command_edge"
        and entry["path"] == "apps/task_monitor/management/commands/init_scheduler_defaults.py"
    }
    assert expanded == scheduler_commands
    assert all(
        entry["symbol"] != "dynamic-command"
        for entry in entries
        if entry["category"] == "management_command_edge"
    )
    migration_runner_edges = {
        entry["symbol"]
        for entry in entries
        if entry["category"] == "management_command_edge"
        and entry["path"] == "scripts/manage_vps_migrations.py"
    }
    assert migration_runner_edges == {"flush", "loaddata", "migrate"}
    bootstrap_edges = {
        entry["symbol"]
        for entry in entries
        if entry["category"] == "management_command_edge"
        and entry["path"] == "apps/account/management/commands/bootstrap_cold_start.py"
    }
    assert {
        "init_scheduler_defaults",
        "repair_decision_data_reliability",
        "sync_macro_data",
    } <= bootstrap_edges

    cleanup_task = next(
        entry
        for entry in entries
        if entry["category"] == "celery_task"
        and entry["path"] == "apps/task_monitor/application/tasks.py"
        and entry["symbol"] == "cleanup_old_task_records"
    )
    assert cleanup_task["locator"] == (
        "apps.task_monitor.application.tasks.cleanup_old_task_records"
    )
    assert cleanup_task["target"] == cleanup_task["locator"]

    retention_schedule = next(
        entry
        for entry in entries
        if entry["category"] == "beat_schedule"
        and entry["locator"] == "data-center-retention-preview-asset-master"
    )
    assert retention_schedule["target"] == (
        "apps.data_center.application.tasks.plan_retention_task"
    )

    valuation_writer_targets = {
        entry["target"]
        for entry in entries
        if entry["category"] == "scheduler_writer"
        and entry["path"] == "apps/equity/management/commands/setup_equity_valuation_sync.py"
    }
    assert valuation_writer_targets == {
        "apps.equity.application.tasks_valuation_sync.sync_validate_scan_equity_valuation_task",
        "apps.equity.application.tasks_valuation_sync.validate_equity_valuation_quality_task",
    }
    decision_quote_schedules = {
        entry["locator"]
        for entry in entries
        if entry["category"] == "scheduler_writer"
        and entry["path"] == "apps/data_center/management/commands/setup_decision_quote_refresh.py"
    }
    assert decision_quote_schedules == {
        "decision-quote-intraday-refresh",
        "decision-quote-post-close-refresh",
        "decision-quote-pre-readiness-refresh",
        "decision-quote-freshness-check",
    }


def test_inventory_links_http_sdk_mcp_and_tui_ingress_to_runtime_targets(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    """Keep every user-facing ingress connected to its next governed hop."""

    _inventory, payload = inventory_payload
    entries = payload["entries"]

    comprehensive = next(
        entry
        for entry in entries
        if entry["category"] == "rest_url"
        and entry["path"] == "apps/equity/interface/comprehensive_valuation_actions.py"
        and entry["symbol"].endswith("comprehensive_valuation")
    )
    assert comprehensive["locator"] == "action:comprehensive-valuation:POST"
    assert comprehensive["target"].endswith(
        "::EquityComprehensiveValuationActionsMixin.comprehensive_valuation"
    )

    sdk_property = next(
        entry
        for entry in entries
        if entry["category"] == "sdk" and entry["symbol"] == "AgomTradeProClient.data_center"
    )
    assert sdk_property["target"] == "DataCenterModule"

    core_call = next(
        entry
        for entry in entries
        if entry["category"] == "mcp_tool" and entry["symbol"] == "agom_capability_call"
    )
    assert core_call["status"] == "active_public"
    assert core_call["target"] == "CapabilityDispatcher:data_center"
    legacy_registrar = next(
        entry
        for entry in entries
        if entry["category"] == "mcp_tool"
        and entry["path"] == "sdk/agomtradepro_mcp/server.py"
        and entry["symbol"] == "register_data_center_tools"
    )
    assert legacy_registrar["status"] == "compatibility"
    assert "false" in legacy_registrar["locator"].lower()

    tui_edges = {
        (entry["symbol"], entry["locator"], entry["target"])
        for entry in entries
        if entry["category"] == "terminal_tui"
    }
    assert (
        "macro-regime.overview",
        "data_center.market_thermometer",
        "/api/data-center/market-thermometer/current/",
    ) in tui_edges
    assert (
        "command-center.overview",
        "operator.home.data_task_summary",
        "/api/tui/operator/home/data_task_summary/",
    ) in tui_edges

    data_center_capabilities = [
        entry
        for entry in entries
        if entry["category"] == "capability_runtime"
        and entry["path"].startswith("sdk/agomtradepro_mcp/registry/modules/owners/data_center_")
    ]
    assert data_center_capabilities
    assert all(entry["status"] == "active_public" for entry in data_center_capabilities)
    assert all(entry["target"] for entry in data_center_capabilities)


def test_inventory_is_sorted_and_checked_manifest_remains_structurally_valid(
    inventory_payload: tuple[ModuleType, dict[str, object]],
) -> None:
    inventory, payload = inventory_payload
    entries = payload["entries"]
    assert entries == sorted(
        entries,
        key=lambda item: (
            item["category"],
            item["path"],
            item["symbol"],
            item["locator"],
        ),
    )
    checked = json.loads(
        (ROOT / "governance" / "data_center_entrypoints.json").read_text(encoding="utf-8")
    )
    assert inventory.validate_inventory(checked) == []


def _write_source(tmp_path: Path, relative_path: str, source: str) -> Path:
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def test_new_operational_surfaces_default_to_candidate_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A newly discovered operation must not inherit approval from its keywords."""

    inventory = _load_script()
    _write_source(tmp_path, "scripts/new_backup.sh", "pg_dump db > backup.dump\n")
    _write_source(
        tmp_path,
        ".github/workflows/ops.yml",
        "steps:\n  - name: Restore database\n    run: pg_restore backup.dump\n",
    )
    _write_source(
        tmp_path,
        "tests/unit/test_new_backup.py",
        "def test_backup() -> None:\n    pass\n",
    )
    _write_source(
        tmp_path,
        "apps/data_center/migrations/0001_retention.py",
        "# retention schema evidence\n",
    )
    _write_source(
        tmp_path,
        "tests/migrations/test_data_center_graph.py",
        "from django.db.migrations.executor import MigrationExecutor\n",
    )
    _write_source(
        tmp_path,
        "docs/operations/database-restore.md",
        "# Database restore\n",
    )
    _write_source(
        tmp_path,
        ".agents/skills/backup-demo/SKILL.md",
        "# backup skill\npg_restore backup.dump\n",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    inventory._tree.cache_clear()

    entries = (
        inventory._discover_operational_scripts()
        + inventory._discover_operational_dispatch_edges()
        + inventory._discover_workflow_steps()
        + inventory._discover_test_and_migration_evidence()
        + inventory._discover_runbooks()
        + inventory._discover_agent_skills()
    )

    assert {
        "operational_script",
        "operational_dispatch_edge",
        "workflow_step",
        "test_evidence",
        "migration_evidence",
        "runbook",
        "agent_skill",
    } <= {entry["category"] for entry in entries}
    assert all(entry["status"] == "candidate-review" for entry in entries)

    inventory._apply_operational_governance(
        entries,
        {
            "entries": [
                {
                    "category": "operational_script",
                    "path": "scripts/new_backup.sh",
                    "symbol": "__main__",
                    "status": "adjacent_operational",
                    "evidence": "explicit synthetic owner decision",
                }
            ]
        },
    )
    assert (
        next(entry for entry in entries if entry["category"] == "operational_script")["status"]
        == "adjacent_operational"
    )
    assert any(entry["status"] == "candidate-review" for entry in entries)


def test_governed_release_tool_keeps_script_review_and_registers_operational_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A source-import review stays pending while its exact CLI entry is owned."""

    inventory = _load_script()
    script_path = "scripts/release_tool.py"
    _write_source(
        tmp_path,
        script_path,
        "from apps.data_center.infrastructure.rehearsal_identity import parse_rehearsal_identities\n",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    operational_rule = {
        "category": "operational_script",
        "evidence": "supported candidate-bound release evidence tool",
        "path": script_path,
        "status": "active_public",
        "target": "release evidence tooling",
    }
    operational_governance = {"entries": [operational_rule]}
    legacy_manifest = {
        "schema_version": "1.1",
        "owner": "data_center",
        "entrypoints": [],
        "wrappers": [],
    }
    script_entries = inventory._discover_scripts(legacy_manifest)
    discovered_operational = inventory._discover_operational_scripts()

    assert [entry["status"] for entry in script_entries] == ["candidate-review"]
    assert not discovered_operational
    synthesized_operational = inventory._discover_governed_data_center_script_operations(
        script_entries=script_entries,
        discovered_operational_entries=discovered_operational,
        governance=operational_governance,
    )
    entries = script_entries + discovered_operational + synthesized_operational
    inventory._apply_operational_governance(entries, operational_governance)

    assert [entry["status"] for entry in entries if entry["category"] == "script"] == [
        "candidate-review"
    ]
    assert [entry["status"] for entry in entries if entry["category"] == "operational_script"] == [
        "active_public"
    ]

    legacy_path = tmp_path / "governance" / "data_center_legacy_entrypoints.json"
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(json.dumps(legacy_manifest), encoding="utf-8")
    (legacy_path.parent / "data_center_operational_entrypoints.json").write_text(
        json.dumps(operational_governance), encoding="utf-8"
    )
    from scripts.check_data_center_legacy_entrypoints import validate

    assert (
        validate(
            manifest_path=legacy_path,
            scripts_root=tmp_path / "scripts",
            repository_root=tmp_path,
        )
        == []
    )


def test_unregistered_governed_release_script_fails_legacy_guard(
    tmp_path: Path,
) -> None:
    """Discovery alone never grants the operational governance exemption."""

    script_path = _write_source(
        tmp_path,
        "scripts/release_tool.py",
        "from apps.data_center.infrastructure.rehearsal_identity import parse_rehearsal_identities\n",
    )
    legacy_path = tmp_path / "governance" / "data_center_legacy_entrypoints.json"
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(
        json.dumps(
            {
                "schema_version": "1.1",
                "owner": "data_center",
                "entrypoints": [],
                "wrappers": [],
            }
        ),
        encoding="utf-8",
    )

    from scripts.check_data_center_legacy_entrypoints import validate

    assert validate(
        manifest_path=legacy_path,
        scripts_root=script_path.parent,
        repository_root=tmp_path,
    ) == ["unregistered_script_entrypoint:scripts/release_tool.py"]


def test_typed_task_aliases_and_celery_dispatch_edges_are_discovered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = _load_script()
    _write_source(
        tmp_path,
        "apps/demo/application/tasks.py",
        """from shared.infrastructure.celery_typing import typed_shared_task as dc_task
from celery import current_app, signature

TASK_NAME = "apps.demo.application.tasks.refresh"

@dc_task(name=TASK_NAME)
def refresh() -> None:
    return None

def enqueue() -> None:
    refresh.delay()
    refresh.apply_async()
    signature(TASK_NAME)
    current_app.send_task(TASK_NAME)
""",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    inventory._tree.cache_clear()
    celery = {"tasks": [{"task_path": "apps.demo.application.tasks.refresh"}]}

    task_entries = inventory._discover_celery_tasks(celery)
    dispatch_entries = inventory._discover_celery_dispatch_edges(celery)

    assert [(entry["symbol"], entry["target"]) for entry in task_entries] == [
        ("refresh", "apps.demo.application.tasks.refresh")
    ]
    assert {(entry["symbol"], entry["target"]) for entry in dispatch_entries} == {
        ("delay", "apps.demo.application.tasks.refresh"),
        ("apply_async", "apps.demo.application.tasks.refresh"),
        ("signature", "apps.demo.application.tasks.refresh"),
        ("send_task", "apps.demo.application.tasks.refresh"),
    }


def test_periodic_task_annassign_and_alias_preserve_each_schedule_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = _load_script()
    _write_source(
        tmp_path,
        "apps/data_center/management/commands/setup_demo.py",
        """from typing import Any
import importlib

beat_models = importlib.import_module("django_celery_beat.models")
PeriodicTask: Any = beat_models.PeriodicTask
periodic_task_model = beat_models.PeriodicTask
TASK = "apps.data_center.application.tasks.refresh"

PeriodicTask.objects.update_or_create(name="morning", defaults={"task": TASK})
PeriodicTask.objects.update_or_create(name="close", defaults={"task": TASK})
periodic_task_model.objects.update_or_create(name="intraday", defaults={"task": TASK})
""",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    inventory._tree.cache_clear()

    entries = inventory._discover_scheduler_writers()

    assert [entry["locator"] for entry in entries] == ["morning", "close", "intraday"]
    assert {entry["target"] for entry in entries} == {"apps.data_center.application.tasks.refresh"}
    assert all(entry["status"] == "active_public" for entry in entries)


def test_management_dispatch_resolves_execute_argv_and_call_command_constants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = _load_script()
    _write_source(
        tmp_path,
        "apps/data_center/management/commands/sync_demo.py",
        "from django.core.management.base import BaseCommand\n",
    )
    _write_source(
        tmp_path,
        "scripts/wrapper.py",
        """from django.core.management import call_command as cc
from django.core.management import execute_from_command_line as run

COMMAND = "sync_demo"
cc(COMMAND)
run(["manage.py", COMMAND])
""",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    inventory._tree.cache_clear()

    entries = inventory._discover_management_command_edges()

    assert [(entry["symbol"], entry["target"]) for entry in entries] == [
        ("sync_demo", "apps/data_center/management/commands/sync_demo.py"),
        ("sync_demo", "apps/data_center/management/commands/sync_demo.py"),
    ]


def test_unresolved_dynamic_import_is_retained_for_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = _load_script()
    _write_source(
        tmp_path,
        "apps/data_center/infrastructure/plugins.py",
        """from importlib import import_module

def load(module_path: str) -> object:
    return import_module(module_path)
""",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    inventory._tree.cache_clear()

    entries = inventory._discover_dynamic_import_edges()

    assert len(entries) == 1
    assert entries[0]["status"] == "candidate-review"
    assert entries[0]["target"] == "dynamic-import"


def test_duplicate_ids_are_reported_without_prevalidation_deduplication() -> None:
    inventory = _load_script()
    entry = inventory._entry(
        category="celery_dispatch_edge",
        path="apps/demo.py",
        symbol="delay",
        locator="line:10",
        target="apps.demo.task",
        status="active_public",
        evidence="test edge",
    )
    payload: dict[str, object] = {"entries": [entry, dict(entry)]}

    violations = inventory.validate_inventory(payload)

    assert f"entry_id_duplicate:{entry['id']}" in violations
    assert len(payload["entries"]) == 2


def test_admin_multiple_model_and_custom_site_registrations_are_all_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = _load_script()
    _write_source(
        tmp_path,
        "apps/data_center/interface/admin.py",
        """from django.contrib import admin

@admin.register(ModelA, ModelB)
class MultiAdmin:
    pass

custom_site.register([ModelC, ModelD])
""",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    inventory._tree.cache_clear()

    entries = inventory._discover_admin_surfaces()

    assert {entry["target"] for entry in entries} == {
        "ModelA",
        "ModelB",
        "ModelC",
        "ModelD",
    }


@pytest.mark.parametrize(
    "scratch_directory",
    (".tmp", "pytest-tmp", ".codex_tmp", ".codex_internal"),
)
def test_repository_scratch_directories_never_enter_governance_inventory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scratch_directory: str,
) -> None:
    inventory = _load_script()
    _write_source(
        tmp_path,
        "apps/data_center/management/commands/real_command.py",
        "from django.core.management.base import BaseCommand\n",
    )
    _write_source(
        tmp_path,
        f"{scratch_directory}/test_fixture/apps/data_center/management/commands/ghost.py",
        "from apps.data_center.application.public import get_current_public_quote\n",
    )
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    inventory._tree.cache_clear()

    entries = inventory._discover_management_commands()

    assert [entry["symbol"] for entry in entries] == ["real_command"]
