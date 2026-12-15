"""Reconcile original filing dates with retained, independently reopened Main and Balance pairs."""

from __future__ import annotations

import argparse
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from apps.data_center.application.financial_scope_capacity_receipt import canonical_sha256
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from scripts.screen_financial_expansion import _INDEX, _codes, _obj, _seq, _text, _write, screen


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _day(value: object) -> date:
    day = date.fromisoformat(_text(value))
    _require(day.isoformat() == value, "Expected an exact calendar date")
    return day


def _clock(value: object) -> datetime:
    clock = datetime.fromisoformat(_text(value))
    _require(clock.utcoffset() == timedelta(0), "Expected a UTC observation")
    return clock


def _hash(value: object) -> str:
    text = _text(value)
    _require(re.fullmatch("[0-9a-f]{64}", text) is not None, "Invalid digest")
    return text


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def verify_readback(
    proof: dict[str, object], records: list[dict[str, object]], binding: dict[str, object]
) -> None:
    """Require the whole independently reread projection, including blocked responses."""
    _require(
        proof["read_only"] == "on"
        and proof["level"] == "repeatable read"
        and _positive(proof["pid"])
        and _positive(proof["count"])
        and _positive(proof["audits"])
        and proof["audits"] == proof["count"] == len(records)
        and _hash(proof["market"]) == _hash(binding["market"])
        and proof["records_sha256"] == canonical_sha256(records),
        "Independent source readback does not match",
    )


def _notice(row: dict[str, object], period: date, completed: datetime) -> str | None:
    if "egress_error" in row:
        _require(
            row.get("blocked") is True
            and row["egress_error"] in ("EGRESS_DNS_TIMEOUT", "EGRESS_TIMEOUT")
            and not set(row).intersection(
                {
                    "body_sha256",
                    "ciphertext_sha256",
                    "notice",
                    "values",
                    "currency",
                    "present",
                    "parse_error",
                    "parse_line",
                }
            ),
            "A failed transport cannot carry a response",
        )
        return None
    if "blocked" in row:
        _require(
            row["blocked"] is True
            and "notice" not in row
            and "values" not in row
            and _positive(row["parse_line"])
            and bool(_text(row["parse_error"])),
            "Ambiguous quarantine",
        )
        return None
    notice = _day(row["notice"])
    _require(
        period < notice <= completed.astimezone(ZoneInfo("Asia/Shanghai")).date(),
        "Notice outside observation",
    )
    return notice.isoformat()


def compare_dates(
    records: list[dict[str, object]],
    binding: dict[str, object],
    issuers: dict[str, str],
    order: list[str],
    period_end: str,
    history: str,
) -> list[dict[str, object]]:
    """Compare each source to the filing independently, without synthesizing an instant."""
    _require(
        bool(order)
        and len(order) == len(issuers)
        and set(order) == set(issuers)
        and len(records) == 2 * len(order),
        "Incomplete source pairs",
    )
    period = _day(period_end)
    _require(_day(history) > period, "Historical notice precedes period end")
    expected = canonical_sha256(binding)
    seen: set[tuple[str, object]] = set()
    previous: datetime | None = None
    results: list[dict[str, object]] = []
    for ordinal, asset in enumerate(order):
        source = issuers[asset]
        _require(_day(source) > period, "Filing precedes period end")
        conflicts = [] if history == source else ["historical"]
        unknown: list[str] = []
        notices: dict[str, str | None] = {}
        for offset, role in enumerate(("Main", "Balance")):
            slot = 2 * ordinal + offset
            row = records[slot]
            request = _text(row["request_id"])
            start, finish = _clock(row["began"]), _clock(row["completed"])
            _require(
                type(row["slot"]) is int
                and row["slot"] == slot
                and row["role"] == role
                and row["asset"] == asset
                and type(row["attempts"]) is int
                and row["attempts"] == 1
                and row["binding"] == expected
                and str(UUID(request)) == request
                and _positive(row["audit"])
                and start <= finish
                and (previous is None or previous <= start),
                "Source pair identity, clock or budget mismatch",
            )
            previous = finish
            notice = _notice(row, period, finish)
            _hash(row["params_sha256"])
            unique_keys = ["request_id", "audit", "params_sha256"]
            if "egress_error" not in row:
                _hash(row["body_sha256"])
                _hash(row["ciphertext_sha256"])
                unique_keys.append("ciphertext_sha256")
            # Identical raw responses (including empty results) need not be retransmissions.
            for key in unique_keys:
                identity = (key, row[key])
                _require(identity not in seen, "Duplicate observation")
                seen.add(identity)
            notices[role] = notice
            if notice is None:
                unknown.append(role)
            elif notice != source:
                conflicts.append(role)
        results.append(
            {
                "asset_code": asset,
                "period_end": period_end,
                "issuer_notice": source,
                "historical_notice": history,
                "main_notice": notices["Main"],
                "balance_notice": notices["Balance"],
                "disagreements": conflicts,
                "unverified": unknown,
                "historical_available_at_reusable": False,
            }
        )
    return results


