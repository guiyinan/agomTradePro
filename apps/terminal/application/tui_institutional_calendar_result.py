"""Source-bound event rows and first-screen research limits for the calendar."""

from __future__ import annotations

from collections.abc import Mapping

_RESEARCH = (
    "六候是研究假说。公开快照的 504 日检验未支持稳定增益，已停止该候选。"
    "具体事件影响研究未完成，不能预测涨跌或用于决策。"
)
# CAL-02 predates the separate six-period trial. Preserve every actual source gap.
_OLD_STUDY_NOTE = "事件波动研究尚未完成，未产生研究结论。"


def _source_time(event: Mapping[str, object]) -> str:
    published = event.get("source_published_at") or event.get("source_published_on")
    if published:
        return str(published)
    return f"未知，首次取得 {event.get('first_seen_at') or '未知'}"


def calendar_display_rows(payload: Mapping[str, object]) -> list[dict[str, object]]:
    """Keep dated events before natural windows, preserving source precision and details."""
    events, windows, boundaries = [], [], []
    raw = payload.get("rows")
    if not isinstance(raw, list):
        return []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        row = dict(item)
        row["research_status"] = _RESEARCH
        if row.get("row_kind") == "官方发布":
            row["source_time"] = _source_time(row)
            events.append(row)
        elif row.get("row_kind") == "来源与研究边界":
            row["source_status"] = (
                str(row.get("source_status") or "").replace(_OLD_STUDY_NOTE, "").strip()
            )
            boundaries.append(row)
        else:
            if row.get("row_kind") == "自然日窗口":
                row["title"] = str(row.get("title", "")).replace("26-month_end", "26 日至月末")
            windows.append(row)
    return events + windows + boundaries


def project_institutional_calendar_context(payload: Mapping[str, object]) -> dict[str, object]:
    """Show evidence, publication precision, knowledge clock and actionable gaps."""
    status = payload.get("status")
    required = ("known_at", "knowledge_mode", "gaps", "research_status")
    if (
        not isinstance(status, Mapping)
        or any(not isinstance(status.get(key), str) or not status.get(key) for key in required)
        or status.get("must_not_use_for_decision") is not True
    ):
        return {
            "outcome": "blocked",
            "business_summary": "来源状态不完整，无法核验日历。",
            "blocking_reason": "请重新查询并核对知识截止点。",
            "rows": [],
            "must_not_use_for_decision": True,
        }
    events = payload.get("events")
    summary = ""
    if isinstance(events, list):
        if events and isinstance(events[0], Mapping):
            first = events[0]
            summary = (
                f"{first.get('event_on')} · {first.get('title')} · "
                f"{first.get('lifecycle_label')}（{first.get('evidence_label')}）。"
                f"来源 {first.get('attribution') or '待核验'} 发布时间 {_source_time(first)}。"
            )
        else:
            summary = "未查到可核验事件，请调整日期或筛选条件。自然日窗口不代表正式安排。"
    gaps = str(status["gaps"]).replace(_OLD_STUDY_NOTE, "").strip()
    if isinstance(events, list) and any(
        isinstance(item, Mapping) and not item.get("source_url") for item in events
    ):
        gaps += "请联系管理员复核原文后再查。"
    return {
        "outcome": "partial" if events != [] else "blocked",
        "business_summary": (
            f"{summary}知识截止 {status['known_at']} · {status['knowledge_mode']}。"
            f"来源资格截至 {status.get('source_valid_until') or '未知'}。{gaps}"
        ),
        "blocking_reason": _RESEARCH if isinstance(events, list) else status["research_status"],
        "must_not_use_for_decision": True,
    }
