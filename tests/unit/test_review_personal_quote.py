"""Offline close review through the published quote and research interfaces."""

import hashlib
import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from apps.data_center.application import public_published_queries as public
from apps.data_center.application.calendar_catalog_bootstrap import CALENDAR_DATASET_KEY
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_quote_capture import (
    FrozenCloseBatch,
    StageCloseQuoteBatch,
)
from apps.data_center.application.provider_response_payload import (
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.application.sync_identity import (
    SyncExecutionIdentity,
    build_sync_execution_identity,
)
from apps.data_center.application.sync_use_cases import _BaseSyncUseCase, _build_sync_audit
from apps.data_center.domain.contracts import DatasetKey
from apps.data_center.domain.entities import QuoteSnapshot, raw_audit_content_hash
from apps.data_center.domain.enums import AssetType
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarDay,
    exchange_calendar_request_scope_hash,
    make_exchange_calendar_snapshot,
)
from apps.data_center.domain.formal_exchange_calendar_publication import (
    calendar_snapshot_natural_key,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
    parse_provider_response_json,
)
from apps.equity.application.research_snapshot import (
    EquityResearchSnapshotRequest,
    EquityResearchSnapshotResult,
    EquityResearchSnapshotUseCase,
)
from scripts.review_personal_quote import (
    CloseQuoteReceipt,
    QuoteAudit,
    QuoteBinding,
    close_quote_params,
    reopen_close_quote_capture,
    review_close_quote,
    verify_close_quote_readback,
)
from tests.unit.data_center.test_formal_exchange_calendar_publication import (
    _member_reference,
    _pointer,
    _record,
    _seal,
    _snapshot,
)
from tests.unit.equity.test_research_snapshot_use_case import FakeResearchSnapshotReader

_DAY = date(2026, 12, 17)
_CLOSE = datetime(2026, 12, 17, 7, tzinfo=UTC)
_OBS = _CLOSE + timedelta(seconds=3)
_END = _CLOSE + timedelta(hours=3)
_CUTOFF = _END + timedelta(minutes=5)
_RUN = UUID("09947d82-2313-4b2d-ba59-268c036ea5eb")
_INGESTED = UUID("f7dc7f74-56cd-4662-b331-e2a720eba5dd")
_BATCH = UUID("efa9e35f-1d4b-42d2-9957-a59a65964a09")
_PROVIDER = "frozen-quote-provider"
_REQUEST = UUID("e6f1dbe1-f757-454d-8eb5-bbae056d54d0")
_AUDIT = QuoteAudit(
    request_id=_REQUEST,
    provider_id=7,
    dataset_key="equity.quote.snapshot",
    target_host="push2.eastmoney.com",
    deployment_region="demo-vps",
    rule_id=None,
    egress_id=None,
    attempt=1,
    outcome="success",
    error_code="",
    created_at=_END + timedelta(seconds=1),
)
_CODE = "000000.SH"
_ROW = {"f2": 1.239, "f12": "000000", "f13": 1, "f124": int(_OBS.timestamp())}


def _capture(
    *rows: dict[str, object], rc: int = 0, total: int | None = None
) -> ProviderResponseCapture:
    raw = json.dumps(
        {"rc": rc, "data": {"total": len(rows) if total is None else total, "diff": rows}}
    ).encode()
    return ProviderResponseCapture(
        body=raw,
        payload=parse_provider_response_json(raw),
        body_sha256=hashlib.sha256(raw).hexdigest(),
        body_size_bytes=len(raw),
        response_completed_at=_END,
        status_code=200,
        content_type="application/json",
        transport=ProviderResponseTransport.EGRESS,
    )


def _receipt(cap: ProviderResponseCapture, code: str = _CODE) -> CloseQuoteReceipt:
    return CloseQuoteReceipt(
        asset_code=code,
        request_id=_REQUEST,
        provider_id=7,
        audits=(_AUDIT,),
        session=_DAY,
        provider="akshare",
        dataset="equity.quote.snapshot",
        endpoint="https://push2.eastmoney.com/api/qt/ulist.np/get",
        params=close_quote_params(code),
        attempts=1,
        requested_at=_END - timedelta(seconds=1),
        completed_at=_END,
        body_sha256=cap.body_sha256,
    )


