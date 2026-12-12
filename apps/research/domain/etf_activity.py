"""Pure daily ETF abnormal-activity primitives (CAL-04); I/O and sources stay outside.

Inputs are exact, already-normalized versions. Missing inputs stay unknown and are
never filled with zero. Volume/turnover anomaly never identifies the actor, so every
pool result carries ``actor_attribution = "not_identifiable"``. Active-direction
values are estimated proxies, not net buying or redemption.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Final, Literal

MarketActivity = Literal["normal", "elevated", "extreme", "unknown"]
PoolStatus = Literal["complete", "partial", "unknown"]
ShareQuality = Literal["ok", "needs_review", "unknown"]

ACTOR_ATTRIBUTION: Final = "not_identifiable"


class EtfActivityError(ValueError):
    """Reject invalid evidence with a stable, boundary-mappable reason code."""

    def __init__(self, code: str) -> None:
        """Keep the rejection code without importing framework exceptions."""
        self.code = code
        super().__init__(code)


def _finite(value: float | None) -> bool:
    return value is not None and math.isfinite(value)


def _require_aware(value: datetime, code: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise EtfActivityError(code)


@dataclass(frozen=True, slots=True)
class ActivityConfig:
    """Versioned, preregistered thresholds; defaults follow CAL-EVENT-STUDY-V1 §13.5."""

    version: str
    baseline_sessions: int = 20
    elevated_ratio: float = 1.8
    extreme_ratio: float = 3.0
    min_valid_member_share: float = 0.9
    min_scale_coverage: float = 0.9
    share_unchanged_threshold: float = 0.7
    benchmark_id: str | None = None
    benchmark_close_time: time | None = None

    def __post_init__(self) -> None:
        """Reject unversioned, non-finite or inconsistent thresholds."""
        values = (
            self.elevated_ratio,
            self.extreme_ratio,
            self.min_valid_member_share,
            self.min_scale_coverage,
            self.share_unchanged_threshold,
        )
        if not self.version.strip():
            raise EtfActivityError("CONFIG_VERSION_MISSING")
        if type(self.baseline_sessions) is not int or self.baseline_sessions < 1:
            raise EtfActivityError("CONFIG_BASELINE_INVALID")
        if not all(math.isfinite(v) for v in values):
            raise EtfActivityError("CONFIG_NOT_FINITE")
        if not 1.0 < self.elevated_ratio < self.extreme_ratio:
            raise EtfActivityError("CONFIG_RATIO_ORDER_INVALID")
        if any(not 0.0 < v <= 1.0 for v in values[2:]):
            raise EtfActivityError("CONFIG_SHARE_THRESHOLD_INVALID")


@dataclass(frozen=True, slots=True)
class TurnoverObservation:
    """One exact full-day turnover version for one ETF and session."""

    etf_id: str
    session_on: date
    turnover: float | None
    available_at: datetime

    def __post_init__(self) -> None:
        """Require a timezone-aware availability clock."""
        _require_aware(self.available_at, "TURNOVER_CLOCK_NAIVE")


@dataclass(frozen=True, slots=True)
class MemberActivity:
    """Turnover multiple of one ETF against its strictly past comparable baseline."""

    etf_id: str
    target_turnover: float | None
    baseline_mean: float | None
    ratio: float | None
    activity: MarketActivity
    reason: str | None


def classify_ratio(ratio: float | None, config: ActivityConfig) -> MarketActivity:
    """Map a turnover multiple to normal/elevated/extreme; non-finite is unknown."""
    if ratio is None or not math.isfinite(ratio) or ratio < 0:
        return "unknown"
    if ratio >= config.extreme_ratio:
        return "extreme"
    if ratio >= config.elevated_ratio:
        return "elevated"
    return "normal"


def _usable(obs: TurnoverObservation | None, known_at: datetime) -> float | None:
    if obs is None or obs.available_at > known_at:
        return None
    if obs.turnover is None or not math.isfinite(obs.turnover) or obs.turnover <= 0:
        return None
    return obs.turnover


def member_activity(
    etf_id: str,
    target_session: date,
    observations: Sequence[TurnoverObservation],
    comparable_sessions: Sequence[date],
    known_at: datetime,
    config: ActivityConfig,
) -> MemberActivity:
    """Compare target-day turnover with the mean of the prior N comparable sessions.

    The baseline never includes the target day, never uses a version available after
    ``known_at`` and requires every baseline session to be valid; a halted, missing
    or non-positive day is unknown rather than zero.
    """
    _require_aware(known_at, "KNOWN_AT_NAIVE")
    sessions = list(comparable_sessions)
    if sessions != sorted(set(sessions)) or target_session not in sessions:
        raise EtfActivityError("COMPARABLE_SESSIONS_INVALID")
    by_session: dict[date, TurnoverObservation] = {}
    for obs in observations:
        if obs.etf_id != etf_id:
            continue
        if obs.session_on in by_session:
            raise EtfActivityError("TURNOVER_DUPLICATE_SESSION")
        by_session[obs.session_on] = obs

    def unknown(reason: str, target: float | None = None) -> MemberActivity:
        return MemberActivity(etf_id, target, None, None, "unknown", reason)

    target_obs = by_session.get(target_session)
    target = _usable(target_obs, known_at)
    if target is None:
        return unknown("TARGET_UNAVAILABLE")
    past = sessions[: sessions.index(target_session)]
    if len(past) < config.baseline_sessions:
        return unknown("BASELINE_INSUFFICIENT", target)
    window = past[-config.baseline_sessions :]
    values = [_usable(by_session.get(s), known_at) for s in window]
    if any(v is None for v in values):
        return unknown("BASELINE_INVALID", target)
    mean = math.fsum(v for v in values if v is not None) / len(values)
    ratio = target / mean
    return MemberActivity(etf_id, target, mean, ratio, classify_ratio(ratio, config), None)


@dataclass(frozen=True, slots=True)
class MembershipEvidence:
    """One formally disclosed holder record; eligibility starts at ``available_at``."""

    etf_id: str
    report_period_end: date
    available_at: datetime
    holder_entity_id: str
    covers_complete_report: bool
    required: bool

    def __post_init__(self) -> None:
        """Require an aware disclosure clock and an identified holder entity."""
        _require_aware(self.available_at, "MEMBERSHIP_CLOCK_NAIVE")
        if not self.holder_entity_id.strip():
            raise EtfActivityError("MEMBERSHIP_HOLDER_MISSING")


@dataclass(frozen=True, slots=True)
class MemberStanding:
    """Disclosed membership as known at a cutoff; current holding is never inferred."""

    etf_id: str
    first_available_at: datetime
    latest_report_period_end: date
    required: bool
    current_holding: Literal["unknown"] = "unknown"
    has_incomplete_disclosure: bool = False


def members_as_of(
    evidence: Sequence[MembershipEvidence], known_at: datetime
) -> tuple[MemberStanding, ...]:
    """Return members whose disclosure was available at ``known_at``.

    The report period end is not a market-known time, and absence from a later report
    is not treated as exit, so memberships are never expired here.
    """
    _require_aware(known_at, "KNOWN_AT_NAIVE")
    grouped: dict[str, list[MembershipEvidence]] = {}
    for item in evidence:
        if item.available_at <= known_at:
            grouped.setdefault(item.etf_id, []).append(item)
    return tuple(
        MemberStanding(
            etf_id=etf_id,
            first_available_at=min(i.available_at for i in items),
            latest_report_period_end=max(i.report_period_end for i in items),
            required=any(i.required for i in items),
            has_incomplete_disclosure=any(not i.covers_complete_report for i in items),
        )
        for etf_id, items in sorted(grouped.items())
    )


@dataclass(frozen=True, slots=True)
class LeaveOneOut:
    """Pool result recomputed without one ETF."""

    excluded_etf_id: str
    ratio: float | None
    activity: MarketActivity


@dataclass(frozen=True, slots=True)
class PoolActivity:
    """Pool-level observation with explicit denominator, coverage and sensitivity."""

    status: PoolStatus
    activity: MarketActivity
    ratio: float | None
    expected_members: int
    valid_members: int
    missing_required: tuple[str, ...]
    valid_member_share: float | None
    scale_coverage: float | None
    partial_subset_ratio: float | None
    max_member_contribution: float | None
    leave_one_out: tuple[LeaveOneOut, ...]
    single_member_driven: bool | None
    blocked_reasons: tuple[str, ...]
    actor_attribution: str = ACTOR_ATTRIBUTION


def _pool_ratio(members: Sequence[MemberActivity]) -> float | None:
    if not members:
        return None
    base = math.fsum(m.baseline_mean or 0.0 for m in members)
    if base <= 0:
        return None
    return math.fsum(m.target_turnover or 0.0 for m in members) / base


def evaluate_pool_activity(
    members: Sequence[MemberStanding],
    activities: Mapping[str, MemberActivity],
    lagged_scale: Mapping[str, float | None],
    config: ActivityConfig,
) -> PoolActivity:
    """Publish a complete pool judgement only when every coverage gate passes.

    The denominator is always the full predefined member list. Required members must
    all be valid, valid members and lagged-scale coverage must reach the preregistered
    minimum, and an unknown scale denominator leaves coverage unknown. Otherwise only
    a separately labelled partial subset ratio is returned and the pool activity is
    ``unknown``. ``lagged_scale`` must already be limited to values known beforehand.
    """
    expected = [m.etf_id for m in members]
    if not expected or len(set(expected)) != len(expected):
        raise EtfActivityError("POOL_MEMBERS_INVALID")
    valid = [activities[e] for e in expected if e in activities and activities[e].ratio is not None]
    valid_ids = {a.etf_id for a in valid}
    missing_required = tuple(m.etf_id for m in members if m.required and m.etf_id not in valid_ids)
    valid_share = len(valid) / len(expected)

    scales = [lagged_scale.get(e) for e in expected]
    coverage: float | None = None
    if all(_finite(s) and s is not None and s > 0 for s in scales):
        total = math.fsum(s for s in scales if s is not None)
        got = math.fsum(
            s for e, s in zip(expected, scales, strict=True) if s is not None and e in valid_ids
        )
        coverage = got / total

    reasons: list[str] = []
    # The observed member list cannot establish its own denominator.
    incomplete = any(member.has_incomplete_disclosure for member in members)
    if incomplete:
        reasons.append("MEMBERSHIP_DISCLOSURE_INCOMPLETE")
    if missing_required:
        reasons.append("REQUIRED_MEMBER_MISSING")
    if valid_share < config.min_valid_member_share:
        reasons.append("VALID_MEMBER_SHARE_BELOW_GATE")
    if coverage is None:
        reasons.append("SCALE_COVERAGE_UNKNOWN")
    elif coverage < config.min_scale_coverage:
        reasons.append("SCALE_COVERAGE_BELOW_GATE")

    subset_ratio = _pool_ratio(valid)
    if reasons:
        return PoolActivity(
            status="partial" if valid else "unknown",
            activity="unknown",
            ratio=None,
            expected_members=len(expected),
            valid_members=len(valid),
            missing_required=missing_required,
            valid_member_share=None if incomplete else valid_share,
            scale_coverage=None if incomplete else coverage,
            partial_subset_ratio=subset_ratio,
            max_member_contribution=None,
            leave_one_out=(),
            single_member_driven=None,
            blocked_reasons=tuple(reasons),
        )

    ratio = _pool_ratio(valid)
    activity = classify_ratio(ratio, config)
    total_target = math.fsum(a.target_turnover or 0.0 for a in valid)
    loo_items: list[LeaveOneOut] = []
    for a in valid:
        rest_ratio = _pool_ratio([b for b in valid if b.etf_id != a.etf_id])
        loo_items.append(LeaveOneOut(a.etf_id, rest_ratio, classify_ratio(rest_ratio, config)))
    loo = tuple(loo_items)
    return PoolActivity(
        status="complete",
        activity=activity,
        ratio=ratio,
        expected_members=len(expected),
        valid_members=len(valid),
        missing_required=(),
        valid_member_share=valid_share,
        scale_coverage=coverage,
        partial_subset_ratio=None,
        max_member_contribution=max((a.target_turnover or 0.0) / total_target for a in valid),
        leave_one_out=loo,
        single_member_driven=any(item.activity != activity for item in loo),
        blocked_reasons=(),
    )


@dataclass(frozen=True, slots=True)
class ShareObservation:
    """One ETF total-share reading with its unit and the date the source describes."""

    etf_id: str
    session_on: date
    shares: float | None
    unit: str
    source_as_of: date | None
    available_at: datetime

    def __post_init__(self) -> None:
        """Require an aware availability clock."""
        _require_aware(self.available_at, "SHARE_CLOCK_NAIVE")


@dataclass(frozen=True, slots=True)
class ShareAssessment:
    """Pool share-data quality; flow estimates are allowed only when quality is ok."""

    quality: ShareQuality
    unchanged_fraction: float | None
    valid_pairs: int
    expected_members: int
    share_change: Mapping[str, float]
    reasons: tuple[str, ...]


def assess_share_quality(
    expected_members: Sequence[str],
    previous: Mapping[str, ShareObservation],
    current: Mapping[str, ShareObservation],
    known_at: datetime,
    config: ActivityConfig,
) -> ShareAssessment:
    """Judge whether share changes are usable between two consecutive sessions.

    A pair is invalid when either side is missing, late, non-positive, in a different
    unit, or when the source as-of date differs from its session. A large unchanged
    fraction is a source/date/unit review trigger, not a zero-redemption finding, and
    suppresses every share-change estimate.
    """
    _require_aware(known_at, "KNOWN_AT_NAIVE")
    if not expected_members:
        raise EtfActivityError("POOL_MEMBERS_INVALID")
    deltas: dict[str, float] = {}
    unchanged = 0
    for etf_id in expected_members:
        a, b = previous.get(etf_id), current.get(etf_id)
        if a is None or b is None or a.available_at > known_at or b.available_at > known_at:
            continue
        if a.unit != b.unit or not a.unit.strip():
            continue
        if a.source_as_of != a.session_on or b.source_as_of != b.session_on:
            continue
        if not (_finite(a.shares) and _finite(b.shares)):
            continue
        if a.shares is None or b.shares is None or a.shares <= 0 or b.shares <= 0:
            continue
        deltas[etf_id] = b.shares - a.shares
        unchanged += a.shares == b.shares
    expected = len(expected_members)
    if len(deltas) / expected < config.min_valid_member_share:
        return ShareAssessment(
            "unknown", None, len(deltas), expected, {}, ("SHARE_PAIRS_BELOW_GATE",)
        )
    fraction = unchanged / len(deltas)
    if fraction >= config.share_unchanged_threshold:
        return ShareAssessment(
            "needs_review", fraction, len(deltas), expected, {}, ("SHARES_LARGELY_UNCHANGED",)
        )
    return ShareAssessment("ok", fraction, len(deltas), expected, dict(deltas), ())


def active_buy_imbalance(outer_volume: float | None, inner_volume: float | None) -> float | None:
    """Return (outer - inner) / (outer + inner) from one source, else unknown.

    Missing, non-finite or negative inputs and a non-positive denominator are unknown.
    The value is a direction proxy and never actual net buying or redemption.
    """
    if not (_finite(outer_volume) and _finite(inner_volume)):
        return None
    if outer_volume is None or inner_volume is None or outer_volume < 0 or inner_volume < 0:
        return None
    total = outer_volume + inner_volume
    if total <= 0:
        return None
    return (outer_volume - inner_volume) / total


def estimated_active_buy_amount(imbalance: float | None, turnover: float | None) -> float | None:
    """Return the amount proxy ``imbalance * turnover``; unknown on invalid inputs."""
    if not (_finite(imbalance) and _finite(turnover)):
        return None
    if imbalance is None or turnover is None or turnover < 0 or abs(imbalance) > 1:
        return None
    return imbalance * turnover
