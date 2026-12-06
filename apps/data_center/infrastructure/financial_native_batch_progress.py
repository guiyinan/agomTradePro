"""Bind a formal financial slice to its forecast and persist progress in the fact transaction."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from uuid import UUID, uuid5

from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
)
from apps.data_center.application.financial_first_batch_identity import retained_run_matches
from apps.data_center.domain.control_plane import (
    SyncBatch,
    SyncCheckpoint,
    SyncItemState,
    SyncRun,
    SyncRunStatus,
)
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.infrastructure.control_plane_repositories import (
    SyncBatchRepository,
    SyncCheckpointRepository,
)
from apps.data_center.infrastructure.fact_and_operational_models import SyncRunModel
from apps.data_center.infrastructure.financial_e1_recovery_binding import forecast_digest
from core.exceptions import DataValidationError


@dataclass(frozen=True, slots=True)
class NativeSliceForecast:
    """Predicted rows of one security in the externally pinned bounded financial batch."""

    run_id: UUID
    inputs_sha256: str
    ordinal: int
    asset_code: str
    period_end: date
    main_notice: date
    required_metrics: frozenset[str]
    facts_sha256: str
    acquisition_run_id: UUID | None = None
    reviewed_source: UUID | None = None

    def __post_init__(self) -> None:
        """Require a fixed scope, metric universe and independent pre-write forecasts."""
        if (
            type(self.run_id) is not UUID
            or type(self.ordinal) is not int
            or self.ordinal < 0
            or (
                self.acquisition_run_id is not None
                and (
                    (self.ordinal != 0 and self.reviewed_source is None)
                    or not retained_run_matches(
                        self.run_id, self.acquisition_run_id, self.reviewed_source
                    )
                )
            )
            or (self.reviewed_source is not None and self.acquisition_run_id is None)
            or type(self.period_end) is not date
            or type(self.main_notice) is not date
            or not self.asset_code
            or type(self.required_metrics) is not frozenset
            or not self.required_metrics
            or any(type(m) is not str or not m or m.strip() != m for m in self.required_metrics)
        ):
            raise ValueError("Invalid bounded native financial forecast scope.")
        for digest in (self.inputs_sha256, self.facts_sha256):
            if (
                type(digest) is not str
                or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
            ):
                raise ValueError("A bounded native financial forecast requires two SHA-256 pins.")

    def lock_run(self, run: SyncRun) -> None:
        """Serialize contenders and reject a stale run or an already consumed ordinal."""
        row = SyncRunModel.objects.select_for_update().filter(run_id=self.run_id).first()
        if (
            row is None
            or row.to_domain() != run
            or run.trigger != NATIVE_FINANCIAL_BATCH_TRIGGER
            or run.config_snapshot_hash != self.inputs_sha256
            or self.ordinal != run.succeeded + run.failed
            or self.ordinal >= run.requested
            or run.finished_at is not None
        ):
            raise DataValidationError("The native financial run or frozen slice has changed.")
        batch_id = uuid5(self.run_id, f"financial-native:{self.ordinal}")
        saved = SyncCheckpointRepository().latest_for_batch(str(batch_id))
        if (
            saved is None
            or saved.checkpoint_id != str(uuid5(batch_id, "prewrite-forecast"))
            or saved.run_id != run.run_id
            or saved.cursor_name != "native-financial-prewrite"
            or saved.cursor_value != self.facts_sha256
        ):
            raise DataValidationError(
                "The durable native financial forecast does not match the writer."
            )

    def record(self, *, selected_count: int) -> None:
        """Seal an immutable per-ordinal forecast before the fact transaction begins."""
        batch_id = uuid5(self.run_id, f"financial-native:{self.ordinal}")
        cursor = SyncCheckpoint(
            checkpoint_id=str(uuid5(batch_id, "prewrite-forecast")),
            run_id=str(self.run_id),
            batch_id=str(batch_id),
            cursor_name="native-financial-prewrite",
            cursor_value=self.facts_sha256,
            processed=selected_count,
        )
        if SyncCheckpointRepository().save(cursor) != cursor:
            raise DataValidationError(
                "The persisted pre-write forecast differs from its approved slice."
            )

    def missing_metrics(
        self, facts: tuple[FinancialFact, ...], *, main_capture_id: UUID
    ) -> frozenset[str]:
        """Verify the qualified originals and return every unfilled required metric."""
        metrics = frozenset(fact.metric_code for fact in facts)
        if (
            not facts
            or len(metrics) != len(facts)
            or not metrics <= self.required_metrics
            or any(
                fact.asset_code != self.asset_code or fact.period_end != self.period_end
                for fact in facts
            )
            or forecast_digest(facts) != self.facts_sha256
        ):
            raise DataValidationError("Financial facts differ from the frozen native forecast.")
        for fact in facts:
            evidence = fact.decision_evidence
            if evidence is None or evidence.source_time_witness_v3 is None:
                raise DataValidationError(
                    "Native batch financial rows require a verified C2 witness."
                )
            row = evidence.source_time_witness_v3.financial_row
            if (
                row.artifact_reference.capture_id == main_capture_id
                and row.notice_date != self.main_notice
            ):
                raise DataValidationError("The native Main notice differs from the frozen slice.")
        return self.required_metrics - metrics

    def advance(
        self, run: SyncRun, *, stored: int, missing: frozenset[str], at: datetime
    ) -> SyncRun:
        """Count securities and stored facts separately; carry any real gap through completion."""
        failed = run.failed + int(bool(missing))
        finished = self.ordinal + 1 == run.requested
        fetched = 2 if self.acquisition_run_id is None else 0
        settle_native_batch(run, self.ordinal, stored=stored, fetched=fetched, at=at, error="")
        return replace(
            run,
            status=SyncRunStatus.STORED if finished else SyncRunStatus.FETCHING,
            outcome="success" if finished and not failed else "partial",
            fetched=run.fetched + fetched,
            validated=run.validated + stored,
            succeeded=run.succeeded + int(not missing),
            failed=failed,
            stored=run.stored + stored,
            finished_at=at if finished else None,
            error_code="FINANCIAL_NATIVE_METRICS_MISSING" if failed else "",
        )


def reserve_native_batch(
    run: SyncRun, ordinal: int, *, period_end: date, selected_count: int
) -> None:
    """Claim the physical pair once while the caller holds the workflow row lock."""
    batch_id = uuid5(UUID(run.run_id), f"financial-native:{ordinal}")
    key = f"native-financial-capture:{batch_id}"
    batches = SyncBatchRepository()
    if batches.get_by_idempotency_key(key) is not None:
        raise DataValidationError(
            "The native financial pair has already been claimed.",
            code="financial_native_pair_already_claimed",
        )
    batch = SyncBatch(
        batch_id=str(batch_id),
        run_id=run.run_id,
        dataset_key=run.dataset_key,
        provider_name=run.provider_name,
        idempotency_key=key,
        requested=selected_count,
        window_start=period_end,
        window_end=period_end,
        state=SyncItemState.RUNNING,
    )
    if batches.save(batch) != batch:
        raise DataValidationError("The persisted native financial capture claim changed.")


def settle_native_batch(
    run: SyncRun, ordinal: int, *, stored: int, fetched: int, at: datetime, error: str
) -> None:
    """Finish the selected field batch with the actual retained originals and stored rows."""
    batch_id = uuid5(UUID(run.run_id), f"financial-native:{ordinal}")
    batches = SyncBatchRepository()
    batch = batches.get_by_idempotency_key(f"native-financial-capture:{batch_id}")
    if (
        batch is None
        or batch.run_id != run.run_id
        or batch.state != SyncItemState.RUNNING
        or (not error and batch.requested != stored)
    ):
        raise DataValidationError(
            "The native financial capture claim is missing or has already settled."
        )
    final = replace(
        batch,
        state=SyncItemState.FAILED if error else SyncItemState.SUCCEEDED,
        stored=stored,
        validated=stored,
        fetched=fetched,
        succeeded=stored,
        failed=batch.requested - stored,
        finished_at=at,
        error_code=error,
    )
    if batches.save(final) != final:
        raise DataValidationError("The native financial capture settlement changed.")
