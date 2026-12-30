"""Memory-only negative controls. No access to a database, signer or exchange."""

import operator
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
    parse_provider_response_json,
)
from apps.data_center.listing_egress_readback_composition import (
    ListingAuditReader,
    ListingAuditTarget,
)
from scripts.review_personal_listing_audit import (
    ListingDebit,
    ListingScope,
    verify_listing_checkpoint,
)
from tests.unit import test_review_personal_listing_transport as fixtures


class Cursor:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.rows = [row]
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def execute(self, sql: str, params: tuple[object, ...]) -> None:
        self.calls.append((sql, params))

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class ListingAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._prepare_round(date(2026, 12, 25))

    def _prepare_round(self, day: date) -> None:
        suite = fixtures.ListingTests()
        suite._prepare_round(day)
        self.mock = suite
        self.order = tuple(str(item[0]["id"]) for item in suite.items)
        self.target = ListingAuditTarget(
            "isolated-node", "123456789", "isolated_db", "listing_reader", 123, 44
        )
        self.source_map = {
            code + "." + venue.upper(): (11, "test.listing") for code, venue in suite.pool.items()
        }
        self.scope = ListingScope(
            "mock",
            suite.day,
            suite.end.astimezone(UTC),
            "a" * 64,
            "b" * 64,
            self.source_map,
            "unknown",
            self.target,
            self.order,
            0,
            1,
        )
        self.uid = UUID("00000000-0000-4000-8000-000000000001")
        a, b, raw = suite.items[0]
        self.key = str(a["id"])
        self.ref = "71"
        a.update(
            ordinal=1, approval_sha256="a" * 64, binding_sha256="b" * 64, physical_id=str(self.uid)
        )
        b.update(physical_id=str(self.uid), audit_ref=self.ref)
        self.capture = (a, b, raw)
        self.original = dict(a)
        self.record = dict(
            b,
            provider_id=11,
            dataset_key="test.listing",
            deployment_region="unknown",
            rule_id=None,
            egress_id=None,
            method="POST",
            payload=a["payload"],
            outcome="success",
            error_code="",
            approval_sha256="a" * 64,
            binding_sha256="b" * 64,
        )
        self.finished = datetime(day.year, day.month, day.day, 7, 2, tzinfo=UTC)
        self.response = ProviderResponseCapture(
            raw,
            parse_provider_response_json(raw),
            str(b["sha256"]),
            len(raw),
            self.finished,
            200,
            "application/json",
            ProviderResponseTransport.EGRESS,
        )
        self.debits: tuple[ListingDebit, ...] = (
            ListingDebit("mock", self.key, self.uid, None, "pending"),
        )
        self.row = (
            123,
            55,
            "on",
            71,
            self.uid,
            11,
            "test.listing",
            "www.szse.cn",
            "unknown",
            None,
            None,
            1,
            "success",
            "",
            self.finished + timedelta(microseconds=1),
            "123456789",
            "isolated_db",
            "listing_reader",
            "listing_reader",
            False,
            False,
            "r",
            False,
        )
        self.cursor = Cursor(self.row)
        self.reader = ListingAuditReader("isolated-node", self.cursor)

    def check(self) -> None:
        verify_listing_checkpoint(
            scope=self.scope,
            capture=self.capture,
            reader=self.reader,
            reopen_debits=lambda: self.debits,
            reopen_intent=lambda uid: self.original if uid == self.uid else None,
            reopen_dispatch=lambda uid: (self.record, self.response) if uid == self.uid else None,
        )

    def test_extended_checkpoint(self) -> None:
        for day in (date(2027, 1, 8), date(2027, 1, 14)):
            with self.subTest(day=day):
                self._prepare_round(day)
                self.check()
        self._prepare_round(date(2027, 1, 15))
        with self.assertRaises(ValueError):
            self.check()

    def test_bound_query(self) -> None:
        self.check()
        query, params = self.cursor.calls[0]
        self.assertEqual(len(self.cursor.calls), 1)
        self.assertIn("WHERE request_id = %s", query)
        self.assertEqual(params, (self.uid,))
        self.assertNotIn(str(self.uid), query)
        self.assertNotIn("outcome =", query)
        self.assertIn("LIMIT 2", query)

    def test_statement_snapshot_required(self) -> None:
        self.check()
        query, _ = self.cursor.calls[0]
        self.assertIn(
            "AND pg_catalog.current_setting('transaction_isolation') = 'read committed'", query
        )

    def test_readback_failures(self) -> None:
        for rows in ([], [self.row, self.row], [self.row[:-1]]):
            self.cursor.rows = rows
            with self.assertRaises(ValueError):
                self.check()
        for i, bad in enumerate(
            (
                124,
                44,
                "off",
                72,
                UUID(int=1),
                12,
                "other",
                "other",
                "other",
                1,
                1,
                2,
                "failed",
                "timeout",
                self.finished - timedelta(seconds=2),
            )
        ):
            self.cursor.rows = [(*self.row[:i], bad, *self.row[i + 1 :])]
            with self.subTest(column=i), self.assertRaises(ValueError):
                self.check()
        for j in (0, 1, 3, 5, 11):
            self.cursor.rows = [(*self.row[:j], True, *self.row[j + 1 :])]
            with self.assertRaises(ValueError):
                self.check()

    def test_original_boundaries(self) -> None:
        for key, bad in (
            ("at", "2026-12-25T15:00:59+08:00"),
            ("physical_id", str(UUID(int=1))),
            ("approval_sha256", "c" * 64),
            ("binding_sha256", "e" * 64),
            ("id", "b" * 64),
        ):
            self.setUp()
            self.capture[0][key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check()
        for key, bad in (
            ("at", "2026-12-25T15:03:00+08:00"),
            ("started_at", "2026-12-25T07:01:30Z"),
            ("audit_ref", "72"),
            ("physical_id", str(UUID(int=1))),
            ("attempts", 2),
            ("redirects", 1),
            ("completed_at", "2026-12-25T07:01:59Z"),
        ):
            self.setUp()
            self.capture[1][key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check()

    def test_missing_or_failed_source(self) -> None:
        for key in ("outcome", "rule_id", "egress_id", "started_at", "approval_sha256", "method"):
            self.setUp()
            del self.record[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check()
        for key, value in (
            ("outcome", "failed"),
            ("error_code", "timeout"),
            ("rule_id", 1),
            ("egress_id", 1),
            ("attempts", 2),
            ("redirects", 1),
            ("status", 302),
        ):
            self.setUp()
            self.record[key] = value
            self.capture[1][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check()
        self.setUp()
        self.response = replace(
            self.response, response_completed_at=self.finished + timedelta(seconds=1)
        )
        with self.assertRaises(ValueError):
            self.check()

    def test_prior_and_pending_never_refunded(self) -> None:
        current = self.debits[0]
        self.scope = replace(
            self.scope, ordinal=2, request_order=(self.order[1], self.order[0], *self.order[2:])
        )
        self.capture[0]["ordinal"] = self.original["ordinal"] = 2
        key = str(self.mock.items[1][0]["id"])
        old = ListingDebit("mock", key, UUID(int=2), "70", "verified")
        self.debits = (old, current)
        self.check()
        for other in (
            replace(old, state="failed"),
            replace(old, state="pending"),
            replace(old, audit_ref=None),
            replace(old, audit_ref=""),
            replace(old, audit_ref="71"),
            replace(old, physical_id=self.uid),
            replace(old, request_sha256=self.key),
            replace(old, round_id="wrong"),
            replace(old, request_sha256="d" * 64),
        ):
            self.debits = (other, current)
            with self.assertRaises(ValueError):
                self.check()
        self.debits = (old, current)
        self.capture[1].clear()
        with self.assertRaises(ValueError):
            self.check()
        self.assertEqual(len(self.debits), 2)

    def test_round_and_total_edges(self) -> None:
        prior = tuple(
            ListingDebit(str(i // 28), f"{i:064x}", UUID(int=i + 5), str(i + 500), "verified")
            for i in range(140)
        )
        self.use_sse_second()
        order = tuple(x for x in self.order if x != self.debits[0].request_sha256) + (
            self.debits[0].request_sha256,
        )
        self.scope = replace(self.scope, prior_rounds=5, ordinal=28, request_order=order)
        self.capture[0]["ordinal"] = self.original["ordinal"] = 28
        earlier = tuple(
            ListingDebit("mock", key, UUID(int=i + 500), str(i + 900), "verified")
            for i, key in enumerate(order[:-1])
        )
        self.debits = prior + earlier + self.debits
        self.assertEqual(len(self.debits), 168)
        self.check()
        self.debits += self.debits[-1:]
        with self.assertRaises(ValueError):
            self.check()
        self.debits = self.debits[:-1]
        self.scope = replace(self.scope, ordinal=29)
        with self.assertRaises(ValueError):
            self.check()

    def test_disappearing_and_mutating_inputs(self) -> None:
        def checked() -> None:
            verify_listing_checkpoint(
                scope=self.scope,
                capture=self.capture,
                reader=self.reader,
                reopen_debits=lambda: self.debits,
                reopen_intent=lambda _: self.original,
                reopen_dispatch=lambda _: None,
            )

        with self.assertRaises(ValueError):
            checked()
        attempts = iter((self.debits, ()))
        with self.assertRaises(ValueError):
            verify_listing_checkpoint(
                scope=self.scope,
                capture=self.capture,
                reader=self.reader,
                reopen_debits=lambda: next(attempts),
                reopen_intent=lambda _: self.original,
                reopen_dispatch=lambda _: (self.record, self.response),
            )
        self.original = self.capture[0]
        with self.assertRaises(ValueError):
            self.check()

    def test_rejected_before_database(self) -> None:
        for field, value in (
            ("payload", {}),
            ("dataset_key", "wrong"),
            ("provider_id", True),
            ("method", "GET"),
            ("deployment_region", "different"),
            ("status", 500),
        ):
            self.setUp()
            self.record[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check()
            self.assertFalse(self.cursor.calls)
        for key, value in (("ordinal", True), ("ordinal", 2), ("ordinal", 0), ("ordinal", 1.0)):
            self.setUp()
            self.original[key] = self.capture[0][key] = value
            with self.assertRaises(ValueError):
                self.check()
        for field, value in (("outcome", "failed"), ("error_code", "timeout"), ("rule_id", 3)):
            self.setUp()
            self.capture[1][field] = value
            with self.assertRaises(ValueError):
                self.check()

    def test_unsettled_and_unmatched_time(self) -> None:
        for state in ("pending", "failed"):
            self.setUp()
            self.debits = (replace(self.debits[0], state=state),)
            self.capture[1].clear()
            with self.assertRaises(ValueError):
                self.check()
            self.assertEqual(len(self.debits), 1)
            self.assertFalse(self.cursor.calls)
        self.setUp()
        self.capture[1]["started_at"] = self.record["started_at"] = "2026-12-25T06:59:59Z"
        with self.assertRaises(ValueError):
            self.check()
        self.setUp()
        self.cursor.rows = [(*self.row[:-1], self.finished + timedelta(seconds=2))]
        with self.assertRaises(ValueError):
            self.check()

    def use_sse_second(self) -> None:
        a, b, raw = self.mock.items[15]
        a.update(
            ordinal=1, approval_sha256="a" * 64, binding_sha256="b" * 64, physical_id=str(self.uid)
        )
        b.update(physical_id=str(self.uid), audit_ref=self.ref)
        self.capture = a, b, raw
        self.original = dict(a)
        self.record.update(b)
        self.record.update(method="GET", payload=None)
        self.debits = (replace(self.debits[0], request_sha256=str(a["id"])),)
        self.response = replace(
            self.response,
            body=raw,
            payload=parse_provider_response_json(raw),
            body_sha256=str(b["sha256"]),
            body_size_bytes=len(raw),
        )
        self.cursor.rows = [(*self.row[:7], "query.sse.com.cn", *self.row[8:])]

    def test_sse_get_and_second_pass(self) -> None:
        self.use_sse_second()
        with self.assertRaises(ValueError):
            self.check()
        self.assertFalse(self.cursor.calls)
        wrong = (self.order[15], *self.order[:15], *self.order[16:])
        self.scope = replace(self.scope, request_order=wrong)
        with self.assertRaises(ValueError):
            self.check()
        self.assertFalse(self.cursor.calls)
        self.scope = replace(
            self.scope,
            ordinal=2,
            request_order=(
                self.order[1],
                self.order[15],
                *(k for k in self.order if k not in (self.order[1], self.order[15])),
            ),
        )
        self.capture[0]["ordinal"] = self.original["ordinal"] = 2
        self.debits = (
            ListingDebit("mock", self.order[1], UUID(int=4), "70", "verified"),
            *self.debits,
        )
        self.check()

    def test_interleaved_prior_rounds(self) -> None:
        earlier = [
            ListingDebit(str(i % 2), f"{i:064x}", UUID(int=i + 5), str(i + 500), "verified")
            for i in range(56)
        ]
        self.debits = (*earlier, *self.debits)
        self.scope = replace(self.scope, prior_rounds=2)
        with self.assertRaises(ValueError):
            self.check()
        self.assertFalse(self.cursor.calls)

    def test_receipt_cannot_be_substituted_for_audit_record(self) -> None:
        self.capture[1].update(self.record)
        self.record = self.capture[1]
        with self.assertRaises(ValueError):
            self.check()
        self.assertFalse(self.cursor.calls)

    def test_bound_order_and_immutable_scope(self) -> None:
        key = next(iter(self.source_map))
        self.source_map[key] = (22, "changed")
        self.assertEqual(self.scope.sources[key], (11, "test.listing"))
        with self.assertRaises(TypeError):
            operator.setitem(self.scope.sources, key, (22, "changed"))
        self.check()
        for order in (
            self.order[:-1],
            (self.order[1], *self.order[1:]),
            (self.order[1], self.order[0], *self.order[2:]),
        ):
            with self.assertRaises(ValueError):
                self.scope = replace(self.scope, request_order=order)
                self.check()

    def test_source_replacement_inside_reopen(self) -> None:
        def reopen() -> tuple[ListingDebit, ...]:
            self.source_map.clear()
            return self.debits

        verify_listing_checkpoint(
            scope=self.scope,
            capture=self.capture,
            reader=self.reader,
            reopen_debits=reopen,
            reopen_intent=lambda _: self.original,
            reopen_dispatch=lambda _: (self.record, self.response),
        )
        self.assertEqual(len(self.scope.sources), 14)
        with self.assertRaises(ValueError):
            replace(self.scope, sources={next(iter(self.scope.sources)): [11, "test.listing"]})

    def test_instance_and_visibility(self) -> None:
        self.reader = ListingAuditReader("same-oid-wrong-instance", self.cursor)
        with self.assertRaises(ValueError):
            self.check()
        self.assertFalse(self.cursor.calls)
        self.reader = ListingAuditReader("isolated-node", self.cursor)
        for i, x in enumerate(
            ("987654321", "other", "wrong-role", "wrong-login", True, True, "v", True), 15
        ):
            self.cursor.rows = [(*self.row[:i], x, *self.row[i + 1 :])]
            with self.subTest(column=i), self.assertRaises(ValueError):
                self.check()
        self.assertIn("pg_catalog.row_security_active", self.cursor.calls[-1][0])
        self.assertIn("pg_catalog.pg_control_system", self.cursor.calls[-1][0])
