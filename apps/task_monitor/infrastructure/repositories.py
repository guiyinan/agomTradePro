"""
Task Monitor Infrastructure Repositories

任务监控仓储实现。
"""

import importlib
import json
import logging
import math
import re
import socket
from collections.abc import Mapping
from datetime import datetime, timedelta
from enum import Enum
from io import StringIO
from pathlib import Path
from typing import Any, Protocol, cast
from urllib.parse import urlparse
from uuid import UUID

from django.core.management import call_command
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.task_monitor.domain.entities import (
    AUDIT_DISPATCH_TASK,
    CeleryHealthStatus,
    ScheduledCrontabRecord,
    ScheduledTaskRecord,
    SchedulerBootstrapResult,
    SchedulerCatalogSummary,
    TaskExecutionRecord,
    TaskPriority,
    TaskStatistics,
    TaskStatus,
)
from apps.task_monitor.domain.interfaces import (
    CeleryHealthCheckerProtocol,
    SchedulerBootstrapGatewayProtocol,
    SchedulerConfigurationGatewayProtocol,
    SchedulerRepositoryProtocol,
    TaskRecordRepositoryProtocol,
)
from apps.task_monitor.infrastructure.models import TaskExecutionModel
from core.exceptions import DuplicateTaskExecutionError
from shared.numeric import safe_float

logger = logging.getLogger(__name__)
_PREFLIGHT_UNREACHABLE_CACHE: set[str] = set()
_SENSITIVE_EVIDENCE_KEY = re.compile(
    r"(?:password|passwd|pwd|token|secret|api[_-]?key|authorization|cookie|session|credential|dsn)",
    re.IGNORECASE,
)
_URL_CREDENTIALS = re.compile(r"([a-z][a-z0-9+.-]*://)[^/@\s]+@", re.IGNORECASE)
_BEARER_TOKEN = re.compile(r"\bBearer\s+[^\s,;]+", re.IGNORECASE)
_ASSIGNED_SECRET = re.compile(
    r"\b(password|passwd|pwd|token|secret|api[_-]?key|authorization|cookie|session|credential|dsn)"
    r"\s*[:=]\s*[^\s,;]+",
    re.IGNORECASE,
)


class _CrontabScheduleLike(Protocol):
    """Typed view of the django-celery-beat crontab fields we read."""

    hour: str
    minute: str
    day_of_week: str
    day_of_month: str
    month_of_year: str
    timezone: object


class _IntervalScheduleLike(Protocol):
    """Typed view of the django-celery-beat interval fields we read."""

    every: int
    period: str


class _ClockedScheduleLike(Protocol):
    """Typed view of the django-celery-beat clocked fields we read."""

    clocked_time: datetime


class _SolarScheduleLike(Protocol):
    """Typed view of the django-celery-beat solar fields we read."""

    event: str
    latitude: object
    longitude: object


class _PeriodicTaskLike(Protocol):
    """Typed view of a periodic task crossing the untyped package boundary."""

    crontab_id: int | None
    interval_id: int | None
    clocked_id: int | None
    solar_id: int | None
    crontab: _CrontabScheduleLike | None
    interval: _IntervalScheduleLike | None
    clocked: _ClockedScheduleLike | None
    solar: _SolarScheduleLike | None


class _PeriodicTaskModelLike(Protocol):
    """Typed model-class boundary for django-celery-beat's untyped manager."""

    objects: Any


_beat_models = importlib.import_module("django_celery_beat.models")
_periodic_task_model = cast(
    _PeriodicTaskModelLike,
    _beat_models.PeriodicTask,
)


def _log_preflight_unreachable_once(channel: str, endpoint: str | None) -> None:
    """Warn once per process for one unreachable transport endpoint."""
    cache_key = f"{channel}:{endpoint or ''}"
    if cache_key in _PREFLIGHT_UNREACHABLE_CACHE:
        logger.debug("%s preflight still unreachable: %s", channel, endpoint or "<unset>")
        return
    _PREFLIGHT_UNREACHABLE_CACHE.add(cache_key)
    logger.info("%s preflight failed: endpoint unreachable.", channel)


