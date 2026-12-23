"""Strict typed canonical JSON codec for R5 monitoring ledgers."""

from __future__ import annotations

from enum import Enum
from typing import TypeVar

from apps.research.application.r5_relative_value_monitoring_persistence import (
    R5MonitoringAssessmentRef,
    R5MonitoringAuditEntry,
)
from apps.research.domain.r5_relative_value_monitoring import (
    R5MonitoringAssessmentStatus,
    R5MonitoringBlockerCode,
    R5MonitoringMetricResult,
    R5PostPromotionMonitoringAssessment,
)
from apps.research.domain.r5_relative_value_monitoring_contracts import (
    R5MonitoringActiveLifecycle,
    R5MonitoringCalendar,
    R5MonitoringFixedIncomeEvidence,
    R5MonitoringMetric,
    R5MonitoringMetricKey,
    R5MonitoringMetricUnit,
    R5MonitoringPeriodEntry,
    R5MonitoringPolicy,
    R5MonitoringTarget,
    R5MonitoringThreshold,
    R5MonitoringThresholdDirection,
)
from apps.research.domain.r5_relative_value_monitoring_facts import (
    R5MonitoringPortfolioSourceProjection,
    R5PostPromotionMonitoringFact,
)
from apps.research.domain.r5_relative_value_monitoring_owners import (
    R5MonitoringOwnerRef,
    R5MonitoringOwnerRole,
)
from apps.research.infrastructure._typed_json_codec import _MonitoringJsonCodec

_T = TypeVar("_T")


class R5MonitoringCodecError(ValueError):
    """Persisted R5 monitoring JSON is incomplete or noncanonical."""


_MONITORING_DATACLASS_TYPES: tuple[type[object], ...] = (
    R5MonitoringAssessmentRef,
    R5MonitoringAuditEntry,
    R5MonitoringOwnerRef,
    R5MonitoringPeriodEntry,
    R5MonitoringCalendar,
    R5MonitoringActiveLifecycle,
    R5MonitoringFixedIncomeEvidence,
    R5MonitoringTarget,
    R5MonitoringMetric,
    R5MonitoringThreshold,
    R5MonitoringPolicy,
    R5MonitoringPortfolioSourceProjection,
    R5PostPromotionMonitoringFact,
    R5MonitoringMetricResult,
    R5PostPromotionMonitoringAssessment,
)
_DATACLASS_REGISTRY = {item.__name__: item for item in _MONITORING_DATACLASS_TYPES}
_MONITORING_ENUM_TYPES: tuple[type[Enum], ...] = (
    R5MonitoringOwnerRole,
    R5MonitoringMetricKey,
    R5MonitoringMetricUnit,
    R5MonitoringThresholdDirection,
    R5MonitoringAssessmentStatus,
    R5MonitoringBlockerCode,
)
_ENUM_REGISTRY = {item.__name__: item for item in _MONITORING_ENUM_TYPES}
_CODEC = _MonitoringJsonCodec(
    label="R5 monitoring",
    error=R5MonitoringCodecError,
    records=_DATACLASS_REGISTRY,
    enums=_ENUM_REGISTRY,
)


def encode_r5_monitoring_active_lifecycle(
    lifecycle: R5MonitoringActiveLifecycle,
) -> dict[str, object]:
    """Encode the exact active R5 lifecycle projection."""

    return _encode_envelope("research-r5-monitoring-active-lifecycle.v1", lifecycle)


def decode_r5_monitoring_active_lifecycle(payload: object) -> R5MonitoringActiveLifecycle:
    """Strictly restore and validate the exact active lifecycle."""

    return _decode_envelope(
        payload,
        schema="research-r5-monitoring-active-lifecycle.v1",
        expected_type=R5MonitoringActiveLifecycle,
    )


def encode_r5_monitoring_fixed_income(
    evidence: R5MonitoringFixedIncomeEvidence,
) -> dict[str, object]:
    """Encode the exact fixed-income result and owner-seal projection."""

    return _encode_envelope("research-r5-monitoring-fixed-income.v1", evidence)


def decode_r5_monitoring_fixed_income(
    payload: object,
) -> R5MonitoringFixedIncomeEvidence:
    """Strictly restore and validate the fixed-income projection."""

    return _decode_envelope(
        payload,
        schema="research-r5-monitoring-fixed-income.v1",
        expected_type=R5MonitoringFixedIncomeEvidence,
    )


def encode_r5_monitoring_policy(policy: R5MonitoringPolicy) -> dict[str, object]:
    """Encode one exact Research monitoring policy."""

    return _encode_envelope("research-r5-monitoring-policy-codec.v1", policy)


