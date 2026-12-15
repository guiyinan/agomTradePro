"""Build an isolated, non-executable scope from two independent retained-body readbacks."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path

from apps.data_center.application.financial_scope_capacity_receipt import canonical_sha256
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from scripts.reconcile_financial_source_dates import (
    _clock,
    _day,
    _hash,
    _require,
    _response,
    verify_readback,
)
from scripts.review_financial_hundred_dates import review
from scripts.screen_financial_expansion import _obj, _seq, _text, _write


def _lease(snapshot: dict[str, object], oid: object, when: datetime) -> datetime:
    before, after = (_seq(snapshot[key]) for key in ("lease_before", "lease_after"))
    _require(len(before) == len(after) == 7, "Incomplete lease observation")
    expiry = datetime.fromisoformat(_text(before[2]))
    for observed in (before, after):
        _require(
            observed[0] == "required"
            and observed[1] is True
            and datetime.fromisoformat(_text(observed[2])) == expiry
            and expiry.utcoffset() is not None
            and when < expiry
            and canonical_sha256(observed[3:])
            == canonical_sha256(["on", "read committed", oid, snapshot["pid"]]),
            "Invalid read-only audit lease",
        )
    return expiry


def _verify_reopen(
    rows: list[dict[str, object]],
    old: dict[str, object],
    new: dict[str, object],
    intent: dict[str, object],
    capture: dict[str, object],
) -> None:
    step = _obj(intent["step"])
    binding = _obj(step["binding"])
    expected = {k: v for k, v in capture.items() if k not in ("interruption", "interruption180")}
    _require(
        canonical_sha256(step) == canonical_sha256(expected)
        and step["market"] == binding["market"]
        and step["oid"] == binding["oid"],
        "Reopened a different capture",
    )
    when = _clock(intent["at"])
    _require(bool(rows) and _clock(rows[-1]["completed"]) <= when, "Reopen precedes capture")
    for proof in (old, new):
        verify_readback(proof, rows, binding)
    _require(
        old["pid"] != new["pid"]
        and _lease(old, step["oid"], when) == _lease(new, step["oid"], when)
        and all(
            canonical_sha256(old[key]) == canonical_sha256(new[key])
            for key in (
                "provider_id",
                "metadata",
                "dns_blocked_slots",
                "request_timeout_slots",
                "bodies",
            )
        )
        and old["quarantines"] == new["quarantines"] == []
        and new["blocked_native"] == [],
        "Independent snapshot changed or native parser failed",
    )
    ledger: list[list[object]] = []
    counts: Counter[str] = Counter()
    for r in rows:
        if "egress_error" in r:
            continue
        role = _text(r["role"])
        counts[role + "|ok"] += 1
        counts[role + "|stored|caller_declared"] += 1
        ledger.append(
            [
                r["slot"],
                role,
                r["asset"],
                r["audit"],
                r["request_id"],
                _hash(r["body_sha256"]),
                r["notice"],
                "ok",
            ]
        )
    _require(
        type(new["bodies"]) is int
        and len(ledger) == new["bodies"]
        and canonical_sha256(counts) == canonical_sha256(new["native_stats"])
        and canonical_sha256(ledger) == _hash(new["native_sha256"]),
        "Native endpoint ledger mismatch",
    )


def _endpoint(pair: dict[str, object], row: dict[str, object]) -> dict[str, object]:
    role = _text(row["role"])
    notice = row.get("notice")
    _require(
        row["asset"] == pair["asset_code"] and notice == pair[role.lower() + "_notice"],
        "Endpoint mismatch",
    )
    conflict = notice is not None and notice != pair["issuer_notice"]
    cells = [_obj(c) for c in _seq(pair["fields"]) if _obj(c)["role"] == role]
    _require(
        len({_text(c["field"]) for c in cells}) == len(cells) == {"Main": 7, "Balance": 3}[role],
        "Incomplete field identity",
    )
    for cell in cells:
        holds = _seq(cell["holds"])
        _require(
            cell["eligible_for_approval"] is False
            and cell["audit"] == row["audit"]
            and cell["request_id"] == row["request_id"]
            and "source_qualification_absent" in holds
            and "live_session_witness_absent" in holds
            and ("source_notice_conflict" in holds) == conflict
            and ("source_unverified" in holds) == (notice is None),
            "Field lost its audit link or isolation",
        )
    return {
        "slot": row["slot"],
        "request_id": row["request_id"],
        "audit": row["audit"],
        "status": "missing" if notice is None else "notice_conflict" if conflict else "aligned",
        "notice": notice,
        "body_sha256": row.get("body_sha256"),
        "egress_error": row.get("egress_error"),
        "fields": cells,
    }


def _pilot_dates(
    observations: list[object], rows: list[dict[str, object]], period: str
) -> dict[str, object]:
    """Compare literal calendar days for the one pilot with retained raw date columns."""
    main, balance = (_obj(item) for item in observations)
    first, second = (_obj(item["columns"]) for item in (main, balance))
    _require(
        _text(first["ORG_CODE"]) == second["ORG_CODE"] and rows[0]["asset"] == rows[1]["asset"],
        "Different pilot issuers",
    )
    for raw, row, role in zip((main, balance), rows, ("Main", "Balance"), strict=True):
        columns = _obj(raw["columns"])
        _require(
            all(raw[k] == row[k] for k in ("asset", "audit", "body_sha256", "params_sha256"))
            and raw["role"] == row["role"] == role
            and type(raw["raw_notice_count"]) is int
            and raw["raw_notice_count"] == 1
            and columns["SECUCODE"] == row["asset"]
            and columns["REPORT_DATE"] == period + " 00:00:00"
            and columns["NOTICE_DATE"] == _text(row["notice"]) + " 00:00:00",
            "Pilot row or original date mismatch",
        )
    return {
        "asset_code": main["asset"],
        "main_notice_raw": first["NOTICE_DATE"],
        "main_update_raw": _text(first["UPDATE_DATE"]),
        "balance_notice_raw": second["NOTICE_DATE"],
        "notice_gap_days": (_day(rows[1]["notice"]) - _day(rows[0]["notice"])).days,
    }


def prepare(evidence: Path, index_sha256: str) -> dict[str, object]:
    """Rebuild a code-ordered review roster with the original capture slots and all holds."""
    root = evidence / "data02-capacity-review-20261215" / "exit-recheck"
    pins = read_first_batch_json(root, "scope-inputs.json", _hash(index_sha256))
    report = review(evidence, _hash(pins["review-inputs.json"]))
    inputs = read_first_batch_json(root, "review-inputs.json", _hash(pins["review-inputs.json"]))
    dates = read_first_batch_json(root, "date-inputs.json", _hash(inputs["date-inputs.json"]))
    capture = read_first_batch_json(root, "last20-intent.json", _hash(dates["last20-intent.json"]))
    intent = read_first_batch_json(
        root, "native-reopen-a-intent.json", _hash(pins["native-reopen-a-intent.json"])
    )
    data = _response(root, dates, "last20-result.json")
    rows = [_obj(r) for r in _seq(data["records"])]
    old = _response(root, dates, "independent-result.json")
    new = _response(root, pins, "native-reopen-a-result.json")
    _verify_reopen(rows, old, new, intent, _obj(capture["step"]))
    _require(
        report["records_sha256"] == new["records_sha256"]
        and report["eligible_fields"] == 0
        and report["publication_authorized"] is False
        and report["must_not_use_for_decision"] is True,
        "Review no longer covers this isolated snapshot",
    )
    roster: dict[str, dict[str, object]] = {}
    stats: Counter[str] = Counter()
    for i, issuer in enumerate(_seq(report["issuers"])):
        pair = _obj(issuer)
        code = _text(pair["asset_code"])
        endpoints = {_text(r["role"]): _endpoint(pair, r) for r in rows[2 * i : 2 * i + 2]}
        states = [v["status"] for v in endpoints.values()]
        _require(
            set(endpoints) == {"Main", "Balance"} and code not in roster,
            "Missing or duplicate endpoint",
        )
        status = (
            "missing"
            if "missing" in states
            else "notice_conflict" if "notice_conflict" in states else "aligned"
        )
        stats[status] += 1
        roster[code] = {
            "period_end": pair["period_end"],
            "issuer_notice": pair["issuer_notice"],
            "historical_notice": pair["historical_notice"],
            "pdf_sha256": pair["pdf_sha256"],
            "field_evidence_sha256": pair["field_evidence_sha256"],
            "endpoints": endpoints,
            "pair_status": status,
            "source_published_at": None,
            "available_at": None,
        }
    order = sorted(roster)
    _require(
        len(order) == 100 and canonical_sha256(order) == report["membership_sha256"],
        "Different screened membership",
    )
    return {
        "schema": "data02.isolated-hundred-scope.v1",
        "inputs_sha256": index_sha256,
        "candidate": _obj(intent["step"])["candidate"],
        "probe_sha256": _hash(intent["probe_sha256"]),
        "host_sha256": _hash(intent["host_sha256"]),
        "review_sha256": canonical_sha256(report),
        "membership_sha256": report["membership_sha256"],
        "native_sha256": new["native_sha256"],
        "records_sha256": new["records_sha256"],
        "pair_counts": dict(stats),
        "native_bodies": new["bodies"],
        "pilot_dates": _pilot_dates(
            _seq(old["longyuan"]), rows[:2], _text(_obj(intent["step"])["period"])
        ),
        "roster": {c: roster[c] for c in order},
        "eligible_fields": 0,
        "must_not_execute": True,
        "must_not_use_for_decision": True,
        "production_scope_frozen": False,
        "publication_authorized": False,
        "external_request_budget": 0,
        "production_write_budget": 0,
    }


def main() -> int:
    """Write a new review file only when all original projections agree."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = prepare(args.evidence_root, args.index_sha256)
    _write(args.output, result)
    print("Isolated pairs", result["pair_counts"], "native bodies", result["native_bodies"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
