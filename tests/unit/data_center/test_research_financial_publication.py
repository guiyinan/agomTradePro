"""Bounded ledger checks use the existing isolated synthetic pool, never an approval."""

from dataclasses import replace
from datetime import date, time, timedelta

import pytest

from apps.data_center.application.personal_research_financial import (
    ResearchFinancialScope,
    validate_q3_history,
)
from apps.data_center.application.personal_research_nav_execution import NavPoolKind
from tests.unit.data_center.test_personal_research_nav_ledger import BINDING, BOOK, batch


def _scope():
    return ResearchFinancialScope(
        BOOK,
        BINDING,
        "research_reader",
        date(2026, 9, 30),
        frozenset(f"metric-{i}" for i in range(10)),
    )


def test_exact_shared_history_is_reused_without_new_debit():
    scope = _scope()
    q3 = batch("q3", 140)
    assert scope.publication_key == "research-q3-" + BOOK.digest
    assert len(scope.codes) == 14
    assert all(
        m.fund_code not in scope.codes
        for m in BOOK.pool.members
        if m.kind is NavPoolKind.LISTED_ETF
    )
    first = validate_q3_history(scope, q3, (q3,))
    assert len(first.rows) == 1
    assert validate_q3_history(scope, q3, (q3,)) == first
    assert first.head.current.publication is None


def test_incomplete_or_unpaired_charges_must_not_publish():
    scope = _scope()
    full = batch("q3", 140)
    for original, history in [
        (batch("q3", 139), (batch("q3", 139),)),
        (full, ()),
        (full, (full, full)),
        (full, (replace(full, audit_hash="d" * 64),)),
        (full, (replace(full, charges=full.charges[:-1] + full.charges[:1]),)),
    ]:
        with pytest.raises(ValueError):
            validate_q3_history(scope, original, history)


def test_scoped_reader_cannot_be_a_writer_or_select_another_quarter():
    scope = _scope()
    for change in (
        {"period_end": date(2026, 6, 30)},
        {"metrics": frozenset({"equity"})},
        {"reader_role": BINDING.writer_role},
        {"binding": replace(BINDING, binding_hash="f" * 64)},
    ):
        with pytest.raises(ValueError):
            replace(scope, **change)


def test_equity_refuses_partial_research_configuration():
    from datetime import UTC, datetime

    from apps.equity.research_snapshot_composition import make_equity_research_snapshot_use_case

    with pytest.raises(ValueError, match="together"):
        make_equity_research_snapshot_use_case(financial_knowledge_cutoff=datetime.now(UTC))


def test_only_the_bound_read_can_consume_research_key():
    from apps.data_center.application.query_services import query_published_financial_facts

    result = query_published_financial_facts.__wrapped__(
        "000001.SZ", publication_key=_scope().publication_key
    )
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "research_financial_authority_required"


def test_missing_research_access_stops_before_read():
    from apps.data_center.infrastructure.research_financial_publication import (
        read_research_financial_group,
    )

    with pytest.raises(ValueError, match="research access"):
        read_research_financial_group(None)


