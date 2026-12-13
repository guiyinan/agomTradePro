"""Emit one explicitly bound, read-only CAL-04 ETF observation as JSON."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NoReturn

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError

from apps.data_center.domain.exchange_calendar import ExchangeCalendarSnapshotReference
from apps.research.domain.etf_activity import EtfActivityError
from apps.research.etf_activity_composition import (
    CAL04_CONFIG_VERSION,
    EtfActivityObservationRequest,
    build_observe_etf_pool_activity,
    data_center_read_only_transaction,
    request_binding_payload,
)
from apps.research.infrastructure.etf_activity_sources import MembershipRosterMismatchError
from core.exceptions import DataFetchError

_REQUEST_FIELDS = frozenset(
    {
        "schema_version",
        "pool_id",
        "group_revision",
        "required_member_ids",
        "target_session",
        "known_at",
        "config_version",
        "calendar_reference",
    }
)
_CALENDAR_REFERENCE_FIELDS = frozenset(
    {
        "snapshot_id",
        "exchange",
        "coverage_start",
        "coverage_end",
        "content_hash",
        "record_digest",
        "raw_payload_id",
        "raw_payload_hash",
        "raw_record_digest",
    }
)
_SOURCE_GAPS = (
    "STANDARDIZED_ETF_TOTAL_SHARES_UNAVAILABLE",
    "LAGGED_ETF_SCALE_UNAVAILABLE",
    "BENCHMARK_CLOSE_SOURCE_NOT_BOUND",
    "FORMAL_MEMBERSHIP_REPORT_COMPLETENESS_UNVERIFIED",
)
_READ_PATH = (
    "ResearchDataFoundationFacade.list_asset_group_memberships",
    "ReadExchangeCalendarSnapshotUseCase.execute",
    "PriceBarRepositoryProtocol.get_bars_for_assets",
)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON keys rather than accepting an ambiguous input."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    """Reject JSON NaN and infinity extensions."""
    raise ValueError(f"invalid JSON numeric constant: {value}")


def _read_json_object(path: Path) -> dict[str, object]:
    """Read one strict JSON object without writing or normalizing its source file."""
    raw = path.read_text(encoding="utf-8")
    decoded: object = json.loads(
        raw,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )
    if not isinstance(decoded, dict) or any(not isinstance(key, str) for key in decoded):
        raise ValueError("input must be one JSON object")
    return decoded


def _required_string(payload: dict[str, object], key: str) -> str:
    """Return a required non-empty string from a parsed JSON object."""
    value = payload.get(key)
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{key} must be a non-empty canonical string")
    return value


def _required_date(payload: dict[str, object], key: str) -> date:
    """Parse a canonical ISO date from a parsed JSON object."""
    value = _required_string(payload, key)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{key} must use YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{key} must use YYYY-MM-DD")
    return parsed


def _required_utc_datetime(payload: dict[str, object], key: str) -> datetime:
    """Parse a timezone-aware UTC timestamp without accepting a local clock."""
    value = _required_string(payload, key)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{key} must be an RFC3339 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(parsed):
        raise ValueError(f"{key} must be expressed in UTC")
    return parsed.astimezone(UTC)


def _calendar_reference(payload: object) -> ExchangeCalendarSnapshotReference:
    """Build one fully specified exact Data Center calendar reference."""
    if not isinstance(payload, dict) or any(not isinstance(key, str) for key in payload):
        raise ValueError("calendar_reference must be one JSON object")
    if set(payload) != _CALENDAR_REFERENCE_FIELDS:
        raise ValueError("calendar_reference fields are incomplete or unknown")
    return ExchangeCalendarSnapshotReference(
        snapshot_id=_required_string(payload, "snapshot_id"),
        exchange=_required_string(payload, "exchange"),
        coverage_start=_required_date(payload, "coverage_start"),
        coverage_end=_required_date(payload, "coverage_end"),
        content_hash=_required_string(payload, "content_hash"),
        record_digest=_required_string(payload, "record_digest"),
        raw_payload_id=_required_string(payload, "raw_payload_id"),
        raw_payload_hash=_required_string(payload, "raw_payload_hash"),
        raw_record_digest=_required_string(payload, "raw_record_digest"),
    )


def _request_from_file(path: Path) -> EtfActivityObservationRequest:
    """Parse and validate the versioned CLI input contract."""
    payload = _read_json_object(path)
    if set(payload) != _REQUEST_FIELDS:
        raise ValueError("input fields are incomplete or unknown")
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise ValueError("schema_version must be integer 1")
    group_revision = payload.get("group_revision")
    if type(group_revision) is not int or group_revision < 1:
        raise ValueError("group_revision must be a positive integer")
    required_value = payload.get("required_member_ids")
    if not isinstance(required_value, list) or any(
        not isinstance(item, str) for item in required_value
    ):
        raise ValueError("required_member_ids must be a JSON string array")
    required_members = tuple(required_value)
    request = EtfActivityObservationRequest(
        pool_id=_required_string(payload, "pool_id"),
        group_revision=group_revision,
        required_member_ids=required_members,
        target_session=_required_date(payload, "target_session"),
        known_at=_required_utc_datetime(payload, "known_at"),
        config_version=_required_string(payload, "config_version"),
        calendar_reference=_calendar_reference(payload.get("calendar_reference")),
    )
    if request.config_version != CAL04_CONFIG_VERSION:
        raise ValueError("config_version is not the frozen CAL-04 observation specification")
    return request


def _json_default(value: object) -> str:
    """Serialize typed research clocks; reject all other unexpected values."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"unsupported JSON output value: {type(value).__name__}")


