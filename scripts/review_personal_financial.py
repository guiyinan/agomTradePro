"""Compare one after-close research report with independently reopened V3 facts.

The caller authenticates the frozen scope and session, live policy and pointer,
issuer originals, disposition of amendments, and independent database snapshot.
An isolated comparison grants no permission to publish, trade or credit a day.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO
from uuid import UUID

import pypdf
import pypdf.errors

from apps.data_center.application.current_publication_evidence import (
    current_publication_evidence_blocked_reason,
)
from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactEvidenceVerifier,
    FinancialV3FactVerificationRequest,
)
from apps.data_center.application.personal_research_financial import ResearchFinancialRelease
from apps.data_center.application.publication_gate_metadata import publication_gate_metadata
from apps.data_center.application.publication_utils import member_reference
from apps.data_center.domain.contracts import PublicationPolicy
from apps.data_center.domain.control_plane import CanonicalPublication, PublicationMember
from apps.data_center.domain.enums import FinancialPeriodType, MarketExchange
from apps.data_center.domain.financial_correction_assurance import (
    AccountingCorrectionAssurance,
    AssuranceListingPass,
    AssuranceNotice,
    verify_correction_assurances,
)
from apps.data_center.domain.financial_market_dates import (
    MarketCalendar,
    MarketDateFact,
    MarketFiling,
)
from apps.data_center.domain.financial_research_dates import require_continuous_open
from apps.data_center.domain.financial_scope_discovery import FinancialScopeDiscoveryAsset
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY
from apps.data_center.domain.formal_exchange_calendar_publication import (
    validate_current_calendar_publication,
)
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.numeric_tolerance import NumericTolerancePolicyV2
from apps.equity.application.research_snapshot import EquityResearchSnapshotResult
from scripts.review_financial_issuer_documents import _CHANGE, _Q3, _SUBJECT


@dataclass(frozen=True, slots=True, repr=False)
class IssuerNotice:
    """Normalized official row from a complete, independently authenticated listing."""

    announcement_id: str
    title: str
    published_on: date
    source_url: str
    sse_file_type: int | None = None


@dataclass(frozen=True, slots=True, repr=False)
class IssuerListingPass:
    """One complete listing request, with its distinct audited request identity."""

    asset_code: str
    start_on: date
    end_on: date
    request_sha256: str
    completed_at: datetime
    notices: tuple[IssuerNotice, ...]


@dataclass(frozen=True, slots=True, repr=False)
class PersonnelDisposition:
    """A separately verified personnel-only original, never a financial amendment."""

    asset_code: str
    notice: IssuerNotice
    document_sha256: str
    document: bytes
    known_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class FinancialAmendmentReview:
    """The independent reviewer's decision and the evidence it actually reviewed."""

    filing: MarketFiling
    original_url: str
    first: IssuerListingPass
    second: IssuerListingPass
    personnel: tuple[PersonnelDisposition, ...]
    cleared: bool
    assurance: tuple[AccountingCorrectionAssurance, ...] = ()


def _known(timestamp: datetime, cutoff: datetime) -> bool:
    return type(timestamp) is datetime and timestamp.utcoffset() is not None and timestamp <= cutoff


def verify_amendment_review(
    filing: MarketFiling, cutoff: datetime, review: FinancialAmendmentReview | None
) -> None:
    """Bind a trusted issuer review to the report, listing window and original notices.

    The reader must authenticate both complete requests and the issuer, contents and
    independent digest of each personnel PDF. A title alone never clears a hit.
    """
    reason = "financial_amendment_hold"
    if type(review) is not FinancialAmendmentReview or review.cleared is not True:
        raise ValueError(reason)
    filing.validate_listing_identity()
    filing.validate_review_window(cutoff)
    _require(review.filing == filing, reason)
    session = cn_market_date_from_observation(cutoff)
    close = cn_market_session_close_utc(session)
    a, b = review.first, review.second
    for item in (a, b):
        _require(
            type(item) is IssuerListingPass
            and item.asset_code == filing.asset_code
            and item.start_on == filing.period_end + timedelta(days=1)
            and item.end_on == session
            and type(item.request_sha256) is str
            and re.fullmatch("[0-9a-f]{64}", item.request_sha256) is not None
            and _known(item.completed_at, cutoff)
            and item.completed_at >= close
            and type(item.notices) is tuple,
            reason,
        )
    _require(a.request_sha256 != b.request_sha256 and a.notices == b.notices, reason)
    # Python equates boolean file types with integer 0/1. Validate both passes.
    for item in (a, b):
        _require(
            all(
                type(r) is IssuerNotice
                and (r.sse_file_type is None or type(r.sse_file_type) is int)
                for r in item.notices
            ),
            reason,
        )
    _screen_filing_notices(review, cutoff)


