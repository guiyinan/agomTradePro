"""Recovery receipts bind one failed acquisition to the first of ten committed slices."""

from copy import deepcopy
from dataclasses import replace
from uuid import uuid4, uuid5

import pytest

from apps.data_center.application.financial_capacity_models import _manifest_sha256
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    FIRST_BATCH_WORKFLOW,
    verify_trial,
)
from core.exceptions import DataValidationError
from tests.unit.data_center.test_reviewed_financial_batch import _ten


@pytest.fixture
def trial(tmp_path):
    data = _ten(tmp_path)
    inputs = replace(
        data,
        workflow_id=FIRST_BATCH_WORKFLOW,
        scope_import_id=None,
        manifest_sha256=_manifest_sha256(tuple(m.item for m in data.members)),
    )
    source_run = uuid4()
    run = str(uuid5(source_run, "financial.first-ten-isolated-recovery.v1"))
    identity = {
        "candidate_sha": inputs.candidate_sha,
        "environment": "isolated",
        "isolation_attestation_sha256": "d" * 64,
    }
    slices = []
    for i, member in enumerate(inputs.members):
        plan = member.plan.discovery_plan
        originals = {
            request.endpoint: {
                "capture_id": str(uuid4()),
                "raw_audit_id": str(2 * i + j + 1),
                "body_sha256": "f" * 64,
                "body_size_bytes": 123,
            }
            for j, request in enumerate((plan.main_request, plan.balance_request))
        }
        metric, field = next(iter(member.fields.items()))
        original = originals[plan.main_request.endpoint]
        notice = member.item.announcement_date.isoformat()
        fields = [
            {
                "asset_code": member.item.asset_code,
                "metric_code": metric,
                "period_end": plan.period_end.isoformat(),
                "notice_date": notice,
                "available_at": notice + "T09:30:00+08:00",
                "native_row_id": "row",
                "source_field": "income",
                "source_unit": field.unit,
                "source_value": str(field.value),
                "canonical_unit": field.unit,
                "canonical_value": str(field.value),
                "endpoint": plan.main_request.endpoint,
                "qualification": field.qualification,
                "capture_id": original["capture_id"],
                "raw_audit_id": original["raw_audit_id"],
                "raw_sha256": original["body_sha256"],
                "fact_pk": i + 1,
            }
        ]
        slices.append(
            {
                "asset_code": member.item.asset_code,
                "plan_sha256": member.plan.plan_file_sha256,
                "forecast_sha256": "c" * 64,
                "missing_metrics": sorted(inputs.required_metrics - member.fields.keys()),
                "originals": originals,
                "fields": fields,
                "acquisition_run_id": str(source_run) if i == 0 else run,
                "new_physical_requests": 0 if i == 0 else 2,
            }
        )
    source_candidate = "b" * 40
    source = {
        "run_id": str(source_run),
        "candidate_sha": source_candidate,
        "scope_sha256": replace(inputs, candidate_sha=source_candidate).scope_sha256(),
        "owner_event_sha256": "a" * 64,
        "checkpoint_revision": 3,
        "failure_reason": "FIN_AVAILABILITY_GOVERNANCE_SOURCE_CHANGED",
        "ordinal": 0,
        "asset_code": inputs.members[0].item.asset_code,
        "originals": {
            endpoint: dict(value, raw_audit_sha256="e" * 64, egress_audit_id=17 + i)
            for i, (endpoint, value) in enumerate(slices[0]["originals"].items())
        },
    }
    receipt = {
        "schema": "financial.first-ten-isolated-write.v2",
        "binding": identity,
        "scope_sha256": inputs.scope_sha256(),
        "owner_event_sha256": "c" * 64,
        "evidence_ledger_sha256": "e" * 64,
        "securities_written": 10,
        "run_id": run,
        "physical_requests": 18,
        "prior_physical_requests": 2,
        "reused_responses": 2,
        "cumulative_physical_requests": 20,
        "slices": slices,
        "retained_source": source,
    }
    return (
        receipt,
        inputs,
        {**identity, "environment": "production", "isolation_attestation_sha256": ""},
    )


def verify(trial):
    receipt, inputs, binding = trial
    return verify_trial(receipt, inputs=inputs, binding=binding)


def test_v2_retained_pair_and_nine_new_pairs(trial):
    assert len(verify(trial)) == 10


