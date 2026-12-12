from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from apps.research.domain.etf_activity import MarketActivity, PoolActivity, PoolStatus
from apps.research.domain.etf_activity_evaluation import (
    EtfActivityEvaluationError,
    EtfActivityEvaluationFold,
    EtfActivityEvaluationPolicy,
    EtfActivityEvaluationSample,
    EtfActivitySeries,
    evaluate_etf_activity_fold,
)
from apps.research.domain.institutional_event_study import (
    LabelInterval,
    Session,
    SquaredReturnLabel,
)

SERIES = EtfActivitySeries("t1", "000300.SH", "closes-v1")
BASE = datetime(2026, 1, 1, 10, tzinfo=UTC)
CALENDAR_VERSION = "calendar-v1"
POOL_ID = "hs300-etfs"
POOL_VERSION = "pool-v1"


def moment(index: int, hour: int = 10) -> datetime:
    return BASE + timedelta(days=index, hours=hour - 10)


def pool(activity: MarketActivity = "normal", status: PoolStatus = "complete") -> PoolActivity:
    return PoolActivity(
        status=status,
        activity=activity,
        ratio=1.0 if activity == "normal" else 2.0,
        expected_members=1,
        valid_members=1 if status == "complete" else 0,
        missing_required=(),
        valid_member_share=1.0 if status == "complete" else 0.0,
        scale_coverage=1.0 if status == "complete" else None,
        partial_subset_ratio=None,
        max_member_contribution=1.0 if status == "complete" else None,
        leave_one_out=(),
        single_member_driven=False if status == "complete" else None,
        blocked_reasons=() if status == "complete" else ("POOL_INCOMPLETE",),
    )


def sample(
    index: int,
    value: float,
    activity: MarketActivity = "normal",
    *,
    pool_id: str = POOL_ID,
    pool_version: str = POOL_VERSION,
    status: PoolStatus = "complete",
    available_at: datetime | None = None,
    usable_at: datetime | None = None,
    prediction_cutoff: datetime | None = None,
    origin_index: int | None = None,
) -> EtfActivityEvaluationSample:
    prediction = prediction_cutoff or moment(index)
    available = available_at or prediction
    return EtfActivityEvaluationSample(
        series=SERIES,
        sample_id=f"sample-{index}",
        pool_id=pool_id,
        pool_version=pool_version,
        session_index=index,
        prediction_cutoff=prediction,
        pool_activity=pool(activity, status),
        pool_observed_through=prediction - timedelta(minutes=5),
        pool_available_at=available,
        pool_first_seen_at=available,
        pool_recorded_at=available,
        label=SquaredReturnLabel(
            value=value,
            prediction_cutoff=prediction,
            origin_index=index if origin_index is None else origin_index,
            interval=LabelInterval(CALENDAR_VERSION, index + 1, index + 2),
            usable_at=usable_at or moment(index + 2),
            source_versions=(f"price-{index}", f"price-{index + 1}"),
            knowledge_mode="system_known",
        ),
    )


def fold(
    *,
    horizon: int = 1,
    validation_stop: int = 102,
    evaluation_cutoff: datetime | None = None,
) -> EtfActivityEvaluationFold:
    return EtfActivityEvaluationFold(
        fold_id="fold-1",
        series=SERIES,
        training_origins=tuple(range(100)),
        price_version_ids=tuple(f"price-{i}" for i in range(110)),
        sessions=tuple(Session(moment(i).date(), moment(i, 7)) for i in range(110)),
        pool_id=POOL_ID,
        pool_version=POOL_VERSION,
        calendar_version=CALENDAR_VERSION,
        horizon=horizon,
        validation_origins=LabelInterval(CALENDAR_VERSION, 100, validation_stop),
        validation_start_cutoff=moment(100),
        evaluation_cutoff=evaluation_cutoff or moment(110),
    )


def training_rows(horizon: int = 1) -> tuple[EtfActivityEvaluationSample, ...]:
    rows: list[EtfActivityEvaluationSample] = []
    for index in range(40):
        activity = "normal" if index < 20 else "elevated"
        value = 1.0 if activity == "normal" else 3.0
        row = sample(index, value, activity)
        rows.append(
            replace(
                row,
                label=replace(
                    row.label,
                    interval=LabelInterval(CALENDAR_VERSION, index + 1, index + horizon + 1),
                    usable_at=moment(index + horizon + 1),
                ),
            )
        )
    return tuple(rows)


