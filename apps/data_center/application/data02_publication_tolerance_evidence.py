"""Offline four-Publication numeric tolerance evidence for DATA-02.

The parser accepts a caller-captured ``select_only`` envelope.  It binds the
frozen universe, immutable Publication identities, publication policy content,
numeric tolerance policy content, units and every member/field comparison.  It
does not discover thresholds, query storage, call providers or authorize a
production action.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final, TypeAlias
from uuid import NAMESPACE_URL, UUID, uuid5

from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    CoverageSnapshot,
    PublicationFactReference,
    PublicationScopeBlock,
    PublicationState,
)
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.numeric_tolerance import (
    NumericToleranceComparison,
    NumericToleranceField,
    NumericToleranceFieldV2,
    NumericTolerancePolicy,
    NumericTolerancePolicyV2,
    compare_numeric_value,
    numeric_unit_text_v2,
    valid_reconciliation_key,
)
from apps.data_center.domain.publication_evidence import validate_publication_evidence
from apps.data_center.domain.publication_snapshot_policy import validate_publication_snapshot_policy

from .market_provider_rehearsal import rehearsal_digest
from .publication_utils import publication_hash, publication_member_from_reference
from .s6_market_graph_task_result import CORE_MARKET_DATASETS, validate_market_graph_task_result


class Data02PublicationToleranceEvidenceError(ValueError):
    """Raised when four-Publication numeric evidence is incomplete or altered."""


_TolerancePolicy: TypeAlias = NumericTolerancePolicy | NumericTolerancePolicyV2


_CORE_DATASETS: Final[tuple[str, ...]] = (
    "equity.financial.fact",
    "equity.price.bar",
    "equity.quote.snapshot",
    "equity.valuation.fact",
)
_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_.:/|-]{1,256}$")
_COMMIT_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_TOP_LEVEL_KEYS: Final[frozenset[str]] = frozenset(
    {"candidate", "captured_at", "datasets", "read_mode", "schema_version", "universe"}
)
_CANDIDATE_KEYS: Final[frozenset[str]] = frozenset(
    {"commit", "matrix_sha256", "oci_revision", "version"}
)
_UNIVERSE_KEYS: Final[frozenset[str]] = frozenset({"denominator", "universe_hash"})
_DATASET_KEYS: Final[frozenset[str]] = frozenset(
    {
        "comparisons",
        "dataset_key",
        "members",
        "observed_at",
        "observed_snapshot_hash",
        "observed_source",
        "publication",
        "publication_policy",
        "reference_snapshot_hash",
        "reference_source",
        "tolerance_policy",
    }
)
_PUBLICATION_KEYS: Final[frozenset[str]] = frozenset(
    {
        "covered_asset_count",
        "member_count",
        "policy_identity",
        "published_at",
        "publication_hash",
        "publication_id",
    }
)
_PUBLICATION_POLICY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "allow_partial",
        "conflict_action",
        "content_hash",
        "contract_version",
        "minimum_coverage_ratio",
        "policy_version",
        "required_evidence",
        "retention_days",
        "schema_version",
    }
)
_TOLERANCE_POLICY_KEYS: Final[frozenset[str]] = frozenset(
    {"content_hash", "fields", "identity", "policy_version", "rule"}
)
_TOLERANCE_POLICY_V2_KEYS: Final[frozenset[str]] = _TOLERANCE_POLICY_KEYS | {"selector"}
_TOLERANCE_FIELD_KEYS: Final[frozenset[str]] = frozenset(
    {"absolute_tolerance", "field_name", "relative_tolerance", "unit"}
)
_COMPARISON_KEYS: Final[frozenset[str]] = frozenset(
    {"canonical_value", "field_name", "natural_key", "observed_value", "unit"}
)
_MEMBER_KEYS: Final[frozenset[str]] = frozenset(
    {
        "available_at",
        "fact_content_hash",
        "fact_pk",
        "fact_table",
        "fetched_at",
        "natural_key",
        "observed_at",
        "quality_status",
        "raw_payload_hash",
        "raw_payload_scope",
        "revision_number",
        "source",
        "source_published_at",
        "source_record_id",
    }
)
_REGISTRY_KEYS: Final[frozenset[str]] = frozenset({"policies", "schema_version", "status"})
_REGISTRY_POLICY_KEYS: Final[frozenset[str]] = frozenset(
    set(_TOLERANCE_POLICY_KEYS) | {"approval", "dataset_key"}
)
_APPROVAL_KEYS: Final[frozenset[str]] = frozenset({"approved_at", "approved_by", "receipt_sha256"})


def _decode_strict_json(payload: bytes, *, label: str) -> object:
    """Decode UTF-8 JSON while rejecting duplicate keys and non-finite constants."""

    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        decoded: dict[str, object] = {}
        for key, value in pairs:
            if key in decoded:
                raise Data02PublicationToleranceEvidenceError(
                    f"{label} contains duplicate object key: {key}"
                )
            decoded[key] = value
        return decoded

    def reject_constant(value: str) -> object:
        raise Data02PublicationToleranceEvidenceError(
            f"{label} contains non-finite numeric constant: {value}"
        )

    try:
        return json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Data02PublicationToleranceEvidenceError(f"{label} must be UTF-8 JSON") from exc


def _mapping(value: object, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(type(key) is not str for key in value):
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be an object")
    return value


def _sequence(value: object, field_name: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be an array")
    return value


def _exact_keys(value: Mapping[str, object], expected: frozenset[str], field_name: str) -> None:
    actual = frozenset(value)
    if actual != expected:
        raise Data02PublicationToleranceEvidenceError(
            f"{field_name} keys changed "
            f"(missing={sorted(expected - actual)}, extra={sorted(actual - expected)})"
        )


def _token(value: object, field_name: str) -> str:
    if type(value) is not str or _TOKEN_RE.fullmatch(value) is None:
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be a bounded token")
    return value


def _natural_key(
    value: object,
    field_name: str,
    *,
    dataset_key: str,
    source: str | None = None,
    observed_at: datetime | None = None,
) -> str:
    if type(value) is not str or not valid_reconciliation_key(
        value, dataset_key=dataset_key, source=source, observed_at=observed_at
    ):
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be a bounded natural key")
    return value


def _digest(value: object, field_name: str) -> str:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be a lowercase SHA-256")
    return value


def _decimal_input(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be a decimal string")
    return value


def _positive_int(value: object, field_name: str) -> int:
    if type(value) is not int or value <= 0:
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be a positive integer")
    return value


def _utc(value: object, field_name: str) -> datetime:
    if type(value) is not str or not value.endswith("Z"):
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must use UTC-Z")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise Data02PublicationToleranceEvidenceError(
            f"{field_name} must be ISO-8601 UTC-Z"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must use UTC-Z")
    return parsed.astimezone(UTC)


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _member_time(value: object, field_name: str, *, optional: bool = False) -> datetime | None:
    if value is None and optional:
        return None
    if type(value) is not str:
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be UTC ISO-8601")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must be UTC ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise Data02PublicationToleranceEvidenceError(f"{field_name} must use UTC")
    return parsed.astimezone(UTC)


def _optional_time_text(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _reference_to_dict(reference: PublicationFactReference) -> dict[str, object]:
    return {
        "available_at": _optional_time_text(reference.available_at),
        "fact_content_hash": reference.fact_content_hash,
        "fact_pk": reference.fact_pk,
        "fact_table": reference.fact_table,
        "fetched_at": _optional_time_text(reference.fetched_at),
        "natural_key": reference.natural_key,
        "observed_at": reference.observed_at.isoformat(),
        "quality_status": reference.quality_status,
        "raw_payload_hash": reference.raw_payload_hash,
        "raw_payload_scope": reference.raw_payload_scope,
        "revision_number": reference.revision_number,
        "source": reference.source,
        "source_published_at": _optional_time_text(reference.source_published_at),
        "source_record_id": reference.source_record_id,
    }


def _parse_members(value: object, *, dataset_key: str) -> tuple[PublicationFactReference, ...]:
    raw_members = _sequence(value, f"{dataset_key}.members")
    members: list[PublicationFactReference] = []
    for index, member_value in enumerate(raw_members):
        raw = _mapping(member_value, f"{dataset_key}.members[{index}]")
        _exact_keys(raw, _MEMBER_KEYS, f"{dataset_key}.members[{index}]")
        revision_number = raw["revision_number"]
        if type(revision_number) is not int or revision_number <= 0:
            raise Data02PublicationToleranceEvidenceError(
                "member.revision_number must be a positive integer"
            )
        observed_at = _member_time(raw["observed_at"], "member.observed_at")
        if observed_at is None:
            raise Data02PublicationToleranceEvidenceError("member.observed_at is required")
        source = _token(raw["source"], "member.source")
        natural_key = _natural_key(
            raw["natural_key"],
            "member.natural_key",
            dataset_key=dataset_key,
            source=source,
            observed_at=observed_at,
        )
        # The quote writer falls back to the full natural key when no external ID exists.
        source_record_id = (
            natural_key
            if "+" in natural_key and raw["source_record_id"] == natural_key
            else _token(raw["source_record_id"], "member.source_record_id")
        )
        try:
            members.append(
                PublicationFactReference(
                    natural_key=natural_key,
                    source=source,
                    source_record_id=source_record_id,
                    fact_table=_token(raw["fact_table"], "member.fact_table"),
                    fact_pk=_token(raw["fact_pk"], "member.fact_pk"),
                    observed_at=observed_at,
                    raw_payload_hash=_digest(raw["raw_payload_hash"], "member.raw_payload_hash"),
                    quality_status=_token(raw["quality_status"], "member.quality_status"),
                    revision_number=revision_number,
                    available_at=_member_time(
                        raw["available_at"], "member.available_at", optional=True
                    ),
                    fetched_at=_member_time(raw["fetched_at"], "member.fetched_at", optional=True),
                    source_published_at=_member_time(
                        raw["source_published_at"],
                        "member.source_published_at",
                        optional=True,
                    ),
                    raw_payload_scope=_token(raw["raw_payload_scope"], "member.raw_payload_scope"),
                    fact_content_hash=_digest(raw["fact_content_hash"], "member.fact_content_hash"),
                )
            )
        except (TypeError, ValueError) as exc:
            raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
    ordered = tuple(sorted(members, key=lambda member: member.natural_key))
    natural_keys = [member.natural_key for member in ordered]
    if not ordered or len(natural_keys) != len(set(natural_keys)):
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} Publication member natural keys must be non-empty and unique"
        )
    return ordered


def _member_identity_hash(members: tuple[PublicationFactReference, ...]) -> str:
    payload = [_reference_to_dict(member) for member in members]
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _numeric_snapshot_hash(
    *,
    dataset_key: str,
    source: str,
    value_kind: str,
    comparisons: Sequence[NumericToleranceComparison],
) -> str:
    """Bind one source snapshot digest to the exact compared values."""

    values = [
        {
            "field_name": comparison.field_name,
            "natural_key": comparison.natural_key,
            "unit": comparison.unit,
            "value": (
                comparison.canonical_value
                if value_kind == "canonical"
                else comparison.observed_value
            ),
        }
        for comparison in comparisons
    ]
    encoded = json.dumps(
        {
            "dataset_key": dataset_key,
            "encoding": "data02-numeric-snapshot-v1",
            "source": source,
            "value_kind": value_kind,
            "values": values,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _current_publication_id(dataset_key: str, publication_hash_value: str) -> str:
    """Rebuild the canonical current Publication UUID from its content hash."""

    return str(
        uuid5(
            NAMESPACE_URL,
            f"agomtradepro:{dataset_key}:current:{publication_hash_value}",
        )
    )


def _covered_asset_codes_hash(asset_codes: set[str]) -> str:
    """Hash the exact normalized covered-asset set with the backfill schema."""

    encoded = json.dumps(
        {
            "asset_codes": sorted(asset_codes),
            "schema": "active-a-share-universe.v1",
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class Data02PublicationToleranceDataset:
    """One Publication and its complete numeric reconciliation evidence."""

    dataset_key: str
    observed_at: datetime
    reference_source: str
    observed_source: str
    reference_snapshot_hash: str
    observed_snapshot_hash: str
    publication_id: str
    publication_hash: str
    published_at: datetime
    member_count: int
    covered_asset_count: int
    covered_asset_codes_hash: str
    publication_policy: PublicationPolicy
    tolerance_policy: _TolerancePolicy
    tolerance_approval: dict[str, str]
    members: tuple[PublicationFactReference, ...]
    member_identity_hash: str
    comparisons: tuple[NumericToleranceComparison, ...]
    scope_blocks: tuple[PublicationScopeBlock, ...] = ()

    @property
    def breach_count(self) -> int:
        """Return the number of field comparisons outside both tolerances."""

        return sum(comparison.breached for comparison in self.comparisons)

    def to_dict(self) -> dict[str, object]:
        """Return deterministic, source- and policy-bound dataset evidence."""

        return {
            "breach_count": self.breach_count,
            "comparisons": [comparison.to_dict() for comparison in self.comparisons],
            "dataset_key": self.dataset_key,
            "covered_asset_codes_hash": self.covered_asset_codes_hash,
            "member_identity_hash": self.member_identity_hash,
            "members": [_reference_to_dict(member) for member in self.members],
            "observed_at": _utc_text(self.observed_at),
            "observed_snapshot_hash": self.observed_snapshot_hash,
            "observed_source": self.observed_source,
            "publication": {
                "covered_asset_count": self.covered_asset_count,
                "member_count": self.member_count,
                "policy_identity": self.publication_policy.identity,
                "published_at": _utc_text(self.published_at),
                "publication_hash": self.publication_hash,
                "publication_id": self.publication_id,
                **(
                    {"scope_blocks": [block.to_dict() for block in self.scope_blocks]}
                    if self.scope_blocks
                    else {}
                ),
            },
            "publication_policy": {
                "content_hash": self.publication_policy.content_hash,
                "identity": self.publication_policy.identity,
            },
            "reconciliation_passed": self.breach_count == 0,
            "reference_snapshot_hash": self.reference_snapshot_hash,
            "reference_source": self.reference_source,
            "tolerance_policy": {
                "content_hash": self.tolerance_policy.content_hash,
                "fields": [field.to_dict() for field in self.tolerance_policy.fields],
                "identity": self.tolerance_policy.identity,
                "policy_version": self.tolerance_policy.policy_version,
                "rule": self.tolerance_policy.rule,
                "approval": dict(self.tolerance_approval),
                **(
                    {"selector": self.tolerance_policy.selector}
                    if isinstance(self.tolerance_policy, NumericTolerancePolicyV2)
                    else {}
                ),
            },
        }


@dataclass(frozen=True, slots=True)
class Data02PublicationToleranceEvidence:
    """Exact four-Publication report that cannot authorize production."""

    candidate: dict[str, str]
    captured_at: datetime
    denominator: int
    universe_hash: str
    policy_registry_sha256: str
    datasets: tuple[Data02PublicationToleranceDataset, ...]
    format_version: int = 1
    prepare_receipt_sha256: str | None = None

    @property
    def breach_count(self) -> int:
        """Return the total number of governed field breaches."""

        return sum(dataset.breach_count for dataset in self.datasets)

    @property
    def reconciliation_passed(self) -> bool:
        """Return whether every comparison is within its bound policy."""

        return self.breach_count == 0

    def to_dict(self) -> dict[str, object]:
        """Return canonical evidence without implying runtime enablement."""

        return {
            "breach_count": self.breach_count,
            "candidate": dict(self.candidate),
            "captured_at": _utc_text(self.captured_at),
            "datasets": [dataset.to_dict() for dataset in self.datasets],
            "evidence_scope": "data02_four_publication_numeric_tolerance",
            "production_claim": False,
            "production_ready": False,
            "policy_registry_sha256": self.policy_registry_sha256,
            **(
                {"prepare_receipt_sha256": self.prepare_receipt_sha256}
                if self.prepare_receipt_sha256 is not None
                else {}
            ),
            "read_mode": "select_only",
            "reconciliation_passed": self.reconciliation_passed,
            "runtime_enablement": "not_authorized",
            "schema_version": f"data02-four-publication-tolerance-evidence.v{self.format_version}",
            "universe": {
                "denominator": self.denominator,
                "universe_hash": self.universe_hash,
            },
        }


def _parse_candidate(value: object) -> dict[str, str]:
    raw = _mapping(value, "candidate")
    _exact_keys(raw, _CANDIDATE_KEYS, "candidate")
    commit = raw["commit"]
    if type(commit) is not str or _COMMIT_RE.fullmatch(commit) is None:
        raise Data02PublicationToleranceEvidenceError("candidate.commit must be a 40-character SHA")
    return {
        "commit": commit,
        "matrix_sha256": _digest(raw["matrix_sha256"], "candidate.matrix_sha256"),
        "oci_revision": _token(raw["oci_revision"], "candidate.oci_revision"),
        "version": _token(raw["version"], "candidate.version"),
    }


def _parse_publication_policy(
    value: object, *, dataset_key: str, expected_identity: str
) -> PublicationPolicy:
    raw = _mapping(value, f"{dataset_key}.publication_policy")
    _exact_keys(raw, _PUBLICATION_POLICY_KEYS, f"{dataset_key}.publication_policy")
    required_raw = _sequence(raw["required_evidence"], "publication_policy.required_evidence")
    required = tuple(
        _token(item, "publication_policy.required_evidence[]") for item in required_raw
    )
    ratio = raw["minimum_coverage_ratio"]
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
        raise Data02PublicationToleranceEvidenceError(
            "publication_policy.minimum_coverage_ratio must be numeric"
        )
    allow_partial = raw["allow_partial"]
    retention_days = raw["retention_days"]
    if type(allow_partial) is not bool or type(retention_days) is not int:
        raise Data02PublicationToleranceEvidenceError(
            "publication policy boolean/integer fields are invalid"
        )
    try:
        policy = PublicationPolicy(
            dataset=DatasetKey(
                dataset_key,
                _token(raw["contract_version"], "publication_policy.contract_version"),
                _token(raw["schema_version"], "publication_policy.schema_version"),
            ),
            minimum_coverage_ratio=float(ratio),
            allow_partial=allow_partial,
            conflict_action=_token(raw["conflict_action"], "publication_policy.conflict_action"),
            required_evidence=required,
            retention_days=retention_days,
            policy_version=_token(raw["policy_version"], "publication_policy.policy_version"),
        )
    except (TypeError, ValueError) as exc:
        raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
    supplied_hash = _digest(raw["content_hash"], "publication_policy.content_hash")
    if supplied_hash != policy.content_hash:
        raise Data02PublicationToleranceEvidenceError("publication policy content_hash mismatch")
    if not policy.uses_versioned_evidence or expected_identity != policy.identity:
        raise Data02PublicationToleranceEvidenceError("publication policy identity mismatch")
    return policy


def _parse_tolerance_policy(
    value: object, *, dataset_key: str, format_version: int = 1
) -> _TolerancePolicy:
    """Parse only the explicitly selected policy version and its exact field set."""

    raw = _mapping(value, f"{dataset_key}.tolerance_policy")
    expected_fields = _TOLERANCE_POLICY_V2_KEYS if format_version == 2 else _TOLERANCE_POLICY_KEYS
    _exact_keys(raw, expected_fields, f"{dataset_key}.tolerance_policy")
    fields: list[dict[str, str]] = []
    for index, field_value in enumerate(_sequence(raw["fields"], "tolerance_policy.fields")):
        field = _mapping(field_value, f"tolerance_policy.fields[{index}]")
        _exact_keys(field, _TOLERANCE_FIELD_KEYS, f"tolerance_policy.fields[{index}]")
        try:
            fields.append(
                {
                    "field_name": _token(field["field_name"], "tolerance field_name"),
                    "unit": (
                        numeric_unit_text_v2(field["unit"])
                        if format_version == 2
                        else _token(field["unit"], "tolerance unit")
                    ),
                    "absolute_tolerance": _decimal_input(
                        field["absolute_tolerance"], "tolerance absolute_tolerance"
                    ),
                    "relative_tolerance": _decimal_input(
                        field["relative_tolerance"], "tolerance relative_tolerance"
                    ),
                }
            )
        except (TypeError, ValueError) as exc:
            raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
    try:
        version = _token(raw["policy_version"], "tolerance_policy.policy_version")
        rule = _token(raw["rule"], "tolerance_policy.rule")
        policy: _TolerancePolicy
        if format_version == 2:
            policy = NumericTolerancePolicyV2(
                dataset_key=dataset_key,
                policy_version=version,
                rule=rule,
                fields=tuple(NumericToleranceFieldV2(**field) for field in fields),
                selector=_token(raw["selector"], "tolerance_policy.selector"),
            )
        else:
            policy = NumericTolerancePolicy(
                dataset_key=dataset_key,
                policy_version=version,
                rule=rule,
                fields=tuple(NumericToleranceField(**field) for field in fields),
            )
    except (TypeError, ValueError) as exc:
        raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
    if _digest(raw["content_hash"], "tolerance_policy.content_hash") != policy.content_hash:
        raise Data02PublicationToleranceEvidenceError("tolerance policy content_hash mismatch")
    if _token(raw["identity"], "tolerance_policy.identity") != policy.identity:
        raise Data02PublicationToleranceEvidenceError("tolerance policy identity mismatch")
    return policy


def _parse_policy_registry(
    payload: bytes,
    *,
    captured_at: datetime,
    format_version: int = 1,
) -> tuple[dict[str, tuple[_TolerancePolicy, dict[str, str]]], str]:
    if type(payload) is not bytes or not payload:
        raise Data02PublicationToleranceEvidenceError(
            "policy_registry_payload must be non-empty bytes"
        )
    decoded = _decode_strict_json(payload, label="numeric tolerance policy registry")
    raw = _mapping(decoded, "policy_registry")
    _exact_keys(raw, _REGISTRY_KEYS, "policy_registry")
    if raw["schema_version"] != f"data02-numeric-tolerance-policy-registry.v{format_version}":
        raise Data02PublicationToleranceEvidenceError(
            "numeric tolerance policy registry schema_version is unsupported"
        )
    if raw["status"] != "active":
        raise Data02PublicationToleranceEvidenceError(
            "numeric tolerance policy registry must be active"
        )
    registered: dict[str, tuple[_TolerancePolicy, dict[str, str]]] = {}
    for index, policy_value in enumerate(_sequence(raw["policies"], "policy_registry.policies")):
        policy_raw = _mapping(policy_value, f"policy_registry.policies[{index}]")
        _exact_keys(
            policy_raw,
            _REGISTRY_POLICY_KEYS | {"selector"} if format_version == 2 else _REGISTRY_POLICY_KEYS,
            f"policy_registry.policies[{index}]",
        )
        dataset_key = _token(policy_raw["dataset_key"], "policy_registry.dataset_key")
        if dataset_key in registered:
            raise Data02PublicationToleranceEvidenceError(
                "numeric tolerance policy registry datasets must be unique"
            )
        registry_fields = (
            _TOLERANCE_POLICY_V2_KEYS if format_version == 2 else _TOLERANCE_POLICY_KEYS
        )
        tolerance_payload = {key: policy_raw[key] for key in registry_fields}
        policy = _parse_tolerance_policy(
            tolerance_payload, dataset_key=dataset_key, format_version=format_version
        )
        approval_raw = _mapping(policy_raw["approval"], "policy_registry.approval")
        _exact_keys(approval_raw, _APPROVAL_KEYS, "policy_registry.approval")
        approved_at = _utc(approval_raw["approved_at"], "policy_registry.approved_at")
        if approved_at > captured_at:
            raise Data02PublicationToleranceEvidenceError(
                "numeric tolerance policy approval is after captured_at"
            )
        approval = {
            "approved_at": _utc_text(approved_at),
            "approved_by": _token(approval_raw["approved_by"], "policy_registry.approved_by"),
            "receipt_sha256": _digest(
                approval_raw["receipt_sha256"], "policy_registry.receipt_sha256"
            ),
        }
        registered[dataset_key] = (policy, approval)
    if tuple(sorted(registered)) != _CORE_DATASETS:
        raise Data02PublicationToleranceEvidenceError(
            "numeric tolerance policy registry must contain exactly the four core datasets"
        )
    return registered, hashlib.sha256(payload).hexdigest()


def _parse_scope_blocks(value: object, *, dataset_key: str) -> tuple[PublicationScopeBlock, ...]:
    """Accept only the canonical market writer's per-asset encoding."""

    rows = _sequence(value, "publication.scope_blocks")
    if not rows or dataset_key not in CORE_MARKET_DATASETS:
        raise Data02PublicationToleranceEvidenceError("scope blocks require partial market data")
    blocks: list[PublicationScopeBlock] = []
    for item in rows:
        raw = _mapping(item, "publication.scope_blocks[]")
        try:
            block = PublicationScopeBlock(
                asset_code=_token(raw.get("asset_code"), "asset_code"),
                reason_code=_token(raw.get("reason_code"), "reason_code"),
                target_trade_date=date.fromisoformat(
                    _token(raw.get("target_trade_date"), "target_trade_date")
                ),
                source=_token(raw.get("source"), "source"),
                publication_run_id=_token(raw.get("publication_run_id"), "publication_run_id"),
                policy_version=_token(raw.get("policy_version"), "policy_version"),
                publication_id=_token(raw.get("publication_id"), "publication_id"),
                evidence_source=(
                    ""
                    if dataset_key == "equity.valuation.fact"
                    else _token(raw.get("evidence_source"), "evidence_source")
                ),
            )
        except ValueError as exc:
            raise Data02PublicationToleranceEvidenceError("invalid scope block") from exc
        if raw != block.to_dict():
            raise Data02PublicationToleranceEvidenceError("noncanonical scope block")
        blocks.append(block)
    return tuple(blocks)


