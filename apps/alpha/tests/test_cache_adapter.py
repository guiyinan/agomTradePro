from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from django.db import connection
from django.db.models.deletion import ProtectedError
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.alpha.application.interface_services import (
    preview_alpha_score_upload,
    upload_alpha_scores,
)
from apps.alpha.domain.entities import AlphaPoolScope
from apps.alpha.domain.interfaces import AlphaProviderStatus
from apps.alpha.infrastructure.adapters.cache_adapter import CacheAlphaProvider
from apps.alpha.infrastructure.adapters.qlib_adapter import QlibAlphaProvider
from apps.alpha.infrastructure.models import AlphaScoreCacheModel
from apps.alpha.infrastructure.qlib_prediction_runtime import _reuse_latest_qlib_cache
from apps.alpha.infrastructure.repositories import AlphaScoreCacheRepository
from core.exceptions import DataValidationError
from tests.support.alpha_cache_queries import select_only


def _pool(day, portfolio_id, *, mode="price_covered"):
    return AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode=mode,
        instrument_codes=("000001.SZ",),
        selection_reason="test",
        trade_date=day,
        portfolio_id=portfolio_id,
        portfolio_name=f"account-{portfolio_id}",
    )


def _sample(day, *, user=None, scope=None, model="model-a", score=0.25):
    row = {
        "code": "000001.SZ",
        "rank": 1,
        "score": score,
        "confidence": 0.9,
        "factors": {},
        "source": "qlib",
    }
    if scope is None:
        return upload_alpha_scores(
            write_user=user,
            universe_id="csi300",
            asof_date=day,
            intended_trade_date=day,
            model_id=model,
            model_artifact_hash=model,
            scores=[row],
        )[0]
    return AlphaScoreCacheRepository().upsert_qlib_cache(
        universe_id=scope.universe_id,
        user=user,
        trade_date=day,
        asof_date=day,
        model_id=model,
        model_artifact_hash=model,
        scores=[row],
        pool_scope=scope,
    )[0]


@pytest.fixture
def qlib_reader(monkeypatch):
    provider = QlibAlphaProvider(provider_uri=".", model_path=".")
    monkeypatch.setattr(provider, "_get_active_model", lambda: {"artifact_hash": "model-a"})
    return provider


@pytest.mark.django_db
@pytest.mark.parametrize("has_public", [False, True])
def test_qlib_personal_upload_does_not_shadow_system_reads(
    django_user_model, qlib_reader, has_public
):
    today = timezone.localdate()
    owner = django_user_model.objects.create_user(username="owner")
    other = django_user_model.objects.create_user(username="other")
    if has_public:
        _sample(today)
    _sample(today, user=owner, score=0.91)
    cache = CacheAlphaProvider()
    with select_only():
        own = cache.get_stock_scores("csi300", today, user=owner)
        assert own.scores[0].score == 0.91
        for provider in (qlib_reader, cache):
            for reader in (None, other):
                result = provider.get_stock_scores("csi300", today, user=reader)
                assert [row.score for row in result.scores] == ([0.25] if has_public else [])
                assert result.success is has_public
        assert qlib_reader._has_recent_cache() is has_public
        assert cache.get_latest_cache_date("csi300") == (today if has_public else None)
        assert cache.health_check() is (
            AlphaProviderStatus.AVAILABLE if has_public else AlphaProviderStatus.DEGRADED
        )


@pytest.mark.django_db
@pytest.mark.parametrize("bulk", [False, True])
@pytest.mark.parametrize("has_system_score", [False, True])
def test_personal_scores_protect_owner_without_simulated_account(
    django_user_model, qlib_reader, bulk, has_system_score
):
    """An imported user need not have any other records protecting ownership."""
    today = timezone.localdate()
    users = django_user_model.objects
    users.bulk_create([django_user_model(username=name) for name in ("imported", "other")])
    owner = users.get(username="imported")
    other = users.get(username="other")
    if has_system_score:
        _sample(today)
    _sample(today, user=owner, score=0.91)
    private = AlphaScoreCacheModel.objects.get(user=owner)
    before = list(AlphaScoreCacheModel.objects.order_by("pk").values())
    target = users.filter(pk__in=(owner.pk, other.pk)) if bulk else owner
    with pytest.raises(ProtectedError) as exc:
        target.delete()
    assert private in exc.value.protected_objects
    assert users.filter(pk__in=(owner.pk, other.pk)).count() == 2
    assert list(AlphaScoreCacheModel.objects.order_by("pk").values()) == before
    cache = CacheAlphaProvider()
    assert cache.get_stock_scores("csi300", today, user=owner).scores[0].score == 0.91
    for provider in (cache, qlib_reader):
        for reader in (None, other):
            result = provider.get_stock_scores("csi300", today, user=reader)
            assert [row.score for row in result.scores] == ([0.25] if has_system_score else [])
    other.delete()
    assert users.filter(username="imported").exists()
    assert not users.filter(username="other").exists()


