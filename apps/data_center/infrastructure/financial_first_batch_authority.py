"""One authenticated Owner approval for the first ten, in each actual database."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime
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
from apps.data_center.application.financial_scope_capacity_import import (
    _manifest_provider_identities,
    _manifest_release_asset_codes,
    _parse_release_manifest,
    _validate_artifact_projection,
)
from apps.data_center.application.financial_scope_capacity_receipt import (
    validate_financial_scope_capacity_receipt,
)
from apps.data_center.composition import get_provider_config_repository
from apps.data_center.domain.financial_batch_dates import REVIEWED_POLICY_SHA256
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY
from apps.data_center.financial_scope_discovery_composition import (
    TargetDateFinancialScopeDiscoveryUniverseSource,
    build_financial_scope_discovery_binding,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_date_scope import require_sealed_date_replay
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_first_batch_continuation import (
    pending_inputs,
    verify_continuation,
)
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    FIRST_BATCH_WORKFLOW,
    first_batch_scope,
    verify_trial,
)
from apps.data_center.infrastructure.financial_first_batch_recovery import (
    RECOVERY_WORKFLOW,
    sealed_first_pair,
)
from apps.data_center.infrastructure.financial_first_batch_release import (
    FIRST_BATCH_MANIFEST_SCHEMA,
    read_first_batch_json,
)
from apps.data_center.infrastructure.financial_first_batch_release_runtime import (
    verify_bounded_first_batch_release,
)
from apps.data_center.infrastructure.financial_first_batch_replay import (
    reviewed_workflow_for,
    sealed_reviewed_replay,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.financial_native_capacity_runtime import (
    DjangoNativeFinancialCapacity,
)
from apps.data_center.infrastructure.financial_publication_capacity_runtime import (
    DjangoFinancialCapacityBindingSource,
)
from apps.data_center.infrastructure.financial_scope_capacity_import_runtime import (
    _bundle_byte_limits,
    _parse_scope_report,
    _read_bundle_snapshot,
    _require_production_database,
)
from apps.data_center.infrastructure.market_rehearsal_runner import verify_candidate_release_image
from apps.data_center.infrastructure.models import (
    FinancialCapacityGovernanceRecordModel,
    FinancialCapacityOwnerApprovalEventModel,
)
from apps.data_center.infrastructure.publication_models import CanonicalPublicationModel
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from core.exceptions import DataValidationError
from shared.release_rehearsal_file_io import read_regular_file


def _approval_id(
    environment: str,
    retained_source_run: UUID | None = None,
    *,
    reviewed_replay: bool = False,
    production_attempt: int = 1,
) -> str:
    if production_attempt != 1:
        if environment != "production" or retained_source_run is not None or reviewed_replay:
            raise DataValidationError(
                "A later first-ten attempt is a fresh production run without retained sources."
            )
        try:
            return f"{production_attempt_workflow(production_attempt)}:production"
        except ValueError as error:
            raise DataValidationError(str(error)) from error
    if environment not in {"production", "isolated"}:
        raise DataValidationError("Unknown financial batch environment.")
    if reviewed_replay:
        if environment != "isolated" or retained_source_run is None:
            raise DataValidationError(
                "A reviewed financial replay requires its failed isolated run."
            )
        return f"{reviewed_workflow_for(retained_source_run)}:isolated"
    if retained_source_run is not None:
        if environment != "isolated":
            raise DataValidationError(
                "Retained first-pair recovery requires the original isolated database."
            )
        return f"{RECOVERY_WORKFLOW}:isolated"
    return f"{FIRST_BATCH_WORKFLOW}:{environment}"


def first_batch_binding(
    environment: str, candidate_sha: str, isolation_attestation: str = ""
) -> FinancialCapacityBinding:
    """Use the native source key in audits while the snapshot digest pins the configured provider."""
    snapshot = DjangoFinancialCapacityBindingSource(
        isolation_attestation_sha256=isolation_attestation
    ).snapshot(environment=environment, candidate_sha=candidate_sha)
    return replace(snapshot, provider_name=snapshot.provider_source)


def require_first_batch_publication_policy(binding: FinancialCapacityBinding) -> None:
    """Reject an unpublishable date-only batch before approval or acquisition."""
    policy = PublicationPolicyRepository().get_active(FINANCIAL_FACT_DATASET_KEY)
    if (
        policy is None
        or policy.policy_version != binding.publication_policy_version
        or policy.content_hash != binding.publication_policy_sha256
    ):
        raise DataValidationError(
            "The current financial publication policy differs from the batch binding.",
            code="financial_capacity_publication_policy_drift",
        )
    if "published_at" in policy.required_evidence:
        raise DataValidationError(
            "The financial publication policy requires source published_at, "
            "but the first batch retains only the announcement date.",
            code="financial_first_batch_source_timestamp_required",
        )


def read_trial_file(path: Path, expected_sha256: str) -> dict[str, object]:
    """Read the bounded, portable independent QA readback without following links."""
    raw = read_regular_file(path.parent, path.name, 1024 * 1024)
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise DataValidationError("The isolated financial readback differs from its sealed file.")
    content = json.loads(raw)
    if not isinstance(content, dict):
        raise DataValidationError("Invalid financial batch trial receipt.")
    return content


def verify_first_batch_release(
    bundle: Path,
    approved_manifest_sha256: str,
    inputs: NativeBatchInputs,
    binding: FinancialCapacityBinding,
    *,
    trial_sha256: str | None = None,
    expires_at: datetime | None = None,
) -> str:
    """Accept only a validated full S6 or the separate bounded first-ten release."""
    _require_production_database()
    header = read_first_batch_json(
        bundle, "release-rehearsal-manifest.json", approved_manifest_sha256
    )
    if header.get("schema") == FIRST_BATCH_MANIFEST_SCHEMA:
        active_codes = set(
            TargetDateFinancialScopeDiscoveryUniverseSource(
                date.fromisoformat(str(header.get("target_trade_date")))
            ).get_active_asset_codes()
        )
        if any(member.item.asset_code not in active_codes for member in inputs.members):
            raise DataValidationError("A first-batch security is outside the active release scope.")
        _, image_id = verify_candidate_release_image(Path(settings.BASE_DIR), binding.candidate_sha)
        return verify_bounded_first_batch_release(
            bundle=bundle,
            approved_manifest_sha256=approved_manifest_sha256,
            inputs=inputs,
            binding=binding,
            image_id=image_id,
            trial_sha256=trial_sha256,
            expires_at=expires_at,
        )
    snapshot = _read_bundle_snapshot(bundle)
    manifest = _parse_release_manifest(snapshot.release_manifest)
    codes = _manifest_release_asset_codes(snapshot.release_manifest)
    candidate, _ = _parse_scope_report(snapshot.scope_report)
    provider = get_provider_config_repository().get_by_id(binding.provider_id)
    _, image_id = verify_candidate_release_image(Path(settings.BASE_DIR), binding.candidate_sha)
    if (
        snapshot.release_manifest_sha256 != approved_manifest_sha256
        or manifest["candidate_sha"] != binding.candidate_sha
        or manifest["candidate_image_id"] != image_id
        or provider is None
        or candidate.binding
        != build_financial_scope_discovery_binding(
            provider=provider, candidate_sha=binding.candidate_sha
        )
        or codes
        != TargetDateFinancialScopeDiscoveryUniverseSource(
            date.fromisoformat(manifest["target_trade_date"])
        ).get_active_asset_codes()
        or candidate.asset_codes != codes
    ):
        raise DataValidationError("The production release and current source universe differ.")
    reports = snapshot.release_manifest.get("reports")
    if not isinstance(reports, list):
        raise DataValidationError("The financial release has no report manifest.")
    file_limit, _ = _bundle_byte_limits()
    for report in reports:
        if not isinstance(report, dict) or not isinstance(report.get("path"), str):
            raise DataValidationError("Invalid financial release report.")
        body = read_regular_file(bundle, report["path"], file_limit)
        if hashlib.sha256(body).hexdigest() != report["sha256"]:
            raise DataValidationError("An S6 report differs from its release manifest.")
    _validate_artifact_projection(snapshot.scope_report, snapshot.artifacts)
    validate_financial_scope_capacity_receipt(
        receipt=snapshot.capacity_receipt,
        scope_report=snapshot.scope_report,
        scope_report_sha256=snapshot.scope_report_raw_sha256,
        expected_candidate=binding.candidate_sha,
        expected_image_id=manifest["candidate_image_id"],
        expected_trade_date=manifest["target_trade_date"],
        expected_release_universe_sha256=manifest["universe_sha256"],
        expected_provider_identities_sha256=manifest["provider_identities_sha256"],
        expected_release_asset_codes=codes,
        frozen_provider_identities=_manifest_provider_identities(snapshot.release_manifest),
    )
    scope = {item.asset_code: item for item in candidate.items}
    for member in inputs.members:
        item = scope.get(member.item.asset_code)
        plan = member.plan.discovery_plan
        row_id = f"{plan.provider_name}:{plan.asset_code}:{plan.period_end}:{member.item.announcement_date}"
        if (
            item is None
            or member.item.announcement_date != item.announcement_date
            or row_id not in item.native_row_ids
        ):
            raise DataValidationError(
                "A first-batch security or announcement differs from its released source."
            )
    return snapshot.release_manifest_sha256


def approve_first_batch(
    *,
    path: Path,
    inputs: NativeBatchInputs,
    binding: FinancialCapacityBinding,
    authenticated_owner_id: int,
    owner_name: str,
    reason: str,
    expires_at: datetime,
    trial_path: Path | None,
    trial_sha256: str | None,
    release_bundle: Path | None,
    release_manifest_sha256: str | None,
    retained_source_run: UUID | None = None,
    reviewed_replay: bool = False,
    previous_inputs_path: Path | None = None,
    production_attempt: int = 1,
) -> str:
    """Append a single real Owner event bound to the batch, candidate, receipt and 20 attempts."""
    scope = first_batch_scope(inputs)
    slot = _approval_id(
        binding.environment,
        retained_source_run,
        reviewed_replay=reviewed_replay,
        production_attempt=production_attempt,
    )
    if reviewed_replay != (previous_inputs_path is not None):
        raise DataValidationError("Reviewed replay approval requires the original signed index.")
    now = timezone.now()
    if (
        connection.vendor != "postgresql"
        or inputs.operator != f"django-user:{authenticated_owner_id}"
        or expires_at.tzinfo is None
        or expires_at.utcoffset() is None
        or expires_at <= now
        or inputs.candidate_sha != binding.candidate_sha
        or not reason.strip()
        or reason.strip() != reason
        or len(reason) > 1600
        or not get_user_model()
        .objects.filter(
            pk=authenticated_owner_id, username=owner_name, is_active=True, is_superuser=True
        )
        .exists()
    ):
        raise DataValidationError(
            "The first batch requires its current authenticated account Owner."
        )
    guard = preflight_django_financial_e1_actor_simulated_account(
        expected_actor=inputs.operator,
        simulated_account_id=inputs.members[0].plan.simulated_account_id,
    )
    release_sha = None
    trial = None
    if binding.environment == "production":
        if (
            trial_path is None
            or not trial_sha256
            or release_bundle is None
            or not release_manifest_sha256
        ):
            raise DataValidationError(
                "Production requires the actual isolated writes and the released S6 bundle."
            )
        trial = read_trial_file(trial_path, trial_sha256)
        verify_trial(trial, inputs=inputs, binding=binding.to_dict())
        release_sha = verify_first_batch_release(
            release_bundle,
            release_manifest_sha256,
            inputs,
            binding,
            trial_sha256=trial_sha256,
            expires_at=expires_at,
        )
    elif any(
        value is not None
        for value in (trial_path, trial_sha256, release_bundle, release_manifest_sha256)
    ):
        if (
            not reviewed_replay
            or trial_path is None
            or not trial_sha256
            or release_bundle is not None
            or release_manifest_sha256 is not None
        ):
            raise DataValidationError(
                "Only a completed isolated replay accepts its source trial receipt."
            )
        trial = read_trial_file(trial_path, trial_sha256)
    record: dict[str, object] = {
        "schema": "financial.first-ten-owner.v1",
        "binding": binding.to_dict(),
        "scope_sha256": scope,
        "inputs_path": str(path.resolve(strict=True)),
        "inputs_sha256": inputs.sha256,
        "owner_id": authenticated_owner_id,
        "owner_name": owner_name,
        "reason": reason,
        "expires_at": expires_at.isoformat(),
        "maximum_securities": len(inputs.members),
        "maximum_physical_attempts": 2 * len(inputs.members),
        "release_manifest_sha256": release_sha,
        "isolated_receipt_sha256": trial_sha256,
        "trial": trial,
    }
    with transaction.atomic():
        guard.assert_current()
        date_replay = (
            binding.environment == "isolated"
            and reviewed_replay
            and trial is not None
            and binding.publication_policy_sha256 == REVIEWED_POLICY_SHA256
        )
        if not date_replay:
            require_first_batch_publication_policy(binding)
        retained_count = 0
        if reviewed_replay and previous_inputs_path is not None and retained_source_run is not None:
            replay = sealed_reviewed_replay(
                retained_source_run,
                inputs,
                binding,
                previous_inputs_path,
                owner_name,
                authenticated_owner_id,
                _historical_approval,
                completed_trial=trial,
                completed_trial_sha256=trial_sha256,
            )
            retained_count = len(replay.pairs)
            record.update(
                retained_source_set=replay.record,
                reviewed_source_run_id=str(retained_source_run),
                previous_inputs_path=str(previous_inputs_path.resolve(strict=True)),
                maximum_physical_attempts=2 * (len(inputs.members) - len(replay.pairs)),
            )
        elif retained_source_run is not None:
            prior, prior_digest = first_batch_authority("isolated", lock=True, historical=True)
            if prior["owner_id"] != authenticated_owner_id or prior["owner_name"] != owner_name:
                raise DataValidationError(
                    "Only the original batch Owner may claim the retained pair."
                )
            pair = sealed_first_pair(retained_source_run, inputs, binding, prior, prior_digest)
            record["retained_source"] = pair.source
            record["maximum_physical_attempts"] = 2 * (len(inputs.members) - 1)
        if date_replay:
            require_sealed_date_replay(
                binding, inputs, retained_count, trial_sha256, record["maximum_physical_attempts"]
            )
        if production_attempt != 1:
            chain, prefix = verify_continuation(
                production_attempt, inputs, binding, record, historical_production_approval
            )
            previous = production_attempt - 1
            if (
                DjangoFinancialCapacityCheckpointRepository().get(
                    production_attempt_workflow(previous)
                )
                is None
            ):
                previous -= 1
            record.update(_superseded_production_attempt(previous + 1))
            remaining = pending_inputs(inputs, prefix)
            record.update(
                production_attempt=production_attempt,
                continuation=chain,
                maximum_physical_attempts=2 * len(remaining.members),
            )
            for member in remaining.members:
                DjangoNativeFinancialCapacity._require_unoccupied(member)
        digest = _canonical_sha256(record)
        row, added = FinancialCapacityGovernanceRecordModel.objects.get_or_create(
            approval_id=slot,
            defaults={
                "stage": FinancialCapacityGovernanceRecordModel.SCOPE_MANIFEST_REVIEW,
                "created_by": owner_name,
                "record": record,
            },
        )
        if added:
            FinancialCapacityOwnerApprovalEventModel.objects.create(
                governance_record=row,
                event_id=str(uuid4()),
                approved_by=owner_name,
                approved_at=now,
                approval_receipt_sha256=scope,
                record_sha256=digest,
            )
        current, checked = first_batch_authority(
            binding.environment,
            lock=True,
            retained_source_run=retained_source_run,
            reviewed_replay=reviewed_replay,
            production_attempt=production_attempt,
        )
        if checked != digest or current != record:
            raise DataValidationError(
                "A different first-batch approval already owns this database slot."
            )
    return digest


def _superseded_production_attempt(attempt: int) -> dict[str, object]:
    """Seal the terminally failed predecessor that a later production attempt replaces.

    Only a predecessor whose own Owner approval is intact, whose checkpoint is
    terminally ``failed`` and which never published may be superseded. The
    predecessor's stored facts stay unpublished history.
    """
    previous = attempt - 1
    workflow = production_attempt_workflow(previous)
    prior, prior_digest = first_batch_authority(
        "production", lock=True, historical=True, production_attempt=previous
    )
    checkpoint = DjangoFinancialCapacityCheckpointRepository().get(workflow)
    if (
        checkpoint is None
        or checkpoint.workflow_id != workflow
        or checkpoint.status != "failed"
        or checkpoint.finished_at is None
        or not checkpoint.run_id
        or checkpoint.binding.environment != "production"
        or checkpoint.source_revision_sha256 != prior_digest
        or checkpoint.total_provider_request_budget != prior.get("maximum_physical_attempts")
        or CanonicalPublicationModel.objects.filter(run_id=checkpoint.run_id).exists()
    ):
        raise DataValidationError(
            "Only a terminally failed, unpublished production attempt can be superseded."
        )
    return {
        "production_attempt": attempt,
        "superseded_attempt": {
            "attempt": previous,
            "workflow_id": workflow,
            "run_id": checkpoint.run_id,
            "status": checkpoint.status,
            "blocked_reason": checkpoint.blocked_reason,
            "evidence_count": checkpoint.evidence_count,
            "observed_provider_requests": checkpoint.observed_provider_requests,
            "owner_record_sha256": prior_digest,
        },
    }


def first_batch_authority(
    environment: str,
    *,
    lock: bool = False,
    historical: bool = False,
    retained_source_run: UUID | None = None,
    reviewed_replay: bool = False,
    production_attempt: int = 1,
) -> tuple[Mapping[str, object], str]:
    """Reopen the original append-only event and check its actor, digest and revocation."""
    rows = FinancialCapacityGovernanceRecordModel.objects.filter(
        approval_id=_approval_id(
            environment,
            retained_source_run,
            reviewed_replay=reviewed_replay,
            production_attempt=production_attempt,
        ),
        stage=FinancialCapacityGovernanceRecordModel.SCOPE_MANIFEST_REVIEW,
        revocation__isnull=True,
    )
    if lock:
        rows = rows.select_for_update(of=("self",))
    saved = rows.first()
    if saved is None:
        raise DataValidationError("No active Owner approval exists for this first batch.")
    event = FinancialCapacityOwnerApprovalEventModel.objects.filter(governance_record=saved).first()
    data = saved.record
    if not isinstance(data, dict) or event is None:
        raise DataValidationError("The first financial batch has no authenticated Owner event.")
    digest = _canonical_sha256(data)
    now = timezone.now()
    owner_id = data.get("owner_id")
    retained = data.get("retained_source")
    if reviewed_replay and data.get("reviewed_source_run_id") != str(retained_source_run):
        raise DataValidationError("Another failed run owns the reviewed financial replay.")
    if (
        not reviewed_replay
        and retained_source_run is not None
        and (not isinstance(retained, dict) or retained.get("run_id") != str(retained_source_run))
    ):
        raise DataValidationError("Another sealed run owns the isolated recovery approval.")
    if (
        data.get("schema") != "financial.first-ten-owner.v1"
        or data.get("production_attempt", 1) != production_attempt
        or type(owner_id) is not int
        or data.get("owner_name") != saved.created_by
        or event.approved_by != saved.created_by
        or event.record_sha256 != digest
        or event.approval_receipt_sha256 != data.get("scope_sha256")
        or event.approved_at > now
        or (not historical and datetime.fromisoformat(str(data.get("expires_at"))) <= now)
        or not get_user_model()
        .objects.filter(pk=owner_id, username=saved.created_by, is_active=True, is_superuser=True)
        .exists()
    ):
        raise DataValidationError("The approved first-batch identity, time or digest is invalid.")
    if (
        environment == "production"
        and not historical
        and production_attempt < MAX_PRODUCTION_ATTEMPTS
        and FinancialCapacityGovernanceRecordModel.objects.filter(
            approval_id=_approval_id("production", production_attempt=production_attempt + 1)
        ).exists()
    ):
        raise DataValidationError("A later Owner approval has superseded this production attempt.")
    return data, digest


def historical_production_approval(attempt: int) -> tuple[Mapping[str, object], str]:
    """Serialize successor admission with predecessor checkpoint creation."""
    return first_batch_authority(
        "production", lock=True, historical=True, production_attempt=attempt
    )


def _historical_approval(source: UUID | None, reviewed: bool) -> tuple[Mapping[str, object], str]:
    return first_batch_authority(
        "isolated", lock=True, historical=True, retained_source_run=source, reviewed_replay=reviewed
    )
