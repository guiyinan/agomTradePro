"""
统一账户业绩与估值用例

Application 层：
- 通过 Protocol 接口依赖 Infrastructure 层
- 不直接导入 ORM Model
- 调用 Domain 层服务完成金融计算
"""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

from apps.simulated_trading.domain.account_performance_reconciliation import (
    AccountCashFlow,
    AccountReconciliationInput,
    classify_account_cash_flows,
    reconcile_account_value,
)
from apps.simulated_trading.domain.entities import (
    AccountValuationSummary,
    BenchmarkComponent,
    BenchmarkStats,
    CoverageInfo,
    PerformancePeriod,
    PerformanceRatios,
    PerformanceReport,
    PerformanceReturns,
    PerformanceRisk,
    TradeStats,
    ValuationRow,
    ValuationSnapshot,
    ValuationTimelinePoint,
)
from apps.simulated_trading.domain.fee_correction import (
    require_exact_signed_ledger_money,
    sum_signed_ledger_money,
)
from apps.simulated_trading.domain.services import PerformanceCalculatorService
from core.exceptions import BusinessLogicError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Protocols (Application 层定义，Infrastructure 层实现)
# ---------------------------------------------------------------------------


class AccountRepositoryProtocol(Protocol):
    """账户只读仓储接口。"""

    def get_by_id(self, account_id: int) -> dict[str, Any] | None:
        """返回账户字典（含 initial_capital, start_date, account_type）。"""
        ...


class BenchmarkComponentRepositoryProtocol(Protocol):
    """基准成分仓储接口。"""

    def list_active(self, account_id: int) -> list[dict[str, Any]]:
        """返回账户的所有激活基准成分 dicts。"""
        ...

    def upsert_components(self, account_id: int, components: list[dict[str, Any]]) -> None:
        """覆盖写入账户的所有基准成分（先删再插）。"""
        ...


