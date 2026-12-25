from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import apps.audit.management.commands.recover_system_audit_authority as recovery_command
import apps.audit.management.commands.renew_system_audit_authority as renewal_command
from apps.account.domain.account_owner_assignment_actor_authority_source_v3 import (
    root_claim_hash_for_actor_authority_source_v3,
)
from apps.audit.application.system_audit_authority_renewal import (
    RenewSystemAuditAuthority,
    SystemAuditAuthorityRenewalUnavailable,
)
from apps.audit.infrastructure.system_audit_authority_recovery_request import (
    parse_system_audit_authority_recovery_request,
)
from apps.audit.infrastructure.system_audit_authority_renewal_request import (
    parse_system_audit_authority_renewal_request,
)
from tests.unit.account.test_account_owner_assignment_actor_authority_source_v3 import _source
from tests.unit.account.test_owner_tenant_authority_v3 import _authority, _successor


def _request() -> dict[str, object]:
    digest = "a" * 64
    return {
        "database_alias": "default",
        "actor_recorder_service_id": "service:audit-renewer",
        "actor_validity_seconds": 7200,
        "authority_validity_seconds": 7200,
        "minimum_window_seconds": 2100,
        "principal": {
            "principal_id": "principal:fresh",
            "user_id": 1,
            "authentication_context_hash": digest,
            "authenticated_at": "2026-09-23T07:00:00Z",
            "valid_until": "2026-09-23T12:00:00Z",
        },
        "policy": {
            "policy_id": "policy:audit",
            "policy_version": "v1",
            "expected_content_hash": digest,
            "tenant_id": "tenant:agom",
            "owner_id": "owner:admin",
            "account_namespace": "simulated",
            "account_id": "account:1",
        },
        "actor_capture": {
            "source_id": "actor:fresh",
            "source_version": "v1",
            "principal_id": "principal:fresh",
            "user_id": 1,
            "authentication_context_id": "auth:fresh",
            "authentication_context_version": "v1",
            "expected_authentication_context_content_hash": digest,
            "user_source_id": "user:fresh",
            "user_source_version": "v1",
            "expected_user_source_content_hash": digest,
            "rbac_source_id": "rbac:fresh",
            "rbac_source_version": "v1",
            "expected_rbac_source_content_hash": digest,
        },
        "owner_successor": {
            "authority_id": "authority:audit",
            "authority_version": "v3.2",
            "predecessor_version": "v3.1",
            "expected_predecessor_content_hash": digest,
            "assignment_evidence_id": "evidence:audit",
            "assignment_evidence_version": "v5.1",
            "expected_assignment_evidence_content_hash": digest,
        },
        "profile": {
            "environment": "production",
            "actor": "service:audit-renewer",
            "reason": "renew audit authority",
            "release_ref": "test",
            "expected_active_profile_id": None,
            "expected_active_profile_version": None,
            "expected_active_profile_hash": None,
            "expected_active_snapshot_hash": None,
        },
    }


def test_renewal_request_parser_returns_typed_hash_bound_input() -> None:
    parsed = parse_system_audit_authority_renewal_request(
        json.dumps(_request(), separators=(",", ":")).encode()
    )

    assert parsed.database_alias == "default"
    assert parsed.renewal.actor_capture.source_id == "actor:fresh"
    assert parsed.renewal.owner_successor.authority_version == "v3.2"
    assert parsed.renewal.minimum_window.total_seconds() == 2100
    assert parsed.principal.valid_until == datetime(2026, 9, 23, 12, tzinfo=UTC)
    assert parsed.profile.expected_active_profile_version is None


@pytest.mark.parametrize(
    "mutator",
    [
        lambda value: value.pop("profile"),
        lambda value: value["profile"].update({"unexpected": "field"}),
        lambda value: value["actor_capture"].update({"user_id": True}),
        lambda value: value["principal"].update({"valid_until": "2026-09-23T12:00:00"}),
    ],
)
def test_renewal_request_parser_rejects_noncanonical_or_unaware_input(mutator) -> None:
    value = _request()
    mutator(value)

    with pytest.raises(ValueError):
        parse_system_audit_authority_renewal_request(
            json.dumps(value, separators=(",", ":")).encode()
        )


