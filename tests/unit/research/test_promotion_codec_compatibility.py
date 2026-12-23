"""Promotion v1 samples written by the codecs at 0cd50a4fa."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps.research.infrastructure.r1_forecast_promotion_codec import (
    R1PromotionCodecError,
    decode_r1_promotion_policy,
    encode_r1_promotion_policy,
)
from apps.research.infrastructure.r4_promotion_codec import (
    R4PromotionCodecError,
    decode_r4_promotion_policy,
    encode_r4_promotion_policy,
)
from tests.unit.research.r4_promotion_factories import promotion_policy
from tests.unit.research.test_r1_forecast_promotion import _policy


def _archive(family: str) -> bytes:
    return (
        Path(__file__).parent / "fixtures" / "codec_v1" / f"{family}_promotion_policy.json"
    ).read_bytes()


def test_r1_policy_reads_and_writes_legacy_bytes() -> None:
    archive = _archive("r1")
    policy = decode_r1_promotion_policy(json.loads(archive))
    assert policy == _policy()
    assert json.dumps(encode_r1_promotion_policy(policy), separators=(",", ":")).encode() == archive


def test_r4_policy_reads_and_writes_legacy_bytes() -> None:
    archive = _archive("r4")
    policy = decode_r4_promotion_policy(json.loads(archive))
    assert policy == promotion_policy()
    assert json.dumps(encode_r4_promotion_policy(policy), separators=(",", ":")).encode() == archive


@pytest.mark.parametrize("family", ["r1", "r4"])
@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("foreign", "schema mismatch"),
        ("retagged", "unknown .* dataclass type"),
        ("unknown", "unknown .* dataclass type"),
        ("enum", "unknown .* enum type"),
        ("bool", "field type mismatch: decision_validity_seconds"),
        ("decimal", "Decimal must be finite"),
        ("time", "invalid .* datetime"),
        ("hash", "dataclass validation failed"),
    ],
)
def test_promotion_policy_rejects_invalid_archive(family: str, mutation: str, message: str) -> None:
    payload = json.loads(_archive(family))
    foreign = json.loads(_archive("r4" if family == "r1" else "r1"))
    fields = payload["value"]["$fields"]
    if mutation == "foreign":
        payload = foreign
    elif mutation == "retagged":
        payload["value"] = foreign["value"]
    elif mutation == "unknown":
        payload["value"]["$type"] = "untrusted.Policy"
    elif mutation == "enum":
        fields["approved_at"] = {"$enum": "untrusted.Status", "$value": "active"}
    elif mutation == "bool":
        fields["decision_validity_seconds"] = True
    elif mutation == "decimal":
        key = "minimum_metric_coverage" if family == "r1" else "minimum_regime_coverage_ratio"
        fields[key] = {"$decimal": "NaN"}
    elif mutation == "time":
        fields["approved_at"] = {"$datetime": "invalid"}
    else:
        fields["content_hash"] = "0" * 64

    if family == "r1":
        with pytest.raises(R1PromotionCodecError, match=message):
            decode_r1_promotion_policy(payload)
    else:
        with pytest.raises(R4PromotionCodecError, match=message):
            decode_r4_promotion_policy(payload)
