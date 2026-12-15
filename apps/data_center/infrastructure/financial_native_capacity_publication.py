"""Select only complete, independently reconciled native financial rows for Publication."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid5

from django.db import transaction

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    FinancialCapacityEvidence,
    FinancialPublicationSlice,
    NativeFinancialCapacityEvidence,
)
from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
)
from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose,
)
from apps.data_center.application.financial_response_artifact import (
    matches_financial_response_body_digest,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactVerificationRequest,
)
from apps.data_center.domain.control_plane import (
    PublicationFactReference,
    SyncItemState,
    SyncRunStatus,
)
from apps.data_center.domain.entities import RawAudit, raw_audit_content_hash
from apps.data_center.domain.publication_lanes import FINANCIAL_BATCH_SECURITIES
from apps.data_center.infrastructure.control_plane_repositories import (
    SyncBatchRepository,
    SyncCheckpointRepository,
    SyncRunRepository,
)
from apps.data_center.infrastructure.financial_e1_discovery_runtime import (
    build_financial_e1_preflight_loader,
)
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    NativeBatchInputs,
    NativeBatchMember,
)
from apps.data_center.infrastructure.financial_native_batch_readback import (
    read_native_slice,
    verify_native_keys,
)
from apps.data_center.infrastructure.financial_native_capacity_runtime import (
    DjangoNativeFinancialCapacity,
    ReusedFinancialSlice,
)
from apps.data_center.infrastructure.financial_native_fact_runtime import (
    FinancialNativeFactRuntime,
    pinned_source_repository,
)
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    reference_from_audit,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from core.exceptions import DataFetchError


def _incomplete() -> DataFetchError:
    return DataFetchError(
        "The native financial batch does not cover the approved manifest and fields.",
        code="financial_native_publication_incomplete",
    )


@dataclass(frozen=True, slots=True)
class NativeFinancialPublicationSelection:
    """One complete source/index/run binding used by the existing publication CAS."""

    inputs: NativeBatchInputs
    run_id: UUID
    evidence: dict[str, NativeFinancialCapacityEvidence]
    main_audit: RawAudit
    batch_scope_sha256: str | None = None
    reused: tuple[ReusedFinancialSlice, ...] = ()

    @classmethod
    def verify(
        cls,
        native: DjangoNativeFinancialCapacity,
        binding: FinancialCapacityBinding,
        run_id: UUID,
        evidence: tuple[FinancialCapacityEvidence, ...] | None = None,
        *,
        batch_scope_sha256: str | None = None,
    ) -> NativeFinancialPublicationSelection:
        """Reject partial, mixed, substituted or duplicate scope before staging or activation."""
        approved = native.inputs()
        reused = native.reused
        inputs = native.execution_inputs() if reused else approved
        if reused and batch_scope_sha256 is None:
            raise _incomplete()
        workflow = native.checkpoint_id()
        checkpoint = native.checkpoints.get(workflow)
        sealed = native.checkpoints.stream_evidence(workflow) if checkpoint is not None else ()
        if evidence is not None and sealed != evidence:
            raise _incomplete()
        evidence = sealed
        run = SyncRunRepository().get(str(run_id))
        scoped = batch_scope_sha256 is not None
        if (
            checkpoint is None
            or checkpoint.run_id != str(run_id)
            or (
                checkpoint.stage != "formal_publication"
                and not (scoped and checkpoint.stage == "reviewed_batch")
            )
            or checkpoint.binding != binding
            or binding.environment != "production"
            or inputs.candidate_sha != binding.candidate_sha
            or inputs.scope_import_id != checkpoint.scope_capacity_import_id
            or inputs.manifest_sha256 != checkpoint.manifest_sha256
            or run is None
            or run.run_id != str(run_id)
            or run.trigger != NATIVE_FINANCIAL_BATCH_TRIGGER
            or run.finished_at is None
            or run.config_snapshot_hash != inputs.sha256
            or len(inputs.members) != len(evidence)
            or checkpoint.evidence_count != len(evidence)
            or checkpoint.next_slice_index != len(evidence)
        ):
            raise _incomplete()
        if scoped:
            gaps = sum(
                bool(inputs.required_metrics - member.fields.keys()) for member in inputs.members
            )
            if batch_scope_sha256 is None:
                raise _incomplete()
            native.check_batch_publication(checkpoint, batch_scope_sha256)
            if (
                len(evidence) + len(reused) != FINANCIAL_BATCH_SECURITIES
                or approved.scope_sha256() != batch_scope_sha256
                or checkpoint.status != "partial"
                or checkpoint.blocked_reason != "financial_native_batch_scope_complete"
                or run.requested != len(evidence)
                or run.failed != gaps
                or run.succeeded != len(evidence) - gaps
                or run.outcome != ("partial" if gaps else "success")
                or run.status.value != "stored"
                or checkpoint.failed != gaps
                or checkpoint.succeeded != run.succeeded
                or checkpoint.stored != run.stored
                or checkpoint.raw_audit_count != 2 * len(evidence)
                or run.fetched != checkpoint.raw_audit_count
                or checkpoint.observed_provider_requests != checkpoint.raw_audit_count
                or checkpoint.reserved_provider_requests != checkpoint.observed_provider_requests
            ):
                raise _incomplete()
        elif (
            checkpoint.status not in ("running", "success")
            or checkpoint.in_flight_slice_index is not None
            or checkpoint.workflow_id != inputs.workflow_id
            or run.status is not SyncRunStatus.STORED
            or run.outcome != "success"
            or run.started_at != checkpoint.started_at
            or run.provider_name != binding.provider_name
            or run.contract_version != "financial.native-batch.v1"
            or run.failed
            or run.quarantined
            or run.succeeded != run.requested
            or run.succeeded != checkpoint.manifest_count
            or len(evidence) != checkpoint.manifest_count
            or checkpoint.requested != run.requested
            or checkpoint.succeeded != run.succeeded
            or checkpoint.failed
            or checkpoint.stored != run.stored
            or checkpoint.typed_evidence_count != run.stored
            or run.validated != run.stored
            or checkpoint.atomic_fact_write_count != len(evidence)
            or checkpoint.raw_audit_count != 2 * len(evidence)
            or checkpoint.raw_body_count != checkpoint.raw_audit_count
            or run.fetched != checkpoint.raw_audit_count
            or checkpoint.observed_provider_requests != checkpoint.raw_audit_count
            or checkpoint.reserved_provider_requests != checkpoint.observed_provider_requests
            or (
                checkpoint.governed_ceiling is not None
                and checkpoint.governed_ceiling.batch_scope_sha256 is not None
            )
        ):
            raise _incomplete()
        manifest = native.checkpoints.stream_manifest(checkpoint.workflow_id)
        output: dict[str, NativeFinancialCapacityEvidence] = {}
        last_main: RawAudit | None = None
        for member, item in zip(inputs.members, evidence, strict=True):
            if (
                not isinstance(item, NativeFinancialCapacityEvidence)
                or item.missing_metrics
                != tuple(sorted(inputs.required_metrics - member.fields.keys()))
                or (not scoped and item.missing_metrics)
                or item.asset_code in output
                or not 0 <= item.manifest_ordinal < len(manifest)
                or item.plan_sha256 != member.plan.plan_file_sha256
                or not member.fields
                or not member.fields.keys() <= inputs.required_metrics
                or item.stored != len(member.fields)
                or manifest[item.manifest_ordinal] != member.item
                or member.item != FinancialPublicationSlice(item.asset_code, item.announcement_date)
            ):
                raise _incomplete()
            # Writer order may differ from the frozen universe's manifest order.
            verify_native_cursor(run_id, len(output), item)
            last_main = _native_audits(item, member, binding, run_id)
            output[item.asset_code] = item
        if last_main is None or sum(item.stored for item in output.values()) != run.stored:
            raise _incomplete()
        combined = {**{s.evidence.asset_code: s.evidence for s in reused}, **output}
        if tuple(combined) != tuple(m.item.asset_code for m in approved.members):
            raise _incomplete()
        return cls(approved, run_id, combined, last_main, batch_scope_sha256, reused)

    def list_current_publication_candidates(
        self, asset_codes: tuple[str, ...]
    ) -> list[PublicationFactReference]:
        """Reopen exact originals and verify current numbers, date witnesses and every selected fact PK."""
        if set(asset_codes) != self.evidence.keys() or len(asset_codes) != len(self.evidence):
            raise _incomplete()
        guard = preflight_django_financial_e1_actor_simulated_account(
            expected_actor=self.inputs.operator,
            simulated_account_id=self.inputs.members[0].plan.simulated_account_id,
        )
        refs: list[PublicationFactReference] = []
        request = FinancialV3FactVerificationRequest(
            FinancialNumericVerificationPurpose.CURRENT_PUBLICATION
        )
        runtime = FinancialNativeFactRuntime()
        loader = build_financial_e1_preflight_loader(capture_repository=runtime.captures)
        with transaction.atomic(durable=True):
            retained = {s.evidence.asset_code: s for s in self.reused}
            for member in self.inputs.members:
                guard.assert_current()
                item = self.evidence[member.item.asset_code]
                selection, repository = pinned_source_repository(runtime, loader, member.plan)
                member.check_qualifications(selection.qualifications)
                previous = retained.get(item.asset_code)
                writer = previous.run_id if previous else self.run_id
                readback = read_native_slice(
                    asset_code=item.asset_code,
                    period_end=member.plan.discovery_plan.period_end,
                    run_id=writer,
                    qualifications=selection.qualifications,
                    forecast_sha256=item.forecast_sha256,
                    repository=repository,
                )
                if self.batch_scope_sha256 is None:
                    selected = repository.list_current_publication_candidates(
                        (item.asset_code,), verification_request=request
                    )
                else:
                    if self.reused:
                        verify_native_keys(
                            member,
                            readback,
                            writer,
                            publication_run=self.run_id,
                            scope=self.batch_scope_sha256,
                        )
                        if previous and previous.rows != readback:
                            raise _incomplete()
                    fact_pks = tuple(str(row["fact_pk"]) for row in readback)
                    facts = tuple(
                        repository.get_facts(
                            item.asset_code,
                            fact_pks=fact_pks,
                            limit=len(fact_pks),
                            verification_request=FinancialV3FactVerificationRequest(
                                FinancialNumericVerificationPurpose.CURRENT_READ
                            ),
                        )
                    )
                    member.check_facts(facts)
                    selected = repository.list_publication_candidates(
                        facts, verification_request=request
                    )
                if len(selected) != item.stored or {ref.fact_pk for ref in selected} != {
                    str(row["fact_pk"]) for row in readback
                }:
                    raise _incomplete()
                refs.extend(selected)
            guard.assert_current()
        return refs


def _native_audits(
    item: NativeFinancialCapacityEvidence,
    member: NativeBatchMember,
    binding: FinancialCapacityBinding,
    run_id: UUID,
) -> RawAudit:
    """Bind both native role receipts to their original endpoint, exact response, provider and run."""
    repository = RawAuditRepository()
    plan = member.plan.discovery_plan
    main: RawAudit | None = None
    for receipt, request in ((item.main, plan.main_request), (item.balance, plan.balance_request)):
        audit = repository.get_by_id(receipt.raw_audit_id)
        if (
            audit is None
            or audit.raw_audit_id != receipt.raw_audit_id
            or audit.run_id != str(run_id)
            or audit.ingested_run_id != str(run_id)
            or audit.provider_name != binding.provider_name
            or audit.status != "ok"
            or audit.capability != "financial"
            or audit.content_hash != raw_audit_content_hash(audit)
            or audit.request_params.get("endpoint") != request.endpoint
            or audit.payload_size_bytes != receipt.body_size_bytes
        ):
            raise _incomplete()
        ref = reference_from_audit(audit)
        link = audit.extra.get("financial_response_artifact")
        if (
            str(ref.capture_id) != receipt.capture_id
            or ref.body_sha256 != receipt.body_sha256
            or ref.body_size_bytes != receipt.body_size_bytes
            or not isinstance(link, dict)
            or link.get("provider_id") != binding.provider_id
            or ref.evidence.request_scope.provider_name != binding.provider_name
            or ref.evidence.request_scope.dataset_key != request.dataset_key
            or ref.evidence.request_scope.asset_code != item.asset_code
            or not matches_financial_response_body_digest(audit, ref)
            or plan.period_end not in ref.evidence.response_scope.period_ends
        ):
            raise _incomplete()
        if request == plan.main_request:
            main = audit
    if main is None:
        raise _incomplete()
    return main


def verify_native_cursor(run_id: UUID, ordinal: int, item: NativeFinancialCapacityEvidence) -> None:
    """Link one writer ordinal to its succeeded batch and original prewrite forecast."""
    batch_id = uuid5(run_id, f"financial-native:{ordinal}")
    cursor = SyncCheckpointRepository().latest_for_batch(str(batch_id))
    batch = SyncBatchRepository().get_by_idempotency_key(f"native-financial-capture:{batch_id}")
    if (
        cursor is None
        or cursor.run_id != str(run_id)
        or cursor.batch_id != str(batch_id)
        or cursor.state is not SyncItemState.SUCCEEDED
        or cursor.failed
        or cursor.error_code
        or cursor.checkpoint_id != str(uuid5(batch_id, "prewrite-forecast"))
        or cursor.cursor_name != "native-financial-prewrite"
        or cursor.cursor_value != item.forecast_sha256
        or cursor.processed != item.stored
        or batch is None
        or batch.batch_id != str(batch_id)
        or batch.run_id != str(run_id)
        or batch.state is not SyncItemState.SUCCEEDED
        or batch.finished_at is None
        or batch.requested != item.stored
        or batch.validated != item.stored
        or batch.succeeded != item.stored
        or batch.quarantined
        or batch.error_code
        or batch.stored != item.stored
        or batch.fetched != 2
        or batch.failed
    ):
        raise _incomplete()
