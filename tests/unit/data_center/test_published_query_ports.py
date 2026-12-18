"""Publication-only query port contracts for D7-D9."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import cast

import pytest

from apps.data_center.application import query_services
from apps.data_center.application.publication_utils import (
    current_publication_id_for_hash,
    member_reference,
    publication_hash,
)
from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    CoverageSnapshot,
    PublicationMember,
    PublicationScopeBlock,
    PublicationState,
)
from apps.data_center.domain.entities import (
    CapitalFlowFact,
    NewsFact,
    PriceBar,
    SectorMembershipFact,
)
from apps.data_center.domain.enums import PriceAdjustment
from apps.data_center.domain.market_time import CN_MARKET_TIMEZONE
from core.exceptions import DataFetchError

pytestmark = pytest.mark.django_db


_DEFAULT_OLDEST = object()


@pytest.fixture(autouse=True)
def _source_observed_market_calendar(monkeypatch) -> None:
    """Keep publication fixtures independent from configured provider I/O."""

    monkeypatch.setattr(
        query_services,
        "latest_completed_cn_market_session",
        lambda now: now.astimezone(CN_MARKET_TIMEZONE).date(),
    )


@pytest.mark.parametrize("tamper_other", [False, True])
def test_batch_validates_whole_market_once_and_rechecks_next_call(monkeypatch, tamper_other):
    from unittest.mock import Mock

    from apps.data_center.application.published_equity_context import (
        get_published_equity_context_payloads,
    )

    monkeypatch.setattr(
        "apps.data_center.application.published_equity_context.get_canonical_publication_repository",
        lambda: query_services.get_canonical_publication_repository(),
    )
    reference = datetime.now(UTC)
    member = _member(
        publication_id="batch-prices", dataset_key="equity.price.bar", observed_at=reference
    )
    other = replace(member, member_id="other", natural_key="600001.SH:price", fact_pk="2")
    members = (member, other)
    publication = _publication(
        dataset_key="equity.price.bar",
        publication_id="batch-prices",
        as_of=reference,
        published_at=reference,
    )
    publication = replace(
        publication,
        member_count=2,
        publication_hash=publication_hash(tuple(member_reference(m) for m in members)),
        coverage=replace(
            publication.coverage, requested_count=2, eligible_count=2, selected_count=2
        ),
    )
    hashes = {(m.fact_table, m.fact_pk): m.fact_content_hash for m in members}
    hash_reader = Mock(side_effect=lambda _: dict(hashes))
    repository = SimpleNamespace(
        get_current=lambda *_: publication,
        list_members=lambda _: members,
        get_fact_content_hashes=hash_reader,
        get_oldest_member_observed_at=lambda _: reference,
    )
    monkeypatch.setattr(query_services, "get_canonical_publication_repository", lambda: repository)
    facts = Mock(side_effect=lambda **kw: [{"asset_code": kw["asset_code"], "volume": 123}])
    monkeypatch.setattr(query_services, "fetch_price_bar_payloads", facts)
    payload = get_published_equity_context_payloads(
        ["600000.SH", "600001.SH"], include_financial=False, include_valuation=False
    )
    assert hash_reader.call_count == 1
    assert facts.call_count == 2
    assert facts.call_args_list[0].kwargs["fact_pks"] == ["1"]
    assert facts.call_args_list[1].kwargs["fact_pks"] == ["2"]
    assert not payload["600000.SH"]["price"]["must_not_use_for_decision"]
    if tamper_other:
        hashes[(other.fact_table, other.fact_pk)] = "c" * 64
    payload = get_published_equity_context_payloads(
        ["600000.SH"], include_financial=False, include_valuation=False
    )
    assert hash_reader.call_count == 2
    assert payload["600000.SH"]["price"]["must_not_use_for_decision"] is tamper_other
    assert facts.call_count == (2 if tamper_other else 3)


def test_batch_prices_preserve_each_assets_source_freshness(monkeypatch):
    from datetime import timedelta

    from apps.data_center.application.published_equity_context import (
        get_published_equity_context_payloads,
    )

    monkeypatch.setattr(
        "apps.data_center.application.published_equity_context.get_canonical_publication_repository",
        lambda: query_services.get_canonical_publication_repository(),
    )
    now = datetime.now(UTC)
    fresh = _member(publication_id="batch-prices", dataset_key="equity.price.bar", observed_at=now)
    stale = replace(
        fresh,
        member_id="stale",
        natural_key="600001.SH:price",
        fact_pk="2",
        observed_at=now - timedelta(days=100),
    )
    members = (fresh, stale)
    publication = _publication(
        dataset_key="equity.price.bar", publication_id="batch-prices", as_of=now, published_at=now
    )
    publication = replace(
        publication,
        member_count=2,
        publication_hash=publication_hash(tuple(member_reference(m) for m in members)),
        coverage=replace(
            publication.coverage, requested_count=2, eligible_count=2, selected_count=2
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: SimpleNamespace(
            get_current=lambda *_: publication,
            list_members=lambda _: members,
            get_fact_content_hashes=lambda _: {
                (m.fact_table, m.fact_pk): m.fact_content_hash for m in members
            },
            get_oldest_member_observed_at=lambda _: stale.observed_at,
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(get_active=lambda _: SimpleNamespace(freshness_seconds=172800)),
    )
    monkeypatch.setattr(query_services, "fetch_price_bar_payloads", lambda **_: [{"volume": 123}])
    result = get_published_equity_context_payloads(
        ["600000.SH", "600001.SH", "600002.SH"], include_financial=False, include_valuation=False
    )
    assert not result["600000.SH"]["price"]["must_not_use_for_decision"]
    assert result["600001.SH"]["price"]["blocked_reason"] == "canonical_publication_stale"
    assert result["600002.SH"]["price"]["blocked_reason"] == "canonical_publication_members_missing"
    assert not result["600001.SH"]["price"]["rows"]


def test_asset_price_freshness_does_not_inherit_another_stocks_suspension(monkeypatch):
    fresh_time = datetime(2026, 9, 18, 7, tzinfo=UTC)
    stale_time = datetime(2026, 8, 28, 7, tzinfo=UTC)
    now = datetime(2026, 9, 19, 7, tzinfo=UTC)
    fresh = _member(publication_id="prices", dataset_key="equity.price.bar", observed_at=fresh_time)
    stale = replace(
        _member(
            publication_id="prices",
            dataset_key="equity.price.bar",
            fact_pk="2",
            observed_at=stale_time,
        ),
        natural_key="000016.SZ:price",
    )
    members = tuple(sorted((fresh, stale), key=lambda member: member.natural_key))
    publication = _publication(
        dataset_key="equity.price.bar",
        publication_id="prices",
        as_of=fresh_time,
        published_at=fresh_time,
    )
    publication = replace(
        publication,
        member_count=2,
        publication_hash=publication_hash(tuple(member_reference(member) for member in members)),
        coverage=replace(
            publication.coverage, requested_count=2, eligible_count=2, selected_count=2
        ),
    )
    hashes = {(member.fact_table, member.fact_pk): member.fact_content_hash for member in members}
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: SimpleNamespace(
            get_current=lambda *_: publication,
            list_members=lambda _: members,
            get_fact_content_hashes=lambda _: hashes,
            get_oldest_member_observed_at=lambda _: stale_time,
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(get_active=lambda _: SimpleNamespace(freshness_seconds=172800)),
    )
    assert query_services._publication_gate("equity.price.bar", "current", now=now)[
        "must_not_use_for_decision"
    ]
    fresh_gate = query_services._publication_gate(
        "equity.price.bar", "current", now=now, asset_code="600000.SH"
    )
    assert not fresh_gate["must_not_use_for_decision"], fresh_gate
    assert fresh_gate["observed_at"] == fresh_time.isoformat()
    assert fresh_gate["freshness_scope"] == "asset"
    assert (
        query_services._publication_gate(
            "equity.price.bar", "current", now=now, asset_code="000016.SZ"
        )["blocked_reason"]
        == "canonical_publication_stale"
    )
    assert (
        query_services._publication_gate(
            "equity.price.bar", "current", now=now, asset_code="999999.SZ"
        )["blocked_reason"]
        == "canonical_publication_members_missing"
    )
    hashes[(stale.fact_table, stale.fact_pk)] = "c" * 64
    tampered = query_services._publication_gate(
        "equity.price.bar", "current", now=now, asset_code="600000.SH"
    )
    assert tampered["must_not_use_for_decision"]
    assert tampered["freshness_status"] == "unverified"


def test_partial_valuation_missing_asset_preserves_stable_scope_reason(monkeypatch) -> None:
    """A missing valuation member reports its policy-bound per-security reason."""

    now = datetime(2026, 9, 18, 8, tzinfo=UTC)
    policy = PublicationPolicy(
        dataset=DatasetKey("equity.valuation.fact", "1.0", "1.0"),
        minimum_coverage_ratio=0.5,
        allow_partial=True,
        conflict_action="quarantine",
        required_evidence=("source", "observed_at", "payload_hash"),
        retention_days=3650,
        policy_version="scope-partial-v1",
    )
    member = replace(
        _member(
            publication_id="partial-valuations",
            dataset_key="equity.valuation.fact",
            observed_at=now,
        ),
        natural_key="000001.SZ:2026-09-17:test",
    )
    block = PublicationScopeBlock(
        asset_code="000002.SZ",
        reason_code="valuation_source_data_unavailable",
        target_trade_date=date(2026, 9, 17),
        source="test",
        publication_run_id="partial-run-20260918",
        policy_version=policy.identity,
    )
    publication_hash_value = publication_hash(
        (member_reference(member),),
        policy_identity=policy.identity,
        scope_blocks=(block,),
    )
    publication_id = current_publication_id_for_hash(
        "equity.valuation.fact",
        "current",
        publication_hash_value,
    )
    member = replace(member, publication_id=publication_id)
    block = replace(block, publication_id=publication_id)
    publication = CanonicalPublication(
        publication_id=publication_id,
        dataset_key="equity.valuation.fact",
        publication_key="current",
        policy_version=policy.identity,
        state=PublicationState.PUBLISHED,
        selected_source="test",
        publication_hash=publication_hash_value,
        coverage=CoverageSnapshot(
            coverage_id=publication_id,
            publication_id=publication_id,
            requested_count=2,
            eligible_count=1,
            selected_count=1,
            missing_count=1,
            generated_at=now,
        ),
        member_count=1,
        as_of=now,
        published_at=now,
        scope_blocks=(block,),
        run_id="partial-run-20260918",
    )
    repository = SimpleNamespace(
        get_current=lambda *_: publication,
        list_members=lambda _: (member,),
        get_fact_content_hashes=lambda _: {
            (member.fact_table, member.fact_pk): member.fact_content_hash
        },
        get_oldest_member_observed_at=lambda _: now,
    )
    monkeypatch.setattr(query_services, "get_canonical_publication_repository", lambda: repository)
    monkeypatch.setattr(
        query_services,
        "get_publication_policy_repository",
        lambda: SimpleNamespace(get_active=lambda _: policy),
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(
            get_active=lambda _: SimpleNamespace(freshness_seconds=3650 * 86_400)
        ),
    )

    gate = query_services._publication_gate(
        "equity.valuation.fact",
        "current",
        now=now,
        asset_code="000002.SZ",
    )

    assert gate is not None
    assert gate["must_not_use_for_decision"] is True
    assert gate["blocked_reason"] == "valuation_source_data_unavailable"
    assert gate["publication_outcome"] == "partial"
    assert gate["coverage_requested_count"] == 2
    assert gate["coverage_missing_count"] == 1
    assert gate["scope_block"] == block.to_dict()

    monkeypatch.setattr(
        query_services,
        "query_valuation_facts",
        lambda *_args, **_kwargs: pytest.fail("blocked asset reached fact query"),
    )
    result = query_services.query_published_valuation_facts("000002.SZ")

    assert result["rows"] == []
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "valuation_source_data_unavailable"
    assert result["scope_block"] == block.to_dict()

    from apps.data_center.application.published_equity_context import (
        get_published_equity_context_payloads,
    )

    monkeypatch.setattr(
        "apps.data_center.application.published_equity_context.get_canonical_publication_repository",
        lambda: repository,
    )
    queried_assets: list[str] = []

    def query_selected_valuation(asset_code: str, **_kwargs: object) -> list[dict[str, object]]:
        queried_assets.append(asset_code)
        return []

    monkeypatch.setattr(query_services, "query_valuation_facts", query_selected_valuation)
    context = get_published_equity_context_payloads(
        ["000001.SZ", "000002.SZ"],
        include_price=False,
        include_financial=False,
        include_valuation=True,
    )

    assert queried_assets == ["000001.SZ"]
    assert context["000002.SZ"]["valuation"]["scope_block"] == block.to_dict()
    assert context["000002.SZ"]["valuation"]["blocked_reason"] == (
        "valuation_source_data_unavailable"
    )


def test_historical_valuation_replay_preserves_current_freshness_gate(monkeypatch) -> None:
    """Historical replay is explicit while the same publication stays stale for current use."""

    observed_at = datetime(2020, 1, 2, 7, tzinfo=UTC)
    published_at = datetime(2020, 1, 2, 7, 2, tzinfo=UTC)
    knowledge_cutoff = datetime(2020, 1, 2, 7, 3, tzinfo=UTC)
    publication = _publication(
        dataset_key="equity.valuation.fact",
        publication_id="historical-valuations",
        as_of=observed_at,
        published_at=published_at,
    )
    repository = _PublicationRepository(fixed_publication=publication)
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: repository,
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(get_active=lambda _: SimpleNamespace(freshness_seconds=172800)),
    )
    monkeypatch.setattr(
        query_services,
        "query_valuation_facts",
        lambda *_args, **_kwargs: [{"asset_code": "600000.SH", "pe_ttm": 12.5}],
    )

    current = query_services.query_published_valuation_facts("600000.SH")
    replay = query_services.query_current_valuation_publication_at_cutoff(
        "600000.SH",
        expected_publication_id=publication.publication_id,
        knowledge_cutoff=knowledge_cutoff,
    )
    mismatched = query_services.query_current_valuation_publication_at_cutoff(
        "600000.SH",
        expected_publication_id="different-publication",
        knowledge_cutoff=knowledge_cutoff,
    )

    assert current["blocked_reason"] == "canonical_publication_stale"
    assert current["must_not_use_for_decision"] is True
    assert current["rows"] == []
    assert replay["must_not_use_for_decision"] is False
    assert replay["rows"] == [{"asset_code": "600000.SH", "pe_ttm": 12.5}]
    assert mismatched["blocked_reason"] == "publication_identity_mismatch"
    assert mismatched["rows"] == []
    with pytest.raises(ValueError, match="expected_publication_id must not be empty"):
        query_services.query_current_valuation_publication_at_cutoff(
            "600000.SH",
            expected_publication_id=" ",
            knowledge_cutoff=knowledge_cutoff,
        )
    with pytest.raises(ValueError, match="knowledge_cutoff must be timezone-aware"):
        query_services.query_current_valuation_publication_at_cutoff(
            "600000.SH",
            expected_publication_id=publication.publication_id,
            knowledge_cutoff=datetime(2020, 1, 2, 7, 3),
        )


_RAISE_OLDEST = object()
_DATASET_FACT_TABLES: dict[str, str] = {
    "macro.fact": "data_center_macro_fact",
    "fund.nav": "data_center_fund_nav_fact",
    "equity.price.bar": "data_center_price_bar",
    "equity.quote.snapshot": "data_center_quote_snapshot",
    "equity.financial.fact": "data_center_financial_fact",
    "equity.valuation.fact": "data_center_valuation_fact",
    "sector.membership": "data_center_sector_membership",
    "market.news": "data_center_news_fact",
    "market.capital_flow": "data_center_capital_flow_fact",
}
_POLICY_CONFIG: dict[str, tuple[float, bool, str, tuple[str, ...], int]] = {
    "macro.fact": (
        1.0,
        False,
        "block",
        ("source", "observed_at", "published_at", "payload_hash"),
        3650,
    ),
    "fund.nav": (0.99, True, "block", ("source", "observed_at", "payload_hash"), 1825),
    "equity.price.bar": (0.99, True, "quarantine", ("source", "observed_at", "payload_hash"), 3650),
    "equity.quote.snapshot": (
        1.0,
        False,
        "block",
        ("source", "observed_at", "fetched_at", "payload_hash"),
        90,
    ),
    "equity.financial.fact": (
        1.0,
        True,
        "quarantine",
        ("source", "observed_at", "available_at", "payload_hash"),
        3650,
    ),
    "equity.valuation.fact": (
        0.99,
        True,
        "quarantine",
        ("source", "observed_at", "payload_hash"),
        3650,
    ),
    "sector.membership": (0.99, True, "block", ("source", "observed_at", "payload_hash"), 1825),
    "market.news": (0.95, True, "quarantine", ("source", "observed_at", "payload_hash"), 730),
    "market.capital_flow": (0.99, True, "block", ("source", "observed_at", "payload_hash"), 730),
}


class _PublicationPolicyRepository:
    """Return the reviewed legacy policy for each mocked dataset scope."""

    def get_active(self, dataset_key: str) -> PublicationPolicy:
        """Return a typed policy whose identity matches the test publication."""

        minimum, allow_partial, conflict_action, evidence, retention = _POLICY_CONFIG[dataset_key]
        return PublicationPolicy(
            dataset=DatasetKey(dataset_key, "1.0", "1.0"),
            minimum_coverage_ratio=minimum,
            allow_partial=allow_partial,
            conflict_action=conflict_action,
            required_evidence=evidence,
            retention_days=retention,
        )


class _DatasetContractRepository:
    """Provide a long enough freshness window for the synthetic publication."""

    def get_active(self, _dataset_key: str) -> SimpleNamespace:
        """Return the minimal contract field consumed by the current gate."""

        return SimpleNamespace(freshness_seconds=3650 * 86_400)


def _member(
    *,
    publication_id: str,
    dataset_key: str,
    fact_pk: str = "1",
    observed_at: datetime = datetime(2026, 8, 1, 12, tzinfo=UTC),
) -> PublicationMember:
    """Build a complete typed member for the current-publication gate."""

    return PublicationMember(
        member_id=f"member-{publication_id}-{fact_pk}",
        publication_id=publication_id,
        dataset_key=dataset_key,
        natural_key=(
            f"{'600000.SH' if dataset_key in {'equity.quote.snapshot', 'equity.price.bar', 'equity.valuation.fact', 'equity.financial.fact'} else 'test'}:"
            f"{dataset_key}:{fact_pk}"
        ),
        source="test",
        source_record_id=f"record-{publication_id}-{fact_pk}",
        fact_table=_DATASET_FACT_TABLES[dataset_key],
        fact_pk=fact_pk,
        observed_at=observed_at,
        raw_payload_hash="a" * 64,
        quality_status="accepted",
        revision_number=1,
        available_at=observed_at,
        fetched_at=observed_at,
        source_published_at=observed_at,
        fact_content_hash="b" * 64,
    )


def _publication(
    *,
    dataset_key: str = "equity.financial.fact",
    publication_id: str = "pub-2026-08-02",
    publication_key: str = "current",
    as_of: datetime = datetime(2026, 8, 1, 12, tzinfo=UTC),
    published_at: datetime = datetime(2026, 8, 2, tzinfo=UTC),
    fact_pk: str = "1",
) -> CanonicalPublication:
    """Build a complete typed publication and matching immutable member."""

    policy = _PublicationPolicyRepository().get_active(dataset_key)
    member = _member(
        publication_id=publication_id,
        dataset_key=dataset_key,
        fact_pk=fact_pk,
        observed_at=as_of,
    )
    return CanonicalPublication(
        publication_id=publication_id,
        dataset_key=dataset_key,
        publication_key=publication_key,
        policy_version=policy.identity,
        state=PublicationState.PUBLISHED,
        selected_source="test",
        publication_hash=publication_hash((member_reference(member),)),
        coverage=CoverageSnapshot(
            coverage_id=publication_id,
            publication_id=publication_id,
            requested_count=1,
            eligible_count=1,
            selected_count=1,
            generated_at=published_at,
        ),
        member_count=1,
        conflict_count=0,
        as_of=as_of,
        published_at=published_at,
        created_by="test",
    )


class _PublicationRepository:
    """Provide typed publication, member and independent fact-hash snapshots."""

    def __init__(
        self,
        *,
        missing: set[str] | None = None,
        oldest_observed_at: object = _DEFAULT_OLDEST,
        fixed_publication: CanonicalPublication | None = None,
        fixed_fact_pk: str = "1",
        fact_pks: dict[str, str] | None = None,
        publication_id: str = "pub-2026-08-02",
        missing_members: bool = False,
    ) -> None:
        self.missing = missing or set()
        self.oldest_observed_at = oldest_observed_at
        self.fixed_publication = fixed_publication
        self.fixed_fact_pk = fixed_fact_pk
        self.fact_pks = fact_pks or {}
        self.publication_id = publication_id
        self.missing_members = missing_members
        self._members: dict[str, tuple[PublicationMember, ...]] = {}
        self._fact_hashes: dict[tuple[str, str], str] = {}

    def get_current(self, dataset_key: str, publication_key: str) -> CanonicalPublication | None:
        """Return and register one typed publication for the requested scope."""

        if publication_key in self.missing:
            return None
        publication = self.fixed_publication or _publication(
            dataset_key=dataset_key,
            publication_id=self.publication_id,
            publication_key=publication_key,
            fact_pk=self.fact_pks.get(dataset_key, self.fixed_fact_pk),
        )
        fact_pk = self.fact_pks.get(publication.dataset_key, self.fixed_fact_pk)
        member = _member(
            publication_id=publication.publication_id,
            dataset_key=publication.dataset_key,
            fact_pk=fact_pk,
            observed_at=publication.as_of or publication.published_at or datetime.now(UTC),
        )
        members = () if self.missing_members else (member,)
        self._members[publication.publication_id] = members
        for selected in members:
            self._fact_hashes[(selected.fact_table, selected.fact_pk)] = selected.fact_content_hash
        return publication

    def list_members(self, publication_id: str) -> list[PublicationMember]:
        """Return the member rows captured for the current publication."""

        return list(self._members.get(publication_id, ()))

    def get_fact_content_hashes(
        self, members: tuple[PublicationMember, ...]
    ) -> dict[tuple[str, str], str]:
        """Return a separately stored row-content hash for each selected member."""

        return {
            (member.fact_table, member.fact_pk): self._fact_hashes[
                (member.fact_table, member.fact_pk)
            ]
            for member in members
        }

    def get_oldest_member_observed_at(self, publication_id: str) -> datetime | None:
        """Return the configured freshness probe for the selected publication."""

        if self.oldest_observed_at is _RAISE_OLDEST:
            raise AssertionError("member lookup must not run when contract is missing")
        if self.oldest_observed_at is not _DEFAULT_OLDEST:
            if isinstance(self.oldest_observed_at, datetime):
                return self.oldest_observed_at
            return None
        members = self._members.get(publication_id, ())
        return min(
            (member.observed_at for member in members if member.observed_at is not None),
            default=None,
        )


@pytest.fixture(autouse=True)
def _governed_query_dependencies(monkeypatch) -> None:
    """Supply the typed policy and contract used by every current-read gate."""

    monkeypatch.setattr(
        query_services,
        "get_publication_policy_repository",
        lambda: _PublicationPolicyRepository(),
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: _DatasetContractRepository(),
    )


def test_latest_published_macro_values_are_catalog_bounded_and_fail_closed(monkeypatch) -> None:
    """Current macro summaries must discard unpublished or empty indicators."""

    monkeypatch.setattr(
        query_services,
        "get_indicator_catalog_repository",
        lambda: SimpleNamespace(
            list_active=lambda: [
                SimpleNamespace(code="CN_CPI"),
                SimpleNamespace(code="CN_PMI"),
            ]
        ),
    )

    def _published(code: str, *, limit: int) -> dict[str, object]:
        assert limit == 1
        if code == "CN_CPI":
            return {
                "rows": [
                    {
                        "indicator_code": code,
                        "value": 1.2,
                        "reporting_period": "2026-07-31",
                    }
                ],
                "publication_id": "pub-cpi",
                "freshness_status": "fresh",
                "must_not_use_for_decision": False,
            }
        return {
            "rows": [],
            "publication_id": "pub-pmi",
            "freshness_status": "stale",
            "must_not_use_for_decision": True,
        }

    monkeypatch.setattr(query_services, "query_published_macro_fact_series", _published)

    result = query_services.list_latest_published_macro_indicator_payloads(limit=10)

    assert result == [
        {
            "indicator_code": "CN_CPI",
            "value": 1.2,
            "reporting_period": "2026-07-31",
            "publication_id": "pub-cpi",
            "freshness_status": "fresh",
            "must_not_use_for_decision": False,
        }
    ]


def test_latest_macro_indicator_value_cannot_bypass_publication_gate(monkeypatch) -> None:
    """The compatibility scalar port must not read an unpublished fact directly."""

    monkeypatch.setattr(
        query_services,
        "query_published_macro_fact_series",
        lambda *_args, **_kwargs: {
            "rows": [{"value": 51.2}],
            "must_not_use_for_decision": True,
        },
    )
    monkeypatch.setattr(
        query_services,
        "get_macro_fact_repository",
        lambda: (_ for _ in ()).throw(AssertionError("raw macro repository must not be read")),
    )

    assert query_services.get_latest_macro_indicator_value("CN_PMI") is None


def test_published_sector_memberships_fail_closed_without_publication(monkeypatch) -> None:
    """Canonical rows must not leak when the current sector publication is absent."""

    publication_repo = SimpleNamespace(get_current=lambda *_args: None)
    repository = SimpleNamespace(
        get_members=lambda *_args: [
            SectorMembershipFact(
                asset_code="600000.SH",
                sector_code="SW1_BANK",
                sector_name="银行",
                effective_date=date(2026, 1, 1),
                expiry_date=None,
                source="test",
            )
        ]
    )
    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(query_services, "get_sector_membership_repository", lambda: repository)

    result = query_services.query_published_sector_memberships("SW1_BANK")

    assert result["rows"] == []
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "canonical_publication_missing"


def test_published_news_and_capital_flow_preserve_publication_evidence(monkeypatch) -> None:
    """D8/D9 ports return canonical rows together with the selected publication."""

    publication_repo = _PublicationRepository()
    news = NewsFact(
        asset_code="",
        title="Market",
        summary="Summary",
        url="https://example.test/news",
        published_at=datetime(2026, 8, 1, tzinfo=UTC),
        source="test",
        external_id="news-1",
    )
    flow = CapitalFlowFact(
        asset_code="600000.SH",
        flow_date=date(2026, 8, 1),
        main_net=1.0,
        source="test",
    )
    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(
        query_services,
        "get_news_repository",
        lambda: SimpleNamespace(list_market_news_for_date=lambda *_args, **_kwargs: [news]),
    )
    monkeypatch.setattr(
        query_services,
        "get_capital_flow_repository",
        lambda: SimpleNamespace(get_series=lambda *_args, **_kwargs: [flow]),
    )

    news_result = query_services.query_published_market_news(target_date=date(2026, 8, 1))
    flow_result = query_services.query_published_capital_flow_series("600000.SH", limit=20)

    assert len(news_result["rows"]) == 1
    assert len(flow_result["rows"]) == 1
    assert news_result["publication_id"] == "pub-2026-08-02"
    assert flow_result["must_not_use_for_decision"] is False


def test_published_capital_flow_blocks_before_querying_repository(monkeypatch) -> None:
    """A blocked D9 read must not spend a query on the canonical fact table."""

    publication_repo = SimpleNamespace(get_current=lambda *_args: None)
    repository = SimpleNamespace(
        get_series=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError)
    )
    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(query_services, "get_capital_flow_repository", lambda: repository)

    result = query_services.query_published_capital_flow_series("600000.SH")

    assert result["rows"] == []
    assert result["blocked_reason"] == "canonical_publication_missing"


def test_published_financial_and_valuation_facts_preserve_gate_evidence(monkeypatch) -> None:
    """D4/D5 public ports return rows only after their own publications exist."""

    publication_repo = _PublicationRepository()
    financial = SimpleNamespace(to_dict=lambda: {"metric_code": "revenue", "value": 10.0})
    valuation = SimpleNamespace(to_dict=lambda: {"pe_ttm": 12.0})
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: publication_repo,
    )
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: SimpleNamespace(get_facts=lambda *_args, **_kwargs: [financial]),
    )
    monkeypatch.setattr(
        query_services,
        "get_valuation_fact_repository",
        lambda: SimpleNamespace(get_series=lambda *_args, **_kwargs: [valuation]),
    )

    financial_result = query_services.query_published_financial_facts("600000.SH")
    valuation_result = query_services.query_published_valuation_facts("600000.SH")

    assert financial_result["rows"] == [{"metric_code": "revenue", "value": 10.0}]
    assert valuation_result["rows"] == [{"pe_ttm": 12.0}]
    assert financial_result["publication_id"] == "pub-2026-08-02"
    assert valuation_result["must_not_use_for_decision"] is False


def test_published_financial_query_passes_exact_member_pks_and_cutoff(monkeypatch) -> None:
    """A decision financial read reaches the repository only with frozen member PKs."""

    publication_repo = _PublicationRepository()
    seen: dict[str, object] = {}

    def _facts(*_args: object, **kwargs: object) -> list[SimpleNamespace]:
        seen.update(kwargs)
        return [SimpleNamespace(to_dict=lambda: {"metric_code": "roe", "value": 0.2})]

    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: SimpleNamespace(get_facts=_facts),
    )
    result = query_services.query_published_financial_facts(
        "600000.SH",
        as_of=date(2026, 8, 2),
        knowledge_cutoff=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert result["rows"] == [{"metric_code": "roe", "value": 0.2}]
    assert seen["fact_pks"] == ["1"]
    assert seen["knowledge_cutoff"] == datetime(2026, 8, 3, tzinfo=UTC)


@pytest.mark.parametrize("cutoff", [None, datetime(2026, 8, 3, tzinfo=UTC)])
def test_published_financial_provenance_conflict_blocks_entire_read(monkeypatch, cutoff) -> None:
    """An unverified fact cannot yield a fresh subset or leak the repository error."""

    from apps.data_center.infrastructure.financial_fact_write_guard import (
        FinancialFactProvenanceConflictError,
    )
    from core.exceptions import DataValidationError

    publication = _PublicationRepository()
    monkeypatch.setattr(query_services, "get_canonical_publication_repository", lambda: publication)
    failure = FinancialFactProvenanceConflictError("private detail")

    def read(*args: object, **kwargs: object) -> None:
        assert kwargs["fact_pks"] == ["1"]
        assert kwargs.get("knowledge_cutoff") == cutoff
        raise failure

    monkeypatch.setattr(
        query_services, "get_financial_fact_repository", lambda: SimpleNamespace(get_facts=read)
    )
    result = query_services.query_published_financial_facts("600000.SH", knowledge_cutoff=cutoff)
    assert result["rows"] == []
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "financial_fact_provenance_conflict"
    assert result["freshness_status"] == "unverified"
    assert result["publication_id"] == "pub-2026-08-02"
    assert "private detail" not in str(result)

    failure = DataValidationError("unrelated failure")
    with pytest.raises(DataValidationError, match="unrelated failure"):
        query_services.query_published_financial_facts("600000.SH", knowledge_cutoff=cutoff)


def test_published_financial_query_fails_closed_without_member_reader(monkeypatch) -> None:
    """A compatibility repository without members cannot fall back to raw facts."""

    publication = _publication()
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: SimpleNamespace(get_current=lambda *_args: publication),
    )
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: (_ for _ in ()).throw(AssertionError("raw financial facts must not be read")),
    )

    result = query_services.query_published_financial_facts("600000.SH")

    assert result["rows"] == []
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "publication_member_snapshot_invalid"


def test_published_coverage_projects_only_current_members(monkeypatch) -> None:
    """Coverage APIs use the validated member snapshot and reject malformed members."""

    from apps.data_center.application import public_published_queries

    member = _member(
        publication_id="pub-coverage",
        dataset_key="equity.valuation.fact",
        fact_pk="41",
    )
    monkeypatch.setattr(
        public_published_queries,
        "get_current_publication_freshness_gate",
        lambda *_args: {
            "publication_id": "pub-coverage",
            "must_not_use_for_decision": False,
        },
    )
    monkeypatch.setattr(
        public_published_queries,
        "get_canonical_publication_repository",
        lambda: SimpleNamespace(list_members=lambda _publication_id: [member]),
    )

    assert public_published_queries.list_published_valuation_covered_codes() == ["600000.SH"]

    malformed = replace(member, fact_table="data_center_financial_fact")
    monkeypatch.setattr(
        public_published_queries,
        "get_canonical_publication_repository",
        lambda: SimpleNamespace(list_members=lambda _publication_id: [malformed]),
    )
    assert public_published_queries.list_published_valuation_covered_codes() == []


def test_published_coverage_fails_closed_without_current_or_member_reader(monkeypatch) -> None:
    """Coverage returns no candidates when current publication evidence is unavailable."""

    from apps.data_center.application import public_published_queries

    monkeypatch.setattr(
        public_published_queries,
        "get_current_publication_freshness_gate",
        lambda *_args: None,
    )
    assert public_published_queries.list_published_valuation_covered_codes() == []

    monkeypatch.setattr(
        public_published_queries,
        "get_current_publication_freshness_gate",
        lambda *_args: {
            "publication_id": "pub-coverage",
            "must_not_use_for_decision": False,
        },
    )
    monkeypatch.setattr(
        public_published_queries,
        "get_canonical_publication_repository",
        lambda: SimpleNamespace(),
    )
    assert public_published_queries.list_published_valuation_covered_codes() == []


def test_published_macro_facts_block_old_member_observation(monkeypatch) -> None:
    """Macro publication metadata cannot wash an old source observation into current reads."""

    publication_repo = _PublicationRepository(
        oldest_observed_at=datetime(2025, 7, 1, tzinfo=UTC),
    )
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: publication_repo,
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(
            get_active=lambda *_args: SimpleNamespace(freshness_seconds=86_400)
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_macro_fact_repository",
        lambda: (_ for _ in ()).throw(AssertionError("stale macro facts must not be read")),
    )

    result = query_services.query_published_macro_fact_series("CN_PMI")

    assert result["rows"] == []
    assert result["publication_id"] == "pub-2026-08-02"
    assert result["freshness_status"] == "stale"
    assert result["blocked_reason"] == "canonical_publication_stale"


def test_published_macro_facts_use_only_publication_members(monkeypatch) -> None:
    """A current macro read must pass selected fact primary keys to the repository."""

    publication = _publication(
        dataset_key="macro.fact",
        publication_id="pub-macro-members",
        publication_key="CN_PMI",
        fact_pk="41",
    )
    publication_repo = _PublicationRepository(
        fixed_publication=publication,
        fixed_fact_pk="41",
    )
    seen: dict[str, object] = {}
    macro_repo = SimpleNamespace(
        get_series=lambda *_args, **kwargs: (
            seen.update(kwargs),
            [SimpleNamespace(to_dict=lambda: {"reporting_period": "2026-08-01"})],
        )[1]
    )
    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(query_services, "get_macro_fact_repository", lambda: macro_repo)

    result = query_services.query_published_macro_fact_series("CN_PMI")

    assert result["rows"] == [{"reporting_period": "2026-08-01"}]
    assert seen["fact_pks"] == ["41"]


def _nav_publication(monkeypatch, *, versioned: bool = False, available: bool = True):
    """Install a complete, hashed publication and its selected normalized facts."""
    from unittest.mock import Mock

    from apps.data_center.domain.entities import FundNavFact

    observed = datetime(2026, 7, 31, 16, tzinfo=UTC)
    released = observed + timedelta(hours=20)
    fetched = released + timedelta(minutes=10)
    policy = _PublicationPolicyRepository().get_active("fund.nav")
    if versioned:
        policy = replace(policy, policy_version="nav-read-test")
    pub = _publication(dataset_key="fund.nav", publication_id="pub-fund-members", as_of=observed)
    codes = ("110011.OF", "110012.OF")
    members = tuple(
        replace(
            _member(
                publication_id=pub.publication_id,
                dataset_key="fund.nav",
                fact_pk=str(i),
                observed_at=observed,
            ),
            natural_key=f"{code}:2026-08-01:test",
            available_at=released if available else None,
            fetched_at=fetched,
            source_published_at=None,
        )
        for i, code in enumerate(codes, 73)
    )
    pub = replace(
        pub,
        member_count=2,
        policy_version=policy.identity,
        publication_hash=publication_hash(
            tuple(member_reference(m) for m in members),
            policy_identity=policy.identity if versioned else None,
        ),
        coverage=replace(pub.coverage, requested_count=2, eligible_count=2, selected_count=2),
    )
    repo = SimpleNamespace(
        get_current=lambda *_: pub,
        list_members=Mock(return_value=members),
        get_fact_content_hashes=lambda _: {
            (m.fact_table, m.fact_pk): m.fact_content_hash for m in members
        },
        get_oldest_member_observed_at=lambda _: observed,
    )
    fact = FundNavFact(
        fund_code=codes[0],
        nav_date=date(2026, 8, 1),
        nav=1.23,
        source="test",
        fetched_at=fetched,
        available_at=released if available and versioned else None,
        source_record_id=members[0].source_record_id if available and versioned else "",
        raw_payload_hash=members[0].raw_payload_hash if available and versioned else "",
    )
    reader = Mock(return_value=[fact])
    monkeypatch.setattr(query_services, "get_canonical_publication_repository", lambda: repo)
    monkeypatch.setattr(
        query_services,
        "get_publication_policy_repository",
        lambda: SimpleNamespace(get_active=lambda _: policy),
    )
    monkeypatch.setattr(
        query_services, "get_fund_nav_repository", lambda: SimpleNamespace(get_series=reader)
    )
    return repo, reader, fact


def test_published_nav_precision_loss_blocks_the_series(monkeypatch) -> None:
    _, reader, fact = _nav_publication(monkeypatch, versioned=True)
    reader.side_effect = DataFetchError(code="FUND_NAV_PRECISION_LOSS")
    result = query_services.query_published_fund_nav_series(fact.fund_code)
    assert result["rows"] == [] and result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "fund_nav_precision_loss"
    reader.side_effect = DataFetchError(code="OTHER_FAILURE")
    with pytest.raises(DataFetchError):
        query_services.query_published_fund_nav_series(fact.fund_code)


def test_published_fund_nav_uses_only_publication_members(monkeypatch) -> None:
    """Require the requested fund's own member within the validated snapshot."""
    repo, reader, fact = _nav_publication(monkeypatch)
    result = query_services.query_published_fund_nav_series("110011.OF")
    assert result["rows"] == [fact.to_dict()]
    assert reader.call_args.kwargs["fact_pks"] == ["73"]
    assert repo.list_members.call_count == 1
    assert not result["must_not_use_for_decision"]


