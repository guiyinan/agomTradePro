"""Offline synthetic tests. No database connection is opened."""

import os
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID

from django.db import DatabaseError, transaction

from apps.data_center.application.personal_research_nav_execution import (
    NavActor,
    NavDatabaseBinding,
    NavDatabaseIdentity,
    NavExecutionAction,
    NavExecutionError,
    NavExecutionLease,
    NavExecutionRequest,
    NavPointer,
    NavPointerHead,
    NavPoolBinding,
    NavTransition,
    nav_database_binding_hash,
    nav_execution_lease_hash,
)
from apps.data_center.domain.market_time import cn_market_date_start_utc
from apps.data_center.infrastructure import personal_research_nav_postgres_probe as probe
from core.exceptions import DataValidationError
from tests.unit.data_center import test_personal_research_nav_execution as execution


class SyntheticCursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.pointer = "data_center_canonical_publication_pointer" in sql
        if self.pointer:
            self.connection.pointer_queries.append((sql, params))
            self.pointer_rows = list(self.connection.pointer_rows)
        self.connection.statements.append(sql)
        if self.connection.on_execute is not None:
            self.connection.on_execute(len(self.connection.statements))
        if self.connection.error:
            raise DatabaseError("synthetic denied catalog access")

    def fetchone(self):
        if self.pointer:
            return self.pointer_rows.pop(0) if self.pointer_rows else None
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
        self.pointer_queries = []
        self.pointer_rows = []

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


