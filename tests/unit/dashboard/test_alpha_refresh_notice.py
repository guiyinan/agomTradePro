from dataclasses import replace
from datetime import UTC, datetime

import pytest

from apps.dashboard.application.alpha_refresh_notice import build_refresh_notice
from apps.task_monitor.domain.entities import TaskExecutionRecord, TaskPriority, TaskStatus


def record(result, **kwargs):
    return TaskExecutionRecord(
        task_id="private-id",
        task_name="apps.alpha.application.tasks.qlib_predict_scores",
        status=TaskStatus.SUCCESS,
        args=("csi300", "2026-09-18"),
        kwargs=kwargs,
        started_at=datetime(2026, 9, 19, tzinfo=UTC),
        finished_at=datetime(2026, 9, 19, tzinfo=UTC),
        result=result,
        exception=None,
        traceback=None,
        runtime_seconds=1,
        retries=0,
        priority=TaskPriority.NORMAL,
        queue=None,
        worker=None,
    )


@pytest.mark.parametrize("encoding", [repr, __import__("json").dumps])
def test_business_block_even_with_celery_success_and_no_secret_leak(encoding):
    notice = build_refresh_notice(
        [
            record(
                encoding(
                    {
                        "outcome": "blocked",
                        "reason": "model_market_source_conflict",
                        "error": "token=supersecret",
                        "stored": 0,
                    }
                )
            )
        ],
        portfolio_id=None,
        universe_id="csi300",
    )
    assert notice["code"] == "model_market_source_conflict"
    assert "口径" in notice["message"]
    assert "supersecret" not in str(notice)
    assert "private-id" not in str(notice)


def test_scope_isolation_and_latest_success_clears_old_failure():
    failure = record("{'outcome': 'failed'}", scope_payload={"portfolio_id": 8})
    assert build_refresh_notice([failure], portfolio_id=9, universe_id="portfolio-9") == {}
    success = record("{'outcome': 'success', 'stored': 20}", scope_payload={"portfolio_id": 8})
    assert build_refresh_notice([success, failure], portfolio_id=8, universe_id="portfolio-8") == {}


def test_queued_parent_does_not_hide_last_failure():
    failure = replace(record(None), status=TaskStatus.TIMEOUT, exception="password=secret")
    queued = replace(
        record("{'outcome': 'success', 'stored': 0, 'task_id': 'new'}"),
        task_name="alpha.qlib_daily_inference",
    )
    notice = build_refresh_notice([queued, failure], portfolio_id=None, universe_id="csi300")
    assert notice["code"] == "inference_timeout"
    assert "secret" not in str(notice)


def test_running_attempt_is_visible_alongside_last_completed_failure():
    failed = replace(
        record(
            "{'outcome': 'partial', 'phase': 'publication', 'requested': 57, 'succeeded': 56, 'failed': 1, 'stored': 11114, 'count_unit': 'sync_operation', 'error_code': 'PUBLICATION_FAILED', 'trace_id': 'trace-failed-1'}"
        ),
        status=TaskStatus.FAILURE,
        finished_at=datetime(2026, 9, 24, 9, 48, tzinfo=UTC),
    )
    running = replace(
        record(
            "{'outcome': 'partial', 'phase': 'publication', 'count_unit': 'sync_operation', "
            "'requested': 57, 'succeeded': 56, 'failed': 0, 'stored': 0, "
            "'stored_count_unit': 'fact_row', "
            "'trace_id': 'trace-current-1', 'phase_results': "
            "[{'phase': 'publication', 'requested': 1, 'succeeded': 0, 'failed': 1}]}"
        ),
        task_id="current-task",
        status=TaskStatus.STARTED,
        started_at=datetime(2026, 9, 24, 10, 0, tzinfo=UTC),
        finished_at=None,
    )

    notice = build_refresh_notice(
        [running, failed],
        portfolio_id=None,
        universe_id="csi300",
    )

    assert notice["code"] == "inference_in_progress"
    assert notice["current_attempt"]["phase"] == "publication"
    assert notice["current_attempt"]["phase_label"] == "正式发布"
    assert notice["current_attempt"]["status_label"] == "运行中"
    assert notice["current_attempt"]["outcome_label"] == "部分完成"
    assert notice["current_attempt"]["count_unit_label"] == "同步步骤"
    assert notice["current_attempt"]["stored_count_unit_label"] == "数据记录"
    assert notice["current_attempt"]["started_at_local"] == "2026-09-24 18:00:00"
    assert notice["current_attempt"]["finished_at_local"] is None
    assert notice["current_attempt"]["requested"] == 57
    assert notice["current_attempt"]["stored"] == 0
    assert notice["current_attempt"]["trace_id"] == "trace-current-1"
    assert notice["last_completed"]["error_code"] == "PUBLICATION_FAILED"
    assert notice["last_completed"]["stable_error_code"] == "PUBLICATION_FAILED"
    assert notice["last_completed"]["started_at_local"] == "2026-09-19 08:00:00"
    assert notice["last_completed"]["finished_at_local"] == "2026-09-24 17:48:00"
    assert notice["last_completed"]["trace_id"] == "trace-failed-1"
    assert notice["last_completed"]["failed"] == 1
    assert notice["current_attempt"]["phase_results"][0]["failed"] == 1
    assert "current-task" not in str(notice)
    assert __import__("json").dumps(notice)


