"""Value and point-in-time checks for daily fund NAV observations."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING

from apps.data_center.domain.market_time import cn_market_date_from_observation

if TYPE_CHECKING:
    from apps.data_center.domain.entities import FundNavFact


def unique_fund_nav_facts(facts: Sequence[FundNavFact]) -> list[FundNavFact]:
    """Coalesce exact duplicates only, before storage or publication selection."""
    unique: dict[tuple[str, date, str], FundNavFact] = {}
    for fact in facts:
        key = (fact.fund_code, fact.nav_date, fact.source)
        if unique.setdefault(key, fact) != fact:
            raise ValueError("fund_nav_conflicting_input")
    return list(unique.values())


def validate_nav_values(
    fund_code: str, nav: float, acc_nav: float | None, daily_return: float | None
) -> None:
    """Reject missing identifiers, invalid NAVs and non-finite returns."""
    if not fund_code:
        raise ValueError("FundNavFact.fund_code cannot be empty")
    if isinstance(nav, bool) or not math.isfinite(nav) or nav <= 0:
        raise ValueError(f"FundNavFact.nav must be positive and finite: {nav}")
    for field_name, value in (
        ("acc_nav", acc_nav),
        ("daily_return", daily_return),
    ):
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"FundNavFact.{field_name} must be finite")
    if acc_nav is not None and acc_nav <= 0:
        raise ValueError("FundNavFact.acc_nav must be positive")


def validate_nav_availability(
    *,
    nav_date: date,
    available_at: datetime | None,
    fetched_at: datetime,
    source: str,
    source_record_id: str,
    raw_payload_hash: str,
) -> None:
    """Check source evidence when a NAV asserts an availability timestamp."""
    if available_at is None:
        return
    if (
        not isinstance(available_at, datetime)
        or available_at.tzinfo is None
        or available_at.utcoffset() is None
        or fetched_at.tzinfo is None
        or fetched_at.utcoffset() is None
        or available_at > fetched_at
        or cn_market_date_from_observation(available_at) < nav_date
        or not source.strip()
        or not source_record_id.strip()
        or len(raw_payload_hash) != 64
        or any(c not in "0123456789abcdef" for c in raw_payload_hash)
    ):
        raise ValueError("FundNavFact availability requires aware, bounded source evidence")
