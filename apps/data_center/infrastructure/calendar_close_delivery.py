"""Decode the approved close HTTP exchange without sending a request or retaining secrets."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from requests import PreparedRequest, Response

from apps.data_center.infrastructure.calendar_close_controller import CalendarRound
from apps.data_center.infrastructure.calendar_close_journal import unavailable


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise unavailable()
    return result


def _matches_json(body: object, expected: dict[str, object]) -> bool:
    # JSON equality in Python alone treats true and 1 as identical.
    if type(body) is not bytes:
        return False
    try:
        value: object = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
        return json.dumps(value, sort_keys=True, allow_nan=False) == json.dumps(
            expected, sort_keys=True, allow_nan=False
        )
    except (ValueError, RecursionError):
        return False


def validated_capture_url(value: str) -> str:
    """Admit only the exact HTTPS capture route on the independently approved origin."""
    url = urlsplit(value)
    if (
        not url.hostname
        or url.username is not None
        or value != f"https://{url.netloc}/api/data-center/exchange-calendars/snapshots/capture/"
    ):
        raise unavailable()
    return value


@dataclass(frozen=True, slots=True, repr=False)
class CalendarDelivery:
    """Credential-free projection of a received 201 for the original task's protected archive."""

    generation: UUID
    intent_sha256: str
    receipt_sha256: str
    body: bytes
    received_at: datetime

    def matches_body(self, expected: dict[str, object]) -> bool:
        """Compare the entire original JSON envelope without lossy coercion."""
        return _matches_json(self.body, expected)

    @classmethod
    def from_response(
        cls,
        response: object,
        *,
        scope: CalendarRound,
        capture_url: str,
        clock: Callable[[], datetime],
    ) -> CalendarDelivery:
        """Require a single direct HTTP 201 and its exact outbound intent and request body."""
        if (
            type(response) is not Response
            or type(response.request) is not PreparedRequest
            or response.request.method != "POST"
            or response.request.url != capture_url
            or response.url != capture_url
            or response.history
            or type(response.status_code) is not int
            or response.status_code != 201
            or response.headers.get("Content-Type") != "application/json"
            or response.request.headers.get("Content-Type") != "application/json"
        ):
            raise unavailable()
        intent = response.request.headers.get("X-Calendar-Intent")
        digest = response.headers.get("X-Calendar-Receipt")
        if type(intent) is not str or type(digest) is not str:
            raise unavailable()
        binding = next((b for b in scope.bindings if b.intent_sha256 == intent), None)
        if binding is None or not _matches_json(
            response.request.body,
            {
                "exchange": binding.exchange,
                "coverage_start": binding.start.isoformat(),
                "coverage_end": binding.end.isoformat(),
            },
        ):
            raise unavailable()
        return cls(scope.generation, intent, digest, response.content, clock())
