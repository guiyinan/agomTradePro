from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

import pytest

from apps.audit.application.system_audit_composition import (
    CanonicalSystemAuditPublisherPreflight,
    CanonicalSystemAuditPublishReceipt,
    system_audit_authority_content_hash,
)
from apps.audit.application.system_audit_outbox_dispatcher import (
    DispatchSystemAuditOutboxCommand,
    DispatchSystemAuditOutboxUseCase,
    SystemAuditOutboxClaimDTO,
    SystemAuditOutboxDispatchConflict,
    SystemAuditOutboxDispatchUnavailable,
)
from apps.audit.application.system_audit_query import SystemAuditReaderContext
from apps.audit.domain.system_audit_event import SystemAuditEvent
from tests.unit.audit.test_system_audit_event import make_event

NOW = datetime(2026, 8, 14, 12, 0, 0, 123456, tzinfo=UTC)


class UnitOfWork:
    def __init__(self) -> None:
        self.depth = 0

    def __enter__(self) -> None:
        self.depth += 1

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.depth -= 1


class AuthorityPreflight:
    def __init__(
        self,
        context: SystemAuditReaderContext | object,
        *,
        calls: list[str] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.context = context
        self.calls = calls if calls is not None else []
        self.error = error
        self.as_of_values: list[datetime] = []

    def __call__(self, *, as_of: datetime) -> SystemAuditReaderContext:
        self.calls.append("authority_preflight")
        self.as_of_values.append(as_of)
        if self.error is not None:
            raise self.error
        return cast(SystemAuditReaderContext, self.context)


class Publisher:
    def __init__(
        self,
        *,
        fail: bool = False,
        fail_event_ids: set[str] | None = None,
        calls: list[str] | None = None,
    ) -> None:
        self.events = []
        self.fail = fail
        self.fail_event_ids = fail_event_ids or set()
        self.calls = calls if calls is not None else []
        self.preflight_calls = 0

    def preflight(self) -> CanonicalSystemAuditPublisherPreflight:
        self.calls.append("publisher_preflight")
        self.preflight_calls += 1
        return CanonicalSystemAuditPublisherPreflight(
            sink_id="test-sink",
            sink_kind="durable",
        )

    def publish(self, event: object) -> CanonicalSystemAuditPublishReceipt:
        if self.fail or getattr(event, "event_id", None) in self.fail_event_ids:
            raise RuntimeError("secret publisher detail must not escape")
        self.events.append(event)
        return CanonicalSystemAuditPublishReceipt.from_event(
            event,
            sink_id="test-sink",
            delivery_id=f"delivery:{event.event_id}",
            published_at=NOW,
        )


class Repository:
    def __init__(
        self,
        claim: SystemAuditOutboxClaimDTO | tuple[SystemAuditOutboxClaimDTO, ...],
        *,
        calls: list[str] | None = None,
    ) -> None:
        self.claims = (claim,) if isinstance(claim, SystemAuditOutboxClaimDTO) else claim
        self.delivered = []
        self.failed = []
        self.calls = calls if calls is not None else []
        self.claim_calls = 0
        self.cutoffs: list[datetime] = []

    def claim_due(
        self, *, worker_id: str, as_of: datetime, limit: int
    ) -> tuple[SystemAuditOutboxClaimDTO, ...]:
        self.calls.append("claim_due")
        self.claim_calls += 1
        self.cutoffs.append(as_of)
        if limit < 1:
            return ()
        return tuple(
            SystemAuditOutboxClaimDTO(
                outbox_id=claim.outbox_id,
                event=claim.event,
                worker_id=worker_id,
                claim_token=claim.claim_token,
                claimed_at=claim.claimed_at,
                attempt_count=claim.attempt_count,
            )
            for claim in self.claims[:limit]
        )

    def mark_delivered(self, **kwargs: object) -> object:
        self.delivered.append(kwargs)
        return object()

    def mark_failed(self, **kwargs: object) -> object:
        self.failed.append(kwargs)
        return object()


def _claim(
    *,
    outbox_id: UUID = UUID("00000000-0000-0000-0000-000000000001"),
    event: SystemAuditEvent | None = None,
) -> SystemAuditOutboxClaimDTO:
    return SystemAuditOutboxClaimDTO(
        outbox_id=outbox_id,
        event=make_event() if event is None else event,
        worker_id="worker-1",
        claim_token="claim-token",
        claimed_at=NOW,
        attempt_count=1,
    )


def _authority_context() -> SystemAuditReaderContext:
    recorded_at = NOW - timedelta(minutes=5)
    valid_until = NOW + timedelta(minutes=5)
    return SystemAuditReaderContext._from_authority(
        authority_source_id="audit-authority-bundle:test",
        authority_source_version="v1-test",
        actor_id="django-user:7",
        user_id=7,
        tenant_id="tenant:primary",
        owner_id="owner:research",
        authority_content_hash=system_audit_authority_content_hash(
            source_id="audit-authority-bundle:test",
            source_version="v1-test",
            actor_id="django-user:7",
            user_id=7,
            tenant_id="tenant:primary",
            owner_id="owner:research",
            is_authenticated=True,
            is_staff=True,
            role="audit_reader",
            authority_state="active",
            recorded_at=recorded_at,
            valid_until=valid_until,
        ),
        is_authenticated=True,
        is_staff=True,
        role="audit_reader",
        authority_state="active",
        authority_recorded_at=recorded_at,
        authority_valid_until=valid_until,
    )


def _use_case(
    repository: Repository,
    publisher: Publisher,
    *,
    authority_preflight: AuthorityPreflight | None = None,
) -> DispatchSystemAuditOutboxUseCase:
    return DispatchSystemAuditOutboxUseCase(
        repository,
        publisher,
        UnitOfWork(),
        claim_clock=lambda: NOW,
        authority_preflight=authority_preflight or AuthorityPreflight(_authority_context()),
    )


def test_dispatch_success_returns_stable_counters_and_outcome() -> None:
    repository = Repository(_claim())
    publisher = Publisher()
    result = _use_case(repository, publisher).execute(
        DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW)
    )
    assert (result.requested, result.claimed, result.delivered, result.failed) == (20, 1, 1, 0)
    assert result.outcome == "success"
    assert len(publisher.events) == 1
    assert len(repository.delivered) == 1


