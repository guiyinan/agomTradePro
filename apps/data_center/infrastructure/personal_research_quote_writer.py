"""Fenced staging of the 24 close quotes into the dedicated research database.

No supplier, scheduler, activation, principal or approval service is bound here.
Only the approved close process can supply the Account and independent archive ports.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol
from uuid import UUID

from django.db import connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper

from apps.data_center.application.personal_quote_capture import (
    FrozenCloseBatch,
    StageCloseQuoteBatch,
)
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
from apps.data_center.application.personal_research_quote import (
    QuoteMandate,
    QuoteSettlement,
    quote_debits,
    quote_settlement,
)
from apps.data_center.application.sync_transaction import DataFetchAuditWriter
from apps.data_center.domain.entities import raw_audit_content_hash
from apps.data_center.domain.provider_response import ProviderResponseCapture
from apps.data_center.infrastructure.audited_sync_runtime import (
    DjangoDataCenterSyncUnitOfWork,
    DjangoSyncExecutionIdentityIssuer,
)
from apps.data_center.infrastructure.control_plane_repositories import (
    SyncExecutionIdentityRepository,
)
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
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.quote_snapshot_models import QuoteSnapshotModel
from apps.data_center.infrastructure.quote_snapshot_orm_mapper import quote_snapshot_from_model
from apps.data_center.infrastructure.quote_snapshot_repository import QuoteSnapshotRepository
from apps.data_center.infrastructure.raw_landing_repositories import RawLandingRepository
from core.integration.data_center_audit import (
    AuditScopeRef,
    DataFetchAuditObservation,
    SystemAuditEventOutboxCommit,
    read_data_center_audit_snapshot,
    read_data_center_retained_system_audit_stream,
)


class QuoteSettlementUnconfirmed(NavExecutionError):
    """Keep the reservation. Only independent reconciliation can resolve the outcome."""


class ManagedQuoteAuthority(Protocol):
    """Trusted ports. Never derive approval from a submitted proof or restart on absence."""

    def account_fence(self) -> AbstractContextManager[int]:
        """Fence the current independently verified Account graph on the writer."""
        ...

    def resolve(self, operation_id: str, identity: NavAccountFenceIdentity) -> QuoteMandate:
        """Read the approved unconsumed operation without making a reservation."""
        ...

    def authenticate(
        self,
        mandate: QuoteMandate,
        observation: NavPostgresObservation,
        captures: tuple[ProviderResponseCapture, ...],
        writer: DataFetchAuditWriter,
    ) -> bool:
        """Reopen the authority, clocks, actor, isolated route, ACLs and signed full history.

        Check the frozen instruments, both calendars, provider and dataset contract,
        every original intent, single direct egress audit and full byte response.
        Require the authenticated scoped Audit writer and deny unresolved predecessors.
        """
        ...

    def reserve(self, mandate: QuoteMandate, observation: NavPostgresObservation) -> bool:
        """Durably reserve once outside this transaction, including on loss of the reply."""
        ...

    def release(
        self,
        mandate: QuoteMandate,
        observation: NavPostgresObservation,
        settlement: QuoteSettlement,
    ) -> bool:
        """Rebuild and approve the exact statement on a separate authenticated connection."""
        ...

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind default to a different least-privilege reader on the same research instance."""
        ...

    def confirm(
        self, mandate: QuoteMandate, settlement: QuoteSettlement, read_at: datetime
    ) -> bool:
        """Recheck current authority, independent head and exact committed witness once."""
        ...


