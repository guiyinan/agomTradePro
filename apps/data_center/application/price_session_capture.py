"""Verify current unadjusted prices against the exact Tushare daily response."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from apps.data_center.application.price_response_capture import (
    TUSHARE_DAILY_AMOUNT_MULTIPLIER_TO_CNY,
    TUSHARE_DAILY_VOLUME_MULTIPLIER_TO_SHARES,
    _safe_decimal,
    _tushare_daily_amount_cny,
    _tushare_daily_volume_shares,
    bind_tushare_daily_price_source,
)
from apps.data_center.application.provider_response_payload import (
    ProviderResponsePayloadReference,
    RetainProviderResponsePayloadUseCase,
)
from apps.data_center.application.raw_landing import RawLandingRepositoryPort
from apps.data_center.domain.entities import PriceBar, RawAudit, raw_audit_content_hash
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.model_market_data import ModelDailyBar
from apps.data_center.domain.provider_response import (
    ProviderResponseCapture,
    parse_provider_response_json,
)
from apps.data_center.domain.raw_landing import RawPayload
from core.exceptions import DataFetchError
from shared.numeric import safe_float


def _mismatch() -> DataFetchError:
    return DataFetchError(
        "The target-session price facts differ from the original daily response.",
        code="PRICE_SESSION_CAPTURE_MISMATCH",
    )


def _matches_scaled_value(
    observed: float | None, raw: object, canonical: Decimal | int | None, multiplier: Decimal
) -> bool:
    """Accept the exact converted value or the existing mapper's binary multiplication."""
    if raw is None:
        return observed is None and canonical is None
    source = safe_float(raw)
    return (
        source is not None
        and canonical is not None
        and observed is not None
        and observed in (source * float(multiplier), float(canonical))
    )


def _session_rows(
    capture: ProviderResponseCapture, day: date, requested: set[str]
) -> dict[str, dict[str, object]]:
    return _daily_table(capture.payload_from_body(), day, requested)


def _daily_table(payload: object, day: date, requested: set[str]) -> dict[str, dict[str, object]]:
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise _mismatch()
    if payload["code"] != 0:
        raise DataFetchError(
            "Tushare rejected the target-session daily request.",
            code="TUSHARE_PROVIDER_REJECTED",
            details={"api_name": "daily", "provider_code": payload["code"]},
        )
    table = payload.get("data")
    if not isinstance(table, dict) or table.get("has_more", False) is not False:
        raise _mismatch()
    fields, items = table.get("fields"), table.get("items")
    if (
        not isinstance(fields, list)
        or not all(isinstance(x, str) and x.strip() == x and x for x in fields)
        or len(set(fields)) != len(fields)
        or not {"ts_code", "trade_date", "open", "high", "low", "close", "vol"}.issubset(fields)
        or not isinstance(items, list)
        or not 0 < len(items) < 6000
    ):
        raise _mismatch()
    if "count" in table:
        count = table["count"]
        if type(count) is not int or (
            count != len(items) and not (count == 0 and table.get("has_more") is False)
        ):
            raise _mismatch()
    selected: dict[str, dict[str, object]] = {}
    seen: set[str] = set()
    compact = day.strftime("%Y%m%d")
    for values in items:
        if not isinstance(values, list) or len(values) != len(fields):
            raise _mismatch()
        row = dict(zip(fields, values, strict=True))
        code = row["ts_code"]
        if (
            not isinstance(code, str)
            or not re.fullmatch(r"[0-9]{6}\.(?:SH|SZ|BJ)", code)
            or row["trade_date"] != compact
            or code in seen
        ):
            raise _mismatch()
        seen.add(code)
        if code in requested:
            selected[code] = row
    return selected


