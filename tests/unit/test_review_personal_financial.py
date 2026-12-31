"""Offline L1 comparisons of published research output with independent native evidence."""

import hashlib
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest

from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose,
)
from apps.data_center.application.publication_gate_metadata import publication_gate_metadata
from apps.data_center.application.publication_utils import (
    current_publication_id_for_hash,
    publication_hash,
    publication_member_from_reference,
)
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    CoverageSnapshot,
    PublicationState,
)
from apps.data_center.domain.financial_market_dates import MARKET_DATE_REHEARSAL_VERSION
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.equity.application.research_snapshot import (
    EquityResearchSnapshotRequest,
    EquityResearchSnapshotUseCase,
)
from scripts.review_personal_financial import (
    FinancialAmendmentReview,
    FinancialReadbackEvidence,
    IssuerListingPass,
    IssuerNotice,
    PersonnelDisposition,
    verify_amendment_review,
    verify_financial_readback,
)
from tests.unit.data_center.test_financial_market_dates import ACTIVE, _read, _renewed
from tests.unit.equity.test_research_snapshot_use_case import FakeResearchSnapshotReader

METRICS = tuple((f"metric_{i}", "fixture_unit") for i in range(10))


@pytest.fixture
def evidence():
    # Independent test-only publication policy. Neither policy 3 nor an isolated
    # market candidate is valid current evidence for these date-only fixtures.
    read = _renewed(_read(metrics=METRICS), minutes=450)
    policy = replace(
        ACTIVE,
        policy_version="test-only",
        required_evidence=(
            "source",
            "observed_at",
            "available_at",
            "fetched_at",
            "source_record_id",
            "raw_payload_hash",
            "raw_payload_scope",
            "fact_content_hash",
        ),
    )
    code = read.active_codes[0]
    refs = tuple(sorted((f.reference for f in read.facts), key=lambda r: r.natural_key))
    digest = publication_hash(refs, policy_identity=policy.identity)
    dataset = policy.dataset.value
    pid = current_publication_id_for_hash(dataset, "current", digest)
    members = tuple(
        publication_member_from_reference(
            r, member_id=str(uuid4()), publication_id=pid, dataset_key=dataset
        )
        for r in refs
    )
    published = read.as_of - timedelta(minutes=1)
    coverage = CoverageSnapshot(
        str(uuid4()), pid, len(refs), len(refs), len(refs), generated_at=published
    )
    publication = CanonicalPublication(
        pid,
        dataset,
        "current",
        policy.identity,
        PublicationState.PUBLISHED,
        "akshare",
        digest,
        coverage,
        member_count=len(refs),
        as_of=max(r.observed_at for r in refs),
        published_at=published,
        run_id=str(uuid4()),
    )
    filing = read.filings[0]
    return FinancialReadbackEvidence(
        asset_code=code,
        period_end=filing.period_end,
        period_type=filing.period_type,
        session=read.as_of.date(),
        cutoff=read.as_of,
        freshness_seconds=90 * 86400,
        reopen_amendments=_review,
        metrics=frozenset(k for k, _ in METRICS),
        matrix=read.matrix,
        filing=filing,
        discovery=read.scope.items[0],
        writer=read.run_id,
        calendar=read.calendars[0],
        original_calendars=read.resolution_calendars,
        publication=publication,
        policy=policy,
        members=members,
        fact_hashes={(r.fact_table, r.fact_pk): r.fact_content_hash for r in refs},
        facts=tuple(f for f in read.facts if f.stored.fact.asset_code == code),
    )


def _rows(e):
    return [f.stored.fact.to_dict() for f in reversed(e.facts)]


def _snapshot(e, rows=None, **changes):
    reader = FakeResearchSnapshotReader()
    reader.identity = {"code": e.asset_code, "is_active": True}
    reader.overrides["financials"] = {
        **publication_gate_metadata(
            e.publication,
            requested_dataset_key="equity.financial.fact",
            requested_publication_key="current",
        ),
        "freshness_status": "fresh",
        "freshness_scope": "asset",
        "asset_code": e.asset_code,
        "rows": _rows(e) if rows is None else rows,
        **changes,
    }
    return EquityResearchSnapshotUseCase(reader).execute(
        EquityResearchSnapshotRequest(e.asset_code)
    )


