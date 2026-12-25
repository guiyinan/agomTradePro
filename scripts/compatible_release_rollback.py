"""Select the writable release matching the actual committed PostgreSQL migration ledger."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TypedDict, cast

SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
import deploy_vps_verify  # noqa: E402


class Release(TypedDict):
    """Immutable release identity independently checked against Docker."""

    release_tag: str
    source_commit: str
    image_id: str


class Ledger(TypedDict):
    """Cluster, database and application migrations observed in one SQL statement."""

    cluster: str
    database: str
    oid: int
    migrations: list[str]


class Recovery(TypedDict):
    """Local root-owned recovery record for one candidate deployment."""

    original: Release
    candidate: Release
    compatible: Release
    receipt_sha256: str
    before: Ledger
    pending: list[str]
    services: list[str]
    prior_previous: str


APPLICATION_SERVICES = (
    "web",
    "celery_worker",
    "celery_beat",
    "celery_qlib_worker",
    "terminal_agent_worker",
)
RUNTIME_FILES = ("docker/docker-compose.vps.yml", "docker/Caddyfile.template")
MIGRATIONS_SQL = """
SELECT json_build_object(
 'cluster', (SELECT system_identifier::text FROM pg_control_system()),
 'database', current_database(),
 'oid', (SELECT oid::bigint FROM pg_database WHERE datname = current_database()),
 'migrations', (SELECT json_agg(label ORDER BY label)
                FROM (SELECT app || '.' || name AS label FROM public.django_migrations) m)
)
"""


def _run(argv: list[str], *, input_text: str | None = None, timeout: int = 120) -> str:
    result = subprocess.run(
        argv, input=input_text, text=True, capture_output=True, timeout=timeout, check=False
    )
    if result.returncode:
        # Compose and application errors can contain runtime environment values.
        raise RuntimeError(f"Recovery command failed ({argv[0]}, exit {result.returncode})")
    return result.stdout.strip()


def _release_path(root: Path, tag: str) -> Path:
    if re.fullmatch(r"[0-9]{14}", tag) is None:
        raise ValueError("Invalid release tag")
    path = root / "releases" / f"source-{tag}"
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("Release is not a canonical directory")
    return path


def _identity(path: Path) -> Release:
    manifest = path / ".agom-release-manifest.json"
    info = manifest.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o444:
        raise ValueError("Invalid immutable release manifest")
    payload = json.loads(manifest.read_bytes())
    tag, sha, image = (payload[key] for key in ("release_tag", "source_commit", "image_id"))
    if (
        payload.get("version") != 1
        or not re.fullmatch(r"[0-9]{14}", tag)
        or path.name != f"source-{tag}"
        or not re.fullmatch(r"[0-9a-f]{40}", sha)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
        or payload.get("image_tag") != f"agomtradepro-web:{tag}"
    ):
        raise ValueError("Invalid release identity")
    label = '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}'
    if (
        _run(["docker", "image", "inspect", "--format", label, payload["image_tag"]])
        != f"{image} {sha}"
    ):
        raise ValueError("Docker release identity drift")
    original_hashes = _run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--entrypoint",
            "python",
            image,
            "-c",
            "import hashlib,json,sys;from pathlib import Path;"
            "print(json.dumps([hashlib.sha256((Path('/app')/f).read_bytes()).hexdigest() for f in sys.argv[1:]]))",
            *RUNTIME_FILES,
        ]
    )
    if json.loads(original_hashes) != [
        hashlib.sha256(_regular(path / filename)).hexdigest() for filename in RUNTIME_FILES
    ]:
        raise ValueError("Release configuration differs from its immutable image")
    return Release(release_tag=tag, source_commit=sha, image_id=image)


def _compose(release: Path, *args: str) -> list[str]:
    return [
        "docker",
        "compose",
        "-p",
        "agomtradepro",
        "-f",
        str(release / "docker/docker-compose.vps.yml"),
        "--env-file",
        str(release / "deploy/.env"),
        *args,
    ]


def _migration_names(entries: object) -> set[str]:
    if not isinstance(entries, list) or not all(isinstance(x, str) and x.strip() for x in entries):
        raise ValueError("Invalid migration entries")
    names = set(entries)
    if len(names) != len(entries):
        raise ValueError("Duplicate migration entries")
    return names


def _ledger(release: Path) -> Ledger:
    result = _run(
        _compose(
            release,
            "exec",
            "-T",
            "postgres",
            "sh",
            "-ec",
            'exec psql -XAtq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
        ),
        input_text="BEGIN;\nLOCK TABLE public.django_migrations IN SHARE MODE;\n"
        + MIGRATIONS_SQL
        + ";\nCOMMIT;\n",
    )
    row = json.loads(result)
    if not _migration_names(row.get("migrations")):
        raise ValueError("Missing PostgreSQL migration ledger")
    return cast(Ledger, row)


def select_release(record: Recovery, actual: Ledger) -> Release:
    """Choose old code only at the original schema, and compatible code only at the final schema."""
    before = record["before"]
    if (actual["database"], actual["cluster"], actual["oid"]) != (
        before["database"],
        before["cluster"],
        before["oid"],
    ):
        raise ValueError("Recovery database identity changed")
    old = _migration_names(before["migrations"])
    added = _migration_names(record["pending"])
    if not old or not added or old & added:
        raise ValueError("Invalid rehearsed migration transition")
    seen = _migration_names(actual["migrations"])
    if seen == old:
        return record["original"]
    if seen == old | added:
        return record["compatible"]
    raise ValueError("Unrecognized migration state; no application writer has been started")


def _regular(path: Path) -> bytes:
    if path.resolve(strict=True) != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Invalid release input path")
    return path.read_bytes()


def _replace(path: Path, data: bytes, mode: int) -> None:
    if path.parent.resolve(strict=True) != path.parent or path.is_symlink():
        raise ValueError("Invalid release output path")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            os.chmod(tmp, mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _stage_runtime(primary: Path, fallback: Path, primary_tag: str, fallback_tag: str) -> None:
    for relative in RUNTIME_FILES:
        if _regular(primary / relative) != _regular(fallback / relative):
            raise ValueError("Standby deployment configuration differs")
    env = _regular(primary / "deploy/.env")
    lines = env.splitlines(keepends=True)
    matches = [i for i, line in enumerate(lines) if line.startswith(b"WEB_IMAGE=")]
    if (
        len(matches) != 1
        or lines[matches[0]].strip() != f"WEB_IMAGE=agomtradepro-web:{primary_tag}".encode()
    ):
        raise ValueError("Primary runtime environment has a different image")
    lines[matches[0]] = f"WEB_IMAGE=agomtradepro-web:{fallback_tag}\n".encode()
    # The deployment stages the validated server-side query identity on the primary.
    # Caddy loads it from the selected release when it is recreated during recovery.
    auth = "deploy/prometheus-query.env"
    _replace(fallback / auth, _regular(primary / auth), 0o600)
    _replace(fallback / "deploy/.env", b"".join(lines), 0o600)
    _replace(fallback / "docker/Caddyfile", _regular(primary / "docker/Caddyfile"), 0o644)


def _switch(link: Path, destination: Path) -> None:
    if link.exists() and not link.is_symlink():
        raise ValueError("Release pointer is not a symlink")
    with tempfile.TemporaryDirectory(dir=link.parent) as directory:
        temp = Path(directory) / "pointer"
        temp.symlink_to(destination, target_is_directory=True)
        os.replace(temp, link)


def _check_runtime_database(release: Path, expected: Ledger, *, running: bool = False) -> str:
    postgres = _run(_compose(release, "ps", "-q", "postgres"))
    networks = json.loads(
        _run(["docker", "inspect", "--format", "{{json .NetworkSettings.Networks}}", postgres])
    )
    addresses = {
        address
        for net in networks.values()
        for address in (net.get("IPAddress"), net.get("GlobalIPv6Address"))
        if address
    }
    probe = """
