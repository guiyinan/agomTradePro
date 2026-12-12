"""CAL-04 read-only use case: observe one ETF pool's daily abnormal activity.

Storage and sources are reached only through the Protocols below; this module has no
ORM, network or clock access. Results are research references and are always marked
``must_not_use_for_decision``; they never identify the trading actor.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol

from apps.research.domain.etf_activity import (
    ActivityConfig,
    EtfActivityError,
    MemberActivity,
    MembershipEvidence,
    PoolActivity,
    ShareAssessment,
    ShareObservation,
    TurnoverObservation,
    assess_share_quality,
    evaluate_pool_activity,
    member_activity,
    members_as_of,
)
from apps.research.domain.etf_stabilization import (
    BenchmarkCloseObservation,
    StabilizationAssessment,
    evaluate_stabilization_pattern,
)


def _missing_stabilization() -> StabilizationAssessment:
    """Supply the backward-compatible result when callers provide no close input."""
    return StabilizationAssessment("insufficient_evidence", "BENCHMARK_CLOSES_MISSING")


class MembershipReader(Protocol):
    """Read formally disclosed pool membership evidence."""

    def read_membership(self, pool_id: str, known_at: datetime) -> Sequence[MembershipEvidence]:
        """Return disclosures knowable at ``known_at``; the use case re-checks the clock."""
        ...


class SessionReader(Protocol):
    """Read the exact comparable-session list of one exchange calendar version."""

    def read_sessions(self, through: date) -> Sequence[date]:
        """Return ascending unique sessions up to and including ``through``."""
        ...


class TurnoverReader(Protocol):
    """Read exact full-day turnover versions."""

    def read_turnover(
        self, etf_ids: Sequence[str], start: date, end: date
    ) -> Sequence[TurnoverObservation]:
        """Return versions for the closed session range; filtering is the caller's."""
        ...


class ShareReader(Protocol):
    """Read exact ETF total-share versions."""

    def read_shares(
        self, etf_ids: Sequence[str], start: date, end: date, known_at: datetime
    ) -> Sequence[ShareObservation]:
        """Return, per ETF and session, the latest version available at ``known_at``."""
        ...


class ScaleReader(Protocol):
    """Read pre-known (lagged) ETF scale for weights and coverage."""

    def read_lagged_scale(
        self, etf_ids: Sequence[str], known_at: datetime
    ) -> Mapping[str, float | None]:
        """Return scale known at ``known_at``; unknown scale is ``None``."""
        ...


@dataclass(frozen=True, slots=True)
class EtfPoolActivityReport:
    """Published pool observation with its research-only decision boundary."""

    pool_id: str
    target_session: date
    known_at: datetime
    config_version: str
    pool: PoolActivity
    members: tuple[MemberActivity, ...]
    share: ShareAssessment | None
    blocked_reasons: tuple[str, ...]
    must_not_use_for_decision: bool = True
    stabilization: StabilizationAssessment = field(default_factory=_missing_stabilization)


@dataclass(frozen=True, slots=True)
class ObserveEtfPoolActivity:
    """Compose Domain rules over injected readers for one pool and session."""

    memberships: MembershipReader
    sessions: SessionReader
    turnover: TurnoverReader
    shares: ShareReader
    scale: ScaleReader
    config: ActivityConfig

    def execute(
        self,
        pool_id: str,
        target_session: date,
        known_at: datetime,
        benchmark_closes: Sequence[BenchmarkCloseObservation] | None = None,
    ) -> EtfPoolActivityReport:
        """Observe the pool at ``known_at``; unavailable inputs stay unknown.

        Optional benchmark closes enable the CAL-04 stabilization assessment without
        adding a source dependency. Existing three-argument calls remain valid. Raises
        ``EtfActivityError`` for an empty pool-id or when the target is not a
        comparable session.
        """
        if not pool_id.strip():
            raise EtfActivityError("POOL_ID_MISSING")
        standings = members_as_of(self.memberships.read_membership(pool_id, known_at), known_at)
        if not standings:
            return self._blocked(pool_id, target_session, known_at, "POOL_MEMBERS_UNAVAILABLE")
        sessions = list(self.sessions.read_sessions(target_session))
        if target_session not in sessions:
            raise EtfActivityError("COMPARABLE_SESSIONS_INVALID")
        etf_ids = [m.etf_id for m in standings]
        window = sessions[-(self.config.baseline_sessions + 1) :]
        observations = self.turnover.read_turnover(etf_ids, window[0], target_session)
        activities = {
            etf_id: member_activity(
                etf_id, target_session, observations, sessions, known_at, self.config
            )
            for etf_id in etf_ids
        }
        scale = self.scale.read_lagged_scale(etf_ids, known_at)
        pool = evaluate_pool_activity(standings, activities, scale, self.config)
        share = self._share(etf_ids, sessions, target_session, known_at)
        reasons = pool.blocked_reasons + (share.reasons if share else ())
        stabilization = evaluate_stabilization_pattern(
            pool,
            target_session,
            sessions,
            benchmark_closes,
            known_at,
            expected_benchmark_id=self.config.benchmark_id,
            expected_close_time=self.config.benchmark_close_time,
        )
        return EtfPoolActivityReport(
            pool_id=pool_id,
            target_session=target_session,
            known_at=known_at,
            config_version=self.config.version,
            pool=pool,
            members=tuple(activities[e] for e in etf_ids),
            share=share,
            blocked_reasons=reasons,
            stabilization=stabilization,
        )

    def _share(
        self, etf_ids: Sequence[str], sessions: Sequence[date], target: date, known_at: datetime
    ) -> ShareAssessment | None:
        index = sessions.index(target)
        if index == 0:
            return None
        previous = sessions[index - 1]
        rows = self.shares.read_shares(etf_ids, previous, target, known_at)
        prev = {r.etf_id: r for r in rows if r.session_on == previous}
        cur = {r.etf_id: r for r in rows if r.session_on == target}
        return assess_share_quality(etf_ids, prev, cur, known_at, self.config)

    def _blocked(
        self, pool_id: str, target: date, known_at: datetime, reason: str
    ) -> EtfPoolActivityReport:
        pool = PoolActivity(
            status="unknown",
            activity="unknown",
            ratio=None,
            expected_members=0,
            valid_members=0,
            missing_required=(),
            valid_member_share=None,
            scale_coverage=None,
            partial_subset_ratio=None,
            max_member_contribution=None,
            leave_one_out=(),
            single_member_driven=None,
            blocked_reasons=(reason,),
        )
        return EtfPoolActivityReport(
            pool_id,
            target,
            known_at,
            self.config.version,
            pool,
            (),
            None,
            (reason,),
            stabilization=StabilizationAssessment(
                "insufficient_evidence", "POOL_ACTIVITY_INCOMPLETE"
            ),
        )
