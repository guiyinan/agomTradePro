"""Test schema-specific recovery without opening a production database."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts import compatible_release_rollback as recovery
from scripts import deploy_vps_verify, remote_build_deploy_vps


def test_compatible_backup_verifier_requires_an_exact_release_tag() -> None:
    with pytest.raises(ValueError, match="release tag"):
        deploy_vps_verify.build_security_backup_command("/srv/app", compatible_release_tag="other")
    for invalid in ("", "old", "20261201000002"):
        with pytest.raises(ValueError, match="release tag"):
            deploy_vps_verify.build_security_backup_command(
                "/srv/app", compatible_release_tag="20261201000001", predeploy_release_tag=invalid
            )


def test_upgrade_selects_its_backup_independently_of_the_rollback_mode() -> None:
    wrapper = (
        Path(deploy_vps_verify.__file__).with_name("deploy-vps.ps1").read_text(encoding="utf-8")
    )
    verify = wrapper.split("$verifyArgs = @(", 1)[1].split("Invoke-PostDeployVerification", 1)[0]
    assert "if ($Upgrade) {" in verify
    assert verify.index("'--predeploy-backup-release-tag', $PrebuiltReleaseTag") < verify.index(
        "if ($CompatibleRollbackReceipt)"
    )
    command = deploy_vps_verify.build_security_backup_command(
        "/srv/app", predeploy_release_tag="20261201000001"
    )
    assert 'verify-backup "$target" 20261201000001' in command
    assert "find " not in command
    shell = remote_build_deploy_vps._build_remote_deploy_script()
    assert shell.index('verify-staged-backup "$TARGET_DIR"') < shell.index(
        'mv -T "$TARGET_DIR/.previous-next"'
    )


@pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux backup tools and modes")
@pytest.mark.parametrize("binding", ["fixture", ""])
def test_compatible_upgrade_preserves_shared_files_and_verifies_its_own_dump(
    tmp_path: Path,
    binding: str,
) -> None:
    """Run the deployment backup branch and verifier against isolated Docker stand-ins."""
    tag = "20261201000000"
    root = tmp_path / "target"
    primary = root / "releases" / f"source-{tag}"
    previous = root / "releases" / "source-20261101000000"
    scripts = primary / "scripts"
    scripts.mkdir(parents=True)
    root.chmod(0o700)
    for name in ("vps-backup.sh", "compatible_release_rollback.py", "deploy_vps_verify.py"):
        shutil.copyfile(Path(recovery.__file__).with_name(name), scripts / name)
    (root / "current").symlink_to(previous)
    for release in (previous, primary):
        (release / "deploy").mkdir(parents=True)
        env_file = release / "deploy/.env"
        env_file.write_text("DATABASE_URL=postgresql://fixture\n")
        env_file.chmod(0o600)
    (previous / "docker").mkdir()
    (previous / "docker/docker-compose.vps.yml").touch()
    (previous / "docker/Caddyfile").touch()
    (root / "secrets.env").touch(mode=0o600)
    shared = root / "backups"
    shared.mkdir(mode=0o700)
    originals = []
    for name in (
        "database/postgres-current.dump",
        "database/.active.tmp",
        "meta/manifest-old.txt",
        "redis/old.rdb.gz",
    ):
        path = shared / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"PGDMP-prior")
        path.chmod(0o600)
        os.utime(path, (1, 1))
        originals.append(path)

    def snapshot() -> list[tuple[int, int, bytes]]:
        return [(p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in originals]

    before = snapshot()
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/sh
set -eu
case "$*" in
  'compose version') ;;
  *'ps -q '*) echo fixture ;;
  *pg_dump*) printf PGDMP-new ;;
  *'pg_restore --list') test "$(cat)" = PGDMP-new ;;
  *'redis-cli LASTSAVE') if test -e saved; then echo 2; else echo 1; fi ;;
  *'redis-cli BGSAVE') touch saved ;;
  'cp fixture:/data/dump.rdb '*) echo fixture > "$3" ;;
  *) exit 80 ;;
esac
""")
    docker.chmod(0o700)
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "TARGET_DIR": str(root),
        "PREVIOUS_RELEASE": str(previous),
        "RELEASE_DIR": str(primary),
        "RELEASE_TAG": tag,
        "ACTION": "upgrade",
        "COMPATIBLE_ROLLBACK_BINDING": binding,
        "PREDEPLOY_BACKUP_DONE": "0",
        "SKIP_PREDEPLOY_BACKUP": "0",
    }
    shell = remote_build_deploy_vps._build_remote_deploy_script()
    start = shell.index('  if [ "$SKIP_PREDEPLOY_BACKUP"')
    end = shell.index(
        '  if [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then\n    PRE_UPGRADE_PREVIOUS', start
    )
    backup = ["bash", "-eu", "-c", shell[start:end]]
    for shortcut in (
        {"SKIP_PREDEPLOY_BACKUP": "1"},
        {"PREDEPLOY_BACKUP_DONE": "1", "PREDEPLOY_BACKUP_OF": str(previous)},
    ):
        assert subprocess.run(backup, env=env | shortcut, cwd=tmp_path, timeout=20).returncode == 42
    assert snapshot() == before
    subprocess.run(backup, env=env, check=True, cwd=tmp_path, timeout=20)
    assert all(p.is_file() for p in originals)
    assert snapshot() == before
    reserved = root / f"backups-predeploy-{tag}"
    (dump,) = (reserved / "database").glob("*.dump")
    assert dump.read_bytes() == b"PGDMP-new"
    assert subprocess.run(backup, env=env, cwd=tmp_path, timeout=20).returncode != 0
    assert snapshot() == before
    verify = [
        "sh",
        "-c",
        deploy_vps_verify.build_security_backup_command(
            str(root), compatible_release_tag=tag if binding else "", predeploy_release_tag=tag
        ),
    ]

    def accepted() -> bool:
        return subprocess.run(verify, env=env, cwd=tmp_path, timeout=20).returncode == 0

    assert not accepted()
    (root / "current").unlink()
    (root / "current").symlink_to(primary)
    assert accepted()
    unrelated = shared / "database/postgres-unrelated.dump"
    unrelated.write_bytes(b"PGDMP-unrelated")
    unrelated.chmod(0o600)
    dump.rename(reserved / "missing")
    assert not accepted()
    (reserved / "missing").rename(dump)
    unrelated.unlink()
    (root / "secrets.env").chmod(0o644)
    assert not accepted()
    (root / "secrets.env").chmod(0o600)
    dump.write_bytes(b"PGDMP-changed")
    assert not accepted()
    dump.write_bytes(b"PGDMP-new")
    (manifest,) = (reserved / "meta").glob("manifest-*.txt")
    raw = manifest.read_bytes()
    manifest.write_bytes(
        b"".join(line for line in raw.splitlines(keepends=True) if b"/redis/" not in line)
    )
    assert not accepted()
    manifest.write_bytes(raw + raw)
    assert not accepted()
    manifest.write_bytes(raw)
    dump.chmod(0o644)
    assert not accepted()
    dump.chmod(0o600)
    os.utime(dump, (1, 1))
    assert not accepted()
    dump.unlink()
    dump.symlink_to(originals[0])
    assert not accepted()
    assert snapshot() == before

    # The ordinary verifier must not turn failed permission or format checks
    # into a successful final printf.
    verify[-1] = deploy_vps_verify.build_security_backup_command(str(root))
    assert not accepted()
    originals[0].touch()
    assert accepted()
    originals[0].chmod(0o644)
    assert not accepted()
    originals[0].chmod(0o600)
    originals[0].write_bytes(b"invalid")
    assert not accepted()


