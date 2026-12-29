"""Bind 38 table facts to the confirmed quotes, three originals and one research debit."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal

from apps.data_center.application.personal_research_nav_execution import (
    NavActor,
    NavDatabaseBinding,
    _digest,
    _hash,
    _positive_text,
    _require,
    _text,
    _utc,
    _uuid,
    validate_research_database_binding,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    NavLedgerScope,
    NavReplay,
    SharedBatch,
    replay_nav_ledger,
)
from apps.data_center.application.personal_research_quote import QuoteSettlement
from apps.data_center.application.provider_response_payload import ProviderResponsePayloadReference
from apps.data_center.application.research_close_tables import (
    CloseTables,
    DecodedTables,
    decode_close_tables,
)
from apps.data_center.application.sync_identity import SyncExecutionIdentity
from apps.data_center.domain.entities import RawAuditReference
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.provider_response import ProviderResponseCapture
from core.integration.data_center_audit import (
    AuditEvidenceRef,
    AuditOutcome,
    AuditScopeRef,
    SystemAuditEventOutboxCommit,
)


@dataclass(frozen=True, slots=True)
class TableMandate:
    """One authorized closing batch tied to the actual isolated writing transaction."""

    book: NavLedgerScope
    binding: NavDatabaseBinding
    history: tuple[NavChange | SharedBatch, ...]
    scope: CloseTables
    actor: NavActor
    reader_role: str
    issuer_role: str
    operation_id: str
    receipt_id: str
    audit_id: str
    authorization_hash: str
    quote_operation_id: str
    account_generation: int
    process_id: int
    backend_pid: int
    transaction_id: str
    valid_from: datetime
    valid_until: datetime


@dataclass(frozen=True, slots=True)
class StoredRow:
    """Exact row identity and database-retained timestamp from the original insert."""

    code: str
    primary_key: int
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class TableEvidence:
    """One raw response and the complete set of selected rows in that physical batch."""

    identity: SyncExecutionIdentity
    payload: ProviderResponsePayloadReference
    audit: RawAuditReference
    pair: SystemAuditEventOutboxCommit
    members: tuple[StoredRow, ...]


@dataclass(frozen=True, slots=True)
class TableSettlement:
    """Immutable material for independent verification, without publication authority."""

    decoded: DecodedTables
    evidence: tuple[TableEvidence, ...]
    manifest: str
    batch: SharedBatch
    replay: NavReplay


def _digest_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def table_debits(
    m: TableMandate,
    captures: tuple[ProviderResponseCapture, ...],
    quotes: QuoteSettlement,
    now: datetime,
) -> DecodedTables:
    """Require a committed exact quote prefix and check all 38 daily slots before reserving."""
    _require(
        type(m) is TableMandate
        and type(m.history) is tuple
        and type(quotes) is QuoteSettlement
        and type(m.scope) is CloseTables,
        "missing closing mandate",
    )
    validate_research_database_binding(m.binding)
    prior = replay_nav_ledger(m.book, m.history)
    _require(
        m.book.pool == m.binding.pool
        and type(m.actor) is NavActor
        and (m.actor.tenant_id, m.actor.owner_id) == (m.book.tenant_id, m.book.owner_id)
        and _text(m.actor.operator_id)
        and _text(m.reader_role)
        and _text(m.issuer_role)
        and len({m.reader_role, m.issuer_role, m.binding.writer_role}) == 3
        and _uuid(m.operation_id)
        and _uuid(m.quote_operation_id)
        and _digest(m.authorization_hash)
        and _text(m.receipt_id)
        and _text(m.audit_id)
        and type(m.account_generation) is int
        and m.account_generation >= 0
        and type(m.process_id) is int
        and m.process_id > 0
        and type(m.backend_pid) is int
        and m.backend_pid > 0
        and _positive_text(m.transaction_id)
        and _utc(m.valid_from) <= _utc(now) < _utc(m.valid_until),
        "invalid table authority",
    )
    q = quotes.batch
    n = len(quotes.replay.rows)
    _require(
        q.operation_id == m.quote_operation_id
        and q.day == m.scope.session
        and q.audit_hash == _digest_text(quotes.manifest)
        and n > 0
        and m.history[n - 1 : n] == (q,)
        and prior.rows[:n] == quotes.replay.rows
        and len(q.charges) == len(quotes.staged.quotes) == 24
        and all(x.category == "quote" for x in q.charges)
        and not {str(r.request_id) for r in m.scope.receipts}.intersection(
            str(x.extra.get("source_record_id")) for x in quotes.staged.quotes
        ),
        "confirmed quote batch missing, foreign or reused",
    )
    _require(
        all(
            e.operation_id != m.operation_id
            and e.receipt_id != m.receipt_id
            and e.audit_id != m.audit_id
            for e in prior.rows
        )
        and not any(
            type(e) is SharedBatch
            and e.day == m.scope.session
            and any(x.category in ("daily_bar", "valuation") for x in e.charges)
            for e in m.history
        ),
        "table operation or day already charged",
    )
    closes = tuple((x.asset_code, Decimal(str(x.current_price))) for x in quotes.staged.quotes)
    return decode_close_tables(m.book.pool, m.scope, captures, closes, now)


def _origin(m: TableMandate, x: TableEvidence, slot: int, now: datetime) -> dict[str, object]:
    r = m.scope.receipts[slot]
    count = (14, 10, 14)[slot]
    cap = "valuation" if slot == 2 else "historical_price"
    i = x.identity
    i.__post_init__()
    p, a = x.payload, x.audit
    x.pair.__post_init__()
    e = x.pair.event
    e.validate_hashes()
    _require(
        i.provider_name == m.scope.provider_name
        and i.dataset_key == r.dataset
        and p.dataset_key == r.dataset
        and p.provider_name == i.provider_name
        and p.run_id == i.run_id
        and p.original_body_retained is True
        and p.retained_content_encoding == "exact_original_utf8_json"
        and p.response_completed_at == r.completed_at
        and p.body_sha256 == r.body_sha256
        and _positive_text(a.raw_audit_id)
        and _digest(a.content_hash)
        and e.scope == AuditScopeRef(m.actor.tenant_id, m.actor.owner_id)
        and e.outcome is AuditOutcome.SUCCESS
        and e.event_type == "data.fetch.completed"
        and e.capability == cap
        and e.provider_key == i.provider_name
        and e.dataset_key == i.dataset_key
        and e.correlations.run_id == i.run_id
        and e.correlations.ingested_run_id == i.ingested_run_id
        and e.detail.get("row_count") == count
        and type(x.members) is tuple
        and len(x.members) == count
        and e.observed_at == cn_market_session_close_utc(m.scope.session)
        and e.occurred_at == r.completed_at
        and r.audits[0].created_at <= e.recorded_at <= now
        and e.evidence_refs
        == (
            AuditEvidenceRef("data_center", "raw_audit", a.raw_audit_id, a.version, a.content_hash),
        ),
        "table origin, selected count or event differs",
    )
    return {
        "api": r.api_name,
        "request": str(r.request_id),
        "request_digest": r.sent_request_hash,
        "transport_audit": r.egress_audit_id,
        "requested": _utc(r.requested_at).isoformat(),
        "completed": _utc(r.completed_at).isoformat(),
        "audited": _utc(r.audits[0].created_at).isoformat(),
        "capacity": r.page_capacity,
        "body": p.body_sha256,
        "payload": p.payload_id,
        "payload_hash": p.payload_hash,
        "audit": a.raw_audit_id,
        "audit_version": a.version,
        "audit_hash": a.content_hash,
        "identity": asdict(i),
        "event": e.event_id,
        "event_hash": e.content_hash,
        "outbox": str(x.pair.outbox_id),
        "recorded": _utc(e.recorded_at).isoformat(),
        "count": count,
        "capability": cap,
    }


def _row(
    x: StoredRow,
    code: str,
    slot: int,
    source_id: str,
    item: str,
    values: dict[str, Decimal | None],
    origin: TableEvidence,
) -> dict[str, object]:
    _require(
        type(x) is StoredRow
        and x.code == code
        and type(x.primary_key) is int
        and x.primary_key > 0
        and origin.payload.response_completed_at <= x.fetched_at <= origin.pair.event.recorded_at
        and (slot != 2 or x.fetched_at == origin.payload.response_completed_at),
        "table storage identity or time differs",
    )
    return {
        "code": code,
        "slot": slot,
        "source_id": source_id,
        "item": item,
        "pk": x.primary_key,
        "fetched": _utc(x.fetched_at).isoformat(),
        "values": {k: str(v) if v is not None else None for k, v in values.items()},
    }


def settle_tables(
    m: TableMandate,
    captures: tuple[ProviderResponseCapture, ...],
    quotes: QuoteSettlement,
    evidence: tuple[TableEvidence, ...],
    now: datetime,
) -> TableSettlement:
    """Rebuild the signed material from the originals and the physical row identities."""
    rows = table_debits(m, captures, quotes, now)
    _require(
        type(evidence) is tuple
        and len(evidence) == 3
        and all(type(x) is TableEvidence for x in evidence)
        and len(
            {
                key
                for x in evidence
                for key in (x.identity.run_id, x.identity.ingested_run_id, x.identity.batch_id)
                if _uuid(key)
            }
        )
        == 9
        and len({x.payload.payload_id for x in evidence})
        == len({x.audit.raw_audit_id for x in evidence})
        == len({x.pair.event_id for x in evidence})
        == len({x.pair.outbox_id for x in evidence})
        == 3,
        "table identities or original references reused",
    )
    origins = [_origin(m, x, i, now) for i, x in enumerate(evidence)]
    bars = (*evidence[0].members, *evidence[1].members)
    _require(
        len({x.primary_key for x in bars}) == len({x.code for x in bars}) == 24
        and len({x.primary_key for x in evidence[2].members}) == 14,
        "ambiguous persisted tables",
    )
    persisted = []
    for slot, x in enumerate(evidence[:2]):
        subset = [
            (bar, key)
            for bar, key in zip(rows.bars, rows.charges[:24], strict=True)
            if bar.slot == slot
        ]
        for (bar, key), stored in zip(subset, x.members, strict=True):
            values = bar.values
            persisted.append(
                _row(
                    stored,
                    bar.code,
                    slot,
                    bar.source_record_id,
                    key.item_hash,
                    {
                        "open": values.open,
                        "high": values.high,
                        "low": values.low,
                        "close": values.close,
                        "volume": values.volume,
                        "amount": values.amount,
                    },
                    x,
                )
            )
    persisted.sort(key=lambda row: str(row["code"]))
    for val, key, stored in zip(
        rows.valuations, rows.charges[24:], evidence[2].members, strict=True
    ):
        persisted.append(
            _row(
                stored,
                val.code,
                2,
                val.source_record_id,
                key.item_hash,
                {
                    "pe_ttm": val.pe_ttm,
                    "pb": val.pb,
                    "ps_ttm": val.ps_ttm,
                    "dv_ratio": val.dv_ratio,
                    "market_cap": val.market_cap,
                    "float_market_cap": val.float_market_cap,
                },
                evidence[2],
            )
        )
    manifest = json.dumps(
        {
            "schema": "research-tables.v1",
            "binding": m.binding.binding_hash,
            "policy": m.book.digest,
            "authorization": m.authorization_hash,
            "actor": asdict(m.actor),
            "generation": m.account_generation,
            "operation": m.operation_id,
            "process": m.process_id,
            "pid": m.backend_pid,
            "xid": m.transaction_id,
            "writer": m.binding.writer_role,
            "reader": m.reader_role,
            "issuer": m.issuer_role,
            "valid_from": _utc(m.valid_from).isoformat(),
            "valid_until": _utc(m.valid_until).isoformat(),
            "quote_operation": m.quote_operation_id,
            "quote_digest": quotes.replay.rows[-1].digest,
            "quote_manifest": quotes.batch.audit_hash,
            "provider_id": m.scope.provider_id,
            "endpoint_hash": _hash(m.scope.endpoint),
            "observed": cn_market_session_close_utc(m.scope.session).isoformat(),
            "price": asdict(m.scope.price),
            "valuation": asdict(m.scope.valuation),
            "scale": m.scope.market_cap_multiplier,
            "originals": origins,
            "rows": persisted,
        },
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )
    batch = SharedBatch(
        m.operation_id,
        m.receipt_id,
        m.audit_id,
        m.scope.session,
        m.authorization_hash,
        _digest_text(manifest),
        rows.charges,
    )
    return TableSettlement(
        rows, evidence, manifest, batch, replay_nav_ledger(m.book, (*m.history, batch))
    )
