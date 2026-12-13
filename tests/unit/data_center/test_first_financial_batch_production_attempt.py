"""A later production first-ten attempt may only supersede a terminally failed, unpublished one."""

from __future__ import annotations

from dataclasses import dataclass, field
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.data_center.application.financial_first_batch_identity import (
    FIRST_BATCH_WORKFLOW,
    MAX_PRODUCTION_ATTEMPTS,
    production_attempt_of,
    production_attempt_workflow,
)
from apps.data_center.infrastructure import financial_first_batch_authority as authority
from apps.data_center.infrastructure.financial_first_batch_runtime import FirstFinancialBatch
from core.exceptions import DataValidationError

PRIOR_DIGEST = "a" * 64


def test_attempt_one_keeps_the_original_production_identity() -> None:
    """The first attempt reuses every existing workflow and approval identifier."""

    assert production_attempt_workflow(1) == FIRST_BATCH_WORKFLOW
    assert production_attempt_of(FIRST_BATCH_WORKFLOW) == 1
    assert authority._approval_id("production") == f"{FIRST_BATCH_WORKFLOW}:production"
    assert (
        authority._approval_id("production", production_attempt=1)
        == f"{FIRST_BATCH_WORKFLOW}:production"
    )


def test_later_attempts_have_distinct_bounded_round_trip_identities() -> None:
    """Each later attempt owns its own checkpoint and approval slot."""

    seen = set()
    for attempt in range(2, MAX_PRODUCTION_ATTEMPTS + 1):
        workflow = production_attempt_workflow(attempt)
        assert workflow != FIRST_BATCH_WORKFLOW and workflow not in seen
        assert production_attempt_of(workflow) == attempt
        assert authority._approval_id("production", production_attempt=attempt) == (
            f"{workflow}:production"
        )
        seen.add(workflow)
    for invalid in (0, -1, MAX_PRODUCTION_ATTEMPTS + 1):
        with pytest.raises(ValueError):
            production_attempt_workflow(invalid)
    for foreign in (
        f"{FIRST_BATCH_WORKFLOW}:retained",
        f"{FIRST_BATCH_WORKFLOW}:production-attempt-1",
        f"{FIRST_BATCH_WORKFLOW}:production-attempt-02",
        f"{FIRST_BATCH_WORKFLOW}:production-attempt-x",
        "another-workflow",
    ):
        assert production_attempt_of(foreign) is None


def test_later_attempts_are_production_only_and_never_retain_sources() -> None:
    """Isolated recovery modes cannot borrow the production attempt slot."""

    with pytest.raises(DataValidationError):
        authority._approval_id("isolated", production_attempt=2)
    with pytest.raises(DataValidationError):
        authority._approval_id("production", uuid4(), production_attempt=2)
    with pytest.raises(DataValidationError):
        authority._approval_id("production", production_attempt=MAX_PRODUCTION_ATTEMPTS + 1)


@dataclass
class _Checkpoints:
    """Return one synthetic predecessor checkpoint by workflow id."""

    checkpoint: object | None
    requested: list[str] = field(default_factory=list)

    def get(self, workflow_id: str) -> object | None:
        """Record the lookup and return the configured checkpoint."""

        self.requested.append(workflow_id)
        return self.checkpoint


