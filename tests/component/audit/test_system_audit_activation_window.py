"""Authority activation must still meet the requested window when configuration returns."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.contrib.auth.models import Group
from django.db import transaction

from apps.audit.application.system_audit_authority_renewal_guard import (
    SystemAuditAuthorityLease,
    SystemAuditAuthorityRenewalGuardDependencies,
    run_system_audit_authority_renewal_guard,
)
from apps.audit.infrastructure.system_audit_authority_renewal_executor import (
    execute_configured_system_audit_authority_renewal,
)
from apps.audit.management.commands import recover_system_audit_authority as recovery
from apps.audit.management.commands import renew_system_audit_authority as renewal
from tests.unit.account.test_owner_tenant_authority_v3 import _authority, _successor
from tests.unit.audit.test_system_audit_authority_renewal import (
    _actor_for,
    _bound_request,
    _recovery_request,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(params=["renewal", "recovery"])
def activation(request, monkeypatch, tmp_path):
    """Use real command parsing, domain objects and commit, with synthetic writer ports."""
    is_recovery = request.param == "recovery"
    command_module = recovery if is_recovery else renewal
    root = _authority()
    scope = root if is_recovery else _successor(root)
    actor = _actor_for(scope)
    now = scope.recorded_at
    clock = SimpleNamespace(now=lambda: now)
    monkeypatch.setattr(command_module, "timezone", clock)
    payload = _bound_request()
    window = scope.assignment.valid_until - now - timedelta(seconds=1)
    assert window > timedelta(0) and window.microseconds == 0
    payload["minimum_window_seconds"] = int(window.total_seconds())
    if is_recovery:
        old = replace(
            scope.assignment,
            approval_valid_until=now,
            valid_until=now,
            identity_hash="",
            content_hash="",
        )
        payload = {**_recovery_request(), "renewal": payload}
        monkeypatch.setattr(
            recovery, "_preflight_recovery", lambda _: recovery._RecoveryPreflight(old, None, now)
        )
        for name, field in (
            ("IssueAccountOwnerAssignmentProvenanceReceiptV5", "receipt"),
            ("RegisterAccountOwnerAssignmentSubjectV5", "subject"),
        ):
            writer = Mock()
            writer.execute.side_effect = lambda command, key=field: getattr(command, key)
            monkeypatch.setattr(recovery, name, Mock(return_value=writer))
        monkeypatch.setattr(recovery, "_load_physical_row_provider", Mock())
        monkeypatch.setattr(
            recovery,
            "build_account_owner_assignment_evidence_v5_facade",
            Mock(return_value=Mock(approve=Mock(return_value=scope.assignment))),
        )
        monkeypatch.setattr(
            recovery,
            "build_owner_tenant_authority_v3_facade",
            Mock(return_value=Mock(issue=Mock(return_value=scope))),
        )
    else:
        monkeypatch.setattr(
            renewal, "_preflight_renewal", lambda _: renewal._RenewalPreflight(None, now)
        )
        monkeypatch.setattr(
            renewal,
            "_OwnerFactory",
            Mock(
                return_value=Mock(build=Mock(return_value=Mock(successor=Mock(return_value=scope))))
            ),
        )

    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    events = []
    results = []

    def capture(_command):
        events.append("capture")
        Group.objects.create(name="test-capture")
        return actor

    def activate(_request, _selector):
        events.append("activate")
        Group.objects.create(name="test-activation")
        transaction.on_commit(lambda: events.append("committed"))
        if state.rollback:
            transaction.set_rollback(True)
        clock.now = lambda: state.after
        if state.callback_error:

            def fail_after_commit():
                raise OSError("private callback error")

            transaction.on_commit(fail_after_commit)
        return {
            "profile_id": "profile:2",
            "profile_version": 2,
            "profile_key": "production",
            "snapshot_id": "snapshot:two",
            "snapshot_hash": "c" * 64,
            "changed_keys": [
                "audit.system_event.authority_selector",
                "audit.system_event.mode",
                "audit.system_event.outbox_enabled",
            ],
        }

    monkeypatch.setattr(
        command_module,
        "build_account_actor_authority_capture",
        Mock(return_value=Mock(execute=capture)),
    )
    monkeypatch.setattr(command_module, "_activate_runtime_successor", activate)
    cmd = command_module.Command()
    monkeypatch.setattr(cmd, "_write", results.append)

    def execute():
        cmd.handle(input=str(path), execute=True)
        assert len(results) == 1
        return results[0]

    state = SimpleNamespace(
        execute=execute,
        path=path,
        after=now,
        events=events,
        rollback=False,
        callback_error=False,
        expiry=scope.assignment.valid_until,
    )
    return state


@pytest.mark.parametrize("elapsed", ["exact", "short", "expired", "reversed", "naive", "rollback"])
def test_after_activation_the_entire_minimum_window_must_remain(activation, elapsed):
    now = activation.after
    activation.after = {
        "exact": now + timedelta(seconds=1),
        "short": now + timedelta(seconds=1, microseconds=1),
        "expired": activation.expiry,
        "reversed": now - timedelta(microseconds=1),
        "naive": now.replace(tzinfo=None),
        "rollback": now,
    }[elapsed]
    activation.rollback = elapsed == "rollback"
    result = activation.execute()
    if elapsed == "exact":
        assert result["outcome"] == "success"
        assert result["authority_valid_until"] == activation.expiry.isoformat()
        assert activation.events == ["capture", "activate", "committed"]
        assert Group.objects.filter(name__in=["test-capture", "test-activation"]).count() == 2
    else:
        assert result["outcome"] == "blocked"
        assert result["authority_persisted"] is False
        assert result["runtime_enabled"] is False
        assert result["counts_unavailable"] is False
        assert "selector" not in result and "profile" not in result
        assert activation.events == ["capture", "activate"]
        assert not Group.objects.filter(name__in=["test-capture", "test-activation"]).exists()


@pytest.mark.parametrize("outer", ["managed", "manual"])
def test_command_cannot_report_success_inside_an_uncommitted_parent(activation, outer):
    if outer == "managed":
        with transaction.atomic():
            result = activation.execute()
            transaction.set_rollback(True)
    else:
        transaction.set_autocommit(False)
        try:
            result = activation.execute()
        finally:
            transaction.rollback()
            transaction.set_autocommit(True)
    assert result["outcome"] == "blocked"
    assert activation.events == []


@pytest.mark.parametrize("activation", ["renewal"], indirect=True)
def test_guard_blocks_late_activation_without_stored_output(activation, monkeypatch):
    """The scheduled adapter must not advertise a rolled-back lease or leak its selector."""
    now = activation.after
    activation.after = now + timedelta(seconds=1, microseconds=1)
    monkeypatch.setenv("AGOM_SYSTEM_AUDIT_RENEWAL_REQUEST_PATH", str(activation.path))
    alerts = []
    result = run_system_audit_authority_renewal_guard(
        SystemAuditAuthorityRenewalGuardDependencies(
            clock=lambda: now,
            read_lease=lambda: SystemAuditAuthorityLease(
                mode="required", outbox_enabled=True, valid_until=now + timedelta(minutes=30)
            ),
            execute_renewal=execute_configured_system_audit_authority_renewal,
            publish_alert=lambda level, title, metadata: alerts.append((level, metadata)),
        )
    )
    assert activation.events == ["capture", "activate"]
    assert result["outcome"] == "blocked" and result["stored"] == 0
    assert result["block_reason_code"] == "renewal_command_failed"
    assert "selector" not in result and "profile" not in result
    assert len(alerts) == 1 and alerts[0][0] == "critical"
    assert alerts[0][1]["reason_code"] == "renewal_command_failed"
    assert not Group.objects.filter(name__in=["test-capture", "test-activation"]).exists()


def _scheduled(activation, monkeypatch):
    from apps.audit.application import system_audit_authority_renewal_guard as guard
    from apps.audit.application.tasks import system_audit_authority_renewal_guard_task
    from apps.task_monitor.application.dtos import project_task_business_result

    now = activation.after
    alerts = []
    monkeypatch.setenv("AGOM_SYSTEM_AUDIT_RENEWAL_REQUEST_PATH", str(activation.path))
    deps = SystemAuditAuthorityRenewalGuardDependencies(
        clock=lambda: now,
        read_lease=lambda: SystemAuditAuthorityLease("required", True, now + timedelta(minutes=30)),
        execute_renewal=execute_configured_system_audit_authority_renewal,
        publish_alert=lambda *args: alerts.append(args),
    )
    monkeypatch.setattr(guard, "_default_dependencies", lambda: deps)
    result = system_audit_authority_renewal_guard_task.run()
    assert activation.events == ["capture", "activate", "committed"]
    assert Group.objects.filter(name__in=["test-capture", "test-activation"]).count() == 2
    return result, alerts, project_task_business_result(str(result))


@pytest.mark.parametrize("activation", ["renewal"], indirect=True)
def test_guard_reports_committed_authority_bundle(activation, monkeypatch):
    """Exercise command serialization and Task Monitor against a committed fixture."""
    result, alerts, view = _scheduled(activation, monkeypatch)
    assert not alerts and result["success"] is True
    assert result["authority_valid_until"] == activation.expiry.isoformat()
    assert view.outcome == "success" and view.business_success is True
    assert view.count_unit == "authority_bundle"
    assert (view.requested, view.succeeded, view.failed, view.stored) == (1, 1, 0, 1)


@pytest.mark.parametrize("activation", ["renewal"], indirect=True)
@pytest.mark.parametrize("failure", ["callback", "response"])
def test_lost_confirmation_is_not_zero_writes(activation, monkeypatch, failure):
    """Even a blocked command may have committed before a callback failed."""
    from apps.audit.infrastructure import system_audit_authority_renewal_executor as executor

    if failure == "callback":
        activation.callback_error = True
    else:
        call = executor.call_command

        def lose_response(*args, **kwargs):
            call(*args, **kwargs)
            raise OSError("private lost response")

        monkeypatch.setattr(executor, "call_command", lose_response)
    result, alerts, view = _scheduled(activation, monkeypatch)
    assert len(alerts) == 1 and "private" not in str((result, alerts))
    assert view.outcome == "blocked" and view.business_success is False
    assert view.blocked_reason == result["block_reason_code"] == "renewal_command_failed"
    assert view.counts_unavailable is True
    assert (view.requested, view.succeeded, view.failed, view.stored) == (1, None, None, None)


def test_commands_do_not_deny_persistence_after_commit_error(activation):
    """Both operators must reconcile rather than reporting a definitive negative."""
    activation.callback_error = True
    result = activation.execute()
    assert activation.events == ["capture", "activate", "committed"]
    assert Group.objects.filter(name__in=["test-capture", "test-activation"]).count() == 2
    assert result["outcome"] == "blocked"
    assert result["authority_persisted"] is None
    assert result["runtime_enabled"] is None
    assert result["counts_unavailable"] is True
    assert "selector" not in result and "profile" not in result and "private" not in str(result)