def _parse_dataset(
    value: object,
    *,
    denominator: int,
    universe_hash: str,
    captured_at: datetime,
    registered_policies: Mapping[str, tuple[_TolerancePolicy, dict[str, str]]],
    format_version: int = 1,
) -> Data02PublicationToleranceDataset:
    raw = _mapping(value, "datasets[]")
    _exact_keys(raw, _DATASET_KEYS, "datasets[]")
    dataset_key = _token(raw["dataset_key"], "dataset_key")
    observed_at = _utc(raw["observed_at"], f"{dataset_key}.observed_at")
    if observed_at > captured_at:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key}.observed_at cannot be after captured_at"
        )
    reference_source = _token(raw["reference_source"], "reference_source")
    observed_source = _token(raw["observed_source"], "observed_source")
    if format_version == 1 and reference_source == observed_source:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} reference and observed sources must differ"
        )
    if format_version == 2 and reference_source != observed_source:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} v2 reconciliation requires the same provider"
        )
    publication_raw = _mapping(raw["publication"], f"{dataset_key}.publication")
    scoped = format_version == 2 and "scope_blocks" in publication_raw
    _exact_keys(
        publication_raw,
        _PUBLICATION_KEYS | {"scope_blocks"} if scoped else _PUBLICATION_KEYS,
        f"{dataset_key}.publication",
    )
    scope_blocks = (
        _parse_scope_blocks(publication_raw["scope_blocks"], dataset_key=dataset_key)
        if scoped
        else ()
    )
    member_count = _positive_int(publication_raw["member_count"], "publication.member_count")
    covered_asset_count = _positive_int(
        publication_raw["covered_asset_count"], "publication.covered_asset_count"
    )
    if covered_asset_count + len(scope_blocks) != denominator:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} publication does not cover the frozen denominator"
        )
    policy_identity = _token(publication_raw["policy_identity"], "publication.policy_identity")
    published_at = _utc(publication_raw["published_at"], "publication.published_at")
    if published_at > captured_at:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} publication.published_at cannot be after captured_at"
        )
    publication_policy = _parse_publication_policy(
        raw["publication_policy"],
        dataset_key=dataset_key,
        expected_identity=policy_identity,
    )
    tolerance_policy = _parse_tolerance_policy(
        raw["tolerance_policy"], dataset_key=dataset_key, format_version=format_version
    )
    registered = registered_policies.get(dataset_key)
    if registered is None or registered[0] != tolerance_policy:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} tolerance policy is not the approved registry policy"
        )
    tolerance_approval = registered[1]
    members = _parse_members(raw["members"], dataset_key=dataset_key)
    if len(members) != member_count:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} Publication member_count does not match member identities"
        )
    fact_identities = [(member.fact_table, member.fact_pk) for member in members]
    if len(fact_identities) != len(set(fact_identities)):
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} Publication fact identities must be unique"
        )
    try:
        validate_publication_evidence(
            publication_policy,
            members,
            published_at=published_at,
            knowledge_cutoff=captured_at,
        )
    except (TypeError, ValueError) as exc:
        raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
    covered_assets = {member.natural_key.split(":", 1)[0].strip().upper() for member in members}
    if len(covered_assets) != covered_asset_count:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} covered_asset_count does not match member identities"
        )
    covered_asset_codes_hash = _covered_asset_codes_hash(covered_assets)
    excluded = {block.asset_code for block in scope_blocks}
    if len(excluded) != len(scope_blocks) or covered_assets & excluded:
        raise Data02PublicationToleranceEvidenceError("scope blocks must partition the universe")
    partition_hash = (
        _covered_asset_codes_hash(covered_assets | excluded)
        if excluded
        else covered_asset_codes_hash
    )
    if partition_hash != universe_hash:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} covered assets do not match the frozen universe hash"
        )
    supplied_publication_hash = _digest(
        publication_raw["publication_hash"], "publication.publication_hash"
    )
    if (
        publication_hash(
            members, policy_identity=publication_policy.identity, scope_blocks=scope_blocks
        )
        != supplied_publication_hash
    ):
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} Publication hash does not match member identities"
        )
    publication_id = _token(publication_raw["publication_id"], "publication.publication_id")
    if publication_id != _current_publication_id(dataset_key, supplied_publication_hash):
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} Publication id does not match its canonical current identity"
        )
    tolerance_by_field = {field.field_name: field for field in tolerance_policy.fields}
    if isinstance(tolerance_policy, NumericTolerancePolicyV2):
        try:
            tolerance_policy.validate_member_coverage(
                tuple((member.natural_key, member.source) for member in members)
            )
        except (TypeError, ValueError) as exc:
            raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
    expected_by_member: dict[str, set[str]] = {}
    for member in members:
        if format_version == 2 and member.source != reference_source:
            raise Data02PublicationToleranceEvidenceError(
                "v2 member provider differs from the compared source"
            )
        try:
            selected = (
                tolerance_policy.fields_for_member(member.natural_key, source=member.source)
                if isinstance(tolerance_policy, NumericTolerancePolicyV2)
                else tolerance_policy.fields
            )
        except (TypeError, ValueError) as exc:
            raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
        expected_by_member[member.natural_key] = {field.field_name for field in selected}
    comparisons_raw = _sequence(raw["comparisons"], f"{dataset_key}.comparisons")
    comparisons: list[NumericToleranceComparison] = []
    identities: set[tuple[str, str]] = set()
    fields_by_natural_key: dict[str, set[str]] = {}
    for index, comparison_value in enumerate(comparisons_raw):
        comparison_raw = _mapping(comparison_value, f"comparisons[{index}]")
        _exact_keys(comparison_raw, _COMPARISON_KEYS, f"comparisons[{index}]")
        natural_key = _natural_key(
            comparison_raw["natural_key"], "comparison.natural_key", dataset_key=dataset_key
        )
        field_name = _token(comparison_raw["field_name"], "comparison.field_name")
        tolerance = tolerance_by_field.get(field_name)
        if tolerance is None:
            raise Data02PublicationToleranceEvidenceError(
                f"comparison field {field_name} is absent from tolerance policy"
            )
        if format_version == 2 and field_name not in expected_by_member.get(natural_key, set()):
            raise Data02PublicationToleranceEvidenceError(
                "comparison field does not match the selected member metric"
            )
        identity = (natural_key, field_name)
        if identity in identities:
            raise Data02PublicationToleranceEvidenceError(
                "comparison natural_key/field identities must be unique"
            )
        identities.add(identity)
        fields_by_natural_key.setdefault(natural_key, set()).add(field_name)
        try:
            comparisons.append(
                compare_numeric_value(
                    natural_key=natural_key,
                    tolerance=tolerance,
                    unit=(
                        numeric_unit_text_v2(comparison_raw["unit"])
                        if format_version == 2
                        else _token(comparison_raw["unit"], "comparison.unit")
                    ),
                    canonical_value=_decimal_input(
                        comparison_raw["canonical_value"], "comparison.canonical_value"
                    ),
                    observed_value=_decimal_input(
                        comparison_raw["observed_value"], "comparison.observed_value"
                    ),
                )
            )
        except (TypeError, ValueError) as exc:
            raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
    if len(fields_by_natural_key) != member_count or any(
        fields != expected_by_member.get(key) for key, fields in fields_by_natural_key.items()
    ):
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} comparison coverage must include every member and governed field"
        )
    if set(fields_by_natural_key) != {member.natural_key for member in members}:
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} comparison identities do not match Publication members"
        )
    ordered_comparisons = tuple(
        sorted(comparisons, key=lambda item: (item.natural_key, item.field_name))
    )
    expected_reference_snapshot_hash = _numeric_snapshot_hash(
        dataset_key=dataset_key,
        source=reference_source,
        value_kind="canonical",
        comparisons=ordered_comparisons,
    )
    expected_observed_snapshot_hash = _numeric_snapshot_hash(
        dataset_key=dataset_key,
        source=observed_source,
        value_kind="observed",
        comparisons=ordered_comparisons,
    )
    if (
        _digest(raw["reference_snapshot_hash"], "reference_snapshot_hash")
        != expected_reference_snapshot_hash
    ):
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} reference snapshot hash does not match compared values"
        )
    if (
        _digest(raw["observed_snapshot_hash"], "observed_snapshot_hash")
        != expected_observed_snapshot_hash
    ):
        raise Data02PublicationToleranceEvidenceError(
            f"{dataset_key} observed snapshot hash does not match compared values"
        )
    return Data02PublicationToleranceDataset(
        dataset_key=dataset_key,
        observed_at=observed_at,
        reference_source=reference_source,
        observed_source=observed_source,
        reference_snapshot_hash=expected_reference_snapshot_hash,
        observed_snapshot_hash=expected_observed_snapshot_hash,
        publication_id=publication_id,
        publication_hash=supplied_publication_hash,
        published_at=published_at,
        member_count=member_count,
        covered_asset_count=covered_asset_count,
        covered_asset_codes_hash=covered_asset_codes_hash,
        publication_policy=publication_policy,
        tolerance_policy=tolerance_policy,
        tolerance_approval=tolerance_approval,
        members=members,
        member_identity_hash=_member_identity_hash(members),
        comparisons=ordered_comparisons,
        scope_blocks=scope_blocks,
    )


