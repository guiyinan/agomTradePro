"""Single-fold, single-horizon offline ETF activity evaluation primitives.

This module compares paired validation losses only. It does not establish OOS
support, statistical support, signal eligibility, or production readiness.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from apps.research.domain.etf_activity import PoolActivity
from apps.research.domain.institutional_event_study import (
    LabelInterval,
    Session,
    SquaredReturnLabel,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")

ActivityGroup = Literal["normal", "elevated_or_extreme"]
EvaluationSplit = Literal["training", "validation"]


class EtfActivityEvaluationError(ValueError):
    """Reject a fold whose split, identity, or information clocks are invalid."""

    def __init__(self, code: str) -> None:
        """Expose a stable rejection code to callers and tests."""
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class EtfActivityEvaluationPolicy:
    """Versioned group-count and session-isolation rules for one evaluation."""

    version: str
    minimum_same_group_training_samples: int = 20
    minimum_isolation_sessions: int = 5

    def __post_init__(self) -> None:
        """Reject missing versions and non-positive or negative policy counts."""
        if not self.version.strip():
            raise EtfActivityEvaluationError("POLICY_VERSION_MISSING")
        if (
            type(self.minimum_same_group_training_samples) is not int
            or self.minimum_same_group_training_samples < 1
            or type(self.minimum_isolation_sessions) is not int
            or self.minimum_isolation_sessions < 0
        ):
            raise EtfActivityEvaluationError("POLICY_COUNTS_INVALID")


@dataclass(frozen=True, slots=True)
class EtfActivitySeries:
    """Frozen activity parameters, price index and index snapshot shared across a fold."""

    config_version: str
    benchmark_id: str
    close_version: str

    def __post_init__(self) -> None:
        """Reject anonymous series before comparing any labels."""
        if not all(v.strip() for v in (self.config_version, self.benchmark_id, self.close_version)):
            raise EtfActivityEvaluationError("SERIES_IDENTITY_INVALID")


@dataclass(frozen=True, slots=True)
class EtfActivityEvaluationFold:
    """Frozen identity, horizon, validation origins, and independent cutoffs."""

    fold_id: str
    pool_id: str
    pool_version: str
    calendar_version: str
    horizon: int
    validation_origins: LabelInterval
    validation_start_cutoff: datetime
    evaluation_cutoff: datetime
    series: EtfActivitySeries
    training_origins: tuple[int, ...]
    sessions: tuple[Session, ...]
    # One frozen price version per session. Absent prices have no usable label.
    price_version_ids: tuple[str | None, ...]


@dataclass(frozen=True, slots=True)
class EtfActivityEvaluationSample:
    """One pool judgement and return label bound to a single prediction origin."""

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
    label: SquaredReturnLabel


@dataclass(frozen=True, slots=True)
class RejectedEvaluationSample:
    """One supplied row excluded with a stable, user-visible reason code."""

    split: EvaluationSplit
    sample_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class ValidationGap:
    """One validation origin without a paired loss, including absent input rows."""

    session_index: int
    sample_id: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class PairedActivityEvaluationSample:
    """Actual label, both mean predictions, squared losses, and paired improvement."""

    sample_id: str
    session_index: int
    activity_group: ActivityGroup
    actual_label: float
    global_prediction: float
    group_prediction: float
    global_squared_error: float
    group_squared_error: float
    improvement: float


@dataclass(frozen=True, slots=True)
class EtfActivityEvaluationResult:
    """Paired validation output for exactly one frozen fold and one horizon."""

    fold_id: str
    policy_version: str
    pool_id: str
    pool_version: str
    calendar_version: str
    horizon: int
    series: EtfActivitySeries
    missing_training_origins: tuple[int, ...]
    training_sample_count: int
    training_group_counts: tuple[tuple[ActivityGroup, int], ...]
    global_training_mean: float | None
    validation_candidate_count: int
    paired_sample_count: int
    validation_gap_count: int
    mean_global_loss: float | None
    mean_group_loss: float | None
    mean_improvement: float | None
    paired_samples: tuple[PairedActivityEvaluationSample, ...]
    validation_gaps: tuple[ValidationGap, ...]
    rejections: tuple[RejectedEvaluationSample, ...]


def evaluate_etf_activity_fold(
    training: tuple[EtfActivityEvaluationSample, ...],
    validation: tuple[EtfActivityEvaluationSample, ...],
    *,
    fold: EtfActivityEvaluationFold,
    policy: EtfActivityEvaluationPolicy,
) -> EtfActivityEvaluationResult:
    """Compare global and activity-group training means on paired validation rows.

    Training labels must mature by the validation-start cutoff and pass the
    preregistered full-session isolation gate. Validation labels mature against
    ``evaluation_cutoff`` independently. Invalid fold identity, chronology, or
    point-in-time visibility rejects the call; expected evidence gaps are returned
    with stable reasons and never filled with zero.
    """
    _validate_fold(fold)
    if fold.validation_origins.calendar_version != fold.calendar_version:
        raise EtfActivityEvaluationError("CALENDAR_VERSION_MISMATCH")

    all_rows = training + validation
    _validate_rows(all_rows, fold)
    _validate_split_rows(training, validation, fold)
    supplied = {row.session_index for row in training}

    first_validation_interval = LabelInterval(
        fold.calendar_version,
        fold.validation_origins.start + 1,
        fold.validation_origins.start + fold.horizon + 1,
    )
    rejections: list[RejectedEvaluationSample] = []
    eligible_training: list[tuple[EtfActivityEvaluationSample, ActivityGroup]] = []

    for row in training:
        reason = _training_rejection_reason(row, first_validation_interval, fold, policy)
        if reason is not None:
            rejections.append(RejectedEvaluationSample("training", row.sample_id, reason))
            continue
        group = _activity_group(row.pool_activity)
        if group is None:
            rejections.append(
                RejectedEvaluationSample("training", row.sample_id, "ACTIVITY_UNKNOWN")
            )
            continue
        eligible_training.append((row, group))

    group_rows: dict[ActivityGroup, list[float]] = {
        "normal": [],
        "elevated_or_extreme": [],
    }
    for row, group in eligible_training:
        group_rows[group].append(row.label.value)
    global_training_mean = _finite_mean([row.label.value for row, _ in eligible_training])
    group_means = {group: _finite_mean(values) for group, values in group_rows.items()}

    validation_by_index = {row.session_index: row for row in validation}
    paired: list[PairedActivityEvaluationSample] = []
    gaps: list[ValidationGap] = []
    for session_index in range(fold.validation_origins.start, fold.validation_origins.stop):
        if session_index not in validation_by_index:
            _record_validation_gap(
                session_index,
                None,
                "VALIDATION_SAMPLE_MISSING",
                gaps,
                rejections,
            )
            continue
        row = validation_by_index[session_index]
        reason = _validation_rejection_reason(row, fold)
        group = _activity_group(row.pool_activity)
        if reason is not None or group is None:
            _record_validation_gap(
                session_index, row.sample_id, reason or "ACTIVITY_UNKNOWN", gaps, rejections
            )
            continue
        group_prediction = group_means[group]
        if global_training_mean is None:
            _record_validation_gap(
                session_index, row.sample_id, "GLOBAL_TRAINING_MEAN_UNAVAILABLE", gaps, rejections
            )
            continue
        if (
            group_prediction is None
            or len(group_rows[group]) < policy.minimum_same_group_training_samples
        ):
            _record_validation_gap(
                session_index, row.sample_id, "SAME_GROUP_TRAINING_INSUFFICIENT", gaps, rejections
            )
            continue

        actual = row.label.value
        global_prediction = global_training_mean
        global_error = actual - global_prediction
        group_error = actual - group_prediction
        global_loss = global_error * global_error
        group_loss = group_error * group_error
        if not math.isfinite(global_loss) or not math.isfinite(group_loss):
            _record_validation_gap(
                session_index,
                row.sample_id,
                "LOSS_NOT_FINITE",
                gaps,
                rejections,
            )
            continue
        paired.append(
            PairedActivityEvaluationSample(
                sample_id=row.sample_id,
                session_index=session_index,
                activity_group=group,
                actual_label=actual,
                global_prediction=global_prediction,
                group_prediction=group_prediction,
                global_squared_error=global_loss,
                group_squared_error=group_loss,
                improvement=global_loss - group_loss,
            )
        )

    return EtfActivityEvaluationResult(
        fold_id=fold.fold_id,
        policy_version=policy.version,
        pool_id=fold.pool_id,
        pool_version=fold.pool_version,
        calendar_version=fold.calendar_version,
        horizon=fold.horizon,
        series=fold.series,
        missing_training_origins=tuple(i for i in fold.training_origins if i not in supplied),
        training_sample_count=len(eligible_training),
        training_group_counts=(
            ("normal", len(group_rows["normal"])),
            ("elevated_or_extreme", len(group_rows["elevated_or_extreme"])),
        ),
        global_training_mean=global_training_mean,
        validation_candidate_count=len(validation),
        paired_sample_count=len(paired),
        validation_gap_count=len(gaps),
        mean_global_loss=_finite_mean([row.global_squared_error for row in paired]),
        mean_group_loss=_finite_mean([row.group_squared_error for row in paired]),
        mean_improvement=_finite_mean([row.improvement for row in paired]),
        paired_samples=tuple(paired),
        validation_gaps=tuple(gaps),
        rejections=tuple(rejections),
    )


def _validate_fold(fold: EtfActivityEvaluationFold) -> None:
    for value in (fold.validation_start_cutoff, fold.evaluation_cutoff):
        _require_aware(value)
    if (
        not fold.fold_id.strip()
        or not fold.pool_id.strip()
        or not fold.pool_version.strip()
        or not fold.calendar_version.strip()
        or type(fold.horizon) is not int
        or fold.horizon not in (1, 3, 5)
        or fold.validation_origins.start < 0
        or fold.validation_origins.stop <= fold.validation_origins.start
    ):
        raise EtfActivityEvaluationError("FOLD_IDENTITY_INVALID")
    if tuple(sorted(set(fold.training_origins))) != fold.training_origins or any(
        type(i) is not int or not 0 <= i < fold.validation_origins.start
        for i in fold.training_origins
    ):
        raise EtfActivityEvaluationError("TRAINING_PLAN_INVALID")
    if len(fold.price_version_ids) != len(fold.sessions):
        raise EtfActivityEvaluationError("PRICE_SNAPSHOT_RANGE_INVALID")
    if fold.validation_origins.stop + fold.horizon > len(fold.sessions):
        raise EtfActivityEvaluationError("FOLD_SESSION_RANGE_INVALID")
    for i, session in enumerate(fold.sessions):
        _require_aware(session.closes_at)
        if session.closes_at.astimezone(_SHANGHAI).date() != session.session_on or (
            i and session.session_on <= fold.sessions[i - 1].session_on
        ):
            raise EtfActivityEvaluationError("FOLD_SESSION_ORDER_INVALID")
    first = fold.sessions[fold.validation_origins.start]
    if fold.validation_start_cutoff != datetime.combine(first.session_on, time(18), _SHANGHAI):
        raise EtfActivityEvaluationError("FOLD_CUTOFF_INVALID")
    if fold.evaluation_cutoff < fold.validation_start_cutoff:
        raise EtfActivityEvaluationError("FOLD_CUTOFF_INVALID")


def _validate_rows(
    rows: tuple[EtfActivityEvaluationSample, ...], fold: EtfActivityEvaluationFold
) -> None:
    sample_ids: set[str] = set()
    indexes: set[int] = set()
    for row in rows:
        if not row.sample_id.strip():
            raise EtfActivityEvaluationError("SAMPLE_ID_REQUIRED")
        if row.sample_id in sample_ids:
            raise EtfActivityEvaluationError("SAMPLE_ID_DUPLICATE")
        sample_ids.add(row.sample_id)
        if row.session_index in indexes:
            raise EtfActivityEvaluationError("SESSION_INDEX_DUPLICATE")
        indexes.add(row.session_index)
        if type(row.session_index) is not int or row.session_index < 0:
            raise EtfActivityEvaluationError("SESSION_INDEX_INVALID")
        if row.pool_id != fold.pool_id:
            raise EtfActivityEvaluationError("POOL_ID_MISMATCH")
        if row.pool_version != fold.pool_version:
            raise EtfActivityEvaluationError("POOL_VERSION_MISMATCH")
        if row.label.interval.calendar_version != fold.calendar_version:
            raise EtfActivityEvaluationError("CALENDAR_VERSION_MISMATCH")
        if row.series != fold.series:
            raise EtfActivityEvaluationError("SERIES_MISMATCH")
        if row.label.knowledge_mode != "system_known":
            raise EtfActivityEvaluationError("KNOWLEDGE_MODE_MISMATCH")
        _validate_sample_clocks(row, fold)
        if row.label.origin_index != row.session_index:
            raise EtfActivityEvaluationError("LABEL_ORIGIN_MISMATCH")
        if row.label.prediction_cutoff != row.prediction_cutoff:
            raise EtfActivityEvaluationError("LABEL_PREDICTION_CUTOFF_MISMATCH")
        if (
            row.label.interval.start != row.session_index + 1
            or row.label.interval.stop != row.session_index + fold.horizon + 1
        ):
            raise EtfActivityEvaluationError("LABEL_HORIZON_MISMATCH")
        if len(row.label.source_versions) != fold.horizon + 1 or any(
            not version.strip() for version in row.label.source_versions
        ):
            raise EtfActivityEvaluationError("LABEL_SOURCE_VERSION_REQUIRED")
        if len(set(row.label.source_versions)) != len(row.label.source_versions):
            raise EtfActivityEvaluationError("LABEL_SOURCE_VERSION_DUPLICATE")
        if (
            row.label.source_versions
            != fold.price_version_ids[row.session_index : row.label.interval.stop]
        ):
            raise EtfActivityEvaluationError("LABEL_PRICE_SNAPSHOT_MISMATCH")
    ordered = sorted(rows, key=lambda row: row.session_index)
    for previous, current in zip(ordered, ordered[1:], strict=False):
        if previous.prediction_cutoff >= current.prediction_cutoff:
            raise EtfActivityEvaluationError("SAMPLE_CHRONOLOGY_INVALID")


def _validate_sample_clocks(
    row: EtfActivityEvaluationSample, fold: EtfActivityEvaluationFold
) -> None:
    clocks = (
        row.prediction_cutoff,
        row.pool_observed_through,
        row.pool_available_at,
        row.pool_first_seen_at,
        row.pool_recorded_at,
        row.label.prediction_cutoff,
        row.label.usable_at,
    )
    for value in clocks:
        _require_aware(value)
    if not row.pool_observed_through <= row.pool_first_seen_at <= row.pool_recorded_at:
        raise EtfActivityEvaluationError("POOL_CLOCK_ORDER_INVALID")
    if row.pool_observed_through > row.pool_available_at:
        raise EtfActivityEvaluationError("POOL_OBSERVATION_CLOCK_INVALID")
    if row.pool_observed_through > row.prediction_cutoff:
        raise EtfActivityEvaluationError("POOL_OBSERVATION_AFTER_PREDICTION")
    if (
        max(row.pool_available_at, row.pool_first_seen_at, row.pool_recorded_at)
        > row.prediction_cutoff
    ):
        raise EtfActivityEvaluationError("POOL_ACTIVITY_NOT_KNOWN_AT_PREDICTION")
    local = row.prediction_cutoff.astimezone(_SHANGHAI)
    if local.time() != time(18):
        raise EtfActivityEvaluationError("PREDICTION_CUTOFF_INVALID")
    end = row.session_index + fold.horizon
    if end >= len(fold.sessions):
        raise EtfActivityEvaluationError("FOLD_SESSION_RANGE_INVALID")
    session = fold.sessions[row.session_index]
    if session.session_on != local.date() or row.pool_observed_through < session.closes_at:
        raise EtfActivityEvaluationError("POOL_SESSION_MISMATCH")
    if row.label.usable_at < fold.sessions[end].closes_at:
        raise EtfActivityEvaluationError("LABEL_CLOCK_INVALID")


def _validate_split_rows(
    training: tuple[EtfActivityEvaluationSample, ...],
    validation: tuple[EtfActivityEvaluationSample, ...],
    fold: EtfActivityEvaluationFold,
) -> None:
    validation_start = fold.validation_origins.start
    validation_by_index = {row.session_index: row for row in validation}
    if validation_start in validation_by_index and (
        validation_by_index[validation_start].prediction_cutoff != fold.validation_start_cutoff
    ):
        raise EtfActivityEvaluationError("FOLD_CUTOFF_INVALID")
    allowed = set(fold.training_origins)
    for row in training:
        if row.session_index >= validation_start:
            raise EtfActivityEvaluationError("TRAINING_CROSSES_VALIDATION_BOUNDARY")
        if row.session_index not in allowed:
            raise EtfActivityEvaluationError("TRAINING_ORIGIN_OUTSIDE_PLAN")
        if row.prediction_cutoff >= fold.validation_start_cutoff:
            raise EtfActivityEvaluationError("TRAINING_CUTOFF_AFTER_VALIDATION_START")
    for row in validation:
        if not validation_start <= row.session_index < fold.validation_origins.stop:
            raise EtfActivityEvaluationError("VALIDATION_ORIGIN_OUTSIDE_SEGMENT")
        if row.prediction_cutoff < fold.validation_start_cutoff:
            raise EtfActivityEvaluationError("VALIDATION_CUTOFF_BEFORE_SEGMENT")
        if row.prediction_cutoff >= fold.evaluation_cutoff:
            raise EtfActivityEvaluationError("VALIDATION_CUTOFF_AFTER_EVALUATION")


def _training_rejection_reason(
    row: EtfActivityEvaluationSample,
    first_validation_interval: LabelInterval,
    fold: EtfActivityEvaluationFold,
    policy: EtfActivityEvaluationPolicy,
) -> str | None:
    if row.label.usable_at > fold.validation_start_cutoff:
        return "TRAINING_LABEL_NOT_MATURE_AT_CUTOFF"
    if row.pool_activity.status != "complete":
        return "POOL_NOT_COMPLETE"
    if not _valid_label_value(row.label.value):
        return "LABEL_VALUE_INVALID"
    gap = first_validation_interval.start - row.label.interval.stop
    if gap < policy.minimum_isolation_sessions:
        return "TRAINING_PURGE_GAP"
    return None


def _validation_rejection_reason(
    row: EtfActivityEvaluationSample, fold: EtfActivityEvaluationFold
) -> str | None:
    if row.pool_activity.status != "complete":
        return "POOL_NOT_COMPLETE"
    if row.label.usable_at > fold.evaluation_cutoff:
        return "VALIDATION_LABEL_UNMATURED"
    if not _valid_label_value(row.label.value):
        return "LABEL_VALUE_INVALID"
    return None


def _activity_group(pool_activity: PoolActivity) -> ActivityGroup | None:
    if pool_activity.activity == "normal":
        return "normal"
    if pool_activity.activity in ("elevated", "extreme"):
        return "elevated_or_extreme"
    return None


def _valid_label_value(value: float) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _finite_mean(values: list[float]) -> float | None:
    if not values:
        return None
    count = len(values)
    mean = math.fsum(value / count for value in values)
    return mean if math.isfinite(mean) else None


def _record_validation_gap(
    session_index: int,
    sample_id: str | None,
    reason: str,
    gaps: list[ValidationGap],
    rejections: list[RejectedEvaluationSample],
) -> None:
    gap_sample_id = sample_id if sample_id is not None else f"session-{session_index}"
    gaps.append(ValidationGap(session_index, sample_id, reason))
    rejections.append(RejectedEvaluationSample("validation", gap_sample_id, reason))


def _require_aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise EtfActivityEvaluationError("TIMEZONE_REQUIRED")
