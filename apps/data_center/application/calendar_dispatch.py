"""Opt-in correlation for one governed calendar capture, without granting authority."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from operator import is_
from threading import Lock
from typing import Protocol
from uuid import UUID

from apps.data_center.domain.egress_routing import (
    EgressRequestContext,
    EgressRouteDecision,
    EgressStrategy,
    target_hostname,
)
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarSnapshot,
    ExchangeCalendarSnapshotReference,
    exchange_calendar_request_scope_hash,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
)
from core.exceptions import DataFetchError

CALENDAR_CLOSE_PROTOCOL = "calendar-close-v1"


def _blocked() -> DataFetchError:
    return DataFetchError(
        "Calendar request correlation failed", code="CALENDAR_DISPATCH_UNVERIFIED"
    )


@dataclass(frozen=True, slots=True)
class CalendarBinding:
    """Independent pre-authorized scope for a single exchange and close window."""

    day: date
    binding_sha256: str
    intent_sha256: str
    exchange: str
    start: date
    end: date
    context: EgressRequestContext = field(repr=False)

    def __post_init__(self) -> None:
        """Reject malformed claims before invoking the trusted intent owner."""
        if (
            any(type(v) is not date for v in (self.day, self.start, self.end))
            or not self.start <= self.day <= self.end
            or type(self.exchange) is not str
            or self.exchange not in ("SSE", "SZSE")
            or any(
                type(v) is not str or not re.fullmatch("[0-9a-f]{64}", v)
                for v in (self.binding_sha256, self.intent_sha256)
            )
            or type(self.context) is not EgressRequestContext
            or self.context.dataset_key != "data_center.exchange_calendar_snapshot"
            or self.context.deployment_region != "unknown"
            or any(c in self.context.target_url for c in "?#@")
        ):
            raise _blocked()


@dataclass(frozen=True, slots=True)
class CalendarClaim:
    """Actual egress ID plus the credential-free request scope."""

    binding: CalendarBinding
    request_id: UUID
    request_scope_sha256: str


@dataclass(frozen=True, slots=True)
class CalendarAudit:
    """A single unfiltered row selected by the original physical UUID."""

    request_id: UUID
    provider_id: int | None
    dataset_key: str
    target_host: str
    deployment_region: str
    rule_id: int | None
    egress_id: int | None
    attempt: int
    outcome: str
    error_code: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CalendarPendingReadback:
    """Provisional commit notification requiring independent raw and PID readback."""

    key: CalendarClaim
    snapshot: ExchangeCalendarSnapshotReference
    body_sha256: str
    completed_at: datetime
    audited_at: datetime
    recorded_at: datetime


def calendar_delivery_digest(record: CalendarPendingReadback) -> str:
    """Correlate a dedicated HTTP reply with the physical dispatch, without disclosing its ID."""
    key = record.key
    binding = key.binding
    material = (
        "calendar-close-receipt-v1",
        binding.day.isoformat(),
        binding.binding_sha256,
        binding.intent_sha256,
        str(key.request_id),
        key.request_scope_sha256,
        record.snapshot.to_payload(),
        record.body_sha256,
        record.completed_at.isoformat(),
        record.audited_at.isoformat(),
        record.recorded_at.isoformat(),
    )
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("ascii")).hexdigest()


class CalendarIntentOwner(Protocol):
    """An authenticated external controller, never implemented by the capture path."""

    def bind_once(self, key: CalendarClaim) -> CalendarClaim:
        """CAS an existing approved intent to the UUID durably, rejecting reuse."""
        ...

    def reopen(self, key: CalendarClaim) -> CalendarClaim:
        """Revalidate the current authorized claim independently, including revocation."""
        ...

    def await_readback(self, record: CalendarPendingReadback) -> None:
        """Keep the debit pending until independent verification, without retry."""
        ...


@dataclass(frozen=True, slots=True, repr=False)
class CalendarHandoff:
    """Ephemeral wire checks and a single callback for the pinned HTTP adapter."""

    request_id: UUID
    context: EgressRequestContext
    body_digest: bytes
    header_digest: bytes | None
    authorize: Callable[[], None]

    def verify(
        self, request_id: UUID, method: str, url: str, body: bytes, api_key: str | None
    ) -> None:
        """Match the prepared SDK envelope before the last authority and clock sample."""
        if (
            type(request_id) is not UUID
            or request_id != self.request_id
            or method != "POST"
            or url != self.context.target_url
            or type(body) is not bytes
            or sha256(body).digest() != self.body_digest
            or (sha256(api_key.encode()).digest() if api_key is not None else None)
            != self.header_digest
        ):
            raise _blocked()
        self.authorize()


class CalendarDispatch:
    """One-shot, synchronous handoff. Only the outer controller owns durable state."""

    def __init__(
        self, binding: CalendarBinding, owner: CalendarIntentOwner, clock: Callable[[], datetime]
    ) -> None:
        if (
            type(binding) is not CalendarBinding
            or not callable(clock)
            or not all(
                callable(getattr(owner, k, None)) for k in ("bind_once", "reopen", "await_readback")
            )
        ):
            raise _blocked()
        self._binding = binding
        self._owner = owner
        self._clock = clock
        self._last: datetime | None = None
        self._claim: CalendarClaim | None = None
        self._response: tuple[str, datetime] | None = None
        self._pending: CalendarPendingReadback | None = None
        self._lock = Lock()
        self._state = "new"

    def _consume(self, expected: str) -> None:
        with self._lock:
            if self._state != expected:
                raise _blocked()
            self._state = "spent"

    def _sample(self, instant: datetime) -> None:
        if type(instant) is not datetime or instant.utcoffset() != timedelta(0):
            raise _blocked()
        local = instant.astimezone(timezone(timedelta(hours=8)))
        if (
            local.date() != self._binding.day
            or not time(18, 15) <= local.time() < time(23)
            or (self._last is not None and instant < self._last)
        ):
            raise _blocked()
        self._last = instant

    def _current(self) -> CalendarClaim:
        key = self._claim
        if key is None:
            raise _blocked()
        observed = self._owner.reopen(key)
        if type(observed) is not CalendarClaim or observed != key:
            raise _blocked()
        self._sample(self._clock())
        return key

    def require_scope(self, exchange: str, start: date, end: date) -> None:
        """Compare the actual capture command before calling the client."""
        b = self._binding
        if self._state != "new" or (exchange, start, end) != (b.exchange, b.start, b.end):
            raise _blocked()

    def begin(
        self,
        context: EgressRequestContext,
        route: EgressRouteDecision,
        request_id: UUID,
        *,
        method: str,
        params: Mapping[str, object] | None,
        json_body: Mapping[str, object] | None,
        max_attempts: int,
        headers: Mapping[str, str] | None,
        check_writer: Callable[[], None],
    ) -> CalendarHandoff:
        """Consume the one-shot handoff before releasing the only egress attempt."""
        self._consume("new")
        b = self._binding
        expected = {
            "exchange": b.exchange,
            "start_date": b.start.strftime("%Y%m%d"),
            "end_date": b.end.strftime("%Y%m%d"),
        }
        if (
            context != b.context
            or type(request_id) is not UUID
            or request_id.version != 4
            or route
            != EgressRouteDecision(None, EgressStrategy.DIRECT, (None,), "no_matching_rule")
            or method != "POST"
            or params is not None
            or max_attempts != 1
            or type(json_body) is not dict
            or set(json_body) != {"api_name", "fields", "params", "token"}
            or json_body["api_name"] != "trade_cal"
            or json_body["fields"] != "exchange,cal_date,is_open,pretrade_date"
            or type(json_body["token"]) is not str
            or not json_body["token"]
            or type(json_body["params"]) is not dict
            or json_body["params"] != expected
        ):
            raise _blocked()
        if headers is not None and headers != {
            "X-API-Key": json_body["token"],
            "Accept-Encoding": "identity",
        }:
            raise _blocked()
        # Match Requests' JSON bytes. Never retain the body, token or digest in the receipt.
        wire = sha256(json.dumps(json_body, allow_nan=False).encode()).digest()
        credential = sha256(headers["X-API-Key"].encode()).digest() if headers is not None else None
        check_writer()
        self._sample(self._clock())
        key = CalendarClaim(
            b, request_id, exchange_calendar_request_scope_hash(b.exchange, b.start, b.end)
        )
        bound = self._owner.bind_once(key)
        if type(bound) is not CalendarClaim or bound != key:
            raise _blocked()
        self._claim = key
        self._current()
        self._state = "bound"
        owner = self._owner

        def authorize() -> None:
            self._consume("bound")
            self._sample(self._clock())
            if self._owner is not owner or self._claim is not key or self._current() is not key:
                raise _blocked()
            check_writer()
            self._sample(self._clock())
            check_writer()
            if self._owner is not owner or self._claim is not key:
                raise _blocked()
            self._state = "sent"

        return CalendarHandoff(request_id, context, wire, credential, authorize)

    def end_transport(self) -> None:
        """Retire an unused callback on any transport exit, including pre-send failures."""
        with self._lock:
            if self._state == "bound":
                self._state = "spent"

    def received(self, request_id: UUID, capture: ProviderResponseCapture) -> None:
        """Bind exact response bytes and acquisition time before raw retention."""
        self._consume("sent")
        if (
            self._claim is None
            or request_id != self._claim.request_id
            or type(capture) is not ProviderResponseCapture
            or capture.transport is not ProviderResponseTransport.EGRESS
            or capture.status_code != 200
            or not capture.payload_matches_body()
        ):
            raise _blocked()
        capture.__post_init__()
        self._sample(capture.response_completed_at)
        self._current()
        self._response = (capture.body_sha256, capture.response_completed_at)
        self._state = "received"

    def request_id(self) -> UUID:
        """Select the writer's audit by the bound ID, never by time or outcome."""
        if self._state != "received" or self._claim is None:
            raise _blocked()
        return self._claim.request_id

    def inserted(self, snapshot: ExchangeCalendarSnapshot, rows: tuple[CalendarAudit, ...]) -> None:
        """Accept only the repository's fresh insert branch in the outer transaction."""
        self._consume("received")
        key = self._claim
        if (
            key is None
            or self._response is None
            or len(rows) != 1
            or type(snapshot) is not ExchangeCalendarSnapshot
        ):
            raise _blocked()
        snapshot.__post_init__()
        b = key.binding
        ctx = b.context
        raw = snapshot.raw_reference
        row = rows[0]
        if (
            row
            != CalendarAudit(
                key.request_id,
                ctx.provider_id,
                ctx.dataset_key,
                target_hostname(ctx.target_url),
                ctx.deployment_region,
                None,
                None,
                1,
                "success",
                "",
                row.created_at,
            )
            or type(row) is not CalendarAudit
            or type(row.attempt) is not int
            or type(row.provider_id) is not int
            or (snapshot.exchange, snapshot.coverage_start, snapshot.coverage_end)
            != (b.exchange, b.start, b.end)
            or UUID(snapshot.snapshot_id).version != 4
            or UUID(snapshot.snapshot_id) == key.request_id
            or raw.provider_name != "tushare"
            or raw.dataset_key != ctx.dataset_key
            or raw.transport != "egress"
            or raw.request_scope_sha256 != key.request_scope_sha256
            or raw.original_body_retained is not True
            or (raw.body_sha256, raw.response_completed_at) != self._response
            or snapshot.first_seen_at != raw.response_completed_at
            or snapshot.source_published_at is not None
            or type(row.created_at) is not datetime
            or row.created_at.utcoffset() != timedelta(0)
            or row.created_at < snapshot.first_seen_at
            or row.created_at > snapshot.recorded_at
        ):
            raise _blocked()
        self._sample(snapshot.recorded_at)
        self._current()
        self._pending = CalendarPendingReadback(
            key,
            snapshot.reference(),
            raw.body_sha256,
            snapshot.first_seen_at,
            row.created_at,
            snapshot.recorded_at,
        )
        self._state = "inserted"

    def after_commit(self, reference: ExchangeCalendarSnapshotReference) -> Callable[[], None]:
        """Return a callback solely for the composing transaction's on_commit hook."""
        self._consume("inserted")
        record = self._pending
        if record is None or record.snapshot != reference:
            raise _blocked()
        self._current()
        self._state = "pending"

        def forward() -> None:
            self._consume("pending")
            self._current()
            self._owner.await_readback(record)
            self._state = "notified"

        return forward

    def require_notified(self) -> CalendarPendingReadback:
        """Expose the original writer observation only after its commit was witnessed."""
        if self._state != "notified" or self._pending is None:
            raise _blocked()
        return self._pending


