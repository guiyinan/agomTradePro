"""Offline D1 scope partitions require an independently pinned S6 preparation."""

import hashlib
import json
from dataclasses import replace
from datetime import date, datetime
from uuid import NAMESPACE_URL, uuid5

import pytest

from apps.data_center.application.data02_publication_tolerance_evidence import (
    Data02PublicationToleranceEvidenceError,
    parse_data02_publication_tolerance_snapshot,
)
from apps.data_center.application.publication_utils import (
    current_publication_id_for_hash,
    publication_hash,
)
from apps.data_center.domain.control_plane import PublicationScopeBlock
from scripts import record_data02_publication_tolerance_evidence as recorder
from tests.unit.data_center.test_data02_publication_tolerance_evidence import (
    CAPTURED_AT,
    _payload_bytes,
    _publication_policy,
    _reference_from_payload,
    _universe_hash,
)
from tests.unit.data_center.test_data02_tolerance_v2_evidence import (
    _refresh_snapshot_hashes,
    _with_quote_keys,
    parse,
)
from tests.unit.test_s6_market_graph_task_result import _graph

_DAY = "2026-09-21"


def _s6_bytes(value):
    return _payload_bytes(value) + b"\n"


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _evidence(payload, graph):
    receipt = _s6_bytes({**graph, "receipt_sha256": _sha(_s6_bytes(graph))})
    prepare = _s6_bytes(
        {
            "schema": "release.s6-prepare-receipt.v3",
            "outcome": "success",
            "advance_isolated_market_graph": True,
            "candidate_sha": payload["candidate"]["commit"],
            "target_trade_date": _DAY,
            "universe_count": 2,
            "universe_sha256": _sha(_payload_bytes(["000001.SZ", "000002.SZ"])),
            "attempt_id": graph["attempt_id"],
            "attempt_plan_sha256": graph["attempt_plan_sha256"],
            "execution_image_id": graph["execution_image_id"],
            "current_market_graph_refresh_sha256": _sha(receipt),
            "current_market_graph_refresh_receipt_sha256": _sha(_s6_bytes(graph)),
            "current_market_graph_refresh_attempt_id": graph["task_attempt_id"],
            **{
                "current_market_graph_refresh_" + k: graph[k]
                for k in (
                    "task_id",
                    "run_id",
                    "activation_id",
                    "source_time_min",
                    "source_time_max",
                )
            },
        }
    )
    return {
        "market_graph_receipt_payload": receipt,
        "prepare_receipt_payload": prepare,
        "expected_prepare_receipt_sha256": _sha(prepare),
    }


