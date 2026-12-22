#!/usr/bin/env python
"""
根据 git diff 选择相关测试

用法:
    python scripts/select_tests.py --base origin/main --head HEAD
    python scripts/select_tests.py --changed-modules regime,policy

输出:
    空格分隔的测试路径列表，适合直接传给 pytest
"""

import argparse
import fnmatch
import glob
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_LOCAL_TEST_DIRS = sorted(
    f"{path.relative_to(PROJECT_ROOT).as_posix()}/"
    for path in (PROJECT_ROOT / "apps").glob("*/tests")
    if path.is_dir()
)
TEST_ID_MIGRATION_PATH = PROJECT_ROOT / "governance" / "test_id_migrations_2026-07-24.json"


def _load_test_id_migrations() -> dict[str, str]:
    """Load historical test-path migrations used by targeted selection."""
    if not TEST_ID_MIGRATION_PATH.is_file():
        return {}
    payload = json.loads(TEST_ID_MIGRATION_PATH.read_text(encoding="utf-8"))
    return {str(item["old_path"]): str(item["new_path"]) for item in payload.get("mappings", [])}


TEST_ID_MIGRATIONS = _load_test_id_migrations()

SCRIPT_TEST_MAP = {
    "scripts/replay_ref05_public_evidence.py": "tests/unit/test_replay_ref05_public_evidence.py",
    "scripts/vps-restore.sh": "tests/unit/test_vps_restore_script.py",
    "scripts/record_data02_reconciliation_evidence.py": (
        "tests/unit/data_center/test_data02_reconciliation_evidence.py"
    ),
    "scripts/check_web_to_tui_cutover_readiness.py": (
        "tests/unit/test_web_to_tui_cutover_readiness.py"
    ),
    "scripts/check_decision_write_surface_freeze.py": (
        "tests/unit/test_decision_write_surface_freeze.py"
    ),
}


