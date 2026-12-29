"""Passive, session-only public ETF observation with an required historical day."""

from __future__ import annotations

from typing import Any

RUNTIME_ETF_ACTIVITY_SCREEN = {"key": "research.etf-activity"}
RUNTIME_ETF_ACTIVITY_ACTION: dict[str, Any] = {
    "key": "research.etf-activity-read",
    "label": "查看宽基 ETF 成交异常",
    "submit_label": "查看观察日",
    "endpoint": "/api/research/etf-activity/",
    "method": "GET",
    "intent": "read_etf_activity_research",
    "risk": "read",
    "effect": "read",
    "audience": "authenticated",
    "session_auth_required": True,
    "screen_key": RUNTIME_ETF_ACTIVITY_SCREEN["key"],
    "module_key": "investment-research",
    "view_type": "datagrid",
    "description": "选择 2014-03-27 至 2024-10-15 的交易日，例如 2024-10-08。历史样本不能代表当前行情。",
    "source": "approved:runtime-etf-activity-research",
    "task_group": "宽基 ETF 活动",
    "task_tier": "primary",
    "sequence": 10,
    "raw_debug": False,
    "fields": [
        {
            "key": "day",
            "label": "观察日（2014-03-27 至 2024-10-15）",
            "binding": "query",
            "input_type": "date",
            "value_type": "date",
            "required": True,
        }
    ],
    "view_model": {
        "kind": "datagrid",
        "rows_path": "rows",
        "columns": [
            {"key": "fund", "label": "ETF 代码"},
            {"key": "contribution", "label": "成交占比"},
            {"key": "amount", "label": "成交额（元）"},
            {"key": "baseline", "label": "前 20 日日均（元）"},
            {"key": "multiple", "label": "成交倍数"},
            {"key": "without", "label": "剔除后池内等级"},
        ],
        "empty_message": "没有可核验的成交明细，请核对观察日和来源。",
    },
}
