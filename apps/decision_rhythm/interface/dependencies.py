"""Compatibility exports for Decision Rhythm interface dependency builders."""

from rest_framework.exceptions import ValidationError
from rest_framework.request import Request

from apps.decision_rhythm.application.query_workflows import DecisionReadScope
from apps.decision_rhythm.composition import (
    ExecuteDecisionDependencies,
    build_cancel_decision_request_use_case,
    build_execute_decision_dependencies,
    build_get_active_cooldown_by_asset_use_case,
    build_get_cooldown_remaining_hours_use_case,
    build_get_decision_quota_by_period_use_case,
    build_get_decision_quota_config_page_use_case,
    build_get_decision_quota_page_use_case,
    build_get_decision_request_statistics_use_case,
    build_get_decision_request_use_case,
    build_get_rhythm_summary_use_case,
    build_get_trend_data_use_case,
    build_list_active_cooldowns_use_case,
    build_list_decision_quotas_use_case,
    build_list_decision_requests_use_case,
    build_precheck_decision_use_case,
    build_reset_quota_by_account_use_case,
    build_submit_batch_workflow_use_case,
    build_submit_decision_workflow_use_case,
    build_update_quota_config_use_case,
)
from core.exceptions import AuthorizationError


def decision_read_scope(request: Request) -> DecisionReadScope:
    """Resolve current ownership for authenticated decision read endpoints."""
    if not request.user.is_authenticated or not request.user.is_active:
        raise AuthorizationError()
    # DRF treats empty optional HTML values as absent and normally takes the last duplicate.
    values = request.query_params.getlist("account_id")
    if len(values) > 1 or (values and not values[0].strip()):
        raise ValidationError({"account_id": "请指定一个非空账户"})
    return DecisionReadScope.for_reader(user_id=request.user.pk, is_staff=request.user.is_staff)


__all__ = [
    "decision_read_scope",
    "ExecuteDecisionDependencies",
    "build_cancel_decision_request_use_case",
    "build_execute_decision_dependencies",
    "build_get_active_cooldown_by_asset_use_case",
    "build_get_cooldown_remaining_hours_use_case",
    "build_get_decision_quota_by_period_use_case",
    "build_get_decision_quota_config_page_use_case",
    "build_get_decision_quota_page_use_case",
    "build_get_decision_request_statistics_use_case",
    "build_get_decision_request_use_case",
    "build_get_rhythm_summary_use_case",
    "build_get_trend_data_use_case",
    "build_list_active_cooldowns_use_case",
    "build_list_decision_quotas_use_case",
    "build_list_decision_requests_use_case",
    "build_precheck_decision_use_case",
    "build_reset_quota_by_account_use_case",
    "build_submit_batch_workflow_use_case",
    "build_submit_decision_workflow_use_case",
    "build_update_quota_config_use_case",
]
