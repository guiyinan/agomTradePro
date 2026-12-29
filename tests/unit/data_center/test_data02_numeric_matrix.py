"""D1 uses only reviewed, source-specific exact conversions and verifiable approvals."""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from apps.data_center.application.data02_numeric_matrix import compile_numeric_matrix
from apps.data_center.application.data02_publication_tolerance_evidence import (
    Data02PublicationToleranceEvidenceError,
)
from scripts import record_data02_publication_tolerance_evidence as recorder

ROOT = Path(__file__).resolve().parents[3]
MATRIX = ROOT / "governance/data02_numeric_field_matrix.json"
RECEIPT = ROOT / "docs/reviews/owner-scope-freeze-2026-10-18/approval-log.md"


def compile_local(matrix=None):
    raw = MATRIX.read_bytes() if matrix is None else json.dumps(matrix).encode()
    return compile_numeric_matrix(raw, approval_log=RECEIPT.read_bytes())


def test_reviewed_registry_exactly_rebuilds_with_four_zero_tolerance_policies():
    compiled = compile_local()
    actual = recorder.DEFAULT_POLICY_REGISTRY.read_bytes().replace(b"\r\n", b"\n")
    assert compiled.registry == actual
    assert (
        compiled.registry
        == compile_numeric_matrix(
            MATRIX.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"),
            approval_log=RECEIPT.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"),
        ).registry
    )
    policies = json.loads(actual)["policies"]
    assert {p["dataset_key"]: len(p["fields"]) for p in policies} == {
        "equity.price.bar": 6,
        "equity.quote.snapshot": 7,
        "equity.valuation.fact": 6,
        "equity.financial.fact": 10,
    }
    for p in policies:
        assert (
            p["approval"]["receipt_sha256"]
            == hashlib.sha256(RECEIPT.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        )
        assert all(f["absolute_tolerance"] == f["relative_tolerance"] == "0" for f in p["fields"])


@pytest.mark.parametrize(
    ("dataset", "field", "source", "value", "expected"),
    [
        ("equity.quote.snapshot", "current_price", "close", "11.92", "11.92"),
        ("equity.price.bar", "volume", "vol", "11.92", "1192"),
        ("equity.price.bar", "amount", "amount", "12.345", "12345"),
        ("equity.valuation.fact", "market_cap", "total_mv", "0.001", "10"),
        ("equity.valuation.fact", "dv_ratio", "dv_ttm", "0.804300", "0.8043"),
        (
            "equity.financial.fact",
            "revenue_growth",
            "TOTALOPERATEREVETZ",
            "-3.123456789123",
            "-3.123456789123",
        ),
        ("equity.financial.fact", "equity", "TOTAL_EQUITY", "130.51", "130.51"),
    ],
)
def test_replay_exact_units_without_float_or_rounding(dataset, field, source, value, expected):
    b = compile_local().fields[dataset][field]
    assert b.source_field == source
    assert b.normalize(value) == expected


@pytest.mark.parametrize(
    ("dataset", "field", "invalid"),
    [
        ("equity.price.bar", "volume", "0.001"),
        ("equity.price.bar", "close", "1.22229"),
        ("equity.quote.snapshot", "amount", "0.000001"),
        ("equity.valuation.fact", "market_cap", "99999999999999999999999999999"),
        ("equity.financial.fact", "revenue", None),
        ("equity.financial.fact", "roa", 1.25),
        ("equity.financial.fact", "net_profit", "1e12"),
    ],
)
def test_no_truncation_missing_or_implicit_zero(dataset, field, invalid):
    with pytest.raises(ValueError):
        compile_local().fields[dataset][field].normalize(invalid)


def test_registry_binds_source_unit_precision_and_owner_receipt():
    original = json.loads(MATRIX.read_bytes())
    before = compile_local().registry
    for k, v in [
        ("source_field", "other"),
        ("source_unit", "other"),
        ("scale", "10"),
        ("decimal_places", 1),
    ]:
        changed = copy.deepcopy(original)
        changed["datasets"]["equity.price.bar"]["fields"]["close"][k] = v
        assert compile_local(changed).registry != before
    with pytest.raises(ValueError, match="receipt"):
        compile_numeric_matrix(MATRIX.read_bytes(), approval_log=RECEIPT.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="duplicate"):
        compile_numeric_matrix(b'{"datasets":{},"datasets":{}}', approval_log=RECEIPT.read_bytes())


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "zero",
        "boolean",
        "nonzero",
        "extra",
        "threshold",
        "nonfinite",
        "unknown_unit",
        "wrong_selector",
        "source_alias",
        "financial_rounding",
        "different_decision",
        "different_reviewer",
    ],
)
def test_invalid_mapping_cannot_create_active_policy(fault):
    m = json.loads(MATRIX.read_bytes())
    ds = m["datasets"]
    price = ds["equity.price.bar"]
    field = price["fields"]["close"]
    if fault == "missing":
        del ds["equity.financial.fact"]
    elif fault == "zero":
        field["scale"] = "0"
    elif fault == "boolean":
        field["decimal_places"] = True
    elif fault == "nonzero":
        m["absolute_tolerance"] = "0.0001"
    elif fault == "extra":
        field["rounding"] = "any"
    elif fault == "threshold":
        m["relative_tolerance"] = "0.01"
    elif fault == "nonfinite":
        field["scale"] = "NaN"
    elif fault == "unknown_unit":
        field["unit"] = "native"
    elif fault == "wrong_selector":
        price["selector"] = "financial_metric_code_v1"
    elif fault == "source_alias":
        field["source_field"] = "open"
    elif fault == "different_decision":
        m["approval"]["decision_sha256"] = "a" * 64
    elif fault == "different_reviewer":
        m["approval"]["approved_by"] = "unrelated"
    elif fault == "financial_rounding":
        ds["equity.financial.fact"]["fields"]["roa"]["decimal_places"] = 4
    with pytest.raises(ValueError):
        compile_local(m)