def test_malformed_failure_is_visible_without_raw_error():
    failure = replace(record("not JSON token=secret"), status=TaskStatus.FAILURE)
    notice = build_refresh_notice([failure], portfolio_id=None, universe_id="csi300")
    assert notice["code"] == "inference_failed"
    assert "secret" not in str(notice)


@pytest.mark.parametrize(
    "code, message",
    [
        ("model_market_local_feature_invalid", "特征文件异常"),
        ("model_market_scope_incomplete", "完整组合股票池"),
    ],
)
def test_model_data_repair_errors_are_visible(code, message):
    notice = build_refresh_notice(
        [record(repr({"outcome": "blocked", "reason": code}))],
        portfolio_id=None,
        universe_id="csi300",
    )
    assert notice["code"] == code
    assert message in notice["message"]


def test_workspace_calendar_failure_is_visible_after_alpha_cache_write() -> None:
    notice = build_refresh_notice(
        [
            record(
                repr(
                    {
                        "outcome": "partial",
                        "stored": 1,
                        "workspace_recommendations_status": "failed",
                        "workspace_recommendations_error_code": ("market_calendar_unavailable"),
                    }
                )
            )
        ],
        portfolio_id=None,
        universe_id="csi300",
    )

    assert notice["code"] == "market_calendar_unavailable"
    assert "交易日历暂不可用" in notice["message"]
    assert "未能完整完成" in notice["message"]


def test_queue_failure_visible_without_a_persisted_task(monkeypatch):
    from apps.dashboard.application import alpha_refresh_notice

    monkeypatch.setattr(
        alpha_refresh_notice,
        "list_task_executions",
        lambda *args, **kwargs: pytest.fail("queue failure must not need a task record"),
    )
    notice = alpha_refresh_notice.get_refresh_notice(
        portfolio_id=None, universe_id="csi300", request_failed=True
    )
    assert notice["code"] == "inference_queue_failed"
    assert "后台" in notice["message"]


def test_successful_market_task_skips_publication_recovery_proof(monkeypatch):
    """A current business success needs no expensive proof for an older failure."""

    from apps.dashboard.application import alpha_refresh_notice

    successful = replace(
        record("{'outcome': 'success', 'stored': 11144}"),
        task_name="data_center.refresh_full_market_publications",
    )
    monkeypatch.setattr(
        alpha_refresh_notice,
        "list_task_executions",
        lambda *args, **kwargs: [successful],
    )

    notice = alpha_refresh_notice.get_refresh_notice(
        portfolio_id=None,
        universe_id="csi300",
    )

    assert notice == {}


def _alpha_ranking_model(items, meta):
    from apps.terminal.application.tui_workbench import TuiWorkbenchService
    from apps.terminal.infrastructure.tui_metadata_runtime_injection_dashboard_alpha import (
        RUNTIME_DASHBOARD_ALPHA_ACTIONS,
    )

    service = TuiWorkbenchService.__new__(TuiWorkbenchService)
    service._resolve_asset_names = lambda codes: {}
    action = next(
        item for item in RUNTIME_DASHBOARD_ALPHA_ACTIONS if item["key"] == "dashboard.alpha-ranking"
    )
    return service._to_view_model(
        action=action,
        status_code=200,
        payload={"items": items, "count": len(items), "meta": meta},
    )


@pytest.mark.parametrize("items", [[], [{"code": "000001.SZ", "alpha_score": 1}]])
def test_tui_notice_survives_empty_and_cached_results(items):
    result = _alpha_ranking_model(
        items,
        {
            "effective_asof_date": "2026-09-04",
            "requested_trade_date": "2026-09-18",
            "refresh_notice": {
                "message": "行情口径不一致",
                "attempted_at": "2026-09-19T01:00:00Z",
            },
        },
    )
    assert "2026-09-04" in result["business_summary"]
    assert result["blocking_reason"] == "行情口径不一致"
    assert len(result["rows"]) == len(items)