# 模块到测试的映射表
MODULE_TEST_MAP: dict[str, list[str]] = {
    # Deployment entrypoints must exercise the wrapper and verifier contracts.
    "deployment": [
        "tests/unit/test_collect_release_regression_evidence.py",
        "tests/unit/test_compatible_release_rollback.py",
        "tests/unit/test_deploy_vps_verify.py",
        "tests/unit/test_docker_pyqlib_install.py",
        "tests/unit/test_remote_build_deploy_vps.py",
        "tests/unit/test_run_release_rehearsal.py",
        "tests/unit/test_manage_vps_migrations.py",
        "tests/unit/test_rehearsal_stage_environment.py",
        "tests/unit/test_plan_release_rehearsal_attempt.py",
        "tests/unit/test_prepare_s6_candidate_source_snapshot.py",
        "tests/unit/test_export_s6_rehearsal_inputs.py",
        "tests/unit/test_prepare_release_rehearsal_attempt.py",
        "tests/unit/test_build_release_rehearsal_manifest.py",
        "tests/unit/test_validate_release_rehearsal.py",
        "tests/unit/test_vps_web_watchdog.py",
    ],
    # 核心模块 - 这些变更运行更多测试
    "core": [
        "tests/guardrails/",
        "tests/component/test_health_checks.py",
        "tests/unit/core/test_decision_runtime_gate_middleware.py",
        "tests/unit/core/test_decision_runtime_public.py",
    ],
    # 宏观相关
    "macro": [
        "tests/api/test_data_center_route_cleanup.py",
        "tests/integration/macro/",
        "tests/unit/domain/test_macro_entities.py",
    ],
    "macro_factor": [
        "tests/unit/macro_factor/",
    ],
    "fixed_income": [
        "tests/unit/fixed_income/",
    ],
    # Regime 模块
    "regime": [
        "tests/api/test_regime_action_api.py",
        "tests/api/test_regime_navigator_api.py",
        "tests/api/test_regime_api_edges.py",
        "tests/unit/regime/",
        "tests/integration/regime/",
        "tests/unit/regime/test_config_threshold_regression.py",
    ],
    # Policy 模块
    "policy": [
        "tests/api/test_policy_api_edges.py",
        "tests/api/test_signal_policy_read_contract.py",
        "tests/api/test_policy_workbench_api_edges.py",
        "tests/unit/policy/",
        "tests/integration/policy/",
    ],
    # Audit 模块
    "audit": [
        "tests/api/test_audit_api_edges.py",
        "tests/integration/audit/",
        "tests/unit/domain/audit/",
        "tests/unit/application/audit/",
    ],
    # Backtest 模块
    "backtest": [
        "tests/api/test_backtest_api_edges.py",
        "tests/integration/backtest/",
        "tests/integration/test_backtesting_flow.py",
        "tests/unit/domain/test_backtest_services.py",
    ],
    # Alpha 模块
    "alpha": [
        "tests/api/test_alpha_api_edges.py",
        "tests/integration/test_alpha_*.py",
        "tests/integration/test_qlib_integration.py",
        # The top-level Alpha glob misses Qlib and downstream workspace contracts.
        "tests/unit/alpha/test_daily_inference_refresh_blocking.py",
        "tests/unit/alpha/test_qlib_adapter_financial_truth.py",
        "tests/unit/alpha/test_qlib_runtime_contracts.py",
        "tests/unit/alpha/test_qlib_scope_evidence.py",
        "tests/unit/alpha/test_qlib_task_outcome_contracts.py",
        "tests/unit/alpha/test_t3b_task_failure_contracts.py",
        "tests/unit/decision_rhythm/test_alpha_workspace_consistency.py",
        "tests/unit/test_unified_recommendation_use_cases.py",
        "tests/unit/test_alpha*.py",
        "tests/unit/test_alpha_exit_loop_end_to_end.py",
        "tests/e2e/test_alpha_dashboard_e2e.py",
    ],
    "alpha_trigger": [
        "tests/api/test_alpha_trigger_api_edges.py",
        "tests/unit/test_alpha_trigger*.py",
    ],
    # Account 模块
    "account": [
        "tests/api/test_account_api_edges.py",
        # Account ownership determines the scope of both decision read surfaces.
        "tests/api/test_decision_rhythm_api_edges.py",
        "tests/api/test_workspace_recommendations_api_edges.py",
        "tests/integration/account/",
        "tests/integration/test_account_*.py",
        "tests/integration/test_unified_account_api.py",
        "tests/unit/test_account*.py",
    ],
    # Agent Runtime
    "agent_runtime": [
        "tests/api/test_agent_runtime_api.py",
        "tests/migrations/test_agent_runtime_migrations.py",
        "tests/unit/agent_runtime/",
        "tests/unit/test_agent_runtime*.py",
    ],
    # AI Capability
    "ai_capability": [
        "tests/api/test_ai_capability_api_edges.py",
        "tests/unit/test_ai_capability/",
    ],
    # AI Provider
    "ai_provider": [
        "tests/api/test_ai_provider_api_edges.py",
        "tests/unit/test_ai_provider*.py",
        "tests/unit/domain/test_ai_provider*.py",
    ],
    # Simulated Trading
    "simulated_trading": [
        "tests/api/test_simulated_trading_api_edges.py",
        "tests/api/test_decision_rhythm_api_edges.py",
        "tests/api/test_workspace_recommendations_api_edges.py",
        "tests/integration/simulated_trading/",
        "tests/unit/domain/simulated_trading/",
        "tests/unit/test_auto_trading_engine.py",
        "tests/unit/test_auto_trading_task_wiring.py",
        "tests/unit/test_position_invalidation_tasks.py",
    ],
    # Strategy
    "strategy": [
        "tests/api/test_strategy_api_edges.py",
        "tests/integration/strategy/",
        "tests/unit/domain/strategy/",
        "tests/unit/strategy/",
    ],
    # Equity
    "equity": [
        "tests/api/test_equity_api_edges.py",
        "tests/integration/test_equity_*.py",
        "tests/unit/equity/",
        "tests/unit/test_equity*.py",
        "tests/unit/domain/test_equity*.py",
    ],
    # Fund
    "fund": [
        "tests/api/test_fund_api_edges.py",
        "tests/integration/test_fund_*.py",
        "tests/unit/domain/test_fund*.py",
    ],
    # Beta Gate
    "beta_gate": [
        "tests/api/test_beta_gate_api_edges.py",
        "tests/unit/test_beta_gate*.py",
    ],
    # Decision Rhythm
    "decision_rhythm": [
        "tests/api/test_decision_rhythm_api_edges.py",
        "tests/api/test_workspace_execution_api_edges.py",
        "tests/api/test_workspace_recommendations_api_edges.py",
        "tests/unit/decision_rhythm/",
        "tests/unit/test_decision_rhythm*.py",
        "tests/unit/test_decision_workspace*.py",
        "tests/unit/test_execute_buy_order_use_case.py",
        "tests/unit/test_execute_decision_use_case.py",
        "tests/unit/test_transition_plan_domain.py",
        "tests/unit/test_unified_recommendation_use_cases.py",
        "tests/unit/decision_rhythm/test_alpha_workspace_consistency.py",
        "tests/unit/test_alpha_workspace_consistency_snapshots.py",
        "tests/guardrails/test_alpha_workspace_consistency_guardrail.py",
        "tests/guardrails/test_decision_rhythm_api_error_mapping.py",
    ],
    # Broker execution and critical live-trading safety chain
    "broker_execution": [
        "tests/unit/broker_execution/",
        "tests/integration/broker_execution/",
        "tests/critical/",
        "tests/migrations/test_research_integrity_migrations.py",
    ],
    # Global runtime configuration
    "config_center": [
        "tests/api/test_config_center_alpha_universe_api.py",
        "tests/integration/config_center/",
        "tests/integration/test_config_center_*.py",
        "tests/unit/config_center/",
        "tests/unit/core/test_config_center.py",
        "tests/migrations/test_research_integrity_migrations.py",
    ],
    # Events
    "events": [
        "tests/api/test_events_api_edges.py",
        "tests/integration/events/",
        "tests/unit/domain/test_events_services.py",
    ],
    # Factor
    "factor": [
        "tests/api/test_factor_api_edges.py",
        "tests/integration/test_factor_*.py",
        "tests/unit/domain/test_factor*.py",
    ],
    # Asset Analysis
    "asset_analysis": [
        "tests/integration/asset_analysis/",
        "tests/integration/test_*asset_analysis*.py",
        "tests/unit/test_asset_analysis.py",
    ],
    # Filter
    "filter": [
        "tests/api/test_filter_api_edges.py",
        "tests/api/test_macro_filter_compat_api.py",
        "tests/unit/domain/test_filter*.py",
    ],
    # Hedge
    "hedge": [
        "tests/api/test_hedge_api.py",
        "tests/unit/domain/test_hedge*.py",
    ],
    # Prompt
    "prompt": [
        "tests/api/test_prompt_api_edges.py",
        "tests/unit/domain/test_prompt*.py",
    ],
    # Pulse
    "pulse": [
        "tests/api/test_pulse_api.py",
        "tests/unit/test_pulse*.py",
    ],
    # Realtime
    "realtime": [
        "tests/api/test_realtime_api.py",
        # Data Center-backed current-price provider guard: a realtime module
        # change must exercise the publication-member/freshness fail-closed
        # path, not only the legacy realtime API tests.
        "tests/component/test_realtime_data_center_provider.py",
        "tests/integration/test_realtime_*.py",
        "tests/unit/test_realtime*.py",
    ],
    # Sector
    "sector": [
        "tests/api/test_sector_api_edges.py",
        "tests/unit/sector/",
        "tests/unit/domain/test_sector*.py",
    ],
    # Setup Wizard
    "setup_wizard": [
        "tests/integration/test_setup_wizard*.py",
        "tests/unit/test_setup_wizard*.py",
    ],
    # Task Monitor
    "task_monitor": [
        "tests/api/test_task_monitor_api.py",
        "tests/unit/test_task_monitor.py",
        "tests/unit/task_monitor/test_duplicate_delivery_record.py",
        "tests/unit/task_monitor/test_current_task_attempt_identity.py",
        "tests/unit/task_monitor/test_t4b_monitoring_outcome_contracts.py",
    ],
    # Terminal
    "terminal": [
        "tests/api/test_terminal_api_edges.py",
        "tests/unit/test_terminal*.py",
    ],
    # Dashboard
    "dashboard": [
        "tests/api/test_dashboard_api_edges.py",
        "apps/dashboard/tests/",
        "tests/e2e/",
    ],
    # Data Center
    "data_center": [
        "tests/api/test_data_center_route_cleanup.py",
        # Realtime reads published prices through the Data Center public facade.
        "tests/component/test_realtime_data_center_provider.py",
        "tests/integration/data_center/",
        "tests/unit/data_center/",
        "tests/unit/shared/infrastructure/test_tushare_client.py",
        "tests/critical/",
        "tests/migrations/test_research_integrity_migrations.py",
    ],
    # Production readiness evidence and scheduler closure
    "operational_readiness": [
        "tests/unit/test_*readiness*.py",
        "tests/migrations/test_research_integrity_migrations.py",
    ],
    # Canonical portfolio ownership and transition plans
    "portfolio": [
        "tests/api/test_research_integrity_contracts.py",
        "tests/integration/test_portfolio_observer_access.py",
        "tests/unit/portfolio/",
        "tests/critical/",
        "tests/migrations/test_research_integrity_migrations.py",
    ],
    # Reproducible research and promotion governance
    "research": [
        "tests/api/test_research_integrity_contracts.py",
        "tests/unit/research/",
        "tests/unit/data_center/test_pit_research_integrity.py",
        "tests/critical/",
        "tests/migrations/test_research_integrity_migrations.py",
    ],
    # Authoritative risk service and execution guard
    "risk_center": [
        "tests/integration/risk_center/",
        "tests/unit/risk_center/",
        "tests/unit/broker_execution/test_risk_and_reconciliation.py",
        "tests/critical/",
        "tests/migrations/test_research_integrity_migrations.py",
    ],
    # Independent valuation owner and compatibility API
    "valuation": [
        "tests/api/test_valuation_repair_api.py",
        "tests/integration/test_valuation_repair_config_api.py",
        "tests/unit/valuation/",
        "tests/unit/decision_rhythm/test_valuation_services.py",
        "tests/migrations/test_research_integrity_migrations.py",
    ],
    # Share
    "share": [
        "apps/share/tests/",
    ],
    # Sentiment
    "sentiment": [
        "tests/api/test_sentiment_api_edges.py",
        "tests/unit/test_sentiment*.py",
        "tests/unit/domain/test_sentiment*.py",
    ],
    # Rotation
    "rotation": [
        "tests/api/test_rotation_api_edges.py",
        "tests/unit/test_rotation_integration_service.py",
        "tests/unit/domain/test_rotation*.py",
    ],
    # Signal
    "signal": [
        "tests/api/test_signal_api_edges.py",
        "tests/api/test_signal_policy_read_contract.py",
        "tests/integration/signal/",
        "tests/unit/domain/test_signal*.py",
        "tests/unit/test_signal_query_repository.py",
    ],
}

