"""Compose the isolated finite E1 discovery runner from canonical Django ports.

The composition performs the first exact catalog/Owner/body/config/route
preflight before returning a callable use case, so an incomplete selection is
blocked before the capture gateway can make an HTTP request. It creates no
catalog entry, qualification, authority, or network policy.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import cast
from uuid import UUID

from django.db import DEFAULT_DB_ALIAS, connections

from apps.data_center.application.egress_service import execute_financial_response_request
from apps.data_center.application.financial_availability_governance_ports import (
    FinancialAvailabilityGovernanceRepositoryPort,
    FinancialAvailabilityOwnerEventRepositoryPort,
    FinancialAvailabilitySourceReaderPort,
)
from apps.data_center.application.financial_e1_discovery_runner import (
    CaptureFinancialE1DiscoveryUseCase,
    FinancialE1ExecutionAuthorityPort,
)
from apps.data_center.application.financial_response_artifact import (
    FinancialResponseArtifactRetention,
    FinancialResponseFailureRetention,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3OfficialSourceProfileExpectation,
)
from apps.data_center.application.sync_transaction import DataFetchAuditWriter
from apps.data_center.domain.financial_currency_attribution import (
    BalanceCurrencyAttributionPolicy,
)
from apps.data_center.domain.financial_e1_discovery_plan import FinancialE1DiscoveryPlanV2
from apps.data_center.domain.financial_next_session_witness import (
    FinancialNativeRowBinding,
    FinancialNextSessionSourceTimeWitnessV3,
)
from apps.data_center.domain.financial_response_artifact import FinancialResponseArtifactRef
from apps.data_center.domain.financial_response_evidence import FinancialResponseEvidence
from apps.data_center.financial_availability_e1_composition import (
    build_financial_next_session_witness_v3,
)
from apps.data_center.infrastructure.audited_sync_runtime import (
    DjangoDataCenterSyncUnitOfWork,
)
from apps.data_center.infrastructure.control_plane_repositories import SyncRunRepository
from apps.data_center.infrastructure.financial_e1_capture_gateway import (
    FinancialE1EgressRunnerPort,
    FinancialE1RetainedCaptureGateway,
)
from apps.data_center.infrastructure.financial_e1_discovery_replay import (
    FinancialE1DiscoveryResponseScopeVerifier,
    FinancialE1DiscoveryRoleReplayer,
)
from apps.data_center.infrastructure.financial_e1_discovery_runtime import (
    DjangoFinancialE1DatabaseClock,
    DjangoFinancialE1PinnedPreflight,
    DjangoFinancialE1RequestProjector,
    DjangoFinancialE1SelectionLoader,
    FinancialE1PreparedSelection,
    build_financial_e1_preflight_loader,
    build_financial_e1_resolver,
)
from apps.data_center.infrastructure.financial_e1_discovery_v3_writer import (
    FinancialE1V3FactWriterReadback,
)
from apps.data_center.infrastructure.financial_e1_recovery_binding import (
    RetainedWriteReview,
    RetainedWriteReviewGuard,
)
from apps.data_center.infrastructure.financial_fact_repository import FinancialFactRepository
from apps.data_center.infrastructure.financial_native_fact_runtime import FinancialNativeFactRuntime
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    FinancialResponseArtifactRepository,
)
from core.exceptions import DataValidationError
from core.integration.data_center_audit import (
    DataFetchAuditObservation,
    SystemAuditEventOutboxCommit,
    get_data_reliability_audit_writers,
)

from .financial_v3_current_uow import require_financial_v3_caller_owned_uow
from .personal_research_nav_postgres_probe import NavAccountFenceIdentity


class _AuthorityGuardedArtifactRepository:
    """Revalidate task/account authority immediately before each RawAudit write."""

    def __init__(
        self,
        repository: FinancialResponseArtifactRepository,
        authority_guard: FinancialE1ExecutionAuthorityPort,
    ) -> None:
        """Bind the existing artifact adapter to the current E1 guard."""

        self._repository = repository
        self._authority_guard = authority_guard

    def retain(
        self,
        *,
        capture_id: UUID,
        evidence: FinancialResponseEvidence,
        body: bytes,
        provider_name: str,
        request_params: Mapping[str, object],
        row_count: int = 0,
        provider_id: int | None = None,
        run_id: UUID | None = None,
    ) -> FinancialResponseArtifactRetention:
        """Append one exact RawAudit only while the authorized Account is current."""

        self._authority_guard.assert_current()
        return self._repository.retain(
            capture_id=capture_id,
            evidence=evidence,
            body=body,
            provider_name=provider_name,
            request_params=request_params,
            row_count=row_count,
            provider_id=provider_id,
            run_id=run_id,
        )

    def read(self, reference: FinancialResponseArtifactRef) -> bytes:
        """Read one immutable retained artifact without mutation."""

        return self._repository.read(reference)

    def retain_rejected(
        self,
        *,
        capture_id: UUID,
        evidence: FinancialResponseEvidence,
        body: bytes,
        provider_name: str,
        request_params: Mapping[str, object],
        failure_code: str,
        provider_id: int | None = None,
    ) -> FinancialResponseFailureRetention:
        """Append one rejected-body RawAudit only while authority remains current."""

        self._authority_guard.assert_current()
        return self._repository.retain_rejected(
            capture_id=capture_id,
            evidence=evidence,
            body=body,
            provider_name=provider_name,
            request_params=request_params,
            failure_code=failure_code,
            provider_id=provider_id,
        )


class DjangoFinancialE1WitnessBuilder:
    """Bind the accepted C2 v3 builder to one real set of default-alias readers."""

    def __init__(
        self,
        *,
        records: FinancialAvailabilityGovernanceRepositoryPort,
        owner_events: FinancialAvailabilityOwnerEventRepositoryPort,
        source_reader: FinancialAvailabilitySourceReaderPort,
    ) -> None:
        """Require the same current repositories later used by the v3 gate."""

        aliases = (
            records.database_alias,
            owner_events.database_alias,
            source_reader.database_alias,
        )
        if any(type(alias) is not str or alias != DEFAULT_DB_ALIAS for alias in aliases):
            raise ValueError("E1 C2 witness ports must share the default database alias")
        self._records = records
        self._owner_events = owner_events
        self._source_reader = source_reader

    def __call__(
        self,
        financial_row: FinancialNativeRowBinding,
        *,
        exchange: str,
        calendar_dataset_key: str,
    ) -> FinancialNextSessionSourceTimeWitnessV3:
        """Resolve and build the actual date-only witness in the caller's RC UOW."""

        return build_financial_next_session_witness_v3(
            financial_row,
            exchange=exchange,
            calendar_dataset_key=calendar_dataset_key,
            records=self._records,
            owner_events=self._owner_events,
            source_reader=self._source_reader,
        )


