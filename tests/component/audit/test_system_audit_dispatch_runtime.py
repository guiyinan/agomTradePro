"""SQLite persistence proof for the production system-audit dispatcher root."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import django
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.settings_audit_system_event")
django.setup()

from apps.audit.application.system_audit_authority_provider import (
    SystemAuditActorAuthorityFacts,
    SystemAuditAuthorityBundleSelector,
    SystemAuditScopeAuthorityFacts,
)
from apps.audit.application.system_audit_authority_schema import (
    SYSTEM_AUDIT_SCOPE_SCHEMA_V1,
    SYSTEM_AUDIT_SCOPE_SCHEMA_V3,
)
from apps.audit.application.system_audit_outbox_dispatcher import (
    DispatchSystemAuditOutboxCommand,
    SystemAuditOutboxDispatchConflict,
    SystemAuditOutboxDispatchUnavailable,
)
from apps.audit.infrastructure import system_audit_outbox_runtime as runtime
from apps.audit.infrastructure.system_audit_delivery_receipt import (
    SystemAuditDeliveryReceiptModel,
)
from apps.audit.infrastructure.system_audit_models import SystemAuditEventModel
from apps.audit.infrastructure.system_audit_outbox_models import SystemAuditOutboxModel
from apps.audit.infrastructure.system_audit_outbox_repository import (
    DjangoSystemAuditOutboxRepository,
    SystemAuditOutboxConflict,
)
from apps.audit.infrastructure.system_audit_repository import DjangoSystemAuditEventRepository
from core.integration.system_audit_authority import SystemAuditAuthorityReaders
from core.integration.system_audit_runtime_config import SystemAuditRuntimeConfigBinding
from tests.support.isolated_schema import isolated_schema
from tests.unit.audit.test_system_audit_event import make_event

pytestmark = pytest.mark.django_db(transaction=True)

NOW = datetime(2026, 8, 14, 12, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _schema(django_db_blocker: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Isolate the exact outbox and receipt tables used by this proof."""

    monkeypatch.setattr(
        runtime, "timezone", SimpleNamespace(now=lambda: NOW + timedelta(minutes=30))
    )
    with django_db_blocker.unblock():  # type: ignore[attr-defined]
        with isolated_schema(
            (SystemAuditEventModel, SystemAuditOutboxModel, SystemAuditDeliveryReceiptModel)
        ):
            yield


def _ledger(event):
    ledger = DjangoSystemAuditEventRepository()
    with ledger.atomic():
        ledger.append(
            event, expected_predecessor_hash=event.predecessor_hash, recorded_at=event.recorded_at
        )


def _selector() -> SystemAuditAuthorityBundleSelector:
    return SystemAuditAuthorityBundleSelector(
        actor_source_id="account-actor-source",
        actor_source_version="v1",
        actor_content_hash="a" * 64,
        scope_source_id="account-scope-source",
        scope_source_version="v1",
        scope_content_hash="b" * 64,
    )


def _binding(selector: SystemAuditAuthorityBundleSelector) -> SystemAuditRuntimeConfigBinding:
    return SystemAuditRuntimeConfigBinding(
        mode="required",
        outbox_enabled=True,
        authority_selector=selector,
        issuer_id="audit-config:" + "c" * 64,
        snapshot_id="audit-runtime-snapshot",
        snapshot_hash="d" * 64,
        profile_id="audit-runtime-profile",
        profile_key="production-audit",
        profile_version=1,
        environment="production",
    )


class _ActorReader:
    database_alias = "default"

    def __init__(self, *, available: bool = True) -> None:
        self.available = available

    def get_current(
        self,
        *,
        source_id: str,
        source_version: str,
        expected_content_hash: str,
        as_of: datetime,
    ) -> SystemAuditActorAuthorityFacts | None:
        if not self.available:
            return None
        return SystemAuditActorAuthorityFacts(
            source_id=source_id,
            source_version=source_version,
            content_hash=expected_content_hash,
            actor_id="django-user:7",
            user_id=7,
            is_authenticated=True,
            is_staff=True,
            role="audit_reader",
            authority_state="active",
            recorded_at=NOW - timedelta(minutes=1),
            valid_until=NOW + timedelta(hours=1),
        )


class _ScopeReader:
    database_alias = "default"
    schema = SYSTEM_AUDIT_SCOPE_SCHEMA_V1

    def get_current(
        self,
        *,
        source_id: str,
        source_version: str,
        expected_content_hash: str,
        as_of: datetime,
    ) -> SystemAuditScopeAuthorityFacts:
        return SystemAuditScopeAuthorityFacts(
            source_id=source_id,
            source_version=source_version,
            content_hash=expected_content_hash,
            actor_id="django-user:7",
            user_id=7,
            tenant_id="tenant:primary",
            owner_id="owner:research",
            scope_schema=self.schema,
            authority_state="active",
            recorded_at=NOW - timedelta(minutes=1),
            valid_until=NOW + timedelta(hours=1),
        )


def _install_inputs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    actor_available: bool = True,
    schema: str = SYSTEM_AUDIT_SCOPE_SCHEMA_V1,
) -> None:
    from apps.audit.infrastructure.system_audit_delivery_receipt import (
        DjangoSystemAuditDeliveryReceiptClock,
    )

    monkeypatch.setattr(DjangoSystemAuditDeliveryReceiptClock, "now", lambda self: NOW)
    selector = replace(_selector(), scope_schema=schema)
    monkeypatch.setattr(_ScopeReader, "schema", schema)
    binding = _binding(selector)
    readers = SystemAuditAuthorityReaders(
        actor=_ActorReader(available=actor_available),
        scope=_ScopeReader(),
        database_alias="default",
    )

    def load_binding(*, environment: str) -> SystemAuditRuntimeConfigBinding:
        assert environment == "production"
        return binding

    def build_readers(
        *, using: str, selector: SystemAuditAuthorityBundleSelector
    ) -> SystemAuditAuthorityReaders:
        assert using == "default"
        assert selector is binding.authority_selector
        return readers

    monkeypatch.setattr(runtime, "load_system_audit_runtime_config", load_binding)
    monkeypatch.setattr(runtime, "build_system_audit_authority_readers", build_readers)


