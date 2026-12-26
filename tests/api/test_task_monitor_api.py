from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.task_monitor.domain.entities import (
    CeleryHealthStatus,
    TaskExecutionRecord,
    TaskPriority,
    TaskStatus,
)
from apps.task_monitor.infrastructure.models import TaskExecutionModel


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def auth_user(db):
    return get_user_model().objects.create_user(
        username="task_monitor_user",
        password="testpass123",
        email="task-monitor@example.com",
    )


@pytest.fixture
def staff_user(db):
    return get_user_model().objects.create_user(
        username="task_monitor_staff",
        password="testpass123",
        email="task-monitor-staff@example.com",
        is_staff=True,
    )


@pytest.fixture
def authenticated_client(api_client, auth_user):
    api_client.force_authenticate(user=auth_user)
    return api_client


@pytest.fixture
def staff_client(api_client, staff_user):
    api_client.force_authenticate(user=staff_user)
    return api_client


def _readiness_monitor_payload():
    return {
        "status": "in_progress",
        "daily_state": {
            "code": "latest_closed_day_accepted",
            "severity": "ok",
            "title": "最新收盘日已验收",
            "message": "当前最新已收盘交易日已有有效证据，等待下一交易日收盘。",
        },
        "monitor_gate": {
            "ok": True,
            "state": "wait_for_post_close",
            "reason": "target_date_not_closed",
            "next_action": "wait_for_post_close",
            "next_check_after": "2026-07-06T16:10:00+08:00",
            "command": None,
        },
        "window": {
            "accepted": False,
            "accepted_days": 4,
            "required_days": 20,
            "remaining_days": 16,
            "latest_target_date": "2026-07-03",
            "next_required_date": "2026-07-06",
            "next_required_reason": "next_trading_day",
            "projected_completion_date": "2026-07-27",
            "projected_scheduler_completion_date": "2026-07-28",
        },
        "today": {
            "status_date": "2026-07-04",
            "latest_closed_date": "2026-07-03",
            "expected_latest_date": "2026-07-03",
            "latest_evidence_status": "ok",
            "latest_evidence_target_date": "2026-07-03",
            "latest_target_date": "2026-07-03",
        },
        "schedule": {
            "due_status": "pending",
            "scheduled_for": "2026-07-06T16:10:00+08:00",
            "grace_deadline": "2026-07-06T16:40:00+08:00",
            "next_check_after": "2026-07-06T16:10:00+08:00",
        },
        "next_action": {
            "action": "wait_for_post_close",
            "reason": "target_date_not_closed",
            "target_date": "2026-07-06",
            "command": None,
        },
        "scheduler_runtime": {
            "required": False,
            "status": "not_checked",
            "worker_process_count": None,
            "beat_process_count": None,
            "responsive_worker_count": None,
            "missing_queues": [],
            "missing_registered_tasks": [],
        },
        "decision_data": {
            "status": "blocked",
            "readiness_status": "blocked",
            "must_not_use_for_decision": True,
            "blocked_reasons": ["quote stale"],
        },
        "data_coverage": {
            "status": "ok",
            "universe": "active_stock",
            "asset_count": 304,
            "universe_quality": {
                "status": "ok",
                "minimum_active_a_share_count": 4000,
                "minimum_star_market_count": 200,
                "minimum_bse_count": 50,
                "exchange_counts": {"SSE": 2200, "SZSE": 3000, "BSE": 200},
                "board_counts": {
                    "star_market": 580,
                    "chinext": 1400,
                    "bse": 200,
                    "sh_main": 1600,
                    "sz_main": 1700,
                },
                "issues": [],
            },
            "domains": {
                "price": {
                    "covered_count": 304,
                    "missing_count": 0,
                    "latest_date": "2026-07-03",
                    "status": "ok",
                },
                "valuation": {
                    "covered_count": 304,
                    "missing_count": 0,
                    "latest_date": "2026-07-03",
                    "status": "ok",
                },
                "financial": {
                    "covered_count": 304,
                    "missing_count": 0,
                    "latest_date": "2026-03-31",
                    "status": "ok",
                },
            },
        },
        "operator_surfaces": {
            "status": "ok",
            "ai_capability": {
                "status": "ok",
                "catalog": {"total": 510, "enabled": 480, "disabled": 30},
                "mcp_tools": {
                    "total": 365,
                    "routing_enabled": 340,
                    "terminal_enabled": 330,
                    "chat_enabled": 320,
                    "agent_enabled": 340,
                    "requires_confirmation": 45,
                    "latest_sync_at": "2026-07-04T08:00:00+00:00",
                    "status": "ok",
                },
                "terminal_capabilities": {
                    "total": 18,
                    "routing_enabled": 17,
                    "terminal_enabled": 18,
                    "chat_enabled": 18,
                    "agent_enabled": 18,
                    "requires_confirmation": 2,
                    "latest_sync_at": "2026-07-04T08:00:00+00:00",
                    "status": "ok",
                },
            },
            "terminal": {
                "status": "ok",
                "terminal_commands": {
                    "active": 18,
                    "terminal_enabled": 18,
                    "requires_mcp": 6,
                    "api_type": 14,
                    "prompt_type": 4,
                    "status": "ok",
                },
                "tui_metadata": {
                    "status": "ok",
                    "version": "2026.07",
                    "schema_version": "tui-metadata.v3",
                    "modules": 12,
                    "screens": 38,
                    "actions": 180,
                    "default_screen": "command-center.overview",
                    "coverage_summary": {},
                },
            },
        },
        "blocking_issues": [],
        "accepted_dates": [
            "2026-06-30",
            "2026-07-01",
            "2026-07-02",
            "2026-07-03",
        ],
    }


