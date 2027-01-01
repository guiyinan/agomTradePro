"""Compare a frozen L1 daily read without changing the decision-facing snapshot.

The caller authenticates the frozen scope, candidate, independent source
qualifications, current publications and actual reads at the same cutoff. These
comparisons never activate a runtime, publish facts or certify an observation day.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactEvidenceVerifier,
)
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_research_financial import ResearchFinancialRelease
from apps.data_center.application.personal_research_nav_execution import (
    NavPoolKind,
    _digest,
    _uuid,
    nav_publication_members_hash,
)
from apps.data_center.application.personal_research_nav_group import (
    previous_nav_session,
    prior_nav_day,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavLedgerScope,
    NavReadback,
    ServedNav,
    _validate_book,
)
from apps.data_center.domain.control_plane import CanonicalPublication, PublicationState
from apps.data_center.domain.enums import AssetType
from apps.data_center.domain.financial_market_dates import MarketFiling
from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.domain.provider_response import ProviderResponseCapture
from apps.equity.application.research_snapshot import EquityResearchSnapshotResult
from scripts.review_personal_etf_close import (
    DailyBarEvidence,
    EtfNavEvidence,
    _compare_daily_bar_readback,
    _instant,
    _verify_nav_original,
    _verify_session,
    verify_etf_nav_readback,
)
from scripts.review_personal_financial import (
    FinancialAmendmentReview,
    FinancialReadbackEvidence,
    IssuerListingPass,
    _compare_financial_readback,
)
from scripts.review_personal_quote import (
    CloseQuoteReceipt,
    QuoteBinding,
    _compare_close_quote_readback,
)
from scripts.review_personal_valuation import ValuationEvidence, _compare_valuation_readback


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


@dataclass(frozen=True, slots=True, repr=False)
class FrozenResearchScope:
    """Independent approved identities and report fields, never derived from observed rows."""

    stocks: frozenset[str]
    funds: frozenset[str]
    period_end: date
    metrics: frozenset[str]
    nav_book: NavLedgerScope | None = None
    reopen_nav: Callable[[date, datetime], NavReadback | None] | None = None
    reopen_market: (
        Callable[[date, datetime], tuple[str, tuple[CanonicalPublication, ...]] | None] | None
    ) = None
    financial_release: ResearchFinancialRelease | None = None

    def __post_init__(self) -> None:
        _require(
            type(self.stocks) is frozenset
            and type(self.funds) is frozenset
            and bool(self.stocks or self.funds)
            and not self.stocks & self.funds,
            "l1_scope",
        )
        _require(
            all(
                isinstance(c, str) and re.fullmatch(r"[0-9]{6}\.(SH|SZ)", c)
                for c in self.stocks | self.funds
            ),
            "l1_scope",
        )
        _require(
            type(self.period_end) is date
            and type(self.metrics) is frozenset
            and bool(self.metrics)
            and all(isinstance(k, str) and k.strip() == k and k for k in self.metrics),
            "l1_metrics",
        )
        if self.financial_release is not None:
            self.financial_release.__post_init__()
            financial = self.financial_release.scope
            _require(
                self.nav_book == financial.book
                and self.stocks == set(financial.codes)
                and self.period_end == financial.period_end
                and self.metrics == financial.metrics,
                "l1_financial_release",
            )
        if self.nav_book is None:
            _require(self.reopen_nav is None and self.reopen_market is None, "l1_nav_scope")
            return
        _validate_book(self.nav_book)
        members = self.nav_book.pool.members
        _require(
            callable(self.reopen_nav)
            and self.funds == {m.fund_code for m in members if m.kind is NavPoolKind.LISTED_ETF}
            and self.stocks == {m.fund_code for m in members if m.kind is NavPoolKind.EQUITY},
            "l1_nav_scope",
        )


@dataclass(frozen=True, slots=True, repr=False)
class DailyMarketEvidence:
    """The actual unmodified research read and independently verified session evidence."""

    snapshot: EquityResearchSnapshotResult
    receipt: CloseQuoteReceipt
    capture: ProviderResponseCapture
    binding: QuoteBinding
    bar: DailyBarEvidence
    bar_body: bytes
    calendar: CurrentPublishedExchangeCalendar


@dataclass(frozen=True, slots=True, repr=False)
class StockEvidence:
    """Original daily multiples and independently qualified financial filing."""

    valuation: ValuationEvidence
    body: bytes
    financial: FinancialReadbackEvidence
    verifier: FinancialV3FactEvidenceVerifier


@dataclass(frozen=True, slots=True, repr=False)
class FundEvidence:
    """Original NAV and the authenticated response for the selected publication route."""

    original: EtfNavEvidence
    payload: Mapping[str, object] | NavReadback


@dataclass(frozen=True, slots=True)
class DataComparison:
    """Counts only. Even matching evidence cannot authorize decisions or record a day."""

    compared_fields: int
    members: int
    snapshot_block_reason: str
    must_not_use_for_decision: Literal[True] = field(default=True, init=False)
    days_credited: Literal[0] = field(default=0, init=False)


def _runtime_hold(snapshot: EquityResearchSnapshotResult) -> bool:
    """Recognize only the explicit strict readiness short circuit of a held runtime."""
    readiness = snapshot.decision_readiness
    if not isinstance(readiness, dict) or not isinstance(checks := readiness.get("checks"), dict):
        raise ValueError("l1_readiness")
    other = ("core_coverage", "provider_capabilities", "decision_data")
    _require(set(checks) == {"runtime_state", *other}, "l1_readiness")
    runtime = checks["runtime_state"]
    if not isinstance(runtime, dict):
        raise ValueError("l1_runtime")
    state = runtime.get("runtime_status")
    if state == "active":
        _require(
            readiness.get("status") == "ok"
            and readiness.get("must_not_use_for_decision") is False
            and all(
                isinstance(v, dict)
                and v.get("status") == "ok"
                and v.get("must_not_use_for_decision", False) is False
                for v in checks.values()
            ),
            "l1_readiness",
        )
        return False
    _require(state in ("blocked", "validating", "maintenance"), "l1_runtime")
    reason = f"decision_runtime_{state}"
    _require(
        readiness.get("status") == runtime.get("status") == "blocked"
        and readiness.get("must_not_use_for_decision")
        is runtime.get("must_not_use_for_decision")
        is True
        and runtime.get("block_reason_code") == reason,
        "l1_runtime",
    )
    for name in other:
        entry = checks[name]
        _require(
            isinstance(entry, dict)
            and entry.get("status") == "blocked"
            and entry.get("must_not_use_for_decision") is True
            and entry.get("block_reason_code") == "decision_readiness_blocked"
            and entry.get("blocked_by") == reason,
            "l1_runtime_projection",
        )
    return True


def _snapshot_reason(snapshot: EquityResearchSnapshotResult, *, is_fund: bool) -> str:
    """Preserve the root restriction and require every applicable section to pass."""
    runtime = _runtime_hold(snapshot)
    stock_absence = False
    for name in ("latest_quote", "price_history", "valuation", "financials"):
        section = snapshot.sections.get(name)
        if section is None or section.required is not True:
            raise ValueError("l1_section_missing")
        if (
            section.status == "fresh"
            and section.must_not_use_for_decision is False
            and not section.block_reason_code
        ):
            continue
        absent = (
            section.status == "missing" and section.block_reason_code == "section_evidence_missing"
        ) or (
            section.status == "blocked"
            and section.block_reason_code
            in ("canonical_publication_missing", "canonical_publication_members_missing")
            and isinstance(section.data, dict)
            and section.data.get("blocked_reason") == section.block_reason_code
            and section.data.get("must_not_use_for_decision") is True
            and not section.data.get("rows")
            and not section.data.get("results")
        )
        _require(
            is_fund
            and name in ("valuation", "financials")
            and absent
            and section.must_not_use_for_decision is True,
            "l1_section_blocked",
        )
        stock_absence = True
    reason = (
        "decision_readiness_blocked"
        if runtime
        else ("equity_core_evidence_incomplete" if stock_absence else "")
    )
    blocked = bool(reason)
    _require(
        snapshot.must_not_use_for_decision is blocked
        and snapshot.status in (("blocked",) if blocked else ("fresh", "partial"))
        and snapshot.reliability.get("status") == snapshot.status
        and snapshot.reliability.get("must_not_use_for_decision") is blocked
        and snapshot.reliability.get("block_reason_code") == reason
        and snapshot.reliability.get("source") == "agomtradepro_api",
        "l1_root",
    )
    return reason


def _validate_market_publications(
    selection: tuple[str, tuple[CanonicalPublication, ...]] | None, session: date, cutoff: datetime
) -> str:
    from apps.data_center.domain.publication_lanes import is_research_market_key

    if type(selection) is not tuple or len(selection) != 2:
        raise ValueError("l1_market_publication")
    operation_id, original = selection
    if not _uuid(operation_id) or type(original) is not tuple or len(original) != 3:
        raise ValueError("l1_market_publication")
    pubs = {p.dataset_key: p for p in original}
    key = original[0].publication_key
    counts = {"equity.quote.snapshot": 24, "equity.price.bar": 24, "equity.valuation.fact": 14}
    _require(
        pubs.keys() == counts.keys()
        and len({p.publication_id for p in original}) == 3
        and key == f"research-{operation_id}"
        and all(
            type(p) is CanonicalPublication
            and p.publication_key == key
            and is_research_market_key(p.dataset_key, key)
            and p.state is PublicationState.PUBLISHED
            and p.member_count == counts[p.dataset_key]
            and p.published_at is not None
            and p.published_at <= cutoff
            and cn_market_date_from_observation(p.published_at) == session
            and _digest(p.publication_hash)
            for p in original
        ),
        "l1_market_publication",
    )
    return key


def _market_key(
    scope: FrozenResearchScope,
    market: DailyMarketEvidence,
    evidence: FundEvidence | StockEvidence,
    session: date,
    cutoff: datetime,
) -> str:
    """Resolve the key only from the independently retained publication selection."""
    if scope.reopen_market is None:
        return "current"
    selection = scope.reopen_market(session, cutoff)
    if selection is None or scope.nav_book is None:
        raise ValueError("l1_market_publication")
    key = _validate_market_publications(selection, session, cutoff)
    pubs = {p.dataset_key: p for p in selection[1]}
    bar = pubs["equity.price.bar"]
    valuation = pubs["equity.valuation.fact"]
    _require(
        market.binding.publication_id == pubs["equity.quote.snapshot"].publication_id
        and market.bar.publication_id == bar.publication_id
        and market.bar.publication_hash == bar.publication_hash
        and (
            not isinstance(evidence, StockEvidence)
            or (
                evidence.valuation.publication_id == valuation.publication_id
                and evidence.valuation.publication_hash == valuation.publication_hash
            )
        ),
        "l1_market_publication",
    )
    return key


def _compare_market(
    m: DailyMarketEvidence, session: date, cutoff: datetime, publication_key: str
) -> Decimal:
    _require(m.bar.session == m.receipt.session == session, "l1_market_session")
    _compare_close_quote_readback(
        m.snapshot,
        m.capture,
        m.receipt,
        m.binding,
        cutoff=cutoff,
        calendar=m.calendar,
        publication_key=publication_key,
    )
    _compare_daily_bar_readback(
        m.snapshot,
        m.bar,
        body=m.bar_body,
        calendar=m.calendar,
        cutoff=cutoff,
        publication_key=publication_key,
    )
    quote = m.snapshot.sections["latest_quote"].data
    bars = m.snapshot.sections["price_history"].data
    if (
        not isinstance(quote, dict)
        or not isinstance(bars, dict)
        or not isinstance(rows := bars.get("rows"), list)
        or not rows
        or not isinstance(rows[-1], dict)
    ):
        raise ValueError("l1_market_read")
    # The two independently attested reads must describe the same unadjusted close.
    daily_close = Decimal(str(rows[-1]["close"]))
    _require(Decimal(str(quote["current_price"])) == daily_close, "l1_close_conflict")
    return daily_close


def _compare_fund(
    scope: FrozenResearchScope,
    evidence: FundEvidence,
    calendar: CurrentPublishedExchangeCalendar,
    cutoff: datetime,
) -> None:
    original, payload = evidence.original, evidence.payload
    book, reopen = scope.nav_book, scope.reopen_nav
    if not isinstance(payload, NavReadback):
        _require(book is None, "l1_nav_route")
        verify_etf_nav_readback(payload, original, calendar=calendar, cutoff=cutoff)
        return
    if book is None or reopen is None or type(payload) is not NavReadback:
        raise ValueError("l1_nav_route")
    release = payload.publication
    session = cn_market_date_from_observation(cutoff)
    previous = release.l1_previous_open
    _verify_nav_original(original, payload.published_at, calendar, cutoff, l1=previous is not None)
    if previous is not None:
        exchange = "SSE" if original.fund_code.endswith(".SH") else "SZSE"
        _require(
            prior_nav_day(original.fund_code, previous)
            == previous_nav_session(calendar, exchange, cutoff),
            "l1_nav_prior_session",
        )
    retained = reopen(session, cutoff)
    expected = tuple(
        (m.fund_code, m.nav_source) for m in book.pool.members if m.kind is NavPoolKind.LISTED_ETF
    )
    _require(
        type(retained) is NavReadback
        and retained == payload
        and _uuid(payload.operation_id)
        and _digest(payload.journal_digest)
        and _digest(payload.binding_hash)
        and _uuid(release.publication_id)
        and _digest(release.publication_hash)
        and payload.policy_hash == book.digest
        and payload.publication_key == book.publication_key
        and payload.cutoff == cutoff
        and payload.observed_at.utcoffset() is not None
        and payload.published_at <= payload.observed_at <= cutoff
        and release.publication_id == original.publication_id
        and release.nav_date == session
        and release.pool_id == book.pool.pool_id
        and release.pool_hash == book.pool.pool_hash
        and release.etf_hash == book.pool.etf_hash
        and release.members_hash == nav_publication_members_hash(release.members)
        and (previous is None or all(day < session for day in previous))
        and all(
            type(m.nav_date) is date
            and m.nav_date <= session
            and m.nav_date in (session, prior_nav_day(m.fund_code, previous))
            for m in release.members
        )
        and tuple((m.fund_code, m.source) for m in release.members) == expected
        and type(payload.rows) is tuple
        and len(payload.rows) == len(release.members)
        and all(
            type(r) is ServedNav and r.nav_date == m.nav_date
            for r, m in zip(payload.rows, release.members, strict=True)
        )
        and tuple((r.fund_code, r.source) for r in payload.rows) == expected,
        "l1_nav_readback",
    )
    row = next(r for r in payload.rows if r.fund_code == original.fund_code)
    _require(
        type(row.nav) is Decimal
        and row.nav == original.nav
        and row.source == original.source
        and row.nav_date == original.nav_date
        and row.available_at == original.available_at
        and row.available_by == original.available_by
        and row.l1_proof_hash == original.l1_proof_hash
        and row.fetched_at == original.fetched_at,
        "l1_nav_original",
    )


def compare_research_member(
    scope: FrozenResearchScope,
    market: DailyMarketEvidence,
    evidence: FundEvidence | StockEvidence,
    *,
    session: date,
    cutoff: datetime,
) -> DataComparison:
    """Compare one security under its applicable frozen daily data contract."""
    code = market.receipt.asset_code
    is_fund = code in scope.funds
    _require(
        type(session) is date and scope.period_end <= session and (is_fund or code in scope.stocks),
        "l1_membership",
    )
    _require(
        market.binding.asset_type is (AssetType.ETF if is_fund else AssetType.STOCK),
        "l1_asset_type",
    )
    reason = _snapshot_reason(market.snapshot, is_fund=is_fund)
    publication_key = _market_key(scope, market, evidence, session, cutoff)
    daily_close = _compare_market(market, session, cutoff, publication_key)
    if is_fund:
        if not isinstance(evidence, FundEvidence) or evidence.original.fund_code != code:
            raise ValueError("l1_nav_binding")
        _compare_fund(scope, evidence, market.calendar, cutoff)
        return DataComparison(2 + 7 + 3, 1, reason)
    if not isinstance(evidence, StockEvidence):
        raise ValueError("l1_stock_evidence")
    e = evidence.financial
    _require(
        evidence.valuation.asset_code == e.asset_code == code
        and evidence.valuation.session == e.session == session
        and e.cutoff == cutoff
        and e.calendar.record == market.calendar.record
        and e.calendar.pointer == market.calendar.pointer
        and e.period_end == scope.period_end
        and e.metrics == scope.metrics,
        "l1_financial_binding",
    )
    _compare_valuation_readback(
        market.snapshot,
        evidence.valuation,
        body=evidence.body,
        daily_close=daily_close,
        publication_key=publication_key,
        calendar=market.calendar,
        cutoff=cutoff,
    )
    _compare_financial_readback(
        market.snapshot, e, verifier=evidence.verifier, research_release=scope.financial_release
    )
    return DataComparison(2 + 7 + 4 + len(scope.metrics), 1, reason)


@dataclass(slots=True)
class _ReadIdentities:
    """Track the unique evidence consumed within a single pool or across consecutive pools."""

    requests: set[UUID] = field(default_factory=set)
    audits: set[str] = field(default_factory=set)
    publications: dict[str, tuple[str, date]] = field(default_factory=dict)
    nav_releases: dict[date, tuple[str, datetime]] = field(default_factory=dict)
    dedicated_reads: dict[date, NavReadback] = field(default_factory=dict)
    listing_requests: set[str] = field(default_factory=set)

    def bind_member(self, evidence: FundEvidence | StockEvidence) -> FundEvidence | StockEvidence:
        """Use the same NAV contract or audited listing pair for member and pool checks."""
        if isinstance(evidence, FundEvidence):
            if isinstance(evidence.payload, NavReadback):
                return evidence
            payload = dict(evidence.payload)
            contract = payload.get("contract")
            if isinstance(contract, dict):
                payload["contract"] = dict(contract)
            return replace(evidence, payload=payload)
        if not isinstance(evidence, StockEvidence):
            raise ValueError("l1_stock_evidence")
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
            if kind == "nav" and isinstance(evidence, FundEvidence):
                if isinstance(evidence.payload, NavReadback):
                    batch = evidence.payload
                    _require(
                        self.dedicated_reads.setdefault(session, batch) == batch
                        and all(
                            day == session or prior.operation_id != batch.operation_id
                            for day, prior in self.dedicated_reads.items()
                        ),
                        "l1_nav_publication_drift",
                    )
                    continue
                contract = evidence.payload["contract"]
                if not isinstance(contract, dict):
                    raise ValueError("Unpublished ETF NAV")
                release = (key, _instant(contract.get("published_at")))
                _require(
                    self.nav_releases.setdefault(session, release) == release,
                    "l1_nav_publication_drift",
                )


def compare_research_pool(
    scope: FrozenResearchScope,
    reads: Sequence[tuple[DailyMarketEvidence, FundEvidence | StockEvidence]],
    *,
    session: date,
    cutoff: datetime,
) -> DataComparison:
    """Reject missing, duplicate and extra reads before comparing a whole frozen pool."""
    return _compare_research_pool(
        scope, reads, session=session, cutoff=cutoff, seen=_ReadIdentities()
    )


def _compare_research_pool(
    scope: FrozenResearchScope,
    reads: Sequence[tuple[DailyMarketEvidence, FundEvidence | StockEvidence]],
    *,
    session: date,
    cutoff: datetime,
    seen: _ReadIdentities,
    previous: date | None = None,
) -> DataComparison:
    expected = scope.stocks | scope.funds
    pairs = tuple(reads)
    _require(
        len(pairs) == len(expected) and {m.receipt.asset_code for m, _ in pairs} == expected,
        "l1_pool_membership",
    )
    _require(len({m.receipt.request_id for m, _ in pairs}) == len(pairs), "l1_quote_replay")
    calendars: dict[str, CurrentPublishedExchangeCalendar] = {}
    for market, _ in pairs:
        code = market.receipt.asset_code
        exchange = code[-2:]
        if exchange in calendars:
            _require(calendars[exchange] == market.calendar, "l1_calendar_drift")
            continue
        calendars[exchange] = market.calendar
        _verify_session(market.calendar, code, session, cutoff)
        snapshot = market.calendar.record.seal.snapshot
        (day,) = (d for d in snapshot.days if d.calendar_date == session)
        # Even the first retained pool must agree on its predecessor across venues.
        if previous is None:
            previous = day.previous_open_date
        _require(day.previous_open_date == previous, "l1_window_gap")
    runtime = pairs[0][0].snapshot.decision_readiness
    _require(all(m.snapshot.decision_readiness == runtime for m, _ in pairs), "l1_runtime_drift")
    if scope.reopen_market is not None:
        # All 24 reads must compare against the same authenticated operation.
        selected = scope.reopen_market(session, cutoff)
        _validate_market_publications(selected, session, cutoff)
        scope = replace(
            scope, reopen_market=lambda d, c: selected if (d, c) == (session, cutoff) else None
        )
    results = []
    for market, evidence in pairs:
        prior_listings = len(seen.listing_requests)
        evidence = seen.bind_member(evidence)
        result = compare_research_member(scope, market, evidence, session=session, cutoff=cutoff)
        seen.check_member(market, evidence, session)
        expected_queries = 2 if market.receipt.asset_code in scope.stocks else 0
        _require(
            len(seen.listing_requests) - prior_listings == expected_queries, "l1_window_listing"
        )
        results.append(result)
    reasons = {r.snapshot_block_reason for r in results}
    _require("decision_readiness_blocked" not in reasons or len(reasons) == 1, "l1_runtime_drift")
    return DataComparison(
        sum(r.compared_fields for r in results), len(results), ",".join(sorted(reasons - {""}))
    )