def test_production_factory_claims_persists_receipt_and_marks_delivered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    event = make_event()
    _ledger(event)
    with repository.atomic():
        enqueued = repository.enqueue(
            event,
            created_at=event.recorded_at,
            available_at=event.recorded_at,
        )

    result = dispatcher.execute(
        DispatchSystemAuditOutboxCommand(
            worker_id="audit-worker",
            as_of=NOW,
            limit=5,
        )
    )

    assert (result.claimed, result.delivered, result.failed, result.outcome) == (
        1,
        1,
        0,
        "success",
    )
    outbox = SystemAuditOutboxModel.objects.get(outbox_id=enqueued.outbox_id)
    assert outbox.status == SystemAuditOutboxModel.STATUS_DELIVERED
    assert outbox.claimed_by == "audit-worker"
    assert outbox.claimed_at == NOW
    assert outbox.claim_token
    assert outbox.delivered_at == NOW
    receipt = SystemAuditDeliveryReceiptModel.objects.get()
    assert receipt.event_id == event.event_id
    assert receipt.event_version == event.event_version
    assert receipt.identity_hash == event.identity_hash
    assert receipt.content_hash == event.content_hash
    assert receipt.stream_id == event.stream_id
    assert receipt.sequence_no == event.sequence_no
    assert receipt.predecessor_hash == event.predecessor_hash
    assert receipt.idempotency_key == event.idempotency_key
    assert receipt.canonical_payload == event.to_payload()

    replay_receipt = dispatcher._publisher.publish(event)
    replay_result = dispatcher.execute(
        DispatchSystemAuditOutboxCommand(
            worker_id="audit-worker-replay",
            as_of=NOW,
            limit=5,
        )
    )
    assert replay_receipt.delivery_id == receipt.delivery_id
    assert (replay_result.claimed, replay_result.delivered, replay_result.failed) == (0, 0, 0)
    assert SystemAuditDeliveryReceiptModel.objects.count() == 1


def test_expired_claim_with_durable_receipt_reuses_the_original_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recover a worker interruption between receipt commit and outbox completion."""

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    event = make_event()
    _ledger(event)
    with repository.atomic():
        repository.enqueue(event, created_at=event.recorded_at, available_at=event.recorded_at)
        (claim,) = repository.claim_due(worker_id="interrupted", as_of=NOW, limit=1)
    receipt = dispatcher._publisher.publish(claim.event)
    persisted = SystemAuditDeliveryReceiptModel.objects.get()
    assert persisted.delivery_id == receipt.delivery_id

    replacement = runtime.build_system_audit_outbox_dispatcher()
    before_expiry = replacement.execute(
        DispatchSystemAuditOutboxCommand(
            worker_id="replacement", as_of=NOW + timedelta(seconds=299), limit=1
        )
    )
    assert before_expiry.outcome == "noop"
    recovered = replacement.execute(
        DispatchSystemAuditOutboxCommand(
            worker_id="replacement", as_of=NOW + timedelta(minutes=5), limit=1
        )
    )
    assert (recovered.claimed, recovered.delivered, recovered.failed) == (1, 1, 0)
    row = SystemAuditOutboxModel.objects.get(pk=claim.outbox_id)
    assert row.status == SystemAuditOutboxModel.STATUS_DELIVERED
    assert row.attempt_count == 2
    assert row.claim_token != claim.claim_token
    retained = SystemAuditDeliveryReceiptModel.objects.get()
    assert retained.pk == persisted.pk
    assert retained.published_at == persisted.published_at
    assert retained.canonical_payload == event.to_payload()


def test_missing_authority_blocks_before_claim_and_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_inputs(monkeypatch, actor_available=False)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    event = make_event(event_id="evt-authority-blocked", idempotency_key="audit:blocked")
    with repository.atomic():
        repository.enqueue(
            event,
            created_at=event.recorded_at,
            available_at=event.recorded_at,
        )

    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as exc_info:
        dispatcher.execute(
            DispatchSystemAuditOutboxCommand(
                worker_id="audit-worker",
                as_of=NOW,
                limit=5,
            )
        )

    assert exc_info.value.reason_code == "authority_unavailable"
    outbox = SystemAuditOutboxModel.objects.get(event_id=event.event_id)
    assert outbox.status == SystemAuditOutboxModel.STATUS_PENDING
    assert outbox.attempt_count == 0
    assert outbox.claimed_at is None
    assert outbox.claimed_by is None
    assert outbox.claim_token is None
    assert SystemAuditDeliveryReceiptModel.objects.count() == 0


def _seed_batch(repository: DjangoSystemAuditOutboxRepository) -> None:
    previous = None
    with repository.atomic():
        for index in range(1, 4):
            event = make_event(
                sequence_no=index,
                predecessor_hash=previous,
                event_id=f"batch-{index}",
                idempotency_key=f"batch:{index}",
            )
            _ledger(event)
            repository.enqueue(event, created_at=event.recorded_at, available_at=event.recorded_at)
            previous = event.content_hash


def test_batch_verifies_receipts_and_scans_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep both complete snapshots independent of the number of successful receipts."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    _seed_batch(repository)
    with CaptureQueriesContext(connection) as queries:
        result = dispatcher.execute(DispatchSystemAuditOutboxCommand("batch", NOW, 3))
    assert (result.claimed, result.delivered, result.failed) == (3, 3, 0)
    for row in SystemAuditOutboxModel.objects.all():
        receipt = SystemAuditDeliveryReceiptModel.objects.get(event_id=row.event_id)
        assert row.status == "delivered"
        assert receipt.canonical_payload == row.payload
        assert receipt.content_hash == row.payload_hash
        assert receipt.idempotency_key == row.idempotency_key
    snapshots = [
        query["sql"]
        for query in queries
        if 'FROM "audit_system_outbox"' in query["sql"] and " WHERE " not in query["sql"]
    ]
    assert len(snapshots) == 2


def test_batch_rejects_one_stale_token_and_replays_receipts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stale token cannot complete its peers or duplicate receipts on lease recovery."""
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    _seed_batch(repository)
    with repository.atomic():
        claims = repository.claim_due(worker_id="batch", as_of=NOW, limit=3)
    published = {dispatcher._publisher.publish(item.event).delivery_id for item in claims}
    stale = replace(claims[-1], claim_token="expired")
    with repository.atomic():
        for invalid in (claims[:-1] + (stale,), claims + (claims[0],), ()):
            with pytest.raises(SystemAuditOutboxConflict):
                repository.mark_delivered_batch(claims=invalid, delivered_at=NOW)
    assert SystemAuditOutboxModel.objects.filter(status="claimed").count() == 3
    result = dispatcher.execute(
        DispatchSystemAuditOutboxCommand("replay", NOW + timedelta(minutes=5), 3)
    )
    assert (result.claimed, result.delivered, result.failed) == (3, 3, 0)
    assert SystemAuditDeliveryReceiptModel.objects.count() == 3
    assert (
        set(SystemAuditDeliveryReceiptModel.objects.values_list("delivery_id", flat=True))
        == published
    )


