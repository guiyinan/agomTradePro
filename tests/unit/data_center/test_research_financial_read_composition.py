"""Tests for Q3 reopen composition, formal pool readback and its management command."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.data_center import research_financial_pool_read_composition as script
from apps.data_center import research_financial_read_composition as comp
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
)
from apps.data_center.application.personal_research_financial import (
    ResearchFinancialAccess,
    ResearchFinancialRelease,
    prepare_research_financial_candidate,
    review_research_dates,
)
from apps.data_center.application.personal_research_nav_execution import NavPoolKind
from apps.data_center.application.personal_research_nav_ledger import NavReadback
from apps.data_center.application.publication_activation import PublicationActivationRequest
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.research_market_composition import ResearchMarketDay
from core.integration.data_center_audit import AuditScopeRef
from scripts.review_personal_l1 import DataComparison
from scripts.review_personal_window import SessionReadback
from tests.unit.data_center.test_personal_research_nav_ledger import batch
from tests.unit.data_center.test_research_financial_publication import (
    _publication_observation,
    financial_scope_and_read,
)


def _make_release():
    scope, read = financial_scope_and_read(continuous=True)
    index = "d" * 64
    dates = review_research_dates(scope, read, index)
    target = prepare_research_financial_candidate(
        scope, read, date_contract=dates, index_sha256=index
    )
    pairs = tuple(pair.evidence for pair in read.pairs)
    observation = replace(
        _publication_observation(target.publication, read),
        raw_audit_id=pairs[0].main.raw_audit_id,
        scope=AuditScopeRef(scope.book.tenant_id, scope.book.owner_id),
    )
    request = PublicationActivationRequest(
        target.publication.dataset_key,
        scope.publication_key,
        target.publication.publication_id,
        target.publication.publication_hash,
        "q3-composition-activation",
        observation,
    )
    release = ResearchFinancialRelease(
        scope,
        request,
        batch("q3", 140),
        read.binding,
        read.matrix.identity,
        read.scope.manifest_sha256,
        index,
        pairs,
        dates,
    )
    return scope, read, release, target


def _calendars_at(read, cutoff):
    return tuple(
        CurrentPublishedExchangeCalendar(c.record, c.pointer, cutoff)
        for c in sorted(read.calendars, key=lambda item: item.record.seal.exchange)
    )


def test_open_research_financial_access_rebuilds_and_checks_candidate(monkeypatch, tmp_path):
    scope, read, release, target = _make_release()
    listing_files = []
    for i in range(14):
        p = tmp_path / f"listing-{i}.json"
        p.write_text(f'{{"i": {i}}}', encoding="utf8")
        listing_files.append(p)
    reviewed = tuple((filing, listing_files[i]) for i, filing in enumerate(read.filings))
    retained = comp.RetainedResearchFinancialEvidence(
        index=(tmp_path / "index.json").resolve(),
        discovery=read.scope,
        matrix=read.matrix,
        facts=read.facts,
        pairs=read.pairs,
        reviewed_filings=reviewed,
        resolution_calendars=read.resolution_calendars,
    )
    (tmp_path / "index.json").write_text("{}", encoding="utf8")
    seen = {}

    class FakeReader:
        def __init__(self, bindings, **kwargs):
            seen["init"] = kwargs
            self.backend_role = scope.reader_role

        def reopen(self, reopened):
            seen["reopened"] = reopened
            return SimpleNamespace(role=self.backend_role, session_role=self.backend_role)

    monkeypatch.setattr(comp, "DjangoMarketDateEvidenceReader", FakeReader)
    monkeypatch.setattr(comp, "DjangoFinancialScopeCapacityBindingSource", lambda **kw: object())
    monkeypatch.setattr(
        comp,
        "PublicationPolicyRepository",
        lambda: SimpleNamespace(get_active=lambda key: read.active_policy),
    )
    authority = SimpleNamespace(reopen=lambda *args, **kwargs: None)
    cutoff = read.as_of
    access = comp.open_research_financial_access(
        release,
        authority,
        retained,
        cutoff=cutoff,
        calendars=_calendars_at(read, cutoff),
    )
    assert access.candidate() == target
    assert seen["reopened"].as_of == cutoff
    assert seen["reopened"].resolution_calendars == read.resolution_calendars
    assert len(seen["reopened"].calendars) == 2

    class WrongRoleReader(FakeReader):
        def reopen(self, reopened):
            return SimpleNamespace(
                role=scope.binding.writer_role, session_role=scope.binding.writer_role
            )

    monkeypatch.setattr(comp, "DjangoMarketDateEvidenceReader", WrongRoleReader)
    with pytest.raises(ValueError, match="non-reader"):
        comp.open_research_financial_access(
            release,
            authority,
            retained,
            cutoff=cutoff,
            calendars=_calendars_at(read, cutoff),
        )
    with pytest.raises(ValueError):
        comp.open_research_financial_access(
            release,
            authority,
            retained,
            cutoff=cutoff.replace(tzinfo=None),
            calendars=_calendars_at(read, cutoff),
        )


def test_activate_research_financial_delegates_to_standard_repository(monkeypatch):
    _, _, release, _ = _make_release()
    access = ResearchFinancialAccess(release, SimpleNamespace(), SimpleNamespace())
    sentinel_pub = SimpleNamespace(publication_id=release.request.candidate_publication_id)
    repo = MagicMock()
    repo.activate_candidate.return_value = sentinel_pub
    factory = MagicMock(return_value=repo)
    monkeypatch.setattr(comp, "DjangoPublicationActivationRepository", factory)
    out = comp.activate_research_financial(
        access,
        audit_writer=object(),
        authority_fence=object(),
        authority_proof=object(),
    )
    assert out is sentinel_pub
    factory.assert_called_once_with(research_financial=access)


_LOADER_CONTEXT = None


def _test_loader():
    return _LOADER_CONTEXT


def test_read_pool_and_management_command_produce_window_consumable_inputs(monkeypatch):
    global _LOADER_CONTEXT
    scope, read, release, target = _make_release()
    book = scope.book
    etfs = frozenset(m.fund_code for m in book.pool.members if m.kind is NavPoolKind.LISTED_ETF)
    cutoff = read.as_of
    session = cn_market_date_from_observation(cutoff)
    session = date(2026, 12, 31)
    cutoff = cn_market_session_close_utc(session) + timedelta(minutes=10)
    read_at_cutoff = replace(read, as_of=cutoff)
    release = replace(release, batch=replace(release.batch, day=session))

    codes = sorted(scope.codes)
    funds_order = sorted(etfs)
    all_codes = sorted(codes + funds_order)
    markets = tuple(SimpleNamespace(receipt=SimpleNamespace(asset_code=code)) for code in all_codes)
    valuations = tuple((SimpleNamespace(asset_code=code), b"body") for code in codes)
    nav_op = str(uuid4())
    funds = tuple(
        SimpleNamespace(
            original=SimpleNamespace(fund_code=code),
            payload=NavReadback(
                nav_op, "j" * 64, "p" * 64, "b" * 64, "pool-nav", None, cutoff, cutoff, cutoff, ()
            ),
        )
        for code in funds_order
    )
    monkeypatch.setattr(script.FrozenResearchScope, "__post_init__", lambda self: None)
    frozen_scope = script.FrozenResearchScope(
        stocks=frozenset(codes),
        funds=frozenset(funds_order),
        period_end=scope.period_end,
        metrics=scope.metrics,
        nav_book=book,
        reopen_nav=lambda d, c: None,
        reopen_market=lambda d, c: ("market-op", ()),
        financial_release=release,
    )
    market_result = script.ResearchMarketResult(frozen_scope, markets, valuations, funds, "f" * 64)
    monkeypatch.setattr(script, "read_personal_market", MagicMock(return_value=market_result))
    repo = MagicMock()
    publication = SimpleNamespace(publication_id="pub-1")
    members = (SimpleNamespace(member_id="m"),)
    repo.get_current.return_value = publication
    repo.list_members.return_value = members
    repo.get_fact_content_hashes.return_value = {("t", "1"): "h"}
    monkeypatch.setattr(script, "get_canonical_publication_repository", lambda: repo)
    monkeypatch.setattr(
        script,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(
            get_active=lambda key: SimpleNamespace(
                key=read.active_policy.dataset, freshness_seconds=3600
            )
        ),
    )
    monkeypatch.setattr(
        ResearchFinancialAccess, "candidate", lambda self: SimpleNamespace(members=members)
    )
    before = SimpleNamespace(
        head=market_result.journal_head,
        writer_pid=999,
        pending=[(MagicMock(), SimpleNamespace(asset_code=c)) for c in codes],
    )
    monkeypatch.setattr(script, "_snapshot", MagicMock(return_value=before))
    monkeypatch.setattr(
        script, "_reader", lambda access: SimpleNamespace(_verify_current_calendars=lambda r: None)
    )
    monkeypatch.setattr(script, "_reader_snapshot", lambda *a, **k: nullcontext())
    monkeypatch.setattr(script, "_verify_reader_session", MagicMock())
    monkeypatch.setattr(script, "bind_listing_round", MagicMock(return_value=lambda f, at: None))
    monkeypatch.setattr(
        script,
        "compare_research_pool",
        MagicMock(return_value=DataComparison(442, 24, "decision_readiness_blocked")),
    )
    access = ResearchFinancialAccess(release, SimpleNamespace(), read_at_cutoff)
    day = ResearchMarketDay(
        book,
        release.scope.binding.target,
        session,
        cutoff,
        str(uuid4()),
        str(uuid4()),
        nav_op,
    )
    listing = script.ListingRoundInputs(
        "round-1", (({}, {}, b"x"),), {}, (), dict.fromkeys(codes, "a" * 64), lambda f, at: None
    )
    context = script.ResearchFinancialReadContext(
        day, frozen_scope, MagicMock(), MagicMock(), MagicMock(), {}, access, listing
    )
    # Use full market scope mapping expected by day/session binding check.
    result = script.read_research_financial_pool(context)
    assert result.comparison.compared_fields == 442 and result.comparison.days_credited == 0
    assert len(result.reads) == 24 and result.release == release
    sr = script.as_session_readback(
        result, candidate="a" * 40, scope_sha256="b" * 64, recorded_at=cutoff + timedelta(seconds=1)
    )
    assert isinstance(sr, SessionReadback) and len(sr.reads) == 24 and sr.cutoff == cutoff
    with pytest.raises(ValueError):
        script.as_session_readback(
            result, candidate="bad", scope_sha256="b" * 64, recorded_at=cutoff
        )

    loader_path = Path(__file__).resolve()
    pin = sha256(loader_path.read_bytes()).hexdigest()
    _LOADER_CONTEXT = context
    fake_out = SimpleNamespace(
        session=session,
        cutoff=cutoff,
        comparison=SimpleNamespace(members=24, compared_fields=442),
        market=SimpleNamespace(journal_head="f" * 64),
        release=release,
        must_not_use_for_decision=True,
        days_credited=0,
    )
    monkeypatch.setattr(script, "read_research_financial_pool", MagicMock(return_value=fake_out))
    # Loader type check compares exact ResearchFinancialReadContext, which context satisfies.
    raw = call_command(
        "read_research_financial_pool",
        loader=f"{__name__}:_test_loader",
        loader_sha256=pin,
    )
    report = json.loads(raw)
    assert (
        report["compared_fields"] == 442
        and report["market_fields"] == 302
        and report["financial_fields"] == 140
    )
    assert report["days_credited"] == 0 and report["must_not_use_for_decision"] is True
    with pytest.raises(CommandError, match="SHA-256"):
        call_command(
            "read_research_financial_pool",
            loader=f"{__name__}:_test_loader",
            loader_sha256="0" * 64,
        )


def test_verify_reader_session_rejects_non_reader_role(monkeypatch):
    scope, read, release, _ = _make_release()
    db = MagicMock(vendor="postgresql")
    db.get_autocommit.return_value = True
    db.in_atomic_block = False
    cursor = db.cursor.return_value.__enter__.return_value
    target = release.scope.binding.target
    cursor.fetchone.return_value = (
        release.scope.binding.writer_role,
        release.scope.binding.writer_role,
        "off",
        target.system_identifier,
        target.database_oid,
        target.database_name,
    )
    monkeypatch.setattr(script, "connections", {"default": db})
    with pytest.raises(ValueError, match="independent F reader"):
        script._verify_reader_session(release)
