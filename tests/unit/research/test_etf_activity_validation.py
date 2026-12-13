from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from apps.research.domain.etf_activity import PoolActivity
from apps.research.domain.etf_activity_evaluation import EtfActivitySeries
from apps.research.domain.etf_activity_validation import (
    CAL04_HYPOTHESIS_FAMILY,
    EtfActivityOfflineValidationError,
    EtfActivityOfflineValidationInput,
    EtfActivityPredictionSample,
    evaluate_etf_activity_walk_forward,
)
from apps.research.domain.institutional_event_study import PriceVersion, Session

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_START = date(2010, 1, 4)


def _activity(index: int) -> PoolActivity:
    group = "normal" if index % 2 == 0 else "elevated"
    return PoolActivity(
        status="complete",
        activity=group,
        ratio=1.0 if group == "normal" else 2.0,
        expected_members=2,
        valid_members=2,
        missing_required=(),
        valid_member_share=1.0,
        scale_coverage=1.0,
        partial_subset_ratio=None,
        max_member_contribution=0.5,
        leave_one_out=(),
        single_member_driven=False,
        blocked_reasons=(),
    )


def _inputs(
    *, omit_price_indexes: frozenset[int] = frozenset()
) -> EtfActivityOfflineValidationInput:
    days: list[date] = []
    cursor = _START
    while len(days) < 2_750:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)

    sessions = tuple(Session(day, datetime.combine(day, time(15), _SHANGHAI)) for day in days)
    oos_start = len(sessions) - 5 - 504
    prices: list[PriceVersion] = []
    for index, session in enumerate(sessions[:oos_start]):
        if index in omit_price_indexes:
            continue
        log_price = (
            math.log(100.0)
            + 0.00015 * index
            + 0.006 * math.sin(index / 8.0)
            + 0.002 * math.sin(index / 2.7)
        )
        known_at = session.closes_at + timedelta(minutes=2)
        prices.append(
            PriceVersion(
                session_on=session.session_on,
                price=math.exp(log_price),
                version_id=f"close-{index}",
                available_at=known_at,
                first_seen_at=known_at,
                recorded_at=known_at,
            )
        )

    series = EtfActivitySeries("activity-v1", "000300.SH", "close-snapshot-v1")
    samples = tuple(
        EtfActivityPredictionSample(
            sample_id=f"sample-{index}",
            pool_id="sse300-huijin",
            pool_version="pool-v1",
            session_index=index,
            prediction_cutoff=datetime.combine(days[index], time(18), _SHANGHAI),
            pool_activity=_activity(index),
            pool_observed_through=sessions[index].closes_at,
            pool_available_at=sessions[index].closes_at + timedelta(minutes=3),
            pool_first_seen_at=sessions[index].closes_at + timedelta(minutes=4),
            pool_recorded_at=sessions[index].closes_at + timedelta(minutes=5),
            series=series,
        )
        for index in range(oos_start)
    )
    return EtfActivityOfflineValidationInput(
        specification_id="CAL04-SSE300-20261212-V1",
        pool_id="sse300-huijin",
        pool_version="pool-v1",
        series=series,
        calendar_version="sse-calendar-v1",
        sessions=sessions,
        price_versions=tuple(prices),
        samples=samples,
        known_at=sessions[-1].closes_at + timedelta(hours=1),
        prior_final_oos_uses=0,
    )


def test_walk_forward_reports_three_horizons_and_keeps_final_oos_sealed() -> None:
    report = evaluate_etf_activity_walk_forward(_inputs())

    assert report.status == "development_only"
    assert report.oos_status == "sealed_not_evaluated"
    assert report.final_oos_origins is not None
    assert report.final_oos_origins.stop - report.final_oos_origins.start == 504
    assert report.hypothesis_family == CAL04_HYPOTHESIS_FAMILY
    assert tuple(item.horizon for item in report.horizons) == (1, 3, 5)
    assert all(item.raw_p_value is not None for item in report.horizons)
    assert all(item.holm_adjusted_p_value is not None for item in report.horizons)
    assert all(len(item.folds) >= 5 for item in report.horizons)

    oos_start = report.final_oos_origins.start
    for horizon_report in report.horizons:
        assert len({fold.fold_id for fold in horizon_report.folds}) == len(horizon_report.folds)
        for fold in horizon_report.folds:
            interval = fold.validation_origins
            assert interval.stop - interval.start == 126
            last_validation_label_stop = interval.stop - 1 + horizon_report.horizon + 1
            first_oos_label_start = oos_start + 1
            assert first_oos_label_start - last_validation_label_stop >= 5


