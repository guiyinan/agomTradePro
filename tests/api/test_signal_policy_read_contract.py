"""DATA-18 read contracts across Django authentication, DRF and persisted rows."""

from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.policy.infrastructure.models import PolicyIngestionConfig, PolicyLog
from apps.signal.infrastructure.models import InvestmentSignalModel

pytestmark = pytest.mark.django_db


@pytest.fixture
def reader(api_client, auth_user):
    api_client.force_login(auth_user)
    return api_client


@pytest.fixture
def signals(auth_user):
    other = get_user_model().objects.create_user(username="second_reader")
    rows = []
    for owner, code, status in [
        (None, "510300.SH", "approved"),
        (auth_user, "510300.SH", "approved"),
        (auth_user, "600000.SH", "approved"),
        (auth_user, "510300.SH", "pending"),
        (other, "510300.SH", "approved"),
    ]:
        rows.append(
            InvestmentSignalModel.objects.create(
                user=owner,
                asset_code=code,
                asset_class="a_share_growth",
                direction="LONG",
                logic_desc="Recovery",
                invalidation_description="PMI below 50 for two consecutive months",
                target_regime="Recovery",
                status=status,
            )
        )
    InvestmentSignalModel.objects.filter(pk__in=[row.pk for row in rows]).update(
        created_at=timezone.now()
    )
    return rows


def _read(client, path, params=None, status=200, method="get"):
    with CaptureQueriesContext(connection) as queries:
        response = getattr(client, method)(path, params or {})
    assert response.status_code == status
    assert response["Content-Type"].startswith("application/json")
    assert all(
        query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
        for query in queries
    ), [query["sql"].split()[0] for query in queries]
    return response.json()


@pytest.mark.parametrize(
    ("path", "filters", "expected"),
    [
        ("", {}, [3, 2, 1, 0]),
        ("", {"status": "approved"}, [2, 1, 0]),
        ("", {"asset_code": "510300.sh"}, [3, 1, 0]),
        ("active/", {"status": "pending"}, [2, 1, 0]),
        ("", {"include_test": "true", "search": "Recovery"}, [3, 2, 1, 0]),
    ],
)
def test_signal_visibility_precedes_filters(reader, signals, path, filters, expected):
    rows = _read(reader, f"/api/signal/{path}", filters)
    assert [row["id"] for row in rows] == [signals[i].pk for i in expected]


@pytest.mark.parametrize("path", ["", "active/"])
@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("asset_code", ["510300.SH", ""]),
        ("asset_class", ["a_share_growth", "a_share_growth"]),
        ("status", ["approved", "pending"]),
        ("direction", ["LONG", "SHORT"]),
        ("search", ["missing", "Recovery"]),
        ("include_test", ["false", "true"]),
        ("limit", ["501", "1"]),
        ("offset", ["-1", "0"]),
    ],
)
def test_signal_repeated_query_fields_rejected_before_lookup(reader, signals, path, field, values):
    with CaptureQueriesContext(connection) as queries:
        _read(reader, f"/api/signal/{path}", {field: values}, status=400)
    assert not any(InvestmentSignalModel._meta.db_table in query["sql"] for query in queries)


def test_signal_filtered_pages_and_empty_tail_are_read_only(reader, signals):
    for offset, expected in [(0, [signals[1].pk]), (1, [signals[0].pk]), (2, []), (2, [])]:
        params = {"status": "approved", "asset_code": "510300.SH", "limit": 1, "offset": offset}
        assert [row["id"] for row in _read(reader, "/api/signal/", params)] == expected


def test_signal_statistics_follow_reader_scope(reader, signals):
    stats = _read(reader, "/api/signal/stats/")["stats"]
    assert (stats["total"], stats["approved"], stats["pending"]) == (4, 3, 1)


def test_other_reader_and_staff_have_distinct_scopes(reader, signals, auth_user):
    reader.force_login(signals[-1].user)
    rows = _read(reader, "/api/signal/")
    assert [row["id"] for row in rows] == [signals[-1].pk, signals[0].pk]
    auth_user.is_staff = True
    auth_user.save(update_fields=["is_staff"])
    reader.force_login(auth_user)
    rows = _read(reader, "/api/signal/")
    assert [row["id"] for row in rows] == [row.pk for row in reversed(signals)]
    assert _read(reader, f"/api/signal/{signals[-1].pk}/")["id"] == signals[-1].pk


