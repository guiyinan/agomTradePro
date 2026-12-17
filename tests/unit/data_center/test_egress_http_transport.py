"""Focused safety tests for the concrete HTTP egress transport."""

from __future__ import annotations

from collections.abc import Iterator
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import requests
from django.test import override_settings
from urllib3.exceptions import ProtocolError, ReadTimeoutError

from apps.config_center.domain.egress import EgressEndpoint
from apps.data_center.application import egress_service
from apps.data_center.application.egress_service import EgressTransportResult
from apps.data_center.domain.egress_routing import (
    EgressRequestContext,
    EgressRouteRule,
    EgressStrategy,
)
from apps.data_center.domain.provider_document_response import ProviderDocumentResponseCapture
from apps.data_center.domain.provider_response import ProviderResponseTransport
from apps.data_center.infrastructure import egress_transport as transport_module
from apps.data_center.infrastructure.egress_target import PublicTargetError
from core.exceptions import DataFetchError


def _context() -> EgressRequestContext:
    """Build a public-looking test target without performing DNS resolution."""

    return EgressRequestContext(
        provider_id=3,
        dataset_key="equity.price.bar",
        target_url="https://data.example.com/history",
        deployment_region="overseas_vps",
    )


@pytest.mark.parametrize(
    ("error_code", "retryable"),
    [
        ("EGRESS_DNS_TIMEOUT", True),
        ("EGRESS_DNS_CONCURRENCY_LIMIT", True),
        ("EGRESS_DNS_ERROR", True),
        ("EGRESS_PRIVATE_TARGET", False),
        ("EGRESS_INVALID_URL", False),
        ("EGRESS_TARGET_NOT_ALLOWED", False),
    ],
)
def test_target_preflight_retries_only_transient_dns_failures(
    monkeypatch: pytest.MonkeyPatch, error_code: str, retryable: bool
) -> None:
    """DNS availability failures use the caller's budget while unsafe targets stay blocked."""

    def reject_target(_url: str) -> None:
        raise PublicTargetError("sanitized test failure", code=error_code)

    session_factory = Mock()
    monkeypatch.setattr(transport_module, "_validate_public_target", reject_target)
    monkeypatch.setattr(transport_module.requests, "Session", session_factory)

    result, payload = _request_payload(transport_module.EgressHttpTransport(), _context())

    assert result.outcome == "blocked"
    assert result.error_code == error_code
    assert result.retryable is retryable
    assert payload is None
    session_factory.assert_not_called()


def _endpoint() -> EgressEndpoint:
    """Build one resolved endpoint with non-production test credentials."""

    return EgressEndpoint(
        id=17,
        name="mainland-test-proxy",
        region="mainland",
        protocol="http",
        host="proxy.example.test",
        port=8080,
        username="proxy-user",
        password="proxy-password",
        enabled=True,
        concurrency_limit=4,
        username_configured=True,
        password_configured=True,
    )


class _Response:
    """Small requests response double with bounded streaming support."""

    def __init__(
        self,
        *,
        status_code: int = 200,
        body: bytes = b'{"ok":true}',
        redirect: bool = False,
        read_raises: bool = False,
        content_length: bool = True,
    ) -> None:
        self.status_code = status_code
        self.body = body
        self.is_redirect = redirect
        self.is_permanent_redirect = False
        self.headers = {"Content-Length": str(len(body))} if content_length else {}
        self.encoding = "utf-8"
        self.read_raises = read_raises
        self.closed = False

    def iter_content(self, *, chunk_size: int) -> Iterator[bytes]:
        """Yield one response body chunk or reject an unexpected body read."""

        del chunk_size
        if self.read_raises:
            raise AssertionError("the transport should not read an HTTP error body")
        yield self.body

    def close(self) -> None:
        """Record response cleanup."""

        self.closed = True


