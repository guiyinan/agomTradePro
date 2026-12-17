"""Isolated checks for the personal ETF close review."""

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from scripts.review_personal_etf_close import (
    EtfNavEvidence,
    review_etf_close,
    verify_etf_nav_readback,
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


def test_research_nav_requires_a_bound_clock_and_exact_original() -> None:
    original = EtfNavEvidence(
        fund_code="000000.SH",
        source="test-provider",
        nav_date=_DAY,
        nav=Decimal("1.234567"),
        available_at=_END.replace(hour=9),
        fetched_at=_END.replace(hour=10),
        publication_id="verified-publication",
    )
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
        "nav_date": _DAY.isoformat(),
        "available_at": "2026-12-17T17:00:00+08:00",
        "fetched_at": original.fetched_at.isoformat(),
    }
    payload = {
        "success": True,
        "fund_code": original.fund_code,
        "contract": contract,
        "count": 1,
        "nav_data": [row],
    }
    verify_etf_nav_readback(payload, original, cutoff=_END)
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
            verify_etf_nav_readback({**payload, **invalid}, original, cutoff=_END)
