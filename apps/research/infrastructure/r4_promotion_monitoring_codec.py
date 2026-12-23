"""Strict typed canonical JSON codec for R4 monitoring ledgers."""

from __future__ import annotations

from enum import Enum
from typing import TypeVar

from apps.research.application.r4_promotion_monitoring_persistence import (
    R4MonitoringAssessmentRef,
    R4MonitoringAuditEntry,
)
from apps.research.domain.r4_promotion_decision import R4PromotionDecision
from apps.research.domain.r4_promotion_evidence import (
    R4PromotionR3AttestationEvidence,
)
from apps.research.domain.r4_promotion_monitoring import (
    R4MonitoringAssessment,
    R4MonitoringAssessmentStatus,
    R4MonitoringBlockerCode,
    R4MonitoringMetricKey,
    R4MonitoringMetricObservation,
    R4MonitoringMetricResult,
    R4MonitoringObservation,
    R4MonitoringPeriodCalendar,
    R4MonitoringPeriodEntry,
    R4MonitoringPolicy,
    R4MonitoringThreshold,
    R4MonitoringThresholdDirection,
)
from apps.research.domain.r4_promotion_record_seal import (
    R4PromotionPortfolioRecordSeal,
)
from apps.research.infrastructure._typed_json_codec import _MonitoringJsonCodec
from apps.research.infrastructure.r4_promotion_codec import (
    _DATACLASS_TYPES as _PROMOTION_DATACLASS_TYPES,
)
from apps.research.infrastructure.r4_promotion_codec import _ENUM_TYPES as _PROMOTION_ENUM_TYPES

_T = TypeVar("_T")


class R4MonitoringCodecError(ValueError):
    """Persisted R4 monitoring JSON is incomplete or noncanonical."""


_MONITORING_DATACLASS_TYPES: tuple[type[object], ...] = (
    R4MonitoringAssessmentRef,
    R4MonitoringAuditEntry,
    R4MonitoringPeriodEntry,
    R4MonitoringPeriodCalendar,
    R4MonitoringThreshold,
    R4MonitoringPolicy,
    R4MonitoringMetricObservation,
    R4MonitoringObservation,
    R4MonitoringMetricResult,
    R4MonitoringAssessment,
)
_DATACLASS_REGISTRY = {
    item.__name__: item for item in (*_PROMOTION_DATACLASS_TYPES, *_MONITORING_DATACLASS_TYPES)
}
_MONITORING_ENUM_TYPES: tuple[type[Enum], ...] = (
    R4MonitoringMetricKey,
    R4MonitoringThresholdDirection,
    R4MonitoringAssessmentStatus,
    R4MonitoringBlockerCode,
)
_ENUM_REGISTRY = {item.__name__: item for item in (*_PROMOTION_ENUM_TYPES, *_MONITORING_ENUM_TYPES)}
_CODEC = _MonitoringJsonCodec(
    label="R4 monitoring",
    error=R4MonitoringCodecError,
    records=_DATACLASS_REGISTRY,
    enums=_ENUM_REGISTRY,
)


def encode_r4_monitoring_active_decision(
    decision: R4PromotionDecision,
) -> dict[str, object]:
    """Encode the exact active R4 decision owner object."""

    return _encode_envelope("research-r4-monitoring-active-decision.v1", decision)


def decode_r4_monitoring_active_decision(payload: object) -> R4PromotionDecision:
    """Strictly restore and validate the exact active decision."""

    return _decode_envelope(
        payload,
        schema="research-r4-monitoring-active-decision.v1",
        expected_type=R4PromotionDecision,
    )


def encode_r4_monitoring_portfolio_result(
    result: R4PromotionPortfolioRecordSeal,
) -> dict[str, object]:
    """Encode the exact Portfolio-owned result projection."""

    return _encode_envelope("research-r4-monitoring-portfolio-result.v1", result)


def decode_r4_monitoring_portfolio_result(
    payload: object,
) -> R4PromotionPortfolioRecordSeal:
    """Strictly restore and validate the Portfolio result projection."""

    return _decode_envelope(
        payload,
        schema="research-r4-monitoring-portfolio-result.v1",
        expected_type=R4PromotionPortfolioRecordSeal,
    )


def encode_r4_monitoring_r3_attestation(
    evidence: R4PromotionR3AttestationEvidence,
) -> dict[str, object]:
    """Encode the exact R3 owner attestation projection."""

    return _encode_envelope("research-r4-monitoring-r3-attestation.v1", evidence)


def decode_r4_monitoring_r3_attestation(
    payload: object,
) -> R4PromotionR3AttestationEvidence:
    """Strictly restore and validate the R3 owner attestation projection."""

    return _decode_envelope(
        payload,
        schema="research-r4-monitoring-r3-attestation.v1",
        expected_type=R4PromotionR3AttestationEvidence,
    )


