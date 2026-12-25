#!/usr/bin/env python
"""Fail-closed validation for candidate-bound production rehearsal evidence."""

from __future__ import annotations

import argparse
import hashlib
import io
import ipaddress
import json
import math
import os
import re
import stat
import subprocess
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, NoReturn, cast
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shared.release_rehearsal_stage_environment import (
    github_token_from_environment,
    load_docker_build_policy,
    parse_docker_build_observation,
)

SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
IMAGE_ID_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
MIGRATION_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]*\.[0-9][A-Za-z0-9_]*")
DATABASE_NAME_PATTERN = re.compile(r"agom_release_rehearsal_[a-z0-9_]+")
DATABASE_HOST_PATTERN = re.compile(r"agom-s6-postgres-[a-z0-9-]+")
MIGRATION_COMMAND = "python -m scripts.manage_vps_migrations migrate --noinput"
MIGRATOR_DATABASE_ROLE = "agomtradepro_migrator"
ISOLATED_DATABASE_MIGRATION_FIELDS = frozenset(
    {
        "schema",
        "kind",
        "candidate_sha",
        "target_trade_date",
        "universe_sha256",
        "provider_identities_sha256",
        "outcome",
        "candidate_source_attestation",
        "candidate_image_id",
        "evidence_mode",
        "started_at",
        "finished_at",
        "database_name",
        "database_host",
        "database_address",
        "database_port",
        "database_container_id",
        "migration_command",
        "migrator_database_role",
        "pending_before",
        "pending_after",
        "applied_migrations",
    }
)
from apps.data_center.application.financial_scope_capacity_receipt import (
    FinancialScopeCapacityReceiptError,
    build_financial_scope_partial_receipt,
    canonical_sha256,
    validate_financial_scope_capacity_receipt,
)
from apps.data_center.application.financial_scope_s6_authorization import (
    S6_PERSONAL_SYSTEM_RECORDER,
    S6_SCOPE_AUTHORIZATION_LIFETIME,
    build_s6_personal_system_authorization_record,
)
from apps.data_center.domain.financial_scope_discovery import (
    FinancialScopeDiscoveryBinding,
    FinancialScopeDiscoveryError,
)
from shared.release_rehearsal_file_io import RehearsalFileReadError, read_regular_file

ASSET_CODE_PATTERN = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
PROVIDER_IDENTITY_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
PROVIDER_CORE_ROLES = frozenset({"quote", "valuation"})
PROVIDER_ROUTE_ROLE_PREFIX = "model_market_route:"
PROVIDER_FINANCIAL_ROUTE_ROLE_PREFIX = "akshare_financial_route:"
MAX_PROVIDER_IDENTITIES = 32
UUID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
REQUIRED_REPORT_SCHEMAS = {
    "real_response_unit_replay": "release.real-response-unit-replay.v1",
    "full_universe_capacity": "release.full-universe-capacity.v2",
    "production_policy_parity": "release.production-policy-parity.v1",
    "isolated_write_rehearsal": "release.isolated-write-rehearsal.v1",
    "akshare_financial_slice": "release.akshare-financial-slice.v1",
    "financial_scope_capacity": "release.financial-scope-capacity.v1",
    "stage_environment_preflight": "release.s6-stage-environment-preflight.v1",
    "isolated_database_migrations": "release.isolated-database-migrations.v1",
    "financial_scope_authorization": "release.financial-scope-authorization.v1",
    "candidate_regression_evidence": "release.candidate-regression-evidence.v1",
}
REQUIRED_EVIDENCE_MODES = {
    "real_response_unit_replay": "real_provider",
    "full_universe_capacity": "measured_full_universe",
    "production_policy_parity": "production_policy_snapshot",
    "isolated_write_rehearsal": "isolated_postgresql",
    "akshare_financial_slice": "isolated_postgresql_redis_real_provider",
    "financial_scope_capacity": "isolated_full_scope_financial_capture",
    "stage_environment_preflight": "read_only_environment_contract",
    "isolated_database_migrations": "isolated_postgresql_migrations",
    "financial_scope_authorization": "isolated_personal_system_owner_authorization",
    "candidate_regression_evidence": "candidate_ci",
}
IMAGE_BOUND_REPORTS = frozenset(
    {
        "real_response_unit_replay",
        "full_universe_capacity",
        "production_policy_parity",
        "isolated_write_rehearsal",
        "akshare_financial_slice",
        "financial_scope_capacity",
        "stage_environment_preflight",
        "isolated_database_migrations",
        "financial_scope_authorization",
    }
)
PROVIDER_IDENTITY_DIGEST_ONLY_REPORTS = frozenset(
    {
        "full_universe_capacity",
        "isolated_write_rehearsal",
        "stage_environment_preflight",
        "isolated_database_migrations",
        "financial_scope_authorization",
        "financial_scope_capacity",
    }
)
from apps.data_center.infrastructure.rehearsal_identity import (
    parse_rehearsal_identities,
    rehearsal_identity_dict,
)

FINANCIAL_ZERO_WRITE_PROOF_CASES = (
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_capture_provider_failure_does_not_retain_any_artifact",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_slice_sync_evidence_rejection_writes_zero_facts",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_slice_sync_partial_provider_failure_writes_zero_facts",
)
REQUIRED_POSTGRESQL_TESTS = (
    "tests.component.data_center.test_core_data_backfill_control_plane::test_postgresql_backfill_first_run_and_same_parameter_retry_are_idempotent",
    "tests.component.data_center.test_core_data_backfill_control_plane::test_postgresql_backfill_provider_domain_failure_persists_partial_outcome",
    "tests.component.data_center.test_current_publication_staging::test_valuation_sync_reference_stages_actual_source_and_rejects_route_binding_postgresql",
    "tests.component.account.test_owner_tenant_authority_v3_repository::test_current_source_read_locks_are_concurrent_and_still_exclude_writers",
    "tests.component.account.test_owner_tenant_authority_v3_repository::test_current_source_read_lock_allows_readers_and_blocks_simulated_successor",
    "tests.component.account.test_account_authority_generation_postgres::test_coverage_verifier_requires_exactly_22_enabled_source_triggers",
    "tests.component.account.test_account_authority_generation_postgres::test_runtime_lock_wrapper_enforces_minimum_generation_acl",
    "tests.component.account.test_account_authority_generation_postgres::test_runtime_acl_rejects_reachable_writer_and_source_owner_drift",
    "tests.component.account.test_account_authority_generation_postgres::test_statement_triggers_count_once_and_rollback_with_source_changes",
    "tests.component.account.test_account_authority_generation_postgres::test_direct_sql_zero_row_update_is_covered_on_all_22_tables",
    "tests.component.account.test_account_authority_generation_postgres::test_generation_fence_waits_for_source_writer_and_serializes_after_commit",
    "tests.component.account.test_account_authority_generation_postgres::test_two_generation_fences_coexist_and_each_blocks_source_writer",
    "tests.component.account.test_account_authority_generation_postgres::test_generation_context_rejects_same_transaction_source_write_and_rolls_back",
    "tests.component.account.test_account_authority_generation_postgres::test_generation_context_rejects_raw_commit_and_new_xid_on_same_connection",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres::test_postgres_targeted_repository_uses_only_selected_root_and_revocation_queries",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres::test_postgres_rr_proof_rejects_a_committed_source_change_before_any_final_read",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres::test_postgres_generation_fence_holds_source_writer_until_final_reads_finish",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres::test_postgres_complete_fence_locks_generation_before_same_transaction_graph_reread",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres::test_postgres_complete_graph_mismatch_fails_closed_and_consumes_proof",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres::test_postgres_complete_caller_failure_rolls_back_same_transaction_write",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres::test_postgres_complete_fence_holds_source_writer_until_scope_exits",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres::test_postgres_generation_fenced_graph_uow_reuses_outer_transaction",
    "tests.component.account.test_owner_tenant_authority_v3_composition::test_opt_in_postgres_facade_issues_reads_and_revokes",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_connected_database_identity_returns_real_postgres_address_without_cidr",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_market_rehearsal_database_enforces_read_only_on_provider_write",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_s6_target_date_uses_exact_current_price_members_in_repeatable_read_snapshot",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_outer_read_only_snapshot_keeps_gate_and_rows_consistent_after_concurrent_commit",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_nested_read_committed_locks_remain_until_outer_unit_of_work_ends",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_nested_read_committed_locks_dataset_contract_insert_until_outer_unit_of_work_ends",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_nested_read_committed_locks_asset_master_insert_until_outer_unit_of_work_ends",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_nested_read_committed_locks_asset_alias_insert_until_outer_unit_of_work_ends",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_nested_repeatable_read_reuses_snapshot_without_share_table_locks",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_nested_read_only_read_committed_fails_closed_without_poisoning_parent",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_versioned_publish_locks_facts_and_commits_complete_members_atomically",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_forged_frozen_provenance_with_real_row_digest_never_replaces_current",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_postgres_refetch_retains_frozen_publication_and_excludes_parallel_writer",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_postgres_fact_refresh_honors_stricter_lock_timeout_and_rolls_back",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_postgres_revision_migration_preserves_rows_and_refuses_lossy_downgrade",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_isolated_write_rehearsal_uses_production_publication_and_rolls_back",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_isolated_write_publication_clock_rejects_future_current_publication",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_activation_5001_members_has_fixed_queries_locks_and_retry",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_production_authority_capture_through_publication_group_commit",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_production_authority_group_rejection_is_atomic[alias]",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_production_authority_group_rejection_is_atomic[early_drift]",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_production_authority_group_rejection_is_atomic[receipt]",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_production_authority_group_rejection_is_atomic[late_drift]",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_production_authority_group_rejection_is_atomic[expiry]",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_concurrent_group_activations_have_one_cas_winner",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_financial_capacity_stage_commit_unknown_recovers_exact_candidate_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_financial_capacity_activation_commit_unknown_replays_only_same_plan_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_financial_capacity_activation_audit_failure_rolls_back_pointer_and_outbox_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_concurrent_financial_capacity_activations_have_one_postgresql_cas_winner",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_financial_capacity_formal_manifest_uses_asset_subquery_for_5572_active_assets_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_formal_start_consumes_verified_scope_import_atomically_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_formal_start_import_event_failure_rolls_back_all_rows_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_formal_start_same_workflow_retry_reconciles_and_other_workflow_replay_is_blocked_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_concurrent_formal_start_replay_has_one_postgresql_consumption_winner",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_financial_scope_import_locks_nullable_revocation_join_on_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_formal_scope_import_authority_rechecks_real_postgresql_rows",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_formal_scope_import_authority_rejects_candidate_provider_and_universe_drift_postgresql",
    "tests.component.data_center.test_publication_read_snapshot_postgres::test_formal_scope_import_commit_unknown_after_commit_reads_back_exact_workflow_postgresql",
    "tests.component.data_center.test_publication_fact_lock_postgres::test_disjoint_fact_writers_share_table_fence_with_bounded_query_count",
    "tests.component.data_center.test_publication_fact_lock_postgres::test_activation_excludes_writer_and_then_recovers_after_release",
    "tests.component.data_center.test_publication_fact_lock_postgres::test_matching_natural_key_writers_remain_serialized",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance::test_postgres_financial_revision_preserves_frozen_rows_and_past_knowledge",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance::test_financial_repository_round_trip_and_replay_count_on_postgresql",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance::test_repository_float_ties_match_direct_postgresql_writer[positive_12_03125]",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance::test_repository_float_ties_match_direct_postgresql_writer[negative_12_03125]",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance::test_repository_float_ties_match_direct_postgresql_writer[positive_12_34505]",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance::test_repository_float_ties_match_direct_postgresql_writer[positive_12_34525]",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance::test_repository_float_ties_match_direct_postgresql_writer[positive_12_34535]",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance::test_financial_repository_stale_witness_rolls_back_postgresql_batch",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_capture_retains_independent_exact_body_pair",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_adapter_builds_typed_facts_from_two_retained_raw_bodies",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_capture_provider_failure_does_not_retain_any_artifact",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_slice_sync_uses_exact_approved_route_and_one_atomic_write",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_slice_sync_evidence_rejection_writes_zero_facts",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_slice_sync_scale_gate_counts_two_requests_per_pair",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_slice_sync_partial_provider_failure_writes_zero_facts",
    "tests.unit.data_center.test_akshare_financial_capture::test_akshare_financial_slice_budget_is_contract_bound_and_fails_closed",
    "tests.unit.data_center.test_financial_publication_capacity_workflow::test_django_checkpoint_repository_resumes_after_workflow_reconstruction",
    "tests.unit.data_center.test_financial_publication_capacity_workflow::test_django_checkpoint_repository_consumes_receipt_once_even_after_reapproval",
    "tests.unit.data_center.test_financial_publication_capacity_workflow::test_django_concurrent_duplicate_observes_live_claim_without_database_mutation",
    "tests.unit.data_center.test_financial_capacity_manifest::test_formal_manifest_uses_asset_subquery_for_5572_active_assets",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_failed_removal_preserves_schema_and_credential_values[plaintext]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_failed_removal_preserves_schema_and_credential_values[mixed]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_failed_removal_preserves_schema_and_credential_values[unprefixed]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_failed_removal_preserves_schema_and_credential_values[wrong-key]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_failed_removal_preserves_schema_and_credential_values[corrupt]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_failed_removal_preserves_schema_and_credential_values[empty-decryption]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_failed_removal_preserves_schema_and_credential_values[missing-key]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_empty_provider_state_migrates_without_encryption_key[absent-row]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_empty_provider_state_migrates_without_encryption_key[empty-row]",
    "tests.component.test_ai_provider_plaintext_removal_migration::test_valid_removal_is_idempotent_and_preserves_decryptable_ciphertext",
)
REQUIRED_REPLAY_CASES = {
    "valid",
    "missing",
    "truncated",
    "stale",
    "duplicate",
    "unit_error",
    "subsequent_fact_update",
}
REQUIRED_REPLAY_UNIT_CONTRACTS = {
    "equity.quote.snapshot": {
        "close": ("CNY_per_share", "CNY_per_share", 1.0, False),
        "vol": ("lot", "share", 100.0, True),
        "amount": ("thousand_CNY", "CNY", 1000.0, True),
    },
    "equity.valuation.fact": {
        "total_mv": ("万元", "元", 10000.0, False),
        "circ_mv": ("万元", "元", 10000.0, False),
    },
}
TENCENT_REPLAY_UNIT_CONTRACTS = {
    **REQUIRED_REPLAY_UNIT_CONTRACTS,
    "equity.valuation.fact": {
        "total_mv": ("亿元", "元", 100_000_000.0, False),
        "circ_mv": ("亿元", "元", 100_000_000.0, False),
    },
}
TUSHARE_PROVIDER_FORMAT = "tushare_pro_table.v1"
TENCENT_PROVIDER_FORMAT = "tencent_quote_batch.v1"
QUOTE_FULL_DAY_SUSPENSION_REASON = "quote_full_day_suspension"
REQUIRED_GITHUB_WORKFLOW = "Publication PostgreSQL contracts"
REQUIRED_GITHUB_ARTIFACT = "publication-postgres-evidence"
REQUIRED_JUNIT_BY_CLASS = {
    "tests.component.account.test_owner_tenant_authority_v3_repository": "authority-lock-postgres.xml",
    "tests.component.account.test_account_authority_generation_postgres": "account-authority-generation-postgres.xml",
    "tests.component.account.test_owner_tenant_authority_v3_composition": "account-authority-shadow-postgres.xml",
    "tests.component.account.test_account_authority_final_revalidator_v3_postgres": "account-authority-final-revalidation-postgres.xml",
    "tests.component.data_center.test_publication_fact_lock_postgres": "publication-postgres.xml",
    "tests.component.data_center.test_financial_fact_repository_postgres_provenance": "publication-postgres.xml",
    "tests.component.data_center.test_core_data_backfill_control_plane": "backfill-control-plane-postgres.xml",
    "tests.component.data_center.test_current_publication_staging": "backfill-control-plane-postgres.xml",
    "tests.component.test_ai_provider_plaintext_removal_migration": "ai-provider-plaintext-removal-postgres.xml",
    "tests.unit.data_center.test_akshare_financial_capture": "financial-slice-sync-contracts.xml",
    "tests.unit.data_center.test_financial_capacity_manifest": "financial-slice-sync-contracts.xml",
    "tests.unit.data_center.test_financial_publication_capacity_workflow": "financial-slice-sync-contracts.xml",
}
# The capacity step also selects these cases from the general snapshot run.
SHARED_SNAPSHOT_CASES = {
    "test_formal_start_consumes_verified_scope_import_atomically_postgresql",
    "test_formal_start_import_event_failure_rolls_back_all_rows_postgresql",
    "test_formal_start_same_workflow_retry_reconciles_and_other_workflow_replay_is_blocked_postgresql",
    "test_concurrent_formal_start_replay_has_one_postgresql_consumption_winner",
    "test_financial_scope_import_locks_nullable_revocation_join_on_postgresql",
    "test_formal_scope_import_authority_rechecks_real_postgresql_rows",
    "test_formal_scope_import_authority_rejects_candidate_provider_and_universe_drift_postgresql",
    "test_formal_scope_import_commit_unknown_after_commit_reads_back_exact_workflow_postgresql",
}
REQUIRED_JUNIT_FILES = {
    "authority-lock-postgres.xml",
    "account-authority-generation-postgres.xml",
    "account-authority-final-revalidation-postgres.xml",
    "account-authority-shadow-postgres.xml",
    "publication-postgres.xml",
    "backfill-control-plane-postgres.xml",
    "financial-capacity-postgres.xml",
    "financial-slice-sync-contracts.xml",
    "ai-provider-plaintext-removal-postgres.xml",
}
RELEASE_POLICY_PATH = (
    Path(__file__).resolve().parents[1] / "governance" / "release_rehearsal_policy.json"
)


class RehearsalValidationError(ValueError):
    """Stable, safe release-rehearsal validation failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _ValidatedPolicyEvidence:
    """Canonical policy content and its recomputed decision identity."""

    snapshot: dict[str, Any]
    identity: str
    content_sha256: str
    minimum_coverage_ratio: float
    allow_partial: bool
    uses_versioned_evidence: bool


@dataclass(frozen=True)
class _ValidatedCapacityEvidence:
    """Full registered/eligible scope and policy proven by a capacity receipt."""

    registered_asset_codes: tuple[str, ...]
    eligible_asset_codes: tuple[str, ...]
    excluded_asset_codes: tuple[str, ...]
    excluded_asset_reasons: tuple[tuple[str, str], ...]
    valuation_missing_asset_codes: tuple[str, ...]
    valuation_missing_reasons: tuple[tuple[str, str], ...]
    policy: _ValidatedPolicyEvidence


def _fail(code: str) -> NoReturn:
    raise RehearsalValidationError(code)


def _provider_response_codes_are_well_formed(value: object) -> bool:
    """Accept a bounded provider response scope without treating it as the target universe."""

    if (
        not isinstance(value, list)
        or not value
        or any(
            not isinstance(code, str) or ASSET_CODE_PATTERN.fullmatch(code) is None
            for code in value
        )
    ):
        return False
    response_codes = cast(list[str], value)
    return response_codes == sorted(set(response_codes))


def _source_observation_matches_response(
    source_observed: datetime,
    *,
    response_observed_at: object,
    receipt_observed_at: object,
) -> bool:
    """Bind an observation to the row timestamp or the dataset-level fallback."""

    expected_value = (
        response_observed_at if response_observed_at is not None else receipt_observed_at
    )
    expected = _parse_datetime(
        expected_value,
        "REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID",
    )
    return source_observed == expected


def _require_candidate_attestation(payload: dict[str, Any]) -> None:
    if payload.get("candidate_source_attestation") not in {
        "image_release_manifest",
        "clean_git_checkout",
    }:
        _fail("REHEARSAL_CANDIDATE_SOURCE_UNATTESTED")


def _read_json(path: Path, code: str, *, maximum: int = 16 * 1024 * 1024) -> dict[str, Any]:
    try:
        raw = read_regular_file(path.parent, path.name, maximum)
        payload: object = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError, RehearsalFileReadError):
        _fail(code)
    if not raw or not isinstance(payload, dict):
        _fail(code)
    return cast(dict[str, Any], payload)


def _release_policy() -> dict[str, Any]:
    return _read_json(RELEASE_POLICY_PATH, "REHEARSAL_CAPACITY_POLICY_INVALID")


def _minimum_capacity_margin() -> float:
    payload = _release_policy()
    value = payload.get("minimum_capacity_margin_ratio")
    if (
        payload.get("schema") != "release.rehearsal-policy.v1"
        or isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or not 0 < float(value) < 1
    ):
        _fail("REHEARSAL_CAPACITY_POLICY_INVALID")
    return float(value)


def _validate_required_reports_policy() -> None:
    """Pin the governed required-report set to the validator's hard contract."""

    payload = _release_policy()
    required = payload.get("required_reports")
    if (
        payload.get("schema") != "release.rehearsal-policy.v1"
        or not isinstance(required, list)
        or any(not isinstance(item, str) for item in required)
        or set(cast(list[object], required)) != set(REQUIRED_REPORT_SCHEMAS)
    ):
        _fail("REHEARSAL_REQUIRED_REPORTS_POLICY_INVALID")
    if payload.get("financial_scope_resilience") != {
        "schema": "release.financial-scope-resilience.v1",
        "partial_evidence_mode": "isolated_partial_financial_capture",
        "partial_financial_refresh": False,
        "universe_policy": "all_frozen_assets_classified",
        "integrity_failures": "block_release",
    }:
        _fail("REHEARSAL_FINANCIAL_SCOPE_POLICY_INVALID")


