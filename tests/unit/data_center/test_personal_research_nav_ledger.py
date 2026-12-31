"""Synthetic independent receipts for a single isolated research ledger."""

from dataclasses import replace
from uuid import UUID

import pytest

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionAction,
    NavExecutionError,
    NavExecutionRequest,
    NavPointer,
    nav_execution_request_hash,
    nav_publication_members_hash,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    NavLedgerScope,
    SharedBatch,
    SharedCharge,
    replay_nav_ledger,
)
from tests.unit.data_center.test_personal_research_nav_execution import fixture, identifier

SCOPE, GROUP, BINDING, _, ACTOR, LEASE, HEAD, REQUEST, METER, NOW, _ = fixture()
BOOK = NavLedgerScope(
    "book",
    "pool-nav",
    UUID(int=45),
    BINDING.pool,
    ACTOR.tenant_id,
    ACTOR.owner_id,
    "2026-Q3",
    "indicator",
)
TARGET = REQUEST.target


def change(n, prior=None, target=TARGET, *, rollback=False, charged=True, activation=None):
    before = NavPointer(prior.request.target, prior.request.operation_id) if prior else HEAD.current
    action = NavExecutionAction.ROLLBACK if rollback else NavExecutionAction.ACTIVATE
    request = NavExecutionRequest(action, identifier(n), before, target)
    lease = replace(
        LEASE,
        lease_id=f"lease-{n}",
        operation_id=request.operation_id,
        action=action,
        request_hash=nav_execution_request_hash(request),
        transaction_id=str(10000 + n),
    )
    meter = replace(
        METER,
        operation_id=request.operation_id,
        action=action,
        receipt_id=f"receipt-{n}",
        receipt_hash=f"{n:064x}",
        quote_count=0,
        daily_bar_count=0,
        valuation_count=0,
        q3_total_count=0,
        charged_nav_count=10 if charged else 0,
        prior_nav_keys=() if charged else METER.nav_keys,
    )
    return NavChange(
        SCOPE,
        GROUP,
        request,
        lease,
        meter,
        activation or (f"activation-{n}" if target else None),
        f"audit-{n}",
        NOW,
    )


FIRST = change(1)
EMPTY = change(2, FIRST, None, rollback=True, charged=False)
SECOND = replace(TARGET, publication_id=identifier(200), publication_hash="d" * 64)
REOPEN = change(3, EMPTY, SECOND, charged=False)
NEXT = change(
    4,
    REOPEN,
    replace(SECOND, publication_id=identifier(201), publication_hash="e" * 64),
    charged=False,
)
BACK = change(5, NEXT, SECOND, rollback=True, charged=False, activation=REOPEN.activation_id)


def test_withdraw_reopen_rotate_and_restore_original_activation():
    history = FIRST, EMPTY, REOPEN, NEXT, BACK
    withdrawn = replay_nav_ledger(BOOK, history[:2])
    assert withdrawn.head.current == NavPointer(None, EMPTY.request.operation_id)
    assert withdrawn.activation_id is None
    assert withdrawn.charged == frozenset(METER.nav_keys)
    state = replay_nav_ledger(BOOK, history)
    assert state.head.current == NavPointer(SECOND, BACK.request.operation_id)
    assert state.activation_id == REOPEN.activation_id
    assert state.charged == withdrawn.charged
    assert state.rows[:2] == withdrawn.rows
    assert len(state.publications) == 3 and len(state.rows) == 5
    assert state.rows[-1].previous_hash == state.rows[-2].digest
    assert state.head.journal_hash == state.rows[-1].digest


def test_rollback_preserves_physical_requests_even_with_a_shared_supplement():
    shared = replace(GROUP, physical_request_count=11, supplement_request_count=1)
    withdrawal = replace(EMPTY, group=shared)
    state = replay_nav_ledger(BOOK, (replace(FIRST, group=shared), withdrawal))
    assert state.charged == frozenset(METER.nav_keys)
    with pytest.raises(NavExecutionError):
        replay_nav_ledger(BOOK, (FIRST, withdrawal))