def _inconsistent_scope(day, fault):
    scope = _pool(day, 7)
    row = _sample(day, scope=scope)
    if fault == "owner":
        row.scope_metadata.update(portfolio_id=8, portfolio_name="foreign-name")
    elif fault == "membership":
        row.scores.append({**row.scores[0], "code": "600519.SH", "rank": 2})
    elif fault == "day":
        row.scope_metadata["trade_date"] = (day - timedelta(days=1)).isoformat()
    elif fault == "missing":
        row.scope_metadata = None
    elif fault == "snapshot":
        row.metrics_snapshot = {"scope_metadata": _pool(day, 8).to_dict()}
    elif fault == "label":
        row.scope_label = "account-8"
    row.save()
    return scope, row


@pytest.mark.django_db
@pytest.mark.parametrize("fault", ["owner", "membership", "day", "missing", "snapshot", "label"])
@pytest.mark.parametrize("reader", ["cache", "qlib"])
def test_scope_conflict_blocks_whole_batch_before_top_n(qlib_reader, fault, reader):
    day = timezone.localdate()
    scope, _ = _inconsistent_scope(day, fault)
    provider = qlib_reader if reader == "qlib" else CacheAlphaProvider()
    with select_only():
        result = provider.get_stock_scores(scope.universe_id, day, top_n=1, pool_scope=scope)
    assert not result.success and not result.scores
    assert result.status == "unavailable"
    assert result.metadata["must_not_use_for_decision"] is True
    assert result.metadata["blocked_reason"] == "alpha_cache_scope_mismatch"
    assert not {"scope_metadata", "scope_label", "metrics_snapshot"} & result.metadata.keys()
    assert "foreign-name" not in str(result) and "account-8" not in str(result)


@pytest.mark.django_db
@pytest.mark.parametrize("fault", ["owner", "membership", "day", "missing", "snapshot", "label"])
def test_scope_conflict_cannot_suppress_inference_or_seed_forward_fill(fault):
    day = timezone.localdate()
    scope, row = _inconsistent_scope(day, fault)
    before = row.updated_at
    repo = AlphaScoreCacheRepository()
    with select_only():
        existing = repo.get_qlib_cache_for_trade_date(
            universe_id=scope.universe_id,
            trade_date=day,
            model_artifact_hash=row.model_artifact_hash,
            scope_hash=scope.scope_hash,
        )
        fallback = _reuse_latest_qlib_cache(
            active_model=SimpleNamespace(artifact_hash="model-a", model_name="model-a"),
            universe_id=scope.universe_id,
            trade_date=day,
            top_n=1,
            failure_reason="offline",
            pool_scope=scope,
        )
    row.refresh_from_db()
    assert existing is None and fallback is None
    assert row.updated_at == before


@pytest.mark.django_db
def test_broader_cache_skips_residual_account_metadata_and_keeps_valid_source(qlib_reader):
    day = timezone.localdate()
    scope = _pool(day, 7, mode="market")
    _sample(day - timedelta(days=1))
    orphan = _sample(day, score=0.99)
    orphan.scope_metadata = _pool(day, 8).to_dict()
    orphan.save()
    for provider in (qlib_reader, CacheAlphaProvider()):
        result = provider.get_stock_scores("csi300", day, top_n=1)
        assert not result.success and not result.scores
        assert "account-8" not in str(result)
    result = CacheAlphaProvider().get_stock_scores(
        scope.universe_id, day, top_n=1, pool_scope=scope
    )
    assert [item.score for item in result.scores] == [0.25]
    assert result.metadata["asof_date"] == (day - timedelta(days=1)).isoformat()
    source, scores = AlphaScoreCacheRepository().find_broader_qlib_cache_for_scope(
        trade_date=day,
        model_artifact_hash="model-a",
        scope_hash=scope.scope_hash,
        allowed_codes=set(scope.instrument_codes),
    )
    assert source.asof_date == day - timedelta(days=1)
    assert [item["score"] for item in scores] == [0.25]


