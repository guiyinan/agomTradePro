"""Secret-free transport contract for the scheduled renewal adapter."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import cast

import pytest

import apps.audit.infrastructure.system_audit_authority_renewal_executor as renewal_executor


@pytest.mark.parametrize(
    "reason_code",
    [
        "authority_renewal_envelope_consumed",
        "authority_renewal_predecessor_changed",
        "recovery_envelope_consumed",
        "recovery_identity_conflict",
    ],
)
def test_adapter_preserves_only_stable_recovery_blocker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reason_code: str,
) -> None:
    request_path = tmp_path / "renewal.json"
    request_path.touch()
    monkeypatch.setenv("AGOM_SYSTEM_AUDIT_RENEWAL_REQUEST_PATH", str(request_path))

    def call_command(_command: str, **kwargs: object) -> None:
        output = cast(io.StringIO, kwargs["stdout"])
        output.write(
            json.dumps(
                {
                    "outcome": "blocked",
                    "block_reason_code": reason_code,
                    "diagnostic": "secret detail must not escape",
                }
            )
        )

    monkeypatch.setattr(renewal_executor, "call_command", call_command)

    result = renewal_executor.execute_configured_system_audit_authority_renewal()

    assert result == {
        "outcome": "blocked",
        "success": False,
        "stage": "renewal",
        "requested": 1,
        "succeeded": 0,
        "failed": 0,
        "stored": 0,
        "block_reason_code": reason_code,
    }


def test_adapter_redacts_ungoverned_blocked_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    request_path = tmp_path / "renewal.json"
    request_path.touch()
    monkeypatch.setenv("AGOM_SYSTEM_AUDIT_RENEWAL_REQUEST_PATH", str(request_path))

    def call_command(_command: str, **kwargs: object) -> None:
        output = cast(io.StringIO, kwargs["stdout"])
        output.write(
            json.dumps(
                {
                    "outcome": "blocked",
                    "blocked_reason": "database secret token abc123",
                }
            )
        )

    monkeypatch.setattr(renewal_executor, "call_command", call_command)

    result = renewal_executor.execute_configured_system_audit_authority_renewal()

    assert result["block_reason_code"] == "renewal_command_failed"
    assert "abc123" not in json.dumps(result)


@pytest.mark.parametrize(
    "raw",
    [
        '{"outcome":"blocked","outcome":"success"}',
        '{"outcome":"success","profile":{"version":1,"version":2}}',
        '{"outcome":[]}',
        '{"outcome":"success","n":NaN}',
        '{"outcome":"noop","mode":"dry_run"}',
    ],
)
def test_ambiguous_command_json_must_be_reconciled(monkeypatch, tmp_path, raw):
    path = tmp_path / "input.json"
    path.touch()
    monkeypatch.setenv("AGOM_SYSTEM_AUDIT_RENEWAL_REQUEST_PATH", str(path))

    def command(*args, **kwargs):
        kwargs["stdout"].write(raw)

    monkeypatch.setattr(renewal_executor, "call_command", command)
    result = renewal_executor.execute_configured_system_audit_authority_renewal()
    assert result["outcome"] == "blocked"
    assert result["block_reason_code"] == "renewal_result_invalid"
    assert result["counts_unavailable"] is True and result["stored"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"block_reason_code": "renewal_transaction_rejected"},
        {"block_reason_code": "authority_renewal_envelope_consumed", "authority_persisted": True},
        {"block_reason_code": "authority_renewal_envelope_consumed", "runtime_enabled": True},
        {"block_reason_code": "authority_renewal_predecessor_changed", "stored": 1},
        {"block_reason_code": "unknown"},
    ],
)
def test_adapter_cannot_infer_no_write_from_an_ambiguous_block(monkeypatch, tmp_path, change):
    path = tmp_path / "request"
    path.write_text("{}")
    monkeypatch.setenv("AGOM_SYSTEM_AUDIT_RENEWAL_REQUEST_PATH", str(path))

    def command(*args, **kwargs):
        kwargs["stdout"].write(
            json.dumps(
                {
                    "outcome": "blocked",
                    "authority_persisted": False,
                    "runtime_enabled": False,
                    **change,
                }
            )
        )

    monkeypatch.setattr(renewal_executor, "call_command", command)
    result = renewal_executor.execute_configured_system_audit_authority_renewal()
    assert result["outcome"] == "blocked"
    assert result["counts_unavailable"] is True and result["stored"] is None
