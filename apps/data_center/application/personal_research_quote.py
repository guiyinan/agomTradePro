"""Bind one complete close quote batch to the existing research pool and shared meter."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal

from apps.data_center.application.personal_quote_capture import (
    FrozenCloseBatch,
    StagedQuoteOriginals,
    _quote,
    _review_batch,
)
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
    SharedCharge,
    replay_nav_ledger,
)
from apps.data_center.domain.provider_response import ProviderResponseCapture
from core.integration.data_center_audit import (
    AuditEvidenceRef,
    AuditOutcome,
    AuditScopeRef,
    SystemAuditEventOutboxCommit,
)


@dataclass(frozen=True, slots=True)
class QuoteMandate:
    """External one-use grant with the complete independent prior history."""

    book: NavLedgerScope
    binding: NavDatabaseBinding
    history: tuple[NavChange | SharedBatch, ...]
    scope: FrozenCloseBatch
    actor: NavActor
    reader_role: str
    operation_id: str
    receipt_id: str
    audit_id: str
    authorization_hash: str
    account_generation: int
    process_id: int
    backend_pid: int
    transaction_id: str
    valid_from: datetime
    valid_until: datetime


@dataclass(frozen=True, slots=True)
class QuoteSettlement:
    """Evidence for independent approval and verification, without publication rights."""

    staged: StagedQuoteOriginals
    events: tuple[SystemAuditEventOutboxCommit, ...]
    manifest: str
    batch: SharedBatch
    replay: NavReplay


def quote_debits(
    mandate: QuoteMandate, captures: tuple[ProviderResponseCapture, ...], now: datetime
) -> tuple[SharedCharge, ...]:
    """Reopen the original requests and derive stable daily keys before any fact insert."""

    m = mandate
    _require(type(m) is QuoteMandate and type(m.history) is tuple, "quote mandate missing")
    validate_research_database_binding(m.binding)
    old = replay_nav_ledger(m.book, m.history)
    _require(
        m.binding.pool == m.book.pool
        and type(m.actor) is NavActor
        and (m.actor.tenant_id, m.actor.owner_id) == (m.book.tenant_id, m.book.owner_id)
        and _text(m.actor.operator_id)
        and _text(m.reader_role)
        and m.reader_role != m.binding.writer_role
        and _uuid(m.operation_id)
        and _text(m.receipt_id)
        and _text(m.audit_id)
        and _digest(m.authorization_hash)
        and type(m.account_generation) is int
        and m.account_generation >= 0
        and type(m.process_id) is int
        and m.process_id > 0
        and type(m.backend_pid) is int
        and m.backend_pid > 0
        and _positive_text(m.transaction_id)
        and _utc(m.valid_from) <= _utc(now) < _utc(m.valid_until),
        "quote authority or transaction differs",
    )
    reviewed = _review_batch(m.scope, captures, now)
    _require(
        m.scope.asset_codes == frozenset(x.fund_code for x in m.book.pool.members)
        and all(
            x.price < 10**14 and x.price == x.price.quantize(Decimal("0.0001")) for x in reviewed
        ),
        "quote pool or storage precision differs",
    )
    _require(
        all(
            m.operation_id != row.operation_id
            and m.receipt_id != row.receipt_id
            and m.audit_id != row.audit_id
            for row in old.rows
        )
        and not any(
            type(entry) is SharedBatch
            and entry.day == m.scope.session
            and any(c.category == "quote" for c in entry.charges)
            for entry in m.history
        ),
        "quote operation or daily budget already used",
    )
    return tuple(
        SharedCharge(
            "quote", _hash(("quote", m.scope.session, member.fund_code, member.identity_hash))
        )
        for member in m.book.pool.members
    )


def quote_settlement(
    mandate: QuoteMandate,
    captures: tuple[ProviderResponseCapture, ...],
    staged: StagedQuoteOriginals,
    events: tuple[SystemAuditEventOutboxCommit, ...],
    now: datetime,
) -> QuoteSettlement:
    """Associate every debit with the exact staged fact, original, audit and source UUID."""

    m = mandate
    charges = quote_debits(m, captures, now)
    observations = _review_batch(m.scope, captures, now)
    _require(
        type(staged) is StagedQuoteOriginals
        and type(staged.identities) is tuple
        and len(staged.identities) == 24
        and len(
            {
                value
                for i in staged.identities
                for value in (i.run_id, i.ingested_run_id, i.batch_id)
            }
        )
        == 72
        and len({r.payload_id for r in staged.payloads}) == 24
        and len({e.event_id for e in events}) == len({e.outbox_id for e in events}) == 24
        and len({a.raw_audit_id for a in staged.audits}) == 24,
        "quote staging identity or original reused",
    )
    rows = []
    for identity, request, observation, charge, fact, ref, audit, pair in zip(
        staged.identities,
        m.scope.receipts,
        observations,
        charges,
        staged.quotes,
        staged.payloads,
        staged.audits,
        events,
        strict=True,
    ):
        identity.__post_init__()
        _require(
            identity.provider_name == m.scope.provider_name
            and identity.dataset_key == m.scope.dataset.value
            and audit.run_id == identity.run_id
            and audit.ingested_run_id == identity.ingested_run_id
            and ref.original_body_retained is True
            and ref.body_sha256 == request.body_sha256
            and ref.run_id == identity.run_id
            and ref.response_completed_at == request.completed_at
            and ref.dataset_key == identity.dataset_key
            and ref.provider_name == identity.provider_name
            and _positive_text(audit.raw_audit_id)
            and _digest(audit.content_hash)
            and fact == _quote(m.scope, identity, request, observation, ref),
            "quote original or persisted fact differs",
        )
        e = pair.event
        _require(
            e.scope == AuditScopeRef(m.actor.tenant_id, m.actor.owner_id)
            and e.event_type == "data.fetch.completed"
            and e.outcome is AuditOutcome.SUCCESS
            and e.provider_key == identity.provider_name
            and e.dataset_key == identity.dataset_key
            and e.capability == "realtime_quote"
            and e.detail.get("row_count") == 1
            and e.correlations.run_id == identity.run_id
            and e.correlations.ingested_run_id == identity.ingested_run_id
            and e.observed_at == observation.observed_at
            and e.occurred_at == request.completed_at
            and e.occurred_at <= e.recorded_at <= now
            and e.evidence_refs
            == (
                AuditEvidenceRef(
                    "data_center",
                    "raw_audit",
                    audit.raw_audit_id,
                    audit.version,
                    audit.content_hash,
                ),
            ),
            "quote event or subject differs",
        )
        rows.append(
            {
                "identity": asdict(identity),
                "event": e.event_id,
                "event_hash": e.content_hash,
                "outbox": str(pair.outbox_id),
                "code": request.asset_code,
                "request": str(request.request_id),
                "observed": _utc(observation.observed_at).isoformat(),
                "price": str(observation.price),
                "fetched": _utc(request.completed_at).isoformat(),
                "source": request.provider,
                "payload": ref.payload_id,
                "payload_hash": ref.payload_hash,
                "body": ref.body_sha256,
                "audit": audit.raw_audit_id,
                "audit_hash": audit.content_hash,
                "audit_version": audit.version,
                "item": charge.item_hash,
            }
        )
    manifest = json.dumps(
        {
            "schema": "research-quotes.v2",
            "rows": rows,
            "binding": m.binding.binding_hash,
            "actor": asdict(m.actor),
            "generation": m.account_generation,
            "process": m.process_id,
            "writer": m.binding.writer_role,
            "pid": m.backend_pid,
            "xid": m.transaction_id,
            "operation": m.operation_id,
            "authorization": m.authorization_hash,
            "policy": m.book.digest,
            "reader": m.reader_role,
            "valid_from": _utc(m.valid_from).isoformat(),
            "valid_until": _utc(m.valid_until).isoformat(),
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    batch = SharedBatch(
        m.operation_id,
        m.receipt_id,
        m.audit_id,
        m.scope.session,
        m.authorization_hash,
        hashlib.sha256(manifest.encode("utf-8")).hexdigest(),
        charges,
    )
    return QuoteSettlement(
        staged, events, manifest, batch, replay_nav_ledger(m.book, (*m.history, batch))
    )