import django, json
django.setup()
from django.db import connection
with connection.cursor() as cursor:
    cursor.execute("SELECT host(inet_server_addr()), current_database(), "
                   "(SELECT oid::bigint FROM pg_database WHERE datname=current_database()), "
                   "session_user, current_user, NOT pg_is_in_recovery(), "
                   "current_setting('transaction_read_only')='off', "
                   "has_table_privilege('django_session','INSERT')")
    print(json.dumps(cursor.fetchone()))
"""
    command = (
        ("exec", "-T", "web", "python")
        if running
        else ("run", "--rm", "--no-deps", "--entrypoint", "python", "web")
    )
    actual = json.loads(_run(_compose(release, *command, "-c", probe)).splitlines()[-1])
    if actual[0] not in addresses or actual[1:] != [
        expected["database"],
        expected["oid"],
        "agomtradepro_runtime",
        "agomtradepro_runtime",
        True,
        True,
        True,
    ]:
        raise ValueError(
            "Application runtime does not use the retained writable PostgreSQL database and role"
        )
    return str(actual[0])


def _check_runtime_schema(release: Path) -> None:
    # Inspect database metadata only. A normal model SELECT here could require
    # privileges which the runtime deliberately lacks on a protected ledger.
    probe = """
import django
django.setup()
from django.apps import apps
from django.db import connection, transaction
with transaction.atomic(), connection.cursor() as c:
    c.execute('SET TRANSACTION READ ONLY')
    c.execute("SELECT c.relname, a.attname FROM pg_catalog.pg_class c "
              "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
              "JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid "
              "WHERE n.nspname = current_schema() AND a.attnum > 0 AND NOT a.attisdropped")
    columns = set(c.fetchall())
    missing = [(m._meta.db_table, f.column) for m in apps.get_models()
               if m._meta.managed and not m._meta.proxy for f in m._meta.local_concrete_fields
               if (m._meta.db_table, f.column) not in columns]
    if missing:
        raise SystemExit('Runtime model columns are missing')
