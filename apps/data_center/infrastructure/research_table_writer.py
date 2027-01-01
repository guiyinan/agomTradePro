"""Atomic three-response staging in the dedicated research pool. No outbound requests."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from typing import Protocol
from uuid import UUID

from django.db import connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    _require,
    _utc,
    _uuid,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    SharedBatch,
    replay_nav_ledger,
)
from apps.data_center.application.personal_research_quote import QuoteSettlement
from apps.data_center.application.research_table_settlement import (
    TableMandate,
    TableSettlement,
    settle_tables,
    table_debits,
)
from apps.data_center.application.sync_transaction import DataFetchAuditWriter
from apps.data_center.domain.provider_response import ProviderResponseCapture
from apps.data_center.infrastructure.personal_research_nav_postgres_probe import (
    NavAccountFenceCapture,
    NavAccountFenceIdentity,
    NavPostgresObservation,
    _read_fenced_writer,
    _read_session,
)
from apps.data_center.infrastructure.personal_research_nav_store import verify_nav_storage
from apps.data_center.infrastructure.personal_research_nav_writer import (
    _read_finished_at,
    _reader_snapshot,
)
from apps.data_center.infrastructure.personal_research_quote_writer import (
    QuoteHistoryReader,
    reopen_research_quotes,
)
from apps.data_center.infrastructure.research_table_facts import (
    ensure_unused_tables,
    stage_tables,
    verify_table_rows,
)
from apps.data_center.infrastructure.tushare_replay_parser import (
    TUSHARE_MARKET_CAP_MULTIPLIER_TO_CNY,
)
from core.integration.data_center_audit import (
    AuditScopeRef,
    read_data_center_audit_snapshot,
    read_data_center_retained_system_audit_stream,
)


class TableSettlementUnconfirmed(NavExecutionError):
    """The external reservation remains occupied until independently reconciled."""


class ManagedTableAuthority(Protocol):
    """The original controller supplies each port from independently trusted registrations."""

    def account_fence(self) -> AbstractContextManager[int]:
        """Hold the verified Account generation for this writer and outer transaction."""
        ...

    def resolve(self, operation_id: str, identity: NavAccountFenceIdentity) -> TableMandate:
        """Reopen an approved unconsumed operation without reserving it."""
        ...

    def authenticate(
        self,
        m: TableMandate,
        obs: NavPostgresObservation,
        captures: tuple[ProviderResponseCapture, ...],
        writer: DataFetchAuditWriter,
        quotes: QuoteSettlement,
    ) -> bool:
        """Verify the actual isolated route, privileges, principal, clock, lease and history.

        Require both approved calendars, validated same-day quotes, provider and contract
        registry, original requests, raw bytes, independent audits and source page bounds.
        Reject unknown or competing operations. Authenticate the Audit write capability.
        """
        ...

    def reserve(self, m: TableMandate, obs: NavPostgresObservation) -> bool:
        """Occupy the exact 38 slots once in independent durable custody before insertion."""
        ...

    def release(self, m: TableMandate, obs: NavPostgresObservation, s: TableSettlement) -> bool:
        """Recompute, authorize and commit only this manifest from a separate issuer."""
        ...

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind default to the separate reader on the same authenticated isolated instance."""
        ...

    def confirm(self, m: TableMandate, s: TableSettlement, at: datetime) -> bool:
        """Confirm the reservation once after independent reopening and fresh authorization."""
        ...


