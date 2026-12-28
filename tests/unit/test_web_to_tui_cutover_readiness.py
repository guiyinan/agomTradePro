"""Unit contracts for the Web-to-TUI M5 machine cutover gate."""

from __future__ import annotations

import csv
import hashlib
import json
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts import build_web_to_tui_defect_evidence as defect_builder
from scripts import build_web_to_tui_production_telemetry as telemetry_builder
from scripts import web_to_tui_retained_observation as retained_observation
from scripts.build_web_to_tui_review_snapshot import build_review_snapshot
from scripts.build_web_to_tui_telemetry_catalog import build_catalog
from scripts.check_web_to_tui_cutover_readiness import (
    _load_catalog,
    _normalized_source_bytes,
    _verified_repo_evidence,
    evaluate_readiness,
    required_route_pages,
    required_task_keys,
)
from scripts.record_web_to_tui_cutover_approval import build_approval_attestation
from scripts.web_to_tui_candidate_binding import build_candidate_binding

ROOT = Path(__file__).resolve().parents[2]
MATRIX_PATH = ROOT / "docs/plans/web-to-tui-migration-matrix-2026-07-25.csv"
CATALOG_PATH = ROOT / "config/tui/migration/web_to_tui_telemetry.v1.json"
EVIDENCE_PATH = ROOT / "config/tui/migration/web_to_tui_cutover_evidence.v1.json"
APPROVED_QUERIES = telemetry_builder.APPROVED_QUERIES
DEFECT_SNAPSHOT_VERSION = defect_builder.SNAPSHOT_VERSION
TELEMETRY_SNAPSHOT_VERSION = telemetry_builder.SNAPSHOT_VERSION
RETAINED_BINDING_VERSION = retained_observation.BINDING_VERSION
RETAINED_CHECKPOINT_VERSION = retained_observation.CHECKPOINT_VERSION
build_defect_evidence = defect_builder.build_defect_evidence
build_production_telemetry_evidence = telemetry_builder.build_production_telemetry_evidence


def _file_digest(path: Path) -> str:
    """Return the SHA-256 of one synthetic evidence fixture."""

    content = (
        _normalized_source_bytes(path)
        if path.suffix.lower() in {".csv", ".md", ".txt"}
        or path.name == "retained-observation.json"
        else path.read_bytes()
    )
    return hashlib.sha256(content).hexdigest()


