"""A two-exchange close under an independently approved, externally held lease."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, time, timedelta
from hashlib import sha256
from threading import Lock
from typing import cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from apps.data_center.application.calendar_dispatch import (
    CALENDAR_CLOSE_PROTOCOL,
    CalendarBinding,
    CalendarCaptureGrant,
    CalendarClaim,
    CalendarDebit,
    CalendarPendingReadback,
    CalendarSlot,
    CalendarWriterTarget,
)
from apps.data_center.application.calendar_readback import (
    SHANGHAI,
    CalendarPointer,
    CalendarReadbackSeal,
    CalendarReadbackTarget,
    validate_calendar_pointers,
    validate_calendar_seal,
)
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarSnapshotReference,
    exchange_calendar_request_scope_hash,
)
from apps.data_center.infrastructure.calendar_close_journal import (
    CalendarJournal,
    Entry,
    canonical,
    history_head,
    unavailable,
)


def _digest(value: str) -> bool:
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _utc(value: datetime) -> bool:
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def validated_capture_url(value: str) -> str:
    """Admit only the exact HTTPS capture route on the independently approved origin."""
    if type(value) is not str or not value.isascii() or not value.isprintable():
        raise unavailable()
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise unavailable() from exc
    if (
        not url.hostname
        or url.username is not None
        or port == 0
        or url.netloc.endswith(":")
        or " " in url.netloc
        or "\\" in url.netloc
        or value != f"https://{url.netloc}/api/data-center/exchange-calendars/snapshots/capture/"
    ):
        raise unavailable()
    return value


@dataclass(frozen=True, slots=True, repr=False)
class CalendarRound:
    """Original task's authenticated inputs. Writer PIDs are bound at debit time only."""

    generation: UUID
    worker_instance_id: UUID
    capture_url: str
    actor_id: str
    actor_sha256: str
    authority_sha256: str
    bindings: tuple[CalendarBinding, CalendarBinding]
    cutoff: datetime
    valid_until: datetime
    pointers: tuple[CalendarPointer, ...]
    target: CalendarReadbackTarget
    prior_head: str
    request_limit: int
    capture_protocol: str = field(init=False, default=CALENDAR_CLOSE_PROTOCOL)

    def __post_init__(self) -> None:
        """Reject incoherent approvals before the first quota charge."""
        validated_capture_url(self.capture_url)
        if (
            type(self.generation) is not UUID
            or not self.generation.int
            or type(self.worker_instance_id) is not UUID
            or self.worker_instance_id.version != 4
            or self.worker_instance_id == self.generation
            or type(self.actor_id) is not str
            or not self.actor_id.strip()
            or not all(
                _digest(h) for h in (self.actor_sha256, self.authority_sha256, self.prior_head)
            )
            or type(self.request_limit) is not int
            or self.request_limit < 2
            or type(self.bindings) is not tuple
            or len(self.bindings) != 2
            or not _utc(self.cutoff)
            or not _utc(self.valid_until)
            or self.valid_until <= self.cutoff
            or not time(18, 15) <= self.cutoff.astimezone(SHANGHAI).time() < time(23)
            or type(self.target) is not CalendarReadbackTarget
            or self.target.writer_pids != ()
            or type(self.target.database_oid) is not int
            or self.target.database_oid <= 0
            or not all(
                type(v) is str and v and v.strip() == v and v.isprintable()
                for v in (
                    self.target.instance_id,
                    self.target.database_name,
                    self.target.reader_role,
                    self.target.system_identifier,
                )
            )
            or not re.fullmatch("[1-9][0-9]{0,19}", self.target.system_identifier)
        ):
            raise unavailable()
        for binding, exchange in zip(self.bindings, ("SSE", "SZSE"), strict=True):
            if type(binding) is not CalendarBinding:
                raise unavailable()
            binding.__post_init__()
            if (
                binding.exchange != exchange
                or binding.day != self.cutoff.astimezone(SHANGHAI).date()
                or not binding.context.target_url.startswith("https://")
            ):
                raise unavailable()
        left, right = self.bindings
        if (
            left.intent_sha256 == right.intent_sha256
            or left.binding_sha256 != right.binding_sha256
            or (left.start, left.end, left.context) != (right.start, right.end, right.context)
        ):
            raise unavailable()
        validate_calendar_pointers(self.pointers)
        if any(p.updated_at > self.cutoff for p in self.pointers):
            raise unavailable()