@pytest.mark.django_db
def test_get_task_status_returns_serialized_task(staff_client):
    now = timezone.now()
    TaskExecutionModel.objects.create(
        task_id="task-123",
        task_name="demo.task",
        status="success",
        args=["a"],
        kwargs={"k": "v"},
        started_at=now - timedelta(seconds=5),
        finished_at=now,
        runtime_seconds=5.0,
        result="OK",
        retries=1,
        priority="high",
        queue="default",
        worker="worker@node",
    )

    response = staff_client.get("/api/system/status/task-123/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    payload = response.json()
    assert payload["task_id"] == "task-123"
    assert payload["task_name"] == "demo.task"
    assert payload["status"] == "success"
    assert payload["is_success"] is True
    assert payload["is_failure"] is False


@pytest.mark.django_db
def test_task_attempt_context_is_independent_of_requested_row_and_page(staff_client):
    """A historical row or a page of pending work cannot replace the latest completion."""
    now = timezone.now()
    name = "diagnostics.attempt_context"
    TaskExecutionModel.objects.create(
        task_id="latest-finish", task_name=name, status="success", finished_at=now
    )
    TaskExecutionModel.objects.create(
        task_id="older-finish",
        task_name=name,
        status="failure",
        finished_at=now - timedelta(minutes=2),
    )
    TaskExecutionModel.objects.bulk_create(
        [
            TaskExecutionModel(task_id=f"pending-{i}", task_name=name, status="pending")
            for i in range(101)
        ]
    )
    TaskExecutionModel.objects.create(
        task_id="active-attempt", task_name=name, status="started", started_at=timezone.now()
    )
    detail = staff_client.get("/api/system/status/older-finish/")
    page = staff_client.get(
        "/api/system/list/", {"task_name": name, "status": "pending", "limit": 2}
    )
    assert detail.status_code == page.status_code == 200
    assert detail.json()["task_id"] == "older-finish"
    assert len(page.json()["items"]) == 2
    for record in [detail.json(), *page.json()["items"]]:
        assert record["current_attempt"]["task_id"] == "active-attempt"
        assert record["last_completed"]["task_id"] == "latest-finish"


@pytest.mark.django_db
def test_blocked_task_reads_keep_technical_success_and_do_not_write(client, staff_user, auth_user):
    """Exercise persisted status, list and denied diagnostics without starting a worker."""
    task = TaskExecutionModel.objects.create(
        task_id="blocked-attempt",
        task_name="diagnostics.blocked",
        status="success",
        finished_at=timezone.now(),
        kwargs={"account_id": "private-account"},
        result='{"outcome":"blocked","blocked_reason":"decision_runtime_blocked","stored":0}',
        traceback="private-trace",
    )
    detail = f"/api/system/status/{task.task_id}/"
    listing = "/api/system/list/"
    for user in (staff_user, auth_user):
        client.force_login(user)
        with CaptureQueriesContext(connection) as queries:
            for _ in range(2):
                for path in (detail, listing):
                    params = {"task_name": task.task_name} if path == listing else {}
                    if not user.is_staff:
                        params["diagnostics"] = "true"
                    response = client.get(path, params)
                    assert response["Content-Type"].startswith("application/json")
                    assert b"private-account" not in response.content
                    assert b"private-trace" not in response.content
                    if not user.is_staff:
                        assert response.status_code == 403
                        assert task.task_id.encode() not in response.content
                        continue
                    assert response.status_code == 200
                    body = response.json()
                    row = body if path == detail else body["items"][0]
                    for record in (row, row["last_completed"]):
                        assert record["task_id"] == task.task_id
                        assert record["status"] == "success"
                        assert record["outcome"] == "blocked"
                        assert record["blocked_reason"] == "decision_runtime_blocked"
                        assert record["stored"] == 0
                        assert record["requested"] is None
        assert all(
            query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
            for query in queries
        )


@pytest.mark.django_db
def test_task_status_projects_business_result_and_gates_raw_diagnostics(staff_client):
    """Business evidence is public while exception text requires diagnostics access."""

    now = timezone.now()
    TaskExecutionModel.objects.create(
        task_id="partial-publication",
        task_name="data_center.refresh_full_market_publications",
        status="failure",
        args=[],
        kwargs={},
        started_at=now - timedelta(seconds=5),
        finished_at=now,
        runtime_seconds=5.0,
        result=(
            '{"outcome":"partial","phase":"publication",'
            '"requested":57,"succeeded":56,"failed":1,"stored":11114,'
            '"count_unit":"sync_operation","stored_count_unit":"fact_row",'
            '"target_trade_date":"2026-09-24","errors":["ValueError"]}'
        ),
        exception="internal secret details",
        traceback="traceback secret details",
        retries=1,
        priority="normal",
    )

    public_response = staff_client.get("/api/system/status/partial-publication/")
    public_payload = public_response.json()
    assert public_response.status_code == 200
    assert public_payload["outcome"] == "partial"
    assert public_payload["phase"] == "publication"
    assert public_payload["count_unit"] == "sync_operation"
    assert public_payload["requested"] == 57
    assert public_payload["stored"] == 11114
    assert public_payload["stored_count_unit"] == "fact_row"
    assert public_payload["target_trade_date"] == "2026-09-24"
    assert public_payload["stable_error_code"] == "ValueError"
    assert "exception" not in public_payload
    assert "traceback" not in public_payload

    diagnostic_response = staff_client.get(
        "/api/system/status/partial-publication/?diagnostics=true"
    )
    diagnostic_payload = diagnostic_response.json()
    assert diagnostic_response.status_code == 200
    assert diagnostic_payload["exception"] == "internal secret details"
    assert diagnostic_payload["traceback"] == "traceback secret details"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path",
    [
        "/api/system/status/task-123/",
        "/api/system/status/task-123/?diagnostics=true",
        "/api/system/list/",
        "/api/system/list/?diagnostics=true",
        "/api/system/statistics/?task_name=demo.task",
        "/api/system/celery/health/",
        "/api/system/dashboard/",
    ],
)
def test_task_monitor_operational_apis_require_staff(authenticated_client, path):
    response = authenticated_client.get(path)

    assert response.status_code == 403
    assert response["Content-Type"].startswith("application/json")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=not-a-number",
        "failures_only=unknown",
        "status=not-a-task-status",
    ],
)
def test_task_list_rejects_invalid_filters(staff_client, query):
    response = staff_client.get(f"/api/system/list/?{query}")

    assert response.status_code == 400
    assert response["Content-Type"].startswith("application/json")
    assert response.json()["code"] == "INVALID_PARAMETER"


