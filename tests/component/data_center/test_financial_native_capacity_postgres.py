"""Exercise the native formal slice with PostgreSQL, local source doubles and zero provider egress."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.utils import timezone

from apps.audit.infrastructure.system_audit_models import SystemAuditEventModel
from apps.audit.infrastructure.system_audit_outbox_models import SystemAuditOutboxModel
from apps.data_center.application.financial_capacity_contracts import _manifest_sha256
from apps.data_center.application.financial_capacity_models import FinancialPublicationSlice
from apps.data_center.application.financial_capacity_ports import (
    InMemoryFinancialCapacityCheckpointRepository,
)
from apps.data_center.application.financial_e1_discovery_runner import (
    FinancialE1DiscoveryRunResult,
    FinancialNativeCapturePair,
)
from apps.data_center.domain.financial_e1_execution_plan import (
    FinancialE1OfficialSourceProfilePin,
    FinancialE1PinnedExecutionPlan,
)
from apps.data_center.infrastructure import financial_native_batch_readback as readback
from apps.data_center.infrastructure import financial_native_capacity_publication as publication
from apps.data_center.infrastructure import financial_native_capacity_runtime as runtime
from apps.data_center.infrastructure import (
    financial_reviewed_batch_publication as batch_publication,
)
from apps.data_center.infrastructure.control_plane_repositories import (
    SyncBatchRepository,
    SyncCheckpointRepository,
    SyncRunRepository,
)
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_capacity_publisher_runtime import (
    AtomicFinancialPolicyV3Publisher,
)
from apps.data_center.infrastructure.financial_e1_discovery_composition import (
    DjangoFinancialNativeOperation,
)
from apps.data_center.infrastructure.financial_fact_repository import FinancialFactRepository
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    IssuerFieldValue,
    NativeBatchInputs,
    NativeBatchMember,
)
from apps.data_center.infrastructure.financial_publication_capacity_runtime import (
    ControlledAkshareFinancialCapacitySliceRunner,
)
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    reference_from_audit,
)
from apps.data_center.infrastructure.financial_reviewed_batch_publication import (
    reviewed_financial_batch_publication,
)
from apps.data_center.infrastructure.financial_scope_capacity_import_authority import (
    DjangoFinancialScopeCapacityImportAuthoritySource,
)
from apps.data_center.infrastructure.models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
    FinancialFactModel,
    PublicationMemberModel,
)
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from core.exceptions import DataFetchError, DataValidationError
from tests.component.data_center.test_financial_v3_e1_repository_postgres import (
    _AcceptSyntheticV3,
    _build_setup,
    _require_postgres,
)
from tests.component.data_center.test_publication_read_snapshot_postgres import (
    _financial_capacity_pg_policy,
    _patch_financial_capacity_activation_runtime,
)
from tests.support.ash07_native_runtime_role import isolated_ash07_runtime_role
from tests.unit.data_center import test_financial_next_session_witness as witness
from tests.unit.data_center.test_financial_e1_discovery_replay import _plan
from tests.unit.data_center.test_financial_publication_capacity_workflow import (
    _Publisher,
    _start_formal_replay_workflow,
)

pytestmark = pytest.mark.django_db(
    transaction=True, available_apps=["apps.data_center", "apps.audit"]
)


@pytest.mark.parametrize(
    "case",
    [
        "complete",
        "source_timestamp_required",
        "disclosure_gap",
        "scope_denied",
        "wrong_issuer_value",
        "balance_failed",
        "capture_unconfirmed",
    ],
)
def test_formal_runtime_uses_native_pair_commits_forecast_and_blocks_incomplete_publication(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _exercise_formal_runtime(case, tmp_path, monkeypatch)


@pytest.mark.django_db(transaction=True)
def test_full_native_activation_rechecks_writer_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, batch_runtime_role
) -> None:
    """Use the constrained runtime role for activation and new-connection recovery."""
    assert batch_runtime_role["runtime_acl_verified"]
    _exercise_formal_runtime("activation", tmp_path, monkeypatch)


def _exercise_formal_runtime(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _require_postgres()
    setup = _build_setup(batch_size=1, issuer_sha256="d" * 64)
    run_id = UUID(setup.run.run_id)
    q = setup.candidate.qualification
    row = setup.candidate.row
    item = FinancialPublicationSlice(row.asset_code, row.notice_date)
    template = _plan()
    scope = {"request_asset_code": row.asset_code, "request_period_end": row.period_end}
    plan = replace(
        template,
        asset_code=row.asset_code,
        period_end=row.period_end,
        provider_id=77,
        exchange="SZSE",
        qualification_identities=(q.identity,),
        main_request=replace(template.main_request, **scope),
        balance_request=replace(template.balance_request, **scope),
    )
    pinned = FinancialE1PinnedExecutionPlan(
        631,
        plan,
        FinancialE1OfficialSourceProfilePin("test-profile", "v1", "SZSE", "exchange", "b" * 64),
        "a" * 64,
    )
    value = Decimal("1.26" if case == "wrong_issuer_value" else "1.25")
    field = IssuerFieldValue(q.identity, q.contract.canonical_unit, value, "exact")
    member = NativeBatchMember(item, pinned, "d" * 64, {q.contract.metric_code: field})

    workflow_id = f"native-test-{run_id}"
    baseline, _, _, _, _ = _start_formal_replay_workflow(
        workflow_id=workflow_id,
        checkpoint_repository=InMemoryFinancialCapacityCheckpointRepository(),
        publisher=_Publisher(),
    )
    original = baseline.get_checkpoint(workflow_id)
    assert original is not None and original.scope_capacity_import_id is not None
    policies = PublicationPolicyRepository()
    template_policy = _financial_capacity_pg_policy()
    if case == "source_timestamp_required":
        template_policy = replace(
            template_policy,
            required_evidence=(*template_policy.required_evidence, "published_at"),
        )
    policy = policies.get_active("equity.financial.fact") or policies.save(template_policy)
    binding = replace(
        original.binding,
        provider_id=77,
        provider_name="akshare",
        publication_policy_sha256=policy.content_hash,
    )
    manifest = (item,)
    required = {q.contract.metric_code}
    if case == "disclosure_gap":
        required.add("undisclosed_metric")
        manifest = tuple(sorted((item, replace(item, asset_code="000000.SZ"))))
    inputs = NativeBatchInputs(
        setup.run.config_snapshot_hash,
        workflow_id,
        binding.candidate_sha,
        original.scope_capacity_import_id,
        _manifest_sha256(manifest),
        "django-user:test",
        frozenset(required),
        (member,),
    )
    pin = (tmp_path / "mounted.json", inputs.sha256)
    monkeypatch.setattr(runtime, "current_native_batch_pin", lambda: pin)
    monkeypatch.setattr(NativeBatchInputs, "load", staticmethod(lambda path, sha: inputs))
    authority = Mock()
    authority.validate_current.return_value = "scope_revoked" if case == "scope_denied" else None
    checkpoints = DjangoFinancialCapacityCheckpointRepository(
        scope_capacity_import_authority_source=authority
    )
    proposed = replace(
        original,
        manifest=manifest,
        manifest_count=len(manifest),
        manifest_sha256=inputs.manifest_sha256,
        binding=binding,
        started_at=setup.run.started_at,
        run_id=str(run_id),
    )
    native = runtime.DjangoNativeFinancialCapacity(checkpoints=checkpoints, authority=authority)
    if case == "source_timestamp_required":
        assert "published_at" in policy.required_evidence
        with pytest.raises(DataValidationError) as denied:
            native.preflight_manifest(proposed)
        assert denied.value.code == "financial_native_source_timestamp_required"
        assert checkpoints.get(workflow_id) is None
        assert not authority.mock_calls
        assert not FinancialFactModel.objects.filter(ingested_run_id=run_id).exists()
        return
    started = checkpoints.create(proposed)
    checkpoint = checkpoints.save(
        replace(
            started,
            in_flight_slice_index=0,
            in_flight_claim_token=str(uuid4()),
            in_flight_claim_expires_at=timezone.now() + timedelta(minutes=10),
            reserved_provider_requests=2,
        ),
        expected_revision=started.revision,
    )
    collector = Mock()

    def retained(request, audit):
        return SimpleNamespace(
            request=request,
            observed_attempts=1,
            retention=SimpleNamespace(reference=reference_from_audit(audit), audit=audit),
        )

    collector.capture_capacity_pair.return_value = FinancialNativeCapturePair(
        retained(plan.main_request, setup.main_audit),
        retained(plan.balance_request, setup.balance_audit),
        (setup.candidate,),
    )
    if case == "capture_unconfirmed":
        collector.capture_capacity_pair.side_effect = OSError("Synthetic disconnect after dispatch")
    if case == "balance_failed":
        collector.capture_capacity_pair.return_value = FinancialE1DiscoveryRunResult(
            "failed",
            1,
            0,
            1,
            0,
            "a" * 64,
            (q.identity,),
            (str(row.artifact_reference.capture_id),),
            "BALANCE_FAILED",
            2,
        )
    operation = DjangoFinancialNativeOperation(
        collector,
        setup.writer,
        FinancialFactRepository(v3_evidence_verifier=_AcceptSyntheticV3()),
        SimpleNamespace(qualifications=(q,)),
    )
    monkeypatch.setattr(
        runtime,
        "preflight_django_financial_e1_actor_simulated_account",
        Mock(return_value=Mock(spec=["assert_current"])),
    )
    monkeypatch.setattr(
        publication,
        "preflight_django_financial_e1_actor_simulated_account",
        Mock(return_value=Mock(spec=["assert_current"])),
    )
    monkeypatch.setattr(runtime, "issuer_operation", Mock(return_value=operation))
    monkeypatch.setattr(publication, "FinancialNativeFactRuntime", Mock())
    monkeypatch.setattr(publication, "build_financial_e1_preflight_loader", Mock())
    monkeypatch.setattr(
        publication,
        "pinned_source_repository",
        Mock(return_value=(operation.selection, operation.repository)),
    )
    runner = ControlledAkshareFinancialCapacitySliceRunner(native_capacity=native)
    assert native.select(checkpoint, 0) == item
    attempt = runner.execute(binding=binding, item=item, run_id=run_id)
    if case == "capture_unconfirmed":
        assert (
            attempt.observed_provider_requests is None
            and attempt.error_code == "financial_native_capture_outcome_indeterminate"
        )
        assert (
            attempt.result.stored == 0
            and not FinancialFactModel.objects.filter(ingested_run_id=run_id).exists()
        )
        assert (
            runner.execute(binding=binding, item=item, run_id=run_id).observed_provider_requests
            == 0
        )
        assert collector.capture_capacity_pair.call_count == 1
        return
    assert attempt.observed_provider_requests == (0 if case == "scope_denied" else 2)
    if case in ("scope_denied", "wrong_issuer_value", "balance_failed"):
        assert (
            attempt.evidence is None
            and attempt.result.stored == 0
            and attempt.result.outcome == "failed"
        )
        assert not FinancialFactModel.objects.filter(ingested_run_id=run_id).exists()
        assert collector.capture_capacity_pair.call_count == int(case != "scope_denied")
        if case == "balance_failed":
            second = runner.execute(binding=binding, item=item, run_id=run_id)
            assert (
                second.observed_provider_requests == 0
                and collector.capture_capacity_pair.call_count == 1
            )
        return
    evidence = attempt.evidence
    assert evidence is not None, attempt.error_code
    assert evidence.manifest_ordinal == manifest.index(item)
    assert attempt.result.stored == 1 and attempt.result.atomic_fact_write_count == 1
    assert (evidence.main.raw_audit_id, evidence.balance.raw_audit_id) == (
        setup.main_audit_id,
        setup.balance_audit_id,
    )
    assert attempt.has_verified_metric_gaps == (case == "disclosure_gap")
    (batch,) = SyncBatchRepository().list_for_run(str(run_id))
    assert (
        SyncCheckpointRepository().latest_for_batch(batch.batch_id).cursor_value
        == evidence.forecast_sha256
    )
    stored = SyncRunRepository().get(str(run_id))
    assert stored is not None and stored.outcome == attempt.result.outcome and stored.finished_at
    saved = checkpoints.save(
        checkpoint.record_reconciled_slice(attempt),
        expected_revision=checkpoint.revision,
    )
    assert (
        checkpoints.stream_evidence(workflow_id) == (evidence,) and native.select(saved, 1) is None
    )
    if case == "disclosure_gap":
        with pytest.raises(DataFetchError):
            publication.NativeFinancialPublicationSelection.verify(
                native, binding, run_id, (evidence,)
            )
    else:
        selected = publication.NativeFinancialPublicationSelection.verify(
            native, binding, run_id, (evidence,)
        )
        refs = selected.list_current_publication_candidates((item.asset_code,))
        assert len(refs) == 1 and refs[0].fact_pk == str(
            FinancialFactModel.objects.get(ingested_run_id=run_id).pk
        )
        publisher = AtomicFinancialPolicyV3Publisher(native_capacity=native)
        intent = publisher.begin_activation(binding=binding, run_id=run_id, evidence=(evidence,))
        plan = publisher.stage(
            binding=binding,
            intent=intent,
            asset_codes=(item.asset_code,),
            manifest_sha256=inputs.manifest_sha256,
        )
        assert (
            publisher.stage(
                binding=binding,
                intent=intent,
                asset_codes=(item.asset_code,),
                manifest_sha256=inputs.manifest_sha256,
            )
            == plan
        )
        member_row = PublicationMemberModel.objects.get(
            publication_id=plan.candidate_publication_id
        )
        assert (member_row.fact_pk, member_row.fact_content_hash) == (
            refs[0].fact_pk,
            refs[0].fact_content_hash,
        )
        assert not CanonicalPublicationPointerModel.objects.filter(
            publication_id=plan.candidate_publication_id
        ).exists()
        if case != "activation":
            return
        # A sealed candidate alone must not authorize an activation after writer ledger drift.
        _patch_financial_capacity_activation_runtime(monkeypatch)
        original_cursor = SyncCheckpointRepository().latest_for_batch(batch.batch_id)
        assert original_cursor is not None
        with monkeypatch.context() as drift:
            drift.setattr(SyncCheckpointRepository, "latest_for_batch", Mock(return_value=None))
            with pytest.raises(DataFetchError) as denied:
                publisher.begin_activation(binding=binding, run_id=run_id, evidence=(evidence,))
            assert denied.value.code == "financial_native_publication_incomplete"
            with pytest.raises(DataFetchError) as denied:
                publisher.stage(
                    binding=binding,
                    intent=intent,
                    asset_codes=(item.asset_code,),
                    manifest_sha256=inputs.manifest_sha256,
                )
            assert denied.value.code == "financial_native_publication_incomplete"
        with pytest.raises(DataFetchError) as denied:
            publisher.activate(binding=binding, plan=replace(plan, manifest_sha256="7" * 64))
        assert denied.value.code == "financial_native_publication_incomplete"
        for source, method, altered in (
            (SyncCheckpointRepository, "latest_for_batch", None),
            (SyncCheckpointRepository, "latest_for_batch", replace(original_cursor, processed=0)),
            (SyncBatchRepository, "get_by_idempotency_key", replace(batch, validated=0)),
            (SyncRunRepository, "get", None),
            (SyncRunRepository, "get", replace(stored, trigger="other")),
            (SyncRunRepository, "get", replace(stored, fetched=1)),
            (type(checkpoints), "get", replace(saved, typed_evidence_count=0)),
        ):
            with monkeypatch.context() as drift:
                drift.setattr(source, method, Mock(return_value=altered))
                with pytest.raises(DataFetchError) as denied:
                    publisher.activate(binding=binding, plan=plan)
                assert denied.value.code == "financial_native_publication_incomplete"
            assert not CanonicalPublicationPointerModel.objects.filter(
                publication_id=plan.candidate_publication_id
            ).exists()
        assert publisher.activate(binding=binding, plan=plan) == plan.candidate_publication_hash
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            writer_pid = cursor.fetchone()[0]
        connection.close()
        with transaction.atomic(durable=True):
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cursor.execute("SELECT pg_backend_pid(), current_setting('transaction_read_only')")
                reader_pid, mode = cursor.fetchone()
                assert reader_pid != writer_pid and mode == "on"
            assert publisher.activate(binding=binding, plan=plan) == plan.candidate_publication_hash
            pointer = CanonicalPublicationPointerModel.objects.get(
                dataset_key="equity.financial.fact", publication_key="current"
            )
            assert str(pointer.publication_id) == plan.candidate_publication_id
            assert pointer.publication_hash == plan.candidate_publication_hash
            assert pointer.activation_id == str(intent.activation_id)
            fact = FinancialFactModel.objects.get(
                pk=member_row.fact_pk,
                ingested_run_id=run_id,
                asset_code=item.asset_code,
                period_end=row.period_end,
                metric_code=q.contract.metric_code,
            )
            assert fact.report_date == item.announcement_date
            assert field.agrees_with_value(Decimal(fact.exact_value_text), fact.unit)
            event = SystemAuditEventModel.objects.get(publication_id=plan.candidate_publication_id)
            assert event.correlations["run_id"] == str(run_id)
            assert event.correlations["ingested_run_id"] == str(run_id)
            assert SystemAuditOutboxModel.objects.filter(event_id=event.event_id).count() == 1
        with monkeypatch.context() as drift:
            from apps.data_center.infrastructure import (
                financial_capacity_publisher_runtime as publisher_runtime,
            )

            key = (member_row.fact_table, member_row.fact_pk)
            drift.setattr(
                publisher_runtime,
                "publication_fact_content_hashes_and_ingested_runs",
                Mock(return_value=({key: "f" * 64}, {key: str(run_id)})),
            )
            with pytest.raises(DataFetchError) as denied:
                publisher.activate(binding=binding, plan=plan)
            assert denied.value.code == "financial_capacity_fact_lineage_invalid"
        with monkeypatch.context() as drift:
            drift.setattr(SyncCheckpointRepository, "latest_for_batch", Mock(return_value=None))
            with pytest.raises(DataFetchError) as denied:
                publisher.activate(binding=binding, plan=plan)
            assert denied.value.code == "financial_native_publication_incomplete"
        assert collector.capture_capacity_pair.call_count == 1


@pytest.fixture
def batch_runtime_role(transactional_db, tmp_path):
    _require_postgres()
    with isolated_ash07_runtime_role(tmp_path / "acl", target_profile="financial_batch") as role:
        yield role


def _ten_native_operations(monkeypatch, *, split=False):
    shared_run = None
    members = []
    operations = {}
    original = _plan()
    for number in range(10):
        code = f"{number + 1:06}.SZ"
        monkeypatch.setattr(witness, "ASSET", code)
        if split and number == 5:
            first_run = shared_run
            shared_run = None
        case = _build_setup(
            batch_size=5 if split and number >= 5 else 10,
            issuer_sha256="d" * 64,
            batch_run=shared_run,
            metric_code="synthetic.income",
        )
        shared_run = case.run
        row, qualification = case.candidate.row, case.candidate.qualification
        candidates = [case.candidate]
        if split:
            for index in range(1, 7 if number == 4 else 8):
                contract = replace(qualification.contract, metric_code=f"synthetic.m{index}")
                candidates.append(
                    replace(
                        case.candidate,
                        qualification=replace(qualification, contract=contract),
                        observation=replace(
                            case.candidate.observation,
                            contract=contract,
                            contract_hash=contract.content_hash,
                            contract_identity=contract.identity,
                        ),
                    )
                )
        qualifications = tuple(c.qualification for c in candidates)
        assert row.asset_code == code
        item = FinancialPublicationSlice(code, row.notice_date)
        endpoint_scope = {"request_asset_code": code, "request_period_end": row.period_end}
        plan = replace(
            original,
            asset_code=code,
            period_end=row.period_end,
            provider_id=77,
            exchange="SZSE",
            qualification_identities=tuple(sorted(q.identity for q in qualifications)),
            main_request=replace(original.main_request, **endpoint_scope),
            balance_request=replace(original.balance_request, **endpoint_scope),
        )
        pin = FinancialE1PinnedExecutionPlan(
            631,
            plan,
            FinancialE1OfficialSourceProfilePin("profile", "v1", "SZSE", "exchange", "b" * 64),
            f"{number + 1:064x}",
        )
        member = NativeBatchMember(
            item,
            pin,
            "d" * 64,
            {
                q.contract.metric_code: IssuerFieldValue(
                    q.identity,
                    q.contract.canonical_unit,
                    Decimal("1.25"),
                    "exact",
                )
                for q in qualifications
            },
        )
        members.append(member)
        pair = FinancialNativeCapturePair(
            *(
                SimpleNamespace(
                    request=request,
                    observed_attempts=1,
                    retention=SimpleNamespace(reference=reference_from_audit(audit), audit=audit),
                )
                for request, audit in (
                    (plan.main_request, case.main_audit),
                    (plan.balance_request, case.balance_audit),
                )
            ),
            tuple(candidates),
        )
        collector = Mock()
        collector.capture_capacity_pair.return_value = pair
        operations[code] = DjangoFinancialNativeOperation(
            collector,
            case.writer,
            FinancialFactRepository(v3_evidence_verifier=_AcceptSyntheticV3()),
            SimpleNamespace(qualifications=qualifications),
        )
    if split:
        return first_run, shared_run, members, operations
    return shared_run, members, operations


@pytest.mark.parametrize("conflict", ["last", "other_period", "cross_metric", "other_source"])
def test_native_destination_scan_groups_only_equivalent_issuer_targets(
    monkeypatch: pytest.MonkeyPatch, conflict: str
) -> None:
    """Scan the last asset and every revision without crossing issuer field sets."""
    from django.test.utils import CaptureQueriesContext

    _require_postgres()
    _, members, _ = _ten_native_operations(monkeypatch)
    first, last = members[0], members[-1]
    members[0] = replace(first, fields={"other_metric": next(iter(first.fields.values()))})
    plan = last.plan.discovery_plan
    row = FinancialFactModel.objects.create(
        asset_code=plan.asset_code,
        period_end=plan.period_end - timedelta(days=int(conflict == "other_period")),
        period_type="quarterly",
        source="other" if conflict == "other_source" else plan.provider_name,
        metric_code="other_metric" if conflict == "cross_metric" else next(iter(last.fields)),
        value=Decimal("10.00"),
        revision_number=2,
        ingested_run_id=uuid4(),
    )
    before = FinancialFactModel.objects.values().get(pk=row.pk)
    with CaptureQueriesContext(connection) as queries:
        if conflict == "last":
            with pytest.raises(DataValidationError) as denied:
                runtime.require_unoccupied_native_targets(tuple(members))
            assert denied.value.code == "financial_native_batch_key_occupied"
        else:
            runtime.require_unoccupied_native_targets(tuple(members))
    assert len(queries) == 2
    assert all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries)
    assert FinancialFactModel.objects.values().get(pk=row.pk) == before


def _install_native_test_sources(monkeypatch, operations):
    for module in (runtime, publication, readback):
        monkeypatch.setattr(
            module,
            "preflight_django_financial_e1_actor_simulated_account",
            Mock(return_value=Mock(spec=["assert_current"])),
        )
    monkeypatch.setattr(
        runtime, "issuer_operation", lambda member, guard: operations[member.item.asset_code]
    )

    def pinned(runtime, loader, plan):
        operation = operations[plan.discovery_plan.asset_code]
        return operation.selection, operation.repository

    for module in (publication, readback):
        monkeypatch.setattr(module, "FinancialNativeFactRuntime", Mock())
        monkeypatch.setattr(module, "build_financial_e1_preflight_loader", Mock())
        monkeypatch.setattr(module, "pinned_source_repository", pinned)


@pytest.mark.django_db(transaction=True)
def test_ten_partial_disclosures_publish_and_replay_only_the_reviewed_batch(
    monkeypatch, tmp_path, batch_runtime_role, settings
):
    assert batch_runtime_role["runtime_acl_verified"]
    shared_run, members, operations = _ten_native_operations(monkeypatch)
    workflow_id = f"reviewed-ten-{shared_run.run_id}"
    baseline, *_ = _start_formal_replay_workflow(
        workflow_id=workflow_id,
        checkpoint_repository=InMemoryFinancialCapacityCheckpointRepository(),
        publisher=_Publisher(),
    )
    prior = baseline.get_checkpoint(workflow_id)
    policies = PublicationPolicyRepository()
    policy = policies.get_active("equity.financial.fact") or policies.save(
        _financial_capacity_pg_policy()
    )
    binding = replace(
        prior.binding,
        provider_id=77,
        provider_name="akshare",
        publication_policy_sha256=policy.content_hash,
    )
    selected = tuple(m.item for m in members)
    excluded = FinancialPublicationSlice("000005.SH", selected[0].announcement_date)
    manifest = tuple(sorted((*selected, excluded), key=lambda item: item.asset_code))
    inputs = NativeBatchInputs(
        shared_run.config_snapshot_hash,
        workflow_id,
        binding.candidate_sha,
        prior.scope_capacity_import_id,
        _manifest_sha256(manifest),
        "django-user:test",
        frozenset(("synthetic.income", "synthetic.undisclosed")),
        tuple(members),
    )
    digest = inputs.scope_sha256()
    ceiling = replace(
        prior.governed_ceiling,
        binding=binding,
        manifest_sha256=inputs.manifest_sha256,
        maximum_slices=10,
        maximum_provider_requests=20,
        batch_scope_sha256=digest,
    )
    authority = Mock()
    authority.validate_current.return_value = None
    checkpoints = DjangoFinancialCapacityCheckpointRepository(
        scope_capacity_import_authority_source=authority
    )
    state = checkpoints.create(
        replace(
            prior,
            binding=binding,
            started_at=shared_run.started_at,
            run_id=shared_run.run_id,
            manifest=manifest,
            manifest_count=len(manifest),
            manifest_sha256=inputs.manifest_sha256,
            governed_ceiling=ceiling,
            total_provider_request_budget=20,
        )
    )
    monkeypatch.setattr(
        runtime, "current_native_batch_pin", lambda: (tmp_path / "inputs", inputs.sha256)
    )
    monkeypatch.setattr(NativeBatchInputs, "load", classmethod(lambda cls, *args: inputs))
    _install_native_test_sources(monkeypatch, operations)
    native = runtime.DjangoNativeFinancialCapacity(checkpoints=checkpoints, authority=authority)
    run_id = UUID(shared_run.run_id)
    for ordinal, item in enumerate(selected):
        state = checkpoints.save(
            replace(
                state,
                in_flight_slice_index=ordinal,
                in_flight_claim_token=str(uuid4()),
                in_flight_claim_expires_at=timezone.now() + timedelta(minutes=10),
                reserved_provider_requests=state.reserved_provider_requests + 2,
            ),
            expected_revision=state.revision,
        )
        attempt = native.execute(binding=binding, item=item, run_id=run_id)
        assert attempt.has_verified_metric_gaps, attempt.error_code
        assert attempt.evidence.manifest_ordinal == manifest.index(item)
        state = checkpoints.save(
            state.record_reconciled_slice(attempt), expected_revision=state.revision
        )
    state = checkpoints.save(
        replace(
            state,
            status="partial",
            blocked_reason="financial_native_batch_scope_complete",
            finished_at=timezone.now(),
        ),
        expected_revision=state.revision,
    )
    assert FinancialFactModel.objects.filter(ingested_run_id=run_id).count() == 10
    assert not FinancialFactModel.objects.filter(
        ingested_run_id=run_id, asset_code=excluded.asset_code
    ).exists()

    activation_runtime = _patch_financial_capacity_activation_runtime(monkeypatch)
    monkeypatch.setattr(
        batch_publication,
        "preflight_data_reliability_audit_runtime",
        activation_runtime.preflight_data_reliability_audit_runtime,
    )
    enabled = False
    deny_at_activation = True

    def lock(self, checkpoint, scope):
        assert connection.in_atomic_block and checkpoint == state and scope == digest
        if not enabled or (
            deny_at_activation and CanonicalPublicationModel.objects.filter(run_id=run_id).exists()
        ):
            raise DataValidationError("review expired")

    monkeypatch.setattr(
        DjangoFinancialScopeCapacityImportAuthoritySource, "lock_batch_publication_authority", lock
    )
    arguments = {
        "workflow_id": workflow_id,
        "candidate_sha": binding.candidate_sha,
        "scope_sha256": digest,
        "run_id": run_id,
    }
    with pytest.raises(DataValidationError, match="review expired"):
        reviewed_financial_batch_publication(**arguments, publish=True)
    assert not CanonicalPublicationModel.objects.filter(run_id=run_id).exists()
    enabled = True
    with pytest.raises(DataValidationError, match="review expired"):
        reviewed_financial_batch_publication(**arguments, publish=True)
    assert list(
        CanonicalPublicationModel.objects.filter(run_id=run_id).values_list("state", flat=True)
    ) == ["candidate"]
    assert not CanonicalPublicationPointerModel.objects.filter(
        publication_key=f"batch-{digest}", publication_id__isnull=False
    ).exists()
    deny_at_activation = False
    build = tmp_path / "build.json"
    build.write_text(
        json.dumps(
            {"schema_version": 1, "app_version": "test", "source_commit": binding.candidate_sha}
        ),
        encoding="utf-8",
    )
    settings.AGOM_BUILD_IDENTITY_PATH = str(build)
    selector = [
        "--workflow-id",
        workflow_id,
        "--run-id",
        str(run_id),
        "--batch-scope-sha256",
        digest,
    ]
    with pytest.raises(CommandError, match="running image"):
        call_command(
            "publish_native_financial_batch",
            *selector,
            "--candidate-sha",
            "0" * 40,
            "--publish",
            stdout=StringIO(),
        )
    args = [*selector, "--candidate-sha", binding.candidate_sha]
    first = json.loads(
        call_command("publish_native_financial_batch", *args, "--publish", stdout=StringIO())
    )
    assert (
        first["audit_event_id"] and first["outbox_id"] and len(first["outbox_payload_sha256"]) == 64
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        original_pid = cursor.fetchone()[0]
    connection.close()
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        assert cursor.fetchone()[0] != original_pid
    assert first == json.loads(
        call_command("publish_native_financial_batch", *args, stdout=StringIO())
    )
    assert first == reviewed_financial_batch_publication(**arguments, publish=True)
    assert (
        first["securities_written"],
        first["published_fields"],
        first["required_fields"],
        first["missing_fields"],
    ) == (10, 10, 20, 10)
    assert all(
        s["missing_metrics"] == ["synthetic.undisclosed"] and len(s["fields"]) == 1
        for s in first["slices"]
    )
    assert CanonicalPublicationModel.objects.filter(run_id=run_id, state="published").count() == 1
    assert not CanonicalPublicationPointerModel.objects.filter(
        dataset_key="equity.financial.fact", publication_key="current", publication_id__isnull=False
    ).exists()
    assert sum(op.collector.capture_capacity_pair.call_count for op in operations.values()) == 10


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("date_only", [False, True], ids=["ordinary", "date-only"])
def test_failed_first_ten_resumes_only_five_and_publishes_both_writers(
    monkeypatch, batch_runtime_role, date_only
):
    """Real PostgreSQL commits, ledgers and publication with synthetic source and authority ports."""
    from django.db import transaction

    from apps.data_center.application.financial_first_batch_identity import (
        production_attempt_workflow,
    )
    from apps.data_center.infrastructure.financial_first_batch_continuation import (
        _verify_failed_run,
        pending_inputs,
    )
    from apps.data_center.infrastructure.financial_first_batch_runtime import FirstFinancialBatch

    assert batch_runtime_role["runtime_acl_verified"]
    from apps.data_center.domain.financial_batch_dates import FirstBatchDateContract, NoticeProof
    from tests.unit.data_center.test_first_financial_batch_admission import (
        _first_ten_production_policy,
    )

    old, new, members, ops = _ten_native_operations(monkeypatch, split=True)
    _install_native_test_sources(monkeypatch, ops)
    initial, *_ = _start_formal_replay_workflow(
        workflow_id="scope-test",
        checkpoint_repository=InMemoryFinancialCapacityCheckpointRepository(),
        publisher=_Publisher(),
    )
    template = initial.get_checkpoint("scope-test")
    policies = PublicationPolicyRepository()
    policy = policies.get_active("equity.financial.fact") or policies.save(
        _first_ten_production_policy() if date_only else _financial_capacity_pg_policy()
    )
    binding = replace(
        template.binding,
        provider_id=77,
        provider_name="akshare",
        publication_policy_sha256=policy.content_hash,
    )
    manifest = tuple(m.item for m in members)
    inputs = NativeBatchInputs(
        old.config_snapshot_hash,
        production_attempt_workflow(1),
        binding.candidate_sha,
        None,
        _manifest_sha256(manifest),
        "django-user:test",
        frozenset(members[0].fields) | {"missing1", "missing2"},
        tuple(members),
    )
    scope = inputs.scope_sha256()
    ledger = DjangoFinancialCapacityCheckpointRepository()

    class FixtureRuntime(FirstFinancialBatch):
        def __init__(self, attempt, run, prefix):
            runtime.DjangoNativeFinancialCapacity.__init__(
                self, checkpoints=ledger, authority=Mock()
            )
            self._first_inputs = inputs
            self._retained = self._reviewed = self.retained_source_run = None
            self._reviewed_replay = False
            self._production_attempt = attempt
            self.reused = prefix
            self.binding = binding
            self.approval_digest = "d" * 64
            self.record = {"scope_sha256": scope}
            data = pending_inputs(inputs, prefix)
            state = replace(
                template,
                stage="reviewed_batch",
                workflow_id=self.checkpoint_id(),
                binding=binding,
                started_at=run.started_at,
                run_id=run.run_id,
                manifest=tuple(m.item for m in data.members),
                manifest_count=len(data.members),
                manifest_sha256=data.manifest_sha256,
                governed_ceiling=None,
                scope_capacity_import_id=None,
                scope_capacity_import_record_sha256=None,
                source_revision_sha256=self.approval_digest,
                total_provider_request_budget=2 * len(data.members),
            )
            self.preflight_manifest(state)
            ledger.create(state)

        def check_authority(self, checkpoint):
            assert checkpoint.workflow_id == self.checkpoint_id() and checkpoint.binding == binding
            assert checkpoint.source_revision_sha256 == self.approval_digest

        check_forecast = runtime.DjangoNativeFinancialCapacity.check_forecast

    sixth = ops[manifest[5].asset_code].collector
    original = sixth.capture_capacity_pair.return_value
    plan = members[5].plan.discovery_plan
    sixth.capture_capacity_pair.return_value = runtime.FinancialE1DiscoveryRunResult(
        "blocked",
        8,
        0,
        8,
        0,
        plan.selection_sha256,
        plan.qualification_identities,
        (),
        "synthetic_preflight",
        0,
    )
    first = FixtureRuntime(1, old, ())
    failed = first.run_batch()
    assert (
        failed.status,
        failed.evidence_count,
        failed.stored,
        failed.observed_provider_requests,
    ) == ("failed", 5, 39, 10), failed.error_codes
    sixth.capture_capacity_pair.return_value = original
    before = list(
        FinancialFactModel.objects.filter(ingested_run_id=old.run_id).order_by("pk").values()
    )
    prefix = []
    with transaction.atomic():
        old_id = _verify_failed_run(failed, inputs, first.approval_digest, binding)
        for member, item in zip(
            members[:5], ledger.stream_evidence(first.checkpoint_id()), strict=True
        ):
            op = ops[item.asset_code]
            rows = readback.read_native_slice(
                asset_code=item.asset_code,
                period_end=member.plan.discovery_plan.period_end,
                run_id=old_id,
                qualifications=op.selection.qualifications,
                forecast_sha256=item.forecast_sha256,
                repository=op.repository,
            )
            readback.verify_native_keys(member, rows, old_id)
            prefix.append(runtime.ReusedFinancialSlice(old_id, item, rows, {}))
    assert ledger.get(production_attempt_workflow(2)) is None
    second = FixtureRuntime(3, new, tuple(prefix))
    save = ledger.save

    def stop_after_commit(cp, *, expected_revision):
        durable = save(cp, expected_revision=expected_revision)
        if durable.next_slice_index == 2 and durable.in_flight_slice_index is None:
            assert not connection.in_atomic_block
            raise InterruptedError("between committed issuers")
        return durable

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "save", stop_after_commit)
        with pytest.raises(InterruptedError, match="between committed issuers"):
            second.run_batch()
    interrupted = ledger.get(second.checkpoint_id())
    assert interrupted.stored == 16 and interrupted.observed_provider_requests == 4
    assert FinancialFactModel.objects.filter(ingested_run_id=new.run_id).count() == 16
    with transaction.atomic():
        pending = members[7]
        plan = pending.plan.discovery_plan
        FinancialFactModel.objects.create(
            asset_code=plan.asset_code,
            period_end=plan.period_end,
            period_type="quarterly",
            source=plan.provider_name,
            metric_code=next(iter(pending.fields)),
            value=Decimal("1.25"),
            ingested_run_id=uuid4(),
        )
        with pytest.raises(DataValidationError) as denied:
            second.run_batch()
        assert denied.value.code == "financial_native_batch_key_occupied"
        assert ledger.get(second.checkpoint_id()) == interrupted
        assert interrupted.reserved_provider_requests == 4
        ops[pending.item.asset_code].collector.capture_capacity_pair.assert_not_called()
        transaction.set_rollback(True)
    done = second.run_batch()
    assert (done.status, done.stored, done.evidence_count, done.observed_provider_requests) == (
        "partial",
        40,
        5,
        10,
    ), done.error_codes
    assert second.run_batch() == done
    assert (
        list(FinancialFactModel.objects.filter(ingested_run_id=old.run_id).order_by("pk").values())
        == before
    )
    assert all(
        ops[m.item.asset_code].collector.capture_capacity_pair.call_count == 1 for m in members[:5]
    )
    run_id = UUID(new.run_id)
    audit = _patch_financial_capacity_activation_runtime(monkeypatch)
    monkeypatch.setattr(
        batch_publication,
        "preflight_data_reliability_audit_runtime",
        audit.preflight_data_reliability_audit_runtime,
    )

    def lock(header):
        assert (
            connection.in_atomic_block
            and header.member_count == 79
            and header.publication_key == f"batch-{scope}"
        )
        second.check_batch_publication(done, scope)

    pub = AtomicFinancialPolicyV3Publisher(
        native_capacity=second, batch_scope_sha256=scope, batch_authority=lock
    )
    selection = publication.NativeFinancialPublicationSelection.verify(
        second, binding, run_id, batch_scope_sha256=scope
    )
    intent = pub.begin_activation(
        binding=binding, run_id=run_id, evidence=ledger.stream_evidence(second.checkpoint_id())
    )
    proof = None
    if date_only:
        assert policy == _first_ten_production_policy()
        with pytest.raises(ValueError, match="published_at"):
            pub.stage(
                binding=binding,
                intent=intent,
                asset_codes=tuple(selection.evidence),
                manifest_sha256=inputs.manifest_sha256,
            )
        assert not CanonicalPublicationModel.objects.filter(run_id=new.run_id).exists()
        refs = selection.list_current_publication_candidates(tuple(selection.evidence))
        writers = {
            str(pk): writer
            for pk, writer in FinancialFactModel.objects.filter(
                ingested_run_id__in=(old_id, run_id)
            ).values_list("pk", "ingested_run_id")
        }
        days = {m.item.asset_code: m.item.announcement_date for m in members}
        proof = FirstBatchDateContract(
            scope,
            run_id,
            old_id,
            tuple(
                NoticeProof(ref, days[ref.natural_key.split(":", 1)[0]], writers[ref.fact_pk])
                for ref in refs
            ),
        )
        pub = AtomicFinancialPolicyV3Publisher(
            native_capacity=second,
            batch_scope_sha256=scope,
            batch_authority=lock,
            date_contract=proof,
        )
    staged = pub.stage(
        binding=binding,
        intent=intent,
        asset_codes=tuple(selection.evidence),
        manifest_sha256=inputs.manifest_sha256,
    )
    if date_only:

        def reject(header):
            raise DataValidationError("revoked date authority")

        denied = AtomicFinancialPolicyV3Publisher(
            native_capacity=second,
            batch_scope_sha256=scope,
            batch_authority=reject,
            date_contract=proof,
        )
        with pytest.raises(DataValidationError, match="revoked date authority"):
            denied.activate(binding=binding, plan=staged)
        assert not CanonicalPublicationPointerModel.objects.filter(
            publication_key=f"batch-{scope}", publication_id__isnull=False
        ).exists()
    pub.activate(binding=binding, plan=staged)
    with transaction.atomic():
        with pytest.raises(DataValidationError, match="another publication"):
            readback.verify_native_keys(members[0], prefix[0].rows, old_id)
    selection = publication.NativeFinancialPublicationSelection.verify(
        second, binding, run_id, batch_scope_sha256=scope
    )
    receipt = batch_publication._read_publication(
        selection, f"batch-{scope}", second.checkpoint_id(), independent=True, date_contract=proof
    )
    assert receipt["snapshot_reader_pid"] != receipt["locked_reader_pid"]
    assert (
        receipt["published_fields"],
        receipt["missing_fields"],
        receipt["new_fields"],
        receipt["reused_fields"],
    ) == (79, 21, 40, 39)
    assert not CanonicalPublicationPointerModel.objects.filter(
        dataset_key="equity.financial.fact", publication_key="current", publication_id__isnull=False
    ).exists()

    if date_only:
        repeat = batch_publication.publish_or_read_reviewed_batch(
            second,
            done,
            selection,
            lambda: pytest.fail("duplicate activation"),
            publish=True,
            date_contract=proof,
        )
        assert repeat["publication_id"] == receipt["publication_id"]
        assert policies.get_active("equity.financial.fact") == policy
        assert ledger.get(second.checkpoint_id()) == done
        assert (
            FinancialFactModel.objects.filter(
                ingested_run_id__in=[old_id, run_id], announced_at__isnull=True
            ).count()
            == 79
        )
        assert sum(op.collector.capture_capacity_pair.call_count for op in ops.values()) == 11
