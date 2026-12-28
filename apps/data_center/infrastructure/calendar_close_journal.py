"""PostgreSQL persistence for the original close controller, outside business rollback."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
from typing import NamedTuple, TypeAlias
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from core.exceptions import DataFetchError


def unavailable() -> DataFetchError:
    """Do not expose endpoints, database errors or request material to HTTP callers."""
    return DataFetchError("Calendar journal unverified", code="CALENDAR_DISPATCH_UNVERIFIED")


class Entry(NamedTuple):
    """An append-only event. A settlement intent never counts as a settled pair."""

    position: int
    day: date
    step: int
    approval: str
    observed: datetime
    request_id: UUID | None
    intent: str | None
    writer_pid: int | None
    payload: str


def _encode(value: object) -> str:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise unavailable()


def canonical(value: object) -> str:
    """Use the same lossless text for both stores, including microseconds."""
    return json.dumps(
        value, default=_encode, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def history_head(rows: tuple[Entry, ...]) -> str:
    """Commit to every ordered event, including attempts with no business row."""
    return sha256(canonical(rows).encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class JournalIdentity:
    """Pinned external PostgreSQL cluster, database and separate authenticated roles."""

    system_identifier: str
    database: str
    database_oid: int
    writer: str
    reader: str


_Connection: TypeAlias = psycopg.Connection[tuple[object, ...]]
_Append = Callable[[Entry], None]
_Snapshot = tuple[tuple[Entry, ...], _Append | None]

# Check the effective login and the underlying ACLs. PUBLIC grants may leave this
# login's effective rights unchanged while opening the journal to another role.
_IDENTITY = """
SELECT s.system_identifier::text, d.datname, d.oid::bigint, current_user, session_user,
       current_setting('transaction_read_only'), current_setting('transaction_isolation'),
       current_setting('fsync'), current_setting('synchronous_commit'), pg_is_in_recovery(),
       r.rolcanlogin AND NOT (
            r.rolsuper OR r.rolbypassrls OR r.rolreplication OR r.rolcreaterole OR r.rolcreatedb
            OR pg_has_role(d.datdba,'MEMBER')
            OR has_database_privilege(d.oid,'CREATE,TEMPORARY,CONNECT WITH GRANT OPTION')
            OR EXISTS (SELECT FROM aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) a
                       WHERE a.grantee=0)
            OR has_function_privilege('pg_catalog.pg_control_system()','EXECUTE WITH GRANT OPTION')
            OR EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)),
       (SELECT count(*)=2 FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
        WHERE n.nspname='calendar_control' AND c.relname IN ('lease','history')
          AND NOT pg_has_role(n.nspowner,'MEMBER')
          AND NOT has_schema_privilege(n.oid,'CREATE,USAGE WITH GRANT OPTION')
          AND NOT EXISTS (SELECT FROM aclexplode(n.nspacl) a WHERE a.grantee=0)
          AND c.relkind='r' AND c.relpersistence='p' AND NOT c.relispartition
          AND NOT c.relhassubclass AND NOT c.relrowsecurity AND NOT c.relhasrules
          AND NOT c.relhastriggers AND NOT pg_has_role(c.relowner,'MEMBER')
          AND has_table_privilege(c.oid,'SELECT')
          AND NOT EXISTS (SELECT FROM aclexplode(c.relacl) a
                          WHERE a.grantee=0 OR (a.grantee=r.oid AND a.is_grantable))
          AND NOT EXISTS (SELECT FROM pg_attribute col CROSS JOIN LATERAL aclexplode(col.attacl) a
                          WHERE col.attrelid=c.oid AND col.attnum>0 AND NOT col.attisdropped
                            AND (a.grantee=0 OR (a.grantee=r.oid AND a.is_grantable)))
          AND NOT has_table_privilege(c.oid,'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
          AND NOT has_any_column_privilege(c.oid,'REFERENCES')),
       has_table_privilege('calendar_control.history','INSERT'),
       has_any_column_privilege('calendar_control.history','INSERT'),
       has_any_column_privilege('calendar_control.history','UPDATE'),
       has_any_column_privilege('calendar_control.lease','INSERT'),
       has_column_privilege('calendar_control.lease','approval','UPDATE'),
       has_column_privilege('calendar_control.lease','guard','UPDATE')
FROM pg_database d JOIN pg_roles r ON r.rolname=current_user
CROSS JOIN pg_control_system() s WHERE d.datname=current_database()
"""
_READ = """
SELECT position,day,step,approval,observed,request_id,intent,writer_pid,payload
FROM calendar_control.history ORDER BY position
"""
_INSERT = """
INSERT INTO calendar_control.history
(position,day,step,approval,observed,request_id,intent,writer_pid,payload)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
RETURNING position,day,step,approval,observed,request_id,intent,writer_pid,payload
"""


def _check_connection(db: _Connection, expected: JournalIdentity, write: bool) -> None:
    role = expected.writer if write else expected.reader
    if db.info.transaction_status != TransactionStatus.IDLE or not db.autocommit:
        raise unavailable()
    if not role or expected.writer == expected.reader:
        raise unavailable()


def _entry(row: tuple[object, ...]) -> Entry:
    if len(row) != 9:
        raise unavailable()
    pos, day, step, approval, stamp, uid, intent, pid, payload = row
    if (
        type(pos) is not int
        or type(day) is not date
        or type(step) is not int
        or type(approval) is not str
        or type(stamp) is not datetime
        or stamp.utcoffset() != timedelta(0)
        or (uid is not None and type(uid) is not UUID)
        or (intent is not None and type(intent) is not str)
        or (pid is not None and type(pid) is not int)
        or type(payload) is not str
    ):
        raise unavailable()
    return Entry(pos, day, step, approval, stamp, uid, intent, pid, payload)


def _read(
    db: _Connection, identity: JournalIdentity, digest: str, write: bool
) -> tuple[Entry, ...]:
    if not write:
        db.execute("SET TRANSACTION READ ONLY")
    db.execute("SET LOCAL search_path = pg_catalog, pg_temp")
    db.execute("SET LOCAL TIME ZONE 'UTC'")
    db.execute("SET LOCAL lock_timeout = '2s'")
    db.execute("SET LOCAL statement_timeout = '5s'")
    role = identity.writer if write else identity.reader
    if db.execute(_IDENTITY).fetchall() != [
        (
            identity.system_identifier,
            identity.database,
            identity.database_oid,
            role,
            role,
            "off" if write else "on",
            "read committed",
            "on",
            "on",
            False,
            True,
            True,
            write,
            write,
            False,
            False,
            False,
            write,
        )
    ]:
        raise unavailable()
    # Only the harmless guard column is updatable. Revocation and writers share this lock.
    lease = db.execute(
        "SELECT approval,guard FROM calendar_control.lease FOR UPDATE"
        if write
        else "SELECT approval,guard FROM calendar_control.lease"
    ).fetchall()
    if lease != [(digest, True)]:
        raise unavailable()
    return tuple(_entry(row) for row in db.execute(_READ).fetchall())


@dataclass(frozen=True, slots=True, repr=False)
class CalendarJournal:
    """Fresh authenticated connections only. No creation, updates, retries or repair."""

    identity: JournalIdentity
    connect_writer: Callable[[], _Connection]
    connect_reader: Callable[[], _Connection]

    @contextmanager
    def transaction(self, digest: str, *, write: bool) -> Iterator[_Snapshot]:
        """Hold the existing lease through one append, or reopen via a separate login."""
        connect = self.connect_writer if write else self.connect_reader
        try:
            with connect() as db:
                _check_connection(db, self.identity, write)
                with db.transaction():
                    rows = _read(db, self.identity, digest, write)

                    def append(entry: Entry) -> None:
                        if entry.position != len(rows) + 1 or db.execute(
                            _INSERT, tuple(entry)
                        ).fetchall() != [tuple(entry)]:
                            raise unavailable()

                    yield rows, append if write else None
        except (psycopg.Error, OSError, TypeError, ValueError, OverflowError):
            raise unavailable() from None