def _validate_bundle_resources(base: Path) -> None:
    """Enforce the governed total ciphertext budget independently of the builder."""
    policy = _release_policy().get("evidence_bundle")
    if (
        not isinstance(policy, dict)
        or type(policy.get("maximum_file_bytes")) is not int
        or type(policy.get("maximum_total_bytes")) is not int
        or not 0 < policy["maximum_file_bytes"] <= policy["maximum_total_bytes"]
    ):
        _fail("REHEARSAL_BUNDLE_RESOURCE_POLICY_INVALID")
    total = 0
    for path in base.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        size = path.stat().st_size
        total += size
        if size > policy["maximum_file_bytes"] or total > policy["maximum_total_bytes"]:
            _fail("REHEARSAL_BUNDLE_SIZE_LIMIT")


def _stage_environment_contract_policy() -> tuple[tuple[str, ...], tuple[str, ...], int, int, int]:
    """Read the governed stage/category projection without importing candidate application code."""

    value = _release_policy().get("stage_environment_contract")
    if not isinstance(value, dict):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_POLICY_INVALID")
    contract = cast(dict[str, Any], value)
    categories = contract.get("categories")
    stages = contract.get("stages")
    disk = contract.get("minimum_free_disk_bytes")
    prebuild_disk = contract.get("minimum_prebuild_free_disk_bytes")
    memory = contract.get("minimum_available_memory_bytes")
    if (
        contract.get("schema") != "release.s6-stage-environment-contract.v1"
        or not isinstance(categories, list)
        or not categories
        or any(not isinstance(item, str) for item in categories)
        or len(set(cast(list[str], categories))) != len(categories)
        or not isinstance(stages, list)
        or len(stages) < 3
        or any(not isinstance(item, str) for item in stages)
        or len(set(cast(list[str], stages))) != len(stages)
        or isinstance(disk, bool)
        or not isinstance(disk, int)
        or disk <= 0
        or isinstance(prebuild_disk, bool)
        or not isinstance(prebuild_disk, int)
        or prebuild_disk < disk
        or isinstance(memory, bool)
        or not isinstance(memory, int)
        or memory <= 0
    ):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_POLICY_INVALID")
    return (
        tuple(cast(list[str], categories)),
        tuple(cast(list[str], stages)),
        disk,
        prebuild_disk,
        memory,
    )


def _sha256(path: Path) -> str:
    try:
        raw = read_regular_file(path.parent, path.name, 64 * 1024 * 1024)
    except (OSError, RehearsalFileReadError):
        _fail("REHEARSAL_ARTIFACT_UNREADABLE")
    if not raw:
        _fail("REHEARSAL_ARTIFACT_EMPTY")
    return hashlib.sha256(raw).hexdigest()


def _github_token() -> str:
    token = github_token_from_environment()
    if token:
        return token
    try:
        result = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _github_request_bytes(url: str, *, require_token: bool, limit: int) -> bytes:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "AgomTradePro-release-rehearsal-validator",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = _github_token()
    if require_token and not token:
        _fail("REHEARSAL_GITHUB_TOKEN_UNAVAILABLE")
    request = urllib.request.Request(url, headers=headers)
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw: object = response.read(limit + 1)
    except (OSError, urllib.error.HTTPError, urllib.error.URLError):
        _fail("REHEARSAL_GITHUB_ATTESTATION_UNAVAILABLE")
    if not isinstance(raw, bytes) or not raw or len(raw) > limit:
        _fail("REHEARSAL_GITHUB_ATTESTATION_INVALID")
    return raw


def _load_github_json(url: str) -> dict[str, Any]:
    raw = _github_request_bytes(url, require_token=False, limit=1_048_576)
    try:
        payload: object = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError):
        _fail("REHEARSAL_GITHUB_ATTESTATION_INVALID")
    if not isinstance(payload, dict):
        _fail("REHEARSAL_GITHUB_ATTESTATION_INVALID")
    return cast(dict[str, Any], payload)


def _load_github_run(repository: str, run_id: int) -> dict[str, Any]:
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) is None:
        _fail("REHEARSAL_GITHUB_REPOSITORY_INVALID")
    if isinstance(run_id, bool) or run_id <= 0:
        _fail("REHEARSAL_GITHUB_RUN_INVALID")
    return _load_github_json(f"https://api.github.com/repos/{repository}/actions/runs/{run_id}")


def _load_github_junit_artifacts(
    repository: str,
    run_id: int,
    expected_candidate: str,
    *,
    now: datetime | None = None,
    validity_deadlines: list[datetime] | None = None,
) -> dict[str, bytes]:
    listing = _load_github_json(
        f"https://api.github.com/repos/{repository}/actions/runs/{run_id}/artifacts"
    )
    artifacts = listing.get("artifacts")
    if not isinstance(artifacts, list):
        _fail("REHEARSAL_GITHUB_ARTIFACT_INVALID")
    matches = [
        item
        for item in artifacts
        if isinstance(item, dict)
        and item.get("name") == REQUIRED_GITHUB_ARTIFACT
        and item.get("expired") is False
    ]
    if len(matches) != 1:
        _fail("REHEARSAL_GITHUB_ARTIFACT_MISSING")
    artifact = cast(dict[str, Any], matches[0])
    workflow_run = artifact.get("workflow_run")
    if (
        not isinstance(workflow_run, dict)
        or workflow_run.get("id") != run_id
        or workflow_run.get("head_sha") != expected_candidate
    ):
        _fail("REHEARSAL_GITHUB_ARTIFACT_CANDIDATE_MISMATCH")
    # Retain the provider's own expiry when supplied, even for a currently live ZIP.
    if artifact.get("expires_at") is not None:
        expires_at = _parse_datetime(artifact["expires_at"], "REHEARSAL_GITHUB_ARTIFACT_INVALID")
        if (now or datetime.now(UTC)) >= expires_at:
            _fail("REHEARSAL_GITHUB_ARTIFACT_EXPIRED")
        if validity_deadlines is not None:
            validity_deadlines.append(expires_at)
    archive_url = artifact.get("archive_download_url")
    if not isinstance(archive_url, str) or not archive_url.startswith("https://api.github.com/"):
        _fail("REHEARSAL_GITHUB_ARTIFACT_INVALID")
    archive = _github_request_bytes(archive_url, require_token=True, limit=10_485_760)
    expected_digest = artifact.get("digest")
    if (
        not isinstance(expected_digest, str)
        or expected_digest != f"sha256:{hashlib.sha256(archive).hexdigest()}"
    ):
        _fail("REHEARSAL_GITHUB_ARTIFACT_DIGEST_MISMATCH")
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            files: dict[str, bytes] = {}
            for member in bundle.infolist():
                name = Path(member.filename).name
                if name in REQUIRED_JUNIT_FILES:
                    if name in files or member.file_size > 5_242_880:
                        _fail("REHEARSAL_GITHUB_ARTIFACT_INVALID")
                    files[name] = bundle.read(member)
    except (OSError, RuntimeError, zipfile.BadZipFile):
        _fail("REHEARSAL_GITHUB_ARTIFACT_INVALID")
    if set(files) != REQUIRED_JUNIT_FILES:
        _fail("REHEARSAL_GITHUB_ARTIFACT_INCOMPLETE")
    return files