@pytest.mark.parametrize(
    ("mode", "label"), [("strict_valuation", "严格估值覆盖池"), ("price_covered", "价格覆盖池")]
)
@pytest.mark.parametrize("with_notice", [False, True])
def test_empty_account_pool_explains_scope_and_preserves_observations(
    monkeypatch, mode, label, with_notice
):
    from datetime import date
    from types import SimpleNamespace

    from apps.alpha.application.pool_resolver import PortfolioAlphaPoolResolver
    from apps.dashboard.application import alpha_homepage_runtime

    day = date(2026, 9, 18)
    repo = SimpleNamespace(
        resolve_portfolio=lambda **kwargs: SimpleNamespace(id=8, name="组合"),
        resolve_market=lambda **kwargs: "CN",
        resolve_pool_mode=lambda **kwargs: mode,
        resolve_instrument_codes=lambda **kwargs: [],
    )
    pool = PortfolioAlphaPoolResolver(repository=repo).resolve(
        user_id=7, portfolio_id=8, trade_date=day
    )
    notice = (
        {
            "title": "行情存在过期数据",
            "message": "估值观测于 2026-09-04 15:00:00，已过期。",
            "last_completed": {"finished_at_local": "2026-09-19 10:00:00"},
        }
        if with_notice
        else {}
    )
    monkeypatch.setattr(alpha_homepage_runtime, "get_refresh_notice", lambda **kwargs: notice)
    query = alpha_homepage_runtime.AlphaRuntimeMixin()
    result = query._fetch_alpha_result(user=object(), scope=pool.scope, trade_date=day, top_n=10)
    query._attach_scope_resolution_metadata(result=result, resolved_pool=pool)
    meta = query._build_meta(alpha_result=result, scope=pool.scope, resolved_pool=pool)
    assert meta["requested_trade_date"] == day.isoformat()
    assert meta["effective_asof_date"] is None
    assert meta["must_not_use_for_decision"] is True

    model = _alpha_ranking_model([], meta)
    summary = model["business_summary"]
    assert f"{label} 0 只" in summary
    assert "目标交易日 2026-09-18" in summary
    assert "未产生评分" in summary and "评分日" not in summary
    assert "未扩大" in model["blocking_reason"]
    assert ("2026-09-19 10:00:00" in summary) == with_notice
    assert ("2026-09-04 15:00:00" in model["blocking_reason"]) == with_notice
    assert model["rows"] == []


@pytest.mark.parametrize("status", ["error", "unavailable"])
def test_zero_visible_rows_do_not_imply_an_empty_pool(status):
    model = _alpha_ranking_model(
        [],
        {
            "alpha_scope": "portfolio",
            "status": status,
            "effective_pool_size": 3 if status == "unavailable" else None,
            "scope_fallback": False,
            "readiness_status": "blocked_no_verified_result",
            "effective_asof_date": "2026-09-04",
            "refresh_notice": {"message": "数据未更新。"},
        },
    )
    assert "评分日 2026-09-04" in model["business_summary"]
    assert "0 只" not in model["business_summary"]
    assert "未产生评分" not in model["business_summary"]
    assert "目标交易日 2026-09-04" not in model["business_summary"]


def test_classic_notice_renders_even_without_candidates():
    from django.template.loader import render_to_string

    failed = replace(
        record(
            "{'outcome': 'partial', 'phase': 'publication', 'requested': 2, "
            "'succeeded': 1, 'failed': 1, 'stored': 0, 'error_code': "
            "'PUBLICATION_FAILED', 'trace_id': 'trace-ui-1', 'error': 'password=private'}"
        ),
        status=TaskStatus.FAILURE,
        finished_at=datetime(2026, 9, 24, 9, 48, tzinfo=UTC),
    )
    running = replace(
        record(
            "{'phase': 'publication', 'requested': 0, 'succeeded': 0, "
            "'failed': 0, 'stored': 0, 'count_unit': 'sync_operation'}"
        ),
        status=TaskStatus.STARTED,
        started_at=datetime(2026, 9, 24, 10, 0, tzinfo=UTC),
        finished_at=None,
    )
    notice = build_refresh_notice([running, failed], portfolio_id=None, universe_id="csi300")
    html = render_to_string(
        "dashboard/partials/alpha_stocks_table.html",
        {
            "alpha_scope": "general",
            "alpha_meta": {
                "effective_asof_date": "2026-09-04",
                "requested_trade_date": "2026-09-18",
                "refresh_notice": notice,
            },
        },
    )
    assert 'role="alert"' in html
    assert "本次运行：运行中" in html
    assert "最近完成：部分完成" in html
    assert "2026-09-24 18:00:00" in html
    assert "2026-09-24 17:48:00" in html
    assert "Asia/Shanghai" in html
    assert "请求 0；成功 0；失败 0；已存储 0" in html
    assert "统计口径 同步步骤" in html
    assert "sync_operation" not in html
    assert "稳定错误码 PUBLICATION_FAILED" in html
    assert "追踪编号 trace-ui-1" in html
    assert "private" not in html
    assert "2026-09-04" in html


