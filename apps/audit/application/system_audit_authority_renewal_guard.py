"""Scheduled guard for the scoped System Audit authority lease.

The guard closes the operational gap between the append-only renewal command
and the Celery scheduler.  It never manufactures approval evidence: a
renewal is attempted only through the configured, hash-bound renewal request
executor.  Missing, stale, or rejected evidence remains a visible blocked
outcome and keeps the decision path fail-closed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone

from apps.audit.application.system_audit_authority_provider import (
    SystemAuditAuthorityBundleSelector,
)
from apps.audit.application.system_audit_authority_schema import SYSTEM_AUDIT_SCOPE_SCHEMA_V3
from shared.domain.task_outcomes import TaskBusinessOutcome

AUTHORITY_RENEWAL_GUARD_TASK_NAME = (
    "apps.audit.application.tasks.system_audit_authority_renewal_guard_task"
)
DEFAULT_RENEWAL_WINDOW = timedelta(hours=6)
_STABLE_REASON_CODES = frozenset(
    {
        "audit_runtime_disabled",
        "authority_expired_reapproval_required",
        "authority_clock_regressed",
        "authority_clock_unavailable",
        "authority_lease_invalid",
        "authority_lease_unavailable",
        "authority_readers_invalid",
        "authority_renewal_envelope_consumed",
        "authority_renewal_failed",
        "authority_renewal_predecessor_changed",
        "authority_renewal_rejected",
        "authority_renewal_result_invalid",
        "authority_selector_invalid",
        "authority_unavailable",
        "authority_validity_missing",
        "authority_window_healthy",
        "renewal_command_failed",
        "renewal_request_not_configured",
        "renewal_request_not_found",
        "renewal_request_unavailable",
        "renewal_result_invalid",
        "recovery_envelope_consumed",
        "recovery_identity_conflict",
    }
)


@dataclass(frozen=True, slots=True)
class SystemAuditAuthorityLease:
    """Read-only projection of the configured audit authority lease."""

    mode: str
    outbox_enabled: bool
    valid_until: datetime | None
    reason_code: str | None = None

    def __post_init__(self) -> None:
        """Reject an unbounded lease projection at the application boundary."""

        if self.mode not in {"off", "shadow", "required"}:
            raise ValueError("audit authority lease mode is invalid")
        if type(self.outbox_enabled) is not bool:
            raise TypeError("audit authority lease outbox flag must be boolean")
        if self.valid_until is not None and (
            type(self.valid_until) is not datetime
            or self.valid_until.tzinfo is None
            or self.valid_until.utcoffset() is None
        ):
            raise ValueError("audit authority lease validity must be timezone-aware")
        if self.reason_code is not None and (
            type(self.reason_code) is not str
            or not self.reason_code
            or len(self.reason_code) > 64
            or any(
                character not in "abcdefghijklmnopqrstuvwxyz0123456789_"
                for character in self.reason_code
            )
        ):
            raise ValueError("audit authority lease reason is invalid")


LeaseReader = Callable[[], SystemAuditAuthorityLease]
RenewalExecutor = Callable[[], dict[str, object]]
AlertPublisher = Callable[[str, str, dict[str, Any]], None]


@dataclass(frozen=True, slots=True)
class SystemAuditAuthorityRenewalGuardDependencies:
    """Injected ports used by the scheduled renewal guard."""

    read_lease: LeaseReader
    execute_renewal: RenewalExecutor
    publish_alert: AlertPublisher
    clock: Callable[[], datetime] = timezone.now
    renewal_window: timedelta = DEFAULT_RENEWAL_WINDOW

    def __post_init__(self) -> None:
        """Validate clocks and the bounded renewal window once at composition."""

        if not callable(self.read_lease) or not callable(self.execute_renewal):
            raise TypeError("renewal guard readers and executor must be callable")
        if not callable(self.publish_alert) or not callable(self.clock):
            raise TypeError("renewal guard alert and clock ports must be callable")
        if type(self.renewal_window) is not timedelta or self.renewal_window <= timedelta(0):
            raise ValueError("renewal guard window must be positive")


def _counters(
    *, outcome: str, reason_code: str | None = None, seconds_remaining: float | None = None
) -> dict[str, object]:
    """Return the common Celery business-outcome counters."""

    result: dict[str, object] = {
        "outcome": outcome,
        "success": outcome in {TaskBusinessOutcome.SUCCESS.value, TaskBusinessOutcome.NOOP.value},
        "stage": (
            "complete"
            if outcome in {TaskBusinessOutcome.SUCCESS.value, TaskBusinessOutcome.NOOP.value}
            else "authority"
        ),
        "requested": 1,
        "succeeded": 1 if outcome == TaskBusinessOutcome.SUCCESS.value else 0,
        "failed": 1 if outcome == TaskBusinessOutcome.FAILED.value else 0,
        "stored": 1 if outcome == TaskBusinessOutcome.SUCCESS.value else 0,
        "count_unit": "authority_bundle",
    }
    if reason_code is not None:
        result["block_reason_code"] = _stable_reason_code(reason_code)
        if outcome == TaskBusinessOutcome.BLOCKED.value:
            result["blocked_reason"] = result["block_reason_code"]
    if seconds_remaining is not None:
        result["seconds_remaining"] = max(0.0, seconds_remaining)
    return result


def _blocked(
    dependencies: SystemAuditAuthorityRenewalGuardDependencies,
    *,
    reason_code: str,
    message: str,
    metadata: dict[str, Any],
    uncertain: bool = False,
) -> dict[str, object]:
    """Publish one deduplicated operational alert and return a blocked result."""

    stable_reason_code = _stable_reason_code(reason_code)
    dependencies.publish_alert(
        "critical",
        "System Audit authority renewal blocked",
        {"reason_code": stable_reason_code, **metadata, "message": message},
    )
    result = _counters(outcome=TaskBusinessOutcome.BLOCKED.value, reason_code=stable_reason_code)
    if uncertain:
        result.update(counts_unavailable=True, succeeded=None, failed=None, stored=None)
    return result


def _stable_reason_code(reason_code: object) -> str:
    """Map ungoverned dynamic reasons to one stable fail-closed code."""

    if isinstance(reason_code, str) and reason_code in _STABLE_REASON_CODES:
        return reason_code
    return "authority_renewal_rejected"


def _confirmed_bundle(result: dict[str, object], observed_at: datetime) -> bool:
    """Check the execute command's receipt, without inferring live authority from it."""
    selector = result.get("selector")
    profile = result.get("profile")
    expiry = result.get("authority_valid_until")
    if (
        result.get("mode") != "execute"
        or result.get("authority_persisted") is not True
        or result.get("runtime_enabled") is not True
        or type(selector) is not dict
        or type(profile) is not dict
        or type(expiry) is not str
        or selector.get("scope_schema") != SYSTEM_AUDIT_SCOPE_SCHEMA_V3
    ):
        return False
    try:
        SystemAuditAuthorityBundleSelector(**selector)
        until = datetime.fromisoformat(expiry)
    except (TypeError, ValueError, OverflowError):
        return False
    offset = until.utcoffset()
    if (
        offset is None
        or abs(offset) > timedelta(hours=14)
        or offset % timedelta(minutes=1)
        or until.isoformat() != expiry
        or until <= observed_at
    ):
        return False
    identity = set(selector) - {"scope_schema"}
    if set(result) != identity | {
        "mode",
        "outcome",
        "authority_persisted",
        "runtime_enabled",
        "selector",
        "profile",
        "authority_valid_until",
    } or any(result[key] != selector[key] for key in identity):
        return False
    version = profile.get("profile_version")
    digest = profile.get("snapshot_hash")
    return (
        set(profile)
        == {
            "profile_version",
            "profile_key",
            "profile_id",
            "snapshot_hash",
            "snapshot_id",
            "changed_keys",
        }
        and type(version) is int
        and version > 0
        and all(
            type(profile[k]) is str and profile[k].strip()
            for k in ("profile_key", "profile_id", "snapshot_id")
        )
        and type(digest) is str
        and len(digest) == 64
        and all(c in "0123456789abcdef" for c in digest)
        and profile["changed_keys"]
        == [
            "audit.system_event.authority_selector",
            "audit.system_event.mode",
            "audit.system_event.outbox_enabled",
        ]
    )


