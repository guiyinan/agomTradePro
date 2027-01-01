"""Offline L1 pingzhongdata custody adapter. Never fetch, issue, sign or publish.

Only the trusted composition may supply these lookups. Reopen the complete
physical ledger and independently authenticated host, grant, clock, TLS and
receipt records, including the current disclosure head, on every lookup.
No candidate, command-line arguments or writer state can supply that authority.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from apps.data_center.application.calendar_catalog_bootstrap import CALENDAR_DATASET_KEY
from apps.data_center.application.formal_exchange_calendar_publication import (
    CalendarCurrentPublicationReaderPort,
    CurrentPublishedExchangeCalendar,
    ReadCurrentExchangeCalendarPublicationQuery,
    ReadCurrentExchangeCalendarPublicationUseCase,
)
from apps.data_center.application.personal_research_nav_execution import NavPublication
from apps.data_center.application.personal_research_nav_group import (
    ApprovedNavMember,
    DecodedAvailabilityRow,
    DecodedPrimaryNavRow,
    FrozenNavGroupScope,
    NavAvailabilityBinding,
    NavExecutionBinding,
    NavGroupError,
    NavGroupTimes,
    NavSourceBatch,
    PhysicalNavRequest,
    PrimaryNavEvidence,
    _utc,
    _uuid,
    parse_nav_evidence_decimal,
    parse_nav_evidence_timestamp,
    validate_nav_sources,
)
from apps.data_center.application.personal_research_nav_originals import (
    NavIngestionAudit,
    NavIngestionReplay,
    NavOriginals,
)
from apps.data_center.domain.provider_document_response import ProviderDocumentResponseCapture
from scripts.decode_research_nav_primary import (
    _MAX_BODY,
    AuthenticatedNavEndpoint,
    _decode,
    decode_primary_nav,
)


@dataclass(frozen=True, slots=True)
class NavWindow:
    """Active approval and complete two-host attempt ledger for the same registered run."""

    scope: FrozenNavGroupScope
    requests: tuple[PhysicalNavRequest, ...]
    verified_at: datetime
    cutoff: datetime
    campaign_sha256: str
    instance: str


@dataclass(frozen=True, slots=True)
class NavObservation:
    """Controlled primary-confirmed envelope and independent audited peer capture.

    Pins belong to the original serialized records, not re-encoded JSON.
    The custodian checks envelope bytes, anonymous routes and machine identities
    independently of the request, and verifies the peer audit against its metadata.
    """

    endpoint: AuthenticatedNavEndpoint
    identity_sha256: str
    primary_pin: str
    confirmed: Mapping[str, object]
    intent: Mapping[str, object]
    receipt: Mapping[str, object]
    arrived_ns: int
    lower_us: int
    upper_us: int
    witness: ProviderDocumentResponseCapture
    audit_created_at: datetime
    audit_hash: str
    primary_host: str
    witness_host: str


@dataclass(frozen=True, slots=True)
class NavDisclosure:
    """Independent latest eligible registration at the exact cutoff, not the requested row."""

    fund_code: str
    registration: str
    as_of: datetime
    available_at: datetime | None


@dataclass(frozen=True, slots=True)
class NavExecutionRecord:
    """Authenticated execution and clocks, with the original release only after issuance."""

    bindings: tuple[NavExecutionBinding, ...]
    times: NavGroupTimes
    publication: NavPublication | None


@dataclass(frozen=True, slots=True)
class _Pair:
    primary: PrimaryNavEvidence
    link: NavAvailabilityBinding
    original: DecodedPrimaryNavRow
    observation: DecodedAvailabilityRow


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")


def _digest(value: object) -> bool:
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _ns(value: datetime) -> int:
    return ((value - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)) * 1000


def _pair(
    window: NavWindow,
    member: ApprovedNavMember,
    item: NavObservation,
    latest: NavDisclosure,
    review_at: datetime,
) -> _Pair:
    scope, code = window.scope, member.fund_code
    endpoint, intent, receipt = item.endpoint, item.intent, item.receipt
    response = item.witness
    requests = {r.request_id: r for r in window.requests}
    local, peer = requests.get(endpoint.request_id), requests.get(str(response.request_id))
    if (
        local is None
        or peer is None
        or local.body_bytes is None
        or local.body_hash is None
        or peer.body_hash is None
        or local is peer
        or not _uuid(local.request_id)
        or UUID(local.request_id).version != 4
        or not _digest(item.primary_pin)
        or not item.primary_host.strip()
        or not item.witness_host.strip()
        or item.primary_host.strip().casefold() == item.witness_host.strip().casefold()
    ):
        raise NavGroupError("independent NAV custody or physical requests missing")
    (original,) = decode_primary_nav(
        scope,
        local,
        member=member,
        endpoint=endpoint,
        identity_sha256=item.identity_sha256,
        intent=intent,
        receipt=receipt,
    )
    record = item.confirmed
    slot = intent.get("slot")
    if (
        not isinstance(slot, dict)
        or slot.get("key") != code
        or slot.get("day") not in (scope.nav_date.isoformat(), scope.nav_date.strftime("%Y%m%d"))
        or intent.get("id") != local.request_id
        or intent.get("code") != code
        or intent.get("identity") != item.identity_sha256
        or intent.get("scope") != window.campaign_sha256
        or type(intent.get("attempts")) is not int
        or intent["attempts"] != 1
        or not all(_digest(record.get(k)) for k in ("original", "direct", "answer", "reply"))
        or receipt.get("issued") != record["original"]
        or receipt.get("trace") != record["reply"]
        or receipt.get("request_id") != local.request_id
        or receipt.get("endpoint") != endpoint.approved_url
        or type(receipt.get("provider")) is not int
        or receipt["provider"] != endpoint.provider_id
        or receipt.get("route") != "direct"
    ):
        raise NavGroupError("NAV confirmed receipt differs from the approved request")
    raw = local.body_bytes[original.row_start : original.row_end]
    row_hash = hashlib.sha256(raw).hexdigest()
    chosen = {
        "date": original.nav_date.isoformat(),
        "decimal": original.nav_decimal,
        "first": original.row_start,
        "last": original.row_end,
        "row": row_hash,
    }
    registration = hashlib.sha256(
        _canonical(
            {
                "observation": record["answer"],
                "issuer_row": item.identity_sha256,
                "body": local.body_hash,
                "selected": chosen,
            }
        )
    ).hexdigest()
    if (
        _canonical(record.get("chosen")) != _canonical(chosen)
        or record.get("registered") != registration
        or latest.fund_code != code
        or latest.as_of != review_at
        or latest.registration != registration
        or latest.available_at is not None
    ):
        # This adapter handles only an upper bound. Never discard an exact release.
        raise NavGroupError("latest public NAV registration or release evidence differs")
    descriptor = _canonical(
        {
            "request": local.request_hash,
            "role": "independent-public-observation",
            "day": slot["day"],
            "scope": window.campaign_sha256,
            "parent": item.primary_pin,
            "registration": registration,
            "venue": window.instance,
            "url": endpoint.approved_url,
            "method": "GET",
            "anonymous": True,
            "code": code,
        }
    )
    response.__post_init__()
    if (
        peer.request_bytes != descriptor
        or peer.audit_hash != item.audit_hash
        or response.target_url_sha256
        != hashlib.sha256(endpoint.approved_url.encode("ascii")).hexdigest()
        or response.target_host != "fund.eastmoney.com"
        or response.status_code != 200
        or response.attempt != 1
        or len(response.body) > _MAX_BODY
        or response.body != peer.body_bytes
        or response.body_sha256 != peer.body_hash
        or response.response_completed_at != peer.completed_at
        or not peer.requested_at <= peer.completed_at <= item.audit_created_at <= window.verified_at
    ):
        raise NavGroupError("independent NAV observation, audit or parent differs")
    # Keep the original clocks. Compare across hosts using the entire measured interval.
    if (
        any(type(v) is not int for v in (item.arrived_ns, item.lower_us, item.upper_us))
        or not _ns(local.completed_at) <= item.arrived_ns < _ns(local.completed_at) + 1000
        or item.lower_us > item.upper_us
        or item.arrived_ns - item.lower_us * 1000 + 2000
        >= min(_ns(peer.requested_at), _ns(parse_nav_evidence_timestamp(scope.window_end_literal)))
        or item.arrived_ns >= _ns(peer.completed_at) + item.upper_us * 1000
    ):
        raise NavGroupError("independent NAV clock order is unproven")
    try:
        second = _decode(response.body, code, scope.nav_date, scope.previous_for(code))
    except (ValueError, RecursionError, ArithmeticError) as exc:
        raise NavGroupError("invalid independent NAV declaration") from exc
    if (
        second.nav_date != original.nav_date
        or second.nav_decimal != original.nav_decimal
        or response.body[second.row_start : second.row_end] != raw
    ):
        raise NavGroupError("public NAV responses differ in latest day, amount or exact row")
    primary = PrimaryNavEvidence(
        local.request_id,
        local.request_hash,
        local.body_hash,
        row_hash,
        code,
        original.nav_date,
        original.source,
        parse_nav_evidence_decimal(original.nav_decimal),
        registration,
        local.completed_at,
    )
    link = NavAvailabilityBinding(
        local.request_id,
        peer.request_id,
        peer.request_hash,
        peer.body_hash,
        peer.completed_at,
        peer.request_id,
        row_hash,
        None,
        peer.audit_ref,
        peer.audit_hash,
        available_by=peer.completed_at,
    )
    observed = DecodedAvailabilityRow(
        local.body_hash,
        row_hash,
        registration,
        code,
        second.nav_date,
        original.source,
        second.nav_decimal,
        peer.request_id,
        None,
        "public_observation",
        second.row_start,
        second.row_end,
        available_by=peer.completed_at_literal,
    )
    return _Pair(primary, link, original, observed)


class ReopenedNavArchive:
    """One L1 group, bound to independent read-only custody and calendar ports."""

    def __init__(
        self,
        *,
        reopen_window: Callable[[], NavWindow | None],
        reopen_pair: Callable[[str], NavObservation | None],
        reopen_latest: Callable[[str], NavDisclosure | None],
        calendar_reader: CalendarCurrentPublicationReaderPort,
        reopen_audit: Callable[[str], NavIngestionAudit | None],
        reopen_execution: Callable[[], NavExecutionRecord | None],
        preparing: bool = False,
    ) -> None:
        """Require the unfiltered ledger and separate fresh lookups, never a caller's batch."""
        window = reopen_window()
        if (
            type(window) is not NavWindow
            or window.scope.l1_previous_open is None
            or not _digest(window.campaign_sha256)
            or not window.instance.strip()
            or len(window.scope.members) != 10
            or len(window.requests) != 20
        ):
            raise NavGroupError("expected one approved L1 NAV window and ten independent pairs")
        self._preparing = preparing
        self._window = window
        self._open = reopen_window
        self._pair = reopen_pair
        self._latest = reopen_latest
        self._calendar = ReadCurrentExchangeCalendarPublicationUseCase(calendar_reader)
        self._audit = reopen_audit
        self._execution = reopen_execution
        self._rows = {m.fund_code: self._read(m) for m in window.scope.members}
        self._batch = NavSourceBatch(
            window.scope,
            window.requests,
            tuple(r.primary for r in self._rows.values()),
            tuple(r.link for r in self._rows.values()),
            window.verified_at,
            window.cutoff,
        )
        validate_nav_sources(self.batch, self)

    @property
    def nav_review_at(self) -> datetime:
        """Bind calendar and latest disclosure to one actually evidenced instant."""
        if not self._preparing:
            return self._window.cutoff
        checked = _utc(self._window.verified_at)
        if not checked <= datetime.now(UTC) < _utc(self._window.cutoff):
            raise NavGroupError("NAV preparation outside the verified same-day window")
        return checked

    @property
    def batch(self) -> NavSourceBatch:
        """Return the validated group for the existing ingestion and release checks."""
        return self._batch

    def _read(self, member: ApprovedNavMember) -> _Pair:
        item, latest = self._pair(member.fund_code), self._latest(member.fund_code)
        if (
            type(item) is not NavObservation
            or type(item.endpoint) is not AuthenticatedNavEndpoint
            or type(item.witness) is not ProviderDocumentResponseCapture
            or type(latest) is not NavDisclosure
        ):
            raise NavGroupError("independent NAV originals or latest disclosure unavailable")
        return _pair(self._window, member, item, latest, self.nav_review_at)

    def ingestion(self) -> NavIngestionReplay:
        """Validate all sources and exact active ingestion mappings before storage."""
        return NavIngestionReplay(self.batch, self)

    def verify_scope(self, scope: FrozenNavGroupScope) -> bool:
        """Check the active approved window, including the physical attempt ledger."""
        return scope == self._window.scope and self._open() == self._window

    def verify_requests(
        self, scope: FrozenNavGroupScope, requests: tuple[PhysicalNavRequest, ...]
    ) -> bool:
        """Reject any omission, replacement or extra attempt."""
        return scope == self._window.scope and requests == self._window.requests

    def reopen_nav_calendar(
        self, scope: FrozenNavGroupScope, exchange: str, cutoff: datetime
    ) -> CurrentPublishedExchangeCalendar:
        """Re-read the exact published calendar at the authenticated review cutoff."""
        if scope != self._window.scope or cutoff != self.nav_review_at:
            raise NavGroupError("different NAV calendar approval or cutoff")
        return self._calendar.execute(
            ReadCurrentExchangeCalendarPublicationQuery(
                CALENDAR_DATASET_KEY, exchange, cutoff.astimezone(UTC)
            )
        )

    def decode_primary(
        self, scope: FrozenNavGroupScope, request: PhysicalNavRequest
    ) -> tuple[DecodedPrimaryNavRow, ...]:
        """Return the byte range decoded from the pinned primary."""
        if scope != self._window.scope or request not in self._window.requests:
            raise NavGroupError("unknown original NAV request")
        return tuple(
            r.original for r in self._rows.values() if r.primary.request_id == request.request_id
        )

    def decode_supplement(
        self, scope: FrozenNavGroupScope, request: PhysicalNavRequest
    ) -> tuple[DecodedAvailabilityRow, ...]:
        """Return the independent page's own byte range."""
        if scope != self._window.scope or request not in self._window.requests:
            raise NavGroupError("unknown public NAV request")
        return tuple(
            r.observation
            for r in self._rows.values()
            if r.link.supplement_request_id == request.request_id
        )

    def verify_latest_public_nav(
        self,
        batch: NavSourceBatch,
        primary: PrimaryNavEvidence,
        link: NavAvailabilityBinding,
        row: DecodedAvailabilityRow,
    ) -> bool:
        """Force fresh retrieval of both originals and the independent head for this member."""
        member = ApprovedNavMember(primary.fund_code, primary.source)
        if batch != self.batch or member not in self._window.scope.members:
            return False
        fresh = self._read(member)
        return (
            fresh == self._rows[primary.fund_code]
            and fresh.primary == primary
            and fresh.link == link
            and fresh.observation == row
        )

    def reopen_ingestion(
        self, source: NavSourceBatch, primary: PrimaryNavEvidence
    ) -> NavIngestionAudit | None:
        """Reopen each real pre-insertion audit by its independent physical request ID."""
        if (
            source != self.batch
            or not self.verify_scope(source.scope)
            or primary not in source.primaries
            or self._read(ApprovedNavMember(primary.fund_code, primary.source))
            != self._rows[primary.fund_code]
        ):
            raise NavGroupError("NAV ingestion sources changed")
        return self._audit(primary.request_id)

    def verify_times(self, scope: FrozenNavGroupScope, times: NavGroupTimes) -> bool:
        """Authenticate all four clocks, including the original verification and cutoff."""
        entry = self._execution()
        return (
            type(entry) is NavExecutionRecord
            and scope == self._window.scope
            and times == entry.times
            and times.verified_at == self._window.verified_at
            and times.cutoff == self._window.cutoff
        )

    def verify_execution(self, scope: FrozenNavGroupScope, binding: NavExecutionBinding) -> bool:
        """Recheck the retained run, raw audit, payload and assigned fact for this exact group."""
        entry = self._execution()
        if (
            scope != self._window.scope
            or type(entry) is not NavExecutionRecord
            or len(entry.bindings) != 10
            or entry.bindings.count(binding) != 1
        ):
            return False
        audit = self._audit(binding.primary.request_id)
        if type(audit) is not NavIngestionAudit:
            return False
        ref = audit.reference
        return (
            ref.version == "1"
            and ref.raw_audit_id == binding.raw_audit_id
            and ref.content_hash == binding.raw_audit_hash
            and ref.run_id == binding.run_id
            and ref.ingested_run_id == binding.ingested_run_id
            and audit.payload_hash == binding.raw_payload_hash
        )

    def open_group(self, publication_id: str) -> NavOriginals | None:
        """Supply the authenticated original to the existing release and reconciliation checks."""
        entry = self._execution()
        if (
            type(entry) is not NavExecutionRecord
            or type(entry.publication) is not NavPublication
            or entry.publication.publication_id != publication_id
        ):
            return None
        if (
            entry.publication.scope_hash != self.batch.scope.scope_hash
            or entry.publication.approval_id != self.batch.scope.approval_id
            or tuple(b.primary for b in entry.bindings) != self.batch.primaries
            or not self.verify_times(self.batch.scope, entry.times)
        ):
            raise NavGroupError("NAV release does not match the authenticated archive")
        validate_nav_sources(self.batch, self)
        return NavOriginals(
            entry.publication,
            self.batch.scope,
            self.batch.requests,
            entry.bindings,
            self.batch.availability,
            entry.times,
            self,
        )
