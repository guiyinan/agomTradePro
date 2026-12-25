"""Synthetic clocks, R2 fixtures and a blocked HTTPAdapter. Never call the network."""

from __future__ import annotations

import copy
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch
from uuid import UUID

import requests
from psycopg import Connection, ConnectionInfo, OperationalError
from psycopg.pq import TransactionStatus

from apps.data_center.application import egress_service as service
from apps.data_center.infrastructure import egress_target as pin
from apps.data_center.infrastructure import egress_transport as http
from apps.data_center.infrastructure import provider_response_capture as raw
from core.exceptions import DataFetchError
from scripts.review_personal_listing_audit import dispatch_listing_intent
from tests.unit import test_review_personal_listing_audit as r2


class DispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        case = r2.ListingAuditTests()
        case.setUp()
        self.case = case
        self.events = []
        self.rows = {}
        self.seen = set()
        self.fixture = case.capture[2]
        self.calendar = False
        self.at = case.finished - timedelta(minutes=1)
        self.uid = case.uid
        self.claimed = None
        self.failed = []
        self.code = 200
        self.timeout = False
        self.writer = Mock()
        self.writer.record = Mock(side_effect=self.record)
        self.audit_binding = SimpleNamespace(assert_current=Mock())
        self.writer.prepare_confirmed = Mock(return_value=self.audit_binding)
        self.writer.record_confirmed = Mock(side_effect=self.confirmed)
        self.change = ""
        self.observations = []
        self.grant = service.DispatchGrant(
            "issuer_listing_dispatch",
            "d" * 64,
            case.scope.approval_sha256,
            case.scope.binding_sha256,
            9,
            self.at - timedelta(minutes=2),
            self.at + timedelta(minutes=4),
        )
        case.original.update(
            actor_sha256=self.grant.actor_sha256, authority_revision=self.grant.revision
        )
        self.patch(service, "_transport", http.EgressHttpTransport())
        self.patch(service, "_audit_writer", self.writer)
        self.patch(
            service,
            "preview_route",
            service.EgressRouteDecision(
                None, service.EgressStrategy.DIRECT, (None,), "no_matching_rule"
            ),
            value=True,
        )
        self.state = Mock()
        self.state.circuit_open.return_value = False
        self.state.shared_state_unavailable.return_value = False
        self.state.acquire.return_value = True
        self.patch(http, "_shared_state", self.state)
        self.patch(pin, "_resolve_hostname", ("8.8.8.8",), value=True)
        self.patch(requests.adapters.HTTPAdapter, "send", self.send)
        self.patch(service, "_dispatch_now", self.clock)
        self.patch(raw, "datetime", SimpleNamespace(now=self.completed))

    def patch(self, obj, key, stub, *, value=False):
        p = patch.object(obj, key, Mock(return_value=stub) if value else stub)
        self.addCleanup(p.stop)
        return p.start()

    def clock(self):
        self.events.append("clock")
        self.last_clock = self.at
        if "completed" in self.events:
            self.last_clock = max(self.last_clock, self.case.finished)
        if "seal" in self.events:
            self.last_clock = max(self.last_clock, self.case.finished + timedelta(seconds=1))
        if self.change == "expired":
            self.last_clock = self.grant.valid_until
        return self.last_clock

    def completed(self, tz):
        self.events.append("completed")
        self.assertIs(tz, UTC)
        return self.case.finished

    def send(self, request, **kwargs):
        self.events.append("send")
        if not self.calendar:
            self.assertEqual(self.events[-5:], ["reopened", "clock", "observed", "clock", "send"])
        self.assertFalse(kwargs["proxies"])
        self.assertTrue(kwargs["stream"])
        if self.timeout:
            raise requests.Timeout()

        def stream(*args, **kw):
            yield self.fixture
            self.events.append("eof")

        res = requests.Response()
        res.status_code = self.code
        res.headers["Content-Type"] = "application/json"
        res.raw = SimpleNamespace(stream=stream, close=lambda: None)
        return res

    def confirmed(self, *, binding, request_id, context, result):
        self.assertIs(binding, self.audit_binding)
        self.writer.record(
            request_id=request_id,
            attempt=1,
            rule_id=None,
            egress_id=None,
            outcome=result.outcome,
            error_code=result.error_code,
        )
        return service.CommittedAttempt(request_id, 71)

    def read_current(self, *, request_id, commitment, challenge, purpose):
        self.events.append("observed")
        self.assertEqual(purpose, self.grant.purpose)
        if self.change == "error":
            raise RuntimeError("authority offline")
        if self.change == "expire":
            self.change = "expired"
        current = self.grant
        if self.change == "actor":
            current = replace(current, actor_sha256="e" * 64)
        if self.change == "approval":
            current = replace(current, approval_sha256="f" * 64)
        if self.change == "version":
            current = replace(current, revision=current.revision + 1)
        obs = service.DispatchObservation(
            current, request_id, commitment, challenge, self.last_clock, self.change == "revoked"
        )
        if self.change == "replay":
            return self.observations[0]
        if self.change == "old":
            obs = replace(obs, observed_at=obs.observed_at - timedelta(seconds=1))
        if self.change == "other":
            obs = replace(obs, request_id=UUID(int=222))
        if self.change == "mismatch":
            obs = replace(obs, commitment="e" * 64)
        self.observations.append(obs)
        return obs

    def record(self, **fields):
        self.events.append("audit")
        self.assertEqual(fields["request_id"], self.uid)
        self.assertEqual(fields["attempt"], 1)
        self.assertIsNone(fields["rule_id"])
        self.assertIsNone(fields["egress_id"])
        if fields["outcome"] == "success":
            self.rows[self.uid] = fields

    def reopen_debits(self):
        return self.case.debits

    def reopen_intent(self, uid):
        self.assertEqual(uid, self.uid)
        return copy.deepcopy(self.case.original)

    def reopen_dispatch(self, uid):
        return copy.deepcopy(self.claimed)

    def claim_once(self, uid, commitment):
        self.events.append("claim")
        if uid in self.seen:
            raise ValueError("duplicate")
        self.seen.add(uid)
        self.commitment = commitment
        return commitment

    def reopen_claim(self, uid):
        self.events.append("reopened")
        return self.commitment if uid in self.seen else None

    def retain_failure(self, uid, started_at):
        self.failed.append((uid, started_at))

    def seal(self, uid, fields, response):
        self.events.append("seal")
        if uid not in self.rows:
            raise ValueError("no audit")
        self.claimed = (dict(fields, audit_ref=self.case.ref, at="2026-12-25T07:02:01Z"), response)
        return self.case.ref, "2026-12-25T07:02:01Z"

    def invoke(self):
        return dispatch_listing_intent(
            scope=self.case.scope,
            reader=self.case.reader,
            store=self,
            grant=self.grant,
            authority=self,
        )

    def test_post_with_independent_checkpoint(self):
        a, b, body = self.invoke()
        self.assertEqual(
            [event for event in self.events if event not in ("clock", "observed", "reopened")][-5:],
            ["send", "eof", "completed", "audit", "seal"],
        )
        self.assertEqual(body, self.fixture)
        self.assertEqual(len(self.case.cursor.calls), 1)
        self.assertEqual(datetime.fromisoformat(b["started_at"]), self.at)
        self.assertEqual(datetime.fromisoformat(b["completed_at"]), self.case.finished)
        self.assertEqual(a["physical_id"], str(self.uid))
        with self.assertRaises((DataFetchError, ValueError)):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)

    def test_get_original_query(self):
        case = self.case
        a, _, self.fixture = case.mock.items[1]
        case.original.update(a)
        key = str(a["id"])
        case.scope = replace(case.scope, request_order=(key, case.order[0], *case.order[2:]))
        case.debits = (replace(case.debits[0], request_sha256=key),)
        case.cursor.rows[0] = (*case.row[:7], "query.sse.com.cn", *case.row[8:])
        self.assertEqual(self.invoke()[0]["url"], a["url"])

    def test_wrong_prepared_request(self):
        native = pin.PinnedAddressAdapter.send
        for field, value in (("method", "GET"), ("url", "https://8.8.8.8/other"), ("body", b"{}")):
            self.seen.clear()

            def tamper(adapter, request, field=field, value=value, **kw):
                setattr(request, field, value)
                return native(adapter, request, **kw)

            with (
                patch.object(pin.PinnedAddressAdapter, "send", tamper),
                self.assertRaises((DataFetchError, ValueError)),
            ):
                self.invoke()
        self.assertEqual(self.seen, {self.uid})
        self.assertNotIn("send", self.events)

    def test_timeout_pending_prevents_retry(self):
        self.timeout = True
        for _ in range(2):
            with self.assertRaises((DataFetchError, ValueError)):
                self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertEqual(self.failed[0], (self.uid, self.at))
        self.assertEqual(
            self.writer.record.call_args_list[0].kwargs["error_code"], "EGRESS_TIMEOUT"
        )

    def test_no_writer(self):
        self.patch(service, "_audit_writer", None)
        with self.assertRaises((ValueError, DataFetchError)):
            self.invoke()
        self.assertNotIn("send", self.events)

    def test_no_row(self):
        self.case.cursor.rows = []
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.failed, [(self.uid, self.at)])

    def test_bad_intent(self):
        self.case.original["physical_id"] = str(UUID(int=2))
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertNotIn("send", self.events)

    def test_blocked_route(self):
        for route in (
            replace(service.preview_route.return_value, rule_id=5),
            replace(service.preview_route.return_value, candidates=(None, 1)),
        ):
            with (
                patch.object(service, "preview_route", return_value=route),
                self.assertRaises(ValueError),
            ):
                self.invoke()
        self.assertNotIn("send", self.events)

    def test_no_redirect(self):
        self.code = 302
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertNotIn("seal", self.events)

    def test_clock_after_claim(self):
        self.timed(0, 0, int((self.case.scope.cutoff - self.at).total_seconds()) + 1)
        with self.assertRaises((ValueError, DataFetchError)):
            self.invoke()
        self.assertNotIn("send", self.events)

    def test_limit(self):
        self.state.acquire.return_value = False
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("send", self.events)
        self.assertEqual(self.writer.record.call_count, 1)

    def test_atomic_claim_reopened_before_wire(self):
        self.reopen_claim = Mock(return_value="0" * 64)
        with self.assertRaises((DataFetchError, ValueError)):
            self.invoke()
        self.assertEqual(self.seen, {self.uid})
        self.assertNotIn("send", self.events)

    def test_lost_audit(self):
        self.writer.record.side_effect = RuntimeError("failed")
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.failed, [(self.uid, self.at)])
        self.assertEqual(self.events.count("send"), 1)

    def test_receipt_replaced(self):
        reopen = self.reopen_dispatch

        def wrong(uid):
            fields, response = reopen(uid)
            fields["wire_commitment"] = "0" * 64
            return fields, response

        self.reopen_dispatch = wrong
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.failed, [(self.uid, self.at)])

    def test_unresolved_history_before_dns(self):
        case = self.case
        case.scope = replace(case.scope, ordinal=2)
        case.debits = (
            *case.debits,
            replace(case.debits[0], request_sha256=case.order[1], physical_id=UUID(int=91)),
        )
        with self.assertRaises(ValueError):
            self.invoke()
        pin._resolve_hostname.assert_not_called()

    def test_reordered_or_substituted_intent(self):
        for k, v in (
            ("ordinal", 2),
            ("approval_sha256", "f" * 64),
            ("binding_sha256", "a" * 64),
            ("payload", {}),
            ("method", "GET"),
            ("url", "https://example.invalid/"),
        ):
            with patch.dict(self.case.original, {k: v}), self.assertRaises(ValueError):
                self.invoke()
        pin._resolve_hostname.assert_not_called()

    def test_reversed_body(self):
        self.at = self.case.finished + timedelta(seconds=1)
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("seal", self.events)

    def test_reentry_uses_no_second_route_audit_or_dns(self):
        self.invoke()
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.writer.record.call_count, 1)
        self.assertEqual(pin._resolve_hostname.call_count, 1)

    def test_adapter_switch(self):
        original = requests.Session.prepare_request

        def change(session, request):
            prepared = original(session, request)
            prepared.url = "http://example.invalid/other"
            return prepared

        with (
            patch.object(requests.Session, "prepare_request", change),
            self.assertRaises(DataFetchError),
        ):
            self.invoke()
        self.assertNotIn("send", self.events)

    def test_sdk_calendar_direct_once_and_never_falls_back(self):
        from apps.data_center.infrastructure import tushare_client as sdk

        native = Mock()
        legacy = Mock()
        url = "https://calendar.example.test/pro"
        self.patch(sdk, "_create_requests_session", lambda: legacy)
        client = sdk._RoutedSdkClient(
            sdk_client=native,
            token=str(UUID(int=42)),
            http_url=url,
            legacy_bypass_url=url,
            provider_id=7,
            deployment_region="unknown",
            dataset_key="data_center.exchange_calendar_snapshot",
            provider_response_handler=Mock(),
            provider_capture_max_attempts=1,
        )
        self.patch(client, "_should_use_egress", lambda *a, **kw: False)
        self.writer.record.side_effect = None
        self.fixture = b'{"code":0,"data":{"fields":["is_open"],"items":[["1"]]}}'
        self.calendar = True
        result = client._request_through_egress(
            url, method="POST", api_name="trade_cal", json_body={"api_name": "trade_cal"}
        )
        self.assertEqual(result.body, self.fixture)
        self.assertEqual(self.writer.record.call_args.kwargs["outcome"], "success")
        self.timeout = True
        with self.assertRaises(DataFetchError):
            client.query("trade_cal", exchange="SSE")
        legacy.post.assert_not_called()
        native.query.assert_not_called()
        self.assertEqual(self.events.count("send"), 2)
        self.assertEqual(self.writer.record.call_count, 2)
        self.assertEqual(self.writer.record.call_args.kwargs["outcome"], "failed")
        self.assertEqual([x.kwargs["attempt"] for x in self.writer.record.call_args_list], [1, 1])
        self.assertEqual(
            len({x.kwargs["request_id"] for x in self.writer.record.call_args_list}), 2
        )
        self.assertFalse(self.seen)

    def test_writer_failed_after_ack(self):
        def ambiguous(**fields):
            self.record(**fields)
            raise RuntimeError("ambiguous")

        self.writer.record.side_effect = ambiguous
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, self.at)])

    def test_preclose_must_not_claim(self):
        self.at = self.at - timedelta(minutes=2)
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertFalse(self.seen)

    def test_failure_of_store_keeps_claim(self):
        self.seal = Mock(side_effect=OSError("disk unavailable"))
        with self.assertRaises(OSError):
            self.invoke()
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertEqual(self.seen, {self.uid})

    def test_ordinary_best_effort_unchanged(self):
        self.writer.record.side_effect = RuntimeError("ordinary")
        self.calendar = True
        context = service.EgressRequestContext(1, "unit", "https://example.invalid/", "unknown")
        result = service.execute_provider_response_request(context, max_attempts=1)
        self.assertEqual(result.body, self.fixture)
        self.assertFalse(self.seen)

    def test_changed_intent_before_adapter(self):
        self.reopen_intent = Mock(
            side_effect=[self.case.original, dict(self.case.original, ordinal=2)]
        )
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertFalse("send" in self.events)

    def test_no_unbound_transport(self):
        self.patch(service, "_transport", SimpleNamespace(request_provider_response=Mock()))
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertNotIn("send", self.events)

    def timed(self, *offsets: int) -> None:
        steps = iter((offsets[0], offsets[0], offsets[1], offsets[1], offsets[2]))

        def sample() -> datetime:
            if "completed" in self.events:
                return self.clock()
            self.events.append("clock")
            self.last_clock = self.at + timedelta(seconds=next(steps))
            return self.last_clock

        self.patch(service, "_dispatch_now", sample)

    def test_post_route_sample_regresses_inside_window(self) -> None:
        self.patch(
            service,
            "_dispatch_now",
            Mock(
                side_effect=[
                    self.at,
                    self.at,
                    self.at + timedelta(seconds=10),
                    self.at + timedelta(seconds=5),
                ]
            ),
        )
        self.last_clock = self.at
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("send", self.events)
        self.assertEqual(self.failed, [(self.uid, None)])
        self.assertEqual(self.seen, {self.uid})

    def test_second_sample_regresses_inside_window(self) -> None:
        self.timed(10, 0, 15)
        with self.assertRaises(ValueError):
            self.invoke()
        pin._resolve_hostname.assert_not_called()
        self.assertEqual(self.failed, [(self.uid, None)])

    def test_final_sample_is_the_recorded_start(self) -> None:
        self.timed(0, 5, 10)
        _, proof, _ = self.invoke()
        self.assertEqual(
            datetime.fromisoformat(proof["started_at"]), self.at + timedelta(seconds=10)
        )

    def test_claim_missing_during_seal(self) -> None:
        seal = self.seal

        def lose_claim(*args):
            result = seal(*args)
            self.commitment = None
            return result

        self.seal = lose_claim
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertFalse(self.case.cursor.calls)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        self.assertEqual(self.events.count("send"), 1)
        self.assertEqual(self.seen, {self.uid})

    def test_claim_replaced_during_independent_read(self) -> None:
        fetch = self.case.cursor.fetchall

        def replace_claim():
            result = fetch()
            self.commitment = "f" * 64
            return result

        self.case.cursor.fetchall = replace_claim
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(len(self.case.cursor.calls), 1)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        self.assertEqual(self.events.count("send"), 1)
        self.assertEqual(self.seen, {self.uid})

    def test_cutoff_precludes_next_claim(self) -> None:
        self.invoke()
        case = self.case
        second = UUID(int=321)
        first = replace(case.debits[0], state="verified", audit_ref="71")
        case.debits = (
            first,
            replace(case.debits[0], physical_id=second, request_sha256=case.order[1]),
        )
        case.scope = replace(case.scope, ordinal=2)
        case.original.update(case.mock.items[1][0], ordinal=2, physical_id=str(second))
        self.uid = second
        self.at = case.scope.cutoff
        with self.assertRaisesRegex(ValueError, "window"):
            self.invoke()
        self.assertEqual(self.events.count("claim"), 1)
        self.assertEqual(self.events.count("send"), 1)

    def repository(self, *, error=False, commit=True, nested=False, commit_error=False):
        from contextlib import contextmanager

        from django.db import DatabaseError

        from apps.data_center.infrastructure import egress_repositories as repo

        model = Mock()
        manager = model._default_manager
        manager.using.return_value = manager

        def create(**fields):
            if error:
                raise DatabaseError("synthetic failure")
            self.record(**fields)
            return SimpleNamespace(pk=71, **fields)

        manager.create.side_effect = create
        tx = Mock()
        self.audit_tx = tx
        self.pg = self.pg_driver()
        tx.get_connection.return_value.vendor = "postgresql"
        tx.get_connection.return_value.connection = self.pg
        tx.get_connection.return_value.closed_in_transaction = False
        tx.get_connection.return_value.needs_rollback = False
        callbacks = []

        @contextmanager
        def atomic(**kwargs):
            yield
            if commit_error:
                raise DatabaseError("synthetic commit failure")
            if commit:
                for callback in callbacks:
                    callback()

        tx.atomic.side_effect = atomic
        tx.get_connection.return_value.in_atomic_block = nested
        tx.get_autocommit.return_value = True
        tx.on_commit.side_effect = lambda cb, **kwargs: callbacks.append(cb)
        self.patch(repo, "transaction", tx)
        self.patch(repo, "EgressRequestAuditModel", model)
        router = Mock()
        self.audit_router = router
        router.db_for_write.return_value = "default"
        self.patch(repo, "router", router)
        self.patch(service, "_audit_writer", repo.EgressAuditRepository())
        return manager

    def test_real_writer_insert_error_cannot_reach_seal(self):
        manager = self.repository(error=True)
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(manager.create.call_count, 1)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, self.at)])

    def test_real_writer_ordinary_keeps_best_effort(self):
        manager = self.repository(error=True)
        self.calendar = True
        ctx = service.EgressRequestContext(11, "unit", "https://example.invalid/", "unknown")
        response = service.execute_provider_response_request(ctx, max_attempts=1)
        self.assertEqual(response.body, self.fixture)
        self.assertEqual(manager.create.call_count, 1)

    def test_real_writer_committed(self):
        manager = self.repository()
        _, proof, _ = self.invoke()
        self.assertEqual(proof["audit_ref"], "71")
        self.assertEqual(manager.create.call_count, 1)

    def test_real_writer_no_commit_ack(self):
        self.repository(commit=False)
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("seal", self.events)

    def test_real_writer_outer_transaction(self):
        manager = self.repository(nested=True)
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(manager.create.call_count, 0)
        self.assertNotIn("seal", self.events)

    def during_dns(self, change):
        def resolve(*args, **kwargs):
            self.assertEqual(self.seen, {self.uid})
            self.change = change
            return ("8.8.8.8",)

        self.patch(pin, "_resolve_hostname", resolve)

    def reject_dns_change(self, change):
        self.during_dns(change)
        with self.assertRaises((DataFetchError, ValueError, RuntimeError)):
            self.invoke()
        self.assertEqual(self.failed, [(self.uid, None)])
        self.assertNotIn("send", self.events)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.seen, {self.uid})

    def test_revoked_during_dns(self):
        self.reject_dns_change("revoked")

    def test_grant_read_failed_during_dns(self):
        self.reject_dns_change("error")

    def test_expired_at_handoff(self):
        self.reject_dns_change("expire")

    def test_actor_changed_during_dns(self):
        self.reject_dns_change("actor")

    def test_version_changed_during_dns(self):
        self.reject_dns_change("version")

    def test_approval_changed_during_dns(self):
        self.reject_dns_change("approval")

    def test_response_after_revocation(self):
        end = self.completed

        def revoked(tz):
            self.change = "revoked"
            return end(tz)

        self.patch(raw, "datetime", SimpleNamespace(now=revoked))
        with self.assertRaises((DataFetchError, ValueError)):
            self.invoke()
        self.assertEqual(self.failed, [(self.uid, self.at)])
        self.assertEqual(self.events.count("send"), 1)
        self.assertNotIn("seal", self.events)

    def test_stale_authority_read(self):
        self.reject_dns_change("old")

    def test_authority_nonce_replay(self):
        self.reject_dns_change("replay")

    def test_other_authorized_request(self):
        self.reject_dns_change("other")

    def test_commitment_changed(self):
        self.reject_dns_change("mismatch")

    def test_revoke_at_readback(self):
        fetch = self.case.cursor.fetchall

        def revoke():
            self.change = "revoked"
            return fetch()

        self.case.cursor.fetchall = revoke
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.failed, [(self.uid, self.at)])
        self.assertEqual(self.events.count("send"), 1)

    def test_unconfirmed_writer_rejected(self):
        self.patch(service, "_audit_writer", SimpleNamespace(record=self.record))
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertNotIn("send", self.events)

    def test_unbound_commit(self):
        self.writer.record_confirmed.side_effect = lambda **kw: service.CommittedAttempt(
            UUID(int=28), 71
        )
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("seal", self.events)

    def test_no_confirmation(self):
        self.writer.record_confirmed.side_effect = lambda **kw: None
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("seal", self.events)

    def test_reopened_row_differs(self):
        self.writer.record_confirmed.side_effect = lambda **kw: (
            self.confirmed(**kw),
            service.CommittedAttempt(self.uid, 72),
        )[1]
        with self.assertRaisesRegex(ValueError, "wrong committed audit"):
            self.invoke()
        self.assertFalse(self.case.cursor.calls)

    def test_live_checks_bound_to_each_boundary(self):
        self.invoke()
        self.assertEqual(len(self.observations), 4)
        self.assertEqual(len({o.challenge for o in self.observations}), 4)
        self.assertTrue(all(o.commitment == self.commitment for o in self.observations))

    def test_commit_error_after_insert(self):
        manager = self.repository(commit_error=True)
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(manager.create.call_count, 1)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, self.at)])

    def test_expired_at_response_end(self):
        self.grant = replace(self.grant, valid_until=self.case.finished)
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, self.at)])

    def test_before_claim_bad_authority(self):
        self.change = "revoked"
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertFalse(self.seen)
        self.assertNotIn("send", self.events)

    def test_clock_regression_after_observation(self):
        self.timed(0, 10, 5)
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("send", self.events)
        self.assertEqual(len(self.observations), 2)

    def test_authority_lost_after_readback(self):
        fetch = self.case.cursor.fetchall

        def update():
            self.change = "version"
            return fetch()

        self.case.cursor.fetchall = update
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.failed, [(self.uid, self.at)])

    def test_grant_does_not_match_charged_actor(self):
        self.grant = replace(self.grant, actor_sha256="e" * 64)
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertFalse(self.seen)

    def assert_prevented(self, manager):
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertNotIn("send", self.events)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, None)])
        self.assertEqual(self.seen, {self.uid})
        self.assertEqual(manager.create.call_count, 0)
        self.audit_tx.atomic.assert_not_called()

    def test_outer_transaction_before_dns_no_send(self):
        manager = self.repository(nested=True)
        self.assert_prevented(manager)
        pin._resolve_hostname.assert_not_called()

    def test_autocommit_off_before_dns_no_send(self):
        manager = self.repository()
        self.audit_tx.get_autocommit.return_value = False
        self.assert_prevented(manager)
        pin._resolve_hostname.assert_not_called()

    def test_outer_transaction_during_request_preparation(self):
        manager = self.repository()
        native = requests.Session.prepare_request

        def prepare(session, request):
            prepared = native(session, request)
            self.audit_tx.get_connection.return_value.in_atomic_block = True
            return prepared

        with patch.object(requests.Session, "prepare_request", prepare):
            self.assert_prevented(manager)
        pin._resolve_hostname.assert_called_once()

    def test_autocommit_off_during_last_live_check(self):
        manager = self.repository()
        read = self.read_current

        def change(**kwargs):
            obs = read(**kwargs)
            if len(self.observations) == 2:
                self.audit_tx.get_autocommit.return_value = False
            return obs

        self.read_current = change
        self.assert_prevented(manager)

    def test_changed_alias_after_dns_no_send(self):
        manager = self.repository()

        def resolve(*args, **kw):
            self.audit_router.db_for_write.return_value = "other"
            return ("8.8.8.8",)

        self.patch(pin, "_resolve_hostname", resolve)
        self.assert_prevented(manager)

    def test_replaced_connection_on_same_alias_no_send(self):
        manager = self.repository()

        def resolve(*args, **kw):
            self.audit_tx.get_connection.return_value.connection = self.pg_driver()
            return ("8.8.8.8",)

        self.patch(pin, "_resolve_hostname", resolve)
        self.assert_prevented(manager)

    def test_writer_changed_before_handoff(self):
        manager = self.repository()

        def resolve(*args, **kw):
            self.patch(service, "_audit_writer", self.writer)
            return ("8.8.8.8",)

        self.patch(pin, "_resolve_hostname", resolve)
        self.assert_prevented(manager)

    def test_egress_does_not_hold_transaction_and_writer_rechecks(self):
        manager = self.repository()
        completed = self.completed

        def drift(tz):
            self.audit_tx.atomic.assert_not_called()
            self.audit_tx.get_autocommit.return_value = False
            return completed(tz)

        self.patch(raw, "datetime", SimpleNamespace(now=drift))
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        self.assertNotIn("seal", self.events)
        manager.create.assert_not_called()

    def test_alias_changed_after_response_no_insert(self):
        manager = self.repository()
        completed = self.completed

        def drift(tz):
            self.audit_router.db_for_write.return_value = "other"
            return completed(tz)

        self.patch(raw, "datetime", SimpleNamespace(now=drift))
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        self.assertNotIn("seal", self.events)
        manager.create.assert_not_called()

    def test_changed_alias_at_commit_cannot_seal(self):
        manager = self.repository()

        def change(cb, **kwargs):
            cb()
            self.audit_router.db_for_write.return_value = "other"

        self.audit_tx.on_commit.side_effect = change
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        self.assertNotIn("seal", self.events)
        manager.create.assert_called_once()

    def test_closed_driver_before_request(self):
        manager = self.repository()
        self.pg.closed = True
        self.assert_prevented(manager)
        pin._resolve_hostname.assert_not_called()

    def test_missing_connection_does_not_autoconnect(self):
        manager = self.repository()
        self.audit_tx.get_connection.return_value.connection = None
        self.assert_prevented(manager)
        self.audit_tx.get_autocommit.assert_not_called()

    def test_broken_transaction_before_request(self):
        manager = self.repository()
        self.audit_tx.get_connection.return_value.needs_rollback = True
        self.assert_prevented(manager)

    def test_manual_driver_autocommit_off(self):
        manager = self.repository()
        self.pg.autocommit = False
        self.assert_prevented(manager)

    def test_writer_changed_on_commit_no_seal(self):
        manager = self.repository()

        def change(cb, **kwargs):
            cb()
            self.patch(service, "_audit_writer", self.writer)

        self.audit_tx.on_commit.side_effect = change
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        manager.create.assert_called_once()

    def test_real_writer_never_opens_a_probe_or_transaction_across_http(self):
        manager = self.repository()

        def during_body(tz):
            self.audit_tx.atomic.assert_not_called()
            self.assertGreaterEqual(self.audit_tx.get_autocommit.call_count, 2)
            return self.completed(tz)

        self.patch(raw, "datetime", SimpleNamespace(now=during_body))
        self.invoke()
        manager.create.assert_called_once()
        self.audit_tx.atomic.assert_called_once_with(using="default", durable=True)
        self.audit_tx.get_connection.return_value.cursor.assert_not_called()
        self.assertGreaterEqual(self.audit_tx.get_autocommit.call_count, 4)

    @staticmethod
    def pg_driver():
        driver = Mock(spec_set=Connection)
        driver.closed = False
        driver.broken = False
        driver.autocommit = True
        driver.read_only = None
        driver.info = Mock(spec_set=ConnectionInfo)
        driver.info.transaction_status = TransactionStatus.IDLE
        return driver

    def test_read_only_writer_before_dns(self):
        manager = self.repository()
        self.pg.read_only = True
        self.assert_prevented(manager)
        pin._resolve_hostname.assert_not_called()

    def test_read_only_writer_during_prepare(self):
        manager = self.repository()
        native = requests.Session.prepare_request

        def prepare(session, request):
            result = native(session, request)
            self.pg.read_only = True
            return result

        with patch.object(requests.Session, "prepare_request", prepare):
            self.assert_prevented(manager)
        pin._resolve_hostname.assert_called_once()

    def test_explicit_read_write_setting_with_idle_driver(self):
        manager = self.repository()
        self.pg.read_only = False
        self.invoke()
        manager.create.assert_called_once()

    def reject_initial_status(self, status):
        manager = self.repository()
        db = self.audit_tx.get_connection.return_value
        self.assertIs(db.in_atomic_block, False)
        self.assertIs(self.audit_tx.get_autocommit.return_value, True)
        self.assertIs(db.connection.autocommit, True)
        db.connection.info.transaction_status = status
        self.assert_prevented(manager)
        pin._resolve_hostname.assert_not_called()

    def test_explicit_sql_begin_before_dns(self):
        self.reject_initial_status(TransactionStatus.INTRANS)

    def test_aborted_transaction_before_dns(self):
        self.reject_initial_status(TransactionStatus.INERROR)

    def test_active_statement_before_dns(self):
        self.reject_initial_status(TransactionStatus.ACTIVE)

    def test_unknown_state_before_dns(self):
        self.reject_initial_status(TransactionStatus.UNKNOWN)

    def test_integer_zero_is_not_an_idle_observation(self):
        self.reject_initial_status(0)

    def test_missing_info_before_dns(self):
        manager = self.repository()
        del self.pg.info
        self.assert_prevented(manager)

    def test_missing_status_before_dns(self):
        manager = self.repository()
        del self.pg.info.transaction_status
        self.assert_prevented(manager)

    def test_state_read_error_before_dns(self):
        manager = self.repository()
        type(self.pg.info).transaction_status = PropertyMock(
            side_effect=OperationalError("unavailable")
        )
        self.assert_prevented(manager)

    def test_unknown_native_autocommit_before_dns(self):
        manager = self.repository()
        self.pg.autocommit = 1
        self.assert_prevented(manager)

    def test_non_postgresql_writer(self):
        manager = self.repository()
        self.audit_tx.get_connection.return_value.vendor = "sqlite"
        self.assert_prevented(manager)

    def test_untyped_driver_with_idle_status(self):
        manager = self.repository()
        self.audit_tx.get_connection.return_value.connection = SimpleNamespace(
            autocommit=True, closed=False, broken=False, info=self.pg.info
        )
        self.assert_prevented(manager)

    def test_broken_native_connection(self):
        manager = self.repository()
        self.pg.broken = True
        self.assert_prevented(manager)

    def test_manual_begin_during_prepare(self):
        manager = self.repository()
        native = requests.Session.prepare_request

        def prepare(session, request):
            result = native(session, request)
            self.pg.info.transaction_status = TransactionStatus.INTRANS
            return result

        with patch.object(requests.Session, "prepare_request", prepare):
            self.assert_prevented(manager)
        pin._resolve_hostname.assert_called_once()

    def test_failed_transaction_during_authority_read(self):
        manager = self.repository()
        read = self.read_current

        def change(**kwargs):
            result = read(**kwargs)
            if len(self.observations) == 2:
                self.pg.info.transaction_status = TransactionStatus.INERROR
            return result

        self.read_current = change
        self.assert_prevented(manager)

    def test_status_lost_at_handoff(self):
        manager = self.repository()

        def resolve(*args, **kwargs):
            del self.pg.info
            return ("8.8.8.8",)

        self.patch(pin, "_resolve_hostname", resolve)
        self.assert_prevented(manager)

    def test_manual_begin_after_response_prevents_insert(self):
        manager = self.repository()
        completed = self.completed

        def drift(tz):
            self.pg.info.transaction_status = TransactionStatus.INTRANS
            return completed(tz)

        self.patch(raw, "datetime", SimpleNamespace(now=drift))
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        manager.create.assert_not_called()
        self.audit_tx.atomic.assert_not_called()

    def test_nonidle_after_commit_cannot_seal(self):
        manager = self.repository()

        def drift(cb, **kwargs):
            cb()
            self.pg.info.transaction_status = TransactionStatus.ACTIVE

        self.audit_tx.on_commit.side_effect = drift
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        manager.create.assert_called_once()

    def test_nonidle_during_final_authority_recheck(self):
        manager = self.repository()
        read = self.read_current

        def change(**kwargs):
            result = read(**kwargs)
            if len(self.observations) == 3:
                self.pg.info.transaction_status = TransactionStatus.UNKNOWN
            return result

        self.read_current = change
        with self.assertRaises(DataFetchError):
            self.invoke()
        self.assertEqual(self.events.count("send"), 1)
        self.assertNotIn("seal", self.events)
        self.assertEqual(self.failed, [(self.uid, self.at)])
        manager.create.assert_called_once()
