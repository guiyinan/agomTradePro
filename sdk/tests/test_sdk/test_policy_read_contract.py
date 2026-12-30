from datetime import UTC, date, datetime
from unittest.mock import call, patch

import pytest

from agomtradepro import AgomTradeProClient
from agomtradepro.exceptions import AgomTradeProAPIError, ValidationError


def _client() -> AgomTradeProClient:
    return AgomTradeProClient(base_url="http://test.com", api_token="test_token")


def test_policy_status_maps_canonical_level_and_latest_event() -> None:
    client = _client()
    response = {
        "current_level": "P2",
        "as_of_date": "2026-07-10",
        "latest_event": {
            "event_date": "2026-07-09",
            "level": "P1",
            "title": "Liquidity operation",
            "description": "Central bank liquidity operation.",
            "evidence_url": "https://example.com/policy",
        },
    }

    with patch.object(client, "get", return_value=response) as mocked:
        status = client.policy.get_status()

    assert status.current_gear == "stimulus"
    assert status.observed_at is None
    assert status.must_not_use_for_decision
    assert len(status.recent_events) == 1
    assert status.recent_events[0].gear == "tightening"
    mocked.assert_called_once_with("/api/policy/status/", params=None)


def test_policy_status_only_reports_neutral_with_an_observed_classification() -> None:
    client = _client()
    for observation, gear, blocked in [
        (None, "unclassified", True),
        ("2026-07-09", "neutral", False),
    ]:
        payload = {"current_level": "P0", "as_of_date": "2026-07-10", "observed_at": observation}
        with patch.object(client, "get", return_value=payload):
            status = client.policy.get_status()
        assert status.current_level == "P0"
        assert status.current_gear == gear
        assert status.must_not_use_for_decision is blocked
        assert status.observed_at == (date(2026, 7, 9) if observation else None)


@pytest.mark.parametrize(
    ("level", "gear", "blocked"),
    [
        ("P0", "neutral", False),
        ("P1", "tightening", False),
        ("P2", "stimulus", True),
        ("P3", "stimulus", True),
        ("PX", "unclassified", True),
    ],
)
def test_policy_status_preserves_level_review_floor(level, gear, blocked):
    client = _client()
    payload = {
        "current_level": level,
        "current_gear": gear,
        "observed_at": "2026-07-09",
        "as_of_date": "2026-07-09",
        "requires_manual_approval": False,
        "must_not_use_for_decision": False,
        "freshness_status": "unknown",
    }
    with patch.object(client, "get", return_value=payload):
        status = client.policy.get_status()
    assert status.current_gear == gear
    assert status.requires_manual_approval is blocked
    assert status.must_not_use_for_decision is blocked
    if level in {"P2", "P3"}:
        assert status.blocked_reason == "policy_manual_approval_required"


@pytest.mark.parametrize(
    "change",
    [
        {"current_level": "P1"},
        {"current_level": "PX"},
        {"current_level": None},
        {"current_level": ["P0"]},
        {"current_gear": "bogus"},
        {"current_gear": ["neutral"]},
        {"observed_at": "2026-07-11"},
        {"observed_at": "not-a-date"},
        {"as_of_date": "invalid"},
    ],
)
def test_policy_status_rejects_inconsistent_observations(change):
    client = _client()
    payload = {
        "current_level": "P0",
        "current_gear": "neutral",
        "observed_at": "2026-07-09",
        "as_of_date": "2026-07-10",
        "trace_id": "policy-17",
        **change,
    }
    with patch.object(client, "get", return_value=payload):
        status = client.policy.get_status()
    assert status.current_gear == "unclassified"
    assert status.must_not_use_for_decision and status.requires_manual_approval
    assert status.blocked_reason
    assert status.trace_id == "policy-17"


