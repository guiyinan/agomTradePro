"""Read-only parsing for SSE-listed fund annual-report holder tables."""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Literal, cast
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from apps.data_center.domain.research_data_foundation import PITAssetGroupMembership
from core.exceptions import DataFetchError

SSE_DATE_ONLY_NEXT_LOCAL_DAY_START_V1 = "sse_date_only_next_local_day_start_v1"
_SSE_LOCAL_TIMEZONE = ZoneInfo("Asia/Shanghai")
_JSONP_RE = re.compile(r"^\s*[\w.$]+\s*\((.*)\)\s*;?\s*$", re.DOTALL)
_DATE_RE = re.compile(r"(?P<year>\d{4})\s*年\s*(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日")
_NEXT_SECTION_RE = re.compile(r"(?m)^[ \t]*9\.3\s*期末")
_HOLDER_ROW_RE = re.compile(r"(?m)^[ \t]*(?P<rank>11|10|[1-9])(?:[ \t]+(?=\S)|[ \t]*(?=\r?$))")
_HOLDER_VALUE_RE = re.compile(r"(?<!\S)(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\.[0-9]{2,4}(?!\S)")


@dataclass(frozen=True, slots=True)
class SSEListedFundHolderRow:
    """One holder row reported in an SSE annual-report table."""

    rank: int
    holder_name: str
    share_count: Decimal
    listed_share_percentage: Decimal

    def __post_init__(self) -> None:
        """Reject incomplete or invalid reported holder values."""

        if type(self.rank) is not int or not 1 <= self.rank <= 10:
            raise ValueError("holder rank must be in the reported top ten")
        if not isinstance(self.holder_name, str) or not self.holder_name.strip():
            raise ValueError("holder name cannot be blank")
        if (
            not isinstance(self.share_count, Decimal)
            or not self.share_count.is_finite()
            or self.share_count <= 0
        ):
            raise ValueError("holder share count must be positive and finite")
        if (
            not isinstance(self.listed_share_percentage, Decimal)
            or not self.listed_share_percentage.is_finite()
            or self.listed_share_percentage < 0
            or self.listed_share_percentage > 100
        ):
            raise ValueError("holder listed-share percentage is outside 0 to 100")


@dataclass(frozen=True, slots=True)
class SSEFundHolderDisclosure:
    """Parsed SSE holder evidence with explicit publication-time precision."""

    security_code: str
    report_year: int
    report_period_end: date
    publication_date: date
    published_time_precision: Literal["date"]
    available_at: datetime
    availability_rule: str
    document_url: str
    source_record_id: str
    announcement_sha256: str
    report_sha256: str
    page_number: int
    table_scope: Literal["top_ten"]
    table_is_complete: bool
    holders: tuple[SSEListedFundHolderRow, ...]


@dataclass(frozen=True, slots=True)
class SSEFundHolderMembershipCandidate:
    """A parsed holder row paired with an existing Data Center PIT member."""

    membership: PITAssetGroupMembership
    holder_name: str
    share_count: Decimal
    listed_share_percentage: Decimal
    report_period_end: date
    source_document_sha256: str
    disclosure_page_number: int


def parse_sse_fund_annual_report(
    announcement_response: bytes,
    report_pdf: bytes,
    *,
    security_code: str,
    report_year: int,
) -> SSEFundHolderDisclosure:
    """Parse an SSE annual-report disclosure without writing or fetching data."""

    if not isinstance(security_code, str) or re.fullmatch(r"[0-9]{6}", security_code) is None:
        raise ValueError("security_code must contain six digits")
    if type(report_year) is not int or report_year < 1900:
        raise ValueError("report_year is invalid")
    try:
        return _parse_annual_report(announcement_response, report_pdf, security_code, report_year)
    except (ValueError, PdfReadError, OSError) as error:
        message = (
            str(error) if isinstance(error, ValueError) else "annual-report PDF cannot be read"
        )
        raise DataFetchError(message, code="SSE_FUND_HOLDER_DISCLOSURE_INVALID") from error


