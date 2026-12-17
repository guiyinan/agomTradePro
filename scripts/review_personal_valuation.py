"""Compare a personal daily research read to its independently checked valuation row."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction

from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.infrastructure.tushare_replay_parser import (
    TUSHARE_MARKET_CAP_MULTIPLIER_TO_CNY,
)
from apps.equity.application.research_snapshot import EquityResearchSnapshotResult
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


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _instant(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("valuation_clock_missing")
    stamp = datetime.fromisoformat(value)
    _require(stamp.utcoffset() is not None, "valuation_clock_naive")
    return stamp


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


def verify_valuation_readback(
    snapshot: EquityResearchSnapshotResult,
    expected: ValuationEvidence,
    *,
    original: Mapping[str, object],
    cutoff: datetime,
) -> None:
    """Check one L1 session without granting publication, trading or day credit.

    The caller authenticates the research result, session, publication and
    source qualification, and selects the unique daily_basic row from the
    digest-verified response decoded with decimal numbers. Static PE and
    older rows cannot fill an absent trailing multiple.
    """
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
    stamp = day.strftime("%Y%m%d")
    _require(
        original.get("ts_code") == code and original.get("trade_date") == stamp,
        "valuation_original",
    )
    _require(
        snapshot.stock_code == code
        and snapshot.must_not_use_for_decision is False
        and snapshot.status in ("fresh", "partial"),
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
        and gate.get("publication_key") == "current"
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
    multiplier = TUSHARE_MARKET_CAP_MULTIPLIER_TO_CNY
    _require(
        extra.get("market_cap_multiplier_to_storage") == multiplier
        and multiplier.is_integer()
        and extra.get("market_cap_original_unit") == "万元"
        and extra.get("market_cap_canonical_unit") == "元",
        "valuation_units",
    )
    _compare(target, "pe_ttm", original.get("pe_ttm"))
    _compare(target, "pb", original.get("pb"))
    _compare(target, "market_cap", original.get("total_mv"), int(multiplier))