def replay_price_session(
    audit: RawAudit, raw: RawPayload, day: date
) -> dict[str, tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal | None]]:
    """Reopen a retained daily table and recheck its audited selection in canonical units."""
    codes: object = audit.extra.get("target_price_assets_v1")
    metadata: object = audit.extra.get("provider_response_payload_reference")
    if (
        not isinstance(codes, list)
        or not codes
        or not all(
            isinstance(code, str) and re.fullmatch(r"[0-9]{6}\.(?:SH|SZ|BJ)", code)
            for code in codes
        )
        or codes != sorted(set(codes))
        or not isinstance(metadata, dict)
    ):
        raise _mismatch()
    params = audit.request_params
    expected = {
        "start": day.isoformat(),
        "end": day.isoformat(),
        "provider_fetch_kind": "tushare_daily_adj_factor_session_batch",
        "provider_trade_date": day.isoformat(),
        "asset_count": len(codes),
        "asset_codes_sha256": hashlib.sha256(
            json.dumps(codes, separators=(",", ":")).encode()
        ).hexdigest(),
    }
    request_digest = hashlib.sha256(
        json.dumps(expected, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    reference = ProviderResponsePayloadReference.from_payload(metadata)
    if (
        audit.status != "ok"
        or not audit.redacted
        or audit.error_message
        or not audit.run_id
        or not audit.ingested_run_id
        or not audit.raw_audit_id
        or audit.capability != "historical_price"
        or audit.extra.get("source_type") != "tushare"
        or audit.content_hash != raw_audit_content_hash(audit)
        or params != expected
        or type(params.get("asset_count")) is not int
        or audit.request_params_hash != request_digest
        or reference.dataset_key != "equity.price.bar"
        or reference.provider_name != audit.provider_name
        or reference.payload_hash != audit.response_payload_hash
        or reference.run_id
        or not reference.original_body_retained
        or reference.retained_content_encoding != "exact_original_utf8_json"
        or not reference.verifies(raw)
        or raw.request_params != {"trade_date": day.strftime("%Y%m%d")}
        or raw.payload.get("api_name") != "daily"
        or not cn_market_session_close_utc(day)
        <= reference.response_completed_at
        <= audit.fetched_at
    ):
        raise _mismatch()
    # The session payload is content-addressed and may serve multiple ingestion runs.
    # Each run must carry its own exact audit and the same retained envelope.
    body: object = raw.payload.get("retained_response_json")
    if not isinstance(body, str) or len(body.encode()) != reference.body_size_bytes:
        raise _mismatch()
    selected = _daily_table(parse_provider_response_json(body.encode()), day, set(codes))
    if type(audit.row_count) is not int or audit.row_count != len(selected):
        raise _mismatch()
    result: dict[str, tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal | None]] = {}
    for code, row in selected.items():
        opening, high, low, close = (
            _safe_decimal(row[key]) for key in ("open", "high", "low", "close")
        )
        shares = _tushare_daily_volume_shares(row["vol"])
        amount = _tushare_daily_amount_cny(row.get("amount"))
        if (
            opening is None
            or high is None
            or low is None
            or close is None
            or not 0 < low <= min(opening, close) <= max(opening, close) <= high
            or shares is None
            or (amount is None and row.get("amount") is not None)
        ):
            raise _mismatch()
        result[code] = (opening, high, low, close, Decimal(shares), amount)
    return result


@dataclass(frozen=True, slots=True)
class CapturedPriceSession:
    """Original daily table used by one configured target-session model-market fetch."""

    provider_id: int
    provider_name: str
    trade_date: date
    capture: ProviderResponseCapture = field(repr=False)
    sensitive_values: tuple[str, ...] = field(default=(), repr=False)

    def bind_bars(
        self,
        *,
        provider_id: int,
        provider_name: str,
        source_type: str,
        trade_date: date,
        asset_codes: tuple[str, ...],
        rows: tuple[ModelDailyBar, ...],
    ) -> list[PriceBar]:
        """Bind only rows whose session, identity, prices and canonical units agree."""
        if (
            type(self.provider_id) is not int
            or self.provider_id != provider_id
            or self.provider_name != provider_name
            or self.trade_date != trade_date
            or source_type != "tushare"
            or not asset_codes
            or not all(
                isinstance(code, str) and re.fullmatch(r"[0-9]{6}\.(?:SH|SZ|BJ)", code)
                for code in asset_codes
            )
            or len(set(asset_codes)) != len(asset_codes)
        ):
            raise _mismatch()
        original = _session_rows(self.capture, trade_date, set(asset_codes))
        if len(rows) != len(original) or {bar.asset_code for bar in rows} != original.keys():
            raise _mismatch()
        return [self._verified_bar(row, original[row.asset_code], source_type) for row in rows]

    def _verified_bar(
        self, bar: ModelDailyBar, row: dict[str, object], source_type: str
    ) -> PriceBar:
        prices = tuple(_safe_decimal(row[key]) for key in ("open", "high", "low", "close"))
        model_prices = tuple(Decimal(str(x)) for x in (bar.open, bar.high, bar.low, bar.close))
        shares, amount = _tushare_daily_volume_shares(row["vol"]), _tushare_daily_amount_cny(
            row.get("amount")
        )
        if (
            bar.trade_date != self.trade_date
            or bar.source != source_type
            or prices != model_prices
            or any(
                x is None or not 0 < x < 10**14 or x != x.quantize(Decimal("0.0001"))
                for x in prices
            )
            or shares is None
            or shares >= 10**22
            or Decimal(str(float(shares))) != shares
            or not _matches_scaled_value(
                bar.volume, row["vol"], shares, TUSHARE_DAILY_VOLUME_MULTIPLIER_TO_SHARES
            )
            or not _matches_scaled_value(
                bar.amount, row.get("amount"), amount, TUSHARE_DAILY_AMOUNT_MULTIPLIER_TO_CNY
            )
            or (
                amount is not None
                and (
                    amount >= 10**22
                    or amount != amount.quantize(Decimal("0.01"))
                    or Decimal(str(float(amount))) != amount
                )
            )
        ):
            raise _mismatch()
        verified = PriceBar(
            asset_code=bar.asset_code,
            bar_date=bar.trade_date,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=float(shares),
            amount=None if amount is None else float(amount),
            source=source_type,
            fetched_at=self.capture.response_completed_at,
        )
        return bind_tushare_daily_price_source(verified, self.capture.body_sha256)

    def retain(self, repository: RawLandingRepositoryPort) -> ProviderResponsePayloadReference:
        """Retain and re-read the original daily bytes in the same transaction as the facts."""
        reference = RetainProviderResponsePayloadUseCase(repository).execute(
            self.capture,
            provider_name=self.provider_name,
            dataset_key="equity.price.bar",
            api_name="daily",
            request_params={"trade_date": self.trade_date.strftime("%Y%m%d")},
            sensitive_values=self.sensitive_values,
        )
        stored = repository.get_by_hash(reference.payload_hash)
        if stored is None or not reference.original_body_retained or not reference.verifies(stored):
            raise DataFetchError(
                "The original daily price response could not be verified in raw storage.",
                code="PRICE_SESSION_ORIGINAL_UNVERIFIED",
            )
        return reference