def _require_string(payload: dict[str, Any], key: str, code: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        _fail(code)
    return value


def _require_true(payload: dict[str, Any], key: str, code: str) -> None:
    if payload.get(key) is not True:
        _fail(code)


def _require_positive_int(payload: dict[str, Any], key: str, code: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        _fail(code)
    return value


def _require_nonnegative_int(payload: dict[str, Any], key: str, code: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _fail(code)
    return value


def _require_finite_number(
    payload: dict[str, Any], key: str, code: str, *, allow_zero: bool = False
) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(code)
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0 or (not allow_zero and parsed <= 0):
        _fail(code)
    return parsed


def _parse_datetime(value: object, code: str) -> datetime:
    if not isinstance(value, str):
        _fail(code)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        _fail(code)
    if parsed.utcoffset() is None:
        _fail(code)
    return parsed.astimezone(UTC)


def _validate_provider_identities(value: object) -> str:
    if not isinstance(value, list) or not 2 <= len(value) <= MAX_PROVIDER_IDENTITIES:
        _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
    normalized: list[dict[str, object]] = []
    roles: set[str] = set()
    identities: set[tuple[object, ...]] = set()
    for item in cast(list[object], value):
        if not isinstance(item, dict) or frozenset(item) not in {
            frozenset({"role", "provider_id", "source", "version", "endpoint_id"}),
            frozenset(
                {"role", "provider_id", "source", "version", "endpoint_id", "deployment_region"}
            ),
        }:
            _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
        identity_item = cast(dict[str, object], item)
        role = identity_item.get("role")
        provider_id = identity_item.get("provider_id")
        source = identity_item.get("source")
        version = identity_item.get("version")
        endpoint_id = identity_item.get("endpoint_id")
        deployment_region = identity_item.get("deployment_region")
        if (
            not isinstance(role, str)
            or PROVIDER_IDENTITY_TOKEN_PATTERN.fullmatch(role) is None
            or isinstance(provider_id, bool)
            or not isinstance(provider_id, int)
            or provider_id <= 0
            or not isinstance(source, str)
            or PROVIDER_IDENTITY_TOKEN_PATTERN.fullmatch(source) is None
            or not isinstance(version, str)
            or PROVIDER_IDENTITY_TOKEN_PATTERN.fullmatch(version) is None
            or not isinstance(endpoint_id, str)
            or PROVIDER_IDENTITY_TOKEN_PATTERN.fullmatch(endpoint_id) is None
        ):
            _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
        expected_route_role = f"{PROVIDER_ROUTE_ROLE_PREFIX}{provider_id}"
        expected_financial_route_role = f"{PROVIDER_FINANCIAL_ROUTE_ROLE_PREFIX}{provider_id}"
        if (
            role not in PROVIDER_CORE_ROLES
            and role != expected_route_role
            and role != expected_financial_route_role
        ):
            _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
        if role == expected_financial_route_role:
            if (
                source != "akshare_financial"
                or not isinstance(deployment_region, str)
                or re.fullmatch(r"[a-z0-9_.:-]{1,128}", deployment_region) is None
            ):
                _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
        elif deployment_region is not None:
            _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
        identity = (role, provider_id, source, version, endpoint_id)
        if role in roles or identity in identities:
            _fail("REHEARSAL_PROVIDER_IDENTITY_DUPLICATE")
        roles.add(role)
        identities.add(identity)
        normalized_identity: dict[str, object] = {
            "endpoint_id": endpoint_id,
            "provider_id": provider_id,
            "role": role,
            "source": source,
            "version": version,
        }
        if deployment_region is not None:
            normalized_identity["deployment_region"] = deployment_region
        normalized.append(normalized_identity)
    if not PROVIDER_CORE_ROLES.issubset(roles):
        _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _resolve_artifact(base: Path, reference: object, expected_sha: object) -> Path:
    if not isinstance(reference, str) or not reference.strip():
        _fail("REHEARSAL_ARTIFACT_REFERENCE_INVALID")
    if not isinstance(expected_sha, str) or SHA256_PATTERN.fullmatch(expected_sha) is None:
        _fail("REHEARSAL_ARTIFACT_DIGEST_INVALID")
    relative = Path(reference)
    if relative.is_absolute() or relative.drive or ".." in relative.parts or "\\" in reference:
        _fail("REHEARSAL_ARTIFACT_REFERENCE_INVALID")
    unresolved = base.resolve()
    for part in relative.parts:
        unresolved /= part
        if unresolved.is_symlink():
            _fail("REHEARSAL_ARTIFACT_REFERENCE_INVALID")
    path = unresolved.resolve()
    try:
        path.relative_to(base.resolve())
    except ValueError:
        _fail("REHEARSAL_ARTIFACT_REFERENCE_INVALID")
    if _sha256(path) != expected_sha:
        _fail("REHEARSAL_ARTIFACT_DIGEST_MISMATCH")
    return path


def _validate_common_report(
    *,
    report: dict[str, Any],
    kind: str,
    expected_candidate: str,
    expected_image_id: str,
    expected_date: str,
    expected_universe: str,
    expected_provider_digest: str,
    now: datetime,
    max_age: timedelta,
    validity_deadlines: list[datetime] | None = None,
) -> None:
    if report.get("schema") != REQUIRED_REPORT_SCHEMAS[kind]:
        _fail("REHEARSAL_REPORT_SCHEMA_INVALID")
    if report.get("kind") != kind:
        _fail("REHEARSAL_REPORT_KIND_MISMATCH")
    if report.get("candidate_sha") != expected_candidate:
        _fail("REHEARSAL_CANDIDATE_MISMATCH")
    if kind in IMAGE_BOUND_REPORTS and (
        report.get("candidate_image_id") != expected_image_id
        or report.get("candidate_source_attestation") != "image_release_manifest"
    ):
        _fail("REHEARSAL_REPORT_IMAGE_MISMATCH")
    if report.get("target_trade_date") != expected_date:
        _fail("REHEARSAL_TARGET_DATE_MISMATCH")
    if report.get("universe_sha256") != expected_universe:
        _fail("REHEARSAL_UNIVERSE_MISMATCH")
    partial_financial = (
        kind == "financial_scope_capacity"
        and report.get("outcome") == "partial"
        and report.get("capabilities") == {"financial_refresh": False}
    )
    if report.get("outcome") != "success" and not partial_financial:
        _fail("REHEARSAL_REPORT_NOT_SUCCESSFUL")
    expected_mode = (
        "isolated_partial_financial_capture" if partial_financial else REQUIRED_EVIDENCE_MODES[kind]
    )
    if report.get("evidence_mode") != expected_mode:
        _fail("REHEARSAL_EVIDENCE_MODE_INVALID")
    if report.get("provider_identities_sha256") != expected_provider_digest:
        _fail("REHEARSAL_PROVIDER_MISMATCH")
    provider_identities = report.get("provider_identities")
    if provider_identities is None:
        if kind not in PROVIDER_IDENTITY_DIGEST_ONLY_REPORTS:
            _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
    elif _validate_provider_identities(provider_identities) != expected_provider_digest:
        _fail("REHEARSAL_PROVIDER_MISMATCH")
    started = _parse_datetime(report.get("started_at"), "REHEARSAL_TIME_INVALID")
    finished = _parse_datetime(report.get("finished_at"), "REHEARSAL_TIME_INVALID")
    if finished < started or finished > now + timedelta(minutes=5):
        _fail("REHEARSAL_TIME_INVALID")
    if now - finished > max_age:
        _fail("REHEARSAL_EVIDENCE_STALE")
    if validity_deadlines is not None:
        validity_deadlines.append(finished + max_age)


def _validate_stage_environment_matrix(
    report: dict[str, Any],
    expected_stages: tuple[str, ...],
    categories: tuple[str, ...],
    minimum_disk_bytes: int,
    minimum_memory_bytes: int,
) -> None:
    """Validate one complete, passing stage-by-category contract matrix."""

    if report.get("categories") != list(categories):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_CATEGORIES_INVALID")
    if report.get("stages") != list(expected_stages) or report.get("issues") != []:
        _fail("REHEARSAL_STAGE_ENVIRONMENT_RESULT_INVALID")
    raw_matrix = report.get("matrix")
    if not isinstance(raw_matrix, list) or len(raw_matrix) != len(expected_stages) * len(
        categories
    ):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_MATRIX_INVALID")
    expected_cells = {(stage, category) for stage in expected_stages for category in categories}
    observed_cells: set[tuple[str, str]] = set()
    for raw_cell in cast(list[object], raw_matrix):
        if not isinstance(raw_cell, dict) or set(raw_cell) != {
            "stage",
            "category",
            "outcome",
            "codes",
        }:
            _fail("REHEARSAL_STAGE_ENVIRONMENT_MATRIX_INVALID")
        cell = cast(dict[str, Any], raw_cell)
        stage = cell.get("stage")
        category = cell.get("category")
        if not isinstance(stage, str) or not isinstance(category, str):
            _fail("REHEARSAL_STAGE_ENVIRONMENT_MATRIX_INVALID")
        key = (stage, category)
        if (
            key not in expected_cells
            or key in observed_cells
            or cell.get("outcome") != "pass"
            or cell.get("codes") != []
        ):
            _fail("REHEARSAL_STAGE_ENVIRONMENT_MATRIX_INVALID")
        observed_cells.add(key)
    if observed_cells != expected_cells:
        _fail("REHEARSAL_STAGE_ENVIRONMENT_MATRIX_INVALID")

    observations = report.get("observations")
    if not isinstance(observations, dict):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID")
    observed = cast(dict[str, Any], observations)
    _parse_datetime(observed.get("observed_at"), "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID")
    free_disk = _require_nonnegative_int(
        observed,
        "free_disk_bytes",
        "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID",
    )
    required_disk = _require_nonnegative_int(
        observed,
        "minimum_free_disk_bytes",
        "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID",
    )
    available_memory = _require_nonnegative_int(
        observed,
        "available_memory_bytes",
        "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID",
    )
    build_timeout = _require_finite_number(
        observed,
        "build_timeout_seconds",
        "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID",
    )
    stage_timeout = _require_finite_number(
        observed,
        "stage_timeout_seconds",
        "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID",
    )
    provider_timeout = _require_finite_number(
        observed,
        "provider_timeout_seconds",
        "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID",
    )
    task_deadline = _require_finite_number(
        observed,
        "task_deadline_seconds",
        "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID",
    )
    lock_wait = _require_finite_number(
        observed,
        "lock_wait_limit_seconds",
        "REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID",
    )
    if (
        required_disk != minimum_disk_bytes
        or free_disk < minimum_disk_bytes
        or available_memory < minimum_memory_bytes
        or provider_timeout > stage_timeout
        or task_deadline > stage_timeout
        or lock_wait > task_deadline
        or build_timeout <= 0
    ):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_OBSERVATIONS_INVALID")


def _validate_stage_environment_preflight(
    report: dict[str, Any],
    report_root: Path,
    expected_candidate: str,
    expected_github_repository: str,
    expected_github_run_id: int,
) -> None:
    """Bind both host prebuild and candidate runtime environment gates into release evidence."""

    categories, stages, minimum_disk, minimum_prebuild_disk, minimum_memory = (
        _stage_environment_contract_policy()
    )
    candidate_stages = stages[2:]
    _validate_stage_environment_matrix(
        report, candidate_stages, categories, minimum_disk, minimum_memory
    )
    prebuild_ref = report.get("prebuild_report")
    if not isinstance(prebuild_ref, dict):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_PREBUILD_REFERENCE_INVALID")
    reference = cast(dict[str, Any], prebuild_ref)
    prebuild_path = _resolve_artifact(report_root, reference.get("path"), reference.get("sha256"))
    prebuild = _read_json(prebuild_path, "REHEARSAL_STAGE_ENVIRONMENT_PREBUILD_REPORT_INVALID")
    if (
        prebuild.get("schema") != "release.s6-stage-environment-preflight.v1"
        or prebuild.get("outcome") != "pass"
    ):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_PREBUILD_REPORT_INVALID")
    _validate_stage_environment_matrix(
        prebuild, stages[:2], categories, minimum_prebuild_disk, minimum_memory
    )
    try:
        docker_build_policy = load_docker_build_policy(RELEASE_POLICY_PATH)
    except ValueError:
        _fail("REHEARSAL_DOCKER_BUILDER_POLICY_INVALID")
    prebuild_observations = prebuild.get("observations")
    if (
        not isinstance(prebuild_observations, dict)
        or prebuild_observations.get("docker_build_policy") != docker_build_policy.to_dict()
    ):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_DOCKER_BUILDER_INVALID")
    github_credentials = prebuild_observations.get("github_ci_credentials")
    if not isinstance(github_credentials, dict) or set(github_credentials) != {
        "status",
        "source",
        "repository",
        "run_id",
        "head_sha",
    }:
        _fail("REHEARSAL_STAGE_ENVIRONMENT_GITHUB_CREDENTIALS_INVALID")
    github_payload = cast(dict[str, object], github_credentials)
    if (
        github_payload.get("status") != "verified"
        or github_payload.get("source") != "explicit_environment"
        or github_payload.get("repository") != expected_github_repository
        or github_payload.get("run_id") != expected_github_run_id
        or github_payload.get("head_sha") != expected_candidate
        or report.get("github_repository") != expected_github_repository
        or report.get("github_run_id") != expected_github_run_id
    ):
        _fail("REHEARSAL_STAGE_ENVIRONMENT_GITHUB_CREDENTIALS_INVALID")
    try:
        parse_docker_build_observation(report.get("docker_builder"), docker_build_policy)
    except ValueError:
        _fail("REHEARSAL_STAGE_ENVIRONMENT_DOCKER_BUILDER_INVALID")


def _validate_isolated_database_migrations(report: dict[str, Any]) -> None:
    """Require exact, secret-free migration evidence for one disposable database."""
    if set(report) != ISOLATED_DATABASE_MIGRATION_FIELDS:
        _fail("REHEARSAL_DATABASE_MIGRATION_FIELDS_INVALID")
    if (
        report.get("candidate_source_attestation") != "image_release_manifest"
        or report.get("evidence_mode") != "isolated_postgresql_migrations"
        or report.get("migration_command") != MIGRATION_COMMAND
        or report.get("migrator_database_role") != MIGRATOR_DATABASE_ROLE
        or not isinstance(report.get("database_name"), str)
        or DATABASE_NAME_PATTERN.fullmatch(cast(str, report.get("database_name"))) is None
        or not isinstance(report.get("database_host"), str)
        or DATABASE_HOST_PATTERN.fullmatch(cast(str, report.get("database_host"))) is None
        or not _is_ip_address(report.get("database_address"))
        or type(report.get("database_port")) is not int
        or not 1 <= cast(int, report.get("database_port")) <= 65535
        or not isinstance(report.get("database_container_id"), str)
        or SHA256_PATTERN.fullmatch(cast(str, report.get("database_container_id"))) is None
    ):
        _fail("REHEARSAL_DATABASE_MIGRATION_IDENTITY_INVALID")

    migration_lists: list[list[str]] = []
    for key in ("pending_before", "pending_after", "applied_migrations"):
        raw = report.get(key)
        if not isinstance(raw, list) or any(
            not isinstance(name, str) or MIGRATION_NAME_PATTERN.fullmatch(name) is None
            for name in raw
        ):
            _fail("REHEARSAL_DATABASE_MIGRATION_PENDING_INVALID")
        names = cast(list[str], raw)
        if names != sorted(set(names)):
            _fail("REHEARSAL_DATABASE_MIGRATION_PENDING_INVALID")
        migration_lists.append(names)
    pending_before, pending_after, applied_migrations = migration_lists
    if pending_after or applied_migrations != pending_before:
        _fail("REHEARSAL_DATABASE_MIGRATION_PENDING_INVALID")


def _validate_financial_scope_authorization(
    report: dict[str, Any],
    *,
    source: dict[str, Any],
    expected_release_asset_codes: tuple[str, ...],
    migration_report: dict[str, Any],
    financial_slice_report: dict[str, Any],
    now: datetime,
    validity_deadlines: list[datetime],
) -> None:
    """Bind the pre-egress owner event to the later full-scope source report."""

    database = report.get("database")
    authorization = report.get("authorization")
    binding = report.get("binding")
    universe = report.get("universe")
    budget = report.get("budget")
    if (
        not isinstance(database, dict)
        or database.get("vendor") != "postgresql"
        or database.get("scope") != "disposable"
        or database.get("release_rehearsal_guard") is not True
        or DATABASE_NAME_PATTERN.fullmatch(str(database.get("name") or "")) is None
        or DATABASE_HOST_PATTERN.fullmatch(str(database.get("host") or "")) is None
        or SHA256_PATTERN.fullmatch(str(database.get("isolation_attestation_sha256") or "")) is None
        or not isinstance(authorization, dict)
        or authorization.get("mode") != "personal_system_owner"
        or authorization.get("recorded_by") != S6_PERSONAL_SYSTEM_RECORDER
        or not isinstance(authorization.get("approved_by"), str)
        or not authorization.get("approved_by")
        or not isinstance(authorization.get("approval_id"), str)
        or not authorization.get("approval_id")
        or not isinstance(authorization.get("owner_event_id"), str)
        or not authorization.get("owner_event_id")
        or SHA256_PATTERN.fullmatch(str(authorization.get("approval_receipt_sha256") or "")) is None
        or SHA256_PATTERN.fullmatch(str(authorization.get("record_sha256") or "")) is None
        or not isinstance(binding, dict)
        or type(binding.get("provider_id")) is not int
        or cast(int, binding.get("provider_id")) <= 0
        or SHA256_PATTERN.fullmatch(str(binding.get("provider_identity_sha256") or "")) is None
        or SHA256_PATTERN.fullmatch(str(binding.get("contract_sha256") or "")) is None
        or SHA256_PATTERN.fullmatch(str(binding.get("parser_sha256") or "")) is None
        or not isinstance(universe, dict)
        or universe.get("sha256") != report.get("universe_sha256")
        or type(universe.get("asset_count")) is not int
        or cast(int, universe.get("asset_count")) <= 0
        or not isinstance(budget, dict)
        or budget.get("maximum_logical_requests") != cast(int, universe.get("asset_count")) * 2
        or budget.get("maximum_physical_attempts") != cast(int, universe.get("asset_count")) * 4
        or budget.get("maximum_rows_per_asset") != 200
        or report.get("provider_request_count") != 0
        or report.get("fact_writes") != 0
        or report.get("publication_writes") != 0
        or report.get("production_writes") != 0
        or report.get("production_manifest_review_satisfied") is not False
    ):
        _fail("REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_INVALID")
    approved_at = _parse_datetime(
        authorization.get("approved_at"),
        "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_INVALID",
    )
    expires_at = _parse_datetime(
        authorization.get("expires_at"),
        "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_INVALID",
    )
    invalid = "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_INVALID"
    authorization_finished = _parse_datetime(report.get("finished_at"), invalid)
    started = _parse_datetime(source.get("started_at"), invalid)
    finished = _parse_datetime(source.get("finished_at"), invalid)
    if (
        not approved_at <= now < expires_at
        or expires_at - approved_at > S6_SCOPE_AUTHORIZATION_LIFETIME
        or not approved_at <= authorization_finished <= started <= finished < expires_at
    ):
        _fail(invalid)
    # Reconstruct the S6 issuer's exact intent, then the record including its receipt.
    # These fingerprints do not replace the live owner event or revocation check.
    try:
        owner, record = build_s6_personal_system_authorization_record(
            binding=FinancialScopeDiscoveryBinding(
                candidate_sha=report["candidate_sha"], **binding
            ),
            asset_codes=expected_release_asset_codes,
            approved_by=authorization["approved_by"],
            approval_id=authorization["approval_id"],
            event_id=authorization["owner_event_id"],
            approved_at=approved_at,
            expires_at=expires_at,
        )
    except (FinancialScopeDiscoveryError, TypeError):
        _fail(invalid)
    if (
        owner.receipt_sha256 != authorization["approval_receipt_sha256"]
        or canonical_sha256(record) != authorization["record_sha256"]
        or canonical_sha256(record["universe"]) != canonical_sha256(universe)
        or canonical_sha256(record["budget"]) != canonical_sha256(budget)
    ):
        _fail(invalid)
    source_authorization = source.get("authorization")
    source_binding = source.get("binding")
    source_database = source.get("database")
    financial_slice_database = financial_slice_report.get("database")
    if (
        source_authorization
        != {
            "approval_id": authorization.get("approval_id"),
            "owner_event_id": authorization.get("owner_event_id"),
            "owner_receipt_sha256": authorization.get("approval_receipt_sha256"),
        }
        or source_binding != binding
        or source_database != database
        or migration_report.get("database_name") != database.get("name")
        or migration_report.get("database_host") != database.get("host")
        or not isinstance(financial_slice_database, dict)
        or financial_slice_database.get("name") != database.get("name")
        or financial_slice_database.get("host") != database.get("host")
    ):
        _fail("REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_SOURCE_MISMATCH")
    validity_deadlines.append(expires_at)


def _is_ip_address(value: object) -> bool:
    """Return whether a secret-free report value is a syntactically valid IP address."""
    if not isinstance(value, str):
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _validate_receipt_identity(
    receipt: dict[str, Any],
    *,
    expected_candidate: str,
    expected_image_id: str,
    expected_date: str,
    expected_universe: str,
    expected_provider_digest: str,
    accepted_outcomes: tuple[str, ...] = ("success",),
) -> None:
    if receipt.get("candidate_sha") != expected_candidate:
        _fail("REHEARSAL_RECEIPT_CANDIDATE_MISMATCH")
    if receipt.get("target_trade_date") != expected_date:
        _fail("REHEARSAL_RECEIPT_DATE_MISMATCH")
    if receipt.get("universe_sha256") != expected_universe:
        _fail("REHEARSAL_RECEIPT_UNIVERSE_MISMATCH")
    if receipt.get("provider_identities_sha256") != expected_provider_digest:
        _fail("REHEARSAL_RECEIPT_PROVIDER_MISMATCH")
    if receipt.get("candidate_image_id") != expected_image_id:
        _fail("REHEARSAL_RECEIPT_IMAGE_MISMATCH")
    if receipt.get("candidate_source_attestation") != "image_release_manifest":
        _fail("REHEARSAL_RECEIPT_IMAGE_MISMATCH")
    if receipt.get("outcome") not in accepted_outcomes:
        _fail("REHEARSAL_RECEIPT_NOT_SUCCESSFUL")


def _validated_policy_evidence(
    value: object,
    *,
    error_code: str = "REHEARSAL_POLICY_EVIDENCE_INVALID",
) -> _ValidatedPolicyEvidence:
    """Recompute policy content hash and identity from its canonical JSON snapshot."""

    if not isinstance(value, dict) or set(value) != {"content", "content_sha256", "identity"}:
        _fail(error_code)
    snapshot = cast(dict[str, Any], value)
    content_value = snapshot.get("content")
    if not isinstance(content_value, dict):
        _fail(error_code)
    content = cast(dict[str, Any], content_value)
    expected_keys = {
        "encoding",
        "dataset_key",
        "contract_version",
        "schema_version",
        "policy_version",
        "minimum_coverage_ratio",
        "allow_partial",
        "conflict_action",
        "required_evidence",
        "retention_days",
    }
    ratio = content.get("minimum_coverage_ratio")
    version = content.get("policy_version")
    evidence = content.get("required_evidence")
    if (
        set(content) != expected_keys
        or content.get("encoding") != "publication-policy-v1"
        or content.get("dataset_key") != "equity.valuation.fact"
        or not isinstance(content.get("contract_version"), str)
        or not cast(str, content.get("contract_version")).strip()
        or not isinstance(content.get("schema_version"), str)
        or not cast(str, content.get("schema_version")).strip()
        or not isinstance(version, str)
        or not version
        or len(version) > 40
        or ":" in version
        or any(character.isspace() for character in version)
        or isinstance(ratio, bool)
        or not isinstance(ratio, (int, float))
        or not math.isfinite(float(ratio))
        or not 0 <= float(ratio) <= 1
        or type(content.get("allow_partial")) is not bool
        or content.get("conflict_action") not in {"block", "quarantine", "prefer_governed_source"}
        or not isinstance(evidence, list)
        or not evidence
        or any(not isinstance(item, str) or not item.strip() for item in evidence)
        or len(evidence) != len(set(evidence))
        or type(content.get("retention_days")) is not int
        or cast(int, content.get("retention_days")) <= 0
    ):
        _fail(error_code)
    try:
        raw = json.dumps(
            content,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        _fail(error_code)
    digest = hashlib.sha256(raw).hexdigest()
    contract_version = cast(str, content["contract_version"])
    schema_version = cast(str, content["schema_version"])
    identity = (
        f"{contract_version}:{schema_version}" if version == "legacy" else f"p2:{version}:{digest}"
    )
    if snapshot.get("content_sha256") != digest or snapshot.get("identity") != identity:
        _fail(error_code)
    return _ValidatedPolicyEvidence(
        snapshot=snapshot,
        identity=identity,
        content_sha256=digest,
        minimum_coverage_ratio=float(ratio),
        allow_partial=cast(bool, content["allow_partial"]),
        uses_versioned_evidence=version != "legacy",
    )


def _validate_policy_fields(
    payload: dict[str, Any],
    evidence: _ValidatedPolicyEvidence,
    *,
    error_code: str,
) -> None:
    """Require duplicated policy summary fields to match canonical policy content."""

    if (
        payload.get("valuation_policy_identity") != evidence.identity
        or payload.get("valuation_policy_sha256") != evidence.content_sha256
        or payload.get("valuation_minimum_coverage_ratio") != evidence.minimum_coverage_ratio
    ):
        _fail(error_code)


def _replay_number(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) < 0
    ):
        _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
    return float(value)


def _read_tushare_response_rows(path: Path) -> list[dict[str, object]]:
    payload = _read_json(path, "REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
    data = payload.get("data")
    if payload.get("code") != 0 or not isinstance(data, dict):
        _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
    fields = data.get("fields")
    items = data.get("items")
    if (
        not isinstance(fields, list)
        or not fields
        or any(not isinstance(field, str) or not field for field in fields)
        or len(set(fields)) != len(fields)
        or not isinstance(items, list)
    ):
        _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
    rows: list[dict[str, object]] = []
    for item in cast(list[object], items):
        if not isinstance(item, list) or len(item) != len(fields):
            _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
        rows.append(dict(zip(cast(list[str], fields), cast(list[object], item), strict=True)))
    return rows


def _read_tencent_response_rows(path: Path) -> list[dict[str, object]]:
    try:
        body = read_regular_file(path.parent, path.name, 16 * 1024 * 1024)
        decoded = body.decode("gb18030", errors="strict")
    except (OSError, UnicodeError, RehearsalFileReadError):
        _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    pattern = re.compile(r'^v_((?:sh|sz|bj)([0-9]{6}))="([^"]*)";$')
    for raw_line in decoded.splitlines():
        match = pattern.fullmatch(raw_line.strip())
        if match is None:
            _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
        symbol, numeric, payload = match.groups()
        suffix = {"sh": "SH", "sz": "SZ", "bj": "BJ"}.get(symbol[:2])
        asset_code = f"{numeric}.{suffix}" if suffix is not None else ""
        fields = payload.split("~")
        if asset_code in seen or len(fields) <= 46:
            _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
        seen.add(asset_code)
        timestamp = fields[30]
        try:
            observed = datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(
                tzinfo=ZoneInfo("Asia/Shanghai")
            )
        except ValueError:
            _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
        row: dict[str, object] = {
            "ts_code": asset_code,
            "trade_date": observed.strftime("%Y%m%d"),
            "observed_at": observed.isoformat(),
        }
        for field, index in (("pe_ttm", 39), ("pb", 46), ("total_mv", 45), ("circ_mv", 44)):
            raw = fields[index]
            if raw in {"", "-"}:
                row[field] = None
                continue
            try:
                value = float(raw)
            except ValueError:
                _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
            if not math.isfinite(value) or (field in {"total_mv", "circ_mv"} and value < 0):
                _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
            row[field] = value
        rows.append(row)
    if not rows:
        _fail("REHEARSAL_REPLAY_RESPONSE_BODY_INVALID")
    return rows


def _read_provider_response_rows(path: Path, provider_format: str) -> list[dict[str, object]]:
    if provider_format == TUSHARE_PROVIDER_FORMAT:
        return _read_tushare_response_rows(path)
    if provider_format == TENCENT_PROVIDER_FORMAT:
        return _read_tencent_response_rows(path)
    _fail("REHEARSAL_REPLAY_RESPONSE_BINDING_INVALID")


def _validate_unit_contract_artifact(
    payload: dict[str, Any],
    *,
    expected_candidate: str,
    expected_provider_digest: str,
    expected_contracts: dict[str, dict[str, tuple[str, str, float, bool]]],
) -> None:
    if (
        payload.get("schema") != "release.provider-unit-contract.v1"
        or payload.get("candidate_sha") != expected_candidate
        or payload.get("provider_identities_sha256") != expected_provider_digest
    ):
        _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
    _require_string(payload, "source_reference", "REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
    datasets = payload.get("datasets")
    if not isinstance(datasets, dict) or set(datasets) != set(expected_contracts):
        _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
    for dataset, expected_fields in expected_contracts.items():
        values = datasets.get(dataset)
        if not isinstance(values, list) or len(values) != len(expected_fields):
            _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
        observed: dict[str, tuple[object, object, object]] = {}
        for value in cast(list[object], values):
            if not isinstance(value, dict):
                _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
            record = cast(dict[str, object], value)
            if set(record) != {"field", "raw_unit", "canonical_unit", "multiplier"}:
                _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
            field = record.get("field")
            if not isinstance(field, str) or field in observed:
                _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
            observed[field] = (
                record.get("raw_unit"),
                record.get("canonical_unit"),
                record.get("multiplier"),
            )
        if set(observed) != set(expected_fields):
            _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
        for field, (raw_unit, canonical_unit, multiplier, _allow_zero) in expected_fields.items():
            observed_raw, observed_canonical, observed_multiplier = observed[field]
            if (
                observed_raw != raw_unit
                or observed_canonical != canonical_unit
                or isinstance(observed_multiplier, bool)
                or not isinstance(observed_multiplier, (int, float))
                or float(observed_multiplier) != multiplier
            ):
                _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")


def _validate_unit_observations(
    receipt: dict[str, Any],
    *,
    dataset: str,
    expected_sample: list[str],
    expected_date: str,
    response_rows_by_hash: dict[str, list[dict[str, object]]],
    expected_fields: dict[str, tuple[str, str, float, bool]],
) -> None:
    observations = receipt.get("observations")
    if not isinstance(observations, list) or len(observations) != len(expected_sample):
        _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
    observed_assets: set[str] = set()
    receipt_observed_at = receipt.get("source_observed_at")
    for value in cast(list[object], observations):
        if not isinstance(value, dict):
            _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
        observation = cast(dict[str, object], value)
        asset_code = observation.get("asset_code")
        body_sha = observation.get("body_sha256")
        if (
            not isinstance(asset_code, str)
            or asset_code in observed_assets
            or asset_code not in expected_sample
            or not isinstance(body_sha, str)
            or body_sha not in response_rows_by_hash
        ):
            _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
        observed_assets.add(asset_code)
        source_observed = _parse_datetime(
            observation.get("source_observed_at"), "REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID"
        )
        transport_received = _parse_datetime(
            observation.get("transport_received_at"),
            "REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID",
        )
        normalization_completed = _parse_datetime(
            observation.get("normalization_completed_at"),
            "REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID",
        )
        if (
            source_observed.astimezone(ZoneInfo("Asia/Shanghai")).date()
            != date.fromisoformat(expected_date)
            or not source_observed <= transport_received <= normalization_completed
            or observation.get("response_completed_at")
            != observation.get("normalization_completed_at")
        ):
            _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
        units = observation.get("units")
        if not isinstance(units, list) or len(units) != len(expected_fields):
            _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
        units_by_field: dict[str, dict[str, object]] = {}
        for unit_value in cast(list[object], units):
            if not isinstance(unit_value, dict):
                _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
            unit = cast(dict[str, object], unit_value)
            field = unit.get("field")
            if not isinstance(field, str) or field in units_by_field:
                _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
            units_by_field[field] = unit
        if set(units_by_field) != set(expected_fields):
            _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
        source_rows = [
            row
            for row in response_rows_by_hash[body_sha]
            if row.get("ts_code") == asset_code
            and row.get("trade_date") == expected_date.replace("-", "")
        ]
        if len(source_rows) != 1:
            _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
        source_row = source_rows[0]
        if not _source_observation_matches_response(
            source_observed,
            response_observed_at=source_row.get("observed_at"),
            receipt_observed_at=receipt_observed_at,
        ):
            _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
        for field, (raw_unit, canonical_unit, multiplier, allow_zero) in expected_fields.items():
            unit = units_by_field[field]
            observed_multiplier = _replay_number(unit.get("multiplier"))
            raw = _replay_number(unit.get("raw"))
            canonical = _replay_number(unit.get("canonical"))
            response_raw = _replay_number(source_row.get(field))
            if (
                unit.get("raw_unit") != raw_unit
                or unit.get("canonical_unit") != canonical_unit
                or observed_multiplier != multiplier
                or not math.isclose(response_raw, raw, rel_tol=1e-12, abs_tol=1e-12)
                or (not allow_zero and (raw <= 0 or canonical <= 0))
                or not math.isclose(
                    float(Decimal(str(raw)) * Decimal(str(multiplier))),
                    canonical,
                    rel_tol=1e-12,
                    abs_tol=1e-9,
                )
            ):
                _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")
    if observed_assets != set(expected_sample):
        _fail("REHEARSAL_REPLAY_UNIT_OBSERVATION_INVALID")


def _provider_settings_digest(payload: dict[str, Any]) -> str:
    """Recompute the producer's canonical provider settings digest."""

    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_policy_parity(
    report: dict[str, Any],
    report_dir: Path,
    *,
    expected_raw_file_sha256: str,
    expected_canonical_payload_sha256: str,
) -> None:
    """Bind both snapshot hashes and require a passing route gate."""

    del report_dir
    settings = report.get("provider_settings")
    if not isinstance(settings, dict) or any(not isinstance(key, str) for key in settings):
        _fail("REHEARSAL_POLICY_SETTINGS_INVALID")
    raw_digest = report.get("provider_settings_raw_file_sha256")
    canonical_digest = report.get("provider_settings_canonical_payload_sha256")
    if (
        not isinstance(raw_digest, str)
        or SHA256_PATTERN.fullmatch(raw_digest) is None
        or not isinstance(canonical_digest, str)
        or SHA256_PATTERN.fullmatch(canonical_digest) is None
    ):
        _fail("REHEARSAL_POLICY_SETTINGS_INVALID")
    if (
        raw_digest != expected_raw_file_sha256
        or canonical_digest != expected_canonical_payload_sha256
        or _provider_settings_digest(cast(dict[str, Any], settings)) != canonical_digest
    ):
        _fail("REHEARSAL_POLICY_SETTINGS_MISMATCH")
    preflight = report.get("preflight")
    if not isinstance(preflight, dict):
        _fail("REHEARSAL_POLICY_PARITY_INVALID")
    if (
        preflight.get("name") != "provider_policy_and_routes"
        or preflight.get("status") != "pass"
        or preflight.get("blocked_codes") not in ([], ())
    ):
        _fail("REHEARSAL_POLICY_PARITY_NOT_PASS")
    evidence = preflight.get("evidence")
    if not isinstance(evidence, dict):
        _fail("REHEARSAL_POLICY_PARITY_INVALID")
    if evidence.get("provider_settings_sha256") != canonical_digest:
        _fail("REHEARSAL_POLICY_SETTINGS_MISMATCH")
    provider_identities = report.get("provider_identities")
    if not isinstance(provider_identities, list):
        _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
    identity_rows = cast(list[object], provider_identities)
    if not isinstance(evidence.get("preferred_route"), str) or not evidence["preferred_route"]:
        _fail("REHEARSAL_POLICY_PARITY_INVALID")
    probe_count = evidence.get("probe_asset_count")
    if isinstance(probe_count, bool) or not isinstance(probe_count, int) or probe_count <= 0:
        _fail("REHEARSAL_POLICY_PARITY_INVALID")
    capabilities = evidence.get("route_capabilities")
    if not isinstance(capabilities, list) or not capabilities:
        _fail("REHEARSAL_POLICY_PARITY_INVALID")
    for capability in cast(list[object], capabilities):
        if not isinstance(capability, dict):
            _fail("REHEARSAL_POLICY_PARITY_INVALID")
        capability_payload = cast(dict[str, Any], capability)
        provider_id = capability_payload.get("provider_id")
        source_type = capability_payload.get("source_type")
        if (
            not isinstance(capability_payload.get("route"), str)
            or isinstance(provider_id, bool)
            or not isinstance(provider_id, int)
            or provider_id <= 0
            or not isinstance(source_type, str)
            or not source_type
            or any(
                not isinstance(capability_payload.get(key), bool)
                for key in (
                    "batch_preparation",
                    "audited_per_asset_fetch",
                    "provider_identity",
                )
            )
        ):
            _fail("REHEARSAL_POLICY_PARITY_INVALID")
        if not any(
            isinstance(identity, dict)
            and identity.get("provider_id") == provider_id
            and (
                identity.get("source") == source_type
                or (
                    identity.get("role")
                    in {"valuation", f"{PROVIDER_ROUTE_ROLE_PREFIX}{provider_id}"}
                    and identity.get("source") == "tencent"
                    and source_type == "akshare"
                )
            )
            for identity in identity_rows
        ):
            _fail("REHEARSAL_PROVIDER_MISMATCH")


def _validate_quote_adjustment(
    probe: dict[str, Any],
    original: list[str],
    ranked: list[str],
    capacity: _ValidatedCapacityEvidence,
) -> tuple[list[str], int | None]:
    """Recompute the exact quote draw independently from capacity-confirmed halts."""
    if "quote_sample_adjustment" not in probe:
        return original, None
    change = probe["quote_sample_adjustment"]
    invalid = "REHEARSAL_REPLAY_SUSPENSION_MISMATCH"
    if not isinstance(change, dict):
        _fail(invalid)
    index = change.get("receipt_index")
    halted = set(capacity.excluded_asset_codes)
    if (
        type(index) is not int
        or index < 0
        or not halted.intersection(original)
        or capacity.excluded_asset_reasons
        != tuple((code, QUOTE_FULL_DAY_SUSPENSION_REASON) for code in sorted(halted))
    ):
        _fail(invalid)
    groups: dict[str, str] = {}
    for code in ranked:
        if code not in halted:
            groups.setdefault(code.rsplit(".", 1)[-1], code)
    picks = set(groups.values())
    for code in ranked:
        if len(picks) == len(original):
            break
        if code not in halted:
            picks.add(code)
    final = sorted(picks)
    if (
        len(final) != len(original)
        or set(groups) != {code.rsplit(".", 1)[-1] for code in original}
        or not set(original).difference(halted).issubset(picks)
        or change
        != {
            "original_sample": original,
            "suspended_codes": sorted(halted),
            "replacements": sorted(picks.difference(original)),
            "receipt_index": index,
        }
        or probe.get("sample_size") != len(final)
        or probe.get("sample_sha256")
        != hashlib.sha256(json.dumps(final, separators=(",", ":")).encode()).hexdigest()
    ):
        _fail(invalid)
    return final, index


def _validate_halt_response(
    base: Path,
    artifact: dict[str, object],
    receipt: dict[str, object],
    index: int,
    expected_date: str,
    suspended: tuple[str, ...],
) -> None:
    """Bind a separate suspend_d response to the target day and every missing quote."""
    invalid = "REHEARSAL_REPLAY_SUSPENSION_MISMATCH"
    if (
        artifact.get("sample_codes") != list(suspended)
        or type(artifact.get("receipt_index")) is not int
        or artifact.get("receipt_index") != index
        or receipt.get("error_code") != ""
        or receipt.get("status_code") != 200
        or any(
            artifact.get(k) != receipt.get(k)
            for k in (
                "host",
                "path_sha256",
                "method",
                "started_at",
                "finished_at",
                "status_code",
                "body_bytes",
            )
        )
    ):
        _fail(invalid)
    path = _resolve_artifact(base, artifact.get("path"), artifact.get("body_sha256"))
    envelope = _read_json(path, invalid, maximum=8_000_000)
    data = envelope.get("data")
    if (
        type(envelope.get("code")) is not int
        or envelope.get("code") != 0
        or envelope.get("msg") not in (None, "")
        or not isinstance(data, dict)
        or data.get("has_more", False) is not False
        or path.stat().st_size != receipt.get("body_bytes")
    ):
        _fail(invalid)
    rows = _read_tushare_response_rows(path)
    seen: set[str] = set()
    for row in rows:
        code = row.get("ts_code")
        timing = row.get("suspend_timing")
        if (
            set(row) != {"ts_code", "trade_date", "suspend_type", "suspend_timing"}
            or not isinstance(code, str)
            or code in seen
            or row.get("trade_date") != expected_date.replace("-", "")
            or row.get("suspend_type") != "S"
            or not (timing is None or isinstance(timing, str) and not timing.strip())
        ):
            _fail(invalid)
        seen.add(code)
    if sorted(seen) != list(suspended):
        _fail(invalid)


def _validate_real_replay(
    report: dict[str, Any],
    base: Path,
    *,
    expected_candidate: str,
    expected_image_id: str,
    expected_date: str,
    expected_universe: str,
    expected_provider_digest: str,
    capacity: _ValidatedCapacityEvidence,
) -> None:
    _require_candidate_attestation(report)
    _require_true(report, "units_verified", "REHEARSAL_UNIT_REPLAY_INCOMPLETE")
    _require_true(report, "source_time_verified", "REHEARSAL_UNIT_REPLAY_INCOMPLETE")
    _require_positive_int(report, "replay_case_count", "REHEARSAL_UNIT_REPLAY_INCOMPLETE")
    artifacts = report.get("response_artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        _fail("REHEARSAL_REAL_RESPONSE_MISSING")
    datasets: set[str] = set()
    replayed_cases: set[str] = set()
    provider_values = report.get("provider_identities")
    if not isinstance(provider_values, list):
        _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
    provider_identities: dict[str, dict[str, object]] = {}
    for provider_value in cast(list[object], provider_values):
        if not isinstance(provider_value, dict):
            _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
        identity = cast(dict[str, object], provider_value)
        role = identity.get("role")
        if not isinstance(role, str) or role in provider_identities:
            _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
        provider_identities[role] = identity
    if not PROVIDER_CORE_ROLES.issubset(provider_identities):
        _fail("REHEARSAL_PROVIDER_IDENTITY_INVALID")
    expected_contracts = (
        TENCENT_REPLAY_UNIT_CONTRACTS
        if provider_identities["valuation"].get("source") == "tencent"
        else REQUIRED_REPLAY_UNIT_CONTRACTS
    )
    claimed_response_datasets: dict[str, str] = {}
    # Real replay exercises the provider's independent full-market stage.  The
    # capacity stage may exclude quote-only gaps after explicit suspension
    # evidence, while replay still retains the registered universe as its
    # denominator and does not inherit those quote-scope exclusions.
    expected_assets = capacity.registered_asset_codes
    expected_asset_set = set(expected_assets)
    ranked = sorted(expected_assets, key=lambda code: hashlib.sha256(code.encode()).hexdigest())
    groups: dict[str, str] = {}
    for code in ranked:
        groups.setdefault(code.rsplit(".", 1)[-1], code)
    selected = set(groups.values())
    for code in ranked:
        if len(selected) >= min(50, len(expected_assets)):
            break
        selected.add(code)
    expected_sample = sorted(selected)
    missing_valuation_codes = list(capacity.valuation_missing_asset_codes)
    missing_valuation_reasons = [
        {"asset_code": asset_code, "reason_code": reason_code}
        for asset_code, reason_code in capacity.valuation_missing_reasons
    ]
    valuation_assets = tuple(
        code for code in expected_assets if code not in capacity.valuation_missing_asset_codes
    )
    valuation_ranked = sorted(
        valuation_assets, key=lambda code: hashlib.sha256(code.encode()).hexdigest()
    )
    valuation_groups: dict[str, str] = {}
    for code in valuation_ranked:
        valuation_groups.setdefault(code.rsplit(".", 1)[-1], code)
    valuation_selected = set(valuation_groups.values())
    for code in valuation_ranked:
        if len(valuation_selected) >= min(50, len(valuation_assets)):
            break
        valuation_selected.add(code)
    expected_valuation_sample = sorted(valuation_selected)
    expected_valuation_outcome = "partial" if missing_valuation_codes else "success"
    expected_valuation_ratio = len(valuation_assets) / len(expected_assets)
    _validate_policy_fields(report, capacity.policy, error_code="REHEARSAL_REPLAY_POLICY_MISMATCH")
    report_policy = _validated_policy_evidence(
        report.get("valuation_policy_snapshot"),
        error_code="REHEARSAL_REPLAY_POLICY_MISMATCH",
    )
    if report_policy != capacity.policy or report.get("candidate_image_id") != expected_image_id:
        _fail("REHEARSAL_REPLAY_POLICY_MISMATCH")
    if (
        report.get("eligible_asset_codes") != list(capacity.registered_asset_codes)
        or report.get("eligible_asset_count") != len(capacity.registered_asset_codes)
        or report.get("excluded_asset_codes") != []
        or report.get("excluded_asset_count") != 0
        or report.get("valuation_missing_target_session_codes") != missing_valuation_codes
        or report.get("valuation_missing_target_session_reasons") != missing_valuation_reasons
        or report.get("valuation_requested_count") != len(expected_assets)
        or report.get("valuation_returned_count") != len(valuation_assets)
        or report.get("valuation_outcome") != expected_valuation_outcome
        or report.get("valuation_sample") != expected_valuation_sample
    ):
        _fail("REHEARSAL_REPLAY_SCOPE_MISMATCH")
    report_ratio = _require_finite_number(
        report,
        "valuation_coverage_ratio",
        "REHEARSAL_REPLAY_SCOPE_MISMATCH",
        allow_zero=True,
    )
    if not math.isclose(report_ratio, expected_valuation_ratio, abs_tol=1e-12):
        _fail("REHEARSAL_REPLAY_SCOPE_MISMATCH")
    probe_reference = report.get("probe_capture")
    if not isinstance(probe_reference, dict):
        _fail("REHEARSAL_REPLAY_PROBE_INVALID")
    probe_reference_payload = cast(dict[str, object], probe_reference)
    probe_path = _resolve_artifact(
        base,
        probe_reference_payload.get("path"),
        probe_reference_payload.get("sha256"),
    )
    if report.get("probe_sha256") != probe_reference_payload.get("sha256"):
        _fail("REHEARSAL_REPLAY_PROBE_INVALID")
    probe = _read_json(probe_path, "REHEARSAL_REPLAY_PROBE_INVALID")
    expected_sample, halt_index = _validate_quote_adjustment(
        probe, expected_sample, ranked, capacity
    )
    registered_assets = probe.get("asset_codes")
    if (
        probe.get("schema") != "market.provider-rehearsal.v1"
        or probe.get("outcome") != "success"
        or probe.get("mode") != "read_only_live_provider"
        or probe.get("database_read_only") is not True
        or probe.get("candidate_sha") != expected_candidate
        or probe.get("target_trade_date") != expected_date
        or probe.get("universe_sha256") != expected_universe
        or probe.get("provider_identities_sha256") != expected_provider_digest
        or probe.get("candidate_image_id") != expected_image_id
        or probe.get("sample") != expected_sample
        or probe.get("valuation_sample") != expected_valuation_sample
        or probe.get("provider_identities") != provider_values
        or probe.get("eligible_asset_codes") != list(capacity.registered_asset_codes)
        or probe.get("eligible_asset_count") != len(capacity.registered_asset_codes)
        or probe.get("excluded_asset_codes") != []
        or probe.get("excluded_asset_count") != 0
        or probe.get("valuation_missing_target_session_codes") != missing_valuation_codes
        or probe.get("valuation_missing_target_session_reasons") != missing_valuation_reasons
        or probe.get("valuation_requested_count") != len(expected_assets)
        or probe.get("valuation_returned_count") != len(valuation_assets)
        or probe.get("valuation_outcome") != expected_valuation_outcome
        or not isinstance(registered_assets, list)
        or registered_assets != sorted(set(registered_assets))
        or hashlib.sha256(
            json.dumps(
                registered_assets,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        != expected_universe
    ):
        _fail("REHEARSAL_REPLAY_PROBE_INVALID")
    probe_policy = _validated_policy_evidence(
        probe.get("valuation_policy_snapshot"),
        error_code="REHEARSAL_REPLAY_PROBE_INVALID",
    )
    _validate_policy_fields(probe, capacity.policy, error_code="REHEARSAL_REPLAY_PROBE_INVALID")
    if probe_policy != capacity.policy:
        _fail("REHEARSAL_REPLAY_PROBE_INVALID")
    if registered_assets != list(capacity.registered_asset_codes):
        _fail("REHEARSAL_REPLAY_PROBE_INVALID")
    probe_ratio = _require_finite_number(
        probe,
        "valuation_coverage_ratio",
        "REHEARSAL_REPLAY_PROBE_INVALID",
        allow_zero=True,
    )
    if not math.isclose(probe_ratio, expected_valuation_ratio, abs_tol=1e-12):
        _fail("REHEARSAL_REPLAY_PROBE_INVALID")
    probe_rows = probe.get("probes")
    transport = probe.get("transport")
    transport_receipts = transport.get("receipts") if isinstance(transport, dict) else None
    if (
        not isinstance(probe_rows, list)
        or len(probe_rows) != 2
        or not isinstance(transport_receipts, list)
    ):
        _fail("REHEARSAL_REPLAY_PROBE_INVALID")
    captured_response_datasets: dict[str, str] = {}
    claimed_indexes: set[int] = set()
    for probe_row_value in cast(list[object], probe_rows):
        if not isinstance(probe_row_value, dict):
            _fail("REHEARSAL_REPLAY_PROBE_INVALID")
        probe_row = cast(dict[str, object], probe_row_value)
        dataset_value = probe_row.get("dataset")
        indexes = probe_row.get("receipt_indexes")
        if (
            dataset_value not in {"equity.quote.snapshot", "equity.valuation.fact"}
            or probe_row.get("outcome")
            != (
                expected_valuation_outcome
                if dataset_value == "equity.valuation.fact"
                else "success"
            )
            or not isinstance(indexes, list)
            or not indexes
        ):
            _fail("REHEARSAL_REPLAY_PROBE_INVALID")
        if dataset_value == "equity.valuation.fact" and (
            probe_row.get("requested") != len(expected_assets)
            or probe_row.get("succeeded") != len(valuation_assets)
            or probe_row.get("failed") != len(missing_valuation_codes)
            or probe_row.get("valuation_missing_target_session_codes") != missing_valuation_codes
            or probe_row.get("valuation_missing_target_session_reasons")
            != missing_valuation_reasons
        ):
            _fail("REHEARSAL_REPLAY_PROBE_INVALID")
        for index in cast(list[object], indexes):
            if (
                type(index) is not int
                or index in claimed_indexes
                or index < 0
                or index >= len(transport_receipts)
            ):
                _fail("REHEARSAL_REPLAY_PROBE_INVALID")
            claimed_indexes.add(index)
            receipt_value = cast(list[object], transport_receipts)[index]
            if not isinstance(receipt_value, dict):
                _fail("REHEARSAL_REPLAY_PROBE_INVALID")
            receipt_payload = cast(dict[str, object], receipt_value)
            artifact_value = receipt_payload.get("response_artifact")
            if not isinstance(artifact_value, dict):
                _fail("REHEARSAL_REPLAY_PROBE_INVALID")
            artifact_payload = cast(dict[str, object], artifact_value)
            body_sha = artifact_payload.get("body_sha256")
            role = "quote" if dataset_value == "equity.quote.snapshot" else "valuation"
            provider_identity = provider_identities[role]
            expected_format = (
                TENCENT_PROVIDER_FORMAT
                if role == "valuation" and provider_identity.get("source") == "tencent"
                else TUSHARE_PROVIDER_FORMAT
            )
            if index == halt_index:
                if role != "quote" or provider_identity.get("source") != "tushare":
                    _fail("REHEARSAL_REPLAY_SUSPENSION_MISMATCH")
                expected_format = "tushare_suspend_d.v1"
            artifact_codes = artifact_payload.get("sample_codes")
            if (
                SHA256_PATTERN.fullmatch(str(body_sha or "")) is None
                or artifact_payload.get("dataset") != dataset_value
                or artifact_payload.get("candidate_sha") != expected_candidate
                or artifact_payload.get("target_trade_date") != expected_date
                or artifact_payload.get("universe_sha256") != expected_universe
                or artifact_payload.get("provider_identities_sha256") != expected_provider_digest
                or artifact_payload.get("provider_id") != provider_identity.get("provider_id")
                or artifact_payload.get("provider_source") != provider_identity.get("source")
                or artifact_payload.get("endpoint_id") != provider_identity.get("endpoint_id")
                or artifact_payload.get("provider_format") != expected_format
                or not _provider_response_codes_are_well_formed(artifact_codes)
                or receipt_payload.get("body_sha256") != body_sha
                or body_sha in captured_response_datasets
            ):
                _fail("REHEARSAL_REPLAY_PROBE_INVALID")
            if index == halt_index:
                _validate_halt_response(
                    base,
                    artifact_payload,
                    receipt_payload,
                    index,
                    expected_date,
                    capacity.excluded_asset_codes,
                )
                continue
            captured_response_datasets[cast(str, body_sha)] = cast(str, dataset_value)
    if halt_index is not None and halt_index not in claimed_indexes:
        _fail("REHEARSAL_REPLAY_SUSPENSION_MISMATCH")
    for artifact in cast(list[object], artifacts):
        if not isinstance(artifact, dict):
            _fail("REHEARSAL_REAL_RESPONSE_MISSING")
        artifact_payload = cast(dict[str, object], artifact)
        receipt_path = _resolve_artifact(
            base, artifact_payload.get("path"), artifact_payload.get("sha256")
        )
        receipt = _read_json(receipt_path, "REHEARSAL_REPLAY_RECEIPT_INVALID")
        if receipt.get("schema") != "release.real-provider-response-replay.v3":
            _fail("REHEARSAL_REPLAY_RECEIPT_INVALID")
        _validate_receipt_identity(
            receipt,
            expected_candidate=expected_candidate,
            expected_image_id=expected_image_id,
            expected_date=expected_date,
            expected_universe=expected_universe,
            expected_provider_digest=expected_provider_digest,
            accepted_outcomes=("success", "partial"),
        )
        if (
            receipt.get("eligible_asset_codes") != list(capacity.registered_asset_codes)
            or receipt.get("eligible_asset_count") != len(capacity.registered_asset_codes)
            or receipt.get("excluded_asset_codes") != []
            or receipt.get("excluded_asset_count") != 0
            or receipt.get("valuation_missing_target_session_codes") != missing_valuation_codes
            or receipt.get("valuation_missing_target_session_reasons") != missing_valuation_reasons
            or receipt.get("valuation_requested_count") != len(expected_assets)
            or receipt.get("valuation_returned_count") != len(valuation_assets)
        ):
            _fail("REHEARSAL_REPLAY_SCOPE_MISMATCH")
        replay_policy = _validated_policy_evidence(
            receipt.get("valuation_policy_snapshot"),
            error_code="REHEARSAL_REPLAY_POLICY_MISMATCH",
        )
        _validate_policy_fields(
            receipt, capacity.policy, error_code="REHEARSAL_REPLAY_POLICY_MISMATCH"
        )
        if replay_policy != capacity.policy:
            _fail("REHEARSAL_REPLAY_POLICY_MISMATCH")
        dataset = receipt.get("dataset")
        if dataset not in {"equity.quote.snapshot", "equity.valuation.fact"}:
            _fail("REHEARSAL_REPLAY_DATASET_INVALID")
        dataset_name = cast(str, dataset)
        datasets.add(dataset_name)
        role = "quote" if dataset_name == "equity.quote.snapshot" else "valuation"
        expected_dataset_sample = expected_sample if role == "quote" else expected_valuation_sample
        expected_dataset_outcome = "success" if role == "quote" else expected_valuation_outcome
        if receipt.get("outcome") != expected_dataset_outcome:
            _fail("REHEARSAL_REPLAY_SCOPE_MISMATCH")
        if role == "valuation" and (
            receipt.get("requested") != len(expected_assets)
            or receipt.get("succeeded") != len(valuation_assets)
            or receipt.get("failed") != len(missing_valuation_codes)
        ):
            _fail("REHEARSAL_REPLAY_SCOPE_MISMATCH")
        provider_identity = provider_identities[role]
        expected_format = (
            TENCENT_PROVIDER_FORMAT
            if role == "valuation" and provider_identity.get("source") == "tencent"
            else TUSHARE_PROVIDER_FORMAT
        )
        expected_operation = (
            "tencent_quote_batch"
            if expected_format == TENCENT_PROVIDER_FORMAT
            else ("daily" if role == "quote" else "daily_basic")
        )
        expected_scope = (
            "batch_response_body"
            if expected_format == TENCENT_PROVIDER_FORMAT
            else "full_market_trade_date"
        )
        observed = _parse_datetime(
            receipt.get("source_observed_at"), "REHEARSAL_REPLAY_SOURCE_TIME_INVALID"
        )
        if observed.astimezone(ZoneInfo("Asia/Shanghai")).date() != date.fromisoformat(
            expected_date
        ):
            _fail("REHEARSAL_REPLAY_SOURCE_DATE_MISMATCH")
        sampled_assets = receipt.get("sampled_assets")
        if (
            not isinstance(sampled_assets, list)
            or any(not isinstance(asset, str) or not asset.strip() for asset in sampled_assets)
            or sampled_assets != expected_dataset_sample
        ):
            _fail("REHEARSAL_REPLAY_SAMPLE_INVALID")
        cases = receipt.get("replay_cases")
        if not isinstance(cases, list) or any(not isinstance(case, str) for case in cases):
            _fail("REHEARSAL_REPLAY_CASES_INVALID")
        replayed_cases.update(cast(list[str], cases))
        response = receipt.get("response_body")
        responses = receipt.get("response_bodies")
        if (
            not isinstance(response, dict)
            or not isinstance(responses, list)
            or not responses
            or receipt.get("response_set_scope") != "all_retained_responses_for_dataset"
            or response != responses[0]
        ):
            _fail("REHEARSAL_REAL_RESPONSE_MISSING")
        response_paths: set[str] = set()
        response_rows_by_hash: dict[str, list[dict[str, object]]] = {}
        for response_value in cast(list[object], responses):
            if not isinstance(response_value, dict):
                _fail("REHEARSAL_REAL_RESPONSE_MISSING")
            response_payload = cast(dict[str, object], response_value)
            if set(response_payload) != {
                "path",
                "sha256",
                "dataset",
                "role",
                "provider_id",
                "provider_source",
                "provider_version",
                "endpoint_id",
                "provider_format",
                "response_asset_codes",
                "response_asset_count",
                "target_scope_asset_codes",
                "target_scope_asset_count",
                "out_of_target_asset_codes",
                "out_of_target_asset_count",
                "operation",
                "response_scope",
            } or any(
                response_payload.get(key) != expected
                for key, expected in (
                    ("dataset", dataset_name),
                    ("role", role),
                    ("provider_id", provider_identity.get("provider_id")),
                    ("provider_source", provider_identity.get("source")),
                    ("provider_version", provider_identity.get("version")),
                    ("endpoint_id", provider_identity.get("endpoint_id")),
                    ("provider_format", expected_format),
                    ("operation", expected_operation),
                    ("response_scope", expected_scope),
                )
            ):
                _fail("REHEARSAL_REPLAY_RESPONSE_BINDING_INVALID")
            response_path = response_payload.get("path")
            if not isinstance(response_path, str) or response_path in response_paths:
                _fail("REHEARSAL_REPLAY_RESPONSE_SET_INVALID")
            response_paths.add(response_path)
            response_sha = response_payload.get("sha256")
            response_asset_codes = response_payload.get("response_asset_codes")
            target_scope_asset_codes = response_payload.get("target_scope_asset_codes")
            out_of_target_asset_codes = response_payload.get("out_of_target_asset_codes")
            if not isinstance(response_sha, str):
                _fail("REHEARSAL_REPLAY_RESPONSE_SET_INVALID")
            expected_target_scope_codes = (
                sorted(set(cast(list[str], response_asset_codes)) & expected_asset_set)
                if _provider_response_codes_are_well_formed(response_asset_codes)
                else []
            )
            expected_out_of_target_codes = (
                sorted(set(cast(list[str], response_asset_codes)) - expected_asset_set)
                if _provider_response_codes_are_well_formed(response_asset_codes)
                else []
            )
            if (
                not _provider_response_codes_are_well_formed(response_asset_codes)
                or type(response_payload.get("response_asset_count")) is not int
                or response_payload.get("response_asset_count")
                != len(cast(list[str], response_asset_codes))
                or target_scope_asset_codes != expected_target_scope_codes
                or type(response_payload.get("target_scope_asset_count")) is not int
                or response_payload.get("target_scope_asset_count")
                != len(expected_target_scope_codes)
                or out_of_target_asset_codes != expected_out_of_target_codes
                or type(response_payload.get("out_of_target_asset_count")) is not int
                or response_payload.get("out_of_target_asset_count")
                != len(expected_out_of_target_codes)
            ):
                _fail("REHEARSAL_REPLAY_RESPONSE_BINDING_INVALID")
            if response_sha in response_rows_by_hash:
                _fail("REHEARSAL_REPLAY_RESPONSE_SET_INVALID")
            claimed_dataset = claimed_response_datasets.get(response_sha)
            if claimed_dataset is not None and claimed_dataset != dataset_name:
                _fail("REHEARSAL_REPLAY_RESPONSE_BINDING_INVALID")
            claimed_response_datasets[response_sha] = dataset_name
            resolved_response = _resolve_artifact(
                receipt_path.parent,
                response_path,
                response_sha,
            )
            parsed_response_rows = _read_provider_response_rows(
                resolved_response,
                expected_format,
            )
            if (
                sorted(str(row.get("ts_code")) for row in parsed_response_rows)
                != response_asset_codes
            ):
                _fail("REHEARSAL_REPLAY_RESPONSE_BINDING_INVALID")
            response_rows_by_hash[response_sha] = parsed_response_rows
        target_compact = expected_date.replace("-", "")
        expected_bound_assets = set(expected_sample if role == "quote" else valuation_assets)
        response_scope_counts = {
            asset: sum(
                1
                for rows in response_rows_by_hash.values()
                for row in rows
                if row.get("ts_code") == asset and row.get("trade_date") == target_compact
            )
            for asset in expected_bound_assets
        }
        if any(count != 1 for count in response_scope_counts.values()):
            _fail("REHEARSAL_REPLAY_RESPONSE_SET_INVALID")
        bound_target_response_assets = {
            str(row.get("ts_code"))
            for rows in response_rows_by_hash.values()
            for row in rows
            if row.get("trade_date") == target_compact and row.get("ts_code") in expected_asset_set
        }
        if (
            role == "quote" and not expected_bound_assets.issubset(bound_target_response_assets)
        ) or (role == "valuation" and bound_target_response_assets != expected_bound_assets):
            _fail("REHEARSAL_REPLAY_RESPONSE_SET_INVALID")
        if role == "quote" and halt_index is not None:
            quoted = {
                str(row.get("ts_code")) for rows in response_rows_by_hash.values() for row in rows
            }
            if expected_asset_set - quoted != set(capacity.excluded_asset_codes):
                _fail("REHEARSAL_REPLAY_SUSPENSION_MISMATCH")
        contract_reference = receipt.get("unit_contract")
        if not isinstance(contract_reference, dict):
            _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
        contract_payload = cast(dict[str, object], contract_reference)
        contract_path = _resolve_artifact(
            receipt_path.parent,
            contract_payload.get("path"),
            contract_payload.get("sha256"),
        )
        if receipt.get("unit_contract_sha256") != contract_payload.get("sha256"):
            _fail("REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID")
        _validate_unit_contract_artifact(
            _read_json(contract_path, "REHEARSAL_REPLAY_UNIT_CONTRACT_INVALID"),
            expected_candidate=expected_candidate,
            expected_provider_digest=expected_provider_digest,
            expected_contracts=expected_contracts,
        )
        _validate_unit_observations(
            receipt,
            dataset=dataset_name,
            expected_sample=expected_dataset_sample,
            expected_date=expected_date,
            response_rows_by_hash=response_rows_by_hash,
            expected_fields=expected_contracts[dataset_name],
        )
    if datasets != {"equity.quote.snapshot", "equity.valuation.fact"}:
        _fail("REHEARSAL_REPLAY_DATASET_INCOMPLETE")
    if claimed_response_datasets != captured_response_datasets:
        _fail("REHEARSAL_REPLAY_PROBE_MISMATCH")
    if replayed_cases != REQUIRED_REPLAY_CASES:
        _fail("REHEARSAL_REPLAY_CASES_INCOMPLETE")


def _validate_capacity_target_scope(
    payload: dict[str, Any],
    *,
    target_asset_codes: list[str],
    expected_date: str,
) -> dict[str, object]:
    """Verify candidate and target-date universe partitions in capacity evidence."""

    error_code = "REHEARSAL_CAPACITY_TARGET_SCOPE_INVALID"
    candidate_count = _require_positive_int(payload, "candidate_active_asset_count", error_code)
    requested_count = _require_positive_int(payload, "target_requested_asset_count", error_code)
    excluded_count = _require_nonnegative_int(
        payload,
        "excluded_not_yet_listed_count",
        error_code,
    )
    unknown_count = _require_nonnegative_int(payload, "unknown_listing_date_count", error_code)
    candidate_digest = payload.get("candidate_active_asset_codes_sha256")
    requested_digest = payload.get("target_requested_asset_codes_sha256")
    if (
        payload.get("target_trade_date") != expected_date
        or payload.get("scope_policy") != "exclude_only_verified_list_date_after_target"
        or requested_count != len(target_asset_codes)
        or requested_count + excluded_count != candidate_count
        or unknown_count > requested_count
        or not isinstance(candidate_digest, str)
        or SHA256_PATTERN.fullmatch(candidate_digest) is None
        or not isinstance(requested_digest, str)
        or SHA256_PATTERN.fullmatch(requested_digest) is None
        or requested_digest != payload.get("universe_sha256")
    ):
        _fail(error_code)
    encoded_requested = json.dumps(
        target_asset_codes,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    if hashlib.sha256(encoded_requested).hexdigest() != requested_digest:
        _fail(error_code)

    excluded_evidence = payload.get("excluded_not_yet_listed_evidence")
    if not isinstance(excluded_evidence, list) or len(excluded_evidence) != excluded_count:
        _fail(error_code)
    excluded_codes: list[str] = []
    for item in excluded_evidence:
        if (
            not isinstance(item, dict)
            or set(item) != {"asset_code", "list_date", "reason_code", "evidence_source"}
            or not isinstance(item.get("asset_code"), str)
            or not item.get("asset_code", "").strip()
            or not isinstance(item.get("list_date"), str)
            or not isinstance(item.get("reason_code"), str)
            or item.get("reason_code") != "listed_after_target_date"
            or not isinstance(item.get("evidence_source"), str)
            or not item.get("evidence_source", "").strip()
        ):
            _fail(error_code)
        try:
            listed_date = date.fromisoformat(cast(str, item["list_date"]))
            target_date = date.fromisoformat(expected_date)
        except ValueError:
            _fail(error_code)
        if listed_date <= target_date:
            _fail(error_code)
        excluded_codes.append(cast(str, item["asset_code"]))
    if excluded_codes != sorted(set(excluded_codes)) or set(excluded_codes) & set(
        target_asset_codes
    ):
        _fail(error_code)
    candidate_codes = sorted([*target_asset_codes, *excluded_codes])
    encoded_candidate = json.dumps(
        candidate_codes,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    if hashlib.sha256(encoded_candidate).hexdigest() != candidate_digest:
        _fail(error_code)

    unknown_codes = payload.get("unknown_listing_date_codes")
    unknown_digest = payload.get("unknown_listing_date_codes_sha256")
    unknown_sample = payload.get("unknown_listing_date_codes_sample")
    if (
        not isinstance(unknown_codes, list)
        or len(unknown_codes) != unknown_count
        or any(not isinstance(code, str) or not code.strip() for code in unknown_codes)
        or unknown_codes != sorted(set(unknown_codes))
        or not set(unknown_codes).issubset(set(target_asset_codes))
        or not isinstance(unknown_digest, str)
        or SHA256_PATTERN.fullmatch(unknown_digest) is None
        or not isinstance(unknown_sample, list)
        or len(unknown_sample) != min(unknown_count, 20)
        or unknown_sample != unknown_codes[:20]
    ):
        _fail(error_code)
    encoded_unknown = json.dumps(
        unknown_codes,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    if hashlib.sha256(encoded_unknown).hexdigest() != unknown_digest:
        _fail(error_code)
    return {
        "target_trade_date": expected_date,
        "scope_policy": "exclude_only_verified_list_date_after_target",
        "candidate_active_asset_count": candidate_count,
        "candidate_active_asset_codes_sha256": candidate_digest,
        "target_requested_asset_count": requested_count,
        "target_requested_asset_codes_sha256": requested_digest,
        "excluded_not_yet_listed_count": excluded_count,
        "excluded_not_yet_listed_evidence": excluded_evidence,
        "unknown_listing_date_count": unknown_count,
        "unknown_listing_date_codes": unknown_codes,
        "unknown_listing_date_codes_sha256": unknown_digest,
        "unknown_listing_date_codes_sample": unknown_sample,
    }


def _validate_capacity(
    report: dict[str, Any],
    base: Path,
    *,
    expected_candidate: str,
    expected_image_id: str,
    expected_date: str,
    expected_universe: str,
    expected_provider_digest: str,
) -> _ValidatedCapacityEvidence:
    _require_candidate_attestation(report)
    universe_count = _require_positive_int(
        report, "universe_count", "REHEARSAL_CAPACITY_INCOMPLETE"
    )
    measured_count = _require_positive_int(
        report, "measured_asset_count", "REHEARSAL_CAPACITY_INCOMPLETE"
    )
    if measured_count != universe_count:
        _fail("REHEARSAL_CAPACITY_NOT_FULL_UNIVERSE")
    asset_codes = report.get("asset_codes")
    if (
        not isinstance(asset_codes, list)
        or len(asset_codes) != universe_count
        or any(not isinstance(code, str) or not code.strip() for code in asset_codes)
        or asset_codes != sorted(set(asset_codes))
    ):
        _fail("REHEARSAL_CAPACITY_UNIVERSE_INVALID")
    encoded_universe = json.dumps(
        asset_codes, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    if hashlib.sha256(encoded_universe).hexdigest() != report.get("universe_sha256"):
        _fail("REHEARSAL_CAPACITY_UNIVERSE_MISMATCH")

    target_scope_report = _validate_capacity_target_scope(
        report,
        target_asset_codes=asset_codes,
        expected_date=expected_date,
    )

    artifact = report.get("measurement_artifact")
    if not isinstance(artifact, dict):
        _fail("REHEARSAL_CAPACITY_MEASUREMENT_MISSING")
    artifact_payload = cast(dict[str, object], artifact)
    receipt_path = _resolve_artifact(
        base, artifact_payload.get("path"), artifact_payload.get("sha256")
    )
    receipt = _read_json(receipt_path, "REHEARSAL_CAPACITY_RECEIPT_INVALID")
    _require_candidate_attestation(receipt)
    if (
        receipt.get("schema") != "release.full-universe-capacity-receipt.v1"
        or receipt.get("measurement_source") != "candidate_runtime_instrumentation"
        or receipt.get("measurement_scope")
        != "production_target_date_eligible_valuation_and_quote_dispatch"
    ):
        _fail("REHEARSAL_CAPACITY_RECEIPT_INVALID")
    target_scope_receipt = _validate_capacity_target_scope(
        receipt,
        target_asset_codes=asset_codes,
        expected_date=expected_date,
    )
    if target_scope_receipt != target_scope_report:
        _fail("REHEARSAL_CAPACITY_TARGET_SCOPE_MISMATCH")
    _validate_receipt_identity(
        receipt,
        expected_candidate=expected_candidate,
        expected_image_id=expected_image_id,
        expected_date=expected_date,
        expected_universe=expected_universe,
        expected_provider_digest=expected_provider_digest,
    )
    if (
        receipt.get("asset_codes") != asset_codes
        or receipt.get("measured_asset_count") != universe_count
        or receipt.get("requested_asset_count") != universe_count
        or receipt.get("registered_asset_count") != universe_count
    ):
        _fail("REHEARSAL_CAPACITY_RECEIPT_UNIVERSE_MISMATCH")
    eligible_codes = receipt.get("eligible_asset_codes")
    excluded_codes = receipt.get("excluded_asset_codes")
    excluded_reasons_value = receipt.get("excluded_asset_reasons")
    if (
        not isinstance(eligible_codes, list)
        or not isinstance(excluded_codes, list)
        or eligible_codes != sorted(set(eligible_codes))
        or excluded_codes != sorted(set(excluded_codes))
        or not all(isinstance(code, str) and code for code in eligible_codes + excluded_codes)
        or set(eligible_codes) & set(excluded_codes)
        or set(eligible_codes) | set(excluded_codes) != set(asset_codes)
        or len(eligible_codes) + len(excluded_codes) != universe_count
        or receipt.get("eligible_asset_count") != len(eligible_codes)
        or receipt.get("excluded_asset_count") != len(excluded_codes)
        or not isinstance(receipt.get("valuation_policy_identity"), str)
        or not str(receipt.get("valuation_policy_identity")).strip()
        or SHA256_PATTERN.fullmatch(str(receipt.get("valuation_policy_sha256") or "")) is None
        or not eligible_codes
    ):
        _fail("REHEARSAL_CAPACITY_ELIGIBLE_SCOPE_INVALID")
    if not isinstance(excluded_reasons_value, list) or any(
        not isinstance(item, dict)
        or set(item) != {"asset_code", "reason_code"}
        or not isinstance(item.get("asset_code"), str)
        or not isinstance(item.get("reason_code"), str)
        for item in cast(list[object], excluded_reasons_value)
    ):
        _fail("REHEARSAL_CAPACITY_QUOTE_SCOPE_INCOMPLETE")
    excluded_reasons = cast(list[dict[str, object]], excluded_reasons_value)
    expected_excluded_reasons = [
        {"asset_code": code, "reason_code": QUOTE_FULL_DAY_SUSPENSION_REASON}
        for code in cast(list[str], excluded_codes)
    ]
    if excluded_reasons != expected_excluded_reasons:
        _fail("REHEARSAL_CAPACITY_QUOTE_SCOPE_INCOMPLETE")
    missing_valuation_codes = receipt.get("valuation_missing_target_session_codes")
    if (
        not isinstance(missing_valuation_codes, list)
        or any(not isinstance(code, str) or not code for code in missing_valuation_codes)
        or missing_valuation_codes != sorted(set(missing_valuation_codes))
        or not set(missing_valuation_codes).issubset(set(asset_codes))
    ):
        _fail("REHEARSAL_CAPACITY_VALUATION_SCOPE_INCOMPLETE")
    missing_reasons = [
        {"asset_code": code, "reason_code": "valuation_source_data_unavailable"}
        for code in missing_valuation_codes
    ]
    if receipt.get("valuation_missing_target_session_reasons") != missing_reasons:
        _fail("REHEARSAL_CAPACITY_VALUATION_SCOPE_INCOMPLETE")
    quote_missing_codes = receipt.get("quote_missing_target_session_codes")
    quote_missing_reasons = receipt.get("quote_missing_target_session_reasons")
    if (
        quote_missing_codes != []
        or quote_missing_reasons != []
        or receipt.get("quote_requested_count") != len(eligible_codes)
    ):
        _fail("REHEARSAL_CAPACITY_QUOTE_SCOPE_INCOMPLETE")
    policy = _validated_policy_evidence(
        receipt.get("valuation_policy_snapshot"),
        error_code="REHEARSAL_CAPACITY_POLICY_INVALID",
    )
    report_policy = _validated_policy_evidence(
        report.get("valuation_policy_snapshot"),
        error_code="REHEARSAL_CAPACITY_POLICY_INVALID",
    )
    _validate_policy_fields(receipt, policy, error_code="REHEARSAL_CAPACITY_POLICY_INVALID")
    _validate_policy_fields(report, policy, error_code="REHEARSAL_CAPACITY_POLICY_INVALID")
    if report_policy != policy:
        _fail("REHEARSAL_CAPACITY_POLICY_INVALID")
    valuation_minimum = policy.minimum_coverage_ratio
    valuation_ratio = _require_finite_number(
        receipt,
        "valuation_coverage_ratio",
        "REHEARSAL_CAPACITY_COVERAGE_INVALID",
        allow_zero=True,
    )
    expected_valuation_count = universe_count - len(missing_valuation_codes)
    derived_valuation_ratio = expected_valuation_count / universe_count
    expected_valuation_outcome = "partial" if missing_valuation_codes else "success"
    report_valuation_ratio = _require_finite_number(
        report,
        "valuation_coverage_ratio",
        "REHEARSAL_CAPACITY_VALUATION_SCOPE_INCOMPLETE",
        allow_zero=True,
    )
    if (
        valuation_minimum > 1
        or valuation_ratio > 1
        or not math.isclose(valuation_ratio, derived_valuation_ratio, abs_tol=1e-12)
        or receipt.get("valuation_requested_count") != universe_count
        or receipt.get("valuation_returned_count") != expected_valuation_count
        or receipt.get("valuation_outcome") != expected_valuation_outcome
        or (
            bool(missing_valuation_codes)
            and (
                not policy.allow_partial
                or not policy.uses_versioned_evidence
                or valuation_ratio < valuation_minimum
            )
        )
    ):
        _fail("REHEARSAL_CAPACITY_VALUATION_SCOPE_INCOMPLETE")
    coverage_expectations: dict[str, tuple[int, int, list[str]]] = {
        "valuation_coverage": (
            universe_count,
            expected_valuation_count,
            cast(list[str], missing_valuation_codes),
        ),
        "quote_coverage": (len(eligible_codes), len(eligible_codes), []),
    }
    for key, (
        expected_requested,
        expected_target,
        expected_missing_codes,
    ) in coverage_expectations.items():
        coverage = receipt.get(key)
        if not isinstance(coverage, dict):
            _fail("REHEARSAL_CAPACITY_COVERAGE_INVALID")
        coverage_payload = cast(dict[str, object], coverage)
        requested = coverage_payload.get("requested_count")
        returned = coverage_payload.get("returned_count")
        target_count = coverage_payload.get("target_session_count")
        missing_count = coverage_payload.get("missing_target_session_count")
        missing_codes = coverage_payload.get("missing_target_session_codes")
        if (
            type(requested) is not int
            or requested != expected_requested
            or type(returned) is not int
            or not 0 <= returned <= expected_requested
            or type(target_count) is not int
            or target_count != expected_target
            or not 0 <= target_count <= returned
            or type(missing_count) is not int
            or missing_count != expected_requested - target_count
            or not isinstance(missing_codes, list)
            or missing_codes != expected_missing_codes
            or not set(cast(list[str], missing_codes)).issubset(set(asset_codes))
            or coverage_payload.get("extra_count") != 0
            or coverage_payload.get("duplicate_count") != 0
        ):
            error_code = (
                "REHEARSAL_CAPACITY_VALUATION_SCOPE_INCOMPLETE"
                if key == "valuation_coverage"
                else "REHEARSAL_CAPACITY_COVERAGE_INVALID"
            )
            _fail(error_code)
        fact_count_key = "quote_fact_count" if key == "quote_coverage" else "valuation_fact_count"
        if receipt.get(fact_count_key) != returned:
            _fail("REHEARSAL_CAPACITY_COVERAGE_INVALID")

    if (
        report.get("eligible_asset_codes") != eligible_codes
        or report.get("eligible_asset_count") != len(eligible_codes)
        or report.get("excluded_asset_codes") != excluded_codes
        or report.get("excluded_asset_count") != len(excluded_codes)
        or report.get("excluded_asset_reasons") != excluded_reasons
        or report.get("quote_missing_target_session_codes") != quote_missing_codes
        or report.get("quote_missing_target_session_reasons") != quote_missing_reasons
        or report.get("quote_requested_count") != len(eligible_codes)
        or report.get("quote_returned_count") != len(eligible_codes)
        or report.get("quote_fact_count") != len(eligible_codes)
        or report.get("quote_coverage") != receipt.get("quote_coverage")
        or report.get("valuation_missing_target_session_codes") != missing_valuation_codes
        or report.get("valuation_missing_target_session_reasons") != missing_reasons
        or report.get("valuation_requested_count") != universe_count
        or report.get("valuation_returned_count") != expected_valuation_count
        or report.get("valuation_outcome") != expected_valuation_outcome
        or not math.isclose(report_valuation_ratio, valuation_ratio, abs_tol=1e-12)
    ):
        _fail("REHEARSAL_CAPACITY_VALUATION_SCOPE_INCOMPLETE")

    receipt_started = _parse_datetime(
        receipt.get("started_at"), "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    receipt_finished = _parse_datetime(
        receipt.get("finished_at"), "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    report_started = _parse_datetime(report.get("started_at"), "REHEARSAL_TIME_INVALID")
    report_finished = _parse_datetime(report.get("finished_at"), "REHEARSAL_TIME_INVALID")
    if (
        receipt_finished < receipt_started
        or receipt_started < report_started - timedelta(seconds=1)
        or receipt_finished > report_finished + timedelta(seconds=1)
    ):
        _fail("REHEARSAL_CAPACITY_MEASUREMENT_INVALID")

    elapsed = _require_finite_number(
        receipt, "elapsed_seconds", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    measured_elapsed = (receipt_finished - receipt_started).total_seconds()
    if not math.isclose(elapsed, measured_elapsed, rel_tol=0.01, abs_tol=0.1):
        _fail("REHEARSAL_CAPACITY_MEASUREMENT_INVALID")
    total_requests = _require_positive_int(
        receipt, "provider_total_requests", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    peak_requests = _require_positive_int(
        receipt, "provider_peak_requests_per_window", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    provider_limit = _require_positive_int(
        receipt, "provider_request_limit_per_window", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    _require_finite_number(
        receipt, "provider_window_seconds", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    if peak_requests > total_requests:
        _fail("REHEARSAL_CAPACITY_MEASUREMENT_INVALID")
    deadline = _require_finite_number(
        receipt, "task_deadline_seconds", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    database_peak = _require_positive_int(
        receipt, "database_peak_connections", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    database_limit = _require_positive_int(
        receipt, "database_connection_limit", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    if receipt.get("database_connection_scope") != "postgresql_cluster_all_databases":
        _fail("REHEARSAL_CAPACITY_MEASUREMENT_INVALID")
    if (
        receipt.get("database_peak_measurement_method") != "sampled_pg_stat_activity_cluster_count"
        or receipt.get("memory_peak_measurement_method") != "linux_proc_status_vmhwm"
        or receipt.get("memory_limit_measurement_method") != "cgroup_effective_or_host_physical"
    ):
        _fail("REHEARSAL_CAPACITY_MEASUREMENT_INVALID")
    _require_finite_number(
        receipt, "sampling_interval_seconds", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    lock_wait = _require_finite_number(
        receipt,
        "max_lock_wait_seconds",
        "REHEARSAL_CAPACITY_MEASUREMENT_INVALID",
        allow_zero=True,
    )
    lock_limit = _require_finite_number(
        receipt, "lock_wait_limit_seconds", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    peak_memory = _require_positive_int(
        receipt, "peak_memory_bytes", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )
    memory_limit = _require_positive_int(
        receipt, "memory_limit_bytes", "REHEARSAL_CAPACITY_MEASUREMENT_INVALID"
    )

    ratios = {
        "provider_quota_within_limit": peak_requests / provider_limit,
        "task_deadline_within_limit": elapsed / deadline,
        "database_budget_within_limit": database_peak / database_limit,
        "lock_budget_within_limit": lock_wait / lock_limit,
        "memory_budget_within_limit": peak_memory / memory_limit,
    }
    for key, ratio in ratios.items():
        derived = ratio < 1.0
        if not derived:
            _fail("REHEARSAL_CAPACITY_LIMIT_EXCEEDED")
        if report.get(key) is not derived:
            _fail("REHEARSAL_CAPACITY_DERIVATION_MISMATCH")
    derived_margin = min(1.0 - ratio for ratio in ratios.values())
    _validate_required_reports_policy()
    governed_margin = _minimum_capacity_margin()
    receipt_margin = _require_finite_number(
        receipt,
        "minimum_capacity_margin_ratio",
        "REHEARSAL_CAPACITY_POLICY_INVALID",
    )
    if not math.isclose(receipt_margin, governed_margin, abs_tol=0.0) or (
        derived_margin < governed_margin
    ):
        _fail("REHEARSAL_CAPACITY_MARGIN_INSUFFICIENT")
    margin = _require_finite_number(
        report, "capacity_margin_ratio", "REHEARSAL_CAPACITY_MARGIN_INVALID"
    )
    if not math.isclose(margin, derived_margin, rel_tol=1e-9, abs_tol=1e-9):
        _fail("REHEARSAL_CAPACITY_MARGIN_MISMATCH")
    return _ValidatedCapacityEvidence(
        registered_asset_codes=tuple(cast(list[str], asset_codes)),
        eligible_asset_codes=tuple(cast(list[str], eligible_codes)),
        excluded_asset_codes=tuple(cast(list[str], excluded_codes)),
        excluded_asset_reasons=tuple(
            (cast(str, item["asset_code"]), cast(str, item["reason_code"]))
            for item in excluded_reasons
        ),
        valuation_missing_asset_codes=tuple(cast(list[str], missing_valuation_codes)),
        valuation_missing_reasons=tuple(
            (cast(str, item["asset_code"]), cast(str, item["reason_code"]))
            for item in missing_reasons
        ),
        policy=policy,
    )


def _validate_isolated_write(
    report: dict[str, Any],
    base: Path,
    *,
    expected_candidate: str,
    expected_image_id: str,
    expected_date: str,
    expected_universe: str,
    expected_provider_digest: str,
) -> None:
    _require_candidate_attestation(report)
    if report.get("database_scope") not in {"disposable", "isolated_staging"}:
        _fail("REHEARSAL_WRITE_SCOPE_INVALID")
    written_rows = _require_positive_int(report, "written_rows", "REHEARSAL_WRITE_NOT_EXERCISED")
    if written_rows != 4:
        _fail("REHEARSAL_WRITE_COUNT_INVALID")
    _require_true(report, "publication_verified", "REHEARSAL_WRITE_INCOMPLETE")
    _require_true(report, "readback_verified", "REHEARSAL_WRITE_INCOMPLETE")
    _require_true(
        report,
        "current_pointer_preserved_verified",
        "REHEARSAL_WRITE_POINTER_NOT_PRESERVED",
    )
    _require_true(
        report,
        "current_pointer_rollback_verified",
        "REHEARSAL_WRITE_POINTER_ROLLBACK_INCOMPLETE",
    )
    _require_true(
        report,
        "publication_graph_rollback_verified",
        "REHEARSAL_WRITE_PUBLICATION_ROLLBACK_INCOMPLETE",
    )
    _require_true(report, "tamper_guard_verified", "REHEARSAL_WRITE_INCOMPLETE")
    _require_true(report, "rollback_verified", "REHEARSAL_ROLLBACK_INCOMPLETE")
    if report.get("publication_clock_source") != "database_clock_timestamp":
        _fail("REHEARSAL_WRITE_PUBLICATION_CLOCK_INVALID")
    publication_clock_cutoff = _parse_datetime(
        report.get("publication_clock_cutoff"),
        "REHEARSAL_WRITE_PUBLICATION_CLOCK_INVALID",
    )
    publication_published_at = _parse_datetime(
        report.get("publication_published_at"),
        "REHEARSAL_WRITE_PUBLICATION_CLOCK_INVALID",
    )
    if publication_published_at != publication_clock_cutoff:
        _fail("REHEARSAL_WRITE_PUBLICATION_CLOCK_MISMATCH")
    prior_current_published_at_raw = report.get("prior_current_published_at")
    if prior_current_published_at_raw is not None:
        prior_current_published_at = _parse_datetime(
            prior_current_published_at_raw,
            "REHEARSAL_WRITE_PUBLICATION_CLOCK_INVALID",
        )
        if prior_current_published_at >= publication_clock_cutoff:
            _fail("REHEARSAL_WRITE_PUBLICATION_CLOCK_INVALID")
    residual = report.get("residual_rows")
    if type(residual) is not int or residual != 0:
        _fail("REHEARSAL_ROLLBACK_RESIDUAL")
    identity_fields = (
        "publication_id",
        "publication_key",
        "publication_hash",
        "member_id",
        "member_fact_pk",
        "member_fact_content_hash",
        "database_identity_sha256",
        "catalog_seed_sha256",
        "payload_evidence_mode",
        "synthetic_payload_sha256",
    )
    if (
        UUID_PATTERN.fullmatch(str(report.get("publication_id") or "")) is None
        or UUID_PATTERN.fullmatch(str(report.get("member_id") or "")) is None
        or report.get("publication_key") != "current"
        or report.get("payload_evidence_mode") != "synthetic_isolated_writer_path"
        or not isinstance(report.get("member_fact_pk"), str)
        or not str(report.get("member_fact_pk")).strip()
        or any(
            SHA256_PATTERN.fullmatch(str(report.get(key) or "")) is None
            for key in (
                "publication_hash",
                "member_fact_content_hash",
                "database_identity_sha256",
                "catalog_seed_sha256",
                "synthetic_payload_sha256",
            )
        )
    ):
        _fail("REHEARSAL_WRITE_IDENTITY_INVALID")
    artifacts = report.get("write_artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        _fail("REHEARSAL_WRITE_ARTIFACT_MISSING")
    for artifact in cast(list[object], artifacts):
        if not isinstance(artifact, dict):
            _fail("REHEARSAL_WRITE_ARTIFACT_MISSING")
        artifact_payload = cast(dict[str, object], artifact)
        receipt_path = _resolve_artifact(
            base, artifact_payload.get("path"), artifact_payload.get("sha256")
        )
        receipt = _read_json(receipt_path, "REHEARSAL_WRITE_RECEIPT_INVALID")
        _require_candidate_attestation(receipt)
        if receipt.get("schema") != "release.isolated-write-receipt.v1":
            _fail("REHEARSAL_WRITE_RECEIPT_INVALID")
        _validate_receipt_identity(
            receipt,
            expected_candidate=expected_candidate,
            expected_image_id=expected_image_id,
            expected_date=expected_date,
            expected_universe=expected_universe,
            expected_provider_digest=expected_provider_digest,
        )
        if receipt.get("database_scope") not in {"disposable", "isolated_staging"}:
            _fail("REHEARSAL_WRITE_SCOPE_INVALID")
        receipt_written = receipt.get("written_rows")
        receipt_residual = receipt.get("residual_rows")
        if type(receipt_written) is not int or receipt_written != report.get("written_rows"):
            _fail("REHEARSAL_WRITE_RECEIPT_MISMATCH")
        if type(receipt_residual) is not int or receipt_residual != 0:
            _fail("REHEARSAL_ROLLBACK_RESIDUAL")
        if any(receipt.get(key) != report.get(key) for key in identity_fields):
            _fail("REHEARSAL_WRITE_RECEIPT_MISMATCH")
        for key in (
            "publication_verified",
            "readback_verified",
            "current_pointer_preserved_verified",
            "current_pointer_rollback_verified",
            "publication_graph_rollback_verified",
            "tamper_guard_verified",
            "rollback_verified",
        ):
            _require_true(receipt, key, "REHEARSAL_WRITE_RECEIPT_INCOMPLETE")
            if receipt.get(key) is not report.get(key):
                _fail("REHEARSAL_WRITE_RECEIPT_MISMATCH")
        for key in (
            "publication_clock_source",
            "publication_clock_cutoff",
            "prior_current_published_at",
            "publication_published_at",
        ):
            if receipt.get(key) != report.get(key):
                _fail("REHEARSAL_WRITE_RECEIPT_MISMATCH")


def _is_expected_junit(filename: str, classname: str, case_name: str) -> bool:
    if classname != "tests.component.data_center.test_publication_read_snapshot_postgres":
        return filename == REQUIRED_JUNIT_BY_CLASS.get(classname)
    # The general step uses -k "not financial_capacity". Only the explicit
    # overlap with the capacity step can attest a case in either report.
    if filename == "financial-capacity-postgres.xml":
        return "financial_capacity" in case_name or case_name in SHARED_SNAPSHOT_CASES
    return filename == "publication-postgres.xml" and "financial_capacity" not in case_name


def missing_required_postgresql_tests(junit_roots: dict[str, ET.Element]) -> set[str]:
    """Return required identities absent from their designated S6 reports."""
    if not REQUIRED_JUNIT_FILES <= junit_roots.keys():
        _fail("REHEARSAL_JUNIT_INVALID")
    observed: set[str] = set()
    for name in REQUIRED_JUNIT_FILES:
        for case in junit_roots[name].iterfind(".//testcase"):
            classname = case.get("classname", "")
            case_name = case.get("name", "")
            if _is_expected_junit(name, classname, case_name):
                observed.add(f"{classname}::{case_name}")
    return set(REQUIRED_POSTGRESQL_TESTS) - observed


def _validate_regression(
    report: dict[str, Any],
    base: Path,
    expected_candidate: str,
    expected_github_repository: str,
    expected_github_run_id: int,
    now: datetime,
    max_age: timedelta,
    validity_deadlines: list[datetime] | None = None,
) -> None:
    _require_true(report, "postgresql_vendor_verified", "REHEARSAL_POSTGRESQL_UNVERIFIED")
    _require_true(report, "selected_by_candidate", "REHEARSAL_SELECTION_UNVERIFIED")
    if report.get("github_repository") != expected_github_repository:
        _fail("REHEARSAL_GITHUB_REPOSITORY_MISMATCH")
    if report.get("github_run_id") != expected_github_run_id:
        _fail("REHEARSAL_GITHUB_RUN_MISMATCH")
    attestation = _load_github_run(expected_github_repository, expected_github_run_id)
    repository = attestation.get("repository")
    if (
        not isinstance(repository, dict)
        or repository.get("full_name") != expected_github_repository
    ):
        _fail("REHEARSAL_GITHUB_REPOSITORY_MISMATCH")
    if (
        attestation.get("id") != expected_github_run_id
        or attestation.get("head_sha") != expected_candidate
        or attestation.get("name") != REQUIRED_GITHUB_WORKFLOW
        or attestation.get("status") != "completed"
        or attestation.get("conclusion") != "success"
    ):
        _fail("REHEARSAL_GITHUB_RUN_NOT_APPROVED")
    github_finished = _parse_datetime(
        attestation.get("updated_at"), "REHEARSAL_GITHUB_TIME_INVALID"
    )
    if github_finished > now + timedelta(minutes=5) or now - github_finished > max_age:
        _fail("REHEARSAL_GITHUB_RUN_STALE")
    if validity_deadlines is not None:
        validity_deadlines.append(github_finished + max_age)
    required = report.get("required_tests")
    if not isinstance(required, list) or any(
        not isinstance(item, str) or "::" not in item or not item.strip() for item in required
    ):
        _fail("REHEARSAL_REQUIRED_TESTS_INVALID")
    if tuple(required) != REQUIRED_POSTGRESQL_TESTS:
        _fail("REHEARSAL_REQUIRED_TEST_SET_MISMATCH")
    junit_artifacts = report.get("junit_artifacts")
    if not isinstance(junit_artifacts, list) or len(junit_artifacts) != len(REQUIRED_JUNIT_FILES):
        _fail("REHEARSAL_JUNIT_INVALID")
    official_files = _load_github_junit_artifacts(
        expected_github_repository,
        expected_github_run_id,
        expected_candidate,
        now=now,
        validity_deadlines=validity_deadlines,
    )
    roots: dict[str, ET.Element] = {}
    for junit in cast(list[object], junit_artifacts):
        if not isinstance(junit, dict):
            _fail("REHEARSAL_JUNIT_INVALID")
        junit_payload = cast(dict[str, object], junit)
        junit_path = _resolve_artifact(base, junit_payload.get("path"), junit_payload.get("sha256"))
        artifact_name = junit_path.name
        if artifact_name in roots or artifact_name not in REQUIRED_JUNIT_FILES:
            _fail("REHEARSAL_JUNIT_INVALID")
        try:
            local_bytes = read_regular_file(junit_path.parent, junit_path.name, 64 * 1024 * 1024)
        except (OSError, RehearsalFileReadError):
            _fail("REHEARSAL_JUNIT_INVALID")
        if official_files.get(artifact_name) != local_bytes:
            _fail("REHEARSAL_JUNIT_ARTIFACT_MISMATCH")
        try:
            roots[artifact_name] = ET.fromstring(local_bytes)
        except ET.ParseError:
            _fail("REHEARSAL_JUNIT_INVALID")
    if not any(root.find(".//testcase") is not None for root in roots.values()):
        _fail("REHEARSAL_JUNIT_EMPTY")
    if any(
        root.findall(".//failure") or root.findall(".//error") or root.findall(".//skipped")
        for root in roots.values()
    ):
        _fail("REHEARSAL_JUNIT_NOT_GREEN")
    suites = [suite for root in roots.values() for suite in root.iter("testsuite")]
    # Only a direct parent suite can attest when a case ran, including a root suite.
    dated_cases = {case for suite in suites for case in suite.findall("testcase")}
    if any(case not in dated_cases for root in roots.values() for case in root.iter("testcase")):
        _fail("REHEARSAL_JUNIT_TIME_INVALID")
    for suite in suites:
        observed_at = _parse_datetime(suite.get("timestamp"), "REHEARSAL_JUNIT_TIME_INVALID")
        if observed_at > now + timedelta(minutes=5) or now - observed_at > max_age:
            _fail("REHEARSAL_JUNIT_STALE")
        if validity_deadlines is not None:
            validity_deadlines.append(observed_at + max_age)
    if missing_required_postgresql_tests(roots):
        _fail("REHEARSAL_REQUIRED_TEST_MISSING")


def _validate_financial_scope_capacity(
    report: dict[str, Any],
    report_path: Path,
    *,
    expected_candidate: str,
    expected_image_id: str,
    expected_date: str,
    expected_universe: str,
    expected_provider_digest: str,
    expected_release_asset_codes: tuple[str, ...],
    frozen_provider_identities: tuple[dict[str, object], ...],
    now: datetime,
    max_age: timedelta,
    validity_deadlines: list[datetime],
) -> dict[str, Any]:
    """Verify the nested ledger and return the same source for owner-event checks."""

    source_ref = report.get("scope_report")
    if (
        not isinstance(source_ref, dict)
        or set(source_ref) != {"path", "sha256"}
        or source_ref.get("path") != "financial-scope-discovery.json"
    ):
        _fail("REHEARSAL_FINANCIAL_SCOPE_SOURCE_REFERENCE_INVALID")
    source_path = _resolve_artifact(
        report_path.parent,
        source_ref.get("path"),
        source_ref.get("sha256"),
    )
    source_report = _read_json(
        source_path, "REHEARSAL_FINANCIAL_SCOPE_SOURCE_INVALID", maximum=64 * 1024 * 1024
    )
    result = source_report.get("result")
    candidate_manifest = result.get("candidate_manifest") if isinstance(result, dict) else None
    partial = report.get("outcome") == "partial"
    if not partial and not isinstance(candidate_manifest, dict):
        _fail("REHEARSAL_FINANCIAL_SCOPE_SOURCE_INVALID")
    candidate_payload = candidate_manifest if isinstance(candidate_manifest, dict) else {}
    generated_at = _parse_datetime(
        source_report.get("started_at") if partial else candidate_payload.get("generated_at"),
        "REHEARSAL_FINANCIAL_SCOPE_TIME_INVALID",
    )
    if generated_at > now + timedelta(minutes=5) or now - generated_at > max_age:
        _fail("REHEARSAL_EVIDENCE_STALE")
    earliest_capture = generated_at
    raw_items = (
        result.get("captures")
        if partial and isinstance(result, dict)
        else candidate_payload.get("items")
    )
    if not isinstance(raw_items, list):
        _fail("REHEARSAL_FINANCIAL_SCOPE_SOURCE_INVALID")
    for raw_item in cast(list[object], raw_items):
        if partial and isinstance(raw_item, dict):
            raw_item = {"response_completed_at": [raw_item.get("response_completed_at")]}
        if not isinstance(raw_item, dict) or not isinstance(
            raw_item.get("response_completed_at"), list
        ):
            _fail("REHEARSAL_FINANCIAL_SCOPE_SOURCE_INVALID")
        for completed_value in cast(list[object], raw_item["response_completed_at"]):
            completed_at = _parse_datetime(
                completed_value, "REHEARSAL_FINANCIAL_SCOPE_TIME_INVALID"
            )
            if completed_at > now + timedelta(minutes=5) or now - completed_at > max_age:
                _fail("REHEARSAL_EVIDENCE_STALE")
            earliest_capture = min(earliest_capture, completed_at)
    artifacts = source_report.get("encrypted_artifacts")
    artifact_root_name = source_report.get("artifact_root")
    if not isinstance(artifacts, list) or not isinstance(artifact_root_name, str):
        _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_INVALID")
    artifact_root = source_path.parent / artifact_root_name
    if artifact_root.is_symlink() or not artifact_root.is_dir():
        _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_INVALID")
    listed_paths: set[str] = set()
    for raw_artifact in cast(list[object], artifacts):
        if not isinstance(raw_artifact, dict):
            _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_INVALID")
        artifact = cast(dict[str, Any], raw_artifact)
        path = artifact.get("path")
        digest = artifact.get("ciphertext_sha256")
        size = artifact.get("size_bytes")
        if (
            not isinstance(path, str)
            or not path.startswith(f"{artifact_root_name}/")
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size <= 0
            or path in listed_paths
        ):
            _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_INVALID")
        artifact_path = _resolve_artifact(source_path.parent, path, digest)
        try:
            metadata = artifact_path.lstat()
        except OSError:
            _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_INVALID")
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != size:
            _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_INVALID")
        listed_paths.add(path)
    observed_paths: set[str] = set()
    for artifact_path in artifact_root.rglob("*"):
        if artifact_path.is_symlink():
            _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_INVALID")
        if artifact_path.is_dir():
            continue
        if not artifact_path.is_file():
            _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_INVALID")
        observed_paths.add(artifact_path.relative_to(source_path.parent).as_posix())
    if observed_paths != listed_paths:
        _fail("REHEARSAL_FINANCIAL_SCOPE_ARTIFACT_LEDGER_MISMATCH")
    source_finished = _parse_datetime(
        source_report.get("finished_at"), "REHEARSAL_FINANCIAL_SCOPE_TIME_INVALID"
    )
    if source_finished > now + timedelta(minutes=5) or now - source_finished > max_age:
        _fail("REHEARSAL_EVIDENCE_STALE")
    validity_deadlines.append(min(earliest_capture, source_finished) + max_age)
    try:
        if partial:
            expected = build_financial_scope_partial_receipt(
                scope_report=source_report,
                scope_report_sha256=cast(str, source_ref.get("sha256")),
                target_trade_date=expected_date,
                release_universe_sha256=expected_universe,
                provider_identities_sha256=expected_provider_digest,
                expected_release_asset_codes=expected_release_asset_codes,
                frozen_provider_identities=frozen_provider_identities,
            )
            if (
                canonical_sha256(report) != canonical_sha256(expected)
                or report.get("candidate_sha") != expected_candidate
                or report.get("candidate_image_id") != expected_image_id
            ):
                _fail("S6_FINANCIAL_SCOPE_PARTIAL_INVALID")
            return source_report
        validate_financial_scope_capacity_receipt(
            receipt=report,
            scope_report=source_report,
            scope_report_sha256=cast(str, source_ref.get("sha256")),
            expected_candidate=expected_candidate,
            expected_image_id=expected_image_id,
            expected_trade_date=expected_date,
            expected_release_universe_sha256=expected_universe,
            expected_provider_identities_sha256=expected_provider_digest,
            expected_release_asset_codes=expected_release_asset_codes,
            frozen_provider_identities=frozen_provider_identities,
        )
    except FinancialScopeCapacityReceiptError as exc:
        _fail(exc.code)
    return source_report


def _validate_akshare_financial_slice(
    report: dict[str, Any],
    *,
    regression_report: dict[str, Any],
    expected_date: str,
) -> None:
    """Require one isolated N=1 sync, two exact audit links, and CI zero-write proofs."""

    _require_candidate_attestation(report)
    database = report.get("database")
    redis = report.get("redis")
    provider = report.get("selected_provider")
    seed = report.get("request_seed")
    sync = report.get("sync")
    captures = report.get("captures")
    if not all(isinstance(value, dict) for value in (database, redis, provider, seed, sync)):
        _fail("REHEARSAL_FINANCIAL_SLICE_REPORT_INVALID")
    database_value = cast(dict[str, Any], database)
    redis_value = cast(dict[str, Any], redis)
    provider_value = cast(dict[str, Any], provider)
    seed_value = cast(dict[str, Any], seed)
    sync_value = cast(dict[str, Any], sync)
    if (
        database_value.get("vendor") != "postgresql"
        or database_value.get("scope") != "disposable"
        or database_value.get("release_rehearsal_guard") is not True
        or re.fullmatch(r"agom-s6-postgres-[a-z0-9-]+", str(database_value.get("host") or ""))
        is None
        or re.fullmatch(r"agom_release_rehearsal_[a-z0-9_]+", str(database_value.get("name") or ""))
        is None
        or SHA256_PATTERN.fullmatch(str(database_value.get("identity_sha256") or "")) is None
        or redis_value.get("scope") != "disposable"
        or redis_value.get("ping_verified") is not True
        or redis_value.get("host") != redis_value.get("expected_host")
        or re.fullmatch(r"agom-s6-redis-[a-z0-9-]+", str(redis_value.get("host") or "")) is None
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_ISOLATION_INVALID")
    provider_id = provider_value.get("provider_id")
    role = provider_value.get("frozen_identity_role")
    source = provider_value.get("frozen_identity_source")
    route_digest = provider_value.get("frozen_route_identity_sha256")
    identities = report.get("provider_identities")
    if (
        isinstance(provider_id, bool)
        or not isinstance(provider_id, int)
        or provider_id <= 0
        or provider_value.get("source_type") != "akshare"
        or not isinstance(role, str)
        or role != f"{PROVIDER_FINANCIAL_ROUTE_ROLE_PREFIX}{provider_id}"
        or source != "akshare_financial"
        or not isinstance(identities, list)
        or SHA256_PATTERN.fullmatch(str(route_digest or "")) is None
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_PROVIDER_INVALID")
    matching_identities = [
        item
        for item in cast(list[object], identities)
        if isinstance(item, dict)
        and item.get("provider_id") == provider_id
        and item.get("role") == role
        and item.get("source") == "akshare_financial"
    ]
    if (
        len(matching_identities) != 1
        or hashlib.sha256(
            json.dumps(
                matching_identities[0],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        != route_digest
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_PROVIDER_INVALID")
    financial_route = report.get("financial_route")
    if not isinstance(financial_route, dict):
        _fail("REHEARSAL_FINANCIAL_SLICE_ROUTE_INVALID")
    financial_route_value = cast(dict[str, Any], financial_route)
    frozen_route_identity = financial_route_value.get("provider_route_identity")
    source_time_contract = financial_route_value.get("source_time_contract")
    expected_contract = _akshare_financial_source_time_contract()
    if (
        not isinstance(frozen_route_identity, dict)
        or frozen_route_identity != matching_identities[0]
        or financial_route_value.get("provider_route_identity_sha256") != route_digest
        or financial_route_value.get("endpoint") != expected_contract.get("endpoint")
        or source_time_contract != expected_contract
        or not str(frozen_route_identity.get("endpoint_id") or "").startswith("akshare-financial-")
        or not str(frozen_route_identity.get("version") or "").endswith(
            f"-contract-{str(expected_contract.get('contract_sha256') or '')[:12]}"
        )
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_ROUTE_INVALID")
    egress_routes = report.get("egress_routes")
    if not isinstance(egress_routes, list) or len(egress_routes) != 2:
        _fail("REHEARSAL_FINANCIAL_SLICE_EGRESS_ROUTE_INVALID")
    expected_egress_datasets = {
        "equity.financial.fact",
        "equity.financial.source-time",
    }
    observed_egress_datasets: set[str] = set()
    expected_egress_host = str(expected_contract.get("endpoint") or "").split("/", maxsplit=1)[0]
    for raw_route in cast(list[object], egress_routes):
        if not isinstance(raw_route, dict):
            _fail("REHEARSAL_FINANCIAL_SLICE_EGRESS_ROUTE_INVALID")
        route = cast(dict[str, Any], raw_route)
        dataset_key = route.get("dataset_key")
        rule_id = route.get("rule_id")
        deployment_region = route.get("deployment_region")
        if (
            not isinstance(dataset_key, str)
            or dataset_key not in expected_egress_datasets
            or dataset_key in observed_egress_datasets
            or isinstance(rule_id, bool)
            or not isinstance(rule_id, int)
            or rule_id <= 0
            or route.get("strategy") not in {"direct", "fixed", "direct_fallback"}
            or route.get("matched_domain") != expected_egress_host
            or isinstance(route.get("candidate_count"), bool)
            or not isinstance(route.get("candidate_count"), int)
            or not 1 <= route["candidate_count"] <= 2
            or not isinstance(deployment_region, str)
            or not deployment_region.strip()
            or deployment_region != deployment_region.strip().lower()
        ):
            _fail("REHEARSAL_FINANCIAL_SLICE_EGRESS_ROUTE_INVALID")
        observed_egress_datasets.add(dataset_key)
    if observed_egress_datasets != expected_egress_datasets:
        _fail("REHEARSAL_FINANCIAL_SLICE_EGRESS_ROUTE_INVALID")
    asset_code = seed_value.get("asset_code")
    announcement_date = seed_value.get("announcement_date")
    seed_basis = seed_value.get("basis")
    try:
        parsed_seed_date = date.fromisoformat(cast(str, announcement_date))
        parsed_target_date = date.fromisoformat(expected_date)
    except (TypeError, ValueError):
        _fail("REHEARSAL_FINANCIAL_SLICE_SEED_INVALID")
    if (
        not isinstance(asset_code, str)
        or ASSET_CODE_PATTERN.fullmatch(asset_code) is None
        or parsed_seed_date > parsed_target_date
        or seed_value.get("source") != "akshare"
        or seed_value.get("provenance_is_seed_only") is not True
        or seed_basis
        not in {
            "typed_source_time_announcement_date_untrusted",
            "legacy_announced_at_date_untrusted",
            "legacy_available_at_date_untrusted",
        }
        or SHA256_PATTERN.fullmatch(str(seed_value.get("legacy_fact_id_sha256") or "")) is None
        or SHA256_PATTERN.fullmatch(str(seed_value.get("selection_sha256") or "")) is None
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_SEED_INVALID")
    counts = {
        "requested": 1,
        "succeeded": 1,
        "failed": 0,
        "planned_provider_requests": 2,
        "provider_request_count": 2,
        "atomic_fact_write_count": 1,
    }
    for key, expected in counts.items():
        if type(sync_value.get(key)) is not int or sync_value.get(key) != expected:
            _fail("REHEARSAL_FINANCIAL_SLICE_COUNT_INVALID")
    stored = sync_value.get("stored")
    if type(stored) is not int or stored <= 0:
        _fail("REHEARSAL_FINANCIAL_SLICE_NOT_STORED")
    for key in ("typed_fact_evidence_count", "source_time_witness_count"):
        if type(sync_value.get(key)) is not int or sync_value.get(key) != stored:
            _fail("REHEARSAL_FINANCIAL_SLICE_TYPED_EVIDENCE_INVALID")
    if not isinstance(captures, list) or len(captures) != 2:
        _fail("REHEARSAL_FINANCIAL_SLICE_CAPTURE_INVALID")
    expected_datasets = {"equity.financial.fact", "equity.financial.source-time"}
    observed_datasets: set[str] = set()
    capture_ids: set[str] = set()
    audit_ids: set[str] = set()
    for raw_capture in cast(list[object], captures):
        if not isinstance(raw_capture, dict):
            _fail("REHEARSAL_FINANCIAL_SLICE_CAPTURE_INVALID")
        capture = cast(dict[str, Any], raw_capture)
        dataset = capture.get("dataset_key")
        capture_id = capture.get("capture_id")
        raw_audit_id = capture.get("raw_audit_id")
        if (
            not isinstance(dataset, str)
            or dataset not in expected_datasets
            or dataset in observed_datasets
            or not isinstance(capture_id, str)
            or UUID_PATTERN.fullmatch(capture_id) is None
            or capture_id in capture_ids
            or not isinstance(raw_audit_id, str)
            or not raw_audit_id.isdecimal()
            or int(raw_audit_id) <= 0
            or raw_audit_id in audit_ids
            or type(capture.get("raw_audit_count")) is not int
            or capture.get("raw_audit_count") != 1
            or capture.get("raw_audit_status") != "ok"
            or type(capture.get("raw_audit_provider_id")) is not int
            or capture.get("raw_audit_provider_id") != provider_id
            or SHA256_PATTERN.fullmatch(str(capture.get("body_sha256") or "")) is None
            or capture.get("raw_audit_body_sha256") != capture.get("body_sha256")
            or type(capture.get("body_size_bytes")) is not int
            or capture.get("body_size_bytes", 0) <= 0
            or type(capture.get("typed_evidence_count")) is not int
            or capture.get("typed_evidence_count") != stored
            or type(capture.get("witness_coverage_count")) is not int
            or capture.get("witness_coverage_count") != stored
        ):
            _fail("REHEARSAL_FINANCIAL_SLICE_CAPTURE_INVALID")
        observed_datasets.add(dataset)
        capture_ids.add(capture_id)
        audit_ids.add(raw_audit_id)
    if observed_datasets != expected_datasets:
        _fail("REHEARSAL_FINANCIAL_SLICE_CAPTURE_INVALID")
    failure_evidence = report.get("failure_evidence")
    if not isinstance(failure_evidence, dict):
        _fail("REHEARSAL_FINANCIAL_SLICE_FAILURE_PROOF_MISSING")
    failure_payload = cast(dict[str, Any], failure_evidence)
    proof_cases = failure_payload.get("zero_fact_write_test_cases")
    if (
        failure_payload.get("source") != "candidate_regression_evidence"
        or failure_payload.get("failure_isolated_before_real_provider_egress") is not True
        or not isinstance(proof_cases, list)
        or tuple(proof_cases) != FINANCIAL_ZERO_WRITE_PROOF_CASES
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_FAILURE_PROOF_INVALID")
    regression_required = regression_report.get("required_tests")
    if not isinstance(regression_required, list) or not set(
        FINANCIAL_ZERO_WRITE_PROOF_CASES
    ).issubset(set(regression_required)):
        _fail("REHEARSAL_FINANCIAL_SLICE_FAILURE_PROOF_INVALID")
    expected_junit_digest = failure_payload.get("junit_sha256")
    if (
        not isinstance(expected_junit_digest, str)
        or SHA256_PATTERN.fullmatch(expected_junit_digest) is None
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_FAILURE_PROOF_INVALID")
    junit_artifacts = regression_report.get("junit_artifacts")
    if not isinstance(junit_artifacts, list) or not any(
        isinstance(item, dict)
        and Path(str(item.get("path") or "")).name == "financial-slice-sync-contracts.xml"
        and item.get("sha256") == expected_junit_digest
        for item in cast(list[object], junit_artifacts)
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_FAILURE_PROOF_INVALID")


def _akshare_financial_source_time_contract() -> dict[str, Any]:
    """Read the one active AKShare time contract from its governed registry."""

    path = (
        Path(__file__).resolve().parents[1]
        / "governance"
        / "financial_source_time_match_contracts.json"
    )
    try:
        payload: object = json.loads(read_regular_file(path.parent, path.name, 1_048_576))
    except (OSError, UnicodeError, json.JSONDecodeError, RehearsalFileReadError):
        _fail("REHEARSAL_FINANCIAL_SLICE_CONTRACT_INVALID")
    if not isinstance(payload, dict) or payload.get("status") != "active":
        _fail("REHEARSAL_FINANCIAL_SLICE_CONTRACT_INVALID")
    contracts = payload.get("contracts")
    if not isinstance(contracts, list):
        _fail("REHEARSAL_FINANCIAL_SLICE_CONTRACT_INVALID")
    matches = [
        item
        for item in cast(list[object], contracts)
        if isinstance(item, dict) and item.get("provider_name") == "akshare"
    ]
    if len(matches) != 1:
        _fail("REHEARSAL_FINANCIAL_SLICE_CONTRACT_INVALID")
    contract = cast(dict[str, Any], matches[0])
    if (
        contract.get("financial_dataset_key") != "equity.financial.fact"
        or contract.get("source_time_dataset_key") != "equity.financial.source-time"
        or not isinstance(contract.get("endpoint"), str)
        or not isinstance(contract.get("contract_id"), str)
        or not isinstance(contract.get("contract_version"), str)
        or not isinstance(contract.get("parser_version"), str)
        or not isinstance(contract.get("source_timezone"), str)
        or SHA256_PATTERN.fullmatch(str(contract.get("contract_sha256") or "")) is None
    ):
        _fail("REHEARSAL_FINANCIAL_SLICE_CONTRACT_INVALID")
    return contract


def _validate_first_financial_batch(
    *,
    manifest_path: Path,
    expected_candidate: str,
    expected_image: str,
    expected_date: str,
    expected_universe: str,
    expected_provider: str,
    expected_settings_raw: str,
    expected_settings_canonical: str,
    expected_repository: str,
    expected_run: int,
    expected_scope: str | None,
    now: datetime,
    max_age: timedelta,
) -> dict[str, object]:
    """Validate a bounded pilot with the existing CI, migration and atomic-write checks."""
    from apps.data_center.infrastructure.financial_first_batch_release import (
        FIRST_BATCH_CAPABILITIES,
        FIRST_BATCH_ENVIRONMENT_STAGES,
        FIRST_BATCH_PROFILE,
        FIRST_BATCH_REPORT_SCHEMAS,
        FIRST_BATCH_REQUIRED_CI_WORKFLOWS,
        first_batch_graph_digest,
        first_batch_policy,
        first_batch_reference,
        read_first_batch_json,
        validate_first_batch_manifest,
        validate_first_batch_report,
    )

    base = manifest_path.absolute().parent
    validity_deadlines: list[datetime] = []

    def validate_ci_set(value: object, candidate: str, publication_run: int) -> None:
        if not isinstance(value, dict) or set(value) != set(FIRST_BATCH_REQUIRED_CI_WORKFLOWS):
            _fail("FIRST_BATCH_CI_SET_INCOMPLETE")
        if value.get(REQUIRED_GITHUB_WORKFLOW) != publication_run:
            _fail("FIRST_BATCH_CI_SET_MISMATCH")
        for workflow, run_id in value.items():
            if type(run_id) is not int or run_id <= 0:
                _fail("FIRST_BATCH_CI_SET_INVALID")
            run = _load_github_run(expected_repository, run_id)
            repository = run.get("repository")
            if (
                not isinstance(repository, dict)
                or repository.get("full_name") != expected_repository
                or run.get("id") != run_id
                or run.get("head_sha") != candidate
                or run.get("name") != workflow
                or run.get("status") != "completed"
                or run.get("conclusion") != "success"
            ):
                _fail("FIRST_BATCH_CI_NOT_APPROVED")
            finished = _parse_datetime(run.get("updated_at"), "FIRST_BATCH_CI_TIME_INVALID")
            if finished > now + timedelta(minutes=5) or now - finished > max_age:
                _fail("FIRST_BATCH_CI_STALE")
            validity_deadlines.append(finished + max_age)

    try:
        profile = first_batch_policy(RELEASE_POLICY_PATH)
        manifest = read_first_batch_json(base, manifest_path.name)
        codes = validate_first_batch_manifest(manifest)
        original_graph = first_batch_graph_digest(
            base, manifest_path.name, validity_deadlines=validity_deadlines, max_age=max_age
        )
    except (OSError, ValueError) as exc:
        raise RehearsalValidationError("FIRST_BATCH_MANIFEST_OR_POLICY_INVALID") from exc
    if (
        expected_scope is None
        or manifest.get("batch_scope_sha256") != expected_scope
        or profile.get("github_repository") != expected_repository
        or max_age > timedelta(hours=24)
    ):
        _fail("FIRST_BATCH_SCOPE_OR_AUTHORITY_MISMATCH")
    expected = {
        "candidate_sha": expected_candidate,
        "candidate_image_id": expected_image,
        "target_trade_date": expected_date,
        "universe_sha256": expected_universe,
        "provider_identities_sha256": expected_provider,
        "provider_settings_raw_file_sha256": expected_settings_raw,
        "provider_settings_canonical_payload_sha256": expected_settings_canonical,
    }
    if any(manifest.get(key) != value for key, value in expected.items()):
        _fail("FIRST_BATCH_MANIFEST_IDENTITY_MISMATCH")
    release_tag = manifest.get("release_tag")
    if (
        not isinstance(release_tag, str)
        or re.fullmatch(r"[0-9]{14}", release_tag) is None
        or manifest.get("image_tag") != f"agomtradepro-web:{release_tag}"
    ):
        _fail("FIRST_BATCH_MANIFEST_IDENTITY_MISMATCH")
    if _validate_provider_identities(manifest.get("provider_identities")) != expected_provider:
        _fail("FIRST_BATCH_PROVIDER_MISMATCH")
    references = manifest.get("reports")
    if not isinstance(references, list) or len(references) != len(FIRST_BATCH_REPORT_SCHEMAS):
        _fail("FIRST_BATCH_REPORT_SET_INVALID")
    reports: dict[str, dict[str, Any]] = {}
    paths: dict[str, Path] = {}
    _validate_bundle_resources(base)
    for value in references:
        if not isinstance(value, dict):
            _fail("FIRST_BATCH_REPORT_SET_INVALID")
        kind = value.get("kind")
        if not isinstance(kind, str) or kind not in FIRST_BATCH_REPORT_SCHEMAS or kind in reports:
            _fail("FIRST_BATCH_REPORT_SET_INVALID")
        path = _resolve_artifact(base, value.get("path"), value.get("sha256"))
        try:
            report = read_first_batch_json(path.parent, path.name)
        except (OSError, ValueError) as exc:
            raise RehearsalValidationError("FIRST_BATCH_REPORT_INVALID") from exc
        paths[kind] = path
        reports[kind] = report
        if kind != "first_financial_batch":
            _validate_common_report(
                report=report,
                kind=kind,
                expected_candidate=expected_candidate,
                expected_image_id=expected_image,
                expected_date=expected_date,
                expected_universe=expected_universe,
                expected_provider_digest=expected_provider,
                now=now,
                max_age=max_age,
            )
        elif (
            any(
                report.get(key) != value
                for key, value in expected.items()
                if key
                not in {
                    "provider_settings_raw_file_sha256",
                    "provider_settings_canonical_payload_sha256",
                }
            )
            or report.get("batch_scope_sha256") != expected_scope
            or report.get("asset_codes") != list(codes)
        ):
            _fail("FIRST_BATCH_REPORT_IDENTITY_MISMATCH")
    try:
        validate_first_batch_report(
            reports["first_financial_batch"],
            paths["first_financial_batch"].parent,
            now=now,
            max_age=max_age,
        )
    except (OSError, ValueError) as exc:
        raise RehearsalValidationError("FIRST_BATCH_SAFETY_OR_TRIAL_INVALID") from exc
    _validate_isolated_database_migrations(reports["isolated_database_migrations"])
    _validate_isolated_write(
        reports["isolated_write_rehearsal"],
        paths["isolated_write_rehearsal"].parent,
        expected_candidate=expected_candidate,
        expected_image_id=expected_image,
        expected_date=expected_date,
        expected_universe=expected_universe,
        expected_provider_digest=expected_provider,
    )
    _validate_policy_parity(
        reports["production_policy_parity"],
        paths["production_policy_parity"].parent,
        expected_raw_file_sha256=expected_settings_raw,
        expected_canonical_payload_sha256=expected_settings_canonical,
    )
    _validate_regression(
        reports["candidate_regression_evidence"],
        paths["candidate_regression_evidence"].parent,
        expected_candidate,
        expected_repository,
        expected_run,
        now,
        max_age,
        validity_deadlines,
    )
    scoped = reports["first_financial_batch"]
    validate_ci_set(scoped.get("candidate_ci_runs"), expected_candidate, expected_run)
    scoped_root = paths["first_financial_batch"].parent
    try:
        compatibility = first_batch_reference(scoped_root, scoped.get("compatibility"))
        compatibility_reference = scoped["compatibility"]
        assert isinstance(compatibility_reference, dict)
        compatibility_root = scoped_root / Path(str(compatibility_reference["path"])).parent
        standby_ref = compatibility.get("standby_regression")
        standby_report = first_batch_reference(compatibility_root, standby_ref)
        assert isinstance(standby_ref, dict)
        standby_path = compatibility_root / Path(str(standby_ref["path"]))
        standby_sha = str(compatibility["standby_candidate_sha"])
        standby_run = standby_report.get("github_run_id")
        if type(standby_run) is not int or standby_run <= 0:
            raise ValueError("invalid standby CI")
        _validate_common_report(
            report=standby_report,
            kind="candidate_regression_evidence",
            expected_candidate=standby_sha,
            expected_image_id=str(compatibility["standby_image_id"]),
            expected_date=expected_date,
            expected_universe=expected_universe,
            expected_provider_digest=expected_provider,
            now=now,
            max_age=max_age,
        )
        _validate_regression(
            standby_report,
            standby_path.parent,
            standby_sha,
            expected_repository,
            standby_run,
            now,
            max_age,
            validity_deadlines,
        )
        validate_ci_set(compatibility.get("standby_ci_runs"), standby_sha, standby_run)
        environment = first_batch_reference(scoped_root, scoped.get("environment"))
        categories, _, minimum_disk, _, minimum_memory = _stage_environment_contract_policy()
        _validate_stage_environment_matrix(
            environment,
            FIRST_BATCH_ENVIRONMENT_STAGES,
            categories,
            minimum_disk,
            minimum_memory,
        )
        observations = environment.get("observations")
        if not isinstance(observations, dict):
            _fail("FIRST_BATCH_ENVIRONMENT_OBSERVATIONS_INVALID")
        observed_at = _parse_datetime(
            observations.get("observed_at"), "FIRST_BATCH_ENVIRONMENT_OBSERVATIONS_INVALID"
        )
        if observed_at > now + timedelta(minutes=5) or now - observed_at > max_age:
            _fail("FIRST_BATCH_ENVIRONMENT_OBSERVATIONS_STALE")
        validity_deadlines.append(observed_at + max_age)
        migration = reports["isolated_database_migrations"]
        if (
            compatibility.get("migration_plan") != migration.get("pending_before")
            or any(
                environment.get(k) != migration.get(k) for k in ("database_name", "database_host")
            )
            or scoped.get("database_identity_sha256")
            != reports["isolated_write_rehearsal"].get("database_identity_sha256")
            or first_batch_graph_digest(base, manifest_path.name) != original_graph
        ):
            raise ValueError("database or evidence changed")
    except RehearsalValidationError:
        raise
    except (OSError, ValueError) as exc:
        raise RehearsalValidationError("FIRST_BATCH_DEPLOYMENT_SAFETY_INVALID") from exc
    # Evidence custody is the same trusted-transfer boundary as full S6; this is
    # independently re-executed at production approval, not a caller success flag.
    return {
        "outcome": "success",
        "profile": FIRST_BATCH_PROFILE,
        "capabilities": FIRST_BATCH_CAPABILITIES,
        "batch_scope_sha256": expected_scope,
        **expected,
        "validated_reports": sorted(FIRST_BATCH_REPORT_SCHEMAS),
        "valid_until": min(validity_deadlines).isoformat(),
    }


def validate_release_rehearsal(
    *,
    manifest_path: Path,
    expected_candidate: str,
    expected_target_date: str,
    expected_universe_sha256: str,
    expected_provider_identities_sha256: str,
    expected_provider_settings_raw_file_sha256: str,
    expected_provider_settings_canonical_payload_sha256: str,
    expected_candidate_image_id: str,
    expected_github_repository: str,
    expected_github_run_id: int,
    max_age_hours: float,
    now: datetime | None = None,
    profile: str = "full-market",
    expected_batch_scope_sha256: str | None = None,
) -> dict[str, object]:
    """Validate the requested profile and report its earliest evidence deadline."""
    if COMMIT_PATTERN.fullmatch(expected_candidate) is None:
        _fail("REHEARSAL_EXPECTED_CANDIDATE_INVALID")
    try:
        date.fromisoformat(expected_target_date)
    except ValueError:
        _fail("REHEARSAL_EXPECTED_DATE_INVALID")
    if SHA256_PATTERN.fullmatch(expected_universe_sha256) is None:
        _fail("REHEARSAL_EXPECTED_UNIVERSE_INVALID")
    if SHA256_PATTERN.fullmatch(expected_provider_identities_sha256) is None:
        _fail("REHEARSAL_EXPECTED_PROVIDER_INVALID")
    for digest in (
        expected_provider_settings_raw_file_sha256,
        expected_provider_settings_canonical_payload_sha256,
    ):
        if SHA256_PATTERN.fullmatch(digest) is None:
            _fail("REHEARSAL_EXPECTED_POLICY_SETTINGS_INVALID")
    if IMAGE_ID_PATTERN.fullmatch(expected_candidate_image_id) is None:
        _fail("REHEARSAL_EXPECTED_IMAGE_INVALID")
    if (
        re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", expected_github_repository) is None
        or isinstance(expected_github_run_id, bool)
        or expected_github_run_id <= 0
    ):
        _fail("REHEARSAL_EXPECTED_GITHUB_RUN_INVALID")
    if not math.isfinite(max_age_hours) or max_age_hours <= 0:
        _fail("REHEARSAL_MAX_AGE_INVALID")
    raw_now = now or datetime.now(UTC)
    if raw_now.utcoffset() is None:
        _fail("REHEARSAL_NOW_INVALID")
    observed_now = raw_now.astimezone(UTC)
    if profile == "first-financial-batch":
        return _validate_first_financial_batch(
            manifest_path=manifest_path,
            expected_candidate=expected_candidate,
            expected_image=expected_candidate_image_id,
            expected_date=expected_target_date,
            expected_universe=expected_universe_sha256,
            expected_provider=expected_provider_identities_sha256,
            expected_settings_raw=expected_provider_settings_raw_file_sha256,
            expected_settings_canonical=expected_provider_settings_canonical_payload_sha256,
            expected_repository=expected_github_repository,
            expected_run=expected_github_run_id,
            expected_scope=expected_batch_scope_sha256,
            now=observed_now,
            max_age=timedelta(hours=max_age_hours),
        )
    if profile != "full-market" or expected_batch_scope_sha256 is not None:
        _fail("REHEARSAL_PROFILE_INVALID")
    manifest = _read_json(manifest_path, "REHEARSAL_MANIFEST_INVALID")
    if manifest.get("schema") != "release.rehearsal-manifest.v1":
        _fail("REHEARSAL_MANIFEST_SCHEMA_INVALID")
    if (
        manifest.get("candidate_sha") != expected_candidate
        or manifest.get("target_trade_date") != expected_target_date
        or manifest.get("universe_sha256") != expected_universe_sha256
        or manifest.get("provider_identities_sha256") != expected_provider_identities_sha256
        or manifest.get("candidate_image_id") != expected_candidate_image_id
    ):
        _fail("REHEARSAL_MANIFEST_IDENTITY_MISMATCH")
    release_tag = manifest.get("release_tag")
    image_tag = manifest.get("image_tag")
    if (
        not isinstance(release_tag, str)
        or re.fullmatch(r"[0-9]{14}", release_tag) is None
        or image_tag != f"agomtradepro-web:{release_tag}"
    ):
        _fail("REHEARSAL_MANIFEST_IDENTITY_MISMATCH")
    manifest_raw_settings_digest = manifest.get("provider_settings_raw_file_sha256")
    manifest_canonical_settings_digest = manifest.get("provider_settings_canonical_payload_sha256")
    if (
        not isinstance(manifest_raw_settings_digest, str)
        or SHA256_PATTERN.fullmatch(manifest_raw_settings_digest) is None
        or not isinstance(manifest_canonical_settings_digest, str)
        or SHA256_PATTERN.fullmatch(manifest_canonical_settings_digest) is None
    ):
        _fail("REHEARSAL_MANIFEST_POLICY_SETTINGS_INVALID")
    if (
        manifest_raw_settings_digest != expected_provider_settings_raw_file_sha256
        or manifest_canonical_settings_digest != expected_provider_settings_canonical_payload_sha256
    ):
        _fail("REHEARSAL_MANIFEST_POLICY_SETTINGS_MISMATCH")
    reports = manifest.get("reports")
    if not isinstance(reports, list) or len(reports) != len(REQUIRED_REPORT_SCHEMAS):
        _fail("REHEARSAL_REPORT_SET_INCOMPLETE")
    references: dict[str, dict[str, Any]] = {}
    for reference in cast(list[object], reports):
        if not isinstance(reference, dict):
            _fail("REHEARSAL_REPORT_REFERENCE_INVALID")
        reference_payload = cast(dict[str, Any], reference)
        kind = reference_payload.get("kind")
        if not isinstance(kind, str) or kind not in REQUIRED_REPORT_SCHEMAS or kind in references:
            _fail("REHEARSAL_REPORT_SET_INVALID")
        references[kind] = reference_payload
    if set(references) != set(REQUIRED_REPORT_SCHEMAS):
        _fail("REHEARSAL_REPORT_SET_INCOMPLETE")
    base = manifest_path.resolve().parent
    _validate_bundle_resources(base)
    loaded_reports: dict[str, dict[str, Any]] = {}
    validity_deadlines: list[datetime] = []
    report_paths: dict[str, Path] = {}
    for kind in REQUIRED_REPORT_SCHEMAS:
        reference = references[kind]
        report_path = _resolve_artifact(base, reference.get("path"), reference.get("sha256"))
        report = _read_json(report_path, "REHEARSAL_REPORT_INVALID")
        _validate_common_report(
            report=report,
            kind=kind,
            expected_candidate=expected_candidate,
            expected_image_id=expected_candidate_image_id,
            expected_date=expected_target_date,
            expected_universe=expected_universe_sha256,
            expected_provider_digest=expected_provider_identities_sha256,
            now=observed_now,
            max_age=timedelta(hours=max_age_hours),
            validity_deadlines=validity_deadlines,
        )
        loaded_reports[kind] = report
        report_paths[kind] = report_path
    release_universe = manifest.get("release_universe")
    provider_identities = manifest.get("provider_identities")
    full_universe_report = loaded_reports["full_universe_capacity"]
    full_asset_codes = full_universe_report.get("asset_codes")
    financial_slice_identities = loaded_reports["akshare_financial_slice"].get(
        "provider_identities"
    )
    if (
        not isinstance(release_universe, dict)
        or set(release_universe) != {"asset_count", "asset_codes", "sha256"}
        or not isinstance(full_asset_codes, list)
        or release_universe.get("asset_codes") != full_asset_codes
        or release_universe.get("asset_count") != len(full_asset_codes)
        or release_universe.get("sha256") != expected_universe_sha256
        or not isinstance(provider_identities, list)
        or provider_identities != financial_slice_identities
        or _validate_provider_identities(provider_identities) != expected_provider_identities_sha256
    ):
        _fail("REHEARSAL_MANIFEST_IDENTITY_MISMATCH")
    try:
        normalized_provider_identities = tuple(
            rehearsal_identity_dict(identity)
            for identity in parse_rehearsal_identities(provider_identities)
        )
    except ValueError:
        _fail("REHEARSAL_MANIFEST_IDENTITY_MISMATCH")
    _validate_isolated_database_migrations(loaded_reports["isolated_database_migrations"])
    capacity = _validate_capacity(
        loaded_reports["full_universe_capacity"],
        report_paths["full_universe_capacity"].parent,
        expected_candidate=expected_candidate,
        expected_image_id=expected_candidate_image_id,
        expected_date=expected_target_date,
        expected_universe=expected_universe_sha256,
        expected_provider_digest=expected_provider_identities_sha256,
    )
    _validate_real_replay(
        loaded_reports["real_response_unit_replay"],
        report_paths["real_response_unit_replay"].parent,
        expected_candidate=expected_candidate,
        expected_image_id=expected_candidate_image_id,
        expected_date=expected_target_date,
        expected_universe=expected_universe_sha256,
        expected_provider_digest=expected_provider_identities_sha256,
        capacity=capacity,
    )
    _validate_isolated_write(
        loaded_reports["isolated_write_rehearsal"],
        report_paths["isolated_write_rehearsal"].parent,
        expected_candidate=expected_candidate,
        expected_image_id=expected_candidate_image_id,
        expected_date=expected_target_date,
        expected_universe=expected_universe_sha256,
        expected_provider_digest=expected_provider_identities_sha256,
    )
    _validate_policy_parity(
        loaded_reports["production_policy_parity"],
        report_paths["production_policy_parity"].parent,
        expected_raw_file_sha256=manifest_raw_settings_digest,
        expected_canonical_payload_sha256=manifest_canonical_settings_digest,
    )
    _validate_regression(
        loaded_reports["candidate_regression_evidence"],
        report_paths["candidate_regression_evidence"].parent,
        expected_candidate,
        expected_github_repository,
        expected_github_run_id,
        observed_now,
        timedelta(hours=max_age_hours),
        validity_deadlines,
    )
    _validate_akshare_financial_slice(
        loaded_reports["akshare_financial_slice"],
        regression_report=loaded_reports["candidate_regression_evidence"],
        expected_date=expected_target_date,
    )
    scope_codes = tuple(cast(list[str], release_universe["asset_codes"]))
    scope_source = _validate_financial_scope_capacity(
        loaded_reports["financial_scope_capacity"],
        report_paths["financial_scope_capacity"],
        expected_candidate=expected_candidate,
        expected_image_id=expected_candidate_image_id,
        expected_date=expected_target_date,
        expected_universe=expected_universe_sha256,
        expected_provider_digest=expected_provider_identities_sha256,
        expected_release_asset_codes=scope_codes,
        frozen_provider_identities=normalized_provider_identities,
        now=observed_now,
        max_age=timedelta(hours=max_age_hours),
        validity_deadlines=validity_deadlines,
    )
    _validate_financial_scope_authorization(
        loaded_reports["financial_scope_authorization"],
        source=scope_source,
        expected_release_asset_codes=scope_codes,
        migration_report=loaded_reports["isolated_database_migrations"],
        financial_slice_report=loaded_reports["akshare_financial_slice"],
        now=observed_now,
        validity_deadlines=validity_deadlines,
    )
    _validate_stage_environment_preflight(
        loaded_reports["stage_environment_preflight"],
        report_paths["stage_environment_preflight"].parent,
        expected_candidate,
        expected_github_repository,
        expected_github_run_id,
    )
    capabilities = {
        "market_refresh": True,
        "financial_refresh": loaded_reports["financial_scope_capacity"].get("outcome") == "success",
    }
    if manifest.get("capabilities", capabilities) != capabilities or (
        not capabilities["financial_refresh"] and "capabilities" not in manifest
    ):
        _fail("REHEARSAL_CAPABILITIES_MISMATCH")
    return {
        "outcome": "success" if capabilities["financial_refresh"] else "partial",
        "capabilities": capabilities,
        "candidate_sha": expected_candidate,
        "candidate_image_id": expected_candidate_image_id,
        "target_trade_date": expected_target_date,
        "universe_sha256": expected_universe_sha256,
        "provider_settings_raw_file_sha256": manifest_raw_settings_digest,
        "provider_settings_canonical_payload_sha256": manifest_canonical_settings_digest,
        "validated_reports": sorted(REQUIRED_REPORT_SCHEMAS),
        "valid_until": min(validity_deadlines).isoformat(),
    }


def main() -> int:
    """Validate command-line release evidence without collecting or mutating data."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument(
        "--profile", choices=("full-market", "first-financial-batch"), default="full-market"
    )
    parser.add_argument("--expected-batch-scope-sha256")
    parser.add_argument("--expected-candidate", required=True)
    parser.add_argument("--expected-target-date", required=True)
    parser.add_argument("--expected-universe-sha256", required=True)
    parser.add_argument("--expected-provider-identities-sha256", required=True)
    parser.add_argument("--expected-provider-settings-raw-file-sha256", required=True)
    parser.add_argument("--expected-provider-settings-canonical-payload-sha256", required=True)
    parser.add_argument("--expected-candidate-image-id", required=True)
    parser.add_argument("--expected-github-repository", required=True)
    parser.add_argument("--expected-github-run-id", required=True, type=int)
    parser.add_argument("--max-age-hours", type=float, default=24.0)
    args = parser.parse_args()
    try:
        result = validate_release_rehearsal(
            manifest_path=args.manifest,
            expected_candidate=args.expected_candidate,
            expected_target_date=args.expected_target_date,
            expected_universe_sha256=args.expected_universe_sha256,
            expected_provider_identities_sha256=args.expected_provider_identities_sha256,
            expected_provider_settings_raw_file_sha256=(
                args.expected_provider_settings_raw_file_sha256
            ),
            expected_provider_settings_canonical_payload_sha256=(
                args.expected_provider_settings_canonical_payload_sha256
            ),
            expected_candidate_image_id=args.expected_candidate_image_id,
            expected_github_repository=args.expected_github_repository,
            expected_github_run_id=args.expected_github_run_id,
            max_age_hours=args.max_age_hours,
            profile=args.profile,
            expected_batch_scope_sha256=args.expected_batch_scope_sha256,
        )
    except RehearsalValidationError as exc:
        print(json.dumps({"outcome": "blocked", "code": exc.code}), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
