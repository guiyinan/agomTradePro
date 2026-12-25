"""Opt-in PostgreSQL tests for synthetic Research operator-spec ledger requests.

All providers and approvals here are marked synthetic. These tests exercise the
real Research Application/repository and do not represent owner sign-off.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Barrier, Lock
from urllib.parse import unquote, urlsplit

import django
import pytest

# Django must initialize before importing model modules.
# ruff: noqa: E402


os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "tests.settings_evidence_scope_source_v1_postgres",
)
django.setup()

from django.conf import settings
from django.db import close_old_connections, connection, connections

from apps.research.application.evidence_operator_spec_lifecycle import (
    ActivateEvidenceOperatorSpec,
    ActivateEvidenceOperatorSpecCommand,
    EvidenceOperatorSpecConflict,
    EvidenceOperatorSpecOwnerApproval,
)
from apps.research.domain.evidence_operator_spec_lifecycle import (
    ActivatedEvidenceOperatorSpec,
    EvidenceOperatorSpecDefinition,
)
from apps.research.infrastructure.evidence_operator_spec_lifecycle_models import (
    ActivatedEvidenceOperatorSpecModel,
    EvidenceOperatorSpecApprovalReceiptModel,
)
from apps.research.infrastructure.evidence_operator_spec_lifecycle_repository import (
    DjangoEvidenceOperatorSpecLifecycleRepository,
)
from tests.component.research import test_evidence_operator_spec_lifecycle_repository as lifecycle
from tests.component.research import (
    test_evidence_scope_source_v1_postgres_concurrency as scope_harness,
)

pytestmark = pytest.mark.django_db(transaction=True)

_OPT_IN = "AGOM_EVIDENCE_SCOPE_PG_CONCURRENCY_EVIDENCE"
_DATABASE_URL = "AGOM_EVIDENCE_SCOPE_PG_TEST_DATABASE_URL"
_OPERATOR_ID = "scenario-probability"
_APPROVER = "synthetic-evid02-test-owner"
NOW = lifecycle.NOW


@pytest.fixture(scope="module", autouse=True)
def _operator_spec_schema(
    request: pytest.FixtureRequest,
    django_db_blocker: object,
) -> Iterator[None]:
    """Refuse missing opt-in/non-empty target tables before touching schema."""

    if os.environ.get(_OPT_IN, "").strip() != "1":
        pytest.skip(f"PostgreSQL evidence is opt-in; set {_OPT_IN}=1")
    if settings.SETTINGS_MODULE != "tests.settings_evidence_scope_source_v1_postgres":
        pytest.fail("operator-spec PostgreSQL evidence requires its isolated test settings")
    database_url = os.environ.get(_DATABASE_URL, "").strip()
    if not database_url:
        pytest.fail(f"{_DATABASE_URL} is required when {_OPT_IN}=1")
    parsed = urlsplit(database_url)
    configured_name = unquote(parsed.path.removeprefix("/"))
    if parsed.scheme not in {"postgres", "postgresql"}:
        pytest.fail(f"{_DATABASE_URL} must use a PostgreSQL URL")
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1", "postgres", "postgresql", "db"}:
        pytest.fail(f"{_DATABASE_URL} must target a loopback or test-service host")
    if (
        "evidence" not in configured_name.lower()
        or "test" not in configured_name.lower()
        or any(
            token in configured_name.lower() for token in ("prod", "production", "primary", "live")
        )
    ):
        pytest.fail(f"{_DATABASE_URL} must target a disposable evidence test database")

    # The opt-in guard above deliberately precedes pytest-django's DB setup.
    request.getfixturevalue("django_db_setup")
    expected_test_name = f"test_{configured_name}"
    tables = {
        EvidenceOperatorSpecApprovalReceiptModel._meta.db_table: EvidenceOperatorSpecApprovalReceiptModel,
        ActivatedEvidenceOperatorSpecModel._meta.db_table: ActivatedEvidenceOperatorSpecModel,
    }
    created = False
    with django_db_blocker.unblock():  # type: ignore[attr-defined]
        scope_harness._require_postgresql_evidence()
        runtime_name = str(connection.settings_dict.get("NAME", ""))
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            row = cursor.fetchone()
        if runtime_name != expected_test_name or row is None or row[0] != expected_test_name:
            pytest.fail("operator-spec PostgreSQL evidence refused a non-isolated database")

        existing = set(connection.introspection.table_names()) & set(tables)
        if existing and existing != set(tables):
            pytest.fail("operator-spec PostgreSQL evidence refused a partial ledger schema")
        if existing:
            for table_name, model in tables.items():
                quoted = connection.ops.quote_name(table_name)
                with connection.cursor() as cursor:
                    cursor.execute(f"SELECT COUNT(*) FROM {quoted}")
                    count = int(cursor.fetchone()[0])
                    description = connection.introspection.get_table_description(
                        cursor,
                        table_name,
                    )
                if count:
                    pytest.fail(
                        "operator-spec PostgreSQL evidence refused non-empty lifecycle tables; "
                        "existing rows were left untouched"
                    )
                actual_columns = {column.name for column in description}
                expected_columns = {
                    field.column for field in model._meta.local_fields if field.column
                }
                if actual_columns != expected_columns:
                    pytest.fail("operator-spec ledger table columns differ from the model")
        else:
            with connection.schema_editor() as editor:
                editor.create_model(EvidenceOperatorSpecApprovalReceiptModel)
                editor.create_model(ActivatedEvidenceOperatorSpecModel)
            created = True

    yield

    if created:
        with django_db_blocker.unblock():  # type: ignore[attr-defined]
            for table_name in tables:
                quoted = connection.ops.quote_name(table_name)
                with connection.cursor() as cursor:
                    cursor.execute(f"SELECT COUNT(*) FROM {quoted}")
                    if int(cursor.fetchone()[0]):
                        pytest.fail("cleanup refused to drop a non-empty lifecycle table")
            with connection.schema_editor() as editor:
                editor.delete_model(ActivatedEvidenceOperatorSpecModel)
                editor.delete_model(EvidenceOperatorSpecApprovalReceiptModel)


@pytest.fixture(autouse=True)
def _clear_synthetic_rows(
    _operator_spec_schema: None,
    django_db_blocker: object,
) -> Iterator[None]:
    """Clear only the two preflight-empty synthetic lifecycle tables."""

    with django_db_blocker.unblock():  # type: ignore[attr-defined]
        _truncate_rows()
    yield
    with django_db_blocker.unblock():  # type: ignore[attr-defined]
        _truncate_rows()


def _truncate_rows() -> None:
    """Truncate only Research's disposable approval and activation tables."""

    names = (
        connection.ops.quote_name(ActivatedEvidenceOperatorSpecModel._meta.db_table),
        connection.ops.quote_name(EvidenceOperatorSpecApprovalReceiptModel._meta.db_table),
    )
    with connection.cursor() as cursor:
        cursor.execute(f"TRUNCATE TABLE {', '.join(names)} RESTART IDENTITY")


