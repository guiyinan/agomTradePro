"""
URL configuration for AgomTradePro project.
"""

import logging
from threading import Lock

from django.contrib import admin
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.templatetags.static import static
from django.urls import include, path
from django.views.generic import RedirectView
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

# Apply custom admin branding
import core.admin as agom_admin_config  # noqa: F401
from apps.account.interface.backup_views import admin_db_backup_download_view

# 文档管理后台视图
from apps.account.interface.documentation_views import (
    doc_delete,
    doc_edit,
    doc_export_all,
    doc_export_markdown,
    doc_import,
    docs_manage,
)
from apps.ai_capability.interface.api_views import web_chat
from apps.ai_capability.interface.views import (
    capability_gateway_page,
    mcp_tools_page,
    sync_mcp_tools_view,
    toggle_mcp_tool_flag_view,
)
from apps.terminal.interface.api_views import (
    TuiOperatorGovernanceQueueView,
    TuiOperatorHomeSectionView,
    TuiOperatorHomeView,
    TuiWorkbenchActionRunView,
    TuiWorkbenchApiRootView,
    TuiWorkbenchBootstrapView,
    TuiWorkbenchCatalogView,
    TuiWorkbenchModuleSnapshotView,
    TuiWorkbenchRegistryView,
    TuiWorkbenchScreenView,
)

# 终端视图（从terminal模块导入）
from apps.terminal.interface.views import terminal_config_view, terminal_view, tui_workbench_view
from core.admin_log_views import (
    automation_server_logs_export,
    automation_server_logs_stream,
    server_logs_export,
    server_logs_page,
    server_logs_stream,
)
from core.api_views import ConfigCapabilitiesView, ConfigCenterSnapshotView
from core.api_views_decision_funnel import (
    decision_audit_api_view,
    decision_funnel_context_api_view,
)

# 核心视图
from core.views import (
    admin_console_view,
    asset_screen_view,
    chat_example_view,
    database_health_view,
    decision_readiness_view,
    decision_workspace_view,
    docs_view,
    health_view,
    index_view,
    readiness_view,
    settings_center_view,
)
from core.views_decision_funnel import (
    funnel_step1_view,
    funnel_step2_view,
    funnel_step3_view,
    funnel_step4_view,
    funnel_step5_view,
    funnel_step6_view,
)

logger = logging.getLogger(__name__)


# API 根路径视图
def api_root_view(request: HttpRequest) -> JsonResponse:
    """API 根路径 - 返回可用的 API 端点列表"""

    del request
    return JsonResponse(
        {
            "endpoints": {
                "agent-runtime": "/api/agent-runtime/",
                "account": "/api/account/",
                "alpha": "/api/alpha/",
                "ai-capability": "/api/ai-capability/",
                "asset-analysis": "/api/asset-analysis/",
                "audit": "/api/audit/",
                "backtest": "/api/backtest/",
                "dashboard": "/api/dashboard/",
                "equity": "/api/equity/",
                "factor": "/api/factor/",
                "filter": "/api/filter/",
                "fund": "/api/fund/",
                "hedge": "/api/hedge/",
                "policy": "/api/policy/",
                "prompt": "/api/prompt/",
                "pulse": "/api/pulse/",
                "realtime": "/api/realtime/",
                "regime": "/api/regime/",
                "risk-center": "/api/risk-center/",
                "rotation": "/api/rotation/",
                "sector": "/api/sector/",
                "sentiment": "/api/sentiment/",
                "signal": "/api/signal/",
                "simulated-trading": "/api/simulated-trading/",
                "strategy": "/api/strategy/",
                "share": "/api/share/",
                "system": "/api/system/",
                "data-center": "/api/data-center/",
                "system-config-center": "/api/system/config-center/",
                "terminal": "/api/terminal/",
                "tui": "/api/tui/",
                "docs": "/api/docs/",
                "documentation-portal": "/docs/",
                "mcp-tools-settings": "/settings/mcp-tools/",
                "operational-readiness": "/api/operational-readiness/",
                "schema": "/api/schema/",
            }
        }
    )