@pytest.mark.parametrize(
    "case", ["other_fund", "empty", "duplicate", "source", "date", "code", "range"]
)
def test_published_nav_rejects_missing_or_conflicting_rows(monkeypatch, case: str) -> None:
    """Neither a successful batch nor limit=1 can hide an invalid fund binding."""
    _, reader, fact = _nav_publication(monkeypatch)
    code = "110099.OF" if case == "other_fund" else fact.fund_code
    if case == "empty":
        reader.return_value = []
    elif case == "duplicate":
        reader.return_value = [fact, fact]
    elif case == "source":
        reader.return_value = [replace(fact, source="unselected")]
    elif case == "date":
        reader.return_value = [replace(fact, nav_date=date(2026, 7, 31))]
    elif case == "code":
        reader.return_value = [replace(fact, fund_code="110012.OF")]
    end = date(2026, 7, 31) if case == "range" else None
    result = query_services.query_published_fund_nav_series(code, end=end, limit=1)
    assert result["must_not_use_for_decision"] is True
    assert result["rows"] == []
    assert result["blocked_reason"] in {
        "canonical_publication_members_missing",
        "fund_nav_member_mismatch",
    }
    if case in {"other_fund", "range"}:
        reader.assert_not_called()


@pytest.mark.parametrize("available", [True, False])
def test_published_nav_reports_only_hash_bound_availability(monkeypatch, available: bool) -> None:
    """NAV date and retrieval time never stand in for a missing source clock."""
    _, reader, fact = _nav_publication(monkeypatch, versioned=True, available=available)
    result = query_services.query_published_fund_nav_series(fact.fund_code)
    assert result["must_not_use_for_decision"] is (not available)
    if available:
        assert result["rows"] == [{**fact.to_dict(), "available_at": "2026-08-01T12:00:00+00:00"}]
    else:
        assert result["blocked_reason"] == "fund_nav_availability_missing"
        assert result["rows"] == []
    assert reader.call_count == 1


