from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from threading import Event
from typing import Any

import numpy as np

from apps.alpha.infrastructure.qlib_runtime_lock import qlib_runtime_lock
from apps.alpha.infrastructure.qlib_scope_evidence import write_scope_evidence
from apps.alpha.infrastructure.scientific_runtime import get_pandas
from apps.config_center.application import interface_services as config_center_services
from apps.config_center.domain.entities import AlphaUniverseConfig
from apps.data_center.application.public import get_model_market_data_port
from apps.data_center.domain.model_market_data import (
    ModelDailyBar,
    ModelHistoryPreparationPort,
    ModelMarketDataPort,
    PreparedSuspendedHistoryPort,
)
from core.exceptions import DataFetchError

logger = logging.getLogger(__name__)
pd = get_pandas()
PandasDataFrame = Any
PandasSeries = Any
_DEFAULT_FETCH_WORKERS = 8
_MAX_FETCH_WORKERS = 32


@dataclass(frozen=True)
class _HistoryAnchor:
    """Prior actual observation and any adjustment already applied by today's build."""

    day: date
    target_factor_ratio: float | None
    suspended_through: date | None


@dataclass(frozen=True)
class QlibBuildSummary:
    """Summary for a qlib data build run."""

    requested_target_date: date
    effective_target_date: date | None
    latest_local_date_before: date | None
    latest_local_date_after: date | None
    calendar_days_written: int
    instrument_files_written: int
    feature_series_written: int
    stock_count: int
    universe_count: int
    warning_messages: tuple[str, ...] = ()
    suspended_codes: tuple[str, ...] = ()


def inspect_latest_trade_date(provider_uri: str) -> date | None:
    """Inspect the latest local qlib trade date from the day calendar file."""
    calendar_path = _calendar_path(Path(provider_uri).expanduser())
    if not calendar_path.exists():
        return None

    latest_line = None
    with calendar_path.open("r", encoding="utf-8") as fp:
        for line in fp:
            normalized = line.strip()
            if normalized:
                latest_line = normalized

    if not latest_line:
        return None
    return date.fromisoformat(latest_line[:10])


def normalize_qlib_symbol(ts_code: str) -> str:
    """Convert tushare code into qlib instrument file symbol."""
    normalized = _normalize_tushare_code(ts_code)
    if normalized is None:
        raise ValueError("Invalid Tushare instrument code")
    code, market = normalized.split(".", 1)
    return f"{market.upper()}{code}"


def normalize_feature_symbol(ts_code: str) -> str:
    """Convert tushare code into qlib feature directory symbol."""
    normalized = _normalize_tushare_code(ts_code)
    if normalized is None:
        raise ValueError("Invalid Tushare instrument code")
    code, market = normalized.split(".", 1)
    return f"{market.lower()}{code}"


def denormalize_qlib_symbol(symbol: str) -> str | None:
    """Convert a qlib instrument symbol into a tushare code."""
    normalized = str(symbol or "").strip().upper()
    if len(normalized) < 3:
        return None
    market = normalized[:2]
    code = normalized[2:]
    if market not in {"SH", "SZ", "BJ"} or not code.isdigit():
        return None
    return f"{code}.{market}"


def _normalize_tushare_code(raw_code: object) -> str | None:
    normalized = str(raw_code or "").strip().upper()
    if re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", normalized) is None:
        return None
    return normalized


def _normalize_universe_id(raw_universe_id: object) -> str | None:
    normalized = str(raw_universe_id or "").strip().lower()
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", normalized) is None:
        return None
    return normalized


def resolve_effective_trade_date(
    requested_trade_date: date,
    latest_available_date: date | None,
    *,
    max_forward_gap_days: int = 10,
) -> tuple[date, dict[str, object]]:
    """Resolve a safe qlib prediction date and explicit metadata."""
    if latest_available_date is None:
        raise RuntimeError("本地 Qlib 数据目录为空，无法执行实时推理")

    if requested_trade_date <= latest_available_date:
        return requested_trade_date, {
            "effective_trade_date": requested_trade_date.isoformat(),
            "trade_date_adjusted": False,
        }

    if requested_trade_date > latest_available_date + timedelta(days=max_forward_gap_days):
        raise RuntimeError(
            f"本地 Qlib 数据最新交易日为 {latest_available_date.isoformat()}，"
            f"早于请求交易日 {requested_trade_date.isoformat()}，请先同步 Qlib 数据"
        )

    return latest_available_date, {
        "requested_trade_date": requested_trade_date.isoformat(),
        "effective_trade_date": latest_available_date.isoformat(),
        "trade_date_adjusted": True,
        "trade_date_adjust_reason": (
            f"请求交易日 {requested_trade_date.isoformat()} 尚无本地 Qlib 日线，"
            f"已回退到最新可用交易日 {latest_available_date.isoformat()}。"
        ),
    }


