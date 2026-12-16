"""Composition root for persisted approved R7 sample policy research."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.core.signing import BadSignature
from django.db import IntegrityError, transaction

from apps.research.application.r7_sample_policy import (
    ExactR7SamplePolicyAuthorizationProvider,
    ExactR7SamplePolicyDefinitionProvider,
    GetExactR7SamplePolicy,
    R7SamplePolicyConflict,
    R7SamplePolicyCorruption,
    R7SamplePolicyOwnerApproval,
    R7SamplePolicyRegistrationDraft,
    R7SamplePolicyUnavailable,
    RegisterR7SamplePolicy,
    RegisterR7SamplePolicyCommand,
)
from apps.research.application.scenario_probability_research import (
    BuildScenarioProbabilityResearchPacketUseCase,
    HistoricalAnalogyEvidenceProvider,
    ScenarioForecastOutcomeEvidenceProvider,
    ScenarioPathEvidenceProvider,
)
from apps.research.domain.r7_sample_policy import (
    PersistedR7SamplePolicy,
    R7SamplePolicyAuthorization,
    r7_sample_policy_definition_hash,
)
from apps.research.infrastructure.r7_sample_policy_codec import decode_r7_registration_inputs
from apps.research.infrastructure.r7_sample_policy_repository import (
    DjangoR7SamplePolicyAuthorizationProvider,
    DjangoR7SamplePolicyClock,
    DjangoR7SamplePolicyProvider,
    DjangoR7SamplePolicyRepository,
    R7SamplePolicyClock,
    _DjangoR7SamplePolicyStore,
)
from apps.risk_center.application.r7_policy_approval import R7Grant


class _R7SamplePolicyRegistrationWriter:
    """Private ID-only writer that rereads both owners inside one UoW."""

    def __init__(
        self,
        *,
        definition_provider: ExactR7SamplePolicyDefinitionProvider,
        authorization_provider: ExactR7SamplePolicyAuthorizationProvider,
        store: _DjangoR7SamplePolicyStore,
        clock: R7SamplePolicyClock,
    ) -> None:
        self._definition_provider = definition_provider
        self._authorization_provider = authorization_provider
        self._store = store
        self._clock = clock
        if authorization_provider.unit_of_work_key != store.unit_of_work_key:
            raise ValueError("R7 owner authorization provider uses a different unit of work")

    def register(
        self,
        command: RegisterR7SamplePolicyCommand,
    ) -> PersistedR7SamplePolicy:
        """Resolve IDs, discard self-attested approver, and append atomically."""

        try:
            with self._store.atomic():
                recorded_at = self._clock.now()
                if recorded_at.tzinfo is None or recorded_at.utcoffset() is None:
                    raise ValueError("R7 sample policy server clock must be timezone-aware")
                if command.as_of > recorded_at:
                    raise ValueError("future R7 sample policy registration cutoff")
                draft = self._definition_provider.get_exact(
                    policy_id=command.policy_id,
                    policy_version=command.policy_version,
                    as_of=command.as_of,
                )
                if draft is None:
                    raise ValueError("exact R7 sample policy definition is unavailable")
                if (
                    draft.policy_id != command.policy_id
                    or draft.policy_version != command.policy_version
                ):
                    raise ValueError("R7 sample policy definition substitution")
                definition_hash = r7_sample_policy_definition_hash(
                    scope=draft.scope,
                    policy=draft.policy_definition,
                )

                def approval_at(as_of: datetime) -> R7SamplePolicyOwnerApproval | None:
                    return self._authorization_provider.get_exact(
                        authorization_id=command.authorization_id,
                        authorization_version=command.authorization_version,
                        policy_id=command.policy_id,
                        policy_version=command.policy_version,
                        scope_content_hash=draft.scope.content_hash,
                        policy_definition_hash=definition_hash,
                        as_of=as_of,
                    )

                owner_approval = approval_at(recorded_at)
                if owner_approval is None:
                    raise R7SamplePolicyUnavailable(
                        "Risk Center owner approval evidence is unavailable"
                    )
                if (
                    owner_approval.authorization_id != command.authorization_id
                    or owner_approval.authorization_version != command.authorization_version
                    or owner_approval.policy_id != command.policy_id
                    or owner_approval.policy_version != command.policy_version
                    or owner_approval.scope_content_hash != draft.scope.content_hash
                    or owner_approval.policy_definition_hash != definition_hash
                    or not owner_approval.issued_at <= command.as_of < owner_approval.valid_until
                    or not owner_approval.issued_at <= recorded_at < owner_approval.valid_until
                ):
                    raise ValueError("R7 owner authorization substitution or stale receipt")
                # A historical request can identify a draft but cannot establish
                # that its definition and external grant still agree at append.
                final_time = self._clock.now()
                if (
                    final_time.tzinfo is None
                    or final_time.utcoffset() is None
                    or final_time < recorded_at
                    or final_time >= owner_approval.valid_until
                ):
                    raise R7SamplePolicyUnavailable("R7 registration clock or approval expired")
                current = self._definition_provider.get_exact(
                    policy_id=command.policy_id,
                    policy_version=command.policy_version,
                    as_of=final_time,
                )
                if (
                    current is None
                    or current.policy_id != command.policy_id
                    or current.policy_version != command.policy_version
                    or current.scope != draft.scope
                    or r7_sample_policy_definition_hash(
                        scope=current.scope, policy=current.policy_definition
                    )
                    != definition_hash
                    or approval_at(final_time) != owner_approval
                ):
                    raise R7SamplePolicyUnavailable("R7 definition or owner approval changed")
                authorization = R7SamplePolicyAuthorization.create(
                    authorization_id=owner_approval.authorization_id,
                    authorization_version=owner_approval.authorization_version,
                    owner_record_id=owner_approval.owner_record_id,
                    owner_record_version=owner_approval.owner_record_version,
                    owner_record_hash=owner_approval.owner_record_hash,
                    policy_id=command.policy_id,
                    policy_version=command.policy_version,
                    scope_content_hash=draft.scope.content_hash,
                    policy_definition_hash=definition_hash,
                    approved_by=owner_approval.approved_by,
                    issued_at=owner_approval.issued_at,
                    valid_until=owner_approval.valid_until,
                )
                record = PersistedR7SamplePolicy.create(
                    policy_id=command.policy_id,
                    policy_version=command.policy_version,
                    scope=draft.scope,
                    policy_definition=draft.policy_definition,
                    authorization=authorization,
                    recorded_at=final_time,
                )
                return self._store.append(record)
        except IntegrityError as exc:
            raise R7SamplePolicyConflict("R7 sample policy race lost") from exc


def _draft(grant: R7Grant) -> R7SamplePolicyRegistrationDraft:
    subject = grant.subject
    scope, policy = decode_r7_registration_inputs(
        json.loads(subject.body)["selection"], approved_by=grant.approved_by
    )
    if (
        scope.content_hash != subject.scope_hash
        or tuple(str(key) for key in scope.scenario_revision_ids) != (subject.revision_id,)
        or r7_sample_policy_definition_hash(scope=scope, policy=policy) != subject.definition_hash
    ):
        raise R7SamplePolicyUnavailable("R7 owner subject differs from reviewed policy")
    return R7SamplePolicyRegistrationDraft(subject.policy_id, subject.policy_version, scope, policy)


@dataclass(frozen=True, slots=True)
class _ApprovedDefinition:
    authorization_id: str

    def get_exact(
        self, *, policy_id: str, policy_version: str, as_of: datetime
    ) -> R7SamplePolicyRegistrationDraft | None:
        from apps.risk_center.r7_policy_composition import read_grant

        draft = _draft(read_grant(self.authorization_id, as_of))
        if (draft.policy_id, draft.policy_version) != (policy_id, policy_version):
            return None
        return draft


class _OwnerQuery:
    unit_of_work_key = "django:default"

    def get_exact(
        self,
        *,
        authorization_id: str,
        authorization_version: str,
        policy_id: str,
        policy_version: str,
        scope_content_hash: str,
        policy_definition_hash: str,
        as_of: datetime,
    ) -> R7SamplePolicyOwnerApproval | None:
        from apps.risk_center.r7_policy_composition import read_grant

        grant = read_grant(authorization_id, as_of)
        subject = grant.subject
        if (
            authorization_version != "1"
            or (policy_id, policy_version) != (subject.policy_id, subject.policy_version)
            or scope_content_hash != subject.scope_hash
            or policy_definition_hash != subject.definition_hash
        ):
            return None
        return R7SamplePolicyOwnerApproval(
            grant.identifier,
            "1",
            grant.identifier,
            "1",
            grant.record_hash,
            subject.policy_id,
            subject.policy_version,
            subject.scope_hash,
            subject.definition_hash,
            grant.approved_by,
            grant.issued_at,
            subject.valid_until,
        )


def _register_verified(command: RegisterR7SamplePolicyCommand) -> PersistedR7SamplePolicy:
    from apps.risk_center.r7_policy_composition import read_grant

    clock = DjangoR7SamplePolicyClock()
    with transaction.atomic(using="default"):
        now = clock.now()
        if command.as_of > now:
            raise R7SamplePolicyUnavailable("R7 owner cutoff is in the future")
        grant = read_grant(command.authorization_id, command.as_of)
        if read_grant(command.authorization_id, clock.now()) != grant:
            raise R7SamplePolicyUnavailable("R7 owner grant changed")
        draft = _draft(grant)
        if (draft.policy_id, draft.policy_version) != (command.policy_id, command.policy_version):
            raise R7SamplePolicyUnavailable("R7 owner grant targets another policy")
        repository = DjangoR7SamplePolicyRepository()
        existing = repository.registration_head(
            policy_id=draft.policy_id,
            policy_version=draft.policy_version,
            scope_hash=draft.scope.content_hash,
            start=draft.policy_definition.activated_at,
            end=draft.policy_definition.valid_until,
        )
        if existing is not None:
            auth = existing.authorization
            if (
                auth.authorization_id != grant.identifier
                or auth.authorization_version != "1"
                or auth.owner_record_id != grant.identifier
                or auth.owner_record_version != "1"
                or auth.owner_record_hash != grant.record_hash
                or auth.approved_by != grant.approved_by
                or auth.issued_at != grant.issued_at
                or auth.valid_until != grant.subject.valid_until
                or existing.policy != draft.policy_definition
                or existing.scope != draft.scope
                or existing.recorded_at > clock.now()
            ):
                raise R7SamplePolicyConflict("R7 policy has a different sealed owner")
            return existing
        writer = _R7SamplePolicyRegistrationWriter(
            definition_provider=_ApprovedDefinition(grant.identifier),
            authorization_provider=DjangoR7SamplePolicyAuthorizationProvider(_OwnerQuery()),
            store=_DjangoR7SamplePolicyStore(using="default"),
            clock=clock,
        )
        record = writer.register(command)
        if (
            repository.get_exact(
                policy_id=record.policy_id,
                policy_version=record.policy_version,
                expected_content_hash=record.content_hash,
                as_of=clock.now(),
            )
            != record
        ):
            raise R7SamplePolicyUnavailable("R7 policy readback failed")
        return record


class _R7RegistrationFacade:
    """Stateless default-database registration guarded by a Risk Center audit UUID."""

    __slots__ = ()

    def execute(self, command: RegisterR7SamplePolicyCommand) -> PersistedR7SamplePolicy:
        """Consume only an exact, server-issued R7 authorization."""
        try:
            if type(command) is not RegisterR7SamplePolicyCommand:
                raise TypeError
            command.__post_init__()
        except (AttributeError, TypeError, ValueError) as error:
            raise R7SamplePolicyUnavailable(
                "R7 sample policy registration command is invalid"
            ) from error
        try:
            if (
                str(UUID(command.authorization_id)) != command.authorization_id
                or command.authorization_version != "1"
            ):
                raise ValueError("invalid Risk Center receipt")
            return _register_verified(command)
        except (R7SamplePolicyConflict, R7SamplePolicyCorruption, R7SamplePolicyUnavailable):
            raise
        except (KeyError, TypeError, ValueError, BadSignature) as error:
            raise R7SamplePolicyUnavailable(
                "R7 sample policy canonical owner providers are unavailable"
            ) from error


class _ReadOnlyRegistrationFacade(_R7RegistrationFacade):
    __slots__ = ()

    def execute(self, command: RegisterR7SamplePolicyCommand) -> PersistedR7SamplePolicy:
        """Refuse registration on aliases outside the owner transaction."""
        raise R7SamplePolicyUnavailable("R7 owner providers require the default database")


@dataclass(frozen=True, slots=True)
class DjangoR7SamplePolicyRuntime:
    """Production owner-bound registration plus an exact read-only query."""

    register: _R7RegistrationFacade
    get_exact: GetExactR7SamplePolicy


@dataclass(frozen=True, slots=True)
class _DjangoR7SamplePolicyTestRuntime:
    """Private injectable runtime used by persistence component tests."""

    register: RegisterR7SamplePolicy
    get_exact: GetExactR7SamplePolicy
    repository: DjangoR7SamplePolicyRepository
    policy_provider: DjangoR7SamplePolicyProvider


def build_django_r7_sample_policy_runtime(
    *,
    using: str = "default",
) -> DjangoR7SamplePolicyRuntime:
    """Build an ID-only owner-bound writer and a read-only exact query with no caller owner ports."""

    repository = DjangoR7SamplePolicyRepository(
        using=using,
    )
    return DjangoR7SamplePolicyRuntime(
        register=_R7RegistrationFacade() if using == "default" else _ReadOnlyRegistrationFacade(),
        get_exact=GetExactR7SamplePolicy(repository),
    )


def _build_django_r7_sample_policy_test_runtime(
    *,
    definition_provider: ExactR7SamplePolicyDefinitionProvider,
    authorization_provider: DjangoR7SamplePolicyAuthorizationProvider,
    using: str = "default",
    clock: R7SamplePolicyClock | None = None,
) -> _DjangoR7SamplePolicyTestRuntime:
    """Test-only composition hook for injecting an owner projection fake."""

    return _build_r7_sample_policy_runtime(
        definition_provider=definition_provider,
        authorization_provider=authorization_provider,
        using=using,
        clock=clock,
    )


def _build_r7_sample_policy_runtime(
    *,
    definition_provider: ExactR7SamplePolicyDefinitionProvider,
    authorization_provider: ExactR7SamplePolicyAuthorizationProvider,
    using: str,
    clock: R7SamplePolicyClock | None,
) -> _DjangoR7SamplePolicyTestRuntime:
    """Assemble shared runtime capabilities for production and test composition."""

    authoritative_clock = clock or DjangoR7SamplePolicyClock()
    repository = DjangoR7SamplePolicyRepository(
        using=using,
        clock=authoritative_clock,
    )
    store = _DjangoR7SamplePolicyStore(using=using)
    if authorization_provider.unit_of_work_key != store.unit_of_work_key:
        raise ValueError("R7 owner authorization provider uses a different unit of work")
    writer = _R7SamplePolicyRegistrationWriter(
        definition_provider=definition_provider,
        authorization_provider=authorization_provider,
        store=store,
        clock=authoritative_clock,
    )
    provider = DjangoR7SamplePolicyProvider(repository)
    return _DjangoR7SamplePolicyTestRuntime(
        register=RegisterR7SamplePolicy(writer),
        get_exact=GetExactR7SamplePolicy(repository),
        repository=repository,
        policy_provider=provider,
    )


def build_persisted_scenario_probability_research_use_case(
    *,
    policy_repository: DjangoR7SamplePolicyRepository,
    forecast_evidence_provider: ScenarioForecastOutcomeEvidenceProvider,
    historical_analogy_provider: HistoricalAnalogyEvidenceProvider,
    path_evidence_provider: ScenarioPathEvidenceProvider,
) -> BuildScenarioProbabilityResearchPacketUseCase:
    """Wire production packet construction to persisted policy evidence only."""

    return BuildScenarioProbabilityResearchPacketUseCase(
        policy_provider=DjangoR7SamplePolicyProvider(policy_repository),
        forecast_evidence_provider=forecast_evidence_provider,
        historical_analogy_provider=historical_analogy_provider,
        path_evidence_provider=path_evidence_provider,
    )


__all__ = [
    "DjangoR7SamplePolicyRuntime",
    "build_django_r7_sample_policy_runtime",
    "build_persisted_scenario_probability_research_use_case",
]
