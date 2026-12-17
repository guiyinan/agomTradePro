"""Golden calculations for versioned broker execution-quality reports."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from apps.broker_execution.domain.execution_quality import (
    ExecutionBenchmark,
    ExecutionFill,
    ExecutionQualityInput,
    build_execution_quality_report,
)

T0 = datetime(2026, 5, 20, 9, 30, tzinfo=UTC)


def _benchmark(kind: str, price: str, *, offset: int = 0) -> ExecutionBenchmark:
    return ExecutionBenchmark(
        kind=kind,
        price=Decimal(price),
        source=f"test-{kind}",
        source_observed_at=T0 + timedelta(minutes=offset),
        available_at=T0 + timedelta(minutes=offset, seconds=1),
    )


def _fill(trade_id: str, price: str, amount: str, *, offset: int = 3) -> ExecutionFill:
    return ExecutionFill(
        broker_trade_id=trade_id,
        quantity=Decimal("30"),
        price=Decimal(price),
        amount=Decimal(amount),
        occurred_at=T0 + timedelta(minutes=offset),
        source_observed_at=T0 + timedelta(minutes=offset),
        available_at=T0 + timedelta(minutes=offset, seconds=1),
    )


def _input(side: str = "BUY") -> ExecutionQualityInput:
    return ExecutionQualityInput(
        client_order_id="order-1",
        side=side,
        ordered_quantity=Decimal("100"),
        recorded_filled_quantity=Decimal("60"),
        recorded_fill_vwap=Decimal("10.20"),
        fills=(_fill("f1", "10.10", "303.00"), _fill("f2", "10.30", "309.00")),
        benchmarks=(
            _benchmark("decision", "10.00"),
            _benchmark("arrival", "10.10", offset=1),
            _benchmark("limit", "10.15", offset=1),
            _benchmark("terminal", "10.50", offset=5),
        ),
        actual_fees=Decimal("2.00"),
        order_created_at=T0,
        submitted_at=T0 + timedelta(minutes=2),
    )


def test_buy_partial_fill_reconciles_vwap_slippage_delay_and_opportunity_cost() -> None:
    report = build_execution_quality_report(_input())
    comparisons = {row.benchmark_kind: row for row in report.benchmark_comparisons}

    assert report.schema_version == "execution-quality.v1"
    assert report.status == "complete"
    assert report.actual_fill_vwap == Decimal("10.20")
    assert report.filled_quantity == Decimal("60")
    assert report.unfilled_quantity == Decimal("40")
    assert comparisons["decision"].price_slippage == Decimal("12.00")
    assert comparisons["arrival"].price_slippage == Decimal("6.00")
    assert comparisons["limit"].price_slippage == Decimal("3.00")
    assert report.delay_cost == Decimal("10.00")
    assert report.opportunity_cost == Decimal("16.00")
    assert report.actual_fees == Decimal("2.00")
    assert report.net_execution_cost == Decimal("8.00")
    assert report.fees_included_in_price_slippage is False
    assert report.reason_codes == ()


def test_sell_direction_uses_opposite_price_sign_and_zero_unfilled_is_known() -> None:
    data = _input("SELL")
    object.__setattr__(data, "ordered_quantity", Decimal("60"))
    object.__setattr__(data, "recorded_filled_quantity", Decimal("60"))
    object.__setattr__(data, "recorded_fill_vwap", Decimal("9.90"))
    object.__setattr__(
        data, "fills", (_fill("f1", "9.80", "294.00"), _fill("f2", "10.00", "300.00"))
    )
    object.__setattr__(
        data,
        "benchmarks",
        (
            _benchmark("decision", "10.10"),
            _benchmark("arrival", "10.00", offset=1),
            _benchmark("limit", "9.95", offset=1),
            _benchmark("terminal", "9.50", offset=5),
        ),
    )
    object.__setattr__(data, "actual_fees", Decimal("0.00"))

    report = build_execution_quality_report(data)
    comparisons = {row.benchmark_kind: row for row in report.benchmark_comparisons}

    assert comparisons["arrival"].price_slippage == Decimal("6.00")
    assert report.delay_cost == Decimal("6.00")
    assert report.unfilled_quantity == Decimal("0")
    assert report.opportunity_cost == Decimal("0.00")


def test_missing_benchmarks_source_times_and_fees_remain_unavailable_not_zero() -> None:
    limit = _benchmark("limit", "10.15", offset=1)
    object.__setattr__(limit, "source_observed_at", None)
    data = ExecutionQualityInput(
        client_order_id="order-limited",
        side="BUY",
        ordered_quantity=Decimal("100"),
        recorded_filled_quantity=Decimal("60"),
        recorded_fill_vwap=Decimal("10.20"),
        fills=(_fill("f1", "10.10", "303.00"), _fill("f2", "10.30", "309.00")),
        benchmarks=(limit,),
        actual_fees=None,
        order_created_at=T0,
        submitted_at=None,
    )

    report = build_execution_quality_report(data)
    comparisons = {row.benchmark_kind: row for row in report.benchmark_comparisons}

    assert report.status == "limited"
    assert report.actual_fill_vwap == Decimal("10.20")
    assert comparisons["decision"].price_slippage is None
    assert comparisons["arrival"].price_slippage is None
    assert comparisons["limit"].price_slippage is None
    assert comparisons["limit"].reason_code == "BENCHMARK_SOURCE_TIME_MISSING"
    assert report.delay_cost is None
    assert report.opportunity_cost is None
    assert report.actual_fees is None
    assert report.net_execution_cost is None
    assert "DECISION_BENCHMARK_UNAVAILABLE" in report.reason_codes
    assert "ACTUAL_FEES_UNAVAILABLE" in report.reason_codes


def test_no_fills_is_unavailable_and_does_not_create_zero_vwap_or_slippage() -> None:
    data = ExecutionQualityInput(
        client_order_id="order-empty",
        side="BUY",
        ordered_quantity=Decimal("100"),
        recorded_filled_quantity=Decimal("0"),
        recorded_fill_vwap=None,
        fills=(),
        benchmarks=(_benchmark("limit", "10.15"),),
        actual_fees=None,
        order_created_at=T0,
        submitted_at=None,
    )

    report = build_execution_quality_report(data)

    assert report.status == "unavailable"
    assert report.actual_fill_vwap is None
    assert all(row.price_slippage is None for row in report.benchmark_comparisons)
    assert "NO_EXECUTED_FILLS" in report.reason_codes


def test_duplicate_fill_identities_and_recorded_vwap_drift_are_rejected() -> None:
    duplicate = _input()
    object.__setattr__(
        duplicate, "fills", (_fill("f1", "10.10", "303.00"), _fill("f1", "10.30", "309.00"))
    )
    with pytest.raises(ValueError, match="unique"):
        build_execution_quality_report(duplicate)

    drifted = _input()
    object.__setattr__(drifted, "recorded_fill_vwap", Decimal("10.25"))
    with pytest.raises(ValueError, match="VWAP"):
        build_execution_quality_report(drifted)
