"""Single-owner approval policy for the full-market financial scope review path."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Literal, cast

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from apps.data_center.application.financial_scope_capacity_import import (
    FinancialScopeCapacityImportError,
    _require_batch_reviews,
)
from apps.data_center.application.financial_scope_discovery_governance import (
    parse_financial_scope_manifest_review,
    parse_financial_scope_single_owner_policy,
)
from apps.data_center.domain.financial_scope_discovery import (
    FinancialScopeDiscoveryError,
    FinancialScopeManifestReview,
)
from apps.data_center.infrastructure.financial_scope_discovery_governance import (
    DjangoFinancialScopeManifestReviewSource,
    DjangoFinancialScopeSingleOwnerPolicySource,
)
from apps.data_center.infrastructure.models import (
    FinancialCapacityGovernanceRecordModel,
    FinancialCapacityGovernanceRevocationModel,
    FinancialCapacityOwnerApprovalEventModel,
)
from tests.unit.data_center.test_financial_scope_capacity_input import (
    _NOW,
    _candidate,
    _canonical_sha256,
    _report,
)

_OWNER = "the-only-owner"
_POLICY_ID = "single-owner-policy-unit"
Environment = Literal["isolated", "production"]


def _review_payload(
    report: dict[str, object],
    *,
    role: str,
    approver: str = _OWNER,
    recorder: str = _OWNER,
    environment: Environment = "isolated",
    mode: str | None = "single_owner",
    policy_id: str | None = _POLICY_ID,
    suffix: str | None = None,
) -> dict[str, object]:
    """Build one review payload; ``mode=None`` produces the legacy dual-control shape."""

    candidate = _candidate()
    report_sha256 = _canonical_sha256(report)
    tag = suffix or ("owner" if role == "data_owner" else "reviewer")
    payload: dict[str, object] = {
        "schema_version": "data-center.financial-scope-manifest-review.v1",
        "candidate_sha": candidate.binding.candidate_sha,
        "manifest_sha256": candidate.manifest_sha256,
        "universe_sha256": candidate.universe_sha256,
        "provider_identity_sha256": candidate.binding.provider_identity_sha256,
        "contract_sha256": candidate.binding.contract_sha256,
        "deployment_region": candidate.binding.deployment_region,
        "approval_id": f"scope-review-{tag}-{report_sha256[:12]}",
        "approved_by": approver,
        "recorded_by": recorder,
        "event_id": f"scope-review-event-{tag}-{report_sha256[:12]}",
        "approval_receipt_sha256": ("4" if tag == "owner" else "5") * 64,
        "role": role,
        "environment": environment,
        "report_sha256": report_sha256,
        "approved_at": (_NOW - timedelta(minutes=20)).isoformat(),
        "expires_at": (_NOW + timedelta(days=1)).isoformat(),
    }
    if mode is not None:
        payload["review_mode"] = mode
    if mode == "single_owner":
        payload["single_owner_policy_approval_id"] = policy_id
    return payload


def _persist(
    payload: dict[str, object], stage: str, *, with_event: bool = True
) -> FinancialCapacityGovernanceRecordModel:
    """Append one governance row and its authenticated owner event."""

    record = FinancialCapacityGovernanceRecordModel._default_manager.create(
        approval_id=str(payload["approval_id"]),
        stage=stage,
        record=payload,
        created_by=str(payload["recorded_by"]),
    )
    if with_event:
        FinancialCapacityOwnerApprovalEventModel._default_manager.create(
            governance_record=record,
            event_id=str(payload["event_id"]),
            approved_by=str(payload["approved_by"]),
            approved_at=datetime.fromisoformat(str(payload["approved_at"])),
            approval_receipt_sha256=str(payload["approval_receipt_sha256"]),
            record_sha256=_canonical_sha256(payload),
        )
    return record


def _policy_payload(
    *, environment: Environment = "isolated", expires_at: datetime | None = None
) -> dict[str, object]:
    """Build one policy payload recorded by the Owner."""

    payload: dict[str, object] = {
        "schema_version": "data-center.financial-single-owner-approval-policy.v1",
        "approval_id": _POLICY_ID,
        "approved_by": _OWNER,
        "recorded_by": _OWNER,
        "event_id": "single-owner-policy-event",
        "approval_receipt_sha256": "9" * 64,
        "environment": environment,
        "approved_at": (_NOW - timedelta(minutes=30)).isoformat(),
        "approved": True,
    }
    if expires_at is not None:
        payload["expires_at"] = expires_at.isoformat()
    return payload


def _persist_policy(
    **kwargs: object,
) -> FinancialCapacityGovernanceRecordModel:
    """Persist an owner-approved policy."""

    return _persist(
        _policy_payload(**cast(dict[str, Environment], kwargs)),
        FinancialCapacityGovernanceRecordModel.SINGLE_OWNER_APPROVAL_POLICY,
    )


def _persist_single_owner_reviews(
    report: dict[str, object], **kwargs: object
) -> tuple[FinancialCapacityGovernanceRecordModel, ...]:
    """Persist both roles for the same Owner through two distinct events."""

    return tuple(
        _persist(
            _review_payload(report, role=role, **cast(dict[str, str], kwargs)),
            FinancialCapacityGovernanceRecordModel.SCOPE_MANIFEST_REVIEW,
        )
        for role in ("data_owner", "independent_reviewer")
    )


def _read(
    report: dict[str, object], environment: Environment = "isolated"
) -> tuple[FinancialScopeManifestReview, FinancialScopeManifestReview] | None:
    return DjangoFinancialScopeManifestReviewSource().get(
        candidate=_candidate(),
        environment=environment,
        report_sha256=_canonical_sha256(report),
        now=_NOW,
    )


def _single_owner_pair() -> tuple[FinancialScopeManifestReview, FinancialScopeManifestReview]:
    report = _report()
    owner = parse_financial_scope_manifest_review(_review_payload(report, role="data_owner"))
    reviewer = parse_financial_scope_manifest_review(
        _review_payload(report, role="independent_reviewer")
    )
    return owner, reviewer


# ---- Domain: default dual control and the single-owner relaxation --------------------------


def test_default_dual_control_still_rejects_self_recording_and_one_person_in_both_roles() -> None:
    report = _report()
    legacy = _review_payload(report, role="data_owner", mode=None, recorder="someone-else")
    assert parse_financial_scope_manifest_review(legacy).review_mode == "dual_control"
    with pytest.raises(FinancialScopeDiscoveryError):
        parse_financial_scope_manifest_review(
            _review_payload(report, role="data_owner", mode=None, recorder=_OWNER)
        )
    with pytest.raises(FinancialScopeDiscoveryError):
        parse_financial_scope_manifest_review(
            _review_payload(report, role="data_owner", mode="dual_control", recorder=_OWNER)
        )

    owner = parse_financial_scope_manifest_review(
        _review_payload(report, role="data_owner", mode=None, recorder="rec-a")
    )
    reviewer = parse_financial_scope_manifest_review(
        _review_payload(report, role="independent_reviewer", mode=None, recorder="rec-b")
    )
    with pytest.raises(FinancialScopeDiscoveryError):
        _candidate().approve(
            owner=owner,
            reviewer=reviewer,
            environment="isolated",
            report_sha256=_canonical_sha256(report),
            now=_NOW,
        )


def test_single_owner_mode_accepts_two_distinct_events_and_labels_the_result() -> None:
    report = _report()
    owner, reviewer = _single_owner_pair()
    reviewed = _candidate().approve(
        owner=owner,
        reviewer=reviewer,
        environment="isolated",
        report_sha256=_canonical_sha256(report),
        now=_NOW,
    )
    assert reviewed.review_mode == "single_owner"
    assert reviewed.single_owner_policy_approval_id == _POLICY_ID
    assert owner.approved_by == reviewer.approved_by == owner.recorded_by


@pytest.mark.parametrize("field", ["event_id", "approval_id"])
def test_single_owner_mode_still_requires_distinct_event_and_approval_ids(field: str) -> None:
    report = _report()
    owner, reviewer = _single_owner_pair()
    reviewer = replace(reviewer, **{field: getattr(owner, field)})
    with pytest.raises(FinancialScopeDiscoveryError):
        _candidate().approve(
            owner=owner,
            reviewer=reviewer,
            environment="isolated",
            report_sha256=_canonical_sha256(report),
            now=_NOW,
        )


def test_single_owner_label_cannot_cover_two_people_or_mixed_modes() -> None:
    report = _report()
    owner, reviewer = _single_owner_pair()
    for bad_reviewer in (
        replace(reviewer, approved_by="a-second-person", recorded_by="a-second-person"),
        replace(
            reviewer,
            review_mode="dual_control",
            single_owner_policy_approval_id=None,
            recorded_by="x",
        ),
        replace(reviewer, single_owner_policy_approval_id="another-policy"),
    ):
        with pytest.raises(FinancialScopeDiscoveryError):
            _candidate().approve(
                owner=owner,
                reviewer=bad_reviewer,
                environment="isolated",
                report_sha256=_canonical_sha256(report),
                now=_NOW,
            )


def test_single_owner_review_must_cite_a_policy_and_mode_values_are_closed() -> None:
    report = _report()
    for payload in (
        _review_payload(report, role="data_owner", policy_id=None),
        _review_payload(report, role="data_owner", mode="peer_reviewed"),
    ):
        with pytest.raises(FinancialScopeDiscoveryError):
            parse_financial_scope_manifest_review(payload)
    with pytest.raises(FinancialScopeDiscoveryError):
        parse_financial_scope_single_owner_policy({**_policy_payload(), "extra": 1})


def test_batch_review_binding_uses_single_owner_semantics_only_in_that_mode() -> None:
    owner, reviewer = _single_owner_pair()
    batch = "7" * 64
    owner = replace(owner, receipt_sha256=batch)
    reviewer = replace(reviewer, receipt_sha256=batch)
    ceiling = SimpleNamespace(batch_scope_sha256=batch, approved_by=_OWNER)
    _require_batch_reviews(cast(object, ceiling), owner, reviewer)  # type: ignore[arg-type]
    with pytest.raises(FinancialScopeCapacityImportError):
        _require_batch_reviews(
            cast(object, ceiling),  # type: ignore[arg-type]
            owner,
            replace(reviewer, approved_by="a-second-person"),
        )
    dual_owner = replace(
        owner, review_mode="dual_control", single_owner_policy_approval_id=None, recorded_by="clerk"
    )
    dual_reviewer = replace(
        reviewer,
        review_mode="dual_control",
        single_owner_policy_approval_id=None,
        recorded_by="clerk",
    )
    with pytest.raises(FinancialScopeCapacityImportError):
        _require_batch_reviews(cast(object, ceiling), dual_owner, dual_reviewer)  # type: ignore[arg-type]


# ---- Infrastructure: policy activation, revocation, environment, tamper --------------------


@pytest.mark.django_db
def test_without_a_policy_single_owner_rows_are_ignored_and_dual_control_applies() -> None:
    report = _report()
    _persist_single_owner_reviews(report)
    assert _read(report) is None


@pytest.mark.django_db
def test_active_policy_lets_the_same_owner_fill_both_roles_with_two_events() -> None:
    report = _report()
    _persist_policy()
    rows = _persist_single_owner_reviews(report)
    pair = _read(report)
    assert pair is not None
    owner, reviewer = pair
    assert owner.review_mode == reviewer.review_mode == "single_owner"
    assert owner.event_id != reviewer.event_id and owner.approval_id != reviewer.approval_id
    assert len({row.owner_approval_event.event_id for row in rows}) == 2


@pytest.mark.django_db
def test_policy_without_owner_event_is_not_active() -> None:
    _persist(
        _policy_payload(),
        FinancialCapacityGovernanceRecordModel.SINGLE_OWNER_APPROVAL_POLICY,
        with_event=False,
    )
    assert (
        DjangoFinancialScopeSingleOwnerPolicySource().get_active(environment="isolated", now=_NOW)
        is None
    )


@pytest.mark.django_db
def test_revoked_other_environment_or_expired_policy_restores_dual_control() -> None:
    report = _report()
    policy = _persist_policy()
    _persist_single_owner_reviews(report)
    assert _read(report) is not None

    FinancialCapacityGovernanceRevocationModel._default_manager.create(
        governance_record=policy, revoked_by=_OWNER
    )
    assert _read(report) is None


@pytest.mark.django_db
def test_policy_for_another_environment_does_not_apply() -> None:
    report = _report()
    _persist_policy(environment="production")
    _persist_single_owner_reviews(report)
    assert _read(report, "isolated") is None


@pytest.mark.django_db
def test_expired_policy_does_not_apply() -> None:
    report = _report()
    _persist_policy(expires_at=_NOW - timedelta(minutes=1))
    _persist_single_owner_reviews(report)
    assert _read(report) is None


@pytest.mark.django_db
def test_review_mode_is_bound_into_the_hashed_record() -> None:
    report = _report()
    _persist_policy()
    rows = _persist_single_owner_reviews(report)
    assert _read(report) is not None
    tampered = dict(rows[1].record)
    tampered["review_mode"] = "dual_control"
    del tampered["single_owner_policy_approval_id"]
    tampered["recorded_by"] = "someone-else"
    FinancialCapacityGovernanceRecordModel._default_manager.filter(pk=rows[1].pk).update(
        record=tampered
    )
    assert _read(report) is None


@pytest.mark.django_db
def test_a_second_person_cannot_use_the_owners_policy() -> None:
    report = _report()
    _persist_policy()
    _persist_single_owner_reviews(report, approver="second-person", recorder="second-person")
    assert _read(report) is None


@pytest.mark.django_db
def test_existing_dual_control_pair_still_resolves_with_or_without_a_policy() -> None:
    report = _report()
    for role, approver in (("data_owner", "owner-a"), ("independent_reviewer", "reviewer-b")):
        _persist(
            _review_payload(report, role=role, approver=approver, recorder="clerk", mode=None),
            FinancialCapacityGovernanceRecordModel.SCOPE_MANIFEST_REVIEW,
        )
    pair = _read(report)
    assert pair is not None and pair[0].review_mode == "dual_control"
    _persist_policy()
    pair = _read(report)
    assert pair is not None and pair[0].review_mode == "dual_control"


# ---- Commands: authenticated superuser and the existing owner-event mechanism --------------


def _identity(tmp_path: Path) -> Path:
    path = tmp_path / ".agom-build-identity.json"
    path.write_text(
        json.dumps({"schema_version": 1, "app_version": "3.4.0", "source_commit": "a" * 40}),
        encoding="utf-8",
    )
    return path


def _run(
    command: str,
    password: str,
    monkeypatch: pytest.MonkeyPatch,
    identity: Path,
    **kwargs: object,
) -> None:
    monkeypatch.setattr(
        f"apps.data_center.management.commands.{command}.getpass", lambda _prompt: password
    )
    with override_settings(AGOM_BUILD_IDENTITY_PATH=identity):
        call_command(command, **kwargs)


def _user(name: str, *, superuser: bool) -> None:
    model = get_user_model()
    model._default_manager.create_user(
        **{model.USERNAME_FIELD: name}, password=f"{name}-pw", is_superuser=superuser
    )


@pytest.mark.django_db
def test_policy_command_needs_a_superuser_the_owner_event_and_self_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user(_OWNER, superuser=True)
    _user("plain-staff", superuser=False)
    identity = _identity(tmp_path)
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps(_policy_payload()), encoding="utf-8")
    stage = "single_owner_approval_policy"

    with pytest.raises(CommandError, match="superuser"):
        _run(
            "record_financial_capacity_governance",
            "plain-staff-pw",
            monkeypatch,
            identity,
            record_file=policy_file,
            stage=stage,
            actor="plain-staff",
        )
    with pytest.raises(CommandError, match="superuser"):
        _run(
            "record_financial_capacity_governance",
            "wrong-password",
            monkeypatch,
            identity,
            record_file=policy_file,
            stage=stage,
            actor=_OWNER,
        )
    assert not FinancialCapacityGovernanceRecordModel._default_manager.exists()

    # A different superuser may not record the Owner's policy.
    _user("other-admin", superuser=True)
    with pytest.raises(CommandError, match="own Owner"):
        _run(
            "record_financial_capacity_governance",
            "other-admin-pw",
            monkeypatch,
            identity,
            record_file=policy_file,
            stage=stage,
            actor="other-admin",
        )

    _run(
        "record_financial_capacity_governance",
        f"{_OWNER}-pw",
        monkeypatch,
        identity,
        record_file=policy_file,
        stage=stage,
        actor=_OWNER,
    )
    source = DjangoFinancialScopeSingleOwnerPolicySource()
    assert source.get_active(environment="isolated", now=_NOW) is None  # no owner event yet

    _run(
        "approve_financial_capacity_governance",
        f"{_OWNER}-pw",
        monkeypatch,
        identity,
        approval_id=_POLICY_ID,
        owner=_OWNER,
    )
    assert source.get_active(environment="isolated", now=_NOW) is not None


@pytest.mark.django_db
def test_self_recording_of_a_review_requires_the_active_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user(_OWNER, superuser=True)
    identity = _identity(tmp_path)
    report = _report()
    review_file = tmp_path / "review.json"
    review_file.write_text(json.dumps(_review_payload(report, role="data_owner")), encoding="utf-8")
    record_args = {
        "record_file": review_file,
        "stage": "scope_manifest_review",
        "actor": _OWNER,
    }
    with pytest.raises(CommandError, match="must differ"):
        _run(
            "record_financial_capacity_governance",
            f"{_OWNER}-pw",
            monkeypatch,
            identity,
            **record_args,
        )

    _persist_policy()
    _run(
        "record_financial_capacity_governance",
        f"{_OWNER}-pw",
        monkeypatch,
        identity,
        **record_args,
    )
    row = FinancialCapacityGovernanceRecordModel._default_manager.get(stage="scope_manifest_review")
    _run(
        "approve_financial_capacity_governance",
        f"{_OWNER}-pw",
        monkeypatch,
        identity,
        approval_id=row.approval_id,
        owner=_OWNER,
    )
    assert FinancialCapacityOwnerApprovalEventModel._default_manager.filter(
        governance_record=row
    ).exists()

    # A legacy dual-control payload recorded by its own approver is still rejected.
    legacy = _review_payload(report, role="independent_reviewer", mode=None)
    review_file.write_text(json.dumps(legacy), encoding="utf-8")
    with pytest.raises(CommandError):
        _run(
            "record_financial_capacity_governance",
            f"{_OWNER}-pw",
            monkeypatch,
            identity,
            **record_args,
        )


# ---- Import receipt and ceiling recording ----------------------------------------------------


def test_import_record_carries_review_mode_inside_its_hashed_payload(tmp_path: Path) -> None:
    from tests.unit.data_center.test_financial_scope_capacity_import import (
        _payloads,
        _prepare,
        _reviews,
    )

    payloads = _payloads(tmp_path)
    dual = _prepare(payloads)
    assert cast(dict[str, object], dual["review"])["review_mode"] == "dual_control"
    assert "single_owner_policy_approval_id" not in cast(dict[str, object], dual["review"])

    owner, reviewer = _reviews(payloads[2])
    single = tuple(
        replace(
            review,
            approved_by=_OWNER,
            recorded_by=_OWNER,
            review_mode="single_owner",
            single_owner_policy_approval_id=_POLICY_ID,
        )
        for review in (owner, reviewer)
    )
    record = _prepare(payloads, reviews=single)
    review = cast(dict[str, object], record["review"])
    assert review["review_mode"] == "single_owner"
    assert review["single_owner_policy_approval_id"] == _POLICY_ID
    assert record["record_sha256"] != dual["record_sha256"]


@pytest.mark.django_db
def test_ceiling_self_recording_needs_an_active_policy_for_its_environment(
    tmp_path: Path,
) -> None:
    from apps.data_center.infrastructure.financial_scope_discovery_governance import (
        self_approval_allowed,
    )
    from tests.unit.data_center.test_financial_scope_capacity_import import _ceiling, _payloads

    ceiling = replace(_ceiling(_payloads(tmp_path)[1]), approved_by=_OWNER)
    assert self_approval_allowed(ceiling, now=_NOW) is False
    _persist_policy(environment="isolated")
    assert self_approval_allowed(ceiling, now=_NOW) is False  # production ceiling, isolated policy
    _persist(
        {
            **_policy_payload(environment="production"),
            "approval_id": "policy-production",
            "event_id": "policy-production-event",
        },
        FinancialCapacityGovernanceRecordModel.SINGLE_OWNER_APPROVAL_POLICY,
    )
    assert self_approval_allowed(ceiling, now=_NOW) is True
    assert self_approval_allowed(replace(ceiling, approved_by="someone-else"), now=_NOW) is False
