"""Offline screen for the next hundred. No authority, provider or database involved."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from apps.data_center.application.financial_scope_capacity_receipt import (
    build_financial_scope_capacity_receipt,
)
from scripts.screen_financial_expansion import _eligible, _history, _screen, _write
from tests.unit import test_financial_scope_capacity_receipt as fixture

PERIOD = "2026-09-30"
NOTICE = "2026-10-28"
CODES = [f"{n:06d}.SZ" for n in range(1, 116)]
EXCLUDED = set(CODES[:10] + [CODES[12]])


def _rows() -> list[dict[str, object]]:
    return [
        {
            "asset_code": code,
            "must_not_use_for_decision": True,
            "status": "eligible",
            "quarantined_rows": 0,
            "unavailable_rows": 0,
            "selected_scope": {
                "asset_code": code,
                "native_row_ids": [f"akshare:{code}:{PERIOD}:{NOTICE}"],
                "announcement_date": NOTICE,
                "available_at": "2026-10-28T16:00:00+00:00",
                "financial_body_sha256": "a" * 64,
                "source_time_body_sha256": "b" * 64,
            },
        }
        for code in reversed(CODES)
    ]


def test_ordered_new_hundred_excludes_both_prior_groups_and_inactive() -> None:
    rows = _rows()
    active = set(CODES) - {CODES[11]}
    sets = [_eligible(rows, PERIOD, NOTICE) for _ in range(3)]
    result = _screen(sets, active, EXCLUDED)
    assert result == sorted(active - EXCLUDED)
    assert len(result[:100]) == 100 and not EXCLUDED.intersection(result[:100])


@pytest.mark.parametrize("flag", ["quarantined_rows", "unavailable_rows"])
def test_any_affected_scope_disqualifies_that_security(flag: str) -> None:
    rows = _rows()
    clean = _eligible(rows, PERIOD, NOTICE)
    rows[0][flag] = 1
    changed = _eligible(rows, PERIOD, NOTICE)
    assert CODES[-1] not in _screen([clean, changed, clean], set(CODES), EXCLUDED)


@pytest.mark.parametrize(
    "key", ["available_at", "financial_body_sha256", "source_time_body_sha256"]
)
def test_different_historical_evidence_is_never_pooled(key: str) -> None:
    rows = _rows()
    clean = _eligible(rows, PERIOD, NOTICE)
    scope = rows[0]["selected_scope"]
    assert isinstance(scope, dict)
    scope[key] = "2026-10-29T01:30:00+00:00" if key == "available_at" else "d" * 64
    changed = _eligible(rows, PERIOD, NOTICE)
    assert CODES[-1] not in _screen([clean, changed, clean], set(CODES), EXCLUDED)


def test_single_matching_native_period_and_notice_is_required() -> None:
    rows = _rows()
    for index in range(3):
        scope = rows[index]["selected_scope"]
        assert isinstance(scope, dict)
        if index == 0:
            scope["native_row_ids"].append("other-period")
        elif index == 1:
            scope["announcement_date"] = "2026-10-27"
        else:
            scope["native_row_ids"] = [f"akshare:{CODES[-3]}:2026-06-30:{NOTICE}"]
    assert set(_eligible(rows, PERIOD, NOTICE)) == set(CODES[:-3])


def test_duplicates_or_malformed_flags_fail_closed() -> None:
    rows = _rows()
    with pytest.raises(ValueError):
        _eligible(rows + [deepcopy(rows[0])], PERIOD, NOTICE)
    rows[0]["quarantined_rows"] = False
    with pytest.raises(ValueError):
        _eligible(rows, PERIOD, NOTICE)


def test_missing_comparison_shortfall_or_duplicate_exclusion_stops() -> None:
    one = _eligible(_rows(), PERIOD, NOTICE)
    with pytest.raises(ValueError):
        _screen([one, one], set(CODES), EXCLUDED)
    with pytest.raises(ValueError):
        _screen([one] * 3, set(CODES[:110]), EXCLUDED)
    with pytest.raises(ValueError):
        _screen([one] * 3, set(CODES), set(CODES[:10]))


def test_screen_output_is_append_only(tmp_path: Path) -> None:
    target = tmp_path / "screen.json"
    _write(target, {"old": True})
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        _write(target, {"changed": True})
    assert target.read_bytes() == before


def test_history_checks_source_bytes_and_recomputes_receipt(tmp_path: Path) -> None:
    directory = "data02-joint-fixture"
    bundle = tmp_path / directory / "terminal/bundle"
    folder = bundle / "financial_scope_capacity"
    folder.mkdir(parents=True)
    source = fixture._scope_report()
    source["candidate_image_id"] = fixture._IMAGE
    result = source["result"]
    assert isinstance(result, dict)
    result["asset_results"] = [
        {
            "asset_code": "000001.SZ",
            "status": "eligible",
            "must_not_use_for_decision": True,
            "quarantined_rows": 0,
            "unavailable_rows": 0,
            "selected_scope": result["candidate_manifest"]["items"][0],
        }
    ]
    src = folder / "financial-scope-discovery.json"
    _write(src, source)
    receipt = build_financial_scope_capacity_receipt(
        scope_report=source,
        scope_report_sha256=hashlib.sha256(src.read_bytes()).hexdigest(),
        target_trade_date="2026-09-01",
        release_universe_sha256=fixture._RELEASE_UNIVERSE,
        provider_identities_sha256=fixture._PROVIDER_DIGEST,
        expected_release_asset_codes=fixture._RELEASE_ASSET_CODES,
        frozen_provider_identities=fixture._FROZEN_PROVIDER_IDENTITIES,
    )
    report = folder / "financial-full-scope-capacity.json"
    manifest = bundle / "release-rehearsal-manifest.json"

    def bind() -> dict[str, object]:
        report.write_text(json.dumps(receipt), encoding="utf8")
        record = {
            "schema": "release.rehearsal-manifest.v1",
            "candidate_sha": fixture._CANDIDATE,
            "candidate_image_id": fixture._IMAGE,
            "target_trade_date": "2026-09-01",
            "universe_sha256": fixture._RELEASE_UNIVERSE,
            "release_universe": {"asset_codes": fixture._RELEASE_ASSET_CODES},
            "provider_identities": fixture._FROZEN_PROVIDER_IDENTITIES,
            "provider_identities_sha256": fixture._PROVIDER_DIGEST,
            "reports": [
                {
                    "kind": "financial_scope_capacity",
                    "path": report.relative_to(bundle).as_posix(),
                    "sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                }
            ],
        }
        manifest.write_text(json.dumps(record), encoding="utf8")
        return {
            "directory": directory,
            "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        }

    ref = bind()
    pin: dict[str, object] = {
        "sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
        "historical_sha": fixture._CANDIDATE,
    }
    assert list(_history(tmp_path, ref, pin, "2026-06-30", "2026-08-31")) == ["000001.SZ"]
    with pytest.raises(ValueError, match="original screening inputs"):
        _history(tmp_path, ref, {**pin, "historical_sha": "e" * 40}, "2026-06-30", "2026-08-31")
    receipt["evidence_ledger_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="RECEIPT_BINDING_INVALID"):
        _history(tmp_path, bind(), pin, "2026-06-30", "2026-08-31")
    src.write_bytes(src.read_bytes() + b" ")
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        _history(tmp_path, bind(), pin, "2026-06-30", "2026-08-31")
