"""Performance application use-case correctness tests."""

from datetime import date
from decimal import Decimal

import pytest

from apps.simulated_trading.application.performance_use_cases import (
    GetAccountPerformanceReportUseCase,
)
from apps.simulated_trading.domain.services import PerformanceCalculatorService


class AccountRepo:
    def __init__(self, account: dict[str, object] | None = None) -> None:
        self._account = account or {
            "account_id": 1,
            "initial_capital": 100.0,
            "start_date": date(2026, 1, 1),
            "account_type": "simulated",
            "cash_known": True,
            "cash_reconciliation_status": "simulated_ledger",
        }

    def get_by_id(self, account_id: int) -> dict[str, object] | None:
        if account_id != 1:
            return None
        return self._account


class DailyNetValueRepo:
    def list_range(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, object]]:
        return [
            {
                "record_date": date(2026, 1, 1),
                "total_value": 100.0,
                "market_value": 0.0,
                "correction_coverage_known": True,
            },
            {
                "record_date": date(2026, 1, 2),
                "total_value": 101.0,
                "market_value": 0.0,
                "correction_coverage_known": True,
            },
            {
                "record_date": date(2026, 1, 3),
                "total_value": 102.0,
                "market_value": 0.0,
                "correction_coverage_known": True,
            },
        ]


class CashFlowRepo:
    def __init__(self, records: list[dict[str, object]] | None = None) -> None:
        self._records = records or []

    def list_for_account(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, object]]:
        return self._records


class BenchmarkRepo:
    def list_active(self, account_id: int) -> list[dict[str, object]]:
        return [
            {"benchmark_code": "INDEX_A", "weight": 0.25},
            {"benchmark_code": "INDEX_B", "weight": 0.75},
        ]


class MarketDataRepo:
    def __init__(self, *, missing_code: str | None = None) -> None:
        self.missing_code = missing_code

    def get_index_cumulative_return(
        self,
        index_code: str,
        start_date: date,
        end_date: date,
    ) -> float | None:
        if index_code == self.missing_code:
            return None
        return {"INDEX_A": 10.0, "INDEX_B": 20.0}[index_code]

    def get_index_daily_returns(
        self,
        index_code: str,
        start_date: date,
        end_date: date,
    ) -> list[tuple[date, float]]:
        if index_code == "INDEX_A":
            return [
                (date(2026, 1, 2), 0.01),
                (date(2026, 1, 3), 0.02),
            ]
        return [
            (date(2026, 1, 1), 0.99),
            (date(2026, 1, 2), 0.03),
            (date(2026, 1, 3), 0.04),
        ]


class TradeRepo:
    def __init__(
        self,
        *,
        closed: list[dict[str, object]] | None = None,
        executed: list[dict[str, object]] | None = None,
    ) -> None:
        self._closed = closed or []
        self._executed = executed or []

    def list_closed_trades(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, object]]:
        return self._closed

    def list_executed_trades(
        self,
        account_id: int,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, object]]:
        return self._executed


class ValuationRepo:
    def __init__(self, rows_by_date: dict[date, list[dict[str, object]]]) -> None:
        self._rows_by_date = rows_by_date

    def get_for_date(self, account_id: int, record_date: date) -> list[dict[str, object]]:
        return self._rows_by_date.get(record_date, [])


def _use_case(
    *,
    missing_code: str | None = None,
    account: dict[str, object] | None = None,
    cash_flows: list[dict[str, object]] | None = None,
    closed_trades: list[dict[str, object]] | None = None,
    executed_trades: list[dict[str, object]] | None = None,
    valuation_rows: dict[date, list[dict[str, object]]] | None = None,
) -> GetAccountPerformanceReportUseCase:
    return GetAccountPerformanceReportUseCase(
        account_repo=AccountRepo(account),
        daily_net_value_repo=DailyNetValueRepo(),
        cash_flow_repo=CashFlowRepo(cash_flows),
        benchmark_repo=BenchmarkRepo(),
        market_data_repo=MarketDataRepo(missing_code=missing_code),
        trade_history_repo=TradeRepo(closed=closed_trades, executed=executed_trades),
        valuation_snapshot_repo=ValuationRepo(valuation_rows or {}),
    )


