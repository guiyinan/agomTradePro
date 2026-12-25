"""Independent L1 checks on the Equity research valuation section."""

import hashlib
import json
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
from tests.unit.test_review_personal_etf_close import _calendar


def _body(*rows: list[object], **table: object) -> bytes:
    fields = ["ts_code", "trade_date", "pe_ttm", "pb", "total_mv", "close"]
    return json.dumps(
        {
            "code": 0,
            "data": {"fields": fields, "items": rows, "has_more": False, "count": 0, **table},
        }
    ).encode()


_ROW: list[object] = ["000001.SZ", "20261027", 12.34, 1.02, 7654.321, 12.30]
BODY = _body(_ROW)
DAY = date(2026, 10, 27)
END = datetime(2026, 10, 27, 9, tzinfo=UTC)
CUTOFF = END + timedelta(minutes=5)
EXPECTED = ValuationEvidence(
    asset_code="000001.SZ",
    session=DAY,
    completed_at=END,
    body_sha256=hashlib.sha256(BODY).hexdigest(),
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


def _session():
    return _calendar(exchange="SZSE", day=DAY, cutoff=CUTOFF)


def _snapshot(
    *,
    changes: dict[str, object] | None = None,
    gate: dict[str, object] | None = None,
    expected: ValuationEvidence = EXPECTED,
    master: dict[str, object] | None = None,
    duplicate: bool = False,
    blocked: bool = False,
) -> EquityResearchSnapshotResult:
    fact = map_tushare_daily_basic_row(
        RAW,
        asset_code=EXPECTED.asset_code,
        source="tushare",
        provider_extra={},
        response_completed_at=END,
        response_evidence=TushareResponseEvidence(expected.body_sha256, END),
    )
    assert fact
    row = {**fact.to_dict(), **(changes or {})}
    reader = FakeResearchSnapshotReader()
    reader.identity = {
        "code": EXPECTED.asset_code,
        "name": "sample",
        "is_active": True,
        "asset_type": "stock",
        "exchange": "SZSE",
        "currency": "CNY",
        **(master or {}),
    }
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
            body=BODY,
            calendar=_session(),
            cutoff=CUTOFF,
        )


def test_valuation_matches_only_the_independently_checked_close() -> None:
    verify_valuation_readback(_snapshot(), EXPECTED, body=BODY, calendar=_session(), cutoff=CUTOFF)


def test_fresh_valuation_with_static_pe_cannot_fill_missing_trailing_pe() -> None:
    snap = _snapshot(changes={"pe_ttm": None, "pe_static": 12.34})
    assert snap.sections["valuation"].status == "fresh"
    with pytest.raises(ValueError, match="pe_ttm"):
        verify_valuation_readback(snap, EXPECTED, body=BODY, calendar=_session(), cutoff=CUTOFF)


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
        {"raw_payload_hash": EXPECTED.body_sha256[:16] + "c" * 48},
        {"extra": {}},
        {"must_not_use_for_decision": True},
        {"quality_status": "conflict"},
    ],
)
def test_bad_row_is_held(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        verify_valuation_readback(
            _snapshot(changes=change), EXPECTED, body=BODY, calendar=_session(), cutoff=CUTOFF
        )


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
        verify_valuation_readback(
            _snapshot(gate=gate), EXPECTED, body=BODY, calendar=_session(), cutoff=CUTOFF
        )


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
        key, value = next(iter(raw.items()))
        body = BODY.replace(
            json.dumps(_ROW[list(RAW).index(key)]).encode(),
            (str(value) if isinstance(value, Decimal) else json.dumps(value)).encode(),
            1,
        )
        expected = replace(EXPECTED, body_sha256=hashlib.sha256(body).hexdigest())
        verify_valuation_readback(
            _snapshot(expected=expected), expected, body=body, calendar=_session(), cutoff=CUTOFF
        )


def test_duplicate_global_block_and_bad_clocks_are_held() -> None:
    for snapshot in (_snapshot(duplicate=True), _snapshot(blocked=True)):
        with pytest.raises(ValueError):
            verify_valuation_readback(
                snapshot, EXPECTED, body=BODY, calendar=_session(), cutoff=CUTOFF
            )
    for cutoff in (END, CUTOFF.replace(tzinfo=None), CUTOFF + timedelta(days=1)):
        with pytest.raises(ValueError):
            verify_valuation_readback(
                _snapshot(), EXPECTED, body=BODY, calendar=_session(), cutoff=cutoff
            )
    with pytest.raises(ValueError):
        verify_valuation_readback(
            _snapshot(),
            replace(EXPECTED, body_sha256=""),
            body=BODY,
            calendar=_session(),
            cutoff=CUTOFF,
        )


@pytest.mark.parametrize(
    "body",
    [
        _body(_ROW, _ROW),
        _body(_ROW, has_more=True),
        _body(_ROW, count=2),
        _body(_ROW, ["000002.SZ", "20261026", 1, 1, 1, 1]),
        _body(_ROW[:-1]),
        _body(_ROW, fields=["ts_code", "trade_date", "pe_ttm", "pb", "total_mv", "pb"]),
        BODY.replace(b'"code": 0', b'"code": 1,"code": 0'),
        _body(_ROW, ["000002.SZ", *_ROW[1:]], ["000002.SZ", *_ROW[1:]]),
    ],
)
def test_valuation_rejects_ambiguous_or_incomplete_original(body: bytes) -> None:
    expected = replace(EXPECTED, body_sha256=hashlib.sha256(body).hexdigest())
    with pytest.raises(ValueError):
        verify_valuation_readback(
            _snapshot(expected=expected), expected, body=body, calendar=_session(), cutoff=CUTOFF
        )


def test_valuation_hash_covers_unselected_rows_and_wire_bytes() -> None:
    body = _body(_ROW, ["000002.BJ", *_ROW[1:]])
    expected = replace(EXPECTED, body_sha256=hashlib.sha256(body).hexdigest())
    snap = _snapshot(expected=expected)
    verify_valuation_readback(snap, expected, body=body, calendar=_session(), cutoff=CUTOFF)
    for edited in (body + b" ", body.replace(b"000002.BJ", b"000003.BJ")):
        with pytest.raises(ValueError, match="valuation_body"):
            verify_valuation_readback(
                snap, expected, body=edited, calendar=_session(), cutoff=CUTOFF
            )


@pytest.mark.parametrize(
    "change",
    [{"is_active": False}, {"exchange": "SSE"}, {"asset_type": "etf"}, {"currency": "USD"}],
)
def test_valuation_requires_verified_stock_identity(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        verify_valuation_readback(
            _snapshot(master=change), EXPECTED, body=BODY, calendar=_session(), cutoff=CUTOFF
        )


def test_valuation_rechecks_current_calendar_dataset_and_open_session() -> None:
    for wrong in (
        {"exchange": "SSE"},
        {"is_open": False},
        {"dataset": "tushare.exchange_calendar.raw"},
        {"cutoff": END},
    ):
        calendar = _calendar(**{"day": DAY, "exchange": "SZSE", "cutoff": CUTOFF, **wrong})
        with pytest.raises(ValueError):
            verify_valuation_readback(
                _snapshot(), EXPECTED, body=BODY, calendar=calendar, cutoff=CUTOFF
            )


def test_valuation_readback_rejects_normalized_clock_text() -> None:
    snapshot = _snapshot(changes={"available_at": "2026-10-27T17:00:00+07:60"})
    with pytest.raises(ValueError):
        verify_valuation_readback(snapshot, EXPECTED, body=BODY, calendar=_session(), cutoff=CUTOFF)
