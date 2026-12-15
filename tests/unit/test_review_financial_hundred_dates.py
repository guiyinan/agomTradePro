"""The hundred-issuer rule keeps evidence separate from production authority."""

import hashlib
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from scripts.review_financial_hundred_dates import (
    _calendar,
    _check_intents,
    _check_unqualified,
    _compare,
    _fields,
    _reference,
    _review_source,
    _same_inventory,
    main,
)


def _saved_calendar() -> dict[str, object]:
    return {
        "publication_status": "published",
        "must_not_execute": True,
        "must_not_use_for_decision": True,
        "blocked_reason": "exchange_calendar_reference_only",
        "audit": {"outcome": "published"},
        "as_of": "2026-12-15T05:28:00Z",
        "publication": {
            "dataset_key": "data_center.exchange_calendar_snapshot",
            "exchange": "SZSE",
            "publication_hash": "1" * 64,
            "published_at": "2026-12-15T05:27:00Z",
            "response_expires_at": "2026-12-15T06:26:00Z",
            "coverage_start": "2026-10-29",
            "coverage_end": "2026-11-02",
        },
        "calendar_days": [
            {
                "calendar_date": day,
                "previous_open_date": prior,
                "is_open": opened,
                "exchange": "SZSE",
            }
            for day, prior, opened in [
                ("2026-10-29", "2026-10-28", True),
                ("2026-10-30", "2026-10-29", True),
                ("2026-10-31", "2026-10-30", False),
                ("2026-11-01", "2026-10-30", False),
                ("2026-11-02", "2026-10-30", True),
            ]
        ],
    }


def test_strict_next_open_is_reference_only() -> None:
    days, expired = _calendar(_saved_calendar(), datetime(2026, 12, 15, 6, 26, tzinfo=UTC))
    assert expired
    assert days[date(2026, 10, 30)] == date(2026, 11, 2)
    assert days[date(2026, 11, 2)] is None
    assert days[date(2026, 10, 29)] == date(2026, 10, 30)


@pytest.mark.parametrize(
    "key,value",
    [
        ("exchange", "SSE"),
        ("is_open", 1),
        ("previous_open_date", "2026-10-28"),
        ("calendar_date", "2026-11-02"),
        ("calendar_date", "2026-10-30"),
    ],
)
def test_incomplete_or_ambiguous_calendar(key: str, value: object) -> None:
    raw = _saved_calendar()
    days = raw["calendar_days"]
    assert isinstance(days, list)
    days[2][key] = value
    with pytest.raises(ValueError):
        _calendar(raw, datetime(2026, 12, 15, 8, tzinfo=UTC))


@pytest.mark.parametrize("change", ["missing", "extra", "future", "naive", "permissions"])
def test_invalid_calendar(change: str) -> None:
    raw = _saved_calendar()
    days = raw["calendar_days"]
    assert isinstance(days, list)
    if change == "missing":
        days.pop()
    elif change == "extra":
        days.append(days[0])
    elif change == "future":
        raw["as_of"] = "2026-12-15T05:55:00Z"
    elif change == "permissions":
        raw["must_not_use_for_decision"] = False
    else:
        raw["as_of"] = "2026-12-15T05:28:00"
    with pytest.raises(ValueError):
        _calendar(raw, datetime(2026, 12, 15, 5, 35, tzinfo=UTC))


def test_longyuan_disagreement_does_not_move_or_copy_dates() -> None:
    main = _review_source("2026-10-30", "2026-10-28", None, True)
    assert main == ["source_notice_conflict", "next_session_unverified", "calendar_expired"]
    assert _review_source("2026-10-30", "2026-10-30", None, True) == main[1:]
    assert _review_source("2026-10-30", None, date(2026, 11, 2), False) == ["source_unverified"]
    assert _review_source("2026-10-30", "2026-10-31", date(2026, 11, 2), False) == [
        "source_notice_conflict"
    ]
    assert not _review_source("2026-10-30", "2026-10-30", date(2026, 11, 2), False)
    with pytest.raises(ValueError):
        _review_source("2026-10-30", "2026-10-30", date(2026, 10, 30), False)


