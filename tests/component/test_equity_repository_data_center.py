from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.data_center.infrastructure.financial_fact_repository import (
    FinancialFactProvenanceConflictError,
)
from apps.data_center.infrastructure.models import FinancialFactModel, ValuationFactModel
from apps.equity.domain.entities import FinancialData, ValuationMetrics
from apps.equity.infrastructure.repositories import DjangoStockRepository
from apps.equity.infrastructure.valuation_source_gateways import ConfiguredValuationGateway
from core.exceptions import DataFetchError


@pytest.mark.django_db
def test_get_financial_data_can_read_from_data_center_only():
    FinancialFactModel.objects.bulk_create(
        [
            FinancialFactModel(
                asset_code="600519.SH",
                period_end=date(2025, 12, 31),
                period_type="annual",
                metric_code="revenue",
                value=Decimal("1000000"),
                unit="元",
                source="tushare-main",
            ),
            FinancialFactModel(
                asset_code="600519.SH",
                period_end=date(2025, 12, 31),
                period_type="annual",
                metric_code="net_profit",
                value=Decimal("200000"),
                unit="元",
                source="tushare-main",
            ),
            FinancialFactModel(
                asset_code="600519.SH",
                period_end=date(2025, 12, 31),
                period_type="annual",
                metric_code="total_assets",
                value=Decimal("3000000"),
                unit="元",
                source="tushare-main",
            ),
            FinancialFactModel(
                asset_code="600519.SH",
                period_end=date(2025, 12, 31),
                period_type="annual",
                metric_code="total_liabilities",
                value=Decimal("500000"),
                unit="元",
                source="tushare-main",
            ),
            FinancialFactModel(
                asset_code="600519.SH",
                period_end=date(2025, 12, 31),
                period_type="annual",
                metric_code="equity",
                value=Decimal("2500000"),
                unit="元",
                source="tushare-main",
            ),
            FinancialFactModel(
                asset_code="600519.SH",
                period_end=date(2025, 12, 31),
                period_type="annual",
                metric_code="roe",
                value=Decimal("18.5"),
                unit="%",
                source="tushare-main",
            ),
            FinancialFactModel(
                asset_code="600519.SH",
                period_end=date(2025, 12, 31),
                period_type="annual",
                metric_code="debt_ratio",
                value=Decimal("16.7"),
                unit="%",
                source="tushare-main",
            ),
        ]
    )

    repo = DjangoStockRepository()
    rows = repo.get_financial_data("600519.SH", limit=1)

    assert len(rows) == 1
    assert rows[0].revenue == Decimal("1000000.0000")
    assert rows[0].roe == 18.5
    assert rows[0].period_end == date(2025, 12, 31)
    assert rows[0].period_type == "annual"
    assert rows[0].source == "tushare-main"


@pytest.mark.django_db
def test_get_valuation_history_can_read_from_data_center_only():
    ValuationFactModel.objects.create(
        asset_code="600519.SH",
        val_date=date(2026, 3, 20),
        pe_ttm=Decimal("25.5"),
        pb=Decimal("8.2"),
        ps_ttm=Decimal("10.1"),
        market_cap=Decimal("2000000000000"),
        float_market_cap=Decimal("1800000000000"),
        dv_ratio=Decimal("1.2"),
        source="akshare-main",
        observed_at=datetime(2026, 3, 20, 7, tzinfo=UTC),
    )

    repo = DjangoStockRepository()
    rows = repo.get_valuation_history("600519.SH", date(2026, 3, 1), date(2026, 3, 31))

    assert len(rows) == 1
    assert rows[0].pe == 25.5
    assert rows[0].source_provider == "akshare-main"


