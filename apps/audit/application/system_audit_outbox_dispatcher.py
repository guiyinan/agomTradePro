"""Dormant application contract for claiming and publishing audit outbox rows.

This module intentionally has no Django or publisher implementation import.  A
composition root may inject the infrastructure repository and a concrete
publisher later; until then the contract only proves claim ownership, stable
failure handling, and bounded batch accounting.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from apps.audit.application.system_audit_composition import (
    CanonicalSystemAuditPublisherPreflight,
    CanonicalSystemAuditPublishReceipt,
    SystemAuditCompositionUnavailable,
    SystemAuditPublisherContractViolation,
    inspect_canonical_system_audit_publisher,
)
from apps.audit.application.system_audit_query import SystemAuditReaderContext
from apps.audit.domain.system_audit_event import AuditScopeRef, SystemAuditEvent


class SystemAuditOutboxDispatchUnavailable(Exception):
    """The dispatcher cannot claim or finalize a requested outbox row."""

    def __init__(self, message: str, *, reason_code: str = "dispatch_unavailable") -> None:
        super().__init__(message)
        self.reason_code = reason_code


class SystemAuditOutboxDispatchConflict(Exception):
    """A claim token or transition no longer belongs to this dispatcher."""


class SystemAuditOutboxPublisher(Protocol):
    """Injected durable side-effect boundary with exact-preservation receipt."""

    def preflight(self) -> CanonicalSystemAuditPublisherPreflight:
        """Return the explicit durable-sink capability before any claim."""

    def publish(self, event: SystemAuditEvent) -> CanonicalSystemAuditPublishReceipt:
        """Publish one immutable event and return an exact preservation receipt."""


class SystemAuditOutboxAuthorityPreflight(Protocol):
    """Injected server-issued authority check required before an outbox claim."""

    def __call__(self, *, as_of: datetime) -> SystemAuditReaderContext:
        """Return the scoped authority valid at the exact dispatch cutoff."""


@dataclass(frozen=True, slots=True)
class SystemAuditOutboxClaimDTO:
    """Claim returned by an infrastructure repository."""

    outbox_id: UUID
    event: SystemAuditEvent
    worker_id: str
    claim_token: str
    claimed_at: datetime
    attempt_count: int
    prior_receipt: CanonicalSystemAuditPublishReceipt | None = None
    exhausted: bool = False
    unresolved_failed: int = 0


@runtime_checkable
class _ReconciledRepository(Protocol):
    def claim_reconciled(
        self, *, worker_id: str, as_of: datetime, limit: int, scope: AuditScopeRef, sink_id: str
    ) -> tuple[SystemAuditOutboxClaimDTO, ...]:
        """Reserve eligible claims after reconciling the durable sink."""
        ...


@runtime_checkable
class _StreamFailureRepository(Protocol):
    """Atomic transition for a failed head and its unpublished successors."""

    def mark_failed_stream(
        self, *, claims: tuple[SystemAuditOutboxClaimDTO, ...], error_code: str, failed_at: datetime
    ) -> None:
        """Check all tokens before failing the head and deferring its suffix."""


@runtime_checkable
class _BatchDeliveryRepository(Protocol):
    """Optional atomic completion port for validated durable receipts."""

    def mark_delivered_batch(
        self, *, claims: tuple[SystemAuditOutboxClaimDTO, ...], delivered_at: datetime
    ) -> None:
        """Commit all matching claims together or raise without completing any."""


class SystemAuditOutboxDispatchRepository(Protocol):
    """Minimal repository port used by the application dispatcher."""

    def claim_due(
        self, *, worker_id: str, as_of: datetime, limit: int
    ) -> tuple[SystemAuditOutboxClaimDTO, ...]:
        """Claim due rows under one repository unit of work."""

    def mark_delivered(
        self,
        *,
        outbox_id: UUID,
        worker_id: str,
        claim_token: str,
        delivered_at: datetime,
    ) -> object:
        """Finalize one claim as delivered."""

    def mark_failed(
        self,
        *,
        outbox_id: UUID,
        worker_id: str,
        claim_token: str,
        error_code: str,
        failed_at: datetime,
    ) -> object:
        """Finalize one claim as failed without exception text."""


class SystemAuditOutboxDispatchUnitOfWork(Protocol):
    """One same-alias transaction boundary for claim and finalization."""

    def __enter__(self) -> None:
        """Enter the private repository transaction."""

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """Exit and commit/rollback the private repository transaction."""


@dataclass(frozen=True, slots=True)
class DispatchSystemAuditOutboxCommand:
    """Bounded worker dispatch request."""

    worker_id: str
    as_of: datetime
    limit: int = 20


@dataclass(frozen=True, slots=True)
class DispatchSystemAuditOutboxResult:
    """Stable batch outcome counters."""

    requested: int
    claimed: int
    delivered: int
    failed: int
    unresolved_failed: int = 0

    @property
    def outcome(self) -> str:
        """Publish a task-contract-compatible business outcome."""

        if self.failed or self.unresolved_failed:
            return "partial" if self.delivered else "failed"
        return "success" if self.delivered else "noop"


@dataclass(frozen=True, slots=True)
class BlockedSystemAuditOutboxDispatchResult:
    """Stable result for a dispatch request blocked before any claim."""

    requested: int
    reason_code: str
    claimed: int = 0
    delivered: int = 0
    failed: int = 0

    @property
    def outcome(self) -> str:
        """Return the business outcome required for a blocked task."""

        return "blocked"

    def as_task_result(self) -> dict[str, object]:
        """Return bounded Celery task fields without exception text."""

        return {
            "outcome": self.outcome,
            "success": False,
            "reason_code": self.reason_code,
            "requested": self.requested,
            "claimed": self.claimed,
            "delivered": self.delivered,
            "succeeded": self.delivered,
            "stored": self.delivered,
            "failed": self.failed,
        }


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DispatchSystemAuditOutboxUseCase:
    """Claim and publish a bounded batch after authority and sink preflight."""

    __slots__ = (
        "_repository",
        "_publisher",
        "_unit_of_work",
        "_authority_preflight",
        "_claim_preflight",
        "_claim_clock",
    )

    def __init__(
        self,
        repository: SystemAuditOutboxDispatchRepository,
        publisher: SystemAuditOutboxPublisher,
        unit_of_work: SystemAuditOutboxDispatchUnitOfWork,
        *,
        authority_preflight: SystemAuditOutboxAuthorityPreflight | None = None,
        claim_preflight: SystemAuditOutboxAuthorityPreflight | None = None,
        claim_clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._repository = repository
        self._publisher = publisher
        self._unit_of_work = unit_of_work
        self._authority_preflight = authority_preflight
        self._claim_preflight = authority_preflight if claim_preflight is None else claim_preflight
        self._claim_clock = claim_clock

    def execute(self, command: DispatchSystemAuditOutboxCommand) -> DispatchSystemAuditOutboxResult:
        """Claim, publish, and finalize one bounded batch."""

        self._validate(command)
        entered = self._read_claim_clock()
        authority = self._preflight_authority(command)
        try:
            publisher, preflight = inspect_canonical_system_audit_publisher(self._publisher)
        except SystemAuditCompositionUnavailable as error:
            raise SystemAuditOutboxDispatchUnavailable(
                "system audit publisher preflight is unavailable",
                reason_code=error.reason_code,
            ) from None
        self._recheck_before_claim(authority, entered)
        claimed: tuple[SystemAuditOutboxClaimDTO, ...]
        try:
            with self._unit_of_work:
                if isinstance(self._repository, _ReconciledRepository):
                    claimed = self._repository.claim_reconciled(
                        worker_id=command.worker_id,
                        as_of=command.as_of,
                        limit=command.limit,
                        scope=authority.scope,
                        sink_id=preflight.sink_id,
                    )
                else:
                    claimed = self._repository.claim_due(
                        worker_id=command.worker_id, as_of=command.as_of, limit=command.limit
                    )
        except SystemAuditOutboxDispatchUnavailable:
            raise
        except Exception as error:
            raise SystemAuditOutboxDispatchUnavailable("outbox claim failed") from error

        batch = (
            self._repository
            if len(claimed) > 1 and isinstance(self._repository, _BatchDeliveryRepository)
            else None
        )
        verified: list[SystemAuditOutboxClaimDTO] = []
        delivered = 0
        failed = 0
        stalled: set[str] = set()
        for index, item in enumerate(claimed):
            stream = item.event.stream_id
            if stream in stalled:
                continue
            code = ""
            if item.exhausted:
                code = "retry_exhausted"
            else:
                try:
                    receipt = item.prior_receipt or publisher.publish(item.event)
                    if not isinstance(receipt, CanonicalSystemAuditPublishReceipt):
                        raise SystemAuditPublisherContractViolation(
                            "publisher returned no canonical preservation receipt"
                        )
                    receipt.validate_for(item.event, expected_sink_id=preflight.sink_id)
                except SystemAuditPublisherContractViolation:
                    code = "publisher_contract_violation"
                except Exception:
                    code = "publisher_error"
            if code:
                stalled.add(stream)
                suffix = tuple(row for row in claimed[index:] if row.event.stream_id == stream)
                self._fail_stream(suffix, code, command.as_of)
                failed += len(suffix)
                continue
            if batch is not None:
                verified.append(item)
                continue
            try:
                with self._unit_of_work:
                    self._repository.mark_delivered(
                        outbox_id=item.outbox_id,
                        worker_id=item.worker_id,
                        claim_token=item.claim_token,
                        delivered_at=command.as_of,
                    )
            except Exception as error:
                raise SystemAuditOutboxDispatchConflict(
                    "outbox delivery transition was not committed"
                ) from error
            delivered += 1
        if batch is not None and verified:
            try:
                with self._unit_of_work:
                    batch.mark_delivered_batch(claims=tuple(verified), delivered_at=command.as_of)
            except Exception as error:
                raise SystemAuditOutboxDispatchConflict(
                    "outbox batch delivery was not committed"
                ) from error
            delivered = len(verified)
        return DispatchSystemAuditOutboxResult(
            requested=command.limit,
            claimed=len(claimed),
            delivered=delivered,
            failed=failed,
            unresolved_failed=claimed[0].unresolved_failed if claimed else 0,
        )

    def _fail_stream(
        self, claims: tuple[SystemAuditOutboxClaimDTO, ...], code: str, failed_at: datetime
    ) -> None:
        try:
            with self._unit_of_work:
                # A legacy partial delivery may already have completed an
                # intervening row. Only group genuinely contiguous claims.
                contiguous = all(
                    current.event.predecessor_hash == previous.event.content_hash
                    for previous, current in zip(claims, claims[1:], strict=False)
                )
                if (
                    len(claims) > 1
                    and contiguous
                    and isinstance(self._repository, _StreamFailureRepository)
                ):
                    self._repository.mark_failed_stream(
                        claims=claims, error_code=code, failed_at=failed_at
                    )
                    return
                for i, item in enumerate(claims):
                    self._repository.mark_failed(
                        outbox_id=item.outbox_id,
                        worker_id=item.worker_id,
                        claim_token=item.claim_token,
                        error_code=code if i == 0 else "predecessor_unconfirmed",
                        failed_at=failed_at,
                    )
        except Exception as error:
            raise SystemAuditOutboxDispatchConflict(
                "outbox failure transition was not committed"
            ) from error

    def _read_claim_clock(self) -> datetime:
        """Use only the trusted clock for ordering checks, never the queue cutoff."""

        try:
            observed = self._claim_clock()
            if not isinstance(observed, datetime) or observed.utcoffset() is None:
                raise ValueError("invalid dispatch clock")
            return observed
        except Exception:
            raise SystemAuditOutboxDispatchUnavailable(
                "system audit authority clock is unavailable",
                reason_code="authority_unavailable",
            ) from None

    def _recheck_before_claim(self, original: SystemAuditReaderContext, entered: datetime) -> None:
        """Recheck the same grant after sink inspection, outside the claim transaction."""

        try:
            started = self._read_claim_clock()
            if (
                self._claim_preflight is None
                or started < entered
                or not original.can_read_at(started)
            ):
                raise ValueError("dispatch authority expired before claim")
            current = self._claim_preflight(as_of=started)
            finished = self._read_claim_clock()
            if (
                type(current) is not SystemAuditReaderContext
                or current != original
                or finished < started
                or not current.can_read_at(started)
                or not current.can_read_at(finished)
                or not original.can_read_at(finished)
            ):
                raise ValueError("dispatch authority changed before claim")
        except Exception:
            raise SystemAuditOutboxDispatchUnavailable(
                "system audit authority is unavailable",
                reason_code="authority_unavailable",
            ) from None

    def _preflight_authority(
        self, command: DispatchSystemAuditOutboxCommand
    ) -> SystemAuditReaderContext:
        """Require provider-issued authority before publisher or repository access."""

        if self._authority_preflight is None:
            raise SystemAuditOutboxDispatchUnavailable(
                "system audit authority preflight is not wired",
                reason_code="authority_not_wired",
            )
        try:
            context = self._authority_preflight(as_of=command.as_of)
        except SystemAuditCompositionUnavailable:
            raise SystemAuditOutboxDispatchUnavailable(
                "system audit authority is unavailable",
                reason_code="authority_unavailable",
            ) from None
        except Exception:
            raise SystemAuditOutboxDispatchUnavailable(
                "system audit authority is unavailable",
                reason_code="authority_unavailable",
            ) from None
        if type(context) is not SystemAuditReaderContext or not context.can_read_at(command.as_of):
            raise SystemAuditOutboxDispatchUnavailable(
                "system audit authority is unavailable",
                reason_code="authority_unavailable",
            )

        return context

    @staticmethod
    def _validate(command: DispatchSystemAuditOutboxCommand) -> None:
        if not isinstance(command.worker_id, str) or not command.worker_id:
            raise SystemAuditOutboxDispatchUnavailable("worker_id is required")
        if command.as_of.tzinfo is None or command.as_of.utcoffset() is None:
            raise SystemAuditOutboxDispatchUnavailable("as_of must be timezone-aware")
        if (
            not isinstance(command.limit, int)
            or isinstance(command.limit, bool)
            or not 0 < command.limit <= 100
        ):
            raise SystemAuditOutboxDispatchUnavailable("limit must be between 1 and 100")


__all__ = [
    "BlockedSystemAuditOutboxDispatchResult",
    "DispatchSystemAuditOutboxCommand",
    "DispatchSystemAuditOutboxResult",
    "DispatchSystemAuditOutboxUseCase",
    "SystemAuditOutboxClaimDTO",
    "SystemAuditOutboxDispatchConflict",
    "SystemAuditOutboxDispatchRepository",
    "SystemAuditOutboxDispatchUnavailable",
    "SystemAuditOutboxPublisher",
    "SystemAuditOutboxAuthorityPreflight",
]