def test_real_development_price_coverage_below_frozen_gate_is_insufficient() -> None:
    inputs = _inputs()
    missing = frozenset(range(0, 2_750 - 5 - 504, 20))
    report = evaluate_etf_activity_walk_forward(
        replace(
            inputs,
            price_versions=tuple(
                row
                for row in inputs.price_versions
                if int(row.version_id.split("-")[1]) not in missing
            ),
        )
    )

    assert report.status == "insufficient_data"
    assert "SESSION_COVERAGE_INSUFFICIENT" in report.reason_codes
    assert report.oos_status == "sealed_not_evaluated"


def test_oos_samples_and_price_versions_are_rejected_before_evaluation() -> None:
    inputs = _inputs()
    sessions = inputs.sessions
    oos_start = len(sessions) - 5 - 504
    day = sessions[oos_start]
    version = PriceVersion(
        session_on=day.session_on,
        price=100.0,
        version_id="oos-close",
        available_at=day.closes_at + timedelta(minutes=2),
        first_seen_at=day.closes_at + timedelta(minutes=2),
        recorded_at=day.closes_at + timedelta(minutes=2),
    )
    with pytest.raises(EtfActivityOfflineValidationError, match="OOS_PRICE_INPUT_FORBIDDEN"):
        evaluate_etf_activity_walk_forward(
            replace(inputs, price_versions=inputs.price_versions + (version,))
        )

    sample_day = sessions[oos_start]
    source = inputs.samples[-1]
    leaked = replace(
        source,
        sample_id="oos-sample",
        session_index=oos_start,
        prediction_cutoff=datetime.combine(sample_day.session_on, time(18), _SHANGHAI),
        pool_observed_through=sample_day.closes_at,
        pool_available_at=sample_day.closes_at + timedelta(minutes=3),
        pool_first_seen_at=sample_day.closes_at + timedelta(minutes=4),
        pool_recorded_at=sample_day.closes_at + timedelta(minutes=5),
    )
    with pytest.raises(EtfActivityOfflineValidationError, match="OOS_SAMPLE_INPUT_FORBIDDEN"):
        evaluate_etf_activity_walk_forward(replace(inputs, samples=inputs.samples + (leaked,)))


def test_short_last_gap_cannot_spend_even_one_holdout_close() -> None:
    inputs = _inputs()
    first_anniversary = _START.replace(year=_START.year + 5)
    first_origin = (
        next(i for i, day in enumerate(inputs.sessions) if day.session_on >= first_anniversary) + 10
    )
    # The seventh full calendar fold would end exactly where the holdout starts.
    # Its final labels cross that boundary, so all horizons use six complete folds.
    holdout = first_origin + 7 * 126
    sessions = inputs.sessions[: holdout + 504 + 5]
    report = evaluate_etf_activity_walk_forward(
        replace(
            inputs,
            sessions=sessions,
            price_versions=inputs.price_versions[:holdout],
            samples=inputs.samples[:holdout],
            known_at=sessions[-1].closes_at + timedelta(hours=3),
        )
    )
    assert report.final_oos_origins is not None
    assert report.final_oos_origins.start == holdout
    assert report.status == "development_only"
    for horizon in report.horizons:
        assert len(horizon.folds) == 6
        assert horizon.folds[-1].validation_origins.stop == holdout - 126


