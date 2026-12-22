#!/usr/bin/env python3
"""Create, validate, and download an AgomTradePro VPS PostgreSQL backup."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import sys
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import Any

MARKER_PREFIX = "AGOM_BACKUP_"
BACKUP_EVIDENCE_SCHEMA = "data-backup-evidence.v1"


def _info(message: str) -> None:
    print(f"[INFO] {message}")


def _error(message: str) -> None:
    print(f"[ERROR] {message}", file=sys.stderr)


def _connect_ssh(
    host: str,
    port: int,
    user: str,
    password: str,
    timeout: int,
    pinned_key: Any | None = None,
) -> Any:
    """Open an SSH connection without persisting credentials."""
    try:
        import paramiko  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError(
            "paramiko is required; install it with: python -m pip install paramiko"
        ) from exc

    client = paramiko.SSHClient()
    if pinned_key is None:
        client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    else:
        # Additional connections must authenticate the same server before login.
        alias = host if port == 22 else f"[{host}]:{port}"
        client.get_host_keys().add(alias, pinned_key.get_name(), pinned_key)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
    client.connect(
        hostname=host,
        port=port,
        username=user,
        password=password,
        look_for_keys=False,
        allow_agent=False,
        timeout=timeout,
        banner_timeout=timeout,
        auth_timeout=timeout,
    )
    return client


def _run_remote(ssh: Any, command: str, timeout: int) -> tuple[int, str, str]:
    """Run one remote command and collect its exit status and output."""
    _stdin, stdout, stderr = ssh.exec_command(command, timeout=timeout)
    output = stdout.read().decode("utf-8", errors="replace")
    error = stderr.read().decode("utf-8", errors="replace")
    return stdout.channel.recv_exit_status(), output, error


def _parse_markers(output: str) -> dict[str, str]:
    """Parse machine-readable backup markers from remote output."""
    markers: dict[str, str] = {}
    for line in output.splitlines():
        if not line.startswith(MARKER_PREFIX) or "=" not in line:
            continue
        key, value = line.split("=", 1)
        markers[key.removeprefix(MARKER_PREFIX)] = value.strip()
    return markers


def _sha256_file(path: Path) -> str:
    """Return a lowercase SHA-256 digest for a local file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _utc_iso(epoch_seconds: int) -> str:
    """Render a Unix timestamp as canonical UTC JSON time."""
    return datetime.fromtimestamp(epoch_seconds, tz=UTC).isoformat().replace("+00:00", "Z")


def _validated_marker_int(markers: dict[str, str], key: str) -> int:
    """Parse a required non-negative integer marker."""
    value = markers.get(key)
    if value is None or not value.isdigit():
        raise RuntimeError(f"Remote backup returned an invalid {key} marker")
    parsed = int(value)
    if parsed < 0:
        raise RuntimeError(f"Remote backup returned an invalid {key} marker")
    return parsed


def _validated_marker_hash(markers: dict[str, str], key: str) -> str:
    """Parse a required lowercase hexadecimal SHA-256 marker."""
    value = markers.get(key, "").lower()
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise RuntimeError(f"Remote backup returned an invalid {key} marker")
    return value


