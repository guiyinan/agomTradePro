"""Capture exact public SZSE disclosure bytes without inventing publication clocks."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import requests
from django.utils import timezone

from apps.data_center.domain.security_disclosure_event import (
    SecurityDisclosureEventType,
    SzseDistributionTerms,
)
from apps.data_center.domain.szse_rights_terms import SzseRightsCompletionTerms
from apps.data_center.infrastructure.official_szse_rights_terms import (
    extract_szse_rights_completion_terms,
    extract_szse_rights_offering_terms,
)
from core.exceptions import DataFetchError
from shared.numeric import safe_float

if TYPE_CHECKING:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

_PATH = re.compile(
    r"^/(?:download/)?disc/disk[0-9]+/finalpage/[0-9]{4}-[0-9]{2}-[0-9]{2}/"
    r"(?P<document_id>[0-9a-fA-F-]{36})\.PDF$"
)
_MAX_BODY_BYTES = 16 * 1024 * 1024
_HEADER_SECURITY_CODE = re.compile(r"(?:证券|股票)代码\s*[:：]\s*([0-9]{6})")
_CHINESE_DATE = r"([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日"
_RECORD_DATE = re.compile(r"股权登记日为\s*[:：]\s*" + _CHINESE_DATE)
_EX_DATE = re.compile(r"(?:除权日（除息日）|除权除息日)为\s*[:：]\s*" + _CHINESE_DATE)
_PAYMENT_DATE = re.compile(r"现金红利将于\s*" + _CHINESE_DATE)
_CASH_PER_TEN = re.compile(
    r"每\s*10\s*股\s*派(?:发)?现金(?:红利|股利)\s*([0-9]+(?:\.[0-9]+)?)\s*元"
)
_CASH_PER_TEN_POSTFIX = re.compile(
    r"每\s*10\s*股\s*派(?:发)?\s*([0-9]+(?:\.[0-9]+)?)\s*元\s*(?:人民币\s*)?现金"
)
_SHARES_PER_TEN = re.compile(r"每\s*10\s*股\s*转增\s*([0-9]+(?:\.[0-9]+)?)\s*股")
_BONUS_SHARES_PER_TEN = re.compile(
    r"每\s*10\s*股\s*(?:派送|送)\s*红股\s*([0-9]+(?:\.[0-9]+)?)\s*股"
)
_SHARE_DELIVERY_DATE = re.compile(
    r"(?:新增股份|转增股份|红股)(?:到账|登记到账|交付)日(?:为)?\s*[:：]\s*" + _CHINESE_DATE
)
_SHARE_DIRECT_CREDIT_DATE = re.compile(
    r"(?:本次)?(?:转增股份|新增股份|红股)将于\s*"
    + _CHINESE_DATE
    + r"\s*直接记入股东(?:的)?证券账户"
)
_SHARE_SELLABLE_DATE = re.compile(
    r"(?:新增(?:可流通)?股份|转增股份|红股)(?:上市流通|上市交易|可售|上市)日(?:为)?\s*[:：]\s*"
    + _CHINESE_DATE
)
# The exchange lists both word orders for the same investor-relations form.
_INVESTOR_RECORD_TITLES = frozenset({"投资者关系活动记录表", "投资者活动关系记录表"})
_DISCLOSURE_TITLE_SUFFIXES = (
    "公告（更正后）",
    "更正公告",
    "公告",
    "法律意见书",
    "法律意见",
    "通知",
)
_LOGGER = logging.getLogger(__name__)


class OfficialDisclosureCaptureError(DataFetchError):
    """The official disclosure URL or returned PDF cannot be trusted."""

    default_message = "交易所公告原文无法核验。"
    default_code = "OFFICIAL_DISCLOSURE_CAPTURE_INVALID"


def _pdf_parser() -> tuple[type[PdfReader], type[PdfReadError]]:
    """Load the required parser only when qualifying PDF text, failing closed."""

    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as exc:
        raise OfficialDisclosureCaptureError("SZSE PDF parser dependency is unavailable") from exc
    return PdfReader, PdfReadError


@dataclass(frozen=True, slots=True)
class CapturedOfficialSzsePdf:
    """Verified body and capture clock; the URL date is not a publication timestamp."""

    source_url: str
    source_document_id: str
    first_seen_at: datetime
    body_sha256: str
    body: bytes


def capture_official_szse_pdf(source_url: str) -> CapturedOfficialSzsePdf:
    """Fetch an exact official PDF with a bounded response and no redirect."""

    if type(source_url) is not str:
        raise OfficialDisclosureCaptureError("SZSE PDF URL is invalid")
    try:
        parsed = urlsplit(source_url)
        port = parsed.port
    except ValueError as exc:
        raise OfficialDisclosureCaptureError("SZSE PDF URL is malformed") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname != "disc.static.szse.cn"
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise OfficialDisclosureCaptureError("unapproved SZSE PDF URL")
    match = _PATH.fullmatch(parsed.path)
    if match is None:
        raise OfficialDisclosureCaptureError("SZSE PDF path is not source-native")
    try:
        document_id = str(UUID(match.group("document_id")))
    except ValueError as exc:
        raise OfficialDisclosureCaptureError("SZSE document identity is invalid") from exc
    try:
        response = requests.get(
            source_url,
            timeout=(5, 20),
            allow_redirects=False,
            stream=True,
            headers={"Accept": "application/pdf"},
        )
    except requests.RequestException as exc:
        raise OfficialDisclosureCaptureError("SZSE PDF request failed") from exc
    try:
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
        chunks: list[bytes] = []
        size = 0
        if response.status_code == 200 and content_type == "application/pdf":
            for chunk in response.iter_content(chunk_size=65536):
                size += len(chunk)
                if size > _MAX_BODY_BYTES:
                    raise OfficialDisclosureCaptureError("SZSE PDF exceeds size limit")
                chunks.append(chunk)
        body = b"".join(chunks)
        first_seen_at = timezone.now()
    except requests.RequestException as exc:
        raise OfficialDisclosureCaptureError("SZSE PDF body read failed") from exc
    finally:
        response.close()
    if (
        response.status_code != 200
        or content_type != "application/pdf"
        or type(body) is not bytes
        or len(body) < 8
        or len(body) > _MAX_BODY_BYTES
        or not body.startswith(b"%PDF-")
        or b"%%EOF" not in body[-1024:]
    ):
        raise OfficialDisclosureCaptureError("SZSE response is not a complete PDF")
    return CapturedOfficialSzsePdf(
        source_url=source_url,
        source_document_id=document_id,
        first_seen_at=first_seen_at,
        body_sha256=hashlib.sha256(body).hexdigest(),
        body=body,
    )


def verify_szse_pdf_security_code(
    capture: CapturedOfficialSzsePdf,
    expected_security_code: str,
    *,
    expected_issuer_name: str | None = None,
) -> str:
    """Confirm the exact security from a code or first-page issuer identity."""

    if type(expected_security_code) is not str or not re.fullmatch(
        r"[0-9]{6}", expected_security_code
    ):
        raise OfficialDisclosureCaptureError("expected security code is invalid")
    if hashlib.sha256(capture.body).hexdigest() != capture.body_sha256:
        raise OfficialDisclosureCaptureError("PDF body hash mismatch")
    reader_type, read_error_type = _pdf_parser()
    try:
        reader = reader_type(BytesIO(capture.body), strict=True)
        if not reader.pages or len(reader.pages) > 100:
            raise OfficialDisclosureCaptureError("SZSE PDF page count is invalid")
        header = reader.pages[0].extract_text()
    except OfficialDisclosureCaptureError:
        raise
    except (OSError, TypeError, ValueError, KeyError, read_error_type) as exc:
        raise OfficialDisclosureCaptureError("SZSE PDF text cannot be verified") from exc
    if type(header) is not str:
        raise OfficialDisclosureCaptureError("SZSE PDF text cannot be verified")
    codes = set(_HEADER_SECURITY_CODE.findall(header))
    if codes:
        if codes != {expected_security_code}:
            raise OfficialDisclosureCaptureError("SZSE PDF security code does not match")
    elif (
        type(expected_issuer_name) is not str
        or not expected_issuer_name
        or expected_issuer_name != expected_issuer_name.strip()
        or expected_issuer_name not in header
    ):
        raise OfficialDisclosureCaptureError("SZSE PDF security code does not match")
    return expected_security_code


def _normalized_title(value: str) -> str:
    """Remove source-format punctuation while preserving title wording."""

    return re.sub(r"[\s:：，、；;（）()\[\]【】]", "", value)


def _pdf_title_candidates(first_page: str) -> tuple[str, ...]:
    """Return explicit first-page title lines and their wrapped-line combinations."""

    lines = tuple(line.strip() for line in first_page.splitlines() if line.strip())
    candidates: list[str] = []
    for index, line in enumerate(lines[:40]):
        if "公告编号" in line or not line.endswith(_DISCLOSURE_TITLE_SUFFIXES):
            continue
        candidates.append(line)
        if index > 0:
            preceding = lines[index - 1]
            if (
                len(preceding) <= 100
                and not _HEADER_SECURITY_CODE.search(preceding)
                and "公司名称" not in preceding
            ):
                candidates.append(f"{preceding}{line}")
    return tuple(dict.fromkeys(candidates))


def _title_matching_listing(candidates: tuple[str, ...], expected_listing_title: str) -> str | None:
    """Select a readable PDF title only when it overlaps the exact listed title."""

    listed_title = expected_listing_title.split("：", 1)[-1]
    listed_normalized = _normalized_title(listed_title)
    matches = tuple(
        candidate
        for candidate in candidates
        if len(_normalized_title(candidate)) >= 8
        and (
            _normalized_title(candidate) in listed_normalized
            or listed_normalized in _normalized_title(candidate)
            or _legal_opinion_title_match(candidate, listed_title)
            or _ownership_ratio_title_match(candidate, listed_title)
        )
    )
    if not matches:
        return None
    shortest_length = min(len(_normalized_title(candidate)) for candidate in matches)
    shortest = tuple(
        candidate for candidate in matches if len(_normalized_title(candidate)) == shortest_length
    )
    return shortest[0] if len({_normalized_title(value) for value in shortest}) == 1 else None


def _legal_opinion_title_match(candidate: str, listed_title: str) -> bool:
    """Allow only the source's optional particle and final-book-word variation."""

    if "法律意见" not in candidate or "法律意见" not in listed_title:
        return False
    candidate_meeting = (
        _normalized_title(candidate).replace("法律意见书", "").replace("法律意见", "")
    )
    listed_meeting = (
        _normalized_title(listed_title).replace("法律意见书", "").replace("法律意见", "")
    )
    return candidate_meeting.removesuffix("的") == listed_meeting.removesuffix("的")