class TableHistoryReader(Protocol):
    """External custody of verified table operations, including all later ledger entries."""

    def reopen(self, operation_id: str) -> tuple[
        TableMandate,
        tuple[ProviderResponseCapture, ...],
        TableSettlement,
        tuple[NavChange | SharedBatch, ...],
    ]:
        """Reauthenticate authority, route, clocks, confirmed history, originals and custody."""
        ...

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind the separately authenticated reader to the original research instance."""
        ...


class _FencedTables:
    def __init__(
        self,
        db: BaseDatabaseWrapper,
        identity: NavAccountFenceIdentity,
        m: TableMandate,
        fence: NavAccountFenceCapture,
        authority: ManagedTableAuthority,
        captures: tuple[ProviderResponseCapture, ...],
        audit_writer: DataFetchAuditWriter,
        quotes: QuoteSettlement,
    ) -> None:
        self.db = db
        self.identity = identity
        self.m = m
        self.fence = fence
        self.authority = authority
        self.captures = captures
        self.writer = audit_writer
        self.quotes = quotes
        self.at = _utc(m.valid_from)

    def _advance(self, stamp: datetime, pid: int, xid: str) -> datetime:
        _require(
            self.at <= stamp < _utc(self.m.valid_until)
            and (pid, xid) == (self.m.backend_pid, self.m.transaction_id)
            and self.db is connections["default"] is self.identity.wrapper_token
            and self.db.connection is self.identity.dbapi_token
            and not self.db.needs_rollback
            and self.db.in_atomic_block
            and os.getpid() == self.m.process_id
            and self.writer.database_alias == "default",
            "close table transaction, connection or clock changed",
        )
        self.at = stamp
        return stamp

    def now(self) -> datetime:
        """Read the pinned transaction and reject clock drift after external calls."""
        row = _read_session(self.db, self.m.binding)
        return self._advance(row.observed_at, row.backend_pid, row.transaction_xid)

    def checkpoint(self) -> NavPostgresObservation:
        """Recheck both the physical transaction and current authority under the lock."""
        obs = _read_fenced_writer(
            self.db,
            self.m.binding,
            self.m,
            self.fence,
            checked=self.at,
            acquired=self.at,
            expires=_utc(self.m.valid_until),
        )
        self._advance(obs.observed_at, obs.backend_pid, obs.transaction_xid)
        _require(
            self.authority.authenticate(self.m, obs, self.captures, self.writer, self.quotes)
            is True,
            "closing authority differs",
        )
        self.now()
        return obs


def _verify_approval(m: TableMandate, s: TableSettlement) -> datetime:
    row = s.replay.rows[-1]
    with connections["default"].cursor() as cur:
        cur.execute(
            """SELECT a.writer::text,a.issuer::text,a.backend_pid,a.xid,a.payload,a.digest,
                   a.manifest,p.ingested_run_id::text,p.slot,p.row_ids,a.approved_at
                   FROM research_tables.approval a JOIN research_tables.staged p
                   ON (a.backend_pid,a.xid)=(p.backend_pid,p.xid)
                   WHERE a.operation_id=%s ORDER BY p.slot""",
            [UUID(m.operation_id)],
        )
        values = cur.fetchall()
    _require(
        len(values) == len(s.evidence) == 3
        and [r[:-1] for r in values]
        == [
            (
                m.binding.writer_role,
                m.issuer_role,
                m.backend_pid,
                m.transaction_id,
                row.payload,
                row.digest,
                s.manifest,
                x.identity.ingested_run_id,
                i,
                [v.primary_key for v in x.members],
            )
            for i, x in enumerate(s.evidence)
        ],
        "table stage or approval differs",
    )
    stamp = _utc(values[0][-1])
    _require(
        m.valid_from <= stamp < m.valid_until
        and all(x.pair.event.recorded_at <= stamp for x in s.evidence),
        "table approval outside authority",
    )
    return stamp


def _verify_audit(
    m: TableMandate, s: TableSettlement, at: datetime, *, latest: bool, lock: bool = False
) -> None:
    for dataset, group in (
        (m.scope.price.value, s.evidence[:2]),
        (m.scope.valuation.value, s.evidence[2:]),
    ):
        pairs = (
            read_data_center_retained_system_audit_stream
            if lock
            else read_data_center_audit_snapshot
        )(
            stream_id=f"data.fetch:{dataset}",
            scope=AuditScopeRef(m.actor.tenant_id, m.actor.owner_id),
            using="default",
            as_of=at,
        )
        runs = {e.identity.run_id for e in group}
        ingested = {e.identity.ingested_run_id for e in group}
        selected = tuple(
            pair
            for pair in pairs
            if pair.event.correlations.run_id in runs
            or pair.event.correlations.ingested_run_id in ingested
        )
        _require(
            len(selected) == len(group) > 0
            and (not latest or selected == pairs[-len(group) :])
            and selected[-1].event.sequence_no - selected[0].event.sequence_no == len(group) - 1
            and all(
                pair.event == e.pair.event
                and pair.outbox_id == str(e.pair.outbox_id)
                and pair.outbox_payload_sha256 == e.pair.event.content_hash
                for pair, e in zip(selected, group, strict=True)
            ),
            "table audit or committed outbox differs",
        )


def _restrict_table_access(m: TableMandate, *, reader: bool) -> None:
    with connections["default"].cursor() as cur:
        cur.execute("SET LOCAL search_path = pg_catalog, public, pg_temp")
        cur.execute(
            "SELECT policy,writer::text,reader::text,issuer::text FROM research_tables.binding"
        )
        _require(
            cur.fetchall()
            == [(m.book.digest, m.binding.writer_role, m.reader_role, m.issuer_role)],
            "unapproved table roles",
        )
        cur.execute("""SELECT count(*)=18 AND bool_and(
                c.relkind='r' AND NOT c.relrowsecurity AND NOT c.relhassubclass
                AND NOT pg_has_role(c.relowner,'MEMBER')
                AND NOT has_table_privilege(c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                AND NOT has_any_column_privilege(c.oid,'INSERT,UPDATE')
                AND NOT has_schema_privilege(c.relnamespace,'CREATE')),
                NOT EXISTS(SELECT FROM pg_auth_members WHERE member=current_user::regrole),
                NOT has_database_privilege(current_database(),'CREATE'),
                NOT has_function_privilege('research_nav.apply_change(uuid,text)','EXECUTE'),
                NOT has_function_privilege('research_quote.apply_quotes(uuid,text)','EXECUTE'),
                NOT has_function_privilege('research_quote.lock_scope()','EXECUTE'),
                has_function_privilege('research_tables.apply_tables(uuid,text)','EXECUTE'),
                has_function_privilege('research_tables.lock_scope()','EXECUTE')
            FROM pg_class c WHERE c.oid IN (
                'research_nav.scope'::regclass,'research_nav.journal'::regclass,
                'research_nav.approval'::regclass,'research_nav.audit'::regclass,
                'research_nav.outbox'::regclass,
                'public.data_center_canonical_publication_pointer'::regclass,
                'public.data_center_canonical_publication'::regclass,
                'public.data_center_publication_member'::regclass,
                'public.data_center_fund_nav_fact'::regclass,
                'public.data_center_dataset_contract'::regclass,
                'public.data_center_dataset_publication_policy'::regclass,
                'research_quote.binding'::regclass,'research_quote.staged'::regclass,
                'research_quote.approval'::regclass,'public.data_center_quote_snapshot'::regclass,
                'research_tables.binding'::regclass,'research_tables.approval'::regclass,
                'research_tables.staged'::regclass)""")
        _require(
            cur.fetchone() == (True, True, True, True, True, True, not reader, not reader),
            "table role violates separation",
        )
        cur.execute(
            """SELECT count(*)=7 AND bool_and(
                c.relkind='r' AND NOT c.relrowsecurity AND NOT c.relhassubclass
                AND NOT pg_has_role(c.relowner,'MEMBER')
                AND NOT has_table_privilege(c.oid,'UPDATE,DELETE,TRUNCATE,TRIGGER')
                AND NOT has_schema_privilege(c.relnamespace,'CREATE')
                AND has_table_privilege(c.oid,'SELECT')
                AND has_table_privilege(c.oid,'INSERT')=%s
                AND has_any_column_privilege(c.oid,'INSERT')=%s
                AND NOT EXISTS(SELECT FROM pg_attribute a WHERE a.attrelid=c.oid
                      AND a.attnum>0 AND NOT a.attisdropped
                      AND has_column_privilege(c.oid,a.attnum,'UPDATE')
                      AND NOT (%s AND ((c.relname='audit_system_event' AND a.attname='id')
                           OR (c.relname='audit_system_outbox' AND a.attname='outbox_id')))))
            FROM pg_class c WHERE c.oid IN ('public.data_center_price_bar'::regclass,
                'public.data_center_valuation_fact'::regclass,
                'public.audit_system_event'::regclass,'public.audit_system_outbox'::regclass,
                'public.data_center_sync_execution_identity'::regclass,
                'public.data_center_raw_payload'::regclass,'public.data_center_raw_audit'::regclass)""",
            [not reader, not reader, not reader],
        )
        _require(cur.fetchone() == (True,), "table role can mutate committed evidence")
        cur.execute("""SELECT count(*)=13 AND bool_and(t.tgenabled IN ('O','A')
                AND (v.name NOT IN ('table_commit','table_origin')
                     OR (t.tgdeferrable AND t.tginitdeferred)))
            FROM (VALUES
                ('research_tables.approval','table_issuer','research_tables.pin_issuer()'),
                ('public.data_center_price_bar','table_pin','research_tables.pin_insert()'),
                ('public.data_center_valuation_fact','table_pin','research_tables.pin_insert()'),
                ('public.data_center_price_bar','table_immutable','research_quote.immutable()'),
                ('public.data_center_valuation_fact','table_immutable','research_quote.immutable()'),
                ('public.audit_system_event','table_protect','research_tables.protect_events()'),
                ('public.audit_system_outbox','table_protect','research_tables.protect_events()'),
                ('research_tables.staged','table_commit','research_tables.require_settled()'),
                ('public.audit_system_event','table_origin','research_tables.require_settled()'),
                ('public.audit_system_outbox','table_origin','research_tables.require_settled()'),
                ('public.data_center_sync_execution_identity','table_origin','research_tables.require_settled()'),
                ('public.data_center_raw_payload','table_origin','research_tables.require_settled()'),
                ('public.data_center_raw_audit','table_origin','research_tables.require_settled()')
            ) AS v(tab,name,proc)
            JOIN pg_trigger t ON t.tgrelid=v.tab::regclass AND t.tgname=v.name AND NOT t.tgisinternal
                AND t.tgfoid=v.proc::regprocedure""")
        _require(cur.fetchone() == (True,), "table storage gate missing or disabled")


def reopen_research_tables(
    *, operation_id: str, archive: TableHistoryReader, quote_archive: QuoteHistoryReader
) -> TableSettlement:
    """Rebuild the prior 38 facts without any new reservation, write or provider request."""
    with _confirmed_table_snapshot(
        operation_id=operation_id, archive=archive, quote_archive=quote_archive
    ) as (_, s, _, _, _):
        return s


@contextmanager
def _confirmed_table_snapshot(
    *, operation_id: str, archive: TableHistoryReader, quote_archive: QuoteHistoryReader
) -> Iterator[tuple[TableMandate, TableSettlement, QuoteSettlement, str, datetime]]:
    """Keep the validated, independent read transaction open through member selection."""
    _require(_uuid(operation_id), "invalid table history key")
    sealed = archive.reopen(operation_id)
    m, captures, s, history = sealed
    _require(
        type(history) is tuple
        and operation_id == m.operation_id == s.batch.operation_id
        and history[: len(m.history) + 1] == (*m.history, s.batch),
        "missing table history prefix",
    )
    current = replay_nav_ledger(m.book, history)
    writer = connections["default"]
    quotes = reopen_research_quotes(operation_id=m.quote_operation_id, archive=quote_archive)
    _require(connections["default"] is writer, "table writer binding changed")
    with archive.independent_reader(), _reader_snapshot(m, m.backend_pid, writer) as at:
        _restrict_table_access(m, reader=True)
        approved = _verify_approval(m, s)
        _require(
            approved <= at and settle_tables(m, captures, quotes, s.evidence, approved) == s,
            "table originals differ from approval",
        )
        verify_nav_storage(m.book, current)
        verify_table_rows(m, s, captures)
        _verify_audit(m, s, at, latest=False)
        yield m, s, quotes, current.rows[-1].digest, at
        _require(at <= _read_finished_at(), "table archive clock regressed")
    _require(archive.reopen(operation_id) == sealed, "table archive or authority changed")


def execute_research_tables(
    *,
    operation_id: str,
    quote_operation_id: str,
    quote_archive: QuoteHistoryReader,
    captures: tuple[ProviderResponseCapture, ...],
    authority: ManagedTableAuthority,
    capture_fence: NavAccountFenceCapture,
    audit_writer: DataFetchAuditWriter,
    check_market: Callable[[TableMandate], None] | None = None,
) -> TableSettlement:
    """Stage daily prices and valuations as one operation, without activating any market."""
    db = connections["default"]
    _require(
        db.vendor == "postgresql"
        and db.alias == "default"
        and not db.in_atomic_block
        and db.get_autocommit()
        and _uuid(operation_id)
        and _uuid(quote_operation_id)
        and audit_writer.database_alias == "default",
        "table execution requires isolated outer writer",
    )
    quotes = reopen_research_quotes(operation_id=quote_operation_id, archive=quote_archive)
    _require(
        db is connections["default"] and not db.in_atomic_block and db.get_autocommit(),
        "unexpected writer change after quote readback",
    )
    reserving = False
    try:
        with transaction.atomic(using="default", durable=True):
            with authority.account_fence() as generation:
                identity = capture_fence(using="default", connection=db, generation=generation)
                m = authority.resolve(operation_id, identity)
                _require(
                    type(m) is TableMandate
                    and m.operation_id == operation_id
                    and m.quote_operation_id == quote_operation_id
                    and m.account_generation == generation == identity.generation
                    and m.backend_pid == identity.backend_pid
                    and m.transaction_id == identity.transaction_xid
                    and identity.wrapper_token is db
                    and identity.dbapi_token is db.connection
                    and m.process_id == os.getpid()
                    and m.scope.market_cap_multiplier == TUSHARE_MARKET_CAP_MULTIPLIER_TO_CNY,
                    "table reservation target differs",
                )
                if check_market is not None:
                    check_market(m)
                ctx = _FencedTables(
                    db, identity, m, capture_fence, authority, captures, audit_writer, quotes
                )
                decoded = table_debits(m, captures, quotes, ctx.now())
                ctx.checkpoint()
                _restrict_table_access(m, reader=False)
                with db.cursor() as cur:
                    cur.execute("SELECT research_tables.lock_scope()")
                    _require(cur.fetchone() == (m.book.digest,), "research scope differs")
                verify_nav_storage(m.book, replay_nav_ledger(m.book, m.history))
                ensure_unused_tables(m)
                before = ctx.checkpoint()
                reserving = True
                _require(authority.reserve(m, before) is True, "table reservation unavailable")
                ctx.checkpoint()
                evidence = stage_tables(m, captures, decoded, ctx.now, audit_writer)
                s = settle_tables(m, captures, quotes, evidence, ctx.now())
                verify_table_rows(m, s, captures)
                witness = ctx.checkpoint()
                _require(authority.release(m, witness, s) is True, "table approval unavailable")
                ctx.checkpoint()
                digest = s.replay.rows[-1].digest
                with db.cursor() as cur:
                    cur.execute(
                        "SELECT research_tables.apply_tables(%s,%s)", [UUID(operation_id), digest]
                    )
                    _require(cur.fetchone() == (digest,), "table ledger differs")
                _require(_verify_approval(m, s) <= ctx.now(), "future table approval")
                verify_nav_storage(m.book, s.replay)
                verify_table_rows(m, s, captures)
                _restrict_table_access(m, reader=False)
                ctx.checkpoint()
        with authority.independent_reader(), _reader_snapshot(m, m.backend_pid, db) as at:
            _require(ctx.at <= at < m.valid_until, "table reader clock")
            _restrict_table_access(m, reader=True)
            verify_nav_storage(m.book, s.replay)
            verify_table_rows(m, s, captures)
            _require(_verify_approval(m, s) <= at, "table read precedes approval")
            _verify_audit(m, s, at, latest=True)
            stamp = _read_finished_at()
            _require(at <= stamp < m.valid_until, "table readback expired")
        _require(authority.confirm(m, s, stamp) is True, "table settlement unconfirmed")
        return s
    except Exception as exc:
        if reserving:
            raise TableSettlementUnconfirmed(
                "Table outcome unconfirmed. Reconcile independently without replay."
            ) from exc
        raise