def _calendar(exchange: str = "SSE", is_open: bool = True) -> CurrentPublishedExchangeCalendar:
    seed = _snapshot(first_seen_at=_CUTOFF - timedelta(seconds=20))
    key = DatasetKey(CALENDAR_DATASET_KEY, "1.0", "1.0")
    raw = replace(
        seed.raw_reference,
        dataset_key=key.value,
        request_scope_sha256=exchange_calendar_request_scope_hash(exchange, _DAY, _DAY),
    )
    day = ExchangeCalendarDay(exchange, _DAY, is_open, _DAY - timedelta(days=1))
    candidate = replace(
        seed.candidate,
        exchange=exchange,
        coverage_start=_DAY,
        coverage_end=_DAY,
        days=(day,),
        raw_reference=raw,
    )
    snapshot = make_exchange_calendar_snapshot(
        candidate, snapshot_id=seed.snapshot_id, recorded_at=seed.recorded_at
    )
    member = _member_reference(
        snapshot, dataset=key, natural_key=calendar_snapshot_natural_key(exchange, _DAY, _DAY)
    )
    record = _record(seal=_seal(snapshot=snapshot, dataset=key, member_reference=member))
    return CurrentPublishedExchangeCalendar(record=record, pointer=_pointer(record), as_of=_CUTOFF)


def _execution(**changes: str) -> SyncExecutionIdentity:
    values = {
        "provider_name": _PROVIDER,
        "dataset_key": "equity.quote.snapshot",
        "run_id": str(_RUN),
        "ingested_run_id": str(_INGESTED),
        "batch_id": str(_BATCH),
    }
    return build_sync_execution_identity(**{**values, **changes})


def _binding(cap: ProviderResponseCapture | None = None, code: str = _CODE) -> QuoteBinding:
    rows = []
    ref = RetainProviderResponsePayloadUseCase(
        SimpleNamespace(save=lambda row: rows.append(row) or row)
    ).execute(
        cap or _capture(_ROW),
        provider_name=_PROVIDER,
        dataset_key="equity.quote.snapshot",
        api_name="ulist.np/get",
        request_params=close_quote_params(code),
        run_id=str(_RUN),
    )
    audit = _build_sync_audit(
        _PROVIDER,
        "realtime_quote",
        {"asset_codes": [code], "target_trade_date": _DAY.isoformat()},
        "ok",
        1,
        1.5,
        fetched_at=_END + timedelta(seconds=3),
        run_id=str(_RUN),
        ingested_run_id=str(_INGESTED),
        extra={"source_type": "akshare", "request_id": str(_REQUEST)},
    )
    audit = replace(audit, raw_audit_id="51", response_payload_hash=ref.payload_hash)
    audit = replace(audit, content_hash=raw_audit_content_hash(audit))
    return QuoteBinding(
        retained_payload=rows[0],
        raw_audit=audit,
        audit_reference=audit.exact_reference(),
        payload_reference=ref,
        asset_type=AssetType.ETF,
        ingested_run_id=_INGESTED,
        provider_name=_PROVIDER,
        provider_id=7,
        execution=_execution(),
        identity_hash=_execution().identity_hash,
        source_record_id=str(_REQUEST),
        publication_id="pub1",
        oldest_observed_at=_CLOSE,
        max_age_seconds=14400,
    )


