"""Replay the separate hundred-issuer notice rule on isolated, pinned evidence."""

from __future__ import annotations

import argparse
import hashlib
import re
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path

from apps.data_center.application.financial_scope_capacity_receipt import canonical_sha256
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from scripts.reconcile_financial_source_dates import (
    _clock,
    _day,
    _hash,
    _require,
    _response,
    reconcile,
)
from scripts.screen_financial_expansion import _INDEX, _obj, _seq, _text, _write
from shared.release_rehearsal_file_io import read_regular_file


def _calendar(raw: dict[str, object], observed: datetime) -> tuple[dict[date, date | None], bool]:
    """Check a historical reference without extending its expiry or extrapolating sessions."""
    pub = _obj(raw["publication"])
    start, end = _day(pub["coverage_start"]), _day(pub["coverage_end"])
    as_of, expiry = _clock(raw["as_of"]), _clock(pub["response_expires_at"])
    _hash(pub["publication_hash"])
    _require(
        pub["exchange"] == "SZSE"
        and pub["dataset_key"] == "data_center.exchange_calendar_snapshot"
        and raw["publication_status"] == "published"
        and raw["blocked_reason"] == "exchange_calendar_reference_only"
        and raw["must_not_execute"] is True
        and raw["must_not_use_for_decision"] is True
        and _obj(raw["audit"])["outcome"] == "published"
        and _clock(pub["published_at"]) <= as_of <= observed
        and as_of < expiry
        and start <= end,
        "Calendar reference or observation mismatch",
    )
    rows = _seq(raw["calendar_days"])
    _require(len(rows) == (end - start).days + 1, "Incomplete calendar")
    previous: date | None = None
    opened: list[date] = []
    for index, item in enumerate(rows):
        row = _obj(item)
        current = _day(row["calendar_date"])
        prior = _day(row["previous_open_date"])
        _require(
            current == start + timedelta(days=index)
            and prior < current
            and (previous is None or prior == previous)
            and row["exchange"] == "SZSE"
            and type(row["is_open"]) is bool,
            "Calendar day sequence mismatch",
        )
        if row["is_open"]:
            opened.append(current)
            previous = current
        else:
            previous = prior
    result: dict[date, date | None] = {}
    following: date | None = None
    opens = set(opened)
    for index in range(len(rows)):
        day = end - timedelta(days=index)
        result[day] = following
        if day in opens:
            following = day
    return result, observed >= expiry


def _review_source(issuer: str, notice: object, next_day: date | None, expired: bool) -> list[str]:
    """Never assign an exchange date to a provider, or vice versa."""
    official = _day(issuer)
    _require(next_day is None or next_day > official, "Premature availability")
    reasons = []
    if notice is None:
        reasons.append("source_unverified")
    elif _day(notice) != official:
        reasons.append("source_notice_conflict")
    if next_day is None:
        reasons.append("next_session_unverified")
    if expired:
        reasons.append("calendar_expired")
    return reasons


def _decimal(value: object) -> Decimal:
    text = _text(value)
    _require(
        len(text) <= 64 and re.fullmatch(r"-?\d+(?:\.\d+)?(?:[Ee][+-]?\d{1,2})?", text) is not None,
        "Unknown numeric format",
    )
    number = Decimal(text)
    _require(
        number.adjusted() <= 30 and number.as_tuple().exponent in range(-40, 41), "Numeric range"
    )
    return number


def _compare(unit: object, issuer: object, raw: object) -> str:
    _require(unit in ("CNY", "percent"), "Unknown issuer unit")
    amount = None if issuer is None else _decimal(issuer)
    value = None if raw is None else _decimal(raw)
    if amount is None:
        return "no_issuer_value"
    if value is None:
        return "no_source_value"
    if unit == "CNY":
        return "exact_amount" if value == amount else "mismatch"
    with localcontext() as ctx:
        ctx.prec = 100
        return (
            "printed_precision"
            if value.quantize(amount, rounding=ROUND_HALF_UP) == amount
            else "mismatch"
        )


