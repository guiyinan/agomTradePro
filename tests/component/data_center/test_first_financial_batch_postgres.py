"""Exercise the first batch under a single authenticated Owner and a restricted database role."""

import json
import secrets
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import _manifest_sha256
from apps.data_center.infrastructure import financial_first_batch_authority as authority
from apps.data_center.infrastructure import financial_first_batch_runtime as runtime
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    FIRST_BATCH_WORKFLOW,
    verify_trial,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.models import (
    CanonicalPublicationPointerModel,
    FinancialCapacityOwnerApprovalEventModel,
    FinancialFactModel,
    FinancialPublicationCapacityWorkflowModel,
)
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from apps.data_center.management.commands import run_first_financial_batch as command
from core.exceptions import DataValidationError
from tests.component.data_center.test_financial_native_capacity_postgres import (
    _install_native_test_sources,
    _ten_native_operations,
)
from tests.component.data_center.test_financial_native_capacity_postgres import (
    batch_runtime_role as batch_runtime_role,
)
from tests.component.data_center.test_publication_read_snapshot_postgres import (
    _financial_capacity_pg_policy,
)
from tests.unit.data_center.test_financial_capacity_governance import _binding
from tests.unit.data_center.test_first_financial_batch_admission import _first_ten_production_policy


@pytest.mark.django_db(transaction=True)
def test_single_owner_stores_and_independently_reopens_exactly_ten_under_runtime_role(
    monkeypatch, tmp_path, request
):
    assert request.getfixturevalue("batch_runtime_role")["runtime_acl_verified"]
    shared_run, members, operations = _ten_native_operations(monkeypatch)
    _install_native_test_sources(monkeypatch, operations)
    policies = PublicationPolicyRepository()
    policy = policies.get_active("equity.financial.fact") or policies.save(
        _financial_capacity_pg_policy()
    )
    isolated = replace(
        _binding(environment="isolated"),
        provider_name="akshare",
        provider_id=77,
        publication_policy_sha256=policy.content_hash,
        isolation_attestation_sha256="f" * 64,
    )
    password = secrets.token_urlsafe(32)
    owner = get_user_model().objects.create_superuser(username="batch-owner", password=password)
    path = tmp_path / "inputs.json"
    path.write_text("{}", encoding="utf-8")
    inputs = NativeBatchInputs(
        shared_run.config_snapshot_hash,
        FIRST_BATCH_WORKFLOW,
        isolated.candidate_sha,
        None,
        _manifest_sha256(tuple(m.item for m in members)),
        f"django-user:{owner.pk}",
        frozenset(("synthetic.income", "synthetic.undisclosed")),
        tuple(members),
    )
    monkeypatch.setattr(NativeBatchInputs, "load", classmethod(lambda cls, *args, **kw: inputs))
    monkeypatch.setattr(
        command,
        "preflight_financial_capacity_isolation",
        lambda **kw: isolated.isolation_attestation_sha256,
    )
    monkeypatch.setattr(command, "first_batch_binding", lambda *args: isolated)
    monkeypatch.setattr(
        authority,
        "preflight_django_financial_e1_actor_simulated_account",
        Mock(return_value=Mock(spec=["assert_current"])),
    )
    monkeypatch.setattr(runtime, "timezone", SimpleNamespace(now=lambda: shared_run.started_at))
    opts = {
        "environment": "isolated",
        "candidate_sha": isolated.candidate_sha,
        "stdout": StringIO(),
    }
    approval = {
        "inputs": path,
        "sha256": inputs.sha256,
        "owner": owner.username,
        "reason": "Approve the ten test filings, opening rule and disclosure policy for the measured run.",
        "expires_at": timezone.now() + timedelta(hours=1),
    }
    monkeypatch.setattr(command, "getpass", lambda prompt: secrets.token_urlsafe(20))
    with pytest.raises(CommandError, match="authenticate"):
        call_command("run_first_financial_batch", "approve", **opts, **approval)
    assert not FinancialCapacityOwnerApprovalEventModel.objects.exists()
    monkeypatch.setattr(command, "getpass", lambda prompt: password)
    exact = _first_ten_production_policy()
    with monkeypatch.context() as blocked:
        blocked.setattr(
            authority.PublicationPolicyRepository, "get_active", lambda self, key: exact
        )
        blocked.setattr(
            command,
            "first_batch_binding",
            lambda *args: replace(isolated, publication_policy_sha256=exact.content_hash),
        )
        with pytest.raises(CommandError, match="published_at"):
            call_command("run_first_financial_batch", "approve", **opts, **approval)
    assert not FinancialCapacityOwnerApprovalEventModel.objects.exists()
    for _ in range(2):
        ack = json.loads(call_command("run_first_financial_batch", "approve", **opts, **approval))
        assert ack["scope_sha256"] == inputs.scope_sha256()
    assert FinancialCapacityOwnerApprovalEventModel.objects.count() == 1
    with monkeypatch.context() as drift:
        drift.setattr(authority.PublicationPolicyRepository, "get_active", lambda self, key: exact)
        with pytest.raises(CommandError, match="policy differs"):
            call_command("run_first_financial_batch", "run", **opts)
    assert not FinancialPublicationCapacityWorkflowModel.objects.exists()
    assert not FinancialFactModel.objects.exists()
    # The synthetic endpoint receipts were created for this run before the transport was substituted.
    identifiers = iter([UUID(shared_run.run_id)])
    monkeypatch.setattr(runtime, "uuid4", lambda: next(identifiers, uuid4()))
    reports = [
        json.loads(call_command("run_first_financial_batch", "run", **opts)) for _ in range(2)
    ]
    assert reports[0] == reports[1]
    assert reports[0]["reconciled_securities"] == reports[0]["stored_fields"] == 10
    assert reports[0]["reserved_attempts"] == reports[0]["observed_attempts"] == 20
    assert all(op.collector.capture_capacity_pair.call_count == 1 for op in operations.values())
    assert FinancialFactModel.objects.filter(ingested_run_id=shared_run.run_id).count() == 10
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        first_pid = cursor.fetchone()[0]
    receipt = json.loads(call_command("run_first_financial_batch", "verify", **opts))
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        assert first_pid != cursor.fetchone()[0]
    assert receipt["securities_written"] == 10
    assert receipt["physical_requests"] == 20
    assert all(row["missing_metrics"] == ["synthetic.undisclosed"] for row in receipt["slices"])
    production = isolated.for_environment("production").to_dict()
    assert len(verify_trial(receipt, inputs=inputs, binding=production)) == 10
    for key in ("plan_sha256", "originals", "fields"):
        changed = deepcopy(receipt)
        changed["slices"][1][key] = changed["slices"][0][key]
        with pytest.raises(DataValidationError):
            verify_trial(changed, inputs=inputs, binding=production)
    assert not CanonicalPublicationPointerModel.objects.filter(
        dataset_key="equity.financial.fact"
    ).exists()


