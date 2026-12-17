"""Cash-flow classification and exact account-value reconciliation."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from .fee_correction import (
    require_exact_signed_ledger_money,
    subtract_ledger_money,
    sum_signed_ledger_money,
)

_EXTERNAL_FLOW_TYPES = frozenset({"initial_capital", "deposit", "withdrawal"})


@dataclass(frozen=True, slots=True)
class AccountCashFlow:
    """One dated account cash flow with an explicit source classification."""

    flow_type: str
    amount: Decimal
    flow_date: date

    def __post_init__(self) -> None:
        """Require a bounded type token, exact ledger money, and a real date."""

        if (
            type(self.flow_type) is not str
            or not self.flow_type
            or self.flow_type.strip() != self.flow_type
            or len(self.flow_type) > 50
        ):
            raise ValueError("cash-flow type is invalid")
        require_exact_signed_ledger_money(self.amount, "cash_flow.amount")
        if type(self.flow_date) is not date:
            raise ValueError("cash-flow date is invalid")


@dataclass(frozen=True, slots=True)
class AccountCashFlowClassification:
    """Separate external financing, investment income, and unclassified flows."""

    external_flows: tuple[tuple[date, Decimal], ...]
    external_total: Decimal
    dividend_total: Decimal
    interest_total: Decimal
    unclassified_total: Decimal
    unclassified_count: int


@dataclass(frozen=True, slots=True)
class AccountReconciliationInput:
    """Independent observed and ledger components for one account interval."""

    opening_value: Decimal | None
    closing_value: Decimal | None
    cash_flows: AccountCashFlowClassification
    realized_pnl: Decimal | None
    opening_unrealized_pnl: Decimal | None
    closing_unrealized_pnl: Decimal | None
    actual_fees: Decimal | None
    cash_verified: bool
    value_history_verified: bool

    def __post_init__(self) -> None:
        """Validate every value before entering exact ledger arithmetic."""

        for field_name in (
            "opening_value",
            "closing_value",
            "realized_pnl",
            "opening_unrealized_pnl",
            "closing_unrealized_pnl",
            "actual_fees",
        ):
            value = getattr(self, field_name)
            if value is not None:
                require_exact_signed_ledger_money(value, field_name)
        if type(self.cash_flows) is not AccountCashFlowClassification:
            raise ValueError("cash-flow classification is invalid")
        if type(self.cash_verified) is not bool:
            raise ValueError("cash verification state must be boolean")
        if type(self.value_history_verified) is not bool:
            raise ValueError("value-history verification state must be boolean")


@dataclass(frozen=True, slots=True)
class AccountLedgerReconciliation:
    """Observed account change, disclosed components, and unexplained residual."""

    status: Literal["reconciled", "limited", "unavailable"]
    opening_value: Decimal | None
    closing_value: Decimal | None
    net_account_change: Decimal | None
    investment_result: Decimal | None
    realized_pnl: Decimal | None
    unrealized_pnl_change: Decimal | None
    actual_fees: Decimal | None
    residual: Decimal | None
    reason_codes: tuple[str, ...]


def classify_account_cash_flows(
    flows: Sequence[AccountCashFlow],
) -> AccountCashFlowClassification:
    """Classify flows without treating dividends or unknown adjustments as deposits."""

    if not isinstance(flows, Sequence) or isinstance(flows, (str, bytes)):
        raise ValueError("cash flows must be a typed sequence")
    checked: list[AccountCashFlow] = []
    for flow in flows:
        if type(flow) is not AccountCashFlow:
            raise ValueError("cash flow must be an AccountCashFlow")
        flow.__post_init__()
        checked.append(flow)
    external = tuple(
        (flow.flow_date, flow.amount) for flow in checked if flow.flow_type in _EXTERNAL_FLOW_TYPES
    )
    dividends = tuple(flow.amount for flow in checked if flow.flow_type == "dividend")
    interest = tuple(flow.amount for flow in checked if flow.flow_type == "interest")
    unclassified = tuple(
        flow.amount
        for flow in checked
        if flow.flow_type not in _EXTERNAL_FLOW_TYPES | {"dividend", "interest"}
    )
    return AccountCashFlowClassification(
        external_flows=external,
        external_total=sum_signed_ledger_money(
            tuple(amount for _, amount in external), "cash_flow.external_total"
        ),
        dividend_total=sum_signed_ledger_money(dividends, "cash_flow.dividend_total"),
        interest_total=sum_signed_ledger_money(interest, "cash_flow.interest_total"),
        unclassified_total=sum_signed_ledger_money(unclassified, "cash_flow.unclassified_total"),
        unclassified_count=len(unclassified),
    )


def reconcile_account_value(
    data: AccountReconciliationInput,
) -> AccountLedgerReconciliation:
    """Reconcile observed value against PnL and income while retaining limitations.

    Actual fees are disclosed separately and are not subtracted again: effective
    realized and unrealized PnL already include their applicable cost basis.
    """

    if type(data) is not AccountReconciliationInput:
        raise ValueError("account reconciliation input is invalid")
    data.__post_init__()
    reasons: list[str] = []
    if not data.cash_verified:
        reasons.append("ACCOUNT_CASH_UNVERIFIED")
    if not data.value_history_verified:
        reasons.append("DAILY_VALUE_HISTORY_UNVERIFIED")
    if data.cash_flows.unclassified_count:
        reasons.append("UNCLASSIFIED_CASH_FLOW")
    if data.actual_fees is None:
        reasons.append("ACTUAL_FEES_INCOMPLETE")
    if data.opening_value is None or data.closing_value is None:
        reasons.append("DAILY_VALUE_OBSERVATIONS_MISSING")
        return AccountLedgerReconciliation(
            status="unavailable",
            opening_value=data.opening_value,
            closing_value=data.closing_value,
            net_account_change=None,
            investment_result=None,
            realized_pnl=data.realized_pnl,
            unrealized_pnl_change=None,
            actual_fees=data.actual_fees,
            residual=None,
            reason_codes=tuple(reasons),
        )

    net_change = subtract_ledger_money(
        data.closing_value, data.opening_value, "reconciliation.net_account_change"
    )
    investment_result = subtract_ledger_money(
        net_change, data.cash_flows.external_total, "reconciliation.investment_result"
    )
    unrealized_change: Decimal | None = None
    if data.opening_unrealized_pnl is not None and data.closing_unrealized_pnl is not None:
        unrealized_change = subtract_ledger_money(
            data.closing_unrealized_pnl,
            data.opening_unrealized_pnl,
            "reconciliation.unrealized_pnl_change",
        )
    else:
        reasons.append("POSITION_VALUATION_PNL_MISSING")
    if data.realized_pnl is None:
        reasons.append("REALIZED_PNL_INCOMPLETE")

    residual: Decimal | None = None
    if (
        data.cash_verified
        and data.value_history_verified
        and not data.cash_flows.unclassified_count
        and data.realized_pnl is not None
        and unrealized_change is not None
        and data.actual_fees is not None
    ):
        explained = sum_signed_ledger_money(
            (
                data.realized_pnl,
                unrealized_change,
                data.cash_flows.dividend_total,
                data.cash_flows.interest_total,
            ),
            "reconciliation.explained_investment_result",
        )
        residual = subtract_ledger_money(investment_result, explained, "reconciliation.residual")
        if residual != Decimal("0.00"):
            reasons.append("LEDGER_RECONCILIATION_RESIDUAL")
    return AccountLedgerReconciliation(
        status="limited" if reasons else "reconciled",
        opening_value=data.opening_value,
        closing_value=data.closing_value,
        net_account_change=net_change,
        investment_result=investment_result,
        realized_pnl=data.realized_pnl,
        unrealized_pnl_change=unrealized_change,
        actual_fees=data.actual_fees,
        residual=residual,
        reason_codes=tuple(reasons),
    )


__all__ = [
    "AccountCashFlow",
    "AccountCashFlowClassification",
    "AccountLedgerReconciliation",
    "AccountReconciliationInput",
    "classify_account_cash_flows",
    "reconcile_account_value",
]
