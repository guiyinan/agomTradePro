"""Select only complete, independently reconciled native financial rows for Publication."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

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
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import RawAudit, raw_audit_content_hash
from apps.data_center.infrastructure.control_plane_repositories import SyncRunRepository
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
from apps.data_center.infrastructure.financial_native_batch_readback import read_native_slice
from apps.data_center.infrastructure.financial_native_capacity_runtime import (
    DjangoNativeFinancialCapacity,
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

    @classmethod
    def verify(
        cls,
        native: DjangoNativeFinancialCapacity,
        binding: FinancialCapacityBinding,
        run_id: UUID,
        evidence: tuple[FinancialCapacityEvidence, ...] | None = None,
    ) -> NativeFinancialPublicationSelection:
        """Reject partial, mixed, substituted or duplicate scope before staging or activation."""
        inputs = native.inputs()
        checkpoint = native.checkpoints.get(inputs.workflow_id)
        sealed = (
            native.checkpoints.stream_evidence(inputs.workflow_id) if checkpoint is not None else ()
        )
        if evidence is not None and sealed != evidence:
            raise _incomplete()
        evidence = sealed
        run = SyncRunRepository().get(str(run_id))
        if (
            checkpoint is None
            or checkpoint.run_id != str(run_id)
            or checkpoint.stage != "formal_publication"
            or checkpoint.binding != binding
            or binding.environment != "production"
            or inputs.candidate_sha != binding.candidate_sha
            or inputs.scope_import_id != checkpoint.scope_capacity_import_id
            or inputs.manifest_sha256 != checkpoint.manifest_sha256
            or run is None
            or run.trigger != NATIVE_FINANCIAL_BATCH_TRIGGER
            or run.finished_at is None
            or run.outcome != "success"
            or run.failed
            or run.config_snapshot_hash != inputs.sha256
            or run.requested != run.succeeded
            or run.succeeded != checkpoint.manifest_count
            or len(evidence) != checkpoint.manifest_count
            or len(inputs.members) != len(evidence)
            or checkpoint.evidence_count != len(evidence)
            or checkpoint.next_slice_index != len(evidence)
        ):
            raise _incomplete()
        manifest = native.checkpoints.stream_manifest(checkpoint.workflow_id)
        output: dict[str, NativeFinancialCapacityEvidence] = {}
        last_main: RawAudit | None = None
        for member, item in zip(inputs.members, evidence, strict=True):
            if (
                not isinstance(item, NativeFinancialCapacityEvidence)
                or item.missing_metrics
                or item.asset_code in output
                or not 0 <= item.manifest_ordinal < len(manifest)
                or item.plan_sha256 != member.plan.plan_file_sha256
                or member.fields.keys() != inputs.required_metrics
                or item.stored != len(member.fields)
                or manifest[item.manifest_ordinal] != member.item
                or member.item != FinancialPublicationSlice(item.asset_code, item.announcement_date)
            ):
                raise _incomplete()
            last_main = _native_audits(item, member, binding, run_id)
            output[item.asset_code] = item
        if last_main is None or sum(item.stored for item in output.values()) != run.stored:
            raise _incomplete()
        return cls(inputs, run_id, output, last_main)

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
            for member in self.inputs.members:
                guard.assert_current()
                item = self.evidence[member.item.asset_code]
                selection, repository = pinned_source_repository(runtime, loader, member.plan)
                member.check_qualifications(selection.qualifications)
                readback = read_native_slice(
                    asset_code=item.asset_code,
                    period_end=member.plan.discovery_plan.period_end,
                    run_id=self.run_id,
                    qualifications=selection.qualifications,
                    forecast_sha256=item.forecast_sha256,
                    repository=repository,
                )
                selected = repository.list_current_publication_candidates(
                    (item.asset_code,), verification_request=request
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
