"""Stage already authenticated single-security close responses as one append-only batch.

This module has no transport, scheduler, publisher or default composition.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from apps.data_center.application.provider_response_payload import (
    ProviderResponsePayloadReference,
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.application.sync_identity import (
    IssueSyncExecutionIdentityCommand,
    IssueSyncExecutionIdentityUseCase,
    SyncExecutionIdentity,
    SyncExecutionIdentityIssuer,
)
from apps.data_center.application.sync_transaction import (
    DataCenterSyncClock,
    DataCenterSyncUnitOfWork,
    DataCenterSyncUnitOfWorkParticipant,
    DataFetchAuditWriter,
)
from apps.data_center.application.sync_use_cases import _build_sync_audit
from apps.data_center.domain.contracts import DatasetKey
from apps.data_center.domain.entities import (
    QuoteSnapshot,
    RawAudit,
    RawAuditReference,
    raw_audit_content_hash,
)
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    ProviderResponseTransport,
)
from apps.data_center.domain.raw_landing import RawPayload
from core.integration.data_center_audit import AuditOutcome, DataFetchAuditObservation
from shared.numeric import safe_float

_DATASET = "equity.quote.snapshot"
_HOST = "push2.eastmoney.com"


@dataclass(frozen=True, slots=True)
class QuoteAudit:
    """One persisted row from the independent egress audit query."""

    request_id: UUID
    provider_id: int
    dataset_key: str
    target_host: str
    deployment_region: str
    rule_id: int | None
    egress_id: int | None
    attempt: int
    outcome: str
    error_code: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CloseQuoteReceipt:
    """Authenticated request intent, transport receipt and all matching audit rows."""

    asset_code: str = field(repr=False)
    session: date
    provider_id: int
    provider: str
    dataset: str
    endpoint: str
    params: Mapping[str, str] = field(repr=False)
    request_id: UUID
    attempts: int
    requested_at: datetime
    completed_at: datetime
    body_sha256: str
    audits: tuple[QuoteAudit, ...]


@dataclass(frozen=True, slots=True)
class CloseObservation:
    """Exact comparison values only, without execution or publication status."""

    price: Decimal
    observed_at: datetime


def _check(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def close_quote_params(code: str) -> dict[str, str]:
    """Describe exactly one unscaled ulist quote without fallback or other symbols."""
    _check(
        isinstance(code, str) and re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code) is not None,
        "quote_invalid_code",
    )
    market = "1" if code.endswith(".SH") else "0"
    return {"secids": f"{market}.{code[:6]}", "fields": "f2,f12,f13,f124", "fltt": "2", "invt": "2"}


def _verify_request(cap: ProviderResponseCapture, r: CloseQuoteReceipt, cutoff: datetime) -> None:
    _check(
        type(cap) is ProviderResponseCapture and type(r) is CloseQuoteReceipt,
        "quote_invalid_receipt",
    )
    cap.__post_init__()
    _check(
        cap.transport is ProviderResponseTransport.EGRESS
        and cap.status_code == 200
        and cap.body_sha256 == r.body_sha256
        and cap.response_completed_at == r.completed_at,
        "quote_transport_mismatch",
    )
    _check(
        r.provider == "akshare"
        and type(r.provider_id) is int
        and r.provider_id > 0
        and r.dataset == _DATASET
        and r.endpoint == f"https://{_HOST}/api/qt/ulist.np/get"
        and r.params == close_quote_params(r.asset_code)
        and type(r.request_id) is UUID
        and r.request_id.int > 0
        and type(r.attempts) is int
        and r.attempts == 1,
        "quote_request_mismatch",
    )
    _check(type(r.audits) is tuple and len(r.audits) == 1, "quote_audit_count")
    audit = r.audits[0]
    _check(
        type(audit) is QuoteAudit
        and audit.request_id == r.request_id
        and type(audit.provider_id) is int
        and audit.provider_id == r.provider_id
        and audit.dataset_key == _DATASET
        and audit.target_host == _HOST
        and audit.deployment_region == "demo-vps"
        and type(audit.attempt) is int
        and audit.attempt == 1
        and audit.outcome == "success"
        and audit.error_code == "",
        "quote_audit_mismatch",
    )
    # The transport evaluates routing again after preview. Only the audited
    # attempt can confirm the approved direct path without a routing rule.
    _check(audit.rule_id is None and audit.egress_id is None, "quote_audit_route")
    _check(
        type(r.session) is date
        and all(
            type(t) is datetime and t.utcoffset() is not None
            for t in (r.requested_at, r.completed_at, audit.created_at, cutoff)
        )
        and cn_market_date_from_observation(cutoff) == r.session
        and cn_market_session_close_utc(r.session)
        <= r.requested_at
        <= r.completed_at
        <= audit.created_at
        <= cutoff,
        "quote_request_clock",
    )


def review_close_quote(
    capture: ProviderResponseCapture, receipt: CloseQuoteReceipt, *, cutoff: datetime
) -> CloseObservation:
    """Decode one strict original and keep the per-security provider epoch second."""
    _verify_request(capture, receipt, cutoff)
    raw = capture.payload_from_body()
    if not isinstance(raw, dict) or type(raw.get("rc")) is not int or raw["rc"] != 0:
        raise ValueError("quote_provider_error")
    data = raw.get("data")
    if not isinstance(data, dict) or type(data.get("total")) is not int or data["total"] != 1:
        raise ValueError("quote_response_count")
    rows = data.get("diff")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("quote_response_shape")
    row = rows[0]
    _check(
        row.get("f12") == receipt.asset_code[:6]
        and type(row.get("f13")) is int
        and f"{row['f13']}.{row['f12']}" == receipt.params["secids"],
        "quote_response_identity",
    )
    price, clock = row.get("f2"), row.get("f124")
    if isinstance(price, bool) or not isinstance(price, (int, Decimal)) or price <= 0:
        raise ValueError("quote_price")
    numeric = safe_float(price)
    if numeric is None or numeric <= 0 or Decimal(str(numeric)) != Decimal(price):
        raise ValueError("quote_price")
    if type(clock) is not int:
        raise ValueError("quote_clock_missing")
    try:
        observed = datetime.fromtimestamp(clock, tz=UTC)
    except (OSError, OverflowError, ValueError):
        raise ValueError("quote_clock_range") from None
    _check(
        cn_market_session_close_utc(receipt.session) <= observed <= receipt.completed_at,
        "quote_not_session_close",
    )
    return CloseObservation(Decimal(price), observed)


@dataclass(frozen=True, slots=True, repr=False)
class FrozenCloseBatch:
    """Independent authority snapshot for an already acquired, code-ordered batch."""

    provider_id: int
    provider_name: str
    dataset: DatasetKey
    session: date
    asset_codes: frozenset[str]
    receipts: tuple[CloseQuoteReceipt, ...]


@dataclass(frozen=True, slots=True, repr=False)
class StagedCloseBatch:
    """Committed collection references only. No publication or activation is performed."""

    identity: SyncExecutionIdentity
    quotes: tuple[QuoteSnapshot, ...]
    payloads: tuple[ProviderResponsePayloadReference, ...]
    audits: tuple[RawAuditReference, ...]


@dataclass(frozen=True, slots=True, repr=False)
class StagedQuoteOriginals:
    """Aligned execution, fact, payload and raw audit for each physical response."""

    identities: tuple[SyncExecutionIdentity, ...]
    quotes: tuple[QuoteSnapshot, ...]
    payloads: tuple[ProviderResponsePayloadReference, ...]
    audits: tuple[RawAuditReference, ...]


class _Facts(DataCenterSyncUnitOfWorkParticipant, Protocol):
    def append_new_batch(self, quotes: list[QuoteSnapshot]) -> int:
        """Append only absent natural keys in the active transaction."""
        ...


class _Originals(DataCenterSyncUnitOfWorkParticipant, Protocol):
    def save(self, payload: RawPayload) -> RawPayload:
        """Persist an immutable original or fail on conflict."""
        ...

    def get_by_id(self, payload_id: str) -> RawPayload | None:
        """Read exactly one original in the same transaction."""
        ...


class _Audits(DataCenterSyncUnitOfWorkParticipant, Protocol):
    def log(self, audit: RawAudit) -> RawAudit:
        """Persist a fetch audit and return its content-bound identity."""
        ...

    def get_by_id(self, raw_audit_id: str) -> RawAudit | None:
        """Reopen the exact audit in the caller's transaction."""
        ...