def favicon_view(request: HttpRequest) -> HttpResponse:
    """Send browser favicon discovery to the collected Agom brand icon."""

    del request
    return HttpResponseRedirect(static("img/brand/agomtradepro.ico"))


core_patterns = [
    path("favicon.ico", favicon_view, name="favicon"),
    path("", index_view, name="index"),
    path(
        "setup/api/",
        include(
            ("apps.setup_wizard.interface.api_urls", "setup_wizard_api"),
            namespace="setup_wizard_api",
        ),
    ),
    path(
        "setup/",
        include(("apps.setup_wizard.interface.urls", "setup_wizard"), namespace="setup_wizard"),
    ),
    path(
        "api/setup/",
        include(
            ("apps.setup_wizard.interface.api_urls", "setup_wizard_api_legacy"),
            namespace="setup_wizard_api_legacy",
        ),
    ),
    path("api/", api_root_view, name="api-root"),
    path("api/health/", health_view, name="health"),
    path("api/health/db/", database_health_view, name="health-db"),
    path("api/ready/", readiness_view, name="readiness"),
    path("api/decision-ready/", decision_readiness_view, name="decision-readiness"),
    path(
        "api/operational-readiness/",
        include(
            (
                "apps.operational_readiness.interface.api_urls",
                "operational_readiness",
            ),
            namespace="operational_readiness",
        ),
    ),
    path("api/chat/web/", web_chat, name="api-chat-web"),
    path(
        "api/system/config-center/",
        ConfigCenterSnapshotView.as_view(),
        name="api-system-config-center",
    ),
    path(
        "api/system/config-center/",
        include(
            ("apps.config_center.interface.api_urls", "config_center"), namespace="config_center"
        ),
    ),
    path(
        "settings/config-center/",
        include(
            ("apps.config_center.interface.urls", "config_center_pages"),
            namespace="config_center_pages",
        ),
    ),
    path(
        "api/system/config-capabilities/",
        ConfigCapabilitiesView.as_view(),
        name="api-system-config-capabilities",
    ),
    path("chat-example/", chat_example_view, name="chat-example"),
    path("terminal/", terminal_view, name="terminal"),
    path("terminal/config/", terminal_config_view, name="terminal-config"),
    path("tui/", tui_workbench_view, name="tui-workbench"),
    path("api/tui/", TuiWorkbenchApiRootView.as_view(), name="api-tui-root"),
    path("api/tui/catalog/", TuiWorkbenchCatalogView.as_view(), name="api-tui-catalog"),
    path("api/tui/bootstrap/", TuiWorkbenchBootstrapView.as_view(), name="api-tui-bootstrap"),
    path("api/tui/operator/home/", TuiOperatorHomeView.as_view(), name="api-tui-operator-home"),
    path(
        "api/tui/operator/home/<str:section_key>/",
        TuiOperatorHomeSectionView.as_view(),
        name="api-tui-operator-home-section",
    ),
    path(
        "api/tui/operator/governance-queue/",
        TuiOperatorGovernanceQueueView.as_view(),
        name="api-tui-operator-governance-queue",
    ),
    path(
        "api/tui/screens/<str:screen_key>/",
        TuiWorkbenchScreenView.as_view(),
        name="api-tui-screen",
    ),
    path(
        "api/tui/actions/<str:action_key>/run/",
        TuiWorkbenchActionRunView.as_view(),
        name="api-tui-action-run",
    ),
    path("api/tui/registry/", TuiWorkbenchRegistryView.as_view(), name="api-tui-registry"),
    path(
        "api/tui/modules/<str:module_key>/snapshot/",
        TuiWorkbenchModuleSnapshotView.as_view(),
        name="api-tui-module-snapshot",
    ),
    path("asset-analysis/screen/", asset_screen_view, name="asset-screen"),
    path(
        "asset-analysis/pool-summary/",
        RedirectView.as_view(url="/asset-analysis/screen/", permanent=False),
        name="asset-pool-summary-page",
    ),
    path("decision/workspace/", decision_workspace_view, name="decision-workspace"),
    # 决策漏斗（Stepper）局部加载 HTMX
    path("api/decision/context/step1/", funnel_step1_view, name="funnel-step-1"),
    path("api/decision/context/step2/", funnel_step2_view, name="funnel-step-2"),
    path("api/decision/context/step3/", funnel_step3_view, name="funnel-step-3"),
    path("api/decision/context/step4/", funnel_step4_view, name="funnel-step-4"),
    path("api/decision/context/step5/", funnel_step5_view, name="funnel-step-5"),
    path("api/decision/context/step6/", funnel_step6_view, name="funnel-step-6"),
    # REST JSON API for SDK & MCP
    path(
        "api/decision/funnel/context/",
        decision_funnel_context_api_view,
        name="api-decision-funnel-context",
    ),
    path("api/decision/audit/", decision_audit_api_view, name="api-decision-audit"),
    path("settings/", settings_center_view, name="settings-center"),
    path("admin-console/", admin_console_view, name="admin-console"),
    path(
        "settings/capability-gateway/",
        capability_gateway_page,
        name="settings-capability-gateway",
    ),
    path("settings/mcp-tools/", mcp_tools_page, name="settings-mcp-tools"),
    path("settings/mcp-tools/sync/", sync_mcp_tools_view, name="settings-mcp-tools-sync"),
    path(
        "settings/mcp-tools/<str:capability_key>/toggle/<str:flag>/",
        toggle_mcp_tool_flag_view,
        name="settings-mcp-tools-toggle",
    ),
    # More specific pattern must come first.
    path("docs/<str:doc_slug>/", docs_view, name="docs-detail"),
    path("docs/", docs_view, name="docs"),
]