def decode_r5_monitoring_policy(payload: object) -> R5MonitoringPolicy:
    """Strictly restore and live-revalidate one monitoring policy."""

    policy = _decode_envelope(
        payload,
        schema="research-r5-monitoring-policy-codec.v1",
        expected_type=R5MonitoringPolicy,
    )
    try:
        validated = policy.validated_copy()
    except (AttributeError, TypeError, ValueError) as error:
        raise R5MonitoringCodecError("R5 monitoring policy validation failed") from error
    if validated != policy:
        raise R5MonitoringCodecError("R5 monitoring policy seal differs after validation")
    return policy


def encode_r5_monitoring_period_calendar(
    calendar: R5MonitoringCalendar,
) -> dict[str, object]:
    """Encode one canonical owner-recorded period calendar."""

    return _encode_envelope("research-r5-monitoring-period-calendar-codec.v1", calendar)


def decode_r5_monitoring_period_calendar(
    payload: object,
) -> R5MonitoringCalendar:
    """Strictly restore one canonical owner-recorded period calendar."""

    return _decode_envelope(
        payload,
        schema="research-r5-monitoring-period-calendar-codec.v1",
        expected_type=R5MonitoringCalendar,
    )


def encode_r5_monitoring_fact(
    fact: R5PostPromotionMonitoringFact,
) -> dict[str, object]:
    """Encode one exact independent Portfolio raw fact."""

    return _encode_envelope("research-r5-monitoring-fact-codec.v1", fact)


def decode_r5_monitoring_fact(payload: object) -> R5PostPromotionMonitoringFact:
    """Strictly restore one exact independent Portfolio raw fact."""

    return _decode_envelope(
        payload,
        schema="research-r5-monitoring-fact-codec.v1",
        expected_type=R5PostPromotionMonitoringFact,
    )


def encode_r5_monitoring_assessment(
    assessment: R5PostPromotionMonitoringAssessment,
) -> dict[str, object]:
    """Encode one locally recomputed, research-only assessment."""

    return _encode_envelope("research-r5-monitoring-assessment-codec.v1", assessment)


def decode_r5_monitoring_assessment(payload: object) -> R5PostPromotionMonitoringAssessment:
    """Strictly restore one locally recomputed assessment."""

    return _decode_envelope(
        payload,
        schema="research-r5-monitoring-assessment-codec.v1",
        expected_type=R5PostPromotionMonitoringAssessment,
    )


def encode_r5_monitoring_audit_entry(
    entry: R5MonitoringAuditEntry,
) -> dict[str, object]:
    """Encode one immutable internal-audit snapshot entry."""

    return _encode_envelope("research-r5-monitoring-audit-entry-codec.v1", entry)


def decode_r5_monitoring_audit_entry(payload: object) -> R5MonitoringAuditEntry:
    """Strictly restore one immutable internal-audit snapshot entry."""

    return _decode_envelope(
        payload,
        schema="research-r5-monitoring-audit-entry-codec.v1",
        expected_type=R5MonitoringAuditEntry,
    )


def _encode_envelope(schema: str, value: object) -> dict[str, object]:
    return {"schema": schema, "value": _CODEC.encode(value)}


def _decode_envelope(
    payload: object,
    *,
    schema: str,
    expected_type: type[_T],
) -> _T:
    envelope = _CODEC.strict_object(payload, {"schema", "value"}, "R5 monitoring codec envelope")
    if envelope["schema"] != schema:
        raise R5MonitoringCodecError("R5 monitoring codec schema mismatch")
    try:
        decoded = _CODEC.decode(envelope["value"])
    except R5MonitoringCodecError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise R5MonitoringCodecError("R5 monitoring typed restore failed") from error
    if type(decoded) is not expected_type:
        raise R5MonitoringCodecError("R5 monitoring codec restored the wrong type")
    restored = decoded
    if _encode_envelope(schema, restored) != envelope:
        raise R5MonitoringCodecError("R5 monitoring payload is not canonical")
    return restored


__all__ = [
    "R5MonitoringCodecError",
    "decode_r5_monitoring_active_lifecycle",
    "decode_r5_monitoring_assessment",
    "decode_r5_monitoring_audit_entry",
    "decode_r5_monitoring_fact",
    "decode_r5_monitoring_fixed_income",
    "decode_r5_monitoring_period_calendar",
    "decode_r5_monitoring_policy",
    "encode_r5_monitoring_active_lifecycle",
    "encode_r5_monitoring_assessment",
    "encode_r5_monitoring_audit_entry",
    "encode_r5_monitoring_fact",
    "encode_r5_monitoring_fixed_income",
    "encode_r5_monitoring_period_calendar",
    "encode_r5_monitoring_policy",
]
