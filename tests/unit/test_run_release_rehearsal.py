"""Behavioral tests for the candidate-bound S6 orchestration skeleton."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

import scripts.run_release_rehearsal as rehearsal
from apps.data_center.infrastructure.rehearsal_identity import (
    parse_rehearsal_identities,
    rehearsal_identities_digest,
)
from scripts.build_release_rehearsal_manifest import REQUIRED_SCHEMAS, build_manifest
from scripts.rehearsal_checkpoint import (
    run_lock,
    seal_container_input_tree,
    verify_container_input_tree,
)
from scripts.run_release_rehearsal import (
    Command,
    CommandResult,
    RehearsalBlocked,
    RehearsalConfig,
    SubprocessRunner,
    _assert_launcher_provenance,
    _invoke,
    _invoke_container_stage,
    bundle_tree_digest,
    run_release_rehearsal,
    verify_evidence_handoff_receipt,
)
from shared.runtime_log_paths import READ_ONLY_RUNTIME_LOG_DIRECTORY, RUNTIME_LOG_DIRECTORY_ENV
from tests.unit.financial_scope_capacity_fixtures import write_financial_scope_capacity_fixture

CANDIDATE_SHA = "a" * 40
IMAGE_ID = f"sha256:{'c' * 64}"
TRADE_DATE = "2026-09-24"
UNIVERSE_CODES = ("000001.SZ",)
UNIVERSE_SHA256 = hashlib.sha256(
    json.dumps(list(UNIVERSE_CODES), sort_keys=True, separators=(",", ":")).encode()
).hexdigest()
GITHUB_REPOSITORY = "owner/repository"
GITHUB_RUN_ID = 12345
PROVIDER_IDENTITIES: list[dict[str, object]] = [
    {
        "role": "quote",
        "provider_id": 11,
        "source": "tushare",
        "version": "v1",
        "endpoint_id": "quote.daily",
    },
    {
        "role": "valuation",
        "provider_id": 12,
        "source": "tushare",
        "version": "v1",
        "endpoint_id": "quote.daily_basic",
    },
    {
        "role": "akshare_financial_route:13",
        "provider_id": 13,
        "source": "akshare_financial",
        "version": "akshare-financial-test",
        "endpoint_id": "financial.route",
        "deployment_region": "isolated-test",
    },
]
REAL_LOAD_GITHUB_RUN_IDENTITY = rehearsal._load_github_run_identity


@pytest.fixture(autouse=True)
def _pinned_release_runner_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep orchestration tests independent of the workstation's ambient Paramiko."""

    import scripts.run_release_rehearsal as rehearsal

    original = rehearsal.importlib.metadata.version
    monkeypatch.setattr(
        rehearsal.importlib.metadata,
        "version",
        lambda name: rehearsal.REQUIRED_PARAMIKO_VERSION if name == "paramiko" else original(name),
    )
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_" + "a" * 36)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(
        rehearsal,
        "_load_github_run_identity",
        lambda repository, run_id, token: {
            "id": run_id,
            "head_sha": CANDIDATE_SHA,
            "repository": {"full_name": repository},
        },
    )


