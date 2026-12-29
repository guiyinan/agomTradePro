from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from django.core.cache import cache

from apps.alpha.domain.entities import AlphaPoolScope, AlphaResult
from apps.alpha_trigger.infrastructure.models import AlphaCandidateModel, AlphaTriggerModel
from apps.dashboard.application.alpha_homepage import AlphaHomepageQuery
from apps.dashboard.application.interface_services import get_alpha_exit_watch_payload
from apps.dashboard.application.queries import (
    AlphaDecisionChainQuery,
    AlphaVisualizationQuery,
    DecisionPlaneQuery,
)
from apps.dashboard.application.use_cases import GetDashboardDataUseCase
from apps.data_center.infrastructure.models import AssetMasterModel
from apps.rotation.infrastructure.models import AssetClassModel
from apps.task_monitor.application.repository_provider import get_task_record_repository
from apps.task_monitor.domain.entities import TaskStatus


@pytest.fixture(autouse=True)
def isolate_refresh_notice_task_history(monkeypatch):
    """Keep query unit tests independent of task-monitor persistence."""
    monkeypatch.setattr(
        "apps.dashboard.application.alpha_refresh_notice.list_task_executions",
        lambda *args, **kwargs: [],
    )


def _make_alpha_pool_scope(
    *,
    pool_mode: str,
    trade_date: date,
    display_label: str,
    code: str = "000001.SZ",
    portfolio_id: int | None = 7,
) -> AlphaPoolScope:
    return AlphaPoolScope(
        pool_type="stock",
        market="CN",
        pool_mode=pool_mode,
        instrument_codes=(code,),
        selection_reason="dashboard alpha query test",
        trade_date=trade_date,
        display_label=display_label,
        portfolio_id=portfolio_id,
        portfolio_name="默认组合" if portfolio_id is not None else None,
    )


def test_exit_watch_query_does_not_run_alpha_scoring(monkeypatch):
    """Workspace exit-watch reads stay independent from the expensive Alpha ranking chain."""

    query = object.__new__(AlphaHomepageQuery)
    captured_scope: dict[str, object] = {}
    monkeypatch.setattr(
        "apps.dashboard.application.alpha_homepage.resolve_recent_closed_trade_date",
        lambda: date(2026, 9, 24),
    )
    monkeypatch.setattr(
        query,
        "_build_exit_watchlist",
        lambda **kwargs: (
            captured_scope.update(kwargs) or [{"asset_code": "000001.SZ", "account_id": 21}]
        ),
    )
    monkeypatch.setattr(
        query,
        "_build_exit_watch_summary",
        lambda rows: {"total": len(rows)},
    )
    monkeypatch.setattr(
        query,
        "execute",
        lambda **_: pytest.fail("exit-watch query must not execute Alpha scoring"),
    )

    payload = get_alpha_exit_watch_payload(
        user=SimpleNamespace(id=7),
        query_factory=lambda: query,
        account_id=21,
        asset_code="000001.SZ",
    )

    assert payload == {
        "exit_watchlist": [{"asset_code": "000001.SZ", "account_id": 21}],
        "exit_watch_summary": {"total": 1},
        "exit_watch_available": True,
        "exit_watch_error_code": "",
    }
    assert captured_scope == {
        "user_id": 7,
        "trade_date": date(2026, 9, 24),
        "account_id": 21,
        "asset_code": "000001.SZ",
    }


def test_exit_watch_query_reports_unavailable_instead_of_empty() -> None:
    """Read failures must not be presented as a valid empty exit watch."""

    payload = get_alpha_exit_watch_payload(
        user=SimpleNamespace(id=7),
        query_factory=lambda: (_ for _ in ()).throw(TimeoutError("slow source")),
    )

    assert payload == {
        "exit_watchlist": [],
        "exit_watch_summary": {},
        "exit_watch_available": False,
        "exit_watch_error_code": "exit_watch_unavailable",
    }


def test_alpha_visualization_query_passes_user_to_alpha_service(monkeypatch):
    captured: dict[str, object] = {}
    query = AlphaVisualizationQuery()
    user = SimpleNamespace(id=182, is_authenticated=True, username="admin")

    class FakeAlphaService:
        def get_stock_scores(
            self,
            universe_id: str,
            intended_trade_date: date,
            top_n: int,
            user=None,
            provider_filter=None,
        ):
            captured["user"] = user
            captured["provider_filter"] = provider_filter
            return SimpleNamespace(
                success=True,
                source="cache",
                status="degraded",
                staleness_days=20,
                metadata={
                    "uses_cached_data": True,
                    "is_degraded": True,
                    "reliability_notice": {
                        "title": "Alpha 当前使用历史缓存",
                        "message": "当前展示的是历史缓存评分。",
                        "level": "warning",
                        "code": "historical_cache_result",
                    },
                },
                scores=[
                    SimpleNamespace(
                        code="000001.SZ",
                        score=0.91234,
                        rank=1,
                        source="cache",
                        confidence=0.88,
                        factors={"quality": 0.4},
                        asof_date=date(2026, 3, 10),
                    )
                ],
            )

    monkeypatch.setattr("apps.alpha.application.services.AlphaService", FakeAlphaService)
    monkeypatch.setattr(
        query,
        "_resolve_security_names",
        lambda codes: {"000001.SZ": "平安银行"},
    )
    monkeypatch.setattr(query, "_get_provider_status", lambda: {})
    monkeypatch.setattr(query, "_get_coverage_metrics", lambda: {})
    monkeypatch.setattr(query, "_get_ic_trends", lambda days: [])

    data = query.execute(top_n=1, ic_days=5, user=user)

    assert captured["user"] is user
    assert captured["provider_filter"] == "qlib"
    assert data.stock_scores == [
        {
            "code": "000001.SZ",
            "name": "平安银行",
            "score": 0.9123,
            "rank": 1,
            "source": "cache",
            "confidence": 0.88,
            "factors": {"quality": 0.4},
            "asof_date": "2026-03-10",
        }
    ]
    assert data.stock_scores_meta["source"] == "cache"
    assert data.stock_scores_meta["uses_cached_data"] is True


def test_alpha_visualization_query_uses_dashboard_fast_path_providers(monkeypatch):
    calls: list[str] = []
    query = AlphaVisualizationQuery()

    class FakeAlphaService:
        def get_stock_scores(
            self,
            universe_id: str,
            intended_trade_date: date,
            top_n: int,
            user=None,
            provider_filter=None,
        ):
            calls.append(provider_filter)
            if provider_filter == "qlib":
                return SimpleNamespace(
                    success=False,
                    source="qlib",
                    status="degraded",
                    error_message="缓存缺失，已触发异步推理任务",
                    metadata={"async_task_triggered": True},
                    scores=[],
                )
            if provider_filter == "cache":
                return SimpleNamespace(
                    success=True,
                    source="cache",
                    status="available",
                    staleness_days=0,
                    metadata={
                        "cache_date": "2026-03-10",
                        "asof_date": "2026-03-10",
                        "created_at": "2026-03-10T09:30:00+08:00",
                    },
                    scores=[
                        SimpleNamespace(
                            code="000001.SZ",
                            score=0.91234,
                            rank=1,
                            source="cache",
                            confidence=0.88,
                            factors={"quality": 0.4},
                            asof_date=date(2026, 3, 10),
                        )
                    ],
                )
            raise AssertionError("dashboard fast path should stop after first successful provider")

    monkeypatch.setattr("apps.alpha.application.services.AlphaService", FakeAlphaService)
    monkeypatch.setattr(
        query,
        "_resolve_security_names",
        lambda codes: {"000001.SZ": "平安银行"},
    )
    monkeypatch.setattr(query, "_get_provider_status", lambda: {})
    monkeypatch.setattr(query, "_get_coverage_metrics", lambda: {})
    monkeypatch.setattr(query, "_get_ic_trends", lambda days: [])

    data = query.execute(top_n=1, ic_days=5, user=None)

    assert calls == ["qlib", "cache"]
    assert data.stock_scores[0]["source"] == "cache"
    assert data.stock_scores_meta["uses_cached_data"] is True
    assert data.stock_scores_meta["fallback_from"] == "qlib"
    assert data.stock_scores_meta["refresh_triggered"] is True
    assert "异步推理任务" in data.stock_scores_meta["fallback_reason"]


def test_alpha_homepage_portfolio_context_does_not_refresh_pulse_by_default(monkeypatch):
    captured: dict[str, object] = {}
    query = object.__new__(AlphaHomepageQuery)
    query.portfolio_repo = SimpleNamespace(
        get_portfolio_snapshot=lambda portfolio_id: SimpleNamespace(positions=[])
    )

    class FakeSizingContextUseCase:
        def execute(self, *, portfolio_id, user_id, refresh_pulse_if_stale=True):
            captured["portfolio_id"] = portfolio_id
            captured["user_id"] = user_id
            captured["refresh_pulse_if_stale"] = refresh_pulse_if_stale
            return SimpleNamespace()

    monkeypatch.setattr(
        "apps.dashboard.application.alpha_homepage.GetSizingContextUseCase",
        FakeSizingContextUseCase,
    )

    query._load_portfolio_context(
        user_id=7,
        portfolio_id=21,
        refresh_pulse_if_stale=False,
    )

    assert captured == {
        "portfolio_id": 21,
        "user_id": 7,
        "refresh_pulse_if_stale": False,
    }


