"""Application orchestration for regional egress routing and diagnostics."""

from __future__ import annotations

import logging
import re
from _thread import LockType, allocate_lock
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast, runtime_checkable
from uuid import UUID, uuid4

from apps.data_center.application.financial_response_attempt_budget import (
    FinancialResponseAttemptBudget,
)
from apps.data_center.domain.egress_routing import (
    EgressRequestContext,
    EgressRouteDecision,
    EgressRouteRule,
    EgressRoutingError,
    EgressStrategy,
    resolve_egress_route,
    target_hostname,
)
from apps.data_center.domain.financial_response_evidence import (
    FinancialRequestScope,
    FinancialResponseEvidence,
    FinancialResponseScope,
)
from apps.data_center.domain.provider_document_response import (
    ProviderDocumentResponseCapture,
    normalize_document_content_type,
    normalize_document_media_type_allowlist,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
)
from core.exceptions import DataFetchError
from core.integration.config_center_egress import (
    EgressEndpointSummary,
)
from core.integration.config_center_egress import create_egress_endpoint as _config_create_endpoint
from core.integration.config_center_egress import delete_egress_endpoint as _config_delete_endpoint
from core.integration.config_center_egress import (
    get_egress_endpoint_summary as _config_get_endpoint_summary,
)
from core.integration.config_center_egress import list_egress_endpoints as _config_list_endpoints
from core.integration.config_center_egress import update_egress_endpoint as _config_update_endpoint

logger = logging.getLogger(__name__)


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


class FinancialResponseRequestFailed(DataFetchError):
    """Failed routed response with exact attempts, or ``None`` when unobservable."""

    def __init__(self, message: str, *, code: str, observed_attempts: int | None) -> None:
        """Retain request-attempt evidence alongside the normalized fetch error."""

        super().__init__(message, code=code)
        self.observed_attempts = observed_attempts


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


_rule_repository: EgressRuleRepositoryProtocol | None = None
_audit_writer: EgressAuditWriterProtocol | None = None
_transport: EgressTransportProtocol | None = None


def configure_egress_rule_repository(repository: EgressRuleRepositoryProtocol) -> None:
    """Install the Data Center rule repository at application composition time."""

    global _rule_repository
    _rule_repository = repository


def configure_egress_audit_writer(writer: EgressAuditWriterProtocol) -> None:
    """Install the Data Center audit writer at application composition time."""

    global _audit_writer
    _audit_writer = writer


def configure_egress_transport(transport: EgressTransportProtocol) -> None:
    """Install the HTTP transport used by diagnostics and market adapters."""

    global _transport
    _transport = transport


def get_egress_transport() -> EgressTransportProtocol | None:
    """Return the configured transport for infrastructure adapters."""

    return _transport


def _rules() -> EgressRuleRepositoryProtocol:
    """Return the configured rule repository or fail closed."""

    if _rule_repository is None:
        raise RuntimeError("data_center_egress_rule_repository_unconfigured")
    return _rule_repository


def list_endpoints() -> tuple[EgressEndpointSummary, ...]:
    """List Config Center endpoint metadata without resolving credentials."""

    return _config_list_endpoints(include_disabled=True)


def create_endpoint(payload: Mapping[str, object]) -> EgressEndpointSummary:
    """Create one encrypted Config Center endpoint and return its redacted view."""

    return _config_create_endpoint(payload)


def update_endpoint(
    endpoint_id: int, payload: Mapping[str, object]
) -> EgressEndpointSummary | None:
    """Update one endpoint through the Config Center public port."""

    return _config_update_endpoint(endpoint_id, payload)


def delete_endpoint(endpoint_id: int) -> bool:
    """Delete one Config Center endpoint."""

    return _config_delete_endpoint(endpoint_id)


def list_rules() -> tuple[EgressRouteRule, ...]:
    """List all Data Center routing rules."""

    return _rules().list(include_disabled=True)