def _issuer_dates(
    root: Path,
    index: dict[str, object],
    membership: str,
) -> tuple[dict[str, str], list[str]]:
    primary = _obj(index["current_hundred_szse_review"])
    follow = _obj(index["current_hundred_szse_followup"])
    _require(
        primary["membership_sha256"] == follow["membership_sha256"] == membership,
        "Issuer membership drift",
    )
    hashes = _obj(_obj(primary["evidence"])["sha256"])
    rows = read_first_batch_json(root, "summary/receipts.json", _hash(hashes["receipts.json"]))
    pins = _obj(_obj(follow["evidence"])["sha256"])
    supplement = read_first_batch_json(
        root, "followup/reconciled-3.json", _hash(pins["reconciled-3.json"])
    )
    _require(
        supplement["original_receipts_sha256"] == hashes["receipts.json"]
        and supplement["membership_sha256"] == membership,
        "Supplement mismatch",
    )
    resolved = {_text(_obj(r)["asset_code"]): _obj(r) for r in _seq(supplement["reconciled"])}
    _require(len(resolved) == len(_seq(supplement["reconciled"])), "Duplicate resolution")
    issuers: dict[str, str] = {}
    for item in _seq(rows["rows"]):
        entry = _obj(item)
        asset = _text(entry["asset"])
        _require(asset not in issuers, "Duplicate filing")
        if entry["state"] == "held":
            issuers[asset] = _text(resolved.pop(asset)["source_notice"])
        else:
            _require(entry["state"] == "accepted_identity_only", "Unknown filing state")
            issuers[asset] = _text(entry["original_notice_date"])
    _require(not resolved and canonical_sha256(list(issuers)) == membership, "Unmatched supplement")
    return issuers, _codes(supplement["date_conflicts"])


def _response(root: Path, pins: dict[str, object], name: str) -> dict[str, object]:
    job = read_first_batch_json(root, name, _hash(pins[name]))
    _require(type(job["exit"]) is int and job["exit"] == 0, "Unfinished isolated job")
    (result,) = _seq(job["response"])
    return _obj(result)


