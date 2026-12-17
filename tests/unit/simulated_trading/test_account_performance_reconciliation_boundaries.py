"""Boundary coverage for account performance reconciliation inputs."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from apps.simulated_trading.domain.account_performance_reconciliation import (
    AccountCashFlow,
    AccountReconciliationInput,
    classify_account_cash_flows,
    reconcile_account_value,
)


def _valid_input() -> AccountReconciliationInput:
    return AccountReconciliationInput(
        opening_value=Decimal("100.00"),
        closing_value=Decimal("100.00"),
        cash_flows=classify_account_cash_flows([]),
        realized_pnl=Decimal("0.00"),
        opening_unrealized_pnl=Decimal("0.00"),
        closing_unrealized_pnl=Decimal("0.00"),
        actual_fees=Decimal("0.00"),
        cash_verified=True,
        value_history_verified=True,
    )


@pytest.mark.parametrize("flow_type", ["", " padded ", "x" * 51])
def test_cash_flow_rejects_invalid_type_tokens(flow_type: str) -> None:
    with pytest.raises(ValueError, match="type"):
        AccountCashFlow(flow_type, Decimal("1.00"), date(2026, 1, 1))


def test_cash_flow_rejects_non_date_value() -> None:
    with pytest.raises(ValueError, match="date"):
        AccountCashFlow("deposit", Decimal("1.00"), "2026-01-01")  # type: ignore[arg-type]


@pytest.mark.parametrize("flows", ["not-a-sequence-of-flows", [None]])
def test_classification_rejects_untyped_rows(flows: object) -> None:
    with pytest.raises(ValueError, match="flow"):
        classify_account_cash_flows(flows)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("cash_flows", None),
        ("cash_verified", 1),
        ("value_history_verified", 1),
    ],
)
def test_reconciliation_input_rejects_invalid_states(field_name: str, value: object) -> None:
    with pytest.raises(ValueError):
        replace(_valid_input(), **{field_name: value})


def test_reconciliation_rejects_untyped_top_level_input() -> None:
    with pytest.raises(ValueError, match="input"):
        reconcile_account_value(None)  # type: ignore[arg-type]


def test_unverified_value_history_limits_residual() -> None:
    result = reconcile_account_value(replace(_valid_input(), value_history_verified=False))

    assert result.status == "limited"
    assert "DAILY_VALUE_HISTORY_UNVERIFIED" in result.reason_codes
    assert result.residual is None


def test_missing_daily_observations_are_unavailable() -> None:
    result = reconcile_account_value(replace(_valid_input(), opening_value=None))

    assert result.status == "unavailable"
    assert "DAILY_VALUE_OBSERVATIONS_MISSING" in result.reason_codes
    assert result.net_account_change is None


def test_missing_realized_pnl_remains_limited() -> None:
    result = reconcile_account_value(replace(_valid_input(), realized_pnl=None))

    assert result.status == "limited"
    assert "REALIZED_PNL_INCOMPLETE" in result.reason_codes
    assert result.residual is None