@pytest.mark.django_db
def test_latest_valuation_current_read_requires_publication(monkeypatch):
    """Current valuation reads reject non-empty rows from a blocked publication."""
    repo = DjangoStockRepository()
    repo._dc_valuation_repo.get_latest = lambda _code: (_ for _ in ()).throw(
        AssertionError("raw latest valuation must not be read")
    )
    monkeypatch.setattr(
        "apps.equity.infrastructure.fundamentals_repository.get_published_valuation_facts",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "asset_code": "600519.SH",
                    "val_date": "2026-07-31",
                    "pe_ttm": 25.5,
                    "pb": 8.2,
                    "ps_ttm": 10.1,
                    "market_cap": 2_000_000_000_000,
                    "float_market_cap": 1_800_000_000_000,
                    "dv_ratio": 1.2,
                    "source": "akshare-main",
                    "observed_at": datetime(2026, 7, 30, 23, tzinfo=UTC).isoformat(),
                    "fetched_at": datetime(2026, 7, 31, tzinfo=UTC).isoformat(),
                }
            ],
            "must_not_use_for_decision": True,
            "blocked_reason": "publication_stale",
        },
    )

    assert repo._get_latest_valuation("600519.SH", published_only=True) is None


@pytest.mark.django_db
def test_latest_valuation_current_read_preserves_published_fact(monkeypatch):
    repo = DjangoStockRepository()
    monkeypatch.setattr(
        "apps.equity.infrastructure.fundamentals_repository.get_published_valuation_facts",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "asset_code": "600519.SH",
                    "val_date": "2026-07-31",
                    "pe_ttm": 25.5,
                    "pb": 8.2,
                    "ps_ttm": 10.1,
                    "market_cap": 2_000_000_000_000,
                    "float_market_cap": 1_800_000_000_000,
                    "dv_ratio": 1.2,
                    "source": "akshare-main",
                    "observed_at": datetime(2026, 7, 30, 23, tzinfo=UTC).isoformat(),
                    "fetched_at": datetime(2026, 7, 31, tzinfo=UTC).isoformat(),
                }
            ],
            "must_not_use_for_decision": False,
        },
    )

    valuation = repo._get_latest_valuation("600519.SH", published_only=True)

    assert valuation is not None
    assert valuation.trade_date == date(2026, 7, 31)
    assert valuation.pe == 25.5
    assert valuation.source_provider == "akshare-main"
    assert valuation.source_updated_at == datetime(2026, 7, 30, 23, tzinfo=UTC)
    assert valuation.fetched_at == datetime(2026, 7, 31, tzinfo=UTC)


@pytest.mark.django_db
def test_latest_financial_current_read_requires_publication(monkeypatch):
    repo = DjangoStockRepository()
    repo._dc_financial_repo.get_facts = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("raw latest financial facts must not be read")
    )
    monkeypatch.setattr(
        "apps.equity.infrastructure.fundamentals_repository.get_published_financial_facts",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "asset_code": "600519.SH",
                    "period_end": "2025-12-31",
                    "period_type": "annual",
                    "metric_code": "roe",
                    "value": 18.5,
                    "unit": "%",
                    "source": "akshare-main",
                    "fetched_at": datetime(2026, 7, 31, tzinfo=UTC).isoformat(),
                }
            ],
            "must_not_use_for_decision": True,
            "blocked_reason": "publication_stale",
        },
    )

    assert repo._get_latest_financial("600519.SH", published_only=True) is None


@pytest.mark.django_db
def test_latest_financial_current_read_preserves_published_facts(monkeypatch):
    values = {
        "revenue": (1_000_000.0, "元"),
        "net_profit": (200_000.0, "元"),
        "total_assets": (3_000_000.0, "元"),
        "total_liabilities": (500_000.0, "元"),
        "equity": (2_500_000.0, "元"),
        "roe": (18.5, "%"),
        "debt_ratio": (16.7, "%"),
    }
    fetched_at = datetime(2026, 7, 31, tzinfo=UTC).isoformat()
    monkeypatch.setattr(
        "apps.equity.infrastructure.fundamentals_repository.get_published_financial_facts",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "asset_code": "600519.SH",
                    "period_end": "2025-12-31",
                    "period_type": "annual",
                    "metric_code": metric_code,
                    "value": value,
                    "unit": unit,
                    "source": "akshare-main",
                    "fetched_at": fetched_at,
                }
                for metric_code, (value, unit) in values.items()
            ],
            "must_not_use_for_decision": False,
        },
    )

    financial = DjangoStockRepository()._get_latest_financial("600519.SH", published_only=True)

    assert financial is not None
    assert financial.report_date == date(2025, 12, 31)
    assert financial.roe == 18.5
    assert financial.debt_ratio == 16.7
    assert financial.source == "akshare-main"
    assert financial.fetched_at == datetime(2026, 7, 31, tzinfo=UTC)