def _redact_evidence_text(value: object, *, limit: int = 10_000) -> str:
    """Bound and redact common credential forms in persisted task evidence."""

    text = str(value)
    text = _URL_CREDENTIALS.sub(r"\1[REDACTED]@", text)
    text = _BEARER_TOKEN.sub("Bearer [REDACTED]", text)
    text = _ASSIGNED_SECRET.sub(lambda match: f"{match.group(1)}=[REDACTED]", text)
    return text[:limit]


def _to_json_compatible(
    value: Any,
    *,
    key: str = "",
    depth: int = 0,
) -> Any:
    """Normalize arbitrary values into JSON-safe Python primitives."""
    if _SENSITIVE_EVIDENCE_KEY.search(key):
        return "[REDACTED]"
    if depth >= 8:
        return "[TRUNCATED]"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for index, (item_key, item) in enumerate(value.items()):
            if index >= 200:
                result["__truncated__"] = True
                break
            normalized_key = _redact_evidence_text(item_key, limit=200)
            result[normalized_key] = _to_json_compatible(
                item,
                key=normalized_key,
                depth=depth + 1,
            )
        return result

    if isinstance(value, list | tuple | set):
        return [
            _to_json_compatible(item, depth=depth + 1)
            for index, item in enumerate(value)
            if index < 200
        ]

    if isinstance(value, str):
        return _redact_evidence_text(value)

    if value is None or isinstance(value, bool | int):
        return value

    if isinstance(value, float):
        return value if math.isfinite(value) else None

    if isinstance(value, Enum):
        return _to_json_compatible(value.value, depth=depth + 1)

    if isinstance(value, UUID):
        return _redact_evidence_text(value)

    try:
        normalized = json.loads(json.dumps(value, cls=DjangoJSONEncoder, allow_nan=False))
    except TypeError:
        return f"<{type(value).__name__}>"
    except ValueError:
        return None
    return _to_json_compatible(normalized, depth=depth + 1)


