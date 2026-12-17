"""Exercise the real Risk Center and Research compositions on isolated ledgers."""

from __future__ import annotations

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from importlib import import_module
from io import StringIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, connections

from apps.research.infrastructure.r7_sample_policy_models import (
    R7SamplePolicyApprovalReceiptModel,
    R7SamplePolicyModel,
)
from apps.risk_center.infrastructure.models import StressScenarioRevisionModel
from apps.risk_center.infrastructure.scenario_governance_models import ScenarioGovernanceAuditModel

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("owners")]
CHOICE = Path("docs/business/strategy-research/strat-01-selection-2026-12-16.json")
NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)


@pytest.fixture
def owners() -> Iterator[None]:
    seed = import_module("apps.risk_center.migrations.0004_seed_legacy_stress_scenarios")
    if not StressScenarioRevisionModel.objects.exists():
        seed.seed_legacy_scenarios(apps, None)
    for name in ("proposer", "reviewer", "outsider"):
        get_user_model().objects.create_user(
            username=name,
            password="local-test",
            is_active=True,
            is_staff=name != "outsider",
            is_superuser=False,
        )
    permission, _ = Permission.objects.get_or_create(
        content_type=ContentType.objects.get_for_model(ScenarioGovernanceAuditModel),
        codename="add_scenariogovernanceauditmodel",
        defaults={"name": "Add scenario audit"},
    )
    for user in get_user_model().objects.filter(username__in=("proposer", "reviewer")):
        user.user_permissions.add(permission)
    with patch("django.utils.timezone.now", return_value=NOW):
        yield


def invoke(*args: str, actor: str = "reviewer", password: str = "local-test") -> dict[str, str]:
    output = StringIO()
    with patch("getpass.getpass", return_value=password):
        call_command("register_r7_sample_policy", *args, "--username", actor, stdout=output)
    return json.loads(output.getvalue())


def proposal() -> tuple[str, str]:
    digest = invoke("--selection", str(CHOICE))["fingerprint"]
    request = invoke("--selection", str(CHOICE), "--propose", "--confirm", digest, actor="proposer")
    return request["proposal_id"], digest


def approval() -> tuple[str, str]:
    request, digest = proposal()
    grant = invoke("--approve", request, "--confirm", digest)
    assert invoke("--approve", request, "--confirm", digest) == grant
    return grant["authorization_id"], digest


def test_approved_registration_and_replay_without_forecast_or_outcome() -> None:
    aid, digest = approval()
    assert invoke("--inspect", aid)["fingerprint"] == digest
    assert R7SamplePolicyModel.objects.count() == 0
    result = invoke("--register", aid, "--confirm", digest)
    assert result == invoke("--register", aid, "--confirm", digest)
    assert R7SamplePolicyApprovalReceiptModel.objects.count() == 1
    policy = R7SamplePolicyModel.objects.get()
    assert policy.content_hash == result["content_hash"]
    assert policy.research_only and policy.must_not_execute and policy.must_not_use_for_decision
    assert ScenarioGovernanceAuditModel.objects.count() == 2


def test_dry_run_rejects_drift_and_never_issues_approval(tmp_path: Path) -> None:
    digest = invoke("--selection", str(CHOICE))["fingerprint"]
    assert len(digest) == 64
    payload = json.loads(CHOICE.read_bytes())
    payload["choices"]["R7"]["selection"]["draft_policy_parameters"][
        "minimum_forecasts_per_revision"
    ] = 1
    path = tmp_path / "altered.json"
    path.write_text(json.dumps(payload), "utf8")
    with pytest.raises(CommandError):
        invoke("--selection", str(path), "--propose", "--confirm", digest)
    with pytest.raises(CommandError):
        invoke("--selection", str(CHOICE), "--propose", "--confirm", "0" * 64)
    assert not ScenarioGovernanceAuditModel.objects.exists()


def test_approval_requires_separate_authenticated_staff() -> None:
    request, digest = proposal()
    for who, secret in (
        ("proposer", "local-test"),
        ("reviewer", "bad"),
        ("outsider", "local-test"),
    ):
        with pytest.raises(CommandError):
            invoke("--approve", request, "--confirm", digest, actor=who, password=secret)
    with pytest.raises(CommandError):
        invoke("--register", request, "--confirm", digest)
    assert ScenarioGovernanceAuditModel.objects.count() == 1
    assert not R7SamplePolicyModel.objects.exists()


