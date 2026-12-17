"""Unified provider adapters for Data Center Phase 3.

These adapters wrap existing module-specific gateways/adapters and expose
standardized data_center domain entities only.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from time import sleep
from typing import Any, cast
from uuid import UUID

import requests

from apps.data_center.akshare_financial_capture_composition import (
    AKSHARE_FINANCIAL_DATASET_KEY,
    MAX_AKSHARE_FINANCIAL_PAGE_SIZE,
    AkshareFinancialArtifactPair,
    AkshareFinancialCaptureGateway,
    build_akshare_financial_capture_gateway,
)
from apps.data_center.application.egress_service import get_egress_transport
from apps.data_center.application.market_calendar import load_open_cn_market_sessions
from apps.data_center.application.model_market_data import ModelHistoryFetchAuditPort
from apps.data_center.domain.entities import (
    CapitalFlowFact,
    FinancialFact,
    FundNavFact,
    MacroFact,
    NewsFact,
    PriceBar,
    QuoteSnapshot,
    SectorMembershipFact,
    ValuationFact,
)
from apps.data_center.domain.enums import (
    DataQualityStatus,
)
from apps.data_center.domain.financial_source_evidence import (
    FinancialFactDecisionEvidence,
    FinancialFactSourceEvidence,
)
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.model_market_data import ModelMarketDataPort
from apps.data_center.domain.rules import normalize_asset_code
from apps.data_center.infrastructure._provider_adapter_base import (
    BaseUnifiedProviderAdapter,
    _ensure_aware,
    _fetch_macro_points,
    _first_present,
    _period_type_from_period_end,
    _request_error_is_permission_denied,
    _safe_date,
    _score_market_news_sentiment,
    _valuation_period,
)
from apps.data_center.infrastructure.akshare_model_market_source import (
    AkshareModelMarketSource,
    _EgressHistoryTransport,
)
from apps.data_center.infrastructure.financial_response_capture import decode_json_bytes
from apps.data_center.infrastructure.financial_source_time_matchers import (
    AKSHARE_PROVIDER_NAME,
    AkshareNoticeDateSourceTimeMatcher,
    akshare_notice_date_match_contract,
)
from apps.data_center.infrastructure.legacy_sdk_bridge import get_akshare_module
from apps.data_center.infrastructure.macro_sources import AKShareAdapter
from apps.data_center.infrastructure.sse_investor_accounts import fetch_investor_account_facts
from core.exceptions import DataFetchError
from shared.numeric import safe_float

from .provider_quote_snapshot_mapping import (
    optional_quote_change_pct_candidate,
    optional_quote_source_extra,
    quote_source,
)
from .provider_runtime_context import _deployment_region as _deployment_region

logger = logging.getLogger(__name__)


_A_SHARE_BEHAVIOR_CODES = frozenset(
    {
        "CN_A_ADVANCE_COUNT",
        "CN_A_DECLINE_COUNT",
        "CN_A_LIMIT_UP_COUNT",
        "CN_A_LIMIT_DOWN_COUNT",
    }
)


class AkshareUnifiedProviderAdapter(BaseUnifiedProviderAdapter):
    """Standardized AKShare provider wrapper."""

    def model_market_source(
        self,
        *,
        tolerance: float,
        history_fetch_audit: ModelHistoryFetchAuditPort | None = None,
    ) -> ModelMarketDataPort:
        """Expose typed raw-price and corporate-action observations."""
        transport = get_egress_transport()
        history_transport = (
            cast(_EgressHistoryTransport, transport)
            if callable(getattr(transport, "fetch_eastmoney_history", None))
            else None
        )
        return AkshareModelMarketSource(
            get_akshare_module(),
            source=self.provider_source(),
            tolerance=tolerance,
            transport=history_transport,
            provider_id=self._config.id,
            deployment_region=_deployment_region(),
        )

    def fetch_macro_series(
        self,
        indicator_code: str,
        start_date: date,
        end_date: date,
    ) -> list[MacroFact]:
        if indicator_code == "CN_A_TOTAL_TURNOVER":
            return self._fetch_market_turnover(start_date, end_date)
        if indicator_code == "CN_A_MARGIN_BALANCE":
            return self._fetch_margin_balance(start_date, end_date)
        if indicator_code in {"CN_A_ETF_NET_FLOW", "CN_A_ETF_NET_FLOW_MAIN"}:
            return self._fetch_etf_net_flow(start_date, end_date, indicator_code=indicator_code)
        if indicator_code == "CN_A_ETF_SIZE_FLOW":
            return []
        if indicator_code == "CN_A_NEW_INVESTOR_ACCOUNTS":
            return fetch_investor_account_facts(
                start_date=start_date,
                end_date=end_date,
                provider_source=self.provider_source(),
                provider_name=self.provider_name(),
            )
        if indicator_code in _A_SHARE_BEHAVIOR_CODES:
            return self._fetch_a_share_behavior(indicator_code, start_date, end_date)

        adapter = AKShareAdapter()
        points = _fetch_macro_points(adapter, indicator_code, start_date, end_date)
        results: list[MacroFact] = []
        for point in points:
            observed_at = getattr(point, "observed_at", None)
            if observed_at is None:
                continue
            results.append(
                MacroFact(
                    indicator_code=indicator_code,
                    reporting_period=observed_at,
                    value=float(point.value),
                    unit=getattr(point, "unit", "") or "",
                    source=self.provider_source(),
                    published_at=getattr(point, "published_at", None),
                    quality=DataQualityStatus.VALID,
                    extra=self._provider_extra(
                        {
                            "original_unit": getattr(point, "original_unit", "")
                            or getattr(point, "unit", "")
                            or "",
                        }
                    ),
                )
            )
        return results

    def _fetch_a_share_behavior(
        self,
        indicator_code: str,
        start_date: date,
        end_date: date,
    ) -> list[MacroFact]:
        """Fetch one observed A-share breadth or price-limit count without zero filling."""

        from apps.data_center.infrastructure.legacy_sdk_bridge import get_akshare_module

        if indicator_code in {"CN_A_ADVANCE_COUNT", "CN_A_DECLINE_COUNT"}:
            observed_at = date.today()
            if observed_at < start_date or observed_at > end_date:
                return []
            try:
                frame = get_akshare_module().stock_zh_a_spot_em()
            except Exception as exc:
                logger.warning("AKShare A-share breadth fetch failed closed: %s", exc)
                return []
            if frame is None or frame.empty:
                return []
            changes = [
                value
                for row in frame.to_dict("records")
                if "ST" not in str(_first_present(row, "名称", "name") or "").upper()
                and (value := safe_float(_first_present(row, "涨跌幅", "change_pct"))) is not None
            ]
            if not changes:
                return []
            if indicator_code == "CN_A_ADVANCE_COUNT":
                value = sum(1 for change in changes if change > 0)
                aggregation = "akshare_a_share_spot_non_st_positive_change_count"
            else:
                value = sum(1 for change in changes if change < 0)
                aggregation = "akshare_a_share_spot_non_st_negative_change_count"
        else:
            observed_at = end_date
            try:
                ak = get_akshare_module()
                if indicator_code == "CN_A_LIMIT_UP_COUNT":
                    frame = ak.stock_zt_pool_em(date=observed_at.strftime("%Y%m%d"))
                    aggregation = "akshare_limit_up_pool_non_st_row_count"
                else:
                    frame = ak.stock_zt_pool_dtgc_em(date=observed_at.strftime("%Y%m%d"))
                    aggregation = "akshare_limit_down_pool_non_st_row_count"
            except Exception as exc:
                logger.warning("AKShare A-share price-limit pool fetch failed closed: %s", exc)
                return []
            if frame is None or frame.empty:
                return []
            rows: list[dict[str, Any]] = []
            for row in frame.to_dict("records"):
                raw_name = _first_present(row, "名称", "name")
                name = "" if raw_name is None else str(raw_name).strip()
                if not name or name.lower() == "nan" or "ST" in name.upper():
                    continue
                rows.append(row)
            if not rows:
                return []
            value = len(rows)

        return [
            MacroFact(
                indicator_code=indicator_code,
                reporting_period=observed_at,
                value=float(value),
                unit="家",
                source=self.provider_source(),
                published_at=observed_at,
                quality=DataQualityStatus.VALID,
                extra=self._provider_extra(
                    {
                        "aggregation": aggregation,
                        "market_scope": "a_share_non_st",
                        "original_unit": "家",
                    }
                ),
            )
        ]

    def _fetch_market_turnover(
        self,
        start_date: date,
        end_date: date,
    ) -> list[MacroFact]:
        """Fetch official SH/SZ A-share turnover totals through AKShare."""
        from apps.data_center.infrastructure.legacy_sdk_bridge import get_akshare_module

        rows_by_date: dict[date, float] = {}
        try:
            ak = get_akshare_module()
            current_date = start_date
            while current_date <= end_date:
                date_text = current_date.strftime("%Y%m%d")
                sh_df = ak.stock_sse_deal_daily(date=date_text)
                sz_df = ak.stock_szse_summary(date=date_text)

                sh_amount = 0.0
                if sh_df is not None and not sh_df.empty:
                    amount_rows = sh_df[sh_df["单日情况"].astype(str) == "成交金额"]
                    if not amount_rows.empty:
                        amount_row = amount_rows.iloc[0]
                        sh_amount = (
                            sum(
                                value or 0.0
                                for value in (
                                    safe_float(amount_row.get("主板A")),
                                    safe_float(amount_row.get("科创板")),
                                )
                            )
                            * 100_000_000.0
                        )

                sz_amount = 0.0
                if sz_df is not None and not sz_df.empty:
                    for row in sz_df.to_dict("records"):
                        category = str(row.get("证券类别") or "")
                        if "A股" not in category and category != "中小板":
                            continue
                        amount = safe_float(row.get("成交金额"))
                        if amount is not None:
                            sz_amount += amount

                if sh_amount > 0.0 and sz_amount > 0.0:
                    rows_by_date[current_date] = sh_amount + sz_amount
                current_date += timedelta(days=1)
        except Exception as exc:
            logger.warning("AKShare official-market turnover fetch failed closed: %s", exc)
            return []

        if not rows_by_date:
            return []

        return [
            MacroFact(
                indicator_code="CN_A_TOTAL_TURNOVER",
                reporting_period=observed_at,
                value=value,
                unit="元",
                source=self.provider_source(),
                quality=DataQualityStatus.VALID,
                extra=self._provider_extra(
                    {
                        "aggregation": "sse_a_share_plus_szse_a_share_official_summary",
                        "original_unit": "元",
                    }
                ),
            )
            for observed_at, value in sorted(rows_by_date.items())
        ]

    def _fetch_margin_balance(
        self,
        start_date: date,
        end_date: date,
    ) -> list[MacroFact]:
        """Fetch total A-share margin balance by summing SH and SZ market rows."""

        from apps.data_center.infrastructure.legacy_sdk_bridge import get_akshare_module

        ak = get_akshare_module()
        sh_df = ak.macro_china_market_margin_sh()
        sz_df = ak.macro_china_market_margin_sz()
        rows_by_date: dict[date, float] = {}

        for df in (sh_df, sz_df):
            if df is None or df.empty:
                continue
            for row in df.to_dict("records"):
                observed_at = _safe_date(_first_present(row, "日期", "date"))
                if observed_at is None or observed_at < start_date or observed_at > end_date:
                    continue
                value = safe_float(_first_present(row, "融资余额"))
                if value is None:
                    continue
                rows_by_date[observed_at] = rows_by_date.get(observed_at, 0.0) + value

        return [
            MacroFact(
                indicator_code="CN_A_MARGIN_BALANCE",
                reporting_period=observed_at,
                value=value,
                unit="元",
                source=self.provider_source(),
                quality=DataQualityStatus.VALID,
                extra=self._provider_extra({"proxy": "sh_margin_plus_sz_margin"}),
            )
            for observed_at, value in sorted(rows_by_date.items())
        ]

    def _fetch_etf_net_flow(
        self,
        start_date: date,
        end_date: date,
        *,
        indicator_code: str = "CN_A_ETF_NET_FLOW",
    ) -> list[MacroFact]:
        """Fetch market-wide ETF net flow from the latest ETF spot snapshot."""

        from apps.data_center.infrastructure.gateways.akshare_eastmoney_gateway import (
            _eastmoney_direct_network,
        )
        from apps.data_center.infrastructure.legacy_sdk_bridge import get_akshare_module

        records: list[dict[str, Any]] = []
        proxy_name = "fund_etf_spot_em"
        try:
            ak = get_akshare_module()
            with _eastmoney_direct_network():
                df = ak.fund_etf_spot_em()
            if df is not None and not df.empty:
                records = df.to_dict("records")
        except (ConnectionError, OSError, RuntimeError, TimeoutError, TypeError, ValueError) as exc:
            logger.warning("AKShare ETF spot fetch failed, trying EastMoney direct: %s", exc)

        if not records:
            records = self._fetch_etf_spot_records_direct()
            proxy_name = "eastmoney_clist_get"

        if not records:
            return []

        observed_at: date | None = None
        total_flow = 0.0
        for row in records:
            current_date = _safe_date(_first_present(row, "数据日期", "f297"))
            if current_date is None:
                continue
            observed_at = current_date if observed_at is None else max(observed_at, current_date)
            flow = safe_float(_first_present(row, "主力净流入-净额", "f62"))
            if flow is not None:
                total_flow += flow

        if observed_at is None or observed_at < start_date or observed_at > end_date:
            return []

        return [
            MacroFact(
                indicator_code=indicator_code,
                reporting_period=observed_at,
                value=total_flow,
                unit="元",
                source=self.provider_source(),
                quality=DataQualityStatus.VALID,
                extra=self._provider_extra({"proxy": proxy_name}),
            )
        ]

    def _fetch_etf_spot_records_direct(self) -> list[dict[str, Any]]:
        """Fetch ETF spot rows directly from EastMoney when AKShare is unavailable."""

        urls = (
            "https://88.push2.eastmoney.com/api/qt/clist/get",
            "https://82.push2.eastmoney.com/api/qt/clist/get",
            "https://push2.eastmoney.com/api/qt/clist/get",
        )
        base_params = {
            "po": "1",
            "np": "1",
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": "2",
            "invt": "2",
            "wbp2u": "|0|0|0|web",
            "fid": "f12",
            "fs": "b:MK0021,b:MK0022,b:MK0023,b:MK0024,b:MK0827",
            "fields": "f12,f14,f62,f297,f124",
            "pz": "500",
        }
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
            ),
            "Referer": "https://quote.eastmoney.com/center/gridlist.html",
            "Accept": "application/json,text/plain,*/*",
        }

        def _fetch_pages(url: str) -> list[dict[str, Any]]:
            page = 1
            records: list[dict[str, Any]] = []
            total: int | None = None
            while total is None or len(records) < total:
                params = {**base_params, "pn": str(page)}
                response = requests.get(url, params=params, headers=headers, timeout=10)
                response.raise_for_status()
                payload = response.json()
                data = payload.get("data") or {}
                diff = data.get("diff") or []
                if not isinstance(diff, list) or not diff:
                    break
                if total is None:
                    try:
                        total = int(data.get("total") or len(diff))
                    except (TypeError, ValueError):
                        total = len(diff)
                records.extend([row for row in diff if isinstance(row, dict)])
                page += 1
            return records

        def _fetch_with_retries() -> list[dict[str, Any]]:
            last_error: requests.RequestException | None = None
            for attempt in range(1, 4):
                for url in urls:
                    try:
                        records = _fetch_pages(url)
                        if records:
                            return records
                    except requests.RequestException as exc:
                        last_error = exc
                        logger.warning(
                            "EastMoney ETF direct fetch failed: url=%s attempt=%d error=%s",
                            url,
                            attempt,
                            exc,
                        )
                        if _request_error_is_permission_denied(exc):
                            raise
                if attempt < 3:
                    sleep(1.5 * attempt)
            if last_error is not None:
                raise last_error
            return []

        try:
            return _fetch_with_retries()
        except requests.RequestException as exc:
            if _request_error_is_permission_denied(exc):
                raise ConnectionError(str(exc)) from exc
            logger.warning(
                "EastMoney ETF direct fetch exhausted default network, retrying without proxy: %s",
                exc,
            )

        from apps.data_center.infrastructure.gateways.akshare_eastmoney_gateway import (
            _eastmoney_direct_network,
        )

        try:
            with _eastmoney_direct_network():
                return _fetch_with_retries()
        except requests.RequestException as exc:
            raise ConnectionError(str(exc)) from exc

    def fetch_price_history(
        self,
        asset_code: str,
        start_date: date,
        end_date: date,
    ) -> list[PriceBar]:
        """Preserve gateway adjustment and canonical units in stored price history."""
        from apps.data_center.infrastructure.gateways.akshare_eastmoney_gateway import (
            AKShareEastMoneyGateway,
        )

        gateway = AKShareEastMoneyGateway()
        canonical_asset_code = normalize_asset_code(asset_code, "akshare")
        bars = gateway.get_historical_prices(
            asset_code=canonical_asset_code,
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
        )
        return [
            PriceBar(
                asset_code=canonical_asset_code,
                bar_date=bar.trade_date,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=float(bar.volume) if bar.volume is not None else None,
                amount=bar.amount,
                source=str(getattr(bar, "source", "") or self.provider_source()).strip(),
                adjustment=bar.adjustment,
            )
            for bar in bars
        ]

    def fetch_quote_snapshots(self, asset_codes: list[str]) -> list[QuoteSnapshot]:
        """Fetch current quotes through the configured primary and checked fallback."""

        from apps.data_center.infrastructure.gateways.akshare_eastmoney_gateway import (
            AKShareEastMoneyGateway,
        )
        from apps.data_center.infrastructure.gateways.tencent_gateway import TencentGateway

        gateway = AKShareEastMoneyGateway()
        quotes = gateway.get_quote_snapshots(asset_codes)
        requested = {normalize_asset_code(code, "akshare") for code in asset_codes}
        primary_by_code = {
            normalize_asset_code(quote.stock_code, "akshare"): quote for quote in quotes
        }
        missing = requested - set(primary_by_code)
        if missing:
            fallback_quotes = TencentGateway().get_quote_snapshots(asset_codes)
            fallback_by_code = {
                normalize_asset_code(quote.stock_code, "tencent"): quote
                for quote in fallback_quotes
            }
            overlap = set(primary_by_code) & set(fallback_by_code)
            consistent = bool(overlap) and all(
                abs(float(primary_by_code[code].price) - float(fallback_by_code[code].price))
                / max(abs(float(primary_by_code[code].price)), 1e-12)
                <= 0.01
                for code in overlap
            )
            if consistent:
                quotes.extend(
                    fallback_by_code[code] for code in sorted(missing & set(fallback_by_code))
                )
            else:
                logger.warning(
                    "AKShare quote fallback rejected: missing=%d overlap=%d consistency=%s",
                    len(missing),
                    len(overlap),
                    consistent,
                )
        return [
            QuoteSnapshot(
                asset_code=normalize_asset_code(quote.stock_code, "akshare"),
                snapshot_at=_ensure_aware(quote.observed_at),
                fetched_at=_ensure_aware(quote.fetched_at),
                current_price=float(quote.price),
                source=quote_source(quote, self.provider_source()),
                open=safe_float(quote.open),
                high=safe_float(quote.high),
                low=safe_float(quote.low),
                prev_close=safe_float(quote.pre_close),
                volume=float(quote.volume) if quote.volume is not None else None,
                amount=safe_float(quote.amount),
                change_pct_candidate=optional_quote_change_pct_candidate(
                    quote, provider_source=quote_source(quote, self.provider_source())
                ),
                extra=self._provider_extra(
                    {
                        **optional_quote_source_extra(quote),
                        "observation_contract": "batch_quote_snapshot",
                    }
                ),
            )
            for quote in quotes
            if quote.observed_at is not None
        ]

    def fetch_quote_snapshots_for_session(
        self,
        asset_codes: list[str],
        target_trade_date: date,
    ) -> list[QuoteSnapshot]:
        """Return only provider-observed quotes from the requested China-market session."""

        return [
            quote
            for quote in self.fetch_quote_snapshots(asset_codes)
            if cn_market_date_from_observation(quote.snapshot_at) == target_trade_date
        ]

    def fetch_fund_nav(
        self,
        fund_code: str,
        start_date: date,
        end_date: date,
    ) -> list[FundNavFact]:
        from inspect import Parameter, signature

        ak = get_akshare_module()
        normalized_code = fund_code.split(".")[0]
        fetcher = getattr(ak, "fund_open_fund_info_em", None)
        if fetcher is None:
            return []
        try:
            parameters = signature(fetcher).parameters
        except (TypeError, ValueError) as exc:
            logger.warning("AKShare NAV callable signature is unavailable")
            raise DataFetchError(
                "AKShare NAV signature unavailable", code="AKSHARE_NAV_SIGNATURE_INVALID"
            ) from exc
        if "symbol" in parameters:
            code_parameter = "symbol"
        elif "fund" in parameters:
            code_parameter = "fund"
        elif any(p.kind == Parameter.VAR_KEYWORD for p in parameters.values()):
            code_parameter = "symbol"
        else:
            logger.warning("AKShare NAV callable signature is unsupported")
            raise DataFetchError(
                "AKShare NAV signature unsupported", code="AKSHARE_NAV_SIGNATURE_INVALID"
            )
        df = fetcher(**{code_parameter: normalized_code, "indicator": "单位净值走势"})
        if df is None or df.empty:
            return []

        facts: list[FundNavFact] = []
        for row in df.to_dict("records"):
            nav_date = _first_present(row, "nav_date", "净值日期", "日期")
            if nav_date is None:
                continue
            nav_date = nav_date.date() if hasattr(nav_date, "date") else nav_date
            if nav_date < start_date or nav_date > end_date:
                continue
            facts.append(
                FundNavFact(
                    fund_code=fund_code,
                    nav_date=nav_date,
                    nav=float(_first_present(row, "unit_nav", "单位净值", "净值")),
                    acc_nav=safe_float(_first_present(row, "accum_nav", "累计净值")),
                    source=self.provider_source(),
                    extra=self._provider_extra(),
                )
            )
        return facts

    def fetch_financials_for_announcement_date(
        self,
        asset_code: str,
        announcement_date: date,
        periods: int = 8,
        *,
        capture_gateway: AkshareFinancialCaptureGateway | None = None,
        run_id: UUID | None = None,
    ) -> list[FinancialFact]:
        """Return one asset/date slice only after dual-body evidence is complete.

        This explicit path captures and retains exact provider bytes twice,
        reads both retained bodies back, and constructs a date-only witness for
        every returned financial row before exposing any facts to a caller.
        It is intentionally not a fallback to the legacy DataFrame endpoint.
        """

        if (
            self._config.source_type != AKSHARE_PROVIDER_NAME
            or self._config.is_active is not True
            or self._config.id is None
            or isinstance(self._config.id, bool)
            or self._config.id <= 0
        ):
            raise DataFetchError(
                "AKShare financial provider row is not active or correctly identified",
                code="AKSHARE_FINANCIAL_PROVIDER_IDENTITY_INVALID",
            )
        if (
            isinstance(periods, bool)
            or not isinstance(periods, int)
            or not 1 <= periods <= MAX_AKSHARE_FINANCIAL_PAGE_SIZE
        ):
            raise DataFetchError(
                "AKShare financial page size is outside the governed bound",
                code="AKSHARE_FINANCIAL_CAPTURE_INVALID",
            )
        if isinstance(announcement_date, datetime) or not isinstance(announcement_date, date):
            raise DataFetchError(
                "AKShare announcement date must be a calendar date",
                code="AKSHARE_FINANCIAL_CAPTURE_INVALID",
            )

        canonical_asset_code = normalize_asset_code(asset_code, AKSHARE_PROVIDER_NAME)
        gateway = capture_gateway or build_akshare_financial_capture_gateway(
            self._config,
            deployment_region=_deployment_region(),
        )
        if run_id is None:
            pair = gateway.capture_and_retain(
                asset_code=canonical_asset_code,
                period_limit=periods,
                announcement_date=announcement_date,
            )
        else:
            pair = gateway.capture_and_retain(
                asset_code=canonical_asset_code,
                period_limit=periods,
                announcement_date=announcement_date,
                run_id=run_id,
            )
        self._require_pair_provider_identity(pair)
        financial_body, source_time_body = gateway.read_retained_bodies(
            pair,
            expected_run_id=run_id,
        )
        return self._facts_from_retained_pair(
            pair=pair,
            financial_body=financial_body,
            source_time_body=source_time_body,
            asset_code=canonical_asset_code,
            announcement_date=announcement_date,
        )

    def _require_pair_provider_identity(self, pair: AkshareFinancialArtifactPair) -> None:
        """Require both retained audits to name this configured provider row."""

        financial_link = pair.financial.audit.extra.get("financial_response_artifact")
        source_time_link = pair.source_time.audit.extra.get("financial_source_time_artifact")
        provider_id = self._config.id
        if (
            not isinstance(financial_link, Mapping)
            or not isinstance(source_time_link, Mapping)
            or isinstance(provider_id, bool)
            or not isinstance(provider_id, int)
            or financial_link.get("provider_id") != provider_id
            or source_time_link.get("provider_id") != provider_id
        ):
            raise DataFetchError(
                "AKShare retained artifacts are not bound to the configured provider row",
                code="AKSHARE_FINANCIAL_PROVIDER_IDENTITY_INVALID",
            )

    def _facts_from_retained_pair(
        self,
        *,
        pair: AkshareFinancialArtifactPair,
        financial_body: bytes,
        source_time_body: bytes,
        asset_code: str,
        announcement_date: date,
    ) -> list[FinancialFact]:
        """Parse one retained EastMoney response and bind each fact to a witness."""

        financial_reference = pair.financial.reference
        request_scope = financial_reference.evidence.request_scope
        source_time_reference = pair.source_time.reference
        if (
            request_scope.provider_name != AKSHARE_PROVIDER_NAME
            or request_scope.dataset_key != AKSHARE_FINANCIAL_DATASET_KEY
            or request_scope.asset_code != asset_code
            or source_time_reference.requested_asset_code != asset_code
            or source_time_reference.requested_announcement_date != announcement_date
            or source_time_reference.provider_name != AKSHARE_PROVIDER_NAME
        ):
            raise DataFetchError(
                "AKShare retained financial evidence does not match the requested dimensions",
                code="AKSHARE_FINANCIAL_FACT_EVIDENCE_INVALID",
            )
        try:
            rows = _akshare_main_financial_rows(financial_body)
            matcher = AkshareNoticeDateSourceTimeMatcher()
            contract = akshare_notice_date_match_contract()
            facts: list[FinancialFact] = []
            seen_row_ids: set[str] = set()
            for row in rows:
                row_asset_code = row.get("SECUCODE")
                period_end = _strict_akshare_calendar_date(row.get("REPORT_DATE"))
                row_announcement_date = _strict_akshare_calendar_date(row.get("NOTICE_DATE"))
                if (
                    row_asset_code != asset_code
                    or period_end is None
                    or row_announcement_date != announcement_date
                ):
                    raise ValueError("AKShare returned a row outside the requested asset/date")
                native_row_id = _akshare_financial_native_row_id(
                    asset_code=asset_code,
                    period_end=period_end,
                    announcement_date=row_announcement_date,
                )
                if native_row_id in seen_row_ids:
                    raise ValueError("AKShare financial response contains duplicate native rows")
                seen_row_ids.add(native_row_id)
                unwitnessed = FinancialFactDecisionEvidence(
                    artifact_reference=financial_reference,
                    native_asset_code=asset_code,
                    native_period_end=period_end,
                    native_row_id=native_row_id,
                )
                witness = matcher.build_witness(
                    contract=contract,
                    financial_body=financial_body,
                    source_time_body=source_time_body,
                    decision_evidence=unwitnessed,
                    source_time_reference=source_time_reference,
                )
                if witness is None:
                    raise ValueError("AKShare source-time witness could not be constructed")
                decision_evidence = replace(unwitnessed, source_time_witness=witness)
                source_evidence = FinancialFactSourceEvidence(
                    announced_at=witness.announced_at,
                    source_record_id=native_row_id,
                    raw_payload_hash=financial_reference.body_sha256,
                )
                facts.extend(
                    self._facts_from_akshare_row(
                        row=row,
                        asset_code=asset_code,
                        period_end=period_end,
                        announcement_date=row_announcement_date,
                        source_evidence=source_evidence,
                        decision_evidence=decision_evidence,
                    )
                )
            return facts
        except (TypeError, ValueError) as exc:
            raise DataFetchError(
                "AKShare financial parsing or source-time evidence failed closed",
                code="AKSHARE_FINANCIAL_FACT_EVIDENCE_INVALID",
            ) from exc

    def _facts_from_akshare_row(
        self,
        *,
        row: Mapping[str, object],
        asset_code: str,
        period_end: date,
        announcement_date: date,
        source_evidence: FinancialFactSourceEvidence,
        decision_evidence: FinancialFactDecisionEvidence,
    ) -> list[FinancialFact]:
        """Normalize provider metric values while preserving shared row evidence."""

        row_values = cast(dict[str, Any], dict(row))
        revenue = safe_float(_first_present(row_values, "TOTALOPERATEREVE", "营业总收入"))
        net_profit = safe_float(_first_present(row_values, "PARENTNETPROFIT", "归母净利润"))
        roe = safe_float(_first_present(row_values, "ROEJQ", "ROE_DILUTED", "净资产收益率"))
        debt_ratio = safe_float(_first_present(row_values, "ZCFZL", "资产负债率"))
        total_liabilities = safe_float(_first_present(row_values, "LIABILITY", "负债合计"))
        total_assets = safe_float(_first_present(row_values, "TOTAL_ASSETS", "总资产"))
        derived_metrics: dict[str, str] = {}
        if (
            total_assets is None
            and total_liabilities is not None
            and debt_ratio is not None
            and debt_ratio != 0.0
        ):
            total_assets = total_liabilities / (debt_ratio / 100)
            derived_metrics["total_assets"] = "total_liabilities_divided_by_debt_ratio"
        if total_liabilities is None and total_assets is not None and debt_ratio is not None:
            total_liabilities = total_assets * debt_ratio / 100
            derived_metrics["total_liabilities"] = "total_assets_multiplied_by_debt_ratio"
        equity = safe_float(_first_present(row_values, "TOTAL_EQUITY", "股东权益合计"))
        if equity is None and total_assets is not None and total_liabilities is not None:
            equity = total_assets - total_liabilities
            derived_metrics["equity"] = "total_assets_minus_total_liabilities"

        metric_values: dict[str, tuple[float | None, str]] = {
            "revenue": (revenue, "元"),
            "net_profit": (net_profit, "元"),
            "revenue_growth": (
                safe_float(_first_present(row_values, "TOTALOPERATEREVETZ", "营收同比")),
                "%",
            ),
            "net_profit_growth": (
                safe_float(_first_present(row_values, "PARENTNETPROFITTZ", "归母净利润同比")),
                "%",
            ),
            "total_assets": (total_assets, "元"),
            "total_liabilities": (total_liabilities, "元"),
            "equity": (equity, "元"),
            "roe": (roe, "%"),
            "roa": (safe_float(_first_present(row_values, "JROA", "ZZCJLL", "总资产收益率")), "%"),
            "debt_ratio": (debt_ratio, "%"),
        }
        witness = decision_evidence.source_time_witness
        if witness is None:
            raise ValueError("AKShare FinancialFact requires a source-time witness")
        return [
            FinancialFact(
                asset_code=asset_code,
                period_end=period_end,
                period_type=_period_type_from_period_end(period_end),
                metric_code=metric_code,
                value=value,
                unit=unit,
                source=self.provider_source(),
                report_date=announcement_date,
                available_at=witness.available_at,
                extra=self._provider_extra(
                    {"derived_from": derived_metrics[metric_code]}
                    if metric_code in derived_metrics
                    else None
                ),
                source_evidence=source_evidence,
                decision_evidence=decision_evidence,
            )
            for metric_code, (value, unit) in metric_values.items()
            if value is not None
        ]

    def fetch_financials(self, asset_code: str, periods: int = 8) -> list[FinancialFact]:
        from apps.data_center.infrastructure.legacy_sdk_bridge import get_akshare_module

        if isinstance(periods, bool) or not isinstance(periods, int) or periods <= 0:
            raise ValueError("periods must be a positive integer")

        ak = get_akshare_module()
        canonical_asset_code = normalize_asset_code(asset_code, "akshare")
        df = ak.stock_financial_analysis_indicator_em(
            symbol=canonical_asset_code,
            indicator="按报告期",
        )
        if df is None or df.empty:
            return []

        facts: list[FinancialFact] = []
        for row in df.to_dict("records")[:periods]:
            period_end = _safe_date(_first_present(row, "REPORT_DATE", "报告期"))
            if period_end is None:
                continue
            report_date = _safe_date(
                _first_present(
                    row,
                    "NOTICE_DATE",
                    "公告日期",
                    "公告日",
                )
            )

            revenue = safe_float(_first_present(row, "TOTALOPERATEREVE", "营业总收入"))
            net_profit = safe_float(_first_present(row, "PARENTNETPROFIT", "归母净利润"))
            roe = safe_float(_first_present(row, "ROEJQ", "ROE_DILUTED", "净资产收益率"))
            debt_ratio = safe_float(_first_present(row, "ZCFZL", "资产负债率"))
            total_liabilities = safe_float(_first_present(row, "LIABILITY", "负债合计"))
            total_assets = safe_float(_first_present(row, "TOTAL_ASSETS", "总资产"))
            derived_metrics: dict[str, str] = {}
            if (
                total_assets is None
                and total_liabilities is not None
                and debt_ratio is not None
                and debt_ratio != 0.0
            ):
                total_assets = total_liabilities / (debt_ratio / 100)
                derived_metrics["total_assets"] = "total_liabilities_divided_by_debt_ratio"
            if total_liabilities is None and total_assets is not None and debt_ratio is not None:
                total_liabilities = total_assets * debt_ratio / 100
                derived_metrics["total_liabilities"] = "total_assets_multiplied_by_debt_ratio"
            equity = safe_float(_first_present(row, "TOTAL_EQUITY", "股东权益合计"))
            if equity is None and total_assets is not None and total_liabilities is not None:
                equity = total_assets - total_liabilities
                derived_metrics["equity"] = "total_assets_minus_total_liabilities"

            metric_values: dict[str, tuple[float | None, str]] = {
                "revenue": (revenue, "元"),
                "net_profit": (net_profit, "元"),
                "revenue_growth": (
                    safe_float(_first_present(row, "TOTALOPERATEREVETZ", "营收同比")),
                    "%",
                ),
                "net_profit_growth": (
                    safe_float(_first_present(row, "PARENTNETPROFITTZ", "归母净利润同比")),
                    "%",
                ),
                "total_assets": (total_assets, "元"),
                "total_liabilities": (total_liabilities, "元"),
                "equity": (equity, "元"),
                "roe": (roe, "%"),
                "roa": (safe_float(_first_present(row, "JROA", "ZZCJLL", "总资产收益率")), "%"),
                "debt_ratio": (debt_ratio, "%"),
            }
            for metric_code, (value, unit) in metric_values.items():
                if value is None:
                    continue
                facts.append(
                    FinancialFact(
                        asset_code=canonical_asset_code,
                        period_end=period_end,
                        period_type=_period_type_from_period_end(period_end),
                        metric_code=metric_code,
                        value=value,
                        unit=unit,
                        source=self.provider_source(),
                        report_date=report_date,
                        # This adapter has only a calendar announcement date;
                        # it cannot establish an exact intraday availability.
                        available_at=None,
                        extra=self._provider_extra(
                            {"derived_from": derived_metrics[metric_code]}
                            if metric_code in derived_metrics
                            else None
                        ),
                    )
                )
        return facts

    def fetch_valuations(
        self,
        asset_code: str,
        start_date: date,
        end_date: date,
    ) -> list[ValuationFact]:
        """Map dated Baidu chart values to confirmed mainland exchange sessions."""
        from apps.data_center.infrastructure.legacy_sdk_bridge import get_akshare_module

        open_sessions = frozenset(load_open_cn_market_sessions(start_date, end_date))
        if not open_sessions:
            return []
        ak = get_akshare_module()
        symbol = asset_code.strip().upper().split(".", 1)[0]
        canonical_asset_code = normalize_asset_code(asset_code, "akshare")
        period = _valuation_period(start_date, end_date)
        indicator_fields = {
            "市盈率(TTM)": "pe_ttm",
            "市盈率(静)": "pe_static",
            "市净率": "pb",
            "总市值": "market_cap",
        }

        rows_by_date: dict[date, dict[str, float]] = {}
        for indicator, field in indicator_fields.items():
            df = ak.stock_zh_valuation_baidu(
                symbol=symbol,
                indicator=indicator,
                period=period,
            )
            if df is None or df.empty:
                continue

            for row in df.to_dict("records"):
                val_date = _safe_date(_first_present(row, "date", "日期"))
                if val_date is None or val_date not in open_sessions:
                    continue
                value = safe_float(_first_present(row, "value", "数值"))
                if value is None:
                    continue
                if field == "market_cap":
                    value *= 100_000_000
                rows_by_date.setdefault(val_date, {})[field] = value

        return [
            ValuationFact(
                asset_code=canonical_asset_code,
                val_date=val_date,
                pe_ttm=values.get("pe_ttm"),
                pe_static=values.get("pe_static"),
                pb=values.get("pb"),
                market_cap=values.get("market_cap"),
                source=self.provider_source(),
                observed_at=cn_market_session_close_utc(val_date),
                extra=self._provider_extra(),
            )
            for val_date, values in sorted(rows_by_date.items())
        ]

    def fetch_current_valuations(
        self,
        asset_codes: list[str],
        as_of_date: date,
    ) -> list[ValuationFact]:
        """Fetch exact-session valuations through Tencent's batch quote contract."""

        from apps.data_center.infrastructure.gateways.tencent_gateway import TencentGateway

        gateway = TencentGateway()
        snapshots = []
        batch_size = 500
        for offset in range(0, len(asset_codes), batch_size):
            snapshots.extend(
                gateway.get_valuation_snapshots(asset_codes[offset : offset + batch_size])
            )
        return [
            ValuationFact(
                asset_code=snapshot.stock_code,
                val_date=snapshot.observed_at.date(),
                pe_ttm=snapshot.pe_ttm,
                pb=snapshot.pb,
                market_cap=snapshot.market_cap,
                float_market_cap=snapshot.float_market_cap,
                source=snapshot.source,
                observed_at=snapshot.observed_at,
                available_at=snapshot.available_at,
                fetched_at=snapshot.fetched_at or datetime.now(UTC),
                source_record_id=snapshot.source_record_id,
                raw_payload_hash=snapshot.raw_payload_hash,
                extra=self._provider_extra(
                    {
                        "actual_source": snapshot.source,
                        "observation_contract": "tencent_quote_batch",
                        **(
                            {
                                "availability_basis": "response_completed_utc",
                                "raw_payload_scope": snapshot.raw_payload_scope,
                            }
                            if snapshot.available_at is not None
                            and snapshot.raw_payload_hash
                            and snapshot.raw_payload_scope
                            else {}
                        ),
                    }
                ),
            )
            for snapshot in snapshots
            if snapshot.observed_at.date() == as_of_date
        ]

    def fetch_sector_memberships(
        self,
        sector_code: str = "",
        sector_name: str = "",
        effective_date: date | None = None,
    ) -> list[SectorMembershipFact]:
        # AKShare does not expose a stable historical constituent contract for
        # this capability.  Returning an empty result keeps the provider
        # fail-closed instead of importing the sector app's local ORM adapter.
        del sector_code, sector_name, effective_date
        return []

    def fetch_news(self, asset_code: str, limit: int = 20) -> list[NewsFact]:
        from apps.data_center.infrastructure.gateways.akshare_eastmoney_gateway import (
            AKShareEastMoneyGateway,
        )

        gateway = AKShareEastMoneyGateway()
        if not str(asset_code or "").strip():
            articles = gateway.get_market_news(limit=limit)
            return [
                NewsFact(
                    asset_code="",
                    title=article.title,
                    summary=article.content,
                    published_at=_ensure_aware(article.published_at),
                    url=article.url or "",
                    source=self.provider_source(),
                    external_id=article.news_id,
                    sentiment_score=_score_market_news_sentiment(
                        f"{article.title} {article.content}"
                    ),
                    extra=self._provider_extra({"market_scope": "broad_market"}),
                )
                for article in articles
            ]

        articles = gateway.get_stock_news(asset_code, limit=limit)
        return [
            NewsFact(
                asset_code=normalize_asset_code(article.stock_code, "akshare"),
                title=article.title,
                summary=article.content,
                published_at=_ensure_aware(article.published_at),
                url=article.url or "",
                source=self.provider_source(),
                external_id=article.news_id,
                sentiment_score=_score_market_news_sentiment(f"{article.title} {article.content}"),
                extra=self._provider_extra(),
            )
            for article in articles
        ]

    def fetch_capital_flows(
        self,
        asset_code: str,
        period: str = "5d",
    ) -> list[CapitalFlowFact]:
        from apps.data_center.infrastructure.gateways.akshare_eastmoney_gateway import (
            AKShareEastMoneyGateway,
        )

        gateway = AKShareEastMoneyGateway()
        flows = gateway.get_capital_flows(asset_code, period=period)
        return [
            CapitalFlowFact(
                asset_code=normalize_asset_code(flow.stock_code, "akshare"),
                flow_date=flow.trade_date,
                main_net=flow.main_net_inflow,
                retail_net=None,
                super_large_net=flow.super_large_net_inflow,
                large_net=flow.large_net_inflow,
                medium_net=flow.medium_net_inflow,
                small_net=flow.small_net_inflow,
                source=self.provider_source(),
                extra=self._provider_extra({"main_net_ratio": flow.main_net_ratio}),
            )
            for flow in flows
        ]