class DjangoTaskRecordRepository(TaskRecordRepositoryProtocol):
    """基于 Django ORM 的任务记录仓储实现"""

    def save(self, record: TaskExecutionRecord) -> str:
        """保存任务执行记录"""
        normalized_args = _to_json_compatible(record.args)
        normalized_kwargs = _to_json_compatible(record.kwargs)

        def create_model() -> TaskExecutionModel:
            """Create the first evidence row for a Celery task ID."""

            return TaskExecutionModel.objects.create(
                task_id=record.task_id,
                task_name=record.task_name,
                status=record.status.value,
                args=normalized_args,
                kwargs=normalized_kwargs,
                started_at=record.started_at,
                finished_at=record.finished_at,
                result=_redact_evidence_text(record.result) if record.result else None,
                exception=(
                    _redact_evidence_text(record.exception, limit=2_000)
                    if record.exception
                    else None
                ),
                traceback=(_redact_evidence_text(record.traceback) if record.traceback else None),
                runtime_seconds=record.runtime_seconds,
                retries=record.retries,
                priority=record.priority.value,
                queue=record.queue,
                worker=record.worker,
                attempt_id=record.attempt_id,
            )

        with transaction.atomic():
            try:
                # Serialize updates for one task ID so a visibility redelivery
                # cannot reset the original STARTED row while it is progressing.
                model = TaskExecutionModel.objects.select_for_update().get(task_id=record.task_id)
            except TaskExecutionModel.DoesNotExist:
                try:
                    # Keep the create in a savepoint so a concurrent first
                    # delivery can be recovered by reading its unique row.
                    with transaction.atomic():
                        model = create_model()
                except IntegrityError:
                    model = TaskExecutionModel.objects.select_for_update().get(
                        task_id=record.task_id
                    )
                else:
                    return str(model.id)

            if self._attempt_conflicts(model, record):
                if (
                    record.status is TaskStatus.STARTED
                    and model.status == TaskStatus.STARTED.value
                    and record.retries <= model.retries
                ):
                    raise DuplicateTaskExecutionError(
                        details={"task_id": record.task_id},
                    )
                # A stale terminal signal from a duplicate delivery must not
                # overwrite the winner's state or live progress.
                return str(model.id)

            if record.status is TaskStatus.STARTED and model.status != "pending":
                # Celery can invoke task_prerun more than once for one ID when
                # Redis visibility expires. Keep the first start timestamp,
                # worker, and live progress (stored in result). A RETRY row is
                # allowed to become STARTED for its next attempt, but keeps the
                # original lifecycle evidence intact.
                if model.status == TaskStatus.RETRY.value or record.retries > model.retries:
                    model.status = TaskStatus.STARTED.value
                    model.attempt_id = record.attempt_id or model.attempt_id
                    model.retries = record.retries
                    # Progress and failure details describe the previous attempt.
                    model.result = None
                    model.exception = None
                    model.traceback = None
                    model.save(
                        update_fields=[
                            "status",
                            "attempt_id",
                            "retries",
                            "result",
                            "exception",
                            "traceback",
                            "updated_at",
                        ]
                    )
                return str(model.id)

            model.status = record.status.value
            model.args = normalized_args
            model.kwargs = normalized_kwargs
            model.started_at = record.started_at
            model.finished_at = record.finished_at
            model.result = _redact_evidence_text(record.result) if record.result else None
            model.exception = (
                _redact_evidence_text(record.exception, limit=2_000) if record.exception else None
            )
            model.traceback = _redact_evidence_text(record.traceback) if record.traceback else None
            model.runtime_seconds = record.runtime_seconds
            model.retries = record.retries
            model.priority = record.priority.value
            model.queue = record.queue
            model.worker = record.worker
            if record.attempt_id is not None:
                model.attempt_id = record.attempt_id
            model.save()

        return str(model.id)

    @staticmethod
    def _attempt_conflicts(model: TaskExecutionModel, record: TaskExecutionRecord) -> bool:
        """Return whether an event belongs to a different execution attempt."""

        if record.status is TaskStatus.STARTED:
            if model.status == TaskStatus.PENDING.value:
                return False
            if model.task_name != record.task_name:
                return True
            if model.status == TaskStatus.RETRY.value:
                return record.retries < model.retries
            if model.status == TaskStatus.STARTED.value and record.retries > model.retries:
                # A newer delivery can arrive even if its retry signal was lost.
                return False
        return model.attempt_id != record.attempt_id

    def save_if_attempt(
        self,
        record: TaskExecutionRecord,
        *,
        expected_attempt_id: str,
    ) -> str | None:
        """Persist an event only while its attempt still owns the task row."""

        normalized_args = _to_json_compatible(record.args)
        normalized_kwargs = _to_json_compatible(record.kwargs)
        with transaction.atomic():
            model = (
                TaskExecutionModel.objects.select_for_update()
                .filter(
                    task_id=record.task_id,
                    attempt_id=expected_attempt_id,
                )
                .first()
            )
            if model is None:
                return None
            # Recheck after locking: the same marker survives while a retry
            # waits for delivery, and after a terminal result has been saved.
            if record.status is TaskStatus.RETRY and (
                model.status != TaskStatus.STARTED.value
                or record.task_name != model.task_name
                or record.attempt_id != expected_attempt_id
                or record.retries != model.retries + 1
            ):
                return None
            if model.status == TaskStatus.RETRY.value and record.status is not TaskStatus.REVOKED:
                return None
            # A failed task may signal both failure and postrun. Only the
            # winning transition can reach the notification side effect.
            if AUDIT_DISPATCH_TASK in (model.task_name, record.task_name) and (
                model.task_name != record.task_name
                or record.attempt_id != expected_attempt_id
                or model.status != TaskStatus.STARTED.value
            ):
                return None
            model.status = record.status.value
            model.args = normalized_args
            model.kwargs = normalized_kwargs
            model.finished_at = record.finished_at
            model.result = _redact_evidence_text(record.result) if record.result else None
            model.exception = (
                _redact_evidence_text(record.exception, limit=2_000) if record.exception else None
            )
            model.traceback = _redact_evidence_text(record.traceback) if record.traceback else None
            model.runtime_seconds = record.runtime_seconds
            model.retries = record.retries
            model.priority = record.priority.value
            model.queue = record.queue
            model.worker = record.worker
            model.save()
            return str(model.id)

    def get_by_task_id(self, task_id: str) -> TaskExecutionRecord | None:
        """根据任务 ID 获取记录"""
        try:
            model = TaskExecutionModel.objects.get(task_id=task_id)
            return self._model_to_entity(model)
        except TaskExecutionModel.DoesNotExist:
            return None

    def update_result_if_status(
        self,
        *,
        task_id: str,
        result: str,
        expected_status: TaskStatus,
        expected_attempt_id: str | None = None,
    ) -> bool:
        """Atomically update a task result without changing its execution state."""

        filters: dict[str, str] = {
            "task_id": task_id,
            "status": expected_status.value,
        }
        if expected_attempt_id is not None:
            filters["attempt_id"] = expected_attempt_id
        updated_count = TaskExecutionModel.objects.filter(**filters).update(
            result=_redact_evidence_text(result)
        )
        return updated_count == 1

    def list_orphan_reconciliation_candidates(self, *, limit: int) -> list[TaskExecutionRecord]:
        """Return a bounded, oldest-first snapshot of STARTED attempts."""

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("orphan reconciliation limit must be between 1 and 500")
        models = TaskExecutionModel.objects.filter(status=TaskStatus.STARTED.value).order_by(
            "started_at", "id"
        )[:limit]
        return [self._model_to_entity(model) for model in models]

    def timeout_orphan_if_current_attempt(
        self,
        *,
        task_id: str,
        expected_status: TaskStatus,
        expected_attempt_id: str,
        finished_at: datetime,
        runtime_seconds: float | None,
        result: str,
        exception: str,
    ) -> bool:
        """Atomically time out only the exact STARTED attempt that was assessed."""

        updated_count = TaskExecutionModel.objects.filter(
            task_id=task_id,
            status=expected_status.value,
            attempt_id=expected_attempt_id,
        ).update(
            status=TaskStatus.TIMEOUT.value,
            finished_at=finished_at,
            runtime_seconds=runtime_seconds,
            result=_redact_evidence_text(result),
            exception=_redact_evidence_text(exception, limit=2_000),
            traceback=None,
            updated_at=timezone.now(),
        )
        return updated_count == 1

    def get_attempt_context(
        self, task_name: str
    ) -> tuple[TaskExecutionRecord | None, TaskExecutionRecord | None]:
        """Read both attempt heads in one statement, independently of the requested page."""
        records = TaskExecutionModel.objects.filter(task_name=task_name)
        active_statuses = (
            TaskStatus.PENDING.value,
            TaskStatus.STARTED.value,
            TaskStatus.RETRY.value,
        )
        completed_statuses = (
            TaskStatus.SUCCESS.value,
            TaskStatus.FAILURE.value,
            TaskStatus.TIMEOUT.value,
            TaskStatus.REVOKED.value,
        )
        active_pk = (
            records.filter(status__in=active_statuses)
            .order_by(Coalesce("started_at", "created_at").desc(), "-pk")
            .values("pk")[:1]
        )
        completed_pk = (
            records.filter(status__in=completed_statuses)
            .order_by(Coalesce("finished_at", "created_at").desc(), "-pk")
            .values("pk")[:1]
        )
        active = completed = None
        for row in records.filter(Q(pk__in=active_pk) | Q(pk__in=completed_pk)):
            if row.status in active_statuses:
                active = self._model_to_entity(row)
            else:
                completed = self._model_to_entity(row)
        return active, completed

    def list_by_task_name(
        self, task_name: str, limit: int = 100, status: str | None = None
    ) -> list[TaskExecutionRecord]:
        """根据任务名称列出记录"""
        queryset = TaskExecutionModel.objects.filter(task_name=task_name)

        if status:
            queryset = queryset.filter(status=status)

        models_list = queryset.order_by("-created_at")[:limit]

        return [self._model_to_entity(m) for m in models_list]

    def list_recent_failures(self, hours: int = 24, limit: int = 50) -> list[TaskExecutionRecord]:
        """列出最近的失败记录"""
        since = timezone.now() - timedelta(hours=hours)

        queryset = TaskExecutionModel.objects.filter(
            status__in=["failure", "timeout"], created_at__gte=since
        ).order_by("-created_at")[:limit]

        return [self._model_to_entity(m) for m in queryset]

    def get_statistics(self, task_name: str, days: int = 7) -> TaskStatistics | None:
        """获取任务统计信息"""
        since = timezone.now() - timedelta(days=days)

        base_qs = TaskExecutionModel.objects.filter(task_name=task_name, created_at__gte=since)

        total = base_qs.count()
        if total == 0:
            return None

        successful = base_qs.filter(status="success").count()
        failed = base_qs.filter(status__in=["failure", "timeout"]).count()

        avg_runtime_qs = base_qs.filter(runtime_seconds__isnull=False)
        avg_runtime_result = avg_runtime_qs.aggregate(avg=Avg("runtime_seconds"))
        average_runtime = safe_float(avg_runtime_result["avg"], default=0.0)

        success_rate = safe_float(successful / total, default=0.0) if total > 0 else 0.0

        latest = base_qs.order_by("-created_at").first()

        return TaskStatistics(
            task_name=task_name,
            total_executions=total,
            successful_executions=successful,
            failed_executions=failed,
            average_runtime=average_runtime,
            success_rate=success_rate,
            last_execution_status=TaskStatus(latest.status) if latest else TaskStatus.PENDING,
            last_execution_at=latest.created_at if latest else None,
        )

    def cleanup_old_records(self, days_to_keep: int = 30) -> int:
        """Apply tiered retention in bounded batches and optimize SQLite metadata."""
        if isinstance(days_to_keep, bool) or not isinstance(days_to_keep, int) or days_to_keep <= 0:
            raise ValueError("days_to_keep must be a positive integer")
        now = timezone.now()
        policies = (
            (["success", "revoked"], now - timedelta(days=days_to_keep)),
            (["failure", "timeout", "retry"], now - timedelta(days=90)),
        )
        deleted = 0
        batch_size = 2000
        for statuses, cutoff in policies:
            while True:
                ids = list(
                    TaskExecutionModel.objects.filter(
                        status__in=statuses,
                        created_at__lt=cutoff,
                    )
                    .order_by("id")
                    .values_list("id", flat=True)[:batch_size]
                )
                if not ids:
                    break
                count, _ = TaskExecutionModel.objects.filter(id__in=ids).delete()
                deleted += count

        self._optimize_sqlite_storage(
            allow_vacuum=now.weekday() == 6 and self._has_fresh_database_backup(now)
        )
        return deleted

    @staticmethod
    def _has_fresh_database_backup(now: datetime) -> bool:
        """Only permit weekly VACUUM after a recent persistent backup."""

        from django.conf import settings

        base_dir_value: object = getattr(settings, "BASE_DIR", "")
        if not isinstance(base_dir_value, (str, Path)) or not base_dir_value:
            return False
        backup_dir = Path(base_dir_value) / "backups" / "database"
        cutoff = now.timestamp() - (26 * 3600)
        for path in backup_dir.glob("db_backup_*"):
            if not path.name.endswith((".sqlite3", ".sqlite3.gz")):
                continue
            try:
                file_stat = path.stat()
            except OSError:
                continue
            if path.is_file() and file_stat.st_size > 0 and file_stat.st_mtime >= cutoff:
                return True
        return False

    @staticmethod
    def _optimize_sqlite_storage(*, allow_vacuum: bool) -> None:
        """Run lightweight optimization and vacuum only with meaningful free space."""
        from django.db import connection

        if connection.vendor != "sqlite":
            return
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA optimize")
            if not allow_vacuum:
                return
            cursor.execute("PRAGMA page_count")
            page_count = int(cursor.fetchone()[0] or 0)
            cursor.execute("PRAGMA freelist_count")
            free_pages = int(cursor.fetchone()[0] or 0)
        if page_count and free_pages / page_count >= 0.20:
            with connection.cursor() as cursor:
                cursor.execute("VACUUM")

    def _model_to_entity(self, model: TaskExecutionModel) -> TaskExecutionRecord:
        """将 ORM 模型转换为领域实体"""
        return TaskExecutionRecord(
            task_id=model.task_id,
            task_name=model.task_name,
            status=TaskStatus(model.status),
            args=tuple(_to_json_compatible(model.args)) if model.args else (),
            kwargs=_to_json_compatible(model.kwargs) if model.kwargs else {},
            started_at=model.started_at,
            finished_at=model.finished_at,
            result=_redact_evidence_text(model.result) if model.result else None,
            exception=(
                _redact_evidence_text(model.exception, limit=2_000) if model.exception else None
            ),
            traceback=_redact_evidence_text(model.traceback) if model.traceback else None,
            runtime_seconds=model.runtime_seconds,
            retries=model.retries,
            priority=TaskPriority(model.priority),
            queue=model.queue,
            worker=model.worker,
            attempt_id=model.attempt_id,
        )