@pytest.fixture
def record() -> recovery.Recovery:
    def release(index: int) -> recovery.Release:
        return {
            "release_tag": f"{index:014d}",
            "source_commit": str(index) * 40,
            "image_id": "sha256:" + str(index) * 64,
        }

    return {
        "original": release(1),
        "candidate": release(2),
        "compatible": release(3),
        "receipt_sha256": "a" * 64,
        "before": {"cluster": "101", "database": "prod", "oid": 443, "migrations": ["a.0001"]},
        "prior_previous": "",
        "pending": ["a.0002", "b.0001"],
        "services": ["web", "celery_worker"],
    }


def test_recovery_selects_original_before_commit_and_standby_after_commit(
    record: recovery.Recovery,
) -> None:
    before = record["before"]
    assert recovery.select_release(record, before) == record["original"]
    after = deepcopy(before)
    after["migrations"] += list(reversed(record["pending"]))
    assert recovery.select_release(record, after) == record["compatible"]


@pytest.mark.parametrize(
    "applied", [["a.0002"], ["a.0001", "b.0001"], ["a.0001", "a.0002", "b.0001", "b.0002"]]
)
def test_recovery_rejects_partial_or_later_database(
    record: recovery.Recovery, applied: list[str]
) -> None:
    with pytest.raises(ValueError, match="Unrecognized"):
        recovery.select_release(record, {**record["before"], "migrations": applied})