@pytest.mark.django_db
def test_unscoped_system_upload_keeps_existing_account_cache():
    day = timezone.localdate()
    scope = _pool(day, 7)
    original = _sample(day, scope=scope)
    payload = {
        "write_user": None,
        "universe_id": scope.universe_id,
        "asof_date": day,
        "intended_trade_date": day,
        "model_id": "model-a",
        "model_artifact_hash": "model-a",
        "scores": [{**original.scores[0], "score": 0.76}],
    }
    preview = preview_alpha_score_upload(**payload)
    saved, created = upload_alpha_scores(**payload)
    assert preview["operation"] == "create" and preview["existing"] is None
    assert created and saved.pk != original.pk
    original.refresh_from_db()
    assert original.scope_hash == scope.scope_hash and original.scores[0]["score"] == 0.25
    assert preview_alpha_score_upload(**payload)["existing"]["id"] == saved.pk
    assert upload_alpha_scores(**payload)[1] is False
    assert _sample(day, scope=scope).pk == original.pk


@pytest.mark.django_db
@pytest.mark.parametrize("operation", [preview_alpha_score_upload, upload_alpha_scores])
def test_personal_upload_reports_conflict_before_unique_key_collision(django_user_model, operation):
    day = timezone.localdate()
    scope = _pool(day, 7)
    user = django_user_model.objects.create_user(username="personal")
    original = _sample(day, user=user, scope=scope)
    with (
        select_only(),
        pytest.raises(ValueError, match="alpha_cache_scope_mismatch"),
    ):
        operation(
            write_user=user,
            universe_id=scope.universe_id,
            asof_date=day,
            intended_trade_date=day,
            model_id="model-a",
            model_artifact_hash="model-a",
            scores=[{**original.scores[0], "score": 0.76}],
        )
    original.refresh_from_db()
    assert original.scope_hash == scope.scope_hash and original.scores[0]["score"] == 0.25


@pytest.mark.django_db
def test_scoped_write_rejects_conflicting_metrics_before_upsert():
    day = timezone.localdate()
    scope = _pool(day, 7)
    row = _sample(day, scope=scope)
    with (
        CaptureQueriesContext(connection) as queries,
        pytest.raises(ValueError, match="alpha_cache_scope_mismatch"),
    ):
        AlphaScoreCacheRepository().upsert_qlib_cache(
            universe_id=scope.universe_id,
            trade_date=day,
            asof_date=day,
            pool_scope=scope,
            model_artifact_hash="model-a",
            model_id="model-a",
            scores=row.scores,
            metrics_snapshot={"scope_label": "account-8"},
        )
    assert not queries


@pytest.mark.django_db
def test_broader_fallback_does_not_copy_empty_source_identity(qlib_reader):
    day = timezone.localdate()
    scope = _pool(day, 7, mode="market")
    source = _sample(day)
    source.metrics_snapshot = {"scope_label": None, "scope_hash": None, "scope_metadata": None}
    source.save()
    outcome = _reuse_latest_qlib_cache(
        active_model=SimpleNamespace(artifact_hash="model-a", model_name="model-a"),
        universe_id=scope.universe_id,
        trade_date=day,
        top_n=1,
        failure_reason="offline",
        pool_scope=scope,
    )
    assert outcome and outcome["fallback_used"]
    result = qlib_reader.get_stock_scores(scope.universe_id, day, pool_scope=scope)
    assert [item.score for item in result.scores] == [0.25]
    assert result.metadata["scope_hash"] == scope.scope_hash
    assert result.metadata["scope_fallback_universe_id"] == "csi300"
    assert result.metadata["asof_date"] == day.isoformat()


@pytest.mark.django_db
def test_scoped_write_rejects_cross_pool_rows_before_upsert():
    day = timezone.localdate()
    scope = _pool(day, 7)
    row = _sample(day, scope=scope)
    with CaptureQueriesContext(connection) as queries, pytest.raises(ValueError):
        AlphaScoreCacheRepository().upsert_qlib_cache(
            universe_id=scope.universe_id,
            trade_date=day,
            asof_date=day,
            pool_scope=scope,
            model_artifact_hash="model-a",
            model_id="model-a",
            scores=[*row.scores, {**row.scores[0], "code": "600519.SH"}],
        )
    assert not queries


