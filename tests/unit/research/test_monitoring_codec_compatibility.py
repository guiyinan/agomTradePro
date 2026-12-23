"""Monitoring v1 contracts against fixed samples written at 0cd50a4fa."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import pytest

from apps.research.infrastructure.r2_market_structure_trial_monitoring_codec import (
    R2TrialMonitoringCodecError,
    decode_r2_monitoring_fact,
    encode_r2_monitoring_fact,
)
from apps.research.infrastructure.r4_promotion_monitoring_codec import (
    R4MonitoringCodecError,
    decode_r4_monitoring_policy,
    encode_r4_monitoring_policy,
)
from apps.research.infrastructure.r5_relative_value_monitoring_codec import (
    R5MonitoringCodecError,
    decode_r5_monitoring_policy,
    encode_r5_monitoring_policy,
)

_T = TypeVar("_T")
_ARCHIVES = Path(__file__).parent / "fixtures" / "codec_v1"


@pytest.mark.parametrize(
    ("sample", "encode", "decode", "error", "foreign"),
    [
        (
            "r2_monitoring_fact",
            encode_r2_monitoring_fact,
            decode_r2_monitoring_fact,
            R2TrialMonitoringCodecError,
            "r4_monitoring_policy",
        ),
        (
            "r4_monitoring_policy",
            encode_r4_monitoring_policy,
            decode_r4_monitoring_policy,
            R4MonitoringCodecError,
            "r5_monitoring_policy",
        ),
        (
            "r5_monitoring_policy",
            encode_r5_monitoring_policy,
            decode_r5_monitoring_policy,
            R5MonitoringCodecError,
            "r2_monitoring_fact",
        ),
    ],
    ids=["r2", "r4", "r5"],
)
@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("roundtrip", ""),
        ("foreign", "schema mismatch"),
        ("retagged", "unknown .* dataclass type"),
        ("unknown", "unknown .* dataclass type"),
        ("enum", "unknown .* enum type"),
        ("missing", "fields are missing or extra"),
        ("extra", "fields are missing or extra"),
        ("bool", "field type mismatch"),
        ("decimal", "noncanonical .* Decimal"),
        ("time", "invalid .* datetime"),
        ("utc_z", "noncanonical .* datetime"),
        ("seal", "validation failed|seal differs"),
    ],
)
def test_monitoring_archive(
    sample: str,
    encode: Callable[[_T], dict[str, object]],
    decode: Callable[[object], _T],
    error: type[ValueError],
    foreign: str,
    mutation: str,
    message: str,
) -> None:
    archive = (_ARCHIVES / f"{sample}.json").read_bytes()
    payload = json.loads(archive)
    if mutation == "roundtrip":
        assert json.dumps(encode(decode(payload)), separators=(",", ":")).encode() == archive
        return

    fields = payload["value"]["$fields"]
    fact = "metrics" in fields
    item = fields["metrics" if fact else "thresholds"]["$tuple"][0]["$fields"]
    if mutation in {"foreign", "retagged"}:
        other = json.loads((_ARCHIVES / f"{foreign}.json").read_bytes())
        if mutation == "foreign":
            payload = other
        else:
            payload["value"] = other["value"]
    elif mutation == "unknown":
        payload["value"]["$type"] = "untrusted.Record"
    elif mutation == "enum":
        item["metric_key"]["$enum"] = "untrusted.Metric"
    elif mutation == "missing":
        item.pop("metric_key")
    elif mutation == "extra":
        item["extra"] = None
    elif mutation == "bool":
        item["sample_count" if fact else "retirement_review_consecutive_breaches"] = True
    elif mutation == "decimal":
        item["value" if fact else "breach_threshold"]["$decimal"] = "Infinity"
    elif mutation == "time":
        fields["recorded_at"]["$datetime"] = "invalid"
    elif mutation == "utc_z":
        timestamp = fields["recorded_at"]["$datetime"]
        fields["recorded_at"]["$datetime"] = timestamp.replace("+00:00", "Z")
    else:
        fields["content_hash"] = "0" * 64

    with pytest.raises(error, match=message):
        decode(payload)