class FakeRunner:
    """Create stage outputs at the real filesystem boundaries and record order."""

    def __init__(
        self,
        *,
        fail_label: str | None = None,
        interrupt_label: str | None = None,
        timeout_label: str | None = None,
        wrong_identity_label: str | None = None,
        mutate_bundle_on_validation: bool = False,
        dirty_worktree: bool = False,
        mutate_settings_on_build: Path | None = None,
        mutate_env_on_build: Path | None = None,
        stage_environment_issues: list[dict[str, object]] | None = None,
        wrong_migration_image_identity: bool = False,
        extra_migration_result_key: bool = False,
        migration_pending_before: tuple[str, ...] = (
            "data_center.0090_financial_publication_capacity_workflow",
            "data_center.0091_financial_capacity_governance_record",
            "data_center.0092_financial_capacity_owner_approval_events",
            "data_center.0093_financial_capacity_slice_ledger",
        ),
        migration_applied: tuple[str, ...] | None = None,
    ) -> None:
        self.fail_label = fail_label
        self.interrupt_label = interrupt_label
        self.timeout_label = timeout_label
        self.wrong_identity_label = wrong_identity_label
        self.mutate_bundle_on_validation = mutate_bundle_on_validation
        self.dirty_worktree = dirty_worktree
        self.mutate_settings_on_build = mutate_settings_on_build
        self.mutate_env_on_build = mutate_env_on_build
        self.stage_environment_issues = stage_environment_issues or []
        self.wrong_migration_image_identity = wrong_migration_image_identity
        self.extra_migration_result_key = extra_migration_result_key
        self.migration_pending_before = migration_pending_before
        self.migration_applied = migration_applied
        self.commands: list[Command] = []
        self.financial_authorization_payload: dict[str, object] | None = None

    def run(self, command: Command) -> CommandResult:
        """Simulate Git, Docker, producer, bundle and validator commands."""
        self.commands.append(command)
        if command.label == self.fail_label:
            return CommandResult(returncode=2, stderr="private provider detail")
        if command.label == self.interrupt_label:
            raise KeyboardInterrupt
        if command.label == self.timeout_label:
            return CommandResult(returncode=124, stderr="TimeoutExpired")
        if command.label == "git_head":
            return CommandResult(returncode=0, stdout=f"{CANDIDATE_SHA}\n")
        if command.label == "git_status":
            dirty = self.dirty_worktree
            return CommandResult(returncode=0, stdout=" M changed.py\n" if dirty else "")
        if command.label == "build_only":
            self._create_build_artifacts(command)
            if self.mutate_settings_on_build is not None:
                self.mutate_settings_on_build.write_text('{"status":"replaced"}\n')
            if self.mutate_env_on_build is not None:
                self.mutate_env_on_build.write_text("DJANGO_SETTINGS_MODULE=changed.settings\n")
        elif command.label == "docker_inspect":
            return CommandResult(
                returncode=0,
                stdout=json.dumps(
                    {
                        "Id": IMAGE_ID,
                        "Config": {"Labels": {"org.opencontainers.image.revision": CANDIDATE_SHA}},
                    }
                ),
            )
        elif command.label == "isolated_migration_image_identity":
            image_id = "sha256:" + "9" * 64 if self.wrong_migration_image_identity else IMAGE_ID
            revision = "e" * 40 if self.wrong_migration_image_identity else CANDIDATE_SHA
            return CommandResult(
                returncode=0,
                stdout=json.dumps(
                    {
                        "Id": image_id,
                        "Config": {"Labels": {"org.opencontainers.image.revision": revision}},
                    }
                ),
            )
        elif command.label == "docker_gid":
            gid = os.getgid() if hasattr(os, "getgid") else 1000
            return CommandResult(returncode=0, stdout=f"{gid}\n")
        elif command.label == "preflight_isolated_database_container":
            return CommandResult(
                returncode=0,
                stdout=json.dumps(
                    {
                        "id": "f" * 64,
                        "name": "/agom-s6-pg-abcdefghij",
                        "running": True,
                        "networks": {
                            "agom-s6-network-abcdefghij": {
                                "IPAddress": "172.30.0.2",
                                "Aliases": ["agom-s6-postgres-abcdefghij"],
                                "DNSNames": [
                                    "agom-s6-pg-abcdefghij",
                                    "agom-s6-postgres-abcdefghij",
                                ],
                            }
                        },
                    }
                ),
            )
        elif command.label == "preflight_isolated_redis_container":
            return CommandResult(
                returncode=0,
                stdout=json.dumps(
                    {
                        "id": "e" * 64,
                        "name": "/agom-s6-redis-abcdefghij",
                        "running": True,
                        "networks": {
                            "agom-s6-network-abcdefghij": {
                                "Aliases": ["agom-s6-redis-abcdefghij"],
                                "DNSNames": ["agom-s6-redis-abcdefghij"],
                            }
                        },
                    }
                ),
            )
        elif command.label == "stage_environment_preflight":
            assert command.artifact_dir is not None
            (command.artifact_dir / "dynamic-stage-environment-preflight.json").write_text(
                json.dumps(
                    {
                        "schema": "release.s6-stage-environment-preflight.v1",
                        "issues": self.stage_environment_issues,
                    }
                ),
                encoding="utf-8",
            )
            return CommandResult(
                returncode=0,
                stdout=(
                    "redis is ready\npostgres is ready\n"
                    "[OK] PostgreSQL runtime role contract verified\n"
                ),
            )
        elif command.label == "isolated_database_migrations":
            assert command.artifact_dir is not None
            applied = (
                self.migration_pending_before
                if self.migration_applied is None
                else self.migration_applied
            )
            payload: dict[str, object] = {
                "schema": "release.s6-isolated-database-migration-result.v1",
                "pending_before": list(self.migration_pending_before),
                "pending_after": [],
                "applied_migrations": sorted(set(applied)),
                "database_port": 5432,
                "database_address": "172.30.0.2",
            }
            if self.extra_migration_result_key:
                payload["database_url"] = "postgresql://migrator:secret@wrong/db"
            (command.artifact_dir / "migration-command-result.json").write_text(
                json.dumps(payload), encoding="utf-8"
            )
        elif command.label == "github_ci_evidence":
            assert command.artifact_dir is not None
            output_dir = Path(command.argv[command.argv.index("--output-dir") + 1])
            assert output_dir == command.artifact_dir
            if command.artifact_dir.exists():
                return CommandResult(
                    returncode=2,
                    stderr=json.dumps(
                        {
                            "outcome": "blocked",
                            "code": "REHEARSAL_OUTPUT_DIRECTORY_EXISTS",
                        }
                    ),
                )
            self._create_stage_report(command)
        elif command.label in {
            "provider_probe",
            "response_replay",
            "full_universe_capacity",
            "production_policy_parity",
            "isolated_postgresql_write",
            "financial_scope_authorization",
            "akshare_financial_slice",
            "financial_scope_capacity",
        }:
            self._create_stage_report(command)
        elif command.label == "bundle_build":
            self._create_bundle(command)
        elif command.label == "release_validator" and self.mutate_bundle_on_validation:
            assert command.artifact_dir is not None
            manifest_path = command.artifact_dir / "release-rehearsal-manifest.json"
            manifest_path.chmod(0o644)
            manifest_path.write_bytes(manifest_path.read_bytes() + b" ")
        return CommandResult(returncode=0)

    @property
    def labels(self) -> list[str]:
        """Return command labels in execution order."""
        return [command.label for command in self.commands]

    def _create_build_artifacts(self, command: Command) -> None:
        assert command.artifact_dir is not None
        report_dir = Path(command.argv[command.argv.index("--report-dir") + 1])
        image_dir = Path(command.argv[command.argv.index("--built-image-dir") + 1])
        source_sha = command.argv[command.argv.index("--expected-source-commit") + 1]
        release_tag = "20260925123045"
        image_tag = f"agomtradepro-web:{release_tag}"
        report_dir.mkdir(parents=True, exist_ok=True)
        image_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / f"remote-build-report-{release_tag}.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "release_tag": release_tag,
                    "source_commit": source_sha,
                    "image_tag": image_tag,
                    "image_id": IMAGE_ID,
                    "source_mode": "source-upload",
                    "build_started_at": "2026-09-25T04:30:00Z",
                    "build_finished_at": "2026-09-25T04:31:00Z",
                    "docker_builder": {
                        "builder_mode": "legacy",
                        "daemon_endpoint": "unix:///var/run/docker.sock",
                        "client_version": "29.3.2",
                        "server_version": "29.3.2",
                        "legacy_mode_confirmed": True,
                    },
                }
            ),
            encoding="utf-8",
        )
        (image_dir / f"agomtradepro-web-{release_tag}.tar").write_bytes(b"fake docker image")

    def _create_stage_report(self, command: Command) -> None:
        assert command.artifact_dir is not None
        image_value = command.env.get("AGOM_CANDIDATE_IMAGE_ID", IMAGE_ID)
        if "--provider-identities-sha256" in command.argv:
            provider_digest = command.argv[command.argv.index("--provider-identities-sha256") + 1]
        elif "--provider-identities-json" in command.argv:
            provider_values = json.loads(
                Path(command.argv[command.argv.index("--provider-identities-json") + 1]).read_text(
                    encoding="utf-8"
                )
            )
            provider_digest = rehearsal_identities_digest(
                parse_rehearsal_identities(provider_values)
            )
        else:
            try:
                provider_values = json.loads(
                    self._mounted_path(
                        command.argv,
                        target="/run/agom/provider-identities.json",
                    ).read_text(encoding="utf-8")
                )
                provider_digest = rehearsal_identities_digest(
                    parse_rehearsal_identities(provider_values)
                )
            except AssertionError:
                provider_digest = _provider_digest()
        if command.label == self.wrong_identity_label:
            image_value = f"sha256:{'d' * 64}"
        if command.label == "financial_scope_authorization":
            verify_existing = "--verify-existing" in command.argv
            if verify_existing:
                assert command.stdin_text is None
                assert "-i" not in command.argv
            else:
                assert command.stdin_text == "owner-password-for-test\n"
                assert "-i" in command.argv
            financial_identity = next(
                item for item in PROVIDER_IDENTITIES if item["source"] == "akshare_financial"
            )
            binding = {
                "candidate_sha": CANDIDATE_SHA,
                "provider_id": financial_identity["provider_id"],
                "provider_name": "akshare",
                "provider_identity_sha256": hashlib.sha256(
                    json.dumps(financial_identity, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest(),
                "contract_id": "financial-contract",
                "contract_version": "v1",
                "contract_sha256": "2" * 64,
                "parser_id": "financial-parser",
                "parser_sha256": "3" * 64,
                "deployment_region": financial_identity["deployment_region"],
            }
            now = datetime.now(UTC).replace(microsecond=0)
            payload = {
                "schema": "release.financial-scope-authorization.v1",
                "kind": "financial_scope_authorization",
                "outcome": "success",
                "evidence_mode": "isolated_personal_system_owner_authorization",
                "candidate_sha": CANDIDATE_SHA,
                "candidate_image_id": image_value,
                "candidate_source_attestation": "image_release_manifest",
                "target_trade_date": TRADE_DATE,
                "universe_sha256": UNIVERSE_SHA256,
                "provider_identities_sha256": provider_digest,
                "started_at": now.isoformat(),
                "finished_at": now.isoformat(),
                "database": {
                    "vendor": "postgresql",
                    "scope": "disposable",
                    "release_rehearsal_guard": True,
                    "name": "agom_release_rehearsal_abcdefghij",
                    "host": "agom-s6-postgres-abcdefghij",
                    "isolation_attestation_sha256": "7" * 64,
                },
                "authorization": {
                    "mode": "personal_system_owner",
                    "approval_id": "scope-approval-1",
                    "owner_event_id": "scope-event-1",
                    "approved_by": "admin",
                    "recorded_by": "s6.personal-system-operator",
                    "approval_receipt_sha256": "4" * 64,
                    "record_sha256": "8" * 64,
                    "approved_at": now.isoformat(),
                    "expires_at": (now + timedelta(hours=1)).isoformat(),
                },
                "binding": binding,
                "universe": {"asset_count": 1, "sha256": UNIVERSE_SHA256},
                "budget": {
                    "maximum_logical_requests": 2,
                    "maximum_physical_attempts": 4,
                    "maximum_rows_per_asset": 200,
                },
                "provider_request_count": 0,
                "fact_writes": 0,
                "publication_writes": 0,
                "production_writes": 0,
                "production_manifest_review_satisfied": False,
            }
            if verify_existing:
                if self.financial_authorization_payload is None:
                    recorded_paths = list(
                        command.artifact_dir.parent.glob(
                            "*/financial_scope_authorization/financial-scope-authorization.json"
                        )
                    )
                    assert len(recorded_paths) == 1
                    self.financial_authorization_payload = json.loads(
                        recorded_paths[0].read_text(encoding="utf-8")
                    )
                payload = json.loads(json.dumps(self.financial_authorization_payload))
                payload["started_at"] = now.isoformat()
                payload["finished_at"] = now.isoformat()
            else:
                self.financial_authorization_payload = json.loads(json.dumps(payload))
            report_path = command.artifact_dir / "financial-scope-authorization.json"
            report_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
            return
        if command.label == "financial_scope_capacity":
            write_financial_scope_capacity_fixture(
                command.artifact_dir / "output",
                candidate_image_id=image_value,
                target_trade_date=TRADE_DATE,
                release_universe_sha256=UNIVERSE_SHA256,
                provider_identities_sha256=provider_digest,
                expected_release_asset_codes=UNIVERSE_CODES,
                frozen_provider_identities=tuple(
                    json.loads(
                        self._mounted_path(
                            command.argv,
                            target="/run/agom/provider-identities.json",
                        ).read_text(encoding="utf-8")
                    )
                ),
                now=datetime.now(UTC),
            )
            return
        filenames = {
            "provider_probe": "probe.json",
            "response_replay": "output/real-response-unit-replay.json",
            "full_universe_capacity": "output/full-universe-capacity.json",
            "production_policy_parity": "output/production-policy-parity.json",
            "isolated_postgresql_write": "output/isolated-write-rehearsal.json",
            "github_ci_evidence": "candidate-regression-evidence.json",
            "akshare_financial_slice": "output/akshare-financial-slice.json",
            "financial_scope_authorization": "financial-scope-authorization.json",
            "financial_scope_capacity": "output/financial-full-scope-capacity.json",
        }
        kinds = {
            "response_replay": "real_response_unit_replay",
            "full_universe_capacity": "full_universe_capacity",
            "production_policy_parity": "production_policy_parity",
            "isolated_postgresql_write": "isolated_write_rehearsal",
            "github_ci_evidence": "candidate_regression_evidence",
            "akshare_financial_slice": "akshare_financial_slice",
            "financial_scope_authorization": "financial_scope_authorization",
            "financial_scope_capacity": "financial_scope_capacity",
        }
        payload: dict[str, object] = {
            "outcome": "success",
            "candidate_sha": CANDIDATE_SHA,
            "target_trade_date": TRADE_DATE,
            "universe_sha256": UNIVERSE_SHA256,
            "provider_identities_sha256": provider_digest,
        }
        if command.label == "production_policy_parity":
            payload["provider_identities"] = json.loads(
                self._mounted_path(
                    command.argv,
                    target="/run/agom/provider-identities.json",
                ).read_text(encoding="utf-8")
            )
            payload["provider_settings"] = json.loads(
                self._provider_settings_path(command.argv).read_text(encoding="utf-8")
            )
            payload["provider_settings_raw_file_sha256"] = command.argv[
                command.argv.index("--expected-provider-settings-raw-file-sha256") + 1
            ]
            payload["provider_settings_canonical_payload_sha256"] = command.argv[
                command.argv.index("--expected-provider-settings-canonical-payload-sha256") + 1
            ]
            payload["preflight"] = {
                "name": "provider_policy_and_routes",
                "status": "pass",
                "blocked_codes": [],
                "detail": "",
                "evidence": {
                    "provider_settings_sha256": payload[
                        "provider_settings_canonical_payload_sha256"
                    ],
                    "preferred_route": "tushare",
                    "probe_asset_count": 2,
                    "route_capabilities": [
                        {
                            "route": "tushare",
                            "source_type": "tushare",
                            "provider_id": 11,
                            "batch_preparation": True,
                            "audited_per_asset_fetch": False,
                            "provider_identity": True,
                        }
                    ],
                },
            }
        if command.label == "full_universe_capacity":
            payload["asset_codes"] = list(UNIVERSE_CODES)
            payload["universe_count"] = len(UNIVERSE_CODES)
            payload["measured_asset_count"] = len(UNIVERSE_CODES)
        if command.label == "akshare_financial_slice":
            payload["provider_identities"] = json.loads(
                self._mounted_path(
                    command.argv,
                    target="/run/agom/provider-identities.json",
                ).read_text(encoding="utf-8")
            )
        if command.label != "github_ci_evidence":
            payload["candidate_image_id"] = image_value
        if command.label == "provider_probe":
            payload["schema"] = "market.provider-rehearsal.v1"
            payload["response_retention_enabled"] = True
        else:
            kind = kinds[command.label]
            payload["kind"] = kind
            payload["schema"] = REQUIRED_SCHEMAS[kind]
            payload["evidence_mode"] = {
                "response_replay": "real_provider",
                "full_universe_capacity": "measured_full_universe",
                "production_policy_parity": "production_policy_snapshot",
                "isolated_postgresql_write": "isolated_postgresql",
                "github_ci_evidence": "candidate_ci",
                "akshare_financial_slice": "isolated_postgresql_redis_real_provider",
                "financial_scope_authorization": ("isolated_personal_system_owner_authorization"),
                "financial_scope_capacity": "isolated_full_scope_financial_capture",
            }[command.label]
        report_path = command.artifact_dir / filenames[command.label]
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    def _create_bundle(self, command: Command) -> None:
        args = command.argv
        report_paths = {
            kind: Path(args[args.index(option) + 1])
            for kind, option in {
                "real_response_unit_replay": "--real-response-unit-replay",
                "full_universe_capacity": "--full-universe-capacity",
                "production_policy_parity": "--production-policy-parity",
                "isolated_write_rehearsal": "--isolated-write-rehearsal",
                "akshare_financial_slice": "--akshare-financial-slice",
                "financial_scope_authorization": "--financial-scope-authorization",
                "financial_scope_capacity": "--financial-scope-capacity",
                "stage_environment_preflight": "--stage-environment-preflight",
                "isolated_database_migrations": "--isolated-database-migrations",
                "candidate_regression_evidence": "--candidate-regression-evidence",
            }.items()
        }
        output_dir = Path(args[args.index("--output-dir") + 1])
        build_manifest(
            reports=report_paths,
            output_dir=output_dir,
            candidate_sha=args[args.index("--candidate-sha") + 1],
            target_trade_date=args[args.index("--target-trade-date") + 1],
            universe_sha256=args[args.index("--universe-sha256") + 1],
            provider_identities_sha256=args[args.index("--provider-identities-sha256") + 1],
            provider_settings_raw_file_sha256=(
                args[args.index("--provider-settings-raw-file-sha256") + 1]
            ),
            provider_settings_canonical_payload_sha256=(
                args[args.index("--provider-settings-canonical-payload-sha256") + 1]
            ),
            candidate_image_id=args[args.index("--candidate-image-id") + 1],
            release_tag=args[args.index("--release-tag") + 1],
            image_tag=args[args.index("--image-tag") + 1],
        )

    @staticmethod
    def _provider_settings_path(argv: tuple[str, ...]) -> Path:
        return FakeRunner._mounted_path(argv, target="/run/agom/provider-settings.json")

    @staticmethod
    def _mounted_path(argv: tuple[str, ...], *, target: str) -> Path:
        suffix = f":{target}:ro"
        for index, value in enumerate(argv):
            if value == "--volume" and argv[index + 1].endswith(suffix):
                return Path(argv[index + 1][: -len(suffix)])
        raise AssertionError(f"snapshot mount is missing: {target}")


def _provider_digest() -> str:
    identities = parse_rehearsal_identities(PROVIDER_IDENTITIES)
    return rehearsal_identities_digest(identities)


def _config(tmp_path: Path, *, root: Path) -> RehearsalConfig:
    """Create isolated input files for a fake-only rehearsal test."""
    provider_path = tmp_path / "provider-identities.json"
    provider_path.write_text(json.dumps(PROVIDER_IDENTITIES), encoding="utf-8", newline="\n")
    unit_path = tmp_path / "unit-contract.json"
    unit_path.write_text(
        json.dumps(
            {
                "schema": "release.provider-unit-contract.v1",
                "candidate_sha": CANDIDATE_SHA,
                "provider_identities_sha256": _provider_digest(),
                "datasets": {},
                "source_reference": "unit-test-provider-contract",
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    settings_path = tmp_path / "provider-settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "status": "active",
                "default_source": "tushare",
                "enable_failover": True,
                "failover_tolerance": 0.01,
            }
        ),
        encoding="utf-8",
    )
    password_path = tmp_path / "password.txt"
    password_path.write_text("not-a-real-secret", encoding="utf-8")
    provider_env = tmp_path / "provider.env"
    provider_env.write_text(
        "DJANGO_SETTINGS_MODULE=config.settings\n", encoding="utf-8", newline="\n"
    )
    isolated_env = tmp_path / "isolated.env"
    isolated_env.write_text(
        "POSTGRES_HOST=agom-s6-postgres-abcdefghij\n"
        "POSTGRES_DB=agom_release_rehearsal_abcdefghij\n"
        "POSTGRES_PORT=5432\n"
        "DATABASE_URL=postgresql://user:not-a-real-secret@"
        "agom-s6-postgres-abcdefghij/agom_release_rehearsal_abcdefghij\n"
        "MIGRATOR_DATABASE_URL=postgresql://migrator:not-a-real-secret@"
        "agom-s6-postgres-abcdefghij/agom_release_rehearsal_abcdefghij\n"
        "REDIS_HOST=agom-s6-redis-abcdefghij\n"
        "REDIS_URL=redis://:not-a-real-secret@agom-s6-redis-abcdefghij:6379/0\n"
        "AGOM_RELEASE_REHEARSAL_DATABASE=1\n",
        encoding="utf-8",
        newline="\n",
    )
    isolated_migrator_env = tmp_path / "isolated-migrator.env"
    isolated_migrator_env.write_text(
        "DATABASE_URL=postgresql://migrator:not-a-real-secret@"
        "agom-s6-postgres-abcdefghij/agom_release_rehearsal_abcdefghij\n"
        "POSTGRES_HOST=agom-s6-postgres-abcdefghij\n"
        "POSTGRES_DB=agom_release_rehearsal_abcdefghij\n"
        "POSTGRES_PORT=5432\n"
        "AGOM_RELEASE_REHEARSAL_DATABASE=1\n"
        "TUSHARE_TOKEN=provider-secret-marker\n"
        "SECRET_KEY=s6-bootstrap-django-key-abcdefghijklmnopqrstuvwxyz-0123456789\n"
        "AGOMTRADEPRO_ENCRYPTION_KEY=s6-bootstrap-encryption-key-marker\n"
        "DJANGO_SETTINGS_MODULE=untrusted.settings\n",
        encoding="utf-8",
        newline="\n",
    )
    transport_input = tmp_path / "prepare-s6.sh"
    transport_input.write_text("#!/bin/sh\nset -eu\n", encoding="utf-8", newline="\n")
    secret_read_fd, secret_write_fd = os.pipe()
    os.write(secret_write_fd, b"owner-password-for-test\n")
    os.close(secret_write_fd)
    return RehearsalConfig(
        root=root,
        output_dir=tmp_path / "rehearsal-run",
        build_host="builder.example.invalid",
        build_user="builder",
        password_file=password_path,
        target_trade_date=TRADE_DATE,
        universe_sha256=UNIVERSE_SHA256,
        provider_identities_path=provider_path,
        provider_settings_json=settings_path,
        unit_contract_path=unit_path,
        transport_input_paths=(transport_input,),
        quote_provider_id=11,
        valuation_provider_id=12,
        provider_env_file=provider_env,
        isolated_postgres_env_file=isolated_env,
        isolated_migrator_env_file=isolated_migrator_env,
        docker_network="agom-s6-network-abcdefghij",
        isolated_database_name="agom_release_rehearsal_abcdefghij",
        isolated_database_host="agom-s6-postgres-abcdefghij",
        isolated_database_container="agom-s6-pg-abcdefghij",
        isolated_redis_host="agom-s6-redis-abcdefghij",
        isolated_redis_container="agom-s6-redis-abcdefghij",
        provider_request_limit=100,
        provider_window_seconds=60.0,
        task_deadline_seconds=900.0,
        lock_wait_limit_seconds=10.0,
        github_repository=GITHUB_REPOSITORY,
        github_run_id=GITHUB_RUN_ID,
        financial_scope_owner="admin",
        financial_scope_owner_password_fd=secret_read_fd,
    )


def _fresh_owner_credential(config: RehearsalConfig) -> RehearsalConfig:
    """Return the same test config with a newly inherited one-shot credential fd."""

    secret_read_fd, secret_write_fd = os.pipe()
    os.write(secret_write_fd, b"owner-password-for-test\n")
    os.close(secret_write_fd)
    return replace(config, financial_scope_owner_password_fd=secret_read_fd)


def _owner_credential(raw: bytes) -> int:
    """Return a readable descriptor containing exact test bytes."""

    secret_read_fd, secret_write_fd = os.pipe()
    os.write(secret_write_fd, raw)
    os.close(secret_write_fd)
    return secret_read_fd


def test_launcher_must_come_from_selected_checkout(tmp_path: Path) -> None:
    root = _fake_checkout(tmp_path)
    selected = root / "scripts" / "run_release_rehearsal.py"
    selected.parent.mkdir()
    selected.write_text("# selected launcher\n", encoding="utf-8")
    copied = tmp_path / "copied-old-launcher.py"
    copied.write_text("# stale launcher\n", encoding="utf-8")

    _assert_launcher_provenance(root, launcher_path=selected)
    with pytest.raises(RehearsalBlocked, match="S6_LAUNCHER_PROVENANCE_INVALID"):
        _assert_launcher_provenance(root, launcher_path=copied)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("POSTGRES_HOST=agom-s6-postgres-abcdefghij", "POSTGRES_HOST=old-postgres"),
        (
            "agom-s6-postgres-abcdefghij/agom_release_rehearsal_abcdefghij",
            "old-postgres/old_database",
        ),
        ("POSTGRES_DB=agom_release_rehearsal_abcdefghij", "POSTGRES_DB=old_database"),
        ("REDIS_HOST=agom-s6-redis-abcdefghij", "REDIS_HOST=old-redis"),
        ("agom-s6-redis-abcdefghij:6379/0", "old-redis:6379/0"),
        ("AGOM_RELEASE_REHEARSAL_DATABASE=1", "AGOM_RELEASE_REHEARSAL_DATABASE=0"),
    ],
)
def test_isolated_environment_identity_mismatch_blocks_before_build(
    tmp_path: Path, old: str, new: str
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    raw = config.isolated_postgres_env_file.read_text(encoding="utf-8")
    config.isolated_postgres_env_file.write_text(raw.replace(old, new), encoding="utf-8")
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="S6_ISOLATED_ENV_IDENTITY_MISMATCH") as error:
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    assert "not-a-real-secret" not in str(error.value)


