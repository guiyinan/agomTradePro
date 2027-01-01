"""Independent market leg of the personal research read. No default bindings or writes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from apps.data_center.application import public
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_research_financial import ResearchFinancialAccess
from apps.data_center.application.personal_research_nav_group import l1_nav_proof_hash
from apps.data_center.domain.control_plane import CanonicalPublication
from apps.data_center.domain.enums import AssetType
from apps.data_center.research_market_composition import (
    NavReconciliationSource,
    QuoteHistoryReader,
    ResearchMarketDay,
    ResearchMarketRead,
    TableHistoryReader,
    open_research_market,
)
from apps.equity.application.research_snapshot import (
    EquityResearchSnapshotRequest,
    EquityResearchSnapshotUseCase,
    ReadPayload,
)
from apps.equity.research_snapshot_composition import DataCenterEquityResearchSnapshotReader
from scripts.review_personal_etf_close import DailyBarEvidence, EtfNavEvidence
from scripts.review_personal_l1 import (
    DailyMarketEvidence,
    FrozenResearchScope,
    FundEvidence,
    _compare_fund,
    _compare_market,
    _require,
    _runtime_hold,
    _snapshot_reason,
    _validate_market_publications,
)
from scripts.review_personal_quote import QuoteBinding, reopen_close_quote_capture
from scripts.review_personal_valuation import ValuationEvidence, _compare_valuation_readback


class _MarketReader(DataCenterEquityResearchSnapshotReader):
    """Keep standard Equity reads and use only the reopened market publication key."""

    def __init__(
        self,
        key: str,
        day: ResearchMarketDay,
        standard: DataCenterEquityResearchSnapshotReader,
        *,
        financial_exclusions: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__()
        self.key = key
        self.day = day
        self.standard = standard
        self.financial_exclusions = financial_exclusions

    def get_latest_quotes(self, stock_code: str, *, strict_freshness: bool = True) -> ReadPayload:
        """Read the exact publication behind the strict Equity quote."""
        _require(strict_freshness is True, "l1_quote_freshness")
        return public.get_published_latest_quote_payload(stock_code, publication_key=self.key)

    def get_price_history(self, stock_code: str, *, limit: int) -> ReadPayload:
        """Read the selected unadjusted session."""
        return public.get_published_price_bar_series(
            stock_code,
            publication_key=self.key,
            start=self.day.session,
            end=self.day.session,
            limit=limit,
            knowledge_cutoff=self.day.cutoff,
        )

    def get_valuations(self, stock_code: str, *, limit: int) -> ReadPayload:
        """Retain the ordinary member and freshness checks, including ETF absence."""
        return public.get_published_valuation_facts(
            stock_code,
            publication_key=self.key,
            as_of=self.day.session,
            limit=limit,
            knowledge_cutoff=self.day.cutoff,
        )

    def get_financials(self, stock_code: str, *, limit: int) -> ReadPayload:
        """Preserve the financial reader's own configured knowledge boundary."""
        if stock_code in self.financial_exclusions:
            # The independently approved Q3 publication covers only the 14 equities.
            return None
        return self.standard.get_financials(stock_code, limit=limit)


@dataclass(frozen=True, slots=True, repr=False)
class ResearchMarketResult:
    """The 302 comparisons alone grant no financial, trading or daily eligibility."""

    scope: FrozenResearchScope
    markets: tuple[DailyMarketEvidence, ...]
    valuations: tuple[tuple[ValuationEvidence, bytes], ...]
    funds: tuple[FundEvidence, ...]
    journal_head: str
    must_not_use_for_decision: Literal[True] = field(default=True, init=False)
    days_credited: Literal[0] = field(default=0, init=False)


def _funds(read: ResearchMarketRead) -> dict[str, FundEvidence]:
    original = read.originals
    links = {x.primary_request_id: x for x in original.availability}
    result = {}
    for binding in original.bindings:
        primary = binding.primary
        link = links[primary.request_id]
        expected = EtfNavEvidence(
            primary.fund_code,
            primary.source,
            primary.nav_date,
            primary.nav_decimal,
            link.available_at,
            primary.fetched_at,
            original.publication.publication_id,
            link.available_by,
            l1_nav_proof_hash(original.scope, primary, link),
        )
        result[primary.fund_code] = FundEvidence(expected, read.nav)
    return result


