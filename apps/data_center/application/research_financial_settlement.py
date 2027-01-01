"""Verify native Q3 keys and derive the one non-refundable shared-ledger batch."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from apps.data_center.domain.contracts import PublicationPolicy
from apps.data_center.domain.financial_research_dates import ResearchDateContract
from apps.data_center.domain.market_time import cn_market_date_from_observation

from .financial_capacity_models import FinancialCapacityBinding, NativeFinancialCapacityEvidence
from .financial_market_date_rehearsal import MarketDateRead
from .personal_research_financial import (
    ResearchFinancialScope,
    research_date_rule_sha256,
    research_financial_references,
    review_research_dates,
    validate_q3_history,
)
from .personal_research_nav_execution import (
    NavDatabaseBinding,
    _digest,
    _hash,
    _require,
    _text,
    _utc,
    _uuid,
    validate_research_database_binding,
)
from .personal_research_nav_ledger import (
    NavChange,
    NavReplay,
    SharedBatch,
    SharedCharge,
    replay_nav_ledger,
)

History = tuple[NavChange | SharedBatch, ...]


def require_native_policy(
    binding: FinancialCapacityBinding,
    policy: PublicationPolicy,
    *,
    mandate: FinancialImportMandate | None = None,
) -> None:
    """Keep the active v3 requirement unless an isolated scope has explicit daily authority."""
    binding.__post_init__()
    _require(
        type(binding) is FinancialCapacityBinding
        and binding.environment == "isolated"
        and binding.execution_identity_sha256 is not None
        and policy.uses_versioned_evidence
        and policy.content_hash == binding.publication_policy_sha256
        and policy.policy_version == binding.publication_policy_version
        and policy.dataset.value == "equity.financial.fact",
        "Q3 active policy differs",
    )
    if mandate is not None and mandate.date_rule_sha256 is not None:
        mandate.__post_init__()
        _require(
            type(mandate) is FinancialImportMandate and mandate.capacity == binding,
            "wrong reviewed Q3 import",
        )
    else:
        _require(
            "published_at" not in policy.required_evidence,
            "date-only Q3 cannot supply published_at",
        )


def require_unused_q3(scope: ResearchFinancialScope, history: History) -> NavReplay:
    """Preserve all historical prefixes and stop before any second Q3 claim."""
    scope.__post_init__()
    state = replay_nav_ledger(scope.book, history)
    _require(
        type(history) is tuple
        and not any(
            c.category == "q3"
            for event in history
            if type(event) is SharedBatch
            for c in event.charges
        ),
        "Q3 already reserved or charged",
    )
    return state


@dataclass(frozen=True, slots=True)
class FinancialImportMandate:
    """Existing independent writer authorization, never inferred from the submitted data."""

    scope: ResearchFinancialScope
    binding: NavDatabaseBinding
    issuer_role: str
    history: History
    operation_id: str
    receipt_id: str
    audit_id: str
    authorization_hash: str
    account_generation: int
    backend_pid: int
    transaction_id: str
    process_id: int
    valid_from: datetime
    valid_until: datetime
    run_id: UUID
    capacity: FinancialCapacityBinding
    index_sha256: str
    discovery_manifest_sha256: str
    matrix_identity: str
    date_rule_sha256: str | None = None

    @property
    def reader_role(self) -> str:
        """Use the separately authorized financial reader, never the publisher."""
        return self.scope.reader_role

    def __post_init__(self) -> None:
        require_unused_q3(self.scope, self.history)
        validate_research_database_binding(self.binding)
        self.capacity.__post_init__()
        if self.date_rule_sha256 is not None:
            _require(
                self.date_rule_sha256
                == research_date_rule_sha256(
                    self.scope,
                    self.capacity,
                    self.run_id,
                    self.index_sha256,
                    self.discovery_manifest_sha256,
                    self.matrix_identity,
                ),
                "unapproved Q3 date scope",
            )
        roles = (
            self.binding.writer_role,
            self.issuer_role,
            self.reader_role,
            self.scope.binding.writer_role,
        )
        _require(
            self.binding.target == self.scope.binding.target
            and self.binding.pool == self.scope.book.pool
            and len(set(roles)) == 4
            and all(_text(r) for r in roles)
            and _uuid(self.operation_id)
            and type(self.run_id) is UUID
            and self.run_id.int > 0
            and self.capacity.environment == "isolated"
            and self.capacity.execution_identity_sha256 is not None
            and all(
                _digest(k)
                for k in (
                    self.authorization_hash,
                    self.index_sha256,
                    self.discovery_manifest_sha256,
                )
            )
            and all(
                _text(k)
                for k in (self.receipt_id, self.audit_id, self.matrix_identity, self.transaction_id)
            )
            and all(
                type(n) is int and n > 0
                for n in (self.account_generation, self.backend_pid, self.process_id)
            )
            and _utc(self.valid_from) < _utc(self.valid_until),
            "invalid Q3 import binding",
        )


@dataclass(frozen=True, slots=True)
class FinancialDebit:
    """One exact canonical row, immutable raw provenance and approved charge."""

    code: str
    metric: str
    fact_pk: str
    content_hash: str
    raw_audit_id: str
    charge: SharedCharge


def financial_debits(
    scope: ResearchFinancialScope, read: MarketDateRead
) -> tuple[FinancialDebit, ...]:
    """Reconstruct every metered identity from the original split and verified stored rows."""
    research_financial_references(scope, read)
    return _verified_debits(scope, read)


def _verified_debits(
    scope: ResearchFinancialScope, read: MarketDateRead
) -> tuple[FinancialDebit, ...]:
    audits = {
        endpoint.capture_id: endpoint.raw_audit_id
        for p in read.pairs
        for endpoint in (p.evidence.main, p.evidence.balance)
    }
    rows = []
    for item in read.facts:
        f = item.stored.fact
        ref = item.reference
        audit = audits[str(item.witness.financial_row.artifact_reference.capture_id)]
        key = (
            scope.book.digest,
            str(read.run_id),
            f.asset_code,
            f.metric_code,
            ref.fact_pk,
            ref.fact_content_hash,
            audit,
        )
        rows.append(
            FinancialDebit(
                f.asset_code,
                f.metric_code,
                ref.fact_pk,
                ref.fact_content_hash,
                audit,
                SharedCharge("q3", _hash(key), scope.book.q3_period, scope.book.q3_unit),
            )
        )
    _require(
        len({r.fact_pk for r in rows}) == len({r.charge for r in rows}) == 140
        and len({r.raw_audit_id for r in rows}) == 28,
        "duplicate Q3 member or original",
    )
    return tuple(sorted(rows, key=lambda r: (r.code, r.metric)))


@dataclass(frozen=True, slots=True)
class FinancialImportSettlement:
    """Reproducible settlement handed to the independent issuer and committed reader."""

    items: tuple[FinancialDebit, ...]
    evidence: tuple[NativeFinancialCapacityEvidence, ...]
    manifest: str
    batch: SharedBatch
    replay: NavReplay
    date_contract: ResearchDateContract | None = None

    def charge_for(
        self, operation_id: str, *, code: str, metric: str, fact_pk: str, content_hash: str
    ) -> SharedCharge:
        """Look up only the exact key of a previously authenticated settlement."""
        _require(operation_id == self.batch.operation_id, "wrong financial operation")
        matches = [
            it.charge
            for it in self.items
            if (it.code, it.metric, it.fact_pk, it.content_hash)
            == (code, metric, fact_pk, content_hash)
        ]
        _require(len(matches) == 1, "missing or ambiguous committed debit")
        return matches[0]


def settle_financial_import(
    m: FinancialImportMandate,
    read: MarketDateRead,
    evidence: tuple[NativeFinancialCapacityEvidence, ...],
    audit_hashes: tuple[tuple[str, str, str], ...],
) -> FinancialImportSettlement:
    """Bind each endpoint, audit outbox and original journal prefix without issuing permission."""
    m.__post_init__()
    require_native_policy(m.capacity, read.active_policy, mandate=m)
    _require(
        read.run_id == m.run_id
        and read.binding == m.capacity
        and read.matrix.identity == m.matrix_identity
        and read.scope.manifest_sha256 == m.discovery_manifest_sha256
        and tuple(p.evidence for p in read.pairs) == evidence
        and len(evidence) == len(set(audit_hashes)) == len(audit_hashes) == 14
        and all(_text(e) and _uuid(o) and _digest(h) for e, o, h in audit_hashes)
        and all(p.manifest_ordinal == i for i, p in enumerate(evidence))
        and m.valid_from <= read.as_of < m.valid_until,
        "Q3 import evidence changed",
    )
    dates = None
    if m.date_rule_sha256 is not None:
        dates = review_research_dates(m.scope, read, m.index_sha256)
        _require(dates.rule_sha256 == m.date_rule_sha256, "different Q3 date rule")
    else:
        research_financial_references(m.scope, read)
    items = _verified_debits(m.scope, read)
    manifest = json.dumps(
        {
            "operation": m.operation_id,
            "policy": m.scope.book.digest,
            "start": _utc(m.valid_from).isoformat(),
            "until": _utc(m.valid_until).isoformat(),
            "at": _utc(read.as_of).isoformat(),
            "generation": m.account_generation,
            "authorization": m.authorization_hash,
            "tenant": m.scope.book.tenant_id,
            "owner": m.scope.book.owner_id,
            "period": m.scope.book.q3_period,
            "end": m.scope.period_end.isoformat(),
            "unit": m.scope.book.q3_unit,
            "run": str(m.run_id),
            "index": m.index_sha256,
            "matrix": m.matrix_identity,
            "discovery": m.discovery_manifest_sha256,
            "capacity": m.capacity.to_dict(),
            **({"daily_dates": dates.seal()} if dates is not None else {}),
            "sources": [e.to_dict() for e in evidence],
            "audits": audit_hashes,
            "rows": [asdict(i) for i in items],
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    batch = SharedBatch(
        m.operation_id,
        m.receipt_id,
        m.audit_id,
        cn_market_date_from_observation(read.as_of),
        m.authorization_hash,
        sha256(manifest.encode()).hexdigest(),
        tuple(i.charge for i in items),
    )
    return FinancialImportSettlement(
        items,
        evidence,
        manifest,
        batch,
        validate_q3_history(m.scope, batch, (*m.history, batch)),
        dates,
    )