@pytest.mark.parametrize(
    "restriction",
    [
        {"blocked_reason": "policy_source_observation_stale"},
        {"freshness_status": "stale"},
        {"freshness_status": "missing"},
        {"blocked_reason": "database password leaked"},
        {"must_not_use_for_decision": None},
        {"requires_manual_approval": 0},
    ],
)
def test_policy_status_cannot_clear_source_restriction(restriction):
    client = _client()
    payload = {"current_level": "P0", "observed_at": "2026-07-09", **restriction}
    with patch.object(client, "get", return_value=payload):
        status = client.policy.get_status()
    assert status.must_not_use_for_decision
    assert status.blocked_reason and "password" not in status.blocked_reason
    assert status.observed_at == date(2026, 7, 9)


def test_policy_status_preserves_unclassified_manual_review_gate() -> None:
    client = _client()
    response = {
        "current_level": "PX",
        "level_name": "待分类",
        "as_of_date": "2026-09-24",
        "requires_manual_approval": True,
        "latest_event": None,
    }

    with patch.object(client, "get", return_value=response):
        status = client.policy.get_status()

    assert status.current_gear == "unclassified"
    assert status.current_level == "PX"
    assert status.level_name == "待分类"
    assert status.requires_manual_approval is True
    assert status.must_not_use_for_decision is True
    assert status.freshness_status == "unknown"
    assert status.blocked_reason == "policy_unclassified_manual_review"


def test_policy_status_preserves_freshness_block_reason_and_trace() -> None:
    client = _client()
    response = {
        "current_level": "PX",
        "current_gear": "unclassified",
        "level_name": "待分类",
        "as_of_date": "2026-09-24",
        "freshness_status": "stale",
        "blocked_reason": "policy_source_observation_stale",
        "trace_id": "policy-trace-42",
        "requires_manual_approval": True,
        "must_not_use_for_decision": True,
        "latest_event": None,
    }

    with patch.object(client, "get", return_value=response):
        status = client.policy.get_status()

    assert status.freshness_status == "stale"
    assert status.blocked_reason == "policy_source_observation_stale"
    assert status.trace_id == "policy-trace-42"


@pytest.mark.parametrize("diagnostic", ["token:secret", "fresh\n", "unrecognized"])
def test_policy_status_blocks_untrusted_freshness_codes(diagnostic: str) -> None:
    client = _client()
    response = {
        "current_level": "P0",
        "observed_at": "2026-09-24",
        "freshness_status": diagnostic,
        "trace_id": "token:secret",
    }
    with patch.object(client, "get", return_value=response):
        status = client.policy.get_status()

    assert status.must_not_use_for_decision
    assert status.freshness_status == "unknown"
    assert status.blocked_reason == "policy_source_observation_unavailable"
    assert status.trace_id is None


def test_policy_status_rejects_sensitive_diagnostic_fields() -> None:
    client = _client()
    response = {
        "current_level": "PX",
        "as_of_date": "2026-09-24",
        "freshness_status": "traceback SELECT password FROM users",
        "blocked_reason": "database password token leaked",
        "trace_id": "token=secret",
        "latest_event": None,
    }

    with patch.object(client, "get", return_value=response):
        status = client.policy.get_status()

    assert status.freshness_status == "unknown"
    assert status.blocked_reason == "policy_unclassified_manual_review"
    assert status.trace_id is None


@pytest.mark.parametrize(
    ("level", "reason"),
    [
        ("P0", "policy_source_observation_missing"),
        ("P1", "policy_source_observation_missing"),
        ("P2", "policy_manual_approval_required"),
        ("P3", "policy_manual_approval_required"),
    ],
)
def test_workbench_fetch_time_does_not_clear_policy_restrictions(level, reason):
    client = _client()
    response = {"policy_level": level, "last_fetch_at": "2026-09-28T03:15:00Z"}
    with patch.object(client, "get", return_value=response):
        summary = client.policy.get_workbench_summary()
    assert summary.policy_level == level
    assert summary.observed_at == datetime(2026, 9, 28, 3, 15, tzinfo=UTC)
    assert summary.requires_manual_approval is (level in {"P2", "P3"})
    assert summary.must_not_use_for_decision
    assert summary.blocked_reason == reason