@pytest.mark.django_db
def test_qlib_private_scope_cannot_skip_scheduled_inference(django_user_model):
    today = timezone.localdate()
    scope = _pool(today, 7)
    _sample(today, user=django_user_model.objects.create_user(username="owner"), scope=scope)
    repo = AlphaScoreCacheRepository()
    lookup = {
        "universe_id": scope.universe_id,
        "trade_date": today,
        "model_artifact_hash": "model-a",
        "scope_hash": scope.scope_hash,
    }
    assert repo.get_qlib_cache_for_trade_date(**lookup) is None
    shared = _sample(today, scope=scope)
    assert repo.get_qlib_cache_for_trade_date(**lookup) == shared


@pytest.mark.django_db
def test_qlib_scope_requires_matching_context_before_broader_lookup(qlib_reader):
    today = timezone.localdate()
    mine, other = _pool(today, 7), _pool(today, 8)
    _sample(today, scope=other, score=0.91)
    for provider in (CacheAlphaProvider(), qlib_reader):
        assert provider.get_stock_scores(other.universe_id, today, pool_scope=other).success
        assert not provider.get_stock_scores(other.universe_id, today).scores
        assert not provider.get_stock_scores(mine.universe_id, today, pool_scope=mine).scores
    _sample(today)
    result = CacheAlphaProvider().get_stock_scores(mine.universe_id, today, pool_scope=mine)
    assert not result.success and not result.scores
    assert other.universe_id not in str(result.metadata)


@pytest.mark.django_db
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize(
    "source", ["private", "other_model", "future", "bad_row", "unavailable", "valid"]
)
def test_qlib_reuse_preserves_owner_model_and_source_date(
    django_user_model, source, scoped, qlib_reader
):
    today = timezone.localdate()
    scope = _pool(today, 7, mode="market") if scoped else None
    day = today + timedelta(days=1 if source == "future" else -1)
    owner = django_user_model.objects.create_user(username="owner") if source == "private" else None
    original = _sample(day, user=owner, model="model-b" if source == "other_model" else "model-a")
    if source == "bad_row":
        original.scores.append({"code": "600519.SH", "asof_date": today.isoformat()})
        original.save(update_fields=["scores"])
    if source == "unavailable":
        original.status = "unavailable"
        original.save(update_fields=["status"])
    target = scope.universe_id if scoped else "csi300"
    with nullcontext() if source == "valid" else select_only():
        result = _reuse_latest_qlib_cache(
            active_model=SimpleNamespace(artifact_hash="model-a", model_name="model-a"),
            universe_id=target,
            trade_date=today,
            top_n=1,
            failure_reason="offline",
            pool_scope=scope,
        )
    rows = AlphaScoreCacheModel.objects.filter(
        universe_id=target, user=None, intended_trade_date=today
    )
    if source != "valid":
        assert result is None
        assert not rows.exists()
        return
    reused = rows.get()
    assert result["fallback_used"] is True
    assert reused.status == "degraded" and reused.asof_date == day
    assert reused.model_artifact_hash == "model-a"
    assert reused.metrics_snapshot["fallback_source_trade_date"] == day.isoformat()
    displayed = qlib_reader.get_stock_scores(target, today, pool_scope=scope)
    assert displayed.success and displayed.status == "degraded"
    assert displayed.scores[0].asof_date == day
    assert displayed.metadata["must_not_use_for_decision"] is True


@pytest.mark.django_db
def test_qlib_reuse_skips_other_portfolio_before_limit():
    today = timezone.localdate()
    mine = _pool(today, 7)
    _sample(today - timedelta(days=1))
    _sample(today, scope=_pool(today, 8), score=0.91)
    candidate, scores = AlphaScoreCacheRepository().find_broader_qlib_cache_for_scope(
        trade_date=today,
        model_artifact_hash="model-a",
        scope_hash=mine.scope_hash,
        allowed_codes=set(mine.instrument_codes),
        limit=1,
    )
    assert candidate.universe_id == "csi300"
    assert scores[0]["score"] == 0.25


@pytest.mark.django_db
def test_unavailable_scores_cannot_be_promoted_by_exact_or_broader_lookup(qlib_reader):
    today = timezone.localdate()
    row = _sample(today)
    row.status = "unavailable"
    row.save(update_fields=["status"])
    scope = _pool(today, 7)
    for provider in (qlib_reader, CacheAlphaProvider()):
        assert not provider.get_stock_scores("csi300", today).scores
        assert not provider.get_stock_scores(scope.universe_id, today, pool_scope=scope).scores