admin_docs_patterns = [
    path(
        "admin/db-backup/<str:token>/",
        admin_db_backup_download_view,
        name="admin-db-backup-download",
    ),
    path("admin/server-logs/", server_logs_page, name="admin-server-logs"),
    path("admin/server-logs/stream/", server_logs_stream, name="admin-server-logs-stream"),
    path("admin/server-logs/export/", server_logs_export, name="admin-server-logs-export"),
    path("admin/docs/manage/", docs_manage, name="admin-docs-manage"),
    path("admin/docs/edit/", doc_edit, name="admin-docs-create"),
    path("admin/docs/edit/<int:doc_id>/", doc_edit, name="admin-docs-edit"),
    path("admin/docs/delete/<int:doc_id>/", doc_delete, name="admin-docs-delete"),
    path("admin/docs/export/<int:doc_id>/md/", doc_export_markdown, name="admin-docs-export-md"),
    path("admin/docs/export/", doc_export_all, name="admin-docs-export"),
    path("admin/docs/import/", doc_import, name="admin-docs-import"),
]

api_docs_patterns = [
    path("admin/", admin.site.urls),
    path(
        "api/debug/server-logs/stream/",
        automation_server_logs_stream,
        name="api-debug-server-logs-stream",
    ),
    path(
        "api/debug/server-logs/export/",
        automation_server_logs_export,
        name="api-debug-server-logs-export",
    ),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
]

