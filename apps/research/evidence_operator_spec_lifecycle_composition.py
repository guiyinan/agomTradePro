"""Research-owned composition for approved Evidence operator specifications."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from apps.research.application.evidence_operator_spec_lifecycle import (
    ActivateEvidenceOperatorSpec,
    ExactEvidenceOperatorSpecDefinitionProvider,
    GetActiveOperatorSpec,
    GetExactActivatedOperatorSpec,
    RiskCenterEvidenceOperatorSpecApprovalQuery,
)
from apps.research.domain.evidence_operator_spec_lifecycle import ActivatedEvidenceOperatorSpec
from apps.research.infrastructure.evidence_operator_spec_definition_provider import (
    DjangoEvidenceOperatorSpecDefinitionProvider,
)
from apps.research.infrastructure.evidence_operator_spec_lifecycle_repository import (
    DjangoEvidenceOperatorSpecLifecycleRepository,
)


@dataclass(frozen=True, slots=True)
class DjangoEvidenceOperatorSpecRuntime:
    """ID-only activation plus exact/PIT reads for one database alias."""

    activate: ActivateEvidenceOperatorSpec
    get_exact: GetExactActivatedOperatorSpec
    get_active: GetActiveOperatorSpec


def build_django_evidence_operator_spec_runtime(
    *,
    definition_provider: ExactEvidenceOperatorSpecDefinitionProvider,
    approval_query: RiskCenterEvidenceOperatorSpecApprovalQuery,
    using: str = "default",
) -> DjangoEvidenceOperatorSpecRuntime:
    """Wire Research activation to an injected approval facade.

    The approval owner is deliberately injected at the composition boundary so
    Research does not statically depend on Risk Center.  A higher-level
    composition root must provide the same-alias, exact-read adapter.
    """

    research_repository = DjangoEvidenceOperatorSpecLifecycleRepository(using=using)
    return DjangoEvidenceOperatorSpecRuntime(
        activate=ActivateEvidenceOperatorSpec(
            definition_provider=definition_provider,
            approval_query=approval_query,
            store=research_repository,
        ),
        get_exact=GetExactActivatedOperatorSpec(research_repository),
        get_active=GetActiveOperatorSpec(research_repository),
    )


def lock_evidence_operator_spec(*, operator_id: str, using: str) -> None:
    """Hold the operator transaction lock through the enclosing commit."""
    DjangoEvidenceOperatorSpecLifecycleRepository(using=using).lock_operator(operator_id)


def read_definition_activation(
    *, operator_id: str, operator_version: str, as_of: datetime, using: str
) -> ActivatedEvidenceOperatorSpec | None:
    """Return an immutable activation for a review boundary, even if superseded."""
    return DjangoEvidenceOperatorSpecLifecycleRepository(using=using).get_exact(
        operator_id=operator_id, operator_version=operator_version, as_of=as_of
    )


def active_definition(
    *, operator_id: str, as_of: datetime, using: str
) -> ActivatedEvidenceOperatorSpec:
    """Require the current approved chain head under the requested database alias."""
    return DjangoEvidenceOperatorSpecLifecycleRepository(using=using).get_active(
        operator_id=operator_id, as_of=as_of
    )


def build_evidence_operator_spec_definition_provider(
    *,
    using: str = "default",
) -> ExactEvidenceOperatorSpecDefinitionProvider:
    """Build the trusted Research definition reader on one explicit alias."""

    return DjangoEvidenceOperatorSpecDefinitionProvider(using=using)


__all__ = [
    "DjangoEvidenceOperatorSpecRuntime",
    "lock_evidence_operator_spec",
    "build_django_evidence_operator_spec_runtime",
    "build_evidence_operator_spec_definition_provider",
]