class _RawDocumentStream:
    """Expose the entity stream without Requests' content decoding."""

    def __init__(
        self,
        body: bytes,
        *,
        read_raises: bool = False,
        stream_error: BaseException | None = None,
    ) -> None:
        self.body = body
        self.read_raises = read_raises
        self.stream_error = stream_error
        self.calls = 0

    def stream(self, amt: int, decode_content: bool = False) -> Iterator[bytes]:
        """Yield two exact chunks after asserting decode is disabled."""

        assert amt > 0
        assert decode_content is False
        self.calls += 1
        if self.stream_error is not None:
            raise self.stream_error
        if self.read_raises:
            raise OSError("raw stream failed")
        yield self.body[:7]
        yield self.body[7:]


class _DocumentResponse(_Response):
    """Successful or redirect response with a raw byte entity stream."""

    def __init__(
        self,
        *,
        status_code: int = 200,
        body: bytes = b"<html>document\xff</html>",
        content_type: str = "text/html; charset=utf-8",
        content_encoding: str | None = None,
        redirect: bool = False,
        read_raises: bool = False,
        stream_error: BaseException | None = None,
    ) -> None:
        super().__init__(
            status_code=status_code,
            body=body,
            redirect=redirect,
            content_length=True,
        )
        self.headers["Content-Type"] = content_type
        if content_encoding is not None:
            self.headers["Content-Encoding"] = content_encoding
        self.raw = _RawDocumentStream(body, read_raises=read_raises, stream_error=stream_error)


