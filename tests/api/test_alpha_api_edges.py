from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.alpha.application.services import AlphaProviderRegistry, AlphaService
from apps.alpha.domain.entities import AlphaResult, StockScore
from apps.alpha.domain.interfaces import AlphaProviderStatus
from apps.alpha.infrastructure.adapters.qlib_adapter import QlibAlphaProvider
from apps.alpha.infrastructure.models import AlphaAlertModel, AlphaScoreCacheModel


@pytest.fixture(autouse=True)
def stub_stock_context_lookup(monkeypatch):
    """Keep Alpha API contracts isolated from read-through market-data backfills."""

    monkeypatch.setattr(
        "apps.equity.application.query_services.get_stock_name_map",
        lambda _codes: {},
    )


@pytest.fixture
def staff_user(db):
    return get_user_model().objects.create_user(
        username="alpha_staff",
        password="testpass123",
        email="alpha-staff@example.com",
        is_staff=True,
    )


@pytest.mark.django_db
def test_alpha_provider_status_success_contract(authenticated_client):
    cache.clear()
    with patch(
        "apps.alpha.interface.views.AlphaService.get_provider_status",
        return_value={
            "cache": {
                "priority": 10,
                "status": "available",
                "max_staleness_days": 5,
                "error": None,
            },
            "simple": {
                "priority": 100,
                "status": "degraded",
                "max_staleness_days": 7,
                "error": "fallback mode",
            },
        },
    ) as mock_status:
        response = authenticated_client.get("/api/alpha/providers/status/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    assert response.json() == {
        "cache": {
            "priority": 10,
            "status": "available",
            "max_staleness_days": 5,
            "error": None,
        },
        "simple": {
            "priority": 100,
            "status": "degraded",
            "max_staleness_days": 7,
            "error": "fallback mode",
        },
    }
    mock_status.assert_called_once_with()


