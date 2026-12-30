"""Financial fact source-field round trips and stale-witness write guards."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from django.db import connection

from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.enums import FinancialPeriodType
from apps.data_center.domain.financial_response_artifact import FinancialResponseArtifactRef
from apps.data_center.domain.financial_response_evidence import (
    FinancialRequestScope,
    FinancialResponseEvidence,
    FinancialResponseScope,
    FinancialResponseScopeBasis,
)
from apps.data_center.domain.financial_source_evidence import (
    FinancialFactDecisionEvidence,
    FinancialFactSourceEvidence,
)
from apps.data_center.domain.financial_source_time_evidence import (
    FINANCIAL_SOURCE_TIME_DATASET_KEY,
    FinancialAvailabilityBasis,
    FinancialSourceTimeArtifactRef,
    FinancialSourceTimePrecision,
    FinancialSourceTimeWitness,
)
from apps.data_center.infrastructure.financial_decision_evidence_codec import (
    encode_financial_decision_evidence,
)
from apps.data_center.infrastructure.financial_fact_repository import (
    FinancialFactProvenanceConflictError,
    FinancialFactRepository,
)
from apps.data_center.infrastructure.models import FinancialFactModel
from apps.data_center.infrastructure.publication_fact_evidence import canonical_fact_content_hash
from apps.data_center.infrastructure.publication_models import PublicationMemberModel

pytestmark = pytest.mark.django_db

ASSET_CODE = "000001.SZ"
PERIOD_END = date(2026, 6, 30)
ANNOUNCED_AT = datetime(2026, 9, 14, 8, 0, tzinfo=UTC)
AVAILABLE_AT = ANNOUNCED_AT + timedelta(minutes=5)
SOURCE_HASH_A = "a" * 64
SOURCE_HASH_B = "b" * 64
CAPTURE_ID = UUID("20000000-0000-4000-8000-000000000003")
_UNSET = object()


def test_verified_financial_correction_preserves_publication_and_past_knowledge():
    repo = _repository()
    first = _publication_fact()
    assert repo.bulk_upsert([first]) == 1
    old = FinancialFactModel.objects.get()
    digest = canonical_fact_content_hash(old)
    PublicationMemberModel.objects.create(
        publication_id=uuid4(),
        dataset_key="equity.financial.fact",
        natural_key=str(old.pk),
        source=old.source,
        fact_table=old._meta.db_table,
        fact_pk=str(old.pk),
        fact_content_hash=digest,
    )
    later = AVAILABLE_AT + timedelta(days=1)
    corrected = _publication_fact(
        value=200,
        available_at=later,
        source_evidence=_evidence(raw_payload_hash=SOURCE_HASH_B),
    )
    assert repo.bulk_upsert([corrected]) == 1
    old.refresh_from_db()
    assert canonical_fact_content_hash(old) == digest
    assert FinancialFactModel.objects.count() == 2
    assert repo.get_latest(ASSET_CODE).value == 200
    assert len(repo.get_facts(ASSET_CODE)) == 1
    assert repo.get_facts(ASSET_CODE, knowledge_cutoff=AVAILABLE_AT)[0].value == first.value
    assert repo.get_facts(ASSET_CODE, fact_pks=[str(old.pk)])[0].value == first.value
    assert repo.list_publication_candidates([corrected])[0].revision_number == 2
    assert repo.list_current_publication_candidates((ASSET_CODE,))[0].revision_number == 2
    assert repo.bulk_upsert([corrected]) == 0
    assert FinancialFactModel.objects.count() == 2


def _publication_fact(**kwargs):
    fact = _fact(**kwargs)
    decision = fact.decision_evidence
    witness = decision.source_time_witness
    assert witness is not None
    artifact = decision.artifact_reference
    return replace(
        fact,
        extra={
            "financial_response_capture_id": str(artifact.capture_id),
            "raw_payload_scope": artifact.evidence.body_scope.value,
            "response_scope_basis": artifact.evidence.response_scope_basis.value,
            "financial_source_time_capture_id": str(witness.artifact_reference.capture_id),
            "financial_source_time_body_sha256": witness.artifact_reference.body_sha256,
            "financial_source_time_row_sha256": witness.row_projection_sha256,
            "financial_source_time_match_contract_id": witness.governed_match_contract_id,
            "financial_source_time_match_contract_version": witness.governed_match_contract_version,
            "financial_source_time_match_contract_sha256": witness.governed_match_contract_sha256,
            "financial_source_time_matched_row_count": witness.matched_row_count,
        },
    )


def _repository() -> FinancialFactRepository:
    """Build a repository with an independent verifier double for retained fixtures."""

    return FinancialFactRepository(source_time_evidence_verifier=lambda _witness: True)


def _evidence(
    *,
    announced_at: datetime = ANNOUNCED_AT,
    source_record_id: str = "vendor-record-1",
    raw_payload_hash: str = SOURCE_HASH_A,
) -> FinancialFactSourceEvidence:
    """Build the typed evidence attached to an existing source row."""

    return FinancialFactSourceEvidence(
        announced_at=announced_at,
        source_record_id=source_record_id,
        raw_payload_hash=raw_payload_hash,
    )


def _fact(
    *,
    period_end: date = PERIOD_END,
    metric_code: str = "revenue",
    value: float = 123.45,
    unit: str = "CNY",
    report_date: date | None = date(2026, 9, 13),
    available_at: datetime | None = AVAILABLE_AT,
    source_evidence: FinancialFactSourceEvidence | None | object = _UNSET,
    decision_evidence: FinancialFactDecisionEvidence | None | object = _UNSET,
    extra: dict[str, object] | None = None,
) -> FinancialFact:
    """Build one domain fact while keeping source timestamps explicit."""

    resolved_source = _evidence() if source_evidence is _UNSET else source_evidence
    assert resolved_source is None or isinstance(resolved_source, FinancialFactSourceEvidence)
    if decision_evidence is _UNSET:
        resolved_decision = _decision_evidence(
            body_sha256=(resolved_source.raw_payload_hash if resolved_source else None)
            or SOURCE_HASH_A,
            native_row_id=(resolved_source.source_record_id if resolved_source else None)
            or "vendor-record-1",
            native_period_end=period_end,
            announced_at=(
                resolved_source.announced_at
                if resolved_source and resolved_source.announced_at is not None
                else ANNOUNCED_AT
            ),
            available_at=available_at or AVAILABLE_AT,
        )
    else:
        resolved_decision = decision_evidence
    assert resolved_decision is None or isinstance(resolved_decision, FinancialFactDecisionEvidence)
    return FinancialFact(
        asset_code=ASSET_CODE,
        period_end=period_end,
        period_type=FinancialPeriodType.QUARTERLY,
        metric_code=metric_code,
        value=value,
        unit=unit,
        source="provider-main",
        report_date=report_date,
        available_at=available_at,
        extra=extra or {},
        source_evidence=resolved_source,
        decision_evidence=resolved_decision,
    )


def _decision_evidence(
    *,
    body_sha256: str = SOURCE_HASH_A,
    native_row_id: str = "vendor-record-1",
    native_period_end: date = PERIOD_END,
    announced_at: datetime = ANNOUNCED_AT,
    available_at: datetime = AVAILABLE_AT,
) -> FinancialFactDecisionEvidence:
    """Bind the source row to one retained-response reference projection."""

    response = FinancialResponseEvidence(
        body_sha256=body_sha256,
        body_size_bytes=128,
        response_completed_at=available_at + timedelta(minutes=1),
        request_scope=FinancialRequestScope(
            provider_name="provider-main",
            dataset_key="equity.financial.fact",
            asset_code=ASSET_CODE,
            period_limit=1,
        ),
        response_scope=FinancialResponseScope(
            asset_codes=(ASSET_CODE,),
            period_ends=(native_period_end,),
            row_count=1,
        ),
        response_scope_basis=FinancialResponseScopeBasis.PROVIDER_BODY_VERIFIED,
    )
    return FinancialFactDecisionEvidence(
        artifact_reference=FinancialResponseArtifactRef(
            capture_id=CAPTURE_ID,
            location="financial-response/repository-round-trip.bin",
            evidence=response,
            format_version="financial-response-artifact.v1",
            encryption_algorithm="fernet",
            encryption_key_ref="config_center.data02.test-key",
            encryption_key_version="v1",
        ),
        native_asset_code=ASSET_CODE,
        native_period_end=native_period_end,
        native_row_id=native_row_id,
        source_time_witness=FinancialSourceTimeWitness(
            artifact_reference=FinancialSourceTimeArtifactRef(
                capture_id=UUID("20000000-0000-4000-8000-000000000009"),
                location="financial-source-time/repository-round-trip.bin",
                provider_name="provider-main",
                dataset_key=FINANCIAL_SOURCE_TIME_DATASET_KEY,
                requested_asset_code=ASSET_CODE,
                requested_announcement_date=announced_at.date(),
                body_sha256="c" * 64,
                body_size_bytes=96,
                response_completed_at=available_at + timedelta(minutes=1),
                response_row_count=1,
                format_version="financial-source-time-artifact.v1",
                encryption_algorithm="fernet",
                encryption_key_ref="config_center.data02.test-key",
                encryption_key_version="v1",
            ),
            native_asset_code=ASSET_CODE,
            native_period_end=native_period_end,
            financial_native_row_id=native_row_id,
            financial_announced_date=announced_at.date(),
            source_native_row_id=f"provider-main:notice:{native_row_id}",
            source_timezone="UTC",
            announced_at=announced_at,
            available_at=available_at,
            row_projection_sha256="d" * 64,
            governed_match_contract_id="provider-main.financial-announcement.exact",
            governed_match_contract_version="v1",
            governed_match_contract_sha256="e" * 64,
            matched_row_count=1,
            availability_basis=FinancialAvailabilityBasis.PROVIDER_NATIVE_EXACT,
            source_time_precision=FinancialSourceTimePrecision.EXACT,
        ),
    )


def _stored_row(*, value: str = "123.4500") -> FinancialFactModel:
    """Create a row carrying a real-looking but independently supplied witness."""

    return FinancialFactModel.objects.create(
        asset_code=ASSET_CODE,
        period_end=PERIOD_END,
        period_type="quarterly",
        metric_code="revenue",
        value=Decimal(value),
        unit="CNY",
        source="provider-main",
        report_date=date(2026, 9, 13),
        available_at=AVAILABLE_AT,
        announced_at=ANNOUNCED_AT,
        source_record_id="vendor-record-1",
        raw_payload_hash=SOURCE_HASH_A,
    )


def test_repository_round_trips_existing_source_fields() -> None:
    """Legacy source fields remain readable but cannot bypass the canonical write gate."""

    row = _stored_row()
    fact = _repository().get_latest(ASSET_CODE, FinancialPeriodType.QUARTERLY)

    assert fact is not None
    assert fact.source_evidence == _evidence()
    assert fact.available_at == row.available_at

    with pytest.raises(FinancialFactProvenanceConflictError, match="decision evidence"):
        _repository().bulk_upsert([fact])
    row.refresh_from_db()

    assert row.announced_at == ANNOUNCED_AT
    assert row.source_record_id == "vendor-record-1"
    assert row.raw_payload_hash == SOURCE_HASH_A


def test_repository_round_trips_typed_financial_decision_evidence() -> None:
    """The normalized row keeps the exact fact-to-artifact binding across reload."""

    decision = _decision_evidence()
    fact = _fact(
        source_evidence=_evidence(),
        decision_evidence=decision,
        extra={
            "financial_response_capture_id": str(CAPTURE_ID),
            "raw_payload_scope": "batch_response_body",
            "response_scope_basis": "provider_body_verified",
        },
    )

    assert _repository().bulk_upsert([fact]) == 1
    row = FinancialFactModel.objects.get()
    loaded = _repository().get_latest(ASSET_CODE, FinancialPeriodType.QUARTERLY)

    assert row.decision_evidence["schema"] == "financial-fact-decision-evidence.v2"
    assert loaded is not None
    assert loaded.decision_evidence == decision
    assert _repository().bulk_upsert([loaded]) == 0


def test_canonical_write_rejects_missing_financial_decision_evidence() -> None:
    """No public repository write may bypass the typed retained-artifact binding."""

    fact = _fact(source_evidence=_evidence(), decision_evidence=None)

    with pytest.raises(FinancialFactProvenanceConflictError, match="decision evidence"):
        _repository().bulk_upsert([fact])

    assert FinancialFactModel.objects.count() == 0


def test_current_publication_rejects_legacy_row_without_decision_evidence() -> None:
    """Historical source fields alone cannot make a current financial candidate."""

    _stored_row()

    with pytest.raises(FinancialFactProvenanceConflictError, match="decision evidence"):
        _repository().list_current_publication_candidates((ASSET_CODE,))


def test_current_publication_rejects_decision_evidence_bound_to_another_row() -> None:
    """A valid projection cannot authorize a different persisted source row."""

    row = _stored_row()
    decision = _decision_evidence(native_row_id="vendor-record-other")
    row.decision_evidence = encode_financial_decision_evidence(decision)
    row.extra = {
        "financial_response_capture_id": str(decision.artifact_reference.capture_id),
        "raw_payload_scope": decision.artifact_reference.evidence.body_scope.value,
        "response_scope_basis": (decision.artifact_reference.evidence.response_scope_basis.value),
    }
    row.save(update_fields=["decision_evidence", "extra"])

    with pytest.raises(FinancialFactProvenanceConflictError, match="does not match"):
        _repository().list_current_publication_candidates((ASSET_CODE,))


def test_missing_decision_witness_blocks_entire_batch_before_any_dml() -> None:
    """One unbound fact rejects the full batch before any source row changes."""

    row = _stored_row()
    before = list(FinancialFactModel.objects.values())
    replacement_candidate = _fact(value=999.0)
    new_candidate = _fact(
        period_end=date(2026, 3, 31),
        metric_code="net_profit",
        value=10.0,
        decision_evidence=None,
    )

    with pytest.raises(FinancialFactProvenanceConflictError, match="decision evidence"):
        _repository().bulk_upsert([replacement_candidate, new_candidate])

    assert list(FinancialFactModel.objects.values()) == before
    assert FinancialFactModel.objects.count() == 1
    row.refresh_from_db()
    assert row.value == Decimal("123.4500")
    assert row.raw_payload_hash == SOURCE_HASH_A


def test_same_raw_hash_cannot_prove_changed_normalized_value() -> None:
    """A changed value with the same body hash is rejected even with complete metadata."""

    _stored_row()
    changed_with_same_body = _fact(value=999.0, source_evidence=_evidence())

    with pytest.raises(FinancialFactProvenanceConflictError, match="raw payload"):
        _repository().bulk_upsert([changed_with_same_body])

    assert FinancialFactModel.objects.get().value == Decimal("123.4500")


def test_complete_source_replacement_updates_fact_and_source_fields_atomically() -> None:
    """A new body hash and complete source witness may replace the old row evidence."""

    row = _stored_row()
    new_announced = ANNOUNCED_AT + timedelta(days=1)
    replacement = _fact(
        value=999.0,
        report_date=date(2026, 9, 14),
        available_at=new_announced + timedelta(minutes=5),
        source_evidence=_evidence(
            announced_at=new_announced,
            source_record_id="vendor-record-2",
            raw_payload_hash=SOURCE_HASH_B,
        ),
    )

    assert _repository().bulk_upsert([replacement]) == 1
    row.refresh_from_db()

    assert row.value == Decimal("999.0000")
    assert row.report_date == date(2026, 9, 14)
    assert row.available_at == new_announced + timedelta(minutes=5)
    assert row.announced_at == new_announced
    assert row.source_record_id == "vendor-record-2"
    assert row.raw_payload_hash == SOURCE_HASH_B


def test_partial_replacement_evidence_is_blocked_without_clearing_old_fields() -> None:
    """Partial metadata cannot authorize a changed value or clear old evidence."""

    row = _stored_row()
    partial = _fact(
        value=999.0,
        source_evidence=FinancialFactSourceEvidence(raw_payload_hash=SOURCE_HASH_B),
    )

    with pytest.raises(FinancialFactProvenanceConflictError, match="complete"):
        _repository().bulk_upsert([partial])

    row.refresh_from_db()
    assert row.value == Decimal("123.4500")
    assert row.announced_at == ANNOUNCED_AT
    assert row.source_record_id == "vendor-record-1"
    assert row.raw_payload_hash == SOURCE_HASH_A


def test_existing_batch_locks_and_updates_with_bounded_query_count() -> None:
    """Existing rows are read in one chunk and changed with one bulk update."""

    metric_codes = [f"metric_{index}" for index in range(4)]
    for metric_code in metric_codes:
        FinancialFactModel.objects.create(
            asset_code=ASSET_CODE,
            period_end=PERIOD_END,
            period_type="quarterly",
            metric_code=metric_code,
            value=Decimal("123.4500"),
            unit="CNY",
            source="provider-main",
            report_date=date(2026, 9, 13),
            available_at=AVAILABLE_AT,
        )
    facts = [_fact(metric_code=metric_code, value=124.45) for metric_code in metric_codes]

    # Observe parameterized SQL before driver rendering. Both lock CTEs start with WITH.
    controls = (
        "WITH prior AS MATERIALIZED ( "
        "SELECT (EXTRACT(EPOCH FROM current_setting('lock_timeout')::interval) "
        "* 1000)::bigint AS timeout_ms ) SELECT timeout_ms, "
        "set_config('lock_timeout', LEAST(NULLIF(timeout_ms, 0), %s)::text, true) FROM prior",
        "SELECT pg_advisory_xact_lock_shared(%s)",
        "WITH lock_plan AS MATERIALIZED ( SELECT unnest(%s::bigint[]) AS lock_id "
        "ORDER BY lock_id ) SELECT pg_advisory_xact_lock(lock_id) FROM lock_plan",
        "SELECT set_config('lock_timeout', %s, true)",
    )
    statements: list[str] = []

    def capture(execute, sql, params, many, context):
        statement = " ".join(sql.split())
        if statement.upper().startswith(("SELECT ", "WITH ", "UPDATE ", "INSERT ", "DELETE ")):
            statements.append(statement)
        if statement in controls:
            assert not many and len(params) == 1
            value = params[0]
            if statement == controls[0]:
                assert value == 5_000
            elif statement == controls[1]:
                assert type(value) is int
            elif statement == controls[2]:
                assert len(value) == len(facts) and list(value) == sorted(set(value))
            else:
                assert isinstance(value, str) and value.isdecimal()
        return execute(sql, params, many, context)

    with connection.execute_wrapper(capture):
        assert _repository().bulk_upsert(facts) == len(facts)

    if connection.vendor == "postgresql":
        assert tuple(statements[:3]) == controls[:3]
        assert statements[-1] == controls[-1]
        statements = statements[3:-1]
    assert len(statements) == 3
    business_select_queries = [q for q in statements if q.upper().startswith("SELECT ")]
    update_queries = [q for q in statements if q.upper().startswith("UPDATE ")]
    assert len(business_select_queries) == 2
    assert (
        sum('FROM "data_center_financial_fact"' in query for query in business_select_queries) == 1
    )
    assert (
        sum('FROM "data_center_publication_member"' in query for query in business_select_queries)
        == 1
    )
    assert len(update_queries) == 1
    assert set(FinancialFactModel.objects.values_list("metric_code", flat=True)) == set(
        metric_codes
    )


def test_decimalfield_storage_normalization_allows_precise_first_insert_and_replay() -> None:
    """A Domain value beyond model scale can be inserted and replayed safely."""

    fact = _fact(metric_code="precise", value=12.34567)
    repository = _repository()
    oracle = FinancialFactModel.objects.create(
        asset_code=ASSET_CODE,
        period_end=PERIOD_END,
        period_type="quarterly",
        metric_code="precise_oracle",
        value=fact.value,
        unit="CNY",
        source="provider-main",
        report_date=date(2026, 9, 13),
        available_at=AVAILABLE_AT,
    )
    oracle.refresh_from_db()

    assert repository.bulk_upsert([fact]) == 1
    row = FinancialFactModel.objects.get(metric_code="precise")
    stored_value = row.value
    fetched_at = row.fetched_at
    assert row.value == oracle.value

    assert repository.bulk_upsert([fact]) == 0
    row.refresh_from_db()

    assert row.value == stored_value
    assert row.fetched_at == fetched_at


@pytest.mark.parametrize(
    ("value", "sqlite_storage", "postgresql_storage"),
    [
        (12.03125, Decimal("12.0312"), Decimal("12.0313")),
        (-12.03125, Decimal("-12.0312"), Decimal("-12.0313")),
        (12.34505, Decimal("12.3450"), Decimal("12.3451")),
        (12.34525, Decimal("12.3452"), Decimal("12.3453")),
        (12.34535, Decimal("12.3454"), Decimal("12.3453")),
    ],
)
def test_decimalfield_float_ties_follow_model_conversion_on_insert_and_replay(
    value: float,
    sqlite_storage: Decimal,
    postgresql_storage: Decimal,
) -> None:
    """Repository writes match direct model storage at backend-specific ties."""

    metric_code = f"tie_{str(value).replace('.', '_')}"
    fact = _fact(metric_code=metric_code, value=value)
    repository = _repository()
    oracle = FinancialFactModel.objects.create(
        asset_code=ASSET_CODE,
        period_end=PERIOD_END,
        period_type="quarterly",
        metric_code=f"{metric_code}_oracle",
        value=value,
        unit="CNY",
        source="provider-main",
        report_date=date(2026, 9, 13),
        available_at=AVAILABLE_AT,
    )
    oracle.refresh_from_db()

    assert repository.bulk_upsert([fact]) == 1
    row = FinancialFactModel.objects.get(metric_code=metric_code)
    assert row.value == oracle.value
    expected_by_vendor = {
        "sqlite": sqlite_storage,
        "postgresql": postgresql_storage,
    }
    expected_storage = expected_by_vendor.get(connection.vendor)
    if expected_storage is not None:
        assert oracle.value == expected_storage

    assert repository.bulk_upsert([fact]) == 0


def test_mixed_batch_counts_only_changed_rows_and_preserves_noop_row() -> None:
    """A replay plus a change reports one write and leaves replay metadata intact."""

    unchanged = FinancialFactModel.objects.create(
        asset_code=ASSET_CODE,
        period_end=PERIOD_END,
        period_type="quarterly",
        metric_code="unchanged",
        value=Decimal("123.4500"),
        unit="CNY",
        source="provider-main",
        report_date=date(2026, 9, 13),
        available_at=AVAILABLE_AT,
        announced_at=ANNOUNCED_AT,
        source_record_id="vendor-record-1",
        raw_payload_hash=SOURCE_HASH_A,
        decision_evidence=encode_financial_decision_evidence(_decision_evidence()),
    )
    changed = FinancialFactModel.objects.create(
        asset_code=ASSET_CODE,
        period_end=PERIOD_END,
        period_type="quarterly",
        metric_code="changed",
        value=Decimal("123.4500"),
        unit="CNY",
        source="provider-main",
        report_date=date(2026, 9, 13),
        available_at=AVAILABLE_AT,
        announced_at=ANNOUNCED_AT,
        source_record_id="vendor-record-1",
        raw_payload_hash=SOURCE_HASH_A,
        decision_evidence=encode_financial_decision_evidence(_decision_evidence()),
    )
    unchanged_fetched_at = unchanged.fetched_at
    changed_fetched_at = changed.fetched_at

    count = _repository().bulk_upsert(
        [
            _fact(metric_code="unchanged", value=123.45),
            _fact(
                metric_code="changed",
                value=124.45,
                source_evidence=_evidence(
                    source_record_id="vendor-record-2",
                    raw_payload_hash=SOURCE_HASH_B,
                ),
            ),
        ]
    )

    assert count == 1
    unchanged.refresh_from_db()
    changed.refresh_from_db()
    assert unchanged.value == Decimal("123.4500")
    assert unchanged.fetched_at == unchanged_fetched_at
    assert changed.value == Decimal("124.4500")
    assert changed.fetched_at == changed_fetched_at
