"""Cache qualification shared by Alpha readers and fallback writers."""

from collections.abc import Mapping
from datetime import date

from apps.alpha.domain.entities import AlphaPoolScope, normalize_stock_code

from .models import AlphaScoreCacheModel

READABLE_CACHE_STATUSES = (
    AlphaScoreCacheModel.STATUS_AVAILABLE,
    AlphaScoreCacheModel.STATUS_DEGRADED,
)


def scores_in_pool(scores: object, scope: AlphaPoolScope) -> bool:
    """Check every stored instrument before any ranking or truncation."""
    allowed = set(scope.instrument_codes)
    return isinstance(scores, list) and all(
        isinstance(item, Mapping) and normalize_stock_code(item.get("code")) in allowed
        for item in scores
    )


def scope_metrics_match(
    metrics: object, *, scope_hash: str | None, scope_label: str | None, scope_metadata: object
) -> bool:
    """Check optional copies of scope fields against the authoritative cache header."""
    return not isinstance(metrics, Mapping) or (
        metrics.get("scope_hash", scope_hash) == scope_hash
        and metrics.get("scope_label", scope_label) == scope_label
        and metrics.get("scope_metadata", scope_metadata) == scope_metadata
    )


def cache_scope_matches(row: AlphaScoreCacheModel) -> bool:
    """Require consistent account identity across the cache header, metrics and scores."""
    data = row.scope_metadata
    if not scope_metrics_match(
        row.metrics_snapshot,
        scope_hash=row.scope_hash,
        scope_label=row.scope_label,
        scope_metadata=data,
    ):
        return False
    if row.scope_hash is None:
        return data in (None, {}) and not row.scope_label
    if (
        not isinstance(data, dict)
        or type(row.intended_trade_date) is not date
        or data.get("trade_date") != row.intended_trade_date.isoformat()
    ):
        return False
    codes = data.get("instrument_codes")
    if not isinstance(codes, list) or not all(isinstance(code, str) for code in codes):
        return False
    scope = AlphaPoolScope.from_dict(data)
    # A clipped legacy copy can carry the exact target hash and member list.
    metrics = row.metrics_snapshot
    if not scope.allows_broader_cache and isinstance(metrics, Mapping):
        if (
            is_qlib_fallback(metrics)
            or metrics.get("scope_fallback")
            or metrics.get("derived_from_broader_cache")
            or any(
                metrics.get(key) not in (None, "", row.universe_id)
                for key in (
                    "scope_fallback_universe_id",
                    "scope_fallback_source_universe_id",
                    "derived_from_broader_cache_universe_id",
                )
            )
        ):
            return False
    return (
        scope.scope_hash == row.scope_hash
        and scope.display_label == (row.scope_label or "")
        and scope.universe_id == row.universe_id
        and data.get("scope_hash") == row.scope_hash
        and data.get("universe_id") == row.universe_id
        and scores_in_pool(row.scores, scope)
    )


def is_qlib_fallback(metrics: object) -> bool:
    """Identify copied rows even if an older writer omitted the mode."""
    return isinstance(metrics, Mapping) and (
        metrics.get("fallback_mode") == "forward_fill_latest_qlib_cache"
        or "fallback_source_trade_date" in metrics
        or "fallback_source_asof_date" in metrics
    )


def fallback_dates_match(
    metrics: object,
    *,
    asof: date,
    target: date,
    scope_hash: str | None,
    allow_undated_display: bool = False,
) -> bool:
    """Require a coherent predecessor, allowing same-day general-to-pool clipping."""
    if not isinstance(metrics, Mapping) or not is_qlib_fallback(metrics):
        return True
    if allow_undated_display and not (
        "fallback_source_trade_date" in metrics or "fallback_source_asof_date" in metrics
    ):
        return True
    raw = metrics.get("fallback_source_trade_date")
    if type(asof) is not date or type(target) is not date or not isinstance(raw, str):
        return False
    try:
        source = date.fromisoformat(raw)
    except ValueError:
        return False
    if source.isoformat() != raw or metrics.get("fallback_source_asof_date") != asof.isoformat():
        return False
    origin = metrics.get("scope_fallback_universe_id")
    from_general = (
        bool(scope_hash)
        and metrics.get("scope_fallback") is True
        and isinstance(origin, str)
        and bool(origin.strip())
    )
    return asof <= source <= target and (source < target or from_general)


def cache_source_date_error(
    raw_scores: object, header_asof: date, header_trade: date, requested: date
) -> str | None:
    """Check the entire score batch before ranking, clipping or copying it."""
    if (
        type(header_asof) is not date
        or type(header_trade) is not date
        or type(requested) is not date
        or not header_asof <= header_trade <= requested
        or not isinstance(raw_scores, list)
    ):
        return "alpha_cache_source_date_invalid"
    for item in raw_scores:
        if not isinstance(item, Mapping):
            continue
        raw_asof_date = item.get("asof_date")
        if raw_asof_date is None:
            continue
        if not isinstance(raw_asof_date, str) or not raw_asof_date:
            return "alpha_cache_source_date_invalid"
        try:
            row_asof_date = date.fromisoformat(raw_asof_date)
        except ValueError:
            return "alpha_cache_source_date_invalid"
        if row_asof_date.isoformat() != raw_asof_date:
            return "alpha_cache_source_date_invalid"
        if row_asof_date != header_asof:
            return "alpha_cache_source_date_conflict"
    return None
