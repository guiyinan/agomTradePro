"""Reconcile the immutable prefix of a failed first-ten production capture."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from uuid import UUID

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    FinancialCapacityCheckpoint,
    FinancialPublicationSlice,
    NativeFinancialCapacityEvidence,
    _canonical_sha256,
    _manifest_sha256,
)
from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
)
from apps.data_center.application.financial_first_batch_identity import production_attempt_workflow
from apps.data_center.infrastructure.financial_capacity_checkpoint_codec import (
    _binding_from_payload,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_e1_discovery_runtime import (
    build_financial_e1_preflight_loader,
)
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    first_batch_scope,
    trial_comparison,
    verify_trial,
    verify_trial_fields,
)
from apps.data_center.infrastructure.financial_first_batch_recovery import _pin_endpoint
from apps.data_center.infrastructure.financial_first_batch_replay import (
    _same_reviewed_replay_inputs,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    NativeBatchInputs,
    NativeBatchMember,
)
from apps.data_center.infrastructure.financial_native_batch_readback import (
    read_native_slice,
    verify_native_keys,
)
from apps.data_center.infrastructure.financial_native_capacity_publication import (
    _native_audits,
    verify_native_cursor,
)
from apps.data_center.infrastructure.financial_native_capacity_runtime import ReusedFinancialSlice
from apps.data_center.infrastructure.financial_native_fact_runtime import (
    FinancialNativeFactRuntime,
    pinned_source_repository,
)
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    reference_from_audit,
)
from apps.data_center.infrastructure.models import FinancialFactModel, SyncRunModel
from apps.data_center.infrastructure.publication_models import CanonicalPublicationModel
from core.exceptions import DataValidationError

HistoryReader = Callable[[int], tuple[Mapping[str, object], str]]


def pending_inputs(
    inputs: NativeBatchInputs, prefix: tuple[ReusedFinancialSlice, ...]
) -> NativeBatchInputs:
    """Keep the original index pin and project only uncommitted ordinals into the writer."""
    if not prefix:
        return inputs
    remaining = inputs.members[len(prefix) :]
    if not remaining or tuple(m.item.asset_code for m in inputs.members[: len(prefix)]) != tuple(
        s.evidence.asset_code for s in prefix
    ):
        raise DataValidationError("The reused financial slices are not an exact manifest prefix.")
    return replace(
        inputs,
        members=remaining,
        manifest_sha256=_manifest_sha256(tuple(m.item for m in remaining)),
    )


def check_disclosures(
    actual: list[dict[str, str]],
    prior: tuple[dict[str, str], ...],
    current: tuple[dict[str, str], ...],
) -> None:
    """A renewed qualification may change its identity, never the disclosure it qualifies."""
    if (
        len(actual) != len(current)
        or len(prior) != len(current)
        or any(
            trial_comparison(row) != trial_comparison(new)
            or trial_comparison(row)
            != trial_comparison({**old, "qualification": new["qualification"]})
            for row, old, new in zip(actual, prior, current, strict=True)
        )
    ):
        raise DataValidationError("A retained financial disclosure differs from its signed trials.")


def _trial(
    record: Mapping[str, object], inputs: NativeBatchInputs, binding: FinancialCapacityBinding
) -> tuple[tuple[dict[str, str], ...], ...]:
    receipt = record.get("trial")
    if (
        not isinstance(receipt, dict)
        or record.get("scope_sha256") != first_batch_scope(inputs)
        or record.get("binding") != binding.to_dict()
        or inputs.candidate_sha != binding.candidate_sha
        or binding.environment != "production"
        or not record.get("release_manifest_sha256")
        or not record.get("isolated_receipt_sha256")
        or record.get("maximum_securities") != len(inputs.members)
    ):
        raise DataValidationError("Incomplete financial Owner lineage.")
    return verify_trial(receipt, inputs=inputs, binding=binding.to_dict())


def _verify_failed_run(
    cp: FinancialCapacityCheckpoint,
    inputs: NativeBatchInputs,
    digest: str,
    binding: FinancialCapacityBinding,
) -> UUID:
    if (
        not cp.run_id
        or cp.status != "failed"
        or cp.stage != "reviewed_batch"
        or cp.finished_at is None
        or cp.binding != binding
        or cp.source_revision_sha256 != digest
        or cp.manifest_sha256 != inputs.manifest_sha256
        or cp.manifest_count != len(inputs.members)
        or cp.total_provider_request_budget != 2 * len(inputs.members)
        or cp.next_slice_index != cp.evidence_count
        or cp.raw_audit_count != 2 * cp.evidence_count
        or cp.raw_body_count != cp.raw_audit_count
        or cp.atomic_fact_write_count != cp.evidence_count
        or cp.evidence_count >= cp.manifest_count
        or cp.requested != cp.evidence_count + 1
        or cp.observed_provider_requests != 2 * cp.evidence_count
        or cp.reserved_provider_requests != cp.observed_provider_requests + 2
        or "financial_capacity_actual_request_count_unknown" in cp.error_codes
        or CanonicalPublicationModel.objects.filter(run_id=cp.run_id).exists()
    ):
        raise DataValidationError(
            "The prior financial attempt lacks an unambiguous failed checkpoint."
        )
    run_id = UUID(cp.run_id)
    run = SyncRunModel.objects.select_for_update().filter(run_id=run_id).first()
    if (
        run is None
        or run.status != "failed"
        or run.finished_at is None
        or run.outcome != ("partial" if cp.stored else "failed")
        or run.error_code != cp.blocked_reason
        or run.started_at != cp.started_at
        or run.published
        or run.trigger != NATIVE_FINANCIAL_BATCH_TRIGGER
        or run.dataset_key != "equity.financial.fact"
        or run.provider_name != binding.provider_name
        or run.contract_version != "financial.native-batch.v1"
        or run.config_snapshot_hash != inputs.sha256
        or run.requested != cp.manifest_count
        or run.stored != cp.stored
        or run.fetched != cp.observed_provider_requests
        or run.failed != cp.failed
        or run.succeeded != cp.succeeded
        or run.stored != FinancialFactModel.objects.filter(ingested_run_id=run_id).count()
    ):
        raise DataValidationError(
            "The prior financial writer does not reconcile with its checkpoint."
        )
    return run_id


def _original_rows(
    item: NativeFinancialCapacityEvidence,
    member: NativeBatchMember,
    original: NativeBatchMember,
    started_at: datetime,
    finished_at: datetime,
    binding: FinancialCapacityBinding,
    run_id: UUID,
    runtime: FinancialNativeFactRuntime,
    prior: tuple[dict[str, str], ...],
    current: tuple[dict[str, str], ...],
    publication_run: UUID | None,
    scope: str,
) -> ReusedFinancialSlice:
    plan = member.plan.discovery_plan
    _native_audits(item, member, binding, run_id)
    originals: dict[str, dict[str, object]] = {}
    completed: dict[str, datetime] = {}
    for request, receipt in ((plan.main_request, item.main), (plan.balance_request, item.balance)):
        audit = runtime.audits.get_by_id(receipt.raw_audit_id)
        if audit is None:
            raise DataValidationError("Missing original financial audit.")
        pin = _pin_endpoint(
            audit, binding, endpoint=request.endpoint, dataset_key=request.dataset_key
        )
        if any(pin.get(k) != v for k, v in receipt.to_dict().items()):
            raise DataValidationError(
                "The financial acquisition differs from its endpoint receipt."
            )
        ref = reference_from_audit(audit)
        runtime.artifacts.read(ref)
        completed[request.endpoint] = ref.evidence.response_completed_at
        if not started_at <= completed[request.endpoint] <= finished_at:
            raise DataValidationError("The financial capture lies outside its writer lifetime.")
        originals[request.endpoint] = pin
    loader = build_financial_e1_preflight_loader(capture_repository=runtime.captures)
    historical = loader.load_source_selection(
        original.plan.discovery_plan, known_at=max(completed.values())
    )
    original.check_qualifications(historical.qualifications)
    prepared, repository = pinned_source_repository(runtime, loader, member.plan)
    previous = {q.contract.metric_code: q for q in historical.qualifications}
    for current_source in prepared.qualifications:
        old_source = previous[current_source.contract.metric_code]
        at = completed[old_source.endpoint]
        if (
            old_source.endpoint != current_source.endpoint
            or old_source.contract != current_source.contract
            or old_source.effective_from > at
            or (old_source.effective_until is not None and at >= old_source.effective_until)
        ):
            raise DataValidationError(
                "The historical financial source does not qualify the same response."
            )
    member.check_qualifications(prepared.qualifications)
    rows = read_native_slice(
        asset_code=item.asset_code,
        period_end=plan.period_end,
        run_id=run_id,
        qualifications=prepared.qualifications,
        forecast_sha256=item.forecast_sha256,
        repository=repository,
    )
    verify_native_keys(member, rows, run_id, publication_run=publication_run, scope=scope)
    endpoints = {
        request.endpoint: (ref.capture_id, ref.raw_audit_id, ref.body_sha256)
        for request, ref in ((plan.main_request, item.main), (plan.balance_request, item.balance))
    }
    check_disclosures(verify_trial_fields(member, rows, endpoints), prior, current)
    return ReusedFinancialSlice(run_id, item, rows, originals)


def continuation_record(
    history: list[dict[str, object]], prefix: tuple[ReusedFinancialSlice, ...]
) -> dict[str, object]:
    """Bind exact physical writers, Owner and ledger digests, original PKs and field evidence."""
    return {
        "history": list(history),
        "slices": [
            {
                "asset_code": s.evidence.asset_code,
                "writer_run_id": str(s.run_id),
                "ordinal": s.evidence.manifest_ordinal,
                "originals": s.originals,
                "fact_pks": [row["fact_pk"] for row in s.rows],
                "readback_sha256": _canonical_sha256(s.rows),
            }
            for s in prefix
        ],
    }


def verify_continuation(
    attempt: int,
    inputs: NativeBatchInputs,
    binding: FinancialCapacityBinding,
    record: Mapping[str, object],
    read_history: HistoryReader,
    *,
    publication_run: UUID | None = None,
) -> tuple[dict[str, object], tuple[ReusedFinancialSlice, ...]]:
    """Under Owner row locks, reopen every prior attempt and seal only complete writer slices."""
    checkpoints = DjangoFinancialCapacityCheckpointRepository()
    expected = _trial(record, inputs, binding)
    guard = preflight_django_financial_e1_actor_simulated_account(
        expected_actor=inputs.operator,
        simulated_account_id=inputs.members[0].plan.simulated_account_id,
    )
    prefix: tuple[ReusedFinancialSlice, ...] = ()
    history: list[dict[str, object]] = []
    runtime = FinancialNativeFactRuntime(environment="production")
    for number in range(1, attempt):
        prior, digest = read_history(number)
        workflow = production_attempt_workflow(number)
        old = NativeBatchInputs.load(
            Path(str(prior["inputs_path"])), str(prior["inputs_sha256"]), allow_pending_import=True
        )
        old_binding = _binding_from_payload(prior["binding"])
        fields = _trial(prior, old, old_binding)
        if (
            prior["owner_id"] != record["owner_id"]
            or prior["owner_name"] != record["owner_name"]
            or not _same_reviewed_replay_inputs(old, inputs)
            or replace(
                old_binding,
                candidate_sha=binding.candidate_sha,
                provider_identity_sha256=binding.provider_identity_sha256,
            )
            != binding
            or (
                old_binding.provider_identity_sha256 != binding.provider_identity_sha256
                and old_binding.provider_identity_sha256
                not in inputs.historical_provider_identity_sha256
            )
            or CanonicalPublicationModel.objects.filter(
                dataset_key="equity.financial.fact", publication_key=f"batch-{old.scope_sha256()}"
            ).exists()
        ):
            raise DataValidationError(
                "A production predecessor has a different Owner, scope or provider."
            )
        cp = checkpoints.get(workflow)
        entry: dict[str, object] = {"workflow_id": workflow, "owner_record_sha256": digest}
        if cp is None:
            superseded = prior.get("superseded_attempt")
            if (
                not history
                or not history[-1].get("run_id")
                or not isinstance(superseded, dict)
                or superseded.get("run_id") != history[-1]["run_id"]
                or superseded.get("owner_record_sha256") != history[-1]["owner_record_sha256"]
            ):
                raise DataValidationError(
                    "An unstarted approval does not bind the last failed run."
                )
            entry["unstarted"] = True
            history.append(entry)
            continue
        physical = pending_inputs(old, prefix)
        if (
            cp.finished_at is None
            or cp.workflow_id != workflow
            or cp.total_provider_request_budget != prior.get("maximum_physical_attempts")
            or (prefix and prior.get("continuation") != continuation_record(history, prefix))
            or checkpoints.stream_manifest(workflow) != tuple(m.item for m in physical.members)
        ):
            raise DataValidationError("The prior workflow has a different physical manifest.")
        run_id = _verify_failed_run(cp, physical, digest, old_binding)
        evidence = checkpoints.stream_evidence(workflow)
        stored = 0
        for ordinal, item in enumerate(evidence):
            guard.assert_current()
            index = len(prefix)
            original = physical.members[ordinal]
            if (
                not isinstance(item, NativeFinancialCapacityEvidence)
                or item.manifest_ordinal != ordinal
                or original.item
                != FinancialPublicationSlice(item.asset_code, item.announcement_date)
                or item.plan_sha256 != original.plan.plan_file_sha256
                or item.stored != len(original.fields)
                or item.missing_metrics
                != tuple(sorted(old.required_metrics - original.fields.keys()))
            ):
                raise DataValidationError("The predecessor financial evidence changed.")
            verify_native_cursor(run_id, ordinal, item)
            prefix += (
                _original_rows(
                    item,
                    inputs.members[index],
                    original,
                    cp.started_at,
                    cp.finished_at,
                    binding,
                    run_id,
                    runtime,
                    fields[index],
                    expected[index],
                    publication_run,
                    inputs.scope_sha256(),
                ),
            )
            stored += item.stored
        if stored != cp.stored:
            raise DataValidationError("Unreconciled financial facts remain in the failed writer.")
        entry.update(
            run_id=str(run_id),
            evidence_sha256=cp.evidence_sha256,
            physical_requests=cp.observed_provider_requests,
        )
        history.append(entry)
    guard.assert_current()
    return continuation_record(history, prefix), prefix