def create_rule(payload: Mapping[str, object]) -> EgressRouteRule:
    """Validate and persist one route rule."""

    rule = _build_rule(payload, rule_id=None, existing=None)
    _validate_endpoint_reference(rule)
    candidate = _rules().list(include_disabled=True) + (rule,)
    _validate_rule_set(candidate)
    return _rules().create(rule)


def update_rule(rule_id: int, payload: Mapping[str, object]) -> EgressRouteRule | None:
    """Validate and update one rule, clearing stale fixed IDs for direct routes."""

    existing = _rules().get(rule_id)
    if existing is None:
        return None
    rule = _build_rule(payload, rule_id=rule_id, existing=existing)
    _validate_endpoint_reference(rule)
    candidate = tuple(item for item in _rules().list(include_disabled=True) if item.id != rule_id)
    _validate_rule_set(candidate + (rule,))
    return _rules().update(rule_id, rule)


def preview_route(context: EgressRequestContext) -> EgressRouteDecision:
    """Explain route selection without issuing a network request."""

    return resolve_egress_route(_rules().list(include_disabled=True), context)


def execute_provider_request(
    context: EgressRequestContext,
    *,
    method: str = "GET",
    params: Mapping[str, object] | None = None,
    json_body: Mapping[str, object] | None = None,
    headers: Mapping[str, str] | None = None,
    max_attempts: int = 2,
) -> object | None:
    """Execute one provider read with a shared candidate budget and audit trail."""
    if (
        isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or not 1 <= max_attempts <= 2
    ):
        raise EgressRoutingError("max_attempts must be one or two")
    if method not in {"GET", "POST"}:
        raise EgressRoutingError("unsupported provider read method")
    transport = _transport
    if transport is None:
        raise DataFetchError("出网传输尚未配置。", code="EGRESS_TRANSPORT_UNAVAILABLE")
    route = preview_route(context)
    request_id = uuid4()
    last = EgressTransportResult(
        outcome="blocked", error_code="EGRESS_NO_CANDIDATE", message="没有可用出口。"
    )
    for attempt_number, egress_id in enumerate(route.candidates[:max_attempts], start=1):
        result, payload = transport.request_payload(
            context,
            egress_id=egress_id,
            request_id=request_id,
            attempt=attempt_number,
            method=method,
            params=params,
            json_body=json_body,
            headers=headers,
            expect_json=True,
        )
        _record_attempt(
            context, route, request_id, _diagnostic_attempt(result, attempt_number, egress_id)
        )
        if result.outcome == "success":
            return payload
        last = result
        if not result.retryable:
            break
    raise DataFetchError(
        last.message or "出网请求失败。", code=last.error_code or "EGRESS_TRANSPORT_FAILED"
    )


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