@dataclass(frozen=True, slots=True)
class DjangoFinancialNativeOperation:
    """Concrete capture, forecast, readback and qualified writer for one pinned issuer plan."""

    collector: CaptureFinancialE1DiscoveryUseCase
    writer: FinancialE1V3FactWriterReadback
    repository: FinancialFactRepository
    selection: FinancialE1PreparedSelection
    research: _FencedResearchSync | None = None


def build_django_financial_e1_discovery_use_case(
    plan: FinancialE1DiscoveryPlanV2,
    *,
    official_source_profile_expectation: FinancialV3OfficialSourceProfileExpectation,
    authority_guard: FinancialE1ExecutionAuthorityPort,
    environment: str | None = None,
    retained_review: RetainedWriteReview | None = None,
) -> CaptureFinancialE1DiscoveryUseCase:
    """Build one preflighted Main+Balance writer/readback use case.

    The independent official-source profile expectation is an explicit
    composition input. It must come from the reviewed deployment configuration
    and cannot be copied from the mutable catalog being verified.
    """

    return build_django_financial_native_operation(
        plan,
        official_source_profile_expectation=official_source_profile_expectation,
        authority_guard=authority_guard,
        environment=environment,
        retained_review=retained_review,
    ).collector


@dataclass(slots=True)
class _FencedResearchSync:
    """Join the single Account transaction without adding a second atomic block."""

    original: DjangoDataCenterSyncUnitOfWork
    fence: NavAccountFenceIdentity
    audit_writer: DataFetchAuditWriter
    committed: SystemAuditEventOutboxCommit | None = None

    @property
    def database_alias(self) -> str:
        """Expose only the original audited writer alias."""
        return self.audit_writer.database_alias

    def write(self, observation: DataFetchAuditObservation) -> SystemAuditEventOutboxCommit:
        """Retain the actual same-transaction event/outbox pair for independent readback."""
        self._check()
        if self.committed is not None:
            raise DataValidationError("Duplicate financial issuer audit.")
        commit = self.audit_writer.write(observation)
        if type(commit) is not SystemAuditEventOutboxCommit:
            raise DataValidationError("No financial issuer audit pair.")
        self.committed = commit
        return commit

    @property
    def unit_of_work_key(self) -> str:
        """Preserve the aliases validated by the regular audited sync composition."""
        return self.original.unit_of_work_key

    def _check(self) -> None:
        require_financial_v3_caller_owned_uow()
        db = connections[DEFAULT_DB_ALIAS]
        if (
            db is not self.fence.wrapper_token
            or db.connection is not self.fence.dbapi_token
            or self.fence.using != DEFAULT_DB_ALIAS
            or db.needs_rollback
        ):
            raise DataValidationError("The financial Account session changed.")
        with db.cursor() as cur:
            cur.execute(
                "SELECT pg_catalog.pg_backend_pid(),pg_catalog.pg_current_xact_id_if_assigned()::text"
            )
            if cur.fetchone() != (self.fence.backend_pid, self.fence.transaction_xid):
                raise DataValidationError("The financial Account transaction changed.")

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """Require the same live RC transaction on both sides of the exact write."""
        self._check()
        try:
            yield
            self._check()
        except BaseException:
            connections[DEFAULT_DB_ALIAS].set_rollback(True)
            raise