class UnifiedCashFlowRepositoryProtocol(Protocol):
    """统一现金流仓储接口。"""

    def list_for_account(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """返回账户在区间内的现金流 dicts（按 flow_date 升序）。"""
        ...

    def create_initial_capital(self, account_id: int, amount: float, flow_date: date) -> None:
        """写入初始入金流水（幂等）。"""
        ...

    def mirror_from_capital_flow(self, account_id: int, capital_flow_dict: dict[str, Any]) -> None:
        """将 CapitalFlowModel 记录镜像到统一现金流（幂等）。"""
        ...


class ValuationSnapshotRepositoryProtocol(Protocol):
    """持仓估值快照仓储接口。"""

    def get_for_date(self, account_id: int, record_date: date) -> list[dict[str, Any]]:
        """返回某日所有持仓快照 dicts。"""
        ...

    def upsert_snapshot(
        self,
        account_id: int,
        record_date: date,
        rows: list[dict[str, Any]],
    ) -> None:
        """覆盖写入某日持仓估值快照。"""
        ...


class DailyNetValueRepositoryProtocol(Protocol):
    """日净值仓储接口（只读）。"""

    def list_range(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """按日期升序返回净值记录 dicts。"""
        ...

    def get_record_for_date(self, account_id: int, record_date: date) -> dict[str, Any] | None:
        """返回某日净值记录（用于历史时点现金获取）。无则返回 None。"""
        ...


class MarketDataRepositoryProtocol(Protocol):
    """行情数据仓储接口。"""

    def get_close_price(self, asset_code: str, trade_date: date) -> float | None:
        """返回某日收盘价，无数据返回 None。"""
        ...

    def get_index_daily_returns(
        self,
        index_code: str,
        start_date: date,
        end_date: date,
    ) -> list[tuple[date, float]]:
        """返回指数日收益率序列（小数，非百分比），按日期升序。"""
        ...

    def get_index_cumulative_return(
        self,
        index_code: str,
        start_date: date,
        end_date: date,
    ) -> float | None:
        """返回指数区间累计收益率（%）。"""
        ...


class CapitalFlowRepositoryProtocol(Protocol):
    """账本现金流仓储接口（真实账户 backfill 专用）。"""

    def list_for_account_via_ledger(self, account_id: int) -> list[dict[str, Any]]:
        """通过 LedgerMigrationMapModel 返回该账户对应的全部 CapitalFlowModel 记录。"""
        ...


class ObserverGrantRepositoryProtocol(Protocol):
    """观察员授权仓储接口。"""

    def has_valid_grant(self, owner_user_id: int, observer_user_id: int) -> bool:
        """返回观察员是否持有 owner 的有效授权。"""
        ...


class TradeHistoryRepositoryProtocol(Protocol):
    """交易历史仓储接口。"""

    def list_closed_trades(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """返回区间内已实现盈亏的卖出交易 dicts（含 realized_pnl）。"""
        ...

    def list_executed_trades(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """Return every executed trade needed for an actual-fee subtotal."""
        ...


def _ledger_money(value: object, *, field_name: str) -> Decimal:
    """Narrow persisted numeric input to exact signed ledger money."""

    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError(f"{field_name} must be numeric ledger money")
    try:
        amount = Decimal(str(value))
    except (ArithmeticError, ValueError) as error:
        raise ValueError(f"{field_name} must be finite ledger money") from error
    return require_exact_signed_ledger_money(amount, field_name)


def _sum_record_money(
    records: list[dict[str, Any]],
    *,
    primary_key: str,
    fallback_key: str,
    known_key: str | None = None,
    field_name: str,
) -> Decimal | None:
    """Sum a money field only when every required source row is known."""

    amounts: list[Decimal] = []
    for record in records:
        if known_key is not None and record.get(known_key) is not True:
            return None
        value = record.get(primary_key, record.get(fallback_key))
        if value is None:
            return None
        amounts.append(_ledger_money(value, field_name=field_name))
    return sum_signed_ledger_money(tuple(amounts), field_name)


def _sum_actual_cash_fees(records: list[dict[str, Any]]) -> Decimal | None:
    """Sum only observed cash fees, excluding gross trade value and estimated slippage."""

    amounts: list[Decimal] = []
    component_keys = (
        ("effective_commission", "commission"),
        ("effective_transfer_fee", "transfer_fee"),
        ("effective_stamp_duty", "stamp_duty"),
    )
    for record in records:
        if record.get("fee_amounts_known") is not True:
            return None
        for primary_key, fallback_key in component_keys:
            value = record.get(primary_key, record.get(fallback_key))
            if value is None:
                return None
            amounts.append(_ledger_money(value, field_name="reconciliation.actual_fees"))
    return sum_signed_ledger_money(tuple(amounts), "reconciliation.actual_fees")


def _unrealized_pnl_total(rows: list[dict[str, Any]]) -> Decimal | None:
    """Sum one dated valuation snapshot without inventing an empty-position mark."""

    if not rows:
        return None
    return _sum_record_money(
        rows,
        primary_key="unrealized_pnl",
        fallback_key="unrealized_pnl",
        field_name="valuation.unrealized_pnl",
    )


def _observed_unrealized_pnl(
    repository: ValuationSnapshotRepositoryProtocol | None,
    *,
    account_id: int,
    daily_record: dict[str, Any],
) -> Decimal | None:
    """Read valuation PnL, accepting an empty snapshot only for zero market value."""

    if repository is None:
        return None
    rows = repository.get_for_date(account_id, daily_record["record_date"])
    total = _unrealized_pnl_total(rows)
    if total is not None:
        return total
    raw_market_value = daily_record.get("market_value")
    if raw_market_value is None:
        return None
    market_value = _ledger_money(raw_market_value, field_name="valuation.market_value")
    return Decimal("0.00") if market_value == Decimal("0.00") else None


# ---------------------------------------------------------------------------
# GetAccountPerformanceReportUseCase
# ---------------------------------------------------------------------------


class GetAccountPerformanceReportUseCase:
    """
    获取账户区间业绩报告。

    对应 GET /api/simulated-trading/accounts/{id}/performance-report/
    """

    def __init__(
        self,
        account_repo: AccountRepositoryProtocol,
        daily_net_value_repo: DailyNetValueRepositoryProtocol,
        cash_flow_repo: UnifiedCashFlowRepositoryProtocol,
        benchmark_repo: BenchmarkComponentRepositoryProtocol,
        market_data_repo: MarketDataRepositoryProtocol,
        trade_history_repo: TradeHistoryRepositoryProtocol,
        valuation_snapshot_repo: ValuationSnapshotRepositoryProtocol | None = None,
    ) -> None:
        self._account_repo = account_repo
        self._dnv_repo = daily_net_value_repo
        self._cf_repo = cash_flow_repo
        self._bm_repo = benchmark_repo
        self._md_repo = market_data_repo
        self._trade_repo = trade_history_repo
        self._valuation_snapshot_repo = valuation_snapshot_repo

    def execute(
        self,
        account_id: int,
        start_date: date,
        end_date: date,
    ) -> PerformanceReport:
        """
        计算并返回区间业绩报告。

        未能可靠计算的指标返回 None，不伪造数据。
        """
        if start_date > end_date:
            raise ValueError("start_date must not be after end_date")

        warnings: list[str] = []

        account = self._account_repo.get_by_id(account_id)
        if account is None:
            raise ValueError(f"Account {account_id} not found")

        # 1. 获取日净值序列
        dnv_history_records = self._dnv_repo.list_range(account_id, None, end_date)
        fee_correction_after_last_snapshot = any(
            record.get("fee_correction_after_last_daily_snapshot") is True
            for record in dnv_history_records
        )
        dnv_records = [
            record
            for record in dnv_history_records
            if start_date <= record["record_date"] <= end_date
        ]
        has_daily_observations = bool(dnv_records)
        daily_correction_coverage_known = (
            has_daily_observations
            and not fee_correction_after_last_snapshot
            and all(record.get("correction_coverage_known") is True for record in dnv_records)
        )
        if fee_correction_after_last_snapshot:
            warnings.append(
                "FEE_CORRECTION_AFTER_LAST_DAILY_SNAPSHOT: "
                "费用更正晚于区间末日净值快照，收益和风险指标返回 null"
            )
        if not has_daily_observations:
            warnings.append(
                "NO_DAILY_VALUE_OBSERVATIONS: 请求区间没有日净值观察，收益和风险指标返回 null"
            )
        elif not fee_correction_after_last_snapshot and not daily_correction_coverage_known:
            warnings.append("日净值历史的费用更正覆盖范围未知，依赖日净值的收益和风险指标返回 null")
        daily_values: list[tuple[date, float]] = [
            (r["record_date"], float(r["total_value"])) for r in dnv_records
        ]

        # 2. 获取并分类区间现金流
        cf_records = self._cf_repo.list_for_account(account_id, start_date, end_date)
        first_observation_date = daily_values[0][0] if daily_values else None
        last_observation_date = daily_values[-1][0] if daily_values else None
        observation_cf_records = (
            [
                record
                for record in cf_records
                if first_observation_date <= record["flow_date"] <= last_observation_date
            ]
            if first_observation_date is not None and last_observation_date is not None
            else list(cf_records)
        )
        cash_flows = classify_account_cash_flows(
            [
                AccountCashFlow(
                    flow_type=record["flow_type"],
                    amount=_ledger_money(record["amount"], field_name="cash_flow.amount"),
                    flow_date=record["flow_date"],
                )
                for record in observation_cf_records
            ]
        )
        daily_cashflows: list[tuple[date, float]] = [
            (flow_date, float(amount)) for flow_date, amount in cash_flows.external_flows
        ]
        cash_verified = account.get("cash_known") is True
        if not cash_verified:
            warnings.append(
                "ACCOUNT_CASH_UNVERIFIED: 账户现金未核实，收益、风险和风险调整指标返回 null"
            )
        if cash_flows.unclassified_count:
            warnings.append("UNCLASSIFIED_CASH_FLOW: 调整或未知流水未计作外部现金流，勾稽结果受限")
        if (
            first_observation_date is not None
            and last_observation_date is not None
            and (first_observation_date != start_date or last_observation_date != end_date)
        ):
            warnings.append(
                "DAILY_OBSERVATION_WINDOW_DIFFERS_FROM_REQUEST: "
                f"请求区间 {start_date} 至 {end_date}，实际净值观察区间 "
                f"{first_observation_date} 至 {last_observation_date}；指标只使用实际观察，不推定缺失日净值"
            )
        cashflow_after_last_snapshot = last_observation_date is not None and any(
            record["flow_date"] > last_observation_date for record in cf_records
        )
        if cashflow_after_last_snapshot:
            warnings.append(
                "CASHFLOW_AFTER_LAST_DAILY_SNAPSHOT: "
                "区间内现金流晚于最近日净值观察，收益和风险指标返回 null"
            )
        if cf_records and last_observation_date is None:
            warnings.append(
                "DAILY_TERMINAL_OBSERVATION_MISSING: "
                "区间内存在外部现金流但没有期末日净值观察，MWR返回 null"
            )
        observations_usable = (
            daily_correction_coverage_known and not cashflow_after_last_snapshot and cash_verified
        )

        # 3. 计算区间天数
        days = (end_date - start_date).days
        period = PerformancePeriod(start_date=start_date, end_date=end_date, days=days)

        # 4. TWR
        twr_pct: float | None = None
        annualized_twr: float | None = None
        if observations_usable and len(daily_values) >= 2:
            twr_pct = PerformanceCalculatorService.calculate_twr(daily_values, daily_cashflows)
            observation_days = (daily_values[-1][0] - daily_values[0][0]).days
            if twr_pct is not None and observation_days > 0:
                annualized_twr = PerformanceCalculatorService.calculate_annualized_twr(
                    twr_pct, observation_days
                )
        elif observations_usable:
            warnings.append("日净值数据不足（少于 2 个交易日），无法计算 TWR")

        # 5. MWR/XIRR
        mwr_pct: float | None = None
        annualized_mwr: float | None = None
        if observations_usable and cash_flows.external_flows and daily_values:
            terminal_date, terminal_value = daily_values[-1]
            xirr_result = PerformanceCalculatorService.calculate_xirr(
                cashflows=daily_cashflows,
                terminal_value=terminal_value,
                terminal_date=terminal_date,
            )
            if xirr_result is not None:
                mwr_pct = xirr_result
                annualized_mwr = xirr_result  # XIRR 本身即年化
            else:
                warnings.append("XIRR 未能收敛，MWR 返回 null")
        elif observations_usable and daily_values:
            warnings.append("无外部现金流记录，跳过 MWR 计算")

        returns = PerformanceReturns(
            twr=twr_pct,
            mwr=mwr_pct,
            annualized_twr=annualized_twr,
            annualized_mwr=annualized_mwr,
        )

        # 6. 日收益率序列 → 风险指标
        daily_returns = (
            PerformanceCalculatorService.build_daily_returns(daily_values, daily_cashflows)
            if observations_usable
            else []
        )
        volatility = (
            PerformanceCalculatorService.calculate_volatility(daily_returns)
            if observations_usable
            else None
        )
        downside_vol = (
            PerformanceCalculatorService.calculate_downside_volatility(daily_returns)
            if observations_usable
            else None
        )
        max_dd = (
            PerformanceCalculatorService.calculate_max_drawdown(daily_values)
            if observations_usable
            else None
        )
        risk = PerformanceRisk(
            volatility=volatility,
            downside_volatility=downside_vol,
            max_drawdown=max_dd,
        )

        # 7. 比率
        ann_ret = annualized_twr  # 优先使用 TWR
        sharpe: float | None = None
        sortino: float | None = None
        calmar: float | None = None
        treynor: float | None = None

        if ann_ret is not None and volatility is not None:
            sharpe = PerformanceCalculatorService.calculate_sharpe(ann_ret, volatility)
        if ann_ret is not None and downside_vol is not None:
            sortino = PerformanceCalculatorService.calculate_sortino(ann_ret, downside_vol)
        if ann_ret is not None and max_dd is not None:
            calmar = PerformanceCalculatorService.calculate_calmar(ann_ret, max_dd)

        # 8. 基准指标
        benchmark_stats: BenchmarkStats | None = None
        bm_components = self._bm_repo.list_active(account_id)
        if bm_components:
            component_series: list[tuple[str, float, float, dict[date, float]]] = []
            bm_daily_returns_combined: list[float] = []
            aligned_portfolio_returns: list[float] = []

            for comp in bm_components:
                bm_code = str(comp["benchmark_code"])
                weight = float(comp["weight"])
                cum_ret = self._md_repo.get_index_cumulative_return(bm_code, start_date, end_date)
                if cum_ret is None:
                    warnings.append(f"基准 {bm_code} 在区间内无行情数据，组合基准指标返回 null")
                    continue

                idx_daily = self._md_repo.get_index_daily_returns(bm_code, start_date, end_date)
                component_series.append((bm_code, weight, cum_ret, dict(idx_daily)))

            bm_return: float | None = None
            if len(component_series) == len(bm_components):
                bm_return = PerformanceCalculatorService.calculate_weighted_benchmark_return(
                    [(weight, cumulative) for _, weight, cumulative, _ in component_series]
                )

                portfolio_return_dates = (
                    [record_date for record_date, _ in daily_values[1:]]
                    if observations_usable
                    else []
                )
                if len(portfolio_return_dates) == len(daily_returns):
                    portfolio_returns_by_date = dict(
                        zip(portfolio_return_dates, daily_returns, strict=True)
                    )
                    common_dates = set(portfolio_returns_by_date)
                    for _, _, _, component_daily in component_series:
                        common_dates.intersection_update(component_daily)
                    for common_date in sorted(common_dates):
                        aligned_portfolio_returns.append(portfolio_returns_by_date[common_date])
                        bm_daily_returns_combined.append(
                            sum(
                                weight * component_daily[common_date]
                                for _, weight, _, component_daily in component_series
                            )
                        )
                    if not common_dates:
                        warnings.append("账户与组合基准没有共同交易日，Beta/Alpha/TE/IR 返回 null")

            excess_return: float | None = None
            if twr_pct is not None and bm_return is not None:
                excess_return = twr_pct - bm_return

            beta: float | None = None
            alpha: float | None = None
            tracking_error: float | None = None
            information_ratio: float | None = None

            if aligned_portfolio_returns and bm_daily_returns_combined and ann_ret is not None:
                ann_bm = (
                    PerformanceCalculatorService.calculate_annualized_twr(bm_return or 0.0, days)
                    if bm_return is not None
                    else None
                )
                if ann_bm is not None:
                    beta, alpha = PerformanceCalculatorService.calculate_beta_alpha(
                        aligned_portfolio_returns,
                        bm_daily_returns_combined,
                        ann_ret,
                        ann_bm,
                    )
                    if beta is not None:
                        treynor = PerformanceCalculatorService.calculate_treynor(ann_ret, beta)
                tracking_error = PerformanceCalculatorService.calculate_tracking_error(
                    aligned_portfolio_returns,
                    bm_daily_returns_combined,
                )
                if tracking_error and excess_return is not None:
                    information_ratio = PerformanceCalculatorService.calculate_information_ratio(
                        excess_return, tracking_error
                    )

            benchmark_stats = BenchmarkStats(
                benchmark_return=bm_return,
                excess_return=excess_return,
                beta=beta,
                alpha=alpha,
                tracking_error=tracking_error,
                information_ratio=information_ratio,
            )
        else:
            warnings.append("未配置基准成分，跳过基准指标计算")

        ratios = PerformanceRatios(sharpe=sharpe, sortino=sortino, calmar=calmar, treynor=treynor)

        # 9. 交易统计
        ledger_start = first_observation_date or start_date
        ledger_end = last_observation_date or end_date
        closed_trades = self._trade_repo.list_closed_trades(account_id, ledger_start, ledger_end)
        has_unknown_cost = any(
            trade.get("cost_basis_known") is None or trade.get("fee_amounts_known") is None
            for trade in closed_trades
        )
        has_partial_cost = any(
            trade.get("cost_basis_known") is False or trade.get("fee_amounts_known") is False
            for trade in closed_trades
        )
        has_missing_pnl = any(
            trade.get("effective_realized_pnl", trade.get("realized_pnl")) is None
            for trade in closed_trades
        )
        if not closed_trades:
            win_rate, profit_factor = None, None
            warnings.append("区间内无已闭合交易，win_rate 与 profit_factor 返回 null")
        elif has_unknown_cost or has_partial_cost or has_missing_pnl:
            win_rate, profit_factor = None, None
            reason = (
                "成本或费用知识未知"
                if has_unknown_cost
                else "成本或费用仅部分已知" if has_partial_cost else "存在不可用的已实现盈亏"
            )
            warnings.append(f"{reason}，win_rate 与 profit_factor 返回 null")
        else:
            realized_pnls = [
                float(trade.get("effective_realized_pnl", trade["realized_pnl"]))
                for trade in closed_trades
            ]
            win_rate, profit_factor = PerformanceCalculatorService.calculate_win_rate_profit_factor(
                realized_pnls
            )

        trade_stats = TradeStats(
            win_rate=win_rate,
            profit_factor=profit_factor,
            total_closed_trades=len(closed_trades),
        )

        executed_trades = self._trade_repo.list_executed_trades(
            account_id, ledger_start, ledger_end
        )
        actual_fees = _sum_actual_cash_fees(executed_trades)
        realized_pnl = (
            None
            if has_unknown_cost or has_partial_cost or has_missing_pnl
            else _sum_record_money(
                closed_trades,
                primary_key="effective_realized_pnl",
                fallback_key="realized_pnl",
                field_name="reconciliation.realized_pnl",
            )
        )
        opening_value = (
            _ledger_money(dnv_records[0]["total_value"], field_name="reconciliation.opening_value")
            if dnv_records
            else None
        )
        closing_value = (
            _ledger_money(dnv_records[-1]["total_value"], field_name="reconciliation.closing_value")
            if dnv_records
            else None
        )
        opening_unrealized = (
            _observed_unrealized_pnl(
                self._valuation_snapshot_repo,
                account_id=account_id,
                daily_record=dnv_records[0],
            )
            if dnv_records
            else None
        )
        closing_unrealized = (
            _observed_unrealized_pnl(
                self._valuation_snapshot_repo,
                account_id=account_id,
                daily_record=dnv_records[-1],
            )
            if dnv_records
            else None
        )
        reconciliation = reconcile_account_value(
            AccountReconciliationInput(
                opening_value=opening_value,
                closing_value=closing_value,
                cash_flows=cash_flows,
                realized_pnl=realized_pnl,
                opening_unrealized_pnl=opening_unrealized,
                closing_unrealized_pnl=closing_unrealized,
                actual_fees=actual_fees,
                cash_verified=cash_verified,
                value_history_verified=observations_usable,
            )
        )
        for reason_code in reconciliation.reason_codes:
            if not any(reason_code in warning for warning in warnings):
                warnings.append(f"{reason_code}: 账户复盘勾稽结果受限")

        # 10. 覆盖信息
        data_start = daily_values[0][0] if daily_values else None
        data_end = daily_values[-1][0] if daily_values else None
        coverage = CoverageInfo(data_start=data_start, data_end=data_end, warnings=warnings)

        return PerformanceReport(
            period=period,
            returns=returns,
            risk=risk,
            ratios=ratios,
            benchmark=benchmark_stats,
            trade_stats=trade_stats,
            cash_flows=cash_flows,
            reconciliation=reconciliation,
            coverage=coverage,
            warnings=warnings,
        )


# ---------------------------------------------------------------------------
# GetAccountValuationSnapshotUseCase
# ---------------------------------------------------------------------------


class GetAccountValuationSnapshotUseCase:
    """
    获取账户某日持仓估值表。

    对应 GET /api/simulated-trading/accounts/{id}/valuation-snapshot/?as_of_date=...
    优先从快照缓存读取；若无快照则返回空 rows 并记录 warning。

    现金口径：从 DailyNetValueModel 取 as_of_date 当日的历史现金，
    避免用当前现金代替历史现金导致总资产失真。
    """

    def __init__(
        self,
        account_repo: AccountRepositoryProtocol,
        valuation_snapshot_repo: ValuationSnapshotRepositoryProtocol,
        daily_net_value_repo: DailyNetValueRepositoryProtocol,
    ) -> None:
        self._account_repo = account_repo
        self._snapshot_repo = valuation_snapshot_repo
        self._dnv_repo = daily_net_value_repo

    def execute(self, account_id: int, as_of_date: date) -> ValuationSnapshot:
        warnings: list[str] = []

        account = self._account_repo.get_by_id(account_id)
        if account is None:
            raise ValueError(f"Account {account_id} not found")

        rows_dicts = self._snapshot_repo.get_for_date(account_id, as_of_date)

        rows: list[ValuationRow] = []
        total_market_value = 0.0
        total_cost = 0.0

        for r in rows_dicts:
            market_value = float(r.get("market_value", 0))
            total_market_value += market_value
            avg_cost = float(r.get("avg_cost", 0))
            quantity = float(r.get("quantity", 0))
            total_cost += avg_cost * quantity

        for r in rows_dicts:
            market_value = float(r.get("market_value", 0))
            weight = (market_value / total_market_value) if total_market_value > 0 else 0.0
            rows.append(
                ValuationRow(
                    asset_code=r["asset_code"],
                    asset_name=r.get("asset_name", ""),
                    asset_type=r.get("asset_type", "other"),
                    quantity=float(r.get("quantity", 0)),
                    avg_cost=float(r.get("avg_cost", 0)),
                    close_price=float(r.get("close_price", 0)),
                    market_value=market_value,
                    weight=weight,
                    unrealized_pnl=float(r.get("unrealized_pnl", 0)),
                    unrealized_pnl_pct=float(r.get("unrealized_pnl_pct", 0)),
                )
            )

        if not rows:
            warnings.append(f"{as_of_date} 无持仓估值快照，请先执行历史回填")

        # 优先使用 as_of_date 当日的历史现金；无记录时降级为当前现金并警告
        dnv_record = self._dnv_repo.get_record_for_date(account_id, as_of_date)
        if dnv_record is not None:
            cash = float(dnv_record["cash"])
            if dnv_record.get("correction_coverage_known") is not True:
                warnings.append(
                    f"{as_of_date} 日净值的费用更正覆盖范围未知，现金值不能视为已完整核对"
                )
        else:
            if account.get("cash_known", True) is not True:
                raise BusinessLogicError(
                    "账户现金未核实，且所选日期没有历史现金记录",
                    code="ACCOUNT_CASH_UNKNOWN",
                )
            cash = float(account.get("current_cash", 0))
            warnings.append(
                f"{as_of_date} 无日净值记录，现金使用账户当前值（历史查询时可能不准确）"
            )

        total_value = cash + total_market_value
        unrealized_pnl = total_market_value - total_cost
        unrealized_pnl_pct = (unrealized_pnl / total_cost * 100.0) if total_cost > 0 else 0.0

        account_summary = AccountValuationSummary(
            total_value=total_value,
            cash=cash,
            market_value=total_market_value,
            unrealized_pnl=unrealized_pnl,
            unrealized_pnl_pct=unrealized_pnl_pct,
        )
        coverage = CoverageInfo(data_start=as_of_date, data_end=as_of_date, warnings=warnings)

        return ValuationSnapshot(
            as_of_date=as_of_date,
            account_summary=account_summary,
            rows=rows,
            coverage=coverage,
        )


# ---------------------------------------------------------------------------
# ListAccountValuationTimelineUseCase
# ---------------------------------------------------------------------------


class ListAccountValuationTimelineUseCase:
    """
    获取账户净值时间线。

    对应 GET /api/simulated-trading/accounts/{id}/valuation-timeline/
    从 DailyNetValueModel 读取，并计算 TWR 累计值。
    """

    def __init__(
        self,
        account_repo: AccountRepositoryProtocol,
        daily_net_value_repo: DailyNetValueRepositoryProtocol,
        cash_flow_repo: UnifiedCashFlowRepositoryProtocol,
    ) -> None:
        self._account_repo = account_repo
        self._dnv_repo = daily_net_value_repo
        self._cf_repo = cash_flow_repo

    def execute(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[ValuationTimelinePoint]:
        account = self._account_repo.get_by_id(account_id)
        if account is None:
            raise ValueError(f"Account {account_id} not found")

        dnv_records = self._dnv_repo.list_range(account_id, start_date, end_date)
        if not dnv_records:
            return []

        cf_records = self._cf_repo.list_for_account(account_id, start_date, end_date)
        cf_map: dict[date, float] = {}
        for cf in cf_records:
            d = cf["flow_date"]
            cf_map[d] = cf_map.get(d, 0.0) + float(cf["amount"])

        initial_capital = float(account.get("initial_capital", 1.0))
        if initial_capital <= 0:
            initial_capital = 1.0

        points: list[ValuationTimelinePoint] = []
        cumulative_twr: float | None = 1.0  # 累乘因子
        prev_total_value: float | None = None
        peak_value: float = 0.0
        timeline_coverage_known = True

        for rec in dnv_records:
            d = rec["record_date"]
            cash = float(rec.get("cash", 0))
            market_value = float(rec.get("market_value", 0))
            total_value = float(rec.get("total_value", 0)) or (cash + market_value)
            record_coverage_known = rec.get("correction_coverage_known") is True
            timeline_coverage_known = timeline_coverage_known and record_coverage_known
            net_value = total_value / initial_capital if record_coverage_known else None

            # 增量 TWR
            if (
                timeline_coverage_known
                and prev_total_value is not None
                and prev_total_value > 0
                and cumulative_twr is not None
            ):
                daily_cash_flow = cf_map.get(d, 0.0)
                sub_r = (total_value - prev_total_value - daily_cash_flow) / prev_total_value
                cumulative_twr *= 1.0 + sub_r
            elif not timeline_coverage_known:
                cumulative_twr = None

            twr_cumulative_pct = (
                (cumulative_twr - 1.0) * 100.0 if cumulative_twr is not None else None
            )

            # 回撤
            if timeline_coverage_known:
                if total_value > peak_value:
                    peak_value = total_value
                drawdown = (
                    ((peak_value - total_value) / peak_value * 100.0) if peak_value > 0 else 0.0
                )
            else:
                drawdown = None

            points.append(
                ValuationTimelinePoint(
                    date=d,
                    cash=cash,
                    market_value=market_value,
                    total_value=total_value,
                    net_value=round(net_value, 4) if net_value is not None else None,
                    twr_cumulative=(
                        round(twr_cumulative_pct, 4) if twr_cumulative_pct is not None else None
                    ),
                    drawdown=round(drawdown, 4) if drawdown is not None else None,
                    correction_coverage_known=(rec.get("correction_coverage_known") is True),
                )
            )
            prev_total_value = total_value

        return points


# ---------------------------------------------------------------------------
# BackfillUnifiedAccountHistoryUseCase
# ---------------------------------------------------------------------------


class BackfillUnifiedAccountHistoryUseCase:
    """
    回填统一账户历史数据（best effort）。

    执行步骤：
    1. 写入初始入金现金流（幂等）
    2. 真实盘：通过 LedgerMigrationMapModel 找到对应 portfolio，
       从 CapitalFlowModel 镜像全部现金流到统一现金流表
    3. 验证日净值序列是否存在

    持仓快照的逐日回放数据量较大，由 Celery 任务异步执行，
    此用例仅做现金流回填与数据验证。
    """

    def __init__(
        self,
        account_repo: AccountRepositoryProtocol,
        cash_flow_repo: UnifiedCashFlowRepositoryProtocol,
        daily_net_value_repo: DailyNetValueRepositoryProtocol,
        capital_flow_repo: CapitalFlowRepositoryProtocol | None = None,
    ) -> None:
        self._account_repo = account_repo
        self._cf_repo = cash_flow_repo
        self._dnv_repo = daily_net_value_repo
        self._capital_flow_repo = capital_flow_repo

    def execute(self, account_id: int) -> dict[str, Any]:
        """
        Returns:
            summary dict with keys: account_id, initial_capital_written,
            mirrored_capital_flows, dnv_record_count, warnings
        """
        warnings: list[str] = []

        account = self._account_repo.get_by_id(account_id)
        if account is None:
            raise ValueError(f"Account {account_id} not found")

        # Step 1: 写入初始入金
        initial_capital = float(account.get("initial_capital", 0))
        start_date = account.get("start_date")
        if start_date is None:
            warnings.append("账户缺少 start_date，无法回填初始入金")
            initial_capital_written = False
        else:
            self._cf_repo.create_initial_capital(
                account_id=account_id,
                amount=initial_capital,
                flow_date=start_date,
            )
            initial_capital_written = True

        # Step 2: 真实盘 — 镜像 CapitalFlowModel
        mirrored_capital_flows = 0
        account_type = account.get("account_type", "simulated")
        if account_type == "real" and self._capital_flow_repo is not None:
            capital_flows = self._capital_flow_repo.list_for_account_via_ledger(account_id)
            for cf in capital_flows:
                self._cf_repo.mirror_from_capital_flow(account_id, cf)
                mirrored_capital_flows += 1
            if not capital_flows:
                warnings.append("真实盘账户：未找到对应 portfolio 映射或 CapitalFlowModel 无记录")
        elif account_type == "real" and self._capital_flow_repo is None:
            warnings.append("真实盘账户：未注入 capital_flow_repo，跳过 CapitalFlowModel 镜像")

        # Step 3: 验证净值序列
        dnv_records = self._dnv_repo.list_range(account_id)
        dnv_count = len(dnv_records)
        if dnv_count == 0:
            warnings.append("无日净值数据，业绩指标无法计算；请确认账户已有交易记录")

        return {
            "account_id": account_id,
            "initial_capital_written": initial_capital_written,
            "mirrored_capital_flows": mirrored_capital_flows,
            "dnv_record_count": dnv_count,
            "warnings": warnings,
        }


# ---------------------------------------------------------------------------
# BenchmarkCRUDUseCase
# ---------------------------------------------------------------------------


class BenchmarkCRUDUseCase:
    """
    账户基准成分 CRUD 用例。

    对应 GET|PUT /api/simulated-trading/accounts/{id}/benchmarks/
    PUT 时强制归一化权重（总和归到 1.0），总权重必须 > 0。
    """

    def __init__(self, benchmark_repo: BenchmarkComponentRepositoryProtocol) -> None:
        self._repo = benchmark_repo

    def get(self, account_id: int) -> list[BenchmarkComponent]:
        """获取账户所有激活基准成分。"""
        dicts = self._repo.list_active(account_id)
        return [
            BenchmarkComponent(
                account_id=account_id,
                benchmark_code=d["benchmark_code"],
                weight=float(d["weight"]),
                display_name=d.get("display_name", ""),
                sort_order=int(d.get("sort_order", 0)),
                is_active=bool(d.get("is_active", True)),
            )
            for d in dicts
        ]

    def put(self, account_id: int, components: list[dict[str, Any]]) -> list[BenchmarkComponent]:
        """
        覆盖写入基准成分（归一化权重）。

        Args:
            components: [{"benchmark_code": ..., "weight": ..., "display_name": ..., "sort_order": ...}, ...]

        Raises:
            ValueError: 总权重为 0 或列表为空
        """
        if not components:
            raise ValueError("至少需要配置 1 个基准成分")

        total_weight = sum(float(c.get("weight", 0)) for c in components)
        if total_weight <= 0:
            raise ValueError("所有基准成分权重之和必须大于 0")

        normalized = [
            {
                **c,
                "weight": float(c.get("weight", 0)) / total_weight,
                "is_active": True,
            }
            for c in components
        ]
        self._repo.upsert_components(account_id, normalized)
        return self.get(account_id)