def test_fold_pairs_independent_losses_using_versioned_default_thresholds() -> None:
    training = training_rows()
    validation = (sample(100, 4.0, "extreme"), sample(101, 2.0, "normal"))

    result = evaluate_etf_activity_fold(
        training,
        validation,
        fold=fold(),
        policy=EtfActivityEvaluationPolicy(version="CAL04-SSE300-20261212-V1"),
    )

    assert result.training_sample_count == 40
    assert result.training_group_counts == (("normal", 20), ("elevated_or_extreme", 20))
    assert result.paired_sample_count == 2
    assert result.validation_gap_count == 0
    assert result.mean_global_loss == pytest.approx(2.0)
    assert result.mean_group_loss == pytest.approx(1.0)
    assert result.mean_improvement == pytest.approx(1.0)
    assert result.paired_samples[0].global_prediction == pytest.approx(2.0)
    assert result.paired_samples[0].group_prediction == pytest.approx(3.0)
    assert result.paired_samples[0].improvement == pytest.approx(3.0)


def test_training_rows_are_cut_off_and_purged_by_full_session_gap() -> None:
    base = training_rows()
    boundary_kept = sample(94, 1.0, "normal")
    boundary_purged = sample(95, 1.0, "normal")
    late_label = sample(90, 1.0, "normal", usable_at=moment(101))

    result = evaluate_etf_activity_fold(
        base + (boundary_kept, boundary_purged, late_label),
        (sample(100, 1.0, "normal"),),
        fold=fold(),
        policy=EtfActivityEvaluationPolicy(version="cal04-v1"),
    )

    reasons = {item.sample_id: item.reason for item in result.rejections}
    assert result.training_sample_count == 41
    assert "TRAINING_PURGE_GAP" in reasons["sample-95"]
    assert "TRAINING_LABEL_NOT_MATURE_AT_CUTOFF" in reasons["sample-90"]
    assert "sample-94" not in reasons


def test_validation_label_maturity_uses_evaluation_cutoff_not_training_cutoff() -> None:
    validation = sample(100, 4.0, "elevated", usable_at=moment(105))
    result = evaluate_etf_activity_fold(
        training_rows(),
        (validation,),
        fold=fold(validation_stop=101, evaluation_cutoff=moment(106)),
        policy=EtfActivityEvaluationPolicy(version="cal04-v1"),
    )

    assert result.paired_sample_count == 1
    assert result.validation_gap_count == 0

    immature = evaluate_etf_activity_fold(
        training_rows(),
        (validation,),
        fold=fold(validation_stop=101, evaluation_cutoff=moment(104)),
        policy=EtfActivityEvaluationPolicy(version="cal04-v1"),
    )
    assert immature.paired_sample_count == 0
    assert immature.validation_gap_count == 1
    assert immature.rejections[-1].reason == "VALIDATION_LABEL_UNMATURED"
    assert immature.mean_improvement is None


def test_incomplete_pool_and_insufficient_group_training_are_reported_as_gaps() -> None:
    validation = (
        sample(100, 2.0, "normal", status="partial"),
        sample(101, 4.0, "elevated"),
    )
    training = training_rows()[:25]
    result = evaluate_etf_activity_fold(
        training,
        validation,
        fold=fold(validation_stop=102),
        policy=EtfActivityEvaluationPolicy(
            version="cal04-v2", minimum_same_group_training_samples=20
        ),
    )

    reasons = {item.sample_id: item.reason for item in result.rejections}
    assert result.paired_sample_count == 0
    assert result.validation_gap_count == 2
    assert reasons["sample-100"] == "POOL_NOT_COMPLETE"
    assert reasons["sample-101"] == "SAME_GROUP_TRAINING_INSUFFICIENT"


