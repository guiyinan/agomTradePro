"""CAL-04 Data Center-backed reader tests with in-memory Data Center ports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import pytest

from apps.data_center.domain.entities import PriceBar
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.pit import KnowledgeScope, PITFactVersion, PITQuality
from apps.research.domain.etf_activity import EtfActivityError
from apps.research.infrastructure.etf_activity_sources import (
    DataCenterMembershipReader,
    DataCenterTurnoverReader,
    MembershipRosterMismatchError,
    UnavailableScaleReader,
    UnavailableShareReader,
)

DAY = date(2024, 4, 30)
FETCH = datetime(2024, 4, 30, 3, tzinfo=UTC)  # before the 07:00 UTC close


def _bar(
    amount: float | None, source: str, fetched: datetime = FETCH, freq: str = "1d"
) -> PriceBar:
    return PriceBar(
        asset_code="510300.SH",
        bar_date=DAY,
        open=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
        freq=freq,
        amount=amount,
        source=source,
        fetched_at=fetched,
    )


class Bars:
    def __init__(self, bars: list[PriceBar]) -> None:
        self.bars = bars
        self.calls: list[tuple[Sequence[str], date | None, date | None]] = []

    def get_bars_for_assets(
        self,
        asset_codes: Sequence[str],
        start: date | None = None,
        end: date | None = None,
        limit: int = 5000,
    ) -> Mapping[str, tuple[PriceBar, ...]]:
        self.calls.append((asset_codes, start, end))
        return {"510300.SH": tuple(self.bars)}


def _read(bars: list[PriceBar]):
    reader = DataCenterTurnoverReader(cast(Any, Bars(bars)))
    return reader.read_turnover(["510300.SH"], DAY, DAY)


def test_turnover_available_after_close_and_fetch() -> None:
    [obs] = _read([_bar(1000.0, "tushare")])
    assert obs.turnover == 1000.0
    assert obs.available_at == cn_market_session_close_utc(DAY)  # fetch was before close
    late = FETCH + timedelta(days=1)
    [obs] = _read([_bar(1000.0, "tushare", late)])
    assert obs.available_at == late


def test_consistent_sources_use_first_seen_and_conflict_is_unknown() -> None:
    early = FETCH - timedelta(hours=1)
    [ok] = _read([_bar(1005.0, "b"), _bar(1000.0, "a", early)])
    assert ok.turnover == 1000.0
    [conflict] = _read([_bar(1000.0, "a"), _bar(1100.0, "b")])
    assert conflict.turnover is None
    [missing] = _read([_bar(1000.0, "a"), _bar(None, "b")])
    assert missing.turnover is None


def test_non_daily_bars_are_ignored() -> None:
    assert _read([_bar(1.0, "a", freq="5m")]) == []


def test_naive_bar_fetch_clock_is_rejected() -> None:
    with pytest.raises(EtfActivityError, match="TURNOVER_CLOCK_INVALID"):
        _read([_bar(1000.0, "a", datetime(2024, 4, 30, 3))])


def _version(
    asset: str,
    available: datetime | None,
    payload_avail: str | None = None,
    *,
    ingested: datetime = FETCH,
    quality: PITQuality = PITQuality.VERIFIED,
) -> PITFactVersion:
    payload: dict[str, object] = {
        "asset_code": asset,
        "group_code": "HUIJIN_DISCLOSED",
        "group_revision": 1,
    }
    if payload_avail:
        payload["available_at"] = payload_avail
    return PITFactVersion(
        version_id=1,
        dataset="research.asset_group_membership.v1",
        business_key=f"HUIJIN_DISCLOSED|r1|{asset}",
        effective_at=datetime(2023, 12, 31, tzinfo=UTC),
        effective_to=None,
        available_at=available,
        ingested_at=ingested,
        superseded_at=None,
        revision_number=0,
        source_record_id="annual-report-2023",
        content_hash="a" * 64,
        pit_quality=quality,
        payload=payload,
    )


class Facade:
    def __init__(self, versions: list[PITFactVersion]) -> None:
        self.versions = versions
        self.kwargs: dict[str, object] = {}

    def list_asset_group_memberships(self, **kwargs: object) -> list[PITFactVersion]:
        self.kwargs = kwargs
        return self.versions


def test_membership_maps_pit_versions_and_uses_known_at() -> None:
    avail = datetime(2024, 3, 30, tzinfo=UTC)
    facade = Facade(
        [
            _version("510300.SH", avail),
            _version("510050.SH", None, "2024-03-31T00:00:00+00:00"),
            _version("", avail),
            _version("510500.SH", None, "not-a-date"),
        ]
    )
    reader = DataCenterMembershipReader(cast(Any, facade), 1, frozenset({"510300.SH", "510050.SH"}))
    known = datetime(2024, 5, 1, tzinfo=UTC)
    got = reader.read_membership("HUIJIN_DISCLOSED", known)
    assert facade.kwargs == {
        "group_code": "HUIJIN_DISCLOSED",
        "group_revision": 1,
        "as_of_time": known,
        "knowledge_scope": KnowledgeScope.SYSTEM,
    }
    assert [(m.etf_id, m.required) for m in got] == [("510300.SH", True), ("510050.SH", True)]
    assert got[0].report_period_end == date(2023, 12, 31)
    assert got[0].holder_entity_id == "HUIJIN_DISCLOSED"


def test_membership_rejects_missing_or_unexpected_denominator_members() -> None:
    avail = datetime(2024, 3, 30, tzinfo=UTC)
    known = datetime(2024, 5, 1, tzinfo=UTC)
    reader = DataCenterMembershipReader(
        cast(Any, Facade([_version("510300.SH", avail)])),
        1,
        frozenset({"510300.SH", "510050.SH"}),
    )
    with pytest.raises(MembershipRosterMismatchError) as error:
        reader.read_membership("HUIJIN_DISCLOSED", known)
    assert error.value.missing_member_ids == ("510050.SH",)
    assert error.value.unexpected_member_ids == ()

    unexpected = DataCenterMembershipReader(
        cast(Any, Facade([_version("510500.SH", avail)])),
        1,
        frozenset({"510300.SH"}),
    )
    with pytest.raises(MembershipRosterMismatchError) as error:
        unexpected.read_membership("HUIJIN_DISCLOSED", known)
    assert error.value.missing_member_ids == ("510300.SH",)
    assert error.value.unexpected_member_ids == ("510500.SH",)


def test_system_known_and_verified_membership_are_required() -> None:
    avail = datetime(2024, 3, 30, tzinfo=UTC)
    known = datetime(2024, 5, 1, tzinfo=UTC)
    late = DataCenterMembershipReader(
        cast(Any, Facade([_version("510300.SH", avail, ingested=known + timedelta(seconds=1))])),
        1,
        frozenset({"510300.SH"}),
    )
    with pytest.raises(MembershipRosterMismatchError):
        late.read_membership("HUIJIN_DISCLOSED", known)

    unverified = DataCenterMembershipReader(
        cast(Any, Facade([_version("510300.SH", avail, quality=PITQuality.UNKNOWN)])),
        1,
        frozenset({"510300.SH"}),
    )
    with pytest.raises(MembershipRosterMismatchError):
        unverified.read_membership("HUIJIN_DISCLOSED", known)

    not_public_yet = DataCenterMembershipReader(
        cast(Any, Facade([_version("510300.SH", known + timedelta(seconds=1))])),
        1,
        frozenset({"510300.SH"}),
    )
    with pytest.raises(MembershipRosterMismatchError):
        not_public_yet.read_membership("HUIJIN_DISCLOSED", known)

    with pytest.raises(EtfActivityError, match="MEMBERSHIP_SCOPE_MUST_BE_SYSTEM_KNOWN"):
        DataCenterMembershipReader(
            cast(Any, Facade([])),
            1,
            frozenset({"510300.SH"}),
            KnowledgeScope.PUBLIC,
        )


def test_duplicate_membership_versions_are_rejected() -> None:
    avail = datetime(2024, 3, 30, tzinfo=UTC)
    reader = DataCenterMembershipReader(
        cast(Any, Facade([_version("510300.SH", avail), _version("510300.SH", avail)])),
        1,
        frozenset({"510300.SH"}),
    )
    with pytest.raises(EtfActivityError, match="MEMBERSHIP_DUPLICATE_VERSION"):
        reader.read_membership("HUIJIN_DISCLOSED", datetime(2024, 5, 1, tzinfo=UTC))


def test_missing_datasets_stay_unknown() -> None:
    known = datetime(2024, 5, 1, tzinfo=UTC)
    assert UnavailableShareReader().read_shares(["A"], DAY, DAY, known) == ()
    assert UnavailableScaleReader().read_lagged_scale(["A", "B"], known) == {"A": None, "B": None}