"""
    _run(
        _compose(release, "run", "--rm", "--no-deps", "--entrypoint", "python", "web", "-c", probe)
    )


def _verify_predeploy_backup(root: Path, tag: str) -> Path:
    """Verify the primary's private recovery point independently of daily backups."""
    directory = root / f"backups-predeploy-{tag}"
    for folder in (directory, directory / "database", directory / "meta", directory / "redis"):
        if (
            folder.resolve(strict=True) != folder
            or not folder.is_dir()
            or stat.S_IMODE(folder.stat().st_mode) != 0o700
        ):
            raise ValueError("Invalid pre-deploy backup directory")

    def check_file(path: Path) -> None:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("Invalid pre-deploy backup file")

    (manifest,) = (directory / "meta").glob("manifest-*.txt")
    check_file(manifest)
    match = re.fullmatch(r"manifest-([0-9]{8}-[0-9]{6})\.txt", manifest.name)
    if not match:
        raise ValueError("Invalid pre-deploy backup timestamp")
    stamp = match.group(1)
    dump = directory / "database" / f"postgres-{stamp}.dump"
    expected = {
        dump,
        directory / "redis" / f"dump-{stamp}.rdb.gz",
        directory / "meta" / f"env-{stamp}",
        directory / "meta" / f"compose-{stamp}.yml",
        directory / "meta" / f"secrets-{stamp}.env",
    }
    caddy = directory / "meta" / f"Caddyfile-{stamp}"
    if caddy.exists():
        expected.add(caddy)
    for line in manifest.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        path = Path(name)
        if path not in expected or str(path) != name:
            raise ValueError("Unexpected or duplicate pre-deploy backup entry")
        expected.remove(path)
        check_file(path)
        actual = hashlib.sha256()
        with path.open("rb") as stream:
            if path == dump:
                if (
                    stream.read(5) != b"PGDMP"
                    or not 0 <= time.time() - path.stat().st_mtime < 26 * 3600
                ):
                    raise ValueError("Missing fresh PostgreSQL recovery point")
                stream.seek(0)
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                actual.update(chunk)
        if actual.hexdigest() != digest:
            raise ValueError("Pre-deploy backup digest mismatch")
    if expected or list((directory / "database").iterdir()) != [dump]:
        raise ValueError("Incomplete or ambiguous pre-deploy backup")
    return dump


