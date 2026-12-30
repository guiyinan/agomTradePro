from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from apps.data_center.infrastructure.sse_fund_holder_disclosure import (
    SSE_DATE_ONLY_NEXT_LOCAL_DAY_START_V1,
    SSEFundHolderDisclosure,
    SSEListedFundHolderRow,
    build_sse_fund_holder_membership_candidates,
    parse_sse_fund_annual_report,
)
from core.exceptions import DataFetchError


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("rank", True),
        ("rank", 1.5),
        ("rank", "1"),
        ("rank", 11),
        ("holder_name", None),
        ("holder_name", b"name"),
        ("holder_name", " "),
        ("share_count", 1),
        ("share_count", 0.5),
        ("share_count", Decimal("NaN")),
        ("share_count", Decimal("0")),
        ("listed_share_percentage", "10"),
        ("listed_share_percentage", 10.0),
        ("listed_share_percentage", Decimal("Infinity")),
        ("listed_share_percentage", Decimal("100.0001")),
    ],
)
def test_holder_row_rejects_invalid_values(field: str, invalid: object) -> None:
    row = {
        "rank": 1,
        "holder_name": "Holder",
        "share_count": Decimal("1.2345"),
        "listed_share_percentage": Decimal("0"),
    }
    row[field] = invalid
    with pytest.raises(ValueError, match="holder"):
        SSEListedFundHolderRow(**row)


@pytest.mark.parametrize("percentage", [Decimal("0"), Decimal("100")])
def test_holder_row_accepts_inclusive_percentage_bounds(percentage: Decimal) -> None:
    row = SSEListedFundHolderRow(10, "Holder", Decimal("0.0001"), percentage)
    assert row.listed_share_percentage == percentage
    assert row.share_count == Decimal("0.0001")


@pytest.mark.parametrize(
    ("code", "year", "field"),
    [
        (510300, 2024, "security_code"),
        ("510300", 2024.0, "report_year"),
        ("510300", "2024", "report_year"),
    ],
)
def test_invalid_report_identity_is_rejected_before_read(code, year, field: str) -> None:
    with pytest.raises(ValueError, match=field):
        parse_sse_fund_annual_report(b"", b"", security_code=code, report_year=year)


def _announcement_response(publication_date: str = "2025-03-31") -> bytes:
    payload = {
        "pageHelp": {
            "data": [
                {
                    "SSEDATE": publication_date,
                    "ORG_BULLETIN_TYPE_DESC": "年度报告",
                    "TITLE": "华泰柏瑞沪深300交易型开放式指数证券投资基金2024年年度报告",
                    "SECURITY_CODE": "510300",
                    "URL": f"/disclosure/fund/announcement/c/new/{publication_date}/510300_{publication_date.replace('-', '')}_07Z1.pdf",
                }
            ]
        }
    }
    return f"jsonpCallback({json.dumps(payload, ensure_ascii=False)});".encode()


def _pdf_texts() -> tuple[str, str]:
    cover = (
        "华泰柏瑞沪深300ETF2024 年年度报告\n"
        "2024 年 12 月 31 日\n"
        "送出日期：2025 年 3 月 31 日\n基金主代码 510300"
    )
    rows = [
        "1 中央汇金投资有限责\n任公司 35,654,598,859.00 39.89",
        "2 中央汇金资产管理有\n限责任公司 26,621,328,344.00 29.78",
    ]
    rows.extend(f"{rank} 报告持有人{rank} {rank * 1000:,}.00 1.00" for rank in range(3, 11))
    rows.append("11 华泰柏瑞沪深300ETF联接基金 555,222,765.00 0.62")
    table = (
        "9.2 期末上市基金前十名持有人\n"
        "序号 持有人名称 持有份额（份） 占上市总份额比例（%）\n"
        + "\n".join(rows)
        + "\n注：前十名持有人为除本基金的联接基金之外的前十名持有人。\n"
        "9.3 期末基金管理人的从业人员持有本基金的情况"
    )
    return cover, table


def _fake_reader(cover: str, table: str) -> SimpleNamespace:
    return SimpleNamespace(
        is_encrypted=False,
        pages=(
            SimpleNamespace(extract_text=lambda: cover),
            SimpleNamespace(extract_text=lambda: table),
        ),
    )