def test_duplicate_isolated_environment_key_fails_closed_without_secret_leak(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with config.isolated_postgres_env_file.open("a", encoding="utf-8") as stream:
        stream.write("REDIS_HOST=redis://duplicate:private-secret@old-redis\n")
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="S6_ISOLATED_ENV_INVALID") as error:
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    assert "private-secret" not in str(error.value)


def _fake_checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    root.mkdir()
    governance_dir = root / "governance"
    governance_dir.mkdir()
    repository_policy = (
        Path(__file__).resolve().parents[2] / "governance" / "release_rehearsal_policy.json"
    )
    (governance_dir / "release_rehearsal_policy.json").write_bytes(repository_policy.read_bytes())
    return root


def test_rehearsal_accepts_frozen_failover_route_identities(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    identities = [
        *PROVIDER_IDENTITIES,
        {
            "role": "model_market_route:31",
            "provider_id": 31,
            "source": "tencent",
            "version": "requests-test",
            "endpoint_id": "provider-config-failover",
        },
    ]
    config.provider_identities_path.write_text(json.dumps(identities), encoding="utf-8")
    digest = rehearsal_identities_digest(parse_rehearsal_identities(identities))
    unit = json.loads(config.unit_contract_path.read_text(encoding="utf-8"))
    unit["provider_identities_sha256"] = digest
    config.unit_contract_path.write_text(json.dumps(unit), encoding="utf-8")

    receipt = run_release_rehearsal(config, runner=FakeRunner())

    assert verify_evidence_handoff_receipt(receipt)["provider_identities_sha256"] == digest


def test_partial_financial_stage_finishes_bundle_and_handoff_with_financial_disabled(
    tmp_path: Path,
) -> None:
    """Local provider exhaustion must reach final validation, not stop the launcher."""
    from apps.data_center.application.financial_scope_capacity_receipt import (
        build_financial_scope_partial_receipt,
    )

    class PartialRunner(FakeRunner):
        def _create_stage_report(self, command: Command) -> None:
            super()._create_stage_report(command)
            if command.label != "financial_scope_capacity":
                return
            output = command.artifact_dir / "output"
            source_path = output / "financial-scope-discovery.json"
            receipt_path = output / "financial-full-scope-capacity.json"
            old_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            source = json.loads(source_path.read_text(encoding="utf-8"))
            source.update(outcome="partial", review_status="not_eligible")
            source["binding"]["contract_version"] = "2026-10-16.v2"
            for artifact in source["encrypted_artifacts"]:
                (output / artifact["path"]).unlink()
            source["encrypted_artifacts"] = []
            result = source["result"]
            result.update(
                outcome="partial",
                candidate=None,
                candidate_manifest=None,
                captures=[],
                error_codes=[
                    "REHEARSAL_FINANCIAL_SCOPE_DISCOVERY_COVERAGE_INCOMPLETE",
                    "REHEARSAL_FINANCIAL_SCOPE_DISCOVERY_PROVIDER_CAPTURE_FAILED",
                ],
            )
            result["counts"].update(
                captured=0,
                failed_capture=len(UNIVERSE_CODES),
                missing=len(UNIVERSE_CODES),
                artifact_writes=0,
                raw_audit_writes=0,
            )
            result["asset_results"] = [
                {
                    "asset_code": code,
                    "status": "blocked",
                    "reason_code": "FINANCIAL_SCOPE_DISCOVERY_PROVIDER_CAPTURE_FAILED",
                    "selected_scope": None,
                    "must_not_use_for_decision": True,
                    "quarantined_rows": 0,
                    "unavailable_rows": 0,
                }
                for code in UNIVERSE_CODES
            ]
            raw = (json.dumps(source, sort_keys=True, indent=2) + "\n").encode()
            source_path.write_bytes(raw)
            receipt = build_financial_scope_partial_receipt(
                scope_report=source,
                scope_report_sha256=hashlib.sha256(raw).hexdigest(),
                target_trade_date=TRADE_DATE,
                release_universe_sha256=UNIVERSE_SHA256,
                provider_identities_sha256=old_receipt["provider_identities_sha256"],
                expected_release_asset_codes=UNIVERSE_CODES,
                frozen_provider_identities=tuple(
                    json.loads(
                        self._mounted_path(
                            command.argv, target="/run/agom/provider-identities.json"
                        ).read_text(encoding="utf-8")
                    )
                ),
            )
            receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = PartialRunner()
    receipt_path = run_release_rehearsal(config, runner=runner)
    receipt = verify_evidence_handoff_receipt(receipt_path)
    assert receipt["capabilities"] == {"market_refresh": True, "financial_refresh": False}
    assert (
        runner.labels.index("financial_scope_capacity")
        < runner.labels.index("bundle_build")
        < runner.labels.index("release_validator")
    )
    status = json.loads((config.output_dir / "run-status.json").read_text(encoding="utf-8"))
    assert status["outcome"] == "partial_evidence"


@pytest.mark.parametrize(
    "failed_stage",
    [
        "docker_load",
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
    ],
)
def test_resume_reuses_verified_prefix_without_rebuilding(
    tmp_path: Path, failed_stage: str
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    first = FakeRunner(fail_label=failed_stage)
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=first)
    second = FakeRunner()
    resume_config = replace(config, resume=True)
    if failed_stage == "financial_scope_authorization":
        resume_config = _fresh_owner_credential(resume_config)
    receipt = run_release_rehearsal(resume_config, runner=second)
    assert verify_evidence_handoff_receipt(receipt)["candidate_sha"] == CANDIDATE_SHA
    assert "build_only" not in second.labels
    assert failed_stage in second.labels
    stages = [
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
    ]
    if failed_stage in stages:
        reusable_prefix = set(stages[: stages.index(failed_stage)]) - {
            "financial_scope_authorization"
        }
        assert not reusable_prefix & set(second.labels)
        if "financial_scope_authorization" in stages[: stages.index(failed_stage)]:
            revalidation = next(
                command
                for command in second.commands
                if command.label == "financial_scope_authorization"
            )
            assert "--verify-existing" in revalidation.argv
            assert revalidation.stdin_text is None


def test_resume_revalidates_authorization_before_provider_egress(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=FakeRunner(fail_label="provider_probe"))

    class RevokedAuthorizationRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "financial_scope_authorization" and "--verify-existing" in (
                command.argv
            ):
                return CommandResult(
                    returncode=1,
                    stderr=(
                        "CommandError: " "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_READBACK_FAILED"
                    ),
                )
            return super().run(command)

    resumed = RevokedAuthorizationRunner()
    with pytest.raises(RehearsalBlocked) as exc_info:
        run_release_rehearsal(replace(config, resume=True), runner=resumed)

    assert exc_info.value.code == "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_READBACK_FAILED"
    assert "provider_probe" not in resumed.labels


def test_owner_credential_pipe_with_open_writer_times_out() -> None:
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, b"owner-password-for-test\n")
        with pytest.raises(
            RehearsalBlocked,
            match="S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_UNAVAILABLE",
        ):
            rehearsal._read_secret_fd(read_fd, timeout_seconds=0.01)
    finally:
        os.close(write_fd)
        os.close(read_fd)


def test_resume_rejects_changed_artifact_before_commands(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=FakeRunner(fail_label="response_replay"))
    probe = config.output_dir / "provider-probe" / "probe.json"
    probe.write_bytes(probe.read_bytes() + b" ")
    runner = FakeRunner()
    with pytest.raises(RehearsalBlocked, match="S6_CHECKPOINT_ARTIFACT_CHANGED"):
        run_release_rehearsal(replace(config, resume=True), runner=runner)
    assert "build_only" not in runner.labels
    assert "provider_probe" not in runner.labels


def test_resume_rejects_checkpoint_copied_to_another_output_directory(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=FakeRunner(fail_label="provider_probe"))
    copied = tmp_path / "copied-rehearsal-run"
    shutil.copytree(config.output_dir, copied)
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="S6_CHECKPOINT_INPUT_CHANGED"):
        run_release_rehearsal(replace(config, output_dir=copied, resume=True), runner=runner)

    assert "build_only" not in runner.labels
    assert "provider_probe" not in runner.labels


@pytest.mark.parametrize(
    "change", ["env", "budget", "scope", "ci", "provider_timeout", "outer_timeout"]
)
def test_resume_rejects_input_drift(tmp_path: Path, change: str) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=FakeRunner(fail_label="provider_probe"))
    if change == "env":
        config.provider_env_file.write_text("CHANGED=1\n", encoding="utf-8")
    elif change == "budget":
        config = replace(config, max_dispatches=101)
    elif change == "scope":
        config = replace(config, universe_sha256="e" * 64)
    elif change == "ci":
        config = replace(config, github_run_id=54321)
    elif change == "provider_timeout":
        config = replace(config, provider_probe_timeout_seconds=1801)
    else:
        config = replace(config, stage_timeout_seconds=3601)
    with pytest.raises(RehearsalBlocked, match="S6_CHECKPOINT_INPUT_CHANGED"):
        run_release_rehearsal(replace(config, resume=True), runner=FakeRunner())


@pytest.mark.parametrize(
    "label",
    [
        "preflight_docker",
        "preflight_network",
        "preflight_isolated_database_container",
        "preflight_isolated_redis_container",
    ],
)
def test_environment_failure_precedes_expensive_build(tmp_path: Path, label: str) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner(fail_label=label)
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=runner)
    assert "build_only" not in runner.labels


@pytest.mark.parametrize(
    ("key", "replacement", "error_code"),
    [
        (
            "SECRET_KEY",
            "SECRET_KEY=short\n",
            "S6_ISOLATED_MIGRATOR_BOOTSTRAP_SECRET_INVALID",
        ),
        (
            "AGOMTRADEPRO_ENCRYPTION_KEY",
            "AGOMTRADEPRO_ENCRYPTION_KEY=\n",
            "S6_ISOLATED_MIGRATOR_BOOTSTRAP_SECRET_INVALID",
        ),
        (
            "AGOMTRADEPRO_ENCRYPTION_KEY",
            "",
            "S6_ISOLATED_MIGRATOR_ENV_IDENTITY_MISMATCH",
        ),
    ],
)
def test_migrator_bootstrap_secret_contract_blocks_before_build(
    tmp_path: Path,
    key: str,
    replacement: str,
    error_code: str,
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    lines = config.isolated_migrator_env_file.read_text(encoding="utf-8").splitlines(keepends=True)
    config.isolated_migrator_env_file.write_text(
        "".join(replacement if line.startswith(f"{key}=") else line for line in lines),
        encoding="utf-8",
        newline="\n",
    )
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match=error_code):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels


def test_database_container_must_be_running_on_the_selected_network(tmp_path: Path) -> None:
    class WrongNetworkRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "preflight_isolated_database_container":
                self.commands.append(command)
                return CommandResult(
                    returncode=0,
                    stdout=json.dumps(
                        {
                            "id": "f" * 64,
                            "name": "/agom-s6-pg-abcdefghij",
                            "running": True,
                            "networks": {"unexpected-network": {}},
                        }
                    ),
                )
            return super().run(command)

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = WrongNetworkRunner()

    with pytest.raises(RehearsalBlocked, match="S6_ISOLATED_DATABASE_CONTAINER_INVALID"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels


def test_database_container_replacement_blocks_isolated_write(tmp_path: Path) -> None:
    class ReplacedContainerRunner(FakeRunner):
        def __init__(self) -> None:
            super().__init__()
            self.container_inspections = 0

        def run(self, command: Command) -> CommandResult:
            result = super().run(command)
            if command.label == "preflight_isolated_database_container":
                self.container_inspections += 1
                if self.container_inspections == 3:
                    payload = json.loads(result.stdout)
                    payload["id"] = "e" * 64
                    return CommandResult(returncode=0, stdout=json.dumps(payload))
            return result

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = ReplacedContainerRunner()

    with pytest.raises(RehearsalBlocked, match="S6_ISOLATED_DATABASE_CONTAINER_CHANGED"):
        run_release_rehearsal(config, runner=runner)

    # The container identity recheck runs before the parallel group starts.
    assert "response_replay" not in runner.labels
    assert "full_universe_capacity" not in runner.labels
    assert "production_policy_parity" not in runner.labels
    assert "isolated_postgresql_write" not in runner.labels


def test_database_preflight_precedes_provider_and_is_read_only(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner(fail_label="preflight_database")
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=runner)
    assert "provider_probe" not in runner.labels
    assert "isolated_postgresql_write" not in runner.labels


def test_stage_environment_preflight_aggregates_and_blocks_before_provider(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner(
        stage_environment_issues=[
            {
                "category": "network_egress",
                "code": "REHEARSAL_STAGE_MODEL_MARKET_ROUTE_INVALID",
                "stages": ["provider_probe"],
            },
            {
                "category": "external_state",
                "code": "REHEARSAL_STAGE_PERIODIC_ENTRYPOINT_INVALID",
                "stages": ["akshare_financial_slice"],
            },
        ]
    )

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"):
        run_release_rehearsal(config, runner=runner)

    assert "provider_probe" not in runner.labels
    report = json.loads(
        (
            config.output_dir / "stage-environment-preflight" / "stage-environment-preflight.json"
        ).read_text()
    )
    assert {item["code"] for item in report["issues"]} == {
        "REHEARSAL_STAGE_MODEL_MARKET_ROUTE_INVALID",
        "REHEARSAL_STAGE_PERIODIC_ENTRYPOINT_INVALID",
    }


def test_dynamic_stage_environment_uses_bound_report_file_not_stdout(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    run_release_rehearsal(config, runner=runner)

    command = next(item for item in runner.commands if item.label == "stage_environment_preflight")
    assert command.argv[command.argv.index("--output") + 1] == (
        "/run/agom/stage/dynamic-stage-environment-preflight.json"
    )
    report = json.loads(
        (
            config.output_dir / "stage-environment-preflight" / "stage-environment-preflight.json"
        ).read_text(encoding="utf-8")
    )
    assert report["outcome"] == "success"


def test_dynamic_stage_environment_rejects_malformed_bound_report(tmp_path: Path) -> None:
    class MalformedDynamicReportRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "stage_environment_preflight":
                assert command.artifact_dir is not None
                (command.artifact_dir / "dynamic-stage-environment-preflight.json").write_text(
                    "not-json\n", encoding="utf-8"
                )
                return CommandResult(returncode=0, stdout="entrypoint readiness noise\n")
            return super().run(command)

    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"):
        run_release_rehearsal(config, runner=MalformedDynamicReportRunner())

    report = json.loads(
        (
            config.output_dir / "stage-environment-preflight" / "stage-environment-preflight.json"
        ).read_text(encoding="utf-8")
    )
    assert {item["code"] for item in report["issues"]} == {
        "REHEARSAL_STAGE_DYNAMIC_PREFLIGHT_REPORT_INVALID"
    }


def test_prebuild_disk_reserve_blocks_before_expensive_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scripts.run_release_rehearsal as rehearsal

    monkeypatch.setattr(
        rehearsal.shutil,
        "disk_usage",
        lambda _path: type("DiskUsage", (), {"free": 24 * 1024 * 1024 * 1024 - 1})(),
    )
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    report = json.loads(
        (
            config.output_dir
            / "stage-environment-preflight"
            / "prebuild-stage-environment-preflight.json"
        ).read_text(encoding="utf-8")
    )
    assert report["observations"]["minimum_free_disk_bytes"] == 24 * 1024 * 1024 * 1024
    assert {item["code"] for item in report["issues"]} == {
        "REHEARSAL_STAGE_DISK_HEADROOM_INSUFFICIENT"
    }


def test_prebuild_preflight_rejects_missing_runner_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scripts.run_release_rehearsal as rehearsal

    original = rehearsal.importlib.util.find_spec
    monkeypatch.setattr(
        rehearsal.importlib.util,
        "find_spec",
        lambda name: None if name == "paramiko" else original(name),
    )
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    report = json.loads(
        (
            config.output_dir
            / "stage-environment-preflight"
            / "prebuild-stage-environment-preflight.json"
        ).read_text()
    )
    assert report["issues"] == [
        {
            "category": "identity_and_secrets",
            "code": "REHEARSAL_STAGE_RUNNER_DEPENDENCY_MISSING",
            "stages": ["build_only"],
        }
    ]


def test_prebuild_preflight_rejects_missing_github_token_before_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    report = json.loads(
        (
            config.output_dir
            / "stage-environment-preflight"
            / "prebuild-stage-environment-preflight.json"
        ).read_text(encoding="utf-8")
    )
    assert report["issues"] == [
        {
            "category": "identity_and_secrets",
            "code": "REHEARSAL_GITHUB_TOKEN_UNAVAILABLE",
            "stages": ["github_ci_evidence"],
        }
    ]


def test_github_credential_probe_uses_authenticated_exact_run_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, object] = {}

    class Response:
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, limit: int) -> bytes:
            observed["limit"] = limit
            return json.dumps(
                {
                    "id": GITHUB_RUN_ID,
                    "head_sha": CANDIDATE_SHA,
                    "repository": {"full_name": GITHUB_REPOSITORY},
                }
            ).encode()

    def urlopen(request: urllib.request.Request, timeout: int) -> Response:
        observed["url"] = request.full_url
        observed["authorization"] = request.get_header("Authorization")
        observed["timeout"] = timeout
        return Response()

    monkeypatch.setattr(rehearsal.urllib.request, "urlopen", urlopen)

    payload = REAL_LOAD_GITHUB_RUN_IDENTITY(
        GITHUB_REPOSITORY,
        GITHUB_RUN_ID,
        "future_token_" + "x" * 32,
    )

    assert payload["head_sha"] == CANDIDATE_SHA
    assert observed == {
        "url": (f"https://api.github.com/repos/{GITHUB_REPOSITORY}/actions/runs/{GITHUB_RUN_ID}"),
        "authorization": "Bearer future_token_" + "x" * 32,
        "timeout": 30,
        "limit": 1_048_577,
    }


def test_prebuild_preflight_rejects_malformed_github_token_before_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "not-a-github-token")
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    report = json.loads(
        (
            config.output_dir
            / "stage-environment-preflight"
            / "prebuild-stage-environment-preflight.json"
        ).read_text(encoding="utf-8")
    )
    assert report["issues"] == [
        {
            "category": "identity_and_secrets",
            "code": "REHEARSAL_GITHUB_TOKEN_FORMAT_INVALID",
            "stages": ["github_ci_evidence"],
        }
    ]