def test_batch_rollback_preserves_existing_receipts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the second transition after a real save, then replay all three receipts."""
    from django.db.models.signals import post_save

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    _seed_batch(repository)
    saves: list[str] = []

    def interrupt(instance: SystemAuditOutboxModel, **kwargs: object) -> None:
        if instance.status == "delivered":
            saves.append(instance.event_id)
            if len(saves) == 2:
                raise RuntimeError("injected interruption")

    post_save.connect(interrupt, sender=SystemAuditOutboxModel)
    try:
        with pytest.raises(SystemAuditOutboxDispatchConflict):
            dispatcher.execute(DispatchSystemAuditOutboxCommand("batch", NOW, 3))
    finally:
        post_save.disconnect(interrupt, sender=SystemAuditOutboxModel)
    assert len(saves) == 2
    assert SystemAuditOutboxModel.objects.filter(status="claimed").count() == 3
    ids = set(SystemAuditDeliveryReceiptModel.objects.values_list("pk", flat=True))
    assert len(ids) == 3
    replay = dispatcher.execute(
        DispatchSystemAuditOutboxCommand("retry", NOW + timedelta(minutes=5), 3)
    )
    assert replay.delivered == 3
    assert set(SystemAuditDeliveryReceiptModel.objects.values_list("pk", flat=True)) == ids


def test_batch_excludes_invalid_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    """A substituted receipt blocks the remaining dependent suffix."""
    from apps.audit.application.system_audit_composition import CanonicalSystemAuditPublishReceipt
    from apps.audit.domain.system_audit_event import SystemAuditEvent
    from apps.audit.infrastructure.system_audit_delivery_receipt import (
        DjangoSystemAuditDeliveryReceiptPublisher,
    )

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    _seed_batch(repository)
    publish = DjangoSystemAuditDeliveryReceiptPublisher.publish

    def substitute(
        self: DjangoSystemAuditDeliveryReceiptPublisher, event: SystemAuditEvent
    ) -> CanonicalSystemAuditPublishReceipt:
        receipt = publish(self, event)
        if event.event_id == "batch-2":
            return replace(receipt, event_id="wrong-id")
        return receipt

    monkeypatch.setattr(DjangoSystemAuditDeliveryReceiptPublisher, "publish", substitute)
    result = dispatcher.execute(DispatchSystemAuditOutboxCommand("batch", NOW, 3))
    assert (result.outcome, result.delivered, result.failed) == ("partial", 1, 2)
    failed = SystemAuditOutboxModel.objects.get(status="failed", event_id="batch-2")
    assert failed.event_id == "batch-2"
    assert failed.last_error_code == "publisher_contract_violation"
    deferred = SystemAuditOutboxModel.objects.get(status="failed", event_id="batch-3")
    assert (deferred.last_error_code, deferred.attempt_count) == ("predecessor_unconfirmed", 0)
    assert set(SystemAuditDeliveryReceiptModel.objects.values_list("event_id", flat=True)) == {
        "batch-1",
        "batch-2",
    }
    assert SystemAuditOutboxModel.objects.filter(status="delivered").count() == 1


def test_recovery_blocks_successors_until_retry_and_reuses_existing_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An interrupted response cannot send the successor or duplicate the stored receipt."""
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    _seed_batch(repository)
    from apps.audit.infrastructure.system_audit_delivery_receipt import (
        DjangoSystemAuditDeliveryReceiptPublisher as Publisher,
    )

    original = Publisher.publish
    calls = []

    def lose_reply(self, event):
        calls.append(event.event_id)
        receipt = original(self, event)
        if event.sequence_no == 1:
            raise TimeoutError("lost reply")
        return receipt

    monkeypatch.setattr(Publisher, "publish", lose_reply)
    first = dispatcher.execute(DispatchSystemAuditOutboxCommand("one", NOW, 3))
    assert first.failed == 3 and calls == ["batch-1"]
    before = SystemAuditDeliveryReceiptModel.objects.get()
    result = dispatcher.execute(
        DispatchSystemAuditOutboxCommand("two", NOW + timedelta(minutes=5), 3)
    )
    assert result.delivered == 3 and calls == ["batch-1", "batch-2", "batch-3"]
    assert (
        SystemAuditDeliveryReceiptModel.objects.get(pk=before.pk).published_at
        == before.published_at
    )
    assert SystemAuditDeliveryReceiptModel.objects.count() == 3


