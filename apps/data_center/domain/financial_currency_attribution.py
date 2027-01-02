"""Governed, versioned L1 currency attribution for missing-currency Balance rows.

Raw Balance rows and ``source_currency=None`` remain untouched. A receipt is
produced only for an explicit frozen pool/period, an approved rule identity, an
Owner-approved catalog qualification bound to statutory and document evidence,
and exact yuan equality after the report header scale. Main endpoint labels are
never imported or used as a cross-interface currency source.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal, TypeAlias, cast
from urllib.parse import urlsplit
from uuid import UUID

from apps.data_center.domain.financial_numeric_source_qualification import (
    FinancialNumericSourceQualification,
)
from apps.data_center.domain.numeric_tolerance import canonical_decimal_text

_RULE_SCHEMA = "financial-balance-currency-rule.v1"
_EVIDENCE_SCHEMA = "financial-balance-currency-evidence.v1"
_RECEIPT_SCHEMA = "financial-balance-currency-receipt.v1"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SYMBOL = re.compile(r"[0-9]{6}\.(?:SH|SZ)\Z")
_PRINTED = re.compile(r"-?(?:0|[1-9][0-9]{0,3}(?:,[0-9]{3})*|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_CURRENCY = re.compile(r"[A-Z]{3}\Z")

BalanceCurrencyBasisKind: TypeAlias = Literal[
    "statutory_q3_rmb_header", "interim_rmb_policy_scale_header"
]
_BASIS_KINDS = frozenset({"statutory_q3_rmb_header", "interim_rmb_policy_scale_header"})


def _text(value: object, *, field_name: str, maximum: int = 512) -> str:
    if (
        type(value) is not str
        or not value
        or len(value) > maximum
        or value != value.strip()
        or unicodedata.normalize("NFC", value) != value
        or any(unicodedata.category(ch).startswith("C") for ch in value)
    ):
        raise ValueError(f"{field_name} must be explicit bounded text")
    return value


def _sha256_text(value: object, *, field_name: str) -> str:
    text = _text(value, field_name=field_name, maximum=64)
    if _SHA256.fullmatch(text) is None:
        raise ValueError(f"{field_name} must be a lowercase SHA-256 digest")
    return text


def _utc(value: object, *, field_name: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    offset = value.utcoffset()
    if offset is None or offset.total_seconds() != 0:
        raise ValueError(f"{field_name} must use UTC")
    return value.astimezone(UTC)


def _plain_date(value: object, *, field_name: str) -> date:
    if type(value) is not date:
        raise TypeError(f"{field_name} must be a date without datetime precision")
    return value


def _symbol(value: object, *, field_name: str) -> str:
    text = _text(value, field_name=field_name, maximum=16)
    if _SYMBOL.fullmatch(text) is None:
        raise ValueError(f"{field_name} must be a six-digit SH/SZ symbol")
    return text


def _currency_code(value: object, *, field_name: str) -> str:
    text = _text(value, field_name=field_name, maximum=3)
    if _CURRENCY.fullmatch(text) is None:
        raise ValueError(f"{field_name} must be an uppercase ISO currency code")
    return text


def _decimal_amount(value: object, *, field_name: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite():
        raise TypeError(f"{field_name} must be a finite Decimal")
    canonical_decimal_text(str(value), field_name=field_name)
    return value


def _decimal_from_text(value: object, *, field_name: str) -> Decimal:
    text = _text(value, field_name=field_name, maximum=128)
    if canonical_decimal_text(text, field_name=field_name) != text:
        raise ValueError(f"{field_name} must be canonical decimal text")
    return Decimal(text)


def _positive_int(value: object, *, field_name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _https_url(value: object, *, field_name: str) -> str:
    text = _text(value, field_name=field_name, maximum=4096)
    if any(ch.isspace() for ch in text) or "#" in text or "\\" in text:
        raise ValueError(f"{field_name} must be a canonical HTTPS URL")
    parsed = urlsplit(text)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or parsed.port is not None
        or parsed.netloc != parsed.hostname.lower()
    ):
        raise ValueError(f"{field_name} must be a canonical HTTPS URL without port")
    return text


def _mapping(value: object, *, field_name: str, keys: frozenset[str]) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be an object")
    result: dict[str, object] = {}
    for key, item in value.items():
        if type(key) is not str:
            raise ValueError(f"{field_name} keys must be strings")
        result[key] = item
    if frozenset(result) != keys:
        raise ValueError(f"{field_name} has missing or unsupported fields")
    return result


def _payload_text(payload: Mapping[str, object], key: str, *, field_name: str) -> str:
    return _text(payload.get(key), field_name=field_name)


def _payload_sha(payload: Mapping[str, object], key: str, *, field_name: str) -> str:
    return _sha256_text(payload.get(key), field_name=field_name)


def _parse_dt(value: object, *, field_name: str) -> datetime:
    text = _text(value, field_name=field_name)
    parsed = datetime.fromisoformat(text)
    if parsed.isoformat() != text:
        raise ValueError(f"{field_name} must use canonical ISO datetime text")
    return _utc(parsed, field_name=field_name)


def _parse_date(value: object, *, field_name: str) -> date:
    text = _text(value, field_name=field_name)
    parsed = date.fromisoformat(text)
    if parsed.isoformat() != text:
        raise ValueError(f"{field_name} must use canonical ISO date text")
    return parsed


def _same_wire(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        lmap = cast(dict[object, object], left)
        rmap = cast(dict[object, object], right)
        return lmap.keys() == rmap.keys() and all(_same_wire(lmap[k], rmap[k]) for k in lmap)
    if type(left) is list:
        litems = cast(list[object], left)
        ritems = cast(list[object], right)
        return len(litems) == len(ritems) and all(
            _same_wire(a, b) for a, b in zip(litems, ritems, strict=True)
        )
    return left == right


def _canonical_sha256(payload: Mapping[str, object]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class BalanceCurrencyHeaderScale:
    """One explicit report-header label paired with its governed yuan multiplier."""

    header_unit: str
    yuan_scale: int

    def __post_init__(self) -> None:
        """Validate explicit non-empty header text and positive integer scale."""

        _text(self.header_unit, field_name="header_unit", maximum=32)
        _positive_int(self.yuan_scale, field_name="yuan_scale")

    def to_dict(self) -> dict[str, object]:
        """Serialize this explicit header-to-scale pair."""

        return {"header_unit": self.header_unit, "yuan_scale": self.yuan_scale}

    @classmethod
    def from_payload(cls, value: object) -> BalanceCurrencyHeaderScale:
        """Restore one exact header-to-scale pair from JSON data."""

        payload = _mapping(
            value, field_name="header scale", keys=frozenset({"header_unit", "yuan_scale"})
        )
        scale = payload.get("yuan_scale")
        result = cls(
            header_unit=_text(payload.get("header_unit"), field_name="header_unit"),
            yuan_scale=_positive_int(scale, field_name="yuan_scale"),
        )
        if not _same_wire(payload, result.to_dict()):
            raise ValueError("header scale does not round-trip exactly")
        return result


@dataclass(frozen=True, slots=True)
class BalanceInterimPolicyEvidence:
    """Retained same-issuer interim-report accounting policy bound to RMB."""

    document_id: str
    body_sha256: str
    report_period_end: date
    functional_currency: str
    policy_page: int
    policy_excerpt: str

    def __post_init__(self) -> None:
        """Require exact capture identity, currency, page and non-empty policy text."""

        _text(self.document_id, field_name="interim document_id", maximum=240)
        _sha256_text(self.body_sha256, field_name="interim body_sha256")
        _plain_date(self.report_period_end, field_name="report_period_end")
        _currency_code(self.functional_currency, field_name="functional_currency")
        _positive_int(self.policy_page, field_name="policy_page")
        excerpt = _text(self.policy_excerpt, field_name="policy_excerpt", maximum=1024)
        if len(excerpt) < 4:
            raise ValueError("policy_excerpt must carry an explicit accounting policy span")

    def to_dict(self) -> dict[str, object]:
        """Serialize the policy evidence without deriving any currency label."""

        return {
            "body_sha256": self.body_sha256,
            "document_id": self.document_id,
            "functional_currency": self.functional_currency,
            "policy_excerpt": self.policy_excerpt,
            "policy_page": self.policy_page,
            "report_period_end": self.report_period_end.isoformat(),
        }

    @classmethod
    def from_payload(cls, value: object) -> BalanceInterimPolicyEvidence:
        """Restore exact interim policy evidence from JSON data."""

        payload = _mapping(
            value,
            field_name="interim policy evidence",
            keys=frozenset(
                {
                    "document_id",
                    "body_sha256",
                    "report_period_end",
                    "functional_currency",
                    "policy_page",
                    "policy_excerpt",
                }
            ),
        )
        result = cls(
            document_id=_payload_text(payload, "document_id", field_name="document_id"),
            body_sha256=_payload_sha(payload, "body_sha256", field_name="body_sha256"),
            report_period_end=_parse_date(
                payload.get("report_period_end"), field_name="report_period_end"
            ),
            functional_currency=_payload_text(
                payload, "functional_currency", field_name="functional_currency"
            ),
            policy_page=_positive_int(payload.get("policy_page"), field_name="policy_page"),
            policy_excerpt=_payload_text(payload, "policy_excerpt", field_name="policy_excerpt"),
        )
        if not _same_wire(payload, result.to_dict()):
            raise ValueError("interim policy evidence does not round-trip exactly")
        return result


@dataclass(frozen=True, slots=True)
class BalanceCurrencyAttributionRule:
    """Versioned scope and evidence requirements for missing-currency Balance cells.

    Every pool, period, header label, scale, and policy marker is explicit input
    from governed configuration; this class carries no business-unit defaults.
    """

    rule_id: str
    rule_version: str
    provider: str
    balance_contract_id: str
    endpoint: str
    source_fields: tuple[str, ...]
    report_period: date
    consolidation_scope: str
    pool_member_codes: tuple[str, ...]
    attributed_currency: str
    rmb_header_scales: tuple[BalanceCurrencyHeaderScale, ...]
    scale_only_header_scales: tuple[BalanceCurrencyHeaderScale, ...]
    policy_required_markers: tuple[str, ...]
    allowed_policy_period_ends: tuple[date, ...]
    effective_from: datetime
    effective_until: datetime

    def __post_init__(self) -> None:
        """Reject incomplete scopes, overlapping header labels or invalid clocks."""

        _text(self.rule_id, field_name="rule_id", maximum=128)
        _text(self.rule_version, field_name="rule_version", maximum=40)
        _text(self.provider, field_name="provider", maximum=128)
        _text(self.balance_contract_id, field_name="balance_contract_id", maximum=160)
        _text(self.endpoint, field_name="endpoint", maximum=512)
        if any(ch.isspace() for ch in self.endpoint):
            raise ValueError("endpoint must be whitespace-free")
        for name, items in (
            ("source_fields", self.source_fields),
            ("pool_member_codes", self.pool_member_codes),
            ("policy_required_markers", self.policy_required_markers),
            ("allowed_policy_period_ends", self.allowed_policy_period_ends),
            ("rmb_header_scales", self.rmb_header_scales),
            ("scale_only_header_scales", self.scale_only_header_scales),
        ):
            if type(items) is not tuple or not items:
                raise ValueError(f"{name} must be a non-empty explicit tuple")
        if any(type(item) is not str for item in self.source_fields):
            raise TypeError("source_fields entries must be strings")
        if len(set(self.source_fields)) != len(self.source_fields):
            raise ValueError("source_fields must not repeat a field")
        for item in self.policy_required_markers:
            _text(item, field_name="policy_required_markers", maximum=64)
        if len(set(self.policy_required_markers)) != len(self.policy_required_markers):
            raise ValueError("policy_required_markers must not repeat")
        for code in self.pool_member_codes:
            _symbol(code, field_name="pool_member_codes")
        if len(set(self.pool_member_codes)) != len(self.pool_member_codes):
            raise ValueError("pool_member_codes must be unique")
        _plain_date(self.report_period, field_name="report_period")
        for period_item in self.allowed_policy_period_ends:
            _plain_date(period_item, field_name="allowed_policy_period_ends")
        if len(set(self.allowed_policy_period_ends)) != len(self.allowed_policy_period_ends):
            raise ValueError("allowed_policy_period_ends must be unique")
        _text(self.consolidation_scope, field_name="consolidation_scope", maximum=64)
        _currency_code(self.attributed_currency, field_name="attributed_currency")
        for rmb_scale_item in self.rmb_header_scales:
            if type(rmb_scale_item) is not BalanceCurrencyHeaderScale:
                raise TypeError("rmb_header_scales must be typed pairs")
        for scale_header_item in self.scale_only_header_scales:
            if type(scale_header_item) is not BalanceCurrencyHeaderScale:
                raise TypeError("scale_only_header_scales must be typed pairs")
        rmb_names = {item.header_unit for item in self.rmb_header_scales}
        scale_names = {item.header_unit for item in self.scale_only_header_scales}
        if len(rmb_names) != len(self.rmb_header_scales) or len(scale_names) != len(
            self.scale_only_header_scales
        ):
            raise ValueError("header scale labels must not repeat")
        if rmb_names & scale_names:
            raise ValueError("explicit-CNY and scale-only header sets must be disjoint")
        start = _utc(self.effective_from, field_name="effective_from")
        end = _utc(self.effective_until, field_name="effective_until")
        if end <= start:
            raise ValueError("effective_until must be later than effective_from")

    def allows_header_scale(self, header_unit: str, yuan_scale: int, *, kind: str) -> bool:
        """Check one header label/scale pair against the configured basis set."""

        group = (
            self.rmb_header_scales
            if kind == "statutory_q3_rmb_header"
            else (
                self.scale_only_header_scales if kind == "interim_rmb_policy_scale_header" else ()
            )
        )
        return any(
            item.header_unit == header_unit and item.yuan_scale == yuan_scale for item in group
        )

    def to_dict(self) -> dict[str, object]:
        """Return canonical versioned rule content for hashing and persistence."""

        return {
            "allowed_policy_period_ends": [d.isoformat() for d in self.allowed_policy_period_ends],
            "attributed_currency": self.attributed_currency,
            "balance_contract_id": self.balance_contract_id,
            "consolidation_scope": self.consolidation_scope,
            "effective_from": self.effective_from.isoformat(),
            "effective_until": self.effective_until.isoformat(),
            "endpoint": self.endpoint,
            "evidence_only": True,
            "must_not_use_for_decision": True,
            "pool_member_codes": list(self.pool_member_codes),
            "policy_required_markers": list(self.policy_required_markers),
            "provider": self.provider,
            "report_period": self.report_period.isoformat(),
            "rule_id": self.rule_id,
            "rule_version": self.rule_version,
            "rmb_header_scales": [item.to_dict() for item in self.rmb_header_scales],
            "scale_only_header_scales": [item.to_dict() for item in self.scale_only_header_scales],
            "schema": _RULE_SCHEMA,
            "source_fields": list(self.source_fields),
        }

    @classmethod
    def from_payload(cls, value: object) -> BalanceCurrencyAttributionRule:
        """Restore exact rule content without adding approval authority."""

        payload = _mapping(
            value,
            field_name="balance currency rule",
            keys=frozenset(
                {
                    "schema",
                    "rule_id",
                    "rule_version",
                    "provider",
                    "balance_contract_id",
                    "endpoint",
                    "source_fields",
                    "report_period",
                    "consolidation_scope",
                    "pool_member_codes",
                    "attributed_currency",
                    "rmb_header_scales",
                    "scale_only_header_scales",
                    "policy_required_markers",
                    "allowed_policy_period_ends",
                    "effective_from",
                    "effective_until",
                    "evidence_only",
                    "must_not_use_for_decision",
                }
            ),
        )
        if (
            payload.get("schema") != _RULE_SCHEMA
            or payload.get("evidence_only") is not True
            or payload.get("must_not_use_for_decision") is not True
        ):
            raise ValueError("balance currency rule markers are invalid")

        def _str_tuple(raw: object, label: str) -> tuple[str, ...]:
            if type(raw) is not list or any(type(item) is not str for item in raw):
                raise ValueError(f"{label} must be a JSON string array")
            return cast(tuple[str, ...], tuple(cast(list[str], raw)))

        rmb_raw = payload.get("rmb_header_scales")
        scale_raw = payload.get("scale_only_header_scales")
        periods_raw = payload.get("allowed_policy_period_ends")
        if (
            type(rmb_raw) is not list
            or type(scale_raw) is not list
            or type(periods_raw) is not list
        ):
            raise ValueError("rule scale and period arrays are required")
        result = cls(
            rule_id=_payload_text(payload, "rule_id", field_name="rule_id"),
            rule_version=_payload_text(payload, "rule_version", field_name="rule_version"),
            provider=_payload_text(payload, "provider", field_name="provider"),
            balance_contract_id=_payload_text(
                payload, "balance_contract_id", field_name="balance_contract_id"
            ),
            endpoint=_payload_text(payload, "endpoint", field_name="endpoint"),
            source_fields=_str_tuple(payload.get("source_fields"), "source_fields"),
            report_period=_parse_date(payload.get("report_period"), field_name="report_period"),
            consolidation_scope=_payload_text(
                payload, "consolidation_scope", field_name="consolidation_scope"
            ),
            pool_member_codes=_str_tuple(payload.get("pool_member_codes"), "pool_member_codes"),
            attributed_currency=_payload_text(
                payload, "attributed_currency", field_name="attributed_currency"
            ),
            rmb_header_scales=tuple(
                BalanceCurrencyHeaderScale.from_payload(item) for item in rmb_raw
            ),
            scale_only_header_scales=tuple(
                BalanceCurrencyHeaderScale.from_payload(item) for item in scale_raw
            ),
            policy_required_markers=_str_tuple(
                payload.get("policy_required_markers"), "policy_required_markers"
            ),
            allowed_policy_period_ends=tuple(
                _parse_date(item, field_name="allowed_policy_period_ends") for item in periods_raw
            ),
            effective_from=_parse_dt(payload.get("effective_from"), field_name="effective_from"),
            effective_until=_parse_dt(payload.get("effective_until"), field_name="effective_until"),
        )
        if not _same_wire(payload, result.to_dict()):
            raise ValueError("balance currency rule does not round-trip exactly")
        return result

    @property
    def content_hash(self) -> str:
        """Return the SHA-256 over canonical rule content."""

        return _canonical_sha256(self.to_dict())

    @property
    def identity(self) -> str:
        """Return the versioned content identity used by evidence and approval pins."""

        return f"{_RULE_SCHEMA}:{self.content_hash}"


@dataclass(frozen=True, slots=True)
class BalanceCurrencyAttributionEvidence:
    """One cell's statutory, interim-policy and catalog binding for CNY attribution."""

    rule_identity: str
    qualification_identity: str
    qualification_sha256: str
    asset_code: str
    source_field: str
    report_period: date
    consolidation_scope: str
    basis_kind: BalanceCurrencyBasisKind
    balance_body_sha256: str
    native_row_id: str
    source_currency: None
    balance_value: Decimal
    statutory_document_id: str
    statutory_document_sha256: str
    statutory_source_url: str
    report_header_unit: str
    report_scale_to_yuan: int
    report_page: int
    report_printed: str
    report_decimal: Decimal
    yuan_amount: Decimal
    interim_policy: BalanceInterimPolicyEvidence | None
    crosscheck_evidence_sha256: str | None

    def __post_init__(self) -> None:
        """Bind exact hashes, canonical amounts, report cell and policy shape."""

        if not self.rule_identity.startswith(f"{_RULE_SCHEMA}:"):
            raise ValueError("rule_identity must reference a governed rule schema")
        if not self.qualification_identity.startswith("financial-metric-source-qualification.v1:"):
            raise ValueError("qualification_identity must reference a numeric qualification")
        _sha256_text(self.qualification_sha256, field_name="qualification_sha256")
        _symbol(self.asset_code, field_name="asset_code")
        _text(self.source_field, field_name="source_field", maximum=64)
        _plain_date(self.report_period, field_name="report_period")
        _text(self.consolidation_scope, field_name="consolidation_scope", maximum=64)
        if self.basis_kind not in _BASIS_KINDS:
            raise ValueError("basis_kind is unsupported")
        _sha256_text(self.balance_body_sha256, field_name="balance_body_sha256")
        _text(self.native_row_id, field_name="native_row_id", maximum=200)
        if self.source_currency is not None:
            raise ValueError("source_currency must preserve the raw missing currency label")
        for name, amount in (
            ("balance_value", self.balance_value),
            ("report_decimal", self.report_decimal),
            ("yuan_amount", self.yuan_amount),
        ):
            _decimal_amount(amount, field_name=name)
        _text(self.statutory_document_id, field_name="statutory_document_id", maximum=240)
        _sha256_text(self.statutory_document_sha256, field_name="statutory_document_sha256")
        _https_url(self.statutory_source_url, field_name="statutory_source_url")
        _text(self.report_header_unit, field_name="report_header_unit", maximum=32)
        scale = _positive_int(self.report_scale_to_yuan, field_name="report_scale_to_yuan")
        _positive_int(self.report_page, field_name="report_page")
        printed = _text(self.report_printed, field_name="report_printed", maximum=64)
        if _PRINTED.fullmatch(printed) is None:
            raise ValueError("report_printed must be exact canonical numeric text")
        if Decimal(printed.replace(",", "")) != self.report_decimal:
            raise ValueError("report_decimal must equal the exact printed report amount")
        if self.report_decimal * Decimal(scale) != self.yuan_amount:
            raise ValueError("yuan_amount must equal exact report amount times header scale")
        if self.basis_kind == "interim_rmb_policy_scale_header":
            if type(self.interim_policy) is not BalanceInterimPolicyEvidence:
                raise ValueError("scale-only header basis requires typed interim policy evidence")
            policy = self.interim_policy
            if policy.body_sha256 in {self.balance_body_sha256, self.statutory_document_sha256}:
                raise ValueError("interim policy PDF must be a distinct retained document")
        elif self.interim_policy is not None:
            raise ValueError("explicit RMB header basis must not substitute interim policy")
        if self.crosscheck_evidence_sha256 is not None:
            _sha256_text(self.crosscheck_evidence_sha256, field_name="crosscheck_evidence_sha256")

    @property
    def content_hash(self) -> str:
        """Return the SHA-256 over all evidence fields."""

        return _canonical_sha256(self.to_dict())

    def to_dict(self) -> dict[str, object]:
        """Serialize canonical, hash-bound cell evidence."""

        return {
            "asset_code": self.asset_code,
            "balance_body_sha256": self.balance_body_sha256,
            "balance_value": canonical_decimal_text(
                str(self.balance_value), field_name="balance_value"
            ),
            "basis_kind": self.basis_kind,
            "consolidation_scope": self.consolidation_scope,
            "crosscheck_evidence_sha256": self.crosscheck_evidence_sha256,
            "interim_policy": (
                self.interim_policy.to_dict() if self.interim_policy is not None else None
            ),
            "native_row_id": self.native_row_id,
            "qualification_identity": self.qualification_identity,
            "qualification_sha256": self.qualification_sha256,
            "report_decimal": canonical_decimal_text(
                str(self.report_decimal), field_name="report_decimal"
            ),
            "report_header_unit": self.report_header_unit,
            "report_page": self.report_page,
            "report_period": self.report_period.isoformat(),
            "report_printed": self.report_printed,
            "report_scale_to_yuan": self.report_scale_to_yuan,
            "rule_identity": self.rule_identity,
            "schema": _EVIDENCE_SCHEMA,
            "source_currency": None,
            "source_field": self.source_field,
            "statutory_document_id": self.statutory_document_id,
            "statutory_document_sha256": self.statutory_document_sha256,
            "statutory_source_url": self.statutory_source_url,
            "yuan_amount": canonical_decimal_text(str(self.yuan_amount), field_name="yuan_amount"),
        }

    @classmethod
    def from_payload(cls, value: object) -> BalanceCurrencyAttributionEvidence:
        """Restore exact cell evidence with full round-trip and arithmetic checks."""

        payload = _mapping(
            value,
            field_name="balance currency evidence",
            keys=frozenset(
                {
                    "schema",
                    "rule_identity",
                    "qualification_identity",
                    "qualification_sha256",
                    "asset_code",
                    "source_field",
                    "report_period",
                    "consolidation_scope",
                    "basis_kind",
                    "balance_body_sha256",
                    "native_row_id",
                    "source_currency",
                    "balance_value",
                    "statutory_document_id",
                    "statutory_document_sha256",
                    "statutory_source_url",
                    "report_header_unit",
                    "report_scale_to_yuan",
                    "report_page",
                    "report_printed",
                    "report_decimal",
                    "yuan_amount",
                    "interim_policy",
                    "crosscheck_evidence_sha256",
                }
            ),
        )
        if payload.get("schema") != _EVIDENCE_SCHEMA or payload.get("source_currency") is not None:
            raise ValueError("evidence schema or raw currency marker is invalid")
        raw_policy = payload.get("interim_policy")
        raw_cross = payload.get("crosscheck_evidence_sha256")
        basis = _payload_text(payload, "basis_kind", field_name="basis_kind")
        if basis not in _BASIS_KINDS:
            raise ValueError("basis_kind is unsupported")
        result = cls(
            rule_identity=_payload_text(payload, "rule_identity", field_name="rule_identity"),
            qualification_identity=_payload_text(
                payload, "qualification_identity", field_name="qualification_identity"
            ),
            qualification_sha256=_payload_sha(
                payload, "qualification_sha256", field_name="qualification_sha256"
            ),
            asset_code=_payload_text(payload, "asset_code", field_name="asset_code"),
            source_field=_payload_text(payload, "source_field", field_name="source_field"),
            report_period=_parse_date(payload.get("report_period"), field_name="report_period"),
            consolidation_scope=_payload_text(
                payload, "consolidation_scope", field_name="consolidation_scope"
            ),
            basis_kind=cast(BalanceCurrencyBasisKind, basis),
            balance_body_sha256=_payload_sha(
                payload, "balance_body_sha256", field_name="balance_body_sha256"
            ),
            native_row_id=_payload_text(payload, "native_row_id", field_name="native_row_id"),
            source_currency=None,
            balance_value=_decimal_from_text(
                payload.get("balance_value"), field_name="balance_value"
            ),
            statutory_document_id=_payload_text(
                payload, "statutory_document_id", field_name="statutory_document_id"
            ),
            statutory_document_sha256=_payload_sha(
                payload, "statutory_document_sha256", field_name="statutory_document_sha256"
            ),
            statutory_source_url=_payload_text(
                payload, "statutory_source_url", field_name="statutory_source_url"
            ),
            report_header_unit=_payload_text(
                payload, "report_header_unit", field_name="report_header_unit"
            ),
            report_scale_to_yuan=_positive_int(
                payload.get("report_scale_to_yuan"), field_name="report_scale_to_yuan"
            ),
            report_page=_positive_int(payload.get("report_page"), field_name="report_page"),
            report_printed=_payload_text(payload, "report_printed", field_name="report_printed"),
            report_decimal=_decimal_from_text(
                payload.get("report_decimal"), field_name="report_decimal"
            ),
            yuan_amount=_decimal_from_text(payload.get("yuan_amount"), field_name="yuan_amount"),
            interim_policy=(
                BalanceInterimPolicyEvidence.from_payload(raw_policy)
                if raw_policy is not None
                else None
            ),
            crosscheck_evidence_sha256=(
                _sha256_text(raw_cross, field_name="crosscheck_evidence_sha256")
                if raw_cross is not None
                else None
            ),
        )
        if not _same_wire(payload, result.to_dict()):
            raise ValueError("balance currency evidence does not round-trip exactly")
        return result