def _predecessor(**changes: object) -> SimpleNamespace:
    """Return a terminally failed attempt-one checkpoint matching its Owner record."""

    values: dict[str, object] = {
        "workflow_id": FIRST_BATCH_WORKFLOW,
        "status": "failed",
        "finished_at": "2026-12-12T13:36:23+00:00",
        "run_id": "3edd6242-cae9-4de5-823d-5d2af6c918ae",
        "binding": SimpleNamespace(environment="production"),
        "source_revision_sha256": PRIOR_DIGEST,
        "total_provider_request_budget": 20,
        "blocked_reason": "FINANCIAL_E1_PREFLIGHT_STATE_CHANGED",
        "evidence_count": 5,
        "observed_provider_requests": 10,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def _install(
    monkeypatch: pytest.MonkeyPatch, checkpoint: object | None, *, published: bool = False
) -> tuple[_Checkpoints, list[dict[str, object]]]:
    """Substitute the predecessor approval, checkpoint and publication readers."""

    checkpoints = _Checkpoints(checkpoint)
    calls: list[dict[str, object]] = []

    def prior_authority(environment: str, **kwargs: object) -> tuple[dict[str, object], str]:
        calls.append({"environment": environment, **kwargs})
        return {"maximum_physical_attempts": 20}, PRIOR_DIGEST

    monkeypatch.setattr(authority, "first_batch_authority", prior_authority)
    monkeypatch.setattr(
        authority, "DjangoFinancialCapacityCheckpointRepository", lambda: checkpoints
    )
    monkeypatch.setattr(
        authority,
        "CanonicalPublicationModel",
        SimpleNamespace(
            objects=SimpleNamespace(
                filter=lambda **kwargs: SimpleNamespace(exists=lambda: published)
            )
        ),
    )
    return checkpoints, calls


def test_a_failed_unpublished_attempt_is_sealed_into_its_successor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The successor record names the exact predecessor run, reason and spent requests."""

    checkpoints, calls = _install(monkeypatch, _predecessor())
    record = authority._superseded_production_attempt(2)

    assert checkpoints.requested == [FIRST_BATCH_WORKFLOW]
    assert calls == [
        {"environment": "production", "lock": True, "historical": True, "production_attempt": 1}
    ]
    assert record == {
        "production_attempt": 2,
        "superseded_attempt": {
            "attempt": 1,
            "workflow_id": FIRST_BATCH_WORKFLOW,
            "run_id": "3edd6242-cae9-4de5-823d-5d2af6c918ae",
            "status": "failed",
            "blocked_reason": "FINANCIAL_E1_PREFLIGHT_STATE_CHANGED",
            "evidence_count": 5,
            "observed_provider_requests": 10,
            "owner_record_sha256": PRIOR_DIGEST,
        },
    }


@pytest.mark.parametrize(
    "changes",
    (
        {"status": "running"},
        {"status": "partial"},
        {"finished_at": None},
        {"run_id": ""},
        {"workflow_id": production_attempt_workflow(2)},
        {"binding": SimpleNamespace(environment="isolated")},
        {"source_revision_sha256": "b" * 64},
        {"total_provider_request_budget": 18},
    ),
)
def test_only_a_terminally_failed_matching_attempt_can_be_superseded(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, object]
) -> None:
    """A running, completed, foreign or differently approved predecessor stays blocking."""

    _install(monkeypatch, _predecessor(**changes))
    with pytest.raises(DataValidationError, match="terminally failed"):
        authority._superseded_production_attempt(2)


def test_a_missing_or_published_predecessor_blocks_a_later_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No later attempt may start without a predecessor or after its publication."""

    _install(monkeypatch, None)
    with pytest.raises(DataValidationError, match="terminally failed"):
        authority._superseded_production_attempt(2)
    _install(monkeypatch, _predecessor(), published=True)
    with pytest.raises(DataValidationError, match="terminally failed"):
        authority._superseded_production_attempt(2)


def test_runtime_checkpoint_follows_the_approved_attempt() -> None:
    """Each attempt writes its own durable checkpoint; recovery modes keep theirs."""

    runtime = FirstFinancialBatch.__new__(FirstFinancialBatch)
    runtime.retained_source_run = None
    runtime._reviewed_replay = False
    for attempt in (1, 2, 3):
        runtime._production_attempt = attempt
        assert runtime.checkpoint_id() == production_attempt_workflow(attempt)


@pytest.mark.parametrize(
    "options",
    (
        {"environment": "isolated", "production_attempt": 2},
        {"environment": "production", "production_attempt": 0},
        {
            "environment": "production",
            "production_attempt": 2,
            "recover_from": "3edd6242-cae9-4de5-823d-5d2af6c918ae",
        },
    ),
)
def test_command_rejects_attempts_outside_a_fresh_production_run(
    options: dict[str, object],
) -> None:
    """The command refuses before touching any database."""

    with pytest.raises(CommandError):
        call_command(
            "run_first_financial_batch",
            "run",
            candidate_sha="a" * 40,
            stdout=StringIO(),
            **options,
        )
