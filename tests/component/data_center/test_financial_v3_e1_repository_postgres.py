"""PostgreSQL source tests for v3 date-only repository guards.

The accepted verifier below is an explicit synthetic test double used only to
exercise repository SQL and plumbing. It does not qualify C2, a numeric body,
or production data. Formal E1 qualification still requires the real composed
verifier and independent capture evidence.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import NoReturn
from uuid import UUID, uuid4

import pytest
from django.db import DEFAULT_DB_ALIAS, connection, transaction
from django.utils import timezone

from apps.audit.application.data_fetch_audit import AppendDataFetchAuditObservationUseCase
from apps.audit.domain.system_audit_event import AuditScopeRef, SystemAuditEvent
from apps.audit.infrastructure.system_audit_event_outbox_coordinator import (
    DjangoSystemAuditEventOutboxCoordinator,
)
from apps.audit.infrastructure.system_audit_models import SystemAuditEventModel
from apps.audit.infrastructure.system_audit_outbox_models import SystemAuditOutboxModel
from apps.audit.infrastructure.system_audit_outbox_repository import (
    DjangoSystemAuditOutboxRepository,
)
from apps.data_center.application.financial_e1_capture_use_case import (
    FinancialE1NativeRowIdentity,
)
from apps.data_center.application.financial_e1_discovery_runner import (
    FinancialE1FactWriteCandidate,
)
from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactVerificationRequest,
)
from apps.data_center.application.publication_utils import publication_member_from_reference
from apps.data_center.domain.control_plane import SyncRun, SyncRunStatus
from apps.data_center.domain.entities import FinancialFact, RawAudit
from apps.data_center.domain.financial_next_session_witness import (
    FinancialNativeRowBinding,
    FinancialNextSessionSourceTimeWitnessV3,
)
from apps.data_center.domain.financial_numeric_evidence import (
    FinancialMetricSourceContract,
    NativeFinancialMetricObservation,
)
from apps.data_center.domain.financial_numeric_source_qualification import (
    FinancialNumericSourceContextRequirement,
    FinancialNumericSourceDocumentCaptureReference,
    FinancialNumericSourceQualification,
)
from apps.data_center.domain.financial_source_evidence import (
    FINANCIAL_FACT_DATASET_KEY,
    FinancialFactDecisionEvidence,
    FinancialFactSourceEvidence,
)
from apps.data_center.infrastructure.audited_sync_runtime import (
    DjangoDataCenterSyncUnitOfWork,
)
from apps.data_center.infrastructure.control_plane_repositories import SyncRunRepository
from apps.data_center.infrastructure.financial_e1_discovery_v3_writer import (
    FinancialE1V3FactWriterReadback,
)
from apps.data_center.infrastructure.financial_fact_repository import FinancialFactRepository
from apps.data_center.infrastructure.financial_fact_write_guard import (
    FinancialFactProvenanceConflictError,
)
from apps.data_center.infrastructure.financial_numeric_qualification.balance_verifier import (
    AKSHARE_BALANCE_FINANCIAL_DATA_ENDPOINT,
)
from apps.data_center.infrastructure.financial_source_time_matchers import (
    AKSHARE_MAIN_FINANCIAL_DATA_ENDPOINT,
)
from apps.data_center.infrastructure.models import FinancialFactModel, RawAuditModel, SyncRunModel
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.publication_member_store import publication_fact_content_hashes
from tests.support.native_postgres_database import assert_native_postgres_test_database
from tests.unit.data_center.test_financial_next_session_witness import _witness

pytestmark = pytest.mark.django_db(
    transaction=True,
    available_apps=["apps.data_center"],
)


@pytest.fixture(autouse=True)
def _require_native_test_database(
    transactional_db: None,
    request: pytest.FixtureRequest,
) -> None:
    """Require applied migrations and the explicit isolated native test database."""

    del transactional_db
    if request.config.getoption("nomigrations", default=False):
        pytest.fail("v3 repository contracts require actual migrations")
    assert_native_postgres_test_database()


class _AcceptSyntheticV3:
    """Accept only as a test double to exercise repository storage and selection."""

    def __init__(self) -> None:
        self.requests: list[FinancialV3FactVerificationRequest] = []

    def verify(
        self,
        fact: FinancialFact,
        request: FinancialV3FactVerificationRequest,
    ) -> bool:
        """Record the request without claiming real evidence qualification."""

        assert fact.numeric_schema == "native-decimal-v2"
        self.requests.append(request)
        return True


def _synthetic_v3_fact(*, metric_code: str | None = None) -> FinancialFact:
    """Build one locally valid synthetic date-only v3 fact without external fixtures."""

    from apps.data_center.infrastructure.financial_response_body_store import _location_for

    witness = _witness()
    original = witness.financial_row
    artifact = replace(
        original.artifact_reference, location=_location_for(original.artifact_reference.capture_id)
    )
    row = replace(original, artifact_reference=artifact)
    unique_metric = metric_code or f"e1.synthetic.{uuid4().hex}"
    unique_row_id = f"synthetic-row-{uuid4().hex}"
    row = replace(row, metric_code=unique_metric, native_row_id=unique_row_id)
    witness = replace(witness, financial_row=row)
    artifact = row.artifact_reference
    unit = "synthetic-unit"
    contract = FinancialMetricSourceContract(
        provider=artifact.evidence.request_scope.provider_name,
        dataset_key=FINANCIAL_FACT_DATASET_KEY,
        metric_code=unique_metric,
        source_field="synthetic_source_value",
        source_unit=unit,
        canonical_unit=unit,
        scale_numerator=1,
        scale_denominator=1,
        contract_version="synthetic-e1-v3.v1",
        origin="native",
    )
    observation = NativeFinancialMetricObservation.from_raw_value(
        contract=contract,
        raw_value=Decimal("1.25"),
        source_field=contract.source_field,
        body_sha256=artifact.evidence.body_sha256,
        native_row_id=unique_row_id,
    )
    fact = FinancialFact(
        asset_code=row.asset_code,
        period_end=row.period_end,
        period_type=row.period_type,
        metric_code=unique_metric,
        value=Decimal(observation.canonical_value),
        unit=unit,
        source=contract.provider,
        report_date=row.notice_date,
        available_at=witness.available_at,
        fetched_at=artifact.evidence.response_completed_at + timedelta(seconds=1),
        source_evidence=FinancialFactSourceEvidence(
            announced_at=None,
            source_record_id=unique_row_id,
            raw_payload_hash=artifact.evidence.body_sha256,
        ),
        decision_evidence=FinancialFactDecisionEvidence(
            artifact_reference=artifact,
            native_asset_code=row.asset_code,
            native_period_end=row.period_end,
            native_row_id=unique_row_id,
            source_time_witness_v3=witness,
        ),
        numeric_schema="native-decimal-v2",
        numeric_evidence=observation,
    )
    fact.__post_init__()
    return fact


def _new_synthetic_capture_version(
    fact: FinancialFact, *, capture_id: UUID | None = None, body_sha256: str = "f" * 64
) -> FinancialFact:
    """Build a new-body synthetic proof over the same date-only natural key."""

    decision = fact.decision_evidence
    source = fact.source_evidence
    observation = fact.numeric_evidence
    assert decision is not None
    assert source is not None
    assert observation is not None
    witness = decision.source_time_witness_v3
    assert witness is not None
    artifact = replace(
        decision.artifact_reference,
        capture_id=capture_id or uuid4(),
        evidence=replace(
            decision.artifact_reference.evidence,
            body_sha256=body_sha256,
        ),
    )
    row = replace(
        witness.financial_row,
        artifact_reference=artifact,
        row_projection_sha256="e" * 64,
    )
    next_witness = replace(witness, financial_row=row)
    next_fact = replace(
        fact,
        source_evidence=replace(source, raw_payload_hash=body_sha256),
        decision_evidence=replace(
            decision,
            artifact_reference=artifact,
            source_time_witness_v3=next_witness,
        ),
        numeric_evidence=replace(observation, body_sha256=body_sha256),
    )
    next_fact.__post_init__()
    return next_fact


def _request(
    purpose: FinancialNumericVerificationPurpose,
    *,
    known_at: datetime | None = None,
) -> FinancialV3FactVerificationRequest:
    """Build an exact current or explicit point-in-time verifier request."""

    return FinancialV3FactVerificationRequest(purpose=purpose, known_at=known_at)


def _require_postgres() -> None:
    """Keep this source explicit when run under SQLite developer settings."""

    if connection.vendor != "postgresql":
        pytest.skip("v3 current UOW and repository contract requires PostgreSQL")


def test_v3_write_without_qualified_verifier_blocks_before_any_fact_insert() -> None:
    """Date-only ANN absence is never a substitute for the current full verifier."""

    _require_postgres()
    fact = _synthetic_v3_fact()
    assert fact.source_evidence is not None and fact.source_evidence.announced_at is None
    request = _request(FinancialNumericVerificationPurpose.CURRENT_WRITE)
    before = (
        FinancialFactModel._default_manager.using(DEFAULT_DB_ALIAS)
        .filter(metric_code=fact.metric_code)
        .count()
    )
    repository = FinancialFactRepository()

    with pytest.raises(FinancialFactProvenanceConflictError):
        repository.bulk_upsert([fact], verification_request=request)

    after = (
        FinancialFactModel._default_manager.using(DEFAULT_DB_ALIAS)
        .filter(metric_code=fact.metric_code)
        .count()
    )
    assert after == before == 0


@pytest.mark.parametrize("missing", [False, True])
def test_unbound_notice_stops_the_whole_v3_write(missing: bool) -> None:
    """One conflicting report date blocks a mixed batch without inserting its peer."""
    _require_postgres()
    good = _synthetic_v3_fact()
    other = _synthetic_v3_fact()
    changed = replace(other, report_date=None if missing else other.period_end)
    verifier = _AcceptSyntheticV3()
    repo = FinancialFactRepository(v3_evidence_verifier=verifier)
    with pytest.raises(FinancialFactProvenanceConflictError, match="date-only notice"):
        repo.bulk_upsert(
            [good, changed],
            verification_request=_request(FinancialNumericVerificationPurpose.CURRENT_WRITE),
        )
    assert not FinancialFactModel._default_manager.filter(
        metric_code__in=(good.metric_code, other.metric_code)
    ).exists()


def test_v3_readback_pit_selector_and_publication_guard_are_explicit() -> None:
    """A stored ANN-null row is selected for PIT and still needs its real verifier."""

    _require_postgres()
    fact = _synthetic_v3_fact()
    witness = fact.decision_evidence.source_time_witness_v3
    assert witness is not None
    assert fact.source_evidence is not None and fact.source_evidence.announced_at is None
    synthetic = _AcceptSyntheticV3()
    writer = FinancialFactRepository(v3_evidence_verifier=synthetic)
    assert (
        writer.bulk_upsert(
            [fact],
            verification_request=_request(FinancialNumericVerificationPurpose.CURRENT_WRITE),
        )
        == 1
    )
    stored = FinancialFactModel._default_manager.using(DEFAULT_DB_ALIAS).get(
        metric_code=fact.metric_code
    )
    assert stored.announced_at is None
    assert stored.report_date == witness.financial_row.notice_date
    assert stored.source_record_id == fact.source_evidence.source_record_id
    assert stored.raw_payload_hash == fact.decision_evidence.artifact_reference.evidence.body_sha256

    unverified = FinancialFactRepository()
    with pytest.raises(FinancialFactProvenanceConflictError):
        unverified.get_facts(
            fact.asset_code,
            fact_pks=(str(stored.pk),),
            limit=1,
            verification_request=_request(FinancialNumericVerificationPurpose.CURRENT_READ),
        )
    current_readback = writer.get_facts(
        fact.asset_code,
        fact_pks=(str(stored.pk),),
        limit=1,
        verification_request=_request(FinancialNumericVerificationPurpose.CURRENT_READ),
    )
    assert len(current_readback) == 1
    assert current_readback[0].source_evidence is not None
    assert current_readback[0].source_evidence.announced_at is None

    pit_cutoff = max(
        witness.earliest_temporal_usability_at + timedelta(seconds=2),
        timezone.now() + timedelta(minutes=5),
    )
    pit_request = _request(
        FinancialNumericVerificationPurpose.POINT_IN_TIME_READ,
        known_at=pit_cutoff,
    )
    with pytest.raises(FinancialFactProvenanceConflictError):
        unverified.get_facts(
            fact.asset_code,
            fact_pks=(str(stored.pk),),
            limit=10,
            knowledge_cutoff=pit_cutoff,
            verification_request=pit_request,
        )

    readback = writer.get_facts(
        fact.asset_code,
        fact_pks=(str(stored.pk),),
        limit=10,
        knowledge_cutoff=pit_cutoff,
        verification_request=pit_request,
    )
    assert len(readback) == 1
    persisted_witness = readback[0].decision_evidence.source_time_witness_v3
    assert persisted_witness is not None
    assert persisted_witness.known_at == witness.known_at
    assert readback[0].source_evidence is not None
    assert readback[0].source_evidence.announced_at is None
    assert synthetic.requests[-1] == pit_request

    publication_request = _request(FinancialNumericVerificationPurpose.CURRENT_PUBLICATION)
    with transaction.atomic(using=DEFAULT_DB_ALIAS):
        assert connection.alias == DEFAULT_DB_ALIAS
        assert len(connection.atomic_blocks) == 1
        with pytest.raises(FinancialFactProvenanceConflictError):
            unverified.list_publication_candidates(
                (fact,),
                verification_request=publication_request,
            )
        (reference,) = writer.list_current_publication_candidates(
            (fact.asset_code,), verification_request=publication_request
        )
        assert reference.source_published_at is None
        assert (
            reference.raw_payload_scope
            == witness.financial_row.artifact_reference.evidence.body_scope.value
        )
        member = publication_member_from_reference(
            reference,
            member_id=str(uuid4()),
            publication_id=str(uuid4()),
            dataset_key="equity.financial.fact",
        )
        assert publication_fact_content_hashes((member,), lock_rows=True) == {
            (member.fact_table, member.fact_pk): reference.fact_content_hash
        }


def test_verified_v3_ann_null_replacement_appends_a_new_fact_revision() -> None:
    """Only an exact CURRENT_WRITE verifier permits date-only source replacement."""

    _require_postgres()
    first = _synthetic_v3_fact()
    second = _new_synthetic_capture_version(first)
    assert first.source_evidence is not None and first.source_evidence.announced_at is None
    assert second.source_evidence is not None and second.source_evidence.announced_at is None
    assert first.source_evidence.raw_payload_hash != second.source_evidence.raw_payload_hash
    verifier = _AcceptSyntheticV3()
    repository = FinancialFactRepository(v3_evidence_verifier=verifier)
    request = _request(FinancialNumericVerificationPurpose.CURRENT_WRITE)

    assert repository.bulk_upsert([first], verification_request=request) == 1
    assert repository.bulk_upsert([second], verification_request=request) == 1
    rows = tuple(
        FinancialFactModel._default_manager.using(DEFAULT_DB_ALIAS)
        .filter(metric_code=first.metric_code)
        .order_by("revision_number")
    )
    assert len(rows) == 2
    assert rows[0].announced_at is None and rows[1].announced_at is None
    assert rows[1].raw_payload_hash == second.source_evidence.raw_payload_hash
    assert rows[1].revision_number == rows[0].revision_number + 1


def test_v3_replay_preserves_original_writer_and_rejects_reassignment() -> None:
    """An identical verified payload cannot create another writer's revision."""

    _require_postgres()
    repository = FinancialFactRepository(v3_evidence_verifier=_AcceptSyntheticV3())
    request = _request(FinancialNumericVerificationPurpose.CURRENT_WRITE)
    first = _synthetic_v3_fact()
    writer = uuid4()
    assert (
        repository.bulk_upsert([first], verification_request=request, ingested_run_id=writer) == 1
    )
    rows = FinancialFactModel.objects.filter(metric_code=first.metric_code)
    before = rows.values().get()
    for replay in (writer, None):
        assert (
            repository.bulk_upsert([first], verification_request=request, ingested_run_id=replay)
            == 0
        )
    unrelated = _synthetic_v3_fact()
    with pytest.raises(FinancialFactProvenanceConflictError, match="ingestion run"):
        repository.bulk_upsert(
            [unrelated, first], verification_request=request, ingested_run_id=uuid4()
        )
    assert rows.values().get() == before
    assert not FinancialFactModel.objects.filter(metric_code=unrelated.metric_code).exists()


