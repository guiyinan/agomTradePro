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
    validate_personal_research_nav_group,
)
from apps.data_center.application.personal_research_nav_originals import (
    NavOriginals,
    verify_nav_originals,
)
from tests.unit.data_center.test_personal_research_nav_execution import publication
from tests.unit.data_center.test_personal_research_nav_group import fixture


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
