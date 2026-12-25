"""Public read-only composition for independent post-commit calendar observation."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import datetime

from apps.data_center.application.calendar_readback import (
    CalendarPointer,
    CalendarReadbackController,
    CalendarReadbackSeal,
    CalendarReadbackTarget,
    validate_calendar_seal,
    validate_readback_time,
)
from apps.data_center.infrastructure.calendar_egress_readback import (
    CalendarReadbackCursor,
    observe_calendar_pair,
)


def verify_calendar_capture(
    *,
    cursor: CalendarReadbackCursor,
    instance_id: str,
    pin: CalendarReadbackSeal,
    controller: CalendarReadbackController,
    clock: Callable[[], datetime],
) -> None:
    """Reopen the authenticated history around a single independent PostgreSQL observation.

    The trusted caller owns the exclusive lease, transport identity, fresh cursor,
    complete immutable history and clock. No witness, debit or publication is issued.
    """
    validate_calendar_seal(pin, instance_id)
    frozen = deepcopy(pin)

    def reopen(previous: datetime) -> datetime:
        before = validate_readback_time(frozen, previous, clock())
        live = controller.reopen()
        validate_calendar_seal(live, instance_id)
        if live != frozen or pin != frozen:
            raise ValueError("calendar control state changed")
        return validate_readback_time(frozen, before, clock())

    at = reopen(frozen.records[-1].recorded_at)
    observe_calendar_pair(cursor, frozen)
    reopen(at)


__all__ = [
    "CalendarPointer",
    "CalendarReadbackController",
    "CalendarReadbackSeal",
    "CalendarReadbackTarget",
    "verify_calendar_capture",
]
