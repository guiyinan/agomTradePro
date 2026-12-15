"""Transfer a completed isolated rehearsal without installing foreign workflow rows."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityCheckpoint,
    FinancialCapacitySliceEvidence,
    FinancialCapacityWorkflowError,
    _canonical_sha256,
    _evidence_manifest_sha256,
    _manifest_sha256,
)
from apps.data_center.application.financial_capacity_ports import (
    FinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_codec import (
    _checkpoint_from_payload,
    _checkpoint_to_payload,
    _evidence_from_payload,
    _mapping,
    _sequence,
    _slice_from_payload,
)
from apps.data_center.infrastructure.financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from shared.release_rehearsal_file_io import read_regular_file

_SCHEMA = "financial.capacity-rehearsal-ledger.v1"
_LIMIT = 64 * 1024 * 1024


def _name(workflow_id: str) -> str:
    if not workflow_id or len(workflow_id) > 300 or any(char.isspace() for char in workflow_id):
        raise FinancialCapacityWorkflowError("invalid financial rehearsal identifier")
    return (
        "capacity-rehearsals/" + hashlib.sha256(workflow_id.encode("utf-8")).hexdigest() + ".json"
    )


def _validate(cp: FinancialCapacityCheckpoint) -> None:
    receipt = cp.capacity_receipt
    ceiling = cp.capacity_rehearsal_ceiling
    n = cp.manifest_count
    if (
        receipt is None
        or ceiling is None
        or cp.stage != "capacity_rehearsal"
        or cp.status != "success"
        or cp.run_id is None
        or not UUID(cp.run_id).int
        or cp.revision < 1
        or cp.binding.environment != "isolated"
        or cp.binding.execution_identity_sha256 is None
        or cp.error_codes
        or cp.finished_at is None
        or any(
            value is not None
            for value in (
                cp.in_flight_slice_index,
                cp.in_flight_claim_token,
                cp.in_flight_claim_expires_at,
                cp.blocked_reason,
                cp.qualification_ceiling,
                cp.governed_ceiling,
                cp.activation_intent,
                cp.publication_plan,
                cp.publication_hash,
                cp.scope_capacity_import_id,
                cp.scope_capacity_import_record_sha256,
            )
        )
        or not ceiling.approved
        or ceiling.binding != cp.binding
        or ceiling.manifest_sha256 != cp.manifest_sha256
        or ceiling.maximum_slices != n
        or ceiling.maximum_provider_requests != 2 * n
        or not ceiling.approved_at
        <= cp.started_at
        <= receipt.finished_at
        <= cp.finished_at
        < ceiling.expires_at
        or receipt.workflow_id != cp.workflow_id
        or receipt.approval_id != ceiling.approval_id
        or receipt.outcome != "success"
        or receipt.review_status != "pending_review"
        or receipt.stage != cp.stage
        or receipt.binding != cp.binding
        or receipt.started_at != cp.started_at
        or receipt.error_codes
        or receipt.duration_ms != int((receipt.finished_at - cp.started_at).total_seconds() * 1000)
        or receipt.source_revision_sha256 != cp.source_revision_sha256
        or cp.next_slice_index != n
        or n != len(cp.manifest)
        or cp.evidence_count != n
        or len(cp.evidence) != n
        or receipt.manifest_count != n
        or receipt.evidence_count != n
        or cp.total_provider_request_budget != 2 * n
        or receipt.total_provider_request_budget != 2 * n
        or receipt.provider_requests != cp.observed_provider_requests
        or receipt.reserved_provider_requests != cp.reserved_provider_requests
        or (receipt.requested, receipt.succeeded, receipt.failed)
        != (cp.requested, cp.succeeded, cp.failed)
        or cp.atomic_fact_write_count != n
        or receipt.atomic_fact_write_count != n
        or cp.raw_body_count != 2 * n
        or cp.raw_audit_count != 2 * n
        or receipt.raw_audit_count != 2 * n
        or cp.manifest_sha256 != receipt.manifest_sha256
        or cp.manifest_sha256 != _manifest_sha256(cp.manifest)
        or cp.evidence_sha256 != receipt.evidence_sha256
        or cp.evidence_sha256 != _evidence_manifest_sha256(cp.evidence)
    ):
        raise FinancialCapacityWorkflowError("financial rehearsal terminal state mismatch")
    codes = tuple(item.asset_code for item in cp.manifest)
    if tuple(sorted(set(codes))) != codes or _canonical_sha256(codes) != cp.active_universe_sha256:
        raise FinancialCapacityWorkflowError("financial rehearsal universe mismatch")
    captures: set[str] = set()
    audits: set[str] = set()
    typed = stored = 0
    for item, row in zip(cp.manifest, cp.evidence, strict=True):
        if (
            not isinstance(row, FinancialCapacitySliceEvidence)
            or item.asset_code != row.asset_code
            or item.announcement_date != row.announcement_date
        ):
            raise FinancialCapacityWorkflowError("financial rehearsal ordinal mismatch")
        captures.update((row.financial_capture_id, row.source_time_capture_id))
        audits.update((row.financial_raw_audit_id, row.source_time_raw_audit_id))
        typed += row.typed_financial_evidence_count
        stored += row.stored
    if (
        len(captures) != 2 * n
        or len(audits) != 2 * n
        or not typed == cp.typed_evidence_count == receipt.typed_evidence_count
        or not stored == cp.stored == receipt.stored
    ):
        raise FinancialCapacityWorkflowError("financial rehearsal evidence mismatch")


def _encode(cp: FinancialCapacityCheckpoint) -> bytes:
    data = {
        "schema": _SCHEMA,
        "checkpoint": _checkpoint_to_payload(cp),
        "manifest": [
            {"asset_code": item.asset_code, "announcement_date": item.announcement_date.isoformat()}
            for item in cp.manifest
        ],
        "evidence": [row.to_dict() for row in cp.evidence],
    }
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _decode(raw: bytes, workflow_id: str) -> FinancialCapacityCheckpoint:
    try:
        data = _mapping(json.loads(raw), "rehearsal ledger")
        cp = replace(
            _checkpoint_from_payload(data["checkpoint"]),
            manifest=tuple(_slice_from_payload(v) for v in _sequence(data, "manifest")),
            evidence=tuple(_evidence_from_payload(v) for v in _sequence(data, "evidence")),
        )
        # Exact canonical round trip also rejects duplicate keys and unrecognised projections.
        if cp.workflow_id != workflow_id or _encode(cp) != raw:
            raise FinancialCapacityWorkflowError("financial rehearsal encoding mismatch")
        _validate(cp)
        return cp
    except (TypeError, ValueError, KeyError, RecursionError, OverflowError):
        raise FinancialCapacityWorkflowError("invalid financial rehearsal ledger") from None


class MountedFinancialRehearsalLedger:
    """Read one bounded canonical file. Only an independently approved hash can authorize it."""

    def __init__(self, root: Path | None = None) -> None:
        """Use the configured artifact store unless an isolated store was supplied."""
        self._root = root

    def load(self, workflow_id: str) -> tuple[str, FinancialCapacityCheckpoint]:
        """Recompute all ledger hashes before returning an immutable terminal snapshot."""
        root = self._root
        if root is None:
            config = resolve_financial_response_artifact_config()
            if config is None:
                raise FinancialCapacityWorkflowError("financial rehearsal store unavailable")
            root = config.root
        raw = read_regular_file(root, _name(workflow_id), _LIMIT)
        return hashlib.sha256(raw).hexdigest(), _decode(raw, workflow_id)


def export_rehearsal_ledger(
    repo: FinancialCapacityCheckpointRepository,
    checkpoint: FinancialCapacityCheckpoint,
    *,
    root: Path,
) -> tuple[Path, str]:
    """Read the exact source revision twice, create one new file and verify independent readback."""
    name = _name(checkpoint.workflow_id)
    if repo.get(checkpoint.workflow_id) != checkpoint:
        raise FinancialCapacityWorkflowError("financial rehearsal checkpoint changed")
    complete = replace(
        checkpoint,
        manifest=repo.stream_manifest(checkpoint.workflow_id),
        evidence=repo.stream_evidence(checkpoint.workflow_id),
    )
    _validate(complete)
    raw = _encode(complete)
    if len(raw) > _LIMIT or repo.get(checkpoint.workflow_id) != checkpoint:
        raise FinancialCapacityWorkflowError("financial rehearsal export invalid")
    decoded = _decode(raw, checkpoint.workflow_id)
    path = root / name
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise FinancialCapacityWorkflowError("financial rehearsal export root invalid")
    path.parent.mkdir(exist_ok=True)
    if path.parent.resolve(strict=True) != path.parent:
        raise FinancialCapacityWorkflowError("financial rehearsal export directory invalid")
    with path.open("xb") as stream:
        stream.write(raw)
    digest, reopened = MountedFinancialRehearsalLedger(root).load(checkpoint.workflow_id)
    if digest != hashlib.sha256(raw).hexdigest() or reopened != decoded:
        raise FinancialCapacityWorkflowError("financial rehearsal readback mismatch")
    return path, digest