@pytest.mark.django_db
@pytest.mark.parametrize(
    "fault", ["future", "same", "before_asof", "conflict", "partial", "compact"]
)
def test_fallback_dates_block_read_and_reuse_before_clipping(qlib_reader, fault):
    day = timezone.localdate()
    asof = day - timedelta(days=2)
    origin = day - timedelta(days=1)
    row = _sample(day)
    row.status = "degraded"
    row.asof_date = asof
    row.metrics_snapshot = {
        "fallback_mode": "forward_fill_latest_qlib_cache",
        "fallback_source_asof_date": asof.isoformat(),
        "fallback_source_trade_date": origin.isoformat(),
        "must_not_use_for_decision": True,
    }
    if fault == "partial":
        del row.metrics_snapshot["fallback_source_trade_date"]
    elif fault == "conflict":
        row.metrics_snapshot["fallback_source_asof_date"] = origin.isoformat()
    else:
        row.metrics_snapshot["fallback_source_trade_date"] = {
            "future": (day + timedelta(days=1)).isoformat(),
            "same": day.isoformat(),
            "before_asof": (asof - timedelta(days=1)).isoformat(),
            "compact": origin.strftime("%Y%m%d"),
        }[fault]
    row.save()
    target = day + timedelta(days=3)
    scope = _pool(target, 7)
    repo = AlphaScoreCacheRepository()
    with select_only():
        for provider in (CacheAlphaProvider(), qlib_reader):
            result = provider.get_stock_scores("csi300", day, top_n=1)
            assert not result.success and not result.scores
            assert result.metadata["must_not_use_for_decision"] is True
            assert result.metadata["blocked_reason"] == "alpha_cache_fallback_date_invalid"
        assert (
            not CacheAlphaProvider()
            .get_stock_scores(scope.universe_id, target, pool_scope=scope)
            .scores
        )
        assert (
            repo.get_qlib_cache_for_trade_date(
                universe_id="csi300", trade_date=day, model_artifact_hash="model-a"
            )
            is None
        )
        for pool in (None, scope):
            assert (
                _reuse_latest_qlib_cache(
                    active_model=SimpleNamespace(artifact_hash="model-a", model_name="model-a"),
                    universe_id=pool.universe_id if pool else "csi300",
                    trade_date=target,
                    top_n=1,
                    failure_reason="offline",
                    pool_scope=pool,
                )
                is None
            )


@pytest.mark.django_db
@pytest.mark.parametrize("scoped", [False, True])
def test_failed_inference_cannot_rewrite_its_own_target(scoped):
    day = timezone.localdate()
    scope = _pool(day, 7) if scoped else None
    row = _sample(day, scope=scope)
    before = row.updated_at
    with select_only(), pytest.raises(DataValidationError) as raised:
        _reuse_latest_qlib_cache(
            active_model=SimpleNamespace(artifact_hash="model-a", model_name="model-a"),
            universe_id=row.universe_id,
            trade_date=day,
            top_n=1,
            failure_reason="offline",
            pool_scope=scope,
        )
    assert raised.value.code == "QLIB_FALLBACK_TARGET_EXISTS"
    row.refresh_from_db()
    assert row.status == "available" and row.updated_at == before


@pytest.mark.django_db
def test_fallback_task_preserves_existing_scores_without_retry(monkeypatch):
    from apps.alpha.application import tasks

    day = timezone.localdate()
    row = _sample(day)
    before = row.updated_at
    model = SimpleNamespace(artifact_hash="model-a", model_name="model-a")
    monkeypatch.setattr(tasks, "_get_runtime_qlib_config", lambda: {"enabled": True})
    monkeypatch.setattr(tasks, "_require_usable_qlib_runtime", lambda config: None)
    monkeypatch.setattr(
        tasks,
        "get_qlib_model_registry_repository",
        lambda: SimpleNamespace(get_active_model=lambda: model),
    )
    monkeypatch.setattr(tasks, "_get_qlib_data_latest_date", lambda: day)
    monkeypatch.setattr(tasks, "_execute_qlib_prediction", lambda **kwargs: [])
    monkeypatch.setattr(tasks.qlib_predict_scores, "retry", lambda **kw: pytest.fail("retry"))
    with select_only():
        result = tasks.qlib_predict_scores.run("csi300", day.isoformat(), 1)
    assert result["outcome"] == "blocked" and result["stored"] == 0
    assert result["blocked_reason"] == "qlib_fallback_target_exists"
    assert result["must_not_use_for_decision"] is True
    row.refresh_from_db()
    assert row.updated_at == before and row.status == "available"


