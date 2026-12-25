"""Exercise the real HTTP workflow boundary with a delayed authority facade."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import connection

from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecUnavailable,
)
from apps.risk_center.application.evidence_operator_spec_approval import (
    ApproveEvidenceOperatorSpecCommand,
    EvidenceOperatorSpecApprovalUnavailable,
)
from apps.risk_center.domain.evidence_operator_spec_approval import (
    EvidenceOperatorSpecApprovalRecord,
    EvidenceOperatorSpecApprovalSubject,
)
from core.integration import evidence_definition_workflow as workflow
from tests.unit.research import test_evidence_operator_spec_lifecycle as research
from tests.unit.risk_center import test_evidence_operator_spec_approval as risk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "mode,fault",
    [
        ("approve", "none"),
        ("approve", "expiry"),
        ("approve", "actor"),
        ("approve", "revocation"),
        ("approve", "stored"),
        ("approve", "selector"),
        ("activate", "none"),
        ("activate", "expiry"),
        ("activate", "actor"),
        ("activate", "revocation"),
        ("activate", "head"),
        ("activate", "selector"),
        ("activate", "head_read_expiry"),
    ],
)
def test_outer_workflow_rechecks_after_facade(monkeypatch, mode, fault):
    now = research.NOW
    definition = research._definition()
    spec = definition.operator_spec
    subject = EvidenceOperatorSpecApprovalSubject.create(
        subject_id="synthetic-subject",
        subject_version="v1",
        operator_id=spec.operator_id,
        operator_version=spec.operator_version,
        definition_hash=definition.content_hash,
        supersedes_activation_hash=None,
        requested_by=risk._requester(),
        requested_at=now - timedelta(hours=1),
        valid_until=now + timedelta(days=1),
    )
    record = EvidenceOperatorSpecApprovalRecord.create(
        approval_id="synthetic-approval",
        approval_version="v1",
        subject=subject,
        approved_by=risk._approver(),
        issued_at=now,
    )
    state = SimpleNamespace(now=now, revoked=False, stored=True, head=True, selector="current")
    current = SimpleNamespace(
        authentication=SimpleNamespace(user_id=41), valid_until=now + timedelta(days=2)
    )
    activation = SimpleNamespace(
        operator_spec=spec,
        approval=SimpleNamespace(owner_record_hash=record.content_hash),
        is_active_at=lambda at: now <= at < subject.valid_until,
    )
    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMP TABLE evid_http_fence (value integer NOT NULL)")

    def write(value):
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO evid_http_fence (value) VALUES (1)")
        return value

    def after_operation():
        if fault == "expiry":
            state.now = subject.valid_until
        elif fault == "actor":
            current.authentication.user_id = 99
        elif fault == "revocation":
            state.revoked = True
        elif fault == "stored":
            state.stored = False
        elif fault == "head":
            state.head = False
        elif fault == "selector":
            state.selector = "changed"

    def with_current(command, operation):
        result = operation(current)
        after_operation()
        return result

    def checked(owner, subject_id, subject_version, using, *, as_of=None):
        assert owner is current and subject_id == subject.subject_id
        assert subject_version == subject.subject_version
        if state.revoked:
            raise workflow.EvidenceOperatorSpecUnavailable("Synthetic revoked scope")
        return workflow.Submission(spec, subject)

    def active_definition(**kwargs):
        if fault == "head_read_expiry":
            state.now = subject.valid_until
        return activation if state.head else None

    repository = SimpleNamespace(
        get_approval_winner=lambda **kwargs: record,
        get_exact_by_hash=lambda **kwargs: record if state.stored else None,
    )
    authority = SimpleNamespace(facade=SimpleNamespace(with_current=with_current), command=object())
    monkeypatch.setattr(workflow, "_selector", lambda: state.selector)
    monkeypatch.setattr(workflow.reads, "_request_authority", lambda **kwargs: authority)
    monkeypatch.setattr(workflow, "_checked", checked)
    monkeypatch.setattr(workflow, "_catalog_lifetime", lambda *args: timedelta(days=1))
    monkeypatch.setattr(workflow.timezone, "now", lambda: state.now)
    monkeypatch.setattr(
        workflow, "build_evidence_operator_spec_approval_repository", lambda **kw: repository
    )
    monkeypatch.setattr(workflow, "active_definition", active_definition)
    monkeypatch.setattr(
        workflow,
        "_risk",
        lambda **kw: SimpleNamespace(approve=SimpleNamespace(execute=lambda cmd: write(record))),
    )
    monkeypatch.setattr(workflow, "_activate", lambda **kw: write(activation))
    command = ApproveEvidenceOperatorSpecCommand(
        subject_id=subject.subject_id,
        subject_version=subject.subject_version,
        approval_id=record.approval_id,
        approval_version=record.approval_version,
        as_of=now,
    )

    def execute():
        if mode == "approve":
            return workflow._Approve(object(), "default").execute(command)
        return workflow.activate_operator_spec(
            authenticated_user=object(),
            operator_id=spec.operator_id,
            operator_version=spec.operator_version,
            approval_id=record.approval_id,
            approval_version=record.approval_version,
            as_of=now,
        )

    if fault == "none":
        assert execute() is (record if mode == "approve" else activation)
    else:
        with pytest.raises(
            (EvidenceOperatorSpecUnavailable, EvidenceOperatorSpecApprovalUnavailable)
        ):
            execute()
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM evid_http_fence")
        assert cursor.fetchone()[0] == (1 if fault == "none" else 0)
    with connection.cursor() as cursor:
        cursor.execute("DROP TABLE evid_http_fence")