def _assurance_pass_view(item: IssuerListingPass) -> AssuranceListingPass:
    if type(item) is not IssuerListingPass or any(
        type(r) is not IssuerNotice for r in item.notices
    ):
        raise TypeError("issuer listing pass must contain typed notices")
    return AssuranceListingPass(
        asset_code=item.asset_code,
        start_on=item.start_on,
        end_on=item.end_on,
        request_sha256=item.request_sha256,
        completed_at=item.completed_at,
        notices=tuple(
            AssuranceNotice(
                r.announcement_id, r.title, r.published_on, r.source_url, r.sse_file_type
            )
            for r in item.notices
        ),
    )


def _assurance_pdf_texts(
    items: tuple[AccountingCorrectionAssurance, ...],
) -> dict[str, str]:
    texts: dict[str, str] = {}
    for item in items:
        docs = (
            (item.primary, item.supplemental) if item.supplemental is not None else (item.primary,)
        )
        for doc in docs:
            if doc.document_sha256 in texts:
                continue
            reader = pypdf.PdfReader(BytesIO(doc.document), strict=True)
            _require(1 <= len(reader.pages) <= 2000, "financial_amendment_hold")
            texts[doc.document_sha256] = "\n".join(
                page.extract_text() or "" for page in reader.pages
            )
    return texts


def _screen_filing_notices(review: FinancialAmendmentReview, cutoff: datetime) -> None:
    reason = "financial_amendment_hold"
    filing = review.filing
    a = review.first
    session = cn_market_date_from_observation(cutoff)
    close = cn_market_session_close_utc(session)
    if type(review.assurance) is not tuple:
        raise ValueError(reason)
    try:
        first_view = _assurance_pass_view(a)
        second_view = _assurance_pass_view(review.second)
        clearance = verify_correction_assurances(
            asset_code=filing.asset_code,
            exchange=filing.exchange,
            original_announcement_id=filing.announcement_id,
            original_url=review.original_url,
            original_document_sha256=filing.document_sha256,
            period_end=filing.period_end,
            cutoff=cutoff,
            session=session,
            session_close=close,
            first=first_view,
            second=second_view,
            items=review.assurance,
            texts=_assurance_pdf_texts(review.assurance),
        )
    except (AttributeError, KeyError, TypeError, ValueError, pypdf.errors.PyPdfError):
        raise ValueError(reason) from None
    primary: dict[str, date] = {}
    attachments: list[IssuerNotice] = []
    urls: set[str] = set()
    hits: set[IssuerNotice] = set()
    for row in a.notices:
        _require(
            type(row) is IssuerNotice
            and all(
                type(v) is str and v.strip() and v == v.strip()
                for v in (row.announcement_id, row.title, row.source_url)
            )
            and row.source_url not in urls
            and type(row.published_on) is date
            and a.start_on <= row.published_on <= a.end_on,
            reason,
        )
        urls.add(row.source_url)
        title = re.sub(r"\s+", "", unicodedata.normalize("NFKC", row.title))
        # SSE may group a main bulletin with several distinct files under one ID.
        # Every attachment stays in both audited lists and in the title screen.
        if filing.exchange == MarketExchange.SSE.value:
            _require(type(row.sse_file_type) is int and row.sse_file_type in (0, 1), reason)
        else:
            _require(
                filing.exchange == MarketExchange.SZSE.value and row.sse_file_type is None, reason
            )
        if row.sse_file_type == 1:
            attachments.append(row)
        else:
            _require(row.announcement_id not in primary, reason)
            primary[row.announcement_id] = row.published_on
        if row.announcement_id == filing.announcement_id and row.sse_file_type != 1:
            _require(
                row.published_on == filing.notice_date
                and row.source_url == review.original_url
                and bool(_Q3.search(title)),
                reason,
            )
            entry = filing.szse_listing
            if entry is not None:
                _require(row.source_url == entry.source_url and row.title == entry.title, reason)
        elif _Q3.search(title) and row.source_url not in clearance.cleared_urls:
            raise ValueError(reason)
        # A delay notice is context only when a verified terminal assurance supersedes it.
        if "会计差错" in title and "专项鉴证" in title and "延期" in title:
            _require(row.source_url in clearance.superseded_delay_urls, reason)
            continue
        if _CHANGE.search(title) and _SUBJECT.search(title):
            if (
                row.source_url in clearance.cleared_urls
                or row.source_url in clearance.superseded_delay_urls
            ):
                continue
            _require(title == "关于变更持续督导独立财务顾问主办人的公告", reason)
            hits.add(row)
    _require(all(primary.get(r.announcement_id) == r.published_on for r in attachments), reason)
    _require(filing.announcement_id in primary and type(review.personnel) is tuple, reason)
    digests = {filing.document_sha256, *clearance.assurance_document_sha256s}
    for proof in review.personnel:
        _require(
            type(proof) is PersonnelDisposition
            and proof.asset_code == filing.asset_code
            and type(proof.notice) is IssuerNotice
            and proof.notice in hits
            and (proof.notice.sse_file_type is None or type(proof.notice.sse_file_type) is int)
            and _known(proof.known_at, cutoff)
            and cn_market_date_from_observation(proof.known_at) >= proof.notice.published_on
            and type(proof.document) is bytes
            and proof.document.startswith(b"%PDF-")
            and b"%%EOF" in proof.document[-1024:]
            and hashlib.sha256(proof.document).hexdigest() == proof.document_sha256
            and proof.document_sha256 not in digests,
            reason,
        )
        hits.remove(proof.notice)
        digests.add(proof.document_sha256)
    _require(not hits, reason)


