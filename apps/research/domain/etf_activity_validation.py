"""Development-only multi-fold validation for frozen ETF activity observations.

This module builds labels and expanding-fold reports from exact calendar and price
versions. The reserved final OOS interval is never scored or read for price/sample
values; a completed development report is not evidence of OOS support or readiness.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from apps.research.domain.calendar_validation_statistics import LossInference, paired_loss_inference
from apps.research.domain.etf_activity import PoolActivity
from apps.research.domain.etf_activity_evaluation import (
    EtfActivityEvaluationFold,
    EtfActivityEvaluationPolicy,
    EtfActivityEvaluationResult,
    EtfActivityEvaluationSample,
    EtfActivitySeries,
    evaluate_etf_activity_fold,
)
from apps.research.domain.institutional_event_study import (
    EventStudyError,
    LabelInterval,
    PriceVersion,
    SampleGateSpec,
    SampleSupport,
    Session,
    SquaredReturnLabel,
    StudyClock,
    WalkForwardFold,
    WalkForwardPlan,
    WalkForwardPolicy,
    build_squared_return_label,
    evaluate_sample_gate,
    holm_adjusted_p_values,
    plan_walk_forward,
)
from apps.research.domain.statistics import benjamini_hochberg_q_values

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SPECIFICATION_ID = "CAL04-SSE300-20261212-V1"
_HORIZONS = (1, 3, 5)
_ALPHA = 0.05
_HAC_BANDWIDTH = 10
_CONFIDENCE = 0.95
_MAXIMUM_HORIZON = max(_HORIZONS)

CAL04_HYPOTHESIS_FAMILY = (
    "CAL04.SSE300.RV.1D.GROUP_MEAN_VS_GLOBAL_MEAN",
    "CAL04.SSE300.RV.3D.GROUP_MEAN_VS_GLOBAL_MEAN",
    "CAL04.SSE300.RV.5D.GROUP_MEAN_VS_GLOBAL_MEAN",
)
CAL04_WALK_FORWARD_POLICY = WalkForwardPolicy(
    minimum_history_years=8,
    minimum_complete_rows=2_000,
    first_training_years=5,
    validation_sessions=126,
    minimum_folds=5,
    final_oos_sessions=504,
    minimum_separation_sessions=5,
    embargo_sessions=5,
    minimum_coverage=0.98,
)
CAL04_EVALUATION_POLICY = EtfActivityEvaluationPolicy(
    version=f"{_SPECIFICATION_ID}:paired-mean-v1",
    minimum_same_group_training_samples=20,
    minimum_isolation_sessions=5,
)
CAL04_SAMPLE_GATE_SPEC = SampleGateSpec(
    coverage_min=0.98,
    distinct_total_min=30,
    training_min=20,
    validation_min=5,
    oos_min=5,
)
CAL04_STUDY_CLOCK = StudyClock(
    timezone_name="Asia/Shanghai",
    local_cutoff=time(18),
    horizons=_HORIZONS,
)

ValidationStatus = Literal["insufficient_data", "development_only"]
OosStatus = Literal["sealed_not_evaluated"]


class EtfActivityOfflineValidationError(ValueError):
    """Reject malformed or OOS-contaminated inputs with a stable error code."""

    def __init__(self, code: str) -> None:
        """Expose a stable code to callers and contract tests."""
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class EtfActivityPredictionSample:
    """One frozen daily pool judgement with all prediction-time knowledge clocks."""

    sample_id: str
    pool_id: str
    pool_version: str
    session_index: int
    prediction_cutoff: datetime
    pool_activity: PoolActivity
    pool_observed_through: datetime
    pool_available_at: datetime
    pool_first_seen_at: datetime
    pool_recorded_at: datetime
    series: EtfActivitySeries


@dataclass(frozen=True, slots=True)
class EtfActivityOfflineValidationInput:
    """Exact development inputs and the frozen identity of the reserved study."""

    specification_id: str
    pool_id: str
    pool_version: str
    series: EtfActivitySeries
    calendar_version: str
    sessions: tuple[Session, ...]
    price_versions: tuple[PriceVersion, ...]
    samples: tuple[EtfActivityPredictionSample, ...]
    known_at: datetime
    prior_final_oos_uses: int


@dataclass(frozen=True, slots=True)
class EtfActivityLabelGap:
    """One missing label per origin and horizon, shared by all expanding folds."""

    horizon: int
    session_index: int
    sample_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class EtfActivityFoldValidation:
    """One exact validation window and the paired result from the single-fold core."""

    fold_id: str
    validation_origins: LabelInterval
    training_expected_sessions: int
    training_qualified_sessions: int
    training_coverage: float
    validation_coverage: float
    reason_codes: tuple[str, ...]
    evaluation: EtfActivityEvaluationResult
    training_events: frozenset[str]


@dataclass(frozen=True, slots=True)
class EtfActivityHorizonValidation:
    """Fold-level development evidence and fixed-family inference for one horizon."""

    hypothesis_id: str
    horizon: int
    expected_validation_sessions: int
    paired_sample_count: int
    mean_improvement: float | None
    inference: LossInference | None
    folds: tuple[EtfActivityFoldValidation, ...]
    training_event_count: int
    validation_event_count: int
    sample_gate_reason_codes: tuple[str, ...]
    raw_p_value: float | None
    holm_adjusted_p_value: float | None
    exploratory_bh_q_value: float | None


@dataclass(frozen=True, slots=True)
class EtfActivityOfflineValidationReport:
    """Development-only result with the final OOS origins explicitly sealed."""

    status: ValidationStatus
    reason_codes: tuple[str, ...]
    pending_reason_codes: tuple[str, ...]
    specification_id: str
    pool_id: str
    pool_version: str
    series: EtfActivitySeries
    calendar_version: str
    known_at: datetime
    expected_development_sessions: int
    complete_development_price_sessions: int
    development_price_coverage: float
    qualified_development_rows: int
    planned_fold_count: int
    evaluated_fold_count: int
    final_oos_origins: LabelInterval | None
    oos_status: OosStatus
    alpha: float
    hypothesis_family: tuple[str, ...]
    horizons: tuple[EtfActivityHorizonValidation, ...]
    label_gaps: tuple[EtfActivityLabelGap, ...]


def evaluate_etf_activity_walk_forward(
    source: EtfActivityOfflineValidationInput,
) -> EtfActivityOfflineValidationReport:
    """Build pre-OOS multi-fold paired reports from exact system-known inputs.

    Every session may have at most one supplied frozen close version. The final
    504 eligible origins and every price version on/after their first origin are
    rejected as inputs. Planner coverage is not reported: actual complete-price
    coverage and the 2,000-row gate are calculated from supplied development data.
    """
    closed_sessions = _validate_source(source)
    expected_oos = _expected_final_oos(source.calendar_version, len(closed_sessions))
    if expected_oos is None:
        return _empty_report(
            source,
            expected_development_sessions=0,
            final_oos_origins=None,
            reason_codes=("FINAL_OOS_WINDOW_INSUFFICIENT",),
        )

    # A late price cannot silently become an eligible historical close in a later fold.
    prices = {
        row.session_on: row
        for row in source.price_versions
        if _valid_visible_price(row, source.known_at)
    }
    price_ids = tuple(
        prices[s.session_on].version_id if s.session_on in prices else None for s in closed_sessions
    )
    expected_development_sessions = expected_oos.start
    complete_price_count = len(prices)
    price_coverage = complete_price_count / expected_development_sessions
    reason_codes: list[str] = []
    if complete_price_count < CAL04_WALK_FORWARD_POLICY.minimum_complete_rows:
        reason_codes.append("COMPLETE_ROWS_INSUFFICIENT")
    if price_coverage < CAL04_WALK_FORWARD_POLICY.minimum_coverage:
        reason_codes.append("SESSION_COVERAGE_INSUFFICIENT")

    try:
        plan = _plan_development(
            source,
            closed_sessions,
            frozenset(prices),
            expected_oos.start,
        )
    except EventStudyError as exc:
        reason = exc.code
        if reason not in reason_codes:
            reason_codes.append(reason)
        return _empty_report(
            source,
            expected_development_sessions=expected_development_sessions,
            final_oos_origins=expected_oos,
            reason_codes=tuple(reason_codes),
            complete_price_count=complete_price_count,
            development_price_coverage=price_coverage,
        )

    safe_folds = tuple(
        fold
        for fold in plan.folds
        if _validation_separated_from_oos(
            fold.validation_origins,
            expected_oos,
            CAL04_WALK_FORWARD_POLICY.minimum_separation_sessions,
        )
    )
    if len(safe_folds) < CAL04_WALK_FORWARD_POLICY.minimum_folds:
        reason_codes.append("WALK_FORWARD_FOLDS_INSUFFICIENT")

    label_gaps: list[EtfActivityLabelGap] = []
    horizon_reports: list[EtfActivityHorizonValidation] = []
    qualified_rows = 0
    for horizon, hypothesis_id in zip(_HORIZONS, CAL04_HYPOTHESIS_FAMILY, strict=True):
        # Each price has one frozen version. Build once per origin; the single-fold
        # evaluator still checks exact price identities, eligibility and maturity.
        rows, gaps = _labelled_samples(source, closed_sessions, prices, expected_oos, horizon)
        label_gaps.extend(gaps)
        if horizon == _MAXIMUM_HORIZON:
            qualified_rows = sum(
                row.pool_activity.status == "complete"
                and row.pool_activity.activity in ("normal", "elevated", "extreme")
                for row in rows.values()
            )
            if qualified_rows < CAL04_WALK_FORWARD_POLICY.minimum_complete_rows:
                reason_codes.append("COMPLETE_ROWS_INSUFFICIENT")
        evaluated = tuple(
            _evaluate_window(source, closed_sessions, price_ids, rows, horizon, number, window)
            for number, window in enumerate(safe_folds, start=1)
        )
        result = _summarize_horizon(hypothesis_id, horizon, evaluated)
        horizon_reports.append(result)
        reason_codes.extend(result.sample_gate_reason_codes)

    corrected_reports = tuple(horizon_reports)
    if not reason_codes:
        raw = tuple(r.raw_p_value for r in horizon_reports if r.raw_p_value is not None)
        # The inference gate above records any unavailable hypothesis.
        corrected_reports = tuple(
            replace(r, holm_adjusted_p_value=p, exploratory_bh_q_value=q)
            for r, p, q in zip(
                horizon_reports,
                holm_adjusted_p_values(raw),
                benjamini_hochberg_q_values(list(raw)),
                strict=True,
            )
        )
    deduplicated_reasons = tuple(dict.fromkeys(reason_codes))
    return EtfActivityOfflineValidationReport(
        status="insufficient_data" if deduplicated_reasons else "development_only",
        reason_codes=deduplicated_reasons,
        pending_reason_codes=("FINAL_OOS_SAMPLE_GATE_SEALED",),
        specification_id=source.specification_id,
        pool_id=source.pool_id,
        pool_version=source.pool_version,
        series=source.series,
        calendar_version=source.calendar_version,
        known_at=source.known_at,
        expected_development_sessions=expected_development_sessions,
        complete_development_price_sessions=complete_price_count,
        development_price_coverage=price_coverage,
        qualified_development_rows=qualified_rows,
        planned_fold_count=len(plan.folds),
        evaluated_fold_count=len(safe_folds),
        final_oos_origins=expected_oos,
        oos_status="sealed_not_evaluated",
        alpha=_ALPHA,
        hypothesis_family=CAL04_HYPOTHESIS_FAMILY,
        horizons=corrected_reports,
        label_gaps=tuple(label_gaps),
    )


def _validate_source(source: EtfActivityOfflineValidationInput) -> tuple[Session, ...]:
    if source.specification_id != _SPECIFICATION_ID:
        raise EtfActivityOfflineValidationError("SPECIFICATION_ID_MISMATCH")
    if (
        not source.pool_id.strip()
        or not source.pool_version.strip()
        or not source.calendar_version.strip()
    ):
        raise EtfActivityOfflineValidationError("INPUT_IDENTITY_REQUIRED")
    if source.series.benchmark_id != "000300.SH":
        raise EtfActivityOfflineValidationError("BENCHMARK_ID_MISMATCH")
    _require_aware(source.known_at, "KNOWN_AT_NAIVE")
    if type(source.prior_final_oos_uses) is not int or source.prior_final_oos_uses < 0:
        raise EtfActivityOfflineValidationError("FINAL_OOS_USE_COUNT_INVALID")
    if not source.sessions:
        raise EtfActivityOfflineValidationError("CALENDAR_INVALID")
    closed: list[Session] = []
    previous: Session | None = None
    for session in source.sessions:
        _require_aware(session.closes_at, "CALENDAR_TIMEZONE_REQUIRED")
        if session.closes_at.astimezone(_SHANGHAI).date() != session.session_on:
            raise EtfActivityOfflineValidationError("CALENDAR_INVALID")
        if previous and (
            session.session_on <= previous.session_on or session.closes_at <= previous.closes_at
        ):
            raise EtfActivityOfflineValidationError("CALENDAR_NOT_CHRONOLOGICAL")
        previous = session
        if session.closes_at <= source.known_at:
            closed.append(session)
    oos = _expected_final_oos(source.calendar_version, len(closed))
    closed_dates = {s.session_on: s.closes_at for s in closed}
    seen_dates: set[date] = set()
    seen_versions: set[str] = set()
    for price in source.price_versions:
        if price.session_on not in closed_dates:
            raise EtfActivityOfflineValidationError("PRICE_SESSION_OUTSIDE_CLOSED_CALENDAR")
        if price.session_on in seen_dates:
            raise EtfActivityOfflineValidationError("PRICE_VERSION_DUPLICATE_SESSION")
        if not price.version_id.strip():
            raise EtfActivityOfflineValidationError("PRICE_VERSION_REQUIRED")
        if price.version_id in seen_versions:
            raise EtfActivityOfflineValidationError("PRICE_VERSION_DUPLICATE_ID")
        seen_dates.add(price.session_on)
        seen_versions.add(price.version_id)
        _require_aware(price.available_at, "PRICE_VERSION_TIMEZONE_REQUIRED")
        _require_aware(price.first_seen_at, "PRICE_VERSION_TIMEZONE_REQUIRED")
        _require_aware(price.recorded_at, "PRICE_VERSION_TIMEZONE_REQUIRED")
        if price.available_at < closed_dates[price.session_on]:
            raise EtfActivityOfflineValidationError("PRICE_PRECEDES_CLOSE")
        if price.first_seen_at > price.recorded_at:
            raise EtfActivityOfflineValidationError("VERSION_CLOCK_ORDER_INVALID")
        if price.supersedes_version_id is not None:
            raise EtfActivityOfflineValidationError("PRICE_REVISION_CHAIN_NOT_FROZEN")
        if oos is not None and price.session_on >= closed[oos.start].session_on:
            raise EtfActivityOfflineValidationError("OOS_PRICE_INPUT_FORBIDDEN")

    sample_ids: set[str] = set()
    sample_indexes: set[int] = set()
    for sample in source.samples:
        if not sample.sample_id.strip() or sample.sample_id in sample_ids:
            raise EtfActivityOfflineValidationError("SAMPLE_ID_INVALID")
        if type(sample.session_index) is not int or not 0 <= sample.session_index < len(closed):
            raise EtfActivityOfflineValidationError("SAMPLE_SESSION_INDEX_INVALID")
        if sample.session_index in sample_indexes:
            raise EtfActivityOfflineValidationError("SAMPLE_SESSION_DUPLICATE")
        if oos is not None and sample.session_index >= oos.start:
            raise EtfActivityOfflineValidationError("OOS_SAMPLE_INPUT_FORBIDDEN")
        if (
            sample.pool_id != source.pool_id
            or sample.pool_version != source.pool_version
            or sample.series != source.series
        ):
            raise EtfActivityOfflineValidationError("SAMPLE_IDENTITY_MISMATCH")
        session = closed[sample.session_index]
        clocks = (
            sample.prediction_cutoff,
            sample.pool_observed_through,
            sample.pool_available_at,
            sample.pool_first_seen_at,
            sample.pool_recorded_at,
        )
        for clock_value in clocks:
            _require_aware(clock_value, "SAMPLE_TIMEZONE_REQUIRED")
        local = sample.prediction_cutoff.astimezone(_SHANGHAI)
        if local.time() != time(18) or local.date() != session.session_on:
            raise EtfActivityOfflineValidationError("PREDICTION_CUTOFF_INVALID")
        if not (
            sample.pool_observed_through <= sample.pool_available_at
            and sample.pool_observed_through <= sample.prediction_cutoff
            and sample.pool_observed_through <= sample.pool_first_seen_at
            and sample.pool_first_seen_at <= sample.pool_recorded_at
            and max(
                sample.pool_available_at,
                sample.pool_first_seen_at,
                sample.pool_recorded_at,
            )
            <= sample.prediction_cutoff
        ):
            raise EtfActivityOfflineValidationError("POOL_ACTIVITY_NOT_KNOWN_AT_PREDICTION")
        if sample.pool_observed_through < session.closes_at:
            raise EtfActivityOfflineValidationError("POOL_SESSION_MISMATCH")
        if sample.prediction_cutoff > source.known_at:
            raise EtfActivityOfflineValidationError("SAMPLE_AFTER_KNOWN_AT")
        sample_ids.add(sample.sample_id)
        sample_indexes.add(sample.session_index)
    return tuple(closed)


def _expected_final_oos(calendar_version: str, session_count: int) -> LabelInterval | None:
    eligible_stop = session_count - _MAXIMUM_HORIZON
    oos_start = eligible_stop - CAL04_WALK_FORWARD_POLICY.final_oos_sessions
    if oos_start <= 0:
        return None
    return LabelInterval(calendar_version, oos_start, eligible_stop)


def _valid_visible_price(price: PriceVersion, known_at: datetime) -> bool:
    if (
        price.price is None
        or isinstance(price.price, bool)
        or not math.isfinite(price.price)
        or price.price <= 0
    ):
        return False
    visible_at = max(price.available_at, price.first_seen_at, price.recorded_at)
    daily_cutoff = datetime.combine(price.session_on, time(18), _SHANGHAI)
    return visible_at <= known_at and visible_at <= daily_cutoff


def _plan_development(
    source: EtfActivityOfflineValidationInput,
    sessions: tuple[Session, ...],
    complete_price_dates: frozenset[date],
    development_count: int,
) -> WalkForwardPlan:
    # The planner divides by the entire calendar, including the sealed tail.
    # Express the identical minimum *count* on that denominator. Never supply
    # fictitious holdout prices. The actual ratio is reported separately.
    required = math.ceil(CAL04_WALK_FORWARD_POLICY.minimum_coverage * development_count)
    planning_policy = replace(CAL04_WALK_FORWARD_POLICY, minimum_coverage=required / len(sessions))
    return plan_walk_forward(
        sessions=sessions,
        calendar_version=source.calendar_version,
        complete_price_dates=complete_price_dates,
        known_at=source.known_at,
        clock=CAL04_STUDY_CLOCK,
        policy=planning_policy,
        prior_final_oos_uses=source.prior_final_oos_uses,
    )


def _validation_separated_from_oos(
    validation: LabelInterval, oos: LabelInterval, minimum_gap: int
) -> bool:
    last_validation_label_stop = validation.stop + _MAXIMUM_HORIZON
    first_oos_label_start = oos.start + 1
    return first_oos_label_start - last_validation_label_stop >= minimum_gap


def _labelled_samples(
    source: EtfActivityOfflineValidationInput,
    sessions: tuple[Session, ...],
    prices: dict[date, PriceVersion],
    oos: LabelInterval,
    horizon: int,
) -> tuple[dict[int, EtfActivityEvaluationSample], tuple[EtfActivityLabelGap, ...]]:
    rows: dict[int, EtfActivityEvaluationSample] = {}
    gaps: list[EtfActivityLabelGap] = []
    for sample in sorted(source.samples, key=lambda item: item.session_index):
        origin = sample.session_index
        if origin + horizon >= oos.start:
            continue
        maturity = datetime.combine(sessions[origin + horizon].session_on, time(18), _SHANGHAI)
        try:
            label = _build_label(
                sessions=sessions,
                price_by_date=prices,
                calendar_version=source.calendar_version,
                origin=origin,
                sample=sample,
                horizon=horizon,
                label_known_at=maturity,
            )
        except EventStudyError as exc:
            gaps.append(EtfActivityLabelGap(horizon, origin, sample.sample_id, exc.code))
            continue
        rows[origin] = EtfActivityEvaluationSample(
            sample_id=sample.sample_id,
            pool_id=sample.pool_id,
            pool_version=sample.pool_version,
            session_index=origin,
            prediction_cutoff=sample.prediction_cutoff,
            pool_activity=sample.pool_activity,
            pool_observed_through=sample.pool_observed_through,
            pool_available_at=sample.pool_available_at,
            pool_first_seen_at=sample.pool_first_seen_at,
            pool_recorded_at=sample.pool_recorded_at,
            series=sample.series,
            label=label,
        )
    return rows, tuple(gaps)


def _build_label(
    *,
    sessions: tuple[Session, ...],
    price_by_date: dict[date, PriceVersion],
    calendar_version: str,
    origin: int,
    sample: EtfActivityPredictionSample,
    horizon: int,
    label_known_at: datetime,
) -> SquaredReturnLabel:
    window_sessions = sessions[origin : origin + horizon + 1]
    window_prices = tuple(
        price_by_date[row.session_on] for row in window_sessions if row.session_on in price_by_date
    )
    local_label = build_squared_return_label(
        sessions=window_sessions,
        calendar_version=calendar_version,
        prices=window_prices,
        prediction_cutoff=sample.prediction_cutoff,
        label_known_at=label_known_at,
        horizon=horizon,
        clock=CAL04_STUDY_CLOCK,
        knowledge_mode="system_known",
    )
    return replace(
        local_label,
        origin_index=origin,
        interval=LabelInterval(calendar_version, origin + 1, origin + horizon + 1),
    )


def _evaluate_window(
    source: EtfActivityOfflineValidationInput,
    sessions: tuple[Session, ...],
    price_ids: tuple[str | None, ...],
    rows: dict[int, EtfActivityEvaluationSample],
    horizon: int,
    number: int,
    window: WalkForwardFold,
) -> EtfActivityFoldValidation:
    segment = window.validation_origins
    fold_id = f"cal04-fold-{number:02d}"
    last_label = sessions[segment.stop - 1 + horizon]
    fold = EtfActivityEvaluationFold(
        fold_id=fold_id,
        pool_id=source.pool_id,
        pool_version=source.pool_version,
        calendar_version=source.calendar_version,
        horizon=horizon,
        validation_origins=segment,
        validation_start_cutoff=window.fit_at,
        evaluation_cutoff=datetime.combine(last_label.session_on, time(18), _SHANGHAI),
        series=source.series,
        training_origins=window.training_origins,
        sessions=sessions,
        price_version_ids=price_ids,
    )
    training = tuple(rows[i] for i in window.training_origins if i in rows)
    validation = tuple(rows[i] for i in range(segment.start, segment.stop) if i in rows)
    result = evaluate_etf_activity_fold(
        training, validation, fold=fold, policy=CAL04_EVALUATION_POLICY
    )
    training_coverage = result.training_sample_count / len(window.training_origins)
    validation_coverage = result.paired_sample_count / (segment.stop - segment.start)
    reasons: list[str] = []
    if training_coverage < CAL04_SAMPLE_GATE_SPEC.coverage_min:
        reasons.append("TRAINING_SESSION_COVERAGE_INSUFFICIENT")
    if validation_coverage < CAL04_SAMPLE_GATE_SPEC.coverage_min:
        reasons.append("VALIDATION_SESSION_COVERAGE_INSUFFICIENT")
    rejected = {r.sample_id for r in result.rejections if r.split == "training"}
    events = frozenset(
        row.sample_id
        for row in training
        if row.sample_id not in rejected and row.pool_activity.activity in ("elevated", "extreme")
    )
    if len(events) < CAL04_SAMPLE_GATE_SPEC.training_min:
        reasons.append("TRAINING_EVENTS_INSUFFICIENT")
    return EtfActivityFoldValidation(
        fold_id=fold_id,
        validation_origins=segment,
        training_expected_sessions=len(window.training_origins),
        training_qualified_sessions=result.training_sample_count,
        training_coverage=training_coverage,
        validation_coverage=validation_coverage,
        reason_codes=tuple(reasons),
        evaluation=result,
        training_events=events,
    )


def _summarize_horizon(
    hypothesis_id: str, horizon: int, folds: tuple[EtfActivityFoldValidation, ...]
) -> EtfActivityHorizonValidation:
    # Keep ordinary days in the loss series. Only elevated/extreme turnover
    # counts towards the distinct abnormal-activity event minimum.
    paired = tuple(row for f in folds for row in f.evaluation.paired_samples)
    expected = sum(f.validation_origins.stop - f.validation_origins.start for f in folds)
    training_events = frozenset(event for f in folds for event in f.training_events)
    validation_events = frozenset(
        row.sample_id for row in paired if row.activity_group == "elevated_or_extreme"
    )
    support = SampleSupport(
        expected_sessions=expected,
        valid_sessions=len(paired),
        training_events=training_events,
        validation_events=validation_events,
        oos_events=frozenset(),
    )
    reasons = [code for f in folds for code in f.reason_codes]
    # This entry point never claims a final trial. Expose that pending gate
    # separately, without including any invented final observations.
    reasons.extend(
        code
        for code in evaluate_sample_gate(support, CAL04_SAMPLE_GATE_SPEC)
        if code != "OOS_EVENTS_INSUFFICIENT"
    )
    inference = (
        paired_loss_inference(
            tuple((row.session_index, row.improvement) for row in paired),
            bandwidth=_HAC_BANDWIDTH,
            confidence=_CONFIDENCE,
        )
        if paired
        else None
    )
    if inference is None or inference.raw_p is None:
        reasons.append(f"HAC_INFERENCE_UNAVAILABLE_{horizon}D")
    return EtfActivityHorizonValidation(
        hypothesis_id=hypothesis_id,
        horizon=horizon,
        expected_validation_sessions=expected,
        paired_sample_count=len(paired),
        mean_improvement=inference.mean if inference else None,
        inference=inference,
        folds=folds,
        training_event_count=len(training_events),
        validation_event_count=len(validation_events),
        sample_gate_reason_codes=tuple(dict.fromkeys(reasons)),
        raw_p_value=inference.raw_p if inference else None,
        holm_adjusted_p_value=None,
        exploratory_bh_q_value=None,
    )


def _empty_report(
    source: EtfActivityOfflineValidationInput,
    *,
    expected_development_sessions: int,
    final_oos_origins: LabelInterval | None,
    reason_codes: tuple[str, ...],
    complete_price_count: int = 0,
    development_price_coverage: float = 0.0,
) -> EtfActivityOfflineValidationReport:
    horizons = tuple(
        EtfActivityHorizonValidation(
            hypothesis_id=hypothesis_id,
            horizon=horizon,
            expected_validation_sessions=0,
            paired_sample_count=0,
            mean_improvement=None,
            inference=None,
            folds=(),
            training_event_count=0,
            validation_event_count=0,
            sample_gate_reason_codes=(),
            raw_p_value=None,
            holm_adjusted_p_value=None,
            exploratory_bh_q_value=None,
        )
        for horizon, hypothesis_id in zip(_HORIZONS, CAL04_HYPOTHESIS_FAMILY, strict=True)
    )
    return EtfActivityOfflineValidationReport(
        status="insufficient_data",
        reason_codes=reason_codes,
        pending_reason_codes=("FINAL_OOS_SAMPLE_GATE_SEALED",),
        specification_id=source.specification_id,
        pool_id=source.pool_id,
        pool_version=source.pool_version,
        series=source.series,
        calendar_version=source.calendar_version,
        known_at=source.known_at,
        expected_development_sessions=expected_development_sessions,
        complete_development_price_sessions=complete_price_count,
        development_price_coverage=development_price_coverage,
        qualified_development_rows=0,
        planned_fold_count=0,
        evaluated_fold_count=0,
        final_oos_origins=final_oos_origins,
        oos_status="sealed_not_evaluated",
        alpha=_ALPHA,
        hypothesis_family=CAL04_HYPOTHESIS_FAMILY,
        horizons=horizons,
        label_gaps=(),
    )


def _require_aware(value: datetime, code: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise EtfActivityOfflineValidationError(code)