def _published(
    monkeypatch: pytest.MonkeyPatch,
    cap: ProviderResponseCapture,
    *,
    code: str = _CODE,
    kind: str = "etf",
    change: dict[str, object] | None = None,
    metadata: dict[str, object] | None = None,
) -> EquityResearchSnapshotResult:
    quote = QuoteSnapshot(
        asset_code=code,
        snapshot_at=_OBS,
        current_price=1.239,
        source="eastmoney",
        fetched_at=_END,
        ingested_run_id=str(_INGESTED),
        extra={
            "provider_response_payload_reference": _binding(
                cap, code
            ).payload_reference.to_payload(),
            "raw_payload_hash": cap.body_sha256,
            "raw_payload_scope": "record_response_body",
            "actual_source": "eastmoney",
            "source_record_id": str(_REQUEST),
        },
    )
    quote = _BaseSyncUseCase._normalize_fact_source(
        quote, source_type="akshare", provider_name=_PROVIDER
    )
    result = {
        "rows": [{**quote.to_dict(), **(change or {})}],
        "publication_id": "pub1",
        "dataset_key": "equity.quote.snapshot",
        "publication_key": "current",
        "as_of": _END.isoformat(),
        "observed_at": _CLOSE.isoformat(),
        "published_at": (_END + timedelta(seconds=2)).isoformat(),
        "age_seconds": (_CUTOFF - _CLOSE).total_seconds(),
        "max_age_seconds": 14400,
        "freshness_status": "fresh",
        "must_not_use_for_decision": False,
        "blocked_reason": "",
        **(metadata or {}),
    }
    monkeypatch.setattr(public, "query_published_quote_payloads", lambda *args, **kw: result)
    reader = FakeResearchSnapshotReader()
    reader.identity = {
        "code": code,
        "asset_type": kind,
        "name": "fixture",
        "is_active": True,
        "exchange": "SSE" if code.endswith(".SH") else "SZSE",
        "currency": "CNY",
    }
    reader.overrides["latest_quote"] = public.get_published_latest_quote_payload(code)
    return EquityResearchSnapshotUseCase(reader).execute(EquityResearchSnapshotRequest(code))


@pytest.mark.parametrize(
    ("market", "code", "kind", "exchange"),
    [(1, _CODE, AssetType.ETF, "SSE"), (0, "000000.SZ", AssetType.STOCK, "SZSE")],
)
def test_quote_review_preserves_member_time_through_research(
    monkeypatch, market, code, kind, exchange
):
    cap = _capture({**_ROW, "f13": market})
    receipt = _receipt(cap, code)
    assert receipt.params == {
        "secids": f"{market}.000000",
        "fields": "f2,f12,f13,f124",
        "fltt": "2",
        "invt": "2",
    }
    observed = review_close_quote(cap, receipt, cutoff=_CUTOFF)
    assert observed.price == Decimal("1.239") and observed.observed_at == _OBS
    snapshot = _published(monkeypatch, cap, code=code, kind=kind.value)
    verify_close_quote_readback(
        snapshot,
        cap,
        receipt,
        replace(_binding(cap, code), asset_type=kind),
        cutoff=_CUTOFF,
        calendar=_calendar(exchange),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"f12": "000001"},
        {"f12": 0},
        {"f13": 0},
        {"f13": True},
        {"f2": True},
        {"f2": "1.239"},
        {"f2": 0},
        {"f2": None},
        {"f124": None},
        {"f124": True},
        {"f124": int(_OBS.timestamp()) * 1000},
        {"f124": _OBS.timestamp() + 0.1},
        {"f124": int(_CLOSE.timestamp()) - 1},
        {"f124": int(_END.timestamp()) + 1},
    ],
)
def test_quote_review_refuses_unbound_or_synthetic_clocks(change):
    cap = _capture({**_ROW, **change})
    with pytest.raises(ValueError):
        review_close_quote(cap, _receipt(cap), cutoff=_CUTOFF)


@pytest.mark.parametrize("rule,exit_id", [(1, None), (None, 1), (1, 2), (False, None), (None, 0)])
def test_quote_review_checks_executed_route_even_for_success(rule, exit_id):
    cap = _capture(_ROW)
    audit = replace(_AUDIT, rule_id=rule, egress_id=exit_id)
    with pytest.raises(ValueError, match="quote_audit_route"):
        review_close_quote(cap, replace(_receipt(cap), audits=(audit,)), cutoff=_CUTOFF)