def test_v3_new_body_cannot_inherit_writer_or_restore_old_revision() -> None:
    """A new response needs its own explicit writer and must not recycle history."""

    _require_postgres()
    repository = FinancialFactRepository(v3_evidence_verifier=_AcceptSyntheticV3())
    request = _request(FinancialNumericVerificationPurpose.CURRENT_WRITE)
    first = _synthetic_v3_fact()
    second = _new_synthetic_capture_version(first)
    writer, successor = uuid4(), uuid4()
    assert (
        repository.bulk_upsert([first], verification_request=request, ingested_run_id=writer) == 1
    )
    rows = FinancialFactModel.objects.filter(metric_code=first.metric_code).order_by(
        "revision_number"
    )
    before = rows.values().get()
    with pytest.raises(FinancialFactProvenanceConflictError, match="ingestion run"):
        repository.bulk_upsert([second], verification_request=request)
    assert first.decision_evidence is not None
    original_capture = first.decision_evidence.artifact_reference.capture_id
    rebound = _new_synthetic_capture_version(first, capture_id=original_capture)
    with pytest.raises(FinancialFactProvenanceConflictError, match="capture"):
        repository.bulk_upsert([rebound], verification_request=request, ingested_run_id=successor)
    assert rows.values().get() == before
    assert (
        repository.bulk_upsert([second], verification_request=request, ingested_run_id=successor)
        == 1
    )
    committed = list(rows.values())
    assert committed[0] == before
    assert [(row["revision_number"], row["ingested_run_id"]) for row in committed] == [
        (1, writer),
        (2, successor),
    ]
    for replay in (writer, successor, None):
        with pytest.raises(FinancialFactProvenanceConflictError, match="historical"):
            repository.bulk_upsert([first], verification_request=request, ingested_run_id=replay)
    recycled = _new_synthetic_capture_version(
        second, capture_id=original_capture, body_sha256="c" * 64
    )
    with pytest.raises(FinancialFactProvenanceConflictError, match="capture"):
        repository.bulk_upsert([recycled], verification_request=request, ingested_run_id=uuid4())
    assert list(rows.values()) == committed


