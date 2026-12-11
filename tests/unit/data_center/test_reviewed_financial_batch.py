"""The ten-security grant binds its evidence and cannot authorize the market pointer."""

import hashlib
import json
from dataclasses import replace
from decimal import Decimal
from io import StringIO
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.data_center.application.financial_capacity_governance import (
    parse_financial_capacity_governance_record,
)
from apps.data_center.application.financial_capacity_ports import (
    InMemoryFinancialCapacityCheckpointRepository,
)
from apps.data_center.application.financial_scope_capacity_import import (
    FinancialScopeCapacityImportError,
    _require_batch_reviews,
    _validate_production_ceiling,
)
from apps.data_center.domain.publication_lanes import is_financial_batch_key
from apps.data_center.infrastructure.financial_capacity_checkpoint_codec import (
    _ceiling_from_payload,
    _ceiling_to_payload,
)
from apps.data_center.infrastructure.financial_first_batch_replay import (
    _same_reviewed_replay_inputs,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    IssuerFieldValue,
    NativeBatchInputs,
)
from apps.data_center.infrastructure.financial_native_capacity_runtime import (
    DjangoNativeFinancialCapacity,
)
from core.exceptions import DataValidationError
from tests.unit.data_center.test_financial_native_batch_inputs import _pin
from tests.unit.data_center.test_financial_publication_capacity_workflow import (
    _Publisher,
    _slice,
    _start_formal_replay_workflow,
)
from tests.unit.data_center.test_financial_scope_capacity_import import (
    _NOW,
    _ceiling,
    _reviews,
    _scope_report_for_import,
)


def _ten(tmp_path):
    payload, path = _pin(tmp_path)
    (original,) = payload["slices"]
    plan = json.loads((tmp_path / original["plan_file"]).read_bytes())
    payload["slices"] = []
    for i in range(10):
        code = f"{i + 2:06}.SZ"
        filename = f"{code}.json"
        body = json.dumps({**plan, "asset_code": code}).encode()
        (tmp_path / filename).write_bytes(body)
        payload["slices"].append(
            {
                **original,
                "asset_code": code,
                "plan_file": filename,
                "plan_sha256": hashlib.sha256(body).hexdigest(),
            }
        )
    raw = json.dumps(payload).encode()
    path.write_bytes(raw)
    return NativeBatchInputs.load(path, hashlib.sha256(raw).hexdigest())


def test_offline_review_before_import_and_final_runtime_use_the_same_scope(tmp_path):
    inputs = _ten(tmp_path)
    path = tmp_path / "inputs.json"
    draft = {**json.loads(path.read_bytes()), "scope_import_id": None}
    raw = json.dumps(draft).encode()
    path.write_bytes(raw)
    options = {"inputs": path, "sha256": hashlib.sha256(raw).hexdigest(), "show_batch_scope": True}
    output = StringIO()
    call_command("prepare_native_financial_batch_inputs", **options, stdout=output)
    assert f"batch_scope_sha256={inputs.scope_sha256()}" in output.getvalue()
    with pytest.raises(ValueError):
        NativeBatchInputs.load(path, options["sha256"])
    with pytest.raises(CommandError):
        call_command(
            "prepare_native_financial_batch_inputs", **options, activate=True, reason="test"
        )


def test_batch_signature_binds_source_order_and_missing_fields(tmp_path):
    inputs = _ten(tmp_path)
    first, *remaining = inputs.members
    scope = inputs.scope_sha256()
    assert scope == replace(inputs, scope_import_id=str(uuid4()), sha256="a" * 64).scope_sha256()
    field = first.fields["income"]
    variants = [
        replace(inputs, candidate_sha="b" * 40),
        replace(inputs, workflow_id="different"),
        replace(inputs, operator="someone-else"),
        replace(inputs, manifest_sha256="e" * 64),
        replace(inputs, required_metrics=frozenset({"income", "unreported"})),
        replace(inputs, members=tuple(reversed(inputs.members))),
        replace(inputs, members=(replace(first, issuer_sha256="f" * 64), *remaining)),
        replace(
            inputs,
            members=(
                replace(
                    first,
                    fields={
                        "income": IssuerFieldValue(
                            field.qualification, field.unit, Decimal("1.2500"), "exact"
                        )
                    },
                ),
                *remaining,
            ),
        ),
    ]
    assert all(v.scope_sha256() != scope for v in variants)
    for invalid in [inputs.members[1:], inputs.members + (first,), (remaining[0], *remaining)]:
        with pytest.raises(ValueError):
            replace(inputs, members=invalid).scope_sha256()
    assert is_financial_batch_key("equity.financial.fact", f"batch-{scope}")
    assert not is_financial_batch_key("equity.financial.fact", "current")
    assert not is_financial_batch_key("equity.price.bar", f"batch-{scope}")