class _Quotes:
    def __init__(
        self,
        db: BaseDatabaseWrapper,
        identity: NavAccountFenceIdentity,
        m: QuoteMandate,
        capture: NavAccountFenceCapture,
        authority: ManagedQuoteAuthority,
        captures: tuple[ProviderResponseCapture, ...],
        writer: DataFetchAuditWriter,
    ) -> None:
        self.db = db
        self.identity = identity
        self.m = m
        self.capture = capture
        self.authority = authority
        self.captures = captures
        self.writer = writer
        self.at = _utc(m.valid_from)
        self.events: list[SystemAuditEventOutboxCommit] = []

    @property
    def database_alias(self) -> str:
        """Expose only the authenticated writer's transaction alias."""
        return self.writer.database_alias

    def write(self, observation: DataFetchAuditObservation) -> SystemAuditEventOutboxCommit:
        """Keep the exact atomic event and Outbox identities for the independent read."""
        result = self.writer.write(observation)
        if type(result) is not SystemAuditEventOutboxCommit:
            raise NavExecutionError("quote audit pair missing")
        result.__post_init__()
        result.event.validate_hashes()
        self.events.append(result)
        return result

    def _advance(self, stamp: datetime) -> datetime:
        m = self.m
        _require(
            self.at <= stamp < _utc(m.valid_until)
            and self.db is connections["default"]
            and self.db is self.identity.wrapper_token
            and self.db.connection is self.identity.dbapi_token
            and os.getpid() == m.process_id
            and self.database_alias == "default",
            "quote writer or clock changed",
        )
        self.at = stamp
        return stamp

    def now(self) -> datetime:
        """Read the writer clock and physical transaction inside the staging savepoint."""
        row = _read_session(self.db, self.m.binding)
        _require(
            (row.backend_pid, row.transaction_xid) == (self.m.backend_pid, self.m.transaction_id),
            "quote transaction changed",
        )
        return self._advance(row.observed_at)

    def _verify(self, obs: NavPostgresObservation) -> None:
        self._advance(obs.observed_at)
        _require(
            self.authority.authenticate(self.m, obs, self.captures, self.writer) is True,
            "quote approval changed",
        )

    def authorize(self, at: datetime) -> FrozenCloseBatch:
        """Authenticate every staging checkpoint even inside the nested savepoint."""
        _require(at == self.at, "quote clock changed")
        row = _read_session(self.db, self.m.binding)
        _require(
            (row.backend_pid, row.transaction_xid) == (self.m.backend_pid, self.m.transaction_id),
            "quote transaction changed",
        )
        self._verify(
            NavPostgresObservation(
                row.system_identifier,
                row.database_oid,
                row.database_name,
                row.current_role,
                row.backend_pid,
                row.transaction_xid,
                self.m.account_generation,
                row.observed_at,
                self.db,
                self.db.connection,
            )
        )
        self.now()
        return self.m.scope

    def checkpoint(self) -> NavPostgresObservation:
        """Bind the outer transaction before and after each cross-connection action."""
        obs = _read_fenced_writer(
            self.db,
            self.m.binding,
            self.m,
            self.capture,
            checked=self.at,
            acquired=self.at,
            expires=_utc(self.m.valid_until),
        )
        _require(obs.backend_pid == self.m.backend_pid, "quote writer PID changed")
        self._verify(obs)
        return obs

    def stage(self) -> QuoteSettlement:
        """Use the original staging UOW without any generic sync or publication."""
        issuer = DjangoSyncExecutionIdentityIssuer(SyncExecutionIdentityRepository())
        facts = QuoteSnapshotRepository()
        payloads = RawLandingRepository()
        audits = RawAuditRepository()
        stage = StageCloseQuoteBatch(
            authorize=self.authorize,
            clock=self,
            unit_of_work=DjangoDataCenterSyncUnitOfWork((issuer, facts, payloads, audits), self),
            issuer=issuer,
            facts=facts,
            payloads=payloads,
            audits=audits,
            writer=self,
        )
        staged = stage.execute_for_research(self.captures)
        return quote_settlement(self.m, self.captures, staged, tuple(self.events), self.now())


