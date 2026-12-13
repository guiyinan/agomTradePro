"""Stable identity material for persisted provider configuration.

Provider health recording (``provider_health_recorder`` and the connection
probe workflow) writes runtime observations into ``ProviderConfigModel.extra_config``
on every provider call. Those observations are not configuration: any identity
or drift check that hashes ``extra_config`` must exclude them, otherwise ordinary
production traffic on the same provider invalidates an in-flight bounded run.
"""

from __future__ import annotations

from collections.abc import Mapping

PROVIDER_HEALTH_OBSERVATION_KEYS: frozenset[str] = frozenset(
    {
        "health_metrics",
        "health_metrics_by_dataset",
        "provider_avg_latency_ms",
        "provider_last_error",
        "provider_last_probe_at",
        "provider_last_status",
        "provider_last_success_at",
        "provider_success_count",
    }
)


def stable_provider_extra_config(extra_config: Mapping[str, object]) -> dict[str, object]:
    """Return provider extra config without mutable runtime health observations."""

    return {
        key: value
        for key, value in extra_config.items()
        if key not in PROVIDER_HEALTH_OBSERVATION_KEYS
    }


__all__ = ["PROVIDER_HEALTH_OBSERVATION_KEYS", "stable_provider_extra_config"]