def financial_scope_and_read(*, continuous=False):
    from functools import partial

    from apps.data_center.application.personal_research_nav_execution import (
        nav_database_binding_hash,
        nav_pool_hash,
    )
    from apps.data_center.domain.enums import FinancialPeriodType
    from apps.data_center.domain.financial_next_session_availability import (
        ExchangeSessionOpeningPhase,
    )
    from tests.unit.data_center.test_financial_market_dates import _read
    from tests.unit.data_center.test_financial_next_session_availability import _opening_rule

    codes = tuple(f"00000{i}.SZ" for i in range(1, 7)) + tuple(
        f"6000{i:02}.SH" for i in range(7, 15)
    )
    metrics = (
        ("net_profit", "CNY"),
        ("net_profit_growth", "%"),
        ("revenue", "CNY"),
        ("revenue_growth", "%"),
        ("roa", "%"),
        ("roe", "%"),
        ("debt_ratio", "%"),
        ("equity", "CNY"),
        ("total_assets", "CNY"),
        ("total_liabilities", "CNY"),
    )
    original = BOOK.pool
    names = iter(codes)
    members = tuple(
        sorted(
            (
                replace(m, fund_code=next(names)) if m.kind is NavPoolKind.EQUITY else m
                for m in original.members
            ),
            key=lambda m: m.fund_code,
        )
    )
    pool = replace(original, members=members, pool_hash=nav_pool_hash(original.pool_id, members))
    binding = replace(BINDING, pool=pool)
    scope = replace(
        _scope(),
        book=replace(BOOK, pool=pool),
        metrics=frozenset(k for k, _ in metrics),
        binding=replace(binding, binding_hash=nav_database_binding_hash(binding)),
    )
    read = _read(
        codes,
        metrics,
        period_end=scope.period_end,
        period_type=FinancialPeriodType.QUARTERLY,
        main_fields=7,
        calendar_ttl=3600,
        opening_factory=(
            partial(
                _opening_rule,
                phase=ExchangeSessionOpeningPhase.CONTINUOUS_AUCTION,
                local_open_time=time(9, 30),
            )
            if continuous
            else _opening_rule
        ),
    )
    return scope, read


def test_q3_fourteen_issuers_use_both_endpoints_and_preserve_date_policy():
    from apps.data_center.application.personal_research_financial import (
        prepare_research_financial_candidate,
        research_financial_references,
    )

    scope, read = financial_scope_and_read()
    refs = research_financial_references(scope, read)
    assert len({r.fact_pk for r in refs}) == 140
    assert len({r.raw_payload_hash for r in refs}) == 28
    assert all(r.source_published_at is None for r in refs)
    with pytest.raises(ValueError, match="published_at"):
        prepare_research_financial_candidate(scope, read)
    with pytest.raises(ValueError):
        research_financial_references(scope, replace(read, facts=read.facts[:-1]))
    with pytest.raises(ValueError):
        research_financial_references(scope, replace(read, active_codes=read.active_codes[:10]))
    assert research_financial_references(scope, replace(read, pairs=read.pairs[::-1])) == refs
    with pytest.raises(ValueError):
        research_financial_references(scope, replace(read, pairs=(read.pairs[-1], *read.pairs[1:])))


