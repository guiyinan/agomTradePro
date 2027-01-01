"""Read-only reconciliation of an uncertain research NAV transaction.

This entry point cannot issue approvals, retry commands, confirm a reservation,
or release a subsequent action. A missing journal row never proves rollback.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db import DatabaseError, connections

from apps.data_center.application.personal_research_financial import (
    ResearchFinancialAccess,
    ResearchFinancialScope,
    validate_q3_history,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionAction,
    nav_database_binding_hash,
    nav_execution_lease_hash,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    NavLedgerScope,
    NavReadback,
    NavReplay,
    SharedBatch,
    SharedCharge,
    replay_nav_ledger,
)
from apps.data_center.application.personal_research_nav_originals import NavGroupArchive
from core.exceptions import DataFetchError

from .personal_research_nav_store import require_nav
from .personal_research_nav_writer import (
    NavMandate,
    _read_finished_at,
    _reader_snapshot,
    _verify_readback,
)


class NavResolution(StrEnum):
    """Evidence disposition, never permission to resume or change a publication."""

    COMMITTED = "committed"
    ROLLED_BACK = "rolled_back"
    PENDING = "pending"
    CONFLICT = "conflict"


@dataclass(frozen=True, slots=True)
class NavReservation:
    """Original durable reservation and independently reconstructed command."""

    reservation_id: str
    mandate: NavMandate
    backend_pid: int
    digest: str


@dataclass(frozen=True, slots=True)
class NavWitness:
    """Independent final transaction witness bound to the complete shared head."""

    witness_id: str
    reservation_id: str
    operation_id: str
    backend_pid: int
    lease_hash: str
    digest: str
    head_digest: str
    outcome: NavResolution
    readback: NavReadback | None = None
    reader_pid: int | None = None
    observed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class NavReconciliation:
    """Read-only result. The original reservation and charges stay intact."""

    operation_id: str
    outcome: NavResolution
    readback: NavReadback | None = None


class NavReconciliationSource(NavGroupArchive, Protocol):
    """Read-only ports. Never infer these originals from the writer's database."""

    def reopen(self, operation_id: str) -> NavReservation | None:
        """Authenticate the original reservation, approved command and full prefix.

        Reopen the physical deployment, exclusions, Account and source proofs
        for their original times. Require the independent current head to
        exclude unverified successors. Only a separately reopened Q3 release
        may follow a confirmed activation. Never rewrite the original head.
        """
        ...

    def witness(self, operation_id: str) -> NavWitness | None:
        """Return a separately authenticated commit or abort witness, or no proof."""
        ...

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind the dedicated read-only login to default without opening a writer."""
        ...

    def verify_external_write(
        self, book: NavLedgerScope, batch: SharedBatch, item: SharedCharge
    ) -> bool:
        """Verify each actual same-key charge and its historical authority."""
        ...


def _compare_witness(
    reservation: NavReservation, status: str | None, witness: NavWitness | None, previous: str
) -> NavResolution:
    if status not in ("committed", "aborted") or witness is None:
        return NavResolution.PENDING
    lease = reservation.mandate.pending.lease
    committed = status == "committed"
    expected = NavResolution.COMMITTED if committed else NavResolution.ROLLED_BACK
    if not (
        type(witness) is NavWitness
        and type(witness.witness_id) is str
        and witness.witness_id.strip()
        and witness.reservation_id == reservation.reservation_id
        and witness.operation_id == lease.operation_id
        and type(witness.backend_pid) is int
        and witness.backend_pid == reservation.backend_pid
        and witness.lease_hash == nav_execution_lease_hash(lease)
        and witness.digest == reservation.digest
        and witness.head_digest == (reservation.digest if committed else previous)
        and witness.outcome is expected
    ):
        return NavResolution.CONFLICT
    return expected


def _states(operation_id: str, reservation: NavReservation) -> tuple[NavReplay, NavReplay]:
    m = reservation.mandate
    lease = m.pending.lease
    require_nav(
        type(reservation.reservation_id) is str
        and bool(reservation.reservation_id.strip())
        and type(reservation.backend_pid) is int
        and reservation.backend_pid > 0
        and m.pending.request.operation_id == operation_id == lease.operation_id
        and m.book.pool == m.binding.pool
        and lease.role == m.binding.writer_role
        and lease.runtime_id == m.binding.runtime_id
        and lease.database_binding_hash
        == m.binding.binding_hash
        == nav_database_binding_hash(m.binding)
        and type(lease.transaction_id) is str
        and lease.transaction_id.isascii()
        and lease.transaction_id.isdecimal()
        and 0 < int(lease.transaction_id) < 2**64
        and str(int(lease.transaction_id)) == lease.transaction_id
    )
    prior = replay_nav_ledger(m.book, m.history)
    applied = replay_nav_ledger(m.book, (*m.history, m.pending))
    require_nav(applied.rows[-1].digest == reservation.digest)
    return prior, applied


def _transaction_status(reservation: NavReservation, applied: NavReplay) -> str | None:
    """Read the actual original xid and approval on the same stable snapshot."""
    lease = reservation.mandate.pending.lease
    last = applied.rows[-1]
    with connections["default"].cursor() as cur:
        cur.execute(
            """SELECT backend_pid,digest,payload,
                   pg_catalog.pg_xact_status(%s::pg_catalog.xid8),
                   pg_catalog.pg_visible_in_snapshot(%s::pg_catalog.xid8,pg_catalog.pg_current_snapshot()),
                   pg_catalog.pg_current_xact_id_if_assigned() IS NULL
            FROM ONLY research_nav.approval WHERE operation_id=%s""",
            [lease.transaction_id, lease.transaction_id, UUID(lease.operation_id)],
        )
        rows = cur.fetchall()
    if not rows:
        return None
    require_nav(
        len(rows) == 1
        and rows[0][:3] == (reservation.backend_pid, last.digest, last.payload)
        and rows[0][5] is True
    )
    status = rows[0][3]
    # A transaction can finish while the reader is acquiring its snapshot.
    # Do not interpret the previous snapshot as a conflicting journal.
    if rows[0][4] is not True or type(status) is not str or status not in ("committed", "aborted"):
        return None
    return status


def _financial_state(
    m: NavMandate,
    scope: ResearchFinancialScope,
    batch: SharedBatch,
    history: tuple[NavChange | SharedBatch, ...],
) -> NavReplay:
    # This is a successor of the committed activation, never a new NAV command.
    require_nav(
        m.pending.request.action is NavExecutionAction.ACTIVATE
        and scope.book == m.book
        and scope.binding.target == m.binding.target
        and batch.day == m.pending.scope.nav_date
        and history == (*m.history, m.pending, batch)
    )
    return validate_q3_history(scope, batch, history)


def _observe(
    source: NavReconciliationSource,
    reservation: NavReservation,
    prior: NavReplay,
    applied: NavReplay,
    witness: NavWitness | None,
    retained: NavReadback | None = None,
    settled: NavReplay | None = None,
) -> NavResolution:
    m = reservation.mandate
    with _reader_snapshot(m, reservation.backend_pid) as at:
        status = _transaction_status(reservation, applied)
        if status is None:
            return NavResolution.PENDING
        expected = applied if status == "committed" else prior
        if settled is not None:
            require_nav(
                status == "committed"
                and retained is not None
                and witness is not None
                and witness.readback == retained
                and settled.rows[:-1] == applied.rows
                and settled.head == applied.head
            )
            expected = settled
        for batch in m.history:
            if type(batch) is SharedBatch:
                for item in batch.charges:
                    require_nav(source.verify_external_write(m.book, batch, item))
        served = _verify_readback(m, expected, at, source)
        if witness is not None:
            if witness.observed_at is not None:
                require_nav(witness.observed_at <= at)
            if witness.readback is not None:
                require_nav(retained is None or retained == witness.readback)
                retained = witness.readback
        if retained is not None:
            # Never issue another receipt. Compare the independent, original read
            # (including its completion clock) to the currently served publication.
            require_nav(
                status == "committed"
                and served is not None
                and served == (retained.published_at, retained.cutoff, retained.rows)
                and retained.operation_id == m.pending.request.operation_id
                and retained.journal_digest == reservation.digest
                and retained.binding_hash == m.binding.binding_hash
                and retained.policy_hash == m.book.digest
                and retained.publication_key == m.book.publication_key
                and retained.publication == applied.head.current.publication
                and retained.published_at <= retained.observed_at <= at
                and retained.observed_at <= retained.cutoff
                and at <= _read_finished_at()
            )
        return _compare_witness(
            reservation, status, witness, prior.rows[-1].digest if prior.rows else ""
        )


def _reconcile(
    operation_id: str,
    source: NavReconciliationSource,
    retained: NavReadback | None = None,
    financial_research: ResearchFinancialAccess | None = None,
) -> NavReconciliation:
    require_nav(str(UUID(operation_id)) == operation_id and UUID(operation_id).int > 0)
    reservation = source.reopen(operation_id)
    if reservation is None:
        return NavReconciliation(operation_id, NavResolution.PENDING)
    prior, applied = _states(operation_id, reservation)
    witness = source.witness(operation_id)
    settled = None
    if financial_research is not None:
        from .research_financial_publication import _reopen, _snapshot

        require_nav(type(financial_research) is ResearchFinancialAccess)
        if witness is None or retained is None or witness.readback is None:
            return NavReconciliation(operation_id, NavResolution.PENDING)
        require_nav(
            witness.readback == retained
            and witness.outcome is NavResolution.COMMITTED
            and financial_research.evidence.as_of == retained.cutoff
        )
        release = financial_research.release
        history, publisher = _reopen(financial_research, "read")
        settled = _financial_state(reservation.mandate, release.scope, release.batch, history)
    with source.independent_reader():
        first = _observe(source, reservation, prior, applied, witness, retained, settled)
        if first in (NavResolution.CONFLICT, NavResolution.PENDING):
            return NavReconciliation(operation_id, first)
        # Reopen originals before taking a second fresh database snapshot.
        again = source.reopen(operation_id)
        second = source.witness(operation_id)
        if again is None or second is None:
            return NavReconciliation(operation_id, NavResolution.PENDING)
        require_nav(again == reservation and second == witness)
        outcome = _observe(source, reservation, prior, applied, witness, retained, settled)
    if financial_research is not None and outcome is NavResolution.COMMITTED:
        # Back on the F login. Reopen the approval, effective pointer, 140 fact-to-charge
        # bindings and complete DB history. N never gets financial table privileges.
        snapshot = _snapshot(financial_research, financial_research.candidate())
        require_nav(
            settled is not None
            and snapshot.writer_pid == publisher
            and snapshot.head == settled.rows[-1].digest
        )
    return NavReconciliation(
        operation_id, outcome, second.readback if outcome is NavResolution.COMMITTED else None
    )


def reconcile_research_nav(
    *,
    operation_id: str,
    source: NavReconciliationSource,
    retained: NavReadback | None = None,
    financial_research: ResearchFinancialAccess | None = None,
) -> NavReconciliation:
    """Classify one reserved ID without confirming, resubmitting or mutating it."""
    try:
        return _reconcile(operation_id, source, retained, financial_research)
    except (DatabaseError, DataFetchError, OSError):
        outcome = NavResolution.PENDING
    except (ValueError, TypeError, AttributeError, ObjectDoesNotExist, MultipleObjectsReturned):
        outcome = NavResolution.CONFLICT
    return NavReconciliation(operation_id, outcome)
