"""Django repositories for Data Center egress rules and audit evidence."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from django.db import DatabaseError, router, transaction
from psycopg import Connection
from psycopg import Error as PsycopgError
from psycopg.pq import TransactionStatus

from apps.data_center.application.egress_service import (
    AuditWriteBinding,
    CommittedAttempt,
    EgressTransportResult,
)
from apps.data_center.domain.egress_routing import (
    EgressRequestContext,
    EgressRouteRule,
    EgressRoutingError,
    EgressStrategy,
    target_hostname,
    validate_rule_set,
)
from core.exceptions import DataFetchError

from .egress_models import EgressRequestAuditModel, EgressRoutingRuleModel
from .models import ProviderConfigModel

logger = logging.getLogger(__name__)


class EgressRoutingRuleRepository:
    """Persist and project routing rules without importing them into domain code."""

    def list(self, *, include_disabled: bool = True) -> tuple[EgressRouteRule, ...]:
        """Return rules ordered by priority and persistent identifier."""

        queryset = EgressRoutingRuleModel._default_manager.all()
        if not include_disabled:
            queryset = queryset.filter(enabled=True)
        return tuple(self._to_domain(model) for model in queryset)

    def get(self, rule_id: int) -> EgressRouteRule | None:
        """Read one persisted rule."""

        model = EgressRoutingRuleModel._default_manager.filter(pk=rule_id).first()
        return self._to_domain(model) if model is not None else None

    @transaction.atomic
    def create(self, rule: EgressRouteRule) -> EgressRouteRule:
        """Serialize conflict checks and insertion on the existing provider row."""

        self._lock_providers((rule.provider_id,))
        validate_rule_set(self.list() + (rule,))

        model = EgressRoutingRuleModel._default_manager.create(
            provider_id=rule.provider_id,
            dataset_key=rule.dataset_key,
            domain_pattern=rule.domain_pattern,
            deployment_region=rule.deployment_region,
            strategy=rule.strategy.value,
            fixed_egress_id=rule.fixed_egress_id,
            priority=rule.priority,
            enabled=rule.enabled,
        )
        return self._to_domain(model)

    @transaction.atomic
    def update(self, rule_id: int, rule: EgressRouteRule) -> EgressRouteRule | None:
        """Replace one route rule while retaining its identifier."""

        model = (
            EgressRoutingRuleModel._default_manager.select_for_update().filter(pk=rule_id).first()
        )
        if model is None:
            return None
        self._lock_providers((model.provider_id, rule.provider_id))
        validate_rule_set(tuple(item for item in self.list() if item.rule_id != rule_id) + (rule,))
        model.provider_id = rule.provider_id
        model.dataset_key = rule.dataset_key
        model.domain_pattern = rule.domain_pattern
        model.deployment_region = rule.deployment_region
        model.strategy = rule.strategy.value
        model.fixed_egress_id = rule.fixed_egress_id
        model.priority = rule.priority
        model.enabled = rule.enabled
        model.save(
            update_fields=[
                "provider_id",
                "dataset_key",
                "domain_pattern",
                "deployment_region",
                "strategy",
                "fixed_egress_id",
                "priority",
                "enabled",
                "updated_at",
            ]
        )
        return self._to_domain(model)

    @staticmethod
    def _lock_providers(provider_ids: tuple[int, ...]) -> None:
        """Use stable provider locks, including when no routing rule exists yet."""
        expected = set(provider_ids)
        existing = set(
            ProviderConfigModel._default_manager.select_for_update()
            .filter(pk__in=expected)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if existing != expected:
            raise EgressRoutingError("provider does not exist", code="EGRESS_PROVIDER_NOT_FOUND")

    @staticmethod
    def _to_domain(model: EgressRoutingRuleModel) -> EgressRouteRule:
        """Convert a model row into the pure rule value object."""

        return EgressRouteRule(
            rule_id=int(model.pk),
            provider_id=int(model.provider_id),
            dataset_key=model.dataset_key,
            domain_pattern=model.domain_pattern,
            deployment_region=model.deployment_region,
            strategy=EgressStrategy(model.strategy),
            fixed_egress_id=(
                int(model.fixed_egress_id) if model.fixed_egress_id is not None else None
            ),
            priority=int(model.priority),
            enabled=bool(model.enabled),
        )


@dataclass(frozen=True, slots=True, repr=False)
class _IndependentAuditBinding:
    """Hold only the authenticated connection identity, never a transaction or cursor."""

    alias: str
    driver: object

    def assert_current(self) -> None:
        """Require the original PostgreSQL connection, including native idle state."""
        try:
            if router.db_for_write(EgressRequestAuditModel) != self.alias:
                raise DataFetchError("Audit destination changed", code="EGRESS_AUDIT_UNCONFIRMED")
            db = transaction.get_connection(using=self.alias)
            driver = self.driver
            # SQL BEGIN can leave both autocommit flags true outside Django atomic().
            if (
                db.vendor != "postgresql"
                or not isinstance(driver, Connection)
                or db.connection is not driver
                or db.in_atomic_block is not False
                or db.needs_rollback is not False
                or db.closed_in_transaction is not False
                or driver.closed is not False
                or driver.broken is not False
                or transaction.get_autocommit(using=self.alias) is not True
                or driver.autocommit is not True
                or driver.read_only is True
                or driver.info.transaction_status is not TransactionStatus.IDLE
                or db.connection is not driver
            ):
                raise DataFetchError(
                    "Audit requires an independent commit", code="EGRESS_AUDIT_UNCONFIRMED"
                )
        except (
            DatabaseError,
            PsycopgError,
            AttributeError,
            RuntimeError,
            TypeError,
            ValueError,
            OSError,
        ) as exc:
            raise DataFetchError(
                "Audit state unavailable", code="EGRESS_AUDIT_UNCONFIRMED"
            ) from exc


class EgressAuditRepository:
    """Write bounded request-attempt evidence without persisting URLs or secrets."""

    def prepare_confirmed(self) -> AuditWriteBinding:
        """Pin the existing writer connection. No SQL, reconnect, cursor or transaction."""
        try:
            alias = router.db_for_write(EgressRequestAuditModel)
            binding = _IndependentAuditBinding(
                alias, transaction.get_connection(using=alias).connection
            )
            binding.assert_current()
            return binding
        except DatabaseError as exc:
            raise DataFetchError("Audit preflight failed", code="EGRESS_AUDIT_UNCONFIRMED") from exc

    def record_confirmed(
        self,
        *,
        binding: AuditWriteBinding,
        request_id: UUID,
        context: EgressRequestContext,
        result: EgressTransportResult,
    ) -> CommittedAttempt:
        """Require an outer, committed insert for a single direct attempt. Never retry."""
        committed = False

        def confirm() -> None:
            nonlocal committed
            committed = True

        try:
            if type(binding) is not _IndependentAuditBinding:
                raise DataFetchError("Missing audit binding", code="EGRESS_AUDIT_UNCONFIRMED")
            binding.assert_current()
            alias = binding.alias
            with transaction.atomic(using=alias, durable=True):
                row = EgressRequestAuditModel._default_manager.using(alias).create(
                    request_id=request_id,
                    provider_id=context.provider_id,
                    dataset_key=context.dataset_key,
                    target_host=target_hostname(context.target_url),
                    deployment_region=context.deployment_region,
                    rule_id=None,
                    egress_id=None,
                    attempt=1,
                    outcome=result.outcome,
                    error_code=result.error_code,
                    latency_ms=result.latency_ms,
                )
                if type(row.pk) is not int or row.pk <= 0 or row.request_id != request_id:
                    raise DataFetchError("Invalid audit row", code="EGRESS_AUDIT_UNCONFIRMED")
                transaction.on_commit(confirm, using=alias)
        except DatabaseError as exc:
            raise DataFetchError(
                "Audit persistence failed", code="EGRESS_AUDIT_UNCONFIRMED"
            ) from exc
        if not committed:
            raise DataFetchError("Missing audit commit", code="EGRESS_AUDIT_UNCONFIRMED")
        binding.assert_current()
        return CommittedAttempt(row.request_id, row.pk)

    def record(
        self,
        *,
        request_id: UUID,
        provider_id: int | None,
        dataset_key: str,
        target_host: str,
        deployment_region: str,
        rule_id: int | None,
        egress_id: int | None,
        attempt: int,
        outcome: str,
        error_code: str = "",
        latency_ms: float | None = None,
    ) -> None:
        """Persist one redacted attempt record, failing closed on invalid values."""

        if isinstance(attempt, bool) or attempt < 1:
            raise ValueError("invalid_egress_attempt")
        try:
            with transaction.atomic():
                EgressRequestAuditModel._default_manager.create(
                    request_id=request_id,
                    provider_id=provider_id,
                    dataset_key=str(dataset_key)[:120],
                    target_host=str(target_host)[:253],
                    deployment_region=str(deployment_region)[:40],
                    rule_id=rule_id,
                    egress_id=egress_id,
                    attempt=attempt,
                    outcome=str(outcome)[:24],
                    error_code=str(error_code)[:80],
                    latency_ms=latency_ms,
                )
        except DatabaseError as exc:
            logger.error(
                "EGRESS_AUDIT_WRITE_FAILED request_id=%s error=%s", request_id, type(exc).__name__
            )


__all__ = ["EgressAuditRepository", "EgressRoutingRuleRepository"]