def test_renewal_request_parser_rejects_duplicate_json_keys() -> None:
    payload = json.dumps(_request(), separators=(",", ":"))
    duplicate = payload[:-1] + ',"database_alias":"default"}'

    with pytest.raises(ValueError):
        parse_system_audit_authority_renewal_request(duplicate.encode())


def _recovery_request() -> dict[str, object]:
    return {
        "renewal": _request(),
        "assignment_recovery": {
            "assignment_validity_seconds": 7200,
            "receipt_version": "v5.2",
            "subject_id": "subject:audit:recovery",
            "subject_version": "v5.2",
            "evidence_version": "v5.2",
            "authority_id": "authority:audit:recovery",
            "authority_version": "v3.1",
        },
    }


def _actor_for(scope, *, until=None):
    actor = _source()
    expiry = until or scope.valid_until
    return _source(
        user_id=scope.actor_user_id,
        actor_id=scope.actor_id,
        is_staff=True,
        principal_authenticated_at=scope.approved_at,
        source_recorded_at=scope.approved_at,
        issued_at=scope.approved_at,
        recorded_at=scope.approved_at,
        principal_valid_until=expiry,
        source_valid_until=expiry,
        ttl_valid_until=expiry,
        valid_until=expiry,
        root_claim_hash=root_claim_hash_for_actor_authority_source_v3(
            source_id=actor.source_id,
            principal_id=actor.principal_id,
            user_id=scope.actor_user_id,
            authentication_context_identity_hash=actor.authentication_context_identity_hash,
            actor_id=scope.actor_id,
        ),
    )


@pytest.mark.parametrize("earliest", ["subject", "approval", "actor", "scope"])
@pytest.mark.parametrize("short", [False, True])
def test_renewal_respects_the_assignment_window(short, earliest):
    root = _authority()
    end = root.assignment.valid_until - timedelta(minutes=2)
    if earliest == "approval":
        assignment = replace(
            root.assignment,
            approval_valid_until=end,
            valid_until=end,
            identity_hash="",
            content_hash="",
        )
        root = _authority(assignment)
    scope = _successor(root, valid_until=end if earliest == "scope" else root.valid_until)
    actor = _actor_for(scope, until=end if earliest == "actor" else root.valid_until)
    request = parse_system_audit_authority_renewal_request(json.dumps(_request()).encode())
    expected = scope.assignment.valid_until if earliest == "subject" else end
    remaining = expected - scope.recorded_at
    assert timedelta(0) < remaining < root.valid_until - scope.recorded_at
    renewal = replace(
        request.renewal, minimum_window=remaining + timedelta(microseconds=int(short))
    )
    service = RenewSystemAuditAuthority(
        actor_capture=Mock(execute=Mock(return_value=actor)),
        owner_factory=Mock(build=Mock(return_value=Mock(successor=Mock(return_value=scope)))),
        clock=lambda: scope.recorded_at,
    )
    if short:
        with pytest.raises(SystemAuditAuthorityRenewalUnavailable) as caught:
            service.execute(renewal)
        assert caught.value.reason_code == "authority_window_too_short"
    else:
        result = service.execute(renewal)
        assert result.valid_until == expected
        with pytest.raises(ValueError, match="minimum source validity"):
            replace(result, valid_until=root.valid_until)


def test_recovery_rejects_unexpired_assignment_before_capture(monkeypatch):
    scope = _authority()
    request = parse_system_audit_authority_recovery_request(
        json.dumps(_recovery_request()).encode()
    )
    monkeypatch.setattr(recovery_command.timezone, "now", lambda: scope.recorded_at)
    capture = Mock(side_effect=AssertionError("no capture while V5 is valid"))
    monkeypatch.setattr(recovery_command, "build_account_actor_authority_capture", capture)
    with pytest.raises(ValueError, match="assignment.*expired"):
        recovery_command._execute_recovery(
            request, scope.assignment, preflight_at=scope.recorded_at
        )
    capture.assert_not_called()


