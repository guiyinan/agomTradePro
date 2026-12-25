"""Opt-in PostgreSQL evidence for synthetic operator requests only.

The runner requires an explicitly approved window and an empty dedicated local
database. This module never creates a database or accesses external services.
"""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Barrier, Event, Lock
from time import monotonic, sleep

import pytest
from django.conf import settings
from django.db import close_old_connections, connection, connections

from apps.research.application.evidence_operator_spec_lifecycle import (
    ActivateEvidenceOperatorSpec,
    EvidenceOperatorSpecConflict,
    EvidenceOperatorSpecUnavailable,
)
from apps.research.application.evidence_scope import (
    EvidenceScopeAuthorizer,
    EvidenceScopeUnavailable,
)
from apps.research.application.evidence_scope_source_v1 import GetCurrentEvidenceScopeSourceV1
from apps.research.application.evidence_scope_source_v1_provider import (
    EvidenceScopeSourceV1Provider,
)
from apps.research.infrastructure.evidence_models import EvidenceScopeSourceV1Model
from apps.research.infrastructure.evidence_operator_spec_lifecycle_models import (
    ActivatedEvidenceOperatorSpecModel,
    EvidenceOperatorSpecApprovalReceiptModel,
)
from apps.research.infrastructure.evidence_operator_spec_lifecycle_repository import (
    DjangoEvidenceOperatorSpecLifecycleRepository,
)
from apps.research.infrastructure.evidence_scope_source_v1_repository import (
    DjangoEvidenceScopeSourceV1Repository,
    _build_evidence_scope_source_v1_store,
)
from apps.risk_center.application.evidence_operator_spec_approval import (
    ApproveEvidenceOperatorSpec,
    EvidenceOperatorSpecApprovalConflict,
    EvidenceOperatorSpecApprovalUnavailable,
    RegisterEvidenceOperatorSpecApprovalSubject,
)
from apps.risk_center.infrastructure.evidence_operator_spec_approval_models import (
    EvidenceOperatorSpecApprovalRecordModel,
    EvidenceOperatorSpecApprovalSubjectModel,
)
from apps.risk_center.infrastructure.evidence_operator_spec_approval_repository import (
    DjangoEvidenceOperatorSpecApprovalRepository,
)
from tests.component.research import test_evidence_scope_source_v1_repository as scope
from tests.unit.research import test_evidence_operator_spec_lifecycle as research
from tests.unit.research import test_evidence_scope_source_v1_provider as selector
from tests.unit.risk_center import test_evidence_operator_spec_approval as risk
from tests.unit.risk_center import test_evidence_operator_spec_subject_registration as registration

pytestmark = pytest.mark.skipif(
    os.environ.get("EVID02_PG_WINDOW_ACK") != "DATA18_APPROVED",
    reason="Dedicated EVID-02 PostgreSQL window is required",
)

MODELS = (
    EvidenceScopeSourceV1Model,
    EvidenceOperatorSpecApprovalSubjectModel,
    EvidenceOperatorSpecApprovalRecordModel,
    EvidenceOperatorSpecApprovalReceiptModel,
    ActivatedEvidenceOperatorSpecModel,
)


