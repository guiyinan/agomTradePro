"""A reservation, a transaction and the independently retained final witness must agree."""

from dataclasses import replace

import pytest

from apps.data_center.application.personal_research_nav_execution import nav_execution_lease_hash
from apps.data_center.application.personal_research_nav_ledger import replay_nav_ledger
from apps.data_center.infrastructure.personal_research_nav_reconciliation import (
    NavReservation,
    NavResolution,
    NavWitness,
    _compare_witness,
    reconcile_research_nav,
)
from apps.data_center.infrastructure.personal_research_nav_writer import NavMandate
from tests.unit.data_center.test_personal_research_nav_ledger import BINDING, BOOK, FIRST

MANDATE = NavMandate(BOOK, BINDING, (), FIRST, "reader")
OP = FIRST.request.operation_id
DIGEST = replay_nav_ledger(BOOK, (FIRST,)).rows[-1].digest
RESERVATION = NavReservation("retained", MANDATE, 321, DIGEST)
WITNESS = NavWitness(
    "independent",
    "retained",
    OP,
    321,
    nav_execution_lease_hash(FIRST.lease),
    DIGEST,
    DIGEST,
    NavResolution.COMMITTED,
)


@pytest.mark.parametrize(
    "status,witness,expected",
    [
        ("committed", None, NavResolution.PENDING),
        ("aborted", None, NavResolution.PENDING),
        (None, WITNESS, NavResolution.PENDING),
        ("in progress", WITNESS, NavResolution.PENDING),
        ("committed", WITNESS, NavResolution.COMMITTED),
        ("aborted", WITNESS, NavResolution.CONFLICT),
        (
            "aborted",
            replace(WITNESS, outcome=NavResolution.ROLLED_BACK, head_digest=""),
            NavResolution.ROLLED_BACK,
        ),
        (
            "committed",
            replace(WITNESS, outcome=NavResolution.ROLLED_BACK, head_digest=""),
            NavResolution.CONFLICT,
        ),
    ],
)
def test_requires_affirmative_transaction_and_independent_witness(status, witness, expected):
    assert _compare_witness(RESERVATION, status, witness, "") is expected


@pytest.mark.parametrize(
    "change",
    [
        {"witness_id": ""},
        {"reservation_id": "different"},
        {"operation_id": FIRST.request.target.publication_id},
        {"lease_hash": "f" * 64},
        {"backend_pid": 322},
        {"digest": "a" * 64},
        {"head_digest": ""},
        {"outcome": "committed"},
    ],
)
def test_different_witness_identity_is_not_confirmation(change):
    assert (
        _compare_witness(RESERVATION, "committed", replace(WITNESS, **change), "")
        is NavResolution.CONFLICT
    )


def test_missing_reservation_never_opens_writer_or_reader():
    class Missing:
        def reopen(self, operation_id):
            assert operation_id == OP
            return None

    result = reconcile_research_nav(operation_id=OP, source=Missing())
    assert result.outcome is NavResolution.PENDING and result.operation_id == OP