def _s6_bytes(value: object) -> bytes:
    """Match the canonical graph receipt and ordered normalized fact seal."""

    return (
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        + "\n"
    ).encode("utf-8")


def _check_market_dataset(
    item: Data02PublicationToleranceDataset,
    header: Mapping[str, object],
    *,
    run_id: str,
    target: date,
    denominator: int,
) -> None:
    """Revalidate the policy using the true requested and eligible counts."""

    as_of = max(member.observed_at for member in item.members)
    sealed = _member_time(header.get("members_sealed_at"), "members_sealed_at")
    if (
        item.covered_asset_count != item.member_count
        or item.observed_at != as_of
        or as_of > item.published_at
        or sealed is None
        or sealed > item.published_at
        or _member_time(header.get("as_of"), "as_of") != as_of
        or _member_time(header.get("published_at"), "published_at") != item.published_at
        or header.get("publication_id") != item.publication_id
        or header.get("publication_hash") != item.publication_hash
        or header.get("policy_version") != item.publication_policy.identity
        or header.get("selected_source") != item.observed_source
        or header.get("coverage_requested_count") != denominator
        or header.get("member_count") != item.member_count
        or header.get("scope_blocks") != [block.to_dict() for block in item.scope_blocks]
    ):
        raise Data02PublicationToleranceEvidenceError("market graph publication differs")
    close = cn_market_session_close_utc(target)
    for member in item.members:
        parts = member.natural_key.split(":")
        if (
            cn_market_date_from_observation(member.observed_at) != target
            or member.observed_at < close
            or parts[0] != parts[0].upper()
            or not member.natural_key.endswith(":" + member.source)
            or (
                item.dataset_key == "equity.quote.snapshot"
                and member.natural_key
                != f"{parts[0]}:{member.observed_at.isoformat()}:{member.source}"
            )
            or (
                item.dataset_key == "equity.price.bar"
                and (
                    len(parts) < 5 or parts[1] != target.isoformat() or member.observed_at != close
                )
            )
            or (
                item.dataset_key == "equity.valuation.fact"
                and member.natural_key != f"{parts[0]}:{target.isoformat()}:{member.source}"
            )
        ):
            raise Data02PublicationToleranceEvidenceError(
                "market member differs from target session"
            )
    pub_id = item.publication_id
    publication = CanonicalPublication(
        publication_id=pub_id,
        dataset_key=item.dataset_key,
        publication_key="current",
        state=PublicationState.PUBLISHED,
        policy_version=item.publication_policy.identity,
        selected_source=item.observed_source,
        publication_hash=item.publication_hash,
        coverage=CoverageSnapshot(
            coverage_id=str(uuid5(NAMESPACE_URL, f"coverage:{pub_id}")),
            publication_id=pub_id,
            requested_count=denominator,
            eligible_count=item.covered_asset_count,
            selected_count=item.member_count,
            missing_count=len(item.scope_blocks),
            generated_at=item.published_at,
        ),
        member_count=item.member_count,
        as_of=as_of,
        published_at=item.published_at,
        run_id=run_id,
        scope_blocks=item.scope_blocks,
    )
    namespace = uuid5(NAMESPACE_URL, pub_id)
    members = tuple(
        publication_member_from_reference(
            ref,
            member_id=str(uuid5(namespace, ref.natural_key)),
            publication_id=pub_id,
            dataset_key=item.dataset_key,
        )
        for ref in item.members
    )
    validate_publication_snapshot_policy(item.publication_policy, publication, members=members)


