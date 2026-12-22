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