def test_prebuild_preflight_rejects_unusable_github_token_without_leaking_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "future_token_" + "z" * 32
    monkeypatch.setenv("GITHUB_TOKEN", secret)

    def unavailable(_repository: str, _run_id: int, _token: str) -> dict[str, object]:
        raise ValueError("REHEARSAL_GITHUB_CREDENTIAL_PREFLIGHT_FAILED")

    monkeypatch.setattr(rehearsal, "_load_github_run_identity", unavailable)
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    report_path = (
        config.output_dir
        / "stage-environment-preflight"
        / "prebuild-stage-environment-preflight.json"
    )
    report_raw = report_path.read_text(encoding="utf-8")
    report = json.loads(report_raw)
    assert report["issues"][0]["code"] == "REHEARSAL_GITHUB_CREDENTIAL_PREFLIGHT_FAILED"
    assert report["observations"]["github_ci_credentials"]["status"] == "blocked"
    assert secret not in report_raw


def test_verified_github_token_is_injected_only_into_ci_collector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "future_token_" + "q" * 32
    monkeypatch.setenv("GITHUB_TOKEN", token)
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    run_release_rehearsal(config, runner=runner)

    ci_command = next(
        command for command in runner.commands if command.label == "github_ci_evidence"
    )
    assert ci_command.env["GITHUB_TOKEN"] == token
    assert all(
        "GITHUB_TOKEN" not in command.env
        for command in runner.commands
        if command.label != "github_ci_evidence"
    )
    prebuild_raw = (
        config.output_dir
        / "stage-environment-preflight"
        / "prebuild-stage-environment-preflight.json"
    ).read_text(encoding="utf-8")
    assert token not in prebuild_raw


def test_prebuild_preflight_rejects_unpatched_runner_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scripts.run_release_rehearsal as rehearsal

    monkeypatch.setattr(rehearsal.importlib.metadata, "version", lambda name: "4.0.0")
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_STAGE_ENVIRONMENT_PREFLIGHT_FAILED"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    report = json.loads(
        (
            config.output_dir
            / "stage-environment-preflight"
            / "prebuild-stage-environment-preflight.json"
        ).read_text()
    )
    assert report["issues"] == [
        {
            "category": "identity_and_secrets",
            "code": "REHEARSAL_STAGE_RUNNER_DEPENDENCY_MISSING",
            "stages": ["build_only"],
        }
    ]


def test_prebuild_rejects_lowered_docker_engine_security_floor_before_build(
    tmp_path: Path,
) -> None:
    root = _fake_checkout(tmp_path)
    policy_path = root / "governance" / "release_rehearsal_policy.json"
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    policy["docker_build_policy"]["minimum_server_version"] = "29.3.1"
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    config = _config(tmp_path, root=root)
    runner = FakeRunner()

    with pytest.raises(
        RehearsalBlocked,
        match="REHEARSAL_DOCKER_BUILDER_POLICY_INVALID",
    ):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    prebuild = json.loads(
        (
            config.output_dir
            / "stage-environment-preflight"
            / "prebuild-stage-environment-preflight.json"
        ).read_text(encoding="utf-8")
    )
    assert prebuild["outcome"] == "blocked"
    assert [issue["code"] for issue in prebuild["issues"]] == [
        "REHEARSAL_DOCKER_BUILDER_POLICY_INVALID"
    ]


def test_remote_docker_builder_preflight_error_keeps_stable_s6_code(
    tmp_path: Path,
) -> None:
    class DockerBuilderPreflightFailureRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "build_only":
                self.commands.append(command)
                return CommandResult(
                    returncode=1,
                    stderr="[ERROR] REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED",
                )
            return super().run(command)

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = DockerBuilderPreflightFailureRunner()

    with pytest.raises(RehearsalBlocked) as exc_info:
        run_release_rehearsal(config, runner=runner)

    assert exc_info.value.stage == "build_only"
    assert exc_info.value.code == "REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED"
    assert "docker_load" not in runner.labels
    status = json.loads((config.output_dir / "run-status.json").read_text(encoding="utf-8"))
    assert status["error_code"] == "REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED"


def test_s6_rejects_report_from_vulnerable_docker_engine(
    tmp_path: Path,
) -> None:
    class VulnerableDockerObservationRunner(FakeRunner):
        def _create_build_artifacts(self, command: Command) -> None:
            super()._create_build_artifacts(command)
            report_dir = Path(command.argv[command.argv.index("--report-dir") + 1])
            report_path = next(report_dir.glob("remote-build-report-*.json"))
            report = json.loads(report_path.read_text(encoding="utf-8"))
            report["docker_builder"]["server_version"] = "29.3.1"
            report_path.write_text(json.dumps(report), encoding="utf-8")

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = VulnerableDockerObservationRunner()

    with pytest.raises(RehearsalBlocked) as exc_info:
        run_release_rehearsal(config, runner=runner)

    assert exc_info.value.stage == "build_only"
    assert exc_info.value.code == "REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED"
    assert "docker_load" not in runner.labels


def test_provider_stages_override_stale_provider_database_with_isolated_env(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    config.provider_env_file.write_text(
        "DJANGO_SETTINGS_MODULE=config.settings\n"
        "DATABASE_URL=postgresql://user:secret@old-db/old_rehearsal\n",
        encoding="utf-8",
        newline="\n",
    )
    runner = FakeRunner()

    run_release_rehearsal(config, runner=runner)

    def env_files(label: str) -> list[Path]:
        command = next(item for item in runner.commands if item.label == label)
        return [
            Path(command.argv[index + 1])
            for index, value in enumerate(command.argv)
            if value == "--env-file"
        ]

    provider_then_isolated = [
        (config.output_dir / "inputs" / "provider.env").resolve(),
        (config.output_dir / "inputs" / "isolated.env").resolve(),
    ]
    for label in (
        "provider_probe",
        "response_replay",
        "full_universe_capacity",
        "production_policy_parity",
    ):
        assert env_files(label) == provider_then_isolated
    assert env_files("preflight_database") == provider_then_isolated
    assert env_files("isolated_postgresql_write") == [provider_then_isolated[1]]


def test_missing_isolated_environment_fails_closed_before_build(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    config.isolated_postgres_env_file.unlink()
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked, match="S6_INPUT_OR_ARTIFACT_INVALID"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels


def test_outer_stage_timeout_does_not_expand_provider_probe_budget(tmp_path: Path) -> None:
    config = replace(
        _config(tmp_path, root=_fake_checkout(tmp_path)),
        stage_timeout_seconds=3600,
        provider_probe_timeout_seconds=1800,
    )
    runner = FakeRunner()

    run_release_rehearsal(config, runner=runner)

    probe = next(command for command in runner.commands if command.label == "provider_probe")
    assert probe.timeout_seconds == 3600
    assert probe.argv[probe.argv.index("--max-seconds") + 1] == "1800"


def test_database_preflight_executes_existing_scope_guard_without_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.core.management.base import CommandError

    from apps.data_center.infrastructure import isolated_write_rehearsal_runner as isolated
    from core.exceptions import DataFetchError

    observed: list[dict[str, object]] = []

    def guard(**kwargs: object) -> tuple[str, str, str]:
        observed.append(kwargs)
        raise DataFetchError("private detail", code="REHEARSAL_WRITE_MIGRATIONS_PENDING")

    monkeypatch.setattr(isolated, "preflight_isolated_write_rehearsal", guard)
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner(fail_label="preflight_database")
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=runner)
    command = next(c for c in runner.commands if c.label == "preflight_database")
    code = command.argv[command.argv.index("-c") + 1]
    with pytest.raises(CommandError, match="^REHEARSAL_WRITE_MIGRATIONS_PENDING$"):
        exec(compile(code, "<s6-preflight>", "exec"), {})
    assert observed[0]["expected_database_name"] == config.isolated_database_name
    assert observed[0]["expected_database_host"] == config.isolated_database_host
    assert observed[0]["require_ephemeral_host"] is True


def test_resume_keeps_failed_attempt_outputs_and_only_reloads_missing_image(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=FakeRunner(fail_label="provider_probe"))
    failed = config.output_dir / "provider-probe" / "failed-response.json"
    failed.write_text('{"failed": true}', encoding="utf-8")
    runner = FakeRunner(fail_label="docker_image_available")
    run_release_rehearsal(replace(config, resume=True), runner=runner)
    assert "build_only" not in runner.labels
    assert runner.labels.count("docker_load") == 1
    archived = list(
        (config.output_dir / "failed-attempts").glob("*/provider-probe/failed-response.json")
    )
    assert len(archived) == 1
    assert archived[0].read_text(encoding="utf-8") == '{"failed": true}'


def test_provider_stage_failure_remains_resumable(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=FakeRunner(fail_label="provider_probe"))
    runner = FakeRunner()

    receipt = run_release_rehearsal(replace(config, resume=True), runner=runner)

    assert verify_evidence_handoff_receipt(receipt)["candidate_sha"] == CANDIDATE_SHA
    assert "isolated_database_migrations" not in runner.labels
    assert not (config.output_dir / "migration-in-progress.json").exists()


@pytest.mark.parametrize("invalid", ["missing", "expired", "future", "active", "prefix"])
def test_resume_rejects_missing_expired_or_active_checkpoint(tmp_path: Path, invalid: str) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=FakeRunner(fail_label="provider_probe"))
    path = config.output_dir / "checkpoint.json"
    if invalid == "missing":
        path.unlink()
        expected = "S6_CHECKPOINT_MISSING"
    elif invalid in {"expired", "future"}:
        data = json.loads(path.read_text(encoding="utf-8"))
        offset = timedelta(days=-2 if invalid == "expired" else 2)
        data["stages"]["build_artifacts"]["completed_at"] = (datetime.now(UTC) + offset).isoformat()
        path.write_text(json.dumps(data), encoding="utf-8")
        expected = "S6_CHECKPOINT_EXPIRED"
    elif invalid == "prefix":
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["stages"]["build_only"]
        path.write_text(json.dumps(data), encoding="utf-8")
        expected = "S6_CHECKPOINT_INVALID"
    else:
        with run_lock(config.output_dir):
            with pytest.raises(RehearsalBlocked, match="S6_RUN_ALREADY_ACTIVE"):
                run_release_rehearsal(replace(config, resume=True), runner=FakeRunner())
        # Lock release permits a later resume without deleting a lock file.
        run_release_rehearsal(replace(config, resume=True), runner=FakeRunner())
        return
    with pytest.raises(RehearsalBlocked, match=expected):
        run_release_rehearsal(replace(config, resume=True), runner=FakeRunner())


def test_resume_blocks_orphan_stage_container(tmp_path: Path) -> None:
    class OrphanRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "preflight_containers":
                return CommandResult(0, "container-still-running")
            return super().run(command)

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=FakeRunner(fail_label="stage_environment_preflight"))
    runner = OrphanRunner()
    with pytest.raises(RehearsalBlocked, match="S6_RUN_CONTAINERS_ACTIVE"):
        run_release_rehearsal(replace(config, resume=True), runner=runner)
    assert "build_only" not in runner.labels