def _dispatch_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, repr=False)
class BoundProviderDispatch:
    """One charged attempt. Only the trusted controller can consume its durable intent."""

    request_id: UUID
    context: EgressRequestContext
    method: str
    body: bytes | None
    earliest: datetime
    cutoff: datetime
    consume: Callable[[], None]
    grant: DispatchGrant
    authority: DispatchAuthority
    commitment: str
    audit_ref: str | None = field(init=False, default=None, compare=False)
    started_at: datetime | None = field(init=False, default=None)
    _last_sample: datetime | None = field(init=False, default=None, compare=False, repr=False)
    _writer: ConfirmedAuditWriter | None = field(
        init=False, default=None, compare=False, repr=False
    )
    _binding: AuditWriteBinding | None = field(init=False, default=None, compare=False, repr=False)
    _once: LockType = field(default_factory=allocate_lock, init=False, compare=False)

    def pin_writer(self, writer: ConfirmedAuditWriter) -> AuditWriteBinding:
        """Bind one known writable session before the transport may resolve any host."""
        if self._writer is not None:
            raise DataFetchError("Reused dispatch", code="EGRESS_AUDIT_UNCONFIRMED")
        binding = writer.prepare_confirmed()
        if (
            not isinstance(binding, AuditWriteBinding)
            or not callable(binding.assert_current)
            or _audit_writer is not writer
        ):
            raise DataFetchError("Unbound audit writer", code="EGRESS_AUDIT_UNCONFIRMED")
        object.__setattr__(self, "_writer", writer)
        object.__setattr__(self, "_binding", binding)
        return binding

    def check_writer(self) -> None:
        """Check the pinned writer after the live authority read and before final sampling."""
        if self._writer is None or self._writer is not _audit_writer or self._binding is None:
            raise DataFetchError("Audit writer changed", code="EGRESS_AUDIT_UNCONFIRMED")
        self._binding.assert_current()

    def check_window(self) -> datetime:
        """Reject clock regression across this attempt without substituting a previous sample."""
        now = _dispatch_now()
        if type(now) is not datetime or now.utcoffset() != timedelta(0):
            raise EgressRoutingError("untrusted dispatch clock")
        if not self.earliest <= now < self.cutoff:
            raise EgressRoutingError("outside approved dispatch window")
        if self._last_sample is not None and now < self._last_sample:
            raise EgressRoutingError("dispatch clock regressed")
        object.__setattr__(self, "_last_sample", now)
        return now

    def revalidate(self, *, after: datetime | None = None, handoff: bool = False) -> datetime:
        """Bracket a new authoritative observation and reject drift or expiry during the read."""
        grant = self.grant
        challenge = uuid4()
        before = self.check_window()
        if (
            after is not None and before < after
        ) or not grant.valid_from <= before < grant.valid_until:
            raise EgressRoutingError("outside live grant")
        obs = self.authority.read_current(
            request_id=self.request_id,
            commitment=self.commitment,
            challenge=challenge,
            purpose=grant.purpose,
        )
        if handoff:
            self.check_writer()
        end = self.check_window()
        if (
            type(obs) is not DispatchObservation
            or type(obs.grant) is not DispatchGrant
            or obs.grant != grant
            or obs.revoked is not False
            or type(obs.request_id) is not UUID
            or obs.request_id != self.request_id
            or type(obs.challenge) is not UUID
            or obs.challenge != challenge
            or type(obs.commitment) is not str
            or obs.commitment != self.commitment
            or type(obs.observed_at) is not datetime
            or obs.observed_at.utcoffset() != timedelta(0)
            or not before <= obs.observed_at <= end < grant.valid_until
        ):
            raise EgressRoutingError("unconfirmed live dispatch authority")
        return end

    def acknowledge(self, ack: CommittedAttempt) -> None:
        """Require the same physical identity and one real committed row."""
        if (
            type(ack) is not CommittedAttempt
            or type(ack.request_id) is not UUID
            or ack.request_id != self.request_id
            or type(ack.row_id) is not int
            or ack.row_id <= 0
            or self.audit_ref is not None
        ):
            raise DataFetchError("Invalid audit acknowledgement", code="EGRESS_AUDIT_UNCONFIRMED")
        object.__setattr__(self, "audit_ref", str(ack.row_id))

    def begin(self, request_id: UUID, method: str, url: str, body: bytes | None) -> None:
        """Consume once at the pinned adapter, immediately before HTTP handoff."""
        if (
            request_id != self.request_id
            or method != self.method
            or url != self.context.target_url
            or type(body) is not type(self.body)
            or body != self.body
            or not self._once.acquire(False)
        ):
            raise EgressRoutingError("prepared request changed or repeated")
        self.consume()
        now = self.revalidate(handoff=True)
        object.__setattr__(self, "started_at", now)


@runtime_checkable
class BoundProviderTransport(Protocol):
    """Opt-in capability. Never fall back to a transport that discards the UUID."""

    def request_bound_response(
        self, context: EgressRequestContext, *, request_id: UUID, dispatch: BoundProviderDispatch
    ) -> tuple[EgressTransportResult, ProviderResponseCapture | None]:
        """Use the pinned direct path once, retaining the identity through HTTP handoff."""
        ...


