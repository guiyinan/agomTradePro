"""Local regressions for delayed head reads and the operator lock boundary."""

from datetime import datetime, timedelta

import pytest

from apps.research.application.evidence_operator_spec_lifecycle import (
    ActivateEvidenceOperatorSpec,
    EvidenceOperatorSpecConflict,
    EvidenceOperatorSpecUnavailable,
)
from apps.research.domain.evidence_operator_spec_lifecycle import ActivatedEvidenceOperatorSpec
from apps.research.infrastructure.evidence_operator_spec_lifecycle_repository import (
    DjangoEvidenceOperatorSpecLifecycleRepository,
)
from tests.unit.research import test_evidence_operator_spec_lifecycle as fixtures


class Clock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def now(self) -> datetime:
        return self.value


class SlowHeadRepository(DjangoEvidenceOperatorSpecLifecycleRepository):
    def __init__(self, clock: Clock, expires_at: datetime) -> None:
        super().__init__(clock=clock)
        self.clock = clock
        self.expires_at = expires_at
        self.head_reads = 0

    def get_head(
        self, *, operator_id: str, as_of: datetime
    ) -> ActivatedEvidenceOperatorSpec | None:
        result = super().get_head(operator_id=operator_id, as_of=as_of)
        self.head_reads += 1
        if self.head_reads == 2:
            self.clock.value = self.expires_at
        return result


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("replay", [False, True])
def test_expiry_after_final_head_read_rolls_back_or_rejects(replay: bool) -> None:
    definition = fixtures._definition()
    approval = fixtures._approval(definition)
    clock = Clock(fixtures.NOW)
    if replay:
        seed = DjangoEvidenceOperatorSpecLifecycleRepository(clock=clock)
        ActivateEvidenceOperatorSpec(
            definition_provider=fixtures._DefinitionProvider([definition]),
            approval_query=fixtures._ApprovalQuery([approval]),
            store=seed,
        ).execute(fixtures._command())
    repository = SlowHeadRepository(clock, approval.valid_until)
    service = ActivateEvidenceOperatorSpec(
        definition_provider=fixtures._DefinitionProvider([definition]),
        approval_query=fixtures._ApprovalQuery([approval]),
        store=repository,
    )
    with pytest.raises(EvidenceOperatorSpecUnavailable):
        service.execute(fixtures._command())
    existing = repository.get_exact(
        operator_id=definition.operator_spec.operator_id,
        operator_version=definition.operator_spec.operator_version,
        as_of=clock.value,
    )
    assert (existing is not None) == replay


class InterleavedStore(fixtures._Store):
    def __init__(
        self, root: ActivatedEvidenceOperatorSpec, child: ActivatedEvidenceOperatorSpec
    ) -> None:
        super().__init__([root], now=fixtures.NOW + timedelta(seconds=1))
        self.child = child
        self.locked = False
        self.head_reads = 0

    def _commit_child(self) -> None:
        if self.child not in self.records:
            self.records.append(self.child)
            self.clock = self.child.recorded_at

    def lock_operator(self, operator_id: str) -> None:
        assert operator_id == self.child.operator_spec.operator_id
        self._commit_child()
        self.locked = True

    def get_head(
        self, *, operator_id: str, as_of: datetime
    ) -> ActivatedEvidenceOperatorSpec | None:
        self.head_reads += 1
        if self.head_reads == 2 and not self.locked:
            self._commit_child()
        return super().get_head(operator_id=operator_id, as_of=as_of)


def test_child_committed_while_waiting_prevents_root_write_replay() -> None:
    definition = fixtures._definition()
    approval = fixtures._approval(definition)
    root = ActivatedEvidenceOperatorSpec.create(
        definition=definition, approval=approval.to_receipt(), recorded_at=fixtures.NOW
    )
    child_definition = fixtures._definition(version="v2", supersedes=root.content_hash)
    child = ActivatedEvidenceOperatorSpec.create(
        definition=child_definition,
        approval=fixtures._approval(child_definition, version="v2").to_receipt(),
        recorded_at=fixtures.NOW + timedelta(seconds=1, microseconds=1),
    )
    store = InterleavedStore(root, child)
    service = ActivateEvidenceOperatorSpec(
        definition_provider=fixtures._DefinitionProvider([definition]),
        approval_query=fixtures._ApprovalQuery([approval]),
        store=store,
    )
    with pytest.raises(EvidenceOperatorSpecConflict):
        service.execute(fixtures._command())