@pytest.mark.django_db
@pytest.mark.parametrize("days", ["0", "-1", "not-a-number"])
def test_task_statistics_rejects_invalid_days(staff_client, days):
    response = staff_client.get(f"/api/system/statistics/?task_name=demo.task&days={days}")

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_PARAMETER"


@pytest.mark.django_db
def test_get_task_statistics_requires_task_name(staff_client):
    response = staff_client.get("/api/system/statistics/")

    assert response.status_code == 400
    assert response.json() == {
        "error": "task_name is required",
        "code": "MISSING_PARAMETER",
    }


@pytest.mark.django_db
def test_get_task_statistics_returns_summary(staff_client):
    now = timezone.now()
    TaskExecutionModel.objects.create(
        task_id="success-1",
        task_name="stats.task",
        status="success",
        args=[],
        kwargs={},
        started_at=now - timedelta(seconds=12),
        finished_at=now - timedelta(seconds=2),
        runtime_seconds=10.0,
        result="OK",
        retries=0,
        priority="normal",
    )
    TaskExecutionModel.objects.create(
        task_id="failure-1",
        task_name="stats.task",
        status="failure",
        args=[],
        kwargs={},
        started_at=now - timedelta(seconds=30),
        finished_at=now - timedelta(seconds=20),
        runtime_seconds=10.0,
        exception="boom",
        retries=1,
        priority="normal",
    )

    response = staff_client.get("/api/system/statistics/?task_name=stats.task&days=7")

    assert response.status_code == 200
    payload = response.json()
    assert payload["task_name"] == "stats.task"
    assert payload["total_executions"] == 2
    assert payload["successful_executions"] == 1
    assert payload["failed_executions"] == 1
    assert payload["average_runtime"] == 10.0
    assert payload["success_rate"] == 0.5
    assert payload["last_execution_status"] in {"success", "failure"}


