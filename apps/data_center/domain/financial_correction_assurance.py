"""Pure verification of accounting-correction assurance originals.

A formal special-assurance or terminal PDF clears an amendment hold only when
it is an exact primary announcement in both complete listing passes, its bytes
and extracted text match pinned digests, and its scope/numeric conclusions are
present either in the first document alone or in a referenced second document.
Delay estimates, extension notices, redirects and missing identifiers never
clear a hold.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from apps.data_center.domain.market_time import cn_market_date_from_observation

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SYMBOL = re.compile(r"[0-9]{6}\.(?:SH|SZ)\Z")
_NON_TERMINAL_TITLE = ("延期", "进展", "问询", "提示性", "摘要", "英文")
_CONCLUSION_MARKERS = ("我们认为", "鉴证结论", "专项鉴证结论")
_ASSURANCE_ERROR = "financial_assurance_unverified"


def _require(ok: bool, message: str = _ASSURANCE_ERROR) -> None:
    if not ok:
        raise ValueError(message)


def _text(value: object, *, maximum: int = 512) -> str:
    _require(type(value) is str and bool(value) and len(value) <= maximum)
    assert isinstance(value, str)
    _require(value == value.strip() and not any(ord(ch) < 32 for ch in value))
    return value


def _sha(value: object) -> str:
    text = _text(value, maximum=64)
    _require(_SHA256.fullmatch(text) is not None)
    return text


def _aware(value: object) -> datetime:
    _require(type(value) is datetime and value.tzinfo is not None and value.utcoffset() is not None)
    assert isinstance(value, datetime)
    return value.astimezone(UTC)


def _url(value: object) -> str:
    text = _text(value, maximum=4096)
    _require(
        text.startswith("https://") and " " not in text and "#" not in text and "\\" not in text
    )
    _require("@" not in text and not re.search(r"://[^/]+:\d", text))
    return text


def _norm_title(title: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", title))


@dataclass(frozen=True, slots=True)
class AssuranceNotice:
    """One exact official listing row used for assurance identity binding."""

    announcement_id: str
    title: str
    published_on: date
    source_url: str
    sse_file_type: int | None = None

    def __post_init__(self) -> None:
        """Validate exact row fields and canonical HTTPS location."""

        _text(self.announcement_id, maximum=128)
        _text(self.title, maximum=512)
        _require(type(self.published_on) is date)
        _url(self.source_url)
        if self.sse_file_type is not None:
            _require(type(self.sse_file_type) is int and self.sse_file_type in (0, 1))


@dataclass(frozen=True, slots=True)
class AssuranceListingPass:
    """One authenticated complete listing pass in the caller's review window."""

    asset_code: str
    start_on: date
    end_on: date
    request_sha256: str
    completed_at: datetime
    notices: tuple[AssuranceNotice, ...]

    def __post_init__(self) -> None:
        """Validate pass identity, window and typed notice tuple."""

        _require(_SYMBOL.fullmatch(_text(self.asset_code, maximum=16)) is not None)
        _require(type(self.start_on) is date and type(self.end_on) is date)
        _sha(self.request_sha256)
        _aware(self.completed_at)
        _require(
            type(self.notices) is tuple and all(type(r) is AssuranceNotice for r in self.notices)
        )


@dataclass(frozen=True, slots=True)
class AssuranceOriginalDocument:
    """One retained PDF with independently verified text and conclusion spans."""

    notice: AssuranceNotice
    document: bytes = field(repr=False)
    document_sha256: str
    known_at: datetime
    scope_statement: str
    numeric_statement: str
    reference_key: str = ""

    def __post_init__(self) -> None:
        """Bind PDF bytes and exact declared evidence spans for re-verification."""

        _require(type(self.notice) is AssuranceNotice)
        _require(type(self.document) is bytes and self.document.startswith(b"%PDF-"))
        _require(b"%%EOF" in self.document[-1024:])
        _sha(self.document_sha256)
        _require(hashlib.sha256(self.document).hexdigest() == self.document_sha256)
        _aware(self.known_at)
        _require(type(self.scope_statement) is str and type(self.numeric_statement) is str)
        for span in (self.scope_statement, self.numeric_statement):
            if span:
                _require(len(span.strip()) >= 4)
        if self.reference_key:
            _require(self.reference_key in self.identifiers())

    def identifiers(self) -> tuple[str, ...]:
        """Return the exact identifiers a primary PDF may cite for this document."""

        return (
            self.notice.title,
            self.notice.announcement_id,
            self.notice.source_url,
        )


