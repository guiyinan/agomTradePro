"""Reconcile held SZSE research files without changing any ingestion or release verdict."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import pypdf
from django.conf import settings

from apps.data_center.domain.security_disclosure_event import SecurityDisclosureListingEntry
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from scripts import review_financial_issuer_documents as primary
from scripts.screen_financial_expansion import _INDEX, _obj, _seq, _text, _write, screen
from shared.release_rehearsal_file_io import read_regular_file


def _require(ok: object, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read(root: Path, pins: dict[str, object], path: str) -> bytes:
    expected = primary._pin(pins.get(path))
    raw = read_regular_file(root, path, 16 * 1024 * 1024)
    _require(_hash(raw) == expected, "Changed evidence " + path)
    return raw


def _json(raw: bytes) -> dict[str, object]:
    return _obj(json.loads(raw.decode("utf8"), object_pairs_hook=primary._unique))


def _pages(
    first: list[dict[str, object]], second: list[dict[str, object]]
) -> list[dict[str, object]]:
    _require(first and len(first) == len(second), "Missing pass")
    count = first[0]["announceCount"]
    if type(count) is not int or not 1 <= count <= 100 or len(first) != (count + 49) // 50:
        raise ValueError("Incomplete two-pass window")
    result: list[dict[str, object]] = []
    for i, (a, b) in enumerate(zip(first, second, strict=True)):
        for page in (a, b):
            _require(
                type(page["announceCount"]) is int
                and page["announceCount"] == count
                and len(_seq(page["data"])) == min(50, count - 50 * i),
                "Truncated page",
            )
        _require(
            json.dumps(a["data"], sort_keys=True) == json.dumps(b["data"], sort_keys=True),
            "Listing drift",
        )
        result.extend(_obj(r) for r in _seq(a["data"]))
    for k in ("id", "annId", "attachPath"):
        _require(
            len({str(r[k]).lower() for r in result}) == count, "Duplicate announcement identity"
        )
    return result


def _clean(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _select(
    rows: list[dict[str, object]], asset: str, start: date, end: date
) -> tuple[SecurityDisclosureListingEntry, str, tuple[str, ...]]:
    from apps.data_center.infrastructure.official_szse_announcement_listing import _entry_from_json

    reasons = set()
    candidates = []
    translations = []
    seen = set()
    year = start.year
    for row in rows:
        _require(row["secCode"] == [asset[:6]], "Foreign security")
        title = _clean(_text(row["title"]))
        path = _text(row["attachPath"])
        if path.endswith(".pdf"):
            _require(
                not primary._SUBJECT.search(title)
                and not primary._Q3.search(title)
                and not primary._CHANGE.search(title)
                and re.fullmatch(
                    r"/(?:download/)?disc/disk[0-9]+/finalpage/\d{4}-\d{2}-\d{2}/[0-9a-f-]{36}\.pdf",
                    path,
                ),
                "Unsupported financial attachment",
            )
            doc = path.rsplit("/", 1)[-1][:-4]
            _require(
                str(UUID(doc)) == doc and row["attachFormat"] == "PDF", "Invalid ancillary identity"
            )
            _require(str(UUID(_text(row["id"]))) == row["id"], "Invalid ancillary listing")
            announcement = row["annId"]
            published = _text(row["publishTime"])
            day = date.fromisoformat(published[:10])
            _require(
                start <= day <= end
                and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", published)
                and type(announcement) is int
                and announcement > 0,
                "Invalid ancillary metadata",
            )
            _require(doc not in seen, "Duplicate document")
            seen.add(doc)
            reasons.add("ancillary_lowercase_suffix")
            continue
        entry = _entry_from_json(row, security_code=asset[:6], start_on=start, end_on=end)
        _require(entry.source_document_id not in seen, "Duplicate document")
        seen.add(entry.source_document_id)
        if not (
            primary._Q3.search(title)
            or primary._CHANGE.search(title)
            and primary._SUBJECT.search(title)
        ):
            continue
        names = _seq(row["secName"])
        _require(len(names) == 1, "Ambiguous issuer name")
        name = _clean(_text(names[0]))
        _require(
            title.startswith(name + "：") or title.startswith(name + ":"), "Issuer name differs"
        )
        subject = title[len(name) + 1 :]
        if subject == "关于变更财务负责人的公告":
            reasons.add("officer_notice")
        elif re.fullmatch(
            rf"关于(?:举办{year}年第三季度报告|参加{year}年上海辖区上市公司三季报集体)业绩说明会的公告",
            subject,
        ):
            reasons.add("briefing_notice")
        elif subject == f"{year}年第三季度报告（英文版）":
            translations.append((name, entry.published_on))
            reasons.add("english_edition")
        elif re.fullmatch(rf"{year}年第?三季度报告(?:（全文）)?", subject):
            candidates.append((entry, name))
        else:
            raise ValueError("Unresolved amendment or competing filing")
    _require(len(candidates) == 1, "Expected one Chinese original")
    selected, name = candidates[0]
    _require(
        not translations or translations == [(name, selected.published_on)], "Unmatched translation"
    )
    return selected, name, tuple(sorted(reasons))


def _header(
    cover: str, second: str, code: str, name: str, year: int, bonds: tuple[str, ...]
) -> str:
    lines = [_clean(x) for x in cover.splitlines() if x.strip()]
    title = f"{year}年第三季度报告"
    _require(title in lines[:14], "Missing standalone report title")
    text = "".join(lines)
    _require(
        set(re.findall(r"(\d{4})年第?三季度报告", text)) == {str(year)}
        and not re.search(r"修订|更正|修正|补充版|更新版|报告摘要|英文版", text),
        "Version conflict",
    )
    pattern = r"(?:证券|股票)代码[:：](\d{6})(?!\d)"
    codes = re.findall(pattern, text)
    marker = rf"(?:证券|股票)代码[:：]{code}(?:证券|股票)简称[:：]{re.escape(name)}公告编号[:：]"
    if not codes:
        issuer = next(
            (line.removesuffix(title) for line in lines if line.endswith("股份有限公司" + title)),
            "",
        )
        body = _clean(second)
        _require(
            issuer
            and issuer in lines
            and body.startswith(issuer + title)
            and not re.search(r"(?:证券|股票)代码", text)
            and re.findall(pattern, body) == [code]
            and re.search(marker, body),
            "Unverified continuation title page",
        )
        _require(
            not re.search(r"修订|更正|修正|补充版|更新版|报告摘要", body[:250]),
            "Conflicting second page",
        )
        return "cover_and_second_page"
    _require(re.search(marker, text) and codes[0] == code, "Stock name/code mismatch")
    if codes == [code]:
        return "first_page"
    _require(
        len(bonds) == 2 and len(codes) == len(set(codes)) == 3, "Missing independent bond evidence"
    )
    notice, table = map(_clean, bonds)
    issuer = next(
        (line.removesuffix(title) for line in lines if line.endswith("股份有限公司" + title)), ""
    )
    _require(
        issuer
        and issuer in notice
        and issuer in table
        and "公司债券" in notice
        and "摘牌公告" in notice
        and "公司债券募集说明书" in table
        and "债券简称" in table
        and re.search(marker, notice),
        "Unmatched bond issuer",
    )
    _require(re.findall(pattern, notice) == codes, "Bond codes differ")
    for bond in codes[1:]:
        found = re.search(
            rf"^证券代码[:：]{bond}证券简称[:：](\d{{2}}[\u4e00-\u9fff]+[A-Z0-9]+)$",
            "\n".join(lines),
            flags=re.MULTILINE,
        )
        _require(
            found and found.group() in notice and found[1] + "深交所公募" in table,
            "Uncorroborated extra code",
        )
    return "issuer_bond_crosscheck"


def _pdf(body: bytes) -> pypdf.PdfReader:
    _require(body.startswith(b"%PDF-") and b"%%EOF" in body[-1024:], "Incomplete PDF")
    return pypdf.PdfReader(BytesIO(body), strict=True)


def _bonds(
    root: Path,
    pins: dict[str, object],
    aux: list[object],
    rows: list[dict[str, object]],
    asset: str,
    start: date,
    end: date,
) -> tuple[str, ...]:
    from apps.data_center.infrastructure.official_szse_announcement_listing import _entry_from_json

    texts = []
    _require(len(aux) == len(set(aux)) == 2, "Expected two source documents")
    for n, page in zip(aux, (0, 179), strict=True):
        _require(type(n) is int, "Invalid bulletin ID")
        (row,) = [r for r in rows if r["annId"] == n]
        entry = _entry_from_json(row, security_code=asset[:6], start_on=start, end_on=end)
        base = "followup/multicode/"
        req = _json(_read(root, pins, base + f"{n}.intent.json"))
        res = _json(_read(root, pins, base + f"{n}.receipt.json"))
        _require(
            req["asset"] == asset
            and req["url"] == entry.source_url == res["source_url"]
            and req["document"] == res["document_id"] == entry.source_document_id
            and res["source_listing_id"] == entry.listing_id,
            "Bond evidence mismatch",
        )
        pin = primary._pin(res["pdf_sha256"])
        body = _read(root, pins, base + pin + ".pdf")
        _require(_hash(body) == pin, "Bond PDF digest")
        texts.append(_pdf(body).pages[page].extract_text())
    return tuple(texts)


def _resolve(
    root: Path,
    pins: dict[str, object],
    aux: list[object],
    row: dict[str, object],
    start: date,
    end: date,
    notice: str,
) -> dict[str, object]:
    from apps.data_center.infrastructure.official_szse_announcement_listing import (
        _LISTING_URL,
        _PAGE_URL,
    )

    code = _text(row["asset"])
    folder = f"issuers/{code}/"
    stop = _read(root, pins, folder + "stopped.json")
    _require(
        _hash(stop) == row["failure_sha256"] and _json(stop)["asset"] == code,
        "Original hold identity",
    )
    links = [_obj(v) for v in _seq(row["links"])]
    _require(len(links) in (2, 4) and row["requests"] == len(links), "Invalid prior capture")
    split = len(links) == 2
    pages = []
    hashes: list[str] = []
    url = ""
    body = b""
    completed = None
    for i in range(1, 7 if split else 5):
        seq = (_seq_index(row) - 1) * 4 + i
        if i <= len(links):
            link = links[i - 1]
            req_body = _read(root, pins, f"intents/{seq:03}.json")
            receipt = _read(root, pins, folder + f"http-{i}.complete.json")
            _require(
                _hash(req_body) == link["intent_sha256"]
                and _hash(receipt) == link["receipt_sha256"],
                "Prior ledger changed",
            )
            res = _json(receipt)
            req = _json(req_body)
            _require(
                req["sequence"] == res["sequence"] == seq
                and req["slot"] == i
                and res["asset"] == code
                and res["body_sha256"] == link["body_sha256"],
                "Request order",
            )
            expected = res["body_sha256"]
            completed = primary._clock(res["completed"])
            path = folder + f"http-{i}.body"
        else:
            base = f"followup/pagination/{i-2}"
            req_body = _read(root, pins, base + ".intent.json")
            req = _json(req_body)
            res = _json(_read(root, pins, base + ".receipt.json"))
            _require(
                req["slot"] == i - 2 and req["prior_page_sha256"] == hashes[0],
                "Unbound continuation",
            )
            expected = res["sha256"]
            completed = primary._clock(res["completed_at"])
            path = base + ".body"
        _require(
            res["intent_sha256"] == _hash(req_body)
            and res["status"] == 200
            and req["asset"] == code
            and primary._clock(req["at"]) <= completed
            and completed.astimezone(ZoneInfo("Asia/Shanghai")).date() == end,
            "Capture mismatch",
        )
        if i == 1:
            _require(req["method"] == "GET" and req["url"] == _PAGE_URL, "Landing URL")
            continue
        raw = _read(root, pins, path)
        _require(_hash(raw) == expected and len(raw) == res["size"], "Body mismatch")
        if i == (6 if split else 4):
            _require(req["method"] == "GET" and req["query"] is None, "PDF method")
            url = _text(req["url"])
            body = raw
            continue
        page_no = (i - 2) % 2 + 1 if split else 1
        query = {
            "pageSize": 50,
            "pageNum": page_no,
            "stock": [code[:6]],
            "channelCode": ["listedNotice_disc"],
            "seDate": [start.isoformat(), end.isoformat()],
        }
        _require(
            req["method"] == "POST"
            and req["url"] == _LISTING_URL
            and req["query"] == query
            and len(raw) <= 2 * 1024 * 1024,
            "Wrong listing window",
        )
        pages.append(_json(raw))
        hashes.append(_hash(raw))
    half = len(pages) // 2
    rows = _pages(pages[:half], pages[half:])
    entry, name, reasons = _select(rows, code, start, end)
    _require(entry.source_url == url, "PDF differs from original announcement")
    if not split:
        _require(
            row["pdf_sha256"] == _hash(body)
            and row["document_id"] == entry.source_document_id
            and row["announcement_id"] == entry.announcement_id,
            "Original link changed",
        )
    doc = _pdf(body)
    _require(2 <= len(doc.pages) <= 100, "Unexpected page count")
    cover = doc.pages[0].extract_text()
    bonds: tuple[str, ...] = ()
    if len(re.findall(r"(?:证券|股票)代码[:：]\d{6}", _clean(cover))) > 1:
        bonds = _bonds(root, pins, aux, rows, code, start, end)
    method = _header(cover, doc.pages[1].extract_text(), code[:6], name, start.year, bonds)
    _require(
        row.get("historical_notice_date") == notice
        or split
        and "historical_notice_date" not in row,
        "Changed historical notice",
    )
    return {
        "asset_code": code,
        "identity_basis": method,
        "ancillary_evidence": list(reasons),
        "announcement_count": len(rows),
        "pages_per_pass": half,
        "listing_sha256": hashes,
        "source_url": url,
        "document_id": entry.source_document_id,
        "pdf_sha256": _hash(body),
        "source_notice": entry.published_on.isoformat(),
        "screen_notice": notice,
        "notice_matches": entry.published_on.isoformat() == notice,
        "source_instant_verified": False,
    }


def _seq_index(row: dict[str, object]) -> int:
    ordinal = row["ordinal"]
    if type(ordinal) is not int or not 1 <= ordinal <= 100:
        raise ValueError("Invalid ordinal")
    return ordinal


def reconcile(root: Path, evidence: Path, pin: str) -> dict[str, object]:
    """Recheck the exact held membership. Date disagreements remain blocked."""
    scope = screen(evidence)
    base = read_first_batch_json(_INDEX.parent, _INDEX.name)
    prior = _obj(base["current_hundred_szse_review"])
    digests = _obj(_obj(prior["evidence"])["sha256"])
    receipt = read_first_batch_json(
        root, "summary/receipts.json", primary._pin(digests["receipts.json"])
    )
    original = read_first_batch_json(
        root, "summary/review.json", primary._pin(digests["review.json"])
    )
    settings_doc = read_first_batch_json(root, "followup/pins.json", primary._pin(pin))
    _require(settings_doc["schema"] == "data02.issuer-followup-files.v1", "Unrecognized inventory")
    pins = _obj(settings_doc["files"])
    codes = _seq(scope["asset_codes"])
    all_rows = [_obj(r) for r in _seq(receipt["rows"])]
    _require(
        scope["membership_sha256"] == prior["membership_sha256"] == original["membership_sha256"]
        and [r["asset"] for r in all_rows] == codes,
        "Different issuer screen",
    )
    held = [r for r in all_rows if r["state"] == "held"]
    _require(
        [r["asset"] for r in held] == original["missing"]
        and len(held) == len(codes) - len(_seq(original["documents"])),
        "Held membership changed",
    )
    start = date.fromisoformat(_text(scope["period_end"])) + timedelta(days=1)
    end = date.fromisoformat(_text(prior["as_of_shanghai"]))
    result = [
        _resolve(
            root, pins, _seq(settings_doc["auxiliary"]), r, start, end, _text(scope["notice_date"])
        )
        for r in held
    ]
    for field in ("document_id", "pdf_sha256"):
        ids = [item[field] for item in result] + [
            _obj(d)[field] for d in _seq(original["documents"])
        ]
        _require(len(set(ids)) == len(codes), "Duplicate original")
    return {
        "schema": "data02.supplemental-issuer-review.v1",
        "inventory_sha256": pin,
        "membership_sha256": scope["membership_sha256"],
        "original_receipts_sha256": digests["receipts.json"],
        "prior_accepted": prior["accepted_document_identities"],
        "reconciled": result,
        "date_conflicts": [r["asset_code"] for r in result if not r["notice_matches"]],
        "production_writes": 0,
        "provider_requests": 0,
        "publication_authorized": False,
        "must_not_use_for_decision": True,
    }


def main() -> int:
    """Write an append-only supplemental report from retained public files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not settings.configured:
        settings.configure(USE_TZ=True)
    report = reconcile(args.root, args.evidence_root, args.index_sha256)
    _write(args.output, report)
    print("Reconciled", len(_seq(report["reconciled"])), "date conflicts", report["date_conflicts"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