@pytest.mark.django_db
def test_latest_price_bar_current_read_requires_publication(monkeypatch):
    repo = DjangoStockRepository()
    repo._dc_price_bar_repo.get_latest = lambda _code: (_ for _ in ()).throw(
        AssertionError("raw latest price bar must not be read")
    )
    monkeypatch.setattr(
        "apps.equity.infrastructure.fundamentals_repository.get_published_price_bar_series",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "asset_code": "600519.SH",
                    "timestamp": "2026-07-31",
                    "period": "1d",
                    "adjustment": "none",
                    "open": 1700.0,
                    "high": 1720.0,
                    "low": 1690.0,
                    "close": 1710.0,
                    "volume": 123456.0,
                    "amount": 2_000_000_000.0,
                    "source": "akshare-main",
                    "fetched_at": datetime(2026, 7, 31, tzinfo=UTC).isoformat(),
                }
            ],
            "must_not_use_for_decision": True,
            "blocked_reason": "publication_stale",
        },
    )

    assert repo._get_latest_price_bar("600519.SH", published_only=True) is None


@pytest.mark.django_db
def test_latest_price_bar_current_read_preserves_published_observation(monkeypatch):
    monkeypatch.setattr(
        "apps.equity.infrastructure.fundamentals_repository.get_published_price_bar_series",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "asset_code": "600519.SH",
                    "timestamp": "2026-07-31",
                    "period": "1d",
                    "adjustment": "none",
                    "open": 1700.0,
                    "high": 1720.0,
                    "low": 1690.0,
                    "close": 1710.0,
                    "volume": 123456.0,
                    "amount": 2_000_000_000.0,
                    "source": "akshare-main",
                    "fetched_at": datetime(2026, 7, 31, tzinfo=UTC).isoformat(),
                }
            ],
            "must_not_use_for_decision": False,
        },
    )

    bar = DjangoStockRepository()._get_latest_price_bar("600519.SH", published_only=True)

    assert bar is not None
    assert bar.bar_date == date(2026, 7, 31)
    assert bar.close == 1710.0
    assert bar.volume == 123456.0
    assert bar.fetched_at == datetime(2026, 7, 31, tzinfo=UTC)


@pytest.mark.django_db
def test_valuation_history_current_read_requires_publication(monkeypatch):
    repo = DjangoStockRepository()
    repo._dc_valuation_repo.get_series = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("raw valuation history must not be read")
    )
    monkeypatch.setattr(
        "apps.equity.infrastructure.fundamentals_repository.get_published_valuation_facts",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "asset_code": "600519.SH",
                    "val_date": "2026-07-31",
                    "pe_ttm": 25.5,
                    "pb": 8.2,
                    "ps_ttm": 10.1,
                    "market_cap": 2_000_000_000_000,
                    "float_market_cap": 1_800_000_000_000,
                    "dv_ratio": 1.2,
                    "source": "akshare-main",
                    "fetched_at": datetime(2026, 7, 31, tzinfo=UTC).isoformat(),
                }
            ],
            "must_not_use_for_decision": True,
            "blocked_reason": "publication_stale",
        },
    )

    assert (
        repo.get_valuation_history(
            "600519.SH",
            date(2026, 7, 1),
            date(2026, 7, 31),
            published_only=True,
        )
        == []
    )


