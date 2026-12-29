"""A daily quote debit covers all 24 independently approved instruments."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    nav_database_binding_hash,
    nav_pool_etf_hash,
    nav_pool_hash,
)
from apps.data_center.application.personal_research_nav_ledger import SharedBatch, SharedCharge
from apps.data_center.application.personal_research_quote import QuoteMandate, quote_debits
from tests.unit.data_center.test_personal_research_nav_ledger import ACTOR, BINDING, BOOK
from tests.unit.test_review_personal_quote import (
    _CUTOFF,
    _DAY,
    _ROW,
    _capture,
    _receipt,
    _stage_scope,
)


def pool():
    members = tuple(
        replace(x, fund_code=f"{i:06d}." + ("SH" if i % 2 else "SZ"))
        for i, x in enumerate(BOOK.pool.members)
    )
    return replace(
        BOOK.pool,
        members=members,
        pool_hash=nav_pool_hash(BOOK.pool.pool_id, members),
        etf_hash=nav_pool_etf_hash(members),
    )


def plan():
    book = replace(BOOK, pool=pool())
    origin = replace(BINDING, pool=book.pool)
    binding = replace(origin, binding_hash=nav_database_binding_hash(origin))
    captures = []
    receipts = []
    for i, member in enumerate(book.pool.members):
        cap = _capture({**_ROW, "f12": member.fund_code[:6], "f13": i % 2})
        orig = _receipt(cap, member.fund_code)
        rid = uuid4()
        receipts.append(
            replace(orig, request_id=rid, audits=(replace(orig.audits[0], request_id=rid),))
        )
        captures.append(cap)
    scope = replace(
        _stage_scope(cap),
        asset_codes=frozenset(x.fund_code for x in book.pool.members),
        receipts=tuple(receipts),
    )
    return QuoteMandate(
        book=book,
        binding=binding,
        history=(),
        scope=scope,
        actor=ACTOR,
        reader_role="independent_quote_reader",
        operation_id=str(uuid4()),
        receipt_id="quote-24",
        audit_id="audit-24",
        authorization_hash="c" * 64,
        account_generation=3,
        process_id=18,
        backend_pid=42,
        transaction_id="77",
        valid_from=_CUTOFF - timedelta(seconds=3),
        valid_until=_CUTOFF + timedelta(minutes=10),
    ), tuple(captures)


def test_daily_keys_are_stable_across_new_requests_but_cannot_be_charged_twice():
    m, cs = plan()
    charges = quote_debits(m, cs, _CUTOFF)
    assert len(set(charges)) == 24
    assert {x.category for x in charges} == {"quote"}
    assert quote_debits(*plan(), _CUTOFF) == charges
    old = SharedBatch(str(uuid4()), "prior", "aud", _DAY, "d" * 64, "f" * 64, charges[:1])
    with pytest.raises(NavExecutionError):
        quote_debits(replace(m, history=(old,)), cs, _CUTOFF)
    other = replace(old, charges=(SharedCharge("valuation", "2" * 64),))
    assert quote_debits(replace(m, history=(other,)), cs, _CUTOFF) == charges


@pytest.mark.parametrize(
    "fault",
    [
        "member",
        "subset",
        "wrong_role",
        "expired",
        "duplicate",
        "same_database",
        "actor",
        "receipt",
        "money",
    ],
)
def test_reject_before_staging(fault):
    m, cs = plan()
    if fault == "member":
        m = replace(
            m,
            scope=replace(m.scope, asset_codes=m.scope.asset_codes - {"000001.SH"} | {"100001.SH"}),
        )
    elif fault == "subset":
        m = replace(m, scope=replace(m.scope, receipts=m.scope.receipts[:-1]))
        cs = cs[:-1]
    elif fault == "wrong_role":
        m = replace(m, reader_role=m.binding.writer_role)
    elif fault == "expired":
        m = replace(m, valid_until=_CUTOFF)
    elif fault == "duplicate":
        m = replace(m, scope=replace(m.scope, receipts=(m.scope.receipts[0],) * 24))
    elif fault == "same_database":
        b = replace(m.binding, target=m.binding.excluded[0].identity)
        m = replace(m, binding=replace(b, binding_hash=nav_database_binding_hash(b)))
    elif fault == "actor":
        m = replace(m, actor=replace(m.actor, tenant_id="someone-else"))
    elif fault == "receipt":
        other = SharedBatch(
            str(uuid4()),
            m.receipt_id,
            "other",
            _DAY,
            "d" * 64,
            "f" * 64,
            (SharedCharge("valuation", "a" * 64),),
        )
        m = replace(m, history=(other,))
    elif fault == "money":
        cap = _capture({**_ROW, "f2": 1.23456, "f12": "000000", "f13": 0})
        cs = (cap,) + cs[1:]
        r = replace(m.scope.receipts[0], body_sha256=cap.body_sha256)
        m = replace(m, scope=replace(m.scope, receipts=(r,) + m.scope.receipts[1:]))
    with pytest.raises((ValueError, NavExecutionError)):
        quote_debits(m, cs, _CUTOFF)