@dataclass(frozen=True)
class FinancialReadbackEvidence:
    """Independent inputs for one frozen asset, report group and research cutoff."""

    asset_code: str
    period_end: date
    period_type: FinancialPeriodType
    session: date
    cutoff: datetime
    metrics: frozenset[str]
    freshness_seconds: int
    reopen_amendments: Callable[[MarketFiling, datetime], FinancialAmendmentReview | None]
    matrix: NumericTolerancePolicyV2
    filing: MarketFiling
    discovery: FinancialScopeDiscoveryAsset
    writer: UUID
    calendar: MarketCalendar
    original_calendars: tuple[MarketCalendar, ...]
    publication: CanonicalPublication
    policy: PublicationPolicy
    members: tuple[PublicationMember, ...]
    fact_hashes: Mapping[tuple[str, str], str]
    facts: tuple[MarketDateFact, ...]


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _wire(value: object) -> str:
    # Python equality otherwise makes true indistinguishable from the integer 1.
    return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False)


def _review_publication(
    e: FinancialReadbackEvidence, research_release: ResearchFinancialRelease | None = None
) -> None:
    p = e.publication
    key = "current"
    if research_release is not None:
        research_release.__post_init__()
        if research_release.date_contract is not None:
            for item in e.facts:
                require_continuous_open(item.witness)
        bound = research_release.scope
        request = research_release.request
        key = bound.publication_key
        _require(
            p.publication_id == request.candidate_publication_id
            and p.publication_hash == request.candidate_publication_hash
            and p.run_id == str(e.writer) == request.audit_observation.run_id
            and e.matrix.identity == research_release.matrix_identity
            and e.policy.content_hash == research_release.capacity.publication_policy_sha256
            and e.period_end == bound.period_end
            and e.period_type is FinancialPeriodType.QUARTERLY
            and e.metrics == bound.metrics
            and e.asset_code in bound.codes
            and len(e.members) == p.member_count == 140
            and {m.natural_key.split(":", 1)[0] for m in e.members} == set(bound.codes),
            "financial_research_release",
        )
    _require(
        p.dataset_key == e.matrix.dataset_key == FINANCIAL_FACT_DATASET_KEY
        and p.publication_key == key
        and e.policy.uses_versioned_evidence
        and bool(p.run_id.strip())
        and not p.blocked_reason
        and p.must_not_use_for_decision is False
        and p.conflict_count == p.coverage.conflict_count == 0
        and p.coverage.missing_count == 0
        and p.coverage.requested_count == p.member_count
        and p.published_at is not None
        and p.coverage.generated_at <= p.published_at,
        "financial_publication",
    )
    reason = current_publication_evidence_blocked_reason(
        p,
        policy=e.policy,
        members=e.members,
        fact_content_hashes=e.fact_hashes,
        knowledge_cutoff=e.cutoff,
        research_dates=research_release.date_contract if research_release is not None else None,
    )
    if reason:
        raise ValueError(reason)
    selected = {
        m.natural_key: member_reference(m)
        for m in e.members
        if m.natural_key.split(":", 1)[0] == e.asset_code
    }
    _require(
        len(selected) == len(e.facts) == len(e.metrics)
        and all(selected.get(f.reference.natural_key) == f.reference for f in e.facts),
        "financial_member",
    )
    if (
        type(e.freshness_seconds) is not int
        or e.freshness_seconds <= 0
        or not selected
        or p.as_of is None
    ):
        raise ValueError("financial_freshness")
    oldest = min(p.as_of, min(r.observed_at for r in selected.values()))
    _require((e.cutoff - oldest).total_seconds() <= e.freshness_seconds, "financial_stale")
    e.matrix.validate_member_coverage(
        tuple((f.reference.natural_key, f.reference.source) for f in e.facts)
    )


