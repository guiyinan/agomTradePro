"""Append the three approved full-session selections in an already fenced transaction."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from uuid import UUID

from django.db import connections

from apps.data_center.application.personal_research_nav_execution import NavExecutionError, _require
from apps.data_center.application.provider_response_payload import (
    ProviderResponsePayloadReference,
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.application.research_close_tables import (
    CloseTableReceipt,
    DecodedTables,
    ResearchMultiple,
    _select,
)
from apps.data_center.application.research_table_settlement import (
    StoredRow,
    TableEvidence,
    TableMandate,
    TableSettlement,
)
from apps.data_center.application.sync_identity import (
    IssueSyncExecutionIdentityCommand,
    IssueSyncExecutionIdentityUseCase,
    SyncExecutionIdentity,
)
from apps.data_center.application.sync_transaction import DataFetchAuditWriter
from apps.data_center.application.sync_use_cases import _build_sync_audit
from apps.data_center.domain.entities import RawAudit, raw_audit_content_hash
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.provider_response import ProviderResponseCapture
from apps.data_center.infrastructure.audited_sync_runtime import DjangoSyncExecutionIdentityIssuer
from apps.data_center.infrastructure.control_plane_repositories import (
    SyncExecutionIdentityRepository,
)
from apps.data_center.infrastructure.fact_and_operational_models import ValuationFactModel
from apps.data_center.infrastructure.models import PriceBarModel
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.raw_landing_repositories import RawLandingRepository
from apps.data_center.infrastructure.tushare_replay_parser import (
    TUSHARE_MARKET_CAP_MULTIPLIER_TO_CNY,
    map_tushare_daily_basic_row,
)
from apps.data_center.infrastructure.tushare_response_capture_support import TushareResponseEvidence
from apps.data_center.infrastructure.valuation_fact_repository import ValuationFactRepository
from core.integration.data_center_audit import (
    AuditOutcome,
    DataFetchAuditObservation,
    SystemAuditEventOutboxCommit,
)


def _expected_audit(
    r: CloseTableReceipt,
    i: SyncExecutionIdentity,
    p: ProviderResponsePayloadReference,
    codes: tuple[str, ...],
    stamp: datetime,
) -> RawAudit:
    base = _build_sync_audit(
        i.provider_name,
        "valuation" if r.api_name == "daily_basic" else "historical_price",
        {"api_name": r.api_name, "trade_date": r.session_key, "fields": r.fields},
        "ok",
        len(codes),
        (r.completed_at - r.requested_at).total_seconds() * 1000,
        fetched_at=stamp,
        run_id=i.run_id,
        ingested_run_id=i.ingested_run_id,
        extra={
            "source_type": "tushare",
            "request_id": str(r.request_id),
            "egress_audit_id": r.egress_audit_id,
            "verified_request": r.sent_request_hash,
            "research_table_members_v1": list(codes),
            "provider_response_payload_reference": p.to_payload(),
        },
    )
    return replace(base, response_payload_hash=p.payload_hash, payload_size_bytes=p.body_size_bytes)


def _stored_price(
    m: TableMandate, slot: int, i: SyncExecutionIdentity, rows: DecodedTables
) -> tuple[PriceBarModel, ...]:
    dataset = m.scope.price
    return tuple(
        PriceBarModel(
            asset_code=x.code,
            bar_date=m.scope.session,
            freq="1d",
            adjustment="none",
            open=x.values.open,
            high=x.values.high,
            low=x.values.low,
            close=x.values.close,
            volume=x.values.volume,
            amount=x.values.amount,
            source="tushare",
            contract_version=dataset.contract_version,
            schema_version=dataset.schema_version,
            source_record_id=x.source_record_id,
            raw_payload_hash=m.scope.receipts[slot].body_sha256,
            ingested_run_id=UUID(i.ingested_run_id),
            quality_status="accepted",
            revision_number=1,
        )
        for x in rows.bars
        if x.slot == slot
    )


def _one_valuation(
    m: TableMandate,
    i: SyncExecutionIdentity,
    p: ProviderResponsePayloadReference,
    x: ResearchMultiple,
    row: dict[str, object],
    e: TushareResponseEvidence,
) -> ValuationFactModel:
    dataset = m.scope.valuation
    mapped = map_tushare_daily_basic_row(
        row,
        asset_code=x.code,
        source="tushare",
        provider_extra={
            "valuation_session_payload_id": p.payload_id,
            "provider_name": i.provider_name,
        },
        response_completed_at=p.response_completed_at,
        response_evidence=e,
    )
    if mapped is None:
        raise NavExecutionError("verified valuation failed production mapping")
    fact = ValuationFactModel(
        asset_code=x.code,
        val_date=m.scope.session,
        source="tushare",
        pe_ttm=x.pe_ttm,
        pe_static=None,
        pb=x.pb,
        ps_ttm=x.ps_ttm,
        market_cap=x.market_cap,
        float_market_cap=x.float_market_cap,
        dv_ratio=x.dv_ratio,
        observed_at=cn_market_session_close_utc(m.scope.session),
        fetched_at=p.response_completed_at,
        available_at=p.response_completed_at,
        contract_version=dataset.contract_version,
        schema_version=dataset.schema_version,
        extra=mapped.extra,
        source_record_id=x.source_record_id,
        raw_payload_hash=e.body_sha256,
        quality_status="accepted",
        revision_number=1,
        ingested_run_id=UUID(i.ingested_run_id),
    )
    _require(
        ValuationFactRepository._from_model(fact)
        == replace(mapped, ingested_run_id=i.ingested_run_id),
        "valuation mapper or canonical market cap differs",
    )
    return fact


def _stored_valuation(
    m: TableMandate,
    i: SyncExecutionIdentity,
    p: ProviderResponsePayloadReference,
    rows: DecodedTables,
    capture: ProviderResponseCapture,
) -> tuple[ValuationFactModel, ...]:
    _require(
        m.scope.market_cap_multiplier == TUSHARE_MARKET_CAP_MULTIPLIER_TO_CNY,
        "valuation unit differs",
    )
    e = TushareResponseEvidence(
        capture.body_sha256, capture.response_completed_at, response_capture=capture
    )
    selected = _select(
        m.scope, m.scope.receipts[2], capture, frozenset(x.code for x in rows.valuations)
    )
    return tuple(_one_valuation(m, i, p, x, selected[x.code], e) for x in rows.valuations)


def ensure_unused_tables(m: TableMandate) -> None:
    """Reject any existing same-day member before making a new reservation."""
    codes = [x.fund_code for x in m.book.pool.members]
    _require(
        not PriceBarModel.objects.using("default")
        .filter(bar_date=m.scope.session, asset_code__in=codes, freq="1d", adjustment="none")
        .exists()
        and not ValuationFactModel.objects.using("default")
        .filter(val_date=m.scope.session, asset_code__in=codes)
        .exists(),
        "previous research rows require exact read-only reconciliation",
    )


def stage_tables(
    m: TableMandate,
    captures: tuple[ProviderResponseCapture, ...],
    rows: DecodedTables,
    clock: Callable[[], datetime],
    writer: DataFetchAuditWriter,
) -> tuple[TableEvidence, ...]:
    """Insert new rows and canonical fetch events. The owning writer settles or rolls back."""
    issuer = DjangoSyncExecutionIdentityIssuer(SyncExecutionIdentityRepository())
    payloads = RawLandingRepository()
    audits = RawAuditRepository()
    _require(
        connections["default"].in_atomic_block
        and writer.database_alias == "default"
        and issuer.unit_of_work_key
        == payloads.unit_of_work_key
        == audits.unit_of_work_key
        == "django:default",
        "table transaction differs",
    )
    evidence = []
    for slot, (r, cap) in enumerate(zip(m.scope.receipts, captures, strict=True)):
        identity = IssueSyncExecutionIdentityUseCase(issuer).execute(
            IssueSyncExecutionIdentityCommand(
                dataset_key=r.dataset, provider_name=m.scope.provider_name
            )
        )
        ref = RetainProviderResponsePayloadUseCase(payloads).execute(
            cap,
            provider_name=m.scope.provider_name,
            dataset_key=r.dataset,
            api_name=r.api_name,
            request_params={"trade_date": r.session_key},
            run_id=identity.run_id,
        )
        _require(
            ref.original_body_retained is True and ref.body_sha256 == r.body_sha256,
            "incomplete research original",
        )
        if slot == 2:
            values = _stored_valuation(m, identity, ref, rows, cap)
            inserted = ValuationFactModel.objects.using("default").bulk_create(values)
            members = tuple(StoredRow(v.asset_code, v.pk, v.fetched_at) for v in inserted)
        else:
            prices = _stored_price(m, slot, identity, rows)
            bars = PriceBarModel.objects.using("default").bulk_create(prices)
            members = tuple(StoredRow(b.asset_code, b.pk, b.fetched_at) for b in bars)
        recorded = clock()
        audit = _expected_audit(r, identity, ref, tuple(x.code for x in members), recorded)
        stored = audits.log(audit).exact_reference()
        _require(raw_audit_content_hash(audit) == stored.content_hash, "original audit drift")
        result = writer.write(
            DataFetchAuditObservation(
                provider_key=identity.provider_name,
                capability=audit.capability,
                dataset_key=r.dataset,
                run_id=identity.run_id,
                ingested_run_id=identity.ingested_run_id,
                raw_audit_id=stored.raw_audit_id,
                raw_audit_version=stored.version,
                raw_audit_content_hash=stored.content_hash,
                row_count=len(members),
                outcome=AuditOutcome.SUCCESS,
                occurred_at=r.completed_at,
                recorded_at=recorded,
                observed_at=cn_market_session_close_utc(m.scope.session),
            )
        )
        if type(result) is not SystemAuditEventOutboxCommit:
            raise NavExecutionError("research table event or outbox missing")
        evidence.append(TableEvidence(identity, ref, stored, result, members))
    return tuple(evidence)


def _matches(
    actual: PriceBarModel | ValuationFactModel,
    expected: PriceBarModel | ValuationFactModel,
    receipt: StoredRow,
) -> bool:
    if (
        type(actual) is not type(expected)
        or actual.asset_code != receipt.code
        or actual.pk != receipt.primary_key
        or actual.fetched_at != receipt.fetched_at
    ):
        return False
    for item in expected._meta.concrete_fields:
        if item.primary_key or (type(expected) is PriceBarModel and item.name == "fetched_at"):
            continue
        if getattr(actual, item.attname) != getattr(expected, item.attname):
            return False
    return True


def verify_table_rows(
    m: TableMandate, s: TableSettlement, captures: tuple[ProviderResponseCapture, ...]
) -> None:
    """Verify the selected facts, source, exact raw audit, full bytes and three identities."""
    for slot, (r, x, cap) in enumerate(zip(m.scope.receipts, s.evidence, captures, strict=True)):
        i = x.identity
        p = x.payload
        raw = RawLandingRepository().get_by_id(p.payload_id)
        audit = RawAuditRepository().get_by_id(x.audit.raw_audit_id)
        expected = _expected_audit(
            r, i, p, tuple(y.code for y in x.members), x.pair.event.recorded_at
        )
        _require(
            SyncExecutionIdentityRepository().get_by_identity_hash(i.identity_hash) == i
            and raw is not None
            and p.verifies(raw)
            and raw.run_id == i.run_id
            and raw.request_params == {"trade_date": r.session_key}
            and raw.payload.get("api_name") == r.api_name
            and raw.payload.get("retained_response_json") == cap.body.decode("utf8")
            and raw.fetched_at == r.completed_at
            and audit is not None
            and audit.exact_reference() == x.audit
            and raw_audit_content_hash(expected)
            == raw_audit_content_hash(audit)
            == x.audit.content_hash,
            "table source or fetch audit differs",
        )
        if slot == 2:
            vals = _stored_valuation(m, i, p, s.decoded, cap)
            val_rows = list(
                ValuationFactModel.objects.using("default")
                .filter(ingested_run_id=i.ingested_run_id)
                .order_by("asset_code", "pk")[:15]
            )
            _require(
                len(val_rows) == 14
                and all(
                    _matches(row, v, proof)
                    for row, v, proof in zip(val_rows, vals, x.members, strict=True)
                ),
                "valuation rows differ from the original daily_basic response",
            )
        else:
            bars = _stored_price(m, slot, i, s.decoded)
            price_rows = list(
                PriceBarModel.objects.using("default")
                .filter(ingested_run_id=i.ingested_run_id)
                .order_by("asset_code", "pk")[:15]
            )
            _require(
                len(price_rows) == len(bars)
                and all(
                    _matches(row, b, proof)
                    for row, b, proof in zip(price_rows, bars, x.members, strict=True)
                ),
                "price rows differ from their original stock or fund table",
            )