def _ownership_ratio_title_match(candidate: str, listed_title: str) -> bool:
    """Match only the same explicitly reported passive 1%/5% ratio notice."""

    candidate_normalized = _normalized_title(candidate)
    listed_normalized = _normalized_title(listed_title)
    if (
        "持股比例" not in listed_normalized
        or "被动触及" not in listed_normalized
        or "被动触及" not in candidate_normalized
    ):
        return False
    candidate_percentages = set(re.findall(r"[0-9]+(?:\.[0-9]+)?%", candidate_normalized))
    listed_percentages = set(re.findall(r"[0-9]+(?:\.[0-9]+)?%", listed_normalized))
    if not candidate_percentages or candidate_percentages != listed_percentages:
        return False
    candidate_start = candidate_normalized.index("被动触及")
    listed_start = listed_normalized.index("被动触及")
    candidate_core = candidate_normalized[candidate_start:].replace("提示性", "")
    listed_core = listed_normalized[listed_start:]
    return candidate_core == listed_core


def _known_non_distribution_title(
    title: str, body_text: str, expected_listing_title: str | None
) -> SecurityDisclosureEventType | None:
    """Classify only bounded source themes with matching body-level terms."""

    if (
        title.endswith(("法律意见书", "法律意见"))
        and "法律意见" in body_text
        and ("股东会" in title or "股东会" in body_text)
    ):
        return SecurityDisclosureEventType.OTHER
    if title.endswith("股东会决议公告") and "股东会" in body_text and "决议" in body_text:
        return SecurityDisclosureEventType.OTHER
    if "现金管理" in title and "现金管理" in body_text and "理财产品" in body_text:
        return SecurityDisclosureEventType.OTHER
    if "担保" in title and "担保" in body_text and "进展公告" in title:
        return SecurityDisclosureEventType.OTHER
    if (
        ("辞任" in title or "辞职" in title)
        and ("董事会秘书" in title or "财务总监" in title)
        and ("辞任" in body_text or "辞职" in body_text)
        and "董事会秘书" in body_text
    ):
        return SecurityDisclosureEventType.OTHER
    if (
        expected_listing_title is not None
        and "持股比例" in expected_listing_title
        and _ownership_ratio_title_match(title, expected_listing_title.split("：", 1)[-1])
        and "被动触及" in body_text
        and all(
            percentage in body_text
            for percentage in set(re.findall(r"[0-9]+(?:\.[0-9]+)?%", expected_listing_title))
        )
        and "权益分派" in body_text
        and "总股本" in body_text
        and "不触及要约收购" in body_text
        and "不会导致公司控制权发生变更" in body_text
    ):
        return SecurityDisclosureEventType.OTHER
    return None