def _definition(
    *,
    version: str,
    supersedes: str | None = None,
) -> EvidenceOperatorSpecDefinition:
    """Return a synthetic spec using the established lifecycle test factory."""

    return lifecycle._definition(version=version, supersedes=supersedes)


def _approval(definition: EvidenceOperatorSpecDefinition) -> EvidenceOperatorSpecOwnerApproval:
    """Return an explicitly synthetic approval projection for one spec."""

    version = definition.operator_spec.operator_version
    base = lifecycle._approval(definition, version=version)
    return replace(
        base,
        approval_id=f"synthetic-evid02-pg-approval-{version}",
        approval_version="synthetic-v1",
        owner_record_id=f"synthetic-evid02-pg-owner-record-{version}",
        owner_record_version="synthetic-v1",
        owner_record_hash="d" * 64,
        approved_by=_APPROVER,
        issued_at=NOW - timedelta(days=2),
        valid_until=NOW + timedelta(days=10),
    )


def _service(
    definition: EvidenceOperatorSpecDefinition,
    approval: EvidenceOperatorSpecOwnerApproval,
    repository: DjangoEvidenceOperatorSpecLifecycleRepository,
) -> ActivateEvidenceOperatorSpec:
    """Compose the production Application with the existing synthetic ports."""

    return ActivateEvidenceOperatorSpec(
        definition_provider=lifecycle._DefinitionProvider(definition),
        approval_query=lifecycle._ApprovalQuery(approval),
        store=repository,
    )


def _command(approval: EvidenceOperatorSpecOwnerApproval) -> ActivateEvidenceOperatorSpecCommand:
    """Create the ID-only command for one synthetic fixture request."""

    return ActivateEvidenceOperatorSpecCommand(
        operator_id=approval.operator_id,
        operator_version=approval.operator_version,
        approval_id=approval.approval_id,
        approval_version=approval.approval_version,
        as_of=NOW,
    )


