"""Current valuation facts and audits share their issued sync identity."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime

import pytest
from django.db import connection

from apps.audit.application.data_fetch_audit import DataFetchAuditObservation
from apps.data_center.application.current_valuation_sync import (
    SyncCurrentValuationBatchUseCase,
)
from apps.data_center.application.sync_transaction import DataFetchAuditWriter
from apps.data_center.domain.entities import (
    ProviderConfig,
    RawAudit,
    ValuationFact,
    raw_audit_content_hash,
)
from apps.data_center.infrastructure.audited_sync_runtime import (
    DjangoDataCenterSyncUnitOfWork,
    DjangoSyncExecutionIdentityIssuer,
)
from apps.data_center.infrastructure.control_plane_repositories import (
    SyncExecutionIdentityRepository,
)
from apps.data_center.infrastructure.models import (
    RawAuditModel,
    SyncExecutionIdentityModel,
    ValuationFactModel,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.raw_landing_repositories import RawLandingRepository
from apps.data_center.infrastructure.valuation_fact_repository import ValuationFactRepository
from core.exceptions import DataFetchError

_NOW = datetime(2026, 9, 29, 8, 30, tzinfo=UTC)
_AS_OF = date(2026, 9, 29)
_ASSET = "009991.SZ"


def _provider_config(source_type: str = "tushare") -> ProviderConfig:
    return ProviderConfig(
        id=1,
        name="lineage-provider",
        source_type=source_type,
        is_active=True,
        priority=1,
        api_key="",
        api_secret="",
        http_url="",
        api_endpoint="",
        extra_config={},
        description="",
    )


class _Provider:
    def __init__(
        self,
        error: DataFetchError | None = None,
        *,
        source: str = "tushare",
        facts: list[ValuationFact] | None = None,
    ) -> None:
        self.error = error
        self.source = source
        self.facts = facts

    def provider_name(self) -> str:
        return "lineage-provider"

    def fetch_current_valuations(
        self, _asset_codes: list[str], _as_of_date: date
    ) -> list[ValuationFact]:
        if self.error is not None:
            raise self.error
        if self.facts is not None:
            return self.facts
        return [
            ValuationFact(
                asset_code=_ASSET,
                val_date=_AS_OF,
                source=self.source,
                observed_at=_NOW,
                fetched_at=_NOW,
            )
        ]


class _ProviderConfigRepository:
    unit_of_work_key = "django:default"

    def __init__(self) -> None:
        self.config = _provider_config()

    def get_by_id(self, _provider_id: int) -> ProviderConfig:
        return self.config

    def save(self, config: ProviderConfig) -> ProviderConfig:
        self.config = config
        return config


class _ProviderRegistry:
    def __init__(self, provider: _Provider | None = None) -> None:
        self.provider = provider or _Provider()

    def get_by_id(self, _provider_id: int) -> _Provider:
        return self.provider

    def record_success(self, *_args: object) -> None:
        return None

    def record_failure(self, *_args: object) -> None:
        return None

    def get_all_statuses(self) -> list[object]:
        return []


class _FetchAuditWriter:
    database_alias = "default"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.observations: list[DataFetchAuditObservation] = []

    def write(self, observation: DataFetchAuditObservation) -> object:
        assert connection.in_atomic_block
        if self.fail:
            raise RuntimeError("fetch audit write failed")
        self.observations.append(observation)
        return object()


class _Clock:
    def now(self) -> datetime:
        return _NOW


class _FailAfterFactWrite:
    unit_of_work_key = "django:default"

    def __init__(self, repository: ValuationFactRepository) -> None:
        self.repository = repository

    def bulk_upsert(self, facts: list[ValuationFact]) -> int:
        self.repository.bulk_upsert(facts)
        raise RuntimeError("fact write failed after persistence")


class _FailAfterRawAuditWrite:
    unit_of_work_key = "django:default"

    def __init__(self, repository: RawAuditRepository) -> None:
        self.repository = repository

    def log(self, audit: RawAudit) -> RawAudit:
        self.repository.log(audit)
        raise RuntimeError("raw audit write failed after persistence")


class _FailingHealthUseCase(SyncCurrentValuationBatchUseCase):
    def _persist_provider_health_metric(self, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError("provider health write failed")


def _use_case(
    *,
    provider_repository: _ProviderConfigRepository,
    fact_repository: object,
    raw_audit_repository: object,
    identity_repository: SyncExecutionIdentityRepository,
    fetch_audit_writer: DataFetchAuditWriter,
    use_case_type: type[SyncCurrentValuationBatchUseCase] = SyncCurrentValuationBatchUseCase,
    provider: _Provider | None = None,
) -> SyncCurrentValuationBatchUseCase:
    identity_issuer = DjangoSyncExecutionIdentityIssuer(identity_repository, using="default")
    payloads = RawLandingRepository()
    unit_of_work = DjangoDataCenterSyncUnitOfWork(
        (
            provider_repository,
            fact_repository,  # type: ignore[arg-type]
            raw_audit_repository,  # type: ignore[arg-type]
            identity_repository,
            payloads,
        ),
        fetch_audit_writer,
        using="default",
    )
    return use_case_type(
        provider_repo=provider_repository,
        provider_registry=_ProviderRegistry(provider),
        fact_repo=fact_repository,  # type: ignore[arg-type]
        raw_audit_repo=raw_audit_repository,  # type: ignore[arg-type]
        sync_identity_issuer=identity_issuer,
        sync_unit_of_work=unit_of_work,
        data_fetch_audit_writer=fetch_audit_writer,
        clock=_Clock(),
        payload_repository=payloads,
    )


@pytest.mark.django_db
def test_valuation_success_persists_identity_fact_raw_audit_and_event_together() -> None:
    provider_repository = _ProviderConfigRepository()
    fact_repository = ValuationFactRepository()
    raw_audit_repository = RawAuditRepository()
    identity_repository = SyncExecutionIdentityRepository()
    fetch_audit_writer = _FetchAuditWriter()
    use_case = _use_case(
        provider_repository=provider_repository,
        fact_repository=fact_repository,
        raw_audit_repository=raw_audit_repository,
        identity_repository=identity_repository,
        fetch_audit_writer=fetch_audit_writer,
    )

    result = use_case.execute(
        provider_id=1,
        asset_codes=[_ASSET],
        as_of_date=_AS_OF,
        require_exact_asset_codes=True,
    )

    assert result.status == "success"
    assert result.run_id and result.ingested_run_id
    assert result.raw_audit_reference.run_id == result.run_id
    assert result.raw_audit_reference.ingested_run_id == result.ingested_run_id
    fact = fact_repository.get_latest(_ASSET)
    assert fact is not None
    assert fact.ingested_run_id == result.ingested_run_id
    audit = RawAuditModel.objects.get(pk=result.raw_audit_reference.raw_audit_id)
    assert str(audit.run_id) == result.run_id
    assert str(audit.ingested_run_id) == result.ingested_run_id
    assert audit.content_hash == result.raw_audit_reference.content_hash
    assert audit.extra["source_type"] == "tushare"
    audit_entity = RawAuditRepository._from_model(audit)
    assert audit.content_hash == raw_audit_content_hash(audit_entity)
    assert audit.content_hash != raw_audit_content_hash(dataclasses.replace(audit_entity, extra={}))
    assert audit.extra["source_type"] == "tushare"
    assert audit.extra["provider_source_type"] == "tushare"
    identity = SyncExecutionIdentityModel.objects.get(run_id=result.run_id)
    assert str(identity.ingested_run_id) == result.ingested_run_id
    assert fetch_audit_writer.observations[0].raw_audit_id == str(audit.pk)
    assert fetch_audit_writer.observations[0].raw_audit_content_hash == audit.content_hash


@pytest.mark.django_db
def test_valuation_sync_records_actual_fact_source_separately_from_provider_route() -> None:
    provider_repository = _ProviderConfigRepository()
    provider_repository.config = _provider_config(source_type="akshare")
    fact_repository = ValuationFactRepository()
    raw_audit_repository = RawAuditRepository()
    identity_repository = SyncExecutionIdentityRepository()
    fetch_audit_writer = _FetchAuditWriter()
    use_case = _use_case(
        provider_repository=provider_repository,
        fact_repository=fact_repository,
        raw_audit_repository=raw_audit_repository,
        identity_repository=identity_repository,
        fetch_audit_writer=fetch_audit_writer,
        provider=_Provider(source="tencent"),
    )

    result = use_case.execute(
        provider_id=1,
        asset_codes=[_ASSET],
        as_of_date=_AS_OF,
        require_exact_asset_codes=True,
    )

    fact = fact_repository.get_latest(_ASSET)
    assert fact is not None
    assert fact.source == "tencent"
    assert result.fact_source_type == "tencent"
    assert result.to_dict()["fact_source_type"] == "tencent"
    audit = RawAuditModel.objects.get(pk=result.raw_audit_reference.raw_audit_id)
    assert audit.extra["source_type"] == "tencent"
    assert audit.extra["provider_source_type"] == "akshare"
    assert audit.content_hash == result.raw_audit_reference.content_hash


@pytest.mark.django_db
@pytest.mark.parametrize(
    "provider_facts",
    [
        [
            ValuationFact(asset_code=_ASSET, val_date=_AS_OF, source="tushare"),
            ValuationFact(asset_code="600000.SH", val_date=_AS_OF, source="tencent"),
        ],
        [ValuationFact(asset_code=_ASSET, val_date=_AS_OF, source="")],
    ],
)
def test_valuation_source_conflict_or_missing_source_fails_before_fact_write(
    provider_facts: list[ValuationFact],
) -> None:
    provider_repository = _ProviderConfigRepository()
    fact_repository = ValuationFactRepository()
    raw_audit_repository = RawAuditRepository()
    identity_repository = SyncExecutionIdentityRepository()
    fetch_audit_writer = _FetchAuditWriter()
    use_case = _use_case(
        provider_repository=provider_repository,
        fact_repository=fact_repository,
        raw_audit_repository=raw_audit_repository,
        identity_repository=identity_repository,
        fetch_audit_writer=fetch_audit_writer,
        provider=_Provider(facts=provider_facts),
    )

    with pytest.raises(DataFetchError, match="Current valuation"):
        use_case.execute(provider_id=1, asset_codes=[_ASSET], as_of_date=_AS_OF)

    assert ValuationFactModel.objects.count() == 0
    audit = RawAuditModel.objects.get(capability="valuation")
    assert audit.status == "error"
    assert audit.extra == {"source_type": "tushare", "provider_source_type": "tushare"}


@pytest.mark.parametrize("failed_stage", ["fact", "raw_audit", "fetch_audit", "health"])
@pytest.mark.django_db
def test_valuation_write_failure_rolls_back_the_complete_lineage(failed_stage: str) -> None:
    provider_repository = _ProviderConfigRepository()
    fact_repository = ValuationFactRepository()
    raw_audit_repository = RawAuditRepository()
    identity_repository = SyncExecutionIdentityRepository()
    fetch_audit_writer = _FetchAuditWriter(fail=failed_stage == "fetch_audit")
    selected_fact_repository: object = fact_repository
    selected_raw_audit_repository: object = raw_audit_repository
    if failed_stage == "fact":
        selected_fact_repository = _FailAfterFactWrite(fact_repository)
    elif failed_stage == "raw_audit":
        selected_raw_audit_repository = _FailAfterRawAuditWrite(raw_audit_repository)
    use_case_type = (
        _FailingHealthUseCase if failed_stage == "health" else SyncCurrentValuationBatchUseCase
    )
    use_case = _use_case(
        provider_repository=provider_repository,
        fact_repository=selected_fact_repository,
        raw_audit_repository=selected_raw_audit_repository,
        identity_repository=identity_repository,
        fetch_audit_writer=fetch_audit_writer,
        use_case_type=use_case_type,
    )

    with pytest.raises(RuntimeError):
        use_case.execute(provider_id=1, asset_codes=[_ASSET], as_of_date=_AS_OF)

    assert not ValuationFactModel.objects.filter(asset_code=_ASSET).exists()
    assert not RawAuditModel.objects.filter(capability="valuation").exists()
    assert not SyncExecutionIdentityModel.objects.filter(
        dataset_key="equity.valuation.fact"
    ).exists()


@pytest.mark.django_db
def test_valuation_provider_failure_audit_hash_binds_configured_source_type() -> None:
    provider_repository = _ProviderConfigRepository()
    fact_repository = ValuationFactRepository()
    raw_audit_repository = RawAuditRepository()
    identity_repository = SyncExecutionIdentityRepository()
    fetch_audit_writer = _FetchAuditWriter()
    use_case = _use_case(
        provider_repository=provider_repository,
        fact_repository=fact_repository,
        raw_audit_repository=raw_audit_repository,
        identity_repository=identity_repository,
        fetch_audit_writer=fetch_audit_writer,
        provider=_Provider(DataFetchError("provider rejected", code="TUSHARE_PROVIDER_REJECTED")),
    )

    with pytest.raises(DataFetchError, match="provider rejected"):
        use_case.execute(provider_id=1, asset_codes=[_ASSET], as_of_date=_AS_OF)

    audit = RawAuditModel.objects.get(capability="valuation")
    audit_entity = RawAuditRepository._from_model(audit)
    assert audit.status == "error"
    assert audit.extra["source_type"] == "tushare"
    assert audit.content_hash == raw_audit_content_hash(audit_entity)
    assert audit.content_hash != raw_audit_content_hash(dataclasses.replace(audit_entity, extra={}))


@pytest.mark.django_db
@pytest.mark.parametrize("failure", [None, "audit", "redaction"])
def test_current_valuation_capture_commits_the_original_with_every_consuming_audit(
    monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    """Reopen the exact body, including partial rows, and roll it back on failure."""
    import hashlib
    import json
    from types import SimpleNamespace

    from apps.data_center.application.provider_response_payload import (
        ProviderResponsePayloadReference,
    )
    from apps.data_center.domain.provider_response import (
        ProviderResponseCapture,
        ProviderResponseTransport,
        parse_provider_response_json,
    )
    from apps.data_center.infrastructure import tushare_session_valuation_capture as source
    from apps.data_center.infrastructure._provider_adapter_tushare import (
        TushareUnifiedProviderAdapter,
    )
    from apps.data_center.infrastructure.models import RawPayloadModel
    from apps.data_center.infrastructure.tushare_response_capture_support import (
        TushareResponseEvidence,
    )

    fields = ["ts_code", "trade_date", "pb", "total_mv", "circ_mv", "pe_ttm"]
    document = {
        "code": 0,
        "data": {"fields": fields, "items": [[_ASSET, "20260929", 1.25, 2.3, 1.1, None]]},
    }
    if failure == "redaction":
        document["token"] = "test-supplier-private-key"
    original = json.dumps(document, indent=1).encode()
    body_hash = hashlib.sha256(original).hexdigest()
    capture = ProviderResponseCapture(
        original,
        parse_provider_response_json(original),
        body_hash,
        len(original),
        _NOW,
        200,
        "application/json",
        ProviderResponseTransport.DIRECT,
    )
    frame = SimpleNamespace(
        response_evidence=TushareResponseEvidence(body_hash, _NOW, response_capture=capture)
    )
    monkeypatch.setattr(
        source,
        "create_tushare_pro_client",
        lambda **kw: SimpleNamespace(daily_basic=lambda **query: frame),
    )
    config = _ProviderConfigRepository()
    provider = TushareUnifiedProviderAdapter(_provider_config())
    raw_audits = RawAuditRepository()
    use_case = _use_case(
        provider_repository=config,
        provider=provider,
        fact_repository=ValuationFactRepository(),
        raw_audit_repository=(
            _FailAfterRawAuditWrite(raw_audits) if failure == "audit" else raw_audits
        ),
        identity_repository=SyncExecutionIdentityRepository(),
        fetch_audit_writer=_FetchAuditWriter(),
    )

    def counts() -> tuple[int, int, int, int]:
        return (
            RawPayloadModel.objects.count(),
            RawAuditModel.objects.count(),
            ValuationFactModel.objects.count(),
            SyncExecutionIdentityModel.objects.count(),
        )

    before = counts()

    def execute():
        return use_case.execute(provider_id=1, asset_codes=[_ASSET, "000002.SZ"], as_of_date=_AS_OF)

    if failure:
        if failure == "audit":
            with pytest.raises(RuntimeError, match="raw audit write failed"):
                execute()
        else:
            with pytest.raises(DataFetchError) as error:
                execute()
            assert error.value.code == "VALUATION_SESSION_ORIGINAL_UNVERIFIED"
        assert counts() == before
        return
    first = execute()
    second = execute()
    assert first.status == second.status == "partial"
    assert first.succeeded_asset_codes == second.succeeded_asset_codes == [_ASSET]
    assert first.run_id != second.run_id
    assert RawPayloadModel.objects.count() == before[0] + 1
    source_row = RawPayloadModel.objects.get(dataset_key="equity.valuation.fact")
    assert source_row.payload["retained_response_json"].encode() == original
    assert source_row.request_params == {"trade_date": "20260929"}
    for result in (first, second):
        audit = RawAuditModel.objects.get(pk=result.raw_audit_reference.raw_audit_id)
        reference = ProviderResponsePayloadReference.from_payload(
            audit.extra["valuation_session_payload"]
        )
        persisted = RawLandingRepository().get_by_id(reference.payload_id)
        assert persisted is not None and reference.verifies(persisted)
        assert (
            reference.original_body_retained and str(source_row.payload_id) == reference.payload_id
        )
        assert reference.body_sha256 == audit.response_payload_hash == body_hash
        assert audit.payload_size_bytes == len(original) and str(audit.run_id) == result.run_id
    fact = ValuationFactRepository().get_latest(_ASSET)
    assert fact is not None and fact.extra["valuation_session_payload_id"] == str(
        source_row.payload_id
    )
    assert fact.raw_payload_hash == body_hash and fact.available_at == _NOW
    assert fact.market_cap == 23000 and fact.float_market_cap == 11000 and fact.pe_ttm is None
    assert not ValuationFactModel.objects.filter(asset_code="000002.SZ").exists()
