"""One isolated Q -> T -> NAV close and its independently governed read.

Only a managed composition root supplies role contexts, archives and the
authenticated plan. There is no implicit database route or retry.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime

from django.db import connections

from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_research_financial import ResearchFinancialAccess
from apps.data_center.application.personal_research_nav_execution import (
    NavDatabaseIdentity,
    NavExecutionAction,
    NavExecutionError,
    _require,
    _utc,
    _uuid,
)
from apps.data_center.application.personal_research_nav_group import (
    L1NavWitness,
    previous_nav_session,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavLedgerScope,
    NavReadback,
    _validate_book,
    replay_nav_ledger,
)
from apps.data_center.application.personal_research_nav_originals import NavOriginals
from apps.data_center.application.personal_research_quote import QuoteMandate, QuoteSettlement
from apps.data_center.application.research_table_settlement import TableMandate, TableSettlement
from apps.data_center.application.sync_transaction import DataFetchAuditWriter
from apps.data_center.composition import get_dataset_contract_repository
from apps.data_center.domain.control_plane import CanonicalPublication
from apps.data_center.domain.entities import RawAudit
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.provider_response import ProviderResponseCapture
from apps.data_center.domain.raw_landing import RawPayload
from apps.data_center.infrastructure.personal_research_nav_postgres_probe import (
    NavAccountFenceCapture,
)
from apps.data_center.infrastructure.personal_research_nav_reconciliation import (
    NavReconciliationSource,
    NavResolution,
    reconcile_research_nav,
)
from apps.data_center.infrastructure.personal_research_nav_writer import (
    NavManagedAuthority,
    NavMandate,
    _originals,
    _read_finished_at,
    execute_research_nav,
)
from apps.data_center.infrastructure.personal_research_quote_writer import (
    ManagedQuoteAuthority,
    QuoteHistoryReader,
    execute_research_quotes,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.raw_landing_repositories import RawLandingRepository
from apps.data_center.infrastructure.research_market_read import (
    ConfirmedResearchMarket,
    read_confirmed_research_market,
)
from apps.data_center.infrastructure.research_table_writer import (
    ManagedTableAuthority,
    TableHistoryReader,
    execute_research_tables,
)
from apps.data_center.publication_read_composition import _research_read


@dataclass(frozen=True, slots=True)
class ResearchMarketDay:
    """Pins from the independent controller. They confer no write permission."""

    book: NavLedgerScope
    target: NavDatabaseIdentity
    session: date
    cutoff: datetime
    quote_operation_id: str
    table_operation_id: str
    nav_operation_id: str

    def __post_init__(self) -> None:
        _validate_book(self.book)
        ids = (self.quote_operation_id, self.table_operation_id, self.nav_operation_id)
        _require(
            type(self.target) is NavDatabaseIdentity
            and type(self.session) is date
            and cn_market_date_from_observation(_utc(self.cutoff)) == self.session
            and cn_market_session_close_utc(self.session) <= self.cutoff
            and all(_uuid(op) for op in ids)
            and len(set(ids)) == 3,
            "invalid research market day",
        )

    def check(self, m: QuoteMandate | TableMandate | NavMandate) -> None:
        """Constrain each independently authenticated operation to this one book."""
        if isinstance(m, NavMandate):
            request = m.pending.request
            matches = (
                request.operation_id == self.nav_operation_id
                and request.action is NavExecutionAction.ACTIVATE
                and m.pending.scope.nav_date == self.session
                and m.pending.at <= self.cutoff
            )
        else:
            matches = m.scope.session == self.session and m.operation_id == (
                self.quote_operation_id if isinstance(m, QuoteMandate) else self.table_operation_id
            )
        _require(
            matches and m.book == self.book and m.binding.target == self.target,
            "market authority differs from the approved operation, pool, session or database",
        )


def _distinct_roles(
    q: QuoteMandate,
    t: TableMandate,
    n: NavMandate,
    financial: ResearchFinancialAccess | None = None,
) -> None:
    roles: tuple[str, ...] = (
        q.binding.writer_role,
        t.binding.writer_role,
        n.binding.writer_role,
        q.reader_role,
        t.reader_role,
        n.reader_role,
        t.issuer_role,
    )
    if financial is not None:
        scope = financial.release.scope
        roles = (*roles, scope.binding.writer_role, scope.reader_role)
    _require(len(set(roles)) == len(roles), "research role overlap")


def _check_receipts(
    q: QuoteMandate, t: TableMandate, originals: NavOriginals, cutoff: datetime
) -> None:
    # A request must not be spent twice across the three independent writers.
    receipts = (
        *((str(r.request_id), r.completed_at) for r in q.scope.receipts),
        *((str(r.request_id), r.completed_at) for r in t.scope.receipts),
        *((r.request_id, r.completed_at) for r in originals.requests),
    )
    _require(
        originals.times.cutoff == cutoff
        and all(at <= cutoff for _, at in receipts)
        and len({request_id for request_id, _ in receipts}) == len(receipts),
        "market receipt reused or outside the approved cutoff",
    )


def execute_research_market(
    *,
    day: ResearchMarketDay,
    quote_writer: AbstractContextManager[tuple[ManagedQuoteAuthority, DataFetchAuditWriter]],
    table_writer: AbstractContextManager[tuple[ManagedTableAuthority, DataFetchAuditWriter]],
    nav_writer: AbstractContextManager[NavManagedAuthority],
    quote_captures: tuple[ProviderResponseCapture, ...],
    table_captures: tuple[ProviderResponseCapture, ...],
    quote_archive: QuoteHistoryReader,
    archive: TableHistoryReader,
    capture_fence: NavAccountFenceCapture,
) -> NavReadback:
    """Commit three operations once. Preserve each confirmed prefix on later failure.

    The managed contexts switch the dedicated default login, never enclosing
    these calls in another transaction. NAV facts and the candidate must have
    their own prior approval. This function does not publish the Q/T facts.
    """
    with quote_writer as (q, audit):
        quotes = execute_research_quotes(
            operation_id=day.quote_operation_id,
            authority=q,
            audit_writer=audit,
            captures=quote_captures,
            capture_fence=capture_fence,
            check_market=day.check,
        )
    qm, qc, qs, qh = quote_archive.reopen(day.quote_operation_id)
    day.check(qm)
    _require(
        qc == quote_captures and qs == quotes and qh == (*qm.history, qs.batch),
        "missing confirmed quote prefix",
    )

    def check_tables(m: TableMandate) -> None:
        day.check(m)
        _require(
            m.history == qh
            and not {m.binding.writer_role, m.reader_role, m.issuer_role}.intersection(
                (qm.binding.writer_role, qm.reader_role)
            ),
            "table prefix or role differs",
        )

    with table_writer as (t, writer):
        tables = execute_research_tables(
            operation_id=day.table_operation_id,
            quote_operation_id=day.quote_operation_id,
            quote_archive=quote_archive,
            authority=t,
            audit_writer=writer,
            captures=table_captures,
            capture_fence=capture_fence,
            check_market=check_tables,
        )
    tm, tc, ts, th = archive.reopen(day.table_operation_id)
    check_tables(tm)
    _require(
        tc == table_captures and ts == tables and th == (*qh, ts.batch),
        "missing confirmed table prefix",
    )
    before = read_confirmed_research_market(
        operation_id=day.table_operation_id, archive=archive, quote_archive=quote_archive
    )
    _require(before.journal_head == tables.replay.rows[-1].digest, "unexpected pre-NAV head")

    def check_nav(m: NavMandate) -> None:
        day.check(m)
        _distinct_roles(qm, tm, m)
        target = m.pending.request.target
        if target is None or m.history != th:
            raise NavExecutionError("NAV target or confirmed market prefix differs")
        _check_receipts(qm, tm, _originals(m, target, nav), day.cutoff)

    with nav_writer as nav:
        result = execute_research_nav(
            operation_id=day.nav_operation_id,
            authority=nav,
            capture_fence=capture_fence,
            check_market=check_nav,
        )
    receipt = result.readback
    if receipt is None or result.rows[:-1] != tables.replay.rows:
        raise NavExecutionError("missing confirmed market activation")
    # Archives must advance independently. Never manufacture the successor
    # history by editing an archived quote or table mandate.
    after = read_confirmed_research_market(
        operation_id=day.table_operation_id, archive=archive, quote_archive=quote_archive
    )
    _require(
        after == replace(before, journal_head=receipt.journal_digest)
        and receipt.cutoff == day.cutoff
        and receipt.operation_id == day.nav_operation_id,
        "post-activation history or selection differs",
    )
    return receipt


@dataclass(frozen=True, slots=True, repr=False)
class ResearchMarketRead:
    """Originals and approved selections accompanying the live publication queries."""

    market: ConfirmedResearchMarket
    publications: tuple[CanonicalPublication, ...]
    quote_mandate: QuoteMandate
    quotes: QuoteSettlement
    quote_originals: tuple[tuple[RawPayload, RawAudit], ...]
    quote_age_limit: int
    table_mandate: TableMandate
    captures: tuple[ProviderResponseCapture, ...]
    tables: TableSettlement
    nav: NavReadback
    originals: NavOriginals


@contextmanager
def open_research_market(
    *,
    day: ResearchMarketDay,
    quote_archive: QuoteHistoryReader,
    archive: TableHistoryReader,
    nav_source: NavReconciliationSource,
    calendars: Mapping[str, CurrentPublishedExchangeCalendar],
    reopen_nav: Callable[[date, datetime], NavReadback | None],
    financial_research: ResearchFinancialAccess | None = None,
) -> Iterator[ResearchMarketRead]:
    """Consume only an independently confirmed activation and active Q/T selection.

    The caller executes publication-only Equity queries inside the yielded
    snapshot. No result is usable until the context has exited normally.
    """
    from apps.data_center.infrastructure.research_market_publication import (
        open_published_research_market,
    )

    prior_days = tuple(previous_nav_session(calendars[x], x, day.cutoff) for x in ("SSE", "SZSE"))
    _require(
        prior_days[0] == prior_days[1] and _research_read.get() is None,
        "research calendars or read scope differ",
    )
    quote = quote_archive.reopen(day.quote_operation_id)
    table = archive.reopen(day.table_operation_id)
    reservation = nav_source.reopen(day.nav_operation_id)
    witness = nav_source.witness(day.nav_operation_id)
    retained = reopen_nav(day.session, day.cutoff)
    if reservation is None or witness is None or type(retained) is not NavReadback:
        raise NavExecutionError("confirmed NAV reservation and readback required")
    qm, _, qs, history = quote
    tm, captures, ts, current = table
    nm = reservation.mandate
    for m in (qm, tm, nm):
        day.check(m)
    _distinct_roles(qm, tm, nm, financial_research)
    prefix = (*nm.history, nm.pending)
    tail = () if financial_research is None else (financial_research.release.batch,)
    _require(
        tm.quote_operation_id == day.quote_operation_id
        and tm.history == (*qm.history, qs.batch)
        and nm.history == (*tm.history, ts.batch)
        and current == history == (*prefix, *tail)
        and retained.journal_digest == reservation.digest
        and retained.cutoff == day.cutoff
        and retained.publication == nm.pending.request.target
        and retained.publication.l1_previous_open in (None, prior_days),
        "confirmed market tail differs",
    )
    head = replay_nav_ledger(day.book, history).rows[-1].digest
    originals = _originals(nm, retained.publication, nav_source)
    if originals.scope.l1_previous_open is not None:
        witness_reader = originals.verifier
        if not isinstance(witness_reader, L1NavWitness):
            raise NavExecutionError("independent NAV calendar reader required")
        for exchange in ("SSE", "SZSE"):
            _require(
                witness_reader.reopen_nav_calendar(originals.scope, exchange, day.cutoff)
                == calendars[exchange],
                "NAV source and market cutoff calendars differ",
            )
    _check_receipts(qm, tm, originals, day.cutoff)
    _require(
        reconcile_research_nav(
            operation_id=day.nav_operation_id,
            source=nav_source,
            retained=retained,
            financial_research=financial_research,
        ).outcome
        is NavResolution.COMMITTED,
        "NAV commit or independent read not confirmed",
    )
    with open_published_research_market(
        operation_id=day.table_operation_id,
        archive=archive,
        quote_archive=quote_archive,
        as_of=day.cutoff,
    ) as p:
        market = p.market
        start = _read_finished_at()
        _require(
            market.day == day.session
            and market.journal_head == head
            and market.quote_operation_id == day.quote_operation_id
            and market.table_operation_id == day.table_operation_id
            and retained.observed_at <= day.cutoff <= start
            and cn_market_date_from_observation(start) == day.session
            and {r.asset_code for r in market.rows} == qm.scope.asset_codes,
            "market read outside the confirmed ledger",
        )
        contract = get_dataset_contract_repository().get_active("equity.quote.snapshot")
        if (
            contract is None
            or contract.key != qm.scope.dataset
            or contract.freshness_seconds is None
        ):
            raise NavExecutionError("quote dataset contract unavailable")
        landing, audits = RawLandingRepository(), RawAuditRepository()
        records = []
        for payload, audit in zip(qs.staged.payloads, qs.staged.audits, strict=True):
            raw = landing.get_by_id(payload.payload_id)
            record = audits.get_by_id(audit.raw_audit_id)
            if (
                raw is None
                or record is None
                or record.exact_reference() != audit
                or not payload.verifies(raw)
            ):
                raise NavExecutionError("missing confirmed quote original")
            records.append((raw, record))
        result = ResearchMarketRead(
            market,
            p.publications,
            qm,
            qs,
            tuple(records),
            contract.freshness_seconds,
            tm,
            captures,
            ts,
            retained,
            originals,
        )
        db = connections["default"]
        token = _research_read.set((p, day.cutoff, db.atomic_blocks[0]))
        try:
            yield result
            finish = _read_finished_at()
            _require(
                start <= finish and cn_market_date_from_observation(finish) == day.session,
                "market read clock differs",
            )
        finally:
            _research_read.reset(token)
    if financial_research is not None:
        from apps.data_center.infrastructure.research_financial_publication import (
            _reopen,
        )

        final_history, _ = _reopen(financial_research, "read")
        _require(final_history == history, "financial authorization or ledger changed")
    _require(
        archive.reopen(day.table_operation_id) == table
        and quote_archive.reopen(day.quote_operation_id) == quote
        and nav_source.reopen(day.nav_operation_id) == reservation
        and nav_source.witness(day.nav_operation_id) == witness
        and reopen_nav(day.session, day.cutoff) == retained,
        "market archives changed while reading",
    )


__all__ = [
    "ResearchMarketDay",
    "ResearchMarketRead",
    "execute_research_market",
    "open_research_market",
    "NavReconciliationSource",
    "QuoteHistoryReader",
    "TableHistoryReader",
]
