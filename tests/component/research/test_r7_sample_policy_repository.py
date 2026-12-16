"""Component coverage for the approved R7 sample policy ledger."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection

from apps.research.application.r7_sample_policy import (
    GetExactR7SamplePolicyCommand,
    R7SamplePolicyConflict,
    R7SamplePolicyCorruption,
    R7SamplePolicyOwnerApproval,
    R7SamplePolicyRegistrationDraft,
    R7SamplePolicyUnavailable,
    RegisterR7SamplePolicyCommand,
)
from apps.research.domain.r7_sample_policy import R7SamplePolicyAuthorization
from apps.research.domain.scenario_probability_contracts import ScenarioResearchScope
from apps.research.infrastructure.r7_sample_policy_codec import R7SamplePolicyCodecError
from apps.research.infrastructure.r7_sample_policy_models import (
    R7SamplePolicyApprovalReceiptModel,
    R7SamplePolicyModel,
)
from apps.research.infrastructure.r7_sample_policy_repository import (
    DjangoR7SamplePolicyAuthorizationProvider,
    _policy_values,
)
from apps.research.r7_sample_policy_composition import (
    _build_django_r7_sample_policy_test_runtime,
    _DjangoR7SamplePolicyTestRuntime,
    build_django_r7_sample_policy_runtime,
)
from tests.unit.research.r7_sample_policy_factories import (
    ACTIVATED_AT,
    RECORDED_AT,
    make_authorization,
    make_draft,
    make_policy_definition,
)


@dataclass
class FixedClock:
    value: datetime

    def now(self) -> datetime:
        return self.value


class DefinitionProvider:
    def __init__(self, draft: R7SamplePolicyRegistrationDraft) -> None:
        self.draft = draft
        self.calls: list[datetime] = []

    def get_exact(
        self,
        *,
        policy_id: str,
        policy_version: str,
        as_of: datetime,
    ) -> R7SamplePolicyRegistrationDraft | None:
        self.calls.append(as_of)
        if (policy_id, policy_version) != (
            self.draft.policy_id,
            self.draft.policy_version,
        ):
            return None
        return self.draft


class AuthorizationProvider:
    def __init__(self, authorization: R7SamplePolicyAuthorization) -> None:
        self.authorization = authorization
        self.substitute = False

    @property
    def unit_of_work_key(self) -> str:
        return "django:default"

    def get_exact(
        self,
        *,
        authorization_id: str,
        authorization_version: str,
        policy_id: str,
        policy_version: str,
        scope_content_hash: str,
        policy_definition_hash: str,
        as_of: datetime,
    ) -> R7SamplePolicyOwnerApproval | None:
        item = self.authorization
        if self.substitute:
            item = make_authorization(
                make_draft(policy_id="r7-policy:substituted"),
                authorization_id=authorization_id,
                authorization_version=authorization_version,
            )
            return R7SamplePolicyOwnerApproval(
                authorization_id=item.authorization_id,
                authorization_version=item.authorization_version,
                owner_record_id=item.owner_record_id,
                owner_record_version=item.owner_record_version,
                owner_record_hash=item.owner_record_hash,
                policy_id=item.policy_id,
                policy_version=item.policy_version,
                scope_content_hash=item.scope_content_hash,
                policy_definition_hash=item.policy_definition_hash,
                approved_by=item.approved_by,
                issued_at=item.issued_at,
                valid_until=item.valid_until,
            )
        if (
            (item.authorization_id, item.authorization_version)
            != (authorization_id, authorization_version)
            or (item.policy_id, item.policy_version) != (policy_id, policy_version)
            or item.scope_content_hash != scope_content_hash
            or item.policy_definition_hash != policy_definition_hash
            or not item.issued_at <= as_of < item.valid_until
        ):
            return None
        return R7SamplePolicyOwnerApproval(
            authorization_id=item.authorization_id,
            authorization_version=item.authorization_version,
            owner_record_id=item.owner_record_id,
            owner_record_version=item.owner_record_version,
            owner_record_hash=item.owner_record_hash,
            policy_id=item.policy_id,
            policy_version=item.policy_version,
            scope_content_hash=item.scope_content_hash,
            policy_definition_hash=item.policy_definition_hash,
            approved_by=item.approved_by,
            issued_at=item.issued_at,
            valid_until=item.valid_until,
        )


@dataclass
class RuntimeFixture:
    runtime: _DjangoR7SamplePolicyTestRuntime
    clock: FixedClock
    draft: R7SamplePolicyRegistrationDraft
    authorization: AuthorizationProvider


def _runtime() -> RuntimeFixture:
    draft = make_draft()
    clock = FixedClock(RECORDED_AT)
    authorization = AuthorizationProvider(make_authorization(draft))
    runtime = _build_django_r7_sample_policy_test_runtime(
        definition_provider=DefinitionProvider(draft),
        authorization_provider=DjangoR7SamplePolicyAuthorizationProvider(authorization),
        clock=clock,
    )
    return RuntimeFixture(runtime, clock, draft, authorization)


def _command(fixture: RuntimeFixture) -> RegisterR7SamplePolicyCommand:
    item = fixture.authorization.authorization
    return RegisterR7SamplePolicyCommand(
        policy_id=fixture.draft.policy_id,
        policy_version=fixture.draft.policy_version,
        authorization_id=item.authorization_id,
        authorization_version=item.authorization_version,
        as_of=RECORDED_AT,
    )


@pytest.mark.django_db
def test_production_runtime_stays_fail_closed_without_risk_center_owner_evidence() -> None:
    draft = make_draft()
    runtime = build_django_r7_sample_policy_runtime()
    authorization = make_authorization(draft)
    with pytest.raises(R7SamplePolicyUnavailable, match="owner providers"):
        runtime.register.execute(
            RegisterR7SamplePolicyCommand(
                policy_id=draft.policy_id,
                policy_version=draft.policy_version,
                authorization_id=authorization.authorization_id,
                authorization_version=authorization.authorization_version,
                as_of=RECORDED_AT,
            )
        )
    assert R7SamplePolicyApprovalReceiptModel._default_manager.count() == 0
    assert R7SamplePolicyModel._default_manager.count() == 0


@pytest.mark.django_db
def test_id_only_registration_uses_server_clock_and_external_approver() -> None:
    fixture = _runtime()
    record = fixture.runtime.register.execute(_command(fixture))

    assert record.recorded_at == RECORDED_AT
    assert record.policy.approved_by == "research-governance-owner"
    assert record.policy.approved_by != fixture.draft.policy_definition.approved_by
    assert R7SamplePolicyApprovalReceiptModel._default_manager.count() == 1
    assert R7SamplePolicyModel._default_manager.count() == 1

    fixture.clock.value = ACTIVATED_AT
    assert (
        fixture.runtime.policy_provider.get_active(
            scope=fixture.draft.scope,
            evaluated_at=ACTIVATED_AT,
        )
        == record.policy
    )
    assert (
        fixture.runtime.get_exact.execute(
            GetExactR7SamplePolicyCommand(
                policy_id=record.policy_id,
                policy_version=record.policy_version,
                expected_content_hash=record.content_hash,
                as_of=ACTIVATED_AT,
            )
        )
        == record
    )


@pytest.mark.django_db
def test_same_identity_substitution_stale_and_future_queries_fail_closed() -> None:
    fixture = _runtime()
    fixture.runtime.register.execute(_command(fixture))

    with pytest.raises(R7SamplePolicyConflict, match="already sealed"):
        fixture.runtime.register.execute(_command(fixture))
    fixture.clock.value = ACTIVATED_AT
    with pytest.raises(R7SamplePolicyUnavailable, match="no persisted"):
        fixture.runtime.repository.get_active_record(
            scope=fixture.draft.scope,
            as_of=RECORDED_AT - timedelta(microseconds=1),
        )
    with pytest.raises(R7SamplePolicyUnavailable, match="future"):
        fixture.runtime.repository.get_active_record(
            scope=fixture.draft.scope,
            as_of=ACTIVATED_AT + timedelta(microseconds=1),
        )

    other = _runtime()
    other.authorization.substitute = True
    with pytest.raises(ValueError, match="substitution"):
        other.runtime.register.execute(_command(other))
    assert R7SamplePolicyModel._default_manager.count() == 1


@pytest.mark.django_db
def test_expired_owner_authorization_cannot_keep_policy_active() -> None:
    fixture = _runtime()
    fixture.runtime.register.execute(_command(fixture))
    expired_authorization_as_of = fixture.authorization.authorization.valid_until + timedelta(
        microseconds=1
    )
    fixture.clock.value = expired_authorization_as_of

    with pytest.raises(R7SamplePolicyUnavailable, match="no persisted"):
        fixture.runtime.repository.get_active_record(
            scope=fixture.draft.scope,
            as_of=expired_authorization_as_of,
        )


@pytest.mark.django_db
def test_direct_bulk_base_and_delete_mutations_are_rejected() -> None:
    fixture = _runtime()
    record = fixture.runtime.register.execute(_command(fixture))
    row = R7SamplePolicyModel._default_manager.get()

    row.minimum_historical_analogies = 99
    with pytest.raises(ValidationError, match="append-only"):
        row.save()
    with pytest.raises(ValidationError, match="append-only"):
        row.save_base(force_update=True)
    with pytest.raises(ValidationError, match="cannot be deleted"):
        row.delete()
    with pytest.raises(ValidationError, match="cannot be updated"):
        R7SamplePolicyModel._default_manager.update(minimum_historical_analogies=99)
    with pytest.raises(ValidationError, match="exact repository appends"):
        R7SamplePolicyModel._default_manager.bulk_create(
            [R7SamplePolicyModel(approval=row.approval, **_policy_values(record))]
        )
    with pytest.raises(ValidationError, match="exact insert claim"):
        R7SamplePolicyModel._default_manager.create(
            approval=row.approval,
            **_policy_values(record),
        )


@pytest.mark.django_db
def test_raw_header_and_payload_tamper_are_detected_before_use() -> None:
    fixture = _runtime()
    fixture.runtime.register.execute(_command(fixture))
    fixture.clock.value = ACTIVATED_AT
    row = R7SamplePolicyModel._default_manager.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE research_r7_sample_policy "
            "SET minimum_historical_analogies = %s WHERE id = %s",
            [99, row.pk],
        )
    with pytest.raises(R7SamplePolicyCorruption, match="header mismatch"):
        fixture.runtime.repository.get_active_record(
            scope=fixture.draft.scope,
            as_of=ACTIVATED_AT,
        )

    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE research_r7_sample_policy SET canonical_payload = %s WHERE id = %s",
            [json.dumps({}), row.pk],
        )
    with pytest.raises(R7SamplePolicyCodecError):
        fixture.runtime.repository.get_active_record(
            scope=fixture.draft.scope,
            as_of=ACTIVATED_AT,
        )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("column", "offset"),
    [
        ("recorded_at", timedelta(minutes=-30)),
        ("activated_at", timedelta(seconds=1)),
        ("valid_until", timedelta(days=1)),
    ],
)
def test_raw_clock_header_tamper_is_not_hidden_by_pit_sql_filter(
    column: str,
    offset: timedelta,
) -> None:
    fixture = _runtime()
    fixture.runtime.register.execute(_command(fixture))
    fixture.clock.value = ACTIVATED_AT
    row = R7SamplePolicyModel._default_manager.get()
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE research_r7_sample_policy SET {column} = %s WHERE id = %s",
            [connection.ops.adapt_datetimefield_value(ACTIVATED_AT + offset), row.pk],
        )
    with pytest.raises(R7SamplePolicyCorruption):
        fixture.runtime.repository.get_active_record(
            scope=fixture.draft.scope,
            as_of=ACTIVATED_AT,
        )


@pytest.mark.django_db
def test_identity_and_scope_header_tamper_is_not_hidden_by_redundant_anchors() -> None:
    fixture = _runtime()
    record = fixture.runtime.register.execute(_command(fixture))
    fixture.clock.value = ACTIVATED_AT
    row = R7SamplePolicyModel._default_manager.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE research_r7_sample_policy SET policy_id = %s WHERE id = %s",
            ["r7-policy:tampered", row.pk],
        )
    with pytest.raises(R7SamplePolicyCorruption):
        fixture.runtime.get_exact.execute(
            GetExactR7SamplePolicyCommand(
                policy_id=record.policy_id,
                policy_version=record.policy_version,
                expected_content_hash=record.content_hash,
                as_of=ACTIVATED_AT,
            )
        )


@pytest.mark.django_db
def test_scope_header_tamper_is_not_hidden_by_redundant_anchors() -> None:
    fixture = _runtime()
    fixture.runtime.register.execute(_command(fixture))
    fixture.clock.value = ACTIVATED_AT
    row = R7SamplePolicyModel._default_manager.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE research_r7_sample_policy SET scope_content_hash = %s WHERE id = %s",
            ["b" * 64, row.pk],
        )
    with pytest.raises(R7SamplePolicyCorruption):
        fixture.runtime.repository.get_active_record(
            scope=fixture.draft.scope,
            as_of=ACTIVATED_AT,
        )


@pytest.mark.django_db(transaction=True)
def test_policy_insert_failure_rolls_back_approval_receipt() -> None:
    fixture = _runtime()
    with (
        patch.object(R7SamplePolicyModel, "save", side_effect=IntegrityError("race")),
        pytest.raises(R7SamplePolicyConflict, match="race lost"),
    ):
        fixture.runtime.register.execute(_command(fixture))

    assert R7SamplePolicyApprovalReceiptModel._default_manager.count() == 0
    assert R7SamplePolicyModel._default_manager.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["missing", "threshold", "scope", "revoked", "replaced"])
def test_registration_rechecks_current_definition_and_approval_before_append(change: str) -> None:
    fixture = _runtime()
    fixture.clock.value = RECORDED_AT + timedelta(minutes=1)
    draft = fixture.draft
    current: R7SamplePolicyRegistrationDraft | None = draft
    if change == "missing":
        current = None
    elif change == "threshold":
        current = replace(
            draft, policy_definition=make_policy_definition(minimum_historical_analogies=9)
        )
    elif change == "scope":
        current = replace(
            draft,
            scope=ScenarioResearchScope.create(
                scope_version="revised",
                scenario_set_revision_id=draft.scope.scenario_set_revision_id,
                scenario_revision_ids=draft.scope.scenario_revision_ids,
                forecast_horizon=draft.scope.forecast_horizon,
                censoring_rule_version=draft.scope.censoring_rule_version,
                path_horizon_periods=draft.scope.path_horizon_periods,
                path_initial_state_revision_ids=draft.scope.path_initial_state_revision_ids,
            ),
        )
    item = fixture.authorization.authorization
    original = fixture.authorization.get_exact(
        authorization_id=item.authorization_id,
        authorization_version=item.authorization_version,
        policy_id=item.policy_id,
        policy_version=item.policy_version,
        scope_content_hash=item.scope_content_hash,
        policy_definition_hash=item.policy_definition_hash,
        as_of=fixture.clock.value,
    )
    assert original is not None
    latest = None if change == "revoked" else replace(original, owner_record_hash="b" * 64)
    if change not in {"revoked", "replaced"}:
        latest = original
    with (
        patch.object(DefinitionProvider, "get_exact", side_effect=[draft, current]) as definitions,
        patch.object(fixture.authorization, "get_exact", side_effect=[original, latest]),
        pytest.raises(R7SamplePolicyUnavailable),
    ):
        fixture.runtime.register.execute(_command(fixture))
    assert [call.kwargs["as_of"] for call in definitions.call_args_list] == [
        RECORDED_AT,
        fixture.clock.value,
    ]
    assert R7SamplePolicyApprovalReceiptModel._default_manager.count() == 0
    assert R7SamplePolicyModel._default_manager.count() == 0


@pytest.mark.django_db
def test_unchanged_registration_uses_final_server_time_without_outcome_history() -> None:
    fixture = _runtime()
    final_time = RECORDED_AT + timedelta(seconds=1)
    with patch.object(fixture.clock, "now", side_effect=[RECORDED_AT, final_time]):
        record = fixture.runtime.register.execute(_command(fixture))
    assert record.recorded_at == final_time
    assert record.authorization.approved_by == fixture.authorization.authorization.approved_by
    assert R7SamplePolicyApprovalReceiptModel._default_manager.count() == 1
    assert R7SamplePolicyModel._default_manager.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "final_time",
    [
        RECORDED_AT - timedelta(microseconds=1),
        RECORDED_AT.replace(tzinfo=None),
        RECORDED_AT + timedelta(days=1),
    ],
)
def test_registration_rejects_invalid_final_clock_or_expired_permission(
    final_time: datetime,
) -> None:
    fixture = _runtime()
    with (
        patch.object(fixture.clock, "now", side_effect=[RECORDED_AT, final_time]),
        pytest.raises(R7SamplePolicyUnavailable, match="clock or approval"),
    ):
        fixture.runtime.register.execute(_command(fixture))
    assert R7SamplePolicyApprovalReceiptModel._default_manager.count() == 0
    assert R7SamplePolicyModel._default_manager.count() == 0