@pytest.mark.parametrize(
    "case", ["exact", "short", "different", "future_scope", "future_actor", "late_actor"]
)
def test_recovery_respects_the_assignment_window(monkeypatch, case):
    scope = _authority()
    actor = _actor_for(scope)
    now = scope.recorded_at
    later = now + timedelta(microseconds=1)
    if case == "future_scope":
        scope = replace(scope, recorded_at=later, identity_hash="", content_hash="")
    if case in {"future_actor", "late_actor"}:
        actor = _actor_for(_authority(approved_at=later, recorded_at=later))
    old = replace(
        scope.assignment,
        approval_valid_until=now,
        valid_until=now,
        identity_hash="",
        content_hash="",
    )
    payload = _recovery_request()
    remaining = scope.assignment.valid_until - now
    payload["renewal"]["minimum_window_seconds"] = int(remaining.total_seconds()) + int(
        case == "short"
    )
    if case == "late_actor":
        payload["renewal"]["minimum_window_seconds"] -= 1
    request = parse_system_audit_authority_recovery_request(json.dumps(payload).encode())
    if case == "late_actor":
        # The receipt and subject predate the actor, but approval sees it as current.
        ticks = iter([now, now, now, later, later])
        monkeypatch.setattr(recovery_command, "timezone", SimpleNamespace(now=lambda: next(ticks)))
    else:
        monkeypatch.setattr(recovery_command.timezone, "now", lambda: now)
    monkeypatch.setattr(
        recovery_command,
        "build_account_actor_authority_capture",
        Mock(return_value=Mock(execute=Mock(return_value=actor))),
    )
    for name, field in (
        ("IssueAccountOwnerAssignmentProvenanceReceiptV5", "receipt"),
        ("RegisterAccountOwnerAssignmentSubjectV5", "subject"),
    ):
        writer = Mock()
        writer.execute.side_effect = lambda command, key=field: getattr(command, key)
        monkeypatch.setattr(recovery_command, name, Mock(return_value=writer))
    monkeypatch.setattr(recovery_command, "_load_physical_row_provider", Mock())
    evidence = old if case == "different" else scope.assignment
    monkeypatch.setattr(
        recovery_command,
        "build_account_owner_assignment_evidence_v5_facade",
        Mock(return_value=Mock(approve=Mock(return_value=evidence))),
    )
    monkeypatch.setattr(
        recovery_command,
        "build_owner_tenant_authority_v3_facade",
        Mock(return_value=Mock(issue=Mock(return_value=scope))),
    )
    activate = Mock(return_value={})
    monkeypatch.setattr(recovery_command, "_activate_runtime_successor", activate)
    if case != "exact":
        reason = {
            "different": "different assignment",
            "short": "validity window is too short",
            "future_scope": "not current",
            "future_actor": "not current",
            "late_actor": "not current",
        }[case]
        with pytest.raises(ValueError, match=reason):
            recovery_command._execute_recovery(request, old, preflight_at=now)
        if case in {"future_actor", "late_actor"}:
            recovery_command.IssueAccountOwnerAssignmentProvenanceReceiptV5.assert_not_called()
        activate.assert_not_called()
    else:
        result = recovery_command._execute_recovery(request, old, preflight_at=now)
        assert result["authority_valid_until"] == scope.assignment.valid_until.isoformat()
        activate.assert_called_once()


def test_recovery_request_parser_binds_successor_identities_to_renewal_input() -> None:
    parsed = parse_system_audit_authority_recovery_request(
        json.dumps(_recovery_request(), separators=(",", ":")).encode()
    )

    assert parsed.renewal.renewal.owner_successor.assignment_evidence_id == "evidence:audit"
    assert parsed.assignment_validity_period.total_seconds() == 7200
    assert parsed.receipt_version == "v5.2"
    assert parsed.evidence_version == "v5.2"
    assert parsed.authority_id == "authority:audit:recovery"


