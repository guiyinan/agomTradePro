"""Shared egress application ports and transport results."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable
from uuid import UUID

from apps.data_center.domain.egress_routing import (
    EgressRequestContext,
    EgressRouteDecision,
    EgressRouteRule,
    EgressRoutingError,
)
from apps.data_center.domain.financial_response_evidence import (
    FinancialRequestScope,
    FinancialResponseEvidence,
    FinancialResponseScope,
)
from apps.data_center.domain.provider_document_response import ProviderDocumentResponseCapture
from apps.data_center.domain.provider_response import ProviderResponseCapture


class EgressRuleRepositoryProtocol(Protocol):
    """Application port implemented by Data Center rule persistence."""

    def list(self, *, include_disabled: bool = True) -> tuple[EgressRouteRule, ...]:
        """List route rules."""
        ...

    def get(self, rule_id: int) -> EgressRouteRule | None:
        """Read one route rule."""
        ...

    def create(self, rule: EgressRouteRule) -> EgressRouteRule:
        """Create one route rule."""
        ...

    def update(self, rule_id: int, rule: EgressRouteRule) -> EgressRouteRule | None:
        """Update one route rule."""
        ...


class EgressAuditWriterProtocol(Protocol):
    """Application port for redacted transport attempt audit evidence."""

    def record(
        self,
        *,
        request_id: UUID,
        provider_id: int | None,
        dataset_key: str,
        target_host: str,
        deployment_region: str,
        rule_id: int | None,
        egress_id: int | None,
        attempt: int,
        outcome: str,
        error_code: str = "",
        latency_ms: float | None = None,
    ) -> None:
        """Persist one redacted attempt."""
        ...


@dataclass(frozen=True, slots=True)
class EgressTransportResult:
    """Normalized result returned by one bounded HTTP transport attempt."""

    outcome: str
    error_code: str = ""
    message: str = ""
    status_code: int | None = None
    latency_ms: float | None = None
    observed_ip: str | None = None
    retryable: bool = False


class EgressTransportProtocol(Protocol):
    """Transport port used by diagnostics and provider adapters."""

    def request(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        request_id: UUID,
        attempt: int,
    ) -> EgressTransportResult:
        """Issue one allowlisted, bounded idempotent request."""
        ...

    def probe_endpoint(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        request_id: UUID,
        attempt: int,
    ) -> EgressTransportResult:
        """Test a configured endpoint without enabling production traffic."""
        ...

    def request_payload(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        request_id: UUID,
        attempt: int,
        method: str,
        params: Mapping[str, object] | None,
        json_body: Mapping[str, object] | None,
        headers: Mapping[str, str] | None,
        expect_json: bool,
    ) -> tuple[EgressTransportResult, object | None]:
        """Return one bounded provider response at the external JSON boundary."""
        ...

    def request_financial_response(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        request_id: UUID,
        attempt: int,
        method: str,
        params: Mapping[str, object] | None,
        json_body: Mapping[str, object] | None,
        headers: Mapping[str, str] | None,
        request_scope: FinancialRequestScope,
        response_scope: FinancialResponseScope,
    ) -> tuple[EgressTransportResult, FinancialResponseCaptureProtocol | None]:
        """Return one response whose exact bytes were captured before decoding."""
        ...

    def request_provider_response(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        request_id: UUID,
        attempt: int,
        method: str,
        params: Mapping[str, object] | None,
        json_body: Mapping[str, object] | None,
        headers: Mapping[str, str] | None,
    ) -> tuple[EgressTransportResult, ProviderResponseCapture | None]:
        """Return exact JSON body bytes for one non-financial provider response."""
        ...


class ProviderDocumentResponseTransportProtocol(Protocol):
    """Optional raw-document capability for configured governed transports."""

    def request_provider_document_response(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        request_id: UUID,
        attempt: int,
        max_bytes: int,
        allowed_media_types: frozenset[str],
    ) -> tuple[EgressTransportResult, ProviderDocumentResponseCapture | None]:
        """Capture exact identity-encoded bytes from one routed GET request."""
        ...


class FinancialResponseCaptureProtocol(Protocol):
    """Typed transport projection for an exact financial response capture."""

    @property
    def payload(self) -> object:
        """Return the decoded provider payload without allowing mutation."""
        ...

    @property
    def evidence(self) -> FinancialResponseEvidence:
        """Return the immutable transport evidence projection."""
        ...

    @property
    def raw_body(self) -> bytes:
        """Return the exact captured bytes without allowing replacement."""
        ...

    @property
    def physical_request_attempts(self) -> int:
        """Return routed transport attempts used to obtain this response."""
        ...


@dataclass(frozen=True, slots=True)
class FinancialResponseValidationResult:
    """Sanitized provider-specific validation decision for captured bytes."""

    accepted: bool
    retryable: bool = False


class FinancialResponseValidatorProtocol(Protocol):
    """Validate captured bytes before the routed request is accepted."""

    def __call__(self, raw_body: bytes) -> FinancialResponseValidationResult:
        """Return a bounded decision without exposing provider response content."""
        ...


@dataclass(frozen=True, slots=True)
class FinancialResponseCaptureResult:
    """Exact response projection plus the number of routed physical attempts."""

    payload: object
    evidence: FinancialResponseEvidence
    raw_body: bytes
    physical_request_attempts: int


@dataclass(frozen=True, slots=True)
class EgressDiagnosticAttempt:
    """Public projection of a single egress attempt."""

    attempt: int
    egress_id: int | None
    outcome: str
    error_code: str
    message: str
    status_code: int | None
    latency_ms: float | None
    observed_ip: str | None

    def to_dict(self) -> dict[str, object]:
        """Return safe attempt evidence."""

        return {
            "attempt": self.attempt,
            "egress_id": self.egress_id,
            "outcome": self.outcome,
            "error_code": self.error_code,
            "message": self.message,
            "status_code": self.status_code,
            "latency_ms": self.latency_ms,
            "observed_ip": self.observed_ip,
        }


@dataclass(frozen=True, slots=True)
class EgressDiagnosticReport:
    """Public outcome for a bounded route diagnostic."""

    outcome: str
    error_code: str
    message: str
    request_id: str
    route: EgressRouteDecision
    attempts: tuple[EgressDiagnosticAttempt, ...]
    checked_at: str

    def to_dict(self) -> dict[str, object]:
        """Return diagnostic evidence without credentials or raw URLs."""

        return {
            "outcome": self.outcome,
            "error_code": self.error_code,
            "message": self.message,
            "request_id": self.request_id,
            "route": self.route.to_dict(),
            "attempts": [attempt.to_dict() for attempt in self.attempts],
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True, slots=True, repr=False)
class DispatchGrant:
    """Approved action identity from the independent controller, never a grant issuer."""

    purpose: str
    actor_sha256: str
    approval_sha256: str
    binding_sha256: str
    revision: int
    valid_from: datetime
    valid_until: datetime

    def __post_init__(self) -> None:
        """Validate the typed identity before using it in a request commitment."""
        if (
            self.purpose != "issuer_listing_dispatch"
            or any(
                type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest)
                for digest in (self.actor_sha256, self.approval_sha256, self.binding_sha256)
            )
            or type(self.revision) is not int
            or self.revision < 1
            or any(
                type(t) is not datetime or t.utcoffset() != timedelta(0)
                for t in (self.valid_from, self.valid_until)
            )
            or self.valid_from >= self.valid_until
        ):
            raise EgressRoutingError("invalid dispatch authority")


@dataclass(frozen=True, slots=True, repr=False)
class DispatchObservation:
    """One challenge-bound independent read of the actor and current authorization."""

    grant: DispatchGrant
    request_id: UUID
    commitment: str
    challenge: UUID
    observed_at: datetime
    revoked: bool


class DispatchAuthority(Protocol):
    """Trusted, uncached authority port for this operation only."""

    def read_current(
        self, *, request_id: UUID, commitment: str, challenge: UUID, purpose: str
    ) -> DispatchObservation:
        """Authenticate the current actor and reopen the exact live approval on a trusted clock."""
        ...


@dataclass(frozen=True, slots=True)
class CommittedAttempt:
    """Identity returned only after the writer has confirmed its outer commit."""

    request_id: UUID
    row_id: int


@runtime_checkable
class AuditWriteBinding(Protocol):
    """A connection fence supplied by the configured independent audit writer."""

    def assert_current(self) -> None:
        """Reject changed identity or non-independent transaction state without a probe."""
        ...


@runtime_checkable
class ConfirmedAuditWriter(EgressAuditWriterProtocol, Protocol):
    """Independent opt-in capability, never a fallback to ordinary record()."""

    def prepare_confirmed(self) -> AuditWriteBinding:
        """Check and bind the already authenticated writer before starting the transport."""
        ...

    def record_confirmed(
        self,
        *,
        binding: AuditWriteBinding,
        request_id: UUID,
        context: EgressRequestContext,
        result: EgressTransportResult,
    ) -> CommittedAttempt:
        """Persist the sole direct attempt and confirm its database identity."""
        ...


def _diagnostic_attempt(
    result: EgressTransportResult, number: int, egress_id: int | None
) -> EgressDiagnosticAttempt:
    """Project a sanitized transport result into common audit evidence."""
    return EgressDiagnosticAttempt(
        attempt=number,
        egress_id=egress_id,
        outcome=result.outcome,
        error_code=result.error_code,
        message=result.message,
        status_code=result.status_code,
        latency_ms=result.latency_ms,
        observed_ip=result.observed_ip,
    )
