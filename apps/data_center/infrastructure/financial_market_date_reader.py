"""Check the isolated market plan against a fresh read-only evidence snapshot."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID, uuid5

from django.db import connection, transaction

from apps.data_center.application.financial_capacity_ports import FinancialCapacityBindingSource
from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
)
from apps.data_center.application.financial_market_date_rehearsal import (
    MarketDateBackend,
    MarketDateRead,
    MarketNativePair,
)
from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactVerificationRequest,
)
from apps.data_center.application.formal_exchange_calendar_publication import (
    CurrentPublishedExchangeCalendar,
    ReadCurrentExchangeCalendarPublicationQuery,
)
from apps.data_center.calendar_publication_operations_composition import (
    read_current_exchange_calendar_at,
)
from apps.data_center.domain.control_plane import SyncRunStatus
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.financial_currency_attribution import BalanceCurrencyAttributionPolicy
from apps.data_center.domain.financial_market_dates import MarketDateFact, MarketFiling
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY
from apps.data_center.infrastructure.financial_e1_discovery_runtime import (
    build_financial_e1_preflight_loader,
)
from apps.data_center.infrastructure.financial_fact_hydration import market_stored_fact_from_model
from apps.data_center.infrastructure.financial_fact_repository import FinancialFactRepository
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.financial_native_batch_readback import _read_field
from apps.data_center.infrastructure.financial_native_capacity_publication import (
    _native_audits,
    verify_native_cursor,
)
from apps.data_center.infrastructure.financial_native_fact_runtime import (
    FinancialNativeFactRuntime,
    native_official_expectation,
)
from apps.data_center.infrastructure.models import (
    FinancialFactModel,
    SyncBatchModel,
    SyncCheckpointModel,
    SyncRunModel,
)
from core.exceptions import DataValidationError

_Verification = tuple[FinancialFactRepository, FinancialFact]


class DjangoMarketDateEvidenceReader:
    """Reopen a complete isolated run with the independently attested runtime binding."""

    def __init__(
        self,
        bindings: FinancialCapacityBindingSource,
        *,
        index: Path,
        index_sha256: str,
        discovery_manifest_sha256: str,
        run_id: UUID,
        reviewed_filings: tuple[tuple[MarketFiling, Path], ...],
        balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
    ) -> None:
        """Require the trusted discovery and execution binding source from composition."""
        self._bindings = bindings
        self._index = index
        self._index_sha256 = index_sha256
        self._discovery_manifest_sha256 = discovery_manifest_sha256
        self._run_id = run_id
        self._reviewed_filings = reviewed_filings
        self._balance_currency_policy = balance_currency_policy

    def reopen(self, read: MarketDateRead) -> MarketDateBackend:
        """Bracket the formal calendar and V3 transactions with independent sealed row reads."""
        if (
            connection.vendor != "postgresql"
            or connection.in_atomic_block
            or not connection.get_autocommit()
            or read.binding.environment != "isolated"
        ):
            raise DataValidationError(
                "Market evidence requires an independent isolated PostgreSQL read."
            )
        if (
            read.run_id != self._run_id
            or read.scope.manifest_sha256 != self._discovery_manifest_sha256
        ):
            raise DataValidationError("Market evidence run or reviewed discovery manifest changed.")
        backend, pending = self._snapshot(read)
        self._verify_current_calendars(read)
        # The historical calendar reader owns its only READ COMMITTED transaction.
        # A nested savepoint in our REPEATABLE READ snapshot would reject every real V3 read.
        request = FinancialV3FactVerificationRequest(
            FinancialNumericVerificationPurpose.POINT_IN_TIME_READ, known_at=read.as_of
        )
        for repository, fact in pending:
            if repository.verify_recovery_fact(fact, request) is not True:
                raise DataValidationError("Market evidence historical V3 proof changed.")
        self._verify_current_calendars(read)
        final, _ = self._snapshot(read)
        if final != backend:
            raise DataValidationError("Market evidence connection changed during verification.")
        return final

    @staticmethod
    def _verify_current_calendars(read: MarketDateRead) -> None:
        for calendar in read.calendars:
            seal = calendar.record.seal
            observed = read_current_exchange_calendar_at(
                ReadCurrentExchangeCalendarPublicationQuery(
                    dataset_key=seal.dataset.value, exchange=seal.exchange, as_of=read.as_of
                )
            )
            if type(
                observed
            ) is not CurrentPublishedExchangeCalendar or observed != CurrentPublishedExchangeCalendar(
                calendar.record, calendar.pointer, read.as_of
            ):
                raise DataValidationError("Market evidence current calendar or pointer changed.")

    def _verify_filings(self, read: MarketDateRead) -> None:
        filings = {item.asset_code: item for item in read.filings}
        if (
            len(filings) != len(self._reviewed_filings)
            or {item.asset_code for item, _ in self._reviewed_filings} != filings.keys()
        ):
            raise DataValidationError("Incomplete reviewed issuer listing set.")
        checked: dict[Path, str] = {}
        for item, path in self._reviewed_filings:
            if path not in checked:
                if path.is_symlink() or not path.is_file():
                    raise DataValidationError("Retained issuer listing is unavailable.")
                with path.open("rb") as source:
                    checked[path] = hashlib.file_digest(source, "sha256").hexdigest()
            if item != filings[item.asset_code] or item.listing_sha256 != checked[path]:
                raise DataValidationError(
                    "Market evidence issuer listing or reviewed identity changed."
                )

    def _snapshot(self, read: MarketDateRead) -> tuple[MarketDateBackend, list[_Verification]]:
        inputs = NativeBatchInputs.load(self._index, self._index_sha256, allow_pending_import=True)
        self._verify_filings(read)
        inputs.capacity_scope_sha256()
        if (
            inputs.scope_import_id is not None
            or inputs.candidate_sha != read.binding.candidate_sha
            or tuple(m.item.asset_code for m in inputs.members) != read.active_codes
            or inputs.required_metrics != {f.field_name for f in read.matrix.fields}
        ):
            raise DataValidationError("Market evidence differs from the isolated full-scope index.")
        with transaction.atomic(durable=True):
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cursor.execute(
                    "SELECT pg_backend_pid(), current_database(), oid, current_user, session_user, "
                    "current_setting('transaction_isolation'), current_setting('transaction_read_only'), "
                    "transaction_timestamp() FROM pg_database WHERE datname=current_database()"
                )
                pid, name, oid, role, session, isolation, mode, stamp = cursor.fetchone()
                if isolation != "repeatable read" or mode != "on" or stamp < read.as_of:
                    raise DataValidationError("Invalid market evidence snapshot or cutoff.")
                backend = MarketDateBackend(pid, name, oid, role, session)
            if (
                self._bindings.snapshot(
                    environment="isolated", candidate_sha=read.binding.candidate_sha
                )
                != read.binding
            ):
                raise DataValidationError("Market evidence runtime binding changed.")
            return backend, self._verify_run(read, inputs)

    def verify_research_inputs(
        self, read: MarketDateRead, expected_sha256: str
    ) -> tuple[NativeBatchInputs, list[_Verification]]:
        """Reopen this isolated index and its exact persisted acquisition within a caller snapshot."""
        from .financial_publication_capacity_runtime import (
            DjangoFinancialScopeCapacityBindingSource,
        )

        if (
            type(self._bindings) is not DjangoFinancialScopeCapacityBindingSource
            or not connection.in_atomic_block
            or connection.vendor != "postgresql"
            or read.reader is not self
            or self._index_sha256 != expected_sha256
            or self._run_id != read.run_id
            or self._discovery_manifest_sha256 != read.scope.manifest_sha256
            or read.binding.environment != "isolated"
            or self._bindings.snapshot(
                environment="isolated", candidate_sha=read.binding.candidate_sha
            )
            != read.binding
        ):
            raise DataValidationError("Research financial evidence identity changed.")
        inputs = NativeBatchInputs.load(self._index, expected_sha256, allow_pending_import=True)
        inputs.capacity_scope_sha256()
        self._verify_filings(read)
        if (
            inputs.scope_import_id is not None
            or inputs.candidate_sha != read.binding.candidate_sha
            or tuple(m.item.asset_code for m in inputs.members) != read.active_codes
            or inputs.required_metrics != {f.field_name for f in read.matrix.fields}
        ):
            raise DataValidationError(
                "Research issuer index differs from the approved acquisition."
            )
        return inputs, self._verify_run(
            read, inputs, balance_currency_policy=self._balance_currency_policy
        )

    @staticmethod
    def _verify_run(
        read: MarketDateRead,
        inputs: NativeBatchInputs,
        *,
        balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None,
    ) -> list[_Verification]:
        run = SyncRunModel.objects.filter(run_id=read.run_id).first()
        if (
            run is None
            or run.dataset_key != FINANCIAL_FACT_DATASET_KEY
            or run.trigger != NATIVE_FINANCIAL_BATCH_TRIGGER
            or run.config_snapshot_hash != inputs.sha256
            or run.contract_version != "financial.native-batch.v1"
            or run.provider_name != read.binding.provider_name
            or run.started_at < read.scope.generated_at
            or run.finished_at is None
            or run.finished_at > read.as_of
            or run.status != SyncRunStatus.STORED
            or run.outcome != "success"
            or run.requested != len(read.active_codes)
            or run.succeeded != run.requested
            or run.failed
            or run.quarantined
            or run.unchanged
            or run.published
            or run.fetched != 2 * run.requested
            or run.validated != run.stored
            or run.stored != len(read.facts)
            or FinancialFactModel.objects.filter(ingested_run_id=read.run_id).count() != run.stored
        ):
            raise DataValidationError(
                "Market evidence requires the complete successful stored run."
            )
        forecasts = list(
            SyncCheckpointModel.objects.filter(run_id=read.run_id).values_list(
                "batch_id", "recorded_at"
            )[: run.requested + 1]
        )
        clocks = dict(forecasts)
        batches = {
            b.batch_id: b
            for b in SyncBatchModel.objects.filter(run_id=read.run_id)[: run.requested + 1]
        }
        if (
            len(forecasts) != run.requested
            or len(clocks) != run.requested
            or batches.keys() != clocks.keys()
        ):
            raise DataValidationError("Market evidence requires one batch and forecast per issuer.")
        runtime = FinancialNativeFactRuntime(environment="isolated")
        loader = build_financial_e1_preflight_loader(capture_repository=runtime.captures)
        pending: list[_Verification] = []
        groups: dict[str, list[MarketDateFact]] = {code: [] for code in read.active_codes}
        for fact in read.facts:
            groups[fact.stored.fact.asset_code].append(fact)
        for pair in read.pairs:
            plan = pair.plan.discovery_plan
            item = pair.evidence
            member = inputs.members[item.manifest_ordinal]
            if (
                member.plan != pair.plan
                or member.item.announcement_date != item.announcement_date
                or any(field.comparison != "exact" for field in member.fields.values())
            ):
                raise DataValidationError("Market evidence plan, notice or precision changed.")
            verify_native_cursor(read.run_id, item.manifest_ordinal, item)
            batch_id = uuid5(read.run_id, f"financial-native:{item.manifest_ordinal}")
            batch = batches[batch_id]
            forecast_at = clocks[batch_id]
            if (
                batch.provider_name != run.provider_name
                or batch.dataset_key != run.dataset_key
                or batch.window_start != plan.period_end
                or batch.window_end != plan.period_end
                or batch.finished_at is None
                or not run.started_at <= forecast_at <= batch.finished_at <= run.finished_at
            ):
                raise DataValidationError("Market evidence batch or forecast clock changed.")
            selection = loader.load_source_selection(plan, known_at=read.as_of)
            group = groups[plan.asset_code]
            entries = {e.entry_id: e for e in selection.entries}
            if len(entries) != len(group) or any(
                entries.get(f.entry.entry_id) != f.entry for f in group
            ):
                raise DataValidationError("Market evidence catalog or approval changed.")
            if any(
                f.issuer_sha256 != member.issuer_sha256
                or not run.started_at
                <= f.witness.financial_row.artifact_reference.evidence.response_completed_at
                <= forecast_at
                or not forecast_at <= f.stored.fact.fetched_at <= batch.finished_at
                for f in group
            ):
                raise DataValidationError("Market evidence issuer or run chronology changed.")
            member.check_qualifications(selection.qualifications)
            member.check_facts(tuple(f.stored.fact for f in group))
            repository = runtime.fact_repository(
                plan,
                selection,
                native_official_expectation(pair.plan),
                qualification_identities=frozenset(plan.qualification_identities),
                balance_currency_policy=balance_currency_policy,
            )
            pending.extend(_verify_market_rows(pair, group, read.run_id, repository))
            _native_audits(item, member, read.binding, read.run_id)
        if len(pending) != run.stored:
            raise DataValidationError("Market verification requires every persisted fact.")
        return pending


def _verify_market_rows(
    pair: MarketNativePair,
    group: list[MarketDateFact],
    run_id: UUID,
    repository: FinancialFactRepository,
) -> list[_Verification]:
    plan = pair.plan.discovery_plan
    audits = {
        plan.main_request.endpoint: pair.evidence.main.raw_audit_id,
        plan.balance_request.endpoint: pair.evidence.balance.raw_audit_id,
    }
    stored = {
        row.pk: market_stored_fact_from_model(row)
        for row in FinancialFactModel.objects.filter(
            ingested_run_id=run_id, asset_code=plan.asset_code
        ).order_by("pk")[: len(group) + 1]
    }
    if len(stored) != len(group):
        raise DataValidationError("Market evidence stored metric coverage changed.")
    for item in group:
        row = stored.get(item.stored.fact_pk)
        if row is None or row != item.stored:
            raise DataValidationError("Market evidence persisted row changed.")
        qualification = item.entry.qualification
        checked = _read_field(
            row.fact, qualification, row.fact_pk, plan.asset_code, plan.period_end, run_id
        )
        if checked["raw_audit_id"] != audits.get(qualification.endpoint):
            raise DataValidationError("Market evidence endpoint audit differs from its checkpoint.")
    return [(repository, row.fact) for row in stored.values()]