def _parse_annual_report(
    announcement_response: bytes, report_pdf: bytes, security_code: str, report_year: int
) -> SSEFundHolderDisclosure:
    if not announcement_response or not report_pdf:
        raise ValueError("announcement response and annual report bytes are required")

    announcement_body = _parse_jsonp(announcement_response)
    announcement = _find_annual_report_announcement(
        announcement_body,
        security_code=security_code,
        report_year=report_year,
    )
    publication_date = _parse_iso_date(
        _required_string(announcement, "SSEDATE"),
        field_name="SSEDATE",
    )
    document_path = _validate_document_path(
        _required_string(announcement, "URL"),
        security_code=security_code,
        publication_date=publication_date,
    )
    document_url = f"https://www.sse.com.cn{document_path}"

    reader = PdfReader(io.BytesIO(report_pdf))
    if reader.is_encrypted:
        raise ValueError("encrypted annual-report PDFs are not supported")

    page_texts = tuple(page.extract_text() or "" for page in reader.pages)
    if not page_texts:
        raise ValueError("annual-report PDF has no pages")
    report_period_end, send_date = _parse_report_cover(
        page_texts[0],
        report_year=report_year,
    )
    codes = re.findall(r"基金主代码\s*([0-9]{6})(?!\d)", "\n".join(page_texts))
    if codes != [security_code]:
        raise ValueError("annual-report fund code is missing, ambiguous or mismatched")
    if report_period_end >= publication_date:
        raise ValueError("publication date must follow the report period")
    if send_date != publication_date:
        raise ValueError("publication date differs between SSE announcement and report")

    holder_page_matches = tuple(
        (page_number, page_text)
        for page_number, page_text in enumerate(page_texts, start=1)
        if _is_holder_table_page(page_text)
    )
    if len(holder_page_matches) != 1:
        raise ValueError("annual report must contain one unambiguous top-ten holder table")
    page_number, holder_page_text = holder_page_matches[0]
    if page_number < len(page_texts) and not _NEXT_SECTION_RE.search(holder_page_text):
        holder_page_text += _continuation_note(page_texts, page_number, report_year)
    holders = _parse_top_ten_holder_rows(holder_page_text)

    report_sha256 = sha256(report_pdf).hexdigest()
    announcement_sha256 = sha256(announcement_response).hexdigest()
    source_record_id = (
        f"sse_fund_annual:{security_code}:{publication_date.isoformat()}:{report_sha256}"
    )
    available_at = datetime.combine(
        publication_date + timedelta(days=1),
        time.min,
        tzinfo=_SSE_LOCAL_TIMEZONE,
    )
    return SSEFundHolderDisclosure(
        security_code=security_code,
        report_year=report_year,
        report_period_end=report_period_end,
        publication_date=publication_date,
        published_time_precision="date",
        available_at=available_at,
        availability_rule=SSE_DATE_ONLY_NEXT_LOCAL_DAY_START_V1,
        document_url=document_url,
        source_record_id=source_record_id,
        announcement_sha256=announcement_sha256,
        report_sha256=report_sha256,
        page_number=page_number,
        table_scope="top_ten",
        table_is_complete=False,
        holders=holders,
    )


def build_sse_fund_holder_membership_candidates(
    disclosure: SSEFundHolderDisclosure,
    *,
    holder_name: str,
    group_code: str,
    group_revision: int,
    group_source: str,
    revision_number: int,
) -> tuple[SSEFundHolderMembershipCandidate, ...]:
    """Adapt exact-name report rows to the existing Data Center PIT member type."""

    target_name = holder_name.strip()
    if not target_name:
        raise ValueError("holder_name cannot be blank")
    matching_rows = tuple(row for row in disclosure.holders if row.holder_name == target_name)
    if len(matching_rows) > 1:
        raise ValueError("holder name is duplicated in the disclosed top-ten table")

    candidates: list[SSEFundHolderMembershipCandidate] = []
    for row in matching_rows:
        membership = PITAssetGroupMembership(
            group_code=group_code,
            group_revision=group_revision,
            asset_code=disclosure.security_code,
            effective_at=disclosure.available_at,
            effective_to=None,
            available_at=disclosure.available_at,
            revision_number=revision_number,
            source=group_source,
            source_record_id=(
                f"{disclosure.source_record_id}:p{disclosure.page_number}:r{row.rank}"
            ),
        )
        candidates.append(
            SSEFundHolderMembershipCandidate(
                membership=membership,
                holder_name=row.holder_name,
                share_count=row.share_count,
                listed_share_percentage=row.listed_share_percentage,
                report_period_end=disclosure.report_period_end,
                source_document_sha256=disclosure.report_sha256,
                disclosure_page_number=disclosure.page_number,
            )
        )
    return tuple(candidates)


def _parse_jsonp(response: bytes) -> dict[str, object]:
    """Decode the SSE JSONP response at the external-input boundary."""

    try:
        body = response.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("SSE announcement response is not UTF-8") from error
    match = _JSONP_RE.fullmatch(body)
    if match is None:
        raise ValueError("SSE announcement response is not a JSONP callback")
    try:
        payload: object = json.loads(match.group(1))
    except json.JSONDecodeError as error:
        raise ValueError("SSE announcement JSONP payload is invalid") from error
    return _string_keyed_mapping(payload, field_name="announcement payload")


