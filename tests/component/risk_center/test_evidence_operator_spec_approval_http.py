"""HTTP integration for staff, CSRF, ID-only registration and approval."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpRequest
from django.middleware.csrf import get_token
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.research.domain.evidence_contracts import (
    ClaimKind,
    DecisionPermission,
    DependencyFlag,
    EvidenceOperatorSpec,
    MethodKind,
)
from apps.research.domain.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecDefinition,
)
from apps.research.infrastructure.evidence_repository import _build_evidence_store
from apps.risk_center.infrastructure.evidence_operator_spec_approval_models import (
    EvidenceOperatorSpecApprovalRecordModel,
    EvidenceOperatorSpecApprovalSubjectModel,
)


def _install_csrf(client: Client) -> str:
    request = HttpRequest()
    token = get_token(request)
    client.cookies[settings.CSRF_COOKIE_NAME] = request.META["CSRF_COOKIE"]
    return token


def _staff_client(*, username: str) -> tuple[Client, object, str]:
    user = get_user_model()._default_manager.create_user(
        username=username,
        password="test-password-not-production",
        is_staff=True,
    )
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    return client, user, _install_csrf(client)


def _append_canonical_spec() -> EvidenceOperatorSpec:
    now = timezone.now()
    spec = EvidenceOperatorSpec.create(
        operator_id="sector-score",
        operator_version="1",
        research_family="sector",
        output_artifact_type="sector_score",
        claim_kind=ClaimKind.DERIVED,
        method_kind=MethodKind.DETERMINISTIC,
        required_input_roles=("sector_observations",),
        dependency_flags=frozenset({DependencyFlag.ESTIMATED_INPUT}),
        maximum_permission=DecisionPermission.DISPLAY_ONLY,
        requires_track_record=False,
        activated_at=now - timedelta(days=1),
        valid_until=now + timedelta(days=30),
    )
    store = _build_evidence_store()
    with store.atomic():
        store.append_operator_spec(spec, recorded_at=now)
    return spec


def _submitted_spec(monkeypatch, requester):
    """Keep Risk and Research persistence real, isolating only the PostgreSQL Account boundary."""
    from types import SimpleNamespace

    from django.contrib.auth.models import Permission

    from apps.research.application.evidence_definition_workflow import SubmitDefinition
    from apps.research.application.evidence_operator_spec_lifecycle import (
        EvidenceOperatorSpecUnavailable,
    )
    from core.integration import evidence_definition_workflow as workflow

    requester.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="research", codename="add_evidenceoperatorspecmodel"
        )
    )
    selector = SimpleNamespace(scope_content_hash="d" * 64)
    monkeypatch.setattr(workflow, "_selector", lambda: selector)
    monkeypatch.setattr(workflow, "_submission_selector", lambda user, using: selector)

    def request_authority(*, authenticated_user, selector, using):
        if authenticated_user.username != "reviewer":
            raise EvidenceOperatorSpecUnavailable("Wrong Owner")
        current = SimpleNamespace(
            authentication=SimpleNamespace(user_id=authenticated_user.pk),
            authority=SimpleNamespace(content_hash=selector.scope_content_hash),
            valid_until=timezone.now() + timedelta(hours=1),
        )
        facade = SimpleNamespace(with_current=lambda command, operation: operation(current))
        return SimpleNamespace(facade=facade, command=object())

    monkeypatch.setattr(workflow.reads, "_request_authority", request_authority)
    return workflow.submit_definition(
        authenticated_user=requester,
        command=SubmitDefinition(
            operator_id="sector-score",
            operator_version="1",
            research_family="sector",
            output_artifact_type="sector_score",
            claim_kind=ClaimKind.DERIVED,
            method_kind=MethodKind.DETERMINISTIC,
            required_input_roles=("sector_observations",),
            dependency_flags=frozenset({DependencyFlag.ESTIMATED_INPUT}),
            requires_track_record=False,
            valid_until=timezone.now() + timedelta(days=30),
        ),
    )


@pytest.mark.django_db
def test_staff_csrf_writes_use_the_trusted_research_definition_provider(monkeypatch) -> None:
    requester_client, requester, requester_csrf = _staff_client(username="requester")
    submitted = _submitted_spec(monkeypatch, requester)
    spec = submitted.spec
    register_url = reverse("api_risk_center:evidence-operator-spec-approval-subject-register")
    register_payload = {
        "subject_id": submitted.subject.subject_id,
        "subject_version": "1",
        "operator_id": spec.operator_id,
        "operator_version": spec.operator_version,
    }

    assert requester_client.post(register_url, register_payload).status_code == 403
    response = requester_client.post(
        register_url,
        register_payload,
        content_type="application/json",
        HTTP_X_CSRFTOKEN=requester_csrf,
    )
    assert response.status_code == 201
    assert response["Content-Type"].startswith("application/json")
    expected_definition_hash = EvidenceOperatorSpecDefinition.create(
        operator_spec=spec,
        supersedes_activation_hash=None,
    ).content_hash
    assert response.json()["data"]["definition_hash"] == expected_definition_hash
    assert EvidenceOperatorSpecApprovalSubjectModel._default_manager.count() == 1
    assert EvidenceOperatorSpecApprovalRecordModel._default_manager.count() == 0

    reviewer_client, _, reviewer_csrf = _staff_client(username="reviewer")
    approval = reviewer_client.post(
        reverse("api_risk_center:evidence-operator-spec-approve"),
        {
            "subject_id": submitted.subject.subject_id,
            "subject_version": "1",
            "approval_id": "operator-approval:sector-score:v1",
            "approval_version": "1",
        },
        content_type="application/json",
        HTTP_X_CSRFTOKEN=reviewer_csrf,
    )
    assert approval.status_code == 201
    assert approval["Content-Type"].startswith("application/json")
    assert approval.json()["data"]["subject_hash"] == response.json()["data"]["content_hash"]
    assert EvidenceOperatorSpecApprovalSubjectModel._default_manager.count() == 1
    assert EvidenceOperatorSpecApprovalRecordModel._default_manager.count() == 1


@pytest.mark.django_db
def test_write_endpoints_reject_forged_semantics_permissions_and_wrong_methods() -> None:
    _append_canonical_spec()
    register_url = reverse("api_risk_center:evidence-operator-spec-approval-subject-register")
    forged_payload = {
        "subject_id": "operator-subject:sector-score:v1",
        "subject_version": "1",
        "operator_id": "sector-score",
        "operator_version": "1",
        "definition_hash": "a" * 64,
        "requested_by": "forged-admin",
    }
    assert Client(enforce_csrf_checks=True).post(register_url, forged_payload).status_code == 403

    staff_client, _, csrf = _staff_client(username="staff")
    forged = staff_client.post(
        register_url,
        forged_payload,
        content_type="application/json",
        HTTP_X_CSRFTOKEN=csrf,
    )
    assert forged.status_code == 400
    assert "Unknown fields" in str(forged.json())
    assert staff_client.get(register_url).status_code == 405

    nonstaff = get_user_model()._default_manager.create_user(
        username="nonstaff",
        password="test-password-not-production",
        is_staff=False,
    )
    nonstaff_client = Client(enforce_csrf_checks=True)
    nonstaff_client.force_login(nonstaff)
    nonstaff_csrf = _install_csrf(nonstaff_client)
    denied = nonstaff_client.post(
        register_url,
        {
            "subject_id": "subject:1",
            "subject_version": "1",
            "operator_id": "sector-score",
            "operator_version": "1",
        },
        content_type="application/json",
        HTTP_X_CSRFTOKEN=nonstaff_csrf,
    )
    assert denied.status_code == 403