def encode_r4_monitoring_policy(policy: R4MonitoringPolicy) -> dict[str, object]:
    """Encode one exact Research monitoring policy."""

    return _encode_envelope("research-r4-monitoring-policy-codec.v1", policy)


def decode_r4_monitoring_policy(payload: object) -> R4MonitoringPolicy:
    """Strictly restore and live-revalidate one monitoring policy."""

    policy = _decode_envelope(
        payload,
        schema="research-r4-monitoring-policy-codec.v1",
        expected_type=R4MonitoringPolicy,
    )
    try:
        validated = policy.validated_copy()
    except (AttributeError, TypeError, ValueError) as error:
        raise R4MonitoringCodecError("R4 monitoring policy validation failed") from error
    if validated != policy:
        raise R4MonitoringCodecError("R4 monitoring policy seal differs after validation")
    return policy


def encode_r4_monitoring_period_calendar(
    calendar: R4MonitoringPeriodCalendar,
) -> dict[str, object]:
    """Encode one canonical owner-recorded period calendar."""

    return _encode_envelope("research-r4-monitoring-period-calendar-codec.v1", calendar)


def decode_r4_monitoring_period_calendar(
    payload: object,
) -> R4MonitoringPeriodCalendar:
    """Strictly restore one canonical owner-recorded period calendar."""

    return _decode_envelope(
        payload,
        schema="research-r4-monitoring-period-calendar-codec.v1",
        expected_type=R4MonitoringPeriodCalendar,
    )


def encode_r4_monitoring_observation(
    observation: R4MonitoringObservation,
) -> dict[str, object]:
    """Encode one exact owner raw-fact observation."""

    return _encode_envelope("research-r4-monitoring-observation-codec.v1", observation)


def decode_r4_monitoring_observation(payload: object) -> R4MonitoringObservation:
    """Strictly restore one exact owner raw-fact observation."""

    return _decode_envelope(
        payload,
        schema="research-r4-monitoring-observation-codec.v1",
        expected_type=R4MonitoringObservation,
    )


def encode_r4_monitoring_assessment(
    assessment: R4MonitoringAssessment,
) -> dict[str, object]:
    """Encode one locally recomputed, research-only assessment."""

    return _encode_envelope("research-r4-monitoring-assessment-codec.v1", assessment)


def decode_r4_monitoring_assessment(payload: object) -> R4MonitoringAssessment:
    """Strictly restore one locally recomputed assessment."""

    return _decode_envelope(
        payload,
        schema="research-r4-monitoring-assessment-codec.v1",
        expected_type=R4MonitoringAssessment,
    )


def encode_r4_monitoring_audit_entry(
    entry: R4MonitoringAuditEntry,
) -> dict[str, object]:
    """Encode one immutable internal-audit snapshot entry."""

    return _encode_envelope("research-r4-monitoring-audit-entry-codec.v1", entry)


def decode_r4_monitoring_audit_entry(payload: object) -> R4MonitoringAuditEntry:
    """Strictly restore one immutable internal-audit snapshot entry."""

    return _decode_envelope(
        payload,
        schema="research-r4-monitoring-audit-entry-codec.v1",
        expected_type=R4MonitoringAuditEntry,
    )


def _encode_envelope(schema: str, value: object) -> dict[str, object]:
    return {"schema": schema, "value": _CODEC.encode(value)}


def _decode_envelope(
    payload: object,
    *,
    schema: str,
    expected_type: type[_T],
) -> _T:
    envelope = _CODEC.strict_object(payload, {"schema", "value"}, "R4 monitoring codec envelope")
    if envelope["schema"] != schema:
        raise R4MonitoringCodecError("R4 monitoring codec schema mismatch")
    try:
        decoded = _CODEC.decode(envelope["value"])
    except R4MonitoringCodecError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise R4MonitoringCodecError("R4 monitoring typed restore failed") from error
    if type(decoded) is not expected_type:
        raise R4MonitoringCodecError("R4 monitoring codec restored the wrong type")
    restored = decoded
    if _encode_envelope(schema, restored) != envelope:
        raise R4MonitoringCodecError("R4 monitoring payload is not canonical")
    return restored


__all__ = [
    "R4MonitoringCodecError",
    "decode_r4_monitoring_active_decision",
    "decode_r4_monitoring_assessment",
    "decode_r4_monitoring_audit_entry",
    "decode_r4_monitoring_observation",
    "decode_r4_monitoring_period_calendar",
    "decode_r4_monitoring_policy",
    "decode_r4_monitoring_portfolio_result",
    "decode_r4_monitoring_r3_attestation",
    "encode_r4_monitoring_active_decision",
    "encode_r4_monitoring_assessment",
    "encode_r4_monitoring_audit_entry",
    "encode_r4_monitoring_observation",
    "encode_r4_monitoring_period_calendar",
    "encode_r4_monitoring_policy",
    "encode_r4_monitoring_portfolio_result",
    "encode_r4_monitoring_r3_attestation",
]
