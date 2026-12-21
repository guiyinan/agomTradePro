from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.decision_rhythm.infrastructure.models import UnifiedRecommendationModel
from apps.simulated_trading.infrastructure.models import SimulatedAccountModel


@pytest.mark.django_db
def test_workspace_repeated_reads_and_denied_actions_are_read_only(
    authenticated_client, auth_user, owned_account, settings
):
    """Exercise one security across two owned accounts and one inaccessible account."""
    settings.DECISION_WORKSPACE_V2_ENABLED = True
    other = get_user_model().objects.create_user(username="workspace_other")
    second, foreign = [
        SimulatedAccountModel.objects.create(
            user=user,
            account_name=f"workspace-{user.pk}",
            initial_capital="100000",
            current_cash="100000",
            total_value="100000",
        )
        for user in (auth_user, other)
    ]
    for account in (owned_account, second, foreign):
        UnifiedRecommendationModel.objects.create(
            recommendation_id=f"idea-{account.pk}",
            account_id=str(account.pk),
            security_code="600547.SH",
            side="BUY",
            composite_score=0.8,
        )

    url = "/api/decision/workspace/recommendations/"
    foreign_id = f"idea-{foreign.pk}"
    with (
        patch(
            "apps.decision_rhythm.interface.recommendation_api_views.refresh_workspace_recommendations"
        ) as refresh,
        CaptureQueriesContext(connection) as queries,
    ):
        for account in (owned_account, second, owned_account):
            params = {"account_id": account.pk, "security_code": "600547.SH"}
            response = authenticated_client.get(url, params)
            assert response.status_code == 200
            assert response["Content-Type"].startswith("application/json")
            data = response.json()["data"]
            assert data["total_count"] == 1
            assert [row["recommendation_id"] for row in data["recommendations"]] == [
                f"idea-{account.pk}"
            ]
            for filters, count in [({"page": 2}, 1), ({"recommendation_id": foreign_id}, 0)]:
                empty = authenticated_client.get(url, {**params, **filters})
                assert empty.status_code == 200
                assert empty.json()["data"]["total_count"] == count
                assert empty.json()["data"]["recommendations"] == []

        for denied in (
            authenticated_client.get(url, {"account_id": foreign.pk}),
            authenticated_client.post(url + "refresh/", {"account_id": foreign.pk}, format="json"),
            authenticated_client.post(
                url + "action/",
                {
                    "account_id": owned_account.pk,
                    "recommendation_id": foreign_id,
                    "action": "ignore",
                },
                format="json",
            ),
        ):
            assert denied.status_code == 403
            assert denied["Content-Type"].startswith("application/json")
            assert foreign_id not in denied.content.decode()
        refresh.assert_not_called()
    assert all(
        query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
        for query in queries
    ), [query["sql"].split()[0] for query in queries]


@pytest.mark.django_db
def test_workspace_recommendations_reject_invalid_status_filter(
    authenticated_client, owned_account, settings
):
    settings.DECISION_WORKSPACE_V2_ENABLED = True

    response = authenticated_client.get(
        f"/api/decision/workspace/recommendations/?account_id={owned_account.id}&status=bad-status"
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["success"] is False
    assert "status must be one of" in payload["error"]


@pytest.mark.django_db
def test_workspace_recommendations_reject_invalid_user_action_filter(
    authenticated_client, owned_account, settings
):
    settings.DECISION_WORKSPACE_V2_ENABLED = True

    response = authenticated_client.get(
        f"/api/decision/workspace/recommendations/?account_id={owned_account.id}"
        "&user_action=bad-action"
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["success"] is False
    assert "user_action must be one of" in payload["error"]


@pytest.mark.django_db
def test_workspace_recommendations_normalize_enum_filters_before_service_call(
    authenticated_client, owned_account, settings
):
    settings.DECISION_WORKSPACE_V2_ENABLED = True

    with patch(
        "apps.decision_rhythm.interface.recommendation_api_views.list_workspace_recommendations",
        return_value=([], 0),
    ) as list_mock:
        response = authenticated_client.get(
            "/api/decision/workspace/recommendations/"
            f"?account_id={owned_account.id}&status=reviewing&user_action=watching"
        )

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    payload = response.json()
    assert payload == {
        "success": True,
        "data": {
            "recommendations": [],
            "total_count": 0,
            "page": 1,
            "page_size": 20,
        },
    }
    kwargs = list_mock.call_args.kwargs
    assert kwargs["status"] == "REVIEWING"
    assert kwargs["user_action"] == "WATCHING"


@pytest.mark.django_db
def test_workspace_recommendation_action_returns_404_when_account_scope_misses(
    authenticated_client,
):
    response = authenticated_client.post(
        "/api/decision/workspace/recommendations/action/",
        {
            "recommendation_id": "missing-rec",
            "account_id": "missing-account",
            "action": "watch",
        },
        format="json",
    )

    assert response.status_code == 404
    payload = response.json()
    assert payload["success"] is False
    assert payload["error"] == "Recommendation not found"


@pytest.mark.django_db
def test_workspace_refresh_rejects_non_list_security_codes(authenticated_client, owned_account):
    response = authenticated_client.post(
        "/api/decision/workspace/recommendations/refresh/",
        {"account_id": str(owned_account.id), "security_codes": "000001.SZ"},
        format="json",
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["success"] is False
    assert payload["error"] == "security_codes must be a list of strings"


@pytest.mark.django_db
def test_workspace_refresh_rejects_non_string_security_code_items(
    authenticated_client, owned_account
):
    response = authenticated_client.post(
        "/api/decision/workspace/recommendations/refresh/",
        {"account_id": str(owned_account.id), "security_codes": ["000001.SZ", 123]},
        format="json",
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["success"] is False
    assert payload["error"] == "security_codes must be a list of non-empty strings"


@pytest.mark.django_db
def test_workspace_refresh_returns_failed_status_payload(authenticated_client, owned_account):
    failed_response = SimpleNamespace(
        status="FAILED",
        to_dict=lambda: {
            "task_id": "refresh_task_1",
            "status": "FAILED",
            "message": "刷新失败: upstream",
            "recommendations_count": 0,
            "conflicts_count": 0,
        },
    )

    with patch(
        "apps.decision_rhythm.interface.recommendation_api_views.refresh_workspace_recommendations",
        return_value=failed_response,
    ):
        response = authenticated_client.post(
            "/api/decision/workspace/recommendations/refresh/",
            {"account_id": str(owned_account.id), "security_codes": ["000001.SZ"]},
            format="json",
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["data"]["status"] == "FAILED"
