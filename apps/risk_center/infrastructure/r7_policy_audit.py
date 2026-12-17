"""Persist and verify R7 decisions using the existing immutable scenario audit."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime, timedelta
from pathlib import Path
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
_EXECUTOR = "ai:codex"
_DELEGATION_SALT = CAPABILITY + ".owner_delegated.v1"
_RELEASE_UID = 0
_REVIEW_INPUT = Path("/run/agomtradepro/r7-selection.json")
_SERVICE = "service:risk_center.r7_sample_policy"
_SERVICE_SALT = CAPABILITY + ".release_proposal.v1"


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
                *([row.details["delegation"]] if "delegation" in row.details else []),
            ]
        ).encode()
    ).hexdigest()


def _audit(
    operation: str,
    actor: str,
    subject: R7Subject,
    parent: Audit | None = None,
    delegation: dict[str, str] | None = None,
) -> Audit:
    if actor == _SERVICE and (operation != _PROPOSE or parent is not None):
        raise ValueError("R7 proposal service cannot approve")
    if (actor == _EXECUTOR) != (delegation is not None):
        raise ValueError("missing R7 delegation")
    key = uuid4()
    row = Audit(
        audit_id=key,
        operation=operation,
        actor_id=actor,
        actor_kind="ai" if delegation else ("service" if actor == _SERVICE else "human"),
        approver_actor_id=delegation["owner"] if delegation else (actor if parent else None),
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
    if delegation:
        row.details["delegation"] = delegation
    row.after_hash = _digest(row)
    salt = _DELEGATION_SALT if delegation else (_SERVICE_SALT if actor == _SERVICE else CAPABILITY)
    row.details["seal"] = Signer(salt=salt).sign(row.after_hash)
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
    if row is None or not isinstance(row.details, dict):
        raise ValueError("R7 owner audit unavailable")
    delegated = operation == _APPROVE and row.actor_kind == "ai" and row.actor_id == _EXECUTOR
    keys = {"subject", "parent_hash", "seal"}
    if delegated:
        keys.add("delegation")
    if set(row.details) != keys:
        raise ValueError("R7 audit field mismatch")
    subject = R7Subject.parse(row.details["subject"])
    service = operation == _PROPOSE and row.actor_kind == "service" and row.actor_id == _SERVICE
    human = row.actor_kind == "human" and row.actor_id.startswith("user:")
    expected_owner = row.actor_id if operation == _APPROVE else None
    salt = _SERVICE_SALT if service else CAPABILITY
    if delegated:
        expected_owner = row.approver_actor_id
        if not expected_owner or not expected_owner.startswith("user:"):
            raise ValueError("R7 delegated owner missing")
        _validate_delegation(
            row.details["delegation"], expected_owner, row.correlation_id, row.created_at
        )
        salt = _DELEGATION_SALT
    if (
        not (service or human or delegated)
        or row.approver_actor_id != expected_owner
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
        or Signer(salt=salt).unsign(row.details["seal"]) != row.after_hash
    ):
        raise ValueError("R7 owner audit mismatch")
    if operation == _PROPOSE and (
        row.correlation_id != identifier or row.details["parent_hash"] is not None
    ):
        raise ValueError("invalid R7 proposal")
    if service and _release_subject() != subject:
        raise ValueError("R7 release subject withdrawn")
    return row, subject


def _release_input(path: Path) -> object:
    """Only the fixed read-only release file can supply a service proposal."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("R7 release subject unavailable")
    with path.open("rb") as source:
        meta = os.fstat(source.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_mode & 0o222 or meta.st_uid != _RELEASE_UID:
            raise ValueError("R7 release subject must be read-only")
        if meta.st_nlink != 1 or meta.st_size > 65536:
            raise ValueError("R7 release input mismatch")
        return json.load(source)


def _release_subject() -> R7Subject:
    payload = _release_input(_REVIEW_INPUT)
    if (
        not isinstance(payload, dict)
        or set(payload) != {"choices"}
        or set(payload["choices"]) != {"R7"}
    ):
        raise ValueError("R7 service requires the isolated release selection")
    return R7Subject.parse(payload["choices"]["R7"])


def prepare_review(confirm: str) -> dict[str, str]:
    """Stage one sealed proposal only. The service cannot supply a human decision."""
    if confirm != SUBJECT_SHA256:
        raise ValueError("R7 service confirmation mismatch")
    subject = _release_subject()
    with transaction.atomic(using="default"):
        _lock_current(subject)
        if timezone.now() > subject.activated_at:
            raise ValueError("R7 preregistration window closed")
        decisions = Audit.objects.using("default").filter(
            capability_key=CAPABILITY, request_fingerprint=SUBJECT_SHA256
        )
        proposals = list(decisions.filter(operation=_PROPOSE)[:2])
        if proposals:
            record, saved = _verified(str(proposals[0].pk), _PROPOSE, timezone.now())
            if len(proposals) != 1 or record.actor_id != _SERVICE or saved != subject:
                raise ValueError("R7 cannot replace an existing proposal")
        else:
            if decisions.exists():
                raise ValueError("R7 authorization already exists")
            record = _audit(_PROPOSE, _SERVICE, subject)
            _verified(str(record.pk), _PROPOSE, timezone.now())
        return {
            "proposal_id": str(record.pk),
            "proposer_kind": record.actor_kind,
            "fingerprint": SUBJECT_SHA256,
            "proposed_by": record.actor_id,
        }


def _validate_delegation(raw: object, owner: str, proposal: str, when: datetime) -> dict[str, str]:
    """Bind a single Owner instruction to this executor, proposal and short execution window."""
    if not isinstance(raw, dict) or not all(isinstance(v, str) for v in raw.values()):
        raise ValueError("invalid R7 delegation")
    start = datetime.fromisoformat(raw["valid_from"])
    end = datetime.fromisoformat(raw["expires_at"])
    evidence = raw["source_sha256"]
    expected = {
        "mode": "owner_delegated",
        "action": "approve_and_register",
        "executor": _EXECUTOR,
        "owner": owner,
        "proposal_id": proposal,
        "fingerprint": SUBJECT_SHA256,
        "mandate_id": str(UUID(raw["mandate_id"])),
        "source_sha256": evidence,
        "valid_from": start.isoformat(),
        "expires_at": end.isoformat(),
    }
    if (
        raw != expected
        or not re.fullmatch(r"[a-f0-9]{64}", evidence)
        or start.tzinfo is None
        or end.tzinfo is None
        or not start <= when < end
        or end - start > timedelta(days=1)
    ):
        raise ValueError("R7 delegation mismatch or outside execution window")
    return expected


def delegated_grant(proposal_id: str, username: str, password: str, confirm: str) -> R7Grant:
    """Authenticate the principal and append an AI-executed grant in the registration UoW."""
    if not transaction.get_connection("default").in_atomic_block or confirm != SUBJECT_SHA256:
        raise ValueError("R7 delegated approval requires atomic registration and confirmation")
    proposal, subject = _verified(proposal_id, _PROPOSE, timezone.now())
    if proposal.actor_id != _SERVICE or proposal.actor_kind != "service":
        raise ValueError("R7 delegation requires the independent proposal service")
    _lock_current(subject)
    owner = _authenticate(username, password)
    raw = _release_input(_REVIEW_INPUT.with_name("r7-delegation.json"))
    now = timezone.now()
    delegation = _validate_delegation(raw, owner, proposal_id, now)
    if now > subject.activated_at:
        raise ValueError("R7 preregistration window closed")
    rows = list(
        Audit.objects.using("default").filter(
            capability_key=CAPABILITY, operation=_APPROVE, request_fingerprint=SUBJECT_SHA256
        )[:2]
    )
    if rows:
        if len(rows) != 1 or rows[0].details.get("delegation") != delegation:
            raise ValueError("R7 delegated approval conflict")
        row = rows[0]
    else:
        row = _audit(_APPROVE, _EXECUTOR, subject, proposal, delegation)
    return read_grant(str(row.pk), timezone.now())


def read_grant(identifier: str, as_of: datetime) -> R7Grant:
    """Require a signed proposal and independent approval in the caller's transaction."""
    grant, subject = _verified(identifier, _APPROVE, as_of)
    _lock_current(subject)
    proposal, proposed = _verified(grant.correlation_id, _PROPOSE, grant.created_at)
    if (
        proposed != subject
        or (grant.actor_kind == "ai" and proposal.actor_id != _SERVICE)
        or proposal.actor_id == grant.actor_id
        or proposal.after_hash != grant.details["parent_hash"]
    ):
        raise ValueError("R7 independent approval unavailable")
    owner = grant.approver_actor_id
    if not owner or _staff(int(owner[5:])) != owner:
        raise ValueError("R7 owner mismatch")
    mandate = grant.details.get("delegation")
    if not grant.after_hash:
        raise ValueError("R7 audit digest unavailable")
    return R7Grant(
        subject,
        identifier,
        grant.after_hash,
        owner,
        grant.created_at,
        grant.actor_id if mandate else None,
        mandate["mandate_id"] if mandate else None,
    )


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
                result.update(
                    proposal_id=str(proposal.pk),
                    proposed_by=proposal.actor_id,
                    proposer_kind=proposal.actor_kind,
                )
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
            if decisions.filter(actor_id=_SERVICE).exists():
                raise ValueError("R7 service proposal already exists")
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
