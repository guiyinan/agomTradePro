"""Offline issuer filing reopens bind an official listing to one retained report PDF."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import cast

import pytest

import scripts.reopen_financial_market_filings as reopen

_ASSET = "000504.SZ"
_LISTING_ID = "9c43da56-f888-4402-9870-a23a4f23bfd6"
_DOCUMENT_ID = "37e23922-f64d-4203-9d27-9ed981a8f799"
_PUBLISHED = "2026-10-28 08:30:00"
_TITLE = "测试发行人：2026年三季度报告"
_URL = "https://disc.static.szse.cn/disc/disk01/finalpage/2026-10-28/" f"{_DOCUMENT_ID}.PDF"
_PDF = b"%PDF-1.7\nsynthetic offline PDF\n%%EOF\n"


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _write_json(path: Path, value: object) -> bytes:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return body


def _listing_row() -> dict[str, object]:
    return {
        "id": _LISTING_ID,
        "annId": 1225572157,
        "title": _TITLE,
        "publishTime": _PUBLISHED,
        "attachPath": f"/disc/disk01/finalpage/2026-10-28/{_DOCUMENT_ID}.PDF",
        "attachFormat": "PDF",
        "secCode": ["000504"],
    }


def _fixture(root: Path) -> tuple[Path, Path, str]:
    archive_root = root / "archive"
    issuer_root = archive_root / "issuers" / _ASSET
    page = {"announceCount": 1, "data": [_listing_row()]}
    page_body = json.dumps(page, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    page_sha256 = _sha256(page_body)
    (issuer_root / "listing-pages" / f"{page_sha256}.json").parent.mkdir(parents=True)
    (issuer_root / "listing-pages" / f"{page_sha256}.json").write_bytes(page_body)
    pdf_sha256 = _sha256(_PDF)
    (issuer_root / "pdf" / f"{pdf_sha256}.pdf").parent.mkdir(parents=True)
    (issuer_root / "pdf" / f"{pdf_sha256}.pdf").write_bytes(_PDF)

    entry = {
        "listing_id": _LISTING_ID,
        "announcement_id": 1225572157,
        "title": _TITLE,
        "published_on": "2026-10-28",
        "raw_publish_time": _PUBLISHED,
        "source_document_id": _DOCUMENT_ID,
        "source_url": _URL,
    }
    sidecar: dict[str, object] = {
        "asset": _ASSET,
        "period": "2026-09-30",
        "status": "public_original_retained_identity_checked",
        "account_provider_requests": 0,
        "production_writes": 0,
        "review_applied": False,
        "total_announcements": 1,
        "matches": [
            {
                "document_id": _DOCUMENT_ID,
                "listing_id": _LISTING_ID,
                "listing_timestamp": _PUBLISHED,
                "published_on": "2026-10-28",
                "title": _TITLE,
                "url": _URL,
            }
        ],
        "first_page_hashes": [page_sha256],
        "page_hashes": [page_sha256],
        "pdf_sha256": pdf_sha256,
        "pdf_bytes": len(_PDF),
        "pdf_path": f"pdf/{pdf_sha256}.pdf",
        "issuer_index_read_at": "2026-12-15T08:00:00+00:00",
        "pdf_first_seen_at": "2026-12-15T08:01:00+00:00",
    }
    # The production reopener verifies the retained manifests against their exact schemas.
    sidecar["listing_manifest_sha256"] = reopen.source_manifest_sha256(
        asset_code=_ASSET,
        start_on=date(2026, 10, 1),
        end_on=date(2026, 11, 30),
        announcement_count=1,
        entries=(entry,),
        page_body_sha256=(page_sha256,),
    )
    sidecar["coverage_manifest_sha256"] = reopen.coverage_manifest_sha256(
        asset_code=_ASSET,
        start_on=date(2026, 10, 1),
        end_on=date(2026, 11, 30),
        announcement_count=1,
        entries=(entry,),
        first_pass_page_body_sha256=(page_sha256,),
        second_pass_page_body_sha256=(page_sha256,),
    )
    sidecar_body = _write_json(issuer_root / f"{_ASSET}.source.json", sidecar)

    membership_sha256 = "a" * 64
    index = {
        "start_on": "2026-10-01",
        "end_on": "2026-11-30",
        "membership_sha256": membership_sha256,
        "source_sha256": {_ASSET: _sha256(sidecar_body)},
    }
    index_body = _write_json(archive_root / "summary" / "accepted" / "issuer-index.json", index)
    acceptance = {
        "current_hundred_szse_review": {
            "membership_sha256": membership_sha256,
            "evidence": {"sha256": {"accepted/issuer-index.json": _sha256(index_body)}},
        }
    }
    acceptance_path = root / "acceptance.json"
    _write_json(acceptance_path, acceptance)
    return archive_root, acceptance_path, _sha256(sidecar_body)


def test_reopens_double_listing_and_exact_report_pdf_with_archived_known_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive_root, acceptance_path, sidecar_sha256 = _fixture(tmp_path)
    monkeypatch.setattr(
        reopen, "_extract_first_page_text", lambda _body: "测试发行人 000504 2026年三季度报告"
    )
    monkeypatch.setattr(reopen, "_verify_szse_pdf_security_code", lambda **_kwargs: None)

    filings = reopen.reopen_financial_market_filings(
        archive_root=archive_root,
        acceptance_path=acceptance_path,
    )

    assert len(filings) == 1
    result = filings[0]
    assert result.filing.asset_code == _ASSET
    assert result.filing.period_end == date(2026, 9, 30)
    assert result.filing.notice_date == date(2026, 10, 28)
    assert result.filing.announcement_id == "1225572157"
    result.filing.validate_listing_identity()
    assert result.filing.szse_listing.source_document_id == _DOCUMENT_ID
    assert result.filing.szse_listing.listing_id == _LISTING_ID
    assert result.filing.known_at.isoformat() == "2026-12-15T08:01:00+00:00"
    assert result.listing_id == _LISTING_ID
    assert result.source_document_id == _DOCUMENT_ID
    assert result.title == _TITLE
    assert result.raw_publish_time == _PUBLISHED
    assert result.source_sidecar_sha256 == sidecar_sha256


def test_rejects_missing_pdf_instead_of_returning_partial_filings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive_root, acceptance_path, _ = _fixture(tmp_path)
    issuer_root = archive_root / "issuers" / _ASSET
    sidecar = json.loads((issuer_root / f"{_ASSET}.source.json").read_text(encoding="utf-8"))
    (issuer_root / "pdf" / f"{sidecar['pdf_sha256']}.pdf").unlink()
    monkeypatch.setattr(
        reopen, "_extract_first_page_text", lambda _body: "测试发行人 000504 2026年三季度报告"
    )
    monkeypatch.setattr(reopen, "_verify_szse_pdf_security_code", lambda **_kwargs: None)

    with pytest.raises(reopen.FinancialMarketFilingReopenError):
        reopen.reopen_financial_market_filings(
            archive_root=archive_root,
            acceptance_path=acceptance_path,
        )


def test_rejects_another_exchange_even_if_no_sidecar_exists(tmp_path: Path) -> None:
    archive_root, acceptance_path, _ = _fixture(tmp_path)

    with pytest.raises(reopen.FinancialMarketFilingReopenError):
        reopen.reopen_financial_market_filings(
            archive_root=archive_root,
            acceptance_path=acceptance_path,
            asset_codes=("600000.SH",),
        )


def test_direct_reopen_rejects_naive_as_of(tmp_path: Path) -> None:
    archive_root, acceptance_path, _ = _fixture(tmp_path)
    archive = reopen.load_accepted_szse_archive(
        archive_root=archive_root,
        acceptance_path=acceptance_path,
    )

    with pytest.raises(reopen.FinancialMarketFilingReopenError, match="aware UTC"):
        reopen.reopen_one_financial_market_filing(
            archive,
            asset_code=_ASSET,
            as_of=datetime(2026, 12, 15),
        )


def test_rejects_report_correction_candidates_in_the_complete_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive_root, acceptance_path, _ = _fixture(tmp_path)
    issuer_root = archive_root / "issuers" / _ASSET
    sidecar_path = issuer_root / f"{_ASSET}.source.json"
    sidecar = cast(dict[str, object], json.loads(sidecar_path.read_text(encoding="utf-8")))
    page_path = next((issuer_root / "listing-pages").glob("*.json"))
    page = cast(dict[str, object], json.loads(page_path.read_text(encoding="utf-8")))
    rows = cast(list[dict[str, object]], page["data"])
    corrected = dict(_listing_row())
    corrected["id"] = "290e0f62-0344-42a4-96ef-1414340c764a"
    corrected["annId"] = 1225572158
    corrected_document_id = "78dc6344-f740-4c50-b4a0-7e9d5159f02e"
    corrected["title"] = "测试发行人：2026年三季度报告（更正后）"
    corrected["publishTime"] = "2026-10-29 08:30:00"
    corrected["attachPath"] = f"/disc/disk01/finalpage/2026-10-29/{corrected_document_id}.PDF"
    rows.append(corrected)
    page["announceCount"] = 2
    page_body = _write_json(page_path, page)
    page_sha256 = _sha256(page_body)
    page_path.rename(page_path.with_name(f"{page_sha256}.json"))
    sidecar["first_page_hashes"] = [page_sha256]
    sidecar["page_hashes"] = [page_sha256]
    sidecar["total_announcements"] = 2
    sidecar["listing_manifest_sha256"] = reopen.source_manifest_sha256(
        asset_code=_ASSET,
        start_on=date(2026, 10, 1),
        end_on=date(2026, 11, 30),
        announcement_count=2,
        entries=(
            {
                "listing_id": _LISTING_ID,
                "announcement_id": 1225572157,
                "title": _TITLE,
                "published_on": "2026-10-28",
                "raw_publish_time": _PUBLISHED,
                "source_document_id": _DOCUMENT_ID,
                "source_url": _URL,
            },
            {
                "listing_id": "290e0f62-0344-42a4-96ef-1414340c764a",
                "announcement_id": 1225572158,
                "title": "测试发行人：2026年三季度报告（更正后）",
                "published_on": "2026-10-29",
                "raw_publish_time": "2026-10-29 08:30:00",
                "source_document_id": corrected_document_id,
                "source_url": (
                    "https://disc.static.szse.cn/disc/disk01/finalpage/2026-10-29/"
                    f"{corrected_document_id}.PDF"
                ),
            },
        ),
        page_body_sha256=(page_sha256,),
    )
    sidecar["coverage_manifest_sha256"] = reopen.coverage_manifest_sha256(
        asset_code=_ASSET,
        start_on=date(2026, 10, 1),
        end_on=date(2026, 11, 30),
        announcement_count=2,
        entries=(
            {
                "listing_id": _LISTING_ID,
                "announcement_id": 1225572157,
                "title": _TITLE,
                "published_on": "2026-10-28",
                "raw_publish_time": _PUBLISHED,
                "source_document_id": _DOCUMENT_ID,
                "source_url": _URL,
            },
            {
                "listing_id": "290e0f62-0344-42a4-96ef-1414340c764a",
                "announcement_id": 1225572158,
                "title": "测试发行人：2026年三季度报告（更正后）",
                "published_on": "2026-10-29",
                "raw_publish_time": "2026-10-29 08:30:00",
                "source_document_id": corrected_document_id,
                "source_url": (
                    "https://disc.static.szse.cn/disc/disk01/finalpage/2026-10-29/"
                    f"{corrected_document_id}.PDF"
                ),
            },
        ),
        first_pass_page_body_sha256=(page_sha256,),
        second_pass_page_body_sha256=(page_sha256,),
    )
    sidecar_body = _write_json(sidecar_path, sidecar)
    index_path = archive_root / "summary" / "accepted" / "issuer-index.json"
    index = cast(dict[str, object], json.loads(index_path.read_text(encoding="utf-8")))
    cast(dict[str, str], index["source_sha256"])[_ASSET] = _sha256(sidecar_body)
    _write_json(index_path, index)
    acceptance_path = tmp_path / "acceptance.json"
    acceptance = cast(dict[str, object], json.loads(acceptance_path.read_text(encoding="utf-8")))
    acceptance_record = cast(dict[str, object], acceptance["current_hundred_szse_review"])
    evidence = cast(dict[str, object], acceptance_record["evidence"])
    hashes = cast(dict[str, str], evidence["sha256"])
    hashes["accepted/issuer-index.json"] = _sha256(index_path.read_bytes())
    _write_json(acceptance_path, acceptance)
    monkeypatch.setattr(
        reopen, "_extract_first_page_text", lambda _body: "测试发行人 000504 2026年三季度报告"
    )
    monkeypatch.setattr(reopen, "_verify_szse_pdf_security_code", lambda **_kwargs: None)

    with pytest.raises(reopen.FinancialMarketFilingReopenError):
        reopen.reopen_financial_market_filings(
            archive_root=archive_root,
            acceptance_path=acceptance_path,
        )


@pytest.mark.parametrize("field", ["listing_id", "source_document_id"])
def test_listing_pass_blocks_uuid_alias_across_distinct_notices(tmp_path: Path, field: str) -> None:
    """Compare UUID identities while preserving the original listing bytes."""
    archive_root, acceptance_path, _ = _fixture(tmp_path)
    archive = reopen.load_accepted_szse_archive(
        archive_root=archive_root, acceptance_path=acceptance_path
    )
    other = "ec40d2d3-0cce-41ff-9f30-5d919e1c8e27"
    document = _DOCUMENT_ID.upper() if field == "source_document_id" else other
    second = _listing_row() | {
        "annId": 1225572158,
        "id": _LISTING_ID.upper() if field == "listing_id" else other,
        "attachPath": f"/disc/disk01/finalpage/2026-10-28/{document}.PDF",
    }
    page = {"announceCount": 2, "data": [_listing_row(), second]}
    body = json.dumps(page, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    digest = _sha256(body)
    (archive_root / "issuers" / _ASSET / "listing-pages" / f"{digest}.json").write_bytes(body)
    with pytest.raises(reopen.FinancialMarketFilingReopenError, match="duplicate"):
        reopen._read_listing_pass(archive, asset_code=_ASSET, hashes=(digest,))


def test_distinct_issuers_cannot_reuse_a_listing_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive_root, acceptance_path, _ = _fixture(tmp_path)
    monkeypatch.setattr(
        reopen, "_extract_first_page_text", lambda _body: "测试发行人 000504 2026年三季度报告"
    )
    monkeypatch.setattr(reopen, "_verify_szse_pdf_security_code", lambda **_kwargs: None)
    (first,) = reopen.reopen_financial_market_filings(
        archive_root=archive_root, acceptance_path=acceptance_path
    )
    other = "000505.SZ"
    doc = "ec40d2d3-0cce-41ff-9f30-5d919e1c8e27"
    entry = replace(
        first.filing.szse_listing,
        announcement_id=1225572158,
        source_document_id=doc,
        source_url=_URL.replace(_DOCUMENT_ID, doc),
    )
    second = replace(
        first,
        source_document_id=doc,
        filing=replace(
            first.filing,
            asset_code=other,
            announcement_id=str(entry.announcement_id),
            document_sha256=_sha256(b"another issuer"),
            szse_listing=entry,
        ),
    )
    monkeypatch.setattr(
        reopen,
        "reopen_one_financial_market_filing",
        lambda _archive, *, asset_code, **kwargs: {_ASSET: first, other: second}[asset_code],
    )
    with pytest.raises(reopen.FinancialMarketFilingReopenError, match="repeated source"):
        reopen.reopen_financial_market_filings(
            archive_root=archive_root, acceptance_path=acceptance_path, asset_codes=(_ASSET, other)
        )
