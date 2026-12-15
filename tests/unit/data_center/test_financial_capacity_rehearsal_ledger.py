"""Verify an isolated rehearsal across independent stores with no copied workflow rows."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from apps.data_center.application import tasks
from apps.data_center.application.financial_capacity_governance import (
    parse_financial_capacity_governance_record,
)
from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityManifestSnapshot,
    FinancialCapacityWorkflowError,
    GovernedFinancialProductionCeiling,
    _canonical_sha256,
)
from apps.data_center.application.financial_capacity_ports import (
    InMemoryFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_codec import (
    _ceiling_to_payload,
    _checkpoint_from_payload,
    _checkpoint_to_payload,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from tests.unit.data_center import test_financial_publication_capacity_workflow as fixture

NOW = datetime(2026, 10, 8, tzinfo=UTC)
SOURCE = "isolated.full-rehearsal:16"
TARGET = "production.full:16"


class _Manifest(fixture._Manifest):
    def freeze(self, **kw):
        snap = super().freeze(**kw)
        return FinancialCapacityManifestSnapshot.build(
            slices=snap.slices,
            active_universe_sha256=_canonical_sha256([s.asset_code for s in snap.slices]),
            typed_source_snapshot_sha256=snap.typed_source_snapshot_sha256,
        )


def _rehearse(repo):
    binding = replace(fixture._binding(), execution_identity_sha256="e" * 64)
    manifest = _Manifest((fixture._slice(31), fixture._slice(32)))
    workflow = fixture._workflow(
        binding=fixture._RuntimeBinding(binding),
        manifest=manifest,
        runner=fixture._SliceRunner(),
        checkpoint_repository=repo,
    )
    workflow.start_capacity_rehearsal(
        workflow_id=SOURCE, candidate_sha=binding.candidate_sha, total_provider_request_budget=4
    )
    result = workflow.run_capacity_rehearsal(workflow_id=SOURCE)
    assert result.outcome == "success"
    return result.receipt, manifest


def _approval(receipt, digest):
    return GovernedFinancialProductionCeiling(
        approval_id="execution-approval",
        approved_by="production-owner",
        approved_at=NOW,
        approval_receipt_sha256="8" * 64,
        receipt_sha256=receipt.sha256,
        binding=receipt.binding.for_environment("production"),
        manifest_sha256=receipt.manifest_sha256,
        maximum_slices=2,
        maximum_provider_requests=4,
        expires_at=NOW + timedelta(hours=12),
        approved=True,
        rehearsal_ledger_sha256=digest,
    )


def _formal(root, receipt, manifest, digest):
    from apps.data_center.infrastructure.financial_capacity_rehearsal_ledger import (
        MountedFinancialRehearsalLedger,
    )

    runner = fixture._SliceRunner()
    approval = _approval(receipt, digest)
    raw = _ceiling_to_payload(approval)
    assert parse_financial_capacity_governance_record(stage="production", record=raw) == approval
    dest = InMemoryFinancialCapacityCheckpointRepository()
    flow = fixture._workflow(
        binding=fixture._RuntimeBinding(approval.binding),
        manifest=manifest,
        runner=runner,
        checkpoint_repository=dest,
        ceiling_source=fixture._CeilingSource(approval),
    )
    flow._rehearsal_ledger = MountedFinancialRehearsalLedger(root)
    return flow, dest, runner


def _start(flow, receipt):
    return flow.start_formal_publication(
        workflow_id=TARGET,
        candidate_sha=receipt.binding.candidate_sha,
        capacity_receipt=receipt,
        scope_capacity_import_id=fixture._VERIFIED_IMPORT_ID,
        scope_capacity_import_record_sha256=fixture._VERIFIED_IMPORT_RECORD_SHA256,
    )


def _export(tmp_path, repo):
    from apps.data_center.infrastructure.financial_capacity_rehearsal_ledger import (
        export_rehearsal_ledger,
    )

    receipt, manifest = _rehearse(repo)
    cp = repo.get(SOURCE)
    path, digest = export_rehearsal_ledger(repo, cp, root=tmp_path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    with pytest.raises(FileExistsError):
        export_rehearsal_ledger(repo, cp, root=tmp_path)
    return receipt, manifest, path, digest


@pytest.mark.django_db
def test_formal_start_uses_verified_ledger_without_copying_source_checkpoint(tmp_path, monkeypatch):
    receipt, manifest, path, digest = _export(
        tmp_path, DjangoFinancialCapacityCheckpointRepository()
    )
    flow, dest, runner = _formal(tmp_path, receipt, manifest, digest)
    assert dest.get(SOURCE) is None and flow.get_checkpoint(SOURCE) is None
    monkeypatch.setattr(tasks, "make_financial_publication_capacity_workflow", lambda **kw: flow)
    monkeypatch.setattr(tasks, "_preflight_data02_task_authority", lambda **kw: (object(), None))
    result = tasks.refresh_financial_publication_capacity_task.run(
        action="formal_start",
        workflow_id=TARGET,
        candidate_sha=receipt.binding.candidate_sha,
        capacity_rehearsal_workflow_id=SOURCE,
        scope_capacity_import_id=fixture._VERIFIED_IMPORT_ID,
    )
    checkpoint = dest.get(TARGET)
    assert checkpoint is not None and checkpoint.status == "running"
    assert checkpoint.capacity_receipt == receipt and dest.get(SOURCE) is None
    assert checkpoint.governed_ceiling.rehearsal_ledger_sha256 == digest
    assert (
        _checkpoint_from_payload(_checkpoint_to_payload(checkpoint)).governed_ceiling
        == checkpoint.governed_ceiling
    )
    assert not runner.calls and result["provider_requests"] == 0
    path.write_bytes(path.read_bytes() + b" ")
    blocked = flow.run_formal_publication(workflow_id=TARGET, max_slices=1)
    assert blocked.outcome == "blocked" and not runner.calls


@pytest.mark.parametrize(
    "defect",
    [
        "missing",
        "legacy_approval",
        "foreign_file",
        "extra_key",
        "duplicate_key",
        "empty",
        "reordered",
        "foreign_run",
        "mixed",
        "active",
        "duplicate_audit",
        "duplicate_capture",
        "wrong_universe",
        "bad_counter",
        "other_workflow",
        "absent_ceiling",
    ],
)
def test_transferred_ledger_fails_closed(tmp_path, defect):
    receipt, manifest, path, digest = _export(
        tmp_path, InMemoryFinancialCapacityCheckpointRepository()
    )
    payload = json.loads(path.read_bytes())
    cp = payload["checkpoint"]
    if defect == "missing":
        tmp_path = tmp_path / "missing"
    elif defect == "legacy_approval":
        digest = None
    elif defect == "foreign_file":
        digest = "b" * 64
    elif defect == "duplicate_key":
        path.write_bytes(b'{"schema":"duplicate",' + path.read_bytes()[1:])
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    else:
        if defect == "extra_key":
            payload["unsigned"] = True
        elif defect == "empty":
            payload["evidence"] = []
        elif defect == "reordered":
            payload["manifest"].reverse()
        elif defect == "foreign_run":
            cp["run_id"] = None
        elif defect == "mixed":
            cp["stage"] = "qualification"
        elif defect == "active":
            cp["in_flight_slice_index"] = 1
        elif defect == "duplicate_audit":
            payload["evidence"][1]["financial_raw_audit_id"] = payload["evidence"][0][
                "financial_raw_audit_id"
            ]
        elif defect == "duplicate_capture":
            payload["evidence"][1]["financial_capture_id"] = payload["evidence"][0][
                "source_time_capture_id"
            ]
        elif defect == "wrong_universe":
            cp["active_universe_sha256"] = "c" * 64
        elif defect == "bad_counter":
            cp["stored"] += 1
        elif defect == "other_workflow":
            cp["workflow_id"] = "another"
        elif defect == "absent_ceiling":
            cp["capacity_rehearsal_ceiling"] = None
        path.write_bytes(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        )
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    flow, dest, runner = _formal(tmp_path, receipt, manifest, digest)
    assert flow.get_rehearsal_checkpoint(SOURCE) is None
    assert _start(flow, receipt).outcome == "blocked"
    assert not runner.calls and dest.get(SOURCE) is None


def test_ledger_approval_does_not_authorize_first_ten(tmp_path):
    receipt, _, _, digest = _export(tmp_path, InMemoryFinancialCapacityCheckpointRepository())
    approval = _approval(receipt, digest)
    for bad in (True, "bad", "A" * 64):
        with pytest.raises(FinancialCapacityWorkflowError):
            replace(approval, rehearsal_ledger_sha256=bad)
    with pytest.raises(FinancialCapacityWorkflowError):
        replace(
            approval, batch_scope_sha256="8" * 64, maximum_slices=10, maximum_provider_requests=20
        )


@pytest.mark.django_db
@pytest.mark.parametrize("defect", ["none", "wrong_build", "expired", "revoked", "bad_database"])
def test_export_requires_isolated_identity_and_live_owner_event(tmp_path, monkeypatch, defect):
    from io import StringIO

    from django.core.management import call_command
    from django.core.management.base import CommandError

    from apps.data_center.management.commands import export_financial_capacity_rehearsal as command

    repo = DjangoFinancialCapacityCheckpointRepository()
    receipt, _ = _rehearse(repo)
    cp = repo.get(SOURCE)

    def preflight(**kw):
        assert (
            kw["expected_database_name"] == "isolated"
            and kw["expected_database_host"] == "isolated-host"
        )
        if defect == "bad_database":
            raise ValueError("wrong database")
        return receipt.binding.isolation_attestation_sha256

    monkeypatch.setattr(command, "preflight_financial_capacity_isolation", preflight)
    monkeypatch.setattr(
        command.DjangoFinancialScopeCapacityBindingSource,
        "snapshot",
        lambda *args, **kw: (
            replace(receipt.binding, candidate_sha="b" * 40)
            if defect == "wrong_build"
            else receipt.binding
        ),
    )
    monkeypatch.setattr(
        command.DjangoFinancialCapacityGovernanceSource,
        "get_capacity_rehearsal",
        lambda *args, **kw: None if defect == "revoked" else cp.capacity_rehearsal_ceiling,
    )
    monkeypatch.setattr(
        command.timezone, "now", lambda: NOW + timedelta(days=2) if defect == "expired" else NOW
    )
    out = StringIO()

    def run():
        call_command(
            "export_financial_capacity_rehearsal",
            workflow_id=SOURCE,
            candidate_sha=receipt.binding.candidate_sha,
            expected_database_name="isolated",
            expected_database_host="isolated-host",
            output_root=str(tmp_path),
            stdout=out,
        )

    if defect == "none":
        run()
        (path,) = (tmp_path / "capacity-rehearsals").iterdir()
        assert hashlib.sha256(path.read_bytes()).hexdigest() in out.getvalue()
        assert receipt.sha256 in out.getvalue()
        with pytest.raises(CommandError):
            run()
    else:
        with pytest.raises(CommandError):
            run()
        assert not (tmp_path / "capacity-rehearsals").exists()
    assert repo.get(SOURCE) == cp


def test_transferred_ledger_cannot_mask_a_local_workflow_collision(tmp_path):
    receipt, manifest, _, digest = _export(
        tmp_path, InMemoryFinancialCapacityCheckpointRepository()
    )
    flow, dest, runner = _formal(tmp_path, receipt, manifest, digest)
    _rehearse(dest)
    result = _start(flow, receipt)
    assert result.outcome == "blocked" and not runner.calls


@pytest.mark.parametrize(
    "drift", ["receipt", "source_revision", "approval", "manifest", "s6_import"]
)
def test_execution_rechecks_both_authorities_before_start(tmp_path, drift):
    receipt, manifest, _, digest = _export(
        tmp_path, InMemoryFinancialCapacityCheckpointRepository()
    )
    flow, dest, runner = _formal(tmp_path, receipt, manifest, digest)
    assert flow.get_rehearsal_checkpoint(SOURCE).capacity_receipt == receipt
    if drift == "receipt":
        receipt = replace(receipt, evidence_sha256="1" * 64)
    if drift == "source_revision":
        old = manifest.freeze

        def freeze(**kw):
            snapshot = old(**kw)
            return FinancialCapacityManifestSnapshot.build(
                slices=snapshot.slices,
                active_universe_sha256=snapshot.active_universe_sha256,
                typed_source_snapshot_sha256="2" * 64,
            )

        manifest.freeze = freeze
    if drift == "approval":
        flow._production_ceiling_source.ceiling = None
    if drift == "manifest":
        manifest.slices = manifest.slices[:1]
    if drift == "s6_import":
        flow._scope_capacity_import_authority_source = None
    assert _start(flow, receipt).outcome == "blocked"
    assert dest.get(SOURCE) is None and not runner.calls
