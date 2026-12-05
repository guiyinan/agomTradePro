"""Verify the mounted native financial inputs and optionally activate their reviewed pin."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.data_center.infrastructure.financial_capacity_build_identity import (
    FileFinancialCapacityBuildIdentitySource,
)
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    NativeBatchInputs,
    current_native_batch_pin,
    native_batch_definitions,
)
from core.exceptions import DataValidationError
from core.integration.config_center_runtime import (
    activate_runtime_profile_patch,
    register_runtime_definitions,
)


class Command(BaseCommand):
    help = (
        "Verify a reviewed native financial batch and optionally activate its exact mounted input."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Take the original file and independent digest, with explicit activation."""
        parser.add_argument("--inputs", type=Path, required=True)
        parser.add_argument("--sha256", required=True)
        parser.add_argument("--activate", action="store_true")
        parser.add_argument("--reason")

    def handle(self, *args: object, **options: object) -> None:
        """Default to offline verification, leaving provider and fact writes to the formal task."""
        path, sha = options["inputs"], options["sha256"]
        if not isinstance(path, Path) or not path.is_absolute() or type(sha) is not str:
            raise CommandError("An absolute mounted index and independent SHA-256 are required.")
        try:
            inputs = NativeBatchInputs.load(path, sha)
            if options.get("activate"):
                reason = options.get("reason")
                if type(reason) is not str or not reason.strip():
                    raise CommandError("Activation requires an audit reason.")
                build = FileFinancialCapacityBuildIdentitySource(
                    Path(settings.AGOM_BUILD_IDENTITY_PATH)
                )
                if build.source_commit() != inputs.candidate_sha:
                    raise CommandError(
                        "The mounted batch candidate differs from the running image."
                    )
                guard = preflight_django_financial_e1_actor_simulated_account(
                    expected_actor=inputs.operator,
                    simulated_account_id=inputs.members[0].plan.simulated_account_id,
                )
                path_def, digest_def = native_batch_definitions()
                guard.assert_current()
                register_runtime_definitions((path_def, digest_def))
                guard.assert_current()
                activate_runtime_profile_patch(
                    environment="production",
                    patch={path_def.key: str(path), digest_def.key: sha},
                    secret_ref_patch={},
                    bootstrap_values=None,
                    actor=inputs.operator,
                    reason=reason,
                )
                if current_native_batch_pin() != (path, sha):
                    raise CommandError(
                        "The active financial batch pin differs from the approved input."
                    )
        except (OSError, RuntimeError, TypeError, ValueError, DataValidationError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            f"{inputs.workflow_id} {inputs.candidate_sha} {len(inputs.members)} securities {inputs.sha256}"
        )