def test_classic_management_uses_reader_scope(reader, signals, monkeypatch):
    from apps.asset_analysis.infrastructure import asset_name_resolver
    from apps.signal.application import query_services

    lookups = []

    def names(source, codes):
        lookups.append((source, codes))
        return {"510300.SH": "Local ETF"}

    monkeypatch.setattr(asset_name_resolver, "_resolve_names", names)
    monkeypatch.setattr(query_services, "get_current_regime_payload", lambda: {})
    monkeypatch.setattr(query_services, "get_recommended_assets_payload", lambda regime: {})
    monkeypatch.setattr(query_services, "get_available_indicators_for_frontend", lambda: [])
    response = reader.get("/signal/manage/")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert lookups == [("canonical_asset", {"510300.SH", "600000.SH"})]
    assert [row.asset_name for row in response.context["signals"]] == [
        "Local ETF",
        "600000.SH",
        "Local ETF",
        "Local ETF",
    ]
    assert [row.pk for row in response.context["signals"]] == [
        row.pk for row in reversed(signals[:-1])
    ]
    assert response.context["stats"]["total"] == 4


def test_signal_detail_and_validation_hide_other_users(reader, signals):
    for row in signals[:2]:
        assert _read(reader, f"/api/signal/{row.pk}/")["id"] == row.pk
    foreign = f"/api/signal/{signals[-1].pk}/"
    missing = _read(reader, "/api/signal/99999999/", status=404)
    assert _read(reader, foreign, status=404) == missing
    assert _read(reader, foreign + "validate/", status=404, method="post") == missing


def test_read_denials_are_json_and_do_not_write(reader, signals, client):
    for url in ("/api/signal/", "/api/policy/status/"):
        _read(client, url, status=403)
        _read(reader, url, {"user_id": signals[-1].user_id}, status=400)
    for query in ({"offset": -1}, {"limit": 501}, {"status": "unknown"}):
        _read(reader, "/api/signal/", query, status=400)
    _read(reader, "/api/policy/status/", {"as_of_date": "invalid"}, status=400)
    _read(reader, f"/api/signal/{signals[-1].pk}/approve/", status=403, method="post")


def test_policy_cutoff_and_review_are_read_only(reader):
    start = date(2026, 11, 17)
    PolicyLog.objects.bulk_create(
        [
            PolicyLog(
                event_date=start + timedelta(days=days),
                level=level,
                title="Policy classification",
                description="Policy observation",
                evidence_url="https://example.org/source",
                gate_effective=effective,
            )
            for days, level, effective in [(0, "P0", True), (1, "PX", False), (2, "PX", True)]
        ]
    )
    for days, gear, observed, reason in [
        (-1, "unclassified", None, "policy_source_observation_missing"),
        (1, "neutral", start.isoformat(), ""),
        (2, "unclassified", "2026-11-19", "policy_unclassified_manual_review"),
    ]:
        query = {"as_of_date": (start + timedelta(days=days)).isoformat()}
        for _ in range(2):
            body = _read(reader, "/api/policy/status/", query)
            assert body["observed_at"] == observed
            assert body["current_gear"] == gear
            assert body["blocked_reason"] == reason
            assert body["must_not_use_for_decision"] is bool(reason)
            assert body["requires_manual_approval"] is bool(reason)


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("status", {"as_of_date": ["2024-01-01", "2024-01-02"]}),
        ("status", {"as_of_date": ""}),
        ("events", {"start_date": ["2024-01-01", "2024-01-02"], "end_date": "2024-01-03"}),
        ("events", {"start_date": "2024-01-01", "end_date": "2024-01-03", "level": ["P1", "P2"]}),
        ("workbench/items", {"level": ["P0", "P2"]}),
        ("workbench/items", {"limit": [1, 10]}),
        ("workbench/items", {"offset": [1, 0]}),
        ("workbench/items", {"start_date": "2024-01-02", "end_date": "2024-01-01"}),
    ],
)
def test_policy_read_rejects_ambiguous_filters(reader, path, params):
    _read(reader, f"/api/policy/{path}/", params, status=400)


