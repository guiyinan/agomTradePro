"""Publish or independently verify one signed ten-security financial batch."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.data_center.infrastructure.financial_capacity_build_identity import (
    FileFinancialCapacityBuildIdentitySource,
)
from apps.data_center.infrastructure.financial_reviewed_batch_publication import (
    reviewed_financial_batch_publication,
)
from core.exceptions import DataFetchError, DataValidationError


class Command(BaseCommand):
    """Default to readback, requiring an explicit flag for the first activation."""

    help = "Read the reviewed financial batch and its original field evidence. Use --publish to activate it."

    def add_arguments(self, parser: CommandParser) -> None:
        """Require independent pins for the running image, formal run and approved batch."""
        parser.add_argument("--candidate-sha", required=True)
        parser.add_argument("--workflow-id", required=True)
        parser.add_argument("--run-id", required=True, type=UUID)
        parser.add_argument("--batch-scope-sha256", required=True)
        parser.add_argument("--publish", action="store_true")

    def handle(self, *args: object, **options: object) -> str:
        """Read only the identified writer and print independently reconciled values and gaps."""
        try:
            candidate = FileFinancialCapacityBuildIdentitySource(
                Path(settings.AGOM_BUILD_IDENTITY_PATH)
            ).source_commit()
            run_id = options["run_id"]
            if candidate != options["candidate_sha"] or not isinstance(run_id, UUID):
                raise CommandError(
                    "The running image or formal financial run differs from the requested identity."
                )
            receipt = reviewed_financial_batch_publication(
                workflow_id=str(options["workflow_id"]),
                candidate_sha=candidate,
                run_id=run_id,
                scope_sha256=str(options["batch_scope_sha256"]),
                publish=options.get("publish") is True,
            )
            return json.dumps(receipt, ensure_ascii=False, allow_nan=False)
        except (DataFetchError, DataValidationError, OSError, TypeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