def test_recovery_rejects_different_database_with_matching_migrations(
    record: recovery.Recovery,
) -> None:
    with pytest.raises(ValueError, match="identity changed"):
        recovery.select_release(record, {**record["before"], "oid": 777})


@pytest.mark.parametrize("source", ["before", "pending", "original", "committed"])
def test_recovery_rejects_duplicate_migration_entries(
    record: recovery.Recovery, source: str
) -> None:
    actual = deepcopy(record["before"])
    if source == "committed":
        actual["migrations"].extend(record["pending"])
    entries = {
        "before": record["before"]["migrations"],
        "pending": record["pending"],
        "original": actual["migrations"],
        "committed": actual["migrations"],
    }[source]
    entries.append(entries[-1])
    with pytest.raises(ValueError, match="Duplicate migration"):
        recovery.select_release(record, actual)


def test_ledger_preserves_and_rejects_duplicate_database_rows(
    record: recovery.Recovery, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = deepcopy(record["before"])
    row["migrations"].append(row["migrations"][0])

    def read(argv: list[str], *, input_text: str) -> str:
        assert "postgres" in argv and "LOCK TABLE public.django_migrations" in input_text
        assert "DISTINCT" not in input_text.upper()
        return json.dumps(row)

    monkeypatch.setattr(recovery, "_run", read)
    with pytest.raises(ValueError, match="Duplicate migration"):
        recovery._ledger(tmp_path)


def test_recovery_still_rejects_empty_transition(record: recovery.Recovery) -> None:
    record["pending"] = []
    with pytest.raises(ValueError, match="Invalid rehearsed migration transition"):
        recovery.select_release(record, record["before"])


@pytest.mark.parametrize("invalid", [None, "a.0001", [None], [""], ["  "], [["a.0001"]]])
def test_recovery_rejects_malformed_entries(invalid: object) -> None:
    with pytest.raises(ValueError, match="Invalid migration entries"):
        recovery._migration_names(invalid)


def test_recovery_rejects_empty_baseline(record: recovery.Recovery) -> None:
    record["before"]["migrations"] = []
    with pytest.raises(ValueError, match="Invalid rehearsed migration transition"):
        recovery.select_release(record, record["before"])


@pytest.mark.parametrize("invalid", ["duplicate", "blank", "already_applied"])
def test_invalid_calendar_plan_stops_before_runtime_changes(
    record: recovery.Recovery, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid: str
) -> None:
    renewal = "data_center.0119_szse_calendar_renewal"
    pending = [renewal, {"duplicate": renewal, "blank": "", "already_applied": "a.0001"}[invalid]]
    binding = {**record["compatible"], "receipt_sha256": record["receipt_sha256"]}
    monkeypatch.setenv("COMPATIBLE_ROLLBACK_BINDING", json.dumps(binding))
    monkeypatch.setenv("AGOM_ATOMIC_UPGRADE_PLAN", json.dumps(pending))
    current = tmp_path / "current"
    (tmp_path / ".postgres-migration-complete").touch()
    original, primary, standby = (tmp_path / tag for tag in ("original", "primary", "standby"))
    identities = {
        original: record["original"],
        primary: record["candidate"],
        standby: record["compatible"],
    }
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == current)
    monkeypatch.setattr(Path, "resolve", lambda p, **kw: original if p == current else p)
    monkeypatch.setattr(
        recovery, "_release_path", lambda root, tag: original if tag == "original" else standby
    )
    monkeypatch.setattr(recovery, "_identity", identities.__getitem__)
    monkeypatch.setattr(recovery, "_verify_predeploy_backup", lambda *args: tmp_path)
    monkeypatch.setattr(recovery, "_ledger", lambda release: record["before"])

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Invalid plan reached runtime checks or changed a file")

    for name in ("_check_runtime_database", "_replace", "_stage_runtime", "_switch"):
        monkeypatch.setattr(recovery, name, unexpected)
    with pytest.raises(ValueError, match="Duplicate migration|Invalid migration|Invalid rehearsed"):
        recovery._prepare(tmp_path, primary, tmp_path / "state")


