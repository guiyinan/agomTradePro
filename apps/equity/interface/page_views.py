"""Equity page views.

Owns the login-required HTML page entries. The compatibility facade in
`views.py` remains the stable import surface for URL configuration; do not
import it here.
"""

import logging
import re

from django.contrib.auth.decorators import login_required
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
)
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from apps.asset_analysis.application.asset_name_service import resolve_asset_names_read_only
from apps.config_center.application.use_cases import GetDecisionRuntimeStateUseCase
from apps.equity.application.market_sessions import (
    get_equity_detail_market_session_profile,
)
from core.decision_runtime_public import get_public_decision_runtime_block_details
from core.integration.portfolio_account_access import check_portfolio_account_access

# ============================================================================

_STOCK_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")


def _normalized_stock_code(stock_code: str) -> str:
    """Return a bounded stock code suitable for page bootstrap reads."""

    normalized = stock_code.strip().upper()
    if _STOCK_CODE_PATTERN.fullmatch(normalized) is None:
        raise Http404("Stock not found")
    return normalized


def _validate_optional_account_scope(request: HttpRequest) -> HttpResponse | None:
    """Validate an optional account context before opening research detail."""

    raw_account_id = str(request.GET.get("account_id") or "").strip()
    if not raw_account_id:
        return None
    if not raw_account_id.isascii() or not raw_account_id.isdecimal():
        return HttpResponseBadRequest("account_id is invalid")
    account_id = int(raw_account_id)
    if account_id <= 0:
        return HttpResponseBadRequest("account_id is invalid")
    access = check_portfolio_account_access(request.user, account_id, action="查看研究详情")
    if access.error:
        return HttpResponseForbidden(access.error)
    return None


def _research_restriction() -> str:
    """Explain a closed gate before loading panels. Each API still checks its own gate."""
    try:
        state = GetDecisionRuntimeStateUseCase().execute()
    except Exception:
        logging.getLogger(__name__).exception("Unable to read the research page decision gate")
        status = "unavailable"
    else:
        if not state.must_not_use_for_decision:
            return ""
        status = state.status.value
    reason, _, role = get_public_decision_runtime_block_details(status)
    return f"{reason}处理方为{role}。"


# 页面视图（前端）
# ============================================================================


@login_required(login_url="/account/login/")
@require_http_methods(["GET"])
def screen_page(request: HttpRequest) -> HttpResponse:
    """
    个股筛选页面

    GET /equity/screen/
    """
    return render(request, "equity/screen.html")


@login_required(login_url="/account/login/")
@require_http_methods(["GET"])
def detail_page(request: HttpRequest, stock_code: str) -> HttpResponse:
    """
    个股详情页面

    GET /equity/detail/<stock_code>/
    """
    normalized_code = _normalized_stock_code(stock_code)
    account_scope_error = _validate_optional_account_scope(request)
    if account_scope_error is not None:
        return account_scope_error
    name = resolve_asset_names_read_only([normalized_code]).get(normalized_code, "").strip()
    context = {
        "stock_code": normalized_code,
        "stock_name": name if name.upper() != normalized_code else "",
        "research_restriction": _research_restriction(),
        "market_session_profile": get_equity_detail_market_session_profile(normalized_code),
    }
    return render(request, "equity/detail.html", context)


@login_required(login_url="/account/login/")
@require_http_methods(["GET"])
def pool_page(request: HttpRequest) -> HttpResponse:
    """
    股票池管理页面

    GET /equity/pool/
    """
    return render(request, "equity/pool.html")


@login_required(login_url="/account/login/")
@require_http_methods(["GET"])
def valuation_repair_page(request: HttpRequest) -> HttpResponse:
    """
    估值修复跟踪页面

    GET /equity/valuation-repair/
    """
    from apps.equity.application.config import get_valuation_repair_config_summary

    return render(
        request,
        "equity/valuation_repair.html",
        {
            "valuation_repair_config_summary": get_valuation_repair_config_summary(use_cache=False),
            "can_manage_valuation_repair_config": bool(
                getattr(request.user, "is_authenticated", False)
                and (
                    getattr(request.user, "is_staff", False)
                    or getattr(request.user, "is_superuser", False)
                )
            ),
        },
    )


@login_required(login_url="/account/login/")
@require_http_methods(["GET"])
def valuation_repair_config_page(request: HttpRequest) -> HttpResponse:
    """
    估值修复配置管理页面

    GET /equity/valuation-repair/config/
    """
    return render(request, "equity/config.html")


__all__ = [
    "detail_page",
    "pool_page",
    "screen_page",
    "valuation_repair_config_page",
    "valuation_repair_page",
]
