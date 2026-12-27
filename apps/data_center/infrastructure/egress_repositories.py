"""Django repositories for Data Center egress rules and audit evidence."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from django.db import DatabaseError, router, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from psycopg import Connection
from psycopg import Error as PsycopgError
from psycopg.pq import TransactionStatus

from apps.data_center.application.calendar_dispatch import CalendarSlot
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


def require_calendar_primary(db: BaseDatabaseWrapper, slot: CalendarSlot) -> None:
    """Check the writer in the locked publisher transaction before any external debit."""
    target = slot.writer_target
    expected = (
        slot.writer_pid,
        target.system_identifier,
        target.database_name,
        target.database_oid,
        False,
        "off",
    )
    try:
        with db.cursor() as cursor:
            cursor.execute("""
                SELECT pg_catalog.pg_backend_pid(), ctl.system_identifier::text,
                       d.datname, d.oid::bigint, pg_catalog.pg_is_in_recovery(),
                       pg_catalog.current_setting('transaction_read_only')
                  FROM pg_catalog.pg_database d CROSS JOIN pg_catalog.pg_control_system() ctl
                 WHERE d.datname = pg_catalog.current_database()
                """)
            rows = cursor.fetchall()
    except (DatabaseError, PsycopgError, OSError) as exc:
        raise DataFetchError(
            "Calendar primary unavailable", code="CALENDAR_DISPATCH_UNVERIFIED"
        ) from exc
    if (
        len(rows) != 1
        or type(rows[0]) is not tuple
        or len(rows[0]) != len(expected)
        or any(type(a) is not type(b) or a != b for a, b in zip(rows[0], expected, strict=True))
    ):
        raise DataFetchError("Calendar primary mismatch", code="CALENDAR_DISPATCH_UNVERIFIED")


class CalendarAtomicScope:
    """Distinguish successive uses of the same Django Atomic object without querying PG."""

    def __init__(self, db: BaseDatabaseWrapper) -> None:
        if (
            getattr(db, "commit_on_exit", None) is not True
            or db.in_atomic_block is not True
            or db.needs_rollback is not False
        ):
            raise DataFetchError(
                "Calendar outer transaction required", code="CALENDAR_DISPATCH_UNVERIFIED"
            )

        def marker() -> None:
            # No receipt or side effect. Django drops this on rollback or drains it on commit.
            return None

        self._marker = marker
        db.on_commit(marker)

    def active(self, db: BaseDatabaseWrapper) -> bool:
        """Require this registration to still belong to the live caller transaction."""
        return (
            getattr(db, "commit_on_exit", None) is True
            and db.in_atomic_block is True
            and db.needs_rollback is False
            and any(entry[1] is self._marker for entry in db.run_on_commit)
        )


@dataclass(frozen=True, slots=True, repr=False)
class _CalendarAuditBinding:
    """The calendar writer must stay in its existing PostgreSQL atomic block."""

    driver: object
    outer: object
    inner: object
    scope: CalendarAtomicScope

    def assert_current(self) -> None:
        """Reject session, routing, transaction or rollback drift without a SQL probe."""
        try:
            db = transaction.get_connection(using="default")
            driver = self.driver
            if (
                router.db_for_write(EgressRequestAuditModel) != "default"
                or router.db_for_read(EgressRequestAuditModel) != "default"
                or db.alias != "default"
                or db.vendor != "postgresql"
                or db.in_atomic_block is not True
                or not self.scope.active(db)
                or db.needs_rollback is not False
                or db.closed_in_transaction is not False
                or not db.atomic_blocks
                or db.atomic_blocks[0] is not self.outer
                or db.atomic_blocks[-1] is not self.inner
                or not isinstance(driver, Connection)
                or db.connection is not driver
                or driver.closed is not False
                or driver.broken is not False
                or db.get_autocommit() is not False
                or driver.autocommit is not False
                or driver.read_only is True
                or driver.info.transaction_status is not TransactionStatus.INTRANS
                or db.connection is not driver
            ):
                raise DataFetchError(
                    "Calendar writer transaction changed", code="CALENDAR_DISPATCH_UNVERIFIED"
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
                "Calendar writer unavailable", code="CALENDAR_DISPATCH_UNVERIFIED"
            ) from exc


class EgressAuditRepository:
    """Write bounded request-attempt evidence without persisting URLs or secrets."""

    def prepare_calendar(self) -> AuditWriteBinding:
        """Pin the active calendar transaction, keeping ordinary and listing writes separate."""
        db = transaction.get_connection(using="default")
        if not db.atomic_blocks:
            raise DataFetchError(
                "Calendar transaction missing", code="CALENDAR_DISPATCH_UNVERIFIED"
            )
        fence = _CalendarAuditBinding(
            db.connection, db.atomic_blocks[0], db.atomic_blocks[-1], CalendarAtomicScope(db)
        )
        fence.assert_current()
        return fence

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


__all__ = ["CalendarAtomicScope", "EgressAuditRepository", "EgressRoutingRuleRepository"]