def _find_annual_report_announcement(
    payload: dict[str, object],
    *,
    security_code: str,
    report_year: int,
) -> dict[str, object]:
    """Select one exact security/year annual-report record from SSE metadata."""

    page_help = _string_keyed_mapping(payload.get("pageHelp"), field_name="pageHelp")
    data = page_help.get("data")
    if not isinstance(data, list):
        raise ValueError("SSE announcement data must be a list")

    title_marker = f"{report_year}年年度报告"
    matches: list[dict[str, object]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        record = _string_keyed_mapping(item, field_name="announcement record")
        title = record.get("TITLE")
        if (
            record.get("SECURITY_CODE") == security_code
            and record.get("ORG_BULLETIN_TYPE_DESC") == "年度报告"
            and isinstance(title, str)
            and title_marker in re.sub(r"\s+", "", title)
        ):
            matches.append(record)
    if len(matches) != 1:
        raise ValueError("SSE metadata must identify one matching annual report")
    return matches[0]


def _string_keyed_mapping(value: object, *, field_name: str) -> dict[str, object]:
    """Narrow decoded JSON objects to string keys and object-valued entries."""

    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{field_name} must be an object with string keys")
    return cast(dict[str, object], value)


def _required_string(record: dict[str, object], key: str) -> str:
    """Read one non-blank text field from an external record."""

    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"SSE announcement field {key} is missing")
    return value.strip()


def _parse_iso_date(value: str, *, field_name: str) -> date:
    """Parse a strict ISO calendar date from the SSE response."""

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
        raise ValueError(f"{field_name} must use YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{field_name} is not a calendar date") from error


def _validate_document_path(
    value: str,
    *,
    security_code: str,
    publication_date: date,
) -> str:
    """Bind the response to an SSE fund-announcement PDF path."""

    parsed = urlsplit(value)
    path = parsed.path
    expected_basename = f"/{security_code}_{publication_date:%Y%m%d}_"
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.query
        or parsed.fragment
        or not path.startswith("/disclosure/fund/announcement/")
        or expected_basename not in path
        or not path.lower().endswith(".pdf")
    ):
        raise ValueError("SSE annual-report document path is outside the expected scope")
    return path


def _parse_report_cover(cover_text: str, *, report_year: int) -> tuple[date, date]:
    """Extract the report-period end and printed send date from the PDF cover."""

    title_marker = re.search(rf"{report_year}\s*年\s*年度报告", cover_text)
    if title_marker is None:
        raise ValueError("annual-report cover does not match the requested report year")
    report_period_end: date | None = None
    for match in _DATE_RE.finditer(cover_text, title_marker.end()):
        parsed = _date_from_chinese_match(match)
        if parsed.year == report_year:
            report_period_end = parsed
            break
    if report_period_end is None:
        raise ValueError("annual-report cover is missing its report-period date")

    send_label = re.search(r"送出日期\s*[：:]?", cover_text)
    if send_label is None:
        raise ValueError("annual-report cover is missing its send date")
    printed = re.sub(r"\s+", "", cover_text[send_label.end() :])
    send_match = _DATE_RE.match(printed)
    if send_match is not None:
        return report_period_end, _date_from_chinese_match(send_match)
    spelled = re.match(
        r"([〇零一二三四五六七八九]{4})年([一二三四五六七八九十]+)月([一二三四五六七八九十]+)日",
        printed,
    )
    if spelled is None:
        raise ValueError("annual-report send date is invalid")
    digits = str.maketrans("〇零一二三四五六七八九", "00123456789")
    return report_period_end, date(
        int(spelled[1].translate(digits)),
        _chinese_calendar_number(spelled[2]),
        _chinese_calendar_number(spelled[3]),
    )


def _chinese_calendar_number(text: str) -> int:
    """Decode canonical nonzero month/day numerals; date validates the range."""
    digits = "〇一二三四五六七八九"
    if len(text) == 1 and text in digits:
        return digits.index(text)
    match = re.fullmatch(r"([二三]?)十([一二三四五六七八九]?)", text)
    if not match:
        raise ValueError("annual-report send date is invalid")
    return 10 * digits.index(match[1] or "一") + digits.index(match[2] or "〇")


def _date_from_chinese_match(match: re.Match[str]) -> date:
    """Convert a validated Chinese date fragment to a calendar date."""

    try:
        return date(
            int(match.group("year")),
            int(match.group("month")),
            int(match.group("day")),
        )
    except ValueError as error:
        raise ValueError("annual-report date is not a calendar date") from error


