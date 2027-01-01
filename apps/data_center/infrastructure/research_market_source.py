"""Reopen the two confirmed originals inside a dedicated research publication unit of work."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from django.db import connections

from apps.data_center.application.personal_research_nav_execution import _require, _uuid
from apps.data_center.application.personal_research_nav_ledger import replay_nav_ledger
from apps.data_center.application.personal_research_quote import quote_settlement
from apps.data_center.application.publication_activation import PublicationActivationAuthorityLease
from apps.data_center.application.publication_utils import member_reference
from apps.data_center.application.research_table_settlement import settle_tables
from apps.data_center.domain.control_plane import PublicationMember
from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.domain.raw_audit_manifest import (
    CURRENT_MARKET_PUBLICATION_DATASETS,
    CandidateRawAuditManifest,
)

from .candidate_raw_audit_metadata_resolver import DjangoCandidateRawAuditMetadataResolver
from .catalog_runtime_repositories import DatasetContractRepository
from .personal_research_nav_store import verify_nav_storage
from .personal_research_quote_writer import (
    QuoteHistoryReader,
)
from .personal_research_quote_writer import _verify_approval as _quote_approval
from .personal_research_quote_writer import _verify_audit as _quote_audit
from .personal_research_quote_writer import _verify_rows as _quote_rows
from .publication_policy_repository import PublicationPolicyRepository
from .research_market_read import (
    ConfirmedResearchMarket,
    ResearchFact,
    _market_rows,
    read_confirmed_research_market,
)
from .research_table_facts import verify_table_rows
from .research_table_writer import TableHistoryReader, _verify_approval, _verify_audit


def research_facts(market: ConfirmedResearchMarket, dataset: str) -> tuple[ResearchFact, ...]:
    """Return one complete applicable set, never an arbitrary subset or a latest row."""
    if dataset == "equity.price.bar":
        return tuple(r.bar for r in market.rows)
    if dataset == "equity.quote.snapshot":
        return tuple(r.quote for r in market.rows)
    _require(dataset == "equity.valuation.fact", "unknown research dataset")
    return tuple(r.valuation for r in market.rows if r.valuation is not None)


def check_research_members(
    market: ConfirmedResearchMarket,
    members: Sequence[PublicationMember],
    datasets: frozenset[str],
) -> dict[tuple[str, str], str]:
    """Match every persisted member to its exact original, including full-source scope."""
    expected = {
        (dataset, fact.reference.natural_key): fact.reference
        for dataset in datasets
        for fact in research_facts(market, dataset)
    }
    actual = {
        (member.dataset_key, member.natural_key): member_reference(member) for member in members
    }
    _require(
        len(actual)
        == len(members)
        == sum(14 if k == "equity.valuation.fact" else 24 for k in datasets)
        and actual == expected,
        "research members differ from confirmed originals",
    )
    return {(r.fact_table, r.fact_pk): r.fact_content_hash for r in expected.values()}


class ResearchMarketSource:
    """An exact operation, independently reopened before use and reverified under DB locks."""

    def __init__(
        self, operation_id: str, archive: TableHistoryReader, quote_archive: QuoteHistoryReader
    ) -> None:
        db = connections["default"]
        _require(
            _uuid(operation_id)
            and db.vendor == "postgresql"
            and not db.in_atomic_block
            and db.get_autocommit(),
            "research publication requires a fresh PostgreSQL connection",
        )
        self._transaction: object | None = None
        self._archive = archive
        self._quote_archive = quote_archive
        self._tables = archive.reopen(operation_id)
        self._quotes = quote_archive.reopen(self._tables[0].quote_operation_id)
        self.market = read_confirmed_research_market(
            operation_id=operation_id, archive=archive, quote_archive=quote_archive
        )
        self.key = "research-" + operation_id
        self.check_archives()

    def check_archives(self) -> None:
        """Reject custody changes, revocations and prefix changes through completion."""
        _require(
            self._archive.reopen(self.market.table_operation_id) == self._tables
            and self._quote_archive.reopen(self.market.quote_operation_id) == self._quotes,
            "research publication custody changed",
        )

    def verify(self, lease: PublicationActivationAuthorityLease | None = None) -> datetime:
        """Rebuild the pair under the caller's transaction, never switching to a reader."""
        self._transaction = None
        self.check_archives()
        m, captures, s, history = self._tables
        q, qcaptures, quotes, qhistory = self._quotes
        db = connections["default"]
        target = m.binding.target
        _require(
            db.vendor == "postgresql" and db.in_atomic_block,
            "research publication transaction missing",
        )
        with db.cursor() as cursor:
            cursor.execute("SET LOCAL search_path = pg_catalog, public, pg_temp")
            cursor.execute("""
                SELECT system_identifier::text,d.oid::bigint,d.datname,current_user,
                    session_user=current_user AND NOT (rolsuper OR rolbypassrls OR rolcreaterole
                    OR rolcreatedb OR rolreplication)
                    AND NOT EXISTS(SELECT FROM pg_auth_members WHERE member=current_user::regrole)
                    AND NOT has_table_privilege('research_tables.approval','INSERT')
                    AND NOT has_table_privilege('research_quote.approval','INSERT')
                    AND NOT has_table_privilege('research_nav.approval','INSERT')
                    AND NOT has_function_privilege('research_nav.apply_change(uuid,text)','EXECUTE')
                    AND NOT has_function_privilege('research_quote.apply_quotes(uuid,text)','EXECUTE')
                    AND NOT has_function_privilege('research_tables.apply_tables(uuid,text)','EXECUTE'),
                    clock_timestamp()
                FROM pg_control_system() CROSS JOIN pg_database d CROSS JOIN pg_roles r
                WHERE d.datname=current_database() AND r.rolname=current_user""")
            row = cursor.fetchone()
        _require(
            row is not None
            and row[:3] == (target.system_identifier, target.database_oid, target.database_name)
            and row[3]
            not in {
                m.binding.writer_role,
                m.issuer_role,
                m.reader_role,
                q.binding.writer_role,
                q.reader_role,
            }
            and row[4] is True,
            "research publication target or dedicated role mismatch",
        )
        at: datetime = row[5]
        _require(
            self.key == "research-" + m.operation_id
            and self.market.day == cn_market_date_from_observation(at)
            and m.operation_id == s.batch.operation_id == self.market.table_operation_id
            and m.quote_operation_id
            == q.operation_id
            == quotes.batch.operation_id
            == self.market.quote_operation_id
            and q.book == m.book
            and q.binding.target == target
            and q.scope.session == m.scope.session
            and history == qhistory
            and history[: len(m.history) + 1] == (*m.history, s.batch)
            and history[: len(q.history) + 1] == (*q.history, quotes.batch),
            "research publication date or history differs",
        )
        if lease is not None:
            _require(
                (lease.tenant_id, lease.owner_id) == (m.book.tenant_id, m.book.owner_id)
                and lease.checked_at <= at < lease.valid_until,
                "research publication authority differs",
            )
        current = replay_nav_ledger(m.book, history)
        verify_nav_storage(m.book, current)
        qa = _quote_approval(q, quotes)
        ta = _verify_approval(m, s)
        _require(
            qa <= ta <= at
            and quote_settlement(q, qcaptures, quotes.staged, quotes.events, qa) == quotes
            and settle_tables(m, captures, quotes, s.evidence, ta) == s,
            "research approvals or archived captures differ",
        )
        _quote_rows(q, quotes)
        _quote_audit(q, quotes, at, latest=False, lock=True)
        verify_table_rows(m, s, captures)
        _verify_audit(m, s, at, latest=False, lock=True)
        _require(
            _market_rows(m, s, quotes, current.rows[-1].digest, at) == self.market,
            "research database differs from confirmed read",
        )
        for key in (q.scope.dataset, m.scope.price, m.scope.valuation):
            policy = PublicationPolicyRepository().get_active(key.value)
            contract = DatasetContractRepository().get_active_for_execution(key.value)
            _require(
                policy is not None
                and policy.uses_versioned_evidence
                and contract is not None
                and contract.key == policy.dataset == key,
                "research contract or policy differs",
            )
        blocks = getattr(db, "atomic_blocks", None)
        if not isinstance(blocks, list) or len(blocks) != 1:
            raise ValueError("research evidence requires the outer transaction")
        self._transaction = blocks[0]
        return at

    def verify_manifest(self, manifest: CandidateRawAuditManifest) -> None:
        """An ingestion UUID cannot substitute for the originally audited response."""
        bindings = {
            "equity.quote.snapshot": self.market.quote_audits,
            "equity.price.bar": self.market.price_audits,
            "equity.valuation.fact": self.market.valuation_audits,
        }
        _require(
            manifest.publication_key == self.key
            and manifest.dataset_key in bindings
            and manifest.raw_audits
            == DjangoCandidateRawAuditMetadataResolver().resolve(
                bindings[manifest.dataset_key], dataset_key=manifest.dataset_key
            ),
            "research publication substituted an original audit",
        )

    def verify_members(
        self,
        members: Sequence[PublicationMember],
        hashes: dict[tuple[str, str], str],
        runs: dict[tuple[str, str], str | None],
        *,
        dataset: str | None = None,
    ) -> None:
        """Supply only the daily scope re-proven by both complete archived table responses."""
        db = connections["default"]
        blocks = getattr(db, "atomic_blocks", None)
        _require(
            db.in_atomic_block
            and isinstance(blocks, list)
            and len(blocks) > 0
            and self._transaction is blocks[0],
            "research proof belongs to another transaction",
        )
        datasets = CURRENT_MARKET_PUBLICATION_DATASETS if dataset is None else frozenset((dataset,))
        exact = check_research_members(self.market, members, datasets)
        for key in datasets:
            for fact in research_facts(self.market, key):
                pair = (fact.reference.fact_table, fact.reference.fact_pk)
                _require(runs.get(pair) == fact.audit.ingested_run_id, "research ingestion changed")
                if key == "equity.price.bar":
                    hashes[pair] = exact[pair]