@pytest.mark.parametrize("limit", [0, -1, False, True, 1.5])
def test_published_nav_rejects_invalid_limits(monkeypatch, limit: object) -> None:
    """Never return an unrestricted empty result or silently truncate on invalid input."""
    _, reader, fact = _nav_publication(monkeypatch, versioned=True)
    result = query_services.query_published_fund_nav_series(fact.fund_code, limit=limit)
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "fund_nav_limit_invalid"
    assert result["rows"] == []
    reader.assert_not_called()


@pytest.mark.parametrize("case", ["missing", "other_clock", "fetched", "record", "body"])
def test_published_nav_requires_member_and_fact_source_agreement(monkeypatch, case: str) -> None:
    """A bound member cannot supply evidence missing from the returned NAV fact."""
    _, reader, fact = _nav_publication(monkeypatch, versioned=True)
    drift = {
        "missing": {"available_at": None, "source_record_id": "", "raw_payload_hash": ""},
        "other_clock": {"available_at": fact.available_at + timedelta(seconds=1)},
        "fetched": {"fetched_at": fact.fetched_at + timedelta(seconds=1)},
        "record": {"source_record_id": "other"},
        "body": {"raw_payload_hash": "b" * 64},
    }
    reader.return_value = [replace(fact, **drift[case])]
    result = query_services.query_published_fund_nav_series(fact.fund_code, limit=1)
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "fund_nav_member_conflict" and result["rows"] == []


