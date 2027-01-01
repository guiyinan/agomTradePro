"""Independent evidence comparisons preserve strict deployment and decision gates."""

import hashlib
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest

from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.equity.application.research_snapshot import (
    EquityResearchSnapshotRequest,
    EquityResearchSnapshotUseCase,
)
from scripts.review_personal_etf_close import verify_daily_bar_readback
from scripts.review_personal_l1 import (
    DailyMarketEvidence,
    FrozenResearchScope,
    FundEvidence,
    StockEvidence,
    compare_research_member,
    compare_research_pool,
)
from scripts.review_personal_quote import verify_close_quote_readback
from tests.unit import test_review_personal_etf_close as prices
from tests.unit import test_review_personal_financial as filings
from tests.unit import test_review_personal_quote as quotes
from tests.unit import test_review_personal_valuation as values
from tests.unit.data_center import test_financial_market_dates as reports
from tests.unit.equity.test_research_snapshot_use_case import FakeResearchSnapshotReader
from tests.unit.test_review_personal_financial import evidence as evidence

DAY = prices._DAY
END = prices._END
CODE = quotes._CODE
SCOPE = FrozenResearchScope(
    stocks=frozenset(),
    funds=frozenset({CODE}),
    period_end=DAY - timedelta(days=60),
    metrics=frozenset({"revenue"}),
)


def _runtime():
    return {
        "status": "blocked",
        "must_not_use_for_decision": True,
        "checks": {
            "runtime_state": {
                "status": "blocked",
                "runtime_status": "blocked",
                "must_not_use_for_decision": True,
                "block_reason_code": "decision_runtime_blocked",
            },
            **{
                k: {
                    "status": "blocked",
                    "must_not_use_for_decision": True,
                    "block_reason_code": "decision_readiness_blocked",
                    "blocked_by": "decision_runtime_blocked",
                }
                for k in ("core_coverage", "provider_capabilities", "decision_data")
            },
        },
    }


def _fixture(monkeypatch, *, mismatch=False, invalid=None, readiness=None):
    cap = quotes._capture(quotes._ROW)
    quote = quotes._published(monkeypatch, cap)
    price = 1.25 if mismatch else 1.239
    body = prices._body([*prices._ROW[:5], price, *prices._ROW[6:]])
    bar = replace(prices._bar_expected(), body_sha256=hashlib.sha256(body).hexdigest())
    reader = FakeResearchSnapshotReader()
    reader.identity = quote.identity.data
    reader.readiness = _runtime() if readiness is None else readiness
    reader.overrides.update(
        latest_quote=quote.sections["latest_quote"].data,
        price_history=prices._bar_snapshot(change={"close": price}).sections["price_history"].data,
    )
    for name in ("valuation", "financials"):
        reader.overrides[name] = {
            "rows": [],
            "blocked_reason": "canonical_publication_members_missing",
            "must_not_use_for_decision": True,
        }
    if invalid:
        reader.overrides[invalid] = {
            "rows": [],
            "blocked_reason": "conflict",
            "must_not_use_for_decision": True,
        }
    original = prices._nav_original()
    snap = EquityResearchSnapshotUseCase(reader).execute(EquityResearchSnapshotRequest(CODE))
    evidence = DailyMarketEvidence(
        snapshot=snap,
        receipt=quotes._receipt(cap),
        capture=cap,
        binding=quotes._binding(cap),
        bar=bar,
        bar_body=body,
        calendar=prices._calendar(),
    )
    return evidence, FundEvidence(original, prices._nav_payload(original))


def _compare(market, fund, scope=SCOPE):
    return compare_research_member(scope, market, fund, session=DAY, cutoff=END)


def test_real_snapshot_stays_blocked_when_etf_inputs_match(monkeypatch):
    market, fund = _fixture(monkeypatch)
    before = market.snapshot.to_payload()
    assert before["outcome"] == "blocked" and before["must_not_use_for_decision"] is True
    result = _compare(market, fund)
    assert result.compared_fields == 12 and result.must_not_use_for_decision
    assert result.snapshot_block_reason == "decision_readiness_blocked"

    assert result.days_credited == 0 and CODE not in repr(result)
    assert market.snapshot.to_payload() == before
    with pytest.raises(ValueError):
        verify_close_quote_readback(
            market.snapshot,
            market.capture,
            market.receipt,
            market.binding,
            calendar=market.calendar,
            cutoff=END,
        )
    with pytest.raises(ValueError):
        verify_daily_bar_readback(
            market.snapshot, market.bar, body=market.bar_body, calendar=market.calendar, cutoff=END
        )


