"""Offline fund_daily value review for an independently authenticated close capture.

The caller verifies the audit receipt, endpoint, frozen ETF membership and
exchange session. This module neither contacts providers nor emits facts.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from typing import NoReturn, TypedDict

from apps.data_center.application.price_response_capture import _exact_price_values_from_row
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from core.exceptions import TushareError

_CODE = re.compile(r"[0-9]{6}\.(?:SH|SZ)")
_VALUES = ("open", "high", "low", "close", "vol", "amount")


class EtfCloseReview(TypedDict):
    """Return counts only, without implying research or publication readiness."""

    reviewed: int
    isolated: int
    missing: int
    days_credited: int
    decision_eligible: bool
    publication_allowed: bool


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Invalid isolated ETF close evidence")


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _reject_constant(_: str) -> NoReturn:
    raise ValueError("Non-finite ETF table constant")


def _rows(body: bytes) -> list[dict[str, object]]:
    envelope = json.loads(
        body, parse_float=Decimal, object_pairs_hook=_unique, parse_constant=_reject_constant
    )
    if not isinstance(envelope, dict) or type(envelope.get("code")) is not int:
        raise ValueError("Invalid ETF response")
    table = envelope.get("data")
    if not isinstance(table, dict) or envelope["code"] != 0:
        raise ValueError("Missing ETF table")
    _require(not set(table) - {"items", "fields", "has_more", "count"})
    fields, items = table.get("fields"), table.get("items")
    if not isinstance(fields, list) or not isinstance(items, list):
        raise ValueError("Malformed ETF table")
    _require(all(isinstance(name, str) and name.strip() == name and name for name in fields))
    _require(len(set(fields)) == len(fields) and {"ts_code", "trade_date", *_VALUES} <= set(fields))
    _require(table.get("has_more", False) is False and bool(items))
    count = table.get("count", len(items))
    # Tushare can report zero as an unspecified count with explicit has_more=false.
    _require(type(count) is int and (count == len(items) or (count == 0 and "has_more" in table)))
    _require(all(isinstance(row, list) and len(row) == len(fields) for row in items))
    return [dict(zip(fields, row, strict=True)) for row in items]


def _consistent_values(row: dict[str, object]) -> bool:
    if not all(type(row[key]) in (int, Decimal) for key in _VALUES):
        return False
    try:
        # Both schemas quote lots and thousands of CNY. Reuse only the
        # exact arithmetic, never the stock request or publication scope.
        values = _exact_price_values_from_row(row)
    except TushareError:
        return False
    if values.volume <= 0 or values.amount <= 0:
        return False
    average = Fraction(values.amount) / Fraction(values.volume)
    return values.low <= average <= values.high


def review_etf_close(
    body: bytes,
    *,
    expected_sha256: str,
    api_name: str,
    session: date,
    completed_at: datetime,
    cutoff: datetime,
    verified_etfs: frozenset[str],
) -> EtfCloseReview:
    """Inspect one audited ETF table, quarantining missing and inconsistent values."""
    _require(api_name == "fund_daily" and hashlib.sha256(body).hexdigest() == expected_sha256)
    _require(type(session) is date and bool(verified_etfs))
    _require(all(_CODE.fullmatch(code) is not None for code in verified_etfs))
    _require(completed_at.utcoffset() is not None and cutoff.utcoffset() is not None)
    _require(cn_market_session_close_utc(session) <= completed_at <= cutoff)
    _require(cn_market_date_from_observation(completed_at) == session)
    seen: set[str] = set()
    reviewed = isolated = 0
    for row in _rows(body):
        code = row["ts_code"]
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            raise ValueError("Invalid ETF identity")
        _require(code not in seen and row["trade_date"] == session.strftime("%Y%m%d"))
        seen.add(code)
        if code in verified_etfs:
            if _consistent_values(row):
                reviewed += 1
            else:
                isolated += 1
    return EtfCloseReview(
        reviewed=reviewed,
        isolated=isolated,
        missing=len(verified_etfs - seen),
        days_credited=0,
        decision_eligible=False,
        publication_allowed=False,
    )
