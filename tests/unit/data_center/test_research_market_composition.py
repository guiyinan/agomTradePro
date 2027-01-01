"""A managed day constrains, but cannot itself authorize, a market close."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from apps.data_center.application.personal_research_nav_execution import NavExecutionError
from apps.data_center.publication_read_composition import active_research_publication
from apps.data_center.research_market_composition import ResearchMarketDay
from tests.unit.data_center.test_personal_research_nav_ledger import EMPTY, FIRST
from tests.unit.data_center.test_personal_research_nav_reconciliation import MANDATE
from tests.unit.data_center.test_personal_research_quote import plan
from tests.unit.test_review_personal_quote import _CLOSE, _CUTOFF


def test_one_quote_plan_cannot_substitute_for_another_ledger_or_operation():
    quote, _ = plan()
    day = ResearchMarketDay(
        quote.book,
        quote.binding.target,
        quote.scope.session,
        _CUTOFF,
        quote.operation_id,
        str(uuid4()),
        str(uuid4()),
    )
    day.check(quote)
    for other in (
        replace(day, quote_operation_id=str(uuid4())),
        replace(day, target=replace(day.target, database_oid=day.target.database_oid + 1)),
        replace(day, book=replace(day.book, ledger_id="different")),
    ):
        with pytest.raises(NavExecutionError):
            other.check(quote)
    with pytest.raises(NavExecutionError):
        replace(day, table_operation_id=day.quote_operation_id)
    with pytest.raises(NavExecutionError):
        replace(day, cutoff=_CLOSE - timedelta(microseconds=1))
    assert (
        active_research_publication(
            "equity.price.bar", "research-" + day.table_operation_id, day.cutoff
        )
        is None
    )


def test_nav_requires_the_approved_activation_and_cutoff():
    day = ResearchMarketDay(
        MANDATE.book,
        MANDATE.binding.target,
        FIRST.scope.nav_date,
        FIRST.at,
        str(uuid4()),
        str(uuid4()),
        FIRST.request.operation_id,
    )
    day.check(MANDATE)
    with pytest.raises(NavExecutionError):
        day.check(
            replace(MANDATE, pending=replace(FIRST, at=day.cutoff + timedelta(microseconds=1)))
        )
    with pytest.raises(NavExecutionError):
        replace(day, nav_operation_id=EMPTY.request.operation_id).check(
            replace(MANDATE, pending=EMPTY)
        )


def test_unbound_request_cannot_enter_the_publication_or_writer_path():
    from scripts.read_personal_market import read_personal_market
    from tests.unit.test_review_personal_l1 import SCOPE

    quote, _ = plan()
    day = ResearchMarketDay(
        quote.book,
        quote.binding.target,
        quote.scope.session,
        _CUTOFF,
        quote.operation_id,
        str(uuid4()),
        str(uuid4()),
    )
    with pytest.raises(ValueError, match="l1_market_scope"):
        read_personal_market(
            day=day,
            scope=SCOPE,
            archive=None,
            quote_archive=None,
            nav_source=None,
            calendars={},
            standard=None,
        )


def _book_entries():
    from tests.unit.data_center.test_personal_research_nav_ledger import batch

    q = replace(batch("quote", 24), operation_id=str(uuid4()), receipt_id="q", audit_id="q")
    t = replace(
        batch("daily_bar", 24),
        operation_id=str(uuid4()),
        receipt_id="t",
        audit_id="t",
        charges=(*batch("daily_bar", 24).charges, *batch("valuation", 14).charges),
    )
    n = replace(
        FIRST,
        meter=replace(FIRST.meter, quote_count=24, daily_bar_count=24, valuation_count=14),
    )
    return q, t, n, batch("q3", 140)


def test_only_the_confirmed_quarter_may_follow_the_original_nav():
    from apps.data_center.application.personal_research_nav_ledger import (
        replay_nav_ledger,
    )
    from apps.data_center.infrastructure.personal_research_nav_reconciliation import (
        _financial_state,
    )
    from tests.unit.data_center.test_research_financial_publication import _scope

    q, t, n, f = _book_entries()
    m = replace(MANDATE, history=(q, t), pending=n)
    prefix = replay_nav_ledger(m.book, (q, t, n))
    live = _financial_state(m, _scope(), f, (q, t, n, f))
    assert live.rows[:-1] == prefix.rows
    assert live.rows[-1].previous_hash == prefix.rows[-1].digest
    assert live.rows[-1].digest != prefix.rows[-1].digest
    assert live.head == prefix.head and live.charged == prefix.charged
    assert len(live.charged) == 10 and n.meter.q3_total_count == 0
    for bad in (
        (q, t, n),
        (q, t, f, n),
        (q, t, n, f, f),
        (q, t, n, replace(f, audit_hash="a" * 64)),
    ):
        with pytest.raises(ValueError):
            _financial_state(m, _scope(), f, bad)
    for bad_f in (
        replace(f, day=f.day + timedelta(days=1)),
        replace(f, charges=f.charges[:-1]),
    ):
        with pytest.raises(ValueError):
            _financial_state(m, _scope(), bad_f, (q, t, n, bad_f))


def test_nav_still_checks_original_approval_but_reopens_the_full_shared_head(
    monkeypatch,
):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from apps.data_center.application.personal_research_nav_ledger import (
        NavReadback,
        ServedNav,
        replay_nav_ledger,
    )
    from apps.data_center.infrastructure import personal_research_nav_reconciliation as rec
    from tests.unit.data_center.test_personal_research_nav_originals import material
    from tests.unit.data_center.test_personal_research_nav_reconciliation import (
        RESERVATION,
        WITNESS,
    )

    q, t, n, f = _book_entries()
    m = replace(MANDATE, history=(q, t), pending=n)
    prior = replay_nav_ledger(m.book, m.history)
    applied = replay_nav_ledger(m.book, (q, t, n))
    live = replay_nav_ledger(m.book, (q, t, n, f))
    head = applied.rows[-1].digest
    reservation = replace(RESERVATION, mandate=m, digest=head)
    at = n.at
    _, originals, _ = material()
    clocks = {a.primary_request_id: a.available_at for a in originals.availability}
    rows = tuple(
        ServedNav(
            raw.fund_code,
            raw.source,
            raw.nav_date,
            raw.nav_decimal,
            clocks[raw.request_id],
            raw.fetched_at,
        )
        for raw in (b.primary for b in originals.bindings)
    )
    assert len(rows) == 10
    receipt = NavReadback(
        n.request.operation_id,
        head,
        m.book.digest,
        m.binding.binding_hash,
        m.book.publication_key,
        n.request.target,
        at,
        at,
        at,
        rows,
    )
    witness = replace(WITNESS, digest=head, head_digest=head, readback=receipt)
    source = Mock()
    source.verify_external_write.return_value = True
    status = Mock(return_value="committed")
    read = Mock(return_value=(at, at, receipt.rows))
    monkeypatch.setattr(rec, "_transaction_status", status)
    monkeypatch.setattr(rec, "_reader_snapshot", lambda *a: nullcontext(at))
    monkeypatch.setattr(rec, "_read_finished_at", lambda: at)
    monkeypatch.setattr(rec, "_verify_readback", read)
    assert (
        rec._observe(source, reservation, prior, applied, witness, receipt, live)
        is rec.NavResolution.COMMITTED
    )
    status.assert_called_once_with(reservation, applied)
    read.assert_called_once_with(m, live, at, source)
    assert source.verify_external_write.call_count == 62
    assert (
        rec._observe(
            source,
            reservation,
            prior,
            applied,
            replace(witness, head_digest=live.rows[-1].digest),
            receipt,
            live,
        )
        is rec.NavResolution.CONFLICT
    )
    read.return_value = at, at, rows[:-1]
    with pytest.raises(NavExecutionError):
        rec._observe(source, reservation, prior, applied, witness, receipt, live)
    read.return_value = at, at, rows
    status.return_value = "aborted"
    with pytest.raises(NavExecutionError):
        rec._observe(source, reservation, prior, applied, witness, receipt, live)


def test_approved_stock_only_financial_group_keeps_etfs_missing_without_masking_failures():
    from unittest.mock import Mock

    from apps.equity.application.research_snapshot import _read_section
    from scripts.read_personal_market import _MarketReader

    standard = Mock()
    standard.get_financials.side_effect = ValueError("missing stock evidence")
    reader = _MarketReader("key", None, standard, financial_exclusions=frozenset({"510001.SH"}))

    def section(code):
        return _read_section(
            lambda: reader.get_financials(code, limit=20),
            required=True,
            evidence_kind="facts",
        )

    out = section("510001.SH")
    assert (
        out.status == "missing"
        and out.must_not_use_for_decision
        and out.block_reason_code == "section_evidence_missing"
    )
    standard.get_financials.assert_not_called()
    assert section("600001.SH").status == "failed"
    assert section("510002.SH").status == "failed"