@dataclass(frozen=True, slots=True, repr=False)
class CalendarWriterTarget:
    """Database identity pinned by the controller before either exchange is claimed."""

    system_identifier: str
    database_name: str
    database_oid: int

    def __post_init__(self) -> None:
        """Reject missing or coerced server identifiers."""
        if (
            type(self.system_identifier) is not str
            or not re.fullmatch("[1-9][0-9]{0,19}", self.system_identifier)
            or type(self.database_name) is not str
            or not self.database_name.strip()
            or type(self.database_oid) is not int
            or self.database_oid <= 0
        ):
            raise _blocked()


@dataclass(frozen=True, slots=True, repr=False)
class CalendarSlot:
    """Controller-approved intent and pre-debit history under its exclusive lease."""

    binding: CalendarBinding
    actor_id: str
    writer_pid: int
    head_sha256: str
    writer_target: CalendarWriterTarget


@dataclass(frozen=True, slots=True, repr=False)
class CalendarDebit:
    """The immutable successor of a single authorized slot, including the physical ID."""

    slot: CalendarSlot
    key: CalendarClaim
    head_sha256: str


class CalendarClaimWitness(Protocol):
    """Authenticated history outside business rollback, never sourced from capture rows."""

    def reopen_unused(self, slot: CalendarSlot) -> CalendarSlot:
        """Require an unused approved slot, complete history, live authority and quota."""
        ...

    def reopen_debit(self, slot: CalendarSlot) -> CalendarDebit:
        """Reopen the unique current successor, rejecting gaps, rollback and revocation."""
        ...

    def reopen_pending(self, debit: CalendarDebit) -> CalendarPendingReadback:
        """Read the unique durable post-commit notification for this exact debit."""
        ...


