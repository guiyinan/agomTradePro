"""
AgomTradePro SDK - Policy 政策事件模块

提供政策事件管理相关的 API 操作。
"""

import logging
import re
from datetime import UTC, date, datetime
from typing import Any, Literal, cast

from ..exceptions import AgomTradeProAPIError, ValidationError
from ..types import (
    EventType,
    GateLevel,
    PolicyEvent,
    PolicyGear,
    PolicyLevel,
    PolicyStatus,
    SentimentGateState,
    WorkbenchEvent,
    WorkbenchItemsResult,
    WorkbenchSummary,
)
from .base import BaseModule

logger = logging.getLogger(__name__)
_UNSAFE_POLICY_TEXT_PATTERN = re.compile(
    r"(?:password|passwd|secret|token|authorization|traceback|select\s+.+\s+from|sqlalchemy)",
    re.IGNORECASE,
)
_SAFE_POLICY_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _policy_day(value: object) -> date | None:
    """Parse a reported policy date without substituting the request time."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            return None
    return None


def _required_event_day(data: dict[str, Any]) -> date:
    """Never manufacture a policy event date from the request clock."""
    reported = _policy_day(data.get("event_date"))
    if reported is None:
        raise AgomTradeProAPIError("Policy response requires a valid event_date")
    return reported


def _event_type(value: object) -> EventType | Literal["unknown"]:
    """Preserve an unknown source kind without logging untrusted payloads."""
    if value in ("policy", "hotspot", "sentiment", "mixed"):
        return cast(EventType, value)
    logger.warning("Unknown policy event type")
    return "unknown"


def _trace_id(value: object) -> str | None:
    """Limit policy diagnostics to stable, non-sensitive identifiers."""
    if (
        isinstance(value, str)
        and _SAFE_POLICY_CODE_PATTERN.fullmatch(value)
        and not _UNSAFE_POLICY_TEXT_PATTERN.search(value)
    ):
        return value
    return None


def _freshness(value: object) -> str:
    """Retain only published freshness statuses."""
    return (
        value
        if isinstance(value, str)
        and value in ("fresh", "stale", "missing", "unavailable", "unknown")
        else "unknown"
    )


def _policy_restrictions(
    data: dict[str, Any], level: PolicyLevel | None, *, observed: bool, inconsistent: bool = False
) -> tuple[bool, str]:
    """Keep source restrictions and the minimum review required by each policy level."""
    review = (
        level in (None, "PX", "P2", "P3")
        or inconsistent
        or data.get("requires_manual_approval", False) is not False
    )
    reason = data.get("blocked_reason", "")
    if isinstance(reason, str) and _SAFE_POLICY_CODE_PATTERN.fullmatch(reason.strip()):
        if not _UNSAFE_POLICY_TEXT_PATTERN.search(reason):
            code = reason.strip()
            return (
                review
                or code in ("policy_manual_approval_required", "policy_unclassified_manual_review"),
                code,
            )
    if level == "PX":
        return True, "policy_unclassified_manual_review"
    if inconsistent:
        return True, "policy_observation_inconsistent"
    if review:
        return True, "policy_manual_approval_required"
    if not observed:
        return review, "policy_source_observation_missing"
    if data.get("freshness_status") == "stale":
        return review, "policy_source_observation_stale"
    if data.get("freshness_status", "unknown") not in ("fresh", "unknown"):
        return review, "policy_source_observation_unavailable"
    if reason != "" or data.get("must_not_use_for_decision", False) is not False:
        return review, "policy_decision_blocked"
    return review, ""


class PolicyModule(BaseModule):
    """
    政策事件模块

    提供政策状态查询、事件管理、工作台操作等功能。
    """

    _OVERRIDE_LEVELS = frozenset({"P0", "P1", "P2", "P3"})

    def __init__(self, client: Any) -> None:
        """
        初始化 Policy 模块

        Args:
            client: AgomTradePro 客户端实例
        """
        super().__init__(client, "/api/policy")

    # =========================================================================
    # 基础功能
    # =========================================================================

    def get_status(self) -> PolicyStatus:
        """
        获取当前政策状态

        Returns:
            当前政策状态，包括档位和最近事件

        Example:
            >>> client = AgomTradeProClient()
            >>> status = client.policy.get_status()
            >>> print(f"当前档位: {status.current_gear}")
            >>> print(f"观测日期: {status.observed_at}")
        """
        response = self._get("status/")
        return self._parse_status(response)

    def get_events(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        event_type: str | None = None,
        gear: PolicyGear | None = None,
        limit: int = 100,
    ) -> list[PolicyEvent]:
        """
        获取政策事件列表

        Args:
            start_date: 开始日期过滤（可选）
            end_date: 结束日期过滤（可选）
            event_type: 事件类型过滤（可选）
            gear: 政策档位过滤（可选）
            limit: 返回数量限制

        Returns:
            政策事件列表

        Example:
            >>> from datetime import date
            >>> client = AgomTradeProClient()
            >>> events = client.policy.get_events(
            ...     start_date=date(2023, 1, 1),
            ...     gear="stimulus"
            ... )
            >>> for event in events:
            ...     print(f"{event.event_date}: {event.description}")
        """
        params: dict[str, Any] = {}

        if start_date is not None:
            params["start_date"] = start_date.isoformat()
        if end_date is not None:
            params["end_date"] = end_date.isoformat()
        if gear is not None:
            params["level"] = self._gear_to_level(gear)

        response = self._get("events/", params=params)
        if isinstance(response, dict):
            results = response.get(
                "events",
                response.get("results", response.get("data", [])),
            )
        elif isinstance(response, list):
            results = response
        else:
            results = []

        events = [self._parse_event(item) for item in results]
        if event_type is not None:
            events = [item for item in events if item.event_type == event_type]
        return events[:limit]

    def get_event(self, event_id: int) -> PolicyEvent:
        """
        获取单个政策事件详情

        Args:
            event_id: 事件 ID

        Returns:
            政策事件详情

        Raises:
            NotFoundError: 当事件不存在时

        Example:
            >>> client = AgomTradeProClient()
            >>> event = client.policy.get_event(123)
            >>> print(f"事件类型: {event.event_type}")
            >>> print(f"描述: {event.description}")
        """
        if type(event_id) is not int or event_id <= 0:
            raise ValidationError("event_id must be a positive integer")
        response = self.get_workbench_event_detail(event_id)
        item = response.get("item") if isinstance(response, dict) else None
        if (
            not isinstance(item, dict)
            or response.get("success") is not True
            or type(item.get("id")) is not int
            or item["id"] != event_id
        ):
            raise AgomTradeProAPIError("Policy detail identity mismatch")
        return self._parse_event(item, history=False)

    def create_event(
        self,
        event_date: date,
        event_type: str,
        description: str,
        gear: PolicyGear,
        *,
        level: PolicyLevel | None = None,
        title: str | None = None,
        evidence_url: str | None = None,
    ) -> PolicyEvent:
        """
        创建政策事件

        Args:
            event_date: 事件日期
            event_type: 事件类型
            description: 事件描述
            gear: 政策档位

        Returns:
            创建的政策事件

        Raises:
            ValidationError: 当参数验证失败时

        Example:
            >>> from datetime import date
            >>> client = AgomTradeProClient()
            >>> event = client.policy.create_event(
            ...     event_date=date(2024, 1, 1),
            ...     event_type="interest_rate_cut",
            ...     description="央行下调基准利率 25bp",
            ...     gear="stimulus"
            ... )
            >>> print(f"事件已创建: {event.id}")
        """
        level_value = level or self._gear_to_level(gear)
        data: dict[str, Any] = {
            "event_date": event_date.isoformat(),
            "level": level_value,
            "title": title or event_type.replace("_", " ").strip().title() or "Policy Event",
            "description": description,
            "evidence_url": evidence_url or "https://local.invalid/policy-event",
        }

        response = self._post("events/", json=data)
        if isinstance(response, dict) and "event" in response:
            response = response["event"]
        return self._parse_event(response)

    def update_event(
        self,
        event_id: int,
        event_date: date | None = None,
        event_type: str | None = None,
        description: str | None = None,
        gear: PolicyGear | None = None,
    ) -> PolicyEvent:
        """
        更新政策事件

        Args:
            event_id: 事件 ID
            event_date: 新的事件日期（可选）
            event_type: 新的事件类型（可选）
            description: 新的描述（可选）
            gear: 新的政策档位（可选）

        Returns:
            更新后的政策事件

        Raises:
            NotFoundError: 当事件不存在时
            ValidationError: 当参数验证失败时

        Example:
            >>> client = AgomTradeProClient()
            >>> event = client.policy.update_event(
            ...     event_id=123,
            ...     description="更新后的描述"
            ... )
        """
        data: dict[str, Any] = {}
        if event_date is not None:
            data["event_date"] = event_date.isoformat()
        if event_type is not None:
            data["event_type"] = event_type
        if description is not None:
            data["description"] = description
        if gear is not None:
            data["gear"] = gear

        response = self._put(f"events/{event_id}/", json=data)
        return self._parse_event(response)

    def delete_event(self, event_id: int) -> None:
        """
        删除政策事件

        Args:
            event_id: 事件 ID

        Raises:
            NotFoundError: 当事件不存在时

        Example:
            >>> client = AgomTradeProClient()
            >>> client.policy.delete_event(123)
            >>> print("事件已删除")
        """
        self._delete(f"events/{event_id}/")

    # =========================================================================
    # 工作台功能
    # =========================================================================

    def get_workbench_summary(self) -> WorkbenchSummary:
        """
        获取工作台概览

        Returns:
            工作台概览，包括双闸状态、待审核数、SLA 超时数等

        Example:
            >>> client = AgomTradeProClient()
            >>> summary = client.policy.get_workbench_summary()
            >>> print(f"政策档位: {summary.policy_level}")
            >>> print(f"闸门等级: {summary.gate_level}")
            >>> print(f"待审核: {summary.pending_review_count}")
        """
        response = self._get("workbench/summary/")
        return self._parse_workbench_summary(response)

    def get_workbench_items(
        self,
        tab: str = "pending",
        event_type: EventType | None = None,
        level: PolicyLevel | None = None,
        gate_level: GateLevel | None = None,
        asset_class: str | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> WorkbenchItemsResult:
        """
        获取工作台事件列表

        Args:
            tab: 标签页 (pending/effective/all)
            event_type: 事件类型过滤 (policy/hotspot/sentiment/mixed)
            level: 政策档位过滤 (P0/P1/P2/P3)
            gate_level: 闸门等级过滤 (L0/L1/L2/L3)
            asset_class: 资产分类过滤
            search: 关键词搜索
            page: 页码
            page_size: 每页数量

        Returns:
            工作台事件列表结果

        Example:
            >>> client = AgomTradeProClient()
            >>> result = client.policy.get_workbench_items(
            ...     tab="pending",
            ...     level="P2",
            ...     page=1
            ... )
            >>> for item in result.items:
            ...     print(f"{item.event_date}: {item.title}")
        """
        normalized_page = max(int(page), 1)
        normalized_page_size = max(int(page_size), 1)
        params: dict[str, Any] = {
            "tab": tab,
            "limit": normalized_page_size,
            "offset": (normalized_page - 1) * normalized_page_size,
        }

        if event_type is not None:
            params["event_type"] = event_type
        if level is not None:
            params["level"] = level
        if gate_level is not None:
            params["gate_level"] = gate_level
        if asset_class is not None:
            params["asset_class"] = asset_class
        if search is not None:
            params["search"] = search

        response = self._get("workbench/items/", params=params)
        return self._parse_workbench_items(response)

    def approve_event(self, event_id: int) -> dict[str, Any]:
        """
        审核通过事件

        Args:
            event_id: 事件 ID

        Returns:
            操作结果

        Raises:
            NotFoundError: 当事件不存在时
            ValidationError: 当事件状态不允许审核时

        Example:
            >>> client = AgomTradeProClient()
            >>> result = client.policy.approve_event(123)
            >>> print(f"审核结果: {result['success']}")
        """
        return self._post(f"workbench/items/{event_id}/approve/")

    def reject_event(self, event_id: int, reason: str) -> dict[str, Any]:
        """
        审核拒绝事件

        Args:
            event_id: 事件 ID
            reason: 拒绝原因（必填）

        Returns:
            操作结果

        Raises:
            NotFoundError: 当事件不存在时
            ValidationError: 当拒绝原因为空时

        Example:
            >>> client = AgomTradeProClient()
            >>> result = client.policy.reject_event(123, reason="信息不完整")
            >>> print(f"拒绝结果: {result['success']}")
        """
        return self._post(f"workbench/items/{event_id}/reject/", json={"reason": reason})

    def rollback_event(self, event_id: int, reason: str) -> dict[str, Any]:
        """
        回滚已生效事件

        Args:
            event_id: 事件 ID
            reason: 回滚原因（必填）

        Returns:
            操作结果

        Raises:
            NotFoundError: 当事件不存在时
            ValidationError: 当事件未生效时

        Example:
            >>> client = AgomTradeProClient()
            >>> result = client.policy.rollback_event(123, reason="信息有误需重新审核")
            >>> print(f"回滚结果: {result['success']}")
        """
        return self._post(f"workbench/items/{event_id}/rollback/", json={"reason": reason})

    def override_event(
        self,
        event_id: int,
        reason: str,
        new_level: str | None = None,
        expires_in_hours: int | None = None,
    ) -> dict[str, Any]:
        """
        临时豁免事件

        Args:
            event_id: 事件 ID
            reason: 豁免原因（必填）
            new_level: 可选的新档位（`P0`/`P1`/`P2`/`P3`）
            expires_in_hours: 历史兼容参数，当前 canonical API 不支持

        Returns:
            操作结果

        Raises:
            NotFoundError: 当事件不存在时
            ValidationError: 当豁免原因为空时

        Example:
            >>> client = AgomTradeProClient()
            >>> result = client.policy.override_event(
            ...     123,
            ...     reason="特殊情况临时豁免",
            ...     new_level="P1",
            ... )
            >>> print(f"豁免结果: {result['success']}")
        """
        if expires_in_hours is not None:
            raise ValidationError(
                message=(
                    "Legacy override expiry is unsupported by the canonical policy "
                    "workbench API. Use `new_level` or omit the field."
                ),
                errors={"expires_in_hours": ["unsupported legacy parameter"]},
            )

        data: dict[str, Any] = {"reason": reason}
        if new_level is not None:
            normalized_level = str(new_level).strip().upper()
            if normalized_level not in self._OVERRIDE_LEVELS:
                raise ValidationError(
                    message="Validation failed.",
                    errors={"new_level": [f"must be one of {sorted(self._OVERRIDE_LEVELS)}"]},
                )
            data["new_level"] = normalized_level

        return self._post(f"workbench/items/{event_id}/override/", json=data)

    def get_sentiment_gate_state(self, asset_class: str = "all") -> SentimentGateState:
        """
        获取热点情绪闸门状态

        Returns:
            热点情绪闸门状态

        Example:
            >>> client = AgomTradeProClient()
            >>> state = client.policy.get_sentiment_gate_state()
            >>> print(f"闸门等级: {state.gate_level}")
            >>> print(f"热度评分: {state.global_heat}")
            >>> print(f"情绪评分: {state.global_sentiment}")
        """
        response = self._get("sentiment-gate/state/", params={"asset_class": asset_class})
        return self._parse_sentiment_gate_state(response)

    # =========================================================================
    # 新增 API (2026-02-28)
    # =========================================================================

    def get_workbench_bootstrap(self) -> dict[str, Any]:
        """
        获取工作台启动数据

        一次性获取工作台初始化所需的所有数据：
        - summary: 工作台概览
        - default_list: 默认事件列表
        - filter_options: 筛选选项
        - trend: 趋势数据
        - fetch_status: 抓取状态

        Returns:
            工作台启动数据

        Example:
            >>> client = AgomTradeProClient()
            >>> bootstrap = client.policy.get_workbench_bootstrap()
            >>> print(f"政策档位: {bootstrap['summary']['policy_level']}")
            >>> print(f"事件数量: {len(bootstrap['default_list'])}")
        """
        response = self._get("workbench/bootstrap/")
        raw = response.get("summary")
        data = raw if isinstance(raw, dict) else {}
        summary = self._parse_workbench_summary(data)
        nested = {
            **data,
            "policy_level": summary.policy_level,
            "policy_level_name": summary.policy_level_name,
            "requires_manual_approval": summary.requires_manual_approval,
            "must_not_use_for_decision": summary.must_not_use_for_decision,
            "blocked_reason": summary.blocked_reason,
        }
        # Do not promote last_fetch_at to an effective classification time.
        if "observed_at" in data and summary.observed_at is None:
            nested["observed_at"] = None
        if "trace_id" in data:
            nested["trace_id"] = _trace_id(data["trace_id"])
        if "freshness_status" in data:
            nested["freshness_status"] = _freshness(data["freshness_status"])
        return {**response, "summary": nested}

    def get_workbench_event_detail(self, event_id: int) -> dict[str, Any]:
        """
        获取工作台事件详情

        Args:
            event_id: 事件 ID

        Returns:
            事件详情，包括来源信息

        Raises:
            NotFoundError: 当事件不存在时

        Example:
            >>> client = AgomTradeProClient()
            >>> detail = client.policy.get_workbench_event_detail(123)
            >>> print(f"标题: {detail['title']}")
            >>> print(f"来源: {detail['rss_source_name']}")
        """
        return self._get(f"workbench/items/{event_id}/")

    def trigger_fetch(
        self,
        source_id: int | None = None,
        force_refetch: bool = False,
    ) -> dict[str, Any]:
        """
        触发 RSS 抓取

        Args:
            source_id: 指定 RSS 源 ID（None 表示全部）
            force_refetch: 是否强制重新抓取

        Returns:
            抓取结果，包括处理数量、新事件数量等

        Example:
            >>> client = AgomTradeProClient()
            >>> # 抓取全部
            >>> result = client.policy.trigger_fetch()
            >>> print(f"新事件: {result['new_policy_events']}")
            >>>
            >>> # 抓取指定源
            >>> result = client.policy.trigger_fetch(source_id=1, force_refetch=True)
        """
        data: dict[str, Any] = {"force_refetch": force_refetch}
        if source_id is not None:
            data["source_id"] = source_id

        return self._post("workbench/fetch/", json=data)

    def list_rss_sources(
        self,
        *,
        is_active: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Return persisted RSS source metadata without triggering a fetch."""
        params = None if is_active is None else {"is_active": str(is_active).lower()}
        response = self._get("rss/sources/", params=params)
        if isinstance(response, list):
            items = response
        elif isinstance(response, dict):
            items = response.get(
                "results",
                response.get("sources", response.get("data", [])),
            )
        else:
            items = []
        return [dict(item) for item in items if isinstance(item, dict)]

    def get_rss_source(self, source_id: int) -> dict[str, Any]:
        """Return one persisted RSS source without triggering a fetch."""
        if isinstance(source_id, bool) or not isinstance(source_id, int) or source_id <= 0:
            raise ValidationError(
                message="Validation failed.",
                errors={"source_id": ["must be a positive integer"]},
            )
        response = self._get(f"rss/sources/{source_id}/")
        return dict(response)

    # =========================================================================
    # 解析方法
    # =========================================================================

    def _parse_status(self, data: dict[str, Any]) -> PolicyStatus:
        """解析政策状态数据"""
        obs_date = _policy_day(data.get("observed_at"))
        cutoff = _policy_day(data.get("as_of_date"))
        raw_level = data.get("current_level")
        current_level: PolicyLevel | None = (
            raw_level if raw_level in ("PX", "P0", "P1", "P2", "P3") else None
        )
        current_gear = self._level_to_gear(current_level)
        if obs_date is None and current_gear == "neutral":
            current_gear = "unclassified"
        inconsistent = (
            current_level is None
            or data.get("current_gear", current_gear) != current_gear
            or ("as_of_date" in data and cutoff is None)
            or (cutoff is not None and obs_date is not None and obs_date > cutoff)
        )
        if inconsistent:
            current_gear = "unclassified"
        requires_manual_approval, blocked_reason = _policy_restrictions(
            data, current_level, observed=obs_date is not None, inconsistent=inconsistent
        )
        level_name = data.get("level_name")
        if (
            inconsistent
            or not isinstance(level_name, str)
            or not level_name.strip()
            or len(level_name.strip()) > 128
            or _UNSAFE_POLICY_TEXT_PATTERN.search(level_name)
        ):
            level_name = "待分类" if current_gear == "unclassified" else None
        freshness_status = _freshness(data.get("freshness_status"))
        trace_id = _trace_id(data.get("trace_id"))

        recent_event_payloads = list(data.get("recent_events", []))
        latest_event = data.get("latest_event")
        if isinstance(latest_event, dict):
            recent_event_payloads.append(latest_event)

        recent_events = []
        for event_data in recent_event_payloads:
            recent_events.append(self._parse_event(event_data))

        return PolicyStatus(
            current_gear=current_gear,
            observed_at=obs_date,
            recent_events=recent_events,
            current_level=current_level,
            level_name=level_name,
            requires_manual_approval=requires_manual_approval or obs_date is None,
            must_not_use_for_decision=bool(blocked_reason),
            freshness_status=freshness_status,
            blocked_reason=blocked_reason,
            trace_id=trace_id,
        )

    def _parse_event(self, data: dict[str, Any], *, history: bool = True) -> PolicyEvent:
        """解析政策事件数据"""
        if history and "event" in data and isinstance(data["event"], dict):
            data = data["event"]
        event_date = _required_event_day(data)

        return PolicyEvent(
            id=data.get("id", data.get("event_id", 0)),
            event_date=event_date,
            event_type=_event_type(data.get("event_type", "policy" if history else None)),
            description=data["description"],
            gear=data.get("gear", self._level_to_gear(data.get("level"))),
        )

    @staticmethod
    def _gear_to_level(gear: PolicyGear) -> PolicyLevel:
        mapping: dict[str, PolicyLevel] = {
            "unclassified": "PX",
            "neutral": "P0",
            "tightening": "P1",
            "stimulus": "P2",
        }
        return mapping.get(str(gear), "P0")

    @staticmethod
    def _level_to_gear(level: Any) -> PolicyGear:
        mapping: dict[str, PolicyGear] = {
            "P0": "neutral",
            "P1": "tightening",
            "P2": "stimulus",
            "P3": "stimulus",
            "PX": "unclassified",
        }
        return mapping.get(str(level), "unclassified")

    def _parse_workbench_summary(self, data: dict[str, Any]) -> WorkbenchSummary:
        """解析工作台概览数据"""
        raw_level = data.get("policy_level")
        policy_level: PolicyLevel = (
            raw_level if raw_level in ("PX", "P0", "P1", "P2", "P3") else "PX"
        )
        level_names = {
            "PX": "待分类",
            "P0": "常态",
            "P1": "预警",
            "P2": "干预",
            "P3": "危机",
        }
        raw_level_name = data.get("policy_level_name")
        policy_level_name = (
            raw_level_name.strip()
            if isinstance(raw_level_name, str)
            and raw_level_name.strip()
            and len(raw_level_name.strip()) <= 128
            and not _UNSAFE_POLICY_TEXT_PATTERN.search(raw_level_name)
            else level_names[policy_level]
        )
        observed_at = data.get("observed_at", data.get("last_fetch_at"))
        if isinstance(observed_at, str):
            try:
                parsed_observed_at = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
                observed_at = parsed_observed_at if parsed_observed_at.tzinfo is not None else None
            except ValueError:
                observed_at = None
        elif not isinstance(observed_at, datetime) or observed_at.tzinfo is None:
            observed_at = None
        # A fetch time describes the workbench feed, not an effective classification.
        explicit = "observed_at" in data and observed_at is not None
        future = explicit and observed_at > datetime.now(UTC)
        if future:
            observed_at = None
        requires_manual_approval, blocked_reason = _policy_restrictions(
            data, policy_level, observed=explicit and not future, inconsistent=future
        )
        return WorkbenchSummary(
            policy_level=policy_level,
            policy_level_name=policy_level_name,
            observed_at=observed_at,
            requires_manual_approval=requires_manual_approval,
            must_not_use_for_decision=bool(blocked_reason),
            blocked_reason=blocked_reason,
            gate_level=data.get("global_gate_level", data.get("gate_level")),
            gate_level_name=data.get("gate_level_name"),
            global_heat=data.get("global_heat_score", data.get("global_heat")),
            global_sentiment=data.get("global_sentiment_score", data.get("global_sentiment")),
            pending_review_count=data.get("pending_review_count", 0),
            sla_exceeded_count=data.get("sla_exceeded_count", 0),
            today_events_count=data.get("today_events_count", 0),
            effective_today_count=data.get("effective_today_count", 0),
        )

    def _parse_workbench_items(self, data: dict[str, Any]) -> WorkbenchItemsResult:
        """解析工作台事件列表数据"""
        items = []
        for item_data in data.get("items", data.get("results", [])):
            items.append(self._parse_workbench_event(item_data))

        return WorkbenchItemsResult(
            items=items,
            total_count=data.get("total", data.get("count", data.get("total_count", len(items)))),
            page=data.get("page", 1),
            page_size=data.get("page_size", 20),
        )

    def _parse_workbench_event(self, data: dict[str, Any]) -> WorkbenchEvent:
        """解析工作台事件数据"""
        event_date = _required_event_day(data)

        created_at = data.get("created_at")
        if isinstance(created_at, str):
            created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))

        level = data.get("level")
        return WorkbenchEvent(
            id=data["id"],
            event_date=event_date,
            event_type=_event_type(data.get("event_type")),
            level=level if level in ("PX", "P0", "P1", "P2", "P3") else "PX",
            title=data.get("title", ""),
            description=data.get("description"),
            gate_level=data.get("gate_level"),
            gate_effective=data.get("gate_effective", False),
            audit_status=data.get("audit_status", "pending_review"),
            ai_confidence=data.get("ai_confidence"),
            heat_score=data.get("heat_score"),
            sentiment_score=data.get("sentiment_score"),
            asset_class=data.get("asset_class"),
            created_at=created_at,
        )

    def _parse_sentiment_gate_state(self, data: dict[str, Any]) -> SentimentGateState:
        """解析热点情绪闸门状态数据"""
        heat_score = data.get("heat_score", data.get("global_heat"))
        sentiment_score = data.get("sentiment_score", data.get("global_sentiment"))
        data_sufficient = bool(
            data.get(
                "data_sufficient",
                heat_score is not None or sentiment_score is not None,
            )
        )
        must_not_use = bool(data.get("must_not_use_for_decision", not data_sufficient))
        return SentimentGateState(
            gate_level=data.get("gate_level", "L0"),
            global_heat=heat_score,
            global_sentiment=sentiment_score,
            max_position_cap=data.get("max_position_cap"),
            signal_paused=bool(data.get("signal_paused", must_not_use)),
            data_sufficient=data_sufficient,
            must_not_use_for_decision=must_not_use,
            blocked_reason=str(data.get("blocked_reason") or ""),
        )