@pytest.mark.django_db
def test_valuation_history_current_read_preserves_published_observations(monkeypatch):
    fetched_at = datetime(2026, 8, 1, tzinfo=UTC).isoformat()
    monkeypatch.setattr(
        "apps.equity.infrastructure.fundamentals_repository.get_published_valuation_facts",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "asset_code": "600519.SH",
                    "val_date": val_date,
                    "pe_ttm": pe,
                    "pb": 8.2,
                    "ps_ttm": 10.1,
                    "market_cap": 2_000_000_000_000,
                    "float_market_cap": 1_800_000_000_000,
                    "dv_ratio": 1.2,
                    "source": "akshare-main",
                    "observed_at": f"{val_date}T07:00:00+00:00",
                    "fetched_at": fetched_at,
                }
                for val_date, pe in (("2026-07-30", 24.5), ("2026-07-31", 25.5))
            ],
            "must_not_use_for_decision": False,
        },
    )

    rows = DjangoStockRepository().get_valuation_history(
        "600519.SH",
        date(2026, 7, 1),
        date(2026, 7, 31),
        published_only=True,
    )

    assert [row.trade_date for row in rows] == [date(2026, 7, 30), date(2026, 7, 31)]
    assert [row.pe for row in rows] == [24.5, 25.5]
    assert [row.source_updated_at for row in rows] == [
        datetime(2026, 7, 30, 7, tzinfo=UTC),
        datetime(2026, 7, 31, 7, tzinfo=UTC),
    ]


@pytest.mark.django_db
def test_daily_prices_current_read_requires_publication(monkeypatch):
    repo = DjangoStockRepository()
    repo._dc_price_bar_repo.get_bars = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("raw daily prices must not be read")
    )
    monkeypatch.setattr(
        "apps.equity.infrastructure.market_data_repository.get_published_price_bar_series",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "timestamp": "2026-07-31",
                    "close": 1710.0,
                    "fetched_at": datetime(2026, 7, 31, tzinfo=UTC).isoformat(),
                }
            ],
            "must_not_use_for_decision": True,
            "blocked_reason": "publication_stale",
        },
    )

    assert (
        repo.get_daily_prices(
            "600519.SH",
            date(2026, 7, 1),
            date(2026, 7, 31),
            published_only=True,
        )
        == []
    )


@pytest.mark.django_db
def test_daily_prices_current_read_preserves_published_observations(monkeypatch):
    fetched_at = datetime(2026, 7, 31, tzinfo=UTC).isoformat()
    monkeypatch.setattr(
        "apps.equity.infrastructure.market_data_repository.get_published_price_bar_series",
        lambda *args, **kwargs: {
            "rows": [
                {"timestamp": "2026-07-30", "close": 1700.0, "fetched_at": fetched_at},
                {"timestamp": "2026-07-31", "close": 1710.0, "fetched_at": fetched_at},
            ],
            "must_not_use_for_decision": False,
        },
    )

    rows = DjangoStockRepository().get_daily_prices(
        "600519.SH",
        date(2026, 7, 1),
        date(2026, 7, 31),
        published_only=True,
    )

    assert rows == [
        (date(2026, 7, 30), Decimal("1700.0")),
        (date(2026, 7, 31), Decimal("1710.0")),
    ]


@pytest.mark.django_db
def test_technical_bars_current_read_requires_publication(monkeypatch):
    repo = DjangoStockRepository()
    repo._dc_price_bar_repo.get_bars = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("raw technical bars must not be read")
    )
    monkeypatch.setattr(
        "apps.equity.infrastructure.market_data_repository.get_published_price_bar_series",
        lambda *args, **kwargs: {
            "rows": [],
            "must_not_use_for_decision": True,
            "blocked_reason": "publication_stale",
        },
    )

    assert (
        repo.get_technical_bars(
            "600519.SH",
            date(2026, 7, 1),
            date(2026, 7, 31),
            published_only=True,
        )
        == []
    )