def test_parse_sse_report_binds_holder_amount_and_conservative_availability() -> None:
    cover, table = _pdf_texts()
    with patch(
        "apps.data_center.infrastructure.sse_fund_holder_disclosure.PdfReader",
        return_value=_fake_reader(cover, table),
    ):
        disclosure = parse_sse_fund_annual_report(
            _announcement_response(),
            b"local report bytes",
            security_code="510300",
            report_year=2024,
        )

    assert disclosure.report_period_end == date(2024, 12, 31)
    assert disclosure.publication_date == date(2025, 3, 31)
    assert disclosure.published_time_precision == "date"
    assert disclosure.available_at == datetime(2025, 4, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert disclosure.availability_rule == SSE_DATE_ONLY_NEXT_LOCAL_DAY_START_V1
    assert disclosure.table_scope == "top_ten"
    assert disclosure.table_is_complete is False
    assert [row.rank for row in disclosure.holders] == list(range(1, 11))
    assert disclosure.holders[0].holder_name == "中央汇金投资有限责任公司"
    assert disclosure.holders[0].share_count == Decimal("35654598859.00")
    assert disclosure.holders[0].listed_share_percentage == Decimal("39.89")
    assert disclosure.page_number == 2
    assert disclosure.report_sha256
    assert disclosure.announcement_sha256


def test_membership_candidates_keep_report_weight_and_pit_clocks() -> None:
    cover, table = _pdf_texts()
    with patch(
        "apps.data_center.infrastructure.sse_fund_holder_disclosure.PdfReader",
        return_value=_fake_reader(cover, table),
    ):
        disclosure = parse_sse_fund_annual_report(
            _announcement_response(),
            b"local report bytes",
            security_code="510300",
            report_year=2024,
        )

    candidates = build_sse_fund_holder_membership_candidates(
        disclosure,
        holder_name="中央汇金投资有限责任公司",
        group_code="cal04_huijin_etfs",
        group_revision=1,
        group_source="sse_annual_fund_report",
        revision_number=0,
    )

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.membership.asset_code == "510300"
    assert candidate.membership.effective_at == disclosure.available_at
    assert candidate.membership.available_at == disclosure.available_at
    assert candidate.report_period_end == date(2024, 12, 31)
    assert candidate.share_count == Decimal("35654598859.00")
    assert candidate.listed_share_percentage == Decimal("39.89")
    assert candidate.source_document_sha256 == disclosure.report_sha256


def test_decimal_in_holder_amount_does_not_end_section() -> None:
    cover, table = _pdf_texts()
    with patch(
        "apps.data_center.infrastructure.sse_fund_holder_disclosure.PdfReader",
        return_value=_fake_reader(cover, table.replace("39.89", "39.39")),
    ):
        result = parse_sse_fund_annual_report(
            _announcement_response(),
            b"local report bytes",
            security_code="510300",
            report_year=2024,
        )
    assert result.holders[0].listed_share_percentage == Decimal("39.39")


def test_announcement_date_must_match_report_send_date() -> None:
    cover, table = _pdf_texts()
    with patch(
        "apps.data_center.infrastructure.sse_fund_holder_disclosure.PdfReader",
        return_value=_fake_reader(cover, table),
    ):
        with pytest.raises(DataFetchError, match="publication date"):
            parse_sse_fund_annual_report(
                _announcement_response("2025-04-01"),
                b"local report bytes",
                security_code="510300",
                report_year=2024,
            )


def test_malformed_holder_row_is_rejected() -> None:
    cover, table = _pdf_texts()
    malformed = table.replace(
        "1 中央汇金投资有限责\n任公司 35,654,598,859.00 39.89",
        "1 中央汇金投资有限责任公司 35,654,598,859.00",
    )
    with patch(
        "apps.data_center.infrastructure.sse_fund_holder_disclosure.PdfReader",
        return_value=_fake_reader(cover, malformed),
    ):
        with pytest.raises(DataFetchError, match="holder row"):
            parse_sse_fund_annual_report(
                _announcement_response(),
                b"local report bytes",
                security_code="510300",
                report_year=2024,
            )


@pytest.mark.parametrize(
    ("old", "replacement"),
    [
        ("基金主代码 510300", "基金主代码 510500"),
        ("基金主代码 510300", ""),
        ("35,654,598,859.00", "-35,654,598,859.00"),
        ("39.89", "-39.89"),
        ("10 报告持有人10 10,000.00 1.00\n", ""),
    ],
)
def test_report_rejects_cross_fund_or_ambiguous_table(old: str, replacement: str) -> None:
    cover, table = _pdf_texts()
    assert old in cover or old in table
    cover = cover.replace(old, replacement)
    table = table.replace(old, replacement)
    with (
        patch(
            "apps.data_center.infrastructure.sse_fund_holder_disclosure.PdfReader",
            return_value=_fake_reader(cover, table),
        ),
        pytest.raises(DataFetchError) as failure,
    ):
        parse_sse_fund_annual_report(
            _announcement_response(),
            b"local report bytes",
            security_code="510300",
            report_year=2024,
        )
    assert failure.value.code == "SSE_FUND_HOLDER_DISCLOSURE_INVALID"


def _parse_layout(cover: str, table: str, next_page: str = "") -> SSEFundHolderDisclosure:
    reader = _fake_reader(cover, table)
    if next_page:
        reader.pages += (SimpleNamespace(extract_text=lambda: next_page),)
    with patch(
        "apps.data_center.infrastructure.sse_fund_holder_disclosure.PdfReader",
        return_value=reader,
    ):
        return parse_sse_fund_annual_report(
            _announcement_response(),
            b"local layout bytes",
            security_code="510300",
            report_year=2024,
        )


def test_separate_note_page_keeps_holder_table_page_number() -> None:
    cover, table = _pdf_texts()
    body, note = table.split("注：")
    following = "华泰柏瑞沪深300ETF2024年年度报告\n第 3 页 共 3 页\n注：" + note
    disclosure = _parse_layout(cover, body, following)
    assert disclosure.page_number == 2
    assert len(disclosure.holders) == 10
    wrapped = following.replace("注：", "券投资基金联接基金\n注：").replace(
        "前十名持有人为除本基金的联接基金之外的前十名持有人。",
        "本表统计的上市基金前十名持有人均为场内持有人。",
    )
    assert len(_parse_layout(cover, body, wrapped).holders) == 10
    for wrong in ("第 4 页", "第 2 页"):
        with pytest.raises(DataFetchError):
            _parse_layout(cover, body, wrapped.replace("第 3 页", wrong))
    with pytest.raises(DataFetchError):
        _parse_layout(cover, body, wrapped.replace("2024年", "2023年"))
    with pytest.raises(DataFetchError):
        _parse_layout(cover, body.replace("10 报告持有人10 10,000.00 1.00\n", ""), following)
    with pytest.raises(DataFetchError):
        _parse_layout(cover, body, following.replace("注：", "12 其他 123.00 0.01\n注："))
    with pytest.raises(DataFetchError):
        _parse_layout(cover, body, following.replace("9.3", "9.4"))


def test_row_percentages_and_chinese_send_date_require_unambiguous_units() -> None:
    cover, table = _pdf_texts()
    cover = cover.replace("2025 年 3 月 31 日", "二〇二五年三月三十一日")
    table = table.replace("占上市总份额比例（%）", "占上市总份额\n比例")
    table = (
        table.replace("39.89", "39.89%").replace("29.78", "29.78%").replace(" 1.00\n", " 1.00%\n")
    )
    disclosure = _parse_layout(cover, table)
    assert disclosure.publication_date == date(2025, 3, 31)
    assert disclosure.holders[0].listed_share_percentage == Decimal("39.89")
    for invalid in ("39.89", "39.89%%", "39.89‰", "-39.89%"):
        with pytest.raises(DataFetchError):
            _parse_layout(cover, table.replace("39.89%", invalid))
    for day in ("三十日", "三十二日", "三十十日"):
        with pytest.raises(DataFetchError):
            _parse_layout(cover.replace("三十一日", day), table)