class PostgresExecutionTests(unittest.TestCase):
    def setUp(self):
        self.prepare(execution.fixture())

    def prepare(self, values):
        scope, group, binding, evidence, actor, lease, head, request, meter, now, verifier = values
        db, _, _, capture, row = fixture()
        lease = replace(lease, process_id=os.getpid(), transaction_id=row[6])
        self.evidence = replace(
            evidence,
            process_id=lease.process_id,
            transaction_id=lease.transaction_id,
            observed_at=now,
            lease_hash=nav_execution_lease_hash(lease),
        )
        role = binding.writer_role
        live = (*row[:3], role, role, *row[5:10], now, False, role)
        db.rows = [live] * 3
        self.db = db
        self.verifier = verifier
        verifier.clock_now = now
        verifier.read_connection_evidence = Mock(return_value=self.evidence)
        self.pool_scope = "pool-a"
        self.pointer_id = UUID(int=800)
        publication = head.current.publication
        activation = "recorded-activation" if publication else None
        self.pointer = probe.NavPostgresPointerBinding(
            self.pool_scope, self.pointer_id, activation, head, self.evidence.lease_hash
        )
        self.verifier.read_pointer_binding = Mock(return_value=self.pointer)
        self.db.pointer_rows = [
            (
                self.pointer_id,
                "fund.nav",
                self.pool_scope,
                publication.publication_id if publication else None,
                publication.publication_hash if publication else "",
                activation or "",
                300,
                "999",
            )
        ]
        self.inputs = {
            "scope": scope,
            "group": group,
            "binding": binding,
            "actor": actor,
            "lease": lease,
            "head": head,
            "request": request,
            "meter": meter,
            "capture_fence": capture,
            "verifier": verifier,
        }

    def preflight(self):
        with (
            patch.object(probe, "connections", {"default": self.db}),
            patch.object(transaction, "get_connection", return_value=self.db),
        ):
            return probe.validate_nav_postgres_execution(**self.inputs)

    def test_live_observation_reaches_authority_and_pure_preflight(self):
        decision = self.preflight()
        observed = self.verifier.read_connection_evidence.call_args.kwargs["observation"]
        self.assertIs(observed.wrapper_token, self.db)
        self.assertIs(observed.dbapi_token, self.db.connection)
        self.assertEqual(decision.checked_at, observed.observed_at)
        self.assertEqual(decision.transaction_id, observed.transaction_xid)
        self.assertEqual(self.verifier.events, ["lease", "connection", "clock", "clock", "clock"])
        self.assertTrue(all(sql.strip().startswith("SELECT") for sql in self.db.statements))
        self.assertFalse(self.db.needs_rollback)

    def test_missing_pointer_binding_never_falls_back_to_current(self):
        self.verifier.read_pointer_binding.return_value = None
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)
        self.assertEqual(self.db.pointer_queries, [])

    def test_missing_or_duplicate_canonical_row_is_not_initial_empty(self):
        for count in (0, 2):
            with self.subTest(count=count):
                self.prepare(execution.fixture())
                self.db.pointer_rows *= count
                with self.assertRaises(DataValidationError):
                    self.preflight()
                self.assertTrue(self.db.needs_rollback)

    def test_reads_only_independently_approved_pointer_on_the_observed_session(self):
        self.preflight()
        observed = self.verifier.read_connection_evidence.call_args.kwargs["observation"]
        self.verifier.read_pointer_binding.assert_called_once_with(
            scope=self.inputs["scope"],
            binding=self.inputs["binding"],
            lease=self.inputs["lease"],
            observation=observed,
            head=self.inputs["head"],
        )
        self.assertTrue(self.db.pointer_queries)
        for sql, params in self.db.pointer_queries:
            self.assertIn("public.data_center_canonical_publication_pointer", sql)
            self.assertIn("dataset_key = 'fund.nav'", sql)
            self.assertIn("publication_key = %s", sql)
            self.assertNotIn(self.pool_scope, sql)
            self.assertEqual(params, (self.pool_scope,))

    def test_incomplete_or_replayed_binding_is_denied_before_read(self):
        for changes in (
            {"publication_key": ""},
            {"publication_key": " other "},
            {"publication_key": "x" * 301},
            {"pointer_id": UUID(int=0)},
            {"activation_id": "unexpected"},
            {"lease_hash": "0" * 64},
            {"head": replace(self.inputs["head"], journal_hash="f" * 64)},
        ):
            with self.subTest(changes=changes):
                self.prepare(execution.fixture())
                self.verifier.read_pointer_binding.return_value = replace(self.pointer, **changes)
                with self.assertRaises(DataValidationError):
                    self.preflight()
                self.assertEqual(self.db.pointer_queries, [])
                self.assertTrue(self.db.needs_rollback)
        self.prepare(execution.fixture())
        del self.verifier.read_pointer_binding
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_inconsistent_empty_row_or_changed_transaction_stops_execution(self):
        for index, changed in (
            (0, UUID(int=801)),
            (1, "other.dataset"),
            (2, "other-pool"),
            (3, execution.identifier(77)),
            (4, "a" * 64),
            (5, "orphan"),
            (6, 303),
            (7, "1000"),
        ):
            with self.subTest(index=index):
                self.prepare(execution.fixture())
                row = self.db.pointer_rows[0]
                self.db.pointer_rows[0] = (*row[:index], changed, *row[index + 1 :])
                with self.assertRaises(DataValidationError):
                    self.preflight()
                self.assertTrue(self.db.needs_rollback)

    def after_rollback(self, *, restore):
        values = execution.fixture()
        scope, request = values[0], values[7]
        historical = execution.publication(scope, "f" * 64, 90, scope.nav_date - timedelta(days=1))
        previous = NavPointer(historical, execution.identifier(91))
        restored = None
        if restore:
            restored = execution.publication(
                scope, "b" * 64, 80, scope.nav_date - timedelta(days=2)
            )
        current = NavPointer(restored, execution.identifier(92))
        edge = NavTransition(NavExecutionAction.ROLLBACK, current.epoch, previous, current)
        head = NavPointerHead(current, edge, "d" * 64)
        self.prepare(execution.for_request(values, replace(request, expected=current), head))
        return current

    def test_empty_pointer_after_withdrawal_keeps_its_authenticated_epoch(self):
        current = self.after_rollback(restore=False)
        self.assertEqual(self.preflight().before, current)
        self.after_rollback(restore=False)
        self.verifier.read_pointer_binding.return_value = replace(
            self.pointer, head=NavPointerHead(NavPointer(None, None), None, "")
        )
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_restored_publication_needs_exact_activation_mapping_and_full_identity(self):
        current = self.after_rollback(restore=True)
        self.assertNotEqual(self.pointer.activation_id, current.epoch)
        self.assertEqual(self.preflight().before, current)
        for index, changed in ((3, execution.identifier(28)), (4, "c" * 64), (5, current.epoch)):
            with self.subTest(index=index):
                self.after_rollback(restore=True)
                row = self.db.pointer_rows[0]
                self.db.pointer_rows[0] = (*row[:index], changed, *row[index + 1 :])
                with self.assertRaises(DataValidationError):
                    self.preflight()
                self.assertTrue(self.db.needs_rollback)
        self.after_rollback(restore=True)
        self.verifier.read_pointer_binding.return_value = replace(self.pointer, activation_id=None)
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_pointer_access_error_and_physical_swap_abort_original_transaction(self):
        for scenario in ("denied", "swapped"):
            with self.subTest(scenario=scenario):
                self.prepare(execution.fixture())

                def interrupt(_, scenario=scenario):
                    if self.db.pointer_queries:
                        if scenario == "denied":
                            self.db.error = True
                        else:
                            self.db.connection = object()

                self.db.on_execute = interrupt
                with self.assertRaises(DataValidationError):
                    self.preflight()
                self.assertTrue(self.db.needs_rollback)

    def test_ordinary_database_stops_before_evidence_collection(self):
        self.db.rows[0] = ("12345", 43, "market", *self.db.rows[0][3:])
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.verifier.read_connection_evidence.assert_not_called()
        self.assertTrue(self.db.needs_rollback)

    def test_excluded_database_with_consistent_lease_and_session_is_rejected(self):
        binding = self.inputs["binding"]
        excluded = replace(binding.excluded[0], identity=binding.target)
        binding = replace(binding, excluded=(excluded, binding.excluded[1]))
        binding = replace(binding, binding_hash=nav_database_binding_hash(binding))
        lease = replace(self.inputs["lease"], database_binding_hash=binding.binding_hash)
        self.inputs.update(binding=binding, lease=lease)
        self.verifier.read_connection_evidence.return_value = replace(
            self.evidence, lease_hash=nav_execution_lease_hash(lease)
        )
        with self.assertRaisesRegex(NavExecutionError, "excluded physical"):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_missing_authority_rejects_before_catalog_access(self):
        self.inputs["verifier"] = None
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertEqual(self.db.statements, [])
        self.assertTrue(self.db.needs_rollback)

    def test_wrapper_replacement_marks_original_transaction_for_rollback(self):
        other = SyntheticConnection([])

        def swap(*args):
            probe.connections["default"] = other
            return True

        self.verifier.verify_meter = swap
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)
        self.assertFalse(other.needs_rollback)

    def test_account_fence_loss_after_verification_stops_before_return(self):
        capture = self.inputs["capture_fence"]

        def lose_fence(**kwargs):
            if "clock" in self.verifier.events:
                raise RuntimeError("lost account fence")
            return capture(**kwargs)

        self.inputs["capture_fence"] = lose_fence
        with self.assertRaisesRegex(RuntimeError, "lost account fence"):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_matching_session_cannot_replace_independent_binding(self):
        self.verifier.denied.add("database")
        with self.assertRaises(NavExecutionError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_matching_session_cannot_replace_object_permissions(self):
        role = replace(self.evidence.role, direct_write=True)
        self.verifier.read_connection_evidence.return_value = replace(self.evidence, role=role)
        with self.assertRaisesRegex(NavExecutionError, "controlled writer"):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_missing_evidence_stops_after_probe(self):
        self.verifier.read_connection_evidence.return_value = None
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_earlier_evidence_inside_lease_cannot_be_replayed(self):
        self.verifier.read_connection_evidence.return_value = replace(
            self.evidence, observed_at=self.evidence.observed_at - timedelta(microseconds=1)
        )
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_dbapi_swap_during_final_verification_stops_before_return(self):
        def swap(*args):
            self.db.connection = object()
            return True

        self.verifier.verify_meter = swap
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def set_final_time(self, stamp):
        row = self.db.rows[2]
        self.db.rows[2] = (*row[:10], stamp, *row[11:])

    def near_midnight(self, *, rollback=False):
        values = execution.fixture()
        midnight = cn_market_date_start_utc(values[0].nav_date + timedelta(days=1))
        if rollback:
            activation = values[7]
            current = NavPointer(activation.target, activation.operation_id)
            edge = NavTransition(
                activation.action, activation.operation_id, activation.expected, current
            )
            request = NavExecutionRequest(
                NavExecutionAction.ROLLBACK, execution.identifier(102), current, None
            )
            values = execution.for_request(values, request, NavPointerHead(current, edge, "d" * 64))
        self.prepare(execution.at_time(values, midnight - timedelta(seconds=1)))
        self.verifier.clock_now = None
        return midnight

    def test_activation_cannot_cross_shanghai_midnight(self):
        self.set_final_time(self.near_midnight())
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_activation_after_request_window_before_midnight(self):
        midnight = self.near_midnight()
        self.set_final_time(midnight - timedelta(microseconds=1))
        self.preflight()
        self.assertFalse(self.db.needs_rollback)

    def test_rollback_may_cross_shanghai_midnight_without_refund(self):
        self.set_final_time(self.near_midnight(rollback=True))
        decision = self.preflight()
        self.assertEqual(decision.charged_nav_count, 0)
        self.assertIsNone(decision.after.publication)
        self.assertFalse(self.db.needs_rollback)

    def test_clock_rejects_final_observation_inside_lease(self):
        start = self.evidence.observed_at
        end = start + timedelta(microseconds=1)
        self.set_final_time(end)
        check = Mock(wraps=self.verifier.verify_clock)
        self.verifier.verify_clock = check
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertEqual([call.args[-1] for call in check.call_args_list], [start, start, end])
        self.assertTrue(self.db.needs_rollback)

    def test_dbapi_swap_during_final_clock_is_rejected(self):
        end = self.evidence.observed_at + timedelta(microseconds=1)
        self.set_final_time(end)

        def clock(scope, connection, lease, now):
            if now == end:
                self.db.connection = object()
            return True

        self.verifier.verify_clock = clock
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)

    def test_expiry_during_verification_stops_before_return(self):
        self.set_final_time(self.inputs["lease"].valid_until)
        with self.assertRaises(DataValidationError):
            self.preflight()
        self.assertTrue(self.db.needs_rollback)


if __name__ == "__main__":
    unittest.main()
