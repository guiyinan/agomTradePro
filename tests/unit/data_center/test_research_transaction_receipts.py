"""Receipt tests exercise synthetic fixtures only, with no caller-supplied verdict."""

from contextlib import nullcontext
from dataclasses import replace

import pytest

from apps.data_center.application.personal_research_nav_execution import NavExecutionError
from apps.data_center.application.personal_research_nav_ledger import replay_nav_ledger
from apps.data_center.infrastructure.personal_research_nav_reconciliation import (
    NavResolution,
    reconcile_research_nav,
)
from apps.data_center.infrastructure.research_transaction_receipts import (
    RetainedNavSource,
    TransactionRead,
)
from tests.unit.data_center.test_personal_research_nav_reconciliation import OP, RESERVATION


def _observation():
    m = RESERVATION.mandate
    row = replay_nav_ledger(m.book, (m.pending,)).rows[0]
    t = m.binding.target
    return TransactionRead(
        t.system_identifier,
        t.database_oid,
        t.database_name,
        m.reader_role,
        RESERVATION.backend_pid + 1,
        m.pending.lease.transaction_id,
        "aborted",
        True,
        m.pending.at,
        (OP, RESERVATION.backend_pid, row.payload, row.digest),
        None,
    )


def _source(read, approval=None):
    def unused(*args):
        raise AssertionError("no DB or original reads here")

    return RetainedNavSource(
        lambda op: RESERVATION,
        lambda op: (
            "test-only",
            RESERVATION.reservation_id,
            approval or _observation().approval,
            read,
            None,
        ),
        nullcontext,
        unused,
        unused,
    )


@pytest.mark.parametrize("status", ["in progress", None])
def test_no_final_xid_cannot_return_a_witness(status):
    assert _source(replace(_observation(), status=status)).witness(OP) is None


def test_empty_head_does_not_imply_a_commit_or_an_abort():
    read = _observation()
    assert _source(replace(read, visible=False)).witness(OP) is None
    # Only the independent, final PG abort provides this candidate witness.
    assert _source(read).witness(OP).outcome is NavResolution.ROLLED_BACK
    with pytest.raises(NavExecutionError):
        _source(replace(read, status="committed")).witness(OP)


@pytest.mark.parametrize(
    "delta",
    [
        {"system_identifier": "wrong"},
        {"database_oid": 0},
        {"database_name": "other"},
        {"reader_role": "other"},
        {"reader_pid": RESERVATION.backend_pid},
        {"xid": "1"},
        {"reader_pid": True},
        {"approval": ()},
        {"visible": 1},
    ],
)
def test_bad_independent_origin_is_not_a_witness(delta):
    source = _source(replace(_observation(), **delta))
    assert reconcile_research_nav(operation_id=OP, source=source).outcome is NavResolution.CONFLICT


def test_issuer_and_observer_must_return_the_same_approval():
    source = _source(_observation(), ("other",))
    with pytest.raises(NavExecutionError):
        source.witness(OP)
