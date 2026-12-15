"""Exception evidence is independent of the primary filing and publication gates."""

from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest

from scripts import reconcile_financial_issuer_holds as check


def row(title: str = "示例：2026年三季度报告", number: int = 1) -> dict[str, object]:
    return {
        "id": str(uuid4()),
        "annId": number,
        "title": title,
        "publishTime": "2026-10-28 00:00:00",
        "attachPath": f"/disc/disk03/finalpage/2026-10-28/{uuid4()}.PDF",
        "attachFormat": "PDF",
        "secCode": ["000001"],
        "secName": ["示例"],
    }


def select(rows: list[dict[str, object]]) -> tuple[str, ...]:
    return check._select(rows, "000001.SZ", date(2026, 10, 1), date(2026, 12, 15))[2]


@pytest.mark.parametrize(
    "extra",
    [
        "关于举办2026年第三季度报告业绩说明会的公告",
        "关于参加2026年上海辖区上市公司三季报集体业绩说明会的公告",
        "关于变更财务负责人的公告",
        "2026年第三季度报告（英文版）",
    ],
)
def test_companion_is_never_selected(extra: str) -> None:
    original = row()
    other = row("示例：" + extra, 2)
    picked, name, reasons = check._select(
        [other, original], "000001.SZ", date(2026, 10, 1), date(2026, 12, 15)
    )
    assert picked.announcement_id == 1 and name == "示例" and len(reasons) == 1
    with pytest.raises(ValueError):
        select([other])


@pytest.mark.parametrize(
    "bad",
    [
        "2026年第三季度报告（英文版）（修订）",
        "关于变更财务负责人的公告及第三季度报告更正",
        "关于举办2026年第三季度报告业绩说明会的补充公告",
        "2026年第三季度报告",
        "前期会计差错更正",
        "关于撤回三季报的公告",
        "2026年三季度报告摘要",
        "2026年三季度报告的补充说明",
    ],
)
def test_conflicts_stay_blocked(bad: str) -> None:
    with pytest.raises(ValueError):
        select([row(), row("示例：" + bad, 2)])


def test_path_case_is_preserved_only_for_unrelated_entries() -> None:
    other = row("示例：董事会决议公告", 2)
    other["attachPath"] = str(other["attachPath"]).lower()
    before = other.copy()
    assert select([row(), other]) == ("ancillary_lowercase_suffix",)
    assert other == before
    with pytest.raises(ValueError):
        select([other | {"title": "示例：2026年三季度报告"}])
    with pytest.raises(ValueError):
        select([row(), other | {"attachPath": "https://example.org/x.pdf"}])
    with pytest.raises(ValueError):
        select([row(), other | {"secCode": ["000002"]}])


def test_issuer_code_on_second_page_requires_matching_cover_and_name() -> None:
    cover = "示例股份有限公司2026年第三季度报告\n示例股份有限公司\n2026年第三季度报告"
    page = "示例股份有限公司2026年第三季度报告\n证券代码：000001 证券简称：示例 公告编号：2026-16"
    assert check._header(cover, page, "000001", "示例", 2026, ()) == "cover_and_second_page"
    for invalid in [
        page.replace("000001", "000011"),
        page.replace("示例股份", "其他股份"),
        page.replace("简称：示例", "简称：其他"),
        page + "\n证券代码：000002",
        page.replace("2026年", "2025年"),
    ]:
        with pytest.raises(ValueError):
            check._header(cover, invalid, "000001", "示例", 2026, ())
    with pytest.raises(ValueError):
        check._header(cover + "\n证券代码：000002", page, "000001", "示例", 2026, ())


def test_multiple_codes_require_both_separate_bond_proofs() -> None:
    head = "示例股份有限公司2026年第三季度报告\n证券代码：000001 证券简称：示例 公告编号：2026-16\n证券代码：123456 证券简称：23示例01\n证券代码：524824 证券简称：26示例K1\n2026年第三季度报告"
    notice = head.replace("2026年第三季度报告", "公司债券本息兑付及摘牌公告")
    table = "示例股份有限公司公司债券募集说明书 债券简称23示例01深交所公募26示例K1深交所公募"
    assert (
        check._header(head, "", "000001", "示例", 2026, (notice, table)) == "issuer_bond_crosscheck"
    )
    for invalid in [
        (),
        (notice,),
        (notice, notice),
        (notice, table.replace("23示例01", "其他")),
        (notice.replace("123456", "231231"), table),
        (notice, table.replace("示例股份", "甲股份")),
    ]:
        with pytest.raises(ValueError):
            check._header(head, "", "000001", "示例", 2026, invalid)


def test_changed_or_truncated_pages_fail() -> None:
    rows = [row(number=i + 1) for i in range(51)]
    pages = [{"announceCount": 51, "data": rows[:50]}, {"announceCount": 51, "data": rows[50:]}]
    assert check._pages(pages, pages) == rows
    for invalid in [
        pages[:1],
        pages[::-1],
        pages + [pages[1]],
        [pages[0], {"announceCount": 51, "data": [row()]}],
        [pages[0], {"announceCount": 50, "data": []}],
    ]:
        with pytest.raises(ValueError):
            check._pages(pages, invalid)
    dup = [pages[0], {"announceCount": 51, "data": [rows[0]]}]
    with pytest.raises(ValueError):
        check._pages(dup, dup)


def test_pinned_manifest_cannot_escape_or_replace_content(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        check._read(tmp_path, {"body": "a" * 64}, "../body")
    (tmp_path / "body").write_bytes(b"different")
    with pytest.raises(ValueError):
        check._read(tmp_path, {"body": "a" * 64}, "body")