def _check_scope_receipts(
    datasets: tuple[Data02PublicationToleranceDataset, ...],
    *,
    commit: str,
    denominator: int,
    market_graph_receipt_payload: bytes | None,
    prepare_receipt_payload: bytes | None,
    expected_prepare_receipt_sha256: str | None,
) -> None:
    """Bind all three market datasets to an externally pinned, verified S6 attempt.

    The trust anchor is the exact prepare-receipt.json file digest supplied by
    the independent verifier. Neither D1 nor the graph may declare this digest.
    This offline comparison cannot validate a live graph or approve a release.
    """

    if not any(item.scope_blocks for item in datasets):
        if any(
            value is not None
            for value in (
                market_graph_receipt_payload,
                prepare_receipt_payload,
                expected_prepare_receipt_sha256,
            )
        ):
            raise Data02PublicationToleranceEvidenceError("unused market scope receipts")
        return
    if (
        type(prepare_receipt_payload) is not bytes
        or type(market_graph_receipt_payload) is not bytes
        or hashlib.sha256(prepare_receipt_payload).hexdigest()
        != _digest(expected_prepare_receipt_sha256, "expected_prepare_receipt_sha256")
    ):
        raise Data02PublicationToleranceEvidenceError(
            "independently pinned scope receipts required"
        )
    prepare = _mapping(_decode_strict_json(prepare_receipt_payload, label="prepare"), "prepare")
    graph = _mapping(_decode_strict_json(market_graph_receipt_payload, label="graph"), "graph")
    unsigned = dict(graph)
    receipt_digest = unsigned.pop("receipt_sha256", None)
    run_id = _token(graph.get("run_id"), "graph.run_id")
    target_text = _token(graph.get("target_trade_date"), "graph.target_trade_date")
    activation = str(uuid5(NAMESPACE_URL, f"agomtradepro:current-market-activation:{run_id}"))
    attempt_id = _token(graph.get("attempt_id"), "graph.attempt_id")
    task_attempt_id = _token(graph.get("task_attempt_id"), "graph.task_attempt_id")
    image_id = _token(graph.get("execution_image_id"), "graph.execution_image_id")
    # This digest covers the original Task Monitor text, not its bounded
    # projection in the graph. The independent graph capture verified the text.
    _digest(graph.get("task_result_sha256"), "graph.task_result_sha256")
    if (
        str(UUID(run_id)) != run_id
        or re.fullmatch(r"[0-9a-f]{32}", attempt_id) is None
        or re.fullmatch(r"[0-9a-f]{32}", task_attempt_id) is None
        or re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is None
    ):
        raise Data02PublicationToleranceEvidenceError("market graph attempt identity is invalid")
    market = [item for item in datasets if item.dataset_key in CORE_MARKET_DATASETS]
    source_times = [ref.observed_at for item in market for ref in item.members]
    # The financial dataset remains complete. S6 hashes a sorted code list,
    # whereas D1 hashes the versioned active-a-share-universe envelope.
    financial = next(item for item in datasets if item.dataset_key == "equity.financial.fact")
    codes = sorted({ref.natural_key.split(":", 1)[0].upper() for ref in financial.members})
    expected = {
        "schema": "release.s6-prepare-receipt.v3",
        "outcome": "success",
        "candidate_sha": commit,
        "attempt_id": attempt_id,
        "attempt_plan_sha256": _digest(graph.get("attempt_plan_sha256"), "attempt_plan_sha256"),
        "execution_image_id": image_id,
        "target_trade_date": target_text,
        "universe_sha256": rehearsal_digest(codes),
        "current_market_graph_refresh_sha256": hashlib.sha256(
            market_graph_receipt_payload
        ).hexdigest(),
        "current_market_graph_refresh_receipt_sha256": receipt_digest,
        "current_market_graph_refresh_run_id": run_id,
        "current_market_graph_refresh_activation_id": activation,
        "current_market_graph_refresh_task_id": f"s6-market-refresh-{attempt_id}",
        "current_market_graph_refresh_attempt_id": task_attempt_id,
        "current_market_graph_refresh_source_time_min": min(source_times).isoformat(),
        "current_market_graph_refresh_source_time_max": max(source_times).isoformat(),
    }
    if (
        prepare.get("advance_isolated_market_graph") is not True
        or _positive_int(prepare.get("universe_count"), "prepare.universe_count") != denominator
        or any(prepare.get(key) != value for key, value in expected.items())
        or graph.get("schema") != "release.s6-isolated-market-graph-refresh.v2"
        or graph.get("outcome") != "success"
        or graph.get("candidate_sha") != commit
        or graph.get("activation_id") != activation
        or graph.get("task_name") != "data_center.refresh_full_market_publications"
        or graph.get("task_id") != expected["current_market_graph_refresh_task_id"]
        or graph.get("source_time_min") != min(source_times).isoformat()
        or graph.get("source_time_max") != max(source_times).isoformat()
        or _s6_bytes(graph) != market_graph_receipt_payload
        or hashlib.sha256(_s6_bytes(unsigned)).hexdigest() != receipt_digest
    ):
        raise Data02PublicationToleranceEvidenceError("scope receipts differ from frozen candidate")
    headers = [
        _mapping(header, "publication")
        for header in _sequence(graph.get("publications"), "publications")
    ]
    validate_market_graph_task_result(
        _mapping(graph.get("task_result"), "task_result"),
        headers,
        target_trade_date=target_text,
        run_id=run_id,
    )
    pointers = [_mapping(p, "pointer") for p in _sequence(graph.get("pointers"), "pointers")]
    manifests = _mapping(graph.get("member_hashes"), "member_hashes")
    facts = _mapping(graph.get("fact_hashes"), "fact_hashes")
    _exact_keys(manifests, CORE_MARKET_DATASETS, "member_hashes")
    _exact_keys(facts, CORE_MARKET_DATASETS, "fact_hashes")
    if len(pointers) != len(market):
        raise Data02PublicationToleranceEvidenceError("market graph pointer count differs")
    for item in market:
        key = item.dataset_key
        header = next(h for h in headers if h["dataset_key"] == key)
        pointer = {
            "dataset_key": key,
            "publication_id": item.publication_id,
            "publication_hash": item.publication_hash,
            "activation_id": activation,
        }
        fact_rows = [
            {
                "fact_table": ref.fact_table,
                "fact_pk": ref.fact_pk,
                "fact_content_hash": ref.fact_content_hash,
            }
            for ref in item.members
        ]
        if (
            pointer not in pointers
            or header.get("member_manifest_hash") != manifests[key]
            or publication_hash(item.members, policy_identity=item.publication_policy.identity)
            != manifests[key]
            or hashlib.sha256(_s6_bytes(fact_rows)).hexdigest() != facts[key]
        ):
            raise Data02PublicationToleranceEvidenceError(
                "market graph pointer or evidence differs"
            )
        _check_market_dataset(
            item,
            header,
            run_id=run_id,
            target=date.fromisoformat(target_text),
            denominator=denominator,
        )


