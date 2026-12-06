"""One isolated child may reuse the first failed pair with its original acquisition identity."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from django.db import connection
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import (
    RECOVERY_WORKFLOW as RECOVERY_WORKFLOW,
)
from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    _canonical_sha256,
    recovery_run_id,
)
from apps.data_center.application.financial_e1_capture_use_case import FinancialE1RetainedResponse
from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
)
from apps.data_center.domain.control_plane import SyncRun, SyncRunStatus
from apps.data_center.domain.entities import RawAudit, raw_audit_content_hash
from apps.data_center.infrastructure.egress_models import EgressRequestAuditModel
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    FIRST_BATCH_WORKFLOW,
    first_batch_scope,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    reference_from_audit,
)
from apps.data_center.infrastructure.financial_response_body_store import FinancialResponseBodyStore
from apps.data_center.infrastructure.financial_retained_response import (
    read_retained_financial_response,
)
from apps.data_center.infrastructure.models import (
    FinancialCapacityGovernanceRecordModel,
    FinancialCapacityOwnerApprovalEventModel,
    FinancialFactModel,
    FinancialPublicationCapacityWorkflowModel,
    RawAuditModel,
    SyncBatchModel,
    SyncRunModel,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from core.exceptions import DataValidationError

SOURCE_FAILURE = "FIN_AVAILABILITY_GOVERNANCE_SOURCE_CHANGED"


def _reject(detail: str) -> DataValidationError:
    return DataValidationError(
        f"Isolated financial recovery rejected: {detail}.",
        code="financial_first_batch_recovery_invalid",
    )


@dataclass(frozen=True, slots=True)
class RetainedFirstPair:
    """Two actual bodies and the independently verifiable original financial and egress audits."""

    source: dict[str, object]
    main: FinancialE1RetainedResponse
    balance: FinancialE1RetainedResponse
    reviewed_source: UUID | None = None


def _pin_endpoint(
    audit: RawAudit, binding: FinancialCapacityBinding, *, endpoint: str, dataset_key: str
) -> dict[str, object]:
    ref = reference_from_audit(audit)
    scope = ref.evidence.request_scope
    host = urlsplit(endpoint if "://" in endpoint else "https://" + endpoint).hostname
    attempts = list(EgressRequestAuditModel.objects.filter(request_id=ref.capture_id)[:2])
    if (
        audit.content_hash != raw_audit_content_hash(audit)
        or not audit.raw_audit_id
        or not audit.raw_audit_id.isdecimal()
        or audit.request_params.get("endpoint") != endpoint
        or audit.provider_name != binding.provider_name
        or scope.dataset_key != dataset_key
        or scope.provider_name != binding.provider_name
        or len(attempts) != 1
    ):
        raise _reject("endpoint audit identity")
    egress = attempts[0]
    if (
        egress.provider_id != binding.provider_id
        or egress.dataset_key != dataset_key
        or egress.deployment_region != binding.deployment_region
        or egress.target_host != host
        or egress.attempt != 1
        or egress.outcome != "success"
        or egress.rule_id is None
    ):
        raise _reject("successful provider egress")
    return {
        "capture_id": str(ref.capture_id),
        "raw_audit_id": audit.raw_audit_id,
        "body_sha256": ref.body_sha256,
        "body_size_bytes": ref.body_size_bytes,
        "raw_audit_sha256": audit.content_hash,
        "egress_audit_id": egress.pk,
    }


def sealed_first_pair(
    source: UUID,
    inputs: NativeBatchInputs,
    binding: FinancialCapacityBinding,
    prior_owner: Mapping[str, object],
    prior_owner_digest: str,
) -> RetainedFirstPair:
    """Lock the zero-write source and prove that only the candidate changed in the reviewed inputs."""
    if binding.environment != "isolated" or not connection.in_atomic_block:
        raise _reject("isolated transaction required")
    # Lock the persisted workflow before restoring its normalized manifest or audit rows.
    if (
        not FinancialPublicationCapacityWorkflowModel.objects.select_for_update()
        .filter(workflow_id=FIRST_BATCH_WORKFLOW)
        .exists()
    ):
        raise _reject("original workflow missing")
    repo = DjangoFinancialCapacityCheckpointRepository()
    cp = repo.get(FIRST_BATCH_WORKFLOW)
    if (
        cp is None
        or cp.run_id != str(source)
        or cp.stage != "reviewed_batch"
        or cp.status != "failed"
        or cp.blocked_reason != SOURCE_FAILURE
        or cp.in_flight_slice_index != 0
        or cp.next_slice_index != 0
        or cp.evidence_count != 0
        or cp.stored != 0
        or cp.atomic_fact_write_count != 0
        or cp.requested != 1
        or cp.failed != 1
        or cp.reserved_provider_requests != 2
        or cp.observed_provider_requests != 2
        or cp.source_revision_sha256 != prior_owner_digest
        or cp.binding.environment != "isolated"
        or replace(
            cp.binding,
            candidate_sha=binding.candidate_sha,
            isolation_attestation_sha256=binding.isolation_attestation_sha256,
        )
        != binding
        or prior_owner.get("binding") != cp.binding.to_dict()
        or prior_owner.get("maximum_physical_attempts") != 2 * len(inputs.members)
        or prior_owner.get("maximum_securities") != len(inputs.members)
        or prior_owner.get("scope_sha256")
        != first_batch_scope(replace(inputs, candidate_sha=cp.binding.candidate_sha))
        or repo.stream_manifest(FIRST_BATCH_WORKFLOW) != tuple(m.item for m in inputs.members)
    ):
        raise _reject("original failed checkpoint or signed scope")
    event = FinancialCapacityOwnerApprovalEventModel.objects.filter(
        governance_record__approval_id=FIRST_BATCH_WORKFLOW + ":isolated",
        governance_record__revocation__isnull=True,
        approved_by=prior_owner["owner_name"],
        approval_receipt_sha256=prior_owner["scope_sha256"],
        record_sha256=prior_owner_digest,
    ).first()
    if event is None:
        raise _reject("original Owner event")
    expires = datetime.fromisoformat(str(prior_owner["expires_at"]))
    run = SyncRunModel.objects.select_for_update().get(run_id=source).to_domain()
    batches = list(SyncBatchModel.objects.select_for_update().filter(run_id=source)[:2])
    member = inputs.members[0]
    plan = member.plan.discovery_plan
    if (
        run.status != SyncRunStatus.FAILED
        or run.outcome != "failed"
        or run.finished_at is None
        or run.started_at != cp.started_at
        or event.approved_at > cp.started_at
        or run.trigger != NATIVE_FINANCIAL_BATCH_TRIGGER
        or run.contract_version != "financial.native-batch.v1"
        or run.config_snapshot_hash != prior_owner.get("inputs_sha256")
        or run.provider_name != plan.provider_name
        or run.dataset_key != plan.main_request.dataset_key
        or run.error_code != SOURCE_FAILURE
        or run.requested != len(inputs.members)
        or run.fetched != 2
        or run.failed != 1
        or run.stored
        or run.succeeded
        or run.published
        or len(batches) != 1
        or batches[0].batch_id != uuid5(source, "financial-native:0")
        or batches[0].state != "failed"
        or batches[0].fetched != 2
        or batches[0].stored != 0
        or batches[0].error_code != SOURCE_FAILURE
        or batches[0].requested != len(member.fields)
        or FinancialFactModel.objects.filter(ingested_run_id=source).exists()
    ):
        raise _reject("original run, first batch or zero-write evidence")
    ids = list(
        RawAuditModel.objects.select_for_update()
        .filter(run_id=source)
        .values_list("pk", flat=True)[:3]
    )
    if len(ids) != 2:
        raise _reject("expected exactly two original audits")
    originals: dict[str, RawAudit] = {}
    audits = RawAuditRepository()
    for pk in ids:
        audit = audits.get_by_id(str(pk))
        if audit is None or audit.run_id != str(source) or audit.ingested_run_id != str(source):
            raise _reject("raw audit acquisition identity")
        ref = reference_from_audit(audit)
        if (
            not cp.started_at <= ref.evidence.response_completed_at <= run.finished_at
            or ref.evidence.response_completed_at >= expires
            or ref.evidence.request_scope.asset_code != member.item.asset_code
            or plan.period_end not in ref.evidence.response_scope.period_ends
        ):
            raise _reject("original response time, issuer or reporting period")
        originals[str(audit.request_params.get("endpoint"))] = audit
    requests = (plan.main_request, plan.balance_request)
    if set(originals) != {request.endpoint for request in requests}:
        raise _reject("Main and Balance endpoint identities")
    config = resolve_financial_response_artifact_config(environment="production")
    if config is None:
        raise _reject("private response store unavailable")
    store = FinancialResponseBodyStore(
        config.root,
        encryption_key=config.encryption_key,
        encryption_key_ref=config.encryption_key_ref,
        encryption_key_version=config.encryption_key_version,
        max_body_bytes=config.max_body_bytes,
    )
    pins: dict[str, dict[str, object]] = {}
    roles = []
    for request in requests:
        audit = originals[request.endpoint]
        pin = _pin_endpoint(
            audit, binding, endpoint=request.endpoint, dataset_key=request.dataset_key
        )
        pins[request.endpoint] = pin
        roles.append(
            read_retained_financial_response(
                request,
                UUID(str(pin["capture_id"])),
                str(pin["raw_audit_sha256"]),
                binding.provider_id,
                store,
            )
        )
    source_record: dict[str, object] = {
        "run_id": str(source),
        "candidate_sha": cp.binding.candidate_sha,
        "scope_sha256": prior_owner["scope_sha256"],
        "owner_event_sha256": prior_owner_digest,
        "checkpoint_revision": cp.revision,
        "failure_reason": SOURCE_FAILURE,
        "ordinal": 0,
        "asset_code": member.item.asset_code,
        "originals": pins,
    }
    return RetainedFirstPair(source_record, roles[0], roles[1])


def validate_retained_write(
    *,
    source: UUID,
    run: SyncRun,
    main: RawAudit,
    balance: RawAudit,
    ordinal: int,
) -> None:
    """Fence the cross-run exception inside the fact transaction on the actual isolated child claim."""
    if not connection.in_atomic_block or ordinal != 0 or str(recovery_run_id(source)) != run.run_id:
        raise _reject("child run, ordinal or write transaction")
    FinancialPublicationCapacityWorkflowModel.objects.select_for_update().get(
        workflow_id=RECOVERY_WORKFLOW
    )
    cp = DjangoFinancialCapacityCheckpointRepository().get(RECOVERY_WORKFLOW)
    current = (
        FinancialCapacityGovernanceRecordModel.objects.select_for_update(of=("self",))
        .filter(approval_id=RECOVERY_WORKFLOW + ":isolated", revocation__isnull=True)
        .first()
    )
    if cp is None or current is None or not isinstance(current.record, dict):
        raise _reject("recovery workflow or approval")
    event = FinancialCapacityOwnerApprovalEventModel.objects.get(governance_record=current)
    receipt = current.record
    pin = receipt.get("retained_source")
    if (
        cp.binding.environment != "isolated"
        or cp.run_id != run.run_id
        or cp.stage != "reviewed_batch"
        or cp.status != "running"
        or cp.next_slice_index != 0
        or cp.in_flight_slice_index != 0
        or not cp.in_flight_claim_token
        or cp.in_flight_claim_expires_at is None
        or cp.in_flight_claim_expires_at <= timezone.now()
        or cp.total_provider_request_budget != 18
        or cp.source_revision_sha256 != event.record_sha256
        or _canonical_sha256(receipt) != event.record_sha256
        or receipt.get("binding") != cp.binding.to_dict()
        or receipt.get("inputs_sha256") != run.config_snapshot_hash
        or not isinstance(pin, dict)
        or pin.get("run_id") != str(source)
    ):
        raise _reject("current Owner event or unexpired slice claim")
    original = SyncRunModel.objects.select_for_update().get(run_id=source).to_domain()
    parent = (
        FinancialPublicationCapacityWorkflowModel.objects.select_for_update()
        .filter(workflow_id=FIRST_BATCH_WORKFLOW)
        .first()
    )
    parent_event = FinancialCapacityOwnerApprovalEventModel.objects.filter(
        governance_record__approval_id=FIRST_BATCH_WORKFLOW + ":isolated",
        governance_record__revocation__isnull=True,
        approved_by=event.approved_by,
        record_sha256=pin.get("owner_event_sha256"),
        approval_receipt_sha256=pin.get("scope_sha256"),
    ).first()
    endpoints = pin.get("originals")
    if (
        parent is None
        or parent.revision != pin.get("checkpoint_revision")
        or parent_event is None
        or original.status != SyncRunStatus.FAILED
        or original.stored != 0
        or original.error_code != SOURCE_FAILURE
        or not isinstance(endpoints, dict)
    ):
        raise _reject("original run, Owner event or checkpoint revision")
    for audit in (main, balance):
        endpoint = audit.request_params.get("endpoint")
        if not isinstance(endpoint, str) or not audit.raw_audit_id:
            raise _reject("missing approved endpoint")
        locked = (
            RawAuditModel.objects.select_for_update().filter(pk=int(audit.raw_audit_id)).first()
        )
        if (
            locked is None
            or RawAuditRepository().get_by_id(audit.raw_audit_id) != audit
            or audit.run_id != audit.ingested_run_id
            or audit.run_id != str(source)
            or endpoints.get(endpoint)
            != _pin_endpoint(audit, cp.binding, endpoint=endpoint, dataset_key=run.dataset_key)
        ):
            raise _reject("original acquisition or egress evidence changed")
