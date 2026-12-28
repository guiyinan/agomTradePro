"""Join the original close task's authenticated HTTP replies to its witnessed calendar slots."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from ipaddress import ip_address
from threading import Lock
from typing import NamedTuple, Protocol, cast
from urllib.parse import urlsplit
from uuid import UUID

from asgiref.typing import (
    ASGI3Application,
    ASGIReceiveCallable,
    ASGISendCallable,
    HTTPScope,
    Scope,
)
from django.apps import apps
from django.conf import settings
from django.core.asgi import get_asgi_application
from django.http.request import split_domain_port

from apps.data_center.application.calendar_dispatch import (
    CalendarBinding,
    CalendarPendingReadback,
    calendar_delivery_digest,
)
from apps.data_center.application.calendar_publication_operations import (
    CapturedExchangeCalendarSnapshot,
)
from apps.data_center.calendar_readback_composition import settle_calendar_close
from apps.data_center.infrastructure.calendar_close_controller import (
    CalendarCloseController,
    CalendarRound,
    CalendarWorkerInstance,
    validated_capture_url,
)
from apps.data_center.infrastructure.calendar_close_delivery import (
    CalendarCapturePost,
    CalendarDelivery,
    capture_body,
)
from apps.data_center.infrastructure.calendar_close_journal import CalendarJournal, unavailable
from apps.data_center.infrastructure.calendar_egress_readback import CalendarReadbackCursor
from apps.data_center.interface.calendar_publication_presenters import present_calendar_capture
from core.exceptions import DataFetchError

_WORKER_SETTINGS = "core.settings.calendar_capture"
_worker_lock = Lock()


class CalendarDeliveryReader(Protocol):
    """Existing original-task evidence, independent of the two controller journals."""

    def reopen(self, generation: UUID, intent_sha256: str) -> tuple[CalendarDelivery, ...]:
        """Authenticate and reopen all original replies for this slot, never the pending row."""
        ...


def _matches(
    delivery: CalendarDelivery, record: CalendarPendingReadback, scope: CalendarRound, now: datetime
) -> bool:
    if (
        type(delivery) is not CalendarDelivery
        or type(delivery.generation) is not UUID
        or delivery.generation != scope.generation
        or type(delivery.capture_url) is not str
        or delivery.capture_url != scope.capture_url
        or type(delivery.capture_protocol) is not str
        or delivery.capture_protocol != scope.capture_protocol
        or type(delivery.intent_sha256) is not str
        or delivery.intent_sha256 != record.key.binding.intent_sha256
        or type(delivery.receipt_sha256) is not str
        or delivery.receipt_sha256 != calendar_delivery_digest(record)
        or type(delivery.received_at) is not datetime
        or delivery.received_at.utcoffset() != timedelta(0)
        or not record.recorded_at <= delivery.received_at <= now
    ):
        return False
    expected = CapturedExchangeCalendarSnapshot(
        record.snapshot, record.completed_at, record.recorded_at, None
    )
    return delivery.matches_body(
        {"outcome": "success", "success": True, "data": present_calendar_capture(expected)},
    )


class CalendarCloseHandoff:
    """Bind the dedicated worker and the original task to the same independently held replies.

    The worker receives only the controller and an archive reader. The original task owns
    authenticated transport, retention and the independent reader. No request is sent here.
    """

    def __init__(
        self,
        scope: CalendarRound,
        store: CalendarJournal,
        independent: CalendarJournal,
        *,
        clock: Callable[[], datetime],
        reopen_guard: Callable[[], CalendarRound],
        originals: CalendarDeliveryReader,
        capture_url: str,
        retain_once: Callable[[CalendarDelivery], None] | None = None,
        worker: CalendarWorkerInstance | None = None,
    ) -> None:
        """Pin the approved endpoint and use the existing two-store dispatch controller."""
        if (worker is None) == (retain_once is None):
            raise unavailable()
        self._url = validated_capture_url(capture_url)
        if self._url != scope.capture_url:
            raise unavailable()
        self._originals = originals
        self._retain_once = retain_once
        self._controller = CalendarCloseController(
            scope,
            store,
            independent,
            clock=clock,
            reopen_guard=reopen_guard,
            confirm_delivery=self._confirm_delivery,
            confirm_no_reply=self._confirm_no_reply,
            worker=worker,
        )

    @property
    def controller(self) -> CalendarCloseController:
        """Return the controller constructed with this handoff's original reply checks."""
        return self._controller

    def _confirm_no_reply(self, binding: CalendarBinding) -> bool:
        replies = self._originals.reopen(self.controller.scope.generation, binding.intent_sha256)
        return type(replies) is tuple and not replies

    def _confirm_delivery(self, record: CalendarPendingReadback) -> bool:
        scope = self.controller.scope
        replies = self._originals.reopen(scope.generation, record.key.binding.intent_sha256)
        return (
            type(replies) is tuple
            and len(replies) == 1
            and _matches(replies[0], record, scope, self.controller.clock())
        )

    def capture_post(self, intent_sha256: str) -> CalendarCapturePost:
        """Build the original task's next POST. Only the worker may claim the request."""
        if self._retain_once is None or self._url != self.controller.scope.capture_url:
            raise unavailable()
        binding = self.controller.next_task_binding(intent_sha256)
        return {
            "url": self._url,
            "headers": {"X-Calendar-Intent": binding.intent_sha256},
            "json": capture_body(binding),
            "allow_redirects": False,
        }

    def accept_response(
        self,
        response: object,
        *,
        open_reader: Callable[[], AbstractContextManager[CalendarReadbackCursor]],
    ) -> str | None:
        """Consume the original POST response once. Only the second returns a settled head."""
        if self._retain_once is None:
            raise unavailable()
        controller = self.controller
        reply = CalendarDelivery.from_response(
            response, scope=controller.scope, capture_url=self._url, clock=controller.clock
        )
        intent = reply.intent_sha256
        generation = controller.scope.generation
        record = controller.pending_delivery(intent)
        binding = record.key.binding
        if not _matches(
            reply, record, controller.scope, controller.clock()
        ) or not self._confirm_no_reply(binding):
            raise unavailable()
        self._retain_once(reply)
        if controller.pending_delivery(intent) != record or self._originals.reopen(
            generation, intent
        ) != (reply,):
            raise unavailable()
        if binding.exchange == "SSE":
            return None
        pin = controller.reopen()
        with open_reader() as cursor:
            head = settle_calendar_close(cursor=cursor, pin=pin, controller=controller)
            return head
        # A reader context that suppresses a failed settlement cannot turn it into SSE success.
        raise unavailable()


