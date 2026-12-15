"""Prepare a redacted encrypted seed audit archive in the isolated capture database."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError

from apps.data_center.composition import (
    get_provider_config_repository,
    preflight_financial_capacity_isolation,
)
from apps.data_center.infrastructure.financial_capacity_seed_assembly import assemble_financial_seed
from apps.data_center.infrastructure.financial_capacity_seed_custody import prepare_seed_custody
from apps.data_center.infrastructure.financial_publication_capacity_runtime import (
    DjangoFinancialScopeCapacityBindingSource,
)
from apps.data_center.infrastructure.financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from core.exceptions import DataFetchError, DataValidationError


class Command(BaseCommand):
    help = (
        "Verify isolated captures and prepare a new seed digest for two independent review events."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Bind the deployment identity and an existing content-addressed seed."""
        for option in (
            "candidate-sha",
            "expected-database-name",
            "expected-database-host",
        ):
            parser.add_argument("--" + option, required=True)
        parser.add_argument("--seed-sha256")
        parser.add_argument("--scope-report-file-sha256")
        parser.add_argument("--native-index-sha256")
        parser.add_argument("--source-run-id", action="append")

    def handle(self, *args: object, **options: object) -> None:
        """Prepare files only after isolated preflight and before production approval."""

        def required(key: str) -> str:
            value = options.get(key)
            if type(value) is not str or not value or value.strip() != value:
                raise CommandError("Invalid seed custody option.")
            return value

        candidate = required("candidate_sha")
        try:
            attestation = preflight_financial_capacity_isolation(
                candidate_sha=candidate,
                expected_database_name=required("expected_database_name"),
                expected_database_host=required("expected_database_host"),
            )
            binding = DjangoFinancialScopeCapacityBindingSource(
                isolation_attestation_sha256=attestation
            ).snapshot(environment="isolated", candidate_sha=candidate)
            runtime = resolve_financial_response_artifact_config()
            providers = get_provider_config_repository().get_active_by_type("akshare")
            if runtime is None or len(providers) != 1:
                raise CommandError("Expected one active provider and encrypted artifact store.")
            runs = options.get("source_run_id")
            if options.get("seed_sha256") is not None:
                if any(
                    options.get(k) is not None
                    for k in ("scope_report_file_sha256", "native_index_sha256", "source_run_id")
                ):
                    raise CommandError(
                        "Choose either an existing seed or the original source runs."
                    )
                seed_digest = required("seed_sha256")
            else:
                if (
                    not isinstance(runs, list)
                    or not runs
                    or any(type(run) is not str for run in runs)
                ):
                    raise CommandError("Expected source run IDs.")
                seed_digest = assemble_financial_seed(
                    report_file_sha256=required("scope_report_file_sha256"),
                    native_index_sha256=required("native_index_sha256"),
                    source_run_ids=tuple(runs),
                    binding=binding,
                    provider=providers[0],
                    runtime=runtime,
                )
            digest = prepare_seed_custody(
                seed_digest=seed_digest,
                binding=binding,
                provider=providers[0],
                runtime=runtime,
            )
        except (
            DataFetchError,
            DataValidationError,
            DatabaseError,
            OSError,
            KeyError,
            TypeError,
            RuntimeError,
            ValueError,
            OverflowError,
        ):
            raise CommandError("Seed custody verification failed.") from None
        self.stdout.write(f"typed_seed_sha256={digest}")
