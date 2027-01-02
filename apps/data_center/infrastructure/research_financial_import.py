"""Append exactly one pre-captured Q3 cohort to the dedicated research ledger."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic_ns
from typing import Protocol
from uuid import UUID, uuid5

from django.db import connections, transaction

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityCheckpoint,
    NativeFinancialCapacityEvidence,
)
from apps.data_center.application.financial_e1_capture_use_case import FinancialE1RetainedResponse
from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
    FinancialE1EndpointReplay,
    FinancialE1ExecutionAuthorityPort,
    FinancialE1FactWriteCandidate,
)
from apps.data_center.application.financial_market_date_rehearsal import MarketDateRead
from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactVerificationRequest,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    _require,
    _utc,
    _uuid,
)
from apps.data_center.application.research_financial_settlement import (
    FinancialImportMandate,
    FinancialImportSettlement,
    require_native_policy,
    require_unused_q3,
    settle_financial_import,
)
from apps.data_center.domain.control_plane import SyncItemState, SyncRun, SyncRunStatus
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.financial_currency_attribution import BalanceCurrencyAttributionPolicy
from apps.data_center.domain.financial_market_dates import MarketDateFact
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY as DATASET
from core.integration.data_center_audit import (
    AuditEvidenceRef,
    AuditOutcome,
    AuditScopeRef,
    SystemAuditEventOutboxCommit,
    read_data_center_audit_snapshot,
)

from .control_plane_repositories import SyncRunRepository
from .financial_e1_capture_gateway import FinancialE1EgressRunnerPort
from .financial_e1_discovery_composition import (
    DjangoFinancialNativeOperation,
    build_django_financial_native_operation,
)
from .financial_e1_discovery_runtime import (
    FinancialE1PreparedSelection,
    build_financial_e1_preflight_loader,
)
from .financial_e1_governed_execution import preflight_django_financial_e1_actor_simulated_account
from .financial_fact_hydration import market_stored_fact_from_model
from .financial_market_date_reader import DjangoMarketDateEvidenceReader
from .financial_native_batch_inputs import NativeBatchInputs, NativeBatchMember
from .financial_native_batch_progress import NativeSliceForecast
from .financial_native_batch_readback import read_native_slice
from .financial_native_capacity_runtime import _endpoint, require_unoccupied_native_targets
from .financial_native_fact_runtime import FinancialNativeFactRuntime, native_official_expectation
from .financial_publication_capacity_runtime import DjangoFinancialScopeCapacityBindingSource
from .financial_v3_current_uow import require_financial_v3_caller_owned_uow
from .models import FinancialFactModel, SyncBatchModel, SyncRunModel
from .personal_research_nav_postgres_probe import (
    NavAccountFenceCapture,
    NavAccountFenceIdentity,
    NavPostgresObservation,
    _read_fenced_writer,
)
from .personal_research_nav_store import require_restricted_nav_role, verify_nav_storage
from .personal_research_nav_writer import _read_finished_at, _reader_snapshot
from .provider_state_repositories import RawAuditRepository
from .publication_policy_repository import PublicationPolicyRepository
from .research_financial_calendar import research_calendar
from .research_financial_claim import (
    claimed_workflow,
    existing_cursors,
    lock_preparation,
    new_research_run,
    open_preparation,
    raw_count,
    require_physical_pair,
    seal_preparation,
    slice_forecast,
)

Pair = tuple[FinancialE1RetainedResponse, FinancialE1RetainedResponse]
Evidence = tuple[NativeFinancialCapacityEvidence, ...]


class FinancialImportUnconfirmed(NavExecutionError):
    """Keep the reservation occupied until independent reconciliation. Do not resend."""


class FinancialImportAuthority(Protocol):
    """The existing trusted controller owns the independent mandates and receipts."""

    def account_fence(self) -> AbstractContextManager[int]:
        """Hold the authenticated Account generation in the current outer transaction."""
        ...

    def resolve(
        self, operation_id: str, identity: NavAccountFenceIdentity
    ) -> FinancialImportMandate:
        """Reopen the unique approved operation and every confirmed historical predecessor."""
        ...

    def authenticate(self, m: FinancialImportMandate, obs: NavPostgresObservation) -> bool:
        """Reverify independent date-rule approval, quota, account, ACLs, history and disclosures."""
        ...

    def retained(self, m: FinancialImportMandate) -> tuple[Path, tuple[Pair, ...]]:
        """Reopen the pinned index and pairs after verifying custody and post-commit dispatch."""
        ...

    def reserve(self, m: FinancialImportMandate, obs: NavPostgresObservation) -> bool:
        """Durably occupy the exact 140 keys once, including across process loss."""
        ...

    def evidence(
        self,
        m: FinancialImportMandate,
        pairs: Evidence,
        facts: tuple[MarketDateFact, ...],
        at: datetime,
    ) -> MarketDateRead:
        """Use the original filing and source inputs with actual rows at this database cutoff."""
        ...

    def release(
        self,
        m: FinancialImportMandate,
        obs: NavPostgresObservation,
        settlement: FinancialImportSettlement,
    ) -> bool:
        """Recompute and persist this exact approval in a different issuer transaction."""
        ...

    def independent_reader(self) -> AbstractContextManager[None]:
        """Use the restricted independent default alias on this exact database."""
        ...

    def confirm(
        self, m: FinancialImportMandate, settlement: FinancialImportSettlement, at: datetime
    ) -> bool:
        """Check revocation and settle only after independent readback."""
        ...


def _index(m: FinancialImportMandate, path: Path) -> NativeBatchInputs:
    _require(path.is_absolute() and not path.is_symlink() and path.is_file(), "no approved index")
    inputs = NativeBatchInputs.load(path, m.index_sha256, allow_pending_import=True)
    inputs.capacity_scope_sha256()
    _require(
        inputs.scope_import_id is None
        and inputs.candidate_sha == m.capacity.candidate_sha
        and tuple(x.item.asset_code for x in inputs.members) == m.scope.codes
        and inputs.required_metrics == m.scope.metrics,
        "wrong Q3 execution scope",
    )
    for member in inputs.members:
        plan = member.plan.discovery_plan
        _require(
            plan.period_end == m.scope.period_end
            and m.capacity.provider_source == plan.provider_name
            and member.fields.keys() == m.scope.metrics
            and all(x.comparison == "exact" for x in member.fields.values())
            and (plan.provider_id, plan.provider_name)
            == (m.capacity.provider_id, m.capacity.provider_name),
            "issuer, period or units not approved",
        )
    return inputs


def _inputs(m: FinancialImportMandate, path: Path, pairs: tuple[Pair, ...]) -> NativeBatchInputs:
    inputs = _index(m, path)
    _require(type(pairs) is tuple and len(pairs) == 14, "missing Q3 pairs")
    seen: set[UUID] = set()
    audits: set[str] = set()
    for member, pair in zip(inputs.members, pairs, strict=True):
        plan = member.plan.discovery_plan
        _require(type(pair) is tuple and len(pair) == 2, "missing Q3 pair")
        for source, req in zip(pair, (plan.main_request, plan.balance_request), strict=True):
            _require(type(source) is FinancialE1RetainedResponse, "missing Q3 response")
            source.__post_init__()
            a = source.retention.audit
            seen.add(source.retention.reference.capture_id)
            audits.add(a.raw_audit_id)
            _require(
                source.request == req
                and source.provider_id == m.capacity.provider_id
                and a.run_id == a.ingested_run_id == str(m.run_id)
                and RawAuditRepository().get_by_id(a.raw_audit_id) == a,
                "different raw acquisition",
            )
    _require(len(seen) == len(audits) == raw_count(m.run_id) == 28, "repeated endpoint evidence")
    return inputs


def _run(m: FinancialImportMandate) -> SyncRun:
    run = SyncRunRepository().get(str(m.run_id))
    if (
        run is None
        or run.trigger != NATIVE_FINANCIAL_BATCH_TRIGGER
        or run.dataset_key != DATASET
        or (
            run.config_snapshot_hash != m.index_sha256
            or run.contract_version != "financial.native-batch.v1"
            or run.requested != 14
            or run.finished_at is not None
            or run.provider_name != m.capacity.provider_name
            or run.failed
            or run.quarantined
            or run.unchanged
            or run.published
        )
    ):
        raise NavExecutionError("no matching original native run")
    return run


def _policy(m: FinancialImportMandate) -> None:
    current = DjangoFinancialScopeCapacityBindingSource(
        isolation_attestation_sha256=m.capacity.isolation_attestation_sha256
    ).snapshot(environment="isolated", candidate_sha=m.capacity.candidate_sha)
    _require(current == m.capacity, "isolated runtime binding changed")
    policy = PublicationPolicyRepository().get_active(DATASET)
    if policy is None:
        raise NavExecutionError("missing current financial policy")
    require_native_policy(m.capacity, policy, mandate=m)


def _preflight(
    m: FinancialImportMandate,
    inputs: NativeBatchInputs,
    pairs: tuple[Pair, ...],
    *,
    sealed: bool = True,
    expected: tuple[NativeSliceForecast, ...] | None = None,
) -> FinancialCapacityCheckpoint:
    cp = lock_preparation(m, inputs, sealed=sealed, at=_read_finished_at())
    SyncRunModel.objects.select_for_update().get(run_id=m.run_id)
    run = _run(m)
    cursors = existing_cursors(m.run_id)
    _require(
        run == new_research_run(m.run_id, m.index_sha256, m.capacity, cp.started_at)
        and run.status == SyncRunStatus.REQUESTED
        and not any((run.succeeded, run.fetched, run.validated, run.stored))
        and SyncBatchModel.objects.filter(run_id=m.run_id).count() == 14
        and len(cursors) == (14 if sealed else 0)
        and (expected is None or len(expected) == 14),
        "missing original issuer claims or forecasts, or partially consumed run",
    )
    batches = {b.batch_id: b for b in SyncBatchModel.objects.filter(run_id=m.run_id)}
    checkpoints = {r.batch_id: r for r in cursors}
    at = _read_finished_at()
    for ordinal, pair in enumerate(pairs):
        key = uuid5(m.run_id, f"financial-native:{ordinal}")
        claim = batches.get(key)
        forecast = checkpoints.get(key)
        _require(
            claim is not None
            and claim.idempotency_key == f"native-financial-capture:{key}"
            and claim.provider_name == m.capacity.provider_name
            and claim.dataset_key == DATASET
            and claim.state == SyncItemState.RUNNING
            and claim.requested == 10
            and claim.window_start == claim.window_end == m.scope.period_end
            and claim.finished_at is None
            and not any(
                (
                    claim.started_at,
                    claim.fetched,
                    claim.validated,
                    claim.quarantined,
                    claim.succeeded,
                    claim.stored,
                    claim.failed,
                    claim.published,
                    claim.error_code,
                    claim.error_message,
                )
            )
            and all(
                run.started_at <= claim.created_at <= x.retention.audit.fetched_at <= at
                for x in pair
            ),
            "wrong financial claim or acquisition before claim",
        )
        if not sealed:
            continue
        _require(
            forecast is not None
            and forecast.run_id == m.run_id
            and (expected is None or forecast.cursor_value == expected[ordinal].facts_sha256)
            and cp.finished_at is not None
            and forecast.checkpoint_id == uuid5(key, "prewrite-forecast")
            and forecast.cursor_name == "native-financial-prewrite"
            and forecast.state == SyncItemState.SUCCEEDED
            and forecast.processed == 10
            and not forecast.failed
            and not forecast.error_code
            and all(
                run.started_at
                <= x.retention.audit.fetched_at
                <= forecast.recorded_at
                <= cp.finished_at
                <= at
                for x in pair
            ),
            "financial acquisition claim or prewrite cursor changed",
        )
    require_unoccupied_native_targets(inputs.members)
    return cp


def _market_rows(
    op: DjangoFinancialNativeOperation,
    member: NativeBatchMember,
    run_id: UUID,
    written: tuple[FinancialFact, ...],
    main: FinancialE1EndpointReplay,
    balance: FinancialE1EndpointReplay,
) -> tuple[MarketDateFact, ...]:
    """Derive proof only from stored revisions and actual requalified endpoint context."""
    refs = op.repository.list_publication_candidates(
        written,
        verification_request=FinancialV3FactVerificationRequest(
            FinancialNumericVerificationPurpose.CURRENT_PUBLICATION
        ),
    )
    by_pk = {r.fact_pk: r for r in refs}
    entries = {e.qualification.contract.metric_code: e for e in op.selection.entries}
    sources = {r.row.endpoint: r.source_context for r in (main, balance)}
    result = []
    for row in FinancialFactModel.objects.filter(
        ingested_run_id=run_id, asset_code=member.item.asset_code
    ).order_by("metric_code")[:11]:
        stored = market_stored_fact_from_model(row)
        f = stored.fact
        decision = f.decision_evidence
        if (
            decision is None
            or decision.source_time_witness_v3 is None
            or f.numeric_evidence is None
        ):
            raise NavExecutionError("missing native Q3 witness")
        entry = entries[f.metric_code]
        q = entry.qualification
        context: list[tuple[str, str | bool | int | Decimal]] = []
        for rule in q.context_requirements:
            value = sources[q.endpoint][rule.field_name]
            if not isinstance(value, (str, bool, int, Decimal)):
                raise NavExecutionError("unusable source context")
            context.append((rule.field_name, value))
        result.append(
            MarketDateFact(
                by_pk[str(row.pk)],
                decision.source_time_witness_v3,
                stored,
                f.unit,
                member.issuer_sha256,
                f.numeric_evidence,
                entry,
                tuple(context),
                member.fields[f.metric_code].value,
            )
        )
    _require(len(result) == len(by_pk) == len(refs) == 10, "Q3 primary keys differ")
    return tuple(result)


def _selection(member: NativeBatchMember, selection: FinancialE1PreparedSelection) -> None:
    plan = member.plan.discovery_plan
    qs = selection.qualifications
    member.check_qualifications(qs)
    _require(
        sum(q.endpoint == plan.balance_request.endpoint for q in qs) == 3
        and sum(q.endpoint == plan.main_request.endpoint for q in qs) == 7,
        "different Main/Balance selection",
    )


def _preview(
    m: FinancialImportMandate,
    identity: NavAccountFenceIdentity,
    inputs: NativeBatchInputs,
    ordinal: int,
    pair: Pair,
    guard: FinancialE1ExecutionAuthorityPort,
    run: SyncRun,
    capture_runner: FinancialE1EgressRunnerPort | None = None,
    balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
) -> tuple[
    DjangoFinancialNativeOperation,
    tuple[FinancialE1FactWriteCandidate, ...],
    FinancialE1EndpointReplay,
    FinancialE1EndpointReplay,
    NativeSliceForecast,
]:
    member = inputs.members[ordinal]
    main, balance = pair
    guard.assert_current()
    plan = member.plan.discovery_plan
    op = build_django_financial_native_operation(
        plan,
        authority_guard=guard,
        environment="isolated",
        official_source_profile_expectation=native_official_expectation(member.plan),
        qualification_identities=frozenset(plan.qualification_identities),
        research_fence=identity,
        capture_runner=capture_runner,
        balance_currency_policy=balance_currency_policy,
        research_captures=(
            main.retention.reference.capture_id,
            balance.retention.reference.capture_id,
        ),
    )
    _selection(member, op.selection)
    require_physical_pair(m, plan, op.selection, pair, _read_finished_at())
    candidates, raw_main, raw_balance = op.collector.prepare_retained_evidence(plan, main, balance)
    proposed = op.writer.preview_capacity_slice(
        candidates, exchange=plan.exchange, calendar_dataset_key=plan.calendar_dataset_key
    )
    member.check_facts(proposed)
    forecast = slice_forecast(
        run, ordinal, plan, member.item.announcement_date, inputs.required_metrics, proposed
    )
    _require(
        not forecast.missing_metrics(proposed, main_capture_id=main.retention.reference.capture_id),
        "missing forecast fields",
    )
    return op, candidates, raw_main, raw_balance, forecast


def _write(
    m: FinancialImportMandate,
    identity: NavAccountFenceIdentity,
    inputs: NativeBatchInputs,
    pairs: tuple[Pair, ...],
    guard: FinancialE1ExecutionAuthorityPort,
    *,
    capture_runner: FinancialE1EgressRunnerPort | None = None,
    balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
) -> tuple[Evidence, tuple[SystemAuditEventOutboxCommit, ...], tuple[MarketDateFact, ...]]:
    facts: list[MarketDateFact] = []
    result = []
    events = []
    for ordinal, (member, (main, balance)) in enumerate(zip(inputs.members, pairs, strict=True)):
        start = monotonic_ns()
        plan = member.plan.discovery_plan
        run = _run(m)
        op, candidates, raw_main, raw_balance, forecast = _preview(
            m,
            identity,
            inputs,
            ordinal,
            (main, balance),
            guard,
            run,
            capture_runner,
            balance_currency_policy,
        )
        qs = op.selection.qualifications
        _require(
            run.succeeded == ordinal
            and run.stored == run.validated == 10 * ordinal
            and run.fetched == 2 * ordinal,
            "native Q3 prefix differs",
        )
        written = op.writer.write_capacity_slice(
            candidates,
            exchange=plan.exchange,
            calendar_dataset_key=plan.calendar_dataset_key,
            run=run,
            forecast=forecast,
            main_raw_audit=main.retention.audit,
            balance_raw_audit=balance.retention.audit,
        )
        if op.research is None or op.research.committed is None:
            raise NavExecutionError("no Q3 audit")
        events.append(op.research.committed)
        rows = read_native_slice(
            asset_code=plan.asset_code,
            period_end=plan.period_end,
            run_id=m.run_id,
            qualifications=qs,
            forecast_sha256=forecast.facts_sha256,
            repository=op.repository,
        )
        _require(len(written) == len(rows) == 10, "incomplete native Q3 slice")
        facts.extend(_market_rows(op, member, m.run_id, written, raw_main, raw_balance))
        result.append(
            NativeFinancialCapacityEvidence(
                plan.asset_code,
                member.item.announcement_date,
                _endpoint(main),
                _endpoint(balance),
                member.plan.plan_file_sha256,
                forecast.facts_sha256,
                (),
                len(written),
                (monotonic_ns() - start) // 1_000_000,
                ordinal,
            )
        )
    return tuple(result), tuple(events), tuple(facts)


def _audits(
    m: FinancialImportMandate,
    pairs: tuple[Pair, ...],
    events: tuple[SystemAuditEventOutboxCommit, ...],
    at: datetime,
    *,
    independent: bool,
) -> tuple[tuple[str, str, str], ...]:
    scope = AuditScopeRef(m.scope.book.tenant_id, m.scope.book.owner_id)
    stream = "data.fetch:" + DATASET
    run = str(m.run_id)
    _require(len(events) == 14 and len({e.outbox_id for e in events}) == 14, "incomplete Q3 audits")
    result = []
    for i, (event, pair) in enumerate(zip(events, pairs, strict=True)):
        primary, secondary = (s.retention.audit for s in pair)
        refs = tuple(a.exact_reference() for a in (primary, secondary))
        e = event.event
        _require(
            e.scope == scope
            and e.stream_id == stream
            and e.outcome is AuditOutcome.SUCCESS
            and e.correlations.run_id == e.correlations.ingested_run_id == run
            and e.idempotency_key
            == f"data-fetch:{run}:{run}:{DATASET}:{m.capacity.provider_name}:financial:slice:{i}"
            and e.occurred_at == max(primary.fetched_at, secondary.fetched_at)
            and m.valid_from <= e.recorded_at <= at
            and e.detail["row_count"] == 10
            and e.evidence_refs
            == tuple(
                AuditEvidenceRef(
                    "data_center", "raw_audit", r.raw_audit_id, r.version, r.content_hash
                )
                for r in refs
            )
            and (
                not i
                or e.sequence_no == events[i - 1].event.sequence_no + 1
                and e.predecessor_hash == events[i - 1].event.content_hash
            ),
            "wrong financial data-fetch evidence",
        )
        result.append((e.event_id, str(event.outbox_id), e.content_hash))
    if independent:
        visible = read_data_center_audit_snapshot(
            stream_id=stream, scope=scope, using="default", as_of=at
        )
        selected = tuple(
            v
            for v in visible
            if run in (v.event.correlations.run_id, v.event.correlations.ingested_run_id)
        )
        _require(
            len(selected) == 14
            and selected == visible[-14:]
            and all(
                v.event == event.event
                and v.outbox_id == str(event.outbox_id)
                and v.outbox_payload_sha256 == event.event.content_hash
                for v, event in zip(selected, events, strict=True)
            ),
            "unconfirmed audit/outbox stream",
        )
    return tuple(result)


def _roles(m: FinancialImportMandate, *, reader: bool) -> None:
    require_restricted_nav_role()
    with connections["default"].cursor() as c:
        c.execute("""SELECT policy,writer::text,reader::text,issuer::text,publisher::text,
          has_function_privilege('research_financial.lock_import()','EXECUTE'),
          has_function_privilege('research_financial.apply_import(uuid,text)','EXECUTE'),
          has_table_privilege('public.data_center_financial_fact','INSERT'),
          NOT has_function_privilege('research_nav.lock_financial_scope()','EXECUTE'),
          NOT has_function_privilege('research_nav.apply_change(uuid,text)','EXECUTE'),
          NOT has_table_privilege('public.data_center_financial_fact','DELETE,TRUNCATE,TRIGGER'),
          NOT has_table_privilege('research_financial.staged','INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
          AND NOT has_any_column_privilege('research_financial.staged','INSERT,UPDATE')
          AND NOT has_table_privilege('research_financial.approval','INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
          AND NOT has_any_column_privilege('research_financial.approval','INSERT,UPDATE'),
          NOT has_table_privilege('research_financial.binding','INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
          AND NOT has_any_column_privilege('research_financial.binding','INSERT,UPDATE'),
          NOT has_any_column_privilege('public.data_center_financial_fact','INSERT,UPDATE'),
          NOT EXISTS(SELECT FROM pg_class WHERE oid IN ('public.data_center_financial_fact'::regclass,
            'research_financial.staged'::regclass,'research_financial.approval'::regclass,'research_financial.binding'::regclass)
            AND (relkind<>'r' OR relhassubclass OR relrowsecurity OR pg_has_role(relowner,'MEMBER')
            OR has_schema_privilege(relnamespace,'CREATE')))
          FROM research_financial.binding""")
        _require(
            c.fetchall()
            == [
                (
                    m.scope.book.digest,
                    m.binding.writer_role,
                    m.reader_role,
                    m.issuer_role,
                    m.scope.binding.writer_role,
                    not reader,
                    not reader,
                    not reader,
                    True,
                    True,
                    True,
                    True,
                    True,
                    reader,
                    True,
                )
            ],
            "wrong financial roles or ACLs",
        )


def _approval(m: FinancialImportMandate, s: FinancialImportSettlement, at: datetime) -> None:
    with connections["default"].cursor() as c:
        c.execute(
            """SELECT writer::text,issuer::text,backend_pid,xid,payload,digest,manifest,approved_at
            FROM research_financial.approval WHERE operation_id=%s""",
            [UUID(m.operation_id)],
        )
        row = c.fetchone()
    last = s.replay.rows[-1]
    _require(
        row is not None
        and row[:-1]
        == (
            m.binding.writer_role,
            m.issuer_role,
            m.backend_pid,
            m.transaction_id,
            last.payload,
            last.digest,
            s.manifest,
        )
        and m.valid_from <= row[-1] <= at < m.valid_until,
        "unconfirmed Q3 approval",
    )


def _verify(m: FinancialImportMandate, read: MarketDateRead) -> None:
    if type(read) is not MarketDateRead or type(read.reader) is not DjangoMarketDateEvidenceReader:
        raise NavExecutionError("missing original market evidence reader")
    read.reader.verify_research_inputs(read, m.index_sha256)


@contextmanager
def _session(
    operation_id: str, authority: FinancialImportAuthority, capture_fence: NavAccountFenceCapture
) -> Iterator[
    tuple[FinancialImportMandate, NavAccountFenceIdentity, Callable[[], NavPostgresObservation]]
]:
    db = connections["default"]
    _require(
        _uuid(operation_id)
        and db.vendor == "postgresql"
        and db.get_autocommit()
        and not db.in_atomic_block,
        "independent PostgreSQL writer required",
    )
    with transaction.atomic(using="default", durable=True):
        with authority.account_fence() as generation:
            require_financial_v3_caller_owned_uow()
            identity = capture_fence(using="default", connection=db, generation=generation)
            m = authority.resolve(operation_id, identity)
            _require(
                type(m) is FinancialImportMandate
                and m.operation_id == operation_id
                and m.process_id == os.getpid()
                and m.account_generation == generation
                and m.backend_pid == identity.backend_pid
                and m.transaction_id == identity.transaction_xid,
                "wrong financial mandate",
            )
            m.__post_init__()
            last = _utc(m.valid_from)

            def checkpoint() -> NavPostgresObservation:
                nonlocal last
                obs = _read_fenced_writer(
                    db,
                    m.binding,
                    m,
                    capture_fence,
                    checked=last,
                    acquired=last,
                    expires=m.valid_until,
                )
                _require(
                    obs.backend_pid == m.backend_pid
                    and obs.dbapi_token is identity.dbapi_token
                    and authority.authenticate(m, obs) is True,
                    "Q3 authority changed",
                )
                last = obs.observed_at
                return obs

            checkpoint()
            _roles(m, reader=False)
            with db.cursor() as c:
                c.execute("SELECT research_financial.lock_import()")
                _require(c.fetchone() == (m.scope.book.digest,), "wrong Q3 account book")
            verify_nav_storage(m.scope.book, require_unused_q3(m.scope, m.history))
            _policy(m)
            yield m, identity, checkpoint


def _actor(inputs: NativeBatchInputs) -> FinancialE1ExecutionAuthorityPort:
    return preflight_django_financial_e1_actor_simulated_account(
        expected_actor=inputs.operator,
        simulated_account_id=inputs.members[0].plan.simulated_account_id,
    )


def claim_research_financial(
    *,
    operation_id: str,
    authority: FinancialImportAuthority,
    capture_fence: NavAccountFenceCapture,
    index_path: Path,
) -> SyncRun:
    """Commit a new zero-progress run and every pair claim before any acquisition."""
    with _session(operation_id, authority, capture_fence) as (m, _, checkpoint):
        inputs = _index(m, index_path)
        guard = _actor(inputs)
        runtime = FinancialNativeFactRuntime(environment="isolated")
        loader = build_financial_e1_preflight_loader(capture_repository=runtime.captures)
        require_unoccupied_native_targets(inputs.members)
        for member in inputs.members:
            guard.assert_current()
            selection = loader.load(member.plan.discovery_plan, known_at=checkpoint().observed_at)
            _selection(member, selection)
        run = open_preparation(m, inputs, checkpoint().observed_at)
        guard.assert_current()
        checkpoint()
    return run


def forecast_research_financial(
    *,
    operation_id: str,
    authority: FinancialImportAuthority,
    capture_fence: NavAccountFenceCapture,
    capture_runner: FinancialE1EgressRunnerPort | None = None,
    balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
) -> tuple[NativeSliceForecast, ...]:
    """Seal all verified prewrite cursors atomically. Failure leaves the durable claims intact."""
    with _session(operation_id, authority, capture_fence) as (m, identity, checkpoint):
        claimed_workflow(m, sealed=False)
        path, pairs = authority.retained(m)
        inputs = _inputs(m, path, pairs)
        guard = _actor(inputs)
        cp = _preflight(m, inputs, pairs, sealed=False)
        run = _run(m)
        forecasts = []
        for ordinal, pair in enumerate(pairs):
            checkpoint()
            with research_calendar(m.scope.book.digest, m.binding.writer_role):
                forecast = _preview(
                    m,
                    identity,
                    inputs,
                    ordinal,
                    pair,
                    guard,
                    run,
                    capture_runner,
                    balance_currency_policy,
                )[-1]
            forecast.record(selected_count=len(forecast.required_metrics))
            forecasts.append(forecast)
        seal_preparation(
            cp, checkpoint().observed_at, sum(x.observed_attempts for pair in pairs for x in pair)
        )
        _preflight(m, inputs, pairs, expected=tuple(forecasts))
        guard.assert_current()
        checkpoint()
    return tuple(forecasts)


def ingest_research_financial(
    *,
    operation_id: str,
    authority: FinancialImportAuthority,
    capture_fence: NavAccountFenceCapture,
    capture_runner: FinancialE1EgressRunnerPort | None = None,
    balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
) -> FinancialImportSettlement:
    """Import an approved, already retained Q3 selection. No request, activation or retry."""
    db = connections["default"]
    occupied = False
    try:
        with _session(operation_id, authority, capture_fence) as (m, identity, checkpoint):
            claimed_workflow(m, sealed=True)
            path, pairs = authority.retained(m)
            inputs = _inputs(m, path, pairs)
            guard = _actor(inputs)
            _preflight(m, inputs, pairs)
            observed = checkpoint()
            occupied = True
            _require(authority.reserve(m, observed) is True, "cannot reserve Q3")
            checkpoint()
            with research_calendar(m.scope.book.digest, m.binding.writer_role):
                evidence, events, facts = _write(
                    m,
                    identity,
                    inputs,
                    pairs,
                    guard,
                    capture_runner=capture_runner,
                    balance_currency_policy=balance_currency_policy,
                )
            at = checkpoint().observed_at
            read = authority.evidence(m, evidence, facts, at)
            _require(
                read.as_of == at and read.facts == facts,
                "Q3 rows or cutoff not from this transaction",
            )
            _verify(m, read)
            s = settle_financial_import(
                m, read, evidence, _audits(m, pairs, events, at, independent=False)
            )
            guard.assert_current()
            _require(
                authority.release(m, checkpoint(), s) is True, "independent Q3 approval missing"
            )
            checkpoint()
            digest = s.replay.rows[-1].digest
            with db.cursor() as c:
                c.execute(
                    "SELECT research_financial.apply_import(%s,%s)",
                    [UUID(operation_id), digest],
                )
                _require(c.fetchone() == (digest,), "Q3 settlement changed")
            verify_nav_storage(m.scope.book, s.replay)
            _roles(m, reader=False)
            guard.assert_current()
            last = checkpoint().observed_at
            _approval(m, s, last)
        with authority.independent_reader(), _reader_snapshot(m, m.backend_pid, db) as stamp:
            _require(last <= stamp < m.valid_until, "expired Q3 reader")
            _roles(m, reader=True)
            verify_nav_storage(m.scope.book, s.replay)
            _approval(m, s, stamp)
            _verify(m, read)
            _require(
                s
                == settle_financial_import(
                    m, read, evidence, _audits(m, pairs, events, stamp, independent=True)
                ),
                "Q3 committed state differs",
            )
            finished = _read_finished_at()
            _require(stamp <= finished < m.valid_until, "expired Q3 readback")
        _require(authority.confirm(m, s, finished) is True, "Q3 confirmation missing")
        return s
    except Exception as exc:
        if occupied:
            raise FinancialImportUnconfirmed(
                "Hold Q3 reservation. Independently reconcile without replay."
            ) from exc
        raise
