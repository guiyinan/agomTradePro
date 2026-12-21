from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.decision_rhythm.domain.entities import (
    DecisionPriority,
    DecisionQuota,
    DecisionRequest,
    ExecutionStatus,
    ExecutionTarget,
    QuotaPeriod,
)
from apps.decision_rhythm.infrastructure.models import (
    CooldownPeriodModel,
    DecisionQuotaModel,
    DecisionRequestModel,
    UnifiedRecommendationModel,
)
from apps.simulated_trading.infrastructure.models import SimulatedAccountModel


@pytest.fixture
def admin_user(db):
    return get_user_model().objects.create_user(
        username="decision_rhythm_admin",
        password="testpass123",
        email="decision-rhythm-admin@example.com",
        is_staff=True,
    )


@pytest.fixture
def admin_client(api_client, admin_user):
    api_client.force_authenticate(user=admin_user)
    return api_client


def _quota() -> DecisionQuota:
    return DecisionQuota(
        quota_id="quota-weekly",
        account_id="acct-1",
        period=QuotaPeriod.WEEKLY,
        max_decisions=5,
        max_execution_count=3,
        used_decisions=2,
        used_executions=1,
        period_start=datetime(2026, 7, 6, tzinfo=UTC),
        period_end=datetime(2026, 7, 13, tzinfo=UTC),
        created_at=datetime(2026, 7, 1, tzinfo=UTC),
        updated_at=datetime(2026, 7, 10, tzinfo=UTC),
    )


def _decision_request() -> DecisionRequest:
    return DecisionRequest(
        request_id="request-001",
        asset_code="600519.SH",
        asset_class="a_share",
        direction="BUY",
        priority=DecisionPriority.HIGH,
        trigger_id="trigger-001",
        reason="Validated Alpha trigger.",
        expected_confidence=0.82,
        quantity=100,
        notional=150000.0,
        requested_at=datetime(2026, 7, 10, 8, 0, tzinfo=UTC),
        candidate_id="candidate-001",
        execution_target=ExecutionTarget.SIMULATED,
        execution_status=ExecutionStatus.PENDING,
    )


@pytest.fixture
def quota_accounts(auth_user, owned_account, client):
    other = get_user_model().objects.create_user(username="other_quota_reader")
    second, foreign = [
        SimulatedAccountModel.objects.create(
            user=user,
            account_name=f"quota-{user.pk}",
            initial_capital="100000",
            current_cash="100000",
            total_value="100000",
        )
        for user in (auth_user, other)
    ]
    limits = [(owned_account.pk, 12), (second.pk, 23), (foreign.pk, 97), ("default", 88)]
    for account, limit in limits:
        DecisionQuotaModel.objects.create(
            quota_id=f"daily-{account}",
            account_id=str(account),
            period=QuotaPeriod.DAILY.value,
            max_decisions=limit,
        )
    client.force_login(auth_user)
    return owned_account, second, foreign


def _read_quota(client, path, query, status=200):
    with CaptureQueriesContext(connection) as queries:
        response = client.get(f"/api/decision-rhythm/{path}/", query)
    assert response.status_code == status
    assert response["Content-Type"].startswith("application/json")
    assert all(
        query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
        for query in queries
    ), [query["sql"].split()[0] for query in queries]
    return response.json()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path",
    ["quotas", "quotas/by-period", "trend-data", "requests", "requests/statistics"],
)
def test_account_filter_never_silently_widens(client, quota_accounts, path):
    first, second, _ = quota_accounts
    for value in ("", "  ", [first.pk, second.pk]):
        _read_quota(client, path, {"account_id": value, "period": "daily"}, 400)