def test_recovery_exhaustion_and_missing_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    """A terminal gap never becomes an empty successful poll."""
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repository = dispatcher._repository
    assert isinstance(repository, DjangoSystemAuditOutboxRepository)
    _seed_batch(repository)
    from apps.audit.infrastructure.system_audit_delivery_receipt import (
        DjangoSystemAuditDeliveryReceiptPublisher as Publisher,
    )

    calls = []

    def down(self, event):
        calls.append(event.sequence_no)
        raise OSError("offline")

    monkeypatch.setattr(Publisher, "publish", down)
    for second in (0, 300, 600):
        result = dispatcher.execute(
            DispatchSystemAuditOutboxCommand("a", NOW + timedelta(seconds=second), 1)
        )
        assert result.failed == 1
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as caught:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("b", NOW + timedelta(seconds=1200), 3))
    assert caught.value.reason_code == "delivery_retry_exhausted"
    assert calls == [1, 1, 1]
    assert SystemAuditOutboxModel.objects.filter(status="pending").count() == 2


def test_failed_history_reconciles_exact_receipt_and_no_repeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A valid old receipt finalizes without calling publish again."""
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    with repo.atomic():
        (claim,) = repo.claim_reconciled(
            worker_id="legacy",
            as_of=NOW,
            limit=1,
            scope=make_event().scope,
            sink_id=dispatcher._publisher.preflight().sink_id,
        )
        repo.mark_failed(
            outbox_id=claim.outbox_id,
            worker_id="legacy",
            claim_token=claim.claim_token,
            error_code="publisher_error",
            failed_at=NOW,
        )
    existing = dispatcher._publisher.publish(claim.event)

    def unexpected(*args):
        pytest.fail("duplicate publish")

    monkeypatch.setattr(type(dispatcher._publisher), "publish", unexpected)
    assert (
        dispatcher.execute(
            DispatchSystemAuditOutboxCommand("recover", NOW + timedelta(minutes=5), 1)
        ).delivered
        == 1
    )
    assert SystemAuditDeliveryReceiptModel.objects.get().delivery_id == existing.delivery_id


def test_noop_is_not_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """A delivered event without a receipt must fail the next poll."""
    from django.db import connection

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    assert dispatcher.execute(DispatchSystemAuditOutboxCommand("one", NOW, 3)).delivered == 3
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM audit_system_delivery_receipt WHERE event_id=%s", ["batch-1"])
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as caught:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("two", NOW, 1))
    assert caught.value.reason_code == "delivery_receipt_missing"


def test_retries_wait_then_recover_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """The original failed row is eligible at five minutes, not before."""
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    with monkeypatch.context() as m:

        def down(*args):
            raise OSError("unavailable")

        m.setattr(type(dispatcher._publisher), "publish", down)
        assert dispatcher.execute(DispatchSystemAuditOutboxCommand("one", NOW, 1)).failed == 1
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as caught:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("two", NOW + timedelta(seconds=299), 3))
    assert caught.value.reason_code == "delivery_retry_wait"
    assert (
        dispatcher.execute(
            DispatchSystemAuditOutboxCommand("two", NOW + timedelta(seconds=300), 3)
        ).delivered
        == 3
    )
    assert list(
        SystemAuditDeliveryReceiptModel.objects.order_by("pk").values_list("sequence_no", flat=True)
    ) == [1, 2, 3]


def test_chained_failures_keep_each_successors_retry_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two failures on A and one on B must leave C's budget intact."""
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    from apps.audit.infrastructure.system_audit_delivery_receipt import (
        DjangoSystemAuditDeliveryReceiptPublisher as Publisher,
    )

    original = Publisher.publish
    calls = []

    def flaky(self, event):
        calls.append(event.sequence_no)
        if calls.count(event.sequence_no) <= {1: 2, 2: 1, 3: 0}[event.sequence_no]:
            raise TimeoutError("temporary")
        return original(self, event)

    monkeypatch.setattr(Publisher, "publish", flaky)
    for tick, expected in enumerate(((1, 0, 0), (2, 0, 0), (3, 1, 0), (3, 2, 1))):
        result = dispatcher.execute(
            DispatchSystemAuditOutboxCommand("chain", NOW + timedelta(minutes=5 * tick), 3)
        )
        assert (
            tuple(
                SystemAuditOutboxModel.objects.order_by("event_id").values_list(
                    "attempt_count", flat=True
                )
            )
            == expected
        )
        assert result.outcome == ("failed", "failed", "partial", "success")[tick]
    assert calls == [1, 1, 1, 2, 2, 3]
    assert SystemAuditDeliveryReceiptModel.objects.count() == 3