@dataclass(frozen=True, slots=True)
class AccountingCorrectionAssurance:
    """One issuer's verified assurance disposition plus optional second reference."""

    asset_code: str
    document_role: str
    primary: AssuranceOriginalDocument
    supplemental: AssuranceOriginalDocument | None = None
    related_delay_notice: AssuranceNotice | None = None

    def __post_init__(self) -> None:
        """Validate exact asset and typed disposition components."""

        _require(_SYMBOL.fullmatch(_text(self.asset_code, maximum=16)) is not None)
        _require(self.document_role in {"special_assurance", "terminal_conclusion"})
        _require(type(self.primary) is AssuranceOriginalDocument)
        if self.supplemental is not None:
            _require(type(self.supplemental) is AssuranceOriginalDocument)
        if self.related_delay_notice is not None:
            _require(type(self.related_delay_notice) is AssuranceNotice)


@dataclass(frozen=True, slots=True)
class CorrectionAssuranceClearance:
    """Exact listing URLs and PDF hashes that passed assurance verification."""

    cleared_urls: frozenset[str]
    superseded_delay_urls: frozenset[str]
    assurance_document_sha256s: frozenset[str]
    used_second_pdf: bool


def _dual_listed(
    notice: AssuranceNotice,
    exchange: str,
    first: AssuranceListingPass,
    second: AssuranceListingPass,
) -> None:
    _require(type(notice) is AssuranceNotice)
    if exchange == "SSE":
        _require(type(notice.sse_file_type) is int and notice.sse_file_type == 0)
    else:
        _require(exchange == "SZSE" and notice.sse_file_type is None)
    _require(first.start_on <= notice.published_on <= first.end_on)
    _require(sum(1 for row in first.notices if row == notice) == 1)
    _require(sum(1 for row in second.notices if row == notice) == 1)


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _text_for(texts: Mapping[str, str], digest: str) -> str:
    text = texts.get(digest)
    _require(type(text) is str and len(text.strip()) >= 100)
    assert isinstance(text, str)
    return text


def _verify_pdf_original(
    doc: AssuranceOriginalDocument,
    *,
    text: str,
    exchange: str,
    original_url: str,
    original_document_sha256: str,
    cutoff: datetime,
    first: AssuranceListingPass,
    second: AssuranceListingPass,
    is_primary: bool,
) -> None:
    _dual_listed(doc.notice, exchange, first, second)
    _require(doc.notice.source_url != original_url)
    _require(doc.document_sha256 != original_document_sha256)
    _aware(doc.known_at)
    _require(doc.known_at <= cutoff)
    _require(cn_market_date_from_observation(doc.known_at) >= doc.notice.published_on)
    title = _norm_title(doc.notice.title)
    _require(not any(word in title for word in _NON_TERMINAL_TITLE))
    compact = _compact(text)
    if is_primary:
        _require("我们认为" in compact or "鉴证结论" in compact)
        _require("专项鉴证" in title or "会计差错" in compact)
    else:
        _require("专项鉴证" in title or "会计差错" in title or "财务报表" in title)
    _require("专项鉴证" in compact or "会计差错" in compact)
    for span in (doc.scope_statement, doc.numeric_statement):
        if span:
            _require("预计" not in span and "延期" not in span)
            _require(_compact(span) in compact)


