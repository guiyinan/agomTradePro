"""Exact original-to-release correspondence for the isolated research group."""

from dataclasses import replace
from datetime import timedelta

import pytest

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    NavPublicationMember,
    nav_publication_members_hash,
)
from apps.data_center.application.personal_research_nav_group import (
    NavGroupError,
    NavSourceBatch,
    validate_personal_research_nav_group,
)
from apps.data_center.application.personal_research_nav_originals import (
    NavIngestionAudit,
    NavIngestionReplay,
    NavOriginals,
    verify_nav_originals,
)
from apps.data_center.domain.entities import RawAuditReference
from tests.unit.data_center.test_personal_research_nav_execution import publication
from tests.unit.data_center.test_personal_research_nav_group import SyntheticTrust, fixture


def material():
    scope, requests, bindings, availability, times, trust = fixture()
    manifest = validate_personal_research_nav_group(
        scope, requests, bindings, availability, times, trust
    )
    members = tuple(
        NavPublicationMember(
            b.primary.fund_code,
            b.primary.nav_date,
            b.primary.source,
            b.fact_id,
            b.fact_content_hash,
            b.raw_audit_id,
            b.raw_audit_hash,
            b.run_id,
            b.ingested_run_id,
            b.raw_payload_hash,
        )
        for b in bindings
    )
    release = replace(
        publication(scope, manifest.manifest_hash, 51),
        members=members,
        members_hash=nav_publication_members_hash(members),
    )
    original = NavOriginals(release, scope, requests, bindings, availability, times, trust)
    return release, original, manifest


def test_recomputes_group_from_originals_before_member_binding():
    release, original, manifest = material()
    assert (
        verify_nav_originals(release, original, manifest, original.times.published_at) == original
    )
    original.verifier.execution_scope = None
    with pytest.raises(NavGroupError):
        verify_nav_originals(release, original, manifest, original.times.published_at)


@pytest.mark.parametrize(
    "field",
    [
        "fact_id",
        "fact_content_hash",
        "raw_audit_id",
        "raw_audit_hash",
        "run_id",
        "ingested_run_id",
        "source",
        "fund_code",
        "raw_payload_hash",
    ],
)
def test_unchanged_manifest_cannot_cover_member_substitution(field):
    release, original, manifest = material()
    one, two, *rest = release.members
    members = (
        replace(
            one,
            **{
                field: (
                    getattr(two, field) if getattr(two, field) != getattr(one, field) else "other"
                )
            },
        ),
        two,
        *rest,
    )
    changed = replace(release, members=members, members_hash=nav_publication_members_hash(members))
    with pytest.raises(NavExecutionError):
        verify_nav_originals(
            changed, replace(original, publication=changed), manifest, original.times.published_at
        )


def test_original_approval_time_and_identity_cannot_be_replaced():
    release, original, manifest = material()
    for changed in (
        replace(release, approval_id="successor"),
        replace(release, authorization_hash="d" * 64),
        replace(release, execution_hash="f" * 64),
        replace(release, publication_hash="1" * 64),
    ):
        with pytest.raises(NavExecutionError):
            verify_nav_originals(changed, original, manifest, original.times.published_at)
    with pytest.raises(NavExecutionError):
        verify_nav_originals(
            release, original, manifest, original.times.issued_at - timedelta(seconds=1)
        )
    with pytest.raises(NavExecutionError):
        verify_nav_originals(release, None, manifest, original.times.published_at)
    with pytest.raises(NavExecutionError):
        verify_nav_originals(
            release,
            original,
            replace(manifest, physical_request_count=20),
            original.times.published_at,
        )


class IngestArchive(SyntheticTrust):
    """Test authority with real-shaped audit references, no fact identities."""

    def __init__(self, source, audits):
        super().__init__(source.scope, source.requests, (), None)
        self.source = source
        self.audits = audits

    def reopen_ingestion(self, source, primary):
        if source != self.source:
            return None
        return self.audits.get(primary.request_id)


def ingestion():
    scope, requests, bindings, links, times, _ = fixture()
    source = NavSourceBatch(
        scope, requests, tuple(b.primary for b in bindings), links, times.verified_at, times.cutoff
    )
    audits = {
        b.primary.request_id: NavIngestionAudit(
            RawAuditReference(b.raw_audit_id, "1", b.raw_audit_hash, b.run_id, b.ingested_run_id),
            b.raw_payload_hash,
        )
        for b in bindings
    }
    return source, IngestArchive(source, audits)