def test_independent_stream_progress_does_not_hide_failed_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An independent stream can drain while an unresolved contract error stays visible."""
    from dataclasses import fields

    from apps.audit.domain.system_audit_event import SystemAuditEvent

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    with repo.atomic():
        (first,) = repo.claim_reconciled(
            worker_id="broken",
            as_of=NOW,
            limit=1,
            scope=make_event().scope,
            sink_id=dispatcher._publisher.preflight().sink_id,
        )
        repo.mark_failed(
            outbox_id=first.outbox_id,
            worker_id="broken",
            claim_token=first.claim_token,
            error_code="publisher_contract_violation",
            failed_at=NOW,
        )
    base = make_event(event_id="independent", idempotency_key="independent")
    values = {
        f.name: getattr(base, f.name)
        for f in fields(base)
        if f.name not in ("content_hash", "identity_hash", "stream_id")
    }
    event = SystemAuditEvent.create(**values, stream_id="another")
    _ledger(event)
    with repo.atomic():
        repo.enqueue(event, created_at=event.recorded_at, available_at=event.recorded_at)
    result = dispatcher.execute(
        DispatchSystemAuditOutboxCommand("next", NOW + timedelta(minutes=5), 3)
    )
    assert result.outcome == "partial"
    assert (result.claimed, result.delivered, result.failed, result.unresolved_failed) == (
        1,
        1,
        0,
        1,
    )
    assert SystemAuditDeliveryReceiptModel.objects.get().event_id == "independent"
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as gap:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("next", NOW + timedelta(minutes=10), 1))
    assert gap.value.reason_code == "delivery_manual_review"


@pytest.mark.parametrize(
    ("error_code", "expected_reason"),
    [
        ("publisher_contract_violation", "delivery_manual_review"),
        ("retry_exhausted", "delivery_retry_exhausted"),
    ],
)
@pytest.mark.parametrize("other_stream", ["a", "z"])
@pytest.mark.parametrize("other_state", ["waiting", "foreign"])
def test_no_claim_never_masks_a_terminal_failure(
    monkeypatch: pytest.MonkeyPatch,
    error_code: str,
    expected_reason: str,
    other_stream: str,
    other_state: str,
) -> None:
    """A later stream cannot downgrade a terminal fault to a blocked task."""
    from dataclasses import fields

    from apps.audit.domain.system_audit_event import AuditScopeRef, SystemAuditEvent

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    first = make_event()
    _ledger(first)
    scope = first.scope
    assert scope is not None
    base = make_event(
        event_id="other",
        idempotency_key="other",
        scope=scope if other_state == "waiting" else AuditScopeRef("tenant:other", scope.owner_id),
    )
    values = {
        f.name: getattr(base, f.name)
        for f in fields(base)
        if f.name not in ("content_hash", "identity_hash", "stream_id")
    }
    event = SystemAuditEvent.create(**values, stream_id=other_stream)
    _ledger(event)
    with repo.atomic():
        repo.enqueue(first, created_at=first.recorded_at, available_at=first.recorded_at)
        repo.enqueue(event, created_at=event.recorded_at, available_at=event.recorded_at)
        for claim in repo.claim_due(worker_id="seed", as_of=NOW, limit=2):
            if claim.event.event_id == "other" and other_state == "foreign":
                continue
            repo.mark_failed(
                outbox_id=claim.outbox_id,
                worker_id="seed",
                claim_token=claim.claim_token,
                error_code="publisher_error" if claim.event.event_id == "other" else error_code,
                failed_at=NOW,
            )
    before = list(SystemAuditOutboxModel.objects.order_by("event_id").values())
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as caught:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("poll", NOW, 1))
    assert caught.value.reason_code == expected_reason
    assert list(SystemAuditOutboxModel.objects.order_by("event_id").values()) == before
    assert not SystemAuditDeliveryReceiptModel.objects.exists()


def test_recovery_denies_wrong_scope_and_sink_before_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    """Access to the worker does not authorize another tenant or delivery sink."""
    from apps.audit.domain.system_audit_event import AuditScopeRef

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    own = make_event().scope
    assert own is not None
    target = dispatcher._publisher.preflight().sink_id
    for scope, sink, code in (
        (AuditScopeRef("tenant:other", own.owner_id), target, "delivery_scope_mismatch"),
        (AuditScopeRef(own.tenant_id, "owner:other"), target, "delivery_scope_mismatch"),
        (own, "wrong-sink", "delivery_sink_mismatch"),
    ):
        with pytest.raises(SystemAuditOutboxDispatchUnavailable) as error, repo.atomic():
            repo.claim_reconciled(worker_id="worker", as_of=NOW, limit=3, scope=scope, sink_id=sink)
        assert error.value.reason_code == code
    assert SystemAuditOutboxModel.objects.filter(status="pending", attempt_count=0).count() == 3
    assert not SystemAuditDeliveryReceiptModel.objects.exists()


def test_recovery_rejects_wrong_receipt_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """A receipt with a substituted delivery ID cannot attest delivery."""
    from django.db import connection

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    assert dispatcher.execute(DispatchSystemAuditOutboxCommand("one", NOW, 3)).delivered == 3
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_system_delivery_receipt SET delivery_id=%s WHERE event_id=%s",
            ["wrong", "batch-1"],
        )
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as error:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("two", NOW, 1))
    assert error.value.reason_code == "delivery_receipt_mismatch"
    assert SystemAuditDeliveryReceiptModel.objects.count() == 3


@pytest.mark.parametrize(
    ("damage", "reason"),
    (
        ("absent", "delivery_outbox_missing"),
        ("changed_policy", "delivery_outbox_missing"),
        ("version", "delivery_ledger_mismatch"),
        ("ledger_payload", "delivery_ledger_mismatch"),
        ("receipt_payload", "delivery_receipt_missing"),
        ("clock", "delivery_receipt_clock"),
    ),
)
def test_completed_history_requires_all_three_preservation_records(
    monkeypatch: pytest.MonkeyPatch, damage: str, reason: str
) -> None:
    """Missing transactional tails, substituted headers or future receipts are not a clean poll."""
    from django.db import connection

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    assert dispatcher.execute(DispatchSystemAuditOutboxCommand("first", NOW, 3)).delivered == 3
    with connection.cursor() as cursor:
        if damage in {"absent", "changed_policy"}:
            cursor.execute(
                "DELETE FROM audit_system_delivery_receipt WHERE event_id=%s", ["batch-3"]
            )
            cursor.execute("DELETE FROM audit_system_outbox WHERE event_id=%s", ["batch-3"])
            if damage == "changed_policy":
                cursor.execute(
                    "UPDATE audit_system_event SET write_policy=%s WHERE event_id=%s",
                    ["required", "batch-3"],
                )
        elif damage == "ledger_payload":
            cursor.execute(
                "UPDATE audit_system_event SET canonical_payload=%s WHERE event_id=%s",
                ["{}", "batch-2"],
            )
        elif damage == "receipt_payload":
            cursor.execute(
                "UPDATE audit_system_delivery_receipt SET canonical_payload=%s WHERE event_id=%s",
                ["{}", "batch-2"],
            )
        elif damage == "version":
            cursor.execute(
                "UPDATE audit_system_event SET event_version=%s WHERE event_id=%s",
                ["wrong", "batch-3"],
            )
        else:
            cursor.execute(
                "UPDATE audit_system_delivery_receipt SET published_at=%s WHERE event_id=%s",
                ["2095-01-01 00:00:00", "batch-3"],
            )
    before = list(SystemAuditOutboxModel.objects.order_by("event_id").values())
    for _ in range(2):
        with pytest.raises(SystemAuditOutboxDispatchUnavailable) as caught:
            dispatcher.execute(DispatchSystemAuditOutboxCommand("history", NOW, 3))
        assert caught.value.reason_code == reason
    assert list(SystemAuditOutboxModel.objects.order_by("event_id").values()) == before


@pytest.mark.parametrize(
    ("column", "value"),
    (
        ("scope_owner_id", "owner:other"),
        ("scope_tenant_id", "tenant:other"),
        ("stream_id", "dataset:other"),
        ("predecessor_hash", "b" * 64),
        ("identity_hash", "e" * 64),
        ("actor_id", "collector-2"),
        ("persisted_at", NOW),
        ("detail", "{}"),
    ),
)
@pytest.mark.parametrize("delivered", [2, 3], ids=["pending_successor", "empty_queue"])
def test_delivered_ledger_drift_blocks_archive_and_dispatch(
    monkeypatch: pytest.MonkeyPatch, column: str, value: object, delivered: int
) -> None:
    """Do not report a clean queue or claim a successor with unreplayable history."""
    from django.db import connection

    from apps.audit.infrastructure.system_audit_repository import SystemAuditCorruption

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    assert (
        dispatcher.execute(DispatchSystemAuditOutboxCommand("first", NOW, delivered)).delivered
        == delivered
    )
    scope = make_event().scope
    assert scope is not None
    ledger = DjangoSystemAuditEventRepository()

    def archive() -> int:
        return len(
            ledger.list_archive_window(
                window_started_at=NOW - timedelta(minutes=2),
                window_ended_at=NOW,
                as_of=NOW,
                scope=scope,
                limit=10,
            )
        )

    assert archive() == 3
    field = connection.ops.quote_name(SystemAuditEventModel._meta.get_field(column).column)
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE audit_system_event SET {field}=%s WHERE event_id=%s",
            [value, "batch-2"],
        )
    with pytest.raises(SystemAuditCorruption):
        archive()
    before = list(SystemAuditOutboxModel.objects.order_by("event_id").values())
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as caught:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("next", NOW, 1))
    assert caught.value.reason_code == "delivery_ledger_mismatch"
    assert list(SystemAuditOutboxModel.objects.order_by("event_id").values()) == before
    assert SystemAuditDeliveryReceiptModel.objects.count() == delivered


def test_receipt_completed_after_snapshot_is_not_projection_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second worker may finalize an already receipted claim after our first read."""
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    assert dispatcher.execute(DispatchSystemAuditOutboxCommand("first", NOW, 1)).delivered == 1
    with repo.atomic():
        claims = repo.claim_due(worker_id="concurrent", as_of=NOW, limit=2)
    assert len(claims) == 2
    for claim in claims:
        dispatcher._publisher.publish(claim.event)
    snapshot = repo._state()
    with repo.atomic():
        repo.mark_delivered_batch(claims=claims, delivered_at=NOW)
    with monkeypatch.context() as earlier:
        earlier.setattr(DjangoSystemAuditOutboxRepository, "_state", lambda self: snapshot)
        result = dispatcher.execute(DispatchSystemAuditOutboxCommand("observer", NOW, 3))
    assert result.outcome == "noop" and result.claimed == 0
    assert SystemAuditDeliveryReceiptModel.objects.count() == 3
    assert SystemAuditOutboxModel.objects.filter(status="delivered").count() == 3


