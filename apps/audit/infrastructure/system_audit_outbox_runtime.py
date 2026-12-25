"""Production composition root and fail-closed entry for audit dispatch."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, cast

from django.db import DEFAULT_DB_ALIAS
from django.utils import timezone

from apps.audit.application.data_conflict_audit import (
    AppendDataConflictAuditObservationUseCase,
    DataConflictAuditEventOutboxWriter,
)
from apps.audit.application.data_decision_read_audit import (
    AppendDataDecisionReadAuditObservationUseCase,
    DataDecisionReadAuditEventOutboxWriter,
)
from apps.audit.application.data_failover_audit import (
    AppendDataFailoverAuditObservationUseCase,
    DataFailoverAuditEventOutboxWriter,
)
from apps.audit.application.data_fetch_audit import (
    AppendDataFetchAuditObservationUseCase,
    DataFetchAuditEventOutboxWriter,
)
from apps.audit.application.data_freshness_audit import (
    AppendDataFreshnessAuditObservationUseCase,
    DataFreshnessAuditEventOutboxWriter,
)
from apps.audit.application.data_provider_health_audit import (
    AppendDataProviderHealthAuditObservationUseCase,
    DataProviderHealthAuditEventOutboxWriter,
)
from apps.audit.application.data_publication_audit import (
    AppendDataPublicationAuditObservationUseCase,
    DataPublicationAuditEventOutboxWriter,
)
from apps.audit.application.data_publication_rollback_audit import (
    AppendDataPublicationRollbackAuditObservationUseCase,
    DataPublicationRollbackAuditEventOutboxWriter,
)
from apps.audit.application.data_quality_audit import (
    AppendDataQualityAuditObservationUseCase,
    DataQualityAuditEventOutboxWriter,
)
from apps.audit.application.data_repair_audit import (
    AppendDataRepairAuditObservationUseCase,
    DataRepairAuditEventOutboxWriter,
)
from apps.audit.application.data_validation_audit import (
    AppendDataValidationRejectedObservationUseCase,
    DataValidationAuditEventOutboxWriter,
)
from apps.audit.application.security_disclosure_audit import (
    AppendSecurityDisclosureAuditObservationUseCase,
    SecurityDisclosureAuditEventOutboxWriter,
)
from apps.audit.application.system_audit_authority_provider import (
    ExactScopedSystemAuditAuthorityProvider,
    SystemAuditAuthorityBundleSelector,
)
from apps.audit.application.system_audit_authority_renewal_guard import (
    SystemAuditAuthorityLease,
)
from apps.audit.application.system_audit_composition import SystemAuditCompositionUnavailable
from apps.audit.application.system_audit_event_outbox import SystemAuditEventOutboxCommit
from apps.audit.application.system_audit_outbox_dispatcher import DispatchSystemAuditOutboxUseCase
from apps.audit.application.system_audit_query import SystemAuditReaderContext
from apps.audit.application.system_audit_runtime_composition import (
    ServerIssuedSystemAuditAuthorityBundle,
    SystemAuditRuntimeComposition,
    inspect_system_audit_runtime_composition,
    preflight_system_audit_runtime_authority,
)
from apps.audit.domain.system_audit_event import AuditScopeRef, SystemAuditEvent
from core.integration.system_audit_authority import (
    SystemAuditAuthorityReaders,
    build_system_audit_authority_readers,
)
from core.integration.system_audit_runtime_config import (
    SystemAuditRuntimeConfigBinding,
    SystemAuditRuntimeConfigurationUnavailable,
    load_system_audit_runtime_config,
)

from .system_audit_delivery_receipt import DjangoSystemAuditDeliveryReceiptPublisher
from .system_audit_event_outbox_coordinator import DjangoSystemAuditEventOutboxCoordinator
from .system_audit_outbox_repository import DjangoSystemAuditOutboxRepository
from .system_audit_outbox_unit_of_work import DjangoSystemAuditOutboxUnitOfWork
from .system_audit_repository import DjangoSystemAuditEventRepository

if TYPE_CHECKING:
    from .publication_activation_audit_writer import (
        DjangoPublicationActivationAuditVerifier,
        DjangoPublicationActivationAuditWriter,
    )


@dataclass(frozen=True, slots=True)
class _RuntimeAuthorityPreflight:
    """Bind dispatch-time authority reads to the inspected server bundle."""

    composition: SystemAuditRuntimeComposition
    binding: SystemAuditRuntimeConfigBinding
    readers: SystemAuditAuthorityReaders

    @property
    def bundle(self) -> ServerIssuedSystemAuditAuthorityBundle:
        """Return the original, inspected dispatch binding."""

        return self.composition.authority_bundle

    def __call__(self, *, as_of: datetime) -> SystemAuditReaderContext:
        """Validate the exact current authority at the dispatch cutoff."""

        return preflight_system_audit_runtime_authority(self.bundle, as_of=as_of)

    def recheck(self, *, as_of: datetime) -> SystemAuditReaderContext:
        """Read live Account facts and reject any change to the dispatch configuration."""

        self._check_aliases()
        current = self(as_of=as_of)
        if _load_binding(self.binding.environment) != self.binding:
            raise SystemAuditCompositionUnavailable(
                "dispatch configuration changed", reason_code="authority_unavailable"
            )
        self._check_aliases()
        return current

    def _check_aliases(self) -> None:
        composition = self.composition
        alias = composition.database_alias
        self.readers.__post_init__()
        if (
            self.readers.database_alias != alias
            or composition.dispatch_repository.database_alias != alias
            or composition.dispatch_unit_of_work.database_alias != alias
            or composition.publisher.database_alias != alias
        ):
            raise SystemAuditCompositionUnavailable(
                "dispatch alias changed", reason_code="authority_unavailable"
            )


@dataclass(frozen=True, slots=True)
class _RuntimeAuthorityScopeProvider:
    """Resolve the current event scope from the inspected authority bundle."""

    bundle: ServerIssuedSystemAuditAuthorityBundle

    def get_scope(self, *, as_of: datetime) -> AuditScopeRef:
        """Return the exact current scope at the event persistence cutoff."""

        return preflight_system_audit_runtime_authority(self.bundle, as_of=as_of).scope


class _SecurityDisclosureAuditRuntimeWriter:
    """Expose bounded Audit history reads beside the canonical event/outbox writer."""

    __slots__ = ("_coordinator", "_event_repository")

    def __init__(
        self,
        *,
        coordinator: DjangoSystemAuditEventOutboxCoordinator,
        event_repository: DjangoSystemAuditEventRepository,
    ) -> None:
        self._coordinator = coordinator
        self._event_repository = event_repository

    @property
    def database_alias(self) -> str:
        """Return the alias shared by all disclosure/Audit transaction participants."""

        return self._coordinator.database_alias

    def atomic(self) -> AbstractContextManager[None]:
        """Open the canonical transaction and bind Audit/outbox insert claims."""

        return self._coordinator.atomic()

    def append_and_enqueue(
        self,
        event: SystemAuditEvent,
        *,
        expected_predecessor_hash: str | None,
        recorded_at: datetime,
    ) -> SystemAuditEventOutboxCommit:
        """Append the exact canonical event/outbox pair."""

        return self._coordinator.append_and_enqueue(
            event,
            expected_predecessor_hash=expected_predecessor_hash,
            recorded_at=recorded_at,
        )

    def get_winner(
        self,
        *,
        event_id: str,
        event_version: str,
        as_of: datetime,
    ) -> SystemAuditEvent | None:
        """Read one exact event identity through the canonical alias."""

        return self._coordinator.get_winner(
            event_id=event_id,
            event_version=event_version,
            as_of=as_of,
        )

    def get_current_head(
        self,
        *,
        stream_id: str,
        as_of: datetime,
        scope: AuditScopeRef,
    ) -> SystemAuditEvent | None:
        """Read the exact scoped stream head through the canonical alias."""

        return self._coordinator.get_current_head(
            stream_id=stream_id,
            as_of=as_of,
            scope=scope,
        )

    def list_events(
        self,
        *,
        stream_id: str,
        as_of: datetime,
        scope: AuditScopeRef,
    ) -> tuple[SystemAuditEvent, ...]:
        """Read the scoped event prefix used to prove previously audited facts."""

        return self._event_repository.list_events(
            stream_id=stream_id,
            as_of=as_of,
            scope=scope,
        )


def _validated_alias(value: object) -> str:
    """Return one bounded database alias before configuration I/O."""

    if (
        type(value) is not str
        or not value
        or len(value) > 64
        or value.strip() != value
        or any(character.isspace() for character in value)
    ):
        raise SystemAuditCompositionUnavailable(
            "system audit database alias is invalid",
            reason_code="composition_not_wired",
        )
    return value


def _bounded_reason(value: object) -> str:
    """Keep externally returned composition reasons canonical and bounded."""

    if (
        type(value) is str
        and bool(value)
        and len(value) <= 64
        and all(character in "abcdefghijklmnopqrstuvwxyz0123456789_" for character in value)
    ):
        return value
    return "runtime_composition_failed"


def _load_binding(environment: str) -> SystemAuditRuntimeConfigBinding:
    """Load and revalidate exactly one immutable runtime snapshot binding."""

    try:
        binding = load_system_audit_runtime_config(environment=environment)
    except SystemAuditRuntimeConfigurationUnavailable as error:
        raise SystemAuditCompositionUnavailable(
            "system audit runtime configuration is unavailable",
            reason_code=error.reason_code,
        ) from None
    except Exception:
        raise SystemAuditCompositionUnavailable(
            "system audit runtime configuration is unavailable",
            reason_code="runtime_configuration_unavailable",
        ) from None
    if type(binding) is not SystemAuditRuntimeConfigBinding:
        raise SystemAuditCompositionUnavailable(
            "system audit runtime configuration is unavailable",
            reason_code="runtime_configuration_invalid",
        )
    try:
        binding.__post_init__()
    except (TypeError, ValueError):
        raise SystemAuditCompositionUnavailable(
            "system audit runtime configuration is unavailable",
            reason_code="runtime_configuration_invalid",
        ) from None
    if binding.environment != environment:
        raise SystemAuditCompositionUnavailable(
            "system audit runtime configuration is unavailable",
            reason_code="runtime_configuration_invalid",
        )
    return binding


def _build_system_audit_runtime_composition(
    *, environment: str = "production", using: str = "default"
) -> SystemAuditRuntimeComposition:
    """Build and inspect the sole durable, scoped, same-alias runtime."""

    return _build_dispatch_inputs(environment=environment, using=using).composition


def _build_dispatch_inputs(*, environment: str, using: str) -> _RuntimeAuthorityPreflight:
    """Retain the exact readers and immutable binding for the pre-claim check."""

    alias = _validated_alias(using)
    binding = _load_binding(environment)
    if binding.mode == "off":
        raise SystemAuditCompositionUnavailable(
            "system audit runtime is disabled",
            reason_code="audit_runtime_disabled",
        )
    if not binding.outbox_enabled:
        raise SystemAuditCompositionUnavailable(
            "system audit outbox is disabled",
            reason_code="audit_outbox_disabled",
        )
    selector = binding.authority_selector
    if type(selector) is not SystemAuditAuthorityBundleSelector:
        raise SystemAuditCompositionUnavailable(
            "system audit runtime configuration is unavailable",
            reason_code="runtime_configuration_invalid",
        )

    try:
        coordinator = DjangoSystemAuditEventOutboxCoordinator(using=alias)
        repository = DjangoSystemAuditOutboxRepository(using=alias)
        unit_of_work = DjangoSystemAuditOutboxUnitOfWork(repository)
        publisher = DjangoSystemAuditDeliveryReceiptPublisher(using=alias)
        readers = build_system_audit_authority_readers(using=alias, selector=selector)
        if type(readers) is not SystemAuditAuthorityReaders:
            raise TypeError("authority reader bundle type was substituted")
        readers.__post_init__()
        if readers.database_alias != alias:
            raise ValueError("authority reader alias differs from runtime alias")
        authority_provider = ExactScopedSystemAuditAuthorityProvider(
            actor_reader=readers.actor,
            scope_reader=readers.scope,
            selector=selector,
        )
        authority_bundle = ServerIssuedSystemAuditAuthorityBundle(
            provider=authority_provider,
            selector=selector,
            issuer_id=binding.issuer_id,
        )
        composition = inspect_system_audit_runtime_composition(
            database_alias=alias,
            event_outbox_coordinator=coordinator,
            dispatch_repository=repository,
            dispatch_unit_of_work=unit_of_work,
            publisher=publisher,
            authority_bundle=authority_bundle,
        )
        return _RuntimeAuthorityPreflight(composition, binding, readers)
    except SystemAuditCompositionUnavailable as error:
        raise SystemAuditCompositionUnavailable(
            "system audit runtime composition is unavailable",
            reason_code=_bounded_reason(error.reason_code),
        ) from None
    except Exception:
        raise SystemAuditCompositionUnavailable(
            "system audit runtime composition is unavailable",
            reason_code="runtime_composition_failed",
        ) from None


def preflight_system_audit_runtime(
    *,
    environment: str = "production",
    using: str = "default",
    as_of: datetime,
) -> SystemAuditReaderContext:
    """Validate the configured runtime and exact current authority without writes."""

    composition = _build_system_audit_runtime_composition(
        environment=environment,
        using=using,
    )
    return preflight_system_audit_runtime_authority(
        composition.authority_bundle,
        as_of=as_of,
    )


def get_system_audit_authority_lease(
    *, environment: str = "production", using: str = "default"
) -> SystemAuditAuthorityLease:
    """Read the configured authority lease without claiming or writing rows.

    This deliberately works even when the outbox runtime is disabled so the
    scheduled guard can distinguish an operator-disabled runtime from a
    missing current authority.  It does not enable a profile or create an
    approval; those operations remain inside the hash-bound renewal command.
    """

    as_of = timezone.now()
    alias = _validated_alias(using)
    binding = _load_binding(environment)
    if binding.mode != "required" or not binding.outbox_enabled:
        return SystemAuditAuthorityLease(
            mode=binding.mode,
            outbox_enabled=binding.outbox_enabled,
            valid_until=None,
            reason_code="audit_runtime_disabled",
        )
    selector = binding.authority_selector
    if type(selector) is not SystemAuditAuthorityBundleSelector:
        return SystemAuditAuthorityLease(
            mode=binding.mode,
            outbox_enabled=binding.outbox_enabled,
            valid_until=None,
            reason_code="authority_selector_invalid",
        )
    readers = build_system_audit_authority_readers(using=alias, selector=selector)
    if type(readers) is not SystemAuditAuthorityReaders:
        return SystemAuditAuthorityLease(
            mode=binding.mode,
            outbox_enabled=binding.outbox_enabled,
            valid_until=None,
            reason_code="authority_readers_invalid",
        )
    provider = ExactScopedSystemAuditAuthorityProvider(
        actor_reader=readers.actor,
        scope_reader=readers.scope,
        selector=selector,
    )
    snapshot = provider.get_current(as_of=as_of)
    if snapshot is None:
        return SystemAuditAuthorityLease(
            mode=binding.mode,
            outbox_enabled=binding.outbox_enabled,
            valid_until=None,
            reason_code="authority_unavailable",
        )
    return SystemAuditAuthorityLease(
        mode=binding.mode,
        outbox_enabled=binding.outbox_enabled,
        valid_until=snapshot.valid_until,
    )


def build_system_audit_outbox_dispatcher(
    *, environment: str = "production", using: str = "default"
) -> DispatchSystemAuditOutboxUseCase:
    """Build the dispatcher only on the alias supported by global Config Center reads."""

    if _validated_alias(using) != DEFAULT_DB_ALIAS:
        raise SystemAuditCompositionUnavailable(
            "dispatch alias differs from the configuration database",
            reason_code="composition_alias_mismatch",
        )
    authority = _build_dispatch_inputs(environment=environment, using=using)
    composition = authority.composition
    return DispatchSystemAuditOutboxUseCase(
        composition.dispatch_repository,
        composition.publisher,
        composition.dispatch_unit_of_work,
        authority_preflight=authority,
        claim_preflight=authority.recheck,
        claim_clock=lambda: timezone.now(),
    )


def build_data_reliability_audit_writers(
    *, environment: str = "production", using: str = "default"
) -> tuple[
    AppendDataFetchAuditObservationUseCase,
    AppendDataPublicationAuditObservationUseCase,
    AppendDataValidationRejectedObservationUseCase,
    AppendDataFailoverAuditObservationUseCase,
    AppendDataDecisionReadAuditObservationUseCase,
    AppendDataProviderHealthAuditObservationUseCase,
    AppendDataFreshnessAuditObservationUseCase,
    AppendDataQualityAuditObservationUseCase,
]:
    """Build canonical Data Reliability writers from one authority bundle."""

    composition = _build_system_audit_runtime_composition(
        environment=environment,
        using=using,
    )
    coordinator = composition.event_outbox_coordinator
    if not all(
        callable(getattr(coordinator, method_name, None))
        for method_name in ("get_winner", "get_current_head")
    ):
        raise SystemAuditCompositionUnavailable(
            "system audit replay reads are unavailable",
            reason_code="composition_not_wired",
        )
    scope_provider = _RuntimeAuthorityScopeProvider(composition.authority_bundle)
    return (
        AppendDataFetchAuditObservationUseCase(
            cast(DataFetchAuditEventOutboxWriter, coordinator),
            scope_provider,
        ),
        AppendDataPublicationAuditObservationUseCase(
            cast(DataPublicationAuditEventOutboxWriter, coordinator),
            scope_provider,
        ),
        AppendDataValidationRejectedObservationUseCase(
            cast(DataValidationAuditEventOutboxWriter, coordinator),
            scope_provider,
        ),
        AppendDataFailoverAuditObservationUseCase(
            cast(DataFailoverAuditEventOutboxWriter, coordinator),
            scope_provider,
        ),
        AppendDataDecisionReadAuditObservationUseCase(
            cast(DataDecisionReadAuditEventOutboxWriter, coordinator),
            scope_provider,
        ),
        AppendDataProviderHealthAuditObservationUseCase(
            cast(DataProviderHealthAuditEventOutboxWriter, coordinator),
            scope_provider,
        ),
        AppendDataFreshnessAuditObservationUseCase(
            cast(DataFreshnessAuditEventOutboxWriter, coordinator),
            scope_provider,
        ),
        AppendDataQualityAuditObservationUseCase(
            cast(DataQualityAuditEventOutboxWriter, coordinator),
            scope_provider,
        ),
    )


def build_data_fetch_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataFetchAuditObservationUseCase:
    """Build the canonical scoped writer used by Data Center fetch commits."""

    return build_data_reliability_audit_writers(
        environment=environment,
        using=using,
    )[0]


def build_data_publication_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataPublicationAuditObservationUseCase:
    """Build the canonical scoped writer used by publication commits."""

    return build_data_reliability_audit_writers(
        environment=environment,
        using=using,
    )[1]


def build_security_disclosure_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendSecurityDisclosureAuditObservationUseCase:
    """Build the scoped caller-owned writer for source disclosure batches."""

    alias = _validated_alias(using)
    composition = _build_system_audit_runtime_composition(
        environment=environment,
        using=alias,
    )
    try:
        composition_alias = composition.database_alias
        coordinator = composition.event_outbox_coordinator
    except (AttributeError, TypeError):
        raise SystemAuditCompositionUnavailable(
            "disclosure Audit composition is unavailable",
            reason_code="composition_not_wired",
        ) from None
    if composition_alias != alias:
        raise SystemAuditCompositionUnavailable(
            "disclosure Audit composition uses a different database alias",
            reason_code="composition_alias_mismatch",
        )
    if not isinstance(coordinator, DjangoSystemAuditEventOutboxCoordinator):
        raise SystemAuditCompositionUnavailable(
            "disclosure Audit coordinator is unavailable",
            reason_code="composition_not_wired",
        )
    if coordinator.database_alias != alias:
        raise SystemAuditCompositionUnavailable(
            "disclosure Audit coordinator uses a different database alias",
            reason_code="composition_alias_mismatch",
        )
    if not all(
        callable(getattr(coordinator, method_name, None))
        for method_name in (
            "atomic",
            "get_winner",
            "get_current_head",
            "append_and_enqueue",
        )
    ):
        raise SystemAuditCompositionUnavailable(
            "disclosure Audit history or atomic writes are unavailable",
            reason_code="composition_not_wired",
        )
    writer = _SecurityDisclosureAuditRuntimeWriter(
        coordinator=coordinator,
        event_repository=DjangoSystemAuditEventRepository(using=alias),
    )
    return AppendSecurityDisclosureAuditObservationUseCase(
        cast(SecurityDisclosureAuditEventOutboxWriter, writer),
        _RuntimeAuthorityScopeProvider(composition.authority_bundle),
    )


def build_publication_activation_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> DjangoPublicationActivationAuditWriter:
    """Build the caller-owned activation writer after the canonical runtime gate."""

    alias = _validated_alias(using)
    composition = _build_system_audit_runtime_composition(
        environment=environment,
        using=alias,
    )
    try:
        composition_alias = composition.database_alias
        coordinator = composition.event_outbox_coordinator
    except (AttributeError, TypeError):
        raise SystemAuditCompositionUnavailable(
            "publication activation audit composition is unavailable",
            reason_code="composition_not_wired",
        ) from None
    if composition_alias != alias:
        raise SystemAuditCompositionUnavailable(
            "publication activation audit composition uses a different database alias",
            reason_code="composition_alias_mismatch",
        )
    if not isinstance(coordinator, DjangoSystemAuditEventOutboxCoordinator):
        raise SystemAuditCompositionUnavailable(
            "publication activation audit coordinator is unavailable",
            reason_code="composition_not_wired",
        )
    if coordinator.database_alias != alias:
        raise SystemAuditCompositionUnavailable(
            "publication activation audit coordinator uses a different database alias",
            reason_code="composition_alias_mismatch",
        )
    if not all(
        callable(getattr(coordinator, method_name, None))
        for method_name in (
            "caller_owned_atomic",
            "append_and_enqueue_targeted",
            "lock_stream",
            "get_winner_targeted",
            "get_current_head_targeted",
        )
    ):
        raise SystemAuditCompositionUnavailable(
            "publication activation audit coordinator contract is unavailable",
            reason_code="composition_not_wired",
        )

    from .publication_activation_audit_writer import DjangoPublicationActivationAuditWriter

    return DjangoPublicationActivationAuditWriter(coordinator)


def build_publication_activation_audit_verifier(
    *, environment: str = "production", using: str = "default"
) -> DjangoPublicationActivationAuditVerifier:
    """Build the read-only completion verifier after the canonical runtime gate."""

    alias = _validated_alias(using)
    composition = _build_system_audit_runtime_composition(
        environment=environment,
        using=alias,
    )
    try:
        composition_alias = composition.database_alias
        coordinator = composition.event_outbox_coordinator
    except (AttributeError, TypeError):
        raise SystemAuditCompositionUnavailable(
            "publication activation audit composition is unavailable",
            reason_code="composition_not_wired",
        ) from None
    if composition_alias != alias:
        raise SystemAuditCompositionUnavailable(
            "publication activation audit composition uses a different database alias",
            reason_code="composition_alias_mismatch",
        )
    if not isinstance(coordinator, DjangoSystemAuditEventOutboxCoordinator):
        raise SystemAuditCompositionUnavailable(
            "publication activation audit coordinator is unavailable",
            reason_code="composition_not_wired",
        )
    if coordinator.database_alias != alias:
        raise SystemAuditCompositionUnavailable(
            "publication activation audit coordinator uses a different database alias",
            reason_code="composition_alias_mismatch",
        )
    required = (
        "caller_owned_atomic",
        "lock_streams",
        "get_activation_group_state_targeted",
        "get_exact_outbox_winner_targeted",
    )
    if not all(callable(getattr(coordinator, method_name, None)) for method_name in required):
        raise SystemAuditCompositionUnavailable(
            "publication activation audit read contract is unavailable",
            reason_code="composition_not_wired",
        )

    from .publication_activation_audit_writer import DjangoPublicationActivationAuditVerifier

    return DjangoPublicationActivationAuditVerifier(coordinator)


def build_data_validation_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataValidationRejectedObservationUseCase:
    """Build the canonical scoped writer used by validation rejections."""

    return build_data_reliability_audit_writers(
        environment=environment,
        using=using,
    )[2]


def build_data_failover_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataFailoverAuditObservationUseCase:
    """Build the canonical scoped writer used by failover decisions."""

    return build_data_reliability_audit_writers(
        environment=environment,
        using=using,
    )[3]


def build_data_decision_read_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataDecisionReadAuditObservationUseCase:
    """Build the canonical scoped writer used by decision-read gates."""

    return build_data_reliability_audit_writers(
        environment=environment,
        using=using,
    )[4]


def build_data_provider_health_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataProviderHealthAuditObservationUseCase:
    """Build the canonical scoped writer used by provider circuit transitions."""

    return build_data_reliability_audit_writers(
        environment=environment,
        using=using,
    )[5]


def build_data_freshness_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataFreshnessAuditObservationUseCase:
    """Build the canonical scoped writer used by publication freshness gates."""

    return build_data_reliability_audit_writers(
        environment=environment,
        using=using,
    )[6]


def build_data_quality_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataQualityAuditObservationUseCase:
    """Build the canonical scoped writer used by publication-quality projections."""

    return build_data_reliability_audit_writers(
        environment=environment,
        using=using,
    )[7]


def build_data_repair_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataRepairAuditObservationUseCase:
    """Build the canonical scoped writer used by reliability repair runs."""

    composition = _build_system_audit_runtime_composition(
        environment=environment,
        using=using,
    )
    coordinator = composition.event_outbox_coordinator
    if not all(
        callable(getattr(coordinator, method_name, None))
        for method_name in ("get_winner", "get_current_head")
    ):
        raise SystemAuditCompositionUnavailable(
            "system audit replay reads are unavailable",
            reason_code="composition_not_wired",
        )
    return AppendDataRepairAuditObservationUseCase(
        cast(DataRepairAuditEventOutboxWriter, coordinator),
        _RuntimeAuthorityScopeProvider(composition.authority_bundle),
    )


def build_data_conflict_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataConflictAuditObservationUseCase:
    """Build the canonical scoped writer used by reconciliation transitions."""

    composition = _build_system_audit_runtime_composition(
        environment=environment,
        using=using,
    )
    coordinator = composition.event_outbox_coordinator
    if not all(
        callable(getattr(coordinator, method_name, None))
        for method_name in ("get_winner", "get_current_head")
    ):
        raise SystemAuditCompositionUnavailable(
            "system audit replay reads are unavailable",
            reason_code="composition_not_wired",
        )
    return AppendDataConflictAuditObservationUseCase(
        cast(DataConflictAuditEventOutboxWriter, coordinator),
        _RuntimeAuthorityScopeProvider(composition.authority_bundle),
    )


def build_data_publication_rollback_audit_writer(
    *, environment: str = "production", using: str = "default"
) -> AppendDataPublicationRollbackAuditObservationUseCase:
    """Build the canonical scoped writer used by publication rollbacks."""

    composition = _build_system_audit_runtime_composition(
        environment=environment,
        using=using,
    )
    coordinator = composition.event_outbox_coordinator
    if not all(
        callable(getattr(coordinator, method_name, None))
        for method_name in ("get_winner", "get_current_head")
    ):
        raise SystemAuditCompositionUnavailable(
            "system audit replay reads are unavailable",
            reason_code="composition_not_wired",
        )
    return AppendDataPublicationRollbackAuditObservationUseCase(
        cast(DataPublicationRollbackAuditEventOutboxWriter, coordinator),
        _RuntimeAuthorityScopeProvider(composition.authority_bundle),
    )


class SystemAuditOutboxPublisherUnavailable(RuntimeError):
    """Compatibility error for an unavailable canonical audit runtime."""

    def __init__(self, message: str, *, reason_code: str) -> None:
        checked_reason = _bounded_reason(reason_code)
        super().__init__(message)
        self.reason_code = checked_reason


def get_system_audit_outbox_dispatcher() -> DispatchSystemAuditOutboxUseCase:
    """Resolve the canonical production composition root."""

    try:
        return build_system_audit_outbox_dispatcher()
    except SystemAuditCompositionUnavailable as error:
        reason_code = _bounded_reason(error.reason_code)
    except Exception:
        reason_code = "runtime_composition_failed"
    raise SystemAuditOutboxPublisherUnavailable(
        "system audit outbox runtime is unavailable",
        reason_code=reason_code,
    ) from None


__all__ = [
    "SystemAuditOutboxPublisherUnavailable",
    "build_data_conflict_audit_writer",
    "build_data_decision_read_audit_writer",
    "build_data_freshness_audit_writer",
    "build_data_failover_audit_writer",
    "build_data_fetch_audit_writer",
    "build_data_publication_audit_writer",
    "build_publication_activation_audit_writer",
    "build_data_publication_rollback_audit_writer",
    "build_data_provider_health_audit_writer",
    "build_data_quality_audit_writer",
    "build_data_repair_audit_writer",
    "build_data_reliability_audit_writers",
    "build_data_validation_audit_writer",
    "build_system_audit_outbox_dispatcher",
    "get_system_audit_authority_lease",
    "get_system_audit_outbox_dispatcher",
    "preflight_system_audit_runtime",
]