def test_one_sparse_validation_fold_blocks_the_family_even_if_pooled_coverage_passes() -> None:
    inputs = _inputs()
    first = (
        next(
            i
            for i, row in enumerate(inputs.sessions)
            if row.session_on >= _START.replace(year=_START.year + 5)
        )
        + 10
    )
    # 123/126 < .98, although dropping three days from seven folds exceeds .99 overall.
    report = evaluate_etf_activity_walk_forward(
        replace(inputs, samples=inputs.samples[:first] + inputs.samples[first + 3 :])
    )
    assert report.status == "insufficient_data"
    assert report.reason_codes
    assert all(item.holm_adjusted_p_value is None for item in report.horizons)


def test_frozen_snapshot_rejects_ambiguous_prices_and_repeated_predictions() -> None:
    inputs = _inputs()
    price = replace(inputs.price_versions[1], version_id="revision-without-authority")
    with pytest.raises(EtfActivityOfflineValidationError):
        evaluate_etf_activity_walk_forward(
            replace(inputs, price_versions=inputs.price_versions + (price,))
        )
    sample = replace(inputs.samples[2], sample_id="same-session-different-id")
    with pytest.raises(EtfActivityOfflineValidationError):
        evaluate_etf_activity_walk_forward(replace(inputs, samples=inputs.samples + (sample,)))


def test_years_of_unvaried_prices_cannot_produce_a_corrected_result() -> None:
    inputs = _inputs()
    report = evaluate_etf_activity_walk_forward(
        replace(
            inputs, price_versions=tuple(replace(p, price=100.0) for p in inputs.price_versions)
        )
    )
    assert report.status == "insufficient_data"
    assert report.reason_codes
    assert len(report.horizons) == 3
    for item in report.horizons:
        assert item.raw_p_value is None
        assert item.holm_adjusted_p_value is None


def test_daily_rows_without_validation_events_do_not_pass_the_event_gate() -> None:
    inputs = _inputs()
    first = (
        next(
            i
            for i, row in enumerate(inputs.sessions)
            if row.session_on >= _START.replace(year=_START.year + 5)
        )
        + 10
    )
    ordinary = _activity(0)
    samples = tuple(
        row if row.session_index < first else replace(row, pool_activity=ordinary)
        for row in inputs.samples
    )
    result = evaluate_etf_activity_walk_forward(replace(inputs, samples=samples))
    assert result.status == "insufficient_data"
    assert "VALIDATION_EVENTS_INSUFFICIENT" in result.reason_codes
    for item in result.horizons:
        assert item.paired_sample_count == item.expected_validation_sessions
        assert item.validation_event_count == 0
        assert item.holm_adjusted_p_value is None
        assert item.exploratory_bh_q_value is None


def test_late_close_does_not_backfill_an_earlier_fold() -> None:
    inputs = _inputs()
    first = (
        next(
            i
            for i, row in enumerate(inputs.sessions)
            if row.session_on >= _START.replace(year=_START.year + 5)
        )
        + 10
    )
    price_index = first + 60
    delayed = inputs.sessions[first + 200].closes_at
    prices = list(inputs.price_versions)
    prices[price_index] = replace(prices[price_index], first_seen_at=delayed, recorded_at=delayed)
    report = evaluate_etf_activity_walk_forward(replace(inputs, price_versions=tuple(prices)))
    assert report.status == "insufficient_data"
    assert all(row.holm_adjusted_p_value is None for row in report.horizons)
    assert all(row.exploratory_bh_q_value is None for row in report.horizons)
    for item in report.horizons:
        excluded = {g.session_index for g in item.folds[0].evaluation.validation_gaps}
        assert excluded == set(range(price_index - item.horizon, price_index + 1))