def test_completed_history_does_not_require_nontransactional_outbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A required ledger-only event needs no synthetic outbox or receipt."""
    from dataclasses import fields

    from apps.audit.domain.system_audit_event import AuditWritePolicy, SystemAuditEvent

    _install_inputs(monkeypatch)
    base = make_event()
    values = {
        f.name: getattr(base, f.name)
        for f in fields(base)
        if f.name not in ("identity_hash", "content_hash", "write_policy")
    }
    _ledger(SystemAuditEvent.create(**values, write_policy=AuditWritePolicy.REQUIRED))
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    assert dispatcher.execute(DispatchSystemAuditOutboxCommand("clean", NOW, 3)).outcome == "noop"
    assert not SystemAuditOutboxModel.objects.exists()
    assert not SystemAuditDeliveryReceiptModel.objects.exists()


def test_failed_suffix_has_two_snapshots_and_preserves_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed head and deferred suffix use one locked completion snapshot."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    calls = []

    def down(self, event):
        calls.append(event.event_id)
        raise TimeoutError("fixture")

    monkeypatch.setattr(type(dispatcher._publisher), "publish", down)
    with CaptureQueriesContext(connection) as queries:
        result = dispatcher.execute(DispatchSystemAuditOutboxCommand("failure", NOW, 3))
    assert calls == ["batch-1"] and result.failed == 3
    assert list(
        SystemAuditOutboxModel.objects.order_by("event_id").values_list(
            "attempt_count", "last_error_code"
        )
    ) == [(1, "publisher_error"), (0, "predecessor_unconfirmed"), (0, "predecessor_unconfirmed")]
    assert (
        len(
            [
                q
                for q in queries
                if 'FROM "audit_system_outbox"' in q["sql"] and " WHERE " not in q["sql"]
            ]
        )
        == 2
    )


def test_failed_suffix_rejects_stale_claim_and_rolls_back_partial_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No stale peer or interrupted write may consume the suffix budget."""
    _install_inputs(monkeypatch)
    dispatcher = runtime.build_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    _seed_batch(repo)
    with repo.atomic():
        claims = repo.claim_reconciled(
            worker_id="held",
            as_of=NOW,
            limit=3,
            scope=make_event().scope,
            sink_id=dispatcher._publisher.preflight().sink_id,
        )
    before = list(SystemAuditOutboxModel.objects.order_by("event_id").values())
    for bad in (
        (claims[0], replace(claims[1], claim_token="stale"), claims[2]),
        (claims[0], claims[2]),
    ):
        with pytest.raises(SystemAuditOutboxConflict), repo.atomic():
            repo.mark_failed_stream(claims=bad, error_code="publisher_error", failed_at=NOW)
        assert list(SystemAuditOutboxModel.objects.order_by("event_id").values()) == before
    original = DjangoSystemAuditOutboxRepository._save_state

    def interrupt(self, row, *, fields):
        original(self, row, fields=fields)
        if row.event_id == "batch-2":
            raise RuntimeError("interrupted")

    monkeypatch.setattr(DjangoSystemAuditOutboxRepository, "_save_state", interrupt)
    with pytest.raises(RuntimeError, match="interrupted"), repo.atomic():
        repo.mark_failed_stream(claims=claims, error_code="publisher_error", failed_at=NOW)
    assert list(SystemAuditOutboxModel.objects.order_by("event_id").values()) == before


