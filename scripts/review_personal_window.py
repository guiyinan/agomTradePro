"""Compare five independently retained L1 reads without issuing acceptance credit.

The caller authenticates the frozen scope and deployment, each capture's
recording time and the retained originals. No historical current pointer is
reconstructed here. Each day is replayed using its own authenticated cutoff.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from apps.data_center.domain.financial_market_dates import MarketFiling
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from scripts.review_personal_etf_close import _verify_session
from scripts.review_personal_financial import FinancialAmendmentReview, IssuerListingPass
from scripts.review_personal_l1 import (
    DailyMarketEvidence,
    FrozenResearchScope,
    FundEvidence,
    StockEvidence,
    compare_research_pool,
)


@dataclass(frozen=True, slots=True, repr=False)
class SessionReadback:
    """One sealed production capture with all independent member reads."""

    candidate: str
    scope_sha256: str
    session: date
    cutoff: datetime
    recorded_at: datetime
    reads: tuple[tuple[DailyMarketEvidence, FundEvidence | StockEvidence], ...]


@dataclass(frozen=True, slots=True)
class WindowComparison:
    """Non-identifying comparison only. Operational and isolation gates remain separate."""

    sessions: tuple[date, ...]
    fields_per_session: int
    must_not_use_for_decision: Literal[True] = field(default=True, init=False)
    days_credited: Literal[0] = field(default=0, init=False)


def _check_capture(row: SessionReadback, reviewed_at: datetime) -> None:
    if (
        type(row.session) is not date
        or type(row.cutoff) is not datetime
        or type(row.recorded_at) is not datetime
        or cn_market_date_from_observation(row.cutoff) != row.session
        or cn_market_date_from_observation(row.recorded_at) != row.session
        or not cn_market_session_close_utc(row.session)
        <= row.cutoff
        <= row.recorded_at
        <= reviewed_at
    ):
        raise ValueError("l1_window_clock")


@dataclass(slots=True)
class _WindowIdentities:
    requests: set[UUID] = field(default_factory=set)
    audits: set[str] = field(default_factory=set)
    publications: dict[str, tuple[str, date]] = field(default_factory=dict)
    listing_requests: set[str] = field(default_factory=set)

    def bind_listings(self, evidence: FundEvidence | StockEvidence) -> FundEvidence | StockEvidence:
        """Check the same audited pair consumed by the member verifier, without a second read."""
        if not isinstance(evidence, StockEvidence):
            return evidence
        report = evidence.financial

        def reopen(filing: MarketFiling, cutoff: datetime) -> FinancialAmendmentReview | None:
            review = report.reopen_amendments(filing, cutoff)
            if type(review) is FinancialAmendmentReview:
                # The filing can persist. Each complete issuer query binds the asset and
                # the end of its review window, even if both response bodies are unchanged.
                for item in (review.first, review.second):
                    if (
                        type(item) is not IssuerListingPass
                        or type(item.request_sha256) is not str
                        or item.request_sha256 in self.listing_requests
                    ):
                        raise ValueError("l1_window_listing")
                    self.listing_requests.add(item.request_sha256)
            return review

        return replace(evidence, financial=replace(report, reopen_amendments=reopen))

    def check_member(
        self,
        market: DailyMarketEvidence,
        evidence: FundEvidence | StockEvidence,
        session: date,
    ) -> None:
        """Bind each quote audit once and each daily publication to one dataset and session."""
        receipt = market.receipt
        if receipt.session != session or receipt.request_id in self.requests:
            raise ValueError("l1_window_receipt")
        self.requests.add(receipt.request_id)
        audit_id = market.binding.audit_reference.raw_audit_id
        if audit_id in self.audits:
            raise ValueError("l1_window_audit")
        self.audits.add(audit_id)

        # A quarterly filing can remain current across sessions. These daily reads
        # all require publication at or after their own close, before that day's cutoff.
        specific = (
            ("nav", evidence.original.publication_id)
            if isinstance(evidence, FundEvidence)
            else ("valuation", evidence.valuation.publication_id)
        )
        for kind, identity in (
            ("quote", market.binding.publication_id),
            ("bar", market.bar.publication_id),
            specific,
        ):
            try:
                key = str(UUID(identity))
            except ValueError:
                key = identity
            if self.publications.setdefault(key, (kind, session)) != (kind, session):
                raise ValueError("l1_window_publication")


def _check_continuity(row: SessionReadback, previous: date | None, seen: _WindowIdentities) -> None:
    predecessors: set[date] = set()
    venues: set[str] = set()
    for market, evidence in row.reads:
        seen.check_member(market, evidence, row.session)
        venue = market.receipt.asset_code[-2:]
        if venue in venues:
            continue  # compare_research_pool has already required identical venue snapshots.
        venues.add(venue)
        _verify_session(market.calendar, market.receipt.asset_code, row.session, row.cutoff)
        snapshot = market.calendar.record.seal.snapshot
        (day,) = (d for d in snapshot.days if d.calendar_date == row.session)
        predecessors.add(day.previous_open_date)
    if len(predecessors) != 1 or (previous is not None and predecessors != {previous}):
        raise ValueError("l1_window_gap")


def compare_five_sessions(
    scope: FrozenResearchScope,
    observations: Sequence[SessionReadback],
    *,
    candidate: str,
    scope_sha256: str,
    reviewed_at: datetime,
) -> WindowComparison:
    """Replay the exact ordered window, rejecting gaps, rebinding and delayed capture."""
    rows = tuple(observations)
    if (
        len(rows) != 5
        or type(reviewed_at) is not datetime
        or reviewed_at.utcoffset() is None
        or not re.fullmatch("[a-f0-9]{40}", candidate)
        or not re.fullmatch("[a-f0-9]{64}", scope_sha256)
    ):
        raise ValueError("l1_window_binding")
    members = len(scope.stocks) + len(scope.funds)
    fields = (13 + len(scope.metrics)) * len(scope.stocks) + 12 * len(scope.funds)
    seen = _WindowIdentities()
    previous: date | None = None
    for row in rows:
        if (
            type(row) is not SessionReadback
            or row.candidate != candidate
            or row.scope_sha256 != scope_sha256
            or type(row.reads) is not tuple
        ):
            raise ValueError("l1_window_binding")
        _check_capture(row, reviewed_at)
        reads = tuple((m, seen.bind_listings(e)) for m, e in row.reads)
        result = compare_research_pool(scope, reads, session=row.session, cutoff=row.cutoff)
        if result.members != members or result.compared_fields != fields:
            raise ValueError("l1_window_coverage")
        _check_continuity(row, previous, seen)
        previous = row.session
    if len(seen.listing_requests) != 2 * len(scope.stocks) * len(rows):
        raise ValueError("l1_window_listing")
    return WindowComparison(tuple(row.session for row in rows), fields)
