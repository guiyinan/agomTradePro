#!/usr/bin/env python3
"""
Upload a source bundle to a VPS, build the Docker image on the VPS, deploy it
in-place, optionally restore local SQLite, download a deployment report, and
clean up remote temporary files.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import importlib
import io
import ipaddress
import json
import os
import posixpath
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn, cast

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.observed_runtime_deploy_contract import (  # noqa: E402
    validate_observed_rollback_deploy_options as _validate_observed_rollback_deploy_options,
)

REMOTE_SOURCE_UPLOAD_DIR = "/tmp/agomtradepro-source-upload"
REMOTE_TEMP_ARTIFACT_MIN_AGE_SECONDS = 60 * 60
REMOTE_TEMP_ARTIFACT_MAX_RETAINED_PER_KIND = 2
REMOTE_TEMP_ARTIFACT_LOCK_NAME = ".agomtradepro-temp-artifacts.lock"
_PROMETHEUS_QUERY_AUTH_PREPARER = r'''from __future__ import annotations

import hmac
import os
import re
import stat
import sys
import tempfile
import warnings
from pathlib import Path
from typing import NoReturn


def _fail() -> NoReturn:
    raise SystemExit("MONITORING_QUERY_AUTH_INVALID: provision matching root-only query credentials before deployment")


def _check_private_metadata(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != 0 or info.st_nlink != 1:
        _fail()


def _private_values(path: Path, keys: set[str]) -> dict[str, str]:
    if not path.exists() and not path.is_symlink():
        _fail()
    _check_private_metadata(path.lstat())
    if path.stat().st_size > 8192:
        _fail()
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or key not in keys or key in values or not value:
            _fail()
        if key == "PROMETHEUS_QUERY_PASSWORD_HASH" and len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1]
        if not value or not value.isprintable():
            _fail()
        values[key] = value
    if set(values) != keys:
        _fail()
    return values


def _bcrypt(password: str, salt: str | None = None) -> str:
    # The supported VPS host Python supplies libcrypt bcrypt. Fail closed elsewhere.
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            import crypt
        result = crypt.crypt(password, salt or crypt.mksalt(crypt.METHOD_BLOWFISH, rounds=16384))
    except (ImportError, AttributeError, OSError, ValueError):
        _fail()
    if not result:
        _fail()
    return result


def _store(path: Path, contents: str) -> None:
    if path.exists() or path.is_symlink():
        _check_private_metadata(path.lstat())
        if path.read_text(encoding="utf-8") == contents:
            return
    descriptor, temporary = tempfile.mkstemp(prefix=".prometheus-query-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(contents)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def prepare_monitoring_auth(target: Path, release: Path, previous: Path | None, *, write: bool) -> None:
    """Validate persistent query identity, then stage only hash credentials for release and rollback."""
    client = _private_values(target / "prometheus-query-client.secret", {"PROMETHEUS_QUERY_USER", "PROMETHEUS_QUERY_PASSWORD"})
    user = client["PROMETHEUS_QUERY_USER"]
    password = client["PROMETHEUS_QUERY_PASSWORD"]
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", user) is None or user == "monitoring_disabled" or len(password) < 16 or len(password.encode("utf-8")) > 72:
        _fail()
    persistent = target / "prometheus-query.env"
    sources = [persistent]
    if previous is not None:
        sources.append(previous / "deploy/prometheus-query.env")
    sources.append(release / "deploy/prometheus-query.env")
    server_hash: str | None = None
    for source in sources:
        if not source.exists() and not source.is_symlink():
            continue
        server = _private_values(source, {"PROMETHEUS_QUERY_USER", "PROMETHEUS_QUERY_PASSWORD_HASH"})
        value = server["PROMETHEUS_QUERY_PASSWORD_HASH"]
        if server["PROMETHEUS_QUERY_USER"] != user or re.fullmatch(r"\$2[aby]\$(?:12|13|14|15|16)\$[./A-Za-z0-9]{53}", value) is None:
            _fail()
        if not hmac.compare_digest(_bcrypt(password, value), value):
            _fail()
        if server_hash is None:
            server_hash = value
    if server_hash is None:
        server_hash = _bcrypt(password)
        if re.fullmatch(r"\$2[aby]\$14\$[./A-Za-z0-9]{53}", server_hash) is None:
            _fail()
    if write:
        # Compose env_file single quotes keep bcrypt dollar signs literal.
        contents = f"PROMETHEUS_QUERY_USER={user}\nPROMETHEUS_QUERY_PASSWORD_HASH='{server_hash}'\n"
        for destination in sources:
            _store(destination, contents)


if __name__ == "__main__":
    try:
        prepare_monitoring_auth(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if sys.argv[3] else None, write=sys.argv[4] == "stage")
    except (OSError, UnicodeError, ValueError):
        _fail()
'''
_RUNTIME_SOURCE_PERMISSION_NORMALIZER = r"""normalize_runtime_source_permissions() {
  for runtime_directory in docker monitoring; do
    if [ ! -d "$runtime_directory" ]; then
      echo "[ERROR] runtime config directory is missing: $runtime_directory" >&2
      return 1
    fi
    chmod 0755 "$runtime_directory"
  done

  for runtime_config in \
    docker/docker-compose.vps.yml \
    docker/Caddyfile.template \
    docker/entrypoint.prod.sh \
    monitoring/prometheus.vps.yml \
    monitoring/alerts.yml; do
    if [ ! -f "$runtime_config" ]; then
      echo "[ERROR] runtime config file is missing: $runtime_config" >&2
      return 1
    fi
    chmod 0644 "$runtime_config"
  done

  if [ -f docker/Caddyfile ]; then
    chmod 0644 docker/Caddyfile
  fi
}
normalize_runtime_source_permissions
"""
_DOCKER_BUILD_PREFLIGHT = r"""docker_builder_preflight() {
  if [ "${DOCKER_BUILDER_MODE:-}" != "legacy" ] ||
     [ "${DOCKER_DAEMON_ENDPOINT:-}" != "unix:///var/run/docker.sock" ] ||
     [ -z "${DOCKER_MINIMUM_CLIENT_VERSION:-}" ] ||
     [ -z "${DOCKER_MAXIMUM_CLIENT_VERSION_EXCLUSIVE:-}" ] ||
     [ -z "${DOCKER_MINIMUM_SERVER_VERSION:-}" ] ||
     [ -z "${DOCKER_KNOWN_VULNERABLE_SERVER_VERSIONS:-}" ] ||
     [ -n "${DOCKER_HOST:-}" ] || [ -n "${DOCKER_CONTEXT:-}" ]; then
    echo "[ERROR] REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED" >&2
    return 1
  fi

  DOCKER_CONTEXT_NAME="$(docker context show 2>/dev/null || true)"
  if [ "$DOCKER_CONTEXT_NAME" != "default" ]; then
    echo "[ERROR] REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED" >&2
    return 1
  fi
  DOCKER_CONTEXT_ENDPOINT="$(docker context inspect default --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
  if [ "$DOCKER_CONTEXT_ENDPOINT" != "$DOCKER_DAEMON_ENDPOINT" ]; then
    echo "[ERROR] REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED" >&2
    return 1
  fi

  DOCKER_CLIENT_VERSION="$(docker --context default version --format '{{.Client.Version}}' 2>/dev/null || true)"
  DOCKER_SERVER_VERSION="$(docker --context default version --format '{{.Server.Version}}' 2>/dev/null || true)"
  if ! python3 - "$DOCKER_CLIENT_VERSION" "$DOCKER_SERVER_VERSION" \
    "$DOCKER_MINIMUM_CLIENT_VERSION" "$DOCKER_MAXIMUM_CLIENT_VERSION_EXCLUSIVE" \
    "$DOCKER_MINIMUM_SERVER_VERSION" "$DOCKER_KNOWN_VULNERABLE_SERVER_VERSIONS" <<'PY'
import re
import sys

def parse_version(value):
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)", value)
    return tuple(int(part) for part in match.groups()) if match else None

client, server, minimum_client, maximum_client, minimum_server = (
    parse_version(value) for value in sys.argv[1:6]
)
vulnerable = tuple(filter(None, sys.argv[6].split(",")))
if (
    client is None
    or server is None
    or minimum_client is None
    or maximum_client is None
    or minimum_server is None
    or not minimum_client <= client < maximum_client
    or server < minimum_server
    or sys.argv[2] in vulnerable
):
    raise SystemExit(1)
PY
  then
    echo "[ERROR] REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED" >&2
    return 1
  fi

  export DOCKER_CLIENT_VERSION DOCKER_SERVER_VERSION
  echo "[INFO] Docker builder preflight passed"
}
docker_builder_preflight
docker_target() { docker --context default "$@"; }
"""


_DOCKER_ENGINE_PREFLIGHT = r"""docker_engine_preflight() {
  if [ "${DOCKER_DAEMON_ENDPOINT:-}" != "unix:///var/run/docker.sock" ] ||
     [ -z "${DOCKER_MINIMUM_SERVER_VERSION:-}" ] ||
     [ -z "${DOCKER_KNOWN_VULNERABLE_SERVER_VERSIONS:-}" ] ||
     [ -n "${DOCKER_HOST:-}" ] || [ -n "${DOCKER_CONTEXT:-}" ]; then
    echo "[ERROR] REHEARSAL_DOCKER_ENGINE_PREFLIGHT_FAILED" >&2
    return 1
  fi

  DOCKER_CONTEXT_NAME="$(docker context show 2>/dev/null || true)"
  if [ "$DOCKER_CONTEXT_NAME" != "default" ]; then
    echo "[ERROR] REHEARSAL_DOCKER_ENGINE_PREFLIGHT_FAILED" >&2
    return 1
  fi
  DOCKER_CONTEXT_ENDPOINT="$(docker context inspect default --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
  if [ "$DOCKER_CONTEXT_ENDPOINT" != "$DOCKER_DAEMON_ENDPOINT" ]; then
    echo "[ERROR] REHEARSAL_DOCKER_ENGINE_PREFLIGHT_FAILED" >&2
    return 1
  fi

  DOCKER_SERVER_VERSION="$(docker --context default version --format '{{.Server.Version}}' 2>/dev/null || true)"
  if ! python3 - "$DOCKER_SERVER_VERSION" "$DOCKER_MINIMUM_SERVER_VERSION" \
    "$DOCKER_KNOWN_VULNERABLE_SERVER_VERSIONS" <<'PY'
import re
import sys

def parse_version(value):
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)", value)
    return tuple(int(part) for part in match.groups()) if match else None

server, minimum_server = (parse_version(value) for value in sys.argv[1:3])
vulnerable = tuple(filter(None, sys.argv[3].split(",")))
if server is None or minimum_server is None or server < minimum_server or sys.argv[1] in vulnerable:
    raise SystemExit(1)
PY
  then
    echo "[ERROR] REHEARSAL_DOCKER_ENGINE_PREFLIGHT_FAILED" >&2
    return 1
  fi

  export DOCKER_SERVER_VERSION
  echo "[INFO] Docker Engine preflight passed"
}
docker_engine_preflight
"""


def _docker_build_policy_environment(policy: DockerBuildPolicy) -> dict[str, str]:
    """Return validated, non-secret Docker policy values for the remote build shell."""

    return {
        "DOCKER_BUILDER_MODE": policy.builder_mode,
        "DOCKER_DAEMON_ENDPOINT": policy.daemon_endpoint,
        "DOCKER_MINIMUM_CLIENT_VERSION": policy.minimum_client_version,
        "DOCKER_MAXIMUM_CLIENT_VERSION_EXCLUSIVE": policy.maximum_client_version_exclusive,
        "DOCKER_MINIMUM_SERVER_VERSION": policy.minimum_server_version,
        "DOCKER_KNOWN_VULNERABLE_SERVER_VERSIONS": ",".join(
            policy.known_vulnerable_server_versions
        ),
    }


def _docker_engine_policy_environment(policy: DockerBuildPolicy) -> dict[str, str]:
    """Return the governed daemon target and server-version checks for deployment."""

    return {
        "DOCKER_DAEMON_ENDPOINT": policy.daemon_endpoint,
        "DOCKER_MINIMUM_SERVER_VERSION": policy.minimum_server_version,
        "DOCKER_KNOWN_VULNERABLE_SERVER_VERSIONS": ",".join(
            policy.known_vulnerable_server_versions
        ),
    }


def _remote_build_report_path(release_tag: str, attempt_id: str) -> str:
    """Return a unique, path-safe temporary report name for one build attempt."""
    if re.fullmatch(r"[0-9]{14}", release_tag) is None:
        raise ValueError("release tag is invalid")
    if re.fullmatch(r"[0-9a-f]{32}", attempt_id) is None:
        raise ValueError("build attempt identity is invalid")
    return f"/tmp/agomtradepro-build-report-{release_tag}-{attempt_id}.json"


def _local_build_report_path(report_dir: Path, release_tag: str, attempt_id: str) -> Path:
    """Return a unique, path-safe local report name for one build attempt."""
    _remote_build_report_path(release_tag, attempt_id)
    return report_dir / f"remote-build-report-{release_tag}-{attempt_id}.json"


def _download_observed_deploy_report(
    ssh: Any,
    *,
    output: str,
    report_dir: Path,
    release_tag: str,
    attempt_id: str,
    candidate_sha: str,
    image_id: str,
    rehearsal_sha256: str,
    baseline_sha256: str,
    compatibility_sha256: str,
    remote_exit_code: int,
) -> Path:
    """Retrieve and bind the observed result even when remote deployment failed.

    Raw Docker/DB output is never included. A partial result remains a failure;
    downloading its receipt cannot convert a retired legacy baseline to rollback.
    ``ssh`` is the dynamic Paramiko transport boundary.
    """
    _remote_build_report_path(release_tag, attempt_id)
    paths = [
        line.partition("=")[2].strip()
        for line in output.splitlines()
        if line.startswith("OBSERVED_REPORT_PATH=")
    ]
    if (
        len(paths) != 1
        or re.fullmatch(
            rf"/tmp/agomtradepro-observed-deploy-{re.escape(release_tag)}-{re.escape(attempt_id)}\.json",
            paths[0],
        )
        is None
    ):
        raise ValueError("OBSERVED_DEPLOY_REPORT_PATH_INVALID")
    remote = paths[0]
    sftp = ssh.open_sftp()
    try:
        metadata = sftp.lstat(remote)
        if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= 65536:
            raise ValueError("OBSERVED_DEPLOY_REPORT_FILE_INVALID")
        with sftp.open(remote, "rb") as stream:
            raw: bytes = stream.read(65537)
    finally:
        sftp.close()
    if type(raw) is not bytes or len(raw) > 65536:
        raise ValueError("OBSERVED_DEPLOY_REPORT_FILE_INVALID")
    payload: object = json.loads(raw)
    if not isinstance(payload, dict) or any(
        payload.get(key) != value
        for key, value in {
            "schema": "legacy-observed-deploy-result.v2",
            "release_tag": release_tag,
            "attempt_id": attempt_id,
            "candidate_sha": candidate_sha,
            "image_id": image_id,
            "release_rehearsal_sha256": rehearsal_sha256,
            "baseline_sha256": baseline_sha256,
            "compatibility_sha256": compatibility_sha256,
        }.items()
    ):
        raise ValueError("OBSERVED_DEPLOY_REPORT_IDENTITY_MISMATCH")
    outcome = payload.get("outcome")
    if outcome not in {
        "deployed",
        "failed_preflight",
        "failed_restored",
        "restore_unverified",
        "partial",
    }:
        raise ValueError("OBSERVED_DEPLOY_REPORT_OUTCOME_INVALID")
    if (remote_exit_code == 0) != (outcome == "deployed"):
        raise ValueError("OBSERVED_DEPLOY_REPORT_EXIT_MISMATCH")
    if (
        type(payload.get("baseline_retired")) is not bool
        or type(payload.get("forward_recovery_required")) is not bool
    ):
        raise ValueError("OBSERVED_DEPLOY_REPORT_RETIREMENT_INVALID")
    committed = (
        payload["baseline_retired"]
        if outcome == "restore_unverified"
        else outcome in {"deployed", "partial"}
    )
    if outcome == "restore_unverified" and committed and payload.get("phase") != "phase_b":
        raise ValueError("OBSERVED_DEPLOY_REPORT_RETIREMENT_INVALID")
    if (
        type(payload.get("migration_started")) is not bool
        or type(payload.get("legacy_schema_verified")) is not bool
    ):
        raise ValueError("OBSERVED_DEPLOY_REPORT_MIGRATION_STATE_INVALID")
    if outcome == "deployed" and (
        payload["migration_started"] is not True
        or payload["legacy_schema_verified"] is not True
        or payload.get("ownjobs_quiesced") is not True
        or payload.get("phase") != "phase_b"
    ):
        raise ValueError("OBSERVED_DEPLOY_REPORT_COMPLETION_INVALID")
    partial_schema = payload["migration_started"] and not payload["legacy_schema_verified"]
    expected_forward = outcome != "deployed" and (committed or partial_schema)
    if (
        payload["baseline_retired"] is not committed
        or payload["forward_recovery_required"] is not expected_forward
    ):
        raise ValueError("OBSERVED_DEPLOY_REPORT_RETIREMENT_INVALID")
    retired_at = payload.get("baseline_retired_at")
    if committed:
        if not isinstance(retired_at, str):
            raise ValueError("OBSERVED_DEPLOY_REPORT_RETIREMENT_INVALID")
        try:
            retired_time = datetime.fromisoformat(retired_at.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("OBSERVED_DEPLOY_REPORT_RETIREMENT_INVALID") from None
        if retired_time.tzinfo is None or retired_time.utcoffset() != timedelta(0):
            raise ValueError("OBSERVED_DEPLOY_REPORT_RETIREMENT_INVALID")
    elif retired_at is not None:
        raise ValueError("OBSERVED_DEPLOY_REPORT_RETIREMENT_INVALID")
    for field in (
        "phase_b_migration_started",
        "full_schema_verified",
        "readonly_override_retained",
    ):
        if type(payload.get(field)) is not bool:
            raise ValueError("OBSERVED_DEPLOY_REPORT_FULL_SCHEMA_INVALID")
    phase_b_started = payload["phase_b_migration_started"]
    schema_verified = payload["full_schema_verified"]
    readonly_retained = payload["readonly_override_retained"]
    if (
        (phase_b_started and not committed)
        or (schema_verified and not (committed and phase_b_started))
        or (outcome == "deployed" and not schema_verified)
        or (readonly_retained and (not committed or schema_verified))
        or (outcome == "partial" and not schema_verified and not readonly_retained)
    ):
        raise ValueError("OBSERVED_DEPLOY_REPORT_FULL_SCHEMA_INVALID")
    overlay_path = payload.get("readonly_override_path")
    if not isinstance(overlay_path, str) or (
        re.fullmatch(r"/opt/agomtradepro/\.observed-phase-a-[0-9a-f]{32}\.yml", overlay_path)
        is None
        if readonly_retained
        else overlay_path != ""
    ):
        raise ValueError("OBSERVED_DEPLOY_REPORT_READONLY_OVERLAY_INVALID")
    report_dir.mkdir(parents=True, exist_ok=True)
    destination = report_dir / Path(remote).name
    with destination.open("xb") as stream:
        stream.write(raw)
    return destination


if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

_rehearsal_module = importlib.import_module("scripts.run_release_rehearsal")
RehearsalBlocked = _rehearsal_module.RehearsalBlocked
from shared.release_rehearsal_stage_environment import (
    DockerBuildPolicy,
    load_docker_build_policy,
)

verify_evidence_handoff_receipt = cast(
    Callable[[Path], dict[str, object]],
    _rehearsal_module.verify_evidence_handoff_receipt,
)
_validator_module = importlib.import_module("scripts.validate_release_rehearsal")
validate_release_rehearsal = cast(
    Callable[..., dict[str, object]],
    _validator_module.validate_release_rehearsal,
)


def _info(msg: str) -> None:
    print(f"[INFO] {msg}", flush=True)


def _warn(msg: str) -> None:
    print(f"[WARN] {msg}", file=sys.stderr, flush=True)


def _die(msg: str, code: int = 1) -> NoReturn:
    print(f"[ERROR] {msg}", file=sys.stderr, flush=True)
    raise SystemExit(code)


_REMOTE_TEMP_ARTIFACT_PRUNER = r"""
import errno
import os
import re
import shutil
import stat
import sys
import time
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

root = Path(sys.argv[1])
expected_root = Path(sys.argv[2])
current_tag = sys.argv[3]
minimum_age_seconds = int(sys.argv[4])
max_retained_per_kind = int(sys.argv[5])
lock_name = sys.argv[6]
tag_pattern = re.compile(r"[0-9]{14}")
artifact_patterns = (
    ("source bundle", re.compile(r"agomtradepro-source-deploy-([0-9]{14})\.tar\.gz"), "file"),
    ("image archive", re.compile(r"agomtradepro-web-([0-9]{14})\.tar"), "file"),
    ("build tree", re.compile(r"build-([0-9]{14})"), "directory"),
)

try:
    root_stat = root.lstat()
    expected_root_resolved = expected_root.resolve(strict=True)
    root_resolved = root.resolve(strict=True)
except OSError:
    raise SystemExit(0)
if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
    raise SystemExit(0)
if root_resolved != expected_root_resolved:
    raise SystemExit(0)


def lock_directory() -> int:
    # Hold the shared marker/pruner lock until this process exits.
    lock_path = root / lock_name
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    lock_fd = os.open(lock_path, flags, 0o600)
    lock_stat = os.fstat(lock_fd)
    path_stat = lock_path.lstat()
    if (
        not stat.S_ISREG(lock_stat.st_mode)
        or lock_stat.st_nlink != 1
        or stat.S_ISLNK(path_stat.st_mode)
        or (lock_stat.st_dev, lock_stat.st_ino) != (path_stat.st_dev, path_stat.st_ino)
    ):
        os.close(lock_fd)
        raise OSError("unsafe artifact lock")
    if fcntl is not None:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
    elif msvcrt is not None:
        if lock_stat.st_size == 0:
            os.write(lock_fd, b"\0")
        os.lseek(lock_fd, 0, os.SEEK_SET)
        msvcrt.locking(lock_fd, msvcrt.LK_LOCK, 1)
    else:
        os.close(lock_fd)
        raise OSError("artifact locking is unavailable")
    return lock_fd


def marker_is_active(tag: str) -> bool:
    # Preserve live or unverifiable markers; remove only dead PIDs.
    marker = root / f".agomtradepro-build-active-{tag}"
    try:
        marker_stat = marker.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(marker_stat.st_mode) or not stat.S_ISREG(marker_stat.st_mode):
        return True
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        marker_fd = os.open(marker, flags)
        try:
            opened_stat = os.fstat(marker_fd)
            if (
                not stat.S_ISREG(opened_stat.st_mode)
                or (opened_stat.st_dev, opened_stat.st_ino)
                != (marker_stat.st_dev, marker_stat.st_ino)
            ):
                return True
            marker_text = os.read(marker_fd, 129).decode("ascii").strip()
        finally:
            os.close(marker_fd)
        if len(marker_text) > 128 or re.fullmatch(r"[1-9][0-9]*", marker_text) is None:
            return True
        pid = int(marker_text)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            marker.unlink()
            return False
        except OSError as exc:
            if exc.errno == errno.ESRCH:
                marker.unlink()
                return False
            return True
        return True
    except (OSError, UnicodeError, ValueError):
        return True


try:
    artifact_lock_fd = lock_directory()
except OSError:
    raise SystemExit(0)

now = time.time()
candidates = {kind: [] for kind, _pattern, _expected_type in artifact_patterns}
for child in root.iterdir():
    if child.is_symlink():
        continue
    matched = None
    for kind, pattern, expected_type in artifact_patterns:
        match = pattern.fullmatch(child.name)
        if match is not None:
            matched = (kind, expected_type, match.group(1))
            break
    if matched is None:
        continue
    kind, expected_type, tag = matched
    if tag_pattern.fullmatch(tag) is None or tag == current_tag:
        continue
    if marker_is_active(tag):
        continue
    try:
        item_stat = child.lstat()
    except OSError:
        continue
    if expected_type == "file" and not stat.S_ISREG(item_stat.st_mode):
        continue
    if expected_type == "directory" and not stat.S_ISDIR(item_stat.st_mode):
        continue
    if now - item_stat.st_mtime < minimum_age_seconds:
        continue
    candidates[kind].append((item_stat.st_mtime, child.name, child))

for kind, _pattern, expected_type in artifact_patterns:
    stale_items = sorted(candidates[kind], key=lambda item: (item[0], item[1]))
    remove_count = max(0, len(stale_items) - max_retained_per_kind)
    for _modified_at, name, child in stale_items[:remove_count]:
        try:
            if child.parent.resolve(strict=True) != root_resolved or child.is_symlink():
                continue
            if expected_type == "directory":
                shutil.rmtree(child)
            else:
                child.unlink()
            print(f"[INFO] Pruned stale source-upload {kind}: {name}")
        except OSError as exc:
            print(f"[WARN] Could not prune stale source-upload artifact {name}: {exc}", file=sys.stderr)
os.close(artifact_lock_fd)
"""


_REMOTE_ACTIVE_BUILD_MARKER_HELPER = r"""
import errno
import os
import re
import stat
import sys
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

root = Path(sys.argv[1])
operation = sys.argv[2]
tag = sys.argv[3]
pid_text = sys.argv[4]
lock_name = sys.argv[5]
if operation not in {"claim", "release"} or re.fullmatch(r"[0-9]{14}", tag) is None:
    raise SystemExit("REHEARSAL_BUILD_MARKER_INPUT_INVALID")
if re.fullmatch(r"[1-9][0-9]*", pid_text) is None:
    raise SystemExit("REHEARSAL_BUILD_MARKER_INPUT_INVALID")