def test_reviewed_dates_only_for_complete_isolated_daily_q3():
    from apps.data_center.application.current_publication_evidence import (
        current_publication_evidence_blocked_reason,
    )
    from apps.data_center.application.personal_research_financial import (
        prepare_research_financial_candidate,
        review_research_dates,
    )
    from apps.data_center.domain.control_plane import PublicationState
    from apps.data_center.domain.publication_evidence import validate_publication_evidence
    from apps.data_center.domain.publication_snapshot_policy import (
        validate_publication_snapshot_policy,
    )

    scope, early = financial_scope_and_read()
    index = "a" * 64
    with pytest.raises(ValueError, match="09:30"):
        review_research_dates(scope, early, index)
    scope, read = financial_scope_and_read(continuous=True)
    active = read.active_policy
    proof = review_research_dates(scope, read, index)
    with pytest.raises(ValueError, match="published_at"):
        prepare_research_financial_candidate(scope, read)
    for changed in (
        replace(proof, evidence_sha256="b" * 64),
        replace(proof, verified_at=read.as_of + timedelta(seconds=1)),
    ):
        with pytest.raises(ValueError):
            prepare_research_financial_candidate(
                scope, read, date_contract=changed, index_sha256=index
            )
    with pytest.raises(ValueError):
        prepare_research_financial_candidate(
            scope, read, date_contract=proof, index_sha256="c" * 64
        )
    snapshot = prepare_research_financial_candidate(
        scope, read, date_contract=proof, index_sha256=index
    )
    assert snapshot.policy.minimum_coverage_ratio == 1 and not snapshot.policy.allow_partial
    assert snapshot.policy.conflict_action == "block"
    assert active is read.active_policy and "published_at" in active.required_evidence
    assert all(r.source_published_at is None for r in snapshot.references)
    with pytest.raises(ValueError):
        validate_publication_evidence(active, snapshot.members, published_at=read.as_of)
    with pytest.raises(ValueError):
        validate_publication_snapshot_policy(
            snapshot.policy, snapshot.publication, members=snapshot.members
        )
    with pytest.raises(ValueError):
        proof.policy_for(active, "current", str(read.run_id), snapshot.members)
    with pytest.raises(ValueError):
        proof.policy_for(
            replace(active, retention_days=3660),
            scope.publication_key,
            str(read.run_id),
            snapshot.members,
        )
    with pytest.raises(ValueError):
        proof.policy_for(active, scope.publication_key, str(read.run_id), snapshot.members[:-1])
    assert (
        proof.policy_for(active, scope.publication_key, str(read.run_id), snapshot.members)
        == snapshot.policy
    )
    # Domain snapshot only. Never persist an activation, a pointer, a grant or a receipt.
    p = replace(snapshot.publication, state=PublicationState.PUBLISHED, published_at=read.as_of)
    values = {(m.fact_table, m.fact_pk): m.fact_content_hash for m in snapshot.members}

    def reason(at, **kwargs):
        return current_publication_evidence_blocked_reason(
            p,
            policy=active,
            members=snapshot.members,
            fact_content_hashes=values,
            knowledge_cutoff=at,
            **kwargs,
        )

    close = read.as_of.replace(hour=11, minute=0, second=0)
    assert reason(close) == "publication_policy_changed"
    assert reason(read.as_of, research_dates=proof)
    assert reason(close, research_dates=proof) is None
    values[next(iter(values))] = "0" * 64
    assert reason(close, research_dates=proof) == "publication_member_fact_changed"


def test_q3_locked_policy_rejects_scope_drift_and_first_ten_injection(monkeypatch):
    from apps.data_center.application.personal_research_financial import (
        prepare_research_financial_candidate,
        review_research_dates,
    )
    from apps.data_center.infrastructure import publication_activation_repository as activation

    scope, read = financial_scope_and_read(continuous=True)
    index = "b" * 64
    dates = review_research_dates(scope, read, index)
    target = prepare_research_financial_candidate(
        scope, read, date_contract=dates, index_sha256=index
    )
    repo = activation.DjangoPublicationActivationRepository
    # Only the catalog lookup is supplied by the fixture. No transaction or grant.
    with pytest.raises(ValueError):
        repo(date_contract=dates)
    active = read.active_policy

    def locked(self, key):
        assert key == active.dataset.value
        return active

    monkeypatch.setattr(activation.PublicationPolicyRepository, "get_locked_active", locked)
    check = repo._validate_policy_snapshot
    snapshot = target.publication
    check(snapshot, target.members, read.as_of, dates)
    with pytest.raises(activation.PublicationActivationError):
        check(snapshot, target.members, read.as_of)
    with pytest.raises(activation.PublicationActivationError):
        check(
            replace(snapshot, publication_key="batch-" + scope.book.digest),
            target.members,
            read.as_of,
            dates,
        )
    with pytest.raises(activation.PublicationActivationError):
        check(
            replace(snapshot, coverage=replace(snapshot.coverage, requested_count=141)),
            target.members,
            read.as_of,
            dates,
        )
    active = replace(active, allow_partial=False)
    with pytest.raises(activation.PublicationActivationError):
        check(snapshot, target.members, read.as_of, dates)


def _publication_observation(pub, read):
    from apps.data_center.infrastructure import publication_activation_repository as activation

    return activation.DataPublicationAuditObservation(
        dataset_key=pub.dataset_key,
        publication_key=pub.publication_key,
        publication_id=pub.publication_id,
        publication_version=pub.policy_version,
        publication_hash=pub.publication_hash,
        provider_key=pub.selected_source,
        run_id=pub.run_id,
        ingested_run_id=pub.run_id,
        member_count=pub.member_count,
        coverage_requested_count=pub.coverage.requested_count,
        coverage_eligible_count=pub.coverage.eligible_count,
        coverage_selected_count=pub.coverage.selected_count,
        outcome=activation.AuditOutcome.PUBLISHED,
        raw_audit_id="7",
        raw_audit_version="1",
        raw_audit_content_hash="a" * 64,
        occurred_at=read.as_of,
        recorded_at=read.as_of,
    )


