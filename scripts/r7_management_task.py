#!/usr/bin/python3 -I
"""Root-owned, one-shot R7 release entry point. This never runs a web stack."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

ROOT = Path("/opt/agomtradepro-r7")
DOCKER = "/usr/bin/docker"
NETWORK = "agomtradepro_default"
HUMAN = ("review", "approve", "inspect", "register")
COMMAND = ["-B", "/opt/r7/manage.py", "register_r7_sample_policy"]


def _require(value: object) -> None:
    if not value:
        raise ValueError("R7 release or argument mismatch")


def verify_file(path: Path, digest: str, *, owner: int = 0) -> None:
    """Reject mutable, redirected, missing or mismatched release inputs."""
    info = path.lstat()
    _require(path.is_file() and not path.is_symlink() and info.st_uid == owner)
    _require(not info.st_mode & 0o222 and info.st_nlink == 1)
    _require(hashlib.sha256(path.read_bytes()).hexdigest() == digest)


def human_args(mode: str, identifier: str, username: str, digest: str, confirmed: str) -> list[str]:
    """Allow only the four human actions and require explicit confirmation on writes."""
    _require(mode in HUMAN and str(UUID(identifier)) == identifier and username.strip())
    _require(re.fullmatch("[a-f0-9]{64}", digest))
    args = ["--username=" + username, "--" + mode, identifier]
    if mode in ("approve", "register"):
        _require(confirmed == digest)
        args += ["--confirm", confirmed]
    else:
        _require(not confirmed)
    return args


def socket_url(url: str) -> str:
    """Keep the scoped database login but force libpq to use the private Unix socket."""
    target = urlsplit(url)
    _require(target.scheme in ("postgres", "postgresql"))
    _require(target.username == "agomtradepro_runtime" and target.hostname == "postgres")
    _require(target.port == 5432 and not target.query and not target.fragment)
    _require(re.fullmatch(r"/[A-Za-z0-9_]+", target.path))
    return target.scheme + "://" + target.netloc.rsplit("@", 1)[0] + "@" + target.path


def delegation_mount(stage: Path, info: dict[str, Any]) -> list[str]:
    """Mount the sealed instruction only for the delegated transaction."""
    digest = info.get("delegation")
    _require(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest))
    path = stage / "delegation.json"
    verify_file(path, str(digest))
    return ["--mount", f"type=bind,src={path},dst=/run/agomtradepro/r7-delegation.json,readonly"]


def container_args(stage: Path, db: Path, cache: Path) -> list[str]:
    """Use private sockets, read-only inputs and a bounded disposable command process."""
    return [
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--log-driver=none",
        "--memory=560m",
        "--memory-swap=560m",
        "--cpus=0.50",
        "--pids-limit=48",
        "--no-healthcheck",
        "--user=1000:1000",
        "--workdir=/opt/r7",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=72m,mode=1777",
        "--tmpfs",
        "/opt/r7/logs:rw,nosuid,nodev,noexec,size=8m,uid=1000,gid=1000",
        "--tmpfs",
        "/app:ro,nosuid,nodev,noexec,size=1m",
        "--mount",
        f"type=bind,src={stage}/selection.json,dst=/run/agomtradepro/r7-selection.json,readonly",
        "--mount",
        f"type=bind,src={db},dst=/run/r7-db,readonly",
        "--mount",
        f"type=bind,src={cache},dst=/run/r7-cache,readonly",
    ]


def _docker(*args: str) -> str:
    return subprocess.check_output([DOCKER, *args], text=True, timeout=25).strip()


def _inspect(kind: str, name: str) -> dict[str, Any]:
    data = json.loads(_docker(kind, "inspect", name))
    _require(isinstance(data, list) and len(data) == 1)
    item = data[0]
    if not isinstance(item, dict):
        raise ValueError("invalid image or service")
    return item


def _active() -> tuple[Path, dict[str, Any]]:
    if sys.platform != "linux":
        raise OSError("The R7 release runner requires Linux")
    _require(os.geteuid() == 0 and ROOT.resolve() == ROOT)
    _require(ROOT.stat().st_uid == 0 and ROOT.stat().st_mode & 0o077 == 0)
    pointer = ROOT / "active"
    _require(pointer.is_file() and not pointer.is_symlink())
    version = pointer.read_text().strip()
    _require(re.fullmatch("[0-9a-f]{40}", version))
    stage = ROOT / version
    _require(not stage.is_symlink() and stage.stat().st_uid == 0)
    seal = stage / "release.json"
    _require(not seal.is_symlink() and seal.is_file() and not seal.stat().st_mode & 0o222)
    info = json.loads(seal.read_bytes())
    if not isinstance(info, dict) or info.get("candidate") != version:
        raise ValueError("invalid release")
    _require(info["scope"] == "r7-management-only")
    verify_file(Path(__file__), info["launcher"])
    _require(re.fullmatch("[a-f0-9]{64}", info["fingerprint"]))
    for name in (
        "selection.json",
        "pre.dump",
        "verified-runs.json",
        "rehearsal.json",
        "verified-publication.json",
    ):
        verify_file(stage / name, info["files"][name])
    required = {
        "RC Gate (Release Candidate)",
        "Publication PostgreSQL contracts",
        "Architecture Layer Guard",
        "Security Scan",
        "Consistency Check",
        "CI Fast Feedback",
    }
    runs = json.loads((stage / "verified-runs.json").read_bytes())
    _require(len(runs) == len(required) and {r["name"] for r in runs} == required)
    _require(all(r["head_sha"] == version and r["conclusion"] == "success" for r in runs))
    pub = json.loads((stage / "verified-publication.json").read_bytes())
    _require(pub["workflow"] in runs and pub["required_cases_present"] and pub["snapshot_matched"])
    rehearsal = json.loads((stage / "rehearsal.json").read_bytes())
    _require(rehearsal["sha"] == version and rehearsal["image"] == info["image"])
    _require(rehearsal["launcher"] == info["launcher"])
    _require(rehearsal["backup"] == info["files"]["pre.dump"])
    _require(
        all(
            rehearsal[k] is True
            for k in ("rollback", "backup_recovered", "replay", "proposal_verified")
        )
    )
    _require(re.fullmatch("sha256:[0-9a-f]{64}", info["image"]))
    app = _inspect("image", info["image"])
    labels = app["Config"]["Labels"]
    _require(labels["org.opencontainers.image.revision"] == version and app["Id"] == info["image"])
    _require(
        labels["org.agom.r7.scope"] == info["scope"]
        and labels["org.agom.r7.archive"] == info["archive"]
    )
    return stage, info


@contextmanager
def _database(ip: str) -> Iterator[Path]:
    """Give one disposable client a socket to the verified local PostgreSQL service only."""
    if sys.platform != "linux":
        raise OSError("The R7 release runner requires Linux")
    _require(ipaddress.IPv4Address(ip).is_private and not ipaddress.IPv4Address(ip).is_loopback)

    class DatabaseConnection(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            with socket.create_connection((ip, 5432), timeout=5) as pg:
                pg.settimeout(10)
                pair = [self.request, pg]
                while True:
                    ready, _, _ = select.select(pair, [], [], 180)
                    if not ready:
                        return
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        (pg if source is self.request else self.request).sendall(data)

    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        folder = Path(temp)
        folder.chmod(0o711)
        endpoint = folder / ".s.PGSQL.5432"
        with socketserver.ThreadingUnixStreamServer(str(endpoint), DatabaseConnection) as server:
            server.daemon_threads = True
            endpoint.chmod(0o666)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield folder
            finally:
                server.shutdown()
                thread.join()


@contextmanager
def _cache(folder: Path, image: str) -> Iterator[Path]:
    """Persist only the independent R7 lockout counters across short-lived commands."""
    _require(re.fullmatch("sha256:[0-9a-f]{64}", image))
    if sys.platform != "linux":
        raise OSError("The R7 release runner requires Linux")
    folder.mkdir(exist_ok=True, mode=0o700)
    _require(not folder.is_symlink() and folder.is_dir())
    os.chown(folder, 1000, 1000)
    cid = _docker(
        "run",
        "--rm",
        "-d",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=1000:1000",
        "--memory=64m",
        "--cpus=0.12",
        "--pids-limit=24",
        "--mount",
        f"type=bind,src={folder},dst=/data",
        "--entrypoint",
        "redis-server",
        image,
        "--port",
        "0",
        "--unixsocket",
        "/data/redis.sock",
        "--unixsocketperm",
        "700",
        "--dir",
        "/data",
        "--save",
        "",
        "--appendonly",
        "yes",
        "--appendfsync",
        "always",
    )
    try:
        for _ in range(100):
            if (folder / "redis.sock").is_socket():
                _require(
                    _docker("exec", cid, "redis-cli", "-s", "/data/redis.sock", "ping") == "PONG"
                )
                yield folder
                return
            time.sleep(0.1)
        raise RuntimeError("private cache unavailable")
    finally:
        _docker("stop", "--time", "8", cid)


def _settings(info: dict[str, Any]) -> tuple[dict[str, str], str]:
    web = _inspect("container", "agomtradepro-web-1")
    db = _inspect("container", "agomtradepro-postgres-1")
    _require(web["State"]["Running"] and db["State"]["Running"])
    _require(web["Image"] == info["web"] and db["Image"] == info["postgres"])
    _require(web["Config"]["Labels"]["org.opencontainers.image.revision"] == info["production"])
    _require(
        web["NetworkSettings"]["Networks"][NETWORK]["NetworkID"]
        == db["NetworkSettings"]["Networks"][NETWORK]["NetworkID"]
    )
    ip = db["NetworkSettings"]["Networks"][NETWORK]["IPAddress"]
    active = dict(item.split("=", 1) for item in web["Config"]["Env"])
    env = {key: active[key] for key in ("SECRET_KEY", "AGOMTRADEPRO_ENCRYPTION_KEY")}
    _require(all(env.values()))
    env.update(
        DATABASE_URL=socket_url(active["DATABASE_URL"]),
        PGHOST="/run/r7-db",
        PGPORT="5432",
        PGCONNECT_TIMEOUT="5",
        PGOPTIONS="-c lock_timeout=350 -c statement_timeout=4000 -c idle_in_transaction_session_timeout=6500",
        PGAPPNAME="agom-r7-management",
        REDIS_URL="unix:///run/r7-cache/redis.sock?db=0",
        DJANGO_SETTINGS_MODULE="core.settings.production",
        LOG_TO_FILE="false",
        ALLOWED_HOSTS="localhost",
    )
    return env, str(ip)


def main() -> int:
    """Run exactly one audited action. Withdrawal never rewrites any ledger entry."""
    if sys.platform != "linux":
        raise OSError("The R7 release runner requires Linux")
    import fcntl

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=(*HUMAN, "delegated-register", "prepare", "withdraw", "check")
    )
    parser.add_argument("identifier", nargs="?")
    opts = parser.parse_args()
    os.umask(0o077)
    _require(os.geteuid() == 0)
    with (ROOT / "operation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if opts.action == "withdraw":
            (ROOT / "active").rename(ROOT / "withdrawn")
            return 0
        stage, info = _active()
        env, ip = _settings(info)
        digest = info["fingerprint"]
        human = opts.action in HUMAN
        delegated = opts.action == "delegated-register"
        _require(bool(opts.identifier) == (human or delegated))
        mounts = []
        if delegated:
            _require(sys.stdin.isatty() and sys.stdout.isatty())
            mounts = delegation_mount(stage, info)
            proposal = json.loads((stage / "delegation.json").read_bytes())["proposal_id"]
            _require(str(UUID(opts.identifier)) == opts.identifier == proposal)
            username = input("Owner username: ").strip()
            _require(username and input("Reviewed fingerprint: ").strip() == digest)
            args = COMMAND + [
                "--delegated-register",
                proposal,
                "--username=" + username,
                "--confirm",
                digest,
            ]
        elif human:
            _require(sys.stdin.isatty() and sys.stdout.isatty())
            username = input("Risk Center username: ").strip()
            confirmed = (
                input("Reviewed fingerprint: ").strip()
                if opts.action in ("approve", "register")
                else ""
            )
            args = COMMAND + human_args(opts.action, opts.identifier, username, digest, confirmed)
        elif opts.action == "prepare":
            args = COMMAND + ["--prepare-review", "--confirm", digest]
        else:
            env["PGOPTIONS"] += " -c default_transaction_read_only=on"
            args = ["-B", "-c", CHECK]
        with _cache(ROOT / "lockout", info["redis"]) as cache, _database(ip) as db:
            cmd = [DOCKER, *container_args(stage, db, cache), *mounts]
            if human or delegated:
                cmd.append("-it")
            for key in env:
                cmd.extend(["--env", key])
            cmd.extend([info["image"], *args])
            result = subprocess.run(cmd, env={"PATH": "/usr/bin:/bin", **env}, check=False)
            _require(_settings(info)[1] == ip)
            return result.returncode


CHECK = """
import django, json
django.setup()
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from core.integration.r7_policy import get_r7_owner
with connection.cursor() as cursor:
    cursor.execute("select current_user, current_setting('transaction_read_only'), inet_server_addr() is not null")
    if cursor.fetchone() != ('agomtradepro_runtime', 'on', True):
        raise RuntimeError("R7 runtime mismatch")
    cursor.execute("select count(*) from risk_center_scenario_governance_audit where request_fingerprint=%s", (get_r7_owner().fingerprint,))
    count = cursor.fetchone()[0]
if settings.DEBUG or settings.AUTHENTICATION_BACKENDS != ['core.security.LockoutModelBackend']:
    raise RuntimeError("R7 login configuration mismatch")
cache.get("r7-probe")
print(json.dumps(dict(read_only=True, fingerprint=get_r7_owner().fingerprint, records=count)))
"""


if __name__ == "__main__":
    raise SystemExit(main())
