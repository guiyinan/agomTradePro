from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from apps.alpha.application.daily_inference_orchestration import run_scoped_inference
from apps.alpha.application.tasks import (
    _reuse_latest_qlib_cache,
    qlib_daily_inference_alias,
    qlib_daily_scoped_inference_alias,
    qlib_refresh_cache_alias,
)
from apps.alpha.domain.entities import AlphaPoolScope
from apps.alpha.infrastructure.models import AlphaScoreCacheModel


@pytest.mark.django_db
def test_reuse_latest_qlib_cache_uses_broader_cache_for_scoped_pool():
    AlphaScoreCacheModel._default_manager.create(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 18),
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=date(2026, 4, 14),
        model_id="qlib-v1",
        model_artifact_hash="hash-1",
        feature_set_id="alpha158",
        label_id="label",
        data_version="20260414",
        scores=[
            {
                "code": "000001.SZ",
                "score": 0.91,
                "rank": 1,
                "factors": {"quality": 0.3},
                "source": "qlib",
                "confidence": 0.88,
            },
            {
                "code": "600519.SH",
                "score": 0.89,
                "rank": 2,
                "factors": {"quality": 0.2},
                "source": "qlib",
                "confidence": 0.81,
            },
        ],
        status=AlphaScoreCacheModel.STATUS_AVAILABLE,
        metrics_snapshot={},
    )
    pool_scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        instrument_codes=("000001.SZ", "000002.SZ"),
        selection_reason="test",
        trade_date=date(2026, 4, 20),
        display_label="默认组合 · 价格覆盖池",
        portfolio_id=135,
        portfolio_name="默认组合",
    )
    active_model = SimpleNamespace(
        artifact_hash="hash-1",
        model_name="qlib-v1",
        feature_set_id="alpha158",
        label_id="label",
        data_version="20260414",
    )

    result = _reuse_latest_qlib_cache(
        active_model=active_model,
        universe_id=pool_scope.universe_id,
        trade_date=date(2026, 4, 20),
        top_n=10,
        failure_reason="Qlib 预测未返回任何评分",
        pool_scope=pool_scope,
        extra_metadata={"requested_trade_date": "2026-04-20"},
    )

    assert result is not None
    assert result["status"] == "success"
    assert result["fallback_used"] is True
    assert result["scope_fallback_universe_id"] == "csi300"

    scoped_cache = AlphaScoreCacheModel._default_manager.get(scope_hash=pool_scope.scope_hash)
    assert scoped_cache.status == AlphaScoreCacheModel.STATUS_DEGRADED
    assert scoped_cache.universe_id == pool_scope.universe_id
    assert scoped_cache.metrics_snapshot["scope_fallback"] is True
    assert scoped_cache.scores
    assert all(item["confidence"] is None for item in scoped_cache.scores)


def test_qlib_refresh_cache_alias_forwards_top_n_without_type_error():
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 4, 24)

    with (
        patch("apps.alpha.application.tasks.timezone.localdate", return_value=FixedDate.today()),
        patch(
            "apps.alpha.application.tasks.load_open_cn_market_sessions",
            return_value=(FixedDate.today(),),
        ),
        patch("apps.alpha.application.tasks.qlib_predict_scores.delay") as delay_mock,
    ):
        delay_mock.return_value = SimpleNamespace(id="task-1")

        result = qlib_refresh_cache_alias.run(
            universe_id="csi300",
            days_back=0,
            top_n=15,
        )

    assert result["status"] == "success"
    assert result["top_n"] == 15
    delay_mock.assert_called_once_with("csi300", "2026-04-24", 15)


def test_qlib_daily_inference_refreshes_data_before_queueing_prediction():
    with (
        patch(
            "apps.alpha.application.tasks._resolve_recent_closed_trade_date",
            return_value=date(2026, 5, 7),
        ),
        patch("apps.alpha.application.tasks._refresh_qlib_runtime_data") as refresh_mock,
        patch("apps.alpha.application.tasks.qlib_predict_scores.delay") as delay_mock,
    ):
        refresh_mock.return_value = {"status": "success", "latest_local_date_after": "2026-04-24"}
        delay_mock.return_value = SimpleNamespace(id="task-1")

        result = qlib_daily_inference_alias.run(
            universe_id="csi300",
            top_n=20,
            refresh_data=True,
            refresh_universes="csi300,csi500",
            lookback_days=120,
        )

    assert result["status"] == "queued"
    assert result["refresh_result"]["status"] == "success"
    refresh_mock.assert_called_once()
    assert refresh_mock.call_args.kwargs["universes"] == "csi300,csi500"
    assert refresh_mock.call_args.kwargs["lookback_days"] == 120
    delay_mock.assert_called_once_with("csi300", "2026-05-07", 20)