class _Issuer(DataCenterSyncUnitOfWorkParticipant, SyncExecutionIdentityIssuer, Protocol):
    pass


def _review_batch(
    scope: FrozenCloseBatch, captures: tuple[ProviderResponseCapture, ...], now: datetime
) -> tuple[CloseObservation, ...]:
    _check(
        type(scope) is FrozenCloseBatch
        and type(scope.provider_id) is int
        and scope.provider_id > 0
        and type(scope.provider_name) is str
        and 0 < len(scope.provider_name) <= 100
        and scope.provider_name == scope.provider_name.strip()
        and type(scope.dataset) is DatasetKey
        and scope.dataset.value == _DATASET
        and type(scope.session) is date
        and type(scope.asset_codes) is frozenset
        and bool(scope.asset_codes)
        and type(scope.receipts) is tuple
        and type(captures) is tuple
        and len(scope.asset_codes) == len(captures) == len(scope.receipts),
        "quote_stage_scope",
    )
    observations = []
    seen: set[UUID] = set()
    for code, receipt, capture in zip(
        sorted(scope.asset_codes), scope.receipts, captures, strict=True
    ):
        obs = review_close_quote(capture, receipt, cutoff=now)
        _check(
            receipt.asset_code == code
            and receipt.session == scope.session
            and receipt.provider_id == scope.provider_id
            and receipt.request_id not in seen,
            "quote_stage_member",
        )
        seen.add(receipt.request_id)
        observations.append(obs)
    return tuple(observations)