@pytest.mark.django_db
def test_technical_bars_current_read_preserves_published_ohlcv(monkeypatch):
    fetched_at = datetime(2026, 7, 31, tzinfo=UTC).isoformat()
    monkeypatch.setattr(
        "apps.equity.infrastructure.market_data_repository.get_published_price_bar_series",
        lambda *args, **kwargs: {
            "rows": [
                {
                    "timestamp": "2026-07-30",
                    "open": 1690.0,
                    "high": 1710.0,
                    "low": 1680.0,
                    "close": 1700.0,
                    "volume": 1000,
                    "amount": 1_700_000,
                    "fetched_at": fetched_at,
                },
                {
                    "timestamp": "2026-07-31",
                    "open": 1700.0,
                    "high": 1720.0,
                    "low": 1695.0,
                    "close": 1710.0,
                    "volume": 1200,
                    "amount": 2_052_000,
                    "fetched_at": fetched_at,
                },
            ],
            "must_not_use_for_decision": False,
        },
    )

    rows = DjangoStockRepository().get_technical_bars(
        "600519.SH",
        date(2026, 7, 1),
        date(2026, 7, 31),
        published_only=True,
    )

    assert [row.trade_date for row in rows] == [date(2026, 7, 30), date(2026, 7, 31)]
    assert [row.close for row in rows] == [Decimal("1700.0"), Decimal("1710.0")]
    assert rows[-1].volume == 1200


@pytest.mark.django_db
def test_legacy_equity_financial_write_fails_closed_without_decision_evidence():
    repo = DjangoStockRepository()
    with pytest.raises(FinancialFactProvenanceConflictError, match="decision evidence"):
        repo.save_financial_data(
            FinancialData(
                stock_code="600519.SH",
                report_date=date(2025, 12, 31),
                revenue=Decimal("1000000"),
                net_profit=Decimal("200000"),
                revenue_growth=12.0,
                net_profit_growth=10.0,
                total_assets=Decimal("3000000"),
                total_liabilities=Decimal("500000"),
                equity=Decimal("2500000"),
                roe=18.5,
                roa=12.2,
                debt_ratio=16.7,
            )
        )

    assert FinancialFactModel.objects.filter(asset_code="600519.SH").count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "available_at",
    [None, datetime(2026, 3, 20, 7, 0, 30, tzinfo=UTC)],
    ids=["unknown", "disclosed"],
)
def test_save_valuation_mirrors_equity_data_to_data_center(available_at: datetime | None) -> None:
    repo = DjangoStockRepository()
    metric = ValuationMetrics(
        stock_code="600519.SH",
        trade_date=date(2026, 3, 20),
        pe=25.5,
        pe_type="ttm",
        pb=8.2,
        ps=10.1,
        total_mv=Decimal("2000000000000"),
        circ_mv=Decimal("1800000000000"),
        dividend_yield=1.2,
        source_provider="legacy-test",
        source_updated_at=datetime(2026, 3, 20, 7, tzinfo=UTC),
        source_available_at=available_at,
        fetched_at=datetime(2026, 3, 20, 7, 1, tzinfo=UTC),
    )
    assert repo.save_valuation(metric) == 1
    # Canonical upsert confirms processed facts, including an unchanged replay.
    # It does not count only inserts or modified rows.
    assert repo.save_valuation(metric) == 1

    assert ValuationFactModel.objects.filter(asset_code="600519.SH").count() == 1
    stored_valuation = ValuationFactModel.objects.get(asset_code="600519.SH")
    assert stored_valuation.pe_ttm == 25.5
    assert stored_valuation.pe_static is None
    assert stored_valuation.observed_at == datetime(2026, 3, 20, 7, tzinfo=UTC)
    assert stored_valuation.available_at == available_at
    assert stored_valuation.fetched_at == datetime(2026, 3, 20, 7, 1, tzinfo=UTC)
    (projected,) = repo.get_valuation_history(
        metric.stock_code, metric.trade_date, metric.trade_date
    )
    assert projected.source_updated_at == metric.source_updated_at
    assert projected.source_available_at == available_at
    assert projected.fetched_at == metric.fetched_at
    assert repo.save_valuation(projected) == 1
    stored_valuation.refresh_from_db()
    assert stored_valuation.available_at == available_at
    assert ValuationFactModel.objects.filter(asset_code=metric.stock_code).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("missing_field", ["pe", "pb", "ps", "dividend_yield"])
