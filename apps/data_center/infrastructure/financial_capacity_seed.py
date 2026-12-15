"""Verify a dual-reviewed cold start without manufacturing persisted business facts."""

from __future__ import annotations

import re
from datetime import date, datetime
from uuid import UUID

from django.utils import timezone

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    FinancialCapacityManifestSnapshot,
    FinancialCapacityWorkflowError,
    FinancialPublicationSlice,
    _canonical_sha256,
)
from apps.data_center.application.financial_scope_capacity_input import (
    FinancialScopeCapacityInput,
    validate_capacity_scope_input,
)
from apps.data_center.domain.entities import ProviderConfig
from apps.data_center.domain.financial_scope_discovery import FinancialScopeDiscoveryAsset
from apps.data_center.financial_source_time_composition import (
    verify_provider_financial_source_time_evidence,
)
from apps.data_center.infrastructure.financial_capacity_seed_custody import (
    CUSTODY_SCHEMA,
    SeedAuditArchive,
    read_seed_custody,
)
from apps.data_center.infrastructure.financial_decision_evidence_codec import (
    decode_financial_decision_evidence,
    encode_financial_decision_evidence,
)
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    NativeBatchInputs,
    current_native_batch_pin,
)
from apps.data_center.infrastructure.financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from core.exceptions import DataFetchError, DataValidationError

_SCHEMA = "financial.capacity-typed-seed.v1"


def _digest(value: object) -> str:
    if type(value) is not str or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Invalid seed digest")
    return value


def _verified_row(
    raw: object,
    scoped: FinancialScopeDiscoveryAsset,
    period: date,
    provider: ProviderConfig,
    captures: set[str],
    now: datetime,
    archive: SeedAuditArchive | None,
) -> str:
    if not isinstance(raw, dict) or raw.keys() != {"run_id", "decision_evidence"}:
        raise ValueError("Invalid seed member")
    run_text = raw["run_id"]
    if type(run_text) is not str:
        raise ValueError("Missing run")
    run = UUID(run_text)
    decision = decode_financial_decision_evidence(raw["decision_evidence"])
    if (
        not run.int
        or str(run) != run_text
        or decision is None
        or decision.source_time_witness is None
        or _canonical_sha256(encode_financial_decision_evidence(decision))
        != _canonical_sha256(raw["decision_evidence"])
    ):
        raise ValueError("Invalid seed witness")
    witness = decision.source_time_witness
    identity = (
        f"akshare:{scoped.asset_code}:{period.isoformat()}:{scoped.announcement_date.isoformat()}"
    )
    pair = {str(decision.artifact_reference.capture_id), str(witness.artifact_reference.capture_id)}
    if (
        len(pair) != 2
        or not captures.isdisjoint(pair)
        or decision.native_asset_code != scoped.asset_code
        or decision.native_period_end != period
        or decision.native_row_id != identity
        or identity not in scoped.native_row_ids
        or witness.financial_announced_date != scoped.announcement_date
        or witness.available_at != scoped.available_at
        or witness.available_at > now
        or decision.artifact_reference.evidence.response_completed_at > now
        or witness.artifact_reference.response_completed_at > now
        or not (
            verify_provider_financial_source_time_evidence(provider, decision, expected_run_id=run)
            if archive is None
            else archive.verify(provider, decision, run)
        )
    ):
        raise ValueError("Seed evidence mismatch")
    captures.update(pair)
    return identity


