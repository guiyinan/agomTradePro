"""Contract for directory discovery, a useful first screen and safe missing results."""

from apps.terminal.application.tui_institutional_calendar_result import (
    project_institutional_calendar_context,
)
from apps.terminal.infrastructure.tui_information_architecture import (
    load_tui_information_architecture,
)
from apps.terminal.infrastructure.tui_metadata_runtime_injection_etf_activity import (
    RUNTIME_ETF_ACTIVITY_ACTION,
)


def test_both_reads_have_their_own_visible_primary_action():
    registry = load_tui_information_architecture()
    screens = {s["key"]: s for s in registry["runtime_screens"]}
    for key, action in [
        ("research.etf-activity", "research.etf-activity-read"),
        ("research.institutional-calendar", "data-center.institutional-calendar-read"),
    ]:
        screen = screens[key]
        assert screen["module_key"] == "investment-research"
        assert screen["audience"] == "authenticated"
        assert screen["user_experience"]["primary_task"]
        assert screen["user_experience"]["primary_outcome"]
        assert screen["default_action_key"] == action
        assert any(
            p.get("action_key") == action and p["user_priority"] == "p0"
            for p in screen["dashboard_panels"]
        )


def test_observation_date_must_open_a_form_before_running():
    action = RUNTIME_ETF_ACTIVITY_ACTION
    assert action["method"] == "GET" and action["session_auth_required"] is True
    assert action["risk"] == action["effect"] == "read"
    assert action["raw_debug"] is False
    (field,) = action["fields"]
    assert field["key"] == "day" and field["input_type"] == "date"
    assert field["required"] is True and "default" not in field


def test_missing_calendar_events_cannot_be_hidden_by_six_period_rows():
    result = project_institutional_calendar_context(
        {
            "status": {
                "known_at": "2026-11-15T01:00:00+00:00",
                "knowledge_mode": "系统已知重放",
                "gaps": "仅覆盖部分来源",
                "research_status": "研究未完成",
                "must_not_use_for_decision": True,
            },
            "events": [],
            "windows": [{"start_date": "2026-11-01"}],
        }
    )
    assert "未查到" in result["business_summary"]
    assert "日期" in result["business_summary"]
    assert "六候" in result["blocking_reason"] and "停止" in result["blocking_reason"]
