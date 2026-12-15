"""Local filing replay cannot authorize an expanded financial publication."""

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pypdf
import pytest

from apps.data_center.domain.security_disclosure_event import (
    SecurityDisclosureExchange,
    SecurityDisclosureListingCoverageProof,
    SecurityDisclosureSource,
)
from apps.data_center.infrastructure.official_szse_announcement_listing import _entry_from_json
from apps.data_center.infrastructure.official_szse_pdf_capture import OfficialDisclosureCaptureError
from scripts import review_financial_issuer_documents as review
from tests.unit.data_center.test_official_szse_announcement_listing import _official_rows

CODE = "002727.SZ"
START = date(2026, 10, 1)
END = date(2026, 12, 15)
NOW = datetime(2026, 12, 15, 1, tzinfo=UTC)
HEADER = "证券代码：002727\n2026年第三季度报告"
SCOPE = {
    "asset_codes": [CODE, "002728.SZ"],
    "membership_sha256": review.canonical_sha256([CODE, "002728.SZ"]),
    "notice_date": "2026-10-28",
    "period_end": "2026-09-30",
}


def _save(path: Path, value: object) -> str:
    body = json.dumps(value, ensure_ascii=False).encode()
    with path.open("xb") as file:
        file.write(body)
    return hashlib.sha256(body).hexdigest()


def _fixture(root: Path, *, extra: str = "", fault: str = "") -> str:
    start = date(2026, 10, 27) if fault == "late_start" else START
    end = date(2026, 10, 28) if fault == "truncated" else END
    first, other = _official_rows()
    first.update(title="一心堂：2026年三季度报告", publishTime="2026-10-28 00:00:00")
    other.update(title=extra, publishTime="2026-11-20 00:00:00")
    rows = [first, other] if extra else [first]
    parsed = tuple(
        _entry_from_json(r, security_code=CODE[:6], start_on=start, end_on=end) for r in rows
    )
    raw = json.dumps(
        {"announceCount": 51 if fault == "paged" else len(rows), "data": rows}
    ).encode()
    pages = root / "listing-pages"
    pages.mkdir()
    page = hashlib.sha256(raw).hexdigest()
    (pages / f"{page}.json").write_bytes(raw if fault != "tamper" else raw + b" ")
    proof = SecurityDisclosureListingCoverageProof(
        source=SecurityDisclosureSource.SZSE_OFFICIAL,
        exchange=SecurityDisclosureExchange.SZSE,
        asset_code=CODE,
        start_on=start,
        end_on=end,
        first_observed_at=NOW,
        verified_at=NOW,
        announcement_count=len(rows),
        entries=parsed,
        first_pass_page_body_sha256=(page,),
        second_pass_page_body_sha256=(page,),
    )
    body = b"%PDF-1.7\nfixture\n%%EOF"
    pdf = hashlib.sha256(body).hexdigest()
    (root / "pdf").mkdir()
    path = f"pdf/{pdf}.pdf"
    (root / path).write_bytes(body if fault != "pdf" else body.replace(b"fixture", b"altered"))
    entry = parsed[0]
    match = {
        "title": entry.title,
        "listing_id": entry.listing_id,
        "document_id": entry.source_document_id,
        "url": entry.source_url,
        "published_on": entry.published_on.isoformat(),
        "listing_timestamp": entry.raw_publish_time,
    }
    data = {
        "asset": CODE,
        "period": SCOPE["period_end"],
        "issuer_index_read_at": NOW.isoformat(),
        "pdf_first_seen_at": NOW.isoformat(),
        "status": "public_original_retained_identity_checked",
        "matches": [match],
        "pdf_bytes": len(body),
        "pdf_path": path,
        "pdf_sha256": pdf,
        "page_hashes": [page],
        "first_page_hashes": [page],
        "total_announcements": len(rows),
        "listing_manifest_sha256": proof.source_manifest_sha256,
        "coverage_manifest_sha256": proof.coverage_manifest_sha256,
    }
    if fault == "unstable":
        changed = json.dumps({"announceCount": 1, "data": [first | {"title": "other"}]}).encode()
        sha = hashlib.sha256(changed).hexdigest()
        (pages / f"{sha}.json").write_bytes(changed)
        data["first_page_hashes"] = [sha]
    elif fault == "late_observation":
        data["issuer_index_read_at"] = data["pdf_first_seen_at"] = "2026-12-15T16:01:00+00:00"
    elif fault == "clock":
        data["pdf_first_seen_at"] = "2026-10-27T00:00:00+00:00"
    elif fault == "document":
        match["document_id"] = "different"
    elif fault == "manifest":
        data["coverage_manifest_sha256"] = "0" * 64
    elif fault == "path":
        data["pdf_path"] = "../" + path
    source = _save(root / f"{CODE}.source.json", data)
    return _save(
        root / "issuer-index.json",
        {
            "membership_sha256": "0" * 64 if fault == "membership" else SCOPE["membership_sha256"],
            "start_on": start.isoformat(),
            "end_on": end.isoformat(),
            "source_sha256": {"000025.SZ" if fault == "outside" else CODE: source},
        },
    )


