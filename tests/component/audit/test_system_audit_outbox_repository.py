from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.settings_audit_system_event")

import django

django.setup()

import pytest
from django.db import connection

from apps.audit.domain.system_audit_event import SystemAuditEvent
from apps.audit.infrastructure.system_audit_outbox_models import SystemAuditOutboxModel
from apps.audit.infrastructure.system_audit_outbox_repository import (
    DjangoSystemAuditOutboxRepository,
    SystemAuditOutboxConflict,
    SystemAuditOutboxCorruption,
)
from tests.support.isolated_schema import isolated_schema
from tests.unit.audit.test_system_audit_event import make_event

pytestmark = pytest.mark.django_db(transaction=True)

NOW = datetime(2026, 8, 14, 12, 0, 0, 123456, tzinfo=UTC)
LATER = NOW + timedelta(minutes=1)


class FixedClock:
    """Deterministic aware clock for SQLite structural evidence."""

    def now(self) -> datetime:
        return NOW + timedelta(days=1)


@pytest.fixture(scope="module", autouse=True)
def _outbox_table(django_db_setup: object, django_db_blocker: object) -> Iterator[None]:
    """Bind schema creation and row cleanup to the pytest-owned database."""
    with django_db_blocker.unblock():  # type: ignore[attr-defined]
        with isolated_schema((SystemAuditOutboxModel,)):
            yield


@pytest.fixture(autouse=True)
def _clear_outbox(django_db_blocker: object) -> Iterator[None]:
    with django_db_blocker.unblock():  # type: ignore[attr-defined]
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_system_outbox")
        yield


def _repository() -> DjangoSystemAuditOutboxRepository:
    return DjangoSystemAuditOutboxRepository(clock=FixedClock())


def test_enqueue_claim_deliver_and_exact_replay() -> None:
    repository = _repository()
    event = make_event()
    with repository.atomic():
        first = repository.enqueue(event, created_at=NOW, available_at=NOW)
    with repository.atomic():
        replay = repository.enqueue(event, created_at=NOW, available_at=NOW)
    assert replay == first
    with repository.atomic():
        claims = repository.claim_due(worker_id="worker-1", as_of=LATER, limit=10)
    assert len(claims) == 1
    claim = claims[0]
    assert claim.outbox_id == UUID(str(first.outbox_id))
    with repository.atomic():
        delivered = repository.mark_delivered(
            outbox_id=claim.outbox_id,
            worker_id=claim.worker_id,
            claim_token=claim.claim_token,
            delivered_at=LATER,
        )
    assert delivered.status == SystemAuditOutboxModel.STATUS_DELIVERED
    assert repository.get_exact(outbox_id=claim.outbox_id) == delivered


def test_claim_token_and_state_transitions_fail_closed() -> None:
    repository = _repository()
    event = make_event()
    with repository.atomic():
        record = repository.enqueue(event, created_at=NOW, available_at=NOW)
        claim = repository.claim_due(worker_id="worker-1", as_of=LATER, limit=1)[0]
        with pytest.raises(SystemAuditOutboxConflict, match="token"):
            repository.mark_delivered(
                outbox_id=claim.outbox_id,
                worker_id="other-worker",
                claim_token=claim.claim_token,
                delivered_at=LATER,
            )
        failed = repository.mark_failed(
            outbox_id=claim.outbox_id,
            worker_id="worker-1",
            claim_token=claim.claim_token,
            error_code="publisher_error",
            failed_at=LATER,
        )
    assert failed.status == SystemAuditOutboxModel.STATUS_FAILED
    assert failed.last_error_code == "publisher_error"
    assert record.status == SystemAuditOutboxModel.STATUS_PENDING


def test_expired_claim_is_reclaimed_with_new_token_and_attempt() -> None:
    repository = _repository()
    event = make_event()
    with repository.atomic():
        repository.enqueue(event, created_at=NOW, available_at=NOW)
        first_claim = repository.claim_due(worker_id="worker-1", as_of=LATER, limit=1)[0]

    lease_expiry = LATER + timedelta(minutes=5)
    with repository.atomic():
        assert (
            repository.claim_due(
                worker_id="worker-2",
                as_of=lease_expiry - timedelta(seconds=1),
                limit=1,
            )
            == ()
        )
        reclaimed = repository.claim_due(
            worker_id="worker-2",
            as_of=lease_expiry,
            limit=1,
        )[0]
        assert reclaimed.outbox_id == first_claim.outbox_id
        assert reclaimed.claim_token != first_claim.claim_token
        assert reclaimed.attempt_count == first_claim.attempt_count + 1
        with pytest.raises(SystemAuditOutboxConflict, match="token"):
            repository.mark_delivered(
                outbox_id=first_claim.outbox_id,
                worker_id=first_claim.worker_id,
                claim_token=first_claim.claim_token,
                delivered_at=lease_expiry,
            )
        delivered = repository.mark_delivered(
            outbox_id=reclaimed.outbox_id,
            worker_id=reclaimed.worker_id,
            claim_token=reclaimed.claim_token,
            delivered_at=lease_expiry,
        )
    assert delivered.status == SystemAuditOutboxModel.STATUS_DELIVERED
    assert delivered.attempt_count == 2


