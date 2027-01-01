"""Financial release boundaries for the dedicated, already settled research book."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from datetime import date, datetime
from typing import Literal, Protocol
from uuid import UUID

from apps.data_center.application.current_publication_candidate import (
    CurrentPublicationCandidateSnapshot,
    CurrentPublicationDataset,
    CurrentPublicationPreview,
    build_current_publication_candidate_snapshot,
)
from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    NativeFinancialCapacityEvidence,
)
from apps.data_center.application.financial_market_date_rehearsal import MarketDateRead
from apps.data_center.application.personal_research_nav_execution import (
    NavDatabaseBinding,
    NavPoolKind,
    _digest,
    _hash,
    _require,
    _text,
    _uuid,
    validate_research_database_binding,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    NavLedgerScope,
    NavReplay,
    SharedBatch,
    SharedCharge,
    _validate_book,
    replay_nav_ledger,
)
from apps.data_center.application.publication_activation import PublicationActivationRequest
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.enums import FinancialPeriodType
from apps.data_center.domain.financial_batch_dates import REVIEWED_POLICY_SHA256
from apps.data_center.domain.financial_market_dates import MarketDateContract
from apps.data_center.domain.financial_research_dates import (
    Q3_CALENDAR_SECONDS,
    Q3_DATE_POLICY,
    Q3_END,
    ResearchDateContract,
    require_continuous_open,
)
from apps.data_center.domain.financial_scope_discovery import FinancialScopeDiscoveryBinding
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY


@dataclass(frozen=True, slots=True)
class ResearchFinancialScope:
    """An independently bound 24-member book and its one approved Q3 metric set."""

    book: NavLedgerScope
    binding: NavDatabaseBinding
    reader_role: str
    period_end: date
    metrics: frozenset[str]

    def __post_init__(self) -> None:
        _validate_book(self.book)
        validate_research_database_binding(self.binding)
        _require(
            self.binding.pool == self.book.pool
            and _text(self.reader_role)
            and self.reader_role != self.binding.writer_role
            and type(self.period_end) is date
            and (self.period_end.month, self.period_end.day) == (9, 30)
            and self.book.q3_period == f"{self.period_end.year}-Q3"
            and type(self.metrics) is frozenset
            and len(self.metrics) == 10
            and all(_text(m) for m in self.metrics),
            "invalid research financial scope",
        )

    @property
    def codes(self) -> tuple[str, ...]:
        """Use only the frozen equity identities in their approved order."""
        return tuple(m.fund_code for m in self.book.pool.members if m.kind is NavPoolKind.EQUITY)

    @property
    def publication_key(self) -> str:
        """The same book cannot acquire a second key by changing the run or the day."""
        return "research-q3-" + self.book.digest


def validate_q3_history(
    scope: ResearchFinancialScope, batch: SharedBatch, history: tuple[NavChange | SharedBatch, ...]
) -> NavReplay:
    """Recompute every charge and locate the one complete original Q3 transaction."""
    scope.__post_init__()
    state = replay_nav_ledger(scope.book, history)
    _require(
        type(batch) is SharedBatch
        and len(batch.charges) == 140
        and all(c.category == "q3" for c in batch.charges)
        and tuple(
            row
            for row in history
            if isinstance(row, SharedBatch) and any(c.category == "q3" for c in row.charges)
        )
        == (batch,),
        "missing or conflicting Q3 settlement",
    )
    return state


@dataclass(frozen=True, slots=True)
class ResearchFinancialRelease:
    """Original approved activation and metered writer inputs. This is not an approval issuer."""

    scope: ResearchFinancialScope
    request: PublicationActivationRequest
    batch: SharedBatch
    capacity: FinancialCapacityBinding
    matrix_identity: str
    discovery_manifest_sha256: str
    index_sha256: str
    evidence: tuple[NativeFinancialCapacityEvidence, ...]
    date_contract: ResearchDateContract | None = None

    def __post_init__(self) -> None:
        s, request = self.scope, self.request
        _require(
            type(s) is ResearchFinancialScope
            and type(request) is PublicationActivationRequest
            and type(self.capacity) is FinancialCapacityBinding
            and type(self.batch) is SharedBatch,
            "invalid Q3 release inputs",
        )
        s.__post_init__()
        request.__post_init__()
        self.capacity.__post_init__()
        audit = request.audit_observation
        _require(
            request.dataset_key == FINANCIAL_FACT_DATASET_KEY
            and request.publication_key == s.publication_key
            and request.expected_current_publication_id is None
            and request.expected_current_publication_hash is None
            and _uuid(request.candidate_publication_id)
            and _digest(request.candidate_publication_hash)
            and _uuid(audit.run_id)
            and audit.ingested_run_id == audit.run_id
            and audit.scope is not None
            and audit.scope.tenant_id == s.book.tenant_id
            and audit.scope.owner_id == s.book.owner_id
            and self.capacity.environment == "isolated"
            and self.capacity.execution_identity_sha256 is not None
            and _text(self.matrix_identity)
            and _digest(self.discovery_manifest_sha256)
            and _digest(self.index_sha256)
            and type(self.evidence) is tuple
            and len(self.evidence) == 14,
            "research release identity or evidence differs",
        )
        dates = self.date_contract
        if dates is not None:
            _require(
                type(dates) is ResearchDateContract
                and dates.publication_key == s.publication_key
                and str(dates.run_id) == audit.run_id
                and dates.rule_sha256
                == research_date_rule_sha256(
                    s,
                    self.capacity,
                    dates.run_id,
                    self.index_sha256,
                    self.discovery_manifest_sha256,
                    self.matrix_identity,
                ),
                "unbound financial date rule",
            )
            dates.__post_init__()
        for i, item in enumerate(self.evidence):
            _require(type(item) is NativeFinancialCapacityEvidence, "missing Q3 endpoint evidence")
            item.__post_init__()
            _require(
                item.asset_code == s.codes[i]
                and item.manifest_ordinal == i
                and item.stored == 10
                and not item.missing_metrics,
                "incomplete research financial issuer",
            )
        pairs = [p for e in self.evidence for p in (e.main, e.balance)]
        _require(
            len({p.capture_id for p in pairs}) == len({p.raw_audit_id for p in pairs}) == 28
            and audit.raw_audit_id in {p.raw_audit_id for p in pairs}
            and audit.provider_key == self.capacity.provider_name,
            "reused research financial originals",
        )


class ResearchFinancialAuthority(Protocol):
    """Supplied by the independent approval and settlement controller, never by a request."""

    def reopen(
        self,
        activation_id: str,
        *,
        phase: Literal["activate", "read"],
        at: datetime,
        cutoff: datetime,
    ) -> tuple[ResearchFinancialRelease, tuple[NavChange | SharedBatch, ...], int]:
        """Reopen signed scope, ACLs, original metered commit and current history.

        Require the current independent mandate, external confirmation, disclosure and
        amendment clearance. For activation lock the one-use authority in the Account
        transaction. For reads require the committed activation audit and outbox.
        Return the verified publisher PID, never one inferred from a reading connection.
        """
        ...

    def verify_external_write(
        self, book: NavLedgerScope, batch: SharedBatch, item: SharedCharge
    ) -> bool:
        """Authenticate historical approval and same-key transaction as for NAV."""
        ...

    def charge_for(
        self, operation_id: str, *, code: str, metric: str, fact_pk: str, content_hash: str
    ) -> SharedCharge:
        """Reopen the independently confirmed charge for this exact written fact."""
        ...


@dataclass(frozen=True, slots=True)
class ResearchFinancialAccess:
    """Caller-supplied independent expectation plus the trusted archive, not row data."""

    release: ResearchFinancialRelease
    authority: ResearchFinancialAuthority
    evidence: MarketDateRead

    def candidate(self) -> CurrentPublicationCandidateSnapshot:
        """Recompute the authorized target without deriving approval from this read."""
        r, read = self.release, self.evidence
        _require(
            type(r) is ResearchFinancialRelease and type(read) is MarketDateRead,
            "missing original Q3 evidence",
        )
        r.__post_init__()
        _require(
            read.binding == r.capacity
            and read.scope.manifest_sha256 == r.discovery_manifest_sha256
            and read.matrix.identity == r.matrix_identity
            and str(read.run_id) == r.request.audit_observation.run_id
            and tuple(
                sorted((pair.evidence for pair in read.pairs), key=lambda e: e.manifest_ordinal)
            )
            == r.evidence,
            "Q3 evidence or execution identity differs",
        )
        candidate = prepare_research_financial_candidate(
            r.scope, read, date_contract=r.date_contract, index_sha256=r.index_sha256
        )
        _require(
            candidate.publication.publication_id == r.request.candidate_publication_id
            and candidate.publication.publication_hash == r.request.candidate_publication_hash,
            "Q3 candidate is not the independently approved target",
        )
        return candidate


def research_financial_references(
    s: ResearchFinancialScope, read: MarketDateRead
) -> tuple[PublicationFactReference, ...]:
    """Check the frozen issuer matrix without issuing approval or changing date precision."""
    return _verified_selection(s, read)[0]


def _verified_selection(
    s: ResearchFinancialScope, read: MarketDateRead
) -> tuple[tuple[PublicationFactReference, ...], list[dict[str, object]]]:
    s.__post_init__()
    read.binding.__post_init__()
    read.scope.__post_init__()
    _require(
        type(read.binding) is FinancialCapacityBinding
        and read.binding.environment == "isolated"
        and read.binding.execution_identity_sha256 is not None
        and all(
            getattr(read.binding, f.name) == getattr(read.scope.binding, f.name)
            for f in fields(FinancialScopeDiscoveryBinding)
        )
        and read.active_codes == read.scope.asset_codes == s.codes
        and read.scope.generated_at <= read.as_of
        and read.active_policy.uses_versioned_evidence
        and read.active_policy.content_hash == read.binding.publication_policy_sha256
        and read.active_policy.policy_version == read.binding.publication_policy_version
        and read.active_policy.dataset.value
        == read.matrix.dataset_key
        == FINANCIAL_FACT_DATASET_KEY
        and len(read.facts) == 140
        and len(read.filings) == 14
        and {p.evidence.asset_code for p in read.pairs} == set(s.codes),
        "Q3 scope, date precision or execution identity differs",
    )
    _require(
        len(read.matrix.fields) == 10 and {f.field_name for f in read.matrix.fields} == s.metrics,
        "Q3 metrics differ",
    )
    pairs = read.verify_pairs()
    refs, _ = MarketDateContract.verify_inputs(
        scope=read.scope,
        active_codes=s.codes,
        active_policy=read.active_policy,
        matrix=read.matrix,
        run_id=read.run_id,
        as_of=read.as_of,
        filings=read.filings,
        facts=read.facts,
        calendars=read.calendars,
        resolution_calendars=read.resolution_calendars,
    )
    by_code = {p.evidence.asset_code: p for p in read.pairs}
    for filing in read.filings:
        pair = by_code[filing.asset_code]
        balance = pair.plan.discovery_plan.balance_request.endpoint
        group = [f for f in read.facts if f.stored.fact.asset_code == filing.asset_code]
        _require(
            filing.period_type is FinancialPeriodType.QUARTERLY
            and filing.period_end == s.period_end
            and len(group) == 10
            and {f.stored.fact.metric_code for f in group} == s.metrics
            and sum(f.entry.qualification.endpoint == balance for f in group) == 3,
            "Q3 filing or Main/Balance split differs",
        )
    return refs, pairs


def research_date_rule_sha256(
    scope: ResearchFinancialScope,
    capacity: FinancialCapacityBinding,
    run_id: UUID,
    index_sha256: str,
    discovery_manifest_sha256: str,
    matrix_identity: str,
) -> str:
    """Identify the requested rule for separate review before claiming any research keys."""
    scope.__post_init__()
    capacity.__post_init__()
    _require(
        scope.period_end == Q3_END
        and capacity.environment == "isolated"
        and capacity.execution_identity_sha256 is not None
        and capacity.publication_policy_sha256 == REVIEWED_POLICY_SHA256
        and capacity.publication_policy_version == "3"
        and type(run_id) is UUID
        and bool(run_id.int)
        and _digest(index_sha256)
        and _digest(discovery_manifest_sha256)
        and _text(matrix_identity)
        and len(scope.codes) == 14
        and {c[-2:] for c in scope.codes} == {"SH", "SZ"},
        "unsupported daily research baseline",
    )
    return _hash(
        (
            "personal-research-only/strict-next-continuous-0930/no-intraday",
            Q3_DATE_POLICY.identity,
            Q3_CALENDAR_SECONDS,
            scope.publication_key,
            scope.binding.binding_hash,
            scope.reader_role,
            scope.codes,
            scope.period_end,
            sorted(scope.metrics),
            capacity.to_dict(),
            str(run_id),
            index_sha256,
            discovery_manifest_sha256,
            matrix_identity,
        )
    )


def review_research_dates(
    scope: ResearchFinancialScope, read: MarketDateRead, index_sha256: str
) -> ResearchDateContract:
    """Produce comparison material only; authorization and independent reopening remain mandatory."""
    rule = research_date_rule_sha256(
        scope,
        read.binding,
        read.run_id,
        index_sha256,
        read.scope.manifest_sha256,
        read.matrix.identity,
    )
    refs, pairs = _verified_selection(scope, read)
    # Each original resolution is sealed by the V3 witness. verify_inputs above
    # also verifies any renewed live pointer without rewriting that resolution.
    originals = []
    for item in sorted(read.facts, key=lambda f: f.reference.natural_key):
        require_continuous_open(item.witness)
        originals.append(
            (asdict(item.reference), item.numeric_seal(), item.witness.to_dict()["witness_sha256"])
        )
    filings = [
        (
            f.asset_code,
            f.exchange,
            f.notice_date,
            f.announcement_id,
            f.listing_sha256,
            f.document_sha256,
            f.known_at,
            f.szse_listing.to_manifest_payload() if f.szse_listing else None,
        )
        for f in sorted(read.filings, key=lambda f: f.asset_code)
    ]
    proof = _hash((rule, originals, filings, pairs))
    return ResearchDateContract(scope.publication_key, read.run_id, read.as_of, rule, proof, refs)


def prepare_research_financial_candidate(
    scope: ResearchFinancialScope,
    read: MarketDateRead,
    *,
    date_contract: ResearchDateContract | None = None,
    index_sha256: str = "",
) -> CurrentPublicationCandidateSnapshot:
    """Compute the exact review target. This pure preview never changes active policy."""
    policy = read.active_policy
    if date_contract is None:
        refs = research_financial_references(scope, read)
        _require(
            "published_at" not in policy.required_evidence,
            "Q3 native date evidence cannot supply required published_at",
        )
    else:
        actual = review_research_dates(scope, read, index_sha256)
        _require(
            type(date_contract) is ResearchDateContract
            and date_contract.verified_at <= read.as_of
            and replace(actual, verified_at=date_contract.verified_at) == date_contract,
            "reviewed research date evidence differs",
        )
        refs = actual.references
        policy = date_contract.policy_for(policy, scope.publication_key, str(read.run_id), refs)
    times = [ref.observed_at for ref in refs]
    return build_current_publication_candidate_snapshot(
        dataset=CurrentPublicationDataset(
            FINANCIAL_FACT_DATASET_KEY, "data_center_financial_fact", "personal-research-q3"
        ),
        publication_key=scope.publication_key,
        asset_codes=scope.codes,
        references=refs,
        preview=CurrentPublicationPreview(
            FINANCIAL_FACT_DATASET_KEY, 14, 14, len(refs), (), (), min(times), max(times)
        ),
        policy=policy,
        published_at=read.as_of,
        run_id=str(read.run_id),
        scope_exclusions=(),
        suspension_scope_allowed=False,
    )
