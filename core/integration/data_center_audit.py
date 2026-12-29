"""Composition-root facade for Data Center's canonical Audit integration.

Data Center is a platform dependency for Audit, so it must not import the
Audit app directly.  This module is the explicit cross-app composition root:
it exposes the stable Audit contracts and concrete factories needed while
keeping the Data Center app dependency graph one-way.
"""

from datetime import datetime
from typing import Any

from apps.audit.application.data_conflict_audit import (
    DataConflictAuditObservation,
    DataConflictTransition,
)
from apps.audit.application.data_decision_read_audit import (
    DataDecisionReadAuditObservation,
)
from apps.audit.application.data_failover_audit import DataFailoverAuditObservation
from apps.audit.application.data_fetch_audit import DataFetchAuditObservation
from apps.audit.application.data_freshness_audit import DataFreshnessAuditObservation
from apps.audit.application.data_provider_health_audit import (
    DataProviderHealthAuditObservation,
)
from apps.audit.application.data_publication_audit import (
    DataPublicationAuditObservation,
    DataPublicationManifestAuditObservation,
    DataPublicationRawAuditManifestReference,
    publication_audit_event_id,
)
from apps.audit.application.data_publication_rollback_audit import (
    DataPublicationRollbackAuditObservation,
)
from apps.audit.application.data_quality_audit import (
    DataQualityAuditObservation,
    DataQualityState,
    DataQualityStatusCount,
)
from apps.audit.application.data_repair_audit import (
    DataRepairAuditObservation,
    RepairPublicationEvidence,
    RepairSectionEvidence,
)
from apps.audit.application.data_validation_audit import (
    DataValidationRejectedObservation,
)
from apps.audit.application.retained_system_audit_pair import RetainedSystemAuditPair
from apps.audit.application.system_audit_composition import (
    SystemAuditCompositionUnavailable,
    SystemAuditPublisherContractViolation,
)
from apps.audit.application.system_audit_event_outbox import (
    SystemAuditEventOutboxCommit,
    SystemAuditEventOutboxConflict,
    SystemAuditEventOutboxCorruption,
    SystemAuditEventOutboxUnavailable,
)
from apps.audit.application.system_audit_query import (
    ListCorrelatedSystemAuditEventsCommand,
    ListCorrelatedSystemAuditEventsResult,
    ListCorrelatedSystemAuditEventsUseCase,
    SystemAuditQueryCorruption,
    SystemAuditQueryRepository,
    SystemAuditQueryUnavailable,
    SystemAuditReaderContext,
)
from apps.audit.domain.system_audit_event import (
    AuditCategory,
    AuditEvidenceRef,
    AuditOutcome,
    AuditScopeRef,
    AuditSeverity,
    AuditWritePolicy,
    SystemAuditEvent,
)


def get_data_conflict_audit_writer(*, environment: str, using: str) -> Any:
    """Build the Audit-owned conflict writer after Django app initialization."""

    from apps.audit.application.repository_provider import (
        get_data_conflict_audit_writer as build_writer,
    )

    return build_writer(environment=environment, using=using)


def get_data_publication_rollback_audit_writer(*, environment: str, using: str) -> Any:
    """Build the Audit-owned rollback writer after Django app initialization."""

    from apps.audit.application.repository_provider import (
        get_data_publication_rollback_audit_writer as build_writer,
    )

    return build_writer(environment=environment, using=using)


def get_data_publication_activation_audit_writer(*, environment: str, using: str) -> Any:
    """Build the canonical same-alias activation audit adapter."""

    from apps.audit.application.repository_provider import (
        get_publication_activation_audit_writer as build_writer,
    )

    return build_writer(environment=environment, using=using)


def get_data_publication_activation_audit_verifier(*, environment: str, using: str) -> Any:
    """Build the read-only verifier for one completed execution activation."""

    from apps.audit.application.repository_provider import (
        get_publication_activation_audit_verifier as build_verifier,
    )

    return build_verifier(environment=environment, using=using)


def get_data_reliability_audit_writers(*, environment: str, using: str) -> Any:
    """Build the canonical Audit writer bundle at the composition boundary."""

    from apps.audit.application.repository_provider import (
        get_data_reliability_audit_writers as build_writers,
    )

    return build_writers(environment=environment, using=using)


def preflight_data_reliability_audit_runtime(
    *, environment: str, using: str, as_of: datetime
) -> SystemAuditReaderContext:
    """Validate the canonical Audit runtime and current authority without writes."""

    from apps.audit.application.repository_provider import (
        preflight_data_reliability_audit_runtime as run_preflight,
    )

    return run_preflight(
        environment=environment,
        using=using,
        as_of=as_of,
    )


