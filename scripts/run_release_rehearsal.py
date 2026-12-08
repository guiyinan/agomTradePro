#!/usr/bin/env python3
"""Run the ordered, non-deploying S6 release rehearsal."""

from __future__ import annotations

import argparse
import errno
import hashlib
import importlib
import importlib.metadata
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol, cast, runtime_checkable
from urllib.parse import unquote, urlsplit
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.data_center.infrastructure.rehearsal_identity import (
    RehearsalProviderIdentity,
    parse_rehearsal_identities,
    rehearsal_identities_digest,
    rehearsal_identities_payload,
)
from shared.release_rehearsal_file_io import RehearsalFileReadError, read_regular_file
from shared.release_rehearsal_stage_environment import (
    MINIMUM_AVAILABLE_MEMORY_BYTES,
    MINIMUM_PREBUILD_FREE_DISK_BYTES,
    DockerBuildObservation,
    DockerBuildPolicy,
    StageEnvironmentInputs,
    StageEnvironmentIssue,
    evaluate_stage_environment,
    github_token_format_valid,
    github_token_from_environment,
    load_docker_build_policy,
    parse_docker_build_observation,
    parse_dynamic_issues,
)
from shared.runtime_log_paths import READ_ONLY_RUNTIME_LOG_DIRECTORY, RUNTIME_LOG_DIRECTORY_ENV


class _Checkpoint(Protocol):
    """Typed boundary for the helper imported by both script and package entrypoints."""

    records: dict[str, dict[str, object]]

    def done(self, stage: str) -> bool:
        """Return whether validated artifacts exist for this stage."""
        ...

    def complete(self, stage: str, artifacts: Sequence[Path]) -> None:
        """Save validated stage artifacts."""
        ...

    def prepare(self, stage: str, paths: Sequence[Path], *, resume: bool) -> None:
        """Preserve incomplete attempts before retrying."""
        ...


class _CheckpointFactory(Protocol):
    def __call__(
        self,
        root: Path,
        binding: Mapping[str, object],
        *,
        resume: bool,
        max_age_hours: float,
        stage_order: Sequence[str],
    ) -> _Checkpoint:
        """Open a new or verified existing journal."""
        ...


# scripts/ is a namespace directory. Match the deployment entrypoint's explicit
# import boundary so direct-file mypy checks do not load this helper twice.
_checkpoint_module = importlib.import_module("scripts.rehearsal_checkpoint")
Checkpoint = cast(_CheckpointFactory, _checkpoint_module.Checkpoint)
atomic_json = cast(Callable[[Path, Mapping[str, object]], None], _checkpoint_module.atomic_json)
file_digest = cast(Callable[[Path], str], _checkpoint_module.file_digest)
run_lock = cast(Callable[[Path], AbstractContextManager[None]], _checkpoint_module.run_lock)