def _read_clock(clock: Callable[[], datetime]) -> datetime | None:
    try:
        value = clock()
        if type(value) is datetime and value.tzinfo is not None and value.utcoffset() is not None:
            return value
    except Exception:
        return None
    return None


def run_system_audit_authority_renewal_guard(
    dependencies: SystemAuditAuthorityRenewalGuardDependencies | None = None,
) -> dict[str, object]:
    """Renew a bounded authority before expiry or publish a stable blocker.

    The configured executor is the only component allowed to perform a write.
    A healthy lease is a ``noop``; a renewal result is passed through only
    after its outcome is checked.  Exceptions are converted into a redacted
    blocked result so the scheduler cannot report a false success.
    """

    active = dependencies or _default_dependencies()
    now = _read_clock(active.clock)
    if now is None:
        return _blocked(
            active,
            reason_code="authority_clock_unavailable",
            message="无法核实服务器时间，未读取租约或执行续期。",
            metadata={},
        )
    try:
        lease = active.read_lease()
    except Exception:
        return _blocked(
            active,
            reason_code="authority_lease_unavailable",
            message="无法读取审计授权租约，已阻止受保护数据写入。",
            metadata={},
        )
    if type(lease) is not SystemAuditAuthorityLease:
        return _blocked(
            active,
            reason_code="authority_lease_invalid",
            message="审计授权租约返回类型无效，已阻止受保护数据写入。",
            metadata={},
        )
    if lease.reason_code is not None:
        return _blocked(
            active,
            reason_code=lease.reason_code,
            message="审计授权租约不可用，未执行任何行情或审计写入。",
            metadata={"mode": lease.mode, "outbox_enabled": lease.outbox_enabled},
        )
    if lease.mode != "required" or not lease.outbox_enabled:
        return _blocked(
            active,
            reason_code="audit_runtime_disabled",
            message="审计运行时未处于 required/outbox 模式，未自动放行数据写入。",
            metadata={"mode": lease.mode, "outbox_enabled": lease.outbox_enabled},
        )
    if lease.valid_until is None:
        return _blocked(
            active,
            reason_code="authority_validity_missing",
            message="审计授权没有有效期，未自动放行数据写入。",
            metadata={},
        )
    checked_at = _read_clock(active.clock)
    if checked_at is None:
        return _blocked(
            active,
            reason_code="authority_clock_unavailable",
            message="读取租约后无法核实服务器时间，未执行续期。",
            metadata={},
        )
    if checked_at < now:
        return _blocked(
            active,
            reason_code="authority_clock_regressed",
            message="读取租约期间时钟回拨，未执行续期。",
            metadata={},
        )
    remaining = (lease.valid_until - checked_at).total_seconds()
    if remaining <= 0:
        return _blocked(
            active,
            reason_code="authority_expired_reapproval_required",
            message="底层审批凭据已过期，需要新的负责人审批证据后才能恢复。",
            metadata={"valid_until": lease.valid_until.isoformat()},
        )
    if lease.valid_until - checked_at > active.renewal_window:
        return _counters(
            outcome=TaskBusinessOutcome.NOOP.value,
            reason_code="authority_window_healthy",
            seconds_remaining=remaining,
        )
    try:
        result = active.execute_renewal()
    except Exception:
        return _blocked(
            active,
            reason_code="authority_renewal_failed",
            message="自动续期执行异常，须独立核对写入结果。",
            uncertain=True,
            metadata={"seconds_remaining": max(0.0, remaining)},
        )
    outcome = result.get("outcome") if type(result) is dict else None
    if (
        type(outcome) is not str
        or outcome not in {"success", "blocked", "failed"}
        or (outcome == "success" and not _confirmed_bundle(result, checked_at))
    ):
        return _blocked(
            active,
            reason_code="authority_renewal_result_invalid",
            message="自动续期回执无效，须独立核对写入结果。",
            uncertain=True,
            metadata={"seconds_remaining": max(0.0, remaining)},
        )
    if outcome == TaskBusinessOutcome.SUCCESS.value:
        counts = _counters(outcome=outcome, seconds_remaining=remaining)
        return {**result, **counts, "stage": "renewal"}
    reason_code = result.get("block_reason_code") or result.get("reason_code")
    if type(reason_code) is not str or not reason_code:
        reason_code = "authority_renewal_rejected"
    if reason_code in {
        "authority_renewal_envelope_consumed",
        "authority_renewal_predecessor_changed",
    }:
        message = "自动续期请求的授权身份或前序版本已变化，已保持阻断。"
    elif reason_code == "recovery_envelope_consumed":
        message = "恢复请求的目标身份已被使用，已保持阻断。"
    elif reason_code == "recovery_identity_conflict":
        message = "恢复请求与已登记身份冲突，已保持阻断。"
    else:
        message = "自动续期未获得有效的底层审批证据，已保持阻断。"
    uncertain = (
        result.get("counts_unavailable", False) is not False
        or outcome == "failed"
        or result.get("success", False) is not False
        or result.get("authority_persisted", False) is not False
        or result.get("runtime_enabled", False) is not False
        or result.get("stored", 0) != 0
        or result.get("succeeded", 0) != 0
    )
    if uncertain:
        message = "自动续期结果未确认，须独立核对持久记录。"
    return _blocked(
        active,
        reason_code=reason_code,
        message=message,
        uncertain=uncertain,
        metadata={"seconds_remaining": max(0.0, remaining)},
    )


def _default_dependencies() -> SystemAuditAuthorityRenewalGuardDependencies:
    """Compose the scheduled guard at the infrastructure boundary."""

    from apps.audit.application.repository_provider import (
        get_system_audit_authority_renewal_guard_dependencies,
    )

    dependencies = get_system_audit_authority_renewal_guard_dependencies()
    if not isinstance(dependencies, SystemAuditAuthorityRenewalGuardDependencies):
        raise TypeError("authority renewal guard composition is invalid")
    return dependencies


__all__ = [
    "AUTHORITY_RENEWAL_GUARD_TASK_NAME",
    "DEFAULT_RENEWAL_WINDOW",
    "SystemAuditAuthorityLease",
    "SystemAuditAuthorityRenewalGuardDependencies",
    "run_system_audit_authority_renewal_guard",
]
