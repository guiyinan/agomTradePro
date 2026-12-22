"""Reopen the separately reconciled Q3 filings and their actual custody clocks offline."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings

from apps.data_center.domain.enums import FinancialPeriodType
from apps.data_center.domain.financial_market_dates import MarketFiling
from apps.data_center.domain.security_disclosure_event import SecurityDisclosureListingEntry
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from scripts import reconcile_financial_issuer_holds as held
from scripts.review_financial_hundred_dates import review
from scripts.review_financial_issuer_documents import _clock, _pin
from scripts.screen_financial_expansion import _INDEX, _obj, _seq, _text, _write


@dataclass(frozen=True, slots=True)
class SupplementalFiling:
    """Exact SZSE listing identity and the date-only filing, with no release authority."""

    entry: SecurityDisclosureListingEntry
    filing: MarketFiling
    page_hashes: tuple[str, ...]


def _reopen(
    root: Path, pins: dict[str, object], aux: list[object], item: dict[str, object]
) -> SupplementalFiling:
    """Rejoin one reconciled listing to the ordered, digest-pinned response ledger."""
    code = _text(item["asset_code"])
    count = item["pages_per_pass"]
    if not re.fullmatch(r"[0-9]{6}\.SZ", code) or type(count) is not int or count not in (1, 2):
        raise ValueError("Unsupported supplemental listing scope")
    pages = []
    hashes: list[str] = []
    completed: list[datetime] = []
    pdf = _pin(item["pdf_sha256"])
    for position in range(2 * count + 1):
        if position == 0 or count == 1:
            base = f"issuers/{code}/http-{position+2}"
            receipt = held._json(held._read(root, pins, base + ".complete.json"))
            if receipt["asset"] != code:
                raise ValueError("Receipt belongs to a different issuer")
            stamp = _clock(receipt["completed"])
            digest = _pin(receipt["body_sha256"])
        else:
            base = f"followup/pagination/{position}"
            receipt = held._json(held._read(root, pins, base + ".receipt.json"))
            stamp = _clock(receipt["completed_at"])
            digest = _pin(receipt["sha256"])
        completed.append(stamp.astimezone(UTC))
        if receipt["status"] != 200 or stamp.astimezone(ZoneInfo("Asia/Shanghai")).date() != date(
            2026, 12, 15
        ):
            raise ValueError("Unexpected supplemental response or capture day")
        if position == 2 * count:
            if digest != pdf:
                raise ValueError("Supplemental report does not match its receipt")
        else:
            raw = held._read(root, pins, base + ".body")
            if held._hash(raw) != digest:
                raise ValueError("Supplemental listing body drift")
            pages.append(held._json(raw))
            hashes.append(digest)
    if hashes != item["listing_sha256"] or completed != sorted(completed):
        raise ValueError("Supplemental listing order or receipt time drift")
    rows = held._pages(pages[:count], pages[count:])
    entry, _, _ = held._select(rows, code, date(2026, 10, 1), date(2026, 12, 15))
    if (
        entry.source_url != item["source_url"]
        or entry.source_document_id != item["document_id"]
        or entry.published_on.isoformat() != item["source_notice"]
    ):
        raise ValueError("Supplemental filing identity or date differs")
    if item["identity_basis"] == "issuer_bond_crosscheck":
        if len(aux) != 2 or any(type(n) is not int for n in aux):
            raise ValueError("Incomplete auxiliary issuer identity evidence")
        for n in aux:
            base = f"followup/multicode/{n}"
            intent = held._json(held._read(root, pins, base + ".intent.json"))
            receipt = held._json(held._read(root, pins, base + ".receipt.json"))
            seen = _clock(receipt["first_seen_at"])
            if intent["asset"] != code or _clock(intent["at"]) > seen:
                raise ValueError("Unbound auxiliary receipt")
            completed.append(seen.astimezone(UTC))
    listing_hash = hashlib.sha256(json.dumps(hashes, separators=(",", ":")).encode()).hexdigest()
    filing = MarketFiling(
        asset_code=code,
        period_end=date(2026, 9, 30),
        period_type=FinancialPeriodType.QUARTERLY,
        exchange="SZSE",
        notice_date=entry.published_on,
        announcement_id=str(entry.announcement_id),
        szse_listing=entry,
        listing_sha256=listing_hash,
        document_sha256=pdf,
        known_at=max(completed),
    )
    return SupplementalFiling(entry, filing, tuple(hashes))


def _validate_szse_identities(filings: list[MarketFiling]) -> None:
    """Check the listing and PDF identifiers independently, including across review groups."""
    listings: set[UUID] = set()
    documents: set[UUID] = set()
    for filing in filings:
        filing.validate_listing_identity()
        entry = filing.szse_listing
        if entry is None:
            raise ValueError("Missing SZSE issuer listing")
        listing = UUID(entry.listing_id)
        document = UUID(entry.source_document_id)
        if listing in listings or document in documents:
            raise ValueError("Archive contains repeated SZSE listing or PDF identity")
        listings.add(listing)
        documents.add(document)


def reopen_supplemental_filings(evidence_root: Path) -> tuple[SupplementalFiling, ...]:
    """Recheck both passes, complete original PDFs and exception-specific proofs before dating."""
    root = evidence_root / "data02-capacity-review-20261215" / "szse-public-20261215"
    acceptance = read_first_batch_json(_INDEX.parent, _INDEX.name)
    follow = _obj(acceptance["current_hundred_szse_followup"])
    index = _obj(_obj(follow["evidence"])["sha256"])
    pin = _pin(index["pins.json"])
    settings = read_first_batch_json(root, "followup/pins.json", pin)
    report = read_first_batch_json(
        root, "followup/reconciled-3.json", _pin(index["reconciled-3.json"])
    )
    if (
        held.reconcile(root, evidence_root, pin) != report
        or report["membership_sha256"] != follow["membership_sha256"]
    ):
        raise ValueError("Reopened supplemental originals differ from the accepted review")
    pins = _obj(settings["files"])
    aux = _seq(settings["auxiliary"])
    results = tuple(_reopen(root, pins, aux, _obj(i)) for i in _seq(report["reconciled"]))
    if len(results) != 12 or len({r.filing.asset_code for r in results}) != len(results):
        raise ValueError("Incomplete supplemental coverage")
    _validate_szse_identities([result.filing for result in results])
    return results


def _compare(filing: MarketFiling, row: dict[str, object]) -> dict[str, object]:
    day = filing.notice_date.isoformat()
    if (
        row["asset_code"] != filing.asset_code
        or row["period_end"] != filing.period_end.isoformat()
        or row["pdf_sha256"] != filing.document_sha256
        or row["issuer_notice"] != day
        or row["source_published_at"] is not None
        or row["available_at"] is not None
    ):
        raise ValueError("Archived notice review and original filing do not agree")
    notices = {"Main": row["main_notice"], "Balance": row["balance_notice"]}
    missing = [key for key, value in notices.items() if value is None]
    conflicts = [key for key, value in notices.items() if value is not None and value != day]
    return {
        "asset_code": filing.asset_code,
        "period_end": filing.period_end.isoformat(),
        "issuer_notice": day,
        "main_notice": notices["Main"],
        "balance_notice": notices["Balance"],
        "announcement_id": filing.announcement_id,
        "listing_sha256": filing.listing_sha256,
        "document_sha256": filing.document_sha256,
        "known_at": filing.known_at.isoformat(),
        "missing": missing,
        "conflicts": conflicts,
        "source_published_at": None,
        "available_at": None,
    }


def review_archived_market_notices(evidence_root: Path) -> dict[str, object]:
    """Cross-check the pinned hundred, keeping issuer and native endpoint dates separate."""
    from scripts.reopen_financial_market_filings import reopen_financial_market_filings

    root = evidence_root / "data02-capacity-review-20261215"
    index = read_first_batch_json(_INDEX.parent, _INDEX.name)
    previous = _obj(index["current_hundred_isolated_source_review"])
    pins = _obj(_obj(previous["evidence"])["sha256"])
    original = read_first_batch_json(
        root / "exit-recheck", "hundred-review.json", _pin(pins["hundred-review.json"])
    )
    reopened = review(evidence_root, _pin(pins["review-inputs.json"]))
    if reopened != original or reopened["membership_sha256"] != previous["membership_sha256"]:
        raise ValueError("The archived source comparison changed")
    standard = reopen_financial_market_filings(
        archive_root=root / "szse-public-20261215", acceptance_path=_INDEX
    )
    supplements = reopen_supplemental_filings(evidence_root)
    filings = [entry.filing for entry in standard] + [extra.filing for extra in supplements]
    _validate_szse_identities(filings)
    data = [_obj(r) for r in _seq(original["issuers"])]
    rows = {_text(v["asset_code"]): v for v in data}
    if (
        len(data) != 100
        or len(filings) != 100
        or len(rows) != 100
        or {f.asset_code for f in filings} != rows.keys()
        or len({f.announcement_id for f in filings}) != 100
        or len({f.document_sha256 for f in filings}) != 100
    ):
        raise ValueError("Incomplete or duplicated SZSE archive membership")
    results = [_compare(f, rows[f.asset_code]) for f in sorted(filings, key=lambda f: f.asset_code)]
    return {
        "schema": "data02.archived-szse-notice-comparison.v1",
        "issuers": results,
        "membership_sha256": previous["membership_sha256"],
        "matched_dates": sum(not r["missing"] and not r["conflicts"] for r in results),
        "date_conflicts": [r["asset_code"] for r in results if r["conflicts"]],
        "missing_endpoints": [r["asset_code"] for r in results if r["missing"]],
        "must_not_use_for_decision": True,
        "publication_authorized": False,
        "provider_requests": 0,
        "production_writes": 0,
    }


def main() -> int:
    """Write a new comparison report without issuing requests or altering any evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not settings.configured:
        settings.configure(USE_TZ=True)
    report = review_archived_market_notices(args.evidence_root)
    _write(args.output, report)
    print("Compared 100 SZSE filings, matching dates", report["matched_dates"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
