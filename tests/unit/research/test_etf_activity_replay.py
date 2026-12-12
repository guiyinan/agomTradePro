"""Synthetic end-to-end replay of the CAL-04 observation and paired forecast."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta

import pytest

from apps.research.application.etf_activity import ObserveEtfPoolActivity
from apps.research.domain.etf_activity import (
    ActivityConfig,
    MembershipEvidence,
    ShareObservation,
    TurnoverObservation,
)
from apps.research.domain.etf_activity_evaluation import (
    EtfActivityEvaluationFold,
    EtfActivityEvaluationPolicy,
    EtfActivityEvaluationSample,
    EtfActivitySeries,
    evaluate_etf_activity_fold,
)
from apps.research.domain.etf_stabilization import BenchmarkCloseObservation
from apps.research.domain.institutional_event_study import (
    LabelInterval,
    PriceVersion,
    Session,
    StudyClock,
    build_squared_return_label,
)

SERIES = EtfActivitySeries("synthetic-v1", "000300.SH", "index-snapshot")
_START = date(2023, 1, 2)
_DAYS = tuple(
    day for offset in range(140) if (day := _START + timedelta(days=offset)).weekday() < 5
)
_SESSIONS = tuple(Session(day, datetime.combine(day, time(7), UTC)) for day in _DAYS)
_CLOCK = StudyClock("Asia/Shanghai", time(18), (1, 3, 5))
_PRICES = tuple(
    PriceVersion(
        s.session_on,
        100.0 if i % 3 == 0 else 95.0,
        f"close-{i}",
        s.closes_at,
        s.closes_at,
        s.closes_at,
    )
    for i, s in enumerate(_SESSIONS)
)


class _Replay:
    """Every third session has high turnover and a flat close after a decline."""

    def read_sessions(self, through: date) -> Sequence[date]:
        return [d for d in _DAYS if d <= through]

    def read_membership(self, pool_id: str, known_at: datetime) -> Sequence[MembershipEvidence]:
        return [
            MembershipEvidence("fund", date(2021, 12, 31), _SESSIONS[0].closes_at, "H", True, True)
        ]

    def read_turnover(
        self, etf_ids: Sequence[str], start: date, end: date
    ) -> Sequence[TurnoverObservation]:
        return [
            TurnoverObservation("fund", s.session_on, 500.0 if i % 3 == 2 else 100.0, s.closes_at)
            for i, s in enumerate(_SESSIONS)
            if start <= s.session_on <= end
        ]

    def read_lagged_scale(self, etf_ids: Sequence[str], known_at: datetime) -> dict[str, float]:
        return {"fund": 1.0}

    def read_shares(
        self, etf_ids: Sequence[str], start: date, end: date, known_at: datetime
    ) -> Sequence[ShareObservation]:
        return ()


def _cutoff(index: int) -> datetime:
    return _SESSIONS[index].closes_at + timedelta(hours=3)


def _sample(
    index: int, observe: ObserveEtfPoolActivity, horizon: int
) -> EtfActivityEvaluationSample:
    cutoff = _cutoff(index)
    closes = tuple(
        BenchmarkCloseObservation(
            benchmark_id="000300.SH",
            close_version="index-snapshot",
            session_on=p.session_on,
            close=p.price,
            closes_at=p.available_at,
            available_at=p.available_at,
            first_seen_at=p.first_seen_at,
            recorded_at=p.recorded_at,
        )
        for p in _PRICES[index - 2 : index + 1]
    )
    report = observe.execute("synthetic", _DAYS[index], cutoff, benchmark_closes=closes)
    if index == 89:
        assert report.pool.activity == "elevated"
        assert report.stabilization.stabilization_pattern == "matched"
        assert report.must_not_use_for_decision
        assert report.pool.actor_attribution == "not_identifiable"
    label = build_squared_return_label(
        sessions=_SESSIONS,
        calendar_version="sessions-v1",
        prices=_PRICES,
        prediction_cutoff=report.known_at,
        label_known_at=_cutoff(index + horizon),
        horizon=horizon,
        clock=_CLOCK,
        knowledge_mode="system_known",
    )
    close = _SESSIONS[index].closes_at
    return EtfActivityEvaluationSample(
        series=SERIES,
        sample_id=f"replay-{index}",
        pool_id=report.pool_id,
        pool_version="members-v1",
        session_index=index,
        prediction_cutoff=report.known_at,
        pool_activity=report.pool,
        pool_observed_through=close,
        pool_available_at=close,
        pool_first_seen_at=close,
        pool_recorded_at=close,
        label=label,
    )


@pytest.mark.parametrize(("horizon", "moves"), [(1, 1), (3, 2), (5, 4)])
def test_paired_loss_uses_only_historical_labels_and_complete_turnover(
    horizon: int, moves: int
) -> None:
    source = _Replay()
    observe = ObserveEtfPoolActivity(
        source,
        source,
        source,
        source,
        source,
        ActivityConfig("synthetic-v1", benchmark_id="000300.SH", benchmark_close_time=time(15)),
    )
    result = evaluate_etf_activity_fold(
        tuple(_sample(index, observe, horizon) for index in range(20, 80)),
        (_sample(89, observe, horizon),),
        fold=EtfActivityEvaluationFold(
            fold_id="synthetic-1",
            series=SERIES,
            training_origins=tuple(range(20, 80)),
            sessions=_SESSIONS,
            price_version_ids=tuple(p.version_id for p in _PRICES),
            pool_id="synthetic",
            pool_version="members-v1",
            calendar_version="sessions-v1",
            horizon=horizon,
            validation_origins=LabelInterval("sessions-v1", 89, 90),
            validation_start_cutoff=_cutoff(89),
            evaluation_cutoff=_cutoff(89 + horizon),
        ),
        policy=EtfActivityEvaluationPolicy(version="synthetic-v1"),
    )
    # One of every three forward returns is zero. All 20 elevated days precede a rebound.
    rv = math.log(100.0 / 95.0) ** 2
    assert result.training_sample_count == 60
    assert result.paired_sample_count == 1
    assert result.paired_samples[0].global_prediction == pytest.approx(2 * horizon * rv / 3)
    assert result.paired_samples[0].group_prediction == pytest.approx(moves * rv)
    assert result.mean_group_loss == pytest.approx(0)
    assert result.mean_improvement == pytest.approx(((moves - 2 * horizon / 3) * rv) ** 2)
