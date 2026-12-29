"""Decode all three original closing tables, preserving each physical source."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, DecimalException
from fractions import Fraction
from urllib.parse import urlsplit
from uuid import UUID

from apps.data_center.application.personal_quote_capture import QuoteAudit
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    NavPoolBinding,
    NavPoolKind,
    _digest,
    _hash,
    _require,
    _text,
    _utc,
    nav_pool_etf_hash,
    nav_pool_hash,
)
from apps.data_center.application.personal_research_nav_ledger import SharedCharge
from apps.data_center.application.price_response_capture import (
    ExactPriceBarValues,
    _decimal_times_integer,
    _exact_price_values_from_row,
    _safe_decimal,
)
from apps.data_center.domain.contracts import DatasetKey
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
)
from core.exceptions import TushareError
from shared.numeric import safe_float


@dataclass(frozen=True, slots=True)
class CloseTableReceipt:
    """A frozen request and the independent audit rows of its sole delivery."""

    api_name: str
    request_id: UUID
    egress_audit_id: int
    endpoint: str = field(repr=False)
    method: str
    session_key: str
    fields: str
    provider_id: int
    dataset: str
    approved_request_hash: str
    sent_request_hash: str
    requested_at: datetime
    completed_at: datetime
    body_sha256: str
    attempts: int
    redirects: int
    audits: tuple[QuoteAudit, ...]
    page_capacity: int


@dataclass(frozen=True, slots=True)
class CloseTables:
    """Pre-approved SDK endpoint, versioned datasets and physical receipt order."""

    session: date
    provider_id: int
    provider_name: str
    endpoint: str = field(repr=False)
    price: DatasetKey
    valuation: DatasetKey
    market_cap_multiplier: int
    receipts: tuple[CloseTableReceipt, ...]


@dataclass(frozen=True, slots=True)
class ResearchBar:
    """Unadjusted close in whole shares or fund units, with turnover in CNY."""

    code: str
    slot: int
    source_record_id: str
    values: ExactPriceBarValues


@dataclass(frozen=True, slots=True)
class ResearchMultiple:
    """Stock valuation from daily_basic, without a static PE fallback."""

    code: str
    source_record_id: str
    pe_ttm: Decimal
    pb: Decimal
    market_cap: Decimal
    ps_ttm: Decimal | None
    float_market_cap: Decimal | None
    dv_ratio: Decimal | None


@dataclass(frozen=True, slots=True)
class DecodedTables:
    """Ordered members and stable daily slots for the shared unrefundable ledger."""

    bars: tuple[ResearchBar, ...]
    valuations: tuple[ResearchMultiple, ...]
    charges: tuple[SharedCharge, ...]


def close_table_request_digest(
    endpoint: str, provider_id: int, dataset: str, api_name: str, session: date
) -> str:
    """Describe the credential-free physical POST shape for the original controller.

    The approved digest and the independently inspected transport must each
    match this value. UUID and audit PK still identify the individual attempt.
    """
    return _hash(
        (
            "research-table-request.v1",
            provider_id,
            dataset,
            "POST",
            endpoint,
            api_name,
            {"trade_date": session.strftime("%Y%m%d")},
            "",
        )
    )


def _transport(
    scope: CloseTables,
    r: CloseTableReceipt,
    cap: ProviderResponseCapture,
    api: str,
    now: datetime,
) -> None:
    d = scope.valuation if api == "daily_basic" else scope.price
    _require(
        type(r) is CloseTableReceipt
        and type(cap) is ProviderResponseCapture
        and r.api_name == api
        and r.endpoint == scope.endpoint
        and r.method == "POST"
        and type(r.provider_id) is int
        and r.provider_id == scope.provider_id
        and r.dataset == d.value
        and r.session_key == scope.session.strftime("%Y%m%d")
        and r.fields == ""
        and type(r.request_id) is UUID
        and r.request_id.version == 4
        and type(r.egress_audit_id) is int
        and r.egress_audit_id > 0
        and _digest(r.approved_request_hash)
        and r.sent_request_hash
        == r.approved_request_hash
        == close_table_request_digest(
            scope.endpoint, scope.provider_id, d.value, api, scope.session
        )
        and type(r.attempts) is int
        and r.attempts == 1
        and type(r.redirects) is int
        and r.redirects == 0
        and type(r.page_capacity) is int
        and r.page_capacity > 0
        and type(r.audits) is tuple
        and len(r.audits) == 1,
        "table request identity or physical attempt differs",
    )
    cap.__post_init__()
    a = r.audits[0]
    _require(
        cap.transport is ProviderResponseTransport.EGRESS
        and cap.status_code == 200
        and cap.body_sha256 == r.body_sha256
        and cap.response_completed_at == r.completed_at
        and type(a) is QuoteAudit
        and a.request_id == r.request_id
        and type(a.provider_id) is int
        and a.provider_id == scope.provider_id
        and a.dataset_key == r.dataset
        and a.target_host == urlsplit(r.endpoint).hostname
        and a.deployment_region == "demo-vps"
        and a.rule_id is None
        and a.egress_id is None
        and type(a.attempt) is int
        and a.attempt == 1
        and a.outcome == "success"
        and a.error_code == ""
        and cn_market_session_close_utc(scope.session)
        <= _utc(r.requested_at)
        <= _utc(r.completed_at)
        <= _utc(a.created_at)
        <= _utc(now),
        "table audit, original body, route or timing differs",
    )


def _select(
    scope: CloseTables, r: CloseTableReceipt, cap: ProviderResponseCapture, codes: frozenset[str]
) -> dict[str, dict[str, object]]:
    body = cap.payload_from_body()
    if not isinstance(body, dict) or type(body.get("code")) is not int or body["code"] != 0:
        raise NavExecutionError("closing table was not successful")
    table = body.get("data")
    if not isinstance(table, dict) or set(table) - {"items", "fields", "has_more", "count"}:
        raise NavExecutionError("ambiguous closing table")
    fields, rows = table.get("fields"), table.get("items")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise NavExecutionError("missing closing table")
    required = {"ts_code", "trade_date", "close"}
    required.update(
        {"pe_ttm", "pb", "total_mv"}
        if r.api_name == "daily_basic"
        else {"open", "high", "low", "vol", "amount"}
    )
    count = table.get("count", len(rows))
    _require(
        all(_text(k) for k in fields)
        and len(fields) == len(set(fields))
        and required.issubset(fields)
        and 0 < len(rows) < r.page_capacity
        and table.get("has_more", False) is False
        and type(count) is int
        and (count == len(rows) or (count == 0 and "has_more" in table)),
        "truncated, paged or incomplete closing table",
    )
    seen: set[str] = set()
    result: dict[str, dict[str, object]] = {}
    suffix = r"[0-9]{6}\.(SH|SZ)" if r.api_name == "fund_daily" else r"[0-9]{6}\.(SH|SZ|BJ)"
    for source in rows:
        if not isinstance(source, list) or len(source) != len(fields):
            raise NavExecutionError("invalid table row")
        row = dict(zip(fields, source, strict=True))
        key = row["ts_code"]
        if (
            not isinstance(key, str)
            or re.fullmatch(suffix, key) is None
            or key in seen
            or row["trade_date"] != scope.session.strftime("%Y%m%d")
        ):
            raise NavExecutionError("duplicate, foreign or off-day closing row")
        seen.add(key)
        if key in codes:
            result[key] = row
    _require(result.keys() == codes, "closing table omitted an approved member")
    return result


def _exact(v: Decimal, digits: int, scale: int) -> Decimal:
    # The database and the established reader must both preserve the value.
    f = safe_float(v)
    _require(
        f is not None
        and Decimal(str(f)) == v
        and abs(v) < 10 ** (digits - scale)
        and (Fraction(v) * 10**scale).denominator == 1,
        "table storage or readback loses precision",
    )
    return v


def _source_decimal(raw: object) -> Decimal:
    source = _safe_decimal(raw)
    if type(raw) not in (int, Decimal) or source is None:
        raise NavExecutionError("missing or invalid provider number")
    return source


def _bar(row: dict[str, object], expected: Decimal) -> ExactPriceBarValues:
    _require(
        all(
            type(row[k]) in (int, Decimal)
            for k in ("open", "high", "low", "close", "vol", "amount")
        ),
        "non-numeric price or activity",
    )
    b = _exact_price_values_from_row(row)
    for val in (b.open, b.high, b.low, b.close):
        _exact(val, 18, 4)
    _require(
        _exact(b.volume, 24, 2) > 0
        and _exact(b.amount, 24, 2) > 0
        and b.low <= Fraction(b.amount) / Fraction(b.volume) <= b.high
        and b.close == expected,
        "daily table turnover or close differs from the verified quote",
    )
    return b


def _multiple(
    row: dict[str, object], code: str, source_record_id: str, price: Decimal, scale: int
) -> ResearchMultiple:
    _require(_source_decimal(row["close"]) == price, "valuation close differs")

    def capital(x: object) -> Decimal:
        c = _decimal_times_integer(_source_decimal(x), scale, "market_cap")
        _require(c >= 0, "negative market capitalization")
        return _exact(c, 28, 2)

    total = capital(row["total_mv"])
    _require(total > 0, "missing positive market capitalization")
    dividend = row.get("dv_ttm", row.get("dv_ratio"))
    return ResearchMultiple(
        code,
        source_record_id,
        _exact(_source_decimal(row["pe_ttm"]), 18, 4),
        _exact(_source_decimal(row["pb"]), 18, 4),
        total,
        _exact(_source_decimal(row["ps_ttm"]), 18, 4) if row.get("ps_ttm") is not None else None,
        capital(row["circ_mv"]) if row.get("circ_mv") is not None else None,
        _exact(_source_decimal(dividend), 10, 6) if dividend is not None else None,
    )


def decode_close_tables(
    pool: NavPoolBinding,
    scope: CloseTables,
    captures: tuple[ProviderResponseCapture, ...],
    quotes: tuple[tuple[str, Decimal], ...],
    cutoff: datetime,
) -> DecodedTables:
    """Decode the authenticated full responses once, without guessing a pool or fetching data.

    The caller separately verifies the grant, target, per-endpoint provider limit,
    quotes and immutable delivery records. The slot order here is the evidence
    order, independent of transport completion order.
    """
    _require(
        type(scope) is CloseTables
        and type(scope.session) is date
        and cn_market_date_from_observation(_utc(cutoff)) == scope.session
        and type(scope.provider_id) is int
        and scope.provider_id > 0
        and _text(scope.provider_name)
        and _text(scope.endpoint)
        and type(scope.price) is DatasetKey
        and type(scope.valuation) is DatasetKey
        and scope.price.value == "equity.price.bar"
        and scope.valuation.value == "equity.valuation.fact"
        and type(scope.market_cap_multiplier) is int
        and 1 < scope.market_cap_multiplier <= 10**9
        and type(captures) is tuple
        and type(scope.receipts) is tuple
        and len(captures) == len(scope.receipts) == 3,
        "incomplete or expired closing table scope",
    )
    _require(
        type(pool) is NavPoolBinding
        and type(pool.members) is tuple
        and len(pool.members) == 24
        and pool.pool_hash == nav_pool_hash(pool.pool_id, pool.members)
        and pool.etf_hash == nav_pool_etf_hash(pool.members),
        "approved pool differs",
    )
    codes = tuple(m.fund_code for m in pool.members)
    stocks = frozenset(m.fund_code for m in pool.members if m.kind is NavPoolKind.EQUITY)
    funds = frozenset(m.fund_code for m in pool.members if m.kind is NavPoolKind.LISTED_ETF)
    _require(
        len(stocks) == 14
        and len(funds) == 10
        and codes == tuple(sorted(stocks | funds))
        and all(re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", code) for code in codes)
        and type(quotes) is tuple
        and tuple(c for c, p in quotes) == codes
        and all(type(p) is Decimal and p.is_finite() and p > 0 for c, p in quotes),
        "wrong members or quote identity",
    )
    try:
        parts = urlsplit(scope.endpoint)
        _require(
            parts.scheme == "https"
            and bool(parts.hostname)
            and parts.username is None
            and parts.password is None
            and not parts.query
            and not parts.fragment
            and parts.port != 0
            and not any(ch.isspace() or ord(ch) < 32 for ch in scope.endpoint),
            "invalid approved provider URL",
        )
        tables = []
        for api, subset, receipt, cap in zip(
            ("daily", "fund_daily", "daily_basic"),
            (stocks, funds, stocks),
            scope.receipts,
            captures,
            strict=True,
        ):
            _transport(scope, receipt, cap, api, cutoff)
            tables.append(_select(scope, receipt, cap, subset))
        _require(
            len({r.request_id for r in scope.receipts})
            == len({r.egress_audit_id for r in scope.receipts})
            == len({r.body_sha256 for r in scope.receipts})
            == len({r.sent_request_hash for r in scope.receipts})
            == 3,
            "duplicate table capture",
        )
        bars = []
        multiples = []
        daily = []
        valuations = []
        for m, (key, price) in zip(pool.members, quotes, strict=True):
            slot = 0 if m.kind is NavPoolKind.EQUITY else 1
            r = scope.receipts[slot]
            stamp = scope.session.strftime("%Y%m%d")
            bars.append(
                ResearchBar(
                    key,
                    slot,
                    f"tushare:{r.api_name}:{stamp}:{key}:{r.body_sha256[:16]}",
                    _bar(tables[slot][key], price),
                )
            )
            daily.append(
                SharedCharge("daily_bar", _hash(("daily_bar", scope.session, key, m.identity_hash)))
            )
            if slot == 0:
                rec = f"tushare:daily_basic:{stamp}:{key}:{scope.receipts[2].body_sha256[:16]}"
                multiples.append(
                    _multiple(tables[2][key], key, rec, price, scope.market_cap_multiplier)
                )
                valuations.append(
                    SharedCharge(
                        "valuation", _hash(("valuation", scope.session, key, m.identity_hash))
                    )
                )
        return DecodedTables(tuple(bars), tuple(multiples), tuple(daily + valuations))
    except NavExecutionError:
        raise
    except (ValueError, DecimalException, TushareError, TypeError, OverflowError) as exc:
        raise NavExecutionError("closing table cannot be verified") from exc
