"""Read a Tushare valuation session directly from the captured daily_basic body."""

from __future__ import annotations

from datetime import date
from typing import Protocol, cast

from apps.data_center.application.valuation_session_capture import CapturedValuationSession
from apps.data_center.domain.entities import ProviderConfig, ValuationFact
from apps.data_center.domain.rules import normalize_asset_code
from apps.data_center.infrastructure.tushare_client import (
    TushareResponseEvidence,
    _check_query_response_code,
    _validated_provider_table,
    create_tushare_pro_client,
)
from apps.data_center.infrastructure.tushare_replay_parser import map_tushare_daily_basic_row
from core.exceptions import TushareError


class _DailyBasicClient(Protocol):
    """The full-market daily_basic endpoint used by current valuation sync."""

    def daily_basic(self, *, trade_date: str) -> object:
        """Return the single full-market session table and its response evidence."""
        ...


def fetch_tushare_valuation_session_with_capture(
    config: ProviderConfig,
    *,
    asset_codes: list[str],
    target_trade_date: date,
    deployment_region: str,
    request_mode: str | None,
) -> CapturedValuationSession:
    """Map in-scope rows from the original response without an additional provider request."""
    if type(config.id) is not int or config.id <= 0:
        raise TushareError(
            "The valuation provider needs a persisted identity.", code="VALUATION_PROVIDER_INVALID"
        )
    requested = {normalize_asset_code(code, "tushare") for code in asset_codes}
    if not requested or "" in requested:
        raise TushareError(
            "Invalid valuation session scope.", code="VALUATION_SESSION_SCOPE_INVALID"
        )
    client = cast(
        _DailyBasicClient,
        create_tushare_pro_client(
            token=config.api_key,
            http_url=config.http_url,
            request_mode=request_mode,
            provider_id=config.id,
            deployment_region=deployment_region,
            dataset_key="equity.valuation.fact",
            capture_provider_responses=True,
        ),
    )
    day = target_trade_date.strftime("%Y%m%d")
    evidence = getattr(client.daily_basic(trade_date=day), "response_evidence", None)
    if not isinstance(evidence, TushareResponseEvidence) or evidence.response_capture is None:
        raise TushareError(
            "The original daily_basic response is missing.",
            code="TUSHARE_PROVIDER_RESPONSE_CAPTURE_UNAVAILABLE",
        )
    capture = evidence.response_capture
    payload = capture.payload_from_body()
    if not isinstance(payload, dict):
        raise TushareError("Invalid daily_basic response envelope.", code="TUSHARE_INVALID_PAYLOAD")
    _check_query_response_code(payload, "daily_basic", "Tushare rejected the valuation session")
    table = payload.get("data")
    if not isinstance(table, dict):
        raise TushareError("Invalid daily_basic table.", code="TUSHARE_INVALID_PAYLOAD")
    fields, items = _validated_provider_table(
        table, api_name="daily_basic", params={"trade_date": day}
    )
    facts: list[ValuationFact] = []
    seen: set[str] = set()
    for values in items:
        row = dict(zip(fields, cast(list[object], values), strict=True))
        raw_symbol = row["ts_code"]
        symbol = normalize_asset_code(raw_symbol, "tushare") if isinstance(raw_symbol, str) else ""
        if not symbol or row["trade_date"] != day or symbol in seen:
            raise TushareError(
                "Invalid or repeated daily_basic row identity.",
                code="VALUATION_SESSION_CAPTURE_MISMATCH",
            )
        seen.add(symbol)
        if symbol in requested:
            fact = map_tushare_daily_basic_row(
                row,
                asset_code=symbol,
                source=config.source_type,
                provider_extra={"provider_name": config.name, "source_type": config.source_type},
                response_completed_at=capture.response_completed_at,
                response_evidence=evidence,
            )
            if fact is None:
                raise TushareError(
                    "Invalid daily_basic valuation row.", code="VALUATION_SESSION_CAPTURE_MISMATCH"
                )
            facts.append(fact)
    return CapturedValuationSession(
        config.id, config.name, target_trade_date, tuple(facts), capture, evidence.sensitive_values
    )
