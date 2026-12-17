"""Regression tests for the DATA-02 protected daily coverage preflight."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from scripts.review_personal_daily_coverage import review_coverage

STAMP = datetime(2026, 12, 17, 10, 15, tzinfo=UTC)


def _inputs() -> dict[str, Any]:
    inputs: dict[str, Any] = {
        "stocks": frozenset(("111111.SH",)),
        "funds": frozenset(("222222.SZ",)),
        "fields": {
            "all": {"latest_quote": ["current_price", "snapshot_at"], "price_history": ["close"]},
            "equities": {"valuation": ["pb"], "financials": ["roe"], "period_end": "2026-09-30"},
            "etfs": {"fund_nav": ["nav", "available_at"]},
        },
        "observed_at": STAMP,
        "session": STAMP.date(),
        "pointers": {},
        "records": {},
    }
    for name in ("quote", "price", "valuation", "financial", "nav"):
        inputs["pointers"][name] = {"pointer_present": True, "pointer_eligible": True}
        when = {"quote": STAMP.isoformat(), "financial": "2026-09-30"}.get(name, "2026-12-17")
        inputs["records"][name] = {
            c: {"exact_facts": [2, when, 2, 2], "current_members": [1, when, 1, 1, 1, 1]}
            for c in inputs["stocks"] | inputs["funds"]
        }
    return inputs


def test_no_day_or_live_coverage_granted_by_metadata() -> None:
    result = review_coverage(**_inputs())
    assert result["required_cells"] == 10
    assert result["metadata_holds"] == 0
    assert result["days_credited"] == 0
    assert result["datasets"]["nav"]["review"] == {"independent_review_required": 1}
    assert result["datasets"]["financial"]["applicable"] == 1
    assert "111111" not in str(result) and "222222" not in str(result)


def test_stale_publication_does_not_inherit_latest_stored_date() -> None:
    a = _inputs()
    a["records"]["price"]["111111.SH"]["current_members"][1] = "2026-09-30"
    a["records"]["nav"]["222222.SZ"]["current_members"] = None
    a["records"]["nav"]["222222.SZ"]["bare_nav_candidate"] = [1, "2026-12-17", 1, 1]
    r = review_coverage(**a)
    assert r["metadata_holds"] == 2
    assert r["datasets"]["price"]["review"]["prior_date_review"] == 1
    assert r["datasets"]["nav"]["review"] == {"not_a_member": 1}


def test_reject_wrong_financial_period_and_blocked_pointer() -> None:
    a = _inputs()
    a["records"]["financial"]["111111.SH"]["current_members"][1] = "2026-06-30"
    a["records"]["nav"]["222222.SZ"]["current_members"] = None
    a["pointers"]["nav"]["pointer_eligible"] = False
    review = review_coverage(**a)
    assert review["datasets"]["financial"]["review"] == {"period_review": 1}
    assert review["datasets"]["nav"]["review"] == {"pointer_blocked": 1}
    assert review["metadata_holds"] == 2


def test_unpublished_facts_missing_nav_and_overlapping_holds() -> None:
    a = _inputs()
    for name in ("nav", "financial"):
        a["pointers"][name] = {"pointer_present": False, "pointer_eligible": False}
        for row in a["records"][name].values():
            row["current_members"] = None
    a["records"]["nav"]["222222.SZ"]["exact_facts"] = None
    a["records"]["valuation"]["111111.SH"]["current_members"][-1] = 0
    r = review_coverage(**a)
    assert r["metadata_holds"] == 2
    assert r["datasets"]["nav"]["review"] == {"facts_absent": 1}
    assert r["datasets"]["financial"]["review"] == {"no_publication": 1}
    assert r["datasets"]["valuation"]["review"] == {"incomplete_evidence": 1}


def test_local_trade_date_and_future_quote_same_day() -> None:
    a = _inputs()
    for code, stamp in (
        ("111111.SH", STAMP + timedelta(seconds=1)),
        ("222222.SZ", STAMP - timedelta(hours=17)),
    ):
        row = a["records"]["quote"][code]
        row["current_members"][1] = row["exact_facts"][1] = stamp.isoformat()
    assert review_coverage(**a)["datasets"]["quote"]["review"] == {
        "future": 1,
        "independent_review_required": 1,
    }


@pytest.mark.parametrize(
    "defect",
    [
        "missing",
        "extra",
        "empty",
        "duplicate",
        "type",
        "naive",
        "mixed",
        "future",
        "bad_count",
        "unbound",
        "contradiction",
    ],
)
def test_reject_malformed_or_incomplete_input(defect: str) -> None:
    a = _inputs()
    if defect == "missing":
        del a["records"]["quote"]["222222.SZ"]
    if defect == "extra":
        a["records"]["extra"] = {}
    if defect == "empty":
        a["stocks"] = a["funds"] = frozenset()
    if defect == "duplicate":
        a["fields"]["all"]["price_history"] = ["close", "close"]
    if defect == "type":
        a["pointers"]["nav"]["pointer_eligible"] = 1
    if defect == "naive":
        a["observed_at"] = STAMP.replace(tzinfo=None)
    if defect == "mixed":
        a["funds"] = a["stocks"]
    if defect == "future":
        a["session"] = date(2026, 12, 18)
    if defect == "bad_count":
        a["records"]["financial"]["111111.SH"]["current_members"][2] = True
    if defect == "unbound":
        a["records"]["quote"]["111111.SH"]["exact_facts"][1] = "2026-12-16T00:00:00+00:00"
    if defect == "contradiction":
        a["pointers"]["quote"]["pointer_present"] = False
    with pytest.raises(ValueError):
        review_coverage(**a)