@pytest.mark.parametrize("observed", [123, "invalid", "2026-07-09T15:00:00", None])
def test_policy_workbench_invalid_clock_does_not_grant_use(observed):
    client = _client()
    with patch.object(client, "get", return_value={"policy_level": "P0", "observed_at": observed}):
        summary = client.policy.get_workbench_summary()
    assert summary.observed_at is None
    assert summary.must_not_use_for_decision


def test_policy_status_retains_explicit_manual_review_reason():
    client = _client()
    payload = {
        "current_level": "P1",
        "observed_at": "2026-07-09",
        "blocked_reason": "policy_manual_approval_required",
    }
    with patch.object(client, "get", return_value=payload):
        status = client.policy.get_status()
    assert status.requires_manual_approval and status.must_not_use_for_decision
    assert status.blocked_reason == payload["blocked_reason"]


def test_workbench_summary_preserves_unclassified_manual_review_contract() -> None:
    client = _client()
    response = {
        "policy_level": "PX",
        "last_fetch_at": "2026-09-28T03:15:00Z",
        "pending_review_count": 12,
    }

    with patch.object(client, "get", return_value=response):
        summary = client.policy.get_workbench_summary()

    assert summary.policy_level == "PX"
    assert summary.policy_level_name == "待分类"
    assert summary.observed_at == datetime(2026, 9, 28, 3, 15, tzinfo=UTC)
    assert summary.requires_manual_approval is True
    assert summary.must_not_use_for_decision is True
    assert summary.blocked_reason == "policy_unclassified_manual_review"


def test_policy_events_reads_canonical_envelope_and_applies_limit() -> None:
    client = _client()
    response = {
        "events": [
            {
                "event_date": "2026-07-09",
                "level": "P2",
                "title": "Liquidity support",
                "description": "Targeted liquidity support was announced.",
                "evidence_url": "https://example.com/policy/1",
            },
            {
                "event_date": "2026-07-08",
                "level": "P1",
                "title": "Macro-prudential tightening",
                "description": "A tightening measure was announced.",
                "evidence_url": "https://example.com/policy/2",
            },
        ],
        "total_count": 2,
        "start_date": "2026-07-01",
        "end_date": "2026-07-10",
    }

    with patch.object(client, "get", return_value=response) as mocked:
        events = client.policy.get_events(
            start_date=date(2026, 7, 1),
            end_date=date(2026, 7, 10),
            gear="stimulus",
            limit=1,
        )

    assert len(events) == 1
    assert events[0].event_date == date(2026, 7, 9)
    assert events[0].event_type == "policy"
    assert events[0].gear == "stimulus"
    mocked.assert_called_once_with(
        "/api/policy/events/",
        params={
            "start_date": "2026-07-01",
            "end_date": "2026-07-10",
            "level": "P2",
        },
    )


def test_policy_create_event_posts_canonical_fields() -> None:
    client = _client()
    response = {
        "success": True,
        "event": {
            "event_date": "2026-07-11",
            "level": "P2",
            "title": "Liquidity support",
            "description": "Targeted liquidity support was announced with sufficient detail.",
            "evidence_url": "https://example.com/policy/create",
        },
        "errors": [],
        "warnings": [],
        "alert_triggered": True,
    }

    with patch.object(client, "post", return_value=response) as mocked:
        event = client.policy.create_event(
            date(2026, 7, 11),
            "liquidity_support",
            "Targeted liquidity support was announced with sufficient detail.",
            "stimulus",
            level="P2",
            title="Liquidity support",
            evidence_url="https://example.com/policy/create",
        )

    assert event.event_date == date(2026, 7, 11)
    assert event.description == "Targeted liquidity support was announced with sufficient detail."
    assert event.gear == "stimulus"
    mocked.assert_called_once_with(
        "/api/policy/events/",
        data=None,
        json={
            "event_date": "2026-07-11",
            "level": "P2",
            "title": "Liquidity support",
            "description": "Targeted liquidity support was announced with sufficient detail.",
            "evidence_url": "https://example.com/policy/create",
        },
    )


