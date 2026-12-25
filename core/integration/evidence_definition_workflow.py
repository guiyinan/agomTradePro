"""Compose Research submissions, scoped Risk approvals and current Owner V3 grants."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TypeVar

from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.account.application.account_owner_assignment_actor_authority_source_v3 import (
    AccountOwnerAssignmentActorAuthoritySourceV3Conflict,
    AccountOwnerAssignmentActorAuthoritySourceV3Corruption,
    AccountOwnerAssignmentActorAuthoritySourceV3Unavailable,
)
from apps.account.application.owner_tenant_authority_v3_contracts import (
    CurrentOwnerTenantAuthorityV3,
    OwnerTenantAuthorityV3Conflict,
    OwnerTenantAuthorityV3Corruption,
    OwnerTenantAuthorityV3Unavailable,
)
from apps.account.owner_tenant_authority_v3_composition import (
    read_provisional_owner_tenant_authority_v3,
)
from apps.audit.application.system_audit_authority_provider import (
    SystemAuditAuthorityBundleSelector,
)
from apps.research.application.evidence_definition_workflow import (
    SubmitDefinition,
    is_catalog_version,
)
from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecConflict,
    EvidenceOperatorSpecCorruption,
    EvidenceOperatorSpecUnavailable,
)
from apps.research.application.evidence_scope import EvidenceScopeUnavailable
from apps.research.application.evidence_scope_source_v1 import EvidenceScopeSourceV1Unavailable
from apps.research.application.evidence_scope_source_v1_lifecycle import (
    EvidenceScopeSourceV1LifecycleConflict,
)
from apps.research.domain.evidence_contracts import DecisionPermission, EvidenceOperatorSpec
from apps.research.domain.evidence_operator_spec_lifecycle import ActivatedEvidenceOperatorSpec
from apps.research.domain.evidence_scope_source_v1 import EvidenceScopeSourceV1
from apps.research.evidence_composition import (
    append_research_definition,
    change_definition_grant,
    read_evidence_scope_source_head,
)
from apps.research.evidence_operator_spec_lifecycle_composition import (
    active_definition,
    build_evidence_operator_spec_definition_provider,
    lock_evidence_operator_spec,
    read_definition_activation,
)
from apps.risk_center.application.evidence_operator_spec_approval import (
    ApproveEvidenceOperatorSpecCommand,
    EvidenceOperatorSpecApprovalConflict,
    EvidenceOperatorSpecApprovalCorruption,
    EvidenceOperatorSpecApprovalUnavailable,
    RegisterEvidenceOperatorSpecApprovalSubjectCommand,
)
from apps.risk_center.domain.evidence_operator_spec_approval import (
    PERSONAL_DISPLAY_VERSION,
    EvidenceOperatorSpecApprovalRecord,
    EvidenceOperatorSpecApprovalSubject,
    PersonalDisplayAuthority,
)
from apps.risk_center.evidence_operator_spec_approval_composition import (
    build_evidence_operator_spec_approval_repository,
)
from core.integration import config_center_runtime
from core.integration import evidence_read_runtime as reads
from core.integration.evidence_operator_spec_governance import activate_operator_spec as _activate
from core.integration.evidence_operator_spec_governance import (
    build_operator_spec_approval_write_runtime as _risk,
)
from core.integration.system_audit_runtime_config import SystemAuditRuntimeConfigurationUnavailable
from shared.date_utils import parse_known_offset_datetime

_T = TypeVar("_T")
_CONTRACTS = "research.evidence.definition_contracts"
_REGISTRATIONS = "research.evidence.owner_registrations"


def _selector() -> SystemAuditAuthorityBundleSelector:
    try:
        return reads._load_evidence_authority_selector(environment=reads._environment(None))
    except (EvidenceScopeUnavailable, SystemAuditRuntimeConfigurationUnavailable) as exc:
        raise EvidenceOperatorSpecUnavailable("No current server selector") from exc


@contextmanager
def _research_source_errors() -> Iterator[None]:
    """Keep source integrity failures distinct from an unavailable current Owner."""
    try:
        yield
    except (
        AccountOwnerAssignmentActorAuthoritySourceV3Corruption,
        OwnerTenantAuthorityV3Corruption,
        EvidenceOperatorSpecApprovalCorruption,
    ) as exc:
        raise EvidenceOperatorSpecCorruption("Evidence source integrity failure") from exc
    except (
        AccountOwnerAssignmentActorAuthoritySourceV3Conflict,
        AccountOwnerAssignmentActorAuthoritySourceV3Unavailable,
        OwnerTenantAuthorityV3Conflict,
        OwnerTenantAuthorityV3Unavailable,
        EvidenceOperatorSpecApprovalUnavailable,
    ) as exc:
        raise EvidenceOperatorSpecUnavailable("Evidence source unavailable") from exc


@contextmanager
def _approval_source_errors() -> Iterator[None]:
    """Retain the same failure category when Risk calls the Research workflow."""
    try:
        yield
    except EvidenceOperatorSpecCorruption as exc:
        raise EvidenceOperatorSpecApprovalCorruption("Approval source integrity failure") from exc
    except EvidenceOperatorSpecUnavailable as exc:
        raise EvidenceOperatorSpecApprovalUnavailable("Approval source unavailable") from exc


def _fence_time(not_before: datetime | None = None) -> datetime:
    now = timezone.now()
    if timezone.is_naive(now) or (not_before is not None and now < not_before):
        raise EvidenceOperatorSpecUnavailable("Server clock moved backwards")
    return now


def _owner(
    user: object,
    using: str,
    operation: Callable[[CurrentOwnerTenantAuthorityV3], _T],
    *,
    before_commit: Callable[[_T, datetime], tuple[datetime, datetime]] | None = None,
) -> _T:
    # Keep an outer savepoint: with_current discards the result on late drift.
    # Such a discard must roll back *every* inner insert as well.
    with _research_source_errors():
        # Actor capture owns a top-level PostgreSQL snapshot. The facade then
        # locks and revalidates that exact graph around the transactional write.
        selector = _selector()
        authority = reads._request_authority(
            authenticated_user=user, selector=selector, using=using
        )
        if authority is None:
            raise EvidenceOperatorSpecUnavailable("Owner unavailable")
        with transaction.atomic(using=using):
            started_at = _fence_time() if before_commit is not None else None
            result = authority.facade.with_current(authority.command, operation)
            if result is None or _selector() != selector:
                raise EvidenceOperatorSpecUnavailable("Owner source changed")
            if before_commit is not None:
                checked_at = _fence_time(started_at)
                last_at, valid_until = before_commit(result, checked_at)
                if _fence_time(last_at) >= valid_until:
                    raise EvidenceOperatorSpecUnavailable("Authority expired before commit")
            return result


def _subject_id(authority_hash: str, spec: EvidenceOperatorSpec) -> str:
    return "research:" + sha256((authority_hash + ":" + spec.content_hash).encode()).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _catalog_lifetime(
    definition: SubmitDefinition | EvidenceOperatorSpec, using: str
) -> timedelta | None:
    """Bind the whole display contract to the version, without conferring authority."""
    version = definition.operator_version
    if not is_catalog_version(version):
        return None
    # Config Center's public snapshot reader is bound to the default database.
    if using != "default":
        raise EvidenceOperatorSpecUnavailable("Cross-database contract unavailable")
    source = _catalog_snapshot((_CONTRACTS,))
    catalog = source.snapshot.resolved_values.get(_CONTRACTS) if source else None
    return _display_lifetime(definition, catalog)


def _catalog_snapshot(
    keys: tuple[str, ...],
) -> config_center_runtime.ActiveRuntimeSnapshotEvidence | None:
    try:
        return config_center_runtime.get_active_runtime_snapshot_evidence(
            environment=reads._environment(None),
            definition_keys=keys,
            as_of=timezone.now(),
        )
    except (DatabaseError, RuntimeError, ValueError) as exc:
        raise EvidenceOperatorSpecCorruption("Definition catalog unavailable") from exc


def _display_lifetime(
    definition: SubmitDefinition | EvidenceOperatorSpec, catalog: object
) -> timedelta:
    version = definition.operator_version
    entry = catalog.get(version) if isinstance(catalog, dict) else None
    contract = entry.get("contract") if isinstance(entry, dict) else None
    if not isinstance(contract, dict):
        raise EvidenceOperatorSpecUnavailable("Missing definition contract")
    days = contract.get("validity_days_from_submission")
    if (
        type(days) is not int
        or days <= 0
        or type(contract.get("version")) is not int
        or contract["version"] != 1
        or contract.get("maximum_permission") != DecisionPermission.DISPLAY_ONLY.value
        or contract.get("decision") is not False
        or contract.get("execution") is not False
        or contract.get("auto_renew") is not False
    ):
        raise EvidenceOperatorSpecUnavailable("Invalid display contract")
    requested = {
        "operator_id": definition.operator_id,
        "research_family": definition.research_family,
        "output_artifact_type": definition.output_artifact_type,
        "claim_kind": definition.claim_kind.value,
        "method_kind": definition.method_kind.value,
        "required_input_roles": list(definition.required_input_roles),
        "dependency_flags": sorted(item.value for item in definition.dependency_flags),
        "requires_track_record": definition.requires_track_record,
        "contract": contract,
    }
    try:
        payload = _canonical(entry)
        expected = _canonical(requested)
        lifetime = timedelta(days=days)
    except (OverflowError, TypeError, ValueError, RecursionError) as exc:
        raise EvidenceOperatorSpecUnavailable("Invalid catalog entry") from exc
    if payload != expected or version != "v1-" + sha256(payload).hexdigest():
        raise EvidenceOperatorSpecUnavailable("Definition does not match catalog")
    if isinstance(definition, EvidenceOperatorSpec) and (
        definition.maximum_permission is not DecisionPermission.DISPLAY_ONLY
        or definition.valid_until - definition.activated_at != lifetime
    ):
        raise EvidenceOperatorSpecUnavailable("Stored definition exceeds contract")
    return lifetime


class ResearchAuthorRequired(EvidenceOperatorSpecUnavailable):
    """The session lacks permission to submit a research definition."""


def _author(user: object) -> None:
    checker = getattr(user, "has_perm", None)
    if not (
        getattr(user, "is_active", False) is True
        and getattr(user, "is_staff", False) is True
        and getattr(user, "is_authenticated", False) is True
        and callable(checker)
        and checker("research.add_evidenceoperatorspecmodel")
    ):
        raise ResearchAuthorRequired("Research author required")


def _submission_owner(using: str) -> tuple[SystemAuditAuthorityBundleSelector, int]:
    selector = _selector()
    with _research_source_errors():
        owner = read_provisional_owner_tenant_authority_v3(
            authority_id=selector.scope_source_id,
            authority_version=selector.scope_source_version,
            expected_content_hash=selector.scope_content_hash,
            using=using,
        )
    if owner is None or not owner.is_current_at(timezone.now()):
        raise EvidenceOperatorSpecUnavailable("Current Owner required")
    return selector, owner.actor_user_id


def _submission_selector(user: object, using: str) -> SystemAuditAuthorityBundleSelector:
    selector, owner_id = _submission_owner(using)
    if owner_id == getattr(user, "pk", None):
        raise EvidenceOperatorSpecUnavailable("Independent Owner required")
    return selector


def _register_bound_subject(
    user: object,
    using: str,
    selector: SystemAuditAuthorityBundleSelector,
    command: RegisterEvidenceOperatorSpecApprovalSubjectCommand,
    spec: EvidenceOperatorSpec,
) -> EvidenceOperatorSpecApprovalSubject:
    subject = _risk(authenticated_user=user, using=using).register_subject.execute(command)
    _catalog_lifetime(spec, using)
    # Risk validates the request clock. Check the actual return time and the
    # provisional Owner again before letting a new write or replay succeed.
    if (
        _submission_selector(user, using) != selector
        or _selector() != selector
        or subject.requested_by.user_id != getattr(user, "pk", None)
        or not subject.is_valid_at(timezone.now())
    ):
        raise EvidenceOperatorSpecUnavailable("Registration no longer current")
    return subject


@dataclass(frozen=True, slots=True)
class Submission:
    """Immutable business definition and registration receipt. Approval is separate."""

    spec: EvidenceOperatorSpec
    subject: EvidenceOperatorSpecApprovalSubject
    personal: PersonalDisplayAuthority | None = None


def _owner_registration_binding(
    definition: SubmitDefinition | EvidenceOperatorSpec,
    current: CurrentOwnerTenantAuthorityV3,
    user_id: object,
    using: str,
    *,
    personal: bool,
) -> tuple[timedelta, str | PersonalDisplayAuthority]:
    """Bind registration to one current actor, scope, policy and public configuration."""
    version = definition.operator_version
    if using != "default" or not is_catalog_version(version):
        raise EvidenceOperatorSpecUnavailable("Owner registration requires a local catalog")
    source = _catalog_snapshot((_CONTRACTS, _REGISTRATIONS))
    if source is None:
        raise EvidenceOperatorSpecUnavailable("Owner registration not configured")
    values = source.snapshot.resolved_values
    lifetime = _display_lifetime(definition, values.get(_CONTRACTS))
    if personal and (version != PERSONAL_DISPLAY_VERSION or lifetime != timedelta(hours=720)):
        raise EvidenceOperatorSpecUnavailable("Personal approval requires the exact display v1")
    grants = values.get(_REGISTRATIONS)
    grant = grants.get(version) if isinstance(grants, dict) else None
    raw = grant.get("valid_until") if isinstance(grant, dict) else None
    if not isinstance(raw, str):
        raise EvidenceOperatorSpecUnavailable("Missing registration exception")
    try:
        deadline = parse_known_offset_datetime(raw)
    except ValueError as exc:
        raise EvidenceOperatorSpecUnavailable("Invalid registration deadline") from exc
    selector = _selector()
    policy = current.authority.policy
    expected = {
        "purpose": (
            "personal_owner_display_lifecycle_v1"
            if personal
            else "owner_display_registration_only_v1"
        ),
        "scope_content_hash": current.authority.content_hash,
        "actor_content_hash": selector.actor_content_hash,
        "policy_content_hash": policy.content_hash,
        "valid_until": raw,
    }
    now = timezone.now()
    if (
        grant != expected
        or selector.scope_content_hash != current.authority.content_hash
        or current.authentication.user_id != user_id
        or current.authentication.user_id != policy.owner_user_id
        or timezone.is_naive(deadline)
        or now >= min(deadline, current.valid_until)
    ):
        raise EvidenceOperatorSpecUnavailable("Owner registration unavailable")
    if personal:
        # Publishing verified facts changes the snapshot, but must not replace the mandate.
        return lifetime, PersonalDisplayAuthority(
            current.authentication.user_id,
            current.authority.content_hash,
            sha256(_canonical({"version": version, "mandate": expected})).hexdigest(),
            deadline,
        )
    binding = {
        "version": version,
        "exception": expected,
        "profile": source.profile.profile_id,
        "profile_hash": source.profile.content_hash,
        "snapshot": source.snapshot.snapshot_id,
        "snapshot_hash": source.snapshot.snapshot_hash,
    }
    return lifetime, sha256(_canonical(binding)).hexdigest()


def _owner_subject_id(binding: str | PersonalDisplayAuthority, spec: EvidenceOperatorSpec) -> str:
    if isinstance(binding, PersonalDisplayAuthority):
        return binding.subject_id
    # Disjoint from _subject_id even if an independent Owner is appointed later.
    return "owner-display:" + sha256((binding + ":" + spec.content_hash).encode()).hexdigest()


def _register_owner(
    user: object, command: SubmitDefinition, using: str, *, personal: bool
) -> Submission:
    """Registration-only receipts and personal mandates never share a subject."""

    def register(
        current: CurrentOwnerTenantAuthorityV3,
    ) -> tuple[Submission, CurrentOwnerTenantAuthorityV3]:
        lifetime, binding = _owner_registration_binding(
            command, current, getattr(user, "pk", None), using, personal=personal
        )
        spec, created = append_research_definition(command, using=using, catalog_lifetime=lifetime)
        registration = RegisterEvidenceOperatorSpecApprovalSubjectCommand(
            subject_id=_owner_subject_id(binding, spec),
            subject_version=spec.operator_version,
            operator_id=spec.operator_id,
            operator_version=spec.operator_version,
            as_of=timezone.now(),
        )
        if not created:
            # Never attach a new receipt to an independent submission or a withdrawn grant.
            winner = build_evidence_operator_spec_approval_repository(
                using=using
            ).get_subject_winner(
                subject_id=registration.subject_id,
                subject_version=registration.subject_version,
                as_of=registration.as_of,
            )
            if winner is None or winner.requested_by.user_id != current.authentication.user_id:
                raise EvidenceOperatorSpecConflict("Registration cannot be rebound")
        subject = _risk(authenticated_user=user, using=using).register_subject.execute(registration)
        return Submission(spec, subject), current

    def verify(
        pair: tuple[Submission, CurrentOwnerTenantAuthorityV3], not_before: datetime
    ) -> tuple[datetime, datetime]:
        checked_at = _fence_time(not_before)
        submission, current = pair
        spec, subject = submission.spec, submission.subject
        _, binding = _owner_registration_binding(
            spec, current, getattr(user, "pk", None), using, personal=personal
        )
        now = _fence_time(checked_at)
        if (
            now >= current.valid_until
            or now >= spec.valid_until
            or subject.subject_id != _owner_subject_id(binding, spec)
            or subject.subject_version != spec.operator_version
            or subject.requested_by.user_id != current.authentication.user_id
            or not subject.is_valid_at(now)
        ):
            raise EvidenceOperatorSpecUnavailable("Registration no longer current")
        deadline = min(current.valid_until, spec.valid_until, subject.valid_until)
        if isinstance(binding, PersonalDisplayAuthority):
            deadline = min(deadline, binding.valid_until)
        return now, deadline

    try:
        return _owner(user, using, register, before_commit=verify)[0]
    except EvidenceOperatorSpecApprovalConflict as exc:
        raise EvidenceOperatorSpecConflict("Invalid registration") from exc


def submit_definition(
    *,
    authenticated_user: object,
    command: SubmitDefinition,
    using: str = "default",
    owner_registration_only: bool = False,
) -> Submission:
    """Create and register in one transaction. No approval, activation or access is implied."""
    _author(authenticated_user)
    if type(owner_registration_only) is not bool:
        raise EvidenceOperatorSpecUnavailable("Invalid registration mode")
    if owner_registration_only:
        return _register_owner(authenticated_user, command, using, personal=False)
    if command.operator_version == PERSONAL_DISPLAY_VERSION and _submission_owner(using)[
        1
    ] == getattr(authenticated_user, "pk", None):
        return _register_owner(authenticated_user, command, using, personal=True)
    with transaction.atomic(using=using):
        selector = _submission_selector(authenticated_user, using)
        spec, created = append_research_definition(
            command, using=using, catalog_lifetime=_catalog_lifetime(command, using)
        )
        registration = RegisterEvidenceOperatorSpecApprovalSubjectCommand(
            subject_id=_subject_id(selector.scope_content_hash, spec),
            subject_version=spec.operator_version,
            operator_id=spec.operator_id,
            operator_version=spec.operator_version,
            as_of=timezone.now(),
        )
        try:
            if created:
                subject = _register_bound_subject(
                    authenticated_user, using, selector, registration, spec
                )
            else:
                subject = _Register(authenticated_user, using).execute(registration)
        except EvidenceOperatorSpecApprovalCorruption as exc:
            raise EvidenceOperatorSpecCorruption("Invalid subject") from exc
        except (
            EvidenceOperatorSpecApprovalConflict,
            EvidenceOperatorSpecApprovalUnavailable,
        ) as exc:
            raise EvidenceOperatorSpecConflict("Invalid registration") from exc
        if not created and _selector() != selector:
            raise EvidenceOperatorSpecConflict("Submission changed")
        return Submission(spec, subject)


def _checked(
    current: CurrentOwnerTenantAuthorityV3,
    subject_id: str,
    subject_version: str,
    using: str,
    *,
    as_of: datetime | None = None,
) -> Submission:
    now = as_of if as_of is not None else timezone.now()
    subject = build_evidence_operator_spec_approval_repository(using=using).get_subject_winner(
        subject_id=subject_id, subject_version=subject_version, as_of=now
    )
    if subject is None or subject.subject_id != subject_id or not subject.is_valid_at(now):
        raise EvidenceOperatorSpecUnavailable("Review unavailable")
    definition = build_evidence_operator_spec_definition_provider(using=using).get_exact(
        operator_id=subject.operator_id, operator_version=subject.operator_version, as_of=now
    )
    if (
        definition is None
        or definition.content_hash != subject.definition_hash
        or subject_version != subject.operator_version
        or subject_version != subject.subject_version
    ):
        raise EvidenceOperatorSpecUnavailable("Definition unavailable")
    spec = definition.operator_spec
    if subject.requested_by.user_id == current.authentication.user_id:
        _, mandate = _owner_registration_binding(
            spec, current, current.authentication.user_id, using, personal=True
        )
        if not isinstance(mandate, PersonalDisplayAuthority) or not mandate.matches(
            subject, timezone.now()
        ):
            raise EvidenceOperatorSpecUnavailable("No matching personal approval authority")
        return Submission(spec, subject, mandate)
    if subject_id != _subject_id(current.authority.content_hash, spec):
        raise EvidenceOperatorSpecUnavailable("Independent subject unavailable")
    _catalog_lifetime(spec, using)
    return Submission(spec, subject)


def review_submission(
    *, authenticated_user: object, subject_id: str, subject_version: str, using: str = "default"
) -> Submission:
    """Allow only the bound Owner to inspect an unactivated proposal."""

    def review(current: CurrentOwnerTenantAuthorityV3) -> Submission:
        submission = _checked(current, subject_id, subject_version, using)
        if (
            read_definition_activation(
                operator_id=submission.spec.operator_id,
                operator_version=submission.spec.operator_version,
                as_of=timezone.now(),
                using=using,
            )
            is not None
        ):
            raise EvidenceOperatorSpecUnavailable("Review already closed")
        return submission

    return _owner(authenticated_user, using, review)


@dataclass(frozen=True, slots=True)
class _Register:
    user: object
    using: str

    @_approval_source_errors()
    def execute(
        self, command: RegisterEvidenceOperatorSpecApprovalSubjectCommand
    ) -> EvidenceOperatorSpecApprovalSubject:
        """Replay a prior submission only. Never rebind a definition to another Owner."""
        _author(self.user)
        selector = _submission_selector(self.user, self.using)
        existing = build_evidence_operator_spec_approval_repository(
            using=self.using
        ).get_subject_winner(
            subject_id=command.subject_id,
            subject_version=command.subject_version,
            as_of=command.as_of,
        )
        if existing is None or existing.requested_by.user_id != getattr(self.user, "pk", None):
            raise EvidenceOperatorSpecApprovalUnavailable("Registration requires a submission")
        definition = build_evidence_operator_spec_definition_provider(using=self.using).get_exact(
            operator_id=existing.operator_id,
            operator_version=existing.operator_version,
            as_of=command.as_of,
        )
        if definition is None or command.subject_id != _subject_id(
            selector.scope_content_hash, definition.operator_spec
        ):
            raise EvidenceOperatorSpecApprovalUnavailable("Owner changed")
        _catalog_lifetime(definition.operator_spec, self.using)
        return _register_bound_subject(
            self.user, self.using, selector, command, definition.operator_spec
        )


@dataclass(frozen=True, slots=True)
class _Approve:
    user: object
    using: str

    def execute(
        self, command: ApproveEvidenceOperatorSpecCommand
    ) -> EvidenceOperatorSpecApprovalRecord:
        """Verify the authenticated Owner and source again before Risk commits."""

        def approve(
            current: CurrentOwnerTenantAuthorityV3,
        ) -> tuple[EvidenceOperatorSpecApprovalRecord, CurrentOwnerTenantAuthorityV3]:
            submission = _checked(current, command.subject_id, command.subject_version, self.using)
            writer = _risk(authenticated_user=self.user, using=self.using).approve
            if submission.personal is None:
                record = writer.execute(command)
            else:
                record = writer.execute(command, personal_authority=submission.personal)
            if (
                record.subject != submission.subject
                or record.approved_by.user_id != current.authentication.user_id
            ):
                raise EvidenceOperatorSpecApprovalUnavailable("Approval mismatch")
            return record, current

        def verify(
            pair: tuple[EvidenceOperatorSpecApprovalRecord, CurrentOwnerTenantAuthorityV3],
            not_before: datetime,
        ) -> tuple[datetime, datetime]:
            checked_at = _fence_time(not_before)
            record, current = pair
            submission = _checked(
                current, command.subject_id, command.subject_version, self.using, as_of=checked_at
            )
            _catalog_lifetime(submission.spec, self.using)
            stored = build_evidence_operator_spec_approval_repository(
                using=self.using
            ).get_exact_by_hash(
                approval_id=record.approval_id,
                approval_version=record.approval_version,
                expected_content_hash=record.content_hash,
                as_of=checked_at,
            )
            now = _fence_time(checked_at)
            if (
                stored != record
                or record.subject != submission.subject
                or record.approved_by.user_id != current.authentication.user_id
                or now >= current.valid_until
                or not record.is_valid_at(now)
            ):
                raise EvidenceOperatorSpecApprovalUnavailable("Approval no longer current")
            deadline = min(current.valid_until, record.valid_until, submission.spec.valid_until)
            if submission.personal is not None:
                deadline = min(deadline, submission.personal.valid_until)
            return now, deadline

        with _approval_source_errors():
            return _owner(self.user, self.using, approve, before_commit=verify)[0]


@dataclass(frozen=True, slots=True)
class RequestRiskRuntime:
    """Risk command handles retaining the request actor and the same database."""

    register_subject: _Register
    approve: _Approve


def build_operator_spec_approval_write_runtime(
    *, authenticated_user: object, using: str = "default"
) -> RequestRiskRuntime:
    """Bind Risk HTTP writes to the submitted subject and current Owner."""
    return RequestRiskRuntime(
        _Register(authenticated_user, using), _Approve(authenticated_user, using)
    )


def activate_operator_spec(
    *,
    authenticated_user: object,
    operator_id: str,
    operator_version: str,
    approval_id: str,
    approval_version: str,
    as_of: datetime,
    using: str = "default",
) -> ActivatedEvidenceOperatorSpec:
    """Activate only the authenticated Owner's exact verified approval."""

    def activate(
        current: CurrentOwnerTenantAuthorityV3,
    ) -> tuple[
        ActivatedEvidenceOperatorSpec,
        CurrentOwnerTenantAuthorityV3,
        EvidenceOperatorSpecApprovalRecord,
    ]:
        record = build_evidence_operator_spec_approval_repository(using=using).get_approval_winner(
            approval_id=approval_id, approval_version=approval_version, as_of=as_of
        )
        if record is None or record.approved_by.user_id != current.authentication.user_id:
            raise EvidenceOperatorSpecUnavailable("Approval unavailable")
        submission = _checked(
            current, record.subject.subject_id, record.subject.subject_version, using
        )
        if submission.subject != record.subject or (operator_id, operator_version) != (
            submission.spec.operator_id,
            submission.spec.operator_version,
        ):
            raise EvidenceOperatorSpecUnavailable("Subject unavailable")
        activation = _activate(
            operator_id=operator_id,
            operator_version=operator_version,
            approval_id=approval_id,
            approval_version=approval_version,
            as_of=as_of,
            using=using,
        )
        return activation, current, record

    def verify(
        result: tuple[
            ActivatedEvidenceOperatorSpec,
            CurrentOwnerTenantAuthorityV3,
            EvidenceOperatorSpecApprovalRecord,
        ],
        not_before: datetime,
    ) -> tuple[datetime, datetime]:
        checked_at = _fence_time(not_before)
        activation, current, record = result
        submission = _checked(
            current,
            record.subject.subject_id,
            record.subject.subject_version,
            using,
            as_of=checked_at,
        )
        _catalog_lifetime(submission.spec, using)
        stored = build_evidence_operator_spec_approval_repository(using=using).get_exact_by_hash(
            approval_id=record.approval_id,
            approval_version=record.approval_version,
            expected_content_hash=record.content_hash,
            as_of=checked_at,
        )
        head = active_definition(operator_id=operator_id, as_of=checked_at, using=using)
        now = _fence_time(checked_at)
        if (
            stored != record
            or record.subject != submission.subject
            or record.approved_by.user_id != current.authentication.user_id
            or activation.approval.owner_record_hash != record.content_hash
            or activation.operator_spec != submission.spec
            or head != activation
            or now >= current.valid_until
            or not record.is_valid_at(now)
            or not activation.is_active_at(now)
        ):
            raise EvidenceOperatorSpecUnavailable("Activation no longer current")
        deadline = min(
            current.valid_until, record.valid_until, activation.operator_spec.valid_until
        )
        if submission.personal is not None:
            deadline = min(deadline, submission.personal.valid_until)
        return now, deadline

    return _owner(authenticated_user, using, activate, before_commit=verify)[0]


