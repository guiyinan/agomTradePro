"""Strict typed canonical codec for R2 trial and monitoring ledgers."""

from __future__ import annotations

from enum import Enum
from typing import TypeVar

from apps.research.application.r2_market_structure_trial_monitoring import (
    R2ExplanatoryTrialEvaluationEvidence,
    R2MonitoringEvaluationEvidence,
)
from apps.research.domain.r2_market_structure_trial_monitoring import (
    R2AuditExplanatoryOutcome,
    R2AuditMetric,
    R2CanonicalPublicationEvidence,
    R2CyclePITEvidence,
    R2EvidenceRef,
    R2ExpectedPeriod,
    R2ExpectedSeriesPeriodEntry,
    R2ExplanatoryMetricKey,
    R2ExplanatoryTrialAssessment,
    R2HolmAdjustedPValue,
    R2MarketCycleDefinition,
    R2MarketStructureTrialPolicy,
    R2MeasureKind,
    R2MeasureSemantic,
    R2MetricRule,
    R2MonitoringAssessment,
    R2MonitoringMetricObservation,
    R2MonitoringRawFact,
    R2MonitoringStatus,
    R2MultipleTestingRule,
    R2PublicationKind,
    R2PublicationProjectionSeal,
    R2PublicationRef,
    R2SeriesPeriodSample,
    R2ThresholdDirection,
    R2TrialBlockerCode,
    R2TrialStatus,
)
from apps.research.infrastructure._typed_json_codec import _MonitoringJsonCodec

_T = TypeVar("_T")


class R2TrialMonitoringCodecError(ValueError):
    """Persisted R2 evidence is incomplete, malformed, or noncanonical."""


_DATACLASS_TYPES: tuple[type[object], ...] = (
    R2EvidenceRef,
    R2PublicationRef,
    R2PublicationProjectionSeal,
    R2MeasureSemantic,
    R2ExpectedPeriod,
    R2ExpectedSeriesPeriodEntry,
    R2MarketCycleDefinition,
    R2MetricRule,
    R2MultipleTestingRule,
    R2MarketStructureTrialPolicy,
    R2CanonicalPublicationEvidence,
    R2SeriesPeriodSample,
    R2CyclePITEvidence,
    R2AuditMetric,
    R2AuditExplanatoryOutcome,
    R2HolmAdjustedPValue,
    R2ExplanatoryTrialAssessment,
    R2MonitoringMetricObservation,
    R2MonitoringRawFact,
    R2MonitoringAssessment,
    R2ExplanatoryTrialEvaluationEvidence,
    R2MonitoringEvaluationEvidence,
)
_DATACLASS_REGISTRY = {item.__name__: item for item in _DATACLASS_TYPES}
_ENUM_TYPES: tuple[type[Enum], ...] = (
    R2ExplanatoryMetricKey,
    R2MeasureKind,
    R2MonitoringStatus,
    R2PublicationKind,
    R2ThresholdDirection,
    R2TrialBlockerCode,
    R2TrialStatus,
)
_ENUM_REGISTRY = {item.__name__: item for item in _ENUM_TYPES}
_CODEC = _MonitoringJsonCodec(
    label="R2",
    error=R2TrialMonitoringCodecError,
    records=_DATACLASS_REGISTRY,
    enums=_ENUM_REGISTRY,
    record_label="dataclass",
)


def encode_r2_trial_evidence(
    evidence: R2ExplanatoryTrialEvaluationEvidence,
) -> dict[str, object]:
    """Encode one complete, live-validated explanatory trial graph."""

    try:
        if type(evidence) is not R2ExplanatoryTrialEvaluationEvidence:
            raise TypeError("trial evidence type differs")
        validated = evidence.validated_copy()
        return _encode_envelope("research-r2-explanatory-trial-evidence.v1", validated)
    except (AttributeError, TypeError, ValueError) as error:
        raise R2TrialMonitoringCodecError("invalid R2 trial evidence") from error


def decode_r2_trial_evidence(payload: object) -> R2ExplanatoryTrialEvaluationEvidence:
    """Strictly restore and replay a complete explanatory trial graph."""

    result = _decode_envelope(
        payload,
        schema="research-r2-explanatory-trial-evidence.v1",
        expected_type=R2ExplanatoryTrialEvaluationEvidence,
    )
    try:
        return result.validated_copy()
    except (AttributeError, TypeError, ValueError) as error:
        raise R2TrialMonitoringCodecError("R2 trial evidence replay failed") from error


