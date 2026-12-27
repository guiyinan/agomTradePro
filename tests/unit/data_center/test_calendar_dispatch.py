"""Offline contract tests for a single calendar capture. No database or transport."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID, uuid4

import requests
from django.db import DatabaseError

from apps.data_center.application import egress_service as service
from apps.data_center.application.calendar_dispatch import (
    CalendarAudit,
    CalendarBinding,
    CalendarCaptureGrant,
    CalendarClaim,
    CalendarDebit,
    CalendarDispatch,
    CalendarHandoff,
    CalendarSlot,
    CalendarWriterTarget,
    calendar_delivery_digest,
    witnessed_calendar_dispatch,
)
from apps.data_center.application.provider_response_payload import (
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.domain.egress_routing import (
    EgressRequestContext,
    EgressRouteDecision,
    EgressRoutingError,
    EgressStrategy,
)
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarDay,
    ExchangeCalendarRawReference,
    ExchangeCalendarSnapshotCandidate,
    exchange_calendar_request_scope_hash,
    make_exchange_calendar_snapshot,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
)
from apps.data_center.infrastructure import (
    egress_target,
    egress_transport,
    provider_response_capture,
)
from apps.data_center.infrastructure.tushare_client import _RoutedSdkClient
from apps.data_center.infrastructure.tushare_exchange_calendar_source import (
    TushareExchangeCalendarSource,
)
from core.exceptions import DataFetchError

DAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 25, 11, tzinfo=UTC)
HOST = "feed.invalid"
URL = "https://" + HOST
DATASET = "data_center.exchange_calendar_snapshot"
CTX = EgressRequestContext(7, DATASET, URL, "unknown")
FIELDS = "exchange,cal_date,is_open,pretrade_date"
PARAMS = {"exchange": "SSE", "start_date": "20261225", "end_date": "20261225"}
BODY = b'{"code":0,"data":{"fields":["exchange","cal_date","is_open","pretrade_date"],"items":[["SSE","20261225",1,"20261224"]]}}'
DIGEST = sha256(BODY).hexdigest()
BINDING = CalendarBinding(DAY, "2" * 64, "3" * 64, "SSE", DAY, DAY, CTX)


class CalendarDispatchTests(TestCase):
    def setUp(self) -> None:
        self.port = Mock()
        self.port.bind_once.side_effect = lambda key: key
        self.port.reopen.side_effect = lambda key: key
        self.transport = Mock()

        def emulate(
            context: EgressRequestContext,
            *,
            request_id: UUID,
            handoff: CalendarHandoff,
            json_body: dict[str, object],
            headers: dict[str, str] | None,
        ):
            handoff.verify(
                request_id,
                "POST",
                context.target_url,
                json.dumps(json_body).encode(),
                (headers or {}).get("X-API-Key"),
            )
            return self.transport.request_provider_response(
                context, request_id=request_id, attempt=1, egress_id=None
            )

        self.transport.request_calendar_response = Mock(side_effect=emulate)
        self.writer = Mock()
        self.writer.record = Mock()
        self.writer.prepare_calendar = Mock(return_value=Mock(spec=service.AuditWriteBinding))
        self.capture = ProviderResponseCapture(
            BODY,
            json.loads(BODY),
            DIGEST,
            len(BODY),
            NOW,
            200,
            "application/json",
            ProviderResponseTransport.EGRESS,
        )
        self.result = service.EgressTransportResult("success", status_code=200)
        self.transport.request_provider_response.return_value = (self.result, self.capture)
        self.route = EgressRouteDecision(None, EgressStrategy.DIRECT, (None,), "no_matching_rule")
        self.route_probe = Mock(return_value=self.route)
        self.enterContext(
            patch.multiple(
                service,
                _audit_writer=self.writer,
                _transport=self.transport,
                preview_route=self.route_probe,
            )
        )
        self.uid = uuid4()
        self.enterContext(patch.object(service, "uuid4", return_value=self.uid))
        self.clock = Mock(return_value=NOW)
        self.serial = CalendarDispatch(BINDING, self.port, self.clock)
        self.client = _RoutedSdkClient(
            sdk_client=Mock(),
            token=uuid4().hex,
            http_url=URL,
            provider_id=7,
            dataset_key=DATASET,
            deployment_region="unknown",
            legacy_bypass_url=URL,
            provider_response_handler=Mock(),
            provider_capture_max_attempts=1,
            calendar_dispatch=self.serial,
        )

    def send(self, **kwargs: object) -> object:
        options = {
            "method": "POST",
            "json_body": {
                "api_name": "trade_cal",
                "token": uuid4().hex,
                "params": PARAMS.copy(),
                "fields": FIELDS,
            },
            "max_attempts": 1,
            "calendar_dispatch": self.serial,
        }
        options.update(kwargs)
        return service.execute_provider_response_request(CTX, **options)

    def snapshot(self, **changes: object):
        raw = ExchangeCalendarRawReference(
            str(uuid4()),
            "sha256:" + "4" * 64,
            "sha256:" + "5" * 64,
            DIGEST,
            DIGEST,
            exchange_calendar_request_scope_hash("SSE", DAY, DAY),
            True,
            NOW,
            "tushare",
            DATASET,
            "egress",
        )
        candidate = ExchangeCalendarSnapshotCandidate(
            "SSE",
            DAY,
            DAY,
            (ExchangeCalendarDay("SSE", DAY, True, DAY - timedelta(days=1)),),
            "tushare",
            replace(raw, **changes),
            NOW,
        )
        return make_exchange_calendar_snapshot(candidate, snapshot_id=str(uuid4()), recorded_at=NOW)

    def audit(self) -> CalendarAudit:
        return CalendarAudit(
            self.uid, 7, DATASET, HOST, "unknown", None, None, 1, "success", "", NOW
        )

    def _grant(self):
        slot = CalendarSlot(
            BINDING, "django-user:17", 19, "4" * 64, CalendarWriterTarget("123", "db", 23)
        )
        witness = Mock()
        witness.reopen_unused.return_value = slot
        key = CalendarClaim(
            BINDING, self.uid, exchange_calendar_request_scope_hash("SSE", DAY, DAY)
        )
        witness.reopen_debit.return_value = CalendarDebit(slot, key, "5" * 64)
        witness.reopen_pending.side_effect = lambda debit: self.port.await_readback.call_args.args[
            0
        ]
        return CalendarCaptureGrant(slot, self.port, witness, self.clock)

    def _guarded(self, grant):
        return witnessed_calendar_dispatch(
            grant,
            actor_id="django-user:17",
            writer_pid=19,
            intent_sha256=BINDING.intent_sha256,
            check_writer=Mock(),
        )

    def _writer_db(self):
        db = MagicMock(
            vendor="postgresql", in_atomic_block=True, commit_on_exit=True, needs_rollback=False
        )
        db.connection.info.backend_pid = 19
        db.run_on_commit = []
        db.on_commit.side_effect = lambda fn: db.run_on_commit.append((set(), fn, False))
        cursor = db.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(19, "123", "db", 23, False, "off")]
        return db

    def test_wrong_calendar_primary_blocks_before_debit(self) -> None:
        from apps.data_center import calendar_publication_operations_composition as assembly

        request = Mock(headers={"X-Calendar-Intent": BINDING.intent_sha256})
        request.resolver_match.view_name = "api_data_center:dc-calendar-capture"
        grant = self._grant()
        resolve = Mock(return_value=grant)
        db = self._writer_db()
        cursor = db.cursor.return_value.__enter__.return_value
        (row,) = cursor.fetchall.return_value
        with (
            patch.object(assembly, "calendar_worker_controller", return_value=resolve),
            patch.object(assembly, "connections", {"default": db}),
        ):
            for change, result in (
                ("cluster", [(19, "456", "db", 23, False, "off")]),
                ("database", [(19, "123", "other", 23, False, "off")]),
                ("oid", [(19, "123", "db", 24, False, "off")]),
                ("pid", [(20, *row[1:])]),
                ("standby", [(*row[:4], True, "off")]),
                ("read only", [(*row[:5], "on")]),
                ("lossy", [(*row[:3], 23.0, False, "off")]),
                ("boolean", [(*row[:4], 0, "off")]),
                ("missing", []),
                ("ambiguous", [row, row]),
                ("truncated", [row[:-1]]),
                ("permissions", DatabaseError("permission denied")),
            ):
                cursor.fetchall.side_effect = [result]
                with self.subTest(change=change), self.assertRaises(DataFetchError) as error:
                    flow = assembly._controller_dispatch(request, grant.slot.actor_id)
                    self.send(calendar_dispatch=flow)
                self.assertEqual(error.exception.code, "CALENDAR_DISPATCH_UNVERIFIED")
        self.port.bind_once.assert_not_called()
        self.transport.request_provider_response.assert_not_called()

    def test_original_capture_passes_locked_publisher_and_writer_to_intent_owner(self) -> None:
        from apps.data_center import calendar_publication_operations_composition as assembly

        grant = self._grant()
        resolve = Mock(return_value=grant)
        request = Mock(headers={"X-Calendar-Intent": BINDING.intent_sha256})
        request.resolver_match.view_name = "api_data_center:dc-calendar-capture"
        db = self._writer_db()
        lock = self.enterContext(patch.object(assembly, "locked_calendar_publisher_for_request"))
        principal = lock.return_value.__enter__.return_value
        principal.actor_id = grant.slot.actor_id
        principal.assert_live = Mock()
        self.enterContext(patch.object(assembly, "connections", {"default": db}))
        self.enterContext(
            patch.object(assembly, "calendar_worker_controller", return_value=resolve)
        )
        build = self.enterContext(patch.object(assembly, "compose_calendar_snapshot_capture"))
        intent = assembly.CaptureExchangeCalendarSnapshotIntent("SSE", DAY, DAY)

        def capture(command):
            flow = build.call_args.kwargs["calendar_dispatch"]
            self.send(calendar_dispatch=flow)
            snapshot = self.snapshot()
            flow.inserted(snapshot, (self.audit(),))
            callback = flow.after_commit(snapshot.reference())
            self.port.await_readback.assert_not_called()
            lock.return_value.__exit__.side_effect = lambda *args: callback()
            return assembly.CapturedExchangeCalendarSnapshot(
                snapshot.reference(), snapshot.first_seen_at, snapshot.recorded_at, None
            )

        build.return_value.execute.side_effect = capture
        actual = assembly.capture_exchange_calendar_snapshot(request, intent)
        resolve.assert_called_once_with(
            actor_id=principal.actor_id, writer_pid=19, intent_sha256=BINDING.intent_sha256
        )
        principal.assert_live.assert_called_once()
        self.port.bind_once.assert_called_once_with(grant.witness.reopen_debit.return_value.key)
        grant.witness.reopen_pending.assert_called_once_with(
            grant.witness.reopen_debit.return_value
        )
        notice = self.port.await_readback.call_args.args[0]
        self.assertEqual(notice.snapshot, actual.snapshot_reference)
        self.assertEqual(actual.delivery_sha256, calendar_delivery_digest(notice))
        for other in (
            replace(notice, key=replace(notice.key, request_id=uuid4())),
            replace(
                notice, key=replace(notice.key, binding=replace(BINDING, intent_sha256="7" * 64))
            ),
            replace(notice, body_sha256="f" * 64),
            replace(notice, snapshot=replace(notice.snapshot, snapshot_id=str(uuid4()))),
        ):
            self.assertNotEqual(calendar_delivery_digest(other), actual.delivery_sha256)
        db.cursor.assert_called_once_with()

    def test_calendar_transaction_cannot_be_reopened_between_probe_and_debit(self) -> None:
        from apps.data_center import calendar_publication_operations_composition as assembly

        grant = self._grant()
        request = Mock(headers={"X-Calendar-Intent": BINDING.intent_sha256})
        request.resolver_match.view_name = "api_data_center:dc-calendar-capture"
        db = self._writer_db()
        with (
            patch.object(
                assembly, "calendar_worker_controller", return_value=Mock(return_value=grant)
            ),
            patch.object(assembly, "connections", {"default": db}),
        ):
            flow = assembly._controller_dispatch(request, grant.slot.actor_id)
            db.run_on_commit.clear()
            with self.assertRaises(DataFetchError):
                self.send(calendar_dispatch=flow)
        grant.witness.reopen_unused.assert_called_once_with(grant.slot)
        self.port.bind_once.assert_not_called()
        self.transport.request_provider_response.assert_not_called()

    def test_independent_authority_cannot_redirect_the_calendar_writer(self) -> None:
        grant = self._grant()
        grant.witness.reopen_unused.return_value = replace(
            grant.slot, writer_target=replace(grant.slot.writer_target, database_oid=24)
        )
        with self.assertRaises(DataFetchError):
            self.send(calendar_dispatch=self._guarded(grant))
        self.port.bind_once.assert_not_called()
        self.transport.request_provider_response.assert_not_called()

    def test_workbench_request_cannot_select_a_controller_slot(self) -> None:
        from apps.data_center import calendar_publication_operations_composition as assembly

        request = Mock(headers={"X-Calendar-Intent": BINDING.intent_sha256})
        request.resolver_match.view_name = "api_data_center:dc-calendar-workbench-prepare"
        db = Mock(vendor="postgresql")
        db.connection.info.backend_pid = 19
        resolve = Mock(return_value=self._grant())
        with (
            patch.object(assembly, "calendar_worker_controller", return_value=resolve),
            patch.object(assembly, "connections", {"default": db}),
            self.assertRaises(DataFetchError),
        ):
            assembly._controller_dispatch(request, "django-user:17")
        resolve.assert_not_called()

    def test_resolver_cannot_replace_the_authorized_writer(self) -> None:
        from apps.data_center import calendar_publication_operations_composition as assembly

        grant = self._grant()
        request = Mock(headers={"X-Calendar-Intent": BINDING.intent_sha256})
        request.resolver_match.view_name = "api_data_center:dc-calendar-capture"
        intent = assembly.CaptureExchangeCalendarSnapshotIntent("SSE", DAY, DAY)
        lock = self.enterContext(patch.object(assembly, "locked_calendar_publisher_for_request"))
        principal = lock.return_value.__enter__.return_value
        principal.actor_id = grant.slot.actor_id
        principal.assert_live = Mock()
        build = self.enterContext(patch.object(assembly, "compose_calendar_snapshot_capture"))
        for change in ("wrapper", "driver", "pid", "numeric"):
            db = self._writer_db()
            databases = {"default": db}

            def resolve(*, change=change, databases=databases, db=db, **kwargs):
                if change == "wrapper":
                    databases["default"] = Mock(vendor="postgresql", connection=db.connection)
                elif change == "driver":
                    db.connection = Mock(info=SimpleNamespace(backend_pid=19))
                else:
                    db.connection.info.backend_pid = 19.0 if change == "numeric" else 20
                return grant

            with (
                self.subTest(change=change),
                patch.object(assembly, "calendar_worker_controller", return_value=resolve),
                patch.object(assembly, "connections", databases),
                self.assertRaises(DataFetchError),
            ):
                assembly.capture_exchange_calendar_snapshot(request, intent)
        build.assert_not_called()
        self.port.bind_once.assert_not_called()

    def test_writer_is_rechecked_after_independent_read_before_cas(self) -> None:
        grant = self._grant()
        check = Mock(side_effect=DataFetchError("writer changed"))
        flow = witnessed_calendar_dispatch(
            grant,
            actor_id="django-user:17",
            writer_pid=19,
            intent_sha256=BINDING.intent_sha256,
            check_writer=check,
        )
        with self.assertRaises(DataFetchError):
            self.send(calendar_dispatch=flow)
        grant.witness.reopen_unused.assert_called_once_with(grant.slot)
        self.port.bind_once.assert_not_called()

    def test_independent_slot_pid_must_be_an_integer(self) -> None:
        grant = self._grant()
        grant.witness.reopen_unused.return_value = replace(grant.slot, writer_pid=19.0)
        with self.assertRaises(DataFetchError):
            self.send(calendar_dispatch=self._guarded(grant))
        self.port.bind_once.assert_not_called()

    def test_missing_or_reused_independent_slot_blocks_before_owner_cas(self) -> None:
        grant = self._grant()
        for bad in (
            replace(grant, witness=None),
            replace(grant, witness=self.port),
            replace(grant, slot=replace(grant.slot, actor_id="other")),
            replace(grant, slot=replace(grant.slot, writer_pid=20)),
        ):
            with self.assertRaises(DataFetchError):
                self._guarded(bad)
        grant.witness.reopen_unused.return_value = None
        with self.assertRaises(DataFetchError):
            self.send(calendar_dispatch=self._guarded(grant))
        self.port.bind_once.assert_not_called()
        self.transport.request_provider_response.assert_not_called()

    def test_unwitnessed_or_rewound_debit_never_reaches_transport(self) -> None:
        grant = self._grant()
        debit = grant.witness.reopen_debit.return_value
        for observations in (
            [None],
            [replace(debit, head_sha256=grant.slot.head_sha256)],
            [replace(debit, key=replace(debit.key, request_id=uuid4()))],
            [replace(debit, slot=replace(grant.slot, writer_pid=19.0))],
            [debit, replace(debit, slot=replace(grant.slot, writer_pid=19.0))],
            [debit, replace(debit, head_sha256="6" * 64)],
        ):
            grant.witness.reopen_debit.side_effect = observations
            with self.assertRaises(DataFetchError):
                self.send(calendar_dispatch=self._guarded(grant))
        self.transport.request_provider_response.assert_not_called()
        self.port.await_readback.assert_not_called()

    def test_lost_cas_reply_does_not_retry_and_new_dispatch_rechecks_slot(self) -> None:
        grant = self._grant()
        self.port.bind_once.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.send(calendar_dispatch=self._guarded(grant))
        grant.witness.reopen_unused.return_value = None
        with self.assertRaises(DataFetchError):
            self.send(calendar_dispatch=self._guarded(grant))
        self.port.bind_once.assert_called_once()
        self.transport.request_provider_response.assert_not_called()

    def test_missing_independent_commit_notice_stays_unconfirmed(self) -> None:
        grant = self._grant()
        flow = self._guarded(grant)
        self.send(calendar_dispatch=flow)
        snapshot = self.snapshot()
        flow.inserted(snapshot, (self.audit(),))
        hook = flow.after_commit(snapshot.reference())
        grant.witness.reopen_pending.side_effect = None
        grant.witness.reopen_pending.return_value = None
        for check in (flow.require_notified, hook, flow.require_notified, hook):
            with self.assertRaises(DataFetchError):
                check()
        self.port.await_readback.assert_called_once()

    def test_sdk_threads_service_uuid_before_single_attempt(self) -> None:
        def check(*args: object, **kwargs: object):
            self.port.bind_once.assert_called_once()
            key = self.port.bind_once.call_args.args[0]
            self.assertEqual(key.request_id, self.uid)
            self.assertEqual(kwargs["request_id"], self.uid)
            self.assertEqual(key.binding, BINDING)
            self.assertEqual(kwargs["attempt"], 1)
            self.assertIsNone(kwargs["egress_id"])
            return self.result, self.capture

        self.transport.request_provider_response.side_effect = check
        with patch(
            "apps.data_center.infrastructure.tushare_client.build_tushare_response_evidence",
            side_effect=LookupError("stop after capture"),
        ):
            with self.assertRaises(LookupError):
                self.client.trade_cal(fields=FIELDS, **PARAMS)
        self.assertEqual(self.writer.record.call_args.kwargs["request_id"], self.uid)
        self.assertEqual(self.transport.request_provider_response.call_count, 1)
        self.port.await_readback.assert_not_called()

    def test_only_commit_callback_can_forward_insert(self) -> None:
        self.assertIs(self.send(), self.capture)
        snap = self.snapshot()
        self.serial.inserted(snap, (self.audit(),))
        hook = self.serial.after_commit(snap.reference())
        self.port.await_readback.assert_not_called()
        hook()
        record = self.port.await_readback.call_args.args[0]
        self.assertEqual(
            (record.key.request_id, record.snapshot.snapshot_id), (self.uid, snap.snapshot_id)
        )
        self.assertEqual(record.body_sha256, DIGEST)
        with self.assertRaises(DataFetchError):
            hook()

    def test_wrong_api_or_venue_never_reaches_transport(self) -> None:
        for api, exchange in (("daily", "SSE"), ("trade_cal", "SZSE")):
            with self.assertRaises(DataFetchError):
                self.client.query(api, fields=FIELDS, **{**PARAMS, "exchange": exchange})
        self.transport.request_provider_response.assert_not_called()

    def test_route_shape_and_attempt_cap(self) -> None:
        for route in (
            replace(self.route, rule_id=4),
            replace(self.route, candidates=(None, 4)),
            replace(self.route, reason="matched_rule"),
            replace(self.route, matched_domain=HOST),
        ):
            self.route_probe.return_value = route
            with self.assertRaises(DataFetchError):
                self.send(calendar_dispatch=CalendarDispatch(BINDING, self.port, self.clock))
        self.route_probe.return_value = self.route
        for change in (
            {"method": "GET"},
            {"params": {}},
            {"max_attempts": 2},
            {"json_body": {}},
            {
                "json_body": {
                    "api_name": "trade_cal",
                    "params": {**PARAMS, "is_open": "1"},
                    "fields": FIELDS,
                    "token": uuid4().hex,
                }
            },
        ):
            with self.assertRaises(DataFetchError):
                self.send(
                    calendar_dispatch=CalendarDispatch(BINDING, self.port, self.clock), **change
                )
        self.transport.request_provider_response.assert_not_called()

    def test_invalid_uuid_writer_and_missing_ack(self) -> None:
        for invalid in (UUID(int=0), UUID(int=5, version=1)):
            with (
                patch.object(service, "uuid4", return_value=invalid),
                self.assertRaises(DataFetchError),
            ):
                self.send(calendar_dispatch=CalendarDispatch(BINDING, self.port, self.clock))
        with patch.object(service, "_audit_writer", None), self.assertRaises(DataFetchError):
            self.send(calendar_dispatch=CalendarDispatch(BINDING, self.port, self.clock))
        self.port.bind_once.side_effect = None
        self.port.bind_once.return_value = None
        with self.assertRaises(DataFetchError):
            self.send()
        self.transport.request_provider_response.assert_not_called()

    def test_revoke_and_clock_rollback_before_attempt(self) -> None:
        self.clock.side_effect = [NOW, NOW - timedelta(microseconds=1)]
        with self.assertRaises(DataFetchError):
            self.send()
        self.clock.side_effect = None
        self.port.reopen.side_effect = None
        self.port.reopen.return_value = None
        with self.assertRaises(DataFetchError):
            self.send(calendar_dispatch=CalendarDispatch(BINDING, self.port, self.clock))
        self.transport.request_provider_response.assert_not_called()

    def test_failure_burns_attempt(self) -> None:
        self.transport.request_provider_response.return_value = (
            service.EgressTransportResult("failed", retryable=True),
            None,
        )
        for _ in range(2):
            with self.assertRaises(DataFetchError):
                self.send()
        self.writer.record.assert_called_once()
        self.transport.request_provider_response.assert_called_once()
        self.port.await_readback.assert_not_called()

    def test_mismatch_or_missing_audit(self) -> None:
        row = self.audit()
        for rows in (
            (),
            (row, row),
            (replace(row, request_id=uuid4()),),
            (replace(row, created_at=NOW + timedelta(microseconds=1)),),
            (replace(row, created_at=NOW - timedelta(microseconds=1)),),
            (replace(row, attempt=2),),
            (replace(row, egress_id=1),),
            (replace(row, target_host="other.invalid"),),
        ):
            flow = CalendarDispatch(BINDING, self.port, self.clock)
            self.send(calendar_dispatch=flow)
            with self.assertRaises(DataFetchError):
                flow.inserted(self.snapshot(), rows)
        self.port.await_readback.assert_not_called()

    def test_bad_raw_or_commit_binding(self) -> None:
        for change in (
            {"transport": "direct"},
            {"body_sha256": "c" * 64, "retained_content_sha256": "c" * 64},
            {"dataset_key": "another"},
        ):
            flow = CalendarDispatch(BINDING, self.port, self.clock)
            self.send(calendar_dispatch=flow)
            with self.assertRaises(DataFetchError):
                flow.inserted(self.snapshot(**change), (self.audit(),))
        self.send()
        self.serial.inserted(self.snapshot(), (self.audit(),))
        with self.assertRaises(DataFetchError):
            self.serial.after_commit(self.snapshot().reference())
        self.port.await_readback.assert_not_called()

    def test_ordinary_capture_unchanged(self) -> None:
        with patch.object(service, "_audit_writer", None):
            self.assertIs(self.send(calendar_dispatch=None, max_attempts=2), self.capture)
        self.port.bind_once.assert_not_called()

    def test_sdk_roundtrip_through_real_retention_and_parser(self) -> None:
        for venue in ("SSE", "SZSE"):
            with self.subTest(venue=venue):
                raw = Mock()
                raw.save.side_effect = lambda payload: payload
                raw.get_by_hash.side_effect = lambda digest, raw=raw: (
                    raw.save.call_args.args[0]
                    if raw.save.call_args.args[0].payload_hash == digest
                    else None
                )
                retainer = RetainProviderResponsePayloadUseCase(raw)
                flow = CalendarDispatch(replace(BINDING, exchange=venue), self.port, self.clock)
                client = _RoutedSdkClient(
                    sdk_client=Mock(),
                    token=uuid4().hex,
                    http_url=URL,
                    provider_id=7,
                    dataset_key=DATASET,
                    deployment_region="unknown",
                    legacy_bypass_url=URL,
                    provider_response_handler=retainer.execute,
                    provider_capture_max_attempts=1,
                    calendar_dispatch=flow,
                )
                source = TushareExchangeCalendarSource(client, raw, dataset_key=DATASET)
                body = BODY.replace(b"SSE", venue.encode("ascii"))
                capture = ProviderResponseCapture(
                    body,
                    json.loads(body),
                    sha256(body).hexdigest(),
                    len(body),
                    NOW,
                    200,
                    "application/json",
                    ProviderResponseTransport.EGRESS,
                )
                self.transport.request_provider_response.return_value = (self.result, capture)
                with patch.object(service, "uuid4", return_value=uuid4()):
                    candidate = source.fetch_candidate(venue, DAY, DAY)
                snap = make_exchange_calendar_snapshot(
                    candidate, snapshot_id=str(uuid4()), recorded_at=NOW
                )
                self.assertEqual(candidate.raw_reference.body_sha256, capture.body_sha256)
                self.assertEqual(candidate.first_seen_at, NOW)
                self.assertEqual(
                    flow.request_id(), self.port.bind_once.call_args.args[0].request_id
                )
                values = self.writer.record.call_args.kwargs.copy()
                del values["latency_ms"]
                row = CalendarAudit(**values, created_at=NOW)
                flow.inserted(snap, (row,))
                flow.after_commit(snap.reference())()
                pending = self.port.await_readback.call_args.args[0]
                self.assertEqual(
                    pending.snapshot.raw_payload_id, raw.save.call_args.args[0].payload_id
                )
                self.assertEqual(
                    pending.key.request_id, self.writer.record.call_args.kwargs["request_id"]
                )
                self.assertEqual(pending.snapshot.exchange, venue)
                raw.save.assert_called_once()
                raw.get_by_hash.assert_called_once()
        self.assertEqual(self.transport.request_provider_response.call_count, 2)
        self.assertEqual(
            len({call.args[0].key.request_id for call in self.port.await_readback.call_args_list}),
            2,
        )

    def test_commit_authority_drift_never_forwards(self) -> None:
        self.send()
        snap = self.snapshot()
        self.serial.inserted(snap, (self.audit(),))
        hook = self.serial.after_commit(snap.reference())
        self.port.await_readback.assert_not_called()
        self.port.reopen.side_effect = lambda key: replace(key, request_id=uuid4())
        with self.assertRaises(DataFetchError):
            hook()
        self.port.await_readback.assert_not_called()

    def test_clock_window_or_scope_mismatch(self) -> None:
        for bad in (NOW - timedelta(hours=1), NOW + timedelta(hours=4), NOW + timedelta(days=1)):
            with self.assertRaises(DataFetchError):
                self.send(
                    calendar_dispatch=CalendarDispatch(BINDING, self.port, lambda bad=bad: bad)
                )
        with self.assertRaises(DataFetchError):
            self.serial.require_scope("SSE", DAY, DAY + timedelta(days=1))
        with self.assertRaises(DataFetchError):
            self.send(
                calendar_dispatch=CalendarDispatch(
                    replace(BINDING, context=replace(CTX, provider_id=9)), self.port, self.clock
                )
            )
        self.transport.request_provider_response.assert_not_called()

    def test_response_drift(self) -> None:
        for changed in (
            replace(self.capture, response_completed_at=NOW - timedelta(microseconds=1)),
            replace(self.capture, transport=ProviderResponseTransport.DIRECT),
        ):
            self.transport.request_provider_response.return_value = (self.result, changed)
            with self.assertRaises(DataFetchError):
                self.send(calendar_dispatch=CalendarDispatch(BINDING, self.port, self.clock))
        self.port.await_readback.assert_not_called()

    def _exercise_http(self, mode: str) -> None:
        state = Mock()
        state.shared_state_unavailable.return_value = False
        state.circuit_open.return_value = False
        state.acquire.return_value = True
        terminal = Mock(side_effect=requests.Timeout("offline control"))
        clock = self.clock

        def resolve(*args: object, **kwargs: object) -> tuple[str, ...]:
            if mode == "revoke":
                self.port.reopen.side_effect = lambda key: None
            if mode == "closed":
                clock.return_value = NOW + timedelta(hours=4)
            if mode == "reverse":
                clock.return_value = NOW - timedelta(microseconds=1)
            if mode == "different":
                self.port.reopen.side_effect = lambda key: replace(key, request_id=uuid4())
            if mode == "remove":
                service._audit_writer = None
            if mode == "replace":
                service._audit_writer = Mock()
            if mode == "transaction":
                self.writer.prepare_calendar.return_value.assert_current.side_effect = (
                    DataFetchError("lost transaction")
                )
            return ("93.184.216.34",)

        original = requests.Session.prepare_request

        def prepare(
            session: requests.Session, request: requests.Request
        ) -> requests.PreparedRequest:
            prepared = original(session, request)
            if mode == "body":
                prepared.body = prepared.body.replace(b"SSE", b"XXX")
            if mode == "path":
                prepared.url += "/other"
            if mode == "method":
                prepared.method = "GET"
            if mode == "header":
                prepared.headers["X-API-Key"] = uuid4().hex
            if mode == "late_body":

                def change(key):
                    prepared.body = prepared.body.replace(b"SSE", b"XXX")
                    return key

                self.port.reopen.side_effect = change
            if mode == "late_writer":

                def drop():
                    if self.writer.prepare_calendar.return_value.assert_current.call_count >= 2:
                        service._audit_writer = None
                    return NOW

                self.clock.side_effect = drop
            if mode == "record":
                self.writer.record = Mock()
            return prepared

        with (
            patch.object(egress_target, "_resolve_hostname", side_effect=resolve) as resolver,
            patch.object(egress_transport, "_shared_state", state),
            patch.object(requests.Session, "prepare_request", prepare),
            patch.object(requests.adapters.HTTPAdapter, "send", terminal),
            patch.object(service, "_transport", egress_transport.EgressHttpTransport()),
            patch.object(service, "_audit_writer", self.writer),
        ):
            for _ in range(2):
                with self.assertRaises(DataFetchError):
                    self.send()
        resolver.assert_called_once()
        self.port.bind_once.assert_called_once()
        self.port.await_readback.assert_not_called()
        self.assertEqual(terminal.call_count, int(mode == "control"))
        state.release.assert_called_once()

    def test_http_valid_control_only_once(self) -> None:
        self._exercise_http("control")

    def test_dns_revoked(self) -> None:
        self._exercise_http("revoke")

    def test_dns_window_closed(self) -> None:
        self._exercise_http("closed")

    def test_dns_writer_dropped(self) -> None:
        self._exercise_http("remove")

    def test_dns_replacement_writer(self) -> None:
        self._exercise_http("replace")

    def test_dns_transaction_changed(self) -> None:
        self._exercise_http("transaction")

    def test_dns_swapped_claim(self) -> None:
        self._exercise_http("different")

    def test_dns_time_backwards(self) -> None:
        self._exercise_http("reverse")

    def test_prepared_body_changed(self) -> None:
        self._exercise_http("body")

    def test_prepared_header_changed(self) -> None:
        self._exercise_http("header")

    def test_prepared_url_changed(self) -> None:
        self._exercise_http("path")

    def test_prepared_method_changed(self) -> None:
        self._exercise_http("method")

    def test_duplicate_ownership(self) -> None:
        with self.assertRaises(EgressRoutingError):
            self.send(dispatch=object())
        self.route_probe.assert_not_called()
        self.port.bind_once.assert_not_called()

    def test_sdk_exact_response_via_pinned_adapter(self) -> None:
        raw = Mock()
        raw.save.side_effect = lambda payload: payload
        raw.get_by_hash.side_effect = lambda digest: raw.save.call_args.args[0]
        client = _RoutedSdkClient(
            sdk_client=Mock(),
            token=uuid4().hex,
            http_url=URL,
            provider_id=7,
            dataset_key=DATASET,
            deployment_region="unknown",
            legacy_bypass_url=URL,
            provider_response_handler=RetainProviderResponsePayloadUseCase(raw).execute,
            provider_capture_max_attempts=1,
            calendar_dispatch=self.serial,
        )
        source = TushareExchangeCalendarSource(client, raw, dataset_key=DATASET)
        state = Mock(shared_state_unavailable=lambda: False, circuit_open=lambda key: False)
        state.acquire.return_value = True
        reply = requests.Response()
        reply.status_code = 200
        reply.headers["Content-Type"] = "application/json"
        reply.raw = SimpleNamespace(
            stream=lambda *a, **kw: iter((BODY[:14], BODY[14:])), close=lambda: None
        )
        with (
            patch.object(egress_target, "_resolve_hostname", return_value=("93.184.216.34",)),
            patch.object(egress_transport, "_shared_state", state),
            patch.object(requests.adapters.HTTPAdapter, "send", return_value=reply) as adapter,
            patch.object(
                provider_response_capture, "datetime", SimpleNamespace(now=lambda tz: NOW)
            ),
            patch.object(service, "_transport", egress_transport.EgressHttpTransport()),
        ):
            candidate = source.fetch_candidate("SSE", DAY, DAY)
        adapter.assert_called_once()
        self.assertEqual(self.writer.record.call_args.kwargs["request_id"], self.uid)
        self.assertEqual(self.port.bind_once.call_args.args[0].request_id, self.uid)
        self.assertEqual(candidate.raw_reference.body_sha256, DIGEST)
        self.assertEqual(candidate.first_seen_at, NOW)
        self.assertEqual(self.serial.request_id(), self.uid)
        self.port.await_readback.assert_not_called()

    def test_response_with_no_handoff_is_rejected(self) -> None:
        method = self.transport.request_calendar_response
        method.side_effect = None
        method.return_value = (self.result, self.capture)
        with self.assertRaises(DataFetchError):
            self.send()
        call = method.call_args.kwargs
        with self.assertRaises(DataFetchError):
            call["handoff"].verify(
                self.uid, "POST", URL, json.dumps(call["json_body"]).encode(), None
            )
        self.port.await_readback.assert_not_called()

    def test_changed_uuid_on_handoff_never_dispatched(self) -> None:
        def substitute(*args: object, **kwargs: object):
            kwargs["handoff"].verify(
                uuid4(), "POST", URL, json.dumps(kwargs["json_body"]).encode(), None
            )
            self.fail("wrong UUID passed the calendar handoff")

        self.transport.request_calendar_response.side_effect = substitute
        with self.assertRaises(DataFetchError):
            self.send()
        self.port.bind_once.assert_called_once()
        self.transport.request_provider_response.assert_not_called()

    def test_calendar_writer_requires_the_original_live_transaction(self) -> None:
        from psycopg import Connection, ConnectionInfo
        from psycopg.pq import TransactionStatus

        from apps.data_center.infrastructure import egress_repositories as repos

        driver = Mock(spec_set=Connection)
        driver.closed = False
        driver.broken = False
        driver.autocommit = False
        driver.read_only = None
        driver.info = Mock(spec_set=ConnectionInfo)
        driver.info.transaction_status = TransactionStatus.INTRANS
        db = Mock(
            alias="default",
            vendor="postgresql",
            in_atomic_block=True,
            commit_on_exit=True,
            run_on_commit=[],
            needs_rollback=False,
            closed_in_transaction=False,
            connection=driver,
            atomic_blocks=[object(), object()],
        )
        db.get_autocommit.return_value = False
        db.on_commit.side_effect = lambda marker: db.run_on_commit.append((set(), marker, False))
        with (
            patch.object(repos.router, "db_for_read", return_value="default"),
            patch.object(repos.router, "db_for_write", return_value="default"),
            patch.object(repos.transaction, "get_connection", return_value=db),
        ):
            fence = repos.EgressAuditRepository().prepare_calendar()
            fence.assert_current()
            for obj, key, bad in (
                (db, "atomic_blocks", [object(), db.atomic_blocks[-1]]),
                (db, "atomic_blocks", [db.atomic_blocks[0], object()]),
                (db, "connection", Mock(spec=Connection)),
                (db, "needs_rollback", True),
                (db, "closed_in_transaction", True),
                (db, "in_atomic_block", False),
                (db, "commit_on_exit", False),
                (db, "commit_on_exit", 1),
                (db, "commit_on_exit", None),
                (driver, "autocommit", True),
                (driver, "read_only", True),
                (driver, "closed", True),
                (driver.info, "transaction_status", TransactionStatus.IDLE),
                (driver.info, "transaction_status", TransactionStatus.INERROR),
                (driver.info, "transaction_status", None),
            ):
                with (
                    self.subTest(field=key),
                    patch.object(obj, key, bad),
                    self.assertRaises(DataFetchError),
                ):
                    fence.assert_current()
            db.cursor.assert_not_called()

    def test_final_authority_read_cannot_change_bytes(self) -> None:
        self._exercise_http("late_body")

    def test_final_clock_cannot_drop_writer(self) -> None:
        self._exercise_http("late_writer")

    def test_writer_method_replaced(self) -> None:
        self._exercise_http("record")

    def test_django_calendar_transaction_ownership(self) -> None:
        """Django's Atomic may be nested or reused, even with autocommit already off."""
        from django.db import transaction
        from django.db.backends.postgresql.base import DatabaseWrapper
        from psycopg import Connection, ConnectionInfo
        from psycopg.pq import TransactionStatus

        from apps.data_center import calendar_snapshot_capture_composition as assembly
        from apps.data_center.infrastructure import egress_repositories as repos

        driver = Mock(spec_set=Connection)
        driver.closed = driver.broken = False
        driver.read_only = None
        driver.info = Mock(spec_set=ConnectionInfo)
        driver.info.transaction_status = TransactionStatus.INTRANS
        db = DatabaseWrapper(
            {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": "fixture",
                "OPTIONS": {},
                "TIME_ZONE": None,
            },
            alias="default",
        )
        db.connection = driver
        db.connect = Mock(side_effect=AssertionError("no database connection"))
        # The standalone wrapper may use only its preinstalled, offline driver.
        db.ensure_connection = Mock(side_effect=lambda: self.assertIs(db.connection, driver))
        db._savepoint = Mock()
        db._savepoint_commit = Mock()
        db._savepoint_rollback = Mock()
        self.enterContext(patch.object(transaction, "get_connection", return_value=db))
        self.enterContext(patch.object(assembly, "connections", {"default": db}))
        for action in ("db_for_read", "db_for_write"):
            self.enterContext(patch.object(repos.router, action, return_value="default"))
        selection = self.enterContext(
            patch.object(assembly, "SelectCalendarCaptureConfigurationUseCase")
        )
        catalog = Mock()
        catalog.provider_id = 7
        catalog.dataset.value = DATASET
        selection.return_value.execute.return_value = catalog
        self.enterContext(patch.object(assembly, "get_secrets", return_value=Mock()))
        self.enterContext(patch.object(assembly, "_verify_provider_matches_central"))
        self.enterContext(patch.object(assembly, "create_tushare_pro_client", return_value=Mock()))
        workflow = self.enterContext(
            patch.object(assembly, "CaptureExchangeCalendarSnapshotUseCase")
        )
        intent = assembly.CaptureExchangeCalendarSnapshotIntent("SSE", DAY, DAY)
        repository = repos.EgressAuditRepository()

        class ReachedCapture(RuntimeError):
            pass

        workflow.return_value.execute.side_effect = ReachedCapture

        def assemble() -> assembly.CalendarSnapshotCaptureComposition:
            return assembly.compose_calendar_snapshot_capture(
                known_at=NOW, configuration_repository=Mock(), calendar_dispatch=self.serial
            )

        db.autocommit = driver.autocommit = False
        with transaction.atomic(using="default"):
            with transaction.atomic(using="default"):
                self.assertIs(db.commit_on_exit, False)
                with self.subTest("manual writer"), self.assertRaises(DataFetchError):
                    repository.prepare_calendar()
                with (
                    self.subTest("manual assembly"),
                    self.assertRaises(assembly.CalendarCaptureConfigurationError),
                ):
                    assemble()
        with self.subTest("manual selection"):
            selection.assert_not_called()
        db.autocommit = driver.autocommit = True
        outer = transaction.atomic(using="default")
        for rollback in (False, True):
            with outer:
                self.assertIs(db.commit_on_exit, True)
                ready = assemble()
                fence = repository.prepare_calendar()
                with transaction.atomic(using="default"):
                    repository.prepare_calendar().assert_current()
                    with self.subTest("valid nested"), self.assertRaises(ReachedCapture):
                        ready.execute(intent)
                with transaction.atomic(using="default"), patch.object(db, "commit_on_exit", False):
                    with (
                        self.subTest("manual execute"),
                        self.assertRaises(assembly.CalendarCaptureConfigurationError),
                    ):
                        ready.execute(intent)
                    with self.subTest("manual handoff"), self.assertRaises(DataFetchError):
                        fence.assert_current()
                with self.subTest("still in outer transaction"):
                    self.assertIs(db.in_atomic_block, True)
                    self.assertIs(db.commit_on_exit, True)
                if rollback:
                    transaction.set_rollback(True, using="default")
            with outer:
                self.assertIs(db.atomic_blocks[0], outer)
                with (
                    self.subTest("stale assembly", rollback=rollback),
                    self.assertRaises(assembly.CalendarCaptureConfigurationError),
                ):
                    ready.execute(intent)
                with (
                    self.subTest("stale writer", rollback=rollback),
                    self.assertRaises(DataFetchError),
                ):
                    fence.assert_current()
                with (
                    self.subTest("fresh assembly", rollback=rollback),
                    self.assertRaises(ReachedCapture),
                ):
                    assemble().execute(intent)
        db.autocommit = driver.autocommit = False
        with transaction.atomic(using="default"):
            ordinary = assembly.compose_calendar_snapshot_capture(
                known_at=NOW, configuration_repository=Mock()
            )
            with self.assertRaises(ReachedCapture):
                ordinary.execute(intent)
        driver.cursor.assert_not_called()
        self.port.bind_once.assert_not_called()

        db.autocommit = driver.autocommit = True
        state = Mock(shared_state_unavailable=lambda: False, circuit_open=lambda key: False)
        state.acquire.return_value = True

        def lose_commit(*args: object, **kwargs: object) -> tuple[str, ...]:
            db.commit_on_exit = False
            return ("93.184.216.34",)

        with (
            transaction.atomic(using="default"),
            patch.object(db, "commit_on_exit", True),
            patch.object(egress_target, "_resolve_hostname", side_effect=lose_commit) as resolve,
            patch.object(egress_transport, "_shared_state", state),
            patch.object(
                requests.adapters.HTTPAdapter, "send", side_effect=requests.Timeout("offline")
            ) as adapter,
            patch.object(service, "_transport", egress_transport.EgressHttpTransport()),
            patch.object(service, "_audit_writer", repository),
            patch.object(repository, "record"),
        ):
            with self.assertRaises(DataFetchError):
                self.send()
            resolve.assert_called_once()
            adapter.assert_not_called()
            self.port.bind_once.assert_called_once()
            self.port.await_readback.assert_not_called()
        driver.cursor.assert_not_called()
        db.connect.assert_not_called()
