"""Inline Qlib data refresh orchestration for prediction tasks."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any

from apps.alpha.domain.entities import AlphaPoolScope
from core.exceptions import ConfigurationError, DataFetchError
from core.integration.data_center_audit import SystemAuditCompositionUnavailable

RefreshUniverses = Callable[..., dict[str, Any]]
RefreshCodes = Callable[..., dict[str, Any]]
LatestDateLoader = Callable[[], date | None]
JsonSerializer = Callable[[Any], Any]


def refresh_exception_block_code(exc: Exception) -> str | None:
    """Classify refresh failures that prohibit inference and historical cache reuse."""
    if isinstance(exc, SystemAuditCompositionUnavailable):
        if exc.reason_code == "authority_unavailable":
            return "MODEL_MARKET_SYSTEM_AUDIT_AUTHORITY_UNAVAILABLE"
        return "MODEL_MARKET_SYSTEM_AUDIT_UNAVAILABLE"
    if isinstance(exc, (DataFetchError, ConfigurationError)):
        if exc.code == "TUSHARE_DAILY_QUOTA_EXHAUSTED" or exc.code.startswith("MODEL_MARKET_"):
            return exc.code
    return None


def refresh_summary_is_blocked(summary: Mapping[str, object]) -> bool:
    """Honor an explicit denial in either the runtime status or the task outcome."""
    status_keys = ("status", "outcome")
    return any(str(summary.get(key) or "").strip().lower() == "blocked" for key in status_keys)


def _summary_block_code(summary: Mapping[str, object]) -> str:
    """Map a denied refresh to a hard-stop code recognized by the prediction task."""
    for key in ("error_code", "blocked_reason", "reason"):
        code = str(summary.get(key) or "").strip().upper()
        if code == "TUSHARE_DAILY_QUOTA_EXHAUSTED" or code.startswith("MODEL_MARKET_"):
            return code
    return "MODEL_MARKET_REFRESH_BLOCKED"


def refresh_runtime_for_prediction(
    *,
    trade_date: date,
    universe_id: str,
    pool_scope: AlphaPoolScope | None,
    latest_qlib_data_date: date | None,
    refresh_universes: RefreshUniverses,
    refresh_codes: RefreshCodes,
    get_latest_date: LatestDateLoader,
    make_json_safe: JsonSerializer,
) -> tuple[date | None, dict[str, Any]]:
    """Refresh stale Qlib data while preserving the task's injectable boundaries."""

    metadata: dict[str, Any] = {}
    if pool_scope is not None and not pool_scope.instrument_codes:
        metadata["qlib_runtime_refresh_status"] = "blocked"
        metadata["qlib_runtime_refresh_error_code"] = "MODEL_MARKET_SCOPE_INCOMPLETE"
        metadata["qlib_runtime_refresh_reason"] = "empty_scope"
        return latest_qlib_data_date, metadata

    if latest_qlib_data_date is not None:
        metadata["qlib_data_latest_date_before_refresh"] = latest_qlib_data_date.isoformat()
    if latest_qlib_data_date is not None and latest_qlib_data_date >= trade_date:
        metadata["qlib_runtime_refresh_status"] = "skipped"
        metadata["qlib_runtime_refresh_reason"] = "already_up_to_date"
        return latest_qlib_data_date, metadata

    try:
        if pool_scope is not None:
            refresh_summary = refresh_codes(
                target_date=trade_date,
                stock_codes=list(pool_scope.instrument_codes),
                universe_id=getattr(pool_scope, "universe_id", None) or universe_id,
                lookback_days=120,
            )
        else:
            refresh_summary = refresh_universes(
                target_date=trade_date,
                universes=[universe_id],
                lookback_days=400,
            )
    except Exception as exc:
        if (block_code := refresh_exception_block_code(exc)) is not None:
            metadata["qlib_runtime_refresh_status"] = "blocked"
            metadata["qlib_runtime_refresh_error_code"] = block_code
            return latest_qlib_data_date, metadata
        metadata["qlib_runtime_refresh_status"] = "failed"
        metadata["qlib_runtime_refresh_error"] = str(exc)
        if isinstance(exc, (DataFetchError, ConfigurationError)):
            metadata["qlib_runtime_refresh_error_code"] = exc.code
        return latest_qlib_data_date, metadata

    if refresh_summary_is_blocked(refresh_summary):
        metadata["qlib_runtime_refresh_status"] = "blocked"
        metadata["qlib_runtime_refresh_error_code"] = _summary_block_code(refresh_summary)
        return latest_qlib_data_date, metadata

    metadata["qlib_runtime_refresh_status"] = str(refresh_summary.get("status") or "unknown")
    metadata["qlib_runtime_refresh_summary"] = make_json_safe(refresh_summary)
    try:
        latest_after_refresh = get_latest_date()
    except Exception as exc:
        metadata["qlib_runtime_refresh_post_check_error"] = str(exc)
        return latest_qlib_data_date, metadata

    if latest_after_refresh is not None:
        metadata["qlib_data_latest_date_after_refresh"] = latest_after_refresh.isoformat()
    return latest_after_refresh, metadata


__all__ = [
    "refresh_exception_block_code",
    "refresh_runtime_for_prediction",
    "refresh_summary_is_blocked",
]
