"""Reopen pinned offline SZSE issuer filings without network or current-time substitution."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import cast

from apps.data_center.domain.enums import FinancialPeriodType, MarketExchange
from apps.data_center.domain.financial_market_dates import MarketFiling
from apps.data_center.domain.security_disclosure_event import (
    SecurityDisclosureExchange,
    SecurityDisclosureListingEntry,
    SecurityDisclosureSource,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ASSET_CODE = re.compile(r"^[0-9]{6}\.SZ$")
_CORRECTION_TERMS = (
    "更正",
    "修订",
    "补充",
    "更新",
    "撤销",
    "撤回",
    "取消",
    "废止",
)
_DEFAULT_ARCHIVE_ROOT = (
    Path(__file__).resolve().parents[1]
    / ".tmp"
    / "data02-capacity-review-20261215"
    / "szse-public-20261215"
)
_DEFAULT_ACCEPTANCE_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "testing"
    / "data02-current-acceptance-2026-11-15.json"
)


class FinancialMarketFilingReopenError(ValueError):
    """Pinned filing bytes, source identity, or exact double-pass evidence is invalid."""


def _configure_django_settings() -> None:
    """Provide the minimum Django settings when this offline tool runs standalone."""

    from django.conf import settings

    if not settings.configured:
        settings.configure(USE_TZ=True)


def _entry_from_official_json(
    raw: object,
    *,
    security_code: str,
    start_on: date,
    end_on: date,
) -> SecurityDisclosureListingEntry:
    """Validate one original SZSE row with the production listing parser."""

    _configure_django_settings()
    from apps.data_center.infrastructure.official_szse_announcement_listing import (
        OfficialSzseListingError,
        _entry_from_json,
    )

    try:
        return _entry_from_json(
            raw,
            security_code=security_code,
            start_on=start_on,
            end_on=end_on,
        )
    except (OfficialSzseListingError, TypeError, ValueError) as error:
        raise FinancialMarketFilingReopenError(
            "SZSE listing row failed source identity validation"
        ) from error


def _verify_szse_pdf_security_code(
    *,
    source_url: str,
    source_document_id: str,
    first_seen_at: datetime,
    body_sha256: str,
    body: bytes,
    expected_security_code: str,
    expected_issuer_name: str,
) -> None:
    """Recheck exact retained PDF identity through the production SZSE verifier."""

    _configure_django_settings()
    from apps.data_center.infrastructure.official_szse_pdf_capture import (
        CapturedOfficialSzsePdf,
        OfficialDisclosureCaptureError,
        verify_szse_pdf_security_code,
    )

    capture = CapturedOfficialSzsePdf(
        source_url=source_url,
        source_document_id=source_document_id,
        first_seen_at=first_seen_at,
        body_sha256=body_sha256,
        body=body,
    )
    try:
        verify_szse_pdf_security_code(
            capture,
            expected_security_code,
            expected_issuer_name=expected_issuer_name,
        )
    except OfficialDisclosureCaptureError as error:
        raise FinancialMarketFilingReopenError(
            "issuer report PDF identity cannot be reopened"
        ) from error


@dataclass(frozen=True, slots=True)
class AcceptedSzseArchive:
    """One SZSE original archive pinned by the retained acceptance record."""

    root: Path
    start_on: date
    end_on: date
    source_sidecar_sha256_by_asset: tuple[tuple[str, str], ...]

    def digest_for(self, asset_code: str) -> str:
        """Return the exact accepted sidecar digest for one source issuer."""

        for code, digest in self.source_sidecar_sha256_by_asset:
            if code == asset_code:
                return digest
        raise FinancialMarketFilingReopenError("issuer is absent from the pinned SZSE archive")


@dataclass(frozen=True, slots=True)
class ReopenedMarketFiling:
    """A MarketFiling plus the official listing row and raw-reopen identities."""

    filing: MarketFiling
    listing_id: str
    source_document_id: str
    title: str
    raw_publish_time: str
    first_pass_page_sha256: tuple[str, ...]
    second_pass_page_sha256: tuple[str, ...]
    source_sidecar_sha256: str


def _unique_json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate keys before JSON evidence is interpreted."""

    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise FinancialMarketFilingReopenError("duplicate JSON key in retained evidence")
        result[key] = value
    return result


