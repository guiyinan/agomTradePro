"""Bind authenticated dual issuer responses to the independent financial reader.

This read-only adapter issues no decision. The caller authenticates the complete
dispatch ledger, approvals, sealed originals and independent decision pins.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from enum import Enum

from apps.data_center.application.personal_research_nav_group import parse_nav_evidence_timestamp
from apps.data_center.domain.enums import FinancialPeriodType, MarketExchange
from apps.data_center.domain.financial_market_dates import MarketFiling
from apps.data_center.domain.security_disclosure_event import SecurityDisclosureListingEntry
from scripts.review_personal_financial import (
    FinancialAmendmentReview,
    IssuerListingPass,
    IssuerNotice,
    verify_amendment_review,
)
from scripts.review_personal_listing_transport import (
    Capture,
    Record,
    _check_date,
    _need,
    _request,
    _text,
    _unique,
    verify_listing_round,
)

Reader = Callable[[MarketFiling, datetime], FinancialAmendmentReview | None]
_PERIOD = date(2026, 9, 30)
_START = _PERIOD + timedelta(days=1)


def _sse_group(group: object, code: str, end: date) -> tuple[IssuerNotice, ...]:
    if type(group) is not list or not group:
        raise ValueError("SSE group")
    rows: list[IssuerNotice] = []
    for index, row in enumerate(group):
        _need(type(row) is dict and row.get("SECURITY_CODE") == code, "SSE issuer")
        number = _text(row.get("ORG_BULLETIN_ID"))
        role = row.get("ORG_FILE_TYPE")
        _need(
            re.fullmatch("[0-9]+", number) is not None
            and type(role) is int
            and role == int(index != 0),
            "SSE primary or attachment",
        )
        literal = _text(row.get("SSEDATE"))
        _check_date(literal, True, end, {})
        day = date.fromisoformat(literal)
        if index:
            _need(
                number == rows[0].announcement_id and day == rows[0].published_on,
                "orphan SSE attachment",
            )
        url = _text(row.get("URL"))
        prefix = f"/disclosure/listedinfo/announcement/c/new/{day}/{code}_"
        _need(
            re.fullmatch(re.escape(prefix) + r"[A-Za-z0-9]+_[A-Za-z0-9]+[.]pdf", url) is not None,
            "SSE original path",
        )
        title = _text(row.get("TITLE"))
        name = _text(row.get("SECURITY_NAME"))
        if title.startswith(name):
            title = _text(title[len(name) :].lstrip(" :："))
        rows.append(IssuerNotice(number, title, day, "https://www.sse.com.cn" + url, role))
    return tuple(rows)


def _map_body(
    body: bytes, asset: str, end: date
) -> tuple[tuple[IssuerNotice, ...], tuple[SecurityDisclosureListingEntry, ...]]:
    """Map a verified page in original order. No dispatch times or decisions inferred."""
    _need(re.fullmatch(r"[0-9]{6}\.(SH|SZ)", asset) is not None, "listing asset")
    obj = json.loads(body.decode("utf-8-sig"), object_pairs_hook=_unique)
    _need(type(obj) is dict, "listing document")
    raw = obj.get("result" if asset.endswith(".SH") else "data")
    _need(type(raw) is list and bool(raw), "listing rows")
    entries: tuple[SecurityDisclosureListingEntry, ...] = ()
    if asset.endswith(".SH"):
        notices = tuple(row for group in raw for row in _sse_group(group, asset[:6], end))
    else:
        from apps.data_center.infrastructure.official_szse_announcement_listing import (
            OfficialSzseListingError,
            _entry_from_json,
        )

        try:
            entries = tuple(
                _entry_from_json(row, security_code=asset[:6], start_on=_START, end_on=end)
                for row in raw
            )
        except OfficialSzseListingError as exc:
            raise ValueError("SZSE original row") from exc
        _need(
            len({e.listing_id for e in entries}) == len(entries)
            and len({e.source_document_id for e in entries}) == len(entries),
            "SZSE duplicate native reference",
        )
        notices = tuple(
            IssuerNotice(str(e.announcement_id), e.title, e.published_on, e.source_url)
            for e in entries
        )
    primary = [n.announcement_id for n in notices if n.sse_file_type != 1]
    _need(
        len(set(primary)) == len(primary) and len({n.source_url for n in notices}) == len(notices),
        "duplicate notice",
    )
    return notices, entries


def _wire(value: object) -> str:
    if type(value) is datetime:
        _need(value.utcoffset() is not None, "unbound instant")
        return value.astimezone(UTC).isoformat(timespec="microseconds")
    if type(value) is date:
        return value.isoformat()
    if isinstance(value, Enum):
        return str(value.value)
    if type(value) is bytes:
        return hashlib.sha256(value).hexdigest()
    raise ValueError("unsupported review evidence")


def _decision_digest(
    review: FinancialAmendmentReview, cutoff: datetime, round_id: str, bodies: tuple[str, ...]
) -> str:
    """Compare with an independent prior seal. Never derive the trusted pin here."""
    value = ["issuer-review.v1", round_id, cutoff, bodies, asdict(review)]
    raw = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
        default=_wire,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def _match_rows(expected: tuple[IssuerNotice, ...], actual: tuple[IssuerNotice, ...]) -> None:
    """Compare every row in source order, with strict file types including attachments."""
    _need(
        type(actual) is tuple
        and len(expected) == len(actual)
        and all(
            type(row) is IssuerNotice
            and row == original
            and type(row.sse_file_type) is type(original.sse_file_type)
            for original, row in zip(expected, actual, strict=True)
        ),
        "original listing rows",
    )


def bind_listing_round(
    *,
    pool: Mapping[str, MarketExchange],
    session: date,
    cutoff: datetime,
    round_id: str,
    captures: Sequence[Capture],
    audit: Mapping[str, Record],
    prior: Sequence[tuple[str, str, str]],
    decision_pins: Mapping[str, str],
    reopen: Reader,
) -> Reader:
    """Return a FinancialReadbackEvidence.reopen_amendments reader for one verified round.

    Supply independently authenticated decision digests, never a digest computed
    from the candidate answer. Existing report, PDF and publication gates remain.
    """
    scope = dict(pool)
    pins = dict(decision_pins)
    _need(
        type(cutoff) is datetime
        and len(scope) == 14
        and scope.keys() == pins.keys()
        and all(re.fullmatch("[0-9a-f]{64}", _text(pin)) for pin in pins.values())
        and cutoff.utcoffset() == timedelta(0),
        "independent scope or seal",
    )
    venues: dict[str, str] = {}
    for asset, exchange in scope.items():
        _need(
            re.fullmatch(r"[0-9]{6}\.(SH|SZ)", asset) is not None
            and asset[:6] not in venues
            and exchange is (MarketExchange.SSE if asset.endswith(".SH") else MarketExchange.SZSE),
            "approved venue",
        )
        venues[asset[:6]] = asset[-2:].lower()
    captured = tuple((dict(a), dict(b), raw) for a, b, raw in captures)
    _need(all(type(raw) is bytes for _, _, raw in captured), "original bytes")
    verify_listing_round(
        pool=venues,
        session=session,
        cutoff=cutoff,
        round_id=round_id,
        captures=captured,
        audit=audit,
        prior=prior,
    )
    indexed = {_text(a["id"]): (b, body) for a, b, body in captured}
    expected: dict[str, list[IssuerListingPass]] = {}
    native: dict[str, tuple[SecurityDisclosureListingEntry, ...]] = {}
    digests: dict[str, list[str]] = {}
    for asset in scope:
        expected[asset] = []
        digests[asset] = []
        for k in (1, 2):
            key = _request(asset[:6], venues[asset[:6]], k, session)[0]
            receipt, body = indexed[key]
            rows, entries = _map_body(body, asset, session)
            _need(native.setdefault(asset, entries) == entries, "different native listing")
            completed = parse_nav_evidence_timestamp(_text(receipt.get("completed_at")))
            expected[asset].append(IssuerListingPass(asset, _START, session, key, completed, rows))
            digests[asset].append(hashlib.sha256(body).hexdigest())

    def checked(filing: MarketFiling, at: datetime) -> FinancialAmendmentReview:
        _need(type(filing) is MarketFiling, "issuer filing")
        asset = filing.asset_code
        _need(
            asset in scope
            and filing.exchange == scope[asset].value
            and filing.period_end == _PERIOD
            and filing.period_type is FinancialPeriodType.QUARTERLY
            and type(at) is datetime
            and at.utcoffset() == timedelta(0)
            and at == cutoff,
            "filing outside authorized round",
        )
        filing.validate_listing_identity()
        _need(
            re.fullmatch("[0-9a-f]{64}", _text(filing.listing_sha256)) is not None
            and re.fullmatch("[0-9a-f]{64}", _text(filing.document_sha256)) is not None
            and filing.listing_sha256 != filing.document_sha256,
            "filing evidence",
        )
        if native[asset]:
            _need(filing.szse_listing in native[asset], "SZSE native identity")
        review = reopen(filing, at)
        if type(review) is not FinancialAmendmentReview:
            raise ValueError("missing independent decision")
        verify_amendment_review(filing, at, review)
        for bound, received in zip(expected[asset], (review.first, review.second), strict=True):
            _match_rows(bound.notices, received.notices)
            _need(received == bound, "original listing mismatch")
        _need(
            _decision_digest(review, at, round_id, tuple(digests[asset])) == pins[asset],
            "independent decision seal",
        )
        return review

    return checked