@pytest.mark.parametrize("unknown_total_assets", [None, float("nan"), 0.0])
def test_alpha_homepage_does_not_build_sizing_snapshot_from_unknown_equity(
    monkeypatch, unknown_total_assets
):
    query = object.__new__(AlphaHomepageQuery)
    query.portfolio_repo = SimpleNamespace(get_portfolio_snapshot=lambda _portfolio_id: None)
    query.context_repo = SimpleNamespace(
        load_user_account_totals=lambda _user_id: {"total_assets": unknown_total_assets}
    )
    captured: dict[str, object] = {}

    class FakeSizingContextUseCase:
        def execute(self, *, portfolio_id, user_id, refresh_pulse_if_stale=True):
            captured["portfolio_id"] = portfolio_id
            captured["user_id"] = user_id
            captured["refresh_pulse_if_stale"] = refresh_pulse_if_stale
            return SimpleNamespace()

    monkeypatch.setattr(
        "apps.dashboard.application.alpha_homepage.GetSizingContextUseCase",
        FakeSizingContextUseCase,
    )

    position_map, snapshot, sizing_context = query._load_portfolio_context(
        user_id=7,
        portfolio_id=21,
        refresh_pulse_if_stale=False,
    )

    assert position_map == {}
    assert snapshot is None
    assert sizing_context is not None
    assert captured["portfolio_id"] == 21


def test_alpha_homepage_query_uses_cache_first_for_initial_page():
    calls: list[str] = []
    query = object.__new__(AlphaHomepageQuery)

    class FakeAlphaService:
        def get_stock_scores(
            self,
            universe_id: str,
            intended_trade_date: date,
            top_n: int,
            user=None,
            provider_filter=None,
            pool_scope=None,
        ):
            calls.append(provider_filter)
            return SimpleNamespace(
                success=True,
                scores=[SimpleNamespace(code="000001.SZ")],
                source=provider_filter,
                status="available",
                metadata={},
            )

    query.alpha_service = FakeAlphaService()
    result = query._fetch_alpha_result(
        user=SimpleNamespace(id=7, is_authenticated=True),
        scope=_make_alpha_pool_scope(
            pool_mode="price_covered", trade_date=date(2026, 4, 18), display_label="组合"
        ),
        trade_date=date(2026, 4, 18),
        top_n=10,
    )

    assert result.success is True
    assert calls == ["cache"]


def test_alpha_homepage_query_does_not_use_hardcoded_market_fallback_when_scope_cache_missing():
    calls: list[tuple[str, str, bool]] = []
    query = object.__new__(AlphaHomepageQuery)

    class FakeAlphaService:
        def get_stock_scores(
            self,
            universe_id: str,
            intended_trade_date: date,
            top_n: int,
            user=None,
            provider_filter=None,
            pool_scope=None,
        ):
            calls.append((provider_filter, universe_id, pool_scope is not None))
            if provider_filter == "cache" and pool_scope is not None:
                return AlphaResult(
                    success=False,
                    scores=[],
                    source="cache",
                    timestamp="2026-04-18T00:00:00+00:00",
                    status="unavailable",
                    metadata={},
                    error_message="scope cache missing",
                )
            if provider_filter == "simple" and pool_scope is not None:
                return AlphaResult(
                    success=False,
                    scores=[],
                    source="simple",
                    timestamp="2026-04-18T00:00:00+00:00",
                    status="unavailable",
                    metadata={},
                    error_message="fresh quote data missing",
                )
            raise AssertionError("homepage must not query hardcoded market fallback providers")

    query.alpha_service = FakeAlphaService()
    query._trigger_async_inference_if_needed = lambda **kwargs: {
        "refresh_triggered": True,
        "refresh_status": "queued",
        "async_task_id": "task-scope-1",
        "poll_after_ms": 5000,
        "message": "账户池暂无可信 Alpha cache，已自动触发后台 Qlib 推理。",
    }
    scope = _make_alpha_pool_scope(
        pool_mode="market",
        trade_date=date(2026, 4, 18),
        display_label="默认组合 · CN A-share 可交易池",
    )

    result = query._fetch_alpha_result(
        user=SimpleNamespace(id=7, is_authenticated=True),
        scope=scope,
        trade_date=date(2026, 4, 18),
        top_n=10,
    )

    assert result.success is False
    assert calls == [
        ("cache", scope.universe_id, True),
        ("simple", scope.universe_id, True),
    ]
    assert result.status == "unavailable"
    assert result.metadata["hardcoded_fallback_used"] is False
    assert result.metadata["refresh_triggered"] is True
    assert result.metadata["refresh_status"] == "queued"
    assert result.metadata["async_task_id"] == "task-scope-1"
    assert result.metadata["no_recommendation_reason"]
    assert "硬编码" in result.metadata["no_recommendation_reason"]
    meta = query._build_meta(alpha_result=result, scope=scope)
    assert meta["hardcoded_fallback_used"] is False
    assert meta["refresh_triggered"] is True
    assert meta["refresh_status"] == "queued"
    assert meta["async_task_id"] == "task-scope-1"
    assert meta["no_recommendation_reason"] == result.metadata["no_recommendation_reason"]
    assert "instrument_codes" not in meta["scope_metadata"]
    assert meta["scope_metadata"]["pool_size"] == scope.pool_size


def test_alpha_homepage_query_uses_simple_when_cache_is_broader_mapping():
    calls: list[str] = []
    query = object.__new__(AlphaHomepageQuery)

    class FakeAlphaService:
        def get_stock_scores(
            self,
            universe_id: str,
            intended_trade_date: date,
            top_n: int,
            user=None,
            provider_filter=None,
            pool_scope=None,
        ):
            calls.append(provider_filter)
            if provider_filter == "cache":
                return SimpleNamespace(
                    success=True,
                    scores=[SimpleNamespace(code="000001.SZ")],
                    source="cache",
                    status="available",
                    metadata={"derived_from_broader_cache": True},
                )
            if provider_filter == "simple":
                return SimpleNamespace(
                    success=True,
                    scores=[SimpleNamespace(code="000002.SZ")],
                    source="simple",
                    status="available",
                    staleness_days=0,
                    metadata={
                        "provider_source": "simple",
                        "factor_basis": "quote_momentum",
                    },
                )
            raise AssertionError(provider_filter)

    query.alpha_service = FakeAlphaService()
    query._trigger_async_inference_if_needed = lambda **kwargs: {
        "refresh_triggered": True,
        "refresh_status": "queued",
    }
    result = query._fetch_alpha_result(
        user=SimpleNamespace(id=7, is_authenticated=True),
        scope=_make_alpha_pool_scope(
            pool_mode="price_covered", trade_date=date(2026, 4, 18), display_label="组合"
        ),
        trade_date=date(2026, 4, 18),
        top_n=10,
    )

    assert calls == ["cache", "simple"]
    assert result.source == "simple"
    assert result.scores[0].code == "000002.SZ"


def test_alpha_homepage_execute_uses_recent_closed_trade_date(monkeypatch):
    captured: dict[str, object] = {}
    query = object.__new__(AlphaHomepageQuery)
    query.history_repo = SimpleNamespace(list_recent_runs=lambda **kwargs: [])
    query._fetch_alpha_result = lambda **kwargs: SimpleNamespace(
        success=False,
        scores=[],
        source="cache",
        status="unavailable",
        metadata={},
    )
    query._attach_scope_resolution_metadata = lambda **kwargs: None
    query._build_meta = lambda **kwargs: {"recommendation_ready": False}
    query._load_stock_context = lambda codes: {}
    query._load_actionable_map = lambda: {}
    query._load_pending_map = lambda user_id: {}
    query._load_portfolio_context = lambda **kwargs: ({}, None, None)
    query._load_policy_state = lambda: {}
    query._build_exit_watchlist = lambda **kwargs: []
    query._build_exit_watch_summary = lambda items: {}
    query._persist_history = lambda **kwargs: None
    query._serialize_recent_runs = lambda rows: []

    class FakeResolver:
        def resolve(self, *, user_id: int, portfolio_id=None, trade_date=None, pool_mode=None):
            captured["trade_date"] = trade_date
            return SimpleNamespace(
                portfolio_id=portfolio_id or 21,
                portfolio_name="默认组合",
                requested_pool_mode=pool_mode,
                requested_pool_size=42,
                scope_fallback=False,
                fallback_reason="",
                scope=SimpleNamespace(
                    universe_id="portfolio-21-scope",
                    display_label="默认组合 · 严格估值覆盖池",
                    pool_type="portfolio",
                    market="CN",
                    pool_mode=pool_mode or "price_covered",
                    pool_size=42,
                    selection_reason="test",
                    scope_hash="scope-21",
                ),
            )

    monkeypatch.setattr(
        "apps.dashboard.application.alpha_homepage.resolve_recent_closed_trade_date",
        lambda: date(2026, 5, 22),
    )
    monkeypatch.setattr(
        "apps.dashboard.application.alpha_homepage.PortfolioAlphaPoolResolver",
        FakeResolver,
    )

    query.execute(
        user=SimpleNamespace(id=7, is_authenticated=True, username="admin"),
        top_n=10,
        portfolio_id=21,
        pool_mode="price_covered",
        alpha_scope="portfolio",
    )

    assert captured["trade_date"] == date(2026, 5, 22)


