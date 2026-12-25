"""Local deterministic checks for first-winner replay with distinct clocks."""

from datetime import datetime, timedelta

import pytest

from apps.research.application.evidence_operator_spec_lifecycle import (
    ActivateEvidenceOperatorSpec,
    EvidenceOperatorSpecConflict,
    EvidenceOperatorSpecUnavailable,
)
from apps.research.domain.evidence_operator_spec_lifecycle import (
    ActivatedEvidenceOperatorSpec,
)
from apps.research.infrastructure.evidence_operator_spec_lifecycle_repository import (
    DjangoEvidenceOperatorSpecLifecycleRepository,
)
from apps.risk_center.application.evidence_operator_spec_approval import (
    ApproveEvidenceOperatorSpec,
    EvidenceOperatorSpecApprovalConflict,
    EvidenceOperatorSpecApprovalUnavailable,
)
from apps.risk_center.domain.evidence_operator_spec_approval import (
    EvidenceOperatorSpecApprovalRecord,
)
from apps.risk_center.infrastructure.evidence_operator_spec_approval_repository import (
    DjangoEvidenceOperatorSpecApprovalRepository,
)
from tests.unit.research import test_evidence_operator_spec_lifecycle as research
from tests.unit.risk_center import test_evidence_operator_spec_approval as risk


class Clock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def now(self) -> datetime:
        return self.value


class ResearchRaceRepository(DjangoEvidenceOperatorSpecLifecycleRepository):
    different_approval = False
    future_winner = False
    tampered_winner = False
    advance_clock: Clock | None = None
    finish_at: datetime | None = None

    def append_graph(self, record: ActivatedEvidenceOperatorSpec) -> ActivatedEvidenceOperatorSpec:
        approval = (
            research._approval(record.definition, version="other").to_receipt()
            if self.different_approval
            else record.approval
        )
        winner = ActivatedEvidenceOperatorSpec.create(
            definition=record.definition,
            approval=approval,
            recorded_at=record.recorded_at
            + timedelta(microseconds=1 if self.future_winner or self.advance_clock else -1),
        )
        if self.advance_clock is not None:
            self.advance_clock.value = winner.recorded_at
        if self.tampered_winner:
            object.__setattr__(winner, "content_hash", "f" * 64)
            return winner
        if self.future_winner:
            return winner
        super().append_graph(winner)
        persisted = super().append_graph(record)
        if self.advance_clock is not None and self.finish_at is not None:
            self.advance_clock.value = self.finish_at
        return persisted


class RiskRaceRepository(DjangoEvidenceOperatorSpecApprovalRepository):
    different_actor = False
    different_subject = False
    future_winner = False
    tampered_winner = False
    advance_clock: Clock | None = None
    finish_at: datetime | None = None

    def append(
        self, approval: EvidenceOperatorSpecApprovalRecord, *, recorded_at: datetime
    ) -> EvidenceOperatorSpecApprovalRecord:
        winner = EvidenceOperatorSpecApprovalRecord.create(
            approval_id=approval.approval_id,
            approval_version=approval.approval_version,
            subject=(
                risk._subject(subject_id="other-subject", definition_hash=risk.HASH_B)
                if self.different_subject
                else approval.subject
            ),
            approved_by=(
                risk._approver(actor_id="user:other", user_id=42)
                if self.different_actor
                else approval.approved_by
            ),
            issued_at=approval.issued_at
            + timedelta(microseconds=1 if self.future_winner or self.advance_clock else -1),
        )
        if self.advance_clock is not None:
            self.advance_clock.value = winner.issued_at
        if self.tampered_winner:
            object.__setattr__(winner, "content_hash", "f" * 64)
            return winner
        if self.future_winner:
            return winner
        super().append(winner, recorded_at=winner.issued_at)
        persisted = super().append(approval, recorded_at=recorded_at)
        if self.advance_clock is not None and self.finish_at is not None:
            self.advance_clock.value = self.finish_at
        return persisted


@pytest.mark.django_db(transaction=True)
def test_research_same_graph_with_earlier_winner_clock() -> None:
    definition = research._definition()
    approval = research._approval(definition)
    repository = ResearchRaceRepository(clock=Clock(research.NOW))
    service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([definition]),
        approval_query=research._ApprovalQuery([approval]),
        store=repository,
    )
    result = service.execute(research._command())
    assert result.recorded_at == research.NOW - timedelta(microseconds=1)
    assert result.approval.valid_until == approval.valid_until
    assert service.execute(research._command()) == result


@pytest.mark.django_db(transaction=True)
def test_risk_same_approval_with_earlier_winner_clock() -> None:
    subject = risk._subject()
    repository = RiskRaceRepository(clock=Clock(risk.RECORDED_AT))
    service = ApproveEvidenceOperatorSpec(
        subject_provider=risk.SubjectProvider([subject] * 4),
        repository=repository,
        actor=risk._approver(),
    )
    result = service.execute(risk._command())
    assert result.issued_at == risk.RECORDED_AT - timedelta(microseconds=1)
    assert result.valid_until == subject.valid_until
    assert service.execute(risk._command()) == result