@pytest.mark.parametrize("bad", ["latest_quote", "price_history", "financials", "valuation"])
def test_explicit_conflicts_are_never_an_exemption(monkeypatch, bad):
    with pytest.raises(ValueError):
        _compare(*_fixture(monkeypatch, invalid=bad))


@pytest.mark.parametrize(
    "bad",
    ["unknown_runtime", "missing_check", "detached", "unavailable", "active", "other_failure"],
)
def test_unknown_or_unrelated_global_failure_is_not_a_runtime_hold(monkeypatch, bad):
    r = _runtime()
    if bad == "unknown_runtime":
        r["checks"]["runtime_state"]["runtime_status"] = "other"
    if bad == "missing_check":
        del r["checks"]["core_coverage"]
    if bad == "detached":
        r["checks"]["decision_data"]["blocked_by"] = "another"
    if bad == "unavailable":
        r["checks"]["runtime_state"]["status"] = "error"
    if bad == "active":
        r["checks"]["runtime_state"]["runtime_status"] = "active"
    if bad == "other_failure":
        r["checks"]["decision_data"]["block_reason_code"] = "invalid_data"
    with pytest.raises(ValueError):
        _compare(*_fixture(monkeypatch, readiness=r))


def test_market_sources_must_agree_at_the_same_unadjusted_close(monkeypatch):
    with pytest.raises(ValueError, match="close_conflict"):
        _compare(*_fixture(monkeypatch, mismatch=True))


def test_missing_clock_and_wrong_scope_and_replayed_member(monkeypatch):
    m, f = _fixture(monkeypatch)
    bad_scope = replace(SCOPE, stocks=frozenset({CODE}), funds=frozenset())
    with pytest.raises(ValueError):
        _compare(m, f, bad_scope)
    with pytest.raises(ValueError):
        _compare(m, replace(f, original=replace(f.original, fund_code="111111.SH")))
    with pytest.raises(ValueError):
        _compare(replace(m, bar_body=m.bar_body + b" "), f)
    with pytest.raises(ValueError):
        _compare(replace(m, calendar=prices._calendar(is_open=False)), f)
    with pytest.raises(ValueError):
        _compare(replace(m, snapshot=replace(m.snapshot, must_not_use_for_decision=False)), f)
    rows = ((m, f),)
    result = compare_research_pool(SCOPE, rows, session=DAY, cutoff=END)
    assert (
        result.compared_fields == 12
        and result.members == 1
        and result.days_credited == 0
        and result.must_not_use_for_decision is True
    )
    for args in ((), rows + rows):
        with pytest.raises(ValueError):
            compare_research_pool(SCOPE, args, session=DAY, cutoff=END)
    with pytest.raises(ValueError):
        compare_research_pool(
            replace(SCOPE, stocks=frozenset({"111111.SH"})), rows, session=DAY, cutoff=END
        )
    f.payload["nav_data"][0].pop("available_at")
    with pytest.raises(ValueError):
        _compare(m, f)