SHA, COMMIT = re.compile(r"[0-9a-f]{64}"), re.compile(r"[0-9a-f]{40}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
TAG = re.compile(r"[0-9]{14}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
STABLE_REHEARSAL_CODE = re.compile(r"^CommandError: (REHEARSAL_[A-Z0-9_]{3,96})\s*$", re.MULTILINE)
STABLE_REHEARSAL_HEADROOM_ERROR_CODE = re.compile(
    r"\[ERROR\]\s+(REHEARSAL_BUILD_DISK_HEADROOM_(?:INSUFFICIENT|UNAVAILABLE))(?=[:\s]|$)"
)
STABLE_REHEARSAL_DOCKER_BUILD_ERROR_CODE = re.compile(
    r"\[ERROR\]\s+(REHEARSAL_DOCKER_BUILDER_(?:POLICY_INVALID|PREFLIGHT_FAILED|MODE_MISMATCH)"
    r"|REHEARSAL_DOCKER_BUILD_FAILED|REHEARSAL_DOCKER_ENGINE_PREFLIGHT_FAILED)(?=[:\s]|$)"
)
STABLE_REHEARSAL_CODE_VALUE = re.compile(r"REHEARSAL_[A-Z0-9_]{3,96}")
FINANCIAL_SCOPE_AUTHORIZATION_ERROR_CODES = frozenset(
    {
        "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_ALREADY_EXISTS",
        "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_AUTHENTICATION_FAILED",
        "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_BINDING_INVALID",
        "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_FAILED",
        "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_INPUT_INVALID",
        "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_READBACK_FAILED",
    }
)
IMAGE_NAME = "agomtradepro-web"
MIGRATION_COMMAND_RESULT_SCHEMA = "release.s6-isolated-database-migration-result.v1"
MIGRATION_REPORT_SCHEMA = "release.isolated-database-migrations.v1"
STAGES = (
    "isolated_database_migrations",
    "financial_scope_authorization",
    "provider_probe",
    "response_replay",
    "full_universe_capacity",
    "production_policy_parity",
    "isolated_postgresql_write",
    "github_ci_evidence",
    "akshare_financial_slice",
    "financial_scope_capacity",
    "bundle_build",
    "release_validator",
)
REQUIRED_PARAMIKO_VERSION = "5.0.0"
_CONTAINER_TEMP_ROOT = "/tmp"
_FINANCIAL_SCOPE_CONTAINER_OUTPUT_DIR = f"{_CONTAINER_TEMP_ROOT}/agom-s6-financial-scope-stage"
_BUNDLE_BUILD_TIMEOUT_SECONDS = 1800.0
_SECRET_READ_TIMEOUT_SECONDS = 30.0
_INSECURE_DJANGO_SECRET_KEY_PATTERNS = (
    "django-insecure",
    "change-this",
    "dev-only",
    "test-only",
    "xxx",
    "example",
    "placeholder",
)


@dataclass(frozen=True)
class Command:
    """One command passed through the injectable execution boundary."""

    argv: tuple[str, ...]
    cwd: Path
    env: Mapping[str, str]
    timeout_seconds: float
    label: str
    artifact_dir: Path | None = None
    stdin_text: str | None = None


@dataclass(frozen=True)
class CommandResult:
    """Subprocess status and captured output."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


class CommandRunner(Protocol):
    """Injectable command runner for safe orchestration tests."""

    def run(self, command: Command) -> CommandResult:
        """Execute a command without a shell."""


@runtime_checkable
class CancellableCommandRunner(CommandRunner, Protocol):
    """Command runner that can stop every subprocess owned by this run."""

    def cancel(self) -> None:
        """Stop all active commands after an operator interruption."""


class _FChown(Protocol):
    """Callable shape for descriptor-based POSIX group ownership changes."""

    def __call__(self, descriptor: int, uid: int, gid: int) -> None:
        """Change one opened filesystem entry's owner/group."""


class _FChmod(Protocol):
    """Callable shape for descriptor-based POSIX permission changes."""

    def __call__(self, descriptor: int, mode: int) -> None:
        """Change permissions on one opened filesystem entry."""


class SubprocessRunner:
    """Production runner that captures output and never invokes a shell."""

    def __init__(
        self,
        progress_dir: Path | None = None,
        activity_status_path: Path | None = None,
    ) -> None:
        self.progress_dir = progress_dir
        self.activity_status_path = activity_status_path
        self._cancelled = threading.Event()
        self._active_lock = threading.Lock()
        self._active_processes: dict[int, subprocess.Popen[str]] = {}
        self._progress_lock = threading.Lock()
        self._active_progress: dict[str, dict[str, object]] = {}

    def cancel(self) -> None:
        """Stop all active process groups launched by this runner."""

        self._cancelled.set()
        with self._active_lock:
            processes = tuple(self._active_processes.values())
        for process in processes:
            try:
                self._stop_process(process)
            except (OSError, subprocess.SubprocessError):
                if process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        pass

    def _progress(
        self,
        command: Command,
        invocation_id: str,
        started: float,
        *,
        outcome: str,
        stdout: str | bytes = "",
        stderr: str | bytes = "",
        returncode: int | None = None,
    ) -> None:
        if self.progress_dir is None:
            return
        self.progress_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        error_text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else stderr
        output_text = stdout.decode("utf-8", "replace") if isinstance(stdout, bytes) else stdout
        diagnostic_text = output_text + "\n" + error_text
        # Only allow-listed diagnostic categories leave the subprocess boundary.
        # No argv, environment, raw exception message or provider response is persisted.
        categories = [
            name
            for name, pattern in (
                ("database", r"OperationalError|connection refused|could not connect"),
                ("permission", r"PermissionError|permission denied"),
                ("network", r"NameResolutionError|Name or service not known|network .*not found"),
                ("timeout", r"TimeoutExpired|timed out"),
                ("syntax", r"SyntaxError"),
            )
            if re.search(pattern, diagnostic_text, re.IGNORECASE)
        ]
        frames = [
            {
                "file": Path(filename.replace("\\", "/")).name,
                "line": int(line),
                "function": function,
            }
            for filename, line, function in re.findall(
                r'File "([^"\r\n]+\.py)", line ([0-9]+), in ([A-Za-z0-9_<>]+)', diagnostic_text
            )[-8:]
        ]
        payload: dict[str, object] = {
            "schema": "release.rehearsal-command-progress.v1",
            "invocation_id": invocation_id,
            "command": command.label,
            "outcome": outcome,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "timeout_seconds": command.timeout_seconds,
            "returncode": returncode,
            "stdout_bytes": len(stdout if isinstance(stdout, bytes) else stdout.encode()),
            "stderr_bytes": len(stderr if isinstance(stderr, bytes) else stderr.encode()),
            "diagnostic_categories": categories,
            "traceback_locations": frames,
            "stable_error_codes": sorted(set(STABLE_REHEARSAL_CODE.findall(diagnostic_text))),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        with self._progress_lock:
            atomic_json(self.progress_dir / "current-command.json", payload)
            active_dir = self.progress_dir / "active-commands"
            active_dir.mkdir(mode=0o700, exist_ok=True)
            active_path = active_dir / f"{invocation_id}.json"
            if outcome == "running":
                self._active_progress[invocation_id] = payload
                atomic_json(active_path, payload)
            else:
                self._active_progress.pop(invocation_id, None)
                active_path.unlink(missing_ok=True)
            active_commands = sorted(
                self._active_progress.values(),
                key=lambda item: (str(item["command"]), str(item["invocation_id"])),
            )
            active_summary: dict[str, object] = {
                "schema": "release.rehearsal-active-commands.v1",
                "active_count": len(active_commands),
                "active_commands": active_commands,
                "updated_at": datetime.now(UTC).isoformat(),
            }
            atomic_json(self.progress_dir / "active-commands.json", active_summary)
            if self.activity_status_path is not None:
                atomic_json(self.activity_status_path, active_summary)
            if outcome != "running":
                atomic_json(self.progress_dir / f"{command.label}-{invocation_id}.json", payload)

    def run(self, command: Command) -> CommandResult:
        """Run one command and convert launch errors to a failed result."""
        environment = os.environ.copy()
        environment.pop("GITHUB_TOKEN", None)
        environment.pop("GH_TOKEN", None)
        environment.update(command.env)
        started = time.monotonic()
        invocation_id = uuid4().hex
        self._progress(command, invocation_id, started, outcome="running")
        if self._cancelled.is_set():
            self._progress(command, invocation_id, started, outcome="interrupted", returncode=130)
            return CommandResult(130)
        try:
            process = subprocess.Popen(
                command.argv,
                cwd=command.cwd,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE if command.stdin_text is not None else subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=sys.platform != "win32",
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                    if sys.platform == "win32"
                    else 0
                ),
            )
            with self._active_lock:
                self._active_processes[process.pid] = process
            try:
                pending_input = command.stdin_text
                with process:
                    while True:
                        if self._cancelled.is_set():
                            self._stop_process(process)
                            stdout, stderr = process.communicate(timeout=10)
                            self._progress(
                                command,
                                invocation_id,
                                started,
                                outcome="interrupted",
                                stdout=stdout,
                                stderr=stderr,
                                returncode=130,
                            )
                            self._remove_stage_container(command)
                            return CommandResult(130, stdout, stderr)
                        remaining = command.timeout_seconds - (time.monotonic() - started)
                        try:
                            stdout, stderr = process.communicate(
                                input=pending_input, timeout=max(0.001, min(5, remaining))
                            )
                            pending_input = None
                            break
                        except subprocess.TimeoutExpired as exc:
                            pending_input = None
                            self._progress(
                                command,
                                invocation_id,
                                started,
                                outcome="running",
                                stdout=exc.output or b"",
                                stderr=exc.stderr or b"",
                            )
                            if time.monotonic() - started >= command.timeout_seconds:
                                self._stop_process(process)
                                stdout, stderr = process.communicate(timeout=10)
                                self._progress(
                                    command,
                                    invocation_id,
                                    started,
                                    outcome="timed_out",
                                    stdout=stdout,
                                    stderr=stderr + "\nTimeoutExpired",
                                    returncode=124,
                                )
                                self._remove_stage_container(command)
                                return CommandResult(124, stdout, stderr)
                        except KeyboardInterrupt:
                            self._stop_process(process)
                            self._remove_stage_container(command)
                            self._progress(
                                command,
                                invocation_id,
                                started,
                                outcome="interrupted",
                                returncode=130,
                            )
                            raise
            finally:
                with self._active_lock:
                    self._active_processes.pop(process.pid, None)
            if self._cancelled.is_set():
                self._progress(
                    command,
                    invocation_id,
                    started,
                    outcome="interrupted",
                    stdout=stdout,
                    stderr=stderr,
                    returncode=130,
                )
                self._remove_stage_container(command)
                return CommandResult(130, stdout, stderr)
            self._progress(
                command,
                invocation_id,
                started,
                outcome="success" if process.returncode == 0 else "failed",
                stdout=stdout,
                stderr=stderr,
                returncode=process.returncode,
            )
            return CommandResult(process.returncode, stdout, stderr)
        except (OSError, subprocess.SubprocessError) as exc:
            self._progress(
                command,
                invocation_id,
                started,
                outcome="launch_failed",
                stderr=type(exc).__name__,
                returncode=127,
            )
            return CommandResult(127, stderr=type(exc).__name__)

    def _stop_process(self, process: subprocess.Popen[str]) -> None:
        """Stop only this command's process tree so inherited pipes cannot hang a timeout."""
        if sys.platform == "win32":
            subprocess.run(
                ("taskkill", "/PID", str(process.pid), "/T", "/F"),
                capture_output=True,
                timeout=10,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if process.poll() is None:
                process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def _remove_stage_container(self, command: Command) -> None:
        """Remove only the uniquely named container launched by this command."""
        if command.argv[:2] != ("docker", "run") or "--name" not in command.argv:
            return
        name = command.argv[command.argv.index("--name") + 1]
        if re.fullmatch(r"agom-s6-stage-[0-9a-f]{32}", name) is None:
            return
        cleanup = subprocess.run(
            ("docker", "rm", "--force", name), capture_output=True, timeout=30, check=False
        )
        if cleanup.returncode:
            raise OSError("S6_CONTAINER_CLEANUP_FAILED")


@dataclass(frozen=True)
class RehearsalConfig:
    """Explicit existing-command inputs; no deployment command is accepted."""

    root: Path
    output_dir: Path
    build_host: str
    build_user: str
    password_file: Path
    provider_env_file: Path
    isolated_postgres_env_file: Path
    isolated_migrator_env_file: Path
    docker_network: str
    isolated_database_name: str
    isolated_database_host: str
    isolated_database_container: str
    isolated_redis_host: str
    isolated_redis_container: str
    target_trade_date: str
    universe_sha256: str
    provider_identities_path: Path
    provider_settings_json: Path
    unit_contract_path: Path
    transport_input_paths: tuple[Path, ...]
    quote_provider_id: int
    valuation_provider_id: int
    provider_request_limit: int
    provider_window_seconds: float
    task_deadline_seconds: float
    lock_wait_limit_seconds: float
    github_repository: str
    github_run_id: int
    financial_scope_owner: str
    financial_scope_owner_password_fd: int
    max_age_hours: float = 24.0
    build_timeout_seconds: int = 3600
    stage_timeout_seconds: int = 3600
    provider_probe_timeout_seconds: int = 1800
    max_dispatches: int = 100
    resume: bool = False


@dataclass(frozen=True)
class Identity:
    """Source/image/scope identity frozen before running producer stages."""

    candidate_sha: str
    candidate_image_id: str
    release_tag: str
    image_tag: str
    target_trade_date: str
    universe_sha256: str
    provider_identities_sha256: str
    provider_settings_raw_file_sha256: str
    provider_settings_canonical_payload_sha256: str


@dataclass(frozen=True)
class RehearsalInputs:
    """Validated input bytes and identities captured once at rehearsal startup."""

    target_date: date
    provider_identities: tuple[RehearsalProviderIdentity, ...]
    provider_identities_sha256: str
    provider_identities_raw: bytes
    provider_settings_raw: bytes
    provider_settings_raw_file_sha256: str
    provider_settings_canonical_payload_sha256: str
    unit_contract_raw: bytes
    provider_env_raw: bytes
    isolated_env_raw: bytes
    migrator_env_raw: bytes


@dataclass(frozen=True)
class StageSpec:
    """One fixed stage in the release rehearsal sequence."""

    name: str
    report_name: str
    argv: tuple[str, ...]
    env_files: tuple[Path, ...]
    image_bound: bool = True
    retain_responses: bool = False
    mounts: tuple[tuple[Path, str, bool], ...] = ()
    environment: tuple[tuple[str, str], ...] = ()
    stdin_open: bool = False


@dataclass(frozen=True)
class IsolatedDatabaseMigrationObservation:
    """Secret-free migration state reported by the candidate migration process."""

    started_at: datetime
    finished_at: datetime
    pending_before: tuple[str, ...]
    pending_after: tuple[str, ...]
    applied_migrations: tuple[str, ...]
    database_port: int
    database_address: str


@dataclass(frozen=True)
class IsolatedDatabaseIdentity:
    """Network-scoped container identity proven by Docker inspect."""

    container_id: str
    address: str


class RehearsalBlocked(RuntimeError):
    """Stable stage and error code safe to show to an operator."""

    def __init__(self, stage: str, code: str) -> None:
        super().__init__(f"{stage}:{code}")
        self.stage = stage
        self.code = code


def _object(value: object, code: str) -> dict[str, object]:
    """Narrow decoded JSON into a string-keyed object."""
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(code)
    return cast(dict[str, object], value)


def _read_file(path: Path, maximum: int = 16_777_216) -> bytes:
    """Read a bounded regular file through the shared no-follow descriptor check."""
    try:
        return read_regular_file(path.parent, path.name, maximum)
    except RehearsalFileReadError as exc:
        raise ValueError("S6_INPUT_FILE_INVALID") from exc


def _read_secret_fd(
    descriptor: int,
    *,
    timeout_seconds: float = _SECRET_READ_TIMEOUT_SECONDS,
) -> str:
    """Consume one bounded UTF-8 secret from a caller-owned inherited descriptor."""

    if type(descriptor) is not int or descriptor < 3 or timeout_seconds <= 0:
        raise RehearsalBlocked(
            "financial_scope_authorization",
            "S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_UNAVAILABLE",
        )
    chunks: list[bytes] = []
    total = 0
    deadline = time.monotonic() + timeout_seconds
    previous_blocking: bool | None = None
    get_blocking = cast(Callable[[int], bool], vars(os)["get_blocking"])
    set_blocking = cast(Callable[[int, bool], None], vars(os)["set_blocking"])
    try:
        previous_blocking = get_blocking(descriptor)
        set_blocking(descriptor, False)
        while total <= 1025:
            if time.monotonic() >= deadline:
                raise RehearsalBlocked(
                    "financial_scope_authorization",
                    "S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_UNAVAILABLE",
                )
            try:
                chunk = os.read(descriptor, min(1026 - total, 256))
            except BlockingIOError:
                time.sleep(min(0.01, max(deadline - time.monotonic(), 0.0)))
                continue
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    except OSError as exc:
        raise RehearsalBlocked(
            "financial_scope_authorization",
            "S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_UNAVAILABLE",
        ) from exc
    finally:
        if previous_blocking is not None:
            try:
                set_blocking(descriptor, previous_blocking)
            except OSError:
                pass
    raw = b"".join(chunks)
    if not raw or len(raw) > 1025 or b"\x00" in raw or not raw.endswith(b"\n"):
        raise RehearsalBlocked(
            "financial_scope_authorization",
            "S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_INVALID",
        )
    try:
        secret = raw[:-1].decode("utf-8")
    except UnicodeError as exc:
        raise RehearsalBlocked(
            "financial_scope_authorization",
            "S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_INVALID",
        ) from exc
    if not secret or "\r" in secret or "\n" in secret:
        raise RehearsalBlocked(
            "financial_scope_authorization",
            "S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_INVALID",
        )
    return secret


def _secret_descriptor_is_anonymous_pipe(descriptor: int) -> bool:
    """Return whether a credential descriptor is an inherited anonymous pipe."""

    try:
        return stat.S_ISFIFO(os.fstat(descriptor).st_mode)
    except OSError:
        return False


def _write_json(path: Path, payload: Mapping[str, object], *, read_only: bool = False) -> None:
    """Create a JSON file exclusively and optionally remove write permission."""
    raw = (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode("utf-8")
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if read_only:
        path.chmod(0o444)


def _canonical_provider_settings_digest(payload: Mapping[str, object]) -> str:
    """Hash the canonical JSON form of a provider settings payload."""
    canonical = json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _freeze_provider_settings_snapshot(run_dir: Path, inputs: RehearsalInputs) -> Path:
    """Create or verify the read-only settings copy captured at startup."""
    input_dir = run_dir / "inputs"
    if input_dir.is_symlink():
        raise ValueError("S6_PROVIDER_SETTINGS_SNAPSHOT_INVALID")
    input_dir.mkdir(exist_ok=True)
    path = input_dir / "provider-settings.json"
    if path.is_symlink():
        raise ValueError("S6_PROVIDER_SETTINGS_SNAPSHOT_INVALID")
    if path.exists():
        if _read_file(path, 65_536) != inputs.provider_settings_raw:
            raise ValueError("S6_PROVIDER_SETTINGS_SNAPSHOT_MISMATCH")
    else:
        with path.open("xb") as stream:
            stream.write(inputs.provider_settings_raw)
            stream.flush()
            os.fsync(stream.fileno())
    if hashlib.sha256(_read_file(path, 65_536)).hexdigest() != (
        inputs.provider_settings_raw_file_sha256
    ):
        raise ValueError("S6_PROVIDER_SETTINGS_SNAPSHOT_MISMATCH")
    path.chmod(0o444)
    return path


def _freeze_private_input(path: Path, raw: bytes) -> Path:
    """Freeze one startup-captured env file without ever decoding or logging it."""

    if path.is_symlink():
        raise ValueError("S6_PRIVATE_INPUT_SNAPSHOT_INVALID")
    if path.exists():
        if _read_file(path, 16_384) != raw:
            raise ValueError("S6_PRIVATE_INPUT_SNAPSHOT_MISMATCH")
    else:
        with path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    path.chmod(0o400 if os.name == "posix" else 0o444)
    return path


def _invoke(
    runner: CommandRunner,
    *,
    argv: Sequence[str],
    root: Path,
    label: str,
    timeout: float,
    env: Mapping[str, str] | None = None,
    artifact_dir: Path | None = None,
    stdin_text: str | None = None,
) -> CommandResult:
    """Run one stage and expose only an unambiguous stable rehearsal error code."""
    result = runner.run(
        Command(
            tuple(argv),
            root,
            env or {},
            timeout,
            label,
            artifact_dir,
            stdin_text,
        )
    )
    if result.returncode:
        output = result.stdout + "\n" + result.stderr
        safe_codes = set(STABLE_REHEARSAL_CODE.findall(output))
        safe_codes.update(STABLE_REHEARSAL_HEADROOM_ERROR_CODE.findall(output))
        safe_codes.update(STABLE_REHEARSAL_DOCKER_BUILD_ERROR_CODE.findall(output))
        for line in output.splitlines():
            try:
                payload: object = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict) or set(payload) != {"outcome", "code"}:
                continue
            code = payload.get("code")
            if (
                payload.get("outcome") == "blocked"
                and isinstance(code, str)
                and STABLE_REHEARSAL_CODE_VALUE.fullmatch(code) is not None
            ):
                safe_codes.add(code)
        if label == "financial_scope_authorization":
            safe_codes.intersection_update(FINANCIAL_SCOPE_AUTHORIZATION_ERROR_CODES)
        code = (
            "S6_STAGE_TIMEOUT"
            if result.returncode == 124
            else safe_codes.pop() if len(safe_codes) == 1 else "S6_STAGE_COMMAND_FAILED"
        )
        raise RehearsalBlocked(label, code)
    return result


def _invoke_container_stage(
    runner: CommandRunner,
    *,
    argv: Sequence[str],
    root: Path,
    label: str,
    timeout: float,
    env: Mapping[str, str],
    artifact_dir: Path,
    container_gid: int,
    writable_subdirectories: Sequence[str] = (),
    stdin_text: str | None = None,
) -> CommandResult:
    """Grant candidate-group access to declared outputs, then seal their directories."""

    if artifact_dir.is_symlink() or not artifact_dir.is_dir():
        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID")
    directory_fd: int | None = None
    if os.name == "posix":
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            directory_fd = os.open(artifact_dir, flags)
            initial = os.fstat(directory_fd)
        except OSError as exc:
            if directory_fd is not None:
                os.close(directory_fd)
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID") from exc
    else:
        initial = artifact_dir.stat()
    identity = (initial.st_dev, initial.st_ino)
    writable_identities: dict[str, tuple[tuple[int, int], int]] = {}
    changed = False
    seal_error_code: str | None = None
    try:
        if os.name == "posix":
            fchown = cast(_FChown | None, getattr(os, "fchown", None))
            fchmod = cast(_FChmod | None, getattr(os, "fchmod", None))
            if fchown is None or fchmod is None or directory_fd is None:
                raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_UNAVAILABLE")
            try:
                fchown(directory_fd, -1, container_gid)
                # A stage with writable children needs to prevent the container group
                # from replacing those children through the parent directory.
                parent_mode = 0o2750 if writable_subdirectories else 0o2770
                fchmod(directory_fd, parent_mode)
            except OSError as exc:
                raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED") from exc
            writable = os.fstat(directory_fd)
            if writable.st_gid != container_gid or stat.S_IMODE(writable.st_mode) != parent_mode:
                raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED")
            for relative in writable_subdirectories:
                writable_identities[relative] = _prepare_container_writable_subdirectory(
                    directory_fd,
                    relative,
                    container_gid=container_gid,
                    label=label,
                )
        else:
            # This path-based fallback exists for local Windows tests. The production
            # S6 runner requires POSIX descriptor/no-follow semantics and Linux CI.
            artifact_dir.chmod(0o770)
            for relative in writable_subdirectories:
                child_identity = _prepare_path_writable_subdirectory(
                    artifact_dir,
                    relative,
                    label=label,
                )
                writable_identities[relative] = (child_identity, -1)
        return _invoke(
            runner,
            argv=argv,
            root=root,
            label=label,
            timeout=timeout,
            env=env,
            artifact_dir=artifact_dir,
            stdin_text=stdin_text,
        )
    finally:
        changed = True
        try:
            current = artifact_dir.lstat()
            changed = artifact_dir.is_symlink() or (current.st_dev, current.st_ino) != identity
        except OSError:
            pass
        try:
            for relative, (child_identity, child_fd) in writable_identities.items():
                try:
                    if os.name == "posix":
                        if directory_fd is None:
                            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID")
                        _seal_container_writable_subdirectory(
                            directory_fd,
                            relative,
                            expected_identity=child_identity,
                            descriptor=child_fd,
                            label=label,
                        )
                    else:
                        _seal_path_writable_subdirectory(
                            artifact_dir,
                            relative,
                            expected_identity=child_identity,
                            label=label,
                        )
                except RehearsalBlocked as exc:
                    seal_error_code = exc.code
                finally:
                    if os.name == "posix":
                        try:
                            os.close(child_fd)
                        except OSError:
                            seal_error_code = "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED"
            try:
                if os.name == "posix":
                    if directory_fd is None:
                        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID")
                    fchmod = cast(_FChmod | None, getattr(os, "fchmod", None))
                    if fchmod is None:
                        raise OSError("descriptor chmod unavailable")
                    fchmod(directory_fd, 0o750)
                    sealed_root = os.fstat(directory_fd)
                    if stat.S_IMODE(sealed_root.st_mode) != 0o750:
                        raise OSError("stage directory seal verification failed")
                else:
                    artifact_dir.chmod(0o750)
            except OSError:
                seal_error_code = "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED"
        finally:
            if directory_fd is not None:
                os.close(directory_fd)
        if changed:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED")
        if seal_error_code is not None:
            raise RehearsalBlocked(label, seal_error_code)


_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _prepare_container_writable_subdirectory(
    root_fd: int,
    relative: str,
    *,
    container_gid: int,
    label: str,
) -> tuple[tuple[int, int], int]:
    """Create or open one safe stage child and grant only the candidate group write access."""

    _validate_stage_child_name(relative, label=label)
    descriptor: int | None = None
    expected_identity: tuple[int, int] | None = None
    try:
        try:
            metadata = os.stat(relative, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            try:
                os.mkdir(relative, 0o2770, dir_fd=root_fd)
            except FileExistsError:
                pass
            metadata = os.stat(relative, dir_fd=root_fd, follow_symlinks=False)
        if not stat.S_ISDIR(metadata.st_mode):
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID")
        descriptor = os.open(relative, _DIRECTORY_FLAGS, dir_fd=root_fd)
    except RehearsalBlocked:
        raise
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID") from exc
        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED") from exc
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISDIR(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
            metadata.st_dev,
            metadata.st_ino,
        ):
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED")
        expected_identity = (opened.st_dev, opened.st_ino)
        try:
            fchown = cast(_FChown | None, getattr(os, "fchown", None))
            fchmod = cast(_FChmod | None, getattr(os, "fchmod", None))
            if fchown is None or fchmod is None:
                raise OSError("descriptor permissions unavailable")
            fchown(descriptor, -1, container_gid)
            fchmod(descriptor, 0o2770)
        except OSError as exc:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED") from exc
        writable = os.fstat(descriptor)
        if writable.st_gid != container_gid or stat.S_IMODE(writable.st_mode) != 0o2770:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED")
        return ((writable.st_dev, writable.st_ino), descriptor)
    except RehearsalBlocked:
        try:
            if expected_identity is not None:
                _seal_failed_container_writable_subdirectory(
                    descriptor,
                    expected_identity=expected_identity,
                    label=label,
                )
        finally:
            os.close(descriptor)
        raise
    except OSError as exc:
        try:
            if expected_identity is not None:
                _seal_failed_container_writable_subdirectory(
                    descriptor,
                    expected_identity=expected_identity,
                    label=label,
                )
        finally:
            os.close(descriptor)
        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED") from exc


def _seal_failed_container_writable_subdirectory(
    descriptor: int,
    *,
    expected_identity: tuple[int, int] | None,
    label: str,
) -> None:
    """Roll back a partially prepared child through its already-open descriptor."""

    try:
        metadata = os.fstat(descriptor)
        if (
            expected_identity is not None
            and (metadata.st_dev, metadata.st_ino) != expected_identity
        ):
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED")
        fchmod = cast(_FChmod | None, getattr(os, "fchmod", None))
        if fchmod is None:
            raise OSError("descriptor chmod unavailable")
        fchmod(descriptor, 0o750)
        sealed = os.fstat(descriptor)
        if stat.S_IMODE(sealed.st_mode) != 0o750:
            raise OSError("stage child rollback verification failed")
    except OSError as exc:
        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED") from exc


def _seal_container_writable_subdirectory(
    root_fd: int,
    relative: str,
    *,
    expected_identity: tuple[int, int],
    descriptor: int,
    label: str,
) -> None:
    """Seal one child directory through its descriptor after validating its identity."""

    _validate_stage_child_name(relative, label=label)
    try:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != expected_identity:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED")
        try:
            fchmod = cast(_FChmod | None, getattr(os, "fchmod", None))
            if fchmod is None:
                raise OSError("descriptor chmod unavailable")
            fchmod(descriptor, 0o750)
        except OSError as exc:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED") from exc
        sealed = os.fstat(descriptor)
        if (sealed.st_dev, sealed.st_ino) != expected_identity or stat.S_IMODE(
            sealed.st_mode
        ) != 0o750:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED")
        try:
            path_metadata = os.stat(relative, dir_fd=root_fd, follow_symlinks=False)
        except OSError as exc:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED") from exc
        if (
            not stat.S_ISDIR(path_metadata.st_mode)
            or (
                path_metadata.st_dev,
                path_metadata.st_ino,
            )
            != expected_identity
        ):
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED")
    except OSError as exc:
        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED") from exc


def _prepare_path_writable_subdirectory(
    root: Path,
    relative: str,
    *,
    label: str,
) -> tuple[int, int]:
    """Portable path-based counterpart used when directory descriptors are unavailable."""

    _validate_stage_child_name(relative, label=label)
    path = root / relative
    try:
        if path.is_symlink():
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID")
        try:
            path.mkdir(mode=0o770)
        except FileExistsError:
            pass
        if path.is_symlink() or not path.is_dir():
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID")
        path.chmod(0o770)
        metadata = path.lstat()
        if not stat.S_ISDIR(metadata.st_mode):
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED")
        return (metadata.st_dev, metadata.st_ino)
    except RehearsalBlocked:
        raise
    except OSError as exc:
        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED") from exc


def _seal_path_writable_subdirectory(
    root: Path,
    relative: str,
    *,
    expected_identity: tuple[int, int],
    label: str,
) -> None:
    """Seal a portable child directory only when its identity still matches."""

    _validate_stage_child_name(relative, label=label)
    path = root / relative
    try:
        if path.is_symlink():
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED")
        metadata = path.lstat()
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or (metadata.st_dev, metadata.st_ino) != expected_identity
        ):
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED")
        path.chmod(0o750)
        sealed = path.lstat()
        if not stat.S_ISDIR(sealed.st_mode) or (sealed.st_dev, sealed.st_ino) != expected_identity:
            raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED")
    except RehearsalBlocked:
        raise
    except OSError as exc:
        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_CHANGED") from exc


def _validate_stage_child_name(relative: str, *, label: str) -> None:
    """Reject path traversal and nested path syntax at the writable stage boundary."""

    if not relative or relative in {".", ".."} or "/" in relative or "\\" in relative:
        raise RehearsalBlocked(label, "S6_ARTIFACT_DIRECTORY_INVALID")


def _candidate_container_gid(runner: CommandRunner, root: Path, image_id: str) -> int:
    """Resolve the exact candidate image's primary group without trusting its tag."""

    result = _invoke(
        runner,
        argv=("docker", "run", "--rm", "--entrypoint", "/usr/bin/id", image_id, "-g"),
        root=root,
        label="docker_gid",
        timeout=60,
    )
    try:
        gid = int(result.stdout.strip())
    except ValueError as exc:
        raise RehearsalBlocked("docker_gid", "S6_CONTAINER_GID_INVALID") from exc
    if gid < 0 or gid > 2_147_483_647:
        raise RehearsalBlocked("docker_gid", "S6_CONTAINER_GID_INVALID")
    return gid


def _candidate_sha(runner: CommandRunner, root: Path) -> str:
    """Freeze the full commit SHA and require a clean tracked/untracked tree."""
    head = _invoke(
        runner, argv=("git", "rev-parse", "HEAD"), root=root, label="git_head", timeout=15
    ).stdout.strip()
    if COMMIT.fullmatch(head) is None:
        raise RehearsalBlocked("candidate", "S6_CANDIDATE_SHA_INVALID")
    status = _invoke(
        runner,
        argv=("git", "status", "--porcelain=v1", "--untracked-files=all"),
        root=root,
        label="git_status",
        timeout=15,
    ).stdout.strip()
    if status:
        raise RehearsalBlocked("candidate", "S6_WORKTREE_DIRTY")
    return head


def _assert_launcher_provenance(root: Path, *, launcher_path: Path | None = None) -> None:
    """Require the CLI launcher to come from the selected checkout."""
    selected = (root / "scripts" / "run_release_rehearsal.py").resolve()
    actual = (launcher_path or Path(__file__)).resolve()
    if actual != selected or not selected.is_file():
        raise RehearsalBlocked("inputs", "S6_LAUNCHER_PROVENANCE_INVALID")


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse a Docker env file without ever exposing its values in failures."""
    try:
        raw = _read_file(path)
        return _parse_env_bytes(raw)
    except UnicodeError as exc:
        raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_INVALID") from exc


def _parse_env_bytes(raw: bytes) -> dict[str, str]:
    """Parse already-captured Docker env bytes without exposing values."""

    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_INVALID") from exc
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if (
            not separator
            or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) is None
            or key in values
            or "\x00" in value
        ):
            raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_INVALID")
        values[key] = value
    return values


def _url_identity(value: str, *, schemes: frozenset[str]) -> tuple[str, str]:
    """Return a URL host and decoded path or a stable, secret-free failure."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_INVALID") from exc
    if (
        parsed.scheme not in schemes
        or host is None
        or port is not None
        and port <= 0
        or parsed.scheme in {"postgres", "postgresql"}
        and bool(parsed.query or parsed.fragment)
    ):
        raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_INVALID")
    return host, unquote(parsed.path.removeprefix("/"))


def _url_port(value: str, *, schemes: frozenset[str]) -> int:
    """Return the explicit/default database port without exposing URL credentials."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_INVALID") from exc
    if parsed.scheme not in schemes or parsed.hostname is None:
        raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_INVALID")
    return 5432 if port is None else port


def _validate_isolated_environment_identity(
    config: RehearsalConfig, isolated_env_raw: bytes | None = None
) -> None:
    """Bind effective database and Redis endpoints before any remote build."""
    values = (
        _parse_env_file(config.isolated_postgres_env_file)
        if isolated_env_raw is None
        else _parse_env_bytes(isolated_env_raw)
    )
    required = {
        "POSTGRES_HOST",
        "POSTGRES_DB",
        "POSTGRES_PORT",
        "DATABASE_URL",
        "MIGRATOR_DATABASE_URL",
        "REDIS_HOST",
        "REDIS_URL",
        "AGOM_RELEASE_REHEARSAL_DATABASE",
    }
    if not required.issubset(values):
        raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_IDENTITY_MISMATCH")
    database_host, database_name = _url_identity(
        values["DATABASE_URL"], schemes=frozenset({"postgres", "postgresql"})
    )
    migrator_host, migrator_name = _url_identity(
        values["MIGRATOR_DATABASE_URL"], schemes=frozenset({"postgres", "postgresql"})
    )
    database_port = _url_port(values["DATABASE_URL"], schemes=frozenset({"postgres", "postgresql"}))
    migrator_port = _url_port(
        values["MIGRATOR_DATABASE_URL"], schemes=frozenset({"postgres", "postgresql"})
    )
    redis_host, _redis_database = _url_identity(
        values["REDIS_URL"], schemes=frozenset({"redis", "rediss"})
    )
    if (
        values["AGOM_RELEASE_REHEARSAL_DATABASE"] != "1"
        or values["POSTGRES_HOST"] != config.isolated_database_host
        or values["POSTGRES_DB"] != config.isolated_database_name
        or database_host != config.isolated_database_host
        or database_name != config.isolated_database_name
        or migrator_host != config.isolated_database_host
        or migrator_name != config.isolated_database_name
        or database_port != migrator_port
        or values["POSTGRES_PORT"] != str(database_port)
        or values["REDIS_HOST"] != config.isolated_redis_host
        or redis_host != config.isolated_redis_host
    ):
        raise RehearsalBlocked("inputs", "S6_ISOLATED_ENV_IDENTITY_MISMATCH")


def _validate_isolated_migrator_environment_identity(
    config: RehearsalConfig,
    isolated_env_raw: bytes,
    migrator_env_raw: bytes,
) -> bytes:
    """Validate the migrator endpoint and return its minimal private stage env."""
    runtime_values = _parse_env_bytes(isolated_env_raw)
    migrator_values = _parse_env_bytes(migrator_env_raw)
    required_runtime = {
        "MIGRATOR_DATABASE_URL",
        "POSTGRES_HOST",
        "POSTGRES_DB",
        "POSTGRES_PORT",
    }
    required_migrator = {
        "DATABASE_URL",
        "POSTGRES_HOST",
        "POSTGRES_DB",
        "POSTGRES_PORT",
        "AGOM_RELEASE_REHEARSAL_DATABASE",
        "SECRET_KEY",
        "AGOMTRADEPRO_ENCRYPTION_KEY",
    }
    if not required_runtime.issubset(runtime_values) or not required_migrator.issubset(
        migrator_values
    ):
        raise RehearsalBlocked("inputs", "S6_ISOLATED_MIGRATOR_ENV_IDENTITY_MISMATCH")
    django_secret_key = migrator_values["SECRET_KEY"].strip()
    encryption_key = migrator_values["AGOMTRADEPRO_ENCRYPTION_KEY"].strip()
    if (
        len(django_secret_key) < 50
        or any(
            marker in django_secret_key.lower() for marker in _INSECURE_DJANGO_SECRET_KEY_PATTERNS
        )
        or not encryption_key
    ):
        raise RehearsalBlocked("inputs", "S6_ISOLATED_MIGRATOR_BOOTSTRAP_SECRET_INVALID")
    runtime_migrator_host, runtime_migrator_name = _url_identity(
        runtime_values["MIGRATOR_DATABASE_URL"], schemes=frozenset({"postgres", "postgresql"})
    )
    stage_database_host, stage_database_name = _url_identity(
        migrator_values["DATABASE_URL"], schemes=frozenset({"postgres", "postgresql"})
    )
    if (
        migrator_values["DATABASE_URL"] != runtime_values["MIGRATOR_DATABASE_URL"]
        or runtime_migrator_host != config.isolated_database_host
        or runtime_migrator_name != config.isolated_database_name
        or stage_database_host != config.isolated_database_host
        or stage_database_name != config.isolated_database_name
        or runtime_values["POSTGRES_HOST"] != config.isolated_database_host
        or runtime_values["POSTGRES_DB"] != config.isolated_database_name
        or runtime_values["POSTGRES_PORT"]
        != str(
            _url_port(
                runtime_values["MIGRATOR_DATABASE_URL"],
                schemes=frozenset({"postgres", "postgresql"}),
            )
        )
        or migrator_values["POSTGRES_HOST"] != config.isolated_database_host
        or migrator_values["POSTGRES_DB"] != config.isolated_database_name
        or migrator_values["POSTGRES_PORT"] != runtime_values["POSTGRES_PORT"]
        or runtime_values.get("AGOM_RELEASE_REHEARSAL_DATABASE") != "1"
        or migrator_values["AGOM_RELEASE_REHEARSAL_DATABASE"] != "1"
    ):
        raise RehearsalBlocked("inputs", "S6_ISOLATED_MIGRATOR_ENV_IDENTITY_MISMATCH")
    sanitized = {
        "DATABASE_URL": runtime_values["MIGRATOR_DATABASE_URL"],
        "POSTGRES_HOST": config.isolated_database_host,
        "POSTGRES_DB": config.isolated_database_name,
        "POSTGRES_PORT": runtime_values["POSTGRES_PORT"],
        "AGOM_RELEASE_REHEARSAL_DATABASE": "1",
        "SECRET_KEY": django_secret_key,
        "AGOMTRADEPRO_ENCRYPTION_KEY": encryption_key,
    }
    return "".join(f"{key}={value}\n" for key, value in sorted(sanitized.items())).encode("utf-8")


def _assert_candidate(runner: CommandRunner, root: Path, expected: str) -> None:
    """Ensure the frozen checkout is unchanged before each evidence stage."""
    if _candidate_sha(runner, root) != expected:
        raise RehearsalBlocked("candidate", "S6_CANDIDATE_CHANGED")


def _validate_inputs(
    config: RehearsalConfig,
) -> RehearsalInputs:
    """Validate dates, budgets, provider IDs and all input file identities."""
    root = config.root.resolve()
    output = config.output_dir.resolve()
    if root == output or root in output.parents:
        raise ValueError("S6_OUTPUT_MUST_BE_OUTSIDE_CHECKOUT")
    try:
        target_date = date.fromisoformat(config.target_trade_date)
    except ValueError as exc:
        raise ValueError("S6_TARGET_DATE_INVALID") from exc
    if (
        target_date.isoformat() != config.target_trade_date
        or SHA.fullmatch(config.universe_sha256) is None
        or REPOSITORY.fullmatch(config.github_repository) is None
        or not config.build_host.strip()
        or not config.build_user.strip()
        or re.fullmatch(r"agom-s6-network-[a-z0-9-]+", config.docker_network) is None
        or re.fullmatch(r"agom_release_rehearsal_[a-z0-9_]+", config.isolated_database_name) is None
        or re.fullmatch(r"agom-s6-postgres-[a-z0-9-]+", config.isolated_database_host) is None
        or re.fullmatch(r"agom-s6-(?:pg|postgres)-[a-z0-9-]+", config.isolated_database_container)
        is None
        or re.fullmatch(r"agom-s6-redis-[a-z0-9-]+", config.isolated_redis_host) is None
        or re.fullmatch(r"agom-s6-redis-[a-z0-9-]+", config.isolated_redis_container) is None
        or config.quote_provider_id <= 0
        or config.valuation_provider_id <= 0
        or config.github_run_id <= 0
        or re.fullmatch(r"[A-Za-z0-9_.@+-]{1,150}", config.financial_scope_owner) is None
        or config.financial_scope_owner_password_fd < 3
        or config.provider_request_limit <= 0
        or config.provider_window_seconds <= 0
        or config.task_deadline_seconds <= 0
        or config.lock_wait_limit_seconds <= 0
        or config.build_timeout_seconds <= 0
        or config.stage_timeout_seconds <= 0
        or config.provider_probe_timeout_seconds <= 0
        or config.max_dispatches <= 0
        or not config.transport_input_paths
        or not 0 < config.max_age_hours <= 168
    ):
        raise ValueError("S6_INPUT_INVALID")
    if not _secret_descriptor_is_anonymous_pipe(config.financial_scope_owner_password_fd):
        raise RehearsalBlocked(
            "financial_scope_authorization",
            "S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_DESCRIPTOR_INVALID",
        )
    resource_suffixes = (
        config.isolated_database_name.removeprefix("agom_release_rehearsal_"),
        config.isolated_database_host.removeprefix("agom-s6-postgres-"),
        config.isolated_database_container.removeprefix("agom-s6-postgres-").removeprefix(
            "agom-s6-pg-"
        ),
        config.isolated_redis_host.removeprefix("agom-s6-redis-"),
        config.isolated_redis_container.removeprefix("agom-s6-redis-"),
        config.docker_network.removeprefix("agom-s6-network-"),
    )
    if len(set(resource_suffixes)) != 1:
        raise RehearsalBlocked("inputs", "S6_ISOLATED_RESOURCE_IDENTITY_MISMATCH")
    for path in (config.password_file, *config.transport_input_paths):
        _read_file(path)
    provider_env_raw = _read_file(config.provider_env_file)
    isolated_env_raw = _read_file(config.isolated_postgres_env_file)
    migrator_env_raw = _read_file(config.isolated_migrator_env_file)
    _validate_isolated_environment_identity(config, isolated_env_raw)
    sanitized_migrator_env_raw = _validate_isolated_migrator_environment_identity(
        config, isolated_env_raw, migrator_env_raw
    )
    provider_raw = _read_file(config.provider_identities_path, 16_384)
    try:
        identities = parse_rehearsal_identities(json.loads(provider_raw))
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("S6_PROVIDER_IDENTITY_INVALID") from exc
    by_role = {item.role: item.provider_id for item in identities}
    if (
        by_role.get("quote") != config.quote_provider_id
        or by_role.get("valuation") != config.valuation_provider_id
    ):
        raise ValueError("S6_PROVIDER_IDENTITY_MISMATCH")
    provider_digest = rehearsal_identities_digest(identities)
    settings_raw = _read_file(config.provider_settings_json, 65_536)
    try:
        settings_payload = _object(json.loads(settings_raw), "S6_PROVIDER_SETTINGS_INVALID")
        if any(key != str(key).strip() for key in settings_payload):
            raise ValueError("S6_PROVIDER_SETTINGS_INVALID")
        settings_canonical_digest = _canonical_provider_settings_digest(settings_payload)
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("S6_PROVIDER_SETTINGS_INVALID") from exc
    unit_raw = _read_file(config.unit_contract_path, 64_000)
    try:
        unit = _object(json.loads(unit_raw), "S6_UNIT_CONTRACT_INVALID")
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("S6_UNIT_CONTRACT_INVALID") from exc
    if (
        unit.get("schema") != "release.provider-unit-contract.v1"
        or unit.get("provider_identities_sha256") != provider_digest
    ):
        raise ValueError("S6_UNIT_CONTRACT_INVALID")
    return RehearsalInputs(
        target_date=target_date,
        provider_identities=identities,
        provider_identities_sha256=provider_digest,
        provider_identities_raw=provider_raw,
        provider_settings_raw=settings_raw,
        provider_settings_raw_file_sha256=hashlib.sha256(settings_raw).hexdigest(),
        provider_settings_canonical_payload_sha256=settings_canonical_digest,
        unit_contract_raw=unit_raw,
        provider_env_raw=provider_env_raw,
        isolated_env_raw=isolated_env_raw,
        migrator_env_raw=sanitized_migrator_env_raw,
    )


def _build_image(
    config: RehearsalConfig,
    runner: CommandRunner,
    run_dir: Path,
    candidate_sha: str,
    checkpoint: _Checkpoint,
) -> tuple[dict[str, object], Path, DockerBuildObservation]:
    """Build once in build-only mode, retain the image tar and inspect the loaded image."""
    try:
        docker_build_policy = load_docker_build_policy(
            config.root / "governance" / "release_rehearsal_policy.json"
        )
    except ValueError as exc:
        raise RehearsalBlocked("build_only", "REHEARSAL_DOCKER_BUILDER_POLICY_INVALID") from exc
    report_dir, image_dir = run_dir / "build-report", run_dir / "images"
    if not checkpoint.done("build_artifacts"):
        checkpoint.prepare("build_artifacts", (report_dir, image_dir), resume=config.resume)
        report_dir.mkdir()
        image_dir.mkdir()
        builder = config.root / "scripts" / "remote_build_deploy_vps.py"
        argv = (
            sys.executable,
            str(builder),
            "--host",
            config.build_host,
            "--user",
            config.build_user,
            "--password-file",
            str(config.password_file.resolve()),
            "--expected-source-commit",
            candidate_sha,
            "--report-dir",
            str(report_dir),
            "--built-image-dir",
            str(image_dir),
            "--timeout",
            str(config.build_timeout_seconds),
            "--skip-deploy-after-build",
            "--download-built-image",
            "--keep-remote-temp",
        )
        _invoke(
            runner,
            argv=argv,
            root=config.root,
            label="build_only",
            timeout=config.build_timeout_seconds,
            artifact_dir=run_dir,
        )
    reports = tuple(report_dir.glob("remote-build-report-*.json"))
    archives = tuple(image_dir.glob(f"{IMAGE_NAME}-*.tar"))
    if len(reports) != 1 or len(archives) != 1:
        raise RehearsalBlocked("build_only", "S6_BUILD_OUTPUT_INVALID")
    try:
        report = _object(json.loads(_read_file(reports[0])), "S6_BUILD_REPORT_INVALID")
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise RehearsalBlocked("build_only", "S6_BUILD_REPORT_INVALID") from exc
    try:
        docker_builder_observation = parse_docker_build_observation(
            report.get("docker_builder"), docker_build_policy
        )
    except ValueError as exc:
        raise RehearsalBlocked("build_only", "REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED") from exc
    tag, image_tag, image_id = (
        report.get("release_tag"),
        report.get("image_tag"),
        report.get("image_id"),
    )
    if (
        report.get("source_commit") != candidate_sha
        or not isinstance(tag, str)
        or TAG.fullmatch(tag) is None
        or image_tag != f"{IMAGE_NAME}:{tag}"
        or not isinstance(image_id, str)
        or IMAGE_ID.fullmatch(image_id) is None
        or archives[0].name != f"{IMAGE_NAME}-{tag}.tar"
    ):
        raise RehearsalBlocked("build_only", "S6_BUILD_IDENTITY_MISMATCH")
    checkpoint.complete("build_artifacts", (report_dir, image_dir))
    loaded = checkpoint.done("build_only")
    if loaded:
        loaded = (
            runner.run(
                Command(
                    ("docker", "image", "inspect", str(image_id), "--format", "{{.Id}}"),
                    config.root,
                    {},
                    30,
                    "docker_image_available",
                )
            ).returncode
            == 0
        )
    if not loaded:
        _invoke(
            runner,
            argv=("docker", "load", "--input", str(archives[0].resolve())),
            root=config.root,
            label="docker_load",
            timeout=config.stage_timeout_seconds,
            artifact_dir=run_dir,
        )
    inspected = _invoke(
        runner,
        argv=("docker", "image", "inspect", str(image_tag), "--format", "{{json .}}"),
        root=config.root,
        label="docker_inspect",
        timeout=60,
        artifact_dir=run_dir,
    )
    try:
        image = _object(json.loads(inspected.stdout), "S6_IMAGE_INSPECT_INVALID")
        image_config = _object(image.get("Config"), "S6_IMAGE_INSPECT_INVALID")
        labels = _object(image_config.get("Labels"), "S6_IMAGE_INSPECT_INVALID")
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise RehearsalBlocked("docker_inspect", "S6_IMAGE_INSPECT_INVALID") from exc
    if (
        image.get("Id") != image_id
        or labels.get("org.opencontainers.image.revision") != candidate_sha
    ):
        raise RehearsalBlocked("docker_inspect", "S6_IMAGE_IDENTITY_MISMATCH")
    return report, archives[0], docker_builder_observation


def _write_identity(
    run_dir: Path,
    build_report: Mapping[str, object],
    candidate_sha: str,
    target_date: date,
    universe_sha: str,
    provider_digest: str,
    identities: tuple[RehearsalProviderIdentity, ...],
    provider_raw: bytes,
    provider_settings_raw_file_sha256: str,
    provider_settings_canonical_payload_sha256: str,
    unit_raw: bytes,
    *,
    reuse: bool = False,
) -> tuple[Identity, Path, Path, Path]:
    """Write read-only identity, release manifest and provider snapshots."""
    image_id = cast(str, build_report["image_id"])
    identity = Identity(
        candidate_sha,
        image_id,
        cast(str, build_report["release_tag"]),
        cast(str, build_report["image_tag"]),
        target_date.isoformat(),
        universe_sha,
        provider_digest,
        provider_settings_raw_file_sha256,
        provider_settings_canonical_payload_sha256,
    )
    input_dir = run_dir / "inputs"
    if reuse:
        return (
            identity,
            input_dir / "candidate-identity.json",
            input_dir / "candidate-release-manifest.json",
            input_dir / "provider-identities.json",
        )
    input_dir.mkdir(exist_ok=True)
    identity_path = input_dir / "candidate-identity.json"
    manifest_path = input_dir / "candidate-release-manifest.json"
    provider_path = input_dir / "provider-identities.json"
    unit_path = input_dir / "provider-unit-contract.json"
    _write_json(
        identity_path,
        {**asdict(identity), "provider_identities": rehearsal_identities_payload(identities)},
        read_only=True,
    )
    _write_json(
        manifest_path,
        {
            "schema": "release.candidate-manifest.v1",
            "version": build_report.get("version"),
            "release_tag": identity.release_tag,
            "candidate_sha": candidate_sha,
            "source_commit": candidate_sha,
            "image_tag": identity.image_tag,
            "image_id": image_id,
            "candidate_image_id": image_id,
            "target_trade_date": identity.target_trade_date,
            "universe_sha256": identity.universe_sha256,
            "provider_identities_sha256": identity.provider_identities_sha256,
            "provider_settings_raw_file_sha256": identity.provider_settings_raw_file_sha256,
            "provider_settings_canonical_payload_sha256": (
                identity.provider_settings_canonical_payload_sha256
            ),
            "build_started_at": build_report.get("build_started_at"),
            "build_finished_at": build_report.get("build_finished_at"),
            "source_mode": build_report.get("source_mode"),
        },
        read_only=True,
    )
    for path, raw in ((provider_path, provider_raw), (unit_path, unit_raw)):
        with path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        path.chmod(0o444)
    if (
        _object(json.loads(unit_raw), "S6_UNIT_CONTRACT_INVALID").get("candidate_sha")
        != candidate_sha
    ):
        raise RehearsalBlocked("identity", "S6_UNIT_CONTRACT_CANDIDATE_MISMATCH")
    return identity, identity_path, manifest_path, provider_path


def _mount(path: Path, target: str, readonly: bool) -> str:
    """Format a Docker bind mount and reject option-injection characters."""
    source = str(path.resolve())
    if any(char in source for char in (",", "\r", "\n")):
        raise RehearsalBlocked("container", "S6_MOUNT_PATH_INVALID")
    return f"{source}:{target}:{'ro' if readonly else 'rw'}"


def _docker_command(
    identity: Identity,
    network: str,
    env_files: Sequence[Path],
    identity_path: Path,
    manifest_path: Path,
    provider_path: Path,
    stage_dir: Path,
    stage: StageSpec,
) -> tuple[str, ...]:
    """Pin a producer container to the measured image ID and shared identity."""
    args: list[str] = [
        "docker",
        "run",
        "--rm",
        "--name",
        f"agom-s6-stage-{uuid4().hex}",
        "--label",
        "agom.s6.run="
        + hashlib.sha256(str(identity_path.parent.parent.resolve()).encode()).hexdigest(),
        "--network",
        network,
    ]
    if stage.stdin_open:
        args.append("-i")
    for env_file in env_files:
        args.extend(("--env-file", str(env_file.resolve())))
    for key, value in stage.environment:
        args.extend(("--env", f"{key}={value}"))
    args.extend(
        (
            "--env",
            f"{RUNTIME_LOG_DIRECTORY_ENV}={READ_ONLY_RUNTIME_LOG_DIRECTORY}",
            "--env",
            f"AGOM_CANDIDATE_IMAGE_ID={identity.candidate_image_id}",
            "--env",
            "AGOM_RELEASE_MANIFEST_PATH=/run/agom/candidate-release-manifest.json",
        )
    )
    mounts = [
        (identity_path, "/run/agom/candidate-identity.json", True),
        (manifest_path, "/run/agom/candidate-release-manifest.json", True),
        (provider_path, "/run/agom/provider-identities.json", True),
        (stage_dir, "/run/agom/stage", False),
        *stage.mounts,
    ]
    for source, target, readonly in mounts:
        args.extend(("--volume", _mount(source, target, readonly)))
    args.extend((identity.candidate_image_id, *stage.argv))
    return tuple(args)


def _report(path: Path, identity: Identity, *, image_bound: bool) -> dict[str, object]:
    """Require success and exact shared scope for a produced report."""
    try:
        value = _object(json.loads(_read_file(path)), "S6_STAGE_REPORT_INVALID")
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise RehearsalBlocked(path.parent.name, "S6_STAGE_REPORT_INVALID") from exc
    provider_digest = value.get("provider_identities_sha256")
    if provider_digest is None and value.get("kind") == "candidate_regression_evidence":
        try:
            ci_identities = parse_rehearsal_identities(value.get("provider_identities"))
            provider_digest = rehearsal_identities_digest(ci_identities)
        except ValueError as exc:
            raise RehearsalBlocked(path.parent.name, "S6_STAGE_IDENTITY_MISMATCH") from exc
    if (
        (
            value.get("outcome") != "success"
            and not (
                value.get("kind") == "financial_scope_capacity"
                and value.get("outcome") == "partial"
                and value.get("evidence_mode") == "isolated_partial_financial_capture"
                and value.get("capabilities") == {"financial_refresh": False}
            )
        )
        or value.get("candidate_sha") != identity.candidate_sha
        or value.get("target_trade_date") != identity.target_trade_date
        or value.get("universe_sha256") != identity.universe_sha256
        or provider_digest != identity.provider_identities_sha256
        or (image_bound and value.get("candidate_image_id") != identity.candidate_image_id)
        or (
            value.get("kind") == "production_policy_parity"
            and (
                value.get("provider_settings_raw_file_sha256")
                != identity.provider_settings_raw_file_sha256
                or value.get("provider_settings_canonical_payload_sha256")
                != identity.provider_settings_canonical_payload_sha256
            )
        )
    ):
        raise RehearsalBlocked(path.parent.name, "S6_STAGE_IDENTITY_MISMATCH")
    return value


def _stage_specs(
    config: RehearsalConfig, identity: Identity, paths: Mapping[str, str | Path]
) -> tuple[StageSpec, ...]:
    """Render fixed producer commands from the frozen candidate configuration."""
    common = ("--candidate-sha", identity.candidate_sha)
    provider = (
        "python",
        "manage.py",
        "rehearse_market_providers",
        *common,
        "--target-trade-date",
        identity.target_trade_date,
        "--quote-provider-id",
        str(config.quote_provider_id),
        "--valuation-provider-id",
        str(config.valuation_provider_id),
        "--provider-identities",
        "/run/agom/provider-identities.json",
        "--sample-size",
        "50",
        "--max-dispatches",
        str(config.max_dispatches),
        "--max-seconds",
        str(config.provider_probe_timeout_seconds),
        "--output",
        "/run/agom/stage/probe.json",
        "--response-evidence-root",
        "/run/agom/stage",
    )
    replay = (
        "python",
        "manage.py",
        "replay_market_provider_responses",
        "--probe",
        "/run/agom/provider-probe/probe.json",
        "--probe-sha256",
        cast(str, paths["probe_sha"]),
        "--unit-contract",
        "/run/agom/unit-contract.json",
        "--unit-contract-sha256",
        cast(str, paths["unit_sha"]),
        *common,
        "--target-trade-date",
        identity.target_trade_date,
        "--output-dir",
        "/run/agom/stage/output",
    )
    capacity = (
        "python",
        "manage.py",
        "rehearse_full_universe_capacity",
        *common,
        "--target-trade-date",
        identity.target_trade_date,
        "--quote-provider-id",
        str(config.quote_provider_id),
        "--valuation-provider-id",
        str(config.valuation_provider_id),
        "--provider-identities",
        "/run/agom/provider-identities.json",
        "--provider-request-limit",
        str(config.provider_request_limit),
        "--provider-window-seconds",
        str(config.provider_window_seconds),
        "--task-deadline-seconds",
        str(config.task_deadline_seconds),
        "--lock-wait-limit-seconds",
        str(config.lock_wait_limit_seconds),
        "--max-dispatches",
        str(config.max_dispatches),
        "--output-dir",
        "/run/agom/stage/output",
    )
    parity = (
        "python",
        "manage.py",
        "rehearse_production_policy_parity",
        *common,
        "--target-trade-date",
        identity.target_trade_date,
        "--universe-sha256",
        identity.universe_sha256,
        "--provider-identities-sha256",
        identity.provider_identities_sha256,
        "--expected-provider-settings-raw-file-sha256",
        identity.provider_settings_raw_file_sha256,
        "--expected-provider-settings-canonical-payload-sha256",
        identity.provider_settings_canonical_payload_sha256,
        "--provider-identities",
        "/run/agom/provider-identities.json",
        "--provider-settings-json",
        "/run/agom/provider-settings.json",
        "--output-dir",
        "/run/agom/stage/output",
    )
    isolated = (
        "python",
        "manage.py",
        "rehearse_isolated_publication_write",
        *common,
        "--target-trade-date",
        identity.target_trade_date,
        "--universe-sha256",
        identity.universe_sha256,
        "--provider-identities-sha256",
        identity.provider_identities_sha256,
        "--expected-database-name",
        config.isolated_database_name,
        "--expected-database-host",
        config.isolated_database_host,
        "--initialize-reviewed-catalog",
        "--output-dir",
        "/run/agom/stage/output",
    )
    financial_slice = (
        "python",
        "manage.py",
        "rehearse_akshare_financial_slice",
        *common,
        "--target-trade-date",
        identity.target_trade_date,
        "--universe-sha256",
        identity.universe_sha256,
        "--provider-identities-sha256",
        identity.provider_identities_sha256,
        "--expected-database-name",
        config.isolated_database_name,
        "--expected-database-host",
        config.isolated_database_host,
        "--expected-redis-host",
        config.isolated_redis_host,
        "--provider-identities",
        "/run/agom/provider-identities.json",
        "--candidate-regression-evidence",
        "/run/agom/ci/candidate-regression-evidence.json",
        "--output-dir",
        "/run/agom/stage/output",
    )
    scope_artifact_root = (
        "agom-s6-financial-scope-"
        + hashlib.sha256(f"{identity.candidate_sha}:financial-scope-capacity".encode()).hexdigest()[
            :32
        ]
    )
    financial_scope_capacity = (
        "python",
        "manage.py",
        "rehearse_financial_scope_discovery",
        *common,
        "--target-trade-date",
        identity.target_trade_date,
        "--release-universe-sha256",
        identity.universe_sha256,
        "--release-universe-capacity-report",
        "/run/agom/release-universe-capacity.json",
        "--provider-identities",
        "/run/agom/provider-identities.json",
        "--provider-identities-sha256",
        identity.provider_identities_sha256,
        "--expected-database-name",
        config.isolated_database_name,
        "--expected-database-host",
        config.isolated_database_host,
        "--artifact-root",
        f"{_FINANCIAL_SCOPE_CONTAINER_OUTPUT_DIR}/{scope_artifact_root}",
        "--output-dir",
        _FINANCIAL_SCOPE_CONTAINER_OUTPUT_DIR,
    )
    return (
        StageSpec(
            "provider_probe",
            "probe.json",
            provider,
            (config.provider_env_file, config.isolated_postgres_env_file),
            retain_responses=True,
        ),
        StageSpec(
            "response_replay",
            "output/real-response-unit-replay.json",
            replay,
            (config.provider_env_file, config.isolated_postgres_env_file),
            mounts=(
                (cast(Path, paths["provider_dir"]), "/run/agom/provider-probe", True),
                (cast(Path, paths["unit_path"]), "/run/agom/unit-contract.json", True),
            ),
        ),
        StageSpec(
            "full_universe_capacity",
            "output/full-universe-capacity.json",
            capacity,
            (config.provider_env_file, config.isolated_postgres_env_file),
        ),
        StageSpec(
            "production_policy_parity",
            "output/production-policy-parity.json",
            parity,
            (config.provider_env_file, config.isolated_postgres_env_file),
            mounts=(
                (
                    cast(Path, paths["provider_settings_path"]),
                    "/run/agom/provider-settings.json",
                    True,
                ),
            ),
        ),
        StageSpec(
            "isolated_postgresql_write",
            "output/isolated-write-rehearsal.json",
            isolated,
            (config.isolated_postgres_env_file,),
        ),
        StageSpec(
            "akshare_financial_slice",
            "output/akshare-financial-slice.json",
            financial_slice,
            (config.provider_env_file, config.isolated_postgres_env_file),
            mounts=((cast(Path, paths["ci_dir"]), "/run/agom/ci", True),),
        ),
        StageSpec(
            "financial_scope_capacity",
            "output/financial-full-scope-capacity.json",
            financial_scope_capacity,
            (config.provider_env_file, config.isolated_postgres_env_file),
            environment=(("TMPDIR", _CONTAINER_TEMP_ROOT),),
        ),
    )


def bundle_tree_digest(bundle_dir: Path) -> str:
    """Hash all relative paths and bytes in a bundle, rejecting symlinks."""
    if bundle_dir.is_symlink() or not bundle_dir.is_dir():
        raise ValueError("S6_BUNDLE_DIRECTORY_INVALID")
    entries: list[dict[str, object]] = []
    for path in sorted(bundle_dir.rglob("*")):
        if path.is_symlink():
            raise ValueError("S6_BUNDLE_SYMLINK_REJECTED")
        if path.is_dir():
            continue
        try:
            raw = read_regular_file(
                bundle_dir,
                path.relative_to(bundle_dir).as_posix(),
                64 * 1024 * 1024,
            )
        except RehearsalFileReadError as exc:
            raise ValueError("S6_BUNDLE_ENTRY_INVALID") from exc
        entries.append(
            {
                "path": path.relative_to(bundle_dir).as_posix(),
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    if not entries:
        raise ValueError("S6_BUNDLE_EMPTY")
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


def _freeze_bundle(bundle_dir: Path) -> None:
    """Make all regular bundle files read-only before validation."""
    for path in bundle_dir.rglob("*"):
        if path.is_symlink():
            raise RehearsalBlocked("bundle_build", "S6_BUNDLE_SYMLINK_REJECTED")
        if path.is_file():
            path.chmod(0o444)


def _status(
    path: Path, outcome: str, completed: Sequence[str], stage: str | None, code: str | None
) -> None:
    """Write safe progress for this run, never command output or credentials."""
    _write = {
        "schema": "release.rehearsal-launch-status.v1",
        "outcome": outcome,
        "completed_stages": list(completed),
        "current_stage": stage,
        "activity_status_path": "activity-status.json",
        "error_code": code,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    atomic_json(path, _write)


def _validate_resume_outcome(config: RehearsalConfig) -> None:
    """Refuse only migration attempts whose commit outcome is unknown."""
    if not config.resume:
        return
    status_path = config.output_dir / "run-status.json"
    status: dict[str, object] = {}
    if status_path.exists():
        try:
            status = _object(json.loads(_read_file(status_path)), "S6_RUN_STATUS_INVALID")
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise RehearsalBlocked("resume", "S6_RUN_STATUS_INVALID") from exc
    checkpoint_path = config.output_dir / "checkpoint.json"
    try:
        if not checkpoint_path.is_file():
            raise FileNotFoundError
        checkpoint_payload = _object(
            json.loads(_read_file(checkpoint_path)), "S6_CHECKPOINT_INVALID"
        )
        stages = _object(checkpoint_payload.get("stages"), "S6_CHECKPOINT_INVALID")
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        code = "S6_CHECKPOINT_MISSING" if not checkpoint_path.exists() else "S6_CHECKPOINT_INVALID"
        raise RehearsalBlocked("resume", code) from exc
    migration_complete = "isolated_database_migrations" in stages
    marker_exists = (config.output_dir / "migration-in-progress.json").exists()
    migration_current = status.get("current_stage") == "isolated_database_migrations"
    if not migration_complete and (marker_exists or migration_current):
        raise RehearsalBlocked("resume", "S6_MIGRATION_STAGE_OUTCOME_UNKNOWN")


def _write_migration_marker(
    path: Path, identity: Identity, database_identity: IsolatedDatabaseIdentity
) -> None:
    """Durably mark a migration attempt before its first possible database write."""
    atomic_json(
        path,
        {
            "schema": "release.s6-migration-in-progress.v1",
            "candidate_sha": identity.candidate_sha,
            "candidate_image_id": identity.candidate_image_id,
            "database_container_id": database_identity.container_id,
            "database_address": database_identity.address,
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    _fsync_directory(path.parent)


def _fsync_directory(path: Path) -> None:
    """Persist directory-entry changes on POSIX before changing migration state."""
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor: int | None = None
    try:
        descriptor = os.open(path, flags)
        os.fsync(descriptor)
    except OSError as exc:
        raise RehearsalBlocked(
            "isolated_database_migrations", "S6_MIGRATION_DIRECTORY_SYNC_FAILED"
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _clear_migration_marker(path: Path) -> None:
    """Remove the unknown-outcome marker after a checkpoint has durable success."""
    if path.exists():
        path.unlink()
        _fsync_directory(path.parent)


def _checkpoint_binding(
    config: RehearsalConfig, candidate: str, inputs: RehearsalInputs
) -> dict[str, object]:
    """Bind all semantic inputs without storing environment secrets in the journal."""
    values: dict[str, object] = {"candidate_sha": candidate}
    for key, value in asdict(config).items():
        if key in {
            "resume",
            "password_file",
            "build_timeout_seconds",
            "financial_scope_owner_password_fd",
        }:
            continue
        if isinstance(value, Path):
            if key in {"root", "output_dir"}:
                values[key] = str(value.resolve())
            elif key == "provider_settings_json":
                values[key] = inputs.provider_settings_raw_file_sha256
            else:
                values[key] = file_digest(value)
        elif key == "transport_input_paths":
            values[key] = [file_digest(Path(path)) for path in value]
        else:
            values[key] = value
    values["provider_settings_canonical_payload_sha256"] = (
        inputs.provider_settings_canonical_payload_sha256
    )
    return values


def _preflight_isolated_container(
    config: RehearsalConfig,
    runner: CommandRunner,
    *,
    label: str,
    container: str,
    host: str,
    invalid_code: str,
    require_address: bool = False,
) -> tuple[str, str | None]:
    """Bind an isolated service host to its running container and network."""
    template = (
        '{"id":{{json .Id}},"name":{{json .Name}},'
        '"running":{{json .State.Running}},'
        '"networks":{{json .NetworkSettings.Networks}}}'
    )
    result = _invoke(
        runner,
        argv=(
            "docker",
            "container",
            "inspect",
            container,
            "--format",
            template,
        ),
        root=config.root,
        label=label,
        timeout=30,
    )
    try:
        payload = _object(json.loads(result.stdout), invalid_code)
        networks = _object(payload.get("networks"), invalid_code)
        network = _object(networks.get(config.docker_network), invalid_code)
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise RehearsalBlocked(
            label,
            invalid_code,
        ) from exc
    container_id = payload.get("id")
    address = network.get("IPAddress")
    network_names: set[str] = set()
    for key in ("Aliases", "DNSNames"):
        values = network.get(key)
        if isinstance(values, list):
            network_names.update(value for value in values if isinstance(value, str))
    if (
        not isinstance(container_id, str)
        or re.fullmatch(r"[0-9a-f]{64}", container_id) is None
        or payload.get("name") != f"/{container}"
        or payload.get("running") is not True
        or host not in network_names
        or (require_address and not isinstance(address, str))
    ):
        raise RehearsalBlocked(
            label,
            invalid_code,
        )
    normalized_address: str | None = None
    if isinstance(address, str):
        try:
            normalized_address = str(ipaddress.ip_address(address))
        except ValueError as exc:
            raise RehearsalBlocked(label, invalid_code) from exc
    return container_id, normalized_address


def _preflight_isolated_database_container(
    config: RehearsalConfig, runner: CommandRunner
) -> IsolatedDatabaseIdentity:
    """Bind the configured isolated database host and exact network IP."""
    container_id, address = _preflight_isolated_container(
        config,
        runner,
        label="preflight_isolated_database_container",
        container=config.isolated_database_container,
        host=config.isolated_database_host,
        invalid_code="S6_ISOLATED_DATABASE_CONTAINER_INVALID",
        require_address=True,
    )
    if address is None:
        raise RehearsalBlocked(
            "preflight_isolated_database_container", "S6_ISOLATED_DATABASE_CONTAINER_INVALID"
        )
    return IsolatedDatabaseIdentity(container_id=container_id, address=address)


def _preflight_environment(config: RehearsalConfig, runner: CommandRunner) -> None:
    """Check the execution daemon and exact network before paying for a remote build."""
    for label, argv in (
        ("preflight_docker", ("docker", "info", "--format", "{{.ID}}")),
        ("preflight_network", ("docker", "network", "inspect", config.docker_network)),
    ):
        _invoke(runner, argv=argv, root=config.root, label=label, timeout=30)
    _preflight_isolated_database_container(config, runner)
    _preflight_isolated_container(
        config,
        runner,
        label="preflight_isolated_redis_container",
        container=config.isolated_redis_container,
        host=config.isolated_redis_host,
        invalid_code="S6_ISOLATED_REDIS_CONTAINER_INVALID",
    )
    run_id = hashlib.sha256(str(config.output_dir.resolve()).encode()).hexdigest()
    containers = _invoke(
        runner,
        argv=("docker", "ps", "--filter", f"label=agom.s6.run={run_id}", "--format", "{{.ID}}"),
        root=config.root,
        label="preflight_containers",
        timeout=30,
    )
    if containers.stdout.strip():
        raise RehearsalBlocked("preflight_containers", "S6_RUN_CONTAINERS_ACTIVE")


def _missing_release_runner_dependencies() -> tuple[str, ...]:
    """Return the secret-free dependency marker when the pinned SSH runtime is absent."""

    if importlib.util.find_spec("paramiko") is None:
        return ("paramiko",)
    try:
        version = importlib.metadata.version("paramiko")
    except importlib.metadata.PackageNotFoundError:
        return ("paramiko",)
    return () if version == REQUIRED_PARAMIKO_VERSION else ("paramiko",)


def _load_github_run_identity(
    repository: str,
    run_id: int,
    token: str,
) -> dict[str, object]:
    """Read one authenticated GitHub Actions run without exposing response details."""

    url = f"https://api.github.com/repos/{repository}/actions/runs/{run_id}"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "AgomTradePro-release-rehearsal-preflight",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read(1_048_577)
    except (OSError, urllib.error.HTTPError, urllib.error.URLError) as exc:
        raise ValueError("REHEARSAL_GITHUB_CREDENTIAL_PREFLIGHT_FAILED") from exc
    if not raw or len(raw) > 1_048_576:
        raise ValueError("REHEARSAL_GITHUB_CREDENTIAL_PREFLIGHT_FAILED")
    try:
        payload: object = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("REHEARSAL_GITHUB_CREDENTIAL_PREFLIGHT_FAILED") from exc
    if not isinstance(payload, dict):
        raise ValueError("REHEARSAL_GITHUB_CREDENTIAL_PREFLIGHT_FAILED")
    return cast(dict[str, object], payload)


def _preflight_github_ci_credentials(
    config: RehearsalConfig,
    candidate_sha: str,
) -> tuple[str, dict[str, object], tuple[StageEnvironmentIssue, ...]]:
    """Verify the exact CI run with the token that will be passed to the collector."""

    token = github_token_from_environment()
    observation: dict[str, object] = {
        "status": "blocked",
        "source": "explicit_environment",
        "repository": config.github_repository,
        "run_id": config.github_run_id,
        "head_sha": candidate_sha,
    }
    if not token:
        code = "REHEARSAL_GITHUB_TOKEN_UNAVAILABLE"
    elif not github_token_format_valid(token):
        code = "REHEARSAL_GITHUB_TOKEN_FORMAT_INVALID"
    else:
        try:
            payload = _load_github_run_identity(
                config.github_repository,
                config.github_run_id,
                token,
            )
        except ValueError:
            code = "REHEARSAL_GITHUB_CREDENTIAL_PREFLIGHT_FAILED"
        else:
            repository = payload.get("repository")
            if (
                payload.get("id") == config.github_run_id
                and payload.get("head_sha") == candidate_sha
                and isinstance(repository, dict)
                and repository.get("full_name") == config.github_repository
            ):
                return token, {**observation, "status": "verified"}, ()
            code = "REHEARSAL_GITHUB_CREDENTIAL_PREFLIGHT_FAILED"
    issue = StageEnvironmentIssue(
        category="identity_and_secrets",
        code=code,
        stages=("github_ci_evidence",),
    )
    return "", observation, (issue,)


def _run_prebuild_stage_environment_preflight(
    config: RehearsalConfig,
    candidate_sha: str,
) -> str:
    """Reject static build/identity assumptions before an expensive remote build."""

    isolated_values = _parse_env_file(config.isolated_postgres_env_file)
    provider_values = _parse_env_file(config.provider_env_file)
    missing = tuple(
        sorted(
            (
                {
                    "POSTGRES_HOST",
                    "POSTGRES_DB",
                    "POSTGRES_PORT",
                    "DATABASE_URL",
                    "MIGRATOR_DATABASE_URL",
                    "REDIS_HOST",
                    "REDIS_URL",
                    "AGOM_RELEASE_REHEARSAL_DATABASE",
                }
                - isolated_values.keys()
            )
            | ({"DJANGO_SETTINGS_MODULE"} - provider_values.keys())
        )
    )
    missing_runtime_dependencies = _missing_release_runner_dependencies()
    try:
        docker_build_policy = load_docker_build_policy(
            config.root / "governance" / "release_rehearsal_policy.json"
        )
    except ValueError:
        docker_build_policy = None
    files = (
        config.root,
        config.output_dir,
        config.password_file,
        config.provider_env_file,
        config.isolated_postgres_env_file,
        config.provider_identities_path,
        config.provider_settings_json,
        config.unit_contract_path,
        *config.transport_input_paths,
    )
    github_token, github_observation, github_issues = _preflight_github_ci_credentials(
        config,
        candidate_sha,
    )
    report = evaluate_stage_environment(
        StageEnvironmentInputs(
            stages=("build_only", "docker_identity"),
            filesystem_paths=files,
            text_transport_paths=(
                config.provider_env_file,
                config.isolated_postgres_env_file,
                config.provider_identities_path,
                config.provider_settings_json,
                config.unit_contract_path,
                *config.transport_input_paths,
            ),
            missing_identity_keys=missing,
            free_disk_bytes=shutil.disk_usage(config.output_dir).free,
            available_memory_bytes=_available_memory_bytes(),
            observed_at=datetime.now(UTC),
            build_timeout_seconds=config.build_timeout_seconds,
            stage_timeout_seconds=config.stage_timeout_seconds,
            provider_timeout_seconds=config.provider_probe_timeout_seconds,
            task_deadline_seconds=config.task_deadline_seconds,
            lock_wait_limit_seconds=config.lock_wait_limit_seconds,
            missing_runtime_dependencies=missing_runtime_dependencies,
            stage_identity_issues=github_issues,
            minimum_free_disk_bytes=MINIMUM_PREBUILD_FREE_DISK_BYTES,
            docker_build_policy=docker_build_policy,
        )
    )
    observations = report.get("observations")
    if isinstance(observations, dict):
        observations["github_ci_credentials"] = github_observation
    preflight_dir = config.output_dir / "stage-environment-preflight"
    preflight_dir.mkdir(exist_ok=True)
    atomic_json(preflight_dir / "prebuild-stage-environment-preflight.json", report)
    if report.get("outcome") != "pass":
        issues = report.get("issues")
        if isinstance(issues, list) and any(
            isinstance(issue, dict)
            and issue.get("code") == "REHEARSAL_DOCKER_BUILDER_POLICY_INVALID"
            for issue in issues
        ):
            raise RehearsalBlocked(
                "stage_environment_preflight", "REHEARSAL_DOCKER_BUILDER_POLICY_INVALID"
            )
        raise RehearsalBlocked(
            "stage_environment_preflight", "REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"
        )
    return github_token


def _available_memory_bytes() -> int:
    """Read Linux available memory without adding a mutable runtime dependency."""

    path = Path("/proc/meminfo")
    if not path.is_file():
        return MINIMUM_AVAILABLE_MEMORY_BYTES if os.name != "posix" else 0
    try:
        for line in path.read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                fields = line.split()
                return int(fields[1]) * 1024 if len(fields) == 3 and fields[2] == "kB" else 0
    except (OSError, UnicodeError, ValueError):
        return 0
    return 0


def _dynamic_stage_environment_issues(
    config: RehearsalConfig,
    runner: CommandRunner,
    identity: Identity,
    identity_path: Path,
    manifest_path: Path,
    provider_path: Path,
    run_dir: Path,
) -> tuple[StageEnvironmentIssue, ...]:
    """Run the candidate's read-only production-composition probes and parse safe issues."""

    preflight_dir = run_dir / "stage-environment-preflight"
    preflight_dir.mkdir(exist_ok=True)
    settings_path = run_dir / "inputs" / "provider-settings.json"
    spec = StageSpec(
        "stage_environment_preflight",
        "",
        (
            "python",
            "manage.py",
            "preflight_s6_stage_environment",
            "--provider-settings-json",
            "/run/agom/provider-settings.json",
            "--provider-identities",
            "/run/agom/provider-identities.json",
            "--output",
            "/run/agom/stage/dynamic-stage-environment-preflight.json",
        ),
        (config.provider_env_file, config.isolated_postgres_env_file),
        mounts=((settings_path, "/run/agom/provider-settings.json", True),),
    )
    argv = _docker_command(
        identity,
        config.docker_network,
        spec.env_files,
        identity_path,
        manifest_path,
        provider_path,
        preflight_dir,
        spec,
    )
    try:
        _invoke_container_stage(
            runner,
            argv=argv,
            root=config.root,
            label=spec.name,
            timeout=min(config.stage_timeout_seconds, 180),
            env={},
            artifact_dir=preflight_dir,
            container_gid=_candidate_container_gid(
                runner, config.root, identity.candidate_image_id
            ),
        )
    except RehearsalBlocked:
        return (
            StageEnvironmentIssue(
                "external_state",
                "REHEARSAL_STAGE_DYNAMIC_PREFLIGHT_UNAVAILABLE",
                STAGES,
            ),
        )
    try:
        report_path = preflight_dir / "dynamic-stage-environment-preflight.json"
        payload = _object(
            json.loads(_read_file(report_path, 1_048_576)),
            "S6_STAGE_PREFLIGHT_REPORT_INVALID",
        )
        return tuple(parse_dynamic_issues(payload))
    except (UnicodeError, json.JSONDecodeError, ValueError):
        return (
            StageEnvironmentIssue(
                "external_state",
                "REHEARSAL_STAGE_DYNAMIC_PREFLIGHT_REPORT_INVALID",
                STAGES,
            ),
        )


def _run_stage_environment_preflight(
    config: RehearsalConfig,
    runner: CommandRunner,
    identity: Identity,
    identity_path: Path,
    manifest_path: Path,
    provider_path: Path,
    run_dir: Path,
    docker_builder_observation: DockerBuildObservation,
) -> None:
    """Aggregate every known environment gap before any candidate evidence stage."""

    isolated_values = _parse_env_file(config.isolated_postgres_env_file)
    provider_values = _parse_env_file(config.provider_env_file)
    required_isolated = {
        "POSTGRES_HOST",
        "POSTGRES_DB",
        "DATABASE_URL",
        "MIGRATOR_DATABASE_URL",
        "REDIS_HOST",
        "REDIS_URL",
        "AGOM_RELEASE_REHEARSAL_DATABASE",
    }
    migrator_values = _parse_env_file(config.isolated_migrator_env_file)
    required_migrator = {
        "DATABASE_URL",
        "POSTGRES_HOST",
        "POSTGRES_DB",
        "POSTGRES_PORT",
        "AGOM_RELEASE_REHEARSAL_DATABASE",
        "SECRET_KEY",
        "AGOMTRADEPRO_ENCRYPTION_KEY",
    }
    required_provider = {"DJANGO_SETTINGS_MODULE"}
    missing = tuple(
        sorted(
            (required_isolated - isolated_values.keys())
            | (required_migrator - migrator_values.keys())
            | (migrator_values.keys() - required_migrator)
            | (required_provider - provider_values.keys())
        )
    )
    missing_runtime_dependencies = _missing_release_runner_dependencies()
    frozen_settings = run_dir / "inputs" / "provider-settings.json"
    frozen_unit = run_dir / "inputs" / "provider-unit-contract.json"
    files = (
        config.root,
        run_dir,
        config.password_file,
        config.provider_env_file,
        config.isolated_postgres_env_file,
        config.isolated_migrator_env_file,
        provider_path,
        frozen_settings,
        frozen_unit,
        *config.transport_input_paths,
    )
    text_files = (
        config.provider_env_file,
        config.isolated_postgres_env_file,
        config.isolated_migrator_env_file,
        provider_path,
        frozen_settings,
        frozen_unit,
        *config.transport_input_paths,
    )
    started_at = datetime.now(UTC)
    dynamic_issues = _dynamic_stage_environment_issues(
        config, runner, identity, identity_path, manifest_path, provider_path, run_dir
    )
    report = evaluate_stage_environment(
        StageEnvironmentInputs(
            stages=STAGES,
            filesystem_paths=files,
            text_transport_paths=text_files,
            missing_identity_keys=missing,
            free_disk_bytes=shutil.disk_usage(run_dir).free,
            available_memory_bytes=_available_memory_bytes(),
            observed_at=datetime.now(UTC),
            build_timeout_seconds=config.build_timeout_seconds,
            stage_timeout_seconds=config.stage_timeout_seconds,
            provider_timeout_seconds=config.provider_probe_timeout_seconds,
            task_deadline_seconds=config.task_deadline_seconds,
            lock_wait_limit_seconds=config.lock_wait_limit_seconds,
            missing_runtime_dependencies=missing_runtime_dependencies,
            dynamic_issues=dynamic_issues,
        )
    )
    report_path = run_dir / "stage-environment-preflight" / "stage-environment-preflight.json"
    if report.get("outcome") == "pass":
        prebuild_path = report_path.parent / "prebuild-stage-environment-preflight.json"
        evidence = {
            **report,
            "kind": "stage_environment_preflight",
            "outcome": "success",
            "candidate_sha": identity.candidate_sha,
            "candidate_image_id": identity.candidate_image_id,
            "candidate_source_attestation": "image_release_manifest",
            "target_trade_date": identity.target_trade_date,
            "universe_sha256": identity.universe_sha256,
            "provider_identities_sha256": identity.provider_identities_sha256,
            "github_repository": config.github_repository,
            "github_run_id": config.github_run_id,
            "evidence_mode": "read_only_environment_contract",
            "docker_builder": docker_builder_observation.to_dict(),
            "started_at": started_at.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
            "prebuild_report": {
                "path": prebuild_path.name,
                "sha256": hashlib.sha256(_read_file(prebuild_path)).hexdigest(),
            },
        }
        atomic_json(report_path, evidence)
    else:
        atomic_json(report_path, report)
    if report.get("outcome") != "pass":
        raise RehearsalBlocked(
            "stage_environment_preflight", "REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"
        )


def _preflight_database(
    config: RehearsalConfig,
    runner: CommandRunner,
    identity: Identity,
    identity_path: Path,
    manifest_path: Path,
    provider_path: Path,
    run_dir: Path,
) -> None:
    """Check exact disposable DB identity and migrations before any provider dispatch."""
    code = (
        "from pathlib import Path\n"
        "from django.conf import settings\n"
        "from django.core.management.base import CommandError\n"
        "from core.exceptions import AgomTradeProException\n"
        "from apps.data_center.infrastructure.isolated_write_rehearsal_runner import preflight_isolated_write_rehearsal\n"
        "try:\n"
        " preflight_isolated_write_rehearsal("
        f"candidate_sha={identity.candidate_sha!r}, source_root=Path(settings.BASE_DIR), "
        f"expected_database_name={config.isolated_database_name!r}, "
        f"expected_database_host={config.isolated_database_host!r}, require_ephemeral_host=True)\n"
        "except AgomTradeProException as exc:\n"
        " raise CommandError(exc.code) from None\n"
    )
    preflight_dir = run_dir / "preflight"
    preflight_dir.mkdir(exist_ok=True)
    spec = StageSpec(
        "preflight_database",
        "",
        ("python", "manage.py", "shell", "-c", code),
        (config.provider_env_file, config.isolated_postgres_env_file),
    )
    _invoke(
        runner,
        argv=_docker_command(
            identity,
            config.docker_network,
            spec.env_files,
            identity_path,
            manifest_path,
            provider_path,
            preflight_dir,
            spec,
        ),
        root=config.root,
        label=spec.name,
        timeout=min(config.stage_timeout_seconds, 120),
    )


def _assert_candidate_image_identity(
    runner: CommandRunner, config: RehearsalConfig, identity: Identity
) -> None:
    """Recheck the exact candidate image digest and source label before migration."""
    result = _invoke(
        runner,
        argv=(
            "docker",
            "image",
            "inspect",
            identity.candidate_image_id,
            "--format",
            "{{json .}}",
        ),
        root=config.root,
        label="isolated_migration_image_identity",
        timeout=30,
    )
    try:
        image = _object(json.loads(result.stdout), "S6_IMAGE_INSPECT_INVALID")
        image_config = _object(image.get("Config"), "S6_IMAGE_INSPECT_INVALID")
        labels = _object(image_config.get("Labels"), "S6_IMAGE_INSPECT_INVALID")
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise RehearsalBlocked("isolated_database_migrations", "S6_IMAGE_INSPECT_INVALID") from exc
    if (
        image.get("Id") != identity.candidate_image_id
        or labels.get("org.opencontainers.image.revision") != identity.candidate_sha
    ):
        raise RehearsalBlocked("isolated_database_migrations", "S6_IMAGE_IDENTITY_MISMATCH")


def _migration_name_list(value: object) -> tuple[str, ...]:
    """Narrow a migration name list and require deterministic unique ordering."""
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("S6_MIGRATION_RESULT_INVALID")
    names = tuple(cast(list[str], value))
    if names != tuple(sorted(set(names))) or any(not item for item in names):
        raise ValueError("S6_MIGRATION_RESULT_INVALID")
    return names


def _validate_isolated_database_migration_report(
    report: Mapping[str, object],
    *,
    identity: Identity,
    config: RehearsalConfig,
    database_identity: IsolatedDatabaseIdentity,
) -> None:
    """Verify the runner-owned, secret-free schema-migration evidence."""
    try:
        started_at = datetime.fromisoformat(cast(str, report["started_at"]))
        finished_at = datetime.fromisoformat(cast(str, report["finished_at"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise RehearsalBlocked(
            "isolated_database_migrations", "S6_MIGRATION_REPORT_INVALID"
        ) from exc
    pending_before = report.get("pending_before")
    pending_after = report.get("pending_after")
    applied_migrations = report.get("applied_migrations")
    database_port = report.get("database_port")
    runtime_values = _parse_env_file(config.isolated_postgres_env_file)
    expected_database_port = _url_port(
        runtime_values["MIGRATOR_DATABASE_URL"],
        schemes=frozenset({"postgres", "postgresql"}),
    )
    if (
        report.get("schema") != MIGRATION_REPORT_SCHEMA
        or report.get("kind") != "isolated_database_migrations"
        or report.get("outcome") != "success"
        or report.get("evidence_mode") != "isolated_postgresql_migrations"
        or report.get("candidate_sha") != identity.candidate_sha
        or report.get("candidate_image_id") != identity.candidate_image_id
        or report.get("candidate_source_attestation") != "image_release_manifest"
        or report.get("target_trade_date") != identity.target_trade_date
        or report.get("universe_sha256") != identity.universe_sha256
        or report.get("provider_identities_sha256") != identity.provider_identities_sha256
        or report.get("database_name") != config.isolated_database_name
        or report.get("database_host") != config.isolated_database_host
        or type(database_port) is not int
        or database_port != expected_database_port
        or report.get("database_container_id") != database_identity.container_id
        or report.get("database_address") != database_identity.address
        or report.get("migration_command")
        != "python -m scripts.manage_vps_migrations migrate --noinput"
        or report.get("migrator_database_role") != "agomtradepro_migrator"
        or started_at.utcoffset() is None
        or finished_at.utcoffset() is None
        or finished_at < started_at
        or pending_after != []
        or not isinstance(pending_before, list)
        or not isinstance(applied_migrations, list)
    ):
        raise RehearsalBlocked(
            "isolated_database_migrations", "S6_MIGRATION_REPORT_IDENTITY_MISMATCH"
        )
    try:
        validated_pending_before = _migration_name_list(pending_before)
        _migration_name_list(pending_after)
        validated_applied = _migration_name_list(applied_migrations)
    except ValueError as exc:
        raise RehearsalBlocked(
            "isolated_database_migrations", "S6_MIGRATION_REPORT_INVALID"
        ) from exc
    if validated_applied != validated_pending_before:
        raise RehearsalBlocked(
            "isolated_database_migrations", "S6_MIGRATION_REPORT_IDENTITY_MISMATCH"
        )


def _run_isolated_database_migrations(
    config: RehearsalConfig,
    runner: CommandRunner,
    identity: Identity,
    identity_path: Path,
    manifest_path: Path,
    provider_path: Path,
    run_dir: Path,
    database_identity: IsolatedDatabaseIdentity,
    container_gid: int,
    checkpoint: _Checkpoint,
) -> IsolatedDatabaseMigrationObservation | None:
    """Apply candidate migrations only to the exact isolated database."""
    stage = "isolated_database_migrations"
    stage_dir = run_dir / stage
    report_path = stage_dir / "isolated-database-migrations.json"
    if checkpoint.done(stage):
        try:
            report = _object(json.loads(_read_file(report_path)), "S6_MIGRATION_REPORT_INVALID")
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise RehearsalBlocked(stage, "S6_MIGRATION_REPORT_INVALID") from exc
        _validate_isolated_database_migration_report(
            report,
            identity=identity,
            config=config,
            database_identity=database_identity,
        )
        _clear_migration_marker(run_dir / "migration-in-progress.json")
        return None

    checkpoint.prepare(stage, (stage_dir,), resume=config.resume)
    stage_dir.mkdir(exist_ok=True)
    _assert_candidate(runner, config.root, identity.candidate_sha)
    _assert_candidate_image_identity(runner, config, identity)
    if _preflight_isolated_database_container(config, runner) != database_identity:
        raise RehearsalBlocked(stage, "S6_ISOLATED_DATABASE_CONTAINER_CHANGED")

    migration_result_path = stage_dir / "migration-command-result.json"
    marker_path = run_dir / "migration-in-progress.json"
    _write_migration_marker(marker_path, identity, database_identity)
    migration_spec = StageSpec(
        stage,
        migration_result_path.name,
        ("python", "-m", "scripts.manage_vps_migrations", "migrate", "--noinput"),
        (config.isolated_migrator_env_file,),
        environment=(
            ("DJANGO_SETTINGS_MODULE", "core.settings.production"),
            ("REDIS_HOST", config.isolated_redis_host),
            ("REDIS_PORT", "6379"),
            ("AGOM_S6_ISOLATED_DATABASE_MIGRATION", "1"),
            ("AGOM_S6_EXPECTED_DATABASE_NAME", config.isolated_database_name),
            ("AGOM_S6_EXPECTED_DATABASE_HOST", config.isolated_database_host),
            ("AGOM_S6_EXPECTED_DATABASE_CONTAINER_ID", database_identity.container_id),
            ("AGOM_S6_EXPECTED_DATABASE_ADDRESS", database_identity.address),
            ("AGOM_S6_MIGRATION_RESULT_PATH", "/run/agom/stage/migration-command-result.json"),
        ),
    )
    started_at = datetime.now(UTC)
    _invoke_container_stage(
        runner,
        argv=_docker_command(
            identity,
            config.docker_network,
            migration_spec.env_files,
            identity_path,
            manifest_path,
            provider_path,
            stage_dir,
            migration_spec,
        ),
        root=config.root,
        label=stage,
        timeout=config.stage_timeout_seconds,
        env={
            "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
            "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
        },
        artifact_dir=stage_dir,
        container_gid=container_gid,
    )
    if _preflight_isolated_database_container(config, runner) != database_identity:
        raise RehearsalBlocked(stage, "S6_ISOLATED_DATABASE_CONTAINER_CHANGED")
    try:
        command_result = _object(
            json.loads(_read_file(migration_result_path, 4_194_304)),
            "S6_MIGRATION_RESULT_INVALID",
        )
        if (
            set(command_result)
            != {
                "schema",
                "pending_before",
                "pending_after",
                "applied_migrations",
                "database_port",
                "database_address",
            }
            or command_result.get("schema") != MIGRATION_COMMAND_RESULT_SCHEMA
        ):
            raise ValueError("S6_MIGRATION_RESULT_INVALID")
        pending_before = _migration_name_list(command_result.get("pending_before"))
        pending_after = _migration_name_list(command_result.get("pending_after"))
        applied_migrations = _migration_name_list(command_result.get("applied_migrations"))
        database_port = command_result.get("database_port")
        database_address = command_result.get("database_address")
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise RehearsalBlocked(stage, "S6_MIGRATION_RESULT_INVALID") from exc
    runtime_values = _parse_env_file(config.isolated_postgres_env_file)
    expected_database_port = _url_port(
        runtime_values["MIGRATOR_DATABASE_URL"],
        schemes=frozenset({"postgres", "postgresql"}),
    )
    if (
        pending_after
        or applied_migrations != pending_before
        or type(database_port) is not int
        or database_port != expected_database_port
        or database_address != database_identity.address
    ):
        raise RehearsalBlocked(stage, "S6_MIGRATIONS_REMAIN_PENDING")
    return IsolatedDatabaseMigrationObservation(
        started_at=started_at,
        finished_at=datetime.now(UTC),
        pending_before=pending_before,
        pending_after=pending_after,
        applied_migrations=applied_migrations,
        database_port=database_port,
        database_address=database_identity.address,
    )


def _write_isolated_database_migration_report(
    config: RehearsalConfig,
    identity: Identity,
    run_dir: Path,
    database_identity: IsolatedDatabaseIdentity,
    observation: IsolatedDatabaseMigrationObservation,
    checkpoint: _Checkpoint,
) -> None:
    """Record migration evidence only after the runtime-role read-only preflight passes."""
    report: dict[str, object] = {
        "schema": MIGRATION_REPORT_SCHEMA,
        "kind": "isolated_database_migrations",
        "outcome": "success",
        "candidate_sha": identity.candidate_sha,
        "candidate_image_id": identity.candidate_image_id,
        "candidate_source_attestation": "image_release_manifest",
        "target_trade_date": identity.target_trade_date,
        "universe_sha256": identity.universe_sha256,
        "provider_identities_sha256": identity.provider_identities_sha256,
        "database_name": config.isolated_database_name,
        "database_host": config.isolated_database_host,
        "database_port": observation.database_port,
        "database_container_id": database_identity.container_id,
        "database_address": observation.database_address,
        "migration_command": "python -m scripts.manage_vps_migrations migrate --noinput",
        "migrator_database_role": "agomtradepro_migrator",
        "pending_before": list(observation.pending_before),
        "pending_after": list(observation.pending_after),
        "applied_migrations": list(observation.applied_migrations),
        "evidence_mode": "isolated_postgresql_migrations",
        "started_at": observation.started_at.isoformat(),
        "finished_at": observation.finished_at.isoformat(),
    }
    _validate_isolated_database_migration_report(
        report,
        identity=identity,
        config=config,
        database_identity=database_identity,
    )
    stage_dir = run_dir / "isolated_database_migrations"
    _write_json(stage_dir / "isolated-database-migrations.json", report, read_only=True)
    _fsync_directory(stage_dir)
    checkpoint.complete("isolated_database_migrations", (stage_dir,))
    _fsync_directory(run_dir)
    _clear_migration_marker(run_dir / "migration-in-progress.json")


def _validate_financial_scope_authorization_report(
    report: Mapping[str, object],
    *,
    identity: Identity,
    config: RehearsalConfig,
) -> None:
    """Require an exact disposable owner event without treating it as manifest review."""

    database = report.get("database")
    authorization = report.get("authorization")
    universe = report.get("universe")
    budget = report.get("budget")
    binding = report.get("binding")
    universe_count = universe.get("asset_count") if isinstance(universe, Mapping) else None
    if (
        report.get("schema") != "release.financial-scope-authorization.v1"
        or report.get("kind") != "financial_scope_authorization"
        or report.get("outcome") != "success"
        or report.get("evidence_mode") != "isolated_personal_system_owner_authorization"
        or report.get("candidate_sha") != identity.candidate_sha
        or report.get("candidate_image_id") != identity.candidate_image_id
        or report.get("target_trade_date") != identity.target_trade_date
        or report.get("universe_sha256") != identity.universe_sha256
        or report.get("provider_identities_sha256") != identity.provider_identities_sha256
        or not isinstance(database, Mapping)
        or database.get("vendor") != "postgresql"
        or database.get("scope") != "disposable"
        or database.get("release_rehearsal_guard") is not True
        or database.get("name") != config.isolated_database_name
        or database.get("host") != config.isolated_database_host
        or SHA.fullmatch(str(database.get("isolation_attestation_sha256") or "")) is None
        or not isinstance(authorization, Mapping)
        or authorization.get("mode") != "personal_system_owner"
        or authorization.get("approved_by") != config.financial_scope_owner
        or authorization.get("recorded_by") != "s6.personal-system-operator"
        or SHA.fullmatch(str(authorization.get("approval_receipt_sha256") or "")) is None
        or SHA.fullmatch(str(authorization.get("record_sha256") or "")) is None
        or not isinstance(universe, Mapping)
        or universe.get("sha256") != identity.universe_sha256
        or type(universe_count) is not int
        or universe_count <= 0
        or not isinstance(budget, Mapping)
        or budget.get("maximum_logical_requests") != universe_count * 2
        or budget.get("maximum_physical_attempts") != universe_count * 4
        or budget.get("maximum_rows_per_asset") != 200
        or not isinstance(binding, Mapping)
        or SHA.fullmatch(str(binding.get("provider_identity_sha256") or "")) is None
        or report.get("provider_request_count") != 0
        or report.get("fact_writes") != 0
        or report.get("publication_writes") != 0
        or report.get("production_writes") != 0
        or report.get("production_manifest_review_satisfied") is not False
    ):
        raise RehearsalBlocked(
            "financial_scope_authorization",
            "S6_FINANCIAL_SCOPE_AUTHORIZATION_REPORT_INVALID",
        )


def _financial_scope_authorization_spec(
    config: RehearsalConfig,
    identity: Identity,
    *,
    report_name: str,
    verify_existing: bool,
) -> StageSpec:
    """Render the shared create-or-revalidate authorization command contract."""

    mode = ("--verify-existing",) if verify_existing else ("--password-stdin",)
    return StageSpec(
        name="financial_scope_authorization",
        report_name=report_name,
        argv=(
            "python",
            "manage.py",
            "authorize_s6_financial_scope_discovery",
            "--candidate-sha",
            identity.candidate_sha,
            "--target-trade-date",
            identity.target_trade_date,
            "--release-universe-sha256",
            identity.universe_sha256,
            "--provider-identities",
            "/run/agom/provider-identities.json",
            "--provider-identities-sha256",
            identity.provider_identities_sha256,
            "--expected-database-name",
            config.isolated_database_name,
            "--expected-database-host",
            config.isolated_database_host,
            "--owner",
            config.financial_scope_owner,
            *mode,
            "--output",
            f"/run/agom/stage/{report_name}",
        ),
        env_files=(config.isolated_postgres_env_file,),
        environment=(("DJANGO_SETTINGS_MODULE", "core.settings.production"),),
        stdin_open=not verify_existing,
    )


def _authorization_reports_match(
    recorded: Mapping[str, object],
    observed: Mapping[str, object],
) -> bool:
    """Compare immutable authorization facts while allowing observation timestamps to change."""

    excluded = {"started_at", "finished_at"}
    return {key: value for key, value in recorded.items() if key not in excluded} == {
        key: value for key, value in observed.items() if key not in excluded
    }


def _run_financial_scope_authorization(
    config: RehearsalConfig,
    runner: CommandRunner,
    identity: Identity,
    identity_path: Path,
    manifest_path: Path,
    provider_path: Path,
    run_dir: Path,
    container_gid: int,
    checkpoint: _Checkpoint,
) -> Path:
    """Import and re-read the owner event before the first provider stage."""

    stage = "financial_scope_authorization"
    stage_dir = run_dir / stage
    report_path = stage_dir / "financial-scope-authorization.json"
    if checkpoint.done(stage):
        try:
            report = _object(
                json.loads(_read_file(report_path)),
                "S6_FINANCIAL_SCOPE_AUTHORIZATION_REPORT_INVALID",
            )
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise RehearsalBlocked(
                stage, "S6_FINANCIAL_SCOPE_AUTHORIZATION_REPORT_INVALID"
            ) from exc
        _validate_financial_scope_authorization_report(report, identity=identity, config=config)
        revalidation_dir = run_dir.parent / f".s6-authorization-revalidation-{uuid4().hex}"
        revalidation_dir.mkdir(mode=0o750)
        revalidation_path = revalidation_dir / "financial-scope-authorization.json"
        spec = _financial_scope_authorization_spec(
            config,
            identity,
            report_name=revalidation_path.name,
            verify_existing=True,
        )
        try:
            _invoke_container_stage(
                runner,
                argv=_docker_command(
                    identity,
                    config.docker_network,
                    spec.env_files,
                    identity_path,
                    manifest_path,
                    provider_path,
                    revalidation_dir,
                    spec,
                ),
                root=config.root,
                label=stage,
                timeout=config.stage_timeout_seconds,
                env={
                    "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                    "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
                },
                artifact_dir=revalidation_dir,
                container_gid=container_gid,
            )
            observed = _report(revalidation_path, identity, image_bound=True)
            _validate_financial_scope_authorization_report(
                observed,
                identity=identity,
                config=config,
            )
            if not _authorization_reports_match(report, observed):
                raise RehearsalBlocked(
                    stage,
                    "S6_FINANCIAL_SCOPE_AUTHORIZATION_REVALIDATION_MISMATCH",
                )
            if set(revalidation_dir.iterdir()) != {revalidation_path}:
                raise RehearsalBlocked(
                    stage,
                    "S6_FINANCIAL_SCOPE_AUTHORIZATION_REVALIDATION_MISMATCH",
                )
        finally:
            if revalidation_path.is_file() and not revalidation_path.is_symlink():
                revalidation_path.unlink()
            try:
                revalidation_dir.rmdir()
            except OSError:
                pass
        return report_path

    checkpoint.prepare(stage, (stage_dir,), resume=config.resume)
    stage_dir.mkdir(exist_ok=True)
    _assert_candidate(runner, config.root, identity.candidate_sha)
    secret = _read_secret_fd(config.financial_scope_owner_password_fd)
    spec = _financial_scope_authorization_spec(
        config,
        identity,
        report_name=report_path.name,
        verify_existing=False,
    )
    try:
        _invoke_container_stage(
            runner,
            argv=_docker_command(
                identity,
                config.docker_network,
                spec.env_files,
                identity_path,
                manifest_path,
                provider_path,
                stage_dir,
                spec,
            ),
            root=config.root,
            label=stage,
            timeout=config.stage_timeout_seconds,
            env={
                "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
            },
            artifact_dir=stage_dir,
            container_gid=container_gid,
            stdin_text=secret + "\n",
        )
    finally:
        secret = ""
    report = _report(report_path, identity, image_bound=True)
    _validate_financial_scope_authorization_report(report, identity=identity, config=config)
    checkpoint.complete(stage, (stage_dir,))
    return report_path


def _run_parallel_stage_member(
    runner: CommandRunner,
    *,
    config: RehearsalConfig,
    identity: Identity,
    spec: StageSpec,
    folder: Path,
    identity_path: Path,
    manifest_path: Path,
    provider_path: Path,
    container_gid: int,
    checkpoint: _Checkpoint,
) -> None:
    """Execute one independent container stage and validate its report.

    Checkpoint completion is deferred to the caller so journal records always
    remain an ordered prefix of the fixed stage order.
    """
    if not checkpoint.done(spec.name):
        checkpoint.prepare(spec.name, (folder,), resume=config.resume)
        folder.mkdir(exist_ok=True)
        argv = _docker_command(
            identity,
            config.docker_network,
            spec.env_files,
            identity_path,
            manifest_path,
            provider_path,
            folder,
            spec,
        )
        _invoke_container_stage(
            runner,
            argv=argv,
            root=config.root,
            label=spec.name,
            timeout=config.stage_timeout_seconds,
            env={
                "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
            },
            artifact_dir=folder,
            container_gid=container_gid,
        )
    _report(folder / spec.report_name, identity, image_bound=True)


def _run_parallel_container_group(
    runner: CommandRunner,
    *,
    config: RehearsalConfig,
    identity: Identity,
    specs: Sequence[StageSpec],
    folders: Sequence[Path],
    identity_path: Path,
    manifest_path: Path,
    provider_path: Path,
    container_gid: int,
    checkpoint: _Checkpoint,
) -> dict[str, Exception | None]:
    """Run the independent container stages concurrently and collect per-stage outcomes.

    Every member runs to completion unless the operator interrupts the run; a
    stage failure never cancels its siblings. The
    returned mapping is keyed by stage name so the caller can complete checkpoint
    records as an ordered prefix of the fixed stage order and re-raise the first
    failure with its original stage and error code.
    """
    outcomes: dict[str, Exception | None] = {}
    pool = ThreadPoolExecutor(max_workers=min(4, len(specs)))
    futures: dict[Future[None], str] = {}
    try:
        futures = {
            pool.submit(
                _run_parallel_stage_member,
                runner,
                config=config,
                identity=identity,
                spec=spec,
                folder=folder,
                identity_path=identity_path,
                manifest_path=manifest_path,
                provider_path=provider_path,
                container_gid=container_gid,
                checkpoint=checkpoint,
            ): spec.name
            for spec, folder in zip(specs, folders, strict=True)
        }
        for future, name in futures.items():
            try:
                future.result()
            except Exception as exc:
                outcomes[name] = exc
            else:
                outcomes[name] = None
    except KeyboardInterrupt:
        if isinstance(runner, CancellableCommandRunner):
            runner.cancel()
        for future in futures:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    else:
        pool.shutdown(wait=True)
    return outcomes


def run_release_rehearsal(config: RehearsalConfig, *, runner: CommandRunner | None = None) -> Path:
    """Run or resume a locked same-candidate rehearsal without weakening final validation."""
    try:
        inputs = _validate_inputs(config)
        if config.output_dir.is_symlink():
            raise ValueError("S6_CHECKPOINT_INVALID")
        if config.output_dir.exists() and not config.resume:
            raise RehearsalBlocked("inputs", "S6_OUTPUT_DIRECTORY_EXISTS")
        if config.resume and not config.output_dir.is_dir():
            raise ValueError("S6_CHECKPOINT_MISSING")
        active = runner or SubprocessRunner(
            config.output_dir / "diagnostics",
            config.output_dir / "activity-status.json",
        )
        candidate = _candidate_sha(active if runner else SubprocessRunner(), config.root)
        config.output_dir.mkdir(parents=True, exist_ok=config.resume)
        with run_lock(config.output_dir):
            checkpoint = Checkpoint(
                config.output_dir.resolve(),
                _checkpoint_binding(config, candidate, inputs),
                resume=config.resume,
                max_age_hours=config.max_age_hours,
                stage_order=("build_artifacts", "build_only", "docker_identity", *STAGES[:-1]),
            )
            _validate_resume_outcome(config)
            if (config.output_dir / "s6-handoff-receipt.json").exists():
                raise RehearsalBlocked("handoff", "S6_RUN_ALREADY_COMPLETE")
            _freeze_provider_settings_snapshot(config.output_dir.resolve(), inputs)
            try:
                _status(
                    config.output_dir / "run-status.json",
                    "running",
                    tuple(checkpoint.records),
                    "preflight",
                    None,
                )
                github_token = _run_prebuild_stage_environment_preflight(config, candidate)
                _preflight_environment(config, active)
            except RehearsalBlocked as exc:
                _status(
                    config.output_dir / "run-status.json",
                    "blocked",
                    tuple(checkpoint.records),
                    exc.stage,
                    exc.code,
                )
                raise
            except KeyboardInterrupt:
                if isinstance(active, CancellableCommandRunner):
                    active.cancel()
                _status(
                    config.output_dir / "run-status.json",
                    "interrupted",
                    tuple(checkpoint.records),
                    "preflight",
                    "S6_RUN_INTERRUPTED",
                )
                raise
            return _run_release_rehearsal(
                config,
                checkpoint,
                inputs,
                runner=active,
                github_token=github_token,
            )
    except ValueError as exc:
        code = str(exc)
        if not re.fullmatch(r"S6_(?:CHECKPOINT|RUN)_[A-Z_]+", code):
            code = "S6_INPUT_OR_ARTIFACT_INVALID"
        raise RehearsalBlocked("inputs", code) from exc
    except OSError as exc:
        raise RehearsalBlocked("inputs", "S6_INPUT_OR_ARTIFACT_INVALID") from exc


def _run_release_rehearsal(
    config: RehearsalConfig,
    checkpoint: _Checkpoint,
    inputs: RehearsalInputs,
    *,
    runner: CommandRunner,
    github_token: str,
) -> Path:
    """Execute S6 in fixed order and emit a non-authorizing evidence handoff receipt."""
    active = runner or SubprocessRunner()
    completed: list[str] = []
    stage: str | None = "inputs"
    run_dir: Path | None = None
    status_path: Path | None = None
    try:
        target_date = inputs.target_date
        identities = inputs.provider_identities
        provider_digest = inputs.provider_identities_sha256
        provider_raw = inputs.provider_identities_raw
        unit_raw = inputs.unit_contract_raw
        candidate = _candidate_sha(active, config.root)
        unit = _object(json.loads(unit_raw), "S6_UNIT_CONTRACT_INVALID")
        if unit.get("candidate_sha") != candidate:
            raise RehearsalBlocked("inputs", "S6_UNIT_CONTRACT_CANDIDATE_MISMATCH")
        run_dir = config.output_dir.resolve()
        status_path = run_dir / "run-status.json"
        _status(status_path, "running", completed, "build_only", None)
        _assert_candidate(active, config.root, candidate)

        stage = "build_only"
        build_report, _archive, docker_builder_observation = _build_image(
            config, active, run_dir, candidate, checkpoint
        )
        checkpoint.complete("build_only", ())
        completed.append(stage)
        stage = "docker_identity"
        checkpoint.prepare("docker_identity", (run_dir / "inputs",), resume=config.resume)
        _freeze_provider_settings_snapshot(run_dir, inputs)
        identity, identity_path, manifest_path, provider_path = _write_identity(
            run_dir,
            build_report,
            candidate,
            target_date,
            config.universe_sha256,
            provider_digest,
            identities,
            provider_raw,
            inputs.provider_settings_raw_file_sha256,
            inputs.provider_settings_canonical_payload_sha256,
            unit_raw,
            reuse=checkpoint.done("docker_identity"),
        )
        frozen_provider_env = _freeze_private_input(
            run_dir / "inputs" / "provider.env", inputs.provider_env_raw
        )
        frozen_isolated_env = _freeze_private_input(
            run_dir / "inputs" / "isolated.env", inputs.isolated_env_raw
        )
        frozen_migrator_env = _freeze_private_input(
            run_dir / "inputs" / "isolated-migrator.env", inputs.migrator_env_raw
        )
        config = replace(
            config,
            provider_env_file=frozen_provider_env,
            isolated_postgres_env_file=frozen_isolated_env,
            isolated_migrator_env_file=frozen_migrator_env,
        )
        checkpoint.complete("docker_identity", (run_dir / "inputs",))
        container_gid = _candidate_container_gid(active, config.root, identity.candidate_image_id)
        unit_path = run_dir / "inputs" / "provider-unit-contract.json"
        (
            provider_dir,
            replay_dir,
            capacity_dir,
            parity_dir,
            isolated_dir,
            ci_dir,
            financial_dir,
            financial_scope_capacity_dir,
        ) = (
            run_dir / name
            for name in (
                "provider-probe",
                "response-replay",
                "full-universe-capacity",
                "production-policy-parity",
                "isolated-postgresql",
                "github-ci-evidence",
                "akshare-financial-slice",
                "financial-scope-capacity",
            )
        )
        completed.append(stage)
        stage = "stage_environment_preflight"
        _status(status_path, "running", completed, stage, None)
        _assert_candidate(active, config.root, candidate)
        _run_stage_environment_preflight(
            config,
            active,
            identity,
            identity_path,
            manifest_path,
            provider_path,
            run_dir,
            docker_builder_observation,
        )
        isolated_database_identity = _preflight_isolated_database_container(config, active)
        stage = "isolated_database_migrations"
        _status(status_path, "running", completed, stage, None)
        migration_observation = _run_isolated_database_migrations(
            config,
            active,
            identity,
            identity_path,
            manifest_path,
            provider_path,
            run_dir,
            isolated_database_identity,
            container_gid,
            checkpoint,
        )
        stage = "preflight_database"
        _status(status_path, "running", completed, stage, None)
        _preflight_database(
            config, active, identity, identity_path, manifest_path, provider_path, run_dir
        )
        if migration_observation is not None:
            _write_isolated_database_migration_report(
                config,
                identity,
                run_dir,
                isolated_database_identity,
                migration_observation,
                checkpoint,
            )
        completed.append("isolated_database_migrations")

        stage = "financial_scope_authorization"
        _status(status_path, "running", completed, stage, None)
        financial_scope_authorization_path = _run_financial_scope_authorization(
            config,
            active,
            identity,
            identity_path,
            manifest_path,
            provider_path,
            run_dir,
            container_gid,
            checkpoint,
        )
        completed.append(stage)

        path_values: dict[str, Path] = {
            "provider_dir": provider_dir,
            "unit_path": unit_path,
            "provider_settings_path": run_dir / "inputs" / "provider-settings.json",
            "ci_dir": ci_dir,
            "probe_sha": Path(hashlib.sha256(b"").hexdigest()),
            "unit_sha": Path(hashlib.sha256(unit_raw).hexdigest()),
        }
        for spec in _stage_specs(config, identity, path_values)[:1]:
            stage = spec.name
            _status(status_path, "running", completed, stage, None)
            _assert_candidate(active, config.root, candidate)
            if not checkpoint.done(stage):
                checkpoint.prepare(stage, (provider_dir,), resume=config.resume)
                provider_dir.mkdir(exist_ok=True)
                argv = _docker_command(
                    identity,
                    config.docker_network,
                    spec.env_files,
                    identity_path,
                    manifest_path,
                    provider_path,
                    provider_dir,
                    spec,
                )
                _invoke_container_stage(
                    active,
                    argv=argv,
                    root=config.root,
                    label=stage,
                    timeout=config.stage_timeout_seconds,
                    env={
                        "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                        "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
                    },
                    artifact_dir=provider_dir,
                    container_gid=container_gid,
                )
            probe_path = provider_dir / spec.report_name
            probe = _report(probe_path, identity, image_bound=True)
            if probe.get("response_retention_enabled") is not True:
                raise RehearsalBlocked(stage, "S6_PROVIDER_RESPONSES_NOT_RETAINED")
            path_values["probe_sha"] = Path(hashlib.sha256(_read_file(probe_path)).hexdigest())
            checkpoint.complete(stage, (provider_dir,))
            completed.append(stage)

        specs = _stage_specs(config, identity, path_values)
        evidence_specs = specs[1:5]
        financial_spec = specs[5]
        evidence_folders = (replay_dir, capacity_dir, parity_dir, isolated_dir)
        pending = [spec.name for spec in evidence_specs if not checkpoint.done(spec.name)]
        stage = pending[0] if pending else evidence_specs[0].name
        _status(status_path, "running", completed, stage, None)
        _assert_candidate(active, config.root, candidate)
        if _preflight_isolated_database_container(config, active) != isolated_database_identity:
            raise RehearsalBlocked(
                "isolated_postgresql_write", "S6_ISOLATED_DATABASE_CONTAINER_CHANGED"
            )
        stage_pairs = tuple(zip(evidence_specs, evidence_folders, strict=True))
        capacity_spec, capacity_folder = next(
            pair for pair in stage_pairs if pair[0].name == "full_universe_capacity"
        )
        try:
            _run_parallel_stage_member(
                active,
                config=config,
                identity=identity,
                spec=capacity_spec,
                folder=capacity_folder,
                identity_path=identity_path,
                manifest_path=manifest_path,
                provider_path=provider_path,
                container_gid=container_gid,
                checkpoint=checkpoint,
            )
        except Exception as exc:
            capacity_failure: Exception | None = exc
        else:
            capacity_failure = None

        concurrent_pairs = tuple(
            pair for pair in stage_pairs if pair[0].name != "full_universe_capacity"
        )
        outcomes = _run_parallel_container_group(
            active,
            config=config,
            identity=identity,
            specs=tuple(pair[0] for pair in concurrent_pairs),
            folders=tuple(pair[1] for pair in concurrent_pairs),
            identity_path=identity_path,
            manifest_path=manifest_path,
            provider_path=provider_path,
            container_gid=container_gid,
            checkpoint=checkpoint,
        )
        outcomes[capacity_spec.name] = capacity_failure
        _assert_candidate(active, config.root, candidate)
        completed_prefix = 0
        for index, (spec, _) in enumerate(stage_pairs):
            if outcomes[spec.name] is not None:
                break
            completed_prefix = index + 1
        for spec, folder in stage_pairs[:completed_prefix]:
            stage = spec.name
            checkpoint.complete(spec.name, (folder,))
            completed.append(spec.name)
        if completed_prefix < len(stage_pairs):
            failed_spec = stage_pairs[completed_prefix][0]
            stage = failed_spec.name
            failure = outcomes[failed_spec.name]
            if failure is None:
                raise RehearsalBlocked(stage, "S6_STAGE_OUTCOME_INVALID")
            raise failure

        stage = "github_ci_evidence"
        _status(status_path, "running", completed, stage, None)
        _assert_candidate(active, config.root, candidate)
        ci_path = ci_dir / "candidate-regression-evidence.json"
        ci_argv = (
            sys.executable,
            str(config.root / "scripts" / "collect_release_regression_evidence.py"),
            "--candidate-sha",
            candidate,
            "--target-date",
            target_date.isoformat(),
            "--universe-sha256",
            identity.universe_sha256,
            "--provider-identities-json",
            str(provider_path),
            "--github-repository",
            config.github_repository,
            "--github-run-id",
            str(config.github_run_id),
            "--max-age-hours",
            str(config.max_age_hours),
            "--output-dir",
            str(ci_dir),
        )
        if not checkpoint.done(stage):
            checkpoint.prepare(stage, (ci_dir,), resume=config.resume)
            _invoke(
                active,
                argv=ci_argv,
                root=config.root,
                label=stage,
                timeout=config.stage_timeout_seconds,
                env={
                    "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                    "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
                    "GITHUB_TOKEN": github_token,
                },
                artifact_dir=ci_dir,
            )
        _report(ci_path, identity, image_bound=False)
        _checkpoint_module.seal_container_input_tree(ci_dir, container_gid, RehearsalBlocked)
        checkpoint.complete(stage, (ci_dir,))
        completed.append(stage)

        stage = financial_spec.name
        _status(status_path, "running", completed, stage, None)
        _assert_candidate(active, config.root, candidate)
        _checkpoint_module.verify_container_input_tree(ci_dir, container_gid, RehearsalBlocked)
        if not checkpoint.done(stage):
            checkpoint.prepare(stage, (financial_dir,), resume=config.resume)
            financial_dir.mkdir(exist_ok=True)
            financial_argv = _docker_command(
                identity,
                config.docker_network,
                financial_spec.env_files,
                identity_path,
                manifest_path,
                provider_path,
                financial_dir,
                financial_spec,
            )
            _invoke_container_stage(
                active,
                argv=financial_argv,
                root=config.root,
                label=stage,
                timeout=config.stage_timeout_seconds,
                env={
                    "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                    "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
                },
                artifact_dir=financial_dir,
                container_gid=container_gid,
            )
        financial_report_path = financial_dir / financial_spec.report_name
        financial_report = _report(financial_report_path, identity, image_bound=True)
        if financial_report.get("kind") != "akshare_financial_slice":
            raise RehearsalBlocked(stage, "S6_FINANCIAL_SLICE_REPORT_INVALID")
        checkpoint.complete(stage, (financial_dir,))
        completed.append(stage)

        financial_scope_capacity_spec = specs[6]
        capacity_report_path = capacity_dir / "output" / "full-universe-capacity.json"
        financial_scope_output_dir = financial_scope_capacity_dir / "output"
        financial_scope_capacity_spec = replace(
            financial_scope_capacity_spec,
            mounts=financial_scope_capacity_spec.mounts
            + (
                (capacity_report_path, "/run/agom/release-universe-capacity.json", True),
                (
                    financial_scope_output_dir,
                    _FINANCIAL_SCOPE_CONTAINER_OUTPUT_DIR,
                    False,
                ),
            ),
        )
        stage = financial_scope_capacity_spec.name
        _status(status_path, "running", completed, stage, None)
        _assert_candidate(active, config.root, candidate)
        if not checkpoint.done(stage):
            checkpoint.prepare(stage, (financial_scope_capacity_dir,), resume=config.resume)
            financial_scope_capacity_dir.mkdir(exist_ok=True)
            financial_scope_output_dir.mkdir(exist_ok=True)
            scope_argv = _docker_command(
                identity,
                config.docker_network,
                financial_scope_capacity_spec.env_files,
                identity_path,
                manifest_path,
                provider_path,
                financial_scope_capacity_dir,
                financial_scope_capacity_spec,
            )
            _invoke_container_stage(
                active,
                argv=scope_argv,
                root=config.root,
                label=stage,
                timeout=config.stage_timeout_seconds,
                env={
                    "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                    "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
                },
                artifact_dir=financial_scope_capacity_dir,
                container_gid=container_gid,
                writable_subdirectories=("output",),
            )
        financial_scope_capacity_path = (
            financial_scope_capacity_dir / financial_scope_capacity_spec.report_name
        )
        financial_scope_capacity_report = _report(
            financial_scope_capacity_path, identity, image_bound=True
        )
        if financial_scope_capacity_report.get("kind") != "financial_scope_capacity":
            raise RehearsalBlocked(stage, "S6_FINANCIAL_SCOPE_CAPACITY_REPORT_INVALID")
        checkpoint.complete(stage, (financial_scope_capacity_dir,))
        completed.append(stage)

        stage = "bundle_build"
        _status(status_path, "running", completed, stage, None)
        _assert_candidate(active, config.root, candidate)
        bundle_dir = run_dir / "bundle"
        bundle_argv = (
            sys.executable,
            str(config.root / "scripts" / "build_release_rehearsal_manifest.py"),
            "--real-response-unit-replay",
            str(replay_dir / "output" / "real-response-unit-replay.json"),
            "--full-universe-capacity",
            str(capacity_dir / "output" / "full-universe-capacity.json"),
            "--production-policy-parity",
            str(parity_dir / "output" / "production-policy-parity.json"),
            "--isolated-write-rehearsal",
            str(isolated_dir / "output" / "isolated-write-rehearsal.json"),
            "--akshare-financial-slice",
            str(financial_report_path),
            "--financial-scope-capacity",
            str(financial_scope_capacity_path),
            "--stage-environment-preflight",
            str(run_dir / "stage-environment-preflight" / "stage-environment-preflight.json"),
            "--isolated-database-migrations",
            str(run_dir / "isolated_database_migrations" / "isolated-database-migrations.json"),
            "--financial-scope-authorization",
            str(financial_scope_authorization_path),
            "--candidate-regression-evidence",
            str(ci_path),
            "--output-dir",
            str(bundle_dir),
            "--candidate-sha",
            candidate,
            "--target-trade-date",
            target_date.isoformat(),
            "--universe-sha256",
            identity.universe_sha256,
            "--provider-identities-sha256",
            provider_digest,
            "--provider-settings-raw-file-sha256",
            identity.provider_settings_raw_file_sha256,
            "--provider-settings-canonical-payload-sha256",
            identity.provider_settings_canonical_payload_sha256,
            "--candidate-image-id",
            identity.candidate_image_id,
            "--release-tag",
            identity.release_tag,
            "--image-tag",
            identity.image_tag,
        )
        if not checkpoint.done(stage):
            checkpoint.prepare(stage, (bundle_dir,), resume=config.resume)
            _invoke(
                active,
                argv=bundle_argv,
                root=config.root,
                label=stage,
                timeout=_BUNDLE_BUILD_TIMEOUT_SECONDS,
                env={
                    "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                    "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
                },
                artifact_dir=bundle_dir,
            )
        final_manifest = bundle_dir / "release-rehearsal-manifest.json"
        manifest_payload = _object(json.loads(_read_file(final_manifest)), "S6_MANIFEST_INVALID")
        for key, expected in (
            ("candidate_sha", candidate),
            ("candidate_image_id", identity.candidate_image_id),
            ("target_trade_date", target_date.isoformat()),
            ("universe_sha256", identity.universe_sha256),
            ("provider_identities_sha256", provider_digest),
            (
                "provider_settings_raw_file_sha256",
                identity.provider_settings_raw_file_sha256,
            ),
            (
                "provider_settings_canonical_payload_sha256",
                identity.provider_settings_canonical_payload_sha256,
            ),
        ):
            if manifest_payload.get(key) != expected:
                raise RehearsalBlocked(stage, "S6_MANIFEST_IDENTITY_MISMATCH")
        _freeze_bundle(bundle_dir)
        frozen_digest = bundle_tree_digest(bundle_dir)
        checkpoint.complete(stage, (bundle_dir,))
        completed.append(stage)

        stage = "release_validator"
        _status(status_path, "running", completed, stage, None)
        _assert_candidate(active, config.root, candidate)
        validator_argv = (
            sys.executable,
            str(config.root / "scripts" / "validate_release_rehearsal.py"),
            "--manifest",
            str(final_manifest),
            "--expected-candidate",
            candidate,
            "--expected-target-date",
            target_date.isoformat(),
            "--expected-universe-sha256",
            identity.universe_sha256,
            "--expected-provider-identities-sha256",
            provider_digest,
            "--expected-provider-settings-raw-file-sha256",
            identity.provider_settings_raw_file_sha256,
            "--expected-provider-settings-canonical-payload-sha256",
            identity.provider_settings_canonical_payload_sha256,
            "--expected-candidate-image-id",
            identity.candidate_image_id,
            "--expected-github-repository",
            config.github_repository,
            "--expected-github-run-id",
            str(config.github_run_id),
            "--max-age-hours",
            str(config.max_age_hours),
        )
        _invoke(
            active,
            argv=validator_argv,
            root=config.root,
            label=stage,
            timeout=config.stage_timeout_seconds,
            env={
                "AGOM_CANDIDATE_IMAGE_ID": identity.candidate_image_id,
                "AGOM_RELEASE_MANIFEST_PATH": str(manifest_path),
            },
            artifact_dir=bundle_dir,
        )
        if bundle_tree_digest(bundle_dir) != frozen_digest:
            raise RehearsalBlocked(stage, "S6_BUNDLE_CHANGED_AFTER_VALIDATION")
        receipt_path = run_dir / "s6-handoff-receipt.json"
        _write_json(
            receipt_path,
            {
                "schema": "release.rehearsal-evidence-handoff.v1",
                "issuer": "release_rehearsal_launcher",
                "receipt_status": "evidence_complete",
                "capabilities": {
                    "market_refresh": True,
                    "financial_refresh": financial_scope_capacity_report.get("outcome")
                    == "success",
                },
                "deployable": False,
                "evidence_completed_at": datetime.now(UTC).isoformat(),
                "validator": str(config.root / "scripts" / "validate_release_rehearsal.py"),
                "validator_exit_code": 0,
                **asdict(identity),
                "github_repository": config.github_repository,
                "github_run_id": config.github_run_id,
                "max_age_hours": config.max_age_hours,
                "bundle_dir": str(bundle_dir.resolve()),
                "bundle_tree_sha256": frozen_digest,
                "manifest_sha256": hashlib.sha256(_read_file(final_manifest)).hexdigest(),
            },
            read_only=True,
        )
        completed.append(stage)
        _status(
            status_path,
            (
                "partial_evidence"
                if financial_scope_capacity_report.get("outcome") == "partial"
                else "success_evidence"
            ),
            completed,
            None,
            None,
        )
        return receipt_path
    except RehearsalBlocked as exc:
        if status_path is not None:
            _status(status_path, "blocked", completed, exc.stage, exc.code)
        raise
    except KeyboardInterrupt:
        if isinstance(active, CancellableCommandRunner):
            active.cancel()
        if status_path is not None:
            _status(status_path, "interrupted", completed, stage, "S6_RUN_INTERRUPTED")
        raise
    except (OSError, TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
        if status_path is not None:
            _status(status_path, "blocked", completed, stage, "S6_INPUT_OR_ARTIFACT_INVALID")
        raise RehearsalBlocked(stage or "unknown", "S6_INPUT_OR_ARTIFACT_INVALID") from exc


def verify_evidence_handoff_receipt(receipt_path: Path) -> dict[str, object]:
    """Recheck the launcher handoff; this receipt never grants deploy permission."""
    try:
        receipt = _object(json.loads(_read_file(receipt_path)), "S6_RECEIPT_INVALID")
        bundle = Path(cast(str, receipt["bundle_dir"]))
        manifest = bundle / "release-rehearsal-manifest.json"
        completed_at = datetime.fromisoformat(cast(str, receipt["evidence_completed_at"]))
        valid = (
            receipt.get("schema") == "release.rehearsal-evidence-handoff.v1"
            and receipt.get("issuer") == "release_rehearsal_launcher"
            and receipt.get("receipt_status") == "evidence_complete"
            and receipt.get("deployable") is False
            and completed_at.utcoffset() is not None
            and receipt.get("bundle_tree_sha256") == bundle_tree_digest(bundle)
            and receipt.get("manifest_sha256") == hashlib.sha256(_read_file(manifest)).hexdigest()
        )
        manifest_payload = _object(json.loads(_read_file(manifest)), "S6_MANIFEST_INVALID")
        if receipt.get("capabilities") != manifest_payload.get("capabilities"):
            valid = False
        for key in (
            "candidate_sha",
            "release_tag",
            "image_tag",
            "target_trade_date",
            "universe_sha256",
            "provider_identities_sha256",
            "provider_settings_raw_file_sha256",
            "provider_settings_canonical_payload_sha256",
        ):
            identity_value = receipt.get(key)
            if not isinstance(identity_value, str) or manifest_payload.get(key) != identity_value:
                valid = False
        for key in (
            "universe_sha256",
            "provider_identities_sha256",
            "provider_settings_raw_file_sha256",
            "provider_settings_canonical_payload_sha256",
        ):
            digest = receipt.get(key)
            if not isinstance(digest, str) or SHA.fullmatch(digest) is None:
                valid = False
        if manifest_payload.get("candidate_image_id") != receipt.get("candidate_image_id"):
            valid = False
    except (OSError, TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
        raise RehearsalBlocked("handoff", "S6_RECEIPT_INVALID") from exc
    if not valid:
        raise RehearsalBlocked("handoff", "S6_HANDOFF_RECEIPT_MISMATCH")
    return receipt


def _parser() -> argparse.ArgumentParser:
    """Parse the existing stage inputs for one candidate rehearsal."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume a verified same-candidate checkpoint in --output-dir",
    )
    parser.add_argument("--build-host", required=True)
    parser.add_argument("--build-user", default="root")
    parser.add_argument("--password-file", type=Path, required=True)
    parser.add_argument("--provider-env-file", type=Path, required=True)
    parser.add_argument("--isolated-postgres-env-file", type=Path, required=True)
    parser.add_argument("--isolated-migrator-env-file", type=Path, required=True)
    parser.add_argument("--docker-network", required=True)
    parser.add_argument("--isolated-database-name", required=True)
    parser.add_argument("--isolated-database-host", required=True)
    parser.add_argument("--isolated-database-container", required=True)
    parser.add_argument("--isolated-redis-host", required=True)
    parser.add_argument("--isolated-redis-container", required=True)
    parser.add_argument("--target-trade-date", required=True)
    parser.add_argument("--universe-sha256", required=True)
    parser.add_argument("--provider-identities", type=Path, required=True)
    parser.add_argument("--provider-settings-json", type=Path, required=True)
    parser.add_argument("--unit-contract", type=Path, required=True)
    parser.add_argument(
        "--transport-input",
        type=Path,
        action="append",
        required=True,
        help="Repeat for every script/config transferred through SSH or a pipe before S6.",
    )
    parser.add_argument("--quote-provider-id", type=int, required=True)
    parser.add_argument("--valuation-provider-id", type=int, required=True)
    parser.add_argument("--provider-request-limit", type=int, required=True)
    parser.add_argument("--provider-window-seconds", type=float, required=True)
    parser.add_argument("--task-deadline-seconds", type=float, required=True)
    parser.add_argument("--lock-wait-limit-seconds", type=float, required=True)
    parser.add_argument("--github-repository", required=True)
    parser.add_argument("--github-run-id", type=int, required=True)
    parser.add_argument("--financial-scope-owner", required=True)
    parser.add_argument("--financial-scope-owner-password-fd", type=int, required=True)
    parser.add_argument("--max-age-hours", type=float, default=24.0)
    parser.add_argument("--build-timeout-seconds", type=int, default=3600)
    parser.add_argument("--stage-timeout-seconds", type=int, default=3600)
    parser.add_argument("--provider-probe-timeout-seconds", type=int, default=1800)
    parser.add_argument("--max-dispatches", type=int, default=100)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run S6 and print the non-authorizing evidence handoff location."""
    args = _parser().parse_args(argv)
    config = RehearsalConfig(
        root=args.root.resolve(),
        output_dir=args.output_dir.resolve(),
        build_host=args.build_host,
        build_user=args.build_user,
        password_file=args.password_file.resolve(),
        provider_env_file=args.provider_env_file.resolve(),
        isolated_postgres_env_file=args.isolated_postgres_env_file.resolve(),
        isolated_migrator_env_file=args.isolated_migrator_env_file.resolve(),
        docker_network=args.docker_network,
        isolated_database_name=args.isolated_database_name,
        isolated_database_host=args.isolated_database_host,
        isolated_database_container=args.isolated_database_container,
        isolated_redis_host=args.isolated_redis_host,
        isolated_redis_container=args.isolated_redis_container,
        target_trade_date=args.target_trade_date,
        universe_sha256=args.universe_sha256,
        provider_identities_path=args.provider_identities.resolve(),
        provider_settings_json=args.provider_settings_json.resolve(),
        unit_contract_path=args.unit_contract.resolve(),
        transport_input_paths=tuple(path.resolve() for path in args.transport_input),
        quote_provider_id=args.quote_provider_id,
        valuation_provider_id=args.valuation_provider_id,
        provider_request_limit=args.provider_request_limit,
        provider_window_seconds=args.provider_window_seconds,
        task_deadline_seconds=args.task_deadline_seconds,
        lock_wait_limit_seconds=args.lock_wait_limit_seconds,
        github_repository=args.github_repository,
        github_run_id=args.github_run_id,
        financial_scope_owner=args.financial_scope_owner,
        financial_scope_owner_password_fd=args.financial_scope_owner_password_fd,
        max_age_hours=args.max_age_hours,
        build_timeout_seconds=args.build_timeout_seconds,
        stage_timeout_seconds=args.stage_timeout_seconds,
        provider_probe_timeout_seconds=args.provider_probe_timeout_seconds,
        max_dispatches=args.max_dispatches,
        resume=args.resume,
    )
    try:
        _assert_launcher_provenance(config.root)
        receipt = run_release_rehearsal(config)
    except KeyboardInterrupt:
        print(
            json.dumps(
                {
                    "outcome": "interrupted",
                    "error_code": "S6_RUN_INTERRUPTED",
                    "deployable": False,
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 130
    except RehearsalBlocked as exc:
        print(
            json.dumps(
                {
                    "outcome": "blocked",
                    "stage": exc.stage,
                    "error_code": exc.code,
                    "deployable": False,
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2
    evidence_receipt = _object(json.loads(_read_file(receipt)), "S6_RECEIPT_INVALID")
    partial_evidence = evidence_receipt.get("capabilities") == {
        "market_refresh": True,
        "financial_refresh": False,
    }
    print(
        json.dumps(
            {
                "outcome": "partial_evidence" if partial_evidence else "success_evidence",
                "capabilities": evidence_receipt.get("capabilities"),
                "receipt_status": "evidence_complete",
                "deployable": False,
                "receipt": str(receipt),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
