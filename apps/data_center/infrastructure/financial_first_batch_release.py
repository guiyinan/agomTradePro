"""Bounded release evidence for the existing first-ten financial writer only."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

from apps.data_center.domain.publication_lanes import FINANCIAL_BATCH_SECURITIES
from shared.release_rehearsal_file_io import read_regular_file

FIRST_BATCH_PROFILE = "first-financial-batch"
FIRST_BATCH_MANIFEST_SCHEMA = "release.first-financial-batch-manifest.v1"
FIRST_BATCH_REPORT_SCHEMAS = {
    "production_policy_parity": "release.production-policy-parity.v1",
    "isolated_database_migrations": "release.isolated-database-migrations.v1",
    "isolated_write_rehearsal": "release.isolated-write-rehearsal.v1",
    "candidate_regression_evidence": "release.candidate-regression-evidence.v1",
    "first_financial_batch": "release.first-financial-batch.v1",
}
FIRST_BATCH_CAPABILITIES = {
    "first_financial_batch": True,
    "market_refresh": False,
    "financial_refresh": False,
    "data02_exit": False,
}
FIRST_BATCH_ENVIRONMENT_STAGES = (
    "isolated_database_migrations",
    "production_policy_parity",
    "isolated_postgresql_write",
    "github_ci_evidence",
    "bundle_build",
    "release_validator",
)
FIRST_BATCH_REQUIRED_CI_WORKFLOWS = (
    "Architecture Layer Guard",
    "CI Fast Feedback",
    "Consistency Check",
    "Security Scan",
    "Nightly Tests",
    "Quote Metric PostgreSQL contracts",
    "Publication PostgreSQL contracts",
)
ENVIRONMENT_CATEGORIES = frozenset(
    {
        "filesystem",
        "transfer_encoding",
        "network_egress",
        "identity_and_secrets",
        "resources_and_time",
        "external_state",
    }
)
_FILE_LIMIT = 64 * 1024 * 1024


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("FIRST_BATCH_DUPLICATE_JSON_KEY")
        result[name] = value
    return result


def read_first_batch_json(
    root: Path, relative: str, digest: str | None = None
) -> dict[str, object]:
    """Read one bounded regular file, rejecting duplicate keys and changed bytes."""
    raw = read_regular_file(root, relative, _FILE_LIMIT)
    if digest is not None and hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("FIRST_BATCH_ARTIFACT_DIGEST_MISMATCH")
    value: object = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("FIRST_BATCH_JSON_INVALID")
    return cast(dict[str, object], value)


def _mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError("FIRST_BATCH_OBJECT_INVALID")
    return cast(dict[str, object], value)


def _token(value: object, pattern: str) -> str:
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError("FIRST_BATCH_IDENTITY_INVALID")
    return value


def first_batch_reference(root: Path, value: object) -> dict[str, object]:
    """Reopen a hash-pinned artifact under its report's own directory."""
    reference = _mapping(value)
    if set(reference) != {"path", "sha256"} or not isinstance(reference["path"], str):
        raise ValueError("FIRST_BATCH_REFERENCE_INVALID")
    digest = _token(reference["sha256"], r"[0-9a-f]{64}")
    return read_first_batch_json(root, reference["path"], digest)