# 始终运行的核心测试（无论哪个模块变更）
CORE_GUARDRAIL_TESTS = [
    "tests/guardrails/test_architecture_boundaries.py",
    "tests/guardrails/test_logic_guardrails.py",
    "tests/guardrails/test_alpha_workspace_consistency_guardrail.py",
    "tests/guardrails/test_no_501_on_primary_paths.py",
    "tests/guardrails/test_security_hardening_guardrails.py",
    "tests/guardrails/test_api_contract_minimal.py",  # API 合同最小集测试
    "tests/guardrails/test_celery_task_contracts.py",
    "tests/critical/",
]

# 全量测试路径（当无法确定范围或检测到广泛变更时使用）
FULL_TEST_SUITES = [
    "tests/api/",
    "tests/component/",
    "tests/critical/",
    "tests/migrations/",
    "tests/unit/",
    "tests/guardrails/",
    "tests/integration/",
] + APP_LOCAL_TEST_DIRS

LOGIC_GUARDRAILS_ALLOWED_PREFIXES = (
    "tests/api/",
    "tests/component/",
    "tests/critical/",
    "tests/guardrails/",
    "tests/migrations/",
    "tests/unit/",
    "apps/",
)

FAST_FEEDBACK_NATIVE_POSTGRES_ONLY_TARGETS = frozenset(
    {
        "tests/component/data_center/test_institutional_calendar_browser.py",
        "tests/component/data_center/test_formal_exchange_calendar_publication_history_pg.py",
        "tests/component/data_center/test_calendar_catalog_admin_pg.py",
        "tests/component/data_center/test_generic_calendar_catalog_pg.py",
        "tests/component/data_center/test_financial_numeric_catalog_postgres.py",
        "tests/component/data_center/test_financial_availability_governance_pg.py",
        "tests/component/data_center/test_financial_statutory_numeric_capture_pg.py",
        "tests/component/data_center/test_statutory_source_append_clock_pg.py",
        "tests/component/data_center/test_financial_numeric_origin_snapshot_pg.py",
        "tests/component/data_center/test_financial_v3_current_uow_postgres.py",
        "tests/component/data_center/test_financial_v3_e1_repository_postgres.py",
        "tests/component/data_center/test_financial_native_capacity_postgres.py",
        "tests/component/data_center/test_first_financial_batch_postgres.py",
        "tests/component/data_center/test_first_financial_batch_retained_postgres.py",
    }
)


