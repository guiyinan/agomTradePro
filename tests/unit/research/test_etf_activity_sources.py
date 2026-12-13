"""CAL-04 Data Center-backed reader tests with in-memory Data Center ports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import pytest

from apps.data_center.domain.entities import PriceBar
from apps.data_center.domain.enums import PriceAdjustment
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
FETCH = datetime(2024, 4, 30, 8, tzinfo=UTC)  # after the 07:00 UTC close


def _bar(
    amount: float | None,
    source: str,
    fetched: datetime | None = None,
    freq: str = "1d",
    *,
    day: date = DAY,
    asset: str = "510300.SH",
    adjustment: PriceAdjustment = PriceAdjustment.NONE,
) -> PriceBar:
    fetched_at = fetched or cn_market_session_close_utc(day) + timedelta(hours=1)
    return PriceBar(
        asset_code=asset,
        bar_date=day,
        open=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
        freq=freq,
        adjustment=adjustment,
        amount=amount,
        source=source,
        fetched_at=fetched_at,
    )


class Bars:
    def __init__(
        self,
        bars: list[PriceBar],
        response: Mapping[str, tuple[PriceBar, ...]] | None = None,
    ) -> None:
        self.bars = bars
        self.response = response
        self.calls: list[tuple[Sequence[str], date | None, date | None, int]] = []

    def get_bars_for_assets(
        self,
        asset_codes: Sequence[str],
        start: date | None = None,
        end: date | None = None,
        limit: int = 5000,
    ) -> Mapping[str, tuple[PriceBar, ...]]:
        self.calls.append((asset_codes, start, end, limit))
        if self.response is not None:
            return self.response
        return {"510300.SH": tuple(self.bars[:limit])}


def _read(
    bars: list[PriceBar],
    *,
    start: date = DAY,
    end: date = DAY,
    response: Mapping[str, tuple[PriceBar, ...]] | None = None,
):
    reader = DataCenterTurnoverReader(cast(Any, Bars(bars, response)))
    return reader.read_turnover(["510300.SH"], start, end)


def test_turnover_available_after_close_and_fetch() -> None:
    [obs] = _read([_bar(1000.0, "tushare")])
    assert obs.turnover == 1000.0
    assert obs.available_at == FETCH
    late = FETCH + timedelta(days=1)
    [obs] = _read([_bar(1000.0, "tushare", late)])
    assert obs.available_at == late


def test_turnover_fetched_before_session_close_is_rejected() -> None:
    before_close = cn_market_session_close_utc(DAY) - timedelta(minutes=1)
    with pytest.raises(EtfActivityError, match="TURNOVER_FETCH_PRECEDES_SESSION_CLOSE"):
        _read([_bar(1000.0, "tushare", before_close)])


def test_consistent_sources_use_first_seen_and_conflict_is_unknown() -> None:
    early = FETCH - timedelta(hours=1)
    [ok] = _read([_bar(1005.0, "b"), _bar(1000.0, "a", early)])
    assert ok.turnover == 1000.0
    [conflict] = _read([_bar(1000.0, "a"), _bar(1100.0, "b")])
    assert conflict.turnover is None
    [missing] = _read([_bar(1000.0, "a"), _bar(None, "b")])
    assert missing.turnover is None


def test_only_unadjusted_daily_bars_are_used() -> None:
    [observation] = _read(
        [
            _bar(1000.0, "raw"),
            _bar(2000.0, "adjusted", adjustment=PriceAdjustment.FORWARD),
        ]
    )
    assert observation.turnover == 1000.0


def test_duplicate_source_natural_key_is_rejected() -> None:
    with pytest.raises(EtfActivityError, match="TURNOVER_DUPLICATE_SOURCE_ROW"):
        _read([_bar(1000.0, "a"), _bar(1000.0, "a")])


def test_non_daily_bars_are_ignored() -> None:
    assert _read([_bar(1.0, "a", freq="5m")]) == []


def test_missing_asset_keeps_an_unknown_gap_and_extra_asset_is_rejected() -> None:
    assert _read([], response={}) == []
    with pytest.raises(EtfActivityError, match="TURNOVER_ASSET_SCOPE_MISMATCH"):
        _read([], response={"510300.SH": (), "510050.SH": ()})


def test_alias_result_cannot_be_used_for_a_different_requested_asset() -> None:
    with pytest.raises(EtfActivityError, match="TURNOVER_ASSET_ID_MISMATCH"):
        _read(
            [],
            response={
                "510300.SH": (_bar(1000.0, "tushare", asset="510999.SH"),),
            },
        )


def test_bounded_read_requests_one_extra_row_and_blocks_truncation() -> None:
    start = date(2024, 11, 2)
    end = date(2024, 11, 30)
    limit = (end - start).days * 4 + 4
    bars: list[PriceBar] = []
    for index in range(limit):
        day = end - timedelta(days=index // 4)
        bars.append(
            _bar(
                100.0,
                f"source-{index}",
                cn_market_session_close_utc(day) + timedelta(minutes=1),
                day=day,
            )
        )
    bars.append(
        _bar(
            199.0,
            "hidden-oldest-day-conflict",
            cn_market_session_close_utc(start) + timedelta(minutes=1),
            day=start,
        )
    )
    port = Bars(bars)
    reader = DataCenterTurnoverReader(cast(Any, port))

    with pytest.raises(EtfActivityError, match="TURNOVER_SOURCE_TRUNCATED"):
        reader.read_turnover(["510300.SH"], start, end)

    assert port.calls[-1] == (["510300.SH"], start, end, limit + 1)


def test_missing_historical_dates_are_not_filled_or_rejected_as_a_window() -> None:
    start = date(2024, 11, 2)
    end = date(2024, 11, 30)
    observations = _read([_bar(100.0, "tushare", day=end)], start=start, end=end)
    assert [(item.session_on, item.turnover) for item in observations] == [(end, 100.0)]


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


def test_turnover_rejects_timestamp_in_place_of_session_date() -> None:
    with pytest.raises(EtfActivityError, match="TURNOVER_DATE_SCOPE_MISMATCH"):
        _read([_bar(1000.0, "a", day=FETCH)])
