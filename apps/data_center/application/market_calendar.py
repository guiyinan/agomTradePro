"""Provider-backed mainland-China trading-session resolution."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta
from functools import lru_cache

from apps.data_center.domain.market_time import (
    CN_MARKET_TIMEZONE,
)
from apps.data_center.domain.market_time import (
    latest_closed_cn_market_session as _latest_closed_session,
)
from apps.data_center.domain.market_time import (
    latest_completed_cn_market_session as _latest_completed_session,
)
from apps.data_center.domain.model_market_data import TradingCalendarEvidence
from core.exceptions import AgomTradeProException, DataFetchError
from core.integration.data_center_audit import SystemAuditCompositionUnavailable

logger = logging.getLogger(__name__)
CALENDAR_LOOKBACK_DAYS = 45
MAX_SESSION_GAP_DAYS = 14
FULL_MARKET_CURRENT_SESSION_OBSERVATION_FROM = time(9, 15)
FULL_MARKET_PROVIDER_READY_AFTER = time(17, 5)
_ScopeCheck = Callable[[tuple[str, ...]], str | None]
_ISOLATED_S6_FULL_MARKET_TARGET: ContextVar[tuple[date, datetime, _ScopeCheck | None] | None] = (
    ContextVar("isolated_s6_full_market_target", default=None)
)


@contextmanager
def isolated_s6_full_market_provider_session(
    target_session: date,
    *,
    triggered_at: datetime,
    scope_check: _ScopeCheck | None = None,
) -> Iterator[None]:
    """Bind the ready session and the plan's scope check to one isolated refresh."""

    if type(target_session) is not date:
        raise ValueError("isolated S6 target session must be a date")
    if triggered_at.tzinfo is None or triggered_at.utcoffset() is None:
        raise ValueError("isolated S6 trigger clock must be timezone-aware")
    if _ISOLATED_S6_FULL_MARKET_TARGET.get() is not None:
        raise RuntimeError("isolated S6 target session is already bound")
    token = _ISOLATED_S6_FULL_MARKET_TARGET.set((target_session, triggered_at, scope_check))
    try:
        yield
    finally:
        _ISOLATED_S6_FULL_MARKET_TARGET.reset(token)


def isolated_s6_market_scope_block(target: date, requested_codes: tuple[str, ...]) -> str | None:
    """Check the synchronized scope under S6 only, before any market fact requests."""

    binding = _ISOLATED_S6_FULL_MARKET_TARGET.get()
    if binding is None:
        return None
    session, _, scope_check = binding
    if session != target:
        return "S6_GRAPH_REFRESH_SESSION_MISMATCH"
    if scope_check is None:
        return "S6_GRAPH_REFRESH_SCOPE_UNAVAILABLE"
    return scope_check(requested_codes)


@lru_cache(maxsize=32)
def load_cn_market_calendar_evidence(start_date: date, end_date: date) -> TradingCalendarEvidence:
    """Load source-bound exchange-calendar evidence through provider routing."""

    from apps.data_center.calendar_evidence_composition import build_calendar_evidence_port

    return build_calendar_evidence_port().trading_calendar_evidence(start_date, end_date)


def load_open_cn_market_sessions(start_date: date, end_date: date) -> tuple[date, ...]:
    """Load authoritative exchange sessions with complete bounded coverage."""

    evidence = load_cn_market_calendar_evidence(start_date, end_date)
    if evidence.coverage_start != start_date or evidence.coverage_end != end_date:
        raise DataFetchError(
            "Trading calendar coverage differs from the requested window",
            code="MODEL_MARKET_CALENDAR_COVERAGE_MISMATCH",
        )
    if not evidence.source.strip():
        raise DataFetchError(
            "Trading calendar source is missing",
            code="MODEL_MARKET_CALENDAR_SOURCE_MISSING",
        )
    return tuple(
        sorted(
            {
                item
                for item in evidence.open_sessions
                if evidence.coverage_start <= item <= evidence.coverage_end
            }
        )
    )


