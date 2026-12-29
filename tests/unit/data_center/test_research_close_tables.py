"""Exercise the three independently supplied Tushare responses in the frozen L1 pool."""

import hashlib
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from apps.data_center.application.personal_quote_capture import QuoteAudit
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    NavPoolKind,
)
from apps.data_center.application.research_close_tables import (
    CloseTableReceipt,
    CloseTables,
    close_table_request_digest,
    decode_close_tables,
)
from apps.data_center.domain.contracts import DatasetKey
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
    parse_provider_response_json,
)
from tests.unit.data_center.test_personal_research_quote import pool
from tests.unit.test_review_personal_quote import _CUTOFF, _DAY


def _captured(data, at):
    body = json.dumps(data, separators=(",", ":")).encode()
    return ProviderResponseCapture(
        body,
        parse_provider_response_json(body),
        hashlib.sha256(body).hexdigest(),
        len(body),
        at,
        200,
        "application/json",
        ProviderResponseTransport.EGRESS,
    )


def sample(day=_DAY, authorized=None, mutation=None):
    scoped = authorized or pool()
    requests = []
    captures = []
    expected = tuple((m.fund_code, Decimal("1.239")) for m in scoped.members)
    for n, api in enumerate(("daily", "fund_daily", "daily_basic")):
        at = cn_market_session_close_utc(day) + timedelta(seconds=40 + n * 3)
        key = "equity.valuation.fact" if api == "daily_basic" else "equity.price.bar"
        basic = api == "daily_basic"
        fields = ["ts_code", "trade_date"] + (
            ["close", "pe", "pe_ttm", "pb", "ps_ttm", "total_mv", "circ_mv", "dv_ttm"]
            if basic
            else ["open", "high", "low", "close", "vol", "amount"]
        )
        codes = [
            x.fund_code
            for x in scoped.members
            if (x.kind is NavPoolKind.LISTED_ETF) == (api == "fund_daily")
        ]
        codes.append("812345.SH" if api == "fund_daily" else "920123.BJ")
        rows = [
            [c, day.strftime("%Y%m%d")]
            + (
                [1.239, 19, 12.1234, 1.123, 1.22, 12.3456, 10.1234, 0.987654]
                if basic
                else [1.237, 1.27, 1.18, 1.239, 20, 2.46]
            )
            for c in reversed(codes)
        ]
        table = {"items": rows, "fields": fields, "has_more": False, "count": 0}
        if mutation:
            mutation(api, table)
        c = _captured({"code": 0, "data": table}, at)
        captures.append(c)
        uid = uuid4()
        audit = QuoteAudit(
            uid, 55, key, "data.example.test", "demo-vps", None, None, 1, "success", "", at
        )
        fingerprint = close_table_request_digest(
            "https://data.example.test/original", 55, key, api, day
        )
        requests.append(
            CloseTableReceipt(
                api_name=api,
                request_id=uid,
                egress_audit_id=671 + n,
                endpoint="https://data.example.test/original",
                method="POST",
                session_key=day.strftime("%Y%m%d"),
                fields="",
                provider_id=55,
                dataset=key,
                approved_request_hash=fingerprint,
                sent_request_hash=fingerprint,
                requested_at=at - timedelta(seconds=1),
                completed_at=at,
                body_sha256=c.body_sha256,
                attempts=1,
                redirects=0,
                audits=(audit,),
                page_capacity=6000,
            )
        )
    scope = CloseTables(
        day,
        55,
        "approved-tushare",
        "https://data.example.test/original",
        DatasetKey("equity.price.bar", "1.0", "1.0"),
        DatasetKey("equity.valuation.fact", "1.0", "1.0"),
        10000,
        tuple(requests),
    )
    return scoped, scope, tuple(captures), expected


def test_original_audit_id_and_sanitized_request_are_independently_pinned():
    approved, scope, cs, prices = sample()
    first, second, last = scope.receipts
    for other in (
        replace(first, egress_audit_id=second.egress_audit_id),
        replace(first, approved_request_hash="b" * 64, sent_request_hash="b" * 64),
        replace(first, page_capacity=15),
    ):
        with pytest.raises(NavExecutionError):
            decode_close_tables(
                approved, replace(scope, receipts=(other, second, last)), cs, prices, _CUTOFF
            )


