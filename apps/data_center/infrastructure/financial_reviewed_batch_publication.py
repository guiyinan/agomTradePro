"""Publish and independently read the signed ten-security financial snapshot."""

from __future__ import annotations

from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import transaction
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityPublicationIndeterminateError,
)
from apps.data_center.application.financial_first_batch_identity import production_attempt_of
from apps.data_center.application.publication_utils import (
    current_publication_id_for_hash,
    member_reference,
    publication_hash,
    publication_member_manifest_hash,
)
from apps.data_center.domain.control_plane import CanonicalPublication, PublicationState
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_capacity_publisher_runtime import (
    AtomicFinancialPolicyV3Publisher,
)
from apps.data_center.infrastructure.financial_first_batch_authority import first_batch_binding
from apps.data_center.infrastructure.financial_first_batch_evidence import FIRST_BATCH_WORKFLOW
from apps.data_center.infrastructure.financial_first_batch_runtime import FirstFinancialBatch
from apps.data_center.infrastructure.financial_native_batch_readback import reconcile_native_batch
from apps.data_center.infrastructure.financial_native_capacity_publication import (
    NativeFinancialPublicationSelection,
)
from apps.data_center.infrastructure.financial_native_capacity_runtime import (
    DjangoNativeFinancialCapacity,
)
from apps.data_center.infrastructure.financial_scope_capacity_import_authority import (
    DjangoFinancialScopeCapacityImportAuthoritySource,
)
from apps.data_center.infrastructure.financial_scope_capacity_import_runtime import (
    _require_production_database,
)
from apps.data_center.infrastructure.publication_models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
    PublicationMemberModel,
)
from core.exceptions import DataFetchError, DataValidationError
from core.integration.data_center_audit import (
    AuditOutcome,
    AuditScopeRef,
    preflight_data_reliability_audit_runtime,
    publication_audit_event_id,
    read_data_center_retained_system_audit_pair,
)


def reviewed_financial_batch_publication(
    *, workflow_id: str, candidate_sha: str, run_id: UUID, scope_sha256: str, publish: bool
) -> dict[str, object]:
    """Use a committed formal run, its authenticated scope and the existing audited pointer CAS."""
    authority = DjangoFinancialScopeCapacityImportAuthoritySource()
    checkpoints = DjangoFinancialCapacityCheckpointRepository(
        scope_capacity_import_authority_source=authority
    )
    native: DjangoNativeFinancialCapacity
    attempt = production_attempt_of(workflow_id)
    if attempt is not None:
        _require_production_database()
        native = FirstFinancialBatch(
            first_batch_binding("production", candidate_sha), production_attempt=attempt
        )
    else:
        native = DjangoNativeFinancialCapacity(checkpoints=checkpoints, authority=authority)
    checkpoint = checkpoints.get(workflow_id)
    inputs = native.inputs()
    if (
        checkpoint is None
        or native.checkpoint_id() != workflow_id
        or checkpoint.run_id != str(run_id)
        or checkpoint.binding.candidate_sha != candidate_sha
        or inputs.workflow_id != (FIRST_BATCH_WORKFLOW if attempt is not None else workflow_id)
        or inputs.scope_sha256() != scope_sha256
    ):
        raise DataValidationError("The financial run differs from the signed batch.")
    selection = NativeFinancialPublicationSelection.verify(
        native, checkpoint.binding, run_id, batch_scope_sha256=scope_sha256
    )
    key = f"batch-{scope_sha256}"
    codes = tuple(selection.evidence)
    identity = {"dataset_key": "equity.financial.fact", "publication_key": key}

    def lock_approval() -> None:
        """Lock the actual Owner event or the original full-scope import at activation."""
        if isinstance(native, FirstFinancialBatch):
            native.check_batch_publication(checkpoint, scope_sha256)
        else:
            authority.lock_batch_publication_authority(checkpoint, scope_sha256)

    def check_authority(publication: CanonicalPublication) -> None:
        """Fence the financial approvals and the exact sealed gap list at activation time."""
        if (
            publication.dataset_key != identity["dataset_key"]
            or publication.publication_key != key
            or publication.run_id != str(run_id)
            or native.inputs() != inputs
            or publication.member_count != checkpoint.stored
            or publication.coverage.requested_count
            != len(inputs.members) * len(inputs.required_metrics)
            or publication.coverage.missing_count
            != sum(len(item.missing_metrics) for item in selection.evidence.values())
        ):
            raise DataValidationError("The financial publication differs from its signed batch.")
        lock_approval()

    pointer = CanonicalPublicationPointerModel.objects.filter(**identity).first()
    if publish and (pointer is None or pointer.publication_id is None):
        with transaction.atomic():
            lock_approval()
        publisher = AtomicFinancialPolicyV3Publisher(
            native_capacity=native, batch_scope_sha256=scope_sha256, batch_authority=check_authority
        )
        intent = publisher.begin_activation(
            binding=checkpoint.binding,
            run_id=run_id,
            evidence=checkpoints.stream_evidence(workflow_id),
        )
        if intent.expected_current_publication_id is None:
            try:
                plan = publisher.stage(
                    binding=checkpoint.binding,
                    intent=intent,
                    asset_codes=codes,
                    manifest_sha256=checkpoint.manifest_sha256,
                )
                publisher.activate(binding=checkpoint.binding, plan=plan)
            except (FinancialCapacityPublicationIndeterminateError, DataFetchError):
                if not CanonicalPublicationPointerModel.objects.filter(
                    **identity, publication_id__isnull=False
                ).exists():
                    raise
    return _read_publication(selection, key, workflow_id)