def test_replay_nav_sources_before_fact_identity_exists():
    source, archive = ingestion()
    replay = NavIngestionReplay(source, archive)
    assert len(replay.facts) == 10
    for primary, fact, link in zip(
        source.primaries, replay.facts, source.availability, strict=True
    ):
        pin = archive.audits[primary.request_id]
        assert replay.verify(fact) and replay.reopen_audit(fact) == pin.reference
        assert fact.raw_payload_hash == pin.payload_hash != primary.body_hash
        assert fact.available_at == link.available_at and fact.fetched_at == primary.fetched_at
    changed = replace(replay.facts[0], nav=1.0)
    assert not replay.verify(changed) and replay.reopen_audit(changed) is None
    replay.facts[0].extra["forged"] = True
    assert replay.facts[0].extra == {}
    assert not replay.verify(replace(replay.facts[0], extra={"forged": True}))
    archive.audits.clear()
    with pytest.raises(NavGroupError):
        replay.reopen_audit(replay.facts[0])


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "duplicate",
        "body",
        "clock",
        "approval",
        "audit",
        "run",
        "ledger",
        "row",
        "cutoff",
        "link",
    ],
)
def test_nav_source_replay_rejects_incomplete_or_mixed_custody(fault):
    source, archive = ingestion()
    if fault == "missing":
        source = replace(source, primaries=source.primaries[:-1])
    if fault == "duplicate":
        source = replace(source, primaries=source.primaries[:-1] + source.primaries[:1])
    if fault == "body":
        source = replace(
            source,
            requests=(replace(source.requests[0], body_bytes=b"other"),) + source.requests[1:],
        )
    if fault == "clock":
        source = replace(source, verified_at=source.requests[0].completed_at)
    if fault == "approval":
        archive.scope = None
    if fault == "audit":
        archive.audits["request-0"] = archive.audits["request-1"]
    if fault == "run":
        pin = archive.audits["request-0"]
        archive.audits["request-0"] = replace(
            pin, reference=replace(pin.reference, ingested_run_id="none")
        )
    if fault == "ledger":
        archive.request_scope = None
    if fault == "row":
        source = replace(
            source,
            primaries=(replace(source.primaries[0], row_hash="0" * 64),) + source.primaries[1:],
        )
    if fault == "cutoff":
        source = replace(source, cutoff=source.verified_at - timedelta(microseconds=1))
    if fault == "link":
        source = replace(
            source,
            availability=(replace(source.availability[0], available_at=source.verified_at),)
            + source.availability[1:],
        )
    archive.source = source
    with pytest.raises(NavGroupError):
        NavIngestionReplay(source, archive)


def l1_ingestion():
    from datetime import date

    from tests.unit.test_review_personal_etf_close import _calendar

    day, friday = date(2026, 12, 21), date(2026, 12, 18)
    scope, requests, bindings, links, times, _ = fixture(day, previous_open=friday)
    source = NavSourceBatch(
        scope, requests, tuple(b.primary for b in bindings), links, times.verified_at, times.cutoff
    )
    _, strict = ingestion()

    class Witness(IngestArchive):
        previous = friday
        latest = True

        def reopen_nav_calendar(self, frozen, exchange, cutoff):
            return _calendar(day=day, exchange=exchange, previous_open=self.previous, cutoff=cutoff)

        def verify_latest_public_nav(self, batch, primary, link, row):
            return (
                self.latest
                and batch == self.source
                and link in links
                and link.primary_request_id == primary.request_id
                and link.availability_evidence_id == row.evidence_id
            )

    return source, Witness(source, strict.audits)


def test_l1_mixed_calendar_days_and_unknown_release_stay_bound_to_public_evidence():
    from datetime import date

    source, witness = l1_ingestion()
    day, friday = date(2026, 12, 21), date(2026, 12, 18)
    links = source.availability
    replay = NavIngestionReplay(source, witness)
    old, exact, *_ = replay.facts
    assert old.nav_date == friday and old.available_at is None
    assert old.extra["l1_available_by"] == links[0].available_by.isoformat()
    assert exact.nav_date == day and exact.available_at == links[1].available_at
    assert not replay.verify(replace(old, available_at=old.fetched_at))
    witness.latest = False
    with pytest.raises(NavGroupError):
        replay.require_batch(replay.facts)
    witness.latest = True
    witness.previous = date(2026, 12, 20)
    with pytest.raises(NavGroupError):
        NavIngestionReplay(source, witness)
    with pytest.raises(NavGroupError):
        NavIngestionReplay(source, IngestArchive(source, witness.audits))