@pytest.mark.django_db
def test_alpha_homepage_auto_trigger_uses_scope_payload(monkeypatch):
    captured: dict[str, object] = {}
    query = object.__new__(AlphaHomepageQuery)

    class FakeCache:
        @staticmethod
        def add(key, value, timeout=None):
            captured["cache_key"] = key
            captured["cache_timeout"] = timeout
            return True

    class FakeTask:
        id = "task-auto-1"

    class FakeDelayWrapper:
        @staticmethod
        def delay(universe_id, intended_trade_date, top_n, scope_payload=None):
            captured["universe_id"] = universe_id
            captured["intended_trade_date"] = intended_trade_date
            captured["top_n"] = top_n
            captured["scope_payload"] = scope_payload
            return FakeTask()

    scope = SimpleNamespace(
        universe_id="portfolio-7-deadbeef",
        scope_hash="deadbeef",
        to_dict=lambda: {
            "universe_id": "portfolio-7-deadbeef",
            "scope_hash": "deadbeef",
            "instrument_codes": ["000001.SZ"],
        },
    )
    monkeypatch.setattr("django.core.cache.cache", FakeCache)
    monkeypatch.setattr("apps.alpha.application.tasks.qlib_predict_scores", FakeDelayWrapper)
    query._get_async_refresh_celery_health = lambda: {
        "available": True,
        "active_workers": ["worker@local"],
        "reason": "healthy",
    }

    status = query._trigger_async_inference_if_needed(
        user=SimpleNamespace(id=7, is_authenticated=True),
        scope=scope,
        trade_date=date(2026, 4, 18),
        top_n=10,
    )

    assert status["refresh_triggered"] is True
    assert status["refresh_status"] == "queued"
    assert status["async_task_id"] == "task-auto-1"
    assert captured["universe_id"] == "portfolio-7-deadbeef"
    assert captured["intended_trade_date"] == "2026-04-18"
    assert captured["top_n"] == 10
    assert captured["scope_payload"]["scope_hash"] == "deadbeef"
    assert "csi300" not in str(captured)


@pytest.mark.django_db
def test_alpha_homepage_auto_trigger_records_pending_task_immediately(monkeypatch):
    query = object.__new__(AlphaHomepageQuery)

    class FakeCache:
        @staticmethod
        def add(key, value, timeout=None):
            return True

    class FakeTask:
        id = "task-auto-1"

    class FakeDelayWrapper:
        @staticmethod
        def delay(universe_id, intended_trade_date, top_n, scope_payload=None):
            return FakeTask()

    scope = SimpleNamespace(
        universe_id="portfolio-7-deadbeef",
        scope_hash="deadbeef",
        to_dict=lambda: {
            "universe_id": "portfolio-7-deadbeef",
            "scope_hash": "deadbeef",
            "instrument_codes": ["000001.SZ"],
        },
    )
    monkeypatch.setattr("django.core.cache.cache", FakeCache)
    monkeypatch.setattr("apps.alpha.application.tasks.qlib_predict_scores", FakeDelayWrapper)
    query._get_async_refresh_celery_health = lambda: {
        "available": True,
        "active_workers": ["worker@local"],
        "reason": "healthy",
    }

    status = query._trigger_async_inference_if_needed(
        user=SimpleNamespace(id=7, is_authenticated=True),
        scope=scope,
        trade_date=date(2026, 4, 18),
        top_n=10,
    )

    assert status["refresh_triggered"] is True

    record = get_task_record_repository().get_by_task_id("task-auto-1")
    assert record is not None
    assert record.status == TaskStatus.PENDING
    assert record.task_name == "apps.alpha.application.tasks.qlib_predict_scores"
    assert record.args == ("portfolio-7-deadbeef", "2026-04-18", 10)
    assert record.kwargs["scope_payload"]["scope_hash"] == "deadbeef"


def test_alpha_homepage_auto_trigger_skips_when_no_celery_worker(monkeypatch):
    query = object.__new__(AlphaHomepageQuery)

    class FailCache:
        @staticmethod
        def add(key, value, timeout=None):
            raise AssertionError("cache.add should not run when Celery is unavailable")

    scope = SimpleNamespace(
        universe_id="portfolio-7-deadbeef",
        scope_hash="deadbeef",
        to_dict=lambda: {
            "universe_id": "portfolio-7-deadbeef",
            "scope_hash": "deadbeef",
            "instrument_codes": ["000001.SZ"],
        },
    )
    monkeypatch.setattr("django.core.cache.cache", FailCache)
    query._get_async_refresh_celery_health = lambda: {
        "available": False,
        "active_workers": [],
        "reason": "no_active_workers",
    }

    status = query._trigger_async_inference_if_needed(
        user=SimpleNamespace(id=7, is_authenticated=True),
        scope=scope,
        trade_date=date(2026, 4, 18),
        top_n=10,
    )

    assert status["refresh_triggered"] is False
    assert status["refresh_status"] == "skipped"
    assert status["auto_refresh_error"] == "Alpha refresh worker is unavailable."
    assert "不自动触发后台推理" in status["message"]


def test_alpha_homepage_auto_trigger_releases_lock_when_queue_fails(monkeypatch):
    captured: dict[str, object] = {}
    query = object.__new__(AlphaHomepageQuery)

    class FakeCache:
        @staticmethod
        def add(key, value, timeout=None):
            captured["add_key"] = key
            return True

        @staticmethod
        def delete(key):
            captured["deleted_key"] = key

    class FailDelayWrapper:
        @staticmethod
        def delay(universe_id, intended_trade_date, top_n, scope_payload=None):
            raise RuntimeError("broker down")

    scope = SimpleNamespace(
        universe_id="portfolio-7-deadbeef",
        scope_hash="deadbeef",
        to_dict=lambda: {
            "universe_id": "portfolio-7-deadbeef",
            "scope_hash": "deadbeef",
            "instrument_codes": ["000001.SZ"],
        },
    )
    monkeypatch.setattr("django.core.cache.cache", FakeCache)
    monkeypatch.setattr("apps.alpha.application.tasks.qlib_predict_scores", FailDelayWrapper)
    query._get_async_refresh_celery_health = lambda: {
        "available": True,
        "active_workers": ["worker@local"],
        "reason": "healthy",
    }

    status = query._trigger_async_inference_if_needed(
        user=SimpleNamespace(id=7, is_authenticated=True),
        scope=scope,
        trade_date=date(2026, 4, 18),
        top_n=10,
    )

    assert status["refresh_triggered"] is False
    assert status["refresh_status"] == "failed"
    assert status["auto_refresh_error"] == "Alpha refresh request failed."
    assert "broker down" not in str(status)
    assert captured["deleted_key"] == captured["add_key"]


def test_alpha_homepage_query_triggers_scoped_refresh_when_using_broader_cache():
    query = object.__new__(AlphaHomepageQuery)

    class FakeAlphaService:
        def get_stock_scores(
            self,
            universe_id: str,
            intended_trade_date: date,
            top_n: int,
            user=None,
            provider_filter=None,
            pool_scope=None,
        ):
            return SimpleNamespace(
                success=True,
                scores=[SimpleNamespace(code="000001.SZ")],
                source="cache",
                status="available",
                metadata={
                    "derived_from_broader_cache": True,
                    "provider_source": "qlib",
                },
            )

    query.alpha_service = FakeAlphaService()
    query._trigger_async_inference_if_needed = lambda **kwargs: {
        "refresh_triggered": True,
        "refresh_status": "queued",
        "async_task_id": "task-scope-2",
        "poll_after_ms": 5000,
        "message": "已触发 scoped Qlib 推理。",
    }

    result = query._fetch_alpha_result(
        user=SimpleNamespace(id=7, is_authenticated=True),
        scope=_make_alpha_pool_scope(
            pool_mode="market", trade_date=date(2026, 4, 18), display_label="组合"
        ),
        trade_date=date(2026, 4, 18),
        top_n=10,
    )

    assert result.success is True
    assert result.metadata["refresh_triggered"] is True
    assert result.metadata["refresh_status"] == "queued"
    assert result.metadata["async_task_id"] == "task-scope-2"


def test_alpha_homepage_meta_marks_broader_cache_as_not_ready():
    query = object.__new__(AlphaHomepageQuery)
    scope = _make_alpha_pool_scope(
        pool_mode="market",
        trade_date=date(2026, 4, 21),
        display_label="默认组合 · CN A-share 可交易池",
    )
    result = SimpleNamespace(
        success=True,
        scores=[SimpleNamespace(code="000001.SZ")],
        source="cache",
        status="available",
        staleness_days=0,
        metadata={
            "provider_source": "qlib",
            "requested_trade_date": "2026-04-21",
            "effective_asof_date": "2026-04-21",
            "derived_from_broader_cache": True,
            "latest_available_qlib_result": False,
        },
    )

    meta = query._build_meta(alpha_result=result, scope=scope)

    assert meta["recommendation_ready"] is False
    assert meta["must_not_use_for_decision"] is True
    assert meta["scope_verification_status"] == "derived_from_broader_cache"
    assert meta["readiness_status"] == "blocked_broader_scope_cache"
    assert "broader-scope cache" in meta["blocked_reason"]


