"""Historical disclosure windows retain exact source identities and observation times."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from apps.data_center.domain.security_disclosure_event import (
    PersistedSecurityDisclosureEvent,
    PersistedSecurityDisclosureListingCoverage,
    SecurityDisclosureEventAppendDisposition,
    SecurityDisclosureEventAppendResult,
    SecurityDisclosureEventReadScope,
    SecurityDisclosureEventType,
    SecurityDisclosureExchange,
    SecurityDisclosureListingCoverageAppendResult,
    SecurityDisclosureListingCoverageProof,
    SecurityDisclosureListingCoverageReadScope,
    SecurityDisclosureListingCoverageSnapshot,
    SecurityDisclosureListingCoverageStatus,
    SecurityDisclosureListingEntry,
    SecurityDisclosureSource,
)
from tests.unit.data_center.test_security_disclosure_event import FIRST_SEEN, RECORDED_AT, _event


@pytest.fixture
def snapshot() -> SecurityDisclosureListingCoverageSnapshot:
    document = "00000000-0000-4000-8000-000000000002"
    entry = SecurityDisclosureListingEntry(
        listing_id="00000000-0000-4000-8000-000000000001",
        announcement_id=7,
        title="Synthetic distribution notice",
        published_on=date(2026, 11, 8),
        raw_publish_time="2026-11-08 12:15:00",
        source_document_id=document,
        source_url=f"https://www.szse.cn/disclosure/{document}.pdf",
    )
    event = replace(_event(source_event_id=document), source_url=entry.source_url)
    proof = SecurityDisclosureListingCoverageProof(
        source=event.source,
        exchange=event.exchange,
        asset_code=event.asset_code,
        start_on=date(2026, 11, 1),
        end_on=entry.published_on,
        first_observed_at=FIRST_SEEN,
        verified_at=RECORDED_AT,
        announcement_count=1,
        entries=(entry,),
        first_pass_page_body_sha256=("a" * 64,),
        second_pass_page_body_sha256=("b" * 64,),
    )
    return SecurityDisclosureListingCoverageSnapshot(
        scope=SecurityDisclosureListingCoverageReadScope(
            proof.asset_code, proof.start_on, proof.end_on, RECORDED_AT
        ),
        proof=PersistedSecurityDisclosureListingCoverage(proof, RECORDED_AT),
        events=(PersistedSecurityDisclosureEvent(event, RECORDED_AT),),
        coverage_status=SecurityDisclosureListingCoverageStatus.COMPLETE,
        reason_code="complete",
    )


def test_manifest_distinguishes_second_pass_source_identity_from_two_pass_proof(
    snapshot: SecurityDisclosureListingCoverageSnapshot,
) -> None:
    proof = snapshot.proof.proof
    assert snapshot.source_scope_sha256 == proof.coverage_manifest_sha256
    assert proof.source_document_ids == (snapshot.events[0].event.source_event_id,)
    assert proof.entries[0].to_manifest_payload()["published_on"] == "2026-11-08"
    first_changed = replace(proof, first_pass_page_body_sha256=("c" * 64,))
    assert first_changed.source_manifest_sha256 == proof.source_manifest_sha256
    assert first_changed.coverage_manifest_sha256 != proof.coverage_manifest_sha256
    second_changed = replace(proof, second_pass_page_body_sha256=("d" * 64,))
    assert second_changed.source_manifest_sha256 != proof.source_manifest_sha256
    duplicate = SecurityDisclosureListingCoverageAppendResult(
        SecurityDisclosureEventAppendDisposition.DUPLICATE, snapshot.proof
    )
    assert duplicate.record.recorded_at == RECORDED_AT
    missing = replace(
        snapshot,
        proof=None,
        events=(),
        coverage_status=SecurityDisclosureListingCoverageStatus.MISSING,
    )
    assert missing.source_scope_sha256 is None


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"listing_id": 7}, "canonical UUID"),
        ({"listing_id": "bad"}, "canonical UUID"),
        ({"source_document_id": "0" * 32}, "canonical UUID"),
        ({"announcement_id": 0}, "positive"),
        ({"title": " "}, "bounded text"),
        ({"published_on": RECORDED_AT}, "date precision"),
        ({"raw_publish_time": "2026-11-07 12:15:00"}, "source date"),
        ({"source_url": "https://www.szse.cn/other.pdf"}, "does not match"),
    ],
)
def test_listing_row_rejects_changed_native_identity_and_date_precision(
    snapshot: SecurityDisclosureListingCoverageSnapshot, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(snapshot.proof.proof.entries[0], **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"source": SecurityDisclosureSource.SSE_OFFICIAL}, "official SZSE"),
        ({"exchange": SecurityDisclosureExchange.SSE}, "SZSE exchange"),
        ({"asset_code": "000001.SH"}, "canonical SZSE"),
        ({"start_on": FIRST_SEEN}, "start_on must be a date"),
        ({"start_on": date(2026, 11, 9)}, "window is reversed"),
        ({"first_observed_at": FIRST_SEEN.replace(tzinfo=None)}, "timezone-aware"),
        ({"verified_at": FIRST_SEEN - timedelta(seconds=1)}, "cannot precede"),
        ({"announcement_count": -1}, "non-negative"),
        ({"announcement_count": 0}, "exact source count"),
        ({"entries": (None,)}, "typed source row"),
        ({"end_on": date(2026, 11, 7)}, "outside the exact"),
        ({"first_pass_page_body_sha256": ()}, "response page hash"),
        ({"second_pass_page_body_sha256": ("BAD",)}, "lowercase SHA-256"),
        ({"second_pass_page_body_sha256": ("a" * 64, "b" * 64)}, "same page count"),
    ],
)
def test_incomplete_or_ambiguous_verified_listing_is_rejected(
    snapshot: SecurityDisclosureListingCoverageSnapshot, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(snapshot.proof.proof, **changes)


def test_each_listed_pdf_is_represented_once_at_the_exact_cutoff(
    snapshot: SecurityDisclosureListingCoverageSnapshot,
) -> None:
    proof = snapshot.proof.proof
    with pytest.raises(ValueError, match="unique listing"):
        replace(proof, announcement_count=2, entries=proof.entries * 2)
    for events in ((), snapshot.events * 2):
        with pytest.raises(ValueError, match="each listed PDF exactly once"):
            replace(snapshot, events=events)
    with pytest.raises(ValueError, match="requires a persisted proof"):
        replace(snapshot, proof=None)
    with pytest.raises(ValueError, match="exact persisted knowledge cutoff"):
        replace(snapshot, scope=replace(snapshot.scope, as_of=RECORDED_AT + timedelta(seconds=1)))
    event = snapshot.events[0]
    for changes, message in [
        ({"event_type": SecurityDisclosureEventType.UNKNOWN}, "unknown event classification"),
        ({"source_url": "https://www.szse.cn/other.pdf"}, "exact listed event identity"),
    ]:
        with pytest.raises(ValueError, match=message):
            replace(snapshot, events=(replace(event, event=replace(event.event, **changes)),))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"asset_code": "301237.SH"}, "canonical SZSE"),
        ({"end_on": FIRST_SEEN}, "end_on must be a date"),
        ({"end_on": date(2026, 10, 31)}, "window is reversed"),
        ({"as_of": RECORDED_AT.replace(tzinfo=None)}, "timezone-aware"),
    ],
)
def test_historical_scope_preserves_exchange_date_and_clock(
    snapshot: SecurityDisclosureListingCoverageSnapshot, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(snapshot.scope, **changes)


def test_record_times_and_append_outcomes_cannot_fabricate_disclosure_evidence(
    snapshot: SecurityDisclosureListingCoverageSnapshot,
) -> None:
    with pytest.raises(ValueError, match="cannot precede listing verification"):
        replace(snapshot.proof, recorded_at=FIRST_SEEN)
    with pytest.raises(ValueError, match="cannot precede source availability"):
        replace(snapshot.events[0], recorded_at=FIRST_SEEN - timedelta(seconds=1))
    with pytest.raises(ValueError, match="exact append outcome"):
        SecurityDisclosureListingCoverageAppendResult("stored", snapshot.proof)
    with pytest.raises(ValueError, match="persisted security disclosure listing proof"):
        SecurityDisclosureListingCoverageAppendResult(
            SecurityDisclosureEventAppendDisposition.STORED, snapshot.events[0]
        )
    assert (
        SecurityDisclosureEventReadScope(
            FIRST_SEEN, SecurityDisclosureExchange.SSE, "600001.SH"
        ).asset_code
        == "600001.SH"
    )
    with pytest.raises(ValueError, match="filters disagree"):
        SecurityDisclosureEventReadScope(FIRST_SEEN, SecurityDisclosureExchange.SSE, "301237.SZ")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"source": "szse_official"}, "official exchange disclosure source"),
        ({"exchange": "SZSE"}, "exact supported exchange"),
        ({"source": SecurityDisclosureSource.SSE_OFFICIAL}, "source and exchange"),
        ({"event_type": "unknown"}, "disclosure event taxonomy"),
        ({"first_seen_at": FIRST_SEEN.date()}, "timezone-aware datetime"),
        ({"announced_at": "2026-11-08"}, "preserve a source date"),
        ({"announced_at": FIRST_SEEN.replace(tzinfo=None)}, "timezone-aware"),
        ({"source_available_at": RECORDED_AT}, "cannot follow first_seen_at"),
    ],
)
def test_disclosure_event_requires_exact_source_and_source_clock_types(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(_event(), **changes)


def test_disclosure_query_checks_typed_filters_and_allows_an_unscoped_read() -> None:
    assert SecurityDisclosureEventReadScope(FIRST_SEEN).asset_code is None
    assert SecurityDisclosureEventReadScope(FIRST_SEEN, asset_code="301237.SZ").exchange is None
    for changes, message in [
        ({"as_of": FIRST_SEEN.date()}, "timezone-aware"),
        ({"exchange": "SZSE"}, "exact supported exchange"),
        ({"asset_code": "301237"}, "canonical SSE or SZSE"),
    ]:
        with pytest.raises(ValueError, match=message):
            replace(SecurityDisclosureEventReadScope(FIRST_SEEN), **changes)


def test_snapshot_rejects_untyped_records_and_mismatched_dates(
    snapshot: SecurityDisclosureListingCoverageSnapshot,
) -> None:
    for field, value, message in [
        ("scope", {}, "exact listing coverage read request"),
        ("proof", {}, "persisted official listing proof"),
        ("events", ({},), "persisted official disclosure facts"),
        ("coverage_status", "complete", "recognized status"),
        ("scope", replace(snapshot.scope, asset_code="301238.SZ"), "knowledge cutoff"),
    ]:
        with pytest.raises(ValueError, match=message):
            replace(snapshot, **{field: value})
    for record, field, message in [
        (snapshot.proof, "proof", "exact security disclosure listing proof"),
        (snapshot.events[0], "event", "must be a SecurityDisclosureEvent"),
    ]:
        with pytest.raises(ValueError, match=message):
            replace(record, **{field: {}})
        for invalid_clock in (RECORDED_AT.date(), RECORDED_AT.replace(tzinfo=None)):
            with pytest.raises(ValueError, match="timezone-aware"):
                replace(record, recorded_at=invalid_clock)
    with pytest.raises(ValueError, match="exact append outcome"):
        SecurityDisclosureEventAppendResult("stored", snapshot.events[0])
    with pytest.raises(ValueError, match="persisted security disclosure event"):
        SecurityDisclosureEventAppendResult(
            SecurityDisclosureEventAppendDisposition.STORED, snapshot.proof
        )