def test_qlib_daily_scoped_inference_queues_active_portfolio_scopes():
    scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        instrument_codes=("000001.SZ", "600000.SH"),
        selection_reason="test",
        trade_date=date(2026, 5, 7),
        display_label="默认组合 · 价格覆盖池",
        portfolio_id=135,
        portfolio_name="默认组合",
    )

    with (
        patch(
            "apps.alpha.application.tasks._resolve_recent_closed_trade_date",
            return_value=date(2026, 5, 7),
        ),
        patch(
            "apps.alpha.application.tasks.get_qlib_model_registry_repository",
            return_value=SimpleNamespace(
                get_active_model=lambda: SimpleNamespace(artifact_hash="hash-1")
            ),
        ),
        patch(
            "apps.alpha.application.tasks.get_alpha_score_cache_repository",
            return_value=SimpleNamespace(get_qlib_cache_for_trade_date=lambda **kwargs: None),
        ),
        patch(
            "apps.alpha.infrastructure.repositories.AlphaPoolDataRepository.list_active_portfolio_refs",
            return_value=[{"portfolio_id": 135, "user_id": 182, "name": "默认组合"}],
        ) as list_refs_mock,
        patch(
            "apps.alpha.application.pool_resolver.PortfolioAlphaPoolResolver.resolve",
            return_value=SimpleNamespace(scope=scope),
        ) as resolve_mock,
        patch(
            "apps.alpha.application.tasks._refresh_qlib_runtime_data_for_codes",
            return_value={
                "status": "success",
                "effective_target_date": "2026-05-07",
                "stock_count": 2,
            },
        ) as refresh_mock,
        patch("apps.alpha.application.tasks.qlib_predict_scores.delay") as delay_mock,
    ):
        delay_mock.return_value = SimpleNamespace(id="task-1")

        result = qlib_daily_scoped_inference_alias.run(
            top_n=12,
            portfolio_limit=10,
            pool_mode="price_covered",
        )

    assert result["status"] == "queued"
    assert result["refresh_result"]["status"] == "success"
    assert result["scoped_stock_count"] == 2
    assert result["queued_count"] == 1
    assert result["stored"] == 0
    assert result["queued"][0]["scope_hash"] == scope.scope_hash
    list_refs_mock.assert_called_once_with(limit=10)
    resolve_mock.assert_called_once()
    refresh_mock.assert_called_once()
    assert refresh_mock.call_args.kwargs["stock_codes"] == {"000001.SZ", "600000.SH"}
    delay_mock.assert_called_once_with(
        scope.universe_id,
        "2026-05-07",
        12,
        scope_payload=scope.to_dict(),
    )


def _dispatch_two_scopes(monkeypatch, evidence, queue):
    day = date(2026, 9, 22)
    codes = ("000001.SZ", "600000.SH")

    def resolve(*, portfolio_id, **kwargs):
        scope = AlphaPoolScope(
            pool_type="portfolio_market",
            market="CN",
            pool_mode="price_covered",
            selection_reason="test",
            trade_date=day,
            portfolio_id=portfolio_id,
            instrument_codes=codes[:portfolio_id],
        )
        return SimpleNamespace(scope=scope)

    monkeypatch.setattr(
        "apps.alpha.application.pool_resolver.PortfolioAlphaPoolResolver",
        lambda: SimpleNamespace(resolve=resolve),
    )
    refresh = Mock(
        return_value={"status": "success", "effective_target_date": day.isoformat(), **evidence}
    )
    refs = [{"portfolio_id": idx, "user_id": idx} for idx in (1, 2)]
    result = run_scoped_inference(
        top_n=30,
        portfolio_limit=10,
        pool_mode="price_covered",
        refresh_data=True,
        lookback_days=120,
        trade_date=day.isoformat(),
        only_missing=False,
        resolve_trade_date=lambda: day,
        get_active_model=lambda: SimpleNamespace(artifact_hash="model"),
        get_score_cache_repository=Mock,
        get_pool_repository=lambda: SimpleNamespace(list_active_portfolio_refs=lambda **kw: refs),
        cache_is_fresh=lambda *_: False,
        refresh_runtime_for_codes=refresh,
        queue_prediction=queue,
    )
    assert refresh.call_args.kwargs["stock_codes"] == set(codes)
    return result


