"""Infrastructure adapter for the scheduled, hash-bound renewal command."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError

_AUTHORITY_BLOCK_REASONS = frozenset(
    {
        "authority_renewal_envelope_consumed",
        "authority_renewal_predecessor_changed",
    }
)
_RECOVERY_BLOCK_REASONS = frozenset({"recovery_envelope_consumed", "recovery_identity_conflict"})
_PASSTHROUGH_BLOCK_REASONS = _AUTHORITY_BLOCK_REASONS | _RECOVERY_BLOCK_REASONS
_RENEWAL_EXECUTOR_REASONS = (
    frozenset(
        {
            "renewal_command_failed",
            "renewal_request_not_configured",
            "renewal_request_not_found",
            "renewal_request_unavailable",
            "renewal_result_invalid",
        }
    )
    | _PASSTHROUGH_BLOCK_REASONS
)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Refuse duplicate keys anywhere in a command response."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate renewal result key")
    return fields


def _invalid_number(value: str) -> None:
    """Refuse non-JSON number constants."""
    raise ValueError("invalid renewal result number")


def execute_configured_system_audit_authority_renewal() -> dict[str, object]:
    """Execute the configured renewal envelope through the existing command.

    The request file is intentionally host/container supplied.  It contains
    selectors and predecessor hashes, never credentials.  If it is absent,
    the scheduled guard reports a blocked outcome; it never invents a request
    or reuses an expired approval.
    """

    raw_path = os.environ.get("AGOM_SYSTEM_AUDIT_RENEWAL_REQUEST_PATH", "").strip()
    if not raw_path:
        return _blocked("renewal_request_not_configured")
    path = Path(raw_path)
    try:
        if not path.is_file():
            return _blocked("renewal_request_not_found")
    except OSError:
        return _blocked("renewal_request_unavailable")
    output = io.StringIO()
    errors = io.StringIO()
    try:
        call_command(
            "renew_system_audit_authority",
            input=str(path),
            execute=True,
            stdout=output,
            stderr=errors,
        )
    except (CommandError, OSError, TypeError, ValueError):
        return _blocked("renewal_command_failed", uncertain=True)
    try:
        payload = json.loads(
            output.getvalue(), object_pairs_hook=_unique_fields, parse_constant=_invalid_number
        )
    except (TypeError, ValueError, RecursionError):
        return _blocked("renewal_result_invalid")
    if type(payload) is not dict:
        return _blocked("renewal_result_invalid")
    outcome = payload.get("outcome")
    if type(outcome) is not str or outcome not in {"success", "blocked", "failed"}:
        return _blocked("renewal_result_invalid")
    if outcome == "blocked":
        reason_code = (
            payload.get("block_reason_code")
            or payload.get("blocked_reason")
            or payload.get("reason_code")
        )
        if payload.get("counts_unavailable") is True:
            return _blocked("renewal_command_failed", uncertain=True)
        if (
            payload.get("authority_persisted", False) is not False
            or payload.get("runtime_enabled", False) is not False
            or payload.get("counts_unavailable", False) is not False
            or payload.get("success", False) is not False
            or payload.get("stored", 0) != 0
            or payload.get("succeeded", 0) != 0
        ):
            return _blocked("renewal_result_invalid")
        if type(reason_code) is str and reason_code in _PASSTHROUGH_BLOCK_REASONS:
            return _blocked(reason_code)
        # A transaction rejection can include errors raised by post-commit callbacks.
        confirmed_rejection = (
            payload.get("mode") == "execute"
            and payload.get("counts_unavailable") is False
            and payload.get("authority_persisted") is False
            and payload.get("runtime_enabled") is False
        )
        return _blocked("renewal_command_failed", uncertain=not confirmed_rejection)
    return {str(key): value for key, value in payload.items()}


def _blocked(reason_code: str, *, uncertain: bool = False) -> dict[str, object]:
    """Return a redacted blocked task payload."""

    stable_reason_code = (
        reason_code if reason_code in _RENEWAL_EXECUTOR_REASONS else "renewal_result_invalid"
    )

    result: dict[str, object] = {
        "outcome": "blocked",
        "success": False,
        "stage": "renewal",
        "requested": 1,
        "succeeded": 0,
        "failed": 0,
        "stored": 0,
        "block_reason_code": stable_reason_code,
    }
    if uncertain or stable_reason_code == "renewal_result_invalid":
        result.update(counts_unavailable=True, succeeded=None, failed=None, stored=None)
    return result


__all__ = ["execute_configured_system_audit_authority_renewal"]
