"""Pure date helpers shared by market-data freshness checks."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta


def business_day_age(observed_at: date, as_of_date: date) -> int:
    """Count weekdays after ``observed_at`` through ``as_of_date``.

    This deliberately excludes weekends without pretending to know exchange
    holidays. Consumers that own a trading calendar should use that richer
    calendar; generic market-data freshness checks use this conservative
    weekday baseline so Saturday and Sunday never consume the stale budget.
    """

    if as_of_date <= observed_at:
        return 0
    current = observed_at + timedelta(days=1)
    age = 0
    while current <= as_of_date:
        if current.weekday() < 5:
            age += 1
        current += timedelta(days=1)
    return age


_ISO_INSTANT = re.compile(
    r"[0-9]{4}(?:-?[0-9]{2}-?[0-9]{2}|-?W[0-9]{2}(?:-?[1-7])?)[Tt ]"
    r"[0-9]{2}(?::?[0-9]{2}(?::?[0-9]{2}(?:[.,][0-9]{1,6}0*)?)?)?"
    r"(?P<offset>Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9](?::?[0-5][0-9])?)?)"
)


def parse_known_offset_datetime(value: str) -> datetime:
    """Require known offsets and explicit seconds for lossless microsecond fractions."""
    match = _ISO_INSTANT.fullmatch(value)
    if match is None:
        raise ValueError("Expected an ISO datetime with a known UTC offset")
    offset = match["offset"]
    if offset.startswith("-") and not offset[1:].strip("0:"):
        raise ValueError("Unknown UTC offset")
    return datetime.fromisoformat(value)
