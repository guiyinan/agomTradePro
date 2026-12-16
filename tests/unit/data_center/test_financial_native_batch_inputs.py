"""Contracts for disclosed amounts, finite scope and pre-egress input pins."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4, uuid5

import pytest

from apps.data_center.application.financial_capacity_models import (
    NativeFinancialCapacityEvidence,
    NativeFinancialEndpointEvidence,
)
from apps.data_center.application.financial_capacity_ports import (
    InMemoryFinancialCapacityCheckpointRepository,
)
from apps.data_center.domain.control_plane import SyncBatch, SyncCheckpoint, SyncItemState
from apps.data_center.infrastructure import financial_native_capacity_publication as publication
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    IssuerFieldValue,
    NativeBatchInputs,
)
from apps.data_center.infrastructure.financial_native_capacity_runtime import (
    DjangoNativeFinancialCapacity,
)
from apps.data_center.infrastructure.financial_publication_capacity_runtime import (
    ControlledAkshareFinancialCapacitySliceRunner,
)
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from apps.data_center.management.commands.initialize_data_center_catalog import (
    _load_contracts,
    _load_policies,
)
from core.exceptions import DataFetchError, DataValidationError
from tests.unit.data_center.test_financial_e1_discovery_replay import _plan
from tests.unit.data_center.test_financial_publication_capacity_workflow import (
    _binding,
    _Publisher,
    _slice,
    _SliceRunner,
    _start_formal_replay_workflow,
)


@pytest.mark.parametrize(
    "drift",
    [
        "none",
        "forecast",
        "cursor_batch",
        "cursor_failed",
        "cursor_state",
        "batch_id",
        "requested",
        "succeeded",
        "validated",
        "quarantined",
        "unfinished",
    ],
)
def test_publication_requires_settled_native_writer_ordinal(monkeypatch, drift):
    """The writer ordinal can differ from the immutable full-manifest ordinal."""
    run = uuid4()
    batch_id = uuid5(run, "financial-native:0")
    item = NativeFinancialCapacityEvidence(
        "001289.SZ",
        date(2026, 10, 30),
        NativeFinancialEndpointEvidence(str(uuid4()), str(uuid4()), "1" * 64, 4),
        NativeFinancialEndpointEvidence(str(uuid4()), str(uuid4()), "2" * 64, 5),
        "3" * 64,
        "4" * 64,
        (),
        3,
        10,
        42,
    )
    cursor = SyncCheckpoint(
        str(uuid5(batch_id, "prewrite-forecast")),
        str(run),
        str(batch_id),
        "native-financial-prewrite",
        item.forecast_sha256,
        processed=3,
    )
    batch = SyncBatch(
        str(batch_id),
        str(run),
        "equity.financial.fact",
        "akshare",
        f"native-financial-capture:{batch_id}",
        state=SyncItemState.SUCCEEDED,
        requested=3,
        validated=3,
        succeeded=3,
        fetched=2,
        stored=3,
        finished_at=cursor.recorded_at,
    )
    if drift == "forecast":
        cursor = replace(cursor, cursor_value="e" * 64)
    elif drift == "cursor_batch":
        cursor = replace(cursor, batch_id=str(uuid4()))
    elif drift == "cursor_failed":
        cursor = replace(cursor, failed=1)
    elif drift == "cursor_state":
        cursor = replace(cursor, state=SyncItemState.RUNNING)
    elif drift == "batch_id":
        batch = replace(batch, batch_id=str(uuid4()))
    elif drift in {"requested", "succeeded", "validated", "quarantined"}:
        batch = replace(batch, **{drift: 1})
    elif drift == "unfinished":
        batch = replace(batch, finished_at=None)
    monkeypatch.setattr(
        publication.SyncCheckpointRepository, "latest_for_batch", Mock(return_value=cursor)
    )
    monkeypatch.setattr(
        publication.SyncBatchRepository, "get_by_idempotency_key", Mock(return_value=batch)
    )
    if drift == "none":
        publication.verify_native_cursor(run, 0, item)
        return
    with pytest.raises(DataFetchError) as blocked:
        publication.verify_native_cursor(run, 0, item)
    assert blocked.value.code == "financial_native_publication_incomplete"


def _pin(tmp_path: Path) -> tuple[dict[str, object], Path]:
    original = _plan()
    plan = {
        "schema": "financial-e1-execution-plan.v3",
        "simulated_account_id": 17,
        "provider_id": original.provider_id,
        "provider_name": original.provider_name,
        "asset_code": original.asset_code,
        "period_end": original.period_end.isoformat(),
        "dataset_key": original.main_request.dataset_key,
        "exchange": original.exchange,
        "calendar_dataset_key": original.calendar_dataset_key,
        "main_endpoint": original.main_request.endpoint,
        "balance_endpoint": original.balance_request.endpoint,
        "qualification_identities": ["issuer-income"],
        "official_source_profile_pin": {
            "profile_id": "regulator",
            "profile_version": "1",
            "publisher_code": "regulator",
            "publisher_class": "regulator",
            "profile_content_sha256": "f" * 64,
        },
    }
    raw = json.dumps(plan).encode()
    (tmp_path / "native.json").write_bytes(raw)
    (tmp_path / "filing.pdf").write_bytes(b"isolated issuer original")
    data = {
        "schema": "financial.native-batch.v1",
        "workflow_id": "test-workflow",
        "candidate_sha": "a" * 40,
        "scope_import_id": str(uuid4()),
        "manifest_sha256": "c" * 64,
        "operator": "test-operator",
        "required_metrics": ["income", "other"],
        "slices": [
            {
                "asset_code": original.asset_code,
                "announcement_date": "2026-10-28",
                "plan_file": "native.json",
                "plan_sha256": hashlib.sha256(raw).hexdigest(),
                "issuer_file": "filing.pdf",
                "issuer_sha256": hashlib.sha256(b"isolated issuer original").hexdigest(),
                "fields": {
                    "income": {
                        "qualification": "issuer-income",
                        "unit": "synthetic",
                        "value": "1.250",
                        "comparison": "exact",
                    }
                },
            }
        ],
    }
    return data, tmp_path / "inputs.json"


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "file_digest",
        "filing_digest",
        "plan_digest",
        "unknown_field",
        "outside",
        "ambiguous",
        "date_alias",
        "nonfinite",
    ],
)
def test_offline_input_requires_exact_issuer_plan_field_and_digest(
    tmp_path: Path, change: str
) -> None:
    data, path = _pin(tmp_path)
    item = data["slices"][0]
    field = item["fields"]["income"]
    if change == "filing_digest":
        item["issuer_sha256"] = "1" * 64
    if change == "plan_digest":
        item["plan_sha256"] = "2" * 64
    if change == "unknown_field":
        field["qualification"] = "different-identity"
    if change == "outside":
        item["issuer_file"] = "../filing.pdf"
    if change == "ambiguous":
        data["slices"].append(item)
    if change == "date_alias":
        item["announcement_date"] = "20261028"
    if change == "nonfinite":
        field["value"] = "NaN"
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    digest = "0" * 64 if change == "file_digest" else hashlib.sha256(raw).hexdigest()
    if change != "none":
        with pytest.raises(ValueError):
            NativeBatchInputs.load(path, digest)
        return
    inputs = NativeBatchInputs.load(path, digest)
    (member,) = inputs.members
    assert member.item.announcement_date == date(
        2026, 10, 28
    ) and inputs.required_metrics - member.fields.keys() == {"other"}
    field = member.fields["income"]
    assert field.agrees(SimpleNamespace(value=Decimal("1.25"), unit="synthetic"))
    assert not field.agrees(SimpleNamespace(value=Decimal("1.251"), unit="synthetic"))
    assert not field.agrees(SimpleNamespace(value=Decimal("1.25"), unit="different"))


@pytest.mark.parametrize(
    ("value", "expected"), [("1.245", True), ("1.244", False), ("1.255", False)]
)
def test_issuer_printed_precision_preserves_original_decimal(value: str, expected: bool) -> None:
    field = IssuerFieldValue("issuer-margin", "%", Decimal("1.25"), "printed")
    sample = SimpleNamespace(unit="%", value=Decimal(value))
    assert field.agrees(sample) is expected
    assert str(sample.value) == value


def test_formal_native_input_is_required_before_any_legacy_provider_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.data_center.infrastructure import financial_native_capacity_runtime as native_module
    from apps.data_center.infrastructure import financial_publication_capacity_runtime as wiring
    from core.exceptions import DataValidationError

    legacy = Mock(side_effect=AssertionError("A formal actor reached the rehearsal provider"))
    monkeypatch.setattr(wiring, "make_sync_akshare_financial_slices_use_case", legacy)
    monkeypatch.setattr(
        native_module,
        "current_native_batch_pin",
        Mock(
            side_effect=DataValidationError(
                "Unavailable", code="financial_native_batch_input_unavailable"
            )
        ),
    )
    native = DjangoNativeFinancialCapacity(checkpoints=Mock(), authority=Mock())
    actual = ControlledAkshareFinancialCapacitySliceRunner(native_capacity=native).execute(
        binding=_binding().for_environment("production"), item=_slice(1), run_id=uuid4()
    )
    assert actual.observed_provider_requests == 0 and actual.result.stored == 0
    assert (
        actual.error_code == "financial_native_batch_input_unavailable" and actual.evidence is None
    )
    legacy.assert_not_called()


@pytest.mark.parametrize("phase", ["preflight", "resume"])
@pytest.mark.parametrize("change", ["required", "missing", "drift"])
def test_formal_native_writer_requires_compatible_policy_before_egress(
    phase: str, change: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A date-only writer cannot promise the active policy's exact publication time."""
    from apps.data_center.infrastructure import financial_native_capacity_runtime as native_module

    root = Path(__file__).resolve().parents[3] / "governance"
    contracts = {c.key.value: c for c in _load_contracts(root / "dataset_contracts.json")}
    (policy,) = (
        p
        for p in _load_policies(root / "publication_policies.json", contracts)
        if p.dataset.value == "equity.financial.fact"
    )
    assert "published_at" in policy.required_evidence
    active = Mock(return_value=None if change == "missing" else policy)
    monkeypatch.setattr(PublicationPolicyRepository, "get_active", active)
    actor = Mock(side_effect=AssertionError("Incompatible policy reached issuer preflight"))
    monkeypatch.setattr(
        native_module, "preflight_django_financial_e1_actor_simulated_account", actor
    )
    data, path = _pin(tmp_path)
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    inputs = NativeBatchInputs.load(path, hashlib.sha256(raw).hexdigest())
    binding = replace(
        _binding().for_environment("production"),
        candidate_sha=inputs.candidate_sha,
        publication_policy_sha256="1" * 64 if change == "drift" else policy.content_hash,
    )
    manifest = (inputs.members[0].item,)
    checkpoint = SimpleNamespace(
        stage="formal_publication",
        workflow_id=inputs.workflow_id,
        binding=binding,
        scope_capacity_import_id=inputs.scope_import_id,
        manifest_sha256=inputs.manifest_sha256,
        governed_ceiling=SimpleNamespace(batch_scope_sha256=None),
        manifest=manifest,
        next_slice_index=0,
    )
    native = DjangoNativeFinancialCapacity(checkpoints=Mock(), authority=Mock())
    native.checkpoints.stream_manifest.return_value = manifest
    monkeypatch.setattr(native, "inputs", lambda: inputs)
    with pytest.raises(DataValidationError) as blocked:
        if phase == "preflight":
            native.preflight_manifest(checkpoint)
        else:
            native.select(checkpoint, 0)
    assert blocked.value.code == (
        "financial_native_source_timestamp_required"
        if change == "required"
        else "financial_native_publication_policy_drift"
    )
    active.assert_called_once_with(policy.dataset.value)
    actor.assert_not_called()
    native.checkpoints.stream_manifest.assert_not_called()


