"""Offline candidate tests. No database, effective pointer, lease or deployment."""

from dataclasses import replace
from datetime import timedelta

import pytest

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    nav_database_binding_hash,
)
from apps.data_center.application.personal_research_nav_group import (
    NavExecutionBinding,
    NavGroupError,
    NavGroupTimes,
    validate_personal_research_nav_group,
)
from apps.data_center.application.personal_research_nav_originals import verify_nav_originals
from apps.data_center.application.publication_utils import publication_member_manifest_hash
from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.control_plane import PublicationFactReference, PublicationState
from apps.data_center.domain.market_time import cn_market_date_start_utc
from apps.data_center.infrastructure.personal_research_nav_staging import (
    NavStageApproval,
    _candidate,
    stage_research_nav,
)
from scripts.reopen_research_nav import NavExecutionRecord
from tests.unit.data_center.test_personal_research_nav_execution import pool_for
from tests.unit.data_center.test_personal_research_nav_ledger import BINDING, BOOK
from tests.unit.test_reopen_research_nav import _hash, _Inputs


def _source():
    data = _Inputs()
    archive = data.open()
    batch = archive.batch
    bindings, refs = [], []
    for i, p in enumerate(batch.primaries, 1):
        audit = data.audits[p.request_id]
        a = audit.reference
        content = _hash(f"fixture-{i}".encode())
        bindings.append(
            NavExecutionBinding(
                p,
                a.run_id,
                a.ingested_run_id,
                a.raw_audit_id,
                a.content_hash,
                str(i),
                audit.payload_hash,
                content,
                p.nav_decimal,
            )
        )
        refs.append(
            PublicationFactReference(
                natural_key=f"{p.fund_code}:{p.nav_date.isoformat()}:{p.source}",
                source=p.source,
                source_record_id=p.source_record_id,
                fact_table="data_center_fund_nav_fact",
                fact_pk=str(i),
                observed_at=cn_market_date_start_utc(p.nav_date),
                raw_payload_hash=audit.payload_hash,
                fetched_at=p.fetched_at,
                fact_content_hash=content,
            )
        )
    times = NavGroupTimes(
        batch.verified_at,
        batch.verified_at + timedelta(seconds=1),
        batch.verified_at + timedelta(seconds=2),
        batch.cutoff,
    )
    data.execution = NavExecutionRecord(tuple(bindings), times, None)
    group = validate_personal_research_nav_group(
        batch.scope, batch.requests, tuple(bindings), batch.availability, times, archive
    )
    policy = PublicationPolicy(
        DatasetKey("fund.nav", "1.0", "1.0"),
        1.0,
        False,
        "block",
        ("source", "observed_at", "payload_hash"),
        10,
        "fixture-bound",
    )
    pool = pool_for(batch.scope)
    binding = replace(BINDING, pool=pool, writer_role="test_preparer")
    binding = replace(binding, binding_hash=nav_database_binding_hash(binding))
    approval = NavStageApproval(
        book=replace(BOOK, pool=pool),
        binding=binding,
        history=(),
        group=group,
        times=times,
        policy_identity=policy.identity,
        authorization_hash=_hash(b"fixture-grant"),
        execution_hash=_hash(b"fixture-run"),
        valid_until=batch.cutoff,
    )
    return data, archive, approval, tuple(bindings), tuple(refs), policy


def test_candidate_is_invisible_complete_and_bound_to_both_audits():
    data, archive, approval, bindings, refs, policy = _source()
    pair = _candidate(approval, archive, bindings, refs, policy, approval.times.published_at)
    snapshot, release = pair
    pub = snapshot.publication
    assert pub.state is PublicationState.CANDIDATE and pub.published_at is None
    assert pub.publication_key == BOOK.publication_key
    assert (
        pub.coverage.requested_count
        == pub.coverage.eligible_count
        == pub.coverage.selected_count
        == len(snapshot.members)
        == len(release.members)
        == 10
    )
    assert (
        pub.publication_hash
        == release.publication_hash
        == publication_member_manifest_hash(snapshot.members, policy_identity=policy.identity)
    )
    assert release.members[0].nav_date == data.previous
    assert release.members[-1].nav_date == data.day
    assert release.group_hash == approval.group.manifest_hash
    assert (
        release.authorization_hash == approval.authorization_hash
        and release.execution_hash == approval.execution_hash
    )
    assert [m.raw_audit_hash for m in release.members] == [b.raw_audit_hash for b in bindings]
    assert archive.open_group(release.publication_id) is None
    # Test-only custody round trip. No pointer, reservation, or transaction is issued.
    data.execution = replace(data.execution, publication=release)
    original = data.open().open_group(release.publication_id)
    assert (
        verify_nav_originals(release, original, approval.group, approval.times.published_at)
        == original
    )
    del data.rows[bindings[-1].primary.fund_code]
    with pytest.raises(NavGroupError):
        _candidate(approval, archive, bindings, refs, policy, approval.times.published_at)


def test_absent_approval_stops_before_any_database_access():
    with pytest.raises(NavExecutionError):
        stage_research_nav(archive=_Inputs().open(), reopen_approval=lambda: None)


@pytest.mark.parametrize(
    "fault",
    [
        "key",
        "partial",
        "swap",
        "expiry",
        "policy",
        "exact_time",
        "group",
        "binding",
        "authority",
        "execution",
    ],
)
def test_candidate_rejects_other_scope_or_missing_evidence(fault):
    _, archive, approval, bindings, refs, policy = _source()
    at = approval.times.published_at
    if fault == "key":
        approval = replace(approval, book=replace(approval.book, publication_key="current"))
    elif fault == "partial":
        refs = refs[:-1]
    elif fault == "swap":
        refs = (replace(refs[0], fact_pk="100"), *refs[1:])
    elif fault == "authority":
        approval = replace(approval, authorization_hash="")
    elif fault == "execution":
        approval = replace(approval, execution_hash="")
    elif fault == "binding":
        approval = replace(approval, binding=replace(approval.binding, writer_role="other"))
    elif fault == "expiry":
        at = approval.valid_until
    elif fault == "policy":
        policy = replace(policy, policy_version="other")
    elif fault == "exact_time":
        policy = replace(policy, required_evidence=(*policy.required_evidence, "available_at"))
        approval = replace(approval, policy_identity=policy.identity)
    else:
        approval = replace(approval, group=replace(approval.group, manifest_hash=_hash(b"other")))
    with pytest.raises(ValueError):
        _candidate(approval, archive, bindings, refs, policy, at)
