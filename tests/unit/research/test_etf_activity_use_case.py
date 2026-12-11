"""CAL-04 Application use-case tests with in-memory readers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta

import pytest

from apps.research.application.etf_activity import ObserveEtfPoolActivity
from apps.research.domain.etf_activity import (
    ActivityConfig,
    EtfActivityError,
    MembershipEvidence,
    ShareObservation,
    TurnoverObservation,
)

SESSIONS = [date(2026, 1, 1) + timedelta(days=i) for i in range(23)]
TARGET = SESSIONS[-1]
KNOWN = datetime(2026, 3, 1, tzinfo=UTC)
EARLY = KNOWN - timedelta(days=30)


class Fake:
    """One in-memory object implementing every reader Protocol."""

    def __init__(self, ids: list[str], target_turnover: float, flat_shares: bool = False) -> None:
        self.ids = ids
        self.target_turnover = target_turnover
        self.flat_shares = flat_shares
        self.share_calls: list[tuple[date, date]] = []

    def read_membership(self, pool_id: str, known_at: datetime) -> Sequence[MembershipEvidence]:
        return [MembershipEvidence(e, date(2025, 12, 31), EARLY, "H", True, True) for e in self.ids]

    def read_sessions(self, through: date) -> Sequence[date]:
        return [s for s in SESSIONS if s <= through]

    def read_turnover(
        self, etf_ids: Sequence[str], start: date, end: date
    ) -> Sequence[TurnoverObservation]:
        return [
            TurnoverObservation(e, s, self.target_turnover if s == TARGET else 100.0, EARLY)
            for e in etf_ids
            for s in SESSIONS
            if start <= s <= end
        ]

    def read_shares(
        self, etf_ids: Sequence[str], start: date, end: date, known_at: datetime
    ) -> Sequence[ShareObservation]:
        self.share_calls.append((start, end))
        out = []
        for i, e in enumerate(etf_ids):
            bump = 0.0 if self.flat_shares else float(i + 1)
            out.append(ShareObservation(e, start, 1000.0, "shares", start, EARLY))
            out.append(ShareObservation(e, end, 1000.0 + bump, "shares", end, EARLY))
        return out

    def read_lagged_scale(
        self, etf_ids: Sequence[str], known_at: datetime
    ) -> Mapping[str, float | None]:
        return dict.fromkeys(etf_ids, 1.0)


def _uc(fake: Fake) -> ObserveEtfPoolActivity:
    return ObserveEtfPoolActivity(fake, fake, fake, fake, fake, ActivityConfig(version="t1"))


def test_report_is_complete_research_only_and_not_attributed() -> None:
    fake = Fake(["A", "B", "C"], 400.0)
    got = _uc(fake).execute("pool-1", TARGET, KNOWN)
    assert got.pool.status == "complete" and got.pool.activity == "extreme"
    assert got.pool.actor_attribution == "not_identifiable"
    assert got.must_not_use_for_decision is True
    assert got.share is not None and got.share.quality == "ok"
    assert got.config_version == "t1" and len(got.members) == 3
    assert fake.share_calls == [(SESSIONS[-2], TARGET)]


def test_unchanged_shares_surface_as_blocked_reason() -> None:
    got = _uc(Fake(["A", "B"], 100.0, flat_shares=True)).execute("p", TARGET, KNOWN)
    assert got.pool.activity == "normal"
    assert got.blocked_reasons == ("SHARES_LARGELY_UNCHANGED",)


def test_membership_not_yet_disclosed_is_blocked_not_guessed() -> None:
    got = _uc(Fake(["A"], 100.0)).execute("p", TARGET, EARLY - timedelta(days=1))
    assert got.blocked_reasons == ("POOL_MEMBERS_UNAVAILABLE",)
    assert got.pool.status == "unknown" and got.members == ()


def test_short_history_is_unknown_with_member_reason() -> None:
    fake = Fake(["A"], 100.0)
    fake.read_sessions = lambda through: SESSIONS[:5]  # type: ignore[method-assign]
    got = _uc(fake).execute("p", SESSIONS[4], KNOWN)
    assert got.members[0].reason == "BASELINE_INSUFFICIENT"
    assert got.pool.activity == "unknown"


def test_invalid_requests_raise() -> None:
    with pytest.raises(EtfActivityError):
        _uc(Fake(["A"], 1.0)).execute(" ", TARGET, KNOWN)
    with pytest.raises(EtfActivityError):
        _uc(Fake(["A"], 1.0)).execute("p", date(2030, 1, 1), KNOWN)