@pytest.mark.parametrize(
    "change", ["inactive", "wrong_staff", "revision", "grant", "proposal", "expired", "bad_confirm"]
)
def test_owner_drift_keeps_both_ledgers_empty(change: str) -> None:
    aid, digest = approval()
    actor = "reviewer"
    if change == "inactive":
        get_user_model().objects.filter(username="reviewer").update(is_active=False)
    elif change == "wrong_staff":
        actor = "proposer"
    elif change == "revision":
        scenario = json.loads(CHOICE.read_bytes())["choices"]["R7"]["selection"]["scenario"]
        assert (
            StressScenarioRevisionModel.objects.filter(pk=scenario["revision_id"]).update(
                status="superseded"
            )
            == 1
        )
    elif change == "grant":
        ScenarioGovernanceAuditModel.objects.filter(pk=aid).update(details={})
    elif change == "proposal":
        ScenarioGovernanceAuditModel.objects.exclude(pk=aid).update(actor_id="user:777")
    elif change == "bad_confirm":
        digest = "0" * 64
    now = datetime(2027, 1, 2, tzinfo=UTC) if change == "expired" else NOW
    with patch("django.utils.timezone.now", return_value=now), pytest.raises(CommandError):
        invoke("--register", aid, "--confirm", digest, actor=actor)
    assert not R7SamplePolicyApprovalReceiptModel.objects.exists()
    assert not R7SamplePolicyModel.objects.exists()


def test_research_failure_rolls_back_approval_copy() -> None:
    aid, digest = approval()
    with (
        patch.object(R7SamplePolicyModel, "save", side_effect=IntegrityError("race")),
        pytest.raises(CommandError),
    ):
        invoke("--register", aid, "--confirm", digest)
    assert not R7SamplePolicyApprovalReceiptModel.objects.exists()
    assert not R7SamplePolicyModel.objects.exists()
    assert ScenarioGovernanceAuditModel.objects.count() == 2


def test_an_authenticated_nonstaff_proposal_needs_an_independent_staff_review() -> None:
    digest = invoke("--selection", str(CHOICE), actor="outsider")["fingerprint"]
    args = ("--selection", str(CHOICE), "--propose", "--confirm", digest)
    request = invoke(*args, actor="outsider")
    assert invoke(*args, actor="outsider") == request
    review = invoke("--review", request["proposal_id"])
    assert review["fingerprint"] == digest
    grant = invoke("--approve", request["proposal_id"], "--confirm", digest)
    assert invoke("--register", grant["authorization_id"], "--confirm", digest)["content_hash"]


def test_audit_tamper_and_scope_reuse_cannot_create_a_second_policy() -> None:
    aid, digest = approval()
    invoke("--register", aid, "--confirm", digest)
    ScenarioGovernanceAuditModel.objects.filter(pk=aid).update(approver_actor_id="user:777")
    with pytest.raises(CommandError):
        invoke("--register", aid, "--confirm", digest)
    assert R7SamplePolicyModel.objects.count() == 1


def test_staff_without_permission_cannot_sign_or_register() -> None:
    request, digest = proposal()
    get_user_model().objects.filter(username="outsider").update(is_staff=True)
    with pytest.raises(CommandError):
        invoke("--approve", request, "--confirm", digest, actor="outsider")
    aid = invoke("--approve", request, "--confirm", digest)["authorization_id"]
    get_user_model().objects.get(username="reviewer").user_permissions.clear()
    with pytest.raises(CommandError):
        invoke("--register", aid, "--confirm", digest)
    assert not R7SamplePolicyApprovalReceiptModel.objects.exists()
    assert not R7SamplePolicyModel.objects.exists()