@pytest.fixture(scope="session", autouse=True)
def isolated_schema(django_db_blocker):
    assert settings.SETTINGS_MODULE in {
        "pg_evid02_settings",
        "tests.settings_evidence_operator_spec_pg",
    }
    assert connection.vendor == "postgresql"
    with django_db_blocker.unblock():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_database(), current_schema(), pg_is_in_recovery(), "
                "current_setting('server_version'), current_setting('transaction_isolation')"
            )
            name, schema, standby, version, isolation = cursor.fetchone()
        if (
            name != connection.settings_dict["NAME"]
            or not name.startswith("evid02_pg_test_")
            or schema != "public"
            or standby
            or connection.introspection.table_names()
        ):
            pytest.fail("Refusing a nonempty, nonlocal or non-primary test database")
        if isolation != "read committed":
            pytest.fail("PostgreSQL evidence requires READ COMMITTED")
        metadata = os.environ.get("EVID02_PG_METADATA_PATH")
        if metadata:
            from pathlib import Path

            Path(metadata).write_text(
                json.dumps(
                    {
                        "database": name,
                        "schema": schema,
                        "server_version": version,
                        "transaction_isolation": isolation,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        with connection.schema_editor() as editor:
            for model in MODELS:
                editor.create_model(model)
        try:
            yield
        finally:
            with connection.schema_editor() as editor:
                for model in reversed(MODELS):
                    editor.delete_model(model)


@pytest.fixture(autouse=True)
def clean_synthetic_rows(isolated_schema, django_db_blocker):
    with django_db_blocker.unblock():
        names = ", ".join(connection.ops.quote_name(m._meta.db_table) for m in MODELS)
        with connection.cursor() as cursor:
            cursor.execute(f"TRUNCATE TABLE {names} RESTART IDENTITY")
        yield


class Clock:
    def __init__(self, value: datetime):
        self.value = value

    def now(self):
        return self.value


class Gate:
    """Prove the second backend waits on the first backend's advisory lock."""

    def __init__(self, follower_time: datetime):
        self.barrier = Barrier(2, timeout=15)
        self.holding = Event()
        self.pids = {}
        self.lock = Lock()
        self.follower_time = follower_time

    def enter(self, role):
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            pid = cursor.fetchone()[0]
        with self.lock:
            self.pids[role] = pid
        self.barrier.wait()
        if role == "follower" and not self.holding.wait(15):
            raise AssertionError("leader did not acquire operator lock")

    def acquired(self, role, clock):
        if role == "follower":
            clock.value = self.follower_time
            return
        self.holding.set()
        deadline = monotonic() + 12
        with connections["default"].cursor() as cursor:
            while monotonic() < deadline:
                cursor.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=%s "
                    "AND locktype='advisory' AND NOT granted)",
                    [self.pids["follower"]],
                )
                if cursor.fetchone()[0]:
                    return
                sleep(0.01)
        raise AssertionError("follower never waited for the advisory lock")


class GatedRepository:
    def __init__(self, gate, role, clock):
        super().__init__(clock=clock)
        self.gate, self.role, self.clock = gate, role, clock
        self.entered = False

    def lock_operator(self, operator_id):
        if self.entered:
            return super().lock_operator(operator_id)
        self.entered = True
        self.gate.enter(self.role)
        super().lock_operator(operator_id)
        self.gate.acquired(self.role, self.clock)


class ResearchRepository(GatedRepository, DjangoEvidenceOperatorSpecLifecycleRepository):
    pass


class RiskRepository(GatedRepository, DjangoEvidenceOperatorSpecApprovalRepository):
    pass


def run_two(worker, gate):
    def fresh(role):
        close_old_connections()
        connections["default"].close()
        try:
            return worker(role)
        finally:
            connections["default"].close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(fresh, "leader")
        second = executor.submit(fresh, "follower")
        result = first.result(timeout=40), second.result(timeout=40)
    assert len(set(gate.pids.values())) == 2
    return result


def research_service(definition, approval, repository):
    return ActivateEvidenceOperatorSpec(
        definition_provider=research._DefinitionProvider([definition]),
        approval_query=research._ApprovalQuery([approval]),
        store=repository,
    )


@pytest.mark.parametrize("leader_later", [False, True])
@pytest.mark.parametrize("mismatch", ["none", "credential"])
def test_research_first_winner_different_clocks(leader_later, mismatch):
    definition = research._definition()
    approval = research._approval(definition)
    alternate = (
        research._approval(definition, version="other") if mismatch == "credential" else approval
    )
    leader_time = research.NOW + timedelta(microseconds=2 if leader_later else 1)
    follower_time = research.NOW + timedelta(microseconds=3)
    gate = Gate(follower_time)

    def worker(role):
        clock = Clock(leader_time if role == "leader" else research.NOW)
        repo = ResearchRepository(gate, role, clock)
        chosen = approval if role == "leader" else alternate
        command = replace(
            research._command(),
            approval_id=chosen.approval_id,
            approval_version=chosen.approval_version,
        )
        try:
            return research_service(definition, chosen, repo).execute(command)
        except EvidenceOperatorSpecConflict:
            return None

    winner, replay = run_two(worker, gate)
    assert winner.recorded_at == leader_time
    if mismatch == "none":
        assert replay == winner and replay.approval.valid_until == approval.valid_until
    else:
        assert replay is None
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 1
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 1


@pytest.mark.parametrize("mismatch", ["none", "actor", "subject"])
def test_risk_first_winner_different_clocks(mismatch):
    subject = risk._subject()
    alternate = risk._subject(subject_id="other-subject") if mismatch == "subject" else subject
    gate = Gate(risk.RECORDED_AT + timedelta(microseconds=3))

    def worker(role):
        chosen = subject if role == "leader" else alternate
        actor = (
            risk._approver(actor_id="user:other", user_id=42)
            if role == "follower" and mismatch == "actor"
            else risk._approver()
        )
        clock = Clock(
            risk.RECORDED_AT + timedelta(microseconds=1) if role == "leader" else risk.RECORDED_AT
        )
        repo = RiskRepository(gate, role, clock)
        command = replace(risk._command(), subject_id=chosen.subject_id)
        service = ApproveEvidenceOperatorSpec(
            subject_provider=risk.SubjectProvider([chosen] * 2),
            repository=repo,
            actor=actor,
        )
        try:
            return service.execute(command)
        except EvidenceOperatorSpecApprovalConflict:
            return None

    winner, replay = run_two(worker, gate)
    assert winner.issued_at == risk.RECORDED_AT + timedelta(microseconds=1)
    if mismatch == "none":
        assert replay == winner and replay.valid_until == subject.valid_until
    else:
        assert replay is None
    assert EvidenceOperatorSpecApprovalRecordModel._default_manager.count() == 1
    assert EvidenceOperatorSpecApprovalSubjectModel._default_manager.count() == 1


@pytest.mark.parametrize("mode", ["research", "risk"])
def test_expiry_while_waiting_rejects_replay_without_renewal(mode):
    if mode == "research":
        definition = research._definition()
        approval = research._approval(definition)
        gate = Gate(approval.valid_until)

        def worker(role):
            clock = Clock(
                research.NOW + timedelta(microseconds=1) if role == "leader" else research.NOW
            )
            repository = ResearchRepository(gate, role, clock)
            try:
                return research_service(definition, approval, repository).execute(
                    research._command()
                )
            except EvidenceOperatorSpecUnavailable:
                return None

        winner, rejected = run_two(worker, gate)
        assert winner is not None and rejected is None
        assert winner.approval.valid_until == approval.valid_until
        assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 1
    else:
        subject = risk._subject()
        gate = Gate(subject.valid_until)

        def worker(role):
            clock = Clock(
                risk.RECORDED_AT + timedelta(microseconds=1)
                if role == "leader"
                else risk.RECORDED_AT
            )
            repository = RiskRepository(gate, role, clock)
            service = ApproveEvidenceOperatorSpec(
                subject_provider=risk.SubjectProvider([subject] * 2),
                repository=repository,
                actor=risk._approver(),
            )
            try:
                return service.execute(risk._command())
            except EvidenceOperatorSpecApprovalUnavailable:
                return None

        winner, rejected = run_two(worker, gate)
        assert winner is not None and rejected is None
        assert winner.valid_until == subject.valid_until
        assert EvidenceOperatorSpecApprovalRecordModel._default_manager.count() == 1


def test_root_replay_waiting_for_later_child_sees_current_head():
    definition = research._definition()
    approval = research._approval(definition)
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(clock=Clock(research.NOW))
    root = research_service(definition, approval, repository).execute(research._command())
    child_definition = research._definition(version="v2", supersedes=root.content_hash)
    child_approval = research._approval(child_definition, version="v2")
    gate = Gate(research.NOW + timedelta(seconds=2))

    def worker(role):
        clock = Clock(research.NOW + timedelta(seconds=1) if role == "leader" else research.NOW)
        repo = ResearchRepository(gate, role, clock)
        try:
            if role == "leader":
                return research_service(child_definition, child_approval, repo).execute(
                    research._command(version="v2")
                )
            return research_service(definition, approval, repo).execute(research._command())
        except EvidenceOperatorSpecConflict:
            if role == "leader":
                raise
            return None

    child, rejected = run_two(worker, gate)
    assert child.recorded_at > root.recorded_at and rejected is None
    assert (
        repository.get_head(operator_id=definition.operator_spec.operator_id, as_of=research.NOW)
        == root
    )
    with pytest.raises(
        EvidenceOperatorSpecUnavailable, match="future operator specification as_of"
    ):
        repository.get_head(
            operator_id=definition.operator_spec.operator_id, as_of=gate.follower_time
        )
    observer_clock = Clock(research.NOW)
    observer_clock.value = gate.follower_time
    observer = DjangoEvidenceOperatorSpecLifecycleRepository(clock=observer_clock)
    assert (
        observer.get_head(
            operator_id=definition.operator_spec.operator_id, as_of=gate.follower_time
        )
        == child
    )
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 2
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 2


@pytest.mark.parametrize("mode", ["research", "risk"])
def test_outer_rollback_removes_complete_graph(mode):
    if mode == "research":
        definition = research._definition()
        repository = DjangoEvidenceOperatorSpecLifecycleRepository(clock=Clock(research.NOW))
        with pytest.raises(RuntimeError, match="synthetic rollback"):
            with repository.atomic():
                research_service(definition, research._approval(definition), repository).execute(
                    research._command()
                )
                raise RuntimeError("synthetic rollback")
        assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 0
        assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 0
    else:
        subject = risk._subject()
        repository = DjangoEvidenceOperatorSpecApprovalRepository(clock=Clock(risk.RECORDED_AT))
        service = ApproveEvidenceOperatorSpec(
            subject_provider=risk.SubjectProvider([subject] * 2),
            repository=repository,
            actor=risk._approver(),
        )
        with pytest.raises(RuntimeError, match="synthetic rollback"):
            with repository.atomic():
                service.execute(risk._command())
                raise RuntimeError("synthetic rollback")
        assert EvidenceOperatorSpecApprovalRecordModel._default_manager.count() == 0
        assert EvidenceOperatorSpecApprovalSubjectModel._default_manager.count() == 0


def test_revoked_scope_rejects_current_read_and_preserves_history():
    root = scope._source()
    revoked = scope._source(version="v2", previous=root, status="revoked")
    clock = Clock(revoked.recorded_at)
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
            source_id=root.source_id, source_version=root.source_version, as_of=revoked.recorded_at
        )
        == root
    )
    with pytest.raises(EvidenceScopeUnavailable):
        authorizer.require(artifact=root.artifact, as_of=revoked.recorded_at)