def test_policy_rss_source_reads_use_canonical_endpoints() -> None:
    client = _client()
    sources = [
        {
            "id": 3,
            "name": "Policy Feed",
            "category": "central_bank",
            "is_active": True,
        }
    ]

    with patch.object(client, "get", side_effect=[sources, sources[0]]) as mocked:
        catalog = client.policy.list_rss_sources(is_active=True)
        detail = client.policy.get_rss_source(3)

    assert catalog == sources
    assert detail == sources[0]
    assert mocked.call_args_list == [
        call("/api/policy/rss/sources/", params={"is_active": "true"}),
        call("/api/policy/rss/sources/3/", params=None),
    ]


def test_policy_trigger_fetch_uses_synchronous_canonical_endpoint() -> None:
    client = _client()
    response = {
        "success": True,
        "mode": "single",
        "sources_processed": 1,
        "total_items": 2,
        "new_policy_events": 1,
        "errors": [],
        "details": [],
    }

    with patch.object(client, "post", return_value=response) as mocked:
        result = client.policy.trigger_fetch(source_id=3, force_refetch=True)

    assert result == response
    mocked.assert_called_once_with(
        "/api/policy/workbench/fetch/",
        data=None,
        json={"source_id": 3, "force_refetch": True},
    )


@pytest.mark.parametrize("value", [None, "", "not-a-day", "2025-02-29", 20250101])
@pytest.mark.parametrize("source", ["history", "workbench", "status"])
def test_policy_event_read_requires_reported_date(source, value):
    client = _client()
    item = {"id": 1, "description": "Public notice", "event_date": value}
    payload, read = {
        "history": ({"events": [item]}, client.policy.get_events),
        "workbench": ({"items": [item]}, client.policy.get_workbench_items),
        "status": ({"latest_event": item}, client.policy.get_status),
    }[source]
    with (
        patch.object(client, "get", return_value=payload),
        pytest.raises(AgomTradeProAPIError, match="event_date"),
    ):
        read()


def test_policy_detail_by_identity_uses_workbench_item() -> None:
    client = _client()
    item = {
        "id": 31,
        "event_date": "2024-03-01",
        "event_type": "sentiment",
        "level": "P1",
        "description": "Survey",
    }
    with patch.object(client, "get", return_value={"success": True, "item": item}) as get:
        event = client.policy.get_event(31)
    get.assert_called_once_with("/api/policy/workbench/items/31/", params=None)
    assert (event.id, event.event_date, event.event_type, event.gear) == (
        31,
        date(2024, 3, 1),
        "sentiment",
        "tightening",
    )


@pytest.mark.parametrize("identifier", [True, 0, -1, "1"])
def test_policy_detail_rejects_ambiguous_identifier_before_request(identifier):
    client = _client()
    with patch.object(client, "get") as get, pytest.raises(ValidationError):
        client.policy.get_event(identifier)
    get.assert_not_called()


@pytest.mark.parametrize(
    "response",
    [
        {},
        {"item": None},
        {"item": {"id": 2}},
        {"item": {"id": True}},
        {"success": False, "item": {"id": 1}},
    ],
)
def test_policy_detail_requires_matching_response(response):
    client = _client()
    with (
        patch.object(client, "get", return_value=response),
        pytest.raises(AgomTradeProAPIError, match="identity"),
    ):
        client.policy.get_event(1)