def _check(snapshot, evidence):
    return verify_financial_readback(
        snapshot, evidence, verifier=Mock(verify=Mock(return_value=True))
    )


def test_exact_report_group_returns_no_authorization(evidence):
    verifier = Mock(verify=Mock(return_value=True))
    assert verify_financial_readback(_snapshot(evidence), evidence, verifier=verifier) is None
    assert len(verifier.verify.call_args_list) == len(METRICS)
    for call, item in zip(verifier.verify.call_args_list, evidence.facts, strict=True):
        fact, request = call.args
        assert fact == item.stored.fact
        assert request.known_at == evidence.cutoff
        assert request.purpose is FinancialNumericVerificationPurpose.POINT_IN_TIME_READ


@pytest.mark.parametrize("result", [False, 1, None])
def test_unqualified_original_blocks(evidence, result):
    verifier = Mock(verify=Mock(return_value=result))
    with pytest.raises(ValueError, match="financial_qualification"):
        verify_financial_readback(_snapshot(evidence), evidence, verifier=verifier)


@pytest.mark.parametrize(
    "change",
    [
        {"report_date": None},
        {"report_date": "2026-06-30"},
        {"period_end": "2025-09-30"},
        {"period_type": "annual"},
        {"asset_code": "000002.SZ"},
        {"unit": "incorrect"},
        {"source": "other"},
        {"value": 1.25},
        {"value": "1.250000000000000001"},
        {"available_at": "2026-11-10T01:30:00+00:00"},
        {"fetched_at": "2026-11-30T00:00:00+00:00"},
        {"numeric_schema": "legacy-decimal-v1"},
        {"numeric_evidence": None},
        {"decision_evidence": None},
        {"source_evidence": None},
        {"must_not_use_for_decision": True},
    ],
)
def test_financial_payload_discrepancy_isolated(evidence, change):
    rows = _rows(evidence)
    rows[0].update(change)
    with pytest.raises(ValueError):
        _check(_snapshot(evidence, rows), evidence)


@pytest.mark.parametrize("field", ["source", "witness", "type", "numeric", "legacy"])
def test_fresh_section_does_not_prove_qualified_date(evidence, field):
    rows = _rows(evidence)
    row = rows[-1]
    if field == "source":
        row["source_evidence"]["announced_at"] = row["available_at"]
    elif field == "witness":
        row["decision_evidence"]["source_time_witness_v3"]["availability"]["known_at"] = row[
            "available_at"
        ]
    elif field == "type":
        row["decision_evidence"]["source_time_witness_v3"]["financial_row"][
            "matched_row_count"
        ] = True
    elif field == "numeric":
        row["numeric_evidence"]["body_sha256"] = "0" * 64
    else:
        row.pop("numeric_schema")
        row.pop("numeric_evidence")
        row.update(decision_evidence=None, source_evidence=None, available_at=None)
    snap = _snapshot(evidence, rows)
    assert snap.sections["financials"].status == "fresh"
    with pytest.raises(ValueError, match="financial_row"):
        _check(snap, evidence)


@pytest.mark.parametrize("kind", ["missing", "duplicate", "extra", "truncated"])
def test_exact_frozen_metric_coverage(evidence, kind):
    rows = _rows(evidence)
    if kind == "duplicate":
        rows[0] = rows[1]
    if kind == "missing":
        rows.pop()
    if kind == "extra":
        rows.append(dict(rows[0], metric_code="other"))
    if kind == "truncated":
        evidence = replace(
            evidence,
            facts=evidence.facts[:-1],
            matrix=replace(evidence.matrix, fields=evidence.matrix.fields[:-1]),
        )
        rows = _rows(evidence)
    with pytest.raises(ValueError):
        _check(_snapshot(evidence, rows), evidence)