def _verify_rows(m: QuoteMandate, s: QuoteSettlement) -> None:
    staged = s.staged
    runs = {i.ingested_run_id for i in staged.identities}
    rows = list(
        QuoteSnapshotModel.objects.using("default")
        .filter(ingested_run_id__in=runs)
        .order_by("asset_code", "pk")[:25]
    )
    _require(
        len(runs) == len(rows) == 24,
        "quote identity or member count differs",
    )
    identities = SyncExecutionIdentityRepository()
    for row, identity, receipt, fact, payload, audit in zip(
        rows,
        staged.identities,
        m.scope.receipts,
        staged.quotes,
        staged.payloads,
        staged.audits,
        strict=True,
    ):
        origin = RawLandingRepository().get_by_id(payload.payload_id)
        record = RawAuditRepository().get_by_id(audit.raw_audit_id)
        _require(
            identities.get_by_identity_hash(identity.identity_hash) == identity
            and str(row.ingested_run_id) == identity.ingested_run_id
            and row.revision_number == 1
            and row.quality_status == "accepted"
            and row.source_record_id == str(receipt.request_id)
            and row.raw_payload_hash == receipt.body_sha256
            and row.extra == fact.extra
            and quote_snapshot_from_model(row) == fact
            and origin is not None
            and payload.verifies(origin)
            and origin.request_params == receipt.params
            and record is not None
            and record.exact_reference() == audit
            and raw_audit_content_hash(record) == audit.content_hash
            and record.run_id == identity.run_id
            and record.ingested_run_id == identity.ingested_run_id
            and record.response_payload_hash == payload.payload_hash
            and record.extra.get("request_id") == str(receipt.request_id),
            "committed quote row, original or audit differs",
        )


def _verify_approval(m: QuoteMandate, s: QuoteSettlement) -> datetime:
    row = s.replay.rows[-1]
    with connections["default"].cursor() as cur:
        cur.execute(
            """SELECT a.writer::text,a.backend_pid,a.xid,a.payload,a.digest,a.manifest,
                    ARRAY(SELECT p.ingested_run_id::text
                            FROM research_quote.staged p
                            JOIN ONLY public.data_center_quote_snapshot q
                              ON q.id=p.quote_id AND q.ingested_run_id=p.ingested_run_id
                           WHERE (a.backend_pid,a.xid)=(p.backend_pid,p.xid)
                           ORDER BY p.ordinal),a.approved_at
                      FROM research_quote.approval a
                      WHERE a.operation_id=%s""",
            [UUID(m.operation_id)],
        )
        values = cur.fetchall()
        _require(
            [r[:-1] for r in values]
            == [
                (
                    m.binding.writer_role,
                    m.backend_pid,
                    m.transaction_id,
                    row.payload,
                    row.digest,
                    s.manifest,
                    [i.ingested_run_id for i in s.staged.identities],
                )
            ],
            "quote approval or staging witness differs",
        )
        at = _utc(values[0][-1])
        _require(m.valid_from <= at < m.valid_until, "quote approval outside its grant")
        return at


def _verify_audit(
    m: QuoteMandate, s: QuoteSettlement, at: datetime, *, latest: bool, lock: bool = False
) -> None:
    pairs = (
        read_data_center_retained_system_audit_stream if lock else read_data_center_audit_snapshot
    )(
        stream_id=f"data.fetch:{m.scope.dataset.value}",
        scope=AuditScopeRef(m.actor.tenant_id, m.actor.owner_id),
        using="default",
        as_of=at,
    )
    runs = {i.run_id for i in s.staged.identities}
    ingestions = {i.ingested_run_id for i in s.staged.identities}
    selected = tuple(
        pair
        for pair in pairs
        if pair.event.correlations.run_id in runs
        or pair.event.correlations.ingested_run_id in ingestions
    )
    _require(
        len(selected) == 24
        and (not latest or selected == pairs[-24:])
        and selected[-1].event.sequence_no - selected[0].event.sequence_no == 23
        and all(
            pair.event == target.event
            and pair.outbox_id == str(target.outbox_id)
            and pair.outbox_payload_sha256 == target.event.content_hash
            for pair, target in zip(selected, s.events, strict=True)
        ),
        "quote stream or committed outbox differs",
    )


def _verify_reader(
    m: QuoteMandate, s: QuoteSettlement, last: datetime, wrapper: object
) -> datetime:
    with _reader_snapshot(m, m.backend_pid, wrapper) as at:
        _require(last <= at < m.valid_until, "quote reader clock")
        _restrict_quote_access(reader=True)
        verify_nav_storage(m.book, s.replay)
        _verify_rows(m, s)
        _require(_verify_approval(m, s) <= at, "quote read precedes approval")
        _verify_audit(m, s, at, latest=True)
        stamp = _read_finished_at()
        _require(at <= stamp < m.valid_until, "quote readback expired")
        return stamp


