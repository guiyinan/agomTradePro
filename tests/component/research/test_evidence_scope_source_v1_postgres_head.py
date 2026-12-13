"""Isolated PostgreSQL checks for temporal Evidence scope selection after succession."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from apps.research.application.evidence_scope_source_v1 import (
    GetCurrentEvidenceScopeSourceV1,
    GetCurrentEvidenceScopeSourceV1Command,
)
from apps.research.domain.evidence_scope_source_v1 import EvidenceScopeSourceV1
from apps.research.infrastructure.evidence_scope_source_v1_repository import (
    _build_evidence_scope_source_v1_store,
)
from tests.component.research import test_evidence_scope_source_v1_postgres_concurrency as harness

# Reuse both opt-in fixtures, including the empty-database and loopback checks.
_evidence_schema = harness._evidence_schema
_clear_rows = harness._clear_rows

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("revoked", [False, True], ids=["expired", "revoked"])
def test_invalid_head_does_not_reactivate_a_still_valid_predecessor(revoked: bool) -> None:
    """Historical reads keep the old version, but current reads cannot fall back."""

    store = _build_evidence_scope_source_v1_store(clock=harness._Clock())
    current = GetCurrentEvidenceScopeSourceV1(store)

    def select(source: EvidenceScopeSourceV1, at: datetime) -> EvidenceScopeSourceV1 | None:
        return current.execute(
            GetCurrentEvidenceScopeSourceV1Command(
                source_id=source.source_id,
                source_version=source.source_version,
                expected_content_hash=source.content_hash,
                as_of=at,
            )
        )

    root = harness._source(validity=timedelta(hours=1))
    child = harness._source(previous=root, version="v2", validity=timedelta(minutes=5))
    if revoked:
        child = replace(child, status="revoked", content_hash="")
    with store.atomic():
        store.append_root(root)
        store.append_successor(root, child)

    assert select(root, child.recorded_at - timedelta(microseconds=1)) == root
    assert select(root, child.recorded_at) is None
    if not revoked:
        assert select(child, child.valid_until - timedelta(microseconds=1)) == child

    cutoff = child.recorded_at if revoked else child.valid_until
    assert root.is_temporally_current_at(cutoff)
    assert store.get_current_head(source_id=root.source_id, as_of=cutoff) == child
    assert select(child, cutoff) is None
    assert select(root, cutoff) is None
