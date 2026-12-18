"""Isolated 24-member quote rehearsal with real persistence and a fixture pointer."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid5

import pytest

from apps.audit.application.data_fetch_audit import (
    AppendDataFetchAuditObservationUseCase,
    DataFetchAuditObservation,
)
from apps.audit.domain.system_audit_event import AuditScopeRef
from apps.audit.infrastructure.system_audit_event_outbox_coordinator import (
    DjangoSystemAuditEventOutboxCoordinator,
)
from apps.audit.infrastructure.system_audit_models import SystemAuditEventModel
from apps.audit.infrastructure.system_audit_outbox_models import SystemAuditOutboxModel
from apps.data_center.application import query_services
from apps.data_center.application.personal_quote_capture import (
    FrozenCloseBatch,
    StageCloseQuoteBatch,
)
from apps.data_center.application.public_published_queries import get_published_latest_quote_payload
from apps.data_center.application.publication_sync_market import PublishQuoteSnapshotBatchUseCase
from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.enums import AssetType
from apps.data_center.domain.raw_landing import raw_payload_record_digest
from apps.data_center.infrastructure.audited_sync_runtime import (
    DjangoDataCenterSyncUnitOfWork,
    DjangoSyncExecutionIdentityIssuer,
)
from apps.data_center.infrastructure.catalog_models import DatasetContractModel
from apps.data_center.infrastructure.control_plane_repositories import (
    CanonicalPublicationRepository,
    SyncExecutionIdentityRepository,
)
from apps.data_center.infrastructure.fact_and_operational_models import (
    RawAuditModel,
    RawPayloadModel,
    SyncExecutionIdentityModel,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.publication_models import CanonicalPublicationPointerModel
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from apps.data_center.infrastructure.quote_snapshot_models import QuoteSnapshotModel
from apps.data_center.infrastructure.quote_snapshot_repository import QuoteSnapshotRepository
from apps.data_center.infrastructure.raw_landing_repositories import RawLandingRepository
from apps.equity.application.research_snapshot import (
    EquityResearchSnapshotRequest,
    EquityResearchSnapshotUseCase,
)
from core.exceptions import DataFetchError
from scripts.review_personal_quote import (
    QuoteBinding,
    reopen_close_quote_capture,
    review_close_quote,
    verify_close_quote_readback,
)
from tests.unit.equity.test_research_snapshot_use_case import FakeResearchSnapshotReader
from tests.unit.test_review_personal_quote import (
    _AUDIT,
    _CLOSE,
    _CUTOFF,
    _DAY,
    _END,
    _PROVIDER,
    _REQUEST,
    _ROW,
    _calendar,
    _capture,
    _receipt,
)


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        assert tz is UTC
        return _CUTOFF


class _StageClock:
    def now(self) -> datetime:
        return _END + timedelta(seconds=1)


class _ScopeProvider:
    def get_scope(self, *, as_of: datetime) -> AuditScopeRef:
        assert as_of >= _END
        return AuditScopeRef("tenant:research", "owner:test")


class _FailAfterSecondAudit:
    def __init__(self, delegate: AppendDataFetchAuditObservationUseCase) -> None:
        self.delegate = delegate
        self.count = 0

    @property
    def database_alias(self) -> str:
        return self.delegate.database_alias

    def write(self, observation: DataFetchAuditObservation) -> object:
        result = self.delegate.write(observation)
        self.count += 1
        if self.count == 2:
            raise RuntimeError("failure after second canonical audit append")
        return result


def _stage(receipts, captures, dataset, *, fail_after_second=False, expire=False):
    """Exercise the production transaction with isolated repositories and audit writer."""

    batch = FrozenCloseBatch(
        provider_id=_AUDIT.provider_id,
        provider_name=_PROVIDER,
        dataset=dataset,
        session=_DAY,
        asset_codes=frozenset(receipt.asset_code for receipt in receipts),
        receipts=tuple(receipts),
    )
    facts = QuoteSnapshotRepository()
    payloads = RawLandingRepository()
    audits = RawAuditRepository()
    identities = SyncExecutionIdentityRepository()
    issuer = DjangoSyncExecutionIdentityIssuer(identities)
    writer = AppendDataFetchAuditObservationUseCase(
        DjangoSystemAuditEventOutboxCoordinator(), _ScopeProvider()
    )
    if fail_after_second:
        writer = _FailAfterSecondAudit(writer)
    unit_of_work = DjangoDataCenterSyncUnitOfWork(
        participants=(issuer, facts, payloads, audits), audit_writer=writer
    )
    approvals = iter([batch, batch, None])
    use_case = StageCloseQuoteBatch(
        authorize=(lambda at: next(approvals)) if expire else (lambda at: batch),
        clock=_StageClock(),
        unit_of_work=unit_of_work,
        issuer=issuer,
        facts=facts,
        payloads=payloads,
        audits=audits,
        writer=writer,
    )
    return use_case, tuple(captures)


@pytest.mark.django_db
def test_isolated_personal_quote_snapshot_checks_all_24_and_refuses_tamper(monkeypatch):
    """Use no supplier or production writes. The pointer models prior activation only."""
    monkeypatch.setattr(query_services, "datetime", _Clock)
    monkeypatch.setattr(
        query_services,
        "latest_completed_cn_market_session",
        lambda *_: pytest.fail("unexpected calendar lookup"),
    )
    dataset = DatasetKey("equity.quote.snapshot", "2.0", "1.0")
    policies = PublicationPolicyRepository()
    policies.save(
        PublicationPolicy(
            dataset=dataset,
            minimum_coverage_ratio=1.0,
            allow_partial=False,
            conflict_action="block",
            required_evidence=(
                "source",
                "observed_at",
                "fetched_at",
                "source_record_id",
                "raw_payload_hash",
                "raw_payload_scope",
                "fact_content_hash",
            ),
            retention_days=3650,
            policy_version="2",
        )
    )
    DatasetContractModel.objects.create(
        dataset_key=dataset.value,
        contract_version=dataset.contract_version,
        schema_version=dataset.schema_version,
        owner="data-platform",
        frequency="intraday",
        decision_critical=True,
        fields=[{"name": "snapshot_at", "value_type": "datetime"}],
        freshness_seconds=14400,
        active=True,
    )
    originals = RawLandingRepository()
    audits = RawAuditRepository()
    identities = SyncExecutionIdentityRepository()
    captures = []
    receipts = []
    kinds = []
    for i in range(24):
        market = i % 2
        code = f"{i:06d}." + ("SH" if market else "SZ")
        kind = AssetType.STOCK if i < 14 else AssetType.ETF
        observed = _CLOSE + timedelta(seconds=i)
        capture = _capture(
            {**_ROW, "f12": code[:6], "f13": market, "f124": int(observed.timestamp())}
        )
        request_id = uuid5(_REQUEST, code)
        receipt = replace(
            _receipt(capture, code),
            request_id=request_id,
            audits=(replace(_AUDIT, request_id=request_id),),
        )
        comparison = review_close_quote(capture, receipt, cutoff=_CUTOFF)
        assert comparison.observed_at == observed
        captures.append(capture)
        receipts.append(receipt)
        kinds.append(kind)
    stage, staged_captures = _stage(receipts, captures, dataset)
    staged = stage.execute(staged_captures)
    frozen_identity_hash = staged.identity.identity_hash
    execution = identities.get_by_identity_hash(frozen_identity_hash)
    assert execution == staged.identity
    assert execution is not None
    assert len({execution.run_id, execution.ingested_run_id, execution.batch_id}) == 3
    quotes = list(staged.quotes)
    evidence = {}
    for receipt, ref, kind, audit_reference in zip(
        receipts, staged.payloads, kinds, staged.audits, strict=True
    ):
        reloaded_audit = audits.get_by_id(audit_reference.raw_audit_id)
        assert reloaded_audit is not None
        assert reloaded_audit.exact_reference() == audit_reference
        evidence[receipt.asset_code] = (receipt, ref, kind, reloaded_audit, audit_reference)
    assert all(q.source == "akshare" and q.extra["actual_source"] == "eastmoney" for q in quotes)
    facts = QuoteSnapshotRepository()
    events = list(SystemAuditEventModel.objects.filter(event_type="data.fetch.completed"))
    assert len(events) == 24
    assert {event.resource_id for event in events} == {ref.raw_audit_id for ref in staged.audits}
    assert all(event.correlations["run_id"] == execution.run_id for event in events)
    assert all(
        event.correlations["ingested_run_id"] == execution.ingested_run_id for event in events
    )
    assert {event.idempotency_key.rsplit(":slice:", 1)[-1] for event in events} == {
        str(i) for i in range(24)
    }
    event_hashes = {event.event_id: event.content_hash for event in events}
    assert all(
        event_hashes[row.event_id] == row.payload_hash
        for row in SystemAuditOutboxModel.objects.filter(event_id__in=event_hashes)
    )
    assert (
        SystemAuditOutboxModel.objects.filter(event_id__in=[e.event_id for e in events]).count()
        == 24
    )
    assert not CanonicalPublicationPointerModel.objects.filter(dataset_key=dataset.value).exists()
    with pytest.raises((ValueError, DataFetchError)):
        stage.execute(staged_captures)
    assert QuoteSnapshotModel.objects.count() == 24
    assert SystemAuditEventModel.objects.filter(event_type="data.fetch.completed").count() == 24
    publications = CanonicalPublicationRepository()
    publish = PublishQuoteSnapshotBatchUseCase(
        fact_repository=facts, publication_repository=publications, policy_repository=policies
    )
    publication = publish.execute(
        quotes,
        provider_name=_PROVIDER,
        run_id=execution.run_id,
        published_at=_END + timedelta(seconds=2),
    )
    assert publication is not None and publication.member_count == 24
    assert publication.run_id == execution.run_id
    CanonicalPublicationPointerModel.objects.create(
        dataset_key=dataset.value,
        publication_key="current",
        publication_id=publication.publication_id,
        publication_hash=publication.publication_hash,
        activation_id="fixture:" + publication.publication_id,
    )
    members = publications.list_members(publication.publication_id)
    assert len(members) == len({m.source_record_id for m in members}) == 24
    with pytest.raises((ValueError, DataFetchError)):
        stage.execute(staged_captures)
    pointer = CanonicalPublicationPointerModel.objects.get(dataset_key=dataset.value)
    assert str(pointer.publication_id) == publication.publication_id
    calendars = {venue: _calendar(venue) for venue in ("SSE", "SZSE")}
    for code, (receipt, ref, kind, raw_audit, audit_reference) in evidence.items():
        (member,) = (m for m in members if m.natural_key.partition(":")[0] == code)
        assert member.source_record_id == str(receipt.request_id)
        actual = originals.get_by_id(ref.payload_id)
        assert actual and raw_payload_record_digest(actual) == ref.record_digest
        assert ref.verifies(actual)
        assert member.raw_payload_hash == ref.body_sha256
        venue = "SSE" if code.endswith(".SH") else "SZSE"
        reader = FakeResearchSnapshotReader()
        reader.identity = {
            "code": code,
            "asset_type": kind.value,
            "name": "fixture",
            "is_active": True,
            "exchange": venue,
            "currency": "CNY",
        }
        reader.overrides["latest_quote"] = get_published_latest_quote_payload(code)
        result = EquityResearchSnapshotUseCase(reader).execute(EquityResearchSnapshotRequest(code))
        binding = QuoteBinding(
            asset_type=kind,
            ingested_run_id=QuoteSnapshotModel.objects.get(
                asset_code=code, source_record_id=member.source_record_id
            ).ingested_run_id,
            provider_name=_PROVIDER,
            provider_id=_AUDIT.provider_id,
            execution=execution,
            identity_hash=frozen_identity_hash,
            source_record_id=member.source_record_id,
            payload_reference=ref,
            retained_payload=actual,
            raw_audit=raw_audit,
            audit_reference=audit_reference,
            publication_id=publication.publication_id,
            oldest_observed_at=_CLOSE,
            max_age_seconds=14400,
        )
        reopened = reopen_close_quote_capture(receipt, binding, cutoff=_CUTOFF)
        assert reopened.body_sha256 == receipt.body_sha256
        assert reopened.response_completed_at == receipt.completed_at
        verify_close_quote_readback(
            result, reopened, receipt, binding, cutoff=_CUTOFF, calendar=calendars[venue]
        )
        other = next(value for other_code, value in evidence.items() if other_code != code)
        other_payload = originals.get_by_id(other[1].payload_id)
        assert other_payload is not None
        with pytest.raises(ValueError):
            reopen_close_quote_capture(
                receipt, replace(binding, retained_payload=other_payload), cutoff=_CUTOFF
            )
        with pytest.raises(ValueError):
            reopen_close_quote_capture(
                receipt,
                replace(binding, raw_audit=other[3], audit_reference=other[4]),
                cutoff=_CUTOFF,
            )
    assert (
        QuoteSnapshotModel.objects.filter(asset_code=quotes[-1].asset_code).update(
            current_price=1.24
        )
        == 1
    )
    blocked = get_published_latest_quote_payload(quotes[0].asset_code)
    assert blocked and blocked["must_not_use_for_decision"] is True
    assert blocked["blocked_reason"] == "publication_member_fact_changed"


def _two_receipts():
    captures = []
    receipts = []
    for i in range(2):
        code = f"{i:06d}.SH"
        observed = _CLOSE + timedelta(seconds=i)
        capture = _capture({**_ROW, "f12": code[:6], "f13": 1, "f124": int(observed.timestamp())})
        request_id = uuid5(_REQUEST, code)
        receipt = replace(
            _receipt(capture, code),
            request_id=request_id,
            audits=(replace(_AUDIT, request_id=request_id),),
        )
        captures.append(capture)
        receipts.append(receipt)
    return receipts, captures


@pytest.mark.django_db
def test_close_quote_batch_rolls_back_after_second_canonical_audit():
    receipts, captures = _two_receipts()
    stage, staged_captures = _stage(
        receipts,
        captures,
        DatasetKey("equity.quote.snapshot", "2.0", "1.0"),
        fail_after_second=True,
    )
    with pytest.raises(RuntimeError, match="failure after second canonical audit"):
        stage.execute(staged_captures)
    for model in (
        QuoteSnapshotModel,
        RawPayloadModel,
        RawAuditModel,
        SyncExecutionIdentityModel,
        SystemAuditEventModel,
        SystemAuditOutboxModel,
        CanonicalPublicationPointerModel,
    ):
        assert model.objects.count() == 0


@pytest.mark.django_db
def test_close_quote_append_rejects_existing_key_without_mutation():
    from django.db import transaction

    receipts, captures = _two_receipts()
    stage, staged_captures = _stage(
        receipts, captures, DatasetKey("equity.quote.snapshot", "2.0", "1.0")
    )
    result = stage.execute(staged_captures)
    old_rows = list(QuoteSnapshotModel.objects.order_by("pk").values())
    with transaction.atomic():
        with pytest.raises(ValueError, match="existing natural key"):
            QuoteSnapshotRepository().append_new_batch(
                [replace(result.quotes[0], current_price=9.99)]
            )
    assert list(QuoteSnapshotModel.objects.order_by("pk").values()) == old_rows
    assert not CanonicalPublicationPointerModel.objects.exists()


@pytest.mark.django_db
def test_close_quote_append_rolls_back_if_authority_expires_before_commit():
    receipts, captures = _two_receipts()
    stage, inputs = _stage(
        receipts, captures, DatasetKey("equity.quote.snapshot", "2.0", "1.0"), expire=True
    )
    with pytest.raises(ValueError, match="quote_stage_authority_expired"):
        stage.execute(inputs)
    for model in (
        QuoteSnapshotModel,
        RawPayloadModel,
        RawAuditModel,
        SyncExecutionIdentityModel,
        SystemAuditEventModel,
        SystemAuditOutboxModel,
        CanonicalPublicationPointerModel,
    ):
        assert not model.objects.exists()
