"""Independent L1 checks on the Equity research valuation section."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from apps.data_center.infrastructure.tushare_replay_parser import map_tushare_daily_basic_row
from apps.data_center.infrastructure.tushare_response_capture_support import TushareResponseEvidence
from apps.equity.application.research_snapshot import (
    EquityResearchSnapshotRequest,
    EquityResearchSnapshotResult,
    EquityResearchSnapshotUseCase,
)
from scripts.review_personal_valuation import ValuationEvidence, verify_valuation_readback
from tests.unit.equity.test_research_snapshot_use_case import FakeResearchSnapshotReader

DAY = date(2026, 10, 27)
END = datetime(2026, 10, 27, 9, tzinfo=UTC)
CUTOFF = END + timedelta(minutes=5)
EXPECTED = ValuationEvidence(
    asset_code="000001.SZ",
    session=DAY,
    completed_at=END,
    body_sha256="a" * 64,
    publication_id="valuation-1",
    publication_hash="b" * 64,
    market_cap_multiplier=10_000,
)
RAW = {
    "ts_code": EXPECTED.asset_code,
    "trade_date": "20261027",
    "pe_ttm": Decimal("12.34"),
    "pb": Decimal("1.02"),
    "total_mv": Decimal("7654.321"),
}


def _snapshot(
    *,
    changes: dict[str, object] | None = None,
    gate: dict[str, object] | None = None,
    duplicate: bool = False,
    blocked: bool = False,
) -> EquityResearchSnapshotResult:
    fact = map_tushare_daily_basic_row(
        RAW,
        asset_code=EXPECTED.asset_code,
        source="tushare",
        provider_extra={},
        response_completed_at=END,
        response_evidence=TushareResponseEvidence(EXPECTED.body_sha256, END),
    )
    assert fact
    row = {**fact.to_dict(), **(changes or {})}
    reader = FakeResearchSnapshotReader()
    reader.identity = {"code": EXPECTED.asset_code, "name": "sample", "is_active": True}
    reader.overrides["valuation"] = {
        "dataset_key": "equity.valuation.fact",
        "publication_key": "current",
        "publication_id": EXPECTED.publication_id,
        "publication_hash": EXPECTED.publication_hash,
        "publication_outcome": "success",
        "freshness_status": "fresh",
        "asset_code": EXPECTED.asset_code,
        "selected_source": "tushare",
        "freshness_scope": "asset",
        "must_not_use_for_decision": False,
        "blocked_reason": "",
        "as_of": END.isoformat(),
        "published_at": CUTOFF.isoformat(),
        "rows": [row, row] if duplicate else [row],
        **(gate or {}),
    }
    if blocked:
        reader.readiness = {"status": "blocked", "must_not_use_for_decision": True}
    return EquityResearchSnapshotUseCase(reader).execute(
        EquityResearchSnapshotRequest(EXPECTED.asset_code)
    )


@pytest.mark.parametrize("factor", [True, 0, 1, 1000, 10000.0])
def test_wrong_or_untyped_independent_scale_is_held(factor: int) -> None:
    with pytest.raises(ValueError, match="valuation_units"):
        verify_valuation_readback(
            _snapshot(),
            replace(EXPECTED, market_cap_multiplier=factor),
            original=RAW,
            cutoff=CUTOFF,
        )


def test_valuation_matches_only_the_independently_checked_close() -> None:
    verify_valuation_readback(_snapshot(), EXPECTED, original=RAW, cutoff=CUTOFF)


def test_fresh_valuation_with_static_pe_cannot_fill_missing_trailing_pe() -> None:
    snap = _snapshot(changes={"pe_ttm": None, "pe_static": 12.34})
    assert snap.sections["valuation"].status == "fresh"
    with pytest.raises(ValueError, match="pe_ttm"):
        verify_valuation_readback(snap, EXPECTED, original=RAW, cutoff=CUTOFF)


@pytest.mark.parametrize(
    "change",
    [
        {"pe_ttm": True},
        {"pe_ttm": "12.34"},
        {"pb": None},
        {"pb": float("nan")},
        {"market_cap": 7654.321},
        {"market_cap": 76543210.01},
        {"asset_code": "000002.SZ"},
        {"val_date": "2026-10-26"},
        {"val_date": "2026-10-28"},
        {"available_at": CUTOFF.isoformat()},
        {"fetched_at": None},
        {"observed_at": END.isoformat()},
        {"source": "other"},
        {"source_record_id": "wrong"},
        {"raw_payload_hash": "a" * 16 + "c" * 48},
        {"extra": {}},
        {"must_not_use_for_decision": True},
        {"quality_status": "conflict"},
    ],
)
def test_bad_row_is_held(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        verify_valuation_readback(_snapshot(changes=change), EXPECTED, original=RAW, cutoff=CUTOFF)


@pytest.mark.parametrize(
    "gate",
    [
        {"publication_id": "different"},
        {"publication_hash": "c" * 64},
        {"publication_key": "execution"},
        {"dataset_key": "wrong"},
        {"asset_code": "000002.SZ"},
        {"selected_source": "other"},
        {"freshness_status": "stale"},
        {"publication_outcome": "partial"},
        {"blocked_reason": "untrusted"},
        {"published_at": END.replace(tzinfo=None).isoformat()},
        {"as_of": (CUTOFF + timedelta(seconds=1)).isoformat()},
        {"must_not_use_for_decision": 0},
        {"rows": []},
    ],
)
def test_unverified_gate_is_held(gate: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        verify_valuation_readback(_snapshot(gate=gate), EXPECTED, original=RAW, cutoff=CUTOFF)


@pytest.mark.parametrize(
    "raw",
    [
        {"pe_ttm": None},
        {"pe_ttm": False},
        {"pb": "1.02"},
        {"pe_ttm": Decimal("1E-999999999")},
        {"total_mv": Decimal("NaN")},
        {"trade_date": "20261026"},
        {"ts_code": "000002.SZ"},
    ],
)
def test_no_inference_from_missing_or_mismatched_original(raw: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        verify_valuation_readback(_snapshot(), EXPECTED, original={**RAW, **raw}, cutoff=CUTOFF)


def test_duplicate_global_block_and_bad_clocks_are_held() -> None:
    for snapshot in (_snapshot(duplicate=True), _snapshot(blocked=True)):
        with pytest.raises(ValueError):
            verify_valuation_readback(snapshot, EXPECTED, original=RAW, cutoff=CUTOFF)
    for cutoff in (END, CUTOFF.replace(tzinfo=None), CUTOFF + timedelta(days=1)):
        with pytest.raises(ValueError):
            verify_valuation_readback(_snapshot(), EXPECTED, original=RAW, cutoff=cutoff)
    with pytest.raises(ValueError):
        verify_valuation_readback(
            _snapshot(), replace(EXPECTED, body_sha256=""), original=RAW, cutoff=CUTOFF
        )