module_patterns = [
    # Account & Auth.
    path("account/", include(("apps.account.interface.urls", "account"), namespace="account")),
    # Dashboard (requires login).
    path("dashboard/", include("apps.dashboard.interface.urls")),
    # Main module routes.
    path("backtest/", include(("apps.backtest.interface.urls", "backtest"), namespace="backtest")),
    path("regime/", include("apps.regime.interface.urls")),
    path("macro/", include(("apps.macro.interface.urls", "macro"), namespace="macro")),
    path("filter/", include(("apps.filter.interface.urls", "filter"), namespace="filter")),
    path("signal/", include("apps.signal.interface.urls")),
    path(
        "ai/", include(("apps.ai_provider.interface.urls", "ai_provider"), namespace="ai_provider")
    ),
    path("prompt/", include(("apps.prompt.interface.urls", "prompt"), namespace="prompt")),
    path("audit/", include(("apps.audit.interface.urls", "audit"), namespace="audit")),
    path("sector/", include(("apps.sector.interface.urls", "sector"), namespace="sector")),
    path("equity/", include(("apps.equity.interface.urls", "equity"), namespace="equity")),
    path("fund/", include(("apps.fund.interface.urls", "fund"), namespace="fund")),
    path(
        "asset-analysis/",
        include(
            ("apps.asset_analysis.interface.urls", "asset_analysis"), namespace="asset_analysis"
        ),
    ),
    path(
        "simulated-trading/",
        include(
            ("apps.simulated_trading.interface.urls", "simulated_trading"),
            namespace="simulated_trading",
        ),
    ),
    path("strategy/", include(("apps.strategy.interface.urls", "strategy"), namespace="strategy")),
    path("realtime/", include(("apps.realtime.interface.urls", "realtime"), namespace="realtime")),
    path("pulse/", include(("apps.pulse.interface.urls", "pulse"), namespace="pulse")),
    # Policy management (包含页面和 API).
    path("policy/", include(("apps.policy.interface.urls", "policy"), namespace="policy")),
    # Events module - 事件总线 API
    path("events/", include(("apps.events.interface.urls", "events"), namespace="events")),
    # Decision workflow modules.
    path("", include("apps.decision_rhythm.interface.urls")),
    path("", include("apps.beta_gate.interface.urls")),
    path(
        "risk-center/",
        include(("apps.risk_center.interface.urls", "risk_center"), namespace="risk_center"),
    ),
    path(
        "broker-execution/",
        include(
            ("apps.broker_execution.interface.urls", "broker_execution"),
            namespace="broker_execution",
        ),
    ),
    path("", include("apps.alpha_trigger.interface.urls")),
    # Factor / Rotation / Hedge.
    path("factor/", include(("apps.factor.interface.urls", "factor"), namespace="factor")),
    path("rotation/", include(("apps.rotation.interface.urls", "rotation"), namespace="rotation")),
    path("hedge/", include(("apps.hedge.interface.urls", "hedge"), namespace="hedge")),
    # Sentiment analysis.
    path(
        "sentiment/", include(("apps.sentiment.interface.urls", "sentiment"), namespace="sentiment")
    ),
    # Alpha signal abstraction.
    path("alpha/", include(("apps.alpha.interface.urls", "alpha"), namespace="alpha")),
    path("api/alpha/", include("apps.alpha.interface.api_urls")),
    # ========== 统一 API 路由挂载（新规范） ==========
    # 这些路由提供 /api/{module}/ 模式的 API 端点
    # P0: Account 模块
    path(
        "api/account/",
        include(("apps.account.interface.api_urls", "account"), namespace="api_account"),
    ),
    # P1: Simulated Trading 模块
    path(
        "api/simulated-trading/",
        include(
            ("apps.simulated_trading.interface.api_urls", "simulated_trading"),
            namespace="api_simulated_trading",
        ),
    ),
    # P1: Strategy 模块
    path(
        "api/strategy/",
        include(("apps.strategy.interface.api_urls", "strategy"), namespace="api_strategy"),
    ),
    # P2: Regime 模块
    path(
        "api/regime/", include(("apps.regime.interface.api_urls", "regime"), namespace="api_regime")
    ),
    path(
        "api/macro/",
        include(("apps.macro.interface.api_urls", "macro_api"), namespace="api_macro"),
    ),
    # Pulse 脉搏层 API
    path(
        "api/pulse/",
        include(("apps.pulse.interface.api_urls", "pulse"), namespace="api_pulse"),
    ),
    # P2: Policy 模块（仅挂载 API 路由，避免与页面路由冲突）
    path(
        "api/policy/", include(("apps.policy.interface.api_urls", "policy"), namespace="api_policy")
    ),
    # P2: Signal 模块
    path(
        "api/signal/", include(("apps.signal.interface.api_urls", "signal"), namespace="api_signal")
    ),
    # P2: Filter 模块
    path(
        "api/filter/",
        include(("apps.filter.interface.api_urls", "api_filter"), namespace="api_filter"),
    ),
    # P2: Backtest 模块
    path(
        "api/backtest/",
        include(("apps.backtest.interface.api_urls", "api_backtest"), namespace="api_backtest"),
    ),
    # P2: Audit 模块
    path(
        "api/audit/", include(("apps.audit.interface.api_urls", "api_audit"), namespace="api_audit")
    ),
    # P3: 其他模块
    path(
        "api/equity/",
        include(("apps.equity.interface.api_urls", "api_equity"), namespace="api_equity"),
    ),
    path("api/fund/", include(("apps.fund.interface.api_urls", "api_fund"), namespace="api_fund")),
    path(
        "api/asset-analysis/",
        include(
            ("apps.asset_analysis.interface.api_urls", "api_asset_analysis"),
            namespace="api_asset_analysis",
        ),
    ),
    path(
        "api/sector/",
        include(("apps.sector.interface.api_urls", "api_sector"), namespace="api_sector"),
    ),
    path(
        "api/ai/",
        include(
            ("apps.ai_provider.interface.api_urls", "api_ai_provider"), namespace="api_ai_provider"
        ),
    ),
    path(
        "api/prompt/",
        include(("apps.prompt.interface.api_urls", "api_prompt"), namespace="api_prompt"),
    ),
    path(
        "api/prompts/",
        include(("apps.prompt.interface.api_urls", "api_prompts"), namespace="api_prompts"),
    ),
    path(
        "api/terminal/",
        include(("apps.terminal.interface.api_urls", "api_terminal"), namespace="api_terminal"),
    ),
    path(
        "api/realtime/",
        include(("apps.realtime.interface.api_urls", "api_realtime"), namespace="api_realtime"),
    ),
    path(
        "api/factor/",
        include(("apps.factor.interface.api_urls", "api_factor"), namespace="api_factor"),
    ),
    path(
        "api/rotation/",
        include(("apps.rotation.interface.api_urls", "api_rotation"), namespace="api_rotation"),
    ),
    path(
        "api/beta-gate/",
        include(("apps.beta_gate.interface.api_urls", "api_beta_gate"), namespace="api_beta_gate"),
    ),
    path(
        "api/risk-center/",
        include(
            ("apps.risk_center.interface.api_urls", "api_risk_center"), namespace="api_risk_center"
        ),
    ),
    path(
        "api/hedge/", include(("apps.hedge.interface.api_urls", "api_hedge"), namespace="api_hedge")
    ),
    path(
        "api/events/",
        include(("apps.events.interface.api_urls", "events_api"), namespace="api_events"),
    ),
    # Sentiment API routes (separate from page routes to avoid conflicts)
    path(
        "api/sentiment/",
        include(("apps.sentiment.interface.api_urls", "api_sentiment"), namespace="api_sentiment"),
    ),
    # Task Monitor
    path(
        "api/system/",
        include(("apps.task_monitor.interface.urls", "task_monitor"), namespace="task_monitor"),
    ),
    path(
        "ops/task-monitor/",
        include(
            ("apps.task_monitor.interface.page_urls", "task_monitor_pages"),
            namespace="task_monitor_pages",
        ),
    ),
    # Dashboard API routes
    path(
        "api/dashboard/",
        include(("apps.dashboard.interface.api_urls", "api_dashboard"), namespace="api_dashboard"),
    ),
    # Share API routes
    path(
        "api/share/", include(("apps.share.interface.api_urls", "share_api"), namespace="share_api")
    ),
    # Share public routes
    path("", include(("apps.share.interface.urls", "share"), namespace="share")),
    # ========== AI-native Agent Runtime (M1) ==========
    path(
        "api/agent-runtime/",
        include(
            ("apps.agent_runtime.interface.api_urls", "agent_runtime"),
            namespace="api_agent_runtime",
        ),
    ),
    path(
        "settings/agent-runtime/",
        include(
            ("apps.agent_runtime.interface.page_urls", "agent_runtime_pages"),
            namespace="agent_runtime_pages",
        ),
    ),
    # ========== AI Capability Catalog ==========
    path(
        "api/ai-capability/",
        include(
            ("apps.ai_capability.interface.api_urls", "ai_capability"),
            namespace="api_ai_capability",
        ),
    ),
    path(
        "api/broker-execution/",
        include(
            ("apps.broker_execution.interface.api_urls", "broker_execution_api"),
            namespace="api_broker_execution",
        ),
    ),
    path(
        "api/ai-capabilities/",
        include(
            ("apps.ai_capability.interface.api_urls", "ai_capabilities"),
            namespace="api_ai_capabilities",
        ),
    ),
    # ========== 数据中台 ==========
    path(
        "data-center/",
        include(
            ("apps.data_center.interface.urls", "data_center"),
            namespace="data_center",
        ),
    ),
    path(
        "api/data-center/",
        include(
            ("apps.data_center.interface.api_urls", "api_data_center"),
            namespace="api_data_center",
        ),
    ),
    path(
        "api/portfolio/",
        include(("apps.portfolio.interface.api_urls", "portfolio"), namespace="api_portfolio"),
    ),
    path(
        "api/research/",
        include(("apps.research.interface.api_urls", "research"), namespace="api_research"),
    ),
]


