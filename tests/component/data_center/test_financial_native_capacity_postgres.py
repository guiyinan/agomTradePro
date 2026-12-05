"""Exercise the native formal slice with PostgreSQL, local source doubles and zero provider egress."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from django.utils import timezone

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
from apps.data_center.infrastructure import financial_native_capacity_publication as publication
from apps.data_center.infrastructure import financial_native_capacity_runtime as runtime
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
from apps.data_center.infrastructure.models import (
    CanonicalPublicationPointerModel,
    FinancialFactModel,
    PublicationMemberModel,
)
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from core.exceptions import DataFetchError
from tests.component.data_center.test_financial_v3_e1_repository_postgres import (
    _AcceptSyntheticV3,
    _build_setup,
    _require_postgres,
)
from tests.component.data_center.test_publication_read_snapshot_postgres import (
    _financial_capacity_pg_policy,
)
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
    policy = policies.get_active("equity.financial.fact") or policies.save(
        _financial_capacity_pg_policy()
    )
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
    started = checkpoints.create(
        replace(
            original,
            manifest=manifest,
            manifest_count=len(manifest),
            manifest_sha256=inputs.manifest_sha256,
            binding=binding,
            started_at=setup.run.started_at,
            run_id=str(run_id),
        )
    )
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
    native = runtime.DjangoNativeFinancialCapacity(checkpoints=checkpoints, authority=authority)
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
    from apps.data_center.application.financial_capacity_models import _append_evidence_sha256

    saved = checkpoints.save(
        replace(
            checkpoint,
            next_slice_index=1,
            in_flight_claim_token=None,
            in_flight_slice_index=None,
            in_flight_claim_expires_at=None,
            evidence_count=1,
            evidence_append=evidence,
            evidence_previous_sha256=checkpoint.evidence_sha256,
            evidence_sha256=_append_evidence_sha256(
                checkpoint.evidence_sha256, index=0, evidence=evidence
            ),
        ),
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