def test_legacy_and_batch_ceiling_cannot_expand_each_other(tmp_path):
    baseline = _ceiling({"receipt_sha256": "a" * 64, "scope_manifest_sha256": "a" * 64})
    initial = _ceiling_to_payload(baseline)
    assert "batch_scope_sha256" not in initial
    assert _ceiling_from_payload(initial) == baseline
    inputs = _ten(tmp_path)
    grant = replace(
        baseline,
        batch_scope_sha256=inputs.scope_sha256(),
        maximum_slices=10,
        maximum_provider_requests=20,
    )
    signed = _ceiling_to_payload(grant)
    assert (
        _ceiling_from_payload(signed)
        == grant
        == parse_financial_capacity_governance_record(stage="production", record=signed)
    )
    assert (
        parse_financial_capacity_governance_record(
            stage="production", record={**initial, "batch_scope_sha256": None}
        )
        == baseline
    )
    for override in (
        {"batch_scope_sha256": "X" * 64},
        {"maximum_slices": 11, "maximum_provider_requests": 22},
        {"maximum_provider_requests": 22},
    ):
        with pytest.raises((ValueError, TypeError)):
            parse_financial_capacity_governance_record(
                stage="production", record={**signed, **override}
            )
    args = {
        "runtime_binding": grant.binding,
        "receipt_sha256": grant.receipt_sha256,
        "scope_manifest_sha256": grant.manifest_sha256,
        "asset_count": 50,
        "logical_request_ceiling": 100,
        "now": _NOW,
    }
    _validate_production_ceiling(production_ceiling=grant, **args)
    for invalid in (
        replace(grant, batch_scope_sha256=None),
        replace(grant, binding=replace(grant.binding, candidate_sha="f" * 40)),
    ):
        with pytest.raises(FinancialScopeCapacityImportError):
            _validate_production_ceiling(production_ceiling=invalid, **args)


def test_both_people_and_the_ceiling_owner_must_confirm_the_same_scope(tmp_path):
    scope = _ten(tmp_path).scope_sha256()
    owner, reviewer = _reviews(_scope_report_for_import())
    owner = replace(owner, recorded_by=reviewer.approved_by, receipt_sha256=scope)
    reviewer = replace(reviewer, recorded_by=owner.approved_by, receipt_sha256=scope)
    grant = replace(
        _ceiling({"receipt_sha256": "7" * 64, "scope_manifest_sha256": "8" * 64}),
        approved_by=owner.approved_by,
        batch_scope_sha256=scope,
        maximum_slices=10,
        maximum_provider_requests=20,
    )
    _require_batch_reviews(grant, owner, reviewer)
    for bad_grant, bad_owner, bad_reviewer in (
        (grant, owner, replace(reviewer, receipt_sha256="e" * 64)),
        (grant, replace(owner, receipt_sha256="f" * 64), reviewer),
        (grant, owner, replace(reviewer, recorded_by="different-operator")),
        (replace(grant, approved_by=reviewer.approved_by), owner, reviewer),
    ):
        with pytest.raises(FinancialScopeCapacityImportError, match="BATCH_REVIEW_MISMATCH"):
            _require_batch_reviews(bad_grant, bad_owner, bad_reviewer)


def test_formal_start_and_resume_stop_at_the_signed_tenth_slice():
    workflow_id = "isolated-test-reviewed-batch"
    manifest = tuple(_slice(i) for i in range(1, 13))
    selector = Mock()
    selector.select.side_effect = lambda checkpoint, ordinal: manifest[ordinal]
    publisher = _Publisher()
    workflow, _, _, runner, _ = _start_formal_replay_workflow(
        workflow_id=workflow_id,
        checkpoint_repository=InMemoryFinancialCapacityCheckpointRepository(),
        publisher=publisher,
        selector=selector,
        slices=manifest,
        batch_scope_sha256="a" * 64,
    )
    start = workflow.get_checkpoint(workflow_id)
    assert (
        start.status == "running"
        and start.manifest_count == 12
        and start.total_provider_request_budget == 20
    )
    workflow.run_formal_publication(workflow_id=workflow_id, max_slices=4)
    workflow.run_formal_publication(workflow_id=workflow_id, max_slices=6)
    workflow.run_formal_publication(workflow_id=workflow_id)
    end = workflow.get_checkpoint(workflow_id)
    assert end.status == "partial" and end.blocked_reason == "financial_native_batch_scope_complete"
    assert (
        end.next_slice_index == 10
        and end.reserved_provider_requests == end.observed_provider_requests == 20
    )
    assert len(runner.calls) == selector.select.call_count == 10
    assert not publisher.calls