class StageCloseQuoteBatch:
    """Stage one fully verified response per member without fetching or publishing.

    Only compose with an independent authority for the frozen scope, active
    provider and contract, open calendars, approved request ledger and queried
    egress audits. No UI, scheduled job or default production binding is provided.
    """

    def __init__(
        self,
        *,
        authorize: Callable[[datetime], FrozenCloseBatch],
        clock: DataCenterSyncClock,
        unit_of_work: DataCenterSyncUnitOfWork,
        issuer: _Issuer,
        facts: _Facts,
        payloads: _Originals,
        audits: _Audits,
        writer: DataFetchAuditWriter,
    ) -> None:
        self._authorize = authorize
        self._clock = clock
        self._unit = unit_of_work
        self._issuer = issuer
        self._facts = facts
        self._payloads = payloads
        self._audits = audits
        self._writer = writer
        self._retainer = RetainProviderResponsePayloadUseCase(payloads)

    def execute(self, captures: tuple[ProviderResponseCapture, ...]) -> StagedCloseBatch:
        """Recheck authority inside the UOW and roll back every member on any failure."""
        stored = self._stage(captures, separate=False)
        return StagedCloseBatch(stored.identities[0], stored.quotes, stored.payloads, stored.audits)

    def execute_for_research(
        self, captures: tuple[ProviderResponseCapture, ...]
    ) -> StagedQuoteOriginals:
        """Give every retained response its own ingestion identity in one atomic batch."""
        return self._stage(captures, separate=True)

    def _stage(
        self, captures: tuple[ProviderResponseCapture, ...], *, separate: bool
    ) -> StagedQuoteOriginals:
        key = self._unit.unit_of_work_key
        _check(
            key == "django:default"
            and self._writer.database_alias == "default"
            and self._issuer.unit_of_work_key == self._facts.unit_of_work_key == key
            and self._audits.unit_of_work_key == self._payloads.unit_of_work_key == key,
            "quote_stage_transaction",
        )
        started = self._clock.now()
        scope = self._authorize(started)
        _review_batch(scope, captures, started)
        # Detach the transport mappings before the authority is queried again.
        scope = replace(
            scope, receipts=tuple(replace(r, params=dict(r.params)) for r in scope.receipts)
        )
        with self._unit.atomic():
            now = self._clock.now()
            _check(
                now >= started and self._authorize(now) == scope, "quote_stage_authority_changed"
            )
            observations = _review_batch(scope, captures, now)
            issue = IssueSyncExecutionIdentityUseCase(self._issuer)
            command = IssueSyncExecutionIdentityCommand(
                dataset_key=_DATASET, provider_name=scope.provider_name
            )
            issued = tuple(issue.execute(command) for _ in range(len(captures) if separate else 1))
            identifiers: set[UUID] = set()
            for identity in issued:
                identity.__post_init__()
                identifiers.update(
                    UUID(x) for x in (identity.run_id, identity.ingested_run_id, identity.batch_id)
                )
            _check(
                len(identifiers) == 3 * len(issued) and all(x.int for x in identifiers),
                "quote_stage_identity",
            )
            identities = issued if separate else issued * len(captures)
            refs = tuple(
                self._retain(scope, identity, receipt, capture)
                for identity, receipt, capture in zip(
                    identities, scope.receipts, captures, strict=True
                )
            )
            quotes = tuple(
                _quote(scope, identity, receipt, obs, ref)
                for identity, receipt, obs, ref in zip(
                    identities, scope.receipts, observations, refs, strict=True
                )
            )
            count = self._facts.append_new_batch(list(quotes))
            _check(type(count) is int and count == len(quotes), "quote_stage_partial")
            recorded = self._clock.now()
            _check(
                recorded >= now and cn_market_date_from_observation(recorded) == scope.session,
                "quote_stage_clock",
            )
            audits = tuple(
                self._record(identity, ordinal, receipt, ref, obs, recorded)
                for ordinal, (identity, receipt, ref, obs) in enumerate(
                    zip(identities, scope.receipts, refs, observations, strict=True)
                )
            )
            _check(len({a.raw_audit_id for a in audits}) == len(quotes), "quote_stage_audit_reuse")
            finished = self._clock.now()
            _check(
                finished >= recorded
                and cn_market_date_from_observation(finished) == scope.session
                and self._authorize(finished) == scope,
                "quote_stage_authority_expired",
            )
        return StagedQuoteOriginals(identities, quotes, refs, audits)

    def _retain(
        self,
        scope: FrozenCloseBatch,
        identity: SyncExecutionIdentity,
        receipt: CloseQuoteReceipt,
        capture: ProviderResponseCapture,
    ) -> ProviderResponsePayloadReference:
        ref = self._retainer.execute(
            capture,
            provider_name=scope.provider_name,
            dataset_key=_DATASET,
            api_name="ulist.np/get",
            request_params=receipt.params,
            run_id=identity.run_id,
        )
        row = self._payloads.get_by_id(ref.payload_id)
        _check(
            type(row) is RawPayload
            and ref.original_body_retained
            and ref.verifies(row)
            and row.run_id == identity.run_id
            and row.provider_name == scope.provider_name
            and row.dataset_key == _DATASET
            and row.request_params == receipt.params
            and row.fetched_at == receipt.completed_at
            and ref.body_sha256 == receipt.body_sha256
            and row.payload.get("retained_response_json") == capture.body.decode("utf-8"),
            "quote_stage_retention",
        )
        return ref

    def _record(
        self,
        identity: SyncExecutionIdentity,
        ordinal: int,
        receipt: CloseQuoteReceipt,
        ref: ProviderResponsePayloadReference,
        obs: CloseObservation,
        recorded: datetime,
    ) -> RawAuditReference:
        audit = _build_sync_audit(
            identity.provider_name,
            "realtime_quote",
            {"asset_codes": [receipt.asset_code], "target_trade_date": receipt.session.isoformat()},
            "ok",
            1,
            (receipt.completed_at - receipt.requested_at).total_seconds() * 1000,
            fetched_at=recorded,
            run_id=identity.run_id,
            ingested_run_id=identity.ingested_run_id,
            extra={"source_type": receipt.provider, "request_id": str(receipt.request_id)},
        )
        expected = replace(audit, response_payload_hash=ref.payload_hash)
        persisted = self._audits.log(expected)
        reference = persisted.exact_reference()
        _check(
            re.fullmatch(r"[1-9][0-9]*", reference.raw_audit_id) is not None
            and raw_audit_content_hash(expected) == reference.content_hash
            and raw_audit_content_hash(persisted) == reference.content_hash
            and self._audits.get_by_id(reference.raw_audit_id) == persisted,
            "quote_stage_audit_mismatch",
        )
        self._writer.write(
            DataFetchAuditObservation(
                provider_key=identity.provider_name,
                capability="realtime_quote",
                dataset_key=_DATASET,
                run_id=identity.run_id,
                ingested_run_id=identity.ingested_run_id,
                raw_audit_id=reference.raw_audit_id,
                raw_audit_version=reference.version,
                raw_audit_content_hash=reference.content_hash,
                outcome=AuditOutcome.SUCCESS,
                row_count=1,
                occurred_at=receipt.completed_at,
                recorded_at=recorded,
                observed_at=obs.observed_at,
                slice_ordinal=ordinal,
            )
        )
        return reference


def _quote(
    scope: FrozenCloseBatch,
    identity: SyncExecutionIdentity,
    receipt: CloseQuoteReceipt,
    obs: CloseObservation,
    ref: ProviderResponsePayloadReference,
) -> QuoteSnapshot:
    price = safe_float(obs.price)
    if price is None or Decimal(str(price)) != obs.price:
        raise ValueError("quote_price")
    return QuoteSnapshot(
        asset_code=receipt.asset_code,
        snapshot_at=obs.observed_at,
        fetched_at=receipt.completed_at,
        current_price=price,
        source=receipt.provider,
        ingested_run_id=identity.ingested_run_id,
        contract_version=scope.dataset.contract_version,
        schema_version=scope.dataset.schema_version,
        extra={
            "source_type": receipt.provider,
            "provider_name": scope.provider_name,
            "actual_source": "eastmoney",
            "source_record_id": str(receipt.request_id),
            "raw_payload_hash": ref.body_sha256,
            "raw_payload_scope": "record_response_body",
            "provider_response_payload_reference": ref.to_payload(),
        },
    )