@pytest.mark.django_db
def test_health_check_returns_service_unavailable_payload_on_exception(staff_client):
    with patch(
        "apps.task_monitor.interface.views.CheckCeleryHealthUseCase.execute",
        side_effect=RuntimeError("broker offline"),
    ):
        response = staff_client.get("/api/system/celery/health/")

    assert response.status_code == 503
    payload = response.json()
    assert payload["is_healthy"] is False
    assert payload["broker_reachable"] is False
    assert payload["backend_reachable"] is False
    assert payload["active_workers"] == []
    assert payload["error"] == "health_check_failed"


@pytest.mark.django_db
def test_task_status_internal_error_does_not_leak_details(staff_client):
    with patch(
        "apps.task_monitor.interface.views.GetTaskStatusUseCase.execute",
        side_effect=RuntimeError("postgresql://secret@internal-db"),
    ):
        response = staff_client.get("/api/system/status/task-123/")

    assert response.status_code == 500
    assert response.json() == {
        "error": "Task monitor operation failed",
        "code": "INTERNAL_ERROR",
    }
    assert "secret@internal-db" not in response.content.decode("utf-8")


@pytest.mark.django_db
def test_dashboard_aggregates_recent_failures_and_health(staff_client):
    now = timezone.now()
    failures = SimpleNamespace(
        total=1,
        items=[
            TaskExecutionRecord(
                task_id="failed-1",
                task_name="demo.task",
                status=TaskStatus.FAILURE,
                args=(),
                kwargs={},
                started_at=now - timedelta(seconds=4),
                finished_at=now,
                result=None,
                exception="boom",
                traceback=None,
                runtime_seconds=4.0,
                retries=2,
                priority=TaskPriority.HIGH,
                queue="critical",
                worker="worker@node",
            )
        ],
    )
    health = CeleryHealthStatus(
        is_healthy=True,
        broker_reachable=True,
        backend_reachable=True,
        active_workers=["worker@node"],
        active_tasks_count=2,
        pending_tasks_count=1,
        scheduled_tasks_count=0,
        last_check=now,
    )

    with (
        patch(
            "apps.task_monitor.interface.views.ListTasksUseCase.execute",
            return_value=failures,
        ) as mock_list,
        patch(
            "apps.task_monitor.interface.views.CheckCeleryHealthUseCase.execute",
            return_value=health,
        ) as mock_health,
    ):
        response = staff_client.get("/api/system/dashboard/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["recent_failures"]["count"] == 1
    assert payload["celery_health"]["is_healthy"] is True
    assert payload["celery_health"]["active_workers_count"] == 1
    assert payload["celery_health"]["active_tasks_count"] == 2
    mock_list.assert_called_once_with(failures_only=True, limit=10)
    mock_health.assert_called_once()


@pytest.mark.django_db
def test_scheduler_console_page_renders_periodic_tasks(client, staff_user):
    from django_celery_beat.models import CrontabSchedule, PeriodicTask

    client.force_login(staff_user)
    crontab = CrontabSchedule.objects.create(
        minute="45",
        hour="22",
        day_of_week="*",
        day_of_month="*",
        month_of_year="*",
        timezone="Asia/Shanghai",
    )
    PeriodicTask.objects.create(
        name="decision-workspace-nightly-snapshot-refresh",
        task="apps.decision_rhythm.application.tasks.refresh_decision_workspace_snapshots",
        enabled=True,
        crontab=crontab,
        kwargs="{}",
        description="Nightly workspace refresh",
    )

    response = client.get("/ops/task-monitor/")

    assert response.status_code == 200
    content = response.content.decode("utf-8")
    assert "计划任务中心" in content
    assert "正在读取验收状态" in content
    assert "readiness-monitor.json" in content
    assert "decision-workspace-nightly-snapshot-refresh" in content
    assert "PeriodicTask 目录" in content
    assert "Celery 运行态" in content
    assert "最近数据库备份" in content
    assert "最近清理数量" in content
    assert "数据库大小" in content
    assert "下次维护" in content
    assert "收市后 Readiness 时间" in content
    assert 'name="quote_pre_refresh_time"' in content
    assert 'name="weekly_auto_advisor_time"' in content


@pytest.mark.django_db
def test_readiness_monitor_page_renders_lightweight_panel(client, staff_user):
    client.force_login(staff_user)

    response = client.get("/ops/task-monitor/readiness/")

    assert response.status_code == 200
    content = response.content.decode("utf-8")
    assert "验收监视器" in content
    assert "正在读取验收状态" in content
    assert "readiness-monitor.json" in content
    assert "20 个交易日验收窗口" in content
    assert "生产数据覆盖" in content
    assert "全市场口径" in content
    assert "操作入口覆盖" in content
    assert "MCP 工具" in content
    assert "TUI 元数据" in content
    assert "PeriodicTask 目录" not in content
    assert "Celery 运行态" not in content
    assert 'name="quote_pre_refresh_time"' in content
    assert 'name="weekly_auto_advisor_time"' in content


@pytest.mark.django_db
def test_readiness_monitor_page_requires_staff(client, auth_user):
    client.force_login(auth_user)

    response = client.get("/ops/task-monitor/readiness/")

    assert response.status_code == 403


@pytest.mark.django_db
def test_readiness_monitor_page_configure_schedule_action(client, staff_user):
    client.force_login(staff_user)

    with patch(
        "apps.task_monitor.interface.page_views.configure_readiness_schedule",
        return_value={
            "executed_commands": [
                "setup_decision_quote_refresh",
                "setup_personal_readiness_daily",
                "setup_auto_advisor_weekly_report",
            ],
            "output_lines": [],
            "quote_pre_refresh_time": "15:35",
            "daily_evidence_time": "16:10",
            "weekly_auto_advisor_time": "17:30",
        },
    ) as mock_configure:
        response = client.post(
            "/ops/task-monitor/readiness/",
            data={
                "action": "configure_readiness_schedule",
                "quote_pre_refresh_time": "15:35",
                "daily_evidence_time": "16:10",
                "weekly_auto_advisor_time": "17:30",
            },
            follow=False,
        )

    assert response.status_code == 302
    assert response["Location"].endswith("/ops/task-monitor/readiness/")
    mock_configure.assert_called_once_with(
        quote_pre_refresh_time="15:35",
        daily_evidence_time="16:10",
        weekly_auto_advisor_time="17:30",
    )


@pytest.mark.django_db
def test_scheduler_console_bootstrap_action_calls_initializer(client, staff_user):
    client.force_login(staff_user)

    with patch(
        "apps.task_monitor.interface.page_views.bootstrap_scheduler_defaults",
        return_value={"executed_commands": ["init_scheduler_defaults"], "output_lines": []},
    ) as mock_bootstrap:
        response = client.post(
            "/ops/task-monitor/",
            data={"action": "bootstrap_defaults"},
            follow=False,
        )

    assert response.status_code == 302
    assert response["Location"].endswith("/ops/task-monitor/")
    mock_bootstrap.assert_called_once_with()


@pytest.mark.django_db
def test_scheduler_console_configure_readiness_schedule_action(client, staff_user):
    client.force_login(staff_user)

    with patch(
        "apps.task_monitor.interface.page_views.configure_readiness_schedule",
        return_value={
            "executed_commands": [
                "setup_decision_quote_refresh",
                "setup_personal_readiness_daily",
                "setup_auto_advisor_weekly_report",
            ],
            "output_lines": [],
            "quote_pre_refresh_time": "15:35",
            "daily_evidence_time": "16:10",
            "weekly_auto_advisor_time": "17:30",
        },
    ) as mock_configure:
        response = client.post(
            "/ops/task-monitor/",
            data={
                "action": "configure_readiness_schedule",
                "quote_pre_refresh_time": "15:35",
                "daily_evidence_time": "16:10",
                "weekly_auto_advisor_time": "17:30",
            },
            follow=False,
        )

    assert response.status_code == 302
    assert response["Location"].endswith("/ops/task-monitor/")
    mock_configure.assert_called_once_with(
        quote_pre_refresh_time="15:35",
        daily_evidence_time="16:10",
        weekly_auto_advisor_time="17:30",
    )


@pytest.mark.django_db
def test_readiness_monitor_json_requires_staff(client, auth_user):
    client.force_login(auth_user)

    response = client.get("/ops/task-monitor/readiness-monitor.json")

    assert response.status_code == 403


@pytest.mark.django_db
def test_readiness_monitor_json_returns_daily_gate(client, staff_user):
    client.force_login(staff_user)

    with patch(
        "apps.task_monitor.interface.page_views.get_readiness_monitor_context",
        return_value=_readiness_monitor_payload(),
    ) as mock_context:
        response = client.get("/ops/task-monitor/readiness-monitor.json?strict_runtime=1")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    payload = response.json()
    assert payload["daily_state"]["code"] == "latest_closed_day_accepted"
    assert payload["monitor_gate"]["ok"] is True
    assert payload["window"]["accepted_days"] == 4
    assert payload["window"]["remaining_days"] == 16
    assert payload["data_coverage"]["domains"]["price"]["covered_count"] == 304
    assert payload["data_coverage"]["universe_quality"]["board_counts"]["bse"] == 200
    assert payload["operator_surfaces"]["ai_capability"]["mcp_tools"]["total"] == 365
    assert payload["operator_surfaces"]["terminal"]["tui_metadata"]["screens"] == 38
    mock_context.assert_called_once_with(strict_runtime=True)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/system/scheduler/console/"),
        ("post", "/api/system/scheduler/bootstrap/"),
        ("get", "/api/system/readiness/monitor/"),
        ("get", "/api/system/readiness/schedule/"),
        ("patch", "/api/system/readiness/schedule/"),
    ],
)
def test_task_monitor_governance_api_requires_staff(
    authenticated_client,
    method,
    path,
):
    response = getattr(authenticated_client, method)(path, data={})

    assert response.status_code == 403


