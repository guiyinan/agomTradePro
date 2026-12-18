"""Offline comparison of an independently audited EastMoney close and a research read.

The caller authenticates the frozen scope, provider binding and source clock
contract, audit query, publication membership and original retention reference.
These checks issue no requests and grant neither publication nor daily credit.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from apps.data_center.application.calendar_catalog_bootstrap import CALENDAR_DATASET_KEY
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.provider_response_payload import (
    ProviderResponsePayloadReference,
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.application.sync_identity import SyncExecutionIdentity
from apps.data_center.domain.entities import RawAudit, RawAuditReference, raw_audit_content_hash
from apps.data_center.domain.enums import AssetType, MarketExchange
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
    parse_provider_response_json,
)
from apps.data_center.domain.raw_landing import RawPayload
from apps.equity.application.research_snapshot import EquityResearchSnapshotResult
from scripts.review_personal_etf_close import _instant, _verify_session
from shared.numeric import safe_float

_DATASET = "equity.quote.snapshot"
_HOST = "push2.eastmoney.com"


@dataclass(frozen=True, slots=True)
class QuoteAudit:
    """One persisted row from the independent egress audit query."""

    request_id: UUID
    provider_id: int
    dataset_key: str
    target_host: str
    deployment_region: str
    rule_id: int | None
    egress_id: int | None
    attempt: int
    outcome: str
    error_code: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CloseQuoteReceipt:
    """Authenticated request intent, transport receipt and all matching audit rows."""

    asset_code: str = field(repr=False)
    session: date
    provider_id: int
    provider: str
    dataset: str
    endpoint: str
    params: Mapping[str, str] = field(repr=False)
    request_id: UUID
    attempts: int
    requested_at: datetime
    completed_at: datetime
    body_sha256: str
    audits: tuple[QuoteAudit, ...]


@dataclass(frozen=True, slots=True)
class QuoteBinding:
    """Independent master, frozen provider and identity hash, persisted execution and publication."""

    asset_type: AssetType
    ingested_run_id: UUID
    provider_name: str
    provider_id: int
    execution: SyncExecutionIdentity
    identity_hash: str
    source_record_id: str = field(repr=False)
    payload_reference: ProviderResponsePayloadReference
    retained_payload: RawPayload = field(repr=False)
    raw_audit: RawAudit = field(repr=False)
    audit_reference: RawAuditReference
    publication_id: str
    oldest_observed_at: datetime
    max_age_seconds: int


@dataclass(frozen=True, slots=True)
class CloseObservation:
    """Exact comparison values only, without execution or publication status."""

    price: Decimal
    observed_at: datetime


def _check(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def close_quote_params(code: str) -> dict[str, str]:
    """Describe exactly one unscaled ulist quote without fallback or other symbols."""
    _check(
        isinstance(code, str) and re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code) is not None,
        "quote_invalid_code",
    )
    market = "1" if code.endswith(".SH") else "0"
    return {"secids": f"{market}.{code[:6]}", "fields": "f2,f12,f13,f124", "fltt": "2", "invt": "2"}


def _verify_request(cap: ProviderResponseCapture, r: CloseQuoteReceipt, cutoff: datetime) -> None:
    _check(
        type(cap) is ProviderResponseCapture and type(r) is CloseQuoteReceipt,
        "quote_invalid_receipt",
    )
    cap.__post_init__()
    _check(
        cap.transport is ProviderResponseTransport.EGRESS
        and cap.status_code == 200
        and cap.body_sha256 == r.body_sha256
        and cap.response_completed_at == r.completed_at,
        "quote_transport_mismatch",
    )
    _check(
        r.provider == "akshare"
        and type(r.provider_id) is int
        and r.provider_id > 0
        and r.dataset == _DATASET
        and r.endpoint == f"https://{_HOST}/api/qt/ulist.np/get"
        and r.params == close_quote_params(r.asset_code)
        and type(r.request_id) is UUID
        and r.request_id.int > 0
        and type(r.attempts) is int
        and r.attempts == 1,
        "quote_request_mismatch",
    )
    _check(type(r.audits) is tuple and len(r.audits) == 1, "quote_audit_count")
    audit = r.audits[0]
    _check(
        type(audit) is QuoteAudit
        and audit.request_id == r.request_id
        and type(audit.provider_id) is int
        and audit.provider_id == r.provider_id
        and audit.dataset_key == _DATASET
        and audit.target_host == _HOST
        and audit.deployment_region == "demo-vps"
        and type(audit.attempt) is int
        and audit.attempt == 1
        and audit.outcome == "success"
        and audit.error_code == "",
        "quote_audit_mismatch",
    )
    # The transport evaluates routing again after preview. Only the audited
    # attempt can confirm the approved direct path without a routing rule.
    _check(audit.rule_id is None and audit.egress_id is None, "quote_audit_route")
    _check(
        type(r.session) is date
        and all(
            type(t) is datetime and t.utcoffset() is not None
            for t in (r.requested_at, r.completed_at, audit.created_at, cutoff)
        )
        and cn_market_date_from_observation(cutoff) == r.session
        and cn_market_session_close_utc(r.session)
        <= r.requested_at
        <= r.completed_at
        <= audit.created_at
        <= cutoff,
        "quote_request_clock",
    )


def review_close_quote(
    capture: ProviderResponseCapture, receipt: CloseQuoteReceipt, *, cutoff: datetime
) -> CloseObservation:
    """Decode one strict original and keep the per-security provider epoch second."""
    _verify_request(capture, receipt, cutoff)
    raw = capture.payload_from_body()
    if not isinstance(raw, dict) or type(raw.get("rc")) is not int or raw["rc"] != 0:
        raise ValueError("quote_provider_error")
    data = raw.get("data")
    if not isinstance(data, dict) or type(data.get("total")) is not int or data["total"] != 1:
        raise ValueError("quote_response_count")
    rows = data.get("diff")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("quote_response_shape")
    row = rows[0]
    _check(
        row.get("f12") == receipt.asset_code[:6]
        and type(row.get("f13")) is int
        and f"{row['f13']}.{row['f12']}" == receipt.params["secids"],
        "quote_response_identity",
    )
    price, clock = row.get("f2"), row.get("f124")
    if isinstance(price, bool) or not isinstance(price, (int, Decimal)) or price <= 0:
        raise ValueError("quote_price")
    numeric = safe_float(price)
    if numeric is None or numeric <= 0 or Decimal(str(numeric)) != Decimal(price):
        raise ValueError("quote_price")
    if type(clock) is not int:
        raise ValueError("quote_clock_missing")
    try:
        observed = datetime.fromtimestamp(clock, tz=UTC)
    except (OSError, OverflowError, ValueError):
        raise ValueError("quote_clock_range") from None
    _check(
        cn_market_session_close_utc(receipt.session) <= observed <= receipt.completed_at,
        "quote_not_session_close",
    )
    return CloseObservation(Decimal(price), observed)


class _InMemoryReplay:
    def save(self, payload: RawPayload) -> RawPayload:
        """Project the canonical retention digest without opening a persistent store."""
        return payload


def _retained_body(binding: QuoteBinding) -> bytes:
    row = binding.retained_payload
    ref = binding.payload_reference
    _check(
        type(row) is RawPayload
        and type(ref) is ProviderResponsePayloadReference
        and ref.original_body_retained is True
        and ref.verifies(row),
        "quote_persisted_payload_mismatch",
    )
    text = row.payload.get("retained_response_json")
    if not isinstance(text, str):
        raise ValueError("quote_original_missing")
    return text.encode("utf-8")


def _verify_ingestion_audit(
    receipt: CloseQuoteReceipt, binding: QuoteBinding, cutoff: datetime
) -> None:
    # Sync parameters describe the selected member and session. The raw
    # envelope separately binds the exact wire parameters of ulist.
    audit = binding.raw_audit
    params = {"asset_codes": [receipt.asset_code], "target_trade_date": receipt.session.isoformat()}
    params_digest = hashlib.sha256(
        json.dumps(params, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    _check(
        type(audit) is RawAudit
        and type(binding.audit_reference) is RawAuditReference
        and re.fullmatch(r"[1-9][0-9]*", audit.raw_audit_id) is not None
        and audit.exact_reference() == binding.audit_reference
        and raw_audit_content_hash(audit) == audit.content_hash
        and (audit.run_id, audit.ingested_run_id) == binding.execution.raw_audit_correlation
        and audit.provider_name == binding.provider_name
        and audit.capability == "realtime_quote"
        and audit.extra.get("source_type") == receipt.provider
        and audit.request_params == params
        and audit.request_params_hash == params_digest
        and audit.response_payload_hash == binding.payload_reference.payload_hash
        and audit.status == "ok"
        and audit.error_message == ""
        and audit.redacted is True
        and type(audit.row_count) is int
        and audit.row_count == 1
        and type(audit.fetched_at) is datetime
        and audit.fetched_at.utcoffset() is not None
        and receipt.audits[0].created_at <= audit.fetched_at <= cutoff,
        "quote_ingestion_audit_mismatch",
    )


def reopen_close_quote_capture(
    receipt: CloseQuoteReceipt, binding: QuoteBinding, *, cutoff: datetime
) -> ProviderResponseCapture:
    """Reopen an exact stored response without a network request or a caller-supplied body."""
    body = _retained_body(binding)
    row = binding.retained_payload
    envelope = row.payload
    status = envelope.get("status_code")
    content_type = envelope.get("content_type")
    if type(status) is not int or (content_type is not None and not isinstance(content_type, str)):
        raise ValueError("quote_stored_transport_invalid")
    capture = ProviderResponseCapture(
        body=body,
        payload=parse_provider_response_json(body),
        body_sha256=binding.payload_reference.body_sha256,
        body_size_bytes=row.payload_size_bytes,
        response_completed_at=row.fetched_at,
        status_code=status,
        content_type=content_type,
        transport=binding.payload_reference.transport,
    )
    review_close_quote(capture, receipt, cutoff=cutoff)
    _verify_retention(capture, receipt, binding, cutoff)
    return capture


def _verify_retention(
    capture: ProviderResponseCapture,
    receipt: CloseQuoteReceipt,
    binding: QuoteBinding,
    cutoff: datetime,
) -> None:
    _check(
        type(binding.ingested_run_id) is UUID
        and binding.ingested_run_id.int > 0
        and isinstance(binding.source_record_id, str)
        and bool(binding.source_record_id.strip())
        and isinstance(binding.publication_id, str)
        and bool(binding.publication_id.strip()),
        "quote_binding_missing",
    )
    # The caller reopens the persisted identity against the independently
    # frozen hash. RawPayload and the member fact use different foreign keys.
    execution = binding.execution
    _check(type(execution) is SyncExecutionIdentity, "quote_execution_missing")
    execution.__post_init__()
    _check(
        execution.identity_hash == binding.identity_hash
        and execution.dataset_key == receipt.dataset
        and type(binding.provider_id) is int
        and binding.provider_id == receipt.provider_id
        and type(binding.provider_name) is str
        and 0 < len(binding.provider_name) <= 100
        and binding.provider_name.strip() == binding.provider_name
        and execution.provider_name == binding.provider_name
        and execution.ingested_run_id == str(binding.ingested_run_id)
        and UUID(execution.run_id).int > 0
        and UUID(execution.batch_id).int > 0
        and len({UUID(execution.run_id), binding.ingested_run_id, UUID(execution.batch_id)}) == 3,
        "quote_execution_mismatch",
    )
    expected = RetainProviderResponsePayloadUseCase(_InMemoryReplay()).execute(
        capture,
        provider_name=execution.provider_name,
        dataset_key=_DATASET,
        api_name="ulist.np/get",
        request_params=receipt.params,
        run_id=execution.run_id,
    )
    _check(
        type(binding.payload_reference) is ProviderResponsePayloadReference
        and expected.original_body_retained
        and expected == binding.payload_reference
        and _retained_body(binding) == capture.body,
        "quote_retention_mismatch",
    )
    _verify_ingestion_audit(receipt, binding, cutoff)


def _verify_gate(
    data: Mapping[str, object],
    binding: QuoteBinding,
    receipt: CloseQuoteReceipt,
    obs: CloseObservation,
    cutoff: datetime,
) -> None:
    _check(
        data.get("dataset_key") == _DATASET
        and data.get("publication_key") == "current"
        and data.get("publication_id") == binding.publication_id
        and data.get("blocked_reason") == ""
        and data.get("must_not_use_for_decision") is False
        and data.get("is_stale") is False,
        "quote_publication_blocked",
    )
    oldest = _instant(data.get("observed_at"))
    published = _instant(data.get("published_at"))
    _check(
        oldest == binding.oldest_observed_at
        and oldest <= obs.observed_at <= _instant(data.get("as_of")) <= published
        and receipt.audits[0].created_at <= published <= cutoff,
        "quote_publication_clock",
    )
    age = data.get("age_seconds")
    limit = binding.max_age_seconds
    _check(
        type(limit) is int
        and limit > 0
        and type(data.get("max_age_seconds")) is int
        and data.get("max_age_seconds") == limit
        and isinstance(age, (float, int))
        and not isinstance(age, bool)
        and (published - oldest).total_seconds() <= age <= (cutoff - oldest).total_seconds(),
        "quote_age",
    )
    if data.get("freshness_status") == "fresh":
        _check((cutoff - oldest).total_seconds() <= limit, "quote_expired")
    else:
        _check(
            data.get("freshness_status") == "latest_completed_session"
            and isinstance(age, (float, int))
            and age > limit
            and oldest >= cn_market_session_close_utc(receipt.session),
            "quote_session_unverified",
        )


def verify_close_quote_readback(
    snapshot: EquityResearchSnapshotResult,
    capture: ProviderResponseCapture,
    receipt: CloseQuoteReceipt,
    binding: QuoteBinding,
    *,
    cutoff: datetime,
    calendar: CurrentPublishedExchangeCalendar,
) -> None:
    """Match a verified original to the actual research response, preserving both clocks."""
    if snapshot.must_not_use_for_decision is not False or snapshot.status not in (
        "fresh",
        "partial",
    ):
        raise ValueError("close_snapshot_blocked")
    _compare_close_quote_readback(
        snapshot, capture, receipt, binding, cutoff=cutoff, calendar=calendar
    )


def _compare_close_quote_readback(
    snapshot: EquityResearchSnapshotResult,
    capture: ProviderResponseCapture,
    receipt: CloseQuoteReceipt,
    binding: QuoteBinding,
    *,
    cutoff: datetime,
    calendar: CurrentPublishedExchangeCalendar,
) -> None:
    """Compare only the applicable published data. The caller enforces the read scope."""
    obs = review_close_quote(capture, receipt, cutoff=cutoff)
    _verify_retention(capture, receipt, binding, cutoff)
    code = receipt.asset_code
    _verify_session(calendar, code, receipt.session, cutoff)
    _check(calendar.record.seal.dataset.value == CALENDAR_DATASET_KEY, "quote_calendar_dataset")
    identity = snapshot.identity
    _check(
        snapshot.stock_code == code
        and identity.status == "fresh"
        and identity.must_not_use_for_decision is False
        and identity.block_reason_code == ""
        and isinstance(identity.data, dict)
        and identity.data.get("code") == code
        and identity.data.get("is_active") is True
        and binding.asset_type in (AssetType.STOCK, AssetType.ETF)
        and identity.data.get("asset_type") == binding.asset_type.value
        and identity.data.get("exchange")
        == (MarketExchange.SSE.value if code.endswith(".SH") else MarketExchange.SZSE.value)
        and identity.data.get("currency") == "CNY",
        "quote_master_mismatch",
    )
    section = snapshot.sections.get("latest_quote")
    if section is None or not isinstance(section.data, dict):
        raise ValueError("quote_section_missing")
    _check(
        section.status == "fresh"
        and section.required is True
        and section.must_not_use_for_decision is False
        and section.block_reason_code == "",
        "quote_section_blocked",
    )
    data = section.data
    _verify_gate(data, binding, receipt, obs, cutoff)
    extra = data.get("extra")
    _check(
        data.get("asset_code") == code
        and data.get("ingested_run_id") == str(binding.ingested_run_id)
        and data.get("source") == receipt.provider
        and isinstance(extra, dict)
        and extra.get("source_type") == receipt.provider
        and extra.get("provider_name") == binding.provider_name
        and extra.get("actual_source") == "eastmoney"
        and extra.get("raw_payload_scope") == "record_response_body"
        and extra.get("raw_payload_hash") == receipt.body_sha256
        and extra.get("source_record_id") == binding.source_record_id,
        "quote_origin_mismatch",
    )
    reference = (
        extra.get("provider_response_payload_reference") if isinstance(extra, dict) else None
    )
    if not isinstance(reference, dict):
        raise ValueError("quote_origin_mismatch")
    try:
        member_reference = ProviderResponsePayloadReference.from_payload(reference)
    except ValueError:
        raise ValueError("quote_origin_mismatch") from None
    _check(member_reference == binding.payload_reference, "quote_origin_mismatch")
    price = data.get("current_price")
    _check(
        type(price) in (float, int)
        and safe_float(price) is not None
        and Decimal(str(price)) == obs.price
        and _instant(data.get("snapshot_at")) == obs.observed_at
        and _instant(data.get("fetched_at")) == receipt.completed_at,
        "quote_member_mismatch",
    )