def _run_readiness_cli(*arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the real cutover command in a subprocess."""

    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/check_web_to_tui_cutover_readiness.py"),
            *arguments,
        ],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
    )


def _assert_readiness_cli_json(payload_text: str) -> dict[str, Any]:
    """Assert the stable top-level JSON contract emitted by the CLI."""

    payload = json.loads(payload_text)
    assert set(payload) == {
        "decision",
        "as_of",
        "required_route_pages",
        "required_tasks",
        "gates",
    }
    assert payload["decision"] in {"ALLOW", "DENY"}
    assert isinstance(payload["gates"], list)
    assert all(set(gate) == {"key", "passed", "detail"} for gate in payload["gates"])
    return payload


def _repository_head() -> str:
    """Return a real candidate commit for positive cutover fixtures."""

    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    ).strip()


def _repository_commit_with_different_matrix() -> str:
    """Return one real ancestor whose migration matrix differs from the current scope."""

    relative_matrix = MATRIX_PATH.relative_to(ROOT).as_posix()
    commits = subprocess.check_output(
        ["git", "log", "--format=%H", "--", relative_matrix],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
    ).splitlines()
    current_digest = hashlib.sha256(_normalized_source_bytes(MATRIX_PATH)).digest()
    for commit in commits:
        result = subprocess.run(
            ["git", "show", f"{commit}:{relative_matrix}"],
            cwd=ROOT,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0 and hashlib.sha256(result.stdout).digest() != current_digest:
            return commit
    raise AssertionError("Repository history lacks a different migration matrix fixture")


def _matrix_rollback_commits() -> dict[str, str]:
    """Return the exact checked-in rollback mapping for migrated route pages."""

    with MATRIX_PATH.open("r", encoding="utf-8", newline="") as handle:
        return {
            str(row["template_path"]): str(row["rollback_commit"])
            for row in csv.DictReader(handle)
            if row.get("template_role") == "route_page"
            and row.get("destination_class") in {"A", "B"}
            and row.get("status") in {"migrated", "deleted"}
        }


def _write_fixture(root: Path, name: str, payload: object) -> tuple[str, str]:
    """Write one bounded synthetic evidence file and return path plus digest."""

    path = root / name
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return name, _file_digest(path)


def _write_plan_registry(
    root: Path,
    *,
    tui_status: str = "awaiting_production",
    tar_status: str = "completed",
) -> Path:
    """Write the canonical dependency slice needed by the M5 gate."""

    path = root / "active-plan-registry.json"
    path.write_text(
        json.dumps(
            {
                "closure_backlog": {
                    "units": [
                        {"id": "TAR-03", "status": tar_status, "depends_on": []},
                        {
                            "id": "TUI-01",
                            "status": tui_status,
                            "depends_on": ["TAR-03"],
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def _sync_telemetry_snapshot(evidence_root: Path, payload: dict[str, Any]) -> None:
    """Synchronize mutated task records back into their structured snapshot."""

    telemetry = payload["telemetry"]
    path = evidence_root / telemetry["evidence"]
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    snapshot["tasks"] = telemetry["tasks"]
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    telemetry["snapshot_sha256"] = _file_digest(path)


def _sync_defect_snapshot(
    evidence_root: Path,
    payload: dict[str, Any],
    issues: list[dict[str, Any]],
) -> None:
    """Rebuild denormalized defect evidence from mutated issue records."""

    defects = payload["defects"]
    path = evidence_root / defects["evidence"]
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    snapshot["issues"] = issues
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    prepared = build_defect_evidence(
        snapshot=snapshot,
        evidence=payload,
        snapshot_evidence_path=defects["evidence"],
        snapshot_sha256=_file_digest(path),
        as_of=datetime(2026, 8, 9, 13, tzinfo=UTC),
    )
    payload["defects"] = prepared["defects"]


def _complete_evidence(evidence_root: Path) -> dict[str, Any]:
    """Build a complete synthetic evidence bundle from machine truth."""

    # Positive synthetic fixtures use the official current matrix projection in
    # their private directory; historical checked-in evidence remains untouched.
    raw_catalog = dict(build_catalog(MATRIX_PATH))
    catalog_path = evidence_root / "catalog.json"
    catalog_path.write_text(json.dumps(raw_catalog), encoding="utf-8")
    catalog = _load_catalog(catalog_path)
    candidate_commit = _repository_head()
    source_sha256 = catalog["source_sha256"]
    candidate_binding = build_candidate_binding(
        stable_version="0.9.0-rc1",
        candidate_commit=candidate_commit,
        matrix_path=MATRIX_PATH,
        graph_path=ROOT / "config/tui/published/tui_operation_graph.published.json",
        runtime_manifest_path=ROOT / "config/tui/agomtui-runtime.manifest.json",
    )
    image_id = f"sha256:{'9' * 64}"
    retained_checkpoint = {
        "version": RETAINED_CHECKPOINT_VERSION,
        "environment": "production",
        "collection_mode": "read_only",
        "candidate": {
            "expected": {
                "commit": candidate_commit,
                "release_id": "0.9.0-rc1",
                "image_id": image_id,
            },
            "observed": {
                "commit": candidate_commit,
                "release_id": "0.9.0-rc1",
                "image_id": image_id,
            },
            "candidate_drift": False,
        },
        "observation": {
            "first_retained_raw_sample_at": "2026-07-26T12:00:00Z",
            "minimum_observation_seconds": 1209600,
            "earliest_full_14d_telemetry_at": "2026-08-09T12:00:00Z",
            "historical_backfill_used": False,
            "synthetic_zero_used": False,
            "window_reset_required": False,
        },
        "gate": {
            "candidate_unchanged": True,
            "prometheus_unexpected_restart": False,
            "target_ok": True,
            "rules_ok": True,
            "retention_ok": True,
            "storage_ok": True,
            "protected_query_ok": True,
            "window_reset_required": False,
            "tui02_final_authorized": False,
        },
        "side_effects": {
            "remote_write": False,
            "deployment": False,
            "restart": False,
            "configuration_change": False,
            "backup": False,
            "load_test": False,
            "business_request": False,
        },
    }
    retained_evidence, retained_sha256 = _write_fixture(
        evidence_root,
        "retained-observation.json",
        retained_checkpoint,
    )
    readiness_evidence, readiness_sha256 = _write_fixture(
        evidence_root,
        "readiness.md",
        "synthetic M5 readiness review\n",
    )
    uat_evidence, uat_sha256 = _write_fixture(
        evidence_root,
        "uat.md",
        "synthetic route UAT evidence\n",
    )
    rollback_evidence, rollback_sha256 = _write_fixture(
        evidence_root,
        "rollback.md",
        "synthetic rollback drill evidence\n",
    )
    backup_attestation = {
        "version": "web-to-tui-production-registry-backup-attestation.v1",
        "location": "artifact://tui-registry/pre-cutover.json",
        "bundle_sha256": "b" * 64,
        "payload_sha256": "c" * 64,
        "registry_generation": 42,
        "graph_hash": candidate_binding["graph_sha256"],
        "schema_version": candidate_binding["schema_version"],
        "runtime_version": candidate_binding["runtime_version"],
        "runtime_build_id": candidate_binding["runtime_build_id"],
        "candidate_version": "0.9.0-rc1",
        "candidate_commit": candidate_commit,
        "source_sha256": source_sha256,
        "created_at": "2026-08-09",
        "restore_dry_run_passed": True,
        "restore_verified_at": "2026-08-09",
        "verified_by": "independent-reviewer",
        "retention_until": "2026-09-09",
    }
    backup_evidence, backup_sha256 = _write_fixture(
        evidence_root,
        "backup.json",
        backup_attestation,
    )
    backup_projection = dict(backup_attestation)
    backup_projection.pop("version")
    backup_projection["evidence"] = backup_evidence
    backup_projection["evidence_sha256"] = backup_sha256
    route_pages = sorted(required_route_pages(MATRIX_PATH))
    task_records = [
        {
            "task_key": task_key,
            "classic_entries": 1,
            "tui_entries": 19,
            "classic_task_requests": 20,
            "tui_task_requests": 20,
            "classic_task_errors": 0,
            "tui_task_errors": 0,
            "low_frequency_exception": None,
        }
        for task_key in sorted(required_task_keys(catalog))
    ]
    payload: dict[str, Any] = {
        "version": "web-to-tui-cutover-evidence.v1",
        "source_sha256": source_sha256,
        "candidate": {
            "stable_version": "0.9.0-rc1",
            "candidate_commit": candidate_commit,
            "released_at": "2026-07-26",
            "observation_end": "2026-08-09",
            "deployment_preflight": {
                "image_id": image_id,
                "verified_at": "2026-07-26T12:00:00Z",
            },
            "retained_observation": {
                "version": RETAINED_BINDING_VERSION,
                "evidence": retained_evidence,
                "evidence_sha256": retained_sha256,
                "first_retained_sample_at": "2026-07-26T12:00:00Z",
                "minimum_observation_seconds": 1209600,
                "eligible_at": "2026-08-09T12:00:00Z",
            },
        },
        "uat": {
            "evidence": uat_evidence,
            "evidence_sha256": uat_sha256,
            "passed_route_pages": route_pages,
        },
        "cleanup": {
            "evidence": readiness_evidence,
            "evidence_sha256": readiness_sha256,
            "passed_route_pages": route_pages,
            "scope_coverage": {
                scope: {"all_required": True, "route_pages": []}
                for scope in (
                    "primary_task",
                    "permission",
                    "empty_state",
                    "error_state",
                    "legacy_url",
                    "rollback",
                )
            },
            "route_rollback_commits": _matrix_rollback_commits(),
        },
        "defects": {},
        "telemetry": {},
        "rollback": {
            "passed": True,
            "environment": "local",
            "performed_at": "2026-07-27",
            "evidence": rollback_evidence,
            "evidence_sha256": rollback_sha256,
            "production_registry_backup": backup_projection,
        },
        "review_snapshot": {"evidence": None, "sha256": None},
        "approvals": {"owner": None, "reviewer": None},
    }
    payload["candidate"]["binding"] = candidate_binding
    payload["uat"]["candidate_binding"] = candidate_binding
    payload["cleanup"]["candidate_binding"] = candidate_binding
    payload["rollback"]["candidate_binding"] = candidate_binding

    defect_snapshot = {
        "version": DEFECT_SNAPSHOT_VERSION,
        "candidate_version": "0.9.0-rc1",
        "candidate_commit": candidate_commit,
        "source_sha256": source_sha256,
        "window_start": "2026-07-26",
        "window_end": "2026-08-09",
        "queried_at": "2026-08-09T12:00:00Z",
        "query_scope": "created_or_open_during_candidate_window",
        "tracker": {
            "system": "github",
            "project": "agom/agomTradePro",
            "endpoint": "https://github.example.test",
            "query_filter": "candidate=0.9.0-rc1 priority in (P0,P1)",
            "queried_by": "independent-reviewer",
        },
        "issues": [],
    }
    defect_path, defect_sha256 = _write_fixture(
        evidence_root,
        "defects.json",
        defect_snapshot,
    )
    payload = build_defect_evidence(
        snapshot=defect_snapshot,
        evidence=payload,
        snapshot_evidence_path=defect_path,
        snapshot_sha256=defect_sha256,
        as_of=datetime(2026, 8, 9, 13, tzinfo=UTC),
    )

    telemetry_snapshot = {
        "version": TELEMETRY_SNAPSHOT_VERSION,
        "environment": "production",
        "candidate_version": "0.9.0-rc1",
        "candidate_commit": candidate_commit,
        "source_sha256": source_sha256,
        "window_start": "2026-07-26",
        "window_end": "2026-08-09",
        "collected_at": "2026-08-09T12:00:00Z",
        "collection": {
            "system": "prometheus",
            "endpoint": "https://prometheus.example.test",
            "queries": APPROVED_QUERIES,
        },
        "tasks": task_records,
    }
    telemetry_path, telemetry_sha256 = _write_fixture(
        evidence_root,
        "telemetry.json",
        telemetry_snapshot,
    )
    payload = build_production_telemetry_evidence(
        snapshot=telemetry_snapshot,
        catalog=raw_catalog,
        evidence=payload,
        snapshot_evidence_path=telemetry_path,
        snapshot_sha256=telemetry_sha256,
        as_of=datetime(2026, 8, 9, 13, tzinfo=UTC),
    )

    pre_review_path = evidence_root / "pre-review-evidence.json"
    pre_review_path.write_text(json.dumps(payload), encoding="utf-8")
    readiness = evaluate_readiness(
        matrix_path=MATRIX_PATH,
        catalog_path=catalog_path,
        evidence_path=pre_review_path,
        as_of=date(2026, 8, 9),
        evaluated_at=datetime(2026, 8, 9, 13, tzinfo=UTC),
        plan_registry_path=_write_plan_registry(evidence_root),
        evidence_root=evidence_root,
    )
    review_snapshot = build_review_snapshot(
        evidence=payload,
        readiness=readiness,
        reviewed_at=date(2026, 8, 9),
    )
    review_reference, review_sha256 = _write_fixture(
        evidence_root,
        "review.json",
        review_snapshot,
    )
    payload["review_snapshot"] = {
        "evidence": review_reference,
        "sha256": review_sha256,
    }

    for role, name in (
        ("owner", "terminal-owner"),
        ("reviewer", "independent-reviewer"),
    ):
        attestation = build_approval_attestation(
            evidence=payload,
            review_snapshot=review_snapshot,
            review_reference=review_reference,
            review_sha256=review_sha256,
            role=role,
            name=name,
            approved_at=date(2026, 8, 9),
            as_of=date(2026, 8, 9),
        )
        approval_reference, approval_sha256 = _write_fixture(
            evidence_root,
            f"{role}-approval.json",
            attestation,
        )
        projection = dict(attestation)
        projection.pop("version")
        projection["evidence"] = approval_reference
        projection["evidence_sha256"] = approval_sha256
        payload["approvals"][role] = projection
    return payload


def _evaluate(
    tmp_path: Path,
    payload: dict[str, Any],
    *,
    plan_registry_path: Path | None = None,
):
    """Evaluate one temporary evidence payload at the earliest valid date."""

    from datetime import date

    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return evaluate_readiness(
        matrix_path=MATRIX_PATH,
        catalog_path=tmp_path / "catalog.json",
        evidence_path=path,
        as_of=date(2026, 8, 9),
        evaluated_at=datetime(2026, 8, 9, 13, tzinfo=UTC),
        plan_registry_path=plan_registry_path or _write_plan_registry(tmp_path),
        evidence_root=tmp_path,
    )


def test_checked_in_evidence_is_explicitly_denied() -> None:
    """Fresh candidates cannot inherit route acceptance or a retained window."""

    result = evaluate_readiness(
        matrix_path=MATRIX_PATH,
        catalog_path=CATALOG_PATH,
        evidence_path=EVIDENCE_PATH,
        as_of=date(2026, 9, 7),
        evaluated_at=datetime(2026, 9, 7, 23, 59, tzinfo=UTC),
    )
    gates = {gate.key: gate for gate in result.gates}

    assert result.decision == "DENY"
    assert result.required_route_pages == 108
    assert result.required_tasks == len(required_task_keys(_load_catalog(CATALOG_PATH)))
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    evidence = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    sources_match = (
        hashlib.sha256(_normalized_source_bytes(MATRIX_PATH)).hexdigest()
        == catalog["source_sha256"]
        == evidence["source_sha256"]
    )
    assert gates["source_consistency"].passed is sources_match
    assert gates["execution_dependency"].passed is True
    assert gates["route_task_uat"].passed is False
    assert "covered=0/108" in gates["route_task_uat"].detail
    assert "binding=false" in gates["route_task_uat"].detail
    assert "evidence=false" in gates["route_task_uat"].detail
    assert gates["route_cleanup_readiness"].passed is False
    assert "covered=0/108" in gates["route_cleanup_readiness"].detail
    assert "candidate_binding=false" in gates["route_cleanup_readiness"].detail
    assert "evidence=false" in gates["route_cleanup_readiness"].detail
    assert gates["rollback_drill"].passed is False
    assert "binding=false" in gates["rollback_drill"].detail
    assert gates["stable_version_window"].passed is False
    assert gates["blocking_defects"].passed is False
    assert gates["production_telemetry"].passed is False
    assert gates["production_registry_backup"].passed is False
    assert gates["cutover_approvals"].passed is False
    assert sum(gate.passed for gate in result.gates) == 1 + int(sources_match)


def test_cutover_waits_for_terminal_runtime_dependency(tmp_path: Path) -> None:
    payload = _complete_evidence(tmp_path)
    plan_registry_path = _write_plan_registry(
        tmp_path,
        tui_status="waiting_dependency",
        tar_status="active",
    )

    result = _evaluate(
        tmp_path,
        payload,
        plan_registry_path=plan_registry_path,
    )

    gate = next(gate for gate in result.gates if gate.key == "execution_dependency")
    assert gate.passed is False
    assert "TUI-01=waiting_dependency" in gate.detail
    assert "TAR-03:active" in gate.detail


def test_text_evidence_digest_normalizes_windows_line_endings(tmp_path: Path) -> None:
    """Checked-in text evidence must verify identically on Windows and Linux."""

    evidence = tmp_path / "review.md"
    evidence.write_bytes(b"reviewed\r\npassed\r\n")
    expected = hashlib.sha256(b"reviewed\npassed\n").hexdigest()

    assert (
        _verified_repo_evidence(
            evidence.name,
            expected,
            root=tmp_path,
        )
        == evidence
    )


def test_legacy_json_evidence_digest_accepts_crlf_without_weakening_content(
    tmp_path: Path,
) -> None:
    """Historical Windows JSON digests remain portable but content-bound."""

    evidence = tmp_path / "uat.json"
    evidence.write_bytes(b'{"passed": true}\n')
    legacy_digest = hashlib.sha256(b'{"passed": true}\r\n').hexdigest()

    assert _verified_repo_evidence(evidence.name, legacy_digest, root=tmp_path) == evidence

    evidence.write_bytes(b'{"passed": false}\n')
    assert _verified_repo_evidence(evidence.name, legacy_digest, root=tmp_path) is None


def test_complete_independent_evidence_allows_cutover(tmp_path: Path) -> None:
    """Every explicit gate can pass only with full machine evidence."""

    result = _evaluate(tmp_path, _complete_evidence(tmp_path))

    assert result.decision == "ALLOW"
    assert all(gate.passed for gate in result.gates)


def test_cutover_denies_one_microsecond_before_exact_retained_window(tmp_path: Path) -> None:
    """A matching calendar date cannot substitute for 14 complete 24-hour periods."""

    payload = _complete_evidence(tmp_path)
    path = tmp_path / "evidence-before-eligible.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    result = evaluate_readiness(
        matrix_path=MATRIX_PATH,
        catalog_path=tmp_path / "catalog.json",
        evidence_path=path,
        as_of=date(2026, 8, 9),
        evaluated_at=datetime(2026, 8, 9, 11, 59, 59, 999999, tzinfo=UTC),
        plan_registry_path=_write_plan_registry(tmp_path),
        evidence_root=tmp_path,
    )

    assert result.decision == "DENY"
    gates = {gate.key: gate for gate in result.gates}
    assert gates["stable_version_window"].passed is False
    assert gates["blocking_defects"].passed is False
    assert gates["production_telemetry"].passed is False


def test_three_day_window_requires_exact_instant_and_keeps_other_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approved three-day binding changes only the time gate."""

    payload = _complete_evidence(tmp_path)
    candidate = payload["candidate"]
    commit = candidate["candidate_commit"]
    monkeypatch.setattr(
        retained_observation,
        "observation_policy_for",
        lambda value: (
            retained_observation.ObservationPolicy(259200, "d" * 64)
            if value == commit
            else retained_observation.ObservationPolicy(1209600, None)
        ),
    )
    checkpoint_path = tmp_path / candidate["retained_observation"]["evidence"]
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    observation = checkpoint["observation"]
    observation.update(
        first_retained_raw_sample_at="2026-08-06T12:00:00Z",
        earliest_full_14d_telemetry_at="2026-08-20T12:00:00Z",
    )
    checkpoint_path.write_text(json.dumps(checkpoint), encoding="utf-8")
    converted = retained_observation.build_exception_checkpoint(
        candidate, source_checkpoint_path=checkpoint_path, root=tmp_path
    )
    converted_path = tmp_path / "three-day-checkpoint.json"
    converted_path.write_text(json.dumps(converted), encoding="utf-8")
    candidate["retained_observation"].update(
        version=retained_observation.EXCEPTION_BINDING_VERSION,
        evidence=converted_path.name,
        first_retained_sample_at="2026-08-06T12:00:00Z",
        minimum_observation_seconds=259200,
        observation_policy_sha256="d" * 64,
        evidence_sha256=_file_digest(converted_path),
    )
    path = tmp_path / "three-day-evidence.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    def evaluate(instant: datetime):
        """Evaluate the same synthetic evidence at one exact instant."""

        return evaluate_readiness(
            matrix_path=MATRIX_PATH,
            catalog_path=tmp_path / "catalog.json",
            evidence_path=path,
            as_of=date(2026, 8, 9),
            evaluated_at=instant,
            plan_registry_path=_write_plan_registry(tmp_path),
            evidence_root=tmp_path,
        )

    early = evaluate(datetime(2026, 8, 9, 11, 59, 59, 999999, tzinfo=UTC))
    assert next(gate for gate in early.gates if gate.key == "stable_version_window").passed is False
    on_time = evaluate(datetime(2026, 8, 9, 13, tzinfo=UTC))
    gates = {gate.key: gate for gate in on_time.gates}
    assert gates["stable_version_window"].passed is True
    assert gates["production_telemetry"].passed is False
    assert gates["blocking_defects"].passed is True
    assert on_time.decision == "DENY"

    defects_path = tmp_path / payload["defects"]["evidence"]
    defects = json.loads(defects_path.read_text(encoding="utf-8"))
    defects_name, defects_hash = _write_fixture(tmp_path, defects_path.name, defects)
    payload = build_defect_evidence(
        snapshot=defects,
        evidence=payload,
        snapshot_evidence_path=defects_name,
        snapshot_sha256=defects_hash,
        as_of=datetime(2026, 8, 9, 13, tzinfo=UTC),
    )
    telemetry_path = tmp_path / payload["telemetry"]["evidence"]
    telemetry = json.loads(telemetry_path.read_text(encoding="utf-8"))
    telemetry.update(
        version=telemetry_builder.LOW_FREQUENCY_SNAPSHOT_VERSION, window_start="2026-08-06"
    )
    collection = telemetry["collection"]
    collection["queries"] = telemetry_builder.queries_for_observation(259200)
    collection["query_at"] = telemetry["collected_at"]
    raw = {
        "version": telemetry_builder.RAW_RESULTS_VERSION,
        "candidate_binding": candidate["binding"],
        "endpoint": collection["endpoint"],
        "queries": collection["queries"],
        "query_at": collection["query_at"],
        **{key: telemetry[key] for key in ("window_start", "window_end", "collected_at")},
        "results": {
            key: {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"task_key": row["task_key"]},
                            "value": [
                                datetime(2026, 8, 9, 12, tzinfo=UTC).timestamp(),
                                str(row[key]),
                            ],
                        }
                        for row in telemetry["tasks"]
                    ],
                },
            }
            for key in telemetry_builder.QUERY_KEYS
        },
    }
    raw_name, raw_hash = _write_fixture(tmp_path, "three-day-raw.json", raw)
    collection["raw_results"] = {"evidence": raw_name, "sha256": raw_hash}
    telemetry_name, telemetry_hash = _write_fixture(tmp_path, telemetry_path.name, telemetry)
    payload = build_production_telemetry_evidence(
        snapshot=telemetry,
        catalog=json.loads((tmp_path / "catalog.json").read_text(encoding="utf-8")),
        evidence=payload,
        snapshot_evidence_path=telemetry_name,
        snapshot_sha256=telemetry_hash,
        as_of=datetime(2026, 8, 9, 13, tzinfo=UTC),
        evidence_root=tmp_path,
    )
    payload["review_snapshot"] = {"evidence": None, "sha256": None}
    payload["approvals"] = {"owner": None, "reviewer": None}
    path.write_text(json.dumps(payload), encoding="utf-8")
    readiness = evaluate(datetime(2026, 8, 9, 13, tzinfo=UTC))
    assert not [
        (gate.key, gate.detail)
        for gate in readiness.gates
        if gate.key != "cutover_approvals" and not gate.passed
    ]
    review = build_review_snapshot(
        evidence=payload, readiness=readiness, reviewed_at=date(2026, 8, 9)
    )
    review_name, review_hash = _write_fixture(tmp_path, "three-day-review.json", review)
    payload["review_snapshot"] = {"evidence": review_name, "sha256": review_hash}
    for role, name in (("owner", "terminal-owner"), ("reviewer", "independent-reviewer")):
        approval = build_approval_attestation(
            evidence=payload,
            review_snapshot=review,
            review_reference=review_name,
            review_sha256=review_hash,
            role=role,
            name=name,
            approved_at=date(2026, 8, 9),
            as_of=date(2026, 8, 9),
        )
        approval_name, approval_hash = _write_fixture(tmp_path, f"three-day-{role}.json", approval)
        projection = dict(approval)
        projection.pop("version")
        projection.update(evidence=approval_name, evidence_sha256=approval_hash)
        payload["approvals"][role] = projection
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert evaluate(datetime(2026, 8, 9, 13, tzinfo=UTC)).decision == "ALLOW"


