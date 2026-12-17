"""Persist and verify R7 decisions using the existing immutable scenario audit."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from uuid import UUID, uuid4

from django.contrib.auth import authenticate, get_user_model
from django.core.signing import Signer
from django.db import transaction
from django.utils import timezone

from apps.risk_center.application.r7_policy_approval import (
    CAPABILITY,
    SUBJECT_SHA256,
    R7Subject,
    canonical,
)
from apps.risk_center.infrastructure.models import (
    StressScenarioDefinitionModel,
    StressScenarioRevisionModel,
)
from apps.risk_center.infrastructure.scenario_governance_models import (
    ScenarioGovernanceAuditModel as Audit,
)
from apps.risk_center.infrastructure.scenario_repositories import _revision_to_domain
from core.integration.r7_policy import R7Grant, R7SubjectData

_PROPOSE = "r7_sample_policy_propose"
_APPROVE = "r7_sample_policy_approve"


def _staff(pk: int) -> str:
    user = (
        get_user_model()
        ._default_manager.using("default")
        .select_for_update()
        .filter(pk=pk, is_active=True, is_staff=True)
        .first()
    )
    if not user or not user.has_perm("risk_center.add_scenariogovernanceauditmodel"):
        raise ValueError("R7 requires an authorized active Risk Center staff member")
    return f"user:{user.pk}"


def _authenticate(username: str, password: str, *, proposal: bool = False) -> str:
    user = authenticate(username=username, password=password)
    if user is None or user.pk is None or not user.is_authenticated or user._state.db != "default":
        raise ValueError("R7 staff authentication failed")
    if proposal:
        if not user.is_active:
            raise ValueError("inactive R7 proposer")
        return f"user:{user.pk}"
    return _staff(int(user.pk))


def _lock_current(subject: R7Subject) -> None:
    definition = (
        StressScenarioDefinitionModel.objects.using("default")
        .select_for_update()
        .filter(scenario_key=subject.scenario_key, owner="risk_center", status="active")
        .first()
    )
    if definition is None:
        raise ValueError("R7 scenario definition unavailable")
    row = (
        StressScenarioRevisionModel.objects.using("default")
        .select_for_update()
        .filter(definition=definition, status__in=("approved", "active"))
        .order_by("-version")
        .first()
    )
    now = timezone.now()
    if (
        row is None
        or str(row.pk) != subject.revision_id
        or row.version != subject.revision_version
        or row.content_hash != subject.revision_hash
        or row.created_at > now
        or row.effective_at is None
        or row.effective_at > now
        or row.scenario_type != "historical_window"
        or _revision_to_domain(row).content_hash != subject.revision_hash
    ):
        raise ValueError("R7 scenario is not the current approved revision")


def _digest(row: Audit) -> str:
    return hashlib.sha256(
        canonical(
            [
                str(row.pk),
                row.capability_key,
                row.operation,
                row.actor_id,
                row.actor_kind,
                row.approver_actor_id,
                row.created_at.isoformat(),
                row.scenario_key,
                str(row.revision_id),
                row.base_version,
                row.before_hash,
                row.request_fingerprint,
                row.correlation_id,
                row.idempotency_key,
                row.details["parent_hash"],
                row.details["subject"],
            ]
        ).encode()
    ).hexdigest()


def _audit(operation: str, actor: str, subject: R7Subject, parent: Audit | None = None) -> Audit:
    key = uuid4()
    row = Audit(
        audit_id=key,
        operation=operation,
        actor_id=actor,
        actor_kind="human",
        approver_actor_id=actor if parent else None,
        capability_key=CAPABILITY,
        request_fingerprint=SUBJECT_SHA256,
        correlation_id=str(parent.pk if parent else key),
        idempotency_key=SUBJECT_SHA256,
        scenario_key=subject.scenario_key,
        revision_id=UUID(subject.revision_id),
        base_version=subject.revision_version,
        before_hash=subject.revision_hash,
        created_at=timezone.now(),
        details={
            "subject": json.loads(subject.body),
            "parent_hash": parent.after_hash if parent else None,
        },
    )
    if row.created_at > subject.activated_at:
        raise ValueError("R7 preregistration window closed")
    row.after_hash = _digest(row)
    row.details["seal"] = Signer(salt=CAPABILITY).sign(row.after_hash)
    row.save(force_insert=True, using="default")
    return row


def _verified(identifier: str, operation: str, as_of: datetime) -> tuple[Audit, R7Subject]:
    if not transaction.get_connection("default").in_atomic_block:
        raise ValueError("R7 requires a shared transaction")
    if str(UUID(identifier)) != identifier:
        raise ValueError("R7 invalid authorization identity")
    row = (
        Audit.objects.using("default")
        .filter(pk=identifier, capability_key=CAPABILITY, operation=operation)
        .first()
    )
    if (
        row is None
        or not isinstance(row.details, dict)
        or set(row.details) != {"subject", "parent_hash", "seal"}
    ):
        raise ValueError("R7 owner audit unavailable")
    subject = R7Subject.parse(row.details["subject"])
    if (
        row.actor_kind != "human"
        or not row.actor_id.startswith("user:")
        or row.approver_actor_id != (row.actor_id if operation == _APPROVE else None)
        or row.request_fingerprint != SUBJECT_SHA256
        or row.idempotency_key != SUBJECT_SHA256
        or row.scenario_key != subject.scenario_key
        or str(row.revision_id) != subject.revision_id
        or row.base_version != subject.revision_version
        or row.before_hash != subject.revision_hash
        or row.created_at > subject.activated_at
        or not row.created_at <= as_of < subject.valid_until
        or row.after_hash != _digest(row)
        or not isinstance(row.details["seal"], str)
        or Signer(salt=CAPABILITY).unsign(row.details["seal"]) != row.after_hash
    ):
        raise ValueError("R7 owner audit mismatch")
    if operation == _PROPOSE and (
        row.correlation_id != identifier or row.details["parent_hash"] is not None
    ):
        raise ValueError("invalid R7 proposal")
    return row, subject


def read_grant(identifier: str, as_of: datetime) -> R7Grant:
    """Require a signed proposal and independent approval in the caller's transaction."""
    grant, subject = _verified(identifier, _APPROVE, as_of)
    _lock_current(subject)
    proposal, proposed = _verified(grant.correlation_id, _PROPOSE, grant.created_at)
    if (
        proposed != subject
        or proposal.actor_id == grant.actor_id
        or proposal.after_hash != grant.details["parent_hash"]
    ):
        raise ValueError("R7 independent approval unavailable")
    if _staff(int(grant.actor_id[5:])) != grant.actor_id:
        raise ValueError("R7 approver unavailable")
    if not grant.after_hash:
        raise ValueError("R7 audit digest unavailable")
    return R7Grant(subject, identifier, grant.after_hash, grant.actor_id, grant.created_at)


