"""Tushare wire formats respect live egress rules across all supported modes."""

import os
from datetime import UTC, date, datetime
from hashlib import sha256
from types import SimpleNamespace
from typing import Any
from unittest import TestCase
from unittest.mock import Mock
from uuid import UUID

import pytest

from apps.data_center.application import egress_service
from apps.data_center.application.financial_response_artifact import (
    RetainedFinancialResponsePayload,
)
from apps.data_center.domain.egress_routing import (
    EgressRequestContext,
    EgressRouteDecision,
    EgressStrategy,
)
from apps.data_center.domain.financial_response_artifact import FinancialResponseArtifactRef
from apps.data_center.domain.financial_response_evidence import (
    FinancialRequestScope,
    FinancialResponseEvidence,
    FinancialResponseScope,
    FinancialResponseScopeBasis,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
    parse_provider_response_json,
)
from apps.data_center.infrastructure import tushare_client
from core.exceptions import TushareError


def _retained_financial_reference() -> FinancialResponseArtifactRef:
    """Build one exact retained response reference for all routed modes."""

    return FinancialResponseArtifactRef(
        capture_id=UUID("20000000-0000-4000-8000-000000000006"),
        location="financial-response/routed-modes.bin",
        evidence=FinancialResponseEvidence(
            body_sha256="a" * 64,
            body_size_bytes=128,
            response_completed_at=datetime(2026, 9, 22, 4, 0, tzinfo=UTC),
            request_scope=FinancialRequestScope(
                provider_name="Tushare Pro",
                dataset_key="equity.financial.fact",
                asset_code="000001.SZ",
                period_limit=2,
            ),
            response_scope=FinancialResponseScope(
                asset_codes=("000001.SZ",),
                period_ends=(date(2025, 12, 31),),
                row_count=1,
            ),
            response_scope_basis=FinancialResponseScopeBasis.PROVIDER_BODY_VERIFIED,
        ),
        format_version="financial-response-artifact.v1",
        encryption_algorithm="fernet",
        encryption_key_ref="config_center.data02.test-key",
        encryption_key_version="v1",
    )


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
def test_configured_provider_routes_real_query_with_original_wire_format(monkeypatch, mode):
    settings = tushare_client.TushareRuntimeSettings(
        token="test-private-token", http_url="https://market.example.com/pro", request_mode=mode
    )
    monkeypatch.setattr(
        tushare_client, "resolve_tushare_runtime_settings", lambda **_kwargs: settings
    )
    sdk = Mock()
    sdk._DataApi__http_url = settings.http_url
    sdk_module = SimpleNamespace(pro_api=lambda _token: sdk)
    original_import = tushare_client.import_module
    monkeypatch.setattr(
        tushare_client,
        "import_module",
        lambda name: sdk_module if name == "tushare" else original_import(name),
    )
    session = Mock()
    session.headers = {}
    monkeypatch.setattr(tushare_client, "_create_requests_session", lambda: session)
    route = EgressRouteDecision(
        rule_id=5, strategy=EgressStrategy.FIXED, candidates=(9,), reason="matched_rule"
    )
    preview = Mock(return_value=route)
    monkeypatch.setattr(egress_service, "preview_route", preview)
    execute = Mock(
        return_value={
            "code": 0,
            "data": {"fields": ["ts_code", "close"], "items": [["000001.SZ", 12.3]]},
        }
    )
    monkeypatch.setattr(egress_service, "execute_provider_request", execute)
    before = dict(os.environ)
    client = tushare_client.create_tushare_pro_client(
        provider_id=3, deployment_region="overseas", dataset_key="equity.price.bar"
    )
    result = client.daily(ts_code="000001.SZ")
    assert result.iloc[0]["close"] == 12.3
    context = execute.call_args.args[0]
    assert context.provider_id == 3
    assert context.dataset_key == "equity.price.bar"
    expected_suffix = "/daily" if mode == "rest_path" else ""
    assert context.target_url == settings.http_url + expected_suffix
    assert execute.call_args.kwargs["method"] == ("GET" if mode == "rest_path" else "POST")
    assert execute.call_args.kwargs["max_attempts"] == 2
    assert dict(os.environ) == before
    sdk.query.assert_not_called()
    session.get.assert_not_called()
    session.post.assert_not_called()


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
@pytest.mark.parametrize("provider_code", [False, 0.0, "0", None])
def test_routed_clients_reject_non_integer_provider_codes(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    provider_code: object,
) -> None:
    """JSON values merely equal to zero cannot authorize a provider success."""

    settings = tushare_client.TushareRuntimeSettings(
        token="test-private-token",
        http_url="https://market.example.com/pro",
        request_mode=mode,
    )
    monkeypatch.setattr(
        tushare_client,
        "resolve_tushare_runtime_settings",
        lambda **_kwargs: settings,
    )
    sdk = Mock()
    sdk._DataApi__http_url = settings.http_url
    sdk_module = SimpleNamespace(pro_api=lambda _token: sdk)
    original_import = tushare_client.import_module
    monkeypatch.setattr(
        tushare_client,
        "import_module",
        lambda name: sdk_module if name == "tushare" else original_import(name),
    )
    session = Mock()
    session.headers = {}
    monkeypatch.setattr(tushare_client, "_create_requests_session", lambda: session)
    monkeypatch.setattr(
        egress_service,
        "preview_route",
        Mock(
            return_value=EgressRouteDecision(
                rule_id=5,
                strategy=EgressStrategy.FIXED,
                candidates=(9,),
                reason="matched_rule",
            )
        ),
    )
    monkeypatch.setattr(
        egress_service,
        "execute_provider_request",
        Mock(
            return_value={
                "code": provider_code,
                "data": {"fields": ["ts_code"], "items": [["000001.SZ"]]},
            }
        ),
    )
    client = tushare_client.create_tushare_pro_client(
        provider_id=3,
        deployment_region="overseas",
        dataset_key="equity.price.bar",
    )

    with pytest.raises(tushare_client.TushareError) as caught:
        client.daily(ts_code="000001.SZ")

    assert caught.value.code == "TUSHARE_INVALID_PAYLOAD"


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
@pytest.mark.parametrize("api_name", ["daily", "daily_basic"])
@pytest.mark.parametrize(
    ("provider_data", "expected_code"),
    [
        ({"fields": [], "items": []}, "TUSHARE_DATA_NOT_YET_AVAILABLE"),
        ({"fields": ["unknown"], "items": []}, "TUSHARE_INVALID_PAYLOAD"),
        (
            {"fields": ["ts_code", "trade_date", "close"], "items": [["000001.SZ"]]},
            "TUSHARE_INVALID_PAYLOAD",
        ),
    ],
)
def test_daily_snapshot_contract_rejects_empty_and_malformed_provider_tables(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    api_name: str,
    provider_data: dict[str, object],
    expected_code: str,
) -> None:
    """The observed successful-empty envelope is unavailable, never a valid snapshot."""

    settings = tushare_client.TushareRuntimeSettings(
        token="test-private-token",
        http_url="https://market.example.com/pro",
        request_mode=mode,
    )
    monkeypatch.setattr(
        tushare_client,
        "resolve_tushare_runtime_settings",
        lambda **_kwargs: settings,
    )
    sdk = Mock()
    sdk._DataApi__http_url = settings.http_url
    sdk_module = SimpleNamespace(pro_api=lambda _token: sdk)
    original_import = tushare_client.import_module
    monkeypatch.setattr(
        tushare_client,
        "import_module",
        lambda name: sdk_module if name == "tushare" else original_import(name),
    )
    session = Mock()
    session.headers = {}
    monkeypatch.setattr(tushare_client, "_create_requests_session", lambda: session)
    monkeypatch.setattr(
        egress_service,
        "preview_route",
        Mock(
            return_value=EgressRouteDecision(
                rule_id=5,
                strategy=EgressStrategy.FIXED,
                candidates=(9,),
                reason="matched_rule",
            )
        ),
    )
    execute = Mock(return_value={"code": 0, "msg": None, "data": provider_data})
    monkeypatch.setattr(egress_service, "execute_provider_request", execute)
    client = tushare_client.create_tushare_pro_client(
        provider_id=3,
        deployment_region="overseas",
        dataset_key="equity.quote.snapshot",
    )

    with pytest.raises(tushare_client.TushareError) as caught:
        getattr(client, api_name)(trade_date="20260928")

    assert caught.value.code == expected_code