def test_cutover_denies_retained_sample_before_exact_deployment_verification(
    tmp_path: Path,
) -> None:
    """A same-day sample cannot predate the verified deployment and start T0."""

    payload = _complete_evidence(tmp_path)
    payload["candidate"]["deployment_preflight"]["verified_at"] = "2026-07-26T12:00:00.000001Z"

    result = _evaluate(tmp_path, payload)

    stable = next(gate for gate in result.gates if gate.key == "stable_version_window")
    assert stable.passed is False


def test_cutover_accepts_sample_after_offset_deployment_across_utc_date(
    tmp_path: Path,
) -> None:
    """Compare instants, not local and UTC calendar dates, for the observation start."""

    payload = _complete_evidence(tmp_path)
    candidate = payload["candidate"]
    checkpoint_path = tmp_path / candidate["retained_observation"]["evidence"]
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    checkpoint["observation"]["first_retained_raw_sample_at"] = "2026-07-26T12:30:00Z"
    checkpoint["observation"]["earliest_full_14d_telemetry_at"] = "2026-08-09T12:30:00Z"
    checkpoint_path.write_text(json.dumps(checkpoint), encoding="utf-8")

    candidate["released_at"] = "2026-07-27"
    candidate["observation_end"] = "2026-08-09"
    candidate["deployment_preflight"]["verified_at"] = "2026-07-27T00:00:00+12:00"
    candidate["retained_observation"].update(
        {
            "first_retained_sample_at": "2026-07-26T12:30:00Z",
            "eligible_at": "2026-08-09T12:30:00Z",
            "evidence_sha256": _file_digest(checkpoint_path),
        }
    )

    result = _evaluate(tmp_path, payload)

    stable = next(gate for gate in result.gates if gate.key == "stable_version_window")
    assert stable.passed is True


