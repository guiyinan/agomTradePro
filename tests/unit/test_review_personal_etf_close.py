"""Isolated checks for the personal ETF close review."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarDay,
    exchange_calendar_request_scope_hash,
    make_exchange_calendar_snapshot,
)
from apps.data_center.domain.formal_exchange_calendar_publication import (
    calendar_snapshot_natural_key,
)
from scripts.review_personal_etf_close import (
    EtfNavEvidence,
    review_etf_close,
    verify_etf_nav_readback,
)
from tests.unit.data_center.test_formal_exchange_calendar_publication import (
    _member_reference,
    _pointer,
    _record,
    _seal,
    _snapshot,
)

_DAY = date(2026, 12, 17)
_END = datetime(2026, 12, 17, 11, tzinfo=UTC)
_FIELDS = ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "amount"]
_ROW = ["000000.SH", "20261217", 1.2, 1.3, 1.1, 1.25, 2.01, 0.25]


def _body(*rows: list[object]) -> bytes:
    return json.dumps({"code": 0, "data": {"fields": _FIELDS, "items": rows}}).encode()


def _check(
    body: bytes,
    *,
    api: str = "fund_daily",
    digest: str | None = None,
    end: datetime = _END,
) -> dict[str, object]:
    return dict(
        review_etf_close(
            body,
            expected_sha256=digest or hashlib.sha256(body).hexdigest(),
            api_name=api,
            session=_DAY,
            completed_at=end,
            cutoff=_END,
            verified_etfs=frozenset({"000000.SH", "000000.SZ"}),
        )
    )


def test_etf_close_exact_units_without_promotion() -> None:
    result = _check(_body(_ROW, ["999999.SH", *_ROW[1:]]))
    assert result["reviewed"] == 1 and result["missing"] == 1
    assert result["isolated"] == 0
    assert result["days_credited"] == 0 and result["decision_eligible"] is False
    assert result["publication_allowed"] is False
    assert "000000" not in str(result)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("vol", 2.001),
        ("vol", 0),
        ("amount", 250),
        ("amount", -1),
        ("open", True),
        ("high", 1.2),
        ("low", "1.1"),
        ("close", None),
    ],
)
def test_etf_close_isolates_bad_values(column: str, value: object) -> None:
    row: list[object] = list(_ROW)
    row[_FIELDS.index(column)] = value
    result = _check(_body(row, ["000000.SZ", *_ROW[1:]]))
    assert (result["reviewed"], result["isolated"], result["missing"]) == (1, 1, 0)


@pytest.mark.parametrize(
    "body",
    [
        _body(_ROW, _ROW),
        _body(_ROW[:-1]),
        _body(_ROW).replace(b"20261217", b"20261216"),
        _body(_ROW).replace(b"000000.SH", b"000000"),
        _body(_ROW).replace(b'"high"', b'"low"'),
        _body(_ROW).replace(b'"code": 0', b'"code": 9, "code": 0'),
        _body(_ROW).replace(b'"code": 0', b'"code": false'),
        _body(_ROW).replace(b'"fields":', b'"has_more": true, "fields":'),
        _body(_ROW).replace(b'"fields":', b'"count": 3, "fields":'),
        _body(_ROW).replace(b"1.25", b"NaN"),
    ],
)
def test_etf_close_rejects_ambiguous_table(body: bytes) -> None:
    with pytest.raises(ValueError):
        _check(body)


def test_etf_close_never_substitutes_another_source_or_clock() -> None:
    for api in ("daily", "fund_nav"):
        with pytest.raises(ValueError):
            _check(_body(_ROW), api=api)
    with pytest.raises(ValueError):
        _check(_body(_ROW), digest="a" * 64)
    for end in (_END.replace(hour=6), _END.replace(hour=12), _END.replace(tzinfo=None)):
        with pytest.raises(ValueError):
            _check(_body(_ROW), end=end)


def _calendar(
    *, exchange: str = "SSE", day: date = _DAY, is_open: bool = True, cutoff: datetime = _END
) -> CurrentPublishedExchangeCalendar:
    seed = _snapshot(first_seen_at=cutoff - timedelta(seconds=20))
    raw = replace(
        seed.raw_reference,
        request_scope_sha256=exchange_calendar_request_scope_hash(exchange, day, day),
    )
    observed = ExchangeCalendarDay(exchange, day, is_open, day - timedelta(days=1))
    candidate = replace(
        seed.candidate,
        exchange=exchange,
        coverage_start=day,
        coverage_end=day,
        days=(observed,),
        raw_reference=raw,
    )
    snapshot = make_exchange_calendar_snapshot(
        candidate, snapshot_id=seed.snapshot_id, recorded_at=seed.recorded_at
    )
    member = _member_reference(
        snapshot, natural_key=calendar_snapshot_natural_key(exchange, day, day)
    )
    record = _record(seal=_seal(snapshot=snapshot, member_reference=member))
    return CurrentPublishedExchangeCalendar(record=record, pointer=_pointer(record), as_of=cutoff)


def _nav_original() -> EtfNavEvidence:
    return EtfNavEvidence(
        fund_code="000000.SH",
        source="test-provider",
        nav_date=_DAY,
        nav=Decimal("1.234567"),
        available_at=_END.replace(hour=9),
        fetched_at=_END.replace(hour=10),
        publication_id="verified-publication",
    )


def _nav_payload(original: EtfNavEvidence) -> dict[str, object]:
    contract = {
        "mode": "published",
        "publication_id": original.publication_id,
        "published_at": _END.isoformat(),
        "must_not_use_for_decision": False,
        "blocked_reason": "",
        "freshness_status": "fresh",
    }
    row = {
        "fund_code": original.fund_code,
        "source": original.source,
        "unit_nav": str(original.nav),
        "nav_date": original.nav_date.isoformat(),
        "available_at": original.available_at.isoformat(),
        "fetched_at": original.fetched_at.isoformat(),
    }
    return {
        "success": True,
        "fund_code": original.fund_code,
        "contract": contract,
        "count": 1,
        "nav_data": [row],
    }


def test_research_nav_requires_a_bound_clock_and_exact_original() -> None:
    original = _nav_original()
    payload = _nav_payload(original)
    rows, contract = payload["nav_data"], payload["contract"]
    assert isinstance(rows, list) and isinstance(contract, dict)
    (row,) = rows
    row["available_at"] = "2026-12-17T17:00:00+08:00"
    calendar = _calendar()
    verify_etf_nav_readback(payload, original, cutoff=_END, calendar=calendar)
    legacy = {k: v for k, v in row.items() if k not in {"source", "available_at", "fetched_at"}}
    for invalid in (
        {"nav_data": [legacy]},
        {"nav_data": [dict(row, unit_nav="1.2346")]},
        {"nav_data": [dict(row, source="other")]},
        {"nav_data": [dict(row, available_at=_END.isoformat())]},
        {"nav_data": [dict(row, nav_date="2026-12-16")]},
        {"nav_data": [row, row], "count": 2},
        {"contract": dict(contract, publication_id="other")},
        {"contract": dict(contract, must_not_use_for_decision=0)},
        {"contract": dict(contract, freshness_status="stale")},
        {"contract": dict(contract, published_at=_END.replace(hour=12).isoformat())},
    ):
        with pytest.raises(ValueError):
            verify_etf_nav_readback(
                {**payload, **invalid}, original, cutoff=_END, calendar=calendar
            )


@pytest.mark.parametrize("exchange,code", [("SSE", "000000.SH"), ("SZSE", "000000.SZ")])
def test_nav_readback_binds_exchange_day_and_calendar_cutoff(exchange: str, code: str) -> None:
    original = replace(_nav_original(), fund_code=code)
    payload = _nav_payload(original)
    verify_etf_nav_readback(payload, original, cutoff=_END, calendar=_calendar(exchange=exchange))
    invalid_calendars = (
        _calendar(exchange="SZSE" if exchange == "SSE" else "SSE"),
        _calendar(exchange=exchange, is_open=False),
        _calendar(exchange=exchange, day=_DAY - timedelta(days=1)),
        _calendar(exchange=exchange, cutoff=_END - timedelta(seconds=1)),
        _calendar(exchange=exchange, cutoff=_END + timedelta(seconds=1)),
    )
    for invalid in invalid_calendars:
        with pytest.raises(ValueError):
            verify_etf_nav_readback(payload, original, cutoff=_END, calendar=invalid)


def test_nav_rechecks_formal_calendar_after_expiry_or_pointer_change() -> None:
    original = _nav_original()
    stale = _calendar(cutoff=_END - timedelta(hours=1))
    moved = _calendar()
    object.__setattr__(stale, "as_of", _END)
    object.__setattr__(moved, "pointer", _calendar().pointer)
    for invalid in (stale, moved):
        with pytest.raises(ValueError):
            verify_etf_nav_readback(_nav_payload(original), original, cutoff=_END, calendar=invalid)


@pytest.mark.parametrize(
    "day,available",
    [
        (_DAY - timedelta(days=1), _END - timedelta(days=1)),
        (_DAY - timedelta(days=1), _END - timedelta(hours=1)),
        (_DAY, _END - timedelta(hours=19)),
        (_DAY, _END.replace(hour=6, minute=59, second=59)),
        (_DAY + timedelta(days=1), _END),
    ],
)
def test_prior_or_preclose_nav_is_not_valid_even_when_both_sources_agree(
    day: date, available: datetime
) -> None:
    original = replace(_nav_original(), nav_date=day, available_at=available)
    with pytest.raises(ValueError):
        verify_etf_nav_readback(_nav_payload(original), original, cutoff=_END, calendar=_calendar())
