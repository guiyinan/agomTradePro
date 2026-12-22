"""Authenticated request composition for exact owner-scoped Evidence reads."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TypeVar

from django.utils import timezone

from apps.account.account_actor_authority_capture_composition import (
    build_account_actor_authority_request_reader,
)
from apps.account.application.account_owner_assignment_actor_authority_source_v3 import (
    AccountOwnerAssignmentActorAuthoritySourceV3Conflict,
    AccountOwnerAssignmentActorAuthoritySourceV3Corruption,
    AccountOwnerAssignmentActorAuthoritySourceV3Unavailable,
    GetCurrentAccountOwnerAssignmentActorAuthoritySourceV3Command,
)
from apps.account.application.account_owner_assignment_actor_authority_v3 import (
    AuthenticatedAccountPrincipalV3,
)
from apps.account.application.owner_tenant_authority_v3 import (
    GetCurrentOwnerTenantAuthorityV3Command,
)
from apps.account.application.owner_tenant_authority_v3_contracts import (
    CurrentOwnerTenantAuthorityV3,
    OwnerTenantAuthorityV3Conflict,
    OwnerTenantAuthorityV3Corruption,
    OwnerTenantAuthorityV3Unavailable,
)
from apps.account.application.single_owner_actor_authority import SingleOwnerPolicyBinding
from apps.account.owner_tenant_authority_v3_composition import (
    OwnerTenantAuthorityV3Facade,
    build_owner_tenant_authority_v3_facade,
    read_provisional_owner_tenant_authority_v3,
)
from apps.audit.application.system_audit_authority_provider import (
    SystemAuditAuthorityBundleSelector,
)
from apps.audit.application.system_audit_authority_schema import SYSTEM_AUDIT_SCOPE_SCHEMA_V3
from apps.research.application.evidence_definition_workflow import ReadBinding
from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecUnavailable,
)
from apps.research.application.evidence_scope import (
    EvidenceScopeCorruption,
    EvidenceScopeUnavailable,
)
from apps.research.domain.evidence_contracts import (
    ArtifactRef,
    EvidenceEnvelope,
    EvidenceOperatorSpec,
    TrackRecordSnapshot,
)
from apps.research.domain.evidence_operator_spec_lifecycle import ActivatedEvidenceOperatorSpec
from apps.research.evidence_composition import (
    make_evidence_read_repository,
    non_enumerating_evidence_read,
    read_evidence_scope_source_head,
)
from apps.research.evidence_operator_spec_lifecycle_composition import active_definition
from apps.simulated_trading.account_physical_row_v2_composition import (
    build_account_physical_row_v2_provider,
)
from core.integration.owner_tenant_evidence_scope_v3 import (
    OwnerTenantAuthorityV3EvidenceReadFacade,
)
from core.integration.system_audit_runtime_config import (
    SystemAuditRuntimeConfigurationUnavailable,
    load_system_audit_runtime_config,
)


@dataclass(frozen=True, slots=True)
class _RequestAuthorityRuntime:
    facade: OwnerTenantAuthorityV3Facade
    command: GetCurrentOwnerTenantAuthorityV3Command


def _environment(value: str | None) -> str:
    if value is not None:
        if value not in {"development", "production"}:
            raise EvidenceScopeUnavailable("Evidence runtime environment is unsupported")
        return value
    module = str(os.environ.get("DJANGO_SETTINGS_MODULE") or "").strip()
    return "production" if module.endswith(".production") else "development"


def _load_evidence_authority_selector(*, environment: str) -> SystemAuditAuthorityBundleSelector:
    """Load the server-owned V3 selector shared with the audited request flow."""

    binding = load_system_audit_runtime_config(environment=environment)
    selector = binding.authority_selector
    if (
        binding.mode == "off"
        or selector is None
        or selector.scope_schema != SYSTEM_AUDIT_SCOPE_SCHEMA_V3
    ):
        raise EvidenceScopeUnavailable("Evidence V3 authority selector is unavailable")
    selector.__post_init__()
    return selector


def _request_authority(
    *,
    authenticated_user: object,
    selector: SystemAuditAuthorityBundleSelector,
    using: str,
) -> _RequestAuthorityRuntime | None:
    """Bind the real logged-in user to the configured actor and Owner graph."""

    user_id = getattr(authenticated_user, "pk", None)
    if (
        getattr(authenticated_user, "is_authenticated", False) is not True
        or getattr(authenticated_user, "is_active", False) is not True
        or getattr(authenticated_user, "is_staff", False) is not True
        or type(user_id) is not int
        or user_id <= 0
    ):
        return None
    physical_provider = build_account_physical_row_v2_provider(using=using)
    actor_reader = build_account_actor_authority_request_reader(
        source_id=selector.actor_source_id,
        source_version=selector.actor_source_version,
        expected_content_hash=selector.actor_content_hash,
        using=using,
    )
    actor = actor_reader.current_reader.execute(
        GetCurrentAccountOwnerAssignmentActorAuthoritySourceV3Command(
            source_id=selector.actor_source_id,
            source_version=selector.actor_source_version,
            expected_content_hash=selector.actor_content_hash,
            as_of=timezone.now(),
        )
    )
    if actor is None or actor.user_id != user_id:
        return None
    command = GetCurrentOwnerTenantAuthorityV3Command(
        authority_id=selector.scope_source_id,
        authority_version=selector.scope_source_version,
        expected_content_hash=selector.scope_content_hash,
    )
    authority = read_provisional_owner_tenant_authority_v3(
        authority_id=selector.scope_source_id,
        authority_version=selector.scope_source_version,
        expected_content_hash=selector.scope_content_hash,
        using=using,
    )
    if authority is None:
        return None
    if authority.actor_user_id != user_id or authority.actor_id != actor.actor_id:
        return None
    policy = authority.policy
    facade = build_owner_tenant_authority_v3_facade(
        principal=AuthenticatedAccountPrincipalV3(
            principal_id=actor.principal_id,
            user_id=actor.user_id,
            authentication_context_hash=actor.authentication_context_content_hash,
            authenticated_at=actor.principal_authenticated_at,
            valid_until=actor.principal_valid_until,
        ),
        policy_binding=SingleOwnerPolicyBinding(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            expected_content_hash=policy.content_hash,
            tenant_id=policy.tenant_id,
            owner_id=policy.owner_id,
            account_namespace=policy.account_namespace,
            account_id=policy.account_id,
        ),
        actor_source_id=selector.actor_source_id,
        actor_source_version=selector.actor_source_version,
        actor_source_content_hash=selector.actor_content_hash,
        validity_period=timedelta(seconds=30),
        physical_row_provider=physical_provider,
        using=using,
    )
    return _RequestAuthorityRuntime(facade=facade, command=command)


def operator_read_binding(
    current: CurrentOwnerTenantAuthorityV3, active: ActivatedEvidenceOperatorSpec
) -> ReadBinding:
    """Derive read-only scope facts from the sealed authority and approved artifact."""
    a = current.authority
    return ReadBinding(
        a.content_hash,
        a.owner_id,
        a.tenant_id,
        a.actor_id,
        a.account_id,
        active.operator_spec.artifact_ref,
        min(
            a.valid_until,
            a.assignment.valid_until,
            a.policy.valid_until,
            active.operator_spec.valid_until,
            active.approval.valid_until,
        ),
    )


_Result = TypeVar("_Result")


@dataclass(frozen=True, slots=True)
class _RequestBoundAuthorityReader:
    facade: OwnerTenantAuthorityV3Facade
    selector: SystemAuditAuthorityBundleSelector
    environment: str
    operator_artifact: ArtifactRef | None
    using: str

    @property
    def unit_of_work_key(self) -> str:
        """Expose the same locked source alias."""
        return self.facade.unit_of_work_key

    def _allowed(self, current: CurrentOwnerTenantAuthorityV3) -> bool:
        if self.operator_artifact is None:
            return True
        now = timezone.now()
        try:
            active = active_definition(
                operator_id=self.operator_artifact.artifact_id, as_of=now, using=self.using
            )
        except EvidenceOperatorSpecUnavailable:
            return False
        if active.operator_spec.artifact_ref != self.operator_artifact:
            return False
        binding = operator_read_binding(current, active)
        head = read_evidence_scope_source_head(
            source_id=binding.source_id, as_of=now, using=self.using
        )
        return head is not None and binding.matches(head, timezone.now())

    def with_current(
        self,
        command: GetCurrentOwnerTenantAuthorityV3Command,
        operation: Callable[[CurrentOwnerTenantAuthorityV3], _Result],
    ) -> _Result | None:
        """A past PIT selector cannot revive an expired, replaced or revoked grant."""

        def guarded(current: CurrentOwnerTenantAuthorityV3) -> _Result | None:
            if not self._allowed(current):
                return None
            value = operation(current)
            return value if self._allowed(current) else None

        value = self.facade.with_current(command, guarded)
        if value is None:
            return None
        # The locked account graph may still be valid after the runtime profile
        # has switched to another actor or scope. Recheck outside its snapshot.
        try:
            selected = _load_evidence_authority_selector(environment=self.environment)
        except (EvidenceScopeUnavailable, SystemAuditRuntimeConfigurationUnavailable):
            return None
        return value if selected == self.selector else None


def _scoped_reader(
    *,
    authenticated_user: object,
    artifact: ArtifactRef,
    using: str,
    environment: str | None,
    operator: bool = False,
) -> OwnerTenantAuthorityV3EvidenceReadFacade | None:
    """Build one artifact-bound reader under the configured V3 authority."""

    try:
        resolved_environment = _environment(environment)
        selector = _load_evidence_authority_selector(environment=resolved_environment)
    except (EvidenceScopeUnavailable, SystemAuditRuntimeConfigurationUnavailable):
        return None
    # The preliminary Account lookup runs before the protected with_current
    # callback. Apply the same denial contract to failures at either stage.
    try:
        authority = _request_authority(
            authenticated_user=authenticated_user,
            selector=selector,
            using=using,
        )
    except (
        AccountOwnerAssignmentActorAuthoritySourceV3Corruption,
        OwnerTenantAuthorityV3Corruption,
    ) as exc:
        raise EvidenceScopeCorruption("Evidence authority source is corrupt") from exc
    except (
        AccountOwnerAssignmentActorAuthoritySourceV3Conflict,
        AccountOwnerAssignmentActorAuthoritySourceV3Unavailable,
        OwnerTenantAuthorityV3Conflict,
        OwnerTenantAuthorityV3Unavailable,
    ):
        return None
    if authority is None:
        return None
    return OwnerTenantAuthorityV3EvidenceReadFacade(
        authority_reader=_RequestBoundAuthorityReader(
            facade=authority.facade,
            selector=selector,
            environment=resolved_environment,
            operator_artifact=artifact if operator else None,
            using=using,
        ),
        evidence_reader=make_evidence_read_repository(using=using),
        authority_command=authority.command,
        server_bound_artifacts=frozenset({artifact}),
        scope_ttl=timedelta(seconds=30),
        using=using,
    )


@non_enumerating_evidence_read
def read_owner_scoped_operator_spec(
    *,
    authenticated_user: object,
    operator_id: str,
    operator_version: str,
    expected_content_hash: str,
    as_of: datetime,
    using: str = "default",
    environment: str | None = None,
) -> EvidenceOperatorSpec | None:
    """Read one exact canonical spec under a request-local V3 Owner scope."""

    repository = make_evidence_read_repository(using=using)
    canonical = repository.get_operator_spec(
        operator_id=operator_id,
        operator_version=operator_version,
        expected_content_hash=expected_content_hash,
        as_of=as_of,
    )
    if canonical is None:
        return None
    reader = _scoped_reader(
        authenticated_user=authenticated_user,
        artifact=canonical.artifact_ref,
        operator=True,
        using=using,
        environment=environment,
    )
    if reader is None:
        return None
    return reader.get_operator_spec(
        operator_id=operator_id,
        operator_version=operator_version,
        expected_content_hash=expected_content_hash,
        evidence_as_of=as_of,
    )


@non_enumerating_evidence_read
def read_owner_scoped_track_record(
    *,
    authenticated_user: object,
    snapshot_id: str,
    snapshot_version: str,
    expected_content_hash: str,
    as_of: datetime,
    using: str = "default",
    environment: str | None = None,
) -> TrackRecordSnapshot | None:
    """Read one exact Track Record under a request-local V3 Owner scope."""

    repository = make_evidence_read_repository(using=using)
    canonical = repository.get_track_record(
        snapshot_id=snapshot_id,
        snapshot_version=snapshot_version,
        expected_content_hash=expected_content_hash,
        as_of=as_of,
    )
    if canonical is None:
        return None
    reader = _scoped_reader(
        authenticated_user=authenticated_user,
        artifact=canonical.artifact_ref,
        using=using,
        environment=environment,
    )
    if reader is None:
        return None
    return reader.get_track_record(
        snapshot_id=snapshot_id,
        snapshot_version=snapshot_version,
        expected_content_hash=expected_content_hash,
        evidence_as_of=as_of,
    )


@non_enumerating_evidence_read
def read_owner_scoped_envelope(
    *,
    authenticated_user: object,
    output_owner: str,
    output_artifact_type: str,
    output_artifact_id: str,
    output_artifact_version: str,
    expected_content_hash: str,
    as_of: datetime,
    using: str = "default",
    environment: str | None = None,
) -> EvidenceEnvelope | None:
    """Read one exact output Envelope under a request-local V3 Owner scope."""

    repository = make_evidence_read_repository(using=using)
    canonical = repository.get_envelope(
        output_owner=output_owner,
        output_artifact_type=output_artifact_type,
        output_artifact_id=output_artifact_id,
        output_artifact_version=output_artifact_version,
        expected_content_hash=expected_content_hash,
        as_of=as_of,
    )
    if canonical is None:
        return None
    reader = _scoped_reader(
        authenticated_user=authenticated_user,
        # The exact envelope key combines the output coordinates with the
        # envelope's own digest, distinct from the digest of the output.
        artifact=replace(canonical.output_artifact, content_hash=canonical.content_hash),
        using=using,
        environment=environment,
    )
    if reader is None:
        return None
    return reader.get_envelope(
        output_owner=output_owner,
        output_artifact_type=output_artifact_type,
        output_artifact_id=output_artifact_id,
        output_artifact_version=output_artifact_version,
        expected_content_hash=expected_content_hash,
        evidence_as_of=as_of,
    )


__all__ = [
    "read_owner_scoped_envelope",
    "read_owner_scoped_operator_spec",
    "read_owner_scoped_track_record",
]
