"""Export an isolated full-scope rehearsal after rechecking its deployment and owner event."""

from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError
from django.utils import timezone

from apps.data_center.composition import preflight_financial_capacity_isolation
from apps.data_center.infrastructure.financial_capacity_checkpoint_repository import (
    DjangoFinancialCapacityCheckpointRepository,
)
from apps.data_center.infrastructure.financial_capacity_governance import (
    DjangoFinancialCapacityGovernanceSource,
)
from apps.data_center.infrastructure.financial_capacity_rehearsal_ledger import (
    export_rehearsal_ledger,
)
from apps.data_center.infrastructure.financial_publication_capacity_runtime import (
    DjangoFinancialScopeCapacityBindingSource,
)
from core.exceptions import DataFetchError, DataValidationError


class Command(BaseCommand):
    help = "Export one approved isolated capacity rehearsal for independent read-only verification."

    def add_arguments(self, parser: CommandParser) -> None:
        """Require a specific isolated deployment, checkpoint and destination."""
        for name in (
            "workflow-id",
            "candidate-sha",
            "expected-database-name",
            "expected-database-host",
            "output-root",
        ):
            parser.add_argument("--" + name, required=True)

    def handle(self, *args: object, **options: object) -> None:
        """Recheck the current authorities and emit only reviewable digests."""

        def required(key: str) -> str:
            value = options.get(key)
            if type(value) is not str or not value or value.strip() != value:
                raise CommandError("Invalid rehearsal export option.")
            return value

        workflow_id = required("workflow_id")
        candidate = required("candidate_sha")
        root = Path(required("output_root"))
        if not root.is_absolute():
            raise CommandError("An absolute output root is required.")
        try:
            attestation = preflight_financial_capacity_isolation(
                candidate_sha=candidate,
                expected_database_name=required("expected_database_name"),
                expected_database_host=required("expected_database_host"),
            )
            binding = DjangoFinancialScopeCapacityBindingSource(
                isolation_attestation_sha256=attestation
            ).snapshot(environment="isolated", candidate_sha=candidate)
            repo = DjangoFinancialCapacityCheckpointRepository()
            checkpoint = repo.get(workflow_id)
            if (
                checkpoint is None
                or checkpoint.binding != binding
                or checkpoint.capacity_receipt is None
            ):
                raise CommandError("The isolated checkpoint does not match the running build.")
            ceiling = DjangoFinancialCapacityGovernanceSource().get_capacity_rehearsal(
                binding=binding, manifest_sha256=checkpoint.manifest_sha256
            )
            now = timezone.now()
            if (
                ceiling is None
                or ceiling != checkpoint.capacity_rehearsal_ceiling
                or checkpoint.finished_at is None
                or not checkpoint.finished_at <= now < ceiling.expires_at
            ):
                raise CommandError("The rehearsal approval is missing, expired or changed.")
            path, digest = export_rehearsal_ledger(repo, checkpoint, root=root)
        except (
            DatabaseError,
            DataFetchError,
            DataValidationError,
            OSError,
            RuntimeError,
            ValueError,
            TypeError,
        ) as exc:
            raise CommandError("Financial rehearsal export failed verification.") from exc
        self.stdout.write(
            f"{path.name} rehearsal_ledger_sha256={digest} receipt_sha256={checkpoint.capacity_receipt.sha256} manifest_sha256={checkpoint.manifest_sha256}"
        )
