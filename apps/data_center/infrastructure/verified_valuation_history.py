"""Read exact daily valuation values from evidence already held by Data Center."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from hashlib import sha256

from django.db import transaction
from django.db.models import Q

from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import raw_audit_content_hash
from apps.data_center.domain.market_time import CN_MARKET_TIMEZONE, cn_market_session_close_utc
from apps.data_center.domain.raw_landing import raw_payload_record_digest
from apps.data_center.domain.valuation_history import (
    ValuationCapture,
    ValuationSelection,
    VerifiedValuationDay,
    valuation_reference_digest,
)
from core.exceptions import InvalidInputError
from shared.date_utils import parse_known_offset_datetime
from shared.numeric import safe_float

from .models import ValuationFactModel
from .provider_state_repositories import RawAuditRepository
from .publication_fact_evidence import publication_fact_reference_for_dataset
from .published_fact_versions import latest_fact_revisions
from .raw_landing_repositories import RawLandingRepository

_REPORT = "RPT_VALUEANALYSIS_DET"
_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_FIELDS = ("PE_TTM", "PE_LAR", "PB_MRQ", "TOTAL_MARKET_CAP", "CLOSE_PRICE", "TOTAL_SHARES")


@dataclass(frozen=True)
class _Capture:
    payload_id: str
    received: datetime
    rows: dict[date, tuple[int, dict[str, object]]]


def _check(valid: bool, reason: str) -> None:
    if not valid:
        raise InvalidInputError("valuation_history_" + reason)


def _distinct(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    _check(len(result) == len(pairs), "duplicate_field")
    return result


def _digest(value: object) -> str:
    return sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _capture(query: ValuationSelection, pin: ValuationCapture) -> _Capture:
    raw = RawLandingRepository().get_by_hash(pin.body_hash)
    audit = RawAuditRepository().get_by_id(pin.audit.raw_audit_id)
    if raw is None or audit is None:
        raise InvalidInputError("valuation_history_missing_capture")
    _check(
        raw_payload_record_digest(raw) == pin.landing_digest
        and audit.exact_reference() == pin.audit
        and raw_audit_content_hash(audit) == pin.audit.content_hash,
        "digest",
    )
    _check(
        raw.provider_name == audit.provider_name == query.source == "eastmoney"
        and raw.dataset_key == audit.capability == "valuation"
        and audit.status == "ok"
        and raw.run_id == audit.run_id
        and audit.extra.get("valuation_session_payload_id") == raw.payload_id
        and raw.parser_version == audit.parser_version == "eastmoney-history-evid01.v1",
        "provenance",
    )
    body = raw.payload["body_utf8"]
    receipt = raw.payload["receipt"]
    _check(isinstance(body, str) and isinstance(receipt, dict), "payload")
    data_bytes = body.encode("utf-8")
    _check(
        receipt["status"] == 200
        and receipt["sha256"]
        == pin.body_hash
        == audit.response_payload_hash
        == sha256(data_bytes).hexdigest()
        and len(data_bytes)
        == receipt["length"]
        == raw.payload_size_bytes
        == audit.payload_size_bytes,
        "body",
    )
    params = receipt["params"]
    _check(
        receipt["url"] == _URL
        and params["reportName"] == _REPORT
        and params["columns"] == "ALL"
        and params["filter"] == f'(SECURITY_CODE="{query.asset_code.split(".")[0]}")'
        and raw.request_params == audit.request_params == {"endpoint": _URL, **params}
        and audit.request_params_hash == _digest(raw.request_params),
        "request",
    )
    try:
        received = parse_known_offset_datetime(receipt["response_completed_at"])
    except (TypeError, ValueError) as exc:
        raise InvalidInputError("valuation_history_receipt_time") from exc
    _check(received == raw.fetched_at == audit.fetched_at <= query.cutoff, "receipt_time")
    doc = json.loads(body, parse_float=Decimal, object_pairs_hook=_distinct)
    items = doc["result"]["data"]
    _check(
        doc["success"] is True
        and doc["code"] == 0
        and isinstance(items, list)
        and len(items) == audit.row_count > 0
        and _digest(sorted(items[0])) == raw.schema_fingerprint == audit.schema_fingerprint,
        "response",
    )
    rows: dict[date, tuple[int, dict[str, object]]] = {}
    for i, r in enumerate(items):
        t = date.fromisoformat(r["TRADE_DATE"][:10])
        _check(
            r["SECUCODE"] == query.asset_code
            and r["SECURITY_CODE"] == query.asset_code.split(".")[0]
            and r["TRADE_DATE"] == f"{t} 00:00:00"
            and t not in rows,
            "source_key",
        )
        rows[t] = (i, r)
    return _Capture(raw.payload_id, received, rows)


def _number(value: object) -> Decimal:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, Decimal))
        or not Decimal(value).is_finite()
    ):
        raise InvalidInputError("valuation_history_number")
    return Decimal(value)


def _ratio(value: object, stored: Decimal | None) -> float | None:
    if value is None and stored is None:
        return None
    exact = _number(value)
    number = safe_float(exact)
    if (
        number is None
        or Decimal(str(number)) != exact
        or exact.quantize(Decimal(".0001"), rounding=ROUND_HALF_EVEN) != stored
    ):
        raise InvalidInputError("valuation_history_precision")
    return number


def _day(
    m: ValuationFactModel, pin: ValuationCapture, source: _Capture, ref: PublicationFactReference
) -> VerifiedValuationDay | None:
    t = m.val_date
    index, r = source.rows[t]
    extra = m.extra
    _check(
        m.observed_at == cn_market_session_close_utc(t) <= source.received
        and m.available_at == m.fetched_at == source.received
        and m.quality_status == "accepted",
        "clocks_or_quality",
    )
    _check(
        m.source_record_id == f"{m.source}:{_REPORT}:{m.asset_code}:{t:%Y%m%d}:{pin.body_hash[:16]}"
        and str(m.ingested_run_id) == pin.audit.ingested_run_id
        and extra["valuation_session_payload_id"] == source.payload_id
        and extra["source_row_index"] == index
        and extra["source_values"] == {k: str(r[k]) for k in _FIELDS},
        "row",
    )
    pb = _ratio(r["PB_MRQ"], m.pb)
    if pb is None or pb <= 0:
        raise InvalidInputError("valuation_history_pb")
    ttm = _ratio(r["PE_TTM"], m.pe_ttm)
    static = _ratio(r["PE_LAR"], m.pe_static)
    pe = ttm if ttm is not None else static
    if r["TOTAL_MARKET_CAP"] is None and m.market_cap is None:
        return None
    cap = _number(r["TOTAL_MARKET_CAP"])
    price = _number(r["CLOSE_PRICE"])
    shares = _number(r["TOTAL_SHARES"])
    _check(price > 0 and shares > 0 and price * shares == cap == m.market_cap, "market_cap")
    if pe is None:
        return None
    return VerifiedValuationDay(t, pe, pb, "pe_ttm" if ttm is not None else "pe_static", ref)


def _visible_models(selection: ValuationSelection) -> list[ValuationFactModel]:
    cutoff = selection.cutoff
    _check(
        cutoff.utcoffset() is not None
        and cutoff <= datetime.now(UTC)
        and selection.source == "eastmoney"
        and bool(selection.captures),
        "scope",
    )
    end = cutoff.astimezone(CN_MARKET_TIMEZONE).date()
    scope = Q(
        asset_code=selection.asset_code,
        source=selection.source,
        val_date__range=(selection.start, end),
    )
    _check(
        not ValuationFactModel.objects.filter(scope)
        .filter(Q(observed_at=None) | Q(available_at=None))
        .exists(),
        "unknown_time",
    )
    chosen = latest_fact_revisions(
        ValuationFactModel,
        ("asset_code", "val_date", "source"),
        within=scope & Q(observed_at__lte=cutoff, available_at__lte=cutoff, fetched_at__lte=cutoff),
    )
    return list(chosen.order_by("val_date"))


@transaction.atomic
def resolve_valuation_selection(
    scope: ValuationSelection, expected_reference_digest: str
) -> ValuationSelection:
    """Rehydrate only the previously reviewed set. Never auto-enrol a new revision."""
    _check(not scope.references, "unexpected_references")
    refs = tuple(
        publication_fact_reference_for_dataset(row, dataset_key="equity.valuation.fact")
        for row in _visible_models(scope)
    )
    _check(
        bool(refs) and valuation_reference_digest(refs) == expected_reference_digest,
        "reference_set",
    )
    return replace(scope, references=refs)


@transaction.atomic
def read_verified_history(selection: ValuationSelection) -> tuple[VerifiedValuationDay, ...]:
    """Choose by visibility first. A broken winning revision never falls back to an older one."""
    _check(bool(selection.references), "scope")
    models = _visible_models(selection)
    refs = {v.fact_pk: v for v in selection.references}
    pins = {v.body_hash: v for v in selection.captures}
    _check(
        len(models) == len(refs) == len(selection.references)
        and len(pins) == len(selection.captures)
        and set(pins) == {m.raw_payload_hash for m in models},
        "coverage",
    )
    try:
        sources = {k: _capture(selection, v) for k, v in pins.items()}
        days = []
        for m in models:
            ref = publication_fact_reference_for_dataset(m, dataset_key="equity.valuation.fact")
            _check(ref == refs.get(str(m.pk)), "revision")
            day = _day(m, pins[m.raw_payload_hash], sources[m.raw_payload_hash], ref)
            if day is not None:
                days.append(day)
        return tuple(days)
    except (
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        AttributeError,
        InvalidOperation,
        OverflowError,
    ) as exc:
        raise InvalidInputError("valuation_history_evidence_invalid") from exc
