"""Offline supplemental issuer dates never infer source instants from a receipt."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from hashlib import sha256
from uuid import UUID

import pytest

from scripts import reopen_financial_followup_filings as supplemental
from tests.unit.test_reconcile_financial_issuer_holds import row


def _files(tmp_path, *, second=None, completed="2026-12-15T10:03:00+00:00"):
    code = "000001.SZ"
    sub = tmp_path / "issuers" / code
    sub.mkdir(parents=True)
    pins = {}
    original = row()
    hashes = []

    def put(path, content):
        data = json.dumps(content).encode()
        (sub / path).write_bytes(data)
        pin = sha256(data).hexdigest()
        pins["issuers/" + code + "/" + path] = pin
        return pin

    for i, item in enumerate((original, second or original), 2):
        pin = put(f"http-{i}.body", {"announceCount": 1, "data": [item]})
        hashes.append(pin)
        put(
            f"http-{i}.complete.json",
            {
                "asset": code,
                "completed": "2026-12-15T10:0" + str(i - 1) + ":00+00:00",
                "status": 200,
                "body_sha256": pin,
            },
        )
    put(
        "http-4.complete.json",
        {"asset": code, "completed": completed, "status": 200, "body_sha256": "d" * 64},
    )
    data = {
        "asset_code": code,
        "identity_basis": "first_page",
        "source_notice": "2026-10-28",
        "pdf_sha256": "d" * 64,
        "document_id": original["attachPath"].split("/")[-1][:-4],
        "listing_sha256": hashes,
        "pages_per_pass": 1,
        "source_url": "https://disc.static.szse.cn" + original["attachPath"],
    }
    return pins, data


def _run(root, pins, data):
    return supplemental._reopen(root, pins, [], data)


def test_reopens_exact_pair_preserving_date_and_local_knowledge(tmp_path):
    result = _run(tmp_path, *_files(tmp_path))
    assert result.filing.notice_date == date(2026, 10, 28)
    assert result.filing.known_at == datetime(2026, 12, 15, 10, 3, tzinfo=UTC)
    assert result.filing.announcement_id == "1"
    result.filing.validate_listing_identity()
    assert result.filing.szse_listing == result.entry
    assert result.entry.raw_publish_time == "2026-10-28 00:00:00"
    assert result.filing.period_end == date(2026, 9, 30)


@pytest.mark.parametrize(
    "changes",
    [
        {"source_notice": "2026-10-30"},
        {"asset_code": "000001.SH"},
        {"pdf_sha256": "b" * 64},
        {"document_id": "other"},
        {"listing_sha256": ["b" * 64] * 2},
        {"source_url": "https://example.test/report.pdf"},
        {"pages_per_pass": 3},
    ],
)
def test_rejects_mismatched_supplemental_claim(tmp_path, changes):
    pins, data = _files(tmp_path)
    with pytest.raises(ValueError):
        _run(tmp_path, pins, {**data, **changes})


@pytest.mark.parametrize(
    "options",
    [
        {"second": row("示例：2026年三季度报告更正公告")},
        {"completed": "2026-12-15T10:03:00"},
        {"completed": "2026-12-15T10:01:59+00:00"},
    ],
)
def test_rejects_page_drift_naive_or_reversed_clock(tmp_path, options):
    with pytest.raises(ValueError):
        _run(tmp_path, *_files(tmp_path, **options))


def test_preserves_original_receipt_and_rejects_replacement(tmp_path):
    pins, data = _files(tmp_path)
    (tmp_path / "issuers" / "000001.SZ" / "http-4.complete.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="Changed evidence"):
        _run(tmp_path, pins, data)


def test_joins_originals_without_promoting_conflicts_or_missing_endpoints(tmp_path):
    original = _run(tmp_path, *_files(tmp_path)).filing
    item = {
        "asset_code": original.asset_code,
        "period_end": "2026-09-30",
        "pdf_sha256": original.document_sha256,
        "issuer_notice": "2026-10-28",
        "main_notice": "2026-10-26",
        "balance_notice": "2026-10-28",
        "available_at": None,
        "source_published_at": None,
    }
    result = supplemental._compare(original, item)
    assert result["conflicts"] == ["Main"] and result["missing"] == []
    assert result["main_notice"] == "2026-10-26" and result["issuer_notice"] == "2026-10-28"
    assert supplemental._compare(original, {**item, "balance_notice": None})["missing"] == [
        "Balance"
    ]
    for corrupt in (
        {"asset_code": "000002.SZ"},
        {"issuer_notice": "2026-10-26"},
        {"pdf_sha256": "a" * 64},
        {"source_published_at": "2026-10-28T00:00:00+08:00"},
        {"available_at": "2026-10-29T00:00:00+08:00"},
        {"period_end": "2026-06-30"},
    ):
        with pytest.raises(ValueError):
            supplemental._compare(original, {**item, **corrupt})


@pytest.mark.parametrize("duplicate", [None, "listing_id", "source_document_id"])
def test_join_checks_issuer_uuids_across_ordinary_and_supplemental_groups(
    tmp_path, monkeypatch, duplicate
):
    sample = _run(tmp_path, *_files(tmp_path))
    entries = []
    rows = []
    for number in range(1, 101):
        listing = str(UUID(int=number + 1000))
        document = str(UUID(int=number + 2000))
        if number == 100 and duplicate == "listing_id":
            listing = entries[0].entry.listing_id.upper()
        if number == 100 and duplicate == "source_document_id":
            document = entries[0].entry.source_document_id
        entry = replace(
            sample.entry,
            announcement_id=number,
            listing_id=listing,
            source_document_id=document,
            source_url=sample.entry.source_url.replace(sample.entry.source_document_id, document),
        )
        filing = replace(
            sample.filing,
            asset_code=f"{number:06}.SZ",
            announcement_id=str(number),
            document_sha256=sha256(str(number).encode()).hexdigest(),
            szse_listing=entry,
        )
        entries.append(replace(sample, entry=entry, filing=filing))
        rows.append(
            {
                "asset_code": filing.asset_code,
                "period_end": "2026-09-30",
                "pdf_sha256": filing.document_sha256,
                "issuer_notice": "2026-10-28",
                "main_notice": "2026-10-28",
                "balance_notice": "2026-10-28",
                "available_at": None,
                "source_published_at": None,
            }
        )

    pins = {"hundred-review.json": "a" * 64, "review-inputs.json": "b" * 64}
    previous = {"membership_sha256": "c" * 64, "evidence": {"sha256": pins}}
    index = {"current_hundred_isolated_source_review": previous}
    report = {"issuers": rows, "membership_sha256": previous["membership_sha256"]}
    monkeypatch.setattr(
        supplemental,
        "read_first_batch_json",
        lambda root, name, *args: report if name == "hundred-review.json" else index,
    )
    monkeypatch.setattr(supplemental, "review", lambda *args: report)
    monkeypatch.setattr(
        "scripts.reopen_financial_market_filings.reopen_financial_market_filings",
        lambda **kwargs: entries[:88],
    )
    monkeypatch.setattr(supplemental, "reopen_supplemental_filings", lambda root: entries[88:])
    if duplicate is None:
        result = supplemental.review_archived_market_notices(tmp_path)
        assert result["matched_dates"] == 100 and result["publication_authorized"] is False
    else:
        with pytest.raises(ValueError, match="repeated SZSE"):
            supplemental.review_archived_market_notices(tmp_path)
