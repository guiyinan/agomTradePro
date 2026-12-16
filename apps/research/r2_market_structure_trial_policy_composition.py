"""Production-inert composition for the Research R2 trial-policy registry."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from django.db import transaction

from apps.data_center.application.control_plane import CanonicalPublicationRepositoryPort
from apps.data_center.application.publication_utils import member_reference, publication_hash
from apps.data_center.domain.control_plane import (
    PublicationFactReference,
    PublicationState,
)
from apps.research.application.r2_market_structure_trial_policy_registry import (
    ExactR2TrialPolicyDefinitionProvider,
    R2TrialPolicyRegistryClock,
    R2TrialPolicyRegistryUnavailable,
    RegisterR2MarketStructureTrialPolicy,
    RegisterR2MarketStructureTrialPolicyCommand,
)
from apps.research.domain.r2_market_structure_trial_contracts import (
    R2MarketStructureTrialPolicy,
    R2PublicationProjectionSeal,
    R2PublicationRef,
)
from apps.research.domain.r2_market_structure_trial_policy_registry import (
    PersistedR2MarketStructureTrialPolicy,
)
from apps.research.infrastructure.r2_market_structure_trial_monitoring_codec import (
    decode_r2_trial_policy,
)
from apps.research.infrastructure.r2_market_structure_trial_policy_repository import (
    DjangoExactR2TrialPolicyProvider,
    DjangoR2TrialPolicyDefinitionProvider,
    DjangoR2TrialPolicyRegistryClock,
    DjangoR2TrialPolicyRegistryRepository,
    _DjangoR2TrialPolicyRegistryStore,
)


class _UnavailableR2TrialPolicyRegistrationFacade:
    """State-free public writer while no canonical definition owner is composed."""

    __slots__ = ()

    def execute(
        self,
        command: RegisterR2MarketStructureTrialPolicyCommand,
    ) -> PersistedR2MarketStructureTrialPolicy:
        """Validate the ID-only selector, then fail without constructing a store."""

        try:
            if type(command) is not RegisterR2MarketStructureTrialPolicyCommand:
                raise TypeError("R2 policy registration command type differs")
            RegisterR2MarketStructureTrialPolicyCommand.__post_init__(command)
        except (AttributeError, TypeError, ValueError) as error:
            raise R2TrialPolicyRegistryUnavailable(
                "R2 trial-policy registration command is invalid"
            ) from error
        raise R2TrialPolicyRegistryUnavailable(
            "R2 trial-policy canonical definition provider is unavailable"
        )


@dataclass(frozen=True, slots=True)
class R2RehearsalRelease:
    """Operator-pinned owner file and independently read projections for a local rehearsal."""

    definition_path: Path
    definition_sha256: str
    taxonomy: R2PublicationProjectionSeal
    calendar: R2PublicationProjectionSeal
    selection_as_of: datetime | None = None

    @classmethod
    def from_candidate(
        cls,
        repository: CanonicalPublicationRepositoryPort,
        *,
        publication_id: str,
        expected_hash: str,
        definition_path: Path,
        definition_sha256: str,
    ) -> R2RehearsalRelease:
        """Read both projections from one exact, restricted Data Center candidate."""
        root = repository.get_by_id(publication_id)
        if (
            root is None
            or root.publication_id != publication_id
            or root.publication_hash != expected_hash
            or root.dataset_key != "research.market_structure_rehearsal.v1"
            or root.state is not PublicationState.CANDIDATE
            or not root.must_not_use_for_decision
            or root.as_of is None
            or root.published_at is not None
            or root.superseded_at is not None
            or root.reinstated_at is not None
        ):
            raise R2TrialPolicyRegistryUnavailable("R2 rehearsal candidate identity differs")
        members = sorted(repository.list_members(publication_id), key=lambda row: row.natural_key)
        coverage = root.coverage
        if (
            coverage.publication_id != publication_id
            or coverage.requested_count != coverage.selected_count
            or coverage.selected_count != root.member_count
            or root.member_count != len(members)
            or coverage.missing_count
            or coverage.conflict_count
            or root.conflict_count
            or root.scope_blocks
        ):
            raise R2TrialPolicyRegistryUnavailable("R2 rehearsal candidate coverage differs")
        if (
            len({member.member_id for member in members}) != root.member_count
            or len({(member.fact_table, member.fact_pk) for member in members}) != root.member_count
        ):
            raise R2TrialPolicyRegistryUnavailable("R2 rehearsal reuses member or fact identity")
        selection_as_of = root.as_of
        # For an unpublished root, get_by_id exposes its persisted creation
        # time on the embedded coverage. The P2 digest commits both projections
        # at that point. Policy registration must still precede selection.
        recorded_at = coverage.generated_at
        if recorded_at >= selection_as_of:
            raise R2TrialPolicyRegistryUnavailable("R2 candidate must be recorded before selection")
        roles = {
            "asset_group": "data_center_asset_group_revision",
            "member": "data_center_pit_fact_version",
            "actor": "data_center_investor_actor_definition",
            "flow": "data_center_investor_flow_definition",
            "series": "data_center_market_structure_series",
            "observation": "data_center_pit_fact_version",
            "calendar": "data_center_market_structure_period_calendar",
        }
        by_role: dict[str, set[str]] = {role: set() for role in roles}
        group_code: str | None = None
        group_source: str | None = None
        member_groups: set[tuple[str, int, str]] = set()
        references: list[PublicationFactReference] = []
        calendar: list[PublicationFactReference] = []
        taxonomy: list[PublicationFactReference] = []
        for member in members:
            role, separator, identity = member.natural_key.partition(":")
            if (
                member.publication_id != publication_id
                or member.dataset_key != root.dataset_key
                or roles.get(role) != member.fact_table
                or not separator
                or not identity
                or identity != identity.strip()
                or member.quality_status != "accepted"
                or member.observed_at is None
                or member.observed_at > recorded_at
            ):
                raise R2TrialPolicyRegistryUnavailable("R2 rehearsal member identity differs")
            if any(
                clock is not None and clock > recorded_at
                for clock in (
                    member.available_at,
                    member.fetched_at,
                    member.source_published_at,
                )
            ):
                raise R2TrialPolicyRegistryUnavailable(
                    "R2 rehearsal member clocks are after candidate recording"
                )
            if role in {"asset_group", "member"} and (
                member.available_at is None or member.fetched_at is None
            ):
                raise R2TrialPolicyRegistryUnavailable("R2 group snapshot clocks are missing")
            code = identity
            if role == "asset_group":
                group_code = code
                group_source = member.source
            elif role == "member":
                member_group, revision, code = _r2_group_member_identity(identity)
                member_groups.add((member_group, revision, member.source))
            if code in by_role[role]:
                raise R2TrialPolicyRegistryUnavailable("R2 rehearsal member identity is duplicated")
            by_role[role].add(code)
            reference = member_reference(member)
            references.append(reference)
            (calendar if role == "calendar" else taxonomy).append(reference)
        if (
            not all(by_role.values())
            or len(by_role["asset_group"]) != 1
            or group_code is None
            or group_source is None
            or len(calendar) != 1
            or by_role["member"] != by_role["observation"]
        ):
            raise R2TrialPolicyRegistryUnavailable("R2 rehearsal member snapshot differs")
        if len(member_groups) != 1 or any(
            name != group_code or source != group_source for name, _, source in member_groups
        ):
            raise R2TrialPolicyRegistryUnavailable(
                "R2 membership crosses the selected group, revision or source"
            )
        try:
            # R2 cutoff metadata must be included in the existing policy-bound P2 seal.
            digest = publication_hash(references, policy_identity=root.policy_version)
        except ValueError as error:
            raise R2TrialPolicyRegistryUnavailable(
                "R2 rehearsal requires a policy-bound P2 publication"
            ) from error
        if digest != expected_hash:
            raise R2TrialPolicyRegistryUnavailable("R2 rehearsal member snapshot hash differs")
        # Unsealed candidates can gain members without changing the root.
        if (
            sorted(repository.list_members(publication_id), key=lambda row: row.natural_key)
            != members
        ):
            raise R2TrialPolicyRegistryUnavailable("R2 rehearsal members changed during read")
        if repository.get_by_id(publication_id) != root:
            raise R2TrialPolicyRegistryUnavailable("R2 rehearsal candidate changed during read")
        version = root.policy_version

        def seal(items: list[PublicationFactReference]) -> R2PublicationProjectionSeal:
            projection_digest = publication_hash(items, policy_identity=version)
            ref = R2PublicationRef(
                "data_center", publication_id, version, expected_hash, projection_digest
            )
            return R2PublicationProjectionSeal(ref, projection_digest, recorded_at, recorded_at)

        return cls(
            definition_path,
            definition_sha256,
            seal(taxonomy),
            seal(calendar),
            selection_as_of=selection_as_of,
        )

    def __post_init__(self) -> None:
        taxonomy = self.taxonomy.reference
        calendar = self.calendar.reference
        if (
            taxonomy.owner,
            taxonomy.publication_id,
            taxonomy.publication_version,
            taxonomy.publication_hash,
        ) != (
            calendar.owner,
            calendar.publication_id,
            calendar.publication_version,
            calendar.publication_hash,
        ):
            raise R2TrialPolicyRegistryUnavailable("R2 projections belong to different releases")


@dataclass(frozen=True, slots=True)
class _RehearsalDefinitionReader:
    release: R2RehearsalRelease
    unit_of_work_key: str

    def get_exact(
        self, *, policy_id: str, policy_version: str, as_of: datetime
    ) -> R2MarketStructureTrialPolicy | None:
        """Reread pinned owner bytes and match both independent release projections."""
        try:
            raw = self.release.definition_path.read_bytes()
        except OSError as error:
            raise R2TrialPolicyRegistryUnavailable("R2 owner file is unavailable") from error
        if hashlib.sha256(raw).hexdigest() != self.release.definition_sha256:
            raise R2TrialPolicyRegistryUnavailable("R2 owner file digest differs")
        try:
            policy = decode_r2_trial_policy(json.loads(raw))
        except ValueError as error:
            raise R2TrialPolicyRegistryUnavailable(
                "canonical R2 policy body is unavailable"
            ) from error
        if (policy.policy_id, policy.policy_version) != (policy_id, policy_version):
            return None
        if policy.registered_at > as_of:
            return None
        if (
            self.release.selection_as_of is None
            or policy.selection_as_of != self.release.selection_as_of
        ):
            raise R2TrialPolicyRegistryUnavailable(
                "R2 policy selection as-of differs from the exact group snapshot"
            )
        if (
            policy.taxonomy_projection_seal != self.release.taxonomy
            or policy.calendar_projection_seal != self.release.calendar
        ):
            raise R2TrialPolicyRegistryUnavailable(
                "R2 owner policy projection differs from release"
            )
        return policy


def _r2_group_member_identity(identity: str) -> tuple[str, int, str]:
    """Parse the existing Data Center PIT key: group, group revision, then asset."""

    group, _, rest = identity.partition("|r")
    revision, _, asset = rest.partition("|")
    if (
        not group
        or group != group.strip()
        or "|" in group
        or not revision.isascii()
        or not revision.isdigit()
        or revision.startswith("0")
        or not asset
        or asset != asset.strip()
        or "|" in asset
    ):
        raise R2TrialPolicyRegistryUnavailable("R2 group member asset key is invalid")
    try:
        return group, int(revision), asset
    except ValueError as error:
        raise R2TrialPolicyRegistryUnavailable("R2 group revision is invalid") from error


@dataclass(frozen=True, slots=True)
class DjangoR2TrialPolicyRegistryRuntime:
    """Inert production registration plus exact read-only provider capability."""

    register: _UnavailableR2TrialPolicyRegistrationFacade
    provider: DjangoExactR2TrialPolicyProvider
    using: str = "default"

    def rehearse(
        self, command: RegisterR2MarketStructureTrialPolicyCommand, release: R2RehearsalRelease
    ) -> PersistedR2MarketStructureTrialPolicy:
        """Exercise both owner reads and the real ledger append inside a rollback-only savepoint."""
        clock = DjangoR2TrialPolicyRegistryClock(using=self.using)
        owner = _RehearsalDefinitionReader(release, clock.unit_of_work_key)
        registration = RegisterR2MarketStructureTrialPolicy(
            definition_provider=DjangoR2TrialPolicyDefinitionProvider(owner),
            store=_DjangoR2TrialPolicyRegistryStore(using=self.using),
            clock=clock,
        )
        with transaction.atomic(using=self.using):
            result = registration.execute(command)
            transaction.set_rollback(True, using=self.using)
        return result


@dataclass(frozen=True, slots=True)
class _DjangoR2TrialPolicyRegistryTestRuntime:
    """Private injectable runtime reserved for component tests."""

    register: RegisterR2MarketStructureTrialPolicy
    provider: DjangoExactR2TrialPolicyProvider
    repository: DjangoR2TrialPolicyRegistryRepository


def build_django_r2_trial_policy_registry_runtime(
    *,
    using: str = "default",
) -> DjangoR2TrialPolicyRegistryRuntime:
    """Build a public object graph with no writer store or owner dependency."""

    repository = DjangoR2TrialPolicyRegistryRepository(using=using)
    return DjangoR2TrialPolicyRegistryRuntime(
        register=_UnavailableR2TrialPolicyRegistrationFacade(),
        provider=DjangoExactR2TrialPolicyProvider(repository),
        using=using,
    )


def _build_django_r2_trial_policy_registry_test_runtime(
    *,
    definition_provider: ExactR2TrialPolicyDefinitionProvider,
    using: str = "default",
    clock: R2TrialPolicyRegistryClock | None = None,
) -> _DjangoR2TrialPolicyRegistryTestRuntime:
    """Build the private same-UoW writer graph for synthetic component tests."""

    trusted_clock = clock or DjangoR2TrialPolicyRegistryClock(using=using)
    repository = DjangoR2TrialPolicyRegistryRepository(
        using=using,
        clock=trusted_clock,
    )
    owner = DjangoR2TrialPolicyDefinitionProvider(definition_provider)
    store = _DjangoR2TrialPolicyRegistryStore(using=using)
    keys = {
        owner.unit_of_work_key,
        store.unit_of_work_key,
        trusted_clock.unit_of_work_key,
        repository.unit_of_work_key,
    }
    if len(keys) != 1:
        raise R2TrialPolicyRegistryUnavailable(
            "R2 trial-policy runtime requires one shared unit of work"
        )
    return _DjangoR2TrialPolicyRegistryTestRuntime(
        register=RegisterR2MarketStructureTrialPolicy(
            definition_provider=owner,
            store=store,
            clock=trusted_clock,
        ),
        provider=DjangoExactR2TrialPolicyProvider(repository),
        repository=repository,
    )


__all__ = [
    "DjangoR2TrialPolicyRegistryRuntime",
    "R2RehearsalRelease",
    "build_django_r2_trial_policy_registry_runtime",
]
