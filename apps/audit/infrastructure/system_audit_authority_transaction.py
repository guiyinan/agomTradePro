"""Commit ownership for the two System Audit authority management commands."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import transaction
from psycopg import Connection
from psycopg import Error as PsycopgError
from psycopg.pq import TransactionStatus


@contextmanager
def authority_activation_transaction() -> Iterator[None]:
    """Reject borrowed transactions and rollback-only exits before reporting success."""
    connection = transaction.get_connection(using="default")
    if connection.in_atomic_block or not connection.get_autocommit():
        raise ValueError("authority activation requires its own transaction")
    driver = connection.connection
    if connection.vendor == "postgresql":
        try:
            if (
                not isinstance(driver, Connection)
                or not driver.autocommit
                or driver.read_only is True
                or driver.info.transaction_status is not TransactionStatus.IDLE
            ):
                raise ValueError("authority activation requires an idle writer")
        except PsycopgError as exc:
            raise ValueError("authority connection unavailable") from exc

    with transaction.atomic(using="default", durable=True):
        yield
        if (
            connection.connection is not driver
            or connection.closed_in_transaction
            or transaction.get_rollback(using="default")
        ):
            raise ValueError("authority activation cannot commit")
        if connection.vendor == "postgresql":
            try:
                if (
                    not isinstance(driver, Connection)
                    or driver.autocommit
                    or driver.info.transaction_status is not TransactionStatus.INTRANS
                ):
                    raise ValueError("authority activation transaction is unavailable")
            except PsycopgError as exc:
                raise ValueError("authority connection unavailable") from exc