def _classify_investor_record(
    first_page: str,
    text: str,
    *,
    issuer: str,
    security_code: str,
    document_id: str,
) -> tuple[str, SecurityDisclosureEventType]:
    """Bind an exact form heading and security header without general title matching."""
    lines = tuple(line.strip() for line in first_page.splitlines() if line.strip())
    headings = [line for line in lines[:40] if re.sub(r"\s+", "", line) in _INVESTOR_RECORD_TITLES]
    if len(headings) != 1:
        raise OfficialDisclosureCaptureError("SZSE PDF title does not match its listing row")
    names = re.findall(r"(?:证券|股票)简称\s*[:：]\s*(\S+)", first_page)
    if set(names) != {issuer} or set(_HEADER_SECURITY_CODE.findall(first_page)) != {security_code}:
        raise OfficialDisclosureCaptureError("SZSE investor record identity does not match")
    header = re.sub(r"\s+", "", first_page)
    body = re.sub(r"\s+", "", text)
    if (
        "投资者关系活动类别" in header
        and "活动参与人员" in header
        and "权益分派实施" not in body
        and "配股发行" not in body
        and not _pdf_title_candidates(first_page)
    ):
        return headings[0], SecurityDisclosureEventType.OTHER
    _LOGGER.warning("SZSE investor record is ambiguous; source_document_id=%s", document_id)
    return headings[0], SecurityDisclosureEventType.UNKNOWN


