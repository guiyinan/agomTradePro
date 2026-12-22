"""Cache qualification shared by Alpha readers and fallback writers."""

from collections.abc import Mapping
from datetime import date

from .models import AlphaScoreCacheModel

READABLE_CACHE_STATUSES = (
    AlphaScoreCacheModel.STATUS_AVAILABLE,
    AlphaScoreCacheModel.STATUS_DEGRADED,
)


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