def _is_logic_guardrails_target(path: str) -> bool:
    """Return whether a target is lightweight enough for Logic Guardrails."""
    normalized = path.replace("\\", "/")
    if normalized.startswith("tests/e2e/") or normalized.startswith("tests/integration/"):
        return False
    if not normalized.startswith(LOGIC_GUARDRAILS_ALLOWED_PREFIXES):
        return False
    if normalized.startswith("apps/"):
        return "/tests/" in normalized
    return True


def _finalize_selected_tests(targets: set[str] | list[str], profile: str) -> list[str]:
    """Route native PostgreSQL acceptance out of SQLite-backed checks."""

    if profile != "logic_guardrails":
        return sorted(set(targets))
    if isinstance(targets, list) and targets == CORE_GUARDRAIL_TESTS:
        return list(CORE_GUARDRAIL_TESTS)

    selected: set[str] = set()
    for target in targets:
        normalized = target.replace("\\", "/").rstrip("/")
        if normalized in FAST_FEEDBACK_NATIVE_POSTGRES_ONLY_TARGETS:
            continue

        target_path = PROJECT_ROOT / normalized
        contains_postgres_only_target = any(
            postgres_target.startswith(f"{normalized}/")
            for postgres_target in FAST_FEEDBACK_NATIVE_POSTGRES_ONLY_TARGETS
        )
        if target_path.is_dir() and contains_postgres_only_target:
            for candidate in target_path.rglob("*.py"):
                if not candidate.is_file():
                    continue
                is_pytest_file = candidate.name.startswith("test_") or candidate.name.endswith(
                    "_test.py"
                )
                if not is_pytest_file:
                    continue
                relative = candidate.relative_to(PROJECT_ROOT).as_posix()
                if relative not in FAST_FEEDBACK_NATIVE_POSTGRES_ONLY_TARGETS:
                    selected.add(relative)
            continue

        selected.add(target)

    return sorted(selected)