def classify_szse_pdf_disclosure(
    capture: CapturedOfficialSzsePdf,
    expected_security_code: str,
    *,
    expected_issuer_name: str | None = None,
    expected_listing_title: str | None = None,
) -> tuple[str, SecurityDisclosureEventType]:
    """Classify verified first-page titles; preserve readable ambiguity as UNKNOWN."""

    if expected_issuer_name is None:
        verify_szse_pdf_security_code(capture, expected_security_code)
    else:
        verify_szse_pdf_security_code(
            capture,
            expected_security_code,
            expected_issuer_name=expected_issuer_name,
        )
    reader_type, read_error_type = _pdf_parser()
    try:
        reader = reader_type(BytesIO(capture.body), strict=True)
        pages = tuple(page.extract_text() for page in reader.pages)
    except (OSError, TypeError, ValueError, KeyError, read_error_type) as exc:
        raise OfficialDisclosureCaptureError("SZSE PDF text cannot be classified") from exc
    if any(type(page) is not str for page in pages):
        raise OfficialDisclosureCaptureError("SZSE PDF page text is unavailable")
    text = "\n".join(pages)
    if not text.strip():
        raise OfficialDisclosureCaptureError("SZSE PDF body text is unavailable")
    candidates = _pdf_title_candidates(pages[0])
    title = candidates[0] if candidates else "unclassified official SZSE document"
    if expected_listing_title is not None:
        if type(expected_listing_title) is not str or not expected_listing_title.strip():
            raise OfficialDisclosureCaptureError("SZSE listing title is invalid")
        issuer, _, listed = expected_listing_title.partition("：")
        if re.sub(r"\s+", "", listed) in _INVESTOR_RECORD_TITLES:
            if not issuer or issuer != expected_issuer_name:
                raise OfficialDisclosureCaptureError("SZSE investor record identity does not match")
            return _classify_investor_record(
                pages[0],
                text,
                issuer=issuer,
                security_code=expected_security_code,
                document_id=capture.source_document_id,
            )
        matching_title = _title_matching_listing(candidates, expected_listing_title)
        if matching_title is None:
            raise OfficialDisclosureCaptureError("SZSE PDF title does not match its listing row")
        title = matching_title
    if len(title) > 120:
        _LOGGER.warning(
            "SZSE PDF disclosure title is ambiguous; source_document_id=%s",
            capture.source_document_id,
        )
        return title[:120], SecurityDisclosureEventType.UNKNOWN
    if "权益分派实施的更正公告" in title:
        return title, SecurityDisclosureEventType.CORRECTION_NOTICE
    if "权益分派实施公告" not in title:
        if (
            title.endswith("配股发行结果公告")
            and extract_szse_rights_completion_terms(
                text, source_security_code=expected_security_code
            )
            is not None
        ) or (
            title.endswith("配股发行公告")
            and extract_szse_rights_offering_terms(
                text, source_security_code=expected_security_code
            )
            is not None
        ):
            return title, SecurityDisclosureEventType.RIGHTS_ISSUE
        known_type = _known_non_distribution_title(title, text, expected_listing_title)
        if known_type is not None:
            return title, known_type
        _LOGGER.warning(
            "SZSE PDF disclosure classification is ambiguous; source_document_id=%s",
            capture.source_document_id,
        )
        return title, SecurityDisclosureEventType.UNKNOWN
    cash = any(
        pattern.search(text) is not None for pattern in (_CASH_PER_TEN, _CASH_PER_TEN_POSTFIX)
    )
    capital_transfer = _SHARES_PER_TEN.search(text) is not None
    bonus_shares = _BONUS_SHARES_PER_TEN.search(text) is not None
    shares = capital_transfer or bonus_shares
    if cash == shares or (capital_transfer and bonus_shares):
        _LOGGER.warning(
            "SZSE PDF disclosure classification is ambiguous; source_document_id=%s",
            capture.source_document_id,
        )
        return title, SecurityDisclosureEventType.UNKNOWN
    return (
        title,
        (
            SecurityDisclosureEventType.CASH_DIVIDEND
            if cash
            else SecurityDisclosureEventType.STOCK_DIVIDEND
        ),
    )


