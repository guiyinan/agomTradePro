from datetime import date
from types import SimpleNamespace

import pytest

from apps.alpha.application.pool_resolver import (
    ALPHA_POOL_MODE_MARKET,
    ALPHA_POOL_MODE_PRICE_COVERED,
    ALPHA_POOL_MODE_STRICT_VALUATION,
    PortfolioAlphaPoolResolver,
)


def _make_codes(count: int) -> list[str]:
    return [f"{index:06d}.SZ" for index in range(1, count + 1)]


@pytest.mark.parametrize(
    "mode",
    [None, ALPHA_POOL_MODE_STRICT_VALUATION, ALPHA_POOL_MODE_PRICE_COVERED, ALPHA_POOL_MODE_MARKET],
)
@pytest.mark.parametrize("size", [0, 1, 9, 10])
def test_portfolio_alpha_pool_resolver_uses_only_requested_universe(mode, size):
    expected = mode or ALPHA_POOL_MODE_STRICT_VALUATION
    calls = []

    class FakeRepository:
        def resolve_portfolio(self, *, user_id: int, portfolio_id: int | None):
            return SimpleNamespace(id=135, name="默认组合")

        def resolve_market(self, *, portfolio_id: int | None, default_market: str) -> str:
            return "CN"

        def resolve_pool_mode(self, *, default_mode: str) -> str:
            return ALPHA_POOL_MODE_STRICT_VALUATION

        def resolve_instrument_codes(
            self, *, market: str, trade_date: date, pool_mode: str
        ) -> list[str]:
            calls.append(pool_mode)
            return _make_codes(size if pool_mode == expected else 120)

    resolved = PortfolioAlphaPoolResolver(repository=FakeRepository()).resolve(
        user_id=7, trade_date=date(2026, 4, 20), pool_mode=mode
    )

    assert calls == [expected]
    assert resolved.requested_pool_mode == resolved.scope.pool_mode == expected
    assert resolved.requested_pool_size == resolved.scope.pool_size == size
    assert resolved.scope.instrument_codes == tuple(_make_codes(size))
    assert resolved.scope_fallback is False
    assert resolved.fallback_reason == ""


def test_portfolio_alpha_pool_resolver_keeps_requested_pool_when_it_is_large_enough():
    class FakeRepository:
        def resolve_portfolio(self, *, user_id: int, portfolio_id: int | None):
            return SimpleNamespace(id=135, name="默认组合")

        def resolve_market(self, *, portfolio_id: int | None, default_market: str) -> str:
            return "CN"

        def resolve_pool_mode(self, *, default_mode: str) -> str:
            return ALPHA_POOL_MODE_PRICE_COVERED

        def resolve_instrument_codes(
            self, *, market: str, trade_date: date, pool_mode: str
        ) -> list[str]:
            if pool_mode == ALPHA_POOL_MODE_PRICE_COVERED:
                return _make_codes(16)
            if pool_mode == ALPHA_POOL_MODE_MARKET:
                return _make_codes(90)
            return []

    resolver = PortfolioAlphaPoolResolver(repository=FakeRepository())

    resolved = resolver.resolve(user_id=7, trade_date=date(2026, 4, 20))

    assert resolved.requested_pool_mode == ALPHA_POOL_MODE_PRICE_COVERED
    assert resolved.scope.pool_mode == ALPHA_POOL_MODE_PRICE_COVERED
    assert resolved.scope.pool_size == 16
    assert resolved.scope_fallback is False
    assert resolved.fallback_reason == ""


@pytest.mark.parametrize("returned", [None, SimpleNamespace(id=19, name="another")])
def test_explicit_portfolio_must_match_before_resolving_any_market(returned):
    class Repository:
        def resolve_portfolio(self, *, user_id, portfolio_id):
            return returned

        def resolve_market(self, **kwargs):
            pytest.fail("unmatched account must not resolve any default market")

    with pytest.raises(ValueError, match="所选组合不存在或不可访问"):
        PortfolioAlphaPoolResolver(repository=Repository()).resolve(
            user_id=7,
            trade_date=date(2026, 4, 20),
            portfolio_id=9,
            pool_mode=ALPHA_POOL_MODE_MARKET,
        )