def test_quote_review_refuses_missing_duplicate_extra_or_mutated_rows():
    for cap in (
        _capture(),
        _capture(_ROW, _ROW),
        _capture(_ROW, total=2),
        _capture(_ROW, rc=1),
        _capture(_ROW, {**_ROW, "f12": "000001"}),
        replace(_capture(_ROW), transport=ProviderResponseTransport.DIRECT),
    ):
        with pytest.raises(ValueError):
            review_close_quote(cap, _receipt(cap), cutoff=_CUTOFF)
    cap = _capture(_ROW)
    cap.payload["data"]["diff"][0]["f124"] += 1
    with pytest.raises(ValueError):
        review_close_quote(cap, _receipt(cap), cutoff=_CUTOFF)


@pytest.mark.parametrize(
    "changes",
    [
        {"audits": ()},
        {"audits": (_AUDIT, _AUDIT)},
        {"audits": (replace(_AUDIT, attempt=2),)},
        {"audits": (replace(_AUDIT, target_host="different"),)},
        {"audits": (replace(_AUDIT, outcome="failure"),)},
        {"request_id": _RUN},
        {"provider_id": 9},
        {"audits": (replace(_AUDIT, created_at=_OBS),)},
        {"attempts": 2},
        {"attempts": True},
        {"provider": "tushare"},
        {"dataset": "equity.price.bar"},
        {"endpoint": "https://example.invalid/"},
        {"session": _DAY - timedelta(days=1)},
        {"body_sha256": "f" * 64},
        {"completed_at": _CUTOFF},
        {"requested_at": _END + timedelta(seconds=1)},
        {"requested_at": _CLOSE - timedelta(hours=1)},
        {"params": {"secids": "1.000000,0.000000"}},
    ],
)
def test_quote_review_binds_exact_request_and_audit(changes):
    cap = _capture(_ROW)
    with pytest.raises(ValueError):
        review_close_quote(cap, replace(_receipt(cap), **changes), cutoff=_CUTOFF)


@pytest.mark.parametrize(
    "change",
    [
        {"source": "unknown"},
        {"extra": {}},
        {"source": "eastmoney"},
        {"ingested_run_id": str(_RUN)},
        {"current_price": 1.24},
        {"current_price": True},
        {"snapshot_at": _CLOSE.isoformat()},
        {"snapshot_at": _END.isoformat()},
        {"fetched_at": _OBS.isoformat()},
        {"asset_code": "000000.SZ"},
        {"ingested_run_id": "other"},
        {"must_not_use_for_decision": True},
        {"is_stale": True},
    ],
)
def test_quote_readback_rejects_price_clock_and_provenance_drift(monkeypatch, change):
    cap = _capture(_ROW)
    with pytest.raises(ValueError):
        verify_close_quote_readback(
            _published(monkeypatch, cap, change=change),
            cap,
            _receipt(cap),
            _binding(),
            cutoff=_CUTOFF,
            calendar=_calendar(),
        )


@pytest.mark.parametrize(
    "change",
    [
        {"dataset_key": "equity.price.bar"},
        {"publication_key": "execution"},
        {"publication_id": "other"},
        {"published_at": _OBS.isoformat()},
        {"as_of": _CLOSE.isoformat()},
        {"observed_at": _OBS.isoformat()},
        {"max_age_seconds": 999999},
        {"age_seconds": 0},
        {"freshness_status": "stale"},
        {"must_not_use_for_decision": True},
        {"blocked_reason": "missing"},
    ],
)
def test_quote_readback_requires_current_and_fresh_gate(monkeypatch, change):
    cap = _capture(_ROW)
    with pytest.raises(ValueError):
        verify_close_quote_readback(
            _published(monkeypatch, cap, metadata=change),
            cap,
            _receipt(cap),
            _binding(),
            cutoff=_CUTOFF,
            calendar=_calendar(),
        )


