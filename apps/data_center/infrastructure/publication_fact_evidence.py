"""Exact normalized fact identity, kept separate from vendor response-body evidence."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from django.db import models

from apps.data_center import financial_source_time_composition
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import FundNavFact, QuoteChangePctEvidence
from apps.data_center.domain.financial_source_evidence import FinancialFactDecisionEvidence
from apps.data_center.domain.fund_nav import validate_nav_availability
from apps.data_center.domain.market_time import cn_market_date_start_utc

from .financial_fact_publication_helpers import _require_publication_decision_evidence_impl
from .financial_numeric_storage import decode_financial_numeric_row
from .models import FinancialFactModel, FundNavFactModel, QuoteSnapshotModel
from .publication_fact_identity import build_publication_fact_identity

_RAW_PAYLOAD_SCOPES: Final[frozenset[str]] = frozenset(
    {"batch_response_body", "record_response_body"}
)
_LEGACY_QUOTE_FIELD_NAMES: Final[tuple[str, ...]] = (
    "id",
    "asset_code",
    "snapshot_at",
    "fetched_at",
    "current_price",
    "open",
    "high",
    "low",
    "prev_close",
    "volume",
    "amount",
    "bid",
    "ask",
    "source",
    "extra",
    "contract_version",
    "schema_version",
    "source_record_id",
    "raw_payload_hash",
    "quality_status",
    "revision_number",
    "ingested_run_id",
)
_LEGACY_FINANCIAL_FIELD_NAMES: Final[tuple[str, ...]] = (
    "id",
    "asset_code",
    "period_end",
    "period_type",
    "metric_code",
    "value",
    "unit",
    "source",
    "report_date",
    "fetched_at",
    "extra",
    "decision_evidence",
    "contract_version",
    "schema_version",
    "source_record_id",
    "raw_payload_hash",
    "quality_status",
    "revision_number",
    "ingested_run_id",
    "announced_at",
    "available_at",
)
_NATIVE_FINANCIAL_FIELD_NAMES: Final[tuple[str, ...]] = (
    *_LEGACY_FINANCIAL_FIELD_NAMES,
    "numeric_schema",
    "exact_value_text",
    "numeric_evidence",
)


def canonical_fact_content_hash(row: models.Model) -> str:
    """Bind the fields covered by each explicit row encoding to SHA-256.

    This digest describes a normalized database row. It never attests to an
    original HTTP response, even when a vendor body hash is unavailable.
    Versioned financial and quote encodings preserve frozen field projections.
    """

    if isinstance(row, QuoteSnapshotModel):
        return _canonical_quote_snapshot_content_hash(row)
    if isinstance(row, FinancialFactModel):
        return _canonical_financial_fact_content_hash(row)
    payload: dict[str, object] = {
        field.attname: _canonical_json_value(getattr(row, field.attname))
        for field in row._meta.concrete_fields
    }
    encoded = json.dumps(
        {"encoding": "canonical-fact-row-v1", "table": row._meta.db_table, "fields": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _canonical_financial_fact_content_hash(row: FinancialFactModel) -> str:
    """Freeze old field identities and bind complete native storage under v2."""

    numeric = decode_financial_numeric_row(row)
    if numeric.numeric_schema == "legacy-decimal-v1":
        encoding = "canonical-fact-row-v1"
        names = _LEGACY_FINANCIAL_FIELD_NAMES
    else:
        encoding = "canonical-financial-fact-row-v2"
        names = _NATIVE_FINANCIAL_FIELD_NAMES
    payload = {name: _canonical_json_value(getattr(row, name)) for name in names}
    encoded = json.dumps(
        {"encoding": encoding, "table": row._meta.db_table, "fields": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _canonical_quote_snapshot_content_hash(row: QuoteSnapshotModel) -> str:
    """Preserve old null quote hashes and bind qualified metrics under quote v2."""

    extra: object = row.extra
    metric_evidence_payload = (
        extra.get("change_pct_source_contract") if isinstance(extra, Mapping) else None
    )
    if row.change_pct is None:
        if metric_evidence_payload is not None:
            raise ValueError("Quote metric evidence exists without a canonical change_pct")
        encoding = "canonical-fact-row-v1"
        payload = {
            field_name: _canonical_json_value(getattr(row, field_name))
            for field_name in _LEGACY_QUOTE_FIELD_NAMES
        }
    else:
        evidence = QuoteChangePctEvidence.from_payload(metric_evidence_payload)
        if (
            evidence.metric_value != row.change_pct
            or evidence.dataset_contract_key != "equity.quote.snapshot"
            or evidence.dataset_contract_version != row.contract_version
            or evidence.dataset_schema_version != row.schema_version
            or evidence.observed_at != row.snapshot_at
            or evidence.quote_source != row.source
        ):
            raise ValueError("Quote metric evidence does not match its persisted fact")
        encoding = "canonical-quote-fact-row-v2"
        payload = {
            field.attname: _canonical_json_value(getattr(row, field.attname))
            for field in row._meta.concrete_fields
        }
    encoded = json.dumps(
        {"encoding": encoding, "table": row._meta.db_table, "fields": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _canonical_json_value(value: object) -> object:
    """Normalize ORM scalars before the C JSON encoder handles the row payload."""

    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Canonical fact timestamp must be timezone-aware")
        return value.astimezone(UTC).isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Canonical fact decimal must be finite")
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _canonical_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical_json_value(item) for item in value]
    return value


@dataclass(frozen=True)
class StoredFactEvidence:
    """Typed evidence added to a reference after reading its exact persisted row."""

    available_at: datetime | None
    fetched_at: datetime | None
    raw_payload_scope: str
    fact_content_hash: str
    source_published_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class FinancialSourceEvidence:
    """Original source witness required by the financial policy3 boundary."""

    announced_at: datetime
    available_at: datetime
    fetched_at: datetime
    source_record_id: str
    raw_payload_hash: str
    raw_payload_scope: str


def require_financial_source_evidence(row: FinancialFactModel) -> FinancialSourceEvidence:
    """Read source timestamps and response metadata without normalized fallbacks."""

    announced_at = _source_datetime(getattr(row, "announced_at", None), "announced_at")
    available_at = _source_datetime(getattr(row, "available_at", None), "available_at")
    fetched_at = _source_datetime(getattr(row, "fetched_at", None), "fetched_at")
    if announced_at > available_at:
        raise ValueError("financial source announced_at is after available_at")
    if available_at > fetched_at:
        raise ValueError("financial source available_at is after fetched_at")

    source_record_id = getattr(row, "source_record_id", "")
    if not isinstance(source_record_id, str) or not source_record_id.strip():
        raise ValueError("financial source source_record_id is required")
    raw_payload_hash = getattr(row, "raw_payload_hash", "")
    if not isinstance(raw_payload_hash, str) or not _is_sha256(raw_payload_hash):
        raise ValueError("financial source raw_payload_hash must be lowercase SHA-256")
    extra: object = getattr(row, "extra", None)
    raw_payload_scope: object = (
        extra.get("raw_payload_scope", "") if isinstance(extra, Mapping) else ""
    )
    if not isinstance(raw_payload_scope, str) or raw_payload_scope not in _RAW_PAYLOAD_SCOPES:
        raise ValueError("financial source raw_payload_scope is not supported")
    _require_publication_decision_evidence_impl(
        row,
        financial_source_time_composition.verify_retained_financial_source_time_evidence,
        require_exact=True,
    )
    return FinancialSourceEvidence(
        announced_at=announced_at,
        available_at=available_at,
        fetched_at=fetched_at,
        source_record_id=source_record_id,
        raw_payload_hash=raw_payload_hash,
        raw_payload_scope=raw_payload_scope,
    )


def _is_sha256(value: str) -> bool:
    """Return whether a value is one exact lowercase SHA-256 digest."""

    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def _source_datetime(value: object, field_name: str) -> datetime:
    """Require one aware source timestamp and narrow it from the ORM boundary."""

    if not isinstance(value, datetime):
        raise ValueError(f"financial source {field_name} is required")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"financial source {field_name} must be timezone-aware")
    return value


def stored_fact_evidence(
    row: models.Model,
    *,
    require_verified_source_evidence: bool = False,
) -> StoredFactEvidence:
    """Return only evidence that the normalized row can independently substantiate."""

    available: object = getattr(row, "available_at", None)
    # A fallback natural key or normalized digest cannot substantiate a clock.
    if isinstance(row, FundNavFactModel) and available is not None and nav_source_time(row) is None:
        raise ValueError("fund_nav_source_time_unverified")
    fetched: object = getattr(row, "fetched_at", None)
    source_published: object = (
        None if isinstance(row, FinancialFactModel) else getattr(row, "published_at", None)
    )
    extra: object = getattr(row, "extra", None)
    scope: object = extra.get("raw_payload_scope", "") if isinstance(extra, Mapping) else ""
    if require_verified_source_evidence:
        if not isinstance(row, FinancialFactModel):
            raise ValueError("verified source evidence is only defined for financial facts")
        source_evidence = require_financial_source_evidence(row)
        available = source_evidence.available_at
        fetched = source_evidence.fetched_at
        source_published = source_evidence.announced_at
        scope = source_evidence.raw_payload_scope
    for name, value in (("available_at", available), ("fetched_at", fetched)):
        if value is not None and not isinstance(value, datetime):
            raise ValueError(f"Canonical fact {name} must be datetime or None")
    if source_published is not None and not isinstance(source_published, datetime):
        if isinstance(source_published, date):
            source_published = cn_market_date_start_utc(source_published)
        else:
            raise ValueError("Canonical source published_at must be date/datetime or None")
    if not isinstance(scope, str):
        raise ValueError("Canonical raw_payload_scope must be text")
    if not require_verified_source_evidence:
        scope = _claimable_raw_payload_scope(row, scope)
    return StoredFactEvidence(
        available_at=available if isinstance(available, datetime) else None,
        fetched_at=fetched if isinstance(fetched, datetime) else None,
        source_published_at=source_published if isinstance(source_published, datetime) else None,
        raw_payload_scope=scope,
        fact_content_hash=canonical_fact_content_hash(row),
    )


def _claimable_raw_payload_scope(row: models.Model, scope: str) -> str:
    """Expose transport scope only with its persisted record id and body hash."""

    source_record_id: object = getattr(row, "source_record_id", "")
    raw_payload_hash: object = getattr(row, "raw_payload_hash", "")
    if not isinstance(source_record_id, str) or not isinstance(raw_payload_hash, str):
        raise ValueError("Canonical fact source evidence must be text")
    return scope if source_record_id.strip() and _is_sha256(raw_payload_hash) else ""


def financial_v3_body_scope(
    row: FinancialFactModel, decision: FinancialFactDecisionEvidence
) -> str:
    """Read the typed original's body scope after matching its persisted fact and witness."""
    witness = decision.source_time_witness_v3
    original = decision.artifact_reference
    if (
        witness is None
        or row.numeric_schema != "native-decimal-v2"
        or row.announced_at is not None
        or row.available_at != witness.available_at
        or row.asset_code != decision.native_asset_code
        or row.period_end != decision.native_period_end
        or row.metric_code != witness.financial_row.metric_code
        or row.source_record_id != decision.native_row_id
        or row.raw_payload_hash != original.body_sha256
    ):
        raise ValueError("v3 publication row does not match its original date-only source binding")
    scope = original.evidence.body_scope.value
    if not isinstance(row.extra, Mapping) or row.extra.get("raw_payload_scope", "") not in (
        "",
        scope,
    ):
        raise ValueError("v3 publication body scope conflicts with its retained original")
    return scope