@pytest.mark.django_db
def test_scheduler_console_api_is_bounded_and_staff_only(api_client, staff_user):
    api_client.force_authenticate(user=staff_user)
    payload = {
        "summary": {"total_tasks": 1},
        "health": {"is_healthy": True},
        "periodic_tasks": [{"name": "daily-evidence", "enabled": True}],
        "recent_failures": {"total": 0, "items": []},
        "maintenance": {},
        "readiness_schedule": {"daily_evidence_time": "16:10"},
        "readiness_monitor": {"status": "loading"},
    }

    with patch(
        "apps.task_monitor.interface.views.get_scheduler_console_payload",
        return_value=payload,
    ) as mock_payload:
        response = api_client.get("/api/system/scheduler/console/?limit=200")

    assert response.status_code == 200
    assert response.json()["periodic_tasks"][0]["name"] == "daily-evidence"
    mock_payload.assert_called_once_with(limit=200)


@pytest.mark.django_db
def test_readiness_governance_api_reads_updates_and_bootstraps(
    api_client,
    staff_user,
):
    api_client.force_authenticate(user=staff_user)
    update_payload = {
        "quote_pre_refresh_time": "15:35",
        "daily_evidence_time": "16:10",
        "weekly_auto_advisor_time": "17:30",
    }

    with (
        patch(
            "apps.task_monitor.interface.views.get_readiness_monitor_context",
            return_value=_readiness_monitor_payload(),
        ) as mock_monitor,
        patch(
            "apps.task_monitor.interface.views.get_readiness_schedule_payload",
            return_value=update_payload,
        ),
        patch(
            "apps.task_monitor.interface.views.configure_readiness_schedule",
            return_value={**update_payload, "executed_commands": [], "output_lines": []},
        ) as mock_configure,
        patch(
            "apps.task_monitor.interface.views.bootstrap_scheduler_defaults",
            return_value={
                "executed_commands": ["init_scheduler_defaults"],
                "output_lines": [],
            },
        ) as mock_bootstrap,
    ):
        monitor = api_client.get("/api/system/readiness/monitor/?strict_runtime=true")
        schedule = api_client.get("/api/system/readiness/schedule/")
        updated = api_client.patch(
            "/api/system/readiness/schedule/",
            data=update_payload,
            format="json",
        )
        bootstrapped = api_client.post(
            "/api/system/scheduler/bootstrap/",
            data={},
            format="json",
        )

    assert monitor.status_code == 200
    assert monitor.json()["daily_state"]["severity"] == "ok"
    assert schedule.status_code == 200
    assert schedule.json()["daily_evidence_time"] == "16:10"
    assert updated.status_code == 200
    assert updated.json()["weekly_auto_advisor_time"] == "17:30"
    assert bootstrapped.status_code == 200
    assert bootstrapped.json()["executed_commands"] == ["init_scheduler_defaults"]
    mock_monitor.assert_called_once_with(strict_runtime=True)
    mock_configure.assert_called_once_with(**update_payload)
    mock_bootstrap.assert_called_once_with()


