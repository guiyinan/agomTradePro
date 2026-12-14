"""Run a failed parent and a retained child through the restricted financial command."""

import json
import secrets
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from hashlib import sha256
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit
from uuid import UUID, uuid4, uuid5

import pytest
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import _manifest_sha256
from apps.data_center.application.financial_e1_capture_use_case import FinancialE1RetainedResponse
from apps.data_center.application.financial_e1_discovery_runner import FinancialNativeCapturePair
from apps.data_center.infrastructure import financial_first_batch_authority as authority
from apps.data_center.infrastructure import financial_first_batch_recovery as recovery
from apps.data_center.infrastructure import financial_first_batch_replay as replay
from apps.data_center.infrastructure.egress_models import EgressRequestAuditModel
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_first_batch_evidence import (
    FIRST_BATCH_WORKFLOW,
    verify_trial,
)
from apps.data_center.infrastructure.financial_first_batch_runtime import FirstFinancialBatch
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    FinancialResponseArtifactRepository,
)
from apps.data_center.infrastructure.financial_response_body_store import FinancialResponseBodyStore
from apps.data_center.infrastructure.models import (
    FinancialCapacityOwnerApprovalEventModel,
    FinancialFactModel,
    FinancialPublicationCapacityWorkflowModel,
    RawAuditModel,
    SyncBatchModel,
    SyncRunModel,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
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
from tests.component.data_center.test_financial_v3_e1_repository_postgres import (
    _SyntheticWitnessBuilder,
)
from tests.component.data_center.test_publication_read_snapshot_postgres import (
    _financial_capacity_pg_policy,
)
from tests.unit.data_center import test_financial_next_session_witness as witness
from tests.unit.data_center.test_financial_capacity_governance import _binding


class LocalPair:
    """Replace provider transport and parsing; retain real encrypted JSON and both audit rows."""

    def __init__(self, template, repository, binding, sends):
        self.template = template
        self.repository = repository
        self.binding = binding
        self.sends = sends

    def capture_capacity_pair(self, plan, *, run, item):
        captures = []
        for request, template in (
            (plan.main_request, self.template.main),
            (plan.balance_request, self.template.balance),
        ):
            payload = {"asset": item.asset_code, "endpoint": request.endpoint, "value": "1.25"}
            body = json.dumps(payload).encode()
            evidence = replace(
                template.retention.reference.evidence,
                response_completed_at=timezone.now(),
                body_size_bytes=len(body),
                body_sha256=sha256(body).hexdigest(),
            )
            capture = uuid4()
            self.sends.append((run.run_id, item.asset_code, request.endpoint))
            EgressRequestAuditModel.objects.create(
                request_id=capture,
                dataset_key=request.dataset_key,
                provider_id=plan.provider_id,
                deployment_region=self.binding.deployment_region,
                rule_id=1,
                attempt=1,
                outcome="success",
                target_host=urlsplit(
                    request.endpoint if "://" in request.endpoint else "https://" + request.endpoint
                ).hostname,
            )
            retention = self.repository.retain(
                capture_id=capture,
                evidence=evidence,
                body=body,
                provider_id=plan.provider_id,
                provider_name=plan.provider_name,
                run_id=UUID(run.run_id),
                request_params={"endpoint": request.endpoint},
                row_count=evidence.response_scope.row_count,
            )
            captures.append(
                FinancialE1RetainedResponse(request, retention, body, plan.provider_id, payload, 1)
            )
        return FinancialNativeCapturePair(
            *captures, self.prepare_retained_candidates(plan, *captures)
        )

    def prepare_retained_candidates(self, plan, main, balance):
        for response, request in ((main, plan.main_request), (balance, plan.balance_request)):
            payload = json.loads(response.raw_body)
            assert (payload["asset"], payload["endpoint"]) == (plan.asset_code, request.endpoint)
        (template,) = self.template.candidates
        ref = main.retention.reference
        row = replace(template.row, artifact_reference=ref)
        observation = type(template.observation).from_raw_value(
            contract=template.observation.contract,
            source_field=template.observation.source_field,
            raw_value=Decimal(main.provider_payload["value"]),
            body_sha256=ref.body_sha256,
            native_row_id=row.native_row_id,
        )
        return (replace(template, row=row, observation=observation),)


def _pid():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def _failed_first_pair(monkeypatch, tmp_path, *, corrected_issuer=False):
    # The filing and calendar dates are synthetic; resolve this calendar at the
    # time of the simulated response so the native witness also covers its clock.
    cutoff = max(witness.KNOWN_AT, timezone.now())
    monkeypatch.setattr(witness, "KNOWN_AT", cutoff)
    monkeypatch.setattr(witness, "CALENDAR_KNOWN_AT", cutoff - timedelta(minutes=2))
    monkeypatch.setattr(
        witness,
        "_calendar_fixture",
        partial(
            witness._calendar_fixture,
            first_seen_at=cutoff - timedelta(minutes=2),
            recorded_at=cutoff - timedelta(minutes=1),
            published_at=cutoff - timedelta(seconds=30),
        ),
    )

    def current_witness(builder, financial_row, *, exchange, calendar_dataset_key):
        assert exchange == "SZSE" and calendar_dataset_key == "equity.trading_calendar"
        base = builder._witness
        stamp = max(base.known_at, financial_row.artifact_reference.evidence.response_completed_at)
        availability = replace(
            base.availability,
            known_at=stamp,
            calendar=replace(base.availability.calendar, known_at=stamp),
        )
        return replace(base, financial_row=financial_row, availability=availability)

    monkeypatch.setattr(_SyntheticWitnessBuilder, "__call__", current_witness)
    # Use the existing filing, qualification and C2 witness fixtures. Roll back their staged
    # audits: the transport below creates each real database row only when the runner sends.
    with transaction.atomic():
        seed, members, operations = _ten_native_operations(monkeypatch)
        transaction.set_rollback(True)
    actual_members = tuple(members)
    if corrected_issuer:
        # The provider and its real retained response still contain 1.25 for this security.
        member = members[4]
        (metric,) = member.fields
        members[4] = replace(
            member, fields={metric: replace(member.fields[metric], value=Decimal("1.26"))}
        )
    policies = PublicationPolicyRepository()
    policy = policies.get_active("equity.financial.fact") or policies.save(
        _financial_capacity_pg_policy()
    )
    old = replace(
        _binding("isolated"),
        provider_id=77,
        provider_name="akshare",
        publication_policy_sha256=policy.content_hash,
    )
    new = replace(old, candidate_sha="b" * 40, isolation_attestation_sha256="e" * 64)
    password = secrets.token_urlsafe(32)
    owner = get_user_model().objects.create_superuser(
        username="retained-batch-owner", password=password
    )
    inputs = NativeBatchInputs(
        seed.config_snapshot_hash,
        FIRST_BATCH_WORKFLOW,
        old.candidate_sha,
        None,
        _manifest_sha256(tuple(m.item for m in members)),
        f"django-user:{owner.pk}",
        frozenset(("synthetic.income", "synthetic.undisclosed")),
        tuple(members),
    )
    child_inputs = replace(inputs, candidate_sha=new.candidate_sha, sha256="9" * 64)
    successor = replace(new, candidate_sha="c" * 40, isolation_attestation_sha256="d" * 64)
    corrected_inputs = replace(
        inputs, candidate_sha=successor.candidate_sha, sha256="8" * 64, members=actual_members
    )
    final = replace(successor, candidate_sha="f" * 40, isolation_attestation_sha256="c" * 64)
    final_inputs = replace(corrected_inputs, candidate_sha=final.candidate_sha, sha256="7" * 64)
    requalified = replace(final, candidate_sha="e" * 40, isolation_attestation_sha256="2" * 64)
    requalified_inputs = replace(
        final_inputs, candidate_sha=requalified.candidate_sha, sha256="3" * 64
    )
    paths = {}
    by_candidate = {
        old.candidate_sha: inputs,
        new.candidate_sha: child_inputs,
        successor.candidate_sha: corrected_inputs,
        final.candidate_sha: final_inputs,
        requalified.candidate_sha: requalified_inputs,
    }
    for candidate, data in by_candidate.items():
        path = tmp_path / (candidate + ".json")
        path.write_text("{}", encoding="utf-8")
        paths[path] = data
    monkeypatch.setattr(
        NativeBatchInputs, "load", classmethod(lambda cls, path, *a, **kw: paths[path])
    )
    monkeypatch.setattr(command, "getpass", lambda prompt: password)
    monkeypatch.setattr(command, "preflight_financial_capacity_isolation", lambda **kw: "f" * 64)
    monkeypatch.setattr(
        command,
        "first_batch_binding",
        lambda env, sha, att: {
            x.candidate_sha: x for x in (old, new, successor, final, requalified)
        }[sha],
    )
    monkeypatch.setattr(
        authority,
        "preflight_django_financial_e1_actor_simulated_account",
        Mock(return_value=Mock(spec=["assert_current"])),
    )
    config = {
        "root": tmp_path / "originals",
        "encryption_key": Fernet.generate_key(),
        "encryption_key_ref": "test://retained",
        "encryption_key_version": "1",
        "max_body_bytes": 4096,
    }
    repository = FinancialResponseArtifactRepository(
        FinancialResponseBodyStore(**config), RawAuditRepository()
    )
    monkeypatch.setattr(
        recovery,
        "resolve_financial_response_artifact_config",
        lambda **kw: SimpleNamespace(**config),
    )
    monkeypatch.setattr(
        replay, "resolve_financial_response_artifact_config", lambda **kw: SimpleNamespace(**config)
    )
    sends = []
    for code, op in operations.items():
        operations[code] = replace(
            op,
            collector=LocalPair(
                op.collector.capture_capacity_pair.return_value, repository, old, sends
            ),
        )
    _install_native_test_sources(monkeypatch, operations)

    def invoke(action, binding, **kwargs):
        if action == "approve":
            path = tmp_path / (binding.candidate_sha + ".json")
            kwargs.update(
                inputs=path,
                sha256=paths[path].sha256,
                owner=owner.username,
                expires_at=timezone.now() + timedelta(hours=1),
                reason="Approve this isolated recovery regression.",
            )
        return json.loads(
            call_command(
                "run_first_financial_batch",
                action,
                environment="isolated",
                candidate_sha=binding.candidate_sha,
                stdout=StringIO(),
                **kwargs,
            )
        )

    invoke("approve", old)
    first = members[0].item.asset_code
    # Fail at the real preview boundary, after retention and before the first fact transaction.
    with monkeypatch.context() as fault:
        fault.setattr(
            type(operations[first].writer),
            "preview_capacity_slice",
            Mock(
                side_effect=DataValidationError(
                    "Fixture opening-rule reread failed.",
                    code="FIN_AVAILABILITY_GOVERNANCE_SOURCE_CHANGED",
                )
            ),
        )
        with pytest.raises(CommandError) as exc:
            invoke("run", old)
    failed = json.loads(str(exc.value))
    assert (
        failed["status"] == "failed"
        and failed["reason"] == "FIN_AVAILABILITY_GOVERNANCE_SOURCE_CHANGED"
    )
    assert (
        failed["stored_fields"] == 0
        and failed["observed_attempts"] == failed["reserved_attempts"] == 2
    )
    parent = UUID(failed["run_id"])
    child = uuid5(parent, "financial.first-ten-isolated-recovery.v1")
    parent_rows = RawAuditModel.objects.filter(run_id=parent).order_by("pk")
    pins = list(parent_rows.values_list("pk", "content_hash"))
    assert len(sends) == len(pins) == 2
    assert not FinancialFactModel.objects.filter(ingested_run_id=parent).exists()
    event = FinancialCapacityOwnerApprovalEventModel.objects.select_related(
        "governance_record"
    ).get(governance_record__approval_id=FIRST_BATCH_WORKFLOW + ":isolated")
    checkpoint = DjangoFinancialCapacityCheckpointRepository().get(FIRST_BATCH_WORKFLOW)
    source_run = SyncRunModel.objects.get(pk=parent)
    assert event.approved_at <= source_run.started_at == checkpoint.started_at
    expires = datetime.fromisoformat(event.governance_record.record["expires_at"])
    for completed_at in parent_rows.values_list("fetched_at", flat=True):
        assert source_run.started_at <= completed_at <= source_run.finished_at
        assert completed_at < expires

    def parent_state():
        return (
            SyncRunModel.objects.filter(pk=parent).values().get(),
            list(SyncBatchModel.objects.filter(run_id=parent).values()),
            FinancialPublicationCapacityWorkflowModel.objects.filter(
                workflow_id=FIRST_BATCH_WORKFLOW
            )
            .values()
            .get(),
        )

    return SimpleNamespace(
        invoke=invoke,
        parent=parent,
        child=child,
        new=new,
        successor=successor,
        final=final,
        final_inputs=final_inputs,
        requalified=requalified,
        child_inputs=child_inputs,
        parent_state=parent_state,
        sends=sends,
        operations=operations,
        members=members,
        parent_rows=parent_rows,
        pins=pins,
        corrected_inputs=corrected_inputs,
        paths=paths,
    )


@pytest.mark.django_db(transaction=True)
def test_retained_parent_pair_and_eighteen_new_requests(monkeypatch, tmp_path, batch_runtime_role):
    assert batch_runtime_role["runtime_acl_verified"]
    case = _failed_first_pair(monkeypatch, tmp_path)
    invoke, parent, child, new, child_inputs = (
        case.invoke,
        case.parent,
        case.child,
        case.new,
        case.child_inputs,
    )
    parent_state, sends, operations, members = (
        case.parent_state,
        case.sends,
        case.operations,
        case.members,
    )
    parent_rows, pins = case.parent_rows, case.pins
    sealed = parent_state()
    invoke("approve", new, recover_from=parent)
    result = invoke("run", new, recover_from=parent)
    assert (
        result["run_id"] == str(child)
        and result["reconciled_securities"] == result["stored_fields"] == 10
    )
    assert result["observed_attempts"] == result["reserved_attempts"] == 18
    assert invoke("run", new, recover_from=parent) == result
    assert Counter(r for r, _, _ in sends) == {str(parent): 2, str(child): 18}
    assert Counter(asset for _, asset, _ in sends) == {m.item.asset_code: 2 for m in members}
    pid = _pid()
    receipt = invoke("verify", new, recover_from=parent)
    assert pid != _pid()
    assert receipt["schema"] == "financial.first-ten-isolated-write.v2"
    assert [
        receipt[k]
        for k in (
            "physical_requests",
            "prior_physical_requests",
            "reused_responses",
            "cumulative_physical_requests",
        )
    ] == [18, 2, 2, 20]
    assert (
        len(
            verify_trial(
                receipt, inputs=child_inputs, binding=new.for_environment("production").to_dict()
            )
        )
        == 10
    )
    assert set(
        FinancialFactModel.objects.filter(ingested_run_id=child).values_list(
            "asset_code", flat=True
        )
    ) == set(operations)
    for i, (member, row) in enumerate(zip(members, receipt["slices"], strict=True)):
        acquisition = parent if i == 0 else child
        assert row["asset_code"] == member.item.asset_code
        assert row["acquisition_run_id"] == str(acquisition) and row["new_physical_requests"] == (
            0 if i == 0 else 2
        )
        assert row["missing_metrics"] == ["synthetic.undisclosed"]
        (field,) = row["fields"]
        assert Decimal(field["canonical_value"]) == Decimal("1.25")
        assert FinancialFactModel.objects.filter(
            pk=field["fact_pk"], ingested_run_id=child, asset_code=row["asset_code"]
        ).exists()
        for endpoint, original in row["originals"].items():
            audit = RawAuditModel.objects.get(pk=original["raw_audit_id"])
            assert (
                audit.run_id == audit.ingested_run_id == acquisition
                and audit.request_params["endpoint"] == endpoint
            )
            assert (
                EgressRequestAuditModel.objects.filter(
                    request_id=original["capture_id"], outcome="success", attempt=1
                ).count()
                == 1
            )
    assert parent_state() == sealed and list(parent_rows.values_list("pk", "content_hash")) == pins
    assert RawAuditModel.objects.filter(run_id=child).count() == 18
    assert len(sends) == 20


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("continued", [False, True], ids=["five-pairs", "eight-pairs"])
def test_reviewed_replay_reopens_five_pairs_and_writes_all_ten(
    monkeypatch, tmp_path, batch_runtime_role, continued
):
    assert batch_runtime_role["runtime_acl_verified"]
    case = _failed_first_pair(monkeypatch, tmp_path, corrected_issuer=True)
    invoke = case.invoke
    invoke("approve", case.new, recover_from=case.parent)
    with pytest.raises(CommandError) as failure:
        invoke("run", case.new, recover_from=case.parent)
    failed = json.loads(str(failure.value))
    assert (
        failed["run_id"],
        failed["reconciled_securities"],
        failed["stored_fields"],
        failed["reason"],
    ) == (str(case.child), 4, 4, "financial_native_issuer_value_mismatch")
    assert Counter(r for r, _, _ in case.sends) == {str(case.parent): 2, str(case.child): 8}
    original_facts = list(
        FinancialFactModel.objects.filter(ingested_run_id=case.child).values_list(
            "id", "asset_code", "value"
        )
    )
    before = [
        case.parent_state(),
        list(
            RawAuditModel.objects.filter(run_id=case.child)
            .order_by("pk")
            .values_list("pk", "content_hash")
        ),
    ]
    options = {"replay_reviewed_from": case.child}
    previous = {"previous_inputs": tmp_path / (case.new.candidate_sha + ".json")}
    with pytest.raises(CommandError, match="clean trial database"):
        invoke("approve", case.successor, **options, **previous)
    assert len(original_facts) == 4
    # Model the fresh target's pre-trial financial table. The source checkpoints, runs,
    # original audits, bodies and Owner events are real throughout this PostgreSQL test.
    FinancialFactModel.objects.filter(pk__in=[r[0] for r in original_facts]).delete()
    assert RawAuditModel.objects.filter(run_id__in=(case.parent, case.child)).count() == 10
    assert not FinancialFactModel.objects.filter(ingested_run_id=case.child).exists()
    invoke("approve", case.successor, **options, **previous)
    writer = uuid5(case.child, "financial-first-ten-reviewed-replay.v1")
    if continued:
        _continue_after_integer_readback_failure(case, monkeypatch, tmp_path, writer)
        return
    result = invoke("run", case.successor, **options)
    assert (
        result["run_id"] == str(writer)
        and result["reconciled_securities"] == result["stored_fields"] == 10
    )
    assert result["observed_attempts"] == result["prior_physical_requests"] == 10
    assert result["cumulative_confirmed_attempts"] == 20
    assert invoke("run", case.successor, **options) == result
    backend = _pid()
    receipt = invoke("verify", case.successor, **options)
    assert _pid() != backend and receipt["schema"] == "financial.first-ten-isolated-write.v3"
    assert (
        len(
            verify_trial(
                receipt,
                inputs=case.corrected_inputs,
                binding=case.successor.for_environment("production").to_dict(),
            )
        )
        == 10
    )
    assert (
        len({ref["capture_id"] for row in receipt["slices"] for ref in row["originals"].values()})
        == 20
    )
    for i, row in enumerate(receipt["slices"]):
        acquisition = case.parent if i == 0 else case.child if i < 5 else writer
        assert row["writer_run_id"] == str(writer) and row["acquisition_run_id"] == str(acquisition)
        assert row["new_physical_requests"] == (0 if i < 5 else 2)
        for ref in row["originals"].values():
            assert RawAuditModel.objects.get(pk=ref["raw_audit_id"]).run_id == acquisition
        for field in row["fields"]:
            assert FinancialFactModel.objects.filter(
                pk=field["fact_pk"], asset_code=row["asset_code"], ingested_run_id=writer
            ).exists()
    assert before == [
        case.parent_state(),
        list(
            RawAuditModel.objects.filter(run_id=case.child)
            .order_by("pk")
            .values_list("pk", "content_hash")
        ),
    ]
    assert Counter(asset for _, asset, _ in case.sends) == {
        m.item.asset_code: 2 for m in case.members
    }


def _continue_after_integer_readback_failure(case, monkeypatch, tmp_path, source):
    original = FirstFinancialBatch.check_forecast

    def fail_eighth(runtime, member, proposed, qualifications):
        if member.item.asset_code == case.members[7].item.asset_code:
            raise DataValidationError(
                "Fixture rejected a whole amount.", code="FINANCIAL_E1_WRITE_READBACK_FAILED"
            )
        return original(runtime, member, proposed, qualifications)

    with monkeypatch.context() as fault:
        fault.setattr(FirstFinancialBatch, "check_forecast", fail_eighth)
        with pytest.raises(CommandError) as stopped:
            case.invoke("run", case.successor, replay_reviewed_from=case.child)
    terminal = json.loads(str(stopped.value))
    assert (terminal["run_id"], terminal["stored_fields"], terminal["observed_attempts"]) == (
        str(source),
        7,
        6,
    )
    previous = {"previous_inputs": tmp_path / (case.successor.candidate_sha + ".json")}
    options = {"replay_reviewed_from": source}
    with pytest.raises(CommandError):
        case.invoke("approve", case.final, **options, **previous)
    # A fresh trial inherits the authenticated history and the pre-write financial table.
    old_rows = FinancialFactModel.objects.filter(ingested_run_id=source)
    assert old_rows.count() == 7
    old_rows.delete()
    assert len(case.sends) == 16
    case.invoke("approve", case.final, **options, **previous)
    result = case.invoke("run", case.final, **options)
    writer = uuid5(source, "financial-first-ten-reviewed-replay.v1")
    assert (result["run_id"], result["reconciled_securities"], result["observed_attempts"]) == (
        str(writer),
        10,
        4,
    )
    assert case.invoke("run", case.final, **options) == result
    backend = _pid()
    receipt = case.invoke("verify", case.final, **options)
    assert _pid() != backend
    assert (
        len(
            verify_trial(
                receipt,
                inputs=case.final_inputs,
                binding=case.final.for_environment("production").to_dict(),
            )
        )
        == 10
    )
    assert (
        receipt["physical_requests"],
        receipt["reused_responses"],
        receipt["cumulative_physical_requests"],
    ) == (4, 16, 20)
    acquisitions = [case.parent] + [case.child] * 4 + [source] * 3 + [writer] * 2
    for i, (item, acquisition) in enumerate(zip(receipt["slices"], acquisitions, strict=True)):
        assert item["acquisition_run_id"] == str(acquisition)
        assert item["writer_run_id"] == str(writer)
        assert item["new_physical_requests"] == (0 if i < 8 else 2)
        assert all(
            RawAuditModel.objects.get(pk=p["raw_audit_id"]).run_id == acquisition
            for p in item["originals"].values()
        )
        assert all(
            FinancialFactModel.objects.get(pk=p["fact_pk"]).ingested_run_id == writer
            for p in item["fields"]
        )
    assert Counter(asset for _, asset, _ in case.sends) == {
        m.item.asset_code: 2 for m in case.members
    }
    _requalify_completed_trial(case, tmp_path, writer, receipt, acquisitions)


def _requalify_completed_trial(case, tmp_path, source, source_receipt, acquisitions):
    receipt_path = tmp_path / "completed-v3.json"
    original = json.dumps(source_receipt, sort_keys=True).encode()
    receipt_path.write_bytes(original)
    digest = sha256(original).hexdigest()
    previous = {
        "previous_inputs": tmp_path / (case.final.candidate_sha + ".json"),
        "isolated_receipt": receipt_path,
        "isolated_receipt_sha256": digest,
    }
    options = {"replay_reviewed_from": source}
    audits = list(RawAuditModel.objects.order_by("pk").values_list("pk", "content_hash"))
    with pytest.raises(CommandError):
        case.invoke("approve", case.requalified, **previous, **options)
    FinancialFactModel.objects.filter(ingested_run_id=source).delete()
    with pytest.raises(CommandError):
        case.invoke(
            "approve",
            case.requalified,
            **(previous | {"isolated_receipt_sha256": "0" * 64}),
            **options,
        )
    altered = json.loads(original)
    altered["slices"][-1]["forecast_sha256"] = "f" * 64
    altered_path = tmp_path / "changed-v3.json"
    altered_path.write_bytes(json.dumps(altered, sort_keys=True).encode())
    with pytest.raises(CommandError):
        case.invoke(
            "approve",
            case.requalified,
            **(
                previous
                | {
                    "isolated_receipt": altered_path,
                    "isolated_receipt_sha256": sha256(altered_path.read_bytes()).hexdigest(),
                }
            ),
            **options,
        )
    case.invoke("approve", case.requalified, **previous, **options)
    result = case.invoke("run", case.requalified, **options)
    writer = uuid5(source, "financial-first-ten-reviewed-replay.v1")
    assert result["run_id"] == str(writer) and result["reconciled_securities"] == 10
    assert result["reserved_attempts"] == result["observed_attempts"] == 0
    assert case.invoke("run", case.requalified, **options) == result
    backend = _pid()
    receipt = case.invoke("verify", case.requalified, **options)
    assert _pid() != backend and receipt["schema"] == "financial.first-ten-isolated-write.v4"
    assert receipt["retained_source_set"]["completed_trial_sha256"] == digest
    assert (
        receipt["prior_physical_requests"]
        == receipt["reused_responses"]
        == receipt["cumulative_physical_requests"]
        == 20
    )
    assert [row["acquisition_run_id"] for row in receipt["slices"]] == list(map(str, acquisitions))
    assert all(
        row["writer_run_id"] == str(writer) and row["new_physical_requests"] == 0
        for row in receipt["slices"]
    )
    assert set(
        FinancialFactModel.objects.filter(ingested_run_id=writer).values_list(
            "asset_code", flat=True
        )
    ) == set(case.operations)
    assert audits == list(RawAuditModel.objects.order_by("pk").values_list("pk", "content_hash"))
    assert len(case.sends) == 20
