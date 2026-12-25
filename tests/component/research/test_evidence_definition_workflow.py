"""Session, input and fail-closed contracts for governed Evidence creation."""

import hashlib
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from tests.component.risk_center.test_evidence_operator_spec_approval_http import _staff_client


def _catalog_entry(**overrides):
    fields = definition()
    del fields["operator_version"], fields["valid_until"]
    contract = {
        "version": 1,
        "maximum_permission": "display_only",
        "validity_days_from_submission": 30,
        "auto_renew": False,
        "decision": False,
        "execution": False,
        "algorithm": {"days": 252},
        **overrides,
    }
    entry = {**fields, "contract": contract}
    encoded = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    version = "v1-" + hashlib.sha256(encoded.encode()).hexdigest()
    return {**fields, "operator_version": version}, {version: entry}


@pytest.fixture
def catalog_submission(db, monkeypatch):
    from django.contrib.auth.models import Permission

    from apps.research.infrastructure.evidence_models import EvidenceOperatorSpecModel
    from apps.risk_center.infrastructure.evidence_operator_spec_approval_models import (
        EvidenceOperatorSpecApprovalSubjectModel,
    )
    from core.integration import config_center_runtime
    from core.integration import evidence_definition_workflow as workflow

    client, author, csrf = _staff_client(username="catalog-author")
    author.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="research", codename="add_evidenceoperatorspecmodel"
        )
    )
    selector = SimpleNamespace(
        scope_source_id="owner", scope_source_version="1", scope_content_hash="a" * 64
    )
    owner = SimpleNamespace(actor_user_id=author.pk + 1, is_current_at=lambda t: True)
    monkeypatch.setattr(workflow, "_selector", lambda: selector)
    monkeypatch.setattr(workflow, "read_provisional_owner_tenant_authority_v3", lambda **kw: owner)
    body, catalog = _catalog_entry()
    loader = Mock(return_value=catalog)
    read_snapshot = config_center_runtime.get_active_runtime_snapshot_evidence

    def snapshot(**kwargs):
        value = loader(**kwargs)
        if value is None:
            return None
        projected = {"research.evidence.definition_contracts": value}
        return SimpleNamespace(snapshot=SimpleNamespace(resolved_values=projected))

    monkeypatch.setattr(config_center_runtime, "get_active_runtime_snapshot_evidence", snapshot)

    def post(payload, *, risk=False):
        url = reverse(
            "api_risk_center:evidence-operator-spec-approval-subject-register"
            if risk
            else "api_research:evidence-operator-spec-submit"
        )
        response = client.post(url, payload, content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
        assert response["Content-Type"].startswith("application/json")
        return response

    def rows():
        return (
            list(EvidenceOperatorSpecModel._default_manager.values()),
            list(EvidenceOperatorSpecApprovalSubjectModel._default_manager.values()),
        )

    return SimpleNamespace(
        post=post,
        client=client,
        csrf=csrf,
        body=body,
        loader=loader,
        rows=rows,
        catalog=catalog,
        owner=owner,
        user=author,
        read_snapshot=read_snapshot,
    )


def test_catalog_blocks_explicit_expiry_and_prevents_unbound_first_write(catalog_submission):
    c = catalog_submission
    for change in ({}, {"research_family": "other"}):
        response = c.post({**c.body, **change, "valid_until": definition()["valid_until"]})
        assert response.status_code == 400
    legacy = definition()
    del legacy["valid_until"]
    assert c.post(legacy).status_code == 400
    assert c.rows() == ([], [])


def test_catalog_binds_first_submission_clock_and_immutable_retry(catalog_submission):
    c = catalog_submission
    start = timezone.now()
    response = c.post(c.body)
    assert response.status_code == 201
    spec = response.json()["data"]["definition"]
    submitted = datetime.fromisoformat(spec["activated_at"])
    assert start <= submitted <= timezone.now()
    assert datetime.fromisoformat(spec["valid_until"]) - submitted == timedelta(hours=720)
    assert spec["maximum_permission"] == "display_only"
    before = c.rows()
    assert [len(items) for items in before] == [1, 1]
    retry = c.post(c.body)
    assert retry.status_code == 201 and retry.json() == response.json()
    assert c.rows() == before
    for call in c.loader.call_args_list:
        assert call.kwargs["definition_keys"] == ("research.evidence.definition_contracts",)
        assert call.kwargs["environment"] == "development"
        assert timezone.is_aware(call.kwargs["as_of"])
    assert c.loader.call_count >= 4


def test_catalog_retry_at_exact_expiry_cannot_create_a_new_window(catalog_submission, monkeypatch):
    c = catalog_submission
    body, c.loader.return_value = _catalog_entry(validity_days_from_submission=1)
    first = c.post(body)
    assert first.status_code == 201
    spec = first.json()["data"]["definition"]
    deadline = datetime.fromisoformat(spec["valid_until"])
    assert deadline - datetime.fromisoformat(spec["activated_at"]) == timedelta(hours=24)
    before = c.rows()
    monkeypatch.setattr(timezone, "now", lambda: deadline)
    assert c.post(body).status_code == 409
    assert c.rows() == before


def test_catalog_source_error_does_not_leak_or_persist(catalog_submission):
    from django.db import DatabaseError

    c = catalog_submission
    c.loader.side_effect = DatabaseError("private-config-diagnostic")
    response = c.post(c.body)
    assert response.status_code == 503
    assert b"private-config-diagnostic" not in response.content
    assert c.rows() == ([], [])


def test_catalog_forbids_semantic_and_policy_substitution(catalog_submission):
    c = catalog_submission
    for change in (
        {"operator_id": "substitute"},
        {"research_family": "other"},
        {"output_artifact_type": "other"},
        {"claim_kind": "estimate"},
        {"method_kind": "simulation"},
        {"required_input_roles": ["foreign_input"]},
        {"dependency_flags": []},
        {"requires_track_record": True},
        {"operator_version": "v1-" + "f" * 64},
    ):
        assert c.post(c.body | change).status_code == 409
    for invalid in (
        {"decision": True},
        {"execution": True},
        {"maximum_permission": "advisory"},
        {"auto_renew": True},
        {"version": True},
        {"validity_days_from_submission": True},
        {"validity_days_from_submission": 0},
        {"validity_days_from_submission": 10**12},
    ):
        body, c.loader.return_value = _catalog_entry(**invalid)
        assert c.post(body).status_code == 409
    version = c.body["operator_version"]
    for bad in (None, {}, [], {version: None}, {version: {"contract": []}}):
        c.loader.return_value = bad
        assert c.post(c.body).status_code == 409
    c.loader.return_value = c.catalog
    c.catalog[version]["contract"]["algorithm"]["days"] = 251
    assert c.post(c.body).status_code == 409
    assert c.rows() == ([], [])


def test_catalog_does_not_replace_independent_owner(catalog_submission):
    c = catalog_submission
    c.owner.actor_user_id = c.user.pk
    assert c.post(c.body).status_code == 409
    assert c.rows() == ([], [])


def _persist_catalog(catalog, *, valid=True, grants=None):
    """Install one typed Config Center snapshot in the isolated test database."""
    from uuid import uuid4

    from apps.config_center.application.runtime_definition_reconcile import (
        DEFAULT_RUNTIME_DEFINITIONS,
    )
    from apps.config_center.domain.runtime_config import (
        RuntimeConfigProfile,
        RuntimeConfigSnapshot,
        RuntimeConfigValue,
        RuntimeProfileStatus,
        hash_public_runtime_projection,
        hash_runtime_profile_values,
    )
    from apps.config_center.infrastructure.runtime_config_repositories import (
        RuntimeConfigDefinitionRepository,
        RuntimeConfigProfileRepository,
        RuntimeConfigSnapshotRepository,
        RuntimeConfigValueRepository,
    )

    key = "research.evidence.definition_contracts"
    values = {key: catalog}
    if grants is not None:
        values["research.evidence.owner_registrations"] = grants
    for name, value in values.items():
        registered = next(d for d in DEFAULT_RUNTIME_DEFINITIONS if d.key == name)
        registered.validate(value)
        RuntimeConfigDefinitionRepository().save(registered)
    now = timezone.now()
    profile = RuntimeConfigProfile(
        profile_id=str(uuid4()),
        profile_key="isolated-evidence",
        environment="development",
        version=1,
        status=RuntimeProfileStatus.ACTIVE,
        created_at=now,
        activated_at=now,
        content_hash=hash_runtime_profile_values(values),
    )
    RuntimeConfigProfileRepository().save(profile)
    for name, value in values.items():
        RuntimeConfigValueRepository().save(
            RuntimeConfigValue(profile_id=profile.profile_id, definition_key=name, value_json=value)
        )
    RuntimeConfigSnapshotRepository().save(
        RuntimeConfigSnapshot(
            snapshot_id=str(uuid4()),
            profile_id=profile.profile_id,
            profile_key=profile.profile_key,
            profile_version=profile.version,
            generated_at=now,
            effective_from=now,
            resolved_values=values,
            snapshot_hash=hash_public_runtime_projection(values) if valid else "0" * 64,
        )
    )


@pytest.fixture
def owner_request(catalog_submission, monkeypatch):
    from core.integration import config_center_runtime
    from core.integration import evidence_definition_workflow as workflow

    c = catalog_submission
    c.owner.actor_user_id = c.user.pk
    c.selector = workflow._selector()
    c.selector.actor_content_hash = "b" * 64
    c.current = SimpleNamespace(
        authentication=SimpleNamespace(user_id=c.user.pk),
        authority=SimpleNamespace(
            content_hash=c.selector.scope_content_hash,
            policy=SimpleNamespace(content_hash="c" * 64, owner_user_id=c.user.pk),
        ),
        valid_until=timezone.now() + timedelta(hours=1),
    )
    c.facade = SimpleNamespace(with_current=lambda command, operation: operation(c.current))
    monkeypatch.setattr(
        workflow.reads,
        "_request_authority",
        lambda **kwargs: SimpleNamespace(command=object(), facade=c.facade),
    )
    c.entry = {
        "purpose": "owner_display_registration_only_v1",
        "scope_content_hash": c.selector.scope_content_hash,
        "actor_content_hash": c.selector.actor_content_hash,
        "policy_content_hash": c.current.authority.policy.content_hash,
        "valid_until": (timezone.now() + timedelta(minutes=30)).isoformat(),
    }
    c.enrollment = {**c.body, "owner_registration_only": True}
    c.grants = {c.body["operator_version"]: c.entry}
    monkeypatch.setattr(
        config_center_runtime, "get_active_runtime_snapshot_evidence", c.read_snapshot
    )
    return c


def test_owner_registration_is_explicit_immutable_and_disjoint(owner_request):
    from apps.config_center.infrastructure.models import RuntimeConfigProfileModel

    c = owner_request
    assert c.post(c.enrollment).status_code == 409
    _persist_catalog(c.catalog, grants=c.grants)
    assert c.post(c.body).status_code == 409
    for bad in (1, "true", None):
        assert c.post({**c.enrollment, "owner_registration_only": bad}).status_code == 400
    assert c.post({**definition(), "owner_registration_only": True}).status_code == 400
    assert c.post({**c.enrollment, "research_family": "other"}).status_code == 409
    assert c.post({**c.enrollment, "valid_until": c.entry["valid_until"]}).status_code == 400
    assert c.post({**c.enrollment, **c.entry}).status_code == 400
    assert c.rows() == ([], [])
    first = c.post(c.enrollment)
    assert first.status_code == 201
    data = first.json()["data"]
    assert data["subject_id"].startswith("owner-display:")
    assert data["definition"]["maximum_permission"] == "display_only"
    before = c.rows()
    assert list(map(len, before)) == [1, 1]
    assert c.post(c.enrollment).json() == first.json()
    assert c.post(c.body).status_code == 409
    c.owner.actor_user_id += 1
    assert c.post(c.body).status_code == 409
    assert (
        RuntimeConfigProfileModel._default_manager.filter(status="active").update(status="retired")
        == 1
    )
    assert c.post(c.enrollment).status_code == 409
    assert c.rows() == before


@pytest.mark.parametrize(
    "change",
    [
        "absent",
        "actor_content_hash",
        "scope_content_hash",
        "policy_content_hash",
        "purpose",
        "expired",
        "naive",
        "read",
        "other_version",
        "tampered",
        "identity",
        "authority_ended",
    ],
)
def test_owner_requires_exact_live_exception(owner_request, change):
    c = owner_request
    if change == "absent":
        c.grants.clear()
    elif change == "other_version":
        c.grants = {"v1-" + "f" * 64: c.entry}
    elif change == "expired":
        c.entry["valid_until"] = timezone.now().isoformat()
    elif change == "naive":
        c.entry["valid_until"] = "2099-01-01T00:00:00"
    elif change == "identity":
        c.current.authentication.user_id += 1
    elif change == "authority_ended":
        c.current.valid_until = timezone.now()
    elif change != "tampered":
        c.entry[change] = "d" * 64
    _persist_catalog(c.catalog, grants=c.grants, valid=change != "tampered")
    assert c.post(c.enrollment).status_code == 409
    assert c.rows() == ([], [])


@pytest.mark.parametrize("retry", [False, True])
def test_owner_rechecks_withdrawal_after_authority_returns(owner_request, retry):
    from apps.config_center.infrastructure.models import RuntimeConfigProfileModel

    c = owner_request
    _persist_catalog(c.catalog, grants=c.grants)
    if retry:
        assert c.post(c.enrollment).status_code == 201
    before = c.rows()
    checked = []

    def withdraw(command, operation):
        result = operation(c.current)
        checked.append(list(map(len, c.rows())))
        assert (
            RuntimeConfigProfileModel._default_manager.filter(status="active").update(
                status="retired"
            )
            == 1
        )
        return result

    c.facade.with_current = withdraw
    assert c.post(c.enrollment).status_code == 409
    assert checked == [[1, 1]] and c.rows() == before


@pytest.mark.parametrize("ordinary_first", [True, False])
def test_owner_never_rebinds_independent_or_republished_version(owner_request, ordinary_first):
    from uuid import uuid4

    from apps.config_center.infrastructure.models import RuntimeConfigSnapshotModel

    c = owner_request
    _persist_catalog(c.catalog, grants=c.grants)
    if ordinary_first:
        c.owner.actor_user_id += 1
        assert c.post(c.body).status_code == 201
        c.owner.actor_user_id = c.user.pk
    else:
        assert c.post(c.enrollment).status_code == 201
        # Same public projection and hash under another snapshot identity.
        assert RuntimeConfigSnapshotModel._default_manager.update(snapshot_id=uuid4()) == 1
    before = c.rows()
    assert c.post(c.enrollment).status_code == 409
    assert c.rows() == before


@pytest.mark.parametrize("valid", [True, False])
def test_catalog_requires_real_matching_runtime_snapshot(catalog_submission, monkeypatch, valid):
    from core.integration import config_center_runtime

    c = catalog_submission
    monkeypatch.setattr(
        config_center_runtime, "get_active_runtime_snapshot_evidence", c.read_snapshot
    )
    assert c.post(c.body).status_code == 409
    _persist_catalog(c.catalog, valid=valid)
    assert c.post(c.body).status_code == (201 if valid else 409)
    assert [len(items) for items in c.rows()] == ([1, 1] if valid else [0, 0])


@pytest.mark.parametrize("path", ["first", "retry", "risk"])
def test_catalog_disappearing_after_registration_fails_closed(
    catalog_submission, monkeypatch, path
):
    from apps.risk_center.application.evidence_operator_spec_approval import (
        RegisterEvidenceOperatorSpecApprovalSubject,
    )

    c = catalog_submission
    body = c.body
    if path != "first":
        first = c.post(body)
        assert first.status_code == 201
        if path == "risk":
            data = first.json()["data"]
            body = {k: body[k] for k in ("operator_id", "operator_version")}
            body.update({k: data[k] for k in ("subject_id", "subject_version")})
    before = c.rows()
    register = RegisterEvidenceOperatorSpecApprovalSubject.execute
    calls = []

    def invalidate(self, command):
        result = register(self, command)
        assert [len(items) for items in c.rows()] == [1, 1]
        calls.append(result)
        c.loader.return_value = None
        return result

    monkeypatch.setattr(RegisterEvidenceOperatorSpecApprovalSubject, "execute", invalidate)
    assert c.post(body, risk=path == "risk").status_code == 409
    assert len(calls) == 1 and c.rows() == before


def definition() -> dict[str, object]:
    """Build a display-only research definition for the isolated database."""
    return {
        "operator_id": "sector-score",
        "operator_version": "2",
        "research_family": "sector",
        "output_artifact_type": "sector_score",
        "claim_kind": "derived",
        "method_kind": "deterministic",
        "required_input_roles": ["sector_observations"],
        "dependency_flags": ["estimated_input"],
        "requires_track_record": False,
        "valid_until": (timezone.now() + timedelta(days=1)).isoformat(),
    }


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["submit", "review", "grant", "revoke"])
def test_session_only_contract(name: str) -> None:
    url = reverse("api_research:evidence-operator-spec-" + name)
    staff, _, csrf = _staff_client(username="author")
    for response, status in [
        (Client().post(url, {}, content_type="application/json"), 403),
        (staff.get(url), 405),
        (staff.post(url, {}, content_type="application/json"), 403),
        (
            staff.post(
                url,
                {"owner_id": "substituted"},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf,
            ),
            400,
        ),
    ]:
        assert response.status_code == status
        assert response["Content-Type"].startswith("application/json")