def _fixture(*, valuation=False, allow_partial=True, minimum_ratio=0.5):
    payload, registry, _ = _with_quote_keys()
    publications, result = _graph(partial=True)
    run = result["run_id"]
    activation = str(uuid5(NAMESPACE_URL, f"agomtradepro:current-market-activation:{run}"))
    graph = {
        "schema": "release.s6-isolated-market-graph-refresh.v2",
        "candidate_sha": payload["candidate"]["commit"],
        "attempt_id": "1" * 32,
        "attempt_plan_sha256": "2" * 64,
        "execution_image_id": "sha256:" + "3" * 64,
        "task_attempt_id": "4" * 32,
        "task_id": "s6-market-refresh-" + "1" * 32,
        "task_name": "data_center.refresh_full_market_publications",
        "outcome": "success",
        "run_id": run,
        "activation_id": activation,
        "target_trade_date": _DAY,
        "task_result": result,
        "publications": publications,
        "pointers": [],
        "member_hashes": {},
        "fact_hashes": {},
    }
    observed = []
    for item, header, summary in zip(
        payload["datasets"][1:], publications, result["datasets"], strict=True
    ):
        key, pub = item["dataset_key"], item["publication"]
        assert key == header["dataset_key"] == summary["dataset_key"]
        if key == "equity.price.bar":
            for member, comparison in zip(item["members"], item["comparisons"], strict=True):
                name = member["natural_key"].replace("latest", f"{_DAY}:daily:unadjusted")
                member["natural_key"] = comparison["natural_key"] = name
                member["observed_at"] = f"{_DAY}T07:00:00+00:00"
                member["source_published_at"] = member["observed_at"]
        is_valuation = key == "equity.valuation.fact"
        if is_valuation:
            for member, comparison in zip(item["members"], item["comparisons"], strict=True):
                name = member["natural_key"].replace("latest", _DAY)
                member["natural_key"] = comparison["natural_key"] = name
            if valuation:
                policy = replace(
                    _publication_policy(key)[0],
                    allow_partial=allow_partial,
                    minimum_coverage_ratio=minimum_ratio,
                )
                item["publication_policy"].update(
                    allow_partial=allow_partial,
                    minimum_coverage_ratio=minimum_ratio,
                    content_hash=policy.content_hash,
                )
                pub["policy_identity"] = policy.identity
        blocks = []
        if not is_valuation or valuation:
            item["members"].pop()
            item["comparisons"].pop()
            blocks.append(
                PublicationScopeBlock(
                    asset_code="000002.SZ",
                    reason_code=(
                        "valuation_source_data_unavailable"
                        if is_valuation
                        else header["scope_blocks"][0]["reason_code"]
                    ),
                    target_trade_date=date.fromisoformat(_DAY),
                    source=item["observed_source"],
                    publication_run_id=run,
                    policy_version=pub["policy_identity"],
                    evidence_source="" if is_valuation else "fixture.suspend_d",
                )
            )
        refs = [_reference_from_payload(m) for m in item["members"]]
        observed.extend(m.observed_at for m in refs)
        as_of = max(m.observed_at for m in refs).isoformat()
        item["observed_at"] = as_of.replace("+00:00", "Z")
        pub["member_count"] = pub["covered_asset_count"] = len(refs)
        member_hash = publication_hash(refs, policy_identity=pub["policy_identity"])
        content = publication_hash(
            refs, policy_identity=pub["policy_identity"], scope_blocks=blocks
        )
        pub["publication_hash"] = content
        pub["publication_id"] = current_publication_id_for_hash(key, "current", content)
        if blocks:
            pub["scope_blocks"] = [
                replace(b, publication_id=pub["publication_id"]).to_dict() for b in blocks
            ]
        _refresh_snapshot_hashes(item)
        published = datetime.fromisoformat(CAPTURED_AT).isoformat()
        header.update(
            publication_id=pub["publication_id"],
            publication_hash=content,
            selected_source=item["observed_source"],
            policy_version=pub["policy_identity"],
            member_manifest_hash=member_hash,
            member_count=len(refs),
            coverage_requested_count=2,
            coverage_selected_count=len(refs),
            coverage_eligible_count=len(refs),
            coverage_missing_count=len(blocks),
            scope_blocks=json.loads(json.dumps(pub.get("scope_blocks", []))),
            as_of=as_of,
            published_at=published,
            members_sealed_at=published,
        )
        summary.update(
            publication_id=pub["publication_id"],
            publication_hash=content,
            policy_identity=pub["policy_identity"],
            member_count=len(refs),
            requested_asset_count=2,
            covered_asset_count=len(refs),
            missing_asset_count=len(blocks),
            scope_blocks=header["scope_blocks"],
            outcome="partial" if blocks else "success",
            as_of=as_of,
            published_at=published,
        )
        graph["pointers"].append(
            {
                "dataset_key": key,
                "publication_id": pub["publication_id"],
                "publication_hash": content,
                "activation_id": activation,
            }
        )
        graph["member_hashes"][key] = member_hash
        graph["fact_hashes"][key] = _sha(
            _s6_bytes(
                [
                    {field: m[field] for field in ("fact_table", "fact_pk", "fact_content_hash")}
                    for m in item["members"]
                ]
            )
        )
    result.update(
        requested=2,
        requested_asset_count=2,
        succeeded=1,
        succeeded_asset_count=1,
        missing_asset_codes=["000002.SZ"],
        excluded_non_trading_codes=["000002.SZ"],
        target_trade_date=_DAY,
        published_members=sum(h["member_count"] for h in publications),
        publication_ids=[h["publication_id"] for h in publications],
        scope_blocks=[b for h in publications for b in h["scope_blocks"]],
        quote_scope_blocks=publications[1]["scope_blocks"],
    )
    graph.update(
        source_time_min=min(observed).isoformat(), source_time_max=max(observed).isoformat()
    )
    graph["task_result_sha256"] = _sha(_payload_bytes(result))
    return payload, registry, graph


def _parse(payload, registry, evidence):
    return parse_data02_publication_tolerance_snapshot(
        _payload_bytes(payload), policy_registry_payload=_payload_bytes(registry), **evidence
    )