def test_formal_resume_rechecks_destination_before_reserving_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A destination may become occupied after the initial preflight."""
    from apps.data_center.application.financial_capacity_contracts import _manifest_sha256
    from apps.data_center.infrastructure import financial_native_capacity_runtime as native_module
    from tests.unit.data_center import test_financial_publication_capacity_workflow as fixtures

    data, path = _pin(tmp_path)
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    inputs = NativeBatchInputs.load(path, hashlib.sha256(raw).hexdigest())
    (member,) = inputs.members
    manifest = (member.item,)
    inputs = replace(
        inputs,
        manifest_sha256=_manifest_sha256(manifest),
        scope_import_id=fixtures._VERIFIED_IMPORT_ID,
    )
    binding = replace(
        _binding(),
        provider_name=member.plan.discovery_plan.provider_name,
        provider_id=member.plan.discovery_plan.provider_id,
    )
    policy = SimpleNamespace(
        policy_version=binding.publication_policy_version,
        content_hash=binding.publication_policy_sha256,
        required_evidence=("observed_at", "available_at"),
    )
    monkeypatch.setattr(fixtures, "_binding", lambda: binding)
    monkeypatch.setattr(PublicationPolicyRepository, "get_active", Mock(return_value=policy))
    monkeypatch.setattr(
        native_module,
        "preflight_django_financial_e1_actor_simulated_account",
        Mock(return_value=Mock(spec=["assert_current"])),
    )
    monkeypatch.setattr(native_module, "issuer_operation", Mock())
    checkpoints = InMemoryFinancialCapacityCheckpointRepository()
    native = DjangoNativeFinancialCapacity(checkpoints=Mock(), authority=Mock())
    monkeypatch.setattr(native, "inputs", lambda: inputs)
    targets = Mock()
    monkeypatch.setattr(native_module, "FinancialFactModel", targets)
    targets.objects.filter.return_value.exists.return_value = False
    publisher = _Publisher()
    workflow, _, _, runner, _ = _start_formal_replay_workflow(
        workflow_id=inputs.workflow_id,
        checkpoint_repository=checkpoints,
        slices=manifest,
        publisher=publisher,
        selector=native,
    )
    initial = checkpoints.get(inputs.workflow_id)
    assert initial is not None and initial.status == "running"
    targets.objects.filter.return_value.exists.return_value = True
    workflow.run_formal_publication(workflow_id=inputs.workflow_id)
    stopped = checkpoints.get(inputs.workflow_id)
    assert stopped is not None and stopped.blocked_reason == "financial_native_batch_key_occupied"
    assert stopped.in_flight_slice_index is stopped.in_flight_claim_token is None
    assert stopped.reserved_provider_requests == stopped.observed_provider_requests == 0
    assert stopped.next_slice_index == stopped.stored == 0
    assert runner.calls == publisher.calls == []


@pytest.mark.parametrize("selection", ["ordered", "truncated", "reversed"])
def test_transferred_rehearsal_requires_every_issuer_in_order(
    selection: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transfer approves full manifest ordinals only, even across process restart."""
    manifest = (_slice(1), _slice(2))
    members = tuple(SimpleNamespace(item=item) for item in manifest)
    if selection == "truncated":
        members = members[:1]
    elif selection == "reversed":
        members = tuple(reversed(members))
    inputs = SimpleNamespace(members=members)
    checkpoint = SimpleNamespace(
        workflow_id="transferred",
        next_slice_index=0,
        in_flight_slice_index=None,
        governed_ceiling=SimpleNamespace(rehearsal_ledger_sha256="a" * 64),
    )
    native = DjangoNativeFinancialCapacity(checkpoints=Mock(), authority=Mock())
    native.checkpoints.stream_manifest.return_value = manifest
    monkeypatch.setattr(native, "_check_scope", lambda _: inputs)
    check = Mock()
    monkeypatch.setattr(native, "_require_unoccupied", check)
    if selection == "ordered":
        assert native.select(checkpoint, 0) == manifest[0]
        check.assert_called_once_with(members[0])
    else:
        with pytest.raises(DataValidationError) as denied:
            native.select(checkpoint, 0)
        assert denied.value.code == "financial_native_batch_scope_drift"
        check.assert_not_called()


