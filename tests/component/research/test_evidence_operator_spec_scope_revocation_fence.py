"""Local SQLite check for a stale scope selector after a revoked successor."""

import pytest

from apps.research.application.evidence_scope import (
    EvidenceScopeAuthorizer,
    EvidenceScopeUnavailable,
)
from apps.research.application.evidence_scope_source_v1 import (
    GetCurrentEvidenceScopeSourceV1,
)
from apps.research.application.evidence_scope_source_v1_provider import (
    EvidenceScopeSourceV1Provider,
)
from apps.research.infrastructure.evidence_models import EvidenceScopeSourceV1Model
from apps.research.infrastructure.evidence_scope_source_v1_repository import (
    DjangoEvidenceScopeSourceV1Repository,
    _build_evidence_scope_source_v1_store,
)
from tests.component.research import test_evidence_scope_source_v1_repository as source
from tests.support.isolated_schema import isolated_schema
from tests.unit.research import test_evidence_scope_source_v1_provider as selector


@pytest.mark.django_db(transaction=True)
def test_old_selector_cannot_read_after_revoked_successor() -> None:
    root = source._source()
    revoked = source._source(version="v2", previous=root, status="revoked")
    clock = source._Clock(revoked.recorded_at)
    with isolated_schema((EvidenceScopeSourceV1Model,), clear_existing_rows=False):
        store = _build_evidence_scope_source_v1_store(clock=clock)
        reader = DjangoEvidenceScopeSourceV1Repository(clock=clock)
        provider = EvidenceScopeSourceV1Provider(
            reader=GetCurrentEvidenceScopeSourceV1(reader),
            selectors=selector._Selectors(selector._selector(root)),
        )
        authorizer = EvidenceScopeAuthorizer(provider)
        with store.atomic():
            store.append_root(root)
        assert authorizer.require(artifact=root.artifact, as_of=root.recorded_at).status == "active"
        with store.atomic():
            store.append_successor(root, revoked)
        assert (
            reader.get_winner(
                source_id=root.source_id,
                source_version=root.source_version,
                as_of=revoked.recorded_at,
            )
            == root
        )
        with pytest.raises(EvidenceScopeUnavailable):
            authorizer.require(artifact=root.artifact, as_of=revoked.recorded_at)
