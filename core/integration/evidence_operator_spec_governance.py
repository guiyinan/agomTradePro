"""Cross-App composition for operator-spec approval and activation."""

from __future__ import annotations

from datetime import datetime

from apps.research.application.evidence_operator_spec_approval_adapter import (
    ExternalOperatorSpecApprovalProjection,
    project_operator_spec_owner_approval,
)
from apps.research.application.evidence_operator_spec_lifecycle import (
    ActivateEvidenceOperatorSpecCommand,
    EvidenceOperatorSpecOwnerApproval,
)
from apps.research.domain.evidence_operator_spec_lifecycle import (
    ActivatedEvidenceOperatorSpec,
)
from apps.research.evidence_operator_spec_lifecycle_composition import (
    build_django_evidence_operator_spec_runtime,
    build_evidence_operator_spec_definition_provider,
)
from apps.risk_center.application.evidence_operator_spec_approval import (
    EvidenceOperatorSpecApprovalDefinition,
)
from apps.risk_center.evidence_operator_spec_approval_composition import (
    EvidenceOperatorSpecApprovalWriteRuntime,
    build_evidence_operator_spec_approval_repository,
    build_evidence_operator_spec_approval_write_runtime,
)


class ResearchEvidenceOperatorSpecApprovalDefinitionProvider:
    """Project trusted Research definitions into Risk Center approval inputs."""

    __slots__ = ("_reader",)

    def __init__(self, *, using: str = "default") -> None:
        self._reader = build_evidence_operator_spec_definition_provider(using=using)

    def get_exact(
        self,
        *,
        operator_id: str,
        operator_version: str,
        as_of: datetime,
    ) -> EvidenceOperatorSpecApprovalDefinition | None:
        """Return one exact provider-owned definition without request hashes."""

        definition = self._reader.get_exact(
            operator_id=operator_id,
            operator_version=operator_version,
            as_of=as_of,
        )
        if definition is None:
            return None
        spec = definition.operator_spec
        return EvidenceOperatorSpecApprovalDefinition(
            operator_id=spec.operator_id,
            operator_version=spec.operator_version,
            definition_hash=definition.content_hash,
            supersedes_activation_hash=definition.supersedes_activation_hash,
            activated_at=spec.activated_at,
            valid_until=spec.valid_until,
        )


class RiskCenterEvidenceOperatorSpecApprovalQueryAdapter:
    """Project exact Risk Center approvals into Research activation inputs."""

    __slots__ = ("_repository",)

    def __init__(self, *, using: str = "default") -> None:
        self._repository = build_evidence_operator_spec_approval_repository(using=using)

    def get_exact(
        self,
        *,
        approval_id: str,
        approval_version: str,
        operator_id: str,
        operator_version: str,
        definition_hash: str,
        supersedes_activation_hash: str | None,
        as_of: datetime,
    ) -> EvidenceOperatorSpecOwnerApproval | None:
        """Return one current approval after exact authority and selector checks."""

        record = self._repository.get_for_definition(
            approval_id=approval_id,
            approval_version=approval_version,
            operator_id=operator_id,
            operator_version=operator_version,
            definition_hash=definition_hash,
            supersedes_activation_hash=supersedes_activation_hash,
            as_of=as_of,
        )
        if record is None:
            return None
        projection = ExternalOperatorSpecApprovalProjection(
            owner=record.owner,
            capability=record.capability,
            approval_id=record.approval_id,
            approval_version=record.approval_version,
            owner_record_hash=record.content_hash,
            operator_id=record.subject.operator_id,
            operator_version=record.subject.operator_version,
            definition_hash=record.subject.definition_hash,
            supersedes_activation_hash=record.subject.supersedes_activation_hash,
            approved_by=record.approved_by.actor_id,
            issued_at=record.issued_at,
            valid_until=record.valid_until,
        )
        return project_operator_spec_owner_approval(
            projection,
            approval_id=approval_id,
            approval_version=approval_version,
            operator_id=operator_id,
            operator_version=operator_version,
            definition_hash=definition_hash,
            supersedes_activation_hash=supersedes_activation_hash,
        )


def build_operator_spec_approval_write_runtime(
    *,
    authenticated_user: object,
    using: str = "default",
) -> EvidenceOperatorSpecApprovalWriteRuntime:
    """Wire the existing Risk Center writer to trusted Research definitions."""

    return build_evidence_operator_spec_approval_write_runtime(
        authenticated_user=authenticated_user,
        definition_provider=ResearchEvidenceOperatorSpecApprovalDefinitionProvider(using=using),
        using=using,
    )


def activate_operator_spec(
    *,
    operator_id: str,
    operator_version: str,
    approval_id: str,
    approval_version: str,
    as_of: datetime,
    using: str = "default",
) -> ActivatedEvidenceOperatorSpec:
    """Activate one exact Research definition through its Risk Center approval."""

    runtime = build_django_evidence_operator_spec_runtime(
        definition_provider=build_evidence_operator_spec_definition_provider(using=using),
        approval_query=RiskCenterEvidenceOperatorSpecApprovalQueryAdapter(using=using),
        using=using,
    )
    return runtime.activate.execute(
        ActivateEvidenceOperatorSpecCommand(
            operator_id=operator_id,
            operator_version=operator_version,
            approval_id=approval_id,
            approval_version=approval_version,
            as_of=as_of,
        )
    )


__all__ = [
    "ResearchEvidenceOperatorSpecApprovalDefinitionProvider",
    "RiskCenterEvidenceOperatorSpecApprovalQueryAdapter",
    "activate_operator_spec",
    "build_operator_spec_approval_write_runtime",
]