def encode_r2_monitoring_evidence(
    evidence: R2MonitoringEvaluationEvidence,
) -> dict[str, object]:
    """Encode one complete, live-validated monitoring graph."""

    try:
        if type(evidence) is not R2MonitoringEvaluationEvidence:
            raise TypeError("monitoring evidence type differs")
        validated = evidence.validated_copy()
        return _encode_envelope("research-r2-monitoring-evidence.v1", validated)
    except (AttributeError, TypeError, ValueError) as error:
        raise R2TrialMonitoringCodecError("invalid R2 monitoring evidence") from error


def decode_r2_monitoring_evidence(payload: object) -> R2MonitoringEvaluationEvidence:
    """Strictly restore and replay a complete monitoring graph."""

    result = _decode_envelope(
        payload,
        schema="research-r2-monitoring-evidence.v1",
        expected_type=R2MonitoringEvaluationEvidence,
    )
    try:
        return result.validated_copy()
    except (AttributeError, TypeError, ValueError) as error:
        raise R2TrialMonitoringCodecError("R2 monitoring evidence replay failed") from error


def encode_r2_monitoring_fact(fact: R2MonitoringRawFact) -> dict[str, object]:
    """Encode one exact owner raw fact for an assessment-scoped row."""

    return _encode_envelope("research-r2-monitoring-fact.v1", fact)


def decode_r2_monitoring_fact(payload: object) -> R2MonitoringRawFact:
    """Strictly restore one exact monitoring raw fact."""

    return _decode_envelope(
        payload,
        schema="research-r2-monitoring-fact.v1",
        expected_type=R2MonitoringRawFact,
    )


def encode_r2_trial_policy(
    policy: R2MarketStructureTrialPolicy,
) -> dict[str, object]:
    """Encode one complete Phase-A policy after replaying its live seal."""

    try:
        if type(policy) is not R2MarketStructureTrialPolicy:
            raise TypeError("R2 trial policy type differs")
        expected_hash = policy.content_hash
        R2MarketStructureTrialPolicy.__post_init__(policy)
        if policy.content_hash != expected_hash:
            raise ValueError("R2 trial policy live seal differs")
        return _encode_envelope("research-r2-trial-policy.v1", policy)
    except (AttributeError, TypeError, ValueError) as error:
        raise R2TrialMonitoringCodecError("invalid R2 trial policy") from error


def decode_r2_trial_policy(payload: object) -> R2MarketStructureTrialPolicy:
    """Strictly restore the existing Phase-A policy factory and computed seal."""

    result = _decode_envelope(
        payload,
        schema="research-r2-trial-policy.v1",
        expected_type=R2MarketStructureTrialPolicy,
    )
    try:
        expected_hash = result.content_hash
        R2MarketStructureTrialPolicy.__post_init__(result)
        if result.content_hash != expected_hash:
            raise ValueError("R2 trial policy live seal differs")
        return result
    except (AttributeError, TypeError, ValueError) as error:
        raise R2TrialMonitoringCodecError("R2 trial policy replay failed") from error


def _encode_envelope(schema: str, value: object) -> dict[str, object]:
    return {"schema": schema, "value": _CODEC.encode(value)}


def _decode_envelope(
    payload: object,
    *,
    schema: str,
    expected_type: type[_T],
) -> _T:
    envelope = _CODEC.strict_object(payload, {"schema", "value"}, "R2 codec envelope")
    if envelope["schema"] != schema:
        raise R2TrialMonitoringCodecError("R2 trial monitoring codec schema mismatch")
    try:
        decoded = _CODEC.decode(envelope["value"])
    except R2TrialMonitoringCodecError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise R2TrialMonitoringCodecError("R2 typed restore failed") from error
    if type(decoded) is not expected_type:
        raise R2TrialMonitoringCodecError("R2 codec restored the wrong type")
    restored = decoded
    if _encode_envelope(schema, restored) != envelope:
        raise R2TrialMonitoringCodecError("R2 payload is not canonical")
    return restored


__all__ = [
    "R2TrialMonitoringCodecError",
    "decode_r2_trial_policy",
    "decode_r2_monitoring_evidence",
    "decode_r2_monitoring_fact",
    "decode_r2_trial_evidence",
    "encode_r2_monitoring_evidence",
    "encode_r2_monitoring_fact",
    "encode_r2_trial_policy",
    "encode_r2_trial_evidence",
]