class CeleryHealthChecker(CeleryHealthCheckerProtocol):
    """Celery 健康检查实现"""

    def __init__(self, celery_app: Any) -> None:
        """
        初始化健康检查器

        Args:
            celery_app: Celery 应用实例
        """
        self.celery_app = celery_app

    def check_health(self) -> CeleryHealthStatus:
        """检查 Celery 健康状态"""
        is_healthy = True
        broker_reachable = False
        backend_reachable = False
        active_workers: list[str] = []
        active_tasks_count = 0
        pending_tasks_count = 0
        scheduled_tasks_count = 0

        try:
            broker_preflight = self._preflight_transport_endpoint(
                self._get_transport_url("broker_url")
            )
            if broker_preflight is False:
                _log_preflight_unreachable_once(
                    "Broker",
                    self._get_transport_url("broker_url"),
                )
                is_healthy = False

            backend_preflight = self._preflight_transport_endpoint(
                self._get_transport_url("result_backend")
            )
            if backend_preflight is False:
                _log_preflight_unreachable_once(
                    "Backend",
                    self._get_transport_url("result_backend"),
                )
                is_healthy = False

            # 检查 Broker 连接
            if broker_preflight is not False:
                try:
                    self.celery_app.connection_for_read().connect()
                    broker_reachable = True
                except Exception as e:
                    logger.warning(f"Broker connection failed: {e}")
                    is_healthy = False

            # 检查 Backend 连接
            if backend_preflight is not False:
                try:
                    _ = self.celery_app.backend
                    backend_reachable = True
                except Exception as e:
                    logger.warning(f"Backend connection failed: {e}")
                    is_healthy = False

            if not broker_reachable or not backend_reachable:
                return CeleryHealthStatus(
                    is_healthy=False,
                    broker_reachable=broker_reachable,
                    backend_reachable=backend_reachable,
                    active_workers=active_workers,
                    active_tasks_count=active_tasks_count,
                    pending_tasks_count=pending_tasks_count,
                    scheduled_tasks_count=scheduled_tasks_count,
                    last_check=timezone.now(),
                )

            # 获取 Worker 信息
            try:
                inspect = self.celery_app.control.inspect(timeout=2.0)
                active_tasks = inspect.active()
                active_workers = list(active_tasks.keys()) if active_tasks else []
                if not active_workers:
                    is_healthy = False

                # 获取任务统计
                if active_tasks:
                    for worker_tasks in active_tasks.values():
                        active_tasks_count += len(worker_tasks)

                scheduled_tasks = inspect.scheduled()
                if scheduled_tasks:
                    for worker_tasks in scheduled_tasks.values():
                        scheduled_tasks_count += len(worker_tasks)

                reserved_tasks = inspect.reserved()
                if reserved_tasks:
                    for worker_tasks in reserved_tasks.values():
                        pending_tasks_count += len(worker_tasks)

            except Exception as e:
                logger.warning(f"Failed to get worker/task info: {e}")
                is_healthy = False

        except Exception as e:
            logger.error(f"Health check failed: {e}")
            is_healthy = False

        return CeleryHealthStatus(
            is_healthy=is_healthy,
            broker_reachable=broker_reachable,
            backend_reachable=backend_reachable,
            active_workers=active_workers,
            active_tasks_count=active_tasks_count,
            pending_tasks_count=pending_tasks_count,
            scheduled_tasks_count=scheduled_tasks_count,
            last_check=timezone.now(),
        )

    @staticmethod
    def _preflight_transport_endpoint(url: str | None, *, timeout: float = 0.5) -> bool | None:
        """Quick TCP probe for transport URLs that expose an explicit host/port."""

        if not url:
            return None
        parsed = urlparse(url)
        if not parsed.hostname or not parsed.port:
            return None
        try:
            with socket.create_connection((parsed.hostname, parsed.port), timeout=timeout):
                return True
        except OSError:
            return False

    def _get_transport_url(self, config_key: str) -> str | None:
        """Read broker/backend URLs conservatively to avoid Mock leakage in tests."""

        conf = getattr(self.celery_app, "conf", None)
        if conf is None:
            return None
        value = getattr(conf, config_key, None)
        return value if isinstance(value, str) else None


