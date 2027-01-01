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


def _served_rows(originals):
    from apps.data_center.application.personal_research_nav_ledger import ServedNav

    clocks = {a.primary_request_id: a.available_at for a in originals.availability}
    return tuple(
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


def test_nav_still_checks_original_approval_but_reopens_the_full_shared_head(
    monkeypatch,
):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from apps.data_center.application.personal_research_nav_ledger import (
        NavReadback,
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
    rows = _served_rows(originals)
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


def _same_pool_nav(monkeypatch, quote):
    """Generate the existing synthetic NAV responses for the quote pool before hashing."""
    from apps.data_center.application.personal_research_nav_execution import (
        NavMeterKey,
        nav_execution_request_hash,
    )
    from apps.data_center.application.personal_research_nav_group import ApprovedNavMember
    from tests.unit.data_center import test_personal_research_nav_group as groups
    from tests.unit.data_center import test_personal_research_nav_originals as originals

    pool = quote.book.pool
    funds = iter(m for m in pool.members if m.nav_source)
    with monkeypatch.context() as samples:
        samples.setattr(
            groups,
            "ApprovedNavMember",
            lambda _, source: ApprovedNavMember(next(funds).fund_code, source),
        )
        scope, requests, bindings, availability, times, _ = groups.fixture(quote.scope.session)
        times = replace(times, published_at=_CUTOFF - timedelta(seconds=1), cutoff=_CUTOFF)
        trust = groups.SyntheticTrust(scope, requests, bindings, times)
        samples.setattr(
            originals, "fixture", lambda: (scope, requests, bindings, availability, times, trust)
        )
        target, evidence, group = originals.material()
    target = replace(target, pool_hash=pool.pool_hash, etf_hash=pool.etf_hash)
    request = replace(FIRST.request, target=target)
    pins = {"scope_hash": scope.scope_hash, "group_hash": group.manifest_hash}
    lease = replace(
        FIRST.lease,
        **pins,
        database_binding_hash=quote.binding.binding_hash,
        request_hash=nav_execution_request_hash(request),
        checked_at=times.issued_at,
        acquired_at=times.issued_at,
        valid_until=quote.valid_until,
    )
    meter = replace(
        FIRST.meter,
        **pins,
        nav_date=scope.nav_date,
        nav_keys=tuple(
            NavMeterKey(m.fund_code, m.nav_date, m.source, m.fact_content_hash)
            for m in target.members
        ),
        quote_count=24,
        daily_bar_count=24,
        valuation_count=14,
    )
    nav = replace(
        FIRST,
        scope=scope,
        group=group,
        request=request,
        lease=lease,
        meter=meter,
        at=times.published_at,
    )
    return nav, replace(evidence, publication=target)


def test_sealed_market_reopens_originals_and_rechecks_the_tail_on_exit(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock, call

    from apps.data_center import research_market_composition as market
    from apps.data_center.application.personal_research_nav_execution import (
        nav_database_binding_hash,
        nav_execution_lease_hash,
    )
    from apps.data_center.application.personal_research_nav_ledger import (
        NavReadback,
        replay_nav_ledger,
    )
    from apps.data_center.application.personal_research_quote import quote_debits
    from apps.data_center.application.research_table_settlement import TableMandate
    from apps.data_center.infrastructure import personal_research_nav_reconciliation as rec
    from apps.data_center.infrastructure import research_market_publication as published
    from scripts.read_personal_market import _funds
    from tests.unit import test_review_personal_quote as quotes
    from tests.unit.data_center.test_personal_research_nav_reconciliation import (
        RESERVATION,
        WITNESS,
    )
    from tests.unit.data_center.test_research_close_tables import decode_close_tables, sample

    qm, bodies = plan()
    n, originals = _same_pool_nav(monkeypatch, qm)
    q, t, _, _ = _book_entries()
    day = ResearchMarketDay(
        qm.book,
        qm.binding.target,
        qm.scope.session,
        _CUTOFF,
        qm.operation_id,
        t.operation_id,
        n.request.operation_id,
    )

    def role(name):
        binding = replace(qm.binding, writer_role=name)
        return replace(binding, binding_hash=nav_database_binding_hash(binding))

    nav_binding = qm.binding
    qm = replace(qm, binding=role("quote_writer"))
    q = replace(
        q,
        day=day.session,
        operation_id=qm.operation_id,
        receipt_id=qm.receipt_id,
        audit_id=qm.audit_id,
        authorization_hash=qm.authorization_hash,
        charges=quote_debits(qm, bodies, day.cutoff),
    )
    pool, scope, captures, prices = sample(day.session, day.book.pool)
    decoded = decode_close_tables(pool, scope, captures, prices, _CUTOFF)
    t = replace(t, day=day.session, charges=decoded.charges)
    tm = TableMandate(
        day.book,
        role("table_writer"),
        (q,),
        scope,
        qm.actor,
        "table_reader",
        "issuer",
        t.operation_id,
        t.receipt_id,
        t.audit_id,
        t.authorization_hash,
        q.operation_id,
        qm.account_generation,
        19,
        43,
        "78",
        qm.valid_from,
        qm.valid_until,
    )
    nm = replace(MANDATE, book=day.book, binding=nav_binding, history=(q, t), pending=n)
    history = (q, t, n)
    state = replay_nav_ledger(day.book, history)
    head = state.rows[-1].digest
    rows = _served_rows(originals)
    receipt = NavReadback(
        day.nav_operation_id,
        head,
        day.book.digest,
        nm.binding.binding_hash,
        day.book.publication_key,
        n.request.target,
        n.at,
        n.at,
        day.cutoff,
        rows,
    )
    source = Mock()
    source.reopen.return_value = replace(RESERVATION, mandate=nm, digest=head)
    source.witness.return_value = replace(
        WITNESS,
        lease_hash=nav_execution_lease_hash(n.lease),
        digest=head,
        head_digest=head,
        readback=receipt,
    )
    source.open_group.side_effect = {originals.publication.publication_id: originals}.get
    source.independent_reader.side_effect = nullcontext
    source.verify_external_write.side_effect = lambda b, batch, item: (
        b == day.book and batch in (q, t) and item in batch.charges
    )
    monkeypatch.setattr(rec, "_reader_snapshot", lambda *args: nullcontext(day.cutoff))
    monkeypatch.setattr(rec, "_transaction_status", lambda *args: "committed")
    monkeypatch.setattr(rec, "_read_finished_at", lambda: day.cutoff)

    def served(mandate, replay, at, archive):
        assert mandate == nm and replay == state and at == day.cutoff and archive is source
        evidence = market._originals(mandate, replay.head.current.publication, archive)
        return evidence.times.published_at, evidence.times.cutoff, _served_rows(evidence)

    monkeypatch.setattr(rec, "_verify_readback", served)

    bindings = []
    for i, (body, request) in enumerate(zip(bodies, qm.scope.receipts, strict=True), 1):
        with monkeypatch.context() as samples:
            samples.setattr(quotes, "_REQUEST", request.request_id)
            for key in ("_RUN", "_INGESTED", "_BATCH"):
                samples.setattr(quotes, key, uuid4())
            binding = quotes._binding(body, request.asset_code)
        audit = replace(binding.raw_audit, raw_audit_id=str(100 + i))
        bindings.append(replace(binding, raw_audit=audit, audit_reference=audit.exact_reference()))
    staged = SimpleNamespace(
        payloads=tuple(b.payload_reference for b in bindings),
        audits=tuple(b.audit_reference for b in bindings),
    )
    qa, ta = Mock(), Mock()
    qa.reopen.return_value = (qm, bodies, SimpleNamespace(batch=q, staged=staged), history)
    ta.reopen.return_value = (tm, captures, SimpleNamespace(batch=t, decoded=decoded), history)
    selection = SimpleNamespace(
        day=day.session,
        journal_head=head,
        quote_operation_id=qm.operation_id,
        table_operation_id=tm.operation_id,
        rows=tuple(SimpleNamespace(asset_code=b.code) for b in decoded.bars),
    )
    snapshot = SimpleNamespace(market=selection, publications=object())
    opened = Mock(side_effect=lambda **kwargs: nullcontext(snapshot))
    monkeypatch.setattr(published, "open_published_research_market", opened)
    clock = Mock(return_value=day.cutoff)
    monkeypatch.setattr(market, "_read_finished_at", clock)
    contract = SimpleNamespace(key=qm.scope.dataset, freshness_seconds=14400)
    monkeypatch.setattr(
        market,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(get_active={contract.key.value: contract}.get),
    )
    landing = {b.payload_reference.payload_id: b.retained_payload for b in bindings}
    records = {b.audit_reference.raw_audit_id: b.raw_audit for b in bindings}
    monkeypatch.setattr(market.RawLandingRepository, "get_by_id", lambda _, pk: landing.get(pk))
    monkeypatch.setattr(market.RawAuditRepository, "get_by_id", lambda _, pk: records.get(pk))
    db = SimpleNamespace(atomic_blocks=[object()])
    monkeypatch.setattr(market, "connections", {"default": db})
    retained = Mock(return_value=receipt)

    def read():
        return market.open_research_market(
            day=day,
            quote_archive=qa,
            archive=ta,
            nav_source=source,
            reopen_nav=retained,
            calendars={k: quotes._calendar(k) for k in ("SSE", "SZSE")},
        )

    with read() as result:
        assert result.market.journal_head == result.nav.journal_digest == head
        assert result.captures == captures and result.quote_age_limit == contract.freshness_seconds
        assert result.publications is snapshot.publications
        for (raw, audit), receipt_q, binding, body in zip(
            result.quote_originals, qm.scope.receipts, bindings, bodies, strict=True
        ):
            observed = replace(binding, retained_payload=raw, raw_audit=audit)
            assert quotes.reopen_close_quote_capture(receipt_q, observed, cutoff=day.cutoff) == body
        funds = _funds(result)
        assert set(funds) == {m.fund_code for m in pool.members if m.nav_source}
        for row in result.nav.rows:
            fund = funds[row.fund_code]
            assert fund.payload is receipt and fund.original.nav == row.nav
            assert fund.original.available_at == row.available_at <= day.cutoff
        assert market._research_read.get() == (snapshot, day.cutoff, db.atomic_blocks[0])
    assert market._research_read.get() is None
    assert retained.call_args_list == [call(day.session, day.cutoff)] * 2
    opened.assert_called_once_with(
        operation_id=t.operation_id, archive=ta, quote_archive=qa, as_of=day.cutoff
    )
    assert source.verify_external_write.call_count == 2 * (24 + 24 + 14)
    with pytest.raises(NavExecutionError, match="market archives changed"):
        with read():
            retained.return_value = None
    assert market._research_read.get() is None