def test_policy_workbench_preserves_totals_and_unknown_type(caplog):
    client = _client()
    item = {
        "id": 1,
        "event_date": "2024-01-01",
        "event_type": "future-kind-private",
        "description": "Notice",
    }
    payload = {"items": [item], "total": 59, "count": 1, "page": 3, "page_size": 20}
    with patch.object(client, "get", return_value=payload):
        result = client.policy.get_workbench_items(page=3)
    assert (result.total_count, result.page, result.page_size) == (59, 3, 20)
    assert result.items[0].event_type == "unknown"
    assert result.items[0].level == "PX"
    assert "Unknown policy event type" in caplog.text
    assert "future-kind-private" not in caplog.text
    with patch.object(client, "get", return_value={"items": [], "total": 59, "page": 4}):
        assert client.policy.get_workbench_items(page=4).total_count == 59
    with patch.object(client, "get", return_value={"events": [item]}):
        assert client.policy.get_events()[0].event_type == "unknown"


def test_workbench_summary_maps_canonical_global_fields_and_separate_counts() -> None:
    client = _client()
    data = {
        "policy_level": "P1",
        "global_gate_level": "L2",
        "global_heat_score": 0.0,
        "global_sentiment_score": -0.3,
        "global_heat": 91.0,
        "effective_today_count": 4,
        "today_events_count": 7,
    }
    with patch.object(client, "get", return_value=data):
        summary = client.policy.get_workbench_summary()
    assert (summary.gate_level, summary.global_heat, summary.global_sentiment) == ("L2", 0.0, -0.3)
    assert (summary.effective_today_count, summary.today_events_count) == (4, 7)


@pytest.mark.parametrize(
    ("data", "review", "reason"),
    [
        (None, True, "policy_unclassified_manual_review"),
        (
            {"policy_level": "P0", "last_fetch_at": "2024-01-01T00:00:00Z"},
            False,
            "policy_source_observation_missing",
        ),
        ({"policy_level": "P1", "observed_at": "2024-01-01T00:00:00Z"}, False, ""),
        (
            {"policy_level": "P0", "observed_at": "2099-01-01T00:00:00Z"},
            True,
            "policy_observation_inconsistent",
        ),
        (
            {"policy_level": "P2", "requires_manual_approval": False},
            True,
            "policy_manual_approval_required",
        ),
        (
            {"policy_level": "P3", "must_not_use_for_decision": False},
            True,
            "policy_manual_approval_required",
        ),
        (
            {"policy_level": "PX", "requires_manual_approval": False},
            True,
            "policy_unclassified_manual_review",
        ),
        (
            {
                "policy_level": "P0",
                "observed_at": "2024-01-01T00:00:00Z",
                "blocked_reason": "source_paused",
            },
            False,
            "source_paused",
        ),
    ],
)
def test_policy_bootstrap_keeps_summary_decision_restrictions(data, review, reason):
    client = _client()
    response = {"summary": data, "default_list": [{"id": 1}], "success": True}
    before = dict(data or {})
    with patch.object(client, "get", return_value=response):
        payload = client.policy.get_workbench_bootstrap()
    assert payload["default_list"] == [{"id": 1}]
    assert (data or {}) == before
    nested = payload["summary"]
    assert nested["requires_manual_approval"] is review
    assert nested["must_not_use_for_decision"] is bool(reason)
    assert nested["blocked_reason"] == reason
    if "observed_at" not in before:
        assert nested.get("observed_at") is None
    if data is not None:
        with patch.object(client, "get", return_value=data):
            standalone = client.policy.get_workbench_summary()
        assert standalone.blocked_reason == reason
        assert standalone.requires_manual_approval is review


def test_policy_bootstrap_discards_unsafe_diagnostics() -> None:
    client = _client()
    nested = {
        "policy_level": "P1",
        "observed_at": "2024-01-01T00:00:00Z",
        "blocked_reason": "secret-key",
        "policy_level_name": "secret-value",
        "freshness_status": "secret-value",
        "trace_id": "secret-value",
    }
    with patch.object(client, "get", return_value={"summary": nested}):
        summary = client.policy.get_workbench_bootstrap()["summary"]
    assert summary["must_not_use_for_decision"]
    assert "secret" not in str(summary)