def test_save_valuation_reports_zero_processed_for_incomplete_fact(missing_field: str) -> None:
    """Rejected valuation metrics cannot masquerade as canonical processed facts."""
    metric = ValuationMetrics(
        stock_code="600519.SH",
        trade_date=date(2026, 3, 20),
        pe=25.5,
        pe_type="ttm",
        pb=8.2,
        ps=10.1,
        total_mv=Decimal("2000000000000"),
        circ_mv=Decimal("1800000000000"),
        dividend_yield=1.2,
        source_provider="legacy-test",
        source_updated_at=datetime(2026, 3, 20, 7, tzinfo=UTC),
        fetched_at=datetime(2026, 3, 20, 7, 1, tzinfo=UTC),
    )
    incomplete = replace(metric, **{missing_field: None})

    assert DjangoStockRepository().save_valuation(incomplete) == 0
    assert not ValuationFactModel.objects.filter(asset_code="600519.SH").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("basis", ["dynamic", "mixed", "", "unknown", "TTM"])
def test_save_valuation_rejects_unsupported_pe_basis(basis: str) -> None:
    """An unsupported PE basis must not be counted or relabelled as trailing PE."""
    metric = ValuationMetrics(
        stock_code="600519.SH",
        trade_date=date(2026, 3, 20),
        pe=25.5,
        pe_type=basis,
        pb=8.2,
        ps=10.1,
        total_mv=Decimal("2000000000000"),
        circ_mv=Decimal("1800000000000"),
        dividend_yield=1.2,
        source_provider="legacy-test",
        source_updated_at=datetime(2026, 3, 20, 7, tzinfo=UTC),
        fetched_at=datetime(2026, 3, 20, 7, 1, tzinfo=UTC),
    )
    assert DjangoStockRepository().save_valuation(metric) == 0
    assert not ValuationFactModel.objects.filter(asset_code=metric.stock_code).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("trailing,static", [(None, 12.0), (0.0, 12.0), (15.0, 0.0)])
def test_save_valuation_preserves_static_without_filling_ttm(
    trailing: float | None, static: float
) -> None:
    """Read the canonical columns after a replay and a contradictory write attempt."""
    repo = DjangoStockRepository()
    metric = ValuationMetrics(
        stock_code="600519.SH",
        trade_date=date(2026, 3, 20),
        pe=static if trailing is None else trailing,
        pe_type="static" if trailing is None else "ttm",
        pe_static=static,
        pb=8.2,
        ps=10.1,
        total_mv=Decimal("2000000000000"),
        circ_mv=Decimal("1800000000000"),
        dividend_yield=1.2,
        source_provider="legacy-test",
        source_updated_at=datetime(2026, 3, 20, 7, tzinfo=UTC),
        fetched_at=datetime(2026, 3, 20, 7, 1, tzinfo=UTC),
    )
    assert repo.save_valuation(metric) == 1
    assert repo.save_valuation(metric) == 1
    assert repo.save_valuation(replace(metric, pe_type="static", pe=static + 1)) == 0
    stored = ValuationFactModel.objects.get(asset_code=metric.stock_code)
    assert stored.pe_ttm == trailing
    assert stored.pe_static == static
    assert stored.available_at is None


@pytest.mark.django_db
@pytest.mark.parametrize("row_code, expected_synced", [("600519.SH", 1), ("600000.SH", 0)])
def test_quality_scope_metadata_does_not_enter_orm_defaults(
    row_code: str, expected_synced: int
) -> None:
    """Use the real snapshot writer; response-only scope keys are not model fields."""
    from apps.equity.application.use_cases_valuation_sync import (
        ValidateEquityValuationQualityRequest,
        ValidateEquityValuationQualityUseCase,
    )
    from apps.equity.infrastructure.valuation_repair_repositories import (
        DjangoValuationDataQualityRepository,
    )

    metric = ValuationMetrics(
        stock_code=row_code,
        trade_date=date(2026, 3, 20),
        pe=25.5,
        pb=8.2,
        ps=10.1,
        total_mv=Decimal("2000000000000"),
        circ_mv=Decimal("1800000000000"),
        dividend_yield=1.2,
        source_provider="legacy-test",
    )
    stocks = SimpleNamespace(
        list_active_stock_codes=lambda: ["600519.SH"],
        get_valuation_models_by_date=lambda _: [metric],
    )
    quality = DjangoValuationDataQualityRepository()
    response = ValidateEquityValuationQualityUseCase(
        stocks,
        quality,
        provider_resolver=lambda _: (1, "legacy-test"),
    ).execute(ValidateEquityValuationQualityRequest(as_of_date=date(2026, 3, 20)))

    assert response.success is True
    assert response.data is not None
    assert response.data["scope_count"] == 1
    assert len(response.data["scope_sha256"]) == 64
    stored = quality.get_latest_snapshot()
    assert stored is not None
    assert stored.expected_stock_count == 1
    assert stored.synced_stock_count == expected_synced
    assert stored.is_gate_passed is (expected_synced == 1)


