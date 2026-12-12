"""Pure CAL-04 volume/price matching rules; market data access stays outside."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Final, Literal
from zoneinfo import ZoneInfo

from apps.research.domain.etf_activity import ACTOR_ATTRIBUTION, EtfActivityError, PoolActivity

StabilizationPattern = Literal["matched", "not_matched", "insufficient_evidence"]

_SHANGHAI: Final = ZoneInfo("Asia/Shanghai")
_CAL04_CUTOFF: Final = time(18, 0)


def _require_aware(value: datetime, code: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise EtfActivityError(code)


@dataclass(frozen=True, slots=True)
class BenchmarkCloseObservation:
    """One versioned daily close with market and system availability clocks."""

    benchmark_id: str
    close_version: str
    session_on: date
    close: float | None
    closes_at: datetime
    available_at: datetime
    first_seen_at: datetime
    recorded_at: datetime

    def __post_init__(self) -> None:
        """Validate identity and preserve a monotonic, timezone-aware PIT trail."""
        if not self.benchmark_id.strip():
            raise EtfActivityError("BENCHMARK_ID_MISSING")
        if not self.close_version.strip():
            raise EtfActivityError("BENCHMARK_CLOSE_VERSION_MISSING")
        for value in (self.closes_at, self.available_at, self.first_seen_at, self.recorded_at):
            _require_aware(value, "BENCHMARK_CLOSE_CLOCK_NAIVE")
        if not self.available_at <= self.first_seen_at <= self.recorded_at:
            raise EtfActivityError("BENCHMARK_CLOSE_CLOCK_ORDER_INVALID")
        if self.closes_at.astimezone(_SHANGHAI).date() != self.session_on:
            raise EtfActivityError("BENCHMARK_SESSION_MISMATCH")
        if self.available_at < self.closes_at:
            raise EtfActivityError("BENCHMARK_PRICE_PRECEDES_CLOSE")


@dataclass(frozen=True, slots=True)
class StabilizationAssessment:
    """Research-only result for the preregistered CAL-04 volume/price condition."""

    stabilization_pattern: StabilizationPattern
    reason: str | None
    benchmark_id: str | None = None
    close_version: str | None = None
    evidence: tuple[BenchmarkCloseObservation, ...] = ()
    actor_attribution: str = ACTOR_ATTRIBUTION
    must_not_use_for_decision: bool = True


def _insufficient(reason: str) -> StabilizationAssessment:
    return StabilizationAssessment("insufficient_evidence", reason)


def evaluate_stabilization_pattern(
    pool: PoolActivity,
    target_session: date,
    comparable_sessions: Sequence[date],
    closes: Sequence[BenchmarkCloseObservation] | None,
    known_at: datetime,
    *,
    expected_benchmark_id: str | None,
    expected_close_time: time | None,
) -> StabilizationAssessment:
    """Match only complete, elevated pools against three qualified adjacent closes.

    ``comparable_sessions`` must be the ascending, unique session list from one
    qualified exchange-calendar version. The final three entries ending on the target
    are the comparison window. All three closes must share one benchmark and close
    snapshot version, match the configured benchmark and be known by the 18:00 Shanghai
    cutoff. Missing and invalid prices remain insufficient evidence; contradictory
    duplicate rows and malformed session lists are rejected with stable error codes.
    """
    _require_aware(known_at, "KNOWN_AT_NAIVE")
    if not closes:
        return _insufficient("BENCHMARK_CLOSES_MISSING")
    if not expected_benchmark_id or not expected_benchmark_id.strip():
        return _insufficient("BENCHMARK_NOT_CONFIGURED")
    if expected_close_time is None or expected_close_time.tzinfo is not None:
        return _insufficient("BENCHMARK_CLOSE_TIME_NOT_CONFIGURED")
    if pool.status != "complete" or pool.activity == "unknown":
        return _insufficient("POOL_ACTIVITY_INCOMPLETE")
    if pool.ratio is None or not math.isfinite(pool.ratio) or pool.ratio < 0:
        return _insufficient("POOL_ACTIVITY_INVALID")

    local_cutoff = known_at.astimezone(_SHANGHAI)
    if (
        local_cutoff.date() != target_session
        or local_cutoff.time().replace(tzinfo=None) != _CAL04_CUTOFF
    ):
        raise EtfActivityError("KNOWN_AT_NOT_CAL04_CUTOFF")

    sessions = list(comparable_sessions)
    if (
        not sessions
        or sessions != sorted(set(sessions))
        or target_session not in sessions
        or sessions[-1] != target_session
    ):
        raise EtfActivityError("COMPARABLE_SESSIONS_INVALID")
    if len(sessions) < 3:
        return _insufficient("TRADING_SESSIONS_INSUFFICIENT")
    required_sessions = tuple(sessions[-3:])

    known_by_session: dict[date, BenchmarkCloseObservation] = {}
    late_sessions: set[date] = set()
    for observation in closes:
        if observation.session_on not in required_sessions:
            continue
        if any(
            clock > known_at
            for clock in (
                observation.available_at,
                observation.first_seen_at,
                observation.recorded_at,
            )
        ):
            late_sessions.add(observation.session_on)
            continue
        existing = known_by_session.get(observation.session_on)
        if existing is not None and existing != observation:
            raise EtfActivityError("BENCHMARK_CLOSE_DUPLICATE_CONFLICT")
        known_by_session[observation.session_on] = observation

    missing = tuple(session for session in required_sessions if session not in known_by_session)
    if missing:
        reason = (
            "BENCHMARK_CLOSE_NOT_KNOWN"
            if any(s in late_sessions for s in missing)
            else "BENCHMARK_CLOSE_GAP"
        )
        return _insufficient(reason)

    evidence = tuple(known_by_session[session] for session in required_sessions)
    if any(item.benchmark_id != expected_benchmark_id for item in evidence):
        return _insufficient("BENCHMARK_ID_MISMATCH")
    if any(item.closes_at.astimezone(_SHANGHAI).time() != expected_close_time for item in evidence):
        return _insufficient("BENCHMARK_CLOSE_TIME_MISMATCH")
    if len({item.close_version for item in evidence}) != 1:
        return _insufficient("BENCHMARK_CLOSE_VERSION_MISMATCH")
    if any(
        isinstance(item.close, bool)
        or not isinstance(item.close, (int, float))
        or not math.isfinite(item.close)
        or item.close <= 0
        for item in evidence
    ):
        return _insufficient("BENCHMARK_CLOSE_INVALID")

    prior, previous, target = (item.close for item in evidence)
    assert prior is not None and previous is not None and target is not None
    matches = pool.activity in ("elevated", "extreme") and previous < prior and target >= previous
    return StabilizationAssessment(
        stabilization_pattern="matched" if matches else "not_matched",
        reason=None,
        benchmark_id=evidence[0].benchmark_id,
        close_version=evidence[0].close_version,
        evidence=evidence,
    )
