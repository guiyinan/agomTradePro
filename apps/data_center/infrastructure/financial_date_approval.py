"""Append-only Owner approval for publishing a retained financial date batch."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    _canonical_sha256,
)
from apps.data_center.application.financial_first_batch_identity import (
    MAX_PRODUCTION_ATTEMPTS,
    production_attempt_workflow,
)
from apps.data_center.infrastructure.financial_date_scope import (
    FACT_MEMBERSHIP,
    SOURCE_COMMIT,
    SOURCE_RUN,
    SOURCE_SCOPE,
)
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    DjangoFinancialE1ActorSimulatedAccountGuard,
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_first_batch_authority import (
    first_batch_authority,
    read_trial_file,
    verify_first_batch_release,
)
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    FIRST_BATCH_WORKFLOW,
    first_batch_scope,
    verify_trial,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.market_rehearsal_runner import (
    verify_candidate_release_image,
)
from apps.data_center.infrastructure.models import (
    FinancialCapacityGovernanceRecordModel,
    FinancialCapacityGovernanceRevocationModel,
    FinancialCapacityOwnerApprovalEventModel,
    FinancialPublicationCapacityWorkflowModel,
    SyncRunModel,
)
from core.exceptions import DataValidationError

_DATE_APPROVAL_SCHEMA = "financial.first-ten-date-publication-approval.v1"
_OWNER_SCHEMA = "financial.first-ten-owner.v1"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_MAX_REASON_LENGTH = 1600
_SOURCE_WORKFLOW = production_attempt_workflow(3)


@dataclass(frozen=True, slots=True)
class DateApprovalRequest:
    """Bind a new candidate's date-only publication to one retained source run."""

    source: NativeBatchInputs
    inputs: NativeBatchInputs
    binding: FinancialCapacityBinding
    run_id: UUID
    checkpoint_sha256: str
    source_owner_sha256: str
    fact_sha256: str
    contract_sha256: str
    image_id: str
    isolation_sha256: str

    @property
    def is_isolated(self) -> bool:
        """Return whether this approval is being recorded in the isolated database."""

        return self.binding.environment == "isolated"


def date_publication_approval_id(request: DateApprovalRequest) -> str:
    """Return the unique approval slot for one environment, source run, and candidate."""

    return (
        f"financial-date-publication:{request.binding.environment}:"
        f"{request.run_id}:{request.binding.candidate_sha}"
    )


def approve_date_publication(
    request: DateApprovalRequest,
    *,
    authenticated_owner_id: int,
    owner_name: str,
    reason: str,
    expires_at: datetime,
    trial_path: Path | None,
    trial_sha256: str | None,
    release_bundle: Path | None,
    release_manifest_sha256: str | None,
    rehearsal_sha256: str | None,
) -> str:
    """Append a zero-request, publish-only Owner approval for one exact candidate/run pair."""

    _validate_request(request)
    now = timezone.now()
    if (
        connection.vendor != "postgresql"
        or type(authenticated_owner_id) is not int
        or authenticated_owner_id <= 0
        or type(owner_name) is not str
        or not owner_name
        or owner_name != owner_name.strip()
        or type(reason) is not str
        or not reason
        or reason != reason.strip()
        or len(reason) > _MAX_REASON_LENGTH
        or not _aware(expires_at)
        or expires_at <= now
        or not _owner_is_active(authenticated_owner_id, owner_name)
    ):
        raise DataValidationError("The date-only approval requires the active authenticated Owner.")

    source_owner, source_checkpoint, source_run = _load_source_lineage(request, lock=False)
    _require_current_source_owner(source_owner, source_run, authenticated_owner_id, owner_name)
    actor_guard = _actor_guard(request)
    actor_guard.assert_current()
    trial_digest, release_digest = _verify_new_candidate_evidence(
        request,
        trial_path=trial_path,
        trial_sha256=trial_sha256,
        release_bundle=release_bundle,
        release_manifest_sha256=release_manifest_sha256,
        rehearsal_sha256=rehearsal_sha256,
        expires_at=expires_at,
    )

    approved_at = timezone.now()
    record = _new_record(
        request,
        source_owner=source_owner,
        source_checkpoint=source_checkpoint.checkpoint,
        owner_id=authenticated_owner_id,
        owner_name=owner_name,
        reason=reason,
        approved_at=approved_at,
        expires_at=expires_at,
        trial_sha256=trial_digest,
        release_manifest_sha256=release_digest,
        rehearsal_sha256=rehearsal_sha256,
    )
    approval_id = date_publication_approval_id(request)
    if len(approval_id) > 300:
        raise DataValidationError("The date-only approval identity exceeds its storage bound.")

    with transaction.atomic():
        actor_guard.assert_current()
        if not _owner_is_active(authenticated_owner_id, owner_name, lock=True):
            raise DataValidationError("The date-only approval Owner account is no longer active.")
        locked_owner, locked_checkpoint, locked_run = _load_source_lineage(request, lock=True)
        _require_current_source_owner(locked_owner, locked_run, authenticated_owner_id, owner_name)
        if (
            locked_owner != source_owner
            or locked_checkpoint.checkpoint != source_checkpoint.checkpoint
            or locked_run.started_at != source_run.started_at
            or locked_run.finished_at != source_run.finished_at
        ):
            raise DataValidationError("The retained source lineage changed during approval.")

        existing = (
            FinancialCapacityGovernanceRecordModel._default_manager.select_for_update()
            .filter(approval_id=approval_id)
            .first()
        )
        if existing is None:
            row = FinancialCapacityGovernanceRecordModel._default_manager.create(
                approval_id=approval_id,
                stage=FinancialCapacityGovernanceRecordModel.SCOPE_MANIFEST_REVIEW,
                record=record,
                created_by=owner_name,
            )
            FinancialCapacityOwnerApprovalEventModel._default_manager.create(
                governance_record=row,
                event_id=str(uuid4()),
                approved_by=owner_name,
                approved_at=approved_at,
                approval_receipt_sha256=request.inputs.scope_sha256(),
                record_sha256=_canonical_sha256(record),
            )
        elif existing.record != record or existing.created_by != owner_name:
            raise DataValidationError("A different date-only approval already owns this slot.")
        return _verify_date_approval_locked(
            request,
            expected_owner=(authenticated_owner_id, owner_name),
            lock=True,
        )


