"""The close must never infer an unused request from a missing business row."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from apps.data_center.calendar_readback_composition import settle_calendar_close
from apps.data_center.infrastructure.calendar_close_controller import (
    CalendarCloseController,
    CalendarRound,
)
from apps.data_center.infrastructure.calendar_close_journal import (
    CalendarJournal,
    JournalIdentity,
    _entry,
    history_head,
)
from core.exceptions import DataFetchError
from tests.unit.data_center.test_calendar_egress_readback import NOW, _rows, _seal


def approved(pin):
    return CalendarRound(
        generation=uuid4(),
        actor_id="django-user:17",
        actor_sha256=pin.actor_sha256,
        authority_sha256=pin.authority_sha256,
        bindings=tuple(r.key.binding for r in pin.records),
        cutoff=pin.cutoff,
        valid_until=pin.valid_until,
        pointers=pin.pointers,
        target=replace(pin.target, writer_pids=()),
        prior_head=history_head(()),
        request_limit=2,
    )


@pytest.fixture
def pair(monkeypatch):
    pin = _seal()
    scope = approved(pin)
    clock = Mock(return_value=NOW)
    live = Mock(return_value=scope)
    histories = [[], []]
    stores = [
        CalendarJournal(JournalIdentity(str(n), "journal", 42, "writer", "reader"), Mock(), Mock())
        for n in (101, 102)
    ]

    @contextmanager
    def transaction(store, digest, *, write):
        assert len(digest) == 64
        rows = histories[stores.index(store)]
        yield tuple(rows), rows.append if write else None

    monkeypatch.setattr(CalendarJournal, "transaction", transaction)

    def start(confirm=pin.records.__contains__):
        return CalendarCloseController(
            scope, *stores, clock=clock, reopen_guard=live, confirm_delivery=confirm
        )

    return pin, start, histories, clock, live


def grant(controller, pin, n):
    return controller(
        actor_id="django-user:17",
        writer_pid=pin.target.writer_pids[n],
        intent_sha256=pin.records[n].key.binding.intent_sha256,
    )


def capture(controller, pin, n):
    g = grant(controller, pin, n)
    record = pin.records[n]
    assert g.witness.reopen_unused(g.slot) == g.slot
    assert g.owner.bind_once(record.key) == record.key
    debit = g.witness.reopen_debit(g.slot)
    assert debit.key == g.owner.reopen(record.key)
    g.owner.await_readback(record)
    assert g.witness.reopen_pending(debit) == record
    return g


def settle(controller, seal):
    cursor = Mock()
    cursor.fetchall.return_value = [tuple(_rows(seal))]
    with patch("apps.data_center.infrastructure.calendar_egress_readback.verify_calendar_fact"):
        return settle_calendar_close(controller=controller, pin=seal, cursor=cursor)


def test_original_ids_survive_restart_and_only_one_pair_can_settle(pair):
    pin, start, rows, _, _ = pair
    with pytest.raises(DataFetchError):
        grant(start(), pin, 1)
    capture(start(), pin, 0)
    with pytest.raises(DataFetchError):
        grant(start(), pin, 0)
    capture(start(), pin, 1)
    controller = start()
    seal = controller.reopen()
    assert seal == replace(pin, head_sha256=seal.head_sha256)
    assert seal == controller.witness.reopen()
    assert not hasattr(controller, "settle_once")
    cursor = Mock()
    cursor.fetchall.return_value = []
    with pytest.raises(ValueError, match="observation missing"):
        settle_calendar_close(controller=controller, pin=seal, cursor=cursor)
    assert len(rows[0]) == len(rows[1]) == 4
    head = settle(controller, seal)
    assert head == start().witness.reopen_settlement(seal)
    assert rows[0] == rows[1] and len(rows[0]) == 6
    with pytest.raises(DataFetchError):
        settle(start(), seal)


def test_competing_claims_and_unconfirmed_attempts_never_release_quota(pair):
    pin, start, rows, _, _ = pair
    winner, late = grant(start(), pin, 0), grant(start(), pin, 0)
    winner.owner.bind_once(pin.records[0].key)
    with pytest.raises(DataFetchError):
        late.owner.bind_once(replace(pin.records[0].key, request_id=uuid4()))
    for n in (0, 1):
        with pytest.raises(DataFetchError):
            grant(start(), pin, n)
    assert len(rows[0]) == len(rows[1]) == 1
    rows[0].clear()
    with pytest.raises(DataFetchError):
        grant(start(), pin, 0)
    assert len(rows[1]) == 1


def test_failed_settlement_cannot_be_invoked_twice(pair):
    pin, start, rows, _, _ = pair
    for n in (0, 1):
        capture(start(), pin, n)
    controller = start()
    seal = controller.reopen()
    with pytest.raises(ValueError):
        settle(controller, replace(seal, attempts=tuple(reversed(seal.attempts))))
    assert len(rows[0]) == 4
    with patch.object(controller, "_finish_settlement", side_effect=TimeoutError):
        with pytest.raises(TimeoutError):
            settle(controller, seal)
    assert len(rows[0]) == len(rows[1]) == 5
    with pytest.raises(DataFetchError):
        settle(start(), seal)
    with pytest.raises(DataFetchError):
        start().witness.reopen_settlement(seal)


def test_guard_and_pid_rechecked_before_debit_and_after_commit(pair):
    pin, start, rows, clock, live = pair
    g = grant(start(), pin, 0)
    target = g.slot.writer_target
    assert (target.system_identifier, target.database_name, target.database_oid) == (
        pin.target.system_identifier,
        pin.target.database_name,
        pin.target.database_oid,
    )
    original = live.return_value
    live.return_value = replace(original, generation=uuid4())
    with pytest.raises(DataFetchError):
        g.owner.bind_once(pin.records[0].key)
    assert not rows[0]
    live.return_value = original
    g.owner.bind_once(pin.records[0].key)
    with pytest.raises(DataFetchError):
        g.witness.reopen_debit(replace(g.slot, writer_pid=80))
    clock.return_value = original.valid_until
    with pytest.raises(DataFetchError):
        g.owner.await_readback(pin.records[0])
    assert len(rows[0]) == 1


def test_clock_rollback_or_mismatched_pair_cannot_advance(pair):
    pin, start, rows, clock, _ = pair
    clock.return_value = NOW + timedelta(seconds=1)
    g = grant(start(), pin, 0)
    g.owner.bind_once(pin.records[0].key)
    clock.return_value = NOW
    with pytest.raises(DataFetchError):
        g.owner.reopen(pin.records[0].key)
    clock.return_value = NOW + timedelta(seconds=2)
    with pytest.raises(DataFetchError):
        g.owner.await_readback(pin.records[1])
    assert len(rows[0]) == 1


def test_dispatch_and_external_controller_share_clock_floor(pair):
    pin, start, rows, clock, _ = pair
    clock.return_value = NOW + timedelta(microseconds=1)
    g = grant(start(), pin, 0)
    clock.return_value = NOW
    with pytest.raises(DataFetchError):
        g.clock()
    assert not rows[0]


def test_lost_http_ack_blocks_next_exchange_and_settlement(pair):
    pin, start, rows, _, _ = pair
    capture(start(), pin, 0)
    lost = start(lambda record: False)
    with pytest.raises(DataFetchError):
        grant(lost, pin, 1)
    assert len(rows[0]) == 2
    capture(start(), pin, 1)
    with pytest.raises(DataFetchError):
        lost.reopen()
    assert len(rows[0]) == 4


def test_next_day_requires_full_settled_history_and_unused_budget(pair):
    pin, start, rows, _, _ = pair
    controller = start()
    capture(controller, pin, 0)
    capture(controller, pin, 1)
    later = NOW + timedelta(days=1)
    base = controller.scope
    bindings = tuple(
        replace(b, day=later.date(), end=later.date(), intent_sha256=str(n + 6) * 64)
        for n, b in enumerate(base.bindings)
    )

    def next_slot(limit, prior, requested=bindings):
        scope = replace(
            base,
            generation=uuid4(),
            cutoff=later,
            valid_until=later + timedelta(minutes=5),
            bindings=requested,
            prior_head=prior,
            request_limit=limit,
        )
        service = CalendarCloseController(
            scope,
            controller._store,
            controller._independent,
            clock=lambda: later,
            reopen_guard=lambda: scope,
            confirm_delivery=lambda _: False,
        )
        return service(
            actor_id=scope.actor_id, writer_pid=29, intent_sha256=requested[0].intent_sha256
        )

    partial = history_head(tuple(rows[1]))
    with pytest.raises(DataFetchError):
        next_slot(4, partial)
    head = settle(controller, controller.reopen())
    with pytest.raises(DataFetchError):
        next_slot(4, partial)
    with pytest.raises(DataFetchError):
        next_slot(3, head)
    with pytest.raises(DataFetchError):
        next_slot(
            4,
            head,
            (replace(bindings[0], intent_sha256=base.bindings[0].intent_sha256), bindings[1]),
        )
    assert next_slot(4, head).slot.head_sha256 == head
    assert len(rows[0]) == len(rows[1]) == 6


def test_native_journal_rows_reject_lossy_and_implicit_types(pair):
    pin, start, rows, _, _ = pair
    capture(start(), pin, 0)
    charge = rows[0][0]
    assert _entry(tuple(charge)) == charge
    for bad in (
        charge[:-1],
        charge._replace(writer_pid=True),
        charge._replace(position=True),
        charge._replace(day=NOW),
        charge._replace(request_id=str(charge.request_id)),
        charge._replace(observed=NOW.isoformat()),
        charge._replace(payload=b"{}"),
    ):
        with pytest.raises(DataFetchError):
            _entry(tuple(bad))
