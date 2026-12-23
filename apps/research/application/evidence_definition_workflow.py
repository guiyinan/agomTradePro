"""Display-only definition submission and exact, revocable read scopes."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256

from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecConflict,
    EvidenceOperatorSpecUnavailable,
)
from apps.research.application.evidence_scope_source_v1_lifecycle import (
    EvidenceScopeSourceV1LifecycleRepository,
    EvidenceScopeSourceV1Observation,
    IssueEvidenceScopeSourceV1,
    IssueEvidenceScopeSourceV1Command,
)
from apps.research.domain.evidence_contracts import (
    ArtifactRef,
    ClaimKind,
    DecisionPermission,
    DependencyFlag,
    EvidenceOperatorSpec,
    MethodKind,
)
from apps.research.domain.evidence_scope_source_v1 import EvidenceScopeSourceV1


def is_catalog_version(version: str) -> bool:
    """Identify the reserved content-addressed submission format."""
    return re.fullmatch(r"v1-[0-9a-f]{64}", version) is not None


@dataclass(frozen=True, slots=True)
class SubmitDefinition:
    """Business inputs only. Server owns identity, timestamps and permission ceiling."""

    operator_id: str
    operator_version: str
    research_family: str
    output_artifact_type: str
    claim_kind: ClaimKind
    method_kind: MethodKind
    required_input_roles: tuple[str, ...]
    dependency_flags: frozenset[DependencyFlag]
    requires_track_record: bool
    valid_until: datetime | None

    def materialize(
        self,
        *,
        now: datetime,
        existing: EvidenceOperatorSpec | None,
        catalog_lifetime: timedelta | None = None,
    ) -> EvidenceOperatorSpec:
        """Reconstruct an immutable retry using only the winner's original clock."""
        start = existing.activated_at if existing else now
        expiry = self.valid_until
        if is_catalog_version(self.operator_version):
            if expiry is not None or catalog_lifetime is None:
                raise EvidenceOperatorSpecConflict("Server lifetime required")
            try:
                expiry = start + catalog_lifetime
            except OverflowError as exc:
                raise EvidenceOperatorSpecConflict("Invalid definition lifetime") from exc
        if type(self.requires_track_record) is not bool or expiry is None or expiry <= now:
            raise EvidenceOperatorSpecConflict("Invalid declaration or expiration")
        spec = EvidenceOperatorSpec.create(
            operator_id=self.operator_id,
            operator_version=self.operator_version,
            research_family=self.research_family,
            output_artifact_type=self.output_artifact_type,
            claim_kind=self.claim_kind,
            method_kind=self.method_kind,
            required_input_roles=self.required_input_roles,
            dependency_flags=self.dependency_flags,
            maximum_permission=DecisionPermission.DISPLAY_ONLY,
            requires_track_record=self.requires_track_record,
            activated_at=start,
            valid_until=expiry,
        )
        if existing is not None and existing != spec:
            raise EvidenceOperatorSpecConflict(
                "Version already registered with different semantics"
            )
        return spec


@dataclass(frozen=True, slots=True)
class ReadBinding:
    """Exact account decision and canonical artifact from locked server sources."""

    authority_hash: str
    owner_id: str
    tenant_id: str
    actor_id: str
    account_id: str
    artifact: ArtifactRef
    valid_until: datetime

    @property
    def source_id(self) -> str:
        """Use the same chain for all attempts to grant this decision and artifact."""
        return sha256(
            ("research:read:v3:" + self.authority_hash + ":" + self.artifact.content_hash).encode()
        ).hexdigest()

    def same_target(self, source: EvidenceScopeSourceV1) -> bool:
        """Reject substitution and leases exceeding their parent."""
        return (
            source.source_id == self.source_id
            and source.owner_id == self.owner_id
            and source.tenant_id == self.tenant_id
            and source.actor_id == self.actor_id
            and source.account_id == self.account_id
            and source.artifact == self.artifact
            and source.valid_until <= self.valid_until
        )

    def matches(self, source: EvidenceScopeSourceV1, now: datetime) -> bool:
        """Only an exact live grant allows reading."""
        return self.same_target(source) and source.is_current_at(now)


@dataclass(frozen=True, slots=True)
class _Observation:
    binding: ReadBinding
    unit_of_work_key: str
    observed_at: datetime

    def build(self) -> EvidenceScopeSourceV1Observation:
        item = self.binding
        return EvidenceScopeSourceV1Observation(
            observation_id=item.source_id,
            observation_version=item.authority_hash,
            owner_id=item.owner_id,
            tenant_id=item.tenant_id,
            account_id=item.account_id,
            actor_id=item.actor_id,
            artifact=item.artifact,
            status="active",
            recorded_at=self.observed_at,
            valid_until=item.valid_until,
        )

    def get_exact_current(
        self,
        *,
        observation_id: str,
        observation_version: str,
        expected_content_hash: str,
        as_of: datetime,
    ) -> EvidenceScopeSourceV1Observation | None:
        """Resolve solely from the enclosing current-authority callback."""
        o = self.build()
        if (o.observation_id, o.observation_version, o.content_hash) != (
            observation_id,
            observation_version,
            expected_content_hash,
        ):
            return None
        return o if o.is_current_at(as_of) else None


def change_read_scope(
    repository: EvidenceScopeSourceV1LifecycleRepository,
    binding: ReadBinding,
    *,
    revoke_hash: str | None,
) -> EvidenceScopeSourceV1:
    """Issue exactly one read grant or append a terminal successor under CAS."""
    with repository.atomic():
        now = repository.now()
        head = repository.get_current_head(source_id=binding.source_id, as_of=now)
        if head is not None and head.status == "revoked":
            if (
                revoke_hash is not None
                and head.supersedes_content_hash == revoke_hash
                and binding.same_target(head)
            ):
                return head
            raise EvidenceOperatorSpecUnavailable("Revoked scope")
        if head is not None and not binding.matches(head, now):
            raise EvidenceOperatorSpecUnavailable("Stale scope")
        if revoke_hash is not None:
            if not head or head.content_hash != revoke_hash:
                raise EvidenceOperatorSpecConflict("Head changed")
            revoked = replace(
                head,
                source_version="revoked",
                status="revoked",
                recorded_at=now,
                root_claim_hash=None,
                supersedes_content_hash=head.content_hash,
                content_hash="",
                identity_hash="",
            )
            return repository.append(
                revoked, expected_predecessor_hash=revoke_hash, recorded_at=now
            )
        if head is not None:
            return head
        if binding.valid_until <= now:
            raise EvidenceOperatorSpecUnavailable("Expired authority")
        provider = _Observation(binding, repository.unit_of_work_key, now)
        o = provider.build()
        return IssueEvidenceScopeSourceV1(
            observation_provider=provider,
            repository=repository,
            validity_period=binding.valid_until - now,
        ).execute(
            IssueEvidenceScopeSourceV1Command(
                binding.source_id, "grant", o.observation_id, o.observation_version, o.content_hash
            )
        )
