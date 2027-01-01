"""Offline fund_daily value review for an independently authenticated close capture.

The caller verifies the audit receipt, endpoint, frozen ETF membership and
exchange session. This module neither contacts providers nor emits facts.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction
from typing import NoReturn, TypedDict
from uuid import UUID

from apps.data_center.application.calendar_catalog_bootstrap import CALENDAR_DATASET_KEY
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_research_nav_group import (
    parse_nav_evidence_timestamp,
    previous_nav_session,
)
from apps.data_center.application.price_response_capture import (
    ExactPriceBarValues,
    _exact_price_values_from_row,
)
from apps.data_center.domain.enums import AssetType, MarketExchange, PriceAdjustment
from apps.data_center.domain.formal_exchange_calendar_publication import (
    validate_current_calendar_publication,
)
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.equity.application.research_snapshot import EquityResearchSnapshotResult
from core.exceptions import TushareError
from shared.numeric import safe_float

_CODE = re.compile(r"[0-9]{6}\.(?:SH|SZ)")
# The stock source is nationwide. The frozen targets and ETF table stay SH/SZ only.
_STOCK_TABLE_CODE = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
_VALUES = ("open", "high", "low", "close", "vol", "amount")


class EtfCloseReview(TypedDict):
    """Return counts only, without implying research or publication readiness."""

    reviewed: int
    isolated: int
    missing: int
    days_credited: int
    decision_eligible: bool
    publication_allowed: bool


@dataclass(frozen=True)
class EtfNavEvidence:
    """Expected values from the verified original and independent publication read."""

    fund_code: str
    source: str
    nav_date: date
    nav: Decimal
    available_at: datetime | None
    fetched_at: datetime
    publication_id: str
    available_by: datetime | None = None
    l1_proof_hash: str | None = None


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Invalid isolated ETF close evidence")


def _instant(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Missing daily evidence clock")
    # A permissive parser can normalize invalid offsets or discard fractional digits.
    return parse_nav_evidence_timestamp(value)


def _verify_session(
    calendar: CurrentPublishedExchangeCalendar, code: str, day: date, cutoff: datetime
) -> None:
    _require(type(calendar) is CurrentPublishedExchangeCalendar and calendar.as_of == cutoff)
    validate_current_calendar_publication(
        calendar.record, calendar.pointer, as_of=cutoff.astimezone(UTC)
    )
    if calendar.record.seal.dataset.value != CALENDAR_DATASET_KEY:
        raise ValueError("calendar_dataset_mismatch")
    exchange = MarketExchange.SSE if code.endswith(".SH") else MarketExchange.SZSE
    session = cn_market_date_from_observation(cutoff)
    snapshot = calendar.record.seal.snapshot
    _require(snapshot.exchange == exchange.value and type(day) is date and day == session)
    _require(
        any(entry.calendar_date == session and entry.is_open is True for entry in snapshot.days)
    )


def verify_etf_nav_readback(
    payload: Mapping[str, object],
    expected: EtfNavEvidence,
    *,
    cutoff: datetime,
    calendar: CurrentPublishedExchangeCalendar,
) -> None:
    """Compare the authenticated current NAV API to a separately verified daily original.

    The caller authenticates the source and supplies the independent current
    calendar read at the same cutoff. Only an open session on the local
    review date is in scope. Its close cannot supply a missing NAV clock.
    """
    _require(payload.get("success") is True and payload.get("fund_code") == expected.fund_code)
    contract, rows = payload.get("contract"), payload.get("nav_data")
    if not isinstance(contract, dict) or not isinstance(rows, list):
        raise ValueError("Unpublished ETF NAV")
    _require(contract.get("mode") == "published" and contract.get("freshness_status") == "fresh")
    _require(contract.get("publication_id") == expected.publication_id)
    _require(
        contract.get("must_not_use_for_decision") is False and contract.get("blocked_reason") == ""
    )
    _verify_nav_original(expected, _instant(contract.get("published_at")), calendar, cutoff)
    _require(type(payload.get("count")) is int and payload["count"] == len(rows))
    matches = 0
    for row in rows:
        if not isinstance(row, dict) or row.get("fund_code") != expected.fund_code:
            raise ValueError("Unexpected NAV member")
        day = row.get("nav_date")
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("Invalid NAV day")
        _require(day <= expected.nav_date.isoformat())
        if day != expected.nav_date.isoformat():
            continue
        matches += 1
        _require(row.get("source") == expected.source)
        _require(_instant(row.get("available_at")) == expected.available_at)
        _require(_instant(row.get("fetched_at")) == expected.fetched_at)
        value = row.get("unit_nav")
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}\.[0-9]{4,6}", value):
            raise ValueError("Missing or invalid NAV amount")
        _require(Decimal(value) == expected.nav)
    _require(matches == 1)


def _verify_nav_original(
    expected: EtfNavEvidence,
    published: datetime,
    calendar: CurrentPublishedExchangeCalendar,
    cutoff: datetime,
    *,
    l1: bool = False,
) -> None:
    _require(_CODE.fullmatch(expected.fund_code) is not None)
    _require(expected.source.strip().casefold() not in {"", "unknown"})
    _require(expected.nav.is_finite() and expected.nav > 0)
    _require(bool(expected.publication_id.strip()))
    instant = expected.available_at
    upper = expected.available_by
    _require(
        type(expected.nav_date) is date
        and all(
            isinstance(t, datetime) and t.utcoffset() is not None
            for t in (expected.fetched_at, published, cutoff)
        )
        and expected.fetched_at <= published <= cutoff
    )
    if l1:
        session = cn_market_date_from_observation(cutoff)
        exchange = "SSE" if expected.fund_code.endswith(".SH") else "SZSE"
        previous = previous_nav_session(calendar, exchange, cutoff)
        _require(
            expected.nav_date in (session, previous)
            and type(expected.l1_proof_hash) is str
            and re.fullmatch("[0-9a-f]{64}", expected.l1_proof_hash) is not None
            and cn_market_session_close_utc(session) <= expected.fetched_at
        )
        if instant is None:
            _require(
                isinstance(upper, datetime)
                and upper.utcoffset() is not None
                and cn_market_session_close_utc(session) <= upper <= published
            )
            return
    else:
        _require(expected.l1_proof_hash is None)
        _verify_session(calendar, expected.fund_code, expected.nav_date, cutoff)
    _require(
        upper is None
        and isinstance(instant, datetime)
        and instant.utcoffset() is not None
        and cn_market_session_close_utc(expected.nav_date) <= instant <= expected.fetched_at
    )


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _reject_constant(_: str) -> NoReturn:
    raise ValueError("Non-finite ETF table constant")


def _daily_rows(body: bytes, required: tuple[str, ...]) -> list[dict[str, object]]:
    """Decode one complete Tushare table with unique keys and exact decimals."""
    envelope = json.loads(
        body, parse_float=Decimal, object_pairs_hook=_unique, parse_constant=_reject_constant
    )
    if not isinstance(envelope, dict) or type(envelope.get("code")) is not int:
        raise ValueError("Invalid daily response")
    table = envelope.get("data")
    if not isinstance(table, dict) or envelope["code"] != 0:
        raise ValueError("Missing daily table")
    _require(not set(table) - {"items", "fields", "has_more", "count"})
    fields, items = table.get("fields"), table.get("items")
    if not isinstance(fields, list) or not isinstance(items, list):
        raise ValueError("Malformed daily table")
    _require(all(isinstance(name, str) and name.strip() == name and name for name in fields))
    _require(
        len(set(fields)) == len(fields) and {"ts_code", "trade_date", *required} <= set(fields)
    )
    _require(table.get("has_more", False) is False and bool(items))
    count = table.get("count", len(items))
    # Tushare can report zero as an unspecified count with explicit has_more=false.
    _require(type(count) is int and (count == len(items) or (count == 0 and "has_more" in table)))
    _require(all(isinstance(row, list) and len(row) == len(fields) for row in items))
    return [dict(zip(fields, row, strict=True)) for row in items]


def _rows(body: bytes) -> list[dict[str, object]]:
    return _daily_rows(body, _VALUES)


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


@dataclass(frozen=True)
class DailyBarEvidence:
    """Independent pins from the scope, original response, audit and frozen price member."""

    asset_code: str
    api_name: str
    session: date
    completed_at: datetime
    body_sha256: str
    ingested_run_id: str
    recorded_at: datetime
    publication_id: str
    publication_hash: str


def _original_bar(
    body: bytes, *, code: str, session: date, body_sha256: str, stock_table: bool = False
) -> ExactPriceBarValues:
    """Select a unique row without changing the provider or inferring missing values."""
    _require(_CODE.fullmatch(code) is not None and hashlib.sha256(body).hexdigest() == body_sha256)
    source_code = _STOCK_TABLE_CODE if stock_table is True else _CODE
    target: dict[str, object] | None = None
    seen: set[str] = set()
    for row in _rows(body):
        ticker = row["ts_code"]
        if not isinstance(ticker, str) or not source_code.fullmatch(ticker) or ticker in seen:
            raise ValueError("daily_bar_original_identity")
        seen.add(ticker)
        _require(row["trade_date"] == session.strftime("%Y%m%d"))
        if ticker == code:
            target = row
    if target is None or not _consistent_values(target):
        raise ValueError("daily_bar_original_unverified")
    return _exact_price_values_from_row(target)


def _price_member(
    snapshot: EquityResearchSnapshotResult,
    expected: DailyBarEvidence,
    cutoff: datetime,
    publication_key: str,
) -> Mapping[str, object]:
    code = expected.asset_code
    kind = {"daily": AssetType.STOCK, "fund_daily": AssetType.ETF}.get(expected.api_name)
    identity = snapshot.identity
    _require(
        kind is not None
        and snapshot.stock_code == code
        and identity.status == "fresh"
        and identity.must_not_use_for_decision is False
        and identity.block_reason_code == ""
        and isinstance(identity.data, dict)
        and identity.data.get("code") == code
        and identity.data.get("asset_type") == kind.value
        and identity.data.get("is_active") is True
        and identity.data.get("exchange")
        == (MarketExchange.SSE.value if code.endswith(".SH") else MarketExchange.SZSE.value)
        and identity.data.get("currency") == "CNY"
    )
    section = snapshot.sections.get("price_history")
    if section is None or not isinstance(section.data, dict):
        raise ValueError("daily_bar_history_missing")
    gate = section.data
    _require(
        section.required is True
        and section.status == "fresh"
        and section.must_not_use_for_decision is False
        and section.block_reason_code == ""
        and gate.get("must_not_use_for_decision") is False
        and gate.get("blocked_reason") == ""
        and gate.get("freshness_status") in ("fresh", "latest_completed_session")
        and gate.get("freshness_scope") == "asset"
        and gate.get("asset_code") == code
        and gate.get("dataset_key") == "equity.price.bar"
        and gate.get("publication_key") == publication_key
        and gate.get("publication_outcome") == "success"
        and gate.get("selected_source") == "tushare"
        and gate.get("publication_id") == expected.publication_id
        and gate.get("publication_hash") == expected.publication_hash
    )
    published = _instant(gate.get("published_at"))
    close = cn_market_session_close_utc(expected.session)
    _require(
        _instant(gate.get("observed_at")) == close
        and close <= _instant(gate.get("as_of")) <= published
        and close <= expected.completed_at <= expected.recorded_at <= published <= cutoff
    )
    rows = gate.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("daily_bar_rows_missing")
    previous: str | None = None
    for row in rows:
        if not isinstance(row, dict) or row.get("asset_code") != code:
            raise ValueError("daily_bar_member_mismatch")
        day = row.get("timestamp")
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("daily_bar_invalid_session")
        _require(
            (previous is None or day > previous)
            and row.get("must_not_use_for_decision", False) is False
            and not row.get("blocked_reason")
            and row.get("quality_status", "accepted") == "accepted"
            and row.get("period") == "1d"
            and row.get("adjustment") == PriceAdjustment.NONE.value
        )
        previous = day
    _require(previous == expected.session.isoformat())
    if not isinstance(row, dict):
        raise ValueError("daily_bar_member_missing")
    return row


def verify_daily_bar_readback(
    snapshot: EquityResearchSnapshotResult,
    expected: DailyBarEvidence,
    *,
    body: bytes,
    calendar: CurrentPublishedExchangeCalendar,
    cutoff: datetime,
) -> None:
    """Compare the seven L1 price fields with the independently audited daily table.

    The caller authenticates the research snapshot, security and source eligibility,
    the publication member and the unique successful audit binding its ingestion
    run to the response. Interval end and local completion are not quote clocks.
    A successful comparison grants no publication authority or day credit.
    """
    if snapshot.must_not_use_for_decision is not False or snapshot.status not in (
        "fresh",
        "partial",
    ):
        raise ValueError("daily_snapshot_blocked")
    _compare_daily_bar_readback(snapshot, expected, body=body, calendar=calendar, cutoff=cutoff)


def _compare_daily_bar_readback(
    snapshot: EquityResearchSnapshotResult,
    expected: DailyBarEvidence,
    *,
    body: bytes,
    calendar: CurrentPublishedExchangeCalendar,
    cutoff: datetime,
    publication_key: str = "current",
) -> None:
    """Compare only the applicable published data. The caller enforces the read scope."""
    code = expected.asset_code
    _require(
        _CODE.fullmatch(code) is not None
        and type(expected.session) is date
        and all(
            isinstance(t, datetime) and t.utcoffset() is not None
            for t in (expected.completed_at, expected.recorded_at, cutoff)
        )
        and bool(expected.publication_id.strip())
        and re.fullmatch("[0-9a-f]{64}", expected.publication_hash) is not None
        and str(UUID(expected.ingested_run_id)) == expected.ingested_run_id
        and UUID(expected.ingested_run_id).int != 0
    )
    _verify_session(calendar, code, expected.session, cutoff)
    original = _original_bar(
        body,
        code=code,
        session=expected.session,
        body_sha256=expected.body_sha256,
        stock_table=expected.api_name == "daily",
    )
    row = _price_member(snapshot, expected, cutoff, publication_key)
    _require(
        row.get("source") == "tushare"
        and row.get("ingested_run_id") == expected.ingested_run_id
        and ("raw_payload_hash" not in row or row["raw_payload_hash"] == expected.body_sha256)
        and _instant(row.get("fetched_at")) == expected.recorded_at
    )
    for key in ("open", "high", "low", "close", "volume", "amount"):
        value = row.get(key)
        if (
            type(value) not in (int, float)
            or safe_float(value) is None
            or Decimal(str(value)) != getattr(original, key)
        ):
            raise ValueError(f"daily_bar_{key}_mismatch")