@pytest.mark.parametrize(
    "evidence",
    [
        {},
        {"stock_count": 1},
        {"stock_count": 3},
        {"stock_count": 2, "effective_target_date": "2026-09-23"},
        {"stock_count": 2, "effective_target_date": "2026-09-22x"},
        {"stock_count": 2, "requested_target_date": "2026-09-21"},
        {"stock_count": 2, "must_not_use_for_decision": True},
        {"stock_count": 2, "outcome": "partial"},
        {"stock_count": 1, "suspended_codes": ["600519.SH"]},
        {"stock_count": 1, "suspended_codes": ["600000.SH", "600000.SH"]},
        {"stock_count": 1, "suspended_codes": "600000.SH"},
        {"stock_count": True, "suspended_codes": ["600000.SH"]},
    ],
)
def test_incomplete_scope_coverage_blocks_all_children(monkeypatch, evidence):
    queue = Mock(return_value=SimpleNamespace(id="unexpected"))
    result = _dispatch_two_scopes(monkeypatch, evidence, queue)
    queue.assert_not_called()
    assert result["outcome"] == "blocked"
    assert result["blocked_reason"] == "model_market_scope_incomplete"
    assert result["requested"] == result["failed"] == 3
    assert result["succeeded"] == result["stored"] == result["queued_count"] == 0


def test_verified_suspensions_keep_partial_dispatch_separate_from_storage(monkeypatch):
    queue = Mock(side_effect=[SimpleNamespace(id="first"), RuntimeError("queue unavailable")])
    result = _dispatch_two_scopes(
        monkeypatch, {"stock_count": 1, "suspended_codes": ["600000.SH"]}, queue
    )
    assert queue.call_count == 2
    assert result["outcome"] == "partial"
    assert (result["requested"], result["succeeded"], result["failed"]) == (3, 2, 1)
    assert result["queued_count"] == 1
    assert result["stored"] == 0


@pytest.mark.parametrize(
    ("metrics", "fresh"),
    [
        (None, True),
        ({}, True),
        ({"must_not_use_for_decision": False}, True),
        ({"must_not_use_for_decision": True, "blocked_reason": "qlib_source_data_stale"}, False),
        ({"must_not_use_for_decision": 0}, False),
        ({"must_not_use_for_decision": "false"}, False),
        (["unexpected"], False),
    ],
)
def test_scoped_dispatch_respects_same_day_cache_restrictions(monkeypatch, metrics, fresh):
    """A same-day row cannot suppress refresh when its decision eligibility is blocked."""
    from apps.alpha.application import tasks

    day = date(2026, 9, 22)
    scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        selection_reason="test",
        trade_date=day,
        portfolio_id=135,
        instrument_codes=("000001.SZ",),
    )
    cache = SimpleNamespace(
        status="available",
        asof_date=day,
        scores=[{"code": "000001.SZ", "score": 0.5, "rank": 1}],
        metrics_snapshot=metrics,
    )
    monkeypatch.setattr(
        tasks,
        "get_qlib_model_registry_repository",
        lambda: SimpleNamespace(get_active_model=lambda: SimpleNamespace(artifact_hash="model-a")),
    )
    monkeypatch.setattr(
        tasks,
        "get_alpha_score_cache_repository",
        lambda: SimpleNamespace(get_qlib_cache_for_trade_date=lambda **kwargs: cache),
    )
    monkeypatch.setattr(
        tasks,
        "get_alpha_pool_data_repository",
        lambda: SimpleNamespace(
            list_active_portfolio_refs=lambda **kwargs: [{"portfolio_id": 135, "user_id": 1}]
        ),
    )
    monkeypatch.setattr(
        "apps.alpha.application.pool_resolver.PortfolioAlphaPoolResolver.resolve",
        lambda *args, **kwargs: SimpleNamespace(scope=scope),
    )
    refresh = Mock(return_value={"status": "blocked", "reason": "market_unavailable"})
    queue = Mock()
    monkeypatch.setattr(tasks, "_refresh_qlib_runtime_data_for_codes", refresh)
    monkeypatch.setattr(tasks.qlib_predict_scores, "delay", queue)

    result = qlib_daily_scoped_inference_alias.run(trade_date=day.isoformat(), only_missing=True)

    assert result["fresh_cache_count"] == int(fresh)
    assert result["stored"] == result["queued_count"] == 0
    queue.assert_not_called()
    if fresh:
        refresh.assert_not_called()
        assert result["reason"] == "all_scopes_fresh"
        assert result["outcome"] == "noop"
    else:
        refresh.assert_called_once()
        assert refresh.call_args.kwargs["stock_codes"] == set(scope.instrument_codes)
        assert result["outcome"] == "blocked"
        assert result["blocked_reason"] == "market_unavailable"
