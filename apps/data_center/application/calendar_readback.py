"""Independent, controller-supplied evidence for one unactivated calendar round."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Protocol
from uuid import UUID

from apps.data_center.application.calendar_dispatch import (
    CalendarBinding,
    CalendarClaim,
    CalendarPendingReadback,
)
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarSnapshotReference,
    exchange_calendar_request_scope_hash,
)
from apps.data_center.domain.formal_exchange_calendar_publication import (
    CalendarPublicationPointerExpectation,
    exchange_calendar_publication_key,
)
from apps.data_center.domain.raw_audit_manifest import CURRENT_MARKET_PUBLICATION_DATASETS

CALENDAR_DATASET = "data_center.exchange_calendar_snapshot"
SHANGHAI = timezone(timedelta(hours=8))
_EXCHANGES = ("SSE", "SZSE")


@dataclass(frozen=True, slots=True, repr=False)
class CalendarReadbackTarget:
    """Approved primary identity and the original writer backends in exchange order."""

    instance_id: str
    system_identifier: str
    database_name: str
    reader_role: str
    database_oid: int
    writer_pids: tuple[int, ...]


@dataclass(frozen=True, slots=True, repr=False)
class CalendarPointer:
    """Independently frozen active scope before the first capture."""

    dataset_key: str
    publication_key: str
    activation_id: str
    publication_id: UUID
    publication_hash: str
    pointer_id: UUID
    updated_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class CalendarReadbackSeal:
    """Authenticated daily history including failed and unacknowledged attempts."""

    target: CalendarReadbackTarget
    head_sha256: str
    actor_sha256: str
    authority_sha256: str
    valid_until: datetime
    cutoff: datetime
    attempts: tuple[UUID, ...]
    records: tuple[CalendarPendingReadback, ...]
    pointers: tuple[CalendarPointer, ...]


class CalendarReadbackController(Protocol):
    """Independent owner holding the original exclusive lease through the whole check."""

    def reopen(self) -> CalendarReadbackSeal:
        """Reauthenticate live authority, original receipts, history and pre-capture pins."""
        ...


def _text(value: str) -> bool:
    return type(value) is str and bool(value) and value.strip() == value and value.isprintable()


def _digest(value: str) -> bool:
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _utc(value: datetime) -> bool:
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def _validate_target(target: CalendarReadbackTarget, instance_id: str) -> None:
    if (
        type(target) is not CalendarReadbackTarget
        or not all(
            _text(v)
            for v in (
                instance_id,
                target.instance_id,
                target.system_identifier,
                target.database_name,
                target.reader_role,
            )
        )
        or instance_id != target.instance_id
        or not re.fullmatch("[1-9][0-9]{0,19}", target.system_identifier)
        or type(target.writer_pids) is not tuple
        or len(target.writer_pids) != 2
        or any(type(n) is not int or n <= 0 for n in (target.database_oid, *target.writer_pids))
    ):
        raise ValueError("calendar readback target")


def validate_calendar_pointers(pointers: tuple[CalendarPointer, ...]) -> None:
    """Require every market and both calendar heads without collapsing repeated keys."""
    required = {(k, "current") for k in CURRENT_MARKET_PUBLICATION_DATASETS}
    calendars = {(CALENDAR_DATASET, exchange_calendar_publication_key(e)) for e in _EXCHANGES}
    seen: set[tuple[str, str]] = set()
    if type(pointers) is not tuple:
        raise ValueError("calendar pointer set")
    for p in pointers:
        if (
            type(p) is not CalendarPointer
            or not all(_text(v) for v in (p.dataset_key, p.publication_key, p.activation_id))
            or type(p.publication_id) is not UUID
            or not p.publication_id.int
            or not _digest(p.publication_hash)
            or type(p.pointer_id) is not UUID
            or not p.pointer_id.int
            or not _utc(p.updated_at)
        ):
            raise ValueError("calendar pointer")
        key = (p.dataset_key, p.publication_key)
        if key in seen or (p.publication_key != "current" and key not in calendars):
            raise ValueError("calendar pointer scope")
        if key in calendars:
            CalendarPublicationPointerExpectation(
                dataset_key=p.dataset_key,
                publication_key=p.publication_key,
                pointer_id=str(p.pointer_id),
                publication_id=str(p.publication_id),
                publication_hash=p.publication_hash,
                activation_id=p.activation_id,
                updated_at=p.updated_at,
            )
        seen.add(key)
    if len({p.pointer_id for p in pointers}) != len(seen) or len(
        {p.publication_id for p in pointers}
    ) != len(seen):
        raise ValueError("calendar pointer identity reused")
    if not required.union(calendars) <= seen:
        raise ValueError("incomplete calendar pointer set")


def _validate_records(pin: CalendarReadbackSeal) -> None:
    previous = pin.cutoff
    ids: set[UUID] = set()
    for record, exchange, attempt in zip(pin.records, _EXCHANGES, pin.attempts, strict=True):
        if (
            type(record) is not CalendarPendingReadback
            or type(record.key) is not CalendarClaim
            or type(record.key.binding) is not CalendarBinding
            or type(record.snapshot) is not ExchangeCalendarSnapshotReference
        ):
            raise ValueError("calendar notification")
        key = record.key
        b = key.binding
        ref = record.snapshot
        b.__post_init__()
        ref.__post_init__()
        sid, rid = UUID(ref.snapshot_id), UUID(ref.raw_payload_id)
        if (
            type(attempt) is not UUID
            or attempt.version != 4
            or type(key.request_id) is not UUID
            or key.request_id != attempt
            or sid.version != 4
            or rid.version != 5
            or b.exchange != exchange
            or (ref.exchange, ref.coverage_start, ref.coverage_end) != (exchange, b.start, b.end)
            or b.day != pin.cutoff.astimezone(SHANGHAI).date()
            or type(b.context.provider_id) is not int
            or b.context.provider_id <= 0
            or not _text(b.context.target_url)
            or not b.context.target_url.startswith("https://")
            or key.request_scope_sha256
            != exchange_calendar_request_scope_hash(exchange, b.start, b.end)
            or not _digest(record.body_sha256)
            or not all(
                _utc(t) for t in (record.completed_at, record.audited_at, record.recorded_at)
            )
            or not previous <= record.completed_at <= record.audited_at <= record.recorded_at
        ):
            raise ValueError("calendar capture binding")
        ids.update((attempt, sid, rid))
        previous = record.recorded_at
    left, right = (record.key.binding for record in pin.records)
    if (
        len(ids) != 6
        or left.intent_sha256 == right.intent_sha256
        or left.binding_sha256 != right.binding_sha256
        or (left.start, left.end, left.context) != (right.start, right.end, right.context)
    ):
        raise ValueError("calendar pair")


def validate_calendar_seal(pin: CalendarReadbackSeal, instance_id: str) -> None:
    """Validate the complete approved pair independently of database contents."""
    if (
        type(pin) is not CalendarReadbackSeal
        or not all(_digest(h) for h in (pin.head_sha256, pin.actor_sha256, pin.authority_sha256))
        or type(pin.attempts) is not tuple
        or len(pin.attempts) != 2
        or type(pin.records) is not tuple
        or len(pin.records) != 2
        or not _utc(pin.cutoff)
        or not _utc(pin.valid_until)
        or not time(18, 15) <= pin.cutoff.astimezone(SHANGHAI).time() < time(23)
    ):
        raise ValueError("calendar history")
    _validate_target(pin.target, instance_id)
    validate_calendar_pointers(pin.pointers)
    if any(p.updated_at > pin.cutoff for p in pin.pointers):
        raise ValueError("calendar pointer after cutoff")
    _validate_records(pin)


def validate_readback_time(
    pin: CalendarReadbackSeal, previous: datetime, now: datetime
) -> datetime:
    """Sample the trusted clock on both sides of every authorization read."""
    if (
        not _utc(now)
        or not previous <= now < pin.valid_until
        or now >= datetime.combine(pin.cutoff.astimezone(SHANGHAI).date(), time(23), SHANGHAI)
    ):
        raise ValueError("calendar readback time")
    return now
