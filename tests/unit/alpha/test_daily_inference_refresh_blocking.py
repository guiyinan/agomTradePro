"""A hard refresh block must not fan out doomed prediction tasks."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.alpha.application.daily_inference_orchestration import (
    run_daily_inference,
    run_scoped_inference,
)
from apps.alpha.domain.entities import AlphaPoolScope
from core.exceptions import ConfigurationError, DataFetchError
from core.integration.data_center_audit import SystemAuditCompositionUnavailable


@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize(
    "failure",
    [
        DataFetchError("quota", code="TUSHARE_DAILY_QUOTA_EXHAUSTED"),
        DataFetchError("conflict", code="MODEL_MARKET_SOURCE_CONFLICT"),
        ConfigurationError("config", code="MODEL_MARKET_CONFIG_UNAVAILABLE"),
        SystemAuditCompositionUnavailable("private context", reason_code="authority_unavailable"),
        {"status": "blocked", "reason": "runtime_unavailable"},
        {"outcome": "blocked", "reason": "model_market_stale"},
    ],
)
def test_daily_refresh_block_does_not_queue_predictions(monkeypatch, scoped, failure):
    refresh = Mock()
    if isinstance(failure, Exception):
        refresh.side_effect = failure
        reason = (
            "model_market_system_audit_authority_unavailable"
            if isinstance(failure, SystemAuditCompositionUnavailable)
            else failure.code.lower()
        )
    else:
        refresh.return_value = failure
        reason = failure["reason"]
    queue = Mock(return_value=SimpleNamespace(id="should-not-be-queued"))
    common = {
        "top_n": 30,
        "refresh_data": True,
        "lookback_days": 120,
        "trade_date": "2026-09-18",
        "resolve_trade_date": lambda: date(2026, 9, 18),
        "queue_prediction": queue,
    }
    if scoped:
        scope = AlphaPoolScope(
            pool_type="portfolio_market",
            market="CN",
            pool_mode="price_covered",
            selection_reason="test",
            trade_date=date(2026, 9, 18),
            portfolio_id=1,
            instrument_codes=("000001.SZ",),
        )
        monkeypatch.setattr(
            "apps.alpha.application.pool_resolver.PortfolioAlphaPoolResolver",
            lambda: SimpleNamespace(resolve=lambda **kw: SimpleNamespace(scope=scope)),
        )
        result = run_scoped_inference(
            **common,
            portfolio_limit=0,
            pool_mode="price_covered",
            only_missing=False,
            get_active_model=lambda: SimpleNamespace(artifact_hash="model"),
            get_score_cache_repository=lambda: Mock(),
            get_pool_repository=lambda: SimpleNamespace(
                list_active_portfolio_refs=lambda **kw: [{"portfolio_id": 1, "user_id": 1}]
            ),
            cache_is_fresh=lambda *_: False,
            refresh_runtime_for_codes=refresh,
        )
        assert result["queued_count"] == 0
        assert result["queued"] == []
    else:
        result = run_daily_inference(
            **common,
            universe_id="csi300",
            refresh_universes=None,
            refresh_runtime_data=refresh,
        )
    assert result["status"] == result["outcome"] == "blocked"
    assert result["blocked_reason"] == reason
    assert result["must_not_use_for_decision"] is True
    assert result["success"] is False
    assert result["stored"] == 0
    assert result["succeeded"] == 0
    assert "private context" not in str(result)
    refresh.assert_called_once()
    queue.assert_not_called()


@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize(
    ("failure", "expected_reason"),
    [
        (
            SystemAuditCompositionUnavailable(
                "private context", reason_code="authority_unavailable"
            ),
            "model_market_system_audit_authority_unavailable",
        ),
        (
            SystemAuditCompositionUnavailable(
                "private context", reason_code="audit_runtime_disabled"
            ),
            "model_market_system_audit_unavailable",
        ),
        (
            {"status": "blocked", "blocked_reason": "model_market_scope_incomplete"},
            "model_market_scope_incomplete",
        ),
        ({"status": "blocked", "error_code": "MODEL_MARKET_STALE"}, "model_market_stale"),
        (
            {"outcome": "blocked", "reason": "tushare_daily_quota_exhausted"},
            "tushare_daily_quota_exhausted",
        ),
        ({"status": "blocked", "reason": "runtime_unavailable"}, "model_market_refresh_blocked"),
    ],
)
def test_prediction_refresh_block_never_reuses_old_scores(
    monkeypatch, scoped, failure, expected_reason
):
    """A denied refresh must end the task even if another worker advances the shared calendar."""
    from apps.alpha.application import tasks

    day = date(2026, 9, 22)
    scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        selection_reason="test",
        trade_date=day,
        portfolio_id=1,
        instrument_codes=("000001.SZ",),
    )
    refresh = (
        Mock(side_effect=failure) if isinstance(failure, Exception) else Mock(return_value=failure)
    )
    calendar = Mock(side_effect=[date(2026, 8, 1), day])
    monkeypatch.setattr(
        tasks, "_get_runtime_qlib_config", lambda: {"enabled": True, "provider_uri": "local"}
    )
    monkeypatch.setattr(
        tasks,
        "get_qlib_model_registry_repository",
        lambda: SimpleNamespace(get_active_model=lambda: SimpleNamespace(artifact_hash="model")),
    )
    monkeypatch.setattr(tasks, "_get_qlib_data_latest_date", calendar)
    refresh_name = (
        "_refresh_qlib_runtime_data_for_codes" if scoped else "_refresh_qlib_runtime_data"
    )
    monkeypatch.setattr(tasks, refresh_name, refresh)
    for name in ("_execute_qlib_prediction", "_reuse_latest_qlib_cache", "_upsert_qlib_cache"):
        monkeypatch.setattr(tasks, name, lambda **kwargs: pytest.fail("unexpected score operation"))

    result = tasks.qlib_predict_scores.run(
        scope.universe_id if scoped else "csi300",
        day.isoformat(),
        scope_payload=scope.to_dict() if scoped else None,
    )

    assert result["outcome"] == "blocked"
    assert result["blocked_reason"] == expected_reason
    assert result["must_not_use_for_decision"] is True
    assert result["success"] is False
    assert result["stored"] == 0
    assert "private context" not in str(result)
    refresh.assert_called_once()
    calendar.assert_called_once()


def test_scoped_refresh_failure_does_not_queue_predictions(monkeypatch):
    """A refresh task failure must stop the scoped parent before child fan-out."""
    scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        selection_reason="test",
        trade_date=date(2026, 9, 22),
        portfolio_id=1,
        instrument_codes=("000001.SZ",),
    )
    refresh = Mock(
        return_value={
            "status": "failed",
            "error": "SoftTimeLimitExceeded()",
            "stock_count": 1,
        }
    )
    queue = Mock(return_value=SimpleNamespace(id="should-not-be-queued"))
    monkeypatch.setattr(
        "apps.alpha.application.pool_resolver.PortfolioAlphaPoolResolver",
        lambda: SimpleNamespace(resolve=lambda **kw: SimpleNamespace(scope=scope)),
    )

    result = run_scoped_inference(
        top_n=30,
        portfolio_limit=10,
        pool_mode="price_covered",
        refresh_data=True,
        lookback_days=120,
        trade_date="2026-09-22",
        only_missing=False,
        resolve_trade_date=lambda: date(2026, 9, 22),
        get_active_model=lambda: SimpleNamespace(artifact_hash="model"),
        get_score_cache_repository=lambda: Mock(),
        get_pool_repository=lambda: SimpleNamespace(
            list_active_portfolio_refs=lambda **kw: [{"portfolio_id": 1, "user_id": 1}]
        ),
        cache_is_fresh=lambda *_: False,
        refresh_runtime_for_codes=refresh,
        queue_prediction=queue,
    )

    assert result["status"] == result["outcome"] == "blocked"
    assert result["blocked_reason"] == "model_market_scope_refresh_failed"
    assert result["refresh_result"]["status"] == "blocked"
    assert result["refresh_result"]["reason"] == "model_market_scope_refresh_failed"
    assert result["must_not_use_for_decision"] is True
    assert result["queued_count"] == 0
    assert result["stored"] == 0
    refresh.assert_called_once()
    queue.assert_not_called()


def test_scoped_stale_refresh_does_not_queue_predictions(monkeypatch):
    """A successful response with stale target-date evidence is still blocked."""
    scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        selection_reason="test",
        trade_date=date(2026, 9, 22),
        portfolio_id=1,
        instrument_codes=("000001.SZ",),
    )
    refresh = Mock(
        return_value={
            "status": "success",
            "effective_target_date": "2026-09-21",
            "stock_count": 1,
        }
    )
    queue = Mock(return_value=SimpleNamespace(id="should-not-be-queued"))
    monkeypatch.setattr(
        "apps.alpha.application.pool_resolver.PortfolioAlphaPoolResolver",
        lambda: SimpleNamespace(resolve=lambda **kw: SimpleNamespace(scope=scope)),
    )

    result = run_scoped_inference(
        top_n=30,
        portfolio_limit=10,
        pool_mode="price_covered",
        refresh_data=True,
        lookback_days=120,
        trade_date="2026-09-22",
        only_missing=False,
        resolve_trade_date=lambda: date(2026, 9, 22),
        get_active_model=lambda: SimpleNamespace(artifact_hash="model"),
        get_score_cache_repository=lambda: Mock(),
        get_pool_repository=lambda: SimpleNamespace(
            list_active_portfolio_refs=lambda **kw: [{"portfolio_id": 1, "user_id": 1}]
        ),
        cache_is_fresh=lambda *_: False,
        refresh_runtime_for_codes=refresh,
        queue_prediction=queue,
    )

    assert result["status"] == result["outcome"] == "blocked"
    assert result["blocked_reason"] == "model_market_scope_incomplete"
    assert result["refresh_result"]["error_code"] == "MODEL_MARKET_SCOPE_INCOMPLETE"
    assert result["queued_count"] == 0
    queue.assert_not_called()
