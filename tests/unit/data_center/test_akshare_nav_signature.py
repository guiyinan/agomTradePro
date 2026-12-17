"""AKShare NAV selects the installed callable signature before its only call."""

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from apps.data_center.domain.entities import ProviderConfig
from apps.data_center.infrastructure import _provider_adapter_akshare
from apps.data_center.infrastructure._provider_adapter_akshare import (
    AkshareUnifiedProviderAdapter,
)
from core.exceptions import DataFetchError


def _adapter() -> AkshareUnifiedProviderAdapter:
    return AkshareUnifiedProviderAdapter(
        ProviderConfig(
            id=1,
            name="AKShare Fixture",
            source_type="akshare",
            is_active=True,
            priority=1,
            api_key="",
            api_secret="",
            http_url="",
            api_endpoint="",
            extra_config={},
            description="",
        )
    )


@pytest.mark.parametrize("parameter", ["symbol", "fund"])
def test_nav_selects_supported_keyword_before_one_call(monkeypatch, parameter: str) -> None:
    calls: list[tuple[str, str]] = []
    frame = pd.DataFrame([{"净值日期": date(2024, 1, 2), "单位净值": 1.25}])

    def by_symbol(symbol: str, indicator: str) -> pd.DataFrame:
        calls.append((symbol, indicator))
        return frame

    def by_fund(fund: str, indicator: str) -> pd.DataFrame:
        calls.append((fund, indicator))
        return frame

    source = SimpleNamespace(fund_open_fund_info_em=by_symbol if parameter == "symbol" else by_fund)
    monkeypatch.setattr(_provider_adapter_akshare, "get_akshare_module", lambda: source)
    facts = _adapter().fetch_fund_nav("510300.SH", date(2024, 1, 1), date(2024, 1, 3))
    assert calls == [("510300", "单位净值走势")]
    assert len(facts) == 1 and facts[0].nav == 1.25 and facts[0].available_at is None


def test_nav_does_not_retry_type_error(monkeypatch) -> None:
    calls: list[str] = []

    def failing(symbol: str, indicator: str) -> pd.DataFrame:
        calls.append(symbol)
        raise TypeError("provider failure")

    source = SimpleNamespace(fund_open_fund_info_em=failing)
    monkeypatch.setattr(_provider_adapter_akshare, "get_akshare_module", lambda: source)
    with pytest.raises(TypeError, match="provider failure"):
        _adapter().fetch_fund_nav("510300.SH", date(2024, 1, 1), date(2024, 1, 3))
    assert calls == ["510300"]


def test_nav_rejects_unknown_signature_without_call(monkeypatch, caplog) -> None:
    def unsupported(other: str) -> pd.DataFrame:
        raise AssertionError("must not call")

    source = SimpleNamespace(fund_open_fund_info_em=unsupported)
    monkeypatch.setattr(_provider_adapter_akshare, "get_akshare_module", lambda: source)
    with pytest.raises(DataFetchError):
        _adapter().fetch_fund_nav("510300.SH", date(2024, 1, 1), date(2024, 1, 3))
    assert "signature is unsupported" in caplog.text


def test_nav_missing_endpoint_keeps_empty_result(monkeypatch) -> None:
    monkeypatch.setattr(_provider_adapter_akshare, "get_akshare_module", SimpleNamespace)
    assert _adapter().fetch_fund_nav("510300.SH", date(2024, 1, 1), date(2024, 1, 3)) == []