@pytest.mark.parametrize(
    "mutator",
    [
        lambda value: value["assignment_recovery"].update({"unexpected": "field"}),
        lambda value: value["assignment_recovery"].update({"assignment_validity_seconds": True}),
        lambda value: value["assignment_recovery"].update(
            {"authority_id": " authority:audit:recovery"}
        ),
    ],
)
def test_recovery_request_parser_rejects_noncanonical_input(mutator) -> None:
    value = _recovery_request()
    mutator(value)

    with pytest.raises(ValueError):
        parse_system_audit_authority_recovery_request(
            json.dumps(value, separators=(",", ":")).encode()
        )


def test_recovery_request_parser_rejects_duplicate_json_keys() -> None:
    payload = json.dumps(_recovery_request(), separators=(",", ":"))
    duplicate = payload[:-1] + ',"renewal":{}}'

    with pytest.raises(ValueError):
        parse_system_audit_authority_recovery_request(duplicate.encode())


class _RejectingCapture:
    """Return an untrusted value to prove the application boundary is closed."""

    def execute(self, command):
        del command
        return object()


class _UnexpectedOwnerFactory:
    """Fail the test if an invalid actor reaches the owner writer."""

    def build(self, actor):
        del actor
        raise AssertionError("owner writer must not run after actor type rejection")


def test_renewal_service_rejects_substituted_actor_before_owner_write() -> None:
    parsed = parse_system_audit_authority_renewal_request(
        json.dumps(_request(), separators=(",", ":")).encode()
    )
    renewal = RenewSystemAuditAuthority(
        actor_capture=_RejectingCapture(),
        owner_factory=_UnexpectedOwnerFactory(),
        clock=lambda: datetime(2026, 9, 23, 7, tzinfo=UTC),
    )

    with pytest.raises(SystemAuditAuthorityRenewalUnavailable) as error:
        renewal.execute(parsed.renewal)
    assert error.value.reason_code == "actor_capture_type_invalid"


def _bound_request() -> dict[str, object]:
    value = _request()
    profile = value["profile"]
    assert type(profile) is dict
    digest = "a" * 64
    profile.update(
        {
            "expected_active_profile_id": "profile:active",
            "expected_active_profile_version": 1,
            "expected_active_profile_hash": digest,
            "expected_active_snapshot_hash": digest,
        }
    )
    return value


class _AuthorityIdentityReader:
    """Expose the existing Authority V3 exact-winner and head read contract."""

    def __init__(self, winner: object | None, head: object | None) -> None:
        self._winner = winner
        self._head = head

    def get_winner(self, **selectors: object) -> object | None:
        del selectors
        return self._winner

    def get_head(self, **selectors: object) -> object | None:
        del selectors
        return self._head


def _install_authority_reader(
    monkeypatch: pytest.MonkeyPatch,
    *,
    winner: object | None = None,
    head: object | None = None,
) -> None:
    monkeypatch.setattr(
        renewal_command,
        "DjangoOwnerTenantAuthorityV3Repository",
        lambda **_kwargs: _AuthorityIdentityReader(winner, head),
    )


@pytest.mark.parametrize(
    ("winner", "head", "expected"),
    [
        (object(), None, "authority_renewal_envelope_consumed"),
        (
            None,
            SimpleNamespace(
                authority=SimpleNamespace(authority_version="v3.1", content_hash="a" * 64)
            ),
            None,
        ),
        (
            None,
            SimpleNamespace(
                authority=SimpleNamespace(authority_version="v3.0", content_hash="a" * 64)
            ),
            "authority_renewal_predecessor_changed",
        ),
        (None, None, "authority_renewal_predecessor_changed"),
    ],
)
def test_renewal_preflight_checks_exact_successor_and_expected_predecessor(
    monkeypatch: pytest.MonkeyPatch,
    winner: object | None,
    head: object | None,
    expected: str | None,
) -> None:
    request = parse_system_audit_authority_renewal_request(
        json.dumps(_request(), separators=(",", ":")).encode()
    )
    _install_authority_reader(monkeypatch, winner=winner, head=head)

    result = renewal_command._preflight_renewal(request)

    assert result.block_reason_code == expected


