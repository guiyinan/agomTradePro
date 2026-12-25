"""Reject a server clock that moves backwards while a write is in progress."""

from dataclasses import replace
from datetime import timedelta

import pytest

from apps.research.application.evidence_operator_spec_lifecycle import (
    ActivateEvidenceOperatorSpec,
    EvidenceOperatorSpecUnavailable,
)
from apps.research.infrastructure.evidence_operator_spec_lifecycle_repository import (
    DjangoEvidenceOperatorSpecLifecycleRepository,
)
from apps.risk_center.application.evidence_operator_spec_approval import (
    ApproveEvidenceOperatorSpec,
    EvidenceOperatorSpecApprovalUnavailable,
    RegisterEvidenceOperatorSpecApprovalSubject,
)
from apps.risk_center.infrastructure.evidence_operator_spec_approval_repository import (
    DjangoEvidenceOperatorSpecApprovalRepository,
)
from tests.unit.research import test_evidence_operator_spec_lifecycle as research
from tests.unit.risk_center import test_evidence_operator_spec_approval as risk
from tests.unit.risk_center import test_evidence_operator_spec_subject_registration as registration


class Clock:
    def __init__(self, now):
        self.value = now

    def now(self):
        return self.value


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["activate", "approve", "register"])
@pytest.mark.parametrize("phase", ["provider", "append", "replay"])
def test_clock_cannot_fall_from_t10_to_t5(mode, phase):
    base = {
        "activate": research.NOW,
        "approve": risk.RECORDED_AT,
        "register": registration.RECORDED_AT,
    }[mode]
    clock = Clock(base)
    t10, t5 = base + timedelta(seconds=10), base + timedelta(seconds=5)

    class ResearchRepository(DjangoEvidenceOperatorSpecLifecycleRepository):
        def get_exact(self, **kwargs):
            result = super().get_exact(**kwargs)
            if phase in ("provider", "replay"):
                clock.value = t10
            return result

        def append_graph(self, record):
            result = super().append_graph(record)
            if phase == "append":
                clock.value = t5
            return result

    class RiskRepository(DjangoEvidenceOperatorSpecApprovalRepository):
        def get_approval_winner(self, **kwargs):
            result = super().get_approval_winner(**kwargs)
            if mode == "approve" and phase in ("provider", "replay"):
                clock.value = t10
            return result

        def get_subject_winner(self, **kwargs):
            result = super().get_subject_winner(**kwargs)
            if mode == "register" and phase in ("provider", "replay"):
                clock.value = t10
            return result

        def append(self, record, *, recorded_at):
            result = super().append(record, recorded_at=recorded_at)
            if phase == "append":
                clock.value = t5
            return result

        def append_subject(self, subject, *, recorded_at):
            result = super().append_subject(subject, recorded_at=recorded_at)
            if phase == "append":
                clock.value = t5
            return result

    if mode == "activate":
        definition = research._definition()
        approval = replace(research._approval(definition), valid_until=base + timedelta(seconds=20))

        def execute(repository, drift):
            class Provider(research._DefinitionProvider):
                def get_exact(self, **kwargs):
                    result = super().get_exact(**kwargs)
                    if drift and self.calls == 2:
                        clock.value = t5 if phase in ("provider", "replay") else t10
                    return result

            return ActivateEvidenceOperatorSpec(
                definition_provider=Provider([definition]),
                approval_query=research._ApprovalQuery([approval]),
                store=repository,
            ).execute(research._command())

        seed = DjangoEvidenceOperatorSpecLifecycleRepository(clock=clock)
        repository = ResearchRepository(clock=clock)
        error = EvidenceOperatorSpecUnavailable

        def exists():
            return seed.get_exact(
                operator_id=definition.operator_spec.operator_id,
                operator_version=definition.operator_spec.operator_version,
                as_of=t10,
            )

    elif mode == "approve":
        subject = risk._subject(valid_until=base + timedelta(seconds=20))

        def execute(repository, drift):
            class Provider(risk.SubjectProvider):
                def get_exact(self, **kwargs):
                    result = super().get_exact(**kwargs)
                    if drift and not self.values:
                        clock.value = t5 if phase in ("provider", "replay") else t10
                    return result

            return ApproveEvidenceOperatorSpec(
                subject_provider=Provider([subject] * 2),
                repository=repository,
                actor=risk._approver(),
            ).execute(risk._command())

        seed = DjangoEvidenceOperatorSpecApprovalRepository(clock=clock)
        repository = RiskRepository(clock=clock)
        error = EvidenceOperatorSpecApprovalUnavailable

        def exists():
            return seed.get_approval_winner(
                approval_id=risk._command().approval_id,
                approval_version=risk._command().approval_version,
                as_of=t10,
            )

    else:
        definition = replace(registration._definition(), valid_until=base + timedelta(seconds=20))

        def execute(repository, drift):
            class Provider(registration.DefinitionProvider):
                def get_exact(self, **kwargs):
                    result = super().get_exact(**kwargs)
                    if drift and not self.values:
                        clock.value = t5 if phase in ("provider", "replay") else t10
                    return result

            return RegisterEvidenceOperatorSpecApprovalSubject(
                definition_provider=Provider([definition] * 2),
                repository=repository,
                actor=registration._actor(),
            ).execute(registration._command())

        seed = DjangoEvidenceOperatorSpecApprovalRepository(clock=clock)
        repository = RiskRepository(clock=clock)
        error = EvidenceOperatorSpecApprovalUnavailable

        def exists():
            return seed.get_subject_winner(
                subject_id=registration._command().subject_id,
                subject_version=registration._command().subject_version,
                as_of=t10,
            )

    first = execute(seed, False) if phase == "replay" else None
    with pytest.raises(error):
        execute(repository, True)
    clock.value = t10
    assert exists() == first
