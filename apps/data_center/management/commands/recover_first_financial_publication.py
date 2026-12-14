"""A non-acquiring approval, batch publication and independent readback command."""

from __future__ import annotations

import json
from datetime import datetime
from getpass import getpass
from pathlib import Path

from django.contrib.auth import authenticate
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connection

from apps.data_center.infrastructure.financial_date_approval import approve_date_publication
from apps.data_center.infrastructure.financial_date_publication import (
    DateRecovery,
    market_current_digest,
    open_date_recovery,
)
from apps.data_center.infrastructure.financial_date_rehearsal import verify_date_rehearsal
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from core.exceptions import DataFetchError, DataValidationError


class Command(BaseCommand):
    """Publish the original first ten once, retaining both writers and all original ledgers."""

    help = (
        "Reconcile the original 79 financial facts, then authorize or publish the date-only batch."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Expose no writer mode, provider option or caller-controlled evidence precision."""
        parser.add_argument("action", choices=("check", "approve", "publish", "readback"))
        parser.add_argument("--environment", choices=("isolated", "production"), required=True)
        parser.add_argument("--candidate-sha", required=True)
        parser.add_argument("--expected-database-name", default="")
        parser.add_argument("--expected-database-host", default="")
        parser.add_argument("--inputs", type=Path, required=True)
        parser.add_argument("--sha256", required=True)
        parser.add_argument("--reason")
        parser.add_argument("--expires-at", type=datetime.fromisoformat)
        for name in ("isolated-receipt", "rehearsal", "release-bundle"):
            parser.add_argument("--" + name, type=Path)
        for name in ("isolated-receipt", "rehearsal", "release-manifest"):
            parser.add_argument("--" + name + "-sha256")

    def handle(self, *args: object, **options: object) -> str:
        """Verify identities and preserve one complete operational receipt per invocation."""
        action = options["action"]
        path = options["inputs"]
        if not isinstance(path, Path) or not path.is_absolute() or connection.in_atomic_block:
            raise CommandError("A separate session and absolute input index are required.")
        if action not in ("check", "approve", "publish", "readback"):
            raise CommandError("Unsupported date publication action.")
        try:
            inputs = NativeBatchInputs.load(path, str(options["sha256"]), allow_pending_import=True)
            if inputs.candidate_sha != options["candidate_sha"]:
                raise CommandError("The candidate and index differ.")
            connection.close()
            target = open_date_recovery(
                environment=str(options["environment"]),
                inputs=inputs,
                expected_database_name=str(options["expected_database_name"]),
                expected_database_host=str(options["expected_database_host"]),
            )
            before = market_current_digest()
            if action in ("check", "approve"):
                target.require_unpublished()
                result = target.identity()
                if action == "approve":
                    result["approval_sha256"] = _approve(target, options)
            else:
                result = target.publish_or_read(publish=action == "publish")
            after = market_current_digest()
            if after != before:
                raise CommandError("Market current changed during date publication recovery.")
            return json.dumps(
                {**result, "current_before": before, "current_after": after},
                sort_keys=True,
                allow_nan=False,
            )
        except (DataValidationError, DataFetchError, ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc


def _approve(target: DateRecovery, options: dict[str, object]) -> str:
    expires = options["expires_at"]
    reason = options["reason"]
    if not isinstance(expires, datetime) or not isinstance(reason, str) or not reason.strip():
        raise CommandError("Date approval requires an expiry and an Owner reason.")
    trial = options["isolated_receipt"]
    trial_digest = options["isolated_receipt_sha256"]
    bundle = options["release_bundle"]
    manifest = options["release_manifest_sha256"]
    rehearsal = options["rehearsal"]
    digest = options["rehearsal_sha256"]
    if target.request.is_isolated:
        if any(
            item is not None for item in (trial, trial_digest, bundle, manifest, rehearsal, digest)
        ):
            raise CommandError("An isolated approval cannot use production release arguments.")
        trial = trial_digest = bundle = manifest = digest = None
    else:
        if (
            not isinstance(trial, Path)
            or not isinstance(bundle, Path)
            or not isinstance(rehearsal, Path)
            or not all(p.is_absolute() for p in (trial, bundle, rehearsal))
            or not isinstance(trial_digest, str)
            or not isinstance(manifest, str)
            or not isinstance(digest, str)
        ):
            raise CommandError(
                "Missing independent isolated trial, publication rehearsal or release."
            )
        digest = verify_date_rehearsal(target, rehearsal, digest, expires)
    owner = getpass("Owner: ")
    user = authenticate(request=None, username=owner, password=getpass("Owner password: "))
    if (
        user is None
        or not user.is_active
        or not user.is_superuser
        or user.get_username() != owner
        or user.pk is None
    ):
        raise CommandError("The active Owner must authenticate.")
    return approve_date_publication(
        target.request,
        authenticated_owner_id=user.pk,
        owner_name=owner,
        reason=reason,
        expires_at=expires,
        trial_path=trial,
        trial_sha256=trial_digest,
        release_bundle=bundle,
        release_manifest_sha256=manifest,
        rehearsal_sha256=digest,
    )
