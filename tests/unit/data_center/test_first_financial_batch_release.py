"""A ten-security release cannot substitute for a full-market rehearsal."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from apps.data_center.infrastructure.financial_first_batch_release import (
    FIRST_BATCH_CAPABILITIES,
    FIRST_BATCH_ENVIRONMENT_STAGES,
    FIRST_BATCH_PROFILE,
    FIRST_BATCH_REPORT_SCHEMAS,
    FIRST_BATCH_REQUIRED_CI_WORKFLOWS,
    validate_first_batch_report,
)

NOW = datetime(2026, 12, 9, 6, tzinfo=UTC)
CANDIDATE = "a" * 40
IMAGE = "sha256:" + "f" * 64
SCOPE = "c" * 64
CODES = [f"{i:06d}.SZ" for i in range(2, 12)]


def _write(path, payload):
    raw = json.dumps(payload, sort_keys=True).encode()
    path.write_bytes(raw)
    return {"path": path.name, "sha256": sha256(raw).hexdigest()}


def _report(tmp_path):
    from shared.release_rehearsal_stage_environment import (
        StageEnvironmentInputs,
        evaluate_stage_environment,
    )

    binding = {"candidate_sha": CANDIDATE, "environment": "isolated"}
    trial = {
        "schema": "financial.first-ten-isolated-write.v4",
        "binding": binding,
        "scope_sha256": SCOPE,
        "securities_written": 10,
        "slices": [{"asset_code": code} for code in CODES],
    }
    common = {
        "candidate_sha": CANDIDATE,
        "candidate_image_id": IMAGE,
        "batch_scope_sha256": SCOPE,
        "database_identity_sha256": "d" * 64,
        "outcome": "success",
        "started_at": (NOW - timedelta(minutes=20)).isoformat(),
        "finished_at": (NOW - timedelta(minutes=10)).isoformat(),
    }
    backup = {
        **common,
        "schema": "release.first-ten-backup-restore.v1",
        "backup_sha256": "e" * 64,
        "backup_bytes": 100,
        "restored_fact_count": 79,
        "source_fact_count": 79,
        "source_fingerprint": "f" * 64,
        "restored_fingerprint": "f" * 64,
        "restore_exit_code": 0,
    }
    compatibility = {
        **common,
        "schema": "release.first-ten-compatibility.v1",
        "standby_candidate_sha": "1" * 40,
        "standby_ci_runs": {
            name: 200 + i for i, name in enumerate(FIRST_BATCH_REQUIRED_CI_WORKFLOWS)
        },
        "standby_image_id": "sha256:" + "2" * 64,
        "standby_release_tag": "20261209000001",
        "migration_plan": ["data_center.0119_szse_calendar_renewal"],
        "steps": [
            {
                "candidate_sha": candidate,
                "image_id": image,
                "action": action,
                "fact_count": 79,
                "fingerprint": "3" * 64,
                "database_identity_sha256": "d" * 64,
            }
            for candidate, image, action in (
                (CANDIDATE, IMAGE, "primary_write"),
                ("1" * 40, "sha256:" + "2" * 64, "standby_read_write"),
                (CANDIDATE, IMAGE, "primary_readback"),
            )
        ],
        "legacy_readers_verified": True,
        "legacy_writers_verified": True,
        "audit_rollback_verified": True,
        "permission_revocation_verified": True,
    }
    environment = {
        **evaluate_stage_environment(
            StageEnvironmentInputs(
                stages=FIRST_BATCH_ENVIRONMENT_STAGES,
                filesystem_paths=(tmp_path,),
                text_transport_paths=(),
                missing_identity_keys=(),
                free_disk_bytes=24 * 1024**3,
                available_memory_bytes=1024**3,
                observed_at=NOW - timedelta(minutes=15),
                build_timeout_seconds=60,
                stage_timeout_seconds=60,
                provider_timeout_seconds=30,
                task_deadline_seconds=30,
                lock_wait_limit_seconds=1,
            )
        ),
        **common,
        "schema": "release.first-ten-environment.v1",
        "checks": {
            key: {
                "status": "pass",
                "evidence": _write(tmp_path / f"{key}.json", {"observation": key}),
            }
            for key in (
                "filesystem",
                "transfer_encoding",
                "network_egress",
                "identity_and_secrets",
                "resources_and_time",
                "external_state",
            )
        },
        "database_scope": "disposable",
        "production_writes": 0,
        "automatic_refresh_enabled": False,
    }
    return {
        **common,
        "schema": FIRST_BATCH_REPORT_SCHEMAS["first_financial_batch"],
        "kind": "first_financial_batch",
        "evidence_mode": "isolated_first_ten",
        "asset_codes": CODES,
        "maximum_securities": 10,
        "maximum_physical_attempts": 20,
        "candidate_ci_runs": {
            name: 100 + i for i, name in enumerate(FIRST_BATCH_REQUIRED_CI_WORKFLOWS)
        },
        "trial": _write(tmp_path / "trial.json", trial),
        "backup_restore": _write(tmp_path / "backup.json", backup),
        "compatibility": _write(tmp_path / "compatibility.json", compatibility),
        "environment": _write(tmp_path / "environment.json", environment),
    }


def _validate(report, tmp_path):
    return validate_first_batch_report(report, tmp_path, now=NOW, max_age=timedelta(hours=24))


def test_first_ten_requires_no_full_market_discovery_but_keeps_restore_and_compatibility(tmp_path):
    report = _report(tmp_path)
    assert _validate(report, tmp_path)["scope_sha256"] == SCOPE
    assert "financial_scope_capacity" not in FIRST_BATCH_REPORT_SCHEMAS
    assert FIRST_BATCH_CAPABILITIES == {
        "first_financial_batch": True,
        "market_refresh": False,
        "financial_refresh": False,
        "data02_exit": False,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"maximum_securities": 11},
        {"maximum_physical_attempts": 21},
        {"asset_codes": CODES + ["999999.SZ"]},
        {"asset_codes": CODES[:-1]},
        {"asset_codes": CODES[::-1]},
        {"asset_codes": CODES[:-1] + [CODES[0]]},
        {"candidate_sha": "4" * 40},
        {"batch_scope_sha256": "5" * 64},
    ],
)
def test_scope_and_identity_changes_cannot_reuse_ten_security_evidence(tmp_path, change):
    report = _report(tmp_path)
    with pytest.raises(ValueError):
        _validate({**report, **change}, tmp_path)


@pytest.mark.parametrize(
    "kind,change",
    [
        ("backup_restore", {"restore_exit_code": 1}),
        ("backup_restore", {"restored_fingerprint": "0" * 64}),
        ("compatibility", {"legacy_readers_verified": False}),
        ("compatibility", {"audit_rollback_verified": False}),
        ("compatibility", {"permission_revocation_verified": False}),
        ("compatibility", {"standby_release_tag": "not-a-release"}),
        ("compatibility", {"migration_plan": []}),
        ("environment", {"automatic_refresh_enabled": True}),
        ("environment", {"production_writes": 1}),
    ],
)
def test_required_safety_proofs_cannot_be_omitted_or_failed(tmp_path, kind, change):
    report = _report(tmp_path)
    path = tmp_path / report[kind]["path"]
    original = json.loads(path.read_bytes())
    report[kind] = _write(path, {**original, **change})
    with pytest.raises(ValueError):
        _validate(report, tmp_path)


def test_safety_artifact_tamper_and_stale_proofs_block_even_with_fresh_report(tmp_path):
    report = _report(tmp_path)
    original = deepcopy(report)
    path = tmp_path / report["backup_restore"]["path"]
    payload = json.loads(path.read_bytes())
    payload["finished_at"] = (NOW - timedelta(days=2)).isoformat()
    payload["started_at"] = (NOW - timedelta(days=2, minutes=10)).isoformat()
    report["backup_restore"] = _write(path, payload)
    for changed in (report, original):
        with pytest.raises(ValueError):
            _validate(changed, tmp_path)


def test_full_market_validator_rejects_a_pilot_manifest(tmp_path):
    from tests.unit.test_validate_release_rehearsal import _validate as full_validate
    from tests.unit.test_validate_release_rehearsal import validator

    path = tmp_path / "release-rehearsal-manifest.json"
    _write(
        path,
        {"schema": "release.first-financial-batch-manifest.v1", "profile": FIRST_BATCH_PROFILE},
    )
    with pytest.raises(
        validator.RehearsalValidationError, match="REHEARSAL_MANIFEST_SCHEMA_INVALID"
    ):
        full_validate(path, NOW)


def _bundle(tmp_path, monkeypatch):
    from scripts.build_release_rehearsal_manifest import build_manifest
    from tests.unit import test_validate_release_rehearsal as full

    source = tmp_path / "source"
    _, paths = full._build_evidence(source, NOW)
    reports = {
        key: paths[key] for key in FIRST_BATCH_REPORT_SCHEMAS if key != "first_financial_batch"
    }
    universe = sha256(json.dumps(CODES, separators=(",", ":")).encode()).hexdigest()
    common = {
        "candidate_sha": CANDIDATE,
        "candidate_image_id": IMAGE,
        "target_trade_date": full.TARGET_DATE,
        "universe_sha256": universe,
        "provider_identities_sha256": full.PROVIDER_DIGEST,
    }
    for kind, path in reports.items():
        report = json.loads(path.read_bytes())
        report.update(common)
        if kind == "isolated_write_rehearsal":
            for ref in report["write_artifacts"]:
                receipt_path = source / ref["path"]
                receipt = json.loads(receipt_path.read_bytes())
                receipt.update(common)
                ref["sha256"] = _write(receipt_path, receipt)["sha256"]
        _write(path, report)
    scoped_root = tmp_path / "pilot"
    scoped_root.mkdir()
    report = _report(scoped_root)
    report.update(common)
    report["candidate_ci_runs"]["Publication PostgreSQL contracts"] = full.GITHUB_RUN_ID
    write = json.loads(reports["isolated_write_rehearsal"].read_bytes())
    report["database_identity_sha256"] = write["database_identity_sha256"]
    migration = json.loads(reports["isolated_database_migrations"].read_bytes())
    for kind in ("backup_restore", "compatibility", "environment"):
        proof_path = scoped_root / report[kind]["path"]
        proof = json.loads(proof_path.read_bytes())
        proof["database_identity_sha256"] = report["database_identity_sha256"]
        if kind == "compatibility":
            for step in proof["steps"]:
                step["database_identity_sha256"] = report["database_identity_sha256"]
            proof["migration_plan"] = migration["pending_before"]
            regression = json.loads(reports["candidate_regression_evidence"].read_bytes())
            regression["candidate_sha"] = proof["standby_candidate_sha"]
            regression["github_run_id"] = full.GITHUB_RUN_ID + 1
            # Copy exact synthetic official artifacts into this proof's directory.
            for ref in regression["junit_artifacts"]:
                (scoped_root / ref["path"]).write_bytes((source / ref["path"]).read_bytes())
            proof["standby_regression"] = _write(scoped_root / "standby.json", regression)
            proof["standby_ci_runs"]["Publication PostgreSQL contracts"] = full.GITHUB_RUN_ID + 1
        if kind == "environment":
            proof.update({k: migration[k] for k in ("database_name", "database_host")})
        report[kind] = _write(proof_path, proof)
    report_path = scoped_root / "first-financial-batch.json"
    _write(report_path, report)
    reports["first_financial_batch"] = report_path
    parity = json.loads(reports["production_policy_parity"].read_bytes())
    calls = []
    candidates = {run_id: (name, CANDIDATE) for name, run_id in report["candidate_ci_runs"].items()}
    candidates.update(
        {200 + i: (name, "1" * 40) for i, name in enumerate(FIRST_BATCH_REQUIRED_CI_WORKFLOWS)}
    )
    candidates[full.GITHUB_RUN_ID + 1] = ("Publication PostgreSQL contracts", "1" * 40)

    def official(repository, run_id):
        result = full._fake_github_run(repository, full.GITHUB_RUN_ID)
        name, candidate = candidates[run_id]
        result.update(
            id=run_id,
            name=name,
            head_sha=candidate,
            updated_at=(NOW - timedelta(minutes=5)).isoformat(),
        )
        calls.append((run_id, result["head_sha"]))
        return result

    monkeypatch.setattr(full.validator, "_load_github_run", official)
    manifest = build_manifest(
        reports=reports,
        output_dir=tmp_path / "bundle",
        profile=FIRST_BATCH_PROFILE,
        batch_scope_sha256=SCOPE,
        **common,
        provider_settings_raw_file_sha256=parity["provider_settings_raw_file_sha256"],
        provider_settings_canonical_payload_sha256=parity[
            "provider_settings_canonical_payload_sha256"
        ],
        release_tag=full.RELEASE_TAG,
        image_tag=full.IMAGE_TAG,
    )
    options = {
        "manifest_path": manifest,
        "expected_candidate": CANDIDATE,
        "expected_candidate_image_id": IMAGE,
        "expected_target_date": full.TARGET_DATE,
        "expected_universe_sha256": universe,
        "expected_provider_identities_sha256": full.PROVIDER_DIGEST,
        "expected_provider_settings_raw_file_sha256": parity["provider_settings_raw_file_sha256"],
        "expected_provider_settings_canonical_payload_sha256": parity[
            "provider_settings_canonical_payload_sha256"
        ],
        "expected_github_repository": full.GITHUB_REPOSITORY,
        "expected_github_run_id": full.GITHUB_RUN_ID,
        "max_age_hours": 24,
        "now": NOW,
        "profile": FIRST_BATCH_PROFILE,
        "expected_batch_scope_sha256": SCOPE,
    }
    return manifest, options, full.validator, calls


def test_build_and_validate_pilot_keeps_official_ci_and_atomic_write_gates(tmp_path, monkeypatch):
    manifest, options, validator, calls = _bundle(tmp_path, monkeypatch)
    result = validator.validate_release_rehearsal(**options)
    assert result["profile"] == FIRST_BATCH_PROFILE
    assert result["capabilities"] == FIRST_BATCH_CAPABILITIES
    assert {sha for _, sha in calls} == {CANDIDATE, "1" * 40}
    assert len(calls) == 2 + 2 * len(FIRST_BATCH_REQUIRED_CI_WORKFLOWS)
    assert len(json.loads(manifest.read_bytes())["reports"]) == 5


@pytest.mark.parametrize(
    "change",
    [
        {"expected_batch_scope_sha256": "0" * 64},
        {"max_age_hours": 25},
        {"expected_github_repository": "foreign/repository"},
        {"expected_candidate": "0" * 40},
    ],
)
def test_pilot_rejects_wrong_authority_and_extended_evidence_age(tmp_path, monkeypatch, change):
    _, options, validator, _ = _bundle(tmp_path, monkeypatch)
    with pytest.raises(validator.RehearsalValidationError):
        validator.validate_release_rehearsal(**{**options, **change})


def test_pilot_cannot_claim_full_market_capabilities(tmp_path, monkeypatch):
    manifest, options, validator, _ = _bundle(tmp_path, monkeypatch)
    payload = json.loads(manifest.read_bytes())
    payload["capabilities"]["financial_refresh"] = True
    _write(manifest, payload)
    with pytest.raises(validator.RehearsalValidationError):
        validator.validate_release_rehearsal(**options)


def test_pilot_rejects_standby_migration_plan_drift(tmp_path, monkeypatch):
    manifest, options, validator, _ = _bundle(tmp_path, monkeypatch)
    manifest_payload = json.loads(manifest.read_bytes())
    first_reference = next(
        ref for ref in manifest_payload["reports"] if ref["kind"] == "first_financial_batch"
    )
    first_path = manifest.parent / first_reference["path"]
    first = json.loads(first_path.read_bytes())
    compatibility_path = first_path.parent / first["compatibility"]["path"]
    compatibility = json.loads(compatibility_path.read_bytes())
    compatibility["migration_plan"] = ["data_center.0000_not_the_primary_plan"]
    first["compatibility"] = _write(compatibility_path, compatibility)
    first_reference["sha256"] = _write(first_path, first)["sha256"]
    _write(manifest, manifest_payload)

    with pytest.raises(validator.RehearsalValidationError):
        validator.validate_release_rehearsal(**options)


def test_pilot_rejects_failed_official_main_or_standby_ci(tmp_path, monkeypatch):
    _, options, validator, _ = _bundle(tmp_path, monkeypatch)
    original = validator._load_github_run

    def failed(repository, run_id):
        result = original(repository, run_id)
        if result["head_sha"] != CANDIDATE:
            result["conclusion"] = "failure"
        return result

    monkeypatch.setattr(validator, "_load_github_run", failed)
    with pytest.raises(validator.RehearsalValidationError, match="GITHUB_RUN_NOT_APPROVED"):
        validator.validate_release_rehearsal(**options)


@pytest.mark.parametrize(
    "failure",
    [
        "validator_failure",
        "wrong_scope",
        "changed_graph",
        "overlong_approval",
        "outlives_environment",
        "wrong_trial",
        "eleventh_security",
    ],
)
def test_production_admission_rechecks_validator_identity_expiry_and_graph(
    tmp_path, monkeypatch, failure
):
    from types import SimpleNamespace

    from apps.data_center.infrastructure import financial_first_batch_release_runtime as runtime
    from core.exceptions import DataValidationError
    from tests.unit.data_center.test_financial_capacity_governance import _binding

    manifest, options, validator, _ = _bundle(tmp_path, monkeypatch)
    payload = json.loads(manifest.read_bytes())
    pilot_ref = next(ref for ref in payload["reports"] if ref["kind"] == "first_financial_batch")
    report = json.loads((manifest.parent / pilot_ref["path"]).read_bytes())
    trial_hash = report["trial"]["sha256"]
    inputs = SimpleNamespace(
        members=tuple(SimpleNamespace(item=SimpleNamespace(asset_code=code)) for code in CODES)
    )
    monkeypatch.setattr(runtime, "first_batch_scope", lambda value: SCOPE)
    monkeypatch.setattr(runtime.timezone, "now", lambda: NOW)
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        assert kwargs["check"] is False and kwargs["timeout"] == 180
        result = validator.validate_release_rehearsal(**options)
        if failure == "wrong_scope":
            result["batch_scope_sha256"] = "0" * 64
        if failure == "changed_graph":
            backup = (
                manifest.parent / Path(pilot_ref["path"]).parent / report["backup_restore"]["path"]
            )
            backup.write_bytes(backup.read_bytes() + b" ")
        return SimpleNamespace(
            returncode=1 if failure == "validator_failure" else 0, stdout=json.dumps(result)
        )

    monkeypatch.setattr(runtime.subprocess, "run", run)
    if failure == "eleventh_security":
        inputs.members += (SimpleNamespace(item=SimpleNamespace(asset_code="999999.SZ")),)
    expiry = NOW + timedelta(days=2) if failure == "overlong_approval" else NOW + timedelta(hours=1)
    if failure == "outlives_environment":
        # Later than the observation deadline but earlier than the report deadline.
        expiry = NOW + timedelta(hours=23, minutes=48)
    if failure == "wrong_trial":
        trial_hash = "0" * 64
    with pytest.raises(DataValidationError, match="first-ten release"):
        runtime.verify_bounded_first_batch_release(
            bundle=manifest.parent,
            approved_manifest_sha256=sha256(manifest.read_bytes()).hexdigest(),
            inputs=inputs,
            binding=_binding("production"),
            image_id=IMAGE,
            trial_sha256=trial_hash,
            expires_at=expiry,
        )
    if failure == "outlives_environment":
        assert len(seen) == 1
    if failure in {"wrong_trial", "overlong_approval", "eleventh_security"}:
        assert seen == []


def test_production_admission_uses_verified_candidate_validator_not_a_supplied_success_flag(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from apps.data_center.infrastructure import financial_first_batch_release_runtime as runtime
    from tests.unit.data_center.test_financial_capacity_governance import _binding

    manifest, options, validator, _ = _bundle(tmp_path, monkeypatch)
    payload = json.loads(manifest.read_bytes())
    pilot_ref = next(ref for ref in payload["reports"] if ref["kind"] == "first_financial_batch")
    report = json.loads((manifest.parent / pilot_ref["path"]).read_bytes())
    inputs = SimpleNamespace(
        members=tuple(SimpleNamespace(item=SimpleNamespace(asset_code=code)) for code in CODES)
    )
    monkeypatch.setattr(runtime, "first_batch_scope", lambda value: SCOPE)
    monkeypatch.setattr(runtime.timezone, "now", lambda: NOW)

    def run(argv, **kwargs):
        assert argv[1:5] == [
            "-m",
            "scripts.validate_release_rehearsal",
            "--profile",
            FIRST_BATCH_PROFILE,
        ]
        return SimpleNamespace(
            returncode=0, stdout=json.dumps(validator.validate_release_rehearsal(**options))
        )

    monkeypatch.setattr(runtime.subprocess, "run", run)
    digest = sha256(manifest.read_bytes()).hexdigest()
    assert (
        runtime.verify_bounded_first_batch_release(
            bundle=manifest.parent,
            approved_manifest_sha256=digest,
            inputs=inputs,
            binding=_binding("production"),
            image_id=IMAGE,
            trial_sha256=report["trial"]["sha256"],
            expires_at=NOW + timedelta(hours=1),
        )
        == digest
    )


def test_ten_security_manifest_cannot_enter_full_scope_import(tmp_path, monkeypatch):
    from apps.data_center.application.financial_scope_capacity_import import (
        FinancialScopeCapacityImportError,
        _parse_release_manifest,
    )

    manifest, _, _, _ = _bundle(tmp_path, monkeypatch)
    with pytest.raises(FinancialScopeCapacityImportError):
        _parse_release_manifest(json.loads(manifest.read_bytes()))


def test_report_assembler_copies_the_original_independently_pinned_trial(tmp_path):
    from scripts.build_first_financial_batch_report import build_report

    source = tmp_path / "source"
    source.mkdir()
    report = _report(source)
    identity = source / "identity.json"
    _write(identity, report)
    ci = source / "ci.json"
    _write(ci, report["candidate_ci_runs"])
    trial = source / report["trial"]["path"]
    output = build_report(
        trial=trial,
        trial_sha256=report["trial"]["sha256"],
        backup_restore=source / report["backup_restore"]["path"],
        compatibility=source / report["compatibility"]["path"],
        environment=source / report["environment"]["path"],
        identity_report=identity,
        candidate_ci_runs=ci,
        output_dir=tmp_path / "output",
        now=NOW,
    )
    copied = json.loads(output.read_bytes())["trial"]
    assert (output.parent / copied["path"]).read_bytes() == trial.read_bytes()
    assert copied["sha256"] == report["trial"]["sha256"]


def test_duplicate_json_and_traversal_artifacts_are_rejected(tmp_path):
    from apps.data_center.infrastructure.financial_first_batch_release import (
        first_batch_reference,
        read_first_batch_json,
    )

    (tmp_path / "duplicate.json").write_bytes(b'{"outcome":"failed","outcome":"success"}')
    with pytest.raises(ValueError, match="DUPLICATE_JSON"):
        read_first_batch_json(tmp_path, "duplicate.json")
    with pytest.raises(ValueError):
        first_batch_reference(tmp_path, {"path": "../escape.json", "sha256": "0" * 64})


@pytest.mark.parametrize("earliest", ["environment", "backup_restore"])
def test_pilot_deadline_uses_requested_age_for_nested_evidence(tmp_path, monkeypatch, earliest):
    manifest, options, validator, _ = _bundle(tmp_path, monkeypatch)
    options["max_age_hours"] = 2
    expected = NOW + timedelta(hours=1, minutes=45)
    if earliest == "backup_restore":
        payload = json.loads(manifest.read_bytes())
        ref = next(r for r in payload["reports"] if r["kind"] == "first_financial_batch")
        path = manifest.parent / ref["path"]
        report = json.loads(path.read_bytes())
        backup_path = path.parent / report["backup_restore"]["path"]
        proof = json.loads(backup_path.read_bytes())
        proof["started_at"] = (NOW - timedelta(minutes=55)).isoformat()
        proof["finished_at"] = (NOW - timedelta(minutes=50)).isoformat()
        report["backup_restore"]["sha256"] = _write(backup_path, proof)["sha256"]
        ref["sha256"] = _write(path, report)["sha256"]
        _write(manifest, payload)
        expected = NOW + timedelta(hours=1, minutes=10)
    result = validator.validate_release_rehearsal(**options)
    assert datetime.fromisoformat(result["valid_until"]) == expected


def test_pilot_validity_cannot_be_extended_by_a_fresh_outer_report(tmp_path, monkeypatch):
    from apps.data_center.infrastructure.financial_first_batch_release import (
        first_batch_graph_digest,
    )

    manifest, options, validator, _ = _bundle(tmp_path, monkeypatch)
    deadlines = []
    first_batch_graph_digest(manifest.parent, manifest.name, validity_deadlines=deadlines)
    result = validator.validate_release_rehearsal(**options)
    assert datetime.fromisoformat(result["valid_until"]) <= min(deadlines)


@pytest.mark.parametrize(
    "change",
    [
        {"free_disk_bytes": 0},
        {"minimum_free_disk_bytes": 0},
        {"available_memory_bytes": 0},
        {"stage_timeout_seconds": 1},
        {"observed_at": (NOW - timedelta(days=2)).isoformat()},
    ],
)
def test_pilot_keeps_measured_resource_thresholds_and_clock_freshness(
    tmp_path, monkeypatch, change
):
    manifest, options, validator, _ = _bundle(tmp_path, monkeypatch)
    payload = json.loads(manifest.read_bytes())
    ref = next(r for r in payload["reports"] if r["kind"] == "first_financial_batch")
    path = manifest.parent / ref["path"]
    report = json.loads(path.read_bytes())
    environment_path = path.parent / report["environment"]["path"]
    environment = json.loads(environment_path.read_bytes())
    environment["observations"].update(change)
    report["environment"]["sha256"] = _write(environment_path, environment)["sha256"]
    ref["sha256"] = _write(path, report)["sha256"]
    _write(manifest, payload)
    with pytest.raises(validator.RehearsalValidationError):
        validator.validate_release_rehearsal(**options)


@pytest.mark.parametrize("workflow", ["Security Scan", "Nightly Tests", "CI Fast Feedback"])
def test_pilot_cannot_ignore_other_failed_required_ci(tmp_path, monkeypatch, workflow):
    _, options, validator, _ = _bundle(tmp_path, monkeypatch)
    original = validator._load_github_run

    def failed(repository, run_id):
        result = original(repository, run_id)
        if result["name"] == workflow:
            result["conclusion"] = "failure"
        return result

    monkeypatch.setattr(validator, "_load_github_run", failed)
    with pytest.raises(validator.RehearsalValidationError, match="FIRST_BATCH_CI_NOT_APPROVED"):
        validator.validate_release_rehearsal(**options)


@pytest.mark.parametrize("missing", [False, True])
def test_production_dispatch_checks_selected_assets_without_full_scope_capture(
    tmp_path, monkeypatch, missing
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from apps.data_center.infrastructure import financial_first_batch_authority as authority
    from core.exceptions import DataValidationError
    from tests.unit.data_center.test_financial_capacity_governance import _binding

    reference = _write(
        tmp_path / "release-rehearsal-manifest.json",
        {
            "schema": "release.first-financial-batch-manifest.v1",
            "target_trade_date": "2026-12-08",
        },
    )
    inputs = SimpleNamespace(
        members=tuple(SimpleNamespace(item=SimpleNamespace(asset_code=code)) for code in CODES)
    )
    monkeypatch.setattr(authority, "_require_production_database", lambda: None)
    source = Mock()
    source.get_active_asset_codes.return_value = tuple(CODES[1:] if missing else CODES)
    monkeypatch.setattr(
        authority, "TargetDateFinancialScopeDiscoveryUniverseSource", Mock(return_value=source)
    )
    monkeypatch.setattr(
        authority, "verify_candidate_release_image", Mock(return_value=("tag", IMAGE))
    )
    verify = Mock(return_value=reference["sha256"])
    monkeypatch.setattr(authority, "verify_bounded_first_batch_release", verify)
    monkeypatch.setattr(
        authority,
        "_read_bundle_snapshot",
        Mock(side_effect=AssertionError("full-market capture is not required")),
    )
    if missing:
        with pytest.raises(DataValidationError, match="active release scope"):
            authority.verify_first_batch_release(
                tmp_path, reference["sha256"], inputs, _binding("production")
            )
        verify.assert_not_called()
    else:
        assert (
            authority.verify_first_batch_release(
                tmp_path, reference["sha256"], inputs, _binding("production")
            )
            == reference["sha256"]
        )
        verify.assert_called_once()
