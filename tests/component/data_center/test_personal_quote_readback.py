"""Isolated 24-member quote rehearsal with real persistence and a fixture pointer."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid5

import pytest

from apps.data_center.application import query_services
from apps.data_center.application.provider_response_payload import (
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.application.public_published_queries import get_published_latest_quote_payload
from apps.data_center.application.publication_sync_market import PublishQuoteSnapshotBatchUseCase
from apps.data_center.application.sync_use_cases import _BaseSyncUseCase, _build_sync_audit
from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.entities import QuoteSnapshot
from apps.data_center.domain.enums import AssetType
from apps.data_center.domain.raw_landing import raw_payload_record_digest
from apps.data_center.infrastructure.audited_sync_runtime import DjangoSyncExecutionIdentityIssuer
from apps.data_center.infrastructure.catalog_models import DatasetContractModel
from apps.data_center.infrastructure.control_plane_repositories import (
    CanonicalPublicationRepository,
    SyncExecutionIdentityRepository,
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
    retain = RetainProviderResponsePayloadUseCase(originals)
    identities = SyncExecutionIdentityRepository()
    issued = DjangoSyncExecutionIdentityIssuer(identities).issue(
        dataset_key=dataset.value, provider_name=_PROVIDER
    )
    frozen_identity_hash = issued.identity_hash
    execution = identities.get_by_identity_hash(frozen_identity_hash)
    assert execution == issued
    assert execution is not None
    assert len({execution.run_id, execution.ingested_run_id, execution.batch_id}) == 3
    quotes = []
    evidence = {}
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
        ref = retain.execute(
            capture,
            provider_name=_PROVIDER,
            dataset_key=dataset.value,
            api_name="ulist.np/get",
            request_params=receipt.params,
            run_id=execution.run_id,
        )
        audit = audits.log(
            replace(
                _build_sync_audit(
                    provider_name=_PROVIDER,
                    capability="realtime_quote",
                    request_params={
                        "asset_codes": [code],
                        "target_trade_date": receipt.session.isoformat(),
                    },
                    status="ok",
                    row_count=1,
                    latency_ms=3.0,
                    fetched_at=_END + timedelta(seconds=3),
                    run_id=execution.run_id,
                    ingested_run_id=execution.ingested_run_id,
                    extra={"source_type": "akshare"},
                ),
                response_payload_hash=ref.payload_hash,
            )
        )
        frozen_audit_reference = audit.exact_reference()
        reloaded_audit = audits.get_by_id(frozen_audit_reference.raw_audit_id)
        assert reloaded_audit is not None
        evidence[code] = (receipt, ref, kind, reloaded_audit, frozen_audit_reference)
        quotes.append(
            QuoteSnapshot(
                asset_code=code,
                snapshot_at=observed,
                fetched_at=_END,
                current_price=1.239,
                source="eastmoney",
                ingested_run_id=execution.ingested_run_id,
                contract_version=dataset.contract_version,
                schema_version=dataset.schema_version,
                extra={
                    "source_record_id": str(request_id),
                    "actual_source": "eastmoney",
                    "raw_payload_hash": ref.body_sha256,
                    "raw_payload_scope": "record_response_body",
                    "provider_response_payload_reference": ref.to_payload(),
                },
            )
        )
    quotes = _BaseSyncUseCase._normalize_fact_sources(
        quotes, source_type="akshare", provider_name=_PROVIDER
    )
    assert all(q.source == "akshare" and q.extra["actual_source"] == "eastmoney" for q in quotes)
    facts = QuoteSnapshotRepository()
    assert facts.bulk_upsert(quotes) == 24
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
