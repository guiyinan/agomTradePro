"""Independent calendar observation cannot turn missing attempts into success."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest

from apps.data_center.application.calendar_dispatch import (
    CalendarBinding,
    CalendarClaim,
    CalendarPendingReadback,
)
from apps.data_center.calendar_readback_composition import (
    CalendarPointer,
    CalendarReadbackSeal,
    CalendarReadbackTarget,
    settle_calendar_capture,
    verify_calendar_capture,
)
from apps.data_center.domain.egress_routing import EgressRequestContext
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarSnapshotReference,
    exchange_calendar_request_scope_hash,
)
from apps.data_center.domain.raw_audit_manifest import CURRENT_MARKET_PUBLICATION_DATASETS
from apps.data_center.infrastructure import calendar_egress_readback as db

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
DAY = NOW.date()
DATASET = "data_center.exchange_calendar_snapshot"
HASH = "1" * 64
FULL = "sha256:" + HASH


def _record(exchange, intent):
    context = EgressRequestContext(1, DATASET, "https://calendar.example.test/pro", "unknown")
    binding = CalendarBinding(DAY, HASH, intent, exchange, DAY, DAY, context)
    claim = CalendarClaim(
        binding, uuid4(), exchange_calendar_request_scope_hash(exchange, DAY, DAY)
    )
    ref = ExchangeCalendarSnapshotReference(
        str(uuid4()),
        exchange,
        DAY,
        DAY,
        FULL,
        FULL,
        str(uuid5(NAMESPACE_URL, exchange)),
        FULL,
        FULL,
    )
    return CalendarPendingReadback(claim, ref, HASH, NOW, NOW, NOW)


def _seal():
    records = (_record("SSE", "2" * 64), _record("SZSE", "3" * 64))
    target = CalendarReadbackTarget("instance", "123", "db", "reader", 23, (19, 20))
    pointers = tuple(
        CalendarPointer(dataset, "current", dataset, uuid4(), HASH, uuid4(), NOW)
        for dataset in sorted(CURRENT_MARKET_PUBLICATION_DATASETS)
    ) + tuple(
        CalendarPointer(DATASET, "exchange-calendar:" + ex, ex, uuid4(), HASH, uuid4(), NOW)
        for ex in ("SSE", "SZSE")
    )
    return CalendarReadbackSeal(
        target,
        HASH,
        HASH,
        HASH,
        NOW + timedelta(minutes=5),
        NOW,
        tuple(r.key.request_id for r in records),
        records,
        pointers,
    )


def _row(pin):
    audits = [
        (
            r.key.request_id,
            1,
            DATASET,
            "calendar.example.test",
            "unknown",
            None,
            None,
            1,
            "success",
            "",
            NOW,
        )
        for r in reversed(pin.records)
    ]
    return (
        23,
        21,
        "read committed",
        "on",
        "UTC",
        "reader",
        "reader",
        "db",
        "123",
        False,
        True,
        True,
        True,
        *map(list, zip(*audits, strict=True)),
        *([[None, None] for _ in db.FACT_FIELDS]),
        *([[None, None] for _ in db.RAW_FIELDS]),
        *map(
            list,
            zip(
                *[
                    (
                        p.dataset_key,
                        p.publication_key,
                        p.activation_id,
                        p.publication_id,
                        p.publication_hash,
                        p.pointer_id,
                        p.updated_at,
                    )
                    for p in reversed(pin.pointers)
                ],
                strict=True,
            ),
        ),
    )


def _check(pin, row, *, seals=None, times=None):
    cursor = Mock()
    cursor.fetchall.return_value = [tuple(row)]
    clock = Mock(return_value=NOW, side_effect=times)
    controller = Mock()
    controller.reopen.side_effect = seals or [pin, pin]
    with patch.object(db, "verify_calendar_fact") as verify:
        assert (
            verify_calendar_capture(
                cursor=cursor, instance_id="instance", pin=pin, controller=controller, clock=clock
            )
            is None
        )
    assert verify.call_count == 2
    assert controller.reopen.call_count == 2
    cursor.execute.assert_called_once()
    sql, args = cursor.execute.call_args.args
    assert sql.count("%s") == len(args)
    assert all(uid in args for uid in pin.attempts)


def _rows(pin):
    from uuid import UUID

    row = list(_row(pin))
    row[24] = [UUID(r.snapshot.snapshot_id) for r in pin.records]
    row[25] = [UUID(r.snapshot.raw_payload_id) for r in pin.records]
    row[24 + len(db.FACT_FIELDS)] = list(reversed(row[25]))
    return row


def _settlement(pin):
    cursor, controller, witness = Mock(), Mock(), Mock()
    cursor.fetchall.return_value = [tuple(_rows(pin))]
    controller.reopen.return_value = witness.reopen.return_value = pin
    controller.settle_once.return_value = witness.reopen_settlement.return_value = "d" * 64
    return {
        "pin": pin,
        "instance_id": "instance",
        "cursor": cursor,
        "controller": controller,
        "witness": witness,
        "clock": lambda: NOW,
    }


def test_explicit_settlement_rechecks_both_heads_around_fresh_readback():
    pin = _seal()
    args = _settlement(pin)
    store, witness = args["controller"], args["witness"]
    with patch.object(db, "verify_calendar_fact") as fact:

        def settle(expected):
            assert expected == pin
            assert store.reopen.call_count == witness.reopen.call_count == 2
            assert [call.args[0] for call in fact.call_args_list] == list(pin.records)
            witness.reopen_settlement.assert_not_called()
            return "d" * 64

        store.settle_once.side_effect = settle
        assert settle_calendar_capture(**args) == "d" * 64
    store.settle_once.assert_called_once_with(pin)
    witness.reopen_settlement.assert_called_once_with(pin)


@pytest.mark.parametrize(
    "fault", ["same", "missing", "writer", "history", "late", "raw", "partial", "numeric"]
)
def test_settlement_cannot_skip_independent_control_or_business_readback(fault):
    pin = _seal()
    args = _settlement(pin)
    store, witness = args["controller"], args["witness"]
    changed = replace(pin, head_sha256="a" * 64)
    if fault == "same":
        args["witness"] = store
    elif fault == "missing":
        args["witness"] = None
    elif fault == "writer":
        row = _rows(pin)
        row[1] = pin.target.writer_pids[1]
        args["cursor"].fetchall.return_value = [tuple(row)]
    elif fault == "history":
        witness.reopen.return_value = changed
    elif fault == "late":
        witness.reopen.side_effect = [pin, changed]
    elif fault == "numeric":
        witness.reopen.side_effect = [
            pin,
            replace(pin, target=replace(pin.target, writer_pids=(19.0, 20))),
        ]
    elif fault == "partial":
        args["pin"] = replace(pin, records=pin.records[:1])
    with patch.object(db, "verify_calendar_fact") as fact, pytest.raises(ValueError):
        if fault == "raw":
            fact.side_effect = [None, ValueError("missing second original")]
        settle_calendar_capture(**args)
    store.settle_once.assert_not_called()
    witness.reopen_settlement.assert_not_called()


@pytest.mark.parametrize("fault", ["unchanged", "lost", "mismatch"])
def test_uncertain_settlement_is_never_repeated_or_acknowledged(fault):
    pin = _seal()
    args = _settlement(pin)
    store, witness = args["controller"], args["witness"]
    if fault == "unchanged":
        store.settle_once.return_value = pin.head_sha256
    elif fault == "lost":
        store.settle_once.side_effect = TimeoutError
    else:
        witness.reopen_settlement.return_value = "b" * 64
    with (
        patch.object(db, "verify_calendar_fact"),
        pytest.raises(TimeoutError if fault == "lost" else ValueError),
    ):
        settle_calendar_capture(**args)
    store.settle_once.assert_called_once_with(pin)
    if fault != "mismatch":
        witness.reopen_settlement.assert_not_called()


def test_unordered_physical_rows_one_statement():
    pin = _seal()
    _check(pin, _rows(pin))


@pytest.mark.parametrize(
    ("pos", "bad"),
    [
        (0, 24),
        (1, 19),
        (1, 20),
        (2, "repeatable read"),
        (3, "off"),
        (4, "Asia/Shanghai"),
        (5, "user"),
        (6, "user"),
        (7, "other"),
        (8, "234"),
        (9, True),
        (10, False),
        (11, False),
        (12, False),
        (13, [uuid4(), uuid4()]),
        (14, [True, 1]),
        (18, [1, None]),
        (20, [True, 1]),
        (21, ["success", "failed"]),
        (23, [NOW, NOW - timedelta(seconds=1)]),
        (24, []),
        (-3, [HASH] * 6),
    ],
)
def test_reader_or_row_mismatch(pos, bad):
    pin = _seal()
    row = _rows(pin)
    row[pos] = bad
    with pytest.raises(ValueError):
        _check(pin, row)


@pytest.mark.parametrize(
    "case",
    [
        "extra",
        "duplicate",
        "swap",
        "unbound",
        "scope",
        "time",
        "empty",
        "repeat",
        "wrong_day",
        "changed_head",
        "expiry",
        "rollback",
        "raw_swap",
    ],
)
def test_unsettled_round_is_rejected(case):
    pin = _seal()
    row = _rows(pin)
    a, b = pin.records
    bad = {
        "extra": replace(pin, attempts=pin.attempts + (uuid4(),)),
        "duplicate": replace(pin, attempts=pin.attempts[:1] * 2),
        "swap": replace(pin, records=(b, a)),
        "unbound": replace(
            pin,
            records=(
                a,
                replace(
                    b, key=replace(b.key, binding=replace(b.key.binding, binding_sha256="9" * 64))
                ),
            ),
        ),
        "scope": replace(
            pin, records=(a, replace(b, key=replace(b.key, request_scope_sha256=HASH)))
        ),
        "time": replace(pin, records=(a, replace(b, completed_at=NOW - timedelta(seconds=1)))),
        "empty": replace(pin, pointers=pin.pointers[:-1]),
        "repeat": replace(pin, pointers=pin.pointers + pin.pointers[:1]),
        "wrong_day": replace(pin, cutoff=NOW - timedelta(days=1)),
    }.get(case, pin)
    if case == "raw_swap":
        row[25].reverse()
    seals = [pin, replace(pin, head_sha256="2" * 64)] if case == "changed_head" else None
    times = (
        [NOW, NOW + timedelta(seconds=1), NOW, NOW]
        if case == "rollback"
        else [NOW, NOW, NOW, pin.valid_until] if case == "expiry" else None
    )
    with pytest.raises(ValueError):
        _check(bad, row, seals=seals, times=times)


@pytest.mark.parametrize("field", ["publication_id", "pointer_id"])
def test_distinct_scope_cannot_reuse_one_identity(field):
    pin = _seal()
    first, second, *others = pin.pointers
    other = replace(second, **{field: getattr(first, field)})
    forged = replace(pin, pointers=(first, other, *others))
    with pytest.raises(ValueError):
        _check(forged, _rows(forged))


@pytest.mark.parametrize("column,value", [(-2, uuid4()), (-1, NOW - timedelta(microseconds=1))])
def test_same_publication_recreated_or_retimestamped(column, value):
    pin = _seal()
    row = _rows(pin)
    row[column][0] = value
    with pytest.raises(ValueError):
        _check(pin, row)


def test_newer_head_than_original_binding_rejected():
    pin = _seal()
    head, *rest = pin.pointers
    pin = replace(pin, pointers=(replace(head, updated_at=NOW + timedelta(microseconds=1)), *rest))
    with pytest.raises(ValueError):
        _check(pin, _rows(pin))


@pytest.mark.parametrize("exchange", ["SSE", "SZSE"])
@pytest.mark.parametrize("token", ["bad token", "-prefix", "a/b", "a" * 301])
def test_calendar_activation_rejected_even_when_pin_and_row_agree(
    exchange: str, token: str
) -> None:
    pin = _seal()
    pointers = tuple(
        (
            replace(p, activation_id=token)
            if p.publication_key == f"exchange-calendar:{exchange}"
            else p
        )
        for p in pin.pointers
    )
    altered = replace(pin, pointers=pointers)
    with pytest.raises(ValueError):
        _check(altered, _rows(altered))


def test_calendar_boundary_and_ordinary_current_activation_have_distinct_rules() -> None:
    pin = _seal()
    pointers = tuple(
        replace(
            p,
            activation_id=(
                "market batch 1" if p.publication_key == "current" else "A._:-" + "0" * 295
            ),
        )
        for p in pin.pointers
    )
    altered = replace(pin, pointers=pointers)
    _check(altered, _rows(altered))
