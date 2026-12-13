"""CAL-04 synthetic proof that the read-only composition calls only Data Center ports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest

from apps.data_center.application.exchange_calendar import ExchangeCalendarSnapshotRepositoryPort
from apps.data_center.domain.entities import PriceBar
from apps.data_center.domain.exchange_calendar import (
    ExchangeCalendarDay,
    ExchangeCalendarRawReference,
    ExchangeCalendarSnapshot,
    ExchangeCalendarSnapshotCandidate,
    ExchangeCalendarSnapshotReference,
    exchange_calendar_request_scope_hash,
    make_exchange_calendar_snapshot,
)
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.pit import KnowledgeScope, PITFactVersion, PITQuality
from apps.data_center.domain.protocols import PriceBarRepositoryProtocol
from apps.data_center.domain.research_data_foundation import ASSET_GROUP_MEMBERSHIP_DATASET
from apps.research.domain.etf_activity import EtfActivityError
from apps.research.etf_activity_composition import (
    CAL04_CONFIG_VERSION,
    EtfActivityObservationRequest,
    build_observe_etf_pool_activity,
)

TARGET = date(2026, 12, 11)
KNOWN = datetime(2026, 12, 11, 10, tzinfo=UTC)
POOL = "SYNTHETIC_POOL"
MEMBERS = ("510050.SH", "510300.SH")


def _snapshot() -> ExchangeCalendarSnapshot:
    """Build a fully validated synthetic SSE snapshot with no external source call."""
    coverage_start = TARGET - timedelta(days=45)
    prior_open = coverage_start - timedelta(days=1)
    days: list[ExchangeCalendarDay] = []
    for offset in range((TARGET - coverage_start).days + 1):
        day = coverage_start + timedelta(days=offset)
        is_open = day.weekday() < 5
        days.append(ExchangeCalendarDay("SSE", day, is_open, prior_open))
        if is_open:
            prior_open = day

    payload_id = str(uuid4())
    response_completed_at = KNOWN - timedelta(days=3)
    raw = ExchangeCalendarRawReference(
        payload_id=payload_id,
        payload_hash=f"sha256:{'a' * 64}",
        record_digest=f"sha256:{'b' * 64}",
        body_sha256="c" * 64,
        retained_content_sha256="c" * 64,
        request_scope_sha256=exchange_calendar_request_scope_hash("SSE", coverage_start, TARGET),
        original_body_retained=True,
        response_completed_at=response_completed_at,
        provider_name="synthetic-calendar",
        dataset_key="synthetic.exchange_calendar",
        transport="direct",
    )
    candidate = ExchangeCalendarSnapshotCandidate(
        exchange="SSE",
        coverage_start=coverage_start,
        coverage_end=TARGET,
        days=tuple(days),
        provider_name="synthetic-calendar",
        raw_reference=raw,
        first_seen_at=response_completed_at,
    )
    return make_exchange_calendar_snapshot(
        candidate,
        snapshot_id=str(uuid4()),
        recorded_at=KNOWN - timedelta(days=2),
    )


class _CalendarRepository(ExchangeCalendarSnapshotRepositoryPort):
    def __init__(self, snapshot: ExchangeCalendarSnapshot, calls: list[str]) -> None:
        self.snapshot = snapshot
        self.calls = calls
        self.read_args: list[tuple[ExchangeCalendarSnapshotReference, datetime]] = []

    def get_exact(
        self,
        reference: ExchangeCalendarSnapshotReference,
        *,
        known_at: datetime,
    ) -> ExchangeCalendarSnapshot | None:
        self.calls.append("calendar")
        self.read_args.append((reference, known_at))
        return self.snapshot if reference == self.snapshot.reference() else None


class _PriceBars(PriceBarRepositoryProtocol):
    def __init__(self, sessions: Sequence[date], calls: list[str]) -> None:
        self.sessions = tuple(sessions)
        self.calls = calls
        self.read_args: list[tuple[tuple[str, ...], date | None, date | None]] = []

    def get_bars_for_assets(
        self,
        asset_codes: Sequence[str],
        start: date | None = None,
        end: date | None = None,
        limit: int = 5000,
    ) -> Mapping[str, tuple[PriceBar, ...]]:
        self.calls.append("price_bars")
        ids = tuple(asset_codes)
        self.read_args.append((ids, start, end))
        bars = {
            asset: tuple(
                PriceBar(
                    asset_code=asset,
                    bar_date=day,
                    open=1.0,
                    high=1.0,
                    low=1.0,
                    close=1.0,
                    amount=300.0 if day == TARGET else 100.0,
                    source="synthetic",
                    fetched_at=cn_market_session_close_utc(day) + timedelta(minutes=1),
                )
                for day in self.sessions
                if start is not None and end is not None and start <= day <= end
            )
            for asset in ids
        }
        return bars


class _MembershipFacade:
    def __init__(self, versions: Sequence[PITFactVersion], calls: list[str]) -> None:
        self.versions = tuple(versions)
        self.calls = calls
        self.read_args: list[dict[str, object]] = []

    def list_asset_group_memberships(self, **kwargs: object) -> list[PITFactVersion]:
        self.calls.append("memberships")
        self.read_args.append(kwargs)
        return list(self.versions)


def _membership(asset: str) -> PITFactVersion:
    disclosed = datetime(2025, 3, 31, 8, tzinfo=UTC)
    payload: dict[str, object] = {
        "asset_code": asset,
        "group_code": POOL,
        "group_revision": 1,
        "available_at": disclosed.isoformat(),
    }
    return PITFactVersion(
        version_id=1,
        dataset=ASSET_GROUP_MEMBERSHIP_DATASET,
        business_key=f"{POOL}|r1|{asset}",
        effective_at=datetime(2024, 12, 31, tzinfo=UTC),
        effective_to=None,
        available_at=disclosed,
        ingested_at=disclosed + timedelta(hours=1),
        superseded_at=None,
        revision_number=0,
        source_record_id=f"annual-report-{asset}",
        content_hash="d" * 64,
        pit_quality=PITQuality.VERIFIED,
        payload=payload,
    )


def _request(
    snapshot: ExchangeCalendarSnapshot,
    *,
    target: date = TARGET,
    known_at: datetime = KNOWN,
    members: tuple[str, ...] = MEMBERS,
) -> EtfActivityObservationRequest:
    return EtfActivityObservationRequest(
        pool_id=POOL,
        group_revision=1,
        required_member_ids=members,
        target_session=target,
        known_at=known_at,
        config_version=CAL04_CONFIG_VERSION,
        calendar_reference=snapshot.reference(),
    )


def test_composition_calls_system_known_membership_exact_calendar_and_canonical_bars() -> None:
    snapshot = _snapshot()
    calls: list[str] = []
    sessions = tuple(day.calendar_date for day in snapshot.days if day.is_open)
    facade = _MembershipFacade(tuple(_membership(item) for item in MEMBERS), calls)
    bars = _PriceBars(sessions, calls)
    calendar = _CalendarRepository(snapshot, calls)
    observer = build_observe_etf_pool_activity(
        _request(snapshot),
        membership_facade=cast(Any, facade),
        price_bars=bars,
        calendar_repository=calendar,
    )

    report = observer.execute(POOL, TARGET, KNOWN)

    assert calls == ["memberships", "calendar", "price_bars"]
    assert facade.read_args == [
        {
            "group_code": POOL,
            "group_revision": 1,
            "as_of_time": KNOWN,
            "knowledge_scope": KnowledgeScope.SYSTEM,
        }
    ]
    assert calendar.read_args == [(snapshot.reference(), KNOWN)]
    assert bars.read_args == [(MEMBERS, sessions[-21], TARGET)]
    assert report.target_session == TARGET and report.known_at == KNOWN
    assert report.must_not_use_for_decision is True
    assert report.pool.actor_attribution == "not_identifiable"
    assert report.pool.status == "partial"
    assert report.pool.activity == "unknown"
    assert report.pool.expected_members == 2 and report.pool.valid_members == 2
    assert report.pool.partial_subset_ratio == pytest.approx(3.0)
    assert "MEMBERSHIP_DISCLOSURE_INCOMPLETE" in report.pool.blocked_reasons
    assert "SCALE_COVERAGE_UNKNOWN" in report.pool.blocked_reasons
    assert report.share is not None and report.share.quality == "unknown"
    assert report.stabilization.reason == "BENCHMARK_CLOSES_MISSING"


def test_request_rejects_non_sse_duplicate_roster_and_wrong_cutoff() -> None:
    snapshot = _snapshot()
    reference = snapshot.reference()
    non_sse = ExchangeCalendarSnapshotReference(
        snapshot_id=reference.snapshot_id,
        exchange="SZSE",
        coverage_start=reference.coverage_start,
        coverage_end=reference.coverage_end,
        content_hash=reference.content_hash,
        record_digest=reference.record_digest,
        raw_payload_id=reference.raw_payload_id,
        raw_payload_hash=reference.raw_payload_hash,
        raw_record_digest=reference.raw_record_digest,
    )
    with pytest.raises(EtfActivityError, match="CALENDAR_EXCHANGE_NOT_PREREGISTERED"):
        EtfActivityObservationRequest(
            pool_id=POOL,
            group_revision=1,
            required_member_ids=MEMBERS,
            target_session=TARGET,
            known_at=KNOWN,
            config_version=CAL04_CONFIG_VERSION,
            calendar_reference=non_sse,
        )
    with pytest.raises(EtfActivityError, match="MEMBERSHIP_ROSTER_INVALID"):
        _request(snapshot, members=(MEMBERS[0], MEMBERS[0]))
    with pytest.raises(EtfActivityError, match="KNOWN_AT_NOT_CAL04_CUTOFF"):
        _request(snapshot, known_at=KNOWN + timedelta(minutes=1))
