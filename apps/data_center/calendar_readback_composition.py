"""Independent post-commit observation and explicit controller-owned settlement."""

from __future__ import annotations

import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from operator import is_
from typing import Protocol

from apps.data_center.application.calendar_readback import (
    CalendarPointer,
    CalendarReadbackController,
    CalendarReadbackSeal,
    CalendarReadbackTarget,
    validate_calendar_seal,
    validate_readback_time,
)
from apps.data_center.infrastructure.calendar_close_controller import CalendarCloseController
from apps.data_center.infrastructure.calendar_egress_readback import (
    CalendarReadbackCursor,
    observe_calendar_pair,
)


class CalendarSettlementStore(CalendarReadbackController, Protocol):
    """Original controller with the same exclusive lease and complete pending history."""

    def settle_once(self, pin: CalendarReadbackSeal) -> str:
        """CAS the full live seal, atomically settle both original IDs and return the new head.

        Check the lease, revocation and time inside the CAS. Reject previously settled
        IDs and any head change. Never release quota or retry on an unknown outcome.
        """
        ...


class CalendarSettlementWitness(CalendarReadbackController, Protocol):
    """Independently authenticated, non-rewindable history outside business rollback."""

    def reopen_settlement(self, pin: CalendarReadbackSeal) -> str:
        """Return the unique successor head only for both exact settled debits."""
        ...


@dataclass(frozen=True, slots=True)
class _PendingPair:
    store: CalendarSettlementStore
    witness: CalendarSettlementWitness
    instance_id: str

    def reopen(self) -> CalendarReadbackSeal:
        """Reject disagreement between the active lease and independently retained pair."""
        current = self.store.reopen()
        validate_calendar_seal(current, self.instance_id)
        independent = self.witness.reopen()
        validate_calendar_seal(independent, self.instance_id)
        if current != independent:
            raise ValueError("calendar witness mismatch")
        return current


def settle_calendar_close(
    *,
    cursor: CalendarReadbackCursor,
    pin: CalendarReadbackSeal,
    controller: CalendarCloseController,
) -> str:
    """Expose the durable pair CAS only behind the existing five-table readback."""

    class _VerifiedStore:
        def reopen(self) -> CalendarReadbackSeal:
            """Reauthenticate both returned receipts and the current lease."""
            return controller.reopen()

        def settle_once(self, pin: CalendarReadbackSeal) -> str:
            """Consume the invocation only after the independent observation succeeded."""
            return controller._settle_once(pin)

    return settle_calendar_capture(
        cursor=cursor,
        instance_id=controller.scope.target.instance_id,
        pin=pin,
        controller=_VerifiedStore(),
        witness=controller.witness,
        clock=controller.clock,
    )


def settle_calendar_capture(
    *,
    cursor: CalendarReadbackCursor,
    instance_id: str,
    pin: CalendarReadbackSeal,
    controller: CalendarSettlementStore,
    witness: CalendarSettlementWitness,
    clock: Callable[[], datetime],
) -> str:
    """Settle only after a fresh independent read, never from a caller's success flag."""
    if (
        is_(controller, witness)
        or not callable(getattr(controller, "settle_once", None))
        or not callable(getattr(witness, "reopen_settlement", None))
        or not callable(getattr(witness, "reopen", None))
        or not callable(getattr(controller, "reopen", None))
    ):
        raise ValueError("calendar settlement authority")
    frozen = deepcopy(pin)
    verify_calendar_capture(
        cursor=cursor,
        instance_id=instance_id,
        pin=frozen,
        controller=_PendingPair(controller, witness, instance_id),
        clock=clock,
    )
    if pin != frozen:
        raise ValueError("calendar settlement changed")
    head = controller.settle_once(frozen)
    if (
        type(head) is not str
        or not re.fullmatch("[0-9a-f]{64}", head)
        or head == frozen.head_sha256
        or pin != frozen
    ):
        raise ValueError("calendar settlement unconfirmed")
    seen = witness.reopen_settlement(frozen)
    if type(seen) is not str or seen != head or pin != frozen:
        raise ValueError("calendar settlement unconfirmed")
    return head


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
    "CalendarSettlementStore",
    "CalendarSettlementWitness",
    "settle_calendar_capture",
    "settle_calendar_close",
    "verify_calendar_capture",
]
