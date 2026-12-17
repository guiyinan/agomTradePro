"""Fail closed on a mismatched R7 release, invalid human mode or leaked credentials."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from scripts import r7_management_task as task


def test_subject_is_bound_to_the_single_approved_proposal() -> None:
    proposal = "358ac126-b4b4-46e3-adac-a35a5496af18"
    digest = "f" * 64
    review = task.human_args("review", proposal, "owner", digest, "")
    assert review == ["--username=owner", "--review", proposal]
    for mode in ("approve", "register"):
        with pytest.raises(ValueError):
            task.human_args(mode, proposal, "owner", digest, "b" * 64)
        assert task.human_args(mode, proposal, "owner", digest, digest)[-2:] == [
            "--confirm",
            digest,
        ]
    for mode in ("prepare", "propose", "shell", "selection"):
        with pytest.raises(ValueError):
            task.human_args(mode, proposal, "owner", digest, "")
    with pytest.raises(ValueError):
        task.human_args("review", "--prepare-review", "owner", digest, "")


def test_database_is_the_runtime_role_on_the_dedicated_socket_only() -> None:
    endpoint = "postgresql://agomtradepro_runtime@postgres:5432/example"
    assert task.socket_url(endpoint) == "postgresql://agomtradepro_runtime@/example"
    for bad in ("?host=elsewhere", "?options=unsafe", "#conflict"):
        with pytest.raises(ValueError):
            task.socket_url(endpoint + bad)
    for bad in ("localhost", "other-service", "postgres:5433"):
        with pytest.raises(ValueError):
            task.socket_url(endpoint.replace("postgres:5432", bad))
    with pytest.raises(ValueError):
        task.socket_url(endpoint.replace("agomtradepro_runtime", "postgres"))


def test_missing_or_changed_evidence_blocks_the_task(tmp_path: Path) -> None:
    record = tmp_path / "selection.json"
    expected = hashlib.sha256(b"selection").hexdigest()
    with pytest.raises((ValueError, OSError)):
        task.verify_file(record, expected, owner=record.parent.stat().st_uid)
    record.write_bytes(b"modified")
    with pytest.raises(ValueError):
        task.verify_file(record, expected, owner=record.stat().st_uid)


def test_container_has_no_tcp_network_or_host_service_mounts(tmp_path: Path) -> None:
    args = task.container_args(tmp_path, tmp_path / "db", tmp_path / "cache")
    for flag in (
        "--read-only",
        "--network=none",
        "--cap-drop=ALL",
        "--pull=never",
        "--log-driver=none",
    ):
        assert flag in args
    assert "--privileged" not in args
    mounts = [arg for arg in args if arg.startswith("type=bind")]
    assert len(mounts) == 3 and all(m.endswith(",readonly") for m in mounts)
    assert all("docker.sock" not in arg for arg in args)


def test_delegation_requires_a_distinct_mode_and_bound_manifest(tmp_path: Path) -> None:
    proposal = "358ac126-b4b4-46e3-adac-a35a5496af18"
    with pytest.raises(ValueError):
        task.human_args("delegated-register", proposal, "owner", "a" * 64, "a" * 64)
    with pytest.raises(ValueError):
        task.delegation_mount(tmp_path, {})
    with pytest.raises(ValueError):
        task.delegation_mount(tmp_path, {"delegation": "wrong"})