@pytest.mark.django_db
def test_alpha_available_universes_success_contract(authenticated_client):
    cache.clear()
    with patch(
        "apps.alpha.interface.views.AlphaService.get_available_universes",
        return_value=["csi500", "csi300", "csi300"],
    ) as mock_universes:
        response = authenticated_client.get("/api/alpha/universes/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    assert response.json() == {"universes": ["csi300", "csi500"]}
    mock_universes.assert_called_once_with()


@pytest.mark.django_db
def test_alpha_health_success_contract(authenticated_client):
    cache.clear()
    with patch(
        "apps.alpha.interface.views.AlphaService.get_provider_status",
        return_value={
            "qlib": {"status": "unavailable"},
            "cache": {"status": "available"},
            "simple": {"status": "degraded"},
        },
    ) as mock_status:
        response = authenticated_client.get("/api/alpha/health/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    payload = response.json()
    assert payload["status"] == "healthy"
    assert payload["providers"] == {"available": 2, "total": 3}
    assert payload["timestamp"]
    mock_status.assert_called_once_with()


@pytest.mark.django_db
@pytest.mark.parametrize("query", ["", "&provider=qlib"])
def test_alpha_score_get_is_read_only_on_qlib_cache_miss(
    authenticated_client,
    monkeypatch,
    tmp_path,
    query,
):
    """The public GET chain must never enqueue or run inference on a cache miss."""

    provider = QlibAlphaProvider(
        provider_uri=str(tmp_path / "qlib-data"),
        model_path=str(tmp_path / "model.pkl"),
    )
    monkeypatch.setattr(provider, "health_check", lambda: AlphaProviderStatus.DEGRADED)
    monkeypatch.setattr(provider, "_get_from_cache", lambda *args, **kwargs: None)
    trigger_calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        provider,
        "_trigger_infer_task",
        lambda *args, **kwargs: trigger_calls.append(args) or "queued",
    )
    registry = AlphaProviderRegistry()
    registry.register(provider)
    service = object.__new__(AlphaService)
    service._registry = registry
    monkeypatch.setattr("apps.alpha.interface.views.AlphaService", lambda: service)

    alerts_before = AlphaAlertModel._default_manager.count()
    response = authenticated_client.get(f"/api/alpha/scores/?top_n=5{query}")

    assert response.status_code == 200
    assert response.json()["status"] == "unavailable"
    assert response.json()["metadata"]["blocked_reason"] == (
        "Qlib 缓存缺失，等待显式刷新或调度推理。"
    )
    assert response.json()["metadata"]["provider_failures"] == [
        {"provider": "qlib", "reason_code": "read_only_cache_miss"}
    ]
    assert trigger_calls == []
    assert AlphaAlertModel._default_manager.count() == alerts_before


@pytest.mark.django_db
def test_qlib_score_get_isolates_personal_uploads(client, auth_user, monkeypatch):
    """A shared active model ID cannot make an uploaded score public."""
    other = get_user_model().objects.create_user(username="other_qlib_reader")
    today = timezone.localdate()
    provider = QlibAlphaProvider(provider_uri=".", model_path=".")
    monkeypatch.setattr(provider, "health_check", lambda: AlphaProviderStatus.AVAILABLE)
    monkeypatch.setattr(provider, "_get_active_model", lambda: {"artifact_hash": "active"})
    registry = AlphaProviderRegistry()
    registry.register(provider)
    service = object.__new__(AlphaService)
    service._registry = registry
    monkeypatch.setattr("apps.alpha.interface.views.AlphaService", lambda: service)
    query = {"universe": "csi300", "provider": "qlib", "trade_date": today.isoformat()}
    client.force_login(other)
    for user, code in ((auth_user, "600547.SH"), (None, "600519.SH")):
        AlphaScoreCacheModel.objects.create(
            user=user,
            universe_id="csi300",
            intended_trade_date=today,
            asof_date=today,
            provider_source="qlib",
            model_artifact_hash="active",
            scores=[{"code": code, "score": 0.8, "rank": 1, "confidence": 0.9, "factors": {}}],
        )
        with CaptureQueriesContext(connection) as queries:
            for _ in range(2):
                response = client.get("/api/alpha/scores/", query)
                assert response.status_code == 200
                assert response["Content-Type"].startswith("application/json")
                assert b"600547.SH" not in response.content
                body = response.json()
                assert [s["code"] for s in body["stocks"]] == ([] if user else ["600519.SH"])
                if user:
                    assert body["status"] == "unavailable"
        assert all(
            q["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
            for q in queries
        )


@pytest.mark.django_db
def test_scope_conflict_is_read_only_and_redacted_on_score_api(client, auth_user, monkeypatch):
    """A general query must not expose portfolio data stranded on a legacy row."""
    day = timezone.localdate()
    provider = QlibAlphaProvider(provider_uri=".", model_path=".")
    monkeypatch.setattr(provider, "health_check", lambda: AlphaProviderStatus.AVAILABLE)
    monkeypatch.setattr(provider, "_get_active_model", lambda: {"artifact_hash": "active"})
    registry = AlphaProviderRegistry()
    registry.register(provider)
    service = object.__new__(AlphaService)
    service._registry = registry
    monkeypatch.setattr("apps.alpha.interface.views.AlphaService", lambda: service)
    AlphaScoreCacheModel.objects.create(
        universe_id="csi300",
        provider_source="qlib",
        model_artifact_hash="active",
        intended_trade_date=day,
        asof_date=day,
        scope_metadata={"portfolio_name": "foreign-name", "portfolio_id": 23},
        scores=[{"code": "600547.SH", "score": 0.8, "rank": 1, "confidence": 0.9, "factors": {}}],
    )
    client.force_login(auth_user)
    with CaptureQueriesContext(connection) as queries:
        for _ in range(2):
            response = client.get(
                "/api/alpha/scores/",
                {
                    "universe": "csi300",
                    "provider": "qlib",
                    "trade_date": day.isoformat(),
                },
            )
            assert response.status_code == 200
            assert response["Content-Type"].startswith("application/json")
            body = response.json()
            assert body["status"] == "unavailable" and body["stocks"] == []
            assert body["metadata"]["blocked_reason"] == "alpha_cache_scope_mismatch"
            assert body["metadata"]["must_not_use_for_decision"] is True
            assert b"foreign-name" not in response.content and b"600547.SH" not in response.content
    assert all(
        q["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE ")) for q in queries
    )


@pytest.mark.django_db
def test_alpha_cache_reads_preserve_user_and_age_without_writes(client, auth_user):
    """A fresh private score cannot replace another user's stale or missing observation."""
    other = get_user_model().objects.create_user(username="alpha_fresh")
    empty = get_user_model().objects.create_user(username="alpha_empty")
    today = timezone.localdate()
    for user, age, code in [(auth_user, 10, "600547.SH"), (other, 1, "600519.SH")]:
        AlphaScoreCacheModel.objects.create(
            user=user,
            universe_id="csi300",
            intended_trade_date=today,
            asof_date=today - timedelta(days=age),
            provider_source="qlib",
            model_artifact_hash=f"private-{user.pk}",
            scores=[{"code": code, "score": 0.8, "rank": 1, "confidence": 0.9, "factors": {}}],
        )
    url = "/api/alpha/scores/"
    query = {"universe": "csi300", "provider": "cache", "trade_date": today.isoformat()}
    for user in (auth_user, other, empty, auth_user):
        client.force_login(user)
        with CaptureQueriesContext(connection) as queries:
            for _ in range(2):
                response = client.get(url, query)
                assert response.status_code == 200
                assert response["Content-Type"].startswith("application/json")
                body = response.json()
                if user == empty:
                    assert body["stocks"] == []
                    assert body["status"] == "unavailable"
                    continue
                age, code = (10, "600547.SH") if user == auth_user else (1, "600519.SH")
                assert [row["code"] for row in body["stocks"]] == [code]
                assert body["staleness_days"] == age
                metadata = body["metadata"]
                assert metadata["asof_date"] == (today - timedelta(days=age)).isoformat()
                if user == auth_user:
                    assert metadata["must_not_use_for_decision"] is True
                    assert metadata["freshness_status"] == "stale"
                    assert metadata["blocked_reason"] == "alpha_source_data_stale"
        assert all(
            query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
            for query in queries
        ), [query["sql"].split()[0] for query in queries]


@pytest.mark.django_db
def test_alpha_scores_reject_invalid_top_n(authenticated_client):
    response = authenticated_client.get("/api/alpha/scores/?top_n=0")

    assert response.status_code == 400
    payload = response.json()
    assert payload["success"] is False
    assert payload["status"] == "invalid_request"
    assert "top_n" in payload["error"]


@pytest.mark.django_db
def test_alpha_scores_support_limit_offset_pagination(authenticated_client):
    scores = [
        StockScore(
            code=f"00000{index}.SZ",
            score=1.0 - (index / 100),
            rank=index,
            factors={"momentum": 0.5},
            source="test",
            confidence=0.9,
            asof_date=date(2026, 4, 2),
            intended_trade_date=date(2026, 4, 3),
            universe_id="csi300",
        )
        for index in range(1, 6)
    ]
    result = AlphaResult(
        success=True,
        scores=scores,
        source="test",
        timestamp="2026-04-03T09:30:00+08:00",
    )

    with patch(
        "apps.alpha.interface.views.AlphaService.get_stock_scores",
        return_value=result,
    ) as get_scores:
        response = authenticated_client.get("/api/alpha/scores/?top_n=5&limit=2&offset=2")

    assert response.status_code == 200
    payload = response.json()
    assert [stock["rank"] for stock in payload["stocks"]] == [3, 4]
    assert payload["total"] == 5
    assert payload["limit"] == 2
    assert payload["offset"] == 2
    assert payload["page"] == 2
    assert payload["page_size"] == 2
    get_scores.assert_called_once()
    assert get_scores.call_args.args[:3] == ("csi300", date.today(), 5)


@pytest.mark.django_db
def test_alpha_scores_rejects_pagination_window_above_top_limit(authenticated_client):
    response = authenticated_client.get("/api/alpha/scores/?limit=2&offset=499")

    assert response.status_code == 400
    payload = response.json()
    assert payload["success"] is False
    assert "limit" in payload["error"]


@pytest.mark.django_db
def test_alpha_scores_non_staff_cannot_query_other_user(authenticated_client):
    response = authenticated_client.get("/api/alpha/scores/?user_id=42")

    assert response.status_code == 403
    payload = response.json()
    assert payload["success"] is False
    assert payload["status"] == "forbidden"


@pytest.mark.django_db
def test_alpha_upload_scores_requires_admin_for_system_scope(authenticated_client):
    response = authenticated_client.post(
        "/api/alpha/scores/upload/",
        {
            "universe_id": "csi300",
            "asof_date": "2026-04-02",
            "intended_trade_date": "2026-04-03",
            "scope": "system",
            "scores": [
                {"code": "600519.SH", "score": 0.9, "rank": 1},
            ],
        },
        format="json",
    )

    assert response.status_code == 403
    assert response.json()["error"] == "只有管理员可以上传系统级评分（scope=system）"


@pytest.mark.django_db
def test_factor_exposure_corruption_returns_stable_service_error(authenticated_client):
    with patch(
        "apps.alpha.interface.views.get_factor_exposure_payload",
        side_effect=RuntimeError("postgresql://user:secret@internal-db"),
    ):
        response = authenticated_client.get("/api/alpha/factor-exposure/000001.SZ/?provider=simple")

    assert response.status_code == 503
    assert response.json() == {
        "success": False,
        "error": "alpha_factor_exposure_unavailable",
    }
    assert "secret@internal-db" not in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("path", "patched_name"),
    [
        (
            "/api/alpha/scores/upload/preview/",
            "preview_alpha_score_upload",
        ),
        (
            "/api/alpha/scores/upload/",
            "upload_alpha_scores",
        ),
    ],
)
def test_alpha_upload_repository_failure_returns_stable_service_error(
    authenticated_client,
    path,
    patched_name,
):
    payload = {
        "universe_id": "csi300",
        "asof_date": "2026-04-02",
        "intended_trade_date": "2026-04-03",
        "scores": [{"code": "600519.SH", "score": 0.9, "rank": 1}],
    }
    with patch(
        f"apps.alpha.interface.score_upload_api_views.{patched_name}",
        side_effect=RuntimeError("postgresql://user:secret@internal-db"),
    ):
        response = authenticated_client.post(path, payload, format="json")

    assert response.status_code == 503
    assert response.json() == {
        "success": False,
        "error": "alpha_score_cache_unavailable",
    }
    assert "secret@internal-db" not in response.content.decode()


@pytest.mark.django_db
def test_alpha_health_returns_503_when_all_providers_unavailable(authenticated_client):
    with patch(
        "apps.alpha.interface.views.AlphaService.get_provider_status",
        return_value={
            "qlib": {"status": "unavailable"},
            "cache": {"status": "unavailable"},
        },
    ):
        response = authenticated_client.get("/api/alpha/health/")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "unhealthy"
    assert payload["providers"] == {"available": 0, "total": 2}