def first_batch_graph_digest(
    root: Path,
    filename: str,
    *,
    validity_deadlines: list[datetime] | None = None,
    max_age: timedelta = timedelta(hours=24),
) -> str:
    """Recompute every listed artifact, including nested proofs and JUnit, without following links."""
    queue: list[tuple[str, str | None]] = [(filename, None)]
    seen: dict[str, str] = {}
    total = 0

    def references(value: object) -> list[tuple[str, str]]:
        if isinstance(value, dict):
            result: list[tuple[str, str]] = []
            if isinstance(value.get("path"), str) and isinstance(value.get("sha256"), str):
                result.append((value["path"], _token(value["sha256"], r"[0-9a-f]{64}")))
            for child in value.values():
                result.extend(references(child))
            return result
        if isinstance(value, list):
            return [item for child in value for item in references(child)]
        return []

    while queue:
        relative, expected = queue.pop()
        raw = read_regular_file(root, relative, _FILE_LIMIT)
        digest = hashlib.sha256(raw).hexdigest()
        if expected is not None and digest != expected:
            raise ValueError("FIRST_BATCH_ARTIFACT_DIGEST_MISMATCH")
        if relative in seen:
            if seen[relative] != digest:
                raise ValueError("FIRST_BATCH_GRAPH_CHANGED")
            continue
        seen[relative] = digest
        total += len(raw)
        if total > _FILE_LIMIT:
            raise ValueError("FIRST_BATCH_BUNDLE_SIZE_LIMIT")
        try:
            payload: object = json.loads(raw, object_pairs_hook=_unique)
        except (UnicodeError, json.JSONDecodeError):
            continue
        if (
            validity_deadlines is not None
            and isinstance(payload, dict)
            and isinstance(payload.get("schema"), str)
            and payload["schema"].startswith("release.")
            and "finished_at" in payload
        ):
            finished = datetime.fromisoformat(str(payload["finished_at"]))
            if finished.utcoffset() is None:
                raise ValueError("FIRST_BATCH_TIME_INVALID")
            validity_deadlines.append(finished + min(max_age, timedelta(hours=24)))
        for path, sha in references(payload):
            queue.append(((Path(relative).parent / path).as_posix(), sha))
    return hashlib.sha256(
        json.dumps(seen, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def copy_first_batch_graph(source: Path, destination: Path) -> tuple[str, int]:
    """Copy a verified first-ten proof graph exclusively, preserving relative artifact paths."""
    root = source.absolute().parent
    first_batch_graph_digest(root, source.name)
    queue = [source.name]
    copied: set[str] = set()
    total = 0

    def references(value: object) -> list[str]:
        if isinstance(value, dict):
            paths = (
                [value["path"]]
                if isinstance(value.get("path"), str) and isinstance(value.get("sha256"), str)
                else []
            )
            return paths + [path for child in value.values() for path in references(child)]
        if isinstance(value, list):
            return [path for child in value for path in references(child)]
        return []

    while queue:
        relative = queue.pop()
        if relative in copied:
            continue
        raw = read_regular_file(root, relative, _FILE_LIMIT)
        copied.add(relative)
        total += len(raw)
        if total > _FILE_LIMIT:
            raise ValueError("FIRST_BATCH_BUNDLE_SIZE_LIMIT")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            value: object = json.loads(raw, object_pairs_hook=_unique)
        except (UnicodeError, json.JSONDecodeError):
            continue
        queue.extend((Path(relative).parent / path).as_posix() for path in references(value))
    if first_batch_graph_digest(root, source.name) != first_batch_graph_digest(
        destination, source.name
    ):
        raise ValueError("FIRST_BATCH_GRAPH_CHANGED")
    raw = read_regular_file(destination, source.name, _FILE_LIMIT)
    return hashlib.sha256(raw).hexdigest(), total


def _time_window(payload: Mapping[str, object], now: datetime, max_age: timedelta) -> None:
    try:
        start = datetime.fromisoformat(str(payload.get("started_at")))
        finish = datetime.fromisoformat(str(payload.get("finished_at")))
    except ValueError as exc:
        raise ValueError("FIRST_BATCH_TIME_INVALID") from exc
    if (
        now.utcoffset() is None
        or start.utcoffset() is None
        or finish.utcoffset() is None
        or max_age <= timedelta(0)
        or max_age > timedelta(hours=24)
        or start > finish
        or finish > now + timedelta(minutes=5)
        or now - finish > max_age
    ):
        raise ValueError("FIRST_BATCH_EVIDENCE_STALE_OR_TIME_INVALID")


def _proof(
    root: Path,
    reference: object,
    schema: str,
    report: Mapping[str, object],
    now: datetime,
    max_age: timedelta,
) -> dict[str, object]:
    proof = first_batch_reference(root, reference)
    if (
        proof.get("schema") != schema
        or proof.get("outcome") != "success"
        or any(
            proof.get(key) != report.get(key)
            for key in (
                "candidate_sha",
                "candidate_image_id",
                "batch_scope_sha256",
                "database_identity_sha256",
            )
        )
    ):
        raise ValueError("FIRST_BATCH_SAFETY_IDENTITY_MISMATCH")
    _time_window(proof, now, max_age)
    return proof


def validate_first_batch_report(
    report: Mapping[str, object],
    root: Path,
    *,
    now: datetime,
    max_age: timedelta,
) -> dict[str, object]:
    """Require ten real writes plus backup, shared-reader, rollback and environment proofs.

    Native value, filing, source-time and Owner checks are additionally repeated by
    the production writer against its independently pinned NativeBatchInputs.
    """
    candidate = _token(report.get("candidate_sha"), r"[0-9a-f]{40}")
    image = _token(report.get("candidate_image_id"), r"sha256:[0-9a-f]{64}")
    scope = _token(report.get("batch_scope_sha256"), r"[0-9a-f]{64}")
    _token(report.get("database_identity_sha256"), r"[0-9a-f]{64}")
    codes = report.get("asset_codes")
    if (
        report.get("schema") != FIRST_BATCH_REPORT_SCHEMAS["first_financial_batch"]
        or report.get("kind") != "first_financial_batch"
        or report.get("outcome") != "success"
        or report.get("evidence_mode") != "isolated_first_ten"
        or type(report.get("maximum_securities")) is not int
        or report["maximum_securities"] != FINANCIAL_BATCH_SECURITIES
        or type(report.get("maximum_physical_attempts")) is not int
        or report["maximum_physical_attempts"] != 2 * FINANCIAL_BATCH_SECURITIES
        or not isinstance(codes, list)
        or len(codes) != FINANCIAL_BATCH_SECURITIES
        or any(
            not isinstance(code, str) or re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code) is None
            for code in codes
        )
        or codes != sorted(set(codes))
    ):
        raise ValueError("FIRST_BATCH_SCOPE_INVALID")
    _time_window(report, now, max_age)
    trial = first_batch_reference(root, report.get("trial"))
    binding = _mapping(trial.get("binding"))
    slices = trial.get("slices")
    if (
        trial.get("schema") not in {f"financial.first-ten-isolated-write.v{i}" for i in range(1, 5)}
        or trial.get("scope_sha256") != scope
        or trial.get("securities_written") != FINANCIAL_BATCH_SECURITIES
        or binding.get("environment") != "isolated"
        or binding.get("candidate_sha") != candidate
        or not isinstance(slices, list)
        or [_mapping(row).get("asset_code") for row in slices] != codes
    ):
        raise ValueError("FIRST_BATCH_TRIAL_MISMATCH")
    backup = _proof(
        root,
        report.get("backup_restore"),
        "release.first-ten-backup-restore.v1",
        report,
        now,
        max_age,
    )
    _token(backup.get("backup_sha256"), r"[0-9a-f]{64}")
    fingerprint = _token(backup.get("source_fingerprint"), r"[0-9a-f]{64}")
    if (
        type(backup.get("backup_bytes")) is not int
        or cast(int, backup["backup_bytes"]) <= 0
        or type(backup.get("source_fact_count")) is not int
        or cast(int, backup["source_fact_count"]) <= 0
        or type(backup.get("restored_fact_count")) is not int
        or backup.get("restored_fact_count") != backup["source_fact_count"]
        or backup.get("restored_fingerprint") != fingerprint
        or type(backup.get("restore_exit_code")) is not int
        or backup["restore_exit_code"] != 0
    ):
        raise ValueError("FIRST_BATCH_BACKUP_RESTORE_INVALID")
    compatibility = _proof(
        root,
        report.get("compatibility"),
        "release.first-ten-compatibility.v1",
        report,
        now,
        max_age,
    )
    standby = _token(compatibility.get("standby_candidate_sha"), r"[0-9a-f]{40}")
    standby_image = _token(compatibility.get("standby_image_id"), r"sha256:[0-9a-f]{64}")
    _token(compatibility.get("standby_release_tag"), r"[0-9]{14}")
    raw_plan = compatibility.get("migration_plan")
    if not isinstance(raw_plan, list) or any(
        not isinstance(name, str) or re.fullmatch(r"\w+\.\w+", name) is None for name in raw_plan
    ):
        raise ValueError("FIRST_BATCH_COMPATIBILITY_INVALID")
    migration_plan = cast(list[str], raw_plan)
    if (
        standby == candidate
        or standby_image == image
        or not migration_plan
        or migration_plan != sorted(set(migration_plan))
    ):
        raise ValueError("FIRST_BATCH_COMPATIBILITY_INVALID")
    steps = compatibility.get("steps")
    expected = (
        (candidate, image, "primary_write"),
        (standby, standby_image, "standby_read_write"),
        (candidate, image, "primary_readback"),
    )
    if not isinstance(steps, list) or len(steps) != len(expected):
        raise ValueError("FIRST_BATCH_COMPATIBILITY_INVALID")
    previous: dict[str, object] | None = None
    for value, (sha, image_id, action) in zip(steps, expected, strict=True):
        step = _mapping(value)
        if (
            step.get("candidate_sha") != sha
            or step.get("image_id") != image_id
            or step.get("action") != action
            or step.get("database_identity_sha256") != report.get("database_identity_sha256")
            or type(step.get("fact_count")) is not int
            or cast(int, step["fact_count"]) <= 0
            or (
                previous is not None
                and any(step.get(k) != previous.get(k) for k in ("fact_count", "fingerprint"))
            )
        ):
            raise ValueError("FIRST_BATCH_COMPATIBILITY_INVALID")
        _token(step.get("fingerprint"), r"[0-9a-f]{64}")
        previous = step
    if any(
        compatibility.get(key) is not True
        for key in (
            "legacy_readers_verified",
            "legacy_writers_verified",
            "audit_rollback_verified",
            "permission_revocation_verified",
        )
    ):
        raise ValueError("FIRST_BATCH_SHARED_SAFETY_UNVERIFIED")
    environment = _proof(
        root, report.get("environment"), "release.first-ten-environment.v1", report, now, max_age
    )
    checks = _mapping(environment.get("checks"))
    if (
        set(checks) != ENVIRONMENT_CATEGORIES
        or environment.get("database_scope") != "disposable"
        or type(environment.get("production_writes")) is not int
        or environment["production_writes"] != 0
        or environment.get("automatic_refresh_enabled") is not False
    ):
        raise ValueError("FIRST_BATCH_ENVIRONMENT_INVALID")
    env_ref = _mapping(report.get("environment"))
    environment_root = root / Path(str(env_ref["path"])).parent
    for value in checks.values():
        check = _mapping(value)
        if check.get("status") != "pass":
            raise ValueError("FIRST_BATCH_ENVIRONMENT_INVALID")
        first_batch_reference(environment_root, check.get("evidence"))
    return trial


def first_batch_policy(path: Path) -> dict[str, object]:
    """Require a separately governed, bounded profile without weakening the full profile."""
    policy = read_first_batch_json(path.parent, path.name)
    profiles = _mapping(policy.get("profiles"))
    profile = _mapping(profiles.get(FIRST_BATCH_PROFILE))
    if (
        profile.get("manifest_schema") != FIRST_BATCH_MANIFEST_SCHEMA
        or profile.get("required_reports") != list(FIRST_BATCH_REPORT_SCHEMAS)
        or profile.get("maximum_securities") != FINANCIAL_BATCH_SECURITIES
        or profile.get("maximum_physical_attempts") != 2 * FINANCIAL_BATCH_SECURITIES
        or profile.get("capabilities") != FIRST_BATCH_CAPABILITIES
        or profile.get("maximum_evidence_age_hours") != 24
        or profile.get("environment_stages") != list(FIRST_BATCH_ENVIRONMENT_STAGES)
        or profile.get("required_ci_workflows") != list(FIRST_BATCH_REQUIRED_CI_WORKFLOWS)
    ):
        raise ValueError("FIRST_BATCH_POLICY_INVALID")
    return profile


def validate_first_batch_manifest(manifest: Mapping[str, object]) -> tuple[str, ...]:
    """Reject capability escalation and any wider or different frozen release scope."""
    if (
        manifest.get("schema") != FIRST_BATCH_MANIFEST_SCHEMA
        or manifest.get("profile") != FIRST_BATCH_PROFILE
        or manifest.get("capabilities") != FIRST_BATCH_CAPABILITIES
    ):
        raise ValueError("FIRST_BATCH_MANIFEST_INVALID")
    _token(manifest.get("batch_scope_sha256"), r"[0-9a-f]{64}")
    universe = _mapping(manifest.get("release_universe"))
    codes = universe.get("asset_codes")
    if (
        not isinstance(codes, list)
        or len(codes) != FINANCIAL_BATCH_SECURITIES
        or any(
            not isinstance(code, str) or re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code) is None
            for code in codes
        )
        or codes != sorted(set(codes))
        or universe.get("asset_count") != FINANCIAL_BATCH_SECURITIES
    ):
        raise ValueError("FIRST_BATCH_SCOPE_INVALID")
    digest = hashlib.sha256(
        json.dumps(codes, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    if universe.get("sha256") != digest or manifest.get("universe_sha256") != digest:
        raise ValueError("FIRST_BATCH_UNIVERSE_MISMATCH")
    return tuple(cast(list[str], codes))
