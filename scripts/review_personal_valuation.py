"""Compare a personal daily research read to its independently checked valuation row."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_research_nav_group import parse_nav_evidence_timestamp
from apps.data_center.domain.enums import AssetType, MarketExchange
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.equity.application.research_snapshot import EquityResearchSnapshotResult
from scripts.review_personal_etf_close import _STOCK_TABLE_CODE, _daily_rows, _verify_session
from shared.numeric import safe_float


@dataclass(frozen=True)
class ValuationEvidence:
    """Identities from the frozen scope, response audit and independent publication read."""

    asset_code: str
    session: date
    completed_at: datetime
    body_sha256: str
    publication_id: str
    publication_hash: str
    market_cap_multiplier: int


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _instant(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("valuation_clock_missing")
    if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?", value, re.ASCII):
        raise ValueError("valuation_clock_naive")
    return parse_nav_evidence_timestamp(value)


def _compare(row: Mapping[str, object], key: str, raw: object, multiplier: int = 1) -> None:
    reason = f"valuation_{key}_unverified"
    if isinstance(raw, bool) or not isinstance(raw, (int, Decimal)):
        raise ValueError(reason)
    actual = row.get(key)
    if type(actual) not in (int, float) or safe_float(actual) is None:
        raise ValueError(reason)
    number = safe_float(raw)
    _require(number is not None and (number != 0 or raw == 0), reason)
    _require(Fraction(str(actual)) == Fraction(raw) * multiplier, reason)
    if key == "market_cap":
        _require(raw > 0, reason)


def _original_valuation(body: bytes, expected: ValuationEvidence) -> Mapping[str, object]:
    """Reject ambiguous batches before selecting a single daily_basic row."""
    _require(
        type(body) is bytes and hashlib.sha256(body).hexdigest() == expected.body_sha256,
        "valuation_body",
    )
    stamp = expected.session.strftime("%Y%m%d")
    seen: set[str] = set()
    target = None
    for row in _daily_rows(body, ("pe_ttm", "pb", "total_mv")):
        code = row["ts_code"]
        # The full market response can include Beijing outside the frozen SH/SZ scope.
        if not isinstance(code, str) or _STOCK_TABLE_CODE.fullmatch(code) is None:
            raise ValueError("valuation_original_identity")
        _require(code not in seen and row["trade_date"] == stamp, "valuation_original_ambiguous")
        seen.add(code)
        if code == expected.asset_code:
            target = row
    if target is None:
        raise ValueError("valuation_original_missing")
    return target


def verify_valuation_readback(
    snapshot: EquityResearchSnapshotResult,
    expected: ValuationEvidence,
    *,
    body: bytes,
    calendar: CurrentPublishedExchangeCalendar,
    cutoff: datetime,
) -> None:
    """Check one L1 session without granting publication, trading or day credit.

    The caller authenticates the research result, session, publication and
    source qualification and unit contract independently of the readback.
    Supply the exact daily_basic response bytes and the independent formal
    calendar for this cutoff. Static PE and
    older rows cannot fill an absent trailing multiple.
    """
    if snapshot.must_not_use_for_decision is not False or snapshot.status not in (
        "fresh",
        "partial",
    ):
        raise ValueError("valuation_snapshot_blocked")
    _compare_valuation_readback(
        snapshot, expected, body=body, calendar=calendar, cutoff=cutoff, daily_close=None
    )


def _compare_valuation_readback(
    snapshot: EquityResearchSnapshotResult,
    expected: ValuationEvidence,
    *,
    body: bytes,
    calendar: CurrentPublishedExchangeCalendar,
    cutoff: datetime,
    daily_close: Decimal | None,
    publication_key: str = "current",
) -> None:
    """Compare only the applicable published data. The caller enforces the read scope."""
    code, day, end = expected.asset_code, expected.session, expected.completed_at
    _require(
        type(day) is date and re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code) is not None,
        "valuation_identity",
    )
    _require(
        end.utcoffset() is not None and cutoff.utcoffset() is not None, "valuation_clock_naive"
    )
    close = cn_market_session_close_utc(day)
    _require(
        close <= end <= cutoff and cn_market_date_from_observation(cutoff) == day,
        "valuation_session",
    )
    _require(
        all(
            re.fullmatch("[a-f0-9]{64}", h)
            for h in (expected.body_sha256, expected.publication_hash)
        )
        and bool(expected.publication_id.strip()),
        "valuation_identity",
    )
    _verify_session(calendar, code, day, cutoff)
    original = _original_valuation(body, expected)
    if daily_close is not None:
        original_close = original.get("close")
        _require(
            type(original_close) in (int, Decimal) and original_close == daily_close,
            "valuation_close_conflict",
        )
    stamp = day.strftime("%Y%m%d")
    identity = snapshot.identity
    exchange = MarketExchange.SSE if code.endswith(".SH") else MarketExchange.SZSE
    _require(
        identity.status == "fresh"
        and identity.must_not_use_for_decision is False
        and identity.block_reason_code == ""
        and isinstance(identity.data, dict)
        and identity.data.get("code") == code
        and identity.data.get("asset_type") == AssetType.STOCK.value
        and identity.data.get("exchange") == exchange.value
        and identity.data.get("is_active") is True
        and identity.data.get("currency") == "CNY",
        "valuation_master",
    )
    _require(
        snapshot.stock_code == code,
        "valuation_snapshot_blocked",
    )
    section = snapshot.sections.get("valuation")
    if section is None or not isinstance(section.data, dict):
        raise ValueError("valuation_section_missing")
    _require(
        section.required is True
        and section.status == "fresh"
        and section.must_not_use_for_decision is False
        and section.block_reason_code == "",
        "valuation_section_blocked",
    )
    gate = section.data
    _require(
        gate.get("dataset_key") == "equity.valuation.fact"
        and gate.get("publication_key") == publication_key
        and gate.get("publication_id") == expected.publication_id
        and gate.get("publication_hash") == expected.publication_hash
        and gate.get("selected_source") == "tushare",
        "valuation_publication",
    )
    _require(
        gate.get("publication_outcome") == "success"
        and gate.get("must_not_use_for_decision") is False
        and gate.get("blocked_reason") == ""
        and gate.get("freshness_status") == "fresh"
        and gate.get("freshness_scope") == "asset"
        and gate.get("asset_code") == code,
        "valuation_gate",
    )
    published = _instant(gate.get("published_at"))
    _require(
        close <= _instant(gate.get("as_of")) <= published and end <= published <= cutoff,
        "valuation_publication_clock",
    )
    rows = gate.get("rows")
    if not isinstance(rows, list):
        raise ValueError("valuation_rows_missing")
    target = None
    for row in rows:
        if not isinstance(row, dict) or row.get("asset_code") != code:
            raise ValueError("valuation_member")
        value = row.get("val_date")
        if (
            not isinstance(value, str)
            or date.fromisoformat(value).isoformat() != value
            or value > day.isoformat()
        ):
            raise ValueError("valuation_date")
        if value == day.isoformat():
            _require(target is None, "valuation_duplicate")
            target = row
    if target is None:
        raise ValueError("valuation_missing")
    _require(
        target.get("source") == "tushare"
        and target.get("raw_payload_hash") == expected.body_sha256
        and target.get("source_record_id")
        == f"tushare:daily_basic:{stamp}:{code}:{expected.body_sha256[:16]}",
        "valuation_source",
    )
    _require(
        _instant(target.get("observed_at")) == close
        and _instant(target.get("available_at")) == _instant(target.get("fetched_at")) == end,
        "valuation_time",
    )
    extra = target.get("extra")
    if not isinstance(extra, dict):
        raise ValueError("valuation_metadata")
    _require(
        extra.get("raw_payload_scope") == "batch_response_body"
        and extra.get("availability_basis") == "response_completed_utc"
        and _instant(extra.get("response_completed_at")) == end,
        "valuation_provenance",
    )
    multiplier = expected.market_cap_multiplier
    _require(
        type(multiplier) is int
        and multiplier > 1
        and extra.get("market_cap_multiplier_to_storage") == multiplier
        and extra.get("market_cap_original_unit") == "万元"
        and extra.get("market_cap_canonical_unit") == "元",
        "valuation_units",
    )
    _compare(target, "pe_ttm", original.get("pe_ttm"))
    _compare(target, "pb", original.get("pb"))
    _compare(target, "market_cap", original.get("total_mv"), multiplier)