@pytest.mark.django_db
def test_quota_list_rechecks_ownership_on_every_read(client, quota_accounts):
    first, second, foreign = quota_accounts
    for _ in range(2):
        body = _read_quota(client, "quotas", {})
        assert body["count"] == 2
        assert {row["account_id"] for row in body["results"]} == {str(first.pk), str(second.pk)}
    second.user = foreign.user
    second.save(update_fields=["user"])
    body = _read_quota(client, "quotas", {"period": "daily"})
    assert [row["account_id"] for row in body["results"]] == [str(first.pk)]
    _read_quota(client, "quotas", {"account_id": second.pk}, 403)
    client.force_login(foreign.user)
    body = _read_quota(client, "quotas", {})
    assert {row["account_id"] for row in body["results"]} == {str(second.pk), str(foreign.pk)}


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["quotas", "quotas/by-period", "trend-data"])
def test_quota_reads_deny_foreign_accounts_without_writes(client, quota_accounts, path):
    first, second, foreign = quota_accounts
    for account in [first, second, first]:
        query = {"account_id": account.pk, "period": "daily"}
        body = _read_quota(client, path, query)
        if path == "trend-data":
            assert body["data"]["daily_quota_limit"] == (12 if account == first else 23)
        else:
            row = body["result"] if path == "quotas/by-period" else body["results"][0]
            assert row["account_id"] == str(account.pk)
    for account_id in [foreign.pk, "unknown", f"0{foreign.pk}"]:
        denied = _read_quota(client, path, {"account_id": account_id, "period": "daily"}, 403)
        assert denied["success"] is False
        assert "daily-" not in str(denied)


@pytest.mark.django_db
def test_quota_reads_with_no_owned_accounts_do_not_fall_back_to_global(client, quota_accounts):
    first, _, foreign = quota_accounts
    SimulatedAccountModel.objects.filter(user=first.user).update(user=foreign.user)
    assert _read_quota(client, "quotas", {}) == {"success": True, "count": 0, "results": []}
    _read_quota(client, "quotas/by-period", {"period": "daily"}, 404)
    _read_quota(client, "trend-data", {"account_id": "default"}, 404)


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["no_accounts", "missing_quota", "exhausted"])
def test_quota_page_distinguishes_unavailable_from_exhausted(client, quota_accounts, state):
    first, _, foreign = quota_accounts
    query = {"account_id": first.pk}
    if state == "no_accounts":
        SimulatedAccountModel.objects.filter(user=first.user).update(user=foreign.user)
        query = {}
    elif state == "missing_quota":
        DecisionQuotaModel.objects.filter(account_id=str(first.pk)).delete()
    else:
        DecisionQuotaModel.objects.filter(account_id=str(first.pk)).update(used_decisions=12)
    with CaptureQueriesContext(connection) as queries:
        response = client.get("/decision-rhythm/quota/", query)
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert all(
        q["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE ")) for q in queries
    )
    html = response.content.decode()
    if state == "exhausted":
        assert response.context["quota_remaining"] == 0
        assert response.context["quota_usage_percent"] == 100.0
        assert 'class="quota-overview"' in html
    else:
        for key in ("quota_total", "quota_used", "quota_remaining", "quota_usage_percent"):
            assert response.context[key] is None
        assert 'class="quota-overview"' not in html
        assert 'class="quota-progress-bar"' not in html
        if state == "no_accounts":
            assert "暂无可用账户" in html and "默认账户" not in html
        else:
            assert "该账户尚未配置决策配额" in html
            assert 'id="accountSelector"' in html
    assert 'class="btn-config"' not in html


@pytest.mark.django_db
def test_quota_single_account_defaults_require_unambiguous_ownership(client, quota_accounts):
    first, _, foreign = quota_accounts
    _read_quota(client, "quotas/by-period", {"period": "daily"}, 404)
    _read_quota(client, "trend-data", {}, 404)
    SimulatedAccountModel.objects.filter(user=first.user).exclude(pk=first.pk).update(
        user=foreign.user
    )
    body = _read_quota(client, "quotas/by-period", {"period": "daily"})
    assert body["result"]["account_id"] == str(first.pk)
    assert _read_quota(client, "trend-data", {})["data"]["daily_quota_limit"] == 12


@pytest.mark.django_db
def test_staff_quota_management_scope_is_preserved(admin_client, quota_accounts):
    _, _, foreign = quota_accounts
    assert _read_quota(admin_client, "quotas", {})["count"] == 4
    query = {"period": "daily", "account_id": foreign.pk}
    body = _read_quota(admin_client, "quotas/by-period", query)
    assert body["result"]["account_id"] == str(foreign.pk)


