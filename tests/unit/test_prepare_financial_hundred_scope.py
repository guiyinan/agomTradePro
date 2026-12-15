"""An isolated scope preserves role-specific failures without promoting source evidence."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from apps.data_center.application.financial_scope_capacity_receipt import canonical_sha256
from scripts.prepare_financial_hundred_scope import _endpoint, _pilot_dates, _verify_reopen, main


def _sample():
    rows = [
        {
            "slot": 0,
            "role": "Main",
            "asset": "001289.SZ",
            "audit": 12,
            "request_id": "r1",
            "body_sha256": "a" * 64,
            "notice": "2026-10-28",
        },
        {
            "slot": 1,
            "role": "Balance",
            "asset": "001289.SZ",
            "audit": 13,
            "request_id": "r2",
            "blocked": True,
            "egress_error": "EGRESS_TIMEOUT",
            "completed": "2026-12-15T14:54:58+00:00",
        },
    ]
    binding = {"oid": 123, "market": "c" * 64}
    step = {"binding": binding, "oid": 123, "candidate": "a" * 40, "market": binding["market"]}
    intent = {
        "at": "2026-12-15T16:24:26+00:00",
        "step": step.copy(),
        "probe_sha256": "1" * 64,
        "host_sha256": "2" * 64,
    }

    def snapshot(pid):
        lease = ["required", True, "2026-12-26T10:16:36+00:00", "on", "read committed", 123, pid]
        return {
            "read_only": "on",
            "level": "repeatable read",
            "pid": pid,
            "count": 2,
            "audits": 2,
            "bodies": 1,
            "records_sha256": canonical_sha256(rows),
            "market": binding["market"],
            "dns_blocked_slots": [],
            "request_timeout_slots": [1],
            "metadata": {},
            "quarantines": [],
            "provider_id": 3,
            "lease_before": lease,
            "lease_after": lease.copy(),
        }

    old = snapshot(1)
    new = snapshot(2)
    new.update(
        native_stats={"Main|ok": 1, "Main|stored|caller_declared": 1},
        blocked_native=[],
        native_sha256=canonical_sha256(
            [[0, "Main", "001289.SZ", 12, "r1", "a" * 64, "2026-10-28", "ok"]]
        ),
    )
    return rows, old, new, intent, dict(step, interruption={}, interruption180={})


def test_reopen_matches_each_original_without_reissuing_failed_request():
    rows, old, new, intent, capture = _sample()
    new["lease_after"][2] = "2026-12-26T18:16:36+08:00"
    _verify_reopen(rows, old, new, intent, capture)


@pytest.mark.parametrize(
    "change",
    [
        "pid",
        "lease",
        "truncated",
        "premature",
        "expired",
        "cohort",
        "role",
        "notice",
        "body",
        "slot",
        "audit",
        "failure",
        "partial",
        "scope",
        "digest",
        "authority",
        "blocked",
    ],
)
def test_reopen_rejects_substitution_even_after_rehash(change):
    rows, old, new, intent, capture = _sample()
    if change == "pid":
        new["pid"] = old["pid"]
        new["lease_after"] = new["lease_before"] = old["lease_before"]
    elif change == "lease":
        new["lease_after"][1] = 1
    elif change == "truncated":
        new["lease_before"] = []
    elif change == "premature":
        intent["at"] = "2026-12-15T14:54:57+00:00"
    elif change == "expired":
        intent["at"] = "2026-12-26T10:16:36+00:00"
    elif change == "cohort":
        intent["step"]["candidate"] = "f" * 40
    elif change in {"role", "notice", "body", "slot", "audit"}:
        name = "body_sha256" if change == "body" else change
        rows[0][name] = {
            "role": "Balance",
            "notice": "2026-10-30",
            "body": "b" * 64,
            "slot": 1,
            "audit": 22,
        }[change]
        new["records_sha256"] = old["records_sha256"] = canonical_sha256(rows)
    elif change == "failure":
        new["request_timeout_slots"] = []
    elif change == "partial":
        new["native_stats"]["Main|ok"] = True
    elif change == "scope":
        new["native_stats"] = {"Main|ok": 1, "Main|stored|verified": 1}
    elif change == "digest":
        new["native_sha256"] = "d" * 64
    elif change == "authority":
        new["provider_id"] = 4
    elif change == "blocked":
        new["blocked_native"] = [[0, "Main", "001289.SZ", "error"]]
    with pytest.raises(ValueError):
        _verify_reopen(rows, old, new, intent, capture)


def _case():
    rows, *_ = _sample()
    pair = {
        "asset_code": "001289.SZ",
        "issuer_notice": "2026-10-30",
        "main_notice": "2026-10-28",
        "balance_notice": None,
    }
    pair["fields"] = [
        {
            "role": r["role"],
            "request_id": r["request_id"],
            "audit": r["audit"],
            "field": str(n),
            "eligible_for_approval": False,
            "numeric_comparison": "no_source_value" if i else "exact_amount",
            "holds": [
                "source_qualification_absent",
                "live_session_witness_absent",
                "source_unverified" if i else "source_notice_conflict",
            ],
        }
        for i, r in enumerate(rows)
        for n in range(3 if i else 7)
    ]
    return pair, rows


def test_conflict_and_absence_cannot_contaminate_other_role():
    pair, rows = _case()
    first = _endpoint(pair, rows[0])
    assert first["status"] == "notice_conflict" and first["notice"] == "2026-10-28"
    missing = _endpoint(pair, rows[1])
    assert missing["status"] == "missing" and missing["body_sha256"] is None
    assert missing["egress_error"] == "EGRESS_TIMEOUT"
    pair["balance_notice"] = "2026-10-30"
    rows[1].pop("blocked")
    rows[1].pop("egress_error")
    rows[1].update(body_sha256="b" * 64, notice="2026-10-30")
    for field in pair["fields"][7:]:
        field["holds"].remove("source_unverified")
        field["numeric_comparison"] = "exact_amount"
    matched = _endpoint(pair, rows[1])
    assert matched["status"] == "aligned" and len(matched["fields"]) == 3
    assert _endpoint(pair, rows[0]) == first


@pytest.mark.parametrize(
    "change",
    ["audit", "request_id", "duplicate", "holds", "eligible_for_approval", "notice", "asset"],
)
def test_field_association_is_exact(change):
    pair, rows = _case()
    cell = pair["fields"][0]
    if change == "duplicate":
        pair["fields"][1]["field"] = cell["field"]
    elif change == "holds":
        cell["holds"].remove("source_notice_conflict")
    elif change == "notice":
        pair["main_notice"] = pair["issuer_notice"]
    elif change == "asset":
        rows[0]["asset"] = "002222.SZ"
    else:
        cell[change] = True
    with pytest.raises(ValueError):
        _endpoint(pair, rows[0])


def test_unpinned_evidence_cannot_create_output(tmp_path: Path, monkeypatch):
    root = tmp_path / "data02-capacity-review-20261215" / "exit-recheck"
    root.mkdir(parents=True)
    (root / "scope-inputs.json").write_bytes(b"{}")
    output = tmp_path / "result.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "prepare",
            "--evidence-root",
            str(tmp_path),
            "--index-sha256",
            "c" * 64,
            "--output",
            str(output),
        ],
    )
    with pytest.raises(ValueError):
        main()
    assert not output.exists()


@pytest.mark.parametrize(
    "change", ["none", "update_as_notice", "issuer", "report", "audit", "offset"]
)
def test_pilot_preserves_midnight_literals_and_never_uses_the_update_as_a_notice(change):
    rows, *_ = _sample()
    rows[1].pop("blocked")
    rows[1].pop("egress_error")
    rows[1].update(notice="2026-10-30", body_sha256="b" * 64)
    raw = []
    for row in rows:
        row["params_sha256"] = "c" * 64
        raw.append(
            {
                **row,
                "raw_notice_count": 1,
                "columns": {
                    "SECUCODE": row["asset"],
                    "ORG_CODE": "10135269",
                    "REPORT_DATE": "2026-09-30 00:00:00",
                    "NOTICE_DATE": row["notice"] + " 00:00:00",
                },
            }
        )
    main = raw[0]["columns"]
    main["UPDATE_DATE"] = "2026-10-30 00:00:00"
    if change == "none":
        result = _pilot_dates(raw, rows, "2026-09-30")
        assert result == {
            "asset_code": "001289.SZ",
            "main_notice_raw": "2026-10-28 00:00:00",
            "main_update_raw": "2026-10-30 00:00:00",
            "balance_notice_raw": "2026-10-30 00:00:00",
            "notice_gap_days": 2,
        }
        return
    if change == "update_as_notice":
        main["NOTICE_DATE"] = main["UPDATE_DATE"]
    elif change == "issuer":
        main["ORG_CODE"] = "99999999"
    elif change == "report":
        main["REPORT_DATE"] = "2026-06-30 00:00:00"
    elif change == "offset":
        main["NOTICE_DATE"] += "+08:00"
    elif change == "audit":
        raw[0]["audit"] = raw[1]["audit"]
    with pytest.raises(ValueError):
        _pilot_dates(raw, rows, "2026-09-30")