def publication_fact_reference(
    row: models.Model,
    *,
    natural_key: str,
    observed_at: datetime,
    legacy_payload_hash: str,
    source_record_id: str | None = None,
    revision_number: int | None = None,
    quality_status: str | None = None,
    require_verified_source_evidence: bool = False,
) -> PublicationFactReference:
    """Attach exact row evidence while preserving a source or normalized fallback hash.

    A fallback digest is evidence of the normalized row encoding only; it is
    never presented as an original HTTP response-body digest.
    """

    source: object = getattr(row, "source", None)
    stored_record: object = getattr(row, "source_record_id", "")
    record: object = source_record_id if source_record_id is not None else stored_record
    raw_hash: object = getattr(row, "raw_payload_hash", "")
    quality: object = (
        quality_status if quality_status is not None else getattr(row, "quality_status", "accepted")
    )
    revision: object = (
        revision_number if revision_number is not None else getattr(row, "revision_number", 1)
    )
    if not all(isinstance(value, str) for value in (source, record, raw_hash, quality)):
        raise ValueError("Canonical fact source evidence must be text")
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise ValueError("Canonical fact revision must be an integer")
    evidence = stored_fact_evidence(
        row,
        require_verified_source_evidence=require_verified_source_evidence,
    )
    if require_verified_source_evidence:
        if not isinstance(row, FinancialFactModel):
            raise ValueError("verified source evidence is only defined for financial facts")
        record = stored_record
        raw_hash = getattr(row, "raw_payload_hash", "")
    return PublicationFactReference(
        natural_key=natural_key,
        source=source if isinstance(source, str) else "",
        source_record_id=record if isinstance(record, str) and record else natural_key,
        fact_table=row._meta.db_table,
        fact_pk=str(row.pk),
        observed_at=observed_at,
        raw_payload_hash=(
            raw_hash if isinstance(raw_hash, str) and raw_hash else legacy_payload_hash
        ),
        quality_status=quality if isinstance(quality, str) else "",
        revision_number=revision,
        available_at=evidence.available_at,
        fetched_at=evidence.fetched_at,
        source_published_at=evidence.source_published_at,
        raw_payload_scope=evidence.raw_payload_scope,
        fact_content_hash=evidence.fact_content_hash,
    )