def build_django_financial_native_operation(
    plan: FinancialE1DiscoveryPlanV2,
    *,
    official_source_profile_expectation: FinancialV3OfficialSourceProfileExpectation,
    authority_guard: FinancialE1ExecutionAuthorityPort,
    environment: str | None = None,
    retained_review: RetainedWriteReview | None = None,
    qualification_identities: frozenset[str] | None = None,
    research_fence: NavAccountFenceIdentity | None = None,
    research_captures: tuple[UUID, UUID] | None = None,
    capture_runner: FinancialE1EgressRunnerPort | None = None,
    balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
) -> DjangoFinancialNativeOperation:
    """Build a native collector and its verified repository and writer on the same database."""

    if type(plan) is not FinancialE1DiscoveryPlanV2:
        raise TypeError("E1 composition requires one exact finite discovery plan")
    if type(official_source_profile_expectation) is not FinancialV3OfficialSourceProfileExpectation:
        raise TypeError("an independently reviewed official-source profile expectation is required")
    if authority_guard is None:
        raise TypeError("a current DATA02 actor/account guard is required")
    if research_fence is not None or research_captures is not None:
        if (
            environment != "isolated"
            or retained_review is not None
            or research_fence is None
            or type(research_captures) is not tuple
            or len(research_captures) != 2
            or any(type(cid) is not UUID or not cid.int for cid in research_captures)
            or len(set(research_captures)) != 2
        ):
            raise DataValidationError(
                "Research requires the exact isolated retained pair and fence."
            )
        require_financial_v3_caller_owned_uow()
    official_source_profile_expectation.__post_init__()
    clock = DjangoFinancialE1DatabaseClock()

    runtime = FinancialNativeFactRuntime(environment=environment)
    guarded_artifact_repository = _AuthorityGuardedArtifactRepository(
        runtime.artifacts,
        authority_guard,
    )

    loader: DjangoFinancialE1SelectionLoader = build_financial_e1_preflight_loader(
        capture_repository=runtime.captures
    )
    cutoff = clock.now_utc()
    if retained_review is not None:
        authority_guard = RetainedWriteReviewGuard(authority_guard, retained_review, plan, loader)
        authority_guard.assert_current()
        cutoff = min(retained_review.completed)
    prepared = loader.load(plan, known_at=cutoff)
    preflight = DjangoFinancialE1PinnedPreflight(loader=loader, expected=prepared)
    projector = DjangoFinancialE1RequestProjector(
        plan=plan,
        prepared=prepared,
        deployment_region=_deployment_region(),
    )
    provider_identity_resolver = runtime.provider_identity
    scope_verifier = FinancialE1DiscoveryResponseScopeVerifier(
        main_notice_contract=plan.main_notice_contract,
        balance_parser_contract=prepared.balance_parser_contract,
    )
    capture_gateway = FinancialE1RetainedCaptureGateway(
        projection_port=projector,
        provider_identity_resolver=provider_identity_resolver,
        scope_verifiers={
            plan.main_request.endpoint: scope_verifier,
            plan.balance_request.endpoint: scope_verifier,
        },
        artifact_repository=cast(
            FinancialResponseArtifactRepository,
            guarded_artifact_repository,
        ),
        audit_repository=runtime.audits,
        capture_runner=(
            capture_runner if capture_runner is not None else execute_financial_response_request
        ),
    )
    repository = runtime.fact_repository(
        plan,
        prepared,
        official_source_profile_expectation,
        qualification_identities=qualification_identities,
        balance_currency_policy=balance_currency_policy,
    )
    witness_builder = DjangoFinancialE1WitnessBuilder(
        records=runtime.records,
        owner_events=runtime.owner_events,
        source_reader=runtime.source_reader,
    )
    fetch_audit_writer = cast(
        DataFetchAuditWriter,
        get_data_reliability_audit_writers(
            environment=environment or "production",
            using=DEFAULT_DB_ALIAS,
        )[0],
    )
    sync_unit_of_work = DjangoDataCenterSyncUnitOfWork(
        (runtime.audits,),
        fetch_audit_writer,
        using=DEFAULT_DB_ALIAS,
    )
    research = (
        None
        if research_fence is None
        else _FencedResearchSync(sync_unit_of_work, research_fence, fetch_audit_writer)
    )
    fact_writer = FinancialE1V3FactWriterReadback(
        repository=repository,
        witness_builder=witness_builder,
        records=runtime.records,
        owner_events=runtime.owner_events,
        source_reader=runtime.source_reader,
        sync_unit_of_work=sync_unit_of_work if research is None else research,
        data_fetch_audit_writer=fetch_audit_writer if research is None else research,
        run_repository=SyncRunRepository(),
        review_sha256=retained_review.digest if retained_review else None,
        authority_guard=authority_guard,
    )
    qualification_resolver = build_financial_e1_resolver(
        capture_repository=runtime.captures,
        using=DEFAULT_DB_ALIAS,
    )
    role_replayer = FinancialE1DiscoveryRoleReplayer(
        main_notice_contract=plan.main_notice_contract,
        balance_parser_contract=prepared.balance_parser_contract,
    )
    collector = CaptureFinancialE1DiscoveryUseCase(
        preflight=preflight,
        retained_captures=retained_review.captures if retained_review else research_captures,
        capture_gateway=capture_gateway,
        role_replayer=role_replayer,
        qualification_resolver=qualification_resolver,
        fact_writer=fact_writer,
        clock=clock,
        authority_guard=authority_guard,
    )
    return DjangoFinancialNativeOperation(collector, fact_writer, repository, prepared, research)


def _deployment_region() -> str:
    """Use the existing explicit AKShare egress deployment region setting."""

    from apps.data_center.infrastructure.akshare_financial_slice_sync import (
        akshare_financial_deployment_region,
    )

    value = akshare_financial_deployment_region()
    if type(value) is not str or not value or value == "unknown":
        raise DataValidationError(
            "E1 deployment region is not explicitly configured.",
            code="FINANCIAL_E1_EGRESS_ROUTE_BLOCKED",
        )
    return value


__all__ = [
    "DjangoFinancialE1WitnessBuilder",
    "build_django_financial_e1_discovery_use_case",
]
