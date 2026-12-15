"""Fail-closed composition for independent financial source-time verification."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError

from apps.data_center.application.financial_source_time_verifier import (
    FinancialSourceTimeAuditReader,
    FinancialSourceTimeContractMatcher,
    FinancialSourceTimeEvidenceVerifier,
)
from apps.data_center.domain.entities import ProviderConfig
from apps.data_center.domain.financial_source_evidence import FinancialFactDecisionEvidence
from apps.data_center.domain.financial_source_time_contract import (
    FinancialSourceTimeContractIdentity,
    FinancialSourceTimeMatchContract,
)
from apps.data_center.infrastructure.financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from apps.data_center.infrastructure.financial_response_body_store import (
    FinancialResponseBodyStore,
)
from apps.data_center.infrastructure.financial_source_time_audit import (
    DjangoFinancialSourceTimeAuditReader,
    StrictFinancialSourceTimeAuditLinkVerifier,
)
from apps.data_center.infrastructure.financial_source_time_body_store import (
    FinancialSourceTimeBodyStore,
)
from apps.data_center.infrastructure.financial_source_time_contract_registry import (
    load_financial_source_time_contract_registry,
)
from apps.data_center.infrastructure.financial_source_time_matchers import (
    AkshareNoticeDateSourceTimeMatcher,
    akshare_notice_date_match_contract,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.s6_rehearsal_artifact_root import (
    validate_s6_rehearsal_artifact_root,
)
from core.exceptions import DataFetchError

_AKSHARE_NOTICE_DATE_CONTRACT = akshare_notice_date_match_contract()

_MATCHERS: dict[FinancialSourceTimeContractIdentity, FinancialSourceTimeContractMatcher] = {
    _AKSHARE_NOTICE_DATE_CONTRACT.identity: AkshareNoticeDateSourceTimeMatcher(),
}


def _resolve_contract_matcher(
    contract: FinancialSourceTimeMatchContract,
) -> FinancialSourceTimeContractMatcher | None:
    """Resolve only a matcher registered for the exact governed contract identity."""

    return _MATCHERS.get(contract.identity)


def verify_retained_financial_source_time_evidence(
    decision_evidence: FinancialFactDecisionEvidence,
    *,
    artifact_storage_root: Path | None = None,
) -> bool:
    """Verify both encrypted artifacts and audits under an active parser contract.

    The matcher table carries only the AKShare date-only matcher bound to its
    exact governed contract identity, and the checked-in registry still
    requires owner approval. The function is injected into every canonical
    write/publication path so those paths share one fail-closed boundary.
    """

    return _verify_source_time_evidence(
        decision_evidence,
        environment=None,
        expected_provider_id=None,
        artifact_storage_root=artifact_storage_root,
    )


def verify_provider_financial_source_time_evidence(
    provider: ProviderConfig,
    evidence: FinancialFactDecisionEvidence,
    *,
    artifact_storage_root: Path | None = None,
    expected_run_id: UUID | None = None,
) -> bool:
    """Bind logical source identity and both audits to one active provider row."""

    request_provider = evidence.artifact_reference.evidence.request_scope.provider_name
    if (
        not isinstance(provider, ProviderConfig)
        or provider.id is None
        or isinstance(provider.id, bool)
        or provider.id <= 0
        or provider.is_active is not True
        or provider.source_type != request_provider
    ):
        return False
    if artifact_storage_root is None:
        return _verify_source_time_evidence(
            evidence,
            environment=None,
            expected_provider_id=int(provider.id),
            expected_run_id=expected_run_id,
        )
    return _verify_source_time_evidence(
        evidence,
        environment=None,
        expected_provider_id=int(provider.id),
        artifact_storage_root=artifact_storage_root,
        expected_run_id=expected_run_id,
    )


def _verify_source_time_evidence(
    decision_evidence: FinancialFactDecisionEvidence,
    *,
    environment: str | None,
    expected_provider_id: int | None,
    artifact_storage_root: Path | None = None,
    expected_run_id: UUID | None = None,
    seed_audits: FinancialSourceTimeAuditReader | None = None,
) -> bool:
    """Build and execute the shared read-only verifier implementation."""

    try:
        witness = decision_evidence.source_time_witness
        if witness is None:
            return False
        registry = load_financial_source_time_contract_registry(
            Path(settings.BASE_DIR) / "governance" / "financial_source_time_match_contracts.json"
        )
        provider_name = decision_evidence.artifact_reference.evidence.request_scope.provider_name
        contract = registry.get(
            provider_name=provider_name,
            contract_id=witness.governed_match_contract_id,
            contract_version=witness.governed_match_contract_version,
            contract_sha256=witness.governed_match_contract_sha256,
        )
        if contract is None:
            return False
        matcher = _resolve_contract_matcher(contract)
        if matcher is None:
            return False
        runtime = resolve_financial_response_artifact_config(environment=environment)
        if runtime is None:
            return False
        if artifact_storage_root is not None:
            runtime = replace(
                runtime,
                root=validate_s6_rehearsal_artifact_root(
                    artifact_storage_root,
                    protected_root=runtime.root,
                ),
            )
        financial_store = FinancialResponseBodyStore(
            runtime.root,
            encryption_key=runtime.encryption_key,
            encryption_key_ref=runtime.encryption_key_ref,
            encryption_key_version=runtime.encryption_key_version,
            max_body_bytes=runtime.max_body_bytes,
        )
        source_time_store = FinancialSourceTimeBodyStore(
            runtime.root,
            encryption_key=runtime.encryption_key,
            encryption_key_ref=runtime.encryption_key_ref,
            encryption_key_version=runtime.encryption_key_version,
            max_body_bytes=runtime.max_body_bytes,
        )
        audit_reader = (
            DjangoFinancialSourceTimeAuditReader(RawAuditRepository())
            if seed_audits is None
            else seed_audits
        )
        verifier = FinancialSourceTimeEvidenceVerifier(
            financial_body_reader=financial_store.read,
            source_time_body_reader=source_time_store.read,
            audit_reader=audit_reader,
            contract_reader=registry,
            audit_link_verifier=StrictFinancialSourceTimeAuditLinkVerifier(
                expected_provider_id=expected_provider_id
            ),
            matcher=matcher,
        )
        return verifier.verify(
            decision_evidence,
            expected_run_id=expected_run_id,
        )
    except (DatabaseError, DataFetchError, LookupError, OSError, TypeError, ValueError):
        return False


__all__ = [
    "verify_provider_financial_source_time_evidence",
    "verify_retained_financial_source_time_evidence",
]