@pytest.mark.django_db
def test_submit_rejects_authority_fields_and_unprivileged_staff() -> None:
    url = reverse("api_research:evidence-operator-spec-submit")
    staff, _, csrf = _staff_client(username="author")
    for override in (
        {"maximum_permission": "execution_eligible"},
        {"reviewer_id": 1},
        {"content_hash": "a" * 64},
        {"activated_at": "2025-12-01"},
        {"required_input_roles": ["a", "a"]},
        {"requires_track_record": "false"},
        {"operator_id": "x/y"},
        {"valid_until": "2030-01-01T00:00:00"},
    ):
        response = staff.post(
            url, definition() | override, content_type="application/json", HTTP_X_CSRFTOKEN=csrf
        )
        assert response.status_code == 400
        assert response["Content-Type"].startswith("application/json")
    response = staff.post(url, definition(), content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
    assert response.status_code == 403
    assert response["Content-Type"].startswith("application/json")


@pytest.mark.django_db
def test_selector_drift_rolls_back_both_rows_and_cannot_rebind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the original author and exact authority may replay the same definition."""
    from types import SimpleNamespace

    from django.contrib.auth.models import Permission

    from apps.research.infrastructure.evidence_models import EvidenceOperatorSpecModel
    from apps.risk_center.infrastructure.evidence_operator_spec_approval_models import (
        EvidenceOperatorSpecApprovalSubjectModel,
    )
    from core.integration import evidence_definition_workflow as workflow

    url = reverse("api_research:evidence-operator-spec-submit")
    client, author, csrf = _staff_client(username="submitter")
    other, replacement, other_csrf = _staff_client(username="replacement")
    permission = Permission.objects.get(
        content_type__app_label="research", codename="add_evidenceoperatorspecmodel"
    )
    author.user_permissions.add(permission)
    replacement.user_permissions.add(permission)
    original = SimpleNamespace(scope_content_hash="a" * 64)
    changed = SimpleNamespace(scope_content_hash="b" * 64)
    monkeypatch.setattr(workflow, "_submission_selector", lambda user, using: original)
    monkeypatch.setattr(workflow, "_selector", lambda: changed)
    body = definition()
    assert (
        client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf).status_code
        == 409
    )
    assert not EvidenceOperatorSpecModel._default_manager.exists()
    assert not EvidenceOperatorSpecApprovalSubjectModel._default_manager.exists()
    monkeypatch.setattr(workflow, "_selector", lambda: original)
    assert (
        client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf).status_code
        == 201
    )
    assert (
        other.post(
            url, body, content_type="application/json", HTTP_X_CSRFTOKEN=other_csrf
        ).status_code
        == 409
    )
    monkeypatch.setattr(workflow, "_submission_selector", lambda user, using: changed)
    monkeypatch.setattr(workflow, "_selector", lambda: changed)
    assert (
        client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf).status_code
        == 409
    )
    assert (
        EvidenceOperatorSpecModel._default_manager.count()
        == EvidenceOperatorSpecApprovalSubjectModel._default_manager.count()
        == 1
    )


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["first", "retry", "risk"])
@pytest.mark.parametrize("change", ["expired", "owner_gone", "owner_corrupt"])
def test_registration_rechecks_after_risk_returns(
    monkeypatch: pytest.MonkeyPatch, path: str, change: str
) -> None:
    """Late failures roll back new rows and leave the original submission intact on replay."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from django.contrib.auth.models import Permission

    from apps.research.infrastructure.evidence_models import EvidenceOperatorSpecModel
    from apps.risk_center.application.evidence_operator_spec_approval import (
        RegisterEvidenceOperatorSpecApprovalSubject,
        RegisterEvidenceOperatorSpecApprovalSubjectCommand,
    )
    from apps.risk_center.domain.evidence_operator_spec_approval import (
        EvidenceOperatorSpecApprovalSubject,
    )
    from apps.risk_center.infrastructure.evidence_operator_spec_approval_models import (
        EvidenceOperatorSpecApprovalSubjectModel,
    )
    from core.integration import evidence_definition_workflow as workflow

    client, author, csrf = _staff_client(username="submitter")
    author.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="research", codename="add_evidenceoperatorspecmodel"
        )
    )
    selector = SimpleNamespace(
        scope_source_id="owner", scope_source_version="1", scope_content_hash="a" * 64
    )
    source = Mock(
        return_value=SimpleNamespace(actor_user_id=author.pk + 1, is_current_at=lambda t: True)
    )
    monkeypatch.setattr(workflow, "_selector", lambda: selector)
    monkeypatch.setattr(workflow, "read_provisional_owner_tenant_authority_v3", source)
    url = reverse("api_research:evidence-operator-spec-submit")
    body = definition()
    if path != "first":
        initial = client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
        assert initial.status_code == 201
        if path == "risk":
            url = reverse("api_risk_center:evidence-operator-spec-approval-subject-register")
            data = initial.json()["data"]
            body = {
                "operator_id": body["operator_id"],
                "operator_version": body["operator_version"],
                "subject_id": data["subject_id"],
                "subject_version": data["subject_version"],
            }
    specs = EvidenceOperatorSpecModel._default_manager
    subjects = EvidenceOperatorSpecApprovalSubjectModel._default_manager
    before = list(specs.values()), list(subjects.values())
    register = RegisterEvidenceOperatorSpecApprovalSubject.execute
    returned = []

    def delayed(
        self: RegisterEvidenceOperatorSpecApprovalSubject,
        command: RegisterEvidenceOperatorSpecApprovalSubjectCommand,
    ) -> EvidenceOperatorSpecApprovalSubject:
        subject = register(self, command)
        assert specs.count() == subjects.count() == 1
        returned.append(subject)
        if change == "expired":
            monkeypatch.setattr(
                workflow, "timezone", SimpleNamespace(now=lambda: subject.valid_until)
            )
        elif change == "owner_gone":
            source.return_value = None
        else:
            source.side_effect = workflow.OwnerTenantAuthorityV3Corruption("private-diagnostic")
        return subject

    monkeypatch.setattr(RegisterEvidenceOperatorSpecApprovalSubject, "execute", delayed)
    response = client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
    assert len(returned) == 1
    assert response.status_code == (503 if change == "owner_corrupt" else 409)
    assert response["Content-Type"].startswith("application/json")
    assert b"private-diagnostic" not in response.content
    prefix = "operator_spec_approval_" if path == "risk" else "operator_spec_"
    reason = "subject_unavailable" if path == "risk" else "action_unavailable"
    if change == "owner_corrupt":
        reason = "integrity_failure"
    assert response.json()["code"] == prefix + reason
    assert (list(specs.values()), list(subjects.values())) == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    "action",
    ["submit", "approval-subject-register", "review", "approve", "activate", "grant", "revoke"],
)
def test_definition_actions_deny_authority_failures_without_exposing_source(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """A broken current authority must never leak source diagnostics or permit a write."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from django.contrib.auth.models import Permission
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.account.application.account_owner_assignment_actor_authority_source_v3 import (
        AccountOwnerAssignmentActorAuthoritySourceV3Conflict,
        AccountOwnerAssignmentActorAuthoritySourceV3Corruption,
        AccountOwnerAssignmentActorAuthoritySourceV3Unavailable,
    )
    from apps.account.application.owner_tenant_authority_v3_contracts import (
        OwnerTenantAuthorityV3Conflict,
        OwnerTenantAuthorityV3Corruption,
        OwnerTenantAuthorityV3Unavailable,
    )
    from core.integration import evidence_definition_workflow as workflow

    client, user, csrf = _staff_client(username="definition-staff")
    client.raise_request_exception = False
    registration = action in {"submit", "approval-subject-register"}
    risk = action in {"approval-subject-register", "approve"}
    failures = [
        (OwnerTenantAuthorityV3Corruption, 503),
        (OwnerTenantAuthorityV3Unavailable, 409),
        (OwnerTenantAuthorityV3Conflict, 409),
    ]
    if registration:
        user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="research", codename="add_evidenceoperatorspecmodel"
            )
        )
    else:
        failures.extend(
            [
                (AccountOwnerAssignmentActorAuthoritySourceV3Corruption, 503),
                (AccountOwnerAssignmentActorAuthoritySourceV3Unavailable, 409),
                (AccountOwnerAssignmentActorAuthoritySourceV3Conflict, 409),
            ]
        )
    monkeypatch.setattr(
        workflow,
        "_selector",
        lambda: SimpleNamespace(
            scope_source_id="owner", scope_source_version="1", scope_content_hash="b" * 64
        ),
    )
    spec = {"operator_id": "sector-score", "operator_version": "2"}
    subject = {"subject_id": "proposal", "subject_version": "2"}
    approval = {"approval_id": "review", "approval_version": "1"}
    target = spec | {"activation_hash": "a" * 64}
    payloads = {
        "submit": definition(),
        "approval-subject-register": subject | spec,
        "review": subject,
        "approve": subject | approval,
        "activate": spec | approval,
        "grant": target,
        "revoke": target | {"grant_hash": "c" * 64},
    }
    route = "api_risk_center:" if risk else "api_research:"
    url = reverse(route + "evidence-operator-spec-" + action)
    for error, status in failures:
        source = Mock(side_effect=error("private-source-diagnostic"))
        if registration:
            monkeypatch.setattr(workflow, "read_provisional_owner_tenant_authority_v3", source)
        else:
            monkeypatch.setattr(workflow.reads, "_request_authority", source)
        with CaptureQueriesContext(connection) as queries:
            response = client.post(
                url, payloads[action], content_type="application/json", HTTP_X_CSRFTOKEN=csrf
            )
        source.assert_called_once()
        assert not any(
            q["sql"].lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE "))
            and "evidence" in q["sql"].lower()
            for q in queries
        )
        assert response.status_code == status, error.__name__
        assert response["Content-Type"].startswith("application/json")
        assert b"private-source-diagnostic" not in response.content
        if risk:
            expected = (
                "approval_integrity_failure" if status == 503 else "approval_subject_unavailable"
            )
        elif action == "activate":
            expected = "activation_integrity_failure" if status == 503 else "activation_unavailable"
        else:
            expected = "integrity_failure" if status == 503 else "action_unavailable"
        assert response.json()["code"] == "operator_spec_" + expected


def _personal_contract(c):
    from pathlib import Path

    plan = (
        Path(__file__).resolve().parents[3]
        / "docs/plans/evidence-governance-and-decision-hard-gate-remediation-plan-2026-08-12.md"
    )
    entry = (
        plan.read_text(encoding="utf-8")
        .split("#### 2026-12-23 EVID-01 个股估值历史分位首版")[1]
        .split("```json")[1]
        .split("```")[0]
    )
    data = json.loads(entry)
    version = (
        "v1-"
        + hashlib.sha256(
            json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
    )
    c.catalog = {version: data}
    c.body = {key: value for key, value in data.items() if key != "contract"} | {
        "operator_version": version
    }
    c.grants = {version: c.entry | {"purpose": "personal_owner_display_lifecycle_v1"}}


def test_personal_owner_exact_v1_review_approval_and_retry(owner_request):
    from apps.config_center.infrastructure.models import RuntimeConfigProfileModel

    c = owner_request
    _personal_contract(c)
    _persist_catalog(c.catalog, grants=c.grants)
    assert c.post(c.body | {"owner_registration_only": True}).status_code == 409
    assert c.post(c.body | {"research_family": "other"}).status_code == 409
    assert c.rows() == ([], [])
    response = c.post(c.body)
    assert response.status_code == 201
    reg = response.json()["data"]
    assert reg["subject_id"].startswith("personal-display-v1:")
    assert c.post(c.body).json() == response.json()
    spec = reg["definition"]
    assert datetime.fromisoformat(spec["valid_until"]) - datetime.fromisoformat(
        spec["activated_at"]
    ) == timedelta(hours=720)
    subject = {name: reg[name] for name in ("subject_id", "subject_version")}

    def submit(action, payload):
        prefix = "api_risk_center:" if action == "approve" else "api_research:"
        return c.client.post(
            reverse(prefix + "evidence-operator-spec-" + action),
            payload,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=c.csrf,
        )

    assert submit("review", subject).json()["data"] == reg
    request = subject | {"approval_id": "test-personal", "approval_version": "1"}
    assert submit("approve", request | {"approved_by": reg["requested_by"]}).status_code == 400
    approved = submit("approve", request)
    assert approved.status_code == 201
    record = approved.json()["data"]
    assert record["approved_by"] == reg["requested_by"]
    assert record["subject_hash"] == reg["subject_hash"]
    assert submit("approve", request).json() == approved.json()
    RuntimeConfigProfileModel._default_manager.filter(status="active").update(status="retired")
    assert submit("approve", request).status_code == 409
    assert submit("review", subject).status_code == 409
    assert c.post(c.body).status_code == 409


@pytest.mark.parametrize(
    "change",
    [
        "policy_content_hash",
        "scope_content_hash",
        "actor_content_hash",
        "purpose",
        "expired",
        "extra",
        "version",
    ],
)
def test_personal_owner_rejects_unbound_or_broadened_approval(owner_request, change):
    c = owner_request
    if change == "version":
        c.entry["purpose"] = "personal_owner_display_lifecycle_v1"
    else:
        _personal_contract(c)
        grant = c.grants[c.body["operator_version"]]
        if change == "expired":
            grant["valid_until"] = timezone.now().isoformat()
        elif change == "purpose":
            grant["purpose"] = "owner_display_registration_only_v1"
        else:
            grant[change] = "f" * 64
    _persist_catalog(c.catalog, grants=c.grants)
    assert c.post(c.body).status_code == 409
    assert c.rows() == ([], [])


@pytest.mark.parametrize("withdrawal", ["remove", "replace", "expire"])
def test_personal_mandate_withdrawal_denies_display_but_not_revoke(
    owner_request, monkeypatch, withdrawal
):
    from apps.research.application.evidence_operator_spec_lifecycle import (
        EvidenceOperatorSpecUnavailable,
    )
    from core.exceptions import InvalidInputError
    from core.integration import evidence_definition_workflow as workflow
    from core.integration import evidence_valuation_display as display

    c = owner_request
    _personal_contract(c)
    _persist_catalog(c.catalog, grants=c.grants)
    current = c.current
    auth = current.authority
    auth.owner_id = "owner"
    auth.actor_id = "actor"
    auth.account_id = "account"
    auth.tenant_id = "tenant"
    auth.valid_until = current.valid_until
    auth.assignment = SimpleNamespace(valid_until=current.valid_until)
    auth.policy.valid_until = current.valid_until
    reg = c.post(c.body).json()["data"]
    subject = {key: reg[key] for key in ("subject_id", "subject_version")}
    approval = {"approval_id": "withdraw-test", "approval_version": "1"}
    response = c.client.post(
        reverse("api_risk_center:evidence-operator-spec-approve"),
        subject | approval,
        content_type="application/json",
        HTTP_X_CSRFTOKEN=c.csrf,
    )
    assert response.status_code == 201
    identity = {key: c.body[key] for key in ("operator_id", "operator_version")}
    active = workflow.activate_operator_spec(
        authenticated_user=c.user, **identity, **approval, as_of=timezone.now()
    )

    def access(revoke_hash=None):
        return workflow.change_operator_access(
            authenticated_user=c.user,
            **identity,
            activation_hash=active.content_hash,
            revoke_hash=revoke_hash,
        )

    grant = access()
    spec = active.operator_spec
    cutoff = timezone.now() - timedelta(days=1)
    query = display.DisplayQuery("600519.SH", "eastmoney", cutoff, spec.operator_version, 1)
    pins = SimpleNamespace(
        query=query,
        grant_hash=grant.content_hash,
        activation_hash=active.content_hash,
        operator_id=spec.operator_id,
        expires_at=grant.valid_until,
    )
    assert display._check_grant(current, active, pins) == grant.valid_until
    # Only change the mandate. The metadata grant, selector, approval and activation stay valid.
    stored = workflow._catalog_snapshot((workflow._CONTRACTS, workflow._REGISTRATIONS))
    grants = {}
    if withdrawal != "remove":
        delta = timedelta(minutes=20 if withdrawal == "replace" else -1)
        grants = {
            name: entry | {"valid_until": (timezone.now() + delta).isoformat()}
            for name, entry in c.grants.items()
        }
    values = dict(stored.snapshot.resolved_values)
    values[workflow._REGISTRATIONS] = grants
    values[display._KEY] = pins
    catalog = SimpleNamespace(snapshot=SimpleNamespace(resolved_values=values))
    monkeypatch.setattr(workflow, "_catalog_snapshot", lambda keys: catalog)
    monkeypatch.setattr(display, "_pins", lambda value: value)
    monkeypatch.setattr(display.reads, "read_owner_scoped_operator_spec", lambda **kwargs: spec)
    factory = Mock(side_effect=AssertionError("No valuation lookup after withdrawal"))
    monkeypatch.setattr(display, "get_equity_valuation_repair_config_repository", factory)
    with pytest.raises(EvidenceOperatorSpecUnavailable):
        display._check_grant(current, active, pins)
    with pytest.raises(InvalidInputError):
        display.read_valuation_display(authenticated_user=c.user, query=query)
    factory.assert_not_called()
    with pytest.raises(EvidenceOperatorSpecUnavailable):
        access()
    assert (
        workflow.read_evidence_scope_source_head(
            source_id=grant.source_id, as_of=timezone.now(), using="default"
        )
        == grant
    )
    revoked = access(grant.content_hash)
    assert revoked.status == "revoked" and access(grant.content_hash) == revoked


@pytest.mark.parametrize("suffix", ["+07:60", "+08:60", "+07:59:60", "-00:00", ".0000001Z"])
def test_personal_owner_rejects_invalid_deadline_before_registration(owner_request, suffix):
    c = owner_request
    _personal_contract(c)
    grant = c.grants[c.body["operator_version"]]
    future = (timezone.now() + timedelta(days=1)).replace(microsecond=0)
    grant["valid_until"] = future.isoformat()[:-6] + suffix
    _persist_catalog(c.catalog, grants=c.grants)
    response = c.post(c.body)
    assert response.status_code == 409
    assert response.json()["code"] == "operator_spec_action_unavailable"
    assert c.rows() == ([], [])