def test_bad_identities_clocks_and_unresolved_revisions_are_rejected() -> None:
    inputs = _inputs()
    price = inputs.price_versions[0]
    sample = inputs.samples[0]
    second = inputs.price_versions[1]
    cases = (
        (replace(inputs, specification_id="other"), "SPECIFICATION_ID_MISMATCH"),
        (replace(inputs, pool_version=""), "INPUT_IDENTITY_REQUIRED"),
        (
            replace(inputs, series=replace(inputs.series, benchmark_id="other")),
            "BENCHMARK_ID_MISMATCH",
        ),
        (replace(inputs, prior_final_oos_uses=-1), "FINAL_OOS_USE_COUNT_INVALID"),
        (replace(inputs, known_at=inputs.known_at.replace(tzinfo=None)), "KNOWN_AT_NAIVE"),
        (replace(inputs, sessions=()), "CALENDAR_INVALID"),
        (replace(inputs, sessions=inputs.sessions[::-1]), "CALENDAR_NOT_CHRONOLOGICAL"),
        (
            replace(inputs, price_versions=(replace(price, version_id=""),)),
            "PRICE_VERSION_REQUIRED",
        ),
        (
            replace(inputs, price_versions=(price, replace(second, version_id=price.version_id))),
            "PRICE_VERSION_DUPLICATE_ID",
        ),
        (
            replace(inputs, price_versions=(replace(price, supersedes_version_id="missing"),)),
            "PRICE_REVISION_CHAIN_NOT_FROZEN",
        ),
        (
            replace(
                inputs, price_versions=(replace(price, recorded_at=inputs.sessions[0].closes_at),)
            ),
            "VERSION_CLOCK_ORDER_INVALID",
        ),
        (
            replace(
                inputs,
                price_versions=(
                    replace(price, available_at=price.available_at - timedelta(hours=1)),
                ),
            ),
            "PRICE_PRECEDES_CLOSE",
        ),
        (replace(inputs, samples=(sample, sample)), "SAMPLE_ID_INVALID"),
        (
            replace(inputs, samples=(replace(sample, session_index=-1),)),
            "SAMPLE_SESSION_INDEX_INVALID",
        ),
        (
            replace(inputs, samples=(replace(sample, pool_version="different"),)),
            "SAMPLE_IDENTITY_MISMATCH",
        ),
        (
            replace(inputs, samples=(replace(sample, prediction_cutoff=sample.pool_available_at),)),
            "PREDICTION_CUTOFF_INVALID",
        ),
        (
            replace(inputs, samples=(replace(sample, pool_recorded_at=inputs.known_at),)),
            "POOL_ACTIVITY_NOT_KNOWN_AT_PREDICTION",
        ),
        (
            replace(
                inputs,
                samples=(
                    replace(
                        sample,
                        pool_observed_through=sample.pool_observed_through - timedelta(days=1),
                    ),
                ),
            ),
            "POOL_SESSION_MISMATCH",
        ),
    )
    for bad_inputs, code in cases:
        with pytest.raises(EtfActivityOfflineValidationError, match=code):
            evaluate_etf_activity_walk_forward(bad_inputs)


def test_an_incomplete_calendar_or_used_holdout_cannot_produce_a_report_of_support() -> None:
    inputs = _inputs()
    for invalid, code in (
        (replace(inputs, prior_final_oos_uses=1), "FINAL_OOS_ALREADY_USED"),
        (
            replace(inputs, sessions=inputs.sessions[:500], price_versions=(), samples=()),
            "FINAL_OOS_WINDOW_INSUFFICIENT",
        ),
        (replace(inputs, price_versions=inputs.price_versions[:100]), "COMPLETE_ROWS_INSUFFICIENT"),
    ):
        report = evaluate_etf_activity_walk_forward(invalid)
        assert report.status == "insufficient_data"
        assert code in report.reason_codes
        assert report.evaluated_fold_count == 0
        assert report.oos_status == "sealed_not_evaluated"
        assert all(not item.folds for item in report.horizons)


def test_partial_activity_blocks_training_even_with_complete_prices() -> None:
    inputs = _inputs()
    partial = replace(_activity(0), status="partial", activity="unknown", ratio=None)
    samples = tuple(replace(s, pool_activity=partial) for s in inputs.samples)
    report = evaluate_etf_activity_walk_forward(replace(inputs, samples=samples))
    assert report.status == "insufficient_data"
    assert report.qualified_development_rows == 0
    assert "COMPLETE_ROWS_INSUFFICIENT" in report.reason_codes
    assert "TRAINING_SESSION_COVERAGE_INSUFFICIENT" in report.reason_codes
    assert all(item.paired_sample_count == 0 and item.inference is None for item in report.horizons)