@pytest.mark.django_db
def test_quota_page_rejects_foreign_account(client, quota_accounts):
    first, _, foreign = quota_accounts
    with CaptureQueriesContext(connection) as queries:
        for _ in range(2):
            owned = client.get("/decision-rhythm/quota/", {"account_id": first.pk})
            assert owned.status_code == 200
            assert owned.context["quota_total"] == 12
            denied = client.get("/decision-rhythm/quota/", {"account_id": foreign.pk})
            assert denied.status_code == 403
            assert "charset=utf-8" in denied["Content-Type"]
            assert client.get("/decision-rhythm/quota/?account_id=acct-1").status_code == 403
    assert all(
        query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
        for query in queries
    ), [query["sql"].split()[0] for query in queries]


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["requests", "requests/statistics", "requests/foreign-history"])
def test_history_rechecks_owner_before_filtering_or_counting(client, quota_accounts, path):
    first, second, foreign = quota_accounts
    for account, key in [(first, "first"), (second, "second"), (foreign, "foreign"), (None, "old")]:
        recommendation = None
        if account:
            recommendation = UnifiedRecommendationModel.objects.create(
                recommendation_id=f"rec-{key}",
                account_id=str(account.pk),
                security_code="600547.SH",
                side="BUY",
            )
        DecisionRequestModel.objects.create(
            request_id=f"{key}-history",
            asset_class="equity",
            asset_code="600547.SH",
            direction="BUY",
            reason=f"{key} private reason",
            unified_recommendation=recommendation,
        )
    if path == "requests/foreign-history":
        for key in ("foreign", "old", "missing"):
            body = _read_quota(client, f"requests/{key}-history", {}, 404)
            assert body == {"success": False, "error": "Request not found"}
        assert _read_quota(client, "requests/first-history", {})["result"]["reason"] == (
            "first private reason"
        )
        _read_quota(client, "requests/first-history", {"account_id": second.pk}, 404)
    else:
        for query, visible in [
            ({}, {"first", "second"}),
            ({"account_id": second.pk}, {"second"}),
            ({"account_id": first.pk}, {"first"}),
        ]:
            payload = _read_quota(client, path, query)
            if path == "requests":
                assert payload["count"] == len(visible)
                assert {row["request_id"] for row in payload["results"]} == {
                    f"{key}-history" for key in visible
                }
            else:
                stats = payload["result"]
                assert stats["total"] == stats["by_direction"]["BUY"] == len(visible)
                assert sum(stats["by_priority"].values()) == len(visible)
    _read_quota(client, path, {"account_id": foreign.pk}, 403)
    _read_quota(client, path, {"account_id": ""}, 400)
    assert _read_quota(client, "requests", {"asset_code": "000001.SZ"})["count"] == 0
    SimulatedAccountModel.objects.filter(user=first.user).update(user=foreign.user)
    assert _read_quota(client, "requests", {})["count"] == 0
    assert _read_quota(client, "requests/statistics", {})["result"]["total"] == 0
    _read_quota(client, "requests/first-history", {}, 404)


@pytest.mark.django_db
def test_page_limits_history_before_slicing_and_keeps_staff_diagnostics(
    client, quota_accounts, admin_user
):
    first, second, foreign = quota_accounts
    for account, key in [(first, "first"), (second, "second"), (foreign, "foreign")]:
        rec = UnifiedRecommendationModel.objects.create(
            recommendation_id=f"rec-{key}",
            account_id=str(account.pk),
            security_code="600547.SH",
            side="BUY",
        )
        for index in range(22 if key == "foreign" else 1):
            DecisionRequestModel.objects.create(
                request_id=f"{key}-{index}",
                asset_class="equity",
                asset_code="600547.SH",
                direction="BUY",
                unified_recommendation=rec,
            )
    with CaptureQueriesContext(connection) as queries:
        for account, expected in [(first, "first-0"), (second, "second-0"), (first, "first-0")]:
            response = client.get("/decision-rhythm/quota/", {"account_id": account.pk})
            assert response.status_code == 200
            assert [r.request_id for r in response.context["recent_requests"]] == [expected]
            assert b"foreign-" not in response.content
    assert all(
        query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
        for query in queries
    )
    client.force_login(admin_user)
    assert _read_quota(client, "requests", {})["count"] == 24
    assert _read_quota(client, "requests", {"account_id": first.pk})["count"] == 1