def test_alpha_homepage_meta_allows_fresh_data_driven_simple_result():
    query = object.__new__(AlphaHomepageQuery)
    scope = _make_alpha_pool_scope(
        pool_mode="strict_valuation",
        trade_date=date(2026, 4, 21),
        display_label="默认组合 · 严格估值覆盖池",
    )
    result = SimpleNamespace(
        success=True,
        scores=[SimpleNamespace(code="000001.SZ")],
        source="simple",
        status="available",
        staleness_days=0,
        metadata={
            "provider_source": "simple",
            "factor_basis": "quote_momentum",
            "requested_trade_date": "2026-04-21",
            "effective_asof_date": "2026-04-21",
            "latest_available_qlib_result": False,
        },
    )

    meta = query._build_meta(alpha_result=result, scope=scope)

    assert meta["recommendation_ready"] is True
    assert meta["must_not_use_for_decision"] is False
    assert meta["scope_verification_status"] == "verified"
    assert meta["freshness_status"] == "fresh"
    assert meta["readiness_status"] == "ready"


def test_alpha_homepage_meta_blocks_broad_price_pool_as_research_only():
    query = object.__new__(AlphaHomepageQuery)
    scope = _make_alpha_pool_scope(
        pool_mode="price_covered",
        trade_date=date(2026, 5, 21),
        display_label="默认组合 · 价格覆盖池",
        code="600346.SH",
    )
    result = SimpleNamespace(
        success=True,
        scores=[SimpleNamespace(code="600346.SH")],
        source="cache",
        status="available",
        staleness_days=0,
        metadata={
            "provider_source": "qlib",
            "requested_trade_date": "2026-05-21",
            "effective_asof_date": "2026-05-21",
            "latest_available_qlib_result": True,
        },
    )

    meta = query._build_meta(alpha_result=result, scope=scope)

    assert meta["recommendation_ready"] is False
    assert meta["must_not_use_for_decision"] is True
    assert meta["readiness_status"] == "blocked_broad_pool_research_only"
    assert "未纳入账户约束" in meta["blocked_reason"]


def test_alpha_homepage_meta_marks_general_scope_as_research_only():
    query = object.__new__(AlphaHomepageQuery)
    scope = SimpleNamespace(
        scope_hash="general-scope",
        portfolio_id=None,
        display_label="通用 Alpha 研究池",
        pool_mode="general",
        pool_size=1,
        universe_id="csi300",
        to_dict=lambda: {"scope_hash": "general-scope", "universe_id": "csi300"},
        to_summary_dict=lambda: {
            "scope_hash": "general-scope",
            "universe_id": "csi300",
            "pool_size": 1,
        },
    )
    alpha_result = SimpleNamespace(
        success=True,
        source="cache",
        status="available",
        staleness_days=0,
        scores=[SimpleNamespace(code="000001.SZ")],
        metadata={
            "alpha_scope": "general",
            "research_only": True,
            "requested_trade_date": "2026-04-21",
            "effective_asof_date": "2026-04-21",
            "latest_available_qlib_result": True,
        },
    )

    meta = query._build_meta(alpha_result=alpha_result, scope=scope)

    assert meta["alpha_scope"] == "general"
    assert meta["recommendation_ready"] is False
    assert meta["must_not_use_for_decision"] is True
    assert meta["scope_verification_status"] == "general_universe"
    assert meta["readiness_status"] == "research_only"


def test_alpha_homepage_meta_marks_trade_date_adjusted_cache_as_traceable_not_ready():
    query = object.__new__(AlphaHomepageQuery)
    scope = _make_alpha_pool_scope(
        pool_mode="market",
        trade_date=date(2026, 4, 21),
        display_label="默认组合 · CN A-share 可交易池",
    )
    result = SimpleNamespace(
        success=True,
        scores=[SimpleNamespace(code="000001.SZ")],
        source="cache",
        status="available",
        staleness_days=None,
        metadata={
            "provider_source": "qlib",
            "requested_trade_date": "2026-04-21",
            "effective_asof_date": "2026-04-20",
            "trade_date_adjusted": True,
            "latest_available_qlib_result": True,
            "reliability_notice": {
                "message": "请求交易日 2026-04-21 的 Qlib 日线尚未落地。",
            },
        },
    )

    meta = query._build_meta(alpha_result=result, scope=scope)

    assert meta["recommendation_ready"] is False
    assert meta["must_not_use_for_decision"] is True
    assert meta["scope_verification_status"] == "verified"
    assert meta["freshness_status"] == "trade_date_adjusted"
    assert meta["readiness_status"] == "blocked_trade_date_adjusted"
    assert meta["result_age_days"] == 1
    assert meta["is_stale"] is True
    assert meta["trade_date_adjusted"] is True
    assert meta["verified_scope_hash"] == scope.scope_hash
    assert meta["verified_asof_date"] == "2026-04-20"


def test_alpha_homepage_meta_allows_weekend_request_latest_completed_session():
    query = object.__new__(AlphaHomepageQuery)
    scope = _make_alpha_pool_scope(
        pool_mode="strict_valuation",
        trade_date=date(2026, 4, 25),
        display_label="默认组合 · 严格估值覆盖池",
    )
    result = SimpleNamespace(
        success=True,
        scores=[SimpleNamespace(code="000001.SZ", confidence=0.78)],
        source="cache",
        status="available",
        staleness_days=None,
        metadata={
            "provider_source": "qlib",
            "requested_trade_date": "2026-04-25",
            "effective_asof_date": "2026-04-24",
            "effective_trade_date": "2026-04-24",
            "trade_date_adjusted": True,
            "latest_available_qlib_result": True,
            "reliability_notice": {
                "message": "请求交易日 2026-04-25 尚无本地 Qlib 日线。",
            },
        },
    )

    meta = query._build_meta(alpha_result=result, scope=scope)

    assert meta["recommendation_ready"] is True
    assert meta["must_not_use_for_decision"] is False
    assert meta["freshness_status"] == "latest_completed_session"
    assert meta["readiness_status"] == "ready"
    assert meta["result_age_days"] == 1
    assert meta["is_stale"] is False
    assert meta["latest_completed_session_result"] is True
    assert meta["verified_asof_date"] == "2026-04-24"


def test_alpha_homepage_candidate_is_not_actionable_when_readiness_is_blocked():
    query = object.__new__(AlphaHomepageQuery)

    class FakeDecisionEngine:
        @staticmethod
        def evaluate(**kwargs):
            return "allow", ["ALLOW"], "允许观察", {}

    class FakeSizingEngine:
        @staticmethod
        def calculate(**kwargs):
            return 10000.0, 100.0, None, None, "sizing ok"

    class FakeRiskGate:
        @staticmethod
        def check(**kwargs):
            return True, [], [], {"liquidity": "ok"}

    query.decision_engine = FakeDecisionEngine()
    query.sizing_engine = FakeSizingEngine()
    query.risk_gate = FakeRiskGate()

    item = query._build_candidate_item(
        score=SimpleNamespace(
            code="000001.SZ",
            score=0.91,
            rank=1,
            source="qlib",
            confidence=0.82,
            factors={"momentum": 0.9},
            asof_date=date(2026, 4, 21),
        ),
        stock_context={"name": "平安银行", "close": 10.0, "volume": 1000000},
        actionable_candidate=None,
        pending_request=None,
        sizing_context=SimpleNamespace(
            multiplier_result=SimpleNamespace(multiplier=1.0, market_temperature_factor=1.0),
            regime_name="Recovery",
            regime_confidence=0.8,
            pulse_composite=0.2,
            pulse_warning=False,
            market_temperature_score=50.0,
            market_temperature_band="warm",
            market_temperature_threshold_source="system",
            market_temperature_degraded=False,
            market_temperature_blocked_reason="",
            market_temperature_blocks_new_position=False,
            warnings=[],
        ),
        portfolio_snapshot=SimpleNamespace(total_value=100000.0),
        position_map={},
        policy_state={"gate_level": "L1"},
        meta={
            "provider_source": "qlib",
            "scope_hash": "scope-1",
            "scope_label": "账户驱动 Alpha 池",
            "requested_trade_date": "2026-04-21",
            "effective_asof_date": "2026-04-21",
            "recommendation_ready": False,
            "must_not_use_for_decision": True,
            "blocked_reason": "当前结果来自 broader-scope cache 映射。",
            "scope_verification_status": "derived_from_broader_cache",
            "freshness_status": "fresh",
            "result_age_days": 0,
            "verified_scope_hash": "",
            "verified_asof_date": None,
            "latest_available_qlib_result": False,
            "derived_from_broader_cache": True,
        },
    )

    assert item["stage"] == "top_ranked"
    assert item["recommendation_ready"] is False
    assert item["must_not_use_for_decision"] is True
    assert item["blocked_reason"] == "当前结果来自 broader-scope cache 映射。"
    assert item["recommendation_basis"]["scope_verification_status"] == "derived_from_broader_cache"
    assert item["no_buy_reasons"][0]["code"] == "ALPHA_RELIABILITY_BLOCK"