def _prepare(root: Path, primary: Path, state: Path) -> tuple[str, int, str]:
    binding = json.loads(os.environ["COMPATIBLE_ROLLBACK_BINDING"])
    pending = json.loads(os.environ["AGOM_ATOMIC_UPGRADE_PLAN"])
    if not isinstance(pending, list) or not _migration_names(pending):
        raise ValueError("Missing rehearsed migration plan")
    fallback = _release_path(root, binding["release_tag"])
    current_link = root / "current"
    if not current_link.is_symlink() or not (root / ".postgres-migration-complete").is_file():
        raise ValueError("A running PostgreSQL upgrade baseline is required")
    previous = current_link.resolve(strict=True)
    if previous != _release_path(root, previous.name.removeprefix("source-")):
        raise ValueError("Unknown original release")
    original, candidate, compatible = (_identity(path) for path in (previous, primary, fallback))
    _verify_predeploy_backup(root, candidate["release_tag"])
    if (
        len({r["image_id"] for r in (original, candidate, compatible)}) != 3
        or any(binding.get(key) != value for key, value in compatible.items())
        or not re.fullmatch(r"[0-9a-f]{64}", binding["receipt_sha256"])
    ):
        raise ValueError("Independent standby identity mismatch")
    before = _ledger(previous)
    if not before["migrations"] or not set(before["migrations"]).isdisjoint(pending):
        raise ValueError("Invalid rehearsed migration transition")
    server_address = _check_runtime_database(primary, before)
    services = []
    for service in APPLICATION_SERVICES:
        cid = _run(_compose(previous, "ps", "-q", service))
        if cid:
            if (
                _run(["docker", "inspect", "--format", "{{.Image}} {{.State.Running}}", cid])
                != original["image_id"] + " true"
            ):
                raise ValueError("Original service identity mismatch")
            services.append(service)
    if "web" not in services:
        raise ValueError("No original Web service")
    _check_gateway(previous, primary)
    if "data_center.0119_szse_calendar_renewal" in pending and "celery_worker" in services:
        worker_id = _run(_compose(previous, "ps", "-q", "celery_worker"))
        command = json.loads(
            _run(["docker", "inspect", "--format", "{{json .Config.Cmd}}", worker_id])
        )
        queues = command[command.index("-Q") + 1].split(",")
        if not all(re.fullmatch(r"[A-Za-z0-9_.:-]+", queue) for queue in queues):
            raise ValueError("Cannot preserve the worker's existing queue subscriptions")
        if "szse-calendar-renewal" not in queues:
            queues.append("szse-calendar-renewal")
        env_path = primary / "deploy/.env"
        lines = [
            line
            for line in _regular(env_path).splitlines()
            if not line.startswith(b"CELERY_WORKER_QUEUES=")
        ]
        lines.append(("CELERY_WORKER_QUEUES=" + ",".join(queues)).encode())
        _replace(env_path, b"\n".join(lines) + b"\n", 0o600)
    record = Recovery(
        original=original,
        candidate=candidate,
        compatible=compatible,
        receipt_sha256=binding["receipt_sha256"],
        before=before,
        pending=pending,
        services=services,
        prior_previous=os.environ.get("PRE_UPGRADE_PREVIOUS", ""),
    )
    if select_release(record, before) != original:
        raise ValueError("Original schema does not match the rehearsed migration plan")
    if state.exists():
        if json.loads(_regular(state)) != record:
            raise ValueError("A different recovery record already exists for this release")
    _stage_runtime(primary, fallback, candidate["release_tag"], compatible["release_tag"])
    _replace(state, json.dumps(record, sort_keys=True).encode(), 0o600)
    _switch(root / ".pending-compatible-release", primary)
    return before["database"], before["oid"], server_address


def _check_gateway(previous: Path, primary: Path) -> None:
    desired = json.loads(_run(_compose(primary, "config", "--format", "json")))["services"][
        "caddy"
    ]["environment"]
    cid = _run(_compose(previous, "ps", "-q", "caddy"))
    actual = json.loads(_run(["docker", "inspect", "--format", "{{json .Config.Env}}", cid]))
    environment = dict(item.split("=", 1) for item in actual)
    keys = ("TUSHARE_GATEWAY_UPSTREAM", "TUSHARE_GATEWAY_ALLOWED_IP")
    if any(not environment.get(key) or environment[key] != desired.get(key) for key in keys):
        raise ValueError(
            "The candidate would change the active provider route or access restriction"
        )


