"""CAL-04 SSE share-page parser tests, including the retained real 2024-04-30 pages."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from apps.research.infrastructure.sse_etf_share_parser import (
    SseSharePageError,
    parse_sse_etf_share_pages,
)

DAY = date(2024, 4, 30)
CLOCK = datetime(2026, 11, 11, tzinfo=UTC)
REAL = Path(".tmp/cal01-m0-close-20261111/sources")


def _page(no: int, count: int, total: int, rows: list[dict[str, str]]) -> bytes:
    block = {"pageNo": no, "pageCount": count, "total": total, "data": rows}
    return json.dumps({"pageHelp": block}).encode("utf-8")


def _row(num: int, code: str, vol: str = "10.5", day: str = "2024-04-30") -> dict[str, str]:
    return {"STAT_DATE": day, "SEC_CODE": code, "NUM": str(num), "TOT_VOL": vol}


def _parse(pages: list[bytes]):
    return parse_sse_etf_share_pages(
        pages, expected_session=DAY, unit="10k_shares", available_at=CLOCK
    )


def test_two_page_snapshot_parses_and_keeps_unit_and_clock() -> None:
    snap = _parse(
        [
            _page(1, 2, 3, [_row(1, "510050"), _row(2, "510300")]),
            _page(2, 2, 3, [_row(3, "588000", "1,234.5")]),
        ]
    )
    assert [o.etf_id for o in snap.observations] == ["510050", "510300", "588000"]
    last = snap.observations[-1]
    assert (last.shares, last.unit, last.source_as_of, last.available_at) == (
        1234.5,
        "10k_shares",
        DAY,
        CLOCK,
    )


def test_unparsable_volume_is_unknown_not_zero() -> None:
    snap = _parse([_page(1, 1, 3, [_row(1, "A", "-"), _row(2, "B", "0"), _row(3, "C")])])
    assert snap.unknown_share_codes == ("A", "B")
    assert [o.shares for o in snap.observations] == [None, None, 10.5]


@pytest.mark.parametrize(
    ("pages", "code"),
    [
        ([], "PAGES_MISSING"),
        ([b"\xff\xfe"], "PAGE_UNDECODABLE"),
        ([b"[]"], "PAGE_SHAPE_INVALID"),
        ([_page(1, 1, 0, [])], "SNAPSHOT_EMPTY"),
        ([_page(1, 2, 2, [_row(1, "A"), _row(2, "B")])], "PAGE_COUNT_MISMATCH"),
        ([_page(1, 1, 3, [_row(1, "A"), _row(2, "B")])], "ROW_COUNT_MISMATCH"),
        ([_page(1, 1, 2, [_row(1, "A"), _row(2, "A")])], "CODES_INVALID"),
        ([_page(1, 1, 2, [_row(1, "A"), _row(3, "B")])], "NUM_NOT_CONTIGUOUS"),
        ([_page(1, 1, 2, [_row(1, "A"), _row(2, "B", day="2024-04-29")])], "STAT_DATE_MISMATCH"),
        ([_page(2, 1, 1, [_row(1, "A")])], "PAGE_SEQUENCE_INVALID"),
    ],
)
def test_structural_defects_reject_whole_snapshot(pages: list[bytes], code: str) -> None:
    with pytest.raises(SseSharePageError) as exc:
        _parse(pages)
    assert exc.value.code == code


def test_unit_and_clock_are_required() -> None:
    page = [_page(1, 1, 1, [_row(1, "A")])]
    with pytest.raises(SseSharePageError):
        parse_sse_etf_share_pages(page, expected_session=DAY, unit=" ", available_at=CLOCK)
    with pytest.raises(SseSharePageError):
        parse_sse_etf_share_pages(
            page, expected_session=DAY, unit="u", available_at=datetime(2026, 1, 1)
        )


@pytest.mark.skipif(not REAL.exists(), reason="retained local originals are git-ignored")
def test_retained_real_snapshot_matches_recorded_validation() -> None:
    pages = [(REAL / f"sse-etf-20240430-page{i}.json").read_bytes() for i in range(1, 23)]
    snap = _parse(pages)
    assert len(snap.observations) == 538 and snap.unknown_share_codes == ()
    by = {o.etf_id: o.shares for o in snap.observations}
    assert by["510050"] == 4633986.68 and by["588900"] == 39478.3
    holiday = (REAL / "sse-etf-20240501-page1.json").read_bytes()
    with pytest.raises(SseSharePageError) as exc:
        parse_sse_etf_share_pages(
            [holiday], expected_session=date(2024, 5, 1), unit="u", available_at=CLOCK
        )
    assert exc.value.code == "SNAPSHOT_EMPTY"