def test_alpha_homepage_watch_candidate_remains_usable_for_decision():
    query = object.__new__(AlphaHomepageQuery)

    class FakeDecisionEngine:
        @staticmethod
        def evaluate(**kwargs):
            return "watch", ["LOW_CONFIDENCE"], "宏观置信度偏低，先观察", {}

    class FakeSizingEngine:
        @staticmethod
        def calculate(**kwargs):
            return 10000.0, 100.0, None, None, "sizing ok"

    class FakeRiskGate:
        @staticmethod
        def check(**kwargs):
            return True, [], [], {"liquidity": "ok"}

    query.decision_engine = FakeDecisionEngine()
    query.sizing_engine = FakeSizingEngine()
    query.risk_gate = FakeRiskGate()

    item = query._build_candidate_item(
        score=SimpleNamespace(
            code="000001.SZ",
            score=0.91,
            rank=1,
            source="simple",
            confidence=0.82,
            factors={"momentum": 0.9},
            asof_date=date(2026, 4, 21),
        ),
        stock_context={"name": "平安银行", "close": 10.0, "volume": 1000000},
        actionable_candidate=None,
        pending_request=None,
        sizing_context=SimpleNamespace(
            multiplier_result=SimpleNamespace(multiplier=1.0, market_temperature_factor=1.0),
            regime_name="Recovery",
            regime_confidence=0.37,
            pulse_composite=0.2,
            pulse_warning=False,
            market_temperature_score=50.0,
            market_temperature_band="warm",
            market_temperature_threshold_source="system",
            market_temperature_degraded=False,
            market_temperature_blocked_reason="",
            market_temperature_blocks_new_position=False,
            warnings=[],
        ),
        portfolio_snapshot=SimpleNamespace(total_value=100000.0),
        position_map={},
        policy_state={"gate_level": "L1"},
        meta={
            "provider_source": "simple",
            "scope_hash": "scope-1",
            "scope_label": "账户驱动 Alpha 池",
            "requested_trade_date": "2026-04-21",
            "effective_asof_date": "2026-04-21",
            "recommendation_ready": True,
            "must_not_use_for_decision": False,
            "blocked_reason": "",
            "scope_verification_status": "verified",
            "freshness_status": "fresh",
            "result_age_days": 0,
            "verified_scope_hash": "scope-1",
            "verified_asof_date": "2026-04-21",
            "latest_available_qlib_result": False,
            "derived_from_broader_cache": False,
        },
    )

    assert item["stage"] == "top_ranked"
    assert item["gate_status"] == "warn"
    assert item["recommendation_ready"] is False
    assert item["must_not_treat_as_recommendation"] is True
    assert item["decision_usable"] is True
    assert item["must_not_use_for_decision"] is False
    assert item["blocked_reason"] == "宏观置信度偏低，先观察"
    assert item["no_buy_reasons"][0]["code"] == "DECISION_WATCH"


def test_alpha_homepage_missing_sizing_context_is_research_only():
    query = object.__new__(AlphaHomepageQuery)

    class FakeDecisionEngine:
        @staticmethod
        def evaluate(**kwargs):
            return "allow", ["ALLOW"], "可执行", {}

    class FakeSizingEngine:
        @staticmethod
        def calculate(**kwargs):
            return 10000.0, 100.0, None, None, "sizing ok"

    class FakeRiskGate:
        @staticmethod
        def check(**kwargs):
            return True, [], [], {"liquidity": "ok"}

    query.decision_engine = FakeDecisionEngine()
    query.sizing_engine = FakeSizingEngine()
    query.risk_gate = FakeRiskGate()

    item = query._build_candidate_item(
        score=SimpleNamespace(
            code="000001.SZ",
            score=0.91,
            rank=1,
            source="qlib",
            confidence=0.82,
            factors={"momentum": 0.9},
            asof_date=date(2026, 4, 21),
        ),
        stock_context={"name": "平安银行", "close": 10.0, "volume": 1000000},
        actionable_candidate=None,
        pending_request=None,
        sizing_context=None,
        portfolio_snapshot=SimpleNamespace(total_value=100000.0),
        position_map={},
        policy_state={"gate_level": "L1"},
        meta={
            "alpha_scope": "portfolio",
            "provider_source": "qlib",
            "scope_hash": "scope-1",
            "must_not_use_for_decision": False,
        },
    )

    assert item["stage"] == "top_ranked"
    assert item["recommendation_ready"] is False
    assert item["must_not_use_for_decision"] is True
    assert item["suggested_notional"] == 0.0
    assert "宏观仓位上下文不可用" in item["blocked_reason"]
    assert item["no_buy_reasons"][0]["code"] == "ALPHA_RELIABILITY_BLOCK"


def test_qlib_missing_confidence_blocks_portfolio_decision_and_sizing():
    from apps.alpha.domain.entities import StockScore

    query = object.__new__(AlphaHomepageQuery)
    day = date(2026, 4, 21)
    scope = _make_alpha_pool_scope(
        pool_mode="strict_valuation", trade_date=day, display_label="账户池"
    )
    score = StockScore("000001.SZ", 0.91, 1, {}, "qlib", None, asof_date=day)
    result = AlphaResult(
        success=True,
        scores=[score],
        source="cache",
        timestamp=day.isoformat(),
        staleness_days=0,
        metadata={
            "provider_source": "qlib",
            "requested_trade_date": day.isoformat(),
            "effective_asof_date": day.isoformat(),
            "latest_available_qlib_result": True,
        },
    )
    meta = query._build_meta(alpha_result=result, scope=scope)
    assert meta["readiness_status"] == "blocked_confidence_unavailable"
    assert meta["must_not_use_for_decision"] and not meta["recommendation_ready"]
    query.decision_engine = SimpleNamespace(
        evaluate=lambda **kwargs: pytest.fail("unknown confidence entered decision policy")
    )
    query.risk_gate = SimpleNamespace(check=lambda **kwargs: (True, [], [], {}))
    item = query._build_candidate_item(
        score=score,
        stock_context={"close": 10.0, "volume": 1000000.0},
        actionable_candidate=None,
        pending_request=None,
        sizing_context=None,
        portfolio_snapshot=SimpleNamespace(total_value=100000.0),
        position_map={},
        policy_state={},
        meta=meta,
    )
    assert item["confidence"] is None
    assert item["must_not_use_for_decision"] and item["suggested_quantity"] == 0
    assert item["extra_payload"]["decision_action"] == "deny"
    assert "未提供置信度" in item["buy_reason_summary"]


def test_alpha_homepage_non_finite_score_never_becomes_actionable():
    query = object.__new__(AlphaHomepageQuery)

    class FakeDecisionEngine:
        @staticmethod
        def evaluate(**kwargs):
            return "allow", ["ALLOW"], "可执行", {}

    class FakeSizingEngine:
        @staticmethod
        def calculate(**kwargs):
            return 10000.0, 100.0, None, None, "sizing ok"

    class FakeRiskGate:
        @staticmethod
        def check(**kwargs):
            return True, [], [], {"liquidity": "ok"}

    query.decision_engine = FakeDecisionEngine()
    query.sizing_engine = FakeSizingEngine()
    query.risk_gate = FakeRiskGate()

    item = query._build_candidate_item(
        score=SimpleNamespace(
            code="000001.SZ",
            score=float("nan"),
            rank=1,
            source="qlib",
            confidence=0.82,
            factors={"momentum": float("inf")},
            asof_date=date(2026, 4, 21),
        ),
        stock_context={"name": "平安银行", "close": 10.0, "volume": 1000000},
        actionable_candidate=None,
        pending_request=None,
        sizing_context=SimpleNamespace(
            multiplier_result=SimpleNamespace(multiplier=1.0, market_temperature_factor=1.0),
            regime_name="Recovery",
            regime_confidence=0.8,
            pulse_composite=0.2,
            pulse_warning=False,
            market_temperature_score=50.0,
            market_temperature_band="warm",
            market_temperature_threshold_source="system",
            market_temperature_degraded=False,
            market_temperature_blocked_reason="",
            market_temperature_blocks_new_position=False,
            warnings=[],
        ),
        portfolio_snapshot=SimpleNamespace(total_value=100000.0),
        position_map={},
        policy_state={"gate_level": "L1"},
        meta={
            "alpha_scope": "portfolio",
            "provider_source": "qlib",
            "scope_hash": "scope-1",
            "must_not_use_for_decision": False,
        },
    )

    assert item["stage"] == "top_ranked"
    assert item["recommendation_ready"] is False
    assert item["must_not_use_for_decision"] is True
    assert item["alpha_score"] is None
    assert item["recommendation_basis"]["factor_basis"] == ["momentum=不可用"]
    assert "Alpha 评分缺失" in item["blocked_reason"]


