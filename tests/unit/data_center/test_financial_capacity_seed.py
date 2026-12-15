"""Cold-start scope verification with real retained artifacts and no provider transport."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from apps.data_center import akshare_financial_capture_composition as capture
from apps.data_center import financial_source_time_composition as verification
from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityWorkflowError,
    _manifest_sha256,
)
from apps.data_center.application.financial_scope_capacity_input import (
    prepare_financial_scope_manifest_pointer,
)
from apps.data_center.application.financial_scope_discovery_governance import (
    parse_financial_scope_manifest_review,
)
from apps.data_center.domain.financial_scope_discovery import FinancialScopeDiscoveryError
from apps.data_center.infrastructure import financial_publication_capacity_runtime as runtime
from apps.data_center.infrastructure.financial_decision_evidence_codec import (
    encode_financial_decision_evidence,
)
from apps.data_center.infrastructure.financial_response_artifact_config import (
    FinancialResponseArtifactRuntimeConfig,
)
from apps.data_center.infrastructure.models import (
    AssetMasterModel,
    FinancialFactModel,
    FinancialPublicationCapacityWorkflowModel,
    RawAuditModel,
)
from tests.unit.data_center import test_akshare_financial_capture as wire
from tests.unit.data_center import test_financial_scope_capacity_input as fixture
from tests.unit.data_center.test_financial_native_batch_inputs import _pin
from tests.unit.data_center.test_financial_scope_capacity_import import _reviews


def test_seed_review_needs_two_same_digest_events() -> None:
    candidate = fixture._candidate()
    report = fixture._report()
    owner, reviewer = _reviews(report, environment="isolated")
    from dataclasses import asdict

    def signed(review, digest):
        raw = asdict(review)
        raw.update(
            schema_version="data-center.financial-scope-manifest-review.v2",
            typed_seed_sha256=digest,
            approved_at=review.approved_at.isoformat(),
            expires_at=review.expires_at.isoformat(),
            approval_receipt_sha256=raw.pop("receipt_sha256"),
        )
        return parse_financial_scope_manifest_review(raw)

    def approve(first, second):
        return candidate.approve(
            owner=first,
            reviewer=second,
            environment="isolated",
            report_sha256=fixture._canonical_sha256(report),
            now=owner.approved_at,
        )

    agreed = signed(owner, "1" * 64)
    assert approve(agreed, signed(reviewer, "1" * 64)).typed_seed_sha256 == "1" * 64
    for other in (reviewer, signed(reviewer, "2" * 64)):
        with pytest.raises(FinancialScopeDiscoveryError):
            approve(agreed, other)
    for bad in (None, "", True, "F" * 64):
        with pytest.raises(FinancialScopeDiscoveryError):
            signed(owner, bad)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "defect",
    [
        "none",
        "production",
        "custody",
        "custody_isolated",
        "custody_source_missing",
        "custody_partial",
        "custody_local_conflict",
        "custody_file_changed",
        "custody_rehashed_suffix",
        "custody_attestation",
        "custody_ciphertext",
        "custody_inaccessible",
        "custody_unbound",
        "custody_pair_swapped",
        "custody_run_mismatch",
        "custody_cli",
        "custody_assemble",
        "custody_assemble_isolated",
        "custody_assemble_existing",
        "custody_assemble_repeated_run",
        "custody_assemble_missing",
        "custody_assemble_duplicate",
        "custody_assemble_plan",
        "custody_assemble_universe",
        "custody_assemble_report",
        "custody_assemble_binding",
        "custody_assemble_extra_run",
        "custody_assemble_mixed",
        "custody_assemble_changed_body",
        "production_drift",
        "wrong_provider",
        "lost_issuer",
        "wrong_audit",
        "wrong_plan",
        "wrong_execution",
        "missing_row",
        "unrelated_run",
        "changed_period",
        "unverified",
        "duplicate",
        "tamper",
        "swapped_origin",
        "wrong_scope",
        "late",
        "missing_original",
    ],
)
def test_cold_start_verifies_dual_originals_before_freezing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    defect: str,
) -> None:
    from apps.data_center.infrastructure import financial_capacity_seed as seed

    root = tmp_path / "retained"
    cfg = FinancialResponseArtifactRuntimeConfig(
        root, Fernet.generate_key(), "test/seed", "v1", 1024 * 1024
    )
    for module in (capture, verification, seed):
        monkeypatch.setattr(module, "resolve_financial_response_artifact_config", lambda **kw: cfg)
    monkeypatch.setattr(wire, "COMPLETED_AT", datetime(2026, 8, 31, 2, tzinfo=UTC))
    provider = wire._provider()
    monkeypatch.setattr(
        runtime,
        "get_provider_config_repository",
        lambda: SimpleNamespace(get_active_by_type=lambda kind: [provider]),
    )
    gateway = capture.build_akshare_financial_capture_gateway(
        provider, deployment_region="isolated-test"
    )
    runner = wire._Runner(
        {
            wire.AKSHARE_FINANCIAL_DATASET_KEY: wire.FINANCIAL_BODY.replace(b"08-15", b"08-30"),
            wire.AKSHARE_SOURCE_TIME_DATASET_KEY: wire.SOURCE_TIME_BODY.replace(b"08-15", b"08-30"),
        }
    )
    monkeypatch.setattr(gateway, "_capture_runner", runner)
    run = uuid4()
    facts = wire.AkshareUnifiedProviderAdapter(provider).fetch_financials_for_announcement_date(
        "000001.SZ", date(2026, 8, 30), capture_gateway=gateway, run_id=run
    )
    decision = facts[0].decision_evidence
    assert decision is not None and decision.source_time_witness is not None
    evidence = encode_financial_decision_evidence(decision)
    candidate = fixture._candidate()
    report = fixture._report()
    production = defect in ("production", "production_drift")
    if defect.startswith("custody"):
        production = defect not in (
            "custody_isolated",
            "custody_assemble_isolated",
            "custody_source_missing",
            "custody_attestation",
        )
    environment = "production" if production else "isolated"
    folder = root / "capacity-seeds"
    folder.mkdir()
    data, index = _pin(tmp_path)
    native = tmp_path / "native.json"
    plan = json.loads(native.read_bytes())
    plan.update(
        asset_code="000001.SZ",
        period_end=(
            "2025-06-30" if defect in ("wrong_plan", "custody_assemble_plan") else "2026-06-30"
        ),
        provider_id=17,
    )
    native.write_bytes(json.dumps(plan).encode())
    data["slices"][0].update(
        asset_code="000001.SZ",
        announcement_date="2026-08-30",
        plan_sha256=hashlib.sha256(native.read_bytes()).hexdigest(),
    )
    data["manifest_sha256"] = _manifest_sha256(
        (runtime.FinancialPublicationSlice("000001.SZ", date(2026, 8, 30)),)
    )
    data["scope_import_id"] = None
    index.write_bytes(json.dumps(data).encode())
    index_hash = hashlib.sha256(index.read_bytes()).hexdigest()
    pending = seed.NativeBatchInputs.load(index, index_hash, allow_pending_import=True)
    mounted = folder / index_hash
    mounted.mkdir()
    for file in (native, index, tmp_path / "filing.pdf"):
        (mounted / file.name).write_bytes(file.read_bytes())
    with pytest.raises(ValueError, match="ten securities"):
        pending.scope_sha256()
    data["scope_import_id"] = str(uuid4())
    live = tmp_path / "active.json"
    live.write_bytes(json.dumps(data).encode())
    live_hash = hashlib.sha256(live.read_bytes()).hexdigest()
    monkeypatch.setattr(seed, "current_native_batch_pin", lambda: (live, live_hash))
    assert (
        seed.NativeBatchInputs.load(live, live_hash).capacity_scope_sha256()
        == pending.capacity_scope_sha256()
    )
    if defect == "production_drift":
        data["operator"] = "another-operator"
        drift = tmp_path / "drift.json"
        drift.write_bytes(json.dumps(data).encode())
        monkeypatch.setattr(
            seed,
            "current_native_batch_pin",
            lambda: (drift, hashlib.sha256(drift.read_bytes()).hexdigest()),
        )
    if defect == "wrong_provider":
        monkeypatch.setattr(
            runtime,
            "get_provider_config_repository",
            lambda: SimpleNamespace(get_active_by_type=lambda kind: [replace(provider, id=18)]),
        )
    if defect == "lost_issuer":
        (mounted / "filing.pdf").write_bytes(b"foreign issuer")
    if defect == "wrong_audit":
        duplicate = RawAuditModel.objects.first()
        duplicate.pk = None
        duplicate.save(force_insert=True)
    row = {"run_id": str(run), "decision_evidence": evidence}
    payload = {
        "schema": "financial.capacity-typed-seed.v1",
        "candidate_sha": candidate.binding.candidate_sha,
        "scope_manifest_sha256": candidate.manifest_sha256,
        "scope_report_sha256": fixture._canonical_sha256(report),
        "execution_identity_sha256": "9" * 64,
        "native_index_sha256": index_hash,
        "native_plan_sha256": pending.capacity_scope_sha256(),
        "rows": [row],
    }
    if defect == "wrong_execution":
        payload["execution_identity_sha256"] = "2" * 64
    if defect == "missing_row":
        payload["rows"] = []
    if defect == "unrelated_run":
        row["run_id"] = str(uuid4())
    elif defect == "changed_period":
        evidence["native_period_end"] = "2025-06-30"
    elif defect == "unverified":
        row["decision_evidence"] = {}
    elif defect == "duplicate":
        payload["rows"].append(row)
    elif defect == "swapped_origin":
        evidence["source_time_witness"]["artifact_reference"]["capture_id"] = str(
            decision.artifact_reference.capture_id
        )
    elif defect == "wrong_scope":
        payload["scope_manifest_sha256"] = "f" * 64
    elif defect == "late":
        evidence["source_time_witness"]["available_at"] = "2099-01-01T00:00:00+00:00"
    elif defect == "missing_original":
        monkeypatch.setattr(verification.FinancialSourceTimeBodyStore, "read", lambda *a: b"")
    body = json.dumps(payload).encode()
    digest = hashlib.sha256(body).hexdigest()
    assembling = defect.startswith("custody_assemble")
    if not assembling:
        (folder / (digest + ".json")).write_bytes(body + (b" " if defect == "tamper" else b""))
    AssetMasterModel.objects.create(
        code="000001.SZ",
        name="test",
        short_name="test",
        asset_type="stock",
        exchange="SZSE",
        is_active=True,
    )
    if defect.startswith("custody"):
        from apps.data_center.infrastructure import financial_capacity_seed_custody as custody
        from apps.data_center.infrastructure.financial_source_time_body_store import (
            source_time_location_for,
        )

        isolated = replace(fixture._capacity_binding(), execution_identity_sha256="9" * 64)
        if defect == "custody_attestation":
            isolated = replace(isolated, isolation_attestation_sha256="8" * 64)
        original = digest
        if defect == "custody_cli" or assembling:
            from io import StringIO

            from django.core.management import call_command
            from django.core.management.base import CommandError

            from apps.data_center.management.commands import (
                prepare_financial_seed_custody as command,
            )

            options = {
                "candidate_sha": isolated.candidate_sha,
                "expected_database_name": "fixture-db",
                "expected_database_host": "fixture-host",
                "seed_sha256": original,
            }
            monkeypatch.setattr(command, "resolve_financial_response_artifact_config", lambda: cfg)
            monkeypatch.setattr(
                command, "get_provider_config_repository", runtime.get_provider_config_repository
            )

            def denied(**kw):
                raise ValueError("wrong deployment")

            monkeypatch.setattr(command, "preflight_financial_capacity_isolation", denied)
            with pytest.raises(CommandError):
                call_command("prepare_financial_seed_custody", **options)
            assert not list(folder.glob("*.audit"))
            monkeypatch.setattr(
                command,
                "preflight_financial_capacity_isolation",
                lambda **kw: isolated.isolation_attestation_sha256,
            )
            monkeypatch.setattr(
                command.DjangoFinancialScopeCapacityBindingSource,
                "snapshot",
                lambda self, **kw: isolated,
            )
            output = StringIO()
            if assembling:
                report_raw = json.dumps(report).encode()
                file_sha = hashlib.sha256(report_raw).hexdigest()
                (folder / (file_sha + ".json")).write_bytes(
                    report_raw + (b" " if defect == "custody_assemble_report" else b"")
                )
                if defect == "custody_assemble_universe":
                    AssetMasterModel.objects.create(
                        code="000002.SZ",
                        name="other",
                        short_name="other",
                        asset_type="stock",
                        exchange="SZSE",
                        is_active=True,
                    )
                if defect == "custody_assemble_duplicate":
                    duplicate = RawAuditModel.objects.first()
                    duplicate.pk = None
                    duplicate.save(force_insert=True)
                if defect == "custody_assemble_changed_body":
                    path = root / source_time_location_for(
                        decision.source_time_witness.artifact_reference.capture_id
                    )
                    path.write_bytes(path.read_bytes() + b"x")
                if defect == "custody_assemble_binding":
                    isolated = replace(isolated, parser_sha256="e" * 64)
                options.update(
                    native_index_sha256=index_hash,
                    scope_report_file_sha256=file_sha,
                    source_run_id=[str(uuid4() if defect == "custody_assemble_missing" else run)],
                )
                if defect == "custody_assemble_extra_run":
                    options["source_run_id"].append(str(uuid4()))
                if defect == "custody_assemble_repeated_run":
                    options["source_run_id"].append(str(run))
                if defect != "custody_assemble_mixed":
                    options.pop("seed_sha256")
                if defect not in (
                    "custody_assemble",
                    "custody_assemble_isolated",
                    "custody_assemble_existing",
                ):
                    with pytest.raises(CommandError):
                        call_command("prepare_financial_seed_custody", **options)
                    assert not list(folder.glob("*.audit"))
                    assert set(folder.glob("*.json")) == {folder / (file_sha + ".json")}
                    assert not FinancialFactModel.objects.exists() and len(runner.calls) == 2
                    return
                original = hashlib.sha256(custody._encode(payload)).hexdigest()
                if defect == "custody_assemble_existing":
                    prior = folder / (original + ".json")
                    prior.write_bytes(custody._encode(payload))
                    modified = prior.stat().st_mtime_ns
            call_command("prepare_financial_seed_custody", **options, stdout=output)
            digest = output.getvalue().strip().removeprefix("typed_seed_sha256=")
            if assembling:
                assert json.loads((folder / (original + ".json")).read_bytes()) == payload
                if defect == "custody_assemble_existing":
                    assert prior.stat().st_mtime_ns == modified
        else:
            digest = custody.prepare_seed_custody(
                seed_digest=original, binding=isolated, provider=provider, runtime=cfg
            )
        container = json.loads((folder / (digest + ".json")).read_bytes())
        assert container["source_seed_sha256"] == original
        archive = folder / (container["audit_archive_sha256"] + ".audit")
        assert str(run).encode() not in archive.read_bytes()
        if defect in ("custody_pair_swapped", "custody_run_mismatch"):
            cipher = Fernet(cfg.encryption_key)
            doc = json.loads(cipher.decrypt(archive.read_bytes()))
            pair = doc["pairs"][0]
            if defect == "custody_pair_swapped":
                pair["financial"], pair["source_time"] = pair["source_time"], pair["financial"]
            else:
                pair["financial"]["run_id"] = str(uuid4())
            container["audit_archive_sha256"] = custody._append(
                root, cipher.encrypt(custody._encode(doc)), ".audit"
            )
            digest = custody._append(root, custody._encode(container), ".json")
        if defect == "custody_local_conflict":
            duplicate = RawAuditModel.objects.first()
            duplicate.pk = None
            duplicate.save(force_insert=True)
        if defect == "custody_file_changed":
            archive.write_bytes(archive.read_bytes() + b" ")
        if defect == "custody_rehashed_suffix":
            container["audit_archive_sha256"] = custody._append(
                root, archive.read_bytes() + b"\n", ".audit"
            )
            digest = custody._append(root, custody._encode(container), ".json")
        if defect == "custody_ciphertext":
            path = root / source_time_location_for(
                decision.source_time_witness.artifact_reference.capture_id
            )
            path.write_bytes(path.read_bytes() + b"x")
        if defect == "custody_inaccessible":
            wrong = replace(cfg, encryption_key=Fernet.generate_key())
            monkeypatch.setattr(
                seed, "resolve_financial_response_artifact_config", lambda **kw: wrong
            )
        if defect == "custody_unbound":
            digest = original
        if defect not in (
            "custody_isolated",
            "custody_assemble_isolated",
            "custody_local_conflict",
            "custody_attestation",
        ):

            def simulated_live_pairs(index):
                return custody.SeedAuditArchive(
                    index.financial if defect == "custody_partial" else {}, {}
                )

            monkeypatch.setattr(custody, "_live_pairs", simulated_live_pairs)
            for method in ("list_financial", "list_source_time"):
                monkeypatch.setattr(
                    verification.DjangoFinancialSourceTimeAuditReader, method, lambda *args: ()
                )
            assert not verification.verify_provider_financial_source_time_evidence(
                provider, decision, expected_run_id=run
            )
    fixture._persist_reviews(report, typed_seed_sha256=digest, environment=environment)
    pointers, reviews = fixture._pointer_services()
    prepared = prepare_financial_scope_manifest_pointer(
        review_source=reviews,
        report_payload=report,
        environment=environment,
        updated_by="test-operator",
        now=fixture._NOW,
    )
    pointers.set_current(prepared, expected_revision=0)
    binding = replace(
        fixture._capacity_binding(environment=environment), execution_identity_sha256="9" * 64
    )

    def freeze():
        return runtime.DjangoFinancialCapacityManifestSource().freeze(
            stage="formal_publication" if production else "capacity_rehearsal",
            environment=environment,
            binding=binding,
        )

    if defect in (
        "none",
        "production",
        "custody",
        "custody_isolated",
        "custody_cli",
        "custody_assemble",
        "custody_assemble_isolated",
        "custody_assemble_existing",
    ):
        result = freeze()
        assert result == freeze()
        assert result.slices == (runtime.FinancialPublicationSlice("000001.SZ", date(2026, 8, 30)),)
        monkeypatch.setattr(verification.FinancialSourceTimeBodyStore, "read", lambda *a: b"")
    with pytest.raises(FinancialCapacityWorkflowError, match="typed seed"):
        freeze()
    assert len(runner.calls) == 2 and RawAuditModel.objects.count() == (
        3 if defect in ("wrong_audit", "custody_local_conflict") else 2
    )
    assert not FinancialFactModel.objects.exists()
    assert not FinancialPublicationCapacityWorkflowModel.objects.exists()


@pytest.mark.django_db
def test_seed_live_pairs_batch_retains_every_role_and_rejects_duplicate_across_chunks(
    django_assert_num_queries,
):
    """One row per capture must survive the chunk boundary, including the final pair."""
    from apps.data_center.infrastructure import financial_capacity_seed_custody as custody

    def make(uid, role):
        name = (
            "financial_source_time_artifact"
            if role == "financial_source_time"
            else "financial_response_artifact"
        )
        return RawAuditModel(
            provider_name="akshare",
            capability=role,
            status="ok",
            fetched_at=datetime(2026, 8, 31, tzinfo=UTC),
            extra={name: {"capture_id": str(uid)}},
        )

    first = tuple(uuid4() for _ in range(201))
    second = tuple(uuid4() for _ in range(201))
    a = RawAuditModel.objects.bulk_create([make(uid, "financial") for uid in first])
    b = RawAuditModel.objects.bulk_create([make(uid, "financial_source_time") for uid in second])
    index = custody.SeedAuditArchive(
        {i: custody.RawAuditRepository._from_model(m) for i, m in zip(first, a, strict=True)},
        {i: custody.RawAuditRepository._from_model(m) for i, m in zip(second, b, strict=True)},
    )
    with django_assert_num_queries(2):
        assert custody._live_pairs(index) == index
    make(second[-1], "financial_source_time").save()
    with pytest.raises(ValueError, match="conflicting live capture"):
        custody._live_pairs(index)
