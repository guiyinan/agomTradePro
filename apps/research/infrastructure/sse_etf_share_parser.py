"""Parse retained SSE daily ETF total-share query pages into share observations.

Pure bytes-to-Domain conversion with no network, Django or clock access. The page does
not state its unit, so the caller must supply the unit it has verified; the true
availability clock is likewise supplied (the statistics date is not an available time).
Structural defects reject the whole snapshot; a single unparsable ``TOT_VOL`` stays
unknown instead of becoming zero.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import cast

from apps.research.domain.etf_activity import ShareObservation
from shared.numeric import safe_float


class SseSharePageError(ValueError):
    """Reject a structurally unusable snapshot with a stable reason code."""

    def __init__(self, code: str) -> None:
        """Keep the rejection code."""
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class SseShareSnapshot:
    """One complete, validated one-day share snapshot."""

    session_on: date
    observations: tuple[ShareObservation, ...]
    unknown_share_codes: tuple[str, ...]


def _page(raw: bytes) -> Mapping[str, object]:
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SseSharePageError("PAGE_UNDECODABLE") from exc
    help_block = decoded.get("pageHelp") if isinstance(decoded, dict) else None
    if not isinstance(help_block, dict):
        raise SseSharePageError("PAGE_SHAPE_INVALID")
    return cast(Mapping[str, object], help_block)


def _int(value: object, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise SseSharePageError(code)
    try:
        return int(value)
    except ValueError as exc:
        raise SseSharePageError(code) from exc


def parse_sse_etf_share_pages(
    pages: Sequence[bytes],
    *,
    expected_session: date,
    unit: str,
    available_at: datetime,
) -> SseShareSnapshot:
    """Validate all pages of one statistics date and return share observations.

    Requires consecutive pages 1..pageCount, a constant total, a row count equal to
    that total, every ``STAT_DATE`` equal to ``expected_session``, unique security
    codes and ``NUM`` running 1..total without gaps. An empty single page is a closed
    market day and is rejected here, because it carries no snapshot.
    """
    if not unit.strip():
        raise SseSharePageError("UNIT_MISSING")
    if available_at.tzinfo is None:
        raise SseSharePageError("CLOCK_NAIVE")
    if not pages:
        raise SseSharePageError("PAGES_MISSING")
    blocks = [_page(raw) for raw in pages]
    total = _int(blocks[0].get("total"), "TOTAL_INVALID")
    page_count = _int(blocks[0].get("pageCount"), "PAGE_COUNT_INVALID")
    if total <= 0:
        raise SseSharePageError("SNAPSHOT_EMPTY")
    if len(blocks) != page_count:
        raise SseSharePageError("PAGE_COUNT_MISMATCH")
    rows: list[Mapping[str, object]] = []
    for expected_no, block in enumerate(blocks, start=1):
        if (
            _int(block.get("pageNo"), "PAGE_NO_INVALID") != expected_no
            or _int(block.get("total"), "TOTAL_INVALID") != total
        ):
            raise SseSharePageError("PAGE_SEQUENCE_INVALID")
        data = block.get("data")
        if not isinstance(data, list):
            raise SseSharePageError("PAGE_SHAPE_INVALID")
        rows.extend(cast(Mapping[str, object], r) for r in data if isinstance(r, dict))
    if len(rows) != total:
        raise SseSharePageError("ROW_COUNT_MISMATCH")
    codes = [str(r.get("SEC_CODE", "")).strip() for r in rows]
    if any(not c for c in codes) or len(set(codes)) != len(codes):
        raise SseSharePageError("CODES_INVALID")
    if [_int(r.get("NUM"), "NUM_INVALID") for r in rows] != list(range(1, total + 1)):
        raise SseSharePageError("NUM_NOT_CONTIGUOUS")
    if any(str(r.get("STAT_DATE")) != expected_session.isoformat() for r in rows):
        raise SseSharePageError("STAT_DATE_MISMATCH")
    observations: list[ShareObservation] = []
    unknown: list[str] = []
    for code, row in zip(codes, rows, strict=True):
        shares = safe_float(row.get("TOT_VOL"), strip_chars=",")
        if shares is None or shares <= 0:
            shares = None
            unknown.append(code)
        observations.append(
            ShareObservation(code, expected_session, shares, unit, expected_session, available_at)
        )
    return SseShareSnapshot(expected_session, tuple(observations), tuple(unknown))