def test_alpha_homepage_market_temperature_extreme_blocks_new_position():
    query = object.__new__(AlphaHomepageQuery)

    class FakeDecisionEngine:
        @staticmethod
        def evaluate(**kwargs):
            return "allow", ["ALLOW"], "可执行", {}

    class FakeSizingEngine:
        @staticmethod
        def calculate(**kwargs):
            return 10000.0, 100.0, None, None, "sizing ok"

    class FakeRiskGate:
        @staticmethod
        def check(**kwargs):
            return True, [], [], {"liquidity": "ok"}

    query.decision_engine = FakeDecisionEngine()
    query.sizing_engine = FakeSizingEngine()
    query.risk_gate = FakeRiskGate()

    item = query._build_candidate_item(
        score=SimpleNamespace(
            code="000001.SZ",
            score=0.91,
            rank=1,
            source="qlib",
            confidence=0.82,
            factors={"momentum": 0.9},
            asof_date=date(2026, 4, 21),
        ),
        stock_context={"name": "平安银行", "close": 10.0, "volume": 1000000},
        actionable_candidate=None,
        pending_request=None,
        sizing_context=SimpleNamespace(
            multiplier_result=SimpleNamespace(multiplier=0.35, market_temperature_factor=0.35),
            regime_name="Recovery",
            regime_confidence=0.8,
            pulse_composite=0.2,
            pulse_warning=False,
            market_temperature_score=91.0,
            market_temperature_band="extreme",
            market_temperature_threshold_source="system",
            market_temperature_degraded=False,
            market_temperature_blocked_reason="市场温度已进入 extreme，新仓建议暂时关闭。",
            market_temperature_blocks_new_position=True,
        ),
        portfolio_snapshot=SimpleNamespace(total_value=100000.0),
        position_map={},
        policy_state={"gate_level": "L1"},
        meta={
            "provider_source": "qlib",
            "scope_hash": "scope-1",
            "scope_label": "账户驱动 Alpha 池",
            "requested_trade_date": "2026-04-21",
            "effective_asof_date": "2026-04-21",
            "recommendation_ready": True,
            "must_not_use_for_decision": False,
            "blocked_reason": "",
            "scope_verification_status": "verified",
            "freshness_status": "fresh",
            "result_age_days": 0,
            "verified_scope_hash": "scope-1",
            "verified_asof_date": "2026-04-21",
            "latest_available_qlib_result": True,
            "derived_from_broader_cache": False,
        },
    )

    assert item["stage"] == "top_ranked"
    assert item["recommendation_ready"] is False
    assert item["blocked_reason"] == "市场温度已进入 extreme，新仓建议暂时关闭。"
    assert any(reason["code"] == "MARKET_TEMPERATURE_BLOCK" for reason in item["no_buy_reasons"])
    assert item["risk_snapshot"]["market_temperature_band"] == "extreme"


def test_alpha_homepage_hot_market_temperature_shrinks_notional_without_blocking():
    query = object.__new__(AlphaHomepageQuery)

    class FakeDecisionEngine:
        @staticmethod
        def evaluate(**kwargs):
            return "allow", ["ALLOW"], "可执行", {}

    class FakeSizingEngine:
        @staticmethod
        def calculate(**kwargs):
            return 10000.0, 100.0, None, None, "sizing ok"

    class FakeRiskGate:
        @staticmethod
        def check(**kwargs):
            return True, [], [], {"liquidity": "ok"}

    query.decision_engine = FakeDecisionEngine()
    query.sizing_engine = FakeSizingEngine()
    query.risk_gate = FakeRiskGate()

    item = query._build_candidate_item(
        score=SimpleNamespace(
            code="000001.SZ",
            score=0.91,
            rank=1,
            source="qlib",
            confidence=0.82,
            factors={"momentum": 0.9},
            asof_date=date(2026, 4, 21),
        ),
        stock_context={"name": "平安银行", "close": 10.0, "volume": 1000000},
        actionable_candidate=None,
        pending_request=None,
        sizing_context=SimpleNamespace(
            multiplier_result=SimpleNamespace(multiplier=0.9, market_temperature_factor=0.9),
            regime_name="Recovery",
            regime_confidence=0.8,
            pulse_composite=0.2,
            pulse_warning=False,
            market_temperature_score=68.0,
            market_temperature_band="hot",
            market_temperature_threshold_source="user_override",
            market_temperature_degraded=False,
            market_temperature_blocked_reason="",
            market_temperature_blocks_new_position=False,
        ),
        portfolio_snapshot=SimpleNamespace(total_value=100000.0),
        position_map={},
        policy_state={"gate_level": "L1"},
        meta={
            "provider_source": "qlib",
            "scope_hash": "scope-1",
            "scope_label": "账户驱动 Alpha 池",
            "requested_trade_date": "2026-04-21",
            "effective_asof_date": "2026-04-21",
            "recommendation_ready": True,
            "must_not_use_for_decision": False,
            "blocked_reason": "",
            "scope_verification_status": "verified",
            "freshness_status": "fresh",
            "result_age_days": 0,
            "verified_scope_hash": "scope-1",
            "verified_asof_date": "2026-04-21",
            "latest_available_qlib_result": True,
            "derived_from_broader_cache": False,
        },
    )

    assert item["stage"] == "actionable"
    assert item["recommendation_ready"] is True
    assert item["suggested_notional"] == 9000.0
    assert item["risk_snapshot"]["market_temperature_factor"] == 0.9
    assert item["recommendation_basis"]["market_temperature_threshold_source"] == "user_override"
    assert any(reason["code"] == "MARKET_TEMPERATURE_CONTEXT" for reason in item["buy_reasons"])


def test_alpha_homepage_factor_basis_is_explicit_and_data_driven():
    query = object.__new__(AlphaHomepageQuery)

    assert query._build_factor_basis({"momentum": 0.91234, "quality": "0.7", "note": "qlib"}) == [
        "momentum=0.912",
        "quality=0.700",
        "note=qlib",
    ]


def test_alpha_homepage_pending_request_includes_cancel_identity():
    query = object.__new__(AlphaHomepageQuery)

    item = query._serialize_pending_request(
        request_model=SimpleNamespace(
            request_id="req-123",
            asset_code="600519",
            execution_status="PENDING",
            reason="mcp smoke",
            position_pct=0,
            notional=10000,
            quantity=100,
            id=9,
        ),
        stock_context={"name": "贵州茅台"},
    )

    assert item["request_id"] == "req-123"
    assert item["reason_summary"] == "mcp smoke"
    assert item["risk_snapshot"]["execution_status"] == "PENDING"
    assert item["name"] == "贵州茅台"


def test_alpha_homepage_exit_watch_item_uses_canonical_workspace_url_and_processed_label():
    query = object.__new__(AlphaHomepageQuery)
    recommendation = SimpleNamespace(
        recommendation_id="rec-1",
        side="SELL",
        status="ACTIVE",
        user_action="adopted",
        source_signal_ids=[11],
        human_rationale="统一推荐已转为 SELL。",
    )

    item = query._build_exit_watch_item(
        position={
            "account_id": 21,
            "account_name": "默认账户",
            "asset_code": "000001.sz",
            "asset_name": "平安银行",
            "signal_id": 11,
            "shares": 100,
            "market_value": 1200,
            "avg_cost": 10.5,
            "current_price": 12.0,
            "unrealized_pnl_pct": 0.14,
        },
        recommendation_map={"000001.SZ": recommendation},
        transition_order_map={},
        signal_payloads={},
    )

    assert item["user_action"] == "ADOPTED"
    assert item["user_action_label"] == "已采纳"
    assert item["is_processed"] is True
    assert item["recommendation_snapshot"]["user_action"] == "ADOPTED"
    assert item["recommendation_snapshot"]["user_action_label"] == "已采纳"
    assert item["recommendation_snapshot"]["is_processed"] is True
    assert (
        item["decision_workspace_url"]
        == "/decision/workspace/?source=dashboard-exit&security_code=000001.SZ&step=5&account_id=21&action=SELL"
    )


def test_alpha_homepage_exit_watch_rejects_invalid_scope_identifiers(monkeypatch):
    query = object.__new__(AlphaHomepageQuery)
    query.unified_recommendation_repo = SimpleNamespace(
        get_by_account=lambda account_id: [],
    )
    query.transition_plan_repo = SimpleNamespace(
        get_latest_for_account=lambda account_id: None,
    )
    monkeypatch.setattr(
        "apps.dashboard.application.alpha_homepage_exit_watch.list_user_position_payloads",
        lambda **kwargs: [
            {"account_id": True, "asset_code": "000001.SZ"},
            {"account_id": -1, "asset_code": "000002.SZ"},
            {"account_id": "2", "asset_code": "../../admin"},
            {"account_id": "3", "asset_code": "600519.sh", "market_value": 1000},
        ],
    )

    items = query._build_exit_watchlist(
        user_id=7,
        trade_date=date(2026, 4, 21),
    )

    assert [item["asset_code"] for item in items] == ["600519.SH"]
    assert items[0]["account_id"] == 3


