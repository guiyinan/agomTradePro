"""Provider health writes must stay outside every stable provider-config identity."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import cast

from apps.data_center.application.provider_health_recorder import persist_provider_health_metric
from apps.data_center.domain.entities import ProviderConfig
from apps.data_center.domain.protocols import (
    ProviderConfigRepositoryProtocol,
    ProviderRegistryProtocol,
)
from apps.data_center.infrastructure.provider_config_identity import (
    PROVIDER_HEALTH_OBSERVATION_KEYS,
    stable_provider_extra_config,
)


@dataclass
class _CapturingProviderRepository:
    """Record each saved provider config instead of persisting it."""

    saved: list[ProviderConfig] = field(default_factory=list)

    def save(self, config: ProviderConfig) -> ProviderConfig:
        """Capture the saved config."""

        self.saved.append(config)
        return config


class _UnusedRegistry:
    """Registry stub; non-enum capabilities never reach the runtime circuit."""


def _config(extra_config: dict[str, object]) -> ProviderConfig:
    """Return one synthetic AKShare provider config."""

    return ProviderConfig(
        id=3,
        name="AKShare Public",
        source_type="akshare",
        is_active=True,
        priority=10,
        api_key="",
        api_secret="",
        http_url="",
        api_endpoint="",
        extra_config=extra_config,
        description="",
    )


def test_health_recorder_writes_only_declared_observation_keys() -> None:
    """Every key the real recorder adds is excluded from stable provider identity."""

    stable: dict[str, object] = {
        "managed_by": "config-center",
        "financial_e1_capture_v2": {"main": "enabled", "balance": "enabled"},
    }
    repository = _CapturingProviderRepository()
    recorded_at = datetime(2026, 12, 12, 13, 38, 7, tzinfo=UTC)
    for success, error in ((True, ""), (False, "upstream timeout")):
        persist_provider_health_metric(
            cast(ProviderConfigRepositoryProtocol, repository),
            cast(ProviderRegistryProtocol, _UnusedRegistry()),
            _config(dict(stable)),
            capability="synthetic_financial_capture",
            latency_ms=120.5,
            success=success,
            error=error,
            recorded_at=recorded_at,
            output_count=1 if success else None,
        )

    assert len(repository.saved) == 2
    for saved in repository.saved:
        written = set(saved.extra_config) - set(stable)
        assert written, "recorder wrote no health observation"
        assert written <= PROVIDER_HEALTH_OBSERVATION_KEYS
        assert stable_provider_extra_config(saved.extra_config) == stable
