"""Check grant expiry at the outer boundary while allowing terminal revocation."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import connection

from core.integration import evidence_definition_workflow as workflow
from tests.unit.research import test_evidence_operator_spec_lifecycle as research


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("revoke", [False, True])
def test_grant_deadline_after_write_does_not_block_revocation(monkeypatch, revoke):
    base = research.NOW
    clock = SimpleNamespace(value=base)
    current = SimpleNamespace(
        authentication=SimpleNamespace(user_id=7),
        authority=SimpleNamespace(content_hash="scope"),
        valid_until=base + timedelta(days=2),
    )
    active = SimpleNamespace(
        operator_spec=SimpleNamespace(operator_version="v1", valid_until=base + timedelta(days=2)),
        approval=SimpleNamespace(
            approval_id="a",
            approval_version="v1",
            owner_record_hash="hash",
            valid_until=base + timedelta(days=2),
        ),
        content_hash="active",
        is_active_at=lambda now: now < base + timedelta(days=2),
    )
    source = SimpleNamespace(source_id="source", valid_until=base + timedelta(seconds=5))
    record = SimpleNamespace(
        approved_by=SimpleNamespace(user_id=7), subject=SimpleNamespace(subject_id="subject")
    )
    binding = SimpleNamespace(source_id="source", matches=lambda row, now: now < row.valid_until)

    def with_current(command, operation):
        return operation(current)

    def change(*args, **kwargs):
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO evid_grant_deadline (value) VALUES (1)")
        clock.value = base + timedelta(seconds=10)
        return source

    authority = SimpleNamespace(facade=SimpleNamespace(with_current=with_current), command=object())
    monkeypatch.setattr(workflow.timezone, "now", lambda: clock.value)
    monkeypatch.setattr(workflow, "_selector", lambda: "selector")
    monkeypatch.setattr(workflow.reads, "_request_authority", lambda **kw: authority)
    monkeypatch.setattr(workflow, "lock_evidence_operator_spec", lambda **kw: None)
    monkeypatch.setattr(workflow, "active_definition", lambda **kw: active)
    monkeypatch.setattr(workflow, "_subject_id", lambda *args: "subject")
    monkeypatch.setattr(
        workflow,
        "build_evidence_operator_spec_approval_repository",
        lambda **kw: SimpleNamespace(get_exact_by_hash=lambda **kw: record),
    )
    monkeypatch.setattr(workflow.reads, "operator_read_binding", lambda *args: binding)
    monkeypatch.setattr(workflow, "change_definition_grant", change)
    monkeypatch.setattr(
        workflow, "read_evidence_scope_source_head", lambda **kw: source, raising=False
    )

    def execute():
        return workflow.change_operator_access(
            authenticated_user=object(),
            operator_id="op",
            operator_version="v1",
            activation_hash="active",
            revoke_hash="revoked" if revoke else None,
        )

    with connection.cursor() as cursor:
        cursor.execute("DROP TABLE IF EXISTS evid_grant_deadline")
        cursor.execute("CREATE TEMP TABLE evid_grant_deadline (value integer NOT NULL)")
    if revoke:
        assert execute() is source
    else:
        with pytest.raises(workflow.EvidenceOperatorSpecUnavailable):
            execute()
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM evid_grant_deadline")
        assert cursor.fetchone()[0] == int(revoke)
        cursor.execute("DROP TABLE evid_grant_deadline")
