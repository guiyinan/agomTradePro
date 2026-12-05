"""Bind current valuation facts and their audit to a retained provider session."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Protocol, runtime_checkable

from apps.data_center.application.provider_response_payload import (
    ProviderResponsePayloadReference,
    ProviderResponsePayloadRepositoryPort,
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.domain.entities import ProviderConfig, ValuationFact
from apps.data_center.domain.provider_response import ProviderResponseCapture
from apps.data_center.domain.raw_landing import RawPayload
from apps.data_center.domain.rules import normalize_asset_code
from core.exceptions import DataFetchError


class ValuationPayloadRepository(ProviderResponsePayloadRepositoryPort, Protocol):
    """Persist an immutable payload and re-open its stored record by identity."""

    def get_by_id(self, payload_id: str) -> RawPayload | None:
        """Read one immutable session response by its storage identifier."""
        ...


@dataclass(frozen=True, slots=True)
class CapturedValuationSession:
    """Scoped valuation rows derived from one physical full-market daily_basic response."""

    provider_id: int
    provider_name: str
    trade_date: date
    facts: tuple[ValuationFact, ...]
    capture: ProviderResponseCapture = field(repr=False)
    sensitive_values: tuple[str, ...] = field(default=(), repr=False)

    def validate_request(
        self, config: ProviderConfig, trade_date: date, asset_codes: list[str]
    ) -> None:
        """Bind the returned rows to the expected provider, trading day and public request."""
        requested = {normalize_asset_code(code, "tushare") for code in asset_codes}
        received = {fact.asset_code for fact in self.facts}
        if (
            type(self.provider_id) is not int
            or self.provider_id != config.id
            or self.provider_name != config.name
            or self.trade_date != trade_date
            or len(received) != len(self.facts)
            or not received.issubset(requested)
            or any(
                fact.source != config.source_type
                or fact.val_date != trade_date
                or fact.raw_payload_hash != self.capture.body_sha256
                or fact.fetched_at != self.capture.response_completed_at
                or fact.available_at != self.capture.response_completed_at
                or fact.source_record_id
                != f"tushare:daily_basic:{trade_date:%Y%m%d}:{fact.asset_code}:{self.capture.body_sha256[:16]}"
                for fact in self.facts
            )
        ):
            raise DataFetchError(
                "Current valuation rows do not match the requested captured session.",
                code="VALUATION_SESSION_CAPTURE_MISMATCH",
            )

    def retain(self, repository: ValuationPayloadRepository) -> ProviderResponsePayloadReference:
        """Retain the physical batch once. Each consuming sync audit carries its reference."""
        reference = RetainProviderResponsePayloadUseCase(repository).execute(
            self.capture,
            provider_name=self.provider_name,
            dataset_key="equity.valuation.fact",
            api_name="daily_basic",
            request_params={"trade_date": self.trade_date.strftime("%Y%m%d")},
            sensitive_values=self.sensitive_values,
        )
        stored = repository.get_by_id(reference.payload_id)
        if stored is None or not reference.original_body_retained or not reference.verifies(stored):
            raise DataFetchError(
                "The original valuation response could not be verified in raw storage.",
                code="VALUATION_SESSION_ORIGINAL_UNVERIFIED",
            )
        return reference


@runtime_checkable
class CapturedValuationProvider(Protocol):
    """Fetch bounded valuation rows and the exact full-session response behind them."""

    def fetch_current_valuations_with_capture(
        self, asset_codes: list[str], as_of_date: date
    ) -> CapturedValuationSession:
        """Return rows and source bytes from the same session request."""
        ...
