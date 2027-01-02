"""Composition root for reopening and activating one approved Q3 financial group.

All functions here compose the existing native evidence reader, account-fenced
activation repository and read-only publication path. No function edits a pointer,
invents an approval or substitutes a test authority.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from apps.data_center.application.financial_market_date_rehearsal import (
    MarketDateRead,
    MarketNativePair,
)
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_research_financial import (
    ResearchFinancialAccess,
    ResearchFinancialAuthority,
    ResearchFinancialRelease,
)
from apps.data_center.application.publication_activation import (
    PublicationActivationAuditWriter,
    PublicationActivationAuthorityFence,
)
from apps.data_center.domain.control_plane import CanonicalPublication
from apps.data_center.domain.financial_currency_attribution import BalanceCurrencyAttributionPolicy
from apps.data_center.domain.financial_market_dates import (
    MarketCalendar,
    MarketDateFact,
    MarketFiling,
)
from apps.data_center.domain.financial_scope_discovery import (
    FinancialScopeDiscoveryCandidate,
)
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY as DATASET
from apps.data_center.domain.numeric_tolerance import NumericTolerancePolicyV2
from apps.data_center.infrastructure.financial_market_date_reader import (
    DjangoMarketDateEvidenceReader,
)
from apps.data_center.infrastructure.financial_publication_capacity_runtime import (
    DjangoFinancialScopeCapacityBindingSource,
)
from apps.data_center.infrastructure.publication_activation_repository import (
    DjangoPublicationActivationRepository,
)
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from apps.data_center.infrastructure.research_financial_calendar import research_calendar


@dataclass(frozen=True, slots=True)
class RetainedResearchFinancialEvidence:
    """Original retained review inputs from which a cutoff-bound MarketDateRead is rebuilt."""

    index: Path
    discovery: FinancialScopeDiscoveryCandidate
    matrix: NumericTolerancePolicyV2
    facts: tuple[MarketDateFact, ...]
    pairs: tuple[MarketNativePair, ...]
    reviewed_filings: tuple[tuple[MarketFiling, Path], ...]
    resolution_calendars: tuple[MarketCalendar, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.index, Path)
            or not self.index.is_absolute()
            or type(self.discovery) is not FinancialScopeDiscoveryCandidate
            or type(self.matrix) is not NumericTolerancePolicyV2
            or type(self.facts) is not tuple
            or len(self.facts) != 140
            or type(self.pairs) is not tuple
            or len(self.pairs) != 14
            or type(self.reviewed_filings) is not tuple
            or len(self.reviewed_filings) != 14
            or type(self.resolution_calendars) is not tuple
        ):
            raise ValueError("Incomplete retained research financial evidence")
        self.discovery.__post_init__()
        self.matrix.__post_init__()
        for pair in self.pairs:
            if type(pair) is not MarketNativePair:
                raise ValueError("Retained market native pair is malformed")
            pair.plan.__post_init__()
            pair.evidence.__post_init__()
        codes = {filing.asset_code for filing, _ in self.reviewed_filings}
        paths = tuple(path for _, path in self.reviewed_filings)
        if (
            len(codes) != 14
            or len(set(paths)) != len(paths)
            or any(not isinstance(path, Path) or path.is_symlink() for path in paths)
        ):
            raise ValueError("Retained issuer filings or listing paths differ")


def open_research_financial_access(
    release: ResearchFinancialRelease,
    authority: ResearchFinancialAuthority,
    retained: RetainedResearchFinancialEvidence,
    *,
    cutoff: datetime,
    calendars: tuple[CurrentPublishedExchangeCalendar, ...],
    balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
) -> ResearchFinancialAccess:
    """Rebuild and DB-verify a MarketDateRead at cutoff under the independent F reader.

    Must be called on the restricted F reader's default connection in autocommit
    mode. Original resolution calendars and evidence clocks are preserved; only
    the live current calendars and knowledge cutoff move to the read cutoff.
    """
    if (
        type(release) is not ResearchFinancialRelease
        or type(retained) is not RetainedResearchFinancialEvidence
        or type(cutoff) is not datetime
        or cutoff.tzinfo is None
        or cutoff.utcoffset() is None
        or type(calendars) is not tuple
        or len(calendars) != 2
        or not callable(getattr(authority, "reopen", None))
    ):
        raise ValueError("Explicit research financial release, evidence and cutoff required")
    release.__post_init__()
    retained.__post_init__()
    cutoff_utc = cutoff.astimezone(UTC)
    scope = release.scope
    exchanges = {calendar.record.seal.exchange for calendar in calendars}
    if exchanges != {"SSE", "SZSE"} or any(
        type(calendar) is not CurrentPublishedExchangeCalendar or calendar.as_of != cutoff_utc
        for calendar in calendars
    ):
        raise ValueError("Current calendars do not belong to the exact research cutoff")
    policy = PublicationPolicyRepository().get_active(DATASET)
    if policy is None:
        raise ValueError("Active financial publication policy is unavailable")
    run_id = UUID(release.request.audit_observation.run_id)
    reader = DjangoMarketDateEvidenceReader(
        DjangoFinancialScopeCapacityBindingSource(
            isolation_attestation_sha256=release.capacity.isolation_attestation_sha256
        ),
        index=retained.index,
        index_sha256=release.index_sha256,
        discovery_manifest_sha256=release.discovery_manifest_sha256,
        run_id=run_id,
        reviewed_filings=retained.reviewed_filings,
        balance_currency_policy=balance_currency_policy,
    )
    ordered_calendars = tuple(
        MarketCalendar(c.record, c.pointer)
        for c in sorted(calendars, key=lambda item: item.record.seal.exchange)
    )
    read = MarketDateRead(
        binding=release.capacity,
        scope=retained.discovery,
        active_codes=scope.codes,
        active_policy=policy,
        matrix=retained.matrix,
        run_id=run_id,
        as_of=cutoff_utc,
        filings=tuple(filing for filing, _ in retained.reviewed_filings),
        facts=retained.facts,
        calendars=ordered_calendars,
        pairs=retained.pairs,
        reader=reader,
        resolution_calendars=retained.resolution_calendars,
    )
    access = ResearchFinancialAccess(release, authority, read)
    with research_calendar(scope.book.digest, scope.reader_role):
        backend = reader.reopen(read)
        _require_reader_session(backend.role, backend.session_role, scope.reader_role)
        access.candidate()
    return access


def _require_reader_session(role: object, session_role: object, expected: str) -> None:
    if role != expected or session_role != expected:
        raise ValueError("Research financial evidence reader opened on a non-reader login")


def activate_research_financial(
    access: ResearchFinancialAccess,
    *,
    audit_writer: PublicationActivationAuditWriter,
    authority_fence: PublicationActivationAuthorityFence,
    authority_proof: object,
) -> CanonicalPublication:
    """Activate the approved Q3 candidate through the standard Account-fenced repository."""
    if (
        type(access) is not ResearchFinancialAccess
        or audit_writer is None
        or authority_fence is None
    ):
        raise ValueError("Typed Q3 access, audit writer and authority fence are required")
    repository = DjangoPublicationActivationRepository(research_financial=access)
    return repository.activate_candidate(
        access.release.request,
        audit_writer=audit_writer,
        authority_fence=authority_fence,
        authority_proof=authority_proof,
    )


__all__ = [
    "RetainedResearchFinancialEvidence",
    "activate_research_financial",
    "open_research_financial_access",
]
