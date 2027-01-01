"""Read independent PostgreSQL receipts for the dedicated research controller.

The controller owns authentication, live read authority and immutable custody.
No function here reserves, confirms, issues or reconstructs a missing original.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import UUID

from django.db import connections

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionAction,
    _positive_text,
    _text,
    _utc,
    _uuid,
    nav_execution_lease_hash,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    NavLedgerRow,
    NavLedgerScope,
    NavReadback,
    SharedBatch,
    SharedCharge,
    replay_nav_ledger,
)
from apps.data_center.application.personal_research_nav_originals import NavOriginals
from apps.data_center.application.personal_research_quote import QuoteMandate, QuoteSettlement
from apps.data_center.application.research_table_settlement import TableMandate, TableSettlement
from apps.data_center.domain.provider_response import ProviderResponseCapture

from .personal_research_nav_reconciliation import NavReservation, NavResolution, NavWitness, _states
from .personal_research_nav_store import require_nav
from .personal_research_nav_writer import NavMandate, _reader_snapshot

_Reader = Callable[[], AbstractContextManager[None]]
_History = tuple[NavChange | SharedBatch, ...]
_Approval = tuple[object, ...]
_Quotes = tuple[QuoteMandate, tuple[ProviderResponseCapture, ...], QuoteSettlement, _History]
_Tables = tuple[TableMandate, tuple[ProviderResponseCapture, ...], TableSettlement, _History]


@dataclass(frozen=True, slots=True, repr=False)
class TransactionRead:
    """Uninterpreted observation to seal separately from the reservation and issuer row."""

    system_identifier: str
    database_oid: int
    database_name: str
    reader_role: str
    reader_pid: int
    xid: str
    status: str | None
    visible: bool
    observed_at: datetime
    approval: _Approval
    head: NavLedgerRow | None


def read_research_transaction(
    reservation: QuoteMandate | TableMandate | NavReservation,
) -> TransactionRead:
    """Observe the reserved writer XID on the externally bound independent reader once."""
    m: QuoteMandate | TableMandate | NavMandate
    if isinstance(reservation, NavReservation):
        m = reservation.mandate
        op, xid = m.pending.request.operation_id, m.pending.lease.transaction_id
        sql = """SELECT operation_id::text,backend_pid,payload,digest
                 FROM ONLY research_nav.approval WHERE operation_id=%s"""
    else:
        m = reservation
        op, xid = m.operation_id, m.transaction_id
        if type(m) is TableMandate:
            sql = """SELECT operation_id::text,writer::text,backend_pid,xid,payload,digest,
                            manifest,issuer::text,approved_at
                     FROM ONLY research_tables.approval WHERE operation_id=%s"""
        else:
            require_nav(type(m) is QuoteMandate)
            sql = """SELECT operation_id::text,writer::text,backend_pid,xid,payload,digest,
                            manifest,approved_at
                     FROM ONLY research_quote.approval WHERE operation_id=%s"""
    require_nav(_uuid(op) and _positive_text(xid) and int(xid) < 2**64)
    with _reader_snapshot(m, reservation.backend_pid) as at, connections["default"].cursor() as cur:
        cur.execute(sql, [UUID(op)])
        approvals = cur.fetchall()
        require_nav(len(approvals) == 1)
        cur.execute(
            """SELECT seq,operation_id::text,receipt_id,audit_id,previous_hash,payload,digest
                       FROM ONLY research_nav.journal ORDER BY seq DESC LIMIT 1"""
        )
        tail = cur.fetchone()
        cur.execute(
            """SELECT pg_backend_pid(),pg_catalog.pg_xact_status(%s::pg_catalog.xid8),
                         pg_catalog.pg_visible_in_snapshot(%s::pg_catalog.xid8,pg_catalog.pg_current_snapshot()),
                         pg_catalog.pg_current_xact_id_if_assigned() IS NULL""",
            [xid, xid],
        )
        pid, status, visible, unassigned = cur.fetchone()
        require_nav(unassigned is True)
        # _reader_snapshot has matched all four fields to this PostgreSQL connection.
        target = m.binding.target
        return TransactionRead(
            target.system_identifier,
            target.database_oid,
            target.database_name,
            m.reader_role,
            pid,
            xid,
            status,
            visible,
            at,
            approvals[0],
            NavLedgerRow(*tail) if tail else None,
        )


def _check_reader(
    m: QuoteMandate | TableMandate | NavMandate,
    pid: int,
    xid: str,
    approval: _Approval,
    seen: TransactionRead,
) -> None:
    target = m.binding.target
    require_nav(
        type(seen) is TransactionRead
        and seen.system_identifier == target.system_identifier
        and type(seen.database_oid) is int
        and seen.database_oid == target.database_oid
        and seen.database_name == target.database_name
        and seen.reader_role == m.reader_role != m.binding.writer_role
        and type(seen.reader_pid) is int
        and seen.reader_pid > 0
        and seen.reader_pid != pid
        and _positive_text(xid)
        and int(xid) < 2**64
        and seen.xid == xid
        and type(seen.visible) is bool
        and type(approval) is tuple
        and type(seen.approval) is tuple
        and seen.approval == approval
        and (seen.head is None or type(seen.head) is NavLedgerRow)
    )


def _check_batch(
    op: str,
    m: QuoteMandate | TableMandate,
    s: QuoteSettlement | TableSettlement,
    history: _History,
    receipt: tuple[_Approval, datetime, TransactionRead],
) -> None:
    approval, read_at, seen = receipt
    _check_reader(m, m.backend_pid, m.transaction_id, approval, seen)
    require_nav(
        _uuid(op)
        and m.operation_id == op == s.batch.operation_id
        and type(history) is tuple
        and history[: len(m.history) + 1] == (*m.history, s.batch)
        and s.replay == replay_nav_ledger(m.book, (*m.history, s.batch))
    )
    row = s.replay.rows[-1]
    issuer = (m.issuer_role,) if type(m) is TableMandate else ()
    require_nav(
        seen.status == "committed"
        and seen.visible
        and seen.head == row
        and approval[:-1]
        == (
            op,
            m.binding.writer_role,
            m.backend_pid,
            m.transaction_id,
            row.payload,
            row.digest,
            s.manifest,
            *issuer,
        )
        and isinstance(approval[-1], datetime)
    )
    approved_at = _utc(cast(datetime, approval[-1]))
    require_nav(
        m.valid_from <= approved_at <= _utc(read_at) < m.valid_until
        and approved_at <= _utc(seen.observed_at) < m.valid_until
    )


@dataclass(frozen=True, slots=True)
class ConfirmedQuotes:
    """Open authenticated confirmed quote originals and their historical reader receipt."""

    originals: Callable[[str], _Quotes]
    receipt: Callable[[str], tuple[_Approval, datetime, TransactionRead]]
    reader: _Reader

    def reopen(self, operation_id: str) -> _Quotes:
        """Require the original quote head even when the current history has successors."""
        item = self.originals(operation_id)
        m, _, s, history = item
        require_nav(type(m) is QuoteMandate and type(s) is QuoteSettlement)
        _check_batch(operation_id, m, s, history, self.receipt(operation_id))
        return item

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind the approved reader, with the native checks in reopen_research_quotes."""
        return self.reader()


