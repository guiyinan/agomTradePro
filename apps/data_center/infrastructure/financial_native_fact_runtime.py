"""Shared evidence-qualified repository for native financial writing and independent readback."""

from __future__ import annotations

from django.db import DEFAULT_DB_ALIAS

from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3OfficialSourceProfileExpectation,
)
from apps.data_center.domain.financial_currency_attribution import (
    BalanceCurrencyAttributionPolicy,
)
from apps.data_center.domain.financial_e1_discovery_plan import FinancialE1DiscoveryPlanV2
from apps.data_center.domain.financial_e1_execution_plan import FinancialE1PinnedExecutionPlan
from apps.data_center.infrastructure.financial_availability_governance_writer import (
    DjangoFinancialAvailabilityGovernanceRepository,
    DjangoFinancialAvailabilityOwnerEventRepository,
)
from apps.data_center.infrastructure.financial_availability_source_reader import (
    DjangoFinancialAvailabilitySourceReader,
)
from apps.data_center.infrastructure.financial_e1_discovery_runtime import (
    DjangoFinancialE1DatabaseClock,
    DjangoFinancialE1SelectionLoader,
    FinancialE1PreparedSelection,
)
from apps.data_center.infrastructure.financial_fact_repository import FinancialFactRepository
from apps.data_center.infrastructure.financial_fact_v3_e1_verifier import (
    FinancialFactV3E1EvidenceVerifier,
    FinancialV3QualifiedTemporalGate,
)
from apps.data_center.infrastructure.financial_native_numeric_verifier import (
    DjangoFinancialNativeProviderIdentityResolver,
    FinancialNativeRawBodyReader,
)
from apps.data_center.infrastructure.financial_numeric_catalog_capture_repository import (
    DjangoFinancialNumericSourceCaptureRepository,
)
from apps.data_center.infrastructure.financial_numeric_origin_snapshot_reader import (
    DjangoFinancialNumericOriginSnapshotReader,
)
from apps.data_center.infrastructure.financial_numeric_qualification.balance_verifier import (
    BalanceNumericEndpointRouteResolver,
    BalanceNumericOriginalBodyReader,
)
from apps.data_center.infrastructure.financial_numeric_qualification.composition import (
    build_django_financial_numeric_endpoint_verifier,
)
from apps.data_center.infrastructure.financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    FinancialResponseArtifactRepository,
)
from apps.data_center.infrastructure.financial_response_body_store import FinancialResponseBodyStore
from apps.data_center.infrastructure.financial_source_body_runtime import (
    build_statutory_source_body_store,
)
from apps.data_center.infrastructure.financial_statutory_numeric_capture_adapter import (
    DjangoFinancialStatutoryNumericCaptureAdapter,
)
from apps.data_center.infrastructure.financial_v3_official_source_qualifier import (
    FinancialV3ConfiguredOfficialSourceQualifier,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.statutory_source_repository import (
    DjangoStatutorySourceRepository,
)
from core.exceptions import DataValidationError


class FinancialNativeFactRuntime:
    """Compose the source document, calendar, audit, and native body readers on one database."""

    def __init__(self, *, environment: str | None = None) -> None:
        """Resolve the configured stores once for the current operation."""
        response_config = resolve_financial_response_artifact_config(environment=environment)
        if response_config is None:
            raise DataValidationError(
                "Financial response retention is not explicitly configured.",
                code="FINANCIAL_E1_RESPONSE_STORE_UNAVAILABLE",
            )
        audit_repository = RawAuditRepository()
        response_store = FinancialResponseBodyStore(
            response_config.root,
            encryption_key=response_config.encryption_key,
            encryption_key_ref=response_config.encryption_key_ref,
            encryption_key_version=response_config.encryption_key_version,
            max_body_bytes=response_config.max_body_bytes,
        )
        artifact_repository = FinancialResponseArtifactRepository(
            response_store,
            audit_repository,
            failure_audit_repository=audit_repository,
        )
        source_body_store = build_statutory_source_body_store()
        numeric_capture_repository = DjangoFinancialNumericSourceCaptureRepository(
            body_store=source_body_store,
            using=DEFAULT_DB_ALIAS,
        )
        source_repository = DjangoStatutorySourceRepository(
            body_store=source_body_store,
            using=DEFAULT_DB_ALIAS,
        )
        source_reader = DjangoFinancialAvailabilitySourceReader(
            repository=source_repository,
            body_store=source_body_store,
            using=DEFAULT_DB_ALIAS,
        )
        records = DjangoFinancialAvailabilityGovernanceRepository(using=DEFAULT_DB_ALIAS)
        owner_events = DjangoFinancialAvailabilityOwnerEventRepository(
            using=DEFAULT_DB_ALIAS,
            source_reader=source_reader,
        )
        if any(
            repository.database_alias != DEFAULT_DB_ALIAS
            for repository in (records, owner_events, source_reader, numeric_capture_repository)
        ):
            raise DataValidationError(
                "E1 source, Owner, and numeric capture readers must use the default alias.",
                code="FINANCIAL_E1_ALIAS_MISMATCH",
            )

        self.environment = environment
        self.audits = audit_repository
        self.artifacts = artifact_repository
        self.captures = numeric_capture_repository
        self.source_reader = source_reader
        self.records = records
        self.owner_events = owner_events
        self.provider_identity = DjangoFinancialNativeProviderIdentityResolver()

    def fact_repository(
        self,
        plan: FinancialE1DiscoveryPlanV2,
        prepared: FinancialE1PreparedSelection,
        expectation: FinancialV3OfficialSourceProfileExpectation,
        *,
        qualification_identities: frozenset[str] | None = None,
        balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
    ) -> FinancialFactRepository:
        """Bind the independently supplied official profile and both endpoint contracts."""
        numeric_verifier = build_django_financial_numeric_endpoint_verifier(
            balance_parser_contract=prepared.balance_parser_contract,
            using=DEFAULT_DB_ALIAS,
            environment=self.environment,
            qualification_identities=qualification_identities,
            balance_currency_policy=balance_currency_policy,
        )
        main_body_reader = FinancialNativeRawBodyReader(
            artifact_repository=self.artifacts,
            audit_repository=self.audits,
            provider_identity_resolver=self.provider_identity,
        )
        balance_body_reader = BalanceNumericOriginalBodyReader(
            artifact_repository=self.artifacts,
            audit_repository=self.audits,
            provider_identity_resolver=self.provider_identity,
        )
        route_resolver = BalanceNumericEndpointRouteResolver(
            self.audits,
            self.provider_identity,
        )
        origin_snapshot_reader = DjangoFinancialNumericOriginSnapshotReader(
            capture_repository=self.captures,
        )
        official_source_qualifier = FinancialV3ConfiguredOfficialSourceQualifier(
            origin_snapshots=origin_snapshot_reader,
            profile_expectation=expectation,
            using=DEFAULT_DB_ALIAS,
        )
        statutory_capture = DjangoFinancialStatutoryNumericCaptureAdapter(
            statutory_reader=self.source_reader,
            numeric_capture_repository=self.captures,
            using=DEFAULT_DB_ALIAS,
        )
        temporal_gate = FinancialV3QualifiedTemporalGate(
            records=self.records,
            owner_events=self.owner_events,
            source_reader=self.source_reader,
            statutory_capture=statutory_capture,
            official_source_qualifier=official_source_qualifier,
            using=DEFAULT_DB_ALIAS,
        )
        v3_verifier = FinancialFactV3E1EvidenceVerifier(
            numeric_verifier=numeric_verifier,
            temporal_gate=temporal_gate,
            route_resolver=route_resolver,
            main_body_reader=main_body_reader,
            balance_body_reader=balance_body_reader,
            main_notice_contract=plan.main_notice_contract,
            balance_parser_contract=prepared.balance_parser_contract,
        )
        return FinancialFactRepository(
            qualified_numeric_evidence_verifier=numeric_verifier,
            v3_evidence_verifier=v3_verifier,
            database_alias=DEFAULT_DB_ALIAS,
        )


def native_official_expectation(
    pinned: FinancialE1PinnedExecutionPlan,
) -> FinancialV3OfficialSourceProfileExpectation:
    """Read the official publisher identity from the externally pinned plan."""
    pin = pinned.official_source_profile_pin
    return FinancialV3OfficialSourceProfileExpectation(
        profile_id=pin.profile_id,
        profile_version=pin.profile_version,
        publisher_code=pin.publisher_code,
        publisher_class=pin.publisher_class,
        profile_content_sha256=pin.profile_content_sha256,
    )


def pinned_source_repository(
    runtime: FinancialNativeFactRuntime,
    loader: DjangoFinancialE1SelectionLoader,
    pinned: FinancialE1PinnedExecutionPlan,
) -> tuple[FinancialE1PreparedSelection, FinancialFactRepository]:
    """Build a current verified reader for retained source evidence without preparing an outbound route."""
    plan = pinned.discovery_plan
    selection = loader.load_source_selection(
        plan, known_at=DjangoFinancialE1DatabaseClock().now_utc()
    )
    return selection, runtime.fact_repository(
        plan,
        selection,
        native_official_expectation(pinned),
        qualification_identities=frozenset(plan.qualification_identities),
    )
