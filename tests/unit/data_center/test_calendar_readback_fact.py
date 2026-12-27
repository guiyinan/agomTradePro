"""Pure calendar fact checks against a synthetic, independently held notification."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta, timezone
from hashlib import sha256
from unittest import TestCase
from uuid import UUID, uuid4

from apps.data_center.application.calendar_dispatch import (
    CalendarBinding,
    CalendarClaim,
    CalendarPendingReadback,
)
from apps.data_center.application.provider_response_payload import (
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.domain.egress_routing import EgressRequestContext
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
from apps.data_center.domain.raw_landing import RawPayload
from apps.data_center.infrastructure.calendar_readback_fact import verify_calendar_fact


class _Memory:
    payload: RawPayload

    def save(self, payload: RawPayload) -> RawPayload:
        self.payload = payload
        return payload


def _case(
    exchange: str = "SSE", *, body_exchange: str | None = None, offset_us: int = 0
) -> tuple[CalendarPendingReadback, dict[str, object], dict[str, object]]:
    start, end = date(2026, 10, 15), date(2026, 10, 16)
    ctx = EgressRequestContext(
        1, "data_center.exchange_calendar_snapshot", "https://calendar.example.test", "unknown"
    )
    binding = CalendarBinding(end, "a" * 64, "b" * 64, exchange, start, end, ctx)
    scope = exchange_calendar_request_scope_hash(exchange, start, end)
    done = datetime(2026, 10, 16, 11, 0, 0, 123456, tzinfo=UTC) + timedelta(microseconds=offset_us)
    later = done + timedelta(microseconds=1)
    fields = "exchange,cal_date,is_open,pretrade_date"
    request = {
        "api_name": "trade_cal",
        "fields": fields,
        "params": {"exchange": exchange, "start_date": "20261015", "end_date": "20261016"},
    }
    items = [
        [body_exchange or exchange, "20261016", 0, "20261015"],
        [exchange, "20261015", 1, "20261014"],
    ]
    response = {"code": 0, "data": {"fields": fields.split(","), "items": items}}
    body = (json.dumps(response) + "\n").encode()
    capture = ProviderResponseCapture(
        body,
        response,
        sha256(body).hexdigest(),
        len(body),
        done,
        200,
        "application/json",
        ProviderResponseTransport.EGRESS,
    )
    memory = _Memory()
    ref = RetainProviderResponsePayloadUseCase(memory).execute(
        capture,
        provider_name="tushare",
        dataset_key=ctx.dataset_key,
        api_name="trade_cal",
        request_params=request,
    )
    raw = asdict(memory.payload)
    raw.update(payload_id=UUID(ref.payload_id), run_id=None, batch_id=None)
    source = ExchangeCalendarRawReference(
        ref.payload_id,
        ref.payload_hash,
        ref.record_digest,
        ref.body_sha256,
        ref.retained_content_sha256,
        scope,
        True,
        done,
        "tushare",
        ctx.dataset_key,
        "egress",
    )
    days = (
        ExchangeCalendarDay(exchange, start, True, date(2026, 10, 14)),
        ExchangeCalendarDay(exchange, end, False, start),
    )
    candidate = ExchangeCalendarSnapshotCandidate(
        exchange, start, end, days, "tushare", source, done, None
    )
    snapshot_id = uuid4()
    fact = make_exchange_calendar_snapshot(
        candidate, snapshot_id=str(snapshot_id), recorded_at=later
    )
    record = CalendarPendingReadback(
        CalendarClaim(binding, uuid4(), scope), fact.reference(), ref.body_sha256, done, done, later
    )
    snapshot: dict[str, object] = {
        "snapshot_id": snapshot_id,
        "raw_payload_id": raw["payload_id"],
        "raw_payload_hash": ref.payload_hash,
        "exchange": exchange,
        "coverage_start": start,
        "coverage_end": end,
        "days": [day.to_payload() for day in days],
        "provider_name": "tushare",
        "raw_reference": source.to_payload(),
        "content_hash": fact.content_hash,
        "first_seen_at": done,
        "recorded_at": later,
        "source_published_at": None,
        "record_digest": fact.record_digest,
    }
    return record, snapshot, raw


class CalendarReadbackFactTests(TestCase):
    def test_exact_rows_both_exchanges_without_mutation(self) -> None:
        for exchange in ("SSE", "SZSE"):
            record, snapshot, raw = _case(exchange)
            before = deepcopy((snapshot, raw))
            verify_calendar_fact(record, snapshot=snapshot, raw=raw)
            self.assertEqual(before, (snapshot, raw))

    def test_reparse_even_when_raw_hashes_match_and_reject_crossed_rows(self) -> None:
        record, snapshot, raw = _case()
        other, second, payload = _case("SZSE")
        for notice, fact, source in (
            (record, second, raw),
            (other, second, raw),
            (record, second, payload),
            _case(body_exchange="SZSE"),
        ):
            with self.assertRaisesRegex(ValueError, "^Calendar fact mismatch$"):
                verify_calendar_fact(notice, snapshot=fact, raw=source)

    def test_entire_native_rows_and_exact_json(self) -> None:
        record, snapshot, raw = _case()
        for row in (snapshot, raw):
            for column in (*row, "unexpected"):
                with self.subTest(column=column), self.assertRaises(ValueError):
                    altered = row.copy()
                    if column in altered:
                        del altered[column]
                    else:
                        altered[column] = None
                    verify_calendar_fact(
                        record,
                        snapshot=altered if row is snapshot else snapshot,
                        raw=altered if row is raw else raw,
                    )
        days = snapshot["days"]
        ref = snapshot["raw_reference"]
        envelope = raw["payload"]
        assert isinstance(days, list) and isinstance(ref, dict) and isinstance(envelope, dict)
        for column, value in (
            ("days", days[:-1]),
            ("days", days[::-1]),
            ("days", [dict(days[0], is_open=1), days[1]]),
            ("days", [days[0], dict(days[1], previous_open_date="2026-10-14")]),
            ("raw_reference", dict(ref, original_body_retained=1)),
            ("raw_reference", dict(ref, response_completed_at="2026-10-16T11:00:00.1234567+00:00")),
            ("raw_reference", dict(ref, unexpected=None)),
            ("coverage_start", "2026-10-15"),
            ("snapshot_id", str(snapshot["snapshot_id"])),
            ("raw_payload_id", uuid4()),
            ("raw_payload_hash", "sha256:" + "f" * 64),
            ("record_digest", snapshot["content_hash"]),
            ("content_hash", snapshot["record_digest"]),
            ("first_seen_at", record.recorded_at),
            ("recorded_at", record.completed_at),
            ("recorded_at", record.recorded_at.astimezone(timezone(timedelta(hours=8)))),
            ("source_published_at", record.completed_at),
            ("provider_name", "other"),
        ):
            with self.subTest(column=column), self.assertRaises(ValueError):
                verify_calendar_fact(record, snapshot={**snapshot, column: value}, raw=raw)
        for column, value in (
            ("payload_id", str(raw["payload_id"])),
            ("fetched_at", record.recorded_at),
            ("redacted", 1),
            ("payload_size_bytes", float(len(envelope["retained_response_json"]))),
            ("payload", dict(envelope, retained_response_json="PRIVATE")),
            ("payload", dict(envelope, status_code=200.0)),
            ("request_params", {}),
            ("run_id", uuid4()),
            ("schema_fingerprint", raw["payload_hash"]),
        ):
            with (
                self.subTest(column=column),
                self.assertRaisesRegex(ValueError, "^Calendar fact mismatch$"),
            ):
                verify_calendar_fact(record, snapshot=snapshot, raw={**raw, column: value})

    def test_independent_notice_and_order(self) -> None:
        record, snapshot, raw = _case()
        key = record.key
        for altered in (
            replace(record, body_sha256="c" * 64),
            replace(record, key=replace(key, request_scope_sha256="0" * 64)),
            replace(record, key=replace(key, binding=replace(key.binding, exchange="SZSE"))),
            replace(record, key=replace(key, request_id=UUID(int=0))),
            replace(record, completed_at=record.recorded_at),
            replace(record, recorded_at=record.completed_at),
            replace(record, audited_at=record.recorded_at + timedelta(microseconds=1)),
            replace(record, audited_at=record.completed_at - timedelta(microseconds=1)),
            replace(
                record, snapshot=replace(record.snapshot, raw_record_digest="sha256:" + "9" * 64)
            ),
        ):
            with self.assertRaises(ValueError):
                verify_calendar_fact(altered, snapshot=snapshot, raw=raw)

    def test_native_database_types_not_just_equal_values(self) -> None:
        class OtherDate(date):
            pass

        class OtherID(UUID):
            pass

        record, snapshot, raw = _case()
        for name, substitute in (
            ("coverage_start", OtherDate(2026, 10, 15)),
            ("snapshot_id", OtherID(str(snapshot["snapshot_id"]))),
            ("raw_payload_id", OtherID(str(snapshot["raw_payload_id"]))),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                verify_calendar_fact(record, snapshot={**snapshot, name: substitute}, raw=raw)
        with self.assertRaises(ValueError):
            verify_calendar_fact(
                record,
                snapshot=snapshot,
                raw={**raw, "payload_id": OtherID(str(raw["payload_id"]))},
            )
