"""No database. Simulate denied direct locks at the real formal read boundary."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from django.db import DatabaseError

from apps.data_center.infrastructure import (
    formal_exchange_calendar_publication_history_reader as history,
)
from apps.data_center.infrastructure import formal_exchange_calendar_publication_reader as current
from apps.data_center.infrastructure import formal_exchange_calendar_publication_support as formal
from core.exceptions import DataFetchError

BOOK = "a" * 64
NOW = datetime(2026, 12, 31, 11, tzinfo=UTC)


class Cursor:
    def __init__(self):
        self.steps = []
        self.confirmed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, sql, params=None):
        self.steps.append((sql, params))
        if "LOCK TABLE" in sql or "FOR UPDATE" in sql:
            raise DatabaseError("restricted login cannot request direct mutation locks")
        if "transaction_isolation" in sql:
            self.row = ("read committed",)
        elif "current_setting('lock_timeout')" in sql:
            self.row = ("750ms",)
        elif "research_financial.lock_calendar()" in sql:
            self.row = (BOOK, "book_login", "book_login")
        elif "pg_catalog.pg_locks" in sql:
            self.row = (self.confirmed,)

    def fetchone(self):
        return self.row


def _read(monkeypatch, cursor, past):
    db = SimpleNamespace(
        alias="default",
        vendor="postgresql",
        cursor=lambda: cursor,
        in_atomic_block=True,
        get_autocommit=lambda: False,
        atomic_blocks=[object()],
        ops=SimpleNamespace(quote_name=lambda x: x),
    )
    monkeypatch.setattr(formal, "connections", {"default": db})
    port = SimpleNamespace(database_alias="default")
    if past:
        reader = history.DjangoFormalExchangeCalendarPublicationHistoryReader(
            using="default", audit_port=port, historical_audit_port=port, clock=lambda: NOW
        )
        # Stop at the first exact historical evidence lookup, without supplying any rows.
        monkeypatch.setattr(
            history,
            "calendar_catalog_history_guard_applied_at",
            lambda *args, **kwargs: pytest.fail("reached history evidence"),
        )
        reader.read_publication_as_of(
            history.ReadExchangeCalendarPublicationAsOfQuery(
                "d05d2115-5bc3-40d9-8c40-fef6703f4821",
                "b" * 64,
                history.CALENDAR_DATASET_KEY,
                "SSE",
                NOW,
            )
        )
    else:
        reader = current._FormalExchangeCalendarPublicationReader()
        reader._using = "default"
        reader._audit_port = port
        monkeypatch.setattr(reader, "_read_pointer", lambda *args: None)
        monkeypatch.setattr(reader, "_has_scope_publications", lambda *args: False)
        return reader.read_current(
            current.ReadCurrentExchangeCalendarPublicationQuery(
                history.CALENDAR_DATASET_KEY, "SZSE", NOW
            )
        )


@pytest.mark.parametrize("past", [False, True])
def test_direct_calendar_lock_is_impossible_for_restricted_role(monkeypatch, past):
    cursor = Cursor()
    with pytest.raises(DataFetchError) as error:
        _read(monkeypatch, cursor, past)
    assert error.value.code == "CALENDAR_FORMAL_STORAGE_UNAVAILABLE"
    assert "LOCK TABLE data_center_dataset_contract IN SHARE MODE" in cursor.steps[-1][0]


@pytest.mark.parametrize("past", [False, True])
def test_q3_rechecks_database_fence_and_still_takes_exchange_lock(monkeypatch, past):
    from apps.data_center.infrastructure.research_financial_calendar import research_calendar

    cursor = Cursor()
    with research_calendar(BOOK, "book_login"):
        if past:
            with pytest.raises(pytest.fail.Exception, match="reached history evidence"):
                _read(monkeypatch, cursor, True)
        else:
            assert _read(monkeypatch, cursor, False) is None
        assert any(args == ["750ms"] for _, args in cursor.steps)
        assert sum("research_financial.lock_calendar()" in sql for sql, _ in cursor.steps) == 1
        assert sum("pg_catalog.pg_locks" in sql for sql, _ in cursor.steps) == 1
        assert "pg_advisory_xact_lock" in cursor.steps[-1][0]
        cursor.confirmed = False
        with pytest.raises(DataFetchError, match="calendar locks"):
            _read(monkeypatch, cursor, past)
        assert "pg_catalog.pg_locks" in cursor.steps[-1][0]
    with pytest.raises(DataFetchError, match="catalog fence"):
        _read(monkeypatch, cursor, False)


@pytest.mark.parametrize("book,role", [("b" * 64, "book_login"), (BOOK, "unbound")])
def test_q3_refuses_wrong_book_or_login_before_pointer(monkeypatch, book, role):
    from apps.data_center.infrastructure.research_financial_calendar import research_calendar

    cursor = Cursor()
    with research_calendar(book, role), pytest.raises(DataFetchError, match="calendar locks"):
        _read(monkeypatch, cursor, False)
    assert not any("pg_advisory_xact_lock" in sql for sql, _ in cursor.steps)


def test_original_locks_stay_on_writes_and_ordinary_queries():
    from apps.data_center.infrastructure.research_financial_calendar import (
        calendar_rows,
        research_calendar,
    )

    cursor = Cursor()
    db = SimpleNamespace(
        vendor="postgresql", cursor=lambda: cursor, ops=SimpleNamespace(quote_name=lambda x: x)
    )
    reader = current._FormalExchangeCalendarPublicationReader()
    reader._using = "default"
    with (
        research_calendar(BOOK, "book_login"),
        pytest.raises(DataFetchError, match="catalog fence"),
    ):
        reader._acquire_catalog_fence(db)
    assert "LOCK TABLE data_center_dataset_contract IN SHARE MODE" in cursor.steps[-1][0]
    assert not any("lock_calendar()" in sql for sql, _ in cursor.steps)
    for model in formal._PUBLICATION_MODELS:
        if model not in formal._CATALOG_MODELS:
            assert calendar_rows(model, "default", False).query.select_for_update
            assert not calendar_rows(model, "default", True).query.select_for_update


def test_q3_lock_proof_matches_exact_orm_tables_and_no_implicit_role_grant(monkeypatch):
    from pathlib import Path

    from apps.data_center.infrastructure.research_financial_calendar import research_calendar

    cursor = Cursor()
    with research_calendar(BOOK, "book_login"):
        _read(monkeypatch, cursor, False)
    (tables,) = [args for sql, args in cursor.steps if "pg_catalog.pg_locks" in sql]
    catalog, data = tables
    assert len(catalog) == 2 and len(data) == 6
    sql = (
        Path(__file__).resolve().parents[3]
        / "docs/deployment/data02-research-financial-import-postgres.sql"
    ).read_text(encoding="utf-8")
    helper = sql.split("CREATE FUNCTION research_financial.lock_calendar()", 1)[1].split(
        "CREATE FUNCTION research_financial.lock_import()", 1
    )[0]
    assert "SECURITY DEFINER SET search_path=pg_catalog,pg_temp" in helper
    assert "session_user IN (b.writer,b.reader,b.publisher)" in helper
    assert "REVOKE ALL ON FUNCTION research_financial.lock_calendar() FROM PUBLIC" in helper
    assert "GRANT " not in helper
    share, exclusive = helper.split("IN SHARE MODE;")
    for table in catalog:
        assert "public." + table in share
    for table in data:
        assert "public." + table in exclusive.split("IN EXCLUSIVE MODE;")[0]