@pytest.mark.parametrize("portfolio_id", [None, 8])
def test_prediction_success_does_not_hide_independent_market_block(portfolio_id):
    success = record(
        "{'outcome': 'success', 'stored': 30}",
        **({"scope_payload": {"portfolio_id": portfolio_id}} if portfolio_id else {}),
    )
    blocked = replace(
        record("{'outcome': 'blocked', 'blocked_reason': 'system_audit_runtime_disabled'}"),
        task_name="data_center.refresh_full_market_publications",
    )
    notice = build_refresh_notice(
        [success, blocked], portfolio_id=portfolio_id, universe_id="csi300"
    )
    assert notice["code"] == "system_audit_unavailable"
    assert "服务身份" in notice["message"]
    repaired = replace(blocked, result="{'outcome': 'success', 'published_members': 16695}")
    assert (
        build_refresh_notice(
            [success, repaired, blocked], portfolio_id=portfolio_id, universe_id="csi300"
        )
        == {}
    )


def test_market_publication_validation_failure_has_specific_safe_message() -> None:
    failed = replace(
        record(
            "{'outcome': 'partial', "
            "'blocked_reason': 'MARKET_PUBLICATION_VALIDATION_FAILED', "
            "'error': 'token=secret'}"
        ),
        task_name="data_center.refresh_full_market_publications",
    )

    notice = build_refresh_notice([failed], portfolio_id=None, universe_id="csi300")

    assert notice["code"] == "market_publication_validation_failed"
    assert "发布证据未通过校验" in notice["message"]
    assert "secret" not in str(notice)


def test_verified_publications_newer_than_failed_task_clear_notice() -> None:
    failed = replace(
        record("{'outcome': 'failed'}"),
        task_name="data_center.refresh_full_market_publications",
        finished_at=datetime(2026, 9, 24, 9, tzinfo=UTC),
    )

    notice = build_refresh_notice(
        [failed],
        portfolio_id=None,
        universe_id="csi300",
        market_recovered_at=datetime(2026, 9, 24, 10, tzinfo=UTC),
    )

    assert notice == {}


@pytest.fixture
def market_publications(monkeypatch):
    from apps.dashboard.application import alpha_refresh_notice
    from apps.data_center.application import public

    records = [
        replace(
            record("{'outcome': 'failed', 'error_code': 'LOCK_TIMEOUT'}"),
            task_name="data_center.refresh_full_market_publications",
            finished_at=datetime(2026, 10, 5, 1, 46, tzinfo=UTC),
        )
    ]
    gates = {
        key: {
            "dataset_key": key,
            "publication_key": "current",
            "published_at": "2026-10-06T10:34:29.820133+00:00",
            "observed_at": f"2026-09-30T{time}+00:00",
            "as_of": "2026-09-30T08:15:00+00:00",
            "selected_source": source,
            "must_not_use_for_decision": True,
            "freshness_status": "stale",
            "blocked_reason": "canonical_publication_stale",
        }
        for key, time, source in (
            ("equity.quote.snapshot", "07:00:00", "tushare"),
            ("equity.price.bar", "07:00:00", "tushare"),
            ("equity.valuation.fact", "07:34:18", "tencent"),
        )
    }
    monkeypatch.setattr(alpha_refresh_notice, "list_task_executions", lambda *a, **kw: records)
    monkeypatch.setattr(public, "get_decision_publication_gate", gates.get)

    def read():
        return alpha_refresh_notice.get_refresh_notice(portfolio_id=None, universe_id="csi300")

    return gates, records, read


