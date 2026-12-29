"""Alpha pool resolution services."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Protocol, cast

from apps.alpha.application.repository_provider import get_alpha_pool_data_repository
from apps.alpha.domain.entities import (
    ALPHA_POOL_MODE_CHOICES,
    ALPHA_POOL_MODE_MARKET,
    ALPHA_POOL_MODE_PRICE_COVERED,
    ALPHA_POOL_MODE_STRICT_VALUATION,
    AlphaPoolScope,
)

__all__ = [
    "ALPHA_POOL_MODE_CHOICES",
    "ALPHA_POOL_MODE_MARKET",
    "ALPHA_POOL_MODE_PRICE_COVERED",
    "ALPHA_POOL_MODE_STRICT_VALUATION",
    "EMPTY_ALPHA_POOL_MESSAGE",
    "AlphaPoolDataRepositoryProtocol",
    "AlphaPoolScope",
    "PortfolioAlphaPoolResolver",
    "PortfolioRecordProtocol",
    "ResolvedAlphaPool",
    "empty_alpha_pool_response",
    "get_alpha_pool_mode_choices",
    "normalize_alpha_pool_mode",
]

logger = logging.getLogger(__name__)

EMPTY_ALPHA_POOL_MESSAGE = (
    "当前股票池暂无符合条件的股票，未扩大范围。请核对所选范围和数据发布状态。"
)


class PortfolioRecordProtocol(Protocol):
    """Portfolio fields required to describe an Alpha pool."""

    id: int
    name: str


class AlphaPoolDataRepositoryProtocol(Protocol):
    """Persistence contract required by portfolio Alpha pool resolution."""

    def resolve_portfolio(
        self, *, user_id: int, portfolio_id: int | None
    ) -> PortfolioRecordProtocol | None: ...

    def resolve_market(self, *, portfolio_id: int | None, default_market: str) -> str: ...

    def resolve_pool_mode(self, *, default_mode: str) -> str: ...

    def resolve_instrument_codes(
        self, *, market: str, trade_date: date, pool_mode: str
    ) -> list[str]: ...


@dataclass(frozen=True)
class ResolvedAlphaPool:
    """Resolved portfolio + pool scope bundle."""

    portfolio_id: int | None
    portfolio_name: str
    scope: AlphaPoolScope
    requested_pool_mode: str
    requested_pool_size: int
    scope_fallback: bool = False
    fallback_reason: str = ""


class PortfolioAlphaPoolResolver:
    """Resolve the homepage Alpha pool from the current portfolio context."""

    DEFAULT_MARKET = "CN"
    DEFAULT_POOL_MODE = ALPHA_POOL_MODE_STRICT_VALUATION

    def __init__(self, *, repository: AlphaPoolDataRepositoryProtocol | None = None) -> None:
        self.repository = repository or cast(
            AlphaPoolDataRepositoryProtocol,
            get_alpha_pool_data_repository(),
        )

    def resolve(
        self,
        *,
        user_id: int,
        trade_date: date,
        portfolio_id: int | None = None,
        pool_mode: str | None = None,
    ) -> ResolvedAlphaPool:
        """Resolve the active portfolio and its stock universe."""
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            raise ValueError("user_id must be a positive integer")
        if portfolio_id is not None and (
            isinstance(portfolio_id, bool) or not isinstance(portfolio_id, int) or portfolio_id <= 0
        ):
            raise ValueError("portfolio_id must be a positive integer")
        if not isinstance(trade_date, date):
            raise ValueError("trade_date must be a date")
        portfolio = self._resolve_portfolio(user_id=user_id, portfolio_id=portfolio_id)
        if portfolio_id is not None and (portfolio is None or portfolio.id != portfolio_id):
            raise ValueError("所选组合不存在或不可访问")
        market = self._resolve_market(portfolio_id=portfolio.id if portfolio else None)
        requested_pool_mode = normalize_alpha_pool_mode(pool_mode, repository=self.repository)
        requested_scope = self._build_scope(
            portfolio=portfolio,
            market=market,
            trade_date=trade_date,
            pool_mode=requested_pool_mode,
            instrument_codes=self._resolve_instrument_codes(
                market=market,
                trade_date=trade_date,
                pool_mode=requested_pool_mode,
            ),
        )
        return ResolvedAlphaPool(
            portfolio_id=portfolio.id if portfolio else None,
            portfolio_name=portfolio.name if portfolio else "默认组合",
            scope=requested_scope,
            requested_pool_mode=requested_pool_mode,
            requested_pool_size=requested_scope.pool_size,
        )

    def _resolve_portfolio(
        self, *, user_id: int, portfolio_id: int | None
    ) -> PortfolioRecordProtocol | None:
        return self.repository.resolve_portfolio(user_id=user_id, portfolio_id=portfolio_id)

    def _resolve_market(self, *, portfolio_id: int | None) -> str:
        return self.repository.resolve_market(
            portfolio_id=portfolio_id,
            default_market=self.DEFAULT_MARKET,
        )

    def _resolve_instrument_codes(
        self, *, market: str, trade_date: date, pool_mode: str
    ) -> list[str]:
        codes = self.repository.resolve_instrument_codes(
            market=market,
            trade_date=trade_date,
            pool_mode=pool_mode,
        )
        if not codes:
            logger.warning("PortfolioAlphaPoolResolver: no instruments resolved for %s", trade_date)
        return codes

    def _build_scope(
        self,
        *,
        portfolio: PortfolioRecordProtocol | None,
        market: str,
        trade_date: date,
        pool_mode: str,
        instrument_codes: list[str],
    ) -> AlphaPoolScope:
        portfolio_name = portfolio.name if portfolio else "默认组合"
        display_label = f"{portfolio_name} · {self._get_pool_mode_label(pool_mode)}"
        return AlphaPoolScope(
            pool_type="portfolio_market",
            market=market,
            pool_mode=pool_mode,
            instrument_codes=tuple(instrument_codes),
            selection_reason=self._get_selection_reason(pool_mode),
            trade_date=trade_date,
            display_label=display_label,
            portfolio_id=portfolio.id if portfolio else None,
            portfolio_name=portfolio_name,
        )

    @staticmethod
    def _get_pool_mode_label(pool_mode: str) -> str:
        return dict(ALPHA_POOL_MODE_CHOICES).get(pool_mode, "Alpha 股票池")

    @staticmethod
    def _get_selection_reason(pool_mode: str) -> str:
        if pool_mode == ALPHA_POOL_MODE_MARKET:
            return "当前激活组合所属市场内、资产主数据已登记的股票集合"
        if pool_mode == ALPHA_POOL_MODE_PRICE_COVERED:
            return "当前激活组合所属市场内、已通过行情正式发布校验的股票集合"
        return "当前激活组合所属市场内、已通过估值正式发布校验的股票集合"


def empty_alpha_pool_response() -> dict[str, str | bool]:
    """Explain why no manual inference was queued for the selected scope."""
    return {
        "success": False,
        "error": EMPTY_ALPHA_POOL_MESSAGE,
        "blocked_reason": "empty_scope",
        "must_not_use_for_decision": True,
    }


def normalize_alpha_pool_mode(
    raw_value: str | None,
    *,
    repository: AlphaPoolDataRepositoryProtocol | None = None,
) -> str:
    """Honor an explicit pool, otherwise resolve the current configured pool."""
    normalized = str(raw_value or "").strip()
    if not normalized:
        repo = repository or cast(AlphaPoolDataRepositoryProtocol, get_alpha_pool_data_repository())
        normalized = repo.resolve_pool_mode(default_mode=ALPHA_POOL_MODE_STRICT_VALUATION)
    supported = {value for value, _label in ALPHA_POOL_MODE_CHOICES}
    if normalized in supported:
        return normalized
    return ALPHA_POOL_MODE_STRICT_VALUATION


def get_alpha_pool_mode_choices() -> list[dict[str, str]]:
    """Return Alpha pool mode choices for interface rendering."""
    return [{"value": value, "label": label} for value, label in ALPHA_POOL_MODE_CHOICES]