def execute_provider_response_request(
    context: EgressRequestContext,
    *,
    method: str = "GET",
    params: Mapping[str, object] | None = None,
    json_body: Mapping[str, object] | None = None,
    headers: Mapping[str, str] | None = None,
    max_attempts: int = 2,
    dispatch: BoundProviderDispatch | None = None,
) -> ProviderResponseCapture:
    """Capture one exact non-financial provider response through governed egress."""

    if (
        isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or not 1 <= max_attempts <= 2
    ):
        raise EgressRoutingError("max_attempts must be one or two")
    if method not in {"GET", "POST"}:
        raise EgressRoutingError("unsupported provider read method")
    transport = _transport
    if transport is None:
        raise DataFetchError("出网传输尚未配置。", code="EGRESS_TRANSPORT_UNAVAILABLE")
    route = preview_route(context)
    if dispatch is not None:
        writer = _audit_writer
        if (
            type(dispatch) is not BoundProviderDispatch
            or type(dispatch.request_id) is not UUID
            or not dispatch.request_id.int
            or dispatch.context != context
            or max_attempts != 1
            or method != dispatch.method
            or any(value is not None for value in (params, json_body, headers))
            or (method == "GET") != (dispatch.body is None)
            or route.strategy is not EgressStrategy.DIRECT
            or route.rule_id is not None
            or route.candidates != (None,)
            or route.reason != "no_matching_rule"
            or route.matched_domain is not None
            or type(dispatch.grant) is not DispatchGrant
            or not callable(getattr(dispatch.authority, "read_current", None))
            or not isinstance(writer, ConfirmedAuditWriter)
            or not callable(writer.prepare_confirmed)
            or not callable(writer.record_confirmed)
            or not isinstance(transport, BoundProviderTransport)
        ):
            raise EgressRoutingError("unbound provider request")
        binding = dispatch.pin_writer(writer)
        dispatch.check_window()
        request_id = dispatch.request_id
        result, capture = transport.request_bound_response(
            context, request_id=request_id, dispatch=dispatch
        )
        try:
            if _audit_writer is not writer:
                raise DataFetchError("Audit writer changed", code="EGRESS_AUDIT_UNCONFIRMED")
            dispatch.acknowledge(
                writer.record_confirmed(
                    binding=binding, request_id=request_id, context=context, result=result
                )
            )
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise DataFetchError("Unconfirmed audit", code="EGRESS_AUDIT_UNCONFIRMED") from exc
        if (
            result.outcome != "success"
            or result.error_code
            or result.status_code != 200
            or dispatch.started_at is None
            or type(capture) is not ProviderResponseCapture
            or capture.status_code != 200
            or not dispatch.started_at <= capture.response_completed_at <= dispatch.cutoff
        ):
            raise DataFetchError(
                "Bound capture incomplete", code=result.error_code or "EGRESS_BOUND_CAPTURE_FAILED"
            )
        dispatch.revalidate(after=capture.response_completed_at)
        dispatch.check_writer()
        return capture
    request_id = uuid4()
    last = EgressTransportResult(
        outcome="blocked",
        error_code="EGRESS_NO_CANDIDATE",
        message="没有可用出口。",
    )
    for attempt_number, egress_id in enumerate(route.candidates[:max_attempts], start=1):
        result, capture = transport.request_provider_response(
            context,
            egress_id=egress_id,
            request_id=request_id,
            attempt=attempt_number,
            method=method,
            params=params,
            json_body=json_body,
            headers=headers,
        )
        _record_attempt(
            context, route, request_id, _diagnostic_attempt(result, attempt_number, egress_id)
        )
        if result.outcome == "success" and isinstance(capture, ProviderResponseCapture):
            return capture
        last = result
        if not result.retryable:
            break
    raise DataFetchError(
        last.message or "出网原始响应捕获失败。",
        code=last.error_code or "EGRESS_PROVIDER_RESPONSE_CAPTURE_FAILED",
    )