def test_dispatch_authority_preflight_runs_before_publisher_and_claim() -> None:
    calls: list[str] = []
    repository = Repository(_claim(), calls=calls)
    publisher = Publisher(calls=calls)
    authority = AuthorityPreflight(_authority_context(), calls=calls)

    result = DispatchSystemAuditOutboxUseCase(
        repository,
        publisher,
        UnitOfWork(),
        claim_clock=lambda: NOW + timedelta(seconds=20),
        authority_preflight=authority,
    ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))

    assert result.outcome == "success"
    assert calls == [
        "authority_preflight",
        "publisher_preflight",
        "authority_preflight",
        "claim_due",
    ]
    assert authority.as_of_values == [NOW, NOW + timedelta(seconds=20)]
    assert repository.cutoffs == [NOW]


@pytest.mark.parametrize("failure", ["unavailable", "naive"])
def test_dispatch_rejects_invalid_entry_clock_before_sink(failure: str) -> None:
    def clock() -> datetime:
        if failure == "unavailable":
            raise RuntimeError("private clock failure")
        return NOW.replace(tzinfo=None)

    repository = Repository(_claim())
    publisher = Publisher()
    dispatcher = DispatchSystemAuditOutboxUseCase(
        repository,
        publisher,
        UnitOfWork(),
        authority_preflight=AuthorityPreflight(_authority_context()),
        claim_clock=clock,
    )
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as error:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("audit-worker", NOW, 1))
    assert error.value.reason_code == "authority_unavailable"
    assert publisher.preflight_calls == repository.claim_calls == 0
    assert not publisher.events


def test_dispatch_blocks_claim_due_if_fresh_read_loses_authority() -> None:
    repository = Repository(_claim())
    publisher = Publisher()
    authority = AuthorityPreflight(_authority_context())
    fresh = AuthorityPreflight(None)
    dispatcher = DispatchSystemAuditOutboxUseCase(
        repository,
        publisher,
        UnitOfWork(),
        authority_preflight=authority,
        claim_preflight=fresh,
        claim_clock=lambda: NOW + timedelta(seconds=1),
    )
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as error:
        dispatcher.execute(DispatchSystemAuditOutboxCommand("audit-worker", NOW, 1))
    assert error.value.reason_code == "authority_unavailable"
    assert authority.as_of_values == [NOW]
    assert fresh.as_of_values == [NOW + timedelta(seconds=1)]
    assert publisher.preflight_calls == 1
    assert repository.claim_calls == 0 and not publisher.events