def verify_date_approval(request: DateApprovalRequest, *, lock: bool = False) -> str:
    """Recheck the active Owner, source lineage, expiry, revocation, and exact signed record."""

    _validate_request(request)
    if connection.vendor != "postgresql":
        raise DataValidationError("Date-only publication approval requires PostgreSQL row locks.")
    actor_guard = _actor_guard(request)
    actor_guard.assert_current()
    with transaction.atomic():
        actor_guard.assert_current()
        return _verify_date_approval_locked(request, lock=lock)


def _verify_date_approval_locked(
    request: DateApprovalRequest,
    *,
    expected_owner: tuple[int, str] | None = None,
    lock: bool,
) -> str:
    """Verify one signed record while holding its governance and source lineage rows."""

    source_owner, source_checkpoint, source_run = _load_source_lineage(request, lock=lock)
    owner_id = source_owner.get("owner_id")
    owner_name = source_owner.get("owner_name")
    _require_current_source_owner(source_owner, source_run, owner_id, owner_name)
    if expected_owner is not None and expected_owner != (owner_id, owner_name):
        raise DataValidationError("The new date-only approval changed the original Owner.")

    approval_id = date_publication_approval_id(request)
    query = FinancialCapacityGovernanceRecordModel._default_manager.all()
    if lock:
        query = query.select_for_update()
    row = query.filter(approval_id=approval_id).first()
    if (
        row is None
        or row.stage != FinancialCapacityGovernanceRecordModel.SCOPE_MANIFEST_REVIEW
        or row.created_by != owner_name
        or not isinstance(row.record, Mapping)
        or FinancialCapacityGovernanceRevocationModel._default_manager.filter(
            governance_record_id=row.pk
        ).exists()
    ):
        raise DataValidationError("No active date-only Owner approval exists for this batch.")
    record = dict(row.record)
    expected = _expected_record_fields(request, source_owner, source_checkpoint.checkpoint)
    if any(record.get(key) != value for key, value in expected.items()):
        raise DataValidationError("The date-only Owner approval differs from the signed batch.")
    if not _record_evidence_shape_is_valid(record, request):
        raise DataValidationError("The date-only approval evidence hashes are invalid.")
    try:
        event_query = FinancialCapacityOwnerApprovalEventModel._default_manager.all()
        if lock:
            event_query = event_query.select_for_update(of=("self",))
        event = event_query.get(governance_record=row)
    except FinancialCapacityOwnerApprovalEventModel.DoesNotExist as exc:
        raise DataValidationError(
            "The date-only approval has no authenticated Owner event."
        ) from exc

    digest = _canonical_sha256(record)
    now = timezone.now()
    approved_at = _parse_time(record.get("approved_at"))
    expires_at = _parse_time(record.get("expires_at"))
    if (
        record.get("approval_id") != approval_id
        or record.get("owner_id") != owner_id
        or record.get("owner_name") != owner_name
        or type(record.get("maximum_physical_attempts")) is not int
        or type(record.get("maximum_provider_requests")) is not int
        or record.get("maximum_provider_requests") != 0
        or record.get("publication_only") is not True
        or type(record.get("reason")) is not str
        or not record["reason"]
        or record["reason"] != record["reason"].strip()
        or len(record["reason"]) > _MAX_REASON_LENGTH
        or approved_at > now
        or expires_at <= now
        or approved_at >= expires_at
        or not _valid_event_id(event.event_id)
        or event.approved_by != owner_name
        or event.approved_at != approved_at
        or event.approval_receipt_sha256 != request.inputs.scope_sha256()
        or event.record_sha256 != digest
    ):
        raise DataValidationError("The date-only Owner event or its validity window is invalid.")
    return digest


