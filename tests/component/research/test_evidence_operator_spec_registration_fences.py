"""Registration must not replay or commit after its definition expires."""

import pytest

from apps.risk_center.application.evidence_operator_spec_approval import (
    EvidenceOperatorSpecApprovalUnavailable,
    RegisterEvidenceOperatorSpecApprovalSubject,
)
from apps.risk_center.infrastructure.evidence_operator_spec_approval_repository import (
    DjangoEvidenceOperatorSpecApprovalRepository,
)
from tests.unit.risk_center import test_evidence_operator_spec_subject_registration as fixture


class Clock:
    def __init__(self, value):
        self.value = value

    def now(self):
        return self.value


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("when", ["replay", "append"])
def test_registration_expiry_fails_closed(when):
    definition = fixture._definition()
    clock = Clock(fixture.RECORDED_AT)

    class Repository(DjangoEvidenceOperatorSpecApprovalRepository):
        def append_subject(self, subject, *, recorded_at):
            result = super().append_subject(subject, recorded_at=recorded_at)
            if when == "append":
                clock.value = definition.valid_until
            return result

    repository = Repository(clock=clock)

    def execute():
        return RegisterEvidenceOperatorSpecApprovalSubject(
            definition_provider=fixture.DefinitionProvider([definition, definition]),
            repository=repository,
            actor=fixture._actor(),
        ).execute(fixture._command())

    if when == "replay":
        first = execute()
        clock.value = definition.valid_until
    with pytest.raises(EvidenceOperatorSpecApprovalUnavailable):
        execute()
    existing = repository.get_subject_winner(
        subject_id=fixture._command().subject_id,
        subject_version=fixture._command().subject_version,
        as_of=clock.value,
    )
    assert (existing == first) if when == "replay" else (existing is None)