def test_published_nav_keeps_global_freshness_and_member_digest_checks(monkeypatch) -> None:
    """An acceptable selected row must not hide a stale publication or changed member."""
    repo, reader, fact = _nav_publication(monkeypatch, versioned=True)
    repo.get_oldest_member_observed_at = lambda _: datetime(2001, 1, 1, tzinfo=UTC)
    result = query_services.query_published_fund_nav_series(fact.fund_code)
    assert result["blocked_reason"] == "canonical_publication_stale"
    reader.assert_not_called()
    repo, reader, fact = _nav_publication(monkeypatch, versioned=True)
    first, second = repo.list_members.return_value
    repo.list_members.return_value = (replace(first, available_at=None), second)
    result = query_services.query_published_fund_nav_series(fact.fund_code)
    assert result["must_not_use_for_decision"] and result["rows"] == []
    reader.assert_not_called()


def test_published_financial_facts_fail_closed_before_repository_query(monkeypatch) -> None:
    """Missing D4 publication blocks before a financial repository call."""

    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: SimpleNamespace(get_current=lambda *_args: None),
    )
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: (_ for _ in ()).throw(AssertionError("financial repository must not be read")),
    )

    result = query_services.query_published_financial_facts("600000.SH")

    assert result["rows"] == []
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "canonical_publication_missing"