urlpatterns = [
    *core_patterns,
    *admin_docs_patterns,
    *api_docs_patterns,
    *module_patterns,
]


# ========== Prometheus 指标端点 ==========
_audit_scrape_lock = Lock()


def _render_metrics() -> bytes:
    """Keep each process-local outbox projection paired with its own scrape."""
    with _audit_scrape_lock:
        try:
            from apps.audit.application.repository_provider import (
                invalidate_audit_outbox_metrics,
                project_audit_outbox_backlog_metrics,
            )

            try:
                project_audit_outbox_backlog_metrics()
            except Exception:
                invalidate_audit_outbox_metrics()
                raise
        except Exception as exc:
            logger.warning(
                "Failed to project audit outbox metrics before scrape (error_type=%s)",
                type(exc).__name__,
            )
        payload: object = generate_latest()
        if not isinstance(payload, bytes):
            raise TypeError("Prometheus metrics payload must be bytes")
        return payload


def metrics_view(request: HttpRequest) -> HttpResponse:
    """
    Prometheus 指标导出端点

    将所有指标以 Prometheus 文本格式导出，供 Prometheus 服务器抓取。

    访问方式: GET /metrics/

    返回格式:
        # HELP api_request_total Total API requests
        # TYPE api_request_total counter
        api_request_total{method="GET",endpoint="/api/regime/",status_code="200",view_name="RegimeViewSet"} 123.0
        ...
    """
    del request

    try:
        from core.database_metrics import project_database_connection_metrics

        project_database_connection_metrics()
    except Exception as exc:
        logger.warning(
            "Failed to project database connection metrics before scrape (error_type=%s)",
            type(exc).__name__,
        )

    response = HttpResponse(_render_metrics(), content_type=CONTENT_TYPE_LATEST)

    # 添加 CORS 头（如果需要跨域访问）
    response["Access-Control-Allow-Origin"] = "*"

    return response


# 将 metrics 端点添加到核心路由
urlpatterns += [
    path("metrics/", metrics_view, name="prometheus-metrics"),
    path("api/metrics/", metrics_view, name="api-prometheus-metrics"),
]