def execute_provider_document_request(
    context: EgressRequestContext,
    *,
    max_bytes: int,
    allowed_media_types: frozenset[str],
    max_attempts: int = 2,
) -> ProviderDocumentResponseCapture:
    """Capture one exact non-JSON document through the configured egress route."""

    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise EgressRoutingError("max_bytes must be positive", code="EGRESS_INVALID_BODY_LIMIT")
    if (
        isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or not 1 <= max_attempts <= 2
    ):
        raise EgressRoutingError("max_attempts must be one or two")
    try:
        accepted_media_types = normalize_document_media_type_allowlist(allowed_media_types)
    except ValueError as exc:
        raise EgressRoutingError(
            "an explicit concrete document MIME allowlist is required",
            code="EGRESS_INVALID_DOCUMENT_MEDIA_TYPES",
        ) from exc
    transport = _transport
    if transport is None:
        raise DataFetchError("出网传输尚未配置。", code="EGRESS_TRANSPORT_UNAVAILABLE")
    document_request = getattr(transport, "request_provider_document_response", None)
    if not callable(document_request):
        raise DataFetchError(
            "出网传输不支持原始文档捕获。",
            code="EGRESS_DOCUMENT_TRANSPORT_UNAVAILABLE",
        )
    document_transport = cast(ProviderDocumentResponseTransportProtocol, transport)
    route = preview_route(context)
    request_id = uuid4()
    last = EgressTransportResult(
        outcome="blocked",
        error_code="EGRESS_NO_CANDIDATE",
        message="没有可用出口。",
    )
    expected_host = target_hostname(context.target_url)
    for attempt_number, egress_id in enumerate(route.candidates[:max_attempts], start=1):
        result, capture = document_transport.request_provider_document_response(
            context,
            egress_id=egress_id,
            request_id=request_id,
            attempt=attempt_number,
            max_bytes=max_bytes,
            allowed_media_types=accepted_media_types,
        )
        if not isinstance(result, EgressTransportResult):
            raise DataFetchError(
                "出网传输未返回可核验的文档请求结果。",
                code="EGRESS_DOCUMENT_TRANSPORT_INVALID",
            )
        valid_capture = False
        if result.outcome == "success" and isinstance(capture, ProviderDocumentResponseCapture):
            try:
                media_type = normalize_document_content_type(capture.content_type)
            except ValueError:
                media_type = ""
            valid_capture = (
                capture.is_bound_to(
                    request_id=request_id,
                    attempt=attempt_number,
                    egress_id=egress_id,
                    target_url=context.target_url,
                    target_host=expected_host,
                )
                and capture.body_size_bytes <= max_bytes
                and capture.status_code == result.status_code
                and capture.transport is ProviderResponseTransport.EGRESS
                and media_type in accepted_media_types
            )
        if valid_capture and isinstance(capture, ProviderDocumentResponseCapture):
            _record_attempt(
                context, route, request_id, _diagnostic_attempt(result, attempt_number, egress_id)
            )
            return capture
        if result.outcome == "success":
            result = EgressTransportResult(
                outcome="failed",
                error_code="EGRESS_DOCUMENT_CAPTURE_BINDING_FAILED",
                message="出网返回的文档响应未绑定到本次请求。",
                status_code=result.status_code,
                latency_ms=result.latency_ms,
                retryable=False,
            )
        _record_attempt(
            context, route, request_id, _diagnostic_attempt(result, attempt_number, egress_id)
        )
        last = result
        if not result.retryable:
            break
    raise DataFetchError(
        last.message or "出网文档响应捕获失败。",
        code=last.error_code or "EGRESS_PROVIDER_DOCUMENT_CAPTURE_FAILED",
    )


