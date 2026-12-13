#!/usr/bin/env python
"""Verify approved STRAT-01 inputs locally without writing business records."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Final, Protocol, cast

_RECEIPT_PATH: Final[str] = (
    "docs/reviews/release-aa7127ff/reports/evidence-strategy/"
    "strat-01-business-owner-review-return-APPROVE-STRAT-20260915-01.json"
)
_RECEIPT_SHA256: Final[str] = "fce6dda8d874f28a339508ee4b64bdd8fcc0055ca6d989ed6e20efc282d6f03b"
_F1_DECISION_PATH: Final[str] = (
    "docs/reviews/owner-scope-freeze-2026-10-18/decision-f-strategy-registration.md"
)
_CAPABILITY_IDS: Final[tuple[str, ...]] = tuple(f"R{number}" for number in range(1, 9))
_SAMPLE_WINDOW_FIELDS: Final[tuple[str, ...]] = (
    "minimum_duration",
    "minimum_periods",
    "minimum_samples",
    "minimum_coverage",
)
_SEMANTIC_FIELDS: Final[tuple[str, ...]] = (
    "benchmark",
    "cost",
    "liquidity",
    "label",
    "invalidation_conditions",
    "retirement_conditions",
    "rollback_conditions",
)
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")


class Strat01ApprovedInputError(ValueError):
    """Raised when the trusted STRAT-01 approval packet is inconsistent."""


class GitBlobReader(Protocol):
    """Read one exact blob from a local Git revision."""

    def __call__(self, repository_root: Path, revision: str, path: str) -> bytes:
        """Return committed bytes without performing network access."""


@dataclass(frozen=True, slots=True)
class VerifiedFile:
    """Exact bytes and hashes checked against a trusted receipt and Git blob."""

    path: str
    git_lf_sha256: str
    worktree_raw_sha256: str
    worktree_lf_sha256: str
    sidecar_matches: bool | None
    content: bytes

    def as_payload(self) -> dict[str, object]:
        """Return JSON-safe verification fields, excluding source bytes."""

        return {
            "path": self.path,
            "git_lf_sha256": self.git_lf_sha256,
            "worktree_raw_sha256": self.worktree_raw_sha256,
            "worktree_lf_sha256": self.worktree_lf_sha256,
            "worktree_matches_git_lf": True,
            "sidecar_matches": self.sidecar_matches,
        }


def _sha256(payload: bytes) -> str:
    """Return a lowercase SHA-256 digest."""

    return hashlib.sha256(payload).hexdigest()


def _lf(payload: bytes, context: str) -> bytes:
    """Normalize CRLF while rejecting lone carriage returns."""

    normalized = payload.replace(b"\r\n", b"\n")
    if b"\r" in normalized:
        raise Strat01ApprovedInputError(f"{context} has a non-canonical carriage return")
    return normalized


def _safe_path(repository_root: Path, relative_path: str) -> Path:
    """Resolve a repository-relative POSIX path without allowing traversal."""

    if "\\" in relative_path or ":" in relative_path:
        raise Strat01ApprovedInputError("approval input path is not canonical")
    parsed = PurePosixPath(relative_path)
    if (
        parsed.is_absolute()
        or not parsed.parts
        or any(part in {".", ".."} for part in parsed.parts)
    ):
        raise Strat01ApprovedInputError("approval input path escapes the repository")
    return repository_root.joinpath(*parsed.parts)


def _mapping(value: object, context: str) -> Mapping[str, object]:
    """Narrow JSON values to string-keyed mappings."""

    if not isinstance(value, Mapping) or any(type(key) is not str for key in value):
        raise Strat01ApprovedInputError(f"{context} must be an object with string keys")
    return cast(Mapping[str, object], value)


def _text(value: object, context: str) -> str:
    """Return non-empty, trimmed text from an input record."""

    if type(value) is not str or not value or value.strip() != value:
        raise Strat01ApprovedInputError(f"{context} must be non-empty text")
    return value


def _hash(value: object, context: str) -> str:
    """Validate one lowercase SHA-256 field."""

    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise Strat01ApprovedInputError(f"{context} must be lowercase SHA-256")
    return value


def _timestamp(value: object, context: str) -> datetime:
    """Parse a timezone-aware ISO-8601 value as UTC."""

    raw = _text(value, context)
    normalized = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise Strat01ApprovedInputError(f"{context} is not valid ISO-8601") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise Strat01ApprovedInputError(f"{context} must include a timezone")
    return parsed.astimezone(UTC)


def _git_blob(repository_root: Path, revision: str, path: str) -> bytes:
    """Read a committed Git blob locally; this command never contacts a remote."""

    result = subprocess.run(
        ["git", "show", f"{revision}:{path}"],
        cwd=repository_root,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise Strat01ApprovedInputError(f"approved Git input is unavailable: {path}")
    return result.stdout


def _verify_file(
    repository_root: Path,
    revision: str,
    path: str,
    expected_sha256: str | None,
    git_blob_reader: GitBlobReader,
    *,
    check_sidecar: bool,
) -> VerifiedFile:
    """Verify one worktree file against its Git blob and receipt hash."""

    worktree_path = _safe_path(repository_root, path)
    if not worktree_path.is_file():
        raise Strat01ApprovedInputError(f"input is missing from the worktree: {path}")
    raw = worktree_path.read_bytes()
    content = _lf(raw, path)
    committed = _lf(git_blob_reader(repository_root, revision, path), f"Git blob {path}")
    if content != committed:
        raise Strat01ApprovedInputError(f"worktree differs from Git content: {path}")
    actual_hash = _sha256(committed)
    if expected_sha256 is not None and actual_hash != _hash(expected_sha256, f"{path}.sha256"):
        raise Strat01ApprovedInputError(f"trusted receipt hash does not match Git content: {path}")

    sidecar_matches: bool | None = None
    if check_sidecar:
        sidecar_path = f"{path}.sha256"
        sidecar_file = _safe_path(repository_root, sidecar_path)
        if not sidecar_file.is_file():
            raise Strat01ApprovedInputError(f"hash sidecar is missing: {sidecar_path}")
        sidecar_content = _lf(sidecar_file.read_bytes(), sidecar_path)
        sidecar_git = _lf(
            git_blob_reader(repository_root, revision, sidecar_path), f"Git blob {sidecar_path}"
        )
        if sidecar_content != sidecar_git:
            raise Strat01ApprovedInputError(
                f"worktree sidecar differs from Git content: {sidecar_path}"
            )
        try:
            fields = sidecar_content.decode("ascii").strip().split()
        except UnicodeDecodeError as error:
            raise Strat01ApprovedInputError(f"sidecar is not ASCII: {sidecar_path}") from error
        if (
            expected_sha256 is None
            or len(fields) != 2
            or fields[0] != expected_sha256
            or fields[1].lstrip("*") != PurePosixPath(path).name
        ):
            raise Strat01ApprovedInputError(
                f"sidecar does not identify approved content: {sidecar_path}"
            )
        sidecar_matches = True

    return VerifiedFile(
        path=path,
        git_lf_sha256=actual_hash,
        worktree_raw_sha256=_sha256(raw),
        worktree_lf_sha256=_sha256(content),
        sidecar_matches=sidecar_matches,
        content=content,
    )


def _decode_json(content: bytes, context: str) -> Mapping[str, object]:
    """Decode UTF-8 JSON and require an object at the root."""

    try:
        decoded = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Strat01ApprovedInputError(f"{context} is not valid UTF-8 JSON") from error
    return _mapping(decoded, context)


def _header_value(document: str, prefix: str, context: str) -> str:
    """Extract one canonical Markdown blockquote value."""

    values = [
        line[len(prefix) :].split("`", 1)[0]
        for line in document.splitlines()
        if line.startswith(prefix)
    ]
    if len(values) != 1 or not values[0]:
        raise Strat01ApprovedInputError(f"{context} is missing or duplicated")
    return values[0]


def _capability_rows(value: object) -> tuple[Mapping[str, object], ...]:
    """Require unique, ordered Owner decisions for exactly R1 through R8."""

    if type(value) is not list:
        raise Strat01ApprovedInputError("receipt.capability_decisions must be an array")
    rows = tuple(_mapping(row, "receipt.capability_decisions[]") for row in value)
    row_ids = tuple(_text(row.get("capability_id"), "capability_id") for row in rows)
    if row_ids != _CAPABILITY_IDS:
        raise Strat01ApprovedInputError(
            "receipt capability identities must be unique and ordered R1-R8"
        )
    return rows


def _f1_decision(
    repository_root: Path, revision: str, git_blob_reader: GitBlobReader
) -> VerifiedFile:
    """Read the independent F1 decision referenced by the approved packet."""

    proof = _verify_file(
        repository_root,
        revision,
        _F1_DECISION_PATH,
        None,
        git_blob_reader,
        check_sidecar=False,
    )
    text = proof.content.decode("utf-8")
    if not all(
        marker in text
        for marker in (
            "OWNER-20261018-F",
            "APPROVE-STRAT-20260915-01",
            "F1 的两阶段自动执行",
        )
    ):
        raise Strat01ApprovedInputError("F1 decision reference is inconsistent")
    return proof


def _verify_capability(
    row: Mapping[str, object],
    capability_id: str,
    repository_root: Path,
    revision: str,
    git_blob_reader: GitBlobReader,
    now: datetime,
    expected_authority: tuple[str, str] | None,
) -> tuple[dict[str, object], VerifiedFile, tuple[str, str]]:
    """Verify one receipt row, referenced document, and dynamic binding fields."""

    if _text(row.get("decision"), f"{capability_id}.decision") != "APPROVE":
        raise Strat01ApprovedInputError(f"{capability_id} is not Owner-approved")
    if _text(row.get("capability_id"), f"{capability_id}.capability_id") != capability_id:
        raise Strat01ApprovedInputError(f"{capability_id} identity mismatch")
    definition = _mapping(row.get("definition"), f"{capability_id}.definition")
    policy = _mapping(row.get("policy"), f"{capability_id}.policy")
    calendar = _mapping(row.get("calendar"), f"{capability_id}.calendar")
    scope = _mapping(row.get("scope"), f"{capability_id}.scope")
    sample_window = _mapping(row.get("sample_window"), f"{capability_id}.sample_window")
    qualification = _mapping(row.get("qualification"), f"{capability_id}.qualification")
    semantics = _mapping(row.get("business_semantics"), f"{capability_id}.business_semantics")
    owner = _mapping(row.get("business_owner"), f"{capability_id}.business_owner")

    document_path = _text(
        definition.get("document_reference"), f"{capability_id}.definition.document_reference"
    )
    policy_path = _text(
        policy.get("decision_rules_reference"), f"{capability_id}.policy.decision_rules_reference"
    )
    if (
        document_path != policy_path
        or not document_path.startswith("docs/business/strategy-research/strat-01/")
        or PurePosixPath(document_path).suffix != ".md"
    ):
        raise Strat01ApprovedInputError(
            f"{capability_id} document reference is outside the approved packet"
        )

    definition_hash = _hash(
        definition.get("document_sha256"), f"{capability_id}.definition.document_sha256"
    )
    policy_hash = _hash(
        policy.get("decision_rules_sha256"), f"{capability_id}.policy.decision_rules_sha256"
    )
    qualification_hash = _hash(
        qualification.get("thresholds_sha256"), f"{capability_id}.qualification.thresholds_sha256"
    )
    if definition_hash != policy_hash or definition_hash != qualification_hash:
        raise Strat01ApprovedInputError(f"{capability_id} policy or qualification hash differs")
    proof = _verify_file(
        repository_root,
        revision,
        document_path,
        definition_hash,
        git_blob_reader,
        check_sidecar=True,
    )

    definition_id = _text(definition.get("id"), f"{capability_id}.definition.id")
    policy_id = _text(policy.get("id"), f"{capability_id}.policy.id")
    version = _text(definition.get("version"), f"{capability_id}.definition.version")
    policy_version = _text(policy.get("version"), f"{capability_id}.policy.version")
    if policy_version != version:
        raise Strat01ApprovedInputError(f"{capability_id} definition and policy versions differ")
    for name, record in (
        ("calendar", calendar),
        ("scope", scope),
        ("qualification", qualification),
    ):
        if _text(record.get("version"), f"{capability_id}.{name}.version") != version:
            raise Strat01ApprovedInputError(
                f"{capability_id} {name} version differs from definition"
            )
    for key in _SAMPLE_WINDOW_FIELDS:
        _text(sample_window.get(key), f"{capability_id}.sample_window.{key}")
    for key in _SEMANTIC_FIELDS:
        _text(semantics.get(key), f"{capability_id}.business_semantics.{key}")
    _text(scope.get("universe_reference"), f"{capability_id}.scope.universe_reference")
    _text(
        qualification.get("thresholds_reference"),
        f"{capability_id}.qualification.thresholds_reference",
    )
    _text(
        qualification.get("falsification_conditions"),
        f"{capability_id}.qualification.falsification_conditions",
    )

    document_text = proof.content.decode("utf-8")
    lines = document_text.splitlines()
    if not lines or not lines[0].startswith(f"# STRAT-01 {capability_id}："):
        raise Strat01ApprovedInputError(f"{capability_id} document heading is inconsistent")
    name = _text(row.get("capability_name"), f"{capability_id}.capability_name")
    if (
        _header_value(document_text, "> Capability：`", f"{capability_id}.Capability")
        != f"{capability_id} / {name}"
    ):
        raise Strat01ApprovedInputError(f"{capability_id} capability header differs from receipt")
    if (
        _header_value(document_text, "> Definition：`", f"{capability_id}.Definition")
        != f"{definition_id} / {version}"
    ):
        raise Strat01ApprovedInputError(f"{capability_id} definition header differs from receipt")
    if (
        _header_value(document_text, "> Policy：`", f"{capability_id}.Policy")
        != f"{policy_id} / {version}"
    ):
        raise Strat01ApprovedInputError(f"{capability_id} policy header differs from receipt")

    authority_path = _text(
        owner.get("receipt_reference"), f"{capability_id}.owner.receipt_reference"
    )
    authority_hash = _hash(owner.get("receipt_sha256"), f"{capability_id}.owner.receipt_sha256")
    if expected_authority is not None and expected_authority != (authority_path, authority_hash):
        raise Strat01ApprovedInputError(
            "R1-R8 do not reference the same Owner authority attachment"
        )

    valid_from = _timestamp(row.get("valid_from"), f"{capability_id}.valid_from")
    valid_until = _timestamp(row.get("valid_until"), f"{capability_id}.valid_until")
    if valid_from > valid_until:
        raise Strat01ApprovedInputError(f"{capability_id} validity window is inverted")
    universe_hash_value = scope.get("universe_sha256")
    universe_hash = (
        None
        if universe_hash_value is None
        else _hash(universe_hash_value, f"{capability_id}.scope.universe_sha256")
    )
    canonical_hash_value = definition.get("canonical_content_hash_after_dry_run")
    canonical_hash = (
        None
        if canonical_hash_value is None
        else _hash(canonical_hash_value, f"{capability_id}.canonical_content_hash_after_dry_run")
    )
    pending: list[str] = []
    if universe_hash is None:
        pending.append("scope universe member hash is not bound")
    if canonical_hash is None:
        pending.append("canonical dry-run content hash is not present")

    capability_report: dict[str, object] = {
        "capability_id": capability_id,
        "capability_name": name,
        "owner_decision": "APPROVE",
        "approval_window_active": valid_from <= now <= valid_until,
        "definition": {
            "id": definition_id,
            "version": version,
            "sha256": definition_hash,
            "file": proof.as_payload(),
        },
        "policy": {"id": policy_id, "version": policy_version, "sha256_matches_document": True},
        "calendar": {
            "id": _text(calendar.get("id"), f"{capability_id}.calendar.id"),
            "version": version,
        },
        "scope": {
            "id": _text(scope.get("id"), f"{capability_id}.scope.id"),
            "version": version,
            "universe_sha256": universe_hash,
        },
        "sample_window_fields_present": True,
        "qualification": {
            "id": _text(qualification.get("id"), f"{capability_id}.qualification.id"),
            "version": version,
            "sha256_matches_document": True,
            "falsification_conditions_present": True,
        },
        "canonical_content_hash_after_dry_run": canonical_hash,
        "pending_registration_bindings": pending,
    }
    if capability_id == "R2":
        blockers = [
            "no selected group code/revision/source and selection as-of",
            "no concrete PIT member snapshot",
        ]
        capability_report["group_membership_rehearsal"] = {
            "checked": False,
            "outcome": "blocked_missing_trusted_snapshot",
            "scope_id": _text(scope.get("id"), "R2.scope.id"),
            "scope_version": version,
            "universe_sha256": universe_hash,
            "group_code": None,
            "group_revision": None,
            "source": None,
            "selection_as_of": None,
            "member_count": None,
            "canonical_scope_hash": None,
            "canonical_policy_hash": None,
            "blockers": [*pending, *blockers],
        }
        pending.extend(blockers)

    return (
        capability_report,
        proof,
        (authority_path, authority_hash),
    )


def build_strat_01_approved_input_report(
    repository_root: Path,
    revision: str,
    git_blob_reader: GitBlobReader,
    *,
    now: datetime | None = None,
) -> dict[str, object]:
    """Validate the pinned Owner receipt and report current candidate gaps."""

    if _COMMIT_RE.fullmatch(revision) is None:
        raise Strat01ApprovedInputError("current Git revision must be a full lowercase commit SHA")
    current_time = datetime.now(UTC) if now is None else now
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise Strat01ApprovedInputError("preflight clock must be timezone-aware")
    current_time = current_time.astimezone(UTC)

    receipt_proof = _verify_file(
        repository_root,
        revision,
        _RECEIPT_PATH,
        _RECEIPT_SHA256,
        git_blob_reader,
        check_sidecar=True,
    )
    receipt = _decode_json(receipt_proof.content, "Owner receipt")
    if (
        receipt.get("schema") != "strat-01-business-owner-review-return.v1"
        or receipt.get("decision_id") != "APPROVE-STRAT-20260915-01"
        or receipt.get("template_only") is not False
    ):
        raise Strat01ApprovedInputError("Owner receipt identity or approval status is invalid")

    f1_proof = _f1_decision(repository_root, revision, git_blob_reader)
    issued_at = _timestamp(receipt.get("issued_at"), "receipt.issued_at")
    expires_at = _timestamp(receipt.get("expires_at"), "receipt.expires_at")
    if issued_at > expires_at:
        raise Strat01ApprovedInputError("Owner receipt validity window is inverted")
    approval_active = issued_at <= current_time <= expires_at

    candidate = _mapping(receipt.get("candidate"), "receipt.candidate")
    owner_candidate = _text(candidate.get("commit"), "receipt.candidate.commit")
    if _COMMIT_RE.fullmatch(owner_candidate) is None:
        raise Strat01ApprovedInputError("Owner receipt candidate commit is invalid")
    phase_two = _mapping(receipt.get("phase_2_append_only_registration"), "receipt.phase_2")
    rows = _capability_rows(receipt.get("capability_decisions"))

    capabilities: list[dict[str, object]] = []
    authority_identity: tuple[str, str] | None = None
    for row, capability_id in zip(rows, _CAPABILITY_IDS, strict=True):
        payload, _proof, authority_identity = _verify_capability(
            row,
            capability_id,
            repository_root,
            revision,
            git_blob_reader,
            current_time,
            authority_identity,
        )
        capabilities.append(payload)

    if authority_identity is None:
        raise Strat01ApprovedInputError("Owner authority attachment is absent")
    authority_path, authority_hash = authority_identity
    authority_proof = _verify_file(
        repository_root,
        revision,
        authority_path,
        authority_hash,
        git_blob_reader,
        check_sidecar=True,
    )
    authority = _decode_json(authority_proof.content, "Owner authority attachment")
    authority_owner = _mapping(authority.get("owner"), "authority.owner")
    governance = _mapping(authority.get("governance_mode"), "authority.governance_mode")
    if (
        authority.get("schema") != "agomtradepro-personal-project-single-owner-authorization.v2"
        or authority_owner.get("only_human_project_owner_asserted") is not True
        or governance.get("id") != "single_owner_personal_project"
        or governance.get("independent_second_person_signature_required") is not False
    ):
        raise Strat01ApprovedInputError("Owner authority does not match the single-owner receipt")

    attestation = _mapping(receipt.get("attestation"), "receipt.attestation")
    owner_head_matches = owner_candidate == revision
    phase_two_decision = _text(phase_two.get("decision"), "receipt.phase_2.decision")
    global_gaps = [
        "current candidate-bound owner-ledger inventory and scope/current-head overlap were not checked",
        "runtime release and image identity were not checked",
    ]
    if not approval_active or any(
        item["approval_window_active"] is not True for item in capabilities
    ):
        global_gaps.append("Owner approval validity window is not active")
    if not owner_head_matches:
        global_gaps.append("receipt candidate commit differs from the checked Git HEAD")
    if any(item["pending_registration_bindings"] for item in capabilities):
        global_gaps.append(
            "one or more capabilities lack a frozen scope hash or canonical dry-run hash"
        )

    return {
        "schema": "strat-01-approved-input-preflight.v1",
        "checked_at_utc": current_time.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "checked_git_head": revision,
        "owner_approval": {
            "decision_id": receipt.get("decision_id"),
            "receipt": receipt_proof.as_payload(),
            "f1_decision": f1_proof.as_payload(),
            "active": approval_active,
            "issued_at": receipt.get("issued_at"),
            "expires_at": receipt.get("expires_at"),
            "signed_document_sha256_present": attestation.get("signed_document_sha256") is not None,
            "signature_binds_final_receipt_hash": attestation.get(
                "signature_binds_final_json_sha256"
            ),
            "single_owner_mode": True,
            "independent_second_person_signature_required": False,
        },
        "owner_authority": {
            "authorization_id": authority.get("authorization_id"),
            "file": authority_proof.as_payload(),
        },
        "receipt_candidate": {
            "commit": owner_candidate,
            "release_id": candidate.get("release_id"),
            "image_id": candidate.get("image_id"),
            "matches_checked_git_head": owner_head_matches,
            "runtime_candidate_verified": False,
        },
        "historical_phase_two_decision": phase_two_decision,
        "historical_source_preflight": {
            "path": _mapping(receipt.get("source_preflight"), "receipt.source_preflight").get(
                "path"
            ),
            "sha256": _mapping(receipt.get("source_preflight"), "receipt.source_preflight").get(
                "sha256"
            ),
            "used_as_current_ledger_evidence": False,
        },
        "capabilities": capabilities,
        "current_owner_ledger": {"checked": False, "outcome": "not_checked"},
        "append_only_registration": {"performed": False, "written": False},
        "pending_global_gates": global_gaps,
        "outcome": "approved_inputs_verified_registration_bindings_pending",
        "registration_ready": False,
        "production_claim": False,
        "production_ready": False,
        "runtime_enablement": "not_authorized",
        "business_records_written": 0,
        "external_calls": 0,
    }


def _repo_root(start: Path) -> Path:
    """Find the current local Git worktree root."""

    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=start,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise Strat01ApprovedInputError("current directory is not inside a Git worktree")
    return Path(result.stdout.strip()).resolve()


def _head(repository_root: Path) -> str:
    """Resolve a full local Git HEAD without changing repository state."""

    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repository_root,
        capture_output=True,
        check=False,
        text=True,
        encoding="ascii",
    )
    head = result.stdout.strip()
    if result.returncode != 0 or _COMMIT_RE.fullmatch(head) is None:
        raise Strat01ApprovedInputError("current Git HEAD is unavailable")
    return head


def _parser() -> argparse.ArgumentParser:
    """Build the read-only CLI parser."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, help="Git worktree root; discovered by default")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the offline input check and print a JSON report to stdout."""

    args = _parser().parse_args(argv)
    try:
        root = args.repo_root.resolve() if args.repo_root is not None else _repo_root(Path.cwd())
        revision = _head(root)
        report = build_strat_01_approved_input_report(root, revision, _git_blob)
    except Strat01ApprovedInputError as error:
        print(
            json.dumps(
                {"error": str(error), "outcome": "invalid_approved_input"}, ensure_ascii=True
            )
        )
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
