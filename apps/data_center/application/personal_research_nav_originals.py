"""Reopen an approved NAV release and verify its members against the original source group."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    NavPublication,
    NavPublicationMember,
    _require,
    _utc,
    nav_publication_members_hash,
)
from apps.data_center.application.personal_research_nav_group import (
    FrozenNavGroupScope,
    NavAvailabilityBinding,
    NavExecutionBinding,
    NavGroupError,
    NavGroupEvidenceVerifier,
    NavGroupManifest,
    NavGroupTimes,
    NavSourceBatch,
    NavSourceVerifier,
    PhysicalNavRequest,
    PrimaryNavEvidence,
    _digest,
    _positive_id,
    _uuid,
    l1_nav_proof_hash,
    validate_nav_sources,
    validate_personal_research_nav_group,
)
from apps.data_center.domain.entities import FundNavFact, RawAuditReference
from shared.numeric import safe_float


@dataclass(frozen=True, slots=True)
class NavIngestionAudit:
    """An independent raw audit and payload digest, never derived from the NAV body."""

    reference: RawAuditReference
    payload_hash: str


class NavIngestionVerifier(NavSourceVerifier, Protocol):
    """The authenticated ingest controller owns approvals, originals and actual runs."""

    def reopen_ingestion(
        self, source: NavSourceBatch, primary: PrimaryNavEvidence
    ) -> NavIngestionAudit | None:
        """Reopen the exact primary request, availability link, clocks and ingest runs.

        Authenticate the complete batch, verified_at and cutoff against the active
        registration on each read. Never substitute an audit selected by the caller.
        """
        ...


@dataclass(frozen=True, slots=True)
class _IngestionRow:
    primary: PrimaryNavEvidence
    link: NavAvailabilityBinding
    proof_hash: str | None
    audit: NavIngestionAudit

    def fact(self) -> FundNavFact:
        """Construct only the verified unit NAV, without mutable shared metadata."""
        p = self.primary
        value = safe_float(p.nav_decimal)
        if value is None or Decimal(str(value)) != p.nav_decimal:
            raise NavGroupError("NAV conversion would change the original value")
        return FundNavFact(
            fund_code=p.fund_code,
            nav_date=p.nav_date,
            source=p.source,
            nav=value,
            available_at=self.link.available_at,
            extra=l1_nav_extra(self.link, self.proof_hash),
            fetched_at=p.fetched_at,
            source_record_id=p.source_record_id,
            raw_payload_hash=self.audit.payload_hash,
        )


def l1_nav_extra(link: NavAvailabilityBinding, proof_hash: str | None) -> dict[str, str]:
    """Store a bound independently of the exact availability column."""
    if proof_hash is None:
        return {}
    extra = {"l1_nav_proof_hash": proof_hash}
    if link.available_by is not None:
        extra["l1_available_by"] = _utc(link.available_by).isoformat()
    return extra


class NavIngestionReplay:
    """Bind the existing NAV repository callbacks before database-assigned fact IDs exist.

    This is source evidence only. It grants no write, lease or publication authority.
    """

    def __init__(self, source: NavSourceBatch, verifier: NavIngestionVerifier) -> None:
        """Require a complete authenticated ten-member source batch before exposing rows."""
        validate_nav_sources(source, verifier)
        requests = {r.request_id: r for r in source.requests}
        links = {a.primary_request_id: a for a in source.availability}
        rows: dict[str, _IngestionRow] = {}
        for p in sorted(source.primaries, key=lambda row: row.fund_code):
            request = requests[p.request_id]
            audit = verifier.reopen_ingestion(source, p)
            if (
                type(audit) is not NavIngestionAudit
                or type(audit.reference) is not RawAuditReference
            ):
                raise NavGroupError("authenticated NAV ingestion audit is missing")
            ref = audit.reference
            if not (
                _digest(audit.payload_hash)
                and _positive_id(ref.raw_audit_id)
                and ref.raw_audit_id == request.audit_ref
                and ref.content_hash == request.audit_hash
                and ref.version == "1"
                and _uuid(ref.run_id)
                and _uuid(ref.ingested_run_id)
            ):
                raise NavGroupError("NAV ingestion audit does not match the original request")
            link = links[p.request_id]
            row = _IngestionRow(p, link, l1_nav_proof_hash(source.scope, p, link), audit)
            row.fact()
            rows[p.fund_code] = row
        self._source = source
        self._verifier = verifier
        self._rows = rows

    @property
    def facts(self) -> tuple[FundNavFact, ...]:
        """Return fresh copies in frozen code order for a single batch operation."""
        return tuple(row.fact() for row in self._rows.values())

    def require_batch(self, facts: Sequence[FundNavFact]) -> None:
        """Reject a partial or repeated group before deduplication and recheck custody."""
        if (
            len(facts) != len(self._rows)
            or not all(self.verify(fact) for fact in facts)
            or {fact.fund_code for fact in facts} != set(self._rows)
        ):
            raise NavGroupError("expected each approved NAV exactly once")
        validate_nav_sources(self._source, self._verifier)

    @property
    def primaries(self) -> tuple[PrimaryNavEvidence, ...]:
        """Return the retained primary identities in the same frozen order as facts."""
        return tuple(row.primary for row in self._rows.values())

    def verify(self, fact: FundNavFact) -> bool:
        """Accept only an exact pre-ingestion row, including both original clocks."""
        if type(fact) is not FundNavFact or type(fact.nav) is not float:
            return False
        row = self._rows.get(fact.fund_code)
        return row is not None and row.fact() == fact

    def reopen_audit(self, fact: FundNavFact) -> RawAuditReference | None:
        """Recheck the independent ingest mapping on each repository audit lookup."""
        if not self.verify(fact):
            return None
        row = self._rows[fact.fund_code]
        fresh = self._verifier.reopen_ingestion(self._source, row.primary)
        if type(fresh) is not NavIngestionAudit or fresh != row.audit:
            raise NavGroupError("NAV ingestion evidence changed after verification")
        return row.audit.reference


@dataclass(frozen=True, slots=True)
class NavOriginals:
    """Independently retained release and original evidence, never reconstructed from a request."""

    publication: NavPublication
    scope: FrozenNavGroupScope
    requests: tuple[PhysicalNavRequest, ...]
    bindings: tuple[NavExecutionBinding, ...]
    availability: tuple[NavAvailabilityBinding, ...]
    times: NavGroupTimes
    verifier: NavGroupEvidenceVerifier


class NavGroupArchive(Protocol):
    """Independent source of each release's own original approval and evidence."""

    def open_group(self, publication_id: str) -> NavOriginals | None:
        """Authenticate the original release, subject, approval and execution for this ID.

        Supply the independently pinned verifier for that exact historical scope.
        A caller-provided release, current approval or matching hash is insufficient.
        """
        ...