@pytest.mark.parametrize(
    ("applied", "columns", "blocked"),
    [
        (False, ["transaction_id"], True),
        (False, ["transaction_id", "candidate_recommendation_ids"], False),
        (True, ["transaction_id"], False),
    ],
)
def test_guard_execution_link_upgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    record: recovery.Recovery,
    applied: bool,
    columns: list[str],
    blocked: bool,
) -> None:
    migration = "0017_decisionexecutionlinkmodel_candidate_recommendation_ids_and_more"
    previous = tmp_path / "current"
    previous.mkdir()
    primary = tmp_path / "candidate"
    folder = primary / "apps" / "decision_rhythm" / "migrations"
    folder.mkdir(parents=True)
    (folder / f"{migration}.py").touch()
    if applied:
        record["before"]["migrations"].append(f"decision_rhythm.{migration}")
    monkeypatch.setattr(recovery, "_ledger", lambda path: record["before"])
    calls = []

    def inspect_original(argv: list[str]) -> str:
        calls.append(argv)
        assert str(previous.resolve() / "docker/docker-compose.vps.yml") in argv
        assert argv[-5:-1] == ["-T", "web", "python", "-c"]
        assert "DecisionExecutionLinkModel" in argv[-1]
        return json.dumps({"execution_link": columns})

    monkeypatch.setattr(recovery, "_run", inspect_original)
    if blocked:
        with pytest.raises(ValueError, match="compatible rollback release is required"):
            recovery._guard_original(tmp_path, primary)
    else:
        recovery._guard_original(tmp_path, primary)
    assert len(calls) == (0 if applied else 1)


@pytest.mark.parametrize(
    ("provider", "order", "error"),
    [
        (["api_key_encrypted"], ["authority_pin"], None),
        (["api_key"], ["authority_pin"], "compatible rollback"),
        (["api_key_encrypted"], ["id"], "compatible rollback"),
        ([], ["authority_pin"], "column inventory"),
        (["api_key_encrypted"], "authority_pin", "column inventory"),
    ],
)
def test_guard_checks_all_pending_model_columns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    record: recovery.Recovery,
    provider: list[str],
    order: list[str] | str,
    error: str | None,
) -> None:
    (tmp_path / "current").mkdir()
    for migration in (
        "ai_provider/migrations/0005_drop_plaintext_api_key.py",
        "broker_execution/migrations/0014_live_order_authority_pin.py",
    ):
        file = tmp_path / "apps" / migration
        file.parent.mkdir(parents=True)
        file.touch()
    monkeypatch.setattr(recovery, "_ledger", lambda path: record["before"])

    def inspect_original(argv: list[str]) -> str:
        assert "AIProviderConfig" in argv[-1] and "LiveOrderModel" in argv[-1]
        assert "DecisionExecutionLinkModel" not in argv[-1]
        return json.dumps({"drops_key": provider, "adds_pin": order})

    monkeypatch.setattr(recovery, "_run", inspect_original)
    if error:
        with pytest.raises(ValueError, match=error):
            recovery._guard_original(tmp_path, tmp_path)
    else:
        recovery._guard_original(tmp_path, tmp_path)