def verify_correction_assurances(
    *,
    asset_code: str,
    exchange: str,
    original_announcement_id: str,
    original_url: str,
    original_document_sha256: str,
    period_end: date,
    cutoff: datetime,
    session: date,
    session_close: datetime,
    first: AssuranceListingPass,
    second: AssuranceListingPass,
    items: tuple[AccountingCorrectionAssurance, ...],
    texts: Mapping[str, str],
) -> CorrectionAssuranceClearance:
    """Verify every assurance disposition for one filing or raise to keep hold."""

    _require(type(items) is tuple and isinstance(texts, Mapping))
    _require(exchange in {"SSE", "SZSE"})
    _require(_SYMBOL.fullmatch(_text(asset_code, maximum=16)) is not None)
    if not items:
        return CorrectionAssuranceClearance(frozenset(), frozenset(), frozenset(), False)

    _require(type(first) is AssuranceListingPass and type(second) is AssuranceListingPass)
    cutoff_utc = _aware(cutoff)
    close_utc = _aware(session_close)
    _require(first.completed_at.astimezone(UTC) >= close_utc)
    _require(second.completed_at.astimezone(UTC) >= close_utc)
    _require(first.completed_at.astimezone(UTC) <= cutoff_utc)
    _require(second.completed_at.astimezone(UTC) <= cutoff_utc)
    _require(
        first.asset_code == asset_code
        and second.asset_code == asset_code
        and first.request_sha256 != second.request_sha256
        and first.start_on == second.start_on == period_end + timedelta(days=1)
        and first.end_on == second.end_on == session
        and first.notices == second.notices
    )
    _text(original_announcement_id, maximum=128)
    _sha(original_document_sha256)

    seen_urls: set[str] = {original_url}
    seen_shas: set[str] = {original_document_sha256}
    cleared_urls: set[str] = set()
    superseded_delay_urls: set[str] = set()
    used_second = False

    for item in items:
        _require(type(item) is AccountingCorrectionAssurance and item.asset_code == asset_code)
        primary = item.primary
        primary_text = _text_for(texts, primary.document_sha256)
        _verify_pdf_original(
            primary,
            text=primary_text,
            exchange=exchange,
            original_url=original_url,
            original_document_sha256=original_document_sha256,
            cutoff=cutoff_utc,
            first=first,
            second=second,
            is_primary=True,
        )
        role = item.document_role
        norm_primary_title = _norm_title(primary.notice.title)
        if role == "special_assurance":
            _require("专项鉴证" in norm_primary_title)
        else:
            _require(
                "专项鉴证" in norm_primary_title
                or ("会计差错" in norm_primary_title and "更正" in norm_primary_title)
            )
        _require(primary.notice.source_url not in seen_urls)
        _require(primary.document_sha256 not in seen_shas)
        seen_urls.add(primary.notice.source_url)
        seen_shas.add(primary.document_sha256)
        cleared_urls.add(primary.notice.source_url)

        supplemental = item.supplemental
        if supplemental is None:
            _require(bool(primary.scope_statement and primary.numeric_statement))
        else:
            _require(
                not (primary.scope_statement and primary.numeric_statement),
                "second PDF requires missing scope or numeric basis in primary",
            )
            _require(bool(supplemental.reference_key))
            _require(_compact(supplemental.reference_key) in _compact(primary_text))
            _require(bool(supplemental.scope_statement and supplemental.numeric_statement))
            _verify_pdf_original(
                supplemental,
                text=_text_for(texts, supplemental.document_sha256),
                exchange=exchange,
                original_url=original_url,
                original_document_sha256=original_document_sha256,
                cutoff=cutoff_utc,
                first=first,
                second=second,
                is_primary=False,
            )
            _require(supplemental.notice.source_url not in seen_urls)
            _require(supplemental.document_sha256 not in seen_shas)
            seen_urls.add(supplemental.notice.source_url)
            seen_shas.add(supplemental.document_sha256)
            cleared_urls.add(supplemental.notice.source_url)
            used_second = True

        delay = item.related_delay_notice
        if delay is not None:
            _dual_listed(delay, exchange, first, second)
            delay_title = _norm_title(delay.title)
            _require(
                "会计差错" in delay_title and "延期" in delay_title and "专项鉴证" in delay_title
            )
            _require(delay.source_url != original_url and delay.source_url not in seen_urls)
            _require(delay.published_on <= primary.notice.published_on)
            seen_urls.add(delay.source_url)
            superseded_delay_urls.add(delay.source_url)

    return CorrectionAssuranceClearance(
        cleared_urls=frozenset(cleared_urls),
        superseded_delay_urls=frozenset(superseded_delay_urls),
        assurance_document_sha256s=frozenset(seen_shas - {original_document_sha256}),
        used_second_pdf=used_second,
    )


__all__ = [
    "AccountingCorrectionAssurance",
    "AssuranceListingPass",
    "AssuranceNotice",
    "AssuranceOriginalDocument",
    "CorrectionAssuranceClearance",
    "verify_correction_assurances",
]
