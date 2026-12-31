"""The close must never infer an unused request from a missing business row."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
import requests

from apps.data_center.application.calendar_dispatch import calendar_delivery_digest
from apps.data_center.application.calendar_publication_operations import (
    CapturedExchangeCalendarSnapshot,
)
from apps.data_center.calendar_close_composition import CalendarCloseHandoff
from apps.data_center.calendar_readback_composition import settle_calendar_close
from apps.data_center.infrastructure.calendar_close_controller import (
    CalendarCloseController,
    CalendarRound,
    CalendarWorkerInstance,
)
from apps.data_center.infrastructure.calendar_close_journal import (
    CalendarJournal,
    JournalIdentity,
    _entry,
    history_head,
)
from apps.data_center.infrastructure.calendar_egress_readback import FACT_FIELDS, RAW_FIELDS
from apps.data_center.interface.calendar_publication_presenters import present_calendar_capture
from core.exceptions import DataFetchError
from tests.unit.data_center.test_calendar_egress_readback import NOW, _rows, _seal
from tests.unit.data_center.test_calendar_readback_fact import _case


def approved(pin, worker):
    return CalendarRound(
        generation=uuid4(),
        worker_instance_id=worker.instance_id,
        capture_url=URL,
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
    return _pair(monkeypatch, pin)


def _pair(monkeypatch, pin):
    worker = CalendarWorkerInstance()
    scope = approved(pin, worker)
    clock = Mock(return_value=pin.cutoff)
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

    def start(confirm=pin.records.__contains__, *, task=False):
        return CalendarCloseController(
            scope,
            *stores,
            clock=clock,
            reopen_guard=live,
            confirm_delivery=confirm,
            confirm_no_reply=lambda _: True,
            worker=None if task else worker,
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
    controller = start(task=True)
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
        settle(start(task=True), seal)


def test_committed_pair_requires_stable_journals_during_reply_check(pair):
    pin, start, rows, _, _ = pair
    for n in (0, 1):
        capture(start(), pin, n)
    task = start(task=True)
    seal = task.reopen()
    settle(task, seal)

    def changed(record):
        if record == pin.records[1]:
            rows[1].pop()
        return True

    with pytest.raises(DataFetchError):
        start(confirm=changed, task=True).witness.reopen_settlement(seal)
    assert [len(side) for side in rows] == [6, 5]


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
    controller = start(task=True)
    seal = controller.reopen()
    with pytest.raises(ValueError):
        settle(controller, replace(seal, attempts=tuple(reversed(seal.attempts))))
    assert len(rows[0]) == 4
    with patch.object(controller, "_finish_settlement", side_effect=TimeoutError):
        with pytest.raises(TimeoutError):
            settle(controller, seal)
    assert len(rows[0]) == len(rows[1]) == 5
    with pytest.raises(DataFetchError):
        settle(start(task=True), seal)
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
        worker = CalendarWorkerInstance()
        scope = replace(
            base,
            generation=uuid4(),
            worker_instance_id=worker.instance_id,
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
            confirm_no_reply=lambda _: True,
            worker=worker,
        )
        return service(
            actor_id=scope.actor_id, writer_pid=29, intent_sha256=requested[0].intent_sha256
        )

    partial = history_head(tuple(rows[1]))
    with pytest.raises(DataFetchError):
        next_slot(4, partial)
    head = settle(start(task=True), controller.reopen())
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


URL = "https://calendar.example.test/api/data-center/exchange-calendars/snapshots/capture/"


class _Originals:
    def __init__(self):
        self.rows = {}

    def retain_once(self, delivery):
        key = delivery.generation, delivery.intent_sha256
        assert key not in self.rows
        self.rows[key] = (delivery,)

    def reopen(self, generation, intent_sha256):
        return self.rows.get((generation, intent_sha256), ())


def _http(record):
    b = record.key.binding
    r = requests.Response()
    r.request = requests.Request(
        "POST",
        URL,
        headers={"X-Calendar-Intent": b.intent_sha256},
        json={
            "capture_protocol": "calendar-close-v1",
            "exchange": b.exchange,
            "coverage_start": b.start.isoformat(),
            "coverage_end": b.end.isoformat(),
        },
    ).prepare()
    r.url = URL
    r.status_code = 201
    r.headers.update(
        {"Content-Type": "application/json", "X-Calendar-Receipt": calendar_delivery_digest(record)}
    )
    value = CapturedExchangeCalendarSnapshot(
        record.snapshot, record.completed_at, record.recorded_at, None
    )
    r._content = json.dumps(
        {"success": True, "outcome": "success", "data": present_calendar_capture(value)}
    ).encode()
    return r


def _handoff(pair, originals, *, worker=False, url=URL):
    _, start, _, clock, guard = pair
    base = start()
    return CalendarCloseHandoff(
        base.scope,
        base._store,
        base._independent,
        clock=clock,
        reopen_guard=guard,
        originals=originals,
        retain_once=None if worker else originals.retain_once,
        worker=base._worker if worker else None,
        capture_url=url,
    )


def test_original_task_prepares_only_next_approved_post_without_charging(pair):
    pin, _, histories, _, _ = pair
    originals = _Originals()
    task = _handoff(pair, originals)
    worker = _handoff(pair, originals, worker=True)
    a, b = (r.key.binding for r in pin.records)
    assert task.capture_post(a.intent_sha256) == {
        "url": URL,
        "headers": {"X-Calendar-Intent": a.intent_sha256},
        "json": {
            "capture_protocol": "calendar-close-v1",
            "exchange": "SSE",
            "coverage_start": a.start.isoformat(),
            "coverage_end": a.end.isoformat(),
        },
        "allow_redirects": False,
    }
    for owner, intent in ((worker, a.intent_sha256), (task, b.intent_sha256), (task, "bad")):
        with pytest.raises(DataFetchError):
            owner.capture_post(intent)
    assert list(map(len, histories)) == [0, 0]
    capture(worker.controller, pin, 0)
    for binding in (a, b):
        with pytest.raises(DataFetchError):
            task.capture_post(binding.intent_sha256)
    task.accept_response(_http(pin.records[0]), open_reader=Mock())
    assert task.capture_post(b.intent_sha256)["json"]["exchange"] == "SZSE"
    key, (saved,) = next(iter(originals.rows.items()))
    originals.rows[key] = (replace(saved, capture_protocol="legacy"),)
    with pytest.raises(DataFetchError):
        task.capture_post(b.intent_sha256)
    assert list(map(len, histories)) == [2, 2]


@pytest.mark.parametrize("worker", [False, True])
def test_capture_address_must_match_original_approval(pair, worker):
    with pytest.raises(DataFetchError):
        _handoff(pair, _Originals(), worker=worker, url=URL.replace("calendar.", "other."))
    assert pair[2] == [[], []]


def test_replacing_client_and_response_urls_together_cannot_steer_retention(pair):
    pin, _, histories, _, _ = pair
    originals = _Originals()
    task = _handoff(pair, originals)
    capture(_handoff(pair, originals, worker=True).controller, pin, 0)
    reply = _http(pin.records[0])
    task._url = reply.url = reply.request.url = URL.replace(".test/", ".test:8443/")
    with pytest.raises(DataFetchError):
        task.accept_response(reply, open_reader=Mock())
    assert not originals.rows and list(map(len, histories)) == [2, 2]


def test_origin_changes_both_store_approval_and_live_guard(pair):
    pin, start, histories, clock, guard = pair
    worker = start()
    other = replace(worker.scope, capture_url=URL.replace("calendar.", "other."))
    guard.return_value = other
    alternate = CalendarCloseHandoff(
        other,
        worker._store,
        worker._independent,
        clock=clock,
        reopen_guard=guard,
        originals=_Originals(),
        retain_once=Mock(),
        capture_url=other.capture_url,
    )
    assert worker.approval != alternate.controller.approval
    with pytest.raises(DataFetchError):
        grant(worker, pin, 0)
    assert histories == [[], []]


def test_archived_origin_must_match_before_next_grant(pair):
    pin, _, histories, _, _ = pair
    originals = _Originals()
    task = _handoff(pair, originals)
    worker = _handoff(pair, originals, worker=True).controller
    capture(worker, pin, 0)
    task.accept_response(_http(pin.records[0]), open_reader=Mock())
    key, (saved,) = next(iter(originals.rows.items()))
    assert saved.capture_url == URL
    originals.rows[key] = (replace(saved, capture_url=URL.replace("calendar.", "other.")),)
    with pytest.raises(DataFetchError):
        grant(worker, pin, 1)
    assert list(map(len, histories)) == [2, 2]


def test_ordinary_setting_cannot_substitute_worker(pair):
    from types import SimpleNamespace

    from django.test import override_settings

    from apps.data_center import calendar_publication_operations_composition as capture

    worker = _handoff(pair, _Originals(), worker=True)
    scope = worker.controller.scope
    request = SimpleNamespace(
        headers={"X-Calendar-Intent": scope.bindings[0].intent_sha256},
        resolver_match=SimpleNamespace(view_name="api_data_center:dc-calendar-capture"),
    )
    with (
        override_settings(CALENDAR_CAPTURE_CONTROLLER=worker.controller),
        patch.object(capture, "connections") as connections,
        pytest.raises(DataFetchError, match="Calendar controller unavailable"),
    ):
        capture._controller_dispatch(request, scope.actor_id)
    connections.__getitem__.assert_not_called()


def test_worker_requires_dedicated_startup_and_original_read_only_handoff(pair, monkeypatch):
    import sys

    from django.conf import settings
    from django.test import override_settings

    from apps.data_center import calendar_close_composition as close

    worker = _handoff(pair, _Originals(), worker=True)
    task = _handoff(pair, _Originals())
    monkeypatch.setattr(close, "_worker", None)
    monkeypatch.setenv("CALENDAR_CAPTURE_CONTROLLER", "not-a-controller")
    assert close.calendar_worker_controller() is None
    with pytest.raises(DataFetchError):
        close.bind_calendar_capture_worker(worker)
    assert not hasattr(settings, "CALENDAR_CAPTURE_CONTROLLER")
    with override_settings(
        SETTINGS_MODULE="core.settings.calendar_capture", CALENDAR_CAPTURE_CONTROLLER=None
    ):
        with pytest.raises(DataFetchError):
            close.calendar_worker_controller()
        with pytest.raises(DataFetchError):
            close.bind_calendar_capture_worker(task)
        with pytest.raises(DataFetchError):
            close.bind_calendar_capture_worker(worker.controller)
        with patch.dict(sys.modules, {"core.asgi": sys}), pytest.raises(DataFetchError):
            close.bind_calendar_capture_worker(worker)
        assert settings.CALENDAR_CAPTURE_CONTROLLER is None
        monkeypatch.delitem(sys.modules, "core.asgi", raising=False)
        monkeypatch.delitem(sys.modules, "core.wsgi", raising=False)
        close.bind_calendar_capture_worker(worker)
        assert settings.CALENDAR_CAPTURE_CONTROLLER is worker.controller
        assert close.calendar_worker_controller() is worker.controller
        with pytest.raises(DataFetchError):
            close.bind_calendar_capture_worker(worker)
        with patch.object(close.os, "getpid", return_value=-1), pytest.raises(DataFetchError):
            close.calendar_worker_controller()
        with (
            override_settings(CALENDAR_CAPTURE_CONTROLLER=task.controller),
            pytest.raises(DataFetchError),
        ):
            close.calendar_worker_controller()
        with override_settings(CALENDAR_CAPTURE_CONTROLLER=None), pytest.raises(DataFetchError):
            close.calendar_worker_controller()
    with pytest.raises(DataFetchError):
        close.calendar_worker_controller()
    assert pair[2] == [[], []]


def test_bound_worker_dispatch_uses_original_read_only_handoff(pair, monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from django.test import override_settings

    from apps.data_center import calendar_close_composition as close
    from apps.data_center import calendar_publication_operations_composition as capture

    monkeypatch.setattr(close, "_worker", None)
    for name in ("core.asgi", "core.wsgi"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    originals = _Originals()
    worker = _handoff(pair, originals, worker=True)
    pin = pair[0].target
    pid = pin.writer_pids[0]
    scope = worker.controller.scope
    binding = scope.bindings[0]
    db = MagicMock(
        vendor="postgresql", in_atomic_block=True, commit_on_exit=True, needs_rollback=False
    )
    db.connection.info.backend_pid = pid
    db.run_on_commit = []
    db.on_commit.side_effect = lambda fn: db.run_on_commit.append((set(), fn, False))
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [
        (pid, pin.system_identifier, pin.database_name, pin.database_oid, False, "off")
    ]
    request = SimpleNamespace(
        headers={"X-Calendar-Intent": binding.intent_sha256},
        resolver_match=SimpleNamespace(view_name="api_data_center:dc-calendar-capture"),
    )
    with (
        override_settings(
            SETTINGS_MODULE="core.settings.calendar_capture", CALENDAR_CAPTURE_CONTROLLER=None
        ),
        patch.object(capture, "connections", {"default": db}),
    ):
        close.bind_calendar_capture_worker(worker)
        dispatch = capture._controller_dispatch(request, scope.actor_id)
        dispatch.require_scope(binding.exchange, binding.start, binding.end)
        with patch.object(worker, "_originals", _Originals()), pytest.raises(DataFetchError):
            capture._controller_dispatch(request, scope.actor_id)
        with (
            patch.object(worker, "_retain_once", originals.retain_once),
            pytest.raises(DataFetchError),
        ):
            capture._controller_dispatch(request, scope.actor_id)
        with pytest.raises(AttributeError):
            worker.controller = _handoff(pair, originals).controller
    cursor.execute.assert_called_once()
    assert pair[2] == [[], []]


@pytest.fixture
def before_shenzhen_reply(monkeypatch):
    first, second = _case(), _case("SZSE", offset_us=10)
    a, b = first[0], second[0]
    b = replace(b, key=replace(b.key, binding=replace(b.key.binding, intent_sha256="c" * 64)))
    at = a.completed_at
    template = _seal()
    pin = replace(
        template,
        cutoff=at,
        valid_until=at + timedelta(minutes=5),
        records=(a, b),
        attempts=(a.key.request_id, b.key.request_id),
        pointers=tuple(replace(p, updated_at=at) for p in template.pointers),
    )
    pair = _pair(monkeypatch, pin)
    _, _, _, clock, _ = pair
    originals = _Originals()
    task = _handoff(pair, originals)
    dedicated = _handoff(pair, originals, worker=True)
    worker = dedicated.controller
    cursor = Mock()
    reader = Mock(return_value=nullcontext(cursor))
    for n, record in enumerate((a, b)):
        clock.return_value = record.completed_at
        g = grant(worker, pin, n)
        g.owner.bind_once(record.key)
        clock.return_value = record.recorded_at
        g.owner.await_readback(record)
        if n == 0:
            with pytest.raises(DataFetchError):
                dedicated.accept_response(_http(a), open_reader=reader)
            with pytest.raises(DataFetchError):
                grant(worker, pin, 1)
            assert task.accept_response(_http(a), open_reader=reader) is None
            reader.assert_not_called()
            with pytest.raises(DataFetchError):
                task.accept_response(_http(a), open_reader=reader)
    row = _rows(pin)
    row[23] = [b.audited_at, a.audited_at]
    row[24 : 24 + len(FACT_FIELDS) + len(RAW_FIELDS)] = [
        [first[i][key], second[i][key]]
        for i, fields in ((1, FACT_FIELDS), (2, RAW_FIELDS))
        for key in fields
    ]
    cursor.fetchall.return_value = [tuple(row)]
    return pair, task, originals, reader, cursor


def test_real_five_table_validation_after_only_the_two_received_replies(before_shenzhen_reply):
    pair, task, originals, reader, cursor = before_shenzhen_reply
    pin, _, histories, _, _ = pair
    b = pin.records[1]
    head = task.accept_response(_http(b), open_reader=reader)
    assert head == history_head(tuple(histories[0])) == history_head(tuple(histories[1]))
    assert len(histories[0]) == 6 and len(originals.rows) == 2
    with pytest.raises(DataFetchError):
        task.accept_response(_http(b), open_reader=reader)
    reader.assert_called_once_with()
    cursor.execute.assert_called_once()


@pytest.mark.parametrize("missing", [0, 1])
def test_committed_pair_needs_both_original_replies(before_shenzhen_reply, missing):
    pair, task, originals, reader, cursor = before_shenzhen_reply
    pin, _, histories, _, _ = pair
    finish = task.controller._finish_settlement

    def lose_reply(prepared, body):
        head = finish(prepared, body)
        intent = pin.records[missing].key.binding.intent_sha256
        del originals.rows[task.controller.scope.generation, intent]
        return head

    with (
        patch.object(task.controller, "_finish_settlement", lose_reply),
        pytest.raises(DataFetchError),
    ):
        task.accept_response(_http(pin.records[1]), open_reader=reader)
    with pytest.raises(DataFetchError):
        task.accept_response(_http(pin.records[1]), open_reader=reader)
    assert histories[0] == histories[1] and len(histories[0]) == 6
    assert tuple(row.request_id for row in histories[0] if row.request_id) == pin.attempts
    assert len(originals.rows) == 1
    reader.assert_called_once_with()
    cursor.execute.assert_called_once()


def test_concurrent_readback_after_lost_commit_ack_is_read_only(before_shenzhen_reply):
    pair, task, originals, reader, cursor = before_shenzhen_reply
    pin, _, histories, _, _ = pair
    settle = task.controller._settle_once

    def disconnect(seal):
        settle(seal)
        raise TimeoutError

    with (
        patch.object(task.controller, "_settle_once", side_effect=disconnect) as settle_once,
        pytest.raises(TimeoutError),
    ):
        task.accept_response(_http(pin.records[1]), open_reader=reader)
    settle_once.assert_called_once()
    seal = settle_once.call_args.args[0]
    committed = tuple(histories[0])
    assert len(committed) == 6 and tuple(histories[1]) == committed
    assert tuple(row.request_id for row in committed if row.request_id) == pin.attempts
    assert seal.head_sha256 == history_head(committed[:4])
    barrier = Barrier(2, timeout=5)
    reopen = originals.reopen

    def simultaneous(generation, intent):
        barrier.wait()
        return reopen(generation, intent)

    with patch.object(originals, "reopen", side_effect=simultaneous) as read:
        with ThreadPoolExecutor(max_workers=2) as pool:
            witnesses = [_handoff(pair, originals).controller.witness for _ in range(2)]
            reads = [pool.submit(w.reopen_settlement, seal) for w in witnesses]
            assert [r.result() for r in reads] == [history_head(committed)] * 2
        assert read.call_count == 4
    with pytest.raises(DataFetchError):
        task.accept_response(_http(pin.records[1]), open_reader=reader)
    assert tuple(histories[0]) == tuple(histories[1]) == committed
    reader.assert_called_once_with()
    cursor.execute.assert_called_once()


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("notice", [False, True])
def test_double_rewind_before_http_reply_refuses_new_and_outstanding_grants(pair, index, notice):
    pin, start, histories, _, _ = pair
    if index:
        capture(start(), pin, 0)
    prefix = [rows.copy() for rows in histories]
    stale = grant(start(), pin, index)
    first = grant(start(), pin, index)
    record = pin.records[index]
    first.owner.bind_once(record.key)
    if notice:
        first.owner.await_readback(record)
    for rows, old in zip(histories, prefix, strict=True):
        rows[:] = old
    with pytest.raises(DataFetchError):
        grant(start(), pin, index)
    with pytest.raises(DataFetchError):
        stale.owner.bind_once(replace(record.key, request_id=uuid4()))
    assert histories == prefix


def test_uncertain_first_append_cannot_reset_the_worker(pair):
    pin, start, histories, _, _ = pair
    first = grant(start(), pin, 0)

    @contextmanager
    def lost_commit(store, digest, *, write):
        assert write
        yield (), Mock()
        raise TimeoutError

    with patch.object(CalendarJournal, "transaction", lost_commit), pytest.raises(TimeoutError):
        first.owner.bind_once(pin.records[0].key)
    assert histories == [[], []]
    with pytest.raises(DataFetchError):
        grant(start(), pin, 0)


def test_task_cannot_act_as_the_worker(pair):
    pin = pair[0]
    task = _handoff(pair, _Originals())
    with pytest.raises(DataFetchError):
        grant(task.controller, pin, 0)


def test_capture_worker_cannot_settle_the_pair(pair):
    pin, start, rows, _, _ = pair
    worker = start()
    for n in (0, 1):
        capture(worker, pin, n)
    with pytest.raises(DataFetchError):
        settle(worker, worker.reopen())
    assert len(rows[0]) == len(rows[1]) == 4


def test_copied_inherited_and_new_workers_cannot_reuse_approval(pair):
    from copy import copy, deepcopy

    pin, start, rows, _, _ = pair
    controller = start()
    worker = controller._worker
    g = grant(controller, pin, 0)
    for clone in (copy, deepcopy):
        with pytest.raises(DataFetchError):
            clone(worker)
    with patch.object(worker, "_pid", -1):
        with pytest.raises(DataFetchError):
            grant(controller, pin, 0)
        with pytest.raises(DataFetchError):
            g.owner.bind_once(pin.records[0].key)
    assert rows == [[], []]
    replacement = CalendarWorkerInstance()
    with pytest.raises(DataFetchError):
        replacement._bind(controller.scope, controller.approval)
    with pytest.raises(DataFetchError):
        worker._bind(controller.scope, "f" * 64)
    with pytest.raises(DataFetchError):
        replace(controller.scope, worker_instance_id=controller.scope.generation)
    renewed = replace(controller.scope, worker_instance_id=replacement.instance_id)
    task = CalendarCloseController(
        renewed,
        controller._store,
        controller._independent,
        clock=controller.clock,
        reopen_guard=lambda: renewed,
        confirm_delivery=lambda _: False,
        confirm_no_reply=lambda _: True,
    )
    assert task.approval != controller.approval


def test_joint_same_length_replacement_cannot_issue_shenzhen_grant(pair):
    pin, start, histories, _, _ = pair
    capture(start(), pin, 0)
    for rows in histories:
        rows[0] = rows[0]._replace(writer_pid=rows[0].writer_pid + 1)
    with pytest.raises(DataFetchError):
        grant(start(), pin, 1)


def test_rewound_journals_do_not_overrule_an_original_received_reply(pair):
    pin, _, histories, _, _ = pair
    originals = _Originals()
    task = _handoff(pair, originals)
    worker = _handoff(pair, originals, worker=True).controller
    stale = grant(worker, pin, 0)
    capture(worker, pin, 0)
    assert task.accept_response(_http(pin.records[0]), open_reader=Mock()) is None
    for h in histories:
        h.clear()
    with pytest.raises(DataFetchError):
        grant(worker, pin, 0)
    with pytest.raises(DataFetchError):
        stale.owner.bind_once(pin.records[0].key)
    assert histories == [[], []]


@pytest.mark.parametrize("fault", ["reader", "removed", "generation", "second_mismatch", "drift"])
def test_no_second_handoff_or_replay_on_uncertain_settlement(pair, fault):
    pin, _, histories, _, _ = pair
    originals = _Originals()
    task = _handoff(pair, originals)
    worker = _handoff(pair, originals, worker=True).controller
    cursor = Mock()
    cursor.fetchall.return_value = []
    reader = Mock(return_value=nullcontext(cursor))
    capture(worker, pin, 0)
    task.accept_response(_http(pin.records[0]), open_reader=reader)
    capture(worker, pin, 1)
    key = next(iter(originals.rows))
    reply = _http(pin.records[1])
    if fault == "removed":
        del originals.rows[key]
    elif fault == "generation":
        originals.rows[key] = (replace(originals.rows[key][0], generation=uuid4()),)
    elif fault == "second_mismatch":
        reply.headers["X-Calendar-Receipt"] = "f" * 64
    elif fault == "drift":

        def lose_reply():
            del originals.rows[key]
            return nullcontext(cursor)

        reader.side_effect = lose_reply
    with pytest.raises((DataFetchError, ValueError)):
        task.accept_response(reply, open_reader=reader)
    with pytest.raises(DataFetchError):
        task.accept_response(reply, open_reader=reader)
    assert histories[0] == histories[1] and len(histories[0]) == 4
    assert reader.call_count == int(fault in ("reader", "drift"))
    assert cursor.execute.call_count == int(fault == "reader")


@pytest.mark.parametrize(
    "fault",
    [
        "lost",
        "wrong_uuid",
        "wrong_body",
        "other_snapshot",
        "intent",
        "status",
        "media",
        "redirect",
        "endpoint",
        "payload",
        "missing",
        "duplicate_key",
        "true_as_one",
        "duplicate_reply",
        "rollback",
        "one_sided",
        "expired",
        "revoked",
        "old_request",
        "lost_protocol",
        "method",
        "no_claim",
    ],
)
def test_first_reply_fault_blocks_shenzhen_before_any_independent_read(pair, fault):
    pin, _, histories, clock, guard = pair
    original = _Originals()
    client = _handoff(pair, original)
    worker = _handoff(pair, original, worker=True).controller
    a = pin.records[0]
    if fault == "rollback":
        grant(worker, pin, 0).owner.bind_once(a.key)
    elif fault != "no_claim":
        capture(worker, pin, 0)
    r = _http(a)
    if fault == "wrong_uuid":
        r = _http(replace(a, key=replace(a.key, request_id=uuid4())))
    elif fault == "wrong_body":
        r = _http(replace(a, body_sha256="d" * 64))
    elif fault == "other_snapshot":
        r._content = _http(pin.records[1]).content
    elif fault == "intent":
        r.request.headers["X-Calendar-Intent"] = pin.records[1].key.binding.intent_sha256
    elif fault == "status":
        r.status_code = 200
    elif fault == "media":
        r.headers["Content-Type"] = "text/html"
    elif fault == "redirect":
        r.history = [requests.Response()]
    elif fault == "endpoint":
        r.request.url = r.url = URL + "?alias=other"
    elif fault == "method":
        r.request.method = "GET"
    elif fault == "old_request":
        r.request.body = _http(pin.records[1]).request.body
    elif fault == "lost_protocol":
        body = json.loads(r.request.body)
        del body["capture_protocol"]
        r.request.body = json.dumps(body).encode()
    elif fault == "payload":
        r._content = b"bad"
    elif fault == "missing":
        del r.headers["X-Calendar-Receipt"]
    elif fault == "duplicate_key":
        r._content = b'{"success":true,' + r.content[1:]
    elif fault == "true_as_one":
        r._content = r.content.replace(b"true", b"1")
    elif fault == "one_sided":
        histories[0].pop()
    elif fault == "expired":
        clock.return_value = pin.valid_until
    elif fault == "revoked":
        guard.return_value = replace(worker.scope, generation=uuid4())
    reader = Mock()
    before = [list(history) for history in histories]
    if fault == "duplicate_reply":
        assert client.accept_response(r, open_reader=reader) is None
        k = next(iter(original.rows))
        original.rows[k] *= 2
    if fault != "lost":
        with pytest.raises(DataFetchError):
            client.accept_response(r, open_reader=reader)
    with pytest.raises(DataFetchError):
        grant(worker, pin, 1)
    if fault != "no_claim":
        with pytest.raises(DataFetchError):
            grant(worker, pin, 0)
    assert histories == before
    reader.assert_not_called()


@pytest.fixture
def dedicated(pair, monkeypatch):
    import sys

    from django.test import override_settings

    from apps.data_center import calendar_close_composition as close

    monkeypatch.setattr(close, "_worker", None)
    for name in ("core.asgi", "core.wsgi"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    with override_settings(
        SETTINGS_MODULE="core.settings.calendar_capture",
        CALENDAR_CAPTURE_CONTROLLER=None,
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
        ALLOWED_HOSTS=["calendar.example.test"],
    ):
        yield close, _handoff(pair, _Originals(), worker=True)


def _request_scope(worker):
    from urllib.parse import urlsplit

    route = urlsplit(URL)
    return {
        "type": "http",
        "method": "POST",
        "scheme": "https",
        "path": route.path,
        "raw_path": route.path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", route.netloc.encode()),
            (b"x-calendar-intent", worker.controller.scope.bindings[0].intent_sha256.encode()),
            (b"content-type", b"application/json"),
        ],
    }


def _gateway_args(pair):
    _, start, _, clock, guard = pair
    template = start()
    ids = []

    def approve(instance_id):
        ids.append(instance_id)
        guard.return_value = replace(template.scope, worker_instance_id=instance_id)
        return guard.return_value

    return ids, {
        "await_approval": approve,
        "store": template._store,
        "independent": template._independent,
        "clock": clock,
        "reopen_guard": guard,
        "originals": _Originals(),
        "capture_url": URL,
        "listener_ip": "10.17.0.2",
        "listener_port": 8745,
        "gateway_ip": "10.17.0.3",
    }


def test_gateway_starts_only_bound_process_after_live_pair_read(dedicated, pair, monkeypatch):
    close, _ = dedicated
    ids, inputs = _gateway_args(pair)
    monkeypatch.setattr(close, "_launch_started", False, raising=False)
    with patch("daphne.server.Server", autospec=True) as server:
        server.return_value.abort_start = False
        server.return_value.listening_addresses = [("10.17.0.2", 8745)]
        close.serve_calendar_gateway(**inputs)
        server.return_value.run.assert_called_once_with()
        options = server.call_args.kwargs
        assert options["endpoints"] == ["tcp:port=8745:interface=10.17.0.2"]
        assert options["proxy_forwarded_address_header"] is None
        assert options["proxy_forwarded_proto_header"] is None
        assert options["proxy_forwarded_port_header"] is None
        assert ids == [close.calendar_worker_controller().scope.worker_instance_id]
        assert inputs["reopen_guard"].called
        assert pair[2] == [[], []]
        with pytest.raises(DataFetchError):
            close.serve_calendar_gateway(**inputs)
        assert len(ids) == 1
        server.assert_called_once()


@pytest.mark.parametrize(
    "block", ["wrong_settings", "address", "missing_route", "stale_instance", "missing_witness"]
)
def test_gateway_does_not_listen_without_managed_start(dedicated, pair, monkeypatch, block):
    close, old_worker = dedicated
    ids, inputs = _gateway_args(pair)
    monkeypatch.setattr(close, "_launch_started", False, raising=False)
    if block == "wrong_settings":
        # This setting belongs to dedicated's override, which exits before monkeypatch.
        close.settings.SETTINGS_MODULE = "core.settings.production"
    elif block == "address":
        inputs["listener_ip"] = "0.0.0.0"
    elif block == "missing_route":
        monkeypatch.setattr(close, "resolve", Mock(side_effect=close.Resolver404))
    elif block == "stale_instance":
        inputs["await_approval"] = lambda instance_id: old_worker.controller.scope
    else:
        read = CalendarJournal.transaction

        def missing_witness(store, digest, *, write):
            if store is inputs["independent"]:
                raise DataFetchError("absent")
            return read(store, digest, write=write)

        monkeypatch.setattr(CalendarJournal, "transaction", missing_witness)
    with patch("daphne.server.Server") as server, pytest.raises(DataFetchError):
        close.serve_calendar_gateway(**inputs)
    server.assert_not_called()
    assert len(ids) == int(block == "missing_witness") and close._worker is None


async def _exchange(app, scope):
    from asgiref.testing import ApplicationCommunicator

    client = ApplicationCommunicator(app, scope)
    await client.send_input({"type": "http.request", "body": b"{}", "more_body": False})
    first = await client.receive_output(timeout=10)
    await client.wait(timeout=10)
    return first


@pytest.mark.parametrize("module", ["core.asgi", "core.wsgi"])
def test_dedicated_worker_refuses_general_servers(dedicated, module):
    from importlib import import_module

    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured, match="calendar"):
        import_module(module)


def test_bound_calendar_application_retains_real_django_authorization(dedicated, pair):
    from asgiref.sync import async_to_sync

    close, worker = dedicated
    app = close.build_calendar_capture_application(worker)
    result = async_to_sync(_exchange)(app, _request_scope(worker))
    assert result["status"] == 403
    assert dict(result["headers"])[b"Content-Type"].startswith(b"application/json")
    assert pair[2] == [[], []]
    scope = _request_scope(worker)
    scope["headers"].append((b"x-forwarded-proto", b"https"))
    scope.update(scheme="http", client=("192.0.2.7", 12458))
    assert async_to_sync(_exchange)(app, scope)["status"] == 404
    with pytest.raises(DataFetchError):
        close.build_calendar_capture_application(worker)


def test_calendar_worker_rejects_unbound_origin_and_ambiguous_gateway_before_binding(dedicated):
    from django.test import override_settings

    close, worker = dedicated
    for value in ("", "0.0.0.0", "::", "224.0.0.1", "gateway.invalid", "10.0.0.0/24"):
        with pytest.raises(DataFetchError):
            close.build_calendar_capture_application(worker, gateway_ip=value)
    with override_settings(ALLOWED_HOSTS=["*"]), pytest.raises(DataFetchError):
        close.build_calendar_capture_application(worker)
    with (
        patch.object(worker, "_url", URL.replace(".test/", ".test:65536/")),
        pytest.raises(DataFetchError),
    ):
        close.build_calendar_capture_application(worker)
    assert close._worker is None


def test_calendar_worker_forwards_only_the_bound_capture_without_rewriting(dedicated, monkeypatch):
    from asgiref.sync import async_to_sync

    close, worker = dedicated
    seen = []

    async def django_app(scope, receive, send):
        seen.append((scope, await receive()))
        await send(
            {
                "type": "http.response.start",
                "status": 201,
                "headers": [(b"x-calendar-receipt", b"r" * 64)],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    with patch.object(close, "get_asgi_application", return_value=django_app):
        app = close.build_calendar_capture_application(worker, gateway_ip="192.0.2.7")
    exchange = async_to_sync(_exchange)
    scope = _request_scope(worker)
    headers = scope["headers"]
    forwarded = scope | {
        "scheme": "http",
        "headers": headers + [(b"x-forwarded-proto", b"https")],
        "client": ("192.0.2.7", 12458),
    }
    headers = forwarded["headers"]
    for change in (
        {"method": "GET"},
        {"path": "/api/health/"},
        {"raw_path": b"/%61pi/"},
        {"query_string": b"extra=1"},
        {"root_path": "/proxy"},
        {"scheme": "ftp"},
        {"headers": headers[1:]},
        {"headers": headers + [headers[0]]},
        {"headers": headers[:2] + headers[3:]},
        {"headers": headers + [headers[2]]},
        {"headers": [(b"host", b"other.example.test"), *headers[1:]]},
        {"headers": headers + [(b"x-forwarded-host", b"other.example.test")]},
        {"headers": headers + [(b"x-forwarded-proto", b"http")]},
        {"headers": headers + [(b"x-forwarded-proto", b"https,http")]},
        {"headers": headers + [(b"X-Calendar-Intent", b"a" * 64)]},
        {"headers": headers + [(b"X_Calendar_Intent", b"a" * 64)]},
    ):
        assert exchange(app, forwarded | change)["status"] == 404
    assert exchange(app, {"type": "websocket"})["code"] == 1008
    assert not seen
    for change in ({"client": None}, {"client": ("192.0.2.8", 12458)}, {"headers": headers[:-1]}):
        assert exchange(app, forwarded | change)["status"] == 404
    assert exchange(app, scope)["status"] == 404
    result = exchange(app, forwarded)
    assert result["status"] == 201
    assert dict(result["headers"])[b"x-calendar-receipt"] == b"r" * 64
    assert seen == [(forwarded, {"type": "http.request", "body": b"{}", "more_body": False})]
    with patch.object(worker, "_url", URL.replace("calendar.", "other.")):
        assert exchange(app, forwarded)["status"] == 503
    monkeypatch.setattr(close, "_worker", close._worker._replace(pid=-1))
    assert exchange(app, forwarded)["status"] == 503
    assert len(seen) == 1
