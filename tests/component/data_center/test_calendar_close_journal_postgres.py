"""Exercise the actual journal login checks in a rolled-back, private DATA-02 fixture."""

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from apps.data_center.infrastructure.calendar_close_journal import JournalIdentity, _read
from core.exceptions import DataFetchError
from tests.component.data_center.test_data02_postgres_closure import _credentials

_DDL = Path(__file__).resolve().parents[3] / "docs/deployment/calendar-close-journal.sql"
_APPROVAL = "a" * 64


@pytest.mark.parametrize(
    "extra",
    [
        "",
        "GRANT CONNECT ON DATABASE data02_closure_test TO {} WITH GRANT OPTION",
        "GRANT CREATE ON DATABASE data02_closure_test TO {}",
        "GRANT TEMPORARY ON DATABASE data02_closure_test TO {}",
        "GRANT USAGE ON SCHEMA calendar_control TO {} WITH GRANT OPTION",
        "GRANT CREATE ON SCHEMA calendar_control TO {}",
        "GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO {} WITH GRANT OPTION",
        "GRANT SELECT ON calendar_control.lease TO {} WITH GRANT OPTION",
        "GRANT SELECT(payload) ON calendar_control.history TO {} WITH GRANT OPTION",
        "GRANT UPDATE(guard) ON calendar_control.lease TO {} WITH GRANT OPTION",
        "GRANT INSERT ON calendar_control.history TO {} WITH GRANT OPTION",
        "GRANT INSERT(intent) ON calendar_control.history TO {} WITH GRANT OPTION",
        "GRANT INSERT(approval) ON calendar_control.lease TO {}",
        "GRANT CONNECT ON DATABASE data02_closure_test TO PUBLIC",
        "GRANT USAGE ON SCHEMA calendar_control TO PUBLIC",
        "GRANT SELECT ON calendar_control.history TO PUBLIC",
        "GRANT UPDATE(guard) ON calendar_control.lease TO PUBLIC",
    ],
)
def test_calendar_journal_rejects_delegation_and_shared_access(extra):
    """Use a transaction-local role. Neither the role nor its object grants can commit."""
    params = _credentials()
    assert params["host"] == "127.0.0.1"
    name = "journal_test_" + uuid4().hex
    role = sql.Identifier(name)
    with (
        psycopg.connect(
            **params,
            autocommit=True,
            hostaddr="127.0.0.1",
            connect_timeout=5,
            sslmode="disable",
            gssencmode="disable",
        ) as db,
        db.transaction(force_rollback=True),
    ):
        db.execute("SET LOCAL lock_timeout = '2s'")
        db.execute("SET LOCAL statement_timeout = '5s'")
        system, oid, empty = db.execute("""SELECT s.system_identifier::text, d.oid::bigint,
                      NOT EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)
                      AND to_regnamespace('calendar_control') IS NULL
                      AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE datid=d.oid
                                      AND pid<>pg_backend_pid() AND backend_type='client backend')
                 FROM pg_database d CROSS JOIN pg_control_system() s
                WHERE d.datname=current_database() AND d.datname='data02_closure_test'
                  AND inet_server_addr()='127.0.0.1'::inet""").fetchone()
        assert empty
        db.execute(_DDL.read_text("utf-8"))
        db.execute("INSERT INTO calendar_control.lease (approval) VALUES (%s)", (_APPROVAL,))
        db.execute("REVOKE ALL ON DATABASE data02_closure_test FROM PUBLIC")
        db.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(role))
        for statement in (
            "GRANT CONNECT ON DATABASE data02_closure_test TO {}",
            "GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO {}",
            "GRANT USAGE ON SCHEMA calendar_control TO {}",
            "GRANT SELECT ON ALL TABLES IN SCHEMA calendar_control TO {}",
            "GRANT INSERT ON calendar_control.history TO {}",
            "GRANT UPDATE(guard) ON calendar_control.lease TO {}",
            extra,
        ):
            if statement:
                db.execute(sql.SQL(statement).format(role))
        db.execute(sql.SQL("SET LOCAL SESSION AUTHORIZATION {}").format(role))
        identity = JournalIdentity(system, "data02_closure_test", oid, name, "distinct_reader")
        if extra:
            with pytest.raises(DataFetchError, match="Calendar journal unverified"):
                _read(db, identity, _APPROVAL, True)
        else:
            assert _read(db, identity, _APPROVAL, True) == ()
