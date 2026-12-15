"""Check target-session prices against the original unadjusted daily table."""

import dataclasses
import hashlib
import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from apps.data_center.application.model_market_data import ModelMarketRoute
from apps.data_center.application.price_session_capture import CapturedPriceSession
from apps.data_center.domain.model_market_data import ModelDailyBar
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
    parse_provider_response_json,
)
from apps.data_center.infrastructure.provider_adapters import TushareUnifiedProviderAdapter
from apps.data_center.infrastructure.tushare_client import TushareResponseEvidence, _provider_frame
from core.exceptions import DataFetchError
from tests.unit.data_center.test_model_history_preparation import AuditRecorder, _service
from tests.unit.data_center.test_phase3_provider_adapters import _config

DAY = date(2026, 12, 4)
OBSERVED = datetime(2026, 12, 4, 10, tzinfo=UTC)
CODES = ("000001.SZ", "000002.SZ")
FIELDS = ["ts_code", "trade_date", "open", "high", "low", "close", "vol", "pct_chg", "amount"]
FIRST = ["000001.SZ", "20261204", 10.0, 11.0, 9.0, 10.5, 12.34, 1.5, 8.079]


def _session(items):
    payload = {"code": 0, "data": {"fields": FIELDS, "items": items, "has_more": False}}
    body = json.dumps(payload).encode()
    capture = ProviderResponseCapture(
        body=body,
        payload=parse_provider_response_json(body),
        body_sha256=hashlib.sha256(body).hexdigest(),
        body_size_bytes=len(body),
        response_completed_at=OBSERVED,
        transport=ProviderResponseTransport.DIRECT,
        status_code=200,
        content_type="application/json",
    )
    return CapturedPriceSession(17, "named provider", DAY, capture)


def _bar():
    return ModelDailyBar(
        CODES[0], DAY, 10.0, 11.0, 9.0, 10.5, 12.34 * 100, 1.5, 1.02, "tushare", 8.079 * 1000
    )


def _bind(session, *rows):
    return session.bind_bars(
        provider_id=17,
        provider_name="named provider",
        source_type="tushare",
        trade_date=DAY,
        asset_codes=CODES,
        rows=rows,
    )


def test_only_exact_daily_rows_receive_original_identity():
    session = _session([FIRST, ["600000.SH", *FIRST[1:]]])
    (bar,) = _bind(session, _bar())
    assert (bar.volume, bar.amount, bar.close, bar.fetched_at) == (1234, 8079, 10.5, OBSERVED)
    assert bar.raw_payload_hash == session.capture.body_sha256
    assert bar.source_record_id == f"tushare:daily:20261204:000001.SZ:{bar.raw_payload_hash[:16]}"


def test_absent_turnover_stays_missing():
    session = _session([[*FIRST[:-1], None]])
    assert _bind(session, dataclasses.replace(_bar(), amount=None))[0].amount is None


@pytest.mark.parametrize(
    ("items", "rows"),
    [
        ([FIRST, FIRST], (_bar(),)),
        ([FIRST, [CODES[1], *FIRST[1:]]], (_bar(),)),
        ([FIRST], (_bar(), _bar())),
        ([FIRST], (dataclasses.replace(_bar(), close=10.6),)),
        ([FIRST], (dataclasses.replace(_bar(), volume=12.34),)),
        ([FIRST], (dataclasses.replace(_bar(), amount=8079.01),)),
        ([[*FIRST[:-1], None]], (_bar(),)),
        ([FIRST, ["600000.SH", "20261203", *FIRST[2:]]], (_bar(),)),
    ],
)
def test_mismatched_rows_cannot_be_linked_to_the_body(items, rows):
    with pytest.raises(DataFetchError):
        _bind(_session(items), *rows)


@pytest.mark.parametrize("original_available", [True, False])
def test_normal_target_prepare_carries_the_physical_daily_body_to_the_audited_writer(
    monkeypatch: pytest.MonkeyPatch, original_available: bool
) -> None:
    items = [FIRST, [CODES[1], *FIRST[1:]]]
    capture = _session(items).capture
    evidence = TushareResponseEvidence(capture.body_sha256, OBSERVED, response_capture=capture)
    daily = Mock(
        return_value=_provider_frame(items, FIELDS, None, evidence if original_available else None)
    )
    factor = Mock(
        return_value=pd.DataFrame(
            [{"ts_code": code, "trade_date": "20261204", "adj_factor": 2.0} for code in CODES]
        )
    )

    def client(**params):
        assert params["dataset_key"] == "equity.price.bar"
        if params.get("capture_provider_responses"):
            return SimpleNamespace(daily=daily)
        return SimpleNamespace(adj_factor=factor)

    monkeypatch.setattr(
        "apps.data_center.infrastructure._provider_adapter_tushare.create_tushare_pro_client",
        client,
    )
    received = []

    class Audit(AuditRecorder):
        def record_model_history_fetch_success(self, *, captured_session, **kwargs):
            assert captured_session.capture is capture
            received.extend(
                captured_session.bind_bars(
                    provider_id=kwargs["provider_id"],
                    provider_name="named provider",
                    source_type="tushare",
                    trade_date=DAY,
                    asset_codes=kwargs["asset_codes"],
                    rows=kwargs["rows"],
                )
            )
            assert all(row.adjustment_factor == 2.0 for row in kwargs["rows"])
            return super().record_model_history_fetch_success(**kwargs)

    audit = Audit({1: "tushare"})
    adapter = TushareUnifiedProviderAdapter(_config("tushare", "named provider"))
    source = adapter.model_market_source(tolerance=0.01, history_fetch_audit=audit)
    service = _service(
        (ModelMarketRoute("named provider", source, "tushare", provider_id=1),), audit
    )
    service.prepare_target_session_history(CODES, DAY)
    daily.assert_called_once_with(trade_date="20261204")
    factor.assert_called_once_with(trade_date="20261204")
    if not original_available:
        assert received == [] and audit.successes == []
        assert audit.failures[0][2].code == "TUSHARE_PROVIDER_RESPONSE_CAPTURE_UNAVAILABLE"
        return
    assert {bar.asset_code for bar in received} == set(CODES)
    assert {bar.raw_payload_hash for bar in received} == {capture.body_sha256}
    assert {bar.close for bar in received} == {10.5}


@pytest.mark.parametrize("requested", [(CODES[0], "UNRELATED"), (CODES[0], CODES[0]), ()])
def test_price_session_never_records_an_unvalidated_request_universe(
    requested: tuple[str, ...],
) -> None:
    session = _session([FIRST])
    with pytest.raises(DataFetchError, match="target-session"):
        session.bind_bars(
            provider_id=17,
            provider_name="named provider",
            source_type="tushare",
            trade_date=DAY,
            asset_codes=requested,
            rows=(_bar(),) if requested else (),
        )