def _open_sessions_for(now: datetime) -> tuple[date, ...]:
    """Return a bounded exchange-calendar window or an empty fail-closed result."""

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("market clock must be timezone-aware")
    local_date = now.astimezone(CN_MARKET_TIMEZONE).date()
    start_date = local_date - timedelta(days=CALENDAR_LOOKBACK_DAYS)
    try:
        sessions = load_open_cn_market_sessions(start_date, local_date)
    except (
        AgomTradeProException,
        SystemAuditCompositionUnavailable,
        OSError,
        PermissionError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        logger.warning("Trading calendar unavailable: %s", type(exc).__name__)
        return ()
    if not sessions or (local_date - sessions[-1]).days > MAX_SESSION_GAP_DAYS:
        logger.warning("Trading calendar coverage is missing or stale")
        return ()
    return sessions


def latest_completed_cn_market_session(now: datetime) -> date | None:
    """Resolve the latest completed session from provider calendar evidence."""

    return _latest_completed_session(now, open_sessions=_open_sessions_for(now))


def latest_closed_cn_market_session(now: datetime) -> date | None:
    """Resolve the latest closed session from provider calendar evidence."""

    return _latest_closed_session(now, open_sessions=_open_sessions_for(now))


def latest_cn_market_session_ready_after(now: datetime, *, ready_after: time) -> date | None:
    """Resolve the latest exchange session whose post-close readiness time passed."""

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("market clock must be timezone-aware")
    local_now = now.astimezone(CN_MARKET_TIMEZONE)
    cutoff = (
        local_now.date()
        if local_now.time() >= ready_after
        else local_now.date() - timedelta(days=1)
    )
    eligible = tuple(session for session in _open_sessions_for(now) if session <= cutoff)
    return max(eligible) if eligible else None


def latest_full_market_provider_ready_session(now: datetime) -> date | None:
    """Return the latest session whose full-market provider frame is exact.

    Before the current session starts producing observations, Tencent still
    exposes the previous completed session and that exact date is safe to
    rehearse.  From call auction through the configured provider-ready
    boundary, its current-session response cannot be mixed with the previous
    close and the new full-session frame may still be incomplete.  That window
    fails closed before the full-market task performs provider or fact writes.
    """

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("market clock must be timezone-aware")
    sessions = _open_sessions_for(now)
    if not sessions:
        return None
    local_now = now.astimezone(CN_MARKET_TIMEZONE)
    isolated_binding = _ISOLATED_S6_FULL_MARKET_TARGET.get()
    if isolated_binding is not None:
        isolated_target, triggered_at, _ = isolated_binding
        triggered_local = triggered_at.astimezone(CN_MARKET_TIMEZONE)
        cutoff = (
            triggered_local.date()
            if triggered_local.time() >= FULL_MARKET_PROVIDER_READY_AFTER
            else triggered_local.date() - timedelta(days=1)
        )
        ready_sessions = tuple(session for session in sessions if session <= cutoff)
        latest_ready_session = max(ready_sessions) if ready_sessions else None
        if isolated_target != latest_ready_session:
            raise DataFetchError(
                "The isolated S6 target is not the latest provider-ready session",
                code="ISOLATED_S6_MARKET_SESSION_NOT_READY",
            )
        return isolated_target
    if (
        local_now.date() in sessions
        and FULL_MARKET_CURRENT_SESSION_OBSERVATION_FROM
        <= local_now.time()
        < FULL_MARKET_PROVIDER_READY_AFTER
    ):
        raise DataFetchError(
            "Full-market providers are not ready for the current session",
            code="CURRENT_MARKET_PROVIDER_WINDOW_NOT_READY",
        )
    return _latest_closed_session(now, open_sessions=sessions)


__all__ = [
    "FULL_MARKET_CURRENT_SESSION_OBSERVATION_FROM",
    "FULL_MARKET_PROVIDER_READY_AFTER",
    "isolated_s6_full_market_provider_session",
    "isolated_s6_market_scope_block",
    "latest_full_market_provider_ready_session",
    "latest_closed_cn_market_session",
    "latest_cn_market_session_ready_after",
    "latest_completed_cn_market_session",
    "load_cn_market_calendar_evidence",
    "load_open_cn_market_sessions",
]