def test_quote_readback_rechecks_calendar_identity_and_master(monkeypatch):
    cap = _capture(_ROW)
    snapshot = _published(monkeypatch, cap)
    for calendar in (
        _calendar("SZSE"),
        _calendar(is_open=False),
        replace(_calendar(), as_of=_CUTOFF + timedelta(seconds=1)),
    ):
        with pytest.raises(ValueError):
            verify_close_quote_readback(
                snapshot, cap, _receipt(cap), _binding(), cutoff=_CUTOFF, calendar=calendar
            )
    for wrong in (
        replace(snapshot, must_not_use_for_decision=True),
        _published(monkeypatch, cap, kind="stock"),
    ):
        with pytest.raises(ValueError):
            verify_close_quote_readback(
                wrong, cap, _receipt(cap), _binding(), cutoff=_CUTOFF, calendar=_calendar()
            )


@pytest.mark.parametrize(
    "changes",
    [
        {"source_type": "eastmoney"},
        {"provider_name": "akshare"},
        {"actual_source": "tencent"},
        {"actual_source": None},
        {"raw_payload_scope": "batch_response_body"},
        {"raw_payload_hash": "e" * 64},
        {"source_record_id": "other"},
        {"provider_response_payload_reference": None},
        {
            "provider_response_payload_reference": replace(
                _binding().payload_reference, run_id=str(_INGESTED)
            ).to_payload()
        },
        {"provider_response_payload_reference": {"run_id": str(_RUN)}},
    ],
)
def test_quote_readback_rejects_individual_origin_drift(monkeypatch, changes):
    cap = _capture(_ROW)
    snapshot = _published(monkeypatch, cap)
    snapshot.sections["latest_quote"].data["extra"].update(changes)
    with pytest.raises(ValueError, match="quote_origin_mismatch"):
        verify_close_quote_readback(
            snapshot, cap, _receipt(cap), _binding(), cutoff=_CUTOFF, calendar=_calendar()
        )


def test_quote_readback_requires_independent_execution_and_retention(monkeypatch):
    cap = _capture(_ROW)
    binding = _binding()
    snapshot = _published(monkeypatch, cap)
    forged = _execution()
    object.__setattr__(forged, "batch_id", str(_REQUEST))
    for other in (
        replace(binding, execution=None),
        replace(binding, provider_id=8),
        replace(binding, provider_id=True),
        replace(binding, provider_name="akshare"),
        replace(binding, execution=forged),
        replace(binding, execution=_execution(batch_id=str(_REQUEST))),
        replace(binding, ingested_run_id=_RUN),
        replace(binding, identity_hash="f" * 64),
    ):
        with pytest.raises(ValueError):
            verify_close_quote_readback(
                snapshot, cap, _receipt(cap), other, cutoff=_CUTOFF, calendar=_calendar()
            )
    for identity in (
        _execution(run_id=str(_INGESTED)),
        _execution(batch_id=str(UUID(int=0))),
        _execution(batch_id=str(_RUN)),
        _execution(run_id=str(_REQUEST)),
        _execution(ingested_run_id=str(_RUN)),
        _execution(provider_name="akshare"),
        _execution(dataset_key="equity.price.daily"),
    ):
        with pytest.raises(ValueError):
            verify_close_quote_readback(
                snapshot,
                cap,
                _receipt(cap),
                replace(binding, execution=identity, identity_hash=identity.identity_hash),
                cutoff=_CUTOFF,
                calendar=_calendar(),
            )


def test_quote_readback_reopens_retention_reference(monkeypatch):
    cap = _capture(_ROW)
    snapshot = _published(monkeypatch, cap)
    ref = _binding().payload_reference
    for other in (
        replace(ref, run_id=str(_REQUEST)),
        replace(ref, run_id=str(_INGESTED)),
        replace(ref, record_digest="sha256:" + "f" * 64),
        replace(
            ref, original_body_retained=False, retained_content_encoding="redacted_canonical_json"
        ),
    ):
        with pytest.raises(ValueError):
            verify_close_quote_readback(
                snapshot,
                cap,
                _receipt(cap),
                replace(_binding(), payload_reference=other),
                cutoff=_CUTOFF,
                calendar=_calendar(),
            )


