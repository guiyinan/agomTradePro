"""Read confirmed research facts by operation, without publishing a market or NAV."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Literal

from apps.data_center.application.current_publication_staging import (
    CurrentPublicationStageRawAuditBinding,
)
from apps.data_center.application.personal_research_nav_execution import _require
from apps.data_center.application.personal_research_nav_ledger import replay_nav_ledger
from apps.data_center.application.personal_research_quote import QuoteSettlement
from apps.data_center.application.research_table_settlement import TableMandate, TableSettlement
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import RawAuditReference
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.infrastructure.candidate_raw_audit_metadata_resolver import (
    DjangoCandidateRawAuditMetadataResolver,
)
from apps.data_center.infrastructure.fact_and_operational_models import ValuationFactModel
from apps.data_center.infrastructure.models import PriceBarModel
from apps.data_center.infrastructure.personal_research_quote_writer import (
    QuoteHistoryReader,
)
from apps.data_center.infrastructure.personal_research_quote_writer import (
    _verify_audit as _verify_quote_audit,
)
from apps.data_center.infrastructure.personal_research_quote_writer import (
    _verify_rows as _verify_quote_rows,
)
from apps.data_center.infrastructure.publication_fact_evidence import (
    publication_fact_reference_for_dataset,
)
from apps.data_center.infrastructure.quote_snapshot_models import QuoteSnapshotModel
from apps.data_center.infrastructure.research_table_writer import (
    TableHistoryReader,
    _confirmed_table_snapshot,
)


@dataclass(frozen=True, slots=True)
class ResearchFact:
    """An exact stored fact and the raw audit that substantiates its response body."""

    reference: PublicationFactReference
    audit: RawAuditReference


@dataclass(frozen=True, slots=True)
class ResearchMember:
    """Confirmed session evidence for one frozen member. Only stocks have valuations."""

    asset_code: str
    quote: ResearchFact
    bar: ResearchFact
    valuation: ResearchFact | None


@dataclass(frozen=True, slots=True)
class ConfirmedResearchMarket:
    """References only. This is not a publication, a freshness grant or an accepted day."""

    day: date
    quote_operation_id: str
    table_operation_id: str
    journal_head: str
    rows: tuple[ResearchMember, ...]
    quote_audits: tuple[CurrentPublicationStageRawAuditBinding, ...]
    price_audits: tuple[CurrentPublicationStageRawAuditBinding, ...]
    valuation_audits: tuple[CurrentPublicationStageRawAuditBinding, ...]

    @property
    def must_not_use_for_decision(self) -> Literal[True]:
        """Keep research receipts out of decision and trading paths."""
        return True


def _quote_members(q: QuoteSettlement, at: datetime) -> dict[str, ResearchFact]:
    staged = q.staged
    rows = list(
        QuoteSnapshotModel.objects.using("default")
        .filter(ingested_run_id__in=[i.ingested_run_id for i in staged.identities])
        .order_by("asset_code", "pk")[:25]
    )
    selected: dict[str, ResearchFact] = {}
    for row, fact, payload, audit in zip(
        rows, staged.quotes, staged.payloads, staged.audits, strict=True
    ):
        ref = publication_fact_reference_for_dataset(row, dataset_key="equity.quote.snapshot")
        _require(
            row.asset_code not in selected
            and row.asset_code == fact.asset_code
            and ref.observed_at == fact.snapshot_at
            and ref.fetched_at == payload.response_completed_at <= at
            and ref.raw_payload_hash == payload.body_sha256
            and ref.source_record_id == fact.extra.get("source_record_id")
            and ref.raw_payload_scope == "record_response_body",
            "quote reference differs from its approved original",
        )
        selected[row.asset_code] = ResearchFact(ref, audit)
    return selected


def _table_members(
    s: TableSettlement, day: date, at: datetime
) -> tuple[dict[str, ResearchFact], dict[str, ResearchFact]]:
    bars: dict[str, ResearchFact] = {}
    valuations: dict[str, ResearchFact] = {}
    close = cn_market_session_close_utc(day)
    for slot, group in enumerate(s.evidence):
        run = group.identity.ingested_run_id
        if slot == 2:
            selected = valuations
            dataset = "equity.valuation.fact"
            expected = {v.code: v.source_record_id for v in s.decoded.valuations}
            rows: list[PriceBarModel | ValuationFactModel] = list(
                ValuationFactModel.objects.using("default")
                .filter(ingested_run_id=run)
                .order_by("asset_code", "pk")[:15]
            )
        else:
            selected = bars
            dataset = "equity.price.bar"
            expected = {v.code: v.source_record_id for v in s.decoded.bars if v.slot == slot}
            rows = list(
                PriceBarModel.objects.using("default")
                .filter(ingested_run_id=run)
                .order_by("asset_code", "pk")[:15]
            )
        for row, receipt in zip(rows, group.members, strict=True):
            ref = publication_fact_reference_for_dataset(row, dataset_key=dataset)
            _require(
                row.asset_code == receipt.code
                and receipt.code not in selected
                and ref.fact_pk == str(receipt.primary_key)
                and ref.source_record_id == expected.get(receipt.code)
                and ref.raw_payload_hash == group.payload.body_sha256
                and ref.observed_at == close
                and ref.fetched_at == receipt.fetched_at <= at
                and ref.quality_status == "accepted"
                and ref.revision_number == 1,
                "table reference differs from its approved original",
            )
            if slot != 2:
                # The price model has no scope field. The enclosing snapshot has matched
                # every column and the exact daily or fund_daily body to this member.
                _require(ref.raw_payload_scope == "", "unexpected price scope")
                ref = replace(ref, raw_payload_scope="batch_response_body")
            _require(ref.raw_payload_scope == "batch_response_body", "unverified table body")
            selected[receipt.code] = ResearchFact(ref, group.audit)
    return bars, valuations


def _bindings(
    dataset: str, selected: dict[str, ResearchFact], expected: int
) -> tuple[CurrentPublicationStageRawAuditBinding, ...]:
    # One original may cover many daily facts. Distinct originals must never collapse
    # to a single ingestion/source pair at publication.
    unique = {
        CurrentPublicationStageRawAuditBinding(f.audit, f.reference.source)
        for f in selected.values()
    }
    bindings = tuple(sorted(unique, key=lambda x: int(x.reference.raw_audit_id)))
    resolved = DjangoCandidateRawAuditMetadataResolver().resolve(bindings, dataset_key=dataset)
    _require(
        len(resolved) == len(bindings) == expected
        and len(
            {
                (r.ingested_run_id, b.expected_source_type)
                for r, b in zip(resolved, bindings, strict=True)
            }
        )
        == expected,
        "research audits do not uniquely identify the originals",
    )
    return bindings


def read_confirmed_research_market(
    *, operation_id: str, archive: TableHistoryReader, quote_archive: QuoteHistoryReader
) -> ConfirmedResearchMarket:
    """Reopen one confirmed pair of operations and return all 62 links or none."""
    with _open_confirmed_market(
        operation_id=operation_id, archive=archive, quote_archive=quote_archive
    ) as (market, _, _):
        return market


@contextmanager
def _open_confirmed_market(
    *, operation_id: str, archive: TableHistoryReader, quote_archive: QuoteHistoryReader
) -> Iterator[tuple[ConfirmedResearchMarket, TableMandate, datetime]]:
    with _confirmed_table_snapshot(
        operation_id=operation_id, archive=archive, quote_archive=quote_archive
    ) as (m, tables, quotes, head, at):
        sealed = quote_archive.reopen(m.quote_operation_id)
        qm, _, qs, history = sealed
        _require(
            qm.operation_id == m.quote_operation_id
            and qm.book == m.book
            and qm.binding.target == m.binding.target
            and qm.scope.session == m.scope.session
            and qs == quotes
            and type(history) is tuple
            and history[: len(m.history) + 1] == (*m.history, tables.batch)
            and replay_nav_ledger(m.book, history).rows[-1].digest == head,
            "quote and table archives do not describe the same research history",
        )
        _verify_quote_rows(qm, quotes)
        _verify_quote_audit(qm, quotes, at, latest=False)
        yield _market_rows(m, tables, quotes, head, at), m, at
    _require(quote_archive.reopen(m.quote_operation_id) == sealed, "quote archive changed")


def _market_rows(
    m: TableMandate, tables: TableSettlement, quotes: QuoteSettlement, head: str, at: datetime
) -> ConfirmedResearchMarket:
    snapshots = _quote_members(quotes, at)
    bars, valuations = _table_members(tables, m.scope.session, at)
    codes = tuple(row.code for row in tables.decoded.bars)
    _require(
        len(codes) == len(bars) == 24
        and bars.keys() == snapshots.keys() == set(codes)
        and len(valuations) == 14
        and valuations.keys() == {x.code for x in tables.decoded.bars if x.slot == 0},
        "incomplete research selection",
    )
    rows = tuple(ResearchMember(c, snapshots[c], bars[c], valuations.get(c)) for c in codes)
    return ConfirmedResearchMarket(
        m.scope.session,
        m.quote_operation_id,
        m.operation_id,
        head,
        rows,
        _bindings("equity.quote.snapshot", snapshots, 24),
        _bindings("equity.price.bar", bars, 2),
        _bindings("equity.valuation.fact", valuations, 1),
    )