@pytest.mark.parametrize("mismatch", ["none", "actor", "definition", "expired"])
def test_registration_first_winner_and_expiry(mismatch):
    definition = registration._definition()
    alternate = registration._definition(definition_hash=registration.HASH_B)
    follower_time = (
        definition.valid_until
        if mismatch == "expired"
        else registration.RECORDED_AT + timedelta(microseconds=3)
    )
    gate = Gate(follower_time)

    def worker(role):
        chosen = alternate if role == "follower" and mismatch == "definition" else definition
        actor = (
            registration._actor(user_id=42, actor_id="django-user:42")
            if role == "follower" and mismatch == "actor"
            else registration._actor()
        )
        clock = Clock(
            registration.RECORDED_AT + timedelta(microseconds=1)
            if role == "leader"
            else registration.RECORDED_AT
        )
        repository = RiskRepository(gate, role, clock)
        service = RegisterEvidenceOperatorSpecApprovalSubject(
            definition_provider=registration.DefinitionProvider([chosen] * 2),
            repository=repository,
            actor=actor,
        )
        try:
            return service.execute(registration._command())
        except (EvidenceOperatorSpecApprovalConflict, EvidenceOperatorSpecApprovalUnavailable):
            if role == "leader":
                raise
            return None

    winner, replay = run_two(worker, gate)
    assert winner.requested_at == registration.RECORDED_AT + timedelta(microseconds=1)
    assert winner.valid_until == definition.valid_until
    assert replay == winner if mismatch == "none" else replay is None
    assert EvidenceOperatorSpecApprovalSubjectModel._default_manager.count() == 1