def test_grant_cannot_be_substituted_or_reused_after_role_loss() -> None:
    aid, digest = approval()
    get_user_model().objects.filter(username="reviewer").update(is_staff=False)
    with pytest.raises(CommandError):
        invoke("--register", aid, "--confirm", digest)
    assert not R7SamplePolicyModel.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_registration_returns_one_canonical_winner() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL row locks")
    aid, digest = approval()
    barrier = Barrier(2, timeout=15)

    def register() -> str:
        try:
            barrier.wait()
            output = StringIO()
            call_command(
                "register_r7_sample_policy",
                "--register",
                aid,
                "--confirm",
                digest,
                "--username",
                "reviewer",
                stdout=output,
            )
            return str(json.loads(output.getvalue())["content_hash"])
        finally:
            connections.close_all()

    with (
        patch("getpass.getpass", return_value="local-test"),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        futures = [pool.submit(register) for _ in range(2)]
        values = [f.result(timeout=30) for f in futures]
    assert values[0] == values[1] == R7SamplePolicyModel.objects.get().content_hash
    assert R7SamplePolicyApprovalReceiptModel.objects.count() == 1


def test_missing_owner_wiring_fails_closed_before_authentication() -> None:
    with (
        patch("core.integration.r7_policy._owner", None),
        patch("getpass.getpass") as prompt,
        pytest.raises(CommandError),
    ):
        call_command(
            "register_r7_sample_policy", "--selection", str(CHOICE), "--username", "reviewer"
        )
    prompt.assert_not_called()
    assert not ScenarioGovernanceAuditModel.objects.exists()
    assert not R7SamplePolicyModel.objects.exists()


def prepare_service_proposal(*extra: str) -> dict[str, str]:
    output = StringIO()
    with patch("getpass.getpass") as prompt:
        call_command("register_r7_sample_policy", "--prepare-review", *extra, stdout=output)
    prompt.assert_not_called()
    return json.loads(output.getvalue())


@pytest.fixture
def release_subject(tmp_path: Path) -> Iterator[str]:
    from apps.risk_center.infrastructure import r7_policy_audit

    selection = json.loads(CHOICE.read_bytes())["choices"]["R7"]
    path = tmp_path / "r7-selection.json"
    path.write_text(json.dumps({"choices": {"R7": selection}}), encoding="utf8")
    digest = invoke("--selection", str(CHOICE))["fingerprint"]
    path.chmod(0o444)
    try:
        with (
            patch.object(r7_policy_audit, "_REVIEW_INPUT", path),
            patch.object(r7_policy_audit, "_RELEASE_UID", path.stat().st_uid),
        ):
            yield digest
    finally:
        if path.exists():
            path.chmod(0o600)


def test_service_can_only_prepare_and_one_human_can_sign(release_subject: str) -> None:
    get_user_model().objects.exclude(username="reviewer").update(is_active=False)
    args = ("--confirm", release_subject)
    request = prepare_service_proposal(*args)
    assert request == prepare_service_proposal(*args)
    row = ScenarioGovernanceAuditModel.objects.get()
    assert row.actor_kind == "service" and row.approver_actor_id is None
    assert not R7SamplePolicyModel.objects.exists()
    pid = request["proposal_id"]
    review = invoke("--review", pid)
    assert review["proposed_by"] == row.actor_id
    assert review["proposer_kind"] == "service"
    assert review["fingerprint"] == release_subject
    with pytest.raises(CommandError):
        invoke("--register", pid, *args)
    with pytest.raises(CommandError):
        invoke("--approve", pid, *args, password="bad")
    aid = invoke("--approve", pid, *args)["authorization_id"]
    approval_row = ScenarioGovernanceAuditModel.objects.get(pk=aid)
    assert approval_row.actor_kind == "human"
    assert approval_row.actor_id == f"user:{get_user_model().objects.get(username='reviewer').pk}"
    assert not R7SamplePolicyModel.objects.exists()
    registered = invoke("--register", aid, *args)
    assert invoke("--register", aid, *args) == registered
    assert R7SamplePolicyApprovalReceiptModel.objects.count() == 1
    assert R7SamplePolicyModel.objects.get().must_not_execute


def test_service_never_relabels_an_existing_human_proposal(release_subject: str) -> None:
    args = ("--confirm", release_subject)
    pid = invoke("--selection", str(CHOICE), "--propose", *args)["proposal_id"]
    with pytest.raises(CommandError):
        prepare_service_proposal(*args)
    with pytest.raises(CommandError):
        invoke("--approve", pid, *args)
    assert ScenarioGovernanceAuditModel.objects.count() == 1


def test_service_rejects_missing_or_changed_inputs_and_user_override(release_subject: str) -> None:
    from apps.risk_center.infrastructure import r7_policy_audit

    args = ("--confirm", release_subject)
    with pytest.raises(CommandError):
        prepare_service_proposal("--username", "reviewer", *args)
    with pytest.raises(CommandError):
        prepare_service_proposal("--confirm", "0" * 64)
    path = r7_policy_audit._REVIEW_INPUT
    with (
        patch.object(r7_policy_audit, "_RELEASE_UID", path.stat().st_uid + 1),
        pytest.raises(CommandError),
    ):
        prepare_service_proposal(*args)
    path.chmod(0o600)
    with pytest.raises(CommandError):
        prepare_service_proposal(*args)
    path.write_text('{"choices":{"R7":{}}}', encoding="utf8")
    path.chmod(0o444)
    with pytest.raises(CommandError):
        prepare_service_proposal(*args)
    path.chmod(0o600)
    path.unlink()
    with pytest.raises(CommandError):
        prepare_service_proposal(*args)
    assert not ScenarioGovernanceAuditModel.objects.exists()


def test_service_parent_must_stay_authentic(release_subject: str) -> None:
    args = ("--confirm", release_subject)
    request = prepare_service_proposal(*args)
    with pytest.raises(CommandError):
        invoke("--selection", str(CHOICE), "--propose", *args)
    with pytest.raises(CommandError):
        invoke("--approve", request["proposal_id"], *args, actor="outsider")
    aid = invoke("--approve", request["proposal_id"], *args)["authorization_id"]
    ScenarioGovernanceAuditModel.objects.filter(pk=request["proposal_id"]).update(
        actor_id="service:foreign"
    )
    with pytest.raises(CommandError):
        invoke("--register", aid, *args)
    assert not R7SamplePolicyApprovalReceiptModel.objects.exists()


def test_withdrawing_release_subject_blocks_service_authority(release_subject: str) -> None:
    from apps.risk_center.infrastructure import r7_policy_audit

    args = ("--confirm", release_subject)
    request = prepare_service_proposal(*args)
    aid = invoke("--approve", request["proposal_id"], *args)["authorization_id"]
    path = r7_policy_audit._REVIEW_INPUT
    path.chmod(0o600)
    with pytest.raises(CommandError):
        invoke("--register", aid, *args)
    assert not R7SamplePolicyModel.objects.exists()
    assert not R7SamplePolicyApprovalReceiptModel.objects.exists()