def _verify(
    scope_input: FinancialScopeCapacityInput,
    binding: FinancialCapacityBinding,
    active_codes: tuple[str, ...],
    existing: dict[str, str],
    provider: ProviderConfig,
) -> FinancialCapacityManifestSnapshot:
    reviewed = scope_input.reviewed_manifest
    candidate = reviewed.candidate
    digest = _digest(reviewed.typed_seed_sha256)
    runtime = resolve_financial_response_artifact_config()
    if (
        runtime is None
        or scope_input.environment != binding.environment
        or provider.id != binding.provider_id
        or binding.provider_id != candidate.binding.provider_id
        or binding.provider_identity_sha256 != candidate.binding.provider_identity_sha256
        or candidate.binding.candidate_sha != binding.candidate_sha
        or candidate.asset_codes != active_codes
        or not existing.keys() <= set(active_codes)
        or reviewed.report_sha256 != scope_input.report_sha256
    ):
        raise ValueError("Seed scope mismatch")
    data = read_first_batch_json(runtime.root, f"capacity-seeds/{digest}.json", digest)
    archive = None
    if data.get("schema") == CUSTODY_SCHEMA:
        data, archive = read_seed_custody(data, runtime=runtime, binding=binding, provider=provider)
    rows = data.get("rows")
    if (
        data.keys()
        != {
            "schema",
            "candidate_sha",
            "scope_manifest_sha256",
            "scope_report_sha256",
            "execution_identity_sha256",
            "native_plan_sha256",
            "native_index_sha256",
            "rows",
        }
        or data["schema"] != _SCHEMA
        or data["candidate_sha"] != binding.candidate_sha
        or data["execution_identity_sha256"] != _digest(binding.execution_identity_sha256)
        or data["scope_manifest_sha256"] != candidate.manifest_sha256
        or data["scope_report_sha256"] != scope_input.report_sha256
        or not isinstance(rows, list)
        or len(rows) != len(active_codes)
    ):
        raise ValueError("Seed envelope mismatch")
    plan_digest = _digest(data["native_plan_sha256"])
    index_digest = _digest(data["native_index_sha256"])
    relative = f"capacity-seeds/{index_digest}/inputs.json"
    read_first_batch_json(runtime.root, relative, index_digest)
    plan = NativeBatchInputs.load(runtime.root / relative, index_digest, allow_pending_import=True)
    if plan.scope_import_id is not None:
        raise ValueError("Expected pending native inputs")
    if plan.candidate_sha != binding.candidate_sha or plan.capacity_scope_sha256() != plan_digest:
        raise ValueError("Unreviewed native plan")
    if binding.environment == "production":
        active = NativeBatchInputs.load(*current_native_batch_pin())
        if active.capacity_scope_sha256() != plan_digest:
            raise ValueError("Active production plan drift")
    now = timezone.now()
    captures = {
        cid
        for item in candidate.items
        for cid in (item.financial_capture_id, item.source_time_capture_id)
    }
    records: dict[str, str] = {}
    for scoped, member, raw in zip(candidate.items, plan.members, rows, strict=True):
        code = scoped.asset_code
        native = member.plan.discovery_plan
        if (
            member.item != FinancialPublicationSlice(code, scoped.announcement_date)
            or native.provider_id != binding.provider_id
            or native.provider_name != binding.provider_name
        ):
            raise ValueError("Native seed scope mismatch")
        identity = _verified_row(raw, scoped, native.period_end, provider, captures, now, archive)
        if code in existing and existing[code] != identity:
            raise ValueError("Existing typed record conflicts with seed")
        records[code] = identity
    snapshot = FinancialCapacityManifestSnapshot.build(
        slices=tuple(m.item for m in plan.members),
        active_universe_sha256=_canonical_sha256(active_codes),
        typed_source_snapshot_sha256=_canonical_sha256(
            {"schema": _SCHEMA, "typed_seed_sha256": digest}
        ),
    )
    validate_capacity_scope_input(
        scope_input=scope_input,
        active_asset_codes=active_codes,
        snapshot=snapshot,
        typed_source_record_ids=records,
    )
    return snapshot


def freeze_verified_seed(
    *,
    scope_input: FinancialScopeCapacityInput,
    binding: FinancialCapacityBinding,
    active_codes: tuple[str, ...],
    existing: dict[str, str],
    provider: ProviderConfig,
) -> FinancialCapacityManifestSnapshot:
    """Reopen both originals and audits for every member of a separately approved v2 seed."""
    try:
        return _verify(scope_input, binding, active_codes, existing, provider)
    except (
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        KeyError,
        OverflowError,
        DataFetchError,
        DataValidationError,
    ):
        raise FinancialCapacityWorkflowError(
            "financial capacity typed seed verification failed"
        ) from None