def _writer_target(scope: CalendarRound) -> CalendarWriterTarget:
    target = scope.target
    return CalendarWriterTarget(target.system_identifier, target.database_name, target.database_oid)


def _claim(binding: CalendarBinding, uid: UUID | None) -> CalendarClaim:
    if type(uid) is not UUID or uid.version != 4:
        raise unavailable()
    return CalendarClaim(
        binding,
        uid,
        exchange_calendar_request_scope_hash(binding.exchange, binding.start, binding.end),
    )


def _encode(record: CalendarPendingReadback) -> str:
    ref = record.snapshot
    return canonical(
        (
            ref.snapshot_id,
            ref.content_hash,
            ref.record_digest,
            ref.raw_payload_id,
            ref.raw_payload_hash,
            ref.raw_record_digest,
            record.body_sha256,
            record.completed_at,
            record.audited_at,
            record.recorded_at,
        )
    )


def _notice(binding: CalendarBinding, charge: Entry, notice: Entry) -> CalendarPendingReadback:
    try:
        parts: object = json.loads(notice.payload)
        if type(parts) is not list or len(parts) != 10 or not all(type(x) is str for x in parts):
            raise unavailable()
        v = cast(list[str], parts)
        ref = ExchangeCalendarSnapshotReference(
            v[0], binding.exchange, binding.start, binding.end, v[1], v[2], v[3], v[4], v[5]
        )
        record = CalendarPendingReadback(
            _claim(binding, charge.request_id),
            ref,
            v[6],
            datetime.fromisoformat(v[7]),
            datetime.fromisoformat(v[8]),
            datetime.fromisoformat(v[9]),
        )
        if (
            not _digest(v[6])
            or _encode(record) != notice.payload
            or UUID(v[0]).version != 4
            or UUID(v[3]).version != 5
            or UUID(v[0]) == charge.request_id
            or not all(
                _utc(t) for t in (record.completed_at, record.audited_at, record.recorded_at)
            )
            or not charge.observed
            <= record.completed_at
            <= record.audited_at
            <= record.recorded_at
            <= notice.observed
        ):
            raise unavailable()
        return record
    except (ValueError, TypeError, OverflowError):
        raise unavailable() from None


@dataclass(frozen=True, slots=True)
class _History:
    scope: CalendarRound
    rows: tuple[Entry, ...]
    current: tuple[Entry, ...]

    def debit(self, n: int) -> CalendarDebit:
        charge = self.current[2 * n]
        b = self.scope.bindings[n]
        before = charge.position - 1
        pid = charge.writer_pid
        if type(pid) is not int or pid <= 0 or charge.intent != b.intent_sha256:
            raise unavailable()
        slot = CalendarSlot(
            b,
            self.scope.actor_id,
            pid,
            history_head(self.rows[:before]),
            _writer_target(self.scope),
        )
        key = _claim(b, charge.request_id)
        if charge.payload != canonical(asdict(key)):
            raise unavailable()
        return CalendarDebit(slot, key, history_head(self.rows[: before + 1]))

    def record(self, n: int) -> CalendarPendingReadback:
        charge, notice = self.current[2 * n : 2 * n + 2]
        return _notice(self.scope.bindings[n], charge, notice)

    def seal(self) -> CalendarReadbackSeal:
        s = self.scope
        records = self.record(0), self.record(1)
        target = replace(s.target, writer_pids=tuple(self.debit(i).slot.writer_pid for i in (0, 1)))
        pin = CalendarReadbackSeal(
            target,
            history_head(self.rows[: self.current[3].position]),
            s.actor_sha256,
            s.authority_sha256,
            s.valid_until,
            s.cutoff,
            tuple(r.key.request_id for r in records),
            records,
            s.pointers,
        )
        validate_calendar_seal(pin, s.target.instance_id)
        return pin