@pytest.mark.django_db(transaction=True)
def test_research_different_approval_still_conflicts() -> None:
    definition = research._definition()
    repository = ResearchRaceRepository(clock=Clock(research.NOW))
    repository.different_approval = True
    service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([definition]),
        approval_query=research._ApprovalQuery([research._approval(definition)]),
        store=repository,
    )
    with pytest.raises(EvidenceOperatorSpecConflict):
        service.execute(research._command())


@pytest.mark.django_db(transaction=True)
def test_risk_different_actor_still_conflicts() -> None:
    subject = risk._subject()
    repository = RiskRaceRepository(clock=Clock(risk.RECORDED_AT))
    repository.different_actor = True
    service = ApproveEvidenceOperatorSpec(
        subject_provider=risk.SubjectProvider([subject, subject]),
        repository=repository,
        actor=risk._approver(),
    )
    with pytest.raises(EvidenceOperatorSpecApprovalConflict):
        service.execute(risk._command())


@pytest.mark.django_db(transaction=True)
def test_risk_different_subject_still_conflicts() -> None:
    subject = risk._subject()
    repository = RiskRaceRepository(clock=Clock(risk.RECORDED_AT))
    repository.different_subject = True
    service = ApproveEvidenceOperatorSpec(
        subject_provider=risk.SubjectProvider([subject, subject]),
        repository=repository,
        actor=risk._approver(),
    )
    with pytest.raises(EvidenceOperatorSpecApprovalConflict):
        service.execute(risk._command())


@pytest.mark.django_db(transaction=True)
def test_research_future_winner_still_conflicts() -> None:
    definition = research._definition()
    repository = ResearchRaceRepository(clock=Clock(research.NOW))
    repository.future_winner = True
    service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([definition]),
        approval_query=research._ApprovalQuery([research._approval(definition)]),
        store=repository,
    )
    with pytest.raises(EvidenceOperatorSpecConflict):
        service.execute(research._command())


@pytest.mark.django_db(transaction=True)
def test_risk_future_winner_still_conflicts() -> None:
    subject = risk._subject()
    repository = RiskRaceRepository(clock=Clock(risk.RECORDED_AT))
    repository.future_winner = True
    service = ApproveEvidenceOperatorSpec(
        subject_provider=risk.SubjectProvider([subject, subject]),
        repository=repository,
        actor=risk._approver(),
    )
    with pytest.raises(EvidenceOperatorSpecApprovalConflict):
        service.execute(risk._command())


@pytest.mark.django_db(transaction=True)
def test_risk_expired_write_replay_rejected_without_renewal() -> None:
    subject = risk._subject()
    clock = Clock(risk.RECORDED_AT)
    repository = DjangoEvidenceOperatorSpecApprovalRepository(clock=clock)
    service = ApproveEvidenceOperatorSpec(
        subject_provider=risk.SubjectProvider([subject] * 4),
        repository=repository,
        actor=risk._approver(),
    )
    first = service.execute(risk._command())
    clock.value = subject.valid_until
    with pytest.raises(EvidenceOperatorSpecApprovalUnavailable):
        service.execute(risk._command())
    assert (
        repository.get_approval_winner(
            approval_id=first.approval_id,
            approval_version=first.approval_version,
            as_of=clock.value,
        )
        == first
    )
    assert (
        repository.get_for_definition(
            approval_id=first.approval_id,
            approval_version=first.approval_version,
            operator_id=subject.operator_id,
            operator_version=subject.operator_version,
            definition_hash=subject.definition_hash,
            supersedes_activation_hash=subject.supersedes_activation_hash,
            as_of=clock.value,
        )
        is None
    )


@pytest.mark.django_db(transaction=True)
def test_research_expired_write_replay_rejected_without_renewal() -> None:
    definition = research._definition()
    approval = research._approval(definition)
    clock = Clock(research.NOW)
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(clock=clock)
    service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([definition]),
        approval_query=research._ApprovalQuery([approval]),
        store=repository,
    )
    first = service.execute(research._command())
    clock.value = approval.valid_until
    with pytest.raises(EvidenceOperatorSpecUnavailable):
        service.execute(research._command())
    assert (
        repository.get_exact(
            operator_id=first.operator_spec.operator_id,
            operator_version=first.operator_spec.operator_version,
            as_of=clock.value,
        )
        == first
    )
    with pytest.raises(EvidenceOperatorSpecUnavailable):
        repository.get_active(operator_id=first.operator_spec.operator_id, as_of=clock.value)


