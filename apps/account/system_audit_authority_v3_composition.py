"""Server-owned Authority V3 reader used by the System Audit composition root."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from django.db import connections

from apps.account.application.account_owner_assignment_actor_authority_source_v3 import (
    GetExactAccountOwnerAssignmentActorAuthoritySourceV3,
    GetExactAccountOwnerAssignmentActorAuthoritySourceV3Command,
)
from apps.account.application.account_owner_assignment_actor_authority_v3 import (
    AuthenticatedAccountPrincipalV3,
)
from apps.account.application.owner_tenant_authority_v3 import (
    GetCurrentOwnerTenantAuthorityV3Command,
)
from apps.account.application.owner_tenant_authority_v3_contracts import (
    CurrentOwnerTenantAuthorityV3,
    PersistedOwnerTenantAuthorityV3,
)
from apps.account.application.physical_account_row_observation_v2 import (
    ExactPhysicalSimulatedAccountRowV2Provider,
)
from apps.account.application.single_owner_actor_authority import SingleOwnerPolicyBinding
from apps.account.domain.account_owner_assignment_actor_authority_source_v3 import (
    AccountOwnerAssignmentActorAuthoritySourceV3,
)
from apps.account.domain.owner_tenant_authority_v3 import OwnerTenantAuthorityV3
from apps.account.infrastructure.account_authority_generation import (
    current_account_authority_generation,
)
from apps.account.infrastructure.account_authority_shadow_scanner import (
    AccountAuthorityCurrentGraphReaderV3,
    AccountAuthorityShadowScannerV3,
    _read_database_clock_timestamp,
)
from apps.account.infrastructure.account_owner_assignment_actor_authority_source_v3_repository import (
    DjangoAccountOwnerAssignmentActorAuthoritySourceV3Repository,
)
from apps.account.infrastructure.owner_tenant_authority_v3_repository import (
    DjangoOwnerTenantAuthorityV3Repository,
)
from apps.account.owner_tenant_authority_v3_composition import (
    build_owner_tenant_authority_v3_facade,
)


@dataclass(frozen=True, slots=True)
class AccountSystemAuditOwnerTenantAuthorityV3Reader:
    """Read the complete V3 authority graph for the exact configured selectors."""

    actor_source_id: str
    actor_source_version: str
    actor_content_hash: str
    physical_row_provider: ExactPhysicalSimulatedAccountRowV2Provider
    database_alias: str = "default"

    def __post_init__(self) -> None:
        """Validate server-owned selectors before any storage access."""

        for name in ("actor_source_id", "actor_source_version"):
            _token(getattr(self, name), name)
        _digest(self.actor_content_hash, "actor_content_hash")
        _alias(self.database_alias)
        provider_uow = getattr(self.physical_row_provider, "unit_of_work_key", None)
        if provider_uow != f"django:{self.database_alias}":
            raise ValueError("physical row provider must use the audit database alias")
        for method in (
            "get_exact_final",
            "get_exact_current",
            "lock_current_sources",
            "lock_current_sources_for_read",
        ):
            if not callable(getattr(self.physical_row_provider, method, None)):
                raise TypeError(f"physical row provider must expose {method}")

    def execute(
        self,
        command: GetCurrentOwnerTenantAuthorityV3Command,
    ) -> CurrentOwnerTenantAuthorityV3 | None:
        """Return one fully revalidated V3 observation without request-derived identity."""

        if type(command) is not GetCurrentOwnerTenantAuthorityV3Command:
            raise TypeError("command must be exact GetCurrentOwnerTenantAuthorityV3Command")
        command.__post_init__()
        connection = connections[self.database_alias]
        if connection.vendor == "postgresql" and not connection.in_atomic_block:
            return AccountAuthorityShadowScannerV3(
                actor_source_id=self.actor_source_id,
                actor_source_version=self.actor_source_version,
                actor_content_hash=self.actor_content_hash,
                physical_row_provider=self.physical_row_provider,
                using=self.database_alias,
            ).read_current_snapshot(command)

        generation = current_account_authority_generation(
            using=self.database_alias, connection=connection
        )
        if generation is not None:
            graph = AccountAuthorityCurrentGraphReaderV3(
                actor_source_id=self.actor_source_id,
                actor_source_version=self.actor_source_version,
                actor_content_hash=self.actor_content_hash,
                physical_row_provider=self.physical_row_provider,
                using=self.database_alias,
                transaction_mode="generation_fenced_read_committed_read_write",
            ).read(command, generation=generation)
            current = graph.authority
            if current is None:
                return None
            finished = _read_database_clock_timestamp(connection, self.database_alias)
            return current if graph.checked_at <= finished < current.valid_until else None

        # Without a generation fence, retain the original source locks through commit.
        authority = self._sealed_authority(command)
        if authority is None:
            return None
        actor = self._actor_principal_material()
        if actor is None:
            return None
        if (
            actor.actor_id != authority.actor_id
            or actor.user_id != authority.actor_user_id
            or actor.is_authenticated is not True
            or actor.is_active is not True
            or actor.is_staff is not True
            or actor.rbac_role != "admin"
        ):
            return None
        principal = AuthenticatedAccountPrincipalV3(
            principal_id=actor.principal_id,
            user_id=actor.user_id,
            authentication_context_hash=actor.authentication_context_content_hash,
            authenticated_at=actor.principal_authenticated_at,
            valid_until=actor.principal_valid_until,
        )
        policy = authority.policy
        binding = SingleOwnerPolicyBinding(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            expected_content_hash=policy.content_hash,
            tenant_id=policy.tenant_id,
            owner_id=policy.owner_id,
            account_namespace=policy.account_namespace,
            account_id=policy.account_id,
        )
        facade = build_owner_tenant_authority_v3_facade(
            principal=principal,
            policy_binding=binding,
            actor_source_id=self.actor_source_id,
            actor_source_version=self.actor_source_version,
            actor_source_content_hash=self.actor_content_hash,
            validity_period=timedelta(seconds=1),
            physical_row_provider=self.physical_row_provider,
            using=self.database_alias,
        )
        return facade.get_current(command)

    def _sealed_authority(
        self,
        command: GetCurrentOwnerTenantAuthorityV3Command,
    ) -> OwnerTenantAuthorityV3 | None:
        """Read provisional selectors before the lock-bound canonical current read."""

        repository = DjangoOwnerTenantAuthorityV3Repository(using=self.database_alias)
        record = repository.get_provisional_winner(
            authority_id=command.authority_id,
            authority_version=command.authority_version,
            expected_content_hash=command.expected_content_hash,
            as_of=repository.now(),
        )
        if record is None:
            return None
        if type(record) is not PersistedOwnerTenantAuthorityV3:
            raise TypeError("owner tenant authority v3 record type substitution")
        record.__post_init__()
        authority = record.authority
        if (
            authority.authority_id,
            authority.authority_version,
            authority.content_hash,
        ) != (
            command.authority_id,
            command.authority_version,
            command.expected_content_hash,
        ):
            return None
        return authority

    def _actor_principal_material(self) -> AccountOwnerAssignmentActorAuthoritySourceV3 | None:
        """Restore exact original principal clocks, granting no current authority.

        The complete V3 facade independently revalidates current actor/raw
        heads, role, policy, assignment, physical source and final clocks under
        its locks. A second standalone current read here adds no authority.
        """

        repository = DjangoAccountOwnerAssignmentActorAuthoritySourceV3Repository(
            using=self.database_alias
        )
        reader = GetExactAccountOwnerAssignmentActorAuthoritySourceV3(repository=repository)
        source = reader.execute(
            GetExactAccountOwnerAssignmentActorAuthoritySourceV3Command(
                source_id=self.actor_source_id,
                source_version=self.actor_source_version,
                expected_content_hash=self.actor_content_hash,
                as_of=repository.now(),
            )
        )
        if source is not None and type(source) is not AccountOwnerAssignmentActorAuthoritySourceV3:
            raise TypeError("actor authority source v3 type substitution")
        return source


def _token(value: object, name: str) -> None:
    """Require one bounded canonical selector token."""

    if (
        type(value) is not str
        or not value
        or value.strip() != value
        or len(value) > 192
        or any(character.isspace() for character in value)
    ):
        raise ValueError(f"{name} must be a bounded canonical token")


def _digest(value: object, name: str) -> None:
    """Require one complete lowercase SHA-256 digest."""

    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _alias(value: object) -> None:
    """Require one exact bounded database alias."""

    if (
        type(value) is not str
        or not value
        or value.strip() != value
        or len(value) > 64
        or any(character.isspace() for character in value)
    ):
        raise ValueError("database_alias must be one exact database alias")


__all__ = ["AccountSystemAuditOwnerTenantAuthorityV3Reader"]
