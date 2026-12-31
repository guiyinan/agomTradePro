"""Run the real metadata review from a detached candidate, never a development import."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from importlib.resources import files
from pathlib import Path
from zoneinfo import TZPATH

from scripts.rehearsal_checkpoint import tree_digest
from scripts.review_personal_daily_coverage import review_coverage
from tests.unit.test_review_personal_daily_coverage import _inputs

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts/observe_personal_daily_coverage.py"
SESSION = "2026-12-17"
IMAGE = "sha256:" + "1" * 64
# The trusted parent checks the independently pinned source before executing those exact bytes.
BOOT = """import hashlib, pathlib, sys
code = pathlib.Path('observer.py').read_bytes()
if hashlib.sha256(code).hexdigest() != sys.argv.pop(1):
    raise SystemExit('checker mismatch')
exec(compile(code, 'observer.py', 'exec'))
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(root), *args], text=True
    ).strip()


def _write(path: Path, data: object) -> str:
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _inputs_for_checkout(case: Path, commit: str, tree: str) -> tuple[list[str], bytes]:
    """Offline fixture only, carrying no real account, deployment or enrollment."""
    evidence = case / "evidence"
    evidence.mkdir()
    zone = evidence / "zoneinfo/Asia/Shanghai"
    zone.parent.mkdir(parents=True)
    system = next(
        (Path(p) / "Asia/Shanghai" for p in TZPATH if (Path(p) / "Asia/Shanghai").is_file()), None
    )
    zone.write_bytes(
        system.read_bytes()
        if system
        else files("tzdata").joinpath("zoneinfo/Asia/Shanghai").read_bytes()
    )
    script = b"raise RuntimeError('never execute the trading-day driver')\n"
    (evidence / "close.py").write_bytes(script)
    code = hashlib.sha256(script).hexdigest()
    config = _write(evidence / "provider-settings.json", {"fixture": "offline"})
    baseline = "d" * 64
    site = "e" * 64
    until = "2026-12-18T00:00:00Z"
    receipts = {
        role: {
            "phase": "verified",
            "rc": 0,
            "stderr_size": 0,
            "application": {"pass": True, "role_valid": True, "audit": {"valid_until": until}},
        }
        for role in ("ordinary", "capture")
    }
    receipts["ordinary"]["application"]["policy"] = {
        "sha": config,
        "snapshot": (evidence / "provider-settings.json").read_text("utf-8"),
    }
    runtime = _write(
        evidence / "runtime.json",
        {
            "candidate": commit,
            "image": IMAGE,
            "site_before": site,
            "site_after": site,
            "phase": "done",
            "pass_all": True,
            "clean": True,
            "db_retained": True,
            "receipts": receipts,
        },
    )
    packet = _write(
        evidence / "candidate.json",
        {
            "candidate": commit,
            "source": tree,
            "immutable": IMAGE,
            "driver": "close.py",
            "script": code,
            "programs": {"baseline": baseline, "entry": "7" * 64, "site": site, "v5": until},
            "reviews_only": True,
            "day_included": False,
            "requires_separate_instance_decision": True,
        },
    )
    release = _write(
        evidence / "release-authorization.json",
        {
            "revocable": True,
            "acceptance": {
                "release_scope": packet,
                "program": code,
                "application": baseline,
                "reopen": "7" * 64,
            },
        },
    )
    worker = {"release": release, "lease": "a" * 64, "scope": "b" * 64, "worker": "test-worker"}
    challenge = "8" * 64
    review = _write(
        evidence / "instance-review.json",
        {
            "candidate": commit,
            "tree": tree,
            "image": IMAGE,
            "release": release,
            "pid": 42,
            "worker": worker["worker"],
            "challenge": challenge,
            "grant": False,
            "stored_scope": worker["lease"],
            "application": worker["scope"],
            "authority": "9" * 64,
            "claims": 0,
            "requests": 0,
        },
    )
    permit = _write(
        evidence / "daily-lease-decision.json",
        dict(
            worker,
            preserve_revocation=True,
            review=review,
            seal="9" * 64,
            evidence={"A": "4" * 64, "B": "5" * 64, "C": "6" * 64},
        ),
    )
    serving = _write(
        evidence / "serving-lease.json",
        {
            "worker": worker["worker"],
            "day": SESSION,
            "challenge": challenge,
            "application": release,
            "lease": worker["lease"],
            "scope": "9" * 64,
            "requests": 0,
            "slots": 0,
            "refuses_retries": True,
            "listener": {"pid": 42, "port": 18444, "uid": 48132},
            "claim": {
                "scope": worker["scope"],
                "lease": worker["lease"],
                "release": release,
                "review": permit,
            },
        },
    )
    _write(
        evidence / "binding-20261217.json",
        dict(
            worker,
            approval_sha256=permit,
            day=SESSION,
            candidate=commit,
            tree=tree,
            image=IMAGE,
            challenge=challenge,
            serving=serving,
        ),
    )
    tag = "20261216110000"
    name = f"remote-build-report-{tag}-{'3'*32}.json"
    build = _write(
        evidence / "observed.json",
        {
            "head": commit,
            "tree": tree,
            "image": IMAGE,
            name: {
                "digest": "b" * 64,
                "value": {
                    "version": 1,
                    "source_commit": commit,
                    "release_tag": tag,
                    "deployed": False,
                    "image_id": IMAGE,
                },
            },
            "verified-after.json": {
                "digest": "c" * 64,
                "value": {"revision": commit, "image_id": IMAGE, "sha256": {name: "b" * 64}},
            },
        },
    )
    meta = _inputs()
    review = review_coverage(**meta)
    meta.update(
        stocks=sorted(meta["stocks"]),
        funds=sorted(meta["funds"]),
        session=SESSION,
        observed_at=meta["observed_at"].isoformat(),
    )
    records = json.dumps(
        meta["records"], sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False
    ).encode("ascii")
    _write(
        evidence / "metadata.json",
        {
            "observed": meta["observed_at"],
            "scope": meta["pointers"],
            "protected": {"original": hashlib.sha256(records).hexdigest()},
            "review": review,
            "qualification": False,
            "credit": 0,
        },
    )
    payload = json.dumps(meta, sort_keys=True, indent=2).encode("utf-8")
    return [
        "--coverage",
        hashlib.sha256(payload).hexdigest(),
        "--candidate",
        commit,
        "--packet",
        packet,
        "--build",
        build,
        "--runtime",
        runtime,
        "--serving",
        serving,
        "--session",
        SESSION,
        "--image",
        IMAGE,
        "--evidence",
        tree_digest(evidence),
    ], payload