@pytest.mark.django_db(transaction=True)
def test_research_tampered_winner_still_conflicts() -> None:
    definition = research._definition()
    repository = ResearchRaceRepository(clock=Clock(research.NOW))
    repository.tampered_winner = True
    service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([definition]),
        approval_query=research._ApprovalQuery([research._approval(definition)]),
        store=repository,
    )
    with pytest.raises(EvidenceOperatorSpecConflict):
        service.execute(research._command())


@pytest.mark.django_db(transaction=True)
def test_risk_tampered_winner_still_conflicts() -> None:
    subject = risk._subject()
    repository = RiskRaceRepository(clock=Clock(risk.RECORDED_AT))
    repository.tampered_winner = True
    service = ApproveEvidenceOperatorSpec(
        subject_provider=risk.SubjectProvider([subject, subject]),
        repository=repository,
        actor=risk._approver(),
    )
    with pytest.raises(EvidenceOperatorSpecApprovalConflict):
        service.execute(risk._command())


@pytest.mark.django_db(transaction=True)
def test_research_later_winner_visible_before_return_is_reused() -> None:
    definition = research._definition()
    approval = research._approval(definition)
    clock = Clock(research.NOW)
    repository = ResearchRaceRepository(clock=clock)
    repository.advance_clock = clock
    service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([definition]),
        approval_query=research._ApprovalQuery([approval]),
        store=repository,
    )
    result = service.execute(research._command())
    assert result.recorded_at == research.NOW + timedelta(microseconds=1)
    assert result.approval.valid_until == approval.valid_until


@pytest.mark.django_db(transaction=True)
def test_risk_later_winner_visible_before_return_is_reused() -> None:
    subject = risk._subject()
    clock = Clock(risk.RECORDED_AT)
    repository = RiskRaceRepository(clock=clock)
    repository.advance_clock = clock
    service = ApproveEvidenceOperatorSpec(
        subject_provider=risk.SubjectProvider([subject, subject]),
        repository=repository,
        actor=risk._approver(),
    )
    result = service.execute(risk._command())
    assert result.issued_at == risk.RECORDED_AT + timedelta(microseconds=1)
    assert result.valid_until == subject.valid_until


@pytest.mark.django_db(transaction=True)
def test_research_expiry_during_append_rejects() -> None:
    definition = research._definition()
    approval = research._approval(definition)
    clock = Clock(research.NOW)
    repository = ResearchRaceRepository(clock=clock)
    repository.advance_clock = clock
    repository.finish_at = approval.valid_until
    service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([definition]),
        approval_query=research._ApprovalQuery([approval]),
        store=repository,
    )
    with pytest.raises(EvidenceOperatorSpecUnavailable):
        service.execute(research._command())
    assert (
        repository.get_exact(
            operator_id=definition.operator_spec.operator_id,
            operator_version=definition.operator_spec.operator_version,
            as_of=clock.value,
        )
        is None
    )


@pytest.mark.django_db(transaction=True)
def test_risk_expiry_during_append_rejects() -> None:
    subject = risk._subject()
    clock = Clock(risk.RECORDED_AT)
    repository = RiskRaceRepository(clock=clock)
    repository.advance_clock = clock
    repository.finish_at = subject.valid_until
    service = ApproveEvidenceOperatorSpec(
        subject_provider=risk.SubjectProvider([subject, subject]),
        repository=repository,
        actor=risk._approver(),
    )
    with pytest.raises(EvidenceOperatorSpecApprovalUnavailable):
        service.execute(risk._command())
    command = risk._command()
    assert (
        repository.get_approval_winner(
            approval_id=command.approval_id,
            approval_version=command.approval_version,
            as_of=clock.value,
        )
        is None
    )


@pytest.mark.django_db(transaction=True)
def test_research_superseded_write_replay_rejects() -> None:
    clock = Clock(research.NOW)
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(clock=clock)
    root_definition = research._definition()
    root_approval = research._approval(root_definition)
    root_service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([root_definition]),
        approval_query=research._ApprovalQuery([root_approval]),
        store=repository,
    )
    root = root_service.execute(research._command())
    clock.value += timedelta(seconds=1)
    child_definition = research._definition(version="v2", supersedes=root.content_hash)
    child_service = ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([child_definition]),
        approval_query=research._ApprovalQuery(
            [research._approval(child_definition, version="v2")]
        ),
        store=repository,
    )
    child = child_service.execute(research._command(version="v2"))
    with pytest.raises(EvidenceOperatorSpecConflict):
        root_service.execute(research._command())
    assert (
        repository.get_active(operator_id=root.operator_spec.operator_id, as_of=clock.value)
        == child
    )
    assert (
        repository.get_exact(
            operator_id=root.operator_spec.operator_id,
            operator_version=root.operator_spec.operator_version,
            as_of=clock.value,
        )
        == root
    )