def _write_backup_evidence(
    output_path: Path,
    *,
    host: str,
    remote_path: str,
    remote_sha256: str,
    remote_size_bytes: int,
    remote_mtime_epoch: int,
    remote_collected_epoch: int,
    remote_manifest_sha256: str,
    remote_manifest_entries: int,
    local_path: Path,
) -> Path:
    """Write one immutable, content-addressed evidence envelope."""
    if remote_collected_epoch < remote_mtime_epoch:
        raise RuntimeError("Remote backup age is negative")
    partial_path = local_path.with_name(f".{local_path.name}.partial")
    if partial_path.exists():
        raise RuntimeError("A partial archive cannot produce backup evidence")
    local_size_bytes = local_path.stat().st_size
    local_sha256 = _sha256_file(local_path)
    if local_size_bytes != remote_size_bytes or local_sha256 != remote_sha256:
        raise RuntimeError("Local archive does not match the verified remote archive")

    payload: dict[str, object] = {
        "artifact_type": "data_backup_evidence",
        "schema": BACKUP_EVIDENCE_SCHEMA,
        "source": {
            "host": host,
            "remote_path": remote_path,
            "remote_collected_at": _utc_iso(remote_collected_epoch),
            "remote_mtime": _utc_iso(remote_mtime_epoch),
            "age_seconds": remote_collected_epoch - remote_mtime_epoch,
        },
        "archive": {
            "remote_sha256": remote_sha256,
            "remote_size_bytes": remote_size_bytes,
            "remote_manifest_sha256": remote_manifest_sha256,
            "remote_manifest_entries": remote_manifest_entries,
            "local_path": str(local_path),
            "local_sha256": local_sha256,
            "local_size_bytes": local_size_bytes,
            "partial_rejected": True,
        },
        "verification": {
            "remote_local_sha256_match": True,
            "remote_local_size_match": True,
            "pg_restore_manifest_verified": True,
        },
    }
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    envelope = dict(payload)
    envelope["content_hash"] = hashlib.sha256(canonical).hexdigest()
    serialized = json.dumps(envelope, ensure_ascii=False, sort_keys=True, indent=2) + "\n"

    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        try:
            existing = json.loads(output_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Existing backup evidence is not valid JSON") from exc
        if not isinstance(existing, dict) or existing != envelope:
            raise RuntimeError("Refusing to overwrite non-identical backup evidence")
        return output_path

    temporary = output_path.with_name(f".{output_path.name}.partial")
    try:
        temporary.write_text(serialized, encoding="utf-8", newline="\n")
        temporary.replace(output_path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return output_path


def _validated_archive_name(remote_path: str) -> str:
    """Return a safe archive basename or reject unexpected remote output."""
    name = PurePosixPath(remote_path).name
    if not name.startswith("postgres-") or not name.endswith(".dump"):
        raise ValueError(f"Unexpected remote backup filename: {name}")
    return name


def _remote_latest_backup_script(
    remote_backup_dir: str,
    prune_older_than_days: int,
) -> str:
    """Build a latest-download script without remote filesystem writes."""
    backup_dir = shlex.quote(remote_backup_dir)
    prune = ""
    if prune_older_than_days > 0:
        prune = f"""if [ {prune_older_than_days} -gt 0 ]; then
  find "$database_dir" -maxdepth 1 -type f -name 'postgres-*.dump' \\
    -mtime +{prune_older_than_days} ! -path "$archive" -delete
fi
"""
    return f"""set -euo pipefail
umask 077
backup_root={backup_dir}
database_dir="$backup_root/database"
[ -d "$database_dir" ] || {{ echo 'PostgreSQL backup directory is missing' >&2; exit 30; }}

postgres_cid=$(docker ps \\
  --filter label=com.docker.compose.project=agomtradepro \\
  --filter label=com.docker.compose.service=postgres \\
  --format '{{{{.ID}}}}' | head -n 1)
[ -n "$postgres_cid" ] || {{ echo 'PostgreSQL container is not running' >&2; exit 31; }}

archive=$(find "$database_dir" -maxdepth 1 -type f -name 'postgres-*.dump' \\
  -printf '%T@ %p\\n' | sort -rn | head -n 1 | cut -d ' ' -f 2-)
[ -n "$archive" ] || {{ echo 'No PostgreSQL backup was found' >&2; exit 33; }}
docker exec -i "$postgres_cid" sh -lc 'exec pg_restore --list' \\
  < "$archive" > /dev/null

{prune}
checksum=$(sha256sum "$archive" | awk '{{print $1}}')
size=$(stat -c '%s' "$archive")
mtime_epoch=$(stat -c '%Y' "$archive")
collected_epoch=$(date -u +%s)
manifest=$(docker exec -i "$postgres_cid" sh -lc 'exec pg_restore --list' < "$archive")
manifest_sha256=$(printf '%s\\n' "$manifest" | sha256sum | awk '{{print $1}}')
manifest_entries=$(printf '%s\\n' "$manifest" | sed '/^[[:space:]]*$/d' | wc -l | tr -d ' ')
printf 'AGOM_BACKUP_PATH=%s\\n' "$archive"
printf 'AGOM_BACKUP_SHA256=%s\\n' "$checksum"
printf 'AGOM_BACKUP_SIZE=%s\\n' "$size"
printf 'AGOM_BACKUP_MTIME_EPOCH=%s\\n' "$mtime_epoch"
printf 'AGOM_BACKUP_COLLECTED_EPOCH=%s\\n' "$collected_epoch"
printf 'AGOM_BACKUP_MANIFEST_SHA256=%s\\n' "$manifest_sha256"
printf 'AGOM_BACKUP_MANIFEST_ENTRIES=%s\\n' "$manifest_entries"
"""


def _remote_backup_script(
    remote_backup_dir: str,
    download_latest: bool,
    prune_older_than_days: int,
) -> str:
    """Build the guarded remote backup and validation script."""
    if download_latest:
        return _remote_latest_backup_script(remote_backup_dir, prune_older_than_days)
    backup_dir = shlex.quote(remote_backup_dir)
    mode = "create"
    return f"""set -euo pipefail
umask 077
backup_root={backup_dir}
database_dir="$backup_root/database"
mkdir -p "$database_dir"
chmod 700 "$backup_root" "$database_dir"

postgres_cid=$(docker ps \\
  --filter label=com.docker.compose.project=agomtradepro \\
  --filter label=com.docker.compose.service=postgres \\
  --format '{{{{.ID}}}}' | head -n 1)
[ -n "$postgres_cid" ] || {{ echo 'PostgreSQL container is not running' >&2; exit 31; }}

mode={mode}
if [ "$mode" = "create" ]; then
  timestamp=$(date -u +%Y%m%dT%H%M%SZ)
  archive="$database_dir/postgres-$timestamp.dump"
  temporary="$database_dir/.postgres-$timestamp.dump.partial"
  trap 'rm -f "$temporary"' EXIT
  docker exec "$postgres_cid" sh -lc \
    'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --compress=6 --no-owner --no-acl' \
    > "$temporary"
  [ -s "$temporary" ] || {{ echo 'PostgreSQL backup is empty' >&2; exit 32; }}
  docker exec -i "$postgres_cid" sh -lc 'exec pg_restore --list' \
    < "$temporary" > /dev/null
  mv "$temporary" "$archive"
  chmod 600 "$archive"
  trap - EXIT
else
  archive=$(find "$database_dir" -maxdepth 1 -type f -name 'postgres-*.dump' \
    -printf '%T@ %p\\n' | sort -rn | head -n 1 | cut -d ' ' -f 2-)
  [ -n "$archive" ] || {{ echo 'No PostgreSQL backup was found' >&2; exit 33; }}
  docker exec -i "$postgres_cid" sh -lc 'exec pg_restore --list' \
    < "$archive" > /dev/null
fi

if [ {prune_older_than_days} -gt 0 ]; then
  find "$database_dir" -maxdepth 1 -type f -name 'postgres-*.dump' \
    -mtime +{prune_older_than_days} ! -path "$archive" -delete
fi

checksum=$(sha256sum "$archive" | awk '{{print $1}}')
size=$(stat -c '%s' "$archive")
mtime_epoch=$(stat -c '%Y' "$archive")
collected_epoch=$(date -u +%s)
manifest=$(docker exec -i "$postgres_cid" sh -lc 'exec pg_restore --list' < "$archive")
manifest_sha256=$(printf '%s\\n' "$manifest" | sha256sum | awk '{{print $1}}')
manifest_entries=$(printf '%s\\n' "$manifest" | sed '/^[[:space:]]*$/d' | wc -l | tr -d ' ')
printf 'AGOM_BACKUP_PATH=%s\\n' "$archive"
printf 'AGOM_BACKUP_SHA256=%s\\n' "$checksum"
printf 'AGOM_BACKUP_SIZE=%s\\n' "$size"
printf 'AGOM_BACKUP_MTIME_EPOCH=%s\\n' "$mtime_epoch"
printf 'AGOM_BACKUP_COLLECTED_EPOCH=%s\\n' "$collected_epoch"
printf 'AGOM_BACKUP_MANIFEST_SHA256=%s\\n' "$manifest_sha256"
printf 'AGOM_BACKUP_MANIFEST_ENTRIES=%s\\n' "$manifest_entries"
"""


def _download_ranges(
    primary: Any,
    open_peer: Callable[[Any], Any],
    remote_path: str,
    partial: Path,
    offset: int,
    total: int,
    progress: Callable[[int, int], None],
) -> None:
    """Append consecutive verified-length ranges, retaining only a contiguous prefix on error."""
    block_size = 1024 * 1024
    workers = 8
    local = threading.local()
    lock = threading.Lock()
    first = True
    with ExitStack() as resources:

        def read_range(start: int) -> bytes:
            nonlocal first
            if not hasattr(local, "sftp"):
                with lock:
                    use_primary = first
                    first = False
                client = primary if use_primary else open_peer(primary)
                if not use_primary:
                    with lock:
                        resources.callback(client.close)
                sftp = client.open_sftp()
                with lock:
                    resources.callback(sftp.close)
                sftp.get_channel().settimeout(60)
                local.sftp = sftp
            stop = min(total, start + block_size)
            with local.sftp.open(remote_path, "rb") as handle:
                handle.seek(start)
                handle.prefetch(file_size=stop, max_concurrent_requests=64 // workers)
                data: bytes = handle.read(stop - start)
                if len(data) != stop - start:
                    raise RuntimeError("SFTP range length mismatch")
                return data

        # Workers read independently. Only the caller appends data, in order.
        pool = ThreadPoolExecutor(max_workers=workers)
        pending: deque[Future[bytes]] = deque()
        try:
            with partial.open("ab") as target:
                if target.tell() != offset:
                    raise RuntimeError("SFTP partial size changed")
                offsets = iter(range(offset, total, block_size))
                for start in islice(offsets, workers * 3):
                    pending.append(pool.submit(read_range, start))
                while pending:
                    block = pending.popleft().result()
                    if target.write(block) != len(block):
                        raise OSError("Short write to backup partial")
                    progress(target.tell(), total)
                    next_offset = next(offsets, None)
                    if next_offset is not None:
                        pending.append(pool.submit(read_range, next_offset))
        finally:
            pool.shutdown(wait=True, cancel_futures=True)


def _download_verified(
    ssh: Any,
    remote_path: str,
    expected_hash: str,
    expected_size: int,
    output_dir: Path,
    *,
    max_attempts: int = 5,
    reconnect: Callable[[], Any] | None = None,
    open_peer: Callable[[Any], Any] | None = None,
) -> Path:
    """Download an archive atomically, resuming bounded SFTP retries."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be positive")
    archive_name = _validated_archive_name(remote_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / archive_name
    partial = destination.with_name(f".{destination.name}.partial")
    partial.unlink(missing_ok=True)

    last_percent = -10

    def progress(transferred: int, total: int) -> None:
        nonlocal last_percent
        if total <= 0:
            return
        percent = int(transferred * 100 / total)
        if percent >= last_percent + 10 or percent == 100:
            print(f"[INFO] Download progress: {percent}%")
            last_percent = percent

    active_ssh = ssh
    transferred = 0
    for attempt in range(1, max_attempts + 1):
        sftp: Any | None = None
        try:
            transferred = partial.stat().st_size if partial.exists() else 0
            if transferred > expected_size:
                partial.unlink(missing_ok=True)
                transferred = 0
            if open_peer is not None:
                _download_ranges(
                    active_ssh,
                    open_peer,
                    remote_path,
                    partial,
                    transferred,
                    expected_size,
                    progress,
                )
                break
            sftp = active_ssh.open_sftp()
            sftp.get_channel().settimeout(60)
            with sftp.open(remote_path, "rb") as remote_handle:
                remote_handle.seek(transferred)
                # Paramiko starts prefetch at the position set by seek. Keep the
                # same bounded read window after a reconnect on high-latency links.
                if transferred < expected_size:
                    try:
                        remote_handle.prefetch(
                            file_size=expected_size,
                            max_concurrent_requests=64,
                        )
                    except (AttributeError, OSError):
                        pass
                with partial.open("ab") as local_handle:
                    while transferred < expected_size:
                        block = remote_handle.read(min(1024 * 1024, expected_size - transferred))
                        if not block:
                            raise RuntimeError("SFTP stream ended before the expected archive size")
                        remaining = expected_size - transferred
                        if len(block) > remaining:
                            raise RuntimeError("SFTP stream exceeded the expected archive size")
                        local_handle.write(block)
                        transferred += len(block)
                        progress(transferred, expected_size)
            break
        except Exception as exc:
            if attempt >= max_attempts:
                partial.unlink(missing_ok=True)
                raise RuntimeError(f"SFTP download failed after {attempt} attempts: {exc}") from exc
            transferred = partial.stat().st_size if partial.exists() else 0
            _info(
                "SFTP download interrupted; "
                f"retrying ({attempt + 1}/{max_attempts}) from {transferred} bytes"
            )
            if reconnect is not None:
                try:
                    active_ssh = reconnect()
                except Exception as reconnect_error:
                    _info(
                        f"SFTP reconnect failed; retrying the current connection: {reconnect_error}"
                    )
        finally:
            if sftp is not None:
                sftp.close()

    try:
        actual_size = partial.stat().st_size
        if actual_size != expected_size:
            raise RuntimeError(
                f"Downloaded size mismatch: expected {expected_size}, got {actual_size}"
            )
        actual_hash = _sha256_file(partial)
        if actual_hash.lower() != expected_hash.lower():
            raise RuntimeError(f"SHA-256 mismatch: expected {expected_hash}, got {actual_hash}")
        partial.replace(destination)
        checksum_file = destination.with_suffix(destination.suffix + ".sha256")
        checksum_file.write_text(f"{actual_hash}  {destination.name}\n", encoding="ascii")
        return destination
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def _build_parser() -> argparse.ArgumentParser:
    """Create the command-line parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Create a verified PostgreSQL custom-format backup on the "
            "AgomTradePro VPS and download it locally."
        )
    )
    parser.add_argument("--host", default=os.environ.get("AGOM_VPS_HOST", ""))
    parser.add_argument("--user", default=os.environ.get("AGOM_VPS_USER", "root"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("AGOM_VPS_PORT", "22")))
    parser.add_argument("--output-dir", default="backups/vps-postgres")
    parser.add_argument("--remote-backup-dir", default="/opt/agomtradepro/backups")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--download-latest", action="store_true")
    parser.add_argument("--prune-remote-older-than-days", type=int, default=0)
    parser.add_argument(
        "--evidence-output",
        help="Write an immutable JSON evidence envelope after a verified download",
    )
    parser.add_argument(
        "--download-streams",
        type=int,
        choices=(1, 8),
        default=1,
        help="Use one SFTP stream or eight ordered range readers for one verified archive.",
    )
    return parser


def main() -> int:
    """Run the backup, remote validation, download, and checksum verification."""
    args = _build_parser().parse_args()
    host = str(args.host).strip()
    user = str(args.user).strip() or "root"
    password = os.environ.get("AGOM_VPS_PASS", "")

    if not host:
        _error("AGOM_VPS_HOST is required")
        return 2
    if not password:
        _error("AGOM_VPS_PASS is required")
        return 2
    if args.prune_remote_older_than_days < 0:
        _error("--prune-remote-older-than-days cannot be negative")
        return 2
    if not str(args.remote_backup_dir).startswith("/"):
        _error("--remote-backup-dir must be an absolute path")
        return 2

    action = "Downloading latest verified backup" if args.download_latest else "Creating backup"
    _info(f"{action} on {user}@{host}:{args.port}")
    ssh = None
    try:
        ssh = _connect_ssh(
            host=host,
            port=args.port,
            user=user,
            password=password,
            timeout=args.timeout,
        )
        script = _remote_backup_script(
            remote_backup_dir=args.remote_backup_dir,
            download_latest=args.download_latest,
            prune_older_than_days=args.prune_remote_older_than_days,
        )
        command = "bash -lc " + shlex.quote(script)
        code, output, error = _run_remote(ssh, command, timeout=args.timeout)
        if code != 0:
            detail = error.strip() or output.strip() or f"exit code {code}"
            raise RuntimeError(f"Remote backup failed: {detail}")

        markers = _parse_markers(output)
        required = {
            "PATH",
            "SHA256",
            "SIZE",
            "MTIME_EPOCH",
            "COLLECTED_EPOCH",
            "MANIFEST_SHA256",
            "MANIFEST_ENTRIES",
        }
        missing = sorted(required.difference(markers))
        if missing:
            raise RuntimeError(f"Remote backup omitted markers: {', '.join(missing)}")

        remote_path = markers["PATH"]
        expected_hash = _validated_marker_hash(markers, "SHA256")
        expected_size = _validated_marker_int(markers, "SIZE")
        if expected_size <= 0:
            raise RuntimeError("Remote backup returned an invalid size")
        remote_mtime_epoch = _validated_marker_int(markers, "MTIME_EPOCH")
        remote_collected_epoch = _validated_marker_int(markers, "COLLECTED_EPOCH")
        remote_manifest_sha256 = _validated_marker_hash(markers, "MANIFEST_SHA256")
        remote_manifest_entries = _validated_marker_int(markers, "MANIFEST_ENTRIES")
        if remote_manifest_entries <= 0:
            raise RuntimeError("Remote backup returned an invalid manifest entry count")
        if remote_collected_epoch < remote_mtime_epoch:
            raise RuntimeError("Remote backup returned a negative archive age")

        _info(f"Remote archive validated: {remote_path} ({expected_size} bytes)")

        pinned_key = (
            ssh.get_transport().get_remote_server_key() if args.download_streams == 8 else None
        )

        def open_peer(primary: Any) -> Any:
            if pinned_key is None or primary.get_transport().get_remote_server_key() != pinned_key:
                raise RuntimeError("Backup server identity changed")
            return _connect_ssh(
                host=host,
                port=args.port,
                user=user,
                password=password,
                timeout=min(30, args.timeout),
                pinned_key=pinned_key,
            )

        def reconnect() -> Any:
            nonlocal ssh
            if ssh is not None:
                ssh.close()
            ssh = _connect_ssh(
                host=host,
                port=args.port,
                user=user,
                password=password,
                timeout=args.timeout,
                pinned_key=pinned_key,
            )
            return ssh

        destination = _download_verified(
            ssh=ssh,
            remote_path=remote_path,
            expected_hash=expected_hash,
            expected_size=expected_size,
            output_dir=Path(args.output_dir).expanduser().resolve(),
            reconnect=reconnect,
            open_peer=open_peer if args.download_streams == 8 else None,
        )
        _info(f"Local archive: {destination}")
        _info(f"SHA-256: {expected_hash}")
        if args.evidence_output:
            evidence_path = _write_backup_evidence(
                Path(args.evidence_output),
                host=host,
                remote_path=remote_path,
                remote_sha256=expected_hash,
                remote_size_bytes=expected_size,
                remote_mtime_epoch=remote_mtime_epoch,
                remote_collected_epoch=remote_collected_epoch,
                remote_manifest_sha256=remote_manifest_sha256,
                remote_manifest_entries=remote_manifest_entries,
                local_path=destination,
            )
            _info(f"Evidence artifact: {evidence_path}")
        _info("Backup and download completed successfully")
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        _error(str(exc))
        return 1
    finally:
        if ssh is not None:
            ssh.close()


if __name__ == "__main__":
    raise SystemExit(main())
