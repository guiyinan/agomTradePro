"""Versioned, source-time-preserving execution-quality calculations."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Literal

BenchmarkKind = Literal["decision", "arrival", "limit", "terminal"]
ReportStatus = Literal["complete", "limited", "unavailable"]
_PRICE_QUANTUM = Decimal("0.0001")
_MONEY_QUANTUM = Decimal("0.01")
_BENCHMARK_KINDS: tuple[BenchmarkKind, ...] = ("decision", "arrival", "limit", "terminal")


def _aware(value: datetime | None) -> bool:
    return value is None or (value.tzinfo is not None and value.utcoffset() is not None)


def _money(value: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 48
        return value.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_EVEN)


def _price(value: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 48
        return value.quantize(_PRICE_QUANTUM, rounding=ROUND_HALF_EVEN)


def _decimal_text(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


def _datetime_text(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


@dataclass(frozen=True, slots=True)
class ExecutionBenchmark:
    """One market or order benchmark with independent source and availability clocks."""

    kind: BenchmarkKind
    price: Decimal
    source: str
    source_observed_at: datetime | None
    available_at: datetime | None

    def __post_init__(self) -> None:
        """Validate positive prices, exact kinds, sources, and aware clock ordering."""

        if self.kind not in _BENCHMARK_KINDS:
            raise ValueError("benchmark kind is invalid")
        if type(self.price) is not Decimal or not self.price.is_finite() or self.price <= 0:
            raise ValueError("benchmark price must be positive")
        if type(self.source) is not str or not self.source.strip():
            raise ValueError("benchmark source is required")
        if not _aware(self.source_observed_at) or not _aware(self.available_at):
            raise ValueError("benchmark clocks must be timezone-aware")
        if (
            self.source_observed_at is not None
            and self.available_at is not None
            and self.source_observed_at > self.available_at
        ):
            raise ValueError("benchmark availability precedes observation")

    @property
    def qualified(self) -> bool:
        """Return whether both clocks required for historical comparison are present."""

        return self.source_observed_at is not None and self.available_at is not None


@dataclass(frozen=True, slots=True)
class ExecutionFill:
    """One immutable fill and its broker, occurrence, and local availability clocks."""

    broker_trade_id: str
    quantity: Decimal
    price: Decimal
    amount: Decimal
    occurred_at: datetime
    source_observed_at: datetime | None
    available_at: datetime

    def __post_init__(self) -> None:
        """Require positive economics and aware source clocks."""

        if type(self.broker_trade_id) is not str or not self.broker_trade_id.strip():
            raise ValueError("broker trade identity is required")
        for value in (self.quantity, self.price, self.amount):
            if type(value) is not Decimal or not value.is_finite() or value <= 0:
                raise ValueError("fill economics must be positive")
        if (
            type(self.occurred_at) is not datetime
            or type(self.available_at) is not datetime
            or not _aware(self.occurred_at)
            or not _aware(self.available_at)
            or not _aware(self.source_observed_at)
        ):
            raise ValueError("fill clocks must be timezone-aware")
        if self.occurred_at > self.available_at:
            raise ValueError("fill availability precedes occurrence")
        if self.source_observed_at is not None and self.source_observed_at > self.available_at:
            raise ValueError("fill availability precedes broker observation")


@dataclass(frozen=True, slots=True)
class ExecutionQualityInput:
    """Complete order, fill, benchmark, and fee facts for one report version."""

    client_order_id: str
    side: Literal["BUY", "SELL"]
    ordered_quantity: Decimal
    recorded_filled_quantity: Decimal
    recorded_fill_vwap: Decimal | None
    fills: tuple[ExecutionFill, ...]
    benchmarks: tuple[ExecutionBenchmark, ...]
    actual_fees: Decimal | None
    order_created_at: datetime
    submitted_at: datetime | None

    def __post_init__(self) -> None:
        """Validate report identity, quantities, and lifecycle clocks."""

        if type(self.client_order_id) is not str or not self.client_order_id.strip():
            raise ValueError("client order identity is required")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("order side is invalid")
        if (
            type(self.ordered_quantity) is not Decimal
            or not self.ordered_quantity.is_finite()
            or self.ordered_quantity <= 0
        ):
            raise ValueError("ordered quantity must be positive")
        if (
            type(self.recorded_filled_quantity) is not Decimal
            or not self.recorded_filled_quantity.is_finite()
            or not Decimal("0") <= self.recorded_filled_quantity <= self.ordered_quantity
        ):
            raise ValueError("filled quantity is invalid")
        if type(self.fills) is not tuple or type(self.benchmarks) is not tuple:
            raise ValueError("fills and benchmarks must be tuples")
        if self.actual_fees is not None and (
            type(self.actual_fees) is not Decimal
            or not self.actual_fees.is_finite()
            or self.actual_fees < 0
        ):
            raise ValueError("actual fees are invalid")
        if not _aware(self.order_created_at) or not _aware(self.submitted_at):
            raise ValueError("order lifecycle clocks must be timezone-aware")


@dataclass(frozen=True, slots=True)
class ExecutionBenchmarkEvidence:
    """Publish one benchmark or its stable unavailable reason."""

    benchmark_kind: BenchmarkKind
    benchmark: ExecutionBenchmark | None
    reason_code: str | None


@dataclass(frozen=True, slots=True)
class BenchmarkComparison:
    """Compare actual VWAP with one benchmark using explicit side direction."""

    benchmark_kind: BenchmarkKind
    unit_slippage: Decimal | None
    price_slippage: Decimal | None
    reason_code: str | None


@dataclass(frozen=True, slots=True)
class FillSourceObservation:
    """Expose one fill's original clocks without replacing broker time."""

    broker_trade_id: str
    occurred_at: datetime
    source_observed_at: datetime | None
    available_at: datetime