@pytest.mark.django_db
def test_canonical_valuation_replay_checks_provenance_and_never_overwrites() -> None:
    """A replay processes one unchanged row and rejects stale or altered projections."""
    repo = DjangoStockRepository()
    row = ValuationFactModel.objects.create(
        asset_code="600519.SH",
        val_date=date(2026, 7, 24),
        source="public",
        pe_ttm=11.0,
        pe_static=19.0,
        pb=1.2,
        ps_ttm=1.5,
        market_cap=100_000.0,
        float_market_cap=90_000.0,
        dv_ratio=0.7,
        observed_at=datetime(2026, 7, 24, 7, tzinfo=UTC),
        available_at=datetime(2026, 7, 24, 10, tzinfo=UTC),
        fetched_at=datetime(2026, 7, 24, 11, tzinfo=UTC),
        source_record_id="row-24",
        raw_payload_hash="a" * 64,
        ingested_run_id="e5692773-44f3-47da-a318-60aa97dce273",
        extra={"provider_name": "configured", "units": {"market_cap": "CNY"}},
    )
    gateway = ConfiguredValuationGateway("configured")
    (item,) = gateway.fetch(row.asset_code, row.val_date, row.val_date).records
    before = list(ValuationFactModel.objects.values())
    assert item.raw_payload_hash == row.raw_payload_hash
    assert item.source_available_at == row.available_at
    assert repo.save_valuation(item) == 1
    assert repo.save_valuation(item) == 1
    assert repo.save_valuation(replace(item, pe=12.0)) == 0
    assert repo.save_valuation(replace(item, pe_static=None)) == 0
    assert repo.save_valuation(replace(item, source_available_at=row.observed_at)) == 0
    assert list(ValuationFactModel.objects.values()) == before

    ValuationFactModel.objects.filter(pk=row.pk).update(raw_payload_hash="b" * 64)
    after = list(ValuationFactModel.objects.values())
    assert repo.save_valuation(item) == 0
    assert list(ValuationFactModel.objects.values()) == after
    (changed,) = gateway.fetch(row.asset_code, row.val_date, row.val_date).records
    assert repo.save_valuation(changed) == 1
    ValuationFactModel.objects.filter(pk=row.pk).update(extra={"provider_name": "configured"})
    assert repo.save_valuation(changed) == 0
    assert ValuationFactModel.objects.get(pk=row.pk).extra == {"provider_name": "configured"}


@pytest.mark.django_db
def test_unchanged_valuation_batch_rejects_missing_row_atomically() -> None:
    """Reject a mixed replay without inserting the new key or changing the existing key."""
    repo = DjangoStockRepository()._dc_valuation_repo
    row = ValuationFactModel.objects.create(
        asset_code="600519.SH", val_date=date(2026, 7, 24), source="public", pe_static=10.0
    )
    (fact,) = repo.get_series(row.asset_code)
    assert repo.bulk_upsert([fact], require_unchanged=True) == 1
    with pytest.raises(DataFetchError, match="Duplicate fact identity"):
        repo.bulk_upsert([fact, fact], require_unchanged=True)
    assert repo.bulk_upsert([replace(fact, pe_static=10.00000001)], require_unchanged=True) == 0
    missing = replace(fact, val_date=date(2026, 7, 23))
    assert repo.bulk_upsert([missing, replace(fact, pe_static=11.0)], require_unchanged=True) == 0
    assert repo.get_series(row.asset_code) == [fact]
