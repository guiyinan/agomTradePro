"""Pure integrity checks for a frozen personal research NAV group.

This module neither acquires source data nor publishes, authorizes or persists it.
The caller must supply independently pinned evidence verification capabilities.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol, runtime_checkable
from uuid import UUID

from apps.data_center.domain.formal_exchange_calendar_publication import (
    validate_current_calendar_publication,
)
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)

if TYPE_CHECKING:
    from apps.data_center.application.formal_exchange_calendar_publication import (
        CurrentPublishedExchangeCalendar,
    )


class NavGroupError(ValueError):
    """A frozen NAV group cannot be verified in full."""


@dataclass(frozen=True, slots=True)
class ApprovedNavMember:
    """One exact ETF and its approved source from the frozen scope."""

    fund_code: str
    source: str


@dataclass(frozen=True, slots=True)
class FrozenNavGroupScope:
    """An externally approved ten-ETF scope for one NAV session."""

    approval_id: str
    nav_date: date
    members: tuple[ApprovedNavMember, ...]
    scope_hash: str
    window_start_literal: str
    window_end_literal: str
    # Review day stays in nav_date. Only this explicitly approved scope admits
    # a prior open NAV. Tuple order is SSE, SZSE.
    l1_previous_open: tuple[date, date] | None = None

    def previous_for(self, code: str) -> date | None:
        """Return the exchange-specific day pinned by this L1 approval."""
        return prior_nav_day(code, self.l1_previous_open)


def prior_nav_day(code: str, dates: tuple[date, date] | None) -> date | None:
    """Resolve the previous day only for an explicitly approved Shanghai/Shenzhen ETF."""
    if dates is None:
        return None
    _require(
        type(dates) is tuple
        and len(dates) == 2
        and all(type(day) is date for day in dates)
        and re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", code) is not None,
        "invalid L1 NAV dates or ETF",
    )
    return dates[0 if code.endswith(".SH") else 1]


@dataclass(frozen=True, slots=True)
class PhysicalNavRequest:
    """One actual physical attempt and its original audit reference.

    A failed attempt has no response body or body hash. It must remain in the
    actual ledger and prevents qualification of the group. Request bytes are
    the exact bytes covered by the request digest.
    """

    request_id: str
    request_hash: str
    body_hash: str | None
    requested_at: datetime
    completed_at: datetime
    audit_ref: str
    audit_hash: str
    request_bytes: bytes
    body_bytes: bytes | None
    requested_at_literal: str
    completed_at_literal: str
    status_code: int | None
    physical_attempts: int
    redirects: int


@dataclass(frozen=True, slots=True)
class PrimaryNavEvidence:
    """The original NAV row and its independently verified record identity.

    The identity may come from an authenticated official supplement linking
    the exact original body and row. It is never synthesized.
    """

    request_id: str
    request_hash: str
    body_hash: str
    row_hash: str
    fund_code: str
    nav_date: date
    source: str
    nav_decimal: Decimal
    source_record_id: str
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class NavExecutionBinding:
    """An independently verified mapping to the actual run, audit and fact.

    The two run identities may be equal or different. Neither fact digest is
    inferred from a source body or row digest.
    """

    primary: PrimaryNavEvidence
    run_id: str
    ingested_run_id: str
    raw_audit_id: str
    raw_audit_hash: str
    fact_id: str
    raw_payload_hash: str
    fact_content_hash: str
    fact_nav_decimal: Decimal


@dataclass(frozen=True, slots=True)
class NavAvailabilityBinding:
    """One independently evidenced availability row in a physical response."""

    primary_request_id: str
    supplement_request_id: str
    supplement_request_hash: str
    supplement_body_hash: str
    supplement_fetched_at: datetime
    availability_evidence_id: str
    availability_evidence_hash: str
    available_at: datetime | None
    supplement_audit_ref: str
    supplement_audit_hash: str
    available_by: datetime | None = None


@dataclass(frozen=True, slots=True)
class DecodedPrimaryNavRow:
    """Source-decoded identity and exact byte span within the original body."""

    fund_code: str
    nav_date: date
    source: str
    nav_decimal: str
    source_record_id: str | None
    row_start: int
    row_end: int


@dataclass(frozen=True, slots=True)
class DecodedAvailabilityRow:
    """A source-authenticated link from one supplement row to one original."""

    primary_body_hash: str
    primary_row_hash: str
    source_record_id: str
    fund_code: str
    nav_date: date
    source: str
    nav_decimal: str
    evidence_id: str
    available_at: str | None
    timestamp_kind: str
    row_start: int
    row_end: int
    available_by: str | None = None


@dataclass(frozen=True, slots=True)
class NavGroupTimes:
    """Actual independently evidenced clocks, including the cutoff."""

    verified_at: datetime
    issued_at: datetime
    published_at: datetime
    cutoff: datetime


@dataclass(frozen=True, slots=True)
class NavGroupManifest:
    """A verified integrity result. It grants no publication authority."""

    scope_hash: str
    manifest_hash: str
    member_count: int
    physical_request_count: int
    primary_request_count: int
    supplement_request_count: int


@dataclass(frozen=True, slots=True)
class NavSourceBatch:
    """Originals available before any fact, publication or execution digest exists."""

    scope: FrozenNavGroupScope
    requests: tuple[PhysicalNavRequest, ...]
    primaries: tuple[PrimaryNavEvidence, ...]
    availability: tuple[NavAvailabilityBinding, ...]
    verified_at: datetime
    cutoff: datetime


class NavSourceVerifier(Protocol):
    """Authenticate the scope, full physical ledger and original source bytes."""

    def verify_scope(self, scope: FrozenNavGroupScope) -> bool:
        """Verify the independent frozen approval and session."""
        ...

    def verify_requests(
        self, scope: FrozenNavGroupScope, requests: tuple[PhysicalNavRequest, ...]
    ) -> bool:
        """Verify the complete actual ledger, including failures and retries.

        All attempts must belong to the approved scope. A failed, repeated or
        otherwise unbound attempt prevents this group from qualifying.
        """
        ...

    def decode_primary(
        self, scope: FrozenNavGroupScope, request: PhysicalNavRequest
    ) -> tuple[DecodedPrimaryNavRow, ...]:
        """Decode authenticated original NAV bytes and verify record identity."""
        ...

    def decode_supplement(
        self, scope: FrozenNavGroupScope, request: PhysicalNavRequest
    ) -> tuple[DecodedAvailabilityRow, ...]:
        """Decode authenticated availability evidence and exact original links."""
        ...


@runtime_checkable
class L1NavWitness(Protocol):
    """Independent authority for current calendars and complete official row evidence."""

    def reopen_nav_calendar(
        self, scope: FrozenNavGroupScope, exchange: str, cutoff: datetime
    ) -> CurrentPublishedExchangeCalendar:
        """Reopen the approved exchange publication at the actual review cutoff."""
        ...

    def verify_latest_public_nav(
        self,
        batch: NavSourceBatch,
        primary: PrimaryNavEvidence,
        link: NavAvailabilityBinding,
        row: DecodedAvailabilityRow,
    ) -> bool:
        """Reopen both audits and certify the latest public row as of cutoff.

        Confirm the independent public response, exact record version and absence of
        a newer eligible disclosure. Preserve any known release instant. A primary
        download, a date label or an unsigned caller assertion is insufficient.
        """
        ...


@runtime_checkable
class _StagedNavReview(Protocol):
    """L1 preparation has its own evidenced source check before the final review."""

    @property
    def nav_review_at(self) -> datetime:
        """Return the verified source instant for staging or the final cutoff."""
        ...


def previous_nav_session(
    calendar: CurrentPublishedExchangeCalendar, exchange: str, cutoff: datetime
) -> date:
    """Read the prior open date from the current formal calendar, never date arithmetic."""
    # Keep the standalone strict decoder independent of configured web settings.
    from apps.data_center.application.calendar_catalog_bootstrap import CALENDAR_DATASET_KEY
    from apps.data_center.application.formal_exchange_calendar_publication import (
        CurrentPublishedExchangeCalendar,
    )

    _require(
        type(calendar) is CurrentPublishedExchangeCalendar and calendar.as_of == cutoff,
        "NAV calendar cutoff differs",
    )
    validate_current_calendar_publication(calendar.record, calendar.pointer, as_of=_utc(cutoff))
    seal = calendar.record.seal
    session = cn_market_date_from_observation(cutoff)
    days = [entry for entry in seal.snapshot.days if entry.calendar_date == session]
    _require(
        seal.dataset.value == CALENDAR_DATASET_KEY
        and exchange in ("SSE", "SZSE")
        and seal.snapshot.exchange == exchange
        and len(days) == 1
        and days[0].is_open is True
        and days[0].previous_open_date < session,
        "NAV review requires the approved open exchange session",
    )
    return days[0].previous_open_date


class NavGroupEvidenceVerifier(NavSourceVerifier, Protocol):
    """Trusted, source-specific validation against independently pinned inputs.

    Implementations must verify the frozen approval and calendar, the complete
    physical-request ledger including retries, the actual execution mappings,
    and all supplied clocks. Decoders must authenticate the original source
    and any official identity linkage, then locate exact original byte spans.
    Every method must bind its evidence to the same independently approved
    scope. No default verifier or self-signing implementation is provided.
    """

    def verify_execution(self, scope: FrozenNavGroupScope, binding: NavExecutionBinding) -> bool:
        """Verify the real run, ingestion, audit and fact mapping independently."""
        ...

    def verify_times(self, scope: FrozenNavGroupScope, times: NavGroupTimes) -> bool:
        """Verify the actual verification, issuance, publication and cutoff clocks."""
        ...


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise NavGroupError(reason)


def _text(value: str) -> bool:
    return type(value) is str and bool(value) and value == value.strip() and len(value) <= 512


def _digest(value: str | None) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _positive_id(value: str) -> bool:
    return (
        type(value) is str
        and 0 < len(value) <= 512
        and value.isascii()
        and value.isdecimal()
        and int(value) > 0
        and str(int(value)) == value
    )


def _uuid(value: str) -> bool:
    try:
        return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0
    except (ValueError, TypeError, AttributeError):
        return False


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise NavGroupError("an independently evidenced timezone-aware clock is required")
    return value.astimezone(UTC)


def parse_nav_evidence_timestamp(value: str) -> datetime:
    """Parse an original timestamp without normalizing invalid offset literals."""

    pattern = (
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?"
        r"(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))"
    )
    if (
        type(value) is not str
        or re.fullmatch(pattern, value, flags=re.ASCII) is None
        or value.endswith("-00:00")
    ):
        raise NavGroupError("invalid original timezone-aware timestamp")
    try:
        return _utc(datetime.fromisoformat(value))
    except (ValueError, OverflowError) as error:
        raise NavGroupError("invalid original timestamp") from error


def _decimal(value: Decimal) -> bool:
    if (
        type(value) is not Decimal
        or not value.is_finite()
        or not 0 < value < Decimal("1000000000000")
    ):
        return False
    _sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        return False
    extra_places = -exponent - 6
    return extra_places <= 0 or (extra_places <= len(digits) and not any(digits[-extra_places:]))


def parse_nav_evidence_decimal(value: str) -> Decimal:
    """Read an exact source decimal without rounding or float conversion."""

    pattern = r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,18})?"
    if type(value) is not str or re.fullmatch(pattern, value, flags=re.ASCII) is None:
        raise NavGroupError("invalid original NAV decimal")
    result = Decimal(value)
    if not _decimal(result):
        raise NavGroupError("NAV is outside the exact six-place storage range")
    return result


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_value(value: object) -> str:
    if isinstance(value, datetime):
        return _utc(value).isoformat(timespec="microseconds")
    if type(value) is date:
        return value.isoformat()
    if type(value) is Decimal and value.is_finite():
        return str(value)
    raise NavGroupError("unsupported frozen manifest value")


def _json_hash(value: object) -> str:
    data = json.dumps(
        value, default=_json_value, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return _hash(data.encode("utf-8"))


def nav_group_scope_hash(
    approval_id: str,
    nav_date: date,
    members: tuple[ApprovedNavMember, ...],
    window_start_literal: str,
    window_end_literal: str,
    l1_previous_open: tuple[date, date] | None = None,
) -> str:
    """Compute the scope digest for comparison with the independent approval."""

    identity = (
        approval_id,
        nav_date,
        tuple((m.fund_code, m.source) for m in members),
        window_start_literal,
        window_end_literal,
    )
    if l1_previous_open is None:
        return _json_hash(identity)
    _require(
        type(l1_previous_open) is tuple
        and len(l1_previous_open) == 2
        and all(type(day) is date and day < nav_date for day in l1_previous_open),
        "invalid approved L1 calendar days",
    )
    return _json_hash(("personal-research-l1-nav.v1", identity, l1_previous_open))


def l1_nav_proof_hash(
    scope: FrozenNavGroupScope, primary: PrimaryNavEvidence, link: NavAvailabilityBinding
) -> str | None:
    """Bind an independently verified public record to this approval and primary row."""
    if scope.l1_previous_open is None:
        return None
    return _json_hash(
        ("personal-nav-public-row.v1", scope.scope_hash, asdict(primary), asdict(link))
    )


def _row_hash(request: PhysicalNavRequest, start: int, end: int) -> str:
    body = request.body_bytes
    if (
        body is None
        or type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= len(body)
    ):
        raise NavGroupError("source row byte span is missing or invalid")
    return _hash(body[start:end])


def _validate_request(request: PhysicalNavRequest, verified_at: datetime) -> None:
    _require(type(request) is PhysicalNavRequest, "invalid physical request")
    _require(
        _text(request.request_id)
        and _text(request.audit_ref)
        and _digest(request.audit_hash)
        and _digest(request.request_hash)
        and type(request.request_bytes) is bytes
        and bool(request.request_bytes)
        and _hash(request.request_bytes) == request.request_hash,
        "physical request identity or digest differs",
    )
    _require(
        type(request.physical_attempts) is int
        and request.physical_attempts == 1
        and type(request.redirects) is int
        and request.redirects == 0
        and (request.status_code is None or type(request.status_code) is int),
        "each ledger entry must identify one physical request without redirects",
    )
    _require(
        parse_nav_evidence_timestamp(request.requested_at_literal) == _utc(request.requested_at)
        and parse_nav_evidence_timestamp(request.completed_at_literal) == _utc(request.completed_at)
        and _utc(request.requested_at) <= _utc(request.completed_at) <= verified_at,
        "physical request clock is outside verification",
    )
    if request.body_bytes is None:
        _require(
            request.body_hash is None and request.status_code != 200,
            "failed request cannot carry a successful response",
        )
    else:
        _require(
            request.status_code == 200
            and type(request.body_bytes) is bytes
            and bool(request.body_bytes)
            and _digest(request.body_hash)
            and _hash(request.body_bytes) == request.body_hash,
            "physical response digest differs",
        )


def _validate_primary(
    scope: FrozenNavGroupScope,
    primary: PrimaryNavEvidence,
    request: PhysicalNavRequest,
    verifier: NavSourceVerifier,
) -> None:
    _require(type(primary) is PrimaryNavEvidence, "invalid original NAV evidence")
    _require(
        _text(primary.fund_code)
        and _text(primary.source)
        and _text(primary.source_record_id)
        and type(primary.nav_date) is date
        and _decimal(primary.nav_decimal)
        and _digest(primary.row_hash)
        and _digest(primary.request_hash)
        and _digest(primary.body_hash)
        and primary.request_hash == request.request_hash
        and primary.body_hash == request.body_hash
        and _utc(primary.fetched_at) == _utc(request.completed_at)
        and cn_market_session_close_utc(primary.nav_date) <= _utc(request.requested_at),
        "original NAV request binding differs",
    )
    rows = verifier.decode_primary(scope, request)
    _require(
        type(rows) is tuple and len(rows) == 1 and type(rows[0]) is DecodedPrimaryNavRow,
        "one original response must resolve to exactly one verified NAV row",
    )
    row = rows[0]
    _require(
        row.fund_code == primary.fund_code
        and row.nav_date == primary.nav_date
        and row.source == primary.source
        and parse_nav_evidence_decimal(row.nav_decimal) == primary.nav_decimal
        and (row.source_record_id is None or row.source_record_id == primary.source_record_id)
        and _row_hash(request, row.row_start, row.row_end) == primary.row_hash,
        "original NAV row identity, value or digest differs",
    )


def _validate_availability(
    binding: NavAvailabilityBinding,
    primary: PrimaryNavEvidence,
    request: PhysicalNavRequest,
    rows: tuple[DecodedAvailabilityRow, ...],
    batch: NavSourceBatch,
    witness: L1NavWitness | None,
) -> None:
    _require(
        _text(binding.availability_evidence_id)
        and _digest(binding.availability_evidence_hash)
        and binding.supplement_request_hash == request.request_hash
        and binding.supplement_body_hash == request.body_hash
        and _utc(binding.supplement_fetched_at) == _utc(request.completed_at)
        and binding.supplement_audit_ref == request.audit_ref
        and binding.supplement_audit_hash == request.audit_hash
        and binding.supplement_request_id != primary.request_id
        and cn_market_session_close_utc(primary.nav_date) <= _utc(request.requested_at),
        "availability response identity differs",
    )
    matching = tuple(row for row in rows if row.evidence_id == binding.availability_evidence_id)
    _require(len(matching) == 1, "availability evidence identity is missing or ambiguous")
    row = matching[0]
    _require(
        row.primary_body_hash == primary.body_hash
        and row.primary_row_hash == primary.row_hash
        and row.source_record_id == primary.source_record_id
        and row.fund_code == primary.fund_code
        and row.nav_date == primary.nav_date
        and row.source == primary.source
        and parse_nav_evidence_decimal(row.nav_decimal) == primary.nav_decimal
        and _row_hash(request, row.row_start, row.row_end) == binding.availability_evidence_hash,
        "availability row does not bind the exact original NAV",
    )
    if witness is not None:
        _require(
            witness.verify_latest_public_nav(batch, primary, binding, row) is True,
            "latest public NAV not independently verified",
        )
    if binding.available_at is None:
        # Only the independent, audited public observation can provide this bound.
        # The market file fetch, observation date or page metadata never can.
        _require(
            witness is not None
            and row.timestamp_kind == "public_observation"
            and row.available_at is None
            and binding.available_by is not None
            and row.available_by is not None
            and parse_nav_evidence_timestamp(row.available_by)
            == _utc(binding.available_by)
            == _utc(request.completed_at),
            "missing independent L1 public observation",
        )
        return
    _require(
        row.timestamp_kind == "public_release"
        and row.available_at is not None
        and binding.available_by is None
        and row.available_by is None
        and parse_nav_evidence_timestamp(row.available_at) == _utc(binding.available_at)
        and cn_market_session_close_utc(primary.nav_date)
        <= _utc(binding.available_at)
        <= _utc(primary.fetched_at)
        and _utc(binding.available_at) <= _utc(binding.supplement_fetched_at),
        "availability precedes the session close or follows a source fetch",
    )


def validate_nav_sources(batch: NavSourceBatch, verifier: NavSourceVerifier) -> None:
    """Check exact original rows before ingestion and again at publication.

    Callers separately authenticate the stage-specific clocks and identities.
    This check grants neither an ingest permission nor a publication manifest.
    """
    _require(type(batch) is NavSourceBatch, "invalid NAV source batch")
    scope, requests = batch.scope, batch.requests
    primaries, availability = batch.primaries, batch.availability
    verified, cutoff = _utc(batch.verified_at), _utc(batch.cutoff)
    _require(verified <= cutoff, "NAV source verification after cutoff")
    _require(type(scope) is FrozenNavGroupScope, "invalid group context")
    _require(
        _text(scope.approval_id)
        and type(scope.nav_date) is date
        and type(scope.members) is tuple
        and len(scope.members) == 10
        and all(type(m) is ApprovedNavMember for m in scope.members),
        "the frozen scope must contain exactly ten ETFs",
    )
    codes = tuple(m.fund_code for m in scope.members)
    _require(
        all(
            _text(m.fund_code) and m.fund_code == m.fund_code.upper() and _text(m.source)
            for m in scope.members
        )
        and codes == tuple(sorted(set(codes)))
        and _digest(scope.scope_hash)
        and scope.scope_hash
        == nav_group_scope_hash(
            scope.approval_id,
            scope.nav_date,
            scope.members,
            scope.window_start_literal,
            scope.window_end_literal,
            scope.l1_previous_open,
        )
        and verifier.verify_scope(scope) is True,
        "frozen scope is invalid or not independently approved",
    )
    witness: L1NavWitness | None = None
    if scope.l1_previous_open is not None:
        if not isinstance(verifier, L1NavWitness):
            raise NavGroupError("independent L1 NAV verifier required")
        witness = verifier
        review_at = (
            _utc(verifier.nav_review_at) if isinstance(verifier, _StagedNavReview) else cutoff
        )
        _require(
            review_at in (verified, cutoff),
            "NAV review must use the independent verification instant or final cutoff",
        )
        for exchange, previous in zip(("SSE", "SZSE"), scope.l1_previous_open, strict=True):
            calendar = witness.reopen_nav_calendar(scope, exchange, review_at)
            _require(
                previous_nav_session(calendar, exchange, review_at) == previous,
                "approved L1 prior NAV session differs",
            )
    window_start = parse_nav_evidence_timestamp(scope.window_start_literal)
    window_end = parse_nav_evidence_timestamp(scope.window_end_literal)
    _require(
        cn_market_date_from_observation(window_start) == scope.nav_date
        and cn_market_date_from_observation(window_end) == scope.nav_date
        and cn_market_date_from_observation(cutoff) == scope.nav_date
        and cn_market_session_close_utc(scope.nav_date) <= window_start < window_end,
        "approved same-session request window is invalid",
    )
    _require(
        type(requests) is tuple
        and bool(requests)
        and type(primaries) is tuple
        and len(primaries) == 10
        and type(availability) is tuple
        and len(availability) == 10
        and all(type(b) is PrimaryNavEvidence for b in primaries)
        and all(type(a) is NavAvailabilityBinding for a in availability),
        "incomplete group evidence",
    )
    for request in requests:
        _validate_request(request, verified)
        _require(
            window_start <= _utc(request.requested_at) <= _utc(request.completed_at) < window_end,
            "physical request is outside the approved half-open window",
        )
    by_request = {r.request_id: r for r in requests}
    _require(
        len(by_request) == len(requests)
        and len({r.audit_ref for r in requests}) == len(requests)
        and len({r.request_hash for r in requests}) == len(requests)
        and all(r.status_code == 200 and r.body_bytes is not None for r in requests)
        and verifier.verify_requests(scope, requests) is True,
        "physical request ledger is incomplete or duplicated",
    )
    by_primary = {b.request_id: b for b in primaries}
    by_code = {b.fund_code: b for b in primaries}
    _require(
        len(by_primary) == len(by_code) == 10
        and set(by_code) == set(codes)
        and len({(b.body_hash, b.row_hash) for b in primaries}) == 10
        and len({(b.source, b.source_record_id) for b in primaries}) == 10,
        "NAV group has missing, substituted or duplicate originals",
    )
    sources = {m.fund_code: m.source for m in scope.members}
    for primary in primaries:
        _require(
            primary.nav_date in (scope.nav_date, scope.previous_for(primary.fund_code))
            and primary.source == sources[primary.fund_code]
            and primary.request_id in by_request,
            "original NAV is outside the frozen scope",
        )
        _validate_primary(scope, primary, by_request[primary.request_id], verifier)
    by_availability = {a.primary_request_id: a for a in availability}
    _require(
        set(by_availability) == set(by_primary)
        and len({a.availability_evidence_id for a in availability}) == 10,
        "availability links are missing or duplicated",
    )
    supplement_ids = {a.supplement_request_id for a in availability}
    _require(
        supplement_ids <= set(by_request) and not supplement_ids.intersection(by_primary),
        "supplement response is missing or reused as an original",
    )
    used_ids = set(by_primary) | supplement_ids
    _require(used_ids == set(by_request), "physical request ledger contains unbound attempts")
    decoded: dict[str, tuple[DecodedAvailabilityRow, ...]] = {}
    for request_id in sorted(supplement_ids):
        request = by_request[request_id]
        rows = verifier.decode_supplement(scope, request)
        _require(
            type(rows) is tuple
            and all(type(row) is DecodedAvailabilityRow for row in rows)
            and len({row.evidence_id for row in rows}) == len(rows),
            "supplement rows are invalid or ambiguous",
        )
        expected = {
            a.availability_evidence_id
            for a in availability
            if a.supplement_request_id == request_id
        }
        _require(
            {row.evidence_id for row in rows} == expected,
            "supplement contains missing or unbound rows",
        )
        ordered = sorted(rows, key=lambda row: (row.row_start, row.row_end))
        hashes = tuple(_row_hash(request, row.row_start, row.row_end) for row in ordered)
        _require(
            len(set(hashes)) == len(hashes)
            and all(
                left.row_end <= right.row_start
                for left, right in zip(ordered, ordered[1:], strict=False)
            ),
            "supplement reuses or overlaps an original evidence row",
        )
        decoded[request_id] = rows
    for primary_id, link in by_availability.items():
        primary = by_primary[primary_id]
        _validate_availability(
            link,
            primary,
            by_request[link.supplement_request_id],
            decoded[link.supplement_request_id],
            batch,
            witness,
        )


def validate_personal_research_nav_group(
    scope: FrozenNavGroupScope,
    requests: tuple[PhysicalNavRequest, ...],
    bindings: tuple[NavExecutionBinding, ...],
    availability: tuple[NavAvailabilityBinding, ...],
    times: NavGroupTimes,
    verifier: NavGroupEvidenceVerifier,
) -> NavGroupManifest:
    """Validate one complete frozen group without fetching or writing anything.

    The verifier is a mandatory trust boundary. Its independent source and
    execution attestations must be available before this result is used.
    """

    _require(
        type(scope) is FrozenNavGroupScope
        and type(times) is NavGroupTimes
        and type(bindings) is tuple
        and len(bindings) == 10
        and all(type(b) is NavExecutionBinding for b in bindings),
        "invalid group context",
    )
    _require(
        _utc(times.verified_at)
        <= _utc(times.issued_at)
        <= _utc(times.published_at)
        <= _utc(times.cutoff),
        "verification, issuance, publication or cutoff clock differs",
    )
    batch = NavSourceBatch(
        scope,
        requests,
        tuple(b.primary for b in bindings),
        availability,
        times.verified_at,
        times.cutoff,
    )
    validate_nav_sources(batch, verifier)
    _require(verifier.verify_times(scope, times) is True, "independent group clock differs")
    _require(
        len({b.fact_id for b in bindings}) == 10 and len({b.raw_audit_id for b in bindings}) == 10,
        "duplicate NAV facts or audits",
    )
    by_request = {r.request_id: r for r in requests}
    by_code = {b.primary.fund_code: b for b in bindings}
    codes = tuple(m.fund_code for m in scope.members)
    by_availability = {a.primary_request_id: a for a in availability}
    for binding in bindings:
        primary = binding.primary
        request = by_request[primary.request_id]
        _require(
            _uuid(binding.run_id)
            and _uuid(binding.ingested_run_id)
            and _positive_id(binding.fact_id)
            and _positive_id(binding.raw_audit_id)
            and binding.raw_audit_id == request.audit_ref
            and binding.raw_audit_hash == request.audit_hash
            and _digest(binding.raw_payload_hash)
            and _digest(binding.fact_content_hash)
            and _decimal(binding.fact_nav_decimal)
            and binding.fact_nav_decimal == primary.nav_decimal
            and verifier.verify_execution(scope, binding) is True,
            "independent run, audit or fact binding differs",
        )
    request_metadata = tuple(
        {
            "request_id": r.request_id,
            "request_hash": r.request_hash,
            "body_hash": r.body_hash,
            "requested_at": r.requested_at,
            "completed_at": r.completed_at,
            "requested_at_literal": r.requested_at_literal,
            "completed_at_literal": r.completed_at_literal,
            "status_code": r.status_code,
            "physical_attempts": r.physical_attempts,
            "redirects": r.redirects,
            "audit_ref": r.audit_ref,
            "audit_hash": r.audit_hash,
        }
        for r in sorted(requests, key=lambda item: item.request_id)
    )
    # Preserve the exact pre-L1 wire representation for strict archives.
    links = [asdict(by_availability[by_code[code].primary.request_id]) for code in codes]
    if scope.l1_previous_open is None:
        for data in links:
            del data["available_by"]
    manifest_hash = _json_hash(
        (
            scope.scope_hash,
            request_metadata,
            tuple(asdict(by_code[code]) for code in codes),
            tuple(links),
            asdict(times),
        )
    )
    return NavGroupManifest(
        scope.scope_hash,
        manifest_hash,
        10,
        len(requests),
        len(bindings),
        len(requests) - len(bindings),
    )