def _verify_interruption(
    journal: dict[str, object],
    records: list[dict[str, object]],
    binding: dict[str, object],
    provider: object,
    *,
    length: int = 20,
) -> None:
    """Account for every spent reservation at either observed interruption."""
    _require(length in (20, 180), "Unknown interruption")
    dns = {19} if length == 20 else {19, 49, 107, 121, 141, 151, 163}
    received = length - len(dns) - int(length == 180)
    audits = [_obj(v) for v in _seq(journal["audits"])]
    _require(
        len(audits) == length
        and journal["counts"] == [length, received, received]
        and len(records) >= length,
        "Incomplete interruption evidence",
    )
    last = _obj(journal["last"])
    _require(
        set(last) == {"slot", "role", "asset", "params_sha256", "request_id", "began", "binding"}
        and all(records[length - 1][key] == value for key, value in last.items()),
        "Failed attempt changed",
    )
    for pos, audit in enumerate(audits):
        row = records[pos]
        role = _text(row["role"])
        timeout = pos == 179
        failed = pos in dns or timeout
        expected_error = "EGRESS_TIMEOUT" if timeout else "EGRESS_DNS_TIMEOUT" if failed else ""
        expected_outcome = "failed" if timeout else "blocked" if failed else "success"
        _require(
            _positive(audit["id"])
            and audit["id"] == row["audit"]
            and audit["request_id"] == row["request_id"]
            and _positive(provider)
            and _positive(audit["provider_id"])
            and audit["provider_id"] == provider
            and audit["dataset_key"] == "equity.financial.fact"
            and _positive(audit["attempt"])
            and audit["attempt"] == 1
            and audit["rule_id"] == _seq(_obj(binding["routes"])[role])[0]
            and audit["outcome"] == expected_outcome
            and audit["error_code"] == expected_error
            and (("egress_error" in row) == failed)
            and (not failed or row["egress_error"] == audit["error_code"])
            and _clock(audit["created_at"]) >= _clock(row["completed"]),
            "The pre-resume audit differs from the final review",
        )


def _verify_second_resume(
    root: Path,
    inputs: dict[str, object],
    records: list[dict[str, object]],
    binding: dict[str, object],
    provider: object,
    order: list[str],
    period: str,
) -> None:
    def artifact(name: str) -> dict[str, object]:
        return read_first_batch_json(root, name, _hash(inputs[name]))

    journal = artifact("audit-through-180.json")
    _require(
        inputs["reaudit-through-180.json"] == inputs["audit-through-180.json"]
        and artifact("reaudit-through-180.json") == journal
        and _seq(journal["audits"])[:20] == artifact("audit-through-20.json")["audits"],
        "Different ledgers across the interrupted runs",
    )
    _verify_interruption(journal, records, binding, provider, length=180)
    stopped = artifact("suffix20-result.json")
    preflight = artifact("suffix180-result.json")
    original = artifact("suffix180-intent.json")
    resumed = artifact("last20-intent.json")
    step = _obj(resumed["step"])
    checkpoint = _obj(step["interruption180"])
    _require(
        _seq(stopped["trace"])[-1] == ["egress_service.py", "748", None]
        and _seq(preflight["trace"])[0] == ["probe", "56", None]
        and _seq(preflight["trace"])[-1] == ["egress_target.py", "294", None]
        and all(original[k] == resumed[k] for k in ("step", "host_sha256", "probe_sha256"))
        and _clock(original["at"]) < _clock(resumed["at"])
        and step["order"] == order
        and step["period"] == period
        and step["action"] == "follow"
        and step["scope"] == binding["scope"]
        and step["binding"] == binding
        and type(step["ceiling"]) is int
        and step["ceiling"] == len(records) == 200
        and checkpoint["ledger"] == inputs["audit-through-180.json"]
        and checkpoint["ordinal"] == 179
        and checkpoint["audit"] == records[179]["audit"]
        and checkpoint["request"] == records[179]["request_id"]
        and checkpoint["stamp"] == stopped["stamp"]
        and checkpoint["exit"] == stopped["exit"]
        and checkpoint["prefix"] == canonical_sha256(records[:179])
        and checkpoint["last"] == canonical_sha256(journal["last"]),
        "Unverified restart after transport timeout",
    )