def test_fold_rejects_mixed_identity_and_split_time_anomalies() -> None:
    row = sample(0, 1.0)
    valid = sample(100, 4.0)
    plan = fold()
    cases = (
        ((replace(row, pool_version="other"),), (valid,), plan, "POOL_VERSION_MISMATCH"),
        (
            (replace(row, label=replace(row.label, origin_index=9)),),
            (valid,),
            plan,
            "LABEL_ORIGIN_MISMATCH",
        ),
        ((row,), (sample(99, 4.0),), plan, "VALIDATION_ORIGIN_OUTSIDE_SEGMENT"),
        (
            (row,),
            (valid,),
            replace(plan, validation_start_cutoff=moment(99)),
            "FOLD_CUTOFF_INVALID",
        ),
        ((row, row), (), plan, "SAMPLE_ID_DUPLICATE"),
        ((row,), (replace(row, sample_id="alias"),), plan, "SESSION_INDEX_DUPLICATE"),
        ((valid,), (), plan, "TRAINING_CROSSES_VALIDATION_BOUNDARY"),
        ((row,), (valid,), replace(plan, training_origins=(3, 1)), "TRAINING_PLAN_INVALID"),
        ((row,), (valid,), replace(plan, calendar_version="other"), "CALENDAR_VERSION_MISMATCH"),
    )
    for training, validation, active_fold, code in cases:
        with pytest.raises(EtfActivityEvaluationError, match=code):
            evaluate_etf_activity_fold(
                training,
                validation,
                fold=active_fold,
                policy=EtfActivityEvaluationPolicy(version="cal04-v1"),
            )


def test_fold_rejects_point_in_time_leak_and_naive_clock() -> None:
    leaked = replace(
        training_rows()[0],
        pool_available_at=moment(101),
        pool_first_seen_at=moment(101),
        pool_recorded_at=moment(101),
    )
    naive_validation = replace(
        sample(100, 4.0),
        pool_recorded_at=datetime(2026, 1, 5, 10),
    )
    recorded_after_prediction = replace(
        sample(100, 4.0),
        pool_recorded_at=moment(100) + timedelta(seconds=1),
    )

    for training, validation, code in (
        (
            (leaked,) + training_rows()[1:],
            (sample(100, 4.0),),
            "POOL_ACTIVITY_NOT_KNOWN_AT_PREDICTION",
        ),
        (training_rows(), (naive_validation,), "TIMEZONE_REQUIRED"),
        (
            training_rows(),
            (recorded_after_prediction,),
            "POOL_ACTIVITY_NOT_KNOWN_AT_PREDICTION",
        ),
    ):
        with pytest.raises(EtfActivityEvaluationError, match=code):
            evaluate_etf_activity_fold(
                training,
                validation,
                fold=fold(),
                policy=EtfActivityEvaluationPolicy(version="cal04-v1"),
            )


def test_validation_pool_version_and_horizon_are_bound_to_fold() -> None:
    wrong_pool = sample(100, 4.0, pool_id="other")
    wrong_horizon = replace(
        sample(100, 4.0),
        label=replace(
            sample(100, 4.0).label,
            interval=LabelInterval(CALENDAR_VERSION, 101, 104),
        ),
    )

    for validation, code in (
        ((wrong_pool,), "POOL_ID_MISMATCH"),
        ((wrong_horizon,), "LABEL_HORIZON_MISMATCH"),
    ):
        with pytest.raises(EtfActivityEvaluationError, match=code):
            evaluate_etf_activity_fold(
                training_rows(),
                validation,
                fold=fold(),
                policy=EtfActivityEvaluationPolicy(version="cal04-v1"),
            )


def test_missing_validation_origins_are_counted_as_gaps() -> None:
    result = evaluate_etf_activity_fold(
        training_rows(),
        (sample(100, 2.0, "normal"),),
        fold=fold(validation_stop=102),
        policy=EtfActivityEvaluationPolicy(version="cal04-v1"),
    )

    assert result.validation_candidate_count == 1
    assert result.paired_sample_count == 1
    assert result.validation_gap_count == 1
    assert len(result.validation_gaps) == 1
    assert result.validation_gaps[0].session_index == 101
    assert result.validation_gaps[0].sample_id is None
    assert result.validation_gaps[0].reason == "VALIDATION_SAMPLE_MISSING"


