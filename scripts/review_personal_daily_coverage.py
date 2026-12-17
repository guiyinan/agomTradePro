"""Review DATA-02 L1 metadata locally without granting a day of research credit.

The caller verifies the sealed scope, source snapshot and trading calendar before
joining the public inventory locally. Neither codes nor raw rows leave this check.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import TypedDict
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")


class DatasetReview(TypedDict):
    """Aggregate counters for one applicable part of the frozen scope."""

    applicable: int
    required_fields: int
    stored: int
    published_members: int
    latest_fact_dates: dict[str, int]
    latest_published_dates: dict[str, int]
    review: dict[str, int]


class CoverageReview(TypedDict):
    """Preflight results only. Actual research reads require separate evidence."""

    datasets: dict[str, DatasetReview]
    required_cells: int
    metadata_holds: int
    days_credited: int


@dataclass(frozen=True)
class _Inventory:
    count: int
    latest: date | datetime
    complete: bool

    @property
    def day(self) -> date:
        if isinstance(self.latest, datetime):
            return self.latest.astimezone(_SHANGHAI).date()
        return self.latest


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Inconsistent or incomplete daily coverage evidence")


def _day(raw: object) -> date:
    if not isinstance(raw, str):
        raise ValueError("Missing coverage date")
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        raise ValueError("Invalid coverage date") from None
    _require(raw == parsed.isoformat())
    return parsed


def _inventory(raw: object, quote: bool, width: int) -> _Inventory | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) != width:
        raise ValueError("Invalid inventory row")
    count, stamp, *counters = raw
    _require(type(count) is int and count > 0)
    _require(all(type(n) is int and 0 <= n <= count for n in counters))
    latest: date | datetime
    if quote:
        if not isinstance(stamp, str):
            raise ValueError("Missing quote clock")
        try:
            latest = datetime.fromisoformat(stamp)
        except ValueError:
            raise ValueError("Invalid quote clock") from None
        _require(latest.utcoffset() is not None)
    else:
        latest = _day(stamp)
    return _Inventory(count, latest, all(n == count for n in counters))


def _fields(value: object) -> int:
    if not isinstance(value, list) or not value:
        raise ValueError("Missing required field list")
    _require(all(isinstance(f, str) and f and f == f.strip() for f in value))
    _require(len(value) == len(set(value)))
    return len(value)


def _reason(
    member: _Inventory,
    name: str,
    session: date,
    observed_at: datetime,
    period: date,
) -> str:
    if member.day > session or (
        isinstance(member.latest, datetime) and member.latest > observed_at
    ):
        return "future"
    if name == "financial":
        if member.day != period:
            return "period_review"
    elif member.day < session:
        return "prior_date_review"
    if not member.complete:
        return "incomplete_evidence"
    return "independent_review_required"


def review_coverage(
    *,
    stocks: frozenset[str],
    funds: frozenset[str],
    fields: Mapping[str, Mapping[str, object]],
    observed_at: datetime,
    session: date,
    pointers: Mapping[str, Mapping[str, object]],
    records: Mapping[str, Mapping[str, Mapping[str, object]]],
) -> CoverageReview:
    """Count applicable gaps without inferring publication from raw facts.

    Records are the local join of the full frozen universe against each dataset.
    An absent row must be represented by an explicit null, never by removing a
    security. A date match still requires an independent point-in-time review.
    """
    universe = stocks | funds
    _require(bool(universe) and not stocks.intersection(funds))
    _require(all(isinstance(c, str) and c and c.strip() == c for c in universe))
    _require(type(session) is date and observed_at.utcoffset() is not None)
    _require(session <= observed_at.astimezone(_SHANGHAI).date())
    _require(set(fields) == {"all", "equities", "etfs"})
    _require(set(fields["all"]) == {"price_history", "latest_quote"})
    _require(set(fields["equities"]) == {"valuation", "financials", "period_end"})
    _require(set(fields["etfs"]) == {"fund_nav"})
    period = _day(fields["equities"]["period_end"])
    _require(period <= session)
    specs = {
        "quote": (universe, _fields(fields["all"]["latest_quote"])),
        "price": (universe, _fields(fields["all"]["price_history"])),
        "valuation": (stocks, _fields(fields["equities"]["valuation"])),
        "financial": (stocks, _fields(fields["equities"]["financials"])),
        "nav": (funds, _fields(fields["etfs"]["fund_nav"])),
    }
    _require(set(pointers) == set(records) == set(specs))
    holds: set[str] = set()
    datasets: dict[str, DatasetReview] = {}
    for name, (applicable, width) in specs.items():
        rows = records[name]
        _require(set(rows) == universe)
        present = pointers[name].get("pointer_present")
        eligible = pointers[name].get("pointer_eligible")
        _require(type(present) is bool and type(eligible) is bool)
        _require(not eligible or present is True)
        stored: Counter[str] = Counter()
        published: Counter[str] = Counter()
        reasons: Counter[str] = Counter()
        for code in applicable:
            row = rows[code]
            _require({"exact_facts", "current_members"}.issubset(row))
            fact = _inventory(row["exact_facts"], name == "quote", 4)
            member = _inventory(row["current_members"], name == "quote", 6)
            if fact is not None:
                stored[fact.day.isoformat()] += 1
            if member is not None:
                if fact is None or not eligible:
                    raise ValueError("Unbound publication member")
                _require(member.count <= fact.count and member.latest <= fact.latest)
                published[member.day.isoformat()] += 1
                reason = _reason(member, name, session, observed_at, period)
            elif fact is None:
                reason = "facts_absent"
            elif not present:
                reason = "no_publication"
            elif not eligible:
                reason = "pointer_blocked"
            else:
                reason = "not_a_member"
            reasons[reason] += 1
            if reason != "independent_review_required":
                holds.add(code)
        datasets[name] = DatasetReview(
            applicable=len(applicable),
            required_fields=width * len(applicable),
            stored=stored.total(),
            published_members=published.total(),
            latest_fact_dates=dict(stored),
            latest_published_dates=dict(published),
            review=dict(reasons),
        )
    return CoverageReview(
        datasets=datasets,
        required_cells=sum(d["required_fields"] for d in datasets.values()),
        metadata_holds=len(holds),
        days_credited=0,
    )
