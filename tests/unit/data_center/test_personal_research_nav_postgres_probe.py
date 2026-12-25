"""Offline synthetic tests. No database connection is opened."""

import os
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.db import DatabaseError, transaction

from apps.data_center.application.personal_research_nav_execution import (
    NavActor,
    NavDatabaseBinding,
    NavDatabaseIdentity,
    NavExecutionAction,
    NavExecutionLease,
    NavPoolBinding,
    nav_database_binding_hash,
)
from apps.data_center.infrastructure import personal_research_nav_postgres_probe as probe
from core.exceptions import DataValidationError


class SyntheticCursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql):
        self.connection.statements.append(sql)
        if self.connection.on_execute is not None:
            self.connection.on_execute(len(self.connection.statements))
        if self.connection.error:
            raise DatabaseError("synthetic denied catalog access")

    def fetchone(self):
        return self.connection.rows.pop(0)


class SyntheticConnection:
    alias = "default"
    vendor = "postgresql"
    in_atomic_block = True
    atomic_blocks = (object(),)
    needs_rollback = False
    closed_in_transaction = False
    connection = object()

    def __init__(self, rows):
        self.rows = list(rows)
        self.atomic_blocks = [object()]
        self.commit_on_exit = True
        self.savepoint_ids = []
        self.autocommit = False
        self.connection = object()
        self.statements = []
        self.error = False
        self.on_execute = None
        self.events = []

    def get_autocommit(self):
        return self.autocommit

    def set_autocommit(self, state, **kwargs):
        self.autocommit = state

    def savepoint(self):
        return "synthetic-sid"

    def savepoint_commit(self, sid):
        self.events.append("savepoint_commit")

    def savepoint_rollback(self, sid):
        self.events.append("savepoint_rollback")

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")

    def set_rollback(self, flag):
        self.needs_rollback = flag

    def cursor(self):
        return SyntheticCursor(self)


def fixture():
    now = datetime(2026, 12, 25, 8, 0, 2, tzinfo=UTC)
    row = (
        "12345",
        42,
        "research",
        "nav_writer",
        "nav_writer",
        300,
        "999",
        "read committed",
        "off",
        False,
        now,
        False,
        "nav_writer",
    )
    connection = SyntheticConnection((row, row))
    binding = NavDatabaseBinding(
        "binding",
        "",
        NavDatabaseIdentity("instance", "12345", 42, "research"),
        (),
        "nav_writer",
        "runtime",
        1,
        NavPoolBinding("pool", "approval", "a", "b", ()),
    )
    binding = replace(binding, binding_hash=nav_database_binding_hash(binding))
    lease = NavExecutionLease(
        "lease",
        "approval",
        "a",
        "b",
        binding.binding_hash,
        "nav_writer",
        NavActor("tenant", "owner", "operator"),
        NavExecutionAction.ACTIVATE,
        "operation",
        "request",
        os.getpid(),
        "runtime",
        "connection",
        "999",
        7,
        "graph",
        now - timedelta(seconds=2),
        now + timedelta(seconds=5),
        now - timedelta(seconds=1),
    )

    def capture(*, using, connection, generation):
        return SimpleNamespace(
            using=using,
            wrapper_token=connection,
            dbapi_token=connection.connection,
            backend_pid=300,
            transaction_xid="999",
            generation=generation,
        )

    return connection, binding, lease, capture, row


