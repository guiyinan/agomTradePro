"""Replay a failed E1's exact retained Main and Balance captures with zero provider traffic."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError, transaction
from django.utils.timezone import now

from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3OfficialSourceProfileExpectation,
)
from apps.data_center.domain.control_plane import SyncRunStatus
from apps.data_center.infrastructure.control_plane_repositories import SyncRunRepository
from apps.data_center.infrastructure.financial_e1_discovery_composition import (
    build_django_financial_e1_discovery_use_case,
)
from apps.data_center.infrastructure.financial_e1_execution_plan_file import (
    load_pinned_financial_e1_plan,
)
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_e1_recovery_binding import (
    RetainedWriteReview,
    claim_recovery,
    forecast_digest,
    validate_recovery_source,
)
from apps.data_center.infrastructure.financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from apps.data_center.infrastructure.financial_response_body_store import FinancialResponseBodyStore
from apps.data_center.infrastructure.financial_retained_response import (
    read_retained_financial_response,
)
from core.exceptions import DataFetchError, DataValidationError


class Command(BaseCommand):
    """Preview or atomically ingest an independently pinned, previously retained E1 pair."""

    def add_arguments(self, parser: CommandParser) -> None:
        """Require independent scope, digest, capture and actor pins."""
        for key in (
            "plan-file",
            "plan-sha256",
            "operator",
            "main-audit-hash",
            "balance-audit-hash",
        ):
            parser.add_argument("--" + key, required=True)
        for key in ("source-run", "main-capture", "balance-capture"):
            parser.add_argument("--" + key, required=True, type=UUID)
        parser.add_argument("--write-review-file")
        parser.add_argument("--write-review-material-file")
        parser.add_argument("--write-review-sha256")
        parser.add_argument("--forecast-sha256")
        parser.add_argument("--execute", action="store_true")

    def handle(self, *args: object, **options: object) -> str:
        """Preview by default and claim at most one write transaction for a failed source."""
        try:
            source = UUID(str(options["source_run"]))
            pinned = load_pinned_financial_e1_plan(
                Path(str(options["plan_file"])), expected_sha256=str(options["plan_sha256"])
            )
            plan = pinned.discovery_plan
            guard = preflight_django_financial_e1_actor_simulated_account(
                expected_actor=str(options["operator"]),
                simulated_account_id=pinned.simulated_account_id,
            )
            guard.assert_current()
            pin = pinned.official_source_profile_pin
            expectation = FinancialV3OfficialSourceProfileExpectation(
                profile_id=pin.profile_id,
                profile_version=pin.profile_version,
                publisher_code=pin.publisher_code,
                publisher_class=pin.publisher_class,
                profile_content_sha256=pin.profile_content_sha256,
            )
            config = resolve_financial_response_artifact_config(environment="production")
            if config is None:
                raise ValueError("Retained financial storage is unavailable.")
            store = FinancialResponseBodyStore(
                config.root,
                encryption_key=config.encryption_key,
                encryption_key_ref=config.encryption_key_ref,
                encryption_key_version=config.encryption_key_version,
                max_body_bytes=config.max_body_bytes,
            )
            main = read_retained_financial_response(
                plan.main_request,
                UUID(str(options["main_capture"])),
                str(options["main_audit_hash"]),
                plan.provider_id,
                store,
            )
            balance = read_retained_financial_response(
                plan.balance_request,
                UUID(str(options["balance_capture"])),
                str(options["balance_audit_hash"]),
                plan.provider_id,
                store,
            )
            validate_recovery_source(
                source, pinned.plan_file_sha256, main.retention.audit, balance.retention.audit
            )
            review_file = options.get("write_review_file")
            review_sha = options.get("write_review_sha256")
            material = options.get("write_review_material_file")
            if len({bool(review_file), bool(review_sha), bool(material)}) != 1:
                raise ValueError("Provide both the separate write review and its digest.")
            review = (
                RetainedWriteReview.load(
                    Path(str(review_file)),
                    str(review_sha),
                    source=source,
                    plan_hash=pinned.plan_file_sha256,
                    operator=str(options["operator"]),
                    main=main.retention.audit,
                    balance=balance.retention.audit,
                )
                if review_file
                else None
            )
            use_case = build_django_financial_e1_discovery_use_case(
                plan,
                official_source_profile_expectation=expectation,
                authority_guard=guard,
                retained_review=review,
            )
            predicted = use_case.preview_retained_recovery(plan, main, balance)
            if review is not None:
                review.verify_material_forecast(
                    Path(str(material)),
                    facts=predicted,
                    plan_hash=pinned.plan_file_sha256,
                    source=source,
                )
            digest = forecast_digest(predicted, review.digest if review else None)
            if not options.get("execute"):
                return f"outcome=preview source_run={source} forecast={len(predicted)} forecast_sha256={digest} physical_attempts=0 stored=0"
            guard.assert_current()
            if digest != options.get("forecast_sha256"):
                raise ValueError("Recovery forecast differs from independently reviewed preview.")
            run = claim_recovery(
                source,
                pinned.plan_file_sha256,
                main.retention.audit,
                balance.retention.audit,
                digest,
            )
            try:
                facts = use_case.store_retained_recovery(plan, run, main, balance)
            except (
                DatabaseError,
                DataFetchError,
                DataValidationError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
            ) as exc:
                with transaction.atomic():
                    from apps.data_center.infrastructure.fact_and_operational_models import (
                        SyncRunModel,
                    )

                    actual = SyncRunModel.objects.select_for_update().get(pk=run.run_id).to_domain()
                    if actual == run:
                        SyncRunRepository().save(
                            replace(
                                run,
                                status=SyncRunStatus.FAILED,
                                outcome="failed",
                                failed=run.requested,
                                finished_at=now(),
                                error_code=getattr(exc, "code", "FINANCIAL_E1_RECOVERY_FAILED"),
                            )
                        )
                raise
            return f"outcome=stored source_run={source} run_id={run.run_id} physical_attempts=0 stored={len(facts)}"
        except (
            DataValidationError,
            DataFetchError,
            DatabaseError,
            OSError,
            LookupError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as exc:
            raise CommandError(f"Financial retained recovery blocked: {exc}") from exc
