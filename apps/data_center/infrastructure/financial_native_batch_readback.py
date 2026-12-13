"""Reconcile committed financial slices against their selected fields, bodies and forecasts."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from django.db import transaction

from apps.data_center.application.financial_first_batch_identity import retained_run_matches
from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose,
)
from apps.data_center.application.financial_response_artifact import (
    matches_financial_response_body_digest,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactVerificationRequest,
)
from apps.data_center.domain.control_plane import SyncRunStatus
from apps.data_center.domain.entities import FinancialFact, raw_audit_content_hash
from apps.data_center.domain.financial_e1_execution_plan import FinancialE1PinnedExecutionPlan
from apps.data_center.domain.financial_numeric_source_qualification import (
    FinancialNumericSourceQualification,
)
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY
from apps.data_center.infrastructure.financial_e1_discovery_runtime import (
    build_financial_e1_preflight_loader,
)
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_e1_recovery_binding import forecast_digest
from apps.data_center.infrastructure.financial_fact_repository import FinancialFactRepository
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchMember
from apps.data_center.infrastructure.financial_native_fact_runtime import (
    FinancialNativeFactRuntime,
    pinned_source_repository,
)
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    reference_from_audit,
)
from apps.data_center.infrastructure.financial_v3_current_uow import (
    require_financial_v3_caller_owned_uow,
)
from apps.data_center.infrastructure.models import FinancialFactModel, SyncRunModel
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.publication_models import (
    CanonicalPublicationModel,
    PublicationMemberModel,
)
from core.exceptions import DataValidationError


def reconcile_native_batch(
    *,
    run_id: UUID,
    operator: str,
    slices: tuple[tuple[FinancialE1PinnedExecutionPlan, str], ...],
    required_metrics: frozenset[str],
    environment: str | None = None,
    retained_first_run: UUID | None = None,
    reviewed_acquisitions: tuple[UUID, ...] = (),
    reviewed_source: UUID | None = None,
) -> list[dict[str, object]]:
    """Reopen all committed rows of one bounded batch in a transaction after the writer."""
    assets = {p.discovery_plan.asset_code for p, _ in slices}
    accounts = {p.simulated_account_id for p, _ in slices}
    if len(accounts) != 1 or len(assets) != len(slices):
        raise DataValidationError("Financial readback requires one account and unique assets.")
    if bool(reviewed_acquisitions) != (reviewed_source is not None) or (
        reviewed_acquisitions
        and (retained_first_run is not None or len(reviewed_acquisitions) > len(slices))
    ):
        raise DataValidationError("The financial readback has inconsistent acquisition identities.")
    guard = preflight_django_financial_e1_actor_simulated_account(
        expected_actor=operator, simulated_account_id=accounts.pop()
    )
    runtime = (
        FinancialNativeFactRuntime(environment=environment)
        if environment
        else FinancialNativeFactRuntime()
    )
    loader = build_financial_e1_preflight_loader(capture_repository=runtime.captures)
    results: list[dict[str, object]] = []
    with transaction.atomic(durable=True):
        require_financial_v3_caller_owned_uow()
        run = SyncRunModel.objects.select_for_update().filter(run_id=run_id).first()
        if (
            run is None
            or run.finished_at is None
            or run.dataset_key != FINANCIAL_FACT_DATASET_KEY
            or run.status not in (SyncRunStatus.STORED, SyncRunStatus.PUBLISHED)
            or run.outcome not in ("success", "partial")
        ):
            raise DataValidationError("Financial readback requires a committed financial run.")
        stored_assets = FinancialFactModel.objects.filter(ingested_run_id=run_id).order_by()
        if (
            set(stored_assets.values_list("asset_code", flat=True).distinct()) != assets
            or run.stored != stored_assets.count()
        ):
            raise DataValidationError("Committed financial run differs from the pinned asset set.")
        for ordinal, (pinned, forecast) in enumerate(slices):
            guard.assert_current()
            plan = pinned.discovery_plan
            prepared, repository = pinned_source_repository(runtime, loader, pinned)
            rows = read_native_slice(
                asset_code=plan.asset_code,
                period_end=plan.period_end,
                run_id=run_id,
                qualifications=prepared.qualifications,
                forecast_sha256=forecast,
                repository=repository,
                acquisition_run_id=(
                    reviewed_acquisitions[ordinal]
                    if ordinal < len(reviewed_acquisitions)
                    else retained_first_run if ordinal == 0 else None
                ),
                reviewed_source=reviewed_source if ordinal < len(reviewed_acquisitions) else None,
            )
            selected_metrics = {q.contract.metric_code for q in prepared.qualifications}
            if not selected_metrics <= required_metrics:
                raise DataValidationError(
                    "The source plan includes an unrequested financial metric."
                )
            results.append(
                {
                    "asset_code": plan.asset_code,
                    "writer_outcome": run.outcome,
                    "plan_sha256": pinned.plan_file_sha256,
                    "forecast_sha256": forecast,
                    "fields": rows,
                    "missing_metrics": sorted(required_metrics - selected_metrics),
                }
            )
        guard.assert_current()
    return results


def read_native_slice(
    *,
    asset_code: str,
    period_end: date,
    run_id: UUID,
    qualifications: tuple[FinancialNumericSourceQualification, ...],
    forecast_sha256: str,
    repository: FinancialFactRepository,
    acquisition_run_id: UUID | None = None,
    reviewed_source: UUID | None = None,
) -> list[dict[str, object]]:
    """Read a committed slice under its own run and recheck every predicted native value."""
    require_financial_v3_caller_owned_uow()
    if acquisition_run_id is not None and not retained_run_matches(
        run_id, acquisition_run_id, reviewed_source
    ):
        raise DataValidationError("The stored financial run is not the child of this acquisition.")
    contracts = {q.contract.metric_code: q for q in qualifications}
    if not contracts or len(contracts) != len(qualifications):
        raise DataValidationError("Financial readback requires one qualification per metric.")
    rows = dict(
        FinancialFactModel.objects.select_for_update()
        .filter(ingested_run_id=run_id, asset_code=asset_code)
        .order_by("metric_code", "pk")
        .values_list("pk", "metric_code")[: len(contracts) + 1]
    )
    if len(rows) != len(contracts) or set(rows.values()) != contracts.keys():
        raise DataValidationError("Stored financial metrics differ from the approved slice.")
    facts = tuple(
        repository.get_facts(
            asset_code,
            limit=len(rows),
            fact_pks=tuple(str(pk) for pk in rows),
            verification_request=FinancialV3FactVerificationRequest(
                FinancialNumericVerificationPurpose.CURRENT_READ
            ),
        )
    )
    by_metric = {fact.metric_code: fact for fact in facts}
    if (
        len(facts) != len(rows)
        or by_metric.keys() != contracts.keys()
        or forecast_digest(facts) != forecast_sha256
    ):
        raise DataValidationError("Stored financial rows differ from the approved forecast.")
    return [
        _read_field(
            by_metric[metric],
            contracts[metric],
            pk,
            asset_code,
            period_end,
            acquisition_run_id or run_id,
        )
        for pk, metric in rows.items()
    ]


def _read_field(
    fact: FinancialFact,
    qualification: FinancialNumericSourceQualification,
    fact_pk: int,
    asset_code: str,
    period_end: date,
    run_id: UUID,
) -> dict[str, object]:
    decision = fact.decision_evidence
    numeric = fact.numeric_evidence
    if (
        decision is None
        or decision.source_time_witness_v3 is None
        or numeric is None
        or numeric.contract != qualification.contract
        or fact.asset_code != asset_code
        or fact.period_end != period_end
        or fact.report_date != decision.source_time_witness_v3.financial_row.notice_date
        or fact.available_at != decision.source_time_witness_v3.available_at
        or fact.source_evidence is None
        or fact.source_evidence.announced_at is not None
    ):
        raise DataValidationError("Financial readback differs from its qualified source row.")
    reference = decision.artifact_reference
    audits = RawAuditRepository().list_by_artifact_capture_id(reference.capture_id)
    if len(audits) != 1:
        raise DataValidationError("The financial capture requires one original endpoint audit.")
    audit = audits[0]
    if (
        audit.run_id != str(run_id)
        or audit.ingested_run_id != str(run_id)
        or raw_audit_content_hash(audit) != audit.content_hash
        or audit.provider_name != fact.source
        or audit.request_params.get("endpoint") != qualification.endpoint
        or reference.body_sha256 != numeric.body_sha256
        or not matches_financial_response_body_digest(audit, reference)
        or audit.payload_size_bytes != reference.body_size_bytes
        or reference_from_audit(audit) != reference
    ):
        raise DataValidationError("Financial readback differs from its retained endpoint audit.")
    return {
        "fact_pk": fact_pk,
        "asset_code": asset_code,
        "period_end": period_end.isoformat(),
        "notice_date": decision.source_time_witness_v3.financial_row.notice_date.isoformat(),
        "available_at": decision.source_time_witness_v3.available_at.isoformat(),
        "metric_code": fact.metric_code,
        "source_field": numeric.source_field,
        "source_value": numeric.source_value_text,
        "source_unit": numeric.contract.source_unit,
        "canonical_value": numeric.canonical_value,
        "canonical_unit": fact.unit,
        "native_row_id": decision.native_row_id,
        "endpoint": qualification.endpoint,
        "capture_id": str(reference.capture_id),
        "raw_audit_id": audit.raw_audit_id,
        "raw_sha256": reference.body_sha256,
        "qualification": qualification.identity,
    }


def check_keys(
    rows: list[tuple[str, int, UUID | None, int]], expected: dict[str, int], run_id: UUID
) -> None:
    """Require exactly one original revision per approved metric and writer."""
    if (
        len(rows) != len(expected)
        or not expected
        or {metric: pk for metric, pk, _, _ in rows} != expected
        or any(owner != run_id or revision != 1 for _, _, owner, revision in rows)
    ):
        raise DataValidationError(
            "The financial target keys have foreign, missing or revised facts."
        )


def verify_native_keys(
    member: NativeBatchMember,
    rows: list[dict[str, object]],
    run_id: UUID,
    *,
    publication_run: UUID | None = None,
    scope: str | None = None,
) -> None:
    """Reject foreign ingestion and membership, including second revisions outside this run."""
    plan = member.plan.discovery_plan
    occupied = list(
        FinancialFactModel.objects.select_for_update()
        .filter(
            asset_code=plan.asset_code,
            period_end=plan.period_end,
            source=plan.provider_name,
            metric_code__in=member.fields,
        )
        .values_list("metric_code", "pk", "ingested_run_id", "revision_number")[
            : len(member.fields) + 1
        ]
    )
    expected = {str(row["metric_code"]): int(str(row["fact_pk"])) for row in rows}
    check_keys(occupied, expected, run_id)
    memberships = PublicationMemberModel.objects.filter(
        dataset_key=FINANCIAL_FACT_DATASET_KEY, fact_pk__in=[str(pk) for pk in expected.values()]
    )
    if publication_run is not None and scope is not None:
        own = CanonicalPublicationModel.objects.filter(
            dataset_key=FINANCIAL_FACT_DATASET_KEY,
            publication_key=f"batch-{scope}",
            run_id=publication_run,
        )
        memberships = memberships.exclude(publication_id__in=own.values("pk"))
    if memberships.exists():
        raise DataValidationError("An approved financial fact belongs to another publication.")
