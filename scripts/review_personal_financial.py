"""Compare one after-close research report with independently reopened V3 facts.

The caller authenticates the frozen scope and session, live policy and pointer,
issuer originals, disposition of amendments, and independent database snapshot.
An isolated comparison grants no permission to publish, trade or credit a day.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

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
from apps.data_center.application.publication_gate_metadata import publication_gate_metadata
from apps.data_center.application.publication_utils import member_reference
from apps.data_center.domain.contracts import PublicationPolicy
from apps.data_center.domain.control_plane import CanonicalPublication, PublicationMember
from apps.data_center.domain.enums import FinancialPeriodType
from apps.data_center.domain.financial_market_dates import (
    MarketCalendar,
    MarketDateFact,
    MarketFiling,
)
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
    amendments_cleared: Callable[[MarketFiling, datetime], bool]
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


def _review_publication(e: FinancialReadbackEvidence) -> None:
    p = e.publication
    _require(
        p.dataset_key == e.matrix.dataset_key == FINANCIAL_FACT_DATASET_KEY
        and p.publication_key == "current"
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
    _require(e.amendments_cleared(filing, e.cutoff) is True, "financial_amendment_hold")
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
    _review_publication(e)
    gate = publication_gate_metadata(
        e.publication,
        requested_dataset_key=FINANCIAL_FACT_DATASET_KEY,
        requested_publication_key="current",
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