@dataclass(frozen=True, slots=True)
class ExecutionQualityReport:
    """Complete versioned report with explicit unknown values and limitations."""

    status: ReportStatus
    client_order_id: str
    side: Literal["BUY", "SELL"]
    ordered_quantity: Decimal
    filled_quantity: Decimal
    unfilled_quantity: Decimal
    actual_fill_vwap: Decimal | None
    benchmarks: tuple[ExecutionBenchmarkEvidence, ...]
    benchmark_comparisons: tuple[BenchmarkComparison, ...]
    actual_fees: Decimal | None
    delay_cost: Decimal | None
    opportunity_cost: Decimal | None
    net_execution_cost: Decimal | None
    fill_source_observations: tuple[FillSourceObservation, ...]
    reason_codes: tuple[str, ...]
    order_created_at: datetime
    submitted_at: datetime | None
    schema_version: str = "execution-quality.v1"
    fees_included_in_price_slippage: bool = False

    def to_payload(self) -> dict[str, object]:
        """Return a JSON-safe report with decimal strings and original ISO clocks."""

        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "client_order_id": self.client_order_id,
            "side": self.side,
            "ordered_quantity": str(self.ordered_quantity),
            "filled_quantity": str(self.filled_quantity),
            "unfilled_quantity": str(self.unfilled_quantity),
            "actual_fill_vwap": _decimal_text(self.actual_fill_vwap),
            "benchmarks": [
                {
                    "benchmark_kind": row.benchmark_kind,
                    "price": _decimal_text(row.benchmark.price if row.benchmark else None),
                    "source": row.benchmark.source if row.benchmark else None,
                    "source_observed_at": _datetime_text(
                        row.benchmark.source_observed_at if row.benchmark else None
                    ),
                    "available_at": _datetime_text(
                        row.benchmark.available_at if row.benchmark else None
                    ),
                    "reason_code": row.reason_code,
                }
                for row in self.benchmarks
            ],
            "benchmark_comparisons": [
                {
                    "benchmark_kind": row.benchmark_kind,
                    "unit_slippage": _decimal_text(row.unit_slippage),
                    "price_slippage": _decimal_text(row.price_slippage),
                    "reason_code": row.reason_code,
                }
                for row in self.benchmark_comparisons
            ],
            "actual_fees": _decimal_text(self.actual_fees),
            "fees_included_in_price_slippage": self.fees_included_in_price_slippage,
            "delay_cost": _decimal_text(self.delay_cost),
            "opportunity_cost": _decimal_text(self.opportunity_cost),
            "net_execution_cost": _decimal_text(self.net_execution_cost),
            "fill_source_observations": [
                {
                    "broker_trade_id": row.broker_trade_id,
                    "occurred_at": row.occurred_at.isoformat(),
                    "source_observed_at": _datetime_text(row.source_observed_at),
                    "available_at": row.available_at.isoformat(),
                }
                for row in self.fill_source_observations
            ],
            "reason_codes": list(self.reason_codes),
            "order_created_at": self.order_created_at.isoformat(),
            "submitted_at": _datetime_text(self.submitted_at),
            "price_precision": str(_PRICE_QUANTUM),
            "money_precision": str(_MONEY_QUANTUM),
            "permission": "display_only",
            "must_not_use_for_decision": True,
        }


def _evidence(
    kind: BenchmarkKind,
    benchmark: ExecutionBenchmark | None,
    *,
    required: bool,
) -> ExecutionBenchmarkEvidence:
    if benchmark is None:
        return ExecutionBenchmarkEvidence(
            kind, None, f"{kind.upper()}_BENCHMARK_UNAVAILABLE" if required else None
        )
    if not benchmark.qualified:
        return ExecutionBenchmarkEvidence(kind, benchmark, "BENCHMARK_SOURCE_TIME_MISSING")
    return ExecutionBenchmarkEvidence(kind, benchmark, None)