@pytest.mark.parametrize(
    "authority",
    [
        AuthorityPreflight(
            _authority_context(),
            error=RuntimeError("provider failure"),
        ),
        AuthorityPreflight(object()),
    ],
)
def test_dispatch_authority_failure_or_substitution_blocks_before_sink_or_claim(
    authority: AuthorityPreflight,
) -> None:
    repository = Repository(_claim())
    publisher = Publisher()

    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as exc_info:
        DispatchSystemAuditOutboxUseCase(
            repository,
            publisher,
            UnitOfWork(),
            claim_clock=lambda: NOW,
            authority_preflight=authority,
        ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))

    assert exc_info.value.reason_code == "authority_unavailable"
    assert publisher.preflight_calls == 0
    assert repository.claim_calls == 0
    assert repository.delivered == []
    assert repository.failed == []


def test_dispatch_missing_authority_preflight_blocks_before_sink_or_claim() -> None:
    repository = Repository(_claim())
    publisher = Publisher()

    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as exc_info:
        DispatchSystemAuditOutboxUseCase(
            repository,
            publisher,
            UnitOfWork(),
        ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))

    assert exc_info.value.reason_code == "authority_not_wired"
    assert publisher.preflight_calls == 0
    assert repository.claim_calls == 0


def test_dispatch_publisher_failure_is_bounded_and_marks_failed() -> None:
    repository = Repository(_claim())
    result = _use_case(repository, Publisher(fail=True)).execute(
        DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW)
    )
    assert (result.claimed, result.delivered, result.failed) == (1, 0, 1)
    assert result.outcome == "failed"
    assert repository.failed[0]["error_code"] == "publisher_error"


def test_dispatch_rejects_publisher_without_exact_preservation_receipt() -> None:
    """Generic/memory-style publishers are rejected before any claim."""

    class NonCanonicalPublisher:
        def publish(self, event: object) -> None:
            del event
            return None

    repository = Repository(_claim())
    with pytest.raises(SystemAuditOutboxDispatchUnavailable) as exc_info:
        DispatchSystemAuditOutboxUseCase(
            repository,
            NonCanonicalPublisher(),
            UnitOfWork(),
            claim_clock=lambda: NOW,
            authority_preflight=AuthorityPreflight(_authority_context()),
        ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))

    assert exc_info.value.reason_code == "publisher_contract_unavailable"
    assert repository.delivered == []
    assert repository.failed == []


def test_dispatch_rejects_receipt_without_durable_delivery_proof() -> None:
    class EventOnlyPublisher:
        def preflight(self) -> CanonicalSystemAuditPublisherPreflight:
            return CanonicalSystemAuditPublisherPreflight(
                sink_id="test-sink",
                sink_kind="durable",
            )

        def publish(self, event: SystemAuditEvent) -> CanonicalSystemAuditPublishReceipt:
            return CanonicalSystemAuditPublishReceipt.from_event(event)

    repository = Repository(_claim())
    result = DispatchSystemAuditOutboxUseCase(
        repository,
        EventOnlyPublisher(),
        UnitOfWork(),
        claim_clock=lambda: NOW,
        authority_preflight=AuthorityPreflight(_authority_context()),
    ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))

    assert (result.claimed, result.delivered, result.failed) == (1, 0, 1)
    assert result.outcome == "failed"
    assert repository.failed[0]["error_code"] == "publisher_contract_violation"


def test_dispatch_rejects_receipt_from_a_sink_other_than_preflight() -> None:
    class SinkSubstitutingPublisher:
        def preflight(self) -> CanonicalSystemAuditPublisherPreflight:
            return CanonicalSystemAuditPublisherPreflight(
                sink_id="audit-db-primary",
                sink_kind="durable",
            )

        def publish(self, event: SystemAuditEvent) -> CanonicalSystemAuditPublishReceipt:
            return CanonicalSystemAuditPublishReceipt.from_event(
                event,
                sink_id="audit-db-replica",
                delivery_id=f"delivery:{event.event_id}",
                published_at=NOW,
            )

    repository = Repository(_claim())
    result = DispatchSystemAuditOutboxUseCase(
        repository,
        SinkSubstitutingPublisher(),
        UnitOfWork(),
        claim_clock=lambda: NOW,
        authority_preflight=AuthorityPreflight(_authority_context()),
    ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))

    assert (result.claimed, result.delivered, result.failed) == (1, 0, 1)
    assert result.outcome == "failed"
    assert repository.failed[0]["error_code"] == "publisher_contract_violation"