@pytest.fixture(autouse=True)
def _pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    def reader(*args: object, **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: HEADER)])

    monkeypatch.setattr(pypdf, "PdfReader", reader)


def test_issuer_identity_is_partial_and_non_authorizing(tmp_path: Path) -> None:
    pin = _fixture(tmp_path, extra="关于修订公司章程的公告")
    report = review.review_documents(tmp_path, pin, SCOPE, as_of=END)
    assert report["missing"] == ["002728.SZ"]
    with pytest.raises(ValueError, match="window"):
        review.review_documents(tmp_path, pin, SCOPE, as_of=date(2026, 12, 16))
    assert report["documents"][0]["asset_code"] == CODE
    assert report["publication_authorized"] is False and report["must_not_use_for_decision"] is True
    assert report["source_instant_verified"] is False
    with pytest.raises(ValueError):
        review.review_documents(tmp_path, "f" * 64, SCOPE, as_of=END)
    with pytest.raises(ValueError, match="offline screen"):
        review.review_documents(tmp_path, pin, SCOPE | {"asset_codes": [CODE]}, as_of=END)


@pytest.mark.parametrize(
    "extra",
    [
        "关于第三季度报告的更正公告",
        "2026年三季报（修订版）",
        "定期报告补充说明",
        "2026年第三季度报告",
        "关于前期会计差错更正的公告",
        "关于撤回三季报的公告",
    ],
)
def test_no_automatic_version_choice(tmp_path: Path, extra: str) -> None:
    with pytest.raises(ValueError, match="review"):
        review.review_documents(tmp_path, _fixture(tmp_path, extra=extra), SCOPE, as_of=END)


@pytest.mark.parametrize(
    "fault",
    [
        "paged",
        "tamper",
        "pdf",
        "unstable",
        "clock",
        "manifest",
        "document",
        "path",
        "membership",
        "outside",
    ],
)
def test_reject_invalid_link(tmp_path: Path, fault: str) -> None:
    pin = _fixture(tmp_path, fault=fault)
    with pytest.raises((ValueError, OfficialDisclosureCaptureError)):
        review.review_documents(tmp_path, pin, SCOPE, as_of=END)


@pytest.mark.parametrize("fault", ["late_start", "truncated", "late_observation"])
def test_cannot_shorten_correction_window(tmp_path: Path, fault: str) -> None:
    pin = _fixture(tmp_path, fault=fault)
    with pytest.raises(ValueError, match="window"):
        review.review_documents(tmp_path, pin, SCOPE, as_of=END)


@pytest.mark.parametrize(
    "header",
    [
        "证券代码：002728\n2026年第三季度报告",
        "证券代码：002727\n2025年第三季度报告",
        "证券代码：002727\n2026年第三季度报告（修订稿）",
        "证券代码：002727\n关于2026年第三季度报告的董事会决议",
        "证券代码：002727\n2026年第三季度报告\n（更正稿）",
        "证券代码：002727\n2026年第三季度报告\n2025年第三季度报告",
    ],
)
def test_reject_wrong_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header: str) -> None:
    monkeypatch.setattr(
        pypdf,
        "PdfReader",
        lambda *args, **kwargs: SimpleNamespace(
            pages=[SimpleNamespace(extract_text=lambda: header)]
        ),
    )
    with pytest.raises((ValueError, OfficialDisclosureCaptureError)):
        review.review_documents(tmp_path, _fixture(tmp_path), SCOPE, as_of=END)
