"""Approve, execute or independently reopen the one reviewed native financial batch."""

from __future__ import annotations

import json
from datetime import datetime
from getpass import getpass
from pathlib import Path
from uuid import UUID

from django.contrib.auth import authenticate
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connection

from apps.data_center.composition import preflight_financial_capacity_isolation
from apps.data_center.infrastructure.financial_first_batch_authority import (
    approve_first_batch,
    first_batch_binding,
)
from apps.data_center.infrastructure.financial_first_batch_runtime import FirstFinancialBatch
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.financial_scope_capacity_import_runtime import (
    _require_production_database,
)
from core.exceptions import DataFetchError, DataValidationError


class Command(BaseCommand):
    """One Owner approves the exact scope. Each separate database spends at most twenty attempts."""

    help = "Approve, execute or verify the first ten securities in the connected PostgreSQL environment."

    def add_arguments(self, parser: CommandParser) -> None:
        """Take the real image, approved file and environment-specific prerequisites."""
        parser.add_argument("action", choices=("approve", "run", "verify"))
        parser.add_argument("--environment", choices=("isolated", "production"), required=True)
        parser.add_argument("--candidate-sha", required=True)
        parser.add_argument("--expected-database-name")
        parser.add_argument("--expected-database-host")
        parser.add_argument("--inputs", type=Path)
        parser.add_argument("--sha256")
        parser.add_argument("--owner")
        parser.add_argument("--reason")
        parser.add_argument("--expires-at", type=datetime.fromisoformat)
        parser.add_argument("--isolated-receipt", type=Path)
        parser.add_argument("--isolated-receipt-sha256")
        parser.add_argument("--release-bundle", "--s6-bundle", dest="s6_bundle", type=Path)
        parser.add_argument(
            "--release-manifest-sha256", "--s6-manifest-sha256", dest="s6_manifest_sha256"
        )
        sources = parser.add_mutually_exclusive_group()
        sources.add_argument(
            "--recover-from",
            type=UUID,
            help="Original failed first-batch run in the same isolated database.",
        )
        sources.add_argument(
            "--replay-reviewed-from",
            type=UUID,
            help="Prior isolated issuer review or reviewed writer, restored with its original acquisitions. A completed source requires its sealed isolated receipt at approval.",
        )
        parser.add_argument(
            "--previous-inputs",
            type=Path,
            help="Signed index of the specified source run, supplied when approving a reviewed replay.",
        )
        parser.add_argument(
            "--production-attempt",
            type=int,
            default=1,
            help="Owner-approved production attempt; a later attempt supersedes a terminally failed one.",
        )

    def handle(self, *args: object, **options: object) -> str:
        """Return actual observed counters, with standalone verification for isolated writes."""
        action = options["action"]
        environment = str(options["environment"])
        candidate = str(options["candidate_sha"])
        reviewed = options.get("replay_reviewed_from") is not None
        source = options.get("replay_reviewed_from") if reviewed else options.get("recover_from")
        previous = options.get("previous_inputs")
        attempt = options.get("production_attempt", 1)
        if type(attempt) is not int or attempt < 1:
            raise CommandError("The production attempt must be a positive integer.")
        if attempt != 1 and (environment != "production" or source is not None):
            raise CommandError(
                "A later first-ten attempt is a fresh production run without retained sources."
            )
        if previous is not None and (not reviewed or action != "approve"):
            raise CommandError("The original signed index is accepted at reviewed replay approval.")
        if source is not None and (not isinstance(source, UUID) or environment != "isolated"):
            raise CommandError(
                "Retained first-pair recovery is restricted to the original isolated database."
            )
        try:
            if action == "verify":
                if environment != "isolated" or connection.in_atomic_block:
                    raise CommandError(
                        "Independent trial verification requires a separate isolated session."
                    )
                connection.close()
            attestation = ""
            if environment == "isolated":
                attestation = preflight_financial_capacity_isolation(
                    candidate_sha=candidate,
                    expected_database_name=str(options.get("expected_database_name") or ""),
                    expected_database_host=str(options.get("expected_database_host") or ""),
                )
            else:
                _require_production_database()
            binding = first_batch_binding(environment, candidate, attestation)
            if action == "approve":
                path = options["inputs"]
                expires = options["expires_at"]
                owner = options["owner"]
                reason = options["reason"]
                if (
                    not isinstance(path, Path)
                    or not path.is_absolute()
                    or not isinstance(expires, datetime)
                    or type(owner) is not str
                    or not owner
                    or not isinstance(reason, str)
                    or not reason.strip()
                ):
                    raise CommandError(
                        "Approval requires the original absolute index, digest, owner, reason and expiry."
                    )
                inputs = NativeBatchInputs.load(
                    path, str(options["sha256"]), allow_pending_import=True
                )
                user = authenticate(
                    request=None, username=owner, password=getpass("Owner password: ")
                )
                if (
                    user is None
                    or not user.is_active
                    or not user.is_superuser
                    or user.get_username() != owner
                    or user.pk is None
                ):
                    raise CommandError("The named active financial Owner must authenticate.")
                trial = options["isolated_receipt"]
                trial_sha256 = options["isolated_receipt_sha256"]
                bundle = options["s6_bundle"]
                release_hash = options["s6_manifest_sha256"]
                digest = approve_first_batch(
                    path=path,
                    inputs=inputs,
                    binding=binding,
                    authenticated_owner_id=user.pk,
                    owner_name=owner,
                    reason=reason,
                    expires_at=expires,
                    trial_path=trial if isinstance(trial, Path) else None,
                    trial_sha256=trial_sha256 if isinstance(trial_sha256, str) else None,
                    release_bundle=bundle if isinstance(bundle, Path) else None,
                    release_manifest_sha256=release_hash if isinstance(release_hash, str) else None,
                    retained_source_run=source,
                    reviewed_replay=reviewed,
                    previous_inputs_path=previous if isinstance(previous, Path) else None,
                    production_attempt=attempt,
                )
                return json.dumps(
                    {"owner_event_record_sha256": digest, "scope_sha256": inputs.scope_sha256()}
                )
            if action not in {"run", "verify"}:
                raise CommandError("Unknown first financial batch action.")
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT session_user=current_user AND NOT r.rolsuper AND NOT r.rolbypassrls "
                    "AND NOT pg_has_role(current_user,c.relowner,'MEMBER') "
                    "FROM pg_roles r JOIN pg_class c ON c.oid='data_center_financial_fact'::regclass "
                    "WHERE r.rolname=current_user"
                )
                if cursor.fetchone() != (True,):
                    raise CommandError(
                        "The financial batch requires its restricted PostgreSQL business login."
                    )
            runtime = FirstFinancialBatch(
                binding,
                retained_source_run=source,
                reviewed_replay=reviewed,
                production_attempt=attempt,
            )
            if action == "verify":
                return json.dumps(runtime.trial_receipt(), ensure_ascii=False, allow_nan=False)
            result = runtime.run_batch()
            summary = {
                "run_id": result.run_id,
                "status": result.status,
                "reason": result.blocked_reason,
                "reconciled_securities": result.evidence_count,
                "stored_fields": result.stored,
                "reserved_attempts": result.reserved_provider_requests,
                "confirmed_attempts": result.observed_provider_requests,
                "observed_attempts": (
                    None
                    if "financial_capacity_actual_request_count_unknown" in result.error_codes
                    else result.observed_provider_requests
                ),
            }
            if runtime.reused:
                summary.update(
                    reused_securities=len(runtime.reused),
                    reused_fields=sum(s.evidence.stored for s in runtime.reused),
                    reconciled_securities=result.evidence_count + len(runtime.reused),
                    cumulative_confirmed_attempts=2 * len(runtime.reused)
                    + result.observed_provider_requests,
                )
            if source is not None:
                previous_attempts = 2 * result.manifest_count - result.total_provider_request_budget
                summary.update(
                    acquisition_source_run_id=str(source),
                    prior_physical_requests=previous_attempts,
                    cumulative_confirmed_attempts=previous_attempts
                    + result.observed_provider_requests,
                )
            if result.blocked_reason != "financial_native_batch_scope_complete":
                raise CommandError(json.dumps(summary))
            return json.dumps(summary)
        except (DataValidationError, DataFetchError, OSError, TypeError, ValueError) as error:
            raise CommandError(str(error)) from error
