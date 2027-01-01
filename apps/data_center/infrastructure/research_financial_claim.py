"""Hold the native workflow for one isolated Q3 book before obtaining any responses."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from uuid import UUID, uuid5

from django.db.models import Q

from apps.data_center.application.egress_service import preview_route
from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    FinancialCapacityCheckpoint,
    _empty_evidence_sha256,
)
from apps.data_center.application.financial_e1_capture_use_case import FinancialE1RetainedResponse
from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    _hash,
    _require,
)
from apps.data_center.application.research_financial_settlement import (
    FinancialImportMandate,
    require_unused_q3,
)
from apps.data_center.domain.control_plane import SyncRun
from apps.data_center.domain.egress_routing import target_hostname
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.financial_e1_discovery_plan import FinancialE1DiscoveryPlanV2
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY as DATASET

from .control_plane_repositories import SyncRunRepository
from .egress_models import EgressRequestAuditModel
from .financial_capacity_checkpoint_repository import DjangoFinancialCapacityCheckpointRepository
from .financial_e1_capture_gateway import _audit_params
from .financial_e1_discovery_runtime import (
    DjangoFinancialE1RequestProjector,
    FinancialE1PreparedSelection,
)
from .financial_e1_recovery_binding import forecast_digest
from .financial_native_batch_inputs import NativeBatchInputs
from .financial_native_batch_progress import NativeSliceForecast, reserve_native_batch
from .financial_v3_current_uow import require_financial_v3_caller_owned_uow
from .models import (
    FinancialPublicationCapacityWorkflowModel,
    RawAuditModel,
    SyncBatchModel,
    SyncCheckpointModel,
    SyncRunModel,
)
from .provider_state_repositories import RawAuditRepository


def new_research_run(
    run_id: UUID, index_sha: str, binding: FinancialCapacityBinding, at: datetime
) -> SyncRun:
    """Construct the same zero-progress run as the native batch opener."""
    return SyncRun(
        run_id=str(run_id),
        dataset_key=DATASET,
        trigger=NATIVE_FINANCIAL_BATCH_TRIGGER,
        requested=14,
        provider_name=binding.provider_name,
        contract_version="financial.native-batch.v1",
        config_snapshot_hash=index_sha,
        started_at=at,
    )


def reserve_issuers(run: SyncRun, period_end: date) -> None:
    """Reserve both endpoints of each member under the caller's book and workflow locks."""
    _require(run.requested == 14 and period_end == date(2026, 9, 30), "invalid research cohort")
    for ordinal in range(run.requested):
        reserve_native_batch(run, ordinal, period_end=period_end, selected_count=10)


def slice_forecast(
    run: SyncRun,
    ordinal: int,
    plan: FinancialE1DiscoveryPlanV2,
    notice: date,
    metrics: frozenset[str],
    proposed: tuple[FinancialFact, ...],
) -> NativeSliceForecast:
    """Compute the cursor from the exact validated V3 preview, never the index values."""
    _require(
        0 <= ordinal < run.requested == 14
        and len(proposed) == len(metrics) == 10
        and frozenset(f.metric_code for f in proposed) == metrics
        and all(
            f.asset_code == plan.asset_code and f.period_end == plan.period_end for f in proposed
        ),
        "incomplete research financial preview",
    )
    return NativeSliceForecast(
        UUID(run.run_id),
        run.config_snapshot_hash,
        ordinal,
        plan.asset_code,
        plan.period_end,
        notice,
        metrics,
        forecast_digest(proposed),
    )


def _initial(
    m: FinancialImportMandate, inputs: NativeBatchInputs, started: datetime
) -> FinancialCapacityCheckpoint:
    manifest = tuple(member.item for member in inputs.members)
    # The research key stays constant across attempts with different operation/run IDs.
    # The approved index also binds its original native workflow and operator.
    return FinancialCapacityCheckpoint(
        workflow_id=m.scope.publication_key,
        stage="reviewed_batch",
        binding=m.capacity,
        manifest=manifest,
        manifest_count=len(manifest),
        manifest_sha256=inputs.manifest_sha256,
        source_revision_sha256=_hash(
            (
                m.operation_id,
                m.receipt_id,
                m.audit_id,
                m.issuer_role,
                m.authorization_hash,
                m.account_generation,
                tuple(row.digest for row in require_unused_q3(m.scope, m.history).rows),
                m.binding.binding_hash,
                m.index_sha256,
                inputs.workflow_id,
                m.discovery_manifest_sha256,
                m.matrix_identity,
                m.date_rule_sha256,
            )
        ),
        total_provider_request_budget=2 * len(manifest),
        reserved_provider_requests=2 * len(manifest),
        status="running",
        next_slice_index=0,
        observed_provider_requests=0,
        requested=0,
        succeeded=0,
        failed=0,
        stored=0,
        evidence=(),
        evidence_count=0,
        evidence_sha256=_empty_evidence_sha256(),
        raw_body_count=0,
        raw_audit_count=0,
        typed_evidence_count=0,
        atomic_fact_write_count=0,
        error_codes=(),
        started_at=started,
        run_id=str(m.run_id),
    )


def _sealed(
    cp: FinancialCapacityCheckpoint, at: datetime, count: int
) -> FinancialCapacityCheckpoint:
    # Only the prewrite phase has ended. No physical request, capacity or publication receipt issued.
    _require(count == cp.reserved_provider_requests == 28, "unverified physical pairs")
    return replace(
        cp,
        status="partial",
        blocked_reason="research_financial_forecasts_sealed",
        observed_provider_requests=count,
        raw_body_count=count,
        raw_audit_count=count,
        finished_at=at,
    )


