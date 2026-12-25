"""Guard the shared operator lock contract without opening PostgreSQL."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecUnavailable,
)
from apps.research.infrastructure import evidence_operator_spec_lifecycle_repository as research
from apps.risk_center.application.evidence_operator_spec_approval import (
    EvidenceOperatorSpecApprovalUnavailable,
)
from apps.risk_center.infrastructure import evidence_operator_spec_approval_repository as risk


class Cursor:
    def __init__(self, isolation):
        self.isolation = isolation
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, values=None):
        self.statements.append((statement, values))

    def fetchone(self):
        return (self.isolation,)


@pytest.mark.parametrize("isolation", ["read committed", "repeatable read", "serializable"])
def test_both_writers_share_key_and_reject_unsafe_snapshots(monkeypatch, isolation):
    cursors = []
    for module, repository, error in (
        (
            research,
            research.DjangoEvidenceOperatorSpecLifecycleRepository,
            EvidenceOperatorSpecUnavailable,
        ),
        (
            risk,
            risk.DjangoEvidenceOperatorSpecApprovalRepository,
            EvidenceOperatorSpecApprovalUnavailable,
        ),
    ):
        cursor = Cursor(isolation)
        cursors.append(cursor)
        connection = SimpleNamespace(
            in_atomic_block=True, vendor="postgresql", cursor=lambda cursor=cursor: cursor
        )
        monkeypatch.setattr(module, "connections", {"default": connection})
        monkeypatch.setattr(module.transaction, "atomic", lambda **kwargs: nullcontext())
        if isolation == "read committed":
            repository().lock_operator("scenario-probability")
        else:
            with pytest.raises(error, match="READ COMMITTED"):
                repository().lock_operator("scenario-probability")
    if isolation == "read committed":
        assert cursors[0].statements == cursors[1].statements
        assert cursors[0].statements[0][0] == "SHOW transaction_isolation"
        assert cursors[0].statements[1][0] == "SELECT pg_advisory_xact_lock(%s)"
    else:
        assert all(len(cursor.statements) == 1 for cursor in cursors)