def _reference(field: str, ref: dict[str, object], totals: dict[str, object]) -> object:
    """Apply the separate consolidated statement review to the original summary."""
    if field not in ("TOTALOPERATEREVE", "TOTALOPERATEREVETZ"):
        return ref["issuer_decimal"]

    def amount(name: str) -> str:
        return _text(_obj(totals[name])["printed"]).replace(",", "")

    if field == "TOTALOPERATEREVE":
        _require(ref["unit"] == "CNY", "Unexpected revenue unit")
        return amount("total_current")
    _require(ref["unit"] == "percent", "Unexpected growth unit")
    basis = totals["growth_review"]
    if basis == "not_comparable":
        return None
    if basis == "direct_total_narrative":
        return _text(totals["growth_decimal"])
    if basis == "amounts_equal_in_both_periods":
        _require(
            all(
                _decimal(amount("total_" + period)) == _decimal(amount("operating_" + period))
                for period in ("current", "previous")
            ),
            "Inconsistent comparative revenue",
        )
    else:
        _require(
            basis == "original_total_label" and totals["summary_is_total"] is True,
            "Unverified revenue label",
        )
    return ref["issuer_decimal"]


def _check_unqualified(coverage: dict[str, object], codes: set[str]) -> datetime:
    """Recognize this negative inventory only. A positive entry needs formal revalidation."""
    identity = _obj(coverage["identity"])
    _require(
        identity["read_only"] == "on" and identity["isolation"] == "repeatable read",
        "Unverified inventory",
    )
    entries = _seq(coverage["entries"])
    _require(bool(entries), "Missing catalog inventory")
    for item in entries:
        code = _text(_obj(item)["code"])
        _require(
            code not in codes and code + ".SZ" not in codes,
            "Inventory changed, requalify separately",
        )
    return _clock(identity["at"])


def _document(
    filings: Path,
    pins: dict[str, object],
    pair: dict[str, object],
    pdf: str,
    totals: dict[str, object],
) -> dict[str, object]:
    code = _text(pair["asset_code"])
    doc = read_first_batch_json(filings, f"followup/final-fields/{code}.json", _hash(pins[code]))
    _require(
        doc["asset"] == totals["code"] == code
        and doc["pdf_sha256"] == totals["pdf_sha256"] == pdf
        and doc["source_notice"] == pair["issuer_notice"]
        and doc["historical_notice"] == pair["historical_notice"]
        and doc["balance_agrees"] is True
        and doc["issuer_reference_only"] is True
        and doc["financial_source_qualified"] is False
        and doc["qualification_applied"] is False
        and doc["market_current_eligible"] is False,
        "Unbound issuer evidence or qualification",
    )
    path = "followup/pagination/4.body" if code == "001389.SZ" else f"issuers/{code}/pdf/{pdf}.pdf"
    body = read_regular_file(filings, path, 16 * 1024 * 1024)
    _require(hashlib.sha256(body).hexdigest() == pdf, "Filing bytes changed")
    return _obj(doc["fields"])


# Field names identify the original endpoint projection, never the production catalog.
_BALANCE = frozenset({"TOTAL_ASSETS", "TOTAL_LIABILITIES", "TOTAL_EQUITY"})


def _fields(
    pair: dict[str, object],
    rows: list[dict[str, object]],
    refs: dict[str, object],
    totals: dict[str, object],
    session: date | None,
    expired: bool,
) -> list[dict[str, object]]:
    _require(
        len(refs) == 10 and _BALANCE.issubset(refs) and len(rows) == 2, "Invalid field projection"
    )
    results: list[dict[str, object]] = []
    for role, row in zip(("Main", "Balance"), rows, strict=True):
        notice = pair[role.lower() + "_notice"]
        _require(
            row["asset"] == pair["asset_code"]
            and row["role"] == role
            and row.get("notice") == notice,
            "Different endpoint",
        )
        reasons = _review_source(_text(pair["issuer_notice"]), notice, session, expired)
        names = sorted(k for k in refs if (k in _BALANCE) == (role == "Balance"))
        values = _obj(row.get("values", {}))
        _require(
            (not values and row.get("blocked") is True and notice is None)
            or (set(values) == set(names) and notice is not None and "blocked" not in row),
            "Invalid endpoint fields",
        )
        for name in names:
            ref = _obj(refs[name])
            value = _reference(name, ref, totals)
            comparison = _compare(ref["unit"], value, values.get(name))
            holds = reasons.copy()
            if comparison not in ("exact_amount", "printed_precision"):
                holds.append(comparison)
            if ref["unit"] == "CNY" and row.get("currency") != "CNY":
                holds.append("currency_unverified")
            if (
                name == "TOTALOPERATEREVETZ"
                and totals["growth_review"] == "amounts_equal_in_both_periods"
            ):
                holds.append("numeric_comparison_only")
            # Neither a matching number nor a historical calendar grants either authority.
            holds.extend(("source_qualification_absent", "live_session_witness_absent"))
            results.append(
                {
                    "field": name,
                    "role": role,
                    "request_id": row["request_id"],
                    "audit": row["audit"],
                    "numeric_comparison": comparison,
                    "holds": holds,
                    "eligible_for_approval": False,
                }
            )
    return results