@pytest.mark.django_db
def test_quota_names_use_local_master_only_on_cold_and_repeated_reads(client, quota_accounts):
    first, _, _ = quota_accounts
    code = "600547.SH"
    rec = UnifiedRecommendationModel.objects.create(
        recommendation_id="cold-name", account_id=str(first.pk), security_code=code, side="BUY"
    )
    DecisionRequestModel.objects.create(
        request_id="cold-name",
        asset_class="equity",
        asset_code=code,
        direction="BUY",
        unified_recommendation=rec,
    )
    CooldownPeriodModel.objects.create(
        cooldown_id="cold-name", asset_code=code, last_decision_at=timezone.now()
    )
    with (
        patch("apps.asset_analysis.infrastructure.asset_name_resolver.cache") as name_cache,
        patch(
            "apps.equity.infrastructure.stock_info_repository.backfill_asset_master_codes_port"
        ) as backfill,
        CaptureQueriesContext(connection) as queries,
    ):
        name_cache.get.return_value = None
        query = {"account_id": first.pk}
        missing = client.get("/decision-rhythm/quota/", query)
        assert missing.status_code == 200
        backfill.assert_not_called()
        with patch("apps.data_center.composition.get_asset_repository") as repository:
            lookup = repository.return_value.get_by_code
            lookup.return_value = SimpleNamespace(is_active=True, short_name="山东黄金", name="")
            present = client.get("/decision-rhythm/quota/", query)
            assert present.status_code == 200
            lookup.assert_called_once_with(code)
        backfill.assert_not_called()
        name_cache.set.assert_not_called()
    for key in ("active_cooldowns", "recent_requests"):
        assert missing.context[key][0].asset_name == code
        assert present.context[key][0].asset_name == "山东黄金"
    assert all(
        query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
        for query in queries
    )


@pytest.mark.django_db
def test_asset_cooldown_readiness_does_not_publish_raw_history(client, quota_accounts, admin_user):
    now = timezone.now() - timedelta(minutes=30)
    CooldownPeriodModel.objects.create(
        cooldown_id="unscoped-private-id",
        asset_code="600547.SH",
        last_decision_at=now,
        last_execution_at=now,
    )
    for path in ("cooldowns", "cooldowns/by-asset/600547.SH"):
        payload = _read_quota(client, path, {})
        row = payload["results"][0] if path == "cooldowns" else payload["result"]
        assert row["is_decision_ready"] is False
        assert row["is_execution_ready"] is False
        assert row["cooldown_id"] != "unscoped-private-id"
        assert row["last_decision_at"] is row["last_execution_at"] is None
        assert row["decision_ready_in_hours"] == 24
    remaining = _read_quota(client, "cooldowns/remaining-hours", {"asset_code": "600547.SH"})
    assert remaining["result"]["is_active"] is True
    assert remaining["result"]["remaining_hours"] == 24
    response = client.get("/decision-rhythm/quota/", {"account_id": quota_accounts[0].pk})
    assert response.status_code == 200
    assert response.context["active_cooldowns"][0].last_decision_at is None
    assert "上次决策" not in response.content.decode()
    client.force_login(admin_user)
    raw = _read_quota(client, "cooldowns", {})["results"][0]
    assert raw["cooldown_id"] == "unscoped-private-id"
    assert raw["last_decision_at"] == now.isoformat()


