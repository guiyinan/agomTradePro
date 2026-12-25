"""Convert create and partial-update input into typed egress rules."""

from __future__ import annotations

from collections.abc import Mapping

from apps.data_center.domain.egress_routing import (
    EgressRouteRule,
    EgressRoutingError,
    EgressStrategy,
)


def _build_rule(
    payload: Mapping[str, object],
    *,
    rule_id: int | None,
    existing: EgressRouteRule | None,
) -> EgressRouteRule:
    """Build a typed rule from create or partial-update input."""

    def value(key: str, default: object) -> object:
        return payload[key] if key in payload else default

    provider_id = _int(
        value("provider_id", existing.provider_id if existing else None), "provider_id"
    )
    dataset_key = _text(
        value("dataset_key", existing.dataset_key if existing else ""), "dataset_key"
    )
    domain_pattern = _text(
        value("domain_pattern", existing.domain_pattern if existing else ""), "domain_pattern"
    )
    deployment_region = _text(
        value("deployment_region", existing.deployment_region if existing else ""),
        "deployment_region",
    )
    raw_strategy = value("strategy", existing.strategy.value if existing else None)
    if not isinstance(raw_strategy, str):
        raise EgressRoutingError("strategy is required", code="EGRESS_STRATEGY_REQUIRED")
    try:
        strategy = EgressStrategy(raw_strategy.strip().lower())
    except ValueError as exc:
        raise EgressRoutingError("invalid egress strategy") from exc
    if strategy is EgressStrategy.DIRECT:
        fixed_egress_id = None
    else:
        fixed_egress_id = _optional_int(
            value("fixed_egress_id", existing.fixed_egress_id if existing else None),
            "fixed_egress_id",
        )
    priority = _int(value("priority", existing.priority if existing else 100), "priority")
    enabled = _bool(value("enabled", existing.enabled if existing else False), "enabled")
    return EgressRouteRule(
        rule_id=rule_id,
        provider_id=provider_id,
        dataset_key=dataset_key,
        domain_pattern=domain_pattern,
        deployment_region=deployment_region,
        strategy=strategy,
        fixed_egress_id=fixed_egress_id,
        priority=priority,
        enabled=enabled,
    )


def _int(value: object, key: str) -> int:
    """Narrow a positive integer payload field."""

    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise EgressRoutingError(
            f"{key} must be a positive integer", code="EGRESS_INVALID_CONFIGURATION"
        )
    return value


def _optional_int(value: object, key: str) -> int | None:
    """Narrow an optional positive integer payload field."""

    if value is None:
        return None
    return _int(value, key)


def _text(value: object, key: str) -> str:
    """Narrow a required text payload field."""

    if not isinstance(value, str) or not value.strip():
        raise EgressRoutingError(f"{key} is required", code="EGRESS_INVALID_CONFIGURATION")
    return value.strip()


def _bool(value: object, key: str) -> bool:
    """Narrow a boolean payload field."""

    if not isinstance(value, bool):
        raise EgressRoutingError(f"{key} must be boolean", code="EGRESS_INVALID_CONFIGURATION")
    return value