def review(
    *,
    subject: R7SubjectData | None,
    proposal_id: str | None,
    username: str,
    password: str,
    confirm: str | None,
) -> dict[str, str]:
    """Check the locked owner head, then record only an explicitly confirmed operation."""
    with transaction.atomic(using="default"):
        proposal = None
        if proposal_id is not None:
            proposal, subject = _verified(proposal_id, _PROPOSE, timezone.now())
        if subject is None:
            raise ValueError("R7 subject missing")
        checked = R7Subject.parse(json.loads(subject.body))
        if checked != subject:
            raise ValueError("R7 subject changed")
        subject = checked
        _lock_current(subject)
        actor = _authenticate(username, password, proposal=proposal is None)
        if timezone.now() > subject.activated_at:
            raise ValueError("R7 preregistration window closed")
        if confirm is None:
            result = {"fingerprint": SUBJECT_SHA256, "subject": subject.body}
            if proposal:
                result.update(proposal_id=str(proposal.pk), proposed_by=proposal.actor_id)
            return result
        if confirm != SUBJECT_SHA256:
            raise ValueError("R7 confirmation mismatch")
        if proposal and actor == proposal.actor_id:
            raise ValueError("R7 self-approval forbidden")
        op = _APPROVE if proposal else _PROPOSE
        decisions = Audit.objects.using("default").filter(
            capability_key=CAPABILITY, operation=op, request_fingerprint=SUBJECT_SHA256
        )
        if proposal is None:
            decisions = decisions.filter(actor_id=actor)
        rows = list(decisions[:2])
        if rows:
            existing, _ = _verified(str(rows[0].pk), op, timezone.now())
            if (
                len(rows) != 1
                or existing.actor_id != actor
                or (proposal and existing.correlation_id != str(proposal.pk))
            ):
                raise ValueError("conflicting R7 decision")
            record = existing
        else:
            record = _audit(op, actor, subject, proposal)
        if proposal:
            read_grant(str(record.pk), timezone.now())
        return {
            "authorization_id" if proposal else "proposal_id": str(record.pk),
            "fingerprint": SUBJECT_SHA256,
        }


def inspect_grant(identifier: str, username: str, password: str) -> R7Grant:
    """Return the exact issued grant only for its authenticated approver."""
    with transaction.atomic(using="default"):
        grant = read_grant(identifier, timezone.now())
        if _authenticate(username, password) != grant.approved_by:
            raise ValueError("R7 registration actor differs")
        return grant
