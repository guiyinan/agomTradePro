from __future__ import annotations

import threading
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from apps.alpha.infrastructure.qlib_builder import (
    TushareQlibBuilder,
    inspect_latest_trade_date,
    resolve_effective_trade_date,
)
from apps.config_center.infrastructure.models import AlphaUniverseConfigModel
from apps.data_center.domain.model_market_data import ModelDailyBar
from apps.data_center.infrastructure.tushare_model_market_source import TushareModelMarketSource
from core.exceptions import DataFetchError


class _MockTushareProClient:
    def index_weight(self, index_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        if index_code != "000300.SH":
            return pd.DataFrame(columns=["trade_date", "con_code"])
        return pd.DataFrame(
            [
                {"trade_date": "20260403", "con_code": "600000.SH"},
            ]
        )

    def daily(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        if ts_code != "600000.SH":
            return pd.DataFrame()
        return pd.DataFrame(
            [
                {
                    "ts_code": ts_code,
                    "trade_date": "20260331",
                    "open": 10.00,
                    "high": 10.20,
                    "low": 9.90,
                    "close": 10.10,
                    "vol": 1200.0,
                    "pct_chg": 1.0,
                },
                {
                    "ts_code": ts_code,
                    "trade_date": "20260401",
                    "open": 10.10,
                    "high": 10.30,
                    "low": 10.00,
                    "close": 10.20,
                    "vol": 1300.0,
                    "pct_chg": 0.99,
                },
                {
                    "ts_code": ts_code,
                    "trade_date": "20260403",
                    "open": 10.15,
                    "high": 10.25,
                    "low": 10.05,
                    "close": 10.18,
                    "vol": 1400.0,
                    "pct_chg": -0.20,
                },
            ]
        )

    def adj_factor(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        if ts_code != "600000.SH":
            return pd.DataFrame()
        return pd.DataFrame(
            [
                {"ts_code": ts_code, "trade_date": "20260331", "adj_factor": 16.5},
                {"ts_code": ts_code, "trade_date": "20260401", "adj_factor": 16.5},
                {"ts_code": ts_code, "trade_date": "20260403", "adj_factor": 16.5},
            ]
        )

    def trade_cal(
        self, exchange: str, start_date: str, end_date: str, is_open: str
    ) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {"cal_date": "20260331"},
                {"cal_date": "20260401"},
                {"cal_date": "20260402"},
                {"cal_date": "20260403"},
            ]
        )

    def index_daily(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        if ts_code != "000300.SH":
            return pd.DataFrame()
        return pd.DataFrame(
            [
                {
                    "ts_code": ts_code,
                    "trade_date": "20260331",
                    "open": 4400.0,
                    "high": 4410.0,
                    "low": 4390.0,
                    "close": 4405.0,
                    "vol": 1000000.0,
                    "pct_chg": 0.20,
                },
                {
                    "ts_code": ts_code,
                    "trade_date": "20260401",
                    "open": 4410.0,
                    "high": 4420.0,
                    "low": 4400.0,
                    "close": 4415.0,
                    "vol": 1100000.0,
                    "pct_chg": 0.23,
                },
                {
                    "ts_code": ts_code,
                    "trade_date": "20260403",
                    "open": 4412.0,
                    "high": 4418.0,
                    "low": 4399.0,
                    "close": 4400.0,
                    "vol": 1200000.0,
                    "pct_chg": -0.34,
                },
            ]
        )


class _PerAssetTusharePort:
    """Expose per-asset reads without claiming the optional batch-prefetch capability."""

    def __init__(self, client: _MockTushareProClient) -> None:
        self._source = TushareModelMarketSource(client)

    def stock_history(
        self, asset_code: str, start_date: date, end_date: date
    ) -> tuple[ModelDailyBar, ...]:
        return self._source.stock_history(asset_code, start_date, end_date)

    def index_history(
        self, asset_code: str, start_date: date, end_date: date
    ) -> tuple[ModelDailyBar, ...]:
        return self._source.index_history(asset_code, start_date, end_date)

    def trade_days(self, start_date: date, end_date: date) -> tuple[date, ...]:
        return self._source.trade_days(start_date, end_date)

    def index_members(self, index_code: str, target_date: date) -> tuple[str, ...]:
        return self._source.index_members(index_code, target_date)


class _RateLimitedIndexWeightClient(_MockTushareProClient):
    def index_weight(self, index_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        raise RuntimeError("您请求速度过快")


class _CapturingIndexWeightClient(_MockTushareProClient):
    def __init__(self) -> None:
        self.index_weight_calls: list[tuple[str, str, str]] = []

    def index_weight(self, index_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        self.index_weight_calls.append((index_code, start_date, end_date))
        return pd.DataFrame(
            [
                {"trade_date": "20260101", "con_code": "600000.SH"},
            ]
        )


class _SensitiveIndexWeightErrorClient(_MockTushareProClient):
    def index_weight(self, index_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        raise RuntimeError("provider secret=do-not-log")


class _NonFiniteFactorClient(_MockTushareProClient):
    def adj_factor(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        frame = super().adj_factor(ts_code, start_date, end_date)
        frame["adj_factor"] = np.inf
        return frame


class _UntrustedDailyRowsClient(_MockTushareProClient):
    def daily(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        frame = super().daily(ts_code, start_date, end_date)
        return pd.concat(
            [
                frame,
                pd.DataFrame(
                    [
                        {
                            "ts_code": ts_code,
                            "trade_date": "20260407",
                            "open": 10.0,
                            "high": 10.2,
                            "low": 9.9,
                            "close": 10.1,
                            "vol": 100.0,
                            "pct_chg": 1.0,
                        },
                        {
                            "ts_code": "000001.SZ",
                            "trade_date": "20260403",
                            "open": 10.0,
                            "high": 10.2,
                            "low": 9.9,
                            "close": 10.1,
                            "vol": 100.0,
                            "pct_chg": 1.0,
                        },
                        {
                            "ts_code": ts_code,
                            "trade_date": "20260402",
                            "open": 10.0,
                            "high": 9.0,
                            "low": 9.9,
                            "close": 10.1,
                            "vol": 100.0,
                            "pct_chg": 1.0,
                        },
                    ]
                ),
            ],
            ignore_index=True,
        )


class _ConcurrentStockClient(_MockTushareProClient):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active_calls = 0
        self.max_active_calls = 0

    def daily(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        return self._record_call(
            pd.DataFrame(
                [
                    {
                        "ts_code": ts_code,
                        "trade_date": "20260403",
                        "open": 10.0,
                        "high": 10.2,
                        "low": 9.9,
                        "close": 10.1,
                        "vol": 100.0,
                        "pct_chg": 1.0,
                    }
                ]
            )
        )

    def adj_factor(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        return self._record_call(
            pd.DataFrame([{"ts_code": ts_code, "trade_date": "20260403", "adj_factor": 16.5}])
        )

    def _record_call(self, result: pd.DataFrame) -> pd.DataFrame:
        with self._lock:
            self._active_calls += 1
            self.max_active_calls = max(self.max_active_calls, self._active_calls)
        try:
            time.sleep(0.02)
            return result
        finally:
            with self._lock:
                self._active_calls -= 1


def test_resolve_effective_trade_date_adjusts_to_latest_available() -> None:
    effective_date, metadata = resolve_effective_trade_date(
        requested_trade_date=date(2026, 4, 6),
        latest_available_date=date(2026, 4, 3),
    )

    assert effective_date == date(2026, 4, 3)
    assert metadata["trade_date_adjusted"] is True
    assert metadata["effective_trade_date"] == "2026-04-03"


def test_resolve_effective_trade_date_allows_ten_day_holiday_gap() -> None:
    effective_date, metadata = resolve_effective_trade_date(
        requested_trade_date=date(2026, 4, 13),
        latest_available_date=date(2026, 4, 3),
    )

    assert effective_date == date(2026, 4, 3)
    assert metadata["trade_date_adjusted"] is True


def test_resolve_effective_trade_date_raises_when_gap_is_too_large() -> None:
    with pytest.raises(RuntimeError, match="2020-09-25"):
        resolve_effective_trade_date(
            requested_trade_date=date(2026, 4, 6),
            latest_available_date=date(2020, 9, 25),
        )


def _ensure_test_csi300_universe() -> None:
    """Create the typed Config Center fixture required by these builder tests."""
    AlphaUniverseConfigModel.objects.update_or_create(
        universe_id="csi300",
        defaults={
            "name": "Test CSI 300",
            "source_type": AlphaUniverseConfigModel.SOURCE_TUSHARE_INDEX,
            "stock_codes": [],
            "filters": {"index_code": "000300.SH"},
            "is_active": True,
            "description": "Qlib builder component test fixture",
        },
    )


@pytest.mark.django_db
def test_tushare_qlib_builder_writes_recent_layout(tmp_path: Path) -> None:
    _ensure_test_csi300_universe()
    provider_uri = tmp_path / "cn_data"
    builder = TushareQlibBuilder(
        str(provider_uri), data_port=TushareModelMarketSource(_MockTushareProClient())
    )

    summary = builder.build_recent_data(
        target_date=date(2026, 4, 6),
        universes=["csi300"],
        lookback_days=30,
    )

    assert summary.latest_local_date_after == date(2026, 4, 3)
    assert inspect_latest_trade_date(str(provider_uri)) == date(2026, 4, 3)
    assert summary.instrument_files_written == 2
    assert summary.feature_series_written == 14

    all_txt = provider_uri / "instruments" / "all.txt"
    csi300_txt = provider_uri / "instruments" / "csi300.txt"
    assert all_txt.exists()
    assert csi300_txt.exists()
    assert "SH600000" in all_txt.read_text(encoding="utf-8")
    assert "SH600000" in csi300_txt.read_text(encoding="utf-8")

    factor_path = provider_uri / "features" / "sh600000" / "factor.day.bin"
    close_path = provider_uri / "features" / "sh600000" / "close.day.bin"
    assert factor_path.exists()
    assert close_path.exists()

    factor_raw = np.fromfile(factor_path, dtype="<f")
    close_raw = np.fromfile(close_path, dtype="<f")
    assert int(factor_raw[0]) == 0
    assert len(factor_raw) == 5
    assert len(close_raw) == 5


@pytest.mark.django_db
def test_tushare_qlib_builder_falls_back_to_local_universe_members(tmp_path: Path) -> None:
    _ensure_test_csi300_universe()
    provider_uri = tmp_path / "cn_data"
    instrument_dir = provider_uri / "instruments"
    instrument_dir.mkdir(parents=True)
    (instrument_dir / "csi300.txt").write_text(
        "SH600000\t2005-01-01\t2026-05-06\n",
        encoding="utf-8",
    )
    builder = TushareQlibBuilder(
        str(provider_uri), data_port=TushareModelMarketSource(_RateLimitedIndexWeightClient())
    )

    summary = builder.build_recent_data(
        target_date=date(2026, 4, 6),
        universes=["csi300"],
        lookback_days=30,
    )

    assert summary.stock_count == 1
    assert summary.universe_count == 1
    assert summary.latest_local_date_after == date(2026, 4, 3)
    assert "SH600000" in (provider_uri / "instruments" / "csi300.txt").read_text(encoding="utf-8")


def test_tushare_qlib_builder_writes_explicit_stock_scope(tmp_path: Path) -> None:
    provider_uri = tmp_path / "cn_data"
    builder = TushareQlibBuilder(
        str(provider_uri), data_port=TushareModelMarketSource(_MockTushareProClient())
    )

    summary = builder.build_recent_data_for_codes(
        target_date=date(2026, 4, 6),
        stock_codes=["600000.SH"],
        universe_id="scoped_portfolios",
        lookback_days=30,
    )

    assert summary.stock_count == 1
    assert summary.universe_count == 1
    assert summary.latest_local_date_after == date(2026, 4, 3)

    scoped_txt = provider_uri / "instruments" / "scoped_portfolios.txt"
    assert scoped_txt.exists()
    assert "SH600000" in scoped_txt.read_text(encoding="utf-8")


@pytest.mark.django_db
def test_tushare_qlib_builder_resolves_custom_config_center_universe(tmp_path: Path) -> None:
    AlphaUniverseConfigModel.objects.create(
        universe_id="custom_large_cap",
        name="自定义大盘池",
        source_type=AlphaUniverseConfigModel.SOURCE_MANUAL,
        stock_codes=["600000.SH"],
        is_active=True,
    )
    provider_uri = tmp_path / "cn_data"
    builder = TushareQlibBuilder(
        str(provider_uri), data_port=TushareModelMarketSource(_MockTushareProClient())
    )

    summary = builder.build_recent_data(
        target_date=date(2026, 4, 6),
        universes=["custom_large_cap"],
        lookback_days=30,
    )

    assert summary.stock_count == 1
    assert summary.universe_count == 1
    custom_txt = provider_uri / "instruments" / "custom_large_cap.txt"
    assert custom_txt.exists()
    assert "SH600000" in custom_txt.read_text(encoding="utf-8")


@pytest.mark.django_db
def test_tushare_qlib_builder_resolves_index_mapping_from_config_center(
    tmp_path: Path,
) -> None:
    AlphaUniverseConfigModel.objects.create(
        universe_id="custom_index",
        name="自定义指数池",
        source_type=AlphaUniverseConfigModel.SOURCE_TUSHARE_INDEX,
        filters={"index_code": "000300.SH"},
        is_active=True,
    )
    client = _CapturingIndexWeightClient()
    builder = TushareQlibBuilder(
        str(tmp_path / "cn_data"), data_port=TushareModelMarketSource(client)
    )

    summary = builder.build_recent_data(
        target_date=date(2026, 4, 6),
        universes=["custom_index"],
        lookback_days=30,
    )

    assert summary.stock_count == 1
    assert client.index_weight_calls == [("000300.SH", "20251117", "20260406")]


def test_tushare_qlib_builder_rejects_invalid_explicit_scope(tmp_path: Path) -> None:
    builder = TushareQlibBuilder(
        str(tmp_path / "cn_data"),
        data_port=TushareModelMarketSource(_MockTushareProClient()),
    )

    with pytest.raises(ValueError, match="Tushare format"):
        builder.build_recent_data_for_codes(
            target_date=date(2026, 4, 6),
            stock_codes=["600000.SH", "../../secret"],
        )

    with pytest.raises(ValueError, match="Universe ID"):
        builder.build_recent_data_for_codes(
            target_date=date(2026, 4, 6),
            stock_codes=["600000.SH"],
            universe_id="../outside",
        )


def test_tushare_qlib_builder_rejects_invalid_build_window(tmp_path: Path) -> None:
    builder = TushareQlibBuilder(
        str(tmp_path / "cn_data"),
        data_port=TushareModelMarketSource(_MockTushareProClient()),
    )

    with pytest.raises(ValueError, match="1 to 3650"):
        builder.build_recent_data_for_codes(
            target_date=date(2026, 4, 6),
            stock_codes=["600000.SH"],
            lookback_days=0,
        )

    with pytest.raises(ValueError, match="1 to 3650"):
        builder.build_recent_data_for_codes(
            target_date=date(2026, 4, 6),
            stock_codes=["600000.SH"],
            lookback_days=3651,
        )

    with pytest.raises(ValueError, match="future"):
        builder.build_recent_data_for_codes(
            target_date=date.today().replace(year=date.today().year + 1),
            stock_codes=["600000.SH"],
        )


@pytest.mark.django_db
def test_tushare_qlib_builder_redacts_provider_error_detail(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _ensure_test_csi300_universe()
    provider_uri = tmp_path / "cn_data"
    instrument_dir = provider_uri / "instruments"
    instrument_dir.mkdir(parents=True)
    (instrument_dir / "csi300.txt").write_text(
        "SH600000\t2005-01-01\t2026-05-06\n",
        encoding="utf-8",
    )
    builder = TushareQlibBuilder(
        str(provider_uri),
        data_port=TushareModelMarketSource(_SensitiveIndexWeightErrorClient()),
    )

    with caplog.at_level("WARNING"):
        builder.build_recent_data(
            target_date=date(2026, 4, 6),
            universes=["csi300"],
            lookback_days=30,
        )

    assert "RuntimeError" in caplog.text
    assert "do-not-log" not in caplog.text


def test_tushare_qlib_builder_rejects_non_finite_adjustment_factors(
    tmp_path: Path,
) -> None:
    provider_uri = tmp_path / "cn_data"
    builder = TushareQlibBuilder(
        str(provider_uri),
        data_port=TushareModelMarketSource(_NonFiniteFactorClient()),
    )

    with pytest.raises(DataFetchError) as caught:
        builder.build_recent_data_for_codes(
            target_date=date(2026, 4, 6),
            stock_codes=["600000.SH"],
            lookback_days=30,
        )

    assert caught.value.code == "MODEL_MARKET_BATCH_FACTORS_MISSING"
    assert not (provider_uri / "features" / "sh600000").exists()


def test_tushare_qlib_builder_rejects_out_of_scope_and_invalid_daily_rows(
    tmp_path: Path,
) -> None:
    provider_uri = tmp_path / "cn_data"
    builder = TushareQlibBuilder(
        str(provider_uri),
        data_port=TushareModelMarketSource(_UntrustedDailyRowsClient()),
    )

    summary = builder.build_recent_data_for_codes(
        target_date=date(2026, 4, 6),
        stock_codes=["600000.SH"],
        lookback_days=30,
    )

    assert summary.effective_target_date == date(2026, 4, 3)
    close_raw = np.fromfile(
        provider_uri / "features" / "sh600000" / "close.day.bin",
        dtype="<f",
    )
    assert len(close_raw) == 5


def test_tushare_qlib_builder_rejects_invalid_retry_policy() -> None:
    with pytest.raises(ValueError, match="positive integer"):
        TushareModelMarketSource._call_with_retry(lambda: None, retries=0)

    with pytest.raises(ValueError, match="finite and non-negative"):
        TushareModelMarketSource._call_with_retry(lambda: None, delay_seconds=float("nan"))


def test_tushare_qlib_builder_fetches_stocks_with_bounded_concurrency(
    tmp_path: Path,
) -> None:
    client = _ConcurrentStockClient()
    builder = TushareQlibBuilder(
        str(tmp_path / "cn_data"),
        data_port=TushareModelMarketSource(client),
        fetch_workers=4,
    )

    stock_codes = [f"{code:06d}.SZ" for code in range(1, 13)]
    daily_frame = builder._fetch_stock_daily(
        stock_codes,
        date(2026, 4, 1),
        date(2026, 4, 3),
    )
    adj_factor_frame = builder._fetch_stock_adj_factor(
        stock_codes,
        date(2026, 4, 1),
        date(2026, 4, 3),
    )

    assert len(daily_frame) == 12
    assert len(adj_factor_frame) == 12
    assert 2 <= client.max_active_calls <= 4


@pytest.mark.parametrize("fetch_workers", [0, -1, True])
def test_tushare_qlib_builder_rejects_invalid_fetch_workers(
    tmp_path: Path,
    fetch_workers: object,
) -> None:
    with pytest.raises(ValueError, match="fetch_workers"):
        TushareQlibBuilder(
            str(tmp_path / "cn_data"),
            data_port=TushareModelMarketSource(_MockTushareProClient()),
            fetch_workers=fetch_workers,  # type: ignore[arg-type]
        )


def test_tushare_qlib_builder_does_not_retry_authorization_failures() -> None:
    calls = 0

    def reject() -> None:
        nonlocal calls
        calls += 1
        raise PermissionError("provider authorization rejected")

    with pytest.raises(PermissionError, match="authorization rejected"):
        TushareModelMarketSource._call_with_retry(
            reject,
            retries=3,
            delay_seconds=0,
        )

    assert calls == 1


def test_qlib_quota_exhaustion_stops_batch_without_retry(tmp_path: Path) -> None:
    from core.exceptions import TushareError

    class ExhaustedClient:
        calls = 0

        def daily(self, **kwargs: object) -> None:
            self.calls += 1
            raise RuntimeError("token daily limit exceeded")

    client = ExhaustedClient()
    builder = TushareQlibBuilder(
        str(tmp_path), data_port=TushareModelMarketSource(client), fetch_workers=4
    )
    with pytest.raises(TushareError, match="daily quota exhausted"):
        builder._fetch_stock_daily(
            [f"{code:06d}.SZ" for code in range(1, 101)],
            date(2026, 9, 7),
            date(2026, 9, 8),
        )
    assert client.calls <= 4


def test_data_center_index_volume_is_canonical_but_existing_qlib_units_are_preserved():
    source = TushareModelMarketSource(_MockTushareProClient())
    rows = source.index_history("000300.SH", date(2026, 3, 31), date(2026, 4, 3))
    assert rows[0].volume == 100_000_000
    frame = TushareQlibBuilder._daily_frame(rows, is_index=True)
    assert frame.iloc[0]["vol"] == 1_000_000


def test_index_fetch_failure_does_not_advance_qlib_calendar(tmp_path: Path):
    from core.exceptions import DataFetchError

    class RejectedIndex(TushareModelMarketSource):
        def index_history(self, *args):
            raise DataFetchError("index source blocked", code="MODEL_MARKET_STALE")

    provider_uri = tmp_path / "cn_data"
    builder = TushareQlibBuilder(
        str(provider_uri), data_port=RejectedIndex(_MockTushareProClient())
    )
    with pytest.raises(DataFetchError):
        builder._build_recent_data_for_members(
            target_date=date(2026, 4, 3),
            universe_members={"test": ["600000.SH"]},
            lookback_days=30,
            index_codes=["000300.SH"],
        )
    assert inspect_latest_trade_date(str(provider_uri)) is None
    assert not (provider_uri / "features").exists()


def test_verified_suspension_excludes_current_instrument_without_fabricated_bars(tmp_path: Path):
    class Port(_PerAssetTusharePort):
        def stock_history(self, asset_code, start_date, end_date):
            if asset_code == "600001.SH":
                raise DataFetchError(
                    "suspended",
                    code="MODEL_MARKET_SUSPENDED",
                    details={
                        "asset_code": asset_code,
                        "last_observed_date": "2026-04-01",
                        "suspended_through": "2026-04-03",
                    },
                )
            return super().stock_history(asset_code, start_date, end_date)

    builder = TushareQlibBuilder(str(tmp_path), data_port=Port(_MockTushareProClient()))
    builder._ensure_layout()
    for market in ("test", "all"):
        builder._write_instrument_ranges(market, {"SH600001": (date(2025, 1, 1), date(2026, 4, 3))})
    summary = builder._build_recent_data_for_members(
        target_date=date(2026, 4, 3),
        universe_members={"test": ["600000.SH", "600001.SH"]},
        lookback_days=90,
        index_codes=(),
    )
    assert summary.stock_count == 1
    assert summary.suspended_codes == ("600001.SH",)
    assert "600001.SH" in summary.warning_messages[0]
    assert summary.latest_local_date_after == date(2026, 4, 3)
    assert not (tmp_path / "features" / "sh600001").exists()
    for market in ("test", "all"):
        assert builder._read_instrument_ranges(market)["SH600001"][1] == date(2026, 4, 1)


def test_partial_suspension_does_not_hide_unverified_missing_qlib_member(tmp_path: Path):
    class Port(_PerAssetTusharePort):
        def stock_history(self, asset_code, start_date, end_date):
            if asset_code == "600000.SH":
                return ()
            raise _suspension_for_qlib_builder(asset_code)

    builder = TushareQlibBuilder(str(tmp_path), data_port=Port(_MockTushareProClient()))
    with pytest.raises(DataFetchError) as caught:
        builder._build_recent_data_for_members(
            target_date=date(2026, 4, 3),
            universe_members={"test": ["600000.SH", "600001.SH"]},
            lookback_days=90,
            index_codes=(),
        )

    assert caught.value.code == "MODEL_MARKET_SCOPE_INCOMPLETE"
    assert caught.value.details["missing_asset_codes"] == ["600000.SH"]
    assert caught.value.details["suspended_asset_codes"] == ["600001.SH"]
    assert inspect_latest_trade_date(str(tmp_path)) is None


def test_all_qlib_members_require_verified_suspension_before_suspended_outcome(
    tmp_path: Path,
):
    class Port(_PerAssetTusharePort):
        def stock_history(self, asset_code, _start_date, _end_date):
            raise _suspension_for_qlib_builder(asset_code)

    builder = TushareQlibBuilder(str(tmp_path), data_port=Port(_MockTushareProClient()))
    with pytest.raises(DataFetchError) as caught:
        builder._build_recent_data_for_members(
            target_date=date(2026, 4, 3),
            universe_members={"test": ["600000.SH", "600001.SH"]},
            lookback_days=90,
            index_codes=(),
        )

    assert caught.value.code == "MODEL_MARKET_SUSPENDED"
    assert caught.value.details["suspended_asset_codes"] == ["600000.SH", "600001.SH"]
    assert inspect_latest_trade_date(str(tmp_path)) is None


def _suspension_for_qlib_builder(asset_code: str) -> DataFetchError:
    return DataFetchError(
        "suspended",
        code="MODEL_MARKET_SUSPENDED",
        details={
            "asset_code": asset_code,
            "last_observed_date": "2026-04-01",
            "suspended_through": "2026-04-03",
        },
    )


def test_unverified_stale_stock_still_blocks_whole_build(tmp_path: Path):
    from core.exceptions import DataFetchError

    class Port(TushareModelMarketSource):
        def stock_history(self, *args):
            raise DataFetchError("stale", code="MODEL_MARKET_STALE")

    builder = TushareQlibBuilder(str(tmp_path), data_port=Port(_MockTushareProClient()))
    with pytest.raises(DataFetchError) as caught:
        builder.build_recent_data_for_codes(target_date=date(2026, 4, 3), stock_codes=["600000.SH"])
    assert caught.value.code == "MODEL_MARKET_STALE"
    assert inspect_latest_trade_date(str(tmp_path)) is None


@pytest.mark.parametrize("reverse_order", [False, True])
def test_repeated_qlib_refresh_does_not_compound_corporate_actions(
    tmp_path: Path, reverse_order: bool
) -> None:
    class CorporateActionClient(_MockTushareProClient):
        def adj_factor(self, ts_code, start_date, end_date):
            frame = super().adj_factor(ts_code, start_date, end_date)
            frame["adj_factor"] = [16.5345, 17.9832, 50.3901]
            return frame

    class ReverseHistory(_PerAssetTusharePort):
        def stock_history(
            self, asset_code: str, start_date: date, end_date: date
        ) -> tuple[ModelDailyBar, ...]:
            return super().stock_history(asset_code, start_date, end_date)[::-1]

    client = CorporateActionClient()
    builder = TushareQlibBuilder(
        str(tmp_path),
        data_port=ReverseHistory(client) if reverse_order else TushareModelMarketSource(client),
    )
    builder.build_recent_data_for_codes(target_date=date(2026, 4, 3), stock_codes=["600000.SH"])
    original = {path: path.read_bytes() for path in (tmp_path / "features").rglob("*.bin")}
    for _ in range(3):
        builder.build_recent_data_for_codes(target_date=date(2026, 4, 3), stock_codes=["600000.SH"])
        assert {path: path.read_bytes() for path in original} == original


def test_corrupt_qlib_factors_block_before_calendar_advances(tmp_path: Path):
    from core.exceptions import DataFetchError

    builder = TushareQlibBuilder(
        str(tmp_path), data_port=TushareModelMarketSource(_MockTushareProClient())
    )
    builder._ensure_layout()
    builder._upsert_calendar([date(2026, 3, 31)])
    feature_dir = tmp_path / "features" / "sh600000"
    feature_dir.mkdir()
    np.array([0, float("inf")], dtype="<f").tofile(feature_dir / "factor.day.bin")
    with pytest.raises(DataFetchError) as caught:
        builder.build_recent_data_for_codes(target_date=date(2026, 4, 3), stock_codes=["600000.SH"])
    assert caught.value.code == "MODEL_MARKET_LOCAL_FEATURE_INVALID"
    assert inspect_latest_trade_date(str(tmp_path)) == date(2026, 3, 31)


def _qlib_snapshot(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize(
    ("feature", "damage"),
    [
        ("factor", "fractional"),
        ("factor", "negative"),
        ("factor", "all_missing"),
        ("open", "nan"),
        ("volume", "partial"),
        ("change", "empty"),
        ("close", "header_only"),
        ("high", "overrun"),
    ],
)
def test_qlib_fallback_rejects_misaligned_features_before_writes(
    tmp_path: Path, feature: str, damage: str
) -> None:
    """Falling back to a wider fetch must not merge corrupt offsets into the new window."""
    builder = TushareQlibBuilder(
        str(tmp_path), data_port=TushareModelMarketSource(_MockTushareProClient())
    )
    codes = ["600000.SH"]
    builder.build_recent_data_for_codes(target_date=date(2026, 4, 1), stock_codes=codes)
    path = tmp_path / "features" / "sh600000" / f"{feature}.day.bin"
    raw = path.read_bytes()
    corrupt = {
        "fractional": np.array([0.5], dtype="<f").tobytes() + raw[4:],
        "negative": np.array([-1], dtype="<f").tobytes() + raw[4:],
        "nan": np.array([np.nan], dtype="<f").tobytes() + raw[4:],
        "all_missing": np.array([0, np.nan, np.nan], dtype="<f").tobytes(),
        "partial": raw + b"X",
        "empty": b"",
        "header_only": raw[:4],
        "overrun": raw + raw[-4:],
    }
    path.write_bytes(corrupt[damage])
    before = _qlib_snapshot(tmp_path)
    with pytest.raises(DataFetchError) as caught:
        builder.build_recent_data_for_codes(
            target_date=date(2026, 4, 3), stock_codes=codes, incremental=True
        )
    assert caught.value.code == "MODEL_MARKET_LOCAL_FEATURE_INVALID"
    assert _qlib_snapshot(tmp_path) == before


@pytest.mark.parametrize("incremental", [False, True])
@pytest.mark.parametrize(
    "prior_sessions",
    [[date(2026, 3, 31), date(2026, 4, 2)], [date(2026, 4, 1), date(2026, 4, 2)], []],
    ids=["insert", "prepend", "lost_calendar"],
)
def test_qlib_refresh_cannot_shift_dates_of_another_pool(
    tmp_path: Path, incremental: bool, prior_sessions: list[date]
) -> None:
    """A different pool's binaries share this calendar even without a usable scope proof."""
    from apps.alpha.infrastructure.qlib_runtime_lock import qlib_runtime_lock

    builder = TushareQlibBuilder(
        str(tmp_path), data_port=TushareModelMarketSource(_MockTushareProClient())
    )
    with qlib_runtime_lock(tmp_path):
        builder._ensure_layout()
        builder._upsert_calendar(prior_sessions)
        other = tmp_path / "features" / "sz000001"
        other.mkdir()
        np.array([1, 11.0], dtype="<f").tofile(other / "close.day.bin")
    before = _qlib_snapshot(tmp_path)
    with pytest.raises(DataFetchError) as caught:
        builder.build_recent_data_for_codes(
            target_date=date(2026, 4, 3), stock_codes=["600000.SH"], incremental=incremental
        )
    assert caught.value.code == "MODEL_MARKET_CALENDAR_UNAVAILABLE"
    assert _qlib_snapshot(tmp_path) == before


def test_qlib_full_refresh_requires_matching_factor_before_calendar_write(tmp_path: Path) -> None:
    """An unpaired historical scale must fail before extending the shared calendar."""

    class NoOverlap(_MockTushareProClient):
        def daily(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
            frame = super().daily(ts_code, start_date, end_date)
            if end_date == "20260403":
                return frame.loc[frame["trade_date"] == end_date]
            return frame

    builder = TushareQlibBuilder(str(tmp_path), data_port=TushareModelMarketSource(NoOverlap()))
    codes = ["600000.SH"]
    builder.build_recent_data_for_codes(target_date=date(2026, 4, 1), stock_codes=codes)
    before = _qlib_snapshot(tmp_path)
    with pytest.raises(DataFetchError) as caught:
        builder.build_recent_data_for_codes(target_date=date(2026, 4, 3), stock_codes=codes)
    assert caught.value.code == "MODEL_MARKET_LOCAL_FEATURE_INVALID"
    assert _qlib_snapshot(tmp_path) == before


def test_qlib_rejects_corrupt_index_before_writing_stock_features(tmp_path: Path) -> None:
    builder = TushareQlibBuilder(
        str(tmp_path), data_port=TushareModelMarketSource(_MockTushareProClient())
    )

    def refresh(target: date) -> None:
        builder._build_recent_data_for_members(
            target_date=target,
            universe_members={"test": ["600000.SH"]},
            lookback_days=30,
            index_codes=["000300.SH"],
        )

    refresh(date(2026, 4, 1))
    index_close = tmp_path / "features" / "sh000300" / "close.day.bin"
    index_close.write_bytes(index_close.read_bytes()[:-1])
    before = _qlib_snapshot(tmp_path)
    with pytest.raises(DataFetchError) as caught:
        refresh(date(2026, 4, 3))
    assert caught.value.code == "MODEL_MARKET_LOCAL_FEATURE_INVALID"
    assert _qlib_snapshot(tmp_path) == before


@pytest.mark.parametrize("gap", ["stock", "index"])
def test_qlib_full_refresh_rejects_missing_observation_day(tmp_path: Path, gap: str) -> None:
    class CalendarGap(_MockTushareProClient):
        def trade_cal(
            self, exchange: str, start_date: str, end_date: str, is_open: str
        ) -> pd.DataFrame:
            frame = super().trade_cal(exchange, start_date, end_date, is_open)
            missing = "20260401" if gap == "stock" else "20260402"
            return frame.loc[frame["cal_date"] != missing]

        def index_daily(self, ts_code: str, start_date: str, end_date: str) -> pd.DataFrame:
            frame = super().index_daily(ts_code, start_date, end_date)
            frame.loc[frame["trade_date"] == "20260401", "trade_date"] = "20260402"
            return frame

    builder = TushareQlibBuilder(str(tmp_path), data_port=TushareModelMarketSource(CalendarGap()))
    with pytest.raises(DataFetchError) as caught:
        builder._build_recent_data_for_members(
            target_date=date(2026, 4, 3),
            universe_members={"test": ["600000.SH"]},
            lookback_days=30,
            index_codes=["000300.SH"],
        )
    assert caught.value.code == "MODEL_MARKET_CALENDAR_UNAVAILABLE"
    assert not (tmp_path / "calendars" / "day.txt").exists()
    assert not (tmp_path / "build_evidence").exists()
    assert not (tmp_path / "features").exists()


def test_qlib_fallback_can_restore_a_missing_feature_on_an_unchanged_prefix(
    tmp_path: Path,
) -> None:
    builder = TushareQlibBuilder(
        str(tmp_path), data_port=TushareModelMarketSource(_MockTushareProClient())
    )
    codes = ["600000.SH"]
    builder.build_recent_data_for_codes(target_date=date(2026, 4, 1), stock_codes=codes)
    volume = tmp_path / "features" / "sh600000" / "volume.day.bin"
    volume.unlink()
    builder.build_recent_data_for_codes(
        target_date=date(2026, 4, 3), stock_codes=codes, incremental=True
    )
    assert inspect_latest_trade_date(str(tmp_path)) == date(2026, 4, 3)
    values = np.fromfile(volume, dtype="<f")
    np.testing.assert_allclose(values, [0, 120000, 130000, np.nan, 140000])


def test_qlib_feature_float32_overflow_is_rejected():
    from core.exceptions import DataFetchError

    frame = pd.DataFrame({"calendar_idx": [0], "scale": [1e38], "close": [100.0]})
    with pytest.raises(DataFetchError) as caught:
        TushareQlibBuilder._build_feature_array(frame, "close", scale_column="scale")
    assert caught.value.code == "MODEL_MARKET_LOCAL_FEATURE_INVALID"


@pytest.mark.parametrize(
    "invalid", ["", "missing", "broken", "other_scope", "expired", "suspended"]
)
def test_incremental_qlib_refresh_requires_a_completed_feature_overlap(
    tmp_path: Path, invalid: str
) -> None:
    """Only a proven prior scope with all features can narrow scheduled history."""
    from apps.alpha.infrastructure.qlib_scope_evidence import write_scope_evidence

    prior = date(2026, 4, 3)
    target = date(2026, 4, 6)
    stock = "600000.SH"
    codes = [stock]
    windows = []

    class RecordWindow(TushareModelMarketSource):
        def prepare_stock_history(self, asset_codes, start_date, end_date):
            windows.append((asset_codes, start_date, end_date))
            raise DataFetchError("stop at provider", code="MODEL_MARKET_UNAVAILABLE")

    builder = TushareQlibBuilder(str(tmp_path), data_port=RecordWindow(_MockTushareProClient()))
    builder._ensure_layout()
    first = date(2025, 2, 28)
    builder._upsert_calendar([first, date(2026, 4, 2), prior])
    builder._write_instrument_ranges("all", {"SH600000": (first, prior)})
    write_scope_evidence(
        tmp_path,
        prior,
        ["000001.SZ"] if invalid == "other_scope" else codes,
        {stock: date(2026, 4, 2)} if invalid == "suspended" else {},
    )
    folder = tmp_path / "features" / "sh600000"
    folder.mkdir()
    for feature in ("open", "close", "high", "low", "factor", "volume", "change"):
        if invalid == "missing" and feature == "volume":
            continue
        tail = float("nan") if invalid == "broken" and feature == "close" else 1.0
        values = [0, 1, 1] if invalid == "expired" and feature == "factor" else [0, 1, 1, tail]
        np.array(values, dtype="<f").tofile(folder / f"{feature}.day.bin")
    for incremental in (True, False):
        with pytest.raises(DataFetchError, match="stop at provider"):
            builder.build_recent_data_for_codes(
                target_date=target, stock_codes=codes, lookback_days=120, incremental=incremental
            )
    full = date(2025, 12, 7)
    assert windows == [((stock,), full if invalid else prior, target), ((stock,), full, target)]


@pytest.mark.parametrize(
    ("gap", "error_code"),
    [
        ("anchor", "MODEL_MARKET_SCOPE_INCOMPLETE"),
        ("calendar", "MODEL_MARKET_CALENDAR_UNAVAILABLE"),
        ("", None),
    ],
)
def test_incremental_qlib_refresh_checks_anchor_and_calendar_before_writes(
    tmp_path: Path, gap: str, error_code: str | None
) -> None:
    """Do not advance existing features or the calendar after a partial incremental read."""
    prior = date(2026, 4, 1)
    target = date(2026, 4, 3)
    codes = ["600000.SH"]

    class IncrementalClient(_MockTushareProClient):
        def daily(self, ts_code, start_date, end_date):
            frame = super().daily(ts_code, start_date, end_date)
            if end_date == "20260403":
                assert start_date == "20260401"
                if gap == "anchor":
                    return frame.loc[frame["trade_date"] == end_date]
            return frame

        def adj_factor(self, ts_code, start_date, end_date):
            frame = super().adj_factor(ts_code, start_date, end_date)
            frame.loc[frame["trade_date"] == "20260403", "adj_factor"] = 33.0
            return frame

        def trade_cal(self, exchange, start_date, end_date, is_open):
            frame = super().trade_cal(exchange, start_date, end_date, is_open)
            if gap == "calendar":
                return frame.loc[frame["cal_date"] != "20260403"]
            return frame

    builder = TushareQlibBuilder(
        str(tmp_path), data_port=TushareModelMarketSource(IncrementalClient())
    )
    builder.build_recent_data_for_codes(target_date=prior, stock_codes=codes)

    if error_code:
        before = _qlib_snapshot(tmp_path)
        with pytest.raises(DataFetchError) as caught:
            builder.build_recent_data_for_codes(
                target_date=target, stock_codes=codes, incremental=True
            )
        assert caught.value.code == error_code
        assert _qlib_snapshot(tmp_path) == before
        return

    builder.build_recent_data_for_codes(target_date=target, stock_codes=codes, incremental=True)
    assert inspect_latest_trade_date(str(tmp_path)) == target
    folder = tmp_path / "features" / "sh600000"
    assert np.fromfile(folder / "factor.day.bin", dtype="<f")[-1] == 2.0
    assert np.fromfile(folder / "close.day.bin", dtype="<f")[-1] == pytest.approx(20.36)
    assert np.fromfile(folder / "volume.day.bin", dtype="<f")[-1] == pytest.approx(70000)


class _SharedCalendarPort(_PerAssetTusharePort):
    """Two portfolios share one symbol, with an optional previous-day suspension."""

    old = date(2026, 3, 31)
    first = date(2026, 4, 1)
    prior = date(2026, 4, 2)
    target = date(2026, 4, 3)
    codes = ("600000.SH", "600001.SH")

    def __init__(self, suspended: bool) -> None:
        super().__init__(_MockTushareProClient())
        self.suspended = suspended
        self.gap = ""
        self.windows: list[tuple[tuple[str, ...], date, date]] = []

    def prepare_stock_history(self, asset_codes, start_date, end_date):
        self.windows.append((asset_codes, start_date, end_date))
        if self.gap == "stop":
            raise DataFetchError("stop at provider", code="MODEL_MARKET_UNAVAILABLE")

    def trade_days(self, start_date, end_date):
        return tuple(
            day
            for day in (self.old, self.first, self.prior, self.target)
            if start_date <= day <= end_date and not (self.gap == "calendar" and day == self.prior)
        )

    def stock_history(self, asset_code, start_date, end_date):
        account_only = asset_code == self.codes[1]
        if self.suspended and account_only and end_date == self.prior:
            raise DataFetchError(
                "suspended",
                code="MODEL_MARKET_SUSPENDED",
                details={
                    "asset_code": asset_code,
                    "last_observed_date": self.first.isoformat(),
                    "suspended_through": self.prior.isoformat(),
                },
            )
        rows = []
        for day in (self.old, self.first, self.prior, self.target):
            if not start_date <= day <= end_date:
                continue
            if account_only and self.suspended and day == self.prior and self.gap != "conflict":
                continue
            if account_only and self.gap == "target" and day == self.target:
                continue
            if not account_only and self.gap == "anchor" and day == self.prior:
                continue
            factor = 2.0 if day == self.target else 1.0
            if account_only and self.gap == "factor" and day == self.first:
                factor = float("nan")
            if not account_only and self.gap == "ratio" and day == self.target:
                factor = 3.0
            rows.append(ModelDailyBar(asset_code, day, 10, 11, 9, 10, 100, 0, factor, "tushare"))
        return tuple(rows)

    def seed(self, path: Path, *, advanced: bool = True) -> TushareQlibBuilder:
        builder = TushareQlibBuilder(str(path), data_port=self)
        for day in (self.first, self.prior):
            builder.build_recent_data_for_codes(target_date=day, stock_codes=self.codes)
        if advanced:
            builder.build_recent_data_for_codes(
                target_date=self.target, stock_codes=self.codes[:1], universe_id="general"
            )
        return builder


@pytest.mark.parametrize(("advanced", "suspended"), [(True, False), (True, True), (False, True)])
def test_incremental_account_uses_proven_member_overlaps(
    tmp_path: Path, advanced: bool, suspended: bool
) -> None:
    port = _SharedCalendarPort(suspended)
    builder = port.seed(tmp_path, advanced=advanced)
    result = builder.build_recent_data_for_codes(
        target_date=port.target, stock_codes=port.codes, incremental=True
    )
    assert port.windows[-1] == (port.codes, port.first if suspended else port.prior, port.target)
    assert result.calendar_days_written == (0 if advanced else 1)
    assert result.stock_count == 2
    for symbol in ("sh600000", "sh600001"):
        folder = tmp_path / "features" / symbol
        factors = np.fromfile(folder / "factor.day.bin", dtype="<f")
        assert factors[-1] == 2.0
        assert np.isnan(factors[-2]) == (suspended and symbol == "sh600001")
        assert np.fromfile(folder / "close.day.bin", dtype="<f")[-1] == 20.0


@pytest.mark.parametrize("gap", ["anchor", "factor", "ratio", "target", "calendar", "conflict"])
def test_incremental_account_rejects_an_unproven_overlap_before_writes(
    tmp_path: Path, gap: str
) -> None:
    port = _SharedCalendarPort(suspended=True)
    builder = port.seed(tmp_path)
    port.gap = gap
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    with pytest.raises(DataFetchError) as caught:
        builder.build_recent_data_for_codes(
            target_date=port.target, stock_codes=port.codes, incremental=True
        )
    assert caught.value.code == (
        "MODEL_MARKET_CALENDAR_UNAVAILABLE"
        if gap == "calendar"
        else "MODEL_MARKET_SCOPE_INCOMPLETE"
    )
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("gap", ["prior", "today", "tail", "member"])
def test_incremental_account_requires_completed_proofs_and_matching_feature_tails(
    tmp_path: Path, gap: str
) -> None:
    port = _SharedCalendarPort(suspended=False)
    builder = port.seed(tmp_path)
    port.gap = "stop"
    codes = port.codes
    if gap in {"prior", "today"}:
        day = port.prior if gap == "prior" else port.target
        (tmp_path / "build_evidence" / f"{day.isoformat()}.json").unlink()
    elif gap == "tail":
        path = tmp_path / "features" / "sh600000" / "close.day.bin"
        path.write_bytes(path.read_bytes()[:-4])
    else:
        codes = (*codes, "600002.SH")
    with pytest.raises(DataFetchError, match="stop at provider"):
        builder.build_recent_data_for_codes(
            target_date=port.target, stock_codes=codes, incremental=True
        )
    assert port.windows[-1] == (codes, port.target - timedelta(days=120), port.target)


class _AuditedSuspensionPort(_SharedCalendarPort):
    def prepared_suspended_history(self, asset_code, start_date, end_date):
        assert (asset_code, end_date) == (self.codes[1], self.prior)
        rows = self.stock_history(asset_code, start_date, self.first)
        return rows[:-1] if self.gap == "short" else rows


@pytest.mark.parametrize("existing", [False, True])
def test_suspended_history_stops_at_actual_last_observation_and_resumes_incrementally(
    tmp_path: Path, existing: bool
) -> None:
    port = _AuditedSuspensionPort(suspended=True)
    builder = TushareQlibBuilder(str(tmp_path), data_port=port)
    if existing:
        builder.build_recent_data_for_codes(target_date=port.old, stock_codes=port.codes)
    summary = builder.build_recent_data_for_codes(target_date=port.prior, stock_codes=port.codes)
    assert summary.suspended_codes == (port.codes[1],)
    assert summary.stock_count == 1
    assert summary.feature_series_written == 14
    for market in ("all", "scoped_portfolios"):
        assert builder._read_instrument_ranges(market)["SH600001"] == (port.old, port.first)
    folder = tmp_path / "features" / "sh600001"
    assert len(list(folder.glob("*.day.bin"))) == 7
    for path in folder.glob("*.day.bin"):
        assert np.fromfile(path, dtype="<f").size == 3
    resumed = builder.build_recent_data_for_codes(
        target_date=port.target, stock_codes=port.codes, incremental=True
    )
    assert port.windows[-1] == (port.codes, port.first, port.target)
    assert resumed.stock_count == 2
    assert resumed.suspended_codes == ()
    close = np.fromfile(folder / "close.day.bin", dtype="<f")
    assert np.isnan(close[-2])
    assert close[-1] == 20.0


def test_suspended_history_cannot_claim_a_later_last_observation(tmp_path: Path) -> None:
    port = _AuditedSuspensionPort(suspended=True)
    port.gap = "short"
    builder = TushareQlibBuilder(str(tmp_path), data_port=port)
    with pytest.raises(DataFetchError) as caught:
        builder.build_recent_data_for_codes(target_date=port.prior, stock_codes=port.codes)
    assert caught.value.code == "MODEL_MARKET_SCOPE_INCOMPLETE"
    assert inspect_latest_trade_date(str(tmp_path)) is None
    assert not (tmp_path / "features").exists()


def test_continued_suspension_keeps_the_original_observation_as_incremental_anchor(
    tmp_path: Path,
) -> None:
    class ContinuedHalt(_AuditedSuspensionPort):
        def stock_history(self, asset_code, start_date, end_date):
            if asset_code == self.codes[1] and end_date == self.target:
                raise _suspension_for_qlib_builder(asset_code)
            return super().stock_history(asset_code, start_date, end_date)

        def prepared_suspended_history(self, asset_code, start_date, end_date):
            return self.stock_history(asset_code, start_date, self.first)

    port = ContinuedHalt(suspended=True)
    builder = TushareQlibBuilder(str(tmp_path), data_port=port)
    builder.build_recent_data_for_codes(target_date=port.prior, stock_codes=port.codes)
    folder = tmp_path / "features" / "sh600001"
    before = {path: path.read_bytes() for path in folder.glob("*.day.bin")}
    result = builder.build_recent_data_for_codes(
        target_date=port.target, stock_codes=port.codes, incremental=True
    )
    assert port.windows[-1] == (port.codes, port.first, port.target)
    assert result.stock_count == 1 and result.suspended_codes == (port.codes[1],)
    assert builder._read_instrument_ranges("all")["SH600001"] == (port.old, port.first)
    assert len(before) == 7 and {path: path.read_bytes() for path in before} == before