def _validate_request(request: DateApprovalRequest) -> None:
    """Require one exact source-input rebind with a production or isolated binding."""

    if (
        not isinstance(request.source, NativeBatchInputs)
        or not isinstance(request.inputs, NativeBatchInputs)
        or not isinstance(request.binding, FinancialCapacityBinding)
        or request.binding.candidate_sha != request.inputs.candidate_sha
        or request.binding.environment not in {"production", "isolated"}
        or request.binding.candidate_sha == request.source.candidate_sha
        or not isinstance(request.run_id, UUID)
        or not _valid_digest(request.checkpoint_sha256)
        or not _valid_digest(request.source_owner_sha256)
        or not _valid_digest(request.fact_sha256)
        or not _valid_digest(request.contract_sha256)
        or not _valid_image_id(request.image_id)
        or type(request.isolation_sha256) is not str
    ):
        raise DataValidationError("The date-only approval request identity is invalid.")
    try:
        rebound = replace(
            request.source,
            candidate_sha=request.inputs.candidate_sha,
            sha256=request.inputs.sha256,
        )
        source_scope = first_batch_scope(request.source)
        target_scope = first_batch_scope(request.inputs)
    except (AttributeError, TypeError, ValueError) as exc:
        raise DataValidationError("The source or target is not a valid first-batch input.") from exc
    if (
        rebound != request.inputs
        or source_scope == target_scope
        or request.inputs.workflow_id != FIRST_BATCH_WORKFLOW
        or request.source.workflow_id != FIRST_BATCH_WORKFLOW
        or request.source.scope_import_id is not None
        or request.inputs.scope_import_id is not None
    ):
        raise DataValidationError(
            "Only candidate and input digest may change for date publication."
        )
    if request.is_isolated:
        if (
            request.isolation_sha256 != request.binding.isolation_attestation_sha256
            or not _valid_digest(request.isolation_sha256)
        ):
            raise DataValidationError(
                "The isolated date-only approval lacks its real isolation seal."
            )
    elif request.isolation_sha256 or request.binding.isolation_attestation_sha256:
        raise DataValidationError("A production date-only approval cannot carry an isolation seal.")


def _verify_new_candidate_evidence(
    request: DateApprovalRequest,
    *,
    trial_path: Path | None,
    trial_sha256: str | None,
    release_bundle: Path | None,
    release_manifest_sha256: str | None,
    rehearsal_sha256: str | None,
    expires_at: datetime,
) -> tuple[str | None, str | None]:
    """Verify the candidate-bound isolated receipt and release before recording approval."""

    if request.is_isolated:
        if any(
            item is not None
            for item in (
                trial_path,
                trial_sha256,
                release_bundle,
                release_manifest_sha256,
                rehearsal_sha256,
            )
        ):
            raise DataValidationError("Isolated date approval does not accept production evidence.")
        return None, None
    if (
        trial_path is None
        or not trial_sha256
        or release_bundle is None
        or not release_manifest_sha256
        or not _valid_digest(rehearsal_sha256)
        or connection.vendor != "postgresql"
    ):
        raise DataValidationError(
            "Production date approval requires a real isolated trial, candidate release, and rehearsal."
        )
    trial = read_trial_file(trial_path, trial_sha256)
    verify_trial(trial, inputs=request.inputs, binding=request.binding.to_dict())
    _, image_id = verify_candidate_release_image(
        Path(settings.BASE_DIR), request.binding.candidate_sha
    )
    if image_id != request.image_id:
        raise DataValidationError(
            "The date-only approval image differs from its candidate release."
        )
    release_digest = verify_first_batch_release(
        release_bundle,
        release_manifest_sha256,
        request.inputs,
        request.binding,
        trial_sha256=trial_sha256,
        expires_at=expires_at,
    )
    return trial_sha256, release_digest