def test_published_gate_blocks_old_member_observation_even_when_publication_is_new(
    monkeypatch,
) -> None:
    """A newly-created publication cannot wash an old source observation into current data."""

    publication_repo = _PublicationRepository(
        publication_id="pub-new",
        oldest_observed_at=datetime(2025, 7, 1, tzinfo=UTC),
    )
    contract_repo = SimpleNamespace(
        get_active=lambda *_args: SimpleNamespace(freshness_seconds=86_400),
    )
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: publication_repo,
    )
    monkeypatch.setattr(query_services, "get_dataset_contract_repository", lambda: contract_repo)
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: (_ for _ in ()).throw(AssertionError("stale facts must not be read")),
    )

    result = query_services.query_published_financial_facts("600000.SH")

    assert result["rows"] == []
    assert result["publication_id"] == "pub-new"
    assert result["freshness_status"] == "stale"
    assert result["blocked_reason"] == "canonical_publication_stale"


@pytest.mark.parametrize("dataset", ["equity.quote.snapshot", "equity.price.bar"])
@pytest.mark.parametrize(
    ("case", "expected", "calendar_calls"),
    [
        ("two_closes", "latest_completed_session", 1),
        ("pre_open_mix", "stale", 0),
        ("prior_session_mix", "stale", 0),
        ("intraday", "stale", 0),
        ("unrecognized_market", "stale", 0),
        ("outside_lookback", "stale", 0),
        ("one_second_later", "stale", 0),
        ("no_calendar", "stale", 1),
        ("fresh_intraday", "fresh", 0),
    ],
)
def test_market_session_waiver_checks_all_members_before_calendar(
    monkeypatch, dataset, case, expected, calendar_calls
) -> None:
    """A previous close must not legitimize another member's clock, even for one asset."""
    close = datetime(2026, 9, 24, 7, tzinfo=UTC)
    reference = datetime(2026, 9, 25, 1, 25, tzinfo=UTC)
    first = second = close
    second_code = "000001.SZ"
    if case == "pre_open_mix":
        second = reference - timedelta(minutes=5)
    elif case == "prior_session_mix":
        second = close - timedelta(days=1)
    elif case in {"intraday", "fresh_intraday"}:
        first = second = close - timedelta(hours=5)
        if case == "fresh_intraday":
            reference = first + timedelta(minutes=1)
    elif case == "unrecognized_market":
        second_code = "000001.HK"
    elif case == "outside_lookback":
        reference += timedelta(days=60)
    elif case == "one_second_later":
        second += timedelta(seconds=1)
        if dataset == "equity.quote.snapshot":
            expected, calendar_calls = "latest_completed_session", 1

    publication = _publication(
        dataset_key=dataset, as_of=max(first, second), published_at=max(first, second)
    )
    members = tuple(
        replace(
            _member(
                publication_id=publication.publication_id,
                dataset_key=dataset,
                fact_pk=str(index),
                observed_at=clock,
            ),
            natural_key=(
                f"{code}:{clock.isoformat()}:test"
                if dataset == "equity.quote.snapshot"
                else f"{code}:{clock.date()}:1d:none:test"
            ),
        )
        for index, (code, clock) in enumerate((("600000.SH", first), (second_code, second)), 1)
    )
    publication = replace(
        publication,
        member_count=2,
        publication_hash=publication_hash(
            tuple(member_reference(m) for m in sorted(members, key=lambda item: item.natural_key))
        ),
        coverage=replace(
            publication.coverage, requested_count=2, eligible_count=2, selected_count=2
        ),
    )
    repository = SimpleNamespace(
        get_current=lambda *_: publication,
        list_members=lambda _: members,
        get_fact_content_hashes=lambda _: {
            (m.fact_table, m.fact_pk): m.fact_content_hash for m in members
        },
        get_oldest_member_observed_at=lambda _: min(first, second),
    )
    calls = []

    def completed(now: datetime) -> date | None:
        calls.append(now)
        return None if case == "no_calendar" else close.date()

    monkeypatch.setattr(query_services, "latest_completed_cn_market_session", completed)
    monkeypatch.setattr(query_services, "get_canonical_publication_repository", lambda: repository)
    monkeypatch.setattr(
        _DatasetContractRepository,
        "get_active",
        lambda *_: SimpleNamespace(freshness_seconds=14400),
    )
    gate = query_services._publication_gate(
        dataset,
        "current",
        now=reference,
        asset_code="600000.SH" if dataset == "equity.price.bar" else None,
    )
    assert gate is not None
    assert gate["freshness_status"] == expected
    assert gate["must_not_use_for_decision"] is (expected == "stale")
    if expected == "stale":
        assert gate["blocked_reason"] == "canonical_publication_stale"
    assert calls == [reference] * calendar_calls