def test_alpha_homepage_exit_watch_fails_closed_for_non_finite_values_and_unsafe_ids():
    query = object.__new__(AlphaHomepageQuery)
    recommendation = SimpleNamespace(
        recommendation_id="rec/../../secret",
        side="SELL",
        status="ACTIVE",
        user_action="pending",
        source_signal_ids=[True, -3, "11"],
        confidence=float("nan"),
        composite_score=float("inf"),
        alpha_model_score=float("-inf"),
        stop_loss_price="Infinity",
        human_rationale="provider\ncontrol text",
        reason_codes=["VALID", object()],
    )
    order = SimpleNamespace(
        action="HOLD",
        current_qty=True,
        target_qty=float("inf"),
        delta_qty="bad",
        stop_loss_price="Infinity",
        price_band_low=float("nan"),
        price_band_high=12,
        invalidation_description="bad\nprovider text",
        invalidation_rule={},
        notes=["valid", "bad\nline", object()],
        is_ready_for_approval=False,
    )

    item = query._build_exit_watch_item(
        position={
            "account_id": 21,
            "asset_code": "000001.SZ",
            "signal_id": 11,
            "shares": float("inf"),
            "market_value": float("nan"),
            "avg_cost": True,
            "current_price": "Infinity",
            "unrealized_pnl_pct": float("-inf"),
        },
        recommendation_map={"000001.SZ": recommendation},
        transition_order_map={"000001.SZ": {"order": order, "plan_id": "plan/../../secret"}},
        signal_payloads={"11": {"invalidation_description": "跌破风控线"}},
    )

    assert item["contract_ready"] is False
    assert item["stop_loss_price"] is None
    assert item["shares"] == 0.0
    assert item["market_value"] == 0.0
    assert item["avg_cost"] == 0.0
    assert item["current_price"] == 0.0
    assert item["unrealized_pnl_pct"] == 0.0
    assert item["source_signal_ids"] == ["11"]
    assert item["recommendation_id"] == ""
    assert item["transition_plan_id"] == ""
    assert item["recommendation_detail_url"] == ""
    assert item["transition_plan_detail_url"] == ""
    assert item["recommendation_snapshot"]["confidence"] == 0.0
    assert item["recommendation_snapshot"]["composite_score"] == 0.0
    assert item["recommendation_snapshot"]["alpha_model_score"] == 0.0
    assert item["recommendation_snapshot"]["human_rationale"] == ""
    assert item["recommendation_snapshot"]["reason_codes"] == ["VALID"]
    assert item["transition_plan_snapshot"]["current_qty"] == 0
    assert item["transition_plan_snapshot"]["target_qty"] == 0
    assert item["transition_plan_snapshot"]["delta_qty"] == 0
    assert item["transition_plan_snapshot"]["notes"] == ["valid"]


def test_alpha_homepage_exit_watch_ignores_damaged_plan_as_of():
    query = object.__new__(AlphaHomepageQuery)
    query.transition_plan_repo = SimpleNamespace(
        get_latest_for_account=lambda account_id: SimpleNamespace(
            plan_id="plan-1",
            as_of="2026-04-21",
            orders=[],
        )
    )

    assert (
        query._load_transition_orders(
            account_id=21,
            trade_date=date(2026, 4, 21),
        )
        == {}
    )


def test_alpha_homepage_exit_watch_handles_incompatible_recommendation_timestamps():
    aware = SimpleNamespace(
        security_code="000001.SZ",
        updated_at=datetime(2026, 4, 21, tzinfo=UTC),
    )
    naive = SimpleNamespace(
        security_code="000001.SZ",
        updated_at=datetime(2026, 4, 22),
    )

    result = AlphaHomepageQuery._latest_recommendations_by_security([aware, naive])

    assert result == {"000001.SZ": aware}


def test_alpha_homepage_exit_watch_does_not_log_provider_exception_text(caplog):
    query = object.__new__(AlphaHomepageQuery)

    def fail(*args, **kwargs):
        raise RuntimeError("provider-secret-token")

    query.unified_recommendation_repo = SimpleNamespace(get_by_account=fail)
    query.transition_plan_repo = SimpleNamespace(get_latest_for_account=fail)

    with caplog.at_level("WARNING"):
        assert query._load_unified_recommendations(21) == []
        assert (
            query._load_transition_orders(
                account_id=21,
                trade_date=date(2026, 4, 21),
            )
            == {}
        )

    assert "provider-secret-token" not in caplog.text


def test_alpha_metrics_query_uses_lightweight_provider_registry(monkeypatch):
    query = AlphaVisualizationQuery()

    class FakeAlphaService:
        def get_provider_registry_status(self):
            return {
                "qlib": {
                    "priority": 1,
                    "status": "registered",
                    "max_staleness_days": 3,
                }
            }

        def get_provider_status(self):
            raise AssertionError("homepage metrics must not run provider health checks")

    monkeypatch.setattr("apps.alpha.application.services.AlphaService", FakeAlphaService)
    monkeypatch.setattr(query, "_get_ic_trends", lambda days: [])
    monkeypatch.setattr(query, "_get_coverage_metrics", lambda: {})

    data = query.execute_metrics(ic_days=5)

    assert data.provider_status["data_source"] == "registry"
    assert data.provider_status["providers"]["qlib"]["status"] == "registered"


def test_dashboard_ai_insights_default_to_local_rules(monkeypatch):
    use_case = object.__new__(GetDashboardDataUseCase)
    captured: dict[str, object] = {}

    def fake_fallback(current_regime, snapshot, match_analysis, active_signals, policy_level=None):
        captured["fallback"] = True
        captured["policy_level"] = policy_level
        return ["本地规则建议"]

    monkeypatch.setattr(use_case, "_enhanced_fallback_insights", fake_fallback)

    result = use_case._generate_ai_insights(
        current_regime="Recovery",
        snapshot=SimpleNamespace(
            total_value=100000,
            total_return_pct=1.2,
            positions=[],
            get_invested_ratio=lambda: 0.5,
        ),
        match_analysis=SimpleNamespace(total_match_score=80, hostile_assets=[]),
        active_signals=[],
        policy_level="P0",
    )

    assert result == ["本地规则建议"]
    assert captured == {"fallback": True, "policy_level": "P0"}


@pytest.mark.django_db
def test_resolve_security_names_matches_canonical_asset_without_exchange_suffix():
    AssetMasterModel.objects.create(
        code="000001.SZ",
        name="平安银行",
        short_name="平安银行",
        asset_type="stock",
        exchange="SZSE",
        sector="银行",
        list_date=date(1991, 4, 3),
    )
    cache.clear()

    query = AlphaVisualizationQuery()

    assert query._resolve_security_names(["000001.SZ"]) == {
        "000001.SZ": "平安银行",
    }


@pytest.mark.django_db
def test_resolve_security_names_matches_rotation_assets_for_etf_codes():
    AssetClassModel.objects.create(
        code="510300",
        name="沪深300ETF",
        category="equity",
        description="跟踪沪深300指数",
        currency="CNY",
        is_active=True,
    )

    query = AlphaVisualizationQuery()

    assert query._resolve_security_names(["510300.SH"]) == {
        "510300.SH": "沪深300ETF",
    }


def test_decision_plane_query_attach_asset_names_supports_exchange_suffix(monkeypatch):
    query = DecisionPlaneQuery()
    items = [
        SimpleNamespace(asset_code="000001.SZ", asset_name=""),
        SimpleNamespace(asset_code="510300.SH"),
        SimpleNamespace(asset_code="159915.SZ", asset_name="创业板ETF"),
    ]

    monkeypatch.setattr(
        "apps.asset_analysis.application.asset_name_service.resolve_asset_names",
        lambda codes: {
            "000001": "平安银行",
            "510300.SH": "沪深300ETF",
            "159915.SZ": "不应覆盖已有名称",
        },
    )

    enriched = query._attach_asset_names(items)

    assert enriched[0].asset_name == "平安银行"
    assert enriched[1].asset_name == "沪深300ETF"
    assert enriched[2].asset_name == "创业板ETF"


def test_decision_plane_query_loads_one_consistent_quota_snapshot(monkeypatch):
    from apps.decision_rhythm.application import global_alert_service

    calls = 0

    class FakeService:
        def get_weekly_quota_usage(self, *, account_ids):
            nonlocal calls
            calls += 1
            return {
                "quota_total": 10,
                "quota_used": 3,
                "quota_remaining": 7,
            }

    monkeypatch.setattr(
        global_alert_service,
        "get_decision_rhythm_global_alert_service",
        lambda: FakeService(),
    )
    query = DecisionPlaneQuery()
    monkeypatch.setattr(query, "_get_beta_gate_visible_classes", lambda: "equity")
    monkeypatch.setattr(query, "_get_alpha_status_count", lambda status: 0)
    monkeypatch.setattr(query, "_get_actionable_candidates", lambda max_count, **kwargs: [])
    monkeypatch.setattr(query, "_get_pending_requests", lambda max_count, **kwargs: [])

    result = query.execute()

    assert calls == 1
    assert result.quota_available is True
    assert result.quota_total == 10
    assert result.quota_used == 3
    assert result.quota_remaining == 7
    assert result.quota_usage_percent == 30.0