def parse_data02_publication_tolerance_snapshot(
    payload: bytes,
    *,
    policy_registry_payload: bytes,
    as_of: datetime | None = None,
    market_graph_receipt_payload: bytes | None = None,
    prepare_receipt_payload: bytes | None = None,
    expected_prepare_receipt_sha256: str | None = None,
) -> Data02PublicationToleranceEvidence:
    """Parse one external four-Publication snapshot without touching storage."""

    if type(payload) is not bytes or not payload:
        raise Data02PublicationToleranceEvidenceError("payload must be non-empty bytes")
    decoded = _decode_strict_json(payload, label="payload")
    raw = _mapping(decoded, "evidence")
    _exact_keys(raw, _TOP_LEVEL_KEYS, "evidence")
    versions = {
        "data02-four-publication-tolerance-input.v1": 1,
        "data02-four-publication-tolerance-input.v2": 2,
    }
    schema = raw["schema_version"]
    if type(schema) is not str or schema not in versions:
        raise Data02PublicationToleranceEvidenceError("schema_version is unsupported")
    format_version = versions[schema]
    if raw["read_mode"] != "select_only":
        raise Data02PublicationToleranceEvidenceError("read_mode must be select_only")
    cutoff = as_of or datetime.now(UTC)
    if cutoff.tzinfo is None or cutoff.utcoffset() != timedelta(0):
        raise Data02PublicationToleranceEvidenceError("as_of must use UTC")
    captured_at = _utc(raw["captured_at"], "captured_at")
    if captured_at > cutoff:
        raise Data02PublicationToleranceEvidenceError("captured_at is from the future")
    universe_raw = _mapping(raw["universe"], "universe")
    _exact_keys(universe_raw, _UNIVERSE_KEYS, "universe")
    denominator = _positive_int(universe_raw["denominator"], "universe.denominator")
    universe_hash = _digest(universe_raw["universe_hash"], "universe.universe_hash")
    registered_policies, policy_registry_sha256 = _parse_policy_registry(
        policy_registry_payload,
        captured_at=captured_at,
        format_version=format_version,
    )
    datasets = tuple(
        sorted(
            (
                _parse_dataset(
                    item,
                    denominator=denominator,
                    universe_hash=universe_hash,
                    captured_at=captured_at,
                    registered_policies=registered_policies,
                    format_version=format_version,
                )
                for item in _sequence(raw["datasets"], "datasets")
            ),
            key=lambda item: item.dataset_key,
        )
    )
    dataset_keys = tuple(dataset.dataset_key for dataset in datasets)
    if dataset_keys != _CORE_DATASETS:
        raise Data02PublicationToleranceEvidenceError(
            "datasets must contain exactly the four core datasets"
        )
    for field_name, values in (
        ("publication_id", [dataset.publication_id for dataset in datasets]),
        ("publication_hash", [dataset.publication_hash for dataset in datasets]),
        (
            "publication_policy identity",
            [dataset.publication_policy.identity for dataset in datasets],
        ),
        (
            "tolerance_policy identity",
            [dataset.tolerance_policy.identity for dataset in datasets],
        ),
    ):
        if len(values) != len(set(values)):
            raise Data02PublicationToleranceEvidenceError(
                f"four-Publication {field_name} values must be unique"
            )
    candidate = _parse_candidate(raw["candidate"])
    try:
        _check_scope_receipts(
            datasets,
            commit=candidate["commit"],
            denominator=denominator,
            market_graph_receipt_payload=market_graph_receipt_payload,
            prepare_receipt_payload=prepare_receipt_payload,
            expected_prepare_receipt_sha256=expected_prepare_receipt_sha256,
        )
    except (ValueError, TypeError) as exc:
        raise Data02PublicationToleranceEvidenceError(str(exc)) from exc
    return Data02PublicationToleranceEvidence(
        candidate=candidate,
        captured_at=captured_at,
        denominator=denominator,
        universe_hash=universe_hash,
        policy_registry_sha256=policy_registry_sha256,
        datasets=datasets,
        format_version=format_version,
        prepare_receipt_sha256=expected_prepare_receipt_sha256,
    )


def serialize_data02_publication_tolerance_evidence(
    report: Data02PublicationToleranceEvidence,
) -> bytes:
    """Serialize canonical four-Publication tolerance evidence bytes."""

    return json.dumps(
        report.to_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def data02_publication_tolerance_artifact_sha256(payload: bytes) -> str:
    """Return the content address for canonical tolerance evidence."""

    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "Data02PublicationToleranceDataset",
    "Data02PublicationToleranceEvidence",
    "Data02PublicationToleranceEvidenceError",
    "data02_publication_tolerance_artifact_sha256",
    "parse_data02_publication_tolerance_snapshot",
    "serialize_data02_publication_tolerance_evidence",
]