class ProbeTests(unittest.TestCase):
    def run_probe(self, connection, binding, lease, capture):
        with (
            patch.object(probe, "connections", {"default": connection}),
            patch.object(probe.transaction, "set_rollback") as rollback,
        ):
            try:
                result = probe.read_nav_postgres_observation(
                    binding=binding, lease=lease, capture_fence=capture
                )
            finally:
                self.rollback = rollback
            return result

    def test_live_metadata_and_fence_are_observed_twice(self):
        connection, binding, lease, capture, _ = fixture()
        fence_positions = []

        def observed_capture(**kwargs):
            fence_positions.append(len(connection.statements))
            return capture(**kwargs)

        result = self.run_probe(connection, binding, lease, observed_capture)
        self.assertEqual(fence_positions, [0, 2])
        self.assertEqual(
            (result.system_identifier, result.database_oid, result.role),
            ("12345", 42, "nav_writer"),
        )
        self.assertIs(result.wrapper_token, connection)
        self.assertIs(result.dbapi_token, connection.connection)
        self.assertEqual(len(connection.statements), 2)
        for sql in connection.statements:
            for text in (
                "pg_control_system",
                "pg_current_xact_id_if_assigned",
                "pg_has_role",
                "clock_timestamp",
                "pg_stat_activity",
            ):
                self.assertIn(text, sql)
        self.rollback.assert_not_called()

    def test_wrong_identity_role_mode_or_privilege_is_rejected(self):
        for index, value in (
            (0, "12346"),
            (1, 43),
            (2, "ordinary"),
            (3, "ordinary"),
            (4, "ordinary"),
            (5, 301),
            (6, "1000"),
            (7, "repeatable read"),
            (8, "on"),
            (9, True),
            (11, True),
            (12, "original_login"),
            (12, None),
            (6, None),
            (10, datetime(2026, 12, 25)),
        ):
            connection, binding, lease, capture, row = fixture()
            changed = list(row)
            changed[index] = value
            connection.rows = [tuple(changed), row]
            with self.subTest(index=index, value=value), self.assertRaises(DataValidationError):
                self.run_probe(connection, binding, lease, capture)
            self.rollback.assert_called_once_with(True, using="default")

    def test_role_or_clock_drift_and_expiry_during_probe_is_rejected(self):
        for index, value in (
            (3, "other"),
            (5, 301),
            (6, "1000"),
            (10, datetime(2026, 12, 25, 8, 0, 1, tzinfo=UTC)),
            (10, datetime(2026, 12, 25, 8, 0, 7, tzinfo=UTC)),
            (11, True),
            (12, "other"),
        ):
            connection, binding, lease, capture, row = fixture()
            changed = list(row)
            changed[index] = value
            connection.rows = [row, tuple(changed)]
            with self.subTest(index=index, value=value), self.assertRaises(DataValidationError):
                self.run_probe(connection, binding, lease, capture)
            self.rollback.assert_called_once_with(True, using="default")

    def test_wrong_fence_or_changed_dbapi_is_rejected(self):
        for field, value in (
            ("wrapper_token", object()),
            ("dbapi_token", object()),
            ("backend_pid", 301),
            ("transaction_xid", "1000"),
            ("generation", 8),
            ("using", "other"),
        ):
            connection, binding, lease, capture, _ = fixture()

            def changed(*, capture=capture, field=field, value=value, **kwargs):
                identity = capture(**kwargs)
                setattr(identity, field, value)
                return identity

            with self.subTest(field=field), self.assertRaises(DataValidationError):
                self.run_probe(connection, binding, lease, changed)
            self.rollback.assert_called_once_with(True, using="default")

    def test_connection_replacement_after_first_fence_is_rejected(self):
        connection, binding, lease, capture, _ = fixture()
        calls = 0

        def changed(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                connection.connection = object()
            return capture(**kwargs)

        with self.assertRaises(DataValidationError):
            self.run_probe(connection, binding, lease, changed)
        self.rollback.assert_called_once_with(True, using="default")

    def test_requires_outer_live_postgresql_transaction(self):
        for field, value in (
            ("alias", "other"),
            ("vendor", "sqlite"),
            ("in_atomic_block", False),
            ("atomic_blocks", [object(), object()]),
            ("connection", None),
            ("needs_rollback", True),
            ("closed_in_transaction", True),
        ):
            connection, binding, lease, capture, _ = fixture()
            setattr(connection, field, value)
            with self.subTest(field=field), self.assertRaises(DataValidationError):
                self.run_probe(connection, binding, lease, capture)

    def test_real_django_atomic_requires_commit_ownership(self):
        for autocommit, savepoint in ((True, True), (False, True), (False, False)):
            connection, binding, lease, capture, _ = fixture()
            connection.in_atomic_block = False
            connection.atomic_blocks = []
            connection.savepoint_ids = []
            connection.autocommit = autocommit
            with (
                self.subTest(autocommit=autocommit, savepoint=savepoint),
                patch.object(transaction, "get_connection", return_value=connection),
                patch.object(probe, "connections", {"default": connection}),
            ):
                if autocommit:
                    with transaction.atomic(using="default", savepoint=savepoint):
                        self.assertIs(connection.commit_on_exit, True)
                        self.assertEqual(connection.savepoint_ids, [])
                        probe.read_nav_postgres_observation(
                            binding=binding, lease=lease, capture_fence=capture
                        )
                    self.assertEqual(connection.events, ["commit"])
                else:
                    with self.assertRaises(DataValidationError):
                        with transaction.atomic(using="default", savepoint=savepoint):
                            self.assertIs(connection.commit_on_exit, False)
                            self.assertEqual(
                                connection.savepoint_ids, ["synthetic-sid" if savepoint else None]
                            )
                            probe.read_nav_postgres_observation(
                                binding=binding, lease=lease, capture_fence=capture
                            )
                    self.assertEqual(connection.statements, [])
                    self.assertNotIn("commit", connection.events)
                    self.assertNotIn("rollback", connection.events)
                    if savepoint:
                        self.assertEqual(
                            connection.events, ["savepoint_rollback", "savepoint_commit"]
                        )
                    else:
                        self.assertTrue(connection.needs_rollback)

    def test_commit_ownership_and_savepoint_drift_are_rechecked(self):
        for field, value in (
            ("commit_on_exit", False),
            ("savepoint_ids", ["sid"]),
            ("savepoint_ids", [None]),
        ):
            for checkpoint in ("first_fence", "second_fence", "first_query", "second_query"):
                connection, binding, lease, capture, _ = fixture()
                calls = 0

                def changing_capture(
                    *,
                    connection=connection,
                    capture=capture,
                    field=field,
                    value=value,
                    checkpoint=checkpoint,
                    **kwargs,
                ):
                    nonlocal calls
                    calls += 1
                    if (checkpoint == "first_fence" and calls == 1) or (
                        checkpoint == "second_fence" and calls == 2
                    ):
                        setattr(connection, field, value)
                    return capture(connection=connection, **kwargs)

                def changing_query(
                    count, *, connection=connection, field=field, value=value, checkpoint=checkpoint
                ):
                    if (checkpoint == "first_query" and count == 1) or (
                        checkpoint == "second_query" and count == 2
                    ):
                        setattr(connection, field, value)

                connection.on_execute = changing_query
                with (
                    self.subTest(field=field, value=value, checkpoint=checkpoint),
                    self.assertRaises(DataValidationError),
                ):
                    self.run_probe(connection, binding, lease, changing_capture)
                self.rollback.assert_called_once_with(True, using="default")

    def test_denied_catalog_access_fails_closed(self):
        connection, binding, lease, capture, _ = fixture()
        connection.error = True
        with self.assertRaises(DataValidationError):
            self.run_probe(connection, binding, lease, capture)
        self.rollback.assert_called_once_with(True, using="default")

    def test_lost_fence_after_queries_marks_rollback(self):
        connection, binding, lease, capture, _ = fixture()
        calls = 0

        def lost_fence(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("synthetic fence loss")
            return capture(**kwargs)

        with self.assertRaises(RuntimeError):
            self.run_probe(connection, binding, lease, lost_fence)
        self.rollback.assert_called_once_with(True, using="default")

    def test_wrong_lease_process_role_transaction_or_binding_is_rejected(self):
        for change in (
            {"process_id": -1},
            {"role": "ordinary"},
            {"transaction_id": "1000"},
            {"database_binding_hash": "wrong"},
            {"runtime_id": "wrong"},
        ):
            connection, binding, lease, capture, _ = fixture()
            with self.subTest(change=change), self.assertRaises(DataValidationError):
                self.run_probe(connection, binding, replace(lease, **change), capture)


if __name__ == "__main__":
    unittest.main()