class DataCenterQlibBuilder:
    """Build Qlib features from provider-neutral Data Center observations."""

    def __init__(
        self,
        provider_uri: str,
        *,
        data_port: ModelMarketDataPort | None = None,
        fetch_workers: int = _DEFAULT_FETCH_WORKERS,
    ) -> None:
        if (
            isinstance(fetch_workers, bool)
            or not isinstance(fetch_workers, int)
            or fetch_workers <= 0
            or fetch_workers > _MAX_FETCH_WORKERS
        ):
            raise ValueError(f"fetch_workers must be an integer from 1 to {_MAX_FETCH_WORKERS}")
        self._provider_uri = Path(provider_uri).expanduser()
        self._data_port = data_port if data_port is not None else get_model_market_data_port()
        self._history_cache: dict[tuple[str, date, date], tuple[ModelDailyBar, ...]] = {}
        self._suspended_codes: dict[str, date] = {}
        self._fetch_workers = fetch_workers
        self._calendar_path = _calendar_path(self._provider_uri)
        self._instrument_dir = self._provider_uri / "instruments"
        self._features_dir = self._provider_uri / "features"

    def build_recent_data(
        self,
        *,
        target_date: date,
        universes: Iterable[str],
        lookback_days: int = 400,
        incremental: bool = False,
    ) -> QlibBuildSummary:
        """Build recent daily qlib data for selected universes."""
        self._validate_build_window(target_date, lookback_days)
        normalized_universes: list[str] = []
        for universe in universes:
            normalized = _normalize_universe_id(universe)
            if normalized is None:
                raise ValueError("Universe ID must use 1-64 lowercase letters, digits, _ or -")
            normalized_universes.append(normalized)
        if not normalized_universes:
            raise ValueError("至少需要一个 universe")

        universe_members, index_codes = self._fetch_universe_members(
            sorted(set(normalized_universes)),
            target_date,
        )
        return self._build_recent_data_for_members(
            target_date=target_date,
            universe_members=universe_members,
            lookback_days=lookback_days,
            incremental=incremental,
            index_codes=index_codes,
        )

    def build_recent_data_for_codes(
        self,
        *,
        target_date: date,
        stock_codes: Iterable[str],
        universe_id: str = "scoped_portfolios",
        lookback_days: int = 120,
        incremental: bool = False,
    ) -> QlibBuildSummary:
        """Build recent daily qlib data for an explicit stock-code scope."""
        self._validate_build_window(target_date, lookback_days)
        normalized_universe_id = _normalize_universe_id(universe_id)
        if normalized_universe_id is None:
            raise ValueError("Universe ID must use 1-64 lowercase letters, digits, _ or -")

        normalized_codes: set[str] = set()
        for code in stock_codes:
            normalized_code = _normalize_tushare_code(code)
            if normalized_code is None:
                raise ValueError("Stock codes must use the 000001.SZ Tushare format")
            normalized_codes.add(normalized_code)
        if not normalized_codes:
            raise ValueError("至少需要一个股票代码")

        return self._build_recent_data_for_members(
            target_date=target_date,
            universe_members={normalized_universe_id: sorted(normalized_codes)},
            lookback_days=lookback_days,
            incremental=incremental,
            index_codes=(),
        )

    @staticmethod
    def _validate_build_window(target_date: date, lookback_days: int) -> None:
        if target_date > date.today():
            raise ValueError("Qlib build target_date cannot be in the future")
        if (
            isinstance(lookback_days, bool)
            or not isinstance(lookback_days, int)
            or lookback_days <= 0
            or lookback_days > 3650
        ):
            raise ValueError("Qlib build lookback_days must be an integer from 1 to 3650")

    def _build_recent_data_for_members(
        self,
        *,
        target_date: date,
        universe_members: dict[str, list[str]],
        lookback_days: int,
        index_codes: Iterable[str],
        incremental: bool = False,
    ) -> QlibBuildSummary:
        """Build qlib data for already-resolved universe members."""
        with qlib_runtime_lock(self._provider_uri):
            return self._build_locked_members(
                target_date=target_date,
                universe_members=universe_members,
                lookback_days=lookback_days,
                incremental=incremental,
                index_codes=index_codes,
            )

    def _build_locked_members(
        self,
        *,
        target_date: date,
        universe_members: dict[str, list[str]],
        lookback_days: int,
        index_codes: Iterable[str],
        incremental: bool = False,
    ) -> QlibBuildSummary:
        """Keep feature writes and completed-scope evidence in one exclusive operation."""
        self._history_cache.clear()
        self._suspended_codes.clear()
        latest_before = inspect_latest_trade_date(str(self._provider_uri))
        requested_start_date = target_date - timedelta(days=max(lookback_days, 90))

        stock_codes = sorted({code for members in universe_members.values() for code in members})
        if not stock_codes:
            raise RuntimeError("数据中台未返回股票池成分股")

        anchors: dict[str, _HistoryAnchor] = {}
        if (
            incremental
            and latest_before is not None
            and requested_start_date < latest_before <= target_date
        ):
            anchors = self._history_anchors(stock_codes, requested_start_date, target_date)
            if anchors:
                requested_start_date = min(anchor.day for anchor in anchors.values())

        if isinstance(self._data_port, ModelHistoryPreparationPort):
            self._data_port.prepare_stock_history(
                tuple(stock_codes), requested_start_date, target_date
            )
        stock_daily = self._fetch_stock_daily(stock_codes, requested_start_date, target_date)
        observed_codes = (
            set(stock_daily["ts_code"].dropna().astype(str).unique())
            if not stock_daily.empty
            else set()
        )
        suspended_codes = set(self._suspended_codes)
        missing_codes = sorted(set(stock_codes) - observed_codes - suspended_codes)
        if missing_codes:
            raise DataFetchError(
                "Qlib history scope has instruments without observations or verified suspension",
                code="MODEL_MARKET_SCOPE_INCOMPLETE",
                details={
                    "missing_asset_codes": missing_codes,
                    "suspended_asset_codes": sorted(suspended_codes),
                },
            )
        if suspended_codes == set(stock_codes):
            raise DataFetchError(
                "All requested instruments are suspended",
                code="MODEL_MARKET_SUSPENDED",
                details={"suspended_asset_codes": sorted(suspended_codes)},
            )
        if stock_daily.empty:
            raise RuntimeError("未获取到股票日线，无法构建 Qlib 数据")

        active_days = stock_daily.loc[~stock_daily["ts_code"].isin(suspended_codes), "trade_date"]
        effective_target_date = active_days.max().date()
        if effective_target_date < target_date:
            logger.warning(
                "Qlib builder requested %s but latest available stock date is %s",
                target_date.isoformat(),
                effective_target_date.isoformat(),
            )

        stock_daily = stock_daily.loc[
            stock_daily["trade_date"] <= pd.Timestamp(effective_target_date)
        ].copy()
        stock_adj = self._fetch_stock_adj_factor(
            stock_codes, requested_start_date, effective_target_date
        )
        if anchors:
            self._validate_history_anchors(anchors, stock_adj, target_date)
        scale_reference_adj_map: dict[str, float] = {}
        if latest_before is not None and latest_before < requested_start_date:
            scale_reference_df = self._fetch_stock_adj_factor(
                stock_codes, latest_before, latest_before
            )
            if not scale_reference_df.empty:
                latest_reference = (
                    scale_reference_df.sort_values("trade_date").groupby("ts_code").tail(1)
                )
                scale_reference_adj_map = {
                    row.ts_code: float(row.adj_factor)
                    for row in latest_reference.itertuples(index=False)
                    if pd.notna(row.adj_factor)
                }
        trade_days = self._fetch_trade_days(requested_start_date, effective_target_date)
        if effective_target_date not in trade_days or (
            observed_codes & suspended_codes
            and not set(self._suspended_codes.values()).issubset(trade_days)
        ):
            raise DataFetchError(
                "Qlib calendar does not cover the latest price observation",
                code="MODEL_MARKET_CALENDAR_UNAVAILABLE",
            )
        if anchors:
            # Inserting a session inside the existing calendar shifts every binary offset.
            existing = _read_calendar_values(self._calendar_path)
            overlap = [day for day in existing if day >= requested_start_date]
            if [day for day in trade_days if day <= existing[-1]] != overlap or not set(
                stock_daily["trade_date"].dt.date
            ).issubset(trade_days):
                raise DataFetchError(
                    "Qlib incremental calendar conflicts with the local feature dates",
                    code="MODEL_MARKET_CALENDAR_UNAVAILABLE",
                )

        index_frames = {
            code: self._fetch_index_daily(code, requested_start_date, effective_target_date)
            for code in sorted(set(index_codes))
        }
        # Reject corrupt existing scaling before advancing the shared calendar.
        for code in [*stock_codes, *index_frames]:
            if code not in self._suspended_codes or code in observed_codes:
                self._read_existing_factor_scale(code)
        self._ensure_layout()
        calendar_days_written = self._upsert_calendar(trade_days)
        calendar_values = _read_calendar_values(self._calendar_path)
        calendar_index = {calendar_day: idx for idx, calendar_day in enumerate(calendar_values)}

        feature_series_written = 0
        for ts_code, frame in self._merge_stock_frame(stock_daily, stock_adj).groupby("ts_code"):
            written = self._write_stock_features(
                ts_code=ts_code,
                frame=frame.sort_values("trade_date").reset_index(drop=True),
                calendar_index=calendar_index,
                scale_reference_adj_map=scale_reference_adj_map,
            )
            feature_series_written += written

        for index_code, index_frame in index_frames.items():
            if index_frame.empty:
                continue
            written = self._write_index_features(
                ts_code=index_code,
                frame=index_frame.sort_values("trade_date").reset_index(drop=True),
                calendar_index=calendar_index,
            )
            feature_series_written += written

        instrument_files_written = self._upsert_instruments(
            universe_members=universe_members,
            stock_daily=stock_daily,
            effective_target_date=effective_target_date,
        )
        latest_after = inspect_latest_trade_date(str(self._provider_uri))
        if effective_target_date == target_date:
            write_scope_evidence(
                self._provider_uri, target_date, stock_codes, self._suspended_codes
            )

        warnings: list[str] = []
        if self._suspended_codes:
            warnings.append(
                "以下股票已核实全天停牌，未生成当期行情或评分："
                + ", ".join(sorted(self._suspended_codes))
            )
        if effective_target_date < target_date:
            warnings.append(
                f"数据中台最新可用日线仅到 {effective_target_date.isoformat()}，"
                f"未达到请求日期 {target_date.isoformat()}。"
            )

        return QlibBuildSummary(
            requested_target_date=target_date,
            effective_target_date=effective_target_date,
            latest_local_date_before=latest_before,
            latest_local_date_after=latest_after,
            calendar_days_written=calendar_days_written,
            instrument_files_written=instrument_files_written,
            feature_series_written=feature_series_written,
            stock_count=len(stock_codes) - len(self._suspended_codes),
            universe_count=len(universe_members),
            warning_messages=tuple(warnings),
            suspended_codes=tuple(sorted(self._suspended_codes)),
        )

    def _completed_observations(self, day: date) -> dict[str, date]:
        """Read the actual last observation of each member of a completed build."""
        proof = self._provider_uri / "build_evidence" / f"{day.isoformat()}.json"
        payload = json.loads(proof.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("target_date") != day.isoformat():
            raise ValueError("Invalid Qlib build date")
        members = payload.get("requested_codes")
        suspended = payload.get("verified_suspensions")
        if (
            not isinstance(members, list)
            or not members
            or not all(isinstance(member, str) for member in members)
            or not isinstance(suspended, dict)
        ):
            raise ValueError("Invalid Qlib build scope")
        observed = dict.fromkeys(members, day)
        for code, value in suspended.items():
            if code not in observed or not isinstance(value, str):
                raise ValueError("Invalid Qlib suspension scope")
            last = date.fromisoformat(value)
            if last >= day:
                raise ValueError("Invalid Qlib suspension date")
            observed[code] = last
        return observed

    def _history_anchors(
        self, codes: list[str], window_start: date, target: date
    ) -> dict[str, _HistoryAnchor]:
        """Require the last completed prior scope even if another pool advanced today."""
        try:
            calendar = _read_calendar_values(self._calendar_path)
            if not calendar or calendar != sorted(set(calendar)) or calendar[0] >= target:
                return {}
            advanced = calendar[-1] == target
            previous = calendar[-2] if advanced else calendar[-1]
            prior = self._completed_observations(previous)
            if not set(codes).issubset(prior):
                return {}
            today = self._completed_observations(target) if advanced else {}
            positions = {day: index for index, day in enumerate(calendar)}
            instruments = self._read_instrument_ranges("all")
            anchors: dict[str, _HistoryAnchor] = {}
            for code in codes:
                day = prior[code]
                tail = today.get(code, day)
                span = instruments.get(normalize_qlib_symbol(code))
                if (
                    day <= window_start
                    or day not in positions
                    or tail not in (day, target)
                    or span is None
                    or span[0] > day
                    or span[1] != tail
                ):
                    return {}
                folder = self._features_dir / normalize_feature_symbol(code)
                ratio = None
                for feature in ("open", "close", "high", "low", "factor", "volume", "change"):
                    path = folder / f"{feature}.day.bin"
                    values = np.fromfile(path, dtype="<f")
                    start = positions[tail] - values.size + 2
                    if (
                        values.size < 2
                        or path.stat().st_size != values.nbytes
                        or start < 0
                        or start > positions[day]
                        or float(values[0]) != start
                    ):
                        return {}
                    first = float(values[positions[day] - start + 1])
                    last = float(values[-1])
                    for value in (first, last):
                        if not math.isfinite(value) or (
                            feature != "change"
                            and (value < 0 or (feature != "volume" and not value))
                        ):
                            return {}
                    if feature == "factor" and tail == target:
                        ratio = last / first
                suspended_through = previous if day < previous else None
                if code in today and tail < target:
                    suspended_through = target
                anchors[code] = _HistoryAnchor(day, ratio, suspended_through)
            return anchors
        except (OSError, ValueError):
            return {}

    def _validate_history_anchors(
        self, anchors: dict[str, _HistoryAnchor], stock_adj: PandasDataFrame, target: date
    ) -> None:
        """Reject missing observations and conflicting adjustment scales before writes."""
        factors = pd.to_numeric(stock_adj["adj_factor"], errors="coerce")
        valid = stock_adj.loc[np.isfinite(factors) & (factors > 0)]
        by_day = {
            (row.ts_code, row.trade_date.date()): float(row.adj_factor)
            for row in valid.itertuples(index=False)
        }
        conflicts = {
            code
            for code, day in by_day
            if (through := anchors[code].suspended_through) is not None
            and anchors[code].day < day <= through
        }
        missing: list[str] = []
        for code, anchor in anchors.items():
            if code in conflicts:
                missing.append(code)
                continue
            if code in self._suspended_codes:
                if anchor.target_factor_ratio is not None or (
                    isinstance(self._data_port, PreparedSuspendedHistoryPort)
                    and (code, anchor.day) not in by_day
                ):
                    missing.append(code)
                continue
            previous = by_day.get((code, anchor.day))
            current = by_day.get((code, target))
            if (
                previous is None
                or current is None
                or (
                    anchor.target_factor_ratio is not None
                    and not math.isclose(
                        current / previous,
                        anchor.target_factor_ratio,
                        rel_tol=2 * float(np.finfo(np.float32).eps),
                    )
                )
            ):
                missing.append(code)
        if missing:
            raise DataFetchError(
                "Qlib incremental history lacks a matching adjustment anchor",
                code="MODEL_MARKET_SCOPE_INCOMPLETE",
                details={"missing_asset_codes": missing},
            )

    def _ensure_layout(self) -> None:
        self._calendar_path.parent.mkdir(parents=True, exist_ok=True)
        self._instrument_dir.mkdir(parents=True, exist_ok=True)
        self._features_dir.mkdir(parents=True, exist_ok=True)

    def _fetch_trade_days(self, start_date: date, end_date: date) -> list[date]:
        return list(self._data_port.trade_days(start_date, end_date))

    def _fetch_universe_members(
        self,
        universes: list[str],
        target_date: date,
    ) -> tuple[dict[str, list[str]], list[str]]:
        universe_members: dict[str, list[str]] = {}
        index_codes: set[str] = set()

        for universe in universes:
            try:
                config = config_center_services.get_alpha_universe_config(universe)
            except Exception as exc:
                logger.warning(
                    "Failed to load qlib universe %s from Config Center: %s",
                    universe,
                    type(exc).__name__,
                )
                continue
            if config is None:
                logger.warning("Unsupported qlib universe for builder: %s", universe)
                continue

            if config.source_type != "tushare_index":
                members = self._resolve_configured_universe_members(config)
                if members:
                    universe_members[universe] = members
                continue

            index_code = _normalize_tushare_code(config.filters.get("index_code"))
            if index_code is None:
                logger.warning("Invalid index code configured for qlib universe %s", universe)
                continue
            index_codes.add(index_code)
            members = self._fetch_index_weight_members(
                universe=universe,
                index_code=index_code,
                target_date=target_date,
            )
            if not members:
                members = self._load_local_universe_members(universe)
                if members:
                    logger.warning(
                        "Using local qlib instruments fallback for %s: %s members",
                        universe,
                        len(members),
                    )
            if members:
                universe_members[universe] = members

        return universe_members, sorted(index_codes)

    def _fetch_index_weight_members(
        self, *, universe: str, index_code: str, target_date: date
    ) -> list[str]:
        return list(self._data_port.index_members(index_code, target_date))

    @staticmethod
    def _resolve_configured_universe_members(config: AlphaUniverseConfig) -> list[str]:
        """Resolve a Config Center-managed non-index Alpha/Qlib universe."""
        try:
            raw_members = config_center_services.resolve_alpha_universe_member_codes(
                config.universe_id
            )
        except Exception as exc:
            logger.warning(
                "Failed to resolve configured qlib universe %s: %s",
                config.universe_id,
                type(exc).__name__,
            )
            return []
        members = sorted(
            {
                code
                for raw_code in raw_members
                if (code := _normalize_tushare_code(raw_code)) is not None
            }
        )
        if members:
            logger.info(
                "Resolved custom qlib universe %s from Config Center: %s members",
                config.universe_id,
                len(members),
            )
        return members

    def _load_local_universe_members(self, universe: str) -> list[str]:
        """Load existing qlib instrument members when index_weight is rate-limited."""
        instrument_path = self._instrument_dir / f"{universe}.txt"
        if not instrument_path.exists():
            return []

        members: set[str] = set()
        with instrument_path.open("r", encoding="utf-8") as fp:
            for line in fp:
                raw_symbol = line.strip().split("\t", 1)[0]
                ts_code = denormalize_qlib_symbol(raw_symbol)
                if ts_code:
                    members.add(ts_code)
        return sorted(members)

    def _stock_rows(self, asset_code: str, start: date, end: date) -> tuple[ModelDailyBar, ...]:
        key = (asset_code, start, end)
        if key not in self._history_cache:
            self._history_cache[key] = self._data_port.stock_history(asset_code, start, end)
        return self._history_cache[key]

    @staticmethod
    def _daily_frame(rows: tuple[ModelDailyBar, ...], *, is_index: bool = False) -> PandasDataFrame:
        return pd.DataFrame(
            [
                {
                    "ts_code": row.asset_code,
                    "trade_date": pd.Timestamp(row.trade_date),
                    "open": row.open,
                    "high": row.high,
                    "low": row.low,
                    "close": row.close,
                    "vol": row.volume / 100.0,
                    "pct_chg": row.change_percent,
                }
                for row in rows
            ]
        )

    def _fetch_stock_daily(
        self, stock_codes: list[str], start_date: date, end_date: date
    ) -> PandasDataFrame:
        def fetch_one(code: str) -> PandasDataFrame:
            try:
                return self._daily_frame(self._stock_rows(code, start_date, end_date))
            except DataFetchError as exc:
                if exc.code != "MODEL_MARKET_SUSPENDED":
                    raise
                last_observed = exc.details.get("last_observed_date")
                through = exc.details.get("suspended_through")
                if (
                    exc.details.get("asset_code") != code
                    or not isinstance(last_observed, str)
                    or not isinstance(through, str)
                    or date.fromisoformat(through) > end_date
                    or date.fromisoformat(last_observed) >= date.fromisoformat(through)
                ):
                    raise
                last = date.fromisoformat(last_observed)
                self._suspended_codes[code] = last
                if not isinstance(self._data_port, PreparedSuspendedHistoryPort):
                    return pd.DataFrame()
                rows = self._data_port.prepared_suspended_history(code, start_date, end_date)
                if (
                    not rows
                    or rows[-1].trade_date != last
                    or any(
                        row.asset_code != code
                        or not start_date <= row.trade_date <= last
                        or row.adjustment_factor is None
                        or not math.isfinite(row.adjustment_factor)
                        or row.adjustment_factor <= 0
                        for row in rows
                    )
                ):
                    raise DataFetchError(
                        "Suspension history does not match the verified last observation",
                        code="MODEL_MARKET_SCOPE_INCOMPLETE",
                        details={"missing_asset_codes": [code]},
                    ) from exc
                self._history_cache[(code, start_date, end_date)] = rows
                return self._daily_frame(rows)

        frames = self._fetch_stock_frames(stock_codes, fetch_one)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def _fetch_stock_adj_factor(
        self, stock_codes: list[str], start_date: date, end_date: date
    ) -> PandasDataFrame:
        records: list[dict[str, object]] = []
        for code in stock_codes:
            covering = next(
                (
                    rows
                    for (asset, start, end), rows in self._history_cache.items()
                    if asset == code and start <= start_date and end >= end_date
                ),
                None,
            )
            if code in self._suspended_codes and covering is None:
                continue
            rows = (
                covering if covering is not None else self._stock_rows(code, start_date, end_date)
            )
            records.extend(
                {
                    "ts_code": row.asset_code,
                    "trade_date": pd.Timestamp(row.trade_date),
                    "adj_factor": row.adjustment_factor,
                }
                for row in rows
                if start_date <= row.trade_date <= end_date
            )
        return pd.DataFrame(records, columns=["ts_code", "trade_date", "adj_factor"])

    def _fetch_stock_frames(
        self,
        stock_codes: list[str],
        fetch_one: Callable[[str], PandasDataFrame | None],
    ) -> list[PandasDataFrame]:
        """Fetch independent per-stock frames with bounded I/O concurrency."""
        if not stock_codes:
            return []
        stopped = Event()

        def fetch_unless_stopped(ts_code: str) -> PandasDataFrame | None:
            if stopped.is_set():
                return None
            try:
                return fetch_one(ts_code)
            except (PermissionError, DataFetchError):
                stopped.set()
                raise

        worker_count = min(self._fetch_workers, len(stock_codes))
        if worker_count == 1:
            frames = [fetch_one(ts_code) for ts_code in stock_codes]
        else:
            with ThreadPoolExecutor(
                max_workers=worker_count,
                thread_name_prefix="qlib-data-center",
            ) as executor:
                frames = list(executor.map(fetch_unless_stopped, stock_codes))
        return [frame for frame in frames if frame is not None and not frame.empty]

    def _fetch_index_daily(
        self, index_code: str, start_date: date, end_date: date
    ) -> PandasDataFrame:
        return self._daily_frame(
            self._data_port.index_history(index_code, start_date, end_date), is_index=True
        )

    @staticmethod
    def _merge_stock_frame(
        stock_daily: PandasDataFrame,
        stock_adj: PandasDataFrame,
    ) -> PandasDataFrame:
        if stock_daily.empty:
            return pd.DataFrame()

        merged = stock_daily.merge(
            stock_adj[["ts_code", "trade_date", "adj_factor"]],
            on=["ts_code", "trade_date"],
            how="left",
        )
        merged["adj_factor"] = pd.to_numeric(merged["adj_factor"], errors="coerce")
        return merged

    def _write_stock_features(
        self,
        *,
        ts_code: str,
        frame: PandasDataFrame,
        calendar_index: dict[date, int],
        scale_reference_adj_map: dict[str, float],
    ) -> int:
        factor_series = pd.to_numeric(frame["adj_factor"], errors="coerce")
        factor_series = factor_series.where(np.isfinite(factor_series) & (factor_series > 0))
        if factor_series.notna().sum() == 0:
            return 0

        base_denominator = self._resolve_existing_stock_denominator(
            ts_code, frame, scale_reference_adj_map.get(ts_code)
        )
        if base_denominator is None:
            latest_adj_factor = float(factor_series.dropna().iloc[-1])
            if not math.isfinite(latest_adj_factor) or latest_adj_factor <= 0:
                return 0
            scale_values = factor_series / latest_adj_factor
        else:
            if not math.isfinite(base_denominator) or base_denominator <= 0:
                return 0
            scale_values = factor_series / base_denominator

        return self._write_feature_bundle(
            ts_code=ts_code,
            frame=frame,
            scale_values=scale_values,
            calendar_index=calendar_index,
            volume_multiplier=100.0,
        )

    def _write_index_features(
        self,
        *,
        ts_code: str,
        frame: PandasDataFrame,
        calendar_index: dict[date, int],
    ) -> int:
        existing_scale = self._read_existing_factor_scale(ts_code)
        if existing_scale is None:
            close_values = pd.to_numeric(frame["close"], errors="coerce")
            close_values = close_values.where(
                np.isfinite(close_values) & (close_values > 0)
            ).dropna()
            if close_values.empty:
                return 0
            first_close = float(close_values.iloc[0])
            if not math.isfinite(first_close) or first_close <= 0:
                return 0
            scale_values = pd.Series(1.0 / first_close, index=frame.index, dtype="float64")
        else:
            if not math.isfinite(existing_scale) or existing_scale <= 0:
                return 0
            scale_values = pd.Series(existing_scale, index=frame.index, dtype="float64")

        return self._write_feature_bundle(
            ts_code=ts_code,
            frame=frame,
            scale_values=scale_values,
            calendar_index=calendar_index,
            volume_multiplier=1.0,
        )

    def _write_feature_bundle(
        self,
        *,
        ts_code: str,
        frame: PandasDataFrame,
        scale_values: PandasSeries,
        calendar_index: dict[date, int],
        volume_multiplier: float,
    ) -> int:
        feature_symbol = normalize_feature_symbol(ts_code)
        feature_dir = self._features_dir / feature_symbol
        feature_dir.mkdir(parents=True, exist_ok=True)

        bundle = frame.copy()
        bundle["trade_day"] = bundle["trade_date"].dt.date
        bundle["calendar_idx"] = bundle["trade_day"].map(calendar_index)
        bundle = bundle.dropna(subset=["calendar_idx"]).copy()
        if bundle.empty:
            return 0

        bundle["calendar_idx"] = bundle["calendar_idx"].astype(int)
        bundle["scale"] = pd.to_numeric(scale_values.loc[bundle.index], errors="coerce")
        bundle = bundle.loc[np.isfinite(bundle["scale"]) & (bundle["scale"] > 0)].copy()
        if bundle.empty:
            return 0

        numeric_columns = ["open", "high", "low", "close", "vol", "pct_chg"]
        for column in numeric_columns:
            bundle[column] = pd.to_numeric(bundle[column], errors="coerce")

        factor_array = self._build_feature_array(bundle, "scale")
        open_array = self._build_feature_array(bundle, "open", scale_column="scale")
        high_array = self._build_feature_array(bundle, "high", scale_column="scale")
        low_array = self._build_feature_array(bundle, "low", scale_column="scale")
        close_array = self._build_feature_array(bundle, "close", scale_column="scale")
        change_array = self._build_feature_array(
            bundle,
            "pct_chg",
            post_process=lambda values, _: values / 100.0,
        )
        volume_array = self._build_feature_array(
            bundle,
            "vol",
            scale_column="scale",
            post_process=lambda values, scale: (values * volume_multiplier) / scale,
        )

        start_index = int(bundle["calendar_idx"].min())
        self._write_bin(feature_dir / "factor.day.bin", factor_array, start_index)
        self._write_bin(feature_dir / "open.day.bin", open_array, start_index)
        self._write_bin(feature_dir / "high.day.bin", high_array, start_index)
        self._write_bin(feature_dir / "low.day.bin", low_array, start_index)
        self._write_bin(feature_dir / "close.day.bin", close_array, start_index)
        self._write_bin(feature_dir / "change.day.bin", change_array, start_index)
        self._write_bin(feature_dir / "volume.day.bin", volume_array, start_index)
        return 7

    @staticmethod
    def _build_feature_array(
        frame: PandasDataFrame,
        value_column: str,
        *,
        scale_column: str | None = None,
        post_process: Callable[[np.ndarray, np.ndarray], np.ndarray] | None = None,
    ) -> np.ndarray:
        start_index = int(frame["calendar_idx"].min())
        end_index = int(frame["calendar_idx"].max())
        size = end_index - start_index + 1
        values: np.ndarray = np.full(size, np.nan, dtype=np.float32)
        relative_index = frame["calendar_idx"].to_numpy(dtype=np.int64) - start_index
        raw_values = frame[value_column].to_numpy(dtype=np.float64)
        scale_values = frame["scale"].to_numpy(dtype=np.float64)
        if scale_column is not None:
            scale_values = frame[scale_column].to_numpy(dtype=np.float64)
        if post_process is None and scale_column is not None:
            raw_values = raw_values * scale_values
        elif post_process is not None:
            raw_values = post_process(raw_values, scale_values)
        raw_values = np.where(np.isfinite(raw_values), raw_values, np.nan)
        if np.any(np.abs(raw_values[np.isfinite(raw_values)]) > np.finfo(np.float32).max):
            raise DataFetchError(
                "Qlib feature exceeds float32 range", code="MODEL_MARKET_LOCAL_FEATURE_INVALID"
            )
        values[relative_index] = raw_values.astype(np.float32)
        return values

    def _upsert_calendar(self, trade_days: list[date]) -> int:
        existing = _read_calendar_values(self._calendar_path)
        existing_set = set(existing)
        missing = [item for item in trade_days if item not in existing_set]
        combined = sorted(existing + missing)
        with self._calendar_path.open("w", encoding="utf-8") as fp:
            for item in combined:
                fp.write(f"{item.isoformat()}\n")
        return len(missing)

    def _upsert_instruments(
        self,
        *,
        universe_members: dict[str, list[str]],
        stock_daily: PandasDataFrame,
        effective_target_date: date,
    ) -> int:
        written = 0
        coverage = stock_daily.groupby("ts_code")["trade_date"].agg(["min", "max"]).reset_index()
        coverage["min"] = coverage["min"].dt.date
        coverage["max"] = coverage["max"].dt.date
        coverage_map = {row.ts_code: (row.min, row.max) for row in coverage.itertuples(index=False)}

        all_instruments = self._read_instrument_ranges("all")
        for universe, members in universe_members.items():
            ranges = self._read_instrument_ranges(universe)
            for member in members:
                if member in self._suspended_codes:
                    symbol = normalize_qlib_symbol(member)
                    last_observed = self._suspended_codes[member]
                    for target_ranges in (ranges, all_instruments):
                        if member in coverage_map:
                            start, end = coverage_map[member]
                            first = target_ranges.get(symbol, (start, end))[0]
                            target_ranges[symbol] = (min(first, start), end)
                        elif symbol in target_ranges:
                            first, last = target_ranges[symbol]
                            if first <= last_observed:
                                target_ranges[symbol] = (first, min(last, last_observed))
                            else:
                                target_ranges.pop(symbol)
                    continue
                if member not in coverage_map:
                    continue
                start_day, end_day = coverage_map[member]
                symbol = normalize_qlib_symbol(member)
                ranges[symbol] = _merge_ranges(ranges.get(symbol), start_day, end_day)
                all_instruments[symbol] = _merge_ranges(
                    all_instruments.get(symbol), start_day, end_day
                )
            self._write_instrument_ranges(universe, ranges)
            written += 1

        self._write_instrument_ranges("all", all_instruments)
        written += 1
        return written

    def _read_instrument_ranges(self, market: str) -> dict[str, tuple[date, date]]:
        path = self._instrument_dir / f"{market.lower()}.txt"
        if not path.exists():
            return {}
        ranges: dict[str, tuple[date, date]] = {}
        with path.open("r", encoding="utf-8") as fp:
            for line in fp:
                normalized = line.strip()
                if not normalized:
                    continue
                symbol, start_text, end_text = normalized.split("\t")[:3]
                ranges[symbol] = (
                    date.fromisoformat(start_text[:10]),
                    date.fromisoformat(end_text[:10]),
                )
        return ranges

    def _write_instrument_ranges(
        self,
        market: str,
        ranges: dict[str, tuple[date, date]],
    ) -> None:
        path = self._instrument_dir / f"{market.lower()}.txt"
        with path.open("w", encoding="utf-8") as fp:
            for symbol in sorted(ranges):
                start_day, end_day = ranges[symbol]
                fp.write(f"{symbol}\t{start_day.isoformat()}\t{end_day.isoformat()}\n")

    def _resolve_existing_stock_denominator(
        self,
        ts_code: str,
        frame: PandasDataFrame,
        reference_adj: float | None,
    ) -> float | None:
        existing_scale = self._read_existing_factor_scale(ts_code)
        if existing_scale is None:
            return None
        # Pair raw adjustment and stored scale on the SAME observation date.
        # Prefer the latest overlap to avoid round-tripping an early float32
        # fraction through a different day's corporate-action adjustment.
        factor_path = self._features_dir / normalize_feature_symbol(ts_code) / "factor.day.bin"
        raw = np.fromfile(factor_path, dtype="<f")
        first_index = int(raw[0])
        calendar = {
            day: index for index, day in enumerate(_read_calendar_values(self._calendar_path))
        }
        valid_adj = pd.to_numeric(frame["adj_factor"], errors="coerce")
        valid_frame = frame.loc[np.isfinite(valid_adj) & (valid_adj > 0)]
        for row in valid_frame.iloc[::-1].itertuples(index=False):
            position = calendar.get(row.trade_date.date())
            if position is None:
                continue
            offset = position - first_index + 1
            if 1 <= offset < len(raw) and math.isfinite(float(raw[offset])):
                return float(row.adj_factor) / float(raw[offset])
        if reference_adj is not None and math.isfinite(reference_adj) and reference_adj > 0:
            return reference_adj / existing_scale
        raise DataFetchError(
            "Qlib factor data has no matching adjustment anchor",
            code="MODEL_MARKET_LOCAL_FEATURE_INVALID",
            details={"asset_code": ts_code},
        )

    def _read_existing_factor_scale(self, ts_code: str) -> float | None:
        factor_path = self._features_dir / normalize_feature_symbol(ts_code) / "factor.day.bin"
        if not factor_path.exists():
            return None
        values = np.fromfile(factor_path, dtype="<f")
        if values.size <= 1:
            return None
        factor_values = values[1:]
        non_nan = factor_values[~np.isnan(factor_values)]
        if non_nan.size == 0:
            return None
        if not np.isfinite(non_nan).all() or np.any(non_nan <= 0):
            raise DataFetchError(
                "Existing Qlib factor data is invalid",
                code="MODEL_MARKET_LOCAL_FEATURE_INVALID",
                details={"asset_code": ts_code},
            )
        return float(non_nan[-1])

    @staticmethod
    def _write_bin(path: Path, values: np.ndarray, start_index: int) -> None:
        existing_start: int | None = None
        existing_values = np.array([], dtype=np.float32)
        if path.exists():
            raw = np.fromfile(path, dtype="<f")
            if raw.size > 0:
                existing_start = int(raw[0])
                existing_values = raw[1:].astype(np.float32, copy=False)

        if existing_start is None:
            payload = np.hstack(([float(start_index)], values.astype(np.float32, copy=False)))
            payload.astype("<f").tofile(path)
            return

        end_index = existing_start + len(existing_values) - 1
        new_end_index = start_index + len(values) - 1
        merged_start = min(existing_start, start_index)
        merged_end = max(end_index, new_end_index)
        merged: np.ndarray = np.full(
            merged_end - merged_start + 1,
            np.nan,
            dtype=np.float32,
        )

        old_offset = existing_start - merged_start
        merged[old_offset : old_offset + len(existing_values)] = existing_values

        new_offset = start_index - merged_start
        candidate: np.ndarray = values.astype(np.float32, copy=False)
        overwrite_mask = ~np.isnan(candidate)
        merged_slice = merged[new_offset : new_offset + len(candidate)]
        merged_slice[overwrite_mask] = candidate[overwrite_mask]
        merged[new_offset : new_offset + len(candidate)] = merged_slice

        payload = np.hstack(([float(merged_start)], merged))
        payload.astype("<f").tofile(path)


# Compatibility name for existing callers; provider selection belongs to Data Center.
TushareQlibBuilder = DataCenterQlibBuilder


def _merge_ranges(
    existing: tuple[date, date] | None,
    start_day: date,
    end_day: date,
) -> tuple[date, date]:
    if existing is None:
        return start_day, end_day
    return min(existing[0], start_day), max(existing[1], end_day)


def _calendar_path(provider_uri: Path) -> Path:
    return provider_uri / "calendars" / "day.txt"


def _read_calendar_values(path: Path) -> list[date]:
    if not path.exists():
        return []
    values: list[date] = []
    with path.open("r", encoding="utf-8") as fp:
        for line in fp:
            normalized = line.strip()
            if normalized:
                values.append(date.fromisoformat(normalized[:10]))
    return values
