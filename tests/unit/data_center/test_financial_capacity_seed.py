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
    environment = "production" if production else "isolated"
    folder = root / "capacity-seeds"
    folder.mkdir()
    data, index = _pin(tmp_path)
    native = tmp_path / "native.json"
    plan = json.loads(native.read_bytes())
    plan.update(
        asset_code="000001.SZ",
        period_end="2025-06-30" if defect == "wrong_plan" else "2026-06-30",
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
    (folder / (digest + ".json")).write_bytes(body + (b" " if defect == "tamper" else b""))
    fixture._persist_reviews(report, typed_seed_sha256=digest, environment=environment)
    AssetMasterModel.objects.create(
        code="000001.SZ",
        name="test",
        short_name="test",
        asset_type="stock",
        exchange="SZSE",
        is_active=True,
    )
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

    if defect in ("none", "production"):
        result = freeze()
        assert result == freeze()
        assert result.slices == (runtime.FinancialPublicationSlice("000001.SZ", date(2026, 8, 30)),)
        monkeypatch.setattr(verification.FinancialSourceTimeBodyStore, "read", lambda *a: b"")
    with pytest.raises(FinancialCapacityWorkflowError, match="typed seed"):
        freeze()
    assert len(runner.calls) == 2 and RawAuditModel.objects.count() == (
        3 if defect == "wrong_audit" else 2
    )
    assert not FinancialFactModel.objects.exists()
    assert not FinancialPublicationCapacityWorkflowModel.objects.exists()