def test_cutover_denies_retained_checkpoint_hash_drift(tmp_path: Path) -> None:
    """The stable window cannot survive mutation of its production source checkpoint."""

    payload = _complete_evidence(tmp_path)
    retained_path = tmp_path / payload["candidate"]["retained_observation"]["evidence"]
    retained_path.write_text("{}", encoding="utf-8")

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    stable = next(gate for gate in result.gates if gate.key == "stable_version_window")
    assert stable.passed is False
    assert "retained_source=false" in stable.detail


@pytest.mark.parametrize(
    ("section", "gate_key"),
    (
        ("uat", "route_task_uat"),
        ("cleanup", "route_cleanup_readiness"),
        ("rollback", "rollback_drill"),
    ),
)
def test_candidate_bound_gates_reject_stale_source_snapshot(
    tmp_path: Path,
    section: str,
    gate_key: str,
) -> None:
    """A valid old result cannot pass after graph/runtime identity changes."""

    payload = _complete_evidence(tmp_path)
    payload[section]["candidate_binding"] = {
        **payload[section]["candidate_binding"],
        "graph_sha256": "e" * 64,
    }

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == gate_key).passed is False


def test_candidate_commit_must_resolve_in_repository(tmp_path: Path) -> None:
    """A formatted but invented commit cannot start the stable window."""

    payload = _complete_evidence(tmp_path)
    invented_commit = "a" * 40
    payload["candidate"]["candidate_commit"] = invented_commit
    payload["rollback"]["production_registry_backup"]["candidate_commit"] = invented_commit
    payload["approvals"]["owner"]["candidate_commit"] = invented_commit
    payload["approvals"]["reviewer"]["candidate_commit"] = invented_commit

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "stable_version_window").passed is False
    )