def test_staging_uses_same_routes_queues_and_database_but_the_other_image(tmp_path: Path) -> None:
    primary, fallback = tmp_path / "primary", tmp_path / "standby"
    for path in (primary, fallback):
        (path / "docker").mkdir(parents=True)
        (path / "deploy").mkdir()
        for file in ("docker-compose.vps.yml", "Caddyfile.template"):
            (path / "docker" / file).write_text(file)
    (primary / "docker/Caddyfile").write_bytes(b"test-only config\n")
    env = b"POSTGRES_DB=isolated\nWEB_IMAGE=agomtradepro-web:20261204000002\nCELERY_WORKER_QUEUES=celery,other\n"
    (primary / "deploy/.env").write_bytes(env)
    auth = Path("deploy/prometheus-query.env")
    with pytest.raises(FileNotFoundError):
        recovery._stage_runtime(primary, fallback, "20261204000002", "20261204000001")
    assert not (fallback / "deploy/.env").exists()
    (primary / auth).write_bytes(b"PROMETHEUS_QUERY_USER=test-only\n")
    (fallback / auth).write_bytes(b"stale\n")
    recovery._stage_runtime(primary, fallback, "20261204000002", "20261204000001")
    assert (fallback / auth).read_bytes() == (primary / auth).read_bytes()
    if os.name == "posix":
        assert (fallback / auth).stat().st_mode & 0o777 == 0o600
        (fallback / auth).unlink()
        (fallback / auth).symlink_to(primary / auth)
        with pytest.raises(ValueError, match="Invalid release output path"):
            recovery._stage_runtime(primary, fallback, "20261204000002", "20261204000001")
    assert (fallback / "deploy/.env").read_bytes() == env.replace(
        b"20261204000002", b"20261204000001"
    )
    assert (primary / "deploy/.env").read_bytes() == env
    assert (primary / "docker/Caddyfile").read_bytes() == (
        fallback / "docker/Caddyfile"
    ).read_bytes()
    (fallback / "docker/docker-compose.vps.yml").write_text("different")
    with pytest.raises(ValueError, match="configuration differs"):
        recovery._stage_runtime(primary, fallback, "20261204000002", "20261204000001")