@pytest.mark.parametrize(
    "unit,issuer,raw,expected",
    [
        ("CNY", "1.10", "1.1", "exact_amount"),
        ("CNY", "1.10", "1.104", "mismatch"),
        ("percent", "-36.83", "-36.828728718819", "printed_precision"),
        ("percent", "-36.83", "-36.824", "mismatch"),
        ("percent", "3.70", "3.7", "printed_precision"),
        ("percent", "3.70", "3.705", "mismatch"),
        ("percent", None, "1.227", "no_issuer_value"),
        ("CNY", "1.10", None, "no_source_value"),
    ],
)
def test_numeric_checks(unit: str, issuer: str | None, raw: str | None, expected: str) -> None:
    assert _compare(unit, issuer, raw) == expected


@pytest.mark.parametrize(
    "invalid", [True, 1, 1.01, "NaN", "-Infinity", " 1", "1e999", "1,000.0", "1.00%", ""]
)
def test_malformed_numbers(invalid: object) -> None:
    with pytest.raises(ValueError):
        _compare("percent", "1.00", invalid)
    with pytest.raises(ValueError):
        _compare("CNY", invalid, None)


def test_revenue_subtotal_and_comparative_are_not_interchangeable() -> None:
    filing = {"issuer_decimal": "51.33", "unit": "percent"}
    pair = {
        "total_current": {"printed": "12.00"},
        "total_previous": {"printed": "8.00"},
        "operating_current": {"printed": "12.00"},
        "operating_previous": {"printed": "7.99"},
        "growth_review": "not_comparable",
        "summary_is_total": False,
    }
    assert _reference("TOTALOPERATEREVETZ", filing, pair) is None
    assert (
        _reference("TOTALOPERATEREVE", {"issuer_decimal": "11.99", "unit": "CNY"}, pair) == "12.00"
    )
    pair["growth_review"] = "amounts_equal_in_both_periods"
    with pytest.raises(ValueError):
        _reference("TOTALOPERATEREVETZ", filing, pair)
    pair["operating_previous"] = {"printed": "8.00"}
    assert _reference("TOTALOPERATEREVETZ", filing, pair) == "51.33"
    assert filing["issuer_decimal"] == "51.33"


@pytest.mark.parametrize("code", ["001289", "001289.SZ"])
def test_catalog_entry_cannot_be_assumed_qualified(code: str) -> None:
    coverage = {
        "identity": {
            "read_only": "on",
            "isolation": "repeatable read",
            "at": "2026-12-15T11:06:42Z",
        },
        "entries": [{"code": code, "in_window": 1}],
    }
    assert _check_unqualified(coverage, {"000504.SZ"}).tzinfo == UTC
    with pytest.raises(ValueError):
        _check_unqualified(coverage, {"001289.SZ"})