def test_restore_revalidates_each_event_once_per_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every snapshot must check all payloads without rehashing a restored row."""

    repository = _repository()
    with repository.atomic():
        target = repository.enqueue(make_event(), created_at=NOW, available_at=NOW)
        other = repository.enqueue(
            make_event(event_id="other-event", idempotency_key="fetch:other"),
            created_at=NOW,
            available_at=NOW,
        )

    verified: list[str] = []
    original = SystemAuditEvent.validate_hashes

    def verify(event: SystemAuditEvent) -> None:
        verified.append(event.event_id)
        original(event)

    monkeypatch.setattr(SystemAuditEvent, "validate_hashes", verify)
    for _ in range(2):
        verified.clear()
        assert repository.get_exact(outbox_id=target.outbox_id) == target
        assert sorted(verified) == sorted([target.event.event_id, other.event.event_id])


@pytest.mark.parametrize("field", ["identity_hash", "content_hash", "scope"])
def test_claim_checks_unrelated_event_hashes_and_exact_encoding(field: str) -> None:
    """A forged digest or a noncanonical null scope must block an unrelated claim."""

    repository = _repository()
    with repository.atomic():
        target = repository.enqueue(make_event(), created_at=NOW, available_at=NOW)
        other = repository.enqueue(
            make_event(event_id="other-event", idempotency_key="fetch:other", scope=None),
            created_at=NOW,
            available_at=LATER + timedelta(hours=1),
        )
    payload = dict(other.event.to_payload())
    assert "scope" not in payload
    payload[field] = None if field == "scope" else "0" * 64
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox SET payload = %s WHERE outbox_id = %s",
            [json.dumps(payload), other.outbox_id.hex],
        )
    with pytest.raises(SystemAuditOutboxCorruption, match="canonical payload"), repository.atomic():
        repository.claim_due(worker_id="worker-1", as_of=LATER, limit=1)
    assert SystemAuditOutboxModel.objects.get(pk=target.outbox_id).attempt_count == 0


def test_full_table_restore_rejects_payload_tamper() -> None:
    repository = _repository()
    event = make_event()
    with repository.atomic():
        record = repository.enqueue(event, created_at=NOW, available_at=NOW)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox SET payload = %s WHERE outbox_id = %s",
            ['{"event_id":"tampered"}', record.outbox_id.hex],
        )
    with pytest.raises(SystemAuditOutboxCorruption, match="canonical payload"):
        repository.get_exact(outbox_id=record.outbox_id)


@pytest.mark.parametrize("operation", ["enqueue", "claim", "deliver", "fail"])
def test_strict_writes_reject_corrupt_unrelated_row_before_mutation(operation: str) -> None:
    repository = _repository()
    with repository.atomic():
        target = repository.enqueue(make_event(), created_at=NOW, available_at=NOW)
        other = repository.enqueue(
            make_event(event_id="other-event", idempotency_key="fetch:other"),
            created_at=NOW,
            available_at=LATER + timedelta(hours=1),
        )
        claims = (
            repository.claim_due(worker_id="first", as_of=LATER, limit=1)
            if operation in {"deliver", "fail"}
            else ()
        )
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox SET payload_hash = %s WHERE outbox_id = %s",
            ["0" * 64, other.outbox_id.hex],
        )

    with pytest.raises(SystemAuditOutboxCorruption, match="payload hash"), repository.atomic():
        if operation == "enqueue":
            repository.enqueue(make_event(), created_at=NOW, available_at=NOW)
        elif operation == "claim":
            repository.claim_due(worker_id="first", as_of=LATER, limit=1)
        elif operation == "deliver":
            repository.mark_delivered(
                outbox_id=target.outbox_id,
                worker_id="first",
                claim_token=claims[0].claim_token,
                delivered_at=LATER,
            )
        else:
            repository.mark_failed(
                outbox_id=target.outbox_id,
                worker_id="first",
                claim_token=claims[0].claim_token,
                error_code="publisher_error",
                failed_at=LATER,
            )

    row = SystemAuditOutboxModel.objects.get(pk=target.outbox_id)
    assert row.status == ("claimed" if claims else "pending")
    assert row.attempt_count == len(claims)


def test_full_table_restore_rejects_available_before_created_tamper() -> None:
    repository = _repository()
    with repository.atomic():
        record = repository.enqueue(event=make_event(), created_at=NOW, available_at=NOW)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox SET available_at = %s WHERE outbox_id = %s",
            [NOW - timedelta(seconds=1), record.outbox_id.hex],
        )
    with pytest.raises(SystemAuditOutboxCorruption, match="available clock"):
        repository.get_exact(outbox_id=record.outbox_id)


def test_full_table_restore_rejects_claim_clock_before_created_tamper() -> None:
    repository = _repository()
    with repository.atomic():
        record = repository.enqueue(event=make_event(), created_at=NOW, available_at=NOW)
        claim = repository.claim_due(worker_id="worker-1", as_of=LATER, limit=1)[0]
    tampered = NOW - timedelta(seconds=1)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox "
            "SET claimed_at = %s, updated_at = %s WHERE outbox_id = %s",
            [tampered, LATER, record.outbox_id.hex],
        )
    assert claim.outbox_id == record.outbox_id
    with pytest.raises(SystemAuditOutboxCorruption, match="claim clock"):
        repository.get_exact(outbox_id=record.outbox_id)


def test_full_table_restore_rejects_terminal_clock_before_claim_tamper() -> None:
    repository = _repository()
    delivered_event = make_event(
        event_id="evt-delivery-clock", idempotency_key="fetch:delivery-clock"
    )
    failed_event = make_event(event_id="evt-failure-clock", idempotency_key="fetch:failure-clock")
    with repository.atomic():
        delivered_record = repository.enqueue(
            event=delivered_event, created_at=NOW, available_at=NOW
        )
        delivered_claim = repository.claim_due(worker_id="worker-delivery", as_of=LATER, limit=1)[0]
        repository.mark_delivered(
            outbox_id=delivered_claim.outbox_id,
            worker_id=delivered_claim.worker_id,
            claim_token=delivered_claim.claim_token,
            delivered_at=LATER,
        )
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox "
            "SET delivered_at = %s, updated_at = %s WHERE outbox_id = %s",
            [NOW, LATER, delivered_record.outbox_id.hex],
        )
    with pytest.raises(SystemAuditOutboxCorruption, match="delivery clock"):
        repository.get_exact(outbox_id=delivered_record.outbox_id)

    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM audit_system_outbox")
    with repository.atomic():
        failed_record = repository.enqueue(event=failed_event, created_at=NOW, available_at=NOW)
        failed_claim = repository.claim_due(worker_id="worker-failure", as_of=LATER, limit=1)[0]
        repository.mark_failed(
            outbox_id=failed_claim.outbox_id,
            worker_id=failed_claim.worker_id,
            claim_token=failed_claim.claim_token,
            error_code="publisher_error",
            failed_at=LATER,
        )
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox "
            "SET last_error_at = %s, updated_at = %s WHERE outbox_id = %s",
            [NOW, LATER, failed_record.outbox_id.hex],
        )
    with pytest.raises(SystemAuditOutboxCorruption, match="failure clock"):
        repository.get_exact(outbox_id=failed_record.outbox_id)


def test_full_table_restore_rejects_terminal_state_left_on_pending_row() -> None:
    repository = _repository()
    with repository.atomic():
        record = repository.enqueue(event=make_event(), created_at=NOW, available_at=NOW)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox SET last_error_code = %s " "WHERE outbox_id = %s",
            ["publisher_error", record.outbox_id.hex],
        )
    with pytest.raises(SystemAuditOutboxCorruption, match="terminal state|failure code"):
        repository.get_exact(outbox_id=record.outbox_id)


def test_full_table_restore_rejects_pending_updated_clock_tamper() -> None:
    repository = _repository()
    with repository.atomic():
        record = repository.enqueue(event=make_event(), created_at=NOW, available_at=NOW)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox SET updated_at = %s WHERE outbox_id = %s",
            [LATER, record.outbox_id.hex],
        )
    with pytest.raises(SystemAuditOutboxCorruption, match="updated clock"):
        repository.get_exact(outbox_id=record.outbox_id)


def test_private_uow_and_invalid_claim_limit_are_enforced() -> None:
    repository = _repository()
    with pytest.raises(SystemAuditOutboxConflict, match="atomic"):
        repository.enqueue(make_event())
    with repository.atomic():
        repository.enqueue(make_event(), created_at=NOW, available_at=NOW)
        with pytest.raises(SystemAuditOutboxConflict, match="limit"):
            repository.claim_due(worker_id="worker-1", as_of=LATER, limit=0)
        with pytest.raises(SystemAuditOutboxConflict, match="nested"):
            with repository.atomic():
                pass


def test_backlog_snapshot_aggregates_recovery_states_without_mutating_rows() -> None:
    repository = _repository()
    pending_event = make_event(event_id="evt-pending", idempotency_key="fetch:pending")
    claimed_event = make_event(event_id="evt-claimed", idempotency_key="fetch:claimed")
    failed_event = make_event(event_id="evt-failed", idempotency_key="fetch:failed")
    delivered_event = make_event(event_id="evt-delivered", idempotency_key="fetch:delivered")

    with repository.atomic():
        repository.enqueue(
            pending_event,
            created_at=NOW + timedelta(seconds=4),
            available_at=NOW + timedelta(hours=1),
        )
        failed_record = repository.enqueue(
            failed_event,
            created_at=NOW + timedelta(seconds=2),
            available_at=NOW + timedelta(seconds=2),
        )
        failed_claim = repository.claim_due(worker_id="worker-failed", as_of=LATER, limit=1)[0]
        assert failed_claim.outbox_id == failed_record.outbox_id
        repository.mark_failed(
            outbox_id=failed_claim.outbox_id,
            worker_id=failed_claim.worker_id,
            claim_token=failed_claim.claim_token,
            error_code="publisher_error",
            failed_at=LATER,
        )

    with repository.atomic():
        repository.enqueue(
            claimed_event,
            created_at=NOW + timedelta(seconds=1),
            available_at=NOW + timedelta(seconds=1),
        )
        claimed = repository.claim_due(worker_id="worker-claimed", as_of=LATER, limit=1)[0]
        assert claimed.event == claimed_event

    with repository.atomic():
        delivered_record = repository.enqueue(
            delivered_event,
            created_at=NOW + timedelta(seconds=3),
            available_at=NOW + timedelta(seconds=3),
        )
        delivered_claim = repository.claim_due(worker_id="worker-delivered", as_of=LATER, limit=1)[
            0
        ]
        assert delivered_claim.outbox_id == delivered_record.outbox_id
        repository.mark_delivered(
            outbox_id=delivered_claim.outbox_id,
            worker_id=delivered_claim.worker_id,
            claim_token=delivered_claim.claim_token,
            delivered_at=LATER,
        )

    snapshot = repository.get_backlog_snapshot(as_of=LATER)

    assert snapshot.pending_count == 1
    assert snapshot.due_pending_count == 0
    assert snapshot.claimed_count == 1
    assert snapshot.expired_claimed_count == 0
    assert snapshot.failed_count == 1
    assert snapshot.delivered_count == 1
    assert snapshot.backlog_count == 2
    assert snapshot.oldest_backlog_at == NOW + timedelta(seconds=1)
    assert snapshot.oldest_claimed_at == LATER
    assert snapshot.oldest_backlog_age_seconds == pytest.approx(59.0)
    assert snapshot.oldest_claimed_age_seconds == pytest.approx(0.0)
    assert repository.get_exact(outbox_id=failed_record.outbox_id) is not None


def test_backlog_snapshot_marks_expired_claims_without_reclaiming_them() -> None:
    repository = _repository()
    event = make_event(event_id="evt-expired", idempotency_key="fetch:expired")
    with repository.atomic():
        record = repository.enqueue(event, created_at=NOW, available_at=NOW)
        claim = repository.claim_due(worker_id="worker-1", as_of=LATER, limit=1)[0]

    observed = repository.get_backlog_snapshot(as_of=LATER + timedelta(minutes=5))

    assert observed.claimed_count == 1
    assert observed.expired_claimed_count == 1
    restored = repository.get_exact(outbox_id=record.outbox_id)
    assert restored is not None
    assert restored.claim_token == claim.claim_token
    assert restored.status == SystemAuditOutboxModel.STATUS_CLAIMED


def test_backlog_snapshot_rejects_future_persisted_clock() -> None:
    repository = _repository()
    event = make_event(event_id="evt-future", idempotency_key="fetch:future")
    with repository.atomic():
        record = repository.enqueue(event, created_at=NOW, available_at=NOW)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_outbox "
            "SET created_at = %s, available_at = %s, updated_at = %s "
            "WHERE outbox_id = %s",
            [
                LATER + timedelta(seconds=1),
                LATER + timedelta(seconds=1),
                LATER + timedelta(seconds=1),
                record.outbox_id.hex,
            ],
        )
    with pytest.raises(SystemAuditOutboxCorruption, match="after backlog observation cutoff"):
        repository.get_backlog_snapshot(as_of=LATER)