def _is_holder_table_page(page_text: str) -> bool:
    """Recognize the numbered listed-fund top-holder table and its headers."""

    compact = re.sub(r"\s+", "", page_text)
    return all(
        marker in compact
        for marker in (
            "9.2期末上市基金前十名持有人",
            "序号",
            "持有人名称",
            "持有份额（份）",
            "占上市总份额比例",
        )
    )


def _continuation_note(pages: tuple[str, ...], page_number: int, report_year: int) -> str:
    """Accept only the immediately following note, never another page of ranked rows."""
    note = re.match(
        rf"\s*[^\n]*{report_year}\s*年年度报告[ \t]*\n\s*第\s*(\d+)\s*页\s*共\s*(\d+)\s*页\s*"
        r"([\u4e00-\u9fff]*联接基金\s+)?"
        r"(注[：:](?:前十名持有人为除本基金的联接基金之外的前十名持有人|"
        r"本表统计的上市基金前十名持有人均为场内持有人)。\s*"
        r"9\.3\s*期末基金管理人的从业人员持有本基金的情况)",
        pages[page_number],
    )
    if not note or int(note[1]) != page_number + 1 or int(note[2]) != len(pages):
        return ""
    if note[3] and not re.search(r"(?m)^[ \t]*11\s+", pages[page_number - 1]):
        return ""
    return "\n" + note[4]


def _parse_top_ten_holder_rows(page_text: str) -> tuple[SSEListedFundHolderRow, ...]:
    """Parse the top-ten table while rejecting ambiguous or incomplete rows."""

    header = re.search(r"(?m)^[ \t]*9\.2\s*期末上市基金前十名持有人", page_text)
    end = _NEXT_SECTION_RE.search(page_text)
    if header is None or end is None or end.start() <= header.end():
        raise ValueError("annual report holder-table section boundaries are missing")
    section = re.split(r"(?m)^[ \t]*注[：:]", page_text[header.end() : end.start()], maxsplit=1)[0]
    row_starts = tuple(_HOLDER_ROW_RE.finditer(section))
    if not row_starts:
        raise ValueError("annual report holder table has no ranked rows")

    columns = re.sub(r"\s+", "", section[: row_starts[0].start()])
    percent_in_rows = columns.endswith("占上市总份额比例")
    if not percent_in_rows and not columns.endswith("占上市总份额比例（%）"):
        raise ValueError("annual report holder percentage header is invalid")
    holders: list[SSEListedFundHolderRow] = []
    observed_ranks: list[int] = []
    for position, match in enumerate(row_starts):
        rank = int(match.group("rank"))
        if rank > 10:
            continue
        row_end = (
            row_starts[position + 1].start() if position + 1 < len(row_starts) else len(section)
        )
        row_text = section[match.end() : row_end].rstrip()
        if percent_in_rows:
            if not row_text.endswith("%"):
                raise ValueError(f"holder row {rank} is missing a percentage unit")
            row_text = row_text[:-1]
        numeric_values = tuple(_HOLDER_VALUE_RE.finditer(row_text))
        if (
            len(numeric_values) != 2
            or row_text[numeric_values[0].end() : numeric_values[1].start()].strip()
            or row_text[numeric_values[1].end() :].strip()
        ):
            raise ValueError(f"holder row {rank} must contain shares and percentage")
        holder_name = _join_wrapped_name(row_text[: numeric_values[0].start()])
        if not holder_name:
            raise ValueError(f"holder row {rank} is missing its name")
        share_count, percentage = (
            _parse_decimal(value.group(0), rank=rank) for value in numeric_values
        )
        holders.append(
            SSEListedFundHolderRow(
                rank=rank,
                holder_name=holder_name,
                share_count=share_count,
                listed_share_percentage=percentage,
            )
        )
        observed_ranks.append(rank)

    if observed_ranks != list(range(1, 11)):
        raise ValueError("annual report holder ranks are missing, duplicated, or unordered")
    return tuple(holders)


def _join_wrapped_name(value: str) -> str:
    """Join line-wrapped Chinese holder names without adding split spaces."""

    return "".join(line.strip() for line in value.splitlines() if line.strip())


def _parse_decimal(value: str, *, rank: int) -> Decimal:
    """Parse a finite report number while retaining its reported precision."""

    try:
        parsed = Decimal(value.replace(",", ""))
    except InvalidOperation as error:
        raise ValueError(f"holder row {rank} contains an invalid number") from error
    if not parsed.is_finite():
        raise ValueError(f"holder row {rank} contains a non-finite number")
    return parsed