class _SyntheticC2Port:
    """Expose only the alias shape; the writer receives a synthetic witness builder."""

    database_alias = DEFAULT_DB_ALIAS


class _SyntheticAuthorityGuard:
    """Allow only this mechanics test; this is not the production auth composition."""

    def assert_current(self) -> None:
        """Accept the synthetic in-process test caller."""


class _SyntheticScopeProvider:
    """Supply a fixed test scope to the canonical DataFetch Audit use case."""

    def get_scope(self, *, as_of: datetime) -> AuditScopeRef:
        """Return the explicit test-only scope at the requested aware instant."""

        assert as_of.tzinfo is not None and as_of.utcoffset() is not None
        return AuditScopeRef(tenant_id="tenant:e1-mechanics-test", owner_id="owner:e1-test")


class _SyntheticWitnessBuilder:
    """Rebind the existing synthetic v3 fixture to the candidate row."""

    def __init__(self, witness: FinancialNextSessionSourceTimeWitnessV3) -> None:
        self._witness = witness

    def __call__(
        self,
        financial_row: FinancialNativeRowBinding,
        *,
        exchange: str,
        calendar_dataset_key: str,
    ) -> FinancialNextSessionSourceTimeWitnessV3:
        """Return a same-row witness without querying or qualifying real C2 records."""

        assert exchange == "SZSE"
        assert calendar_dataset_key == "equity.trading_calendar"
        return replace(self._witness, financial_row=financial_row)


@dataclass(frozen=True, slots=True)
class _WriterSetup:
    """One unique run, one synthetic candidate, and two pre-retained RawAudits."""

    writer: FinancialE1V3FactWriterReadback
    run: SyncRun
    candidate: FinancialE1FactWriteCandidate
    main_audit: RawAudit
    balance_audit: RawAudit
    main_audit_id: str
    balance_audit_id: str


