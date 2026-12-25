"""Exercise the actual operator grant and terminal revocation workflow."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.research.application.evidence_definition_workflow import ReadBinding
from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecUnavailable,
)
from apps.research.evidence_composition import (
    change_definition_grant,
    read_evidence_scope_source_head,
)
from apps.research.infrastructure.evidence_models import EvidenceScopeSourceV1Model
from tests.support.isolated_schema import isolated_schema
from tests.unit.research import test_evidence_operator_spec_lifecycle as research


def assert_terminal_revocation():
    spec = research._definition().operator_spec
    binding = ReadBinding(
        authority_hash="b" * 64,
        owner_id="synthetic-owner",
        tenant_id="synthetic-tenant",
        actor_id="synthetic-actor",
        account_id="synthetic-account",
        artifact=spec.artifact_ref,
        valid_until=timezone.now() + timedelta(hours=1),
    )
    granted = change_definition_grant(binding, revoke_hash=None, using="default")
    assert change_definition_grant(binding, revoke_hash=None, using="default") == granted
    revoked = change_definition_grant(binding, revoke_hash=granted.content_hash, using="default")
    assert revoked.status == "revoked"
    assert (
        change_definition_grant(binding, revoke_hash=granted.content_hash, using="default")
        == revoked
    )
    with pytest.raises(EvidenceOperatorSpecUnavailable):
        change_definition_grant(binding, revoke_hash=None, using="default")
    assert (
        read_evidence_scope_source_head(
            source_id=binding.source_id, as_of=timezone.now(), using="default"
        )
        == revoked
    )


@pytest.mark.django_db(transaction=True)
def test_terminal_operator_grant_cannot_be_reissued():
    with isolated_schema((EvidenceScopeSourceV1Model,), clear_existing_rows=False):
        assert_terminal_revocation()