def test_quote_readback_rejects_expired_fresh_label_and_requires_verified_session(monkeypatch):
    cap = _capture(_ROW)
    binding = replace(_binding(), max_age_seconds=3600)
    gate = {"max_age_seconds": 3600}
    with pytest.raises(ValueError, match="quote_expired"):
        verify_close_quote_readback(
            _published(monkeypatch, cap, metadata=gate),
            cap,
            _receipt(cap),
            binding,
            cutoff=_CUTOFF,
            calendar=_calendar(),
        )
    gate["freshness_status"] = "latest_completed_session"
    verify_close_quote_readback(
        _published(monkeypatch, cap, metadata=gate),
        cap,
        _receipt(cap),
        binding,
        cutoff=_CUTOFF,
        calendar=_calendar(),
    )


def test_reopen_quote_requires_the_persisted_original_and_matching_audit(monkeypatch):
    cap = _capture(_ROW)
    receipt = _receipt(cap)
    binding = _binding(cap)
    opened = reopen_close_quote_capture(receipt, binding, cutoff=_CUTOFF)
    assert opened == cap and opened is not cap
    assert review_close_quote(opened, receipt, cutoff=_CUTOFF).observed_at == _OBS
    snapshot = _published(monkeypatch, cap)
    row = binding.retained_payload
    for unbound in (
        replace(binding, retained_payload=None),
        replace(binding, retained_payload=replace(row, run_id=str(_INGESTED))),
        replace(binding, retained_payload=replace(row, request_params={})),
        replace(
            binding,
            retained_payload=replace(
                row, payload={**row.payload, "retained_response_json": cap.body.decode() + " "}
            ),
        ),
        replace(
            binding,
            retained_payload=replace(row, payload={**row.payload, "original_body_retained": False}),
        ),
        replace(binding, raw_audit=None),
        replace(binding, audit_reference=None),
        replace(binding, audit_reference=replace(binding.audit_reference, raw_audit_id="52")),
        replace(binding, raw_audit=replace(binding.raw_audit, latency_ms=199.0)),
    ):
        with pytest.raises(ValueError):
            reopen_close_quote_capture(receipt, unbound, cutoff=_CUTOFF)
        with pytest.raises(ValueError):
            verify_close_quote_readback(
                snapshot, cap, receipt, unbound, cutoff=_CUTOFF, calendar=_calendar()
            )


