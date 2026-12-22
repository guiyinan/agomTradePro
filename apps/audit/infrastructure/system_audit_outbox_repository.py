"""Closed-world claim repository for the system-audit transactional outbox.

The repository owns only outbox persistence and bounded claim-state changes.  It
does not publish to Data Center, Celery, Kafka, or any other runtime consumer.
Dispatch locks only its target rows, then validates a full committed snapshot
before mutation. Targeted enqueue paths use exact identity checks.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, cast
from uuid import UUID, uuid4

from django.db import IntegrityError, connections, transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.application.system_audit_composition import CanonicalSystemAuditPublishReceipt
from apps.audit.application.system_audit_outbox_dispatcher import SystemAuditOutboxClaimDTO
from apps.audit.application.system_audit_outbox_observability import (
    SystemAuditOutboxBacklogSnapshot,
)
from apps.audit.domain.system_audit_event import AuditScopeRef, JSONValue, SystemAuditEvent
from apps.audit.infrastructure.system_audit_delivery_recovery import MAX_ATTEMPTS, plan_dispatch
from apps.audit.infrastructure.system_audit_event_codec import decode, encode
from apps.audit.infrastructure.system_audit_outbox_models import (
    _UOW,
    SystemAuditOutboxModel,
    _activate_system_audit_outbox_uow,
    _claim_system_audit_outbox_batch_insert,
    _claim_system_audit_outbox_insert,
    _claim_system_audit_outbox_state_mutation,
)


class SystemAuditOutboxUnavailable(Exception):
    """The requested outbox row is absent or not claimable."""


class SystemAuditOutboxConflict(Exception):
    """A first-winner, claim-token, or state transition conflict occurred."""


class SystemAuditOutboxCorruption(Exception):
    """Persisted outbox state cannot be restored as one closed world."""


class SystemAuditOutboxClock(Protocol):
    """Authoritative clock for outbox mutation timestamps."""

    def now(self) -> datetime:
        """Return one timezone-aware timestamp."""


class DjangoSystemAuditOutboxClock:
    """Django timezone-backed clock used by a composition root."""

    def now(self) -> datetime:
        """Return the current timezone-aware timestamp."""

        return timezone.now()


@dataclass(frozen=True, slots=True)
class SystemAuditOutboxRecord:
    """Strictly restored outbox row and its immutable audit event."""

    outbox_id: UUID
    event: SystemAuditEvent
    status: str
    attempt_count: int
    available_at: datetime
    claimed_at: datetime | None
    claimed_by: str | None
    claim_token: str | None
    delivered_at: datetime | None
    last_error_code: str | None
    last_error_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class SystemAuditOutboxClaim(SystemAuditOutboxClaimDTO):
    """One claimed event handed to an injected publisher."""


class DjangoSystemAuditOutboxRepository:
    """Append-only outbox enqueue plus private claim-state transitions."""

    __slots__ = ("_clock", "_lease_duration", "_uow", "_using")

    def __init__(
        self,
        *,
        using: str = "default",
        clock: SystemAuditOutboxClock | None = None,
        lease_duration: timedelta = timedelta(minutes=5),
    ) -> None:
        if not isinstance(lease_duration, timedelta) or lease_duration <= timedelta(0):
            raise ValueError("lease_duration must be positive")
        self._using = using
        self._clock = clock or DjangoSystemAuditOutboxClock()
        self._lease_duration = lease_duration
        self._uow: object | None = None

    @property
    def database_alias(self) -> str:
        """Return the database alias used for claims and state transitions."""

        return self._using

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """Open one non-nested outbox unit of work."""

        if self._uow is not None or _UOW.get() is not None:
            raise SystemAuditOutboxConflict("system audit outbox UOW cannot be nested")
        token = object()
        self._uow = token
        try:
            with transaction.atomic(using=self._using), _activate_system_audit_outbox_uow(token):
                yield
        finally:
            self._uow = None

    @contextmanager
    def caller_owned_atomic(self) -> Iterator[None]:
        """Activate outbox append capability inside an outer transaction."""

        if self._uow is not None or _UOW.get() is not None:
            raise SystemAuditOutboxConflict("system audit outbox UOW cannot be nested")
        connection = connections[self._using]
        if not connection.in_atomic_block or connection.get_autocommit():
            raise SystemAuditOutboxConflict(
                "caller-owned outbox UOW requires an active transaction"
            )
        atomic_blocks = getattr(connection, "atomic_blocks", None)
        if not isinstance(atomic_blocks, list) or len(atomic_blocks) != 1:
            raise SystemAuditOutboxConflict(
                "caller-owned outbox UOW requires the outermost transaction"
            )
        token = object()
        self._uow = token
        try:
            with _activate_system_audit_outbox_uow(token):
                yield
        finally:
            self._uow = None

    def now(self) -> datetime:
        """Return an aware clock or fail closed."""

        value = self._clock.now()
        if value.tzinfo is None or value.utcoffset() is None:
            raise SystemAuditOutboxCorruption("system audit outbox clock is naive")
        return value

    def enqueue(
        self,
        event: SystemAuditEvent,
        *,
        available_at: datetime | None = None,
        created_at: datetime | None = None,
    ) -> SystemAuditOutboxRecord:
        """Insert one event, or return the exact idempotent first winner."""

        self._require_uow()
        try:
            event.validate_hashes()
        except (TypeError, ValueError) as error:
            raise SystemAuditOutboxCorruption("outbox event candidate is invalid") from error
        created = created_at or self.now()
        self._require_aware(created, "created_at")
        available = available_at or created
        self._require_aware(available, "available_at")
        if available < created:
            raise SystemAuditOutboxConflict("outbox availability precedes creation")

        matches = self._locked_identity_rows(event)
        self._state()
        if matches:
            existing = self._restore(matches[0])
            if len(matches) > 1 or existing.event != event:
                raise SystemAuditOutboxConflict("outbox identity already has another payload")
            return existing

        row, values = self._targeted_outbox_row(event, available_at=available, created_at=created)
        try:
            with transaction.atomic(using=self._using):
                with _claim_system_audit_outbox_insert(
                    token=self._require_uow_token(),
                    model_type=SystemAuditOutboxModel,
                    expected_values=values,
                ):
                    row.save(force_insert=True, using=self._using)
        except IntegrityError:
            winner = self._find_exact_identity(event)
            if winner is not None and winner.event == event:
                return winner
            raise SystemAuditOutboxConflict("outbox enqueue lost its first-winner race") from None
        return self._restore(row)

    def enqueue_targeted(
        self,
        event: SystemAuditEvent,
        *,
        available_at: datetime | None = None,
        created_at: datetime | None = None,
    ) -> SystemAuditOutboxRecord:
        """Enqueue one event with bounded identity reads for activation."""

        self._require_uow()
        try:
            event.validate_hashes()
        except (TypeError, ValueError) as error:
            raise SystemAuditOutboxCorruption("outbox event candidate is invalid") from error
        created = created_at or self.now()
        self._require_aware(created, "created_at")
        available = available_at or created
        self._require_aware(available, "available_at")
        if available < created:
            raise SystemAuditOutboxConflict("outbox availability precedes creation")
        matches = self._locked_identity_rows(event)
        if len(matches) > 1:
            raise SystemAuditOutboxConflict("outbox identities are bound to different rows")
        existing = self._restore(matches[0]) if matches else None
        return self.enqueue_targeted_prefetched(
            event,
            existing=existing,
            available_at=available,
            created_at=created,
        )

    def get_identity_winners_targeted(
        self,
        events: tuple[SystemAuditEvent, ...],
        *,
        lock: bool = True,
    ) -> dict[str, SystemAuditOutboxRecord]:
        """Validate exact winners, locking by default for write/replay callers."""

        if type(lock) is not bool:
            raise SystemAuditOutboxConflict("outbox winner lock mode is invalid")
        if not events or len({event.event_id for event in events}) != len(events):
            raise SystemAuditOutboxConflict("outbox event group identities are invalid")
        selector = Q()
        for event in events:
            selector |= Q(event_id=event.event_id) | Q(idempotency_key=event.idempotency_key)
        queryset = SystemAuditOutboxModel._default_manager.using(self._using)
        if lock:
            queryset = queryset.select_for_update()
        rows = tuple(queryset.filter(selector).order_by("created_at", "outbox_id"))
        winners: dict[str, SystemAuditOutboxRecord] = {}
        for row in rows:
            record = self._restore(row)
            matching = tuple(
                event
                for event in events
                if record.event.event_id == event.event_id
                or record.event.idempotency_key == event.idempotency_key
            )
            if len(matching) != 1:
                raise SystemAuditOutboxConflict("outbox group identity is ambiguous")
            event = matching[0]
            if event.event_id in winners:
                raise SystemAuditOutboxConflict("outbox identities are bound to different rows")
            if record.event != event:
                raise SystemAuditOutboxConflict("outbox identity already has another payload")
            winners[event.event_id] = record
        return winners

    def enqueue_targeted_prefetched(
        self,
        event: SystemAuditEvent,
        *,
        existing: SystemAuditOutboxRecord | None,
        available_at: datetime,
        created_at: datetime,
    ) -> SystemAuditOutboxRecord:
        """Insert after a caller-owned exact identity read, or replay its winner."""

        self._validate_targeted_enqueue(
            event,
            available_at=available_at,
            created_at=created_at,
        )
        if existing is not None:
            if existing.event != event:
                raise SystemAuditOutboxConflict("outbox identity already has another payload")
            return existing
        row, values = self._targeted_outbox_row(
            event,
            available_at=available_at,
            created_at=created_at,
        )
        try:
            with _claim_system_audit_outbox_insert(
                token=self._require_uow_token(),
                model_type=SystemAuditOutboxModel,
                expected_values=values,
            ):
                row.save(force_insert=True, using=self._using)
        except IntegrityError as error:
            raise SystemAuditOutboxConflict(
                "outbox targeted enqueue collided with another identity"
            ) from error
        return self._restore(row)

    def enqueue_group_targeted_prefetched(
        self,
        events: tuple[SystemAuditEvent, ...],
        *,
        existing: Mapping[str, SystemAuditOutboxRecord],
    ) -> tuple[SystemAuditOutboxRecord, ...]:
        """Enqueue one exact event group with one privately claimed insert."""

        if not events or len({event.event_id for event in events}) != len(events):
            raise SystemAuditOutboxConflict("outbox event group identities are invalid")
        resolved: list[SystemAuditOutboxRecord | None] = []
        new_rows: list[SystemAuditOutboxModel] = []
        new_values: list[Mapping[str, object]] = []
        for event in events:
            self._validate_targeted_enqueue(
                event,
                available_at=event.recorded_at,
                created_at=event.recorded_at,
            )
            winner = existing.get(event.event_id)
            if winner is not None and winner.event != event:
                raise SystemAuditOutboxConflict("outbox identity already has another payload")
            resolved.append(winner)
            if winner is None:
                row, values = self._targeted_outbox_row(
                    event,
                    available_at=event.recorded_at,
                    created_at=event.recorded_at,
                )
                new_rows.append(row)
                new_values.append(values)
        if new_rows:
            values_tuple = tuple(new_values)
            try:
                with _claim_system_audit_outbox_batch_insert(
                    token=self._require_uow_token(),
                    model_type=SystemAuditOutboxModel,
                    expected_values=values_tuple,
                ):
                    SystemAuditOutboxModel._default_manager.db_manager(
                        self._using
                    )._bulk_create_claimed(tuple(new_rows), values_tuple)
            except IntegrityError as error:
                raise SystemAuditOutboxConflict(
                    "outbox targeted group enqueue collided with another identity"
                ) from error
        restored_new = iter(self._restore(row) for row in new_rows)
        return tuple(item if item is not None else next(restored_new) for item in resolved)

    def _validate_targeted_enqueue(
        self,
        event: SystemAuditEvent,
        *,
        available_at: datetime,
        created_at: datetime,
    ) -> None:
        """Validate clocks and event hashes for one caller-serialized enqueue."""

        self._require_uow()
        try:
            event.validate_hashes()
        except (TypeError, ValueError) as error:
            raise SystemAuditOutboxCorruption("outbox event candidate is invalid") from error
        self._require_aware(created_at, "created_at")
        self._require_aware(available_at, "available_at")
        if available_at < created_at:
            raise SystemAuditOutboxConflict("outbox availability precedes creation")

    @staticmethod
    def _targeted_outbox_row(
        event: SystemAuditEvent,
        *,
        available_at: datetime,
        created_at: datetime,
    ) -> tuple[SystemAuditOutboxModel, Mapping[str, object]]:
        """Build one exact pending outbox row and its private claim values."""

        row = SystemAuditOutboxModel(
            outbox_id=uuid4(),
            event_id=event.event_id,
            idempotency_key=event.idempotency_key,
            payload=dict(encode(event)),
            payload_hash=event.content_hash,
            available_at=available_at,
            created_at=created_at,
            updated_at=created_at,
        )
        values: Mapping[str, object] = {
            "outbox_id": row.outbox_id,
            "event_id": row.event_id,
            "idempotency_key": row.idempotency_key,
            "payload": row.payload,
            "payload_hash": row.payload_hash,
            "status": row.status,
            "attempt_count": row.attempt_count,
            "available_at": row.available_at,
            "claimed_at": row.claimed_at,
            "claimed_by": row.claimed_by,
            "claim_token": row.claim_token,
            "delivered_at": row.delivered_at,
            "last_error_code": row.last_error_code,
            "last_error_at": row.last_error_at,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }
        return row, values

    def get_exact(self, *, outbox_id: UUID) -> SystemAuditOutboxRecord | None:
        """Restore one row after validating the entire outbox table."""

        state = self._state()
        matches = tuple(item for item in state if item.outbox_id == outbox_id)
        if len(matches) > 1:
            raise SystemAuditOutboxCorruption("outbox primary identity is ambiguous")
        return matches[0].record if matches else None

    def get_backlog_snapshot(self, *, as_of: datetime) -> SystemAuditOutboxBacklogSnapshot:
        """Aggregate a credential-free backlog view without changing state.

        The complete outbox is restored before aggregation, preserving the
        repository's closed-world corruption checks.  Pending and claimed
        rows form the recoverable backlog; failed and delivered rows remain
        visible as terminal counters but are not mixed into that backlog.
        """

        self._require_cutoff(as_of)
        state = self._state()
        for item in state:
            for field in (
                "created_at",
                "updated_at",
                "claimed_at",
                "delivered_at",
                "last_error_at",
            ):
                value = getattr(item, field)
                if value is not None and value > as_of:
                    raise SystemAuditOutboxCorruption(
                        f"outbox {field} is after backlog observation cutoff"
                    )
        pending = tuple(
            item for item in state if item.status == SystemAuditOutboxModel.STATUS_PENDING
        )
        claimed = tuple(
            item for item in state if item.status == SystemAuditOutboxModel.STATUS_CLAIMED
        )
        failed_count = sum(
            1 for item in state if item.status == SystemAuditOutboxModel.STATUS_FAILED
        )
        delivered_count = sum(
            1 for item in state if item.status == SystemAuditOutboxModel.STATUS_DELIVERED
        )
        expired_claimed_count = sum(
            1
            for item in claimed
            if item.claimed_at is not None and item.claimed_at + self._lease_duration <= as_of
        )
        backlog = pending + claimed
        oldest_backlog_at = min(
            (item.created_at for item in backlog),
            default=None,
        )
        oldest_claimed_at = min(
            (item.claimed_at for item in claimed if item.claimed_at is not None),
            default=None,
        )
        return SystemAuditOutboxBacklogSnapshot(
            as_of=as_of,
            pending_count=len(pending),
            due_pending_count=sum(1 for item in pending if item.available_at <= as_of),
            claimed_count=len(claimed),
            expired_claimed_count=expired_claimed_count,
            failed_count=failed_count,
            delivered_count=delivered_count,
            oldest_backlog_at=oldest_backlog_at,
            oldest_claimed_at=oldest_claimed_at,
        )

    def claim_due(
        self,
        *,
        worker_id: str,
        as_of: datetime,
        limit: int,
    ) -> tuple[SystemAuditOutboxClaim, ...]:
        """Atomically claim due rows and reclaim expired worker leases.

        A claimed row whose lease has expired is eligible for a new worker and
        receives a fresh token.  The previous token therefore cannot finalize
        the row after a worker timeout; the claim remains protected by the
        same row lock and private transition capability as a first claim.
        """

        self._require_uow()
        self._require_text(worker_id, "worker_id", max_length=128)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 0 < limit <= 100:
            raise SystemAuditOutboxConflict("outbox claim limit is outside 1..100")
        self._require_cutoff(as_of)
        due = Q(status=SystemAuditOutboxModel.STATUS_PENDING, available_at__lte=as_of)
        try:
            expiry_cutoff = as_of - self._lease_duration
        except OverflowError:
            pass  # No representable claim timestamp could have expired this early.
        else:
            due |= Q(status=SystemAuditOutboxModel.STATUS_CLAIMED, claimed_at__lte=expiry_cutoff)
        candidates = (
            SystemAuditOutboxModel.objects.using(self._using)
            .filter(due)
            .order_by("available_at", "created_at", "outbox_id")
        )
        skip_locked = connections[self._using].features.has_select_for_update_skip_locked
        rows = list(candidates.select_for_update(skip_locked=skip_locked)[:limit])
        if skip_locked and not rows:
            # All eligible rows may belong to transactions about to roll back.
            # Wait for their outcome before reporting that the queue is empty.
            rows = list(candidates.select_for_update()[:limit])
        self._state()
        return self._claim_rows(rows, worker_id, as_of, {})

    def claim_reconciled(
        self, *, worker_id: str, as_of: datetime, limit: int, scope: AuditScopeRef, sink_id: str
    ) -> tuple[SystemAuditOutboxClaim, ...]:
        """Claim a bounded batch with durable receipt and predecessor checks."""
        self._require_uow()
        self._require_text(worker_id, "worker_id", max_length=128)
        self._require_cutoff(as_of)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise SystemAuditOutboxConflict("invalid claim limit")
        records = tuple(r.record for r in self._state())
        rows, receipts = plan_dispatch(
            using=self._using,
            records=records,
            scope=scope,
            sink_id=sink_id,
            as_of=as_of,
            observed_at=self.now(),
            lease=self._lease_duration,
            limit=limit,
        )
        selected = {r.outbox_id for r in rows}
        unresolved = sum(
            1
            for r in records
            if r.status == SystemAuditOutboxModel.STATUS_FAILED
            and r.outbox_id not in selected
            and (r.event.scope == scope or r.event.scope is None)
        )
        return self._claim_rows(rows, worker_id, as_of, receipts, unresolved)

    def _claim_rows(
        self,
        rows: list[SystemAuditOutboxModel],
        worker_id: str,
        as_of: datetime,
        receipts: dict[str, CanonicalSystemAuditPublishReceipt],
        unresolved: int = 0,
    ) -> tuple[SystemAuditOutboxClaim, ...]:
        claims: list[SystemAuditOutboxClaim] = []
        for row in rows:
            item = self._restore(row)
            token = uuid4().hex
            row.last_error_at = None
            row.last_error_code = None
            row.status = SystemAuditOutboxModel.STATUS_CLAIMED
            row.attempt_count = item.attempt_count + 1
            row.claimed_at = as_of
            row.claimed_by = worker_id
            row.claim_token = token
            row.updated_at = as_of
            self._save_state(
                row,
                fields=(
                    "status",
                    "attempt_count",
                    "last_error_code",
                    "last_error_at",
                    "claimed_at",
                    "claimed_by",
                    "claim_token",
                    "updated_at",
                ),
            )
            claims.append(
                SystemAuditOutboxClaim(
                    outbox_id=item.outbox_id,
                    event=item.event,
                    worker_id=worker_id,
                    claim_token=token,
                    claimed_at=as_of,
                    attempt_count=item.attempt_count + 1,
                    prior_receipt=receipts.get(item.event.event_id),
                    unresolved_failed=unresolved,
                    exhausted=item.attempt_count >= MAX_ATTEMPTS
                    and item.event.event_id not in receipts,
                )
            )
        return tuple(claims)

    def mark_delivered(
        self,
        *,
        outbox_id: UUID,
        worker_id: str,
        claim_token: str,
        delivered_at: datetime,
    ) -> SystemAuditOutboxRecord:
        """Commit a claimed row as delivered with exact token ownership."""

        self._require_uow()
        self._require_claim_owner(worker_id, claim_token)
        self._require_cutoff(delivered_at)
        item = self._locked_item(outbox_id)
        self._require_claimed(item, worker_id, claim_token)
        if item.claimed_at is None or delivered_at < item.claimed_at:
            raise SystemAuditOutboxConflict("delivery clock precedes claim")
        return self._deliver(item, delivered_at)

    def mark_delivered_batch(
        self, *, claims: tuple[SystemAuditOutboxClaimDTO, ...], delivered_at: datetime
    ) -> None:
        """Complete verified receipts under ordered row locks and one complete snapshot."""

        for item in self._locked_batch(claims, delivered_at):
            self._deliver(item, delivered_at)

    def _locked_batch(
        self,
        claims: tuple[SystemAuditOutboxClaimDTO, ...],
        completed_at: datetime,
    ) -> tuple[_StateRow, ...]:
        self._require_uow()
        self._require_cutoff(completed_at)
        if not 1 <= len(claims) <= 100:
            raise SystemAuditOutboxConflict("outbox delivery batch is outside 1..100")
        by_id = {claim.outbox_id: claim for claim in claims}
        if len(by_id) != len(claims):
            raise SystemAuditOutboxConflict("duplicate outbox delivery claim")
        rows = list(
            SystemAuditOutboxModel.objects.using(self._using)
            .filter(pk__in=by_id)
            .order_by("available_at", "created_at", "outbox_id")
            .select_for_update()
        )
        if len(rows) != len(claims):
            raise SystemAuditOutboxUnavailable("outbox delivery row is absent")
        self._state()
        items = tuple(_StateRow(self._restore(row), row) for row in rows)
        for item in items:
            claim = by_id[item.outbox_id]
            self._require_claim_owner(claim.worker_id, claim.claim_token)
            self._require_claimed(item, claim.worker_id, claim.claim_token)
            if (
                item.claimed_at is None
                or completed_at < item.claimed_at
                or item.claimed_at != claim.claimed_at
                or item.attempt_count != claim.attempt_count
                or item.event.event_id != claim.event.event_id
                or item.event.event_version != claim.event.event_version
                or item.event.idempotency_key != claim.event.idempotency_key
                or item.event.content_hash != claim.event.content_hash
                or item.event.identity_hash != claim.event.identity_hash
            ):
                raise SystemAuditOutboxConflict("outbox delivery claim no longer matches")
        return items

    def mark_failed_stream(
        self, *, claims: tuple[SystemAuditOutboxClaimDTO, ...], error_code: str, failed_at: datetime
    ) -> None:
        """Fail one head and defer only its contiguous, unattempted suffix."""
        if error_code not in {"publisher_error", "publisher_contract_violation", "retry_exhausted"}:
            raise SystemAuditOutboxConflict("invalid stream failure")
        items = self._locked_batch(claims, failed_at)
        by_id = {item.outbox_id: item for item in items}
        ordered = [by_id[claim.outbox_id] for claim in claims]
        for prev, current in zip(ordered, ordered[1:], strict=False):
            if (
                current.event.stream_id != prev.event.stream_id
                or current.event.sequence_no != prev.event.sequence_no + 1
                or current.event.predecessor_hash != prev.event.content_hash
                or current.claimed_by != prev.claimed_by
                or current.claimed_at != prev.claimed_at
            ):
                raise SystemAuditOutboxConflict("invalid stream failure suffix")
        for i, item in enumerate(ordered):
            self._fail(item, error_code if i == 0 else "predecessor_unconfirmed", failed_at)

    def _deliver(self, item: _StateRow, delivered_at: datetime) -> SystemAuditOutboxRecord:
        row = item._row
        row.status = SystemAuditOutboxModel.STATUS_DELIVERED
        row.delivered_at = delivered_at
        row.updated_at = delivered_at
        self._save_state(row, fields=("status", "delivered_at", "updated_at"))
        return self._restore(row)

    def mark_failed(
        self,
        *,
        outbox_id: UUID,
        worker_id: str,
        claim_token: str,
        error_code: str,
        failed_at: datetime,
    ) -> SystemAuditOutboxRecord:
        """Commit a claimed row as terminal failed without leaking exception text."""

        self._require_uow()
        self._require_claim_owner(worker_id, claim_token)
        self._require_text(error_code, "error_code", max_length=128)
        self._require_cutoff(failed_at)
        item = self._locked_item(outbox_id)
        self._require_claimed(item, worker_id, claim_token)
        if item.claimed_at is None or failed_at < item.claimed_at:
            raise SystemAuditOutboxConflict("failure clock precedes claim")
        return self._fail(item, error_code, failed_at)

    def _fail(
        self, item: _StateRow, error_code: str, failed_at: datetime
    ) -> SystemAuditOutboxRecord:
        row = item._row
        row.status = SystemAuditOutboxModel.STATUS_FAILED
        if error_code in {"predecessor_unconfirmed", "retry_exhausted"}:
            # No publisher call took place for this reservation.
            row.attempt_count -= 1
        row.last_error_code = error_code
        row.last_error_at = failed_at
        row.updated_at = failed_at
        self._save_state(
            row,
            fields=("status", "attempt_count", "last_error_code", "last_error_at", "updated_at"),
        )
        return self._restore(row)

    def _save_state(self, row: SystemAuditOutboxModel, *, fields: tuple[str, ...]) -> None:
        """Persist one state transition through the model's private capability."""

        with _claim_system_audit_outbox_state_mutation(
            token=self._require_uow_token(),
            model_type=SystemAuditOutboxModel,
            outbox_id=row.outbox_id,
            fields=fields,
            expected_values={field: getattr(row, field) for field in fields},
        ):
            row.save(update_fields=fields, using=self._using)

    def _locked_identity_rows(self, event: SystemAuditEvent) -> tuple[SystemAuditOutboxModel, ...]:
        return tuple(
            SystemAuditOutboxModel._default_manager.using(self._using)
            .select_for_update()
            .filter(Q(event_id=event.event_id) | Q(idempotency_key=event.idempotency_key))
            .order_by("created_at", "outbox_id")[:2]
        )

    def _find_exact_identity(self, event: SystemAuditEvent) -> SystemAuditOutboxRecord | None:
        matches = self._locked_identity_rows(event)
        self._state()
        if len(matches) > 1:
            raise SystemAuditOutboxCorruption("outbox identity collision is ambiguous")
        return self._restore(matches[0]) if matches else None

    def _locked_item(self, outbox_id: UUID) -> _StateRow:
        row = (
            SystemAuditOutboxModel.objects.using(self._using)
            .select_for_update()
            .filter(pk=outbox_id)
            .first()
        )
        self._state()
        if row is None:
            raise SystemAuditOutboxUnavailable("outbox row is absent")
        return _StateRow(self._restore(row), row)

    def _state(self) -> tuple[_StateRow, ...]:
        rows = SystemAuditOutboxModel._default_manager.using(self._using)
        restored = tuple(_StateRow(self._restore(row), row) for row in rows.all())
        _validate_closed_world(restored)
        return restored

    def _restore(self, row: SystemAuditOutboxModel) -> SystemAuditOutboxRecord:
        try:
            payload = cast(Mapping[str, JSONValue], row.payload)
            # decode checks both event hashes and the exact canonical round trip.
            event = decode(payload)
        except (TypeError, ValueError) as error:
            raise SystemAuditOutboxCorruption(
                "outbox canonical payload cannot be restored"
            ) from error
        if (
            event.event_id != row.event_id
            or event.idempotency_key != row.idempotency_key
            or event.content_hash != row.payload_hash
        ):
            raise SystemAuditOutboxCorruption(
                "outbox identity or payload hash does not match event"
            )
        if row.updated_at < row.created_at:
            raise SystemAuditOutboxCorruption("outbox updated clock precedes created clock")
        for name in ("available_at", "created_at", "updated_at"):
            self._require_aware(getattr(row, name), name)
        for name in ("claimed_at", "delivered_at", "last_error_at"):
            value = getattr(row, name)
            if value is not None:
                self._require_aware(value, name)
        if row.available_at < row.created_at:
            raise SystemAuditOutboxCorruption("outbox available clock precedes created clock")
        if row.claimed_at is not None:
            if row.claimed_at < row.created_at:
                raise SystemAuditOutboxCorruption("outbox claim clock precedes created clock")
            if row.claimed_at > row.updated_at:
                raise SystemAuditOutboxCorruption("outbox claim clock exceeds updated clock")
        if row.delivered_at is not None:
            if row.claimed_at is None or row.delivered_at < row.claimed_at:
                raise SystemAuditOutboxCorruption("outbox delivery clock precedes claim clock")
            if row.delivered_at != row.updated_at:
                raise SystemAuditOutboxCorruption(
                    "outbox delivery clock does not equal updated clock"
                )
        if row.last_error_at is not None:
            if row.claimed_at is None or row.last_error_at < row.claimed_at:
                raise SystemAuditOutboxCorruption("outbox failure clock precedes claim clock")
            if row.last_error_at != row.updated_at:
                raise SystemAuditOutboxCorruption(
                    "outbox failure clock does not equal updated clock"
                )
        if row.status == SystemAuditOutboxModel.STATUS_PENDING:
            if (
                row.claimed_at is not None
                or row.claimed_by is not None
                or row.claim_token is not None
            ):
                raise SystemAuditOutboxCorruption("pending outbox row still has claim state")
            if row.delivered_at is not None or row.last_error_at is not None:
                raise SystemAuditOutboxCorruption("pending outbox row has terminal state")
            if row.last_error_code is not None:
                raise SystemAuditOutboxCorruption("pending outbox row has failure code")
            if row.updated_at != row.created_at:
                raise SystemAuditOutboxCorruption(
                    "pending outbox row updated clock does not equal created clock"
                )
        elif row.status == SystemAuditOutboxModel.STATUS_CLAIMED:
            if not row.claimed_at or not row.claimed_by or not row.claim_token:
                raise SystemAuditOutboxCorruption("claimed outbox row is missing claim state")
            if row.updated_at != row.claimed_at:
                raise SystemAuditOutboxCorruption(
                    "claimed outbox row updated clock does not equal claim clock"
                )
            if row.delivered_at is not None or row.last_error_at is not None:
                raise SystemAuditOutboxCorruption("claimed outbox row has terminal state")
            if row.last_error_code is not None:
                raise SystemAuditOutboxCorruption("claimed outbox row has failure code")
        elif row.status == SystemAuditOutboxModel.STATUS_DELIVERED:
            if (
                not row.claimed_at
                or not row.claimed_by
                or not row.claim_token
                or not row.delivered_at
            ):
                raise SystemAuditOutboxCorruption("delivered outbox row is missing terminal state")
            if row.last_error_at is not None or row.last_error_code is not None:
                raise SystemAuditOutboxCorruption("delivered outbox row has failure state")
        elif row.status == SystemAuditOutboxModel.STATUS_FAILED:
            if not row.claimed_at or not row.claimed_by or not row.claim_token:
                raise SystemAuditOutboxCorruption("failed outbox row is missing claim state")
            if not row.last_error_code or not row.last_error_at:
                raise SystemAuditOutboxCorruption("failed outbox row is missing failure state")
            if row.delivered_at is not None:
                raise SystemAuditOutboxCorruption("failed outbox row is already delivered")
        else:
            raise SystemAuditOutboxCorruption("outbox status is not canonical")
        return SystemAuditOutboxRecord(
            outbox_id=row.outbox_id,
            event=event,
            status=row.status,
            attempt_count=row.attempt_count,
            available_at=row.available_at,
            claimed_at=row.claimed_at,
            claimed_by=row.claimed_by,
            claim_token=row.claim_token,
            delivered_at=row.delivered_at,
            last_error_code=row.last_error_code,
            last_error_at=row.last_error_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def _require_claimed(self, item: _StateRow, worker_id: str, claim_token: str) -> None:
        if item.status != SystemAuditOutboxModel.STATUS_CLAIMED:
            raise SystemAuditOutboxConflict("outbox row is no longer claimed")
        if item.claimed_by != worker_id or item.claim_token != claim_token:
            raise SystemAuditOutboxConflict("outbox claim token does not belong to worker")

    def _require_uow(self) -> None:
        if self._uow is None or _UOW.get() is not self._uow:
            raise SystemAuditOutboxConflict("outbox mutation requires repository.atomic()")

    def _require_uow_token(self) -> object:
        self._require_uow()
        assert self._uow is not None
        return self._uow

    def _require_cutoff(self, value: datetime) -> None:
        self._require_aware(value, "as_of")
        if value > self.now():
            raise SystemAuditOutboxUnavailable("future outbox cutoff is forbidden")

    @staticmethod
    def _require_aware(value: datetime, field: str) -> None:
        if value.tzinfo is None or value.utcoffset() is None:
            raise SystemAuditOutboxCorruption(f"outbox {field} is naive")

    @staticmethod
    def _require_text(value: str, field: str, *, max_length: int) -> None:
        if not isinstance(value, str) or not value or len(value) > max_length:
            raise SystemAuditOutboxConflict(f"outbox {field} is invalid")

    @staticmethod
    def _require_claim_owner(worker_id: str, claim_token: str) -> None:
        if not isinstance(worker_id, str) or not worker_id:
            raise SystemAuditOutboxConflict("outbox worker id is invalid")
        if not isinstance(claim_token, str) or not claim_token:
            raise SystemAuditOutboxConflict("outbox claim token is invalid")


@dataclass(frozen=True, slots=True)
class _StateRow:
    record: SystemAuditOutboxRecord
    _row: SystemAuditOutboxModel

    @property
    def outbox_id(self) -> UUID:
        return self.record.outbox_id

    @property
    def event(self) -> SystemAuditEvent:
        return self.record.event

    @property
    def status(self) -> str:
        return self.record.status

    @property
    def attempt_count(self) -> int:
        return self.record.attempt_count

    @property
    def available_at(self) -> datetime:
        return self.record.available_at

    @property
    def claimed_at(self) -> datetime | None:
        return self.record.claimed_at

    @property
    def claimed_by(self) -> str | None:
        return self.record.claimed_by

    @property
    def claim_token(self) -> str | None:
        return self.record.claim_token

    @property
    def delivered_at(self) -> datetime | None:
        return self.record.delivered_at

    @property
    def last_error_code(self) -> str | None:
        return self.record.last_error_code

    @property
    def last_error_at(self) -> datetime | None:
        return self.record.last_error_at

    @property
    def created_at(self) -> datetime:
        return self.record.created_at

    @property
    def updated_at(self) -> datetime:
        return self.record.updated_at


def _validate_closed_world(state: tuple[_StateRow, ...]) -> None:
    """Reject duplicate identities and impossible claim-state combinations."""

    event_ids: set[str] = set()
    idempotency_keys: set[str] = set()
    for item in state:
        if item.event.event_id in event_ids:
            raise SystemAuditOutboxCorruption("outbox event identity is duplicated")
        if item.event.idempotency_key in idempotency_keys:
            raise SystemAuditOutboxCorruption("outbox idempotency key is duplicated")
        event_ids.add(item.event.event_id)
        idempotency_keys.add(item.event.idempotency_key)
        if item.updated_at < item.created_at:
            raise SystemAuditOutboxCorruption("outbox clock order is invalid")


__all__ = [
    "DjangoSystemAuditOutboxClock",
    "DjangoSystemAuditOutboxRepository",
    "SystemAuditOutboxClaim",
    "SystemAuditOutboxClock",
    "SystemAuditOutboxConflict",
    "SystemAuditOutboxCorruption",
    "SystemAuditOutboxRecord",
    "SystemAuditOutboxUnavailable",
]