def extract_szse_rights_completion(
    capture: CapturedOfficialSzsePdf,
    expected_security_code: str,
) -> SzseRightsCompletionTerms | None:
    """Read confirmed rights-result facts from an exact security-bound original PDF."""
    verify_szse_pdf_security_code(capture, expected_security_code)
    reader_type, read_error_type = _pdf_parser()
    try:
        text = "\n".join(page.extract_text() for page in reader_type(BytesIO(capture.body)).pages)
    except (OSError, TypeError, ValueError, KeyError, read_error_type) as exc:
        raise OfficialDisclosureCaptureError("SZSE rights result cannot be read") from exc
    return extract_szse_rights_completion_terms(text, source_security_code=expected_security_code)


def extract_szse_distribution_dates(
    capture: CapturedOfficialSzsePdf, expected_security_code: str
) -> tuple[date | None, date | None]:
    """Retain date-only record/ex clocks only when the PDF states them unambiguously."""

    verify_szse_pdf_security_code(capture, expected_security_code)
    reader_type, read_error_type = _pdf_parser()
    try:
        text = "\n".join(page.extract_text() for page in reader_type(BytesIO(capture.body)).pages)
    except (OSError, TypeError, ValueError, KeyError, read_error_type) as exc:
        raise OfficialDisclosureCaptureError("SZSE PDF dates cannot be read") from exc

    def unique_date(pattern: re.Pattern[str]) -> date | None:
        values = set(pattern.findall(text))
        if len(values) != 1:
            return None
        try:
            return date(*(int(part) for part in next(iter(values))))
        except ValueError:
            return None

    return unique_date(_RECORD_DATE), unique_date(_EX_DATE)


