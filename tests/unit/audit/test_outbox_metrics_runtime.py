"""Runtime composition tests for the read-only audit outbox metrics projection."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from django.http import HttpRequest
from prometheus_client.parser import text_string_to_metric_families

from apps.audit.application import repository_provider
from apps.audit.application.system_audit_outbox_observability import (
    SystemAuditOutboxBacklogSnapshot,
)

NOW = datetime(2026, 8, 15, 12, 0, 0, tzinfo=UTC)


def _snapshot() -> SystemAuditOutboxBacklogSnapshot:
    """Build one deterministic, valid backlog observation."""

    return SystemAuditOutboxBacklogSnapshot(
        as_of=NOW,
        pending_count=2,
        due_pending_count=1,
        claimed_count=1,
        expired_claimed_count=1,
        failed_count=3,
        delivered_count=4,
        oldest_backlog_at=NOW - timedelta(seconds=30),
        oldest_claimed_at=NOW - timedelta(seconds=10),
    )


def test_provider_projects_default_alias_snapshot_at_aware_clock(
    monkeypatch,
) -> None:
    """The provider fixes the alias/cutoff and forwards the exact snapshot."""

    snapshot = _snapshot()
    observed: list[datetime] = []

    class Reader:
        def get_backlog_snapshot(self, *, as_of: datetime) -> SystemAuditOutboxBacklogSnapshot:
            observed.append(as_of)
            return snapshot

    reader_kwargs: list[dict[str, str]] = []

    def get_reader(**kwargs: str) -> Reader:
        reader_kwargs.append(kwargs)
        return Reader()

    projected: list[SystemAuditOutboxBacklogSnapshot] = []
    monkeypatch.setattr(repository_provider.timezone, "now", lambda: NOW)
    monkeypatch.setattr(repository_provider, "get_audit_outbox_repository", get_reader)

    def record(snapshot_value: SystemAuditOutboxBacklogSnapshot) -> bool:
        projected.append(snapshot_value)
        return True

    monkeypatch.setattr(
        "apps.audit.infrastructure.metrics.record_system_audit_outbox_backlog",
        record,
    )

    assert repository_provider.project_audit_outbox_backlog_metrics() is True
    assert reader_kwargs == [{"using": "default"}]
    assert observed == [NOW]
    assert observed[0].tzinfo is not None
    assert projected == [snapshot]


def test_provider_reader_failure_is_fail_safe_and_redacted(
    monkeypatch,
    caplog,
) -> None:
    """Reader/codec failures return false without leaking connection details."""

    class BrokenReader:
        def get_backlog_snapshot(self, *, as_of: datetime) -> SystemAuditOutboxBacklogSnapshot:
            del as_of
            raise RuntimeError("postgres://user:secret@db.internal/audit")

    monkeypatch.setattr(
        repository_provider,
        "get_audit_outbox_repository",
        lambda **kwargs: BrokenReader(),
    )
    with caplog.at_level(logging.WARNING, logger="apps.audit.application.repository_provider"):
        assert repository_provider.project_audit_outbox_backlog_metrics() is False

    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text
    assert "db.internal" not in caplog.text


def test_metrics_view_projects_once_and_keeps_generic_response(
    monkeypatch,
) -> None:
    """The shared endpoint lazily calls the facade and still serves metrics."""

    from core import urls

    calls: list[None] = []

    def project() -> bool:
        calls.append(None)
        return True

    monkeypatch.setattr(repository_provider, "project_audit_outbox_backlog_metrics", project)
    monkeypatch.setattr(urls, "generate_latest", lambda: b"# HELP generic_metric\n")

    response = urls.metrics_view(HttpRequest())

    assert response.status_code == 200
    assert response.content == b"# HELP generic_metric\n"
    assert calls == [None]


def test_metrics_view_projection_exception_does_not_break_scrape(
    monkeypatch,
    caplog,
) -> None:
    """A lazy projection exception is reduced to a type-only warning."""

    from core import urls

    def fail() -> bool:
        raise RuntimeError("postgres://user:secret@db.internal/audit")

    monkeypatch.setattr(repository_provider, "project_audit_outbox_backlog_metrics", fail)
    monkeypatch.setattr(urls, "generate_latest", lambda: b"# TYPE generic_metric gauge\n")

    with caplog.at_level(logging.WARNING, logger="core.urls"):
        response = urls.metrics_view(HttpRequest())

    assert response.status_code == 200
    assert response.content == b"# TYPE generic_metric gauge\n"
    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text
    assert "db.internal" not in caplog.text


def _scrape_audit():
    from core.urls import metrics_view

    response = metrics_view(HttpRequest())
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/plain")
    return [
        sample
        for family in text_string_to_metric_families(response.content.decode())
        for sample in family.samples
        if sample.name.startswith(("system_audit_outbox_", "audit_write_"))
    ]


def test_writer_failure_reaches_rule_and_success_does_not_count_as_failure(monkeypatch):
    from django.core.cache.backends.locmem import LocMemCache

    from apps.audit.application.operation_log_use_cases import (
        LogOperationRequest,
        LogOperationUseCase,
    )
    from apps.audit.infrastructure.failure_counter import get_audit_failure_counter

    counter = get_audit_failure_counter()
    monkeypatch.setattr(counter, "_cache", LocMemCache("audit-test", {}))
    monkeypatch.setattr(
        repository_provider, "get_audit_outbox_repository", Mock(side_effect=RuntimeError)
    )
    repo = Mock()
    repo.save_operation_log.side_effect = [ConnectionError("private"), "saved"]
    use_case = LogOperationUseCase(repo)

    def sample():
        rows = _scrape_audit()

        def count(name, status):
            return sum(
                row.value
                for row in rows
                if row.name == name
                and row.labels == {"module": "audit", "source": "MCP", "status": status}
            )

        return (
            count("audit_write_total", "failure"),
            count("audit_write_total", "success"),
            count("audit_write_operations_total", "failure"),
            sum(
                row.value
                for row in rows
                if row.name == "audit_write_last_failure_timestamp_seconds"
            ),
        )

    before = sample()
    assert not use_case.execute(LogOperationRequest(request_id="fail", module="audit")).success
    failed = sample()
    assert failed[:3] == (before[0] + 1, before[1], before[2] + 1)
    assert failed[3] > 0
    assert use_case.execute(LogOperationRequest(request_id="recover", module="audit")).success
    assert sample() == (failed[0], before[1] + 1, failed[2], failed[3])
    assert repo.save_operation_log.call_count == 2


@pytest.mark.parametrize("source", ["reader", "gauge", "facade"])
def test_projection_failure_hides_stale_samples_until_recovery(monkeypatch, source):
    from apps.audit.infrastructure import metrics

    def scrape():
        return {s.name: s.value for s in _scrape_audit() if s.labels == {"owner": "audit"}}

    monkeypatch.setattr(repository_provider.timezone, "now", lambda: NOW)

    class Reader:
        def get_backlog_snapshot(self, *, as_of: datetime) -> SystemAuditOutboxBacklogSnapshot:
            return replace(_snapshot(), as_of=as_of)

    reader = Reader()
    monkeypatch.setattr(repository_provider, "get_audit_outbox_repository", lambda **kwargs: reader)
    good = scrape()
    assert good["system_audit_outbox_pending"] == 2
    with monkeypatch.context() as patch:
        if source == "reader":
            patch.setattr(reader, "get_backlog_snapshot", Mock(side_effect=RuntimeError))
        elif source == "gauge":
            patch.setattr(
                metrics.system_audit_outbox_failed, "labels", Mock(side_effect=RuntimeError)
            )
        else:
            patch.setattr(
                repository_provider,
                "project_audit_outbox_backlog_metrics",
                Mock(side_effect=RuntimeError),
            )
        for _ in range(2):
            assert scrape() == {"system_audit_outbox_projection_success": 0}
    current = scrape()
    assert current["system_audit_outbox_projection_success"] == 1
    assert current["system_audit_outbox_delivered"] == 4
