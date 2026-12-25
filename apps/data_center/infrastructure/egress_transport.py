"""Bounded HTTP transport with Config Center egress and shared runtime guards."""

from __future__ import annotations

import json
import logging
import threading as threading
import time
from collections.abc import Mapping
from datetime import date
from typing import Any, cast
from urllib.parse import quote, urlsplit
from uuid import UUID

import pandas as pd  # type: ignore[import-untyped]
import requests
from django.conf import settings as settings
from django.core.cache import cache as cache

from apps.data_center.application.calendar_dispatch import CalendarHandoff
from apps.data_center.application.egress_service import (
    BoundProviderDispatch,
    EgressTransportResult,
    preview_route,
)
from apps.data_center.domain.egress_routing import (
    EgressRequestContext,
    EgressRoutingError,
    target_hostname,
)
from apps.data_center.domain.financial_response_evidence import (
    FinancialRequestScope,
    FinancialResponseBodyScope,
    FinancialResponseScope,
)
from apps.data_center.domain.provider_document_response import (
    ProviderDocumentResponseCapture,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
)
from apps.data_center.infrastructure.egress_target import (
    DEFAULT_DNS_TIMEOUT_SECONDS,
    MAX_DNS_TIMEOUT_SECONDS,
    PinnedAddressAdapter,
)
from apps.data_center.infrastructure.egress_target import (
    prepare_public_target as _validate_public_target,
)
from apps.data_center.infrastructure.egress_transport_payload import (
    _decode_eastmoney_payload as _decode_eastmoney_payload,
)
from apps.data_center.infrastructure.egress_transport_state import (
    _RequestBackendState as _RequestBackendState,
)
from apps.data_center.infrastructure.egress_transport_state import (
    _SharedEgressState as _SharedEgressState,
)
from apps.data_center.infrastructure.financial_response_capture import (
    CapturedFinancialResponse,
    FinancialResponseCaptureError,
    RawFinancialResponseProtocol,
    capture_financial_response,
    decode_json_bytes,
)
from apps.data_center.infrastructure.provider_document_response_capture import (
    ProviderDocumentResponseHttpProtocol,
    capture_provider_document_response_result,
    execute_provider_document_http_request,
)
from apps.data_center.infrastructure.provider_response_capture import (
    ProviderResponseCaptureError,
    ProviderResponseHttpProtocol,
    capture_provider_response_body,
)
from core.integration.config_center_egress import (
    EgressEndpoint,
    get_egress_endpoint,
)

logger = logging.getLogger(__name__)

_EASTMONEY_HISTORY_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
MODEL_MARKET_DATASET_KEY = "equity.price.bar"
_EASTMONEY_HEADERS = {
    "Accept": "application/json,text/plain,*/*",
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 " "Chrome/125.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
}
_EASTMONEY_BASE_PARAMS = {
    "fields1": "f1,f2,f3,f4,f5,f6",
    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f116",
    "ut": "7eea3edcaed734bea9cbfc24409ed989",
}


_shared_state = _SharedEgressState()