pid = int(pid_text)
try:
    root_stat = root.lstat()
except OSError as exc:
    raise SystemExit("REHEARSAL_BUILD_MARKER_DIRECTORY_INVALID") from exc
if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
    raise SystemExit("REHEARSAL_BUILD_MARKER_DIRECTORY_INVALID")
lock_path = root / lock_name
marker_path = root / f".agomtradepro-build-active-{tag}"
flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
try:
    lock_fd = os.open(lock_path, flags, 0o600)
except OSError as exc:
    raise SystemExit("REHEARSAL_BUILD_MARKER_LOCK_FAILED") from exc
lock_stat = os.fstat(lock_fd)
try:
    path_stat = lock_path.lstat()
except OSError as exc:
    os.close(lock_fd)
    raise SystemExit("REHEARSAL_BUILD_MARKER_LOCK_FAILED") from exc
if (
    not stat.S_ISREG(lock_stat.st_mode)
    or lock_stat.st_nlink != 1
    or stat.S_ISLNK(path_stat.st_mode)
    or (lock_stat.st_dev, lock_stat.st_ino) != (path_stat.st_dev, path_stat.st_ino)
):
    os.close(lock_fd)
    raise SystemExit("REHEARSAL_BUILD_MARKER_LOCK_FAILED")
try:
    if fcntl is not None:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
    elif msvcrt is not None:
        if lock_stat.st_size == 0:
            os.write(lock_fd, b"\0")
        os.lseek(lock_fd, 0, os.SEEK_SET)
        msvcrt.locking(lock_fd, msvcrt.LK_LOCK, 1)
    else:
        raise OSError("marker locking is unavailable")
except OSError as exc:
    os.close(lock_fd)
    raise SystemExit("REHEARSAL_BUILD_MARKER_LOCK_FAILED") from exc

def read_marker() -> str | None:
    # Read one owned regular marker without following a symlink.
    try:
        marker_stat = marker_path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(marker_stat.st_mode) or not stat.S_ISREG(marker_stat.st_mode):
        raise SystemExit("REHEARSAL_BUILD_MARKER_INVALID")
    marker_fd = os.open(
        marker_path,
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
    )
    try:
        opened_stat = os.fstat(marker_fd)
        if (
            not stat.S_ISREG(opened_stat.st_mode)
            or opened_stat.st_nlink != 1
            or (opened_stat.st_dev, opened_stat.st_ino)
            != (marker_stat.st_dev, marker_stat.st_ino)
        ):
            raise SystemExit("REHEARSAL_BUILD_MARKER_INVALID")
        text = os.read(marker_fd, 129).decode("ascii").strip()
    finally:
        os.close(marker_fd)
    if len(text) > 128 or re.fullmatch(r"[1-9][0-9]*", text) is None:
        raise SystemExit("REHEARSAL_BUILD_MARKER_INVALID")
    return text


try:
    existing_pid_text = read_marker()
    if operation == "claim":
        if existing_pid_text is not None:
            existing_pid = int(existing_pid_text)
            try:
                os.kill(existing_pid, 0)
            except ProcessLookupError:
                marker_path.unlink()
            except OSError as exc:
                if exc.errno == errno.ESRCH:
                    marker_path.unlink()
                else:
                    raise SystemExit(
                        "[ERROR] REHEARSAL_BUILD_TAG_ALREADY_ACTIVE: active build marker is present"
                    ) from exc
            else:
                raise SystemExit(
                    "[ERROR] REHEARSAL_BUILD_TAG_ALREADY_ACTIVE: active build marker is present"
                )
        marker_fd = os.open(
            marker_path,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0),
            0o600,
        )
        try:
            os.write(marker_fd, f"{pid}\n".encode("ascii"))
            os.fsync(marker_fd)
        finally:
            os.close(marker_fd)
    elif existing_pid_text == pid_text:
        marker_path.unlink()
finally:
    os.close(lock_fd)
"""


def _build_remote_temp_artifact_cleanup_command(remote_dir: str, current_tag: str) -> str | None:
    """Build a bounded cleaner command only for the dedicated source-upload directory."""
    if remote_dir != REMOTE_SOURCE_UPLOAD_DIR:
        return None
    if re.fullmatch(r"[0-9]{14}", current_tag) is None:
        return None
    arguments = (
        remote_dir,
        REMOTE_SOURCE_UPLOAD_DIR,
        current_tag,
        str(REMOTE_TEMP_ARTIFACT_MIN_AGE_SECONDS),
        str(REMOTE_TEMP_ARTIFACT_MAX_RETAINED_PER_KIND),
        REMOTE_TEMP_ARTIFACT_LOCK_NAME,
    )
    return (
        "python3 -c "
        + shlex.quote(_REMOTE_TEMP_ARTIFACT_PRUNER)
        + " "
        + " ".join(shlex.quote(argument) for argument in arguments)
    )


def _build_remote_active_build_marker_command(
    remote_base: str, *, operation: str, release_tag: str, pid: str
) -> str:
    """Build a shell-safe, lock-serialized remote build-marker operation."""
    arguments = (
        remote_base,
        operation,
        release_tag,
        pid,
        REMOTE_TEMP_ARTIFACT_LOCK_NAME,
    )
    return (
        "python3 -c "
        + shlex.quote(_REMOTE_ACTIVE_BUILD_MARKER_HELPER)
        + " "
        + " ".join(shlex.quote(argument) for argument in arguments)
    )


def _prompt(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default not in (None, "") else ""
    value = input(f"{prompt}{suffix}: ").strip()
    if not value and default is not None:
        return default
    return value


def _prompt_bool(prompt: str, default: bool) -> bool:
    default_text = "Y/n" if default else "y/N"
    raw = input(f"{prompt} ({default_text}): ").strip().lower()
    if not raw:
        return default
    return raw in {"y", "yes", "1", "true"}


def _optional_env_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        _die(f"{name} must be an integer, got {raw!r}. Error: {exc}")


def _normalize_domain(value: str) -> str:
    """Return a canonical DNS hostname and reject unsafe Caddy site addresses."""

    candidate = value.strip().rstrip(".")
    if not candidate:
        return ""
    if "://" in candidate or any(separator in candidate for separator in ("/", "\\", ":")):
        raise ValueError("DOMAIN must be a DNS hostname without a scheme, path, or port")
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        pass
    else:
        raise ValueError("DOMAIN must be a DNS hostname, not a bare IP address")

    try:
        ascii_domain = candidate.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("DOMAIN is not a valid DNS hostname") from exc
    if len(ascii_domain) > 253:
        raise ValueError("DOMAIN exceeds the 253-character DNS limit")
    labels = ascii_domain.split(".")
    if len(labels) < 2 or any(
        not label
        or len(label) > 63
        or label.startswith("-")
        or label.endswith("-")
        or re.fullmatch(r"[a-z0-9-]+", label) is None
        for label in labels
    ):
        raise ValueError("DOMAIN must be a valid fully qualified DNS hostname")
    return ascii_domain


def _normalize_source_commit(value: str) -> str:
    """Return an exact Git SHA-1 identity or reject the deployment source."""

    candidate = value.strip()
    if re.fullmatch(r"[0-9a-f]{40}", candidate) is None:
        raise ValueError("SOURCE_COMMIT must be an exact lowercase 40-hex Git commit")
    return candidate


def _deployment_sdk_environment(*, preserve_serving: bool) -> dict[str, str]:
    """Select SDK settings for SSH export when provisioning an unbound deployment."""
    if preserve_serving:
        return {}
    return {
        key: os.environ.get(key, "").strip()
        for key in (
            "AGOMTRADEPRO_BASE_URL",
            "AGOMTRADEPRO_API_TOKEN",
            "AGOMTRADEPRO_USERNAME",
            "AGOMTRADEPRO_PASSWORD",
        )
    }


def _validate_prebuilt_deployment_inputs(
    *,
    deploy_after_build: bool,
    release_tag: str,
    image_id: str,
    rehearsal_sha256: str,
    rehearsal_receipt: str,
) -> bool:
    """Require exact rehearsed-image identity before any deploy-capable remote work."""
    values_present = bool(release_tag or image_id or rehearsal_sha256 or rehearsal_receipt)
    complete = (
        re.fullmatch(r"[0-9]{14}", release_tag) is not None
        and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is not None
        and re.fullmatch(r"[0-9a-f]{64}", rehearsal_sha256) is not None
        and bool(rehearsal_receipt)
    )
    if deploy_after_build and not complete:
        raise ValueError(
            "Deploy-capable runs require an exact prebuilt release tag, image ID and rehearsal digest"
        )
    if not deploy_after_build and values_present:
        raise ValueError("Prebuilt rehearsal identity is only valid for a deploy-capable run")
    return complete


def _validate_prebuilt_rehearsal_receipt(
    *,
    receipt_path: Path,
    release_tag: str,
    image_id: str,
    rehearsal_sha256: str,
    profile: str = "full-market",
    batch_scope_sha256: str | None = None,
    deployment_max_age_hours: float = 24.0,
    checked_at: datetime | None = None,
) -> datetime:
    """Bind the validated evidence graph to this deployment and return its deadline."""
    try:
        receipt = verify_evidence_handoff_receipt(receipt_path)
    except (OSError, RehearsalBlocked, TypeError, ValueError) as exc:
        raise ValueError("Release rehearsal receipt or bundle validation failed") from exc
    if (
        receipt.get("release_tag") != release_tag
        or receipt.get("candidate_image_id") != image_id
        or receipt.get("manifest_sha256") != rehearsal_sha256
    ):
        raise ValueError("Release rehearsal receipt identity does not match deployment inputs")
    receipt_hours = receipt.get("max_age_hours")
    # Check both limits before narrowing so min() cannot hide invalid values.
    upper_bound = 24 if profile == "first-financial-batch" else 168
    if (
        not isinstance(receipt_hours, (int, float))
        or isinstance(receipt_hours, bool)
        or not 0 < receipt_hours <= upper_bound
        or isinstance(deployment_max_age_hours, bool)
        or not 0.25 <= deployment_max_age_hours <= upper_bound
    ):
        raise ValueError("Invalid rehearsal evidence age limit")
    settings_raw_digest = receipt.get("provider_settings_raw_file_sha256")
    settings_canonical_digest = receipt.get("provider_settings_canonical_payload_sha256")
    if (
        not isinstance(settings_raw_digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", settings_raw_digest) is None
        or not isinstance(settings_canonical_digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", settings_canonical_digest) is None
    ):
        raise ValueError("Release rehearsal receipt policy settings identity is invalid")
    try:
        bundle_dir = Path(cast(str, receipt["bundle_dir"]))
        result = validate_release_rehearsal(
            manifest_path=bundle_dir / "release-rehearsal-manifest.json",
            expected_candidate=cast(str, receipt["candidate_sha"]),
            expected_target_date=cast(str, receipt["target_trade_date"]),
            expected_universe_sha256=cast(str, receipt["universe_sha256"]),
            expected_provider_identities_sha256=cast(str, receipt["provider_identities_sha256"]),
            expected_provider_settings_raw_file_sha256=settings_raw_digest,
            expected_provider_settings_canonical_payload_sha256=settings_canonical_digest,
            expected_candidate_image_id=image_id,
            expected_github_repository=cast(str, receipt["github_repository"]),
            expected_github_run_id=cast(int, receipt["github_run_id"]),
            max_age_hours=min(deployment_max_age_hours, receipt_hours),
            now=checked_at,
            profile=profile,
            expected_batch_scope_sha256=batch_scope_sha256,
        )
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise ValueError("Independent release rehearsal validation failed") from exc
    expected_capabilities = receipt.get("capabilities")
    if result.get("outcome") != "success" and not (
        result.get("outcome") == "partial"
        and result.get("capabilities") == {"market_refresh": True, "financial_refresh": False}
        and expected_capabilities == result.get("capabilities")
    ):
        raise ValueError("Independent release rehearsal validation failed")

    raw_deadline = result.get("valid_until")
    if not isinstance(raw_deadline, str):
        raise ValueError("Missing release evidence deadline")
    try:
        deadline = datetime.fromisoformat(raw_deadline)
    except ValueError as exc:
        raise ValueError("Invalid release evidence deadline") from exc
    if deadline.utcoffset() is None:
        raise ValueError("Release evidence deadline requires a time zone")
    return deadline


def _first_batch_compatible_rollback_inputs(
    *,
    receipt_path: Path,
    pinned_digest: str,
    candidate_receipt: Path,
    primary: dict[str, object],
    candidate_sha: str,
    deployment_max_age_hours: float,
    checked_at: datetime | None = None,
) -> tuple[dict[str, str], list[str], datetime]:
    """Bind the pilot's hash-linked standby proof to the writable recovery image."""
    bundle = Path(cast(str, primary["bundle_dir"])).resolve(strict=True)
    manifest_path = bundle / "release-rehearsal-manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    if not isinstance(manifest, dict):
        raise ValueError("First-batch release manifest is invalid")
    scope = manifest.get("batch_scope_sha256")
    if (
        manifest.get("profile") != "first-financial-batch"
        or not isinstance(scope, str)
        or re.fullmatch(r"[0-9a-f]{64}", scope) is None
    ):
        raise ValueError("First-batch release scope is invalid")
    deadline = _validate_prebuilt_rehearsal_receipt(
        receipt_path=candidate_receipt,
        release_tag=cast(str, primary["release_tag"]),
        image_id=cast(str, primary["candidate_image_id"]),
        rehearsal_sha256=cast(str, primary["manifest_sha256"]),
        profile="first-financial-batch",
        batch_scope_sha256=scope,
        deployment_max_age_hours=deployment_max_age_hours,
        checked_at=checked_at,
    )

    def read_report(root: Path, value: object) -> tuple[dict[str, object], Path]:
        if not isinstance(value, dict):
            raise ValueError("First-batch report reference is invalid")
        relative = value.get("path")
        expected_digest = value.get("sha256")
        if (
            not isinstance(relative, str)
            or not isinstance(expected_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_digest) is None
        ):
            raise ValueError("First-batch report reference is invalid")
        root = root.resolve(strict=True)
        path = (root / relative).resolve(strict=True)
        if not path.is_relative_to(root):
            raise ValueError("First-batch report reference changed")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_digest:
            raise ValueError("First-batch report reference changed")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("First-batch report is invalid")
        return cast(dict[str, object], payload), path

    references = manifest.get("reports")
    if not isinstance(references, list):
        raise ValueError("First-batch report set is invalid")
    selected = {
        value.get("kind"): value
        for value in references
        if isinstance(value, dict)
        and value.get("kind") in {"first_financial_batch", "isolated_database_migrations"}
    }
    if set(selected) != {"first_financial_batch", "isolated_database_migrations"}:
        raise ValueError("First-batch deployment reports are incomplete")
    first_report, first_path = read_report(bundle, selected["first_financial_batch"])
    migration, _ = read_report(bundle, selected["isolated_database_migrations"])
    compatibility, compatibility_path = read_report(
        first_path.parent, first_report.get("compatibility")
    )
    if compatibility_path.read_bytes() != receipt_path.read_bytes():
        raise ValueError("First-batch compatibility receipt differs from the release graph")
    standby_sha = compatibility.get("standby_candidate_sha")
    standby_image = compatibility.get("standby_image_id")
    standby_tag = compatibility.get("standby_release_tag")
    plan = compatibility.get("migration_plan")
    if (
        compatibility.get("schema") != "release.first-ten-compatibility.v1"
        or compatibility.get("candidate_sha") != candidate_sha
        or compatibility.get("candidate_image_id") != primary["candidate_image_id"]
        or compatibility.get("batch_scope_sha256") != scope
        or not isinstance(standby_sha, str)
        or re.fullmatch(r"[0-9a-f]{40}", standby_sha) is None
        or standby_sha == candidate_sha
        or not isinstance(standby_image, str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", standby_image) is None
        or standby_image == primary["candidate_image_id"]
        or not isinstance(standby_tag, str)
        or re.fullmatch(r"[0-9]{14}", standby_tag) is None
        or standby_tag == primary["release_tag"]
        or not isinstance(plan, list)
        or not plan
        or any(not isinstance(name, str) for name in plan)
        or plan != migration.get("pending_before")
    ):
        raise ValueError("First-batch compatible rollback identity or migration plan is invalid")
    if hashlib.sha256(receipt_path.read_bytes()).hexdigest() != pinned_digest:
        raise ValueError("First-batch compatible rollback receipt changed during validation")
    return (
        {
            "release_tag": standby_tag,
            "source_commit": standby_sha,
            "image_id": standby_image,
            "receipt_sha256": pinned_digest,
        },
        cast(list[str], plan),
        deadline,
    )


def _compatible_rollback_inputs(
    *,
    receipt_path: Path,
    pinned_digest: str,
    candidate_receipt: Path,
    candidate_sha: str,
    deployment_max_age_hours: float,
    checked_at: datetime | None = None,
) -> tuple[dict[str, str], list[str], datetime]:
    """Validate the independent image and bind both rehearsals to the same schema transition."""
    if hashlib.sha256(receipt_path.read_bytes()).hexdigest() != pinned_digest:
        raise ValueError("Compatible rollback receipt digest mismatch")
    primary = verify_evidence_handoff_receipt(candidate_receipt)
    if primary.get("capabilities") == {
        "first_financial_batch": True,
        "market_refresh": False,
        "financial_refresh": False,
        "data02_exit": False,
    }:
        return _first_batch_compatible_rollback_inputs(
            receipt_path=receipt_path,
            pinned_digest=pinned_digest,
            candidate_receipt=candidate_receipt,
            primary=primary,
            candidate_sha=candidate_sha,
            deployment_max_age_hours=deployment_max_age_hours,
            checked_at=checked_at,
        )
    fallback = verify_evidence_handoff_receipt(receipt_path)
    if (
        primary["candidate_sha"] != candidate_sha
        or primary["github_repository"] != fallback["github_repository"]
        or primary["capabilities"] != {"market_refresh": True, "financial_refresh": True}
        or primary["capabilities"] != fallback["capabilities"]
        or any(
            primary[key] == fallback[key]
            for key in ("candidate_sha", "candidate_image_id", "release_tag", "github_run_id")
        )
    ):
        raise ValueError("Rollback requires an independently rehearsed, distinct release")
    deadline = _validate_prebuilt_rehearsal_receipt(
        receipt_path=receipt_path,
        release_tag=str(fallback["release_tag"]),
        image_id=str(fallback["candidate_image_id"]),
        rehearsal_sha256=str(fallback["manifest_sha256"]),
        deployment_max_age_hours=deployment_max_age_hours,
        checked_at=checked_at,
    )
    plans: list[list[str]] = []
    for receipt in (primary, fallback):
        bundle = Path(str(receipt["bundle_dir"]))
        manifest_raw = (bundle / "release-rehearsal-manifest.json").read_bytes()
        if hashlib.sha256(manifest_raw).hexdigest() != receipt["manifest_sha256"]:
            raise ValueError("Rollback migration manifest changed")
        reports = json.loads(manifest_raw)["reports"]
        (entry,) = (item for item in reports if item["kind"] == "isolated_database_migrations")
        report_path = (bundle / entry["path"]).resolve(strict=True)
        if not report_path.is_relative_to(bundle.resolve(strict=True)):
            raise ValueError("Rollback migration report is outside the verified bundle")
        raw = report_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("Rollback migration report changed")
        report = json.loads(raw)
        plan = report["pending_before"]
        if (
            report["candidate_sha"] != receipt["candidate_sha"]
            or report["candidate_image_id"] != receipt["candidate_image_id"]
            or not isinstance(plan, list)
            or not plan
            or any(
                not isinstance(item, str) or not re.fullmatch(r"\w+\.\w+", item) for item in plan
            )
            or plan != sorted(set(plan))
            or report["applied_migrations"] != plan
            or report["pending_after"] != []
        ):
            raise ValueError("Incomplete isolated migration proof for compatible rollback")
        plans.append(plan)
    if plans[0] != plans[1]:
        raise ValueError("Rollback release has a different rehearsed migration plan")
    if hashlib.sha256(receipt_path.read_bytes()).hexdigest() != pinned_digest:
        raise ValueError("Compatible rollback receipt changed during validation")
    return (
        {
            "release_tag": str(fallback["release_tag"]),
            "source_commit": str(fallback["candidate_sha"]),
            "image_id": str(fallback["candidate_image_id"]),
            "receipt_sha256": pinned_digest,
        },
        plans[0],
        deadline,
    )


def _build_prebuilt_verification_script() -> str:
    """Return valid Python that verifies the rehearsed image before deployment."""
    return """
import json
import re
import subprocess
import sys
from pathlib import Path

manifest_path, release_tag, source_commit, expected_image_id, rehearsal_sha256, report_path = sys.argv[1:]
manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
image_tag = f"agomtradepro-web:{release_tag}"
actual_image_id = subprocess.check_output(
    ["docker", "image", "inspect", image_tag, "--format", "{{.Id}}"], text=True
).strip()
actual_revision = subprocess.check_output(
    [
        "docker",
        "image",
        "inspect",
        image_tag,
        "--format",
        '{{index .Config.Labels "org.opencontainers.image.revision"}}',
    ],
    text=True,
).strip()
if (
    re.fullmatch(r"[0-9]{14}", release_tag) is None
    or re.fullmatch(r"[0-9a-f]{64}", rehearsal_sha256) is None
    or manifest.get("release_tag") != release_tag
    or manifest.get("source_commit") != source_commit
    or manifest.get("image_tag") != image_tag
    or manifest.get("image_id") != expected_image_id
    or actual_image_id != expected_image_id
    or actual_revision != source_commit
    or re.fullmatch(
        rf"/tmp/agomtradepro-build-report-{release_tag}-[0-9a-f]{{32}}\\.json",
        report_path,
    )
    is None
):
    raise SystemExit("prebuilt candidate identity mismatch")
report = {
    "version": 1,
    "release_tag": release_tag,
    "source_commit": source_commit,
    "image_tag": image_tag,
    "image_id": expected_image_id,
    "release_rehearsal_sha256": rehearsal_sha256,
    "deploy_after_build": True,
    "source_mode": "prebuilt-rehearsed-image",
}
Path(report_path).write_text(json.dumps(report, sort_keys=True, indent=2), encoding="utf-8")
print(f"BUILD_REPORT_PATH={report_path}")
"""


def _latest_sqlite(project_root: Path) -> Path:
    db = project_root / "db.sqlite3"
    if not db.exists():
        _die(f"SQLite file not found: {db}")
    return db


def _read_env_value(path: Path, name: str) -> str:
    """Read one value from a simple KEY=VALUE environment file."""

    if not path.exists():
        return ""
    prefix = f"{name}="
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if line.startswith(prefix):
            return line[len(prefix) :].strip().strip("\"'")
    return ""


def _resolve_sqlite_encryption_key(project_root: Path, explicit_key: str) -> str:
    """Resolve the source key that must accompany a restored SQLite database."""

    candidates = (
        explicit_key,
        os.environ.get("AGOMTRADEPRO_ENCRYPTION_KEY", ""),
        _read_env_value(project_root / ".env", "AGOMTRADEPRO_ENCRYPTION_KEY"),
    )
    key = next((str(value).strip() for value in candidates if str(value).strip()), "")
    if not key:
        _die(
            "--include-sqlite requires the source AGOMTRADEPRO_ENCRYPTION_KEY; "
            "set it in the environment or project .env before restoring the database"
        )
    return key


def _ssh_connect(
    host: str,
    port: int,
    username: str,
    password: str,
    timeout: int,
) -> Any:
    try:
        import paramiko  # type: ignore
    except Exception as exc:
        _die(f"paramiko not available (pip install paramiko). Import error: {exc}")

    connection_timeout = min(timeout, 30)
    last_error: Exception | None = None
    for attempt in range(1, 5):
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=host,
                port=port,
                username=username,
                password=password,
                look_for_keys=False,
                allow_agent=False,
                timeout=connection_timeout,
                banner_timeout=connection_timeout,
                auth_timeout=connection_timeout,
            )
            return client
        except (EOFError, OSError, paramiko.SSHException) as exc:
            client.close()
            last_error = exc
            if attempt < 4:
                delay = attempt * 2
                _warn(
                    f"SSH connection attempt {attempt}/4 failed "
                    f"({type(exc).__name__}); retrying in {delay}s"
                )
                time.sleep(delay)
    if last_error is not None:
        raise last_error
    raise RuntimeError("SSH connection failed without an exception")


REMOTE_COMMAND_HEARTBEAT_SECONDS = 15.0


def _run(ssh: Any, cmd: str, timeout: int) -> tuple[int, str, str]:
    """Run a remote command and emit only byte-count heartbeats while it is active."""
    _stdin, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
    channel = stdout.channel
    started = time.monotonic()
    deadline = started + timeout
    next_heartbeat = started + REMOTE_COMMAND_HEARTBEAT_SECONDS
    stdout_buffer = bytearray()
    stderr_buffer = bytearray()

    while True:
        drained = False
        while channel.recv_ready():
            stdout_buffer.extend(channel.recv(32768))
            drained = True
        while channel.recv_stderr_ready():
            stderr_buffer.extend(channel.recv_stderr(32768))
            drained = True

        now = time.monotonic()
        if now >= next_heartbeat:
            _info(
                "Remote command active: "
                f"elapsed_seconds={int(now - started)} "
                f"stdout_bytes={len(stdout_buffer)} stderr_bytes={len(stderr_buffer)}"
            )
            next_heartbeat = now + REMOTE_COMMAND_HEARTBEAT_SECONDS

        if channel.exit_status_ready():
            exit_code = channel.recv_exit_status()
            break

        remaining = deadline - now
        if remaining <= 0:
            channel.close()
            raise TimeoutError(f"remote command timed out after {timeout}s")
        if not drained:
            time.sleep(min(0.05, remaining))

    return (
        exit_code,
        stdout_buffer.decode("utf-8", errors="replace"),
        stderr_buffer.decode("utf-8", errors="replace"),
    )