def _review_report(
    e: FinancialReadbackEvidence, verifier: FinancialV3FactEvidenceVerifier
) -> dict[str, str]:
    filing = e.filing
    published = e.publication.published_at
    if published is None:
        raise ValueError("financial_publication")
    e.discovery.__post_init__()
    filing.validate(e.discovery, e.cutoff)
    _require(
        filing.asset_code == e.asset_code
        and filing.period_end == e.period_end
        and filing.period_type is e.period_type
        and max(e.discovery.response_completed_at) <= published,
        "financial_report",
    )
    verify_amendment_review(filing, e.cutoff, e.reopen_amendments(filing, e.cutoff))
    units = {field.field_name: field.unit for field in e.matrix.fields}
    _require(bool(units) and units.keys() == e.metrics, "financial_metrics")
    current = e.calendar
    validate_current_calendar_publication(current.record, current.pointer, as_of=e.cutoff)
    original = {c.record.publication_id: c for c in e.original_calendars}
    expected = {f.witness.availability.calendar.publication_id for f in e.facts} - {
        current.record.publication_id
    }
    _require(
        original.keys() == expected and len(original) == len(e.original_calendars),
        "financial_calendar",
    )
    request = FinancialV3FactVerificationRequest(
        FinancialNumericVerificationPurpose.POINT_IN_TIME_READ, e.cutoff
    )
    result: dict[str, str] = {}
    for item in e.facts:
        fact = item.stored.fact
        metric = fact.metric_code
        _require(metric in units and metric not in result, "financial_metric_identity")
        item.verify(filing, e.writer, units[metric], e.cutoff)
        availability = item.witness.availability
        current.verify_resolution(
            original.get(availability.calendar.publication_id, current), availability, e.cutoff
        )
        _require(
            fact.fetched_at <= published and verifier.verify(fact, request) is True,
            "financial_qualification",
        )
        result[metric] = _wire(fact.to_dict())
    return result


def verify_financial_readback(
    snapshot: EquityResearchSnapshotResult,
    expected: FinancialReadbackEvidence,
    *,
    verifier: FinancialV3FactEvidenceVerifier,
) -> None:
    """Reject any difference from the independently qualified daily financial group.

    Use the trusted original-body verifier for the explicit point in time.
    Never derive the metric list or scope from the observed research rows.
    """
    if snapshot.must_not_use_for_decision is not False or snapshot.status not in (
        "fresh",
        "partial",
    ):
        raise ValueError("financial_snapshot_blocked")
    _compare_financial_readback(snapshot, expected, verifier=verifier)


def _compare_financial_readback(
    snapshot: EquityResearchSnapshotResult,
    expected: FinancialReadbackEvidence,
    *,
    verifier: FinancialV3FactEvidenceVerifier,
    research_release: ResearchFinancialRelease | None = None,
) -> None:
    """Compare only the applicable published data. The caller enforces the read scope."""
    e = expected
    _require(
        type(e.session) is date
        and e.cutoff.utcoffset() == timedelta(0)
        and cn_market_date_from_observation(e.cutoff) == e.session
        and cn_market_session_close_utc(e.session) <= e.cutoff,
        "financial_session",
    )
    _require(
        snapshot.stock_code == e.asset_code,
        "financial_snapshot",
    )
    section = snapshot.sections.get("financials")
    if section is None or not isinstance(section.data, dict):
        raise ValueError("financial_section_missing")
    _require(
        section.status == "fresh"
        and section.required is True
        and section.must_not_use_for_decision is False
        and section.block_reason_code == "",
        "financial_section",
    )
    _review_publication(e, research_release)
    gate = publication_gate_metadata(
        e.publication,
        requested_dataset_key=FINANCIAL_FACT_DATASET_KEY,
        requested_publication_key=e.publication.publication_key,
    )
    gate.update(asset_code=e.asset_code, freshness_scope="asset", freshness_status="fresh")
    data = section.data
    _require(
        all(k in data and _wire(data[k]) == _wire(v) for k, v in gate.items()), "financial_gate"
    )
    rows = data.get("rows")
    if not isinstance(rows, list) or len(rows) != len(e.metrics):
        raise ValueError("financial_rows")
    remaining = _review_report(e, verifier)
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("financial_row")
        metric = row.get("metric_code")
        _require(
            isinstance(metric, str) and remaining.pop(metric, None) == _wire(row), "financial_row"
        )
    _require(not remaining, "financial_row_missing")