def test_replay_rejects_boolean_supplement_count():
    invalid = replace(GROUP, physical_request_count=11, supplement_request_count=True)
    with pytest.raises(NavExecutionError):
        replay_nav_ledger(BOOK, (replace(FIRST, group=invalid),))


def test_withdrawn_fact_conflicts_even_after_its_edge_is_hidden():
    bad = replace(TARGET.members[0], raw_audit_hash="f" * 64)
    members = (bad, *TARGET.members[1:])
    conflict = replace(SECOND, members=members, members_hash=nav_publication_members_hash(members))
    with pytest.raises(NavExecutionError, match="conflicting"):
        replay_nav_ledger(BOOK, (FIRST, EMPTY, change(3, EMPTY, conflict, charged=False)))


@pytest.mark.parametrize(
    "history",
    [
        (FIRST, EMPTY, change(3, EMPTY, SECOND, charged=True)),
        (FIRST, EMPTY, replace(REOPEN, activation_id=FIRST.activation_id)),
        (FIRST, EMPTY, REOPEN, NEXT, replace(BACK, activation_id=NEXT.activation_id)),
        (FIRST, EMPTY, change(1, EMPTY, SECOND, charged=False)),
        (FIRST, EMPTY, REOPEN, change(4, REOPEN, TARGET, rollback=True, charged=False)),
        (FIRST, replace(EMPTY, audit_id=FIRST.audit_id)),
        (FIRST, replace(EMPTY, lease=FIRST.lease)),
        (replace(FIRST, lease=replace(FIRST.lease, actor=replace(ACTOR, owner_id="bad"))),),
        (replace(FIRST, at=LEASE.valid_until),),
        (replace(FIRST, request=replace(FIRST.request, target=SECOND)),),
        (EMPTY,),
        (FIRST, FIRST),
        (FIRST, EMPTY, change(3, EMPTY, TARGET, charged=False)),
    ],
)
def test_invalid_edges_fail_closed(history):
    with pytest.raises(NavExecutionError):
        replay_nav_ledger(BOOK, history)


def batch(category, count):
    charges = tuple(
        SharedCharge(
            category,
            f"{i:064x}",
            BOOK.q3_period if category == "q3" else None,
            BOOK.q3_unit if category == "q3" else None,
        )
        for i in range(count)
    )
    return SharedBatch(
        identifier(501), "receipt-x", "audit-x", SCOPE.nav_date, "a" * 64, "b" * 64, charges
    )


def test_external_totals_are_rebuilt_from_distinct_charges():
    charges = sum(
        (
            batch(cat, n).charges
            for cat, n in (("quote", 24), ("daily_bar", 24), ("valuation", 14), ("q3", 140))
        ),
        (),
    )
    external = replace(batch("quote", 1), charges=charges)
    nav = replace(
        FIRST,
        meter=replace(
            FIRST.meter, quote_count=24, daily_bar_count=24, valuation_count=14, q3_total_count=140
        ),
    )
    state = replay_nav_ledger(BOOK, (external, nav))
    assert len(state.rows) == 2 and len(state.charged) == 10
    with pytest.raises(NavExecutionError):
        replay_nav_ledger(BOOK, (external, FIRST))


@pytest.mark.parametrize(
    "category,count",
    [("quote", 25), ("valuation", 15), ("daily_bar", 25), ("q3", 141), ("nav", 1), ("q3", 0)],
)
def test_external_limits_apply_without_any_visible_nav(category, count):
    with pytest.raises(NavExecutionError):
        replay_nav_ledger(BOOK, (batch(category, count),))


def test_q3_and_cross_receipt_identity():
    ext = batch("q3", 1)
    for second in (
        replace(ext, operation_id=identifier(502), receipt_id="other", audit_id="other"),
        replace(ext, charges=(replace(ext.charges[0], unit="other"),)),
        replace(ext, charges=(replace(ext.charges[0], period="other"),)),
    ):
        with pytest.raises(NavExecutionError):
            replay_nav_ledger(
                BOOK, (ext, second) if second.operation_id != ext.operation_id else (second,)
            )
