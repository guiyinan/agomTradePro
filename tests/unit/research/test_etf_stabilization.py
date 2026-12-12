"""CAL-04 volume/price matching and optional Application integration tests."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from functools import partial

import pytest

from apps.research.application.etf_activity import ObserveEtfPoolActivity
from apps.research.domain.etf_activity import (
    ActivityConfig,
    EtfActivityError,
    MarketActivity,
    MembershipEvidence,
    PoolActivity,
    PoolStatus,
    ShareObservation,
    TurnoverObservation,
)
from apps.research.domain.etf_stabilization import (
    BenchmarkCloseObservation,
    evaluate_stabilization_pattern,
)

KNOWN = datetime(2026, 2, 21, 18, tzinfo=timezone(timedelta(hours=8), "Asia/Shanghai"))
EARLY = KNOWN - timedelta(days=30)
SESSIONS = tuple(date(2026, 2, 1) + timedelta(days=i) for i in range(21))
TARGET = SESSIONS[-1]
VERSION = "csi300-close-v1"
_evaluate = partial(
    evaluate_stabilization_pattern, expected_benchmark_id="000300.SH", expected_close_time=time(15)
)


def _pool(activity: MarketActivity = "elevated", status: PoolStatus = "complete") -> PoolActivity:
    return PoolActivity(
        status=status,
        activity=activity,
        ratio=2.0 if activity == "elevated" else 1.0,
        expected_members=1,
        valid_members=1,
        missing_required=(),
        valid_member_share=1.0,
        scale_coverage=1.0,
        partial_subset_ratio=None,
        max_member_contribution=1.0,
        leave_one_out=(),
        single_member_driven=False,
        blocked_reasons=() if status == "complete" else ("REQUIRED_MEMBER_MISSING",),
    )


def _close(
    session_on: date,
    value: float | None,
    *,
    version: str = VERSION,
    benchmark_id: str = "000300.SH",
    available_at: datetime | None = None,
    first_seen_at: datetime | None = None,
    recorded_at: datetime | None = None,
) -> BenchmarkCloseObservation:
    closes_at = datetime.combine(session_on, time(15), KNOWN.tzinfo)
    return BenchmarkCloseObservation(
        closes_at=closes_at,
        benchmark_id=benchmark_id,
        close_version=version,
        session_on=session_on,
        close=value,
        available_at=available_at or closes_at,
        first_seen_at=first_seen_at or closes_at,
        recorded_at=recorded_at or closes_at,
    )


def _pattern_closes() -> tuple[BenchmarkCloseObservation, ...]:
    days = SESSIONS[-3:]
    return (_close(days[0], 100.0), _close(days[1], 99.0), _close(days[2], 99.0))


def test_pre_registered_three_session_price_condition_matches() -> None:
    got = _evaluate(_pool(), TARGET, SESSIONS, _pattern_closes(), KNOWN)

    assert got.stabilization_pattern == "matched"
    assert got.reason is None
    assert got.close_version == VERSION
    assert tuple(item.session_on for item in got.evidence) == SESSIONS[-3:]
    assert got.actor_attribution == "not_identifiable"
    assert got.must_not_use_for_decision is True


def test_effective_evidence_without_price_condition_is_not_matched() -> None:
    days = SESSIONS[-3:]
    closes = (_close(days[0], 100.0), _close(days[1], 101.0), _close(days[2], 102.0))

    got = _evaluate(_pool(), TARGET, SESSIONS, closes, KNOWN)

    assert got.stabilization_pattern == "not_matched"
    assert got.reason is None


def test_normal_activity_is_not_matched_when_required_close_evidence_exists() -> None:
    got = _evaluate(_pool(activity="normal"), TARGET, SESSIONS, _pattern_closes(), KNOWN)

    assert got.stabilization_pattern == "not_matched"


def test_missing_input_or_incomplete_pool_stays_insufficient() -> None:
    missing = _evaluate(_pool(), TARGET, SESSIONS, (), KNOWN)
    incomplete = _evaluate(_pool(status="partial"), TARGET, SESSIONS, _pattern_closes(), KNOWN)

    assert missing.stabilization_pattern == "insufficient_evidence"
    assert missing.reason == "BENCHMARK_CLOSES_MISSING"
    assert incomplete.stabilization_pattern == "insufficient_evidence"
    assert incomplete.reason == "POOL_ACTIVITY_INCOMPLETE"
    assert incomplete.actor_attribution == "not_identifiable"
    assert incomplete.must_not_use_for_decision is True


@pytest.mark.parametrize(
    ("pool", "reason"),
    [
        (replace(_pool(), ratio=None), "POOL_ACTIVITY_INVALID"),
        (replace(_pool(), ratio=math.nan), "POOL_ACTIVITY_INVALID"),
        (_pool(activity="unknown"), "POOL_ACTIVITY_INCOMPLETE"),
    ],
)
def test_invalid_or_unknown_pool_activity_stays_insufficient(
    pool: PoolActivity, reason: str
) -> None:
    got = _evaluate(pool, TARGET, SESSIONS, _pattern_closes(), KNOWN)

    assert got.stabilization_pattern == "insufficient_evidence"
    assert got.reason == reason


def test_application_keeps_old_call_shape_and_publishes_optional_evidence() -> None:
    class Readers:
        def read_membership(self, pool_id: str, known_at: datetime) -> Sequence[MembershipEvidence]:
            return [MembershipEvidence("A", date(2025, 12, 31), EARLY, "H", True, True)]

        def read_sessions(self, through: date) -> Sequence[date]:
            return tuple(session for session in SESSIONS if session <= through)

        def read_turnover(
            self, etf_ids: Sequence[str], start: date, end: date
        ) -> Sequence[TurnoverObservation]:
            return [
                TurnoverObservation("A", session, 200.0 if session == TARGET else 100.0, EARLY)
                for session in SESSIONS
                if start <= session <= end
            ]

        def read_shares(
            self, etf_ids: Sequence[str], start: date, end: date, known_at: datetime
        ) -> Sequence[ShareObservation]:
            return ()

        def read_lagged_scale(
            self, etf_ids: Sequence[str], known_at: datetime
        ) -> Mapping[str, float | None]:
            return {"A": 1.0}

    readers = Readers()
    observe = ObserveEtfPoolActivity(
        readers,
        readers,
        readers,
        readers,
        readers,
        ActivityConfig(version="t1", benchmark_id="000300.SH", benchmark_close_time=time(15)),
    )

    without_input = observe.execute("p", TARGET, KNOWN)
    with_input = observe.execute("p", TARGET, KNOWN, benchmark_closes=_pattern_closes())

    assert without_input.stabilization.stabilization_pattern == "insufficient_evidence"
    assert without_input.stabilization.reason == "BENCHMARK_CLOSES_MISSING"
    assert with_input.pool.status == "complete" and with_input.pool.activity == "elevated"
    assert with_input.stabilization.stabilization_pattern == "matched"
    assert with_input.stabilization.actor_attribution == "not_identifiable"
    assert with_input.must_not_use_for_decision is True


def test_missing_close_in_required_three_session_window_is_insufficient() -> None:
    closes = _pattern_closes()
    got = _evaluate(_pool(), TARGET, SESSIONS, closes[:1] + closes[2:], KNOWN)

    assert got.stabilization_pattern == "insufficient_evidence"
    assert got.reason == "BENCHMARK_CLOSE_GAP"


@pytest.mark.parametrize("bad", [None, 0.0, -1.0, math.nan, math.inf, -math.inf])
def test_non_positive_or_non_finite_close_is_insufficient(bad: float | None) -> None:
    days = SESSIONS[-3:]
    closes = (_close(days[0], 100.0), _close(days[1], 99.0), _close(days[2], bad))

    got = _evaluate(_pool(), TARGET, SESSIONS, closes, KNOWN)

    assert got.stabilization_pattern == "insufficient_evidence"
    assert got.reason == "BENCHMARK_CLOSE_INVALID"


@pytest.mark.parametrize("late_clock", ["available_at", "first_seen_at", "recorded_at"])
def test_future_or_late_versions_are_never_used(late_clock: str) -> None:
    days = SESSIONS[-3:]
    clocks = {
        "available_at": (KNOWN + timedelta(seconds=1),) * 3,
        "first_seen_at": (
            KNOWN - timedelta(hours=1),
            KNOWN + timedelta(seconds=1),
            KNOWN + timedelta(seconds=2),
        ),
        "recorded_at": (
            KNOWN - timedelta(hours=1),
            KNOWN - timedelta(hours=1),
            KNOWN + timedelta(seconds=1),
        ),
    }
    available_at, first_seen_at, recorded_at = clocks[late_clock]
    closes = (
        _close(days[0], 100.0),
        _close(
            days[1],
            99.0,
            available_at=available_at,
            first_seen_at=first_seen_at,
            recorded_at=recorded_at,
        ),
        _close(days[2], 99.0),
    )

    got = _evaluate(_pool(), TARGET, SESSIONS, closes, KNOWN)

    assert got.stabilization_pattern == "insufficient_evidence"
    assert got.reason == "BENCHMARK_CLOSE_NOT_KNOWN"
    assert all(item.recorded_at <= KNOWN for item in got.evidence)


def test_late_revision_cannot_rewrite_the_fixed_eighteen_hundred_result() -> None:
    late_revision = _close(
        TARGET,
        97.0,
        version="csi300-close-v2",
        available_at=KNOWN + timedelta(seconds=1),
        first_seen_at=KNOWN + timedelta(seconds=2),
        recorded_at=KNOWN + timedelta(seconds=3),
    )

    got = _evaluate(_pool(), TARGET, SESSIONS, _pattern_closes() + (late_revision,), KNOWN)

    assert got.stabilization_pattern == "matched"
    assert got.close_version == VERSION
    assert tuple(item.close for item in got.evidence) == (100.0, 99.0, 99.0)


def test_same_benchmark_and_close_version_are_required() -> None:
    days = SESSIONS[-3:]
    mixed = (_close(days[0], 100.0), _close(days[1], 99.0, version="v2"), _close(days[2], 99.0))
    got = _evaluate(_pool(), TARGET, SESSIONS, mixed, KNOWN)
    assert got.stabilization_pattern == "insufficient_evidence"
    assert got.reason == "BENCHMARK_CLOSE_VERSION_MISMATCH"

    mixed_benchmark = (
        _close(days[0], 100.0),
        _close(days[1], 99.0, benchmark_id="000905.SH"),
        _close(days[2], 99.0),
    )
    got = _evaluate(_pool(), TARGET, SESSIONS, mixed_benchmark, KNOWN)
    assert got.stabilization_pattern == "insufficient_evidence"
    assert got.reason == "BENCHMARK_ID_MISMATCH"


def test_conflicting_duplicate_close_is_rejected() -> None:
    closes = _pattern_closes()
    with pytest.raises(EtfActivityError, match="BENCHMARK_CLOSE_DUPLICATE_CONFLICT"):
        _evaluate(_pool(), TARGET, SESSIONS, closes + (_close(SESSIONS[-2], 98.0),), KNOWN)


def test_invalid_session_sequence_is_rejected() -> None:
    with pytest.raises(EtfActivityError, match="COMPARABLE_SESSIONS_INVALID"):
        _evaluate(_pool(), TARGET, SESSIONS[-3:][::-1], _pattern_closes(), KNOWN)


def test_close_evaluation_requires_fixed_shanghai_eighteen_hundred_cutoff() -> None:
    with pytest.raises(EtfActivityError, match="KNOWN_AT_NOT_CAL04_CUTOFF"):
        _evaluate(_pool(), TARGET, SESSIONS, _pattern_closes(), KNOWN + timedelta(minutes=1))


def test_three_consistent_closes_for_another_index_cannot_satisfy_the_design() -> None:
    other = tuple(
        _close(day, value, benchmark_id="000905.SH")
        for day, value in zip(SESSIONS[-3:], (100.0, 99.0, 99.0), strict=True)
    )
    result = _evaluate(_pool(), TARGET, SESSIONS, other, KNOWN)
    assert result.stabilization_pattern == "insufficient_evidence"
    assert result.reason == "BENCHMARK_ID_MISMATCH"


def test_close_provenance_requires_aware_ordered_clocks() -> None:
    with pytest.raises(EtfActivityError, match="BENCHMARK_PRICE_PRECEDES_CLOSE"):
        _close(TARGET, 100.0, available_at=EARLY)

    with pytest.raises(EtfActivityError, match="BENCHMARK_CLOSE_CLOCK_NAIVE"):
        _close(SESSIONS[-1], 100.0, first_seen_at=datetime(2026, 2, 1))

    with pytest.raises(EtfActivityError, match="BENCHMARK_CLOSE_CLOCK_ORDER_INVALID"):
        _close(
            SESSIONS[-1],
            100.0,
            available_at=EARLY,
            first_seen_at=EARLY,
            recorded_at=EARLY - timedelta(seconds=1),
        )


def test_empty_close_identity_and_naive_cutoff_are_rejected() -> None:
    with pytest.raises(EtfActivityError, match="BENCHMARK_ID_MISSING"):
        _close(SESSIONS[-1], 100.0, benchmark_id=" ")

    with pytest.raises(EtfActivityError, match="BENCHMARK_CLOSE_VERSION_MISSING"):
        _close(SESSIONS[-1], 100.0, version=" ")

    with pytest.raises(EtfActivityError, match="KNOWN_AT_NAIVE"):
        _evaluate(_pool(), TARGET, SESSIONS, (), datetime(2026, 2, 21, 18))


def test_too_few_or_misaligned_sessions_do_not_produce_a_match() -> None:
    too_short = _evaluate(_pool(), TARGET, SESSIONS[-2:], _pattern_closes(), KNOWN)
    assert too_short.stabilization_pattern == "insufficient_evidence"
    assert too_short.reason == "TRADING_SESSIONS_INSUFFICIENT"

    with pytest.raises(EtfActivityError, match="COMPARABLE_SESSIONS_INVALID"):
        _evaluate(_pool(), TARGET, SESSIONS[:-1], _pattern_closes(), KNOWN)


def test_reported_session_close_cannot_override_registered_market_hours() -> None:
    a, b, target = _pattern_closes()
    early = KNOWN.replace(hour=9)
    forged = replace(
        target, closes_at=early, available_at=early, first_seen_at=early, recorded_at=early
    )
    result = _evaluate(_pool(), TARGET, SESSIONS, (a, b, forged), KNOWN)
    assert result.stabilization_pattern == "insufficient_evidence"
    assert result.reason == "BENCHMARK_CLOSE_TIME_MISMATCH"


def test_identical_duplicate_close_is_safe_to_collapse() -> None:
    closes = _pattern_closes()
    got = _evaluate(_pool(), TARGET, SESSIONS, closes + (closes[0],), KNOWN)

    assert got.stabilization_pattern == "matched"
    assert len(got.evidence) == 3
