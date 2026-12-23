"""Strict typed canonical JSON codec for Research R4 promotion ledgers."""

from __future__ import annotations

from enum import Enum
from typing import TypeVar

from apps.portfolio.domain.macro_factor_risk import MacroRiskCandidateKind
from apps.research.application.r4_promotion_decision import (
    R4PromotionDecisionBundle,
    R4PromotionDecisionReceipt,
    R4PromotionVersionRef,
)
from apps.research.application.r4_promotion_lifecycle_evidence import (
    ExactR4LifecycleAuthorizationEvidence,
    R4PromotionLifecycleEventBundle,
)
from apps.research.domain.r4_promotion_decision import (
    R4PromotionDecision,
    R4PromotionDecisionOutcome,
    R4PromotionGateCode,
    R4PromotionGateOutcome,
    R4RelativeMethodEvidence,
)
from apps.research.domain.r4_promotion_evidence import (
    R4PromotionMethodSummaryEvidence,
    R4PromotionR3AttestationEvidence,
    R4PromotionWindowEvidence,
    R4PromotionWindowMetricEvidence,
)
from apps.research.domain.r4_promotion_lifecycle import (
    R4PromotionDecisionIdentity,
    R4PromotionLifecycleAuthorization,
    R4PromotionLifecycleEvent,
    R4PromotionLifecycleEventType,
)
from apps.research.domain.r4_promotion_record_seal import R4PromotionPortfolioRecordSeal
from apps.research.domain.r4_promotion_scope_policy import (
    R4PromotionPolicy,
    R4PromotionPolicyStatus,
    R4PromotionScope,
    R4PromotionStudyRegistration,
)
from apps.research.domain.r4_promotion_trial import (
    R4PromotionTrialSeal,
    R4PromotionTrialState,
)
from apps.research.infrastructure._typed_json_codec import _TypedJsonCodec

_T = TypeVar("_T")


class R4PromotionCodecError(ValueError):
    """Raised when persisted R4 JSON is incomplete or noncanonical."""


_DATACLASS_TYPES: tuple[type[object], ...] = (
    R4PromotionVersionRef,
    R4PromotionScope,
    R4PromotionStudyRegistration,
    R4PromotionPolicy,
    R4PromotionR3AttestationEvidence,
    R4PromotionWindowEvidence,
    R4PromotionWindowMetricEvidence,
    R4PromotionMethodSummaryEvidence,
    R4PromotionPortfolioRecordSeal,
    R4PromotionTrialSeal,
    R4RelativeMethodEvidence,
    R4PromotionGateOutcome,
    R4PromotionDecision,
    R4PromotionDecisionReceipt,
    R4PromotionDecisionBundle,
    R4PromotionDecisionIdentity,
    R4PromotionLifecycleAuthorization,
    ExactR4LifecycleAuthorizationEvidence,
    R4PromotionLifecycleEvent,
    R4PromotionLifecycleEventBundle,
)
_ENUM_TYPES: tuple[type[Enum], ...] = (
    MacroRiskCandidateKind,
    R4PromotionPolicyStatus,
    R4PromotionTrialState,
    R4PromotionDecisionOutcome,
    R4PromotionGateCode,
    R4PromotionLifecycleEventType,
)
_CODEC = _TypedJsonCodec(
    label="R4 promotion",
    error=R4PromotionCodecError,
    records={item.__name__: item for item in _DATACLASS_TYPES},
    enums={item.__name__: item for item in _ENUM_TYPES},
)


def encode_r4_promotion_policy(policy: R4PromotionPolicy) -> dict[str, object]:
    """Encode one exact policy into canonical tagged JSON."""

    return _encode_envelope("research-r4-promotion-policy-codec.v1", policy)


def decode_r4_promotion_policy(payload: object) -> R4PromotionPolicy:
    """Restore and fully validate one exact policy."""

    return _decode_envelope(
        payload,
        schema="research-r4-promotion-policy-codec.v1",
        expected_type=R4PromotionPolicy,
    )


def encode_r4_promotion_decision_bundle(
    bundle: R4PromotionDecisionBundle,
) -> dict[str, object]:
    """Encode one atomic decision and Research receipt bundle."""

    return _encode_envelope("research-r4-promotion-decision-bundle-codec.v1", bundle)


def encode_r4_promotion_decision_receipt(
    receipt: R4PromotionDecisionReceipt,
) -> dict[str, object]:
    """Encode one exact server-claimed Research decision receipt."""

    return _encode_envelope("research-r4-promotion-decision-receipt-codec.v1", receipt)


def decode_r4_promotion_decision_receipt(payload: object) -> R4PromotionDecisionReceipt:
    """Restore one exact server-claimed Research decision receipt."""

    return _decode_envelope(
        payload,
        schema="research-r4-promotion-decision-receipt-codec.v1",
        expected_type=R4PromotionDecisionReceipt,
    )


def decode_r4_promotion_decision_bundle(payload: object) -> R4PromotionDecisionBundle:
    """Restore a fully typed decision and Research receipt bundle."""

    return _decode_envelope(
        payload,
        schema="research-r4-promotion-decision-bundle-codec.v1",
        expected_type=R4PromotionDecisionBundle,
    )


def encode_r4_lifecycle_authorization_evidence(
    evidence: ExactR4LifecycleAuthorizationEvidence,
) -> dict[str, object]:
    """Encode exact authorization plus stable server event clocks."""

    return _encode_envelope(
        "research-r4-lifecycle-authorization-codec.v1",
        evidence,
    )


def decode_r4_lifecycle_authorization_evidence(
    payload: object,
) -> ExactR4LifecycleAuthorizationEvidence:
    """Restore exact authorization and stable server event clocks."""

    return _decode_envelope(
        payload,
        schema="research-r4-lifecycle-authorization-codec.v1",
        expected_type=ExactR4LifecycleAuthorizationEvidence,
    )


def encode_r4_lifecycle_event_bundle(
    bundle: R4PromotionLifecycleEventBundle,
) -> dict[str, object]:
    """Encode one exact lifecycle event and receipt bundle."""

    return _encode_envelope("research-r4-lifecycle-event-bundle-codec.v1", bundle)


def decode_r4_lifecycle_event_bundle(payload: object) -> R4PromotionLifecycleEventBundle:
    """Restore one exact lifecycle event and receipt bundle."""

    return _decode_envelope(
        payload,
        schema="research-r4-lifecycle-event-bundle-codec.v1",
        expected_type=R4PromotionLifecycleEventBundle,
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
        raise R4PromotionCodecError("R4 promotion codec schema mismatch")
    try:
        decoded = _CODEC.decode(envelope["value"])
    except R4PromotionCodecError:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise R4PromotionCodecError("R4 promotion typed restore failed") from error
    if type(decoded) is not expected_type:
        raise R4PromotionCodecError("R4 promotion codec restored the wrong type")
    restored = decoded
    if _encode_envelope(schema, restored) != envelope:
        raise R4PromotionCodecError("R4 promotion payload is not canonical")
    return restored


__all__ = [
    "R4PromotionCodecError",
    "decode_r4_lifecycle_authorization_evidence",
    "decode_r4_lifecycle_event_bundle",
    "decode_r4_promotion_decision_bundle",
    "decode_r4_promotion_decision_receipt",
    "decode_r4_promotion_policy",
    "encode_r4_lifecycle_authorization_evidence",
    "encode_r4_lifecycle_event_bundle",
    "encode_r4_promotion_decision_bundle",
    "encode_r4_promotion_decision_receipt",
    "encode_r4_promotion_policy",
]