@pytest.mark.parametrize(
    "gate",
    [
        {"publication_id": "other"},
        {"policy_identity": "stale"},
        {"publication_run_id": "another"},
        {"must_not_use_for_decision": True},
        {"freshness_status": "stale"},
        {"blocked_reason": "hold"},
        {"publication_outcome": "partial"},
        {"published_at": None},
        {"asset_code": "000002.SZ"},
        {"freshness_scope": "dataset"},
    ],
)
def test_independent_financial_publication_required(evidence, gate):
    with pytest.raises(ValueError):
        _check(_snapshot(evidence, **gate), evidence)


@pytest.mark.parametrize(
    "kind",
    [
        "clock",
        "day",
        "intraday",
        "issuer",
        "calendar",
        "expired",
        "legacy",
        "rehearsal",
        "coverage",
        "fact",
        "writer",
        "value",
        "period",
        "held",
        "conflict",
        "snapshot",
        "unit",
        "matrix",
        "numeric",
        "missing_original",
    ],
)
def test_evidence_failures_do_not_inherit_snapshot_status(evidence, kind):
    e = evidence
    first, *tail = e.facts
    other = e.members[-1]
    if kind == "clock":
        e = replace(e, cutoff=e.cutoff.replace(tzinfo=None))
    if kind == "day":
        e = replace(e, session=e.session - timedelta(days=1))
    if kind == "intraday":
        e = replace(e, cutoff=e.cutoff.replace(hour=6))
    if kind == "issuer":
        e = replace(
            e, filing=replace(e.filing, notice_date=e.filing.notice_date - timedelta(days=2))
        )
    if kind == "calendar":
        e = replace(e, calendar=e.original_calendars[0])
    if kind == "expired":
        e = replace(e, cutoff=e.calendar.record.window.valid_until)
    if kind == "legacy":
        e = replace(e, policy=ACTIVE)
    if kind == "rehearsal":
        e = replace(e, policy=replace(e.policy, policy_version=MARKET_DATE_REHEARSAL_VERSION))
    if kind == "coverage":
        e = replace(e, members=e.members[:-1])
    if kind == "fact":
        e = replace(e, fact_hashes={**e.fact_hashes, (other.fact_table, other.fact_pk): "f" * 64})
    if kind == "writer":
        e = replace(e, writer=uuid4())
    if kind == "value":
        e = replace(e, facts=(replace(first, issuer_value=Decimal("1.24")), *tail))
    if kind == "period":
        e = replace(e, period_end=e.period_end - timedelta(days=1))
    if kind == "held":
        e = replace(e, filing=replace(e.filing, known_at=e.cutoff + timedelta(seconds=1)))
    if kind == "conflict":
        e = replace(e, publication=replace(e.publication, conflict_count=1))
    if kind == "snapshot":
        e = replace(e, publication=replace(e.publication, state=PublicationState.CANDIDATE))
    if kind == "unit":
        e = replace(e, facts=(replace(first, unit="different"), *tail))
    if kind == "matrix":
        e = replace(e, metrics=frozenset())
    if kind == "numeric":
        e = replace(e, facts=(replace(first, context=()), *tail))
    if kind == "missing_original":
        e = replace(e, original_calendars=())
    with pytest.raises(ValueError):
        _check(_snapshot(evidence), e)


@pytest.mark.parametrize("status", [False, None, 1])
def test_pending_amendment_blocks_before_original_verification(evidence, status):
    review = Mock(return_value=status)
    verifier = Mock()
    with pytest.raises(ValueError, match="financial_amendment_hold"):
        verify_financial_readback(
            _snapshot(evidence), replace(evidence, reopen_amendments=review), verifier=verifier
        )
    review.assert_called_once_with(evidence.filing, evidence.cutoff)
    verifier.verify.assert_not_called()


@pytest.mark.parametrize("budget", [1, 0, True])
def test_observation_age_is_independent_of_fresh_label(evidence, budget):
    with pytest.raises(ValueError, match="financial_stale|financial_freshness"):
        _check(_snapshot(evidence), replace(evidence, freshness_seconds=budget))