@pytest.mark.parametrize("valuation", [False, True])
def test_scope_partition_keeps_real_coverage_and_exact_comparisons(valuation):
    payload, registry, graph = _fixture(valuation=valuation)
    evidence = _evidence(payload, graph)
    report = _parse(payload, registry, evidence).to_dict()
    assert report["reconciliation_passed"] and not report["production_ready"]
    assert report["universe"] == payload["universe"]
    assert report["prepare_receipt_sha256"] == evidence["expected_prepare_receipt_sha256"]
    for i, item in enumerate(report["datasets"]):
        if i == 0 or i == 3 and not valuation:
            assert "scope_blocks" not in item["publication"]
            continue
        assert item["publication"]["scope_blocks"] == graph["publications"][i - 1]["scope_blocks"]
        assert item["publication"]["covered_asset_count"] == len(item["comparisons"]) == 1
        assert item["covered_asset_codes_hash"] == _universe_hash("000001.SZ")
    payload["datasets"][1]["comparisons"][0]["observed_value"] = "10.1"
    _refresh_snapshot_hashes(payload["datasets"][1])
    assert _parse(payload, registry, evidence).breach_count == 1


@pytest.mark.parametrize(
    "field",
    ["prepare_receipt_payload", "market_graph_receipt_payload", "expected_prepare_receipt_sha256"],
)
def test_scope_receipt_cannot_self_authorize(field):
    payload, registry, graph = _fixture()
    with pytest.raises(Data02PublicationToleranceEvidenceError):
        parse(payload, registry)
    evidence = _evidence(payload, graph)
    del evidence[field]
    with pytest.raises(Data02PublicationToleranceEvidenceError):
        _parse(payload, registry, evidence)


@pytest.mark.parametrize(
    "field,value",
    [
        ("task_attempt_id", "other"),
        ("task_result_sha256", None),
        ("execution_image_id", "unverified"),
        ("attempt_id", "unbound"),
    ],
)
def test_rehashed_receipts_require_s6_task_identity(field, value):
    payload, registry, graph = _fixture()
    graph[field] = value
    if field == "attempt_id":
        graph["task_id"] = "s6-market-refresh-" + value
    with pytest.raises(Data02PublicationToleranceEvidenceError):
        _parse(payload, registry, _evidence(payload, graph))


def test_rehashed_exclusion_cannot_replace_independently_verified_graph():
    payload, registry, graph = _fixture()
    item = payload["datasets"][2]
    pub = item["publication"]
    old = pub["scope_blocks"][0]
    forged = PublicationScopeBlock(
        **{**old, "target_trade_date": date.fromisoformat(_DAY), "evidence_source": "other"}
    )
    pub["publication_hash"] = publication_hash(
        [_reference_from_payload(m) for m in item["members"]],
        policy_identity=pub["policy_identity"],
        scope_blocks=[forged],
    )
    pub["publication_id"] = current_publication_id_for_hash(
        item["dataset_key"], "current", pub["publication_hash"]
    )
    pub["scope_blocks"] = [replace(forged, publication_id=pub["publication_id"]).to_dict()]
    with pytest.raises(Data02PublicationToleranceEvidenceError, match="market graph"):
        _parse(payload, registry, _evidence(payload, graph))


def test_plain_v2_preserves_output_schema_and_rejects_unused_receipts():
    payload, registry, _ = _with_quote_keys()
    report = parse(payload, registry).to_dict()
    assert "prepare_receipt_sha256" not in report
    assert all("scope_blocks" not in item["publication"] for item in report["datasets"])
    _, _, graph = _fixture()
    with pytest.raises(Data02PublicationToleranceEvidenceError, match="unused"):
        _parse(payload, registry, _evidence(payload, graph))