def _unique_disclosed_share_date(text: str, patterns: tuple[re.Pattern[str], ...]) -> date | None:
    """Keep an explicit source date unknown when missing, conflicting or invalid."""
    values: set[date] = set()
    for pattern in patterns:
        for parts in pattern.findall(text):
            try:
                values.add(date(*(int(part) for part in parts)))
            except ValueError:
                return None
    return next(iter(values)) if len(values) == 1 else None


def _declared_share_tax_treatment(text: str, *, is_capital_transfer: bool) -> str | None:
    """Read an issuer's tax declaration without assigning legal or holder applicability."""
    if not is_capital_transfer:
        return (
            "deferred_withholding"
            if "暂不扣缴个人所得税" in text and "待个人转让股票时" in text
            else None
        )
    compact = re.sub(r"\s+", "", text)
    origin = re.compile(
        r"本次[^。；;]{0,60}资本公积(?:金)?(?:的)?来源(?:于|为)"
        r"(?:本公司|公司)?(?:股票发行溢价|股票溢价发行|股本溢价)"
        r"(?:收入)?(?:所形成|形成)?(?:的)?资本公积(?:金)?"
    )
    for sentence in re.split(r"[。；;]", compact):
        if origin.search(sentence) is None or "不涉及扣税情形" not in sentence:
            continue
        if re.search(r"(?:并非|不是|不能认定为|并不属于)[^。；;]{0,90}来源", sentence):
            continue
        if re.search(r"(?:并非|不是|不能认定为|并不属于)[^。；;]{0,12}不涉及扣税情形", sentence):
            continue
        return "not_applicable"
    return None


