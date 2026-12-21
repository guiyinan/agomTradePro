"""Task Monitor evidence must survive duplicate Celery deliveries."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from apps.task_monitor.domain.entities import TaskExecutionRecord, TaskPriority, TaskStatus
from apps.task_monitor.infrastructure.models import TaskExecutionModel
from apps.task_monitor.infrastructure.repositories import DjangoTaskRecordRepository


@pytest.mark.django_db
def test_duplicate_started_record_preserves_original_start_and_live_progress() -> None:
    """A visibility redelivery cannot reset the original execution evidence."""

    original_started_at = timezone.now() - timedelta(seconds=30)
    original = TaskExecutionRecord(
        task_id="duplicate-delivery-task",
        task_name="demo.task",
        status=TaskStatus.STARTED,
        args=(),
        kwargs={},
        started_at=original_started_at,
        finished_at=None,
        result=None,
        exception=None,
        traceback=None,
        runtime_seconds=None,
        retries=0,
        priority=TaskPriority.NORMAL,
        queue="default",
        worker="worker-1",
    )
    repository = DjangoTaskRecordRepository()
    repository.save(original)
    assert repository.update_result_if_status(
        task_id=original.task_id,
        result='{"phase":"quote","succeeded":10}',
        expected_status=TaskStatus.STARTED,
    )

    duplicate = TaskExecutionRecord(
        task_id=original.task_id,
        task_name=original.task_name,
        status=TaskStatus.STARTED,
        args=(),
        kwargs={},
        started_at=timezone.now(),
        finished_at=None,
        result=None,
        exception=None,
        traceback=None,
        runtime_seconds=None,
        retries=0,
        priority=TaskPriority.NORMAL,
        queue="default",
        worker="worker-duplicate",
    )
    repository.save(duplicate)

    current = repository.get_by_task_id(original.task_id)
    assert current is not None
    assert current.started_at == original_started_at
    assert current.result == '{"phase":"quote","succeeded":10}'
    assert current.worker == "worker-1"


@pytest.mark.django_db
def test_retry_claims_new_attempt_when_retry_signal_was_not_persisted() -> None:
    """A higher Celery retry ordinal can recover from a missed RETRY signal."""

    repository = DjangoTaskRecordRepository()
    original = TaskExecutionRecord(
        task_id="retry-without-signal",
        task_name="demo.task",
        status=TaskStatus.STARTED,
        args=(),
        kwargs={},
        started_at=timezone.now() - timedelta(seconds=30),
        finished_at=None,
        result=None,
        exception=None,
        traceback=None,
        runtime_seconds=None,
        retries=0,
        priority=TaskPriority.NORMAL,
        queue="default",
        worker="worker-1",
        attempt_id="attempt-original",
    )
    repository.save(original)

    repository.save(
        replace(
            original,
            retries=1,
            attempt_id="attempt-retry",
            worker="worker-2",
        )
    )

    row = TaskExecutionModel.objects.get(task_id=original.task_id)
    assert row.status == TaskStatus.STARTED.value
    assert row.attempt_id == "attempt-retry"
    assert row.retries == 1
    assert row.started_at == original.started_at


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("outcome", "expected"),
    [("failed", 1), ("partial", 1), ("noop", 0), ("success", 0), ("blocked", 0), ("technical", 1)],
)
def test_audit_dispatch_alert_only_for_first_terminal_failure(
    monkeypatch: pytest.MonkeyPatch, outcome: str, expected: int
) -> None:
    """Notify once per failed dispatch attempt even with duplicate or delayed signals."""
    from apps.audit.application import tasks as audit_tasks
    from apps.audit.application.system_audit_outbox_dispatcher import (
        DispatchSystemAuditOutboxResult,
        SystemAuditOutboxDispatchUnavailable,
    )
    from apps.audit.application.tasks import dispatch_system_audit_outbox_task
    from apps.task_monitor.application import tasks
    from apps.task_monitor.application.use_cases import RecordTaskExecutionUseCase

    repo = DjangoTaskRecordRepository()
    channel = MagicMock()
    use_case = RecordTaskExecutionUseCase(repo, [channel])
    monkeypatch.setattr(tasks, "get_repository", lambda: repo)
    monkeypatch.setattr(tasks, "get_use_case", lambda: use_case)
    assert dispatch_system_audit_outbox_task.max_retries == 0
    item = TaskExecutionRecord(
        task_id="task-1",
        task_name=dispatch_system_audit_outbox_task.name,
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
        attempt_id="current",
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