def test_deploy_and_verify_use_schema_selected_recovery() -> None:
    shell = remote_build_deploy_vps._build_remote_deploy_script()
    prepare = shell.index('compatible_release_rollback.py" prepare')
    migrate = shell.index("sh scripts/migrate-vps-sqlite-to-postgres.sh", prepare)
    arm = shell.index('compatible_release_rollback.py" arm', migrate)
    assert prepare < migrate < arm < shell.index("compose up -d $SERVICES", arm)
    recovery_body = shell[
        shell.index("rollback_deployment()") : shell.index("trap rollback_deployment EXIT")
    ]
    assert recovery_body.index('compatible_release_rollback.py" restore') < recovery_body.index(
        "down --remove-orphans"
    )
    explicit = deploy_vps_verify.build_rollback_command(
        "/opt/agomtradepro", 8000, True, compatible_release_tag="20261204000001"
    )
    assert "compatible_release_rollback.py" in explicit and "down --remove-orphans" not in explicit
    auto = deploy_vps_verify.build_rollback_command("/opt/agomtradepro", 8000, True)
    assert auto.index("compatible_release_rollback.py") < auto.index("down --remove-orphans")


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "digest",
        "same_sha",
        "different_plan",
        "unapplied",
        "report_drift",
        "expired",
        "partial",
    ],
)
def test_bind_independently_validated_images_to_the_rehearsed_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    entries = {}
    paths = []
    for idx in (1, 2):
        folder = tmp_path / str(idx)
        folder.mkdir()
        path = folder / "receipt.json"
        path.write_text(str(idx))
        paths.append(path)
        sha = str(idx) * 40 if change != "same_sha" else "1" * 40
        image = "sha256:" + str(idx) * 64
        plan = ["app.0002"] if change == "different_plan" and idx == 2 else ["app.0001"]
        report = {
            "candidate_sha": sha,
            "candidate_image_id": image,
            "outcome": "success",
            "applied_migrations": plan,
            "pending_before": plan,
            "pending_after": plan if change == "unapplied" and idx == 2 else [],
        }
        rpt = folder / "report.json"
        rpt.write_text(json.dumps(report))
        m = folder / "release-rehearsal-manifest.json"
        m.write_text(
            json.dumps(
                {
                    "reports": [
                        {
                            "kind": "isolated_database_migrations",
                            "path": rpt.name,
                            "sha256": hashlib.sha256(rpt.read_bytes()).hexdigest(),
                        }
                    ]
                }
            )
        )
        if change == "report_drift" and idx == 2:
            rpt.write_text("{}")
        entries[path] = {
            "bundle_dir": str(folder),
            "release_tag": f"{idx:014d}",
            "github_run_id": idx,
            "github_repository": "test/repo",
            "candidate_sha": sha,
            "candidate_image_id": image,
            "manifest_sha256": hashlib.sha256(m.read_bytes()).hexdigest(),
            "capabilities": {"market_refresh": True, "financial_refresh": change != "partial"},
        }
    validated = []

    def check(**kwargs: object) -> datetime:
        assert kwargs["checked_at"] == datetime(2026, 12, 24, tzinfo=UTC)
        validated.append((kwargs["receipt_path"], kwargs["deployment_max_age_hours"]))
        if change == "expired":
            raise ValueError("expired")
        return datetime(2026, 12, 25, tzinfo=UTC)

    monkeypatch.setattr(
        remote_build_deploy_vps, "verify_evidence_handoff_receipt", entries.__getitem__
    )
    monkeypatch.setattr(remote_build_deploy_vps, "_validate_prebuilt_rehearsal_receipt", check)
    kwargs = {
        "candidate_receipt": paths[0],
        "deployment_max_age_hours": 6.5,
        "checked_at": datetime(2026, 12, 24, tzinfo=UTC),
        "receipt_path": paths[1],
        "candidate_sha": "1" * 40,
        "pinned_digest": (
            "0" * 64 if change == "digest" else hashlib.sha256(paths[1].read_bytes()).hexdigest()
        ),
    }
    if change == "none":
        binding, plan, deadline = remote_build_deploy_vps._compatible_rollback_inputs(**kwargs)
        assert deadline == datetime(2026, 12, 25, tzinfo=UTC)
        assert (
            binding["image_id"] == "sha256:" + "2" * 64
            and plan == ["app.0001"]
            and validated == [(paths[1], 6.5)]
        )
    else:
        with pytest.raises(ValueError):
            remote_build_deploy_vps._compatible_rollback_inputs(**kwargs)