@pytest.mark.parametrize(
    "changes",
    [
        {"provider_name": "akshare"},
        {"capability": "financial"},
        {"extra": {"source_type": "other", "request_id": str(_REQUEST)}},
        {"extra": {"source_type": "akshare", "request_id": str(_RUN)}},
        {"extra": {"source_type": "akshare"}},
        {"status": "noop"},
        {"error_message": "transport_failed"},
        {"redacted": False},
        {"row_count": True},
        {"row_count": 2},
        {"raw_audit_id": "0"},
        {"response_payload_hash": _capture(_ROW).body_sha256},
        {"request_params_hash": "9" * 64},
        {
            "request_params": {
                "asset_codes": [_CODE, "000000.SZ"],
                "target_trade_date": _DAY.isoformat(),
            }
        },
        {
            "request_params": {
                "asset_codes": [_CODE],
                "target_trade_date": (_DAY - timedelta(days=1)).isoformat(),
            }
        },
        {"fetched_at": _END},
        {"fetched_at": _CUTOFF + timedelta(seconds=1)},
        {"run_id": str(_INGESTED)},
        {"ingested_run_id": str(_RUN)},
    ],
)
def test_retained_quote_refuses_rehashed_audit_outside_scope(changes):
    cap = _capture(_ROW)
    binding = _binding(cap)
    audit = replace(binding.raw_audit, **changes)
    if "request_params" in changes:
        digest = hashlib.sha256(
            json.dumps(audit.request_params, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()
        audit = replace(audit, request_params_hash=digest)
    audit = replace(audit, content_hash=raw_audit_content_hash(audit))
    with pytest.raises(ValueError, match="quote_ingestion_audit"):
        reopen_close_quote_capture(
            _receipt(cap),
            replace(binding, raw_audit=audit, audit_reference=audit.exact_reference()),
            cutoff=_CUTOFF,
        )


def _stage_scope(cap):
    return FrozenCloseBatch(
        provider_id=_AUDIT.provider_id,
        provider_name=_PROVIDER,
        dataset=DatasetKey("equity.quote.snapshot", "2.0", "1.0"),
        asset_codes=frozenset({_CODE}),
        session=_DAY,
        receipts=(_receipt(cap),),
    )


@pytest.mark.parametrize(
    "failure",
    [
        "no_authority",
        "scope_drift",
        "wrong_provider",
        "wrong_day",
        "wrong_dataset",
        "empty_pool",
        "missing_member",
        "duplicate_receipt",
        "mismatched_body",
        "different_route",
        "wrong_time",
        "extra_body",
        "duplicate_request",
        "swapped_responses",
        "cross_transaction",
        "untrusted_body",
    ],
)
def test_close_stage_rejects_invalid_scope_before_issuing_identity(failure):
    cap = _capture(_ROW)
    scope = _stage_scope(cap)
    receipt = scope.receipts[0]
    bodies = (cap,)
    alias = "django:default"
    if failure == "wrong_provider":
        scope = replace(scope, provider_id=9)
    elif failure == "wrong_day":
        scope = replace(scope, session=_DAY - timedelta(days=1))
    elif failure == "wrong_dataset":
        scope = replace(scope, dataset=DatasetKey("equity.price.daily", "2.0", "1.0"))
    elif failure == "empty_pool":
        scope = replace(scope, asset_codes=frozenset(), receipts=())
        bodies = ()
    elif failure == "missing_member":
        scope = replace(scope, asset_codes=frozenset({_CODE, "000000.SZ"}))
    elif failure == "duplicate_receipt":
        scope = replace(scope, receipts=(receipt, receipt))
        bodies = (cap, cap)
    elif failure == "mismatched_body":
        bodies = (_capture({**_ROW, "f2": 1.238}),)
    elif failure == "different_route":
        scope = replace(scope, receipts=(replace(receipt, audits=(replace(_AUDIT, rule_id=3),)),))
    elif failure == "extra_body":
        bodies = (cap, cap)
    elif failure in ("duplicate_request", "swapped_responses"):
        other = _capture({**_ROW, "f13": 0})
        r = _receipt(other, "000000.SZ")
        if failure == "swapped_responses":
            r = replace(r, request_id=_RUN, audits=(replace(_AUDIT, request_id=_RUN),))
        scope = replace(scope, asset_codes=frozenset({_CODE, r.asset_code}), receipts=(receipt, r))
        bodies = (cap, other) if failure == "duplicate_request" else (other, cap)
    elif failure == "untrusted_body":
        cap.payload["data"]["diff"][0]["f2"] = 1.237
    issuer = Mock(unit_of_work_key=alias)
    auth = Mock(
        side_effect=[
            None if failure == "no_authority" else scope,
            replace(scope, provider_name="changed") if failure == "scope_drift" else scope,
        ]
    )
    now = _END if failure == "wrong_time" else _CUTOFF
    with pytest.raises(ValueError):
        StageCloseQuoteBatch(
            authorize=auth,
            clock=SimpleNamespace(now=lambda: now),
            unit_of_work=SimpleNamespace(unit_of_work_key=alias, atomic=nullcontext),
            issuer=issuer,
            facts=Mock(unit_of_work_key=alias),
            audits=Mock(unit_of_work_key=alias),
            payloads=Mock(
                unit_of_work_key="django:other" if failure == "cross_transaction" else alias
            ),
            writer=Mock(database_alias="default"),
        ).execute(bodies)
    issuer.issue.assert_not_called()


def test_quote_readback_rejects_normalized_clock_text(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = _capture(_ROW)
    snapshot = _published(monkeypatch, cap, metadata={"observed_at": "2026-12-17T15:00:00+07:60"})
    with pytest.raises(ValueError):
        verify_close_quote_readback(
            snapshot, cap, _receipt(cap), _binding(), cutoff=_CUTOFF, calendar=_calendar()
        )