@pytest.mark.django_db(transaction=True)
def test_date_publication_owner_event_is_separate_expiring_and_revocable(monkeypatch, request):
    """Exercise real grant storage under the batch role with synthetic historical ports."""
    from datetime import timedelta
    from types import SimpleNamespace

    from apps.data_center.infrastructure import financial_date_approval as grants
    from tests.unit.data_center.test_financial_date_approval import _request

    assert request.getfixturevalue("batch_runtime_role")["runtime_acl_verified"]
    owner = get_user_model().objects.create_superuser(
        username="date-grant-test", password=secrets.token_urlsafe(32)
    )
    candidate = _request("isolated")
    source = replace(candidate.source, operator=f"django-user:{owner.pk}")
    candidate = replace(
        candidate, source=source, inputs=replace(candidate.inputs, operator=source.operator)
    )
    now = timezone.now()
    old = {
        "binding": candidate.binding.for_environment("production").to_dict(),
        "owner_id": owner.pk,
        "owner_name": owner.get_username(),
        "expires_at": (now - timedelta(days=1)).isoformat(),
    }
    history = (
        old,
        SimpleNamespace(checkpoint={"run_id": str(candidate.run_id)}),
        SimpleNamespace(started_at=now - timedelta(days=2), finished_at=now - timedelta(days=2)),
    )
    monkeypatch.setattr(grants, "_load_source_lineage", lambda *args, **kwargs: history)
    monkeypatch.setattr(grants, "_actor_guard", lambda *args: Mock(spec=["assert_current"]))
    expiry = now + timedelta(hours=1)
    args = {
        "authenticated_owner_id": owner.pk,
        "owner_name": owner.get_username(),
        "reason": "isolated zero-request test",
        "expires_at": expiry,
        "trial_path": None,
        "trial_sha256": None,
        "release_bundle": None,
        "release_manifest_sha256": None,
        "rehearsal_sha256": None,
    }
    digest = grants.approve_date_publication(candidate, **args)
    record = grants.FinancialCapacityGovernanceRecordModel.objects.get(
        approval_id=grants.date_publication_approval_id(candidate)
    )
    assert (
        record.record["maximum_physical_attempts"] == 0
        and record.record["publication_only"] is True
    )
    # The activation transaction must fence an account change even after the
    # approval verifier releases its nested savepoint.
    peer = connection.copy()
    try:
        table = connection.ops.quote_name(owner._meta.db_table)
        pk = connection.ops.quote_name(owner._meta.pk.column)
        query = f"SELECT {pk} FROM {table} WHERE {pk} = %s FOR UPDATE NOWAIT"
        with peer.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            assert cursor.fetchone()[0] != connection.connection.info.backend_pid
            with transaction.atomic():
                assert grants.verify_date_approval(candidate, lock=True) == digest
                with pytest.raises(OperationalError) as conflict:
                    cursor.execute(query, [owner.pk])
                assert conflict.value.__cause__.sqlstate == "55P03"
            cursor.execute(query, [owner.pk])
            assert cursor.fetchone() == (owner.pk,)
    finally:
        peer.close()
    with pytest.raises(grants.DataValidationError):
        grants.approve_date_publication(candidate, **{**args, "reason": "overwrite"})
    for field in ("fact_sha256", "contract_sha256", "checkpoint_sha256", "source_owner_sha256"):
        with pytest.raises(grants.DataValidationError):
            grants.verify_date_approval(replace(candidate, **{field: "9" * 64}))
    with monkeypatch.context() as clock:
        clock.setattr(grants, "timezone", SimpleNamespace(now=lambda: expiry))
        with pytest.raises(grants.DataValidationError):
            grants.verify_date_approval(candidate)
    grants.FinancialCapacityGovernanceRevocationModel.objects.create(
        governance_record=record, revoked_by=owner.get_username()
    )
    with pytest.raises(grants.DataValidationError):
        grants.verify_date_approval(candidate, lock=True)
    assert (
        grants.FinancialCapacityOwnerApprovalEventModel.objects.filter(
            governance_record=record, record_sha256=digest
        ).count()
        == 1
    )
