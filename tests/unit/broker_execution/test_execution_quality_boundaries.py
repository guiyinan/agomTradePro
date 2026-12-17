"""Boundary and payload coverage for execution-quality calculations."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from apps.broker_execution.domain.execution_quality import (
    build_execution_quality_report,
)
from tests.unit.broker_execution.test_execution_quality import T0, _benchmark, _fill, _input


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "unknown"},
        {"price": Decimal("0")},
        {"source": " "},
        {"source_observed_at": datetime(2026, 5, 20, 9, 30)},
        {"available_at": T0 - timedelta(seconds=1)},
    ],
)
def test_invalid_benchmark_facts_are_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        replace(_benchmark("limit", "10.00"), **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"broker_trade_id": " "},
        {"quantity": Decimal("0")},
        {"occurred_at": datetime(2026, 5, 20, 9, 30)},
        {"available_at": T0},
        {"source_observed_at": T0 + timedelta(days=1)},
    ],
)
def test_invalid_fill_facts_are_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        replace(_fill("f1", "10.10", "303.00"), **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"client_order_id": " "},
        {"side": "HOLD"},
        {"ordered_quantity": Decimal("0")},
        {"recorded_filled_quantity": Decimal("101")},
        {"fills": []},
        {"actual_fees": Decimal("-1")},
        {"submitted_at": datetime(2026, 5, 20, 9, 30)},
    ],
)
def test_invalid_order_facts_are_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        replace(_input(), **changes)


def test_duplicate_benchmarks_and_fill_quantity_drift_are_rejected() -> None:
    duplicate = replace(_input(), benchmarks=(_benchmark("limit", "10"), _benchmark("limit", "11")))
    with pytest.raises(ValueError, match="unique"):
        build_execution_quality_report(duplicate)

    drifted = replace(_input(), recorded_filled_quantity=Decimal("50"))
    with pytest.raises(ValueError, match="quantity"):
        build_execution_quality_report(drifted)


def test_payload_preserves_unknowns_and_missing_fill_source_clock() -> None:
    fills = list(_input().fills)
    fills[0] = replace(fills[0], source_observed_at=None)
    report = build_execution_quality_report(replace(_input(), fills=tuple(fills)))

    assert "FILL_BROKER_SOURCE_TIME_MISSING" in report.reason_codes
    payload = report.to_payload()
    assert payload["schema_version"] == "execution-quality.v1"
    assert payload["actual_fill_vwap"] == "10.2000"
    assert payload["benchmark_comparisons"][0]["price_slippage"] == "12.00"
    assert payload["fill_source_observations"][0]["source_observed_at"] is None
    assert payload["submitted_at"] is not None


def test_unavailable_payload_does_not_coerce_missing_values_to_zero() -> None:
    data = replace(
        _input(),
        recorded_filled_quantity=Decimal("0"),
        recorded_fill_vwap=None,
        fills=(),
        actual_fees=None,
        submitted_at=None,
    )
    payload = build_execution_quality_report(data).to_payload()

    assert payload["status"] == "unavailable"
    assert payload["actual_fill_vwap"] is None
    assert payload["actual_fees"] is None
    assert payload["submitted_at"] is None
    assert all(row["price_slippage"] is None for row in payload["benchmark_comparisons"])