class DjangoSchedulerRepository(SchedulerRepositoryProtocol):
    """Read-only repository for database-backed periodic tasks."""

    def get_catalog_summary(self) -> SchedulerCatalogSummary:
        queryset = _periodic_task_model.objects.all()
        return SchedulerCatalogSummary(
            total_tasks=queryset.count(),
            enabled_tasks=queryset.filter(enabled=True).count(),
            disabled_tasks=queryset.filter(enabled=False).count(),
            crontab_tasks=queryset.filter(crontab__isnull=False).count(),
            interval_tasks=queryset.filter(interval__isnull=False).count(),
            one_off_tasks=queryset.filter(one_off=True).count(),
        )

    def list_periodic_tasks(self, limit: int = 100) -> list[ScheduledTaskRecord]:
        tasks = list(
            _periodic_task_model.objects.select_related(
                "crontab", "interval", "clocked", "solar"
            ).order_by("enabled", "name")[:limit]
        )
        task_paths = [task.task for task in tasks if task.task]
        latest_execution_map = self._latest_execution_map(task_paths)
        recent_failure_counts = self._recent_failure_counts(task_paths)

        return [
            ScheduledTaskRecord(
                name=task.name,
                task_path=task.task,
                enabled=bool(task.enabled),
                schedule_type=self._schedule_type(task),
                schedule_display=self._schedule_display(task),
                queue=(task.queue or None),
                description=str(task.description or ""),
                kwargs_preview=_truncate_text(str(task.kwargs or "{}"), 120),
                last_run_at=task.last_run_at,
                total_run_count=int(task.total_run_count or 0),
                last_execution_status=(
                    latest_execution_map[task.task].status
                    if task.task in latest_execution_map
                    else None
                ),
                last_execution_at=(
                    latest_execution_map[task.task].created_at
                    if task.task in latest_execution_map
                    else None
                ),
                last_runtime_seconds=(
                    latest_execution_map[task.task].runtime_seconds
                    if task.task in latest_execution_map
                    else None
                ),
                recent_failure_count=int(recent_failure_counts.get(task.task, 0)),
            )
            for task in tasks
        ]

    def get_crontab_task(self, task_name: str) -> ScheduledCrontabRecord:
        task = _periodic_task_model.objects.select_related("crontab").filter(name=task_name).first()
        if task is None:
            return ScheduledCrontabRecord(
                name=task_name,
                exists=False,
                enabled=False,
                hour=None,
                minute=None,
                day_of_week=None,
            )
        if task.crontab is None:
            return ScheduledCrontabRecord(
                name=task.name,
                exists=True,
                enabled=bool(task.enabled),
                hour=None,
                minute=None,
                day_of_week=None,
            )
        return ScheduledCrontabRecord(
            name=task.name,
            exists=True,
            enabled=bool(task.enabled),
            hour=str(task.crontab.hour),
            minute=str(task.crontab.minute),
            day_of_week=str(task.crontab.day_of_week),
        )

    def _latest_execution_map(self, task_paths: list[str]) -> dict[str, TaskExecutionModel]:
        if not task_paths:
            return {}

        latest_map: dict[str, TaskExecutionModel] = {}
        queryset = TaskExecutionModel.objects.filter(task_name__in=task_paths).order_by(
            "task_name",
            "-created_at",
        )
        for model in queryset:
            latest_map.setdefault(model.task_name, model)
        return latest_map

    def _recent_failure_counts(self, task_paths: list[str]) -> dict[str, int]:
        if not task_paths:
            return {}

        since = timezone.now() - timedelta(hours=24)
        rows = (
            TaskExecutionModel.objects.filter(
                task_name__in=task_paths,
                status__in=["failure", "timeout"],
                created_at__gte=since,
            )
            .values("task_name")
            .annotate(total=Count("id"))
        )
        return {str(row["task_name"]): int(row["total"]) for row in rows}

    @staticmethod
    def _schedule_type(task: _PeriodicTaskLike) -> str:
        if task.crontab_id:
            return "crontab"
        if task.interval_id:
            return "interval"
        if task.clocked_id:
            return "clocked"
        if task.solar_id:
            return "solar"
        return "custom"

    @staticmethod
    def _schedule_display(task: _PeriodicTaskLike) -> str:
        if task.crontab_id and task.crontab:
            timezone_name = getattr(task.crontab, "timezone", None)
            timezone_suffix = f" ({timezone_name})" if timezone_name else ""
            return (
                f"cron {task.crontab.minute} {task.crontab.hour} "
                f"{task.crontab.day_of_month} {task.crontab.month_of_year} "
                f"{task.crontab.day_of_week}{timezone_suffix}"
            )
        if task.interval_id and task.interval:
            return f"every {task.interval.every} {str(task.interval.period).lower()}"
        if task.clocked_id and task.clocked:
            return f"clocked @ {task.clocked.clocked_time.isoformat()}"
        if task.solar_id and task.solar:
            return (
                f"solar {task.solar.event} @ lat={task.solar.latitude}, "
                f"lon={task.solar.longitude}"
            )
        return "unspecified"