def test_candidate_commit_must_contain_current_migration_matrix(tmp_path: Path) -> None:
    """An existing ancestor for an older migration scope cannot start this window."""

    payload = _complete_evidence(tmp_path)
    payload["candidate"]["candidate_commit"] = _repository_commit_with_different_matrix()

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "stable_version_window").passed is False
    )


def test_blocking_defects_rejects_new_issue_even_when_closed(tmp_path: Path) -> None:
    """A P0/P1 opened during the window cannot pass merely because it was later closed."""

    payload = _complete_evidence(tmp_path)
    _sync_defect_snapshot(
        tmp_path,
        payload,
        [
            {
                "id": "P1-closed-during-window",
                "priority": "P1",
                "state": "closed",
                "created_at": "2026-07-30",
                "closed_at": "2026-08-01",
            }
        ],
    )

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "blocking_defects").passed is False


def test_blocking_defects_require_candidate_binding_and_full_scope(tmp_path: Path) -> None:
    """A zero-count snapshot for another scope or source cannot pass the defect gate."""

    payload = _complete_evidence(tmp_path)
    payload["defects"]["source_sha256"] = "f" * 64
    payload["defects"]["query_scope"] = "open_at_end_only"

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "blocking_defects").passed is False


def test_route_cleanup_requires_exact_route_coverage(tmp_path: Path) -> None:
    """A missing or extra route prevents the post-observation cleanup phase."""

    payload = _complete_evidence(tmp_path)
    missing_route = payload["cleanup"]["passed_route_pages"].pop()
    payload["cleanup"]["route_rollback_commits"].pop(missing_route)

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "route_cleanup_readiness").passed is False
    )


