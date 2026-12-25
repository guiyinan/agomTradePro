"""Composition roots for canonical Research Evidence reads.

The default owner-scoped composition remains fail-closed.  A later Account or
tenant authority root may inject a selector provider through the explicit
authorized factory; neither factory derives authority from a request or
mutable Django rows.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import wraps
from typing import ParamSpec, Protocol, TypeAlias, TypeVar

from apps.research.application.evidence_definition_workflow import (
    ReadBinding,
    SubmitDefinition,
    change_read_scope,
)
from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecConflict,
    EvidenceOperatorSpecCorruption,
    EvidenceOperatorSpecUnavailable,
)
from apps.research.application.evidence_reads import (
    EvidenceReadRepository,
    ScopedEvidenceReadFacade,
)
from apps.research.application.evidence_scope import (
    EvidenceScopeAuthorizer,
    EvidenceScopeCorruption,
    EvidenceScopeGrant,
    EvidenceScopeUnavailable,
)
from apps.research.application.evidence_scope_source_v1 import (
    GetCurrentEvidenceScopeSourceV1,
)
from apps.research.application.evidence_scope_source_v1_lifecycle import (
    EvidenceScopeSourceV1LifecycleRepository,
)
from apps.research.application.evidence_scope_source_v1_provider import (
    EvidenceScopeSourceV1Provider,
    EvidenceScopeSourceV1SelectorProvider,
)
from apps.research.domain.evidence_contracts import ArtifactRef, EvidenceOperatorSpec
from apps.research.domain.evidence_scope_source_v1 import EvidenceScopeSourceV1
from apps.research.evidence_operator_spec_lifecycle_composition import lock_evidence_operator_spec
from apps.research.infrastructure.evidence_operator_spec_definition_provider import (
    DjangoEvidenceOperatorSpecDefinitionProvider,
)

# Keep callers typed without exposing the infrastructure implementation name
# outside this composition root.  The concrete facade remains mandatory and
# fail-closed; this alias is only a boundary type for other composition roots.
OwnerScopedEvidenceReadFacade: TypeAlias = ScopedEvidenceReadFacade


class _UnitOfWorkBound(Protocol):
    @property
    def unit_of_work_key(self) -> str:
        """Return the server-side transaction identity."""


class EvidenceReadPort(EvidenceReadRepository, Protocol):
    """Public same-alias Research read port for cross-App composition roots."""

    @property
    def unit_of_work_key(self) -> str:
        """Return the Django transaction identity used by every read."""


def _django_unit_of_work_key(using: object) -> str:
    """Return one canonical Django alias key for composition validation."""

    if (
        type(using) is not str
        or not using
        or using.strip() != using
        or any(character.isspace() for character in using)
    ):
        raise ValueError("Evidence composition database alias is invalid")
    return f"django:{using}"


def _require_unit_of_work_key(
    source: _UnitOfWorkBound,
    *,
    expected: str,
    label: str,
) -> None:
    """Reject a missing or cross-alias composition participant."""

    try:
        actual = source.unit_of_work_key
    except Exception as error:
        raise ValueError(f"{label} must expose unit_of_work_key") from error
    if type(actual) is not str or actual != expected:
        raise ValueError(f"{label} must share unit of work {expected}")


class _UnwiredEvidenceScopeProvider:
    """Return no grant until an immutable owner/tenant source is composed."""

    def get_current_scope(
        self,
        *,
        artifact: ArtifactRef,
        as_of: datetime,
    ) -> EvidenceScopeGrant | None:
        """Refuse every scope request without touching mutable request state."""

        del artifact, as_of
        return None


def make_evidence_read_facade(*, using: str = "default") -> ScopedEvidenceReadFacade:
    """Build the default reader with authority fail-closed.

    The Evidence repository is constructed on the requested alias, but no
    selector issuer is installed.  Therefore a missing owner/tenant authority
    stops before the repository is queried.
    """

    from apps.research.infrastructure.evidence_repository import DjangoEvidenceRepository

    return ScopedEvidenceReadFacade(
        DjangoEvidenceRepository(using=using),
        scope_authorizer=EvidenceScopeAuthorizer(_UnwiredEvidenceScopeProvider()),
    )


_Params = ParamSpec("_Params")
_Value = TypeVar("_Value")


def non_enumerating_evidence_read(
    operation: Callable[_Params, _Value | None],
) -> Callable[_Params, _Value | None]:
    """Deny invalid exact selectors uniformly without weakening repository integrity checks."""
    from apps.research.infrastructure.evidence_repository import (
        EvidenceRepositoryCorruption,
        EvidenceRepositoryUnavailable,
    )

    @wraps(operation)
    def guarded(*args: _Params.args, **kwargs: _Params.kwargs) -> _Value | None:
        try:
            return operation(*args, **kwargs)
        except (EvidenceRepositoryCorruption, EvidenceScopeCorruption) as exc:
            logging.getLogger(__name__).warning(
                "Evidence exact identity or integrity check failed in %s (%s)",
                operation.__name__,
                type(exc).__name__,
            )
            return None
        except (EvidenceRepositoryUnavailable, EvidenceScopeUnavailable):
            return None

    return guarded


def make_evidence_read_repository(*, using: str = "default") -> EvidenceReadPort:
    """Build the public exact-read port without exposing Infrastructure to callers."""

    expected_unit = _django_unit_of_work_key(using)
    from apps.research.infrastructure.evidence_repository import DjangoEvidenceRepository

    repository = DjangoEvidenceRepository(using=using)
    _require_unit_of_work_key(
        repository,
        expected=expected_unit,
        label="Evidence repository",
    )
    return repository


def make_authorized_evidence_read_facade(
    *,
    selector_provider: EvidenceScopeSourceV1SelectorProvider,
    using: str = "default",
) -> ScopedEvidenceReadFacade:
    """Compose a reader from an injected immutable source selector provider.

    The scope-source and Evidence repositories share the same database alias.
    The injected provider must issue an exact server-owned source selector;
    this function does not inspect requests, sessions, users, tenant tables,
    or mutable profiles and does not create authority facts.
    """

    if selector_provider is None:
        raise TypeError("selector_provider is required")
    expected_unit = _django_unit_of_work_key(using)
    _require_unit_of_work_key(
        selector_provider,
        expected=expected_unit,
        label="scope selector provider",
    )
    from apps.research.infrastructure.evidence_repository import DjangoEvidenceRepository
    from apps.research.infrastructure.evidence_scope_source_v1_repository import (
        DjangoEvidenceScopeSourceV1Repository,
    )

    scope_repository = DjangoEvidenceScopeSourceV1Repository(using=using)
    _require_unit_of_work_key(
        scope_repository,
        expected=expected_unit,
        label="scope-source repository",
    )
    scope_reader = GetCurrentEvidenceScopeSourceV1(scope_repository)
    scope_provider = EvidenceScopeSourceV1Provider(
        reader=scope_reader,
        selectors=selector_provider,
    )
    evidence_repository = DjangoEvidenceRepository(using=using)
    _require_unit_of_work_key(
        evidence_repository,
        expected=expected_unit,
        label="Evidence repository",
    )
    return ScopedEvidenceReadFacade(
        evidence_repository,
        scope_authorizer=EvidenceScopeAuthorizer(scope_provider),
    )


def append_research_definition(
    command: SubmitDefinition, *, using: str, catalog_lifetime: timedelta | None = None
) -> tuple[EvidenceOperatorSpec, bool]:
    """Persist a display-only submission using the canonical private write unit."""
    from django.utils import timezone

    from apps.research.infrastructure.evidence_repository import (
        EvidenceRepositoryConflict,
        EvidenceRepositoryCorruption,
        EvidenceRepositoryUnavailable,
        _build_evidence_store,
    )

    store = _build_evidence_store(using=using)
    try:
        with store.atomic():
            lock_evidence_operator_spec(operator_id=command.operator_id, using=using)
            now = timezone.now()
            existing = DjangoEvidenceOperatorSpecDefinitionProvider(using=using).get_exact(
                operator_id=command.operator_id,
                operator_version=command.operator_version,
                as_of=now,
            )
            spec = command.materialize(
                now=now,
                existing=existing.operator_spec if existing else None,
                catalog_lifetime=catalog_lifetime,
            )
            return store.append_operator_spec(spec, recorded_at=now), existing is None
    except EvidenceRepositoryConflict as exc:
        raise EvidenceOperatorSpecConflict("Definition collision") from exc
    except EvidenceRepositoryUnavailable as exc:
        raise EvidenceOperatorSpecUnavailable("Definition unavailable") from exc
    except EvidenceRepositoryCorruption as exc:
        raise EvidenceOperatorSpecCorruption("Invalid definition") from exc


def change_definition_grant(
    binding: ReadBinding, *, revoke_hash: str | None, using: str
) -> EvidenceScopeSourceV1:
    """Translate a concurrent append into a closed application outcome."""
    from django.db import transaction

    from apps.research.infrastructure.evidence_scope_source_v1_repository import (
        EvidenceScopeSourceV1Conflict,
    )

    try:
        with transaction.atomic(using=using):
            lock_evidence_operator_spec(operator_id=binding.artifact.artifact_id, using=using)
            return change_read_scope(
                make_evidence_scope_source_v1_lifecycle_repository(using=using),
                binding,
                revoke_hash=revoke_hash,
            )
    except EvidenceScopeSourceV1Conflict as exc:
        raise EvidenceOperatorSpecConflict("Grant changed") from exc


def read_evidence_scope_source_head(
    *, source_id: str, as_of: datetime, using: str
) -> EvidenceScopeSourceV1 | None:
    """Read the final logical source, including terminal heads, for a server-side selector."""
    from apps.research.infrastructure.evidence_scope_source_v1_repository import (
        DjangoEvidenceScopeSourceV1Repository,
    )

    repository = DjangoEvidenceScopeSourceV1Repository(using=using)
    _require_unit_of_work_key(
        repository, expected=_django_unit_of_work_key(using), label="scope source"
    )
    return repository.get_current_head(source_id=source_id, as_of=as_of)


def make_evidence_scope_source_v1_lifecycle_repository(
    *, using: str = "default"
) -> EvidenceScopeSourceV1LifecycleRepository:
    """Build the private scope-source writer through the Research root.

    Only an injected, server-owned observation provider may use the returned
    repository to append a source.  Keeping the infrastructure import here
    prevents sibling App composition roots from bypassing this boundary.
    """

    expected_unit = _django_unit_of_work_key(using)
    from apps.research.infrastructure.evidence_scope_source_v1_repository import (
        _build_evidence_scope_source_v1_store,
    )

    repository = _build_evidence_scope_source_v1_store(using=using)
    _require_unit_of_work_key(
        repository,
        expected=expected_unit,
        label="scope-source lifecycle repository",
    )
    return repository


__all__ = [
    "OwnerScopedEvidenceReadFacade",
    "EvidenceReadPort",
    "make_authorized_evidence_read_facade",
    "make_evidence_read_facade",
    "make_evidence_read_repository",
    "make_evidence_scope_source_v1_lifecycle_repository",
]
