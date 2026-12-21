"""Task Monitor must distinguish Celery completion from business success."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from apps.task_monitor.application.tasks import task_postrun_handler
from apps.task_monitor.domain.entities import (
    TaskExecutionRecord,
    TaskPriority,
    TaskStatus,
)


def _started_record() -> TaskExecutionRecord:
    """Build an existing task record as seen by the post-run signal."""

    return TaskExecutionRecord(
        task_id="task-1",
        task_name="tests.business_task",
        status=TaskStatus.STARTED,
        args=(),
        kwargs={},
        started_at=timezone.now() - timedelta(seconds=2),
        finished_at=None,
        result=None,
        exception=None,
        traceback=None,
        runtime_seconds=None,
        retries=0,
        priority=TaskPriority.NORMAL,
        queue="celery",
        worker="worker-1",
    )


def test_postrun_records_failed_business_payload_as_failure() -> None:
    """A Celery SUCCESS state cannot overwrite an explicit business failure."""

    repository = MagicMock()
    repository.get_by_task_id.return_value = _started_record()
    use_case = MagicMock()
    task = MagicMock()
    task.name = "tests.business_task"

    with (
        patch(
            "apps.task_monitor.application.tasks.get_repository",
            return_value=repository,
        ),
        patch(
            "apps.task_monitor.application.tasks.get_use_case",
            return_value=use_case,
        ),
    ):
        task_postrun_handler(
            task_id="task-1",
            task=task,
            retval={
                "success": False,
                "outcome": "failed",
                "stage": "sync",
                "error": "all providers failed",
            },
            state="SUCCESS",
        )

    saved_record = use_case.execute.call_args.args[0]
    assert saved_record.status is TaskStatus.FAILURE
    assert saved_record.exception == "[sync] all providers failed"


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [("failed", 1), ("partial", 1), ("noop", 0), ("success", 0), ("blocked", 0), ("technical", 1)],
)
def test_audit_dispatch_alert_only_for_first_terminal_failure(monkeypatch, db, outcome, expected):
    from apps.audit.application import tasks as audit_tasks
    from apps.audit.application.system_audit_outbox_dispatcher import (
        DispatchSystemAuditOutboxResult,
        SystemAuditOutboxDispatchUnavailable,
    )
    from apps.audit.application.tasks import dispatch_system_audit_outbox_task
    from apps.task_monitor.application import tasks
    from apps.task_monitor.application.use_cases import RecordTaskExecutionUseCase
    from apps.task_monitor.infrastructure.repositories import DjangoTaskRecordRepository

    repo = DjangoTaskRecordRepository()
    channel = MagicMock()
    use_case = RecordTaskExecutionUseCase(repo, [channel])
    monkeypatch.setattr(tasks, "get_repository", lambda: repo)
    monkeypatch.setattr(tasks, "get_use_case", lambda: use_case)
    assert dispatch_system_audit_outbox_task.max_retries == 0
    item = replace(
        _started_record(), task_name=dispatch_system_audit_outbox_task.name, attempt_id="current"
    )
    task = SimpleNamespace(name=item.task_name, request={"_task_monitor_attempt_id": "current"})
    repo.save(item)
    stale = SimpleNamespace(name=item.task_name, request={"_task_monitor_attempt_id": "stale"})
    tasks.task_postrun_handler(
        task_id=item.task_id, task=stale, state="SUCCESS", retval={"outcome": "failed"}
    )
    tasks.task_failure_handler(task_id=item.task_id, exception=RuntimeError("no marker"))
    assert repo.get_by_task_id(item.task_id).status is TaskStatus.STARTED
    channel.send_alert.assert_not_called()
    payload = None
    if outcome == "technical":
        tasks.task_failure_handler(
            sender=task, task_id=item.task_id, exception=RuntimeError("private")
        )
    else:
        factory = MagicMock()
        if outcome == "blocked":
            factory.side_effect = SystemAuditOutboxDispatchUnavailable(
                "private", reason_code="authority_unavailable"
            )
        else:
            delivered = int(outcome in {"success", "partial"})
            failed = int(outcome in {"failed", "partial"})
            factory.return_value.execute.return_value = DispatchSystemAuditOutboxResult(
                requested=2, claimed=delivered + failed, delivered=delivered, failed=failed
            )
        monkeypatch.setattr(audit_tasks, "get_system_audit_outbox_dispatcher", factory)
        payload = dispatch_system_audit_outbox_task.run(limit=2, worker_id="test-worker")
        assert payload["outcome"] == outcome
    for _ in range(2):
        tasks.task_postrun_handler(
            task_id=item.task_id,
            task=task,
            state="FAILURE" if outcome == "technical" else "SUCCESS",
            retval=payload,
        )
    final = repo.get_by_task_id(item.task_id)
    assert final.status is (TaskStatus.FAILURE if expected else TaskStatus.SUCCESS)
    assert channel.send_alert.call_count == expected
    if payload:
        assert outcome in final.result
    if expected:
        assert channel.send_alert.call_args.kwargs["level"] == (
            "warning" if outcome == "partial" else "critical"
        )
        assert "private" not in str(channel.send_alert.call_args)
    tasks.task_failure_handler(sender=task, task_id=item.task_id, exception=RuntimeError("late"))
    assert repo.get_by_task_id(item.task_id) == final
    assert channel.send_alert.call_count == expected