def claimed_workflow(m: FinancialImportMandate, *, sealed: bool) -> FinancialCapacityCheckpoint:
    """Lock the one book-specific phase before asking custody to reopen any originals."""
    key = m.scope.publication_key
    FinancialPublicationCapacityWorkflowModel.objects.select_for_update().get(workflow_id=key)
    cp = DjangoFinancialCapacityCheckpointRepository().get(key)
    if (
        cp is None
        or cp.run_id != str(m.run_id)
        or cp.revision != (2 if sealed else 1)
        or cp.binding != m.capacity
    ):
        raise NavExecutionError("missing or already consumed research financial claim")
    return cp


def lock_preparation(
    m: FinancialImportMandate, inputs: NativeBatchInputs, *, sealed: bool, at: datetime
) -> FinancialCapacityCheckpoint:
    """Recheck the frozen workflow and all immutable members before locking its run."""
    key = m.scope.publication_key
    repository = DjangoFinancialCapacityCheckpointRepository()
    cp = claimed_workflow(m, sealed=sealed)
    expected = _initial(m, inputs, cp.started_at)
    _require(
        m.valid_from <= cp.started_at <= at
        and repository.stream_manifest(key) == expected.manifest,
        "different research workflow scope or time",
    )
    if sealed:
        if cp.finished_at is None or not cp.started_at <= cp.finished_at <= at:
            raise NavExecutionError("missing research financial forecasts")
        expected = _sealed(expected, cp.finished_at, 28)
    _require(
        cp == replace(expected, revision=2 if sealed else 1, manifest=()),
        "different or already consumed research workflow",
    )
    return cp


def existing_cursors(run_id: UUID) -> tuple[SyncCheckpointModel, ...]:
    """Reject unrelated runs squatting on an issuer or its deterministic forecast ID."""
    keys = [uuid5(run_id, f"financial-native:{i}") for i in range(14)]
    return tuple(
        SyncCheckpointModel.objects.filter(
            Q(run_id=run_id)
            | Q(batch_id__in=keys)
            | Q(checkpoint_id__in=[uuid5(k, "prewrite-forecast") for k in keys])
        )
    )


def raw_count(run_id: UUID) -> int:
    """Include acquisition and ingestion references in the count for this operation."""
    return RawAuditModel.objects.filter(Q(run_id=run_id) | Q(ingested_run_id=run_id)).count()


def open_preparation(m: FinancialImportMandate, inputs: NativeBatchInputs, at: datetime) -> SyncRun:
    """Reserve once before raw retention. The enclosing durable transaction commits the whole set."""
    require_financial_v3_caller_owned_uow()
    repository = DjangoFinancialCapacityCheckpointRepository()
    repository.create(_initial(m, inputs, at))
    lock_preparation(m, inputs, sealed=False, at=at)
    run = new_research_run(m.run_id, inputs.sha256, m.capacity, at)
    keys = [uuid5(m.run_id, f"financial-native:{i}") for i in range(run.requested)]
    _require(
        not SyncRunModel.objects.filter(run_id=m.run_id).exists()
        and not SyncBatchModel.objects.filter(Q(run_id=m.run_id) | Q(batch_id__in=keys)).exists()
        and not existing_cursors(m.run_id)
        and raw_count(m.run_id) == 0,
        "run or raw acquisition already exists",
    )
    _require(SyncRunRepository().save(run) == run, "native run changed")
    reserve_issuers(run, m.scope.period_end)
    return run


def seal_preparation(cp: FinancialCapacityCheckpoint, at: datetime, count: int) -> None:
    """CAS only after all original pairs and their physical attempts were independently verified."""
    require_financial_v3_caller_owned_uow()
    DjangoFinancialCapacityCheckpointRepository().save(
        _sealed(cp, at, count), expected_revision=cp.revision
    )


def require_physical_pair(
    m: FinancialImportMandate,
    plan: FinancialE1DiscoveryPlanV2,
    selection: FinancialE1PreparedSelection,
    pair: tuple[FinancialE1RetainedResponse, FinancialE1RetainedResponse],
    at: datetime,
) -> None:
    """Rebuild request identity without dispatch. A retained body alone is insufficient."""
    projector = DjangoFinancialE1RequestProjector(
        plan=plan, prepared=selection, deployment_region=m.capacity.deployment_region
    )
    for source in pair:
        key = source.retention.reference.capture_id
        audit = source.retention.audit
        rows = list(EgressRequestAuditModel.objects.filter(request_id=key)[:2])
        _require(len(rows) == 1, "missing or ambiguous physical research acquisition")
        row = rows[0]
        projection = projector.project(source.request)
        context = projection.context
        route = preview_route(context)
        _require(
            source.observed_attempts == 1
            and audit.request_params == _audit_params(source.request, projection)
            and RawAuditRepository().list_by_artifact_capture_id(key) == [audit]
            and row.attempt == 1
            and row.outcome == "success"
            and not row.error_code
            and row.provider_id == context.provider_id
            and row.dataset_key == context.dataset_key
            and row.target_host == target_hostname(context.target_url)
            and row.deployment_region == context.deployment_region
            and route.rule_id is not None
            and row.rule_id == route.rule_id
            and bool(route.candidates)
            and row.egress_id == route.candidates[0]
            and audit.fetched_at <= row.created_at <= at,
            "missing or ambiguous physical research acquisition",
        )
