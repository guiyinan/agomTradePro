"""Tushare normalization behind the Data Center model-market contract."""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from functools import partial
from threading import Event
from typing import Any, Protocol, TypeVar, cast

import numpy as np
import pandas as pd  # type: ignore[import-untyped]

from apps.data_center.application.model_market_data import (
    ModelHistoryFetchAuditPort,
    ModelHistoryPreparedFetch,
)
from apps.data_center.application.price_session_capture import CapturedPriceSession
from apps.data_center.domain.model_market_data import ModelDailyBar, TradingCalendarEvidence
from apps.data_center.infrastructure.tushare_price_session import (
    captured_daily_session,
    fetch_tushare_price_session,
    full_day_suspensions,
    join_daily_factor_rows,
    validate_price_session_frames,
)
from core.exceptions import DataFetchError, TushareError
from shared.numeric import safe_float

logger = logging.getLogger(__name__)
_T = TypeVar("_T")
PandasDataFrame = Any


class _TushareProClient(Protocol):
    def trade_cal(self, **kwargs: object) -> Any: ...
    def index_weight(self, **kwargs: object) -> Any: ...
    def daily(self, **kwargs: object) -> Any: ...
    def adj_factor(self, **kwargs: object) -> Any: ...
    def index_daily(self, **kwargs: object) -> Any: ...
    def suspend_d(self, **kwargs: object) -> Any: ...


def _normalize_tushare_code(raw_code: object) -> str | None:
    value = str(raw_code or "").strip().upper()
    return value if re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", value) else None