def test_personal_read_rejects_attachment_instead_of_announcement(evidence):
    """A valid native fact and date cannot repair an issuer identity mismatch."""
    verifier = Mock(verify=Mock(return_value=True))
    filing = replace(evidence.filing, announcement_id=str(uuid4()))
    with pytest.raises(ValueError, match="issuer listing"):
        verify_financial_readback(
            _snapshot(evidence), replace(evidence, filing=filing), verifier=verifier
        )
    verifier.verify.assert_not_called()


def test_boolean_only_does_not_prove_review_coverage(evidence):
    """An unbound yes cannot substitute for a reopened listing pair."""
    with pytest.raises(ValueError, match="financial_amendment"):
        _check(_snapshot(evidence), replace(evidence, reopen_amendments=lambda *_: True))


def _review(filing, cutoff):
    entry = filing.szse_listing
    row = IssuerNotice(
        filing.announcement_id,
        entry.title if entry else "三季度报告",
        filing.notice_date,
        entry.source_url if entry else "https://example.org/filing.pdf",
    )
    first = IssuerListingPass(
        filing.asset_code,
        filing.period_end + timedelta(days=1),
        cutoff.date(),
        "1" * 64,
        cutoff - timedelta(seconds=2),
        (row,),
    )
    second = replace(first, request_sha256="2" * 64, completed_at=cutoff - timedelta(seconds=1))
    return FinancialAmendmentReview(filing, row.source_url, first, second, (), True)


def _personnel(e):
    review = _review(e.filing, e.cutoff)
    note = IssuerNotice(
        "other",
        "关于变更持续督导独立财务顾问主办人的公告",
        e.session,
        "https://example.org/adviser.pdf",
    )
    data = b"%PDF-test%%EOF"
    proof = PersonnelDisposition(
        e.asset_code, note, hashlib.sha256(data).hexdigest(), data, e.cutoff
    )
    return _append(review, note, proof)


def _append(review, note, *proof):
    rows = review.first.notices + (note,)
    return replace(
        review,
        first=replace(review.first, notices=rows),
        second=replace(review.second, notices=rows),
        personnel=proof,
    )


def test_personnel_review_requires_the_bound_original(evidence):
    review = _personnel(evidence)
    _check(_snapshot(evidence), replace(evidence, reopen_amendments=Mock(return_value=review)))
    (proof,) = review.personnel
    for change in (
        (),
        (proof, proof),
        (replace(proof, asset_code="other"),),
        (replace(proof, notice=replace(proof.notice, title="other")),),
        (replace(proof, document=b"%PDF-other%%EOF"),),
        (replace(proof, known_at=evidence.cutoff + timedelta(seconds=1)),),
    ):
        with pytest.raises(ValueError, match="financial_amendment"):
            _check(
                _snapshot(evidence),
                replace(
                    evidence, reopen_amendments=Mock(return_value=replace(review, personnel=change))
                ),
            )


@pytest.mark.parametrize(
    "title",
    [
        "关于前期会计差错更正专项鉴证报告延期的公告",
        "关于延期披露前期会计差错专项鉴证报告的公告",
        "关于变更持续督导独立财务顾问主办人的公告及财务更正",
        "三季度报告（更新）",
        "第三季度报告",
        "前期会计差错 更 正",
    ],
)
def test_personnel_review_cannot_clear_another_notice(evidence, title):
    review = _personnel(evidence)
    (proof,) = review.personnel
    other = IssuerNotice("extra", title, evidence.session, "https://example.org/extra.pdf")
    mixed = _append(review, other, proof)
    with pytest.raises(ValueError, match="financial_amendment"):
        _check(_snapshot(evidence), replace(evidence, reopen_amendments=Mock(return_value=mixed)))