class EgressHttpTransport:
    """Perform safe HTTP GETs through direct or configured endpoint routes."""

    def __init__(
        self,
        *,
        connect_timeout: float = 8.0,
        read_timeout: float = 20.0,
        max_attempts: int = 2,
        max_response_bytes: int = 4 * 1024 * 1024,
    ) -> None:
        if connect_timeout <= 0 or read_timeout <= 0:
            raise ValueError("egress timeouts must be positive")
        if isinstance(max_attempts, bool) or not 1 <= max_attempts <= 2:
            raise ValueError("egress max_attempts must be between 1 and 2")
        if (
            isinstance(max_response_bytes, bool)
            or not 1024 <= max_response_bytes <= 64 * 1024 * 1024
        ):
            raise ValueError("egress max_response_bytes is out of range")
        self._timeout = (connect_timeout, read_timeout)
        self._max_attempts = max_attempts
        self._max_response_bytes = max_response_bytes

    def request(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        request_id: UUID,
        attempt: int,
    ) -> EgressTransportResult:
        """Issue one safe diagnostic request without following redirects."""

        del request_id
        return self._request_once(
            context,
            egress_id=egress_id,
            attempt=attempt,
            expect_json=False,
            max_response_bytes=self._max_response_bytes,
        )[0]

    def probe_endpoint(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        request_id: UUID,
        attempt: int,
    ) -> EgressTransportResult:
        """Probe one configured endpoint even while its production switch is off."""

        del request_id
        return self._request_once(
            context,
            egress_id=egress_id,
            attempt=attempt,
            allow_disabled_endpoint=True,
            expect_json=False,
            max_response_bytes=self._max_response_bytes,
        )[0]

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
        """Issue one provider request for the application retry budget."""

        del request_id
        return self._request_once(
            context,
            egress_id=egress_id,
            attempt=attempt,
            method=method,
            params=params,
            json_body=json_body,
            headers=headers,
            expect_json=expect_json,
            max_response_bytes=self._max_response_bytes,
        )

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
    ) -> tuple[EgressTransportResult, CapturedFinancialResponse[object] | None]:
        """Capture one routed financial JSON response without changing providers.

        The request and response scopes are caller declarations for a later
        provider parser.  This method records no row identity, announcement
        time, availability time, or persisted fact evidence.
        Identity encoding is requested by default; encoded responses fail closed.
        """

        del request_id
        if not isinstance(request_scope, FinancialRequestScope) or not isinstance(
            response_scope, FinancialResponseScope
        ):
            return _financial_scope_error_result()
        if request_scope.dataset_key != context.dataset_key:
            return _financial_scope_error_result()
        financial_headers = dict(headers or {})
        if not any(key.lower() == "accept-encoding" for key in financial_headers):
            financial_headers["Accept-Encoding"] = "identity"
        result, payload = self._request_once(
            context,
            egress_id=egress_id,
            attempt=attempt,
            method=method,
            params=params,
            json_body=json_body,
            headers=financial_headers,
            expect_json=True,
            max_response_bytes=self._max_response_bytes,
            financial_request_scope=request_scope,
            financial_response_scope=response_scope,
        )
        return result, cast(CapturedFinancialResponse[object] | None, payload)

    def request_bound_response(
        self, context: EgressRequestContext, *, request_id: UUID, dispatch: BoundProviderDispatch
    ) -> tuple[EgressTransportResult, ProviderResponseCapture | None]:
        """Keep the charged UUID and exact body on the governed one-attempt path."""
        if dispatch.context != context or dispatch.request_id != request_id:
            raise EgressRoutingError("bound request changed")
        payload: object = json.loads(dispatch.body) if dispatch.body is not None else None
        if payload is not None and not isinstance(payload, dict):
            raise EgressRoutingError("expected JSON object")
        result, captured = self._request_once(
            context,
            egress_id=None,
            attempt=1,
            method=dispatch.method,
            json_body=payload,
            headers={"Accept-Encoding": "identity"},
            max_response_bytes=self._max_response_bytes,
            capture_provider_response=True,
            bound=(request_id, dispatch),
        )
        return result, captured if isinstance(captured, ProviderResponseCapture) else None

    def request_calendar_response(
        self,
        context: EgressRequestContext,
        *,
        request_id: UUID,
        handoff: CalendarHandoff,
        json_body: Mapping[str, object],
        headers: Mapping[str, str] | None,
    ) -> tuple[EgressTransportResult, ProviderResponseCapture | None]:
        """Keep the original trade_cal UUID through resolution and HTTP preparation."""
        if (
            type(handoff) is not CalendarHandoff
            or handoff.request_id != request_id
            or handoff.context != context
        ):
            raise EgressRoutingError("calendar request changed")
        result, captured = self._request_once(
            context,
            egress_id=None,
            attempt=1,
            method="POST",
            json_body=json_body,
            headers={**(headers or {}), "Accept-Encoding": "identity"},
            max_response_bytes=self._max_response_bytes,
            capture_provider_response=True,
            calendar=(request_id, handoff),
        )
        return result, captured if isinstance(captured, ProviderResponseCapture) else None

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
        """Capture one exact non-financial response on an identity-coded route."""

        del request_id
        capture_headers = dict(headers or {})
        accept_encoding = next(
            (
                value
                for key, value in capture_headers.items()
                if key.casefold() == "accept-encoding"
            ),
            None,
        )
        if accept_encoding is not None and accept_encoding.strip().casefold() != "identity":
            return (
                EgressTransportResult(
                    outcome="blocked",
                    error_code="EGRESS_PROVIDER_RESPONSE_ENCODING_UNSUPPORTED",
                    message="原始响应捕获只接受 identity 编码。",
                    retryable=False,
                ),
                None,
            )
        capture_headers["Accept-Encoding"] = "identity"
        result, payload = self._request_once(
            context,
            egress_id=egress_id,
            attempt=attempt,
            method=method,
            params=params,
            json_body=json_body,
            headers=capture_headers,
            expect_json=True,
            max_response_bytes=self._max_response_bytes,
            capture_provider_response=True,
        )
        if isinstance(payload, ProviderResponseCapture):
            return result, payload
        return result, None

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
        """Capture one exact non-JSON document on the existing safe route."""

        return execute_provider_document_http_request(
            self,
            context,
            egress_id=egress_id,
            request_id=request_id,
            attempt=attempt,
            max_bytes=max_bytes,
            allowed_media_types=allowed_media_types,
        )

    def should_route_history(self, *, provider_id: int, deployment_region: str) -> bool:
        """Return whether an explicit rule owns EastMoney history transport."""

        context = EgressRequestContext(
            provider_id=provider_id,
            dataset_key=MODEL_MARKET_DATASET_KEY,
            target_url=_EASTMONEY_HISTORY_URL,
            deployment_region=deployment_region,
        )
        return preview_route(context).rule_id is not None

    def fetch_eastmoney_history(
        self,
        *,
        provider_id: int,
        deployment_region: str,
        symbol: str,
        start_date: date,
        end_date: date,
        adjust: str,
    ) -> pd.DataFrame:
        """Fetch and decode one EastMoney daily-history response through the route."""

        context = EgressRequestContext(
            provider_id=provider_id,
            dataset_key=MODEL_MARKET_DATASET_KEY,
            target_url=_EASTMONEY_HISTORY_URL,
            deployment_region=deployment_region,
        )
        market_code = 1 if symbol.startswith("6") else 0
        params = {
            **_EASTMONEY_BASE_PARAMS,
            "klt": "101",
            "fqt": {"": "0", "qfq": "1", "hfq": "2"}.get(adjust, "0"),
            "secid": f"{market_code}.{symbol}",
            "beg": start_date.strftime("%Y%m%d"),
            "end": end_date.strftime("%Y%m%d"),
        }
        from apps.data_center.application.egress_service import execute_provider_request

        payload = execute_provider_request(
            context,
            method="GET",
            params=params,
            headers=_EASTMONEY_HEADERS,
            max_attempts=self._max_attempts,
        )
        try:
            return _decode_eastmoney_payload(payload, symbol)
        except (KeyError, TypeError, ValueError) as exc:
            return _raise_transport_result(
                EgressTransportResult(
                    outcome="failed",
                    error_code="EGRESS_INVALID_PAYLOAD",
                    message="上游返回的数据格式无效。",
                    retryable=False,
                ),
                cause=exc,
            )

    def _request_once(
        self,
        context: EgressRequestContext,
        *,
        egress_id: int | None,
        attempt: int,
        method: str = "GET",
        params: Mapping[str, object] | None = None,
        json_body: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
        expect_json: bool = True,
        max_response_bytes: int = 4 * 1024 * 1024,
        allow_disabled_endpoint: bool = False,
        financial_request_scope: FinancialRequestScope | None = None,
        financial_response_scope: FinancialResponseScope | None = None,
        capture_provider_response: bool = False,
        bound: tuple[UUID, BoundProviderDispatch] | None = None,
        calendar: tuple[UUID, CalendarHandoff] | None = None,
        document_capture_request_id: UUID | None = None,
        document_capture_allowed_media_types: frozenset[str] | None = None,
    ) -> tuple[EgressTransportResult, object | None]:
        """Perform one request after target, circuit, and concurrency checks."""

        if calendar is not None and (
            bound is not None
            or method != "POST"
            or params is not None
            or not capture_provider_response
            or attempt != 1
            or egress_id is not None
        ):
            raise EgressRoutingError("invalid calendar transport")

        normalized_method = str(method or "").strip().upper()
        if normalized_method not in {"GET", "POST"}:
            return (
                EgressTransportResult(
                    outcome="blocked",
                    error_code="EGRESS_METHOD_NOT_ALLOWED",
                    message="出网请求方法未被允许。",
                    retryable=False,
                ),
                None,
            )
        if (financial_request_scope is None) != (financial_response_scope is None):
            return _financial_scope_error_result()
        capture_provider_document = document_capture_request_id is not None or (
            document_capture_allowed_media_types is not None
        )
        if capture_provider_document and (
            document_capture_request_id is None
            or document_capture_allowed_media_types is None
            or expect_json
        ):
            return _document_capture_error_result("EGRESS_DOCUMENT_CAPTURE_INVALID")
        if capture_provider_response and capture_provider_document:
            return _document_capture_error_result("EGRESS_RESPONSE_CAPTURE_MODE_CONFLICT")
        if (capture_provider_response or capture_provider_document) and (
            financial_request_scope is not None
        ):
            return (
                EgressTransportResult(
                    outcome="blocked",
                    error_code="EGRESS_RESPONSE_CAPTURE_MODE_CONFLICT",
                    message="响应捕获模式冲突。",
                    retryable=False,
                ),
                None,
            )
        try:
            connect_timeout = self._timeout[0]
            if (
                financial_request_scope is not None
                and attempt == 2
                and connect_timeout > DEFAULT_DNS_TIMEOUT_SECONDS
            ):
                target = _validate_public_target(
                    context.target_url,
                    dns_timeout_seconds=min(connect_timeout, MAX_DNS_TIMEOUT_SECONDS),
                )
            else:
                target = _validate_public_target(context.target_url)
        except EgressRoutingError as exc:
            retryable = exc.code in {
                "EGRESS_DNS_TIMEOUT",
                "EGRESS_DNS_CONCURRENCY_LIMIT",
                "EGRESS_DNS_ERROR",
            }
            return (
                EgressTransportResult(
                    outcome="blocked",
                    error_code=exc.code,
                    message="目标地址解析暂时不可用。" if retryable else "目标地址未通过安全校验。",
                    retryable=retryable,
                ),
                None,
            )
        endpoint: EgressEndpoint | None = None
        if egress_id is not None:
            endpoint = get_egress_endpoint(egress_id)
            if endpoint is None or (not endpoint.enabled and not allow_disabled_endpoint):
                return (
                    EgressTransportResult(
                        outcome="blocked",
                        error_code="EGRESS_ENDPOINT_UNAVAILABLE",
                        message="出口不存在或已停用。",
                        retryable=False,
                    ),
                    None,
                )
        state_key = (
            "data_center:egress:circuit:"
            f"{egress_id or 0}:{context.provider_id}:{target_hostname(context.target_url)}"
        )
        if _shared_state.circuit_open(state_key):
            return (
                EgressTransportResult(
                    outcome="blocked",
                    error_code="EGRESS_CIRCUIT_OPEN",
                    message="出口暂时熔断，请稍后再试。",
                    retryable=True,
                ),
                None,
            )
        if _shared_state.shared_state_unavailable():
            return (
                EgressTransportResult(
                    outcome="blocked",
                    error_code="EGRESS_SHARED_STATE_UNAVAILABLE",
                    message="共享出网状态不可用，已阻止请求。",
                    retryable=True,
                ),
                None,
            )
        limit = endpoint.concurrency_limit if endpoint is not None else 8
        slot_key = f"data_center:egress:concurrency:{egress_id or 0}"
        if not _shared_state.acquire(slot_key, limit):
            error_code = (
                "EGRESS_SHARED_STATE_UNAVAILABLE"
                if _shared_state.backend_unavailable()
                else "EGRESS_CONCURRENCY_LIMIT"
            )
            message = (
                "共享出网限流状态不可用，已阻止请求。"
                if error_code == "EGRESS_SHARED_STATE_UNAVAILABLE"
                else "出口当前并发已达上限。"
            )
            return (
                EgressTransportResult(
                    outcome="blocked",
                    error_code=error_code,
                    message=message,
                    retryable=True,
                ),
                None,
            )
        started = time.monotonic()
        session = requests.Session()
        session.trust_env = False
        if bound is not None or calendar is not None:
            session.adapters.clear()
        session.mount(f"{target.scheme}://", target.adapter)
        if endpoint is not None:
            proxy_url = _proxy_url(endpoint)
            session.proxies.update({"http": proxy_url, "https": proxy_url})
        response: requests.Response | None = None
        try:
            request_headers = dict(_EASTMONEY_HEADERS)
            request_headers.update(dict(headers or {}))
            request_headers["Host"] = target.host_header
            if calendar is not None:
                calendar_id, handoff = calendar
                if (
                    target.scheme != "https"
                    or target.port != 443
                    or type(target.adapter) is not PinnedAddressAdapter
                    or target.host_header != target.hostname
                    or target.adapter.before_send is not None
                    or target.adapter.max_retries.total != 0
                ):
                    raise EgressRoutingError("invalid calendar endpoint")
                request_headers.pop("Referer", None)
                logical = urlsplit(context.target_url)
                pinned = urlsplit(target.url)
                if (
                    logical.hostname != target.hostname
                    or logical.scheme != target.scheme
                    or logical.path != pinned.path
                    or logical.query
                    or logical.fragment
                    or (logical.port or 443) != target.port
                ):
                    raise EgressRoutingError("calendar destination mismatch")
                expected = pinned._replace(path=pinned.path or "/").geturl()

                def verify_calendar(request: requests.PreparedRequest) -> None:
                    body = request.body
                    if (
                        request.url != expected
                        or request.method != "POST"
                        or type(body) is not bytes
                        or request.headers.get("Host") != target.hostname
                        or request.headers.get("Accept-Encoding") != "identity"
                        or request.headers.get("Content-Length") != str(len(body))
                        or request.headers.get("Content-Type") != "application/json"
                        or {key.lower() for key in request.headers}
                        - {
                            "accept",
                            "user-agent",
                            "accept-encoding",
                            "connection",
                            "host",
                            "content-length",
                            "content-type",
                            "x-api-key",
                        }
                    ):
                        raise EgressRoutingError("invalid calendar HTTP envelope")
                    envelope = (request.method, request.url, tuple(request.headers.items()))
                    handoff.verify(
                        calendar_id,
                        "POST",
                        context.target_url,
                        body,
                        request.headers.get("X-API-Key"),
                    )
                    if request.body is not body or envelope != (
                        request.method,
                        request.url,
                        tuple(request.headers.items()),
                    ):
                        raise EgressRoutingError("calendar request changed during authorization")

                target.adapter.before_send = verify_calendar
            if bound is not None:
                uid, dispatch = bound
                if (
                    not capture_provider_response
                    or attempt != 1
                    or egress_id is not None
                    or target.scheme != "https"
                    or target.port != 443
                    or type(target.adapter) is not PinnedAddressAdapter
                    or target.host_header != target.hostname
                    or target.adapter.max_retries.total != 0
                ):
                    raise EgressRoutingError("invalid bound transport")
                request_headers.pop("Referer", None)

                def verify_prepared(request: requests.PreparedRequest) -> None:
                    if (
                        not isinstance(request.url, str)
                        or request.url != target.url
                        or request.method is None
                        or request.headers.get("Host") != target.hostname
                        or request.headers.get("Accept-Encoding") != "identity"
                        or {key.lower() for key in request.headers}
                        - {
                            "accept",
                            "user-agent",
                            "accept-encoding",
                            "connection",
                            "host",
                            "content-length",
                            "content-type",
                        }
                        or (request.body is not None and type(request.body) is not bytes)
                        or request.headers.get("Content-Length")
                        != (str(len(request.body)) if request.body is not None else None)
                        or request.headers.get("Content-Type")
                        != ("application/json" if request.body is not None else None)
                    ):
                        raise EgressRoutingError("invalid bound HTTP envelope")
                    logical = urlsplit(request.url)._replace(netloc=target.hostname).geturl()
                    dispatch.begin(
                        uid,
                        request.method,
                        logical,
                        request.body if isinstance(request.body, bytes) else None,
                    )

                target.adapter.before_send = verify_prepared
            request_params = cast(Any, dict(params or {}))
            if normalized_method == "POST":
                response = session.post(
                    target.url,
                    params=request_params,
                    json=dict(json_body or {}),
                    headers=request_headers,
                    timeout=self._timeout,
                    allow_redirects=False,
                    stream=True,
                )
            else:
                response = session.get(
                    target.url,
                    params=request_params,
                    headers=request_headers,
                    timeout=self._timeout,
                    allow_redirects=False,
                    stream=True,
                )
            elapsed_ms = round((time.monotonic() - started) * 1000, 3)
            if bool(getattr(response, "is_redirect", False)) or bool(
                getattr(response, "is_permanent_redirect", False)
            ):
                return (
                    EgressTransportResult(
                        outcome="failed",
                        error_code="EGRESS_REDIRECT_BLOCKED",
                        message="目标重定向未被允许。",
                        status_code=response.status_code,
                        latency_ms=elapsed_ms,
                        retryable=False,
                    ),
                    None,
                )
            if response.status_code in {401, 403, 429}:
                return (
                    EgressTransportResult(
                        outcome="failed",
                        error_code=f"EGRESS_HTTP_{response.status_code}",
                        message="上游拒绝了请求。",
                        status_code=response.status_code,
                        latency_ms=elapsed_ms,
                        retryable=False,
                    ),
                    None,
                )
            if not 200 <= response.status_code < 300:
                return (
                    EgressTransportResult(
                        outcome="failed",
                        error_code=f"EGRESS_HTTP_{response.status_code}",
                        message="上游服务返回错误。",
                        status_code=response.status_code,
                        latency_ms=elapsed_ms,
                        retryable=False,
                    ),
                    None,
                )
            if financial_request_scope is not None and financial_response_scope is not None:
                try:
                    captured = capture_financial_response(
                        cast(RawFinancialResponseProtocol, response),
                        request_scope=financial_request_scope,
                        response_scope=financial_response_scope,
                        body_scope=FinancialResponseBodyScope.BATCH,
                        decode=decode_json_bytes,
                        max_bytes=max_response_bytes,
                    )
                except FinancialResponseCaptureError as exc:
                    return _financial_capture_error_result(
                        started,
                        status_code=response.status_code,
                        retryable=exc.code
                        in {
                            "FINANCIAL_RESPONSE_DECODE_FAILED",
                            "FINANCIAL_RESPONSE_READ_FAILED",
                            "FINANCIAL_RESPONSE_TRUNCATED",
                        },
                    )
                except (AttributeError, TypeError, ValueError):
                    return _financial_capture_error_result(
                        started,
                        status_code=response.status_code,
                        retryable=False,
                    )
                _shared_state.success(state_key)
                return (
                    EgressTransportResult(
                        outcome="success",
                        status_code=response.status_code,
                        latency_ms=round((time.monotonic() - started) * 1000, 3),
                        retryable=False,
                    ),
                    captured,
                )
            if capture_provider_response:
                try:
                    captured_provider = capture_provider_response_body(
                        cast(ProviderResponseHttpProtocol, response),
                        transport=ProviderResponseTransport.EGRESS,
                        max_bytes=max_response_bytes,
                    )
                except ProviderResponseCaptureError as exc:
                    retryable = exc.code in {
                        "PROVIDER_RESPONSE_BODY_READ_FAILED",
                        "PROVIDER_RESPONSE_BODY_TRUNCATED",
                    }
                    return (
                        EgressTransportResult(
                            outcome="failed",
                            error_code=exc.code,
                            message="Provider 原始响应捕获失败。",
                            status_code=response.status_code,
                            latency_ms=round((time.monotonic() - started) * 1000, 3),
                            retryable=retryable,
                        ),
                        None,
                    )
                _shared_state.success(state_key)
                return (
                    EgressTransportResult(
                        outcome="success",
                        status_code=response.status_code,
                        latency_ms=round((time.monotonic() - started) * 1000, 3),
                        retryable=False,
                    ),
                    captured_provider,
                )
            if capture_provider_document:
                document_result = capture_provider_document_response_result(
                    cast(ProviderDocumentResponseHttpProtocol, response),
                    request_id=cast(UUID, document_capture_request_id),
                    attempt=attempt,
                    egress_id=egress_id,
                    target_url=context.target_url,
                    max_bytes=max_response_bytes,
                    allowed_media_types=cast(frozenset[str], document_capture_allowed_media_types),
                    started=started,
                )
                if document_result[0].outcome == "success":
                    _shared_state.success(state_key)
                elif document_result[0].retryable:
                    _shared_state.failure(state_key)
                return document_result
            payload = (
                _read_bounded_json(response, max_bytes=max_response_bytes) if expect_json else None
            )
            _shared_state.success(state_key)
            return (
                EgressTransportResult(
                    outcome="success",
                    status_code=response.status_code,
                    latency_ms=elapsed_ms,
                    retryable=False,
                ),
                payload,
            )
        except requests.exceptions.SSLError as exc:
            return _request_error_result(
                "EGRESS_TLS_ERROR", "目标 TLS 校验失败。", started, retryable=False, cause=exc
            )
        except requests.exceptions.Timeout as exc:
            _shared_state.failure(state_key)
            return _request_error_result(
                "EGRESS_TIMEOUT", "出网请求超时。", started, retryable=True, cause=exc
            )
        except requests.exceptions.ConnectionError as exc:
            _shared_state.failure(state_key)
            return _request_error_result(
                "EGRESS_CONNECTION_ERROR", "出网连接失败。", started, retryable=True, cause=exc
            )
        except requests.exceptions.RequestException as exc:
            return _request_error_result(
                "EGRESS_REQUEST_ERROR", "出网请求失败。", started, retryable=False, cause=exc
            )
        except (ValueError, TypeError) as exc:
            return _request_error_result(
                "EGRESS_INVALID_PAYLOAD",
                "上游返回的数据格式无效。",
                started,
                retryable=False,
                cause=exc,
            )
        finally:
            if response is not None:
                response.close()
            session.close()
            _shared_state.release(slot_key)