def get_app_local_tests(module: str) -> list[str]:
    """Return app-local pytest directories for a changed module."""
    app_tests_dir = PROJECT_ROOT / "apps" / module / "tests"
    if not app_tests_dir.exists():
        return []
    return [f"{app_tests_dir.relative_to(PROJECT_ROOT).as_posix()}/"]


def _expand_test_target(pattern: str) -> set[str]:
    """Expand a current target plus any migrated historical path it matches."""
    targets: set[str] = set()
    if glob.has_magic(pattern):
        targets.update(match.replace("\\", "/") for match in glob.glob(pattern, recursive=True))
        targets.update(
            destination
            for source, destination in TEST_ID_MIGRATIONS.items()
            if fnmatch.fnmatch(source, pattern)
        )
    else:
        targets.add(TEST_ID_MIGRATIONS.get(pattern, pattern))
    return targets


def get_changed_files(base: str, head: str) -> list[str]:
    """获取变更的文件列表"""
    try:
        cmd = ["git", "diff", "--name-only", f"{base}...{head}"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        files = result.stdout.strip().split("\n")
        return [f for f in files if f]
    except subprocess.CalledProcessError:
        # 如果 git 命令失败，返回空列表（默认运行全量）
        return []


def get_changed_modules(changed_files: list[str]) -> set[str]:
    """从变更文件提取模块名"""
    modules = set()

    for f in changed_files:
        parts = Path(f).parts

        # apps/ 下的模块
        if len(parts) >= 2 and parts[0] == "apps":
            modules.add(parts[1])

        # core/ 变更视为核心模块
        if len(parts) >= 1 and parts[0] == "core":
            modules.add("core")

        # shared/ 变更
        if len(parts) >= 1 and parts[0] == "shared":
            modules.add("shared")

        # CI 配置变更
        if ".github" in parts:
            modules.add("ci")

        normalized = f.replace("\\", "/")
        if normalized in {
            "scripts/deploy-vps.ps1",
            "scripts/compatible_release_rollback.py",
            "scripts/migrate-vps-sqlite-to-postgres.sh",
            "scripts/collect_release_regression_evidence.py",
            "scripts/deploy_vps_verify.py",
            "scripts/deploy-on-vps.sh",
            "scripts/remote_build_deploy_vps.py",
            "scripts/run_release_rehearsal.py",
            "scripts/manage_vps_migrations.py",
            "scripts/plan_release_rehearsal_attempt.py",
            "scripts/postgres_s6_exporter_role_bootstrap.sql",
            "scripts/prepare_release_rehearsal_attempt.sh",
            "scripts/prepare_s6_candidate_source_snapshot.py",
            "scripts/export_s6_rehearsal_inputs.py",
            "scripts/rehearsal_checkpoint.py",
            "scripts/shared/s6_candidate_export_failure.sh",
            "shared/release_rehearsal_stage_environment.py",
            "scripts/build_release_rehearsal_manifest.py",
            "scripts/validate_release_rehearsal.py",
            "scripts/verify-vps-bundle.ps1",
        }:
            modules.add("deployment")

    return modules


def get_changed_test_targets(
    changed_files: list[str], *, include_script_contracts: bool = False
) -> set[str]:
    """Return changed tests and the focused contracts for changed reliability scripts."""
    targets: set[str] = set()
    for path in changed_files:
        normalized = path.replace("\\", "/")
        script_test = SCRIPT_TEST_MAP.get(normalized) if include_script_contracts else None
        if script_test is not None:
            if not (PROJECT_ROOT / script_test).is_file():
                raise ValueError(f"Missing direct script test: {script_test}")
            targets.add(script_test)
        parts = Path(normalized).parts
        is_repo_test = normalized.startswith("tests/")
        is_app_test = len(parts) >= 3 and parts[0] == "apps" and parts[2] == "tests"
        if not (is_repo_test or is_app_test):
            continue
        if Path(normalized).name.startswith("test_") and normalized.endswith(".py"):
            targets.add(normalized)
            continue
        parent = Path(normalized).parent.as_posix()
        if parent and parent != ".":
            targets.add(f"{parent}/")
    return targets


def select_tests(
    modules: set[str],
    changed_files: list[str],
    profile: str = "default",
) -> list[str]:
    """
    根据变更的模块选择相关测试

    Args:
        modules: 变更的模块集合
        changed_files: 变更的文件列表

    Returns:
        测试路径列表
    """
    # SDK-only diffs previously fell through to the no-module guardrail suite,
    # so incompatible wire parameters could ship without exercising clients.
    sdk_files = [path for path in changed_files if path.replace("\\", "/").startswith("sdk/")]
    if sdk_files:
        remaining_files = [path for path in changed_files if path not in sdk_files]
        base_targets = select_tests(modules - {"sdk"}, remaining_files, profile)
        return _finalize_selected_tests(
            set(base_targets) | {"sdk/tests/test_sdk/", "sdk/tests/test_mcp/"}, profile
        )

    use_logic_guardrails_profile = profile == "logic_guardrails"
    changed_test_targets = get_changed_test_targets(
        changed_files, include_script_contracts=use_logic_guardrails_profile
    )
    tests = set(changed_test_targets)

    # 始终添加核心 guardrail 测试
    tests.update(CORE_GUARDRAIL_TESTS)

    changed_app_modules = {
        Path(path).parts[1]
        for path in changed_files
        if len(Path(path).parts) >= 2 and Path(path).parts[0] == "apps"
    }
    unmapped_app_modules = {
        module
        for module in modules
        if module not in MODULE_TEST_MAP
        and (
            module in changed_app_modules
            or (PROJECT_ROOT / "apps" / module / "__init__.py").is_file()
        )
    }
    if unmapped_app_modules:
        if use_logic_guardrails_profile:
            return _finalize_selected_tests(
                {target for target in FULL_TEST_SUITES if _is_logic_guardrails_target(target)},
                profile,
            )
        return FULL_TEST_SUITES

    # 如果没有检测到模块变更，运行全量测试
    if not modules:
        if tests - set(CORE_GUARDRAIL_TESTS):
            existing_tests = [target for target in tests if os.path.exists(target)]
            if use_logic_guardrails_profile:
                existing_tests = [
                    target for target in existing_tests if _is_logic_guardrails_target(target)
                ]
            return _finalize_selected_tests(
                existing_tests if existing_tests else CORE_GUARDRAIL_TESTS, profile
            )
        if use_logic_guardrails_profile:
            return _finalize_selected_tests(CORE_GUARDRAIL_TESTS, profile)
        return FULL_TEST_SUITES

    # CI 配置变更 -> 运行全量测试
    if "ci" in modules:
        if use_logic_guardrails_profile and modules != {"ci"}:
            pass
        elif use_logic_guardrails_profile:
            if not changed_test_targets:
                return _finalize_selected_tests(CORE_GUARDRAIL_TESTS, profile)
            existing_tests = [
                target
                for target in tests
                if os.path.exists(target) and _is_logic_guardrails_target(target)
            ]
            return _finalize_selected_tests(
                existing_tests if existing_tests else CORE_GUARDRAIL_TESTS, profile
            )
        else:
            return FULL_TEST_SUITES

    # shared/ changes affect every application in the default profile. The fast
    # profile keeps explicitly changed tests and any app-specific selections.
    if "shared" in modules:
        if use_logic_guardrails_profile and modules != {"shared"}:
            pass
        elif use_logic_guardrails_profile:
            if not changed_test_targets:
                return _finalize_selected_tests(CORE_GUARDRAIL_TESTS, profile)
            existing_tests = [
                target
                for target in tests
                if os.path.exists(target) and _is_logic_guardrails_target(target)
            ]
            return _finalize_selected_tests(
                existing_tests if existing_tests else CORE_GUARDRAIL_TESTS, profile
            )
        else:
            return FULL_TEST_SUITES

    # core/ 变更 -> 运行 guardrail 测试
    if "core" in modules:
        tests.update(MODULE_TEST_MAP.get("core", []))

    # 根据模块映射选择测试
    for module in modules:
        tests.update(get_app_local_tests(module))
        component_module_dir = PROJECT_ROOT / "tests" / "component" / module
        if component_module_dir.is_dir():
            tests.add(f"tests/component/{module}/")
        if module in MODULE_TEST_MAP:
            module_tests = MODULE_TEST_MAP[module]
            for test_pattern in module_tests:
                tests.update(_expand_test_target(test_pattern))

    # 过滤掉不存在的测试路径
    existing_tests = [t for t in tests if os.path.exists(t)]

    if not existing_tests:
        return _finalize_selected_tests(CORE_GUARDRAIL_TESTS, profile)

    if use_logic_guardrails_profile:
        filtered_tests = [t for t in existing_tests if _is_logic_guardrails_target(t)]
        return _finalize_selected_tests(
            filtered_tests if filtered_tests else CORE_GUARDRAIL_TESTS, profile
        )

    return sorted(existing_tests)


def main() -> None:
    """Print test targets selected for the candidate's changed files."""
    parser = argparse.ArgumentParser(description="根据代码变更智能选择相关测试")
    parser.add_argument(
        "--base",
        default="origin/main",
        help="基准分支 (默认: origin/main)",
    )
    parser.add_argument(
        "--head",
        default="HEAD",
        help="当前提交 (默认: HEAD)",
    )
    parser.add_argument(
        "--changed-modules",
        help="直接指定变更的模块（逗号分隔），跳过 git 检测",
    )
    parser.add_argument(
        "--output-format",
        choices=["space", "json", "newline"],
        default="space",
        help="输出格式 (默认: space，适合直接传给 pytest)",
    )
    parser.add_argument(
        "--profile",
        choices=["default", "logic_guardrails"],
        default="default",
        help="测试选择策略 (默认: default)",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="输出详细变更信息",
    )

    args = parser.parse_args()

    if args.changed_modules:
        modules = set(args.changed_modules.split(","))
        changed_files = []
    else:
        changed_files = get_changed_files(args.base, args.head)
        modules = get_changed_modules(changed_files)

    tests = select_tests(modules, changed_files, profile=args.profile)

    if args.verbose:
        print(f"# Detected changed modules: {', '.join(sorted(modules))}", file=sys.stderr)
        print(f"# Selected {len(tests)} test files", file=sys.stderr)

    if args.output_format == "json":
        print(json.dumps({"modules": sorted(modules), "tests": tests}))
    elif args.output_format == "newline":
        print("\n".join(tests))
    else:
        # 空格分隔，适合 shell 传递
        print(" ".join(tests))


if __name__ == "__main__":
    main()
