"""Decode retained pingzhongdata bytes for an independently verified research scope.

No transport, source authentication, execution mapping or approval is implemented
here. Only a trusted verifier may obtain the member and input pins, authenticate
the provider and pass the decoded row to the complete group check.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from apps.data_center.application.personal_research_nav_group import (
    ApprovedNavMember,
    DecodedPrimaryNavRow,
    FrozenNavGroupScope,
    NavGroupError,
    PhysicalNavRequest,
    nav_group_scope_hash,
    parse_nav_evidence_decimal,
    parse_nav_evidence_timestamp,
)
from apps.data_center.domain.market_time import (
    CN_MARKET_TIMEZONE,
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from scripts.parse_fund_nav_declarations import nav_declaration

_MAX_BODY = 16 * 1024 * 1024
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class AuthenticatedNavEndpoint:
    """External pins from the trusted verifier's approval, registry and transport ledger.

    The verifier must separately authenticate the active provider registration,
    its FUND_NAV entitlement, the source-specific endpoint grant and observed
    transport. Neither the member nor its request descriptor can issue this binding.
    """

    approval_id: str
    scope_hash: str
    provider_id: int
    source_type: str
    provider_key: str
    approved_url: str
    requested_url: str
    final_url: str
    request_id: str
    request_hash: str
    audit_ref: str
    audit_hash: str


def _endpoint(fund_code: str) -> str:
    return f"https://fund.eastmoney.com/pingzhongdata/{fund_code[:6]}.js"


def _bound_source(
    scope: FrozenNavGroupScope,
    member: ApprovedNavMember,
    request: PhysicalNavRequest,
    endpoint: AuthenticatedNavEndpoint | None,
) -> str:
    # This decoder only covers the AKShare-compatible pingzhongdata format.
    # A matching host or declared capability alone conveys no source approval.
    if type(endpoint) is not AuthenticatedNavEndpoint:
        raise NavGroupError("independent NAV endpoint binding required")
    fields = (
        endpoint.approval_id,
        endpoint.scope_hash,
        endpoint.source_type,
        endpoint.provider_key,
        endpoint.approved_url,
        endpoint.requested_url,
        endpoint.final_url,
        endpoint.request_id,
        endpoint.request_hash,
        endpoint.audit_ref,
        endpoint.audit_hash,
    )
    if any(type(value) is not str or not value or value != value.strip() for value in fields):
        raise NavGroupError("invalid NAV endpoint binding")
    if (
        type(endpoint.provider_id) is not int
        or endpoint.provider_id <= 0
        or endpoint.source_type != "akshare"
        or endpoint.provider_key != endpoint.source_type
        or member.source != endpoint.provider_key
    ):
        raise NavGroupError("NAV provider differs from the approved source")
    url = _endpoint(member.fund_code)
    if endpoint.approved_url != url or endpoint.requested_url != url or endpoint.final_url != url:
        raise NavGroupError("approved and observed NAV endpoint must match exactly")
    if (
        endpoint.approval_id != scope.approval_id
        or endpoint.scope_hash != scope.scope_hash
        or endpoint.scope_hash
        != nav_group_scope_hash(
            scope.approval_id,
            scope.nav_date,
            scope.members,
            scope.window_start_literal,
            scope.window_end_literal,
            scope.l1_previous_open,
        )
        or endpoint.request_id != request.request_id
        or endpoint.request_hash != request.request_hash
        or endpoint.audit_ref != request.audit_ref
        or re.fullmatch("[0-9a-f]{64}", endpoint.audit_hash) is None
        or endpoint.audit_hash != request.audit_hash
    ):
        raise NavGroupError("NAV endpoint approval or physical audit differs")
    return endpoint.provider_key


def nav_request_v1_bytes(fund_code: str, day: date, identity_sha256: str) -> bytes:
    """Reconstruct the canonical local JSON bytes covered by the original digest."""
    if (
        type(day) is not date
        or type(fund_code) is not str
        or re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", fund_code) is None
        or type(identity_sha256) is not str
        or re.fullmatch("[0-9a-f]{64}", identity_sha256) is None
    ):
        raise NavGroupError("invalid original NAV request identity")
    request = {
        "schema": "nav-request.v1",
        "fund_code": fund_code,
        "target_date": day.isoformat(),
        "identity_sha256": identity_sha256,
        "method": "GET",
        "url": _endpoint(fund_code),
    }
    return json.dumps(
        request, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _clock(record: Mapping[str, object], field: str) -> datetime:
    value = record.get(field)
    if type(value) is not str:
        raise NavGroupError("missing original NAV clock")
    return parse_nav_evidence_timestamp(value)


def _transport(status: object, attempts: object, redirects: object) -> None:
    if (
        type(status) is not int
        or status != 200
        or type(attempts) is not int
        or attempts != 1
        or type(redirects) is not int
        or redirects != 0
    ):
        raise NavGroupError("invalid single NAV response")


def _day(value: object) -> date:
    if type(value) is not int:
        raise NavGroupError("invalid NAV date marker")
    local = (_EPOCH + timedelta(milliseconds=value)).astimezone(CN_MARKET_TIMEZONE)
    if local.hour or local.minute or local.second or local.microsecond or local.year < 1990:
        raise NavGroupError("NAV marker must be a Shanghai date")
    return local.date()


@dataclass(frozen=True, slots=True)
class UnidentifiedNavRow:
    """An exact value span without source identity, release time or audit attribution."""

    nav_decimal: str
    row_start: int
    row_end: int
    nav_date: date


def _decode(
    body: bytes, fund_code: str, day: date, previous_open: date | None = None
) -> UnidentifiedNavRow:
    text = body.decode("utf-8-sig", errors="strict")
    code, _, _ = nav_declaration(text, "fS_code")
    trend, start, end = nav_declaration(text, "Data_netWorthTrend")
    if code != fund_code[:6] or type(trend) is not list:
        raise NavGroupError("NAV original code or array differs")
    # The declaration parser has already validated every key and delimiter.
    # Iterate the same array, retaining numeric spelling and exact row boundaries.
    decoder = json.JSONDecoder(parse_float=str)
    cursor = start + 1
    chosen: UnidentifiedNavRow | None = None
    seen: set[date] = set()
    for index in range(len(trend)):
        if index:
            while cursor < end and text[cursor] in " \t\r\n":
                cursor += 1
            if cursor >= end or text[cursor] != ",":
                raise NavGroupError("NAV row delimiter missing")
            cursor += 1
        while cursor < end and text[cursor] in " \t\r\n":
            cursor += 1
        left = cursor
        row, cursor = decoder.raw_decode(text, left)
        if type(row) is not dict or cursor >= end:
            raise NavGroupError("invalid original NAV row")
        marker = _day(row.get("x"))
        if marker > day:
            raise NavGroupError("future NAV row")
        if marker != day and marker != previous_open:
            continue
        if marker in seen:
            raise NavGroupError("multiple NAV rows for one day")
        seen.add(marker)
        if chosen is not None and marker < chosen.nav_date:
            continue
        value = row.get("y")
        if type(value) not in (int, str):
            raise NavGroupError("unsupported original NAV value")
        amount = str(value)
        parse_nav_evidence_decimal(amount)
        # Measure from the original start, including any BOM and multibyte prefix.
        offset = len(body) - len(text[left:].encode("utf-8"))
        stop = offset + len(text[left:cursor].encode("utf-8"))
        chosen = UnidentifiedNavRow(amount, offset, stop, marker)
    if chosen is None:
        raise NavGroupError("missing NAV row for the requested day")
    return chosen


def inspect_primary_nav(
    *,
    day: date,
    fund_code: str,
    identity_sha256: str,
    intent: Mapping[str, object],
    receipt: Mapping[str, object],
    body: bytes,
    previous_open: date | None = None,
) -> UnidentifiedNavRow:
    """Inspect a pinned capture even when no execution or raw audit exists.

    The caller supplies independently retained inputs. No original record ID
    exists in this format. A row alone cannot qualify a member.
    """
    expected = _sha(nav_request_v1_bytes(fund_code, day, identity_sha256))
    if (
        intent.get("request") != expected
        or receipt.get("request") != expected
        or type(body) is not bytes
        or not 0 < len(body) <= _MAX_BODY
        or receipt.get("sha") != _sha(body)
    ):
        raise NavGroupError("NAV intent, receipt or response digest differs")
    _transport(receipt.get("status"), receipt.get("attempts"), receipt.get("redirects"))
    start = _clock(receipt, "started")
    finish = _clock(receipt, "at")
    if (
        intent.get("begin") != receipt["started"]
        or cn_market_date_from_observation(finish) != day
        or not cn_market_session_close_utc(day) <= start <= finish
    ):
        raise NavGroupError("NAV intent or receipt clocks differ")
    try:
        if previous_open is not None and (type(previous_open) is not date or previous_open >= day):
            raise NavGroupError("invalid prior NAV session")
        return _decode(body, fund_code, day, previous_open)
    except NavGroupError:
        raise
    except (ValueError, RecursionError, ArithmeticError) as exc:
        raise NavGroupError("invalid original NAV declaration") from exc


def decode_primary_nav(
    scope: FrozenNavGroupScope,
    request: PhysicalNavRequest,
    *,
    member: ApprovedNavMember,
    endpoint: AuthenticatedNavEndpoint | None,
    identity_sha256: str,
    intent: Mapping[str, object],
    receipt: Mapping[str, object],
) -> tuple[DecodedPrimaryNavRow, ...]:
    """Bind an authenticated ledger entry to its sealed request and response.

    This is a decoder for use inside decode_primary. The enclosing verifier
    must verify the full approval, registry, request ledger, audit and time proofs
    and supply the separately authenticated endpoint binding.
    """
    if (
        type(scope) is not FrozenNavGroupScope
        or type(request) is not PhysicalNavRequest
        or type(member) is not ApprovedNavMember
    ):
        raise NavGroupError("invalid NAV decoder input")
    if (
        type(member.source) is not str
        or not member.source.strip()
        or member.source != member.source.strip()
    ):
        raise NavGroupError("missing approved NAV source")
    matches = tuple(item for item in scope.members if item.fund_code == member.fund_code)
    if matches != (member,):
        raise NavGroupError("NAV member is missing or ambiguous")
    raw = nav_request_v1_bytes(member.fund_code, scope.nav_date, identity_sha256)
    if (
        type(request.request_bytes) is not bytes
        or request.request_bytes != raw
        or request.request_hash != _sha(raw)
        or request.body_bytes is None
        or request.body_hash != receipt.get("sha")
    ):
        raise NavGroupError("physical NAV bytes differ from original request")
    _transport(request.status_code, request.physical_attempts, request.redirects)
    start = _clock(receipt, "started")
    end = _clock(receipt, "at")
    lower = parse_nav_evidence_timestamp(scope.window_start_literal)
    upper = parse_nav_evidence_timestamp(scope.window_end_literal)
    if (
        request.requested_at_literal != receipt["started"]
        or request.completed_at_literal != receipt["at"]
        or request.requested_at != start
        or request.completed_at != end
        or cn_market_date_from_observation(lower) != scope.nav_date
        or cn_market_date_from_observation(upper) != scope.nav_date
        or not cn_market_session_close_utc(scope.nav_date) <= lower <= start <= end < upper
    ):
        raise NavGroupError("original NAV clocks outside the bound window")
    source = _bound_source(scope, member, request, endpoint)
    row = inspect_primary_nav(
        day=scope.nav_date,
        fund_code=member.fund_code,
        identity_sha256=identity_sha256,
        intent=intent,
        receipt=receipt,
        body=request.body_bytes,
        previous_open=scope.previous_for(member.fund_code),
    )
    return (
        DecodedPrimaryNavRow(
            fund_code=member.fund_code,
            nav_date=row.nav_date,
            source=source,
            nav_decimal=row.nav_decimal,
            source_record_id=None,
            row_start=row.row_start,
            row_end=row.row_end,
        ),
    )
