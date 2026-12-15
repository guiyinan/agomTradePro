"""Replay retained SZSE Q3 issuer originals for the offline financial expansion screen."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

import pypdf

from apps.data_center.application.financial_scope_capacity_receipt import canonical_sha256
from apps.data_center.domain.security_disclosure_event import (
    SecurityDisclosureExchange,
    SecurityDisclosureListingCoverageProof,
    SecurityDisclosureListingEntry,
    SecurityDisclosureSource,
)
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from scripts.screen_financial_expansion import _codes, _obj, _seq, _text, _write, screen
from shared.release_rehearsal_file_io import read_regular_file

_CHANGE = re.compile(
    r"更正|补充|修[订正改]|调整后|更新|勘误|撤销|撤回|取消|重新披露|重述|变更|作废"
)
_SUBJECT = re.compile(r"三季|3季|季度报告|季报|定期报告|会计差错|财务|业绩|报表|会计信息")
_Q3 = re.compile(r"(?:三|3)季(?:度)?(?:报告|报)")


def _pin(value: object) -> str:
    text = _text(value)
    if not re.fullmatch("[0-9a-f]{64}", text):
        raise ValueError("Invalid SHA-256 pin")
    return text


def _clock(value: object) -> datetime:
    stamp = datetime.fromisoformat(_text(value))
    if stamp.utcoffset() is None:
        raise ValueError("Missing capture timezone")
    return stamp


def _page(
    root: Path, hashes: object, asset: str, start: date, end: date
) -> tuple[str, tuple[SecurityDisclosureListingEntry, ...]]:
    from apps.data_center.infrastructure.official_szse_announcement_listing import (
        _MAX_PAGE_BYTES,
        _entry_from_json,
    )

    if not isinstance(hashes, list) or len(hashes) != 1:
        raise ValueError("Pagination requires separate review")
    digest = _pin(hashes[0])
    raw = read_regular_file(root, f"listing-pages/{digest}.json", _MAX_PAGE_BYTES)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Listing digest mismatch")
    page = _obj(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique))
    count = page["announceCount"]
    rows = page["data"]
    if (
        type(count) is not int
        or not 1 <= count <= 50
        or not isinstance(rows, list)
        or len(rows) != count
    ):
        raise ValueError("Expected one complete listing page")
    return digest, tuple(
        _entry_from_json(r, security_code=asset[:6], start_on=start, end_on=end) for r in rows
    )


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate announcement key")
    return result


def _original(
    entries: tuple[SecurityDisclosureListingEntry, ...], year: int, notice: date
) -> SecurityDisclosureListingEntry:
    originals = []
    for entry in entries:
        title = re.sub(r"\s+", "", entry.title)
        if _CHANGE.search(title) and _SUBJECT.search(title):
            raise ValueError("Possible financial amendment requires review")
        if _Q3.search(title):
            if not re.fullmatch(
                rf"(?:[^:：]+[:：])?{year}年第?三季度报告(?:[（(]全文[）)])?", title
            ):
                raise ValueError("Unexpected quarterly report requires review")
            originals.append(entry)
    if len(originals) != 1 or originals[0].published_on != notice:
        raise ValueError("Missing, ambiguous or redated filing requires review")
    return originals[0]


def _verify_pdf(
    root: Path,
    row: dict[str, object],
    asset: str,
    entry: SecurityDisclosureListingEntry,
    year: int,
    seen: datetime,
) -> str:
    from apps.data_center.infrastructure.official_szse_pdf_capture import (
        _MAX_BODY_BYTES,
        CapturedOfficialSzsePdf,
        verify_szse_pdf_security_code,
    )

    pin = _pin(row["pdf_sha256"])
    path = f"pdf/{pin}.pdf"
    if _text(row["pdf_path"]).replace("\\", "/") != path:
        raise ValueError("Unexpected PDF location")
    body = read_regular_file(root, path, _MAX_BODY_BYTES)
    if (
        type(row["pdf_bytes"]) is not int
        or len(body) != row["pdf_bytes"]
        or not body.startswith(b"%PDF-")
        or b"%%EOF" not in body[-1024:]
    ):
        raise ValueError("Incomplete issuer PDF")
    pdf = CapturedOfficialSzsePdf(
        source_url=entry.source_url,
        source_document_id=entry.source_document_id,
        first_seen_at=seen,
        body_sha256=pin,
        body=body,
    )
    verify_szse_pdf_security_code(pdf, asset[:6])
    text = pypdf.PdfReader(BytesIO(body), strict=True).pages[0].extract_text()
    lines = [re.sub(r"\s+", "", line) for line in text.splitlines() if line.strip()]
    header = "".join(lines)
    if (
        not any(re.fullmatch(rf"{year}年第?三季度报告", line) for line in lines[:14])
        or set(re.findall(r"(\d{4})年第?三季度报告", header)) != {str(year)}
        or re.search(
            r"报告[（(]?(?:修订|更正|修正|补充|更新|摘要)|修订稿|修订版|更正后|更正版|补充版|更新版",
            header,
        )
    ):
        raise ValueError("Quarterly report header requires review")
    return pin


def _filing(
    root: Path, asset: str, pin: str, period: date, notice: date, start: date, end: date
) -> dict[str, object]:
    row = read_first_batch_json(root, f"{asset}.source.json", pin)
    if (
        row["asset"] != asset
        or row["period"] != period.isoformat()
        or row["status"] != "public_original_retained_identity_checked"
    ):
        raise ValueError("Unmatched issuer source")
    observed = _clock(row["issuer_index_read_at"])
    seen = _clock(row["pdf_first_seen_at"])
    if observed > seen or observed.astimezone(ZoneInfo("Asia/Shanghai")).date() < end:
        raise ValueError("Listing and PDF clocks do not cover this window")
    first, previous = _page(root, row["first_page_hashes"], asset, start, end)
    second, entries = _page(root, row["page_hashes"], asset, start, end)
    if (
        previous != entries
        or type(row["total_announcements"]) is not int
        or row["total_announcements"] != len(entries)
    ):
        raise ValueError("Unstable or incomplete listing")
    proof = SecurityDisclosureListingCoverageProof(
        source=SecurityDisclosureSource.SZSE_OFFICIAL,
        exchange=SecurityDisclosureExchange.SZSE,
        asset_code=asset,
        start_on=start,
        end_on=end,
        first_observed_at=observed,
        verified_at=observed,
        announcement_count=len(entries),
        entries=entries,
        first_pass_page_body_sha256=(first,),
        second_pass_page_body_sha256=(second,),
    )
    if (
        proof.source_manifest_sha256 != row["listing_manifest_sha256"]
        or proof.coverage_manifest_sha256 != row["coverage_manifest_sha256"]
    ):
        raise ValueError("Listing proof mismatch")
    entry = _original(entries, period.year, notice)
    match = {
        "title": entry.title,
        "published_on": notice.isoformat(),
        "listing_timestamp": entry.raw_publish_time,
        "listing_id": entry.listing_id,
        "document_id": entry.source_document_id,
        "url": entry.source_url,
    }
    if row["matches"] != [match]:
        raise ValueError("Filing identity differs from the retained listing")
    pdf = _verify_pdf(root, row, asset, entry, period.year, seen)
    return {
        "asset_code": asset,
        "source_sha256": pin,
        "document_id": entry.source_document_id,
        "pdf_sha256": pdf,
        "coverage_manifest_sha256": proof.coverage_manifest_sha256,
        "listing_observed_at": observed.isoformat(),
        "pdf_first_seen_at": seen.isoformat(),
    }


def review_documents(
    root: Path, index_sha256: str, scope: dict[str, object], *, as_of: date
) -> dict[str, object]:
    """Verify indexed originals and expose gaps without inferring times or release authority."""
    index = read_first_batch_json(root, "issuer-index.json", _pin(index_sha256))
    codes = _codes(scope["asset_codes"])
    sources = _obj(index["source_sha256"])
    if (
        set(index) != {"membership_sha256", "source_sha256", "start_on", "end_on"}
        or index["membership_sha256"] != scope["membership_sha256"]
        or canonical_sha256(codes) != scope["membership_sha256"]
        or any(not re.fullmatch(r"[0-9]{6}\.SZ", code) for code in codes)
        or not sources
        or not set(sources).issubset(codes)
    ):
        raise ValueError("Issuer index differs from the offline screen")
    period = date.fromisoformat(_text(scope["period_end"]))
    notice = date.fromisoformat(_text(scope["notice_date"]))
    start = date.fromisoformat(_text(index["start_on"]))
    end = date.fromisoformat(_text(index["end_on"]))
    if (
        (period.month, period.day) != (9, 30)
        or start != period + timedelta(days=1)
        or not start <= notice <= end
        or end != as_of
    ):
        raise ValueError("Invalid quarterly filing window")
    documents = [
        _filing(root, c, _pin(sources[c]), period, notice, start, end)
        for c in codes
        if c in sources
    ]
    if any(
        _clock(item["listing_observed_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date() != as_of
        for item in documents
    ):
        raise ValueError("Observation day differs from the requested review window")
    for field in ("document_id", "pdf_sha256"):
        if len({item[field] for item in documents}) != len(documents):
            raise ValueError("Filing reused across issuers")
    return {
        "schema": "data02.issuer-document-review.v1",
        "purpose": "offline_identity_review_only",
        "index_sha256": index_sha256,
        "membership_sha256": scope["membership_sha256"],
        "period_end": period.isoformat(),
        "notice_date": notice.isoformat(),
        "start_on": start.isoformat(),
        "end_on": end.isoformat(),
        "documents": documents,
        "missing": [c for c in codes if c not in sources],
        "source_instant_verified": False,
        "publication_authorized": False,
        "must_not_use_for_decision": True,
        "production_writes": 0,
        "external_requests": 0,
    }


def main() -> int:
    """Write a new local review, leaving the source files and prior reports untouched."""
    from django.conf import settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--issuer-root", type=Path, required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not settings.configured:
        settings.configure(USE_TZ=True)
    report = review_documents(
        args.issuer_root, args.index_sha256, screen(args.evidence_root), as_of=args.as_of
    )
    _write(args.output, report)
    print(
        "Issuer originals checked",
        len(_seq(report["documents"])),
        "missing",
        len(_seq(report["missing"])),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