def test_sdk_direct_daily_empty_result_is_not_treated_as_success(monkeypatch: pytest.MonkeyPatch):
    """The un-routed official SDK branch must enforce the same full-session contract."""

    sdk = Mock()
    sdk.query.return_value = SimpleNamespace(empty=True)
    client = tushare_client._RoutedSdkClient(
        sdk_client=sdk,
        token="test-private-token",
        http_url="https://market.example.com/pro",
        provider_id=3,
        deployment_region="overseas",
        dataset_key="equity.quote.snapshot",
    )
    monkeypatch.setattr(
        egress_service,
        "preview_route",
        Mock(
            return_value=EgressRouteDecision(
                rule_id=None,
                strategy=EgressStrategy.DIRECT,
                candidates=(None,),
                reason="no_matching_rule",
            )
        ),
    )

    with pytest.raises(tushare_client.TushareError) as caught:
        client.daily(trade_date="20260928")

    assert caught.value.code == "TUSHARE_DATA_NOT_YET_AVAILABLE"
    sdk.query.assert_called_once_with("daily", fields="", trade_date="20260928")


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
def test_routed_financial_clients_preserve_retained_artifact_reference(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    """Every routed financial mode carries the retained reference to its frame."""

    settings = tushare_client.TushareRuntimeSettings(
        token="test-private-token",
        http_url="https://market.example.com/pro",
        request_mode=mode,
    )
    monkeypatch.setattr(
        tushare_client,
        "resolve_tushare_runtime_settings",
        lambda **_kwargs: settings,
    )
    sdk = Mock()
    sdk._DataApi__http_url = settings.http_url
    sdk_module = SimpleNamespace(pro_api=lambda _token: sdk)
    original_import = tushare_client.import_module
    monkeypatch.setattr(
        tushare_client,
        "import_module",
        lambda name: sdk_module if name == "tushare" else original_import(name),
    )
    session = Mock()
    session.headers = {}
    monkeypatch.setattr(tushare_client, "_create_requests_session", lambda: session)
    monkeypatch.setattr(
        egress_service,
        "preview_route",
        Mock(
            return_value=EgressRouteDecision(
                rule_id=5,
                strategy=EgressStrategy.FIXED,
                candidates=(9,),
                reason="matched_rule",
            )
        ),
    )
    reference = _retained_financial_reference()
    handler = Mock(
        return_value=RetainedFinancialResponsePayload(
            payload={
                "code": 0,
                "data": {
                    "fields": ["ts_code", "end_date", "ann_date", "roe"],
                    "items": [["000001.SZ", "20251231", "20260330", 12.5]],
                },
            },
            reference=reference,
        )
    )
    client = tushare_client.create_tushare_pro_client(
        provider_id=3,
        deployment_region="overseas",
        dataset_key="equity.financial.fact",
        financial_response_handler=handler,
    )

    result = client.fina_indicator(ts_code="000001.SZ", limit=2)

    assert result.artifact_reference is reference
    assert result.to_dict("records") == [
        {
            "ts_code": "000001.SZ",
            "end_date": "20251231",
            "ann_date": "20260330",
            "roe": 12.5,
        }
    ]
    handler.assert_called_once()
    sdk.query.assert_not_called()
    session.get.assert_not_called()
    session.post.assert_not_called()


def test_sdk_rechecks_rule_when_existing_client_is_reused(monkeypatch):
    sdk = Mock()
    sdk.query.return_value = "legacy-result"
    client = tushare_client._RoutedSdkClient(
        sdk_client=sdk,
        token="test-token",
        http_url="https://market.example.com/pro",
        provider_id=3,
        deployment_region="overseas",
        dataset_key="",
    )
    direct = EgressRouteDecision(
        rule_id=None, strategy=EgressStrategy.DIRECT, candidates=(None,), reason="no_matching_rule"
    )
    fixed = EgressRouteDecision(
        rule_id=5, strategy=EgressStrategy.FIXED, candidates=(9,), reason="matched_rule"
    )
    monkeypatch.setattr(egress_service, "preview_route", Mock(side_effect=[direct, fixed]))
    execute = Mock(return_value={"code": 0, "data": {"fields": ["name"], "items": [["example"]]}})
    monkeypatch.setattr(egress_service, "execute_provider_request", execute)
    assert client.stock_basic() == "legacy-result"
    assert client.stock_basic().iloc[0]["name"] == "example"
    assert sdk.query.call_count == 1
    assert execute.call_args.args[0].dataset_key == "tushare.stock_basic"


def test_configured_sdk_endpoint_keeps_single_post_url_without_an_egress_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured relay URL must not be rewritten by the third-party SDK."""

    settings = tushare_client.TushareRuntimeSettings(
        token="test-private-token",
        http_url="https://market.example.com/internal/tushare-gateway",
        request_mode="sdk_path",
    )
    monkeypatch.setattr(
        tushare_client,
        "resolve_tushare_runtime_settings",
        lambda **_kwargs: settings,
    )
    sdk = Mock()
    sdk._DataApi__http_url = settings.http_url
    sdk_module = SimpleNamespace(pro_api=lambda _token: sdk)
    original_import = tushare_client.import_module
    monkeypatch.setattr(
        tushare_client,
        "import_module",
        lambda name: sdk_module if name == "tushare" else original_import(name),
    )
    response = Mock()
    response.status_code = 200
    response.content = b'{"code":0}'
    response.json.return_value = {
        "code": 0,
        "data": {
            "fields": ["ts_code", "trade_date", "close"],
            "items": [["000001.SZ", "20260924", 12.3]],
        },
    }
    session = Mock()
    session.headers = {}
    session.post.return_value = response
    monkeypatch.setattr(tushare_client, "_create_requests_session", lambda: session)
    monkeypatch.setattr(
        egress_service,
        "preview_route",
        Mock(
            return_value=EgressRouteDecision(
                rule_id=None,
                strategy=EgressStrategy.DIRECT,
                candidates=(None,),
                reason="no_matching_rule",
            )
        ),
    )

    client = tushare_client.create_tushare_pro_client(
        provider_id=2,
        deployment_region="overseas",
        dataset_key="equity.quote.snapshot",
    )
    result = client.daily(trade_date="20260924")

    assert result.iloc[0]["close"] == 12.3
    session.post.assert_called_once()
    assert session.post.call_args.args[0] == settings.http_url
    assert session.post.call_args.kwargs["json"]["api_name"] == "daily"
    sdk.query.assert_not_called()


def test_operation_cache_reuses_full_market_tables_across_batch_dataset_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One operation reaches each full-market endpoint once across all batches."""

    settings = tushare_client.TushareRuntimeSettings(
        token="test-private-token",
        http_url="https://market.example.com/pro",
        request_mode="unified_relay",
    )
    monkeypatch.setattr(
        tushare_client,
        "resolve_tushare_runtime_settings",
        lambda **_kwargs: settings,
    )
    session = Mock()
    session.headers = {}
    monkeypatch.setattr(tushare_client, "_create_requests_session", lambda: session)
    monkeypatch.setattr(
        egress_service,
        "preview_route",
        Mock(
            return_value=EgressRouteDecision(
                rule_id=5,
                strategy=EgressStrategy.FIXED,
                candidates=(9,),
                reason="matched_rule",
            )
        ),
    )

    def _provider_response(*_args: object, **kwargs: object) -> dict[str, object]:
        body = kwargs["json_body"]
        assert isinstance(body, dict)
        assert body["api_name"] in {"daily", "daily_basic"}
        return {
            "code": 0,
            "data": {
                "fields": ["ts_code", "trade_date", "close"],
                "items": [["000001.SZ", "20261013", 12.3]],
            },
        }

    execute = Mock(side_effect=_provider_response)
    monkeypatch.setattr(egress_service, "execute_provider_request", execute)
    stats = tushare_client.TushareFullMarketCacheStats()

    with tushare_client.cache_tushare_full_market_trade_date_queries(stats):
        quote_client = tushare_client.create_tushare_pro_client(
            provider_id=3,
            deployment_region="overseas",
            dataset_key="equity.quote.snapshot",
        )
        price_client = tushare_client.create_tushare_pro_client(
            provider_id=3,
            deployment_region="overseas",
            dataset_key="equity.price.bar",
        )
        valuation_client = tushare_client.create_tushare_pro_client(
            provider_id=3,
            deployment_region="overseas",
            dataset_key="equity.valuation.fact",
        )
        quote_client.daily(trade_date="20261013")
        price_client.daily(trade_date="20261013")
        valuation_client.daily_basic(trade_date="20261013")
        valuation_client.daily_basic(trade_date="20261013")

    assert execute.call_count == 2
    assert stats.provider_queries == {"daily": 1, "daily_basic": 1}
    assert stats.cache_hits == {"daily": 1, "daily_basic": 1}


def test_operation_cache_does_not_cross_distinct_governed_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dataset-specific routes cannot share a cached full-market response."""

    settings = tushare_client.TushareRuntimeSettings(
        token="test-private-token",
        http_url="https://market.example.com/pro",
        request_mode="unified_relay",
    )
    monkeypatch.setattr(
        tushare_client,
        "resolve_tushare_runtime_settings",
        lambda **_kwargs: settings,
    )
    session = Mock()
    session.headers = {}
    monkeypatch.setattr(tushare_client, "_create_requests_session", lambda: session)

    def _route(context: EgressRequestContext) -> EgressRouteDecision:
        dataset_key = context.dataset_key
        rule_id = 5 if dataset_key == "equity.quote.snapshot" else 6
        return EgressRouteDecision(
            rule_id=rule_id,
            strategy=EgressStrategy.FIXED,
            candidates=(9,),
            reason="matched_rule",
        )

    monkeypatch.setattr(egress_service, "preview_route", _route)
    execute = Mock(
        return_value={
            "code": 0,
            "data": {
                "fields": ["ts_code", "trade_date", "close"],
                "items": [["000001.SZ", "20261013", 12.3]],
            },
        }
    )
    monkeypatch.setattr(egress_service, "execute_provider_request", execute)
    stats = tushare_client.TushareFullMarketCacheStats()

    with tushare_client.cache_tushare_full_market_trade_date_queries(stats):
        for dataset_key in ("equity.quote.snapshot", "equity.price.bar"):
            client = tushare_client.create_tushare_pro_client(
                provider_id=3,
                deployment_region="overseas",
                dataset_key=dataset_key,
            )
            client.daily(trade_date="20261013")

    assert execute.call_count == 2
    assert stats.provider_queries == {"daily": 2}
    assert stats.cache_hits == {}


def _count_envelope_client(
    monkeypatch: pytest.MonkeyPatch, mode: str, data: dict[str, object]
) -> Any:
    settings = tushare_client.TushareRuntimeSettings(
        token=f"test-token-{mode}", http_url="https://market.example.invalid/pro", request_mode=mode
    )
    monkeypatch.setattr(tushare_client, "resolve_tushare_runtime_settings", lambda **_: settings)
    sdk = Mock()
    sdk._DataApi__http_url = settings.http_url
    sdk_module = SimpleNamespace(pro_api=lambda _token: sdk)
    original_import = tushare_client.import_module
    monkeypatch.setattr(
        tushare_client,
        "import_module",
        lambda name: sdk_module if name == "tushare" else original_import(name),
    )
    session = Mock()
    session.headers = {}
    monkeypatch.setattr(tushare_client, "_create_requests_session", lambda: session)
    monkeypatch.setattr(
        egress_service,
        "preview_route",
        Mock(return_value=EgressRouteDecision(5, EgressStrategy.FIXED, (9,), "matched_rule")),
    )
    monkeypatch.setattr(
        egress_service,
        "execute_provider_request",
        Mock(return_value={"code": 0, "data": data}),
    )
    return tushare_client.create_tushare_pro_client(
        provider_id=3, deployment_region="overseas", dataset_key="tushare.stock_basic"
    )


@pytest.mark.parametrize(
    ("api_name", "dataset"),
    [("daily_basic", "equity.valuation.fact"), ("daily", "equity.price.bar")],
)
def test_exact_session_cache_separates_uncaptured_frames_and_provider_accounts(
    monkeypatch: pytest.MonkeyPatch,
    api_name: str,
    dataset: str,
) -> None:
    """Count each physical fetch and reuse only matching captured responses."""
    body = (
        b'{"code":0,"data":{"fields":["ts_code","trade_date"],"items":[["000001.SZ","20261013"]]}}'
    )
    data = {"fields": ["ts_code", "trade_date"], "items": [["000001.SZ", "20261013"]]}
    _count_envelope_client(monkeypatch, "unified_relay", data)
    ordinary = Mock(return_value={"code": 0, "data": data})
    capture = ProviderResponseCapture(
        body,
        parse_provider_response_json(body),
        sha256(body).hexdigest(),
        len(body),
        datetime(2026, 10, 13, 8, tzinfo=UTC),
        200,
        "application/json",
        ProviderResponseTransport.EGRESS,
    )
    exact = Mock(return_value=capture)
    monkeypatch.setattr(egress_service, "execute_provider_request", ordinary)
    monkeypatch.setattr(egress_service, "execute_provider_response_request", exact)
    stats = tushare_client.TushareFullMarketCacheStats()
    with tushare_client.cache_tushare_full_market_trade_date_queries(stats):
        for account, retain in ((3, False), (3, True), (3, True), (4, True)):
            client = tushare_client.create_tushare_pro_client(
                provider_id=account,
                dataset_key=dataset,
                capture_provider_responses=retain,
            )
            frame = client.query(api_name, trade_date="20261013")
            if retain:
                assert frame.response_evidence.response_capture is capture
    assert ordinary.call_count == 1 and exact.call_count == 2
    assert stats.provider_queries == {api_name: 3} and stats.cache_hits == {api_name: 1}


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
def test_suspension_rejection_records_only_the_numeric_provider_code(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, mode: str
) -> None:
    client = _count_envelope_client(monkeypatch, mode, {})
    rejected = Mock(return_value={"code": -2199, "msg": "private upstream text", "data": None})
    monkeypatch.setattr(egress_service, "execute_provider_request", rejected)

    with pytest.raises(TushareError) as caught:
        client.suspend_d(ts_code="688496.SH", start_date="20261126", end_date="20261126")

    rejected.assert_called_once()
    assert caught.value.code == "TUSHARE_PROVIDER_REJECTED"
    assert caught.value.details == {"api_name": "suspend_d", "provider_code": -2199}
    assert "suspend_d provider_code=-2199" in caplog.text
    assert "private upstream text" not in caplog.text + str(caught.value)
    assert "test-token-" not in caplog.text


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
@pytest.mark.parametrize("include_count", [False, True])
def test_stock_basic_accepts_exact_count_and_legacy_no_count(
    monkeypatch: pytest.MonkeyPatch, mode: str, include_count: bool
) -> None:
    data: dict[str, object] = {"fields": ["ts_code", "name"], "items": [["600000.SH", "Ping An"]]}
    if include_count:
        data["count"] = 1
    result = _count_envelope_client(monkeypatch, mode, data).stock_basic(
        exchange="SSE", list_status="L"
    )
    assert result.iloc[0]["ts_code"] == "600000.SH"


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
def test_stock_basic_accepts_zero_count_only_with_explicit_complete_marker(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    data: dict[str, object] = {
        "fields": ["ts_code", "name"],
        "items": [["600000.SH", "Ping An"]],
        "count": 0,
        "has_more": False,
    }
    with TestCase().assertLogs(tushare_client.__name__, level="WARNING") as captured:
        result = _count_envelope_client(monkeypatch, mode, data).stock_basic(
            exchange="SSE", list_status="L"
        )
    assert result.iloc[0]["ts_code"] == "600000.SH"
    assert data["count"] == 0
    output = "\n".join(captured.output)
    assert output.count("TUSHARE_COUNT_UNSPECIFIED returned_rows=1") == 1
    assert "Ping An" not in output
    assert "test-token" not in output


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
@pytest.mark.parametrize(("include_has_more", "has_more"), [(False, False), (True, True)])
def test_stock_basic_rejects_zero_count_without_explicit_complete_marker(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    include_has_more: bool,
    has_more: bool,
) -> None:
    data: dict[str, object] = {
        "fields": ["ts_code"],
        "items": [["600000.SH"]],
        "count": 0,
    }
    if include_has_more:
        data["has_more"] = has_more
    with pytest.raises(TushareError) as caught:
        _count_envelope_client(monkeypatch, mode, data).stock_basic(exchange="SSE", list_status="L")
    assert caught.value.code == "MODEL_MARKET_INCOMPLETE_RESULT"


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
@pytest.mark.parametrize("count", [True, False, 1.0, "1", None, -1])
def test_stock_basic_rejects_invalid_count_types_and_negative(
    monkeypatch: pytest.MonkeyPatch, mode: str, count: object
) -> None:
    with pytest.raises(TushareError) as caught:
        _count_envelope_client(
            monkeypatch,
            mode,
            {"fields": ["ts_code"], "items": [["600000.SH"]], "count": count},
        ).stock_basic(exchange="SSE", list_status="L")
    assert caught.value.code == "TUSHARE_INVALID_PAYLOAD"


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
def test_stock_basic_rejects_count_mismatch_and_has_more(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    with pytest.raises(TushareError) as mismatch:
        _count_envelope_client(
            monkeypatch,
            mode,
            {"fields": ["ts_code"], "items": [["600000.SH"]], "count": 2},
        ).stock_basic(exchange="SSE", list_status="L")
    assert mismatch.value.code == "MODEL_MARKET_INCOMPLETE_RESULT"
    with pytest.raises(TushareError) as partial:
        _count_envelope_client(
            monkeypatch,
            mode,
            {"fields": ["ts_code"], "items": [["600000.SH"]], "count": 1, "has_more": True},
        ).stock_basic(exchange="SSE", list_status="L")
    assert partial.value.code == "MODEL_MARKET_INCOMPLETE_RESULT"


@pytest.mark.parametrize("mode", ["sdk_path", "rest_path", "unified_relay"])
def test_stock_basic_still_rejects_unknown_envelope_keys(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    with pytest.raises(TushareError) as caught:
        _count_envelope_client(
            monkeypatch,
            mode,
            {"fields": ["ts_code"], "items": [["600000.SH"]], "count": 1, "extra": 1},
        ).stock_basic(exchange="SSE", list_status="L")
    assert caught.value.code == "TUSHARE_INVALID_PAYLOAD"