def _load_source_lineage(
    request: DateApprovalRequest, *, lock: bool
) -> tuple[Mapping[str, object], FinancialPublicationCapacityWorkflowModel, SyncRunModel]:
    """Reopen the exact attempt-three Owner authority, checkpoint payload, and source run."""

    source_owner, digest = first_batch_authority(
        "production", lock=lock, historical=True, production_attempt=3
    )
    source_binding = source_owner.get("binding")
    if (
        request.run_id != SOURCE_RUN
        or request.fact_sha256 != FACT_MEMBERSHIP
        or request.source.candidate_sha != SOURCE_COMMIT
        or request.source.scope_sha256() != SOURCE_SCOPE
        or digest != request.source_owner_sha256
        or source_owner.get("schema") != _OWNER_SCHEMA
        or source_owner.get("scope_sha256") != request.source.scope_sha256()
        or source_owner.get("inputs_sha256") != request.source.sha256
        or source_binding
        != replace(
            request.binding.for_environment("production"), candidate_sha=SOURCE_COMMIT
        ).to_dict()
    ):
        raise DataValidationError("The original attempt-three Owner authority is mismatched.")

    successors = [
        f"{production_attempt_workflow(attempt)}:production"
        for attempt in range(4, MAX_PRODUCTION_ATTEMPTS + 1)
    ]
    if FinancialCapacityGovernanceRecordModel.objects.filter(approval_id__in=successors).exists():
        raise DataValidationError("A later Owner approval has superseded the source attempt.")

    checkpoint_query = FinancialPublicationCapacityWorkflowModel._default_manager.all()
    if lock:
        checkpoint_query = checkpoint_query.select_for_update()
    checkpoint_row = checkpoint_query.filter(workflow_id=_SOURCE_WORKFLOW).first()
    if checkpoint_row is None or not isinstance(checkpoint_row.checkpoint, Mapping):
        raise DataValidationError("The attempt-three source checkpoint is missing.")
    checkpoint = checkpoint_row.checkpoint
    checkpoint_binding = checkpoint.get("binding")
    if (
        not isinstance(checkpoint_binding, Mapping)
        or checkpoint.get("run_id") != str(request.run_id)
        or checkpoint_binding.get("environment") != "production"
        or checkpoint_binding.get("candidate_sha") != request.source.candidate_sha
        or _canonical_sha256(checkpoint) != request.checkpoint_sha256
    ):
        raise DataValidationError(
            "The attempt-three checkpoint differs from the signed source run."
        )

    run_query = SyncRunModel._default_manager.all()
    if lock:
        run_query = run_query.select_for_update()
    source_run = run_query.filter(run_id=request.run_id).first()
    try:
        expected_dataset_key = request.source.members[
            0
        ].plan.discovery_plan.main_request.dataset_key
        dataset_keys = {
            member.plan.discovery_plan.main_request.dataset_key for member in request.source.members
        }
    except AttributeError as exc:
        raise DataValidationError("The retained source plan has no financial dataset key.") from exc
    if (
        source_run is None
        or source_run.dataset_key != expected_dataset_key
        or len(dataset_keys) != 1
        or source_run.status != "stored"
        or source_run.outcome not in {"success", "partial"}
        or source_run.requested != 5
        or source_run.stored != 40
        or source_run.finished_at is None
        or not _aware(source_run.started_at)
    ):
        raise DataValidationError("The retained source run is missing or not successful.")
    event = FinancialCapacityOwnerApprovalEventModel._default_manager.filter(
        record_sha256=digest
    ).first()
    if (
        event is None
        or event.approved_at > source_run.started_at
        or source_run.started_at > source_run.finished_at
        or source_run.finished_at >= _parse_time(source_owner.get("expires_at"))
    ):
        raise DataValidationError("The source run was outside its original Owner approval window.")
    return source_owner, checkpoint_row, source_run


def _require_current_source_owner(
    source_owner: Mapping[str, object],
    source_run: SyncRunModel,
    owner_id: object,
    owner_name: object,
) -> None:
    """Require the original signed Owner to remain active and within the current authority window."""

    if (
        type(owner_id) is not int
        or type(owner_name) is not str
        or source_owner.get("owner_id") != owner_id
        or source_owner.get("owner_name") != owner_name
        or not _owner_is_active(owner_id, owner_name)
        or source_run.started_at >= _parse_time(source_owner.get("expires_at"))
    ):
        raise DataValidationError("The original Owner or historical authority is invalid.")