def _same_inventory(before: dict[str, object], after: dict[str, object]) -> None:
    first, last = (_obj(snapshot["identity"]) for snapshot in (before, after))
    _require(
        first["read_only"] == "on"
        and first["isolation"] == "repeatable read"
        and _clock(first["at"]) < _clock(last["at"])
        and type(first["oid"]) is int
        and type(last["oid"]) is int
        and first["oid"] > 0
        and _text(first["cluster"]).isdecimal()
        and bool(_text(first["database"]))
        and all(first[k] == last[k] for k in ("cluster", "database", "oid"))
        and all(
            canonical_sha256(before[k]) == canonical_sha256(after[k])
            for k in ("authority", "current", "image", "sha")
        ),
        "Different database, current, authority or image",
    )


def _check_intents(
    source: dict[str, object],
    calendar: dict[str, object],
    binding: dict[str, object],
    codes: list[str],
    period: str,
) -> None:
    _require(
        source["action"] == "follow"
        and calendar["action"] == "clock"
        and all(
            source[k] == calendar[k]
            for k in ("database", "oid", "candidate", "image", "manifest_sha256", "index")
        )
        and source["oid"] == binding["oid"]
        and source["order"] == codes
        and source["period"] == period
        and source["scope"] == binding["scope"]
        and source["binding"] == binding
        and type(source["ceiling"]) is int
        and source["ceiling"] == 2 * len(codes) == 200,
        "Calendar and source intent mismatch",
    )


