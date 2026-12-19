#!/usr/bin/env python3
"""Build an immutable candidate-bound release rehearsal evidence bundle."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import shutil
from pathlib import Path
from typing import cast

from apps.data_center.infrastructure.financial_first_batch_release import (
    FIRST_BATCH_CAPABILITIES,
    FIRST_BATCH_MANIFEST_SCHEMA,
    FIRST_BATCH_PROFILE,
    FIRST_BATCH_REPORT_SCHEMAS,
    first_batch_policy,
    read_first_batch_json,
    validate_first_batch_manifest,
)
from apps.data_center.infrastructure.rehearsal_identity import (
    parse_rehearsal_identities,
    rehearsal_identity_dict,
)
from shared.release_rehearsal_file_io import RehearsalFileReadError, read_regular_file

REQUIRED_SCHEMAS = {
    "real_response_unit_replay": "release.real-response-unit-replay.v1",
    "full_universe_capacity": "release.full-universe-capacity.v2",
    "production_policy_parity": "release.production-policy-parity.v1",
    "isolated_write_rehearsal": "release.isolated-write-rehearsal.v1",
    "akshare_financial_slice": "release.akshare-financial-slice.v1",
    "financial_scope_capacity": "release.financial-scope-capacity.v1",
    "stage_environment_preflight": "release.s6-stage-environment-preflight.v1",
    "isolated_database_migrations": "release.isolated-database-migrations.v1",
    "financial_scope_authorization": "release.financial-scope-authorization.v1",
    "candidate_regression_evidence": "release.candidate-regression-evidence.v1",
}
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
IMAGE_ID_RE = re.compile(r"sha256:[0-9a-f]{64}")
RELEASE_TAG_RE = re.compile(r"[0-9]{14}")
ASSET_CODE_RE = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
MIGRATION_NAME_RE = re.compile(r"[a-z][a-z0-9_]*\.[0-9][A-Za-z0-9_]*")
DATABASE_NAME_RE = re.compile(r"agom_release_rehearsal_[a-z0-9_]+")
DATABASE_HOST_RE = re.compile(r"agom-s6-postgres-[a-z0-9-]+")
MIGRATION_COMMAND = "python -m scripts.manage_vps_migrations migrate --noinput"
MIGRATOR_DATABASE_ROLE = "agomtradepro_migrator"
ISOLATED_DATABASE_MIGRATION_FIELDS = frozenset(
    {
        "schema",
        "kind",
        "outcome",
        "candidate_sha",
        "candidate_source_attestation",
        "candidate_image_id",
        "target_trade_date",
        "universe_sha256",
        "provider_identities_sha256",
        "evidence_mode",
        "started_at",
        "finished_at",
        "database_name",
        "database_host",
        "database_address",
        "database_port",
        "database_container_id",
        "migration_command",
        "migrator_database_role",
        "pending_before",
        "pending_after",
        "applied_migrations",
    }
)
MAX_BUNDLE_BYTES = 64 * 1024 * 1024
RELEASE_POLICY_PATH = (
    Path(__file__).resolve().parents[1] / "governance/release_rehearsal_policy.json"
)


def _read(path: Path, limit: int = MAX_BUNDLE_BYTES) -> bytes:
    try:
        return read_regular_file(path.parent, path.name, limit)
    except RehearsalFileReadError as exc:
        raise ValueError("REHEARSAL_BUNDLE_ARTIFACT_INVALID") from exc


def _json(path: Path) -> dict[str, object]:
    try:
        value: object = json.loads(_read(path))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("REHEARSAL_BUNDLE_JSON_INVALID") from exc
    if not isinstance(value, dict):
        raise ValueError("REHEARSAL_BUNDLE_JSON_INVALID")
    return cast(dict[str, object], value)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_provider_settings_digest(payload: dict[str, object]) -> str:
    """Hash the canonical JSON representation used by the parity collector."""
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )
    return _digest(canonical.encode("utf-8"))


def _is_ip_address(value: object) -> bool:
    """Return whether a secret-free report value is a syntactically valid IP address."""
    if not isinstance(value, str):
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _validate_isolated_database_migrations(payload: dict[str, object]) -> None:
    """Reject migration evidence outside the fixed disposable-database contract."""
    pending_before = payload.get("pending_before")
    pending_after = payload.get("pending_after")
    applied_migrations = payload.get("applied_migrations")
    if set(payload) != ISOLATED_DATABASE_MIGRATION_FIELDS:
        raise ValueError("REHEARSAL_BUNDLE_MIGRATION_REPORT_INVALID")
    if (
        payload.get("candidate_source_attestation") != "image_release_manifest"
        or payload.get("evidence_mode") != "isolated_postgresql_migrations"
        or payload.get("migration_command") != MIGRATION_COMMAND
        or payload.get("migrator_database_role") != MIGRATOR_DATABASE_ROLE
        or not isinstance(payload.get("database_name"), str)
        or DATABASE_NAME_RE.fullmatch(cast(str, payload.get("database_name"))) is None
        or not isinstance(payload.get("database_host"), str)
        or DATABASE_HOST_RE.fullmatch(cast(str, payload.get("database_host"))) is None
        or not _is_ip_address(payload.get("database_address"))
        or type(payload.get("database_port")) is not int
        or not 1 <= cast(int, payload.get("database_port")) <= 65535
        or not isinstance(payload.get("database_container_id"), str)
        or SHA256_RE.fullmatch(cast(str, payload.get("database_container_id"))) is None
    ):
        raise ValueError("REHEARSAL_BUNDLE_MIGRATION_REPORT_INVALID")
    if (
        not isinstance(pending_before, list)
        or any(
            not isinstance(name, str) or MIGRATION_NAME_RE.fullmatch(name) is None
            for name in pending_before
        )
        or pending_before != sorted(set(pending_before))
        or pending_after != []
        or not isinstance(applied_migrations, list)
        or applied_migrations != pending_before
    ):
        raise ValueError("REHEARSAL_BUNDLE_MIGRATION_REPORT_INVALID")


def _artifact_refs(value: object) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    if isinstance(value, dict):
        path = value.get("path")
        digest = value.get("sha256", value.get("ciphertext_sha256"))
        # A suspension is retained by the probe, outside the quote replay rows.
        # Only typed response references bind their bytes through body_sha256.
        if value.get("schema") == "release.provider-response-artifact-ref.v1":
            body_digest = value.get("body_sha256")
            if not isinstance(path, str) or not isinstance(body_digest, str):
                raise ValueError("REHEARSAL_BUNDLE_DIGEST_INVALID")
            if digest is not None and digest != body_digest:
                raise ValueError("REHEARSAL_BUNDLE_DIGEST_MISMATCH")
            digest = body_digest
        if isinstance(path, str) and isinstance(digest, str):
            refs.append((path, digest))
        for child in value.values():
            refs.extend(_artifact_refs(child))
    elif isinstance(value, list):
        for child in value:
            refs.extend(_artifact_refs(child))
    return refs


def _resolve(base: Path, relative: str) -> Path:
    relative_path = Path(relative)
    if (
        not relative
        or "\\" in relative
        or relative_path.is_absolute()
        or relative_path.drive
        or ".." in relative_path.parts
    ):
        raise ValueError("REHEARSAL_BUNDLE_PATH_INVALID")
    unresolved = base
    for part in relative_path.parts:
        unresolved /= part
        if unresolved.is_symlink():
            raise ValueError("REHEARSAL_BUNDLE_ARTIFACT_INVALID")
    candidate = unresolved.resolve()
    try:
        candidate.relative_to(base.resolve())
    except ValueError as exc:
        raise ValueError("REHEARSAL_BUNDLE_PATH_INVALID") from exc
    return candidate


def _copy_graph(
    report_path: Path, destination: Path, *, maximum_total_bytes: int = MAX_BUNDLE_BYTES
) -> tuple[str, int]:
    source_root = report_path.resolve().parent
    queue = [report_path.resolve()]
    copied: dict[str, str] = {}
    total = 0
    while queue:
        source = queue.pop(0)
        relative = source.relative_to(source_root).as_posix()
        raw = _read(source)
        digest = _digest(raw)
        if relative in copied:
            if copied[relative] != digest:
                raise ValueError("REHEARSAL_BUNDLE_ARTIFACT_COLLISION")
            continue
        copied[relative] = digest
        total += len(raw)
        if total > maximum_total_bytes:
            raise ValueError("REHEARSAL_BUNDLE_SIZE_LIMIT")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            payload: object = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError):
            continue
        for child_path, expected_digest in _artifact_refs(payload):
            if SHA256_RE.fullmatch(expected_digest) is None:
                raise ValueError("REHEARSAL_BUNDLE_DIGEST_INVALID")
            child = _resolve(source.parent, child_path)
            child_raw = _read(child)
            if _digest(child_raw) != expected_digest:
                raise ValueError("REHEARSAL_BUNDLE_DIGEST_MISMATCH")
            queue.append(child)
    return _digest(_read(report_path)), total


def build_manifest(
    *,
    reports: dict[str, Path],
    output_dir: Path,
    candidate_sha: str,
    target_trade_date: str,
    universe_sha256: str,
    provider_identities_sha256: str,
    provider_settings_raw_file_sha256: str,
    provider_settings_canonical_payload_sha256: str,
    candidate_image_id: str,
    release_tag: str,
    image_tag: str,
    profile: str = "full-market",
    batch_scope_sha256: str | None = None,
) -> Path:
    """Copy each hash-linked report graph and create one exclusive manifest."""
    if profile == FIRST_BATCH_PROFILE:
        return _build_first_batch_manifest(
            reports=reports,
            output_dir=output_dir,
            batch_scope_sha256=batch_scope_sha256,
            identity={
                "candidate_sha": candidate_sha,
                "target_trade_date": target_trade_date,
                "universe_sha256": universe_sha256,
                "provider_identities_sha256": provider_identities_sha256,
                "provider_settings_raw_file_sha256": provider_settings_raw_file_sha256,
                "provider_settings_canonical_payload_sha256": provider_settings_canonical_payload_sha256,
                "candidate_image_id": candidate_image_id,
                "release_tag": release_tag,
                "image_tag": image_tag,
            },
        )
    if profile != "full-market" or batch_scope_sha256 is not None:
        raise ValueError("REHEARSAL_BUNDLE_PROFILE_INVALID")
    if output_dir.exists():
        raise ValueError("REHEARSAL_BUNDLE_OUTPUT_EXISTS")
    if (
        COMMIT_RE.fullmatch(candidate_sha) is None
        or SHA256_RE.fullmatch(universe_sha256) is None
        or SHA256_RE.fullmatch(provider_identities_sha256) is None
        or SHA256_RE.fullmatch(provider_settings_raw_file_sha256) is None
        or SHA256_RE.fullmatch(provider_settings_canonical_payload_sha256) is None
        or IMAGE_ID_RE.fullmatch(candidate_image_id) is None
        or RELEASE_TAG_RE.fullmatch(release_tag) is None
        or image_tag != f"agomtradepro-web:{release_tag}"
        or set(reports) != set(REQUIRED_SCHEMAS)
    ):
        raise ValueError("REHEARSAL_BUNDLE_IDENTITY_INVALID")
    policy = _json(RELEASE_POLICY_PATH).get("evidence_bundle")
    if (
        not isinstance(policy, dict)
        or policy.get("maximum_file_bytes") != MAX_BUNDLE_BYTES
        or type(policy.get("maximum_total_bytes")) is not int
        or cast(int, policy["maximum_total_bytes"]) < MAX_BUNDLE_BYTES
    ):
        raise ValueError("REHEARSAL_BUNDLE_RESOURCE_POLICY_INVALID")
    maximum_total_bytes = cast(int, policy["maximum_total_bytes"])
    loaded = {kind: _json(path) for kind, path in reports.items()}
    for kind, payload in loaded.items():
        if (
            payload.get("schema") != REQUIRED_SCHEMAS[kind]
            or payload.get("kind") != kind
            or (
                payload.get("outcome") != "success"
                and not (
                    kind == "financial_scope_capacity"
                    and payload.get("outcome") == "partial"
                    and payload.get("evidence_mode") == "isolated_partial_financial_capture"
                    and payload.get("capabilities") == {"financial_refresh": False}
                )
            )
            or payload.get("candidate_sha") != candidate_sha
            or payload.get("target_trade_date") != target_trade_date
            or payload.get("universe_sha256") != universe_sha256
            or payload.get("provider_identities_sha256") != provider_identities_sha256
            or (
                kind != "candidate_regression_evidence"
                and payload.get("candidate_image_id") != candidate_image_id
            )
        ):
            raise ValueError("REHEARSAL_BUNDLE_REPORT_MISMATCH")
    raw_codes = loaded["full_universe_capacity"].get("asset_codes")
    raw_identities = loaded["akshare_financial_slice"].get("provider_identities")
    normalized_identities = (
        [
            rehearsal_identity_dict(identity)
            for identity in parse_rehearsal_identities(raw_identities)
        ]
        if isinstance(raw_identities, list)
        else []
    )
    if (
        not isinstance(raw_codes, list)
        or not raw_codes
        or any(
            not isinstance(code, str) or ASSET_CODE_RE.fullmatch(code) is None for code in raw_codes
        )
        or raw_codes != sorted(set(raw_codes))
        or _digest(
            json.dumps(
                raw_codes, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode()
        )
        != universe_sha256
        or loaded["full_universe_capacity"].get("universe_count") != len(raw_codes)
        or loaded["full_universe_capacity"].get("measured_asset_count") != len(raw_codes)
        or not isinstance(raw_identities, list)
        or not raw_identities
        or _digest(
            json.dumps(normalized_identities, sort_keys=True, separators=(",", ":")).encode()
        )
        != provider_identities_sha256
    ):
        raise ValueError("REHEARSAL_BUNDLE_FROZEN_IDENTITY_INVALID")
    release_universe: dict[str, object] = {
        "asset_count": len(raw_codes),
        "asset_codes": raw_codes,
        "sha256": universe_sha256,
    }
    financial_capacity = loaded["financial_scope_capacity"]
    if (
        financial_capacity.get("release_universe") != release_universe
        or financial_capacity.get("provider_identities_sha256") != provider_identities_sha256
    ):
        raise ValueError("REHEARSAL_BUNDLE_FINANCIAL_SCOPE_BINDING_INVALID")
    _validate_isolated_database_migrations(loaded["isolated_database_migrations"])
    authorization = loaded["financial_scope_authorization"]
    if (
        authorization.get("evidence_mode") != "isolated_personal_system_owner_authorization"
        or authorization.get("provider_request_count") != 0
        or authorization.get("fact_writes") != 0
        or authorization.get("publication_writes") != 0
        or authorization.get("production_writes") != 0
        or authorization.get("production_manifest_review_satisfied") is not False
    ):
        raise ValueError("REHEARSAL_BUNDLE_FINANCIAL_SCOPE_AUTHORIZATION_INVALID")
    parity = loaded["production_policy_parity"]
    settings = parity.get("provider_settings")
    if not isinstance(settings, dict) or any(not isinstance(key, str) for key in settings):
        raise ValueError("REHEARSAL_BUNDLE_POLICY_SETTINGS_INVALID")
    if (
        parity.get("provider_settings_raw_file_sha256") != provider_settings_raw_file_sha256
        or parity.get("provider_settings_canonical_payload_sha256")
        != provider_settings_canonical_payload_sha256
        or _canonical_provider_settings_digest(cast(dict[str, object], settings))
        != provider_settings_canonical_payload_sha256
    ):
        raise ValueError("REHEARSAL_BUNDLE_POLICY_SETTINGS_MISMATCH")
    output_dir.mkdir(parents=True, exist_ok=False)
    references: list[dict[str, str]] = []
    total = 0
    try:
        for kind in REQUIRED_SCHEMAS:
            report_path = reports[kind]
            kind_dir = output_dir / kind
            kind_dir.mkdir()
            digest, copied_bytes = _copy_graph(
                report_path, kind_dir, maximum_total_bytes=maximum_total_bytes
            )
            total += copied_bytes
            if total > maximum_total_bytes:
                raise ValueError("REHEARSAL_BUNDLE_SIZE_LIMIT")
            references.append(
                {
                    "kind": kind,
                    "path": f"{kind}/{report_path.name}",
                    "sha256": digest,
                }
            )
        manifest = {
            "schema": "release.rehearsal-manifest.v1",
            "candidate_sha": candidate_sha,
            "target_trade_date": target_trade_date,
            "universe_sha256": universe_sha256,
            "provider_identities_sha256": provider_identities_sha256,
            "provider_settings_raw_file_sha256": provider_settings_raw_file_sha256,
            "provider_settings_canonical_payload_sha256": (
                provider_settings_canonical_payload_sha256
            ),
            "candidate_image_id": candidate_image_id,
            "release_tag": release_tag,
            "image_tag": image_tag,
            "release_universe": release_universe,
            "provider_identities": raw_identities,
            "reports": references,
            "capabilities": {
                "market_refresh": True,
                "financial_refresh": financial_capacity.get("outcome") == "success",
            },
        }
        path = output_dir / "release-rehearsal-manifest.json"
        raw = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
        with path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return path
    except Exception:
        shutil.rmtree(output_dir, ignore_errors=True)
        raise


def _build_first_batch_manifest(
    *,
    reports: dict[str, Path],
    output_dir: Path,
    batch_scope_sha256: str | None,
    identity: dict[str, str],
) -> Path:
    """Build an explicitly limited financial release; never label it a full S6 bundle."""
    first_batch_policy(RELEASE_POLICY_PATH)
    if output_dir.exists() or set(reports) != set(FIRST_BATCH_REPORT_SCHEMAS):
        raise ValueError("FIRST_BATCH_REPORT_SET_OR_OUTPUT_INVALID")
    patterns = {
        "candidate_sha": COMMIT_RE,
        "candidate_image_id": IMAGE_ID_RE,
        "release_tag": RELEASE_TAG_RE,
        **dict.fromkeys(
            (
                "universe_sha256",
                "provider_identities_sha256",
                "provider_settings_raw_file_sha256",
                "provider_settings_canonical_payload_sha256",
            ),
            SHA256_RE,
        ),
    }
    if (
        any(pattern.fullmatch(identity[key]) is None for key, pattern in patterns.items())
        or identity["image_tag"] != f"agomtradepro-web:{identity['release_tag']}"
    ):
        raise ValueError("FIRST_BATCH_IDENTITY_INVALID")
    loaded = {kind: read_first_batch_json(path.parent, path.name) for kind, path in reports.items()}
    for kind, report in loaded.items():
        if (
            report.get("schema") != FIRST_BATCH_REPORT_SCHEMAS[kind]
            or report.get("kind") != kind
            or report.get("outcome") != "success"
            or any(
                report.get(key) != identity[key]
                for key in (
                    "candidate_sha",
                    "target_trade_date",
                    "universe_sha256",
                    "provider_identities_sha256",
                )
            )
            or (
                kind != "candidate_regression_evidence"
                and report.get("candidate_image_id") != identity["candidate_image_id"]
            )
        ):
            raise ValueError("FIRST_BATCH_REPORT_IDENTITY_MISMATCH")
    scoped = loaded["first_financial_batch"]
    codes = scoped.get("asset_codes")
    if scoped.get("batch_scope_sha256") != batch_scope_sha256:
        raise ValueError("FIRST_BATCH_SCOPE_MISMATCH")
    identities = loaded["production_policy_parity"].get("provider_identities")
    manifest: dict[str, object] = {
        **identity,
        "schema": FIRST_BATCH_MANIFEST_SCHEMA,
        "profile": FIRST_BATCH_PROFILE,
        "batch_scope_sha256": batch_scope_sha256,
        "release_universe": {
            "asset_count": len(codes) if isinstance(codes, list) else 0,
            "asset_codes": codes,
            "sha256": identity["universe_sha256"],
        },
        "provider_identities": identities,
        "capabilities": FIRST_BATCH_CAPABILITIES,
    }
    validate_first_batch_manifest(manifest)
    _validate_isolated_database_migrations(loaded["isolated_database_migrations"])
    normalized = [rehearsal_identity_dict(row) for row in parse_rehearsal_identities(identities)]
    if (
        _digest(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode())
        != identity["provider_identities_sha256"]
    ):
        raise ValueError("FIRST_BATCH_PROVIDER_MISMATCH")
    output_dir.mkdir(parents=True, exist_ok=False)
    refs: list[dict[str, str]] = []
    total = 0
    try:
        for kind, path in reports.items():
            destination = output_dir / kind
            destination.mkdir()
            digest, copied = _copy_graph(path, destination)
            total += copied
            if total > MAX_BUNDLE_BYTES:
                raise ValueError("FIRST_BATCH_BUNDLE_SIZE_LIMIT")
            refs.append({"kind": kind, "path": f"{kind}/{path.name}", "sha256": digest})
        manifest["reports"] = refs
        target = output_dir / "release-rehearsal-manifest.json"
        with target.open("xb") as stream:
            stream.write((json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
        return target
    except (OSError, ValueError, TypeError):
        shutil.rmtree(output_dir)
        raise


def main() -> int:
    """Build one immutable bundle from every policy-required producer report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", choices=("full-market", FIRST_BATCH_PROFILE), default="full-market"
    )
    parser.add_argument("--batch-scope-sha256")
    for kind in dict.fromkeys((*REQUIRED_SCHEMAS, *FIRST_BATCH_REPORT_SCHEMAS)):
        parser.add_argument(f"--{kind.replace('_', '-')}", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--candidate-sha", required=True)
    parser.add_argument("--target-trade-date", required=True)
    parser.add_argument("--universe-sha256", required=True)
    parser.add_argument("--provider-identities-sha256", required=True)
    parser.add_argument("--provider-settings-raw-file-sha256", required=True)
    parser.add_argument("--provider-settings-canonical-payload-sha256", required=True)
    parser.add_argument("--candidate-image-id", required=True)
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--image-tag", required=True)
    args = parser.parse_args()
    required = (
        FIRST_BATCH_REPORT_SCHEMAS if args.profile == FIRST_BATCH_PROFILE else REQUIRED_SCHEMAS
    )
    supplied = {
        kind: getattr(args, kind)
        for kind in dict.fromkeys((*REQUIRED_SCHEMAS, *FIRST_BATCH_REPORT_SCHEMAS))
        if getattr(args, kind) is not None
    }
    if set(supplied) != set(required):
        parser.error("Supply exactly the reports required by the selected profile.")
    path = build_manifest(
        reports=supplied,
        output_dir=args.output_dir,
        candidate_sha=args.candidate_sha,
        target_trade_date=args.target_trade_date,
        universe_sha256=args.universe_sha256,
        provider_identities_sha256=args.provider_identities_sha256,
        provider_settings_raw_file_sha256=args.provider_settings_raw_file_sha256,
        provider_settings_canonical_payload_sha256=(
            args.provider_settings_canonical_payload_sha256
        ),
        candidate_image_id=args.candidate_image_id,
        release_tag=args.release_tag,
        image_tag=args.image_tag,
        profile=args.profile,
        batch_scope_sha256=args.batch_scope_sha256,
    )
    print(json.dumps({"outcome": "success", "manifest": str(path)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