@pytest.mark.django_db
def test_fallback_uses_original_source_without_chaining_copied_scores():
    day = timezone.localdate()
    original = _sample(day - timedelta(days=2))
    for target in (day - timedelta(days=1), day):
        result = _reuse_latest_qlib_cache(
            active_model=SimpleNamespace(artifact_hash="model-a", model_name="model-a"),
            universe_id="csi300",
            trade_date=target,
            top_n=1,
            failure_reason="offline",
        )
        assert result["fallback_source_trade_date"] == original.intended_trade_date.isoformat()
        saved = AlphaScoreCacheModel.objects.get(intended_trade_date=target)
        assert saved.metrics_snapshot["must_not_use_for_decision"] is True
        assert saved.asof_date == original.asof_date


@pytest.mark.django_db
def test_qlib_reuse_continues_past_invalid_source_without_changing_old_date():
    today = timezone.localdate()
    valid_day = today - timedelta(days=3)
    _sample(valid_day)
    bad = _sample(today - timedelta(days=1))
    bad.scores[0]["asof_date"] = today.isoformat()
    bad.save(update_fields=["scores"])
    result = _reuse_latest_qlib_cache(
        active_model=SimpleNamespace(artifact_hash="model-a", model_name="model-a"),
        universe_id="csi300",
        trade_date=today,
        top_n=1,
        failure_reason="offline",
    )
    assert result["fallback_source_asof_date"] == valid_day.isoformat()
    assert AlphaScoreCacheModel.objects.get(intended_trade_date=today).asof_date == valid_day


@pytest.mark.django_db
def test_cache_provider_rejects_broader_qlib_cache_for_strict_pool():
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
        pool_mode="strict_valuation",
        instrument_codes=("000001.SZ",),
        selection_reason="test",
        trade_date=date(2026, 4, 20),
        display_label="默认组合 · 严格估值覆盖池",
        portfolio_id=135,
        portfolio_name="默认组合",
    )

    result = CacheAlphaProvider().get_stock_scores(
        universe_id=pool_scope.universe_id,
        intended_trade_date=date(2026, 4, 20),
        top_n=10,
        pool_scope=pool_scope,
        user=None,
    )

    assert not result.success and not result.scores


@pytest.mark.django_db
def test_cache_provider_surfaces_trade_date_adjusted_metadata_for_latest_qlib_result():
    AlphaScoreCacheModel._default_manager.create(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 21),
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=date(2026, 4, 20),
        model_id="qlib-v1",
        model_artifact_hash="hash-1",
        feature_set_id="alpha158",
        label_id="label",
        data_version="20260420",
        scores=[
            {
                "code": "000001.SZ",
                "score": 0.91,
                "rank": 1,
                "factors": {"quality": 0.3},
                "source": "qlib",
                "confidence": 0.88,
            }
        ],
        status=AlphaScoreCacheModel.STATUS_AVAILABLE,
        metrics_snapshot={
            "requested_trade_date": "2026-04-21",
            "effective_trade_date": "2026-04-20",
            "trade_date_adjusted": True,
        },
    )

    result = CacheAlphaProvider().get_stock_scores(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 21),
        top_n=10,
        user=None,
    )

    assert result.success is True
    assert result.status == "available"
    assert result.metadata["trade_date_adjusted"] is True
    assert result.metadata["effective_trade_date"] == "2026-04-20"


@pytest.mark.django_db
def test_cache_provider_preserves_degraded_forward_filled_cache_status():
    AlphaScoreCacheModel._default_manager.create(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 21),
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=date(2026, 4, 20),
        model_id="qlib-v1",
        model_artifact_hash="hash-1",
        feature_set_id="alpha158",
        label_id="label",
        data_version="20260420",
        scores=[
            {
                "code": "000001.SZ",
                "score": 0.91,
                "rank": 1,
                "factors": {"quality": 0.3},
                "source": "qlib",
                "confidence": 0.88,
            }
        ],
        status=AlphaScoreCacheModel.STATUS_DEGRADED,
        metrics_snapshot={
            "fallback_mode": "forward_fill_latest_qlib_cache",
            "fallback_reason": "Qlib 实时推理失败，已前推最近可用缓存。",
        },
    )

    result = CacheAlphaProvider().get_stock_scores(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 21),
        top_n=10,
        user=None,
    )

    assert result.success is True
    assert result.status == "degraded"
    assert result.metadata["fallback_mode"] == "forward_fill_latest_qlib_cache"
    assert result.metadata["fallback_reason"] == "Qlib 实时推理失败，已前推最近可用缓存。"