def test_market_publication_accepts_latest_completed_session_after_hour_ttl(
    monkeypatch,
) -> None:
    observation = datetime(2026, 9, 24, 7, 0, tzinfo=UTC)
    publication = _publication(
        dataset_key="equity.quote.snapshot",
        publication_id="pub-market-close",
        as_of=observation,
        published_at=datetime(2026, 9, 24, 8, 0, tzinfo=UTC),
    )
    repository = _PublicationRepository(
        fixed_publication=publication,
        oldest_observed_at=observation,
    )
    monkeypatch.setattr(query_services, "get_canonical_publication_repository", lambda: repository)
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(
            get_active=lambda *_args: SimpleNamespace(freshness_seconds=4 * 3600)
        ),
    )

    closed_session = query_services._publication_gate(
        "equity.quote.snapshot",
        "current",
        now=datetime(2026, 9, 24, 13, 0, tzinfo=UTC),
    )
    next_session = query_services._publication_gate(
        "equity.quote.snapshot",
        "current",
        now=datetime(2026, 9, 25, 13, 0, tzinfo=UTC),
    )

    assert closed_session is not None
    assert closed_session["must_not_use_for_decision"] is False
    assert closed_session["freshness_status"] == "latest_completed_session"
    assert next_session is not None
    assert next_session["must_not_use_for_decision"] is True
    assert next_session["blocked_reason"] == "canonical_publication_stale"


def test_published_gate_blocks_old_publication_as_of_even_when_member_was_reindexed(
    monkeypatch,
) -> None:
    """A refreshed member index must not hide an old publication knowledge boundary."""

    publication = _publication(
        publication_id="pub-reindexed",
        as_of=datetime(2025, 7, 1, tzinfo=UTC),
    )
    publication_repo = _PublicationRepository(
        fixed_publication=publication,
        oldest_observed_at=datetime(2026, 8, 2, tzinfo=UTC),
    )
    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(
            get_active=lambda *_args: SimpleNamespace(freshness_seconds=86_400)
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: (_ for _ in ()).throw(AssertionError("old publication must not be read")),
    )

    result = query_services.query_published_financial_facts("600000.SH")

    assert result["rows"] == []
    assert result["publication_id"] == "pub-reindexed"
    assert result["freshness_status"] == "stale"
    assert result["blocked_reason"] == "canonical_publication_stale"


def test_published_gate_blocks_when_member_freshness_policy_is_missing(monkeypatch) -> None:
    """A real publication repository must not bypass an absent freshness contract."""

    publication_repo = _PublicationRepository(
        oldest_observed_at=_RAISE_OLDEST,
    )
    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(get_active=lambda *_args: None),
    )

    result = query_services.query_published_financial_facts("600000.SH")

    assert result["rows"] == []
    assert result["freshness_status"] == "unverified"
    assert result["blocked_reason"] == "publication_freshness_policy_missing"


def test_published_gate_blocks_missing_member_observation(monkeypatch) -> None:
    """A publication with no source observation cannot be treated as current."""

    publication_repo = _PublicationRepository(oldest_observed_at=None)
    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(
            get_active=lambda *_args: SimpleNamespace(freshness_seconds=86_400)
        ),
    )

    result = query_services._publication_gate("equity.financial.fact", "current")

    assert result is not None
    assert result["freshness_status"] == "missing"
    assert result["blocked_reason"] == "publication_observation_missing"


def test_published_gate_blocks_naive_member_observation(monkeypatch) -> None:
    """A naive source timestamp must not enter a timezone-aware decision read."""

    publication_repo = _PublicationRepository(oldest_observed_at=datetime(2025, 7, 1))
    monkeypatch.setattr(
        query_services, "get_canonical_publication_repository", lambda: publication_repo
    )
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(
            get_active=lambda *_args: SimpleNamespace(freshness_seconds=86_400)
        ),
    )

    result = query_services._publication_gate("equity.financial.fact", "current")

    assert result is not None
    assert result["freshness_status"] == "invalid"
    assert result["blocked_reason"] == "publication_observation_naive"


