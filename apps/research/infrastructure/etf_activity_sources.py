"""CAL-04 readers backed by the unified Data Center; no second source or store.

Turnover comes from Data Center daily price bars, pool membership from Data Center
PIT asset-group memberships and sessions from an exact Data Center exchange-calendar
snapshot. Data Center has no standardized ETF total-share or lagged-scale dataset
yet, so those readers return unknown explicitly instead of fetching elsewhere.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from apps.data_center.application.exchange_calendar import ReadExchangeCalendarSnapshotUseCase
from apps.data_center.application.research_data_foundation import ResearchDataFoundationFacade
from apps.data_center.domain.entities import PriceBar
from apps.data_center.domain.enums import PriceAdjustment
from apps.data_center.domain.exchange_calendar import ExchangeCalendarSnapshotReference
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.pit import KnowledgeScope, PITQuality
from apps.data_center.domain.protocols import PriceBarRepositoryProtocol
from apps.data_center.domain.research_data_foundation import (
    ASSET_GROUP_MEMBERSHIP_DATASET,
    PITAssetGroupMembership,
)
from apps.research.domain.etf_activity import (
    EtfActivityError,
    MembershipEvidence,
    ShareObservation,
    TurnoverObservation,
)
from shared.numeric import safe_float

SOURCE_TOLERANCE = 0.01
"""Project default consistency tolerance between Data Center sources (1%)."""

_DAILY = "1d"
_PRICE_BAR_LIMIT_PER_CALENDAR_DAY = 4


def _parse_aware(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


@dataclass(frozen=True, slots=True)
class DataCenterTurnoverReader:
    """Read full-day turnover (CNY ``amount``) from Data Center daily bars.

    Reject early fetches, mismatched asset identifiers and truncated windows.
    Missing or conflicting amounts leave a day unknown. Multiple sources must
    agree within ``SOURCE_TOLERANCE``.
    """

    price_bars: PriceBarRepositoryProtocol

    def read_turnover(
        self, etf_ids: Sequence[str], start: date, end: date
    ) -> Sequence[TurnoverObservation]:
        """Return one observation per ETF and session in the closed range."""
        if any(
            type(etf_id) is not str or not etf_id or etf_id != etf_id.strip() for etf_id in etf_ids
        ) or len(set(etf_ids)) != len(etf_ids):
            raise EtfActivityError("TURNOVER_ASSET_REQUEST_INVALID")
        span = (end - start).days + 1
        limit = max(span, 1) * _PRICE_BAR_LIMIT_PER_CALENDAR_DAY
        bars = self.price_bars.get_bars_for_assets(
            list(etf_ids), start=start, end=end, limit=limit + 1
        )
        if not isinstance(bars, Mapping):
            raise EtfActivityError("TURNOVER_SOURCE_MAPPING_INVALID")
        requested = set(etf_ids)
        if any(type(asset_id) is not str or asset_id not in requested for asset_id in bars):
            raise EtfActivityError("TURNOVER_ASSET_SCOPE_MISMATCH")

        out: list[TurnoverObservation] = []
        for etf_id in etf_ids:
            by_day: dict[date, list[PriceBar]] = {}
            if etf_id not in bars:
                continue
            asset_bars = bars[etf_id]
            if not isinstance(asset_bars, tuple):
                raise EtfActivityError("TURNOVER_SOURCE_ROWS_INVALID")
            if len(asset_bars) > limit:
                raise EtfActivityError("TURNOVER_SOURCE_TRUNCATED")
            seen_source_rows: set[tuple[str, date, str, PriceAdjustment, str]] = set()
            for bar in asset_bars:
                if not isinstance(bar, PriceBar):
                    raise EtfActivityError("TURNOVER_SOURCE_ROWS_INVALID")
                if bar.asset_code != etf_id:
                    raise EtfActivityError("TURNOVER_ASSET_ID_MISMATCH")
                if type(bar.bar_date) is not date or not start <= bar.bar_date <= end:
                    raise EtfActivityError("TURNOVER_DATE_SCOPE_MISMATCH")
                if bar.freq != _DAILY or bar.adjustment is not PriceAdjustment.NONE:
                    continue
                if (
                    type(bar.source) is not str
                    or not bar.source
                    or bar.source != bar.source.strip()
                ):
                    raise EtfActivityError("TURNOVER_SOURCE_IDENTITY_INVALID")
                source_row = (
                    bar.asset_code,
                    bar.bar_date,
                    bar.freq,
                    bar.adjustment,
                    bar.source,
                )
                if source_row in seen_source_rows:
                    raise EtfActivityError("TURNOVER_DUPLICATE_SOURCE_ROW")
                seen_source_rows.add(source_row)
                by_day.setdefault(bar.bar_date, []).append(bar)
            for day, day_bars in sorted(by_day.items()):
                out.append(self._observation(etf_id, day, day_bars))
        return out

    @staticmethod
    def _observation(etf_id: str, day: date, bars: Sequence[PriceBar]) -> TurnoverObservation:
        close_at = cn_market_session_close_utc(day)
        if any(
            not isinstance(bar.fetched_at, datetime)
            or bar.fetched_at.tzinfo is None
            or bar.fetched_at.utcoffset() is None
            for bar in bars
        ):
            raise EtfActivityError("TURNOVER_CLOCK_INVALID")
        if any(bar.fetched_at < close_at for bar in bars):
            raise EtfActivityError("TURNOVER_FETCH_PRECEDES_SESSION_CLOSE")
        first = min(bars, key=lambda b: (b.fetched_at, b.source))
        available_at = max(close_at, max(b.fetched_at for b in bars))
        amounts = [safe_float(b.amount) for b in bars]
        values = [a for a in amounts if a is not None]
        turnover: float | None = None
        if values and len(values) == len(amounts) and all(value > 0 for value in values):
            low, high = min(values), max(values)
            if (high - low) / high <= SOURCE_TOLERANCE:
                turnover = safe_float(first.amount)
        return TurnoverObservation(etf_id, day, turnover, available_at)


def _validate_roster(group_revision: int, required: frozenset[str]) -> None:
    if type(group_revision) is not int or group_revision < 1:
        raise EtfActivityError("MEMBERSHIP_REVISION_INVALID")
    if not required or any(
        type(member) is not str
        or not member.strip()
        or member != member.strip()
        or len(member) > 40
        or any(character.isspace() for character in member)
        for member in required
    ):
        raise EtfActivityError("MEMBERSHIP_ROSTER_REQUIRED")


def _check_roster(required: frozenset[str], evidence: Sequence[MembershipEvidence]) -> None:
    observed = {item.etf_id for item in evidence}
    missing = tuple(sorted(required - observed))
    unexpected = tuple(sorted(observed - required))
    if missing or unexpected:
        raise MembershipRosterMismatchError(missing, unexpected)


class _HolderCandidate(Protocol):
    """Projection of a parsed Data Center row, independent of its PDF adapter."""

    @property
    def membership(self) -> PITAssetGroupMembership:
        """Return the exact PIT candidate created during disclosure parsing."""
        ...

    @property
    def report_period_end(self) -> date:
        """Return the annual report period, separate from eligibility."""
        ...

    @property
    def holder_name(self) -> str:
        """Return the full disclosed holder name."""
        ...


@dataclass(frozen=True, slots=True)
class RetainedHolderMembershipReader:
    """Read parsed Data Center candidates with per-report local capture clocks.

    Each pair binds an exact annual-report row to the time both originals were
    recorded locally. This offline input does not certify a complete universe
    or a verified PIT database version. The caller freezes the expected roster
    independently of the available reports.
    """

    records: tuple[tuple[_HolderCandidate, datetime], ...]
    group_revision: int
    required: frozenset[str]
    holder_name: str

    def __post_init__(self) -> None:
        """Require the same explicit roster as the Data Center PIT reader."""
        _validate_roster(self.group_revision, self.required)
        if not self.holder_name or self.holder_name != self.holder_name.strip():
            raise EtfActivityError("MEMBERSHIP_HOLDER_MISSING")

    def read_membership(self, pool_id: str, known_at: datetime) -> Sequence[MembershipEvidence]:
        """Keep all knowable named periods without inferring current ownership."""
        if known_at.utcoffset() is None:
            raise EtfActivityError("KNOWN_AT_NAIVE")
        out: list[MembershipEvidence] = []
        seen: set[tuple[str, date]] = set()
        for row, recorded_at in self.records:
            member = row.membership
            if not isinstance(recorded_at, datetime) or recorded_at.utcoffset() is None:
                raise EtfActivityError("MEMBERSHIP_CLOCK_NAIVE")
            if recorded_at > known_at or member.available_at > known_at:
                continue
            if (
                row.holder_name != self.holder_name
                or member.group_code != pool_id
                or member.group_revision != self.group_revision
                or member.effective_at != member.available_at
                or member.effective_to is not None
                or type(row.report_period_end) is not date
                or row.report_period_end >= member.available_at.date()
            ):
                raise EtfActivityError("MEMBERSHIP_DISCLOSURE_INVALID")
            key = (member.asset_code, row.report_period_end)
            if key in seen:
                raise EtfActivityError("MEMBERSHIP_DUPLICATE_VERSION")
            seen.add(key)
            out.append(
                MembershipEvidence(
                    etf_id=member.asset_code,
                    report_period_end=row.report_period_end,
                    available_at=member.available_at,
                    holder_entity_id=row.holder_name,
                    covers_complete_report=False,
                    required=True,
                )
            )
        _check_roster(self.required, out)
        return out


@dataclass(frozen=True, slots=True)
class DataCenterMembershipReader:
    """Read a pool's disclosed members from Data Center PIT asset-group memberships.

    The asset group is the holder-named disclosure pool, so its code identifies the
    holder; ``source_record_id`` references the formal report. ``required`` comes from
    the preregistered pool definition, not from the source.
    """

    facade: ResearchDataFoundationFacade
    group_revision: int
    required: frozenset[str]
    knowledge_scope: KnowledgeScope = KnowledgeScope.SYSTEM

    def __post_init__(self) -> None:
        """Require one explicit revision and a non-empty frozen member roster."""
        _validate_roster(self.group_revision, self.required)
        if self.knowledge_scope is not KnowledgeScope.SYSTEM:
            raise EtfActivityError("MEMBERSHIP_SCOPE_MUST_BE_SYSTEM_KNOWN")

    def read_membership(self, pool_id: str, known_at: datetime) -> Sequence[MembershipEvidence]:
        """Return verified, public-by-cutoff members from system-known history.

        The frozen required roster must match the resulting membership set exactly.
        A missing or unexpected member is a blocked observation, never a smaller
        denominator or an inferred holding.
        """
        versions = self.facade.list_asset_group_memberships(
            group_code=pool_id,
            group_revision=self.group_revision,
            as_of_time=known_at,
            knowledge_scope=self.knowledge_scope,
        )
        out: list[MembershipEvidence] = []
        seen_business_keys: set[str] = set()
        for version in versions:
            if version.business_key in seen_business_keys:
                raise EtfActivityError("MEMBERSHIP_DUPLICATE_VERSION")
            seen_business_keys.add(version.business_key)
            clocks: tuple[datetime, ...] = (version.effective_at, version.ingested_at)
            if version.effective_to is not None:
                clocks = (*clocks, version.effective_to)
            if any(clock.tzinfo is None or clock.utcoffset() is None for clock in clocks):
                continue
            if (
                version.dataset != ASSET_GROUP_MEMBERSHIP_DATASET
                or version.pit_quality is not PITQuality.VERIFIED
                or version.ingested_at > known_at
                or version.effective_at > known_at
                or (version.effective_to is not None and version.effective_to <= known_at)
            ):
                continue
            if not version.source_record_id.strip():
                continue
            asset = version.payload.get("asset_code")
            available_at = version.available_at or _parse_aware(version.payload.get("available_at"))
            group_code = version.payload.get("group_code")
            group_revision = version.payload.get("group_revision")
            if (
                not isinstance(asset, str)
                or not asset
                or asset != asset.strip()
                or len(asset) > 40
                or any(character.isspace() for character in asset)
                or group_code != pool_id
                or type(group_revision) is not int
                or group_revision != self.group_revision
                or version.business_key != f"{pool_id}|r{self.group_revision}|{asset}"
                or available_at is None
                or available_at.tzinfo is None
                or available_at.utcoffset() is None
                or available_at > known_at
            ):
                continue
            out.append(
                MembershipEvidence(
                    etf_id=asset,
                    report_period_end=version.effective_at.date(),
                    available_at=available_at,
                    holder_entity_id=pool_id,
                    covers_complete_report=False,
                    required=asset in self.required,
                )
            )
        _check_roster(self.required, out)
        return out


class MembershipRosterMismatchError(EtfActivityError):
    """Expose roster gaps without silently changing the observation denominator."""

    def __init__(
        self, missing_member_ids: tuple[str, ...], unexpected_member_ids: tuple[str, ...]
    ) -> None:
        """Store the explicit missing and unexpected member identifiers."""
        self.missing_member_ids = missing_member_ids
        self.unexpected_member_ids = unexpected_member_ids
        super().__init__("MEMBERSHIP_ROSTER_MISMATCH")


@dataclass(frozen=True, slots=True)
class DataCenterSessionReader:
    """Read open sessions from one exact Data Center exchange-calendar snapshot."""

    calendar: ReadExchangeCalendarSnapshotUseCase
    reference: ExchangeCalendarSnapshotReference
    known_at: datetime

    def read_sessions(self, through: date) -> Sequence[date]:
        """Return ascending open dates up to ``through`` inside the exact snapshot."""
        snapshot = self.calendar.execute(self.reference, known_at=self.known_at)
        return sorted(
            day.calendar_date
            for day in snapshot.candidate.days
            if day.is_open and day.calendar_date <= through
        )


class UnavailableShareReader:
    """Data Center has no standardized ETF total-share dataset; shares stay unknown."""

    def read_shares(
        self, etf_ids: Sequence[str], start: date, end: date, known_at: datetime
    ) -> Sequence[ShareObservation]:
        """Return no versions, so share quality is reported as unknown."""
        return ()


class UnavailableScaleReader:
    """Data Center has no lagged ETF scale dataset; coverage stays unknown."""

    def read_lagged_scale(
        self, etf_ids: Sequence[str], known_at: datetime
    ) -> Mapping[str, float | None]:
        """Return unknown scale for every ETF, so the pool cannot be complete."""
        return dict.fromkeys(etf_ids)