def test_process_diagnostics_keep_categories_without_private_output(tmp_path: Path) -> None:
    runner = SubprocessRunner(tmp_path / "diagnostics")
    result = runner.run(
        Command(
            (sys.executable, "-c", "raise PermissionError('secret-token-123')"),
            tmp_path,
            {},
            10,
            "probe",
        )
    )
    assert result.returncode != 0
    reports = [
        path
        for path in (tmp_path / "diagnostics").glob("*.json")
        if path.name != "active-commands.json"
    ]
    assert len(reports) == 2
    for path in reports:
        text = path.read_text(encoding="utf-8")
        assert "secret-token-123" not in text
        assert json.loads(text)["diagnostic_categories"] == ["permission"]
    active = json.loads(
        (tmp_path / "diagnostics" / "active-commands.json").read_text(encoding="utf-8")
    )
    assert active["active_count"] == 0
    assert active["active_commands"] == []


def test_subprocess_runner_does_not_inherit_github_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ambient-github-token")
    monkeypatch.setenv("GH_TOKEN", "ambient-gh-token")
    runner = SubprocessRunner()
    absent = runner.run(
        Command(
            (
                sys.executable,
                "-c",
                (
                    "import os,sys; "
                    "sys.exit(0 if 'GITHUB_TOKEN' not in os.environ "
                    "and 'GH_TOKEN' not in os.environ else 7)"
                ),
            ),
            tmp_path,
            {},
            10,
            "without-github-token",
        )
    )
    explicit = runner.run(
        Command(
            (
                sys.executable,
                "-c",
                (
                    "import os,sys; sys.exit(0 if "
                    "os.environ.get('GITHUB_TOKEN') == 'explicit-child-token' "
                    "and 'GH_TOKEN' not in os.environ else 8)"
                ),
            ),
            tmp_path,
            {"GITHUB_TOKEN": "explicit-child-token"},
            10,
            "with-github-token",
        )
    )

    assert absent.returncode == 0
    assert explicit.returncode == 0


def test_parallel_command_progress_keeps_each_active_invocation_and_heartbeats(
    tmp_path: Path,
) -> None:
    progress_dir = tmp_path / "diagnostics"
    activity_status_path = tmp_path / "activity-status.json"
    runner = SubprocessRunner(progress_dir, activity_status_path)
    results: dict[str, CommandResult] = {}

    def execute(label: str) -> None:
        wait_for_release = (
            "from pathlib import Path\n"
            "import sys, time\n"
            "while not Path(sys.argv[1]).exists():\n"
            "    time.sleep(0.02)\n"
        )
        args = (sys.executable, "-c", wait_for_release, f"release-{label}")
        results[label] = runner.run(Command(args, tmp_path, {}, 20, label))

    slow = threading.Thread(target=execute, args=("slow",))
    quick = threading.Thread(target=execute, args=("quick",))
    slow.start()
    quick.start()

    summary_path = progress_dir / "active-commands.json"
    try:
        deadline = time.monotonic() + 5
        summary: dict[str, object] = {}
        activity: dict[str, object] = {}
        while time.monotonic() < deadline:
            if summary_path.exists() and activity_status_path.exists():
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
                activity = json.loads(activity_status_path.read_text(encoding="utf-8"))
                if summary.get("active_count") == 2 and summary == activity:
                    break
            time.sleep(0.02)
        assert summary["active_count"] == 2
        assert activity == summary
        active_commands = cast(list[dict[str, object]], summary["active_commands"])
        assert {item["command"] for item in active_commands} == {"quick", "slow"}
        slow_first_update = next(
            item["updated_at"] for item in active_commands if item["command"] == "slow"
        )

        (tmp_path / "release-quick").touch()
        quick.join(timeout=3)
        assert not quick.is_alive()
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        assert summary["active_count"] == 1
        assert [item["command"] for item in summary["active_commands"]] == ["slow"]

        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            active_commands = cast(list[dict[str, object]], summary["active_commands"])
            if active_commands and active_commands[0]["updated_at"] != slow_first_update:
                break
            time.sleep(0.05)
        assert active_commands[0]["updated_at"] != slow_first_update
    finally:
        (tmp_path / "release-quick").touch(exist_ok=True)
        (tmp_path / "release-slow").touch()
        quick.join(timeout=3)
        slow.join(timeout=4)
    assert not slow.is_alive()
    assert results["quick"].returncode == 0
    assert results["slow"].returncode == 0
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["active_count"] == 0
    assert summary["active_commands"] == []
    histories = list(progress_dir.glob("quick-*.json")) + list(progress_dir.glob("slow-*.json"))
    assert len(histories) == 2