def test_dispatch_classifies_noncanonical_receipt_payload_as_contract_failure() -> None:
    class MalformedPayloadPublisher:
        def preflight(self) -> CanonicalSystemAuditPublisherPreflight:
            return CanonicalSystemAuditPublisherPreflight(
                sink_id="test-sink",
                sink_kind="durable",
            )

        def publish(self, event: SystemAuditEvent) -> CanonicalSystemAuditPublishReceipt:
            receipt = CanonicalSystemAuditPublishReceipt.from_event(
                event,
                sink_id="test-sink",
                delivery_id=f"delivery:{event.event_id}",
                published_at=NOW,
            )
            return replace(receipt, canonical_payload={"invalid": object()})

    repository = Repository(_claim())
    result = DispatchSystemAuditOutboxUseCase(
        repository,
        MalformedPayloadPublisher(),
        UnitOfWork(),
        claim_clock=lambda: NOW,
        authority_preflight=AuthorityPreflight(_authority_context()),
    ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))

    assert (result.claimed, result.delivered, result.failed) == (1, 0, 1)
    assert repository.failed[0]["error_code"] == "publisher_contract_violation"


def test_dispatch_classifies_type_coerced_receipt_payload_as_contract_failure() -> None:
    class TypeCoercingPublisher:
        def preflight(self) -> CanonicalSystemAuditPublisherPreflight:
            return CanonicalSystemAuditPublisherPreflight(
                sink_id="test-sink",
                sink_kind="durable",
            )

        def publish(self, event: SystemAuditEvent) -> CanonicalSystemAuditPublishReceipt:
            receipt = CanonicalSystemAuditPublishReceipt.from_event(
                event,
                sink_id="test-sink",
                delivery_id=f"delivery:{event.event_id}",
                published_at=NOW,
            )
            payload = dict(receipt.canonical_payload)
            payload["reason_codes"] = tuple(payload["reason_codes"])
            return replace(receipt, canonical_payload=payload)

    repository = Repository(_claim())
    result = DispatchSystemAuditOutboxUseCase(
        repository,
        TypeCoercingPublisher(),
        UnitOfWork(),
        claim_clock=lambda: NOW,
        authority_preflight=AuthorityPreflight(_authority_context()),
    ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))

    assert (result.claimed, result.delivered, result.failed) == (1, 0, 1)
    assert repository.failed[0]["error_code"] == "publisher_contract_violation"


def test_dispatch_mixed_batch_reports_partial_and_keeps_each_transition() -> None:
    first = _claim()
    second = _claim(
        outbox_id=UUID("00000000-0000-0000-0000-000000000002"),
        event=make_event(event_id="evt-2", idempotency_key="fetch:run-2"),
    )
    repository = Repository((first, second))
    result = _use_case(
        repository,
        Publisher(fail_event_ids={"evt-2"}),
    ).execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW, limit=2))

    assert (result.requested, result.claimed, result.delivered, result.failed) == (2, 2, 1, 1)
    assert result.outcome == "partial"
    assert [item["outbox_id"] for item in repository.delivered] == [first.outbox_id]
    assert [item["outbox_id"] for item in repository.failed] == [second.outbox_id]


def test_dispatch_empty_batch_is_noop() -> None:
    repository = Repository(())
    result = _use_case(repository, Publisher()).execute(
        DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW)
    )
    assert (result.claimed, result.delivered, result.failed) == (0, 0, 0)
    assert result.outcome == "noop"


def test_dispatch_rejects_invalid_command_and_transition_failure() -> None:
    repository = Repository(_claim())
    use_case = _use_case(repository, Publisher())
    with pytest.raises(Exception, match="limit"):
        use_case.execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW, limit=0))

    def broken_delivered(**kwargs: object) -> object:
        del kwargs
        raise RuntimeError("transition")

    repository.mark_delivered = broken_delivered  # type: ignore[method-assign]
    with pytest.raises(SystemAuditOutboxDispatchConflict, match="transition"):
        use_case.execute(DispatchSystemAuditOutboxCommand(worker_id="worker-1", as_of=NOW))