def test_policy_reader_matches_sdk_and_mcp_without_writes(reader, auth_user, monkeypatch):
    """Exercise authenticated DRF reads using the SDK transport and real MCP dispatcher."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "sdk"))
    from agomtradepro import AgomTradeProClient
    from agomtradepro_mcp import audit, rbac, server

    assert not auth_user.is_staff
    monkeypatch.setenv("AGOMTRADEPRO_MCP_ENFORCE_RBAC", "true")
    monkeypatch.setenv("AGOMTRADEPRO_API_TOKEN", "offline-synthetic")
    monkeypatch.setenv("AGOMTRADEPRO_BASE_URL", "http://127.0.0.1")
    monkeypatch.setattr(
        rbac, "_get_backend_profile", lambda: {"user_id": auth_user.pk, "rbac_role": "read_only"}
    )
    monkeypatch.setattr(audit, "_audit_logger", MagicMock())
    requests = []
    endpoints = {
        "/api/policy/status/",
        "/api/policy/workbench/summary/",
        "/api/policy/workbench/bootstrap/",
        "/api/policy/workbench/items/",
    }

    def transport(self, method, endpoint, *, params=None):
        assert method == "GET"
        assert endpoint in endpoints
        payload = _read(reader, endpoint, params)
        requests.append((endpoint, payload.get("blocked_reason")))
        return payload

    monkeypatch.setattr(AgomTradeProClient, "_request", transport)
    assert not PolicyIngestionConfig.objects.exists()
    assert not PolicyLog.objects.exists()
    policy = AgomTradeProClient().policy
    for day, (level, gear, reason) in enumerate(
        [
            (None, "unclassified", "policy_source_observation_missing"),
            ("P0", "neutral", ""),
            ("P1", "tightening", ""),
            ("P2", "stimulus", "policy_manual_approval_required"),
            ("P3", "stimulus", "policy_manual_approval_required"),
            ("PX", "unclassified", "policy_unclassified_manual_review"),
        ],
        start=1,
    ):
        observed = date(2020, 1, day)
        if level:
            PolicyLog.objects.create(
                event_date=observed,
                level=level,
                title="Classification",
                description="Synthetic observation",
                evidence_url="https://example.org/source",
                gate_effective=True,
            )
        status = server.CORE_DISPATCHER.call(
            capability_key="system.read.policy.status", arguments={}
        )
        assert status["status"] == "completed"
        body = status["result"]
        assert body["current_level"] == (level or "P0")
        assert body["current_gear"] == gear
        assert body["blocked_reason"] == reason
        assert requests[-1] == ("/api/policy/status/", reason)
        assert body["requires_manual_approval"] is bool(reason)
        assert body["must_not_use_for_decision"] is bool(reason)
        assert body["observed_at"] == (observed.isoformat() if level else None)
        assert ("不可用于决策" in server.resource_policy_status()) == bool(reason)
        summary = policy.get_workbench_summary()
        bootstrap = server.CORE_DISPATCHER.call(
            capability_key="policy.read.workbench.bootstrap", arguments={}
        )
        assert bootstrap["status"] == "completed"
        nested = bootstrap["result"]["summary"]
        assert nested["policy_level"] == summary.policy_level == (level or "P0")
        assert nested["must_not_use_for_decision"] is summary.must_not_use_for_decision is True
        assert (
            nested["requires_manual_approval"]
            is summary.requires_manual_approval
            is (level in ("PX", "P2", "P3"))
        )
        assert nested["blocked_reason"] == summary.blocked_reason
        assert not PolicyIngestionConfig.objects.exists()
    assert len(requests) == 24

    target = PolicyLog.objects.get(level="P1")
    endpoints.add(f"/api/policy/workbench/items/{target.pk}/")
    event = policy.get_event(target.pk)
    assert (event.id, event.event_date, event.gear) == (target.pk, target.event_date, "tightening")
    tail = policy.get_workbench_items(tab="all", page=4, page_size=2)
    assert (tail.items, tail.total_count, tail.page, tail.page_size) == ([], 5, 4, 2)
    assert not PolicyIngestionConfig.objects.exists()