@pytest.mark.django_db
def test_price_pool_rejects_both_broader_cache_and_scoped_forward_fill():
    pool_scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        instrument_codes=("000001.SZ",),
        selection_reason="test",
        trade_date=date(2026, 4, 21),
        display_label="默认组合 · 价格覆盖池",
        portfolio_id=135,
        portfolio_name="默认组合",
    )
    AlphaScoreCacheModel._default_manager.create(
        universe_id=pool_scope.universe_id,
        intended_trade_date=date(2026, 4, 21),
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=date(2026, 4, 20),
        model_id="qlib-v1",
        model_artifact_hash="hash-1",
        feature_set_id="alpha158",
        label_id="label",
        data_version="20260420",
        scores=[
            {
                "code": "000001.SZ",
                "score": 0.91,
                "rank": 1,
                "factors": {"quality": 0.3},
                "source": "qlib",
                "confidence": 0.88,
            }
        ],
        status=AlphaScoreCacheModel.STATUS_DEGRADED,
        metrics_snapshot={
            "fallback_mode": "forward_fill_latest_qlib_cache",
            "fallback_reason": "Qlib 预测未返回任何评分",
            "scope_fallback_universe_id": "csi300",
        },
        scope_hash=pool_scope.scope_hash,
        scope_label=pool_scope.display_label,
        scope_metadata=pool_scope.to_dict(),
    )
    AlphaScoreCacheModel._default_manager.create(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 21),
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=date(2026, 4, 20),
        model_id="qlib-v1",
        model_artifact_hash="hash-1",
        feature_set_id="alpha158",
        label_id="label",
        data_version="20260420",
        scores=[
            {
                "code": "000001.SZ",
                "score": 0.91,
                "rank": 1,
                "factors": {"quality": 0.3},
                "source": "qlib",
                "confidence": 0.88,
            }
        ],
        status=AlphaScoreCacheModel.STATUS_AVAILABLE,
        metrics_snapshot={
            "requested_trade_date": "2026-04-21",
            "effective_trade_date": "2026-04-20",
            "trade_date_adjusted": True,
        },
    )

    result = CacheAlphaProvider().get_stock_scores(
        universe_id=pool_scope.universe_id,
        intended_trade_date=date(2026, 4, 21),
        top_n=10,
        pool_scope=pool_scope,
        user=None,
    )

    assert not result.success and not result.scores
    assert result.metadata["must_not_use_for_decision"] is True


@pytest.mark.django_db
def test_cache_provider_rejects_future_asof_cache_for_historical_trade_date():
    """未来时点生成的评分不得用于更早交易日。"""
    AlphaScoreCacheModel._default_manager.create(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 20),
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=date(2026, 4, 21),
        scores=[
            {
                "code": "000001.SZ",
                "score": 0.99,
                "rank": 1,
                "factors": {},
                "source": "qlib",
                "confidence": 0.99,
            }
        ],
        status=AlphaScoreCacheModel.STATUS_AVAILABLE,
        metrics_snapshot={},
    )

    result = CacheAlphaProvider().get_stock_scores(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 20),
        top_n=10,
    )

    assert result.success is False
    assert result.status == "unavailable"
    assert result.scores == []


@pytest.mark.django_db
def test_cache_provider_rejects_future_asof_broader_scope_fallback():
    """账户池 fallback 同样不得读取未来生成的宽基缓存。"""
    pool_scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="strict_valuation",
        instrument_codes=("000001.SZ",),
        selection_reason="test",
        trade_date=date(2026, 4, 20),
        portfolio_id=135,
    )
    AlphaScoreCacheModel._default_manager.create(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 20),
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=date(2026, 4, 21),
        scores=[
            {
                "code": "000001.SZ",
                "score": 0.99,
                "rank": 1,
                "factors": {},
                "source": "qlib",
                "confidence": 0.99,
            }
        ],
        status=AlphaScoreCacheModel.STATUS_AVAILABLE,
        metrics_snapshot={},
    )

    result = CacheAlphaProvider().get_stock_scores(
        universe_id=pool_scope.universe_id,
        intended_trade_date=date(2026, 4, 20),
        top_n=10,
        pool_scope=pool_scope,
    )

    assert result.success is False
    assert result.scores == []


@pytest.mark.django_db
@pytest.mark.parametrize("top_n", [True, 0, -1, 5001])
def test_cache_provider_rejects_invalid_result_limits(top_n):
    """非法结果上限必须在查询缓存前失败。"""
    result = CacheAlphaProvider().get_stock_scores(
        universe_id="csi300",
        intended_trade_date=date(2026, 4, 20),
        top_n=top_n,
    )

    assert result.success is False
    assert "top_n" in (result.error_message or "")