@pytest.mark.parametrize("committed", [False, True])
def test_restore_uses_selected_image_and_retains_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: recovery.Recovery, committed: bool
) -> None:
    directories = {}
    for name in ("original", "candidate", "compatible"):
        release = record[name]
        directory = tmp_path / "releases" / ("source-" + release["release_tag"])
        directory.mkdir(parents=True)
        directories[directory] = release
    original, primary, fallback = directories
    pointers = []
    # Path resolution differs across Windows accounts without symlink privileges.
    # Mock only the current pointer; release paths remain genuine directories.
    resolve = Path.resolve
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda path, *a, **kw: primary if path == tmp_path / "current" else resolve(path, *a, **kw),
    )
    monkeypatch.setattr(recovery, "_switch", lambda link, dest: pointers.append((link.name, dest)))
    state = primary / ".compatible-rollback.json"
    state.write_text(json.dumps(record))
    ledger = deepcopy(record["before"])
    if committed:
        ledger["migrations"] += record["pending"]
    monkeypatch.setattr(recovery, "_ledger", lambda release: ledger)
    monkeypatch.setattr(recovery, "_identity", directories.__getitem__)
    selected = fallback if committed else original
    checked = []
    for name in (
        "_check_runtime_schema",
        "_check_gateway_health",
        "_check_worker",
        "_stage_runtime",
    ):
        monkeypatch.setattr(recovery, name, lambda *args: checked.append(args))
    monkeypatch.setattr(
        recovery,
        "_check_runtime_database",
        lambda release, expected, **kwargs: checked.append((release, expected)),
    )
    calls = []

    def run(args: list[str], **kwargs: object) -> str:
        calls.append(args)
        if "ps" in args and "-f" in args:
            return "example-container"
        if "inspect" in args:
            return directories[selected]["image_id"] + " true"
        if any("has_table_privilege" in arg for arg in args):
            return json.dumps(["prod", 443, True, True, True])
        return ""

    monkeypatch.setattr(recovery, "_run", run)
    recovery._recover(tmp_path, primary, state, arm=False)
    assert ("current", selected) in pointers
    assert (selected,) in checked and (selected, "celery_worker") in checked
    assert all("down" not in call and "loaddata" not in call for call in calls)
    assert any(
        "up" in call
        and "--no-deps" in call
        and str(selected / "docker/docker-compose.vps.yml") in call
        for call in calls
    )
    assert bool([call for call in calls if "--apply" in call]) == committed
    assert (("previous", fallback) in pointers) == committed


def test_gateway_rejects_drift_before_writers_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    desired = {
        "TUSHARE_GATEWAY_UPSTREAM": "fixture-endpoint",
        "TUSHARE_GATEWAY_ALLOWED_IP": "127.0.0.1",
    }
    answers = iter(
        [
            json.dumps({"services": {"caddy": {"environment": desired}}}),
            "container",
            json.dumps(["TUSHARE_GATEWAY_UPSTREAM=other", "TUSHARE_GATEWAY_ALLOWED_IP=127.0.0.1"]),
        ]
    )
    monkeypatch.setattr(recovery, "_run", lambda args: next(answers))
    with pytest.raises(ValueError, match="active provider route"):
        recovery._check_gateway(tmp_path, tmp_path)


def test_postverify_checks_only_the_named_workers_queues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = []

    def run(args: list[str]) -> str:
        commands.append(args)
        if "ps" in args:
            return "cid"
        if "{{.Config.Hostname}}" in args:
            return "worker"
        if "{{json .Config.Cmd}}" in args:
            return json.dumps(["celery", "-Q", "one,two"])
        return json.dumps(
            {"celery@unrelated": [{"name": "two"}], "celery@worker": [{"name": "one"}]}
        )

    monkeypatch.setattr(recovery, "_run", run)
    monkeypatch.setattr(recovery.time, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="subscribed"):
        recovery._check_worker(tmp_path, "celery_worker")
    assert commands[-1][commands[-1].index("--destination") + 1] == "celery@worker"


@pytest.mark.parametrize(
    "address,role,accepted",
    [
        ("172.30.1.4", "agomtradepro_runtime", True),
        ("172.30.9.6", "agomtradepro_runtime", False),
        ("172.30.1.4", "agomtradepro_migrator", False),
    ],
)
def test_runtime_must_reach_same_container_and_use_runtime_role(
    address: str,
    role: str,
    accepted: bool,
    record: recovery.Recovery,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    answers = iter(
        [
            "cid",
            json.dumps({"isolated": {"IPAddress": "172.30.1.4"}}),
            json.dumps([address, "prod", 443, role, role, True, True, True]),
        ]
    )
    monkeypatch.setattr(recovery, "_run", lambda args: next(answers))
    if accepted:
        recovery._check_runtime_database(tmp_path, record["before"])
    else:
        with pytest.raises(ValueError, match="retained writable"):
            recovery._check_runtime_database(tmp_path, record["before"])
