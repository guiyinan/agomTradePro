"""Screen one hundred new issuers for document research, entirely offline."""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path
from typing import cast

from apps.data_center.application.financial_scope_capacity_receipt import (
    canonical_sha256,
    validate_financial_scope_capacity_receipt,
)
from apps.data_center.domain.publication_lanes import FINANCIAL_BATCH_SECURITIES
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json

_INDEX = (
    Path(__file__).resolve().parents[1] / "docs/testing/data02-current-acceptance-2026-11-15.json"
)
_SIZE = 100


def _obj(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return cast(dict[str, object], value)


def _seq(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("Expected a JSON array")
    return cast(list[object], value)


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Expected a nonempty string")
    return value


def _codes(value: object) -> list[str]:
    codes = [_text(c) for c in _seq(value)]
    if not codes or len(set(codes)) != len(codes):
        raise ValueError("Empty or duplicate membership")
    return codes


def _eligible(rows: list[dict[str, object]], period: str, notice: str) -> dict[str, str]:
    """Produce a comparable identity without equating separate captures or audit IDs."""
    seen: set[str] = set()
    result: dict[str, str] = {}
    for row in rows:
        code = _text(row["asset_code"])
        scope = _obj(row["selected_scope"])
        counts = (row["quarantined_rows"], row["unavailable_rows"])
        if (
            code in seen
            or scope["asset_code"] != code
            or row["must_not_use_for_decision"] is not True
            or any(type(n) is not int or n < 0 for n in counts)
        ):
            raise ValueError("Inconsistent discovery row")
        seen.add(code)
        if (
            row["status"] == "eligible"
            and not any(counts)
            and re.fullmatch(r"[0-9]{6}\.SZ", code)
            and scope["announcement_date"] == notice
            and scope["native_row_ids"] == [f"akshare:{code}:{period}:{notice}"]
        ):
            result[code] = canonical_sha256(
                {
                    k: _text(scope[k])
                    for k in ("available_at", "financial_body_sha256", "source_time_body_sha256")
                }
            )
    return result


def _screen(scopes: list[dict[str, str]], active: set[str], excluded: set[str]) -> list[str]:
    if len(scopes) != 3 or len(excluded) != FINANCIAL_BATCH_SECURITIES + 1:
        raise ValueError("Require three historical scopes, the first batch and a distinct E1")
    common = active.difference(excluded).intersection(*scopes)
    eligible = sorted(c for c in common if len({s[c] for s in scopes}) == 1)
    if len(eligible) < _SIZE:
        raise ValueError("Insufficient matching issuers for the independent hundred")
    return eligible


def _history(
    root: Path, ref: dict[str, object], source: dict[str, object], period: str, notice: str
) -> dict[str, str]:
    directory = _text(ref["directory"])
    if not re.fullmatch(r"data02-joint-[a-z0-9-]+", directory):
        raise ValueError("Invalid historical directory")
    prefix = directory + "/terminal/bundle/"
    manifest = read_first_batch_json(
        root, prefix + "release-rehearsal-manifest.json", _text(ref["manifest_sha256"])
    )
    if manifest["schema"] != "release.rehearsal-manifest.v1":
        raise ValueError("A full-scope historical manifest is required")
    reports = [_obj(i) for i in _seq(manifest["reports"])]
    (capacity,) = [r for r in reports if r["kind"] == "financial_scope_capacity"]
    folder = prefix + "financial_scope_capacity/"
    if capacity["path"] != "financial_scope_capacity/financial-full-scope-capacity.json":
        raise ValueError("Unexpected scope receipt path")
    receipt = read_first_batch_json(
        root, folder + "financial-full-scope-capacity.json", _text(capacity["sha256"])
    )
    source_hash = _text(_obj(receipt["scope_report"])["sha256"])
    if source_hash != source["sha256"] or manifest["candidate_sha"] != source["historical_sha"]:
        raise ValueError("Discovery identity differs from the original screening inputs")
    report = read_first_batch_json(root, folder + "financial-scope-discovery.json", source_hash)
    codes = _codes(_obj(manifest["release_universe"])["asset_codes"])
    validate_financial_scope_capacity_receipt(
        receipt=receipt,
        scope_report=report,
        scope_report_sha256=source_hash,
        expected_candidate=_text(manifest["candidate_sha"]),
        expected_image_id=_text(manifest["candidate_image_id"]),
        expected_trade_date=_text(manifest["target_trade_date"]),
        expected_release_universe_sha256=_text(manifest["universe_sha256"]),
        expected_provider_identities_sha256=_text(manifest["provider_identities_sha256"]),
        expected_release_asset_codes=tuple(codes),
        frozen_provider_identities=tuple(_obj(i) for i in _seq(manifest["provider_identities"])),
    )
    result = _obj(report["result"])
    rows = [_obj(r) for r in _seq(result["asset_results"])]
    if [r["selected_scope"] for r in rows] != _obj(result["candidate_manifest"])["items"]:
        raise ValueError("Reported rows differ from the retained discovery manifest")
    return _eligible(rows, period, notice)


def screen(root: Path) -> dict[str, object]:
    """Bind each historical receipt separately and exclude actual published members."""
    index = read_first_batch_json(_INDEX.parent, _INDEX.name)
    prep = _obj(index["current_first_hundred_preparation"])
    pins = _obj(prep["inputs"])
    first = _obj(index["current_first_ten_date_recovery"])
    batch = _obj(first["production_batch"])
    digest = _text(_obj(batch["receipt_digests"])["readback"])
    prior = read_first_batch_json(root, _text(pins["readback_path"]), digest)
    original = read_first_batch_json(
        root, _text(pins["selection_path"]), _text(pins["selection_sha256"])
    )
    live = read_first_batch_json(root, _text(pins["snapshot_path"]), _text(pins["snapshot_sha256"]))
    period = date.fromisoformat(_text(original["financial_period"])).isoformat()
    notice = date.fromisoformat(_text(original["announcement_date"])).isoformat()
    previous = _codes(original["securities"])
    slices = [_obj(s) for s in _seq(prior["slices"])]
    if (
        first["production_publication_verified"] is not True
        or prior["snapshot_read_only"] is not True
        or prior["publication_id"] != batch["publication_id"]
        or prior["candidate_sha"] != first["candidate_sha"]
        or live["sha"] != first["candidate_sha"]
        or live["image"] != first["image_id"]
        or _obj(live["identity"])["read_only"] != "on"
        or _obj(live["identity"])["isolation"] != "repeatable read"
        or canonical_sha256(live["pointers"]) != prior["current_after"]
        or prior["current_before"] != prior["current_after"]
        or len(previous) != FINANCIAL_BATCH_SECURITIES
        or previous != [s["asset_code"] for s in slices]
        or any(
            (_obj(f)["period_end"], _obj(f)["notice_date"]) != (period, notice)
            for s in slices
            for f in _seq(s["fields"])
        )
    ):
        raise ValueError("Production baseline does not match the first-ten screen")
    excluded = set(previous) | {_text(original["excluded_existing_e1"])}
    references = [_obj(item) for item in _seq(pins["histories"])]
    sources = [_obj(item) for item in _seq(original["sources"])]
    if (
        len(references) != 3
        or len({r["manifest_sha256"] for r in references}) != 3
        or len(sources) != 3
        or len({s["sha256"] for s in sources}) != 3
    ):
        raise ValueError("Three distinct historical manifests are required")
    scopes = [
        _history(root, ref, source, period, notice)
        for ref, source in zip(references, sources, strict=True)
    ]
    candidates = _screen(scopes, set(_codes(live["active"])), excluded)
    selected = candidates[:_SIZE]
    return {
        "schema": "data02.issuer-document-screen.v1",
        "purpose": "offline_document_research_only",
        "inputs_sha256": canonical_sha256(pins),
        "first_ten_readback_sha256": digest,
        "period_end": period,
        "notice_date": notice,
        "excluded": sorted(excluded),
        "matching_count": len(candidates),
        "asset_codes": selected,
        "membership_sha256": canonical_sha256(selected),
        "external_request_budget": 0,
        "production_write_budget": 0,
        "publication_authorized": False,
        "production_scope_frozen": False,
        "date_policy_extended": False,
        "must_not_use_for_decision": True,
    }


def _write(path: Path, result: dict[str, object]) -> None:
    raw = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    with path.open("xb") as stream:
        stream.write(raw.encode("utf-8"))


def main() -> int:
    """Write a new offline screening list without replacing prior evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = screen(args.evidence_root)
    _write(args.output, result)
    print("Screened", _SIZE, "of", result["matching_count"], result["membership_sha256"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