def test_q3_publisher_checks_locked_raw_and_policy_without_direct_row_locks(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from apps.data_center.application.personal_research_financial import (
        prepare_research_financial_candidate,
        review_research_dates,
    )
    from apps.data_center.infrastructure import publication_activation_repository as activation

    scope, read = financial_scope_and_read(continuous=True)
    index = "b" * 64
    dates = review_research_dates(scope, read, index)
    target = prepare_research_financial_candidate(
        scope, read, date_contract=dates, index_sha256=index
    )
    pub = target.publication
    obs = _publication_observation(pub, read)
    manager = MagicMock()
    raw = SimpleNamespace(
        content_hash=obs.raw_audit_content_hash,
        run_id=pub.run_id,
        ingested_run_id=pub.run_id,
        provider_name=pub.selected_source,
    )
    manager.filter.return_value.first.return_value = raw
    manager.using.return_value = manager
    manager.select_for_update.return_value = manager
    monkeypatch.setattr(activation, "RawAuditModel", SimpleNamespace(_default_manager=manager))
    policies = MagicMock()
    policies.return_value.get_active.return_value = read.active_policy
    monkeypatch.setattr(activation, "PublicationPolicyRepository", policies)
    db = MagicMock()
    cursor = db.cursor.return_value.__enter__.return_value
    role = scope.binding.writer_role
    cursor.fetchone.return_value = (role, role, True)
    monkeypatch.setattr(activation, "connections", {"default": db})
    repo = activation.DjangoPublicationActivationRepository
    repo._validate_audit_observation(obs, pub, read.as_of, research_scope=scope)
    repo._validate_policy_snapshot(pub, target.members, read.as_of, dates, research_scope=scope)
    manager.using.assert_called_once_with("default")
    manager.filter.assert_called_once_with(pk=7)
    manager.select_for_update.assert_not_called()
    policies.return_value.get_locked_active.assert_not_called()
    policies.return_value.get_active.assert_called_once_with(pub.dataset_key)
    with pytest.raises(activation.PublicationActivationError, match="outside the approved scope"):
        repo._validate_policy_snapshot(
            replace(pub, publication_key="batch-" + scope.book.digest),
            target.members,
            read.as_of,
            dates,
            research_scope=scope,
        )
    raw.content_hash = "f" * 64
    with pytest.raises(activation.PublicationActivationError, match="evidence drifted"):
        repo._validate_audit_observation(obs, pub, read.as_of, research_scope=scope)
    policies.return_value.get_active.return_value = replace(read.active_policy, allow_partial=False)
    with pytest.raises(activation.PublicationActivationError):
        repo._validate_policy_snapshot(pub, target.members, read.as_of, dates, research_scope=scope)
    for wrong in [(role, role, False), (role, role, 1), ("other", role, True), None]:
        cursor.fetchone.return_value = wrong
        with pytest.raises(activation.PublicationActivationError, match="publisher locks"):
            repo._validate_audit_observation(obs, pub, read.as_of, research_scope=scope)
        with pytest.raises(activation.PublicationActivationError, match="publisher locks"):
            repo._validate_policy_snapshot(
                pub, target.members, read.as_of, dates, research_scope=scope
            )
    # A key alone does not opt an ordinary caller into the dedicated lock path.
    raw.content_hash = obs.raw_audit_content_hash
    repo._validate_audit_observation(obs, pub, read.as_of)
    manager.select_for_update.assert_called_once_with()


def test_research_release_rechecks_all_issuers_and_daily_gate(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from apps.data_center.application.personal_research_financial import (
        ResearchFinancialAccess,
        ResearchFinancialRelease,
        prepare_research_financial_candidate,
        review_research_dates,
    )
    from apps.data_center.application.publication_activation import PublicationActivationRequest
    from apps.data_center.domain.control_plane import PublicationState
    from apps.data_center.infrastructure import research_financial_publication as publication
    from core.integration.data_center_audit import AuditScopeRef

    scope, read = financial_scope_and_read(continuous=True)
    index = "c" * 64
    dates = review_research_dates(scope, read, index)
    target = prepare_research_financial_candidate(
        scope, read, date_contract=dates, index_sha256=index
    )
    pub = target.publication
    pairs = tuple(pair.evidence for pair in read.pairs)
    observation = replace(
        _publication_observation(pub, read),
        raw_audit_id=pairs[0].main.raw_audit_id,
        scope=AuditScopeRef(scope.book.tenant_id, scope.book.owner_id),
    )
    request = PublicationActivationRequest(
        pub.dataset_key,
        scope.publication_key,
        pub.publication_id,
        pub.publication_hash,
        "fixture-q3",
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
    # No controller or approval. Recompute the candidate from the reordered fixture originals.
    access = ResearchFinancialAccess(release, None, replace(read, pairs=read.pairs[::-1]))
    assert access.candidate() == target
    reused = replace(pairs[-1], balance=pairs[0].balance)
    with pytest.raises(ValueError, match="reused research financial originals"):
        replace(release, evidence=(*pairs[:-1], reused))
    with pytest.raises(ValueError, match="independently approved target"):
        replace(
            access,
            release=replace(release, request=replace(request, candidate_publication_hash="0" * 64)),
        ).candidate()

    # Only the repository reads are supplied. Hashes come from the original fact references.
    refs = [f.reference for f in read.facts]
    hashes = {(r.fact_table, r.fact_pk): r.fact_content_hash for r in refs}
    oldest = min(r.observed_at for r in refs)
    close = read.as_of.replace(hour=11, minute=0, second=0)
    ttl = int((close - oldest).total_seconds())
    catalog = SimpleNamespace(key=read.active_policy.dataset, freshness_seconds=ttl)
    repo = MagicMock()
    repo.get_current.return_value = replace(
        pub, state=PublicationState.PUBLISHED, published_at=read.as_of
    )
    repo.list_members.return_value = target.members
    repo.get_fact_content_hashes.return_value = hashes
    repo.get_oldest_member_observed_at.return_value = oldest
    monkeypatch.setattr(publication, "CanonicalPublicationRepository", lambda: repo)
    monkeypatch.setattr(
        publication.PublicationPolicyRepository, "get_active", lambda self, key: read.active_policy
    )
    monkeypatch.setattr(
        publication.DatasetContractRepository, "get_active", lambda self, key: catalog
    )

    selected = publication.PublicationReadScope()
    with pytest.raises(ValueError, match="publication_policy_violation"):
        publication._daily_gate(access, selected)
    assert not selected.members and not selected.versioned_evidence
    daily = replace(access, evidence=replace(read, as_of=close))
    gate = publication._daily_gate(daily, selected)
    repo.get_current.assert_called_with(pub.dataset_key, scope.publication_key)
    assert gate["must_not_use_for_decision"] is False and gate["freshness_status"] == "fresh"
    assert gate["age_seconds"] == ttl and gate["coverage_selected_count"] == 140
    assert (
        selected.versioned_evidence and selected.members == target.members and not selected.blocks
    )
    late = replace(access, evidence=replace(read, as_of=close + timedelta(seconds=1)))
    stale = publication._daily_gate(late, publication.PublicationReadScope())
    assert stale["must_not_use_for_decision"] is True
    assert stale["blocked_reason"] == "canonical_publication_stale"
    hashes[refs[-1].fact_table, refs[-1].fact_pk] = "0" * 64
    with pytest.raises(ValueError, match="publication_member_fact_changed"):
        publication._daily_gate(daily, publication.PublicationReadScope())
