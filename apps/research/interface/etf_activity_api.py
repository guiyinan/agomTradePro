"""Session-only read of the existing public broad-market ETF research sample."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from math import fsum
from typing import TypeVar, cast

from drf_spectacular.utils import OpenApiResponse, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.research.application.etf_activity import EtfPoolActivityReport
from apps.research.etf_public_composition import read_public_etf_activity
from core.exceptions import DataValidationError

_LEVEL = {"normal": "正常", "elevated": "放大", "extreme": "极端放大", "unknown": "未知"}
_UNAVAILABLE = "留存来源读取或校验失败，请联系管理员核对研究副本后重试。"
_REASONS = {
    "SNAPSHOT_UNCONFIGURED": "未配置历史研究副本，请联系管理员核对留存资料。",
    "DAY_NOT_OBSERVED": "未收录该观察日，请改选范围内的交易日，例如 2024-10-08。",
    "AFTER_SNAPSHOT": "超出留存范围，历史快照无法代表该日。请改选 2024-10-15 或更早的观察日。",
    "SNAPSHOT_COVERAGE": "成员、规模或成交额覆盖不足，请核对完整样本后重试。",
    "SNAPSHOT_MISMATCH": "复算与原始研究结果不一致，请联系管理员核对版本。",
}


class EtfDayQuery(serializers.Serializer[dict[str, object]]):
    """Omission selects the final retained session, never an inferred current date."""

    day = serializers.DateField(required=False, input_formats=["%Y-%m-%d"])


class _Member(serializers.Serializer[dict[str, object]]):
    fund = serializers.CharField()
    contribution = serializers.CharField()
    amount = serializers.CharField()
    baseline = serializers.CharField()
    multiple = serializers.CharField()
    without = serializers.CharField()


class _Observation(serializers.Serializer[dict[str, object]]):
    day = serializers.DateField(allow_null=True)
    snapshot_at = serializers.DateTimeField(allow_null=True)
    outcome = serializers.CharField()
    reason = serializers.CharField(allow_null=True)
    summary = serializers.CharField()
    limits = serializers.CharField()
    must_not_use_for_decision = serializers.BooleanField()
    rows = _Member(many=True)


def _blocked(day: date | None, code: str) -> Response:
    return Response(
        {
            "outcome": "blocked",
            "data": {
                "day": day,
                "snapshot_at": None,
                "outcome": "blocked",
                "reason": code,
                "summary": f"{day or '历史样本'} · 无法判断。{_REASONS.get(code, _UNAVAILABLE)}",
                "limits": "成交和份额均无法核验，不能据此视为正常或零成交。",
                "must_not_use_for_decision": True,
                "rows": [],
            },
        }
    )


def _present(report: EtfPoolActivityReport) -> Response:
    pool = report.pool
    total = fsum(m.target_turnover for m in report.members if m.target_turnover is not None)
    if not report.members or total <= 0 or pool.ratio is None:
        return _blocked(report.target_session, "SNAPSHOT_COVERAGE")
    omitted = {row.excluded_etf_id: _LEVEL[row.activity] for row in pool.leave_one_out}
    rows = []
    for member in sorted(
        report.members,
        key=lambda m: m.target_turnover if m.target_turnover is not None else -1,
        reverse=True,
    ):
        if member.target_turnover is None or member.baseline_mean is None or member.ratio is None:
            return _blocked(report.target_session, "SNAPSHOT_COVERAGE")
        rows.append(
            {
                "fund": member.etf_id,
                "contribution": f"{member.target_turnover / total:.1%}",
                "amount": f"{member.target_turnover:,.0f}",
                "baseline": f"{member.baseline_mean:,.2f}",
                "multiple": f"{member.ratio:.4f} 倍",
                "without": omitted.get(member.etf_id, "未知"),
            }
        )
    lead = rows[0]
    summary = (
        f"{report.target_session} · 沪深 300 样本成交{_LEVEL[pool.activity]}，"
        f"为此前 20 个交易日日均的 {pool.ratio:.4f} 倍。"
        f"首位 {lead['fund']} 占 {lead['contribution']}。"
        f"成交额覆盖 {pool.valid_members}/{pool.expected_members}，份额变化未知。"
    )
    limits = (
        f"上交所日线 · 公开快照截至 {report.known_at:%Y-%m-%d %H:%M:%S} UTC。"
        "事后选池，年报规模可能过期。未核实历史首发时间，无法还原系统当时所知。"
        "无法识别交易主体、净买入或申赎，不预测涨跌，不用于决策。"
    )
    return Response(
        {
            "outcome": "partial",
            "data": {
                "day": report.target_session,
                "snapshot_at": report.known_at,
                "outcome": "partial",
                "reason": "PUBLIC_SNAPSHOT_ONLY",
                "summary": summary,
                "limits": limits,
                "must_not_use_for_decision": True,
                "rows": rows,
            },
        }
    )


_ViewMethod = TypeVar("_ViewMethod", bound=Callable[..., object])
_observation_schema = cast(Callable[..., Callable[[_ViewMethod], _ViewMethod]], extend_schema)


class EtfActivityView(APIView):
    """Read one day from server-owned research materials without write privileges."""

    authentication_classes = (SessionAuthentication,)
    permission_classes = (IsAuthenticated,)
    renderer_classes = (JSONRenderer,)
    http_method_names = ("get", "head", "options")

    @_observation_schema(
        parameters=[EtfDayQuery],
        responses={
            200: inline_serializer(
                name="EtfDayResponse",
                fields={"outcome": serializers.CharField(), "data": _Observation()},
            ),
            400: OpenApiResponse(description="Invalid or duplicate observation date"),
            403: OpenApiResponse(description="An authenticated session is required"),
        },
    )
    def get(self, request: Request) -> Response:
        """Validate a single optional date and return a bounded research result."""
        query = request.query_params
        if set(query) - {"day"} or len(query.getlist("day")) > 1 or query.get("day") == "":
            return Response({"error": "请只提交一个观察日。"}, status=400)
        serializer = EtfDayQuery(data=query)
        serializer.is_valid(raise_exception=True)
        day = cast(date | None, serializer.validated_data.get("day"))
        try:
            return _present(read_public_etf_activity(day))
        except DataValidationError as error:
            return _blocked(day, error.code)