def test_competing_successors_leave_one_current_head():
    root_definition = research._definition()
    root_approval = research._approval(root_definition)
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(clock=Clock(research.NOW))
    root = research_service(root_definition, root_approval, repository).execute(research._command())
    definitions = {
        role: research._definition(version=version, supersedes=root.content_hash)
        for role, version in (("leader", "v2"), ("follower", "v3"))
    }
    gate = Gate(research.NOW + timedelta(seconds=2))

    def worker(role):
        definition = definitions[role]
        version = definition.operator_spec.operator_version
        approval = research._approval(definition, version=version)
        clock = Clock(research.NOW + timedelta(seconds=1) if role == "leader" else research.NOW)
        repo = ResearchRepository(gate, role, clock)
        try:
            return research_service(definition, approval, repo).execute(
                research._command(version=version)
            )
        except EvidenceOperatorSpecConflict:
            if role == "leader":
                raise
            return None

    winner, rejected = run_two(worker, gate)
    assert rejected is None and winner.definition.supersedes_activation_hash == root.content_hash
    assert winner.recorded_at > root.recorded_at
    assert (
        repository.get_head(operator_id=root.operator_spec.operator_id, as_of=research.NOW) == root
    )
    with pytest.raises(
        EvidenceOperatorSpecUnavailable, match="future operator specification as_of"
    ):
        repository.get_head(operator_id=root.operator_spec.operator_id, as_of=gate.follower_time)
    observer_clock = Clock(research.NOW)
    observer_clock.value = gate.follower_time
    observer = DjangoEvidenceOperatorSpecLifecycleRepository(clock=observer_clock)
    assert (
        observer.get_head(operator_id=root.operator_spec.operator_id, as_of=gate.follower_time)
        == winner
    )
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 2
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 2