class QuoteHistoryReader(Protocol):
    """Out-of-band custody of the original bytes, approvals and confirmed ledger."""

    def reopen(self, operation_id: str) -> tuple[
        QuoteMandate,
        tuple[ProviderResponseCapture, ...],
        QuoteSettlement,
        tuple[NavChange | SharedBatch, ...],
    ]:
        """Require current read authority, clocks, route and confirmed immutable originals.

        Return the complete authenticated history including later operations.
        Reject an unconfirmed reservation or any ambiguity. Do not issue a grant.
        """
        ...

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind the separate approved reader to the original dedicated database."""
        ...


def reopen_research_quotes(*, operation_id: str, archive: QuoteHistoryReader) -> QuoteSettlement:
    """Verify a prior debit for same-key reuse, without signing, refunding or writing."""

    _require(_uuid(operation_id), "quote history key is invalid")
    sealed = archive.reopen(operation_id)
    m, captures, s, history = sealed
    _require(
        type(history) is tuple
        and operation_id == m.operation_id == s.batch.operation_id
        and history[: len(m.history) + 1] == (*m.history, s.batch),
        "quote history prefix is missing",
    )
    current = replay_nav_ledger(m.book, history)
    writer = connections["default"]
    with archive.independent_reader(), _reader_snapshot(m, m.backend_pid, writer) as at:
        _restrict_quote_access(reader=True)
        approved = _verify_approval(m, s)
        _require(
            approved <= at and quote_settlement(m, captures, s.staged, s.events, approved) == s,
            "stored quote differs from its approval",
        )
        verify_nav_storage(m.book, current)
        _verify_rows(m, s)
        _verify_audit(m, s, at, latest=False)
        _require(at <= _read_finished_at(), "quote archive clock regressed")
    _require(archive.reopen(operation_id) == sealed, "quote archive or authority changed")
    return s


def _restrict_quote_access(*, reader: bool) -> None:
    with connections["default"].cursor() as cur:
        cur.execute("SET LOCAL search_path = pg_catalog, public, pg_temp")
        cur.execute("""SELECT count(*)=14 AND bool_and(
                c.relkind='r' AND NOT c.relrowsecurity AND NOT c.relhassubclass
                AND NOT pg_has_role(c.relowner,'MEMBER')
                AND NOT has_table_privilege(c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                AND NOT has_any_column_privilege(c.oid,'INSERT,UPDATE')
                AND NOT has_schema_privilege(c.relnamespace,'CREATE')),
                NOT EXISTS(SELECT FROM pg_auth_members WHERE member=current_user::regrole),
                NOT has_database_privilege(current_database(),'CREATE'),
                NOT has_function_privilege('research_nav.apply_change(uuid,text)','EXECUTE'),
                has_function_privilege('research_quote.apply_quotes(uuid,text)','EXECUTE'),
                has_function_privilege('research_quote.lock_scope()','EXECUTE')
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
                'research_quote.approval'::regclass)""")
        _require(
            cur.fetchone() == (True, True, True, True, not reader, not reader),
            "quote role violates separation",
        )
        cur.execute(
            """SELECT count(*)=6 AND bool_and(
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
                      AND NOT (%s AND ((c.relname IN ('data_center_quote_snapshot','audit_system_event')
                                        AND a.attname='id')
                                    OR (c.relname='audit_system_outbox' AND a.attname='outbox_id')))))
            FROM pg_class c WHERE c.oid IN ('public.data_center_quote_snapshot'::regclass,
                'public.audit_system_event'::regclass,'public.audit_system_outbox'::regclass,
                'public.data_center_sync_execution_identity'::regclass,
                'public.data_center_raw_payload'::regclass,'public.data_center_raw_audit'::regclass)""",
            [not reader, not reader, not reader],
        )
        _require(cur.fetchone() == (True,), "quote role can mutate committed evidence")
        cur.execute("""SELECT count(*)=10 AND bool_and(t.tgenabled IN ('O','A'))
            FROM (VALUES
                ('public.data_center_quote_snapshot','research_quote_pin'),
                ('public.data_center_quote_snapshot','research_quote_immutable'),
                ('research_quote.staged','research_quote_commit'),
                ('public.audit_system_event','research_quote_protect'),
                ('public.audit_system_outbox','research_quote_protect'),
                ('public.audit_system_event','research_quote_origin'),
                ('public.audit_system_outbox','research_quote_origin'),
                ('public.data_center_sync_execution_identity','research_quote_origin'),
                ('public.data_center_raw_payload','research_quote_origin'),
                ('public.data_center_raw_audit','research_quote_origin')
            ) AS v(tab,name)
            JOIN pg_trigger t ON t.tgrelid=v.tab::regclass AND t.tgname=v.name AND NOT t.tgisinternal
            JOIN pg_proc f ON f.oid=t.tgfoid AND f.pronamespace='research_quote'::regnamespace""")
        _require(cur.fetchone() == (True,), "quote storage gate is absent or disabled")


def execute_research_quotes(
    *,
    operation_id: str,
    captures: tuple[ProviderResponseCapture, ...],
    authority: ManagedQuoteAuthority,
    capture_fence: NavAccountFenceCapture,
    audit_writer: DataFetchAuditWriter,
    check_market: Callable[[QuoteMandate], None] | None = None,
) -> QuoteSettlement:
    """Charge and append the frozen pool once, with no retry, activation or refund."""
    db = connections["default"]
    _require(
        db.vendor == "postgresql"
        and db.alias == "default"
        and not db.in_atomic_block
        and db.get_autocommit()
        and _uuid(operation_id)
        and audit_writer.database_alias == "default",
        "quote execution requires the isolated outer writer",
    )
    reserving = False
    try:
        with transaction.atomic(using="default", durable=True):
            with authority.account_fence() as generation:
                identity = capture_fence(using="default", connection=db, generation=generation)
                m = authority.resolve(operation_id, identity)
                _require(
                    type(m) is QuoteMandate
                    and m.operation_id == operation_id
                    and m.account_generation == generation == identity.generation
                    and m.backend_pid == identity.backend_pid
                    and m.transaction_id == identity.transaction_xid
                    and identity.wrapper_token is db
                    and identity.dbapi_token is db.connection
                    and m.process_id == os.getpid(),
                    "quote reservation target differs",
                )
                if check_market is not None:
                    check_market(m)
                ctx = _Quotes(db, identity, m, capture_fence, authority, captures, audit_writer)
                quote_debits(m, captures, ctx.now())
                ctx.checkpoint()
                _restrict_quote_access(reader=False)
                with db.cursor() as cur:
                    cur.execute("SELECT research_quote.lock_scope()")
                    _require(cur.fetchone() == (m.book.digest,), "quote scope differs")
                verify_nav_storage(m.book, replay_nav_ledger(m.book, m.history))
                before = ctx.checkpoint()
                reserving = True
                _require(authority.reserve(m, before) is True, "quote reservation unavailable")
                ctx.checkpoint()
                s = ctx.stage()
                _verify_rows(m, s)
                witness = ctx.checkpoint()
                _require(authority.release(m, witness, s) is True, "quote approval unavailable")
                ctx.checkpoint()
                digest = s.replay.rows[-1].digest
                with db.cursor() as cur:
                    cur.execute(
                        "SELECT research_quote.apply_quotes(%s,%s)", [UUID(operation_id), digest]
                    )
                    _require(cur.fetchone() == (digest,), "quote application differs")
                _verify_approval(m, s)
                verify_nav_storage(m.book, s.replay)
                _verify_rows(m, s)
                _restrict_quote_access(reader=False)
                ctx.checkpoint()
                ctx.now()
        with authority.independent_reader():
            stamp = _verify_reader(m, s, ctx.at, db)
        _require(authority.confirm(m, s, stamp) is True, "quote settlement unconfirmed")
        return s
    except Exception as exc:
        if reserving:
            raise QuoteSettlementUnconfirmed(
                "Quote outcome unconfirmed. Reconcile the reservation independently without replay."
            ) from exc
        raise
