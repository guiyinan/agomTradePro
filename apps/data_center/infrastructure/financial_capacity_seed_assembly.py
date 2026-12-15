"""Reconstruct a pending seed from explicitly selected retained audit runs without egress."""

from __future__ import annotations

import hashlib
from uuid import UUID

from django.db.models import Q
from django.utils import timezone

from apps.data_center.akshare_financial_capture_composition import (
    AkshareFinancialArtifactPair,
    _build_dual_stores,
)
from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    FinancialPublicationSlice,
)
from apps.data_center.application.financial_response_artifact import (
    FinancialResponseArtifactRetention,
)
from apps.data_center.application.financial_scope_capacity_input import (
    parse_bound_financial_scope_report,
)
from apps.data_center.application.financial_source_time_artifact import (
    FinancialSourceTimeArtifactRetention,
)
from apps.data_center.domain.entities import ProviderConfig
from apps.data_center.infrastructure._provider_adapter_akshare import AkshareUnifiedProviderAdapter
from apps.data_center.infrastructure.financial_capacity_seed import _SCHEMA, _verified_row
from apps.data_center.infrastructure.financial_capacity_seed_custody import (
    _append,
    _digest,
    _encode,
    _pair,
    _project,
)
from apps.data_center.infrastructure.financial_decision_evidence_codec import (
    encode_financial_decision_evidence,
)
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.financial_response_artifact_config import (
    FinancialResponseArtifactRuntimeConfig,
)
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    reference_from_audit,
)
from apps.data_center.infrastructure.financial_scope_discovery_governance import (
    DjangoFinancialScopeDiscoveryUniverseSource,
)
from apps.data_center.infrastructure.financial_source_time_audit import (
    source_time_reference_from_audit,
)
from apps.data_center.infrastructure.models import RawAuditModel
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository


def _run_pairs(
    runs: tuple[str, ...], codes: tuple[str, ...]
) -> dict[str, AkshareFinancialArtifactPair]:
    ids = tuple(UUID(value) for value in runs)
    if (
        not 0 < len(ids) <= len(codes)
        or len(set(ids)) != len(ids)
        or any(not uid.int or str(uid) != value for uid, value in zip(ids, runs, strict=True))
    ):
        raise ValueError("Expected unique canonical acquisition runs")
    allowed = set(codes)
    financial: dict[str, FinancialResponseArtifactRetention] = {}
    times: dict[str, FinancialSourceTimeArtifactRetention] = {}
    observed: set[str] = set()
    for start in range(0, len(ids), 400):
        chunk = ids[start : start + 400]
        records = RawAuditModel.objects.filter(Q(run_id__in=chunk) | Q(ingested_run_id__in=chunk))
        for model in records.iterator(chunk_size=400):
            audit = RawAuditRepository._from_model(model)
            if audit.run_id != audit.ingested_run_id:
                raise ValueError("Mixed acquisition lineage")
            _project(audit)
            observed.add(audit.run_id)
            if audit.capability == "financial":
                main = reference_from_audit(audit)
                code = main.evidence.request_scope.asset_code
                if code not in allowed or code in financial:
                    raise ValueError("Unscoped or duplicate financial audit")
                financial[code] = FinancialResponseArtifactRetention(main, audit)
            else:
                source, _ = source_time_reference_from_audit(audit)
                code = source.requested_asset_code
                if code not in allowed or code in times:
                    raise ValueError("Unscoped or duplicate time audit")
                times[code] = FinancialSourceTimeArtifactRetention(source, audit)
    if observed != set(runs) or financial.keys() != allowed or times.keys() != allowed:
        raise ValueError("Incomplete source runs")
    if any(financial[code].audit.run_id != times[code].audit.run_id for code in codes):
        raise ValueError("Split acquisition pair")
    return {code: AkshareFinancialArtifactPair(financial[code], times[code]) for code in codes}