def get_data_repair_audit_writer(*, environment: str, using: str) -> Any:
    """Build the Audit-owned repair writer after Django app initialization."""

    from apps.audit.application.repository_provider import (
        get_data_repair_audit_writer as build_writer,
    )

    return build_writer(environment=environment, using=using)


def get_system_audit_event_repository() -> SystemAuditQueryRepository:
    """Build the concrete Audit event repository at the composition boundary."""

    from apps.audit.application.repository_provider import (
        get_system_audit_event_repository as build_repository,
    )

    return build_repository()


def read_data_center_retained_system_audit_pair(
    *,
    event_id: str,
    event_version: str,
    stream_id: str,
    scope: AuditScopeRef,
    using: str,
    as_of: datetime,
) -> RetainedSystemAuditPair:
    """Read one original Data Center activation event and exact Outbox pair.

    Data Center callers authenticate their own read scope before crossing this
    boundary. The Audit-owned reader provides the original stream-prefix,
    row-clock, payload-hash and caller-owned read-only checks without exposing
    an append capability.
    """

    from apps.audit.retained_system_audit_pair_composition import (
        read_retained_system_audit_pair,
    )

    return read_retained_system_audit_pair(
        event_id=event_id,
        event_version=event_version,
        stream_id=stream_id,
        scope=scope,
        using=using,
        as_of=as_of,
    )


def read_data_center_audit_snapshot(
    *, stream_id: str, scope: AuditScopeRef, using: str, as_of: datetime
) -> tuple[RetainedSystemAuditPair, ...]:
    """Reopen an approved stream in the independent reader's committed snapshot."""
    from apps.audit.retained_system_audit_stream_composition import read_retained_audit_snapshot

    return read_retained_audit_snapshot(stream_id=stream_id, scope=scope, using=using, as_of=as_of)


def read_data_center_retained_system_audit_stream(
    *,
    stream_id: str,
    scope: AuditScopeRef,
    using: str,
    as_of: datetime,
) -> tuple[RetainedSystemAuditPair, ...]:
    """Read one bounded, fully verified historical Audit/Outbox stream prefix.

    The returned pairs are read-only historical evidence.  The Audit-owned
    composition verifies the complete scoped stream and every original
    Outbox row; this facade exposes no append or repair capability.
    """

    from apps.audit.retained_system_audit_stream_composition import (
        read_retained_system_audit_stream,
    )

    return read_retained_system_audit_stream(
        stream_id=stream_id,
        scope=scope,
        using=using,
        as_of=as_of,
    )


__all__ = [
    "AuditCategory",
    "AuditEvidenceRef",
    "AuditOutcome",
    "AuditScopeRef",
    "AuditSeverity",
    "AuditWritePolicy",
    "DataConflictAuditObservation",
    "DataConflictTransition",
    "DataDecisionReadAuditObservation",
    "DataFailoverAuditObservation",
    "DataFetchAuditObservation",
    "DataFreshnessAuditObservation",
    "DataProviderHealthAuditObservation",
    "DataPublicationAuditObservation",
    "DataPublicationManifestAuditObservation",
    "DataPublicationRawAuditManifestReference",
    "SystemAuditEventOutboxCommit",
    "SystemAuditEventOutboxConflict",
    "SystemAuditEventOutboxCorruption",
    "SystemAuditEventOutboxUnavailable",
    "DataPublicationRollbackAuditObservation",
    "DataQualityAuditObservation",
    "DataQualityState",
    "DataQualityStatusCount",
    "DataRepairAuditObservation",
    "DataValidationRejectedObservation",
    "ListCorrelatedSystemAuditEventsCommand",
    "ListCorrelatedSystemAuditEventsResult",
    "ListCorrelatedSystemAuditEventsUseCase",
    "RepairPublicationEvidence",
    "RepairSectionEvidence",
    "SystemAuditEvent",
    "SystemAuditCompositionUnavailable",
    "SystemAuditPublisherContractViolation",
    "SystemAuditQueryCorruption",
    "SystemAuditQueryRepository",
    "SystemAuditQueryUnavailable",
    "SystemAuditReaderContext",
    "get_data_conflict_audit_writer",
    "get_data_publication_activation_audit_writer",
    "get_data_publication_activation_audit_verifier",
    "get_data_publication_rollback_audit_writer",
    "get_data_reliability_audit_writers",
    "get_data_repair_audit_writer",
    "get_system_audit_event_repository",
    "preflight_data_reliability_audit_runtime",
    "publication_audit_event_id",
    "read_data_center_retained_system_audit_pair",
    "read_data_center_retained_system_audit_stream",
    "read_data_center_audit_snapshot",
    "RetainedSystemAuditPair",
]
