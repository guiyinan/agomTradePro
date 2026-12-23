"""Session, input and fail-closed contracts for governed Evidence creation."""

from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from tests.component.risk_center.test_evidence_operator_spec_approval_http import _staff_client


def definition() -> dict[str, object]:
    """Build a display-only research definition for the isolated database."""
    return {
        "operator_id": "sector-score",
        "operator_version": "2",
        "research_family": "sector",
        "output_artifact_type": "sector_score",
        "claim_kind": "derived",
        "method_kind": "deterministic",
        "required_input_roles": ["sector_observations"],
        "dependency_flags": ["estimated_input"],
        "requires_track_record": False,
        "valid_until": (timezone.now() + timedelta(days=1)).isoformat(),
    }


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["submit", "review", "grant", "revoke"])
def test_session_only_contract(name: str) -> None:
    url = reverse("api_research:evidence-operator-spec-" + name)
    staff, _, csrf = _staff_client(username="author")
    for response, status in [
        (Client().post(url, {}, content_type="application/json"), 403),
        (staff.get(url), 405),
        (staff.post(url, {}, content_type="application/json"), 403),
        (
            staff.post(
                url,
                {"owner_id": "substituted"},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            ),
            400,
        ),
    ]:
        assert response.status_code == status
        assert response["Content-Type"].startswith("application/json")