def _read_bounded_json(response: requests.Response, *, max_bytes: int) -> object:
    """Decode a response body after enforcing a strict byte ceiling."""

    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise ValueError("response_body_too_large")
        except ValueError as exc:
            if str(exc) == "response_body_too_large":
                raise
            # An invalid length header is not trusted; the streamed body is
            # still bounded below.

    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(chunk_size=16 * 1024):
        if not chunk:
            continue
        data = bytes(chunk)
        total += len(data)
        if total > max_bytes:
            raise ValueError("response_body_too_large")
        chunks.append(data)
    try:
        text = b"".join(chunks).decode(response.encoding or "utf-8")
        return json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("response_body_is_not_json") from exc


def _raise_transport_result(
    result: EgressTransportResult, *, cause: BaseException | None = None
) -> pd.DataFrame:
    """Raise a sanitized provider error for the model adapter."""

    from core.exceptions import DataFetchError

    error = DataFetchError(result.message, code=result.error_code)
    if cause is not None:
        raise error from cause
    raise error


def _request_error_result(
    error_code: str,
    message: str,
    started: float,
    *,
    retryable: bool,
    cause: BaseException,
) -> tuple[EgressTransportResult, object | None]:
    """Create a sanitized transport error without including URLs or credentials."""

    del cause
    return (
        EgressTransportResult(
            outcome="failed",
            error_code=error_code,
            message=message,
            latency_ms=round((time.monotonic() - started) * 1000, 3),
            retryable=retryable,
        ),
        None,
    )