def execute_financial_response_request(
    context: EgressRequestContext,
    *,
    request_id: UUID,
    method: str,
    params: Mapping[str, object] | None,
    json_body: Mapping[str, object] | None,
    headers: Mapping[str, str] | None,
    request_scope: FinancialRequestScope,
    response_scope: FinancialResponseScope,
    max_attempts: int = 2,
    attempt_budget: FinancialResponseAttemptBudget | None = None,
    validator: FinancialResponseValidatorProtocol | None = None,
) -> FinancialResponseCaptureProtocol:
    """Run one allowlisted financial request and retain its raw-body capture.

    Financial callers must use an explicit persisted route.  The transport
    captures and validates the exact response bytes before returning a parsed
    payload; this application port never falls back to a direct HTTP client or
    invents row-level announcement and availability metadata.
    """

    if not isinstance(request_id, UUID):
        raise EgressRoutingError("financial request_id must be a UUID")
    if not isinstance(request_scope, FinancialRequestScope) or not isinstance(
        response_scope, FinancialResponseScope
    ):
        raise EgressRoutingError("financial response scopes must be typed")
    if (
        isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or not 1 <= max_attempts <= 2
    ):
        raise EgressRoutingError("max_attempts must be one or two")
    if method not in {"GET", "POST"}:
        raise EgressRoutingError("unsupported provider read method")
    transport = _transport
    if transport is None:
        raise FinancialResponseRequestFailed(
            "出网传输尚未配置。",
            code="EGRESS_TRANSPORT_UNAVAILABLE",
            observed_attempts=0,
        )
    route = preview_route(context)
    if route.rule_id is None:
        raise FinancialResponseRequestFailed(
            "金融请求没有已登记出网规则。",
            code="EGRESS_FINANCIAL_ROUTE_REQUIRED",
            observed_attempts=0,
        )
    last = EgressTransportResult(
        outcome="blocked",
        error_code="EGRESS_FINANCIAL_RESPONSE_CAPTURE_FAILED",
        message="金融响应证据捕获失败。",
    )
    attempts_observed = 0
    active_attempt_budget = attempt_budget or FinancialResponseAttemptBudget(max_attempts)
    candidates = _financial_attempt_candidates(route, max_attempts=max_attempts)
    for attempt_number, egress_id in enumerate(candidates, start=1):
        if not active_attempt_budget.reserve():
            raise FinancialResponseRequestFailed(
                "金融请求已达到物理发送次数上限。",
                code=(
                    "EGRESS_FINANCIAL_DISPATCH_STOPPED"
                    if active_attempt_budget.stopped
                    else "FINANCIAL_PROVIDER_REQUEST_HARD_LIMIT_EXCEEDED"
                ),
                observed_attempts=attempts_observed,
            )
        try:
            result, captured = transport.request_financial_response(
                context,
                egress_id=egress_id,
                request_id=request_id,
                attempt=attempt_number,
                method=method,
                params=params,
                json_body=json_body,
                headers=headers,
                request_scope=request_scope,
                response_scope=response_scope,
            )
        except (ConnectionError, OSError, RuntimeError, TimeoutError, TypeError, ValueError) as exc:
            raise FinancialResponseRequestFailed(
                "金融响应传输未返回可核验的请求次数。",
                code="EGRESS_FINANCIAL_RESPONSE_ATTEMPT_COUNT_UNKNOWN",
                observed_attempts=None,
            ) from exc
        attempts_observed = attempt_number
        if result.outcome == "success" and captured is not None:
            validation = (
                validator(captured.raw_body)
                if validator is not None
                else FinancialResponseValidationResult(accepted=True)
            )
            if not isinstance(validation, FinancialResponseValidationResult):
                validation = FinancialResponseValidationResult(accepted=False)
            if not validation.accepted:
                result = EgressTransportResult(
                    outcome="failed",
                    error_code="EGRESS_FINANCIAL_RESPONSE_VALIDATION_FAILED",
                    message="金融响应内容校验失败。",
                    status_code=result.status_code,
                    latency_ms=result.latency_ms,
                    retryable=validation.retryable,
                )
            else:
                _record_attempt(
                    context,
                    route,
                    request_id,
                    _diagnostic_attempt(result, attempt_number, egress_id),
                )
                return FinancialResponseCaptureResult(
                    payload=captured.payload,
                    evidence=captured.evidence,
                    raw_body=captured.raw_body,
                    physical_request_attempts=attempts_observed,
                )
        _record_attempt(
            context,
            route,
            request_id,
            _diagnostic_attempt(result, attempt_number, egress_id),
        )
        last = result
        if not result.retryable:
            break
    raise FinancialResponseRequestFailed(
        last.message or "金融响应证据捕获失败。",
        code=last.error_code or "EGRESS_FINANCIAL_RESPONSE_CAPTURE_FAILED",
        observed_attempts=attempts_observed,
    )