def test_route_cleanup_requires_all_review_scopes(tmp_path: Path) -> None:
    """Primary-task success cannot replace permission, state, URL, and rollback review."""

    payload = _complete_evidence(tmp_path)
    del payload["cleanup"]["scope_coverage"]["error_state"]

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "route_cleanup_readiness").passed is False
    )


def test_route_cleanup_requires_resolvable_rollback_commits(tmp_path: Path) -> None:
    """Every route must retain a rollback commit that exists in this repository."""

    payload = _complete_evidence(tmp_path)
    first_route = payload["cleanup"]["passed_route_pages"][0]
    payload["cleanup"]["route_rollback_commits"][first_route] = "a" * 40

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "route_cleanup_readiness").passed is False
    )


def test_route_cleanup_rollback_mapping_must_match_matrix(tmp_path: Path) -> None:
    """A valid but unrelated ancestor cannot replace a route's recorded rollback commit."""

    payload = _complete_evidence(tmp_path)
    head = _repository_head()
    first_route = next(
        route
        for route, rollback_commit in payload["cleanup"]["route_rollback_commits"].items()
        if rollback_commit != head
    )
    payload["cleanup"]["route_rollback_commits"][first_route] = head

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "route_cleanup_readiness").passed is False
    )


def test_legacy_ratio_above_five_percent_denies_cutover(tmp_path: Path) -> None:
    """A qualified task above the Classic usage threshold blocks cleanup."""

    payload = _complete_evidence(tmp_path)
    first_task = payload["telemetry"]["tasks"][0]
    first_task["classic_entries"] = 2
    first_task["tui_entries"] = 18
    _sync_telemetry_snapshot(tmp_path, payload)

    result = _evaluate(tmp_path, payload)
    telemetry_gate = next(gate for gate in result.gates if gate.key == "production_telemetry")

    assert result.decision == "DENY"
    assert telemetry_gate.passed is False
    assert "invalid=1" in telemetry_gate.detail


def test_error_regression_above_half_point_denies_cutover(tmp_path: Path) -> None:
    """A TUI task error regression above 0.5 percentage point blocks cleanup."""

    payload = _complete_evidence(tmp_path)
    first_task = payload["telemetry"]["tasks"][0]
    first_task["tui_task_errors"] = 1
    _sync_telemetry_snapshot(tmp_path, payload)

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "production_telemetry").passed is False


def test_legacy_low_frequency_names_do_not_supply_task_acceptance(
    tmp_path: Path,
) -> None:
    """A low sample needs evidence, not only a reason and two different names."""

    payload = _complete_evidence(tmp_path)
    first_task = payload["telemetry"]["tasks"][0]
    first_task["tui_entries"] = 18
    _sync_telemetry_snapshot(tmp_path, payload)

    denied = _evaluate(tmp_path, payload)
    assert denied.decision == "DENY"

    first_task["low_frequency_exception"] = {
        "reason": "Naturally low-frequency governance task",
        "owner": "task-owner",
        "reviewer": "independent-reviewer",
    }
    _sync_telemetry_snapshot(tmp_path, payload)
    still_denied = _evaluate(tmp_path, payload)
    assert still_denied.decision == "DENY"


def test_low_frequency_exception_cannot_waive_error_samples(tmp_path: Path) -> None:
    """Every task still needs comparable error samples on both surfaces."""

    payload = _complete_evidence(tmp_path)
    first_task = payload["telemetry"]["tasks"][0]
    first_task["tui_entries"] = 18
    first_task["classic_task_requests"] = 10
    first_task["tui_task_requests"] = 10
    first_task["low_frequency_exception"] = {
        "reason": "Naturally low-frequency governance task",
        "owner": "task-owner",
        "reviewer": "independent-reviewer",
    }
    _sync_telemetry_snapshot(tmp_path, payload)

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "production_telemetry").passed is False


