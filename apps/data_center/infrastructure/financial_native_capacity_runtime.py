"""Execute a pinned native Main/Balance slice under its existing formal capacity claim."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from time import monotonic_ns
from uuid import UUID

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    FinancialCapacityCheckpoint,
    FinancialCapacitySliceAttempt,
    FinancialCapacityWorkflowError,
    FinancialPublicationSlice,
    NativeFinancialCapacityEvidence,
    NativeFinancialEndpointEvidence,
)
from apps.data_center.application.financial_capacity_ports import (
    FinancialScopeCapacityImportAuthoritySource,
)
from apps.data_center.application.financial_e1_capture_use_case import FinancialE1RetainedResponse
from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
    FinancialE1DiscoveryRunResult,
    FinancialE1ExecutionAuthorityPort,
    FinancialNativeCapturePair,
)
from apps.data_center.application.financial_slice_sync import FinancialSliceSyncResult
from apps.data_center.domain.control_plane import SyncRun, SyncRunStatus
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.financial_numeric_source_qualification import (
    FinancialNumericSourceQualification,
)
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY
from apps.data_center.infrastructure.control_plane_repositories import (
    SyncRunRepository,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_e1_discovery_composition import (
    DjangoFinancialNativeOperation,
    build_django_financial_native_operation,
)
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_e1_recovery_binding import forecast_digest
from apps.data_center.infrastructure.financial_first_batch_recovery import RetainedFirstPair
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    NativeBatchInputs,
    NativeBatchMember,
    current_native_batch_pin,
)
from apps.data_center.infrastructure.financial_native_batch_progress import (
    NativeSliceForecast,
    reserve_native_batch,
    settle_native_batch,
)
from apps.data_center.infrastructure.financial_native_batch_readback import read_native_slice
from apps.data_center.infrastructure.financial_native_fact_runtime import (
    native_official_expectation,
)
from apps.data_center.infrastructure.models import (
    FinancialFactModel,
    FinancialPublicationCapacityWorkflowModel,
    SyncRunModel,
)
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from core.exceptions import DataFetchError, DataValidationError


@dataclass(frozen=True, slots=True)
class NativeCapacityClaim:
    """Recheck the actor, exact leased formal claim and consumed two-review import."""

    checkpoint: FinancialCapacityCheckpoint
    actor: FinancialE1ExecutionAuthorityPort
    checkpoints: DjangoFinancialCapacityCheckpointRepository
    authority: FinancialScopeCapacityImportAuthoritySource
    pin: tuple[Path, str]

    def assert_current(self) -> None:
        """Fence each physical request and write on present production authority."""
        expected = self.checkpoint
        self.actor.assert_current()
        now = timezone.now()
        if (
            expected.stage != "formal_publication"
            or expected.status != "running"
            or expected.binding.environment != "production"
            or expected.in_flight_slice_index != expected.next_slice_index
            or not expected.in_flight_claim_token
            or expected.in_flight_claim_expires_at is None
            or expected.in_flight_claim_expires_at <= now
            or not expected.scope_capacity_import_id
            or not expected.scope_capacity_import_record_sha256
            or not expected.active_universe_sha256
            or current_native_batch_pin() != self.pin
            or self.checkpoints.get(expected.workflow_id) != expected
        ):
            raise DataValidationError(
                "The production financial slice claim has changed.",
                code="financial_native_claim_invalid",
            )
        reason = self.authority.validate_current(
            import_id=expected.scope_capacity_import_id,
            record_sha256=expected.scope_capacity_import_record_sha256,
            workflow_id=expected.workflow_id,
            binding=expected.binding,
            manifest_sha256=expected.manifest_sha256,
            active_universe_sha256=expected.active_universe_sha256,
            source_revision_sha256=expected.source_revision_sha256,
            now=now,
            expected_consumed=True,
        )
        if reason is not None:
            raise DataValidationError(
                "The production financial import is no longer current.", code=reason
            )


@dataclass(frozen=True)
class ReusedFinancialSlice:
    """One immutable predecessor slice, retaining its own run and fact identities."""

    run_id: UUID
    evidence: NativeFinancialCapacityEvidence
    rows: list[dict[str, object]]
    originals: dict[str, dict[str, object]]


def require_unoccupied_native_targets(members: tuple[NativeBatchMember, ...]) -> None:
    """Check all revisions, grouping only identical report, source and metric scopes."""
    groups: dict[tuple[date, str, tuple[str, ...]], list[str]] = {}
    for member in members:
        plan = member.plan.discovery_plan
        key = (plan.period_end, plan.provider_name, tuple(sorted(member.fields)))
        groups.setdefault(key, []).append(plan.asset_code)
    for (period, provider, metrics), codes in groups.items():
        limit = connection.features.max_query_params
        size = len(codes) if limit is None else max(1, limit - len(metrics) - 2)
        for start in range(0, len(codes), size):
            if FinancialFactModel.objects.filter(
                asset_code__in=codes[start : start + size],
                period_end=period,
                source=provider,
                metric_code__in=metrics,
            ).exists():
                raise DataValidationError(
                    "The approved native financial keys already exist.",
                    code="financial_native_batch_key_occupied",
                )


class DjangoNativeFinancialCapacity:
    """Bind each approved issuer to its original manifest ordinal and actual run."""

    def __init__(
        self,
        *,
        checkpoints: DjangoFinancialCapacityCheckpointRepository,
        authority: FinancialScopeCapacityImportAuthoritySource,
    ) -> None:
        """Share the workflow's durable checkpoint reader and import authority."""
        self.checkpoints = checkpoints
        self.authority = authority
        self._pin: tuple[Path, str] | None = None
        self._inputs: NativeBatchInputs | None = None
        self._ordinals: dict[FinancialPublicationSlice, int] = {}

    reused: tuple[ReusedFinancialSlice, ...] = ()

    def execution_inputs(self) -> NativeBatchInputs:
        """Only the first-ten workflow can supply a verified, previously written prefix."""
        return self.inputs()

    def inputs(self) -> NativeBatchInputs:
        """Pin one Config Center selection for this operation and detect replacement."""
        pin = current_native_batch_pin()
        if self._pin is None:
            self._inputs = NativeBatchInputs.load(*pin)
            self._pin = pin
        if self._pin != pin or self._inputs is None:
            raise DataValidationError(
                "The native financial plan changed.", code="financial_native_batch_pin_drift"
            )
        return self._inputs

    def _check_scope(self, checkpoint: FinancialCapacityCheckpoint) -> NativeBatchInputs:
        inputs = self.inputs()
        if (
            inputs.workflow_id != checkpoint.workflow_id
            or inputs.candidate_sha != checkpoint.binding.candidate_sha
            or inputs.scope_import_id != checkpoint.scope_capacity_import_id
            or inputs.manifest_sha256 != checkpoint.manifest_sha256
            or (
                checkpoint.governed_ceiling is not None
                and checkpoint.governed_ceiling.batch_scope_sha256 is not None
                and checkpoint.governed_ceiling.batch_scope_sha256 != inputs.scope_sha256()
            )
            or checkpoint.stage != "formal_publication"
            or checkpoint.binding.environment != "production"
        ):
            raise DataValidationError(
                "The native financial batch differs from the approved workflow.",
                code="financial_native_batch_scope_drift",
            )
        # Both preflight and resumed selection precede request reservation. Native
        # v3 records carry a disclosure date and next session, never an instant.
        policy = PublicationPolicyRepository().get_active(FINANCIAL_FACT_DATASET_KEY)
        if (
            policy is None
            or policy.policy_version != checkpoint.binding.publication_policy_version
            or policy.content_hash != checkpoint.binding.publication_policy_sha256
        ):
            raise DataValidationError(
                "The active publication policy differs from the formal financial binding.",
                code="financial_native_publication_policy_drift",
            )
        if "published_at" in policy.required_evidence:
            raise DataValidationError(
                "Native date-only financial facts lack the required source publication time.",
                code="financial_native_source_timestamp_required",
            )
        return inputs

    def checkpoint_id(self) -> str:
        """Use the pinned workflow as the normal acquisition and write ledger."""
        return self.inputs().workflow_id

    def retained_first_pair(
        self, checkpoint: FinancialCapacityCheckpoint
    ) -> RetainedFirstPair | None:
        """The ordinary capacity writer obtains its own originals."""
        return None

    def _bind_members(
        self,
        inputs: NativeBatchInputs,
        manifest: tuple[FinancialPublicationSlice, ...],
        checkpoint: FinancialCapacityCheckpoint,
    ) -> None:
        ordinals = {item: i for i, item in enumerate(manifest)}
        ceiling = checkpoint.governed_ceiling
        transferred = ceiling is not None and ceiling.rehearsal_ledger_sha256 is not None
        if (
            len(ordinals) != len(manifest)
            or any(member.item not in ordinals for member in inputs.members)
            or (transferred and tuple(member.item for member in inputs.members) != manifest)
        ):
            raise DataValidationError(
                "An issuer is outside the approved financial manifest.",
                code="financial_native_batch_scope_drift",
            )
        self._ordinals = ordinals

    def check_batch_publication(self, checkpoint: FinancialCapacityCheckpoint, scope: str) -> None:
        """Require this run's scoped ceiling before selecting its financial snapshot."""
        ceiling = checkpoint.governed_ceiling
        if (
            checkpoint.stage != "formal_publication"
            or ceiling is None
            or ceiling.batch_scope_sha256 != scope
        ):
            raise DataValidationError("The batch does not have its approved financial ceiling.")

    def preflight_manifest(self, checkpoint: FinancialCapacityCheckpoint) -> None:
        """Check the reviewed selection, current issuer fields and zero-write targets before consuming the import."""
        inputs = self._check_scope(checkpoint)
        self._bind_members(inputs, checkpoint.manifest, checkpoint)
        guard = preflight_django_financial_e1_actor_simulated_account(
            expected_actor=inputs.operator,
            simulated_account_id=inputs.members[0].plan.simulated_account_id,
        )
        for member in inputs.members:
            self._check_provider(member, checkpoint.binding)
            guard.assert_current()
            issuer_operation(member, guard)
        require_unoccupied_native_targets(inputs.members)

    def claim_guard(
        self, checkpoint: FinancialCapacityCheckpoint, actor: FinancialE1ExecutionAuthorityPort
    ) -> FinancialE1ExecutionAuthorityPort:
        """Fence a traditional production claim on the consumed S6 import."""
        if self._pin is None:
            raise DataValidationError("The native financial pin is missing.")
        return NativeCapacityClaim(checkpoint, actor, self.checkpoints, self.authority, self._pin)

    def check_forecast(
        self,
        member: NativeBatchMember,
        proposed: tuple[FinancialFact, ...],
        qualifications: tuple[FinancialNumericSourceQualification, ...],
    ) -> None:
        """Check the original issuer disclosure immediately before recording the forecast."""
        member.check_facts(proposed)

    @staticmethod
    def _check_provider(member: NativeBatchMember, binding: FinancialCapacityBinding) -> None:
        plan = member.plan.discovery_plan
        if (plan.provider_id, plan.provider_name) != (
            binding.provider_id,
            binding.provider_name,
        ) or binding.provider_source != plan.provider_name:
            raise DataValidationError(
                "The actual native provider differs from its approved binding.",
                code="financial_native_provider_binding_mismatch",
            )

    @staticmethod
    def _require_unoccupied(member: NativeBatchMember) -> None:
        require_unoccupied_native_targets((member,))

    def select(
        self, checkpoint: FinancialCapacityCheckpoint, ordinal: int
    ) -> FinancialPublicationSlice | None:
        """Select an original sealed manifest member before reserving its two requests."""
        inputs = self._check_scope(checkpoint)
        if ordinal != checkpoint.next_slice_index or ordinal < 0:
            raise DataValidationError(
                "The production financial ordinal has changed.",
                code="financial_native_claim_invalid",
            )
        if not self._ordinals:
            self._bind_members(
                inputs, self.checkpoints.stream_manifest(checkpoint.workflow_id), checkpoint
            )
        if ordinal >= len(inputs.members):
            return None
        member = inputs.members[ordinal]
        if checkpoint.in_flight_slice_index is None:
            self._require_unoccupied(member)
        return member.item

    def execute(
        self, *, binding: FinancialCapacityBinding, item: FinancialPublicationSlice, run_id: UUID
    ) -> FinancialCapacitySliceAttempt:
        """Collect two exact bodies, verify the forecast, commit and read in a fresh transaction."""
        started = monotonic_ns()
        observed: int | None = 0
        stored = 0
        retained = 0
        planned = 2
        run: SyncRun | None = None
        evidence: NativeFinancialCapacityEvidence | None = None
        error = ""
        try:
            inputs = self.execution_inputs()
            checkpoint = self.checkpoints.get(self.checkpoint_id())
            if (
                checkpoint is None
                or checkpoint.binding != binding
                or checkpoint.run_id != str(run_id)
                or self.select(checkpoint, checkpoint.next_slice_index) != item
            ):
                raise DataValidationError(
                    "Missing exact production financial claim.",
                    code="financial_native_claim_invalid",
                )
            ordinal = checkpoint.next_slice_index
            planned = checkpoint.slice_request_count(ordinal)
            member = inputs.members[ordinal]
            plan = member.plan.discovery_plan
            self._check_provider(member, binding)
            actor = preflight_django_financial_e1_actor_simulated_account(
                expected_actor=inputs.operator,
                simulated_account_id=member.plan.simulated_account_id,
            )
            guard = self.claim_guard(checkpoint, actor)
            guard.assert_current()
            operation = issuer_operation(member, guard)
            self._require_unoccupied(member)
            run = self._open_run(checkpoint, inputs, member, guard)
            previous = self.retained_first_pair(checkpoint)
            acquisition = None
            if planned == 0:
                if previous is None:
                    raise DataValidationError(
                        "The isolated recovery lacks its approved original pair."
                    )
                acquisition = UUID(str(previous.source["run_id"]))
                candidates = operation.collector.prepare_retained_candidates(
                    plan, previous.main, previous.balance
                )
                pair = FinancialNativeCapturePair(previous.main, previous.balance, candidates)
            else:
                if previous is not None:
                    raise DataValidationError(
                        "This ordinal requires its own two financial captures."
                    )
                observed = None
                collected = operation.collector.capture_capacity_pair(plan, run=run, item=item)
                if isinstance(collected, FinancialE1DiscoveryRunResult):
                    observed = collected.physical_attempts
                    retained = len(collected.retained_capture_ids)
                    raise DataFetchError(
                        "The native financial pair is incomplete.",
                        code=collected.failure_code or "financial_native_pair_incomplete",
                    )
                pair = collected
                retained = 2
                observed = pair.main.observed_attempts + pair.balance.observed_attempts
            proposed = operation.writer.preview_capacity_slice(
                pair.candidates,
                exchange=plan.exchange,
                calendar_dataset_key=plan.calendar_dataset_key,
            )
            self.check_forecast(member, proposed, operation.selection.qualifications)
            forecast = NativeSliceForecast(
                run_id,
                inputs.sha256,
                ordinal,
                item.asset_code,
                plan.period_end,
                item.announcement_date,
                inputs.required_metrics,
                forecast_digest(proposed),
                acquisition,
                previous.reviewed_source if previous is not None else None,
            )
            forecast.record(selected_count=len(member.fields))
            written = operation.writer.write_capacity_slice(
                pair.candidates,
                exchange=plan.exchange,
                calendar_dataset_key=plan.calendar_dataset_key,
                run=run,
                forecast=forecast,
                main_raw_audit=pair.main.retention.audit,
                balance_raw_audit=pair.balance.retention.audit,
            )
            stored = len(written)
            with transaction.atomic(durable=True):
                guard.assert_current()
                rows = read_native_slice(
                    asset_code=item.asset_code,
                    period_end=plan.period_end,
                    run_id=run_id,
                    qualifications=operation.selection.qualifications,
                    forecast_sha256=forecast.facts_sha256,
                    repository=operation.repository,
                    acquisition_run_id=acquisition,
                    reviewed_source=forecast.reviewed_source,
                )
                endpoint_ids = {
                    capture.request.endpoint: capture.retention.audit.raw_audit_id
                    for capture in (pair.main, pair.balance)
                }
                if any(
                    row["raw_audit_id"] != endpoint_ids.get(str(row["endpoint"])) for row in rows
                ):
                    raise DataValidationError(
                        "Readback points to a different native endpoint capture."
                    )
            evidence = NativeFinancialCapacityEvidence(
                item.asset_code,
                item.announcement_date,
                _endpoint(pair.main),
                _endpoint(pair.balance),
                member.plan.plan_file_sha256,
                forecast.facts_sha256,
                tuple(sorted(inputs.required_metrics - member.fields.keys())),
                stored,
                (monotonic_ns() - started) // 1_000_000,
                self._ordinals[item],
            )
        except (
            DataValidationError,
            DataFetchError,
            FinancialCapacityWorkflowError,
            OSError,
            RuntimeError,
            ValueError,
            TypeError,
            DatabaseError,
        ) as exc:
            error = (
                "financial_capacity_post_write_evidence_invalid"
                if stored
                else str(getattr(exc, "code", "financial_native_batch_failed"))
            )
            if run is not None and not stored:
                try:
                    with transaction.atomic(durable=True):
                        saved = (
                            SyncRunModel.objects.select_for_update().filter(run_id=run_id).first()
                        )
                        if saved is None:
                            raise DataValidationError("The native financial run is missing.")
                        persisted = saved.to_domain()
                        if persisted != run:
                            if persisted.stored < run.stored:
                                raise DataValidationError(
                                    "The native run's stored count decreased."
                                )
                            stored = persisted.stored - run.stored
                            error = "financial_capacity_post_write_evidence_invalid"
                        elif observed is not None:
                            now = timezone.now()
                            settle_native_batch(
                                run, ordinal, stored=0, fetched=retained, at=now, error=error
                            )
                            SyncRunRepository().save(
                                replace(
                                    run,
                                    status=SyncRunStatus.FAILED,
                                    outcome="partial" if run.stored else "failed",
                                    finished_at=now,
                                    fetched=run.fetched + retained,
                                    failed=run.failed + 1,
                                    error_code=error,
                                )
                            )
                        else:
                            error = "financial_native_capture_outcome_indeterminate"
                except (DatabaseError, DataValidationError):
                    error = "financial_native_write_outcome_indeterminate"
        partial = evidence is not None and bool(evidence.missing_metrics)
        if partial:
            error = "financial_native_batch_metric_gaps"
        result = FinancialSliceSyncResult(
            outcome="partial" if partial else ("failed" if error else "success"),
            source=binding.provider_source,
            provider_id=binding.provider_id,
            provider_name=binding.provider_name,
            requested=1,
            succeeded=int(not error),
            failed=int(bool(error)),
            stored=stored,
            planned_provider_requests=planned,
            observed_provider_requests=observed,
            atomic_fact_write_count=int(stored > 0),
            failure_reason=error or None,
            maximum_physical_provider_attempts=planned,
        )
        return FinancialCapacitySliceAttempt(
            result, evidence, observed, (monotonic_ns() - started) // 1_000_000, error
        )

    def _open_run(
        self,
        checkpoint: FinancialCapacityCheckpoint,
        inputs: NativeBatchInputs,
        member: NativeBatchMember,
        guard: FinancialE1ExecutionAuthorityPort,
    ) -> SyncRun:
        """Serialize first creation and preserve previous committed progress on resume."""
        plan = member.plan.discovery_plan
        if checkpoint.run_id is None:
            raise DataValidationError("The approved financial run identity is missing.")
        expected = SyncRun(
            run_id=checkpoint.run_id,
            dataset_key=plan.main_request.dataset_key,
            trigger=NATIVE_FINANCIAL_BATCH_TRIGGER,
            requested=len(inputs.members),
            provider_name=plan.provider_name,
            contract_version="financial.native-batch.v1",
            config_snapshot_hash=inputs.sha256,
            started_at=checkpoint.started_at,
        )
        repository = SyncRunRepository()
        with transaction.atomic(durable=True):
            FinancialPublicationCapacityWorkflowModel.objects.select_for_update().get(
                workflow_id=checkpoint.workflow_id
            )
            guard.assert_current()
            run = repository.get(expected.run_id)
            if run is None and checkpoint.next_slice_index == 0:
                run = repository.save(expected)
            if (
                run is None
                or run.trigger != expected.trigger
                or run.config_snapshot_hash != inputs.sha256
                or run.requested != expected.requested
                or run.started_at != expected.started_at
                or run.finished_at is not None
                or run.status not in (SyncRunStatus.REQUESTED, SyncRunStatus.FETCHING)
                or run.contract_version != expected.contract_version
                or run.succeeded + run.failed != checkpoint.next_slice_index
                or run.provider_name != expected.provider_name
                or run.dataset_key != expected.dataset_key
            ):
                raise DataValidationError(
                    "The production financial run has a different identity or progress."
                )
            reserve_native_batch(
                run,
                checkpoint.next_slice_index,
                period_end=plan.period_end,
                selected_count=len(member.fields),
            )
            return run


def issuer_operation(
    member: NativeBatchMember,
    guard: FinancialE1ExecutionAuthorityPort,
) -> DjangoFinancialNativeOperation:
    """Bind the issuer, selected field contracts, original filing and official publisher before capture."""
    plan = member.plan.discovery_plan
    operation = build_django_financial_native_operation(
        plan,
        authority_guard=guard,
        environment="production",
        official_source_profile_expectation=native_official_expectation(member.plan),
        qualification_identities=frozenset(plan.qualification_identities),
    )
    member.check_qualifications(operation.selection.qualifications)
    return operation


def _endpoint(capture: FinancialE1RetainedResponse) -> NativeFinancialEndpointEvidence:
    reference = capture.retention.reference
    return NativeFinancialEndpointEvidence(
        str(reference.capture_id),
        capture.retention.audit.raw_audit_id,
        reference.body_sha256,
        reference.body_size_bytes,
    )