def extract_szse_distribution_terms(
    capture: CapturedOfficialSzsePdf, expected_security_code: str
) -> SzseDistributionTerms | None:
    """Extract only exact, unambiguous terms from one verified implementation notice."""

    _, event_type = classify_szse_pdf_disclosure(capture, expected_security_code)
    record_date, ex_date = extract_szse_distribution_dates(capture, expected_security_code)
    if (
        event_type
        not in (
            SecurityDisclosureEventType.CASH_DIVIDEND,
            SecurityDisclosureEventType.STOCK_DIVIDEND,
        )
        or record_date is None
        or ex_date is None
    ):
        return None
    reader_type, read_error_type = _pdf_parser()
    try:
        text = "\n".join(page.extract_text() for page in reader_type(BytesIO(capture.body)).pages)
    except (OSError, TypeError, ValueError, KeyError, read_error_type) as exc:
        raise OfficialDisclosureCaptureError("SZSE PDF economic terms cannot be read") from exc

    def unique_amount(patterns: tuple[re.Pattern[str], ...]) -> Decimal | None:
        """Require all supported gross spellings to agree as exact positive Decimals."""
        values: set[Decimal] = set()
        for pattern in patterns:
            for raw in pattern.findall(text):
                if safe_float(raw) is None:
                    return None
                amount = Decimal(raw)
                if not amount.is_finite() or amount <= 0:
                    return None
                values.add(amount)
        if len(values) != 1:
            return None
        return next(iter(values))

    cash_per_ten = unique_amount((_CASH_PER_TEN, _CASH_PER_TEN_POSTFIX))
    shares_per_ten = unique_amount((_SHARES_PER_TEN, _BONUS_SHARES_PER_TEN))
    if event_type is SecurityDisclosureEventType.CASH_DIVIDEND:
        payment_matches = set(_PAYMENT_DATE.findall(text))
        if cash_per_ten is None or shares_per_ten is not None or len(payment_matches) != 1:
            return None
        try:
            payment_date = date(*(int(part) for part in next(iter(payment_matches))))
        except ValueError:
            return None
        tax_treatment = (
            "deferred_withholding"
            if "暂不扣缴个人所得税" in text and "待个人转让股票时" in text
            else None
        )
        return SzseDistributionTerms(
            record_date=record_date,
            ex_date=ex_date,
            payment_date=payment_date,
            cash_per_ten=cash_per_ten,
            shares_per_ten=None,
            tax_treatment=tax_treatment,
        )
    if shares_per_ten is None or cash_per_ten is not None:
        return None
    delivery = _unique_disclosed_share_date(text, (_SHARE_DELIVERY_DATE, _SHARE_DIRECT_CREDIT_DATE))
    sellable = _unique_disclosed_share_date(text, (_SHARE_SELLABLE_DATE,))
    if (
        (delivery is not None and delivery < ex_date)
        or (sellable is not None and sellable < ex_date)
        or (delivery is not None and sellable is not None and sellable < delivery)
    ):
        return None
    return SzseDistributionTerms(
        record_date=record_date,
        ex_date=ex_date,
        payment_date=None,
        cash_per_ten=None,
        shares_per_ten=shares_per_ten,
        tax_treatment=_declared_share_tax_treatment(
            text, is_capital_transfer=_SHARES_PER_TEN.search(text) is not None
        ),
        share_delivery_date=delivery,
        share_sellable_date=sellable,
    )


class OfficialSzsePdfBodyStore:
    """Retain public PDF bytes by content hash with atomic first-writer semantics."""

    def __init__(self, root: Path) -> None:
        """Bind a caller-configured artifact directory."""

        if not isinstance(root, Path):
            raise OfficialDisclosureCaptureError("PDF store root must be a Path")
        root.mkdir(parents=True, exist_ok=True)
        self._root = root.resolve(strict=True)

    def retain(self, capture: CapturedOfficialSzsePdf) -> Path:
        """Store exact bytes once and reject a mismatching existing artifact."""

        if hashlib.sha256(capture.body).hexdigest() != capture.body_sha256:
            raise OfficialDisclosureCaptureError("PDF body hash mismatch")
        target = self._root / f"{capture.body_sha256}.pdf"
        temporary = self._root / f".{uuid4().hex}.partial"
        try:
            with temporary.open("xb") as stream:
                stream.write(capture.body)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass
        except OSError as exc:
            raise OfficialDisclosureCaptureError("PDF body retention failed") from exc
        finally:
            temporary.unlink(missing_ok=True)
        if (
            not target.is_file()
            or hashlib.sha256(target.read_bytes()).hexdigest() != capture.body_sha256
        ):
            raise OfficialDisclosureCaptureError("retained PDF failed integrity check")
        return target

    def read(self, body_sha256: str) -> bytes:
        """Read one stored body only after validating its exact hash."""

        if not re.fullmatch(r"[0-9a-f]{64}", body_sha256):
            raise OfficialDisclosureCaptureError("PDF body hash is invalid")
        target = self._root / f"{body_sha256}.pdf"
        try:
            body = target.read_bytes()
        except OSError as exc:
            raise OfficialDisclosureCaptureError("PDF body is unavailable") from exc
        if hashlib.sha256(body).hexdigest() != body_sha256:
            raise OfficialDisclosureCaptureError("stored PDF body hash mismatch")
        return body
