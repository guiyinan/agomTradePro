"""Reopen measured financial acquisitions in a fresh isolated trial after an issuer correction."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid5

from django.db import connection
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    FinancialCapacityCheckpoint,
    NativeFinancialCapacityEvidence,
    _canonical_sha256,
)
from apps.data_center.application.financial_e1_discovery_runner import (
    NATIVE_FINANCIAL_BATCH_TRIGGER,
)
from apps.data_center.application.financial_first_batch_identity import (
    CONTINUED_REPLAY_WORKFLOW,
    FIRST_BATCH_WORKFLOW,
    RECOVERY_WORKFLOW,
    REVIEWED_REPLAY_WORKFLOW,
    recovery_run_id,
    reviewed_replay_run_id,
)
from apps.data_center.domain.control_plane import SyncRun, SyncRunStatus
from apps.data_center.domain.entities import RawAudit
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_first_batch_recovery import (
    RetainedFirstPair,
    _pin_endpoint,
    _reject,
    sealed_first_pair,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    NativeBatchInputs,
    NativeBatchMember,
)
from apps.data_center.infrastructure.financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    reference_from_audit,
)
from apps.data_center.infrastructure.financial_response_body_store import FinancialResponseBodyStore
from apps.data_center.infrastructure.financial_retained_response import (
    read_retained_financial_response,
)
from apps.data_center.infrastructure.models import (
    FinancialCapacityGovernanceRecordModel,
    FinancialCapacityOwnerApprovalEventModel,
    FinancialFactModel,
    FinancialPublicationCapacityWorkflowModel,
    RawAuditModel,
    SyncBatchModel,
    SyncRunModel,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository

ISSUER_MISMATCH = "financial_native_issuer_value_mismatch"
READBACK_FAILED = "FINANCIAL_E1_WRITE_READBACK_FAILED"
HistoryReader = Callable[[UUID | None, bool], tuple[Mapping[str, object], str]]


@dataclass(frozen=True, slots=True)
class ReviewedAcquisition:
    """Exact capture identities for one previously collected Main and Balance pair."""

    run_id: UUID
    originals: dict[str, dict[str, object]]

    def open(
        self, member: NativeBatchMember, binding: FinancialCapacityBinding, source: UUID
    ) -> RetainedFirstPair:
        """Decrypt both original bodies and match them to the still-approved acquisition."""
        cfg = resolve_financial_response_artifact_config(environment="production")
        if cfg is None:
            raise _reject("original financial response store unavailable")
        store = FinancialResponseBodyStore(
            cfg.root,
            encryption_key=cfg.encryption_key,
            encryption_key_ref=cfg.encryption_key_ref,
            encryption_key_version=cfg.encryption_key_version,
            max_body_bytes=cfg.max_body_bytes,
        )
        plan = member.plan.discovery_plan
        roles = []
        for request in (plan.main_request, plan.balance_request):
            pin = self.originals[request.endpoint]
            response = read_retained_financial_response(
                request,
                UUID(str(pin["capture_id"])),
                str(pin["raw_audit_sha256"]),
                binding.provider_id,
                store,
            )
            audit = response.retention.audit
            if (
                audit.run_id != str(self.run_id)
                or audit.ingested_run_id != audit.run_id
                or (
                    _pin_endpoint(
                        audit, binding, endpoint=request.endpoint, dataset_key=request.dataset_key
                    )
                    != pin
                )
            ):
                raise _reject("original financial acquisition changed")
            roles.append(response)
        return RetainedFirstPair({"run_id": str(self.run_id)}, roles[0], roles[1], source)


@dataclass(frozen=True, slots=True)
class ReviewedReplay:
    """Sealed source ledgers and the ordered prefix the isolated writer can reopen."""

    record: dict[str, object]
    pairs: tuple[ReviewedAcquisition, ...]


def reviewed_workflow_for(source: UUID) -> str:
    """Select the separate continuation checkpoint when the reviewed writer is the source."""
    if FinancialPublicationCapacityWorkflowModel.objects.filter(
        workflow_id=REVIEWED_REPLAY_WORKFLOW, checkpoint__run_id=str(source)
    ).exists():
        return CONTINUED_REPLAY_WORKFLOW
    return REVIEWED_REPLAY_WORKFLOW


def _checkpoint(workflow: str) -> FinancialCapacityCheckpoint:
    if (
        not FinancialPublicationCapacityWorkflowModel.objects.select_for_update()
        .filter(workflow_id=workflow)
        .exists()
    ):
        raise _reject("missing financial checkpoint")
    cp = DjangoFinancialCapacityCheckpointRepository().get(workflow)
    if cp is None:
        raise _reject("financial checkpoint unavailable")
    return cp


def _check_correction(old: NativeBatchInputs, new: NativeBatchInputs, ordinal: int) -> None:
    if (
        old.operator,
        old.workflow_id,
        old.manifest_sha256,
        old.scope_import_id,
        old.required_metrics,
    ) != (
        new.operator,
        new.workflow_id,
        new.manifest_sha256,
        new.scope_import_id,
        new.required_metrics,
    ):
        raise _reject("original financial selection")
    for index, (before, after) in enumerate(zip(old.members, new.members, strict=True)):
        if index != ordinal:
            if before != after:
                raise _reject("issuer other than the failed ordinal changed")
            continue
        old_plan = before.plan.discovery_plan
        new_plan = after.plan.discovery_plan
        expected_plan = replace(
            before.plan,
            discovery_plan=replace(
                old_plan, qualification_identities=new_plan.qualification_identities
            ),
            plan_file_sha256=after.plan.plan_file_sha256,
        )
        if (
            before.item != after.item
            or before.issuer_sha256 != after.issuer_sha256
            or expected_plan != after.plan
            or not after.fields
            or not after.fields.keys() <= before.fields.keys()
            or before.fields == after.fields
            or set(new_plan.qualification_identities)
            != {f.qualification for f in after.fields.values()}
        ):
            raise _reject("issuer correction changes source or selected asset")
        for metric, current in after.fields.items():
            previous = before.fields[metric]
            if replace(previous, value=current.value) != current or (
                current.comparison == "printed"
                and previous.value.as_tuple().exponent != current.value.as_tuple().exponent
            ):
                raise _reject("issuer qualification, unit or printed precision changed")


def _history_record(
    cp: FinancialCapacityCheckpoint, owner: Mapping[str, object]
) -> dict[str, object]:
    return {
        "run_id": cp.run_id,
        "candidate_sha": cp.binding.candidate_sha,
        "scope_sha256": owner["scope_sha256"],
        "owner_event_sha256": cp.source_revision_sha256,
        "checkpoint_revision": cp.revision,
        "failure_reason": cp.blocked_reason,
        "physical_requests": cp.observed_provider_requests,
    }


def _source_pairs(
    cp: FinancialCapacityCheckpoint,
    inputs: NativeBatchInputs,
    binding: FinancialCapacityBinding,
    started: datetime,
    finished: datetime,
    expires: datetime,
    inherited: tuple[ReviewedAcquisition, ...],
) -> tuple[ReviewedAcquisition, ...]:
    if cp.run_id is None:
        raise _reject("source run missing")
    acquired = UUID(cp.run_id)
    prefix = inputs.members[: cp.next_slice_index + 1]
    fresh = prefix[len(inherited) :]
    raw_ids = list(
        RawAuditModel.objects.select_for_update()
        .filter(run_id=acquired)
        .values_list("pk", flat=True)[: 2 * len(prefix) + 1]
    )
    if len(raw_ids) != 2 * len(fresh):
        raise _reject("source acquisition count")
    member_by_asset = {m.item.asset_code: m for m in fresh}
    by_asset: dict[str, dict[str, dict[str, object]]] = {}
    repository = RawAuditRepository()
    for pk in raw_ids:
        audit = repository.get_by_id(str(pk))
        if audit is None or audit.run_id != str(acquired) or audit.ingested_run_id != audit.run_id:
            raise _reject("source audit run")
        ref = reference_from_audit(audit)
        member = member_by_asset.get(ref.evidence.request_scope.asset_code)
        if (
            member is None
            or not started <= ref.evidence.response_completed_at <= finished
            or ref.evidence.response_completed_at >= expires
        ):
            raise _reject("source asset or acquisition time")
        plan = member.plan.discovery_plan
        endpoint = audit.request_params.get("endpoint")
        if (
            endpoint not in (plan.main_request.endpoint, plan.balance_request.endpoint)
            or plan.period_end not in ref.evidence.response_scope.period_ends
        ):
            raise _reject("source endpoint or period")
        pins = by_asset.setdefault(member.item.asset_code, {})
        if not isinstance(endpoint, str) or endpoint in pins:
            raise _reject("duplicate source endpoint")
        pins[endpoint] = _pin_endpoint(
            audit, binding, endpoint=endpoint, dataset_key=plan.main_request.dataset_key
        )
    pairs = list(inherited)
    for member in fresh:
        plan = member.plan.discovery_plan
        source_pins = by_asset.get(member.item.asset_code, {})
        if set(source_pins) != {plan.main_request.endpoint, plan.balance_request.endpoint}:
            raise _reject("incomplete prior financial pair")
        pairs.append(ReviewedAcquisition(acquired, source_pins))
    return tuple(pairs)


def sealed_reviewed_replay(
    source: UUID,
    new: NativeBatchInputs,
    binding: FinancialCapacityBinding,
    previous_path: Path,
    owner_name: str,
    owner_id: int,
    read_history: HistoryReader,
) -> ReviewedReplay:
    """Authenticate the signed inputs and every settled acquisition up to the failed ordinal."""
    if (
        binding.environment != "isolated"
        or not connection.in_atomic_block
        or not previous_path.is_absolute()
    ):
        raise _reject("fresh isolated trial and original index required")
    parent = _checkpoint(FIRST_BATCH_WORKFLOW)
    child = _checkpoint(RECOVERY_WORKFLOW)
    if parent.run_id is None or child.run_id != str(recovery_run_id(UUID(parent.run_id))):
        raise _reject("original two-run chain")
    parent_id = UUID(parent.run_id)
    issuer_run = recovery_run_id(parent_id)
    continued = source != issuer_run
    if continued:
        if source != reviewed_replay_run_id(issuer_run):
            raise _reject("unknown source for reviewed financial replay")
        child = _checkpoint(REVIEWED_REPLAY_WORKFLOW)
    first_owner, first_digest = read_history(None, False)
    last_owner, last_digest = read_history(issuer_run if continued else parent_id, continued)
    old = NativeBatchInputs.load(
        previous_path, str(last_owner.get("inputs_sha256")), allow_pending_import=True
    )
    failure = child.next_slice_index
    reason = READBACK_FAILED if continued else ISSUER_MISMATCH
    if (
        child.run_id != str(source)
        or old.candidate_sha != child.binding.candidate_sha
        or old.scope_sha256() != last_owner.get("scope_sha256")
        or old.candidate_sha == new.candidate_sha
        or child.source_revision_sha256 != last_digest
        or child.binding.environment != "isolated"
        or child.binding.isolation_attestation_sha256 == binding.isolation_attestation_sha256
        or replace(
            child.binding,
            candidate_sha=binding.candidate_sha,
            isolation_attestation_sha256=binding.isolation_attestation_sha256,
        )
        != binding
        or last_owner.get("binding") != child.binding.to_dict()
        or child.stage != "reviewed_batch"
        or any(
            r.get("owner_id") != owner_id or r.get("owner_name") != owner_name
            for r in (first_owner, last_owner)
        )
        or child.status != "failed"
        or child.blocked_reason != reason
        or not 1 <= failure < len(new.members)
        or child.in_flight_slice_index != failure
        or child.evidence_count != child.atomic_fact_write_count
        or child.evidence_count != failure
        or child.reserved_provider_requests != child.observed_provider_requests
        or FinancialFactModel.objects.filter(
            ingested_run_id__in=(parent_id, issuer_run, source)
        ).exists()
    ):
        raise _reject("terminated issuer review, original Owner or clean trial database")
    if continued:
        same_inputs = replace(new, candidate_sha=old.candidate_sha, sha256=old.sha256)
        if same_inputs != old or same_inputs.scope_sha256() != old.scope_sha256():
            raise _reject("reviewed financial inputs changed beyond the candidate")
        prior = sealed_reviewed_replay(
            issuer_run,
            old,
            child.binding,
            Path(str(last_owner.get("previous_inputs_path"))),
            owner_name,
            owner_id,
            read_history,
        )
        if prior.record != last_owner.get("retained_source_set"):
            raise _reject("changed signed acquisition history")
        inherited = prior.pairs
        metadata = dict(prior.record)
        histories = metadata.get("runs")
        if not isinstance(histories, list) or len(inherited) != 5 or failure != 7:
            raise _reject("unexpected measured financial prefix")
    else:
        _check_correction(old, new, failure)
        first = sealed_first_pair(parent_id, old, binding, first_owner, first_digest)
        if first.source != last_owner.get("retained_source"):
            raise _reject("original retained first pair")
        pins = {
            r.request.endpoint: _pin_endpoint(
                r.retention.audit,
                binding,
                endpoint=r.request.endpoint,
                dataset_key=r.request.dataset_key,
            )
            for r in (first.main, first.balance)
        }
        inherited = (ReviewedAcquisition(parent_id, pins),)
        changed = old.members[failure]
        metadata = {
            "changed_ordinal": failure,
            "previous_plan_sha256": changed.plan.plan_file_sha256,
            "previous_fields": {
                k: {
                    "qualification": v.qualification,
                    "unit": v.unit,
                    "value": str(v.value),
                    "comparison": v.comparison,
                }
                for k, v in changed.fields.items()
            },
        }
        histories = [_history_record(parent, first_owner)]
    if child.observed_provider_requests != 2 * (failure + 1 - len(inherited)):
        raise _reject("unsettled financial source requests")
    repo = DjangoFinancialCapacityCheckpointRepository()
    if repo.stream_manifest(child.workflow_id) != tuple(m.item for m in old.members):
        raise _reject("failed run manifest differs from the signed issuers")
    run = SyncRunModel.objects.select_for_update().get(run_id=source).to_domain()
    event = FinancialCapacityOwnerApprovalEventModel.objects.get(
        record_sha256=last_digest, approved_by=owner_name
    )
    batches = {
        b.batch_id: b for b in SyncBatchModel.objects.select_for_update().filter(run_id=source)
    }
    if (
        run.status != SyncRunStatus.FAILED
        or run.outcome != "partial"
        or run.finished_at is None
        or run.error_code != reason
        or run.trigger != NATIVE_FINANCIAL_BATCH_TRIGGER
        or run.contract_version != "financial.native-batch.v1"
        or run.config_snapshot_hash != old.sha256
        or run.started_at != child.started_at
        or run.started_at < event.approved_at
        or run.fetched != child.observed_provider_requests
        or run.stored != child.stored
        or run.published
        or run.provider_name != binding.provider_name
        or run.dataset_key != old.members[0].plan.discovery_plan.main_request.dataset_key
        or run.requested != len(new.members)
        or run.succeeded + run.failed != failure + 1
        or len(batches) != failure + 1
        or child.stored != sum(len(m.fields) for m in old.members[:failure])
    ):
        raise _reject("failed source run state")
    pairs = _source_pairs(
        child,
        old,
        binding,
        run.started_at,
        run.finished_at,
        datetime.fromisoformat(str(last_owner["expires_at"])),
        inherited,
    )
    ledger = repo.stream_evidence(child.workflow_id)
    if len(ledger) != failure:
        raise _reject("prior financial evidence length")
    docs = []
    for i, (member, pair) in enumerate(zip(old.members[: failure + 1], pairs, strict=True)):
        batch = batches.get(uuid5(source, f"financial-native:{i}"))
        if (
            batch is None
            or batch.requested != len(member.fields)
            or batch.fetched != (0 if i < len(inherited) else 2)
            or batch.stored != (0 if i == failure else len(member.fields))
            or batch.error_code != (reason if i == failure else "")
            or batch.state != ("failed" if i == failure else "succeeded")
        ):
            raise _reject("source ordinal settlement")
        if i < failure:
            entry = ledger[i]
            if (
                not isinstance(entry, NativeFinancialCapacityEvidence)
                or entry.manifest_ordinal != i
                or entry.asset_code != member.item.asset_code
                or entry.plan_sha256 != member.plan.plan_file_sha256
            ):
                raise _reject("source ordinal evidence")
            plan = member.plan.discovery_plan
            for req, endpoint in (
                (plan.main_request, entry.main),
                (plan.balance_request, entry.balance),
            ):
                if any(
                    pair.originals[req.endpoint].get(k) != v for k, v in endpoint.to_dict().items()
                ):
                    raise _reject("source ordinal original differs from sealed evidence")
        pair.open(member, binding, source)
        docs.append(
            {
                "ordinal": i,
                "asset_code": member.item.asset_code,
                "acquisition_run_id": str(pair.run_id),
                "originals": pair.originals,
            }
        )
    metadata.update(runs=[*histories, _history_record(child, last_owner)], pairs=docs)
    return ReviewedReplay(metadata, pairs)


def validate_reviewed_write(
    *,
    latest: UUID,
    acquisition: UUID,
    run: SyncRun,
    ordinal: int,
    main: RawAudit,
    balance: RawAudit,
) -> None:
    """Lock the active Owner claim and recheck both historical captures at the fact-write boundary."""
    if not connection.in_atomic_block or str(reviewed_replay_run_id(latest)) != run.run_id:
        raise _reject("writer transaction or reviewed run identity")
    slot = reviewed_workflow_for(latest)
    cp = _checkpoint(slot)
    current = (
        FinancialCapacityGovernanceRecordModel.objects.select_for_update(of=("self",))
        .filter(approval_id=slot + ":isolated", revocation__isnull=True)
        .first()
    )
    if current is None or not isinstance(current.record, dict):
        raise _reject("active replay approval")
    receipt = current.record
    event = FinancialCapacityOwnerApprovalEventModel.objects.get(governance_record=current)
    descriptor = receipt.get("retained_source_set")
    if (
        cp.binding.environment != "isolated"
        or cp.run_id != run.run_id
        or cp.status != "running"
        or cp.stage != "reviewed_batch"
        or not cp.in_flight_claim_token
        or cp.in_flight_slice_index != ordinal
        or cp.next_slice_index != ordinal
        or cp.in_flight_claim_expires_at is None
        or cp.in_flight_claim_expires_at <= timezone.now()
        or cp.slice_request_count(ordinal) != 0
        or receipt.get("binding") != cp.binding.to_dict()
        or receipt.get("inputs_sha256") != run.config_snapshot_hash
        or receipt.get("maximum_physical_attempts") != cp.total_provider_request_budget
        or receipt.get("reviewed_source_run_id") != str(latest)
        or _canonical_sha256(receipt) != cp.source_revision_sha256
        or event.record_sha256 != cp.source_revision_sha256
        or event.approval_receipt_sha256 != receipt.get("scope_sha256")
        or event.approved_by != current.created_by
        or datetime.fromisoformat(str(receipt.get("expires_at"))) <= timezone.now()
        or not isinstance(descriptor, dict)
    ):
        raise _reject("current reviewed claim")
    histories = descriptor.get("runs")
    pins = descriptor.get("pairs")
    slots = [FIRST_BATCH_WORKFLOW, RECOVERY_WORKFLOW]
    if slot == CONTINUED_REPLAY_WORKFLOW:
        slots.append(REVIEWED_REPLAY_WORKFLOW)
    if (
        not isinstance(histories, list)
        or len(histories) != len(slots)
        or not isinstance(pins, list)
        or not 0 <= ordinal < len(pins)
    ):
        raise _reject("reviewed original set")
    for slot, old in zip(slots, histories, strict=True):
        historical = _checkpoint(slot)
        obj = (
            FinancialCapacityOwnerApprovalEventModel.objects.select_for_update(of=("self",))
            .filter(
                governance_record__approval_id=slot + ":isolated",
                governance_record__revocation__isnull=True,
                approved_by=event.approved_by,
                record_sha256=historical.source_revision_sha256,
            )
            .first()
        )
        if (
            not isinstance(old, dict)
            or obj is None
            or not isinstance(obj.governance_record.record, dict)
            or historical.status != "failed"
            or _canonical_sha256(obj.governance_record.record) != obj.record_sha256
            or _history_record(historical, obj.governance_record.record) != old
        ):
            raise _reject("source Owner or checkpoint changed")
    source = pins[ordinal]
    if (
        not isinstance(source, dict)
        or source.get("ordinal") != ordinal
        or source.get("acquisition_run_id") != str(acquisition)
    ):
        raise _reject("ordinal belongs to another acquisition")
    originals = source.get("originals")
    if not isinstance(originals, dict):
        raise _reject("missing original pair")
    for audit in (main, balance):
        endpoint = audit.request_params.get("endpoint")
        if (
            not isinstance(endpoint, str)
            or not audit.raw_audit_id
            or audit.run_id != str(acquisition)
            or audit.ingested_run_id != audit.run_id
        ):
            raise _reject("wrong source audit")
        locked = (
            RawAuditModel.objects.select_for_update().filter(pk=int(audit.raw_audit_id)).first()
        )
        if (
            locked is None
            or RawAuditRepository().get_by_id(audit.raw_audit_id) != audit
            or reference_from_audit(audit).evidence.request_scope.asset_code
            != source.get("asset_code")
            or _pin_endpoint(audit, cp.binding, endpoint=endpoint, dataset_key=run.dataset_key)
            != originals.get(endpoint)
        ):
            raise _reject("original audit, capture or egress changed")