def assemble_financial_seed(
    *,
    report_file_sha256: str,
    native_index_sha256: str,
    source_run_ids: tuple[str, ...],
    binding: FinancialCapacityBinding,
    provider: ProviderConfig,
    runtime: FinancialResponseArtifactRuntimeConfig,
) -> str:
    """Append an unapproved v1 seed only after replaying every active asset in manifest order."""
    if (
        binding.environment != "isolated"
        or binding.provider_id != provider.id
        or not provider.is_active
        or provider.source_type != binding.provider_source
    ):
        raise ValueError("Expected isolated provider")
    execution = _digest(binding.execution_identity_sha256)
    report = read_first_batch_json(
        runtime.root, f"capacity-seeds/{_digest(report_file_sha256)}.json", report_file_sha256
    )
    candidate, report_digest = parse_bound_financial_scope_report(
        report, environment="isolated", binding=binding
    )
    universe = DjangoFinancialScopeDiscoveryUniverseSource()
    if candidate.asset_codes != universe.get_active_asset_codes():
        raise ValueError("Different active universe")
    relative = f"capacity-seeds/{_digest(native_index_sha256)}/inputs.json"
    read_first_batch_json(runtime.root, relative, native_index_sha256)
    plan = NativeBatchInputs.load(
        runtime.root / relative, native_index_sha256, allow_pending_import=True
    )
    if plan.scope_import_id is not None or plan.candidate_sha != binding.candidate_sha:
        raise ValueError("Expected pending native plan for this candidate")
    plan_digest = plan.capacity_scope_sha256()
    pairs = _run_pairs(source_run_ids, candidate.asset_codes)
    financial, times = _build_dual_stores(runtime)
    adapter = AkshareUnifiedProviderAdapter(provider)
    captures = {
        uid
        for item in candidate.items
        for uid in (item.financial_capture_id, item.source_time_capture_id)
    }
    rows: list[dict[str, object]] = []
    now = timezone.now()
    for scoped, member in zip(candidate.items, plan.members, strict=True):
        native = member.plan.discovery_plan
        code = scoped.asset_code
        if (
            member.item != FinancialPublicationSlice(code, scoped.announcement_date)
            or native.provider_id != provider.id
            or native.provider_name != binding.provider_name
        ):
            raise ValueError("Native plan and discovery scope disagree")
        pair = pairs[code]
        adapter._require_pair_provider_identity(pair)
        facts = adapter._facts_from_retained_pair(
            pair=pair,
            financial_body=financial.read(pair.financial.reference),
            source_time_body=times.read(pair.source_time.reference),
            asset_code=code,
            announcement_date=scoped.announcement_date,
        )
        selected = [
            fact.decision_evidence for fact in facts if fact.period_end == native.period_end
        ]
        if not selected or selected[0] is None or any(item != selected[0] for item in selected):
            raise ValueError("No unique witnessed native report period")
        decision = selected[0]
        _pair(runtime, provider, decision, pair.financial.audit, pair.source_time.audit)
        row: dict[str, object] = {
            "run_id": pair.financial.audit.run_id,
            "decision_evidence": encode_financial_decision_evidence(decision),
        }
        _verified_row(row, scoped, native.period_end, provider, captures, now, None)
        rows.append(row)
    if candidate.asset_codes != universe.get_active_asset_codes():
        raise ValueError("Universe changed during replay")
    raw = _encode(
        {
            "schema": _SCHEMA,
            "candidate_sha": binding.candidate_sha,
            "scope_manifest_sha256": candidate.manifest_sha256,
            "scope_report_sha256": report_digest,
            "execution_identity_sha256": execution,
            "native_index_sha256": native_index_sha256,
            "native_plan_sha256": plan_digest,
            "rows": rows,
        }
    )
    try:
        return _append(runtime.root, raw, ".json")
    except FileExistsError:
        digest = hashlib.sha256(raw).hexdigest()
        read_first_batch_json(runtime.root, f"capacity-seeds/{digest}.json", digest)
        return digest