@pytest.mark.django_db
def test_decision_quota_list_success_contract(authenticated_client):
    use_case = SimpleNamespace(execute=lambda request: [_quota()])

    with patch(
        "apps.decision_rhythm.interface.quota_api_views.build_list_decision_quotas_use_case",
        return_value=use_case,
    ):
        response = authenticated_client.get("/api/decision-rhythm/quotas/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    payload = response.json()
    assert payload["success"] is True
    assert payload["count"] == 1
    assert payload["results"][0]["quota_id"] == "quota-weekly"
    assert payload["results"][0]["account_id"] == "acct-1"
    assert payload["results"][0]["period"] == "weekly"
    assert payload["results"][0]["remaining_decisions"] == 3


@pytest.mark.django_db
def test_decision_request_list_success_contract(authenticated_client):
    use_case = SimpleNamespace(execute=lambda request: [_decision_request()])

    with patch(
        "apps.decision_rhythm.interface.request_api_views.build_list_decision_requests_use_case",
        return_value=use_case,
    ):
        response = authenticated_client.get("/api/decision-rhythm/requests/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    payload = response.json()
    assert payload["success"] is True
    assert payload["count"] == 1
    assert payload["results"][0]["request_id"] == "request-001"
    assert payload["results"][0]["priority"] == "high"
    assert payload["results"][0]["execution_status"] == "PENDING"


@pytest.mark.django_db
def test_decision_request_detail_success_contract(authenticated_client):
    use_case = SimpleNamespace(execute=lambda request: _decision_request())

    with patch(
        "apps.decision_rhythm.interface.request_api_views.build_get_decision_request_use_case",
        return_value=use_case,
    ):
        response = authenticated_client.get("/api/decision-rhythm/requests/request-001/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    payload = response.json()
    assert payload["success"] is True
    assert payload["result"]["request_id"] == "request-001"
    assert payload["result"]["asset_code"] == "600519.SH"
    assert payload["result"]["execution_target"] == "SIMULATED"


@pytest.mark.django_db
def test_decision_rhythm_summary_success_contract(authenticated_client):
    use_case = SimpleNamespace(
        execute=lambda request: SimpleNamespace(
            success=True,
            summary={
                "quota_status": {"weekly": "available"},
                "pending_requests": 2,
            },
            error=None,
        )
    )

    with patch(
        "apps.decision_rhythm.interface.command_api_views.build_get_rhythm_summary_use_case",
        return_value=use_case,
    ):
        response = authenticated_client.get("/api/decision-rhythm/summary/")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    assert response.json() == {
        "success": True,
        "result": {
            "quota_status": {"weekly": "available"},
            "pending_requests": 2,
        },
    }


@pytest.mark.django_db
def test_decision_rhythm_internal_error_does_not_leak_exception(
    authenticated_client,
):
    use_case = SimpleNamespace(
        execute=lambda request: (_ for _ in ()).throw(
            RuntimeError("database password leaked"),
        )
    )

    with patch(
        "apps.decision_rhythm.interface.command_api_views.build_get_rhythm_summary_use_case",
        return_value=use_case,
    ):
        response = authenticated_client.get("/api/decision-rhythm/summary/")

    assert response.status_code == 500
    assert response.json() == {
        "success": False,
        "error": "Failed to get rhythm summary",
    }


@pytest.mark.django_db
def test_decision_rhythm_submit_rejects_invalid_quota_period(authenticated_client):
    response = authenticated_client.post(
        "/api/decision-rhythm/submit/",
        {
            "asset_code": "000001.SH",
            "asset_class": "equity",
            "direction": "BUY",
            "quota_period": "YEARLY",
        },
        format="json",
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["success"] is False
    assert "quota_period" in str(payload["error"]).lower()


@pytest.mark.django_db
def test_decision_rhythm_precheck_requires_candidate_id(authenticated_client):
    response = authenticated_client.post(
        "/api/decision-workflow/precheck/",
        {},
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["success"] is False


@pytest.mark.django_db
def test_decision_rhythm_reset_quota_rejects_invalid_period(authenticated_client):
    response = authenticated_client.post(
        "/api/decision-rhythm/reset-quota/",
        {"period": "YEARLY"},
        format="json",
    )

    assert response.status_code == 403


@pytest.mark.django_db
def test_decision_rhythm_reset_quota_rejects_unauthenticated_client(api_client):
    response = api_client.post(
        "/api/decision-rhythm/reset-quota/",
        {"account_id": "acct-1", "period": QuotaPeriod.WEEKLY.value},
        format="json",
    )

    assert response.status_code in {401, 403}


@pytest.mark.django_db
def test_decision_rhythm_quota_reads_require_authentication(api_client):
    list_response = api_client.get("/api/decision-rhythm/quotas/")
    trend_response = api_client.get("/api/decision-rhythm/trend-data/?days=7")

    assert list_response.status_code in {401, 403}
    assert trend_response.status_code in {401, 403}


@pytest.mark.django_db
def test_decision_rhythm_quota_update_requires_admin(authenticated_client):
    response = authenticated_client.post(
        "/api/decision-rhythm/quota/update/",
        {
            "account_id": "acct-1",
            "period": QuotaPeriod.WEEKLY.value,
            "max_decisions": 10,
            "max_executions": 5,
        },
        content_type="application/json",
    )

    assert response.status_code == 403


@pytest.mark.django_db
def test_decision_rhythm_quota_update_rejects_invalid_numeric_for_admin(
    admin_client,
):
    response = admin_client.post(
        "/api/decision-rhythm/quota/update/",
        {
            "account_id": "acct-1",
            "period": QuotaPeriod.WEEKLY.value,
            "max_decisions": "invalid-number",
            "max_executions": 5,
        },
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["success"] is False


@pytest.mark.django_db
def test_decision_rhythm_quota_update_serializes_period_for_admin(admin_client):
    """A successful quota update must expose the domain enum as JSON text."""

    response = admin_client.post(
        "/api/decision-rhythm/quota/update/",
        {
            "account_id": "acct-m5",
            "period": QuotaPeriod.DAILY.value,
            "max_decisions": 12,
            "max_executions": 6,
        },
        format="json",
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["account_id"] == "acct-m5"
    assert payload["period"] == QuotaPeriod.DAILY.value
    assert payload["max_decisions"] == 12
    assert payload["max_executions"] == 6


@pytest.mark.django_db
def test_decision_rhythm_reset_quota_rejects_invalid_period_for_admin(admin_client):
    response = admin_client.post(
        "/api/decision-rhythm/reset-quota/",
        {"account_id": "acct-1", "period": "YEARLY"},
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["success"] is False


@pytest.mark.django_db
def test_decision_rhythm_reset_quota_resets_only_selected_account_period(admin_client):
    target = DecisionQuotaModel.objects.create(
        quota_id="quota-acct-1-weekly",
        account_id="acct-1",
        period=QuotaPeriod.WEEKLY.value,
        max_decisions=10,
        max_execution_count=5,
        used_decisions=7,
        used_executions=3,
    )
    untouched_period = DecisionQuotaModel.objects.create(
        quota_id="quota-acct-1-daily",
        account_id="acct-1",
        period=QuotaPeriod.DAILY.value,
        max_decisions=5,
        max_execution_count=2,
        used_decisions=4,
        used_executions=1,
    )
    other_account = DecisionQuotaModel.objects.create(
        quota_id="quota-acct-2-weekly",
        account_id="acct-2",
        period=QuotaPeriod.WEEKLY.value,
        max_decisions=10,
        max_execution_count=5,
        used_decisions=6,
        used_executions=2,
    )

    response = admin_client.post(
        "/api/decision-rhythm/reset-quota/",
        {"account_id": "acct-1", "period": QuotaPeriod.WEEKLY.value},
        format="json",
    )

    assert response.status_code == 200
    assert response.json()["account_id"] == "acct-1"
    assert response.json()["reset_periods"] == [QuotaPeriod.WEEKLY.value]
    target.refresh_from_db()
    untouched_period.refresh_from_db()
    other_account.refresh_from_db()
    assert (target.used_decisions, target.used_executions) == (0, 0)
    assert (untouched_period.used_decisions, untouched_period.used_executions) == (4, 1)
    assert (other_account.used_decisions, other_account.used_executions) == (6, 2)


@pytest.mark.django_db
def test_decision_rhythm_reset_quota_resets_all_periods_for_selected_account(admin_client):
    target_quotas = [
        DecisionQuotaModel.objects.create(
            quota_id=f"quota-acct-1-{period.value}",
            account_id="acct-1",
            period=period.value,
            max_decisions=10,
            max_execution_count=5,
            used_decisions=7,
            used_executions=3,
        )
        for period in QuotaPeriod
    ]
    other_account = DecisionQuotaModel.objects.create(
        quota_id="quota-acct-2-monthly",
        account_id="acct-2",
        period=QuotaPeriod.MONTHLY.value,
        max_decisions=10,
        max_execution_count=5,
        used_decisions=6,
        used_executions=2,
    )

    response = admin_client.post(
        "/api/decision-rhythm/reset-quota/",
        {"account_id": "acct-1"},
        format="json",
    )

    assert response.status_code == 200
    assert response.json()["account_id"] == "acct-1"
    assert response.json()["reset_periods"] == [period.value for period in QuotaPeriod]
    for quota in target_quotas:
        quota.refresh_from_db()
        assert (quota.used_decisions, quota.used_executions) == (0, 0)
    other_account.refresh_from_db()
    assert (other_account.used_decisions, other_account.used_executions) == (6, 2)


@pytest.mark.django_db
def test_decision_rhythm_reset_quota_rejects_missing_account_quotas(admin_client):
    response = admin_client.post(
        "/api/decision-rhythm/reset-quota/",
        {"account_id": "missing-account"},
        format="json",
    )

    assert response.status_code == 400
    assert response.json() == {
        "success": False,
        "error": "未找到对应配额",
    }


@pytest.mark.django_db
def test_decision_rhythm_classic_pages_publish_role_appropriate_tui_links(
    client,
    test_user,
    admin_user,
):
    anonymous_quota = client.get("/decision-rhythm/quota/")
    assert anonymous_quota.status_code == 302

    client.force_login(test_user)
    quota_response = client.get("/decision-rhythm/quota/")
    config_response = client.get("/decision-rhythm/config/")
    assert quota_response.status_code == 200
    assert (
        "/tui/?screen=command-center.decision-flow&amp;action=decision-rhythm.quota-list"
        in quota_response.content.decode()
    )
    assert config_response.status_code == 302

    client.force_login(admin_user)
    assert b'class="btn-config"' in client.get("/decision-rhythm/quota/").content
    admin_response = client.get("/decision-rhythm/config/?account_id=acct-1")
    assert admin_response.status_code == 200
    assert (
        "/tui/?screen=command-center.decision-flow&amp;action=decision-rhythm.quota-update"
        in admin_response.content.decode()
    )


@pytest.mark.django_db
def test_decision_workspace_recommendations_reject_invalid_page(
    authenticated_client,
    owned_account,
    settings,
):
    settings.DECISION_WORKSPACE_V2_ENABLED = True

    response = authenticated_client.get(
        f"/api/decision/workspace/recommendations/?account_id={owned_account.id}&page=bad"
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["success"] is False
    assert "page" in payload["error"]


@pytest.mark.django_db
def test_valuation_recalculate_rejects_non_object_body(authenticated_client):
    response = authenticated_client.post(
        "/api/valuation/recalculate/",
        ["not", "an", "object"],
        format="json",
    )

    assert response.status_code == 400
    assert response.json() == {
        "success": False,
        "error": "request body must be a JSON object",
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("payload", "expected_error"),
    [
        (
            {"security_code": "000001.SZ", "fair_value": "-1"},
            "valuation prices must be positive",
        ),
        (
            {
                "security_code": "000001.SZ",
                "fair_value": "10",
                "valuation_method": "unknown",
            },
            "unsupported valuation_method",
        ),
        (
            {
                "security_code": "000001.SZ",
                "fair_value": "10",
                "input_parameters": "not-an-object",
            },
            "input_parameters must be a JSON object",
        ),
    ],
)
def test_valuation_recalculate_rejects_invalid_financial_input(
    authenticated_client,
    payload,
    expected_error,
):
    response = authenticated_client.post(
        "/api/valuation/recalculate/",
        payload,
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["error"] == expected_error


@pytest.mark.django_db
def test_invalidation_ai_draft_normalizes_non_object_meta(authenticated_client):
    ai_result = {
        "status": "success",
        "content": '{"logic":"AND","conditions":[],"meta":"invalid"}',
        "provider_used": "test-provider",
        "model": "test-model",
    }

    with patch(
        "apps.decision_rhythm.interface.valuation_api_views.generate_chat_completion",
        return_value=ai_result,
    ):
        response = authenticated_client.post(
            "/api/decision/workspace/invalidation/ai-draft/",
            {"security_code": "000001.SZ"},
            format="json",
        )

    assert response.status_code == 200
    meta = response.json()["data"]["draft"]["meta"]
    assert meta["security_code"] == "000001.SZ"
    assert meta["side"] == "BUY"
