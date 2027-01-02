"""Tests for binding verified accounting-correction assurance into the 10-field gate."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest

from apps.data_center.domain.enums import FinancialPeriodType
from apps.data_center.domain.financial_correction_assurance import (
    AccountingCorrectionAssurance,
    AssuranceListingPass,
    AssuranceNotice,
    AssuranceOriginalDocument,
    verify_correction_assurances,
)
from apps.data_center.domain.financial_market_dates import MarketFiling
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.security_disclosure_event import SecurityDisclosureListingEntry
from scripts.review_personal_financial import (
    FinancialAmendmentReview,
    IssuerListingPass,
    IssuerNotice,
    PersonnelDisposition,
    _assurance_pdf_texts,
    verify_amendment_review,
)
from scripts.review_personal_listing_binding import _decision_digest

_ASSET = "002368.SZ"
_ORIG_ANN = "1225642194"
_ORIG_URL = "https://disc.static.szse.cn/disc/disk03/finalpage/2026-10-30/a550fba2-adb7-49e8-964b-8f5fea2d0c67.PDF"
_DELAY_URL = "https://disc.static.szse.cn/disc/disk03/finalpage/2026-10-30/delay.pdf"
_ASSUR_URL = "https://disc.static.szse.cn/disc/disk03/finalpage/2026-12-15/assur.pdf"
_SUPP_URL = "https://disc.static.szse.cn/disc/disk03/finalpage/2026-12-15/supp.pdf"
_ORIG_PDF = b"%PDF-original-quarterly%%EOF"
_ORIG_SHA = hashlib.sha256(_ORIG_PDF).hexdigest()

_TITLE_ORIG = "太极股份：2026年三季度报告"
_TITLE_DELAY = "太极股份：关于延期披露前期会计差错更正专项鉴证报告的公告"
_TITLE_ASSUR = "太极股份：关于前期会计差错更正的专项鉴证报告"
_TITLE_SUPP = "太极股份：前期会计差错更正专项鉴证附注说明"

_SCOPE = "专项鉴证覆盖太极股份2026年第三季度报告相关项目"
_NUMERIC = "前期会计差错更正涉及的具体金额已逐项列示调整"
_SCOPE_SUPP = "附注补充列示专项鉴证具体适用财务报表项目范围"
_NUMERIC_SUPP = "附注补充列示具体会计差错金额与更正后数据表"

_PDF1 = b"%PDF-special-assurance-report-1%%EOF"
_PDF2 = b"%PDF-supporting-assurance-schedule-2%%EOF"


def _to_domain_notice(row: IssuerNotice) -> AssuranceNotice:
    return AssuranceNotice(
        row.announcement_id, row.title, row.published_on, row.source_url, row.sse_file_type
    )


def _domain_pass(p: IssuerListingPass) -> AssuranceListingPass:
    return AssuranceListingPass(
        asset_code=p.asset_code,
        start_on=p.start_on,
        end_on=p.end_on,
        request_sha256=p.request_sha256,
        completed_at=p.completed_at,
        notices=tuple(_to_domain_notice(r) for r in p.notices),
    )


def _domain_original(
    notice: IssuerNotice,
    pdf: bytes,
    *,
    scope: str,
    numeric: str,
    ref_key: str = "",
) -> AssuranceOriginalDocument:
    return AssuranceOriginalDocument(
        notice=_to_domain_notice(notice),
        document=pdf,
        document_sha256=hashlib.sha256(pdf).hexdigest(),
        known_at=_cutoff() - timedelta(hours=5),
        scope_statement=scope,
        numeric_statement=numeric,
        reference_key=ref_key,
    )


def _primary_text(extra: str = "") -> str:
    return (
        f"太极股份前期会计差错更正专项鉴证报告。我们认为本次专项鉴证结论明确。{_SCOPE}。{_NUMERIC}。{extra}"
        + "经核对发行人提供的专项资料与相关披露文件，鉴证范围覆盖本次专项鉴证事项。" * 6
    )


def _supp_text() -> str:
    return f"{_TITLE_SUPP}。{_SCOPE_SUPP}。{_NUMERIC_SUPP}。前期会计差错更正专项鉴证明细。" * 6


def _texts_for(*docs: AssuranceOriginalDocument) -> dict[str, str]:
    result: dict[str, str] = {}
    for doc in docs:
        if doc.notice == _to_domain_notice(_SUPP_NOTICE):
            result[doc.document_sha256] = _supp_text()
        else:
            result[doc.document_sha256] = _primary_text() + _TITLE_SUPP
    return result


_ORIG_NOTICE = IssuerNotice(_ORIG_ANN, _TITLE_ORIG, date(2026, 10, 30), _ORIG_URL)
_DELAY_NOTICE = IssuerNotice("1225900001", _TITLE_DELAY, date(2026, 10, 30), _DELAY_URL)
_ASSUR_NOTICE = IssuerNotice("1230000001", _TITLE_ASSUR, date(2026, 12, 15), _ASSUR_URL)
_SUPP_NOTICE = IssuerNotice("1230000002", _TITLE_SUPP, date(2026, 12, 15), _SUPP_URL)


def _filing() -> MarketFiling:
    entry = SecurityDisclosureListingEntry(
        listing_id="521bad2a-c9bf-4c60-9dbd-f962af8619fc",
        announcement_id=int(_ORIG_ANN),
        title=_TITLE_ORIG,
        published_on=date(2026, 10, 30),
        raw_publish_time="2026-10-30 00:00:00",
        source_document_id="a550fba2-adb7-49e8-964b-8f5fea2d0c67",
        source_url=_ORIG_URL,
    )
    return MarketFiling(
        asset_code=_ASSET,
        period_end=date(2026, 9, 30),
        period_type=FinancialPeriodType.QUARTERLY,
        exchange="SZSE",
        notice_date=date(2026, 10, 30),
        announcement_id=_ORIG_ANN,
        listing_sha256="4" * 64,
        document_sha256=_ORIG_SHA,
        known_at=datetime(2026, 10, 30, 2, 0, tzinfo=UTC),
        szse_listing=entry,
    )


def _cutoff() -> datetime:
    return cn_market_session_close_utc(date(2026, 12, 31)) + timedelta(minutes=30)


def _passes(
    notices: tuple[IssuerNotice, ...],
) -> tuple[IssuerListingPass, IssuerListingPass]:
    close = cn_market_session_close_utc(date(2026, 12, 31))
    start = date(2026, 10, 1)
    a = IssuerListingPass(
        _ASSET, start, date(2026, 12, 31), "1" * 64, close + timedelta(seconds=60), notices
    )
    b = replace(a, request_sha256="2" * 64, completed_at=close + timedelta(seconds=120))
    return a, b


def _review_with(
    rows: tuple[IssuerNotice, ...],
    assurance: tuple[AccountingCorrectionAssurance, ...] = (),
) -> FinancialAmendmentReview:
    a, b = _passes(rows)
    return FinancialAmendmentReview(_filing(), _ORIG_URL, a, b, (), True, assurance)


def _first_only_item(**changes: Any) -> AccountingCorrectionAssurance:
    doc = _domain_original(_ASSUR_NOTICE, _PDF1, scope=_SCOPE, numeric=_NUMERIC)
    base: dict[str, Any] = {
        "asset_code": _ASSET,
        "document_role": "special_assurance",
        "primary": doc,
        "supplemental": None,
        "related_delay_notice": _to_domain_notice(_DELAY_NOTICE),
    }
    base.update(changes)
    return AccountingCorrectionAssurance(**base)


def _texts_for_item(
    item: AccountingCorrectionAssurance, *, primary_text: str | None = None
) -> dict[str, str]:
    docs = (item.primary, item.supplemental) if item.supplemental is not None else (item.primary,)
    result: dict[str, str] = {}
    for doc in docs:
        if doc is item.primary:
            result[doc.document_sha256] = (
                primary_text
                if primary_text is not None
                else _primary_text(
                    f"关于{_TITLE_DELAY}所述延期事项，本报告正式终结。详见{_TITLE_SUPP if item.supplemental else ''}"
                )
            )
        else:
            result[doc.document_sha256] = _supp_text()
    return result


def _check_review(review: FinancialAmendmentReview, primary_text: str | None = None) -> None:
    with patch(
        "scripts.review_personal_financial._assurance_pdf_texts",
        return_value=(
            _texts_for_item(review.assurance[0], primary_text=primary_text)
            if review.assurance
            else {}
        ),
    ):
        verify_amendment_review(review.filing, _cutoff(), review)


def test_first_sufficient_assurance_clears_filing_and_supersedes_delay() -> None:
    rows = (_ORIG_NOTICE, _DELAY_NOTICE, _ASSUR_NOTICE)
    item = _first_only_item()
    review = _review_with(rows, (item,))
    _check_review(review)

    a, b = _passes(rows)
    clearance = verify_correction_assurances(
        asset_code=_ASSET,
        exchange="SZSE",
        original_announcement_id=_ORIG_ANN,
        original_url=_ORIG_URL,
        original_document_sha256=_ORIG_SHA,
        period_end=date(2026, 9, 30),
        cutoff=_cutoff(),
        session=date(2026, 12, 31),
        session_close=cn_market_session_close_utc(date(2026, 12, 31)),
        first=_domain_pass(a),
        second=_domain_pass(b),
        items=(item,),
        texts=_texts_for_item(item),
    )
    assert _ASSUR_URL in clearance.cleared_urls
    assert _DELAY_URL in clearance.superseded_delay_urls
    assert clearance.used_second_pdf is False


def test_second_pdf_allowed_only_when_cited_and_missing_basis() -> None:
    supp_doc = _domain_original(
        _SUPP_NOTICE,
        _PDF2,
        scope=_SCOPE_SUPP,
        numeric=_NUMERIC_SUPP,
        ref_key=_TITLE_SUPP,
    )
    prim_text = (
        "太极股份前期会计差错更正专项鉴证报告。我们认为前期会计差错更正事项已说明。"
        + _SCOPE
        + "。具体金额详见"
        + _TITLE_SUPP
        + "。补充说明范围与结论一致。" * 8
    )
    prim_doc = _domain_original(_ASSUR_NOTICE, _PDF1, scope=_SCOPE, numeric="")
    item = AccountingCorrectionAssurance(
        asset_code=_ASSET,
        document_role="special_assurance",
        primary=prim_doc,
        supplemental=supp_doc,
        related_delay_notice=_to_domain_notice(_DELAY_NOTICE),
    )
    rows = (_ORIG_NOTICE, _DELAY_NOTICE, _ASSUR_NOTICE, _SUPP_NOTICE)
    review = _review_with(rows, (item,))
    _check_review(review, prim_text)

    with patch(
        "scripts.review_personal_financial._assurance_pdf_texts",
        return_value=_texts_for_item(item, primary_text=prim_text.replace(_TITLE_SUPP, "相关文件")),
    ):
        with pytest.raises(ValueError, match="financial_amendment_hold"):
            verify_amendment_review(review.filing, _cutoff(), review)

    redundant_item = replace(
        item,
        primary=_domain_original(_ASSUR_NOTICE, _PDF1, scope=_SCOPE, numeric=_NUMERIC),
    )
    redundant_review = _review_with(rows, (redundant_item,))
    with patch(
        "scripts.review_personal_financial._assurance_pdf_texts",
        return_value=_texts_for_item(redundant_item),
    ):
        with pytest.raises(ValueError, match="financial_amendment_hold"):
            verify_amendment_review(redundant_review.filing, _cutoff(), redundant_review)


@pytest.mark.parametrize(
    "case",
    [
        "delay_as_primary",
        "estimate_only_span",
        "assurance_missing_from_both_passes",
        "wrong_asset",
        "non_assurance_title",
        "second_unsuperseded_delay_in_listing",
        "extra_q3_title_in_listing",
        "unrelated_correction_hit",
        "review_not_cleared",
        "personnel_pdf_hash_collision",
        "duplicate_same_pdf_as_second",
        "newer_extension_after_assurance",
        "second_missing_numeric_basis",
        "span_not_in_pdf_extracted_text",
    ],
)
def test_assurance_counterexamples_stay_blocked(case: str) -> None:
    item = _first_only_item()
    rows = (_ORIG_NOTICE, _DELAY_NOTICE, _ASSUR_NOTICE)
    review = _review_with(rows, (item,))
    ptext: str | None = None

    if case == "delay_as_primary":
        bad_doc = _domain_original(_DELAY_NOTICE, _PDF1, scope=_SCOPE, numeric=_NUMERIC)
        review = _review_with(rows, (replace(item, primary=bad_doc),))
    elif case == "estimate_only_span":
        est = "预计2026年12月30日前完成专项鉴证结论"
        bad_doc = _domain_original(_ASSUR_NOTICE, _PDF1, scope=est, numeric=_NUMERIC)
        review = _review_with(rows, (replace(item, primary=bad_doc),))
        ptext = _primary_text(est)
    elif case == "assurance_missing_from_both_passes":
        review = _review_with((_ORIG_NOTICE, _DELAY_NOTICE), (item,))
    elif case == "wrong_asset":
        review = _review_with(rows, (replace(item, asset_code="000001.SZ"),))
    elif case == "non_assurance_title":
        plain = IssuerNotice(
            "1230000009",
            "太极股份：关于年度报告问询的说明",
            date(2026, 12, 15),
            _ASSUR_URL,
        )
        doc = _domain_original(plain, _PDF1, scope=_SCOPE, numeric=_NUMERIC)
        review = _review_with((_ORIG_NOTICE, _DELAY_NOTICE, plain), (replace(item, primary=doc),))
    elif case == "second_unsuperseded_delay_in_listing":
        extra_delay = IssuerNotice(
            "1225900999",
            _TITLE_DELAY,
            date(2026, 11, 20),
            "https://disc.static.szse.cn/other-delay.pdf",
        )
        review = _review_with(rows + (extra_delay,), (item,))
    elif case == "extra_q3_title_in_listing":
        extra_q3 = IssuerNotice(
            "1225900888",
            "太极股份：2026年第三季度报告（修订版）",
            date(2026, 12, 16),
            "https://disc.static.szse.cn/q3b.pdf",
        )
        review = _review_with(rows + (extra_q3,), (item,))
    elif case == "unrelated_correction_hit":
        extra = IssuerNotice(
            "1225900777",
            "太极股份：前期会计差错更正公告",
            date(2026, 12, 16),
            "https://disc.static.szse.cn/other-corr.pdf",
        )
        review = _review_with(rows + (extra,), (item,))
    elif case == "review_not_cleared":
        review = replace(review, cleared=False)
    elif case == "personnel_pdf_hash_collision":
        proof = PersonnelDisposition(
            _ASSET,
            IssuerNotice(
                "adv1",
                "关于变更持续督导独立财务顾问主办人的公告",
                date(2026, 12, 16),
                "https://example.org/adviser.pdf",
            ),
            hashlib.sha256(_PDF1).hexdigest(),
            _PDF1,
            _cutoff() - timedelta(hours=1),
        )
        review = replace(review, personnel=(proof,))
    elif case == "duplicate_same_pdf_as_second":
        prim_text = (
            "前期会计差错更正专项鉴证报告 我们认为结论 "
            + _SCOPE
            + " 引用"
            + _TITLE_SUPP
            + "。" * 10
        )
        prim = _domain_original(_ASSUR_NOTICE, _PDF1, scope=_SCOPE, numeric="")
        supp = _domain_original(
            _SUPP_NOTICE, _PDF1, scope=_SCOPE_SUPP, numeric=_NUMERIC_SUPP, ref_key=_TITLE_SUPP
        )
        review = _review_with(
            rows + (_SUPP_NOTICE,), (replace(item, primary=prim, supplemental=supp),)
        )
        with patch(
            "scripts.review_personal_financial._assurance_pdf_texts",
            return_value={
                prim.document_sha256: prim_text,
                supp.document_sha256: _supp_text(),
            },
        ):
            with pytest.raises(ValueError, match="financial_amendment_hold"):
                verify_amendment_review(review.filing, _cutoff(), review)
        return
    elif case == "newer_extension_after_assurance":
        newer = IssuerNotice(
            "1230000999",
            "太极股份：关于再次延期披露前期会计差错更正专项鉴证报告的公告",
            date(2026, 12, 20),
            "https://disc.static.szse.cn/disc/disk03/finalpage/2026-12-20/newer-delay.pdf",
        )
        review = _review_with(rows + (newer,), (item,))
    elif case == "second_missing_numeric_basis":
        prim_text = "专项鉴证报告 我们认为 " + _NUMERIC + " 引用" + _TITLE_SUPP + "。" * 10
        prim = _domain_original(_ASSUR_NOTICE, _PDF1, scope="", numeric=_NUMERIC)
        supp = _domain_original(
            _SUPP_NOTICE, _PDF2, scope=_SCOPE_SUPP, numeric="", ref_key=_TITLE_SUPP
        )
        review = _review_with(
            rows + (_SUPP_NOTICE,), (replace(item, primary=prim, supplemental=supp),)
        )
        with patch(
            "scripts.review_personal_financial._assurance_pdf_texts",
            return_value={prim.document_sha256: prim_text, supp.document_sha256: _supp_text()},
        ):
            with pytest.raises(ValueError, match="financial_amendment_hold"):
                verify_amendment_review(review.filing, _cutoff(), review)
        return
    elif case == "span_not_in_pdf_extracted_text":
        ptext = _primary_text().replace(_SCOPE, "其他范围描述")

    with patch(
        "scripts.review_personal_financial._assurance_pdf_texts",
        return_value=(
            _texts_for_item(review.assurance[0], primary_text=ptext) if review.assurance else {}
        ),
    ):
        with pytest.raises(ValueError, match="financial_amendment_hold"):
            verify_amendment_review(review.filing, _cutoff(), review)


def test_document_constructor_rejects_fake_pdf_or_short_span() -> None:
    with pytest.raises(ValueError):
        _domain_original(_ASSUR_NOTICE, b"not-a-pdf", scope=_SCOPE, numeric=_NUMERIC)
    with pytest.raises(ValueError):
        _domain_original(_ASSUR_NOTICE, _PDF1, scope="abc", numeric=_NUMERIC)
    with pytest.raises(ValueError):
        _domain_original(_ASSUR_NOTICE, _PDF1, scope=_SCOPE, numeric=_NUMERIC, ref_key="other.pdf")


def test_assurance_pdf_texts_extracts_real_pdf_bytes_and_rejects_corrupt_pdf() -> None:
    content = b"BT /F1 12 Tf (Special Assurance Conclusion 2026) Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objs, 1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(buf)
    buf.extend(f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode())
    buf.extend(
        f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    doc = _domain_original(
        _ASSUR_NOTICE, bytes(buf), scope="Special Assurance", numeric="Conclusion 2026"
    )
    item = replace(_first_only_item(), primary=doc)
    texts = _assurance_pdf_texts((item,))
    extracted = texts[doc.document_sha256]
    assert "Special Assurance" in extracted and "Conclusion 2026" in extracted

    bad_doc = replace(
        doc,
        document=b"%PDF-broken%%EOF",
        document_sha256=hashlib.sha256(b"%PDF-broken%%EOF").hexdigest(),
    )
    import pypdf.errors

    with pytest.raises(pypdf.errors.PyPdfError):
        _assurance_pdf_texts((replace(item, primary=bad_doc),))


def test_original_delay_without_assurance_remains_blocked() -> None:
    review = _review_with((_ORIG_NOTICE, _DELAY_NOTICE))
    with pytest.raises(ValueError, match="financial_amendment_hold"):
        verify_amendment_review(review.filing, _cutoff(), review)


def test_decision_digest_is_stable_for_empty_assurance_and_binds_assurance_when_present() -> None:
    rows = (_ORIG_NOTICE, _DELAY_NOTICE, _ASSUR_NOTICE)
    base = _review_with(rows)
    with_empty = replace(base, assurance=())
    assert _decision_digest(base, _cutoff(), "round-1", ("a" * 64, "b" * 64)) == _decision_digest(
        with_empty, _cutoff(), "round-1", ("a" * 64, "b" * 64)
    )
    sealed = _review_with(rows, (_first_only_item(),))
    assert _decision_digest(sealed, _cutoff(), "round-1", ("a" * 64, "b" * 64)) != _decision_digest(
        base, _cutoff(), "round-1", ("a" * 64, "b" * 64)
    )
