"""Exercise the post-close check against the Alpha task result builders."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps.alpha.application.daily_inference_orchestration import run_daily_inference
from apps.alpha.application.task_outcome_contracts import post_cache_prediction_result
from tests.acceptance.alpha_daily_close import EvidenceMissing, UpdateFailed, check_close, main

DAY = "2026-12-25"
OLD = "2026-11-10"


@pytest.fixture
def reports() -> dict[str, Any]:
    """Build one general-pool dispatch, its completed child and the two readbacks."""
    refresh = {
        "status": "success",
        "universes": ["csi300"],
        "requested_target_date": DAY,
        "effective_target_date": DAY,
        "latest_local_date_after": DAY,
        "feature_series_written": 1800,
        "stock_count": 299,
        "suspended_codes": ["600001.SH"],
    }
    daily = run_daily_inference(
        universe_id="csi300",
        top_n=30,
        refresh_data=True,
        refresh_universes=None,
        lookback_days=400,
        trade_date=None,
        resolve_trade_date=lambda: date.fromisoformat(DAY),
        refresh_runtime_data=lambda **kwargs: refresh,
        queue_prediction=lambda *args: SimpleNamespace(id="prediction"),
    )
    child = post_cache_prediction_result(
        universe_id="csi300",
        scope_hash=None,
        trade_date=DAY,
        cache_created=False,
        stock_count=30,
        model_artifact_hash="model",
        source_is_stale=False,
        execution_metadata={
            "requested_trade_date": DAY,
            "effective_trade_date": DAY,
            "qlib_data_latest_date": DAY,
            "trade_date_adjusted": False,
        },
        workspace_metadata={},
    )
    tasks = [
        {
            "task_name": "apps.alpha.application.tasks.qlib_predict_scores",
            "task_id": "prediction",
            "status": "success",
            "result": child,
        },
        {
            "task_name": "alpha.qlib_daily_inference",
            "task_id": "beat-run",
            "status": "success",
            "result": daily,
        },
    ]
    cache = {
        "universe_id": "csi300",
        "scope_hash": None,
        "model_artifact_hash": "model",
        "intended_trade_date": DAY,
        "asof_date": DAY,
        "status": "available",
        "score_count": 30,
    }
    page = {
        "pool": {"universe_id": "csi300"},
        "meta": {
            "provider_source": "qlib",
            "alpha_scope": "general",
            "research_only": True,
            "status": "available",
            "requested_trade_date": DAY,
            "effective_asof_date": DAY,
            "is_degraded": False,
            "latest_available_qlib_result": True,
            "freshness_status": "fresh",
        },
        "contract": {"must_not_use_for_decision": True},
        "top_n": 10,
        "count": 10,
        "items": [
            {
                "code": f"{rank:06d}",
                "rank": rank,
                "asof_date": DAY,
                "alpha_score": 0.177,
                "buy_reason_summary": f"来源 qlib，评分日 {DAY}，通用研究池；Alpha 排名第 {rank}",
            }
            for rank in range(1, 11)
        ],
    }
    return {
        "ops": {
            "active_model": {"artifact_hash": "model"},
            "recent_tasks": tasks,
            "recent_caches": [cache],
        },
        "qlib": {"local_data_status": {"latest_trade_date": DAY, "local_data_error": None}},
        "page": page,
    }


@pytest.mark.parametrize(
    ("path", "value", "stage"),
    [
        ("ops.recent_tasks.1.result.outcome", "blocked", "daily"),
        ("ops.recent_tasks.1.result.refresh_result.feature_series_written", 0, "refresh"),
        ("ops.recent_tasks.1.result.refresh_result.stock_count", 298, "refresh"),
        ("ops.recent_tasks.1.result.refresh_result.effective_target_date", OLD, "refresh"),
        ("qlib.local_data_status.latest_trade_date", OLD, "qlib"),
        ("ops.recent_tasks.0.result.qlib_data_latest_date", OLD, "prediction"),
        ("ops.recent_tasks.0.result.effective_trade_date", OLD, "prediction"),
        ("ops.recent_tasks.0.result.outcome", "partial", "prediction"),
        ("ops.recent_tasks.0.result.outcome", "noop", "prediction"),
        ("ops.recent_tasks.0.result.fallback_mode", "forward_fill_latest_qlib_cache", "prediction"),
        ("ops.recent_tasks.0.result.stored", 0, "prediction"),
        ("ops.recent_tasks.0.result.stored", True, "prediction"),
        ("ops.recent_tasks.0.result.scope_hash", "private", "prediction"),
        ("ops.recent_tasks.0.result.model_artifact_hash", "previous", "prediction"),
        ("ops.recent_caches.0.asof_date", OLD, "cache"),
        ("ops.recent_caches.0.status", "degraded", "cache"),
        ("ops.recent_caches.0.score_count", 1, "cache"),
        ("page.meta.effective_asof_date", OLD, "page"),
        ("page.meta.freshness_status", "forward_filled_cache", "page"),
        ("page.meta.provider_source", "simple", "page"),
        ("page.contract.must_not_use_for_decision", False, "page"),
        ("page.items.9.asof_date", OLD, "items"),
        ("page.items.9.code", "000001", "items"),
        ("page.items.9.alpha_score", None, "items"),
        ("page.items.0.buy_reason_summary", f"来源 qlib，评分日 {OLD}；Alpha 排名第 1", "items"),
        ("page.items.0.buy_reason_summary", f"评分日 {OLD}，更新于 {DAY}", "items"),
    ],
)
def test_failed_business_stage(
    reports: dict[str, Any], path: str, value: object, stage: str
) -> None:
    """A single stale row or a nominally successful zero-write must fail the run."""
    *keys, field = path.split(".")
    target = reports
    for key in keys:
        target = target[int(key)] if isinstance(target, list) else target[key]
    target[field] = value
    with pytest.raises(UpdateFailed, match=stage):
        check_close(DAY, "beat-run", **reports)


def test_unrelated_prediction_is_not_evidence(reports: dict[str, Any]) -> None:
    """A manual success cannot substitute for the child queued by Beat."""
    reports["ops"]["recent_tasks"][0]["task_id"] = "other"
    with pytest.raises(EvidenceMissing, match="prediction"):
        check_close(DAY, "beat-run", **reports)


def test_account_cache_cannot_confirm_the_general_pool(reports: dict[str, Any]) -> None:
    """Same-model account scores are not the output of the general inference job."""
    reports["ops"]["recent_caches"][0]["scope_hash"] = "private"
    with pytest.raises(EvidenceMissing, match="cache.identity"):
        check_close(DAY, "beat-run", **reports)


def test_closed_session_is_independent_of_payload(reports: dict[str, Any]) -> None:
    """All three API snapshots can agree and still be one trading session behind."""
    with pytest.raises(UpdateFailed, match="daily"):
        check_close("2026-12-28", "beat-run", **reports)


def test_snapshot_command(tmp_path: Path, reports: dict[str, Any]) -> None:
    """Accept a cache update, reject a stale response and distinguish missing evidence."""
    args = [DAY, "beat-run"]
    for key in ("ops", "qlib", "page"):
        path = tmp_path / f"{key}.json"
        path.write_text(json.dumps({"success": True, "data": reports[key]}), encoding="utf-8")
        args.append(str(path))
    assert main(args) == 0
    assert main(["2026-12-28", *args[1:]]) == 1
    assert main([DAY, "other-run", *args[2:]]) == 2
    (tmp_path / "page.json").write_text("<html>login</html>", encoding="utf-8")
    assert main(args) == 2