class _Worker(NamedTuple):
    pid: int
    handoff: CalendarCloseHandoff
    controller: CalendarCloseController
    originals: CalendarDeliveryReader
    url: str


_worker: _Worker | None = None


def bind_calendar_capture_worker(handoff: CalendarCloseHandoff) -> None:
    """Bind once in the final dedicated process, after Django setup and before serving."""
    global _worker
    with _worker_lock:
        if (
            _worker is not None
            or not apps.ready
            or getattr(settings, "SETTINGS_MODULE", None) != _WORKER_SETTINGS
            or "core.asgi" in sys.modules
            or "core.wsgi" in sys.modules
            or getattr(settings, "CALENDAR_CAPTURE_CONTROLLER", False) is not None
            or type(handoff) is not CalendarCloseHandoff
            or handoff._retain_once is not None
            or type(handoff.controller) is not CalendarCloseController
            or handoff._url != handoff.controller.scope.capture_url
            or not callable(getattr(handoff._originals, "reopen", None))
        ):
            raise unavailable()
        handoff.controller.require_worker()
        _worker = _Worker(
            os.getpid(), handoff, handoff.controller, handoff._originals, handoff._url
        )
        settings.CALENDAR_CAPTURE_CONTROLLER = handoff.controller


def calendar_worker_controller() -> CalendarCloseController | None:
    """Reject an inherited, replaced or unbound controller before touching the writer."""
    worker = _worker
    dedicated = getattr(settings, "SETTINGS_MODULE", None) == _WORKER_SETTINGS
    if not dedicated and worker is None and not hasattr(settings, "CALENDAR_CAPTURE_CONTROLLER"):
        return None
    if (
        not dedicated
        or worker is None
        or worker.pid != os.getpid()
        or worker.handoff.controller is not worker.controller
        or worker.handoff._retain_once is not None
        or worker.handoff._originals is not worker.originals
        or worker.handoff._url != worker.url
        or worker.controller.scope.capture_url != worker.url
        or getattr(settings, "CALENDAR_CAPTURE_CONTROLLER", None) is not worker.controller
    ):
        raise DataFetchError("Calendar controller unavailable", code="CALENDAR_DISPATCH_UNVERIFIED")
    worker.controller.require_worker()
    return worker.controller