def test_default_recorder_rejects_rewritten_policy_even_with_valid_snapshot_path(
    tmp_path, monkeypatch
):
    reg = json.loads(compile_local().registry)
    reg["policies"][0]["approval"]["approved_by"] = "another"
    f = tmp_path / "placeholder.json"
    f.write_text(json.dumps(reg))
    monkeypatch.setattr(recorder, "DEFAULT_POLICY_REGISTRY", f)
    with pytest.raises(Data02PublicationToleranceEvidenceError, match="registry drift"):
        recorder.record_data02_publication_tolerance_evidence(f)


def _complete_report():
    from tests.unit.data_center.test_data02_publication_tolerance_evidence import (
        _refresh_publication_identity,
    )
    from tests.unit.data_center.test_data02_tolerance_v2_evidence import (
        _refresh_snapshot_hashes,
        prepared,
    )

    snap, _ = prepared()
    snap["captured_at"] = "2026-12-20T12:00:00.000000Z"
    matrix = compile_local()
    rules = {p["dataset_key"]: p for p in json.loads(matrix.registry)["policies"]}
    for ds in snap["datasets"]:
        name = ds["dataset_key"]
        source = matrix.sources[name]
        ds["reference_source"] = ds["observed_source"] = source
        ds["tolerance_policy"] = {
            k: v for k, v in rules[name].items() if k not in ("dataset_key", "approval")
        }
        members, comparisons = [], []
        financial = name == "equity.financial.fact"
        for m in ds["members"]:
            if financial and ":revenue:" not in m["natural_key"]:
                continue
            for f, spec in matrix.fields[name].items():
                ref = dict(m, source=source)
                key = ref["natural_key"].rsplit(":", 1)[0] + ":" + source
                if not financial:
                    day = ref["observed_at"].split("T")[0]
                    stamp = f"{day}T07:00:00+00:00"
                    ref["observed_at"] = ref["source_published_at"] = stamp
                    ds["observed_at"] = stamp.replace("+00:00", "Z")
                    identity = {
                        "equity.price.bar": f"{day}:1d:none",
                        "equity.quote.snapshot": stamp,
                        "equity.valuation.fact": day,
                    }
                    key = key.replace("latest", identity[name])
                if financial:
                    key = key.replace(":revenue:", ":" + f + ":")
                    ref["fact_pk"] += "-" + f
                    ref["fact_content_hash"] = hashlib.sha256(key.encode()).hexdigest()
                ref["natural_key"] = key
                if financial or f == next(iter(matrix.fields[name])):
                    members.append(ref)
                comparisons.append(
                    {
                        "natural_key": key,
                        "field_name": f,
                        "unit": spec.unit,
                        "canonical_value": "10",
                        "observed_value": "10",
                    }
                )
        ds["members"] = members
        ds["comparisons"] = comparisons
        ds["publication"]["member_count"] = len(members)
        _refresh_publication_identity(ds)
        _refresh_snapshot_hashes(ds)
    return snap


