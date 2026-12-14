"""Test the exact source-to-candidate binding of publication-only approvals."""

from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    _manifest_sha256,
)
from apps.data_center.application.financial_publication_capacity import FinancialPublicationSlice
from apps.data_center.infrastructure.financial_date_approval import (
    DateApprovalRequest,
    _validate_request,
)
from apps.data_center.infrastructure.financial_first_batch_evidence import FIRST_BATCH_WORKFLOW
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from core.exceptions import DataValidationError


def _inputs(candidate_sha: str, input_sha: str) -> NativeBatchInputs:
    period_end = date(2026, 9, 30)
    members = tuple(
        SimpleNamespace(
            item=FinancialPublicationSlice(f"{index:06d}.SZ", date(2026, 10, 31)),
            issuer_sha256=f"{index + 1:064x}",
            plan=SimpleNamespace(
                plan_file_sha256=f"{index + 11:064x}",
                discovery_plan=SimpleNamespace(period_end=period_end),
            ),
            fields={
                "metric": SimpleNamespace(
                    qualification="current", unit="CNY", value=1, comparison="equal"
                )
            },
        )
        for index in range(10)
    )
    items = tuple(member.item for member in members)
    return NativeBatchInputs(
        sha256=input_sha,
        workflow_id=FIRST_BATCH_WORKFLOW,
        candidate_sha=candidate_sha,
        scope_import_id=None,
        manifest_sha256=_manifest_sha256(items),
        operator="django-user:7",
        required_metrics=frozenset({"metric"}),
        members=members,
    )


def _binding(candidate_sha: str, environment: str) -> FinancialCapacityBinding:
    return FinancialCapacityBinding(
        environment=environment,
        candidate_sha=candidate_sha,
        provider_id=1,
        provider_name="akshare",
        provider_source="akshare",
        provider_identity_sha256="a" * 64,
        contract_id="financial-contract",
        contract_version="v1",
        contract_sha256="b" * 64,
        parser_id="financial-parser",
        parser_sha256="c" * 64,
        deployment_region="isolated-test",
        publication_policy_version="3",
        publication_policy_sha256="d" * 64,
        isolation_attestation_sha256="e" * 64 if environment == "isolated" else "",
    )


def _request(environment: str = "production") -> DateApprovalRequest:
    source = _inputs("a" * 40, "1" * 64)
    inputs = _inputs("b" * 40, "2" * 64)
    return DateApprovalRequest(
        source=source,
        inputs=inputs,
        binding=_binding(inputs.candidate_sha, environment),
        run_id=uuid4(),
        checkpoint_sha256="3" * 64,
        source_owner_sha256="4" * 64,
        fact_sha256="5" * 64,
        contract_sha256="6" * 64,
        image_id="sha256:" + "7" * 64,
        isolation_sha256="e" * 64 if environment == "isolated" else "",
    )


def test_new_candidate_changes_only_input_sha_and_candidate() -> None:
    request = _request()

    _validate_request(request)

    assert (
        replace(
            request.source,
            candidate_sha=request.inputs.candidate_sha,
            sha256=request.inputs.sha256,
        )
        == request.inputs
    )
    assert request.source.scope_sha256() != request.inputs.scope_sha256()
    assert request.is_isolated is False


def test_isolated_request_requires_its_exact_isolation_attestation() -> None:
    request = _request("isolated")

    _validate_request(request)

    assert request.is_isolated is True

    with pytest.raises(DataValidationError):
        _validate_request(replace(request, isolation_sha256="f" * 64))


def test_candidate_rebind_cannot_change_operator_or_batch_content() -> None:
    request = _request()
    changed_inputs = replace(request.inputs, operator="django-user:8")

    with pytest.raises(DataValidationError, match="Only candidate and input digest"):
        _validate_request(replace(request, inputs=changed_inputs))


@pytest.mark.parametrize(
    "mismatch",
    [
        "reader",
        "current",
        "candidate",
        "member",
        "delivery",
        "expiry",
        "authority",
        "budget",
        "none",
    ],
)
def test_date_rehearsal_rechecks_delivery_and_exact_readback(monkeypatch, mismatch):
    """Synthetic unit inputs only. Never write a release file."""
    import hashlib
    from datetime import timedelta
    from uuid import NAMESPACE_URL, uuid5

    from django.utils import timezone

    from apps.data_center.infrastructure import financial_date_rehearsal as rehearsals
    from core.integration.data_center_audit import AuditOutcome, publication_audit_event_id

    source = str(rehearsals.SOURCE_RUN)
    publication_id = str(uuid4())
    identity = {
        "candidate_sha": "a" * 40,
        "publication_id": publication_id,
        "publication_hash": "b" * 64,
        "maximum_physical_attempts": 0,
    }
    target = SimpleNamespace(request=_request(), identity=lambda: identity)
    event = publication_audit_event_id(
        run_id=source,
        ingested_run_id=source,
        dataset_key="equity.financial.fact",
        publication_id=publication_id,
        outcome=AuditOutcome.PUBLISHED,
    )
    key = f"data-publication:{source}:{source}:{publication_id}:{AuditOutcome.PUBLISHED.value}"
    now = timezone.now()
    snap = {
        **identity,
        "snapshot_reader_pid": 2,
        "locked_reader_pid": 1,
        "published_at": (now - timedelta(minutes=1)).isoformat(),
        "snapshot_read_only": True,
        "current_before": "0" * 64,
        "current_after": "0" * 64,
        "approval_sha256": "1" * 64,
        "isolation_sha256": "2" * 64,
        "outbox_payload_sha256": "3" * 64,
        "audit_content_hash": "3" * 64,
        "outbox_id": str(uuid4()),
        "outcome": "success",
        "field_coverage": "partial",
        "reused_fields": 39,
        "new_fields": 40,
        "securities_written": 10,
        "required_fields": 100,
        "published_fields": 79,
        "missing_fields": 21,
        "member_manifest_sha256": identity["publication_hash"],
        "activation_id": str(
            uuid5(NAMESPACE_URL, f"agomtradepro:financial-capacity-activation:{source}")
        ),
        "audit_event_id": event,
    }
    delivery = {
        "status": "delivered",
        "event": event,
        "version": "1",
        "published_at": now.isoformat(),
        "content": snap["audit_content_hash"],
        "outbox_id": snap["outbox_id"],
        "key_digest": hashlib.sha256(key.encode()).hexdigest(),
        "delivery_id": "audit-delivery:"
        + hashlib.sha256(b"\0".join((event.encode(), b"1", key.encode()))).hexdigest(),
    }
    monkeypatch.setattr(
        rehearsals, "read_trial_file", lambda *args: {"readback": snap, "delivery": delivery}
    )
    expiry = now + timedelta(hours=1)
    if mismatch == "reader":
        snap["snapshot_reader_pid"] = 1
    if mismatch == "current":
        snap["current_after"] = "9" * 64
    if mismatch == "candidate":
        snap["candidate_sha"] = "f" * 40
    if mismatch == "member":
        snap["published_fields"] = 78
    if mismatch == "authority":
        snap["approval_sha256"] = ""
    if mismatch == "budget":
        snap["maximum_physical_attempts"] = False
    if mismatch == "delivery":
        delivery["outbox_id"] = str(uuid4())
    if mismatch == "expiry":
        expiry = now + timedelta(hours=24)
    if mismatch == "none":
        assert rehearsals.verify_date_rehearsal(target, None, "a" * 64, expiry) == "a" * 64
    else:
        with pytest.raises(DataValidationError):
            rehearsals.verify_date_rehearsal(target, None, "a" * 64, expiry)
