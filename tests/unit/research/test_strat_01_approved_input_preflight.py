"""Tests for the read-only STRAT-01 approved-input preflight."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import cast

import pytest

from scripts.preflight_strat_01_approved_inputs import (
    GitBlobReader,
    Strat01ApprovedInputError,
    _capability_rows,
    build_strat_01_approved_input_report,
)

RECEIPT_PATH = (
    "docs/reviews/release-aa7127ff/reports/evidence-strategy/"
    "strat-01-business-owner-review-return-APPROVE-STRAT-20260915-01.json"
)
F1_PATH = "docs/reviews/owner-scope-freeze-2026-10-18/decision-f-strategy-registration.md"
REVISION = "0" * 40


def _source_root() -> Path:
    """Find tracked source documents without requiring a Git checkout."""

    for parent in Path(__file__).resolve().parents:
        if (parent / RECEIPT_PATH).is_file():
            return parent
    raise RuntimeError("tracked STRAT-01 approval inputs are unavailable")


SOURCE_ROOT = _source_root()


def _source_blob(_root: Path, _revision: str, path: str) -> bytes:
    """Simulate a Git LF blob from the tracked source sample."""

    source = SOURCE_ROOT.joinpath(*PurePosixPath(path).parts).read_bytes()
    return source.replace(b"\r\n", b"\n")


def _fixture_paths() -> tuple[str, ...]:
    """Collect files referenced by the pinned Owner receipt."""

    receipt = json.loads(_source_blob(SOURCE_ROOT, REVISION, RECEIPT_PATH))
    paths = [RECEIPT_PATH, F1_PATH]
    for row in receipt["capability_decisions"]:
        document_path = row["definition"]["document_reference"]
        authority_path = row["business_owner"]["receipt_reference"]
        paths.extend((document_path, f"{document_path}.sha256"))
        paths.extend((authority_path, f"{authority_path}.sha256"))
    paths.append(f"{RECEIPT_PATH}.sha256")
    return tuple(dict.fromkeys(paths))


def _copy_packet(root: Path, *, crlf: bool) -> None:
    """Copy the tracked packet into an isolated, Git-free test tree."""

    for relative_path in _fixture_paths():
        payload = _source_blob(SOURCE_ROOT, REVISION, relative_path)
        if crlf:
            payload = payload.replace(b"\n", b"\r\n")
        target = root.joinpath(*PurePosixPath(relative_path).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)


def _report(
    root: Path,
    *,
    now: datetime | None = None,
    reader: GitBlobReader | None = None,
) -> dict[str, object]:
    """Build a report from a temporary tree and simulated local Git blobs."""

    return build_strat_01_approved_input_report(
        root,
        REVISION,
        reader or _source_blob,
        now=now or datetime(2026, 12, 13, tzinfo=UTC),
    )


def test_approved_packet_and_windows_line_endings_are_verified(tmp_path: Path) -> None:
    _copy_packet(tmp_path, crlf=True)

    report = _report(tmp_path)

    capabilities = report["capabilities"]
    assert isinstance(capabilities, list)
    assert len(capabilities) == 8
    assert [row["capability_id"] for row in capabilities] == [f"R{i}" for i in range(1, 9)]
    assert all(row["owner_decision"] == "APPROVE" for row in capabilities)
    for row in capabilities:
        definition = row["definition"]
        assert isinstance(definition, dict)
        proof = definition["file"]
        assert isinstance(proof, dict)
        assert proof["sidecar_matches"] is True
        assert proof["worktree_matches_git_lf"] is True
        assert proof["worktree_raw_sha256"] != proof["worktree_lf_sha256"]
        assert row["scope"]["universe_sha256"] is None
        assert row["canonical_content_hash_after_dry_run"] is None
    r2 = capabilities[1]
    group_binding = r2["group_membership_rehearsal"]
    assert isinstance(group_binding, dict)
    assert group_binding["checked"] is False
    assert group_binding["outcome"] == "blocked_missing_trusted_snapshot"
    assert group_binding["scope_id"] == "strat.r2.cn-a-share-investor-structure"
    assert group_binding["universe_sha256"] is None
    assert group_binding["group_code"] is None
    assert group_binding["group_revision"] is None
    assert group_binding["source"] is None
    assert group_binding["selection_as_of"] is None
    assert group_binding["member_count"] is None
    assert group_binding["canonical_scope_hash"] is None
    assert group_binding["canonical_policy_hash"] is None
    assert any("no concrete PIT member snapshot" in item for item in group_binding["blockers"])
    assert "no concrete PIT member snapshot" in r2["pending_registration_bindings"]

    approval = report["owner_approval"]
    candidate = report["receipt_candidate"]
    assert isinstance(approval, dict)
    assert isinstance(candidate, dict)
    assert approval["active"] is True
    receipt_proof = approval["receipt"]
    assert isinstance(receipt_proof, dict)
    assert receipt_proof["sidecar_matches"] is True
    assert approval["single_owner_mode"] is True
    assert approval["independent_second_person_signature_required"] is False
    assert approval["signed_document_sha256_present"] is False
    assert approval["signature_binds_final_receipt_hash"] is False
    authority = report["owner_authority"]
    assert isinstance(authority, dict)
    authority_proof = authority["file"]
    assert isinstance(authority_proof, dict)
    assert authority_proof["sidecar_matches"] is True
    assert candidate["matches_checked_git_head"] is False
    assert candidate["runtime_candidate_verified"] is False
    assert report["historical_phase_two_decision"] == "DEFER"
    assert report["current_owner_ledger"] == {"checked": False, "outcome": "not_checked"}
    pending = report["pending_global_gates"]
    assert isinstance(pending, list)
    assert not any("phase-2" in gate for gate in pending)
    assert report["registration_ready"] is False
    assert report["business_records_written"] == 0


def test_document_and_replaced_sidecar_cannot_override_receipt_hash(tmp_path: Path) -> None:
    _copy_packet(tmp_path, crlf=False)
    receipt = json.loads(_source_blob(SOURCE_ROOT, REVISION, RECEIPT_PATH))
    document_path = receipt["capability_decisions"][0]["definition"]["document_reference"]
    document = tmp_path.joinpath(*PurePosixPath(document_path).parts)
    modified = document.read_bytes().replace(b"R1 / Forecast Baseline", b"R1 / Replaced Definition")
    document.write_bytes(modified)
    changed_hash = hashlib.sha256(modified).hexdigest()
    document.with_name(f"{document.name}.sha256").write_text(
        f"{changed_hash}  {document.name}\n", encoding="ascii"
    )

    with pytest.raises(Strat01ApprovedInputError, match="worktree differs from Git content"):
        _report(tmp_path)


def test_modified_authority_and_sidecar_are_rejected_by_receipt_anchor(tmp_path: Path) -> None:
    _copy_packet(tmp_path, crlf=False)
    receipt = json.loads(_source_blob(SOURCE_ROOT, REVISION, RECEIPT_PATH))
    authority_path = receipt["capability_decisions"][0]["business_owner"]["receipt_reference"]
    authority = json.loads(_source_blob(SOURCE_ROOT, REVISION, authority_path))
    authority["authorization_id"] = "REPLACED-AUTHORITY"
    authority_bytes = json.dumps(authority, ensure_ascii=False, sort_keys=True).encode("utf-8")
    authority_hash = hashlib.sha256(authority_bytes).hexdigest()
    sidecar_path = f"{authority_path}.sha256"
    sidecar_bytes = f"{authority_hash} *{PurePosixPath(authority_path).name}\n".encode("ascii")

    for relative_path, payload in (
        (authority_path, authority_bytes),
        (sidecar_path, sidecar_bytes),
    ):
        target = tmp_path.joinpath(*PurePosixPath(relative_path).parts)
        target.write_bytes(payload)

    def replaced_git_blob(_root: Path, _revision: str, path: str) -> bytes:
        """Simulate a coordinated change to both Git attachment and sidecar."""

        if path == authority_path:
            return authority_bytes
        if path == sidecar_path:
            return sidecar_bytes
        return _source_blob(SOURCE_ROOT, REVISION, path)

    with pytest.raises(
        Strat01ApprovedInputError, match="trusted receipt hash does not match Git content"
    ):
        _report(tmp_path, reader=replaced_git_blob)


def test_receipt_and_sidecar_replacement_cannot_change_trusted_identity(tmp_path: Path) -> None:
    _copy_packet(tmp_path, crlf=False)
    receipt_file = tmp_path.joinpath(*PurePosixPath(RECEIPT_PATH).parts)
    receipt = json.loads(receipt_file.read_bytes())
    receipt["capability_decisions"][1]["capability_id"] = "R1"
    modified = json.dumps(receipt, ensure_ascii=False, sort_keys=True).encode("utf-8")
    receipt_sidecar = receipt_file.with_name(f"{receipt_file.name}.sha256")
    receipt_file.write_bytes(modified)
    receipt_sidecar.write_text(
        f"{hashlib.sha256(modified).hexdigest()}  {receipt_file.name}\n", encoding="ascii"
    )

    def replaced_git_blob(_root: Path, _revision: str, path: str) -> bytes:
        """Simulate the same receipt replacement in Git and the worktree."""

        if path == RECEIPT_PATH:
            return modified
        if path == f"{RECEIPT_PATH}.sha256":
            return receipt_sidecar.read_bytes()
        return _source_blob(SOURCE_ROOT, REVISION, path)

    with pytest.raises(
        Strat01ApprovedInputError, match="trusted receipt hash does not match Git content"
    ):
        _report(tmp_path, reader=replaced_git_blob)


def test_duplicate_capability_identity_is_rejected() -> None:
    receipt = json.loads(_source_blob(SOURCE_ROOT, REVISION, RECEIPT_PATH))
    rows = receipt["capability_decisions"]
    rows[1]["capability_id"] = "R1"

    with pytest.raises(Strat01ApprovedInputError, match="unique and ordered R1-R8"):
        _capability_rows(cast(object, rows))


def test_expired_receipt_is_reported_inactive_without_rewriting_it(tmp_path: Path) -> None:
    _copy_packet(tmp_path, crlf=False)

    report = _report(tmp_path, now=datetime(2028, 1, 1, tzinfo=UTC))

    approval = report["owner_approval"]
    assert isinstance(approval, dict)
    assert approval["active"] is False
    assert report["registration_ready"] is False
    assert report["business_records_written"] == 0