def test_exact_three_responses_keep_distinct_evidence_and_only_approved_rows():
    members, scope, cs, closes = sample()
    rows = decode_close_tables(members, scope, cs, closes, _CUTOFF)
    assert (len(rows.bars), len(rows.valuations)) == (24, 14)
    assert [r.code for r in rows.bars] == [x.fund_code for x in members.members]
    assert [r.code for r in rows.valuations] == [
        x.fund_code for x in members.members if x.kind is NavPoolKind.EQUITY
    ]
    for x, m in zip(rows.bars, members.members, strict=True):
        i = 1 if m.kind is NavPoolKind.LISTED_ETF else 0
        assert x.slot == i
        assert (
            x.source_record_id
            == f"tushare:{scope.receipts[i].api_name}:{_DAY:%Y%m%d}:{m.fund_code}:{cs[i].body_sha256[:16]}"
        )
        assert x.values.amount == 2460 and x.values.volume == 2000
    for v in rows.valuations:
        assert v.market_cap == 123456 and v.pe_ttm == Decimal("12.1234")
        assert v.pb == Decimal("1.123") and v.float_market_cap == 101234
        assert (
            v.source_record_id
            == f"tushare:daily_basic:{_DAY:%Y%m%d}:{v.code}:{cs[2].body_sha256[:16]}"
        )
    assert len(set(rows.charges)) == 38
    assert [x.category for x in rows.charges] == ["daily_bar"] * 24 + ["valuation"] * 14


@pytest.mark.parametrize(
    "api,failure",
    [
        ("daily", "duplicate_outside"),
        ("daily", "wrong_session"),
        ("daily", "missing_member"),
        ("fund_daily", "mixed"),
        ("fund_daily", "more"),
        ("fund_daily", "turnover"),
        ("fund_daily", "ohlc"),
        ("daily_basic", "missing_ttm"),
        ("daily_basic", "different_close"),
        ("daily_basic", "not_exact"),
        ("daily_basic", "zero_cap"),
        ("daily_basic", "bool"),
        ("daily_basic", "overprecision"),
    ],
)
def test_table_failure_cannot_reduce_the_frozen_batch(api, failure):
    def mutate(name, table):
        if name != api:
            return
        r = table["items"][-1]
        if failure == "duplicate_outside":
            table["items"].append(table["items"][0])
        elif failure == "wrong_session":
            table["items"][0][1] = "20260101"
        elif failure == "missing_member":
            table["items"].pop()
        elif failure == "mixed":
            table["items"][0][0] = "920123.BJ"
        elif failure == "more":
            table["has_more"] = True
        elif failure == "turnover":
            r[-1] = 33
        elif failure == "ohlc":
            r[2] = 1.23789
        elif failure == "missing_ttm":
            r[4] = None
        elif failure == "different_close":
            r[2] = 1.238
        elif failure == "not_exact":
            r[7] = 12.0000001
        elif failure == "zero_cap":
            r[7] = 0
        elif failure == "bool":
            r[5] = True
        elif failure == "overprecision":
            r[5] = 1.12345

    with pytest.raises(NavExecutionError):
        decode_close_tables(*sample(mutation=mutate), _CUTOFF)


@pytest.mark.parametrize(
    "case",
    [
        "request",
        "endpoint",
        "resend",
        "same",
        "wire",
        "audit",
        "unit",
        "body",
        "previous",
        "clock",
        "swap",
        "price",
    ],
)
def test_incomplete_unapproved_or_conflicting_originals_stop_before_reservation(case):
    approved, scope, cs, prices = sample()
    first, second, last = scope.receipts
    a = first.audits[0]
    if case == "request":
        first = replace(first, session_key="20260101")
    elif case == "endpoint":
        first = replace(first, endpoint=first.endpoint + "/")
    elif case == "resend":
        first = replace(first, attempts=2)
    elif case == "same":
        second = replace(
            second, request_id=a.request_id, audits=(replace(a, created_at=second.completed_at),)
        )
    elif case == "wire":
        first = replace(first, sent_request_hash="9" * 64)
    elif case == "audit":
        first = replace(first, audits=(replace(a, rule_id=7),))
    elif case == "unit":
        scope = replace(scope, market_cap_multiplier=1)
    elif case == "body":
        first = replace(first, body_sha256="0" * 64)
    elif case == "previous":
        last = replace(last, requested_at=cn_market_session_close_utc(_DAY) - timedelta(seconds=1))
    elif case == "clock":
        first = replace(first, audits=(replace(a, created_at=_CUTOFF + timedelta(microseconds=1)),))
    elif case == "swap":
        first, second = second, first
    elif case == "price":
        prices = prices[:-1] + ((prices[-1][0], Decimal("1.238")),)
    with pytest.raises(NavExecutionError):
        decode_close_tables(
            approved, replace(scope, receipts=(first, second, last)), cs, prices, _CUTOFF
        )
