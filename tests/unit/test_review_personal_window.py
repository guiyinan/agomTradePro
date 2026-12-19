"""Replay synthetic observations only. These tests cannot award L1 session credit."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest

from scripts import review_personal_l1 as daily
from scripts.review_personal_window import SessionReadback, compare_five_sessions
from tests.unit import test_review_personal_etf_close as prices
from tests.unit import test_review_personal_l1 as pool

SHA = "a" * 40
SCOPE_HASH = "b" * 64
START = date(2026, 12, 17)
DAYS = tuple(START + timedelta(days=n) for n in (0, 1, 4, 5, 6))
CODES = ("000000.SH", "000000.SZ")
SCOPE = replace(pool.SCOPE, funds=frozenset(CODES))
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


def _calendar(venue, day, prev, cutoff):
    base = prices._calendar(exchange=venue, day=day, cutoff=cutoff)
    seal = base.record.seal
    source = seal.snapshot
    entry = prices.ExchangeCalendarDay(venue, day, True, prev)
    snapshot = prices.make_exchange_calendar_snapshot(
        replace(source.candidate, days=(entry,)),
        snapshot_id=source.snapshot_id,
        recorded_at=source.recorded_at,
    )
    member = prices._member_reference(
        snapshot,
        dataset=seal.dataset,
        natural_key=prices.calendar_snapshot_natural_key(venue, day, day),
    )
    record = prices._record(
        seal=prices._seal(snapshot=snapshot, dataset=seal.dataset, member_reference=member)
    )
    return replace(base, record=record, pointer=prices._pointer(record))


@pytest.fixture
def series(monkeypatch):
    market, fund = pool._fixture(monkeypatch)
    previous = START - timedelta(days=1)
    days = []
    for day in DAYS:
        cutoff = datetime.combine(day, NOW.time(), UTC) - timedelta(minutes=15)
        pairs = []
        for code, venue in zip(CODES, ("SSE", "SZSE"), strict=True):
            receipt = replace(market.receipt, asset_code=code, session=day, request_id=uuid4())
            calendar = _calendar(venue, day, previous, cutoff)
            pairs.append((replace(market, receipt=receipt, calendar=calendar), fund))
        days.append(
            SessionReadback(
                SHA, SCOPE_HASH, day, cutoff, cutoff + timedelta(minutes=1), tuple(pairs)
            )
        )
        previous = day
    return days


@pytest.fixture
def compared(series, monkeypatch):
    # Only replace the per-member source replay. The actual pool and formal calendars still run.
    monkeypatch.setattr(
        daily, "compare_research_member", lambda *a, **k: daily.DataComparison(12, 1, "")
    )
    return series


def _run(days):
    return compare_five_sessions(
        SCOPE, days, candidate=SHA, scope_sha256=SCOPE_HASH, reviewed_at=NOW
    )


def test_open_predecessor_across_weekend_and_no_authority(compared):
    result = _run(compared)
    assert result.sessions == DAYS
    assert result.fields_per_session == 24
    assert result.days_credited == 0 and result.must_not_use_for_decision is True


def test_counts_cannot_replace_real_source_replay(series):
    with pytest.raises(ValueError):
        _run(series)


@pytest.mark.parametrize("case", ["missing", "extra", "reorder", "repeated", "partial", "replay"])
def test_no_trimming_sorting_or_receipt_reuse(compared, case):
    if case == "missing":
        compared.pop(2)
    elif case == "extra":
        compared.append(compared[-1])
    elif case == "reorder":
        compared[1], compared[2] = compared[2], compared[1]
    elif case == "repeated":
        compared[2] = compared[1]
    elif case == "partial":
        compared[2] = replace(compared[2], reads=compared[2].reads[:1])
    else:
        m, fund = compared[2].reads[0]
        old = compared[0].reads[1][0].receipt.request_id
        replay = replace(m, receipt=replace(m.receipt, request_id=old))
        compared[2] = replace(compared[2], reads=((replay, fund), compared[2].reads[1]))
    with pytest.raises(ValueError):
        _run(compared)


@pytest.mark.parametrize(
    "change",
    [
        {"candidate": "c" * 40},
        {"scope_sha256": "d" * 64},
        {"cutoff": NOW},
        {"recorded_at": NOW},
        {"recorded_at": NOW.replace(tzinfo=None)},
        {"recorded_at": NOW.replace(day=21, hour=3)},
    ],
)
def test_no_rebinding_or_late_recording(compared, change):
    compared[2] = replace(compared[2], **change)
    with pytest.raises(ValueError):
        _run(compared)


@pytest.mark.parametrize("indices", [(0,), (1,), (0, 1)])
def test_exchange_gap_on_one_or_both_venues(compared, indices):
    row = compared[2]
    pairs = list(row.reads)
    for i in indices:
        market, other = pairs[i]
        calendar = _calendar(("SSE", "SZSE")[i], row.session, DAYS[0], row.cutoff)
        pairs[i] = (replace(market, calendar=calendar), other)
    compared[2] = replace(row, reads=tuple(pairs))
    with pytest.raises(ValueError):
        _run(compared)


def test_cannot_replay_a_future_observation(compared):
    compared[-1] = replace(compared[-1], recorded_at=NOW + timedelta(seconds=1))
    with pytest.raises(ValueError):
        _run(compared)
