"""Read-only PostgreSQL observations for the isolated NAV execution fence."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol, cast
from uuid import UUID

from django.db import DatabaseError, connections, transaction
from django.db.backends.base.base import BaseDatabaseWrapper

from apps.data_center.application.personal_research_nav_execution import (
    NavActor,
    NavConnectionEvidence,
    NavDatabaseBinding,
    NavDatabaseIdentity,
    NavExecutionAction,
    NavExecutionDecision,
    NavExecutionLease,
    NavExecutionMeter,
    NavExecutionRequest,
    NavExecutionVerifier,
    NavPointerHead,
    nav_database_binding_hash,
    validate_nav_execution,
)
from apps.data_center.application.personal_research_nav_group import (
    FrozenNavGroupScope,
    NavGroupManifest,
)
from apps.data_center.domain.market_time import cn_market_date_from_observation
from core.exceptions import DataValidationError

_SESSION_SQL = """
SELECT control.system_identifier::pg_catalog.text, db.oid::pg_catalog.int8, db.datname,
       current_user::pg_catalog.text, session_user::pg_catalog.text,
       pg_catalog.pg_backend_pid(),
       pg_catalog.pg_current_xact_id_if_assigned()::pg_catalog.text,
       pg_catalog.current_setting('transaction_isolation'),
       pg_catalog.current_setting('transaction_read_only'),
       pg_catalog.pg_is_in_recovery(), pg_catalog.clock_timestamp(),
       EXISTS (
           SELECT 1 FROM pg_catalog.pg_roles AS role
            WHERE (pg_catalog.pg_has_role(current_user, role.oid, 'MEMBER')
                OR pg_catalog.pg_has_role(session_user, role.oid, 'MEMBER'))
              AND (role.rolsuper OR role.rolcreaterole OR role.rolcreatedb
                   OR role.rolreplication OR role.rolbypassrls
                   OR role.oid = db.datdba OR pg_catalog.left(role.rolname, 3) = 'pg_')
       ),
       (SELECT activity.usename::pg_catalog.text
          FROM pg_catalog.pg_stat_activity AS activity
         WHERE activity.pid = pg_catalog.pg_backend_pid())
  FROM pg_catalog.pg_control_system() AS control
 CROSS JOIN pg_catalog.pg_database AS db
 WHERE db.datname = pg_catalog.current_database()
"""

_POINTER_SQL = """
SELECT p.pointer_id, p.dataset_key, p.publication_key, p.publication_id::pg_catalog.text,
       p.publication_hash, p.activation_id, pg_catalog.pg_backend_pid(),
       pg_catalog.pg_current_xact_id_if_assigned()::pg_catalog.text
  FROM ONLY public.data_center_canonical_publication_pointer AS p
 WHERE p.dataset_key = 'fund.nav' AND p.publication_key = %s
 LIMIT 2