def test_fold_rejects_mixed_benchmarks_and_out_of_plan_training() -> None:
    row = sample(40, 4.0)
    other = replace(row, series=replace(SERIES, benchmark_id="other"))
    policy = EtfActivityEvaluationPolicy(version="v1")
    with pytest.raises(EtfActivityEvaluationError, match="SERIES_MISMATCH"):
        evaluate_etf_activity_fold((other,), (), fold=fold(), policy=policy)
    plan = replace(fold(), training_origins=tuple(range(40)))
    with pytest.raises(EtfActivityEvaluationError, match="TRAINING_ORIGIN_OUTSIDE_PLAN"):
        evaluate_etf_activity_fold((row,), (), fold=plan, policy=policy)
    observed = evaluate_etf_activity_fold((row,), (), fold=fold(), policy=policy)
    assert len(observed.missing_training_origins) == 99
    assert observed.validation_gap_count == 2
    assert observed.mean_improvement is None


def test_prediction_clock_mode_and_price_provenance_are_mandatory() -> None:
    row = sample(30, 1.0)
    for bad, reason in (
        (
            replace(row, label=replace(row.label, knowledge_mode="market_available")),
            "KNOWLEDGE_MODE_MISMATCH",
        ),
        (
            replace(row, label=replace(row.label, source_versions=("only-one",))),
            "LABEL_SOURCE_VERSION_REQUIRED",
        ),
        (sample(30, 1.0, prediction_cutoff=moment(30, 11)), "PREDICTION_CUTOFF_INVALID"),
        (replace(row, pool_observed_through=moment(29)), "POOL_SESSION_MISMATCH"),
    ):
        with pytest.raises(EtfActivityEvaluationError, match=reason):
            evaluate_etf_activity_fold(
                (bad,), (), fold=fold(), policy=EtfActivityEvaluationPolicy(version="v1")
            )


def test_matching_ordinals_cannot_shift_the_session_or_precede_the_label_close() -> None:
    row = sample(21, 1.0)
    policy = EtfActivityEvaluationPolicy(version="v1")
    with pytest.raises(EtfActivityEvaluationError, match="POOL_SESSION_MISMATCH"):
        evaluate_etf_activity_fold(
            (sample(21, 1.0, prediction_cutoff=moment(22)),), (), fold=fold(), policy=policy
        )
    with pytest.raises(EtfActivityEvaluationError, match="LABEL_CLOCK_INVALID"):
        early = replace(row, label=replace(row.label, usable_at=moment(22, 6)))
        evaluate_etf_activity_fold((early,), (), fold=fold(), policy=policy)


def test_label_must_use_the_price_versions_registered_for_its_exact_window() -> None:
    row = sample(32, 1.0)
    wrong = replace(row, label=replace(row.label, source_versions=("other-32", "other-33")))
    with pytest.raises(EtfActivityEvaluationError, match="LABEL_PRICE_SNAPSHOT_MISMATCH"):
        evaluate_etf_activity_fold(
            (wrong,), (), fold=fold(), policy=EtfActivityEvaluationPolicy(version="v1")
        )


def test_extreme_validation_input_remains_a_gap_instead_of_overflowing() -> None:
    result = evaluate_etf_activity_fold(
        training_rows(),
        (sample(100, 1e300),),
        fold=fold(validation_stop=101),
        policy=EtfActivityEvaluationPolicy(version="v1"),
    )
    assert result.paired_sample_count == 0
    assert result.validation_gaps[0].reason == "LOSS_NOT_FINITE"


def test_invalid_values_are_excluded_from_both_estimators() -> None:
    result = evaluate_etf_activity_fold(
        (sample(1, -1.0), sample(2, 1.0, status="partial"), sample(3, 1.0, "unknown")),
        (sample(100, 1.0), sample(101, float("nan"))),
        fold=fold(),
        policy=EtfActivityEvaluationPolicy(version="v1"),
    )
    assert result.training_sample_count == result.paired_sample_count == 0
    assert result.global_training_mean is None
    assert [gap.reason for gap in result.validation_gaps] == [
        "GLOBAL_TRAINING_MEAN_UNAVAILABLE",
        "LABEL_VALUE_INVALID",
    ]