def _history(s: CalendarRound, approval: str, rows: tuple[Entry, ...]) -> _History:
    day = s.bindings[0].day
    prior = tuple(r for r in rows if r.day < day)
    current = rows[len(prior) :]
    if (
        len(prior) % 6
        or len(current) > 6
        or history_head(prior) != s.prior_head
        or len(prior) // 3 + 2 > s.request_limit
        or any(r.day != day or r.approval != approval or r.observed < s.cutoff for r in current)
    ):
        raise unavailable()
    ids: set[UUID] = set()
    intents: set[str] = set()
    for i, row in enumerate(rows):
        if (
            row.position != i + 1
            or row.step != i % 6
            or not _digest(row.approval)
            or not _utc(row.observed)
            or row.observed.astimezone(SHANGHAI).date() != row.day
            or (i and row.observed < rows[i - 1].observed)
            or (i % 6 and (row.day, row.approval) != (rows[i - 1].day, rows[i - 1].approval))
            or (i and not i % 6 and row.day <= rows[i - 1].day)
        ):
            raise unavailable()
        if row.step in (0, 2):
            if (
                type(row.request_id) is not UUID
                or row.request_id.version != 4
                or row.request_id in ids
                or row.intent is None
                or not _digest(row.intent)
                or row.intent in intents
                or type(row.writer_pid) is not int
                or row.writer_pid <= 0
            ):
                raise unavailable()
            ids.add(row.request_id)
            intents.add(row.intent)
        elif (row.request_id, row.intent, row.writer_pid) != (None, None, None):
            raise unavailable()
    state = _History(s, rows, current)
    for n in (0, 1):
        if len(current) > 2 * n:
            state.debit(n)
        if len(current) > 2 * n + 1:
            state.record(n)
    if len(current) >= 4:
        pin = state.seal()
        if any(row.payload != canonical(asdict(pin)) for row in current[4:]):
            raise unavailable()
    return state


class CalendarWorkerInstance:
    """One live worker's veto against a joint rewind before the task sees a reply."""

    def __init__(self) -> None:
        """Create a new challenge in the final process, before independent approval."""
        self._pid = os.getpid()
        self._id = uuid4()
        self._lock = Lock()
        self._bound: tuple[str, str] | None = None

    @property
    def instance_id(self) -> UUID:
        """Return the public challenge only to the process that created it."""
        if self._pid != os.getpid():
            raise unavailable()
        return self._id

    def __getstate__(self) -> None:
        raise unavailable()

    def _bind(self, scope: CalendarRound, approval: str) -> None:
        if self.instance_id != scope.worker_instance_id:
            raise unavailable()
        with self._lock:
            if self._bound is None:
                self._bound = (approval, scope.prior_head)
            elif self._bound[0] != approval:
                raise unavailable()

    def _check(self, state: _History, approval: str, append: Entry | None = None) -> None:
        if self.instance_id != state.scope.worker_instance_id:
            raise unavailable()
        # Only the first four rows belong to this worker. Settlement is owned by the task.
        prior_count = len(state.rows) - len(state.current)
        prefix = state.rows[: prior_count + 4]
        with self._lock:
            if self._bound != (approval, history_head(prefix)):
                raise unavailable()
            if append is not None:
                if append.step >= 4:
                    raise unavailable()
                # Never roll back this expectation, even on an ambiguous first INSERT.
                self._bound = (approval, history_head((*state.rows, append)))


