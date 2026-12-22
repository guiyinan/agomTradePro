"""Exact local receipt reconciliation for bounded, ordered outbox dispatch."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.db import connections
from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.fields.json import KeyTextTransform
from django.db.models.lookups import IsNull

from apps.audit.application.system_audit_composition import (
    CanonicalSystemAuditPublishReceipt,
    SystemAuditPublisherContractViolation,
)
from apps.audit.application.system_audit_outbox_dispatcher import (
    SystemAuditOutboxDispatchUnavailable,
)
from apps.audit.domain.calendar_publication_audit import (
    CALENDAR_PUBLICATION_BLOCKED_EVENT,
    CALENDAR_PUBLICATION_PUBLISHED_EVENT,
    validate_calendar_publication_event,
)
from apps.audit.domain.price_limit_publication_audit import (
    PRICE_LIMIT_PUBLICATION_PUBLISHED_EVENT,
    PRICE_LIMIT_PUBLICATION_ROLLED_BACK_EVENT,
    validate_price_limit_publication_event,
)
from apps.audit.domain.system_audit_event import AuditScopeRef, AuditWritePolicy, SystemAuditEvent
from apps.audit.infrastructure.system_audit_delivery_receipt import (
    DjangoSystemAuditDeliveryReceiptPublisher as Publisher,
)
from apps.audit.infrastructure.system_audit_delivery_receipt import (
    SystemAuditDeliveryReceiptModel,
)
from apps.audit.infrastructure.system_audit_models import SystemAuditEventModel
from apps.audit.infrastructure.system_audit_outbox_models import SystemAuditOutboxModel as Box
from apps.audit.infrastructure.system_audit_repository import (
    DjangoSystemAuditEventRepository,
    event_projection,
)

if TYPE_CHECKING:
    from apps.audit.infrastructure.system_audit_outbox_repository import SystemAuditOutboxRecord

MAX_ATTEMPTS = 3
RETRY_DELAY = timedelta(minutes=5)


def _gap(reason: str) -> SystemAuditOutboxDispatchUnavailable:
    return SystemAuditOutboxDispatchUnavailable(
        "delivery requires reconciliation", reason_code=reason
    )


def _receipts(
    using: str, records: tuple[SystemAuditOutboxRecord, ...], as_of: datetime, observed_at: datetime
) -> dict[str, CanonicalSystemAuditPublishReceipt]:
    expected = {item.event.event_id: item.event for item in records}
    ledger = DjangoSystemAuditEventRepository(using=using)
    publisher = Publisher(using=using)
    # Compare committed payloads in SQL, without rehydrating every delivered
    # ledger event and receipt into a second and third Python snapshot.
    ledger_rows = SystemAuditEventModel.objects.using(using)
    receipt_rows = SystemAuditDeliveryReceiptModel.objects.using(using)
    delivered = Box.objects.using(using).filter(status=Box.STATUS_DELIVERED)
    same = {
        "event_id": OuterRef("event_id"),
        "canonical_payload": OuterRef("payload"),
        "content_hash": OuterRef("payload_hash"),
        "idempotency_key": OuterRef("idempotency_key"),
    }
    # Drive the reverse check from the ledger. A missing tail leaves no
    # successor or receipt to expose the gap in an outbox-only walk.
    linked = Box.objects.using(using).filter(event_id=OuterRef("event_id"))
    policy = AuditWritePolicy.TRANSACTIONAL_OUTBOX.value
    if (
        ledger_rows.filter(~Exists(linked))
        .filter(Q(write_policy=policy) | Q(canonical_payload__write_policy=policy))
        .exists()
    ):
        raise _gap("delivery_outbox_missing")
    matching_ledger = ledger_rows.filter(
        **same,
        event_version=KeyTextTransform("event_version", "canonical_payload"),
        write_policy=KeyTextTransform("write_policy", "canonical_payload"),
    )
    # Keep correlated equality checks on the keyed row, avoiding a wide
    # pairwise JSON comparison when an anti-join estimates too few matches.
    match_id = matching_ledger.order_by().values("event_id")[:1]
    if delivered.filter(IsNull(Subquery(match_id), True)).exists():
        raise _gap("delivery_ledger_mismatch")
    receipt_id = (
        receipt_rows.filter(**same, sink_id=Publisher.SINK_ID).order_by().values("event_id")[:1]
    )
    if delivered.filter(IsNull(Subquery(receipt_id), True)).exists():
        raise _gap("delivery_receipt_missing")
    outstanding = {r.event.event_id for r in records if r.status != Box.STATUS_DELIVERED}
    # Archive restore checks the projections too. Reuse the decoded Outbox snapshot
    # and stream only those columns; the large canonical payload was compared in SQL.
    completed = expected.keys() - outstanding
    if completed:
        history = ledger_rows.filter(event_id__in=delivered.values("event_id")).order_by()
        for source_row in history.defer("canonical_payload").iterator(chunk_size=256):
            if source_row.event_id in outstanding:
                # Another worker finalized it after our snapshot. The full restore
                # below still validates every row outstanding at snapshot time.
                continue
            if source_row.event_id not in completed:
                raise _gap("delivery_ledger_mismatch")
            columns = event_projection(expected[source_row.event_id])
            if any(getattr(source_row, key) != value for key, value in columns.items()):
                raise _gap("delivery_ledger_mismatch")
            completed.remove(source_row.event_id)
        if completed:
            raise _gap("delivery_ledger_mismatch")
    seen: set[str] = set()
    for source in ledger_rows.filter(event_id__in=outstanding).iterator():
        event = ledger._restore(source)
        if event != expected[event.event_id] or event.event_id in seen:
            raise _gap("delivery_ledger_mismatch")
        seen.add(event.event_id)
    if seen != outstanding:
        raise _gap("delivery_ledger_missing")
    result: dict[str, CanonicalSystemAuditPublishReceipt] = {}
    # A completed receipt may legitimately postdate a historical scheduling
    # cutoff. Compare against the trusted repository clock for completed rows.
    for row in receipt_rows.defer("canonical_payload").iterator():
        original = expected.get(row.event_id)
        if original is None or row.event_id in result:
            raise _gap("delivery_receipt_orphan")
        if row.event_id not in outstanding:
            if row.published_at > observed_at:
                raise _gap("delivery_receipt_clock")
            if (
                row.delivery_id != publisher._delivery_id(original)
                or row.published_at < original.recorded_at
                or row.sink_id != Publisher.SINK_ID
                or row.event_version != original.event_version
                or row.identity_hash != original.identity_hash
                or row.content_hash != original.content_hash
                or row.stream_id != original.stream_id
                or row.sequence_no != original.sequence_no
                or row.predecessor_hash != original.predecessor_hash
                or row.idempotency_key != original.idempotency_key
            ):
                raise _gap("delivery_receipt_mismatch")
            continue
        try:
            publisher._validate_row(row, original, publisher._delivery_id(original))
        except SystemAuditPublisherContractViolation:
            raise _gap("delivery_receipt_mismatch") from None
        if row.published_at > as_of:
            raise _gap("delivery_receipt_clock")
        result[row.event_id] = publisher._receipt(row)
    return result


def _authorized(event: SystemAuditEvent, scope: AuditScopeRef) -> bool:
    if event.scope is not None:
        return event.scope == scope
    # Only the two closed, explicitly registered unscoped families qualify.
    try:
        if event.event_type in {
            CALENDAR_PUBLICATION_PUBLISHED_EVENT,
            CALENDAR_PUBLICATION_BLOCKED_EVENT,
        }:
            validate_calendar_publication_event(event)
        elif event.event_type in {
            PRICE_LIMIT_PUBLICATION_PUBLISHED_EVENT,
            PRICE_LIMIT_PUBLICATION_ROLLED_BACK_EVENT,
        }:
            validate_price_limit_publication_event(event)
        else:
            return False
    except (AttributeError, TypeError, ValueError):
        return False
    return True


def plan_dispatch(
    *,
    using: str,
    records: tuple[SystemAuditOutboxRecord, ...],
    scope: AuditScopeRef,
    sink_id: str,
    as_of: datetime,
    observed_at: datetime,
    lease: timedelta,
    limit: int,
) -> tuple[list[Box], dict[str, CanonicalSystemAuditPublishReceipt]]:
    """Lock eligible rows in stream order and reject ambiguous preservation evidence."""
    if sink_id != Publisher.SINK_ID:
        raise _gap("delivery_sink_mismatch")
    receipts = _receipts(using, records, as_of, observed_at)
    heads: dict[str, SystemAuditOutboxRecord] = {}
    ready: set[str] = set()
    rows: list[Box] = []
    blocked: set[str] = set()
    # Keep a stream together even if two entries have identical availability times.
    first: dict[str, datetime] = {}
    for item in records:
        if item.status != Box.STATUS_DELIVERED:
            first[item.event.stream_id] = min(
                first.get(item.event.stream_id, item.available_at), item.available_at
            )
    ordered = sorted(
        records,
        key=lambda r: (first.get(r.event.stream_id, as_of), r.event.stream_id, r.event.sequence_no),
    )
    for item in ordered:
        e = item.event
        prev = heads.get(e.stream_id)
        heads[e.stream_id] = item
        if (prev is None and e.sequence_no != 1) or (
            prev is not None
            and (
                prev.event.content_hash != e.predecessor_hash
                or prev.event.sequence_no + 1 != e.sequence_no
            )
        ):
            raise _gap("delivery_predecessor_missing")
        if prev is not None and prev.event.content_hash not in ready:
            continue
        if item.status == Box.STATUS_DELIVERED:
            ready.add(e.content_hash)
            continue
        if not _authorized(e, scope):
            blocked.add("delivery_scope_mismatch")
            continue
        if item.updated_at > as_of or item.available_at > as_of:
            continue
        receipt = receipts.get(e.event_id)
        if item.status == Box.STATUS_CLAIMED and (
            item.claimed_at is None or as_of - item.claimed_at < lease
        ):
            continue
        if item.status == Box.STATUS_FAILED:
            if item.last_error_code == "retry_exhausted":
                blocked.add("delivery_retry_exhausted")
                continue
            if item.last_error_code not in {"publisher_error", "predecessor_unconfirmed"}:
                blocked.add("delivery_manual_review")
                continue
            if not receipt and item.attempt_count >= MAX_ATTEMPTS:
                blocked.add("delivery_retry_exhausted")
                continue
            if item.last_error_at is None or as_of - item.last_error_at < RETRY_DELAY:
                blocked.add("delivery_retry_wait")
                continue
        locked = (
            Box.objects.using(using)
            .select_for_update(
                skip_locked=connections[using].features.has_select_for_update_skip_locked
            )
            .filter(
                pk=item.outbox_id,
                status=item.status,
                attempt_count=item.attempt_count,
                updated_at=item.updated_at,
                claim_token=item.claim_token,
            )
            .first()
        )
        if locked is None:
            continue
        rows.append(locked)
        ready.add(e.content_hash)
        if len(rows) >= limit:
            break
    if not rows:
        # A later stream waiting for retry or outside the current scope
        # must not downgrade a terminal failure to a non-alerting poll.
        for reason in (
            "delivery_manual_review",
            "delivery_retry_exhausted",
            "delivery_scope_mismatch",
            "delivery_retry_wait",
        ):
            if reason in blocked:
                raise _gap(reason)
    return rows, receipts