class _Session:
    """Capture one mocked requests session without opening a socket."""

    def __init__(
        self,
        response: _Response | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.trust_env = True
        self.proxies: dict[str, str] = {}
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.closed = False

    def mount(self, prefix: str, adapter: object) -> None:
        """Record the session-scoped address-pinning adapter."""
        self.adapter_prefix = prefix
        self.adapter = adapter

    def get(self, url: str, **kwargs: object) -> _Response:
        """Return the configured response or raise the configured request error."""

        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        if self.response is None:
            raise AssertionError("test session has no response")
        return self.response

    def close(self) -> None:
        """Record session cleanup."""

        self.closed = True


def _patch_request(
    monkeypatch: pytest.MonkeyPatch,
    session: _Session,
    *,
    endpoint: EgressEndpoint | None = None,
) -> None:
    """Patch network and shared-state gates so one test remains local and bounded."""

    monkeypatch.setattr(
        transport_module,
        "_validate_public_target",
        lambda _url: SimpleNamespace(
            url="https://93.184.216.34/history",
            scheme="https",
            host_header="data.example.com",
            adapter=None,
        ),
    )
    monkeypatch.setattr(transport_module.requests, "Session", lambda: session)
    monkeypatch.setattr(transport_module._shared_state, "circuit_open", lambda _key: False)
    monkeypatch.setattr(transport_module._shared_state, "acquire", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(transport_module._shared_state, "success", lambda _key: None)
    monkeypatch.setattr(transport_module._shared_state, "failure", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(transport_module._shared_state, "release", lambda _key: None)
    if endpoint is not None:
        monkeypatch.setattr(transport_module, "get_egress_endpoint", lambda _id: endpoint)


def _request_payload(
    transport: transport_module.EgressHttpTransport,
    context: EgressRequestContext,
    *,
    egress_id: int | None = None,
) -> tuple[EgressTransportResult, object | None]:
    """Issue one JSON GET through the public payload entry point."""

    return transport.request_payload(
        context,
        egress_id=egress_id,
        request_id=uuid4(),
        attempt=1,
        method="GET",
        params={"symbol": "600000"},
        json_body=None,
        headers={"X-Test": "egress"},
        expect_json=True,
    )


def test_explicit_proxy_ignores_no_proxy_for_https_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The selected proxy remains mandatory even with a NO_PROXY wildcard."""

    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    endpoint = _endpoint()
    response = _Response()
    session = _Session(response=response)
    _patch_request(monkeypatch, session, endpoint=endpoint)

    result, payload = _request_payload(
        transport_module.EgressHttpTransport(max_attempts=1),
        _context(),
        egress_id=endpoint.id,
    )

    expected_proxy = "http://proxy-user:proxy-password@proxy.example.test:8080"
    assert result.outcome == "success"
    assert payload == {"ok": True}
    assert session.trust_env is False
    assert session.proxies == {"http": expected_proxy, "https": expected_proxy}
    assert session.calls[0][0] == "https://93.184.216.34/history"
    assert session.calls[0][1]["headers"]["Host"] == "data.example.com"
    assert session.adapter_prefix == "https://"
    assert session.calls[0][1]["allow_redirects"] is False
    assert session.calls[0][1]["stream"] is True
    assert response.closed is True
    assert session.closed is True


@pytest.mark.parametrize("status_code", [401, 403, 429])
def test_auth_and_rate_statuses_are_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    """Authentication and quota responses stop the route without retry."""

    response = _Response(status_code=status_code, body=b"secret-error", read_raises=True)
    session = _Session(response=response)
    _patch_request(monkeypatch, session)

    result, payload = _request_payload(
        transport_module.EgressHttpTransport(max_attempts=2), _context()
    )

    assert result.outcome == "failed"
    assert result.error_code == f"EGRESS_HTTP_{status_code}"
    assert result.status_code == status_code
    assert result.retryable is False
    assert payload is None
    assert len(session.calls) == 1
    assert response.closed is True


@pytest.mark.parametrize(
    ("status_code", "redirect", "error_code"),
    [(404, False, "EGRESS_HTTP_404"), (302, True, "EGRESS_REDIRECT_BLOCKED")],
)
def test_http_errors_and_redirects_are_failed_without_retry(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    redirect: bool,
    error_code: str,
) -> None:
    """Non-success responses never become successful provider payloads."""

    response = _Response(status_code=status_code, redirect=redirect, read_raises=True)
    session = _Session(response=response)
    _patch_request(monkeypatch, session)

    result, payload = _request_payload(
        transport_module.EgressHttpTransport(max_attempts=2), _context()
    )

    assert result.outcome == "failed"
    assert result.error_code == error_code
    assert result.retryable is False
    assert payload is None
    assert len(session.calls) == 1


@pytest.mark.parametrize(
    ("error", "error_code", "retryable"),
    [
        (requests.exceptions.SSLError("certificate failure"), "EGRESS_TLS_ERROR", False),
        (
            requests.exceptions.ConnectionError("connection refused"),
            "EGRESS_CONNECTION_ERROR",
            True,
        ),
    ],
    ids=["tls", "connection"],
)
def test_transport_error_retry_policy(
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    error_code: str,
    retryable: bool,
) -> None:
    """TLS failures stop while connection failures can use the caller budget."""

    session = _Session(error=error)
    _patch_request(monkeypatch, session)
    failure = Mock()
    monkeypatch.setattr(transport_module._shared_state, "failure", failure)

    result, payload = _request_payload(
        transport_module.EgressHttpTransport(max_attempts=2), _context()
    )

    assert result.outcome == "failed"
    assert result.error_code == error_code
    assert result.retryable is retryable
    assert payload is None
    assert failure.call_count == (1 if retryable else 0)
    assert session.closed is True


def test_document_capture_reuses_pinned_route_and_closes_every_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raw capture preserves exact bytes while using governed proxy safeguards."""

    body = b"%PDF\x00 exact document bytes\xff"
    response = _DocumentResponse(body=body, content_type="application/pdf")
    session = _Session(response=response)
    endpoint = _endpoint()
    _patch_request(monkeypatch, session, endpoint=endpoint)
    request_id = uuid4()

    result, capture = transport_module.EgressHttpTransport(
        max_attempts=1, max_response_bytes=2048
    ).request_provider_document_response(
        _context(),
        egress_id=endpoint.id,
        request_id=request_id,
        attempt=1,
        max_bytes=512,
        allowed_media_types=frozenset({"application/pdf"}),
    )

    assert result.outcome == "success"
    assert isinstance(capture, ProviderDocumentResponseCapture)
    assert capture.body == body
    assert capture.status_code == 200
    assert capture.transport is ProviderResponseTransport.EGRESS
    assert capture.request_id == request_id
    assert capture.egress_id == endpoint.id
    assert capture.attempt == 1
    assert capture.target_url_sha256 == sha256(_context().target_url.encode("utf-8")).hexdigest()
    assert capture.target_host == "data.example.com"
    assert capture.content_type == "application/pdf"
    assert response.raw.calls == 1
    assert response.closed and session.closed
    assert session.trust_env is False
    assert session.proxies["https"].startswith("http://proxy-user:proxy-password@")
    request = session.calls[0][1]
    assert request["allow_redirects"] is False
    assert request["stream"] is True
    assert request["headers"]["Accept-Encoding"] == "identity"
    assert request["headers"]["Host"] == "data.example.com"
    assert session.calls[0][0] == "https://93.184.216.34/history"


@pytest.mark.parametrize(
    ("max_bytes", "allowed_media_types", "error_code"),
    [
        (1025, frozenset({"text/html"}), "EGRESS_DOCUMENT_BODY_LIMIT_INVALID"),
        (512, frozenset({"*/*"}), "EGRESS_DOCUMENT_MEDIA_TYPES_INVALID"),
    ],
)
def test_document_capture_invalid_request_blocks_before_http(
    monkeypatch: pytest.MonkeyPatch,
    max_bytes: int,
    allowed_media_types: frozenset[str],
    error_code: str,
) -> None:
    """Byte caps and concrete MIME types are explicit preflight inputs."""

    session_factory = Mock()
    monkeypatch.setattr(transport_module.requests, "Session", session_factory)

    result, capture = transport_module.EgressHttpTransport(
        max_response_bytes=1024
    ).request_provider_document_response(
        _context(),
        egress_id=None,
        request_id=uuid4(),
        attempt=1,
        max_bytes=max_bytes,
        allowed_media_types=allowed_media_types,
    )

    assert result.outcome == "blocked"
    assert result.error_code == error_code
    assert capture is None
    session_factory.assert_not_called()


def test_document_capture_rejects_redirect_and_encoded_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redirects and compressed entities are never followed or decoded."""

    response = _DocumentResponse(status_code=302, redirect=True, read_raises=True)
    session = _Session(response=response)
    _patch_request(monkeypatch, session)

    result, capture = transport_module.EgressHttpTransport().request_provider_document_response(
        _context(),
        egress_id=None,
        request_id=uuid4(),
        attempt=1,
        max_bytes=512,
        allowed_media_types=frozenset({"text/html"}),
    )

    assert result.error_code == "EGRESS_REDIRECT_BLOCKED"
    assert result.retryable is False
    assert capture is None
    assert session.calls[0][1]["allow_redirects"] is False
    assert response.raw.calls == 0
    assert response.closed and session.closed

    encoded = _DocumentResponse(content_encoding="gzip")
    encoded_session = _Session(response=encoded)
    _patch_request(monkeypatch, encoded_session)
    result, capture = transport_module.EgressHttpTransport().request_provider_document_response(
        _context(),
        egress_id=None,
        request_id=uuid4(),
        attempt=1,
        max_bytes=512,
        allowed_media_types=frozenset({"text/html"}),
    )
    assert result.error_code == "PROVIDER_DOCUMENT_ENCODING_UNSUPPORTED"
    assert capture is None
    assert encoded.raw.calls == 0
    assert encoded.closed and encoded_session.closed


def test_document_capture_public_target_guard_blocks_before_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raw document mode cannot bypass the shared DNS and SSRF preflight."""

    session_factory = Mock()

    def reject_target(_url: str) -> None:
        raise PublicTargetError("blocked test target", code="EGRESS_PRIVATE_TARGET")

    monkeypatch.setattr(transport_module, "_validate_public_target", reject_target)
    monkeypatch.setattr(transport_module.requests, "Session", session_factory)

    result, capture = transport_module.EgressHttpTransport().request_provider_document_response(
        _context(),
        egress_id=None,
        request_id=uuid4(),
        attempt=1,
        max_bytes=512,
        allowed_media_types=frozenset({"text/html"}),
    )

    assert result.outcome == "blocked"
    assert result.error_code == "EGRESS_PRIVATE_TARGET"
    assert capture is None
    session_factory.assert_not_called()


@pytest.mark.parametrize("limit", [1, 2])
@pytest.mark.parametrize("timeout", [True, False])
def test_json_stream_failure_is_audited_without_another_request(
    monkeypatch: pytest.MonkeyPatch, limit: int, timeout: bool
) -> None:
    """Raw stream errors cannot escape the attempt ledger or trigger fallback."""
    context = _context()
    repository = Mock()
    repository.list.return_value = (
        EgressRouteRule(
            rule_id=7,
            provider_id=context.provider_id,
            dataset_key=context.dataset_key,
            domain_pattern="data.example.com",
            deployment_region=context.deployment_region,
            strategy=EgressStrategy.DIRECT_FALLBACK,
            fixed_egress_id=17,
            priority=10,
            enabled=True,
        ),
    )
    error = ReadTimeoutError(None, "/private", "read failed") if timeout else ProtocolError("EOF")
    response = _DocumentResponse(content_type="application/json", stream_error=error)
    session = _Session(response=response)
    monkeypatch.setattr(session, "post", session.get, raising=False)
    audit, release = Mock(), Mock()
    monkeypatch.setattr(egress_service, "_rule_repository", repository)
    monkeypatch.setattr(egress_service, "_audit_writer", audit)
    monkeypatch.setattr(egress_service, "_transport", transport_module.EgressHttpTransport())
    monkeypatch.setattr(transport_module, "get_egress_endpoint", lambda _: _endpoint())
    target = SimpleNamespace(
        url="https://93.184.216.34/history",
        scheme="https",
        host_header="data.example.com",
        adapter=None,
    )
    monkeypatch.setattr(transport_module, "_validate_public_target", lambda _: target)
    monkeypatch.setattr(transport_module.requests, "Session", lambda: session)
    state = transport_module._shared_state
    monkeypatch.setattr(state, "circuit_open", lambda _: False)
    monkeypatch.setattr(state, "shared_state_unavailable", lambda: False)
    monkeypatch.setattr(state, "acquire", lambda *args, **kwargs: True)
    monkeypatch.setattr(state, "release", release)
    with pytest.raises(DataFetchError) as failure:
        egress_service.execute_provider_response_request(
            context, method="POST", json_body={"api_name": "daily"}, max_attempts=limit
        )
    expected = "PROVIDER_RESPONSE_STREAM_TIMEOUT" if timeout else "PROVIDER_RESPONSE_STREAM_ERROR"
    assert failure.value.code == expected and "/private" not in str(failure.value)
    assert len(session.calls) == response.raw.calls == 1
    assert session.calls[0][1]["allow_redirects"] is False and response.closed and session.closed
    release.assert_called_once_with("data_center:egress:concurrency:0")
    audit.record.assert_called_once()
    record = audit.record.call_args.kwargs
    assert record["attempt"] == 1 and record["outcome"] == "failed"
    assert record["error_code"] == expected and record["dataset_key"] == context.dataset_key


def test_document_capture_retries_urllib3_read_error_and_audits_both_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A raw urllib3 stream failure becomes retryable and still closes resources."""

    context = _context()
    rule = EgressRouteRule(
        rule_id=7,
        provider_id=context.provider_id,
        dataset_key=context.dataset_key,
        domain_pattern="data.example.com",
        deployment_region=context.deployment_region,
        strategy=EgressStrategy.DIRECT_FALLBACK,
        fixed_egress_id=17,
        priority=10,
        enabled=True,
    )
    repository = Mock()
    repository.list.return_value = (rule,)
    audit = Mock()
    endpoint = _endpoint()
    first_response = _DocumentResponse(stream_error=ProtocolError("truncated raw stream"))
    second_response = _DocumentResponse()
    first_session = _Session(response=first_response)
    second_session = _Session(response=second_response)
    sessions = [first_session, second_session]
    released_slots: list[str] = []
    failed_circuits: list[str] = []

    monkeypatch.setattr(egress_service, "_rule_repository", repository)
    monkeypatch.setattr(egress_service, "_audit_writer", audit)
    monkeypatch.setattr(egress_service, "_transport", transport_module.EgressHttpTransport())
    monkeypatch.setattr(transport_module, "get_egress_endpoint", lambda _id: endpoint)
    monkeypatch.setattr(
        transport_module,
        "_validate_public_target",
        lambda _url: SimpleNamespace(
            url="https://93.184.216.34/history",
            scheme="https",
            host_header="data.example.com",
            adapter=None,
        ),
    )
    monkeypatch.setattr(transport_module.requests, "Session", lambda: sessions.pop(0))
    monkeypatch.setattr(transport_module._shared_state, "circuit_open", lambda _key: False)
    monkeypatch.setattr(transport_module._shared_state, "shared_state_unavailable", lambda: False)
    monkeypatch.setattr(transport_module._shared_state, "acquire", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(transport_module._shared_state, "success", lambda _key: None)
    monkeypatch.setattr(transport_module._shared_state, "failure", failed_circuits.append)
    monkeypatch.setattr(
        transport_module._shared_state,
        "release",
        lambda key: released_slots.append(key),
    )

    capture = egress_service.execute_provider_document_request(
        context,
        max_bytes=512,
        allowed_media_types=frozenset({"text/html"}),
    )

    assert capture.body == b"<html>document\xff</html>"
    assert [call.kwargs["egress_id"] for call in audit.record.call_args_list] == [None, 17]
    assert [call.kwargs["attempt"] for call in audit.record.call_args_list] == [1, 2]
    assert [call.kwargs["outcome"] for call in audit.record.call_args_list] == [
        "failed",
        "success",
    ]
    assert audit.record.call_args_list[0].kwargs["request_id"] == capture.request_id
    assert audit.record.call_args_list[1].kwargs["request_id"] == capture.request_id
    assert first_response.raw.calls == 1 and first_response.closed and first_session.closed
    assert second_response.raw.calls == 1 and second_response.closed and second_session.closed
    assert failed_circuits == [
        f"data_center:egress:circuit:0:{context.provider_id}:data.example.com"
    ]
    assert released_slots == [
        "data_center:egress:concurrency:0",
        "data_center:egress:concurrency:17",
    ]


def test_oversized_json_body_is_failed_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A streamed response beyond the configured ceiling cannot be accepted."""

    response = _Response(body=b"x" * 1025, content_length=False)
    session = _Session(response=response)
    _patch_request(monkeypatch, session)
    transport = transport_module.EgressHttpTransport(max_attempts=1, max_response_bytes=1024)

    # This direct private call keeps the test focused on the configured body
    # ceiling while the other cases exercise request_payload above.
    result, payload = transport._request_once(
        _context(),
        egress_id=None,
        attempt=1,
        expect_json=True,
        max_response_bytes=1024,
    )

    assert result.outcome == "failed"
    assert result.error_code == "EGRESS_INVALID_PAYLOAD"
    assert result.retryable is False
    assert payload is None


@override_settings(DEBUG=False, REDIS_URL="")
def test_production_redis_unavailable_blocks_before_local_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production mode refuses an independent local concurrency counter."""

    state = transport_module._SharedEgressState()
    monkeypatch.setattr(transport_module, "_shared_state", state)
    monkeypatch.setattr(transport_module, "_validate_public_target", lambda _url: None)
    monkeypatch.setattr(
        transport_module.requests,
        "Session",
        lambda: pytest.fail("HTTP session must not start when Redis is unavailable"),
    )
    monkeypatch.setattr(state, "circuit_open", lambda _key: False)

    result, payload = transport_module.EgressHttpTransport(max_attempts=1)._request_once(
        _context(), egress_id=None, attempt=1, expect_json=True
    )

    assert result.outcome == "blocked"
    assert result.error_code == "EGRESS_SHARED_STATE_UNAVAILABLE"
    assert result.retryable is True
    assert payload is None
    assert state.backend_unavailable() is True
    assert state._local_counts == {}