@pytest.mark.django_db
def test_cache_provider_rejects_mismatched_scope_trade_date():
    """Scope 日期与请求日期不一致时不得跨期回退。"""
    pool_scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="strict_valuation",
        instrument_codes=("000001.SZ",),
        selection_reason="test",
        trade_date=date(2026, 4, 19),
        portfolio_id=135,
    )

    result = CacheAlphaProvider().get_stock_scores(
        universe_id=pool_scope.universe_id,
        intended_trade_date=date(2026, 4, 20),
        pool_scope=pool_scope,
    )

    assert result.success is False
    assert "trade_date" in (result.error_message or "")


@pytest.mark.django_db
def test_cache_provider_health_rejects_future_asof_date():
    """健康检查不得把未来缓存视为新鲜缓存。"""
    tomorrow = date.today() + timedelta(days=1)
    AlphaScoreCacheModel._default_manager.create(
        universe_id="csi300",
        intended_trade_date=tomorrow,
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=tomorrow,
        scores=[],
        status=AlphaScoreCacheModel.STATUS_AVAILABLE,
        metrics_snapshot={},
    )

    provider = CacheAlphaProvider()

    assert provider.health_check().value == "unavailable"
    assert provider._last_health_message == "最新缓存包含未来 asof_date，已拒绝使用"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("staleness_days", "expected_status"),
    ((5, "available"), (6, "degraded")),
)
def test_persisted_qlib_cache_over_max_age_is_degraded_not_current(
    staleness_days: int, expected_status: str
) -> None:
    """A persisted Qlib row beyond the explicit five-day limit is not available data."""
    target_date = date(2026, 4, 20)
    AlphaScoreCacheModel._default_manager.create(
        universe_id="csi300",
        intended_trade_date=target_date,
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        asof_date=target_date - timedelta(days=staleness_days),
        model_id="qlib-age-boundary",
        model_artifact_hash="age-boundary-hash",
        feature_set_id="alpha158",
        label_id="label",
        data_version="age-boundary-fixture",
        scores=[
            {
                "code": "000001.SZ",
                "score": 0.91,
                "rank": 1,
                "factors": {"quality": 0.3},
                "source": "qlib",
                "confidence": 0.88,
            }
        ],
        status=AlphaScoreCacheModel.STATUS_AVAILABLE,
        metrics_snapshot={},
    )

    provider = CacheAlphaProvider(max_staleness_days=5)
    result = provider.get_stock_scores(
        universe_id="csi300",
        intended_trade_date=target_date,
        top_n=10,
        user=None,
    )

    assert result.success is True
    assert result.status == expected_status
    assert result.staleness_days == staleness_days
    assert [score.code for score in result.scores] == ["000001.SZ"]
    if staleness_days == 6:
        assert result.status != "available"
        assert result.metadata["fallback_reason"] == "缓存数据过期 6 天（最大允许 5 天）"
    else:
        assert result.status == "available"


@pytest.mark.parametrize("max_staleness_days", [True, -1, 366])
def test_cache_provider_rejects_invalid_staleness_configuration(max_staleness_days):
    with pytest.raises(ValueError, match="max_staleness_days"):
        CacheAlphaProvider(max_staleness_days=max_staleness_days)


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["price_covered", "strict_valuation"])
@pytest.mark.parametrize(
    "marker",
    [
        {"scope_fallback": True, "scope_fallback_universe_id": "csi300"},
        {"derived_from_broader_cache": True},
        {"scope_fallback_source_universe_id": "csi300"},
        {"derived_from_broader_cache_universe_id": "csi300"},
        {"fallback_mode": "forward_fill_latest_qlib_cache"},
    ],
)
def test_old_clipped_scores_cannot_hide_behind_matching_scope(qlib_reader, mode, marker):
    day = timezone.localdate()
    scope = _pool(day, 7, mode=mode)
    row = _sample(day, scope=scope)
    row.metrics_snapshot = marker
    row.save(update_fields=["metrics_snapshot"])
    for provider in (CacheAlphaProvider(), qlib_reader):
        result = provider.get_stock_scores(scope.universe_id, day, pool_scope=scope)
        assert not result.success and not result.scores
        assert result.metadata["must_not_use_for_decision"] is True
    assert (
        AlphaScoreCacheRepository().get_qlib_cache_for_trade_date(
            universe_id=scope.universe_id,
            trade_date=day,
            model_artifact_hash="model-a",
            scope_hash=scope.scope_hash,
        )
        is None
    )