class TushareModelMarketSource:
    """Adapt a configured SDK client; all SDK schemas stay inside Data Center."""

    def __init__(
        self,
        client: object | None = None,
        *,
        source: str = "tushare",
        client_factory: Callable[[], object] | None = None,
        provider_id: int | None = None,
        history_fetch_audit: ModelHistoryFetchAuditPort | None = None,
        target_daily_client_factory: Callable[[], object] | None = None,
        provider_name: str = "",
    ) -> None:
        self._client = client
        self._client_factory = client_factory
        self._target_daily_client_factory = target_daily_client_factory
        self._provider_name = provider_name
        self._fetch_workers = 1
        self._source = source
        self._prepared: dict[tuple[str, date, date], tuple[ModelDailyBar, ...]] = {}
        self._target_halts: dict[tuple[str, date], bool] = {}
        self._provider_id = provider_id
        self._history_fetch_audit = history_fetch_audit
        self._preparation_fetches: list[ModelHistoryPreparedFetch] = []

    @property
    def _pro(self) -> _TushareProClient:
        if self._client is None:
            if self._client_factory is None:
                raise ValueError("A configured model-market client is required")
            self._client = self._client_factory()
        return cast(_TushareProClient, self._client)

    def stock_history(
        self, asset_code: str, start_date: date, end_date: date
    ) -> tuple[ModelDailyBar, ...]:
        """Fetch matched raw daily prices and corporate-action factors."""
        key = (asset_code, start_date, end_date)
        if key in self._prepared:
            return self._prepared[key]
        daily = self._fetch_stock_daily([asset_code], start_date, end_date)
        if daily.empty:
            return ()
        factors = self._fetch_stock_adj_factor([asset_code], start_date, end_date)
        frame = join_daily_factor_rows(
            daily,
            factors,
            duplicate_code="MODEL_MARKET_PROVIDER_DUPLICATE_FACTOR",
            missing_code="MODEL_MARKET_PROVIDER_FACTORS_MISSING",
        )
        return self._rows(frame, volume_multiplier=100.0)

    def fetch_stock_history(
        self, asset_code: str, start_date: date, end_date: date
    ) -> ModelHistoryPreparedFetch:
        """Fetch one exact asset window as a staged response for bounded audited preparation."""

        rows = self.stock_history(asset_code, start_date, end_date)
        return ModelHistoryPreparedFetch(
            asset_codes=(asset_code,),
            start_date=start_date,
            end_date=end_date,
            rows=rows,
            request_details={"provider_fetch_kind": "tushare_daily_adj_factor_asset_fetch"},
        )

    def prepare_stock_history(
        self, asset_codes: tuple[str, ...], start_date: date, end_date: date
    ) -> None:
        """Batch comma-separated symbols below the provider row limit for an exact window."""
        if start_date > end_date or any(
            _normalize_tushare_code(code) != code for code in asset_codes
        ):
            raise ValueError("Invalid history preparation scope")
        self._prepared.clear()
        self._target_halts.clear()
        self._preparation_fetches.clear()
        codes = tuple(sorted(set(asset_codes)))
        # A wide universe needs session requests even for a long training window.
        # Some relays accept comma-separated adj_factor but return a schema-less
        # empty daily table for the very same symbols.
        if len(codes) > 200:
            if self._prepare_by_session(codes, start_date, end_date):
                return
        # Calendar days bound trading rows conservatively; retain headroom below 6000 rows.
        batch_size = max(1, min(50, 4800 // ((end_date - start_date).days + 1)))
        for offset in range(0, len(codes), batch_size):
            batch = codes[offset : offset + batch_size]
            params = {
                "ts_code": ",".join(batch),
                "start_date": start_date.strftime("%Y%m%d"),
                "end_date": end_date.strftime("%Y%m%d"),
            }
            request_details: dict[str, object] = {
                "provider_fetch_kind": "tushare_daily_adj_factor_code_batch",
            }
            try:
                daily = self._call_with_retry(
                    self._pro.daily,
                    ts_code=params["ts_code"],
                    start_date=params["start_date"],
                    end_date=params["end_date"],
                )
                factors = self._call_with_retry(
                    self._pro.adj_factor,
                    ts_code=params["ts_code"],
                    start_date=params["start_date"],
                    end_date=params["end_date"],
                )
            except Exception as error:
                self._record_preparation_failure(
                    batch,
                    start_date,
                    end_date,
                    request_details=request_details,
                    error=error,
                )
                raise
            if daily is None and factors is None:
                self._record_preparation_success(
                    batch,
                    start_date,
                    end_date,
                    (),
                    request_details=request_details,
                )
                for code in batch:
                    self._prepared[(code, start_date, end_date)] = ()
                continue
            if daily is None or factors is None:
                preparation_error = DataFetchError(
                    "Provider price and adjustment responses disagree",
                    code="MODEL_MARKET_BATCH_FACTORS_MISSING",
                )
                self._record_preparation_failure(
                    batch,
                    start_date,
                    end_date,
                    request_details=request_details,
                    error=preparation_error,
                )
                raise preparation_error
            if daily.empty and factors.empty:
                self._record_preparation_success(
                    batch,
                    start_date,
                    end_date,
                    (),
                    request_details=request_details,
                )
                for code in batch:
                    self._prepared[(code, start_date, end_date)] = ()
                continue
            if len(daily) >= 4800 or len(factors) >= 4800:
                preparation_error = DataFetchError(
                    "Provider response may be truncated",
                    code="MODEL_MARKET_BATCH_TRUNCATED",
                )
                self._record_preparation_failure(
                    batch,
                    start_date,
                    end_date,
                    request_details=request_details,
                    error=preparation_error,
                )
                raise preparation_error
            required = {"ts_code", "trade_date", "adj_factor"}
            if not required.issubset(factors.columns) or (
                not daily.empty and "ts_code" not in daily.columns
            ):
                preparation_error = DataFetchError(
                    "Provider response schema is incomplete",
                    code="MODEL_MARKET_BATCH_SCHEMA_INVALID",
                )
                self._record_preparation_failure(
                    batch,
                    start_date,
                    end_date,
                    request_details=request_details,
                    error=preparation_error,
                )
                raise preparation_error
            if daily.empty:
                self._record_preparation_success(
                    batch,
                    start_date,
                    end_date,
                    (),
                    request_details=request_details,
                )
                if len(batch) > 1 and not len(daily.columns) and not factors.empty:
                    # Retain the empty attempt for audit. Recover only unprocessed
                    # members via dated batches, never fan out to per-stock reads.
                    if self._prepare_by_session(codes[offset:], start_date, end_date):
                        return
                    raise DataFetchError(
                        "No sessions for model history preparation",
                        code="MODEL_MARKET_CALENDAR_UNAVAILABLE",
                    )
                for code in batch:
                    self._prepared[(code, start_date, end_date)] = ()
                continue
            factor_frame = factors.copy()
            factor_frame["ts_code"] = factor_frame["ts_code"].map(_normalize_tushare_code)
            factor_frame["trade_date"] = pd.to_datetime(
                factor_frame["trade_date"], format="%Y%m%d", errors="coerce"
            )
            factor_frame["adj_factor"] = pd.to_numeric(factor_frame["adj_factor"], errors="coerce")
            batch_rows: list[ModelDailyBar] = []
            prepared_rows: dict[tuple[str, date, date], tuple[ModelDailyBar, ...]] = {
                (code, start_date, end_date): () for code in batch
            }
            for code in batch:
                normalized = self._normalize_daily_frame(
                    daily.loc[daily["ts_code"] == code],
                    requested_code=code,
                    start_date=start_date,
                    end_date=end_date,
                )
                if normalized.empty:
                    continue
                try:
                    joined = join_daily_factor_rows(
                        normalized,
                        factor_frame.loc[factor_frame["ts_code"] == code, list(required)],
                        duplicate_code="MODEL_MARKET_BATCH_DUPLICATE_FACTOR",
                        missing_code="MODEL_MARKET_BATCH_FACTORS_MISSING",
                    )
                except DataFetchError as preparation_error:
                    self._record_preparation_failure(
                        batch,
                        start_date,
                        end_date,
                        request_details=request_details,
                        error=preparation_error,
                    )
                    raise
                normalized_rows = self._rows(joined, volume_multiplier=100.0)
                prepared_rows[(code, start_date, end_date)] = normalized_rows
                batch_rows.extend(normalized_rows)
            self._record_preparation_success(
                batch,
                start_date,
                end_date,
                tuple(batch_rows),
                request_details=request_details,
            )
            self._prepared.update(prepared_rows)
            logger.info(
                "Model history prepared: source=%s assets=%d/%d",
                self._source,
                offset + len(batch),
                len(codes),
            )

    def prepare_target_session_history(
        self, asset_codes: tuple[str, ...], target_date: date
    ) -> None:
        """Use the same date-only provider request for full scopes and small quote gaps."""
        if any(_normalize_tushare_code(code) != code for code in asset_codes):
            raise ValueError("Invalid target-session history scope")
        self._prepared.clear()
        self._target_halts.clear()
        self._preparation_fetches.clear()
        if asset_codes:
            self._prepare_by_session(
                tuple(sorted(set(asset_codes))), target_date, target_date, (target_date,)
            )
            gaps = tuple(code for (code, _, _), rows in self._prepared.items() if not rows)
            if gaps:
                try:
                    proven = set(self.target_session_suspensions(gaps, target_date))
                except (DataFetchError, OSError, RuntimeError, TypeError, ValueError):
                    self._prepared.clear()
                    raise
                self._target_halts = {(code, target_date): code in proven for code in gaps}

    def _prepare_by_session(
        self,
        asset_codes: tuple[str, ...],
        start_date: date,
        end_date: date,
        days: tuple[date, ...] | None = None,
    ) -> bool:
        """Prepare exact session snapshots and filter rows to the frozen member scope."""
        exact_session = days is not None
        if days is None:
            days = self.trade_days(start_date, end_date)
        if not days:
            return False
        client = self._pro
        target_factory = self._target_daily_client_factory if exact_session else None
        daily_client = cast(_TushareProClient, target_factory()) if target_factory else client

        fetch = partial(
            fetch_tushare_price_session,
            daily=partial(self._call_with_retry, daily_client.daily),
            adj_factor=partial(self._call_with_retry, client.adj_factor),
        )

        session_rows: dict[tuple[str, date, date], list[ModelDailyBar]] = {}
        successful_sessions = 0
        with ThreadPoolExecutor(max_workers=4) as executor:
            sessions = map(fetch, days) if exact_session else executor.map(fetch, days)
            for day, daily, factors, failure in sessions:
                request_details: dict[str, object] = {
                    "provider_fetch_kind": "tushare_daily_adj_factor_session_batch",
                    "provider_trade_date": day.isoformat(),
                }
                if failure is not None:
                    endpoint, error = failure
                    request_details["provider_fetch_kind"] = f"tushare_{endpoint}_session_batch"
                    self._record_preparation_failure(
                        asset_codes,
                        day,
                        day,
                        request_details=request_details,
                        error=error,
                    )
                    continue
                try:
                    daily, factors = validate_price_session_frames(daily, factors, day)
                    capture = (
                        captured_daily_session(
                            daily,
                            provider_id=self._provider_id,
                            provider_name=self._provider_name,
                            day=day,
                        )
                        if target_factory
                        else None
                    )
                except DataFetchError as error:
                    self._record_preparation_failure(
                        asset_codes,
                        day,
                        day,
                        request_details=request_details,
                        error=error,
                    )
                    continue
                if daily.empty and factors.empty:
                    self._record_preparation_success(
                        asset_codes,
                        day,
                        day,
                        (),
                        request_details=request_details,
                        captured_session=capture,
                    )
                    successful_sessions += 1
                    continue
                daily_frame = (
                    daily.copy()
                    if not daily.empty
                    else pd.DataFrame(columns=["ts_code", "trade_date"])
                )
                daily_frame["ts_code"] = daily_frame["ts_code"].map(_normalize_tushare_code)
                daily_frame = daily_frame.loc[daily_frame["ts_code"].isin(asset_codes)]
                factor_frame = factors.reindex(
                    columns=["ts_code", "trade_date", "adj_factor"]
                ).copy()
                factor_frame["ts_code"] = factor_frame["ts_code"].map(_normalize_tushare_code)
                factor_frame = factor_frame.loc[factor_frame["ts_code"].isin(asset_codes)].copy()
                factor_frame["trade_date"] = pd.to_datetime(
                    factor_frame["trade_date"], format="%Y%m%d", errors="coerce"
                )
                factor_frame["adj_factor"] = pd.to_numeric(
                    factor_frame["adj_factor"], errors="coerce"
                )
                # Validate and join the entire filtered session once. A merge
                # per symbol would perform tens of thousands of joins per refresh.
                try:
                    current_rows: tuple[ModelDailyBar, ...] = ()
                    if not daily_frame.empty:
                        normalized = self._normalize_daily_frame(
                            daily_frame, requested_code=None, start_date=day, end_date=day
                        )
                        if (
                            len(normalized) != len(daily_frame)
                            or normalized.duplicated(["ts_code", "trade_date"]).any()
                        ):
                            raise DataFetchError(
                                "Invalid or duplicate price cannot be classified as a suspension",
                                code="MODEL_MARKET_SESSION_INVALID",
                            )
                        joined = join_daily_factor_rows(
                            normalized,
                            factor_frame,
                            duplicate_code="MODEL_MARKET_SESSION_DUPLICATE_FACTOR",
                            missing_code="MODEL_MARKET_SESSION_FACTORS_MISSING",
                        )
                        current_rows = self._rows(joined, volume_multiplier=100.0)
                except DataFetchError as error:
                    self._record_preparation_failure(
                        asset_codes, day, day, request_details=request_details, error=error
                    )
                    continue
                self._record_preparation_success(
                    asset_codes,
                    day,
                    day,
                    current_rows,
                    request_details=request_details,
                    captured_session=capture,
                )
                successful_sessions += 1
                for row in current_rows:
                    session_rows.setdefault((row.asset_code, start_date, end_date), []).append(row)
                logger.info("Model market session prepared: %s %s", self._source, day)
        if successful_sessions != len(days):
            raise DataFetchError(
                "Provider returned an incomplete set of daily preparation sessions",
                code="MODEL_MARKET_SESSION_INCOMPLETE",
            )
        for asset_code in asset_codes:
            rows = session_rows.get((asset_code, start_date, end_date), [])
            self._prepared[(asset_code, start_date, end_date)] = tuple(
                sorted(rows, key=lambda row: row.trade_date)
            )
        return True

    def has_prepared_model_history(self, asset_code: str, start_date: date, end_date: date) -> bool:
        """Report whether this exact preparation window is in the private cache."""

        return (asset_code, start_date, end_date) in self._prepared

    def drain_model_history_prepared_fetches(
        self,
    ) -> tuple[ModelHistoryPreparedFetch, ...]:
        """Drain normalized provider responses before service validation and persistence."""

        fetches = tuple(self._preparation_fetches)
        self._preparation_fetches.clear()
        return fetches

    def _record_preparation_success(
        self,
        asset_codes: tuple[str, ...],
        start_date: date,
        end_date: date,
        rows: tuple[ModelDailyBar, ...],
        *,
        request_details: dict[str, object],
        captured_session: CapturedPriceSession | None = None,
    ) -> None:
        """Stage one normalized provider response for service validation and atomic storage."""

        self._preparation_fetches.append(
            ModelHistoryPreparedFetch(
                asset_codes=tuple(sorted(set(asset_codes))),
                start_date=start_date,
                end_date=end_date,
                rows=rows,
                request_details=request_details,
                captured_session=captured_session,
            )
        )

    def _record_preparation_failure(
        self,
        asset_codes: tuple[str, ...],
        start_date: date,
        end_date: date,
        *,
        request_details: dict[str, object],
        error: BaseException,
    ) -> None:
        """Persist one stable failure audit for an actual provider fetch attempt."""

        audit = self._history_fetch_audit
        if audit is None:
            return
        provider_id = self._provider_id
        if provider_id is None:
            raise DataFetchError(
                "Configured model-history provider identity is missing",
                code="MODEL_MARKET_AUDIT_PROVIDER_ID_MISSING",
            )
        audit.record_model_history_fetch_failure(
            provider_id=provider_id,
            asset_codes=asset_codes,
            start_date=start_date,
            end_date=end_date,
            error=error,
            request_details=request_details,
        )

    def index_history(
        self, asset_code: str, start_date: date, end_date: date
    ) -> tuple[ModelDailyBar, ...]:
        """Fetch index observations without stock corporate-action adjustment."""
        return self._rows(
            self._fetch_index_daily(asset_code, start_date, end_date), volume_multiplier=100.0
        )

    def trade_days(self, start_date: date, end_date: date) -> tuple[date, ...]:
        """Read the exchange calendar without manufacturing weekdays."""
        return tuple(sorted(set(self._fetch_trade_days(start_date, end_date))))

    def trading_calendar_evidence(
        self, start_date: date, end_date: date
    ) -> TradingCalendarEvidence:
        """Fetch every calendar member and reject truncated or conflicting coverage."""

        if start_date > end_date:
            raise ValueError("Trading calendar start_date must not exceed end_date")
        frame = self._call_with_retry(
            self._pro.trade_cal,
            exchange="SSE",
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
        )
        if frame is None or frame.empty or not {"cal_date", "is_open"}.issubset(frame.columns):
            raise DataFetchError(
                "Trading calendar schema is incomplete",
                code="MODEL_MARKET_CALENDAR_SCHEMA_INVALID",
            )
        states: dict[date, bool] = {}
        for row in frame.to_dict("records"):
            row_exchange = row.get("exchange")
            if row_exchange is not None and row_exchange != "SSE":
                raise DataFetchError(
                    "Trading calendar response exchange does not match the SSE request",
                    code="MODEL_MARKET_CALENDAR_EXCHANGE_MISMATCH",
                )
            parsed = pd.to_datetime(row.get("cal_date"), format="%Y%m%d", errors="coerce")
            if pd.isna(parsed):
                raise DataFetchError(
                    "Trading calendar date is invalid",
                    code="MODEL_MARKET_CALENDAR_SCHEMA_INVALID",
                )
            calendar_date = parsed.date()
            if not start_date <= calendar_date <= end_date:
                continue
            state_value = row.get("is_open")
            raw_state = "" if state_value is None else str(state_value).strip().lower()
            if raw_state not in {"0", "0.0", "false", "1", "1.0", "true"}:
                raise DataFetchError(
                    "Trading calendar state is invalid",
                    code="MODEL_MARKET_CALENDAR_SCHEMA_INVALID",
                )
            is_open = raw_state in {"1", "1.0", "true"}
            if calendar_date in states and states[calendar_date] != is_open:
                raise DataFetchError(
                    "Trading calendar contains conflicting states",
                    code="MODEL_MARKET_CALENDAR_CONFLICT",
                )
            states[calendar_date] = is_open
        expected_dates: set[date] = set()
        current = start_date
        while current <= end_date:
            expected_dates.add(current)
            current += timedelta(days=1)
        if set(states) != expected_dates:
            raise DataFetchError(
                "Trading calendar coverage is incomplete",
                code="MODEL_MARKET_CALENDAR_COVERAGE_INCOMPLETE",
            )
        return TradingCalendarEvidence(
            coverage_start=start_date,
            coverage_end=end_date,
            open_sessions=tuple(day for day in sorted(states) if states[day]),
            source=self._source,
            observed_at=datetime.now(UTC),
        )

    def target_session_suspensions(
        self, asset_codes: tuple[str, ...], target_date: date
    ) -> tuple[str, ...]:
        """Read one unfiltered suspension batch and retain only exact full-day evidence."""
        if not asset_codes:
            return ()
        if asset_codes != tuple(sorted(set(asset_codes))) or any(
            _normalize_tushare_code(code) != code for code in asset_codes
        ):
            raise ValueError("Invalid target-session suspension scope")
        day = target_date.strftime("%Y%m%d")
        try:
            frame = self._pro.suspend_d(
                ts_code=",".join(asset_codes),
                start_date=day,
                end_date=day,
                fields="ts_code,trade_date,suspend_type,suspend_timing",
            )
            proven = full_day_suspensions(
                frame, asset_codes, target_date, target_date, target_batch=True
            )
            return tuple(sorted(proven))
        except DataFetchError as error:
            details: dict[str, object] = {
                "provider_fetch_kind": "tushare_suspend_d_session_batch",
                "provider_trade_date": target_date.isoformat(),
            }
            self._record_preparation_failure(
                asset_codes, target_date, target_date, request_details=details, error=error
            )
            raise

    def suspended_days(self, asset_code: str, start_date: date, end_date: date) -> tuple[date, ...]:
        """Read exact-session evidence from the prepared batch or fetch historical dates."""
        if start_date == end_date and (asset_code, end_date) in self._target_halts:
            return (end_date,) if self._target_halts[(asset_code, end_date)] else ()
        frame = self._call_with_retry(
            self._pro.suspend_d,
            ts_code=asset_code,
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
        )
        return full_day_suspensions(frame, (asset_code,), start_date, end_date).get(asset_code, ())

    def index_members(self, index_code: str, target_date: date) -> tuple[str, ...]:
        """Read the latest effective snapshot, never a future constituent list."""
        return tuple(
            self._fetch_index_weight_members(
                universe=index_code, index_code=index_code, target_date=target_date
            )
        )

    def _rows(
        self, frame: PandasDataFrame, *, volume_multiplier: float
    ) -> tuple[ModelDailyBar, ...]:
        if frame is None or frame.empty:
            return ()
        rows: list[ModelDailyBar] = []
        for row in (
            frame.sort_values("trade_date")
            .drop_duplicates(["ts_code", "trade_date"], keep="last")
            .to_dict("records")
        ):
            rows.append(
                ModelDailyBar(
                    asset_code=str(row["ts_code"]),
                    trade_date=row["trade_date"].date(),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row["vol"]) * volume_multiplier,
                    change_percent=float(row["pct_chg"]),
                    adjustment_factor=safe_float(row.get("adj_factor")),
                    source=self._source,
                    amount=(
                        value * 1000.0
                        if (value := safe_float(row.get("amount"))) is not None
                        else None
                    ),
                )
            )
        return tuple(rows)

    def _fetch_trade_days(self, start_date: date, end_date: date) -> list[date]:
        df = self._call_with_retry(
            self._pro.trade_cal,
            exchange="SSE",
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
            is_open="1",
        )
        if df is None or df.empty:
            return []
        if "cal_date" not in df.columns:
            logger.warning("Invalid trade calendar schema returned by provider")
            return []
        normalized = df.copy()
        normalized["cal_date"] = pd.to_datetime(
            normalized["cal_date"],
            format="%Y%m%d",
            errors="coerce",
        )
        normalized = normalized.loc[
            normalized["cal_date"].notna()
            & (normalized["cal_date"] >= pd.Timestamp(start_date))
            & (normalized["cal_date"] <= pd.Timestamp(end_date))
        ]
        normalized = normalized.sort_values("cal_date")
        return [item.date() for item in normalized["cal_date"].tolist()]

    def _fetch_index_weight_members(
        self,
        *,
        universe: str,
        index_code: str,
        target_date: date,
    ) -> list[str]:
        """Fetch the latest effective constituents for one configured index."""
        try:
            frame = self._call_with_retry(
                self._pro.index_weight,
                index_code=index_code,
                start_date=(target_date - timedelta(days=140)).strftime("%Y%m%d"),
                end_date=target_date.strftime("%Y%m%d"),
            )
        except (PermissionError, TushareError):
            raise
        except Exception as exc:
            logger.warning(
                "Failed to fetch index_weight for %s: %s",
                universe,
                type(exc).__name__,
            )
            return []
        if frame is None or frame.empty:
            logger.warning("No index_weight returned for %s", universe)
            return []
        if not {"trade_date", "con_code"}.issubset(frame.columns):
            logger.warning("Invalid index_weight schema returned for %s", universe)
            return []

        normalized = frame.copy()
        normalized["trade_date"] = pd.to_datetime(
            normalized["trade_date"],
            format="%Y%m%d",
            errors="coerce",
        )
        normalized = normalized.loc[
            normalized["trade_date"].notna()
            & (normalized["trade_date"] <= pd.Timestamp(target_date))
        ]
        if normalized.empty:
            return []
        latest_weight_date = normalized["trade_date"].max()
        members = {
            code
            for raw_code in normalized.loc[
                normalized["trade_date"] == latest_weight_date,
                "con_code",
            ].tolist()
            if (code := _normalize_tushare_code(raw_code)) is not None
        }
        return sorted(members)

    def _fetch_stock_daily(
        self,
        stock_codes: list[str],
        start_date: date,
        end_date: date,
    ) -> PandasDataFrame:
        def fetch_one(ts_code: str) -> PandasDataFrame | None:
            try:
                df = self._call_with_retry(
                    self._pro.daily,
                    ts_code=ts_code,
                    start_date=start_date.strftime("%Y%m%d"),
                    end_date=end_date.strftime("%Y%m%d"),
                )
            except (PermissionError, TushareError):
                raise
            except Exception as exc:
                logger.warning(
                    "Failed to fetch daily for %s: %s",
                    ts_code,
                    type(exc).__name__,
                )
                raise DataFetchError(
                    "Provider failed to return daily history",
                    code="MODEL_MARKET_PROVIDER_FETCH_FAILED",
                ) from exc
            if df is None or df.empty:
                return None
            normalized = self._normalize_daily_frame(
                df,
                requested_code=ts_code,
                start_date=start_date,
                end_date=end_date,
            )
            if normalized.empty:
                return None
            return normalized

        rows = self._fetch_stock_frames(stock_codes, fetch_one)
        if not rows:
            return pd.DataFrame()
        return pd.concat(rows, ignore_index=True, sort=False)

    def _fetch_stock_adj_factor(
        self,
        stock_codes: list[str],
        start_date: date,
        end_date: date,
    ) -> PandasDataFrame:
        def fetch_one(ts_code: str) -> PandasDataFrame | None:
            try:
                df = self._call_with_retry(
                    self._pro.adj_factor,
                    ts_code=ts_code,
                    start_date=start_date.strftime("%Y%m%d"),
                    end_date=end_date.strftime("%Y%m%d"),
                )
            except (PermissionError, TushareError):
                raise
            except Exception as exc:
                logger.warning(
                    "Failed to fetch adj_factor for %s: %s",
                    ts_code,
                    type(exc).__name__,
                )
                raise DataFetchError(
                    "Provider failed to return adjustment history",
                    code="MODEL_MARKET_PROVIDER_FETCH_FAILED",
                ) from exc
            if df is None or df.empty:
                return None
            if not {"ts_code", "trade_date", "adj_factor"}.issubset(df.columns):
                logger.warning("Invalid adj_factor schema returned for %s", ts_code)
                return None
            normalized = df.copy()
            normalized["trade_date"] = pd.to_datetime(
                normalized["trade_date"],
                format="%Y%m%d",
                errors="coerce",
            )
            normalized["adj_factor"] = pd.to_numeric(
                normalized["adj_factor"],
                errors="coerce",
            )
            normalized["ts_code"] = normalized["ts_code"].map(_normalize_tushare_code)
            normalized = normalized.loc[
                normalized["trade_date"].notna()
                & (normalized["trade_date"] >= pd.Timestamp(start_date))
                & (normalized["trade_date"] <= pd.Timestamp(end_date))
                & (normalized["ts_code"] == ts_code)
                & np.isfinite(normalized["adj_factor"])
                & (normalized["adj_factor"] > 0)
            ]
            if normalized.empty:
                return None
            return normalized

        rows = self._fetch_stock_frames(stock_codes, fetch_one)
        if not rows:
            return pd.DataFrame(columns=["ts_code", "trade_date", "adj_factor"])
        return pd.concat(rows, ignore_index=True, sort=False)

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
            except (PermissionError, TushareError):
                stopped.set()
                raise

        worker_count = min(self._fetch_workers, len(stock_codes))
        if worker_count == 1:
            frames = [fetch_one(ts_code) for ts_code in stock_codes]
        else:
            with ThreadPoolExecutor(
                max_workers=worker_count,
                thread_name_prefix="qlib-tushare",
            ) as executor:
                frames = list(executor.map(fetch_unless_stopped, stock_codes))
        return [frame for frame in frames if frame is not None and not frame.empty]

    def _fetch_index_daily(
        self,
        index_code: str,
        start_date: date,
        end_date: date,
    ) -> PandasDataFrame:
        try:
            df = self._call_with_retry(
                self._pro.index_daily,
                ts_code=index_code,
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
            )
        except (PermissionError, TushareError):
            raise
        except Exception as exc:
            logger.warning(
                "Failed to fetch index_daily for %s: %s",
                index_code,
                type(exc).__name__,
            )
            return pd.DataFrame()
        if df is None or df.empty:
            return pd.DataFrame()
        return self._normalize_daily_frame(
            df,
            requested_code=index_code,
            start_date=start_date,
            end_date=end_date,
        )

    @staticmethod
    def _normalize_daily_frame(
        frame: PandasDataFrame,
        *,
        requested_code: str | None,
        start_date: date,
        end_date: date,
    ) -> PandasDataFrame:
        """Validate provider daily rows before they affect Qlib availability."""
        required_columns = {
            "ts_code",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "vol",
            "pct_chg",
        }
        if not required_columns.issubset(frame.columns):
            logger.warning("Invalid daily schema returned for %s", requested_code)
            return pd.DataFrame()

        normalized = frame.copy()
        normalized["ts_code"] = normalized["ts_code"].map(_normalize_tushare_code)
        normalized["trade_date"] = pd.to_datetime(
            normalized["trade_date"],
            format="%Y%m%d",
            errors="coerce",
        )
        numeric_columns = ["open", "high", "low", "close", "vol", "pct_chg"]
        for column in numeric_columns:
            normalized[column] = pd.to_numeric(normalized[column], errors="coerce")

        finite_prices = np.isfinite(normalized[["open", "high", "low", "close"]]).all(axis=1)
        valid_prices = (
            finite_prices
            & (normalized[["open", "high", "low", "close"]] > 0).all(axis=1)
            & (normalized["high"] >= normalized[["open", "low", "close"]].max(axis=1))
            & (normalized["low"] <= normalized[["open", "high", "close"]].min(axis=1))
        )
        valid_volume = np.isfinite(normalized["vol"]) & (normalized["vol"] >= 0)
        valid_change = np.isfinite(normalized["pct_chg"])
        return normalized.loc[
            normalized["trade_date"].notna()
            & (normalized["trade_date"] >= pd.Timestamp(start_date))
            & (normalized["trade_date"] <= pd.Timestamp(end_date))
            & (
                normalized["ts_code"].notna()
                if requested_code is None
                else normalized["ts_code"] == requested_code
            )
            & valid_prices
            & valid_volume
            & valid_change
        ].copy()

    @staticmethod
    def _call_with_retry(
        func: Callable[..., _T],
        /,
        *args: object,
        retries: int = 3,
        delay_seconds: float = 0.6,
        **kwargs: object,
    ) -> _T:
        if isinstance(retries, bool) or retries <= 0:
            raise ValueError("retries must be a positive integer")
        if not math.isfinite(delay_seconds) or delay_seconds < 0:
            raise ValueError("delay_seconds must be finite and non-negative")
        last_error: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                return func(*args, **kwargs)
            except (PermissionError, TushareError):
                raise
            except DataFetchError as exc:
                # The routed provider transport already spent its shared
                # direct/fallback budget.  Retrying here would multiply the
                # egress attempts and could rotate a route twice.
                if str(getattr(exc, "code", "")).startswith("EGRESS_"):
                    raise
                last_error = exc
                if attempt >= retries:
                    break
                time.sleep(delay_seconds * attempt)
            except Exception as exc:  # noqa: BLE001
                if "token daily limit exceeded" in str(exc).casefold():
                    raise TushareError(
                        "Tushare daily quota exhausted; refresh blocked",
                        code="TUSHARE_DAILY_QUOTA_EXHAUSTED",
                    ) from exc
                last_error = exc
                if attempt >= retries:
                    break
                time.sleep(delay_seconds * attempt)
        if last_error is not None:
            raise last_error
        raise RuntimeError("unexpected retry state")