def _validate_ssh_credentials(
    host: str, port: int, username: str, password: str, timeout: int
) -> None:
    ssh = _ssh_connect(host=host, port=port, username=username, password=password, timeout=timeout)
    try:
        code, _out, err = _run(ssh, "true", timeout=timeout)
        if code != 0:
            _die(f"SSH login succeeded but remote shell check failed. Stderr={err.strip()}")
    finally:
        ssh.close()


def _check_remote_dependencies(
    host: str, port: int, username: str, password: str, timeout: int
) -> None:
    """Check that all required tools are installed on the remote server."""
    required_tools = [
        ("docker", "docker --version"),
        (
            "docker compose",
            "docker compose version 2>/dev/null || docker-compose --version 2>/dev/null",
        ),
        ("tar", "tar --version"),
        ("python3", "python3 --version"),
        ("curl", "curl --version"),
        ("sed", "sed --version"),
    ]

    ssh = _ssh_connect(host=host, port=port, username=username, password=password, timeout=timeout)
    try:
        _info("Checking remote server dependencies...")
        missing: list[str] = []

        for name, cmd in required_tools:
            code, out, err = _run(
                ssh,
                f"command -v {name.split()[0]} >/dev/null 2>&1 && {cmd} || echo MISSING",
                timeout=timeout,
            )
            result = out.strip()
            if "MISSING" in result or code != 0:
                missing.append(name)
                _warn(f"Missing: {name}")
            else:
                # Extract version info (first line)
                version_info = result.split("\n")[0][:60]
                _info(f"Found: {name} - {version_info}")

        if missing:
            install_hint = """
Missing required tools on remote server. Install with:

  # Ubuntu/Debian
  apt update && apt install -y docker.io docker-compose python3 curl sed tar
  # Or use Docker's official install script:
  curl -fsSL https://get.docker.com | sh

  # CentOS/RHEL
  yum install -y docker docker-compose python3 curl sed tar
"""
            _die(f"Remote server missing required tools: {', '.join(missing)}{install_hint}")
    finally:
        ssh.close()


def _bool_env(value: bool) -> str:
    return "1" if value else "0"


def _make_source_bundle(
    project_root: Path,
    output_path: Path,
    include_sqlite: bool,
    sqlite_file: Path | None,
    include_wheelhouse: bool,
) -> None:
    top_name = output_path.stem.replace(".tar", "")
    excludes = {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".claude",
        "node_modules",
        "dist",
        "htmlcov",
        "reports",
        "screenshots",
        "output",
        "media",
        "staticfiles",
        "venv",
        "env",
        "ENV",
        "agomtradepro",
    }
    skip_suffixes = {
        ".pyc",
        ".pyo",
        ".tmp",
        ".temp",
        ".tar.gz",
        ".sqlite3-journal",
        ".sqlite3-shm",
        ".sqlite3-wal",
    }
    wheelhouse_root = project_root / ".cache" / "pip-wheels" / "linux-py311"

    with tarfile.open(output_path, "w:gz") as tar:
        for path in _source_bundle_paths(
            project_root,
            wheelhouse_root=wheelhouse_root,
            include_wheelhouse=include_wheelhouse,
        ):
            rel = path.relative_to(project_root)
            parts = rel.parts
            if not parts:
                continue
            if parts[0] == ".cache":
                try:
                    path.relative_to(wheelhouse_root)
                except ValueError:
                    continue
                if not include_wheelhouse and path.name != ".keep":
                    continue
            if parts[0] in excludes:
                continue
            if any(part == "__pycache__" for part in parts):
                continue
            if path.name in {
                "db.sqlite3",
                "celerybeat-schedule",
                "celerybeat-schedule-shm",
                "celerybeat-schedule-wal",
            }:
                continue
            if path.is_file() and any(path.name.endswith(sfx) for sfx in skip_suffixes):
                continue

            arcname = posixpath.join(top_name, rel.as_posix())
            try:
                tar.add(path, arcname=arcname, recursive=False)
            except FileNotFoundError:
                continue

        if include_sqlite and sqlite_file is not None:
            db_arcname = posixpath.join(top_name, "backups", "db.sqlite3")
            tar.add(sqlite_file, arcname=db_arcname, recursive=False)


def _source_bundle_paths(
    project_root: Path,
    *,
    wheelhouse_root: Path,
    include_wheelhouse: bool,
) -> Iterable[Path]:
    """Yield tracked and relevant untracked paths without local runtime data."""

    try:
        raw_paths = subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=project_root,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        yield from project_root.rglob("*")
        return

    relative_paths = {
        Path(os.fsdecode(raw_path)) for raw_path in raw_paths.split(b"\0") if raw_path
    }
    if include_wheelhouse and wheelhouse_root.is_dir():
        relative_paths.update(
            path.relative_to(project_root)
            for path in wheelhouse_root.rglob("*")
            if path.is_file() or path.is_symlink()
        )
    for relative_path in sorted(relative_paths, key=lambda path: path.as_posix()):
        path = project_root / relative_path
        if path.is_file() or path.is_symlink():
            yield path


def _upload_sqlite_to_git_clone_release(
    *,
    ssh: Any,
    sqlite_file: Path,
    target_dir: str,
    release_tag: str,
    timeout: int,
) -> None:
    """Upload local SQLite into the git-cloned release backup slot."""

    release_dir = posixpath.join(target_dir.rstrip("/"), "releases", f"source-{release_tag}")
    remote_backups_dir = posixpath.join(release_dir, "backups")
    remote_db = posixpath.join(remote_backups_dir, "db.sqlite3")
    code, _out, err = _run(
        ssh,
        f"mkdir -p {shlex.quote(remote_backups_dir)}",
        timeout=timeout,
    )
    if code != 0:
        _die(f"Failed to create remote sqlite backup dir. Stderr={err.strip()}")

    tmp_remote = remote_db + f".uploading.{int(time.time())}"
    _info(f"Uploading local SQLite for git-clone deploy: {remote_db}")
    sftp = ssh.open_sftp()
    try:
        sftp.put(str(sqlite_file), tmp_remote)
        try:
            sftp.remove(remote_db)
        except OSError:
            pass
        sftp.rename(tmp_remote, remote_db)
    finally:
        sftp.close()

    validate_cmd = (
        f"REMOTE_DB={shlex.quote(remote_db)} python3 - <<'PY'\n"
        "import os\n"
        "import sqlite3\n"
        "path = os.environ['REMOTE_DB']\n"
        "conn = sqlite3.connect(path)\n"
        "try:\n"
        "    integrity = conn.execute('PRAGMA integrity_check').fetchone()[0]\n"
        "    table_count = conn.execute(\"select count(*) from sqlite_master where type='table'\").fetchone()[0]\n"
        "finally:\n"
        "    conn.close()\n"
        "print(f'integrity={integrity}')\n"
        "print(f'table_count={table_count}')\n"
        "print(f'db_size={os.path.getsize(path)}')\n"
        "raise SystemExit(0 if integrity == 'ok' else 3)\n"
        "PY"
    )
    code, out, err = _run(ssh, validate_cmd, timeout=timeout)
    if code != 0:
        _die(
            "Uploaded SQLite failed remote integrity check. "
            f"Stdout={out.strip()} Stderr={err.strip()}"
        )
    _info(out.strip())


def _render_local_env(env_example_text: str, image_tag: str) -> str:
    lines: list[str] = []
    for line in env_example_text.splitlines():
        if line.startswith("WEB_IMAGE="):
            lines.append(f"WEB_IMAGE={image_tag}")
        elif line.startswith("ALLOWED_HOSTS="):
            lines.append("ALLOWED_HOSTS=127.0.0.1,localhost")
        elif line.startswith("CORS_ALLOWED_ORIGINS="):
            lines.append("CORS_ALLOWED_ORIGINS=http://127.0.0.1:8000,http://localhost:8000")
        elif line.startswith("CSRF_TRUSTED_ORIGINS="):
            lines.append("CSRF_TRUSTED_ORIGINS=http://127.0.0.1:8000,http://localhost:8000")
        elif line.startswith("CADDY_HTTP_PORT="):
            lines.append("CADDY_HTTP_PORT=8000")
        elif line.startswith("CADDY_HTTPS_PORT="):
            lines.append("CADDY_HTTPS_PORT=8443")
        elif line.startswith("ENABLE_RSSHUB="):
            lines.append("ENABLE_RSSHUB=false")
        elif line.startswith("ENABLE_CELERY="):
            lines.append("ENABLE_CELERY=true")
        else:
            lines.append(line)
    return "\n".join(lines) + "\n"


def _render_local_caddy(template_text: str) -> str:
    return template_text.replace("__SITE_ADDRESS__", ":80")


def _local_start_ps1(image_filename: str, include_sqlite: bool) -> str:
    sqlite_block = ""
    if include_sqlite:
        sqlite_block = r"""
if (Test-Path ".\data\db.sqlite3") {
    $webCid = docker compose ps -q web
    if ($webCid) {
        $dbExists = docker exec $webCid sh -lc "test -s /app/data/db.sqlite3"
        if ($LASTEXITCODE -ne 0) {
            docker exec -u root $webCid sh -lc "mkdir -p /app/data && chown -R appuser:appuser /app/data" | Out-Null
            docker cp ".\data\db.sqlite3" "$webCid`:/app/data/db.sqlite3" | Out-Null
            docker exec -u root $webCid chown -R appuser:appuser /app/data | Out-Null
            docker compose restart web | Out-Null
        }
    }
}
"""
    return rf"""$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot\..
$env:COMPOSE_PROJECT_NAME = 'agomtradeprolocal'

if (-not (Test-Path '.env')) {{
    Copy-Item '.env.example' '.env'
}}

$envText = Get-Content '.env' -Raw
if ($envText -match 'SECRET_KEY=change-this-to-a-strong-secret') {{
    $secret = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([guid]::NewGuid().ToString() + [guid]::NewGuid().ToString()))
    $envText = $envText -replace 'SECRET_KEY=change-this-to-a-strong-secret', ('SECRET_KEY=' + $secret)
}}
if ($envText -match 'AGOMTRADEPRO_ENCRYPTION_KEY=$') {{
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $key = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+','-').Replace('/','_')
    $envText = $envText -replace 'AGOMTRADEPRO_ENCRYPTION_KEY=$', ('AGOMTRADEPRO_ENCRYPTION_KEY=' + $key)
}}
Set-Content '.env' $envText -Encoding UTF8

docker load -i ".\images\{image_filename}"
docker compose up -d redis web caddy
{sqlite_block}
Write-Host 'Started: http://127.0.0.1:8000/' -ForegroundColor Green
"""


def _local_start_sh(image_filename: str, include_sqlite: bool) -> str:
    sqlite_block = ""
    if include_sqlite:
        sqlite_block = """
if [ -f ./data/db.sqlite3 ]; then
  web_cid="$(docker compose ps -q web)"
  if [ -n "$web_cid" ]; then
    if ! docker exec "$web_cid" sh -lc 'test -s /app/data/db.sqlite3'; then
      docker exec -u root "$web_cid" sh -lc 'mkdir -p /app/data && chown -R appuser:appuser /app/data'
      docker cp ./data/db.sqlite3 "$web_cid:/app/data/db.sqlite3"
      docker exec -u root "$web_cid" chown -R appuser:appuser /app/data
      docker compose restart web
    fi
  fi
fi
"""
    return f"""#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME=agomtradeprolocal

if [ ! -f .env ]; then
  cp .env.example .env
fi

if grep -q '^SECRET_KEY=change-this-to-a-strong-secret' .env; then
  secret="$(python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(50))
PY
)"
  sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$secret|" .env
fi

if grep -q '^AGOMTRADEPRO_ENCRYPTION_KEY=$' .env; then
  key="$(python3 - <<'PY'
from cryptography.fernet import Fernet
print(Fernet.generate_key().decode())
PY
)"
  sed -i "s|^AGOMTRADEPRO_ENCRYPTION_KEY=$|AGOMTRADEPRO_ENCRYPTION_KEY=$key|" .env
fi

docker load -i "./images/{image_filename}"
docker compose up -d redis web caddy
{sqlite_block}
echo "Started: http://127.0.0.1:8000/"
"""


def _local_stop_ps1() -> str:
    return """$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot\\..
$env:COMPOSE_PROJECT_NAME = 'agomtradeprolocal'
docker compose down
"""


def _redact_sensitive_text(text: str) -> str:
    text = re.sub(r"(Authorization:\s*Token\s+)[A-Za-z0-9]+", r"\1<REDACTED_TOKEN>", text)
    text = re.sub(
        r"(AGOMTRADEPRO_API_TOKEN[\"']?\s*[:=]\s*[\"'])[A-Za-z0-9]+([\"'])",
        r"\1<REDACTED_TOKEN>\2",
        text,
    )
    text = re.sub(
        r"(token[\"']?\s*[:=]\s*[\"'])[A-Za-z0-9]{20,}([\"'])",
        r"\1<REDACTED_TOKEN>\2",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"(API Token\**:\s*`?)[A-Za-z0-9]{20,}(`?)",
        r"\1<REDACTED_TOKEN>\2",
        text,
        flags=re.IGNORECASE,
    )
    return text


def _add_runtime_docs(zf: zipfile.ZipFile, bundle_root_name: str, project_root: Path) -> None:
    doc_paths = [
        project_root / "docs" / "mcp" / "mcp-deployment.md",
        project_root / "docs" / "mcp" / "mcp_guide.md",
        project_root / "docs" / "development" / "startup-scripts.md",
        project_root / "docs" / "deployment" / "DOCKER_DEPLOYMENT.md",
    ]

    for path in doc_paths:
        if path.exists():
            rel_name = path.relative_to(project_root).as_posix()
            zf.writestr(f"{bundle_root_name}/{rel_name}", path.read_text(encoding="utf-8"))

    skill_src = project_root / ".agents" / "skills" / "mcp-remote-agomtradepro" / "SKILL.md"
    if skill_src.exists():
        skill_text = _redact_sensitive_text(skill_src.read_text(encoding="utf-8"))
        zf.writestr(
            f"{bundle_root_name}/skills/mcp-remote-agomtradepro/SKILL.redacted.md", skill_text
        )


