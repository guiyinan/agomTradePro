"""Strict typed canonical JSON codec for Research R1 promotion ledgers."""

from __future__ import annotations

from enum import Enum
from typing import TypeVar

from apps.research.application.r1_forecast_promotion import (
    ExactR1LifecycleAuthorizationEvidence,
    R1ForecastPromotionDecisionBundle,
    R1PromotionDecisionReceipt,
    R1PromotionLifecycleEventBundle,
    R1PromotionVersionRef,
)
from apps.research.domain.r1_forecast_promotion import (
    R1ForecastPromotionDecision,
    R1ForecastPromotionPolicy,
    R1ForecastTrialPromotionSeal,
    R1PromotionDecisionIdentity,
    R1PromotionDecisionOutcome,
    R1PromotionForecastIdentity,
    R1PromotionGateCode,
    R1PromotionInvalidationEvidence,
    R1PromotionLifecycleAuthorization,
    R1PromotionLifecycleEvent,
    R1PromotionLifecycleEventType,
    R1PromotionMetricEvidence,
    R1PromotionPolicyGateOutcome,
    R1PromotionPolicyStatus,
    R1PromotionScope,
    R1PromotionTrialState,
)
from apps.research.infrastructure._typed_json_codec import _TypedJsonCodec

_T = TypeVar("_T")


class R1PromotionCodecError(ValueError):
    """Raised when persisted JSON is incomplete, noncanonical or substituted."""


_DATACLASS_TYPES: tuple[type[object], ...] = (
    R1PromotionVersionRef,
    R1PromotionScope,
    R1ForecastPromotionPolicy,
    R1PromotionForecastIdentity,
    R1PromotionMetricEvidence,
    R1PromotionInvalidationEvidence,
    R1ForecastTrialPromotionSeal,
    R1PromotionPolicyGateOutcome,
    R1ForecastPromotionDecision,
    R1PromotionDecisionReceipt,
    R1ForecastPromotionDecisionBundle,
    R1PromotionDecisionIdentity,
    R1PromotionLifecycleAuthorization,
    ExactR1LifecycleAuthorizationEvidence,
    R1PromotionLifecycleEvent,
    R1PromotionLifecycleEventBundle,
)
_ENUM_TYPES: tuple[type[Enum], ...] = (
    R1PromotionPolicyStatus,
    R1PromotionTrialState,
    R1PromotionDecisionOutcome,
    R1PromotionGateCode,
    R1PromotionLifecycleEventType,
)
_CODEC = _TypedJsonCodec(
    label="R1 promotion",
    error=R1PromotionCodecError,
    records={item.__name__: item for item in _DATACLASS_TYPES},
    enums={item.__name__: item for item in _ENUM_TYPES},
)


def encode_r1_promotion_policy(policy: R1ForecastPromotionPolicy) -> dict[str, object]:
    """Encode one exact policy into canonical tagged JSON."""

    return _encode_envelope("research-r1-promotion-policy-codec.v1", policy)


def decode_r1_promotion_policy(payload: object) -> R1ForecastPromotionPolicy:
    """Restore and fully validate one exact policy."""

    return _decode_envelope(
        payload,
        schema="research-r1-promotion-policy-codec.v1",
        expected_type=R1ForecastPromotionPolicy,
    )


def encode_r1_promotion_decision_bundle(
    bundle: R1ForecastPromotionDecisionBundle,
) -> dict[str, object]:
    """Encode an atomic decision/owner-receipt bundle."""

    return _encode_envelope("research-r1-promotion-decision-bundle-codec.v1", bundle)


def decode_r1_promotion_decision_bundle(
    payload: object,
) -> R1ForecastPromotionDecisionBundle:
    """Restore a fully typed decision/owner-receipt bundle."""

    return _decode_envelope(
        payload,
        schema="research-r1-promotion-decision-bundle-codec.v1",
        expected_type=R1ForecastPromotionDecisionBundle,
    )


def encode_r1_lifecycle_authorization_evidence(
    evidence: ExactR1LifecycleAuthorizationEvidence,
) -> dict[str, object]:
    """Encode exact authorization plus stable server event clocks."""

    return _encode_envelope("research-r1-lifecycle-authorization-codec.v1", evidence)


def decode_r1_lifecycle_authorization_evidence(
    payload: object,
) -> ExactR1LifecycleAuthorizationEvidence:
    """Restore exact authorization and stable server event clocks."""

    return _decode_envelope(
        payload,
        schema="research-r1-lifecycle-authorization-codec.v1",
        expected_type=ExactR1LifecycleAuthorizationEvidence,
    )


def encode_r1_lifecycle_event_bundle(
    bundle: R1PromotionLifecycleEventBundle,
) -> dict[str, object]:
    """Encode an exact lifecycle event/receipt bundle."""

    return _encode_envelope("research-r1-lifecycle-event-bundle-codec.v1", bundle)


def decode_r1_lifecycle_event_bundle(payload: object) -> R1PromotionLifecycleEventBundle:
    """Restore an exact lifecycle event/receipt bundle."""

    return _decode_envelope(
        payload,
        schema="research-r1-lifecycle-event-bundle-codec.v1",
        expected_type=R1PromotionLifecycleEventBundle,
    )


def _encode_envelope(schema: str, value: object) -> dict[str, object]:
    return {"schema": schema, "value": _CODEC.encode(value)}


def _decode_envelope(
    payload: object,
    *,
    schema: str,
    expected_type: type[_T],
) -> _T:
    envelope = _CODEC.strict_object(payload, {"schema", "value"}, "codec envelope")
    if envelope["schema"] != schema:
        raise R1PromotionCodecError("R1 promotion codec schema mismatch")
    try:
        decoded = _CODEC.decode(envelope["value"])
    except R1PromotionCodecError:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise R1PromotionCodecError("R1 promotion typed restore failed") from error
    if type(decoded) is not expected_type:
        raise R1PromotionCodecError("R1 promotion codec restored the wrong type")
    restored = decoded
    if _encode_envelope(schema, restored) != envelope:
        raise R1PromotionCodecError("R1 promotion payload is not canonical")
    return restored


__all__ = [
    "R1PromotionCodecError",
    "decode_r1_lifecycle_authorization_evidence",
    "decode_r1_lifecycle_event_bundle",
    "decode_r1_promotion_decision_bundle",
    "decode_r1_promotion_policy",
    "encode_r1_lifecycle_authorization_evidence",
    "encode_r1_lifecycle_event_bundle",
    "encode_r1_promotion_decision_bundle",
    "encode_r1_promotion_policy",
]
