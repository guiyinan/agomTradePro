"""Golden cases for account cash-flow and value reconciliation."""

from datetime import date
from decimal import Decimal

import pytest

from apps.simulated_trading.domain.account_performance_reconciliation import (
    AccountCashFlow,
    AccountReconciliationInput,
    classify_account_cash_flows,
    reconcile_account_value,
)


def test_cash_flow_classification_separates_external_income_and_unknown() -> None:
    flows = [
        AccountCashFlow("initial_capital", Decimal("100.00"), date(2026, 1, 1)),
        AccountCashFlow("deposit", Decimal("20.00"), date(2026, 1, 2)),
        AccountCashFlow("withdrawal", Decimal("-5.00"), date(2026, 1, 3)),
        AccountCashFlow("dividend", Decimal("3.00"), date(2026, 1, 3)),
        AccountCashFlow("interest", Decimal("1.00"), date(2026, 1, 3)),
        AccountCashFlow("adjustment", Decimal("7.00"), date(2026, 1, 3)),
        AccountCashFlow("legacy_unknown", Decimal("9.00"), date(2026, 1, 3)),
    ]

    result = classify_account_cash_flows(flows)

    assert result.external_total == Decimal("115.00")
    assert result.dividend_total == Decimal("3.00")
    assert result.interest_total == Decimal("1.00")
    assert result.unclassified_total == Decimal("16.00")
    assert result.unclassified_count == 2
    assert [(day, amount) for day, amount in result.external_flows] == [
        (date(2026, 1, 1), Decimal("100.00")),
        (date(2026, 1, 2), Decimal("20.00")),
        (date(2026, 1, 3), Decimal("-5.00")),
    ]


def test_value_reconciliation_preserves_declared_components_and_zero_residual() -> None:
    flows = classify_account_cash_flows(
        [AccountCashFlow("dividend", Decimal("10.00"), date(2026, 1, 3))]
    )

    result = reconcile_account_value(
        AccountReconciliationInput(
            opening_value=Decimal("100.00"),
            closing_value=Decimal("130.00"),
            cash_flows=flows,
            realized_pnl=Decimal("5.00"),
            opening_unrealized_pnl=Decimal("0.00"),
            closing_unrealized_pnl=Decimal("15.00"),
            actual_fees=Decimal("2.00"),
            cash_verified=True,
            value_history_verified=True,
        )
    )

    assert result.status == "reconciled"
    assert result.net_account_change == Decimal("30.00")
    assert result.investment_result == Decimal("30.00")
    assert result.unrealized_pnl_change == Decimal("15.00")
    assert result.residual == Decimal("0.00")
    assert result.actual_fees == Decimal("2.00")
    assert result.reason_codes == ()


@pytest.mark.parametrize(
    ("cash_verified", "opening_unrealized", "actual_fees", "expected_reason"),
    [
        (False, Decimal("0.00"), Decimal("0.00"), "ACCOUNT_CASH_UNVERIFIED"),
        (True, None, Decimal("0.00"), "POSITION_VALUATION_PNL_MISSING"),
        (True, Decimal("0.00"), None, "ACTUAL_FEES_INCOMPLETE"),
    ],
)
def test_incomplete_reconciliation_keeps_residual_unknown(
    cash_verified: bool,
    opening_unrealized: Decimal | None,
    actual_fees: Decimal | None,
    expected_reason: str,
) -> None:
    result = reconcile_account_value(
        AccountReconciliationInput(
            opening_value=Decimal("100.00"),
            closing_value=Decimal("105.00"),
            cash_flows=classify_account_cash_flows([]),
            realized_pnl=Decimal("0.00"),
            opening_unrealized_pnl=opening_unrealized,
            closing_unrealized_pnl=Decimal("0.00"),
            actual_fees=actual_fees,
            cash_verified=cash_verified,
            value_history_verified=True,
        )
    )

    assert result.status == "limited"
    assert expected_reason in result.reason_codes
    assert result.residual is None


def test_unclassified_flow_and_nonzero_residual_remain_visible() -> None:
    unclassified = reconcile_account_value(
        AccountReconciliationInput(
            opening_value=Decimal("100.00"),
            closing_value=Decimal("105.00"),
            cash_flows=classify_account_cash_flows(
                [AccountCashFlow("adjustment", Decimal("5.00"), date(2026, 1, 2))]
            ),
            realized_pnl=Decimal("0.00"),
            opening_unrealized_pnl=Decimal("0.00"),
            closing_unrealized_pnl=Decimal("0.00"),
            actual_fees=Decimal("0.00"),
            cash_verified=True,
            value_history_verified=True,
        )
    )
    residual = reconcile_account_value(
        AccountReconciliationInput(
            opening_value=Decimal("100.00"),
            closing_value=Decimal("105.00"),
            cash_flows=classify_account_cash_flows([]),
            realized_pnl=Decimal("0.00"),
            opening_unrealized_pnl=Decimal("0.00"),
            closing_unrealized_pnl=Decimal("0.00"),
            actual_fees=Decimal("0.00"),
            cash_verified=True,
            value_history_verified=True,
        )
    )

    assert unclassified.residual is None
    assert "UNCLASSIFIED_CASH_FLOW" in unclassified.reason_codes
    assert residual.residual == Decimal("5.00")
    assert "LEDGER_RECONCILIATION_RESIDUAL" in residual.reason_codes