@dataclass(frozen=True, slots=True, repr=False)
class CalendarCaptureGrant:
    """The owner must CAS this slot and debit atomically, even across restarts."""

    slot: CalendarSlot
    owner: CalendarIntentOwner
    witness: CalendarClaimWitness
    clock: Callable[[], datetime]


def _valid_binding(binding: CalendarBinding) -> bool:
    if type(binding) is not CalendarBinding:
        return False
    binding.__post_init__()
    return (
        type(binding.context.provider_id) is int
        and binding.context.provider_id > 0
        and type(binding.context.target_url) is str
        and binding.context.target_url.startswith("https://")
    )


def _same_slot(value: CalendarSlot, slot: CalendarSlot) -> bool:
    return (
        type(value) is CalendarSlot
        and type(value.writer_pid) is int
        and type(value.writer_target) is CalendarWriterTarget
        and type(value.actor_id) is str
        and type(value.head_sha256) is str
        and _valid_binding(value.binding)
        and value == slot
    )


def _same_claim(value: CalendarClaim, key: CalendarClaim) -> bool:
    return (
        type(value) is CalendarClaim
        and _valid_binding(value.binding)
        and type(value.request_id) is UUID
        and type(value.request_scope_sha256) is str
        and value == key
    )


class _WitnessedOwner:
    """Pin one durable debit through on_commit. Never release or recover a lost reply."""

    def __init__(self, grant: CalendarCaptureGrant, check_writer: Callable[[], None]) -> None:
        self._grant = grant
        self._check_writer = check_writer
        self._debit: CalendarDebit | None = None

    def bind_once(self, key: CalendarClaim) -> CalendarClaim:
        """Refuse a reused slot before CAS and an unobserved CAS before handoff."""
        g = self._grant
        current = g.witness.reopen_unused(g.slot)
        if not _same_slot(current, g.slot) or key.binding != g.slot.binding:
            raise _blocked()
        self._check_writer()
        if not _same_claim(g.owner.bind_once(key), key):
            raise _blocked()
        debit = g.witness.reopen_debit(g.slot)
        if (
            type(debit) is not CalendarDebit
            or not _same_slot(debit.slot, g.slot)
            or not _same_claim(debit.key, key)
            or type(debit.head_sha256) is not str
            or not re.fullmatch("[0-9a-f]{64}", debit.head_sha256)
            or debit.head_sha256 == g.slot.head_sha256
        ):
            raise _blocked()
        self._debit = debit
        return key

    def reopen(self, key: CalendarClaim) -> CalendarClaim:
        """Check both live authority and independent history on every existing fence."""
        g = self._grant
        if self._debit is None or not _same_claim(g.owner.reopen(key), key):
            raise _blocked()
        observed = g.witness.reopen_debit(g.slot)
        if (
            type(observed) is not CalendarDebit
            or not _same_slot(observed.slot, g.slot)
            or not _same_claim(observed.key, key)
            or type(observed.head_sha256) is not str
            or observed != self._debit
        ):
            raise _blocked()
        return key

    def await_readback(self, record: CalendarPendingReadback) -> None:
        """Confirm persistence only. Settlement is a separate two-exchange operation."""
        debit = self._debit
        if debit is None or record.key != debit.key:
            raise _blocked()
        self._grant.owner.await_readback(record)
        notice = self._grant.witness.reopen_pending(debit)
        if (
            type(notice) is not CalendarPendingReadback
            or not _same_claim(notice.key, debit.key)
            or notice != record
        ):
            raise _blocked()


