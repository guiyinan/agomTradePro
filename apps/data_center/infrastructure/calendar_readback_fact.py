"""Pure verification of one independently selected calendar snapshot and its raw row."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta, timezone
from uuid import NAMESPACE_URL, UUID, uuid5

from apps.data_center.application.calendar_dispatch import (
    CalendarBinding,
    CalendarClaim,
    CalendarPendingReadback,
)
from apps.data_center.application.provider_response_payload import (
    _SCHEMA,
    _canonical_sha256,
    _schema_shape,
)
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarRawReference,
    ExchangeCalendarSnapshotReference,
    make_exchange_calendar_snapshot,
)
from apps.data_center.domain.raw_landing import RawPayload
from apps.data_center.infrastructure.exchange_calendar_source_evidence import (
    candidate_from_retained_calendar_response,
)
from core.exceptions import DataFetchError


def verify_calendar_fact(
    record: CalendarPendingReadback,
    *,
    snapshot: Mapping[str, object],
    raw: Mapping[str, object],
) -> None:
    """Reopen both full native rows against an externally sealed notification.

    The caller must separately verify the claim, audit, commit and visibility.
    Neither table stores the egress UUID or establishes exclusive execution.
    """
    try:
        if (
            type(record) is not CalendarPendingReadback
            or type(record.key) is not CalendarClaim
            or type(record.key.binding) is not CalendarBinding
            or type(record.snapshot) is not ExchangeCalendarSnapshotReference
            or not isinstance(snapshot, Mapping)
            or not isinstance(raw, Mapping)
        ):
            raise ValueError
        snapshot = dict(snapshot)
        raw = dict(raw)
        binding = record.key.binding
        ref = record.snapshot
        binding.__post_init__()
        ref.__post_init__()
        snapshot_id = UUID(ref.snapshot_id)
        if (
            type(record.key.request_id) is not UUID
            or record.key.request_id.version != 4
            or snapshot_id.version != 4
            or record.key.request_id == snapshot_id
            or type(raw["payload_id"]) is not UUID
            or type(snapshot["snapshot_id"]) is not UUID
            or type(snapshot["raw_payload_id"]) is not UUID
            or type(snapshot["coverage_start"]) is not date
            or type(snapshot["coverage_end"]) is not date
            or (binding.exchange, binding.start, binding.end)
            != (ref.exchange, ref.coverage_start, ref.coverage_end)
        ):
            raise ValueError

        # Compare UTC clocks at native precision, including the independent audit order.
        for instant in (
            record.completed_at,
            record.audited_at,
            record.recorded_at,
            raw["fetched_at"],
            snapshot["first_seen_at"],
            snapshot["recorded_at"],
        ):
            if type(instant) is not datetime or instant.utcoffset() != timedelta(0):
                raise ValueError
        zone = timezone(timedelta(hours=8))
        if not (
            datetime.combine(binding.day, time(18, 15), zone)
            <= record.completed_at
            <= record.audited_at
            <= record.recorded_at
            < datetime.combine(binding.day, time(23), zone)
        ):
            raise ValueError

        envelope = raw["payload"]
        params = raw["request_params"]
        media = raw["content_type"]
        size = raw["payload_size_bytes"]
        if (
            type(envelope) is not dict
            or type(params) is not dict
            or type(media) is not str
            or type(size) is not int
            or type(envelope["retained_response_json"]) is not str
            or type(envelope["status_code"]) is not int
            or type(envelope["response_body_size_bytes"]) is not int
            or envelope["original_body_retained"] is not True
            or raw["redacted"] is not True
            or params.get("api_name") != "trade_cal"
        ):
            raise ValueError
        dataset = binding.context.dataset_key
        if envelope != {
            "schema": _SCHEMA,
            "api_name": "trade_cal",
            "transport": "egress",
            "dataset_key": dataset,
            "status_code": 200,
            "content_type": media or None,
            "provider_name": "tushare",
            "response_body_sha256": record.body_sha256,
            "request_params_sha256": _canonical_sha256(params),
            "response_completed_at": record.completed_at.isoformat(),
            "original_body_retained": True,
            "retained_response_json": envelope["retained_response_json"],
            "retained_content_sha256": record.body_sha256,
            "response_body_size_bytes": size,
            "retained_content_encoding": "exact_original_utf8_json",
        }:
            raise ValueError

        payload_hash = "sha256:" + _canonical_sha256(envelope)
        payload_id = uuid5(NAMESPACE_URL, payload_hash)
        fingerprint = "sha256:" + _canonical_sha256(_schema_shape(envelope))
        if str(payload_id) != ref.raw_payload_id or payload_hash != ref.raw_payload_hash:
            raise ValueError
        if raw != {
            "payload_id": payload_id,
            "dataset_key": dataset,
            "provider_name": "tushare",
            "payload_hash": payload_hash,
            "schema_fingerprint": fingerprint,
            "payload": envelope,
            "request_params": params,
            "run_id": None,
            "batch_id": None,
            "content_type": media,
            "parser_version": _SCHEMA,
            "redacted": True,
            "payload_size_bytes": size,
            "fetched_at": record.completed_at,
            "retention_until": None,
        }:
            raise ValueError

        # The decoder verifies the full raw record digest, body bytes, trade_cal
        # request scope, strict provider JSON and every day of the previous-open chain.
        payload = RawPayload(
            payload_id=ref.raw_payload_id,
            dataset_key=dataset,
            provider_name="tushare",
            payload_hash=payload_hash,
            schema_fingerprint=fingerprint,
            payload=envelope,
            request_params=params,
            fetched_at=record.completed_at,
            content_type=media,
            parser_version=_SCHEMA,
            payload_size_bytes=size,
        )
        source = ExchangeCalendarRawReference(
            payload_id=ref.raw_payload_id,
            payload_hash=ref.raw_payload_hash,
            record_digest=ref.raw_record_digest,
            body_sha256=record.body_sha256,
            retained_content_sha256=record.body_sha256,
            request_scope_sha256=record.key.request_scope_sha256,
            original_body_retained=True,
            response_completed_at=record.completed_at,
            provider_name="tushare",
            dataset_key=dataset,
            transport="egress",
        )
        candidate = candidate_from_retained_calendar_response(
            payload,
            source,
            exchange=binding.exchange,
            coverage_start=binding.start,
            coverage_end=binding.end,
        )
        fact = make_exchange_calendar_snapshot(
            candidate, snapshot_id=ref.snapshot_id, recorded_at=record.recorded_at
        )
        days = snapshot["days"]
        reference = snapshot["raw_reference"]
        if (
            fact.reference() != ref
            or type(reference) is not dict
            or reference.get("original_body_retained") is not True
            or type(days) is not list
            or any(type(day) is not dict or type(day.get("is_open")) is not bool for day in days)
        ):
            raise ValueError
        if snapshot != {
            "snapshot_id": snapshot_id,
            "raw_payload_id": payload_id,
            "raw_payload_hash": payload_hash,
            "exchange": fact.exchange,
            "coverage_start": fact.coverage_start,
            "coverage_end": fact.coverage_end,
            "days": [day.to_payload() for day in fact.days],
            "provider_name": fact.provider_name,
            "raw_reference": source.to_payload(),
            "content_hash": fact.content_hash,
            "first_seen_at": fact.first_seen_at,
            "recorded_at": fact.recorded_at,
            "source_published_at": None,
            "record_digest": fact.record_digest,
        }:
            raise ValueError
    except (DataFetchError, LookupError, TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError("Calendar fact mismatch") from None