def read_personal_market(
    *,
    day: ResearchMarketDay,
    scope: FrozenResearchScope,
    archive: TableHistoryReader,
    quote_archive: QuoteHistoryReader,
    nav_source: NavReconciliationSource,
    calendars: Mapping[str, CurrentPublishedExchangeCalendar],
    standard: DataCenterEquityResearchSnapshotReader | None = None,
    financial_research: ResearchFinancialAccess | None = None,
) -> ResearchMarketResult:
    """Reopen one authorized day and compare every market field, or return nothing.

    Supply SSE and SZSE calendar publications and the independent NAV receipt
    archive. Financial evidence must still pass compare_research_pool separately.
    """
    if (
        scope.nav_book != day.book
        or scope.reopen_nav is None
        or (financial_research is None) != (scope.financial_release is None)
    ):
        raise ValueError("l1_market_scope")
    exclusions: frozenset[str] = frozenset()
    if financial_research is not None:
        _require(
            standard is None
            and type(financial_research) is ResearchFinancialAccess
            and scope.financial_release == financial_research.release
            and financial_research.release.scope.binding.target == day.target
            and financial_research.release.batch.day == day.session
            and financial_research.evidence.as_of == day.cutoff,
            "l1_financial_binding",
        )
        # Complete the financial reader's own transactions before entering the table snapshot.
        standard = DataCenterEquityResearchSnapshotReader(
            financial_research=financial_research, financial_knowledge_cutoff=day.cutoff
        )
        exclusions = scope.funds
    if type(standard) is not DataCenterEquityResearchSnapshotReader:
        raise ValueError("l1_market_scope")
    pinned = (
        scope.reopen_market(day.session, day.cutoff) if scope.reopen_market is not None else None
    )
    with open_research_market(
        day=day,
        archive=archive,
        quote_archive=quote_archive,
        nav_source=nav_source,
        reopen_nav=scope.reopen_nav,
        calendars=calendars,
        financial_research=financial_research,
    ) as read:
        selected = (read.market.table_operation_id, read.publications)
        key = _validate_market_publications(selected, day.session, day.cutoff)
        if scope.reopen_market is not None:
            _require(pinned == selected, "l1_market_publication")

        def reopen(
            session: date, cutoff: datetime
        ) -> tuple[str, tuple[CanonicalPublication, ...]] | None:
            # Use only the independently reopened, immutable selection for this day.
            return selected if (session, cutoff) == (day.session, day.cutoff) else None

        approved = replace(scope, reopen_market=reopen)
        # Compare all ten rows to the same receipt reopened on both sides
        # of the snapshot, without entering a second reader inside it.
        confirmed = replace(
            approved,
            reopen_nav=lambda d, c: read.nav if (d, c) == (day.session, day.cutoff) else None,
        )
        pubs = {p.dataset_key: p for p in read.publications}
        quote, bar, val = (
            pubs[k] for k in ("equity.quote.snapshot", "equity.price.bar", "equity.valuation.fact")
        )
        query = EquityResearchSnapshotUseCase(
            _MarketReader(key, day, standard, financial_exclusions=exclusions)
        )
        rows = {r.asset_code: r for r in read.market.rows}
        funds = _funds(read)
        _require(
            set(rows) == scope.stocks | scope.funds and funds.keys() == scope.funds,
            "l1_market_pool",
        )
        oldest = min(row.quote.reference.observed_at for row in rows.values())
        staged = read.quotes.staged
        markets: list[DailyMarketEvidence] = []
        valuations: list[tuple[ValuationEvidence, bytes]] = []
        tables = read.table_mandate.scope
        for receipt, identity, payload, audit, (raw, record) in zip(
            read.quote_mandate.scope.receipts,
            staged.identities,
            staged.payloads,
            staged.audits,
            read.quote_originals,
            strict=True,
        ):
            code = receipt.asset_code
            stock = code in scope.stocks
            row = rows.pop(code)
            calendar = calendars["SSE" if code.endswith(".SH") else "SZSE"]
            binding = QuoteBinding(
                AssetType.STOCK if stock else AssetType.ETF,
                UUID(identity.ingested_run_id),
                read.quote_mandate.scope.provider_name,
                receipt.provider_id,
                identity,
                identity.identity_hash,
                row.quote.reference.source_record_id,
                payload,
                raw,
                record,
                audit,
                quote.publication_id,
                oldest,
                read.quote_age_limit,
            )
            capture = reopen_close_quote_capture(receipt, binding, cutoff=day.cutoff)
            slot = 0 if stock else 1
            stamp = row.bar.reference.fetched_at
            if stamp is None:
                raise ValueError("l1_missing_bar_clock")
            original = tables.receipts[slot]
            daily = DailyBarEvidence(
                code,
                original.api_name,
                day.session,
                original.completed_at,
                original.body_sha256,
                read.tables.evidence[slot].identity.ingested_run_id,
                stamp,
                bar.publication_id,
                bar.publication_hash,
            )
            snapshot = query.execute(
                EquityResearchSnapshotRequest(code, history_limit=1, valuation_limit=1)
            )
            _require(
                _runtime_hold(snapshot) and snapshot.must_not_use_for_decision is True, "l1_runtime"
            )
            if financial_research is not None:
                # Equity reports upstream exceptions as failed sections, not raises.
                _snapshot_reason(snapshot, is_fund=not stock)
            market = DailyMarketEvidence(
                snapshot, receipt, capture, binding, daily, read.captures[slot].body, calendar
            )
            close = _compare_market(market, day.session, day.cutoff, key)
            markets.append(market)
            if not stock:
                _compare_fund(confirmed, funds[code], calendar, day.cutoff)
                continue
            basic = tables.receipts[2]
            valuation = ValuationEvidence(
                code,
                day.session,
                basic.completed_at,
                basic.body_sha256,
                val.publication_id,
                val.publication_hash,
                tables.market_cap_multiplier,
            )
            body = read.captures[2].body
            _compare_valuation_readback(
                snapshot,
                valuation,
                body=body,
                calendar=calendar,
                cutoff=day.cutoff,
                daily_close=close,
                publication_key=key,
            )
            valuations.append((valuation, body))
        _require(
            not rows and len(markets) == 24 and len(valuations) == 14 and len(funds) == 10,
            "l1_market_count",
        )
        result = ResearchMarketResult(
            approved,
            tuple(markets),
            tuple(valuations),
            tuple(funds.values()),
            read.market.journal_head,
        )
    if scope.reopen_market is not None:
        _require(scope.reopen_market(day.session, day.cutoff) == selected, "l1_market_publication")
    return result
