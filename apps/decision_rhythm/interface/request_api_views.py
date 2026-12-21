"""Decision request query API views for decision rhythm."""

from __future__ import annotations

from typing import Any

from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from core.exceptions import AuthorizationError, ResourceNotFoundError

from ..application.query_workflows import (
    GetDecisionRequestRequest,
    GetDecisionRequestStatisticsRequest,
    ListDecisionRequestsRequest,
)
from .api_response_utils import bad_request_response, internal_error_response
from .dependencies import (
    build_get_decision_request_statistics_use_case,
    build_get_decision_request_use_case,
    build_list_decision_requests_use_case,
    decision_read_scope,
)
from .serializers import (
    DecisionHistoryAccountSerializer,
    DecisionRequestListQuerySerializer,
    DecisionRequestSerializer,
    DecisionRequestStatisticsQuerySerializer,
)


def _history_accounts(request: Request) -> tuple[str, ...] | None:
    serializer = DecisionHistoryAccountSerializer(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return decision_read_scope(request).history_accounts(
        serializer.validated_data.get("account_id")
    )


class DecisionRequestViewSet(viewsets.ViewSet):
    """Decision request read endpoints."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.list_use_case = build_list_decision_requests_use_case()
        self.get_request_use_case = build_get_decision_request_use_case()
        self.statistics_use_case = build_get_decision_request_statistics_use_case()

    def list(self, request: Request) -> Response:
        """GET /api/decision-rhythm/requests/"""
        try:
            serializer = DecisionRequestListQuerySerializer(data=request.query_params)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data

            requests = self.list_use_case.execute(
                ListDecisionRequestsRequest(
                    account_ids=_history_accounts(request),
                    days=data.get("days", 30),
                    asset_code=data.get("asset_code") or None,
                )
            )
            response_serializer = DecisionRequestSerializer(requests, many=True)
            return Response(
                {
                    "success": True,
                    "count": len(requests),
                    "results": response_serializer.data,
                }
            )
        except DRFValidationError as exc:
            return bad_request_response(exc.detail)
        except (AuthorizationError, ResourceNotFoundError) as exc:
            return Response({"success": False, "error": exc.message}, status=exc.status_code)
        except Exception as exc:
            return internal_error_response("Failed to list requests", exc)

    def retrieve(self, request: Request, pk: str | None = None) -> Response:
        """GET /api/decision-rhythm/requests/{request_id}/"""
        try:
            request_id = str(pk or "").strip()
            if not request_id:
                return bad_request_response("request_id is required")
            if len(request_id) > 64:
                return bad_request_response("request_id must not exceed 64 characters")

            decision_request = self.get_request_use_case.execute(
                GetDecisionRequestRequest(
                    request_id=request_id, account_ids=_history_accounts(request)
                )
            )
            if decision_request is None:
                return Response(
                    {"success": False, "error": "Request not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            serializer = DecisionRequestSerializer(decision_request)
            return Response({"success": True, "result": serializer.data})
        except DRFValidationError as exc:
            return bad_request_response(exc.detail)
        except (AuthorizationError, ResourceNotFoundError) as exc:
            return Response({"success": False, "error": exc.message}, status=exc.status_code)
        except Exception as exc:
            return internal_error_response("Failed to retrieve request", exc)

    @action(detail=False, methods=["GET"], url_path="statistics")
    def statistics(self, request: Request) -> Response:
        """GET /api/decision-rhythm/requests/statistics/"""
        try:
            serializer = DecisionRequestStatisticsQuerySerializer(data=request.query_params)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data

            stats = self.statistics_use_case.execute(
                GetDecisionRequestStatisticsRequest(
                    days=data.get("days", 30), account_ids=_history_accounts(request)
                )
            )
            return Response({"success": True, "result": stats})
        except DRFValidationError as exc:
            return bad_request_response(exc.detail)
        except (AuthorizationError, ResourceNotFoundError) as exc:
            return Response({"success": False, "error": exc.message}, status=exc.status_code)
        except Exception as exc:
            return internal_error_response("Failed to get statistics", exc)