def _read_publication(
    selection: NativeFinancialPublicationSelection, key: str, workflow_id: str
) -> dict[str, object]:
    """Read the selected pointer, sealed header and members, both originals and the per-field results."""
    inputs, run_id = selection.inputs, selection.run_id
    dataset = "equity.financial.fact"
    refs = tuple(
        sorted(
            selection.list_current_publication_candidates(tuple(selection.evidence)),
            key=lambda r: r.natural_key,
        )
    )
    slices = tuple(
        (m.plan, selection.evidence[m.item.asset_code].forecast_sha256) for m in inputs.members
    )
    results = reconcile_native_batch(
        run_id=run_id,
        operator=inputs.operator,
        slices=slices,
        required_metrics=inputs.required_metrics,
    )
    as_of = timezone.now()
    context = preflight_data_reliability_audit_runtime(
        environment="production", using="default", as_of=as_of
    )
    with transaction.atomic():
        pointer = (
            CanonicalPublicationPointerModel.objects.select_for_update()
            .filter(dataset_key=dataset, publication_key=key)
            .first()
        )
        if pointer is None or pointer.publication_id is None:
            raise DataValidationError(
                "The reviewed financial batch has no published pointer.",
                code="financial_batch_not_published",
            )
        row = CanonicalPublicationModel.objects.select_for_update().get(pk=pointer.publication_id)
        header = row.to_domain()
        members = tuple(
            m.to_domain()
            for m in PublicationMemberModel.objects.filter(publication_id=row.pk).order_by(
                "natural_key"
            )
        )
        digest = publication_hash(refs, policy_identity=header.policy_version)
        seal = publication_member_manifest_hash(members, policy_identity=header.policy_version)
        missing = sum(len(e.missing_metrics) for e in selection.evidence.values())
        if (
            header.state != PublicationState.PUBLISHED
            or header.dataset_key != dataset
            or header.publication_key != key
            or header.run_id != str(run_id)
            or row.members_sealed_at is None
            or header.published_at is None
            or header.publication_id != current_publication_id_for_hash(dataset, key, digest)
            or pointer.activation_id
            != str(uuid5(NAMESPACE_URL, f"agomtradepro:financial-capacity-activation:{run_id}"))
            or row.member_manifest_hash != seal
            or header.publication_hash != digest
            or pointer.publication_hash != digest
            or header.member_count != len(refs)
            or header.coverage.selected_count != len(refs)
            or header.coverage.eligible_count != len(refs)
            or header.coverage.missing_count != missing
            or header.coverage.requested_count != len(refs) + missing
            or tuple(member_reference(m) for m in members) != refs
        ):
            raise DataValidationError(
                "The published financial identity, members or coverage differs from independent readback."
            )
        audit = read_data_center_retained_system_audit_pair(
            event_id=publication_audit_event_id(
                run_id=str(run_id),
                ingested_run_id=str(run_id),
                dataset_key=dataset,
                publication_id=header.publication_id,
                outcome=AuditOutcome.PUBLISHED,
            ),
            event_version="1",
            stream_id=f"data.publication:{dataset}",
            scope=AuditScopeRef(tenant_id=context.tenant_id, owner_id=context.owner_id),
            using="default",
            as_of=as_of,
        )
        if (
            audit.event.publication_id != header.publication_id
            or audit.event.recorded_at != header.published_at
            or audit.event.outcome != AuditOutcome.PUBLISHED
            or audit.event.correlations.run_id != str(run_id)
            or audit.event.correlations.ingested_run_id != str(run_id)
            or not any(
                ref.artifact_type == "raw_audit"
                and ref.artifact_id == selection.main_audit.raw_audit_id
                and ref.content_hash == selection.main_audit.content_hash
                for ref in audit.event.evidence_refs
            )
            or audit.event.detail.get("publication_key") != key
            or audit.event.detail.get("publication_hash") != digest
            or audit.event.detail.get("coverage_requested_count") != header.coverage.requested_count
            or audit.event.detail.get("coverage_selected_count") != len(refs)
        ):
            raise DataValidationError(
                "The financial publication audit differs from its independent readback."
            )
    return {
        "outcome": "success",
        "field_coverage": "partial" if missing else "complete",
        "candidate_sha": inputs.candidate_sha,
        "workflow_id": inputs.workflow_id,
        "checkpoint_workflow_id": workflow_id,
        "run_id": str(run_id),
        "publication_key": key,
        "publication_id": header.publication_id,
        "publication_hash": digest,
        "published_at": header.published_at.isoformat(),
        "activation_id": pointer.activation_id,
        "audit_event_id": audit.event.event_id,
        "audit_content_hash": audit.event.content_hash,
        "outbox_id": audit.outbox_id,
        "outbox_payload_sha256": audit.outbox_payload_sha256,
        "member_manifest_sha256": seal,
        "securities_written": len(results),
        "required_fields": len(refs) + missing,
        "published_fields": len(refs),
        "missing_fields": missing,
        "slices": results,
    }