def _financial_attempt_candidates(
    route: EgressRouteDecision,
    *,
    max_attempts: int,
) -> tuple[int | None, ...]:
    """Return bounded candidates, repeating a persisted single route for retry."""

    candidates = route.candidates[:max_attempts]
    if len(candidates) == 1 and max_attempts == 2:
        return (candidates[0], candidates[0])
    return candidates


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


def diagnose_route(context: EgressRequestContext) -> EgressDiagnosticReport:
    """Run bounded attempts only when a persisted rule explicitly allows the target."""

    route = preview_route(context)
    request_id = uuid4()
    checked_at = datetime.now(UTC).isoformat()
    if route.rule_id is None:
        return EgressDiagnosticReport(
            outcome="blocked",
            error_code="EGRESS_DIAGNOSTIC_RULE_REQUIRED",
            message="目标没有匹配的已登记出网规则。",
            request_id=str(request_id),
            route=route,
            attempts=(),
            checked_at=checked_at,
        )
    transport = _transport
    if transport is None:
        return EgressDiagnosticReport(
            outcome="blocked",
            error_code="EGRESS_TRANSPORT_UNAVAILABLE",
            message="出网传输尚未配置。",
            request_id=str(request_id),
            route=route,
            attempts=(),
            checked_at=checked_at,
        )
    return _execute_route(context, route, request_id=request_id, checked_at=checked_at)


def _execute_route(
    context: EgressRequestContext,
    route: EgressRouteDecision,
    *,
    request_id: UUID | None = None,
    checked_at: str | None = None,
) -> EgressDiagnosticReport:
    """Execute an already-authorized route and record bounded attempts."""

    resolved_request_id = request_id or uuid4()
    resolved_checked_at = checked_at or datetime.now(UTC).isoformat()
    transport = _transport
    if transport is None:
        return EgressDiagnosticReport(
            outcome="blocked",
            error_code="EGRESS_TRANSPORT_UNAVAILABLE",
            message="出网传输尚未配置。",
            request_id=str(resolved_request_id),
            route=route,
            attempts=(),
            checked_at=resolved_checked_at,
        )
    attempts: list[EgressDiagnosticAttempt] = []
    request_method = (
        transport.probe_endpoint if route.reason == "endpoint_test" else transport.request
    )
    for attempt_number, egress_id in enumerate(route.candidates, start=1):
        result = request_method(
            context,
            egress_id=egress_id,
            request_id=resolved_request_id,
            attempt=attempt_number,
        )
        attempt = EgressDiagnosticAttempt(
            attempt=attempt_number,
            egress_id=egress_id,
            outcome=result.outcome,
            error_code=result.error_code,
            message=result.message,
            status_code=result.status_code,
            latency_ms=result.latency_ms,
            observed_ip=result.observed_ip,
        )
        attempts.append(attempt)
        _record_attempt(context, route, resolved_request_id, attempt)
        if result.outcome == "success" or not result.retryable:
            return EgressDiagnosticReport(
                outcome=result.outcome,
                error_code=result.error_code,
                message=result.message,
                request_id=str(resolved_request_id),
                route=route,
                attempts=tuple(attempts),
                checked_at=resolved_checked_at,
            )
    final = attempts[-1]
    return EgressDiagnosticReport(
        outcome=final.outcome,
        error_code=final.error_code or "EGRESS_TRANSPORT_FAILED",
        message=final.message or "出网请求失败。",
        request_id=str(resolved_request_id),
        route=route,
        attempts=tuple(attempts),
        checked_at=resolved_checked_at,
    )