class _RaceProbe:
    """Record both heads/PIDs and hold requests at the real append boundary."""

    def __init__(self) -> None:
        self.barrier = Barrier(2)
        self._lock = Lock()
        self.backend_pids: list[int] = []
        self.head_hashes: list[str | None] = []
        self.records: list[ActivatedEvidenceOperatorSpec] = []

    def head(self, value: ActivatedEvidenceOperatorSpec | None) -> None:
        """Record the actual head read by one Application request."""

        with self._lock:
            self.head_hashes.append(None if value is None else value.content_hash)

    def lock_gate(self) -> None:
        """Align two backends before either acquires the operator lock."""

        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            row = cursor.fetchone()
        if row is None:
            raise AssertionError("PostgreSQL did not return a backend PID")
        with self._lock:
            self.backend_pids.append(int(row[0]))
        self.barrier.wait(timeout=30)

    def record(self, record: ActivatedEvidenceOperatorSpec) -> None:
        """Record the sole successful append under the operator lock."""
        with self._lock:
            self.records.append(record)


class _BarrierRepository(DjangoEvidenceOperatorSpecLifecycleRepository):
    """Test-only synchronization wrapper around production persistence."""

    def __init__(self, probe: _RaceProbe, *, clock: lifecycle._Clock) -> None:
        super().__init__(clock=clock)
        self._probe = probe
        self._gated = False
        self._head_seen = False

    def lock_operator(self, operator_id: str) -> None:
        """Synchronize before the first acquisition, including reentrant calls."""
        if not self._gated:
            self._gated = True
            self._probe.lock_gate()
        super().lock_operator(operator_id)

    def get_head(
        self,
        *,
        operator_id: str,
        as_of: datetime,
    ) -> ActivatedEvidenceOperatorSpec | None:
        """Record the real head before the synchronized append attempt."""

        value = super().get_head(operator_id=operator_id, as_of=as_of)
        if not self._head_seen:
            self._head_seen = True
            self._probe.head(value)
        return value

    def append_graph(
        self,
        record: ActivatedEvidenceOperatorSpec,
    ) -> ActivatedEvidenceOperatorSpec:
        """Record the winner and use production append behavior."""

        self._probe.record(record)
        return super().append_graph(record)


def _worker(
    definition: EvidenceOperatorSpecDefinition,
    approval: EvidenceOperatorSpecOwnerApproval,
    probe: _RaceProbe,
    recorded_at: datetime,
) -> tuple[str, str | None]:
    """Issue one synthetic Application request on a fresh database connection."""

    close_old_connections()
    connections["default"].close()
    try:
        repository = _BarrierRepository(probe, clock=lifecycle._Clock(recorded_at))
        try:
            result = _service(definition, approval, repository).execute(_command(approval))
        except EvidenceOperatorSpecConflict:
            return "conflict", None
        return "activated", result.content_hash
    finally:
        connections["default"].close()


def _race(
    first: tuple[EvidenceOperatorSpecDefinition, EvidenceOperatorSpecOwnerApproval],
    second: tuple[EvidenceOperatorSpecDefinition, EvidenceOperatorSpecOwnerApproval],
    probe: _RaceProbe,
    recorded_at: datetime,
) -> tuple[tuple[str, str | None], tuple[str, str | None]]:
    """Run two requests and require both to reach the same append window."""

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = (
            executor.submit(_worker, *first, probe, recorded_at),
            executor.submit(_worker, *second, probe, recorded_at),
        )
        return futures[0].result(timeout=45), futures[1].result(timeout=45)


def _assert_two_backends(probe: _RaceProbe) -> None:
    """Prove two backend sessions reached the concurrent append boundary."""

    assert len(probe.backend_pids) == 2
    assert len(set(probe.backend_pids)) == 2
    assert len(probe.records) == 1
    assert len(probe.head_hashes) == 2


def _assert_complete_graph() -> None:
    """Require one Research activation for each stored approval receipt."""

    receipts = EvidenceOperatorSpecApprovalReceiptModel._default_manager
    activations = ActivatedEvidenceOperatorSpecModel._default_manager
    assert receipts.filter(activated_operator_spec__isnull=True).count() == 0
    assert receipts.count() == activations.count()


def _seed_root() -> tuple[
    EvidenceOperatorSpecDefinition,
    EvidenceOperatorSpecOwnerApproval,
    ActivatedEvidenceOperatorSpec,
]:
    """Create one synthetic approval+activation root through the Application."""

    definition = _definition(version="synthetic-v1")
    approval = _approval(definition)
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(clock=lifecycle._Clock(NOW))
    root = _service(definition, approval, repository).execute(_command(approval))
    return definition, approval, root