@pytest.mark.parametrize(
    "fault",
    [
        "scope_substitution",
        "scope_duplicate",
        "scope_overlap",
        "scope_unbound",
        "scope_source",
        "scope_reason",
        "scope_day",
        "scope_run",
        "scope_policy",
        "scope_id",
        "scope_legacy_hash",
        "financial",
        "count",
        "comparison",
        "commit",
        "digest",
        "graph_replaced",
        "pointer",
        "task",
        "fact",
        "member",
        "timestamp",
        "foreign_graph",
        "universe",
        "empty",
    ],
)
def test_scope_rejects_incomplete_or_cross_attempt_evidence(fault):
    payload, registry, graph = _fixture()
    evidence = _evidence(payload, graph)
    item = payload["datasets"][1]
    pub = item["publication"]
    block = pub["scope_blocks"][0]
    bad_fields = {
        "scope_substitution": ("asset_code", "000003.SZ"),
        "scope_overlap": ("asset_code", "000001.SZ"),
        "scope_source": ("source", "different"),
        "scope_reason": ("reason_code", "quote_full_day_suspension"),
        "scope_day": ("target_trade_date", "2026-09-20"),
        "scope_run": ("publication_run_id", "other"),
        "scope_policy": ("policy_version", "other"),
        "scope_id": ("publication_id", "other"),
    }
    if fault in bad_fields:
        name, value = bad_fields[fault]
        block[name] = value
    elif fault == "scope_duplicate":
        pub["scope_blocks"].append(dict(block))
    elif fault == "scope_unbound":
        del block["evidence_source"]
    elif fault == "scope_legacy_hash":
        pub["publication_hash"] = graph["member_hashes"][item["dataset_key"]]
    elif fault == "financial":
        payload["datasets"][0]["publication"]["scope_blocks"] = [block]
    elif fault == "empty":
        payload["datasets"][3]["publication"]["scope_blocks"] = []
    elif fault == "count":
        pub["covered_asset_count"] += 1
    elif fault == "comparison":
        item["comparisons"].clear()
        _refresh_snapshot_hashes(item)
    elif fault == "commit":
        payload["candidate"]["commit"] = "0" * 40
    elif fault == "digest":
        evidence["expected_prepare_receipt_sha256"] = "0" * 64
    elif fault == "graph_replaced":
        evidence["market_graph_receipt_payload"] += b" "
    elif fault == "universe":
        payload["universe"]["universe_hash"] = _universe_hash("000001.SZ", "000003.SZ")
    else:
        if fault == "pointer":
            graph["pointers"][0]["activation_id"] = "foreign"
        elif fault == "task":
            graph["task_result"]["failed"] = 0
        elif fault == "fact":
            graph["fact_hashes"][item["dataset_key"]] = "0" * 64
        elif fault == "member":
            graph["member_hashes"][item["dataset_key"]] = "0" * 64
        elif fault == "timestamp":
            graph["source_time_max"] = CAPTURED_AT
        elif fault == "foreign_graph":
            graph["candidate_sha"] = "f" * 40
        else:
            pytest.fail(fault)
        evidence = _evidence(payload, graph)
    with pytest.raises(Data02PublicationToleranceEvidenceError):
        _parse(payload, registry, evidence)


@pytest.mark.parametrize("allowed,ratio", [(False, 0.5), (True, 0.75)])
def test_valuation_must_honor_full_denominator_even_with_pinned_receipt(allowed, ratio):
    payload, registry, graph = _fixture(valuation=True, allow_partial=allowed, minimum_ratio=ratio)
    with pytest.raises(Data02PublicationToleranceEvidenceError):
        _parse(payload, registry, _evidence(payload, graph))


def test_recorder_passes_external_evidence_without_overriding_real_registry(tmp_path, monkeypatch):
    payload, registry, graph = _fixture()
    evidence = _evidence(payload, graph)
    source = tmp_path / "input.json"
    policies = tmp_path / "fixture-only.json"
    prepare = tmp_path / "prepare.json"
    market = tmp_path / "graph.json"
    source.write_bytes(_payload_bytes(payload))
    policies.write_bytes(_payload_bytes(registry))
    prepare.write_bytes(evidence["prepare_receipt_payload"])
    market.write_bytes(evidence["market_graph_receipt_payload"])
    monkeypatch.setattr(recorder, "DEFAULT_POLICY_REGISTRY", policies)
    with pytest.raises(Data02PublicationToleranceEvidenceError, match="registry drift"):
        recorder.record_data02_publication_tolerance_evidence(source)
    # The synthetic provider and units below are confined to the test registry.
    from apps.data_center.application.data02_numeric_matrix import (
        NumericFieldMapping,
        ReviewedNumericMatrix,
    )

    mapping = {
        k["dataset_key"]: {
            f["field_name"]: NumericFieldMapping(
                "fixture", f["field_name"], f["unit"], f["unit"], "1", None, None
            )
            for f in k["fields"]
        }
        for k in registry["policies"]
    }
    synthetic = ReviewedNumericMatrix(
        policies.read_bytes(),
        mapping,
        {item["dataset_key"]: item["observed_source"] for item in payload["datasets"]},
        "daily",
        "unadjusted",
    )
    monkeypatch.setattr(recorder, "load_reviewed_matrix", lambda: synthetic)
    result = recorder.record_data02_publication_tolerance_evidence(
        source,
        market_graph_receipt_path=market,
        prepare_receipt_path=prepare,
        expected_prepare_receipt_sha256=evidence["expected_prepare_receipt_sha256"],
    )
    assert result.reconciliation_passed and not result.written