@pytest.mark.parametrize("execute", [False, True])
def test_consumed_renewal_envelope_blocks_before_actor_capture_or_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    execute: bool,
) -> None:
    request_path = tmp_path / "renewal.json"
    request_path.write_text(json.dumps(_bound_request()), encoding="utf-8")
    _install_authority_reader(monkeypatch, winner=object())
    monkeypatch.setattr(renewal_command, "authority_activation_transaction", nullcontext)
    actor_captures: list[str] = []

    def fail_if_captured(**_kwargs: object) -> None:
        actor_captures.append("capture")
        raise AssertionError("consumed renewal envelope must block before actor capture")

    monkeypatch.setattr(
        renewal_command,
        "build_account_actor_authority_capture",
        fail_if_captured,
    )
    outputs: list[dict[str, object]] = []
    command = renewal_command.Command()
    monkeypatch.setattr(command, "_write", outputs.append)

    command.handle(input=str(request_path), execute=execute)

    assert outputs[0]["outcome"] == "blocked"
    assert outputs[0]["mode"] == ("execute" if execute else "dry_run")
    assert outputs[0]["block_reason_code"] == "authority_renewal_envelope_consumed"
    assert actor_captures == []


@pytest.mark.parametrize("mode", ["renewal", "recovery"])
def test_clock_regression_after_identity_preflight_stops_before_capture(
    monkeypatch, tmp_path, mode
):
    from tests.unit.audit import test_recover_system_audit_authority_command as fixtures

    now = _authority().recorded_at
    preflight = now + timedelta(microseconds=1)
    ticks = iter([preflight, now])
    if mode == "renewal":
        module = renewal_command
        payload = _bound_request()
        _install_authority_reader(
            monkeypatch,
            head=SimpleNamespace(
                authority=SimpleNamespace(authority_version="v3.1", content_hash="a" * 64)
            ),
        )
    else:
        module = recovery_command
        payload = fixtures._recovery_request()
        fixtures._install_readers(monkeypatch)
        monkeypatch.setattr(fixtures._PREDECESSOR, "valid_until", now, raising=False)

    path = tmp_path / "request.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(module, "timezone", SimpleNamespace(now=lambda: next(ticks)))
    monkeypatch.setattr(module, "authority_activation_transaction", nullcontext)
    capture = Mock(side_effect=AssertionError("capture after preflight clock regression"))
    monkeypatch.setattr(
        module, "build_account_actor_authority_capture", Mock(return_value=Mock(execute=capture))
    )
    if mode == "renewal":
        monkeypatch.setattr(module, "_OwnerFactory", Mock())
    outputs = []
    command = module.Command()
    monkeypatch.setattr(command, "_write", outputs.append)
    command.handle(input=str(path), execute=True)
    capture.assert_not_called()
    assert next(ticks, None) is None
    assert outputs[0]["outcome"] == "blocked"
    assert outputs[0]["authority_persisted"] is False
    assert outputs[0]["runtime_enabled"] is False


def test_clock_regression_during_actor_capture_prevents_successor():
    scope = _successor(_authority())
    now = scope.recorded_at
    times = iter([now + timedelta(microseconds=1), now])
    factory = Mock()
    factory.build.side_effect = AssertionError("successor after capture clock regression")
    service = RenewSystemAuditAuthority(
        actor_capture=Mock(execute=Mock(return_value=_actor_for(scope))),
        owner_factory=factory,
        clock=lambda: next(times),
    )
    request = parse_system_audit_authority_renewal_request(json.dumps(_request()).encode())
    with pytest.raises(SystemAuditAuthorityRenewalUnavailable) as caught:
        service.execute(request.renewal)
    assert caught.value.reason_code == "authority_clock_regressed"
    factory.build.assert_not_called()
