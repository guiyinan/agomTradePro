"""Human confirmation API for imported-execution recommendation lineage."""

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.application.interface_services import confirm_execution_link_payload
from core.exceptions import AgomTradeProException

from .permissions import IsAuditAdmin
from .serializers import ExecutionLinkConfirmResponseSerializer, ExecutionLinkConfirmSerializer


class ExecutionLinkConfirmView(APIView):
    """Confirm one exact recommendation for an owned imported execution."""

    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    @extend_schema(  # type: ignore[misc, unused-ignore]
        summary="人工确认手工成交的推荐关联",
        request=ExecutionLinkConfirmSerializer,
        responses={200: ExecutionLinkConfirmResponseSerializer},
    )
    def post(self, request: Request, link_id: int) -> Response:
        """Validate input and invoke the account-scoped confirmation application entry."""

        body = ExecutionLinkConfirmSerializer(data=request.data)
        if not body.is_valid():
            return Response(
                {"success": False, "errors": body.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            link = confirm_execution_link_payload(
                current_user_id=request.user.pk,
                is_admin=IsAuditAdmin().has_permission(request, self),
                link_id=link_id,
                recommendation_id=body.validated_data["recommendation_id"],
            )
        except AgomTradeProException as error:
            payload: dict[str, Any] = {"success": False, **error.to_dict()}
            return Response(payload, status=error.status_code)
        return Response({"success": True, "link": link}, status=status.HTTP_200_OK)


__all__ = ["ExecutionLinkConfirmView"]
