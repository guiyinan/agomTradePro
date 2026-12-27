"""Reopen an approved NAV release and verify its members against the original source group."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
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
    NavGroupEvidenceVerifier,
    NavGroupManifest,
    NavGroupTimes,
    PhysicalNavRequest,
    validate_personal_research_nav_group,
)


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
        and original.scope.nav_date == release.nav_date,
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
    exact = tuple(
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
        for b in sorted(original.bindings, key=lambda item: item.primary.fund_code)
    )
    _require(
        exact == release.members and nav_publication_members_hash(exact) == release.members_hash,
        "original NAV execution differs from the published member",
    )
    return original