def _check_gateway_health(release: Path) -> None:
    site = deploy_vps_verify.parse_caddy_site_address(
        _regular(release / "docker/Caddyfile").decode().splitlines()[0]
    )
    target = deploy_vps_verify.build_health_probe_target(site, http_port=80)
    output = _run(["sh", "-ec", deploy_vps_verify.build_health_probe_command(target)])
    code, body = deploy_vps_verify.parse_health_probe_output(output)
    if code != "200" or not isinstance(json.loads(body), dict):
        raise RuntimeError("The restored gateway failed the application health check")


def _check_worker(release: Path, service: str) -> None:
    cid = _run(_compose(release, "ps", "-q", service))
    hostname = _run(["docker", "inspect", "--format", "{{.Config.Hostname}}", cid])
    node = f"celery@{hostname}"
    command = json.loads(_run(["docker", "inspect", "--format", "{{json .Config.Cmd}}", cid]))
    expected = set(command[command.index("-Q") + 1].split(","))
    for _ in range(8):
        try:
            output = _run(
                _compose(
                    release,
                    "exec",
                    "-T",
                    "web",
                    "celery",
                    "-A",
                    "core",
                    "inspect",
                    "active_queues",
                    "--destination",
                    node,
                    "--timeout=5",
                    "--json",
                )
            )
            queues = json.loads(output).get(node, [])
            if expected.issubset({queue["name"] for queue in queues}):
                return
        except (RuntimeError, ValueError):
            pass
        time.sleep(2)
    raise RuntimeError(f"Restored worker {service} has not subscribed to its configured queues")


def _guard_original(root: Path, primary: Path) -> None:
    previous = (root / "current").resolve(strict=True)
    applied = set(_ledger(previous)["migrations"])
    changes = {
        "ai_provider.0005_drop_plaintext_api_key": "drops_key",
        "broker_execution.0014_live_order_authority_pin": "adds_pin",
        "decision_rhythm.0017_decisionexecutionlinkmodel_candidate_recommendation_ids_and_more": (
            "execution_link"
        ),
    }
    pending = {
        name
        for migration, name in changes.items()
        if migration not in applied
        and (
            primary
            / "apps"
            / migration.split(".")[0]
            / "migrations"
            / (migration.split(".")[1] + ".py")
        ).is_file()
    }
    if not pending:
        return
    models = {
        "drops_key": ("ai_provider", "AIProviderConfig"),
        "adds_pin": ("broker_execution", "LiveOrderModel"),
        "execution_link": ("decision_rhythm", "DecisionExecutionLinkModel"),
    }
    targets = {name: models[name] for name in sorted(pending)}
    query = (
        "import django,json;django.setup();from django.apps import apps;"
        f"targets={targets!r};"
        "print(json.dumps({name:[f.column for f in apps.get_model(*target)._meta.concrete_fields]"
        " for name,target in targets.items()}))"
    )
    actual = json.loads(
        _run(_compose(previous, "exec", "-T", "web", "python", "-c", query)).splitlines()[-1]
    )
    for name in pending:
        columns = actual.get(name)
        if (
            not isinstance(columns, list)
            or not columns
            or not all(isinstance(column, str) for column in columns)
        ):
            raise ValueError("Invalid original model column inventory")
    if (
        ("drops_key" in pending and "api_key" in actual["drops_key"])
        or ("adds_pin" in pending and "authority_pin" not in actual["adds_pin"])
        or (
            "execution_link" in pending
            and "candidate_recommendation_ids" not in actual["execution_link"]
        )
    ):
        raise ValueError(
            "Current image cannot read or write the upgraded schema; a compatible rollback release is required"
        )