def test_changed_input_rejected_before_native_request(monkeypatch, tmp_path):
    from types import SimpleNamespace

    inputs = _ten(tmp_path)
    native = DjangoNativeFinancialCapacity(checkpoints=Mock(), authority=Mock())
    monkeypatch.setattr(native, "inputs", lambda: inputs)
    checkpoint = SimpleNamespace(
        workflow_id=inputs.workflow_id,
        binding=SimpleNamespace(candidate_sha=inputs.candidate_sha, environment="production"),
        scope_capacity_import_id=inputs.scope_import_id,
        manifest_sha256=inputs.manifest_sha256,
        stage="formal_publication",
        governed_ceiling=SimpleNamespace(batch_scope_sha256="f" * 64),
    )
    with pytest.raises(DataValidationError) as caught:
        native.preflight_manifest(checkpoint)
    assert caught.value.code == "financial_native_batch_scope_drift"


def _current_qualification_inputs(inputs):
    identities = {
        field.qualification: str(uuid4())
        for member in inputs.members
        for field in member.fields.values()
    }
    members = []
    for member in inputs.members:
        fields = {
            metric: replace(field, qualification=identities[field.qualification])
            for metric, field in member.fields.items()
        }
        discovery = replace(
            member.plan.discovery_plan,
            qualification_identities=tuple(
                identities[identity]
                for identity in member.plan.discovery_plan.qualification_identities
            ),
        )
        plan = replace(
            member.plan,
            discovery_plan=discovery,
            plan_file_sha256=hashlib.sha256(
                (member.plan.plan_file_sha256 + ":current").encode()
            ).hexdigest(),
        )
        members.append(replace(member, plan=plan, fields=fields))
    return replace(
        inputs,
        candidate_sha="b" * 40,
        sha256="c" * 64,
        members=tuple(members),
    )


def test_reviewed_replay_accepts_only_current_qualification_identity_changes(tmp_path):
    old = _ten(tmp_path)
    new = _current_qualification_inputs(old)

    assert new.scope_sha256() != old.scope_sha256()
    assert _same_reviewed_replay_inputs(old, new)


def test_reviewed_replay_accepts_an_added_signed_historical_provider_identity(tmp_path):
    """A renewed index may list the prior provider hash its retained receipt used."""
    old = _ten(tmp_path)
    new = replace(
        _current_qualification_inputs(old),
        historical_provider_identity_sha256=("e" * 64,),
    )

    assert new.scope_sha256() != _current_qualification_inputs(old).scope_sha256()
    assert _same_reviewed_replay_inputs(old, new)


def test_reviewed_replay_rejects_dropping_a_listed_historical_provider_identity(tmp_path):
    old = replace(_ten(tmp_path), historical_provider_identity_sha256=("e" * 64, "f" * 64))
    kept = replace(
        _current_qualification_inputs(old),
        historical_provider_identity_sha256=("e" * 64, "f" * 64, "a" * 64),
    )
    dropped = replace(
        _current_qualification_inputs(old),
        historical_provider_identity_sha256=("e" * 64,),
    )

    assert _same_reviewed_replay_inputs(old, kept)
    assert not _same_reviewed_replay_inputs(old, dropped)


def test_reviewed_replay_still_rejects_disclosure_plan_and_scope_changes(tmp_path):
    old = _ten(tmp_path)
    new = _current_qualification_inputs(old)
    first, *remaining = new.members
    metric, field = next(iter(first.fields.items()))
    variants = [
        replace(new, workflow_id="different"),
        replace(new, operator="someone-else"),
        replace(new, required_metrics=frozenset({"income", "unreported"})),
        replace(
            new,
            members=(
                replace(first, issuer_sha256="d" * 64),
                *remaining,
            ),
        ),
        replace(
            new,
            members=(
                replace(
                    first,
                    fields={metric: replace(field, value=field.value + 1)},
                ),
                *remaining,
            ),
        ),
        replace(
            new,
            members=(
                replace(
                    first,
                    fields={metric: replace(field, unit="other")},
                ),
                *remaining,
            ),
        ),
        replace(
            new,
            members=(
                replace(first, plan=replace(first.plan, simulated_account_id=999)),
                *remaining,
            ),
        ),
    ]

    assert all(not _same_reviewed_replay_inputs(old, variant) for variant in variants)
