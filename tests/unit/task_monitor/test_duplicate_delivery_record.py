"""Task Monitor evidence must survive duplicate Celery deliveries."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from celery import Celery
from celery.app.task import Context
from celery.signals import task_retry
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.task_monitor.application import tasks as monitor
from apps.task_monitor.application.use_cases import RecordTaskExecutionUseCase
from apps.task_monitor.domain.entities import TaskExecutionRecord, TaskPriority, TaskStatus
from apps.task_monitor.infrastructure.models import TaskExecutionModel
from apps.task_monitor.infrastructure.repositories import DjangoTaskRecordRepository


@pytest.fixture
def retry_monitor(db, monkeypatch):
    """Use the real task row and signal handlers without external alert channels."""
    repo = DjangoTaskRecordRepository()
    monkeypatch.setattr(monitor, "get_repository", lambda: repo)
    monkeypatch.setattr(monitor, "get_use_case", lambda: RecordTaskExecutionUseCase(repo))
    return repo


@dataclass(eq=False)
class _Task:
    name: str
    request: Context


def _delivery(retries: int) -> _Task:
    return _Task(
        name="demo.task",
        request=Context(id="delivery-retry", retries=retries, hostname="local-worker"),
    )


def test_real_eager_retry_records_waiting_before_the_next_attempt(retry_monitor):
    """Exercise the Celery tracer and signal ordering without a worker or broker."""
    with Celery(
        "retry-test", broker="memory://", backend="cache+memory://", set_as_current=False
    ) as app:

        @app.task(bind=True, shared=False, name="tests.monitor.retry_once", max_retries=1)
        def retry_once(self):
            if not self.request.retries:
                raise self.retry(countdown=0, exc=RuntimeError("private"))
            return {"outcome": "success", "stored": 1}

        with patch.object(
            retry_monitor, "save_if_attempt", wraps=retry_monitor.save_if_attempt
        ) as save:
            result = retry_once.apply(task_id="eager-retry", throw=False)
        assert result.successful()
        transitions = [call.args[0] for call in save.call_args_list]
        assert [row.status for row in transitions] == [TaskStatus.RETRY, TaskStatus.SUCCESS]
        waiting, final = transitions
        assert waiting.attempt_id and final.attempt_id and waiting.attempt_id != final.attempt_id
        assert waiting.retries == final.retries == 1
        assert retry_monitor.get_by_task_id("eager-retry").status is TaskStatus.SUCCESS


def test_celery_retry_signal_transfers_ownership_once(retry_monitor):
    """Celery supplies request.id, not a separate task_id keyword."""
    task = _delivery(0)
    key = task.request.id
    monitor.task_prerun_handler(task_id=key, task=task)
    first = retry_monitor.get_by_task_id(key)
    assert first is not None and first.attempt_id
    for _ in range(2):
        task_retry.send(
            sender=task, request=task.request, reason=RuntimeError("private"), einfo=None
        )
        row = retry_monitor.get_by_task_id(key)
        assert row.status is TaskStatus.RETRY and row.retries == 1
        assert row.finished_at is None and row.exception == "RuntimeError"
    monitor.task_postrun_handler(task_id=key, task=task, state="SUCCESS", retval={"stored": 99})
    assert retry_monitor.get_by_task_id(key) == row
    current = _delivery(1)
    monitor.task_prerun_handler(task_id=key, task=current)
    owner = retry_monitor.get_by_task_id(key)
    assert owner.status is TaskStatus.STARTED and owner.started_at == first.started_at
    assert owner.attempt_id == current.request._task_monitor_attempt_id != first.attempt_id
    assert owner.exception is None and owner.result is None
    monitor.task_postrun_handler(task_id=key, task=task, state="SUCCESS", retval={"stored": 99})
    assert retry_monitor.get_by_task_id(key) == owner
    monitor.task_postrun_handler(
        task_id=key, task=current, state="SUCCESS", retval={"outcome": "blocked", "stored": 0}
    )
    terminal = retry_monitor.get_by_task_id(key)
    assert terminal.status is TaskStatus.SUCCESS and terminal.finished_at is not None
    monitor.task_retry_handler(sender=current, task_id=key, request=current.request)
    assert retry_monitor.get_by_task_id(key) == terminal


def test_waiting_retry_is_current_and_does_not_replace_previous_completion(
    retry_monitor, client, django_user_model
):
    task = _delivery(0)
    key = task.request.id
    TaskExecutionModel.objects.create(
        task_id="earlier", task_name=task.name, status="success", finished_at=timezone.now()
    )
    monitor.task_prerun_handler(task_id=key, task=task)
    task_retry.send(sender=task, request=task.request, reason=RuntimeError("private"))
    for is_staff in (True, False):
        client.force_login(
            django_user_model.objects.create_user(username=f"reader-{is_staff}", is_staff=is_staff)
        )
        with CaptureQueriesContext(connection) as queries:
            for path in (f"/api/system/status/{key}/", "/api/system/list/"):
                response = client.get(path, {"task_name": task.name, "limit": 1})
                assert response["Content-Type"].startswith("application/json")
                assert task.request._task_monitor_attempt_id.encode() not in response.content
                assert b"private" not in response.content
                if not is_staff:
                    assert response.status_code == 403 and key.encode() not in response.content
                    continue
                assert response.status_code == 200
                body = response.json()
                row = body["items"][0] if "items" in body else body
                assert row["current_attempt"]["task_id"] == key
                assert row["current_attempt"]["status"] == "retry"
                assert row["last_completed"]["task_id"] == "earlier"
        assert all(
            query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
            for query in queries
        )


def test_new_delivery_after_missing_retry_signal_discards_stale_progress(retry_monitor):
    task = _delivery(0)
    key = task.request.id
    monitor.task_prerun_handler(task_id=key, task=task)
    first = retry_monitor.get_by_task_id(key)
    update = {
        "task_id": key,
        "result": '{"progress":42}',
        "expected_status": TaskStatus.STARTED,
        "expected_attempt_id": first.attempt_id,
    }
    assert retry_monitor.update_result_if_status(**update)
    task.request.retries = 1
    monitor.task_prerun_handler(task_id=key, task=task)
    current = retry_monitor.get_by_task_id(key)
    assert current.attempt_id == task.request._task_monitor_attempt_id != first.attempt_id
    assert current.retries == 1 and current.started_at == first.started_at
    assert current.result is None
    assert not retry_monitor.update_result_if_status(**update)


def test_lower_retry_ordinal_cannot_claim_waiting_attempt(retry_monitor):
    original = _delivery(0)
    key = original.request.id
    monitor.task_prerun_handler(task_id=key, task=original)
    monitor.task_retry_handler(sender=original, task_id=key, request=original.request)
    waiting = retry_monitor.get_by_task_id(key)
    assert waiting.status is TaskStatus.RETRY and waiting.retries == 1
    duplicate = _delivery(0)
    monitor.task_prerun_handler(task_id=key, task=duplicate)
    assert retry_monitor.get_by_task_id(key) == waiting


@pytest.mark.parametrize("waiting", [False, True])
def test_different_task_name_cannot_claim_retry_with_same_task_id(retry_monitor, waiting):
    original = _delivery(0)
    key = original.request.id
    monitor.task_prerun_handler(task_id=key, task=original)
    if waiting:
        monitor.task_retry_handler(sender=original, request=original.request)
    before = retry_monitor.get_by_task_id(key)
    unrelated = _delivery(1)
    unrelated.name = "another.task"
    monitor.task_prerun_handler(task_id=key, task=unrelated)
    assert retry_monitor.get_by_task_id(key) == before
    monitor.task_postrun_handler(task_id=key, task=unrelated, state="SUCCESS", retval={"stored": 5})
    assert retry_monitor.get_by_task_id(key) == before


def test_retry_ordinal_is_rechecked_under_row_lock(retry_monitor):
    original = _delivery(0)
    key = original.request.id
    monitor.task_prerun_handler(task_id=key, task=original)
    monitor.task_retry_handler(sender=original, task_id=key, request=original.request)
    waiting = retry_monitor.get_by_task_id(key)
    # The stale worker may already have read STARTED before RETRY committed.
    retry_monitor.save(replace(waiting, status=TaskStatus.STARTED, retries=0, attempt_id="stale"))
    assert retry_monitor.get_by_task_id(key) == waiting


@pytest.mark.parametrize(
    ("field", "value"),
    [("_task_monitor_attempt_id", "other"), ("id", "other"), ("retries", 2), ("retries", False)],
)
def test_retry_event_cannot_replace_another_request(retry_monitor, field, value):
    current = _delivery(0)
    key = current.request.id
    monitor.task_prerun_handler(task_id=key, task=current)
    started = retry_monitor.get_by_task_id(key)
    stale = _delivery(0)
    stale.request._task_monitor_attempt_id = started.attempt_id
    setattr(stale.request, field, value)
    monitor.task_retry_handler(sender=current, request=stale.request, task_id=key)
    assert retry_monitor.get_by_task_id(key) == started


def test_retry_event_cannot_replace_terminal_result(retry_monitor):
    current = _delivery(0)
    key = current.request.id
    monitor.task_prerun_handler(task_id=key, task=current)
    started = retry_monitor.get_by_task_id(key)
    monitor.task_postrun_handler(task_id=key, task=current, state="SUCCESS", retval={"stored": 1})
    terminal = retry_monitor.get_by_task_id(key)
    assert terminal.status is TaskStatus.SUCCESS
    # Reproduce a retry handler that read STARTED just before the successful postrun.
    saved = retry_monitor.save_if_attempt(
        replace(started, status=TaskStatus.RETRY, retries=1),
        expected_attempt_id=started.attempt_id,
    )
    assert saved is None
    assert retry_monitor.get_by_task_id(key) == terminal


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
@pytest.mark.parametrize("webhook", [None, "https://example.invalid/test-only"])
def test_dispatch_monitor_independent_of_market_credentials(
    monkeypatch: pytest.MonkeyPatch, webhook: str | None
) -> None:
    """Persist the dispatch lifecycle and alert once without loading market credentials."""
    from shared.config import secrets

    repository = DjangoTaskRecordRepository()
    loader = MagicMock(return_value=None)
    factory = MagicMock()
    monkeypatch.setattr(monitor, "get_repository", lambda: repository)
    monkeypatch.setattr(monitor, "create_default_alert_service", factory)
    monkeypatch.setattr(secrets, "_database_secrets_loader", loader)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    if webhook is None:
        monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    else:
        monkeypatch.setenv("SLACK_WEBHOOK_URL", webhook)
    key = "isolated-dispatch"
    task = SimpleNamespace(name=monitor.AUDIT_DISPATCH_TASK, request=Context(id=key, retries=0))
    secrets.clear_secrets_cache()
    try:
        monitor.task_prerun_handler(task_id=key, task=task)
        started = repository.get_by_task_id(key)
        assert started is not None and started.status is TaskStatus.STARTED
        assert started.attempt_id and started.attempt_id == task.request._task_monitor_attempt_id
        for _ in range(2):
            monitor.task_postrun_handler(
                task_id=key, task=task, state="SUCCESS", retval={"outcome": "failed"}
            )
        final = repository.get_by_task_id(key)
        assert final is not None and final.status is TaskStatus.FAILURE
        assert final.attempt_id == started.attempt_id
        loader.assert_not_called()
        factory.assert_called_with(slack_webhook=webhook, use_console=True)
        factory.return_value.send_alert.assert_called_once()
        assert factory.return_value.send_alert.call_args.kwargs["level"] == "critical"
    finally:
        secrets.clear_secrets_cache()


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