def witnessed_calendar_dispatch(
    grant: CalendarCaptureGrant,
    *,
    actor_id: str,
    writer_pid: int,
    intent_sha256: str,
    check_writer: Callable[[], None],
) -> CalendarDispatch:
    """Bind a server-resolved grant to the locked publisher and actual writer."""
    if type(grant) is not CalendarCaptureGrant or type(grant.slot) is not CalendarSlot:
        raise _blocked()
    slot = grant.slot
    if (
        not _valid_binding(slot.binding)
        or slot.binding.intent_sha256 != intent_sha256
        or type(actor_id) is not str
        or type(slot.actor_id) is not str
        or not actor_id
        or slot.actor_id != actor_id
        or type(writer_pid) is not int
        or writer_pid <= 0
        or type(slot.writer_pid) is not int
        or slot.writer_pid != writer_pid
        or type(slot.writer_target) is not CalendarWriterTarget
        or type(slot.head_sha256) is not str
        or not re.fullmatch("[0-9a-f]{64}", slot.head_sha256)
        or is_(grant.owner, grant.witness)
        or not all(
            callable(getattr(grant.owner, k, None))
            for k in ("bind_once", "reopen", "await_readback")
        )
        or not all(
            callable(getattr(grant.witness, k, None))
            for k in ("reopen_unused", "reopen_debit", "reopen_pending")
        )
    ):
        raise _blocked()
    return CalendarDispatch(slot.binding, _WitnessedOwner(grant, check_writer), grant.clock)
