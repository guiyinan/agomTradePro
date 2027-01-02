"""Strict claim -> capture -> forecast -> ingest pipeline for one approved Q3 group.

Claim commits run and 14 batch claims before any capture. Each of the 14 native
pairs is captured exactly once through the native collector with new run_id
originals. Capture pins are persisted to external custody before forecast or
ingest begins. No failure retries or releases occupied keys.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from uuid import UUID

from apps.data_center.application.financial_e1_discovery_runner import (
    FinancialNativeCapturePair,
)
from apps.data_center.application.personal_research_nav_execution import (
    _require,
)
from apps.data_center.application.research_financial_settlement import (
    FinancialImportSettlement,
)
from apps.data_center.infrastructure.control_plane_repositories import SyncRunRepository
from apps.data_center.infrastructure.financial_e1_capture_gateway import (
    FinancialE1EgressRunnerPort,
)
from apps.data_center.infrastructure.financial_e1_discovery_composition import (
    build_django_financial_native_operation,
)
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.financial_native_fact_runtime import (
    native_official_expectation,
)
from apps.data_center.infrastructure.personal_research_nav_postgres_probe import (
    NavAccountFenceCapture,
)
from apps.data_center.infrastructure.research_financial_import import (
    FinancialImportUnconfirmed,
    Pair,
    claim_research_financial,
    forecast_research_financial,
    ingest_research_financial,
)
from apps.data_center.infrastructure.research_financial_import_authority import (
    PostgresFinancialImportAuthority,
)


def execute_research_financial_import_pipeline(
    *,
    operation_id: str,
    authority: PostgresFinancialImportAuthority,
    capture_fence: NavAccountFenceCapture,
    capture_runner: FinancialE1EgressRunnerPort | None = None,
    capture_scope: AbstractContextManager[None] | None = None,
) -> FinancialImportSettlement:
    """Run claim -> 14 real pair captures -> pin persistence -> forecast -> ingest once.

    Call on the restricted F writer's autocommit default connection. Pass
    ``capture_scope`` to switch default to an archive/capture role that has the
    native capture/RawAudit/egress write grants during capture only; writer,
    forecast and ingest phases always run on the restored F writer login.
    ``capture_runner`` is optional and defaults to the canonical egress runner.
    """
    _require(
        type(operation_id) is str and type(authority) is PostgresFinancialImportAuthority,
        "Typed pipeline operation and authority are required",
    )
    settings = authority.settings
    run = claim_research_financial(
        operation_id=operation_id,
        authority=authority,
        capture_fence=capture_fence,
        index_path=settings.index_path,
    )
    template = authority.approved_mandate(operation_id)
    run_id = UUID(run.run_id)
    _require(run_id == template.run_id, "Claimed run differs from the approved mandate run")

    scope_cm = capture_scope if capture_scope is not None else nullcontext()
    with scope_cm:
        inputs = NativeBatchInputs.load(
            settings.index_path, template.index_sha256, allow_pending_import=True
        )
        guard = preflight_django_financial_e1_actor_simulated_account(
            expected_actor=inputs.operator,
            simulated_account_id=inputs.members[0].plan.simulated_account_id,
        )
        run_now = SyncRunRepository().get(str(run_id))
        if run_now is None:
            raise FinancialImportUnconfirmed("Committed Q3 claim run is unavailable for capture")
        pairs: list[Pair] = []
        for member in inputs.members:
            guard.assert_current()
            plan = member.plan.discovery_plan
            op = build_django_financial_native_operation(
                plan,
                official_source_profile_expectation=native_official_expectation(member.plan),
                authority_guard=guard,
                environment="isolated",
                qualification_identities=frozenset(plan.qualification_identities),
                capture_runner=capture_runner,
                balance_currency_policy=settings.balance_currency_policy,
            )
            captured = op.collector.capture_capacity_pair(plan, run=run_now, item=member.item)
            if type(captured) is not FinancialNativeCapturePair:
                raise FinancialImportUnconfirmed(
                    "Q3 capture stopped after claim; preserve claims without replay"
                )
            _require(
                captured.main.observed_attempts == 1
                and captured.balance.observed_attempts == 1
                and captured.main.retention.audit.run_id == str(run_id)
                and captured.balance.retention.audit.run_id == str(run_id),
                "Captured originals do not carry exactly one attempt on the claim run",
            )
            pairs.append((captured.main, captured.balance))
        _require(len(pairs) == 14, "Capture phase did not produce all 14 pairs")
        authority.record_capture_pins(operation_id, run_id, tuple(pairs))
        guard.assert_current()

    currency_policy = settings.balance_currency_policy
    forecast_research_financial(
        operation_id=operation_id,
        authority=authority,
        capture_fence=capture_fence,
        capture_runner=capture_runner,
        balance_currency_policy=currency_policy,
    )
    return ingest_research_financial(
        operation_id=operation_id,
        authority=authority,
        capture_fence=capture_fence,
        capture_runner=capture_runner,
        balance_currency_policy=currency_policy,
    )


__all__ = ["execute_research_financial_import_pipeline"]