def _financial_scope_error_result() -> (
    tuple[EgressTransportResult, CapturedFinancialResponse[object] | None]
):
    """Reject an invalid or cross-dataset caller declaration before HTTP."""

    return (
        EgressTransportResult(
            outcome="blocked",
            error_code="EGRESS_FINANCIAL_SCOPE_INVALID",
            message="金融响应范围未通过安全校验。",
            retryable=False,
        ),
        None,
    )


def _document_capture_error_result(
    error_code: str,
) -> tuple[EgressTransportResult, ProviderDocumentResponseCapture | None]:
    """Reject a raw-document request before network I/O with no fallback."""

    return (
        EgressTransportResult(
            outcome="blocked",
            error_code=error_code,
            message="原始文档请求未通过安全校验。",
            retryable=False,
        ),
        None,
    )


def _financial_capture_error_result(
    started: float,
    *,
    status_code: int | None,
    retryable: bool,
) -> tuple[EgressTransportResult, CapturedFinancialResponse[object] | None]:
    """Project every capture failure to one stable, redacted egress result."""

    return (
        EgressTransportResult(
            outcome="failed",
            error_code="EGRESS_FINANCIAL_RESPONSE_CAPTURE_FAILED",
            message="金融响应证据捕获失败。",
            status_code=status_code,
            latency_ms=round((time.monotonic() - started) * 1000, 3),
            retryable=retryable,
        ),
        None,
    )


def _proxy_url(endpoint: EgressEndpoint) -> str:
    """Build a proxy URL while keeping credentials out of logs and responses."""

    host = endpoint.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    auth = ""
    if endpoint.username or endpoint.password:
        auth = f"{quote(endpoint.username, safe='')}:{quote(endpoint.password, safe='')}@"
    return f"{endpoint.protocol}://{auth}{host}:{endpoint.port}"


__all__ = ["EgressHttpTransport", "MODEL_MARKET_DATASET_KEY"]