def test_composite_benchmark_aligns_components_and_portfolio_by_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, list[float]] = {}

    def capture_beta_alpha(
        portfolio_returns: list[float],
        benchmark_returns: list[float],
        annualized_portfolio_return: float,
        annualized_benchmark_return: float,
    ) -> tuple[float, float]:
        captured["portfolio"] = portfolio_returns
        captured["benchmark"] = benchmark_returns
        return 1.0, 0.0

    def capture_tracking_error(
        portfolio_returns: list[float],
        benchmark_returns: list[float],
    ) -> float:
        captured["tracking_portfolio"] = portfolio_returns
        captured["tracking_benchmark"] = benchmark_returns
        return 1.0

    monkeypatch.setattr(
        PerformanceCalculatorService,
        "calculate_beta_alpha",
        capture_beta_alpha,
    )
    monkeypatch.setattr(
        PerformanceCalculatorService,
        "calculate_tracking_error",
        capture_tracking_error,
    )

    report = _use_case().execute(
        account_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 3),
    )

    assert report.benchmark is not None
    assert report.benchmark.benchmark_return == pytest.approx(17.5)
    assert captured["benchmark"] == pytest.approx([0.025, 0.035])
    assert captured["portfolio"] == pytest.approx([0.01, 1.0 / 101.0])
    assert captured["tracking_benchmark"] == pytest.approx([0.025, 0.035])


def test_missing_benchmark_component_does_not_publish_partial_return() -> None:
    report = _use_case(missing_code="INDEX_A").execute(
        account_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 3),
    )

    assert report.benchmark is not None
    assert report.benchmark.benchmark_return is None
    assert report.benchmark.excess_return is None
    assert any("组合基准指标返回 null" in warning for warning in report.warnings)


def test_performance_report_rejects_reversed_date_range() -> None:
    with pytest.raises(ValueError, match="start_date"):
        _use_case().execute(
            account_id=1,
            start_date=date(2026, 1, 3),
            end_date=date(2026, 1, 1),
        )


def test_dividend_is_investment_income_not_external_cash_flow() -> None:
    report = _use_case(
        cash_flows=[
            {
                "flow_type": "dividend",
                "amount": Decimal("1.00"),
                "flow_date": date(2026, 1, 3),
            }
        ],
        valuation_rows={
            date(2026, 1, 1): [{"unrealized_pnl": Decimal("0.00")}],
            date(2026, 1, 3): [{"unrealized_pnl": Decimal("0.00")}],
        },
    ).execute(
        account_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 3),
    )

    assert report.returns.twr == pytest.approx(2.0)
    assert report.cash_flows.external_total == Decimal("0.00")
    assert report.cash_flows.dividend_total == Decimal("1.00")
    assert report.reconciliation.investment_result == Decimal("2.00")


def test_unclassified_adjustment_is_not_an_external_flow_and_limits_reconciliation() -> None:
    report = _use_case(
        cash_flows=[
            {
                "flow_type": "adjustment",
                "amount": Decimal("5.00"),
                "flow_date": date(2026, 1, 3),
            }
        ]
    ).execute(
        account_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 3),
    )

    assert report.returns.twr == pytest.approx(2.0)
    assert report.cash_flows.external_total == Decimal("0.00")
    assert report.cash_flows.unclassified_total == Decimal("5.00")
    assert report.reconciliation.residual is None
    assert "UNCLASSIFIED_CASH_FLOW" in report.reconciliation.reason_codes


def test_unverified_real_account_cash_blocks_complete_performance_metrics() -> None:
    report = _use_case(
        account={
            "account_id": 1,
            "initial_capital": 100.0,
            "start_date": date(2026, 1, 1),
            "account_type": "real",
            "cash_known": False,
            "cash_reconciliation_status": "quantity_only",
        }
    ).execute(
        account_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 3),
    )

    assert report.returns.twr is None
    assert report.returns.mwr is None
    assert report.risk.volatility is None
    assert report.risk.max_drawdown is None
    assert report.ratios.sharpe is None
    assert report.reconciliation.status == "limited"
    assert "ACCOUNT_CASH_UNVERIFIED" in report.reconciliation.reason_codes


def test_reconciliation_reports_actual_fees_and_zero_residual() -> None:
    report = _use_case(
        closed_trades=[
            {
                "effective_realized_pnl": 1.0,
                "realized_pnl": 1.0,
                "cost_basis_known": True,
                "fee_amounts_known": True,
            }
        ],
        executed_trades=[
            {
                "effective_commission": 0.1,
                "commission": 0.1,
                "effective_total_cost": 100.2,
                "total_cost": 100.2,
                "effective_transfer_fee": 0.05,
                "transfer_fee": 0.05,
                "effective_stamp_duty": 0.05,
                "stamp_duty": 0.05,
                "fee_amounts_known": True,
            }
        ],
        valuation_rows={
            date(2026, 1, 1): [{"unrealized_pnl": Decimal("0.00")}],
            date(2026, 1, 3): [{"unrealized_pnl": Decimal("1.00")}],
        },
    ).execute(
        account_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 3),
    )

    assert report.reconciliation.status == "reconciled"
    assert report.reconciliation.actual_fees == Decimal("0.20")
    assert report.reconciliation.residual == Decimal("0.00")
    assert report.reconciliation.reason_codes == ()