def test_real_registry_records_four_complete_synthetic_datasets_and_detects_single_breach(tmp_path):
    from tests.unit.data_center.test_data02_tolerance_v2_evidence import _refresh_snapshot_hashes

    snap = _complete_report()
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snap))
    positive = recorder.record_data02_publication_tolerance_evidence(path)
    assert positive.reconciliation_passed and not positive.written
    ds = next(item for item in snap["datasets"] if item["dataset_key"] == "equity.financial.fact")
    ds["comparisons"][0]["observed_value"] = "10.000000000001"
    _refresh_snapshot_hashes(ds)
    path.write_text(json.dumps(snap))
    negative = recorder.record_data02_publication_tolerance_evidence(path)
    assert not negative.reconciliation_passed and negative.breach_count == 1


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_provider",
        "missing_metric",
        "fractional_volume",
        "mutated_scale",
        "missing_pe",
        "missing_time",
        "adjusted",
        "another_date",
        "placeholder_quote",
    ],
)
def test_real_registry_rejects_unapproved_and_missing_inputs_after_rehash(tmp_path, fault):
    from tests.unit.data_center.test_data02_publication_tolerance_evidence import (
        _refresh_publication_identity,
    )
    from tests.unit.data_center.test_data02_tolerance_v2_evidence import _refresh_snapshot_hashes

    snap = _complete_report()
    bykey = {item["dataset_key"]: item for item in snap["datasets"]}
    val = bykey["equity.valuation.fact"]
    fin = bykey["equity.financial.fact"]
    if fault == "wrong_provider":
        val["observed_source"] = val["reference_source"] = "another"
        for m in val["members"]:
            m["source"] = "another"
            m["natural_key"] = m["natural_key"].replace("tushare", "another")
        for c in val["comparisons"]:
            c["natural_key"] = c["natural_key"].replace("tushare", "another")
    elif fault == "missing_metric":
        fin["members"].pop()
        fin["comparisons"].pop()
        fin["publication"]["member_count"] -= 1
    elif fault == "fractional_volume":
        next(
            c for c in bykey["equity.price.bar"]["comparisons"] if c["field_name"] == "volume"
        ).update(canonical_value="1.01", observed_value="1.01")
    elif fault == "mutated_scale":
        val["tolerance_policy"]["policy_version"] = "unreviewed"
    elif fault == "missing_pe":
        next(c for c in val["comparisons"] if c["field_name"] == "pe_ttm")["canonical_value"] = None
    elif fault in {"adjusted", "another_date", "placeholder_quote"}:
        ds = bykey[
            {
                "adjusted": "equity.price.bar",
                "another_date": "equity.valuation.fact",
                "placeholder_quote": "equity.quote.snapshot",
            }[fault]
        ]
        m = ds["members"][0]
        old = m["natural_key"]
        new = (
            old.replace(":none:", ":forward:")
            if fault == "adjusted"
            else old.split(":")[0]
            + (":2026-09-18:" if fault == "another_date" else ":latest:")
            + m["source"]
        )
        m["natural_key"] = new
        for c in ds["comparisons"]:
            if c["natural_key"] == old:
                c["natural_key"] = new
    elif fault == "missing_time":
        fin["members"][0]["source_published_at"] = None
    for ds in bykey.values():
        _refresh_publication_identity(ds)
        if fault != "missing_pe":
            _refresh_snapshot_hashes(ds)
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snap))
    with pytest.raises(Data02PublicationToleranceEvidenceError):
        recorder.record_data02_publication_tolerance_evidence(path)
