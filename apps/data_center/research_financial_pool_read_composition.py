"""Composition for one independent Q3 plus market pool readback on the F reader.

Run on the dedicated F reader login (read-only PostgreSQL default connection in
autocommit mode). Output pairs and FrozenResearchScope feed review_personal_l1 and
SessionReadback for review_personal_window directly; they never credit a day.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from django.db import connections

from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactVerificationRequest,
)
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_research_financial import (
    ResearchFinancialAccess,
    ResearchFinancialRelease,
)
from apps.data_center.application.personal_research_nav_ledger import NavReadback
from apps.data_center.composition import (
    get_canonical_publication_repository,
    get_dataset_contract_repository,
)
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.enums import MarketExchange
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY as DATASET
from apps.data_center.infrastructure.financial_fact_repository import (
    FinancialFactRepository,
)
from apps.data_center.infrastructure.personal_research_nav_reconciliation import (
    NavReconciliationSource,
)
from apps.data_center.infrastructure.personal_research_nav_writer import _reader_snapshot
from apps.data_center.infrastructure.personal_research_quote_writer import QuoteHistoryReader
from apps.data_center.infrastructure.research_financial_calendar import research_calendar
from apps.data_center.infrastructure.research_financial_publication import (
    _reader,
    _snapshot,
)
from apps.data_center.infrastructure.research_table_writer import TableHistoryReader
from apps.data_center.research_market_composition import ResearchMarketDay
from scripts.read_personal_market import ResearchMarketResult, read_personal_market
from scripts.review_personal_financial import FinancialReadbackEvidence
from scripts.review_personal_l1 import (
    DailyMarketEvidence,
    DataComparison,
    FrozenResearchScope,
    FundEvidence,
    StockEvidence,
    compare_research_pool,
)
from scripts.review_personal_listing_binding import Reader as ListingReviewReader
from scripts.review_personal_listing_binding import (
    bind_listing_round,
)
from scripts.review_personal_listing_transport import Capture, Record
from scripts.review_personal_window import SessionReadback

PoolPair = tuple[DailyMarketEvidence, FundEvidence | StockEvidence]


def _need(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


@dataclass(frozen=True, slots=True)
class _RepositoryV3Verifier:
    """Adapt the fact repository's configured V3 verifier to the public Protocol."""

    repository: FinancialFactRepository

    def verify(self, fact: FinancialFact, request: FinancialV3FactVerificationRequest) -> bool:
        """Run the native repository's own V3 evidence verifier."""
        return self.repository.verify_recovery_fact(fact, request)


@dataclass(frozen=True, slots=True)
class ListingRoundInputs:
    """Independently authenticated dual listing originals, seals and decision reader."""

    round_id: str
    captures: tuple[Capture, ...]
    audit: Mapping[str, Record]
    prior: tuple[tuple[str, str, str], ...]
    decision_pins: Mapping[str, str]
    reopen: ListingReviewReader

    def __post_init__(self) -> None:
        _need(
            type(self.round_id) is str
            and bool(self.round_id.strip())
            and self.round_id == self.round_id.strip()
            and type(self.captures) is tuple
            and bool(self.captures)
            and type(self.prior) is tuple
            and isinstance(self.decision_pins, Mapping)
            and len(self.decision_pins) == 14
            and callable(self.reopen),
            "incomplete listing round inputs",
        )


@dataclass(frozen=True, slots=True)
class ResearchFinancialPoolReadback:
    """Formal 442-field comparison plus reusable pool and window inputs."""

    scope: FrozenResearchScope
    market: ResearchMarketResult
    session: date
    cutoff: datetime
    reads: tuple[PoolPair, ...]
    comparison: DataComparison
    must_not_use_for_decision: Literal[True] = field(default=True, init=False)
    days_credited: Literal[0] = field(default=0, init=False)

    @property
    def release(self) -> ResearchFinancialRelease:
        """Return the verified financial release pinned to this scope."""
        value: object = self.scope.financial_release
        if not isinstance(value, ResearchFinancialRelease):
            raise ValueError("Financial release is missing from pool scope")
        return value


@dataclass(frozen=True, slots=True)
class ResearchFinancialReadContext:
    """All typed inputs for one independent read, returned by an operator loader."""

    day: ResearchMarketDay
    scope: FrozenResearchScope
    archive: TableHistoryReader
    quote_archive: QuoteHistoryReader
    nav_source: NavReconciliationSource
    calendars: Mapping[str, CurrentPublishedExchangeCalendar]
    access: ResearchFinancialAccess
    listing: ListingRoundInputs