def _build_setup(
    review_sha256: str | None = None,
    *,
    v1_receipt: bool = False,
    batch_size: int = 0,
    issuer_sha256: str | None = None,
    batch_run: SyncRun | None = None,
    metric_code: str | None = None,
) -> _WriterSetup:
    """Persist run/capture metadata before constructing the transaction writer."""

    base_fact = _synthetic_v3_fact(metric_code=metric_code)
    observation = base_fact.numeric_evidence
    decision = base_fact.decision_evidence
    assert observation is not None
    assert decision is not None
    witness = decision.source_time_witness_v3
    assert witness is not None
    source_row = witness.financial_row
    contract = observation.contract
    endpoint = AKSHARE_MAIN_FINANCIAL_DATA_ENDPOINT
    now = timezone.now()

    document_capture = FinancialNumericSourceDocumentCaptureReference(
        capture_id=uuid4(),
        document_id="synthetic-e1-writer-transaction-test",
        issuer="Synthetic test source",
        canonical_url="https://example.test/financial-contract",
        body_sha256="b" * 64,
        body_size_bytes=64,
        captured_at=datetime(2026, 10, 1, tzinfo=UTC),
        content_type="text/html; charset=utf-8",
    )
    qualification = FinancialNumericSourceQualification(
        contract=contract,
        endpoint=endpoint,
        source_applicability="synthetic-e1-writer-mechanics-only"
        + (f" {issuer_sha256}" if issuer_sha256 else ""),
        document_capture=document_capture,
        context_requirements=(
            FinancialNumericSourceContextRequirement(
                field_name="REPORT_DATE",
                expected_value=source_row.period_end.isoformat(),
            ),
        ),
        effective_from=document_capture.captured_at,
        effective_until=None,
    )
    row = FinancialE1NativeRowIdentity(
        artifact_reference=source_row.artifact_reference,
        provider_name=contract.provider,
        dataset_key=contract.dataset_key,
        endpoint=endpoint,
        asset_code=source_row.asset_code,
        period_end=source_row.period_end,
        period_type=source_row.period_type,
        notice_date=source_row.notice_date,
        native_row_id=source_row.native_row_id,
        row_projection_sha256=source_row.row_projection_sha256,
        matched_row_count=source_row.matched_row_count,
    )
    candidate = FinancialE1FactWriteCandidate(
        qualification=qualification,
        row=row,
        observation=observation,
    )

    run_id = batch_run.run_id if batch_run is not None else str(uuid4())
    run = batch_run or SyncRun(
        run_id=run_id,
        dataset_key=FINANCIAL_FACT_DATASET_KEY,
        trigger="financial_native_batch" if batch_size else "financial_e1_discovery",
        status=SyncRunStatus.REQUESTED,
        outcome="blocked",
        requested=batch_size or 1,
        provider_name=contract.provider,
        contract_version="financial.native-batch.v1" if batch_size else "financial-e1-discovery.v2",
        config_snapshot_hash="c" * 64,
        started_at=now - timedelta(minutes=1),
    )
    run_repository = SyncRunRepository()
    if batch_run is None:
        assert run_repository.save(run) == run

    raw_audit_repository = RawAuditRepository()
    main_params = {"endpoint": endpoint, "synthetic_capture": "main"}
    evidence = row.artifact_reference.evidence
    main_audit = raw_audit_repository.log(
        RawAudit(
            provider_name=contract.provider,
            capability="financial",
            request_params=main_params,
            status="ok",
            row_count=evidence.response_scope.row_count if v1_receipt else 1,
            fetched_at=(
                evidence.response_completed_at if v1_receipt else now - timedelta(seconds=20)
            ),
            extra={
                "financial_response_artifact": {
                    "schema": "financial-response-artifact-link.v1",
                    **row.artifact_reference.to_dict(),
                    "provider_id": 77,
                }
            },
            request_params_hash=hashlib.sha256(
                json.dumps(main_params, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            response_payload_hash="" if v1_receipt else row.artifact_reference.body_sha256,
            parser_version=(
                "financial-response-artifact.v1" if v1_receipt else "synthetic-e1-mechanics.v1"
            ),
            payload_size_bytes=row.artifact_reference.body_size_bytes,
            run_id=run_id,
            ingested_run_id=run_id,
        )
    )
    from apps.data_center.infrastructure.financial_response_body_store import _location_for

    balance_capture = uuid4()
    balance_audit = raw_audit_repository.log(
        RawAudit(
            provider_name=contract.provider,
            capability="financial",
            request_params={
                "endpoint": AKSHARE_BALANCE_FINANCIAL_DATA_ENDPOINT,
                "synthetic_capture": "balance",
            },
            status="ok",
            row_count=1,
            fetched_at=now - timedelta(seconds=15),
            extra={
                "financial_response_artifact": {
                    "schema": "financial-response-artifact-link.v1",
                    **replace(
                        row.artifact_reference,
                        capture_id=balance_capture,
                        location=_location_for(balance_capture),
                        evidence=replace(
                            row.artifact_reference.evidence,
                            body_size_bytes=80,
                            body_sha256="d" * 64,
                        ),
                    ).to_dict(),
                    "provider_id": 77,
                }
            },
            response_payload_hash="d" * 64,
            parser_version="synthetic-e1-mechanics.v1",
            payload_size_bytes=80,
            run_id=run_id,
            ingested_run_id=run_id,
        )
    )

    data_fetch_writer = AppendDataFetchAuditObservationUseCase(
        DjangoSystemAuditEventOutboxCoordinator(using=DEFAULT_DB_ALIAS),
        _SyntheticScopeProvider(),
    )
    writer = FinancialE1V3FactWriterReadback(
        repository=FinancialFactRepository(v3_evidence_verifier=_AcceptSyntheticV3()),
        witness_builder=_SyntheticWitnessBuilder(witness),
        records=_SyntheticC2Port(),
        owner_events=_SyntheticC2Port(),
        source_reader=_SyntheticC2Port(),
        sync_unit_of_work=DjangoDataCenterSyncUnitOfWork(
            (raw_audit_repository,),
            data_fetch_writer,
            using=DEFAULT_DB_ALIAS,
        ),
        data_fetch_audit_writer=data_fetch_writer,
        run_repository=run_repository,
        authority_guard=_SyntheticAuthorityGuard(),
        review_sha256=review_sha256,
        using=DEFAULT_DB_ALIAS,
    )
    return _WriterSetup(
        writer=writer,
        run=run,
        candidate=candidate,
        main_audit=main_audit,
        balance_audit=balance_audit,
        main_audit_id=main_audit.raw_audit_id,
        balance_audit_id=balance_audit.raw_audit_id,
    )


def _write(setup: _WriterSetup) -> tuple[FinancialFact, ...]:
    """Execute the canonical writer with a one-metric synthetic mechanics batch."""

    return setup.writer.write_and_read_back(
        (setup.candidate,),
        exchange="SZSE",
        calendar_dataset_key="equity.trading_calendar",
        run=setup.run,
        main_raw_audit=setup.main_audit,
        balance_raw_audit=setup.balance_audit,
    )


@pytest.mark.parametrize("batch_size", [1, 2])
def test_native_batch_writer_binds_the_forecast_and_preserves_metric_gaps(batch_size: int) -> None:
    from apps.data_center.infrastructure.financial_e1_recovery_binding import forecast_digest
    from apps.data_center.infrastructure.financial_native_batch_progress import NativeSliceForecast
    from core.exceptions import DataValidationError

    setup = _build_setup(batch_size=batch_size)
    selected = setup.candidate
    run_id = UUID(setup.run.run_id)
    context = {"exchange": "SZSE", "calendar_dataset_key": "equity.trading_calendar"}
    proposed = setup.writer.preview_capacity_slice((selected,), **context)
    forecast = NativeSliceForecast(
        run_id=run_id,
        inputs_sha256=setup.run.config_snapshot_hash,
        ordinal=0,
        asset_code=selected.row.asset_code,
        period_end=selected.row.period_end,
        main_notice=selected.row.notice_date,
        required_metrics=frozenset((selected.qualification.contract.metric_code, "missing")),
        facts_sha256=forecast_digest(proposed),
    )
    commit = {
        "run": setup.run,
        "main_raw_audit": setup.main_audit,
        "balance_raw_audit": setup.balance_audit,
    }
    from apps.data_center.infrastructure.financial_native_batch_progress import reserve_native_batch

    with transaction.atomic():
        reserve_native_batch(setup.run, 0, period_end=selected.row.period_end, selected_count=1)
    forecast.record(selected_count=1)
    for changed in (replace(forecast, facts_sha256="0" * 64), replace(forecast, ordinal=1)):
        with pytest.raises(DataValidationError):
            setup.writer.write_capacity_slice((selected,), forecast=changed, **context, **commit)
        assert not FinancialFactModel.objects.filter(ingested_run_id=run_id).exists()
        assert SyncRunRepository().get(str(run_id)) == setup.run
    assert (
        forecast_digest(
            setup.writer.write_capacity_slice((selected,), forecast=forecast, **context, **commit)
        )
        == forecast.facts_sha256
    )
    observed = SyncRunRepository().get(str(run_id))
    assert (
        observed.requested,
        observed.succeeded,
        observed.failed,
        observed.stored,
        observed.fetched,
    ) == (batch_size, 0, 1, 1, 2)
    assert observed.outcome == "partial" and (observed.finished_at is not None) == (batch_size == 1)
    with pytest.raises(DataValidationError):
        setup.writer.write_capacity_slice((selected,), forecast=forecast, **context, **commit)
    assert SyncRunRepository().get(str(run_id)) == observed
    assert FinancialFactModel.objects.filter(ingested_run_id=run_id).count() == 1


def _persist_market_read(tmp_path: Path):
    """Persist a synthetic native pair and both real audit links for a single test issuer."""
    from uuid import uuid5

    from apps.data_center.application.financial_capacity_models import (
        FinancialPublicationSlice,
        _manifest_sha256,
    )
    from apps.data_center.domain.control_plane import SyncCheckpoint
    from apps.data_center.infrastructure.control_plane_repositories import SyncCheckpointRepository
    from apps.data_center.infrastructure.financial_fact_hydration import (
        market_stored_fact_from_model,
    )
    from apps.data_center.infrastructure.financial_fact_write_guard import _model_from_fact
    from apps.data_center.infrastructure.financial_native_batch_progress import (
        reserve_native_batch,
        settle_native_batch,
    )
    from tests.unit.data_center.test_financial_market_dates import _plan_bytes, _read

    read = _read(codes=("000001.SZ",), seed_offset=1000000)
    run_id = str(read.run_id)
    (pair,) = read.pairs
    pin = pair.plan
    item = pair.evidence
    code = item.asset_code
    plan = pin.discovery_plan
    (tmp_path / "plan.json").write_bytes(
        _plan_bytes(plan, pin.simulated_account_id, pin.official_source_profile_pin)
    )
    (tmp_path / "issuer.bin").write_bytes(("pdf" + code).encode())
    fields = {
        f.stored.fact.metric_code: {
            "qualification": f.entry.qualification.identity,
            "unit": f.unit,
            "value": str(f.issuer_value),
            "comparison": "exact",
        }
        for f in read.facts
    }
    index = tmp_path / "index.json"
    index.write_text(
        json.dumps(
            {
                "schema": "financial.native-batch.v1",
                "workflow_id": "isolated-test",
                "candidate_sha": read.binding.candidate_sha,
                "scope_import_id": None,
                "manifest_sha256": _manifest_sha256(
                    (FinancialPublicationSlice(code, item.announcement_date),)
                ),
                "operator": "test-operator",
                "required_metrics": sorted(fields),
                "slices": [
                    {
                        "asset_code": code,
                        "announcement_date": item.announcement_date.isoformat(),
                        "plan_file": "plan.json",
                        "plan_sha256": pin.plan_file_sha256,
                        "issuer_file": "issuer.bin",
                        "issuer_sha256": read.filings[0].document_sha256,
                        "fields": fields,
                    }
                ],
            }
        ),
        encoding="utf8",
    )
    digest = hashlib.sha256(index.read_bytes()).hexdigest()
    run = SyncRunRepository().save(
        SyncRun(
            run_id=run_id,
            dataset_key=FINANCIAL_FACT_DATASET_KEY,
            trigger="financial_native_batch",
            status=SyncRunStatus.STORED,
            outcome="success",
            requested=1,
            succeeded=1,
            stored=2,
            fetched=2,
            validated=2,
            started_at=read.scope.generated_at,
            finished_at=read.as_of,
            provider_name=read.binding.provider_name,
            contract_version="financial.native-batch.v1",
            config_snapshot_hash=digest,
        )
    )
    reserve_native_batch(run, 0, period_end=plan.period_end, selected_count=2)
    batch_id = uuid5(read.run_id, "financial-native:0")
    SyncCheckpointRepository().save(
        SyncCheckpoint(
            checkpoint_id=str(uuid5(batch_id, "prewrite-forecast")),
            run_id=run_id,
            batch_id=str(batch_id),
            cursor_name="native-financial-prewrite",
            cursor_value=item.forecast_sha256,
            processed=2,
            recorded_at=read.facts[0].witness.known_at,
        )
    )
    settle_native_batch(run, 0, stored=2, fetched=2, at=read.as_of, error="")
    facts = []
    audits = []
    for item in read.facts:
        artifact = item.witness.financial_row.artifact_reference
        params = {"endpoint": item.entry.qualification.endpoint}
        audit = RawAuditRepository().log(
            RawAudit(
                provider_name=read.binding.provider_name,
                capability="financial",
                request_params=params,
                status="ok",
                row_count=1,
                fetched_at=artifact.evidence.response_completed_at,
                extra={
                    "financial_response_artifact": {
                        "schema": "financial-response-artifact-link.v1",
                        **artifact.to_dict(),
                        "provider_id": read.binding.provider_id,
                    }
                },
                request_params_hash=hashlib.sha256(
                    json.dumps(params, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest(),
                response_payload_hash=artifact.body_sha256,
                parser_version="synthetic-market-read.v1",
                payload_size_bytes=artifact.body_size_bytes,
                run_id=run_id,
                ingested_run_id=run_id,
            )
        )
        audits.append(audit.raw_audit_id)
        row = _model_from_fact(item.stored.fact, ingested_run_id=read.run_id)
        row.fetched_at = item.stored.fact.fetched_at
        row.save_base(raw=True, force_insert=True)
        row.refresh_from_db()
        stored = market_stored_fact_from_model(row)
        reference = replace(
            item.reference, fact_pk=str(row.pk), fact_content_hash=stored.content_hash
        )
        facts.append(replace(item, stored=stored, reference=reference))
    (pair,) = read.pairs
    ledger = replace(
        pair.evidence,
        main=replace(pair.evidence.main, raw_audit_id=audits[0]),
        balance=replace(pair.evidence.balance, raw_audit_id=audits[1]),
    )
    return replace(read, facts=tuple(facts), pairs=(replace(pair, evidence=ledger),)), index, digest


def test_market_evidence_reopens_postgres_rows_and_audits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Exercise real snapshots around synthetic calendar, catalog and qualified V3 ports."""
    from unittest.mock import Mock

    from apps.data_center.application.financial_market_date_rehearsal import (
        rehearse_market_dates,
        verify_market_date_readback,
    )
    from apps.data_center.application.formal_exchange_calendar_publication import (
        CurrentPublishedExchangeCalendar,
    )
    from apps.data_center.infrastructure import financial_market_date_reader as batch
    from core.exceptions import DataValidationError

    seed, index, digest = _persist_market_read(tmp_path)
    (filing,) = seed.filings
    listing = tmp_path / "listing.bin"
    listing.write_bytes(("index" + filing.asset_code).encode())
    (calendar,) = seed.calendars
    winner = CurrentPublishedExchangeCalendar(calendar.record, calendar.pointer, seed.as_of)
    current = Mock(return_value=winner)
    monkeypatch.setattr(batch, "read_current_exchange_calendar_at", current)
    verifier = _AcceptSyntheticV3()
    accept = verifier.verify

    def qualified(fact, request):
        assert connection.get_autocommit() and not connection.in_atomic_block
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('transaction_isolation')")
            assert len(connection.atomic_blocks) == 1
            assert cursor.fetchone() == ("read committed",)
        return accept(fact, request)

    monkeypatch.setattr(verifier, "verify", qualified)
    repository = FinancialFactRepository(v3_evidence_verifier=verifier)
    runtime = Mock()
    runtime.fact_repository.return_value = repository
    loader = Mock()
    loader.load_source_selection.return_value.entries = tuple(f.entry for f in seed.facts)
    loader.load_source_selection.return_value.qualifications = tuple(
        f.entry.qualification for f in seed.facts
    )
    monkeypatch.setattr(batch, "FinancialNativeFactRuntime", Mock(return_value=runtime))
    monkeypatch.setattr(batch, "build_financial_e1_preflight_loader", Mock(return_value=loader))
    bindings = Mock()
    bindings.snapshot.return_value = seed.binding

    def reader(run_id, manifest, file=index, sha=digest):
        return batch.DjangoMarketDateEvidenceReader(
            bindings,
            index=file,
            index_sha256=sha,
            discovery_manifest_sha256=manifest,
            run_id=run_id,
            reviewed_filings=((filing, listing),),
        )

    manifest = seed.scope.manifest_sha256
    read = replace(seed, reader=reader(seed.run_id, manifest))
    for bad in (reader(uuid4(), manifest), reader(seed.run_id, "7" * 64)):
        with pytest.raises(DataValidationError, match="discovery manifest"):
            rehearse_market_dates(replace(seed, reader=bad))
    alternate = tmp_path / "alternate.json"
    alternate.write_bytes(index.read_bytes() + b" ")
    with pytest.raises(DataValidationError, match="stored run"):
        rehearse_market_dates(
            replace(
                seed,
                reader=reader(
                    seed.run_id,
                    manifest,
                    alternate,
                    hashlib.sha256(alternate.read_bytes()).hexdigest(),
                ),
            )
        )
    with transaction.atomic(), pytest.raises(DataValidationError, match="independent"):
        rehearse_market_dates(read)
    expected = rehearse_market_dates(read)
    connection.close()
    verify_market_date_readback(expected, read)
    assert len(verifier.requests) == 4
    assert all(
        r.known_at == read.as_of
        and r.purpose is FinancialNumericVerificationPurpose.POINT_IN_TIME_READ
        for r in verifier.requests
    )
    assert loader.load_source_selection.call_count == 4
    assert current.call_count == 4
    for change in (
        {"listing_sha256": "1" * 64},
        {
            "announcement_id": "42",
            "szse_listing": replace(filing.szse_listing, announcement_id=42),
        },
        {"known_at": filing.known_at - timedelta(seconds=1)},
    ):
        with pytest.raises(DataValidationError, match="issuer listing"):
            rehearse_market_dates(replace(read, filings=(replace(filing, **change),)))
    changed = replace(winner, pointer=replace(winner.pointer, pointer_id=str(uuid4())))
    current.side_effect = [winner, changed]
    with pytest.raises(DataValidationError, match="current calendar"):
        rehearse_market_dates(read)
    current.side_effect = None
    (pair,) = read.pairs
    broken = replace(
        pair.evidence, balance=replace(pair.evidence.balance, raw_audit_id="999999999")
    )
    with pytest.raises(DataValidationError, match="endpoint audit"):
        rehearse_market_dates(replace(read, pairs=(replace(pair, evidence=broken),)))
    first, second = read.facts
    changed = replace(
        first,
        stored=replace(first.stored, content_hash="0" * 64),
        reference=replace(first.reference, fact_content_hash="0" * 64),
    )
    with pytest.raises(DataValidationError, match="persisted row"):
        rehearse_market_dates(replace(read, facts=(changed, second)))
    monkeypatch.setattr(verifier, "verify", lambda *args: False)
    with pytest.raises(DataValidationError, match="V3 proof"):
        verify_market_date_readback(expected, read)
    loader.load_source_selection.return_value.entries = ()
    with pytest.raises(DataValidationError, match="catalog"):
        rehearse_market_dates(read)
    bindings.snapshot.return_value = replace(seed.binding, candidate_sha="8" * 40)
    with pytest.raises(DataValidationError, match="runtime binding"):
        rehearse_market_dates(read)
    listing.write_bytes(b"changed")
    with pytest.raises(DataValidationError, match="issuer listing"):
        rehearse_market_dates(read)
    listing.write_bytes(("index" + filing.asset_code).encode())
    (tmp_path / "issuer.bin").write_bytes(b"altered fixture")
    with pytest.raises(ValueError, match="retained issuer"):
        rehearse_market_dates(read)
    assert FinancialFactModel.objects.filter(ingested_run_id=seed.run_id).count() == 2


@pytest.mark.parametrize("v1_receipt", [False, True])
def test_native_batch_readback_binds_the_committed_run_source_and_forecast(
    monkeypatch: pytest.MonkeyPatch,
    v1_receipt: bool,
) -> None:
    """Independently read the committed slice and reject a foreign run or altered forecast."""
    from unittest.mock import Mock

    from apps.data_center.domain.financial_e1_execution_plan import (
        FinancialE1OfficialSourceProfilePin,
        FinancialE1PinnedExecutionPlan,
    )
    from apps.data_center.infrastructure import financial_native_batch_readback as batch
    from apps.data_center.infrastructure.financial_e1_recovery_binding import forecast_digest
    from apps.data_center.infrastructure.financial_native_batch_readback import read_native_slice
    from core.exceptions import DataValidationError

    setup = _build_setup(v1_receipt=v1_receipt)
    facts = _write(setup)
    (fact,) = facts
    verifier = _AcceptSyntheticV3()
    repository = FinancialFactRepository(v3_evidence_verifier=verifier)
    run_id = UUID(setup.run.run_id)
    forecast = forecast_digest(facts)
    values = {
        "asset_code": fact.asset_code,
        "period_end": fact.period_end,
        "qualifications": (setup.candidate.qualification,),
        "repository": repository,
    }
    with transaction.atomic():
        result = read_native_slice(run_id=run_id, forecast_sha256=forecast, **values)
        with pytest.raises(DataValidationError, match="forecast"):
            read_native_slice(run_id=run_id, forecast_sha256="0" * 64, **values)
        with pytest.raises(DataValidationError, match="metric"):
            read_native_slice(run_id=uuid4(), forecast_sha256=forecast, **values)
    assert [row["metric_code"] for row in result] == [fact.metric_code]
    assert result[0]["canonical_value"] == str(fact.value)
    assert result[0]["raw_audit_id"] == setup.main_audit_id
    assert result[0]["raw_sha256"] == setup.candidate.row.artifact_reference.body_sha256
    assert all(
        r.purpose is FinancialNumericVerificationPurpose.CURRENT_READ for r in verifier.requests
    )
    from tests.unit.data_center.test_financial_e1_discovery_replay import _plan

    template = _plan()
    scope = {"request_asset_code": fact.asset_code, "request_period_end": fact.period_end}
    qualification = setup.candidate.qualification
    plan = replace(
        template,
        asset_code=fact.asset_code,
        period_end=fact.period_end,
        qualification_identities=(qualification.identity,),
        main_request=replace(template.main_request, **scope),
        balance_request=replace(template.balance_request, **scope),
    )
    pin = FinancialE1PinnedExecutionPlan(
        631,
        plan,
        FinancialE1OfficialSourceProfilePin("test-profile", "v1", "SZSE", "exchange", "c" * 64),
        "a" * 64,
    )
    guard = Mock(spec=["assert_current"])
    monkeypatch.setattr(
        batch, "preflight_django_financial_e1_actor_simulated_account", Mock(return_value=guard)
    )
    loader = Mock()
    loader.load_source_selection.return_value.qualifications = (qualification,)
    monkeypatch.setattr(batch, "build_financial_e1_preflight_loader", Mock(return_value=loader))
    runtime = Mock()
    runtime.fact_repository.return_value = repository
    monkeypatch.setattr(batch, "FinancialNativeFactRuntime", Mock(return_value=runtime))
    required = frozenset({fact.metric_code, "unqualified_metric"})
    (slice_result,) = batch.reconcile_native_batch(
        run_id=run_id,
        operator="django-user:7",
        slices=((pin, forecast),),
        required_metrics=required,
    )
    assert slice_result["fields"] == result and slice_result["missing_metrics"] == [
        "unqualified_metric"
    ]
    assert slice_result["writer_outcome"] == "success" and guard.assert_current.call_count == 2
    assert runtime.fact_repository.call_args.kwargs["qualification_identities"] == {
        qualification.identity
    }
    with pytest.raises(DataValidationError, match="committed financial run"):
        batch.reconcile_native_batch(
            run_id=uuid4(),
            operator="django-user:7",
            slices=((pin, forecast),),
            required_metrics=required,
        )


@pytest.mark.django_db(transaction=True, available_apps=["apps.data_center", "apps.audit"])
def test_retained_review_binds_operator_and_exact_material_to_native_forecast(
    tmp_path: Path,
) -> None:
    """Read the independent review, compare the original capture and reject changed material."""
    from apps.data_center.infrastructure.financial_e1_recovery_binding import RetainedWriteReview

    _require_postgres()
    setup = _build_setup()
    source = UUID(setup.run.run_id)
    plan_hash = setup.run.config_snapshot_hash
    predicted = setup.writer.preview_recovery(
        (setup.candidate,), exchange="SZSE", calendar_dataset_key="equity.trading_calendar"
    )
    (fact,) = predicted
    artifact = setup.candidate.row.artifact_reference
    material = {
        "schema": "retained-e1-material-review.v1",
        "source_run": str(source),
        "plan_sha256": plan_hash,
        "asset": setup.candidate.row.asset_code,
        "period": setup.candidate.row.period_end.isoformat(),
        "fields": {
            setup.candidate.observation.contract.metric_code: {
                "capture": str(artifact.capture_id),
                "raw": setup.candidate.observation.canonical_value,
                "unit": setup.candidate.observation.contract.canonical_unit,
            }
        },
    }
    material_path = tmp_path / "material.json"
    material_path.write_text(json.dumps(material), encoding="utf-8")
    review_path = tmp_path / "review.json"
    review_path.write_text(
        json.dumps(
            {
                "schema": "retained-e1-split-review.v1",
                "source_run": str(source),
                "plan_sha256": plan_hash,
                "owner_id": 7,
                "qualifications": [setup.candidate.qualification.identity],
                "material_sha256": hashlib.sha256(material_path.read_bytes()).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    digest = hashlib.sha256(review_path.read_bytes()).hexdigest()
    inputs = {
        "source": source,
        "plan_hash": plan_hash,
        "main": setup.main_audit,
        "balance": setup.balance_audit,
    }
    review = RetainedWriteReview.load(review_path, digest, operator="django-user:7", **inputs)
    assert review.owner_id == 7 and review.captures[0] == artifact.capture_id
    assert review.qualification_ids == (setup.candidate.qualification.identity,)
    assert fact.value == Decimal(setup.candidate.observation.canonical_value)
    review.verify_material_forecast(
        material_path, facts=predicted, plan_hash=plan_hash, source=source
    )
    with pytest.raises(ValueError, match="scope differs"):
        review.verify_material_forecast(material_path, facts=(), plan_hash=plan_hash, source=source)
    with pytest.raises(ValueError, match="identity or scope mismatch"):
        RetainedWriteReview.load(review_path, digest, operator="django-user:8", **inputs)
    material_path.write_text(json.dumps({**material, "asset": "000002.SZ"}), encoding="utf-8")
    with pytest.raises(ValueError, match="material bytes differ"):
        review.verify_material_forecast(
            material_path, facts=predicted, plan_hash=plan_hash, source=source
        )
    assert not FinancialFactModel.objects.filter(ingested_run_id=source).exists()


@pytest.mark.django_db(transaction=True, available_apps=["apps.data_center", "apps.audit"])
def test_e1_v3_writer_commits_fact_run_and_canonical_fetch_audit_pair() -> None:
    """Persist one synthetic fact and one exact DataFetch event/outbox pair."""

    if connection.vendor != "postgresql":
        pytest.skip("E1 writer transaction contract requires PostgreSQL")
    setup = _build_setup()
    result = _write(setup)

    assert len(result) == 1
    fact_row = FinancialFactModel._default_manager.using(DEFAULT_DB_ALIAS).get(
        metric_code=setup.candidate.observation.contract.metric_code
    )
    assert fact_row.numeric_schema == "native-decimal-v2"
    assert fact_row.ingested_run_id == UUID(setup.run.run_id)
    assert fact_row.announced_at is None
    assert fact_row.raw_payload_hash == setup.candidate.row.artifact_reference.body_sha256

    run_row = SyncRunModel._default_manager.using(DEFAULT_DB_ALIAS).get(
        run_id=UUID(setup.run.run_id)
    )
    assert run_row.status == SyncRunStatus.STORED.value
    assert run_row.outcome == "success"
    assert run_row.fetched == 2
    assert run_row.validated == run_row.succeeded == run_row.stored == 1
    assert run_row.failed == 0
    assert run_row.finished_at is not None

    events = SystemAuditEventModel._default_manager.using(DEFAULT_DB_ALIAS).filter(
        correlations__run_id=setup.run.run_id
    )
    assert events.count() == 1
    event = events.get()
    assert event.event_type == "data.fetch.completed"
    assert event.outcome == "success"
    assert event.dataset_key == setup.run.dataset_key
    assert event.provider_key == setup.run.provider_name
    assert event.capability == "financial"
    assert event.detail["row_count"] == 1
    assert event.resource_id == setup.main_audit_id
    assert len(event.evidence_refs) == 2
    for audit in (setup.main_audit, setup.balance_audit):
        assert {
            "owner": "data_center",
            "artifact_type": "raw_audit",
            "artifact_id": audit.raw_audit_id,
            "artifact_version": audit.exact_reference().version,
            "content_hash": audit.content_hash,
        } in event.evidence_refs
    assert event.scope_tenant_id == "tenant:e1-mechanics-test"
    assert event.scope_owner_id == "owner:e1-test"

    outbox = SystemAuditOutboxModel._default_manager.using(DEFAULT_DB_ALIAS).get(
        event_id=event.event_id
    )
    assert outbox.payload_hash == event.content_hash
    assert outbox.status == SystemAuditOutboxModel.STATUS_PENDING
    persisted_raw_ids = set(
        RawAuditModel._default_manager.using(DEFAULT_DB_ALIAS)
        .filter(run_id=UUID(setup.run.run_id))
        .values_list("pk", flat=True)
    )
    assert persisted_raw_ids == {int(setup.main_audit_id), int(setup.balance_audit_id)}


@pytest.mark.django_db(transaction=True, available_apps=["apps.data_center", "apps.audit"])
def test_native_writer_rejects_another_main_capture_from_the_same_run() -> None:
    """A valid audit for a different response cannot stand in for the fact's original."""
    from apps.data_center.infrastructure.financial_response_body_store import _location_for
    from core.exceptions import DataValidationError

    setup = _build_setup()
    other_capture = uuid4()
    original = setup.candidate.row.artifact_reference
    replacement = replace(original, capture_id=other_capture, location=_location_for(other_capture))
    other = RawAuditRepository().log(
        replace(
            setup.main_audit,
            raw_audit_id="",
            content_hash="",
            extra={
                "financial_response_artifact": {
                    **setup.main_audit.extra["financial_response_artifact"],
                    **replacement.to_dict(),
                }
            },
        )
    )
    assert other.exact_reference() != setup.main_audit.exact_reference()
    with pytest.raises(DataValidationError, match="source endpoint capture"):
        _write(replace(setup, main_audit=other))
    assert not FinancialFactModel.objects.filter(ingested_run_id=setup.run.run_id).exists()
    assert not SystemAuditEventModel.objects.filter(correlations__run_id=setup.run.run_id).exists()
    assert SyncRunRepository().get(setup.run.run_id) == setup.run


@pytest.mark.django_db(transaction=True, available_apps=["apps.data_center", "apps.audit"])
def test_e1_audit_outbox_failure_rolls_back_fact_and_success_run_but_keeps_raw_audits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rollback all final writes after canonical audit fails following event append."""

    if connection.vendor != "postgresql":
        pytest.skip("E1 writer transaction contract requires PostgreSQL")
    setup = _build_setup()
    run_uuid = UUID(setup.run.run_id)
    retained_ids_before = set(
        RawAuditModel._default_manager.using(DEFAULT_DB_ALIAS)
        .filter(run_id=run_uuid)
        .values_list("pk", flat=True)
    )
    assert len(retained_ids_before) == 2
    original_enqueue = DjangoSystemAuditOutboxRepository.enqueue

    def enqueue_then_fail(
        repository: DjangoSystemAuditOutboxRepository,
        event: SystemAuditEvent,
        *,
        available_at: datetime | None = None,
        created_at: datetime | None = None,
    ) -> NoReturn:
        """Create the real outbox row, then fail inside Audit's atomic pair."""

        original_enqueue(
            repository,
            event,
            available_at=available_at,
            created_at=created_at,
        )
        raise RuntimeError("injected E1 DataFetch outbox failure")

    monkeypatch.setattr(DjangoSystemAuditOutboxRepository, "enqueue", enqueue_then_fail)
    with pytest.raises(RuntimeError, match="injected E1 DataFetch outbox failure"):
        _write(setup)

    assert (
        not FinancialFactModel._default_manager.using(DEFAULT_DB_ALIAS)
        .filter(metric_code=setup.candidate.observation.contract.metric_code)
        .exists()
    )
    run_row = SyncRunModel._default_manager.using(DEFAULT_DB_ALIAS).get(run_id=run_uuid)
    assert run_row.status == SyncRunStatus.REQUESTED.value
    assert run_row.outcome == "blocked"
    assert run_row.finished_at is None
    assert run_row.fetched == run_row.stored == 0
    assert (
        set(
            RawAuditModel._default_manager.using(DEFAULT_DB_ALIAS)
            .filter(run_id=run_uuid)
            .values_list("pk", flat=True)
        )
        == retained_ids_before
    )
    assert (
        not SystemAuditEventModel._default_manager.using(DEFAULT_DB_ALIAS)
        .filter(correlations__run_id=setup.run.run_id)
        .exists()
    )
    assert (
        not SystemAuditOutboxModel._default_manager.using(DEFAULT_DB_ALIAS)
        .filter(idempotency_key__contains=setup.run.run_id)
        .exists()
    )


@pytest.mark.django_db(transaction=True, available_apps=["apps.data_center", "apps.audit"])
@pytest.mark.parametrize("fail_outbox", [False, True])
def test_retained_recovery_preserves_failed_parent_and_binds_both_audits(
    fail_outbox: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A distinct single-use recovery either commits its linked evidence or rolls back."""
    from apps.data_center.infrastructure.financial_e1_recovery_binding import (
        claim_recovery,
        forecast_digest,
    )
    from core.exceptions import DataValidationError

    _require_postgres()
    review_digest = "c" * 64
    setup = _build_setup(review_digest)
    parent = SyncRunRepository().save(
        replace(
            setup.run,
            status=SyncRunStatus.FAILED,
            outcome="failed",
            fetched=2,
            failed=1,
            finished_at=timezone.now(),
            error_code="FINANCIAL_FACT_PROVENANCE_CONFLICT",
        )
    )
    predicted = setup.writer.preview_recovery(
        (setup.candidate,), exchange="SZSE", calendar_dataset_key="equity.trading_calendar"
    )
    args = (
        UUID(parent.run_id),
        parent.config_snapshot_hash,
        setup.main_audit,
        setup.balance_audit,
        forecast_digest(predicted, review_digest),
    )
    assert forecast_digest(predicted) != args[-1]
    child = claim_recovery(*args)
    assert child.run_id != parent.run_id
    with pytest.raises(DataValidationError, match="already has"):
        claim_recovery(*args)
    if fail_outbox:

        def fail(*args: object, **kwargs: object) -> NoReturn:
            raise RuntimeError("injected recovery outbox failure")

        monkeypatch.setattr(DjangoSystemAuditOutboxRepository, "enqueue", fail)
        with pytest.raises(RuntimeError, match="injected recovery outbox failure"):
            _write(replace(setup, run=child))
        assert not FinancialFactModel.objects.filter(ingested_run_id=child.run_id).exists()
        assert SyncRunRepository().get(child.run_id) == child
    else:
        facts = _write(replace(setup, run=child))
        assert len(facts) == 1
        assert FinancialFactModel.objects.filter(ingested_run_id=child.run_id).count() == 1
        saved = SyncRunRepository().get(child.run_id)
        assert saved and saved.fetched == 0 and saved.stored == 1
        event = SystemAuditEventModel.objects.get(
            correlations__run_id=parent.run_id, correlations__ingested_run_id=child.run_id
        )
        assert {ref["artifact_id"] for ref in event.evidence_refs} == {
            setup.main_audit_id,
            setup.balance_audit_id,
        }
    assert SyncRunRepository().get(parent.run_id) == parent
    assert {audit.content_hash for audit in (setup.main_audit, setup.balance_audit)} == set(
        RawAuditModel.objects.filter(run_id=parent.run_id).values_list("content_hash", flat=True)
    )