def test_v1_still_accepts_twenty_native_attempts_only(trial):
    receipt, _, _ = trial
    receipt.update(schema="financial.first-ten-isolated-write.v1", physical_requests=20)
    with pytest.raises(DataValidationError):
        verify(trial)
    for key in (
        "retained_source",
        "prior_physical_requests",
        "reused_responses",
        "cumulative_physical_requests",
    ):
        del receipt[key]
    for s in receipt["slices"]:
        del s["acquisition_run_id"], s["new_physical_requests"]
    assert len(verify(trial)) == 10
    receipt["physical_requests"] = 18
    with pytest.raises(DataValidationError):
        verify(trial)


@pytest.mark.parametrize(
    ("at", "key", "value"),
    [
        ("receipt", "physical_requests", 20),
        ("receipt", "prior_physical_requests", 0),
        ("receipt", "reused_responses", 2.0),
        ("receipt", "cumulative_physical_requests", 18),
        pytest.param("receipt", "run_id", str(uuid4()), id="different-receipt-run"),
        ("receipt", "scope_sha256", "f" * 64),
        ("receipt", "securities_written", 9),
        pytest.param("source", "run_id", str(uuid4()), id="different-source-run"),
        ("source", "candidate_sha", "c" * 40),
        ("source", "scope_sha256", "d" * 64),
        ("source", "owner_event_sha256", ""),
        ("source", "checkpoint_revision", False),
        ("source", "failure_reason", "other"),
        ("source", "ordinal", False),
        ("source", "asset_code", "wrong"),
        pytest.param("first", "acquisition_run_id", str(uuid4()), id="different-first-acquisition"),
        ("first", "new_physical_requests", False),
        pytest.param("next", "acquisition_run_id", str(uuid4()), id="different-next-acquisition"),
        ("next", "new_physical_requests", 0),
        ("field", "canonical_value", "999999"),
        ("field", "raw_audit_id", "wrong"),
        ("first", "missing_metrics", []),
        pytest.param("original", "capture_id", str(uuid4()), id="different-original-capture"),
        ("original", "body_sha256", "e" * 64),
        ("original", "body_size_bytes", False),
        ("original", "raw_audit_id", "777"),
        ("original", "raw_audit_sha256", "invalid"),
        ("original", "egress_audit_id", True),
    ],
)
def test_v2_rejects_changed_binding_or_evidence(trial, at, key, value):
    receipt = trial[0]
    first, second = receipt["slices"][:2]
    source = receipt["retained_source"]
    selected = {
        "receipt": receipt,
        "source": source,
        "first": first,
        "next": second,
        "field": first["fields"][0],
        "original": next(iter(source["originals"].values())),
    }
    selected[at][key] = value
    with pytest.raises(DataValidationError):
        verify(trial)


def test_v2_rejects_reused_egress_and_reassigned_endpoint(trial):
    source = trial[0]["retained_source"]
    left, right = source["originals"].values()
    right["egress_audit_id"] = left["egress_audit_id"]
    with pytest.raises(DataValidationError):
        verify(trial)
    right["egress_audit_id"] += 1
    k1, k2 = source["originals"]
    source["originals"] = {k1: right, k2: left}
    with pytest.raises(DataValidationError):
        verify(trial)


def test_v2_rejects_duplicate_capture_across_slices(trial):
    first, second = trial[0]["slices"][:2]
    second["originals"] = deepcopy(first["originals"])
    with pytest.raises(DataValidationError):
        verify(trial)


@pytest.mark.parametrize("key", ["raw_audit_sha256", "egress_audit_id"])
def test_first_slice_cannot_disagree_with_the_extended_source_audit(trial, key):
    receipt = trial[0]
    for endpoint, source in receipt["retained_source"]["originals"].items():
        receipt["slices"][0]["originals"][endpoint][key] = source[key]
    assert len(verify(trial)) == 10
    original = next(iter(receipt["slices"][0]["originals"].values()))
    original[key] = "d" * 64 if key == "raw_audit_sha256" else 999
    with pytest.raises(DataValidationError):
        verify(trial)


def test_source_scope_cannot_substitute_a_different_reviewed_value(trial):
    receipt, inputs, _ = trial
    first, *remaining = inputs.members
    metric, field = next(iter(first.fields.items()))
    changed = replace(first, fields={metric: replace(field, value=field.value + 1)})
    source = receipt["retained_source"]
    source["scope_sha256"] = replace(
        inputs, candidate_sha=source["candidate_sha"], members=(changed, *remaining)
    ).scope_sha256()
    with pytest.raises(DataValidationError):
        verify(trial)
