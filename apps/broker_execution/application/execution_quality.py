"""Map existing broker order facts into the versioned execution-quality report."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, cast

from apps.broker_execution.domain.execution_quality import (
    ExecutionBenchmark,
    ExecutionFill,
    ExecutionQualityInput,
    build_execution_quality_report,
)


def _decimal(value: object, *, field_name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError(f"{field_name} must be numeric")
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return result


def _datetime(value: object, *, required: bool) -> datetime | None:
    if value is None or value == "":
        if required:
            raise ValueError("required source clock is missing")
        return None
    parsed = (
        value
        if isinstance(value, datetime)
        else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    )
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        if required:
            raise ValueError("required source clock must be timezone-aware")
        return None
    return parsed


def _invalid_payload(order_id: str) -> dict[str, Any]:
    """Return a stable fail-closed report for contradictory order or fill facts."""

    return {
        "schema_version": "execution-quality.v1",
        "status": "unavailable",
        "client_order_id": order_id,
        "ordered_quantity": None,
        "filled_quantity": None,
        "unfilled_quantity": None,
        "actual_fill_vwap": None,
        "benchmarks": [],
        "benchmark_comparisons": [],
        "actual_fees": None,
        "fees_included_in_price_slippage": False,
        "delay_cost": None,
        "opportunity_cost": None,
        "net_execution_cost": None,
        "fill_source_observations": [],
        "reason_codes": ["ORDER_FILL_FACTS_INVALID"],
        "price_precision": "0.0001",
        "money_precision": "0.01",
        "permission": "display_only",
        "must_not_use_for_decision": True,
    }


def build_order_execution_quality_report(order: Mapping[str, object]) -> dict[str, Any]:
    """Build a display-only report without fetching prices or mutating broker facts."""

    order_id = str(order.get("client_order_id") or "unknown")
    try:
        created_at = _datetime(order.get("created_at"), required=True)
        assert created_at is not None
        benchmarks: list[ExecutionBenchmark] = []
        if order.get("limit_price") is not None:
            benchmarks.append(
                ExecutionBenchmark(
                    kind="limit",
                    price=_decimal(order["limit_price"], field_name="limit_price"),
                    source="broker_order_limit",
                    source_observed_at=created_at,
                    available_at=created_at,
                )
            )
        raw_fills = order.get("fills") or []
        if not isinstance(raw_fills, Sequence) or isinstance(raw_fills, (str, bytes)):
            raise ValueError("fills must be a sequence")
        fills: list[ExecutionFill] = []
        for raw in raw_fills:
            if not isinstance(raw, Mapping):
                raise ValueError("fill must be a mapping")
            occurred_at = _datetime(raw.get("occurred_at"), required=True)
            received_at = _datetime(raw.get("received_at"), required=True)
            assert occurred_at is not None and received_at is not None
            fills.append(
                ExecutionFill(
                    broker_trade_id=str(raw["broker_trade_id"]),
                    quantity=_decimal(raw["quantity"], field_name="fill.quantity"),
                    price=_decimal(raw["price"], field_name="fill.price"),
                    amount=_decimal(raw["amount"], field_name="fill.amount"),
                    occurred_at=occurred_at,
                    source_observed_at=_datetime(raw.get("broker_source_at"), required=False),
                    available_at=received_at,
                )
            )
        raw_side = order["side"]
        if raw_side not in {"BUY", "SELL"}:
            raise ValueError("order side is invalid")
        side = cast(Literal["BUY", "SELL"], raw_side)
        recorded_vwap = order.get("average_fill_price")
        report = build_execution_quality_report(
            ExecutionQualityInput(
                client_order_id=order_id,
                side=side,
                ordered_quantity=_decimal(order["quantity"], field_name="order.quantity"),
                recorded_filled_quantity=_decimal(
                    order["filled_quantity"], field_name="order.filled_quantity"
                ),
                recorded_fill_vwap=(
                    _decimal(recorded_vwap, field_name="order.average_fill_price")
                    if recorded_vwap is not None
                    else None
                ),
                fills=tuple(fills),
                benchmarks=tuple(benchmarks),
                actual_fees=None,
                order_created_at=created_at,
                submitted_at=_datetime(order.get("submitted_at"), required=False),
            )
        )
        return report.to_payload()
    except (ArithmeticError, KeyError, TypeError, ValueError):
        return _invalid_payload(order_id)


__all__ = ["build_order_execution_quality_report"]
