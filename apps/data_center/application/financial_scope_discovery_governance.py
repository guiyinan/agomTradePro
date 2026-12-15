"""Parse externally reviewed full-scope discovery approvals."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Literal, Protocol

from apps.data_center.domain.financial_scope_discovery import (
    FinancialScopeDiscoveryAuthorization,
    FinancialScopeDiscoveryBinding,
    FinancialScopeDiscoveryError,
    FinancialScopeManifestReview,
    FinancialScopeSingleOwnerPolicy,
    ReviewMode,
)

_AUTHORIZATION_SCHEMA = "data-center.financial-scope-discovery-authorization.v1"
_REVIEW_SCHEMA = "data-center.financial-scope-manifest-review.v1"
_SEED_REVIEW_SCHEMA = "data-center.financial-scope-manifest-review.v2"
_AUTHORIZATION_KEYS = frozenset(
    {
        "schema_version",
        "approval_id",
        "approved_by",
        "approved_at",
        "approval_receipt_sha256",
        "expires_at",
        "approved",
        "recorded_by",
        "event_id",
        "binding",
        "universe",
        "budget",
    }
)
_REVIEW_KEYS = frozenset(
    {
        "schema_version",
        "candidate_sha",
        "manifest_sha256",
        "universe_sha256",
        "provider_identity_sha256",
        "contract_sha256",
        "deployment_region",
        "approval_id",
        "approved_by",
        "recorded_by",
        "event_id",
        "approval_receipt_sha256",
        "role",
        "environment",
        "report_sha256",
        "approved_at",
        "expires_at",
    }
)
_REVIEW_MODE_KEY = "review_mode"
_REVIEW_POLICY_KEY = "single_owner_policy_approval_id"
_POLICY_SCHEMA = "data-center.financial-single-owner-approval-policy.v1"
_POLICY_KEYS = frozenset(
    {
        "schema_version",
        "approval_id",
        "approved_by",
        "recorded_by",
        "event_id",
        "approval_receipt_sha256",
        "environment",
        "approved_at",
        "approved",
    }
)
_BINDING_KEYS = frozenset(
    {
        "candidate_sha",
        "provider_id",
        "provider_name",
        "provider_identity_sha256",
        "contract_id",
        "contract_version",
        "contract_sha256",
        "parser_id",
        "parser_sha256",
        "deployment_region",
    }
)
_UNIVERSE_KEYS = frozenset({"asset_count", "sha256"})
_BUDGET_KEYS = frozenset(
    {"maximum_logical_requests", "maximum_physical_attempts", "maximum_rows_per_asset"}
)


def parse_financial_scope_discovery_authorization(
    record: object,
) -> FinancialScopeDiscoveryAuthorization:
    """Narrow one exact externally approved record into a trusted domain value."""

    payload = _mapping(record)
    if (
        set(payload) != _AUTHORIZATION_KEYS
        or payload.get("schema_version") != _AUTHORIZATION_SCHEMA
    ):
        raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_AUTHORIZATION_INVALID")
    if payload.get("approved") is not True:
        raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_AUTHORIZATION_INVALID")
    raw_binding = _mapping(payload.get("binding"))
    raw_universe = _mapping(payload.get("universe"))
    raw_budget = _mapping(payload.get("budget"))
    if (
        set(raw_binding) != _BINDING_KEYS
        or set(raw_universe) != _UNIVERSE_KEYS
        or set(raw_budget) != _BUDGET_KEYS
    ):
        raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_AUTHORIZATION_INVALID")
    try:
        binding = FinancialScopeDiscoveryBinding(
            candidate_sha=_text(raw_binding, "candidate_sha"),
            provider_id=_positive_int(raw_binding, "provider_id"),
            provider_name=_text(raw_binding, "provider_name"),
            provider_identity_sha256=_text(raw_binding, "provider_identity_sha256"),
            contract_id=_text(raw_binding, "contract_id"),
            contract_version=_text(raw_binding, "contract_version"),
            contract_sha256=_text(raw_binding, "contract_sha256"),
            parser_id=_text(raw_binding, "parser_id"),
            parser_sha256=_text(raw_binding, "parser_sha256"),
            deployment_region=_text(raw_binding, "deployment_region"),
        )
        universe_count = _positive_int(raw_universe, "asset_count")
        authorization = FinancialScopeDiscoveryAuthorization(
            approval_id=_text(payload, "approval_id"),
            candidate_sha=binding.candidate_sha,
            approved_by=_text(payload, "approved_by"),
            recorded_by=_text(payload, "recorded_by"),
            event_id=_text(payload, "event_id"),
            receipt_sha256=_text(payload, "approval_receipt_sha256"),
            provider_id=binding.provider_id,
            provider_identity_sha256=binding.provider_identity_sha256,
            contract_id=binding.contract_id,
            contract_sha256=binding.contract_sha256,
            deployment_region=binding.deployment_region,
            universe_count=universe_count,
            universe_sha256=_text(raw_universe, "sha256"),
            maximum_logical_requests=_positive_int(raw_budget, "maximum_logical_requests"),
            maximum_physical_attempts=_positive_int(raw_budget, "maximum_physical_attempts"),
            maximum_rows_per_asset=_positive_int(raw_budget, "maximum_rows_per_asset"),
            approved_at=_datetime(payload, "approved_at"),
            expires_at=_datetime(payload, "expires_at"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, FinancialScopeDiscoveryError):
            raise
        raise FinancialScopeDiscoveryError(
            "FINANCIAL_SCOPE_DISCOVERY_AUTHORIZATION_INVALID"
        ) from None
    return authorization


def parse_financial_scope_manifest_review(record: object) -> FinancialScopeManifestReview:
    """Narrow one independently approved manifest review event payload."""

    payload = _mapping(record)
    review_mode: ReviewMode = "dual_control"
    policy_approval_id: str | None = None
    keys = set(payload)
    seed = payload.get("typed_seed_sha256")
    if payload.get("schema_version") == _SEED_REVIEW_SCHEMA:
        if type(seed) is not str:
            raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_APPROVAL_BINDING_INVALID")
    elif payload.get("schema_version") != _REVIEW_SCHEMA or seed is not None:
        raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_APPROVAL_BINDING_INVALID")
    keys.discard("typed_seed_sha256")
    if _REVIEW_POLICY_KEY in payload and payload[_REVIEW_POLICY_KEY] is None:
        keys.discard(_REVIEW_POLICY_KEY)  # dataclass-shaped dual-control payloads carry None
    if _REVIEW_MODE_KEY in payload:
        # review_mode is part of the hashed payload, so it cannot be swapped after the owner event.
        if payload[_REVIEW_MODE_KEY] == "single_owner":
            review_mode = "single_owner"
            keys.discard(_REVIEW_POLICY_KEY)
            raw_policy = payload.get(_REVIEW_POLICY_KEY)
            policy_approval_id = raw_policy if type(raw_policy) is str else None
        elif payload[_REVIEW_MODE_KEY] != "dual_control":
            raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_APPROVAL_BINDING_INVALID")
        keys.discard(_REVIEW_MODE_KEY)
    if keys != _REVIEW_KEYS or (review_mode == "single_owner" and policy_approval_id is None):
        raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_APPROVAL_BINDING_INVALID")
    try:
        role_text = _text(payload, "role")
        if role_text == "data_owner":
            role: Literal["data_owner", "independent_reviewer"] = "data_owner"
        elif role_text == "independent_reviewer":
            role = "independent_reviewer"
        else:
            raise ValueError
        environment_text = _text(payload, "environment")
        if environment_text == "isolated":
            environment: Literal["isolated", "production"] = "isolated"
        elif environment_text == "production":
            environment = "production"
        else:
            raise ValueError
        return FinancialScopeManifestReview(
            candidate_sha=_text(payload, "candidate_sha"),
            manifest_sha256=_text(payload, "manifest_sha256"),
            universe_sha256=_text(payload, "universe_sha256"),
            provider_identity_sha256=_text(payload, "provider_identity_sha256"),
            contract_sha256=_text(payload, "contract_sha256"),
            deployment_region=_text(payload, "deployment_region"),
            approval_id=_text(payload, "approval_id"),
            approved_by=_text(payload, "approved_by"),
            recorded_by=_text(payload, "recorded_by"),
            event_id=_text(payload, "event_id"),
            receipt_sha256=_text(payload, "approval_receipt_sha256"),
            role=role,
            environment=environment,
            report_sha256=_text(payload, "report_sha256"),
            approved_at=_datetime(payload, "approved_at"),
            expires_at=_datetime(payload, "expires_at"),
            review_mode=review_mode,
            single_owner_policy_approval_id=policy_approval_id,
            typed_seed_sha256=seed,
        )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, FinancialScopeDiscoveryError):
            raise
        raise FinancialScopeDiscoveryError(
            "FINANCIAL_SCOPE_DISCOVERY_APPROVAL_BINDING_INVALID"
        ) from None


def parse_financial_scope_single_owner_policy(record: object) -> FinancialScopeSingleOwnerPolicy:
    """Narrow one Owner-recorded single-owner approval policy payload."""

    payload = _mapping(record)
    keys = set(payload)
    has_expiry = "expires_at" in keys
    keys.discard("expires_at")
    if keys != _POLICY_KEYS or payload.get("schema_version") != _POLICY_SCHEMA:
        raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_APPROVAL_BINDING_INVALID")
    try:
        if payload.get("approved") is not True:
            raise ValueError("approved")
        environment_text = _text(payload, "environment")
        if environment_text == "isolated":
            environment: Literal["isolated", "production"] = "isolated"
        elif environment_text == "production":
            environment = "production"
        else:
            raise ValueError("environment")
        return FinancialScopeSingleOwnerPolicy(
            approval_id=_text(payload, "approval_id"),
            approved_by=_text(payload, "approved_by"),
            recorded_by=_text(payload, "recorded_by"),
            event_id=_text(payload, "event_id"),
            receipt_sha256=_text(payload, "approval_receipt_sha256"),
            environment=environment,
            approved_at=_datetime(payload, "approved_at"),
            expires_at=_datetime(payload, "expires_at") if has_expiry else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, FinancialScopeDiscoveryError):
            raise
        raise FinancialScopeDiscoveryError(
            "FINANCIAL_SCOPE_DISCOVERY_APPROVAL_BINDING_INVALID"
        ) from None


class FinancialScopeSingleOwnerPolicySource(Protocol):
    """Port returning the unique active single-owner policy, or ``None`` for dual control."""

    def get_active(
        self, *, environment: Literal["isolated", "production"], now: datetime
    ) -> FinancialScopeSingleOwnerPolicy | None:
        """Return the policy only when it is recorded, owner-approved, unrevoked and unexpired."""
        ...


def _mapping(value: object) -> Mapping[str, object]:
    """Require one string-keyed JSON object."""

    if not isinstance(value, Mapping) or any(type(key) is not str for key in value):
        raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_AUTHORIZATION_INVALID")
    return value


def _text(payload: Mapping[str, object], name: str) -> str:
    """Read one canonical non-empty token without coercion."""

    value = payload.get(name)
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(name)
    return value


def _positive_int(payload: Mapping[str, object], name: str) -> int:
    """Read one positive integer, rejecting bool values."""

    value = payload.get(name)
    if type(value) is not int or value <= 0:
        raise ValueError(name)
    return value


def _datetime(payload: Mapping[str, object], name: str) -> datetime:
    """Parse one explicitly timezone-aware ISO timestamp."""

    value = _text(payload, name)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(name) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(name)
    return parsed


__all__ = [
    "parse_financial_scope_discovery_authorization",
    "parse_financial_scope_manifest_review",
    "parse_financial_scope_single_owner_policy",
    "FinancialScopeSingleOwnerPolicySource",
]
