"""HTTP contract for trusted Risk approval to Research operator activation."""

from __future__ import annotations

import pytest
from django.urls import reverse

from apps.research.domain.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecDefinition,
)
from apps.research.infrastructure.evidence_operator_spec_lifecycle_models import (
    ActivatedEvidenceOperatorSpecModel,
    EvidenceOperatorSpecApprovalReceiptModel,
)
from tests.component.risk_center.test_evidence_operator_spec_approval_http import (
    _staff_client,
    _submitted_spec,
)


@pytest.mark.django_db
def test_staff_csrf_activation_uses_the_exact_risk_approval(monkeypatch) -> None:
    """Register, approve, and activate one definition without caller-authored hashes."""

    requester, author, requester_csrf = _staff_client(username="requester")
    submitted = _submitted_spec(monkeypatch, author)
    spec = submitted.spec
    subject = requester.post(
        reverse("api_risk_center:evidence-operator-spec-approval-subject-register"),
        {
            "subject_id": submitted.subject.subject_id,
            "subject_version": "1",
            "operator_id": spec.operator_id,
            "operator_version": spec.operator_version,
        },
        content_type="application/json",
        HTTP_X_CSRFTOKEN=requester_csrf,
    )
    assert subject.status_code == 201, subject.content

    reviewer, _, reviewer_csrf = _staff_client(username="reviewer")
    approval = reviewer.post(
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
    assert approval.status_code == 201, approval.content

    url = reverse("api_research:evidence-operator-spec-activate")
    payload = {
        "operator_id": spec.operator_id,
        "operator_version": spec.operator_version,
        "approval_id": "operator-approval:sector-score:v1",
        "approval_version": "1",
    }
    assert reviewer.post(url, payload).status_code == 403
    response = reviewer.post(
        url,
        payload,
        content_type="application/json",
        HTTP_X_CSRFTOKEN=reviewer_csrf,
    )
    assert response.status_code == 201, response.content
    assert response["Content-Type"].startswith("application/json")
    assert response.json()["data"]["operator_id"] == spec.operator_id
    expected_definition_hash = EvidenceOperatorSpecDefinition.create(
        operator_spec=spec,
        supersedes_activation_hash=None,
    ).content_hash
    assert response.json()["data"]["definition_hash"] == expected_definition_hash
    assert response.json()["data"]["approval_id"] == payload["approval_id"]
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 1
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 1

    replay = reviewer.post(
        url,
        payload,
        content_type="application/json",
        HTTP_X_CSRFTOKEN=reviewer_csrf,
    )
    assert replay.status_code == 201
    assert replay.json() == response.json()
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 1
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 1