@pytest.mark.django_db
def test_submit_rejects_authority_fields_and_unprivileged_staff() -> None:
    url = reverse("api_research:evidence-operator-spec-submit")
    staff, _, csrf = _staff_client(username="author")
    for override in (
        {"maximum_permission": "execution_eligible"},
        {"reviewer_id": 1},
        {"content_hash": "a" * 64},
        {"activated_at": "2025-12-01"},
        {"required_input_roles": ["a", "a"]},
        {"requires_track_record": "false"},
        {"operator_id": "x/y"},
        {"valid_until": "2030-01-01T00:00:00"},
    ):
        response = staff.post(
            url, definition() | override, content_type="application/json", HTTP_X_CSRFTOKEN=csrf
        )
        assert response.status_code == 400
        assert response["Content-Type"].startswith("application/json")
    response = staff.post(url, definition(), content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
    assert response.status_code == 403
    assert response["Content-Type"].startswith("application/json")


@pytest.mark.django_db
def test_selector_drift_rolls_back_both_rows_and_cannot_rebind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the original author and exact authority may replay the same definition."""
    from types import SimpleNamespace

    from django.contrib.auth.models import Permission

    from apps.research.infrastructure.evidence_models import EvidenceOperatorSpecModel
    from apps.risk_center.infrastructure.evidence_operator_spec_approval_models import (
        EvidenceOperatorSpecApprovalSubjectModel,
    )
    from core.integration import evidence_definition_workflow as workflow

    url = reverse("api_research:evidence-operator-spec-submit")
    client, author, csrf = _staff_client(username="submitter")
    other, replacement, other_csrf = _staff_client(username="replacement")
    permission = Permission.objects.get(
        content_type__app_label="research", codename="add_evidenceoperatorspecmodel"
    )
    author.user_permissions.add(permission)
    replacement.user_permissions.add(permission)
    original = SimpleNamespace(scope_content_hash="a" * 64)
    changed = SimpleNamespace(scope_content_hash="b" * 64)
    monkeypatch.setattr(workflow, "_submission_selector", lambda user, using: original)
    monkeypatch.setattr(workflow, "_selector", lambda: changed)
    body = definition()
    assert (
        client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf).status_code
        == 409
    )
    assert not EvidenceOperatorSpecModel._default_manager.exists()
    assert not EvidenceOperatorSpecApprovalSubjectModel._default_manager.exists()
    monkeypatch.setattr(workflow, "_selector", lambda: original)
    assert (
        client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf).status_code
        == 201
    )
    assert (
        other.post(
            url, body, content_type="application/json", HTTP_X_CSRFTOKEN=other_csrf
        ).status_code
        == 409
    )
    monkeypatch.setattr(workflow, "_submission_selector", lambda user, using: changed)
    monkeypatch.setattr(workflow, "_selector", lambda: changed)
    assert (
        client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf).status_code
        == 409
    )
    assert (
        EvidenceOperatorSpecModel._default_manager.count()
        == EvidenceOperatorSpecApprovalSubjectModel._default_manager.count()
        == 1
    )


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["first", "retry", "risk"])
@pytest.mark.parametrize("change", ["expired", "owner_gone", "owner_corrupt"])
def test_registration_rechecks_after_risk_returns(
    monkeypatch: pytest.MonkeyPatch, path: str, change: str
) -> None:
    """Late failures roll back new rows and leave the original submission intact on replay."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from django.contrib.auth.models import Permission

    from apps.research.infrastructure.evidence_models import EvidenceOperatorSpecModel
    from apps.risk_center.application.evidence_operator_spec_approval import (
        RegisterEvidenceOperatorSpecApprovalSubject,
        RegisterEvidenceOperatorSpecApprovalSubjectCommand,
    )
    from apps.risk_center.domain.evidence_operator_spec_approval import (
        EvidenceOperatorSpecApprovalSubject,
    )
    from apps.risk_center.infrastructure.evidence_operator_spec_approval_models import (
        EvidenceOperatorSpecApprovalSubjectModel,
    )
    from core.integration import evidence_definition_workflow as workflow

    client, author, csrf = _staff_client(username="submitter")
    author.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="research", codename="add_evidenceoperatorspecmodel"
        )
    )
    selector = SimpleNamespace(
        scope_source_id="owner", scope_source_version="1", scope_content_hash="a" * 64
    )
    source = Mock(
        return_value=SimpleNamespace(actor_user_id=author.pk + 1, is_current_at=lambda t: True)
    )
    monkeypatch.setattr(workflow, "_selector", lambda: selector)
    monkeypatch.setattr(workflow, "read_provisional_owner_tenant_authority_v3", source)
    url = reverse("api_research:evidence-operator-spec-submit")
    body = definition()
    if path != "first":
        initial = client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
        assert initial.status_code == 201
        if path == "risk":
            url = reverse("api_risk_center:evidence-operator-spec-approval-subject-register")
            data = initial.json()["data"]
            body = {
                "operator_id": body["operator_id"],
                "operator_version": body["operator_version"],
                "subject_id": data["subject_id"],
                "subject_version": data["subject_version"],
            }
    specs = EvidenceOperatorSpecModel._default_manager
    subjects = EvidenceOperatorSpecApprovalSubjectModel._default_manager
    before = list(specs.values()), list(subjects.values())
    register = RegisterEvidenceOperatorSpecApprovalSubject.execute
    returned = []

    def delayed(
        self: RegisterEvidenceOperatorSpecApprovalSubject,
        command: RegisterEvidenceOperatorSpecApprovalSubjectCommand,
    ) -> EvidenceOperatorSpecApprovalSubject:
        subject = register(self, command)
        assert specs.count() == subjects.count() == 1
        returned.append(subject)
        if change == "expired":
            monkeypatch.setattr(
                workflow, "timezone", SimpleNamespace(now=lambda: subject.valid_until)
            )
        elif change == "owner_gone":
            source.return_value = None
        else:
            source.side_effect = workflow.OwnerTenantAuthorityV3Corruption("private-diagnostic")
        return subject

    monkeypatch.setattr(RegisterEvidenceOperatorSpecApprovalSubject, "execute", delayed)
    response = client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
    assert len(returned) == 1
    assert response.status_code == (503 if change == "owner_corrupt" else 409)
    assert response["Content-Type"].startswith("application/json")
    assert b"private-diagnostic" not in response.content
    prefix = "operator_spec_approval_" if path == "risk" else "operator_spec_"
    reason = "subject_unavailable" if path == "risk" else "action_unavailable"
    if change == "owner_corrupt":
        reason = "integrity_failure"
    assert response.json()["code"] == prefix + reason
    assert (list(specs.values()), list(subjects.values())) == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    "action",
    ["submit", "approval-subject-register", "review", "approve", "activate", "grant", "revoke"],
)
def test_definition_actions_deny_authority_failures_without_exposing_source(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """A broken current authority must never leak source diagnostics or permit a write."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from django.contrib.auth.models import Permission
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.account.application.account_owner_assignment_actor_authority_source_v3 import (
        AccountOwnerAssignmentActorAuthoritySourceV3Conflict,
        AccountOwnerAssignmentActorAuthoritySourceV3Corruption,
        AccountOwnerAssignmentActorAuthoritySourceV3Unavailable,
    )
    from apps.account.application.owner_tenant_authority_v3_contracts import (
        OwnerTenantAuthorityV3Conflict,
        OwnerTenantAuthorityV3Corruption,
        OwnerTenantAuthorityV3Unavailable,
    )
    from core.integration import evidence_definition_workflow as workflow

    client, user, csrf = _staff_client(username="definition-staff")
    client.raise_request_exception = False
    registration = action in {"submit", "approval-subject-register"}
    risk = action in {"approval-subject-register", "approve"}
    failures = [
        (OwnerTenantAuthorityV3Corruption, 503),
        (OwnerTenantAuthorityV3Unavailable, 409),
        (OwnerTenantAuthorityV3Conflict, 409),
    ]
    if registration:
        user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="research", codename="add_evidenceoperatorspecmodel"
            )
        )
    else:
        failures.extend(
            [
                (AccountOwnerAssignmentActorAuthoritySourceV3Corruption, 503),
                (AccountOwnerAssignmentActorAuthoritySourceV3Unavailable, 409),
                (AccountOwnerAssignmentActorAuthoritySourceV3Conflict, 409),
            ]
        )
    monkeypatch.setattr(
        workflow,
        "_selector",
        lambda: SimpleNamespace(
            scope_source_id="owner", scope_source_version="1", scope_content_hash="b" * 64
        ),
    )
    spec = {"operator_id": "sector-score", "operator_version": "2"}
    subject = {"subject_id": "proposal", "subject_version": "2"}
    approval = {"approval_id": "review", "approval_version": "1"}
    target = spec | {"activation_hash": "a" * 64}
    payloads = {
        "submit": definition(),
        "approval-subject-register": subject | spec,
        "review": subject,
        "approve": subject | approval,
        "activate": spec | approval,
        "grant": target,
        "revoke": target | {"grant_hash": "c" * 64},
    }
    route = "api_risk_center:" if risk else "api_research:"
    url = reverse(route + "evidence-operator-spec-" + action)
    for error, status in failures:
        source = Mock(side_effect=error("private-source-diagnostic"))
        if registration:
            monkeypatch.setattr(workflow, "read_provisional_owner_tenant_authority_v3", source)
        else:
            monkeypatch.setattr(workflow.reads, "_request_authority", source)
        with CaptureQueriesContext(connection) as queries:
            response = client.post(
                url, payloads[action], content_type="application/json", HTTP_X_CSRFTOKEN=csrf
            )
        source.assert_called_once()
        assert not any(
            q["sql"].lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE "))
            and "evidence" in q["sql"].lower()
            for q in queries
        )
        assert response.status_code == status, error.__name__
        assert response["Content-Type"].startswith("application/json")
        assert b"private-source-diagnostic" not in response.content
        if risk:
            expected = (
                "approval_integrity_failure" if status == 503 else "approval_subject_unavailable"
            )
        elif action == "activate":
            expected = "activation_integrity_failure" if status == 503 else "activation_unavailable"
        else:
            expected = "integrity_failure" if status == 503 else "action_unavailable"
        assert response.json()["code"] == "operator_spec_" + expected