def _verify_reader_session(release: ResearchFinancialRelease) -> None:
    db = connections["default"]
    _need(
        db.vendor == "postgresql" and db.get_autocommit() and not db.in_atomic_block,
        "research financial pool read requires an autocommit PostgreSQL default connection",
    )
    with db.cursor() as cursor:
        cursor.execute("""SELECT current_user,session_user,current_setting('transaction_read_only'),
                      system_identifier::text,d.oid::bigint,current_database()
               FROM pg_catalog.pg_control_system() CROSS JOIN pg_catalog.pg_database d
               WHERE d.datname=current_database()""")
        row = cursor.fetchone()
    role = release.scope.reader_role
    target = release.scope.binding.target
    _need(
        row is not None
        and row[0] == row[1] == role
        and row[2] == "on"
        and tuple(row[3:]) == (target.system_identifier, target.database_oid, target.database_name),
        "research financial pool read is not on the approved independent F reader login",
    )


def read_research_financial_pool(
    context: ResearchFinancialReadContext,
) -> ResearchFinancialPoolReadback:
    """Run 302 market checks and the formal 140-fact comparison on one F reader session.

    The returned scope and reads can be passed directly to
    scripts.review_personal_window.SessionReadback / compare_five_sessions (with
    per-session listing rounds and fresh daily publications supplied by caller).
    """
    _need(type(context) is ResearchFinancialReadContext, "typed read context required")
    day, scope, access, listing = (
        context.day,
        context.scope,
        context.access,
        context.listing,
    )
    _need(type(access) is ResearchFinancialAccess, "missing ResearchFinancialAccess")
    release, read = access.release, access.evidence
    _need(
        type(day) is ResearchMarketDay
        and type(scope) is FrozenResearchScope
        and scope.financial_release == release
        and scope.nav_book == day.book == release.scope.book
        and release.scope.binding.target == day.target
        and release.batch.day == day.session
        and read.as_of == day.cutoff
        and scope.reopen_market is not None
        and scope.reopen_nav is not None,
        "research financial release, market day and scope differ",
    )
    _verify_reader_session(release)

    result = read_personal_market(
        day=day,
        scope=scope,
        archive=context.archive,
        quote_archive=context.quote_archive,
        nav_source=context.nav_source,
        calendars=context.calendars,
        standard=None,
        financial_research=access,
    )
    _need(
        type(result) is ResearchMarketResult
        and (len(result.markets), len(result.valuations), len(result.funds)) == (24, 14, 10)
        and result.must_not_use_for_decision is True
        and result.days_credited == 0,
        "read_personal_market did not return the complete 302 market group",
    )
    amendments = bind_listing_round(
        pool={filing.asset_code: MarketExchange(filing.exchange) for filing in read.filings},
        session=day.session,
        cutoff=day.cutoff,
        round_id=listing.round_id,
        captures=listing.captures,
        audit=listing.audit,
        prior=listing.prior,
        decision_pins=listing.decision_pins,
        reopen=listing.reopen,
    )
    candidate = access.candidate()
    before = _snapshot(access, candidate)
    _need(before.head == result.journal_head, "financial ledger head changed after market read")
    reader = _reader(access)
    with research_calendar(release.scope.book.digest, release.scope.reader_role):
        reader._verify_current_calendars(read)

    with _reader_snapshot(release.scope, before.writer_pid):
        repo = get_canonical_publication_repository()
        publication = repo.get_current(DATASET, release.scope.publication_key)
        contract = get_dataset_contract_repository().get_active(DATASET)
        if publication is None or contract is None or contract.key != read.active_policy.dataset:
            raise ValueError("Inactive financial publication or missing dataset contract")
        if type(contract.freshness_seconds) is not int:
            raise ValueError("Financial dataset freshness TTL is missing")
        freshness_seconds = contract.freshness_seconds
        members = tuple(repo.list_members(publication.publication_id))
        hashes = repo.get_fact_content_hashes(members)
        if members != candidate.members:
            raise ValueError("Financial publication member set drifted")

    verifiers: dict[str, _RepositoryV3Verifier] = {}
    for repository, fact in before.pending:
        verifier = _RepositoryV3Verifier(repository)
        existing = verifiers.setdefault(fact.asset_code, verifier)
        if existing.repository is not repository:
            raise ValueError("Inconsistent native V3 verifier within one issuer group")
    if verifiers.keys() != scope.stocks:
        raise ValueError("Native V3 verifiers do not cover the exact 14 issuers")

    valuations = {item.asset_code: (item, body) for item, body in result.valuations}
    funds = {item.original.fund_code: item for item in result.funds}
    issuers = {filing.asset_code: filing for filing in read.filings}
    discovery = {item.asset_code: item for item in read.scope.items}
    current_calendars = {c.record.seal.exchange: c for c in read.calendars}
    if (
        valuations.keys() != scope.stocks
        or funds.keys() != scope.funds
        or issuers.keys() != scope.stocks
        or current_calendars.keys() != {"SSE", "SZSE"}
    ):
        raise ValueError("Incomplete market or financial evidence group")

    pairs: list[PoolPair] = []
    for market in result.markets:
        code = market.receipt.asset_code
        if code in funds:
            fund = funds[code]
            if (
                not isinstance(fund.payload, NavReadback)
                or fund.payload.operation_id != day.nav_operation_id
            ):
                raise ValueError("ETF NAV readback does not belong to this market day")
            pairs.append((market, fund))
            continue
        filing = issuers[code]
        current = current_calendars[filing.exchange]
        facts = tuple(f for f in read.facts if f.stored.fact.asset_code == code)
        used = {f.witness.availability.calendar.publication_id for f in facts}
        evidence = FinancialReadbackEvidence(
            asset_code=code,
            period_end=scope.period_end,
            period_type=filing.period_type,
            session=day.session,
            cutoff=day.cutoff,
            metrics=scope.metrics,
            freshness_seconds=freshness_seconds,
            reopen_amendments=amendments,
            matrix=read.matrix,
            filing=filing,
            discovery=discovery[code],
            writer=read.run_id,
            calendar=current,
            original_calendars=tuple(
                c
                for c in read.resolution_calendars
                if c.record.publication_id in used
                and c.record.publication_id != current.record.publication_id
            ),
            publication=publication,
            policy=read.active_policy,
            members=members,
            fact_hashes=hashes,
            facts=facts,
        )
        valuation, body = valuations[code]
        pairs.append((market, StockEvidence(valuation, body, evidence, verifiers[code])))

    ordered = tuple(sorted(pairs, key=lambda item: item[0].receipt.asset_code))
    with research_calendar(release.scope.book.digest, release.scope.reader_role):
        comparison = compare_research_pool(
            result.scope, ordered, session=day.session, cutoff=day.cutoff
        )
        reader._verify_current_calendars(read)
    if _snapshot(access, candidate) != before:
        raise ValueError("Financial publication changed during pool comparison")
    _verify_reader_session(release)
    _need(
        comparison.members == 24
        and comparison.compared_fields == 442
        and comparison.must_not_use_for_decision is True
        and comparison.days_credited == 0,
        "Formal pool comparison did not reach 442 verified fields",
    )
    return ResearchFinancialPoolReadback(
        result.scope, result, day.session, day.cutoff, ordered, comparison
    )


def as_session_readback(
    readback: ResearchFinancialPoolReadback,
    *,
    candidate: str,
    scope_sha256: str,
    recorded_at: datetime,
) -> SessionReadback:
    """Package one verified pool read for review_personal_window.compare_five_sessions."""
    _need(
        type(readback) is ResearchFinancialPoolReadback
        and type(candidate) is str
        and len(candidate) == 40
        and set(candidate) <= set("0123456789abcdef")
        and type(scope_sha256) is str
        and len(scope_sha256) == 64
        and set(scope_sha256) <= set("0123456789abcdef")
        and type(recorded_at) is datetime
        and recorded_at.utcoffset() is not None,
        "SessionReadback identity or clock pins differ",
    )
    return SessionReadback(
        candidate,
        scope_sha256,
        readback.session,
        readback.cutoff,
        recorded_at,
        readback.reads,
    )


__all__ = [
    "ListingRoundInputs",
    "ResearchFinancialPoolReadback",
    "ResearchFinancialReadContext",
    "as_session_readback",
    "read_research_financial_pool",
]