class CalendarCloseController:
    """Resolve only the original two approved slots. Never issue or refresh a lease."""

    def __init__(
        self,
        scope: CalendarRound,
        store: CalendarJournal,
        independent: CalendarJournal,
        *,
        clock: Callable[[], datetime],
        reopen_guard: Callable[[], CalendarRound],
        confirm_delivery: Callable[[CalendarPendingReadback], bool],
        confirm_no_reply: Callable[[CalendarBinding], bool],
        worker: CalendarWorkerInstance | None = None,
    ) -> None:
        if (
            len(
                {
                    scope.target.system_identifier,
                    store.identity.system_identifier,
                    independent.identity.system_identifier,
                }
            )
            != 3
        ):
            raise unavailable()
        self.scope = scope
        self._store = store
        self._independent = independent
        self._clock = clock
        self._confirm_delivery = confirm_delivery
        self._confirm_no_reply = confirm_no_reply
        self._guard = reopen_guard
        self._last = scope.cutoff
        self.approval = sha256(
            canonical((asdict(scope), asdict(store.identity), asdict(independent.identity))).encode(
                "ascii"
            )
        ).hexdigest()
        if worker is not None:
            if type(worker) is not CalendarWorkerInstance:
                raise unavailable()
            worker._bind(scope, self.approval)
        self._worker = worker
        self.witness = _Witness(self)

    def require_worker(self) -> None:
        """Prevent a task-side reader or a different process from issuing a grant."""
        if self._worker is None or self._worker.instance_id != self.scope.worker_instance_id:
            raise unavailable()

    def clock(self) -> datetime:
        """Use a shared monotonic lower bound for dispatch, independent reads and CAS."""
        return self._sample(self.scope.cutoff)

    def _sample(self, floor: datetime) -> datetime:
        if self._worker is not None:
            self.require_worker()
        at = self._clock()
        local = self.scope.cutoff.astimezone(SHANGHAI)
        if (
            not _utc(at)
            or not max(self._last, floor) <= at < self.scope.valid_until
            or at >= datetime.combine(local.date(), time(23), SHANGHAI)
        ):
            raise unavailable()
        self._last = at
        return at

    def _live(self, rows: tuple[Entry, ...]) -> datetime:
        floor = rows[-1].observed if rows else self.scope.cutoff
        self._sample(floor)
        fresh = self._guard()
        if type(fresh) is not CalendarRound or fresh != self.scope:
            raise unavailable()
        return self._sample(floor)

    @contextmanager
    def _locked(self, *, write: bool) -> Iterator[tuple[_History, Callable[[Entry], None]]]:
        if self._worker is not None:
            self.require_worker()
        with self._store.transaction(self.approval, write=write) as (left, write_left):
            with self._independent.transaction(self.approval, write=write) as (right, write_right):
                if left != right:
                    raise unavailable()
                state = _history(self.scope, self.approval, left)
                if self._worker is not None:
                    self._worker._check(state, self.approval)
                self._live(left)

                def append(row: Entry) -> None:
                    if write_left is None or write_right is None:
                        raise unavailable()
                    _history(self.scope, self.approval, (*left, row))
                    if row.step < 4:
                        self.require_worker()
                    if self._worker is not None:
                        self._worker._check(state, self.approval, row)
                    write_left(row)
                    write_right(row)
                    self._live((*left, row))

                yield state, append
            # Witness commits first. An ambiguous commit must leave a visible mismatch.
            self._live(left)

    def _read(self, length: int) -> _History:
        with self._locked(write=False) as (state, _):
            if len(state.current) != length:
                raise unavailable()
            return state

    def _require_delivery(self, state: _History) -> None:
        # A persisted on_commit notification alone cannot prove the original task got its reply.
        for n, binding in enumerate(self.scope.bindings):
            if len(state.current) >= 2 * n + 2:
                if self._confirm_delivery(state.record(n)) is not True:
                    raise unavailable()
            elif self._confirm_no_reply(binding) is not True:
                # Both journals may have regressed together. Never regrant a received slot.
                raise unavailable()

    def _append(
        self,
        step: int,
        expected: str,
        payload: str,
        *,
        key: CalendarClaim | None = None,
        pid: int | None = None,
    ) -> str:
        with self._locked(write=True) as (state, append):
            if len(state.current) != step or history_head(state.rows) != expected:
                raise unavailable()
            self._require_delivery(state)
            entry = Entry(
                len(state.rows) + 1,
                self.scope.bindings[0].day,
                step,
                self.approval,
                self._live(state.rows),
                key.request_id if key else None,
                key.binding.intent_sha256 if key else None,
                pid,
                payload,
            )
            append(entry)
            result = history_head((*state.rows, entry))
        return result

    def _next_slot(self, intent_sha256: str) -> tuple[int, CalendarBinding, _History]:
        if not _digest(intent_sha256):
            raise unavailable()
        n = 0 if intent_sha256 == self.scope.bindings[0].intent_sha256 else 1
        binding = self.scope.bindings[n]
        if binding.intent_sha256 != intent_sha256:
            raise unavailable()
        state = self._read(n * 2)
        self._require_delivery(state)
        if any(row.intent == intent_sha256 for row in state.rows):
            raise unavailable()
        return n, binding, state

    def next_task_binding(self, intent_sha256: str) -> CalendarBinding:
        """Resolve a task's next request without granting or debiting a slot."""
        if self._worker is not None:
            raise unavailable()
        _, binding, state = self._next_slot(intent_sha256)
        self._live(state.rows)
        return binding

    def require_unused_worker_round(self) -> None:
        """Reopen both leases and the original task's replies before serving the first slot."""
        self.require_worker()
        _, _, state = self._next_slot(self.scope.bindings[0].intent_sha256)
        self._live(state.rows)

    def __call__(
        self, *, actor_id: str, writer_pid: int, intent_sha256: str
    ) -> CalendarCaptureGrant:
        """Resolve the dedicated worker's authenticated publisher, PID and daily intent."""
        self.require_worker()
        s = self.scope
        if (
            actor_id != s.actor_id
            or type(actor_id) is not str
            or type(writer_pid) is not int
            or writer_pid <= 0
        ):
            raise unavailable()
        n, binding, state = self._next_slot(intent_sha256)
        slot = CalendarSlot(
            binding, actor_id, writer_pid, history_head(state.rows), _writer_target(s)
        )
        return CalendarCaptureGrant(slot, _Owner(self, slot, n), self.witness, self.clock)

    def pending_delivery(self, intent_sha256: str) -> CalendarPendingReadback:
        """Read the precise post-commit slot, without treating it as an HTTP receipt."""
        if not _digest(intent_sha256):
            raise unavailable()
        n = 0 if intent_sha256 == self.scope.bindings[0].intent_sha256 else 1
        if intent_sha256 != self.scope.bindings[n].intent_sha256:
            raise unavailable()
        state = self._read(2 * n + 2)
        if n and self._confirm_delivery(state.record(0)) is not True:
            raise unavailable()
        return state.record(n)

    def reopen(self) -> CalendarReadbackSeal:
        """Rebuild the exact pinned pair solely from the authenticated persisted history."""
        state = self._read(4)
        self._require_delivery(state)
        return state.seal()

    def _settle_once(self, pin: CalendarReadbackSeal) -> str:
        """Consume a single settlement attempt before committing the joint successor."""
        if self._worker is not None or self.reopen() != pin:
            raise unavailable()
        body = canonical(asdict(pin))
        prepared = self._append(4, pin.head_sha256, body)
        return self._finish_settlement(prepared, body)

    def _finish_settlement(self, prepared: str, body: str) -> str:
        return self._append(5, prepared, body)


