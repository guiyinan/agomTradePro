from dataclasses import replace
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest

from apps.data_center.domain.entities import ValuationFact
from apps.equity.application.query_services import _published_valuation_context
from apps.equity.infrastructure.fundamentals_repository import StockFundamentalsRepositoryMixin
from apps.equity.infrastructure.valuation_source_gateways import (
    ConfiguredValuationGateway,
)


def _fact(*, provider_name: str, pb: float) -> ValuationFact:
    return ValuationFact(
        asset_code="000001.SZ",
        val_date=date(2026, 7, 25),
        pe_ttm=10.0,
        pb=pb,
        market_cap=100_000_000.0,
        float_market_cap=80_000_000.0,
        source="public",
        observed_at=datetime(2026, 7, 25, 7, tzinfo=UTC),
        fetched_at=datetime(2026, 7, 25, 8, tzinfo=UTC),
        extra={
            "source_type": "public",
            "provider_name": provider_name,
        },
    )


def test_configured_gateway_filters_by_canonical_provider_metadata() -> None:
    gateway = ConfiguredValuationGateway("akshare-main")
    with patch.object(
        gateway._valuation_repo,
        "get_series",
        return_value=[
            _fact(provider_name="tushare-backup", pb=2.0),
            _fact(provider_name="akshare-main", pb=1.2),
        ],
    ):
        result = gateway.fetch(
            "000001.SZ",
            date(2026, 7, 25),
            date(2026, 7, 25),
        )

    assert result.source_provider == "akshare-main"
    assert len(result.records) == 1
    assert result.records[0].pb == 1.2
    assert result.records[0].source_provider == "akshare-main"
    assert result.records[0].source_updated_at == datetime(2026, 7, 25, 7, tzinfo=UTC)
    assert result.records[0].fetched_at == datetime(2026, 7, 25, 8, tzinfo=UTC)


@pytest.mark.parametrize(
    "trailing,static",
    [(None, 18.0), (17.0, 18.0), (0.0, 18.0), (17.0, 0.0), (17.0, None), (None, None)],
)
def test_valuation_roundtrip_preserves_distinct_pe_columns(
    trailing: float | None, static: float | None
) -> None:
    """Both projections must round-trip the original PE fields without filling gaps."""
    fact = replace(
        _fact(provider_name="tushare", pb=1.2),
        pe_ttm=trailing,
        pe_static=static,
        ps_ttm=1.5,
        dv_ratio=1.0,
    )
    gateway = ConfiguredValuationGateway("tushare")
    with patch.object(gateway._valuation_repo, "get_series", return_value=[fact]):
        (item,) = gateway.fetch(fact.asset_code, fact.val_date, fact.val_date).records
    repository = StockFundamentalsRepositoryMixin()
    for metric in (item, repository._dc_fact_to_valuation(fact)):
        assert metric.pe == (trailing if trailing is not None else static)
        if metric.pe is not None:
            assert metric.pe_type == ("ttm" if trailing is not None else "static")
        restored = repository._valuation_entity_to_dc_fact(metric)
        assert restored.pe_ttm == trailing
        assert restored.pe_static == static
        assert restored == fact


def test_gateway_quality_compares_like_pe_bases() -> None:
    """A static series cannot hide a TTM jump or cause a false alert across bases."""
    gateway = ConfiguredValuationGateway("tushare")
    fact = _fact(provider_name="tushare", pb=1.2)
    rows = [
        replace(fact, val_date=date(2026, 7, 24), pe_ttm=30.0, pe_static=5.0),
        replace(fact, val_date=date(2026, 7, 23), pe_ttm=10.0, pe_static=5.0),
        replace(fact, val_date=date(2026, 7, 22), pe_ttm=None, pe_static=2.0),
    ]
    with patch.object(gateway._valuation_repo, "get_series", return_value=rows):
        result = gateway.fetch(fact.asset_code, rows[-1].val_date, rows[0].val_date)
    assert [row.quality_flag for row in result.records] == ["ok", "ok", "jump_alert"]


def test_public_row_preserves_source_observation_and_unknown_when_missing() -> None:
    observed = datetime(2026, 7, 25, 7, tzinfo=UTC)
    fetched = datetime(2026, 7, 25, 8, tzinfo=UTC)
    parsed = StockFundamentalsRepositoryMixin._valuation_fact_from_public_row(
        {
            "asset_code": "000001.SZ",
            "val_date": "2026-07-25",
            "source": "public",
            "pe_ttm": 10.0,
            "pb": 1.2,
            "market_cap": 100_000_000.0,
            "observed_at": observed.isoformat(),
            "fetched_at": fetched.isoformat(),
        }
    )

    assert parsed is not None
    assert parsed.observed_at == observed
    metrics = StockFundamentalsRepositoryMixin()._dc_fact_to_valuation(parsed)
    assert metrics.source_updated_at == observed
    assert metrics.fetched_at == fetched

    missing = StockFundamentalsRepositoryMixin._valuation_fact_from_public_row(
        {
            "asset_code": "000001.SZ",
            "val_date": "2026-07-25",
            "source": "public",
            "pe_ttm": 10.0,
            "pb": 1.2,
            "market_cap": 100_000_000.0,
            "fetched_at": fetched.isoformat(),
        }
    )
    assert missing is not None
    assert (
        StockFundamentalsRepositoryMixin()._dc_fact_to_valuation(missing).source_updated_at is None
    )
    missing_metrics = StockFundamentalsRepositoryMixin()._dc_fact_to_valuation(missing)
    assert missing_metrics.fetched_at == fetched
    assert missing_metrics.is_valid is False
    assert missing_metrics.quality_flag == "missing_source_observation"
    assert missing_metrics.quality_notes == "missing source observation timestamp"


def test_configured_gateway_marks_missing_source_observation_unusable() -> None:
    row = replace(_fact(provider_name="akshare-main", pb=1.2), observed_at=None)
    gateway = ConfiguredValuationGateway("akshare-main")
    with patch.object(gateway._valuation_repo, "get_series", return_value=[row]):
        result = gateway.fetch(
            "000001.SZ",
            date(2026, 7, 25),
            date(2026, 7, 25),
        )

    assert len(result.records) == 1
    record = result.records[0]
    assert record.source_updated_at is None
    assert record.fetched_at == datetime(2026, 7, 25, 8, tzinfo=UTC)
    assert record.is_valid is False
    assert record.quality_flag == "missing_source_observation"
    assert record.quality_notes == "missing source observation timestamp"


def test_published_context_exposes_distinct_valuation_times() -> None:
    observed = "2026-07-25T07:00:00+00:00"
    fetched = "2026-07-25T08:00:00+00:00"

    context = _published_valuation_context(
        {
            "must_not_use_for_decision": False,
            "rows": [
                {
                    "val_date": "2026-07-25",
                    "pe_ttm": 10.0,
                    "observed_at": observed,
                    "fetched_at": fetched,
                }
            ],
        }
    )

    assert context["valuation_trade_date"] == date(2026, 7, 25)
    assert context["valuation_source_updated_at"] == observed
    assert context["valuation_fetched_at"] == fetched


def test_published_context_without_explicit_decision_gate_is_empty() -> None:
    observed = "2026-07-25T07:00:00+00:00"
    fetched = "2026-07-25T08:00:00+00:00"

    context = _published_valuation_context(
        {
            "rows": [
                {
                    "val_date": "2026-07-25",
                    "pe_ttm": 10.0,
                    "observed_at": observed,
                    "fetched_at": fetched,
                }
            ]
        }
    )

    assert context == {}
