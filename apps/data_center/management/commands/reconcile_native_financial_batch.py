"""Read back a bounded native financial batch against its independently pinned forecasts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.data_center.infrastructure.financial_capacity_build_identity import (
    FileFinancialCapacityBuildIdentitySource,
)
from apps.data_center.infrastructure.financial_e1_execution_plan_file import (
    load_pinned_financial_e1_plan,
)
from apps.data_center.infrastructure.financial_native_batch_readback import reconcile_native_batch
from core.exceptions import DataValidationError


class Command(BaseCommand):
    """Verify exact native rows after the batch writer commits."""

    help = (
        "Read one committed financial run, verify its original responses and compare each forecast."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Require the live build, writer run, operator, and an external pin for each slice."""
        parser.add_argument("--candidate-sha", required=True)
        parser.add_argument("--run-id", required=True)
        parser.add_argument("--operator", required=True)
        parser.add_argument("--required-metric", action="append", required=True)
        parser.add_argument(
            "--slice",
            action="append",
            nargs=3,
            required=True,
            metavar=("PLAN_FILE", "PLAN_SHA256", "FORECAST_SHA256"),
        )

    def handle(self, *args: object, **options: object) -> str | None:
        """Return the reconciled rows only if the complete named batch verifies."""
        candidate = options["candidate_sha"]
        operator = options["operator"]
        selected = options["slice"]
        required = options["required_metric"]
        if (
            not isinstance(operator, str)
            or not operator.strip()
            or not isinstance(selected, list)
            or not selected
        ):
            raise CommandError("An operator and at least one pinned financial slice are required.")
        if any(
            not isinstance(item, (tuple, list))
            or len(item) != 3
            or not all(isinstance(value, str) and value for value in item)
            or re.fullmatch(r"[0-9a-f]{64}", item[2]) is None
            for item in selected
        ):
            raise CommandError(
                "Each financial slice requires its file, plan pin and forecast SHA-256."
            )
        if (
            not isinstance(required, list)
            or not required
            or any(not isinstance(m, str) or not m or m != m.strip() for m in required)
            or len(required) != len(set(required))
        ):
            raise CommandError("Supply each required financial metric exactly once.")
        try:
            actual = FileFinancialCapacityBuildIdentitySource(
                Path(settings.AGOM_BUILD_IDENTITY_PATH)
            )
            if candidate != actual.source_commit():
                raise CommandError(
                    "The running financial readback image differs from the candidate."
                )
            run_id = UUID(str(options["run_id"]))
            slices = tuple(
                (load_pinned_financial_e1_plan(Path(path), expected_sha256=digest), forecast)
                for path, digest, forecast in selected
            )
            rows = reconcile_native_batch(
                run_id=run_id,
                operator=operator,
                slices=slices,
                required_metrics=frozenset(required),
            )
        except (DataValidationError, OSError, TypeError, ValueError) as error:
            raise CommandError(str(error)) from error
        complete = bool(rows) and all(
            item["writer_outcome"] == "success" and not item["missing_metrics"] for item in rows
        )
        report = json.dumps(
            {
                "outcome": "success" if complete else "partial",
                "candidate_sha": candidate,
                "run_id": str(run_id),
                "slices": rows,
            },
            ensure_ascii=False,
            allow_nan=False,
        )
        if not complete:
            self.stdout.write(report)
            raise CommandError(
                "Financial readback is partial. See the writer outcome and missing metrics."
            )
        return report
