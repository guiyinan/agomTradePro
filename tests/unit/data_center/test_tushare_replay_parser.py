"""Offline tests exercise the Tushare production row mapping seams."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.data_center.domain.entities import ProviderConfig
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
    parse_provider_response_json,
)
from apps.data_center.infrastructure import tushare_session_valuation_capture as valuation_source
from apps.data_center.infrastructure._provider_adapter_tushare import TushareUnifiedProviderAdapter
from apps.data_center.infrastructure.gateways.tushare_gateway import TushareGateway
from apps.data_center.infrastructure.tushare_client import (
    TushareResponseEvidence,
    _provider_frame,
)
from apps.data_center.infrastructure.tushare_replay_parser import (
    map_tushare_daily_basic_row,
    matches_tushare_market_cap_unit,
    parse_tushare_daily_quote_rows,
    tushare_market_cap_cny,
)
from core.exceptions import TushareError


def _config() -> ProviderConfig:
    return ProviderConfig(
        id=1,
        name="tushare-fixture",
        source_type="tushare",
        is_active=True,
        priority=1,
        api_key="fixture-only",
        api_secret="",
        http_url="",
        api_endpoint="",
        extra_config={},
        description="",
    )


def test_production_quote_path_accepts_witnessed_frame_and_replay_target(monkeypatch) -> None:
    completed_at = datetime(2026, 9, 23, 8, 5, tzinfo=UTC)
    frame = _provider_frame(
        [
            ["000001.SZ", "20260923", 12.5, 12.0, 200, 2_500],
        ],
        ["ts_code", "trade_date", "close", "pre_close", "vol", "amount"],
        None,
        TushareResponseEvidence("a" * 64, completed_at),
    )
    gateway = TushareGateway()
    monkeypatch.setattr(
        gateway,
        "_create_client",
        lambda: SimpleNamespace(daily=lambda **_kwargs: frame),
    )

    quotes = gateway.get_quote_snapshots(["000001.SZ"], target_trade_date=date(2026, 9, 23))
    replayed = parse_tushare_daily_quote_rows(
        frame.to_dict("records"),
        requested_asset_code="000001.SZ",
        source="tushare",
        fetched_at=completed_at,
        target_date=date(2026, 9, 23),
        response_evidence=frame.response_evidence,
    )

    assert len(quotes) == 1
    assert replayed is not None
    assert quotes[0].price == replayed.price == 12.5
    assert quotes[0].observed_at == datetime(2026, 9, 23, 7, tzinfo=UTC)
    assert quotes[0].fetched_at == completed_at
    assert quotes[0].extra["raw_payload_hash"] == "a" * 64
    assert quotes[0].extra["raw_payload_scope"] == "batch_response_body"
    assert quotes[0].extra["response_completed_at"] == completed_at.isoformat()
    expected_source_record_id = "tushare:daily:20260923:000001.SZ:" + "a" * 16
    assert quotes[0].extra["source_record_id"] == expected_source_record_id
    assert replayed.extra["source_record_id"] == expected_source_record_id
    assert quotes[0].volume == replayed.volume == 20_000
    assert quotes[0].amount == replayed.amount == 2_500_000


def test_daily_quote_normalizes_fractional_lots_and_rejects_invalid_units() -> None:
    fetched_at = datetime(2026, 9, 23, 8, 5, tzinfo=UTC)
    quote = parse_tushare_daily_quote_rows(
        [{"trade_date": "20260923", "close": 12.5, "vol": "10.50", "amount": "2.25"}],
        requested_asset_code="000001.SZ",
        source="tushare",
        fetched_at=fetched_at,
    )
    invalid = parse_tushare_daily_quote_rows(
        [{"trade_date": "20260923", "close": 12.5, "vol": "0.001", "amount": -1}],
        requested_asset_code="000001.SZ",
        source="tushare",
        fetched_at=fetched_at,
    )

    assert quote is not None and quote.volume == 1_050 and quote.amount == 2_250
    assert invalid is not None and invalid.volume is None and invalid.amount is None


def test_provider_adapter_preserves_quote_response_identity(monkeypatch) -> None:
    """The application quote keeps witnessed gateway identity metadata intact."""

    completed_at = datetime(2026, 9, 23, 8, 5, tzinfo=UTC)
    evidence = TushareResponseEvidence("f" * 64, completed_at)
    gateway_quote = parse_tushare_daily_quote_rows(
        [{"trade_date": "20260923", "close": 12.5, "pct_chg": "0"}],
        requested_asset_code="000001.SZ",
        source="tushare-fixture",
        fetched_at=completed_at,
        target_date=date(2026, 9, 23),
        response_evidence=evidence,
    )
    assert gateway_quote is not None
    monkeypatch.setattr(
        TushareGateway,
        "get_quote_snapshots",
        lambda _gateway, _asset_codes, *, target_trade_date: [gateway_quote],
    )

    quotes = TushareUnifiedProviderAdapter(_config()).fetch_quote_snapshots_for_session(
        ["000001.SZ"], date(2026, 9, 23)
    )

    assert len(quotes) == 1
    assert quotes[0].extra["raw_payload_hash"] == "f" * 64
    assert quotes[0].extra["raw_payload_scope"] == "batch_response_body"
    assert quotes[0].extra["source_record_id"] == ("tushare:daily:20260923:000001.SZ:" + "f" * 16)


def test_witnessed_frame_preserves_dataframe_operations_for_all_consumers() -> None:
    completed_at = datetime(2026, 9, 23, 8, 5, tzinfo=UTC)
    frame = _provider_frame(
        [
            ["000001.SZ", "20260923", 12.5],
            ["000001.SZ", "20260922", 12.0],
        ],
        ["ts_code", "trade_date", "close"],
        None,
        TushareResponseEvidence("e" * 64, completed_at),
    )

    assert len(frame) == 2
    assert set(frame.columns) == {"ts_code", "trade_date", "close"}
    assert frame["trade_date"].tolist() == ["20260923", "20260922"]
    assert frame.sort_values("trade_date").to_dict("records")[0]["close"] == 12.0
    assert frame.copy().loc[frame["close"] > 12.0].to_dict("records") == [
        {"ts_code": "000001.SZ", "trade_date": "20260923", "close": 12.5}
    ]


def test_production_daily_basic_path_uses_the_same_row_mapper(monkeypatch) -> None:
    completed_at = datetime(2026, 9, 23, 8, 5, tzinfo=UTC)
    evidence = TushareResponseEvidence("b" * 64, completed_at)
    frame = _provider_frame(
        [["000001.SZ", "20260923", 5.2, 0.5, 2256.91, 2256.87, 1.4]],
        ["ts_code", "trade_date", "pe_ttm", "pb", "total_mv", "circ_mv", "dv_ttm"],
        None,
        evidence,
    )

    class _Pro:
        def daily_basic(self, **_kwargs: object) -> object:
            return frame

    adapter = TushareUnifiedProviderAdapter(_config())
    monkeypatch.setattr(adapter, "_create_pro_client", lambda: _Pro())

    facts = adapter.fetch_current_valuations(["000001.SZ"], date(2026, 9, 23))

    assert len(facts) == 1
    fact = facts[0]
    assert fact.market_cap == 22_569_100.0
    assert fact.float_market_cap == 22_568_700.0
    assert fact.observed_at == datetime(2026, 9, 23, 7, tzinfo=UTC)
    assert fact.available_at == fact.fetched_at == completed_at
    assert fact.raw_payload_hash == "b" * 64
    assert matches_tushare_market_cap_unit(2256.91, fact.market_cap)
    assert not matches_tushare_market_cap_unit(2256.91, 2256.91)


@pytest.mark.parametrize("value", [1.1017, "1.1017", Decimal("1.1017")])
def test_market_cap_scales_before_converting_to_float(value: object) -> None:
    assert tushare_market_cap_cny(value) == 11017.0


@pytest.mark.parametrize(
    "value", [True, None, -1, "NaN", "1e307", Decimal("1234567890123456.7891")]
)
def test_market_cap_invalid_or_inexact_values_are_not_usable(value: object) -> None:
    assert tushare_market_cap_cny(value) is None
    assert matches_tushare_market_cap_unit(value, None) is (value is None)


def test_replay_target_missing_source_date_and_followup_body_are_distinguishable() -> None:
    old_row = {"trade_date": "20260922", "close": "12.0"}
    assert (
        parse_tushare_daily_quote_rows(
            [old_row],
            requested_asset_code="000001.SZ",
            source="tushare",
            fetched_at=datetime(2026, 9, 23, 8, 5, tzinfo=UTC),
            target_date=date(2026, 9, 23),
        )
        is None
    )
    assert (
        map_tushare_daily_basic_row(
            {"pb": 0.5},
            asset_code="000001.SZ",
            source="tushare",
            provider_extra={"source_type": "tushare"},
            response_completed_at=datetime(2026, 9, 23, 8, 5, tzinfo=UTC),
        )
        is None
    )
    first = map_tushare_daily_basic_row(
        {"trade_date": "20260923", "pb": 0.5, "total_mv": 2256.91},
        asset_code="000001.SZ",
        source="tushare",
        provider_extra={"source_type": "tushare"},
        response_completed_at=datetime(2026, 9, 23, 8, 5, tzinfo=UTC),
        response_evidence=TushareResponseEvidence(
            "c" * 64, datetime(2026, 9, 23, 8, 5, tzinfo=UTC)
        ),
    )
    later = map_tushare_daily_basic_row(
        {"trade_date": "20260923", "pb": 0.6, "total_mv": 2300.0},
        asset_code="000001.SZ",
        source="tushare",
        provider_extra={"source_type": "tushare"},
        response_completed_at=datetime(2026, 9, 23, 9, 0, tzinfo=UTC),
        response_evidence=TushareResponseEvidence(
            "d" * 64, datetime(2026, 9, 23, 9, 0, tzinfo=UTC)
        ),
    )
    assert first is not None and later is not None
    assert first.pb == 0.5 and later.pb == 0.6
    assert first.market_cap == 22_569_100.0 and later.market_cap == 23_000_000.0
    assert first.source_record_id != later.source_record_id


def _captured_valuation_provider(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> tuple[TushareUnifiedProviderAdapter, list[dict[str, str]]]:
    completed = datetime(2026, 9, 23, 8, 10, tzinfo=UTC)
    capture = ProviderResponseCapture(
        body,
        parse_provider_response_json(body),
        hashlib.sha256(body).hexdigest(),
        len(body),
        completed,
        200,
        "application/json",
        ProviderResponseTransport.DIRECT,
    )
    evidence = TushareResponseEvidence(capture.body_sha256, completed, response_capture=capture)
    requests: list[dict[str, str]] = []

    def daily_basic(**params: str) -> SimpleNamespace:
        requests.append(params)
        return SimpleNamespace(response_evidence=evidence)

    def client(**kwargs: object) -> SimpleNamespace:
        assert kwargs["dataset_key"] == "equity.valuation.fact"
        assert kwargs["capture_provider_responses"] is True
        return SimpleNamespace(daily_basic=daily_basic)

    monkeypatch.setattr(valuation_source, "create_tushare_pro_client", client)
    return TushareUnifiedProviderAdapter(_config()), requests


def test_full_session_valuation_reads_original_numbers_and_preserves_gaps(monkeypatch) -> None:
    target = date(2026, 9, 23)
    body = b'{"code":0,"data":{"fields":["ts_code","trade_date","pe_ttm","pb","total_mv","circ_mv"],"items":[["000001.XSHE","20260923",null,1.25,2256.91,2000],["600000.SH","20260923",11,1,100,80]]}}'
    adapter, calls = _captured_valuation_provider(monkeypatch, body)
    data = adapter.fetch_current_valuations_with_capture(["000001.SZ", "000002.SZ"], target)
    data.validate_request(_config(), target, ["000001.SZ", "000002.SZ"])
    assert calls == [{"trade_date": "20260923"}]
    assert data.capture.body == body
    (fact,) = data.facts
    assert fact.asset_code == "000001.SZ" and fact.pe_ttm is None
    assert (fact.pb, fact.market_cap, fact.float_market_cap) == (1.25, 22569100, 20000000)
    assert fact.available_at == fact.fetched_at == data.capture.response_completed_at
    assert fact.raw_payload_hash == hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize(
    ("data", "error_code"),
    [
        (
            {"fields": ["ts_code", "trade_date"], "items": [["000001.SZ", "20260922"]]},
            "VALUATION_SESSION_CAPTURE_MISMATCH",
        ),
        (
            {
                "fields": ["ts_code", "trade_date"],
                "items": [["000001.SZ", "20260923"], ["000001.XSHE", "20260923"]],
            },
            "VALUATION_SESSION_CAPTURE_MISMATCH",
        ),
        ({"fields": [], "items": [[]]}, "TUSHARE_INVALID_PAYLOAD"),
        (
            {"fields": ["ts_code", "trade_date"], "items": [], "has_more": True},
            "MODEL_MARKET_INCOMPLETE_RESULT",
        ),
    ],
)
def test_full_session_valuation_rejects_invalid_rows_without_a_second_request(
    monkeypatch: pytest.MonkeyPatch, data: dict[str, object], error_code: str
) -> None:
    body = json.dumps({"code": 0, "data": data}).encode()
    adapter, calls = _captured_valuation_provider(monkeypatch, body)
    with pytest.raises(TushareError) as error:
        adapter.fetch_current_valuations_with_capture(["000001.SZ"], date(2026, 9, 23))
    assert error.value.code == error_code
    assert calls == [{"trade_date": "20260923"}]


def test_full_session_valuation_reports_only_the_upstream_business_code(monkeypatch) -> None:
    body = b'{"code":-2199,"msg":"private service detail","data":null}'
    adapter, calls = _captured_valuation_provider(monkeypatch, body)
    with pytest.raises(TushareError) as error:
        adapter.fetch_current_valuations_with_capture(["000001.SZ"], date(2026, 9, 23))
    assert error.value.code == "TUSHARE_PROVIDER_REJECTED"
    assert error.value.details == {"api_name": "daily_basic", "provider_code": -2199}
    assert "private service detail" not in str(error.value)
    assert len(calls) == 1


def test_full_session_valuation_preserves_missing_trailing_ratios(monkeypatch) -> None:
    body = b'{"code":0,"data":{"fields":["ts_code","trade_date","pe","ps","pb"],"items":[["000001.SZ","20260923",12.5,3.8,1.2]]}}'
    provider, calls = _captured_valuation_provider(monkeypatch, body)
    session = provider.fetch_current_valuations_with_capture(["000001.SZ"], date(2026, 9, 23))
    (fact,) = session.facts
    assert fact.pb == 1.2 and fact.pe_ttm is None and fact.ps_ttm is None
    assert len(calls) == 1
