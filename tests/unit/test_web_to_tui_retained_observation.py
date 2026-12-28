"""Unit contracts for exact retained-monitoring observation binding."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import web_to_tui_retained_observation as retained

COMMIT = "a" * 40
IMAGE = f"sha256:{'b' * 64}"
APPROVED_COMMIT = "c692a1b5d9d8127edff5a14549547c858d6e98c3"


def _checkpoint() -> dict[str, Any]:
    """Build one valid production read-only retained checkpoint."""

    return {
        "version": retained.CHECKPOINT_VERSION,
        "environment": "production",
        "collection_mode": "read_only",
        "candidate": {
            "expected": {
                "commit": COMMIT,
                "release_id": "release-1",
                "image_id": IMAGE,
            },
            "observed": {
                "commit": COMMIT,
                "release_id": "release-1",
                "image_id": IMAGE,
            },
            "candidate_drift": False,
        },
        "observation": {
            "first_retained_raw_sample_at": "2026-08-30T15:09:35.034000Z",
            "minimum_observation_seconds": retained.MINIMUM_OBSERVATION_SECONDS,
            "earliest_full_14d_telemetry_at": "2026-09-13T15:09:35.034000Z",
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


def _evidence() -> dict[str, Any]:
    """Build cutover evidence with stale post-window results."""

    return {
        "candidate": {
            "stable_version": "release-1",
            "candidate_commit": COMMIT,
            "released_at": "2026-08-30",
            "observation_end": "2026-09-13",
            "deployment_preflight": {"image_id": IMAGE},
        },
        "defects": {"open_p0": 0},
        "telemetry": {"tasks": [{"task_key": "stale"}]},
        "rollback": {"production_registry_backup": {"location": "artifact://stale"}},
        "review_snapshot": {"evidence": "stale", "sha256": "c" * 64},
        "approvals": {"owner": {"name": "stale"}, "reviewer": None},
    }


def _write_checkpoint(tmp_path: Path, payload: dict[str, Any] | None = None) -> Path:
    """Write one synthetic checkpoint under the supplied repository root."""

    path = tmp_path / "checkpoint.json"
    path.write_text(json.dumps(payload or _checkpoint()), encoding="utf-8")
    return path


def _reset_artifact(checkpoint: Path) -> dict[str, Any]:
    """Build one candidate-bound read-only restart artifact."""

    checkpoint_sha256 = hashlib.sha256(
        checkpoint.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").encode()
    ).hexdigest()
    return {
        "version": retained.RESET_VERSION,
        "environment": "production",
        "collection_mode": "read_only",
        "checked_at": "2026-09-02T15:53:33.776786Z",
        "candidate": {
            "expected": {"commit": COMMIT, "release_id": "release-1", "image_id": IMAGE},
            "observed": {"commit": COMMIT, "release_id": "release-1", "image_id": IMAGE},
            "candidate_drift": False,
        },
        "reset": {
            "reason_code": "controlled_web_restart_after_liveness_incident",
            "reset_at": "2026-09-02T15:38:21.178433901Z",
            "web_container_id": "d" * 64,
            "web_started_at": "2026-09-02T15:38:21.178433901Z",
            "web_status": "running",
            "web_health": "healthy",
            "web_restart_count": 0,
            "prometheus_restart_count": 0,
            "prometheus_unexpected_restart": False,
        },
        "public_probes": {
            "health": {"http_status": 200},
            "ready": {"http_status": 200},
            "decision_ready": {"http_status": 503, "must_not_use_for_decision": True},
        },
        "previous_observation": {
            "checkpoint": "checkpoint.json",
            "checkpoint_sha256": checkpoint_sha256,
            "first_retained_sample_at": "2026-08-30T15:09:35.034000Z",
            "eligible_at": "2026-09-13T15:09:35.034000Z",
        },
        "observation": {
            "window_reset_required": True,
            "new_sample_required": True,
            "post_reset_sample_observed": False,
        },
        "production_claim": False,
        "production_ready": False,
        "runtime_enablement": "not_authorized",
        "side_effects": {
            "remote_restart": True,
            "remote_deploy": False,
            "remote_database_write": False,
            "remote_configuration_change": False,
            "load_or_chaos_test": False,
            "authority_or_approval_mutation": False,
        },
    }


def _evidence_with_retained_checkpoint(checkpoint: Path) -> dict[str, Any]:
    """Build candidate evidence already bound to the checkpoint under test."""

    checkpoint_sha256 = hashlib.sha256(
        checkpoint.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").encode()
    ).hexdigest()
    evidence = _evidence()
    evidence["candidate"]["retained_observation"] = {
        "version": retained.BINDING_VERSION,
        "evidence": "checkpoint.json",
        "evidence_sha256": checkpoint_sha256,
        "first_retained_sample_at": "2026-08-30T15:09:35.034000Z",
        "minimum_observation_seconds": retained.MINIMUM_OBSERVATION_SECONDS,
        "eligible_at": "2026-09-13T15:09:35.034000Z",
    }
    return evidence


def test_binds_exact_sample_and_clears_only_post_window_results(tmp_path: Path) -> None:
    """A real first sample becomes the sole exact 14-day clock source."""

    prepared = retained.bind_retained_observation(
        _evidence(),
        checkpoint_path=_write_checkpoint(tmp_path),
        replace=False,
        root=tmp_path,
    )

    candidate = prepared["candidate"]
    binding = retained.validate_retained_observation_checkpoint(candidate, root=tmp_path)
    assert retained.utc_text(binding.first_retained_sample_at) == "2026-08-30T15:09:35.034000Z"
    assert retained.utc_text(binding.eligible_at) == "2026-09-13T15:09:35.034000Z"
    assert candidate["observation_end"] == "2026-09-13"
    assert prepared["defects"]["open_p0"] is None
    assert prepared["telemetry"]["tasks"] == []
    assert prepared["rollback"]["production_registry_backup"] is None
    assert prepared["review_snapshot"] == {"evidence": None, "sha256": None}
    assert prepared["approvals"] == {"owner": None, "reviewer": None}


@pytest.fixture
def approved_policy(monkeypatch: pytest.MonkeyPatch) -> str:
    """Use the reviewed policy bytes while the development change is uncommitted."""

    policy = retained._canonical_text_bytes(
        retained.ROOT / "config/tui/migration/tui02_observation_exception.v1.json"
    )
    monkeypatch.setattr(retained, "_committed_policy_bytes", lambda: policy, raising=False)
    return hashlib.sha256(policy).hexdigest()


def _exception_checkpoint(policy_sha256: str, root: Path) -> dict[str, Any]:
    """Build a synthetic three-day checkpoint for the approved candidate only."""

    source = _checkpoint()
    for identity in ("expected", "observed"):
        source["candidate"][identity]["commit"] = APPROVED_COMMIT
    source_path = root / "source-checkpoint.json"
    source_path.write_text(json.dumps(source), encoding="utf-8")
    candidate = _evidence()["candidate"]
    candidate["candidate_commit"] = APPROVED_COMMIT
    checkpoint = retained.build_exception_checkpoint(
        candidate, source_checkpoint_path=source_path, root=root
    )
    assert checkpoint["observation"]["observation_policy_sha256"] == policy_sha256
    return checkpoint


def test_approved_candidate_binds_exact_three_day_checkpoint(
    tmp_path: Path, approved_policy: str
) -> None:
    """Only the approved production candidate can bind the exact shorter window."""

    evidence = _evidence()
    evidence["candidate"]["candidate_commit"] = APPROVED_COMMIT
    checkpoint = _write_checkpoint(tmp_path, _exception_checkpoint(approved_policy, tmp_path))
    prepared = retained.bind_retained_observation(
        evidence, checkpoint_path=checkpoint, replace=False, root=tmp_path
    )
    binding = retained.validate_retained_observation_checkpoint(
        prepared["candidate"], root=tmp_path
    )
    assert binding.minimum_observation_seconds == 259200
    assert retained.utc_text(binding.eligible_at) == "2026-09-02T15:09:35.034000Z"
    assert (
        prepared["candidate"]["retained_observation"]["observation_policy_sha256"]
        == approved_policy
    )
    assert retained.observation_policy_for(COMMIT).minimum_seconds == 1209600


@pytest.mark.parametrize("fault", ["policy_hash", "version", "backfill", "restart", "candidate"])
def test_three_day_exception_rejects_unqualified_checkpoint(
    tmp_path: Path, approved_policy: str, fault: str
) -> None:
    """A shorter window never bypasses identity, provenance or reset checks."""

    evidence = _evidence()
    evidence["candidate"]["candidate_commit"] = APPROVED_COMMIT
    checkpoint = _exception_checkpoint(approved_policy, tmp_path)
    if fault == "policy_hash":
        checkpoint["observation"]["observation_policy_sha256"] = "0" * 64
    elif fault == "version":
        checkpoint["version"] = retained.CHECKPOINT_VERSION
    elif fault == "backfill":
        checkpoint["observation"]["historical_backfill_used"] = True
    elif fault == "restart":
        checkpoint["gate"]["prometheus_unexpected_restart"] = True
    else:
        evidence["candidate"]["candidate_commit"] = COMMIT
    with pytest.raises(retained.RetainedObservationError):
        retained.bind_retained_observation(
            evidence,
            checkpoint_path=_write_checkpoint(tmp_path, checkpoint),
            replace=False,
            root=tmp_path,
        )


def test_uncommitted_policy_change_cannot_grant_exception(
    monkeypatch: pytest.MonkeyPatch, approved_policy: str
) -> None:
    """The approved policy must match the checked-in policy bytes."""

    assert approved_policy
    monkeypatch.setattr(retained, "_committed_policy_bytes", lambda: b"different policy")
    with pytest.raises(retained.RetainedObservationError, match="committed"):
        retained.observation_policy_for(APPROVED_COMMIT)


def test_three_day_checkpoint_rejects_source_drift(tmp_path: Path, approved_policy: str) -> None:
    """A converted checkpoint cannot outlive its original source bytes."""

    evidence = _evidence()
    evidence["candidate"]["candidate_commit"] = APPROVED_COMMIT
    checkpoint = _write_checkpoint(tmp_path, _exception_checkpoint(approved_policy, tmp_path))
    prepared = retained.bind_retained_observation(
        evidence, checkpoint_path=checkpoint, replace=False, root=tmp_path
    )
    source = tmp_path / "source-checkpoint.json"
    payload = json.loads(source.read_text(encoding="utf-8"))
    payload["gate"]["target_ok"] = False
    source.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(retained.RetainedObservationError):
        retained.validate_retained_observation_checkpoint(prepared["candidate"], root=tmp_path)


def test_three_day_reset_requires_a_new_real_sample(tmp_path: Path, approved_policy: str) -> None:
    """A restart invalidates the short window and cannot reuse its source sample."""

    evidence = _evidence()
    evidence["candidate"]["candidate_commit"] = APPROVED_COMMIT
    checkpoint = _write_checkpoint(tmp_path, _exception_checkpoint(approved_policy, tmp_path))
    bound = retained.bind_retained_observation(
        evidence, checkpoint_path=checkpoint, replace=False, root=tmp_path
    )
    artifact = _reset_artifact(checkpoint)
    for identity in ("expected", "observed"):
        artifact["candidate"][identity]["commit"] = APPROVED_COMMIT
    artifact["previous_observation"]["eligible_at"] = "2026-09-02T15:09:35.034000Z"
    reset_path = tmp_path / "reset.json"
    reset_path.write_text(json.dumps(artifact), encoding="utf-8")
    reset = retained.bind_observation_reset(bound, reset_artifact_path=reset_path, root=tmp_path)
    assert retained.validate_observation_reset(reset["candidate"], root=tmp_path).reset_at
    with pytest.raises(retained.RetainedObservationError, match="reset"):
        retained.bind_retained_observation(
            reset, checkpoint_path=checkpoint, replace=False, root=tmp_path
        )


def test_checkpoint_hash_drift_fails_closed(tmp_path: Path) -> None:
    """A projection cannot survive mutation of its retained source evidence."""

    checkpoint = _write_checkpoint(tmp_path)
    prepared = retained.bind_retained_observation(
        _evidence(),
        checkpoint_path=checkpoint,
        replace=False,
        root=tmp_path,
    )
    checkpoint.write_text(json.dumps({**_checkpoint(), "changed": True}), encoding="utf-8")

    with pytest.raises(retained.RetainedObservationError, match="SHA-256 mismatch"):
        retained.validate_retained_observation_checkpoint(
            prepared["candidate"],
            root=tmp_path,
        )


def test_checkpoint_hash_is_stable_across_checkout_line_endings(tmp_path: Path) -> None:
    """A Git-canonical evidence digest survives a Windows CRLF checkout."""

    checkpoint = _write_checkpoint(tmp_path)
    prepared = retained.bind_retained_observation(
        _evidence(),
        checkpoint_path=checkpoint,
        replace=False,
        root=tmp_path,
    )
    canonical = checkpoint.read_bytes()
    checkpoint.write_bytes(canonical.replace(b"\n", b"\r\n"))

    binding = retained.validate_retained_observation_checkpoint(
        prepared["candidate"],
        root=tmp_path,
    )
    assert (
        binding.evidence_sha256 == prepared["candidate"]["retained_observation"]["evidence_sha256"]
    )


def test_candidate_or_monitoring_drift_cannot_start_the_clock(tmp_path: Path) -> None:
    """Candidate identity and every retained-source health gate remain mandatory."""

    wrong_candidate = _checkpoint()
    wrong_candidate["candidate"]["observed"]["commit"] = "d" * 40
    with pytest.raises(retained.RetainedObservationError, match="identity"):
        retained.bind_retained_observation(
            _evidence(),
            checkpoint_path=_write_checkpoint(tmp_path, wrong_candidate),
            replace=False,
            root=tmp_path,
        )

    unhealthy = _checkpoint()
    unhealthy["gate"]["target_ok"] = False
    with pytest.raises(retained.RetainedObservationError, match="monitoring gates"):
        retained.bind_retained_observation(
            _evidence(),
            checkpoint_path=_write_checkpoint(tmp_path, unhealthy),
            replace=False,
            root=tmp_path,
        )

    side_effecting = _checkpoint()
    side_effecting["side_effects"]["restart"] = True
    with pytest.raises(retained.RetainedObservationError, match="side-effect-free"):
        retained.bind_retained_observation(
            _evidence(),
            checkpoint_path=_write_checkpoint(tmp_path, side_effecting),
            replace=False,
            root=tmp_path,
        )


def test_projection_rejects_shortened_eligibility() -> None:
    """Editing the eligibility timestamp cannot shorten the exact duration."""

    candidate = _evidence()["candidate"]
    candidate["retained_observation"] = {
        "version": retained.BINDING_VERSION,
        "evidence": "checkpoint.json",
        "evidence_sha256": "e" * 64,
        "first_retained_sample_at": "2026-08-30T15:09:35.034000Z",
        "minimum_observation_seconds": retained.MINIMUM_OBSERVATION_SECONDS,
        "eligible_at": "2026-09-13T15:09:35.033999Z",
    }

    with pytest.raises(retained.RetainedObservationError, match="exactly 14 days"):
        retained.parse_retained_observation(candidate)


def test_restart_reset_invalidates_previous_window_and_clears_post_window_evidence(
    tmp_path: Path,
) -> None:
    """A verified web restart forces a new real retained sample before cutover."""

    checkpoint = _write_checkpoint(tmp_path)
    artifact = tmp_path / "reset.json"
    artifact.write_text(json.dumps(_reset_artifact(checkpoint)), encoding="utf-8")

    prepared = retained.bind_observation_reset(
        _evidence_with_retained_checkpoint(checkpoint),
        reset_artifact_path=artifact,
        root=tmp_path,
    )

    candidate = prepared["candidate"]
    assert candidate["retained_observation"] is None
    assert candidate["observation_end"] is None
    marker = retained.validate_observation_reset(candidate, root=tmp_path)
    assert retained.utc_text(marker.reset_at) == "2026-09-02T15:38:21.178433Z"
    assert prepared["defects"]["open_p0"] is None
    assert prepared["telemetry"]["tasks"] == []
    assert prepared["rollback"]["production_registry_backup"] is None
    assert prepared["review_snapshot"] == {"evidence": None, "sha256": None}
    assert prepared["approvals"] == {"owner": None, "reviewer": None}


def test_restart_reset_is_idempotent_after_binding(tmp_path: Path) -> None:
    """The same reset artifact can be dry-run or written again after binding."""

    checkpoint = _write_checkpoint(tmp_path)
    artifact = tmp_path / "reset.json"
    artifact.write_text(json.dumps(_reset_artifact(checkpoint)), encoding="utf-8")
    first = retained.bind_observation_reset(
        _evidence_with_retained_checkpoint(checkpoint),
        reset_artifact_path=artifact,
        root=tmp_path,
    )

    second = retained.bind_observation_reset(
        first,
        reset_artifact_path=artifact,
        root=tmp_path,
    )

    assert second == first


def test_reset_cannot_rebind_the_previous_sample(tmp_path: Path) -> None:
    """A reset cannot be undone by rebinding its old checkpoint."""

    checkpoint = _write_checkpoint(tmp_path)
    artifact = tmp_path / "reset.json"
    artifact.write_text(json.dumps(_reset_artifact(checkpoint)), encoding="utf-8")
    reset = retained.bind_observation_reset(
        _evidence_with_retained_checkpoint(checkpoint), reset_artifact_path=artifact, root=tmp_path
    )
    with pytest.raises(retained.RetainedObservationError, match="reset"):
        retained.bind_retained_observation(
            reset, checkpoint_path=checkpoint, replace=False, root=tmp_path
        )


def test_authorized_evid09_web_only_rehearsal_is_a_supported_reset_reason(
    tmp_path: Path,
) -> None:
    checkpoint = _write_checkpoint(tmp_path)
    artifact_payload = _reset_artifact(checkpoint)
    artifact_payload["reset"]["reason_code"] = "evid09_authorized_web_only_rehearsal"
    artifact = tmp_path / "reset.json"
    artifact.write_text(json.dumps(artifact_payload), encoding="utf-8")

    prepared = retained.bind_observation_reset(
        _evidence_with_retained_checkpoint(checkpoint),
        reset_artifact_path=artifact,
        root=tmp_path,
    )

    marker = retained.validate_observation_reset(prepared["candidate"], root=tmp_path)
    assert marker.reason_code == "evid09_authorized_web_only_rehearsal"


def test_restart_reset_rejects_artifact_with_wrong_previous_checkpoint(tmp_path: Path) -> None:
    """A reset cannot silently detach from the retained source it invalidates."""

    checkpoint = _write_checkpoint(tmp_path)
    artifact_payload = _reset_artifact(checkpoint)
    artifact_payload["previous_observation"][
        "first_retained_sample_at"
    ] = "2026-08-30T15:09:35.033999Z"
    artifact = tmp_path / "reset.json"
    artifact.write_text(json.dumps(artifact_payload), encoding="utf-8")

    with pytest.raises(retained.RetainedObservationError, match="previous checkpoint"):
        retained.bind_observation_reset(
            _evidence_with_retained_checkpoint(checkpoint),
            reset_artifact_path=artifact,
            root=tmp_path,
        )


def test_retained_sample_before_reset_marker_is_rejected(tmp_path: Path) -> None:
    """A stale retained projection cannot be restored beside a reset marker."""

    checkpoint = _write_checkpoint(tmp_path)
    artifact = tmp_path / "reset.json"
    artifact.write_text(json.dumps(_reset_artifact(checkpoint)), encoding="utf-8")
    prepared = retained.bind_observation_reset(
        _evidence_with_retained_checkpoint(checkpoint),
        reset_artifact_path=artifact,
        root=tmp_path,
    )
    prepared["candidate"]["retained_observation"] = prepared["candidate"]["observation_reset"][
        "previous_retained_observation"
    ]

    with pytest.raises(retained.RetainedObservationError, match="predates"):
        retained.parse_retained_observation(prepared["candidate"])
