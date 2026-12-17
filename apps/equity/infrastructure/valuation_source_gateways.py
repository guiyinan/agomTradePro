"""
估值数据读取网关。

保留原有主备 provider 类名，但实际从 data_center 估值事实表读取，
不再直接连外部 SDK。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from apps.data_center.composition import get_valuation_fact_repository
from apps.data_center.domain.entities import ValuationFact
from apps.equity.domain.entities import ValuationMetrics
from apps.equity.infrastructure.fundamentals_published_fact_mappers import CanonicalValuationMetrics
from apps.equity.infrastructure.repositories import compute_valuation_quality_flag

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ValuationSyncBatch:
    source_provider: str
    stock_code: str
    records: list[ValuationMetrics]


class _BaseValuationGateway:
    provider_name = ""

    def __init__(self) -> None:
        self._valuation_repo = get_valuation_fact_repository()

    @staticmethod
    def _fact_provider_name(row: ValuationFact) -> str:
        """Resolve the configured provider preserved in canonical fact metadata."""

        provider_name = row.extra.get("provider_name")
        return str(provider_name or row.source).strip()

    def fetch(self, stock_code: str, start_date: date, end_date: date) -> ValuationSyncBatch:
        """Keep both PE columns and compare consecutive observations on the same basis."""
        rows = list(
            reversed(
                self._valuation_repo.get_series(
                    stock_code,
                    start=start_date,
                    end=end_date,
                )
            )
        )
        if self.provider_name:
            expected_provider = self.provider_name.casefold()
            rows = [
                row for row in rows if self._fact_provider_name(row).casefold() == expected_provider
            ]
        previous_pb: float | None = None
        previous_pe: float | None = None
        previous_pe_type: str | None = None
        records: list[ValuationMetrics] = []

        for row in rows:
            provider_name = self._fact_provider_name(row)
            pb = float(row.pb) if row.pb is not None else None
            pe_static = float(row.pe_static) if row.pe_static is not None else None
            pe_ttm = float(row.pe_ttm) if row.pe_ttm is not None else None
            pe = pe_ttm if pe_ttm is not None else pe_static
            pe_type = "ttm" if pe_ttm is not None else "static"
            ps_ttm = float(row.ps_ttm) if row.ps_ttm is not None else None
            dv_ratio = float(row.dv_ratio) if row.dv_ratio is not None else None
            is_valid, quality_flag, quality_notes = compute_valuation_quality_flag(
                pb=pb,
                pe=pe,
                previous_pb=previous_pb,
                previous_pe=previous_pe if previous_pe_type == pe_type else None,
            )
            if pe is None:
                is_valid = False
            if row.market_cap is None:
                is_valid = False
                quality_flag = "missing_market_cap"
                quality_notes = "missing market cap"
            if row.observed_at is None:
                is_valid = False
                quality_flag = "missing_source_observation"
                quality_notes = "missing source observation timestamp"
            records.append(
                CanonicalValuationMetrics(
                    source_fact=row,
                    configured_provider=True,
                    source_available_at=row.available_at,
                    stock_code=stock_code,
                    trade_date=row.val_date,
                    pe=pe,
                    pe_static=pe_static,
                    pb=pb,
                    ps=ps_ttm,
                    total_mv=(Decimal(str(row.market_cap)) if row.market_cap is not None else None),
                    circ_mv=(
                        Decimal(str(row.float_market_cap))
                        if row.float_market_cap is not None
                        else (Decimal(str(row.market_cap)) if row.market_cap is not None else None)
                    ),
                    dividend_yield=dv_ratio,
                    source_provider=provider_name,
                    source_updated_at=row.observed_at,
                    fetched_at=row.fetched_at,
                    pe_type=pe_type,
                    is_valid=is_valid,
                    quality_flag=quality_flag,
                    quality_notes=quality_notes,
                    raw_payload_hash=row.raw_payload_hash,
                )
            )
            previous_pb = pb
            previous_pe = pe
            previous_pe_type = pe_type

        return ValuationSyncBatch(
            source_provider=self.provider_name,
            stock_code=stock_code,
            records=records,
        )


class AKShareValuationGateway(_BaseValuationGateway):
    """AKShare compatibility gateway backed by data_center valuation facts."""

    provider_name = "akshare"


class ConfiguredValuationGateway(_BaseValuationGateway):
    """Read canonical valuation facts for one database-configured provider."""

    def __init__(self, provider_name: str) -> None:
        normalized = provider_name.strip()
        if not normalized:
            raise ValueError("provider_name cannot be empty")
        self.provider_name = normalized
        super().__init__()


class TushareValuationGateway(_BaseValuationGateway):
    """Tushare compatibility gateway backed by data_center valuation facts."""

    provider_name = "tushare"

    def __init__(self, token: str, http_url: str | None = None) -> None:
        super().__init__()
        self.token = token
        self.http_url = http_url
