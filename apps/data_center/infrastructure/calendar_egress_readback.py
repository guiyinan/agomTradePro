"""Observe the unactivated pair and all its dependencies at one statement snapshot."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Protocol, cast
from uuid import UUID

from apps.data_center.application.calendar_dispatch import CalendarPendingReadback
from apps.data_center.application.calendar_readback import (
    SHANGHAI,
    CalendarPointer,
    CalendarReadbackSeal,
    validate_calendar_pointers,
)
from apps.data_center.domain.egress_routing import target_hostname
from apps.data_center.infrastructure.calendar_readback_fact import verify_calendar_fact


class CalendarReadbackCursor(Protocol):
    """A fresh, independently authenticated read-only PostgreSQL tuple cursor."""

    def execute(self, sql: str, params: tuple[object, ...]) -> object:
        """Run one fixed statement with parameters."""
        ...

    def fetchall(self) -> list[tuple[object, ...]]:
        """Return the unmodified bounded result."""
        ...


_AUDIT_FIELDS = tuple(
    "request_id provider_id dataset_key target_host deployment_region rule_id egress_id attempt outcome error_code created_at".split()
)
FACT_FIELDS = tuple(
    "snapshot_id raw_payload_id raw_payload_hash exchange coverage_start coverage_end days provider_name raw_reference content_hash first_seen_at recorded_at source_published_at record_digest".split()
)
RAW_FIELDS = tuple(
    "payload_id dataset_key provider_name payload_hash schema_fingerprint payload fetched_at request_params run_id batch_id content_type parser_version redacted payload_size_bytes retention_until".split()
)
_HEAD_FIELDS = (
    "dataset_key",
    "publication_key",
    "activation_id",
    "publication_id",
    "publication_hash",
    "pointer_id",
    "updated_at",
)


def _columns(table: str, fields: tuple[str, ...], order: str) -> str:
    # Fixed internal identifiers only. Typed arrays preserve UUIDs, UTC and JSONB.
    return ", ".join(f"ARRAY(SELECT {field} FROM {table} ORDER BY {order})" for field in fields)


_QUERY = f"""
WITH bounds AS (SELECT %s::timestamptz AS lo, %s::timestamptz AS hi),
audits AS MATERIALIZED (
 SELECT a.* FROM public.data_center_egress_request_audit a CROSS JOIN bounds
 WHERE request_id IN (%s,%s)
 OR (dataset_key='data_center.exchange_calendar_snapshot' AND created_at>=lo AND created_at<hi)
 LIMIT 3
), facts AS MATERIALIZED (
 SELECT f.* FROM public.data_center_exchange_calendar_snapshot_fact f CROSS JOIN bounds
 WHERE snapshot_id IN (%s,%s) OR raw_payload_id IN (%s,%s)
 OR (first_seen_at>=lo AND first_seen_at<hi) OR (recorded_at>=lo AND recorded_at<hi)
 LIMIT 3
), raws AS MATERIALIZED (
 SELECT p.* FROM public.data_center_raw_payload p CROSS JOIN bounds
 WHERE dataset_key='data_center.exchange_calendar_snapshot'
 AND (payload_id IN (%s,%s) OR (fetched_at>=lo AND fetched_at<hi))
 LIMIT 3
), heads AS MATERIALIZED (
 SELECT h.* FROM public.data_center_canonical_publication_pointer h
 WHERE publication_key='current' OR pg_catalog.starts_with(publication_key,'exchange-calendar:')
 LIMIT %s
)
SELECT d.oid::bigint, pg_catalog.pg_backend_pid(),
 pg_catalog.current_setting('transaction_isolation'),pg_catalog.current_setting('transaction_read_only'),
 pg_catalog.current_setting('TimeZone'),current_user,session_user,d.datname,ctl.system_identifier::text,
 pg_catalog.pg_is_in_recovery(),
 (NOT r.rolsuper AND NOT r.rolcreaterole AND NOT r.rolcreatedb AND NOT r.rolreplication
 AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid)
 AND NOT r.rolbypassrls AND NOT pg_catalog.pg_has_role(d.datdba,'MEMBER')),
 (SELECT count(*)=5 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='public' AND c.relname IN ('data_center_egress_request_audit',
 'data_center_exchange_calendar_snapshot_fact','data_center_raw_payload',
 'data_center_canonical_publication_pointer','data_center_egress_routing_rule')
 AND c.relkind='r' AND c.relpersistence='p' AND NOT c.relispartition AND NOT c.relhassubclass
 AND NOT c.relrowsecurity AND NOT pg_catalog.row_security_active(c.oid)
 AND NOT pg_catalog.pg_has_role(c.relowner,'MEMBER')
 AND pg_catalog.has_table_privilege(c.oid,'SELECT')
 AND NOT pg_catalog.has_table_privilege(c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 AND NOT pg_catalog.has_any_column_privilege(c.oid,'INSERT,UPDATE,REFERENCES')),
 -- Only canonical, disjoint dataset keys prove irrelevance. A wildcard or padded key blocks.
 NOT EXISTS (
   SELECT 1 FROM public.data_center_egress_routing_rule
   WHERE dataset_key = 'data_center.exchange_calendar_snapshot'
      OR dataset_key IS NULL OR dataset_key !~ '^[A-Za-z0-9_.-]+$'
 ),
 {_columns("audits",_AUDIT_FIELDS,"id")},
 {_columns("facts",FACT_FIELDS,"snapshot_id")},
 {_columns("raws",RAW_FIELDS,"payload_id")},
 {_columns("heads",_HEAD_FIELDS,"pointer_id")}
FROM pg_catalog.pg_database d JOIN pg_catalog.pg_roles r ON r.rolname=current_user
CROSS JOIN pg_catalog.pg_control_system() ctl WHERE d.datname=pg_catalog.current_database()
"""


def _unpack(
    arrays: tuple[object, ...], fields: tuple[str, ...], size: int
) -> list[dict[str, object]]:
    if len(arrays) != len(fields) or any(type(a) is not list or len(a) != size for a in arrays):
        raise ValueError("calendar row count")
    columns = cast(tuple[list[object], ...], arrays)
    return [dict(zip(fields, row, strict=True)) for row in zip(*columns, strict=True)]


def _pairs(arrays: tuple[object, ...], fields: tuple[str, ...]) -> dict[UUID, dict[str, object]]:
    by_id: dict[UUID, dict[str, object]] = {}
    for row in _unpack(arrays, fields, 2):
        key = row[fields[0]]
        if type(key) is not UUID or key in by_id:
            raise ValueError("duplicate calendar identity")
        by_id[key] = row
    return by_id


def _verify_attempt(record: CalendarPendingReadback, row: dict[str, object]) -> None:
    ctx = record.key.binding.context
    at = row["created_at"]
    if (
        type(row["provider_id"]) is not int
        or type(row["attempt"]) is not int
        or type(at) is not datetime
        or at.utcoffset() != timedelta(0)
        or tuple(row.values())
        != (
            record.key.request_id,
            ctx.provider_id,
            ctx.dataset_key,
            target_hostname(ctx.target_url),
            ctx.deployment_region,
            None,
            None,
            1,
            "success",
            "",
            record.audited_at,
        )
    ):
        raise ValueError("calendar audit mismatch")


def _pointers(arrays: tuple[object, ...], expected: tuple[CalendarPointer, ...]) -> None:
    actual = tuple(
        CalendarPointer(
            cast(str, row["dataset_key"]),
            cast(str, row["publication_key"]),
            cast(str, row["activation_id"]),
            cast(UUID, row["publication_id"]),
            cast(str, row["publication_hash"]),
            cast(UUID, row["pointer_id"]),
            cast(datetime, row["updated_at"]),
        )
        for row in _unpack(arrays, _HEAD_FIELDS, len(expected))
    )
    validate_calendar_pointers(actual)
    if set(actual) != set(expected):
        raise ValueError("calendar publication changed")


def _verify_identity(row: tuple[object, ...], pin: CalendarReadbackSeal) -> None:
    target = pin.target
    if len(row) < 13 or type(row[1]) is not int or row[1] <= 0 or row[1] in target.writer_pids:
        raise ValueError("calendar reader backend")
    expected = (
        target.database_oid,
        row[1],
        "read committed",
        "on",
        "UTC",
        target.reader_role,
        target.reader_role,
        target.database_name,
        target.system_identifier,
        False,
        True,
        True,
        True,
    )
    if any(type(a) is not type(b) or a != b for a, b in zip(row[:13], expected, strict=True)):
        raise ValueError("calendar read-only identity")


def observe_calendar_pair(cursor: CalendarReadbackCursor, pin: CalendarReadbackSeal) -> None:
    """Compare all visible attempts and original payloads, without settling or publishing."""
    day = pin.cutoff.astimezone(SHANGHAI).date()
    start = datetime.combine(day, time.min, SHANGHAI).astimezone(UTC)
    snapshots = tuple(UUID(r.snapshot.snapshot_id) for r in pin.records)
    raw_ids = tuple(UUID(r.snapshot.raw_payload_id) for r in pin.records)
    cursor.execute(
        _QUERY,
        (
            start,
            start + timedelta(days=1),
            *pin.attempts,
            *snapshots,
            *raw_ids,
            *raw_ids,
            len(pin.pointers) + 1,
        ),
    )
    rows = cursor.fetchall()
    if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not tuple:
        raise ValueError("calendar observation missing")
    row = rows[0]
    _verify_identity(row, pin)
    a = 13 + len(_AUDIT_FIELDS)
    f = a + len(FACT_FIELDS)
    r = f + len(RAW_FIELDS)
    audits = _pairs(row[13:a], _AUDIT_FIELDS)
    facts = _pairs(row[a:f], FACT_FIELDS)
    raws = _pairs(row[f:r], RAW_FIELDS)
    _pointers(row[r:], pin.pointers)
    for record, sid, rid in zip(pin.records, snapshots, raw_ids, strict=True):
        if (
            record.key.request_id not in audits
            or sid not in facts
            or rid not in raws
            or facts[sid]["raw_payload_id"] != rid
        ):
            raise ValueError("calendar row binding")
        _verify_attempt(record, audits[record.key.request_id])
        verify_calendar_fact(record, snapshot=facts[sid], raw=raws[rid])