def _new_record(
    request: DateApprovalRequest,
    *,
    source_owner: Mapping[str, object],
    source_checkpoint: object,
    owner_id: int,
    owner_name: str,
    reason: str,
    approved_at: datetime,
    expires_at: datetime,
    trial_sha256: str | None,
    release_manifest_sha256: str | None,
    rehearsal_sha256: str | None,
) -> dict[str, object]:
    """Build the immutable JSON record for this publish-only authorization."""

    return {
        **_expected_record_fields(request, source_owner, source_checkpoint),
        "owner_id": owner_id,
        "owner_name": owner_name,
        "reason": reason,
        "approved_at": approved_at.isoformat(),
        "expires_at": expires_at.isoformat(),
        "trial_sha256": trial_sha256,
        "release_manifest_sha256": release_manifest_sha256,
        "rehearsal_sha256": rehearsal_sha256,
    }


def _expected_record_fields(
    request: DateApprovalRequest,
    source_owner: Mapping[str, object],
    source_checkpoint: object,
) -> dict[str, object]:
    """Return all authorization fields independently derivable during publication readback."""

    return {
        "schema": _DATE_APPROVAL_SCHEMA,
        "approval_id": date_publication_approval_id(request),
        "environment": request.binding.environment,
        "publication_only": True,
        "maximum_provider_requests": 0,
        "run_id": str(request.run_id),
        "checkpoint_sha256": request.checkpoint_sha256,
        "source_owner_sha256": request.source_owner_sha256,
        "source_candidate_sha": request.source.candidate_sha,
        "source_inputs_sha256": request.source.sha256,
        "source_scope_sha256": request.source.scope_sha256(),
        "candidate_sha": request.inputs.candidate_sha,
        "inputs_sha256": request.inputs.sha256,
        "scope_sha256": request.inputs.scope_sha256(),
        "source_binding_sha256": _canonical_sha256(source_owner["binding"]),
        "binding": request.binding.to_dict(),
        "fact_sha256": request.fact_sha256,
        "contract_sha256": request.contract_sha256,
        "image_id": request.image_id,
        "isolation_sha256": request.isolation_sha256,
        "source_checkpoint_sha256": _canonical_sha256(source_checkpoint),
        "maximum_securities": len(request.inputs.members),
        "maximum_physical_attempts": 0,
    }


def _record_evidence_shape_is_valid(
    record: Mapping[str, object], request: DateApprovalRequest
) -> bool:
    """Require the signed release/trial evidence appropriate to this environment."""

    evidence = ("trial_sha256", "release_manifest_sha256", "rehearsal_sha256")
    if request.is_isolated:
        return all(record.get(name) is None for name in evidence)
    return all(_valid_digest(record.get(name)) for name in evidence)


def _actor_guard(request: DateApprovalRequest) -> DjangoFinancialE1ActorSimulatedAccountGuard:
    """Recheck the active DATA02 actor authority and its first simulated account."""

    if not request.inputs.members:
        raise DataValidationError("The date-only approval has no bounded first-batch members.")
    try:
        simulated_account_id = request.inputs.members[0].plan.simulated_account_id
        return preflight_django_financial_e1_actor_simulated_account(
            expected_actor=request.inputs.operator,
            simulated_account_id=simulated_account_id,
        )
    except (AttributeError, TypeError, ValueError) as exc:
        raise DataValidationError(
            "The active DATA02 actor authority could not be verified."
        ) from exc


def _owner_is_active(owner_id: int, owner_name: str, *, lock: bool = False) -> bool:
    """Require the named active superuser account recorded by the authenticated CLI."""

    query = get_user_model()._default_manager.all()
    if lock:
        query = query.select_for_update()
    return query.filter(
        pk=owner_id,
        username=owner_name,
        is_active=True,
        is_superuser=True,
    ).exists()


def _valid_digest(value: object) -> bool:
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def _valid_image_id(value: object) -> bool:
    return type(value) is str and _IMAGE_ID.fullmatch(value) is not None


def _valid_event_id(value: object) -> bool:
    if type(value) is not str:
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _aware(value: object) -> bool:
    return (
        isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None
    )


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise DataValidationError("The financial date approval timestamp is invalid.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise DataValidationError("The financial date approval timestamp is invalid.") from exc
    if not _aware(parsed):
        raise DataValidationError("The financial date approval timestamp must include a timezone.")
    return parsed
