"""Read-only query assertions shared by Alpha cache contracts."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection


@contextmanager
def select_only(*, expected_count: int | None = None) -> Iterator[None]:
    """Check the SQL Django sends before PostgreSQL wraps SELECT in DECLARE CURSOR."""
    statements = []

    def capture(execute, sql, params, many, context):
        statements.append(sql)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(capture):
        yield
    assert statements
    if expected_count is not None:
        assert len(statements) == expected_count
    assert all(sql.lstrip().upper().startswith("SELECT ") for sql in statements)