def test_published_rows_are_bounded_by_publication_as_of(monkeypatch) -> None:
    """A current publication must not expose facts observed after its knowledge boundary."""

    publication_repo = _PublicationRepository(publication_id="pub-as-of")
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: publication_repo,
    )

    captured: dict[str, object] = {}
    monkeypatch.setattr(
        query_services,
        "get_price_bar_repository",
        lambda: SimpleNamespace(
            get_bars=lambda asset_code, start=None, end=None, limit=500, **kwargs: captured.update(
                price_end=end
            )
            or []
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: SimpleNamespace(
            get_facts=lambda asset_code, period_type=None, limit=20, end=None, **kwargs: captured.update(
                financial_end=end
            )
            or []
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_valuation_fact_repository",
        lambda: SimpleNamespace(
            get_series=lambda asset_code, start=None, end=None, **kwargs: captured.update(
                valuation_end=end
            )
            or []
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_capital_flow_repository",
        lambda: SimpleNamespace(
            get_series=lambda asset_code, start=None, end=None, limit=None, **kwargs: captured.update(
                capital_flow_end=end
            )
            or []
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_news_repository",
        lambda: SimpleNamespace(
            get_recent=lambda asset_code=None, limit=50, end=None, **kwargs: captured.update(
                news_end=end
            )
            or []
        ),
    )

    query_services.query_published_price_bar_series("600000.SH")
    query_services.query_published_financial_facts("600000.SH")
    query_services.query_published_valuation_facts("600000.SH")
    query_services.query_published_capital_flow_series("600000.SH")
    query_services.query_published_market_news(asset_code="600000.SH")

    expected_end = date(2026, 8, 1)
    assert captured == {
        "price_end": expected_end,
        "financial_end": expected_end,
        "valuation_end": expected_end,
        "capital_flow_end": expected_end,
        "news_end": expected_end,
    }


def test_publication_as_of_date_uses_china_market_calendar_across_utc_midnight() -> None:
    """UTC evening must not truncate the following China-market fact date."""

    assert query_services._publication_as_of_date(
        {"as_of": datetime(2026, 8, 8, 16, 30, tzinfo=UTC).isoformat()}
    ) == date(2026, 8, 9)


@pytest.mark.parametrize("policy_version", ["legacy", "evidence-v2"])
@pytest.mark.parametrize("late_evidence", ["published_at", "observed_at", "fetched_at"])
def test_published_price_series_respects_knowledge_cutoff_without_raw_fallback(
    monkeypatch, policy_version: str, late_evidence: str
) -> None:
    """A selected publication and its members must be known at the supplied cutoff."""

    from unittest.mock import Mock

    cutoff = datetime(2026, 8, 2, 12, tzinfo=UTC)
    member_time = cutoff - timedelta(hours=2)
    member = _member(
        publication_id="price-cutoff",
        dataset_key="equity.price.bar",
        observed_at=member_time,
    )
    as_of = member_time
    published_at = cutoff - timedelta(hours=1)
    if late_evidence == "published_at":
        published_at = cutoff + timedelta(hours=1)
    elif late_evidence == "observed_at":
        member_time = cutoff + timedelta(hours=1)
        member = replace(
            member,
            observed_at=member_time,
            available_at=member_time,
            fetched_at=member_time,
            source_published_at=member_time,
        )
    else:
        member = replace(member, fetched_at=cutoff + timedelta(hours=1))

    policy = _PublicationPolicyRepository().get_active("equity.price.bar")
    if policy_version != "legacy":
        policy = replace(policy, policy_version=policy_version)
        monkeypatch.setattr(
            query_services,
            "get_publication_policy_repository",
            lambda: SimpleNamespace(get_active=lambda _dataset_key: policy),
        )
    publication = _publication(
        dataset_key="equity.price.bar",
        publication_id="price-cutoff",
        as_of=as_of,
        published_at=published_at,
    )
    publication = replace(
        publication,
        policy_version=policy.identity,
        publication_hash=publication_hash(
            (member_reference(member),),
            policy_identity=policy.identity if policy.uses_versioned_evidence else None,
        ),
    )
    repository = SimpleNamespace(
        get_current=lambda *_args: publication,
        list_members=lambda _publication_id: (member,),
        get_fact_content_hashes=lambda _members: {
            (member.fact_table, member.fact_pk): member.fact_content_hash
        },
        get_oldest_member_observed_at=lambda _publication_id: member.observed_at,
    )
    raw_facts = Mock(return_value=[{"asset_code": "600000.SH", "close": 12.5}])
    monkeypatch.setattr(query_services, "get_canonical_publication_repository", lambda: repository)
    monkeypatch.setattr(query_services, "fetch_price_bar_payloads", raw_facts)

    result = query_services.query_published_price_bar_series("600000.SH", knowledge_cutoff=cutoff)

    assert result["must_not_use_for_decision"] is True
    assert result["rows"] == []
    raw_facts.assert_not_called()


def test_published_price_series_passes_cutoff_to_existing_publication_gate(monkeypatch) -> None:
    """The explicit knowledge clock also governs freshness age in the same gate."""

    cutoff = datetime(2026, 8, 4, 12, tzinfo=UTC)
    as_of = cutoff - timedelta(days=2)
    publication = _publication(
        dataset_key="equity.price.bar",
        publication_id="price-cutoff-clock",
        as_of=as_of,
        published_at=as_of + timedelta(hours=1),
    )
    repository = _PublicationRepository(fixed_publication=publication)
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: repository,
    )
    monkeypatch.setattr(query_services, "fetch_price_bar_payloads", lambda **_kwargs: [])
    original_gate = query_services._publication_gate
    captured: dict[str, object] = {}

    def _capture_gate(
        dataset_key: str,
        publication_key: str,
        *,
        now: datetime | None = None,
        asset_code: str | None = None,
    ) -> dict[str, object] | None:
        captured["now"] = now
        return original_gate(
            dataset_key,
            publication_key,
            now=now,
            asset_code=asset_code,
        )

    monkeypatch.setattr(query_services, "_publication_gate", _capture_gate)

    result = query_services.query_published_price_bar_series("600000.SH", knowledge_cutoff=cutoff)

    assert captured["now"] == cutoff
    assert result["age_seconds"] == (cutoff - as_of).total_seconds()
    assert result["must_not_use_for_decision"] is False, result


@pytest.mark.parametrize(
    "invalid_cutoff",
    [
        pytest.param(datetime(2026, 8, 4, 12), id="naive-datetime"),
        pytest.param(date(2026, 8, 4), id="date-is-not-datetime"),
    ],
)
def test_published_price_series_rejects_invalid_knowledge_cutoff(
    monkeypatch, invalid_cutoff: object
) -> None:
    """Invalid explicit cutoffs fail before publication or fact repositories are read."""

    def _unexpected_gate(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("invalid knowledge cutoff must fail before gate lookup")

    monkeypatch.setattr(query_services, "_publication_gate", _unexpected_gate)

    with pytest.raises(ValueError, match="timezone-aware datetime"):
        query_services.query_published_price_bar_series(
            "600000.SH", knowledge_cutoff=cast(datetime, invalid_cutoff)
        )


def test_fetch_price_bar_payload_retains_legacy_fields_and_adds_real_metadata(monkeypatch) -> None:
    """Fact-PK scoped reads preserve legacy fields and expose stored metadata."""

    fetched_at = datetime(2026, 8, 1, 8, tzinfo=UTC)
    bar = PriceBar(
        asset_code="600000.SH",
        bar_date=date(2026, 8, 1),
        open=10.0,
        high=11.0,
        low=9.5,
        close=10.5,
        volume=1200.0,
        amount=12600.0,
        source="fixture-provider",
        fetched_at=fetched_at,
    )
    calls: list[dict[str, object]] = []

    def _get_bars(
        asset_code: str,
        *,
        start: date | None = None,
        end: date | None = None,
        limit: int = 100,
        fact_pks: list[str] | None = None,
    ) -> list[PriceBar]:
        calls.append(
            {
                "asset_code": asset_code,
                "start": start,
                "end": end,
                "limit": limit,
                "fact_pks": fact_pks,
            }
        )
        return [bar]

    monkeypatch.setattr(
        query_services,
        "get_price_bar_repository",
        lambda: SimpleNamespace(get_bars=_get_bars),
    )

    rows = query_services.fetch_price_bar_payloads(
        asset_code="600000.SH",
        start_date=date(2026, 8, 1),
        end_date=date(2026, 8, 2),
        limit=17,
        fact_pks=["fact-price-1"],
    )

    assert calls == [
        {
            "asset_code": "600000.SH",
            "start": date(2026, 8, 1),
            "end": date(2026, 8, 2),
            "limit": 17,
            "fact_pks": ["fact-price-1"],
        }
    ]
    assert rows == [
        {
            "asset_code": "600000.SH",
            "timestamp": "2026-08-01",
            "period": "1d",
            "adjustment": "none",
            "open": 10.0,
            "high": 11.0,
            "low": 9.5,
            "close": 10.5,
            "volume": 1200.0,
            "amount": 12600.0,
            "source": "fixture-provider",
            "fetched_at": fetched_at.isoformat(),
            "ingested_run_id": "",
        }
    ]


@pytest.mark.parametrize(
    ("adjustment", "ingested_run_id"),
    (
        (PriceAdjustment.NONE, ""),
        (PriceAdjustment.FORWARD, "22222222-2222-4222-8222-222222222222"),
        (PriceAdjustment.BACKWARD, "33333333-3333-4333-8333-333333333333"),
    ),
    ids=("none-no-run-id", "qfq-batch", "hfq-batch"),
)
def test_fetch_price_bar_payload_preserves_adjustment_batch_and_source_clock(
    monkeypatch,
    adjustment: PriceAdjustment,
    ingested_run_id: str,
) -> None:
    """Payload metadata comes from the PriceBar without inventing source clocks."""

    fetched_at = datetime(2026, 8, 1, 8, 17, tzinfo=UTC)
    bar = PriceBar(
        asset_code="600000.SH",
        bar_date=date(2026, 8, 1),
        open=10.0,
        high=11.0,
        low=9.5,
        close=10.5,
        volume=1200.0,
        amount=12600.0,
        source="fixture-provider",
        fetched_at=fetched_at,
        adjustment=adjustment,
        ingested_run_id=ingested_run_id,
    )

    def _get_bars(*_args: object, **_kwargs: object) -> list[PriceBar]:
        return [bar]

    monkeypatch.setattr(
        query_services,
        "get_price_bar_repository",
        lambda: SimpleNamespace(get_bars=_get_bars),
    )

    row = query_services.fetch_price_bar_payloads(asset_code="600000.SH")[0]

    assert row["adjustment"] == adjustment.value
    assert row["ingested_run_id"] == ingested_run_id
    assert row["fetched_at"] == fetched_at.isoformat()
    assert "observed_at" not in row
    assert "available_at" not in row
    assert "unit" not in row
    assert type(row["open"]) is float
    assert type(row["close"]) is float


def test_fetch_price_bar_payloads_remain_oldest_to_newest(monkeypatch) -> None:
    """Adding metadata does not alter the cross-app series ordering contract."""

    fetched_at = datetime(2026, 8, 2, 8, tzinfo=UTC)
    earlier = PriceBar(
        asset_code="600000.SH",
        bar_date=date(2026, 8, 1),
        open=10.0,
        high=11.0,
        low=9.5,
        close=10.5,
        source="fixture-provider",
        fetched_at=fetched_at,
    )
    later = replace(earlier, bar_date=date(2026, 8, 2), close=10.6)

    def _get_bars(*_args: object, **_kwargs: object) -> list[PriceBar]:
        return [later, earlier]

    monkeypatch.setattr(
        query_services,
        "get_price_bar_repository",
        lambda: SimpleNamespace(get_bars=_get_bars),
    )

    rows = query_services.fetch_price_bar_payloads(asset_code="600000.SH")

    assert [row["timestamp"] for row in rows] == ["2026-08-01", "2026-08-02"]


def test_published_quotes_reject_snapshots_after_publication_as_of(monkeypatch) -> None:
    """A quote newer than the selected publication cannot leak into its current read."""

    publication_repo = _PublicationRepository(
        fixed_publication=_publication(
            dataset_key="equity.quote.snapshot",
            publication_id="pub-quote-as-of",
            as_of=datetime(2026, 8, 1, 12, tzinfo=UTC),
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: publication_repo,
    )
    monkeypatch.setattr(
        query_services,
        "get_quote_snapshot_repository",
        lambda: SimpleNamespace(
            get_latest=lambda _asset_code, **_kwargs: SimpleNamespace(
                snapshot_at=datetime(2026, 8, 2, tzinfo=UTC),
                to_dict=lambda: {"snapshot_at": "2026-08-02T00:00:00+00:00"},
            )
        ),
    )

    result = query_services.query_published_quote_payloads(["600000.SH"])

    assert result["rows"] == []
    assert result["as_of"] == "2026-08-01T12:00:00+00:00"


def test_published_core_queries_are_bound_to_publication_member_fact_pks(monkeypatch) -> None:
    """Published core reads must query only fact rows selected by that publication."""

    tables = {
        "equity.price.bar": "data_center_price_bar",
        "equity.quote.snapshot": "data_center_quote_snapshot",
        "equity.financial.fact": "data_center_financial_fact",
        "equity.valuation.fact": "data_center_valuation_fact",
    }
    member_pks = {dataset_key: f"{index + 1}" for index, dataset_key in enumerate(tables)}

    publication_repo = _PublicationRepository(
        fact_pks=member_pks,
    )

    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: publication_repo,
    )
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        query_services,
        "get_price_bar_repository",
        lambda: SimpleNamespace(
            get_bars=lambda *args, **kwargs: captured.update(price_pks=kwargs["fact_pks"]) or []
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_quote_snapshot_repository",
        lambda: SimpleNamespace(
            get_latest=lambda *args, **kwargs: captured.update(quote_pks=kwargs["fact_pks"])
            or None,
            get_series=lambda *args, **kwargs: captured.update(quote_series_pks=kwargs["fact_pks"])
            or [],
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: SimpleNamespace(
            get_facts=lambda *args, **kwargs: captured.update(financial_pks=kwargs["fact_pks"])
            or []
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_valuation_fact_repository",
        lambda: SimpleNamespace(
            get_series=lambda *args, **kwargs: captured.update(valuation_pks=kwargs["fact_pks"])
            or []
        ),
    )

    query_services.query_published_price_bar_series("600000.SH")
    query_services.query_published_quote_payloads(["600000.SH"])
    query_services.query_published_quote_series("600000.SH")
    query_services.query_published_financial_facts("600000.SH")
    query_services.query_published_valuation_facts("600000.SH")

    assert captured == {
        "price_pks": [member_pks["equity.price.bar"]],
        "quote_pks": [member_pks["equity.quote.snapshot"]],
        "quote_series_pks": [member_pks["equity.quote.snapshot"]],
        "financial_pks": [member_pks["equity.financial.fact"]],
        "valuation_pks": [member_pks["equity.valuation.fact"]],
    }


def test_published_query_blocks_when_publication_members_are_missing(monkeypatch) -> None:
    """A current publication without selected members must never fall back to full tables."""

    publication_repo = _PublicationRepository(
        publication_id="pub-empty",
        missing_members=True,
    )

    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: publication_repo,
    )
    monkeypatch.setattr(
        query_services,
        "get_financial_fact_repository",
        lambda: (_ for _ in ()).throw(
            AssertionError("memberless publication must not query facts")
        ),
    )

    result = query_services.query_published_financial_facts("600000.SH")

    assert result["rows"] == []
    assert result["must_not_use_for_decision"] is True
    assert result["blocked_reason"] == "publication_member_snapshot_invalid"


def test_published_d7_d9_queries_are_bound_to_publication_member_fact_pks(monkeypatch) -> None:
    """Sector, news, and capital-flow current reads must share publication members."""

    tables = {
        "sector.membership": "data_center_sector_membership",
        "market.news": "data_center_news_fact",
        "market.capital_flow": "data_center_capital_flow_fact",
    }

    member_pks = {dataset_key: f"{dataset_key}-1" for dataset_key in tables}
    publication_repo = _PublicationRepository(fact_pks=member_pks)

    monkeypatch.setattr(
        query_services,
        "get_canonical_publication_repository",
        lambda: publication_repo,
    )
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        query_services,
        "get_sector_membership_repository",
        lambda: SimpleNamespace(
            get_members=lambda *args, **kwargs: captured.update(sector_pks=kwargs["fact_pks"]) or []
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_news_repository",
        lambda: SimpleNamespace(
            get_recent=lambda *args, **kwargs: captured.update(news_pks=kwargs["fact_pks"]) or [],
            list_market_news_for_date=lambda *args, **kwargs: captured.update(
                market_news_pks=kwargs["fact_pks"]
            )
            or [],
        ),
    )
    monkeypatch.setattr(
        query_services,
        "get_capital_flow_repository",
        lambda: SimpleNamespace(
            get_series=lambda *args, **kwargs: captured.update(flow_pks=kwargs["fact_pks"]) or []
        ),
    )

    query_services.query_published_sector_memberships("SW1_BANK")
    query_services.query_published_market_news(asset_code="600000.SH")
    query_services.query_published_market_news(target_date=date(2026, 8, 1))
    query_services.query_published_capital_flow_series("600000.SH")

    assert captured == {
        "sector_pks": ["sector.membership-1"],
        "news_pks": ["market.news-1"],
        "market_news_pks": ["market.news-1"],
        "flow_pks": ["market.capital_flow-1"],
    }
