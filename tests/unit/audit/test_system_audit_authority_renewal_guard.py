"""Contract tests for the scheduled System Audit authority renewal guard."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from apps.audit.application.system_audit_authority_renewal_guard import (
    SystemAuditAuthorityLease,
    SystemAuditAuthorityRenewalGuardDependencies,
    run_system_audit_authority_renewal_guard,
)

NOW = datetime(2026, 9, 24, 8, 0, tzinfo=UTC)


def test_guard_reports_healthy_authority_without_writing() -> None:
    """A healthy lease is a noop and cannot invoke the renewal writer."""

    calls: list[str] = []
    dependencies = SystemAuditAuthorityRenewalGuardDependencies(
        read_lease=lambda: SystemAuditAuthorityLease(
            mode="required",
            outbox_enabled=True,
            valid_until=NOW + timedelta(days=1),
        ),
        execute_renewal=lambda: calls.append("renew") or {"outcome": "success"},
        publish_alert=lambda *_args: calls.append("alert"),
        clock=lambda: NOW,
    )

    result = run_system_audit_authority_renewal_guard(dependencies)

    assert result["outcome"] == "noop"
    assert result["block_reason_code"] == "authority_window_healthy"
    assert calls == []


def test_guard_blocks_and_alerts_when_runtime_is_disabled() -> None:
    """An explicitly disabled runtime remains operator-controlled."""

    alerts: list[tuple[str, str, dict[str, object]]] = []
    dependencies = SystemAuditAuthorityRenewalGuardDependencies(
        read_lease=lambda: SystemAuditAuthorityLease(
            mode="off",
            outbox_enabled=False,
            valid_until=None,
            reason_code="audit_runtime_disabled",
        ),
        execute_renewal=lambda: {"outcome": "success"},
        publish_alert=lambda level, title, metadata: alerts.append((level, title, metadata)),
        clock=lambda: NOW,
    )

    result = run_system_audit_authority_renewal_guard(dependencies)

    assert result["outcome"] == "blocked"
    assert result["block_reason_code"] == "audit_runtime_disabled"
    assert len(alerts) == 1
    assert alerts[0][0] == "critical"
    assert alerts[0][2]["reason_code"] == "audit_runtime_disabled"


def test_guard_blocks_invalid_renewal_result() -> None:
    """A renewal writer cannot turn an unrecognised payload into success."""

    alerts: list[dict[str, object]] = []
    dependencies = SystemAuditAuthorityRenewalGuardDependencies(
        read_lease=lambda: SystemAuditAuthorityLease(
            mode="required",
            outbox_enabled=True,
            valid_until=NOW + timedelta(minutes=30),
        ),
        execute_renewal=lambda: {"outcome": "unexpected"},
        publish_alert=lambda _level, _title, metadata: alerts.append(metadata),
        clock=lambda: NOW,
        renewal_window=timedelta(hours=1),
    )

    result = run_system_audit_authority_renewal_guard(dependencies)

    assert result["outcome"] == "blocked"
    assert result["block_reason_code"] == "authority_renewal_result_invalid"
    assert alerts[0]["reason_code"] == "authority_renewal_result_invalid"


def test_guard_normalizes_unknown_dynamic_renewal_reason() -> None:
    """An executor cannot publish an ungoverned diagnostic as a reason code."""

    alerts: list[dict[str, object]] = []
    dependencies = SystemAuditAuthorityRenewalGuardDependencies(
        read_lease=lambda: SystemAuditAuthorityLease(
            mode="required",
            outbox_enabled=True,
            valid_until=NOW + timedelta(minutes=30),
        ),
        execute_renewal=lambda: {
            "outcome": "blocked",
            "block_reason_code": "provider timeout: credential detail",
        },
        publish_alert=lambda _level, _title, metadata: alerts.append(metadata),
        clock=lambda: NOW,
        renewal_window=timedelta(hours=1),
    )

    result = run_system_audit_authority_renewal_guard(dependencies)

    assert result["block_reason_code"] == "authority_renewal_rejected"
    assert alerts[0]["reason_code"] == "authority_renewal_rejected"


@pytest.mark.parametrize(
    "reason_code",
    [
        "authority_renewal_envelope_consumed",
        "authority_renewal_predecessor_changed",
        "recovery_envelope_consumed",
        "recovery_identity_conflict",
    ],
)
def test_guard_preserves_envelope_codes_and_alerts_without_details(reason_code: str) -> None:
    """An exhausted or conflicting envelope remains a stable operational blocker."""

    alerts: list[tuple[str, str, dict[str, object]]] = []
    dependencies = SystemAuditAuthorityRenewalGuardDependencies(
        read_lease=lambda: SystemAuditAuthorityLease(
            mode="required",
            outbox_enabled=True,
            valid_until=NOW + timedelta(minutes=30),
        ),
        execute_renewal=lambda: {
            "outcome": "blocked",
            "block_reason_code": reason_code,
        },
        publish_alert=lambda level, title, metadata: alerts.append((level, title, metadata)),
        clock=lambda: NOW,
        renewal_window=timedelta(hours=1),
    )

    result = run_system_audit_authority_renewal_guard(dependencies)

    assert result["outcome"] == "blocked"
    assert result["block_reason_code"] == reason_code
    assert alerts[0][0] == "critical"
    assert alerts[0][2]["reason_code"] == reason_code
    assert "message" in alerts[0][2]
    assert not any("secret" in str(value).lower() for value in alerts[0][2].values())


@pytest.mark.parametrize(
    ("before", "after", "code", "calls"),
    [
        (21601, 21600, "renewal_request_not_found", ["renew", "alert"]),
        (1, 0, "authority_expired_reapproval_required", ["alert"]),
        (1, -1, "authority_expired_reapproval_required", ["alert"]),
        (21601, 21602, "authority_clock_regressed", ["alert"]),
        (1, 2, "authority_clock_regressed", ["alert"]),
    ],
)
def test_guard_uses_the_end_of_the_lease_read(before, after, code, calls):
    seen = []
    until = NOW + timedelta(seconds=before)
    ticks = iter([NOW, until - timedelta(seconds=after)])
    result = run_system_audit_authority_renewal_guard(
        SystemAuditAuthorityRenewalGuardDependencies(
            read_lease=lambda: SystemAuditAuthorityLease("required", True, until),
            execute_renewal=lambda: seen.append("renew")
            or {"outcome": "blocked", "block_reason_code": "renewal_request_not_found"},
            publish_alert=lambda *args: seen.append("alert"),
            clock=lambda: next(ticks),
        )
    )
    assert seen == calls
    assert result["outcome"] == "blocked"
    assert result["block_reason_code"] == code and result["stored"] == 0


@pytest.mark.parametrize("bad", [None, NOW.replace(tzinfo=None), "unavailable"])
def test_invalid_second_clock_never_executes_renewal(bad):
    times = iter([NOW, bad])
    seen = []

    def clock():
        t = next(times)
        if t == "unavailable":
            raise OSError("private clock error")
        return t

    result = run_system_audit_authority_renewal_guard(
        SystemAuditAuthorityRenewalGuardDependencies(
            read_lease=lambda: SystemAuditAuthorityLease(
                "required", True, NOW + timedelta(seconds=20)
            ),
            execute_renewal=lambda: seen.append("renew") or {"outcome": "success"},
            publish_alert=lambda *args: seen.append(args),
            clock=clock,
        )
    )
    assert result["outcome"] == "blocked" and result["stored"] == 0
    assert len(seen) == 1 and seen[0][0] == "critical" and "private" not in str(seen)


def _command_receipt():
    selector = {
        "actor_source_id": "actor:one",
        "actor_source_version": "v2",
        "actor_content_hash": "a" * 64,
        "scope_source_id": "scope:one",
        "scope_source_version": "v2",
        "scope_content_hash": "b" * 64,
    }
    return {
        **selector,
        "selector": {**selector, "scope_schema": "account.owner_tenant_authority.v3"},
        "profile": {
            "profile_id": "profile:two",
            "profile_key": "production",
            "profile_version": 2,
            "snapshot_id": "snapshot:two",
            "snapshot_hash": "c" * 64,
            "changed_keys": [
                "audit.system_event.authority_selector",
                "audit.system_event.mode",
                "audit.system_event.outbox_enabled",
            ],
        },
        "mode": "execute",
        "outcome": "success",
        "authority_persisted": True,
        "runtime_enabled": True,
        "authority_valid_until": (NOW + timedelta(hours=2)).isoformat(),
    }


def _run_receipt(receipt):
    alerts = []
    result = run_system_audit_authority_renewal_guard(
        SystemAuditAuthorityRenewalGuardDependencies(
            read_lease=lambda: SystemAuditAuthorityLease(
                "required", True, NOW + timedelta(minutes=5)
            ),
            execute_renewal=lambda: receipt,
            publish_alert=lambda *args: alerts.append(args),
            clock=lambda: NOW,
        )
    )
    return result, alerts


def test_success_counts_one_bundle_and_keeps_the_old_lease_separate():
    receipt = _command_receipt()
    result, alerts = _run_receipt(receipt)
    assert not alerts and result["outcome"] == "success" and result["success"] is True
    assert [result[k] for k in ("requested", "succeeded", "failed", "stored")] == [1, 1, 0, 1]
    assert result["seconds_remaining"] == 300
    assert result["authority_valid_until"] == receipt["authority_valid_until"]
    assert result["count_unit"] == "authority_bundle"
    assert result["stage"] == "renewal"


@pytest.mark.parametrize(
    "change",
    [
        {"mode": "dry_run"},
        {"authority_persisted": False},
        {"runtime_enabled": False},
        {"runtime_enabled": 1},
        {"outcome": "noop"},
        {"outcome": []},
        {"success": False},
        {"actor_content_hash": "d" * 64},
        {"scope_source_id": "substitute"},
        {"authority_valid_until": "invalid"},
        {"authority_valid_until": "2026-09-26T15:00:00+15:00"},
        {"authority_valid_until": "2026-09-26T15:00:00+08:00:01"},
        {"authority_valid_until": "2026-09-24T10:00:00+07:60"},
        {"authority_valid_until": NOW.replace(tzinfo=None).isoformat()},
        {"selector": {}},
        {"profile": {}},
        {"stored": 0},
        {"diagnostic": "private data"},
    ],
)
def test_ambiguous_renewal_is_not_reported_as_a_commit_or_zero_writes(change):
    result, alerts = _run_receipt({**_command_receipt(), **change})
    assert result["outcome"] == "blocked" and result["success"] is False
    assert result["counts_unavailable"] is True and result["stored"] is None
    assert result["succeeded"] is None and result["failed"] is None
    assert result["block_reason_code"] == "authority_renewal_result_invalid"
    assert len(alerts) == 1 and alerts[0][0] == "critical"
    assert "private" not in str((result, alerts))
    assert "selector" not in result and "profile" not in result


@pytest.mark.parametrize("bad", [None, NOW.replace(tzinfo=None), "unavailable"])
def test_invalid_first_clock_blocks_before_reading_the_lease(bad):
    seen = []

    def clock():
        if bad == "unavailable":
            raise OSError("private clock error")
        return bad

    result = run_system_audit_authority_renewal_guard(
        SystemAuditAuthorityRenewalGuardDependencies(
            read_lease=lambda: seen.append("read"),
            execute_renewal=lambda: seen.append("renew"),
            publish_alert=lambda *args: seen.append(args),
            clock=clock,
        )
    )
    assert result["outcome"] == "blocked" and result["stored"] == 0
    assert result["blocked_reason"] == "authority_clock_unavailable"
    assert len(seen) == 1 and seen[0][0] == "critical" and "private" not in str(seen)
