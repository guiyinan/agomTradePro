"""Owner-scoped confirmation contracts for recommendation execution links."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.decision_rhythm.infrastructure.models import (
    DecisionExecutionLinkModel,
    UnifiedRecommendationModel,
)
from apps.simulated_trading.infrastructure.models import SimulatedAccountModel

User = get_user_model()
pytestmark = pytest.mark.django_db


def _account(user: User) -> SimulatedAccountModel:
    return SimulatedAccountModel.objects.create(
        user=user,
        account_name="execution confirmation",
        account_type="simulated",
        initial_capital=Decimal("10000.00"),
        current_cash=Decimal("10000.00"),
        current_market_value=Decimal("0.00"),
        total_value=Decimal("10000.00"),
    )


def _recommendation(account: SimulatedAccountModel, suffix: str) -> UnifiedRecommendationModel:
    return UnifiedRecommendationModel.objects.create(
        recommendation_id=f"rec-{suffix}",
        account_id=str(account.pk),
        security_code="000001.SZ",
        side="BUY",
        composite_score=80.0,
        confidence=0.8,
        created_at=datetime(2026, 5, 20, 9, 0, tzinfo=UTC),
    )


def _ambiguous_link(account: SimulatedAccountModel) -> DecisionExecutionLinkModel:
    return DecisionExecutionLinkModel.objects.create(
        recommendation_id="",
        transaction_id=100 + account.pk,
        account_id=str(account.pk),
        security_code="000001.SZ",
        actual_action="buy",
        match_method="ambiguous",
        match_confidence=0.0,
        candidate_recommendation_ids=["rec-a", "rec-b"],
        notes="Two possible recommendations",
    )


def test_owner_confirms_one_candidate_once_and_list_publishes_confirmation() -> None:
    owner = User.objects.create_user(username="lineage-owner", password="pass123")
    account = _account(owner)
    selected = _recommendation(account, "a")
    other = _recommendation(account, "b")
    link = _ambiguous_link(account)
    client = APIClient()
    client.force_authenticate(user=owner)
    url = f"/api/audit/execution-links/{link.pk}/confirm/"

    response = client.post(url, {"recommendation_id": selected.recommendation_id}, format="json")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    payload = response.json()
    assert payload["success"] is True
    assert payload["link"]["match_method"] == "manual"
    assert payload["link"]["match_status"] == "manual_confirmed"
    assert payload["link"]["confirmed_by_id"] == owner.pk
    assert payload["link"]["candidate_recommendation_ids"] == ["rec-a", "rec-b"]
    selected.refresh_from_db()
    other.refresh_from_db()
    assert selected.user_action == "ADOPTED"
    assert other.user_action == "PENDING"

    first_confirmed_at = payload["link"]["confirmed_at"]
    repeated = client.post(url, {"recommendation_id": selected.recommendation_id}, format="json")
    assert repeated.status_code == 200
    assert repeated.json()["link"]["confirmed_at"] == first_confirmed_at

    listed = client.get("/api/audit/execution-links/?limit=20")
    assert listed.status_code == 200
    row = next(item for item in listed.json()["links"] if item["id"] == link.pk)
    assert row["match_status"] == "manual_confirmed"
    assert row["confirmed_by_id"] == owner.pk


def test_confirmed_link_cannot_be_reassigned_to_another_candidate() -> None:
    owner = User.objects.create_user(username="reassign-owner", password="pass123")
    account = _account(owner)
    selected = _recommendation(account, "a")
    other = _recommendation(account, "b")
    link = _ambiguous_link(account)
    client = APIClient()
    client.force_authenticate(user=owner)
    url = f"/api/audit/execution-links/{link.pk}/confirm/"
    assert client.post(url, {"recommendation_id": "rec-a"}, format="json").status_code == 200

    response = client.post(url, {"recommendation_id": "rec-b"}, format="json")

    assert response.status_code == 409
    link.refresh_from_db()
    other.refresh_from_db()
    assert link.recommendation_id == selected.recommendation_id
    assert link.match_method == "manual"
    assert other.user_action == "PENDING"


def test_second_link_cannot_create_a_second_terminal_attribution() -> None:
    owner = User.objects.create_user(username="second-link-owner", password="pass123")
    account = _account(owner)
    selected = _recommendation(account, "a")
    _recommendation(account, "b")
    link = _ambiguous_link(account)
    other = DecisionExecutionLinkModel.objects.create(
        recommendation_id="rec-b",
        transaction_id=link.transaction_id,
        account_id=link.account_id,
        security_code=link.security_code,
        actual_action="buy",
        match_method="auto",
        candidate_recommendation_ids=["rec-b"],
    )
    client = APIClient()
    client.force_authenticate(user=owner)
    assert (
        client.post(
            f"/api/audit/execution-links/{link.pk}/confirm/",
            {"recommendation_id": selected.recommendation_id},
            format="json",
        ).status_code
        == 200
    )

    response = client.post(
        f"/api/audit/execution-links/{other.pk}/confirm/",
        {"recommendation_id": "rec-b"},
        format="json",
    )

    assert response.status_code == 409
    other.refresh_from_db()
    assert other.match_method == "auto"
    assert other.confirmed_by_id is None
    assert (
        DecisionExecutionLinkModel.objects.filter(
            transaction_id=link.transaction_id, match_method="manual"
        ).count()
        == 1
    )


def test_cross_account_user_cannot_confirm_or_adopt_recommendation() -> None:
    owner = User.objects.create_user(username="scope-owner", password="pass123")
    outsider = User.objects.create_user(username="scope-outsider", password="pass123")
    account = _account(owner)
    selected = _recommendation(account, "a")
    _recommendation(account, "b")
    link = _ambiguous_link(account)
    client = APIClient()
    client.force_authenticate(user=outsider)

    response = client.post(
        f"/api/audit/execution-links/{link.pk}/confirm/",
        {"recommendation_id": selected.recommendation_id},
        format="json",
    )

    assert response.status_code == 403
    link.refresh_from_db()
    selected.refresh_from_db()
    assert link.match_method == "ambiguous"
    assert link.confirmed_by is None
    assert selected.user_action == "PENDING"


def test_confirmation_rejects_recommendation_outside_execution_scope() -> None:
    owner = User.objects.create_user(username="mismatch-owner", password="pass123")
    account = _account(owner)
    selected = _recommendation(account, "a")
    selected.security_code = "000002.SZ"
    selected.save()
    link = _ambiguous_link(account)
    client = APIClient()
    client.force_authenticate(user=owner)

    response = client.post(
        f"/api/audit/execution-links/{link.pk}/confirm/",
        {"recommendation_id": selected.recommendation_id},
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["code"] == "RECOMMENDATION_EXECUTION_SCOPE_MISMATCH"
    link.refresh_from_db()
    assert link.match_method == "ambiguous"
    assert link.confirmed_by is None