@dataclass(frozen=True, slots=True)
class ConfirmedTables:
    """Open authenticated confirmed table originals and their historical reader receipt."""

    originals: Callable[[str], _Tables]
    receipt: Callable[[str], tuple[_Approval, datetime, TransactionRead]]
    reader: _Reader

    def reopen(self, operation_id: str) -> _Tables:
        """Check the issuer and original 38-item commit before native full replay."""
        item = self.originals(operation_id)
        m, _, s, history = item
        require_nav(type(m) is TableMandate and type(s) is TableSettlement)
        _check_batch(operation_id, m, s, history, self.receipt(operation_id))
        return item

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind the dedicated table reader for the native snapshot."""
        return self.reader()


@dataclass(frozen=True, slots=True)
class RetainedNavSource:
    """Join independently reopened originals to the two native reconciliation snapshots."""

    reservation: Callable[[str], NavReservation | None]
    receipt: Callable[[str], tuple[str, str, _Approval, TransactionRead, NavReadback | None] | None]
    reader: _Reader
    group: Callable[[str], NavOriginals | None]
    external: Callable[[NavLedgerScope, SharedBatch, SharedCharge], bool]

    def reopen(self, operation_id: str) -> NavReservation | None:
        """Reauthenticate the original reservation and complete prefix by operation."""
        return self.reservation(operation_id)

    def witness(self, operation_id: str) -> NavWitness | None:
        """Use the independently observed XID and head, never an outcome parameter."""
        reserved = self.reopen(operation_id)
        received = self.receipt(operation_id)
        if reserved is None or received is None:
            return None
        witness_id, reservation_id, approval, seen, readback = received
        prior, applied = _states(operation_id, reserved)
        m = reserved.mandate
        lease = m.pending.lease
        _check_reader(m, reserved.backend_pid, lease.transaction_id, approval, seen)
        row = applied.rows[-1]
        require_nav(
            _text(witness_id)
            and reservation_id == reserved.reservation_id
            and approval == (operation_id, reserved.backend_pid, row.payload, row.digest)
            and _utc(seen.observed_at) >= m.pending.at
        )
        if not seen.visible or seen.status not in ("committed", "aborted"):
            return None
        committed = seen.status == "committed"
        previous = prior.rows[-1] if prior.rows else None
        require_nav(seen.head == (row if committed else previous))
        if committed and m.pending.request.action is NavExecutionAction.ACTIVATE:
            if readback is None:
                return None
            require_nav(type(readback) is NavReadback)
        else:
            require_nav(readback is None)
        return NavWitness(
            witness_id,
            reservation_id,
            operation_id,
            reserved.backend_pid,
            nav_execution_lease_hash(lease),
            row.digest,
            seen.head.digest if seen.head else "",
            NavResolution.COMMITTED if committed else NavResolution.ROLLED_BACK,
            readback,
            seen.reader_pid,
            seen.observed_at,
        )

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind the dedicated NAV reader without using a writer login."""
        return self.reader()

    def open_group(self, publication_id: str) -> NavOriginals | None:
        """Use the original publication's independent source verifier."""
        return self.group(publication_id)

    def verify_external_write(
        self, book: NavLedgerScope, batch: SharedBatch, item: SharedCharge
    ) -> bool:
        """Require authenticated same-key prior charges on each native pass."""
        return self.external(book, batch, item) is True
