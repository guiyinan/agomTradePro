"""Internal display-only consumer. No resolver is installed by the ordinary chart."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from apps.data_center.application.public import get_valuation_fact_repository_port
from apps.data_center.domain.market_time import CN_MARKET_TIMEZONE
from apps.data_center.domain.valuation_history import ValuationSelection
from apps.equity.domain.entities_valuation_repair import ValuationRepairConfig
from apps.equity.domain.services_valuation_repair import (
    ValuationHistoryRecord,
    build_percentile_series,
)
from core.exceptions import InvalidInputError

# Content identity of the approved operator definition, not an approval or grant.
_VERSION = "v1-00f91206c20f98adb4f393b49d1dee842d10956429dfbd3382768345ba0aa73f"


@dataclass(frozen=True)
class DisplayQuery:
    """Exact display request including the expected contract and active config version."""

    asset_code: str
    source: str
    cutoff: datetime
    contract_version: str
    config_version: int


@dataclass(frozen=True)
class DisplayBinding:
    """Resolved by trusted composition only, never from a request or registration receipt."""

    query: DisplayQuery
    selection: ValuationSelection
    config: ValuationRepairConfig
    expires_at: datetime


DisplayResolver = Callable[[], DisplayBinding | None]


def _resolve(query: DisplayQuery, resolver: DisplayResolver | None) -> DisplayBinding:
    binding = resolver() if resolver is not None else None
    if not isinstance(binding, DisplayBinding) or binding.query != query:
        raise InvalidInputError("valuation_display_unbound")
    selection = binding.selection
    config = binding.config
    now = datetime.now(UTC)
    if not (
        query.contract_version == _VERSION
        and type(query.config_version) is int
        and query.config_version > 0
        and type(binding.query.config_version) is int
        and query.cutoff.utcoffset() is not None
        and binding.expires_at.utcoffset() is not None
        and query.cutoff <= now < binding.expires_at
        and (selection.asset_code, selection.source, selection.cutoff)
        == (query.asset_code, query.source, query.cutoff)
        and selection.start
        == query.cutoff.astimezone(CN_MARKET_TIMEZONE).date() - timedelta(days=504)
        and (
            config.min_history_points,
            config.default_lookback_days,
            config.pe_weight,
            config.pb_weight,
        )
        == (120, 252, 0.6, 0.4)
    ):
        raise InvalidInputError("valuation_display_contract_mismatch")
    # Independent reads of the same immutable evidence need not arrive in the same order.
    return replace(
        binding,
        selection=replace(
            selection,
            references=tuple(sorted(selection.references, key=lambda item: item.fact_pk)),
            captures=tuple(sorted(selection.captures, key=lambda item: item.body_hash)),
        ),
    )


def verified_percentiles(
    query: DisplayQuery, resolver: DisplayResolver | None
) -> list[dict[str, object]]:
    """Calculate v1 display points and revalidate the binding before returning any values."""
    binding = _resolve(query, resolver)
    observations = get_valuation_fact_repository_port().read_verified_valuation_history(
        binding.selection
    )
    window = binding.config.default_lookback_days
    sample = observations[-window:]
    history: list[ValuationHistoryRecord] = [
        {"trade_date": d.trade_date, "pe": d.pe, "pb": d.pb} for d in sample
    ]
    points = build_percentile_series(history, lookback_days=window, config=binding.config)
    data: list[dict[str, object]] = []
    for d, point in zip(sample, points, strict=True):
        ref = d.reference
        if d.trade_date != point.trade_date or ref.available_at is None:
            raise InvalidInputError("valuation_display_date_mismatch")
        data.append(
            {
                "trade_date": point.trade_date.isoformat(),
                "pe_percentile": point.pe_percentile,
                "pb_percentile": point.pb_percentile,
                "composite_percentile": point.composite_percentile,
                "composite_method": point.composite_method,
                "pe_basis": d.pe_basis,
                "source": ref.source,
                "raw_payload_hash": ref.raw_payload_hash,
                "revision_number": ref.revision_number,
                "observed_at": ref.observed_at.isoformat(),
                "available_at": ref.available_at.isoformat(),
                "as_of": query.cutoff.isoformat(),
                "contract_version": query.contract_version,
                "config_version": query.config_version,
                "expires_at": binding.expires_at.isoformat(),
                "display_only": True,
                "must_not_use_for_decision": True,
                "must_not_execute": True,
            }
        )
    if _resolve(query, resolver) != binding:
        raise InvalidInputError("valuation_display_binding_changed")
    return data