def reconcile(root: Path, evidence: Path, filings: Path, index_sha256: str) -> dict[str, object]:
    """Replay the pinned one-hundred review, preserving the original request order."""
    inputs = read_first_batch_json(root, "date-inputs.json", _hash(index_sha256))
    scope = screen(evidence)
    membership = _hash(scope["membership_sha256"])
    index = read_first_batch_json(_INDEX.parent, _INDEX.name)
    issuers, pilot = _issuer_dates(filings, index, membership)
    _require(len(pilot) == 1 and pilot[0] in issuers, "Expected the one historical conflict first")
    order = pilot + [c for c in _codes(scope["asset_codes"]) if c != pilot[0]]
    binding = _response(root, inputs, "preflight1-result.json")
    first = _response(root, inputs, "recover-result.json")
    for file in (
        "pilot-result.json",
        "remaining-result.json",
        "suffix20-result.json",
        "suffix180-result.json",
    ):
        failure = read_first_batch_json(root, file, _hash(inputs[file]))
        _require(
            _positive(failure["exit"])
            and failure["response"] == []
            and bool(_seq(failure["trace"])),
            "Missing original failure",
        )
    rest = _response(root, inputs, "last20-result.json")
    proof = _response(root, inputs, "independent-result.json")
    records = [_obj(r) for r in _seq(rest["records"])]
    _require(
        binding == first["binding"] == rest["binding"]
        and binding["scope"] == membership
        and _positive(first["attempts"])
        and _positive(first["budget"])
        and first["attempts"] == first["budget"] == 1
        and type(rest["budget"]) is int
        and type(rest["attempts"]) is int
        and rest["attempts"] == rest["budget"] == 2 * len(order) - 180
        and canonical_sha256(records[:2]) == canonical_sha256(first["records"])
        and canonical_sha256([[r["asset"], r["role"], r["params_sha256"]] for r in records])
        == binding["schedule"],
        "Pilot, binding or schedule mismatch",
    )
    verify_readback(proof, records, binding)
    _verify_interruption(
        read_first_batch_json(
            root, "audit-through-20.json", _hash(inputs["audit-through-20.json"])
        ),
        records,
        binding,
        proof["provider_id"],
    )
    _verify_second_resume(
        root, inputs, records, binding, proof["provider_id"], order, _text(scope["period_end"])
    )
    results = compare_dates(
        records, binding, issuers, order, _text(scope["period_end"]), _text(scope["notice_date"])
    )
    _require(
        [r["asset_code"] for r in results if r["historical_notice"] != r["issuer_notice"]] == pilot,
        "Historical date mismatch",
    )
    blocked = [r["slot"] for r in records if r.get("egress_error") == "EGRESS_DNS_TIMEOUT"]
    timeouts = [r["slot"] for r in records if r.get("egress_error") == "EGRESS_TIMEOUT"]
    _require(
        proof["dns_blocked_slots"] == blocked
        and proof["request_timeout_slots"] == timeouts
        and proof["bodies"] == len(records) - len(blocked) - len(timeouts),
        "Body count or blocked slots differ",
    )
    return {
        "schema": "data02.source-date-comparison.v1",
        "membership_sha256": membership,
        "inputs_sha256": index_sha256,
        "records_sha256": proof["records_sha256"],
        "pairs": results,
        "source_disagreements": [r["asset_code"] for r in results if r["disagreements"]],
        "unverified": [r["asset_code"] for r in results if r["unverified"]],
        "budget_consumed": len(records),
        "response_bodies": proof["bodies"],
        "dns_blocked_slots": blocked,
        "request_timeout_slots": timeouts,
        "publication_authorized": False,
        "must_not_use_for_decision": True,
        "source_instant_verified": False,
    }


def main() -> int:
    """Write a new diagnostic report without network or database access."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--filings", type=Path, required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = reconcile(args.root, args.evidence_root, args.filings, args.index_sha256)
    _write(args.output, report)
    print(
        "Compared",
        len(_seq(report["pairs"])),
        "pairs. Date disagreements",
        len(_seq(report["source_disagreements"])),
        "unverified",
        len(_seq(report["unverified"])),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