def test_target_review_is_read_only_and_requires_capacity_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only a checked full-plan digest can request an early destination review."""
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from apps.data_center.application.financial_capacity_contracts import _manifest_sha256
    from apps.data_center.management.commands import (
        prepare_native_financial_batch_inputs as command,
    )

    data, path = _pin(tmp_path)
    data["scope_import_id"] = None
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    initial = NativeBatchInputs.load(
        path, hashlib.sha256(raw).hexdigest(), allow_pending_import=True
    )
    data["manifest_sha256"] = _manifest_sha256(tuple(m.item for m in initial.members))
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    options = {"inputs": path, "sha256": hashlib.sha256(raw).hexdigest(), "check_targets": True}
    activate = Mock()
    check = Mock()
    monkeypatch.setattr(command, "activate_runtime_profile_patch", activate)
    monkeypatch.setattr(command, "require_unoccupied_native_targets", check)
    with pytest.raises(CommandError):
        call_command(command.Command(), **options)
    with pytest.raises(CommandError):
        call_command(command.Command(), **options, show_capacity_scope=True, activate=True)
    check.assert_not_called()
    call_command(command.Command(), **options, show_capacity_scope=True)
    check.assert_called_once_with(initial.members)
    check.side_effect = DataValidationError("Occupied", code="financial_native_batch_key_occupied")
    with pytest.raises(CommandError, match="Occupied"):
        call_command(command.Command(), **options, show_capacity_scope=True)
    activate.assert_not_called()


def test_native_manifest_denial_leaves_import_and_formal_workflow_unconsumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = InMemoryFinancialCapacityCheckpointRepository()
    create = Mock(wraps=repository.create)
    monkeypatch.setattr(repository, "create", create)
    selector = Mock()
    selector.preflight_manifest.side_effect = DataValidationError(
        "Issuer evidence changed.", code="changed"
    )
    runner = _SliceRunner()
    with pytest.raises(DataValidationError, match="Issuer evidence changed"):
        _start_formal_replay_workflow(
            workflow_id="denied",
            checkpoint_repository=repository,
            publisher=_Publisher(),
            selector=selector,
            formal_runner=runner,
        )
    selector.preflight_manifest.assert_called_once()
    assert runner.calls == [] and repository.get("denied") is None
    assert [call.args[0].stage for call in create.call_args_list] == ["capacity_rehearsal"]


@pytest.mark.parametrize("bounded", [True, False])
def test_native_workflow_retains_missing_metrics_and_stops_at_reviewed_scope(bounded: bool) -> None:
    slices = (_slice(1), _slice(2), _slice(3))
    selected = (slices[2], slices[0]) if bounded else slices
    selector = Mock()
    selector.select.side_effect = lambda checkpoint, ordinal: (
        selected[ordinal] if ordinal < len(selected) else None
    )

    class NativeRunner(_SliceRunner):
        def execute(self, *, binding, item, run_id):
            attempt = super().execute(binding=binding, item=item, run_id=run_id)
            missing = ("unverified-metric",) if len(self.calls) == 1 else ()
            evidence = NativeFinancialCapacityEvidence(
                item.asset_code,
                item.announcement_date,
                NativeFinancialEndpointEvidence(str(uuid4()), str(uuid4()), "1" * 64, 4),
                NativeFinancialEndpointEvidence(str(uuid4()), str(uuid4()), "2" * 64, 5),
                "3" * 64,
                "4" * 64,
                missing,
                2,
                10,
                slices.index(item),
            )
            if missing:
                return replace(
                    attempt,
                    evidence=evidence,
                    result=replace(attempt.result, outcome="partial", succeeded=0, failed=1),
                    error_code="financial_native_batch_metric_gaps",
                )
            return replace(attempt, evidence=evidence)

    runner, publisher = NativeRunner(), _Publisher()
    repository = InMemoryFinancialCapacityCheckpointRepository()
    workflow, *_ = _start_formal_replay_workflow(
        workflow_id="bounded",
        checkpoint_repository=repository,
        publisher=publisher,
        slices=slices,
        selector=selector,
        formal_runner=runner,
    )
    selector.preflight_manifest.assert_called_once()
    result = workflow.run_formal_publication(workflow_id="bounded")
    checkpoint = result.checkpoint
    assert result.outcome == "partial"
    assert result.blocked_reason == (
        "financial_native_batch_scope_complete" if bounded else "financial_native_batch_metric_gaps"
    )
    assert checkpoint.manifest_count == 3 and checkpoint.evidence_count == len(selected)
    assert (checkpoint.requested, checkpoint.succeeded, checkpoint.failed, checkpoint.stored) == (
        len(selected),
        len(selected) - 1,
        1,
        2 * len(selected),
    )
    assert (
        checkpoint.reserved_provider_requests
        == checkpoint.observed_provider_requests
        == 2 * len(selected)
    )
    assert [item.asset_code for item in repository.stream_evidence("bounded")] == [
        item.asset_code for item in selected
    ]
    assert checkpoint.publication_plan is None and checkpoint.publication_hash is None
    assert workflow.run_formal_publication(workflow_id="bounded").checkpoint == checkpoint
    assert runner.calls == list(selected)


def test_prepare_checks_build_before_config_activation_and_defaults_to_offline(
    tmp_path, monkeypatch, settings
) -> None:
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from apps.data_center.management.commands import (
        prepare_native_financial_batch_inputs as command,
    )

    data, path = _pin(tmp_path)
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    build = tmp_path / "build.json"
    settings.AGOM_BUILD_IDENTITY_PATH = str(build)
    actor = Mock()
    monkeypatch.setattr(command, "preflight_django_financial_e1_actor_simulated_account", actor)
    register = Mock()
    monkeypatch.setattr(command, "register_runtime_definitions", register)
    activate = Mock()
    monkeypatch.setattr(command, "activate_runtime_profile_patch", activate)
    call_command("prepare_native_financial_batch_inputs", inputs=path, sha256=sha)
    actor.assert_not_called()
    for candidate in ("b" * 40, data["candidate_sha"]):
        build.write_text(
            json.dumps({"schema_version": 1, "app_version": "test", "source_commit": candidate}),
            encoding="utf8",
        )
        if candidate != data["candidate_sha"]:
            with pytest.raises(CommandError, match="differs from the running image"):
                call_command(
                    "prepare_native_financial_batch_inputs",
                    inputs=path,
                    sha256=sha,
                    activate=True,
                    reason="test",
                )
            actor.assert_not_called()
            register.assert_not_called()
            activate.assert_not_called()
        else:
            monkeypatch.setattr(command, "current_native_batch_pin", lambda: (path, sha))
            actor.return_value = Mock(spec=["assert_current"])
            call_command(
                "prepare_native_financial_batch_inputs",
                inputs=path,
                sha256=sha,
                activate=True,
                reason="test",
            )
            actor.assert_called_once_with(expected_actor=data["operator"], simulated_account_id=17)
            register.assert_called_once()
            activate.assert_called_once()
            assert activate.call_args.kwargs["patch"] == {
                "data_center.financial_native_batch.path": str(path),
                "data_center.financial_native_batch.sha256": sha,
            }