@pytest.mark.parametrize("valuation_close", [1.239, 1.238, None, True, "1.239", 0])
def test_stock_uses_the_same_calendar_and_complete_filing(monkeypatch, evidence, valuation_close):
    e = evidence
    d = e.session
    t = e.cutoff
    code = e.asset_code
    end = t - timedelta(minutes=5)
    close = t.replace(hour=7, minute=0, second=0, microsecond=0)
    observed = close + timedelta(seconds=3)
    for k, v in {
        "_DAY": d,
        "_END": end,
        "_CUTOFF": t,
        "_CLOSE": close,
        "_OBS": observed,
        "_AUDIT": replace(quotes._AUDIT, created_at=end + timedelta(seconds=1)),
    }.items():
        monkeypatch.setattr(quotes, k, v)
    cap = quotes._capture(
        {"f2": 1.239, "f12": code[:6], "f13": 0, "f124": int(observed.timestamp())}
    )
    quote = quotes._published(monkeypatch, cap, code=code, kind="stock")
    monkeypatch.setattr(prices, "_DAY", d)
    monkeypatch.setattr(prices, "_END", t)
    day = d.strftime("%Y%m%d")
    raw = prices._body([code, day, *prices._ROW[2:5], 1.239, *prices._ROW[6:]])
    bar = replace(
        prices._bar_expected("daily"), asset_code=code, body_sha256=hashlib.sha256(raw).hexdigest()
    )
    history = prices._bar_snapshot(
        kind="stock",
        change={"asset_code": code, "close": 1.239},
        gate={"asset_code": code, "observed_at": close.isoformat(), "as_of": close.isoformat()},
    )
    rec, pointer = reports._calendar(
        exchange="SZSE",
        start=reports.NOTICE,
        end=d,
        open_dates=(reports.MONDAY, d),
        first_seen_at=t - timedelta(minutes=4),
        recorded_at=t - timedelta(minutes=3),
        published_at=t - timedelta(minutes=2),
    )
    rec = replace(rec, activation_id="renewed-calendar")
    pointer = replace(pointer, activation_id=rec.activation_id)
    e = replace(e, calendar=replace(e.calendar, record=rec, pointer=pointer))
    calendar = CurrentPublishedExchangeCalendar(record=rec, pointer=pointer, as_of=t)
    body = values._body([code, day, *values._ROW[2:5], valuation_close])
    multiple = replace(
        values.EXPECTED, session=d, completed_at=end, body_sha256=hashlib.sha256(body).hexdigest()
    )
    for k, v in {
        "END": end,
        "CUTOFF": t,
        "RAW": {**values.RAW, "trade_date": day},
        "EXPECTED": multiple,
    }.items():
        monkeypatch.setattr(values, k, v)
    reader = FakeResearchSnapshotReader()
    reader.identity = quote.identity.data
    reader.readiness = _runtime()
    reader.overrides.update(
        latest_quote=quote.sections["latest_quote"].data,
        price_history=history.sections["price_history"].data,
        financials=filings._snapshot(e).sections["financials"].data,
        valuation=values._snapshot(expected=multiple).sections["valuation"].data,
    )
    snap = EquityResearchSnapshotUseCase(reader).execute(EquityResearchSnapshotRequest(code))
    binding = replace(quotes._binding(cap, code), asset_type=quotes.AssetType.STOCK)
    m = DailyMarketEvidence(snap, quotes._receipt(cap, code), cap, binding, bar, raw, calendar)
    source = StockEvidence(multiple, body, e, Mock(verify=Mock(return_value=True)))
    scope = FrozenResearchScope(frozenset({code}), frozenset(), e.period_end, e.metrics)

    def check(frozen=scope, proof=source):
        return compare_research_pool(frozen, [(m, proof)], session=d, cutoff=t)

    if valuation_close != 1.239:
        with pytest.raises(ValueError, match="valuation_close_conflict"):
            check()
        source.verifier.verify.assert_not_called()
        return
    result = check()
    assert (
        result.compared_fields == 23
        and result.members == 1
        and result.days_credited == 0
        and result.must_not_use_for_decision
    )
    with pytest.raises(ValueError, match="l1_financial_binding"):
        check(replace(scope, metrics=frozenset({"unexpected"})))
    with pytest.raises(ValueError, match="l1_financial_binding"):
        check(proof=replace(source, financial=evidence))
    with pytest.raises(ValueError):
        check(proof=replace(source, body=body + b" "))
    with pytest.raises(ValueError):
        check(proof=replace(source, verifier=Mock(verify=Mock(return_value=False))))
    with pytest.raises(ValueError):
        filings._check(snap, e)
    with pytest.raises(ValueError):
        values.verify_valuation_readback(snap, multiple, body=body, calendar=calendar, cutoff=t)


@pytest.mark.parametrize("section", ["latest_quote", "price_history"])
def test_daily_nav_cannot_reuse_another_dataset_publication(monkeypatch, section):
    """Even individually matching research reads cannot share one publication across datasets."""
    market, fund = _fixture(monkeypatch)
    identity = "be326ae0-e0d2-46ce-aa98-2b020ad24786"
    if section == "latest_quote":
        market = replace(market, binding=replace(market.binding, publication_id=identity))
    else:
        market = replace(market, bar=replace(market.bar, publication_id=identity))
    market.snapshot.sections[section].data["publication_id"] = identity
    fund.payload["contract"]["publication_id"] = identity.upper()
    fund = replace(fund, original=replace(fund.original, publication_id=identity.upper()))
    assert _compare(market, fund).compared_fields == 12
    with pytest.raises(ValueError, match="l1_window_publication"):
        compare_research_pool(SCOPE, [(market, fund)], session=DAY, cutoff=END)


