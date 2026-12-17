"""Locked confirmation and rendering for imported recommendation links."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.exceptions import (
    AuthorizationError,
    BusinessLogicError,
    InvalidInputError,
    ResourceNotFoundError,
)

from ..domain.execution_link_matching import execution_link_match_status

if TYPE_CHECKING:
    from .recommendation_models import DecisionExecutionLinkModel


class ExecutionLinkConfirmationMixin:
    """Confirm links under the original row locks and return their review state."""

    @staticmethod
    def _execution_link_payload(model: DecisionExecutionLinkModel) -> dict[str, Any]:
        """Return the complete current match and human-confirmation review state."""

        return {
            "id": model.id,
            "recommendation_id": model.recommendation_id,
            "transaction_id": model.transaction_id,
            "transaction_source": model.transaction_source,
            "account_id": model.account_id,
            "security_code": model.security_code,
            "actual_action": model.actual_action,
            "match_method": model.match_method,
            "match_confidence": model.match_confidence,
            "match_status": execution_link_match_status(
                match_method=model.match_method,
                confirmed_by_id=model.confirmed_by_id,
                confirmed_at=model.confirmed_at,
            ),
            "candidate_recommendation_ids": list(model.candidate_recommendation_ids or []),
            "confirmed_by_id": model.confirmed_by_id,
            "confirmed_at": model.confirmed_at.isoformat() if model.confirmed_at else None,
            "notes": model.notes,
            "created_at": model.created_at.isoformat() if model.created_at else None,
        }

    def confirm_execution_link(
        self,
        *,
        link_id: int,
        account_ids: list[str] | None,
        actor_user_id: int,
        recommendation_id: str,
        confirmed_at: datetime,
    ) -> dict[str, Any]:
        """Confirm one owned manual-trade attribution and adopt its exact recommendation."""

        from .models import DecisionExecutionLinkModel, UnifiedRecommendationModel

        if timezone.is_naive(confirmed_at):
            raise InvalidInputError("确认时间必须包含时区", code="CONFIRMATION_TIME_REQUIRED")
        try:
            with transaction.atomic():
                selector = DecisionExecutionLinkModel.objects.filter(pk=link_id).first()
                if selector is None:
                    raise ResourceNotFoundError(
                        "推荐执行关联不存在", code="EXECUTION_LINK_NOT_FOUND"
                    )
                related = list(
                    DecisionExecutionLinkModel.objects.select_for_update()
                    .filter(
                        transaction_source=selector.transaction_source,
                        transaction_id=selector.transaction_id,
                    )
                    .order_by("pk")
                )
                link = next((row for row in related if row.pk == link_id), None)
                if link is None:
                    raise ResourceNotFoundError(
                        "推荐执行关联不存在", code="EXECUTION_LINK_NOT_FOUND"
                    )
                if account_ids is not None and link.account_id not in account_ids:
                    raise AuthorizationError(
                        "无权确认该账户的推荐关联", code="EXECUTION_LINK_ACCOUNT_FORBIDDEN"
                    )
                if link.transaction_source != "account_transaction":
                    raise BusinessLogicError(
                        "只有手工导入成交可以人工确认推荐关联",
                        code="EXECUTION_LINK_NOT_MANUAL_IMPORT",
                    )
                for other in related:
                    if other.pk == link.pk:
                        continue
                    if (
                        other.account_id != link.account_id
                        or other.security_code != link.security_code
                        or other.actual_action != link.actual_action
                    ):
                        raise BusinessLogicError(
                            "同一成交的关联范围不一致",
                            code="EXECUTION_LINK_SCOPE_CONFLICT",
                            status_code=409,
                        )
                    if (
                        other.match_method == "manual"
                        and other.confirmed_by_id is not None
                        and other.confirmed_at is not None
                    ):
                        raise BusinessLogicError(
                            "该成交已确认其他推荐，不能覆盖",
                            code="EXECUTION_LINK_ALREADY_CONFIRMED",
                            status_code=409,
                        )
                if (
                    link.match_method == "manual"
                    and link.recommendation_id
                    and link.recommendation_id != recommendation_id
                ):
                    raise BusinessLogicError(
                        "该成交已确认其他推荐，不能覆盖",
                        code="EXECUTION_LINK_ALREADY_CONFIRMED",
                        status_code=409,
                    )
                if (
                    link.match_method == "manual"
                    and link.recommendation_id == recommendation_id
                    and link.confirmed_by_id is not None
                    and link.confirmed_at is not None
                ):
                    return self._execution_link_payload(link)

                candidates = link.candidate_recommendation_ids or []
                if not isinstance(candidates, list) or not all(
                    isinstance(candidate, str) and candidate for candidate in candidates
                ):
                    raise BusinessLogicError(
                        "关联候选清单无效",
                        code="EXECUTION_LINK_CANDIDATES_INVALID",
                    )
                if candidates and recommendation_id not in candidates:
                    raise InvalidInputError(
                        "所选推荐不在该成交的候选清单中",
                        code="RECOMMENDATION_NOT_EXECUTION_CANDIDATE",
                    )
                expected_side = {"buy": "BUY", "sell": "SELL"}.get(link.actual_action.lower())
                if expected_side is None:
                    raise BusinessLogicError(
                        "成交方向无法确认",
                        code="EXECUTION_LINK_ACTION_INVALID",
                    )
                recommendation = (
                    UnifiedRecommendationModel.objects.select_for_update()
                    .filter(
                        recommendation_id=recommendation_id,
                        account_id=link.account_id,
                        security_code=link.security_code,
                        side=expected_side,
                    )
                    .first()
                )
                if recommendation is None:
                    raise InvalidInputError(
                        "推荐与成交的账户、证券或方向不一致",
                        code="RECOMMENDATION_EXECUTION_SCOPE_MISMATCH",
                    )

                link.recommendation_id = recommendation.recommendation_id
                link.match_method = "manual"
                link.match_confidence = 1.0
                link.confirmed_by_id = actor_user_id
                link.confirmed_at = confirmed_at
                link.save(
                    update_fields=[
                        "recommendation_id",
                        "match_method",
                        "match_confidence",
                        "confirmed_by",
                        "confirmed_at",
                    ]
                )
                recommendation.user_action = "ADOPTED"
                recommendation.user_action_at = confirmed_at
                recommendation.user_action_note = f"Confirmed execution link {link.pk}"
                recommendation.save(
                    update_fields=[
                        "user_action",
                        "user_action_at",
                        "user_action_note",
                        "updated_at",
                    ]
                )
                return self._execution_link_payload(link)
        except IntegrityError as error:
            raise BusinessLogicError(
                "推荐关联确认与现有记录冲突",
                code="EXECUTION_LINK_CONFIRMATION_CONFLICT",
                status_code=409,
            ) from error
