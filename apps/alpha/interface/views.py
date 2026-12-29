"""
Alpha API Views

Django REST Framework 视图定义。
"""

import logging
from datetime import date
from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import render
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from core.cache_utils import cached_api
from core.integration.runtime_settings import get_runtime_qlib_config

from ..application.interface_services import (
    get_factor_exposure_payload,
    resolve_requested_alpha_user,
)
from ..application.ops_use_cases import (
    GetAlphaInferenceOpsOverviewUseCase,
    GetQlibDataOpsOverviewUseCase,
    TriggerGeneralInferenceUseCase,
    TriggerQlibScopedCodesRefreshUseCase,
    TriggerQlibUniverseRefreshUseCase,
    TriggerScopedBatchInferenceUseCase,
    TriggerScopedInferenceUseCase,
)
from ..application.pool_resolver import normalize_alpha_pool_mode
from ..application.services import AlphaService
from .serializers import (
    AlphaOpsInferenceTriggerSerializer,
    AlphaResultSerializer,
    FactorExposureQuerySerializer,
    GetStockScoresRequestSerializer,
    ProviderStatusSerializer,
    QlibDataRefreshTriggerSerializer,
)

logger = logging.getLogger(__name__)


def _enrich_stock_score_names(stocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach display names to serialized stock score rows when master data is available."""

    codes = [str(stock.get("code") or "").strip() for stock in stocks if stock.get("code")]
    if not codes:
        return stocks

    try:
        from apps.equity.application.query_services import get_stock_name_map

        stock_context = get_stock_name_map(codes)
    except Exception as exc:
        logger.warning("Failed to enrich alpha stock score names: %s", exc)
        stock_context = {}

    for stock in stocks:
        code = str(stock.get("code") or "").strip()
        name = str(stock_context.get(code) or stock_context.get(code.upper()) or "").strip()
        stock["name"] = name or code
    return stocks


def _ensure_staff_page_access(request: HttpRequest) -> HttpResponse | None:
    """Return a 403 response when the current user is not staff."""
    if request.user.is_staff:
        return None
    return HttpResponseForbidden("需要 staff 权限")


def _alpha_ops_tabs(active_tab: str) -> list[dict[str, str | bool]]:
    """Return page tabs for the Alpha ops console."""
    return [
        {
            "key": "inference",
            "label": "Alpha 推理管理",
            "url": "/alpha/ops/inference/",
            "active": active_tab == "inference",
        },
        {
            "key": "qlib-data",
            "label": "Qlib 基础数据管理",
            "url": "/alpha/ops/qlib-data/",
            "active": active_tab == "qlib-data",
        },
    ]


@login_required(login_url="/account/login/")
def alpha_ops_inference_page(request: HttpRequest) -> HttpResponse:
    """Render the Alpha inference ops page for staff users."""
    denied = _ensure_staff_page_access(request)
    if denied is not None:
        return denied

    return render(
        request,
        "alpha/ops/inference.html",
        {
            "page_title": "Alpha 推理管理",
            "page_subtitle": "查看当前激活模型、推理任务、缓存与告警，并手动触发通用或 scoped Alpha 推理。",
            "ops_tabs": _alpha_ops_tabs("inference"),
            "can_write": request.user.is_superuser,
            "overview": GetAlphaInferenceOpsOverviewUseCase().execute(),
        },
    )


@login_required(login_url="/account/login/")
def alpha_ops_qlib_data_page(request: HttpRequest) -> HttpResponse:
    """Render the Qlib data ops page for staff users."""
    denied = _ensure_staff_page_access(request)
    if denied is not None:
        return denied

    return render(
        request,
        "alpha/ops/qlib_data.html",
        {
            "page_title": "Qlib 基础数据管理",
            "page_subtitle": "检查本地 Qlib 数据目录的新鲜度，并手动触发 universe 或 scoped portfolio 数据刷新。",
            "ops_tabs": _alpha_ops_tabs("qlib-data"),
            "can_write": request.user.is_superuser,
            "overview": GetQlibDataOpsOverviewUseCase().execute(),
        },
    )


def _staff_api_denied() -> Response:
    return Response(
        {"success": False, "error": "需要 staff 权限"}, status=status.HTTP_403_FORBIDDEN
    )


def _superuser_api_denied() -> Response:
    return Response(
        {"success": False, "error": "需要 superuser 权限"},
        status=status.HTTP_403_FORBIDDEN,
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_stock_scores(request: Request) -> Response:
    """
    获取股票评分

    GET /api/alpha/scores/

    Query Parameters:
        universe: 股票池标识（默认 csi300）
        trade_date: 交易日期（ISO 格式，默认今天）
        top_n: 返回前 N 只（默认 30，最大 500）
        provider: 强制使用指定 Provider（qlib/cache/simple/etf），留空则自动降级

    Returns:
        {
            "success": true,
            "source": "cache",
            "status": "available",
            "stocks": [...],
            ...
        }
    """
    try:
        # 解析请求参数
        params = GetStockScoresRequestSerializer(data=request.query_params)
        params.is_valid(raise_exception=True)

        universe = str(params.validated_data.get("universe") or "").strip()
        if not universe:
            runtime_qlib_config = get_runtime_qlib_config()
            universe = str(runtime_qlib_config.get("default_universe") or "csi300").strip()
        trade_date = params.validated_data.get("trade_date", date.today())
        top_n = params.validated_data.get("top_n", 30)
        limit = params.validated_data.get("limit")
        offset = params.validated_data.get("offset", 0)
        provider_filter = params.validated_data.get("provider", "")
        ai_filter = params.validated_data.get("ai_filter", False)
        requested_user: object | None = request.user
        requested_user_id = params.validated_data.get("user_id")
        service_top_n = max(top_n, offset + limit) if limit is not None else top_n

        if requested_user_id is not None:
            if not request.user.is_staff:
                return Response(
                    {
                        "success": False,
                        "error": "只有管理员可以通过 user_id 查看其他用户的 Alpha 评分",
                        "source": "none",
                        "status": "forbidden",
                        "stocks": [],
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )
            requested_user = resolve_requested_alpha_user(
                actor=request.user,
                requested_user_id=requested_user_id,
            )
            if requested_user is None:
                return Response(
                    {
                        "success": False,
                        "error": f"用户 {requested_user_id} 不存在",
                        "source": "none",
                        "status": "not_found",
                        "stocks": [],
                    },
                    status=status.HTTP_404_NOT_FOUND,
                )

        # 获取评分（传入 user 实现用户隔离，provider_filter 实现强制指定 Provider）
        service = AlphaService()
        result = service.get_stock_scores(
            universe,
            trade_date,
            service_top_n,
            user=requested_user,
            provider_filter=provider_filter if provider_filter else None,
            ai_filter=ai_filter,
        )

        # 序列化响应
        serializer = AlphaResultSerializer(result)
        data = dict(serializer.data)
        all_stocks = list(data.get("stocks") or [])
        total = len(all_stocks)
        if limit is not None:
            data["stocks"] = _enrich_stock_score_names(all_stocks[offset : offset + limit])
            data["limit"] = limit
            data["offset"] = offset
            data["page"] = (offset // limit) + 1
            data["page_size"] = limit
        else:
            data["stocks"] = _enrich_stock_score_names(all_stocks)
        data["total"] = total
        return Response(data, status=status.HTTP_200_OK)

    except ValidationError as e:
        return Response(
            {
                "success": False,
                "error": e.detail,
                "source": "none",
                "status": "invalid_request",
                "stocks": [],
            },
            status=status.HTTP_400_BAD_REQUEST,
        )
    except Exception as e:
        logger.error(f"获取股票评分失败: {e}", exc_info=True)
        return Response(
            {
                "success": False,
                "error": str(e),
                "source": "none",
                "status": "error",
                "stocks": [],
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
@cached_api(key_prefix="alpha_provider_status", ttl_seconds=60, method="GET")
def get_provider_status(request: Request) -> Response:
    """
    获取 Alpha Provider 状态

    GET /api/alpha/providers/status/

    用于诊断和监控，返回所有 Provider 的健康状态。

    Returns:
        {
            "cache": {
                "priority": 10,
                "status": "available",
                "max_staleness_days": 5
            },
            "simple": {
                "priority": 100,
                "status": "available",
                "max_staleness_days": 7
            },
            ...
        }
    """
    try:
        service = AlphaService()
        providers_status = service.get_provider_status()

        # 序列化每个 Provider 的状态
        result = {}
        for name, status_dict in providers_status.items():
            serializer = ProviderStatusSerializer(data=status_dict)
            serializer.is_valid()
            result[name] = serializer.validated_data

        return Response(result, status=status.HTTP_200_OK)

    except Exception as e:
        logger.error(f"获取 Provider 状态失败: {e}", exc_info=True)
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_factor_exposure(request: Request, stock_code: str) -> Response:
    """Return one stock's factor exposure from a registered Alpha provider."""

    serializer = FactorExposureQuerySerializer(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    try:
        payload = get_factor_exposure_payload(
            stock_code=stock_code,
            trade_date=serializer.validated_data["trade_date"],
            provider=serializer.validated_data["provider"],
        )
    except ValueError as exc:
        return Response(
            {"success": False, "error": str(exc)},
            status=status.HTTP_404_NOT_FOUND,
        )
    except RuntimeError:
        return Response(
            {"success": False, "error": "alpha_factor_exposure_unavailable"},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return Response(payload)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
@cached_api(key_prefix="alpha_universes", ttl_seconds=3600, method="GET")
def get_available_universes(request: Request) -> Response:
    """
    获取支持的股票池列表

    GET /api/alpha/universes/

    Returns:
        {
            "universes": ["csi300", "csi500", "sse50", "csi1000"]
        }
    """
    try:
        service = AlphaService()
        universes = set(service.get_available_universes())
        try:
            from apps.config_center.application.use_cases import (
                ListAlphaUniverseConfigsUseCase,
                QlibAccessDeniedError,
            )

            configs = ListAlphaUniverseConfigsUseCase().execute(actor=request.user)
            universes.update(config.universe_id for config in configs)
        except QlibAccessDeniedError:
            pass

        return Response({"universes": sorted(universes)}, status=status.HTTP_200_OK)

    except Exception as e:
        logger.error(f"获取股票池列表失败: {e}", exc_info=True)
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def health_check(request: Request) -> Response:
    """
    Alpha 服务健康检查。

    健康检查不得缓存，否则 provider 全部失效后仍可能短暂返回旧的
    healthy 响应，导致 readiness 与负载均衡器无法及时摘除实例。

    GET /api/alpha/health/

    Returns:
        {
            "status": "healthy",
            "timestamp": "2026-02-05T10:30:00Z",
            "providers": {
                "available": 2,
                "total": 3
            }
        }
    """
    try:
        service = AlphaService()
        providers_status = service.get_provider_status()

        # 统计状态
        total = len(providers_status)
        available = sum(
            1 for s in providers_status.values() if s.get("status") in ["available", "degraded"]
        )

        health_status = "healthy" if available > 0 else "unhealthy"

        return Response(
            {
                "status": health_status,
                "timestamp": timezone.now().isoformat(),
                "providers": {
                    "available": available,
                    "total": total,
                },
            },
            status=(
                status.HTTP_200_OK
                if health_status == "healthy"
                else status.HTTP_503_SERVICE_UNAVAILABLE
            ),
        )

    except Exception as e:
        logger.error(f"健康检查失败: {e}", exc_info=True)
        return Response(
            {
                "status": "error",
                "error": str(e),
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def alpha_inference_ops_overview(request: Request) -> Response:
    """Return the Alpha inference ops overview payload."""
    if not request.user.is_staff:
        return _staff_api_denied()
    return Response(
        {"success": True, "data": GetAlphaInferenceOpsOverviewUseCase().execute()},
        status=status.HTTP_200_OK,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def alpha_inference_ops_trigger(request: Request) -> Response:
    """Queue Alpha inference work from the ops page."""
    if not request.user.is_staff:
        return _staff_api_denied()
    if not request.user.is_superuser:
        return _superuser_api_denied()

    serializer = AlphaOpsInferenceTriggerSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    mode = data["mode"]

    if mode == AlphaOpsInferenceTriggerSerializer.MODE_GENERAL:
        payload = TriggerGeneralInferenceUseCase().execute(
            trade_date=data["trade_date"],
            top_n=data.get("top_n", 30),
            universe_id=data["universe_id"],
        )
    elif mode == AlphaOpsInferenceTriggerSerializer.MODE_PORTFOLIO_SCOPED:
        payload = TriggerScopedInferenceUseCase().execute(
            actor_user_id=int(request.user.id),
            trade_date=data["trade_date"],
            top_n=data.get("top_n", 30),
            portfolio_id=int(data["portfolio_id"]),
            pool_mode=normalize_alpha_pool_mode(data.get("pool_mode")),
        )
    else:
        payload = TriggerScopedBatchInferenceUseCase().execute(
            top_n=data.get("top_n", 30),
            pool_mode=normalize_alpha_pool_mode(data.get("pool_mode")),
        )

    response_status = (
        status.HTTP_202_ACCEPTED if payload.get("success") else status.HTTP_409_CONFLICT
    )
    return Response(payload, status=response_status)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def qlib_data_ops_overview(request: Request) -> Response:
    """Return the Qlib data ops overview payload."""
    if not request.user.is_staff:
        return _staff_api_denied()
    return Response(
        {"success": True, "data": GetQlibDataOpsOverviewUseCase().execute()},
        status=status.HTTP_200_OK,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def qlib_data_ops_refresh(request: Request) -> Response:
    """Queue one Qlib runtime data refresh from the ops page."""
    if not request.user.is_staff:
        return _staff_api_denied()
    if not request.user.is_superuser:
        return _superuser_api_denied()

    serializer = QlibDataRefreshTriggerSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    mode = data["mode"]

    if mode == QlibDataRefreshTriggerSerializer.MODE_UNIVERSES:
        payload = TriggerQlibUniverseRefreshUseCase().execute(
            target_date=data["target_date"],
            lookback_days=data.get("lookback_days", 400),
            universes=data["universes"],
        )
    else:
        payload = TriggerQlibScopedCodesRefreshUseCase().execute(
            target_date=data["target_date"],
            lookback_days=data.get("lookback_days", 400),
            portfolio_ids=data.get("portfolio_ids", []),
            all_active_portfolios=data.get("all_active_portfolios", False),
            pool_mode=normalize_alpha_pool_mode(data.get("pool_mode")),
        )

    response_status = (
        status.HTTP_202_ACCEPTED if payload.get("success") else status.HTTP_409_CONFLICT
    )
    return Response(payload, status=response_status)