def test_parallel_subprocess_progress_keeps_each_active_command_until_it_finishes(
    tmp_path: Path,
) -> None:
    runner = SubprocessRunner(tmp_path / "diagnostics")
    start_barrier = threading.Barrier(3)
    releases = {name: tmp_path / f"release-{name}" for name in ("first", "second")}
    ready = {name: tmp_path / f"ready-{name}" for name in ("first", "second")}
    completed = {name: threading.Event() for name in ("first", "second")}
    results: dict[str, CommandResult] = {}
    secret = "progress-secret-sentinel"

    def command_for(name: str) -> Command:
        source = (
            "from pathlib import Path\n"
            "import time\n"
            f"Path({str(ready[name])!r}).write_text('ready')\n"
            f"release = Path({str(releases[name])!r})\n"
            "deadline = time.monotonic() + 8\n"
            "while not release.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.01)\n"
            f"print({secret!r})\n"
        )
        return Command(
            (sys.executable, "-c", source, "private-argv-sentinel"),
            tmp_path,
            {"PRIVATE_ENV_SENTINEL": "private-env-sentinel"},
            12,
            "parallel",
        )

    def execute(name: str) -> None:
        start_barrier.wait(timeout=5)
        results[name] = runner.run(command_for(name))
        completed[name].set()

    workers = [threading.Thread(target=execute, args=(name,)) for name in releases]
    for worker in workers:
        worker.start()
    start_barrier.wait(timeout=5)

    active_dir = tmp_path / "diagnostics" / "active-commands"

    def wait_until(predicate: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert predicate()

    try:
        wait_until(lambda: all(path.exists() for path in ready.values()))
        wait_until(lambda: len(list(active_dir.glob("*.json"))) == 2)
        initial_active_paths = set(active_dir.glob("*.json"))
        active_payloads = [
            json.loads(path.read_text(encoding="utf-8")) for path in initial_active_paths
        ]
        assert {payload["outcome"] for payload in active_payloads} == {"running"}
        assert {payload["command"] for payload in active_payloads} == {"parallel"}

        releases["first"].touch()
        assert completed["first"].wait(timeout=5)
        remaining_active_paths = set(active_dir.glob("*.json"))
        assert len(remaining_active_paths) == 1
        assert remaining_active_paths.issubset(initial_active_paths)
        assert (
            json.loads(next(iter(remaining_active_paths)).read_text(encoding="utf-8"))["outcome"]
            == "running"
        )

        releases["second"].touch()
        assert completed["second"].wait(timeout=5)
    finally:
        for release_path in releases.values():
            release_path.touch()
        for worker in workers:
            worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert all(result.returncode == 0 for result in results.values())
    assert list(active_dir.glob("*.json")) == []
    history_paths = list((tmp_path / "diagnostics").glob("parallel-*.json"))
    assert len(history_paths) == 2
    assert {json.loads(path.read_text(encoding="utf-8"))["outcome"] for path in history_paths} == {
        "success"
    }
    persisted = "\n".join(
        path.read_text(encoding="utf-8") for path in (tmp_path / "diagnostics").glob("*.json")
    )
    assert secret not in persisted
    assert "private-argv-sentinel" not in persisted
    assert "private-env-sentinel" not in persisted
    current = json.loads(
        (tmp_path / "diagnostics" / "current-command.json").read_text(encoding="utf-8")
    )
    assert current["outcome"] == "success"


def test_process_timeout_is_distinct_and_has_terminal_progress(tmp_path: Path) -> None:
    runner = SubprocessRunner(tmp_path / "diagnostics")
    with pytest.raises(RehearsalBlocked, match="S6_STAGE_TIMEOUT"):
        _invoke(
            runner,
            argv=(sys.executable, "-c", "import time; time.sleep(10)"),
            root=tmp_path,
            label="probe",
            timeout=0.3,
        )
    progress = json.loads(
        (tmp_path / "diagnostics" / "current-command.json").read_text(encoding="utf-8")
    )
    assert progress["outcome"] == "timed_out"
    assert progress["returncode"] == 124


def test_subprocess_runner_cancel_stops_active_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "started.txt"
    runner = SubprocessRunner(tmp_path / "diagnostics")
    results: list[CommandResult] = []

    def execute() -> None:
        results.append(
            runner.run(
                Command(
                    (
                        sys.executable,
                        "-c",
                        (
                            "from pathlib import Path; import time; "
                            f"Path({str(marker)!r}).write_text('started'); time.sleep(60)"
                        ),
                    ),
                    tmp_path,
                    {},
                    120,
                    "probe",
                )
            )
        )

    worker = threading.Thread(target=execute)
    worker.start()
    deadline = time.monotonic() + 10
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists()

    runner.cancel()
    worker.join(timeout=10)

    assert not worker.is_alive()
    assert [result.returncode for result in results] == [130]
    reports = list((tmp_path / "diagnostics").glob("probe-*.json"))
    assert reports
    assert json.loads(reports[-1].read_text(encoding="utf-8"))["outcome"] == "interrupted"


def test_parallel_operator_interrupt_cancels_runner_and_updates_status(tmp_path: Path) -> None:
    class InterruptingRunner(FakeRunner):
        def __init__(self) -> None:
            super().__init__()
            self.cancel_called = False

        def run(self, command: Command) -> CommandResult:
            if command.label == "response_replay":
                self.commands.append(command)
                raise KeyboardInterrupt
            return super().run(command)

        def cancel(self) -> None:
            self.cancel_called = True

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = InterruptingRunner()

    with pytest.raises(KeyboardInterrupt):
        run_release_rehearsal(config, runner=runner)

    assert runner.cancel_called is True
    status = json.loads((config.output_dir / "run-status.json").read_text(encoding="utf-8"))
    assert status["outcome"] == "interrupted"
    assert status["error_code"] == "S6_RUN_INTERRUPTED"
    assert status["current_stage"] == "response_replay"
    assert not (config.output_dir / "s6-handoff-receipt.json").exists()


def test_preflight_operator_interrupt_updates_status(tmp_path: Path) -> None:
    class InterruptingRunner(FakeRunner):
        def __init__(self) -> None:
            super().__init__()
            self.cancel_called = False

        def run(self, command: Command) -> CommandResult:
            if command.label == "preflight_docker":
                raise KeyboardInterrupt
            return super().run(command)

        def cancel(self) -> None:
            self.cancel_called = True

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = InterruptingRunner()

    with pytest.raises(KeyboardInterrupt):
        run_release_rehearsal(config, runner=runner)

    assert runner.cancel_called is True
    status = json.loads((config.output_dir / "run-status.json").read_text(encoding="utf-8"))
    assert status == {
        "schema": "release.rehearsal-launch-status.v1",
        "outcome": "interrupted",
        "completed_stages": [],
        "current_stage": "preflight",
        "activity_status_path": "activity-status.json",
        "error_code": "S6_RUN_INTERRUPTED",
        "updated_at": status["updated_at"],
    }


def test_rehearsal_runs_ordered_stages_and_emits_non_authorizing_evidence_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chmod_calls: dict[str, list[int]] = {}
    original_chmod = Path.chmod

    def record_chmod(path: Path, mode: int) -> None:
        chmod_calls.setdefault(path.name, []).append(mode)
        original_chmod(path, mode)

    monkeypatch.setattr(Path, "chmod", record_chmod)
    runner = FakeRunner()
    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    receipt_path = run_release_rehearsal(config, runner=runner)

    assert runner.labels.count("build_only") == 1
    assert runner.labels.index("build_only") < runner.labels.index("docker_load")
    assert runner.labels.index("docker_load") < runner.labels.index("docker_inspect")
    assert runner.labels.index("stage_environment_preflight") < runner.labels.index(
        "isolated_database_migrations"
    )
    assert runner.labels.index("isolated_database_migrations") < runner.labels.index(
        "preflight_database"
    )
    assert runner.labels.index("preflight_database") < runner.labels.index("provider_probe")
    assert runner.labels.index("preflight_database") < runner.labels.index(
        "financial_scope_authorization"
    )
    assert runner.labels.index("financial_scope_authorization") < runner.labels.index(
        "provider_probe"
    )
    authorization_command = next(
        item for item in runner.commands if item.label == "financial_scope_authorization"
    )
    assert "owner-password-for-test" not in " ".join(authorization_command.argv)
    assert "owner-password-for-test" not in json.dumps(dict(authorization_command.env))
    expected_stages = [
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
    ]
    observed_stages = [label for label in runner.labels if label in expected_stages]
    assert observed_stages[0] == "financial_scope_authorization"
    assert observed_stages[1] == "provider_probe"
    assert observed_stages[2] == "full_universe_capacity"
    # The remaining group members run concurrently after capacity measurement.
    assert set(observed_stages[3:6]) == {
        "response_replay",
        "production_policy_parity",
        "isolated_postgresql_write",
    }
    assert observed_stages[6:] == [
        "github_ci_evidence",
        "akshare_financial_slice",
        "financial_scope_capacity",
        "bundle_build",
        "release_validator",
    ]
    assert "deploy" not in runner.labels
    provider_command = next(item for item in runner.commands if item.label == "provider_probe")
    target_index = provider_command.argv.index("--target-trade-date")
    assert provider_command.argv[target_index + 1] == TRADE_DATE
    migration_command = next(
        item for item in runner.commands if item.label == "isolated_database_migrations"
    )
    migration_env_files = tuple(
        Path(migration_command.argv[index + 1]).name
        for index, value in enumerate(migration_command.argv[:-1])
        if value == "--env-file"
    )
    assert migration_env_files == ("isolated-migrator.env",)
    assert "--noinput" in migration_command.argv
    assert migration_command.argv[-4:] == (
        "python",
        "-m",
        "scripts.manage_vps_migrations",
        "migrate",
    ) or migration_command.argv[-5:] == (
        "python",
        "-m",
        "scripts.manage_vps_migrations",
        "migrate",
        "--noinput",
    )
    assert "AGOM_RELEASE_REHEARSAL_DATABASE" not in migration_command.env
    migration_env = {
        migration_command.argv[index + 1]
        for index, value in enumerate(migration_command.argv[:-1])
        if value == "--env"
    }
    assert "DJANGO_SETTINGS_MODULE=core.settings.production" in migration_env
    assert "REDIS_HOST=agom-s6-redis-abcdefghij" in migration_env
    assert "REDIS_PORT=6379" in migration_env
    for label in expected_stages[:5]:
        command = next(item for item in runner.commands if item.label == label)
        assert command.env["AGOM_CANDIDATE_IMAGE_ID"] == IMAGE_ID
        assert command.env["AGOM_RELEASE_MANIFEST_PATH"].endswith("candidate-release-manifest.json")
        docker_environment = {
            command.argv[index + 1]
            for index, value in enumerate(command.argv[:-1])
            if value == "--env"
        }
        assert (
            f"{RUNTIME_LOG_DIRECTORY_ENV}={READ_ONLY_RUNTIME_LOG_DIRECTORY}" in docker_environment
        )
        assert IMAGE_ID in command.argv
        if label not in {"provider_probe", "financial_scope_authorization"}:
            output_index = command.argv.index("--output-dir")
            assert command.argv[output_index + 1] == "/run/agom/stage/output"
            assert (command.artifact_dir / "output").is_dir()
    isolated_command = next(
        item for item in runner.commands if item.label == "isolated_postgresql_write"
    )
    assert "--initialize-reviewed-catalog" in isolated_command.argv
    parity_command = next(
        item for item in runner.commands if item.label == "production_policy_parity"
    )
    assert "/run/agom/provider-settings.json" in parity_command.argv
    assert "/run/agom/provider-identities.json" in parity_command.argv
    financial_scope_command = next(
        item for item in runner.commands if item.label == "financial_scope_capacity"
    )
    financial_scope_temp_root = "/tmp"
    financial_scope_output_dir = f"{financial_scope_temp_root}/agom-s6-financial-scope-stage"
    artifact_root_index = financial_scope_command.argv.index("--artifact-root")
    output_dir_index = financial_scope_command.argv.index("--output-dir")
    assert financial_scope_command.argv[artifact_root_index + 1].startswith(
        f"{financial_scope_output_dir}/agom-s6-financial-scope-"
    )
    assert financial_scope_command.argv[output_dir_index + 1] == financial_scope_output_dir
    assert f"TMPDIR={financial_scope_temp_root}" in {
        financial_scope_command.argv[index + 1]
        for index, value in enumerate(financial_scope_command.argv[:-1])
        if value == "--env"
    }
    expected_output_mount = (
        f"{(financial_scope_command.artifact_dir / 'output').resolve()}:"
        f"{financial_scope_output_dir}:rw"
    )
    assert expected_output_mount in financial_scope_command.argv
    bundle_command = next(item for item in runner.commands if item.label == "bundle_build")
    assert bundle_command.timeout_seconds == 1800
    receipt = verify_evidence_handoff_receipt(receipt_path)
    assert receipt["candidate_sha"] == CANDIDATE_SHA
    assert receipt["candidate_image_id"] == IMAGE_ID
    assert receipt["github_run_id"] == GITHUB_RUN_ID
    assert receipt["deployable"] is False
    assert receipt["receipt_status"] == "evidence_complete"
    assert receipt["bundle_tree_sha256"] == bundle_tree_digest(
        Path(cast(str, receipt["bundle_dir"]))
    )
    identity_path = config.output_dir / "inputs" / "candidate-identity.json"
    assert identity_path.stat().st_mode & 0o222 == 0
    manifest = json.loads(
        (config.output_dir / "inputs" / "candidate-release-manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["candidate_image_id"] == IMAGE_ID
    assert manifest["target_trade_date"] == TRADE_DATE
    assert manifest["universe_sha256"] == UNIVERSE_SHA256
    migration_report = json.loads(
        (
            config.output_dir / "isolated_database_migrations" / "isolated-database-migrations.json"
        ).read_text(encoding="utf-8")
    )
    assert migration_report["database_port"] == 5432
    assert migration_report["pending_before"] == [
        "data_center.0090_financial_publication_capacity_workflow",
        "data_center.0091_financial_capacity_governance_record",
        "data_center.0092_financial_capacity_owner_approval_events",
        "data_center.0093_financial_capacity_slice_ledger",
    ]
    assert migration_report["applied_migrations"] == migration_report["pending_before"]
    assert migration_report["pending_after"] == []
    sanitized_migrator_env = (config.output_dir / "inputs" / "isolated-migrator.env").read_text(
        encoding="utf-8"
    )
    assert {line.partition("=")[0] for line in sanitized_migrator_env.splitlines()} == {
        "AGOM_RELEASE_REHEARSAL_DATABASE",
        "AGOMTRADEPRO_ENCRYPTION_KEY",
        "DATABASE_URL",
        "POSTGRES_DB",
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "SECRET_KEY",
    }
    assert "provider-secret-marker" not in sanitized_migrator_env
    assert "s6-bootstrap-django-key-abcdefghijklmnopqrstuvwxyz-0123456789" in (
        sanitized_migrator_env
    )
    assert "s6-bootstrap-encryption-key-marker" in sanitized_migrator_env
    migration_command_text = repr(migration_command.argv) + repr(migration_report)
    assert "provider-secret-marker" not in migration_command_text
    assert "s6-bootstrap-django-key-abcdefghijklmnopqrstuvwxyz-0123456789" not in (
        migration_command_text
    )
    assert "s6-bootstrap-encryption-key-marker" not in migration_command_text
    for command in runner.commands:
        assert "provider-secret-marker" not in repr(command.argv)
        assert "not-a-real-secret" not in repr(command.argv)
        assert "provider-secret-marker" not in repr(command.env)
        assert "s6-bootstrap-django-key-abcdefghijklmnopqrstuvwxyz-0123456789" not in repr(
            command.env
        )
        assert "s6-bootstrap-encryption-key-marker" not in repr(command.env)
        assert "not-a-real-secret" not in repr(command.env)
    bundle_dir = Path(cast(str, receipt["bundle_dir"]))
    for path in bundle_dir.rglob("*"):
        if path.is_file():
            contents = path.read_text(encoding="utf-8")
            assert "provider-secret-marker" not in contents
            assert "s6-bootstrap-django-key-abcdefghijklmnopqrstuvwxyz-0123456789" not in contents
            assert "s6-bootstrap-encryption-key-marker" not in contents
            assert "not-a-real-secret" not in contents
    raw_settings = config.provider_settings_json.read_bytes()
    canonical_settings = json.dumps(
        json.loads(raw_settings), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    settings_identity = json.loads(identity_path.read_text(encoding="utf-8"))
    assert (
        settings_identity["provider_settings_raw_file_sha256"]
        == hashlib.sha256(raw_settings).hexdigest()
    )
    assert (
        settings_identity["provider_settings_canonical_payload_sha256"]
        == hashlib.sha256(canonical_settings).hexdigest()
    )
    assert (
        manifest["provider_settings_raw_file_sha256"]
        == settings_identity["provider_settings_raw_file_sha256"]
    )
    assert (
        manifest["provider_settings_canonical_payload_sha256"]
        == settings_identity["provider_settings_canonical_payload_sha256"]
    )
    frozen_settings = config.output_dir / "inputs" / "provider-settings.json"
    assert frozen_settings.stat().st_mode & 0o222 == 0
    assert (
        receipt["provider_settings_raw_file_sha256"]
        == settings_identity["provider_settings_raw_file_sha256"]
    )
    assert (
        receipt["provider_settings_canonical_payload_sha256"]
        == settings_identity["provider_settings_canonical_payload_sha256"]
    )
    sealed_directories = (
        "provider-probe",
        "response-replay",
        "full-universe-capacity",
        "production-policy-parity",
        "isolated-postgresql",
    )
    if os.name == "posix":
        for directory in sealed_directories:
            assert stat.S_IMODE((config.output_dir / directory).stat().st_mode) == 0o750
        assert (
            stat.S_IMODE((config.output_dir / "financial-scope-capacity" / "output").stat().st_mode)
            == 0o750
        )
    else:
        for directory in sealed_directories:
            assert chmod_calls[directory] == [0o770, 0o750]


def test_invalid_owner_credential_blocks_before_authorization_or_provider(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    config = replace(
        config,
        financial_scope_owner_password_fd=_owner_credential(b"one\ntwo\n"),
    )
    runner = FakeRunner()

    with pytest.raises(
        RehearsalBlocked,
        match="S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_INVALID",
    ):
        run_release_rehearsal(config, runner=runner)

    assert "financial_scope_authorization" not in runner.labels
    assert "provider_probe" not in runner.labels


def test_owner_credential_regular_file_descriptor_is_rejected_before_build(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    credential_path = tmp_path / "forbidden-owner-credential"
    credential_path.write_text("owner-password-for-test\n", encoding="utf-8")
    runner = FakeRunner()

    with credential_path.open("rb") as credential:
        config = replace(
            config,
            financial_scope_owner_password_fd=credential.fileno(),
        )
        with pytest.raises(
            RehearsalBlocked,
            match="S6_FINANCIAL_SCOPE_AUTHORIZATION_CREDENTIAL_DESCRIPTOR_INVALID",
        ):
            run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    assert "financial_scope_authorization" not in runner.labels
    assert "provider_probe" not in runner.labels


def test_isolated_database_migration_noop_is_valid_evidence(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    receipt = run_release_rehearsal(
        config,
        runner=FakeRunner(migration_pending_before=()),
    )
    assert verify_evidence_handoff_receipt(receipt)["candidate_sha"] == CANDIDATE_SHA
    report = json.loads(
        (
            config.output_dir / "isolated_database_migrations" / "isolated-database-migrations.json"
        ).read_text(encoding="utf-8")
    )
    assert report["pending_before"] == []
    assert report["applied_migrations"] == []
    assert report["pending_after"] == []


@pytest.mark.parametrize("failure_mode", ["failed", "timeout", "interrupted"])
def test_unknown_migration_outcome_cannot_be_resumed(tmp_path: Path, failure_mode: str) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    options = {
        "failed": {"fail_label": "isolated_database_migrations"},
        "timeout": {"timeout_label": "isolated_database_migrations"},
        "interrupted": {"interrupt_label": "isolated_database_migrations"},
    }[failure_mode]
    runner = FakeRunner(**options)
    if failure_mode == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            run_release_rehearsal(config, runner=runner)
    else:
        with pytest.raises(RehearsalBlocked):
            run_release_rehearsal(config, runner=runner)
    assert (config.output_dir / "migration-in-progress.json").is_file()

    # A SIGKILL/process-loss leaves the durable running status; marker absence
    # must not be used as proof that an in-flight migration never started.
    if failure_mode == "interrupted":
        (config.output_dir / "migration-in-progress.json").unlink()
    resume_runner = FakeRunner()
    with pytest.raises(RehearsalBlocked, match="S6_MIGRATION_STAGE_OUTCOME_UNKNOWN"):
        run_release_rehearsal(replace(config, resume=True), runner=resume_runner)
    assert "isolated_database_migrations" not in resume_runner.labels
    assert "provider_probe" not in resume_runner.labels


def test_wrong_candidate_image_blocks_before_migration_egress(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner(wrong_migration_image_identity=True)
    with pytest.raises(RehearsalBlocked, match="S6_IMAGE_IDENTITY_MISMATCH"):
        run_release_rehearsal(config, runner=runner)
    assert "isolated_database_migrations" not in runner.labels
    assert "provider_probe" not in runner.labels


def test_migration_command_result_rejects_unexpected_secret_fields(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner(extra_migration_result_key=True)
    with pytest.raises(RehearsalBlocked, match="S6_MIGRATION_RESULT_INVALID"):
        run_release_rehearsal(config, runner=runner)
    assert "provider_probe" not in runner.labels
    assert (config.output_dir / "migration-in-progress.json").is_file()


def test_migration_marker_and_checkpoint_directory_sync_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, str]] = []
    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    def record_directory_sync(path: Path) -> None:
        events.append(("directory_sync", path.name))

    class ObservedRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "isolated_database_migrations":
                events.append(("migration_egress", command.label))
            return super().run(command)

    monkeypatch.setattr(rehearsal, "_fsync_directory", record_directory_sync)
    run_release_rehearsal(config, runner=ObservedRunner())

    egress_index = events.index(("migration_egress", "isolated_database_migrations"))
    assert events.index(("directory_sync", config.output_dir.name)) < egress_index
    assert [kind for kind, _name in events[egress_index + 1 :]].count("directory_sync") >= 3


def test_migration_marker_directory_sync_failure_blocks_before_egress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner()

    def fail_directory_sync(_path: Path) -> None:
        raise RehearsalBlocked("isolated_database_migrations", "S6_MIGRATION_DIRECTORY_SYNC_FAILED")

    monkeypatch.setattr(rehearsal, "_fsync_directory", fail_directory_sync)
    with pytest.raises(RehearsalBlocked, match="S6_MIGRATION_DIRECTORY_SYNC_FAILED"):
        run_release_rehearsal(config, runner=runner)
    assert "isolated_database_migrations" not in runner.labels
    assert "provider_probe" not in runner.labels


def test_runtime_preflight_failure_keeps_migration_unknown_marker(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner(fail_label="preflight_database")
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=runner)
    assert (config.output_dir / "migration-in-progress.json").is_file()
    assert "provider_probe" not in runner.labels

    resume_runner = FakeRunner()
    with pytest.raises(RehearsalBlocked, match="S6_MIGRATION_STAGE_OUTCOME_UNKNOWN"):
        run_release_rehearsal(replace(config, resume=True), runner=resume_runner)
    assert "isolated_database_migrations" not in resume_runner.labels
    assert "provider_probe" not in resume_runner.labels


@pytest.mark.parametrize(
    "replacement",
    [
        "DATABASE_URL=postgresql://user:not-a-real-secret@old-db/old_rehearsal",
        "DATABASE_URL=postgresql://user:not-a-real-secret@"
        "agom-s6-postgres-abcdefghij/agom_release_rehearsal_abcdefghij?host=wrong-db",
        "MIGRATOR_DATABASE_URL=postgresql://migrator:not-a-real-secret@"
        "agom-s6-postgres-abcdefghij/agom_release_rehearsal_abcdefghij#wrong-db",
        "MIGRATOR_DATABASE_URL=postgresql://migrator:not-a-real-secret@"
        "agom-s6-postgres-abcdefghij:5433/agom_release_rehearsal_abcdefghij",
    ],
)
def test_database_endpoint_mismatch_blocks_before_any_runner_command(
    tmp_path: Path, replacement: str
) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    source = config.isolated_postgres_env_file.read_text(encoding="utf-8")
    key = replacement.partition("=")[0]
    lines = [line for line in source.splitlines() if not line.startswith(f"{key}=")]
    lines.append(replacement)
    config.isolated_postgres_env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    runner = FakeRunner()
    with pytest.raises(RehearsalBlocked):
        run_release_rehearsal(config, runner=runner)
    assert runner.labels == []


def test_database_url_default_and_explicit_5432_are_same_endpoint(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    raw = config.isolated_postgres_env_file.read_bytes()
    raw = raw.replace(
        b"DATABASE_URL=postgresql://user:not-a-real-secret@" b"agom-s6-postgres-abcdefghij/",
        b"DATABASE_URL=postgresql://user:not-a-real-secret@" b"agom-s6-postgres-abcdefghij:5432/",
    )
    rehearsal._validate_isolated_environment_identity(config, raw)


def test_isolated_resource_attempt_suffix_must_match(tmp_path: Path) -> None:
    config = replace(
        _config(tmp_path, root=_fake_checkout(tmp_path)),
        isolated_redis_container="agom-s6-redis-other-attempt",
    )
    runner = FakeRunner()
    with pytest.raises(RehearsalBlocked, match="S6_ISOLATED_RESOURCE_IDENTITY_MISMATCH"):
        run_release_rehearsal(config, runner=runner)
    assert runner.labels == []


def test_isolated_network_attempt_suffix_must_match(tmp_path: Path) -> None:
    config = replace(
        _config(tmp_path, root=_fake_checkout(tmp_path)),
        docker_network="agom-s6-network-other-attempt",
    )
    runner = FakeRunner()
    with pytest.raises(RehearsalBlocked, match="S6_ISOLATED_RESOURCE_IDENTITY_MISMATCH"):
        run_release_rehearsal(config, runner=runner)
    assert runner.labels == []


def test_parity_mount_uses_startup_copy_after_external_snapshot_changes(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    startup_bytes = config.provider_settings_json.read_bytes()
    runner = FakeRunner(mutate_settings_on_build=config.provider_settings_json)

    run_release_rehearsal(config, runner=runner)

    parity_command = next(
        item for item in runner.commands if item.label == "production_policy_parity"
    )
    mounted_snapshot = runner._provider_settings_path(parity_command.argv)
    assert mounted_snapshot == config.output_dir / "inputs" / "provider-settings.json"
    assert mounted_snapshot.read_bytes() == startup_bytes
    assert config.provider_settings_json.read_bytes() != startup_bytes
    expected_raw = parity_command.argv[
        parity_command.argv.index("--expected-provider-settings-raw-file-sha256") + 1
    ]
    assert expected_raw == hashlib.sha256(startup_bytes).hexdigest()


def test_stage_env_files_use_private_startup_snapshots_after_source_changes(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    startup_bytes = config.provider_env_file.read_bytes()
    runner = FakeRunner(mutate_env_on_build=config.provider_env_file)

    run_release_rehearsal(config, runner=runner)

    command = next(item for item in runner.commands if item.label == "provider_probe")
    env_files = [
        Path(command.argv[index + 1])
        for index, value in enumerate(command.argv)
        if value == "--env-file"
    ]
    frozen = config.output_dir / "inputs" / "provider.env"
    assert env_files[0] == frozen
    assert frozen.read_bytes() == startup_bytes
    assert frozen.stat().st_mode & 0o222 == 0
    assert config.provider_env_file.read_bytes() != startup_bytes


def test_capacity_measurement_isolated_before_remaining_parallel_group(tmp_path: Path) -> None:
    """Capacity runs alone while the three compatible stages still overlap."""
    barrier = threading.Barrier(3)
    capacity_started = threading.Event()
    capacity_finished = threading.Event()
    capacity_overlap = threading.Event()

    class BarrierRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "full_universe_capacity":
                capacity_started.set()
                capacity_finished.wait(timeout=0.2)
                result = super().run(command)
                capacity_finished.set()
                return result
            if command.label in {
                "response_replay",
                "production_policy_parity",
                "isolated_postgresql_write",
            }:
                if capacity_started.is_set() and not capacity_finished.is_set():
                    capacity_overlap.set()
                barrier.wait(timeout=30)
            return super().run(command)

    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = BarrierRunner()

    receipt_path = run_release_rehearsal(config, runner=runner)

    assert verify_evidence_handoff_receipt(receipt_path)["candidate_sha"] == CANDIDATE_SHA
    assert capacity_started.is_set()
    assert capacity_finished.is_set()
    assert not capacity_overlap.is_set()


def test_parallel_group_failure_records_only_completed_prefix(tmp_path: Path) -> None:
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    runner = FakeRunner(fail_label="full_universe_capacity")

    with pytest.raises(RehearsalBlocked) as exc_info:
        run_release_rehearsal(config, runner=runner)

    assert exc_info.value.stage == "full_universe_capacity"
    assert exc_info.value.code == "S6_STAGE_COMMAND_FAILED"
    # All four group members started; the failure never cancels siblings.
    for label in (
        "response_replay",
        "full_universe_capacity",
        "production_policy_parity",
        "isolated_postgresql_write",
    ):
        assert label in runner.labels
    records = json.loads((config.output_dir / "checkpoint.json").read_text(encoding="utf-8"))[
        "stages"
    ]
    assert "response_replay" in records
    assert "full_universe_capacity" not in records
    assert "production_policy_parity" not in records
    assert "isolated_postgresql_write" not in records
    assert not (config.output_dir / "s6-handoff-receipt.json").exists()

    resumed = FakeRunner()
    receipt = run_release_rehearsal(replace(config, resume=True), runner=resumed)
    assert verify_evidence_handoff_receipt(receipt)["candidate_sha"] == CANDIDATE_SHA
    assert "response_replay" not in resumed.labels


def test_output_inside_checkout_is_rejected_before_build(tmp_path: Path) -> None:
    runner = FakeRunner()
    root = Path(__file__).resolve().parents[2]
    config = _config(tmp_path, root=root)
    config = replace(config, output_dir=root / "output" / f"s6-test-{tmp_path.name}")

    with pytest.raises(RehearsalBlocked, match="S6_INPUT_OR_ARTIFACT_INVALID"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels


def test_failed_provider_stage_stops_before_replay_and_never_emits_receipt(
    tmp_path: Path,
) -> None:
    runner = FakeRunner(fail_label="provider_probe")
    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    with pytest.raises(RehearsalBlocked, match="S6_STAGE_COMMAND_FAILED"):
        run_release_rehearsal(config, runner=runner)

    assert "provider_probe" in runner.labels
    assert "response_replay" not in runner.labels
    assert "full_universe_capacity" not in runner.labels
    assert not (config.output_dir / "s6-handoff-receipt.json").exists()
    status = json.loads((config.output_dir / "run-status.json").read_text(encoding="utf-8"))
    assert status["outcome"] == "blocked"
    assert status["current_stage"] == "provider_probe"
    assert status["error_code"] == "S6_STAGE_COMMAND_FAILED"


@pytest.mark.parametrize(
    "stable_code",
    [
        "REHEARSAL_BUILD_DISK_HEADROOM_INSUFFICIENT",
        "REHEARSAL_BUILD_DISK_HEADROOM_UNAVAILABLE",
    ],
)
def test_failed_build_only_preserves_remote_disk_headroom_rehearsal_code(
    tmp_path: Path, stable_code: str
) -> None:

    class BuildHeadroomFailureRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "build_only":
                return CommandResult(
                    returncode=1,
                    stderr=(
                        "[ERROR] Remote build failed. Exit=1. "
                        f"Stderr=[ERROR] {stable_code}: only 8 GiB available"
                    ),
                )
            return super().run(command)

    runner = BuildHeadroomFailureRunner()
    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    with pytest.raises(RehearsalBlocked) as exc_info:
        run_release_rehearsal(config, runner=runner)

    assert exc_info.value.stage == "build_only"
    assert exc_info.value.code == stable_code
    assert "docker_load" not in runner.labels
    status = json.loads((config.output_dir / "run-status.json").read_text(encoding="utf-8"))
    assert status["outcome"] == "blocked"
    assert status["current_stage"] == "build_only"
    assert status["error_code"] == stable_code


@pytest.mark.parametrize(
    "stderr",
    [
        "[ERROR] REHEARSAL_BUILD_TAG_ALREADY_ACTIVE: build tag is in use",
        (
            "[ERROR] REHEARSAL_BUILD_DISK_HEADROOM_INSUFFICIENT: low space\n"
            "[ERROR] REHEARSAL_BUILD_DISK_HEADROOM_UNAVAILABLE: df failed"
        ),
    ],
)
def test_failed_build_only_rejects_nonunique_or_non_headroom_error_codes(
    tmp_path: Path, stderr: str
) -> None:
    class BuildFailureRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            if command.label == "build_only":
                return CommandResult(returncode=1, stderr=stderr)
            return super().run(command)

    runner = BuildFailureRunner()

    with pytest.raises(RehearsalBlocked) as exc_info:
        run_release_rehearsal(_config(tmp_path, root=_fake_checkout(tmp_path)), runner=runner)

    assert exc_info.value.stage == "build_only"
    assert exc_info.value.code == "S6_STAGE_COMMAND_FAILED"


def test_preoccupied_ci_evidence_directory_fails_closed_without_overwrite(
    tmp_path: Path,
) -> None:
    sentinel_contents = "operator-owned-evidence"

    class PreoccupyingRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            result = super().run(command)
            if command.label == "isolated_postgresql_write" and result.returncode == 0:
                assert command.artifact_dir is not None
                ci_dir = command.artifact_dir.parent / "github-ci-evidence"
                ci_dir.mkdir()
                (ci_dir / "sentinel.txt").write_text(
                    sentinel_contents,
                    encoding="utf-8",
                )
            return result

    runner = PreoccupyingRunner()
    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    with pytest.raises(RehearsalBlocked, match="REHEARSAL_OUTPUT_DIRECTORY_EXISTS"):
        run_release_rehearsal(config, runner=runner)

    ci_dir = config.output_dir / "github-ci-evidence"
    assert (ci_dir / "sentinel.txt").read_text(encoding="utf-8") == sentinel_contents
    assert not (ci_dir / "candidate-regression-evidence.json").exists()
    assert "github_ci_evidence" in runner.labels
    assert "bundle_build" not in runner.labels
    assert not (config.output_dir / "s6-handoff-receipt.json").exists()


def test_ci_evidence_is_group_readable_before_financial_container(
    tmp_path: Path,
) -> None:
    class RestrictiveCiRunner(FakeRunner):
        observed_container_input = False

        def run(self, command: Command) -> CommandResult:
            if command.label == "akshare_financial_slice":
                ci_dir = self._mounted_path(command.argv, target="/run/agom/ci")
                directory_mode = stat.S_IMODE(ci_dir.stat().st_mode)
                expected_directory_mode = 0o550 if os.name == "posix" else 0o555
                expected_file_mode = 0o440 if os.name == "posix" else 0o444
                assert directory_mode == expected_directory_mode
                for path in ci_dir.iterdir():
                    assert stat.S_IMODE(path.stat().st_mode) == expected_file_mode
                    if os.name == "posix":
                        assert path.stat().st_gid == os.getgid()
                    path.read_bytes()
                self.observed_container_input = True
            result = super().run(command)
            if command.label == "github_ci_evidence" and result.returncode == 0:
                assert command.artifact_dir is not None
                command.artifact_dir.chmod(0o700)
                for path in command.artifact_dir.iterdir():
                    path.chmod(0o600)
            return result

    runner = RestrictiveCiRunner()
    run_release_rehearsal(_config(tmp_path, root=_fake_checkout(tmp_path)), runner=runner)

    assert runner.observed_container_input is True


def test_container_input_tree_rejects_nested_symlink(tmp_path: Path) -> None:
    root = tmp_path / "ci"
    root.mkdir()
    (root / "report.json").write_text("{}", encoding="utf-8")
    target = tmp_path / "outside.xml"
    target.write_text("<testsuites />", encoding="utf-8")
    link = root / "contracts.xml"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("file symlinks are unavailable")

    with pytest.raises(RehearsalBlocked, match="S6_CONTAINER_INPUT_TREE_INVALID"):
        seal_container_input_tree(
            root,
            os.getgid() if os.name == "posix" else 0,
            RehearsalBlocked,
        )


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and mode injection only")
def test_container_input_tree_recheck_rejects_mode_drift(tmp_path: Path) -> None:
    root = tmp_path / "ci"
    root.mkdir()
    report = root / "report.json"
    report.write_text("{}", encoding="utf-8")
    gid = os.getgid()
    seal_container_input_tree(root, gid, RehearsalBlocked)
    report.chmod(0o640)

    with pytest.raises(RehearsalBlocked, match="S6_CONTAINER_INPUT_PERMISSIONS_FAILED"):
        verify_container_input_tree(root, gid, RehearsalBlocked)


@pytest.mark.skipif(os.name != "posix", reason="POSIX stage mode contract")
def test_failed_container_stage_seals_directory(tmp_path: Path) -> None:
    destination = tmp_path / "stage"
    destination.mkdir()
    gid = os.getgid() if hasattr(os, "getgid") else 1000

    with pytest.raises(RehearsalBlocked, match="S6_STAGE_COMMAND_FAILED"):
        _invoke_container_stage(
            FakeRunner(fail_label="stage"),
            argv=("candidate",),
            root=tmp_path,
            label="stage",
            timeout=1,
            env={},
            artifact_dir=destination,
            container_gid=gid,
        )

    assert stat.S_IMODE(destination.stat().st_mode) == 0o750


@pytest.mark.skipif(os.name != "posix", reason="POSIX group ownership contract")
def test_container_stage_prepares_and_seals_declared_output_subdirectory(
    tmp_path: Path,
) -> None:
    """A host-created output directory is group-writable only while its stage runs."""

    destination = tmp_path / "stage"
    output = destination / "output"
    output.mkdir(parents=True)
    gid = os.getgid()

    class InspectingRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            metadata = output.stat()
            assert metadata.st_gid == gid
            assert stat.S_IMODE(metadata.st_mode) == 0o2770
            (output / "stage-report.json").write_text("{}", encoding="utf-8")
            return CommandResult(returncode=0)

    result = _invoke_container_stage(
        InspectingRunner(),
        argv=("candidate",),
        root=tmp_path,
        label="financial_scope_capacity",
        timeout=1,
        env={},
        artifact_dir=destination,
        container_gid=gid,
        writable_subdirectories=("output",),
    )

    assert result.returncode == 0
    assert (output / "stage-report.json").is_file()
    assert output.stat().st_gid == gid
    assert stat.S_IMODE(output.stat().st_mode) == 0o750
    assert stat.S_IMODE(destination.stat().st_mode) == 0o750


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory descriptors required")
def test_container_stage_writable_output_supports_non_root_container_user(
    tmp_path: Path,
) -> None:
    """Exercise a precreated host output directory as a non-root container identity."""

    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    base = (
        Path(tempfile.mkdtemp(prefix="s6-nonroot-output-", dir=tempfile.gettempdir()))
        if is_root
        else tmp_path
    )
    if is_root:
        base.chmod(0o755)
    destination = base / "stage"
    output = destination / "output"
    output.mkdir(parents=True)
    container_uid = 65534 if is_root else os.geteuid()
    container_gid = 65534 if is_root else os.getgid()

    class NonRootWriter:
        def run(self, command: Command) -> CommandResult:
            assert command.artifact_dir == destination
            metadata = output.stat()
            assert metadata.st_gid == container_gid
            assert stat.S_IMODE(metadata.st_mode) == 0o2770

            def drop_privileges() -> None:
                os.setgroups([])
                os.setgid(container_gid)
                os.setuid(container_uid)

            target = output / "container-owned-report.json"
            process = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('{}')",
                    str(target),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
                preexec_fn=drop_privileges if is_root else None,
            )
            return CommandResult(
                returncode=process.returncode,
                stdout=process.stdout,
                stderr=process.stderr,
            )

    try:
        result = _invoke_container_stage(
            NonRootWriter(),
            argv=("candidate",),
            root=base,
            label="financial_scope_capacity",
            timeout=1,
            env={},
            artifact_dir=destination,
            container_gid=container_gid,
            writable_subdirectories=("output",),
        )
        assert result.returncode == 0
        assert (output / "container-owned-report.json").is_file()
        assert stat.S_IMODE(output.stat().st_mode) == 0o750
    finally:
        if is_root:
            shutil.rmtree(base)


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership failure injection")
def test_container_stage_rejects_unwritable_output_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ownership setup failure blocks before a container can touch stage output."""

    destination = tmp_path / "stage"
    output = destination / "output"
    output.mkdir(parents=True)
    output_identity = (output.stat().st_dev, output.stat().st_ino)
    original_fchown = os.fchown
    runner = FakeRunner()

    def deny_output_chown(descriptor: int, uid: int, gid: int) -> None:
        metadata = os.fstat(descriptor)
        if (metadata.st_dev, metadata.st_ino) == output_identity:
            raise PermissionError("sensitive ownership diagnostic")
        original_fchown(descriptor, uid, gid)

    monkeypatch.setattr(rehearsal.os, "fchown", deny_output_chown)
    gid = os.getgid()

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke_container_stage(
            runner,
            argv=("candidate",),
            root=tmp_path,
            label="financial_scope_capacity",
            timeout=1,
            env={},
            artifact_dir=destination,
            container_gid=gid,
            writable_subdirectories=("output",),
        )

    assert exc_info.value.code == "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED"
    assert not runner.commands
    assert stat.S_IMODE(destination.stat().st_mode) == 0o750


@pytest.mark.skipif(os.name != "posix", reason="POSIX descriptor sealing contract")
def test_container_stage_seals_original_output_after_path_replacement(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "stage"
    output = destination / "output"
    output.mkdir(parents=True)
    original_identity = (output.stat().st_dev, output.stat().st_ino)
    moved = destination / "moved-output"

    class ReplacingRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            assert stat.S_IMODE(destination.stat().st_mode) == 0o2750
            output.rename(moved)
            output.mkdir()
            return CommandResult(returncode=0)

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke_container_stage(
            ReplacingRunner(),
            argv=("candidate",),
            root=tmp_path,
            label="financial_scope_capacity",
            timeout=1,
            env={},
            artifact_dir=destination,
            container_gid=os.getgid(),
            writable_subdirectories=("output",),
        )

    assert exc_info.value.code == "S6_ARTIFACT_DIRECTORY_CHANGED"
    assert (moved.stat().st_dev, moved.stat().st_ino) == original_identity
    assert stat.S_IMODE(moved.stat().st_mode) == 0o750
    assert stat.S_IMODE(destination.stat().st_mode) == 0o750


@pytest.mark.skipif(os.name != "posix", reason="POSIX partial ownership rollback")
def test_container_stage_seals_output_when_prepare_chmod_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "stage"
    output = destination / "output"
    output.mkdir(parents=True)
    output_identity = (output.stat().st_dev, output.stat().st_ino)
    original_fchmod = os.fchmod
    runner = FakeRunner()

    def fail_output_writable_mode(descriptor: int, mode: int) -> None:
        metadata = os.fstat(descriptor)
        if (metadata.st_dev, metadata.st_ino) == output_identity and mode == 0o2770:
            raise PermissionError("sensitive chmod diagnostic")
        original_fchmod(descriptor, mode)

    monkeypatch.setattr(rehearsal.os, "fchmod", fail_output_writable_mode)

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke_container_stage(
            runner,
            argv=("candidate",),
            root=tmp_path,
            label="financial_scope_capacity",
            timeout=1,
            env={},
            artifact_dir=destination,
            container_gid=os.getgid(),
            writable_subdirectories=("output",),
        )

    assert exc_info.value.code == "S6_ARTIFACT_DIRECTORY_OWNERSHIP_FAILED"
    assert not runner.commands
    assert stat.S_IMODE(output.stat().st_mode) == 0o750
    assert stat.S_IMODE(destination.stat().st_mode) == 0o750


def test_container_stage_rejects_symlinked_declared_output(tmp_path: Path) -> None:
    destination = tmp_path / "stage"
    destination.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    output = destination / "output"
    try:
        output.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    runner = FakeRunner()

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke_container_stage(
            runner,
            argv=("candidate",),
            root=tmp_path,
            label="financial_scope_capacity",
            timeout=1,
            env={},
            artifact_dir=destination,
            container_gid=os.getgid() if hasattr(os, "getgid") else 1000,
            writable_subdirectories=("output",),
        )

    assert exc_info.value.code == "S6_ARTIFACT_DIRECTORY_INVALID"
    assert not runner.commands


@pytest.mark.parametrize(
    "stable_code",
    [
        "REHEARSAL_WRITE_CATALOG_UNAVAILABLE",
        "REHEARSAL_WRITE_SCOPE_VENDOR_INVALID",
        "REHEARSAL_WRITE_SCOPE_TRANSACTION_ACTIVE",
        "REHEARSAL_WRITE_SCOPE_OPT_IN_MISSING",
        "REHEARSAL_WRITE_SCOPE_DATABASE_NAME_INVALID",
        "REHEARSAL_WRITE_SCOPE_DATABASE_NAME_MISMATCH",
        "REHEARSAL_WRITE_SCOPE_HOST_CONFIG_MISMATCH",
        "REHEARSAL_WRITE_SCOPE_HOST_NOT_EPHEMERAL",
        "REHEARSAL_WRITE_SCOPE_HOST_UNRESOLVED",
        "REHEARSAL_WRITE_SCOPE_CONNECTED_DATABASE_MISMATCH",
        "REHEARSAL_WRITE_SCOPE_CONNECTED_PORT_MISMATCH",
        "REHEARSAL_WRITE_SCOPE_CONNECTED_ADDRESS_MISMATCH",
    ],
)
def test_failed_container_stage_preserves_one_stable_rehearsal_code(
    tmp_path: Path,
    stable_code: str,
) -> None:
    class StableFailureRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            return CommandResult(
                returncode=1,
                stderr=("sensitive diagnostic omitted\n" f"CommandError: {stable_code}"),
            )

    destination = tmp_path / "stage"
    destination.mkdir()
    gid = os.getgid() if hasattr(os, "getgid") else 1000

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke_container_stage(
            StableFailureRunner(),
            argv=("candidate",),
            root=tmp_path,
            label="stage",
            timeout=1,
            env={},
            artifact_dir=destination,
            container_gid=gid,
        )

    assert exc_info.value.code == stable_code


def test_failed_stage_preserves_exact_validator_json_code(tmp_path: Path) -> None:
    stable_code = "REHEARSAL_PROVIDER_IDENTITY_INVALID"

    class ValidatorFailureRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            return CommandResult(
                returncode=1,
                stdout=json.dumps({"outcome": "blocked", "code": stable_code}),
            )

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke(
            ValidatorFailureRunner(),
            argv=("validator",),
            root=tmp_path,
            label="release_validator",
            timeout=1,
        )

    assert exc_info.value.code == stable_code


@pytest.mark.parametrize(
    ("stable_code", "expected"),
    [
        (
            "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_BINDING_INVALID",
            "REHEARSAL_FINANCIAL_SCOPE_AUTHORIZATION_BINDING_INVALID",
        ),
        ("REHEARSAL_UNRELATED_SECRET_CODE", "S6_STAGE_COMMAND_FAILED"),
    ],
)
def test_financial_scope_authorization_only_exposes_allowlisted_codes(
    tmp_path: Path,
    stable_code: str,
    expected: str,
) -> None:
    class AuthorizationFailureRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            return CommandResult(
                returncode=1,
                stderr=f"CommandError: {stable_code}",
            )

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke(
            AuthorizationFailureRunner(),
            argv=("authorize",),
            root=tmp_path,
            label="financial_scope_authorization",
            timeout=1,
        )

    assert exc_info.value.code == expected


def test_failed_capacity_stage_extracts_machine_code_alongside_diagnostics(
    tmp_path: Path,
) -> None:
    stable_code = "REHEARSAL_CAPACITY_QUOTE_SCOPE_INCOMPLETE"

    class CapacityFailureRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            return CommandResult(
                returncode=1,
                stdout=json.dumps({"outcome": "blocked", "code": stable_code}),
                stderr='CommandError: quote scope incomplete {"missing": ["600000.SH"]}',
            )

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke(
            CapacityFailureRunner(),
            argv=("capacity",),
            root=tmp_path,
            label="full_universe_capacity",
            timeout=1,
        )

    assert exc_info.value.code == stable_code


@pytest.mark.parametrize(
    "stderr",
    [
        "provider mentioned REHEARSAL_WRITE_CATALOG_UNAVAILABLE in a diagnostic",
        (
            "CommandError: REHEARSAL_WRITE_CATALOG_UNAVAILABLE\n"
            "CommandError: REHEARSAL_WRITE_SCOPE_INVALID"
        ),
        json.dumps(
            {
                "outcome": "blocked",
                "code": "REHEARSAL_PROVIDER_IDENTITY_INVALID",
                "detail": "untrusted diagnostic",
            }
        ),
    ],
)
def test_failed_container_stage_rejects_ambiguous_or_unanchored_codes(
    tmp_path: Path,
    stderr: str,
) -> None:
    class UnsafeFailureRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            return CommandResult(returncode=1, stderr=stderr)

    destination = tmp_path / "stage"
    destination.mkdir()
    gid = os.getgid() if hasattr(os, "getgid") else 1000

    with pytest.raises(RehearsalBlocked) as exc_info:
        _invoke_container_stage(
            UnsafeFailureRunner(),
            argv=("candidate",),
            root=tmp_path,
            label="stage",
            timeout=1,
            env={},
            artifact_dir=destination,
            container_gid=gid,
        )

    assert exc_info.value.code == "S6_STAGE_COMMAND_FAILED"


def test_container_stage_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    gid = os.getgid() if hasattr(os, "getgid") else 1000
    with pytest.raises(RehearsalBlocked, match="S6_ARTIFACT_DIRECTORY_INVALID"):
        _invoke_container_stage(
            FakeRunner(),
            argv=("candidate",),
            root=tmp_path,
            label="stage",
            timeout=1,
            env={},
            artifact_dir=link,
            container_gid=gid,
        )


def test_container_stage_rejects_inode_replacement(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    gid = os.getgid() if hasattr(os, "getgid") else 1000

    class ReplacingRunner(FakeRunner):
        def run(self, command: Command) -> CommandResult:
            shutil.rmtree(target)
            target.mkdir()
            return CommandResult(returncode=0)

    with pytest.raises(RehearsalBlocked, match="S6_ARTIFACT_DIRECTORY_CHANGED"):
        _invoke_container_stage(
            ReplacingRunner(),
            argv=("candidate",),
            root=tmp_path,
            label="stage",
            timeout=1,
            env={},
            artifact_dir=target,
            container_gid=gid,
        )


def test_identity_mismatch_stops_before_later_business_stages(tmp_path: Path) -> None:
    runner = FakeRunner(wrong_identity_label="full_universe_capacity")
    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    with pytest.raises(RehearsalBlocked, match="S6_STAGE_IDENTITY_MISMATCH"):
        run_release_rehearsal(config, runner=runner)

    assert "full_universe_capacity" in runner.labels
    assert "github_ci_evidence" not in runner.labels
    assert "bundle_build" not in runner.labels
    assert not (config.output_dir / "s6-handoff-receipt.json").exists()
    # Only the ordered prefix before the failing group member is recorded.
    records = json.loads((config.output_dir / "checkpoint.json").read_text(encoding="utf-8"))[
        "stages"
    ]
    assert "response_replay" in records
    assert "full_universe_capacity" not in records
    assert "production_policy_parity" not in records
    assert "isolated_postgresql_write" not in records


def test_dirty_worktree_fails_before_build_or_remote_command(tmp_path: Path) -> None:
    runner = FakeRunner(dirty_worktree=True)
    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    with pytest.raises(RehearsalBlocked, match="S6_WORKTREE_DIRTY"):
        run_release_rehearsal(config, runner=runner)

    assert "build_only" not in runner.labels
    assert not config.output_dir.exists()


def test_bundle_change_during_validation_blocks_evidence_handoff(
    tmp_path: Path,
) -> None:
    runner = FakeRunner(mutate_bundle_on_validation=True)
    config = _config(tmp_path, root=_fake_checkout(tmp_path))

    with pytest.raises(RehearsalBlocked, match="S6_BUNDLE_CHANGED_AFTER_VALIDATION"):
        run_release_rehearsal(config, runner=runner)

    assert "release_validator" in runner.labels
    assert not (config.output_dir / "s6-handoff-receipt.json").exists()


def test_bundle_digest_and_evidence_handoff_detect_post_validation_mutation(
    tmp_path: Path,
) -> None:
    runner = FakeRunner()
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    receipt_path = run_release_rehearsal(config, runner=runner)
    receipt = verify_evidence_handoff_receipt(receipt_path)
    bundle_dir = Path(cast(str, receipt["bundle_dir"]))
    original_digest = bundle_tree_digest(bundle_dir)
    nested_report = bundle_dir / "real_response_unit_replay" / "real-response-unit-replay.json"
    nested_report.chmod(0o644)
    nested_report.write_bytes(nested_report.read_bytes() + b" ")

    assert bundle_tree_digest(bundle_dir) != original_digest
    with pytest.raises(RehearsalBlocked, match="S6_HANDOFF_RECEIPT_MISMATCH"):
        verify_evidence_handoff_receipt(receipt_path)


def test_forged_validator_owned_receipt_is_rejected(tmp_path: Path) -> None:
    runner = FakeRunner()
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    receipt_path = run_release_rehearsal(config, runner=runner)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt_path.chmod(0o644)
    receipt.update(
        {
            "schema": "release.rehearsal-deployment-receipt.v1",
            "issuer": "release_rehearsal_validator",
            "receipt_status": "validated",
            "deployable": True,
        }
    )
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    with pytest.raises(RehearsalBlocked, match="S6_HANDOFF_RECEIPT_MISMATCH"):
        verify_evidence_handoff_receipt(receipt_path)


def test_handoff_rejects_each_identity_field_that_differs_from_manifest(
    tmp_path: Path,
) -> None:
    runner = FakeRunner()
    config = _config(tmp_path, root=_fake_checkout(tmp_path))
    receipt_path = run_release_rehearsal(config, runner=runner)
    original = json.loads(receipt_path.read_text(encoding="utf-8"))
    identity_fields = (
        "candidate_sha",
        "candidate_image_id",
        "release_tag",
        "image_tag",
        "target_trade_date",
        "universe_sha256",
        "provider_identities_sha256",
        "provider_settings_raw_file_sha256",
        "provider_settings_canonical_payload_sha256",
    )

    for field in identity_fields:
        forged = dict(original)
        forged[field] = "mismatch"
        receipt_path.chmod(0o644)
        receipt_path.write_text(json.dumps(forged), encoding="utf-8")
        with pytest.raises(RehearsalBlocked, match="S6_HANDOFF_RECEIPT_MISMATCH"):
            verify_evidence_handoff_receipt(receipt_path)

    receipt_path.chmod(0o644)
    receipt_path.write_text(json.dumps(original), encoding="utf-8")
    assert verify_evidence_handoff_receipt(receipt_path)["candidate_sha"] == CANDIDATE_SHA