@pytest.mark.parametrize("mode", ["research", "risk"])
def test_rolled_back_leader_cannot_win_for_waiting_connection(mode):
    base = research.NOW if mode == "research" else risk.RECORDED_AT
    gate = Gate(base + timedelta(seconds=2))

    def worker(role):
        clock = Clock(base + timedelta(seconds=1) if role == "leader" else base)
        if mode == "research":
            definition = research._definition()
            repo = ResearchRepository(gate, role, clock)
            service = research_service(definition, research._approval(definition), repo)
            command = research._command()
        else:
            subject = risk._subject()
            repo = RiskRepository(gate, role, clock)
            service = ApproveEvidenceOperatorSpec(
                subject_provider=risk.SubjectProvider([subject] * 2),
                repository=repo,
                actor=risk._approver(),
            )
            command = risk._command()
        if role == "leader":
            with pytest.raises(RuntimeError, match="synthetic rollback"):
                with repo.atomic():
                    service.execute(command)
                    raise RuntimeError("synthetic rollback")
            return None
        return service.execute(command)

    rolled_back, winner = run_two(worker, gate)
    assert rolled_back is None and winner is not None
    if mode == "research":
        assert winner.recorded_at == gate.follower_time
        assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 1
        assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 1
    else:
        assert winner.issued_at == gate.follower_time
        assert EvidenceOperatorSpecApprovalRecordModel._default_manager.count() == 1
        assert EvidenceOperatorSpecApprovalSubjectModel._default_manager.count() == 1


@pytest.mark.parametrize("mode", ["research", "risk"])
def test_real_server_clock_reuses_original_signature(mode):
    from datetime import UTC

    from apps.research.domain.evidence_contracts import EvidenceOperatorSpec
    from apps.research.domain.evidence_operator_spec_lifecycle import EvidenceOperatorSpecDefinition
    from apps.risk_center.domain.evidence_operator_spec_approval import (
        EvidenceOperatorSpecApprovalSubject,
    )

    class WallClock:
        def __init__(self):
            self.value = None
            self.reads = []

        def now(self):
            value = datetime.now(UTC)
            self.reads.append(value)
            return value

    now = datetime.now(UTC)
    gate = Gate(now)
    clocks = {role: WallClock() for role in ("leader", "follower")}
    if mode == "research":
        original = research._definition().operator_spec
        spec = EvidenceOperatorSpec.create(
            operator_id=original.operator_id,
            operator_version=original.operator_version,
            research_family=original.research_family,
            output_artifact_type=original.output_artifact_type,
            claim_kind=original.claim_kind,
            method_kind=original.method_kind,
            required_input_roles=original.required_input_roles,
            dependency_flags=original.dependency_flags,
            maximum_permission=original.maximum_permission,
            requires_track_record=original.requires_track_record,
            activated_at=now - timedelta(hours=1),
            valid_until=now + timedelta(hours=1),
        )
        definition = EvidenceOperatorSpecDefinition.create(
            operator_spec=spec, supersedes_activation_hash=None
        )
        approval = replace(
            research._approval(definition),
            issued_at=now - timedelta(minutes=1),
            valid_until=now + timedelta(minutes=30),
        )
        command = replace(research._command(), as_of=now)
    else:
        subject = EvidenceOperatorSpecApprovalSubject.create(
            subject_id="synthetic-wall-clock-subject",
            subject_version="v1",
            operator_id="sector-score",
            operator_version="1",
            definition_hash="a" * 64,
            supersedes_activation_hash=None,
            requested_by=risk._requester(),
            requested_at=now - timedelta(minutes=1),
            valid_until=now + timedelta(hours=1),
        )
        command = replace(
            risk._command(),
            subject_id=subject.subject_id,
            subject_version=subject.subject_version,
            as_of=now,
        )

    def worker(role):
        if mode == "research":
            repository = ResearchRepository(gate, role, clocks[role])
            return research_service(definition, approval, repository).execute(command)
        repository = RiskRepository(gate, role, clocks[role])
        return ApproveEvidenceOperatorSpec(
            subject_provider=risk.SubjectProvider([subject] * 2),
            repository=repository,
            actor=risk._approver(),
        ).execute(command)

    winner, replay = run_two(worker, gate)
    assert replay == winner
    signed_at = winner.recorded_at if mode == "research" else winner.issued_at
    assert clocks["leader"].reads[0] == signed_at
    assert clocks["follower"].reads[0] > signed_at
    assert (
        (winner.approval.valid_until == approval.valid_until)
        if mode == "research"
        else (winner.valid_until == subject.valid_until)
    )


def test_terminal_operator_grant_rejects_reissue():
    from tests.component.research.test_evidence_operator_spec_grant_revocation import (
        assert_terminal_revocation,
    )

    assert_terminal_revocation()