def _create_local_runtime_bundle(
    project_root: Path,
    dist_dir: Path,
    tag: str,
    image_tag: str,
    local_image_path: Path,
    include_sqlite: bool,
    sqlite_file: Path | None,
) -> Path:
    bundle_root_name = f"agomtradepro-local-runtime-{tag}"
    bundle_zip_path = dist_dir / f"{bundle_root_name}.zip"
    compose_src = project_root / "docker" / "docker-compose.vps.yml"
    env_src = project_root / "deploy" / ".env.vps.example"
    caddy_src = project_root / "docker" / "Caddyfile.template"
    prometheus_src = project_root / "monitoring" / "prometheus.vps.yml"
    alerts_src = project_root / "monitoring" / "alerts.yml"
    prometheus_query_env_src = project_root / "deploy" / "prometheus-query.env.example"

    if not all(
        path.exists()
        for path in (
            compose_src,
            env_src,
            caddy_src,
            prometheus_src,
            alerts_src,
            prometheus_query_env_src,
        )
    ):
        _die("Missing local runtime bundle source files (compose/env/caddy/monitoring)")

    env_text = _render_local_env(env_src.read_text(encoding="utf-8"), image_tag=image_tag)
    caddy_text = _render_local_caddy(caddy_src.read_text(encoding="utf-8"))
    compose_text = (
        compose_src.read_text(encoding="utf-8")
        .replace("../monitoring/", "./monitoring/")
        .replace("../deploy/prometheus-query.env", "./prometheus-query.env")
    )
    image_filename = local_image_path.name

    with zipfile.ZipFile(bundle_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(local_image_path, arcname=f"{bundle_root_name}/images/{image_filename}")
        zf.writestr(f"{bundle_root_name}/docker-compose.yml", compose_text)
        zf.writestr(f"{bundle_root_name}/.env.example", env_text)
        zf.writestr(f"{bundle_root_name}/Caddyfile", caddy_text)
        zf.writestr(
            f"{bundle_root_name}/monitoring/prometheus.vps.yml",
            prometheus_src.read_text(encoding="utf-8"),
        )
        zf.writestr(
            f"{bundle_root_name}/monitoring/alerts.yml",
            alerts_src.read_text(encoding="utf-8"),
        )
        zf.writestr(
            f"{bundle_root_name}/prometheus-query.env.example",
            prometheus_query_env_src.read_text(encoding="utf-8"),
        )
        zf.writestr(
            f"{bundle_root_name}/scripts/start-local.ps1",
            _local_start_ps1(image_filename, include_sqlite),
        )
        zf.writestr(
            f"{bundle_root_name}/scripts/start-local.sh",
            _local_start_sh(image_filename, include_sqlite),
        )
        zf.writestr(f"{bundle_root_name}/scripts/stop-local.ps1", _local_stop_ps1())
        _add_runtime_docs(zf, bundle_root_name, project_root)
        zf.writestr(
            f"{bundle_root_name}/README.txt",
            "\n".join(
                [
                    "AgomTradePro local runtime bundle",
                    "",
                    "What is included:",
                    "- web image tar",
                    "- docker-compose.yml",
                    "- .env.example",
                    "- Caddyfile",
                    "- bounded Prometheus configuration and query-credential example",
                    "- start/stop scripts",
                    "- selected MCP/deployment docs",
                    "- redacted MCP skill reference",
                    "",
                    "What is not included:",
                    "- redis/caddy images (docker compose will pull them automatically)",
                    "- full source tree",
                    "",
                    "Quick start on another machine:",
                    "1. unzip this bundle",
                    "2. open the extracted folder",
                    "3. run scripts/start-local.ps1",
                    "",
                    "Persistence:",
                    "- sqlite data is stored in the docker named volume sqlite_data",
                    "- bundled data/db.sqlite3 is only seeded on first start when the volume is empty",
                    "- scripts/stop-local.ps1 uses docker compose down and does not remove volumes",
                    "",
                    "Default URL:",
                    "- http://127.0.0.1:8000/",
                ]
            )
            + "\n",
        )
        if include_sqlite and sqlite_file is not None and sqlite_file.exists():
            zf.write(sqlite_file, arcname=f"{bundle_root_name}/data/db.sqlite3")

    return bundle_zip_path


def _download_and_package_built_image(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    timeout: int,
    remote_image_tar: str,
    local_image_path: Path,
    project_root: Path,
    tag: str,
    include_sqlite: bool,
    sqlite_file: Path | None,
) -> Path:
    """Download the built image tar over a dedicated SSH connection and package it.

    Runs on a worker thread so the download overlaps the remote deploy;
    paramiko clients are not shared across threads, so this worker opens
    its own connection.
    """

    download_ssh = _ssh_connect(
        host=host, port=port, username=username, password=password, timeout=timeout
    )
    try:
        local_image_path.parent.mkdir(parents=True, exist_ok=True)
        _info(f"Downloading built image tar: {local_image_path}")
        sftp = download_ssh.open_sftp()
        try:
            sftp.get(remote_image_tar, str(local_image_path))
        finally:
            sftp.close()
    finally:
        download_ssh.close()
    return _create_local_runtime_bundle(
        project_root=project_root,
        dist_dir=local_image_path.parent,
        tag=tag,
        image_tag=f"agomtradepro-web:{tag}",
        local_image_path=local_image_path,
        include_sqlite=include_sqlite,
        sqlite_file=sqlite_file,
    )


def _build_remote_active_build_marker_shell_command(operation: str) -> str:
    """Build a fixed claim/release command for the active build marker."""
    if operation not in {"claim", "release"}:
        raise ValueError("unsupported remote build marker operation")
    return (
        "python3 -c "
        + shlex.quote(_REMOTE_ACTIVE_BUILD_MARKER_HELPER)
        + ' "$REMOTE_BASE" '
        + operation
        + ' "$RELEASE_TAG" "$$" '
        + shlex.quote(REMOTE_TEMP_ARTIFACT_LOCK_NAME)
    )


def _build_remote_build_script() -> str:
    return (
        r"""set -eu

TARGET_DIR="${TARGET_DIR:-/opt/agomtradepro}"
REMOTE_TARBALL="${REMOTE_TARBALL:?missing REMOTE_TARBALL}"
RELEASE_TAG="${RELEASE_TAG:?missing RELEASE_TAG}"
BUILD_REPORT_PATH="${BUILD_REPORT_PATH:?missing BUILD_REPORT_PATH}"
KEEP_REMOTE_TEMP="${KEEP_REMOTE_TEMP:-0}"
EXPORT_IMAGE_TAR="${EXPORT_IMAGE_TAR:-1}"
REMOTE_IMAGE_TAR="${REMOTE_IMAGE_TAR:?missing REMOTE_IMAGE_TAR}"
DEPLOY_AFTER_BUILD="${DEPLOY_AFTER_BUILD:-1}"
PREDEPLOY_BACKUP="${PREDEPLOY_BACKUP:-0}"
SOURCE_COMMIT="${SOURCE_COMMIT:?missing SOURCE_COMMIT}"
export SOURCE_COMMIT
BUILD_STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
export BUILD_STARTED_AT

command -v docker >/dev/null 2>&1 || { echo "[ERROR] REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED" >&2; exit 1; }
command -v tar >/dev/null 2>&1 || { echo "[ERROR] tar is required" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "[ERROR] python3 is required" >&2; exit 1; }

python3 - "$SOURCE_COMMIT" "$RELEASE_TAG" <<'PY'
import re
import sys

source_commit = sys.argv[1]
release_tag = sys.argv[2]
if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
    raise SystemExit("[ERROR] SOURCE_COMMIT must be an exact lowercase 40-hex Git commit")
if re.fullmatch(r"[0-9]{14}", release_tag) is None:
    raise SystemExit("[ERROR] RELEASE_TAG must be an exact 14-digit UTC deployment tag")
PY
__DOCKER_BUILD_PREFLIGHT__

REMOTE_BASE="$(dirname "$REMOTE_TARBALL")"
__CLAIM_ACTIVE_BUILD_MARKER__
release_active_build_marker() {
  __RELEASE_ACTIVE_BUILD_MARKER__ >/dev/null 2>&1 || true
}
cleanup_remote_build() {
  if [ -n "${BUILD_LOG:-}" ]; then rm -f "$BUILD_LOG"; fi
  release_active_build_marker
}
trap cleanup_remote_build EXIT
WORK_ROOT="$REMOTE_BASE/build-$RELEASE_TAG"
rm -rf "$WORK_ROOT"
mkdir -p "$WORK_ROOT"
tar -xzf "$REMOTE_TARBALL" -C "$WORK_ROOT"
SRC_DIR="$(find "$WORK_ROOT" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
[ -n "$SRC_DIR" ] || { echo "[ERROR] extracted source directory not found" >&2; exit 1; }
cd "$SRC_DIR"

find . -type f -name '*.sh' -exec sed -i 's/\r$//' {} +
if [ -f deploy/.env.vps.example ]; then sed -i 's/\r$//' deploy/.env.vps.example || true; fi

mkdir -p "$TARGET_DIR/releases"
RELEASE_DIR="$TARGET_DIR/releases/source-$RELEASE_TAG"
rm -rf "$RELEASE_DIR"
mkdir -p "$(dirname "$RELEASE_DIR")"
cp -a "$SRC_DIR" "$RELEASE_DIR"
cd "$RELEASE_DIR"

__NORMALIZE_RUNTIME_SOURCE_PERMISSIONS__

if [ ! -f deploy/.env ]; then
  cp deploy/.env.vps.example deploy/.env
fi

PREDEPLOY_BACKUP_PID=""
if [ "$PREDEPLOY_BACKUP" = "1" ] && [ -L "$TARGET_DIR/current" ]; then
  PREDEPLOY_BACKUP_SOURCE="$(readlink -f "$TARGET_DIR/current" 2>/dev/null || true)"
  case "$PREDEPLOY_BACKUP_SOURCE" in
    "$TARGET_DIR"/releases/source-*)
      if [ -d "$PREDEPLOY_BACKUP_SOURCE" ]; then
        echo "[INFO] Starting verified pre-deploy backup in the background while the image builds"
        bash "$RELEASE_DIR/scripts/vps-backup.sh" \
          --target-dir "$PREDEPLOY_BACKUP_SOURCE" \
          --backup-dir "$TARGET_DIR/backups" \
          --keep-days 1 &
        PREDEPLOY_BACKUP_PID=$!
      fi
      ;;
  esac
fi

AVAILABLE_CPUS="$(getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || echo 1)"
case "$AVAILABLE_CPUS" in
  ''|*[!0-9]*)
    AVAILABLE_CPUS=1
    ;;
esac
if [ "$AVAILABLE_CPUS" -le 1 ]; then
  sed -i 's/cpus: 1.5/cpus: 1.0/g' docker/docker-compose.vps.yml
fi

echo "[INFO] Pruning unused AgomTradePro images before build"
docker_target images --filter 'reference=agomtradepro-web:*' --format '{{.Repository}}:{{.Tag}}' |
while IFS= read -r image_ref; do
  [ -n "$image_ref" ] || continue
  if docker_target ps -a --format '{{.Image}}' | grep -Fqx "$image_ref"; then
    echo "[INFO] Keeping container-referenced image $image_ref"
    continue
  fi
  if docker_target image rm "$image_ref"; then
    echo "[INFO] Removed unused project image $image_ref"
  else
    echo "[WARN] Could not remove project image $image_ref; Docker kept it protected" >&2
  fi
done

MIN_DOCKER_BUILD_FREE_KB=12582912
DOCKER_BUILD_FREE_KB="$(df -Pk /var/lib/docker | awk 'NR == 2 {print $4}')"
case "$DOCKER_BUILD_FREE_KB" in
  ''|*[!0-9]*)
    echo "[ERROR] REHEARSAL_BUILD_DISK_HEADROOM_UNAVAILABLE: could not determine free Docker disk space" >&2
    exit 1
    ;;
esac
if [ "$DOCKER_BUILD_FREE_KB" -lt "$MIN_DOCKER_BUILD_FREE_KB" ]; then
  echo "[ERROR] REHEARSAL_BUILD_DISK_HEADROOM_INSUFFICIENT: Insufficient Docker disk headroom: ${DOCKER_BUILD_FREE_KB} KiB available, ${MIN_DOCKER_BUILD_FREE_KB} KiB required after project image cleanup" >&2
  exit 1
fi
echo "[INFO] Docker build headroom: ${DOCKER_BUILD_FREE_KB} KiB available"

echo "[INFO] Building Docker image agomtradepro-web:$RELEASE_TAG"
BUILD_LOG="$(mktemp /tmp/agomtradepro-docker-build.XXXXXX)"
set -o pipefail
if DOCKER_BUILDKIT=0 docker --context default build --build-arg PIP_OFFLINE_ONLY=0 --build-arg "SOURCE_COMMIT=$SOURCE_COMMIT" -f docker/Dockerfile.prod -t "agomtradepro-web:$RELEASE_TAG" . 2>&1 | tee "$BUILD_LOG"; then
  set +o pipefail
else
  BUILD_EXIT_CODE=$?
  set +o pipefail
  echo "[ERROR] REHEARSAL_DOCKER_BUILD_FAILED" >&2
  exit "$BUILD_EXIT_CODE"
fi
if ! grep -Fq 'DEPRECATED: The legacy builder is deprecated' "$BUILD_LOG" ||
   ! grep -Fq 'BuildKit is currently disabled' "$BUILD_LOG"; then
  echo "[ERROR] REHEARSAL_DOCKER_BUILDER_MODE_MISMATCH" >&2
  exit 1
fi
DOCKER_LEGACY_MODE_CONFIRMED=1
export DOCKER_LEGACY_MODE_CONFIRMED
docker_target run --rm --entrypoint python "agomtradepro-web:$RELEASE_TAG" -m compileall -q /app
IMAGE_TAG="agomtradepro-web:$RELEASE_TAG"
IMAGE_ID="$(docker_target image inspect "$IMAGE_TAG" --format '{{.Id}}')"
IMAGE_REVISION="$(docker_target image inspect "$IMAGE_TAG" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')"
if [ "$IMAGE_REVISION" != "$SOURCE_COMMIT" ]; then
  echo "[ERROR] image OCI revision does not match source commit: image=$IMAGE_REVISION source=$SOURCE_COMMIT" >&2
  exit 1
fi
export IMAGE_TAG IMAGE_ID IMAGE_REVISION
BUILD_FINISHED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
export BUILD_FINISHED_AT

MANIFEST_PATH=".agom-release-manifest.json"
export MANIFEST_PATH
python3 - <<'PY'
import json
import os
import re
from datetime import datetime
from pathlib import Path

release_tag = os.environ["RELEASE_TAG"]
source_commit = os.environ["SOURCE_COMMIT"]
image_tag = os.environ["IMAGE_TAG"]
image_id = os.environ["IMAGE_ID"]
build_started_at = os.environ["BUILD_STARTED_AT"]
build_finished_at = os.environ["BUILD_FINISHED_AT"]

if re.fullmatch(r"[0-9]{14}", release_tag) is None:
    raise SystemExit("[ERROR] RELEASE_TAG must be an exact 14-digit UTC deployment tag")
if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
    raise SystemExit("[ERROR] SOURCE_COMMIT must be an exact lowercase 40-hex Git commit")
if image_tag != f"agomtradepro-web:{release_tag}":
    raise SystemExit("[ERROR] image tag does not match release tag")
if re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is None:
    raise SystemExit("[ERROR] Docker image ID is not an exact sha256 identity")
timestamp_format = "%Y-%m-%dT%H:%M:%SZ"
started = datetime.strptime(build_started_at, timestamp_format)
finished = datetime.strptime(build_finished_at, timestamp_format)
if finished < started:
    raise SystemExit("[ERROR] build finish timestamp precedes build start timestamp")

manifest = {
    "version": 1,
    "release_tag": release_tag,
    "source_commit": source_commit,
    "image_tag": image_tag,
    "image_id": image_id,
    "build_started_at": build_started_at,
    "build_finished_at": build_finished_at,
    "source_mode": "source-upload",
}
manifest_path = Path(os.environ["MANIFEST_PATH"])
with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
    json.dump(manifest, handle, ensure_ascii=True, indent=2, sort_keys=True)
    handle.write("\n")
manifest_path.chmod(0o444)
PY

if [ "$EXPORT_IMAGE_TAR" = "1" ]; then
  IMAGE_BYTES="$(docker_target image inspect "agomtradepro-web:$RELEASE_TAG" --format '{{.Size}}' 2>/dev/null || echo 0)"
  AVAIL_BYTES="$(df -Pk "$(dirname "$REMOTE_IMAGE_TAR")" | awk 'NR==2 {print $4 * 1024}')"
  HEADROOM_BYTES=$((2 * 1024 * 1024 * 1024))
  REQUIRED_BYTES=$((IMAGE_BYTES + HEADROOM_BYTES))
  if [ "$AVAIL_BYTES" -lt "$REQUIRED_BYTES" ]; then
    echo "[ERROR] REHEARSAL_BUILD_DISK_HEADROOM_INSUFFICIENT: insufficient disk space for docker save. available=${AVAIL_BYTES} required=${REQUIRED_BYTES}" >&2
    exit 1
  fi
  mkdir -p "$(dirname "$REMOTE_IMAGE_TAR")"
  rm -f "$REMOTE_IMAGE_TAR"
  docker_target save -o "$REMOTE_IMAGE_TAR" "agomtradepro-web:$RELEASE_TAG"
fi

if [ -n "$PREDEPLOY_BACKUP_PID" ]; then
  if wait "$PREDEPLOY_BACKUP_PID"; then
    echo "[INFO] Pre-deploy backup completed during the image build"
    echo "PREDEPLOY_BACKUP_DONE=1"
    echo "PREDEPLOY_BACKUP_OF=$PREDEPLOY_BACKUP_SOURCE"
  else
    echo "[ERROR] Pre-deploy backup failed during the image build" >&2
    exit 1
  fi
fi

python3 - <<'PY'
import json
import os
from pathlib import Path

manifest_path = Path(os.environ["MANIFEST_PATH"])
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
report = {
    **manifest,
    "release_dir": str(Path(".").resolve()),
    "target_dir": Path(".").resolve().parents[1].as_posix(),
    "remote_image_tar": os.environ.get("REMOTE_IMAGE_TAR", ""),
    "docker_builder": {
        "builder_mode": os.environ["DOCKER_BUILDER_MODE"],
        "daemon_endpoint": os.environ["DOCKER_DAEMON_ENDPOINT"],
        "client_version": os.environ["DOCKER_CLIENT_VERSION"],
        "server_version": os.environ["DOCKER_SERVER_VERSION"],
        "legacy_mode_confirmed": os.environ.get("DOCKER_LEGACY_MODE_CONFIRMED") == "1",
    },
    "deployed": False,
    "deploy_after_build": os.environ.get("DEPLOY_AFTER_BUILD", "1") == "1",
}
Path(os.environ["BUILD_REPORT_PATH"]).write_text(
    json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
)
PY

if [ "$DEPLOY_AFTER_BUILD" != "1" ] && [ "$KEEP_REMOTE_TEMP" != "1" ]; then
  rm -rf "$RELEASE_DIR"
fi

if [ "$KEEP_REMOTE_TEMP" != "1" ]; then
  rm -rf "$WORK_ROOT" "$REMOTE_TARBALL"
fi

echo "BUILD_REPORT_PATH=$BUILD_REPORT_PATH"
echo "REMOTE_IMAGE_TAR=$REMOTE_IMAGE_TAR"
""".replace(
            "__CLAIM_ACTIVE_BUILD_MARKER__",
            _build_remote_active_build_marker_shell_command("claim"),
        )
        .replace(
            "__RELEASE_ACTIVE_BUILD_MARKER__",
            _build_remote_active_build_marker_shell_command("release"),
        )
        .replace(
            "__NORMALIZE_RUNTIME_SOURCE_PERMISSIONS__",
            _RUNTIME_SOURCE_PERMISSION_NORMALIZER,
        )
        .replace("__DOCKER_BUILD_PREFLIGHT__", _DOCKER_BUILD_PREFLIGHT)
    )


def _cleanup_remote_build_artifacts(
    ssh: Any,
    *,
    tag: str,
    build_report_path: str,
    remote_image_tar: str | None,
    remote_dir: str,
    target_dir: str,
    timeout: int,
) -> None:
    cleanup_lines = [
        "set -eu",
    ]

    if remote_image_tar:
        cleanup_lines.append(f"rm -f {shlex.quote(remote_image_tar)} 2>/dev/null || true")

    cleanup_lines.extend(
        [
            "rm -f "
            + shlex.quote(build_report_path)
            + " /tmp/agomtradepro-deploy-report.json /tmp/agomtradepro-health.json /tmp/agomtradepro-compose-ps.txt 2>/dev/null || true",
            f"docker image rm -f {shlex.quote(f'agomtradepro-web:{tag}')} 2>/dev/null || true",
            "dangling=$(docker images -f dangling=true -q 2>/dev/null || true)",
            'if [ -n "$dangling" ]; then docker rmi -f $dangling 2>/dev/null || true; fi',
            f"rmdir {shlex.quote(remote_dir)} 2>/dev/null || true",
            f'if [ -d {shlex.quote(target_dir)} ] && [ -z "$(find {shlex.quote(target_dir)} -mindepth 1 -maxdepth 1 2>/dev/null)" ]; then rmdir {shlex.quote(target_dir)} 2>/dev/null || true; fi',
        ]
    )

    _run(ssh, "bash -lc " + shlex.quote("\n".join(cleanup_lines)), timeout=timeout)


def _build_remote_git_clone_build_script() -> str:
    return r"""set -eu

TARGET_DIR="${TARGET_DIR:-/opt/agomtradepro}"
RELEASE_TAG="${RELEASE_TAG:?missing RELEASE_TAG}"
BUILD_REPORT_PATH="${BUILD_REPORT_PATH:?missing BUILD_REPORT_PATH}"
GIT_REPO="${GIT_REPO:?missing GIT_REPO}"
GIT_BRANCH="${GIT_BRANCH:-main}"
KEEP_REMOTE_TEMP="${KEEP_REMOTE_TEMP:-0}"
EXPORT_IMAGE_TAR="${EXPORT_IMAGE_TAR:-1}"
REMOTE_IMAGE_TAR="${REMOTE_IMAGE_TAR:?missing REMOTE_IMAGE_TAR}"
DEPLOY_AFTER_BUILD="${DEPLOY_AFTER_BUILD:-1}"
PREDEPLOY_BACKUP="${PREDEPLOY_BACKUP:-0}"
EXPECTED_SOURCE_COMMIT="${SOURCE_COMMIT:?missing SOURCE_COMMIT}"
export EXPECTED_SOURCE_COMMIT
BUILD_STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
export BUILD_STARTED_AT

command -v docker >/dev/null 2>&1 || { echo "[ERROR] REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED" >&2; exit 1; }
command -v git >/dev/null 2>&1 || { echo "[ERROR] git is required" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "[ERROR] python3 is required" >&2; exit 1; }

python3 - "$EXPECTED_SOURCE_COMMIT" <<'PY'
import re
import sys

source_commit = sys.argv[1]
if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
    raise SystemExit("[ERROR] SOURCE_COMMIT must be an exact lowercase 40-hex Git commit")
PY
__DOCKER_BUILD_PREFLIGHT__

RELEASE_DIR="$TARGET_DIR/releases/source-$RELEASE_TAG"
rm -rf "$RELEASE_DIR"
mkdir -p "$(dirname "$RELEASE_DIR")"

echo "[INFO] Cloning $GIT_REPO branch=$GIT_BRANCH into $RELEASE_DIR"
git clone --depth 1 --branch "$GIT_BRANCH" "$GIT_REPO" "$RELEASE_DIR"
cd "$RELEASE_DIR"
CLONED_SOURCE_COMMIT="$(git rev-parse --verify HEAD)"
python3 - "$CLONED_SOURCE_COMMIT" <<'PY'
import re
import sys

source_commit = sys.argv[1]
if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
    raise SystemExit("[ERROR] SOURCE_COMMIT must be an exact lowercase 40-hex Git commit")
PY
if [ "$CLONED_SOURCE_COMMIT" != "$EXPECTED_SOURCE_COMMIT" ]; then
  echo "[ERROR] cloned source commit does not match requested candidate: cloned=$CLONED_SOURCE_COMMIT expected=$EXPECTED_SOURCE_COMMIT" >&2
  exit 1
fi
SOURCE_COMMIT="$CLONED_SOURCE_COMMIT"
export SOURCE_COMMIT

__NORMALIZE_RUNTIME_SOURCE_PERMISSIONS__

if [ -f docker/entrypoint.prod.sh ]; then sed -i 's/\r$//' docker/entrypoint.prod.sh || true; fi
if [ -f deploy/.env.vps.example ]; then sed -i 's/\r$//' deploy/.env.vps.example || true; fi

if [ ! -f deploy/.env ]; then
  cp deploy/.env.vps.example deploy/.env
fi

PREDEPLOY_BACKUP_PID=""
if [ "$PREDEPLOY_BACKUP" = "1" ] && [ -L "$TARGET_DIR/current" ]; then
  PREDEPLOY_BACKUP_SOURCE="$(readlink -f "$TARGET_DIR/current" 2>/dev/null || true)"
  case "$PREDEPLOY_BACKUP_SOURCE" in
    "$TARGET_DIR"/releases/source-*)
      if [ -d "$PREDEPLOY_BACKUP_SOURCE" ]; then
        echo "[INFO] Starting verified pre-deploy backup in the background while the image builds"
        bash "$RELEASE_DIR/scripts/vps-backup.sh" \
          --target-dir "$PREDEPLOY_BACKUP_SOURCE" \
          --backup-dir "$TARGET_DIR/backups" \
          --keep-days 1 &
        PREDEPLOY_BACKUP_PID=$!
      fi
      ;;
  esac
fi

AVAILABLE_CPUS="$(getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || echo 1)"
case "$AVAILABLE_CPUS" in
  ''|*[!0-9]*)
    AVAILABLE_CPUS=1
    ;;
esac
if [ "$AVAILABLE_CPUS" -le 1 ]; then
  sed -i 's/cpus: 1.5/cpus: 1.0/g' docker/docker-compose.vps.yml
fi

BUILD_LOG=""
cleanup_build_log() {
  if [ -n "${BUILD_LOG:-}" ]; then rm -f "$BUILD_LOG"; fi
}
trap cleanup_build_log EXIT

echo "[INFO] Pruning unused AgomTradePro images before build"
docker_target images --filter 'reference=agomtradepro-web:*' --format '{{.Repository}}:{{.Tag}}' |
while IFS= read -r image_ref; do
  [ -n "$image_ref" ] || continue
  if docker_target ps -a --format '{{.Image}}' | grep -Fqx "$image_ref"; then
    echo "[INFO] Keeping container-referenced image $image_ref"
    continue
  fi
  if docker_target image rm "$image_ref"; then
    echo "[INFO] Removed unused project image $image_ref"
  else
    echo "[WARN] Could not remove project image $image_ref; Docker kept it protected" >&2
  fi
done

MIN_DOCKER_BUILD_FREE_KB=12582912
DOCKER_BUILD_FREE_KB="$(df -Pk /var/lib/docker | awk 'NR == 2 {print $4}')"
case "$DOCKER_BUILD_FREE_KB" in
  ''|*[!0-9]*)
    echo "[ERROR] REHEARSAL_BUILD_DISK_HEADROOM_UNAVAILABLE: could not determine free Docker disk space" >&2
    exit 1
    ;;
esac
if [ "$DOCKER_BUILD_FREE_KB" -lt "$MIN_DOCKER_BUILD_FREE_KB" ]; then
  echo "[ERROR] REHEARSAL_BUILD_DISK_HEADROOM_INSUFFICIENT: Insufficient Docker disk headroom: ${DOCKER_BUILD_FREE_KB} KiB available, ${MIN_DOCKER_BUILD_FREE_KB} KiB required after project image cleanup" >&2
  exit 1
fi
echo "[INFO] Docker build headroom: ${DOCKER_BUILD_FREE_KB} KiB available"

echo "[INFO] Building Docker image agomtradepro-web:$RELEASE_TAG"
BUILD_LOG="$(mktemp /tmp/agomtradepro-docker-build.XXXXXX)"
set -o pipefail
if DOCKER_BUILDKIT=0 docker --context default build --build-arg PIP_OFFLINE_ONLY=0 --build-arg "SOURCE_COMMIT=$SOURCE_COMMIT" -f docker/Dockerfile.prod -t "agomtradepro-web:$RELEASE_TAG" . 2>&1 | tee "$BUILD_LOG"; then
  set +o pipefail
else
  BUILD_EXIT_CODE=$?
  set +o pipefail
  rm -f "$BUILD_LOG"
  echo "[ERROR] REHEARSAL_DOCKER_BUILD_FAILED" >&2
  exit "$BUILD_EXIT_CODE"
fi
if ! grep -Fq 'DEPRECATED: The legacy builder is deprecated' "$BUILD_LOG" ||
   ! grep -Fq 'BuildKit is currently disabled' "$BUILD_LOG"; then
  rm -f "$BUILD_LOG"
  echo "[ERROR] REHEARSAL_DOCKER_BUILDER_MODE_MISMATCH" >&2
  exit 1
fi
rm -f "$BUILD_LOG"
DOCKER_LEGACY_MODE_CONFIRMED=1
export DOCKER_LEGACY_MODE_CONFIRMED
docker_target run --rm --entrypoint python "agomtradepro-web:$RELEASE_TAG" -m compileall -q /app
IMAGE_TAG="agomtradepro-web:$RELEASE_TAG"
IMAGE_ID="$(docker_target image inspect "$IMAGE_TAG" --format '{{.Id}}')"
IMAGE_REVISION="$(docker_target image inspect "$IMAGE_TAG" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')"
if [ "$IMAGE_REVISION" != "$SOURCE_COMMIT" ]; then
  echo "[ERROR] image OCI revision does not match source commit: image=$IMAGE_REVISION source=$SOURCE_COMMIT" >&2
  exit 1
fi
export IMAGE_TAG IMAGE_ID IMAGE_REVISION
BUILD_FINISHED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
export BUILD_FINISHED_AT

MANIFEST_PATH=".agom-release-manifest.json"
export MANIFEST_PATH
python3 - <<'PY'
import json
import os
import re
from datetime import datetime
from pathlib import Path

release_tag = os.environ["RELEASE_TAG"]
source_commit = os.environ["SOURCE_COMMIT"]
image_tag = os.environ["IMAGE_TAG"]
image_id = os.environ["IMAGE_ID"]
build_started_at = os.environ["BUILD_STARTED_AT"]
build_finished_at = os.environ["BUILD_FINISHED_AT"]

if re.fullmatch(r"[0-9]{14}", release_tag) is None:
    raise SystemExit("[ERROR] RELEASE_TAG must be an exact 14-digit UTC deployment tag")
if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
    raise SystemExit("[ERROR] SOURCE_COMMIT must be an exact lowercase 40-hex Git commit")
if image_tag != f"agomtradepro-web:{release_tag}":
    raise SystemExit("[ERROR] image tag does not match release tag")
if re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is None:
    raise SystemExit("[ERROR] Docker image ID is not an exact sha256 identity")
timestamp_format = "%Y-%m-%dT%H:%M:%SZ"
started = datetime.strptime(build_started_at, timestamp_format)
finished = datetime.strptime(build_finished_at, timestamp_format)
if finished < started:
    raise SystemExit("[ERROR] build finish timestamp precedes build start timestamp")

manifest = {
    "version": 1,
    "release_tag": release_tag,
    "source_commit": source_commit,
    "image_tag": image_tag,
    "image_id": image_id,
    "build_started_at": build_started_at,
    "build_finished_at": build_finished_at,
    "source_mode": "git-clone",
}
manifest_path = Path(os.environ["MANIFEST_PATH"])
with manifest_path.open("x", encoding="utf-8", newline="\n") as handle:
    json.dump(manifest, handle, ensure_ascii=True, indent=2, sort_keys=True)
    handle.write("\n")
manifest_path.chmod(0o444)
PY

if [ "$EXPORT_IMAGE_TAR" = "1" ]; then
  IMAGE_BYTES="$(docker_target image inspect "agomtradepro-web:$RELEASE_TAG" --format '{{.Size}}' 2>/dev/null || echo 0)"
  AVAIL_BYTES="$(df -Pk "$(dirname "$REMOTE_IMAGE_TAR")" | awk 'NR==2 {print $4 * 1024}')"
  HEADROOM_BYTES=$((2 * 1024 * 1024 * 1024))
  REQUIRED_BYTES=$((IMAGE_BYTES + HEADROOM_BYTES))
  if [ "$AVAIL_BYTES" -lt "$REQUIRED_BYTES" ]; then
    echo "[ERROR] REHEARSAL_BUILD_DISK_HEADROOM_INSUFFICIENT: insufficient disk space for docker save. available=${AVAIL_BYTES} required=${REQUIRED_BYTES}" >&2
    exit 1
  fi
  mkdir -p "$(dirname "$REMOTE_IMAGE_TAR")"
  rm -f "$REMOTE_IMAGE_TAR"
  docker_target save -o "$REMOTE_IMAGE_TAR" "agomtradepro-web:$RELEASE_TAG"
fi

if [ -n "$PREDEPLOY_BACKUP_PID" ]; then
  if wait "$PREDEPLOY_BACKUP_PID"; then
    echo "[INFO] Pre-deploy backup completed during the image build"
    echo "PREDEPLOY_BACKUP_DONE=1"
    echo "PREDEPLOY_BACKUP_OF=$PREDEPLOY_BACKUP_SOURCE"
  else
    echo "[ERROR] Pre-deploy backup failed during the image build" >&2
    exit 1
  fi
fi

python3 - <<'PY'
import json
import os
from pathlib import Path

manifest_path = Path(os.environ["MANIFEST_PATH"])
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
report = {
    **manifest,
    "release_dir": str(Path(".").resolve()),
    "target_dir": Path(".").resolve().parents[1].as_posix(),
    "remote_image_tar": os.environ.get("REMOTE_IMAGE_TAR", ""),
    "docker_builder": {
        "builder_mode": os.environ["DOCKER_BUILDER_MODE"],
        "daemon_endpoint": os.environ["DOCKER_DAEMON_ENDPOINT"],
        "client_version": os.environ["DOCKER_CLIENT_VERSION"],
        "server_version": os.environ["DOCKER_SERVER_VERSION"],
        "legacy_mode_confirmed": os.environ.get("DOCKER_LEGACY_MODE_CONFIRMED") == "1",
    },
    "deployed": False,
    "deploy_after_build": os.environ.get("DEPLOY_AFTER_BUILD", "1") == "1",
    "git_repo": os.environ.get("GIT_REPO", ""),
    "git_branch": os.environ.get("GIT_BRANCH", "main"),
}
Path(os.environ["BUILD_REPORT_PATH"]).write_text(
    json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
)
PY

echo "BUILD_REPORT_PATH=$BUILD_REPORT_PATH"
echo "REMOTE_IMAGE_TAR=$REMOTE_IMAGE_TAR"
""".replace(
        "__NORMALIZE_RUNTIME_SOURCE_PERMISSIONS__",
        _RUNTIME_SOURCE_PERMISSION_NORMALIZER,
    ).replace("__DOCKER_BUILD_PREFLIGHT__", _DOCKER_BUILD_PREFLIGHT)


def _build_remote_deploy_script() -> str:
    return r"""set -eu

HOST="${HOST:-}"
PORT="${PORT:-}"
TARGET_DIR="${TARGET_DIR:-/opt/agomtradepro}"
RELEASE_TAG="${RELEASE_TAG:?missing RELEASE_TAG}"
ACTION="${ACTION:-fresh}"
DOMAIN="${DOMAIN:-}"
ALLOWED_HOSTS_INPUT="${ALLOWED_HOSTS_INPUT:-}"
WIPE_DOCKER="${WIPE_DOCKER:-0}"
WIPE_VOLUMES="${WIPE_VOLUMES:-0}"
INCLUDE_SQLITE="${INCLUDE_SQLITE:-0}"
ENABLE_RSSHUB="${ENABLE_RSSHUB:-1}"
ENABLE_CELERY="${ENABLE_CELERY:-0}"
SKIP_PREDEPLOY_BACKUP="${SKIP_PREDEPLOY_BACKUP:-0}"
PREDEPLOY_BACKUP_DONE="${PREDEPLOY_BACKUP_DONE:-0}"
PREDEPLOY_BACKUP_OF="${PREDEPLOY_BACKUP_OF:-}"
AUTO_ROLLBACK="${AUTO_ROLLBACK:-1}"
PRESERVE_DATA_CENTER_CATALOG="${PRESERVE_DATA_CENTER_CATALOG:-0}"
RELEASE_REHEARSAL_SHA256="${RELEASE_REHEARSAL_SHA256:?missing RELEASE_REHEARSAL_SHA256}"
REHEARSAL_IMAGE_ID="${REHEARSAL_IMAGE_ID:?missing REHEARSAL_IMAGE_ID}"

command -v docker >/dev/null 2>&1 || { echo "[ERROR] REHEARSAL_DOCKER_ENGINE_PREFLIGHT_FAILED" >&2; exit 1; }
__DOCKER_ENGINE_PREFLIGHT__
if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  echo "[ERROR] docker compose is required" >&2
  exit 1
fi

RELEASE_DIR="$TARGET_DIR/releases/source-$RELEASE_TAG"
[ -d "$RELEASE_DIR" ] || { echo "[ERROR] release dir not found: $RELEASE_DIR" >&2; exit 1; }
MANIFEST_PATH="$RELEASE_DIR/.agom-release-manifest.json"
echo "[INFO] Validating immutable release provenance"
if ! python3 - "$MANIFEST_PATH" "$RELEASE_TAG" "$RELEASE_REHEARSAL_SHA256" "$REHEARSAL_IMAGE_ID" <<'PY'
import json
import re
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

manifest_path = Path(sys.argv[1])
release_tag = sys.argv[2]
rehearsal_sha256 = sys.argv[3]
rehearsal_image_id = sys.argv[4]
if manifest_path.is_symlink() or not manifest_path.is_file():
    raise SystemExit("release manifest must be a regular file")
if stat.S_IMODE(manifest_path.stat().st_mode) != 0o444:
    raise SystemExit("release manifest must be read-only (0444)")
try:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
except (OSError, UnicodeError, json.JSONDecodeError) as exc:
    raise SystemExit(f"release manifest is unreadable: {exc}") from exc
if not isinstance(manifest, dict):
    raise SystemExit("release manifest must be a JSON object")
expected_keys = {
    "version",
    "release_tag",
    "source_commit",
    "image_tag",
    "image_id",
    "build_started_at",
    "build_finished_at",
    "source_mode",
}
if set(manifest) != expected_keys:
    raise SystemExit(f"release manifest must contain exactly {sorted(expected_keys)}")
if type(manifest["version"]) is not int or manifest["version"] != 1:
    raise SystemExit("release manifest version must be integer 1")
string_keys = expected_keys - {"version"}
if any(type(manifest[key]) is not str or not manifest[key] for key in string_keys):
    raise SystemExit("release manifest identity fields must be non-empty strings")
if re.fullmatch(r"[0-9]{14}", release_tag) is None:
    raise SystemExit("release tag must be an exact 14-digit UTC deployment tag")
if manifest["release_tag"] != release_tag:
    raise SystemExit("release manifest tag does not match requested release")
if re.fullmatch(r"[0-9a-f]{40}", manifest["source_commit"]) is None:
    raise SystemExit("release manifest source commit must be exact lowercase 40-hex")
expected_image_tag = f"agomtradepro-web:{release_tag}"
if manifest["image_tag"] != expected_image_tag:
    raise SystemExit("release manifest image tag does not match requested release")
if re.fullmatch(r"sha256:[0-9a-f]{64}", manifest["image_id"]) is None:
    raise SystemExit("release manifest image ID must be an exact sha256 identity")
if manifest["source_mode"] not in {"source-upload", "git-clone"}:
    raise SystemExit("release manifest source mode is unsupported")
timestamp_format = "%Y-%m-%dT%H:%M:%SZ"
for key in ("build_started_at", "build_finished_at"):
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", manifest[key]) is None:
        raise SystemExit(f"release manifest {key} is not an exact UTC timestamp")
started = datetime.strptime(manifest["build_started_at"], timestamp_format)
finished = datetime.strptime(manifest["build_finished_at"], timestamp_format)
if finished < started:
    raise SystemExit("release manifest build timestamps are not monotonic")

image_id = subprocess.check_output(
    ["docker", "image", "inspect", expected_image_tag, "--format", "{{.Id}}"],
    text=True,
).strip()
image_revision = subprocess.check_output(
    [
        "docker",
        "image",
        "inspect",
        expected_image_tag,
        "--format",
        '{{index .Config.Labels "org.opencontainers.image.revision"}}',
    ],
    text=True,
).strip()
if image_id != manifest["image_id"]:
    raise SystemExit("release image ID does not match immutable manifest")
if image_revision != manifest["source_commit"]:
    raise SystemExit("release image OCI revision does not match immutable manifest")
if re.fullmatch(r"[0-9a-f]{64}", rehearsal_sha256) is None:
    raise SystemExit("release rehearsal manifest digest must be exact lowercase SHA-256")
if rehearsal_image_id != image_id:
    raise SystemExit("release rehearsal image ID does not match immutable image")
PY
then
  echo "[ERROR] release provenance validation failed before deployment mutation" >&2
  exit 1
fi
[ ! -L "$TARGET_DIR/.application-release.lock" ] || exit 42
exec 9>>"$TARGET_DIR/.application-release.lock"
flock -n 9 || { echo "[ERROR] Another application deployment is active" >&2; exit 42; }
if [ -e "$TARGET_DIR/.pending-compatible-release" ] || [ -L "$TARGET_DIR/.pending-compatible-release" ]; then
  echo "[ERROR] Complete the recorded schema-specific recovery before another release" >&2
  exit 42
fi
if [ -n "${OBSERVED_ROLLBACK_BASELINE_JSON:-}${OBSERVED_ROLLBACK_BASELINE_SHA256:-}${OBSERVED_ROLLBACK_COMPATIBILITY_JSON:-}${OBSERVED_ROLLBACK_COMPATIBILITY_SHA256:-}" ]; then
  # This candidate owns the one-off numeric legacy path. Never fall through
  # into normal env preparation, generic rollback, migration or pointer logic.
  exec python3 "$RELEASE_DIR/scripts/deploy_legacy_observed_runtime.py"
fi
PREVIOUS_RELEASE=""
if [ -L "$TARGET_DIR/current" ]; then
  PREVIOUS_RELEASE="$(readlink -f "$TARGET_DIR/current" 2>/dev/null || true)"
  TARGET_RELEASES_DIR="$(readlink -f "$TARGET_DIR/releases" 2>/dev/null || true)"
  case "$PREVIOUS_RELEASE" in
    "$TARGET_RELEASES_DIR"/source-*) ;;
    *)
      echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: current release pointer is invalid; deployment stopped before mutation" >&2
      exit 42
      ;;
  esac
elif [ -e "$TARGET_DIR/current" ]; then
  echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: current release path is not an immutable release symlink" >&2
  exit 42
fi
PREVIOUS_IMAGE=""
if [ -n "$PREVIOUS_RELEASE" ]; then
  PREVIOUS_COMPOSE_FILE="$PREVIOUS_RELEASE/docker/docker-compose.vps.yml"
  PREVIOUS_ENV_FILE="$PREVIOUS_RELEASE/deploy/.env"
  if [ ! -f "$PREVIOUS_COMPOSE_FILE" ] || [ ! -f "$PREVIOUS_ENV_FILE" ]; then
    echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: previous release runtime configuration is missing; deployment stopped before mutation" >&2
    exit 42
  fi
  PREVIOUS_POSTGRES_CID="$(docker ps --filter 'label=com.docker.compose.project=agomtradepro' --filter 'label=com.docker.compose.service=postgres' --format '{{.ID}}' 2>/dev/null || true)"
  if [ -z "$PREVIOUS_POSTGRES_CID" ]; then
    echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: current PostgreSQL container is unavailable; migration state is unknown" >&2
    exit 42
  fi
  if [ "$(printf '%s\n' "$PREVIOUS_POSTGRES_CID" | wc -l)" -ne 1 ]; then
    echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: current PostgreSQL container identity is ambiguous" >&2
    exit 42
  fi
  MIGRATION_TABLE_PRESENT="$(docker exec "$PREVIOUS_POSTGRES_CID" sh -c "psql -XAtq -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"SELECT to_regclass('public.django_migrations') IS NOT NULL\"" 2>/dev/null || true)"
  case "$MIGRATION_TABLE_PRESENT" in
    t)
      MIGRATION_0085_PRESENT="$(docker exec "$PREVIOUS_POSTGRES_CID" sh -c "psql -XAtq -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"SELECT EXISTS (SELECT 1 FROM public.django_migrations WHERE app='data_center' AND name='0085_published_market_fact_revisions')\"" 2>/dev/null || true)"
      case "$MIGRATION_0085_PRESENT" in
        t) DATABASE_MIGRATION_0085="applied" ;;
        f) DATABASE_MIGRATION_0085="not_applied" ;;
        *)
          echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: data_center.0085 migration state could not be read" >&2
          exit 42
          ;;
      esac
      MIGRATION_0086_PRESENT="$(docker exec "$PREVIOUS_POSTGRES_CID" sh -c "psql -XAtq -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"SELECT EXISTS (SELECT 1 FROM public.django_migrations WHERE app='data_center' AND name='0086_canonical_publication_scope_blocks')\"" 2>/dev/null || true)"
      case "$MIGRATION_0086_PRESENT" in
        t) DATABASE_MIGRATION_0086="applied" ;;
        f) DATABASE_MIGRATION_0086="not_applied" ;;
        *)
          echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: data_center.0086 migration state could not be read" >&2
          exit 42
          ;;
      esac
      if [ "$DATABASE_MIGRATION_0086" = "applied" ]; then
        SCOPE_BLOCKS_DATABASE_DEFAULT="$(docker exec "$PREVIOUS_POSTGRES_CID" sh -c "psql -XAtq -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='data_center_canonical_publication' AND column_name='scope_blocks') THEN 'missing' WHEN EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='data_center_canonical_publication' AND column_name='scope_blocks' AND data_type='jsonb' AND is_nullable='NO' AND regexp_replace(column_default, '[[:space:]()]', '', 'g')='''[]''::jsonb') THEN 'empty_array' ELSE 'incompatible' END\"" 2>/dev/null || true)"
      else
        SCOPE_BLOCKS_DATABASE_DEFAULT="not_checked"
      fi
      ;;
    *)
      echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: Django migration state could not be read" >&2
      exit 42
      ;;
  esac
  echo "[INFO] Verifying previous release identity and data_center.0085/0086 rollback compatibility"
  if ! python3 "$RELEASE_DIR/scripts/verify_data_center_0085_rollback_compatibility.py" \
    --previous-release "$PREVIOUS_RELEASE" \
    --database-migration-0085 "$DATABASE_MIGRATION_0085" \
    --database-migration-0086 "$DATABASE_MIGRATION_0086" \
    --database-scope-blocks-default "$SCOPE_BLOCKS_DATABASE_DEFAULT"; then
    echo "[ERROR] ROLLBACK_SCHEMA_INCOMPATIBLE: deployment stopped before backup or database migration. Keep the current data intact; deploy a revision-aware rollback release or a forward compatibility release. Do not delete revisions or restore an older database." >&2
    exit 42
  fi
  PREVIOUS_IMAGE="$(grep '^WEB_IMAGE=' "$PREVIOUS_ENV_FILE" | cut -d '=' -f2- || true)"
  if [ "$ACTION" = "upgrade" ] && [ -z "${COMPATIBLE_ROLLBACK_BINDING:-}" ] && [ -f "$TARGET_DIR/.postgres-migration-complete" ]; then
    python3 "$RELEASE_DIR/scripts/compatible_release_rollback.py" guard "$TARGET_DIR" "$RELEASE_TAG"
  fi
else
  echo "[INFO] No current release exists; there is no automatic rollback target to validate"
fi
# Validate before backup, container removal, database migration or pointer changes.
python3 - "$TARGET_DIR" "$RELEASE_DIR" "$PREVIOUS_RELEASE" check <<'PY'
__PROMETHEUS_QUERY_AUTH_PREPARER__
PY
ROLLBACK_READY=0
COMPATIBLE_ROLLBACK_READY=0
DEPLOY_SUCCEEDED=0
OLD_IMAGE_ARCHIVE=""

rollback_deployment() {
  exit_code="$?"
  trap - EXIT
  if [ "$exit_code" -ne 0 ] && [ "$DEPLOY_SUCCEEDED" != "1" ] && [ "$COMPATIBLE_ROLLBACK_READY" = "1" ]; then
    python3 "$RELEASE_DIR/scripts/compatible_release_rollback.py" restore "$TARGET_DIR" "$RELEASE_TAG" || {
      echo "[ERROR] Compatible rollback failed. Keep the database and inspect the recovery record." >&2
      exit 43
    }
    exit "$exit_code"
  fi
  if [ "$exit_code" -ne 0 ] && [ "$DEPLOY_SUCCEEDED" != "1" ] && [ "$AUTO_ROLLBACK" = "1" ] && [ "$ROLLBACK_READY" = "1" ] && [ -n "$PREVIOUS_RELEASE" ] && [ -d "$PREVIOUS_RELEASE" ]; then
    echo "[WARN] Deployment failed; restoring previous release $PREVIOUS_RELEASE" >&2
    if [ -n "$OLD_IMAGE_ARCHIVE" ] && [ -f "$OLD_IMAGE_ARCHIVE" ]; then
      docker load -i "$OLD_IMAGE_ARCHIVE" >/dev/null 2>&1 || true
    fi
    rm -f "$TARGET_DIR/.current-rollback"
    ln -s "$PREVIOUS_RELEASE" "$TARGET_DIR/.current-rollback"
    mv -Tf "$TARGET_DIR/.current-rollback" "$TARGET_DIR/current"
    cd "$PREVIOUS_RELEASE"
    $COMPOSE -p agomtradepro -f docker/docker-compose.vps.yml --env-file deploy/.env down --remove-orphans >/dev/null 2>&1 || true
    rollback_started=0
    rollback_attempt=1
    while [ "$rollback_attempt" -le 3 ]; do
      if $COMPOSE -p agomtradepro -f docker/docker-compose.vps.yml --env-file deploy/.env up -d; then
        rollback_started=1
        break
      fi
      echo "[WARN] Previous release start attempt $rollback_attempt failed" >&2
      rollback_attempt=$((rollback_attempt + 1))
      sleep 3
    done
    rollback_verified=0
    if [ "$rollback_started" = "1" ]; then
      rollback_check=1
      while [ "$rollback_check" -le 30 ]; do
        required_services_ready=1
        for rollback_service in postgres redis web caddy; do
          rollback_cid="$($COMPOSE -p agomtradepro -f docker/docker-compose.vps.yml --env-file deploy/.env ps -q "$rollback_service" 2>/dev/null || true)"
          if [ -z "$rollback_cid" ] || [ "$(docker inspect -f '{{.State.Running}}' "$rollback_cid" 2>/dev/null || true)" != "true" ]; then
            required_services_ready=0
            break
          fi
        done
        if [ "$required_services_ready" = "1" ] && $COMPOSE -p agomtradepro -f docker/docker-compose.vps.yml --env-file deploy/.env exec -T web python -c "import urllib.request; response = urllib.request.urlopen('http://127.0.0.1:8000/api/health/', timeout=10); raise SystemExit(0 if response.status == 200 else 1)" >/dev/null 2>&1; then
          rollback_verified=1
          break
        fi
        rollback_check=$((rollback_check + 1))
        sleep 2
      done
    fi
    if [ -f scripts/publish-tui-release.sh ]; then
      if ! $COMPOSE -p agomtradepro -f docker/docker-compose.vps.yml --env-file deploy/.env run --rm --no-deps web sh scripts/publish-tui-release.sh "rollback-$(basename "$PREVIOUS_RELEASE")"; then
        echo "[ERROR] Previous release TUI registry restore failed" >&2
      fi
    elif [ -f config/tui/published/tui_operation_graph.published.json ]; then
      if ! $COMPOSE -p agomtradepro -f docker/docker-compose.vps.yml --env-file deploy/.env run --rm --no-deps web python tui-metadata-compiler/scripts/publish_tui_metadata.py config/tui/published/tui_operation_graph.published.json --approve --generation-source mixed --backend-version "rollback-$(basename "$PREVIOUS_RELEASE")" --review-note "Automatic rollback publish $(basename "$PREVIOUS_RELEASE")"; then
        echo "[ERROR] Previous release TUI registry restore failed" >&2
      fi
    else
      echo "[ERROR] Previous release has no reviewed TUI metadata artifact" >&2
    fi
    if [ "$rollback_verified" = "1" ]; then
      echo "[WARN] Previous release restore verified" >&2
    else
      echo "[ERROR] Automatic rollback failed service and health verification; operator recovery is required" >&2
      $COMPOSE -p agomtradepro -f docker/docker-compose.vps.yml --env-file deploy/.env ps >&2 || true
    fi
  fi
  [ -z "$OLD_IMAGE_ARCHIVE" ] || rm -f "$OLD_IMAGE_ARCHIVE" 2>/dev/null || true
  exit "$exit_code"
}
trap rollback_deployment EXIT
cd "$RELEASE_DIR"
if [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then
  # This upgrade changes application code on the current production route.
  # Start with the active configuration, including queues and feature flags.
  [ "$PREVIOUS_RELEASE" != "$RELEASE_DIR" ] || exit 42
  [ -f "$PREVIOUS_ENV_FILE" ] && [ ! -L "$PREVIOUS_ENV_FILE" ] && [ ! -L deploy/.env ] || exit 42
  install -m 600 "$PREVIOUS_ENV_FILE" deploy/.env
fi

get_env_kv() {
  key="$1"
  file="$2"
  [ -f "$file" ] || return 0
  grep "^${key}=" "$file" | tail -n 1 | cut -d '=' -f2- || true
}

remove_env_kv() {
  key="$1"
  if [ -f deploy/.env ]; then
    sed -i "/^${key}=.*/d" deploy/.env
  fi
}

csv_merge_unique() {
  python3 - "$@" <<'PY'
import sys

seen = []
for value in sys.argv[1:]:
    for raw_item in value.split(","):
        item = raw_item.strip()
        if not item or "your-vps-ip" in item:
            continue
        if item not in seen:
            seen.append(item)
print(",".join(seen))
PY
}

origin_list_is_stale() {
  value="$1"
  python3 - "$value" "$HOST" <<'PY'
import sys

value = (sys.argv[1] or "").strip()
host = (sys.argv[2] or "").strip()
items = [item.strip() for item in value.split(",") if item.strip()]
if not items:
    raise SystemExit(0)
if any("your-vps-ip" in item for item in items):
    raise SystemExit(0)
baseline = {
    "http://127.0.0.1:8000",
    "http://localhost:8000",
}
if host:
    baseline.add(f"http://{host}:8000")
if set(items).issubset(baseline):
    raise SystemExit(0)
raise SystemExit(1)
PY
}

# Preserve keys from previous deployment before wiping
OLD_SECRET_KEY=""
OLD_ENCRYPTION_KEY=""
OLD_DOMAIN=""
OLD_ALLOWED_HOSTS=""
OLD_SECURE_SSL_REDIRECT_EXEMPT_HOSTS=""
OLD_CORS_ALLOWED_ORIGINS=""
OLD_CSRF_TRUSTED_ORIGINS=""
OLD_CADDY_HTTP_PORT=""
OLD_CADDY_HTTPS_PORT=""
OLD_APP_BASE_URL=""
OLD_AGOMTRADEPRO_BASE_URL=""
OLD_AGOMTRADEPRO_API_TOKEN=""
OLD_AGOMTRADEPRO_USERNAME=""
OLD_AGOMTRADEPRO_PASSWORD=""
OLD_TUSHARE_TOKEN=""
OLD_TUSHARE_HTTP_URL=""
OLD_TUSHARE_REQUEST_MODE=""
OLD_TUSHARE_GATEWAY_UPSTREAM=""
OLD_TUSHARE_GATEWAY_ALLOWED_IP=""
OLD_POSTGRES_DB=""
OLD_POSTGRES_USER=""
OLD_POSTGRES_PASSWORD=""
SECRETS_FILE="$TARGET_DIR/secrets.env"
mkdir -p "$TARGET_DIR" "$TARGET_DIR/backups"
chmod 700 "$TARGET_DIR" "$TARGET_DIR/backups"
touch "$SECRETS_FILE"
chmod 600 "$SECRETS_FILE"
_read_old_keys() {
  _src="$1"
  if [ ! -f "$_src" ]; then return; fi
  [ -z "$OLD_SECRET_KEY" ] && OLD_SECRET_KEY="$(get_env_kv SECRET_KEY "$_src")"
  [ -z "$OLD_ENCRYPTION_KEY" ] && OLD_ENCRYPTION_KEY="$(get_env_kv AGOMTRADEPRO_ENCRYPTION_KEY "$_src")"
  [ -z "$OLD_DOMAIN" ] && OLD_DOMAIN="$(get_env_kv DOMAIN "$_src")"
  [ -z "$OLD_ALLOWED_HOSTS" ] && OLD_ALLOWED_HOSTS="$(get_env_kv ALLOWED_HOSTS "$_src")"
  [ -z "$OLD_SECURE_SSL_REDIRECT_EXEMPT_HOSTS" ] && OLD_SECURE_SSL_REDIRECT_EXEMPT_HOSTS="$(get_env_kv SECURE_SSL_REDIRECT_EXEMPT_HOSTS "$_src")"
  [ -z "$OLD_CORS_ALLOWED_ORIGINS" ] && OLD_CORS_ALLOWED_ORIGINS="$(get_env_kv CORS_ALLOWED_ORIGINS "$_src")"
  [ -z "$OLD_CSRF_TRUSTED_ORIGINS" ] && OLD_CSRF_TRUSTED_ORIGINS="$(get_env_kv CSRF_TRUSTED_ORIGINS "$_src")"
  [ -z "$OLD_CADDY_HTTP_PORT" ] && OLD_CADDY_HTTP_PORT="$(get_env_kv CADDY_HTTP_PORT "$_src")"
  [ -z "$OLD_CADDY_HTTPS_PORT" ] && OLD_CADDY_HTTPS_PORT="$(get_env_kv CADDY_HTTPS_PORT "$_src")"
  [ -z "$OLD_APP_BASE_URL" ] && OLD_APP_BASE_URL="$(get_env_kv APP_BASE_URL "$_src")"
  [ -z "$OLD_AGOMTRADEPRO_BASE_URL" ] && OLD_AGOMTRADEPRO_BASE_URL="$(get_env_kv AGOMTRADEPRO_BASE_URL "$_src")"
  [ -z "$OLD_AGOMTRADEPRO_API_TOKEN" ] && OLD_AGOMTRADEPRO_API_TOKEN="$(get_env_kv AGOMTRADEPRO_API_TOKEN "$_src")"
  [ -z "$OLD_AGOMTRADEPRO_USERNAME" ] && OLD_AGOMTRADEPRO_USERNAME="$(get_env_kv AGOMTRADEPRO_USERNAME "$_src")"
  [ -z "$OLD_AGOMTRADEPRO_PASSWORD" ] && OLD_AGOMTRADEPRO_PASSWORD="$(get_env_kv AGOMTRADEPRO_PASSWORD "$_src")"
  [ -z "$OLD_TUSHARE_TOKEN" ] && OLD_TUSHARE_TOKEN="$(get_env_kv TUSHARE_TOKEN "$_src")"
  [ -z "$OLD_TUSHARE_HTTP_URL" ] && OLD_TUSHARE_HTTP_URL="$(get_env_kv TUSHARE_HTTP_URL "$_src")"
  [ -z "$OLD_TUSHARE_REQUEST_MODE" ] && OLD_TUSHARE_REQUEST_MODE="$(get_env_kv TUSHARE_REQUEST_MODE "$_src")"
  [ -z "$OLD_TUSHARE_GATEWAY_UPSTREAM" ] && OLD_TUSHARE_GATEWAY_UPSTREAM="$(get_env_kv TUSHARE_GATEWAY_UPSTREAM "$_src")"
  [ -z "$OLD_TUSHARE_GATEWAY_ALLOWED_IP" ] && OLD_TUSHARE_GATEWAY_ALLOWED_IP="$(get_env_kv TUSHARE_GATEWAY_ALLOWED_IP "$_src")"
  [ -z "$OLD_POSTGRES_DB" ] && OLD_POSTGRES_DB="$(get_env_kv POSTGRES_DB "$_src")"
  [ -z "$OLD_POSTGRES_USER" ] && OLD_POSTGRES_USER="$(get_env_kv POSTGRES_USER "$_src")"
  [ -z "$OLD_POSTGRES_PASSWORD" ] && OLD_POSTGRES_PASSWORD="$(get_env_kv POSTGRES_PASSWORD "$_src")"
  return 0
}
if [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then _read_old_keys "$PREVIOUS_ENV_FILE"; fi
_read_old_keys "$SECRETS_FILE"
_read_old_keys "$TARGET_DIR/current/deploy/.env"
if [ -n "$OLD_ENCRYPTION_KEY" ]; then
  echo "[INFO] Found existing AGOMTRADEPRO_ENCRYPTION_KEY, will reuse"
fi

if [ "$ACTION" = "upgrade" ] && [ ! -d "$PREVIOUS_RELEASE" ]; then
  echo "[ERROR] Upgrade requires an existing release to back up" >&2
  exit 42
fi
if [ -n "$PREVIOUS_RELEASE" ] && [ -d "$PREVIOUS_RELEASE" ]; then
  if [ "$SKIP_PREDEPLOY_BACKUP" = "1" ]; then
    [ "$ACTION" != "upgrade" ] && [ -z "${COMPATIBLE_ROLLBACK_BINDING:-}" ] || exit 42
    echo "[WARN] Pre-deploy backup skipped by explicit emergency option" >&2
  elif [ "$PREDEPLOY_BACKUP_DONE" = "1" ] && [ "$PREDEPLOY_BACKUP_OF" = "$PREVIOUS_RELEASE" ]; then
    [ "$ACTION" != "upgrade" ] && [ -z "${COMPATIBLE_ROLLBACK_BINDING:-}" ] || exit 42
    echo "[INFO] Pre-deploy backup was already completed during the image build"
  else
    echo "[INFO] Creating verified pre-deploy backup"
    backup_dir="$TARGET_DIR/backups"
    if [ "$ACTION" = "upgrade" ] || [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then
      # The backup script prunes its own directory. Never give it the shared
      # database or a prior attempt's recovery point during an upgrade.
      backup_dir="$TARGET_DIR/backups-predeploy-$RELEASE_TAG"
      mkdir -m 700 -- "$backup_dir"
    fi
    bash "$RELEASE_DIR/scripts/vps-backup.sh" \
      --target-dir "$PREVIOUS_RELEASE" \
      --backup-dir "$backup_dir" \
      --keep-days 1
    if [ "$ACTION" = "upgrade" ]; then
      python3 "$RELEASE_DIR/scripts/compatible_release_rollback.py" verify-staged-backup "$TARGET_DIR" "$RELEASE_TAG"
    fi
  fi
  if [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then
    PRE_UPGRADE_PREVIOUS="$(readlink -f "$TARGET_DIR/previous" 2>/dev/null || true)"
    if [ ! -L "$TARGET_DIR/previous" ]; then PRE_UPGRADE_PREVIOUS=""; fi
    export PRE_UPGRADE_PREVIOUS
  else
    # A prior interrupted deploy can leave the staging path as a directory;
    # remove that exact disposable staging path before recreating the symlink.
    rm -rf "$TARGET_DIR/.previous-next"
    ln -s "$PREVIOUS_RELEASE" "$TARGET_DIR/.previous-next"
    # GNU mv may follow an existing destination symlink instead of replacing
    # the link itself.  Replace only a symlink (including a broken one); never
    # recursively remove an unexpected real directory at this control path.
    if [ -e "$TARGET_DIR/previous" ] && [ ! -L "$TARGET_DIR/previous" ]; then
      echo "[ERROR] refusing to replace non-symlink previous path: $TARGET_DIR/previous" >&2
      exit 1
    fi
    rm -f "$TARGET_DIR/previous"
    mv -T "$TARGET_DIR/.previous-next" "$TARGET_DIR/previous"
  fi
  if [ -z "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then ROLLBACK_READY=1; fi
fi

# Persist outside releases and restore both candidate and rollback env files.
python3 - "$TARGET_DIR" "$RELEASE_DIR" "$PREVIOUS_RELEASE" stage <<'PY'
__PROMETHEUS_QUERY_AUTH_PREPARER__
PY
if [ "$WIPE_DOCKER" = "1" ]; then
  SAVED_IMAGE=""
  if docker image inspect "agomtradepro-web:$RELEASE_TAG" >/dev/null 2>&1; then
    SAVED_IMAGE="/tmp/agomtradepro-web-saved-$RELEASE_TAG.tar"
    docker save -o "$SAVED_IMAGE" "agomtradepro-web:$RELEASE_TAG"
  fi
  if [ -n "$PREVIOUS_IMAGE" ] && docker image inspect "$PREVIOUS_IMAGE" >/dev/null 2>&1; then
    OLD_IMAGE_ARCHIVE="/tmp/agomtradepro-previous-image-$RELEASE_TAG.tar"
    docker save -o "$OLD_IMAGE_ARCHIVE" "$PREVIOUS_IMAGE"
  fi
  docker ps -aq | xargs -r docker rm -f || true
  if [ "$WIPE_VOLUMES" = "1" ]; then
    echo "[INFO] Wiping all Docker resources including volumes (DATA WILL BE LOST)"
    docker system prune -af --volumes || true
  else
    echo "[INFO] Wiping containers and images (preserving data volumes)"
    docker system prune -af || true
  fi
  rm -rf "$TARGET_DIR/current" || true
  if [ -n "$SAVED_IMAGE" ] && [ -f "$SAVED_IMAGE" ]; then
    docker load -i "$SAVED_IMAGE"
    rm -f "$SAVED_IMAGE"
  fi
fi

SECRET_KEY="$(grep '^SECRET_KEY=' deploy/.env | cut -d '=' -f2- || true)"
if [ -z "$SECRET_KEY" ] || [ "$SECRET_KEY" = "change-this-to-a-strong-secret" ] || printf '%s' "$SECRET_KEY" | grep -qi 'django-insecure'; then
  if [ -n "$OLD_SECRET_KEY" ]; then
    SECRET_KEY="$OLD_SECRET_KEY"
  else
    SECRET_KEY="$(python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(50))
PY
)"
  fi
fi

if grep -q '^SECRET_KEY=' deploy/.env; then
  sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$SECRET_KEY|" deploy/.env
else
  printf '\nSECRET_KEY=%s\n' "$SECRET_KEY" >> deploy/.env
fi

if [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then
  AGOM_KEY="$(get_env_kv AGOMTRADEPRO_ENCRYPTION_KEY "$PREVIOUS_ENV_FILE")"
  if [ -z "$AGOM_KEY" ]; then
    echo "[ERROR] The serving release field encryption key is required for a compatible upgrade" >&2
    exit 42
  fi
elif [ -n "${PRESET_ENCRYPTION_KEY:-}" ]; then
  AGOM_KEY="$PRESET_ENCRYPTION_KEY"
else
  AGOM_KEY="$(grep '^AGOMTRADEPRO_ENCRYPTION_KEY=' deploy/.env | cut -d '=' -f2- || true)"
  if [ -z "$AGOM_KEY" ] && [ -n "$OLD_ENCRYPTION_KEY" ]; then
    AGOM_KEY="$OLD_ENCRYPTION_KEY"
    echo "[INFO] Reused AGOMTRADEPRO_ENCRYPTION_KEY from previous deployment"
  fi
  if [ -z "$AGOM_KEY" ]; then
    AGOM_KEY="$(python3 - <<'PY'
from cryptography.fernet import Fernet
print(Fernet.generate_key().decode())
PY
)"
    echo "[INFO] Auto-generated new AGOMTRADEPRO_ENCRYPTION_KEY (no previous key found)"
    echo "[WARN] Save this key! You will need it to decrypt existing API keys."
  fi
fi

if grep -q '^AGOMTRADEPRO_ENCRYPTION_KEY=' deploy/.env; then
  sed -i "s|^AGOMTRADEPRO_ENCRYPTION_KEY=.*|AGOMTRADEPRO_ENCRYPTION_KEY=$AGOM_KEY|" deploy/.env
else
  printf '\nAGOMTRADEPRO_ENCRYPTION_KEY=%s\n' "$AGOM_KEY" >> deploy/.env
fi

_persist_secrets_env() {
  key="$1"
  value="$2"
  if grep -q "^${key}=" "$SECRETS_FILE" 2>/dev/null; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$SECRETS_FILE"
  else
    printf '%s=%s\n' "$key" "$value" >> "$SECRETS_FILE"
  fi
  chmod 600 "$SECRETS_FILE"
}
_persist_secrets_env "SECRET_KEY" "$SECRET_KEY"
_persist_secrets_env "AGOMTRADEPRO_ENCRYPTION_KEY" "$AGOM_KEY"

set_env_kv() {
  key="$1"
  value="$2"
  if grep -q "^${key}=" deploy/.env; then
    sed -i "s|^${key}=.*|${key}=${value}|" deploy/.env
  else
    printf '\n%s=%s\n' "$key" "$value" >> deploy/.env
  fi
}

POSTGRES_DB_VALUE="$(get_env_kv POSTGRES_DB deploy/.env)"
POSTGRES_USER_VALUE="$(get_env_kv POSTGRES_USER deploy/.env)"
POSTGRES_PASSWORD_VALUE="$(get_env_kv POSTGRES_PASSWORD deploy/.env)"
[ -n "$OLD_POSTGRES_DB" ] && POSTGRES_DB_VALUE="$OLD_POSTGRES_DB"
[ -n "$OLD_POSTGRES_USER" ] && POSTGRES_USER_VALUE="$OLD_POSTGRES_USER"
[ -n "$OLD_POSTGRES_PASSWORD" ] && POSTGRES_PASSWORD_VALUE="$OLD_POSTGRES_PASSWORD"
[ -n "$POSTGRES_DB_VALUE" ] || POSTGRES_DB_VALUE="agomtradepro"
[ -n "$POSTGRES_USER_VALUE" ] || POSTGRES_USER_VALUE="agomtradepro"
case "$POSTGRES_PASSWORD_VALUE" in
  ""|change-this-*|changeme|example|placeholder)
    POSTGRES_PASSWORD_VALUE="$(python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(32))
PY
)"
    ;;
esac

set_env_kv "POSTGRES_DB" "$POSTGRES_DB_VALUE"
set_env_kv "POSTGRES_USER" "$POSTGRES_USER_VALUE"
set_env_kv "POSTGRES_PASSWORD" "$POSTGRES_PASSWORD_VALUE"
python3 scripts/ensure_vps_postgres_role_env.py \
  --env-file deploy/.env \
  --secrets-file "$SECRETS_FILE"
# Deployment-only checks and mutations run explicitly below. Persist zeroes so
# a routine web-container restart stays fast and never repeats them because an
# older release left opt-in flags enabled in deploy/.env.
set_env_kv "AGOMTRADEPRO_CHECK_DEPLOY_ON_START" "0"
set_env_kv "AGOMTRADEPRO_AUTO_MIGRATE_ON_START" "0"
set_env_kv "AGOMTRADEPRO_BOOTSTRAP_ON_START" "0"
set_env_kv "AGOMTRADEPRO_COLLECTSTATIC_ON_START" "0"
set_env_kv "AGOMTRADEPRO_SETUP_SCHEDULE_ON_START" "0"
set_env_kv "AGOMTRADEPRO_ENSURE_SUPERUSER_ON_START" "0"
_persist_secrets_env "POSTGRES_DB" "$POSTGRES_DB_VALUE"
_persist_secrets_env "POSTGRES_USER" "$POSTGRES_USER_VALUE"
_persist_secrets_env "POSTGRES_PASSWORD" "$POSTGRES_PASSWORD_VALUE"

EFFECTIVE_DOMAIN="$DOMAIN"
if [ -z "$EFFECTIVE_DOMAIN" ] && [ -n "$OLD_DOMAIN" ]; then
  EFFECTIVE_DOMAIN="$OLD_DOMAIN"
fi

if [ -n "$EFFECTIVE_DOMAIN" ]; then
  set_env_kv "DOMAIN" "$EFFECTIVE_DOMAIN"
  _persist_secrets_env "DOMAIN" "$EFFECTIVE_DOMAIN"
  SITE_ADDR="$EFFECTIVE_DOMAIN"
else
  remove_env_kv "DOMAIN"
  SITE_ADDR=":80"
fi

if [ -n "$EFFECTIVE_DOMAIN" ]; then
  # Caddy owns the edge redirect. Keeping Django redirect disabled preserves
  # internal service-to-service HTTP while SECURE_PROXY_SSL_HEADER still lets
  # SecurityMiddleware publish HSTS and related headers on public HTTPS.
  set_env_kv "SECURE_SSL_REDIRECT" "False"
  set_env_kv "SESSION_COOKIE_SECURE" "True"
  set_env_kv "CSRF_COOKIE_SECURE" "True"
  set_env_kv "SECURE_HSTS_SECONDS" "31536000"
  set_env_kv "SECURE_HSTS_INCLUDE_SUBDOMAINS" "True"
  set_env_kv "SECURE_HSTS_PRELOAD" "True"
  set_env_kv "CORS_ALLOW_ALL_ORIGINS" "False"
else
  set_env_kv "SECURE_SSL_REDIRECT" "False"
  set_env_kv "SESSION_COOKIE_SECURE" "False"
  set_env_kv "CSRF_COOKIE_SECURE" "False"
  set_env_kv "SECURE_HSTS_SECONDS" "0"
  set_env_kv "SECURE_HSTS_INCLUDE_SUBDOMAINS" "False"
  set_env_kv "SECURE_HSTS_PRELOAD" "False"
fi

if [ -n "$EFFECTIVE_DOMAIN" ]; then
  AUTO_ALLOWED_HOSTS="$EFFECTIVE_DOMAIN,127.0.0.1,localhost,$HOST,web"
else
  AUTO_ALLOWED_HOSTS="127.0.0.1,localhost,$HOST,web"
fi

if [ -n "$ALLOWED_HOSTS_INPUT" ]; then
  EFFECTIVE_ALLOWED_HOSTS="$(csv_merge_unique "$ALLOWED_HOSTS_INPUT" "$AUTO_ALLOWED_HOSTS")"
elif [ -n "$OLD_ALLOWED_HOSTS" ]; then
  EFFECTIVE_ALLOWED_HOSTS="$(csv_merge_unique "$OLD_ALLOWED_HOSTS" "$AUTO_ALLOWED_HOSTS")"
else
  EFFECTIVE_ALLOWED_HOSTS="$AUTO_ALLOWED_HOSTS"
fi

set_env_kv "ALLOWED_HOSTS" "$EFFECTIVE_ALLOWED_HOSTS"

AUTO_SECURE_SSL_REDIRECT_EXEMPT_HOSTS="127.0.0.1,localhost,web"
if [ -n "$OLD_SECURE_SSL_REDIRECT_EXEMPT_HOSTS" ]; then
  EFFECTIVE_SECURE_SSL_REDIRECT_EXEMPT_HOSTS="$(
    csv_merge_unique "$OLD_SECURE_SSL_REDIRECT_EXEMPT_HOSTS" "$AUTO_SECURE_SSL_REDIRECT_EXEMPT_HOSTS"
  )"
else
  EFFECTIVE_SECURE_SSL_REDIRECT_EXEMPT_HOSTS="$AUTO_SECURE_SSL_REDIRECT_EXEMPT_HOSTS"
fi
set_env_kv "SECURE_SSL_REDIRECT_EXEMPT_HOSTS" "$EFFECTIVE_SECURE_SSL_REDIRECT_EXEMPT_HOSTS"

if [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then
  # deploy/.env already contains the serving SDK settings, including empty values.
  unset AGOMTRADEPRO_BASE_URL AGOMTRADEPRO_API_TOKEN AGOMTRADEPRO_USERNAME AGOMTRADEPRO_PASSWORD
else
  EFFECTIVE_AGOMTRADEPRO_BASE_URL="${AGOMTRADEPRO_BASE_URL:-}"
  if [ -z "$EFFECTIVE_AGOMTRADEPRO_BASE_URL" ] && [ -n "$OLD_AGOMTRADEPRO_BASE_URL" ]; then
    EFFECTIVE_AGOMTRADEPRO_BASE_URL="$OLD_AGOMTRADEPRO_BASE_URL"
  fi
  if [ -z "$EFFECTIVE_AGOMTRADEPRO_BASE_URL" ]; then
    EFFECTIVE_AGOMTRADEPRO_BASE_URL="http://web:8000"
  fi
  set_env_kv "AGOMTRADEPRO_BASE_URL" "$EFFECTIVE_AGOMTRADEPRO_BASE_URL"
  _persist_secrets_env "AGOMTRADEPRO_BASE_URL" "$EFFECTIVE_AGOMTRADEPRO_BASE_URL"

  EFFECTIVE_AGOMTRADEPRO_API_TOKEN="${AGOMTRADEPRO_API_TOKEN:-}"
  if [ -z "${AGOMTRADEPRO_API_TOKEN+x}" ] && [ -n "$OLD_AGOMTRADEPRO_API_TOKEN" ]; then
    EFFECTIVE_AGOMTRADEPRO_API_TOKEN="$OLD_AGOMTRADEPRO_API_TOKEN"
  fi
  set_env_kv "AGOMTRADEPRO_API_TOKEN" "$EFFECTIVE_AGOMTRADEPRO_API_TOKEN"
  _persist_secrets_env "AGOMTRADEPRO_API_TOKEN" "$EFFECTIVE_AGOMTRADEPRO_API_TOKEN"

  EFFECTIVE_AGOMTRADEPRO_USERNAME="${AGOMTRADEPRO_USERNAME:-}"
  if [ -z "${AGOMTRADEPRO_USERNAME+x}" ] && [ -n "$OLD_AGOMTRADEPRO_USERNAME" ]; then
    EFFECTIVE_AGOMTRADEPRO_USERNAME="$OLD_AGOMTRADEPRO_USERNAME"
  fi
  set_env_kv "AGOMTRADEPRO_USERNAME" "$EFFECTIVE_AGOMTRADEPRO_USERNAME"
  _persist_secrets_env "AGOMTRADEPRO_USERNAME" "$EFFECTIVE_AGOMTRADEPRO_USERNAME"

  EFFECTIVE_AGOMTRADEPRO_PASSWORD="${AGOMTRADEPRO_PASSWORD:-}"
  if [ -z "${AGOMTRADEPRO_PASSWORD+x}" ] && [ -n "$OLD_AGOMTRADEPRO_PASSWORD" ]; then
    EFFECTIVE_AGOMTRADEPRO_PASSWORD="$OLD_AGOMTRADEPRO_PASSWORD"
  fi
  set_env_kv "AGOMTRADEPRO_PASSWORD" "$EFFECTIVE_AGOMTRADEPRO_PASSWORD"
  _persist_secrets_env "AGOMTRADEPRO_PASSWORD" "$EFFECTIVE_AGOMTRADEPRO_PASSWORD"
fi

EFFECTIVE_TUSHARE_TOKEN="${TUSHARE_TOKEN:-}"
if [ -z "$EFFECTIVE_TUSHARE_TOKEN" ] && [ -n "$OLD_TUSHARE_TOKEN" ]; then
  EFFECTIVE_TUSHARE_TOKEN="$OLD_TUSHARE_TOKEN"
fi
EFFECTIVE_TUSHARE_HTTP_URL="${TUSHARE_HTTP_URL:-}"
if [ -z "$EFFECTIVE_TUSHARE_HTTP_URL" ] && [ -n "$OLD_TUSHARE_HTTP_URL" ]; then
  EFFECTIVE_TUSHARE_HTTP_URL="$OLD_TUSHARE_HTTP_URL"
fi
EFFECTIVE_TUSHARE_REQUEST_MODE="${TUSHARE_REQUEST_MODE:-sdk_path}"
if [ -z "${TUSHARE_REQUEST_MODE:-}" ] && [ -n "$OLD_TUSHARE_REQUEST_MODE" ]; then
  EFFECTIVE_TUSHARE_REQUEST_MODE="$OLD_TUSHARE_REQUEST_MODE"
fi
set_env_kv "TUSHARE_TOKEN" "$EFFECTIVE_TUSHARE_TOKEN"
set_env_kv "TUSHARE_HTTP_URL" "$EFFECTIVE_TUSHARE_HTTP_URL"
set_env_kv "TUSHARE_REQUEST_MODE" "$EFFECTIVE_TUSHARE_REQUEST_MODE"
_persist_secrets_env "TUSHARE_TOKEN" "$EFFECTIVE_TUSHARE_TOKEN"
_persist_secrets_env "TUSHARE_HTTP_URL" "$EFFECTIVE_TUSHARE_HTTP_URL"
_persist_secrets_env "TUSHARE_REQUEST_MODE" "$EFFECTIVE_TUSHARE_REQUEST_MODE"

EFFECTIVE_TUSHARE_GATEWAY_UPSTREAM="${TUSHARE_GATEWAY_UPSTREAM:-}"
if [ -z "$EFFECTIVE_TUSHARE_GATEWAY_UPSTREAM" ] && [ -n "$OLD_TUSHARE_GATEWAY_UPSTREAM" ]; then
  EFFECTIVE_TUSHARE_GATEWAY_UPSTREAM="$OLD_TUSHARE_GATEWAY_UPSTREAM"
fi
EFFECTIVE_TUSHARE_GATEWAY_ALLOWED_IP="${TUSHARE_GATEWAY_ALLOWED_IP:-}"
if [ -z "$EFFECTIVE_TUSHARE_GATEWAY_ALLOWED_IP" ] && [ -n "$OLD_TUSHARE_GATEWAY_ALLOWED_IP" ]; then
  EFFECTIVE_TUSHARE_GATEWAY_ALLOWED_IP="$OLD_TUSHARE_GATEWAY_ALLOWED_IP"
fi
if [ -n "$EFFECTIVE_TUSHARE_GATEWAY_UPSTREAM" ]; then
  set_env_kv "TUSHARE_GATEWAY_UPSTREAM" "$EFFECTIVE_TUSHARE_GATEWAY_UPSTREAM"
  _persist_secrets_env "TUSHARE_GATEWAY_UPSTREAM" "$EFFECTIVE_TUSHARE_GATEWAY_UPSTREAM"
fi
if [ -n "$EFFECTIVE_TUSHARE_GATEWAY_ALLOWED_IP" ]; then
  set_env_kv "TUSHARE_GATEWAY_ALLOWED_IP" "$EFFECTIVE_TUSHARE_GATEWAY_ALLOWED_IP"
  _persist_secrets_env "TUSHARE_GATEWAY_ALLOWED_IP" "$EFFECTIVE_TUSHARE_GATEWAY_ALLOWED_IP"
fi

if grep -q '^WEB_IMAGE=' deploy/.env; then
  sed -i "s|^WEB_IMAGE=.*|WEB_IMAGE=agomtradepro-web:$RELEASE_TAG|" deploy/.env
else
  printf '\nWEB_IMAGE=agomtradepro-web:%s\n' "$RELEASE_TAG" >> deploy/.env
fi

if grep -q '^ENABLE_RSSHUB=' deploy/.env; then
  sed -i "s|^ENABLE_RSSHUB=.*|ENABLE_RSSHUB=$ENABLE_RSSHUB|" deploy/.env
else
  printf '\nENABLE_RSSHUB=%s\n' "$ENABLE_RSSHUB" >> deploy/.env
fi

if grep -q '^ENABLE_CELERY=' deploy/.env; then
  sed -i "s|^ENABLE_CELERY=.*|ENABLE_CELERY=$ENABLE_CELERY|" deploy/.env
else
  printf '\nENABLE_CELERY=%s\n' "$ENABLE_CELERY" >> deploy/.env
fi

if [ -n "$PORT" ]; then
  EFFECTIVE_HTTP_PORT="$PORT"
elif [ -n "$EFFECTIVE_DOMAIN" ]; then
  EFFECTIVE_HTTP_PORT="80"
elif [ -n "$OLD_CADDY_HTTP_PORT" ]; then
  EFFECTIVE_HTTP_PORT="$OLD_CADDY_HTTP_PORT"
else
  EFFECTIVE_HTTP_PORT="8000"
fi

set_env_kv "CADDY_HTTP_PORT" "$EFFECTIVE_HTTP_PORT"

if [ -n "$OLD_CADDY_HTTPS_PORT" ]; then
  EFFECTIVE_HTTPS_PORT="$OLD_CADDY_HTTPS_PORT"
else
  EFFECTIVE_HTTPS_PORT="443"
fi

if [ -n "$EFFECTIVE_DOMAIN" ]; then
  EFFECTIVE_HTTPS_PORT="443"
fi

set_env_kv "CADDY_HTTPS_PORT" "$EFFECTIVE_HTTPS_PORT"

if [ -n "$EFFECTIVE_DOMAIN" ]; then
  EFFECTIVE_APP_BASE_URL="https://$EFFECTIVE_DOMAIN"
elif [ -n "$OLD_APP_BASE_URL" ]; then
  EFFECTIVE_APP_BASE_URL="$OLD_APP_BASE_URL"
elif [ "$EFFECTIVE_HTTP_PORT" = "80" ]; then
  EFFECTIVE_APP_BASE_URL="http://$HOST"
else
  EFFECTIVE_APP_BASE_URL="http://$HOST:$EFFECTIVE_HTTP_PORT"
fi
set_env_kv "APP_BASE_URL" "$EFFECTIVE_APP_BASE_URL"
_persist_secrets_env "APP_BASE_URL" "$EFFECTIVE_APP_BASE_URL"

set_env_kv "AGOM_BACKUP_DIR" "$TARGET_DIR/backups/database"
mkdir -p "$TARGET_DIR/backups/database"
chown 1000:1000 "$TARGET_DIR/backups/database"
chmod 700 "$TARGET_DIR/backups/database"

CURRENT_CORS_ALLOWED_ORIGINS="$(get_env_kv CORS_ALLOWED_ORIGINS deploy/.env)"
if origin_list_is_stale "$CURRENT_CORS_ALLOWED_ORIGINS"; then
  remove_env_kv "CORS_ALLOWED_ORIGINS"
fi

CURRENT_CSRF_TRUSTED_ORIGINS="$(get_env_kv CSRF_TRUSTED_ORIGINS deploy/.env)"
if origin_list_is_stale "$CURRENT_CSRF_TRUSTED_ORIGINS"; then
  remove_env_kv "CSRF_TRUSTED_ORIGINS"
fi

if [ -n "$EFFECTIVE_DOMAIN" ]; then
  EFFECTIVE_CORS_ALLOWED_ORIGINS="https://$EFFECTIVE_DOMAIN"
  EFFECTIVE_CSRF_TRUSTED_ORIGINS="https://$EFFECTIVE_DOMAIN"
  if [ -n "$OLD_CORS_ALLOWED_ORIGINS" ] && ! origin_list_is_stale "$OLD_CORS_ALLOWED_ORIGINS"; then
    EFFECTIVE_CORS_ALLOWED_ORIGINS="$(csv_merge_unique "$OLD_CORS_ALLOWED_ORIGINS" "$EFFECTIVE_CORS_ALLOWED_ORIGINS")"
  fi
  if [ -n "$OLD_CSRF_TRUSTED_ORIGINS" ] && ! origin_list_is_stale "$OLD_CSRF_TRUSTED_ORIGINS"; then
    EFFECTIVE_CSRF_TRUSTED_ORIGINS="$(csv_merge_unique "$OLD_CSRF_TRUSTED_ORIGINS" "$EFFECTIVE_CSRF_TRUSTED_ORIGINS")"
  fi
  set_env_kv "CORS_ALLOWED_ORIGINS" "$EFFECTIVE_CORS_ALLOWED_ORIGINS"
  set_env_kv "CSRF_TRUSTED_ORIGINS" "$EFFECTIVE_CSRF_TRUSTED_ORIGINS"
else
  remove_env_kv "CORS_ALLOWED_ORIGINS"
  remove_env_kv "CSRF_TRUSTED_ORIGINS"
fi

sed "s|__SITE_ADDRESS__|$SITE_ADDR|g" docker/Caddyfile.template > docker/Caddyfile
chmod 0644 docker/Caddyfile
if [ -n "$EFFECTIVE_DOMAIN" ] && [ -n "$HOST" ]; then
  HTTP_REDIRECT_HOST="$HOST"
  case "$HTTP_REDIRECT_HOST" in
    *:*) HTTP_REDIRECT_HOST="[$HTTP_REDIRECT_HOST]" ;;
  esac
  cat >> docker/Caddyfile <<EOF

http://$HTTP_REDIRECT_HOST {
    redir https://$EFFECTIVE_DOMAIN{uri} permanent
}
EOF
fi
chmod 600 deploy/.env "$SECRETS_FILE"
if [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then
  cmp -s "$PREVIOUS_RELEASE/docker/Caddyfile.template" docker/Caddyfile.template || {
    echo "[ERROR] Existing gateway configuration needs a separate migration" >&2
    exit 42
  }
  install -m 644 "$PREVIOUS_RELEASE/docker/Caddyfile" docker/Caddyfile
fi

compose() {
  $COMPOSE -p agomtradepro -f docker/docker-compose.vps.yml --env-file deploy/.env "$@"
}

env_value() {
  key="$1"
  line="$(grep -E "^${key}=" deploy/.env | tail -n 1 || true)"
  printf '%s' "${line#*=}"
}

is_truthy() {
  case "${1:-}" in
    1|true|TRUE|yes|YES|on|ON) return 0 ;;
    *) return 1 ;;
  esac
}

grep '^SECRET_KEY=' deploy/.env >/dev/null 2>&1 || {
  echo "[ERROR] SECRET_KEY was not persisted to deploy/.env" >&2
  exit 1
}

candidate_image="$(env_value WEB_IMAGE)"
if [ -z "$candidate_image" ]; then
  echo "[ERROR] WEB_IMAGE is missing from deploy/.env" >&2
  exit 1
fi
if ! docker run --rm --env-file deploy/.env --entrypoint python "$candidate_image" -c '
from django.conf import settings
value = settings.DATABASES["default"].get("CONN_MAX_AGE")
if value != 0:
    raise SystemExit(f"ASGI database policy requires CONN_MAX_AGE=0, got {value!r}")
print("conn_max_age=0")
'; then
  echo "[ERROR] ASGI database policy requires CONN_MAX_AGE=0" >&2
  exit 1
fi

if [ "$ACTION" = "fresh" ]; then
  compose down --remove-orphans || true
fi

# Stop all database writers before bootstrap ownership changes and migrations.
if [ -n "${COMPATIBLE_ROLLBACK_BINDING:-}" ]; then
  AGOM_ATOMIC_UPGRADE_DATABASE="$(python3 "$RELEASE_DIR/scripts/compatible_release_rollback.py" prepare "$TARGET_DIR" "$RELEASE_TAG")"
  export AGOM_ATOMIC_UPGRADE_DATABASE
  COMPATIBLE_ROLLBACK_READY=1
fi
for runtime_service in web celery_worker celery_qlib_worker celery_beat terminal_agent_worker; do
  runtime_container="$(compose ps -q "$runtime_service")"
  if [ -n "$runtime_container" ]; then
    compose stop "$runtime_service"
  fi
done

compose up -d runtime_ns redis postgres

if [ "$INCLUDE_SQLITE" = "1" ]; then
  if [ ! -f backups/db.sqlite3 ]; then
    echo "[ERROR] INCLUDE_SQLITE=1 but backups/db.sqlite3 is missing in release" >&2
    exit 1
  fi
  docker volume create agomtradepro_sqlite_data >/dev/null
  docker run --rm \
    -v agomtradepro_sqlite_data:/dest \
    -v "$RELEASE_DIR/backups:/src:ro" \
    alpine:3.20 \
    sh -lc 'cp /src/db.sqlite3 /dest/db.sqlite3 && chown 1000:1000 /dest /dest/db.sqlite3 && chmod 664 /dest/db.sqlite3'
  rm -f "$TARGET_DIR/.postgres-migration-complete"
  echo "[INFO] Included SQLite snapshot will be imported into PostgreSQL"
fi

if ! COMPOSE_PROJECT_NAME=agomtradepro sh scripts/migrate-vps-sqlite-to-postgres.sh "$TARGET_DIR" "$RELEASE_DIR"; then
  echo "[ERROR] PostgreSQL initialization or SQLite migration failed" >&2
  exit 1
fi
if [ "$COMPATIBLE_ROLLBACK_READY" = "1" ]; then
  python3 "$RELEASE_DIR/scripts/compatible_release_rollback.py" arm "$TARGET_DIR" "$RELEASE_TAG"
fi

if ! compose run --rm --no-deps web python manage.py verify_canonical_schema --json; then
  echo "[ERROR] canonical Data Center schema or migration marker is incomplete" >&2
  exit 1
fi

if [ "$PRESERVE_DATA_CENTER_CATALOG" = "1" ]; then
  echo "[INFO] Preserving existing Data Center runtime catalog (explicit opt-in)"
else
  if ! compose run --rm --no-deps web python manage.py initialize_data_center_catalog; then
    echo "[ERROR] Data Center runtime catalog synchronization failed" >&2
    exit 1
  fi
fi

# Django deployment checks and collectstatic never touch the database, so
# they run in the background while the MCP capability catalog syncs.
(
  if ! compose run --rm --no-deps web python manage.py check --deploy; then
    echo "[ERROR] Django production deployment checks failed" >&2
    exit 1
  fi
  if ! compose run --rm --no-deps web python manage.py collectstatic --noinput; then
    echo "[ERROR] static asset collection failed" >&2
    exit 1
  fi
) &
STATIC_CHECKS_PID=$!

if ! compose run --rm --no-deps web python manage.py sync_ai_capability_catalog --type incremental --source mcp_tool --fail-on-error; then
  echo "[ERROR] MCP capability catalog synchronization failed" >&2
  wait "$STATIC_CHECKS_PID" || true
  exit 1
fi

if ! wait "$STATIC_CHECKS_PID"; then
  echo "[ERROR] Django deployment checks or static asset collection failed" >&2
  exit 1
fi

if ! compose run --rm --no-deps web sh scripts/publish-tui-release.sh "$RELEASE_TAG"; then
  echo "[ERROR] TUI metadata publish or verification failed" >&2
  exit 1
fi

BOOTSTRAP_ALPHA="${AGOMTRADEPRO_BOOTSTRAP_WITH_ALPHA:-0}"
BOOTSTRAP_DECISION_REPAIR="${AGOMTRADEPRO_BOOTSTRAP_WITH_DECISION_REPAIR:-0}"
BOOTSTRAP_CMD="python manage.py bootstrap_cold_start --preserve-protected-schedules-disabled"
if [ "$BOOTSTRAP_ALPHA" = "1" ]; then
  BOOTSTRAP_CMD="$BOOTSTRAP_CMD --with-alpha --alpha-universes ${AGOMTRADEPRO_BOOTSTRAP_ALPHA_UNIVERSES:-csi300} --alpha-top-n ${AGOMTRADEPRO_BOOTSTRAP_ALPHA_TOP_N:-30}"
fi
if [ "$BOOTSTRAP_DECISION_REPAIR" = "1" ]; then
  BOOTSTRAP_CMD="$BOOTSTRAP_CMD --with-decision-repair --decision-quote-max-age-hours ${AGOMTRADEPRO_DECISION_QUOTE_MAX_AGE_HOURS:-4}"
  if [ -n "${AGOMTRADEPRO_DECISION_ASSET_CODES:-}" ]; then
    BOOTSTRAP_CMD="$BOOTSTRAP_CMD --decision-asset-codes ${AGOMTRADEPRO_DECISION_ASSET_CODES}"
  fi
  if [ "${AGOMTRADEPRO_DECISION_REPAIR_SKIP_PULSE:-0}" = "1" ]; then
    BOOTSTRAP_CMD="$BOOTSTRAP_CMD --skip-pulse"
  fi
  if [ "${AGOMTRADEPRO_DECISION_REPAIR_SKIP_ALPHA:-0}" = "1" ]; then
    BOOTSTRAP_CMD="$BOOTSTRAP_CMD --skip-alpha"
  fi
fi

if ! compose run --rm --no-deps web sh -lc "$BOOTSTRAP_CMD"; then
  echo "[ERROR] cold-start bootstrap failed" >&2
  exit 1
fi

if ! compose run --rm --no-deps web sh -lc "python manage.py init_macro_indicator_governance --check && python manage.py normalize_macro_fact_units --check"; then
  echo "[ERROR] macro data-governance drift check failed" >&2
  exit 1
fi

if ! compose run --rm --no-deps web python manage.py setup_macro_daily_sync --hour "${MACRO_SYNC_HOUR:-8}" --minute "${MACRO_SYNC_MINUTE:-5}"; then
  echo "[WARN] failed to configure macro periodic tasks automatically" >&2
fi

# Superuser reconciliation is a deployment transaction, not a web-process
# startup responsibility. The entrypoint only performs it for this explicit run.
compose run --rm --no-deps \
  -e AGOMTRADEPRO_ENSURE_SUPERUSER_ON_START=1 \
  web true

SERVICES="runtime_ns redis postgres web caddy"
if [ "$ENABLE_RSSHUB" = "1" ]; then
  SERVICES="$SERVICES rsshub"
fi
if [ "$ENABLE_CELERY" = "1" ]; then
  SERVICES="$SERVICES celery_worker celery_qlib_worker celery_beat"
fi

TERMINAL_WORKER_ENABLED=0
if [ "$ENABLE_CELERY" = "1" ] \
  && is_truthy "$(env_value TERMINAL_RUNTIME_AUTHORIZED)" \
  && is_truthy "$(env_value TERMINAL_QUEUED_INTAKE_ENABLED)" \
  && is_truthy "$(env_value TERMINAL_QUEUED_WORKER_ENABLED)"; then
  TERMINAL_WORKER_ENABLED=1
  SERVICES="$SERVICES terminal_agent_worker"
else
  # Upgrade deployments must not leave a stale queued worker from a previous
  # authorized release running after the current release closes the queue.
  compose rm -sf terminal_agent_worker >/dev/null 2>&1 || true
fi

compose up -d $SERVICES

EXPECTED_RUNTIME_IMAGE="agomtradepro-web:$RELEASE_TAG"
TERMINAL_WORKER_CID="$(compose ps -q terminal_agent_worker || true)"
if [ "$TERMINAL_WORKER_ENABLED" = "1" ]; then
  [ -n "$TERMINAL_WORKER_CID" ] || {
    echo "[ERROR] queued runtime is enabled but terminal_agent_worker is not running" >&2
    exit 1
  }
  TERMINAL_WORKER_IMAGE="$(docker inspect -f '{{.Config.Image}}' "$TERMINAL_WORKER_CID")"
  [ "$TERMINAL_WORKER_IMAGE" = "$EXPECTED_RUNTIME_IMAGE" ] || {
    echo "[ERROR] terminal_agent_worker image does not match release: $TERMINAL_WORKER_IMAGE != $EXPECTED_RUNTIME_IMAGE" >&2
    exit 1
  }
else
  [ -z "$TERMINAL_WORKER_CID" ] || {
    echo "[ERROR] queued runtime is disabled but terminal_agent_worker is still running" >&2
    exit 1
  }
fi

# A failed/terminated deploy may leave the exact staging path behind.
rm -rf "$TARGET_DIR/.current-next"
ln -s "$RELEASE_DIR" "$TARGET_DIR/.current-next"
mv -Tf "$TARGET_DIR/.current-next" "$TARGET_DIR/current"
if [ "$COMPATIBLE_ROLLBACK_READY" = "1" ]; then
  [ "$(readlink -e "$TARGET_DIR/.pending-compatible-release")" = "$RELEASE_DIR" ] || exit 43
  rm "$TARGET_DIR/.pending-compatible-release"
fi

if [ -n "$EFFECTIVE_DOMAIN" ]; then
  HEALTH_URL="https://$EFFECTIVE_DOMAIN/api/health/"
  HEALTH_RESOLVE="--resolve $EFFECTIVE_DOMAIN:443:127.0.0.1"
else
  HEALTH_URL="http://127.0.0.1:$EFFECTIVE_HTTP_PORT/api/health/"
  HEALTH_RESOLVE=""
fi

TRIES=0
until curl -fsS --max-time 10 $HEALTH_RESOLVE "$HEALTH_URL" >/tmp/agomtradepro-health.json 2>/dev/null; do
  TRIES=$((TRIES + 1))
  if [ "$TRIES" -ge 20 ]; then
    echo "[ERROR] public health/TLS check failed after retries: $HEALTH_URL" >&2
    compose ps >&2 || true
    docker logs --tail 200 agomtradepro-caddy-1 >&2 || true
    docker logs --tail 200 agomtradepro-web-1 >&2 || true
    exit 1
  fi
  sleep 5
done

if ! compose exec -T web python manage.py check_encryption_readiness --json \
  >/tmp/agomtradepro-encryption-readiness.json 2>&1; then
  echo "[ERROR] encrypted production data is not readable with the deployed key" >&2
  cat /tmp/agomtradepro-encryption-readiness.json >&2 || true
  exit 1
fi
cat /tmp/agomtradepro-encryption-readiness.json

if ! compose exec -T web python manage.py show_release_identity \
  --expected-commit "$SOURCE_COMMIT" --json \
  >/tmp/agomtradepro-release-identity.json 2>/tmp/agomtradepro-release-identity.err; then
  echo "[ERROR] running application release identity does not match the deployed Git commit" >&2
  cat /tmp/agomtradepro-release-identity.json >&2 || true
  cat /tmp/agomtradepro-release-identity.err >&2 || true
  exit 1
fi
cat /tmp/agomtradepro-release-identity.json

if [ "$ENABLE_CELERY" = "1" ]; then
  for service in celery_worker celery_qlib_worker celery_beat; do
    cid="$(compose ps -q "$service" || true)"
    if [ -z "$cid" ]; then
      echo "[ERROR] $service container was not created" >&2
      compose ps >&2 || true
      exit 1
    fi
    running="$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null || echo false)"
    if [ "$running" != "true" ]; then
      echo "[ERROR] $service is not running" >&2
      docker logs --tail 200 "$cid" >&2 || true
      exit 1
    fi
  done

  CELERY_PING_OK=0
  for attempt in $(seq 1 12); do
    if compose exec -T web celery -A core inspect ping --timeout=8 >/tmp/agomtradepro-celery-ping.txt 2>&1; then
      CELERY_PING_OK=1
      break
    fi
    worker_cid="$(compose ps -q celery_worker || true)"
    worker_running="$(docker inspect -f '{{.State.Running}}' "$worker_cid" 2>/dev/null || echo false)"
    if [ "$worker_running" != "true" ]; then
      echo "[ERROR] celery_worker exited before inspect ping succeeded" >&2
      docker logs --tail 200 "$worker_cid" >&2 || true
      exit 1
    fi
    sleep 5
  done
  if [ "$CELERY_PING_OK" != "1" ]; then
    echo "[ERROR] Celery worker did not respond to inspect ping after retries" >&2
    cat /tmp/agomtradepro-celery-ping.txt >&2 || true
    compose ps >&2 || true
    exit 1
  fi
fi

compose ps > /tmp/agomtradepro-compose-ps.txt || true

DEPLOY_REPORT=$(python3 - <<'PY'
import json
import os
import re
import subprocess
from pathlib import Path
release_tag = os.environ["RELEASE_TAG"]
manifest_path = Path(".agom-release-manifest.json")
release_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
image_ref = f"agomtradepro-web:{release_tag}"
if image_ref != release_manifest["image_tag"]:
    raise SystemExit("release manifest image tag changed during deployment")
image_id = subprocess.check_output(
    ["docker", "inspect", image_ref, "--format", "{{.Id}}"],
    text=True,
).strip()
source_commit = subprocess.check_output(
    ["docker", "inspect", image_ref, "--format", "{{index .Config.Labels \"org.opencontainers.image.revision\"}}"],
    text=True,
).strip()
if release_manifest["release_tag"] != release_tag:
    raise SystemExit("release manifest tag changed during deployment")
if image_id != release_manifest["image_id"]:
    raise SystemExit("release image ID changed during deployment")
if source_commit != release_manifest["source_commit"]:
    raise SystemExit("release image OCI revision changed during deployment")
rehearsal_sha256 = os.environ.get("RELEASE_REHEARSAL_SHA256", "")
rehearsal_image_id = os.environ.get("REHEARSAL_IMAGE_ID", "")
if (
    re.fullmatch(r"[0-9a-f]{64}", rehearsal_sha256) is None
    or rehearsal_image_id != image_id
):
    raise SystemExit("release rehearsal identity does not match deployed image")
report = {
    "version": release_manifest["version"],
    "release_tag": release_tag,
    "release_dir": str(Path(".").resolve()),
    "target_dir": Path(".").resolve().parents[1].as_posix(),
    "health_json": Path("/tmp/agomtradepro-health.json").read_text(encoding="utf-8"),
    "runtime_release_identity": json.loads(
        Path("/tmp/agomtradepro-release-identity.json").read_text(encoding="utf-8")
    ),
    "compose_ps": Path("/tmp/agomtradepro-compose-ps.txt").read_text(encoding="utf-8"),
    "image_tag": release_manifest["image_tag"],
    "image_id": release_manifest["image_id"],
    "source_commit": release_manifest["source_commit"],
    "build_started_at": release_manifest["build_started_at"],
    "build_finished_at": release_manifest["build_finished_at"],
    "source_mode": release_manifest["source_mode"],
    "release_manifest": release_manifest,
    "release_rehearsal_sha256": rehearsal_sha256,
    "release_rehearsal_image_id": rehearsal_image_id,
    "audit_outbox_schedule": "enabled" if os.environ.get("ENABLE_CELERY") == "1" else "skipped_celery_disabled",
    "deployed": True,
}
print(json.dumps(report, ensure_ascii=True, indent=2))
PY
)

# Daily database backups are owned by Django Beat.  This deploy path only
# creates the explicit, verified pre-deploy recovery point above.
if crontab -l 2>/dev/null | grep -v "vps-backup.sh" | crontab -; then
  echo "[INFO] removed legacy duplicate vps-backup cron; Django Beat is the daily owner"
else
  echo "[WARN] unable to remove legacy duplicate vps-backup cron" >&2
fi

if [ "$ENABLE_CELERY" = "1" ]; then
  compose exec -T web python manage.py setup_audit_outbox_dispatch --ensure-enabled
fi
DEPLOY_SUCCEEDED=1
printf '%s\n' "$DEPLOY_REPORT" > /tmp/agomtradepro-deploy-report.json
[ -z "$OLD_IMAGE_ARCHIVE" ] || rm -f "$OLD_IMAGE_ARCHIVE" 2>/dev/null || true
echo "REPORT_PATH=/tmp/agomtradepro-deploy-report.json"
""".replace("__DOCKER_ENGINE_PREFLIGHT__", _DOCKER_ENGINE_PREFLIGHT).replace(
        "__PROMETHEUS_QUERY_AUTH_PREPARER__", _PROMETHEUS_QUERY_AUTH_PREPARER
    )


def main() -> int:
    """Build or deploy one exact candidate through the selected verified path."""

    ap = argparse.ArgumentParser(description="Upload source to a VPS, build there, and deploy.")
    ap.add_argument("--host", default=os.environ.get("AGOM_VPS_HOST", "").strip() or None)
    ap.add_argument("--port", type=int, default=int(os.environ.get("AGOM_VPS_PORT", "22")))
    ap.add_argument("--user", default=os.environ.get("AGOM_VPS_USER", "").strip() or None)
    ap.add_argument(
        "--password-file", default=os.environ.get("AGOM_VPS_PASS_FILE", "").strip() or None
    )
    ap.add_argument(
        "--remote-dir",
        default=os.environ.get("AGOM_VPS_REMOTE_DIR", "/tmp/agomtradepro-source-upload"),
    )
    ap.add_argument(
        "--target-dir", default=os.environ.get("AGOM_VPS_TARGET_DIR", "/opt/agomtradepro")
    )
    ap.add_argument("--http-port", type=int, default=None)
    ap.add_argument("--domain", default=os.environ.get("AGOM_VPS_DOMAIN", "").strip())
    ap.add_argument("--allowed-hosts", default=os.environ.get("AGOM_VPS_ALLOWED_HOSTS", "").strip())
    ap.add_argument(
        "--action", choices=["fresh", "upgrade"], default=os.environ.get("AGOM_VPS_ACTION", "fresh")
    )
    ap.add_argument("--include-sqlite", action="store_true", default=False)
    ap.add_argument(
        "--preserve-data-center-catalog",
        action="store_true",
        default=False,
        help="Skip Data Center runtime catalog synchronization and preserve the existing VPS catalog",
    )
    ap.add_argument("--wipe-docker", action="store_true", default=False)
    ap.add_argument("--wipe-volumes", action="store_true", default=False)
    ap.add_argument("--skip-predeploy-backup", action="store_true", default=False)
    ap.add_argument("--disable-auto-rollback", action="store_true", default=False)
    ap.add_argument("--keep-remote-temp", action="store_true", default=False)
    ap.add_argument("--download-report", action="store_true", default=True)
    ap.add_argument(
        "--report-dir", default=os.environ.get("AGOM_VPS_REPORT_DIR", "dist/remote-build-reports")
    )
    ap.add_argument("--download-built-image", action="store_true", default=False)
    ap.add_argument("--built-image-dir", default=os.environ.get("AGOM_VPS_IMAGE_DIR", "dist"))
    ap.add_argument(
        "--skip-deploy-after-build", action="store_false", dest="deploy_after_build", default=True
    )
    ap.add_argument("--prompt-before-deploy", action="store_true", default=False)
    ap.add_argument("--timeout", type=int, default=int(os.environ.get("AGOM_VPS_TIMEOUT", "3600")))
    ap.add_argument("--enable-rsshub", action="store_true", default=True)
    ap.add_argument("--disable-rsshub", action="store_true", default=False)
    ap.add_argument("--enable-celery", action="store_true", default=False)
    ap.add_argument("--disable-celery", action="store_true", default=False)
    ap.add_argument("--bootstrap-decision-repair", action="store_true", default=False)
    ap.add_argument("--decision-asset-codes", default="")
    ap.add_argument("--decision-quote-max-age-hours", default="4")
    ap.add_argument("--decision-repair-skip-pulse", action="store_true", default=False)
    ap.add_argument("--decision-repair-skip-alpha", action="store_true", default=False)
    ap.add_argument(
        "--encryption-key",
        default="",
        help="AGOMTRADEPRO_ENCRYPTION_KEY to set on VPS (blank = keep existing)",
    )
    ap.add_argument(
        "--git-clone",
        action="store_true",
        default=False,
        help="Clone from GitHub on VPS instead of uploading local source (much faster)",
    )
    ap.add_argument(
        "--git-repo",
        default=os.environ.get("AGOM_VPS_GIT_REPO", "https://github.com/guiyinan/agomTradePro.git"),
        help="Git repo URL for --git-clone mode",
    )
    ap.add_argument(
        "--git-branch",
        default=os.environ.get("AGOM_VPS_GIT_BRANCH", "main"),
        help="Git branch/tag for --git-clone mode",
    )
    ap.add_argument(
        "--expected-source-commit",
        default="",
        help="Exact local candidate SHA already approved by the deployment wrapper",
    )
    ap.add_argument("--prebuilt-release-tag", default="")
    ap.add_argument("--prebuilt-image-id", default="")
    ap.add_argument("--release-rehearsal-sha256", default="")
    ap.add_argument("--release-rehearsal-receipt", default="")
    ap.add_argument("--release-rehearsal-max-age-hours", type=float, default=24.0)
    ap.add_argument(
        "--release-rehearsal-profile",
        choices=("full-market", "first-financial-batch"),
        default="full-market",
    )
    ap.add_argument("--release-batch-scope-sha256", default="")
    ap.add_argument("--compatible-rollback-receipt", default="")
    ap.add_argument("--compatible-rollback-receipt-sha256", default="")
    ap.add_argument("--observed-rollback-baseline-json", default="")
    ap.add_argument("--observed-rollback-baseline-sha256", default="")
    ap.add_argument("--observed-rollback-compatibility-json", default="")
    ap.add_argument("--observed-rollback-compatibility-sha256", default="")
    args = ap.parse_args()
    if args.http_port is None:
        args.http_port = _optional_env_int("AGOM_VPS_HTTP_PORT")

    project_root = Path(__file__).resolve().parents[1]
    try:
        raw_source_commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=project_root,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        _die(f"Unable to resolve the local source commit: {exc}")
    try:
        source_commit = _normalize_source_commit(raw_source_commit)
    except ValueError as exc:
        _die(str(exc))
    if args.expected_source_commit:
        try:
            expected_source_commit = _normalize_source_commit(args.expected_source_commit)
        except ValueError as exc:
            _die(str(exc))
        if source_commit != expected_source_commit:
            _die(
                "Local source commit changed after release validation: "
                f"actual={source_commit} expected={expected_source_commit}"
            )
    prebuilt = False
    evidence_deadlines: list[datetime] = []
    if args.host is not None:
        try:
            prebuilt = _validate_prebuilt_deployment_inputs(
                deploy_after_build=args.deploy_after_build,
                release_tag=args.prebuilt_release_tag,
                image_id=args.prebuilt_image_id,
                rehearsal_sha256=args.release_rehearsal_sha256,
                rehearsal_receipt=args.release_rehearsal_receipt,
            )
            if prebuilt:
                primary_deadline = _validate_prebuilt_rehearsal_receipt(
                    receipt_path=Path(args.release_rehearsal_receipt),
                    release_tag=args.prebuilt_release_tag,
                    image_id=args.prebuilt_image_id,
                    rehearsal_sha256=args.release_rehearsal_sha256,
                    profile=args.release_rehearsal_profile,
                    batch_scope_sha256=args.release_batch_scope_sha256 or None,
                    deployment_max_age_hours=args.release_rehearsal_max_age_hours,
                )
                evidence_deadlines.append(primary_deadline)
        except ValueError as exc:
            _die(str(exc))
    try:
        observed_rollback = _validate_observed_rollback_deploy_options(
            baseline_path=args.observed_rollback_baseline_json,
            baseline_sha256=args.observed_rollback_baseline_sha256,
            compatibility_report_path=args.observed_rollback_compatibility_json,
            compatibility_report_sha256=args.observed_rollback_compatibility_sha256,
            prebuilt=prebuilt,
            action=args.action,
            skip_backup=args.skip_predeploy_backup,
            auto_rollback=not args.disable_auto_rollback,
            preserve_catalog=args.preserve_data_center_catalog,
            wipe_docker=args.wipe_docker,
            wipe_volumes=args.wipe_volumes,
            include_sqlite=args.include_sqlite,
            bootstrap_decision_repair=args.bootstrap_decision_repair,
            bootstrap_alpha=os.environ.get("AGOMTRADEPRO_BOOTSTRAP_WITH_ALPHA", "").lower()
            in {"1", "true", "yes", "on"},
            enable_celery=not args.disable_celery,
        )
    except ValueError as exc:
        _die(str(exc))
    rollback_binding: dict[str, str] = {}
    atomic_plan: list[str] = []
    if args.compatible_rollback_receipt or args.compatible_rollback_receipt_sha256:
        if (
            not prebuilt
            or observed_rollback
            or args.action != "upgrade"
            or args.skip_predeploy_backup
            or args.disable_auto_rollback
            or args.wipe_docker
            or args.wipe_volumes
            or args.include_sqlite
            or not args.preserve_data_center_catalog
        ):
            _die("Compatible rollback requires a backed-up, prebuilt PostgreSQL upgrade")
        try:
            rollback_binding, atomic_plan, standby_deadline = _compatible_rollback_inputs(
                receipt_path=Path(args.compatible_rollback_receipt),
                pinned_digest=args.compatible_rollback_receipt_sha256,
                candidate_receipt=Path(args.release_rehearsal_receipt),
                candidate_sha=source_commit,
                deployment_max_age_hours=args.release_rehearsal_max_age_hours,
            )
            evidence_deadlines.append(standby_deadline)
        except (OSError, ValueError, KeyError, RehearsalBlocked) as exc:
            _die(f"Compatible rollback qualification failed: {exc}")
    try:
        docker_build_policy = load_docker_build_policy(
            project_root / "governance" / "release_rehearsal_policy.json"
        )
    except ValueError:
        _die("REHEARSAL_DOCKER_BUILDER_POLICY_INVALID")
    docker_engine_environment = _docker_engine_policy_environment(docker_build_policy)
    docker_build_environment = (
        {} if prebuilt else _docker_build_policy_environment(docker_build_policy)
    )
    if not args.git_clone:
        try:
            worktree_status = subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=all"],
                cwd=project_root,
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            _die(f"Unable to verify the source-upload worktree: {exc}")
        dirty_paths = len(worktree_status.splitlines())
        if dirty_paths:
            _die(
                "Source-upload mode requires a clean Git worktree; "
                f"found {dirty_paths} tracked or untracked path(s)"
            )
    host = args.host or _prompt("VPS host/IP")
    if not host:
        _die("Missing VPS host")

    user = args.user or _prompt("SSH username", "root")
    password = os.environ.get("AGOM_VPS_PASS", "").strip()
    if not password and args.password_file:
        password = Path(args.password_file).expanduser().read_text(encoding="utf-8").strip()
    if not password:
        password = getpass.getpass("SSH password: ")
    if not password:
        _die("Empty password")

    _info(f"Validating SSH credentials for {user}@{host}:{args.port}")
    _validate_ssh_credentials(
        host=host, port=args.port, username=user, password=password, timeout=min(args.timeout, 30)
    )
    _info("SSH credentials validated")

    _check_remote_dependencies(
        host=host, port=args.port, username=user, password=password, timeout=min(args.timeout, 60)
    )

    deploy_after_build = args.deploy_after_build
    cleanup_build_only_after_download = False
    if args.host is None:
        include_sqlite = _prompt_bool("Include local SQLite database?", False)
        deploy_after_build = _prompt_bool("Deploy to VPS after remote build?", False)
        if deploy_after_build:
            wipe_docker = _prompt_bool("Wipe existing Docker resources first?", False)
            if wipe_docker:
                print("  WARNING: This will stop all containers and remove unused images.")
                wipe_volumes = _prompt_bool(
                    "  Also DELETE all data volumes (SQLite DB, Redis, Media)?", False
                )
                if wipe_volumes:
                    print("  >>> ALL DATA WILL BE LOST! Only proceed if you want a fresh start.")
                else:
                    print("  >>> Data volumes (SQLite, Redis, Media) will be preserved.")
            else:
                wipe_volumes = False
            print("  Deploy action:")
            print("    fresh   - Stop and recreate containers (default, safer)")
            print("    upgrade - Rolling update without full restart")
            action_input = _prompt("Action", args.action)
            if action_input not in ("fresh", "upgrade"):
                print(f"  Invalid action '{action_input}', using 'fresh'")
                action = "fresh"
            else:
                action = action_input
            default_http_port = str(args.http_port) if args.http_port is not None else ""
            http_port_input = _prompt(
                "Public HTTP port (blank = keep existing/auto)",
                default_http_port,
            )
            http_port = int(http_port_input) if http_port_input else None
            domain = _prompt("Domain (blank for HTTP-only)", args.domain)
            allowed_hosts = _prompt("ALLOWED_HOSTS (blank for auto)", args.allowed_hosts)
            # Encryption key for AI provider API keys
            _info("AGOMTRADEPRO_ENCRYPTION_KEY is used to encrypt AI provider API keys.")
            _info("If the VPS already has a key, press Enter to keep it.")
            gen_key = _prompt_bool("Generate a new encryption key?", False)
            if gen_key:
                from cryptography.fernet import Fernet

                encryption_key = Fernet.generate_key().decode()
                _info(f"Generated encryption key: {encryption_key}")
                _info("Save this key! You will need it if you redeploy from scratch.")
            else:
                encryption_key = _prompt("Encryption key (blank = keep existing on VPS)", "")

        else:
            wipe_docker = False
            wipe_volumes = False
            action = args.action
            http_port = args.http_port
            domain = args.domain
            allowed_hosts = args.allowed_hosts
            encryption_key = ""
    else:
        include_sqlite = args.include_sqlite
        wipe_docker = args.wipe_docker
        wipe_volumes = args.wipe_volumes
        action = args.action
        http_port = args.http_port
        domain = args.domain
        allowed_hosts = args.allowed_hosts
        encryption_key = getattr(args, "encryption_key", "") or ""

    try:
        prebuilt = _validate_prebuilt_deployment_inputs(
            deploy_after_build=deploy_after_build,
            release_tag=args.prebuilt_release_tag,
            image_id=args.prebuilt_image_id,
            rehearsal_sha256=args.release_rehearsal_sha256,
            rehearsal_receipt=args.release_rehearsal_receipt,
        )
    except ValueError as exc:
        _die(str(exc))

    def recheck_deployment_evidence(checked_at: datetime) -> None:
        """Validate both releases at one UTC instant and preserve the rollback binding."""
        try:
            if prebuilt:
                primary_deadline = _validate_prebuilt_rehearsal_receipt(
                    receipt_path=Path(args.release_rehearsal_receipt),
                    release_tag=args.prebuilt_release_tag,
                    image_id=args.prebuilt_image_id,
                    rehearsal_sha256=args.release_rehearsal_sha256,
                    profile=args.release_rehearsal_profile,
                    batch_scope_sha256=args.release_batch_scope_sha256 or None,
                    deployment_max_age_hours=args.release_rehearsal_max_age_hours,
                    checked_at=checked_at,
                )
                evidence_deadlines.append(primary_deadline)
            if rollback_binding:
                binding, plan, deadline = _compatible_rollback_inputs(
                    receipt_path=Path(args.compatible_rollback_receipt),
                    pinned_digest=args.compatible_rollback_receipt_sha256,
                    candidate_receipt=Path(args.release_rehearsal_receipt),
                    candidate_sha=source_commit,
                    deployment_max_age_hours=args.release_rehearsal_max_age_hours,
                    checked_at=checked_at,
                )
                if (binding, plan) != (rollback_binding, atomic_plan):
                    raise ValueError("Compatible rollback inputs changed before deployment")
                evidence_deadlines.append(deadline)
        except (OSError, ValueError, KeyError, RehearsalBlocked) as exc:
            _die(str(exc))

    recheck_deployment_evidence(datetime.now(UTC))

    try:
        domain = _normalize_domain(domain)
    except ValueError as exc:
        _die(str(exc))

    if include_sqlite:
        encryption_key = _resolve_sqlite_encryption_key(project_root, encryption_key)
        _info("SQLite restore will use the source database encryption key")

    enable_rsshub = False if args.disable_rsshub else True
    enable_celery = False if args.disable_celery else True

    tag = args.prebuilt_release_tag if prebuilt else time.strftime("%Y%m%d%H%M%S")
    report_attempt_id = secrets.token_hex(16)
    expected_build_report_path = _remote_build_report_path(tag, report_attempt_id)
    bundle_name = f"agomtradepro-source-deploy-{tag}.tar.gz"
    local_bundle = project_root / "dist" / bundle_name
    local_image_path = (
        project_root / args.built_image_dir / f"agomtradepro-web-{tag}.tar"
    ).resolve()
    remote_dir = args.remote_dir.rstrip("/")
    remote_image_tar = posixpath.join(remote_dir, f"agomtradepro-web-{tag}.tar")
    sqlite_file = _latest_sqlite(project_root) if include_sqlite else None
    include_wheelhouse = os.environ.get("AGOM_VPS_INCLUDE_WHEELHOUSE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    if not prebuilt and not args.git_clone:
        _info(f"Creating source bundle: {local_bundle}")
        local_bundle.parent.mkdir(parents=True, exist_ok=True)
        _make_source_bundle(
            project_root=project_root,
            output_path=local_bundle,
            include_sqlite=include_sqlite,
            sqlite_file=sqlite_file,
            include_wheelhouse=include_wheelhouse,
        )
    elif not prebuilt:
        _info("Skipping local source bundle (git-clone mode)")
        local_bundle.parent.mkdir(parents=True, exist_ok=True)

    _info(f"Connecting to {user}@{host}:{args.port}")
    ssh = _ssh_connect(
        host=host, port=args.port, username=user, password=password, timeout=args.timeout
    )
    try:
        remote_dir = args.remote_dir.rstrip("/")
        remote_image_tar = posixpath.join(remote_dir, f"agomtradepro-web-{tag}.tar")
        build_report_path = None
        report_path = None
        predeploy_backup_done = False
        predeploy_backup_of = ""

        if prebuilt:
            _info(f"Reusing rehearsed image agomtradepro-web:{tag}")
            manifest_path = posixpath.join(
                args.target_dir, "releases", f"source-{tag}", ".agom-release-manifest.json"
            )
            verify_script = _build_prebuilt_verification_script()
            remote_cmd = " ".join(
                [
                    "python3",
                    "-c",
                    shlex.quote(verify_script),
                    shlex.quote(manifest_path),
                    shlex.quote(tag),
                    shlex.quote(source_commit),
                    shlex.quote(args.prebuilt_image_id),
                    shlex.quote(args.release_rehearsal_sha256),
                    shlex.quote(expected_build_report_path),
                ]
            )
            code, out, err = _run(ssh, remote_cmd, timeout=min(args.timeout, 120))
            if code != 0:
                _warn(out.strip())
                _die(f"Prebuilt candidate validation failed. Stderr={err.strip()}")
        elif args.git_clone:
            _info(f"Using git-clone mode: repo={args.git_repo} branch={args.git_branch}")
            remote_build_script = _build_remote_git_clone_build_script()
            build_env = {
                "TARGET_DIR": args.target_dir,
                "RELEASE_TAG": tag,
                "BUILD_REPORT_PATH": expected_build_report_path,
                "GIT_REPO": args.git_repo,
                "GIT_BRANCH": args.git_branch,
                "KEEP_REMOTE_TEMP": _bool_env(args.keep_remote_temp),
                "EXPORT_IMAGE_TAR": _bool_env(False),
                "PREDEPLOY_BACKUP": _bool_env(
                    deploy_after_build and not args.skip_predeploy_backup
                ),
                "REMOTE_IMAGE_TAR": remote_image_tar,
                "DEPLOY_AFTER_BUILD": _bool_env(deploy_after_build),
                "SOURCE_COMMIT": source_commit,
                **docker_build_environment,
            }
            exports = " ".join(f"{key}={shlex.quote(value)}" for key, value in build_env.items())
            remote_cmd = f"{exports} bash -lc {shlex.quote(remote_build_script)}"

            _info("Running remote git-clone + build")
            code, out, err = _run(ssh, remote_cmd, timeout=args.timeout)
            if code != 0:
                _warn(out.strip())
                _die(f"Remote git-clone build failed. Exit={code}. Stderr={err.strip()}")
            if include_sqlite:
                if sqlite_file is None:
                    _die("--include-sqlite was requested but local db.sqlite3 was not resolved")
                _upload_sqlite_to_git_clone_release(
                    ssh=ssh,
                    sqlite_file=sqlite_file,
                    target_dir=args.target_dir,
                    release_tag=tag,
                    timeout=args.timeout,
                )
        else:
            remote_bundle = posixpath.join(remote_dir, bundle_name)
            _info(f"Ensuring remote upload dir: {remote_dir}")
            code, _out, err = _run(ssh, f"mkdir -p {shlex.quote(remote_dir)}", timeout=args.timeout)
            if code != 0:
                _die(f"Failed to create remote dir. Stderr={err.strip()}")
            cleanup_command = _build_remote_temp_artifact_cleanup_command(remote_dir, tag)
            if cleanup_command is not None:
                _info("Pruning stale source-upload build artifacts")
                cleanup_code, cleanup_out, cleanup_err = _run(
                    ssh, cleanup_command, timeout=min(args.timeout, 60)
                )
                if cleanup_out.strip():
                    _info(cleanup_out.strip())
                if cleanup_err.strip():
                    _warn(cleanup_err.strip())
                if cleanup_code != 0:
                    _warn("Remote source-upload cleanup failed; continuing without cleanup")

            _info(f"Uploading source bundle: {remote_bundle}")
            sftp = ssh.open_sftp()
            try:
                tmp_remote = remote_bundle + f".uploading.{int(time.time())}"
                sftp.put(str(local_bundle), tmp_remote)
                try:
                    sftp.remove(remote_bundle)
                except OSError:
                    pass
                sftp.rename(tmp_remote, remote_bundle)
            finally:
                sftp.close()

            remote_build_script = _build_remote_build_script()
            build_env = {
                "TARGET_DIR": args.target_dir,
                "REMOTE_TARBALL": remote_bundle,
                "RELEASE_TAG": tag,
                "BUILD_REPORT_PATH": expected_build_report_path,
                "KEEP_REMOTE_TEMP": _bool_env(args.keep_remote_temp),
                "EXPORT_IMAGE_TAR": _bool_env(True),
                "PREDEPLOY_BACKUP": _bool_env(
                    deploy_after_build and not args.skip_predeploy_backup
                ),
                "REMOTE_IMAGE_TAR": remote_image_tar,
                "DEPLOY_AFTER_BUILD": _bool_env(deploy_after_build),
                "SOURCE_COMMIT": source_commit,
                **docker_build_environment,
            }

            exports = " ".join(f"{key}={shlex.quote(value)}" for key, value in build_env.items())
            remote_cmd = f"{exports} bash -lc {shlex.quote(remote_build_script)}"

            _info("Running remote build")
            code, out, err = _run(ssh, remote_cmd, timeout=args.timeout)
            if code != 0:
                _warn(out.strip())
                _die(f"Remote build failed. Exit={code}. Stderr={err.strip()}")

        for line in out.splitlines():
            if line.startswith("BUILD_REPORT_PATH="):
                reported_path = line.split("=", 1)[1].strip()
                if reported_path != expected_build_report_path:
                    _die("Remote build report path does not match this invocation")
                build_report_path = reported_path
            if line.startswith("REPORT_PATH="):
                report_path = line.split("=", 1)[1].strip()
            if line.startswith("REMOTE_IMAGE_TAR="):
                remote_image_tar = line.split("=", 1)[1].strip()
            if line.startswith("PREDEPLOY_BACKUP_DONE="):
                predeploy_backup_done = line.split("=", 1)[1].strip() == "1"
            if line.startswith("PREDEPLOY_BACKUP_OF="):
                predeploy_backup_of = line.split("=", 1)[1].strip()

        if build_report_path is None:
            _die("Remote operation did not return its build report path")

        download_pool: ThreadPoolExecutor | None = None
        download_future: Future[Path] | None = None
        if args.download_built_image and remote_image_tar:
            # The built-image download only reads remote state, so it overlaps
            # the remote deploy on its own dedicated SSH connection.
            download_pool = ThreadPoolExecutor(max_workers=1)
            download_future = download_pool.submit(
                _download_and_package_built_image,
                host=host,
                port=args.port,
                username=user,
                password=password,
                timeout=args.timeout,
                remote_image_tar=remote_image_tar,
                local_image_path=local_image_path,
                project_root=project_root,
                tag=tag,
                include_sqlite=include_sqlite,
                sqlite_file=sqlite_file,
            )

        if deploy_after_build and args.prompt_before_deploy:
            deploy_after_build = _prompt_bool("Remote build completed. Deploy to VPS now?", False)

        if deploy_after_build:
            # Remote image verification and operator confirmation can outlive either receipt.
            recheck_started = datetime.now(UTC)
            recheck_deployment_evidence(recheck_started)
            remote_deploy_script = _build_remote_deploy_script()
            deploy_env = {
                "COMPATIBLE_ROLLBACK_BINDING": (
                    json.dumps(rollback_binding) if rollback_binding else ""
                ),
                "AGOM_ATOMIC_UPGRADE_PLAN": json.dumps(atomic_plan) if atomic_plan else "",
                "HOST": host,
                "PORT": "" if http_port is None else str(http_port),
                "TARGET_DIR": args.target_dir,
                "RELEASE_TAG": tag,
                "SOURCE_COMMIT": source_commit,
                "ACTION": action,
                "DOMAIN": domain,
                "ALLOWED_HOSTS_INPUT": allowed_hosts,
                "WIPE_DOCKER": _bool_env(wipe_docker),
                "WIPE_VOLUMES": _bool_env(wipe_volumes),
                "INCLUDE_SQLITE": _bool_env(include_sqlite),
                "ENABLE_RSSHUB": _bool_env(enable_rsshub),
                "ENABLE_CELERY": _bool_env(enable_celery),
                "SKIP_PREDEPLOY_BACKUP": _bool_env(args.skip_predeploy_backup),
                "PREDEPLOY_BACKUP_DONE": _bool_env(predeploy_backup_done),
                "PREDEPLOY_BACKUP_OF": predeploy_backup_of,
                "AUTO_ROLLBACK": _bool_env(not args.disable_auto_rollback),
                "PRESERVE_DATA_CENTER_CATALOG": _bool_env(args.preserve_data_center_catalog),
                "AGOMTRADEPRO_BOOTSTRAP_WITH_DECISION_REPAIR": _bool_env(
                    args.bootstrap_decision_repair
                ),
                "AGOMTRADEPRO_DECISION_ASSET_CODES": args.decision_asset_codes,
                "AGOMTRADEPRO_DECISION_QUOTE_MAX_AGE_HOURS": args.decision_quote_max_age_hours,
                "AGOMTRADEPRO_DECISION_REPAIR_SKIP_PULSE": _bool_env(
                    args.decision_repair_skip_pulse
                ),
                "AGOMTRADEPRO_DECISION_REPAIR_SKIP_ALPHA": _bool_env(
                    args.decision_repair_skip_alpha
                ),
                "PRESET_ENCRYPTION_KEY": encryption_key,
                **_deployment_sdk_environment(
                    preserve_serving=bool(observed_rollback or rollback_binding)
                ),
                "RELEASE_REHEARSAL_SHA256": args.release_rehearsal_sha256,
                "REHEARSAL_IMAGE_ID": args.prebuilt_image_id,
                "OBSERVED_ROLLBACK_BASELINE_JSON": (
                    args.observed_rollback_baseline_json if observed_rollback else ""
                ),
                "OBSERVED_DEPLOY_ATTEMPT_ID": report_attempt_id if observed_rollback else "",
                "OBSERVED_ROLLBACK_BASELINE_SHA256": args.observed_rollback_baseline_sha256,
                "OBSERVED_ROLLBACK_COMPATIBILITY_JSON": args.observed_rollback_compatibility_json,
                "OBSERVED_ROLLBACK_COMPATIBILITY_SHA256": (
                    args.observed_rollback_compatibility_sha256
                ),
                **docker_engine_environment,
            }
            if observed_rollback or rollback_binding:
                deploy_env.pop("PRESET_ENCRYPTION_KEY", None)
            deploy_exports = " ".join(
                f"{key}={shlex.quote(value)}" for key, value in deploy_env.items()
            )
            deploy_cmd = f"{deploy_exports} bash -lc {shlex.quote(remote_deploy_script)}"
            _info("Running remote deploy")
            # A primary approval can expire during the standby check or command preparation.
            send_time = datetime.now(UTC)
            if send_time < recheck_started:
                _die("Clock moved backwards during release verification")
            if not evidence_deadlines or send_time >= min(evidence_deadlines):
                _die("Release evidence expired before deployment")
            code, deploy_out, deploy_err = _run(ssh, deploy_cmd, timeout=args.timeout)
            if observed_rollback:
                try:
                    local_observed_report = _download_observed_deploy_report(
                        ssh,
                        output=deploy_out,
                        report_dir=(project_root / args.report_dir).resolve(),
                        release_tag=tag,
                        attempt_id=report_attempt_id,
                        candidate_sha=source_commit,
                        image_id=args.prebuilt_image_id,
                        rehearsal_sha256=args.release_rehearsal_sha256,
                        baseline_sha256=args.observed_rollback_baseline_sha256,
                        compatibility_sha256=args.observed_rollback_compatibility_sha256,
                        remote_exit_code=code,
                    )
                    _info(
                        f"Downloaded verified observed deployment result: {local_observed_report}"
                    )
                except (OSError, ValueError, TypeError):
                    _die(
                        "OBSERVED_DEPLOY_REPORT_RETRIEVAL_OR_VALIDATION_FAILED; inspect the retained remote attempt"
                    )
            if code != 0:
                _warn(deploy_out.strip())
                _die(
                    f"Remote deploy failed. Exit={code}. Stderr={deploy_err.strip()}",
                    code=code if observed_rollback else 1,
                )
            out = f"{out.rstrip()}\n{deploy_out.strip()}".strip()
            for line in deploy_out.splitlines():
                if line.startswith("REPORT_PATH="):
                    report_path = line.split("=", 1)[1].strip()

        if download_pool is not None and download_future is not None:
            try:
                runtime_bundle_path = download_future.result()
            finally:
                download_pool.shutdown(wait=True)
            _info(f"Created local runtime bundle: {runtime_bundle_path}")
            if (not deploy_after_build) and (not args.keep_remote_temp):
                cleanup_build_only_after_download = True
            elif not args.keep_remote_temp:
                _run(ssh, f"rm -f {shlex.quote(remote_image_tar)}", timeout=args.timeout)

        if not observed_rollback and args.download_report and report_path:
            report_dir = (project_root / args.report_dir).resolve()
            report_dir.mkdir(parents=True, exist_ok=True)
            local_report = _local_build_report_path(report_dir, tag, report_attempt_id)
            _info(f"Downloading deployment report: {local_report}")
            sftp = ssh.open_sftp()
            try:
                sftp.get(report_path, str(local_report))
            finally:
                sftp.close()
        elif not observed_rollback and args.download_report and build_report_path:
            report_dir = (project_root / args.report_dir).resolve()
            report_dir.mkdir(parents=True, exist_ok=True)
            local_report = _local_build_report_path(report_dir, tag, report_attempt_id)
            _info(f"Downloading build-only report: {local_report}")
            sftp = ssh.open_sftp()
            try:
                try:
                    sftp.get(build_report_path, str(local_report))
                except FileNotFoundError:
                    _warn(f"Remote build report missing, skipped download: {build_report_path}")
            finally:
                sftp.close()

        if cleanup_build_only_after_download:
            _info("Cleaning remote build-only artifacts")
            _cleanup_remote_build_artifacts(
                ssh,
                tag=tag,
                build_report_path=build_report_path,
                remote_image_tar=remote_image_tar,
                remote_dir=remote_dir,
                target_dir=args.target_dir,
                timeout=args.timeout,
            )
        elif not args.keep_remote_temp:
            _run(
                ssh,
                "rm -f " + shlex.quote(build_report_path),
                timeout=args.timeout,
            )

        print(out.strip())
        return 0
    finally:
        ssh.close()


if __name__ == "__main__":
    raise SystemExit(main())