def _akshare_main_financial_rows(body: bytes) -> tuple[Mapping[str, object], ...]:
    """Decode the captured EastMoney success envelope without reserializing it."""

    if type(body) is not bytes or not body:
        raise ValueError("AKShare financial response body is missing")
    try:
        payload = decode_json_bytes(body)
    except ValueError as exc:
        raise ValueError("AKShare financial response is not valid JSON") from exc
    if not isinstance(payload, Mapping):
        raise ValueError("AKShare financial response envelope is invalid")
    code = payload.get("code")
    if (
        payload.get("success") is not True
        or isinstance(code, bool)
        or not isinstance(code, int)
        or code != 0
    ):
        raise DataFetchError(
            "AKShare provider rejected the financial read",
            code="AKSHARE_FINANCIAL_PROVIDER_REJECTED",
        )
    result = payload.get("result")
    if not isinstance(result, Mapping):
        raise ValueError("AKShare financial response result is invalid")
    rows = result.get("data")
    count = result.get("count")
    if (
        not isinstance(rows, list)
        or not rows
        or not all(isinstance(row, Mapping) for row in rows)
        or isinstance(count, bool)
        or not isinstance(count, int)
        or count != len(rows)
    ):
        raise ValueError("AKShare financial response row count is invalid")
    return tuple(cast(Mapping[str, object], row) for row in rows)


def _strict_akshare_calendar_date(value: object) -> date | None:
    """Parse only the date and midnight timestamp forms in the AKShare contract."""

    if not isinstance(value, str) or value != value.strip():
        return None
    if len(value) == 10:
        date_text = value
    elif len(value) == 19 and value.endswith(" 00:00:00"):
        date_text = value[:10]
    else:
        return None
    if date_text[4] != "-" or date_text[7] != "-":
        return None
    try:
        return date.fromisoformat(date_text)
    except ValueError:
        return None


def _akshare_financial_native_row_id(
    *,
    asset_code: str,
    period_end: date,
    announcement_date: date,
) -> str:
    """Build the exact composite row identity declared by the matcher contract."""

    row_id = (
        f"{AKSHARE_PROVIDER_NAME}:{asset_code}:"
        f"{period_end.isoformat()}:{announcement_date.isoformat()}"
    )
    if len(row_id) > 200:
        raise ValueError("AKShare financial native row identity exceeds storage limit")
    return row_id
