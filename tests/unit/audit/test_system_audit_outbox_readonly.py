"""Exact outbox reads avoid row locks only in the read-only scope."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from apps.audit.infrastructure import system_audit_event_outbox_coordinator as coordinator
from apps.audit.infrastructure.system_audit_event_codec import encode
from apps.audit.infrastructure.system_audit_outbox_models import SystemAuditOutboxModel
from apps.audit.infrastructure.system_audit_outbox_repository import (
    DjangoSystemAuditOutboxRepository,
    SystemAuditOutboxConflict,
    SystemAuditOutboxCorruption,
)
from tests.unit.audit.test_system_audit_event import NOW, make_event


def _row() -> SystemAuditOutboxModel:
    event = make_event()
    return SystemAuditOutboxModel(
        outbox_id=uuid4(),
        event_id=event.event_id,
        idempotency_key=event.idempotency_key,
        payload_hash=event.content_hash,
        payload=encode(event),
        status=SystemAuditOutboxModel.STATUS_PENDING,
        attempt_count=0,
        available_at=NOW,
        created_at=NOW,
        updated_at=NOW,
    )


@pytest.mark.parametrize("lock", [None, True, False])
@pytest.mark.parametrize("corrupt", [True, False])
def test_targeted_winners_validate_same_payload_with_or_without_lock(
    monkeypatch: pytest.MonkeyPatch, lock: bool | None, corrupt: bool
) -> None:
    event = make_event()
    row = _row()
    if corrupt:
        row.payload_hash = "invalid"
    query = Mock()
    locked = query.select_for_update.return_value
    query.filter.return_value.order_by.return_value = [row]
    locked.filter.return_value.order_by.return_value = [row]
    using = Mock(return_value=query)
    monkeypatch.setattr(SystemAuditOutboxModel._default_manager, "using", using)
    repository = DjangoSystemAuditOutboxRepository()

    options = {} if lock is None else {"lock": lock}
    if corrupt:
        with pytest.raises(SystemAuditOutboxCorruption):
            repository.get_identity_winners_targeted((event,), **options)
    else:
        winners = repository.get_identity_winners_targeted((event,), **options)
        assert winners[event.event_id].event == event
    using.assert_called_once_with("default")
    assert query.select_for_update.call_count == int(lock is not False)


@pytest.mark.parametrize("lock", [True, False])
def test_targeted_winners_reject_different_event_with_same_idempotency(
    monkeypatch: pytest.MonkeyPatch, lock: bool
) -> None:
    row = _row()
    query = Mock()
    query.filter.return_value.order_by.return_value = [row]
    query.select_for_update.return_value.filter.return_value.order_by.return_value = [row]
    monkeypatch.setattr(SystemAuditOutboxModel._default_manager, "using", Mock(return_value=query))
    event = make_event(event_id="other-event")
    with pytest.raises(SystemAuditOutboxConflict, match="another payload"):
        DjangoSystemAuditOutboxRepository().get_identity_winners_targeted((event,), lock=lock)


@pytest.mark.parametrize(
    ("read_active", "write_active", "unlocked"),
    [(True, False, True), (False, True, False), (True, True, False)],
)
def test_coordinator_only_unlocks_pure_read_scope(
    monkeypatch: pytest.MonkeyPatch, read_active: bool, write_active: bool, unlocked: bool
) -> None:
    event = make_event()
    instance = coordinator.DjangoSystemAuditEventOutboxCoordinator()
    selector = Mock(return_value={})
    monkeypatch.setattr(
        DjangoSystemAuditOutboxRepository, "get_identity_winners_targeted", selector
    )
    instance._active = write_active
    instance._read_active = read_active
    assert instance.get_exact_outbox_winner_targeted(event) is None
    if unlocked:
        selector.assert_called_once_with((event,), lock=False)
    else:
        selector.assert_called_once_with((event,))


def test_caller_owned_read_scope_does_not_open_a_write_uow(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = SimpleNamespace(
        in_atomic_block=True, atomic_blocks=[object()], get_autocommit=lambda: False
    )
    monkeypatch.setattr(coordinator, "connections", {"default": connection})
    instance = coordinator.DjangoSystemAuditEventOutboxCoordinator()
    with instance.caller_owned_readonly():
        assert instance._read_active and not instance._active
    assert not instance._read_active and not instance._active