def test_field_routing_requires_independent_source_and_time() -> None:
    main = {str(i): "2" for i in range(7)}
    balance = {"TOTAL_ASSETS": "2", "TOTAL_EQUITY": "1", "TOTAL_LIABILITIES": "1"}
    refs: dict[str, object] = {
        k: {"issuer_decimal": v, "unit": "CNY"} for k, v in (main | balance).items()
    }
    pair: dict[str, object] = {
        "asset_code": "001289.SZ",
        "issuer_notice": "2026-10-30",
        "main_notice": "2026-10-28",
        "balance_notice": "2026-10-30",
    }
    rows: list[dict[str, object]] = [
        {
            "asset": "001289.SZ",
            "role": "Main",
            "request_id": "main",
            "audit": 1,
            "notice": "2026-10-28",
            "values": main,
            "currency": "CNY",
        },
        {
            "asset": "001289.SZ",
            "role": "Balance",
            "request_id": "balance",
            "audit": 2,
            "notice": "2026-10-30",
            "values": balance,
            "currency": None,
        },
    ]
    result = _fields(pair, rows, refs, {}, None, True)
    assert len(result) == 10
    for r in result:
        issues = r["holds"]
        assert isinstance(issues, list)
        assert ("source_notice_conflict" in issues) == (r["role"] == "Main")
        assert ("currency_unverified" in issues) == (r["role"] == "Balance")
        assert r["numeric_comparison"] == "exact_amount"
        assert {
            "calendar_expired",
            "next_session_unverified",
            "source_qualification_absent",
            "live_session_witness_absent",
        } <= set(issues)
        assert r["eligible_for_approval"] is False
    assert rows[0]["notice"] == "2026-10-28"
    with pytest.raises(ValueError):
        _fields(pair, rows[::-1], refs, {}, None, True)
    pair["balance_notice"] = None
    rows[1] = {
        "asset": "001289.SZ",
        "role": "Balance",
        "request_id": "balance",
        "audit": 2,
        "blocked": True,
    }
    unverified = _fields(pair, rows, refs, {}, date(2026, 11, 2), False)
    assert sum(v["numeric_comparison"] == "no_source_value" for v in unverified) == 3
    rows[1]["values"] = balance
    with pytest.raises(ValueError):
        _fields(pair, rows, refs, {}, None, True)


@pytest.mark.parametrize(
    "bad",
    ["scope", "order", "period", "binding", "ceiling", "oid", "image", "candidate", "database"],
)
def test_cannot_mix_calendar_and_source_intents(bad: str) -> None:
    identity: dict[str, object] = {
        "candidate": "1" * 40,
        "image": "image",
        "database": "isolated",
        "oid": 123,
        "manifest_sha256": "b" * 64,
        "index": 3,
    }
    binding: dict[str, object] = {"scope": "a" * 64, "oid": 123}
    codes = ["001289.SZ"] + [str(i) for i in range(99)]
    src: dict[str, object] = {
        **identity,
        "scope": "a" * 64,
        "order": codes,
        "ceiling": 200,
        "period": "2026-09-30",
        "binding": binding,
        "action": "follow",
    }
    calendar = {**identity, "action": "clock"}
    _check_intents(src, calendar, binding, codes, "2026-09-30")
    with pytest.raises(ValueError):
        _check_intents({**src, bad: None}, calendar, binding, codes, "2026-09-30")


@pytest.mark.parametrize(
    "key", ["oid", "database", "cluster", "at", "authority", "current", "image", "sha"]
)
def test_inventory_change_cannot_attest_absence(key: str) -> None:
    identity: dict[str, object] = {
        "read_only": "on",
        "isolation": "repeatable read",
        "oid": 5,
        "cluster": "25",
        "database": "first",
        "at": "2026-12-15T10:52:38Z",
    }
    before: dict[str, object] = {
        "identity": identity,
        "current": [],
        "image": "v1",
        "authority": {},
        "sha": "1" * 40,
    }
    after: dict[str, object] = {**before, "identity": {**identity, "at": "2026-12-15T11:06:42Z"}}
    _same_inventory(before, after)
    if key in identity:
        after["identity"] = {
            **identity,
            "at": "2026-12-15T11:06:42Z",
            key: identity["at"] if key == "at" else "changed",
        }
    else:
        after[key] = "changed"
    with pytest.raises(ValueError):
        _same_inventory(before, after)


def test_unfinished_review_cannot_publish_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "data02-capacity-review-20261215" / "exit-recheck"
    folder.mkdir(parents=True)
    data = (
        b'{"date-inputs.json":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
    )
    (folder / "review-inputs.json").write_bytes(data)
    output = tmp_path / "should-not-exist.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "review",
            "--evidence-root",
            str(tmp_path),
            "--index-sha256",
            hashlib.sha256(data).hexdigest(),
            "--output",
            str(output),
        ],
    )
    with pytest.raises(ValueError):
        main()
    assert not output.exists()