def _blocked_payload(
    request: EtfActivityObservationRequest,
    reason: str,
    *,
    roster_error: MembershipRosterMismatchError | None = None,
    source_calls_invoked: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """Preserve the caller's full denominator when a required source is unavailable."""
    payload: dict[str, object] = {
        "schema_version": 1,
        "outcome": "blocked",
        "input_binding": request_binding_payload(request),
        "denominator": {
            "expected_members": len(request.required_member_ids),
            "observed_members": (
                len(request.required_member_ids)
                - len(roster_error.missing_member_ids)
                + len(roster_error.unexpected_member_ids)
                if roster_error is not None
                else None
            ),
            "missing_member_ids": (
                list(roster_error.missing_member_ids) if roster_error is not None else None
            ),
            "unexpected_member_ids": (
                list(roster_error.unexpected_member_ids) if roster_error is not None else None
            ),
        },
        "reason_codes": [reason],
        "must_not_use_for_decision": True,
        "actor_attribution": "not_identifiable",
        **_source_metadata(),
    }
    if source_calls_invoked is not None:
        payload["source_calls_invoked"] = list(source_calls_invoked)
    return payload


def _source_metadata() -> dict[str, object]:
    """Describe the fixed read path and known source gaps consistently."""
    return {
        "read_only": True,
        "read_path": list(_READ_PATH),
        "source_gaps": list(_SOURCE_GAPS),
    }


class Command(BaseCommand):
    """Observe a single explicit CAL-04 PIT request using only local reads."""

    help = "Emit a bounded, read-only CAL-04 ETF pool observation as JSON."

    def add_arguments(self, parser: CommandParser) -> None:
        """Require an operator-supplied frozen input manifest."""
        parser.add_argument("--input", required=True, help="Path to the frozen JSON request")

    def handle(self, *args: str, **options: object) -> None:
        """Run one exact observation inside a local read-only transaction."""
        del args
        input_path = options.get("input")
        if not isinstance(input_path, str) or not input_path.strip():
            raise CommandError("input must name a frozen JSON request")
        try:
            request = _request_from_file(Path(input_path))
        except (OSError, UnicodeError, ValueError) as exc:
            raise CommandError(f"CAL04_INPUT_INVALID: {exc}") from exc

        try:
            with data_center_read_only_transaction():
                report = build_observe_etf_pool_activity(request).execute(
                    request.pool_id,
                    request.target_session,
                    request.known_at,
                )
        except MembershipRosterMismatchError as exc:
            payload = _blocked_payload(
                request,
                exc.code,
                roster_error=exc,
                source_calls_invoked=(_READ_PATH[0],),
            )
        except EtfActivityError as exc:
            payload = _blocked_payload(request, exc.code)
        except DataFetchError as exc:
            payload = _blocked_payload(request, exc.code)
        except (DatabaseError, RuntimeError):
            payload = _blocked_payload(request, "LOCAL_READ_ONLY_SOURCE_UNAVAILABLE")
        else:
            report_payload = asdict(report)
            payload = {
                "schema_version": 1,
                "outcome": report.pool.status,
                "input_binding": request_binding_payload(request),
                "report": report_payload,
                "must_not_use_for_decision": True,
                "actor_attribution": "not_identifiable",
                "source_calls_invoked": list(_READ_PATH),
                **_source_metadata(),
            }
        self.stdout.write(
            json.dumps(
                payload,
                default=_json_default,
                sort_keys=True,
                allow_nan=False,
                separators=(",", ":"),
            )
        )