@dataclass(frozen=True, slots=True)
class BalanceCurrencyAttributionQuery:
    """Exact per-cell verification inputs supplied by the Balance verifier."""

    provider: str
    contract_id: str
    endpoint: str
    asset_code: str
    report_period: date
    metric_code: str
    source_field: str
    body_sha256: str
    native_row_id: str
    source_currency: object
    raw_value: Decimal
    source_response_completed_at: datetime
    known_at: datetime
    qualification: FinancialNumericSourceQualification
    catalog_entry_id: UUID
    owner_apply_event_id: UUID
    owner_actor_id: int
    recorded_at: datetime
    approved_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class BalanceCurrencyAttributionReceipt:
    """Audit receipt for attributed CNY; raw source_currency remains explicitly None."""

    attributed_currency: str
    rule_id: str
    rule_version: str
    rule_identity: str
    evidence_identity: str
    evidence_sha256: str
    qualification_identity: str
    qualification_sha256: str
    catalog_entry_id: UUID
    owner_apply_event_id: UUID
    owner_actor_id: int
    asset_code: str
    report_period: date
    contract_id: str
    metric_code: str
    source_field: str
    balance_body_sha256: str
    native_row_id: str
    source_value: Decimal
    attribution_basis: BalanceCurrencyBasisKind
    crosscheck_evidence_sha256: str | None
    source_currency: None = field(default=None)

    def __post_init__(self) -> None:
        """Reject any receipt that fabricates a raw currency or lacks bindings."""

        if self.source_currency is not None:
            raise ValueError("receipt source_currency must remain None")
        _currency_code(self.attributed_currency, field_name="attributed_currency")
        for str_label, str_value in (
            ("rule_id", self.rule_id),
            ("rule_version", self.rule_version),
            ("rule_identity", self.rule_identity),
            ("qualification_identity", self.qualification_identity),
            ("native_row_id", self.native_row_id),
            ("contract_id", self.contract_id),
            ("metric_code", self.metric_code),
            ("source_field", self.source_field),
        ):
            _text(str_value, field_name=str_label)
        for sha_label, sha_value in (
            ("evidence_sha256", self.evidence_sha256),
            ("qualification_sha256", self.qualification_sha256),
            ("balance_body_sha256", self.balance_body_sha256),
        ):
            _sha256_text(sha_value, field_name=sha_label)
        for uuid_label, uuid_value in (
            ("catalog_entry_id", self.catalog_entry_id),
            ("owner_apply_event_id", self.owner_apply_event_id),
        ):
            if type(uuid_value) is not UUID:
                raise TypeError(f"{uuid_label} must be a UUID")
        _positive_int(self.owner_actor_id, field_name="owner_actor_id")
        _symbol(self.asset_code, field_name="asset_code")
        _plain_date(self.report_period, field_name="report_period")
        _decimal_amount(self.source_value, field_name="source_value")
        if self.attribution_basis not in _BASIS_KINDS:
            raise ValueError("attribution_basis is unsupported")
        if self.crosscheck_evidence_sha256 is not None:
            _sha256_text(self.crosscheck_evidence_sha256, field_name="crosscheck_evidence_sha256")

    def matches_query(self, query: BalanceCurrencyAttributionQuery) -> bool:
        """Verify every receipt binding equals the exact verified query inputs."""

        return (
            self.qualification_identity == query.qualification.identity
            and self.qualification_sha256 == query.qualification.content_hash
            and self.catalog_entry_id == query.catalog_entry_id
            and self.owner_apply_event_id == query.owner_apply_event_id
            and self.owner_actor_id == query.owner_actor_id
            and self.asset_code == query.asset_code
            and self.report_period == query.report_period
            and self.contract_id == query.contract_id
            and self.metric_code == query.metric_code
            and self.source_field == query.source_field
            and self.balance_body_sha256 == query.body_sha256
            and self.native_row_id == query.native_row_id
            and self.source_value == query.raw_value
            and self.source_currency is None
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize the attribution receipt for audit records."""

        return {
            "asset_code": self.asset_code,
            "attributed_currency": self.attributed_currency,
            "attribution_basis": self.attribution_basis,
            "balance_body_sha256": self.balance_body_sha256,
            "catalog_entry_id": str(self.catalog_entry_id),
            "contract_id": self.contract_id,
            "crosscheck_evidence_sha256": self.crosscheck_evidence_sha256,
            "evidence_identity": self.evidence_identity,
            "evidence_sha256": self.evidence_sha256,
            "metric_code": self.metric_code,
            "native_row_id": self.native_row_id,
            "owner_actor_id": self.owner_actor_id,
            "owner_apply_event_id": str(self.owner_apply_event_id),
            "qualification_identity": self.qualification_identity,
            "qualification_sha256": self.qualification_sha256,
            "report_period": self.report_period.isoformat(),
            "rule_id": self.rule_id,
            "rule_identity": self.rule_identity,
            "rule_version": self.rule_version,
            "schema": _RECEIPT_SCHEMA,
            "source_currency": None,
            "source_field": self.source_field,
            "source_value": canonical_decimal_text(
                str(self.source_value), field_name="source_value"
            ),
        }

    @property
    def content_hash(self) -> str:
        """Return the canonical audit digest of this receipt."""

        return _canonical_sha256(self.to_dict())


@dataclass(frozen=True, slots=True)
class BalanceCurrencyAttributionPolicy:
    """Pure evaluator combining one versioned rule, exact evidence and approval pins.

    ``approved_rule_identities`` is supplied separately from rule/evidence JSON so
    a serialized rule bundle can never approve itself. Catalog Owner approval is
    independently re-checked through ``qualification.is_eligible_at`` and the
    catalog resolver's persisted Owner apply event.
    """

    rule: BalanceCurrencyAttributionRule
    evidence: tuple[BalanceCurrencyAttributionEvidence, ...]
    approved_rule_identities: frozenset[str]

    def __post_init__(self) -> None:
        """Require exact rule, unique non-empty evidence and external approval pins."""

        if type(self.rule) is not BalanceCurrencyAttributionRule:
            raise TypeError("rule must be a typed BalanceCurrencyAttributionRule")
        if type(self.evidence) is not tuple or not self.evidence:
            raise ValueError("evidence must be a non-empty tuple")
        for item in self.evidence:
            if type(item) is not BalanceCurrencyAttributionEvidence:
                raise TypeError("evidence entries must be typed evidence records")
            if item.rule_identity != self.rule.identity:
                raise ValueError("every evidence record must bind the exact rule identity")
        keys = [
            (item.qualification_identity, item.source_field, item.balance_body_sha256)
            for item in self.evidence
        ]
        if len(set(keys)) != len(keys):
            raise ValueError("evidence contains duplicate cell bindings")
        if (
            type(self.approved_rule_identities) is not frozenset
            or not self.approved_rule_identities
        ):
            raise ValueError("approved_rule_identities must be a non-empty frozenset")
        for digest in self.approved_rule_identities:
            _sha256_text(digest, field_name="approved_rule_identities")

    def to_dict(self) -> dict[str, object]:
        """Serialize rule and evidence only; approval pins are never self-serialized."""

        return {
            "evidence": [item.to_dict() for item in self.evidence],
            "rule": self.rule.to_dict(),
            "schema": "financial-balance-currency-policy-bundle.v1",
        }

    @classmethod
    def from_payload(
        cls,
        value: object,
        *,
        approved_rule_identities: frozenset[str],
    ) -> BalanceCurrencyAttributionPolicy:
        """Restore a bundle while requiring externally supplied approval pins."""

        payload = _mapping(
            value,
            field_name="balance currency policy bundle",
            keys=frozenset({"schema", "rule", "evidence"}),
        )
        if payload.get("schema") != "financial-balance-currency-policy-bundle.v1":
            raise ValueError("policy bundle schema is unsupported")
        raw_evidence = payload.get("evidence")
        if type(raw_evidence) is not list:
            raise ValueError("policy bundle evidence must be a JSON array")
        result = cls(
            rule=BalanceCurrencyAttributionRule.from_payload(payload.get("rule")),
            evidence=tuple(
                BalanceCurrencyAttributionEvidence.from_payload(item) for item in raw_evidence
            ),
            approved_rule_identities=approved_rule_identities,
        )
        if not _same_wire(payload, result.to_dict()):
            raise ValueError("policy bundle does not round-trip exactly")
        return result

    def evaluate(
        self, query: BalanceCurrencyAttributionQuery
    ) -> BalanceCurrencyAttributionReceipt | None:
        """Return an attribution receipt only if every rule and evidence gate holds."""

        try:
            return self._evaluate(query)
        except (ArithmeticError, AttributeError, LookupError, TypeError, ValueError):
            return None

    def _evaluate(
        self, query: BalanceCurrencyAttributionQuery
    ) -> BalanceCurrencyAttributionReceipt | None:
        if type(query) is not BalanceCurrencyAttributionQuery:
            return None
        rule = self.rule
        qualification = query.qualification
        if (
            rule.content_hash not in self.approved_rule_identities
            or query.source_currency is not None
            or type(query.raw_value) is not Decimal
            or not query.raw_value.is_finite()
            or query.provider != rule.provider
            or query.contract_id != rule.balance_contract_id
            or query.endpoint != rule.endpoint
            or qualification.endpoint != rule.endpoint
            or qualification.contract.provider != query.provider
            or qualification.contract.source_field != query.source_field
            or qualification.contract.metric_code != query.metric_code
            or query.source_field not in rule.source_fields
            or query.asset_code not in rule.pool_member_codes
            or query.report_period != rule.report_period
        ):
            return None
        if not (
            rule.effective_from <= query.source_response_completed_at < rule.effective_until
            and rule.effective_from <= query.known_at < rule.effective_until
        ):
            return None
        if not qualification.is_eligible_at(
            known_at=query.known_at,
            source_response_completed_at=query.source_response_completed_at,
            recorded_at=query.recorded_at,
            approved_at=query.approved_at,
            revoked_at=query.revoked_at,
        ):
            return None

        matches = tuple(
            item
            for item in self.evidence
            if item.qualification_identity == qualification.identity
            and item.source_field == query.source_field
            and item.balance_body_sha256 == query.body_sha256
            and item.asset_code == query.asset_code
        )
        if len(matches) != 1:
            return None
        evidence = matches[0]
        if (
            evidence.source_currency is not None
            or evidence.rule_identity != rule.identity
            or evidence.qualification_identity != qualification.identity
            or evidence.qualification_sha256 != qualification.content_hash
            or evidence.report_period != rule.report_period
            or evidence.consolidation_scope != rule.consolidation_scope
            or evidence.native_row_id != query.native_row_id
            or evidence.statutory_document_sha256 not in qualification.source_applicability.split()
            or evidence.balance_value != query.raw_value
            or evidence.yuan_amount != query.raw_value
            or evidence.report_decimal * Decimal(evidence.report_scale_to_yuan)
            != evidence.yuan_amount
            or not rule.allows_header_scale(
                evidence.report_header_unit, evidence.report_scale_to_yuan, kind=evidence.basis_kind
            )
        ):
            return None

        if evidence.basis_kind == "interim_rmb_policy_scale_header":
            policy = evidence.interim_policy
            if (
                type(policy) is not BalanceInterimPolicyEvidence
                or policy.functional_currency != rule.attributed_currency
                or policy.report_period_end not in rule.allowed_policy_period_ends
                or any(
                    marker not in policy.policy_excerpt for marker in rule.policy_required_markers
                )
            ):
                return None

        basis: BalanceCurrencyBasisKind = evidence.basis_kind
        return BalanceCurrencyAttributionReceipt(
            attributed_currency=rule.attributed_currency,
            rule_id=rule.rule_id,
            rule_version=rule.rule_version,
            rule_identity=rule.identity,
            evidence_identity=f"{_EVIDENCE_SCHEMA}:{evidence.content_hash}",
            evidence_sha256=evidence.content_hash,
            qualification_identity=qualification.identity,
            qualification_sha256=qualification.content_hash,
            catalog_entry_id=query.catalog_entry_id,
            owner_apply_event_id=query.owner_apply_event_id,
            owner_actor_id=query.owner_actor_id,
            asset_code=query.asset_code,
            report_period=query.report_period,
            contract_id=query.contract_id,
            metric_code=query.metric_code,
            source_field=query.source_field,
            balance_body_sha256=query.body_sha256,
            native_row_id=query.native_row_id,
            source_value=query.raw_value,
            attribution_basis=basis,
            crosscheck_evidence_sha256=evidence.crosscheck_evidence_sha256,
        )


__all__ = [
    "BalanceCurrencyAttributionEvidence",
    "BalanceCurrencyAttributionPolicy",
    "BalanceCurrencyAttributionQuery",
    "BalanceCurrencyAttributionReceipt",
    "BalanceCurrencyAttributionRule",
    "BalanceCurrencyBasisKind",
    "BalanceCurrencyHeaderScale",
    "BalanceInterimPolicyEvidence",
]