def test_observation_is_bound_to_the_sealed_checkout(tmp_path: Path) -> None:
    source = tmp_path / "checkout"
    source.mkdir()
    _git(source, "init", "-q", "-b", "dev")
    for name in (
        "scripts/review_personal_daily_coverage.py",
        "scripts/rehearsal_checkpoint.py",
        "shared/release_rehearsal_file_io.py",
    ):
        dest = source / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    _git(source, "add", ".")
    _git(
        source,
        "-c",
        "user.name=offline",
        "-c",
        "user.email=offline@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "isolated public review sources",
    )
    commit = _git(source, "rev-parse", "HEAD")
    _git(source, "switch", "-q", "--detach", commit)
    args, payload = _inputs_for_checkout(tmp_path, commit, _git(source, "rev-parse", "HEAD^{tree}"))
    copied = tmp_path / "observer.py"
    shutil.copyfile(CHECKER, copied)
    expected = hashlib.sha256(CHECKER.read_bytes()).hexdigest()

    def invoke(raw: bytes | None = payload) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-I", "-B", "-S", "-c", BOOT, expected, *args],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL if raw is None else None,
            input=raw,
            capture_output=True,
            check=False,
        )

    run = invoke()
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["candidate"] == commit
    assert result["coverage"] == {"required_cells": 10, "metadata_holds": 0, "days_credited": 0}
    assert result["coverage_sha256"] == hashlib.sha256(payload).hexdigest()
    assert b"111111" not in run.stdout + run.stderr
    assert not (tmp_path / "evidence/coverage.json").exists()
    metadata = tmp_path / "evidence/metadata.json"
    assert b"111111" not in metadata.read_bytes()

    def refused(raw: bytes | None) -> None:
        denied = invoke(raw)
        assert denied.returncode == 1 and not denied.stdout
        assert denied.stderr.strip() == b"Daily candidate or observation unverified"

    refused(None)
    refused(payload + b" ")
    changed = json.loads(payload)
    changed["records"]["quote"]["111111.SH"]["exact_facts"][0] += 1
    # Counts and review still match. Only the sealed records digest detects this change.
    altered = json.dumps(changed).encode()
    args[1] = hashlib.sha256(altered).hexdigest()
    refused(altered)
    args[1] = hashlib.sha256(payload).hexdigest()

    original_meta = metadata.read_bytes()
    for key in ("observed", "scope", "review", "qualification", "credit"):
        saved = json.loads(original_meta)
        if key == "observed":
            saved[key] = saved[key].replace("+00:00", "Z")
        elif key == "scope":
            saved[key]["quote"]["pointer_present"] = 1
        elif key == "review":
            saved[key]["datasets"]["quote"]["stored"] += 1
        else:
            saved[key] = 0 if key == "qualification" else False
        _write(metadata, saved)
        args[-1] = tree_digest(metadata.parent)
        refused(payload)
    metadata.write_bytes(original_meta)
    args[-1] = tree_digest(metadata.parent)
    assert invoke().returncode == 0
    for name in (
        "observed.json",
        "runtime.json",
        "instance-review.json",
        "serving-lease.json",
        "close.py",
        "provider-settings.json",
        "daily-lease-decision.json",
    ):
        path = tmp_path / "evidence" / name
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        args[-1] = tree_digest(path.parent)
        assert invoke().returncode != 0
        path.write_bytes(original)
    args[-1] = tree_digest(tmp_path / "evidence")
    args[-3] = "sha256:" + "2" * 64
    assert invoke().returncode != 0
    args[-3] = IMAGE
    (source / "scripts/review_personal_daily_coverage.py").write_bytes(b"raise SystemExit(0)")
    assert invoke().returncode != 0
    copied.write_bytes(b"raise SystemExit(0)")
    assert invoke().returncode != 0