def test_decision_plane_query_does_not_invent_quota_when_snapshot_is_invalid(monkeypatch):
    from apps.decision_rhythm.application import global_alert_service

    monkeypatch.setattr(
        global_alert_service,
        "get_decision_rhythm_global_alert_service",
        lambda: SimpleNamespace(
            get_weekly_quota_usage=lambda *, account_ids: {
                "quota_total": 10,
                "quota_used": 3,
                "quota_remaining": 10,
            }
        ),
    )

    quota = DecisionPlaneQuery()._get_quota_usage()

    assert quota.available is False
    assert quota.total == 0
    assert quota.used == 0
    assert quota.remaining == 0


@pytest.mark.django_db
def test_decision_plane_query_skips_manual_override_candidates():
    AssetMasterModel.objects.create(
        code="000001.SZ",
        name="平安银行",
        short_name="平安银行",
        asset_type="stock",
        exchange="SZSE",
        sector="银行",
        list_date=date(1991, 4, 3),
    )
    AssetMasterModel.objects.create(
        code="600519.SH",
        name="贵州茅台",
        short_name="贵州茅台",
        asset_type="stock",
        exchange="SSE",
        sector="食品饮料",
        list_date=date(2001, 8, 27),
    )
    cache.clear()

    AlphaTriggerModel.objects.create(
        trigger_id="trigger-auto-1",
        trigger_type=AlphaTriggerModel.MOMENTUM_SIGNAL,
        asset_code="000001.SZ",
        asset_class="equity",
        confidence=0.82,
        status=AlphaTriggerModel.TRIGGERED,
    )
    AlphaTriggerModel.objects.create(
        trigger_id="trigger-manual-1",
        trigger_type=AlphaTriggerModel.MANUAL_OVERRIDE,
        asset_code="600519.SH",
        asset_class="equity",
        confidence=0.95,
        status=AlphaTriggerModel.TRIGGERED,
    )
    AlphaCandidateModel.objects.create(
        candidate_id="cand-auto-1",
        trigger_id="trigger-auto-1",
        asset_code="000001.SZ",
        asset_class="equity",
        confidence=0.82,
        status=AlphaCandidateModel.ACTIONABLE,
    )
    AlphaCandidateModel.objects.create(
        candidate_id="cand-manual-1",
        trigger_id="trigger-manual-1",
        asset_code="600519.SH",
        asset_class="equity",
        confidence=0.95,
        status=AlphaCandidateModel.ACTIONABLE,
    )

    query = DecisionPlaneQuery()

    items = query._get_actionable_candidates(max_count=None)

    assert [item.asset_code for item in items] == ["000001.SZ"]
    assert items[0].asset_name == "平安银行"


def test_alpha_decision_chain_query_builds_unified_chain_relationship():
    query = AlphaDecisionChainQuery()

    alpha_visualization_data = SimpleNamespace(
        stock_scores=[
            {
                "code": "000001.SZ",
                "name": "平安银行",
                "score": 0.91,
                "rank": 1,
                "source": "cache",
                "confidence": 0.88,
                "asof_date": "2026-04-12",
            },
            {
                "code": "600519.SH",
                "name": "贵州茅台",
                "score": 0.89,
                "rank": 2,
                "source": "cache",
                "confidence": 0.84,
                "asof_date": "2026-04-12",
            },
            {
                "code": "300750.SZ",
                "name": "宁德时代",
                "score": 0.85,
                "rank": 3,
                "source": "cache",
                "confidence": 0.81,
                "asof_date": "2026-04-12",
            },
        ],
        stock_scores_meta={
            "requested_trade_date": "2026-04-12",
            "effective_asof_date": "2026-04-11",
        },
    )
    decision_plane_data = SimpleNamespace(
        alpha_actionable_count=2,
        actionable_candidates=[
            SimpleNamespace(
                candidate_id="cand-1",
                asset_code="000001",
                asset_name="平安银行",
                direction="LONG",
                confidence=0.91,
                asset_class="equity",
                valuation_repair=None,
            ),
            SimpleNamespace(
                candidate_id="cand-2",
                asset_code="002594.SZ",
                asset_name="比亚迪",
                direction="LONG",
                confidence=0.87,
                asset_class="equity",
                valuation_repair=None,
            ),
        ],
        pending_requests=[
            SimpleNamespace(
                request_id="req-1",
                asset_code="600519",
                asset_name="贵州茅台",
                direction="BUY",
                execution_status="PENDING",
            )
        ],
    )
    data = query.build(
        alpha_visualization_data=alpha_visualization_data,
        decision_plane_data=decision_plane_data,
    )

    assert data.top_stocks[0]["workflow_stage"] == "actionable"
    assert data.top_stocks[1]["workflow_stage"] == "pending"
    assert data.top_stocks[2]["workflow_stage"] == "top_ranked"
    assert data.overview == {
        "top_ranked_count": 3,
        "actionable_count": 2,
        "actionable_total_count": 2,
        "pending_count": 1,
        "top10_actionable_count": 1,
        "top10_pending_count": 1,
        "top10_rank_only_count": 1,
        "actionable_outside_top10_count": 1,
        "pending_outside_top10_count": 0,
        "actionable_conversion_pct": 33.3,
        "pending_conversion_pct": 33.3,
        "requested_trade_date": "2026-04-12",
        "effective_asof_date": "2026-04-11",
    }
    assert data.actionable_candidates[0]["is_in_top10"] is True
    assert data.actionable_candidates[0]["current_top_rank"] == 1
    assert data.actionable_candidates[1]["is_in_top10"] is False
    assert data.actionable_candidates[1]["origin_stage_label"] == "当前不在 Top 10"
    assert data.pending_requests[0]["is_in_top10"] is True
    assert data.pending_requests[0]["current_top_rank"] == 2


def test_alpha_decision_chain_execute_uses_homepage_fast_path_for_user(monkeypatch):
    captured: dict[str, object] = {}
    user = SimpleNamespace(id=7, username="admin")

    class FakeHomepageQuery:
        def execute(self, *, user, top_n):
            captured["homepage_user"] = user
            captured["homepage_top_n"] = top_n
            return SimpleNamespace(
                top_candidates=[
                    {
                        "code": "000001.SZ",
                        "name": "平安银行",
                        "score": 0.91,
                        "rank": 1,
                        "source": "cache",
                        "confidence": 0.88,
                        "asof_date": "2026-04-12",
                    }
                ],
                meta={
                    "requested_trade_date": "2026-04-12",
                    "effective_asof_date": "2026-04-11",
                },
            )

    class FakeVisualizationQuery:
        def execute(self, *args, **kwargs):
            raise AssertionError("authenticated decision chain should use homepage fast path")

    class FakeDecisionPlaneQuery:
        def execute(self, *, max_candidates, max_pending, user_id=None):
            captured["max_candidates"] = max_candidates
            captured["max_pending"] = max_pending
            captured["user_id"] = user_id
            return SimpleNamespace(
                alpha_actionable_count=0,
                actionable_candidates=[],
                pending_requests=[],
            )

    monkeypatch.setattr(
        "apps.dashboard.application.queries.get_alpha_homepage_query",
        lambda: FakeHomepageQuery(),
    )
    monkeypatch.setattr(
        "apps.dashboard.application.queries.get_alpha_visualization_query",
        lambda: FakeVisualizationQuery(),
    )
    monkeypatch.setattr(
        "apps.dashboard.application.queries.get_decision_plane_query",
        lambda: FakeDecisionPlaneQuery(),
    )

    data = AlphaDecisionChainQuery().execute(
        user=user,
        top_n=5,
        max_candidates=3,
        max_pending=4,
    )

    assert captured == {
        "homepage_user": user,
        "homepage_top_n": 5,
        "max_candidates": 3,
        "max_pending": 4,
        "user_id": user.id,
    }
    assert data.top_stocks[0]["code"] == "000001.SZ"
    assert data.overview["requested_trade_date"] == "2026-04-12"


@pytest.mark.parametrize("mode", ["price_covered", "strict_valuation"])
@pytest.mark.parametrize("code", ["", "000001.SZ"])
def test_homepage_blocks_empty_or_legacy_broad_account_scope(mode, code):
    day = date(2026, 4, 18)
    scope = _make_alpha_pool_scope(pool_mode=mode, trade_date=day, display_label="组合", code=code)
    calls = []

    def get_scores(**kwargs):
        calls.append(kwargs["provider_filter"])
        return AlphaResult(
            success=True,
            scores=[SimpleNamespace(code="000001.SZ")],
            source="cache",
            timestamp=day.isoformat(),
            status="available",
            metadata={"derived_from_broader_cache": True},
        )

    query = object.__new__(AlphaHomepageQuery)
    query.alpha_service = SimpleNamespace(get_stock_scores=get_scores)
    result = query._fetch_alpha_result(
        user=SimpleNamespace(id=7), scope=scope, trade_date=day, top_n=10, allow_refresh=False
    )
    assert calls == (["cache", "simple"] if code else [])
    assert not result.success and not result.scores
    assert result.metadata["refresh_triggered"] is False
    assert query._build_meta(alpha_result=result, scope=scope)["must_not_use_for_decision"] is True
    if not code:
        assert "暂无符合条件" in result.metadata["no_recommendation_reason"]
