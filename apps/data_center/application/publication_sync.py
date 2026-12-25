"""Application services that turn persisted facts into canonical publications."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    CoverageSnapshot,
    PublicationFactReference,
    PublicationState,
)
from apps.data_center.domain.entities import (
    CapitalFlowFact,
    FinancialFact,
    FundNavFact,
    NewsFact,
    PriceBar,
    QuoteSnapshot,
    SectorMembershipFact,
)
from apps.data_center.domain.fund_nav import unique_fund_nav_facts
from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.domain.protocols import (
    DatasetContractRepositoryProtocol,
    PublicationPolicyRepositoryProtocol,
)
from apps.data_center.domain.publication_evidence import validate_publication_evidence
from apps.data_center.domain.publication_snapshot_policy import publication_selected_source_summary

from .control_plane import (
    CanonicalPublicationRepositoryPort,
    PublishCanonicalDatasetUseCase,
    require_generic_publication_lane,
)
from .publication_idempotence import publication_replay_matches
from .publication_sync_market import (
    PriceBarPublicationCandidateRepositoryProtocol,
    PublishPriceBarBatchUseCase,
    PublishQuoteSnapshotBatchUseCase,
    PublishSectorMembershipBatchUseCase,
    QuoteSnapshotPublicationCandidateRepositoryProtocol,
    SectorMembershipPublicationCandidateRepositoryProtocol,
)
from .publication_utils import publication_hash as _publication_hash
from .publication_utils import publication_member_from_reference
from .valuation_publication import (
    PublishValuationBatchUseCase,
    ValuationPublicationCandidateRepositoryProtocol,
)


class NewsPublicationCandidateRepositoryProtocol(Protocol):
    """Port for resolving just-written news facts to canonical row ids."""

    def list_publication_candidates(
        self, articles: Sequence[NewsFact]
    ) -> list[PublicationFactReference]: ...


class PublishNewsBatchUseCase:
    """Publish one idempotent member snapshot after a news sync write."""

    dataset_key = "market.news"
    fact_table = "data_center_news_fact"

    def __init__(
        self,
        *,
        fact_repository: NewsPublicationCandidateRepositoryProtocol,
        publication_repository: CanonicalPublicationRepositoryPort,
        policy_repository: PublicationPolicyRepositoryProtocol,
        contract_repository: DatasetContractRepositoryProtocol,
    ) -> None:
        self._facts = fact_repository
        self._publications = publication_repository
        self._policies = policy_repository
        self._contracts = contract_repository
        self._publisher = PublishCanonicalDatasetUseCase(publication_repository)

    def execute(
        self,
        articles: Sequence[NewsFact],
        *,
        provider_name: str,
        publication_key: str = "current",
        run_id: str = "",
        published_at: datetime | None = None,
    ) -> CanonicalPublication | None:
        """Resolve, validate and atomically publish the rows from one sync.

        A repeated provider response produces the same publication/member ids
        and returns the existing current publication without creating another
        version. Missing candidate rows are counted in coverage and fail closed
        through the active Dataset Publication Policy. Current publications
        contain only observations inside the active Dataset Contract freshness
        window, while non-current publication keys retain their supplied scope.
        """

        normalized_key = publication_key.strip()
        if not normalized_key:
            raise ValueError("publication_key cannot be empty")
        provider = provider_name.strip()
        if not provider:
            raise ValueError("provider_name cannot be empty")
        publish_time = published_at or datetime.now(UTC)
        if publish_time.tzinfo is None or publish_time.utcoffset() is None:
            raise ValueError("published_at must be timezone-aware")
        unique_articles = _unique_articles(articles)
        if not unique_articles:
            return None
        for article in unique_articles:
            observed_at = article.published_at
            if observed_at.tzinfo is None or observed_at.utcoffset() is None:
                raise ValueError("news observation must be timezone-aware")
            if observed_at > publish_time:
                raise ValueError("news observation cannot be later than publication time")
        if normalized_key == "current":
            contract = self._contracts.get_active(self.dataset_key)
            freshness_seconds = contract.freshness_seconds if contract is not None else None
            if (
                isinstance(freshness_seconds, bool)
                or not isinstance(freshness_seconds, int)
                or freshness_seconds <= 0
            ):
                raise ValueError(f"No active freshness contract for {self.dataset_key}")
            freshness_cutoff = publish_time - timedelta(seconds=freshness_seconds)
            unique_articles = [
                article for article in unique_articles if article.published_at >= freshness_cutoff
            ]
            if not unique_articles:
                return None
        references = self._deduplicate_references(
            self._facts.list_publication_candidates(unique_articles)
        )
        if not references:
            return None
        policy = self._policies.get_active(self.dataset_key)
        if policy is None:
            raise ValueError(f"No active publication policy for {self.dataset_key}")
        if policy.dataset.value != self.dataset_key:
            raise ValueError("Publication policy dataset mismatch")
        observed = [reference.observed_at for reference in references]
        as_of = max(observed)
        if as_of > publish_time:
            raise ValueError("news observation cannot be later than publication time")

        validate_publication_evidence(policy, references, published_at=publish_time)
        publication_hash = _publication_hash(
            references, policy_identity=policy.identity if policy.uses_versioned_evidence else None
        )
        current = self._publications.get_current(self.dataset_key, normalized_key)
        if current is not None and publication_replay_matches(
            policy,
            current,
            references,
            self._publications.list_members(current.publication_id),
            knowledge_cutoff=publish_time,
        ):
            return current
            # A legacy/memberless row with the same content hash is repaired
            # through the atomic writer instead of being treated as success.

        publication_id = str(
            uuid5(
                NAMESPACE_URL,
                f"agomtradepro:{self.dataset_key}:{normalized_key}:{publication_hash}",
            )
        )
        members = tuple(
            publication_member_from_reference(
                reference,
                member_id=str(uuid5(uuid5(NAMESPACE_URL, publication_id), reference.natural_key)),
                publication_id=publication_id,
                dataset_key=self.dataset_key,
            )
            for reference in references
        )
        requested_count = len(unique_articles)
        coverage = CoverageSnapshot(
            coverage_id=str(uuid5(NAMESPACE_URL, f"coverage:{publication_id}")),
            publication_id=publication_id,
            requested_count=requested_count,
            eligible_count=len(references),
            selected_count=len(references),
            missing_count=requested_count - len(references),
            conflict_count=0,
            generated_at=publish_time,
        )
        publication = CanonicalPublication(
            publication_id=publication_id,
            dataset_key=self.dataset_key,
            publication_key=normalized_key,
            policy_version=policy.identity,
            state=PublicationState.PUBLISHED,
            selected_source=(
                publication_selected_source_summary(references)
                if policy.uses_versioned_evidence
                else provider
            ),
            publication_hash=publication_hash,
            coverage=coverage,
            member_count=len(members),
            conflict_count=0,
            as_of=as_of,
            published_at=publish_time,
            created_by="sync.news",
            run_id=run_id,
        )
        return self._publisher.execute(policy=policy, publication=publication, members=members)

    @staticmethod
    def _deduplicate_references(
        references: Sequence[PublicationFactReference],
    ) -> list[PublicationFactReference]:
        by_natural_key: dict[str, PublicationFactReference] = {}
        by_fact_pk: set[str] = set()
        for reference in references:
            if reference.fact_table != PublishNewsBatchUseCase.fact_table:
                raise ValueError("News publication candidate fact table mismatch")
            previous = by_natural_key.get(reference.natural_key)
            if previous is not None and previous.fact_pk != reference.fact_pk:
                raise ValueError("News publication natural key resolves to multiple facts")
            if reference.fact_pk in by_fact_pk:
                continue
            by_natural_key[reference.natural_key] = reference
            by_fact_pk.add(reference.fact_pk)
        return sorted(by_natural_key.values(), key=lambda item: item.natural_key)


class CapitalFlowPublicationCandidateRepositoryProtocol(Protocol):
    """Port for resolving persisted capital-flow rows to canonical ids."""

    def list_publication_candidates(
        self, facts: Sequence[CapitalFlowFact]
    ) -> list[PublicationFactReference]: ...


class PublishCapitalFlowBatchUseCase:
    """Publish one daily capital-flow member snapshot after sync."""

    dataset_key = "market.capital_flow"
    fact_table = "data_center_capital_flow_fact"

    def __init__(
        self,
        *,
        fact_repository: CapitalFlowPublicationCandidateRepositoryProtocol,
        publication_repository: CanonicalPublicationRepositoryPort,
        policy_repository: PublicationPolicyRepositoryProtocol,
    ) -> None:
        self._facts = fact_repository
        self._publications = publication_repository
        self._policies = policy_repository
        self._publisher = PublishCanonicalDatasetUseCase(publication_repository)

    def execute(
        self,
        facts: Sequence[CapitalFlowFact],
        *,
        provider_name: str,
        publication_key: str = "current",
        run_id: str = "",
        published_at: datetime | None = None,
    ) -> CanonicalPublication | None:
        """Resolve and atomically publish exact daily flow facts.

        ``flow_date`` is carried by the repository as the member observation
        boundary. The publication timestamp only records when the snapshot was
        assembled and can never wash out an old flow date.
        """

        normalized_key = publication_key.strip()
        if not normalized_key:
            raise ValueError("publication_key cannot be empty")
        provider = provider_name.strip()
        if not provider:
            raise ValueError("provider_name cannot be empty")
        unique_facts = _unique_capital_flow_facts(facts)
        if not unique_facts:
            return None
        references = self._deduplicate_references(
            self._facts.list_publication_candidates(unique_facts)
        )
        if not references:
            return None
        policy = self._policies.get_active(self.dataset_key)
        if policy is None:
            raise ValueError(f"No active publication policy for {self.dataset_key}")
        if policy.dataset.value != self.dataset_key:
            raise ValueError("Publication policy dataset mismatch")
        as_of = max(reference.observed_at for reference in references)
        publish_time = published_at or datetime.now(UTC)
        if publish_time.tzinfo is None or publish_time.utcoffset() is None:
            raise ValueError("published_at must be timezone-aware")
        if as_of > publish_time:
            raise ValueError("capital-flow observation cannot be later than publication time")

        validate_publication_evidence(policy, references, published_at=publish_time)
        publication_hash = _publication_hash(
            references, policy_identity=policy.identity if policy.uses_versioned_evidence else None
        )
        current = self._publications.get_current(self.dataset_key, normalized_key)
        if current is not None and publication_replay_matches(
            policy,
            current,
            references,
            self._publications.list_members(current.publication_id),
            knowledge_cutoff=publish_time,
        ):
            return current

        publication_id = str(
            uuid5(
                NAMESPACE_URL,
                f"agomtradepro:{self.dataset_key}:{normalized_key}:{publication_hash}",
            )
        )
        members = tuple(
            publication_member_from_reference(
                reference,
                member_id=str(uuid5(uuid5(NAMESPACE_URL, publication_id), reference.natural_key)),
                publication_id=publication_id,
                dataset_key=self.dataset_key,
            )
            for reference in references
        )
        requested_count = len(unique_facts)
        publication = CanonicalPublication(
            publication_id=publication_id,
            dataset_key=self.dataset_key,
            publication_key=normalized_key,
            policy_version=policy.identity,
            state=PublicationState.PUBLISHED,
            selected_source=(
                publication_selected_source_summary(references)
                if policy.uses_versioned_evidence
                else provider
            ),
            publication_hash=publication_hash,
            coverage=CoverageSnapshot(
                coverage_id=str(uuid5(NAMESPACE_URL, f"coverage:{publication_id}")),
                publication_id=publication_id,
                requested_count=requested_count,
                eligible_count=len(references),
                selected_count=len(references),
                missing_count=requested_count - len(references),
                conflict_count=0,
                generated_at=publish_time,
            ),
            member_count=len(members),
            conflict_count=0,
            as_of=as_of,
            published_at=publish_time,
            created_by="sync.capital_flow",
            run_id=run_id,
        )
        return self._publisher.execute(policy=policy, publication=publication, members=members)

    @classmethod
    def _deduplicate_references(
        cls,
        references: Sequence[PublicationFactReference],
    ) -> list[PublicationFactReference]:
        by_natural_key: dict[str, PublicationFactReference] = {}
        by_fact_pk: set[str] = set()
        for reference in references:
            if reference.fact_table != cls.fact_table:
                raise ValueError("Capital-flow publication candidate fact table mismatch")
            previous = by_natural_key.get(reference.natural_key)
            if previous is not None and previous.fact_pk != reference.fact_pk:
                raise ValueError("Capital-flow natural key resolves to multiple facts")
            if reference.fact_pk in by_fact_pk:
                continue
            by_natural_key[reference.natural_key] = reference
            by_fact_pk.add(reference.fact_pk)
        return sorted(by_natural_key.values(), key=lambda item: item.natural_key)


class FundNavPublicationCandidateRepositoryProtocol(Protocol):
    """Port for resolving persisted fund NAV rows to canonical ids."""

    def list_publication_candidates(
        self, facts: Sequence[FundNavFact]
    ) -> list[PublicationFactReference]: ...


class PublishFundNavBatchUseCase:
    """Publish one idempotent fund NAV member snapshot after sync."""

    dataset_key = "fund.nav"
    fact_table = "data_center_fund_nav_fact"

    def __init__(
        self,
        *,
        fact_repository: FundNavPublicationCandidateRepositoryProtocol,
        publication_repository: CanonicalPublicationRepositoryPort,
        policy_repository: PublicationPolicyRepositoryProtocol,
    ) -> None:
        self._facts = fact_repository
        self._publications = publication_repository
        self._policies = policy_repository
        self._publisher = PublishCanonicalDatasetUseCase(publication_repository)

    def execute(
        self,
        facts: Sequence[FundNavFact],
        *,
        provider_name: str,
        publication_key: str = "current",
        run_id: str = "",
        published_at: datetime | None = None,
    ) -> CanonicalPublication | None:
        """Resolve and atomically publish exact NAV rows with date as-of."""

        normalized_key = publication_key.strip()
        if not normalized_key:
            raise ValueError("publication_key cannot be empty")
        provider = provider_name.strip()
        if not provider:
            raise ValueError("provider_name cannot be empty")
        unique_facts = unique_fund_nav_facts(facts)
        if not unique_facts:
            return None
        references = self._deduplicate_references(
            self._facts.list_publication_candidates(unique_facts), unique_facts
        )
        if not references:
            return None
        policy = self._policies.get_active(self.dataset_key)
        if policy is None:
            raise ValueError(f"No active publication policy for {self.dataset_key}")
        if policy.dataset.value != self.dataset_key:
            raise ValueError("Publication policy dataset mismatch")
        as_of = max(reference.observed_at for reference in references)
        publish_time = published_at or datetime.now(UTC)
        if publish_time.tzinfo is None or publish_time.utcoffset() is None:
            raise ValueError("published_at must be timezone-aware")
        if as_of > publish_time:
            raise ValueError("fund NAV observation cannot be later than publication time")

        validate_publication_evidence(policy, references, published_at=publish_time)
        publication_hash = _publication_hash(
            references, policy_identity=policy.identity if policy.uses_versioned_evidence else None
        )
        requested_count = len(unique_facts)
        current = self._publications.get_current(self.dataset_key, normalized_key)
        # Full snapshots retain their original ID. For partial snapshots the member
        # digest alone cannot distinguish different missing fund/date/source keys.
        identity = uuid5(
            NAMESPACE_URL,
            f"agomtradepro:{self.dataset_key}:{normalized_key}:{publication_hash}",
        )
        partial = requested_count > len(references)
        if partial:
            keys = sorted(
                (fact.fund_code, fact.nav_date.isoformat(), fact.source) for fact in unique_facts
            )
            identity = uuid5(
                identity, "fund.nav:request:v1:" + json.dumps(keys, separators=(",", ":"))
            )
        publication_id = str(identity)
        if (
            current is not None
            and current.policy_version == policy.identity
            and current.publication_hash == publication_hash
            and (
                current.publication_key != normalized_key
                or current.scope_blocks
                or current.coverage.requested_count != requested_count
                or current.coverage.eligible_count != len(references)
                or current.coverage.missing_count != requested_count - len(references)
                or current.coverage.conflict_count
                or current.conflict_count
            )
        ):
            raise ValueError("fund_nav_replay_coverage_mismatch")
        if current is not None:
            same_partial = current.publication_hash == publication_hash and (
                partial or current.coverage.missing_count > 0
            )
            if same_partial and current.publication_id != publication_id:
                raise ValueError("fund_nav_replay_scope_mismatch")
            if publication_replay_matches(
                policy,
                current,
                references,
                self._publications.list_members(current.publication_id),
                knowledge_cutoff=publish_time,
                scope_blocks=(),
            ):
                return current
            if same_partial:
                raise ValueError("fund_nav_replay_scope_mismatch")

        members = tuple(
            publication_member_from_reference(
                reference,
                member_id=str(uuid5(uuid5(NAMESPACE_URL, publication_id), reference.natural_key)),
                publication_id=publication_id,
                dataset_key=self.dataset_key,
            )
            for reference in references
        )
        publication = CanonicalPublication(
            publication_id=publication_id,
            dataset_key=self.dataset_key,
            publication_key=normalized_key,
            policy_version=policy.identity,
            state=PublicationState.PUBLISHED,
            selected_source=(
                publication_selected_source_summary(references)
                if policy.uses_versioned_evidence
                else provider
            ),
            publication_hash=publication_hash,
            coverage=CoverageSnapshot(
                coverage_id=str(uuid5(NAMESPACE_URL, f"coverage:{publication_id}")),
                publication_id=publication_id,
                requested_count=requested_count,
                eligible_count=len(references),
                selected_count=len(references),
                missing_count=requested_count - len(references),
                conflict_count=0,
                generated_at=publish_time,
            ),
            member_count=len(members),
            conflict_count=0,
            as_of=as_of,
            published_at=publish_time,
            created_by="sync.fund_nav",
            run_id=run_id,
        )
        return self._publisher.execute(policy=policy, publication=publication, members=members)

    @classmethod
    def _deduplicate_references(
        cls,
        references: Sequence[PublicationFactReference],
        facts: Sequence[FundNavFact],
    ) -> list[PublicationFactReference]:
        requested = {f"{f.fund_code}:{f.nav_date.isoformat()}:{f.source}": f for f in facts}
        if len(requested) != len(facts):
            raise ValueError("fund_nav_candidate_ambiguous_key")
        by_natural_key: dict[str, PublicationFactReference] = {}
        by_fact_pk: set[str] = set()
        for reference in references:
            if reference.fact_table != cls.fact_table:
                raise ValueError("Fund NAV publication candidate fact table mismatch")
            fact = requested.get(reference.natural_key)
            if (
                fact is None
                or reference.source != fact.source
                or cn_market_date_from_observation(reference.observed_at) != fact.nav_date
            ):
                raise ValueError("fund_nav_candidate_scope_mismatch")
            if (
                fact.available_at is not None or fact.source_record_id or fact.raw_payload_hash
            ) and (
                reference.available_at != fact.available_at
                or reference.fetched_at != fact.fetched_at
                or reference.source_record_id != fact.source_record_id
                or reference.raw_payload_hash != fact.raw_payload_hash
            ):
                raise ValueError("fund_nav_candidate_evidence_mismatch")
            previous = by_natural_key.get(reference.natural_key)
            if previous == reference:
                continue
            if previous is not None or reference.fact_pk in by_fact_pk:
                raise ValueError("fund_nav_candidate_identity_conflict")
            by_natural_key[reference.natural_key] = reference
            by_fact_pk.add(reference.fact_pk)
        return sorted(by_natural_key.values(), key=lambda item: item.natural_key)


class FinancialPublicationCandidateRepositoryProtocol(Protocol):
    """Port for resolving persisted financial facts to canonical ids."""

    def list_publication_candidates(
        self, facts: Sequence[FinancialFact]
    ) -> list[PublicationFactReference]: ...


class PublishFinancialBatchUseCase:
    """Publish financial facts only when source availability is explicit."""

    dataset_key = "equity.financial.fact"
    fact_table = "data_center_financial_fact"

    def __init__(
        self,
        *,
        fact_repository: FinancialPublicationCandidateRepositoryProtocol,
        publication_repository: CanonicalPublicationRepositoryPort,
        policy_repository: PublicationPolicyRepositoryProtocol,
    ) -> None:
        self._facts = fact_repository
        self._publications = publication_repository
        self._policies = policy_repository
        self._publisher = PublishCanonicalDatasetUseCase(publication_repository)

    def execute(
        self,
        facts: Sequence[FinancialFact],
        *,
        provider_name: str,
        publication_key: str = "current",
        run_id: str = "",
        published_at: datetime | None = None,
    ) -> CanonicalPublication | None:
        """Resolve and atomically publish only facts with available-at evidence."""

        require_generic_publication_lane(self.dataset_key)
        normalized_key = publication_key.strip()
        if not normalized_key:
            raise ValueError("publication_key cannot be empty")
        provider = provider_name.strip()
        if not provider:
            raise ValueError("provider_name cannot be empty")
        unique_facts = _unique_financial_facts(facts)
        if not unique_facts:
            return None
        references = self._deduplicate_references(
            self._facts.list_publication_candidates(unique_facts)
        )
        if not references:
            raise ValueError(
                "No publication candidates with source available_at for equity.financial.fact"
            )
        policy = self._policies.get_active(self.dataset_key)
        if policy is None:
            raise ValueError(f"No active publication policy for {self.dataset_key}")
        if policy.dataset.value != self.dataset_key:
            raise ValueError("Publication policy dataset mismatch")
        as_of = max(reference.observed_at for reference in references)
        publish_time = published_at or datetime.now(UTC)
        if publish_time.tzinfo is None or publish_time.utcoffset() is None:
            raise ValueError("published_at must be timezone-aware")
        if as_of > publish_time:
            raise ValueError("financial availability cannot be later than publication time")

        validate_publication_evidence(policy, references, published_at=publish_time)
        publication_hash = _publication_hash(
            references, policy_identity=policy.identity if policy.uses_versioned_evidence else None
        )
        current = self._publications.get_current(self.dataset_key, normalized_key)
        if current is not None and publication_replay_matches(
            policy,
            current,
            references,
            self._publications.list_members(current.publication_id),
            knowledge_cutoff=publish_time,
        ):
            return current

        publication_id = str(
            uuid5(
                NAMESPACE_URL,
                f"agomtradepro:{self.dataset_key}:{normalized_key}:{publication_hash}",
            )
        )
        members = tuple(
            publication_member_from_reference(
                reference,
                member_id=str(uuid5(uuid5(NAMESPACE_URL, publication_id), reference.natural_key)),
                publication_id=publication_id,
                dataset_key=self.dataset_key,
            )
            for reference in references
        )
        publication = CanonicalPublication(
            publication_id=publication_id,
            dataset_key=self.dataset_key,
            publication_key=normalized_key,
            policy_version=policy.identity,
            state=PublicationState.PUBLISHED,
            selected_source=(
                publication_selected_source_summary(references)
                if policy.uses_versioned_evidence
                else provider
            ),
            publication_hash=publication_hash,
            coverage=CoverageSnapshot(
                coverage_id=str(uuid5(NAMESPACE_URL, f"coverage:{publication_id}")),
                publication_id=publication_id,
                requested_count=len(unique_facts),
                eligible_count=len(references),
                selected_count=len(references),
                missing_count=len(unique_facts) - len(references),
                conflict_count=0,
                generated_at=publish_time,
            ),
            member_count=len(members),
            conflict_count=0,
            as_of=as_of,
            published_at=publish_time,
            created_by="sync.financial_fact",
            run_id=run_id,
        )
        return self._publisher.execute(policy=policy, publication=publication, members=members)

    @classmethod
    def _deduplicate_references(
        cls,
        references: Sequence[PublicationFactReference],
    ) -> list[PublicationFactReference]:
        by_natural_key: dict[str, PublicationFactReference] = {}
        by_fact_pk: set[str] = set()
        for reference in references:
            if reference.fact_table != cls.fact_table:
                raise ValueError("Financial publication candidate fact table mismatch")
            previous = by_natural_key.get(reference.natural_key)
            if previous is not None and previous.fact_pk != reference.fact_pk:
                raise ValueError("Financial natural key resolves to multiple facts")
            if reference.fact_pk in by_fact_pk:
                continue
            by_natural_key[reference.natural_key] = reference
            by_fact_pk.add(reference.fact_pk)
        return sorted(by_natural_key.values(), key=lambda item: item.natural_key)


def _unique_articles(articles: Sequence[NewsFact]) -> list[NewsFact]:
    """Deduplicate provider rows before computing coverage."""

    unique: dict[str, NewsFact] = {}
    for article in articles:
        identity = article.external_id.strip() or _article_content_identity(article)
        unique.setdefault(identity, article)
    return list(unique.values())


def _unique_capital_flow_facts(facts: Sequence[CapitalFlowFact]) -> list[CapitalFlowFact]:
    """Deduplicate provider flow rows by their canonical natural key."""

    unique: dict[tuple[str, object, str], CapitalFlowFact] = {}
    for fact in facts:
        unique.setdefault((fact.asset_code, fact.flow_date, fact.source), fact)
    return list(unique.values())


def _unique_financial_facts(facts: Sequence[FinancialFact]) -> list[FinancialFact]:
    """Deduplicate financial facts by their canonical natural key."""

    unique: dict[tuple[str, object, str, str, str], FinancialFact] = {}
    for fact in facts:
        unique.setdefault(
            (
                fact.asset_code,
                fact.period_end,
                fact.period_type.value,
                fact.metric_code,
                fact.source,
            ),
            fact,
        )
    return list(unique.values())


def _unique_price_bars(bars: Sequence[PriceBar]) -> list[PriceBar]:
    """Deduplicate bars by their canonical natural key before coverage."""

    unique: dict[tuple[str, object, str, str, str], PriceBar] = {}
    for bar in bars:
        unique.setdefault(
            (
                bar.asset_code,
                bar.bar_date,
                bar.freq,
                bar.adjustment.value,
                bar.source,
            ),
            bar,
        )
    return list(unique.values())


def _unique_quote_snapshots(quotes: Sequence[QuoteSnapshot]) -> list[QuoteSnapshot]:
    """Deduplicate quote rows by their append-only natural key."""

    unique: dict[tuple[str, datetime, str], QuoteSnapshot] = {}
    for quote in quotes:
        unique.setdefault((quote.asset_code, quote.snapshot_at, quote.source), quote)
    return list(unique.values())


def _unique_sector_memberships(
    facts: Sequence[SectorMembershipFact],
) -> list[SectorMembershipFact]:
    """Deduplicate membership rows by their canonical natural key."""

    unique: dict[tuple[str, str, object], SectorMembershipFact] = {}
    for fact in facts:
        unique.setdefault((fact.asset_code, fact.sector_code, fact.effective_date), fact)
    return list(unique.values())


def _article_content_identity(article: NewsFact) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "asset_code": article.asset_code,
                "title": article.title,
                "summary": article.summary,
                "url": article.url,
                "published_at": article.published_at.isoformat(),
                "source": article.source,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


__all__ = [
    "CapitalFlowPublicationCandidateRepositoryProtocol",
    "FinancialPublicationCandidateRepositoryProtocol",
    "FundNavPublicationCandidateRepositoryProtocol",
    "NewsPublicationCandidateRepositoryProtocol",
    "PriceBarPublicationCandidateRepositoryProtocol",
    "QuoteSnapshotPublicationCandidateRepositoryProtocol",
    "SectorMembershipPublicationCandidateRepositoryProtocol",
    "ValuationPublicationCandidateRepositoryProtocol",
    "PublishCapitalFlowBatchUseCase",
    "PublishFinancialBatchUseCase",
    "PublishFundNavBatchUseCase",
    "PublishNewsBatchUseCase",
    "PublishPriceBarBatchUseCase",
    "PublishQuoteSnapshotBatchUseCase",
    "PublishSectorMembershipBatchUseCase",
    "PublishValuationBatchUseCase",
]
