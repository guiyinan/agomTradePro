"""Pure contract tests for the EVID-01 offline inventory recorder."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from apps.research.application.evid_01_authority_inventory import (
    EVID_01_INVENTORY_MIGRATIONS,
    EVID_01_INVENTORY_MIGRATIONS_V2,
    EVID_01_INVENTORY_MIGRATIONS_V2_PRE_0055,
    EVID_01_INVENTORY_TABLES,
    EVID_01_INVENTORY_TABLES_V2,
    EVID_01_INVENTORY_TABLES_V2_PRE_0055,
    Evid01AuthorityInventoryError,
    Evid01AuthorityInventoryOutcome,
    build_evid_01_authority_inventory_report,
    evid_01_authority_inventory_artifact_sha256,
    parse_evid_01_authority_inventory_snapshot,
    serialize_evid_01_authority_inventory_report,
)
from scripts.record_evid_01_authority_inventory import _append as _append_evid_01

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "record_evid_01_authority_inventory.py"


def _payload(*, row_counts: dict[str, int] | None = None) -> bytes:
    """Build one canonical-shaped external snapshot fixture."""

    counts = row_counts or dict.fromkeys(EVID_01_INVENTORY_TABLES, 0)
    value: dict[str, Any] = {
        "version": "evid-01-authority-inventory-snapshot.v1",
        "environment": "production",
        "captured_at": "2026-08-19T12:10:43.123456Z",
        "candidate": {
            "stable_version": "20260819195103",
            "source_commit": "0ad5df129fbc5d0d6c3030287a0a88c83b6ae871",
            "release": "agomtradepro-web:20260819195103",
        },
        "read_only": True,
        "database": {
            "backend": "postgresql",
            "schema": "public",
            "migrations": [
                {
                    "app": "account",
                    "name": name,
                    "applied_at": f"2026-08-15T05:32:{index:02d}.123456Z",
                }
                for index, name in enumerate(EVID_01_INVENTORY_MIGRATIONS, start=7)
            ],
        },
        "row_counts": counts,
    }
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")


def _payload_v2(*, row_counts: dict[str, int] | None = None) -> bytes:
    """Build the post-0055 authority inventory contract fixture."""

    counts = row_counts or dict.fromkeys(EVID_01_INVENTORY_TABLES_V2, 0)
    value: dict[str, Any] = {
        "version": "evid-01-authority-inventory-snapshot.v2",
        "environment": "production",
        "captured_at": "2026-08-24T12:10:43.123456Z",
        "candidate": {
            "stable_version": "20260824121000",
            "source_commit": "a28aa5fdeeaa11bb22cc33dd44ee55ff66778899",
            "release": "agomtradepro-web:20260824121000",
        },
        "read_only": True,
        "database": {
            "backend": "postgresql",
            "schema": "public",
            "migrations": [
                {
                    "app": "account",
                    "name": name,
                    "applied_at": f"2026-08-24T05:32:{index:02d}.123456Z",
                }
                for index, name in enumerate(EVID_01_INVENTORY_MIGRATIONS_V2, start=7)
            ],
        },
        "row_counts": counts,
    }
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")


def _payload_v2_pre_0055(*, row_counts: dict[str, int] | None = None) -> bytes:
    """Build the explicit pre-0055 production schema snapshot contract."""

    counts = row_counts or dict.fromkeys(EVID_01_INVENTORY_TABLES_V2_PRE_0055, 0)
    value: dict[str, Any] = {
        "version": "evid-01-authority-inventory-snapshot.v2-pre-0055",
        "environment": "production",
        "captured_at": "2026-08-24T04:51:20.000000Z",
        "candidate": {
            "stable_version": "20260822134658",
            "source_commit": "4cef9040cccc2127c3f8128c8d858bc7958df2a4",
            "release": "agomtradepro-web:20260822134658",
        },
        "read_only": True,
        "database": {
            "backend": "postgresql",
            "schema": "public",
            "migrations": [
                {
                    "app": "account",
                    "name": name,
                    "applied_at": f"2026-08-15T05:32:{index:02d}.123456Z",
                }
                for index, name in enumerate(EVID_01_INVENTORY_MIGRATIONS_V2_PRE_0055, start=7)
            ],
        },
        "row_counts": counts,
    }
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")


def test_zero_seed_report_is_fixed_non_production_and_stable() -> None:
    """All-zero counts derive the blocked status and cannot claim readiness."""

    snapshot = parse_evid_01_authority_inventory_snapshot(_payload())
    report = build_evid_01_authority_inventory_report(snapshot)
    assert report.outcome is Evid01AuthorityInventoryOutcome.BLOCKED_ZERO_SEED_AUTHORITY
    encoded = serialize_evid_01_authority_inventory_report(report)
    assert encoded == serialize_evid_01_authority_inventory_report(report)
    assert b'"authority_ready":false' in encoded
    assert b'"production_claim":false' in encoded
    assert b'"production_ready":false' in encoded
    assert b'"runtime_enablement":"not_authorized"' in encoded
    assert len(evid_01_authority_inventory_artifact_sha256(encoded)) == 64


def test_nonzero_counts_never_become_authority_ready() -> None:
    """Observed rows remain unverified rather than being promoted by counts."""

    counts = dict.fromkeys(EVID_01_INVENTORY_TABLES, 0)
    counts["account_user_authority_source_v3_ledger"] = 1
    report = build_evid_01_authority_inventory_report(
        parse_evid_01_authority_inventory_snapshot(_payload(row_counts=counts))
    )
    assert report.outcome is Evid01AuthorityInventoryOutcome.BLOCKED_UNVERIFIED_AUTHORITY
    assert report.authority_ready is False
    assert report.production_ready is False


def _snapshot_v3() -> dict[str, Any]:
    """Extend the historical fixture with the V5 assignment and V3 authority chain."""

    raw: dict[str, Any] = json.loads(_payload_v2())
    raw["version"] = "evid-01-authority-inventory-snapshot.v3"
    raw["captured_at"] = "2026-12-14T12:10:43.123456Z"
    for number in range(56, 65):
        (migration,) = (ROOT / "apps/account/migrations").glob(f"{number:04d}_*.py")
        raw["database"]["migrations"].append(
            {"app": "account", "name": migration.stem, "applied_at": "2026-12-01T01:00:00.000000Z"}
        )
    for table in (
        "account_single_owner_authority_policy_v1",
        "account_owner_assignment_provenance_receipt_v4_ledger",
        "account_owner_assignment_subject_v4_ledger",
        "account_owner_assignment_evidence_v4_ledger",
        "account_owner_tenant_authority_v2_ledger",
        "account_owner_tenant_authority_v2_revocation_ledger",
        "canonical_account_ownership_reobservation_v1_ledger",
        "account_owner_assignment_provenance_receipt_v5_ledger",
        "account_owner_assignment_subject_v5_ledger",
        "account_owner_assignment_evidence_v5_ledger",
        "account_owner_tenant_authority_v3_ledger",
        "account_owner_tenant_authority_v3_revocation_ledger",
    ):
        raw["row_counts"][table] = 0
    return raw


def test_v3_current_ledger_counts_do_not_grant_authority() -> None:
    """Preserve current tables without treating historical or partial counts as grants."""

    raw = _snapshot_v3()
    for name in (
        "account_owner_tenant_authority_v3_ledger",
        "account_owner_assignment_evidence_v5_ledger",
    ):
        raw["row_counts"][name] = 13
    payload = json.dumps(raw, sort_keys=True).encode()
    parsed = parse_evid_01_authority_inventory_snapshot(payload)
    report = build_evid_01_authority_inventory_report(parsed)
    result = json.loads(serialize_evid_01_authority_inventory_report(report))
    assert result["version"] == "evid-01-authority-inventory-report.v3"
    assert result["row_counts"] == raw["row_counts"]
    assert result["database"] == raw["database"]
    assert result["source_payload_sha256"] == hashlib.sha256(payload).hexdigest()
    assert result["outcome"] == "blocked_unverified_authority"
    assert (
        result["production_ready"]
        is result["authority_ready"]
        is result["production_claim"]
        is False
    )
    assert result["runtime_enablement"] == "not_authorized"


def test_v3_requires_every_ledger_and_migration_and_rejects_downgrades() -> None:
    """No partial graph or cross-version substitution can be recorded."""

    raw = _snapshot_v3()
    assert (
        build_evid_01_authority_inventory_report(
            parse_evid_01_authority_inventory_snapshot(json.dumps(raw).encode())
        ).outcome
        is Evid01AuthorityInventoryOutcome.BLOCKED_ZERO_SEED_AUTHORITY
    )
    for table in raw["row_counts"]:
        partial = deepcopy(raw)
        del partial["row_counts"][table]
        with pytest.raises(Evid01AuthorityInventoryError, match="row_counts"):
            parse_evid_01_authority_inventory_snapshot(json.dumps(partial).encode())
    for index in range(len(raw["database"]["migrations"])):
        partial = deepcopy(raw)
        del partial["database"]["migrations"][index]
        with pytest.raises(Evid01AuthorityInventoryError, match="migration"):
            parse_evid_01_authority_inventory_snapshot(json.dumps(partial).encode())
    raw["version"] = "evid-01-authority-inventory-snapshot.v2"
    with pytest.raises(Evid01AuthorityInventoryError, match="migration"):
        parse_evid_01_authority_inventory_snapshot(json.dumps(raw).encode())


def test_v2_inventory_includes_0054_0055_and_owner_tenant_ledger() -> None:
    """The v2 parser recognizes the new ledger without opening authority."""

    counts = dict.fromkeys(EVID_01_INVENTORY_TABLES_V2, 0)
    counts["account_owner_tenant_authority_v1"] = 1
    snapshot = parse_evid_01_authority_inventory_snapshot(_payload_v2(row_counts=counts))
    assert snapshot.format_version == "evid-01-authority-inventory-snapshot.v2"
    assert (
        tuple(item.name for item in snapshot.database.migrations) == EVID_01_INVENTORY_MIGRATIONS_V2
    )
    assert tuple(table for table, _ in snapshot.row_counts) == EVID_01_INVENTORY_TABLES_V2
    report = build_evid_01_authority_inventory_report(snapshot)
    assert report.outcome is Evid01AuthorityInventoryOutcome.BLOCKED_UNVERIFIED_AUTHORITY
    assert (
        b'"version":"evid-01-authority-inventory-report.v2"'
        in serialize_evid_01_authority_inventory_report(report)
    )


def test_pre_0055_inventory_is_explicitly_blocked_without_claiming_zero_seed() -> None:
    """A live candidate missing 0055 is distinct from a post-0055 zero seed."""

    snapshot = parse_evid_01_authority_inventory_snapshot(_payload_v2_pre_0055())
    assert snapshot.format_version == "evid-01-authority-inventory-snapshot.v2-pre-0055"
    assert tuple(item.name for item in snapshot.database.migrations) == (
        *EVID_01_INVENTORY_MIGRATIONS_V2_PRE_0055,
    )
    report = build_evid_01_authority_inventory_report(snapshot)
    assert report.outcome is Evid01AuthorityInventoryOutcome.BLOCKED_MISSING_OWNER_TENANT_MIGRATION
    assert report.authority_ready is False
    assert report.production_ready is False
    assert (
        b'"version":"evid-01-authority-inventory-report.v2-pre-0055"'
        in serialize_evid_01_authority_inventory_report(report)
    )


def test_v2_cli_dispatch_remains_dry_run_by_default(tmp_path: Path) -> None:
    """The recorder dispatches v2 without writing or claiming production."""

    input_path = tmp_path / "snapshot-v2.json"
    input_path.write_bytes(_payload_v2())
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--input", str(input_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(result.stdout)
    assert payload["outcome"] == "blocked_zero_seed_authority"
    assert payload["production_claim"] is False
    assert payload["written"] is False


def test_pre_0055_cli_dispatch_remains_fail_closed(tmp_path: Path) -> None:
    """The recorder preserves the missing-migration block in dry-run mode."""

    input_path = tmp_path / "snapshot-v2-pre-0055.json"
    input_path.write_bytes(_payload_v2_pre_0055())
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--input", str(input_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(result.stdout)
    assert payload["outcome"] == "blocked_missing_owner_tenant_migration"
    assert payload["production_claim"] is False
    assert payload["production_ready"] is False
    assert payload["written"] is False


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        (("row_counts", "missing"), None),
        (("row_counts", "extra"), 0),
        (("row_counts", EVID_01_INVENTORY_TABLES[0]), True),
        (("database", "backend"), "sqlite"),
        (("database", "migrations", 0, "name"), "0001_fake"),
        (("read_only",), False),
        (("candidate", "source_commit"), "deadbeef"),
        (("captured_at",), "2026-08-19T12:10:43+00:00"),
    ],
)
def test_snapshot_tamper_fails_closed(path: tuple[str | int, ...], replacement: object) -> None:
    """Schema, type, backend, identity, and UTC substitutions are rejected."""

    value = json.loads(_payload().decode("utf-8"))
    cursor: Any = value
    for key in path[:-1]:
        cursor = cursor[key]
    leaf = path[-1]
    if leaf == "missing":
        del cursor[EVID_01_INVENTORY_TABLES[0]]
    elif leaf == "extra":
        cursor["unexpected_table"] = replacement
    else:
        cursor[leaf] = replacement
    with pytest.raises(Evid01AuthorityInventoryError):
        parse_evid_01_authority_inventory_snapshot(
            json.dumps(value, ensure_ascii=False).encode("utf-8")
        )


def test_forbidden_secret_key_and_unknown_top_level_key_are_rejected() -> None:
    """The offline report boundary cannot carry secret or out-of-contract data."""

    secret = json.loads(_payload().decode("utf-8"))
    secret["database"]["session_token"] = "must-not-enter"
    with pytest.raises(Evid01AuthorityInventoryError):
        parse_evid_01_authority_inventory_snapshot(json.dumps(secret).encode())

    unknown = json.loads(_payload().decode("utf-8"))
    unknown["claimed_ready"] = True
    with pytest.raises(Evid01AuthorityInventoryError):
        parse_evid_01_authority_inventory_snapshot(json.dumps(unknown).encode())


@pytest.mark.parametrize(
    ("key", "encoded_value"),
    [
        ("version", '"evid-01-authority-inventory-snapshot.v1"'),
        ("source_commit", '"0ad5df129fbc5d0d6c3030287a0a88c83b6ae871"'),
        (EVID_01_INVENTORY_TABLES[0], "0"),
    ],
)
def test_duplicate_json_keys_are_rejected_at_every_depth(key: str, encoded_value: str) -> None:
    """Duplicate identity and authority-count keys cannot be last-value-wins."""

    payload = _payload().decode("utf-8")
    marker = f'"{key}": {encoded_value},'
    assert marker in payload
    duplicate = payload.replace(marker, f'{marker}\n  "{key}": {encoded_value},', 1)
    with pytest.raises(Evid01AuthorityInventoryError, match="duplicate JSON keys"):
        parse_evid_01_authority_inventory_snapshot(duplicate.encode("utf-8"))


def test_duplicate_or_missing_table_set_is_rejected() -> None:
    """The fixed twelve-table inventory cannot be shortened or expanded."""

    value = json.loads(_payload().decode("utf-8"))
    value["row_counts"] = {EVID_01_INVENTORY_TABLES[0]: 0}
    with pytest.raises(Evid01AuthorityInventoryError):
        parse_evid_01_authority_inventory_snapshot(json.dumps(value).encode())


def test_cli_dry_run_and_content_addressed_write_are_idempotent(tmp_path: Path) -> None:
    """The CLI defaults to dry-run and repeated writes preserve exact bytes."""

    input_path = tmp_path / "snapshot.json"
    input_path.write_bytes(_payload())
    dry = subprocess.run(
        [sys.executable, str(SCRIPT), "--input", str(input_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    dry_result = json.loads(dry.stdout)
    assert dry_result["written"] is False
    assert dry_result["production_claim"] is False
    first = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--input",
            str(input_path),
            "--write",
            "--output-root",
            str(tmp_path / "reports"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    second = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--input",
            str(input_path),
            "--write",
            "--output-root",
            str(tmp_path / "reports"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    first_result = json.loads(first.stdout)
    second_result = json.loads(second.stdout)
    assert first_result["written"] is True
    assert second_result["written"] is False
    assert first_result["artifact_sha256"] == second_result["artifact_sha256"]
    assert Path(first_result["path"]).read_bytes()


def test_append_requires_a_complete_matching_artifact_sidecar_pair(tmp_path: Path) -> None:
    """Orphan artifacts, orphan sidecars, and mismatched bytes fail closed."""

    payload = b"synthetic-evid-01-report"
    digest = hashlib.sha256(payload).hexdigest()
    artifact_path, created = _append_evid_01(tmp_path, digest, payload)
    sidecar_path = artifact_path.with_suffix(".sha256")
    assert created is True

    sidecar_path.unlink()
    with pytest.raises(Evid01AuthorityInventoryError, match="incomplete"):
        _append_evid_01(tmp_path, digest, payload)
    assert not sidecar_path.exists()

    sidecar_path.write_bytes(f"{digest}\n".encode("ascii"))
    artifact_path.unlink()
    with pytest.raises(Evid01AuthorityInventoryError, match="incomplete"):
        _append_evid_01(tmp_path, digest, payload)
    assert not artifact_path.exists()

    artifact_path.write_bytes(payload)
    sidecar_path.write_bytes(b"0" * 64 + b"\n")
    with pytest.raises(Evid01AuthorityInventoryError, match="digest sidecar collision"):
        _append_evid_01(tmp_path, digest, payload)
    with pytest.raises(Evid01AuthorityInventoryError, match="content address"):
        _append_evid_01(tmp_path, digest, b"different synthetic bytes")


def test_application_contract_has_no_orm_or_network_boundary() -> None:
    """The Application contract remains a pure external-payload validator."""

    source = (
        (ROOT / "apps" / "research" / "application" / "evid_01_authority_inventory.py")
        .read_text(encoding="utf-8")
        .lower()
    )
    assert "import django" not in source
    assert "from django" not in source
    assert ".objects" not in source
    assert "psycopg" not in source
    assert "paramiko" not in source
    assert "requests" not in source


def test_fixture_builder_does_not_mutate_input_counts() -> None:
    """Report construction remains immutable with respect to the source mapping."""

    counts = dict.fromkeys(EVID_01_INVENTORY_TABLES, 0)
    original = deepcopy(counts)
    parse_evid_01_authority_inventory_snapshot(_payload(row_counts=counts))
    assert counts == original