def _with_reviewed_low_frequency_task(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Attach real-shaped raw responses and one independently reviewed task fixture."""
    catalog = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
    snapshot = json.loads((root / payload["telemetry"]["evidence"]).read_text(encoding="utf-8"))
    snapshot["version"] = telemetry_builder.LOW_FREQUENCY_SNAPSHOT_VERSION
    snapshot["acceptance_wave_id"] = "wave-1"
    snapshot["collection"]["query_at"] = snapshot["collected_at"]
    first = snapshot["tasks"][0]
    first.update(
        classic_entries=None,
        tui_entries=5,
        classic_task_requests=None,
        tui_task_requests=3,
        classic_task_errors=None,
        tui_task_errors=None,
    )
    uat_path, uat_digest = _write_fixture(
        root,
        "task-uat-run.json",
        {
            "candidate_binding": payload["candidate"]["binding"],
            "task_key": first["task_key"],
            "observations": {
                scope: f"Synthetic recorded steps and result for {scope}"
                for scope in ("primary_task", "clear_result", "error_recovery", "permission")
            },
        },
    )
    report = {
        "version": telemetry_builder.LOW_FREQUENCY_ACCEPTANCE_VERSION,
        "candidate_binding": payload["candidate"]["binding"],
        "task_key": first["task_key"],
        "route_pages": sorted(
            row["url_name"]
            for row in catalog["classic_routes"]
            if row["task_key"] == first["task_key"]
        ),
        "wave_id": "wave-1",
        "reason": "Low frequency; explicit task-based acceptance of statistical uncertainty",
        "sample_status": "insufficient_sample",
        "error_comparison": "not_applicable",
        "performed_by": "task-owner",
        "performed_at": "2026-08-08T12:00:00Z",
        "expires_at": "2026-08-10T12:00:00Z",
        "owner": {
            "actor": "task-owner",
            "risk_accepted": True,
            "accepted_at": "2026-08-09T12:10:00Z",
        },
        "reviewer": {
            "actor": "independent-reviewer",
            "approved": True,
            "reviewed_at": "2026-08-09T12:20:00Z",
        },
        "uat": {
            scope: {"passed": True, "evidence": {"evidence": uat_path, "sha256": uat_digest}}
            for scope in ("primary_task", "clear_result", "error_recovery", "permission")
        },
    }
    path, digest = _write_fixture(root, "task-acceptance.json", report)
    first["low_frequency_exception"] = {"evidence": path, "sha256": digest}
    raw = {
        "version": telemetry_builder.RAW_RESULTS_VERSION,
        "candidate_binding": payload["candidate"]["binding"],
        "endpoint": snapshot["collection"]["endpoint"],
        "queries": snapshot["collection"]["queries"],
        "query_at": snapshot["collection"]["query_at"],
        **{key: snapshot[key] for key in ("window_start", "window_end", "collected_at")},
        "results": {
            key: {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"task_key": row["task_key"]},
                            "value": [
                                datetime(2026, 8, 9, 12, tzinfo=UTC).timestamp(),
                                str(row[key]),
                            ],
                        }
                        for row in snapshot["tasks"]
                        if row[key] is not None
                    ],
                },
            }
            for key in telemetry_builder.QUERY_KEYS
        },
    }
    path, digest = _write_fixture(root, "raw-results.json", raw)
    snapshot["collection"]["raw_results"] = {"evidence": path, "sha256": digest}
    path, digest = _write_fixture(root, "telemetry.json", snapshot)
    return build_production_telemetry_evidence(
        snapshot=snapshot,
        catalog=catalog,
        evidence=payload,
        snapshot_evidence_path=path,
        snapshot_sha256=digest,
        as_of=datetime(2026, 8, 9, 13, tzinfo=UTC),
        evidence_root=root,
    )


def test_readiness_rebuilds_v3_task_acceptance_and_refuses_tampered_uat(tmp_path: Path) -> None:
    payload = _with_reviewed_low_frequency_task(tmp_path, _complete_evidence(tmp_path))
    result = _evaluate(tmp_path, payload)
    assert next(gate for gate in result.gates if gate.key == "production_telemetry").passed
    assert payload["telemetry"]["tasks"][0]["sample_status"] == "insufficient_sample"
    # The original snapshot and its hash stay intact. Its referenced UAT is altered.
    report_path = tmp_path / "task-acceptance.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["reviewer"]["actor"] = "task-owner"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    denied = _evaluate(tmp_path, payload)
    assert denied.decision == "DENY"
    assert not next(gate for gate in denied.gates if gate.key == "production_telemetry").passed


def test_readiness_rejects_unknown_counts_replaced_by_zero(tmp_path: Path) -> None:
    payload = _with_reviewed_low_frequency_task(tmp_path, _complete_evidence(tmp_path))
    payload["telemetry"]["tasks"][0]["classic_task_requests"] = 0
    _sync_telemetry_snapshot(tmp_path, payload)
    result = _evaluate(tmp_path, payload)
    assert result.decision == "DENY"
    assert not next(gate for gate in result.gates if gate.key == "production_telemetry").passed


def test_authorizing_cli_refuses_a_backdated_evaluation_clock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import check_web_to_tui_cutover_readiness as checker

    monkeypatch.setattr(
        "sys.argv", ["readiness", "--require-allow", "--evaluated-at", "2000-01-01T12:00:00Z"]
    )
    with pytest.raises(SystemExit) as stopped:
        checker.main()
    assert stopped.value.code == 2
    assert "historical replay" in capsys.readouterr().err


def test_catalog_cannot_shrink_required_tasks_by_retaining_only_its_source_hash(
    tmp_path: Path,
) -> None:
    payload = _complete_evidence(tmp_path)
    catalog_path = tmp_path / "catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["classic_routes"].pop()
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    result = _evaluate(tmp_path, payload)
    assert result.decision == "DENY"
    source = next(gate for gate in result.gates if gate.key == "source_consistency")
    assert not source.passed
    assert "catalog_projection=false" in source.detail


def test_checker_parses_the_snapshot_bytes_it_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import check_web_to_tui_cutover_readiness as checker

    payload = _complete_evidence(tmp_path)
    original_load = checker._load_object

    def guarded_load(path: Path) -> dict[str, Any]:
        assert path.name != "telemetry.json", "snapshot must not be reopened after verification"
        return original_load(path)

    monkeypatch.setattr(checker, "_load_object", guarded_load)
    result = _evaluate(tmp_path, payload)
    assert next(gate for gate in result.gates if gate.key == "production_telemetry").passed


def test_backup_placeholder_string_cannot_allow_cutover(tmp_path: Path) -> None:
    """A non-empty backup placeholder must not satisfy integrity requirements."""

    payload = _complete_evidence(tmp_path)
    payload["rollback"]["production_registry_backup"] = "artifact://tui-registry/pre-cutover.json"

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "production_registry_backup").passed
        is False
    )


def test_backup_gate_revalidates_structured_attestation(tmp_path: Path) -> None:
    """A digest-matched narrative cannot stand in for registry backup attestation."""

    payload = _complete_evidence(tmp_path)
    backup = payload["rollback"]["production_registry_backup"]
    backup["evidence"] = payload["cleanup"]["evidence"]
    backup["evidence_sha256"] = payload["cleanup"]["evidence_sha256"]

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "production_registry_backup").passed
        is False
    )


def test_backup_attestation_projection_must_match_exactly(tmp_path: Path) -> None:
    """Hand-edited backup hashes cannot diverge from the verified attestation."""

    payload = _complete_evidence(tmp_path)
    payload["rollback"]["production_registry_backup"]["graph_hash"] = "e" * 64

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "production_registry_backup").passed
        is False
    )


def test_backup_must_bind_to_candidate_and_source_snapshot(tmp_path: Path) -> None:
    """A valid-looking backup for another candidate must remain unusable."""

    payload = _complete_evidence(tmp_path)
    payload["rollback"]["production_registry_backup"]["candidate_commit"] = "e" * 40

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "production_registry_backup").passed
        is False
    )


def test_backup_requires_external_locator_and_positive_generation(tmp_path: Path) -> None:
    """A local-looking placeholder and generation zero cannot represent production backup."""

    payload = _complete_evidence(tmp_path)
    backup = payload["rollback"]["production_registry_backup"]
    backup["location"] = "pre-cutover.json"
    backup["registry_generation"] = 0

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "production_registry_backup").passed
        is False
    )


def test_backup_must_follow_window_and_remain_retained(tmp_path: Path) -> None:
    """A pre-window or already expired backup cannot protect the cutover."""

    payload = _complete_evidence(tmp_path)
    backup = payload["rollback"]["production_registry_backup"]
    backup["created_at"] = "2026-08-08"
    backup["retention_until"] = "2026-08-09"

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert (
        next(gate for gate in result.gates if gate.key == "production_registry_backup").passed
        is False
    )


def test_approvals_must_bind_to_exact_candidate_snapshot(tmp_path: Path) -> None:
    """Names alone or stale approvals cannot authorize Classic cleanup."""

    payload = _complete_evidence(tmp_path)
    payload["approvals"] = {
        "owner": "terminal-owner",
        "reviewer": "independent-reviewer",
    }

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "cutover_approvals").passed is False


def test_approvals_must_follow_observation_window(tmp_path: Path) -> None:
    """Pre-approval before the final observation evidence is invalid."""

    payload = _complete_evidence(tmp_path)
    payload["approvals"]["owner"]["approved_at"] = "2026-08-08"

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "cutover_approvals").passed is False


def test_production_gates_require_existing_bounded_evidence_files(tmp_path: Path) -> None:
    """Traversal and missing evidence paths must fail closed."""

    payload = _complete_evidence(tmp_path)
    payload["defects"]["evidence"] = "../outside-defect-snapshot.json"
    payload["telemetry"]["evidence"] = "missing-production-telemetry.json"

    result = _evaluate(tmp_path, payload)
    gates = {gate.key: gate for gate in result.gates}

    assert result.decision == "DENY"
    assert gates["blocking_defects"].passed is False
    assert gates["production_telemetry"].passed is False


def test_defect_gate_revalidates_structured_snapshot(tmp_path: Path) -> None:
    """A digest-matched narrative file cannot stand in for a defect tracker snapshot."""

    payload = _complete_evidence(tmp_path)
    payload["defects"]["evidence"] = payload["cleanup"]["evidence"]
    payload["defects"]["snapshot_sha256"] = payload["cleanup"]["evidence_sha256"]

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "blocking_defects").passed is False


def test_telemetry_gate_revalidates_structured_snapshot(tmp_path: Path) -> None:
    """A digest-matched narrative file cannot stand in for Prometheus task records."""

    payload = _complete_evidence(tmp_path)
    payload["telemetry"]["evidence"] = payload["cleanup"]["evidence"]
    payload["telemetry"]["snapshot_sha256"] = payload["cleanup"]["evidence_sha256"]

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "production_telemetry").passed is False


def test_uat_and_rollback_evidence_digests_must_match_files(tmp_path: Path) -> None:
    """Replacing an evidence file without updating its digest must fail closed."""

    payload = _complete_evidence(tmp_path)
    payload["uat"]["evidence_sha256"] = "e" * 64
    payload["rollback"]["evidence_sha256"] = "f" * 64

    result = _evaluate(tmp_path, payload)
    gates = {gate.key: gate for gate in result.gates}

    assert result.decision == "DENY"
    assert gates["route_task_uat"].passed is False
    assert gates["rollback_drill"].passed is False


def test_approvals_require_verified_review_snapshot(tmp_path: Path) -> None:
    """Matching approval strings cannot bless an unverifiable review snapshot."""

    payload = _complete_evidence(tmp_path)
    invalid_digest = "e" * 64
    payload["review_snapshot"]["sha256"] = invalid_digest
    payload["approvals"]["owner"]["evidence_snapshot_sha256"] = invalid_digest
    payload["approvals"]["reviewer"]["evidence_snapshot_sha256"] = invalid_digest

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "cutover_approvals").passed is False


def test_review_snapshot_must_reproduce_current_gate_results(tmp_path: Path) -> None:
    """A digest-matched narrative cannot replace the eight-gate review snapshot."""

    payload = _complete_evidence(tmp_path)
    payload["review_snapshot"] = {
        "evidence": payload["cleanup"]["evidence"],
        "sha256": payload["cleanup"]["evidence_sha256"],
    }

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "cutover_approvals").passed is False


def test_approvals_require_role_bound_structured_attestations(tmp_path: Path) -> None:
    """Approval projection fields cannot be paired with an unrelated evidence file."""

    payload = _complete_evidence(tmp_path)
    owner = payload["approvals"]["owner"]
    owner["evidence"] = payload["cleanup"]["evidence"]
    owner["evidence_sha256"] = payload["cleanup"]["evidence_sha256"]

    result = _evaluate(tmp_path, payload)

    assert result.decision == "DENY"
    assert next(gate for gate in result.gates if gate.key == "cutover_approvals").passed is False


def test_real_cli_reports_missing_evidence_as_bounded_failure_in_both_modes(
    tmp_path: Path,
) -> None:
    """Missing evidence has a bounded DENY report and a nonzero process result."""

    missing_path = tmp_path / "missing-cutover-evidence.json"
    report = _run_readiness_cli("--evidence", str(missing_path), "--json")
    assert report.returncode == 1
    assert report.stderr == ""
    assert len(report.stdout) <= 1024
    report_payload = _assert_readiness_cli_json(report.stdout)
    assert report_payload["decision"] == "DENY"
    report_gate = next(
        gate for gate in report_payload["gates"] if gate["key"] == "input_validation"
    )
    assert report_gate["passed"] is False
    assert report_gate["detail"] == "required input unavailable: evidence"

    hard_gate = _run_readiness_cli("--evidence", str(missing_path), "--json", "--require-allow")
    assert hard_gate.returncode == 1
    assert hard_gate.stderr == ""
    hard_payload = _assert_readiness_cli_json(hard_gate.stdout)
    assert hard_payload["decision"] == "DENY"


def test_real_cli_reports_malformed_evidence_as_bounded_failure_in_both_modes(
    tmp_path: Path,
) -> None:
    """Malformed JSON is a bounded input failure without echoing source bytes."""

    malformed_path = tmp_path / "malformed-cutover-evidence.json"
    malformed_path.write_text("!" * 8192, encoding="utf-8")

    report = _run_readiness_cli("--evidence", str(malformed_path), "--json")
    assert report.returncode == 1
    assert report.stderr == ""
    assert len(report.stdout) <= 1024
    report_payload = _assert_readiness_cli_json(report.stdout)
    assert report_payload["decision"] == "DENY"
    report_gate = next(
        gate for gate in report_payload["gates"] if gate["key"] == "input_validation"
    )
    assert report_gate["passed"] is False
    assert report_gate["detail"] == "required input invalid: evidence"
    assert "!" not in report.stdout

    hard_gate = _run_readiness_cli("--evidence", str(malformed_path), "--json", "--require-allow")
    assert hard_gate.returncode == 1
    assert hard_gate.stderr == ""
    hard_payload = _assert_readiness_cli_json(hard_gate.stdout)
    assert hard_payload["decision"] == "DENY"


def test_real_cli_keeps_stale_candidate_evidence_denied_in_both_modes(
    tmp_path: Path,
) -> None:
    """A stale candidate binding remains DENY for reports and nonzero for authorization."""

    payload = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    payload["candidate"]["candidate_commit"] = "0" * 40
    stale_path = tmp_path / "stale-cutover-evidence.json"
    stale_path.write_text(json.dumps(payload), encoding="utf-8")

    report = _run_readiness_cli("--evidence", str(stale_path), "--json")
    assert report.returncode == 0
    report_payload = _assert_readiness_cli_json(report.stdout)
    assert report_payload["decision"] == "DENY"
    stable_window = next(
        gate for gate in report_payload["gates"] if gate["key"] == "stable_version_window"
    )
    assert stable_window["passed"] is False

    hard_gate = _run_readiness_cli("--evidence", str(stale_path), "--json", "--require-allow")
    assert hard_gate.returncode == 1
    hard_payload = _assert_readiness_cli_json(hard_gate.stdout)
    assert hard_payload["decision"] == "DENY"