def test_duplicate_physical_receipt_and_calendar_drift_are_held(monkeypatch):
    m, f = _fixture(monkeypatch)
    other = "111111.SH"
    scope = replace(SCOPE, funds=frozenset({CODE, other}))
    duplicate = replace(m.receipt, asset_code=other)

    def run(second):
        compare_research_pool(scope, ((m, f), (second, f)), session=DAY, cutoff=END)

    with pytest.raises(ValueError, match="l1_quote_replay"):
        run(replace(m, receipt=duplicate))
    new = replace(duplicate, request_id=uuid4())
    with pytest.raises(ValueError, match="l1_calendar_drift"):
        run(replace(m, receipt=new, calendar=prices._calendar(is_open=False)))
    with pytest.raises(ValueError, match="l1_runtime_drift"):
        run(replace(m, receipt=new, snapshot=replace(m.snapshot, decision_readiness={})))


def test_dedicated_nav_consumes_confirmed_read_without_http_fallback(monkeypatch):
    from apps.data_center.application.personal_research_nav_execution import (
        nav_pool_etf_hash,
        nav_pool_hash,
    )
    from apps.data_center.application.personal_research_nav_ledger import NavReadback, ServedNav
    from tests.unit.data_center.test_personal_research_nav_execution import publication
    from tests.unit.data_center.test_personal_research_nav_ledger import BOOK
    from tests.unit.data_center.test_personal_research_nav_ledger import SCOPE as GROUP

    market, fund = _fixture(monkeypatch)
    stocks = tuple(f"60{i:04}.SH" for i in range(14))
    funds = tuple(f"{i:06}.SH" for i in range(10))
    members = tuple(
        sorted(
            (
                replace(m, fund_code=c, nav_source=fund.original.source if c in funds else None)
                for m, c in zip(BOOK.pool.members, stocks + funds, strict=True)
            ),
            key=lambda m: m.fund_code,
        )
    )
    pool = replace(
        BOOK.pool,
        members=members,
        pool_hash=nav_pool_hash(BOOK.pool.pool_id, members),
        etf_hash=nav_pool_etf_hash(members),
    )
    book = replace(BOOK, pool=pool)
    group = replace(
        GROUP,
        nav_date=DAY,
        members=tuple(
            replace(m, fund_code=c, source=fund.original.source)
            for m, c in zip(GROUP.members, funds, strict=True)
        ),
    )
    release = replace(
        publication(group, "b" * 64, 71), pool_hash=pool.pool_hash, etf_hash=pool.etf_hash
    )
    origin = replace(fund.original, publication_id=release.publication_id)
    rows = tuple(
        ServedNav(c, origin.source, DAY, origin.nav, origin.available_at, origin.fetched_at)
        for c in funds
    )
    batch = NavReadback(
        str(uuid4()),
        "a" * 64,
        book.digest,
        "b" * 64,
        book.publication_key,
        release,
        END - timedelta(seconds=2),
        END - timedelta(seconds=1),
        END,
        rows,
    )
    scope = replace(
        SCOPE,
        stocks=frozenset(stocks),
        funds=frozenset(funds),
        nav_book=book,
        reopen_nav=lambda day, cutoff: batch if (day, cutoff) == (DAY, END) else None,
    )
    observed = FundEvidence(origin, batch)
    assert _compare(market, observed, scope).compared_fields == 12

    # A dedicated quote/bar may only use the same independently retained
    # publication set. An ordinary reader must still reject the foreign key.
    from apps.data_center.domain.control_plane import (
        CanonicalPublication,
        CoverageSnapshot,
        PublicationState,
    )

    operation_id = str(uuid4())
    key = f"research-{operation_id}"
    sections = dict(market.snapshot.sections)
    for name in ("latest_quote", "price_history"):
        section = sections[name]
        sections[name] = replace(section, data={**section.data, "publication_key": key})
    isolated = replace(market, snapshot=replace(market.snapshot, sections=sections))
    with pytest.raises(ValueError):
        _compare(isolated, observed, scope)

    def retained(dataset, identity, digest, count):
        return CanonicalPublication(
            identity,
            dataset,
            key,
            "test",
            PublicationState.PUBLISHED,
            "test",
            digest,
            CoverageSnapshot("fixture", identity, count, count, count),
            member_count=count,
            as_of=END,
            published_at=END,
        )

    approved = (
        retained("equity.quote.snapshot", market.binding.publication_id, "1" * 64, 24),
        retained("equity.price.bar", market.bar.publication_id, market.bar.publication_hash, 24),
        retained("equity.valuation.fact", str(uuid4()), "2" * 64, 14),
    )
    dedicated = replace(scope, reopen_market=lambda day, cutoff: (operation_id, approved))
    assert _compare(isolated, observed, dedicated).compared_fields == 12
    with pytest.raises(ValueError, match="l1_market_publication"):
        _compare(
            isolated, observed, replace(scope, reopen_market=lambda *a: (str(uuid4()), approved))
        )
    with pytest.raises(ValueError, match="l1_market_publication"):
        _compare(
            isolated,
            observed,
            replace(
                scope,
                reopen_market=lambda *a: (
                    operation_id,
                    (
                        approved[0],
                        replace(approved[1], publication_hash="f" * 64),
                        approved[2],
                    ),
                ),
            ),
        )
    with pytest.raises(ValueError):
        _compare(market, observed, dedicated)

    from apps.data_center.application.personal_research_nav_execution import (
        nav_publication_members_hash,
    )

    prior = market.calendar.record.seal.snapshot.days[0].previous_open_date
    original = replace(
        origin,
        nav_date=prior,
        available_at=None,
        available_by=origin.fetched_at,
        l1_proof_hash="3" * 64,
    )
    group_members = (replace(release.members[0], nav_date=prior), *release.members[1:])
    mixed = replace(
        release,
        members=group_members,
        l1_previous_open=(prior, prior),
        members_hash=nav_publication_members_hash(group_members),
    )
    prior_row = replace(
        rows[0],
        nav_date=prior,
        available_at=None,
        available_by=origin.fetched_at,
        l1_proof_hash=original.l1_proof_hash,
    )
    mixed_read = replace(batch, publication=mixed, rows=(prior_row, *rows[1:]))
    proof = FundEvidence(original, mixed_read)
    reopened = replace(
        scope, reopen_nav=lambda day, cutoff: mixed_read if (day, cutoff) == (DAY, END) else None
    )
    assert _compare(market, proof, reopened).compared_fields == 12
    with pytest.raises(ValueError):
        _compare(
            market, replace(proof, original=replace(original, l1_proof_hash="4" * 64)), reopened
        )
    with pytest.raises(ValueError):
        _compare(market, replace(proof, original=replace(original, nav_date=DAY)), reopened)
    with pytest.raises(ValueError):
        _compare(market, observed)
    with pytest.raises(ValueError):
        _compare(market, fund, scope)
    with pytest.raises(ValueError):
        _compare(market, observed, replace(scope, reopen_nav=lambda *_: None))
    with pytest.raises(ValueError):
        _compare(market, observed, replace(scope, funds=frozenset(funds[:-1])))
    with pytest.raises(ValueError):
        _compare(
            market, replace(observed, payload=replace(batch, operation_id=str(uuid4()))), scope
        )
    for wrong in (
        replace(batch, publication_key="current"),
        replace(batch, operation_id=""),
        replace(batch, journal_digest=""),
        replace(batch, binding_hash=""),
        replace(batch, policy_hash="c" * 64),
        replace(batch, observed_at=END + timedelta(microseconds=1)),
        replace(batch, cutoff=END + timedelta(seconds=1)),
        replace(batch, rows=rows[:-1] + (rows[0],)),
        replace(batch, rows=(replace(rows[0], nav=origin.nav * 2), *rows[1:])),
    ):
        with pytest.raises(ValueError):
            _compare(
                market,
                FundEvidence(origin, wrong),
                replace(scope, reopen_nav=Mock(return_value=wrong)),
            )


def test_l1_original_only_uses_prior_open_with_separate_public_bound():
    from scripts.review_personal_etf_close import _verify_nav_original

    raw = prices._nav_original()
    prior = DAY - timedelta(days=1)
    bound = END - timedelta(minutes=20)
    original = replace(
        raw, nav_date=prior, available_at=None, available_by=bound, l1_proof_hash="a" * 64
    )
    _verify_nav_original(original, END, prices._calendar(), END, l1=True)
    for changed in (
        replace(original, available_by=None),
        replace(original, available_by=END + timedelta(seconds=1)),
        replace(original, l1_proof_hash=None),
        replace(original, nav_date=prior - timedelta(days=1)),
    ):
        with pytest.raises(ValueError):
            _verify_nav_original(changed, END, prices._calendar(), END, l1=True)
    with pytest.raises(ValueError):
        _verify_nav_original(original, END, prices._calendar(), END)
