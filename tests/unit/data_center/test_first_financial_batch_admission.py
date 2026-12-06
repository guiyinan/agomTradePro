"""The single-owner financial admission is limited to one batch and its actual trial."""

from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from unittest.mock import Mock

import pytest

from apps.data_center.application.financial_capacity_models import _manifest_sha256
from apps.data_center.infrastructure import financial_first_batch_authority as authority
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    FIRST_BATCH_WORKFLOW,
    first_batch_scope,
    verify_trial_fields,
)
from core.exceptions import DataValidationError
from tests.unit.data_center.test_financial_capacity_governance import _binding
from tests.unit.data_center.test_reviewed_financial_batch import _ten


def test_display_name_does_not_replace_the_raw_provider_identity(monkeypatch):
    snapshot = replace(_binding(), provider_name="AKShare Public", provider_source="akshare")
    source = Mock()
    source.snapshot.return_value = snapshot
    monkeypatch.setattr(
        authority, "DjangoFinancialCapacityBindingSource", Mock(return_value=source)
    )
    actual = authority.first_batch_binding(snapshot.environment, snapshot.candidate_sha)
    assert actual == replace(snapshot, provider_name="akshare")
    assert snapshot.provider_name == "AKShare Public"


def test_production_requires_the_exact_independently_sealed_trial_file(tmp_path):
    path = tmp_path / "trial.json"
    body = b'{"securities_written":10}'
    path.write_bytes(body)
    digest = sha256(body).hexdigest()
    assert authority.read_trial_file(path, digest) == {"securities_written": 10}
    path.write_bytes(b'{"securities_written":9}')
    with pytest.raises(DataValidationError, match="sealed"):
        authority.read_trial_file(path, digest)


def test_the_first_batch_uses_exactly_the_reviewed_ten_in_both_databases(tmp_path):
    inputs = _ten(tmp_path)
    members = tuple(m.item for m in inputs.members)
    pilot = replace(
        inputs,
        workflow_id=FIRST_BATCH_WORKFLOW,
        scope_import_id=None,
        manifest_sha256=_manifest_sha256(members),
    )
    assert first_batch_scope(pilot) == pilot.scope_sha256()
    for changed in (
        replace(pilot, members=pilot.members[:-1]),
        replace(pilot, manifest_sha256="c" * 64),
        replace(pilot, workflow_id="another-batch"),
        replace(pilot, scope_import_id=inputs.scope_import_id),
    ):
        with pytest.raises((ValueError, DataValidationError)):
            first_batch_scope(changed)


def test_raw_field_readback_must_match_the_filing_and_both_endpoint_receipts(tmp_path):
    inputs = _ten(tmp_path)
    member = inputs.members[0]
    metric, field = next(iter(member.fields.items()))
    row = {
        "asset_code": member.item.asset_code,
        "period_end": member.plan.discovery_plan.period_end.isoformat(),
        "notice_date": member.item.announcement_date.isoformat(),
        "available_at": "2026-10-29T01:30:00+00:00",
        "native_row_id": "original-row",
        "metric_code": metric,
        "canonical_value": str(field.value),
        "canonical_unit": field.unit,
        "source_field": "original-field",
        "source_unit": field.unit,
        "source_value": str(field.value),
        "qualification": field.qualification,
        "endpoint": member.plan.discovery_plan.main_request.endpoint,
        "capture_id": "e6eb6426-3117-46d7-a20f-d18eb389156d",
        "raw_audit_id": "main-audit",
        "raw_sha256": "d" * 64,
        "fact_pk": 41,
    }
    endpoints = {row["endpoint"]: (row["capture_id"], row["raw_audit_id"], row["raw_sha256"])}
    assert verify_trial_fields(member, [row], endpoints)[0]["canonical_value"] == str(field.value)
    for change in (
        {"metric_code": "different"},
        {"raw_sha256": "b" * 64},
        {"canonical_value": str(field.value + Decimal("5"))},
        {"available_at": "2026-10-29"},
        {"qualification": "other"},
        {"native_row_id": ""},
    ):
        with pytest.raises((ValueError, DataValidationError)):
            verify_trial_fields(member, [{**row, **change}], endpoints)