def test_endpoint(
    endpoint_id: int, *, context: EgressRequestContext | None = None
) -> EgressDiagnosticReport:
    """Probe a configured endpoint using one target from its persisted allowlist."""

    endpoint = _config_get_endpoint_summary(endpoint_id)
    rules = _rules().list(include_disabled=True)
    selected = next(
        (
            rule
            for rule in rules
            if rule.fixed_egress_id == endpoint_id
            and context is not None
            and resolve_egress_route((replace(rule, enabled=True),), context).rule_id
            == rule.rule_id
        ),
        None,
    )
    if endpoint is None:
        return _blocked_report(
            "EGRESS_ENDPOINT_UNAVAILABLE",
            "出口不存在。",
        )
    if context is None:
        return _blocked_report(
            "EGRESS_TEST_TARGET_REQUIRED", "请填写数据源、数据集、执行区域和具体目标地址。"
        )
    if selected is None:
        return _blocked_report(
            "EGRESS_TEST_NO_ALLOWLISTED_TARGET",
            "该出口没有关联的已登记目标。",
        )
    route = EgressRouteDecision(
        rule_id=selected.rule_id,
        strategy=EgressStrategy.FIXED,
        candidates=(endpoint_id,),
        reason="endpoint_test",
        matched_domain=target_hostname(context.target_url),
    )
    return _execute_route(context, route)


def _blocked_report(
    error_code: str,
    message: str,
    *,
    route: EgressRouteDecision | None = None,
) -> EgressDiagnosticReport:
    """Build a redacted blocked diagnostic report."""

    return EgressDiagnosticReport(
        outcome="blocked",
        error_code=error_code,
        message=message,
        request_id=str(uuid4()),
        route=route
        or EgressRouteDecision(
            rule_id=None,
            strategy=EgressStrategy.DIRECT,
            candidates=(None,),
            reason="blocked",
        ),
        attempts=(),
        checked_at=datetime.now(UTC).isoformat(),
    )


def _record_attempt(
    context: EgressRequestContext,
    route: EgressRouteDecision,
    request_id: UUID,
    attempt: EgressDiagnosticAttempt,
) -> None:
    """Write best-effort audit evidence without changing the data outcome."""

    if _audit_writer is None:
        return
    try:
        _audit_writer.record(
            request_id=request_id,
            provider_id=context.provider_id,
            dataset_key=context.dataset_key,
            target_host=target_hostname(context.target_url),
            deployment_region=context.deployment_region,
            rule_id=route.rule_id,
            egress_id=attempt.egress_id,
            attempt=attempt.attempt,
            outcome=attempt.outcome,
            error_code=attempt.error_code,
            latency_ms=attempt.latency_ms,
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning("Failed to write egress audit evidence: %s", type(exc).__name__)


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


def _validate_endpoint_reference(rule: EgressRouteRule) -> None:
    """Require a configured, enabled endpoint for fixed strategies."""

    if rule.fixed_egress_id is None:
        return
    endpoint = _config_get_endpoint_summary(rule.fixed_egress_id)
    if endpoint is None:
        raise EgressRoutingError(
            "egress endpoint does not exist",
            code="EGRESS_ENDPOINT_NOT_FOUND",
        )
    if rule.enabled and not endpoint.enabled:
        raise EgressRoutingError(
            "egress endpoint is disabled",
            code="EGRESS_ENDPOINT_DISABLED",
        )


def _validate_rule_set(rules: tuple[EgressRouteRule, ...]) -> None:
    """Validate rule overlap through the domain policy."""

    from apps.data_center.domain.egress_routing import validate_rule_set

    validate_rule_set(rules)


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


__all__ = [
    "EgressDiagnosticAttempt",
    "EgressDiagnosticReport",
    "EgressRuleRepositoryProtocol",
    "EgressTransportProtocol",
    "EgressTransportResult",
    "configure_egress_audit_writer",
    "configure_egress_rule_repository",
    "configure_egress_transport",
    "create_endpoint",
    "create_rule",
    "delete_endpoint",
    "diagnose_route",
    "execute_financial_response_request",
    "execute_provider_document_request",
    "execute_provider_request",
    "FinancialResponseAttemptBudget",
    "FinancialResponseCaptureProtocol",
    "FinancialResponseRequestFailed",
    "FinancialResponseValidationResult",
    "FinancialResponseValidatorProtocol",
    "ProviderDocumentResponseTransportProtocol",
    "get_egress_transport",
    "list_endpoints",
    "list_rules",
    "preview_route",
    "test_endpoint",
    "update_endpoint",
    "update_rule",
]