def nav_members_from_bindings(
    bindings: tuple[NavExecutionBinding, ...],
) -> tuple[NavPublicationMember, ...]:
    """Bind each sealed member to its original execution, in approved fund order."""
    return tuple(
        NavPublicationMember(
            fund_code=b.primary.fund_code,
            nav_date=b.primary.nav_date,
            source=b.primary.source,
            fact_id=b.fact_id,
            fact_content_hash=b.fact_content_hash,
            raw_audit_id=b.raw_audit_id,
            raw_audit_hash=b.raw_audit_hash,
            run_id=b.run_id,
            ingested_run_id=b.ingested_run_id,
            raw_payload_hash=b.raw_payload_hash,
        )
        for b in sorted(bindings, key=lambda item: item.primary.fund_code)
    )


def verify_nav_originals(
    release: NavPublication,
    original: NavOriginals | None,
    manifest: NavGroupManifest,
    activated_at: datetime,
) -> NavOriginals:
    """Revalidate every original response and compare all ten members to the approved release."""
    if type(original) is not NavOriginals or original.verifier is None:
        raise NavExecutionError("original NAV evidence is missing")
    _require(
        original.publication == release
        and original.scope.approval_id == release.approval_id
        and original.scope.scope_hash == release.scope_hash
        and original.scope.nav_date == release.nav_date
        and original.scope.l1_previous_open == release.l1_previous_open,
        "original NAV approval or release differs",
    )
    verified = validate_personal_research_nav_group(
        original.scope,
        original.requests,
        original.bindings,
        original.availability,
        original.times,
        original.verifier,
    )
    _require(
        verified == manifest
        and verified.manifest_hash == release.group_hash
        and _utc(original.times.published_at) <= _utc(activated_at) <= _utc(original.times.cutoff),
        "original NAV group or publication time differs",
    )
    exact = nav_members_from_bindings(original.bindings)
    _require(
        exact == release.members and nav_publication_members_hash(exact) == release.members_hash,
        "original NAV execution differs from the published member",
    )
    return original