@pytest.mark.parametrize("early", ["first", "second", "both", None])
def test_both_issuer_listings_must_cover_the_market_close(evidence, early):
    close = cn_market_session_close_utc(evidence.session)
    review = _review(evidence.filing, evidence.cutoff)
    before = close - timedelta(microseconds=1)
    review = replace(
        review,
        first=replace(review.first, completed_at=before if early in ("first", "both") else close),
        second=replace(
            review.second, completed_at=before if early in ("second", "both") else evidence.cutoff
        ),
    )
    expected = replace(evidence, reopen_amendments=Mock(return_value=review))
    verifier = Mock(verify=Mock(return_value=True))
    if early is None:
        assert verify_financial_readback(_snapshot(evidence), expected, verifier=verifier) is None
        assert verifier.verify.call_count == len(METRICS)
    else:
        with pytest.raises(ValueError, match="financial_amendment_hold"):
            verify_financial_readback(_snapshot(evidence), expected, verifier=verifier)
        verifier.verify.assert_not_called()


def test_independent_review_requires_the_same_complete_listing_window(evidence):
    review = _review(evidence.filing, evidence.cutoff)
    a, b = review.first, review.second
    (row,) = a.notices
    for wrong in (
        replace(review, cleared=1),
        replace(review, cleared=False),
        replace(review, filing=replace(review.filing, document_sha256="d" * 64)),
        replace(review, second=a),
        replace(review, second=replace(b, notices=())),
        replace(review, first=replace(a, asset_code="other")),
        replace(review, first=replace(a, start_on=a.start_on + timedelta(days=1))),
        replace(review, second=replace(b, end_on=b.end_on - timedelta(days=1))),
        replace(review, first=replace(a, completed_at=evidence.cutoff + timedelta(seconds=1))),
        replace(review, second=replace(b, completed_at=b.completed_at - timedelta(days=1))),
        _append(review, row),
    ):
        with pytest.raises(ValueError, match="financial_amendment"):
            _check(
                _snapshot(evidence), replace(evidence, reopen_amendments=Mock(return_value=wrong))
            )
    for rows in (
        (),
        (replace(row, published_on=evidence.session),),
        (replace(row, announcement_id="different"),),
        (replace(row, title="其他公告"),),
    ):
        wrong = replace(review, first=replace(a, notices=rows), second=replace(b, notices=rows))
        with pytest.raises(ValueError, match="financial_amendment"):
            _check(
                _snapshot(evidence), replace(evidence, reopen_amendments=Mock(return_value=wrong))
            )


def test_sse_attachments_cannot_replace_the_original_or_hide_corrections(evidence):
    filing = replace(evidence.filing, asset_code="600001.SH", exchange="SSE", szse_listing=None)
    review = _review(filing, evidence.cutoff)
    (row,) = review.first.notices
    main = replace(row, sse_file_type=0)
    extra = replace(main, title="附件", sse_file_type=1, source_url="https://example.org/a.pdf")
    other = replace(extra, source_url="https://example.org/b.pdf")

    def check(*rows):
        verify_amendment_review(
            filing,
            evidence.cutoff,
            replace(
                review,
                first=replace(review.first, notices=rows),
                second=replace(review.second, notices=rows),
            ),
        )

    check(main, extra, other)
    with pytest.raises(ValueError, match="financial_amendment"):
        check(replace(main, source_url="https://example.org/replaced.pdf"))
    with pytest.raises(ValueError, match="financial_amendment"):
        verify_amendment_review(
            filing,
            evidence.cutoff,
            replace(
                review,
                first=replace(review.first, notices=(main,)),
                second=replace(review.second, notices=(replace(main, sse_file_type=False),)),
            ),
        )
    for rows in (
        (row,),
        (extra,),
        (main, extra, extra),
        (main, replace(extra, sse_file_type=0)),
        (main, replace(extra, sse_file_type=True)),
        (main, replace(extra, title="前期会计差错更正")),
        (main, replace(extra, title="第三季度报告")),
        (main, replace(extra, published_on=evidence.session)),
        (main, replace(extra, announcement_id="other")),
        (main, replace(extra, source_url=main.source_url)),
    ):
        with pytest.raises(ValueError, match="financial_amendment"):
            check(*rows)
