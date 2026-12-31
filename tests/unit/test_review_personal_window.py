"""Replay synthetic observations only. These tests cannot award L1 session credit."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import pytest

from scripts import review_personal_l1 as daily
from scripts.review_personal_financial import verify_amendment_review
from scripts.review_personal_window import SessionReadback, compare_five_sessions
from tests.unit import test_review_personal_etf_close as prices
from tests.unit import test_review_personal_financial as filings
from tests.unit import test_review_personal_l1 as pool
from tests.unit import test_review_personal_quote as quotes
from tests.unit import test_review_personal_valuation as values
from tests.unit.test_review_personal_financial import evidence as evidence

SHA = "a" * 40
SCOPE_HASH = "b" * 64
START = date(2026, 12, 17)
DAYS = tuple(START + timedelta(days=n) for n in (0, 1, 4, 5, 6))
CODES = ("000000.SH", "000000.SZ")
SCOPE = replace(pool.SCOPE, funds=frozenset(CODES))
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


def _calendar(venue, day, prev, cutoff):
    base = prices._calendar(exchange=venue, day=day, cutoff=cutoff)
    seal = base.record.seal
    source = seal.snapshot
    entry = prices.ExchangeCalendarDay(venue, day, True, prev)
    snapshot = prices.make_exchange_calendar_snapshot(
        replace(source.candidate, days=(entry,)),
        snapshot_id=source.snapshot_id,
        recorded_at=source.recorded_at,
    )
    member = prices._member_reference(
        snapshot,
        dataset=seal.dataset,
        natural_key=prices.calendar_snapshot_natural_key(venue, day, day),
    )
    record = prices._record(
        seal=prices._seal(snapshot=snapshot, dataset=seal.dataset, member_reference=member)
    )
    return replace(base, record=record, pointer=prices._pointer(record))


@pytest.fixture
def series(monkeypatch):
    market, fund = pool._fixture(monkeypatch)
    previous = START - timedelta(days=1)
    days = []
    for day in DAYS:
        cutoff = datetime.combine(day, NOW.time(), UTC) - timedelta(minutes=15)
        pairs = []
        for code, venue in zip(CODES, ("SSE", "SZSE"), strict=True):
            receipt = replace(market.receipt, asset_code=code, session=day, request_id=uuid4())
            calendar = _calendar(venue, day, previous, cutoff)
            audit = replace(
                market.binding.raw_audit, raw_audit_id=str(1 + len(days) * 2 + len(pairs))
            )
            binding = replace(
                market.binding,
                raw_audit=audit,
                audit_reference=audit.exact_reference(),
                publication_id=f"quote-{day}",
            )
            bar = replace(market.bar, publication_id=f"bar-{day}")
            day_fund = replace(fund, original=replace(fund.original, publication_id=f"nav-{day}"))
            pairs.append(
                (
                    replace(market, receipt=receipt, calendar=calendar, binding=binding, bar=bar),
                    day_fund,
                )
            )
        days.append(
            SessionReadback(
                SHA, SCOPE_HASH, day, cutoff, cutoff + timedelta(minutes=1), tuple(pairs)
            )
        )
        previous = day
    return days


@pytest.fixture
def compared(series, monkeypatch):
    # Only replace the per-member source replay. The actual pool and formal calendars still run.
    monkeypatch.setattr(
        daily, "compare_research_member", lambda *a, **k: daily.DataComparison(12, 1, "")
    )
    return series


def _run(days):
    return compare_five_sessions(
        SCOPE, days, candidate=SHA, scope_sha256=SCOPE_HASH, reviewed_at=NOW
    )


def test_open_predecessor_across_weekend_and_no_authority(compared):
    result = _run(compared)
    assert result.sessions == DAYS
    assert result.fields_per_session == 24
    assert result.days_credited == 0 and result.must_not_use_for_decision is True


def test_counts_cannot_replace_real_source_replay(series):
    with pytest.raises(ValueError):
        _run(series)


@pytest.mark.parametrize("drift", [None, "publication_id", "published_at"])
def test_one_nav_publication_per_session_across_exchanges(series, monkeypatch, drift):
    # Isolate the price replay. Both NAV rows still pass the real individual verifier.
    monkeypatch.setattr(daily, "_compare_market", lambda *args: None)
    for i, row in enumerate(series):
        pairs = []
        batch = str(uuid4())
        for j, (market, fund) in enumerate(row.reads):
            changed = i == 3 and j == 1
            identity = batch.upper() if j else batch
            if changed and drift == "publication_id":
                identity = str(uuid4())
            original = replace(
                fund.original,
                fund_code=market.receipt.asset_code,
                nav_date=row.session,
                publication_id=identity,
                available_at=row.cutoff - timedelta(minutes=30 + j),
                fetched_at=row.cutoff - timedelta(minutes=10 + j),
            )
            payload = prices._nav_payload(original)
            published = row.cutoff - timedelta(minutes=1)
            if changed and drift == "published_at":
                published -= timedelta(microseconds=1)
            if j:
                published = published.astimezone(timezone(timedelta(hours=8)))
            payload["contract"]["published_at"] = published.isoformat()
            member = daily.FundEvidence(original, payload)
            result = daily.compare_research_member(
                SCOPE, market, member, session=row.session, cutoff=row.cutoff
            )
            assert result.compared_fields == 12
            pairs.append((market, member))
        series[i] = replace(row, reads=tuple(pairs))

    target = series[3]

    def single():
        return daily.compare_research_pool(
            SCOPE, target.reads, session=target.session, cutoff=target.cutoff
        )

    if drift is None:
        assert single().compared_fields == 24
        assert _run(series).days_credited == 0
    else:
        for compare in (single, lambda: _run(series)):
            with pytest.raises(ValueError, match="l1_nav_publication_drift"):
                compare()


@pytest.mark.parametrize("case", ["missing", "extra", "reorder", "repeated", "partial", "replay"])
def test_no_trimming_sorting_or_receipt_reuse(compared, case):
    if case == "missing":
        compared.pop(2)
    elif case == "extra":
        compared.append(compared[-1])
    elif case == "reorder":
        compared[1], compared[2] = compared[2], compared[1]
    elif case == "repeated":
        compared[2] = compared[1]
    elif case == "partial":
        compared[2] = replace(compared[2], reads=compared[2].reads[:1])
    else:
        m, fund = compared[2].reads[0]
        old = compared[0].reads[1][0].receipt.request_id
        replay = replace(m, receipt=replace(m.receipt, request_id=old))
        compared[2] = replace(compared[2], reads=((replay, fund), compared[2].reads[1]))
    with pytest.raises(ValueError):
        _run(compared)


@pytest.mark.parametrize(
    "change",
    [
        {"candidate": "c" * 40},
        {"scope_sha256": "d" * 64},
        {"cutoff": NOW},
        {"recorded_at": NOW},
        {"recorded_at": NOW.replace(tzinfo=None)},
        {"recorded_at": NOW.replace(day=21, hour=3)},
    ],
)
def test_no_rebinding_or_late_recording(compared, change):
    compared[2] = replace(compared[2], **change)
    with pytest.raises(ValueError):
        _run(compared)


def test_first_day_rejects_conflicting_exchange_predecessors(compared):
    row = compared[0]
    first, (market, fund) = row.reads
    calendar = _calendar("SZSE", row.session, date(2026, 12, 15), row.cutoff)
    reads = (first, (replace(market, calendar=calendar), fund))
    compared[0] = replace(row, reads=reads)

    with pytest.raises(ValueError, match="l1_window_gap"):
        _run(compared)
    with pytest.raises(ValueError, match="l1_window_gap"):
        daily.compare_research_pool(SCOPE, reads, session=row.session, cutoff=row.cutoff)


@pytest.mark.parametrize("indices", [(0,), (1,), (0, 1)])
def test_exchange_gap_on_one_or_both_venues(compared, indices):
    row = compared[2]
    pairs = list(row.reads)
    for i in indices:
        market, other = pairs[i]
        calendar = _calendar(("SSE", "SZSE")[i], row.session, DAYS[0], row.cutoff)
        pairs[i] = (replace(market, calendar=calendar), other)
    compared[2] = replace(row, reads=tuple(pairs))
    with pytest.raises(ValueError):
        _run(compared)


def test_cannot_replay_a_future_observation(compared):
    compared[-1] = replace(compared[-1], recorded_at=NOW + timedelta(seconds=1))
    with pytest.raises(ValueError):
        _run(compared)


def _session(monkeypatch, day, previous, index, reuse):
    """Create independent source bytes, captures and research sections for one ETF."""
    cutoff = datetime.combine(day, prices._END.time(), UTC)
    close = cutoff.replace(hour=7)
    observed = close + timedelta(seconds=3)
    end = cutoff - timedelta(minutes=5)
    request = uuid4()
    with monkeypatch.context() as context:
        for name, value in {
            "_DAY": day,
            "_CLOSE": close,
            "_OBS": observed,
            "_END": end,
            "_CUTOFF": cutoff,
            "_RUN": uuid4(),
            "_INGESTED": uuid4(),
            "_BATCH": uuid4(),
            "_REQUEST": request,
            "_ROW": {**quotes._ROW, "f124": int(observed.timestamp())},
            "_AUDIT": replace(
                quotes._AUDIT, request_id=request, created_at=end + timedelta(seconds=1)
            ),
        }.items():
            context.setattr(quotes, name, value)
        context.setattr(prices, "_DAY", day)
        context.setattr(prices, "_END", cutoff)
        context.setattr(prices, "_ROW", [pool.CODE, day.strftime("%Y%m%d"), *prices._ROW[2:]])
        market, fund = pool._fixture(context)

    def identity(kind):
        return 1 if index == 5 and reuse == kind else index

    audit = replace(market.binding.raw_audit, raw_audit_id=str(identity("audit")))
    quote_id = f"quote-{identity('quote')}"
    bar_id = f"bar-{identity('bar')}"
    nav_id = f"nav-{identity('nav')}"
    binding = replace(
        market.binding,
        raw_audit=audit,
        audit_reference=audit.exact_reference(),
        publication_id=quote_id,
    )
    market.snapshot.sections["latest_quote"].data["publication_id"] = quote_id
    market.snapshot.sections["price_history"].data["publication_id"] = bar_id
    market = replace(
        market,
        binding=binding,
        calendar=_calendar("SSE", day, previous, cutoff),
        bar=replace(market.bar, publication_id=bar_id),
    )
    fund.payload["contract"]["publication_id"] = nav_id
    fund = replace(fund, original=replace(fund.original, publication_id=nav_id))
    result = daily.compare_research_pool(pool.SCOPE, [(market, fund)], session=day, cutoff=cutoff)
    assert result.compared_fields == 12 and result.days_credited == 0
    return SessionReadback(
        SHA, SCOPE_HASH, day, cutoff, cutoff + timedelta(minutes=1), ((market, fund),)
    )


@pytest.mark.parametrize("reuse", [None, "audit", "quote", "bar", "nav"])
def test_independent_daily_reads_cannot_recycle_audit_or_publication(monkeypatch, reuse):
    """Every single-day comparison succeeds, including the individually consistent replays."""
    days = [
        _session(monkeypatch, day, DAYS[i - 1] if i else START - timedelta(days=1), i + 1, reuse)
        for i, day in enumerate(DAYS)
    ]

    def compare():
        return compare_five_sessions(
            pool.SCOPE, days, candidate=SHA, scope_sha256=SCOPE_HASH, reviewed_at=NOW
        )

    if reuse:
        reason = "l1_window_audit" if reuse == "audit" else "l1_window_publication"
        with pytest.raises(ValueError, match=reason):
            compare()
    else:
        result = compare()
        assert result.sessions == DAYS and result.fields_per_session == 12
        assert result.days_credited == 0 and result.must_not_use_for_decision is True


def test_different_requests_cannot_share_one_audit_in_a_session(compared):
    row = compared[1]
    (first, fund), (second, other) = row.reads
    reused = replace(second.binding.raw_audit, raw_audit_id=first.binding.raw_audit.raw_audit_id)
    binding = replace(second.binding, raw_audit=reused, audit_reference=reused.exact_reference())
    compared[1] = replace(row, reads=((first, fund), (replace(second, binding=binding), other)))
    with pytest.raises(ValueError, match="l1_window_audit"):
        daily.compare_research_pool(
            SCOPE, compared[1].reads, session=row.session, cutoff=row.cutoff
        )
    with pytest.raises(ValueError, match="l1_window_audit"):
        _run(compared)


def test_daily_publication_uuid_case_cannot_hide_reuse(compared):
    identity = "be326ae0-e0d2-46ce-aa98-2b020ad24786"
    for i, publication in ((0, identity), (3, identity.upper())):
        row = compared[i]
        market, other = row.reads[0]
        binding = replace(market.binding, publication_id=publication)
        compared[i] = replace(row, reads=((replace(market, binding=binding), other), row.reads[1]))
    with pytest.raises(ValueError, match="l1_window_publication"):
        _run(compared)


@pytest.mark.parametrize("repeat_valuation", [False, True])
def test_quarterly_report_can_persist_but_daily_valuation_cannot(
    compared, monkeypatch, evidence, repeat_valuation
):
    """Exercise cross-day joins after the individual read comparisons."""
    scope = replace(SCOPE, stocks=frozenset({CODES[1]}), funds=frozenset({CODES[0]}))

    def compare_member(_, market, member, *, session, cutoff):
        if market.receipt.asset_code in scope.funds:
            return daily.DataComparison(12, 1, "")
        report = member.financial
        review = report.reopen_amendments(report.filing, cutoff)
        verify_amendment_review(report.filing, cutoff, review)
        return daily.DataComparison(14, 1, "")

    def reopen(filing, cutoff):
        review = filings._review(filing, cutoff)
        n = cutoff.date().toordinal() * 2
        return replace(
            review,
            first=replace(review.first, request_sha256=f"{n:064x}"),
            second=replace(review.second, request_sha256=f"{n+1:064x}"),
        )

    monkeypatch.setattr(daily, "compare_research_member", compare_member)
    evidence = replace(evidence, reopen_amendments=reopen)
    verifier = Mock()
    for i, row in enumerate(compared):
        first, (market, _) = row.reads
        valuation = replace(
            values.EXPECTED,
            asset_code=CODES[1],
            session=row.session,
            publication_id=f"valuation-{0 if i==4 and repeat_valuation else i}",
        )
        stock = daily.StockEvidence(valuation, values.BODY, evidence, verifier)
        compared[i] = replace(row, reads=(first, (market, stock)))

    def compare():
        return compare_five_sessions(
            scope, compared, candidate=SHA, scope_sha256=SCOPE_HASH, reviewed_at=NOW
        )

    if repeat_valuation:
        with pytest.raises(ValueError, match="l1_window_publication"):
            compare()
    else:
        result = compare()
        assert result.fields_per_session == 26 and result.days_credited == 0
    verifier.assert_not_called()


@pytest.mark.parametrize(
    ("sessions", "reuse"),
    [(days, case) for days in (1, 5) for case in (None, "other_issuer", "other_pass", "missing")]
    + [(5, "prior_day"), (1, "imbalanced"), (1, "morning"), (5, "morning")],
)
def test_listing_requests_belong_to_one_issuer_and_day(
    compared, monkeypatch, evidence, reuse, sessions
):
    """The quarterly filing persists, but the two daily queries must be distinct."""
    scope = replace(SCOPE, stocks=frozenset(CODES), funds=frozenset())
    compared = compared[:sessions]
    count = len(CODES) * sessions
    opened = []

    def compare_member(_, market, stock, *, session, cutoff):
        if reuse == "missing" and len(opened) == count - 1:
            return daily.DataComparison(14, 1, "")
        e = stock.financial
        # Two pairs for the first issuer and none for the second still sum to four requests.
        repeats = (0 if opened else 2) if reuse == "imbalanced" else 1
        for _ in range(repeats):
            review = e.reopen_amendments(e.filing, cutoff)
            verify_amendment_review(e.filing, cutoff, review)
        return daily.DataComparison(14, 1, "")

    monkeypatch.setattr(daily, "compare_research_member", compare_member)

    def reopen(filing, cutoff):
        opened.append((filing.asset_code, cutoff))
        review = filings._review(filing, cutoff)
        if filing.exchange == "SSE":
            (row,) = review.first.notices
            notices = (replace(row, sse_file_type=0),)
            review = replace(
                review,
                first=replace(review.first, notices=notices),
                second=replace(review.second, notices=notices),
            )
        n = len(opened) * 2
        first, second = n, n + 1
        if len(opened) == count:
            if reuse == "other_issuer":
                first = n - 2
            elif reuse == "prior_day":
                second = n - 3
            elif reuse == "other_pass":
                first = n - (1 if sessions == 1 else 3)
            elif reuse == "morning":
                review = replace(
                    review, first=replace(review.first, completed_at=cutoff.replace(hour=2))
                )
        return replace(
            review,
            first=replace(review.first, request_sha256=f"{first:064x}"),
            second=replace(review.second, request_sha256=f"{second:064x}"),
        )

    for i, row in enumerate(compared):
        pairs = []
        for market, _ in row.reads:
            code = market.receipt.asset_code
            filing = replace(evidence.filing, asset_code=code)
            if code.endswith(".SH"):
                filing = replace(filing, exchange="SSE", szse_listing=None)
            financial = replace(
                evidence,
                filing=filing,
                asset_code=code,
                session=row.session,
                cutoff=row.cutoff,
                reopen_amendments=reopen,
            )
            valuation = replace(
                values.EXPECTED,
                asset_code=code,
                session=row.session,
                publication_id=f"valuation-{i}",
            )
            pairs.append((market, daily.StockEvidence(valuation, values.BODY, financial, Mock())))
        compared[i] = replace(row, reads=tuple(pairs))

    def compare():
        if sessions == 1:
            (row,) = compared
            return daily.compare_research_pool(
                scope, row.reads, session=row.session, cutoff=row.cutoff
            )
        return compare_five_sessions(
            scope, compared, candidate=SHA, scope_sha256=SCOPE_HASH, reviewed_at=NOW
        )

    if reuse == "morning":
        with pytest.raises(ValueError, match="financial_amendment_hold"):
            compare()
    elif reuse:
        with pytest.raises(ValueError, match="l1_window_listing"):
            compare()
    else:
        assert compare().days_credited == 0
    expected = [(code, day.cutoff) for day in compared for code in CODES]
    if reuse == "imbalanced":
        assert opened == [expected[0]] * 2
    else:
        assert opened == (expected[:-1] if reuse == "missing" else expected)
