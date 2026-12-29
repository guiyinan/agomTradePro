"""Compile the reviewed DATA-02 same-source matrix into exact offline policies."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from types import MappingProxyType
from uuid import UUID

from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.numeric_tolerance import (
    NumericToleranceFieldV2,
    NumericTolerancePolicyV2,
    canonical_decimal_text,
    numeric_unit_text_v2,
)

from .data02_publication_tolerance_evidence import (
    _CORE_DATASETS,
    Data02PublicationToleranceEvidence,
    Data02PublicationToleranceEvidenceError,
    _decode_strict_json,
    _digest,
    _exact_keys,
    _mapping,
    _parse_policy_registry,
    _positive_int,
    _token,
    _utc,
)


@dataclass(frozen=True, slots=True)
class NumericFieldMapping:
    """A provider field with explicit decimal scale and exact target representation."""

    route: str
    source_field: str
    source_unit: str
    unit: str
    scale: str
    precision: int | None
    decimal_places: int | None

    def check_stored(self, value: str) -> None:
        """Reject values that cannot be stored without rounding or overflow."""
        text = canonical_decimal_text(value, field_name=self.source_field)
        if self.precision is None or self.decimal_places is None:
            return
        whole, _, fraction = text.lstrip("-").partition(".")
        if (
            len(whole.lstrip("0")) > self.precision - self.decimal_places
            or len(fraction) > self.decimal_places
        ):
            raise Data02PublicationToleranceEvidenceError(
                f"{self.source_field} would require rounding or overflow"
            )

    def normalize(self, raw: str) -> str:
        """Scale the native decimal exactly, including whole-share constraints."""
        text = canonical_decimal_text(raw, field_name=self.source_field)
        with localcontext() as ctx:
            ctx.prec = len(text) + len(self.scale)
            product = Decimal(text) * Decimal(self.scale)
        result = canonical_decimal_text(format(product, "f"), field_name=self.source_field)
        self.check_stored(result)
        return result


@dataclass(frozen=True, slots=True)
class ReviewedNumericMatrix:
    """Immutable field mappings and the exact registry derived from those mappings."""

    registry: bytes
    fields: Mapping[str, Mapping[str, NumericFieldMapping]]
    sources: Mapping[str, str]
    price_frequency: str
    price_adjustment: str

    def validate_report(self, report: Data02PublicationToleranceEvidence) -> None:
        """Apply provider and storage constraints after the normal v2 evidence checks."""
        if (
            report.format_version != 2
            or report.policy_registry_sha256 != hashlib.sha256(self.registry).hexdigest()
        ):
            raise Data02PublicationToleranceEvidenceError(
                "numeric report does not use the reviewed v2 registry"
            )
        sessions = set()
        for item in report.datasets:
            if (
                item.reference_source != self.sources[item.dataset_key]
                or item.observed_source != item.reference_source
            ):
                raise Data02PublicationToleranceEvidenceError(
                    "numeric matrix provider differs from the observed source"
                )
            for member in item.members:
                if item.dataset_key == "equity.financial.fact":
                    if (
                        member.source_published_at is None
                        or member.available_at is None
                        or member.source_published_at > member.available_at
                    ):
                        raise Data02PublicationToleranceEvidenceError(
                            "missing or inconsistent disclosure time"
                        )
                    continue
                day = cn_market_date_from_observation(member.observed_at)
                sessions.add(day)
                close = cn_market_session_close_utc(day)
                asset = member.natural_key.split(":", 1)[0]
                suffix = {
                    "equity.quote.snapshot": member.observed_at.isoformat(),
                    "equity.price.bar": f"{day}:{self.price_frequency}:{self.price_adjustment}",
                    "equity.valuation.fact": day.isoformat(),
                }[item.dataset_key]
                if (
                    member.observed_at < close
                    or (item.dataset_key == "equity.price.bar" and member.observed_at != close)
                    or asset != asset.upper()
                    or member.natural_key != f"{asset}:{suffix}:{member.source}"
                ):
                    raise Data02PublicationToleranceEvidenceError(
                        "wrong market identity or observation"
                    )
            for comparison in item.comparisons:
                spec = self.fields[item.dataset_key][comparison.field_name]
                spec.check_stored(comparison.observed_value)
                spec.check_stored(comparison.canonical_value)
        if len(sessions) != 1:
            raise Data02PublicationToleranceEvidenceError("market datasets span multiple sessions")


def _read_binding(raw: object, *, financial: bool) -> NumericFieldMapping:
    entry = _mapping(raw, "numeric field binding")
    _exact_keys(
        entry,
        frozenset(
            {"route", "source_field", "source_unit", "unit", "scale", "precision", "decimal_places"}
        ),
        "field binding",
    )
    scale = entry["scale"]
    if (
        not isinstance(scale, str)
        or canonical_decimal_text(scale, field_name="scale") != scale
        or Decimal(scale) <= 0
    ):
        raise Data02PublicationToleranceEvidenceError("scale must be a positive canonical decimal")
    p, s = entry["precision"], entry["decimal_places"]
    precision: int | None = None
    places: int | None = None
    if financial:
        if p is not None or s is not None:
            raise Data02PublicationToleranceEvidenceError(
                "native financial fields require exact decimal text"
            )
    else:
        precision = _positive_int(p, "precision")
        if type(s) is not int or not 0 <= s <= precision:
            raise Data02PublicationToleranceEvidenceError(
                "invalid storage precision or decimal places"
            )
        places = s
    return NumericFieldMapping(
        _token(entry["route"], "route"),
        _token(entry["source_field"], "source_field"),
        numeric_unit_text_v2(entry["source_unit"]),
        numeric_unit_text_v2(entry["unit"]),
        scale,
        precision,
        places,
    )


def _approval(value: object, log: bytes) -> dict[str, str]:
    row = _mapping(value, "approval")
    _exact_keys(
        row,
        frozenset({"approved_at", "approved_by", "receipt_sha256", "turn_id", "decision_sha256"}),
        "approval",
    )
    receipt = log.replace(b"\r\n", b"\n")
    digest = _digest(row["receipt_sha256"], "approval receipt")
    turn = str(UUID(_token(row["turn_id"], "turn_id")))
    if hashlib.sha256(receipt).hexdigest() != digest or receipt.count(turn.encode()) != 1:
        raise Data02PublicationToleranceEvidenceError("approval receipt or turn mismatch")
    section = next(part for part in receipt.decode("utf-8").split("\n## ") if turn in part)
    reviewer = _token(row["approved_by"], "approved_by")
    if (
        hashlib.sha256(section.encode()).hexdigest()
        != _digest(row["decision_sha256"], "approval decision")
        or reviewer not in section
    ):
        raise Data02PublicationToleranceEvidenceError("approval receipt is not the D1 decision")
    instant = _utc(row["approved_at"], "approved_at")
    return {
        "approved_at": instant.isoformat().replace("+00:00", "Z"),
        "approved_by": reviewer,
        "receipt_sha256": digest,
    }


def compile_numeric_matrix(payload: bytes, *, approval_log: bytes) -> ReviewedNumericMatrix:
    """Build the offline registry from reviewed field semantics, never from observed errors."""
    raw = _mapping(_decode_strict_json(payload, label="field matrix"), "field matrix")
    _exact_keys(
        raw,
        frozenset(
            {
                "schema_version",
                "approval",
                "datasets",
                "absolute_tolerance",
                "relative_tolerance",
                "rule",
            }
        ),
        "matrix",
    )
    if raw["schema_version"] != "data02-numeric-field-matrix.v1":
        raise Data02PublicationToleranceEvidenceError("unsupported numeric matrix")
    approval = _approval(raw["approval"], approval_log)
    absolute = _token(raw["absolute_tolerance"], "absolute_tolerance")
    relative = _token(raw["relative_tolerance"], "relative_tolerance")
    if Decimal(canonical_decimal_text(absolute, field_name="absolute_tolerance")) or Decimal(
        canonical_decimal_text(relative, field_name="relative_tolerance")
    ):
        raise Data02PublicationToleranceEvidenceError(
            "nonzero limits require a separately reviewed policy"
        )
    datasets = _mapping(raw["datasets"], "datasets")
    _exact_keys(datasets, frozenset(_CORE_DATASETS), "datasets")
    version = hashlib.sha256(
        json.dumps(
            raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()
    sources: dict[str, str] = {}
    field_map: dict[str, Mapping[str, NumericFieldMapping]] = {}
    policies: list[dict[str, object]] = []
    price = _mapping(datasets["equity.price.bar"], "price")
    for key in _CORE_DATASETS:
        dataset = _mapping(datasets[key], key)
        required = {"source", "selector", "fields"}
        if key == "equity.price.bar":
            required.update(("frequency", "adjustment"))
        _exact_keys(dataset, frozenset(required), key)
        sources[key] = _token(dataset["source"], "source")
        mapped = {
            name: _read_binding(item, financial=key == "equity.financial.fact")
            for name, item in _mapping(dataset["fields"], "fields").items()
        }
        if len({(field.route, field.source_field) for field in mapped.values()}) != len(mapped):
            raise Data02PublicationToleranceEvidenceError(
                "the same native field cannot populate multiple metrics"
            )
        field_map[key] = MappingProxyType(mapped)
        policy = NumericTolerancePolicyV2(
            dataset_key=key,
            policy_version=version,
            rule=_token(raw["rule"], "rule"),
            selector=_token(dataset["selector"], "selector"),
            fields=tuple(
                NumericToleranceFieldV2(name, m.unit, absolute, relative)
                for name, m in mapped.items()
            ),
        )
        policies.append(
            {
                "dataset_key": key,
                "policy_version": version,
                "content_hash": policy.content_hash,
                "identity": policy.identity,
                "rule": policy.rule,
                "selector": policy.selector,
                "fields": [f.to_dict() for f in policy.fields],
                "approval": approval,
            }
        )
    registry = {
        "schema_version": "data02-numeric-tolerance-policy-registry.v2",
        "status": "active",
        "policies": policies,
    }
    encoded = (json.dumps(registry, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    _parse_policy_registry(encoded, captured_at=datetime.now(UTC), format_version=2)
    return ReviewedNumericMatrix(
        encoded,
        MappingProxyType(field_map),
        MappingProxyType(sources),
        _token(price["frequency"], "price frequency"),
        _token(price["adjustment"], "price adjustment"),
    )
