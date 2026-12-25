"""Independent, single-UUID PostgreSQL readback for the issuer listing reviewer."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID


class ListingAuditCursor(Protocol):
    """Authenticated read-only PostgreSQL cursor supplied by the caller."""

    def execute(self, sql: str, params: tuple[object, ...]) -> object:
        """Execute a fixed parameterized query."""
        ...

    def fetchall(self) -> list[tuple[object, ...]]:
        """Return the bounded result without eliding duplicates."""
        ...


def verify_persisted_listing_attempt(
    cursor: ListingAuditCursor,
    *,
    database_oid: int,
    writer_pid: int,
    system_identifier: str,
    database_name: str,
    reader_role: str,
    request_id: UUID,
    row_id: int,
    provider_id: int,
    dataset_key: str,
    target_host: str,
    region: str,
    completed_at: datetime,
    sealed_at: datetime,
) -> None:
    """Require one successful direct attempt, in another backend and the same database.

    The caller owns a separately authenticated connection, transaction and role.
    Require a new statement snapshot so a transaction pinned before another
    committed attempt cannot leave that duplicate invisible to this check.
    Never narrow by success, attempt, provider or row ID before checking cardinality.
    """
    if (
        any(type(n) is not int or n <= 0 for n in (database_oid, writer_pid, row_id, provider_id))
        or type(request_id) is not UUID
        or not request_id.int
        or any(
            type(x) is not str or not x or x.strip() != x
            for x in (
                dataset_key,
                target_host,
                region,
                system_identifier,
                database_name,
                reader_role,
            )
        )
        or any(
            type(t) is not datetime or t.utcoffset() != timedelta(0)
            for t in (completed_at, sealed_at)
        )
        or completed_at > sealed_at
    ):
        raise ValueError("listing audit identity")
    cursor.execute(
        "SELECT (SELECT oid FROM pg_catalog.pg_database WHERE datname=pg_catalog.current_database()), "
        "pg_catalog.pg_backend_pid(), pg_catalog.current_setting('transaction_read_only'), "
        "id, request_id, provider_id, dataset_key, target_host, deployment_region, rule_id, "
        "egress_id, attempt, outcome, error_code, created_at, "
        "ctl.system_identifier::pg_catalog.text, pg_catalog.current_database(), "
        "current_user, session_user, "
        "pg_catalog.row_security_active(rel.oid), rel.relrowsecurity, "
        "rel.relkind::pg_catalog.text, pg_catalog.pg_is_in_recovery() "
        "FROM public.data_center_egress_request_audit "
        "CROSS JOIN pg_catalog.pg_control_system() AS ctl "
        "CROSS JOIN pg_catalog.pg_class AS rel "
        "WHERE request_id = %s "
        "AND pg_catalog.current_setting('transaction_isolation') = 'read committed' "
        "AND rel.oid = 'public.data_center_egress_request_audit'::pg_catalog.regclass LIMIT 2",
        (request_id,),
    )
    rows = cursor.fetchall()
    if len(rows) != 1 or type(rows[0]) is not tuple or len(rows[0]) != 23:
        raise ValueError("missing or duplicate listing audit")
    oid, pid, readonly, *rest = rows[0]
    recorded = rest.pop(11)
    expected = (
        row_id,
        request_id,
        provider_id,
        dataset_key,
        target_host,
        region,
        None,
        None,
        1,
        "success",
        "",
        system_identifier,
        database_name,
        reader_role,
        reader_role,
        False,
        False,
        "r",
        False,
    )
    if (
        type(oid) is not int
        or oid != database_oid
        or type(pid) is not int
        or pid <= 0
        or pid == writer_pid
        or readonly != "on"
        or type(recorded) is not datetime
        or recorded.utcoffset() != timedelta(0)
        or not completed_at <= recorded <= sealed_at
        or any(type(x) is not type(y) or x != y for x, y in zip(rest, expected, strict=True))
    ):
        raise ValueError("listing audit mismatch")