@pytest.mark.django_db
@pytest.mark.parametrize("diagnostics", [False, True])
def test_renewal_status_and_list_do_not_turn_unconfirmed_writes_into_zero(
    staff_client, diagnostics
):
    """Protect both the selected record and the last attempt without rewriting evidence."""
    task_name = "apps.audit.application.tasks.system_audit_authority_renewal_guard_task"
    raw = str(
        {
            "outcome": "blocked",
            "success": False,
            "stage": "authority",
            "requested": 1,
            "succeeded": 0,
            "failed": 0,
            "stored": 0,
            "block_reason_code": "renewal_command_failed",
        }
    )
    record = TaskExecutionModel.objects.create(
        task_id="legacy-renewal",
        task_name=task_name,
        status="success",
        result=raw,
        finished_at=timezone.now(),
    )
    params = {"diagnostics": str(diagnostics).lower()}
    status_response = staff_client.get("/api/system/status/legacy-renewal/", params)
    listed = staff_client.get("/api/system/list/", {**params, "task_name": task_name})
    for response in (status_response, listed):
        assert response.status_code == 200
        assert response["Content-Type"].split(";")[0] == "application/json"
    for item in (status_response.json(), listed.json()["items"][0]):
        assert item["is_success"] is True
        for view in (item, item["last_completed"]):
            assert view["business_success"] is False
            assert view["outcome"] == "blocked"
            assert view["blocked_reason"] == "renewal_command_failed"
            assert view["counts_unavailable"] is True and view["stored"] is None
            assert view["requested"] == 1
    stamp = record.updated_at
    record.refresh_from_db()
    assert record.result == raw and record.updated_at == stamp