"""


class NavAccountFenceIdentity(Protocol):
    """The identity returned by the active Account fence capture."""

    @property
    def using(self) -> str: ...

    @property
    def wrapper_token(self) -> object: ...

    @property
    def dbapi_token(self) -> object: ...

    @property
    def backend_pid(self) -> int: ...

    @property
    def transaction_xid(self) -> str: ...

    @property
    def generation(self) -> int | None: ...


class NavAccountFenceCapture(Protocol):
    """Capture the live Account fence through its owning composition root."""

    def __call__(
        self, *, using: str, connection: BaseDatabaseWrapper, generation: int | None = None
    ) -> NavAccountFenceIdentity: ...


@dataclass(frozen=True, slots=True)
class NavPostgresObservation:
    """Observed session metadata. This is not an authorization or ACL proof."""

    system_identifier: str
    database_oid: int
    database_name: str
    role: str
    backend_pid: int
    transaction_xid: str
    account_generation: int
    observed_at: datetime
    wrapper_token: object = field(repr=False, compare=False)
    dbapi_token: object = field(repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class _SessionRow:
    system_identifier: str
    database_oid: int
    database_name: str
    current_role: str
    session_role: str
    backend_role: str
    backend_pid: int
    transaction_xid: str
    observed_at: datetime


def _fail() -> DataValidationError:
    return DataValidationError(
        "The isolated NAV PostgreSQL session could not be verified.",
        code="NAV_POSTGRES_PROBE_UNAVAILABLE",
    )


def _utc(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise _fail()
    return value.astimezone(UTC)


def _positive_text(value: object) -> bool:
    return (
        type(value) is str
        and 0 < len(value) <= 32
        and value.isascii()
        and value.isdecimal()
        and int(value) > 0
    )


def _require_outer(connection: BaseDatabaseWrapper) -> object:
    physical = connection.connection
    if (
        connection.alias != "default"
        or connection.vendor != "postgresql"
        or physical is None
        or not connection.in_atomic_block
        or type(connection.atomic_blocks) is not list
        or len(connection.atomic_blocks) != 1
        or connection.commit_on_exit is not True
        or type(connection.savepoint_ids) is not list
        or bool(connection.savepoint_ids)
        or connection.needs_rollback
        or connection.closed_in_transaction
        or connection.get_autocommit()
    ):
        raise _fail()
    return physical


class _WriterFence(Protocol):
    @property
    def account_generation(self) -> int: ...

    @property
    def transaction_id(self) -> str: ...


def _require_fence(
    capture_fence: NavAccountFenceCapture,
    connection: BaseDatabaseWrapper,
    physical: object,
    lease: _WriterFence,
) -> tuple[int, str]:
    if _require_outer(connection) is not physical:
        raise _fail()
    fence = capture_fence(
        using="default", connection=connection, generation=lease.account_generation
    )
    if (
        fence.using != "default"
        or fence.wrapper_token is not connection
        or fence.dbapi_token is not physical
        or type(fence.backend_pid) is not int
        or fence.backend_pid <= 0
        or not _positive_text(fence.transaction_xid)
        or fence.transaction_xid != lease.transaction_id
        or type(fence.generation) is not int
        or fence.generation != lease.account_generation
        or _require_outer(connection) is not physical
    ):
        raise _fail()
    return fence.backend_pid, fence.transaction_xid


def _read_session(connection: BaseDatabaseWrapper, binding: NavDatabaseBinding) -> _SessionRow:
    with connection.cursor() as cursor:
        cursor.execute(_SESSION_SQL)
        row = cast(tuple[object, ...] | None, cursor.fetchone())
    if type(row) is not tuple or len(row) != 13:
        raise _fail()
    (
        system,
        oid,
        name,
        current,
        session,
        pid,
        xid,
        isolation,
        read_only,
        recovery,
        stamp,
        privileged,
        backend_role,
    ) = row
    if (
        not _positive_text(system)
        or type(oid) is not int
        or oid <= 0
        or type(name) is not str
        or not name
        or type(current) is not str
        or not current
        or type(session) is not str
        or not session
        or type(backend_role) is not str
        or type(pid) is not int
        or pid <= 0
        or not _positive_text(xid)
        or isolation != "read committed"
        or read_only != "off"
        or recovery is not False
        or privileged is not False
        or system != binding.target.system_identifier
        or oid != binding.target.database_oid
        or name != binding.target.database_name
        or current != binding.writer_role
        or session != binding.writer_role
        or backend_role != binding.writer_role
    ):
        raise _fail()
    return _SessionRow(
        cast(str, system),
        oid,
        name,
        current,
        session,
        backend_role,
        pid,
        cast(str, xid),
        _utc(stamp),
    )


def _mark_rollback(connection: BaseDatabaseWrapper) -> None:
    if connection.in_atomic_block:
        transaction.set_rollback(True, using="default")


def _read_fenced_writer(
    connection: BaseDatabaseWrapper,
    binding: NavDatabaseBinding,
    lease: _WriterFence,
    capture_fence: NavAccountFenceCapture,
    *,
    checked: datetime,
    acquired: datetime,
    expires: datetime,
) -> NavPostgresObservation:
    """Pin two reads to the same physical Account fence and approved interval."""

    physical = _require_outer(connection)
    fence_before = _require_fence(capture_fence, connection, physical, lease)
    first = _read_session(connection, binding)
    if _require_outer(connection) is not physical:
        raise _fail()
    second = _read_session(connection, binding)
    fence_after = _require_fence(capture_fence, connection, physical, lease)
    if (
        fence_before != fence_after
        or fence_before != (first.backend_pid, first.transaction_xid)
        or replace(second, observed_at=first.observed_at) != first
        or not checked <= acquired <= first.observed_at <= second.observed_at < expires
    ):
        raise _fail()
    return NavPostgresObservation(
        second.system_identifier,
        second.database_oid,
        second.database_name,
        second.current_role,
        second.backend_pid,
        second.transaction_xid,
        lease.account_generation,
        second.observed_at,
        connection,
        physical,
    )


def read_nav_postgres_observation(
    *, binding: NavDatabaseBinding, lease: NavExecutionLease, capture_fence: NavAccountFenceCapture
) -> NavPostgresObservation:
    """Read the live post-fence session and reject drift without granting authority.

    The capture function must be the trusted Account composition-root adapter.
    The lease transaction ID must be the PostgreSQL xid text. The caller still
    verifies the lease, connection ID, approved instance binding, full object ACLs,
    routing, cache and exclusive writer independently. This result cannot authorize
    a write or establish those properties.
    """

    connection = connections["default"]
    try:
        if (
            type(binding) is not NavDatabaseBinding
            or type(binding.target) is not NavDatabaseIdentity
            or type(lease) is not NavExecutionLease
            or type(lease.account_generation) is not int
            or lease.account_generation < 0
            or type(lease.process_id) is not int
            or lease.process_id != os.getpid()
            or binding.binding_hash != nav_database_binding_hash(binding)
            or lease.database_binding_hash != binding.binding_hash
            or lease.role != binding.writer_role
            or lease.runtime_id != binding.runtime_id
        ):
            raise _fail()
        return _read_fenced_writer(
            connection,
            binding,
            lease,
            capture_fence,
            checked=_utc(lease.checked_at),
            acquired=_utc(lease.acquired_at),
            expires=_utc(lease.valid_until),
        )
    except DatabaseError as error:
        _mark_rollback(connection)
        raise _fail() from error
    except BaseException:
        _mark_rollback(connection)
        raise


@dataclass(frozen=True, slots=True)
class NavPostgresPointerBinding:
    """Approved NAV scope and the independently verified locked pointer identity."""

    publication_key: str
    pointer_id: UUID
    activation_id: str | None
    head: NavPointerHead
    lease_hash: str


class NavPostgresExecutionVerifier(NavExecutionVerifier, Protocol):
    """Trusted read-only authority supplied by the isolated composition root."""

    def read_connection_evidence(
        self,
        *,
        scope: FrozenNavGroupScope,
        binding: NavDatabaseBinding,
        lease: NavExecutionLease,
        observation: NavPostgresObservation,
    ) -> NavConnectionEvidence | None:
        """Bind independent instance, ACL, routing and writer proof to this live session.

        Authenticate the connection ID against both tokens, backend PID and xid.
        Return no evidence if any proof is unavailable. Never infer permission
        from the probe or the requested binding.
        """
        ...

    def read_pointer_binding(
        self,
        *,
        scope: FrozenNavGroupScope,
        binding: NavDatabaseBinding,
        lease: NavExecutionLease,
        observation: NavPostgresObservation,
        head: NavPointerHead,
    ) -> NavPostgresPointerBinding | None:
        """Resolve the approved fund.nav key and the row locked by verify_head.

        Authenticate the key for this pool and the activation ID against the
        complete retained journal, including reinstatements. Never derive them
        from the requested operation, its epoch or the live row alone. Only
        an independently verified empty pointer has no activation ID.
        """
        ...


def _pointer_text(value: object) -> bool:
    return (
        type(value) is str
        and 0 < len(value) <= 300
        and value.strip() == value
        and "\x00" not in value
    )


def _require_canonical_pointer(
    connection: BaseDatabaseWrapper,
    observed: NavPostgresObservation,
    pointer: NavPostgresPointerBinding,
    head: NavPointerHead,
    lease_hash: str,
) -> None:
    """Compare the independently locked row without creating, repairing or activating it."""

    publication = head.current.publication
    if (
        type(pointer) is not NavPostgresPointerBinding
        or type(pointer.head) is not NavPointerHead
        or pointer.head != head
        or type(pointer.lease_hash) is not str
        or pointer.lease_hash != lease_hash
        or type(pointer.pointer_id) is not UUID
        or not pointer.pointer_id.int
        or not _pointer_text(pointer.publication_key)
        or (publication is None and pointer.activation_id is not None)
        or (publication is not None and not _pointer_text(pointer.activation_id))
        or connections["default"] is not connection
        or _require_outer(connection) is not observed.dbapi_token
    ):
        raise _fail()
    try:
        with connection.cursor() as cursor:
            cursor.execute(_POINTER_SQL, (pointer.publication_key,))
            row = cast(tuple[object, ...] | None, cursor.fetchone())
            if row is None or cursor.fetchone() is not None:
                raise _fail()
    except DatabaseError as error:
        raise _fail() from error
    if (
        type(row) is not tuple
        or len(row) != 8
        or type(row[0]) is not UUID
        or type(row[6]) is not int
        or row
        != (
            pointer.pointer_id,
            "fund.nav",
            pointer.publication_key,
            publication.publication_id if publication is not None else None,
            publication.publication_hash if publication is not None else "",
            pointer.activation_id if publication is not None else "",
            observed.backend_pid,
            observed.transaction_xid,
        )
        or connections["default"] is not connection
        or _require_outer(connection) is not observed.dbapi_token
    ):
        raise _fail()


def validate_nav_postgres_execution(
    *,
    scope: FrozenNavGroupScope,
    group: NavGroupManifest,
    binding: NavDatabaseBinding,
    actor: NavActor,
    lease: NavExecutionLease,
    head: NavPointerHead,
    request: NavExecutionRequest,
    meter: NavExecutionMeter,
    capture_fence: NavAccountFenceCapture,
    verifier: NavPostgresExecutionVerifier | None,
) -> NavExecutionDecision:
    """Check the fenced NAV transition immediately before a controlled write.

    The caller owns the outer transaction. No write or permission is issued.
    Recheck authority at commit. Never reuse the returned snapshot.
    """

    connection = connections["default"]
    try:
        if verifier is None:
            raise _fail()
        observed = read_nav_postgres_observation(
            binding=binding, lease=lease, capture_fence=capture_fence
        )
        if observed.wrapper_token is not connection or connections["default"] is not connection:
            raise _fail()
        evidence = verifier.read_connection_evidence(
            scope=scope, binding=binding, lease=lease, observation=observed
        )
        if (
            type(evidence) is not NavConnectionEvidence
            or _utc(evidence.observed_at) != observed.observed_at
        ):
            raise _fail()
        decision = validate_nav_execution(
            scope,
            group,
            binding,
            evidence,
            actor,
            lease,
            head,
            request,
            meter,
            observed.observed_at,
            verifier,
        )
        # Independent checks may have outlived the original session or lease.
        if (
            connections["default"] is not connection
            or _require_outer(connection) is not observed.dbapi_token
            or not callable(getattr(verifier, "read_pointer_binding", None))
        ):
            raise _fail()
        pointer = verifier.read_pointer_binding(
            scope=scope, binding=binding, lease=lease, observation=observed, head=head
        )
        if pointer is None or _require_fence(
            capture_fence, connection, observed.dbapi_token, lease
        ) != (observed.backend_pid, observed.transaction_xid):
            raise _fail()
        _require_canonical_pointer(connection, observed, pointer, head, decision.lease_hash)
        final = _read_session(connection, binding)
        if (
            final.backend_pid != observed.backend_pid
            or final.transaction_xid != observed.transaction_xid
            or not observed.observed_at <= final.observed_at < _utc(lease.valid_until)
            or (
                request.action is NavExecutionAction.ACTIVATE
                and cn_market_date_from_observation(final.observed_at) != scope.nav_date
            )
            or _require_outer(connection) is not observed.dbapi_token
            or connections["default"] is not connection
            or verifier.verify_clock(scope, evidence, lease, final.observed_at) is not True
        ):
            raise _fail()
        # The last clock check also runs inside the original Account fence.
        if (
            _require_fence(capture_fence, connection, observed.dbapi_token, lease)
            != (observed.backend_pid, observed.transaction_xid)
            or connections["default"] is not connection
        ):
            raise _fail()
        return decision
    except BaseException:
        if connection.in_atomic_block and not connection.needs_rollback:
            connection.set_rollback(True)
        raise