def _capture_route(scope: HTTPScope, host: bytes, path: str, gateway_ip: str | None) -> bool:
    if (
        scope.get("method") != "POST"
        or scope.get("path") != path
        or scope.get("raw_path") != path.encode("ascii")
        or scope.get("root_path", "") != ""
        or scope.get("query_string") != b""
        or settings.USE_X_FORWARDED_HOST
        or settings.FORCE_SCRIPT_NAME
    ):
        return False
    # Inspect raw headers before Django joins duplicates or maps hyphens to underscores.
    selected: dict[bytes, bytes] = {}
    for raw, value in scope["headers"]:
        name = raw.lower()
        if b"_" in name:
            return False
        if name in (
            b"host",
            b"x-forwarded-host",
            b"x-forwarded-proto",
            b"x-calendar-intent",
            b"content-type",
        ):
            if name in selected:
                return False
            selected[name] = value
    if (
        selected.get(b"host") != host
        or selected.get(b"x-forwarded-host", host) != host
        or selected.get(b"content-type") != b"application/json"
    ):
        return False
    scheme = scope.get("scheme")
    proto = selected.get(b"x-forwarded-proto")
    if gateway_ip is None:
        return scheme == "https" and proto is None and b"x-forwarded-host" not in selected
    # The ASGI server must preserve the actual TCP peer, never rewrite it from headers.
    peer = scope.get("client")
    return (
        peer is not None
        and peer[0] == gateway_ip
        and scheme in ("http", "https")
        and proto == b"https"
        and settings.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")
    )


async def _deny_capture(send: ASGISendCallable, *, unavailable_worker: bool) -> None:
    body = (
        b'{"error":"Calendar controller unavailable","code":"CALENDAR_DISPATCH_UNVERIFIED"}'
        if unavailable_worker
        else b'{"error":"Not found"}'
    )
    await send(
        {
            "type": "http.response.start",
            "status": 503 if unavailable_worker else 404,
            "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")],
            "trailers": False,
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


def build_calendar_capture_application(
    handoff: CalendarCloseHandoff, *, gateway_ip: str | None = None
) -> ASGI3Application:
    """Bind once after Django setup in the final process and serve only the pinned POST."""
    if type(handoff) is not CalendarCloseHandoff:
        raise unavailable()
    if gateway_ip is not None:
        try:
            address = ip_address(gateway_ip)
        except ValueError as exc:
            raise unavailable() from exc
        if str(address) != gateway_ip or address.is_unspecified or address.is_multicast:
            raise unavailable()
    endpoint = urlsplit(validated_capture_url(handoff._url))
    domain, port = split_domain_port(endpoint.netloc)
    if (
        not domain
        or domain not in settings.ALLOWED_HOSTS
        or not endpoint.netloc.isascii()
        or (port and (len(port) > 5 or not 1 <= int(port) <= 65535))
    ):
        raise unavailable()
    host = endpoint.netloc.encode("ascii")
    bind_calendar_capture_worker(handoff)
    controller = handoff.controller
    django_app = cast(ASGI3Application, get_asgi_application())

    async def application(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": None})
            return
        if scope["type"] != "http":
            raise unavailable()
        request: HTTPScope = {**scope, "headers": list(scope["headers"])}
        if not _capture_route(request, host, endpoint.path, gateway_ip):
            await _deny_capture(send, unavailable_worker=False)
            return
        try:
            active = calendar_worker_controller()
        except DataFetchError:
            active = None
        if active is not controller:
            await _deny_capture(send, unavailable_worker=True)
            return
        await django_app(request, receive, send)

    return application