def _recover(root: Path, primary: Path, state: Path, *, arm: bool) -> None:
    marker = root / ".pending-compatible-release"
    if marker.is_symlink() and marker.resolve(strict=True) != primary:
        raise ValueError("Another release owns the pending recovery")
    record = cast(Recovery, json.loads(_regular(state)))
    if _identity(primary) != record["candidate"]:
        raise ValueError("Recovery record belongs to another candidate")
    current = (root / "current").resolve(strict=True)
    original = _release_path(root, record["original"]["release_tag"])
    standby = _release_path(root, record["compatible"]["release_tag"])
    if current not in (original, primary, standby):
        raise ValueError("A different deployment is serving")
    for _ in range(60):
        jobs = _run(
            [
                "docker",
                "ps",
                "-q",
                "--filter",
                "label=com.docker.compose.project=agomtradepro",
                "--filter",
                "label=com.docker.compose.oneoff=True",
            ]
        )
        if not jobs:
            break
        time.sleep(2)
    else:
        raise RuntimeError("A deployment one-off container is still active")
    selected = select_release(record, _ledger(primary))
    destination = _release_path(root, selected["release_tag"])
    if _identity(destination) != selected:
        raise ValueError("Recovery image drift")
    if arm:
        if selected != record["compatible"]:
            raise ValueError("Post-migration rollback image is not yet eligible")
        _check_runtime_database(destination, record["before"])
        _check_runtime_schema(destination)
        _switch(root / "previous", destination)
        return
    # Only stop/recreate application writers. Redis and PostgreSQL retain their state.
    _run(_compose(primary, "stop", *APPLICATION_SERVICES), timeout=300)
    if selected == record["compatible"]:
        _stage_runtime(
            primary, destination, record["candidate"]["release_tag"], selected["release_tag"]
        )
    if select_release(record, _ledger(destination)) != selected:
        raise ValueError("Schema changed during recovery")
    _check_runtime_database(destination, record["before"])
    if selected == record["compatible"]:
        _run(
            [
                "bash",
                str(destination / "scripts/bootstrap_vps_postgres_roles.sh"),
                str(root),
                "--apply",
                str(destination),
            ],
            timeout=300,
        )
    _check_runtime_schema(destination)
    _run(
        _compose(
            destination,
            "run",
            "--rm",
            "--no-deps",
            "web",
            "python",
            "manage.py",
            "migrate",
            "--check",
        )
    )
    _run(
        _compose(
            destination,
            "run",
            "--rm",
            "--no-deps",
            "web",
            "sh",
            "scripts/publish-tui-release.sh",
            "rollback-" + selected["release_tag"],
        ),
        timeout=600,
    )
    _run(_compose(destination, "up", "-d", "--no-deps", *record["services"], "caddy"), timeout=300)
    for service in record["services"]:
        cid = _run(_compose(destination, "ps", "-q", service))
        if (
            not cid
            or _run(["docker", "inspect", "--format", "{{.Image}} {{.State.Running}}", cid])
            != selected["image_id"] + " true"
        ):
            raise RuntimeError("Restored service has an unexpected image")
    for _ in range(30):
        try:
            _check_gateway_health(destination)
            break
        except (RuntimeError, ValueError):
            time.sleep(2)
    else:
        raise RuntimeError("Restored gateway failed the application health check")
    _check_runtime_database(destination, record["before"], running=True)
    for service in ("celery_worker", "celery_qlib_worker", "terminal_agent_worker"):
        if service in record["services"]:
            _check_worker(destination, service)
    _switch(root / "current", destination)
    if selected == record["compatible"]:
        # The original release is no longer eligible on the committed schema.
        _switch(root / "previous", destination)
    elif record["prior_previous"]:
        prior = Path(record["prior_previous"])
        if prior.parent != root / "releases" or prior.resolve(strict=True) != prior:
            raise ValueError("The original rollback pointer cannot be restored")
        _switch(root / "previous", prior)
    elif (root / "previous").is_symlink():
        (root / "previous").unlink()
    if marker.is_symlink():
        marker.unlink()
    print(f"Restored {selected['source_commit']} on the retained PostgreSQL database")


def main() -> int:
    """Prepare, arm, or restore a rehearsed writable rollback release."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("guard", "prepare", "arm", "restore", "verify-staged-backup", "verify-backup"),
    )
    parser.add_argument("target", type=Path)
    parser.add_argument("tag")
    args = parser.parse_args()
    root = args.target.resolve(strict=True)
    primary = _release_path(root, args.tag)
    state = primary / ".compatible-rollback.json"
    if args.action == "guard":
        _guard_original(root, primary)
    elif args.action in ("verify-staged-backup", "verify-backup"):
        current = (root / "current").resolve(strict=True)
        if (current == primary) != (args.action == "verify-backup"):
            raise ValueError("Pre-deploy backup belongs to another release")
        print(f"backup={_verify_predeploy_backup(root, args.tag)}")
    elif args.action == "prepare":
        print(json.dumps(_prepare(root, primary, state)))
    else:
        _recover(root, primary, state, arm=args.action == "arm")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