def test_same_request_race_is_idempotent() -> None:
    """Identical requests return one exact activation and approval receipt."""

    definition = _definition(version="synthetic-v1")
    approval = _approval(definition)
    probe = _RaceProbe()
    results = _race((definition, approval), (definition, approval), probe, NOW)

    _assert_two_backends(probe)
    assert probe.head_hashes[0] is None
    assert probe.head_hashes[1] is not None
    assert {status for status, _ in results} == {"activated"}
    assert results[0][1] == results[1][1]
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 1
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 1
    _assert_complete_graph()
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(clock=lifecycle._Clock(NOW))
    current = repository.get_head(
        operator_id=_OPERATOR_ID,
        as_of=NOW,
    )
    assert current is not None and current.content_hash == results[0][1]
    assert repository.get_active(operator_id=_OPERATOR_ID, as_of=NOW) == current


def test_different_approvals_race_for_empty_head_with_one_winner() -> None:
    """Distinct synthetic root approvals cannot create two current roots."""

    first = (_definition(version="synthetic-v1-a"), None)
    second = (_definition(version="synthetic-v1-b"), None)
    first_pair = (first[0], _approval(first[0]))
    second_pair = (second[0], _approval(second[0]))
    probe = _RaceProbe()
    results = _race(first_pair, second_pair, probe, NOW)

    _assert_two_backends(probe)
    assert probe.head_hashes[0] is None
    assert probe.head_hashes[1] is not None
    assert sorted(status for status, _ in results) == ["activated", "conflict"]
    winner_hash = next(content_hash for status, content_hash in results if status == "activated")
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(clock=lifecycle._Clock(NOW))
    current = repository.get_head(
        operator_id=_OPERATOR_ID,
        as_of=NOW,
    )
    assert current is not None and current.content_hash == winner_hash
    assert repository.get_active(operator_id=_OPERATOR_ID, as_of=NOW) == current
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 1
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 1
    _assert_complete_graph()
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.get().approval_id == (
        current.approval.approval_id
    )


def test_competing_successors_from_same_head_leave_one_complete_chain() -> None:
    """Two distinct approvals from one head leave one activation and no orphan."""

    _, root_approval, root = _seed_root()
    first_definition = _definition(version="synthetic-v2-a", supersedes=root.content_hash)
    second_definition = _definition(version="synthetic-v2-b", supersedes=root.content_hash)
    first_approval = _approval(first_definition)
    second_approval = _approval(second_definition)
    probe = _RaceProbe()
    race_time = NOW + timedelta(minutes=1)
    results = _race(
        (first_definition, first_approval),
        (second_definition, second_approval),
        probe,
        race_time,
    )

    _assert_two_backends(probe)
    assert probe.head_hashes[0] == root.content_hash
    assert probe.head_hashes[1] != root.content_hash
    assert {record.definition.supersedes_activation_hash for record in probe.records} == {
        root.content_hash,
    }
    assert sorted(status for status, _ in results) == ["activated", "conflict"]
    winner_hash = next(content_hash for status, content_hash in results if status == "activated")
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(
        clock=lifecycle._Clock(race_time),
    )
    current = repository.get_head(operator_id=_OPERATOR_ID, as_of=race_time)
    assert current is not None and current.content_hash == winner_hash
    assert current.definition.supersedes_activation_hash == root.content_hash
    assert repository.get_active(operator_id=_OPERATOR_ID, as_of=race_time) == current
    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 2
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 2
    _assert_complete_graph()
    assert set(
        EvidenceOperatorSpecApprovalReceiptModel._default_manager.values_list(
            "approval_id",
            flat=True,
        )
    ) == {root_approval.approval_id, current.approval.approval_id}


def test_outer_rollback_removes_receipt_and_preserves_current_head() -> None:
    """Caller rollback leaves neither an orphan receipt nor a false child head."""

    _, _, root = _seed_root()
    definition = _definition(version="synthetic-v2-rollback", supersedes=root.content_hash)
    approval = _approval(definition)
    race_time = NOW + timedelta(minutes=1)
    repository = DjangoEvidenceOperatorSpecLifecycleRepository(
        clock=lifecycle._Clock(race_time),
    )
    with pytest.raises(RuntimeError, match="synthetic forced rollback"):
        with repository.atomic():
            _service(definition, approval, repository).execute(_command(approval))
            raise RuntimeError("synthetic forced rollback")

    assert EvidenceOperatorSpecApprovalReceiptModel._default_manager.count() == 1
    assert ActivatedEvidenceOperatorSpecModel._default_manager.count() == 1
    _assert_complete_graph()
    assert repository.get_head(operator_id=_OPERATOR_ID, as_of=race_time) == root
    assert repository.get_active(operator_id=_OPERATOR_ID, as_of=race_time) == root