@dataclass(frozen=True, slots=True)
class _Owner:
    controller: CalendarCloseController
    slot: CalendarSlot
    n: int

    def bind_once(self, key: CalendarClaim) -> CalendarClaim:
        """Commit the physical request before the transport receives its callback."""
        if type(key) is not CalendarClaim or key != _claim(self.slot.binding, key.request_id):
            raise unavailable()
        self.controller._append(
            2 * self.n,
            self.slot.head_sha256,
            canonical(asdict(key)),
            key=key,
            pid=self.slot.writer_pid,
        )
        return key

    def _current(self, key: CalendarClaim) -> CalendarDebit:
        debit = self.controller._read(2 * self.n + 1).debit(self.n)
        if debit.slot != self.slot or debit.key != key:
            raise unavailable()
        return debit

    def reopen(self, key: CalendarClaim) -> CalendarClaim:
        """Reject an absent, superseded or different debit at every transport fence."""
        return self._current(key).key

    def await_readback(self, record: CalendarPendingReadback) -> None:
        """Persist only the original commit callback, never infer it from business rows."""
        debit = self._current(record.key)
        ref = record.snapshot
        b = self.slot.binding
        if (ref.exchange, ref.coverage_start, ref.coverage_end) != (b.exchange, b.start, b.end):
            raise unavailable()
        self.controller._append(2 * self.n + 1, debit.head_sha256, _encode(record))


@dataclass(frozen=True, slots=True)
class _Witness:
    controller: CalendarCloseController

    def reopen_unused(self, slot: CalendarSlot) -> CalendarSlot:
        """Require the same unused controller grant at the original head."""
        current = self.controller(
            actor_id=slot.actor_id,
            writer_pid=slot.writer_pid,
            intent_sha256=slot.binding.intent_sha256,
        )
        if current.slot != slot:
            raise unavailable()
        return current.slot

    def reopen_debit(self, slot: CalendarSlot) -> CalendarDebit:
        """Read the exact persisted debit using independent read-only logins."""
        n = 0 if slot.binding.exchange == "SSE" else 1
        debit = self.controller._read(2 * n + 1).debit(n)
        if debit.slot != slot:
            raise unavailable()
        return debit

    def reopen_pending(self, debit: CalendarDebit) -> CalendarPendingReadback:
        """Reopen the full pending notification after the original debit."""
        n = 0 if debit.slot.binding.exchange == "SSE" else 1
        state = self.controller._read(2 * n + 2)
        if state.debit(n) != debit:
            raise unavailable()
        return state.record(n)

    def reopen(self) -> CalendarReadbackSeal:
        """Reconstruct the pending pair on fresh independent connections."""
        return self.controller._read(4).seal()

    def reopen_settlement(self, pin: CalendarReadbackSeal) -> str:
        """A prepared attempt alone must never be returned as a settled pair."""
        state = self.controller._read(6)
        if state.seal() != pin:
            raise unavailable()
        self.controller._require_delivery(state)
        # The archive is external. Recheck both journals and the lease after reopening it.
        if self.controller._read(6) != state:
            raise unavailable()
        return history_head(state.rows)