class ManagementCommandSchedulerBootstrapGateway(SchedulerBootstrapGatewayProtocol):
    """Initialize scheduler defaults through management commands."""

    def initialize_default_schedules(self) -> SchedulerBootstrapResult:
        buffer = StringIO()
        call_command("init_scheduler_defaults", stdout=buffer, stderr=buffer)
        output_lines = [line.strip() for line in buffer.getvalue().splitlines() if line.strip()]
        return SchedulerBootstrapResult(
            executed_commands=["init_scheduler_defaults"],
            output_lines=output_lines,
        )


class ManagementCommandSchedulerConfigurationGateway(SchedulerConfigurationGatewayProtocol):
    """Configure scheduler tasks through management commands."""

    def configure_readiness_schedule(
        self,
        *,
        quote_pre_refresh_hour: int,
        quote_pre_refresh_minute: int,
        daily_evidence_hour: int,
        daily_evidence_minute: int,
        weekly_auto_advisor_hour: int,
        weekly_auto_advisor_minute: int,
    ) -> SchedulerBootstrapResult:
        buffer = StringIO()
        call_command(
            "setup_decision_quote_refresh",
            pre_readiness_hour=quote_pre_refresh_hour,
            pre_readiness_minute=quote_pre_refresh_minute,
            stdout=buffer,
            stderr=buffer,
        )
        call_command(
            "setup_personal_readiness_daily",
            hour=daily_evidence_hour,
            minute=daily_evidence_minute,
            stdout=buffer,
            stderr=buffer,
        )
        call_command(
            "setup_auto_advisor_weekly_report",
            hour=weekly_auto_advisor_hour,
            minute=weekly_auto_advisor_minute,
            stdout=buffer,
            stderr=buffer,
        )
        output_lines = [line.strip() for line in buffer.getvalue().splitlines() if line.strip()]
        return SchedulerBootstrapResult(
            executed_commands=[
                "setup_decision_quote_refresh",
                "setup_personal_readiness_daily",
                "setup_auto_advisor_weekly_report",
            ],
            output_lines=output_lines,
        )


def _truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return f"{value[: limit - 1]}…"
