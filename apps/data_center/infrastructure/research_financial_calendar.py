"""Transaction-local calendar locks for the dedicated Q3 evidence path only."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TypeVar

from django.db import connections
from django.db.backends.utils import CursorWrapper
from django.db.models import Model, QuerySet

from core.exceptions import DataFetchError, DataValidationError

_EXPECTED: ContextVar[tuple[str, str] | None] = ContextVar("q3_calendar", default=None)
_Row = TypeVar("_Row", bound=Model)


@contextmanager
def research_calendar(book: str, login: str) -> Iterator[None]:
    """Route only the active Q3 call. Never cache a lock across transactions."""
    token = _EXPECTED.set((book, login))
    try:
        yield
    finally:
        _EXPECTED.reset(token)


def lock_research_calendar(
    cursor: CursorWrapper, using: str, catalog: list[str], models: tuple[type[Model], ...]
) -> bool:
    """Require real granted relation locks before substituting for FOR UPDATE."""
    expected = _EXPECTED.get()
    if expected is None:
        return False
    book, login = expected
    rows = [m._meta.db_table for m in models if m._meta.db_table not in catalog]
    if using == "default":
        cursor.execute("SET LOCAL search_path = pg_catalog, public, pg_temp")
        cursor.execute("SELECT research_financial.lock_calendar(), current_user, session_user")
        if cursor.fetchone() == (book, login, login):
            cursor.execute(
                """
                SELECT count(*)=8 AND count(DISTINCT c.oid)=8 AND bool_and(
                    c.relkind='r' AND NOT c.relrowsecurity AND NOT c.relhassubclass
                    AND to_regclass(t.rel)::oid=c.oid
                    AND EXISTS (
                        SELECT FROM pg_catalog.pg_locks l
                        WHERE l.pid=pg_backend_pid() AND l.granted AND l.locktype='relation'
                        AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
                        AND l.relation=c.oid AND l.mode=t.mode))
                FROM (SELECT unnest(%s::text[]) AS rel,'ShareLock' AS mode
                      UNION ALL SELECT unnest(%s::text[]),'ExclusiveLock') t
                JOIN pg_catalog.pg_class c ON c.oid=to_regclass('public.'||t.rel)
                """,
                [catalog, rows],
            )
            result = cursor.fetchone()
            if result is not None and len(result) == 1 and result[0] is True:
                return True
    raise DataFetchError(
        "Unconfirmed Q3 calendar locks", code="CALENDAR_FORMAL_STORAGE_UNAVAILABLE"
    )


def calendar_rows(model: type[_Row], using: str, fenced: bool) -> QuerySet[_Row]:
    """Keep ordinary row locks unless the caller verified the stronger table locks."""
    rows = model._default_manager.using(using)
    return rows if fenced else rows.select_for_update()


def lock_research_source(cursor: CursorWrapper, using: str, table: str, *, statutory: bool) -> bool:
    """Confirm the approved session and its actual lock on the exact source relation."""
    expected = _EXPECTED.get()
    if expected is None:
        return False
    book, login = expected
    if using == "default":
        cursor.execute(
            "SELECT research_financial.lock_source(%s), current_user, session_user", [table]
        )
        if cursor.fetchone() == (book, login, login):
            cursor.execute(
                """
                SELECT EXISTS (
                    SELECT FROM pg_catalog.pg_class c JOIN pg_catalog.pg_locks l ON l.relation=c.oid
                    WHERE c.oid=pg_catalog.to_regclass('public.' || %s)
                      AND c.oid=pg_catalog.to_regclass(%s)
                      AND c.relkind='r' AND NOT c.relrowsecurity AND NOT c.relhassubclass
                      AND l.pid=pg_backend_pid() AND l.granted AND l.locktype='relation'
                      AND l.database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())
                      AND l.mode=%s)
                """,
                [table, table, "ShareLock" if statutory else "ExclusiveLock"],
            )
            row = cursor.fetchone()
            if row is not None and len(row) == 1 and row[0] is True:
                return True
    raise DataValidationError(
        "Unconfirmed Q3 source lock", code="FINANCIAL_RESEARCH_SOURCE_LOCK_INVALID"
    )


def research_source_rows(rows: QuerySet[_Row], *, self_only: bool = False) -> QuerySet[_Row]:
    """Retain direct row locking outside the fenced Q3 source verification."""
    if _EXPECTED.get() is None:
        return rows.select_for_update(of=("self",)) if self_only else rows.select_for_update()
    if rows.db != "default" or not connections["default"].in_atomic_block:
        raise DataValidationError("Q3 source verification requires the bound transaction.")
    with connections["default"].cursor() as cursor:
        lock_research_source(cursor, rows.db, rows.model._meta.db_table, statutory=False)
    return rows