def _read_json(body: bytes, *, label: str) -> dict[str, object]:
    """Decode one duplicate-free UTF-8 JSON object from pinned local bytes."""

    try:
        value = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_json_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise FinancialMarketFilingReopenError(f"{label} is not valid UTF-8 JSON") from error
    if not isinstance(value, dict):
        raise FinancialMarketFilingReopenError(f"{label} must be a JSON object")
    return value


def _read_archive_file(
    root: Path,
    relative: Path,
    *,
    label: str,
    expected_sha256: str | None = None,
    maximum_bytes: int = 16 * 1024 * 1024,
) -> bytes:
    """Read one bounded regular file beneath the archive root without following links."""

    if (
        not isinstance(root, Path)
        or not isinstance(relative, Path)
        or relative.is_absolute()
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise FinancialMarketFilingReopenError(f"{label} path is invalid")
    try:
        root_resolved = root.resolve(strict=True)
        candidate = root / relative
        current = root
        if current.is_symlink():
            raise FinancialMarketFilingReopenError("archive root cannot be a symbolic link")
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise FinancialMarketFilingReopenError(f"{label} cannot be a symbolic link")
        resolved = candidate.resolve(strict=True)
        if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
            raise FinancialMarketFilingReopenError(f"{label} is outside the archive")
        if resolved.stat().st_size > maximum_bytes:
            raise FinancialMarketFilingReopenError(f"{label} exceeds its size limit")
        body = resolved.read_bytes()
    except OSError as error:
        raise FinancialMarketFilingReopenError(f"{label} is missing or unreadable") from error
    if expected_sha256 is not None and _sha256(body) != expected_sha256:
        raise FinancialMarketFilingReopenError(f"{label} SHA-256 differs from its accepted pin")
    return body


def _object(value: object, *, label: str) -> dict[str, object]:
    """Narrow one untrusted JSON object."""

    if not isinstance(value, dict) or any(type(key) is not str for key in value):
        raise FinancialMarketFilingReopenError(f"{label} must be a string-keyed object")
    return cast(dict[str, object], value)


def _list(value: object, *, label: str) -> list[object]:
    """Narrow one untrusted JSON array."""

    if not isinstance(value, list):
        raise FinancialMarketFilingReopenError(f"{label} must be an array")
    return cast(list[object], value)


def _text(value: object, *, label: str) -> str:
    """Require one bounded, nonblank string."""

    if type(value) is not str or not value.strip() or value != value.strip():
        raise FinancialMarketFilingReopenError(f"{label} is missing or malformed")
    return value


def _integer(value: object, *, label: str) -> int:
    """Require an integer without accepting Boolean JSON values."""

    if type(value) is not int:
        raise FinancialMarketFilingReopenError(f"{label} is not an integer")
    return value


def _date(value: object, *, label: str) -> date:
    """Parse one canonical ISO calendar date."""

    text = _text(value, label=label)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as error:
        raise FinancialMarketFilingReopenError(f"{label} is not an ISO date") from error
    if parsed.isoformat() != text:
        raise FinancialMarketFilingReopenError(f"{label} is not canonical")
    return parsed


def _utc_datetime(value: object, *, label: str) -> datetime:
    """Parse a stored aware UTC clock; never synthesize a clock from local execution."""

    text = _text(value, label=label)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise FinancialMarketFilingReopenError(f"{label} is not an ISO timestamp") from error
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise FinancialMarketFilingReopenError(f"{label} must preserve an explicit UTC offset")
    return parsed.astimezone(UTC)


def _sha256_text(value: object, *, label: str) -> str:
    """Require one lowercase SHA-256 digest."""

    text = _text(value, label=label)
    if _SHA256.fullmatch(text) is None:
        raise FinancialMarketFilingReopenError(f"{label} is not lowercase SHA-256")
    return text


def _canonical_sha256(payload: dict[str, object]) -> str:
    """Hash one canonical JSON object used by the SZSE listing proof."""

    body = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return _sha256(body)


def _sha256(body: bytes) -> str:
    """Return lowercase SHA-256 for exact retained bytes."""

    return hashlib.sha256(body).hexdigest()


def source_manifest_sha256(
    *,
    asset_code: str,
    start_on: date,
    end_on: date,
    announcement_count: int,
    entries: tuple[Mapping[str, object], ...],
    page_body_sha256: tuple[str, ...],
) -> str:
    """Rebuild the official SZSE v1 manifest from the exact listing entries."""

    return _canonical_sha256(
        {
            "schema": "szse.announcement-window.v1",
            "asset_code": asset_code,
            "start_on": start_on.isoformat(),
            "end_on": end_on.isoformat(),
            "announcement_count": announcement_count,
            "entries": [dict(entry) for entry in entries],
            "page_body_sha256": page_body_sha256,
        }
    )


def coverage_manifest_sha256(
    *,
    asset_code: str,
    start_on: date,
    end_on: date,
    announcement_count: int,
    entries: tuple[Mapping[str, object], ...],
    first_pass_page_body_sha256: tuple[str, ...],
    second_pass_page_body_sha256: tuple[str, ...],
) -> str:
    """Rebuild the official SZSE v2 coverage manifest, including both page passes."""

    return _canonical_sha256(
        {
            "schema": "szse.announcement-window-coverage.v2",
            "source": SecurityDisclosureSource.SZSE_OFFICIAL.value,
            "exchange": SecurityDisclosureExchange.SZSE.value,
            "asset_code": asset_code,
            "start_on": start_on.isoformat(),
            "end_on": end_on.isoformat(),
            "announcement_count": announcement_count,
            "entries": [dict(entry) for entry in entries],
            "first_pass_page_body_sha256": first_pass_page_body_sha256,
            "second_pass_page_body_sha256": second_pass_page_body_sha256,
        }
    )


def load_accepted_szse_archive(
    *,
    archive_root: Path = _DEFAULT_ARCHIVE_ROOT,
    acceptance_path: Path = _DEFAULT_ACCEPTANCE_PATH,
) -> AcceptedSzseArchive:
    """Load the SZSE archive only after its accepted issuer index digest matches."""

    if not isinstance(archive_root, Path) or not isinstance(acceptance_path, Path):
        raise FinancialMarketFilingReopenError("archive paths must be pathlib paths")
    try:
        archive_resolved = archive_root.resolve(strict=True)
        if not archive_resolved.is_dir() or archive_root.is_symlink():
            raise FinancialMarketFilingReopenError("SZSE archive root is invalid")
        acceptance_body = acceptance_path.read_bytes()
    except OSError as error:
        raise FinancialMarketFilingReopenError(
            "accepted SZSE archive metadata is missing"
        ) from error
    acceptance = _read_json(acceptance_body, label="acceptance record")
    review = _object(acceptance.get("current_hundred_szse_review"), label="accepted SZSE review")
    evidence = _object(review.get("evidence"), label="accepted SZSE evidence")
    hashes = _object(evidence.get("sha256"), label="accepted SZSE evidence hashes")
    expected_index_sha256 = _sha256_text(
        hashes.get("accepted/issuer-index.json"), label="accepted issuer index digest"
    )
    membership_sha256 = _sha256_text(
        review.get("membership_sha256"), label="accepted issuer membership digest"
    )
    index_body = _read_archive_file(
        archive_resolved,
        Path("summary", "accepted", "issuer-index.json"),
        label="accepted issuer index",
        expected_sha256=expected_index_sha256,
        maximum_bytes=2 * 1024 * 1024,
    )
    index = _read_json(index_body, label="accepted issuer index")
    if index.get("membership_sha256") != membership_sha256:
        raise FinancialMarketFilingReopenError("issuer membership differs from its acceptance")
    start_on = _date(index.get("start_on"), label="SZSE window start")
    end_on = _date(index.get("end_on"), label="SZSE window end")
    if start_on > end_on:
        raise FinancialMarketFilingReopenError("SZSE listing window is reversed")
    source_hashes = _object(index.get("source_sha256"), label="accepted issuer sidecar hashes")
    if not source_hashes:
        raise FinancialMarketFilingReopenError("accepted SZSE issuer index is empty")
    pinned: list[tuple[str, str]] = []
    for raw_code, raw_digest in source_hashes.items():
        if type(raw_code) is not str or _ASSET_CODE.fullmatch(raw_code) is None:
            raise FinancialMarketFilingReopenError("issuer index contains a non-SZSE asset")
        pinned.append((raw_code, _sha256_text(raw_digest, label="issuer sidecar digest")))
    pinned.sort()
    return AcceptedSzseArchive(
        root=archive_resolved,
        start_on=start_on,
        end_on=end_on,
        source_sidecar_sha256_by_asset=tuple(pinned),
    )


def reopen_financial_market_filings(
    *,
    archive_root: Path = _DEFAULT_ARCHIVE_ROOT,
    acceptance_path: Path = _DEFAULT_ACCEPTANCE_PATH,
    asset_codes: tuple[str, ...] | None = None,
    expected_period_end: date | None = None,
    as_of: datetime | None = None,
) -> tuple[ReopenedMarketFiling, ...]:
    """Reopen an exact accepted SZSE subset; missing or other-market entries block all output."""

    archive = load_accepted_szse_archive(
        archive_root=archive_root,
        acceptance_path=acceptance_path,
    )
    accepted_codes = tuple(code for code, _digest in archive.source_sidecar_sha256_by_asset)
    selected_codes = accepted_codes if asset_codes is None else asset_codes
    if (
        type(selected_codes) is not tuple
        or not selected_codes
        or len(set(selected_codes)) != len(selected_codes)
    ):
        raise FinancialMarketFilingReopenError("issuer selection is empty or duplicated")
    if as_of is not None and (
        type(as_of) is not datetime or as_of.tzinfo is None or as_of.utcoffset() != timedelta(0)
    ):
        raise FinancialMarketFilingReopenError("as_of must be an aware UTC timestamp")
    results = tuple(
        reopen_one_financial_market_filing(
            archive,
            asset_code=code,
            expected_period_end=expected_period_end,
            as_of=as_of,
        )
        for code in selected_codes
    )
    if (
        len({item.filing.asset_code for item in results}) != len(results)
        or len({(item.filing.exchange, item.filing.announcement_id) for item in results})
        != len(results)
        or len({item.listing_id.lower() for item in results}) != len(results)
        or len({item.source_document_id.lower() for item in results}) != len(results)
        or len({item.filing.document_sha256 for item in results}) != len(results)
    ):
        raise FinancialMarketFilingReopenError("issuer filings contain repeated source identities")
    return results


def reopen_one_financial_market_filing(
    archive: AcceptedSzseArchive,
    *,
    asset_code: str,
    expected_period_end: date | None = None,
    as_of: datetime | None = None,
) -> ReopenedMarketFiling:
    """Reopen one pinned issuer index, two full listing passes, and its exact report PDF."""

    if type(archive) is not AcceptedSzseArchive:
        raise FinancialMarketFilingReopenError("issuer reopen requires an accepted SZSE archive")
    if type(asset_code) is not str or _ASSET_CODE.fullmatch(asset_code) is None:
        raise FinancialMarketFilingReopenError("only explicit SZSE issuer codes are supported")
    if expected_period_end is not None and type(expected_period_end) is not date:
        raise FinancialMarketFilingReopenError("expected_period_end must be a date")
    if as_of is not None and (
        type(as_of) is not datetime or as_of.tzinfo is None or as_of.utcoffset() != timedelta(0)
    ):
        raise FinancialMarketFilingReopenError("as_of must be an aware UTC timestamp")
    source_sidecar_sha256 = archive.digest_for(asset_code)
    sidecar_body = _read_archive_file(
        archive.root,
        Path("issuers", asset_code, f"{asset_code}.source.json"),
        label="issuer source sidecar",
        expected_sha256=source_sidecar_sha256,
        maximum_bytes=1024 * 1024,
    )
    sidecar = _read_json(sidecar_body, label="issuer source sidecar")
    if (
        sidecar.get("asset") != asset_code
        or sidecar.get("status") != "public_original_retained_identity_checked"
        or sidecar.get("review_applied") is not False
        or _integer(sidecar.get("account_provider_requests"), label="provider request count") != 0
        or _integer(sidecar.get("production_writes"), label="production write count") != 0
    ):
        raise FinancialMarketFilingReopenError("issuer sidecar status or scope is not eligible")
    period_end = _date(sidecar.get("period"), label="issuer report period")
    if period_end.month != 9 or period_end.day != 30:
        raise FinancialMarketFilingReopenError(
            "only a Q3 reporting period ending on September 30 is supported"
        )
    if expected_period_end is not None and period_end != expected_period_end:
        raise FinancialMarketFilingReopenError(
            "issuer report period differs from the requested period"
        )
    issuer_index_read_at = _utc_datetime(
        sidecar.get("issuer_index_read_at"), label="issuer listing read clock"
    )
    pdf_first_seen_at = _utc_datetime(
        sidecar.get("pdf_first_seen_at"), label="issuer PDF first-seen clock"
    )
    known_at = max(issuer_index_read_at, pdf_first_seen_at)
    if as_of is not None and known_at > as_of.astimezone(UTC):
        raise FinancialMarketFilingReopenError(
            "issuer filing was not known by the requested cutoff"
        )

    first_hashes = _page_hashes(sidecar.get("first_page_hashes"), label="first listing pass")
    second_hashes = _page_hashes(sidecar.get("page_hashes"), label="second listing pass")
    if len(first_hashes) != len(second_hashes):
        raise FinancialMarketFilingReopenError("listing passes have different page counts")
    first_count, first_entries = _read_listing_pass(
        archive,
        asset_code=asset_code,
        hashes=first_hashes,
    )
    second_count, second_entries = _read_listing_pass(
        archive,
        asset_code=asset_code,
        hashes=second_hashes,
    )
    if (
        first_count != second_count
        or first_entries != second_entries
        or _integer(sidecar.get("total_announcements"), label="listing total") != second_count
    ):
        raise FinancialMarketFilingReopenError("two complete SZSE listing passes disagree")
    entry_payloads = tuple(entry.to_manifest_payload() for entry in second_entries)
    expected_v1 = source_manifest_sha256(
        asset_code=asset_code,
        start_on=archive.start_on,
        end_on=archive.end_on,
        announcement_count=second_count,
        entries=entry_payloads,
        page_body_sha256=second_hashes,
    )
    expected_v2 = coverage_manifest_sha256(
        asset_code=asset_code,
        start_on=archive.start_on,
        end_on=archive.end_on,
        announcement_count=second_count,
        entries=entry_payloads,
        first_pass_page_body_sha256=first_hashes,
        second_pass_page_body_sha256=second_hashes,
    )
    if (
        _sha256_text(sidecar.get("listing_manifest_sha256"), label="listing manifest digest")
        != expected_v1
        or _sha256_text(sidecar.get("coverage_manifest_sha256"), label="coverage manifest digest")
        != expected_v2
    ):
        raise FinancialMarketFilingReopenError(
            "reopened listing differs from its retained manifests"
        )

    selected = _select_quarterly_report(entries=second_entries, period_end=period_end)
    matches = _list(sidecar.get("matches"), label="selected listing match")
    if len(matches) != 1:
        raise FinancialMarketFilingReopenError("issuer sidecar must identify exactly one report")
    match = _object(matches[0], label="selected listing match")
    document_id = _text(match.get("document_id"), label="selected document id")
    listing_id = _text(match.get("listing_id"), label="selected listing id")
    listing_timestamp = _text(match.get("listing_timestamp"), label="selected listing timestamp")
    published_on = _date(match.get("published_on"), label="selected publication date")
    title = _text(match.get("title"), label="selected listing title")
    source_url = _text(match.get("url"), label="selected official PDF URL")
    if (
        selected.source_document_id != document_id
        or selected.listing_id != listing_id
        or selected.raw_publish_time != listing_timestamp
        or selected.published_on != published_on
        or selected.title != title
        or selected.source_url != source_url
    ):
        raise FinancialMarketFilingReopenError(
            "issuer sidecar does not match the exact official row"
        )

    pdf_sha256 = _sha256_text(sidecar.get("pdf_sha256"), label="selected PDF digest")
    pdf_bytes = _integer(sidecar.get("pdf_bytes"), label="selected PDF byte count")
    expected_pdf_path = f"pdf/{pdf_sha256}.pdf"
    if sidecar.get("pdf_path") != expected_pdf_path:
        raise FinancialMarketFilingReopenError("issuer PDF path differs from its exact digest")
    pdf_body = _read_archive_file(
        archive.root,
        Path("issuers", asset_code, "pdf", f"{pdf_sha256}.pdf"),
        label="original issuer report PDF",
        expected_sha256=pdf_sha256,
    )
    if (
        len(pdf_body) != pdf_bytes
        or not pdf_body.startswith(b"%PDF-")
        or b"%%EOF" not in pdf_body[-1024:]
    ):
        raise FinancialMarketFilingReopenError("issuer report PDF is incomplete")
    issuer_name, separator, report_title = selected.title.partition("：")
    expected_title = f"{period_end.year}年三季度报告"
    if (
        not separator
        or not issuer_name
        or report_title != expected_title
        or any(term in selected.title for term in _CORRECTION_TERMS)
    ):
        raise FinancialMarketFilingReopenError(
            "official listing title is not one exact unrevised Q3 report"
        )
    try:
        _verify_szse_pdf_security_code(
            source_url=selected.source_url,
            source_document_id=selected.source_document_id,
            first_seen_at=pdf_first_seen_at,
            body_sha256=pdf_sha256,
            body=pdf_body,
            expected_security_code=asset_code[:6],
            expected_issuer_name=issuer_name,
        )
        first_page_text = _extract_first_page_text(pdf_body)
    except (OSError, TypeError, ValueError) as error:
        raise FinancialMarketFilingReopenError(
            "issuer report PDF identity cannot be reopened"
        ) from error
    normalized_first_page = _normalize_document_text(first_page_text)
    normalized_issuer_name = _normalize_document_text(issuer_name)
    accepted_report_titles = (
        _normalize_document_text(expected_title),
        _normalize_document_text(f"{period_end.year}年第三季度报告"),
    )
    if normalized_issuer_name not in normalized_first_page or not any(
        title_text in normalized_first_page for title_text in accepted_report_titles
    ):
        raise FinancialMarketFilingReopenError("issuer PDF cover differs from its listed Q3 report")

    filing = MarketFiling(
        asset_code=asset_code,
        period_end=period_end,
        period_type=FinancialPeriodType.QUARTERLY,
        exchange=MarketExchange.SZSE.value,
        notice_date=selected.published_on,
        announcement_id=str(selected.announcement_id),
        szse_listing=selected,
        listing_sha256=expected_v2,
        document_sha256=pdf_sha256,
        known_at=known_at,
    )
    return ReopenedMarketFiling(
        filing=filing,
        listing_id=selected.listing_id,
        source_document_id=selected.source_document_id,
        title=selected.title,
        raw_publish_time=selected.raw_publish_time,
        first_pass_page_sha256=first_hashes,
        second_pass_page_sha256=second_hashes,
        source_sidecar_sha256=source_sidecar_sha256,
    )


def _page_hashes(value: object, *, label: str) -> tuple[str, ...]:
    """Narrow an ordered non-empty tuple of retained page-body hashes."""

    values = _list(value, label=label)
    result = tuple(_sha256_text(item, label=f"{label} page digest") for item in values)
    if not result or len(result) > 200:
        raise FinancialMarketFilingReopenError(f"{label} page count is invalid")
    return result


def _read_listing_pass(
    archive: AcceptedSzseArchive,
    *,
    asset_code: str,
    hashes: tuple[str, ...],
) -> tuple[int, tuple[SecurityDisclosureListingEntry, ...]]:
    """Reopen every original page in one complete SZSE listing pass."""

    entries: list[SecurityDisclosureListingEntry] = []
    total: int | None = None
    for page_index, digest in enumerate(hashes):
        body = _read_archive_file(
            archive.root,
            Path("issuers", asset_code, "listing-pages", f"{digest}.json"),
            label="original SZSE listing page",
            expected_sha256=digest,
            maximum_bytes=2 * 1024 * 1024,
        )
        payload = _read_json(body, label="original SZSE listing page")
        page_total = _integer(payload.get("announceCount"), label="SZSE listing total")
        raw_rows = _list(payload.get("data"), label="SZSE listing rows")
        if not 0 <= page_total <= 10_000:
            raise FinancialMarketFilingReopenError("SZSE listing total is outside its limit")
        if total is not None and page_total != total:
            raise FinancialMarketFilingReopenError("SZSE listing total changed during paging")
        total = page_total
        expected_pages = max(1, (page_total + 49) // 50)
        expected_rows = min(50, max(0, page_total - page_index * 50))
        if len(hashes) != expected_pages or len(raw_rows) != expected_rows:
            raise FinancialMarketFilingReopenError("SZSE listing page is incomplete")
        for raw_row in raw_rows:
            entry = _entry_from_official_json(
                raw_row,
                security_code=asset_code[:6],
                start_on=archive.start_on,
                end_on=archive.end_on,
            )
            entries.append(entry)
    resolved_total = total if total is not None else -1
    if (
        resolved_total < 0
        or len(entries) != resolved_total
        or len({entry.listing_id for entry in entries}) != resolved_total
        or len({entry.announcement_id for entry in entries}) != resolved_total
        or len({entry.source_document_id for entry in entries}) != resolved_total
    ):
        raise FinancialMarketFilingReopenError(
            "SZSE listing pass has duplicate or missing identities"
        )
    return resolved_total, tuple(entries)


def _select_quarterly_report(
    *,
    entries: tuple[SecurityDisclosureListingEntry, ...],
    period_end: date,
) -> SecurityDisclosureListingEntry:
    """Require exactly one unrevised Q3 report in both complete listing passes."""

    report_marker = f"{period_end.year}年"
    candidates = tuple(
        entry for entry in entries if report_marker in entry.title and "三季度报告" in entry.title
    )
    if len(candidates) != 1:
        raise FinancialMarketFilingReopenError("issuer listing has missing or ambiguous Q3 reports")
    selected = candidates[0]
    if any(term in selected.title for term in _CORRECTION_TERMS):
        raise FinancialMarketFilingReopenError("issuer listing contains a corrected Q3 report")
    return selected


def _extract_first_page_text(body: bytes) -> str:
    """Extract one exact PDF cover using the repository's strict pypdf boundary."""

    _configure_django_settings()
    from apps.data_center.infrastructure.official_szse_pdf_capture import _pdf_parser

    reader_type, read_error_type = _pdf_parser()
    try:
        reader = reader_type(BytesIO(body), strict=True)
        if not reader.pages or len(reader.pages) > 100:
            raise FinancialMarketFilingReopenError("issuer report page count is invalid")
        text = reader.pages[0].extract_text()
    except FinancialMarketFilingReopenError:
        raise
    except (OSError, TypeError, ValueError, KeyError, read_error_type) as error:
        raise FinancialMarketFilingReopenError("issuer report cover cannot be parsed") from error
    if type(text) is not str or not text.strip():
        raise FinancialMarketFilingReopenError("issuer report cover has no readable text")
    return text


def _normalize_document_text(value: str) -> str:
    """Remove layout whitespace and punctuation while preserving Chinese title words."""

    return re.sub(r"[\s:：，。,.、；;（）()\[\]【】]", "", value)


def _main() -> int:
    """Verify the default accepted SZSE original set and print only a safe summary."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-root", type=Path, default=_DEFAULT_ARCHIVE_ROOT)
    parser.add_argument("--acceptance-path", type=Path, default=_DEFAULT_ACCEPTANCE_PATH)
    parser.add_argument("--asset-code", action="append", dest="asset_codes")
    parser.add_argument("--period-end", type=date.fromisoformat, default=date(2026, 9, 30))
    args = parser.parse_args()
    try:
        codes = tuple(args.asset_codes) if args.asset_codes else None
        reopened = reopen_financial_market_filings(
            archive_root=args.archive_root,
            acceptance_path=args.acceptance_path,
            asset_codes=codes,
            expected_period_end=args.period_end,
        )
    except FinancialMarketFilingReopenError as error:
        print(f"reopen blocked: {error}", file=sys.stderr)
        return 2
    summary = {
        "schema": "financial-market-filing-reopen.v1",
        "filing_count": len(reopened),
        "exchange": MarketExchange.SZSE.value,
        "period_end": args.period_end.isoformat(),
        "double_passed": all(
            item.first_pass_page_sha256 and item.second_pass_page_sha256 for item in reopened
        ),
        "exact_pdf_reopened": len({item.source_document_id for item in reopened}) == len(reopened),
        "production_writes": 0,
        "external_requests": 0,
    }
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