def publication_fact_reference_for_dataset(
    row: models.Model,
    *,
    dataset_key: str,
    require_verified_source_evidence: bool = False,
) -> PublicationFactReference:
    """Build a reference from the canonical rule for a normalized dataset."""

    identity = build_publication_fact_identity(dataset_key, row)
    return publication_fact_reference(
        row,
        natural_key=identity.natural_key,
        source_record_id=identity.source_record_id,
        observed_at=identity.observed_at,
        legacy_payload_hash=identity.raw_payload_hash,
        quality_status=identity.quality_status,
        revision_number=identity.revision_number,
        require_verified_source_evidence=require_verified_source_evidence,
    )


def nav_source_time(m: FundNavFactModel) -> datetime | None:
    """Expose only a source clock consistent with its retained NAV evidence."""

    try:
        validate_nav_availability(
            nav_date=m.nav_date,
            available_at=m.available_at,
            fetched_at=m.fetched_at,
            source=m.source,
            source_record_id=m.source_record_id,
            raw_payload_hash=m.raw_payload_hash,
        )
    except ValueError:
        # Historical rows remain readable as untimed observations only.
        return None
    return m.available_at


def nav_values_match(row: FundNavFactModel, fact: FundNavFact) -> bool:
    """Compare NAV values at storage precision without silently rounding the input."""

    def exact(value: Decimal | float | None) -> Decimal | None:
        return Decimal(str(value)) if value is not None else None

    return (
        exact(fact.nav) == exact(row.nav)
        and exact(fact.acc_nav) == exact(row.acc_nav)
        and exact(fact.daily_return) == exact(row.daily_return)
    )


def nav_row_matches(row: FundNavFactModel, fact: FundNavFact) -> bool:
    """Compare stored NAV values and evidence after matching fund, date and source."""
    return (
        nav_values_match(row, fact)
        and fact.available_at == row.available_at
        and fact.fetched_at == row.fetched_at
        and fact.source_record_id == row.source_record_id
        and fact.raw_payload_hash == row.raw_payload_hash
        and fact.extra == row.extra
    )


__all__ = [
    "FinancialSourceEvidence",
    "StoredFactEvidence",
    "canonical_fact_content_hash",
    "financial_v3_body_scope",
    "nav_row_matches",
    "nav_source_time",
    "nav_values_match",
    "publication_fact_reference",
    "publication_fact_reference_for_dataset",
    "require_financial_source_evidence",
    "stored_fact_evidence",
]