def review(evidence: Path, index_sha256: str) -> dict[str, object]:
    """Reread the complete bounded cohort. This negative review never grants approval."""
    base = evidence / "data02-capacity-review-20261215"
    root = base / "exit-recheck"
    filings = base / "szse-public-20261215"
    inputs = read_first_batch_json(root, "review-inputs.json", _hash(index_sha256))
    pin = _hash(inputs["date-inputs.json"])
    report = reconcile(root, evidence, filings, pin)
    pins = read_first_batch_json(root, "date-inputs.json", pin)
    data = _response(root, pins, "last20-result.json")
    records = [_obj(r) for r in _seq(data["records"])]
    _require(canonical_sha256(records) == report["records_sha256"], "Projection drift")
    pairs = [_obj(r) for r in _seq(report["pairs"])]
    codes = {_text(r["asset_code"]) for r in pairs}
    index = read_first_batch_json(_INDEX.parent, _INDEX.name)
    pinned = {
        k: index[k]
        for k in (
            "current_first_ten_date_recovery",
            "current_first_hundred_preparation",
            "current_hundred_szse_review",
            "current_hundred_szse_followup",
        )
    }
    _require(
        canonical_sha256(pinned) == _hash(inputs["acceptance_sections"]),
        "Acceptance evidence drift",
    )
    primary = _obj(index["current_hundred_szse_review"])
    original = _obj(_obj(primary["evidence"])["sha256"])
    follow = _obj(index["current_hundred_szse_followup"])
    refs = _obj(_obj(follow["evidence"])["sha256"])
    field_index = read_first_batch_json(
        filings, "followup/field-index.json", _hash(refs["field-index.json"])
    )
    field_pins = _obj(field_index["sha256"])
    first = read_first_batch_json(filings, "summary/review.json", _hash(original["review.json"]))
    extra = read_first_batch_json(
        filings, "followup/reconciled-3.json", _hash(refs["reconciled-3.json"])
    )
    docs = [_obj(d) for d in _seq(first["documents"]) + _seq(extra["reconciled"])]
    pdfs = {_text(d["asset_code"]): _hash(d["pdf_sha256"]) for d in docs}
    totals = read_first_batch_json(
        root, "consolidated-pairs.json", _hash(inputs["consolidated-pairs.json"])
    )
    _require(
        len(pairs) == len(docs) == len(set(pdfs.values())) == 100
        and codes == set(field_pins) == set(pdfs) == set(totals)
        and primary["membership_sha256"]
        == follow["membership_sha256"]
        == report["membership_sha256"],
        "Evidence membership drift",
    )
    inventory = read_first_batch_json(
        root, "production-coverage-4.json", _hash(inputs["production-coverage-4.json"])
    )
    earlier = read_first_batch_json(
        base, "raw-coverage-20261215T105330Z.json", _hash(inputs["earlier_inventory"])
    )
    _same_inventory(earlier, inventory)
    observed = _check_unqualified(inventory, codes)
    key = "data02-date-lock-20261214/cleanup-s6-20261215/calendar12-20261215052617/"
    calendar = read_first_batch_json(evidence, key + "read.json", _hash(inputs["calendar_read"]))
    calendar_pins = _obj(inputs["calendar"])
    directory = evidence / key
    readback = _response(directory, calendar_pins, "read-receipt.json")
    published = _response(directory, calendar_pins, "publish-receipt.json")
    intent = read_first_batch_json(
        directory, "read-intent.json", _hash(calendar_pins["read-intent.json"])
    )
    suffix = read_first_batch_json(
        root, "suffix20-intent.json", _hash(inputs["suffix20-intent.json"])
    )
    resumed = read_first_batch_json(root, "last20-intent.json", _hash(pins["last20-intent.json"]))
    original_step = _obj(suffix["step"])
    _require(
        _obj(resumed["step"])
        == {**original_step, "interruption180": _obj(resumed["step"])["interruption180"]},
        "Resume scope drift",
    )
    _check_intents(
        _obj(suffix["step"]),
        _obj(intent["step"]),
        _obj(data["binding"]),
        [_text(r["asset_code"]) for r in pairs],
        _text(pairs[0]["period_end"]),
    )
    _require(
        canonical_sha256(calendar) == canonical_sha256(readback)
        and canonical_sha256(published["publication"]) == canonical_sha256(calendar["publication"])
        and published["publication_status"] == "published"
        and inventory["sha"] == _obj(suffix["step"])["candidate"]
        and _obj(inventory["identity"])["oid"] != _obj(data["binding"])["oid"],
        "Calendar publication or inventory mismatch",
    )
    sessions, expired = _calendar(calendar, max(observed, _clock(records[-1]["completed"])))
    results = []
    counts: Counter[str] = Counter()
    blocks: Counter[str] = Counter()
    for i, pair in enumerate(pairs):
        code = _text(pair["asset_code"])
        amounts = _obj(totals[code])
        fields = _document(filings, field_pins, pair, pdfs[code], amounts)
        day = sessions.get(_day(pair["issuer_notice"]))
        reviewed = _fields(pair, records[2 * i : 2 * i + 2], fields, amounts, day, expired)
        for cell in reviewed:
            counts[_text(cell["numeric_comparison"])] += 1
            blocks.update(_text(reason) for reason in _seq(cell["holds"]))
        results.append(
            {
                **pair,
                "pdf_sha256": pdfs[code],
                "field_evidence_sha256": field_pins[code],
                "historical_calendar_next_open_day": day.isoformat() if day else None,
                "source_published_at": None,
                "available_at": None,
                "fields": reviewed,
            }
        )
    return {
        "schema": "data02.hundred-isolated-notice-review.v1",
        "inputs_sha256": index_sha256,
        "acceptance_sections_sha256": inputs["acceptance_sections"],
        "dates_sha256": canonical_sha256(report),
        "membership_sha256": report["membership_sha256"],
        "records_sha256": report["records_sha256"],
        "catalog_observed_at": observed.isoformat(),
        "calendar_expired_at_review": expired,
        "calendar_checked_at": max(observed, _clock(records[-1]["completed"])).isoformat(),
        "calendar_publication_sha256": _obj(calendar["publication"])["publication_hash"],
        "issuers": results,
        "comparisons": dict(counts),
        "holds": dict(blocks),
        "eligible_fields": 0,
        "publication_authorized": False,
        "must_not_use_for_decision": True,
        "provider_requests_on_replay": 0,
        "production_writes": 0,
    }


def main() -> int:
    """Write a new isolated diagnostic file with the original dates and per-field holds."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = review(args.evidence_root, args.index_sha256)
    _write(args.output, result)
    print("Isolated review", result["comparisons"], result["holds"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