def test_stale_publications_replace_old_attempt_with_observations(market_publications):
    from django.template.loader import render_to_string

    _, records, read = market_publications
    records.insert(0, record("{'outcome': 'success', 'stored': 30}"))
    notice = read()
    assert notice["code"] == "market_publication_stale"
    assert notice["level"] == "warning"
    assert notice["must_not_use_for_decision"] is True
    assert not notice["last_completed"] and not notice["attempted_at"]
    html = render_to_string(
        "dashboard/partials/alpha_stocks_table.html",
        {"alpha_scope": "general", "alpha_meta": {"refresh_notice": notice}},
    )
    assert "2026-10-06 18:34:29" in html
    assert "行情快照" in html and "日线" in html and "估值" in html
    assert "Tushare" in html and "腾讯" in html
    assert "2026-09-30 15:00:00" in html and "2026-09-30 15:34:18" in html
    assert "16:15" not in html and "2026-10-05" not in html and "LOCK_TIMEOUT" not in html
    assert "过期" in html and "不能用于" in html and "重新发布" in html


@pytest.mark.parametrize("active", [True, False])
def test_mixed_stale_market_preserves_separate_alpha_state(market_publications, active):
    gates, records, read = market_publications
    gates["equity.quote.snapshot"].update(
        must_not_use_for_decision=False,
        blocked_reason="",
        freshness_status="fresh",
        observed_at="2026-10-05T17:00:00Z",
        selected_source="token=private",
    )
    alpha = record("{'outcome': 'blocked', 'reason': 'model_market_unavailable'}")
    records.insert(0, replace(alpha, status=TaskStatus.STARTED) if active else alpha)
    notice = read()
    assert notice["code"] == "market_publication_stale"
    assert "2026-10-06 01:00:00" in notice["message"]
    assert "部分" in str(notice)
    assert ("推理正在运行" if active else "行情数据源暂不可用") in notice["message"]
    assert "private" not in str(notice)


@pytest.mark.parametrize(
    "change",
    [
        None,
        {"dataset_key": "equity.quote.snapshot"},
        {"publication_key": "previous"},
        {"published_at": "2026-10-04T08:00:00Z"},
        {"published_at": "2026-10-06T10:34:29"},
        {"observed_at": None},
        {"observed_at": "invalid"},
        {"blocked_reason": "publication_member_snapshot_invalid"},
        {"must_not_use_for_decision": None},
    ],
)
def test_unverified_market_evidence_preserves_failed_attempt(market_publications, change):
    gates, _, read = market_publications
    if change is None:
        del gates["equity.price.bar"]
    else:
        gates["equity.price.bar"].update(change)
    notice = read()
    assert notice["code"] == "market_publication_failed"
    assert notice["last_completed"]["error_code"] == "LOCK_TIMEOUT"


def test_only_explicitly_fresh_publications_clear_failure(market_publications):
    gates, _, read = market_publications
    for gate in gates.values():
        gate.update(must_not_use_for_decision=False, blocked_reason="", freshness_status="fresh")
    assert read() == {}
    del gates["equity.price.bar"]["must_not_use_for_decision"]
    assert read()["code"] == "market_publication_failed"


@pytest.mark.parametrize(
    ("code", "keyword"),
    [
        ("model_market_system_audit_authority_unavailable", "审计授权"),
        ("model_market_system_audit_unavailable", "审计"),
        ("model_market_refresh_blocked", "行情更新"),
        ("model_market_session_incomplete", "交易日"),
        ("model_market_calendar_unavailable", "交易日历"),
    ],
)
def test_alpha_refresh_notice_reports_source_block_without_private_detail(code, keyword):
    notice = build_refresh_notice(
        [record(repr({"outcome": "blocked", "blocked_reason": code, "error": "private detail"}))],
        portfolio_id=None,
        universe_id="csi300",
    )
    assert notice["code"] == code
    assert keyword in notice["message"]
    assert "private detail" not in str(notice)


def test_market_warning_and_alpha_refresh_have_distinct_attempt_times():
    market = replace(
        record("{'outcome':'blocked','reason':'system_audit_unavailable'}"),
        task_name="data_center.refresh_full_market_publications",
        finished_at=datetime(2026, 10, 5, 1, 46, tzinfo=UTC),
    )
    alpha = replace(
        record("{'outcome':'blocked','reason':'model_market_unavailable'}"),
        finished_at=datetime(2026, 12, 28, 9, 54, tzinfo=UTC),
    )
    notice = build_refresh_notice([alpha, market], portfolio_id=None, universe_id="csi300")
    assert notice["code"] == "system_audit_unavailable"
    assert "全市场" in notice["title"]
    assert "Alpha" in notice["message"]
    assert "2026-12-28 17:54" in notice["message"]
    assert "行情数据源" in notice["message"]