def build_execution_quality_report(data: ExecutionQualityInput) -> ExecutionQualityReport:
    """Calculate VWAP, side-aware slippage, delay, fees, and opportunity cost.

    Net execution cost is arrival-to-fill price slippage plus actual fees. Delay
    and unfilled opportunity cost remain separate and are never hidden in fees.
    """

    data.__post_init__()
    fill_ids = [fill.broker_trade_id for fill in data.fills]
    if len(set(fill_ids)) != len(fill_ids):
        raise ValueError("fill identities must be unique")
    benchmark_kinds = [benchmark.kind for benchmark in data.benchmarks]
    if len(set(benchmark_kinds)) != len(benchmark_kinds):
        raise ValueError("benchmark kinds must be unique")
    with localcontext() as context:
        context.prec = 48
        filled = sum((fill.quantity for fill in data.fills), Decimal("0"))
        amount = sum((fill.amount for fill in data.fills), Decimal("0"))
        computed_vwap = _price(amount / filled) if filled else None
    if filled != data.recorded_filled_quantity:
        raise ValueError("recorded filled quantity does not match fills")
    if computed_vwap != data.recorded_fill_vwap:
        raise ValueError("recorded fill VWAP does not match fills")
    unfilled = data.ordered_quantity - filled
    benchmarks = {benchmark.kind: benchmark for benchmark in data.benchmarks}
    sign = Decimal("1") if data.side == "BUY" else Decimal("-1")

    evidence = tuple(
        _evidence(kind, benchmarks.get(kind), required=kind != "terminal" or unfilled > 0)
        for kind in _BENCHMARK_KINDS
    )
    reasons: list[str] = []
    if not data.fills:
        reasons.append("NO_EXECUTED_FILLS")
    for row in evidence:
        if row.reason_code is not None:
            if row.reason_code == "BENCHMARK_SOURCE_TIME_MISSING":
                if row.reason_code not in reasons:
                    reasons.append(row.reason_code)
            else:
                reasons.append(row.reason_code)
    if data.actual_fees is None:
        reasons.append("ACTUAL_FEES_UNAVAILABLE")
    if data.submitted_at is None:
        reasons.append("SUBMITTED_AT_UNAVAILABLE")
    if any(fill.source_observed_at is None for fill in data.fills):
        reasons.append("FILL_BROKER_SOURCE_TIME_MISSING")

    comparisons: list[BenchmarkComparison] = []
    for kind in ("decision", "arrival", "limit"):
        benchmark = benchmarks.get(kind)
        reason: str | None = None
        unit_slippage: Decimal | None = None
        price_slippage: Decimal | None = None
        if computed_vwap is None:
            reason = "NO_EXECUTED_FILLS"
        elif benchmark is None:
            reason = f"{kind.upper()}_BENCHMARK_UNAVAILABLE"
        elif not benchmark.qualified:
            reason = "BENCHMARK_SOURCE_TIME_MISSING"
        else:
            unit_slippage = _price(sign * (computed_vwap - benchmark.price))
            price_slippage = _money(unit_slippage * filled)
        comparisons.append(BenchmarkComparison(kind, unit_slippage, price_slippage, reason))

    decision = benchmarks.get("decision")
    arrival = benchmarks.get("arrival")
    terminal = benchmarks.get("terminal")
    delay_cost = (
        _money(sign * (arrival.price - decision.price) * data.ordered_quantity)
        if decision is not None and decision.qualified and arrival is not None and arrival.qualified
        else None
    )
    opportunity_cost: Decimal | None = _money(Decimal("0"))
    if unfilled > 0:
        opportunity_cost = (
            _money(sign * (terminal.price - arrival.price) * unfilled)
            if terminal is not None
            and terminal.qualified
            and arrival is not None
            and arrival.qualified
            else None
        )
    arrival_comparison = next(row for row in comparisons if row.benchmark_kind == "arrival")
    net_execution_cost = (
        _money(arrival_comparison.price_slippage + data.actual_fees)
        if arrival_comparison.price_slippage is not None and data.actual_fees is not None
        else None
    )
    status: ReportStatus = (
        "unavailable" if computed_vwap is None else "limited" if reasons else "complete"
    )
    return ExecutionQualityReport(
        status=status,
        client_order_id=data.client_order_id,
        side=data.side,
        ordered_quantity=data.ordered_quantity,
        filled_quantity=filled,
        unfilled_quantity=unfilled,
        actual_fill_vwap=computed_vwap,
        benchmarks=evidence,
        benchmark_comparisons=tuple(comparisons),
        actual_fees=data.actual_fees,
        delay_cost=delay_cost,
        opportunity_cost=opportunity_cost,
        net_execution_cost=net_execution_cost,
        fill_source_observations=tuple(
            FillSourceObservation(
                fill.broker_trade_id,
                fill.occurred_at,
                fill.source_observed_at,
                fill.available_at,
            )
            for fill in data.fills
        ),
        reason_codes=tuple(dict.fromkeys(reasons)),
        order_created_at=data.order_created_at,
        submitted_at=data.submitted_at,
    )


__all__ = [
    "BenchmarkComparison",
    "ExecutionBenchmark",
    "ExecutionBenchmarkEvidence",
    "ExecutionFill",
    "ExecutionQualityInput",
    "ExecutionQualityReport",
    "FillSourceObservation",
    "build_execution_quality_report",
]
