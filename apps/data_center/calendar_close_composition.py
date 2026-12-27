"""Join the original close task's authenticated HTTP replies to its witnessed calendar slots."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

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
)
from apps.data_center.infrastructure.calendar_close_delivery import (
    CalendarDelivery,
    validated_capture_url,
)
from apps.data_center.infrastructure.calendar_close_journal import CalendarJournal, unavailable
from apps.data_center.infrastructure.calendar_egress_readback import CalendarReadbackCursor
from apps.data_center.interface.calendar_publication_presenters import present_calendar_capture


class CalendarDeliveryReader(Protocol):
    """Existing original-task evidence, independent of the two controller journals."""

    def reopen(self, generation: UUID, intent_sha256: str) -> tuple[CalendarDelivery, ...]:
        """Authenticate and reopen all original replies for this slot, never the pending row."""
        ...


def _matches(
    delivery: CalendarDelivery, record: CalendarPendingReadback, generation: UUID, now: datetime
) -> bool:
    if (
        type(delivery) is not CalendarDelivery
        or type(delivery.generation) is not UUID
        or delivery.generation != generation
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
    ) -> None:
        """Pin the approved endpoint and use the existing two-store dispatch controller."""
        self._url = validated_capture_url(capture_url)
        self._originals = originals
        self._retain_once = retain_once
        self.controller = CalendarCloseController(
            scope,
            store,
            independent,
            clock=clock,
            reopen_guard=reopen_guard,
            confirm_delivery=self._confirm_delivery,
            confirm_no_reply=self._confirm_no_reply,
        )

    def _confirm_no_reply(self, binding: CalendarBinding) -> bool:
        replies = self._originals.reopen(self.controller.scope.generation, binding.intent_sha256)
        return type(replies) is tuple and not replies

    def _confirm_delivery(self, record: CalendarPendingReadback) -> bool:
        generation = self.controller.scope.generation
        replies = self._originals.reopen(generation, record.key.binding.intent_sha256)
        return (
            type(replies) is tuple
            and len(replies) == 1
            and _matches(replies[0], record, generation, self.controller.clock())
        )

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
            reply, record, generation, controller.clock()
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