@pytest.mark.parametrize("failed", [False, True], ids=["claimed", "failed"])
def test_second_worker_cannot_pass_an_unconfirmed_stream_head(
    monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    """A committed claim still protects a later arrival after row locks are released."""
    _install_inputs(monkeypatch)
    first = runtime.build_system_audit_outbox_dispatcher()
    repo = first._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    head = make_event()
    tail = make_event(
        sequence_no=2,
        predecessor_hash=head.content_hash,
        event_id="evt-2",
        idempotency_key="fetch:run-2",
    )
    _ledger(head)
    with repo.atomic():
        repo.enqueue(head, created_at=head.recorded_at, available_at=head.recorded_at)
        (claim,) = repo.claim_due(worker_id="first", as_of=NOW, limit=1)
    if failed:
        with repo.atomic():
            repo.mark_failed(
                outbox_id=claim.outbox_id,
                worker_id=claim.worker_id,
                claim_token=claim.claim_token,
                error_code="publisher_error",
                failed_at=NOW,
            )
    _ledger(tail)
    with repo.atomic():
        repo.enqueue(tail, created_at=NOW, available_at=NOW)

    second = runtime.build_system_audit_outbox_dispatcher()
    before = list(SystemAuditOutboxModel.objects.order_by("event_id").values())
    poll = DispatchSystemAuditOutboxCommand("second", NOW + timedelta(seconds=299), 2)
    if failed:
        with pytest.raises(SystemAuditOutboxDispatchUnavailable) as exc:
            second.execute(poll)
        assert exc.value.reason_code == "delivery_retry_wait"
    else:
        assert second.execute(poll).outcome == "noop"
    assert not SystemAuditDeliveryReceiptModel.objects.exists()
    assert list(SystemAuditOutboxModel.objects.order_by("event_id").values()) == before

    due = NOW + timedelta(minutes=5)
    for expected in (head, tail):
        result = second.execute(DispatchSystemAuditOutboxCommand("second", due, 1))
        assert (result.claimed, result.delivered, result.failed) == (1, 1, 0)
        assert SystemAuditDeliveryReceiptModel.objects.count() == expected.sequence_no
        receipt = SystemAuditDeliveryReceiptModel.objects.get(event_id=expected.event_id)
        assert receipt.canonical_payload == expected.to_payload()
    assert second.execute(DispatchSystemAuditOutboxCommand("second", due, 2)).outcome == "noop"


def test_committed_receipt_cannot_release_a_still_claimed_stream_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker timeout after publishing must not let the next tick skip finalization."""
    _install_inputs(monkeypatch)
    first = runtime.build_system_audit_outbox_dispatcher()
    repo = first._repository
    assert isinstance(repo, DjangoSystemAuditOutboxRepository)
    event = make_event()
    _ledger(event)
    with repo.atomic():
        repo.enqueue(event, created_at=event.recorded_at, available_at=event.recorded_at)
        (head,) = repo.claim_due(worker_id="interrupted", as_of=NOW, limit=1)
    assert head.event.sequence_no == 1
    first._publisher.publish(head.event)
    receipt = SystemAuditDeliveryReceiptModel.objects.get()
    assert receipt.event_id == head.event.event_id
    tail = make_event(
        sequence_no=2,
        predecessor_hash=event.content_hash,
        event_id="evt-2",
        idempotency_key="fetch:run-2",
    )
    _ledger(tail)
    with repo.atomic():
        repo.enqueue(tail, created_at=NOW, available_at=NOW)
    before = list(SystemAuditOutboxModel.objects.order_by("event_id").values())

    second = runtime.build_system_audit_outbox_dispatcher()
    poll = DispatchSystemAuditOutboxCommand("second", NOW + timedelta(seconds=276), 1)
    assert second.execute(poll).outcome == "noop"
    assert list(SystemAuditOutboxModel.objects.order_by("event_id").values()) == before
    assert SystemAuditDeliveryReceiptModel.objects.get().pk == receipt.pk

    due = NOW + timedelta(minutes=5)
    recovered = second.execute(DispatchSystemAuditOutboxCommand("second", due, 1))
    assert (recovered.claimed, recovered.delivered, recovered.failed) == (1, 1, 0)
    retained = SystemAuditDeliveryReceiptModel.objects.get()
    assert retained.pk == receipt.pk and retained.published_at == receipt.published_at
    assert retained.canonical_payload == head.event.to_payload()
    rows = {row.event_id: row for row in SystemAuditOutboxModel.objects.all()}
    assert (rows[event.event_id].status, rows[event.event_id].attempt_count) == ("delivered", 2)
    assert (rows[tail.event_id].status, rows[tail.event_id].attempt_count) == ("pending", 0)
    later = second.execute(
        DispatchSystemAuditOutboxCommand("second", due + timedelta(minutes=5), 1)
    )
    assert (later.claimed, later.delivered, later.failed) == (1, 1, 0)
    assert SystemAuditDeliveryReceiptModel.objects.count() == 2
    successor = SystemAuditDeliveryReceiptModel.objects.get(event_id=tail.event_id)
    assert successor.predecessor_hash == retained.content_hash


@pytest.mark.parametrize("schema", [SYSTEM_AUDIT_SCOPE_SCHEMA_V1, SYSTEM_AUDIT_SCOPE_SCHEMA_V3])
@pytest.mark.parametrize(
    "change",
    [
        "revoked",
        "expired",
        "expires_during_read",
        "binding",
        "disabled",
        "alias",
        "owner",
        "role",
        "reader_error",
        "sink_clock_reversed",
        "clock_reversed",
        "clock_naive",
        "actor",
        "alias_during_read",
        "publisher_alias",
        "load_failure",
        "schema",
    ],
)
def test_dispatch_rechecks_authority_before_claim(
    monkeypatch: pytest.MonkeyPatch, schema: str, change: str
) -> None:
    """Changing authority after a good initial check must leave every claim field intact."""
    _install_inputs(monkeypatch, schema=schema)
    current = NOW + timedelta(seconds=1)
    monkeypatch.setattr(runtime, "timezone", SimpleNamespace(now=lambda: current))
    dispatcher = runtime.get_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    event = make_event()
    _ledger(event)
    with repo.atomic():
        repo.enqueue(event, created_at=event.recorded_at, available_at=event.recorded_at)
    before = SystemAuditOutboxModel.objects.values().get()
    assert (before["status"], before["attempt_count"]) == ("pending", 0)
    assert not SystemAuditDeliveryReceiptModel.objects.exists()
    trace = []
    publisher = runtime.DjangoSystemAuditDeliveryReceiptPublisher
    preflight = publisher.preflight
    actor = _ActorReader.get_current
    scope = _ScopeReader.get_current
    load = runtime.load_system_audit_runtime_config

    def inspect_sink(self):
        nonlocal current
        result = preflight(self)
        trace.append("sink")
        if change == "sink_clock_reversed":
            # Both observations remain within the original grant, including the second read.
            current = NOW
        if change == "expired":
            current = NOW + timedelta(hours=1)
        if change == "clock_naive":
            current = NOW.replace(tzinfo=None)
        if change == "publisher_alias":
            monkeypatch.setattr(publisher, "database_alias", "other")
        if change == "alias":
            monkeypatch.setattr(_ScopeReader, "database_alias", "other")
        return result

    def read_actor(self, **kwargs):
        nonlocal current
        if trace:
            if change == "revoked":
                return None
            if change == "reader_error":
                raise RuntimeError("private authority failure")
            if change == "expires_during_read":
                current = NOW + timedelta(hours=1)
            if change == "clock_reversed":
                current = NOW
            if change == "alias_during_read":
                monkeypatch.setattr(_ActorReader, "database_alias", "other")
            if change == "role":
                return replace(actor(self, **kwargs), role="changed")
            if change == "actor":
                return replace(actor(self, **kwargs), actor_id="django-user:8", user_id=8)
        return actor(self, **kwargs)

    def read_scope(self, **kwargs):
        facts = scope(self, **kwargs)
        if trace and change == "owner":
            return replace(facts, owner_id="owner:changed")
        if trace and change == "actor":
            return replace(facts, actor_id="django-user:8", user_id=8)
        return facts

    def read_binding(**kwargs):
        binding = load(**kwargs)
        if trace and change == "load_failure":
            raise RuntimeError("private binding failure")
        if trace and change == "schema":
            other = (
                SYSTEM_AUDIT_SCOPE_SCHEMA_V3
                if schema == SYSTEM_AUDIT_SCOPE_SCHEMA_V1
                else SYSTEM_AUDIT_SCOPE_SCHEMA_V1
            )
            return replace(
                binding, authority_selector=replace(binding.authority_selector, scope_schema=other)
            )
        if trace and change == "binding":
            return replace(binding, snapshot_hash="e" * 64)
        if trace and change == "disabled":
            return replace(binding, outbox_enabled=False)
        return binding

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected claim or delivery")

    monkeypatch.setattr(publisher, "preflight", inspect_sink)
    monkeypatch.setattr(publisher, "publish", forbidden)
    monkeypatch.setattr(DjangoSystemAuditOutboxRepository, "claim_reconciled", forbidden)
    monkeypatch.setattr(_ActorReader, "get_current", read_actor)
    monkeypatch.setattr(_ScopeReader, "get_current", read_scope)
    monkeypatch.setattr(runtime, "load_system_audit_runtime_config", read_binding)
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as error:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("audit-worker", NOW, 1))
    assert error.value.reason_code == "authority_unavailable"
    assert trace == ["sink"]
    assert SystemAuditOutboxModel.objects.values().get() == before
    assert not SystemAuditDeliveryReceiptModel.objects.exists()


@pytest.mark.parametrize("schema", [SYSTEM_AUDIT_SCOPE_SCHEMA_V1, SYSTEM_AUDIT_SCOPE_SCHEMA_V3])
def test_dispatch_keeps_historical_due_cutoff_under_current_grant(
    monkeypatch: pytest.MonkeyPatch, schema: str
) -> None:
    """A live grant does not advance historical queue eligibility."""
    _install_inputs(monkeypatch, schema=schema)
    dispatcher = runtime.get_system_audit_outbox_dispatcher()
    repo = dispatcher._repository
    event = make_event()
    _ledger(event)
    due = NOW + timedelta(minutes=1)
    with repo.atomic():
        repo.enqueue(event, created_at=event.recorded_at, available_at=due)
    assert dispatcher.execute(DispatchSystemAuditOutboxCommand("old", NOW, 1)).outcome == "noop"
    row = SystemAuditOutboxModel.objects.get()
    assert (row.status, row.attempt_count) == ("pending", 0)
    assert not SystemAuditDeliveryReceiptModel.objects.exists()
    assert dispatcher.execute(DispatchSystemAuditOutboxCommand("due", due, 1)).delivered == 1
    assert SystemAuditDeliveryReceiptModel.objects.count() == 1
