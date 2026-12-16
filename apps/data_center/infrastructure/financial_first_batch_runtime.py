"""Measure and execute the first ten through the same fenced native financial writer."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import (
    RECOVERY_WORKFLOW,
    FinancialCapacityBinding,
    FinancialCapacityCheckpoint,
    NativeFinancialCapacityEvidence,
    _empty_evidence_sha256,
    recovery_run_id,
)
from apps.data_center.application.financial_capacity_ports import _valid_attempt
from apps.data_center.application.financial_capacity_workflow_base import _SLICE_CLAIM_LEASE
from apps.data_center.application.financial_e1_discovery_runner import (
    FinancialE1ExecutionAuthorityPort,
)
from apps.data_center.application.financial_first_batch_identity import (
    production_attempt_workflow,
    reviewed_replay_run_id,
)
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.financial_batch_dates import REVIEWED_POLICY_SHA256
from apps.data_center.domain.financial_numeric_source_qualification import (
    FinancialNumericSourceQualification,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_date_scope import (
    SOURCE_COMMIT,
    SOURCE_RUN,
    SOURCE_SCOPE,
    require_sealed_date_replay,
)
from apps.data_center.infrastructure.financial_first_batch_authority import (
    _historical_approval,
    first_batch_authority,
    historical_production_approval,
    require_first_batch_publication_policy,
)
from apps.data_center.infrastructure.financial_first_batch_continuation import (
    pending_inputs,
    verify_continuation,
)
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    first_batch_scope,
    trial_comparison,
    verify_trial,
)
from apps.data_center.infrastructure.financial_first_batch_recovery import (
    RetainedFirstPair,
    sealed_first_pair,
)
from apps.data_center.infrastructure.financial_first_batch_replay import (
    ReviewedReplay,
    reviewed_workflow_for,
    sealed_reviewed_replay,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    NativeBatchInputs,
    NativeBatchMember,
)
from apps.data_center.infrastructure.financial_native_batch_readback import reconcile_native_batch
from apps.data_center.infrastructure.financial_native_capacity_publication import _native_audits
from apps.data_center.infrastructure.financial_native_capacity_runtime import (
    DjangoNativeFinancialCapacity,
)
from apps.data_center.infrastructure.financial_scope_capacity_import_authority import (
    DjangoFinancialScopeCapacityImportAuthoritySource,
)
from core.exceptions import DataValidationError


@dataclass(frozen=True)
class FirstBatchClaim:
    """Fence a physical request or a transaction on the actual actor and leased ordinal."""

    runtime: FirstFinancialBatch
    checkpoint: FinancialCapacityCheckpoint
    actor: FinancialE1ExecutionAuthorityPort

    def assert_current(self) -> None:
        """Stop on changed approval, lease, run, actor or database checkpoint."""
        self.actor.assert_current()
        self.runtime.check_authority(self.checkpoint)
        if (
            self.checkpoint.status != "running"
            or not self.checkpoint.in_flight_claim_token
            or self.checkpoint.in_flight_slice_index != self.checkpoint.next_slice_index
            or self.checkpoint.in_flight_claim_expires_at is None
            or self.checkpoint.in_flight_claim_expires_at <= timezone.now()
            or self.runtime.checkpoints.get(self.checkpoint.workflow_id) != self.checkpoint
        ):
            raise DataValidationError(
                "The first financial batch slice no longer owns its reservation."
            )


class FirstFinancialBatch(DjangoNativeFinancialCapacity):
    """Keep the pilot's isolated and production ledgers distinct from full-market capacity."""

    _historical_source: bool = False

    def __init__(
        self,
        binding: FinancialCapacityBinding,
        *,
        retained_source_run: UUID | None = None,
        reviewed_replay: bool = False,
        production_attempt: int = 1,
        historical_source: bool = False,
    ) -> None:
        """Require an existing identity-checked Owner approval on this connected database."""
        super().__init__(
            checkpoints=DjangoFinancialCapacityCheckpointRepository(),
            authority=DjangoFinancialScopeCapacityImportAuthoritySource(),
        )
        if historical_source and (
            production_attempt != 3
            or retained_source_run is not None
            or reviewed_replay
            or binding.environment != "production"
            or binding.candidate_sha != SOURCE_COMMIT
        ):
            raise DataValidationError("Only the completed third attempt can supply date evidence.")
        self._historical_source = historical_source
        self.binding = binding
        self.retained_source_run = retained_source_run
        self._reviewed_replay = reviewed_replay
        self._production_attempt = production_attempt
        self._reviewed: ReviewedReplay | None = None
        record, self.approval_digest = first_batch_authority(
            binding.environment,
            retained_source_run=retained_source_run,
            reviewed_replay=reviewed_replay,
            production_attempt=production_attempt,
            historical=historical_source,
        )
        if historical_source and record.get("scope_sha256") != SOURCE_SCOPE:
            raise DataValidationError("Unexpected date evidence scope.")
        self.record = record
        self._first_inputs = NativeBatchInputs.load(
            Path(str(record["inputs_path"])),
            str(record["inputs_sha256"]),
            allow_pending_import=True,
        )
        if (
            record["binding"] != binding.to_dict()
            or record["scope_sha256"] != first_batch_scope(self._first_inputs)
            or self._first_inputs.candidate_sha != binding.candidate_sha
        ):
            raise DataValidationError("The financial batch differs from its approved runtime.")
        self.expected_fields: dict[str, tuple[dict[str, str], ...]] = {}
        self._retained: RetainedFirstPair | None = None
        if reviewed_replay and retained_source_run is not None:
            owner_id = record.get("owner_id")
            source_trial = record.get("trial")
            source_digest = record.get("isolated_receipt_sha256")
            if type(owner_id) is not int:
                raise DataValidationError("Missing authenticated financial replay Owner.")
            with transaction.atomic():
                self._reviewed = sealed_reviewed_replay(
                    retained_source_run,
                    self._first_inputs,
                    binding,
                    Path(str(record["previous_inputs_path"])),
                    str(record["owner_name"]),
                    owner_id,
                    _historical_approval,
                    completed_trial=source_trial if isinstance(source_trial, dict) else None,
                    completed_trial_sha256=(
                        source_digest if isinstance(source_digest, str) else None
                    ),
                )
                if record.get("retained_source_set") != self._reviewed.record:
                    raise DataValidationError(
                        "The reviewed financial sources differ from the Owner approval."
                    )
        elif retained_source_run is not None:
            with transaction.atomic():
                prior, digest = first_batch_authority("isolated", lock=True, historical=True)
                pair = sealed_first_pair(
                    retained_source_run, self._first_inputs, binding, prior, digest
                )
                if record.get("retained_source") != pair.source:
                    raise DataValidationError(
                        "The acquired originals differ from the recovery approval."
                    )
                self._retained = pair
        if binding.environment == "production":
            trial = record.get("trial")
            if not isinstance(trial, Mapping) or not record.get("release_manifest_sha256"):
                raise DataValidationError("The approved production batch has no isolated evidence.")
            values = verify_trial(trial, inputs=self._first_inputs, binding=binding.to_dict())
            self.expected_fields = {
                m.item.asset_code: rows
                for m, rows in zip(self._first_inputs.members, values, strict=True)
            }

            if production_attempt > 1:
                with transaction.atomic():
                    cp = self.checkpoints.get(self.checkpoint_id())
                    chain, self.reused = verify_continuation(
                        production_attempt,
                        self._first_inputs,
                        binding,
                        record,
                        historical_production_approval,
                        publication_run=(
                            UUID(cp.run_id)
                            if cp
                            and cp.run_id
                            and cp.blocked_reason == "financial_native_batch_scope_complete"
                            else None
                        ),
                    )
                    if record.get("continuation") != chain or record[
                        "maximum_physical_attempts"
                    ] != 2 * len(self.execution_inputs().members):
                        raise DataValidationError(
                            "The approved production continuation differs from its original ledger."
                        )

    def execution_inputs(self) -> NativeBatchInputs:
        """Schedule only members not already sealed in the predecessor's ledger."""
        return pending_inputs(self.inputs(), self.reused)

    def inputs(self) -> NativeBatchInputs:
        """Return only the index identified by the actual immutable Owner event."""
        return self._first_inputs

    def checkpoint_id(self) -> str:
        """Keep a separate durable checkpoint for each isolated recovery mode."""
        if self._reviewed_replay and self.retained_source_run is not None:
            return reviewed_workflow_for(self.retained_source_run)
        if self.retained_source_run is not None:
            return RECOVERY_WORKFLOW
        return production_attempt_workflow(self._production_attempt)

    def retained_first_pair(
        self, checkpoint: FinancialCapacityCheckpoint
    ) -> RetainedFirstPair | None:
        """Supply the genuine acquisition assigned to this approved isolated ordinal."""
        if self._reviewed is not None and self.retained_source_run is not None:
            i = checkpoint.next_slice_index
            if i < len(self._reviewed.pairs):
                return self._reviewed.pairs[i].open(
                    self.inputs().members[i], self.binding, self.retained_source_run
                )
            return None
        return self._retained if checkpoint.next_slice_index == 0 else None

    def _run_identity(self) -> UUID | None:
        if self.retained_source_run is None:
            return None
        if self._reviewed_replay:
            return reviewed_replay_run_id(self.retained_source_run)
        return recovery_run_id(self.retained_source_run)

    def check_authority(self, checkpoint: FinancialCapacityCheckpoint) -> None:
        """Revalidate the approved snapshot on every claim and publication transaction."""
        if self._historical_source:
            raise DataValidationError("A historical financial writer has no execution authority.")
        if checkpoint.status == "running":
            if (
                self._reviewed is not None
                and self.record.get("trial") is not None
                and self.binding.publication_policy_sha256 == REVIEWED_POLICY_SHA256
            ):
                require_sealed_date_replay(
                    self.binding,
                    self.inputs(),
                    self._retained_count(),
                    self.record.get("isolated_receipt_sha256"),
                    checkpoint.total_provider_request_budget,
                )
            else:
                require_first_batch_publication_policy(self.binding)
        self._check_ledger(checkpoint)

    def _check_ledger(self, checkpoint: FinancialCapacityCheckpoint) -> None:
        if self._production_attempt > 1:
            chain = self.record.get("continuation")
            history = chain.get("history") if isinstance(chain, dict) else None
            if not isinstance(history, list) or len(history) != self._production_attempt - 1:
                raise DataValidationError("Missing production continuation history.")
            for number, entry in enumerate(history, 1):
                _, original = first_batch_authority(
                    "production",
                    lock=connection.in_atomic_block,
                    historical=True,
                    production_attempt=number,
                )
                if not isinstance(entry, dict) or entry.get("owner_record_sha256") != original:
                    raise DataValidationError("The predecessor Owner approval changed.")
        _, digest = first_batch_authority(
            self.binding.environment,
            lock=connection.in_atomic_block,
            retained_source_run=self.retained_source_run,
            reviewed_replay=self._reviewed_replay,
            production_attempt=self._production_attempt,
            historical=self._historical_source,
        )
        if (
            digest != self.approval_digest
            or checkpoint.source_revision_sha256 != digest
            or checkpoint.workflow_id != self.checkpoint_id()
            or checkpoint.stage != "reviewed_batch"
            or checkpoint.binding != self.binding
            or checkpoint.manifest_sha256 != self.execution_inputs().manifest_sha256
            or checkpoint.manifest_count != len(self.execution_inputs().members)
            or checkpoint.total_provider_request_budget != self.record["maximum_physical_attempts"]
            or (
                self.retained_source_run is not None
                and checkpoint.run_id != str(self._run_identity())
            )
        ):
            raise DataValidationError("The financial batch approval or exact scope has changed.")

    def _check_scope(self, checkpoint: FinancialCapacityCheckpoint) -> NativeBatchInputs:
        self.check_authority(checkpoint)
        return self.execution_inputs()

    def check_batch_publication(self, checkpoint: FinancialCapacityCheckpoint, scope: str) -> None:
        """Only production can publish the exact first batch fixed in its Owner event."""
        if self.binding.environment != "production" or self.record["scope_sha256"] != scope:
            raise DataValidationError("This financial scope cannot publish a production batch.")
        if self._historical_source:
            if (
                checkpoint.status != "partial"
                or checkpoint.blocked_reason != "financial_native_batch_scope_complete"
                or checkpoint.run_id != str(SOURCE_RUN)
                or checkpoint.finished_at is None
                or checkpoint.in_flight_slice_index is not None
                or checkpoint.stored != 40
                or checkpoint.next_slice_index != 5
                or checkpoint.evidence_count != 5
                or checkpoint.observed_provider_requests != 10
                or checkpoint.reserved_provider_requests != 10
            ):
                raise DataValidationError("The historical writer did not complete its exact scope.")
            self._check_ledger(checkpoint)
        else:
            self.check_authority(checkpoint)

    def claim_guard(
        self, checkpoint: FinancialCapacityCheckpoint, actor: FinancialE1ExecutionAuthorityPort
    ) -> FinancialE1ExecutionAuthorityPort:
        """Require an unexpired Owner grant, the real account and the current durable claim."""
        if self._historical_source:
            raise DataValidationError("Historical financial evidence cannot own a claim.")
        return FirstBatchClaim(self, checkpoint, actor)

    def check_forecast(
        self,
        member: NativeBatchMember,
        proposed: tuple[FinancialFact, ...],
        qualifications: tuple[FinancialNumericSourceQualification, ...],
    ) -> None:
        """Independently match every production value and source date to the real trial."""
        super().check_forecast(member, proposed, qualifications)
        expected = self.expected_fields.get(member.item.asset_code)
        if expected is None:
            if self.binding.environment == "production":
                raise DataValidationError("The approved financial trial has no such security.")
            return
        actual = []
        endpoints = {q.contract.metric_code: q.endpoint for q in qualifications}
        for fact in sorted(proposed, key=lambda f: f.metric_code):
            num = fact.numeric_evidence
            decision = fact.decision_evidence
            if (
                num is None
                or decision is None
                or decision.source_time_witness_v3 is None
                or fact.available_at is None
            ):
                raise DataValidationError(
                    "The financial forecast lacks its original number or time."
                )
            row = decision.source_time_witness_v3.financial_row
            actual.append(
                {
                    "asset_code": fact.asset_code,
                    "metric_code": fact.metric_code,
                    "period_end": fact.period_end.isoformat(),
                    "notice_date": row.notice_date.isoformat(),
                    "available_at": fact.available_at.isoformat(),
                    "native_row_id": row.native_row_id,
                    "source_field": num.source_field,
                    "source_unit": num.contract.source_unit,
                    "source_value": num.source_value_text,
                    "canonical_unit": num.contract.canonical_unit,
                    "canonical_value": num.canonical_value,
                    "endpoint": endpoints[fact.metric_code],
                    "qualification": member.fields[fact.metric_code].qualification,
                }
            )
        if actual != [trial_comparison(f) for f in expected]:
            raise DataValidationError(
                "The production forecast differs from the measured isolated financial rows."
            )

    def run_batch(self) -> FinancialCapacityCheckpoint:
        """Reserve one physical pair per ordinal and never re-send an indeterminate pair."""
        if self._historical_source:
            raise DataValidationError("A historical financial writer cannot restart.")
        data = self.execution_inputs()
        cp = self.checkpoints.get(self.checkpoint_id())
        if cp is None:
            manifest = tuple(m.item for m in data.members)
            cp = FinancialCapacityCheckpoint(
                workflow_id=self.checkpoint_id(),
                stage="reviewed_batch",
                binding=self.binding,
                manifest=manifest,
                manifest_count=len(manifest),
                manifest_sha256=data.manifest_sha256,
                source_revision_sha256=self.approval_digest,
                total_provider_request_budget=2 * (len(manifest) - self._retained_count()),
                status="running",
                next_slice_index=0,
                reserved_provider_requests=0,
                observed_provider_requests=0,
                requested=0,
                succeeded=0,
                failed=0,
                stored=0,
                evidence=(),
                evidence_count=0,
                evidence_sha256=_empty_evidence_sha256(),
                raw_body_count=0,
                raw_audit_count=0,
                typed_evidence_count=0,
                atomic_fact_write_count=0,
                error_codes=(),
                started_at=timezone.now(),
                run_id=str(self._run_identity() or uuid4()),
            )
            self.preflight_manifest(cp)
            with transaction.atomic():
                self.check_authority(cp)
                cp = self.checkpoints.create(cp)
        self.check_authority(cp)
        while cp.status == "running" and cp.next_slice_index < len(data.members):
            ordinal = cp.next_slice_index
            reserved = 2 * max(0, ordinal - self._retained_count())
            physical = cp.slice_request_count(ordinal)
            if cp.in_flight_slice_index is not None or cp.reserved_provider_requests != reserved:
                raise DataValidationError(
                    "This financial reservation already exists; reconcile the original execution."
                )
            member = data.members[ordinal]
            self.check_authority(cp)
            self._require_unoccupied(member)
            cp = self.checkpoints.save(
                replace(
                    cp,
                    in_flight_slice_index=ordinal,
                    in_flight_claim_token=str(uuid4()),
                    in_flight_claim_expires_at=timezone.now() + _SLICE_CLAIM_LEASE,
                    reserved_provider_requests=reserved + physical,
                ),
                expected_revision=cp.revision,
            )
            attempt = self.execute(
                binding=self.binding, item=member.item, run_id=UUID(str(cp.run_id))
            )
            if (
                not _valid_attempt(cp, ordinal, attempt, member.item)
                or not isinstance(attempt.evidence, NativeFinancialCapacityEvidence)
                or attempt.observed_provider_requests != physical
                or attempt.result.observed_provider_requests != physical
                or (
                    attempt.result.outcome != "success"
                    and not attempt.verified_metric_gaps_for(physical)
                )
            ):
                reason = attempt.error_code or "financial_first_batch_unreconciled"
                errors = (*cp.error_codes, reason)
                if attempt.observed_provider_requests is None:
                    errors = (*errors, "financial_capacity_actual_request_count_unknown")
                return self.checkpoints.save(
                    replace(
                        cp,
                        status="failed",
                        finished_at=timezone.now(),
                        requested=cp.requested + 1,
                        failed=cp.failed + 1,
                        stored=cp.stored + attempt.result.stored,
                        observed_provider_requests=cp.observed_provider_requests
                        + (attempt.observed_provider_requests or 0),
                        blocked_reason=reason,
                        error_codes=errors,
                    ),
                    expected_revision=cp.revision,
                )
            cp = self.checkpoints.save(
                cp.record_reconciled_slice(attempt), expected_revision=cp.revision
            )
        if cp.status == "running":
            self.check_authority(cp)
            cp = self.checkpoints.save(
                replace(
                    cp,
                    status="partial",
                    finished_at=timezone.now(),
                    blocked_reason="financial_native_batch_scope_complete",
                ),
                expected_revision=cp.revision,
            )
        return cp

    def _retained_count(self) -> int:
        return (
            len(self._reviewed.pairs)
            if self._reviewed is not None
            else int(self._retained is not None)
        )

    def trial_receipt(self) -> dict[str, object]:
        """Reopen the completed isolated batch, both original audits and all typed values."""
        cp = self.checkpoints.get(self.checkpoint_id())
        inputs = self.inputs()
        if (
            self.binding.environment != "isolated"
            or cp is None
            or cp.status != "partial"
            or cp.blocked_reason != "financial_native_batch_scope_complete"
            or not cp.run_id
            or cp.evidence_count != len(inputs.members)
            or cp.reserved_provider_requests != cp.total_provider_request_budget
            or cp.observed_provider_requests != cp.reserved_provider_requests
            or cp.atomic_fact_write_count != len(inputs.members)
        ):
            raise DataValidationError("The isolated financial writes are incomplete.")
        self.check_authority(cp)
        evidence = self.checkpoints.stream_evidence(cp.workflow_id)
        items = [e for e in evidence if isinstance(e, NativeFinancialCapacityEvidence)]
        if len(items) != len(inputs.members):
            raise DataValidationError("An isolated financial evidence row is missing.")
        if self.checkpoints.stream_manifest(cp.workflow_id) != tuple(
            m.item for m in inputs.members
        ):
            raise DataValidationError(
                "The isolated financial trial manifest no longer matches the approved ten."
            )
        run_id = UUID(cp.run_id)
        slices = tuple(
            (m.plan, e.forecast_sha256) for m, e in zip(inputs.members, items, strict=True)
        )
        rows = reconcile_native_batch(
            run_id=run_id,
            operator=inputs.operator,
            slices=slices,
            required_metrics=inputs.required_metrics,
            environment="production",
            retained_first_run=None if self._reviewed else self.retained_source_run,
            reviewed_source=self.retained_source_run if self._reviewed else None,
            reviewed_acquisitions=(
                tuple(p.run_id for p in self._reviewed.pairs) if self._reviewed else ()
            ),
        )
        for i, (m, e, row) in enumerate(zip(inputs.members, items, rows, strict=True)):
            if (
                e.manifest_ordinal != i
                or e.asset_code != m.item.asset_code
                or e.announcement_date != m.item.announcement_date
            ):
                raise DataValidationError(
                    "The isolated financial ledger differs from its sealed ordinal."
                )
            acquisition = (
                self.retained_source_run
                if i == 0 and self.retained_source_run is not None
                else run_id
            )
            if self._reviewed is not None:
                acquisition = (
                    self._reviewed.pairs[i].run_id if i < len(self._reviewed.pairs) else run_id
                )
                row["writer_run_id"] = str(run_id)
            _native_audits(e, m, self.binding, acquisition)
            originals = {
                m.plan.discovery_plan.main_request.endpoint: e.main.to_dict(),
                m.plan.discovery_plan.balance_request.endpoint: e.balance.to_dict(),
            }
            row["originals"] = originals
            if self._reviewed is not None and "completed_trial_sha256" in self._reviewed.record:
                pins = self._reviewed.pairs[i].originals
                if pins.keys() != originals.keys() or any(
                    pins[endpoint].get(key) != value
                    for endpoint, reference in originals.items()
                    for key, value in reference.items()
                ):
                    raise DataValidationError(
                        "The new trial readback differs from its authenticated acquisition."
                    )
                row["originals"] = pins
            if self.retained_source_run is not None:
                row["acquisition_run_id"] = str(acquisition)
                row["new_physical_requests"] = cp.slice_request_count(i)
        receipt: dict[str, object] = {
            "schema": "financial.first-ten-isolated-write.v1",
            "binding": self.binding.to_dict(),
            "scope_sha256": first_batch_scope(inputs),
            "run_id": cp.run_id,
            "physical_requests": cp.observed_provider_requests,
            "securities_written": len(items),
            "slices": rows,
            "owner_event_sha256": self.approval_digest,
            "evidence_ledger_sha256": cp.evidence_sha256,
        }
        if self._reviewed is not None:
            reused = 2 * len(self._reviewed.pairs)
            receipt.update(
                schema=(
                    "financial.first-ten-isolated-write.v4"
                    if "completed_trial_sha256" in self._reviewed.record
                    else "financial.first-ten-isolated-write.v3"
                ),
                retained_source_set=self._reviewed.record,
                prior_physical_requests=reused,
                reused_responses=reused,
                cumulative_physical_requests=cp.observed_provider_requests + reused,
            )
        elif self._retained is not None:
            receipt.update(
                schema="financial.first-ten-isolated-write.v2",
                retained_source=self._retained.source,
                prior_physical_requests=2,
                reused_responses=2,
                cumulative_physical_requests=cp.observed_provider_requests + 2,
            )
        verify_trial(
            receipt, inputs=inputs, binding=self.binding.for_environment("production").to_dict()
        )
        return receipt