def change_operator_access(
    *,
    authenticated_user: object,
    operator_id: str,
    operator_version: str,
    activation_hash: str,
    revoke_hash: str | None,
    using: str = "default",
) -> EvidenceScopeSourceV1:
    """Bind grant or terminal revocation to an approved activation and current Owner."""

    def issue(
        current: CurrentOwnerTenantAuthorityV3,
    ) -> tuple[
        EvidenceScopeSourceV1,
        CurrentOwnerTenantAuthorityV3,
        ActivatedEvidenceOperatorSpec,
        Submission | None,
    ]:
        lock_evidence_operator_spec(operator_id=operator_id, using=using)
        active = active_definition(operator_id=operator_id, as_of=timezone.now(), using=using)
        if (
            active.operator_spec.operator_version != operator_version
            or active.content_hash != activation_hash
        ):
            raise EvidenceOperatorSpecUnavailable("Stale activation")
        receipt = active.approval
        source = build_evidence_operator_spec_approval_repository(using=using).get_exact_by_hash(
            approval_id=receipt.approval_id,
            approval_version=receipt.approval_version,
            expected_content_hash=receipt.owner_record_hash,
            as_of=timezone.now(),
        )
        if source is None or source.approved_by.user_id != current.authentication.user_id:
            raise EvidenceOperatorSpecUnavailable("Approval no longer matches")
        subject = source.subject
        binding = reads.operator_read_binding(current, active)
        verified = None
        if (
            active.operator_spec.operator_version == PERSONAL_DISPLAY_VERSION
            and subject.requested_by == source.approved_by
        ):
            if (
                not subject.bound_to_personal_scope(current.authority.content_hash)
                or subject.definition_hash != active.definition.content_hash
            ):
                raise EvidenceOperatorSpecUnavailable("Wrong personal approval scope")
            # Withdrawal must still allow terminal revocation by that same Owner.
            if revoke_hash is None:
                verified = _checked(current, subject.subject_id, subject.subject_version, using)
                if (
                    verified.personal is None
                    or verified.spec != active.operator_spec
                    or verified.subject != subject
                ):
                    raise EvidenceOperatorSpecUnavailable("Owner approval unavailable")
                binding = replace(
                    binding, valid_until=min(binding.valid_until, verified.personal.valid_until)
                )
        elif subject.subject_id != _subject_id(
            current.authority.content_hash, active.operator_spec
        ):
            raise EvidenceOperatorSpecUnavailable("Approval no longer matches")
        try:
            result = change_definition_grant(
                binding,
                using=using,
                revoke_hash=revoke_hash,
            )
        except (EvidenceScopeSourceV1LifecycleConflict, EvidenceScopeSourceV1Unavailable) as exc:
            raise EvidenceOperatorSpecConflict("Scope unavailable") from exc
        if active_definition(operator_id=operator_id, as_of=timezone.now(), using=using) != active:
            raise EvidenceOperatorSpecConflict("Activation changed")
        return result, current, active, verified

    def verify_grant(
        result: tuple[
            EvidenceScopeSourceV1,
            CurrentOwnerTenantAuthorityV3,
            ActivatedEvidenceOperatorSpec,
            Submission | None,
        ],
        not_before: datetime,
    ) -> tuple[datetime, datetime]:
        checked_at = _fence_time(not_before)
        source, current, active, verified = result
        if (
            verified is not None
            and _checked(
                current,
                verified.subject.subject_id,
                verified.subject.subject_version,
                using,
                as_of=checked_at,
            )
            != verified
        ):
            raise EvidenceOperatorSpecUnavailable("Owner mandate changed")
        head = active_definition(operator_id=operator_id, as_of=checked_at, using=using)
        scope = read_evidence_scope_source_head(
            source_id=source.source_id, as_of=checked_at, using=using
        )
        now = _fence_time(checked_at)
        if (
            head != active
            or scope != source
            or now >= current.valid_until
            or not active.is_active_at(now)
            or not reads.operator_read_binding(current, active).matches(source, now)
        ):
            raise EvidenceOperatorSpecUnavailable("Grant no longer current")
        return now, min(
            current.valid_until,
            source.valid_until,
            active.operator_spec.valid_until,
            active.approval.valid_until,
        )

    return _owner(
        authenticated_user,
        using,
        issue,
        before_commit=verify_grant if revoke_hash is None else None,
    )[0]
