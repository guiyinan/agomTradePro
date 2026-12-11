"""Public production verifier for the ten-security reviewed replay receipt."""

import hashlib
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid5

import pytest

from apps.data_center.infrastructure.financial_first_batch_evidence import verify_trial
from apps.data_center.infrastructure.financial_first_batch_reviewed_replay import (
    previous_qualification_members,
)
from core.exceptions import DataValidationError
from tests.unit.data_center.test_first_financial_batch_recovery_receipt import trial as trial


@pytest.fixture
def reviewed(trial):
    receipt, inputs, binding = trial
    source = receipt.pop("retained_source")
    parent, child = source["run_id"], receipt["run_id"]
    writer = str(uuid5(UUID(child), "financial-first-ten-reviewed-replay.v1"))
    metrics = tuple(f"metric-{i}" for i in range(8))
    required = frozenset((*metrics, "gap-1", "gap-2"))
    previous_members, members, pairs = [], [], []
    for i, (member, row) in enumerate(zip(inputs.members, receipt["slices"], strict=True)):
        template = next(iter(member.fields.values()))
        fields = {
            metric: replace(
                template,
                qualification=f"qualification-{j}",
                value=Decimal(f"{j}.00"),
                comparison="printed",
            )
            for j, metric in enumerate(metrics)
        }
        previous_members.append(replace(member, fields=dict(fields)))
        if i == 4:
            previous_fields = {
                k: {
                    "qualification": v.qualification,
                    "unit": v.unit,
                    "comparison": v.comparison,
                    "value": str(v.value),
                }
                for k, v in fields.items()
            }
            del fields[metrics[-1]]
            fields[metrics[0]] = replace(fields[metrics[0]], value=Decimal("99.01"))
            member = replace(member, plan=replace(member.plan, plan_file_sha256="9" * 64))
        members.append(replace(member, fields=fields))
        acquisition = parent if i == 0 else child if i < 5 else writer
        row.update(
            writer_run_id=writer,
            acquisition_run_id=acquisition,
            new_physical_requests=0 if i < 5 else 2,
            plan_sha256=member.plan.plan_file_sha256,
            missing_metrics=sorted(required - fields.keys()),
        )
        sample = row["fields"][0]
        endpoints = list(row["originals"])
        row["fields"] = []
        for j, (metric, field) in enumerate(fields.items()):
            endpoint = endpoints[j % 2]
            pin = row["originals"][endpoint]
            row["fields"].append(
                dict(
                    sample,
                    metric_code=metric,
                    qualification=field.qualification,
                    fact_pk=100 * i + j + 1,
                    source_value=str(field.value),
                    canonical_value=str(field.value),
                    endpoint=endpoint,
                    capture_id=pin["capture_id"],
                    raw_audit_id=pin["raw_audit_id"],
                    raw_sha256=pin["body_sha256"],
                )
            )
        if i < 5:
            pairs.append(
                {
                    "ordinal": i,
                    "asset_code": row["asset_code"],
                    "acquisition_run_id": acquisition,
                    "originals": {
                        endpoint: dict(
                            pin, egress_audit_id=200 + 2 * i + j, raw_audit_sha256="e" * 64
                        )
                        for j, (endpoint, pin) in enumerate(row["originals"].items())
                    },
                }
            )
    prior = replace(inputs, members=tuple(previous_members), required_metrics=required)
    inputs = replace(prior, members=tuple(members))
    runs = [
        {
            "run_id": run,
            "candidate_sha": candidate,
            "scope_sha256": replace(prior, candidate_sha=candidate).scope_sha256(),
            "owner_event_sha256": owner * 64,
            "checkpoint_revision": revision,
            "failure_reason": reason,
            "physical_requests": count,
        }
        for run, candidate, owner, revision, reason, count in (
            (parent, "b" * 40, "a", 3, "FIN_AVAILABILITY_GOVERNANCE_SOURCE_CHANGED", 2),
            (child, "c" * 40, "b", 12, "financial_native_issuer_value_mismatch", 8),
        )
    ]
    receipt.update(
        schema="financial.first-ten-isolated-write.v3",
        run_id=writer,
        physical_requests=10,
        prior_physical_requests=10,
        reused_responses=10,
        scope_sha256=inputs.scope_sha256(),
        retained_source_set={
            "runs": runs,
            "changed_ordinal": 4,
            "previous_plan_sha256": prior.members[4].plan.plan_file_sha256,
            "previous_fields": previous_fields,
            "pairs": pairs,
        },
    )
    return receipt, inputs, binding


def check(case):
    receipt, inputs, binding = case
    return verify_trial(receipt, inputs=inputs, binding=binding)


def test_all_ten_written_by_new_runner_from_five_retained_and_five_new_pairs(reviewed):
    written = check(reviewed)
    assert [len(row) for row in written] == [8, 8, 8, 8, 7, 8, 8, 8, 8, 8]
    assert sum(len(row["missing_metrics"]) for row in reviewed[0]["slices"]) == 21


def test_verify_accepts_current_qualification_identities(reviewed):
    receipt, inputs, binding = reviewed
    members = []
    for i, member in enumerate(inputs.members):
        fields = {
            metric: replace(field, qualification=f"current-{i}-{metric}")
            for metric, field in member.fields.items()
        }
        discovery = replace(
            member.plan.discovery_plan,
            qualification_identities=tuple(
                sorted(field.qualification for field in fields.values())
            ),
        )
        plan = replace(
            member.plan,
            discovery_plan=discovery,
            plan_file_sha256=hashlib.sha256(
                (member.plan.plan_file_sha256 + ":current").encode()
            ).hexdigest(),
        )
        members.append(replace(member, plan=plan, fields=fields))
    current = replace(inputs, candidate_sha="b" * 40, sha256="c" * 64, members=tuple(members))
    receipt["retained_source_set"]["previous_members"] = previous_qualification_members(inputs)
    receipt["scope_sha256"] = current.scope_sha256()
    receipt["binding"] = dict(receipt["binding"], candidate_sha=current.candidate_sha)
    binding = dict(binding, candidate_sha=current.candidate_sha)
    for row, member in zip(receipt["slices"], current.members, strict=True):
        row["plan_sha256"] = member.plan.plan_file_sha256
        for field in row["fields"]:
            field["qualification"] = member.fields[field["metric_code"]].qualification

    assert sum(map(len, check((receipt, current, binding)))) == 79

    metric = next(iter(inputs.members[0].fields))
    receipt["retained_source_set"]["previous_members"][0]["qualifications"][metric] = "forged"
    with pytest.raises(DataValidationError):
        check((receipt, current, binding))


def test_historical_provider_identity_requires_a_signed_scope(reviewed):
    """Only an Owner-signed historical provider hash can satisfy the new stable identity."""

    receipt, inputs, binding = reviewed
    historical = "f" * 64
    binding = dict(binding, provider_identity_sha256="b" * 64)
    receipt["binding"] = dict(receipt["binding"], provider_identity_sha256=historical)
    signed = replace(inputs, historical_provider_identity_sha256=(historical,))
    receipt["scope_sha256"] = signed.scope_sha256()

    assert sum(map(len, check((receipt, signed, binding)))) == 79

    receipt["scope_sha256"] = inputs.scope_sha256()
    with pytest.raises(DataValidationError):
        check((receipt, inputs, binding))


@pytest.fixture
def successor(reviewed):
    receipt, inputs, binding = reviewed
    sources = receipt["retained_source_set"]
    third = receipt["run_id"]
    writer = str(uuid5(UUID(third), "financial-first-ten-reviewed-replay.v1"))
    sources["runs"].append(
        {
            "run_id": third,
            "candidate_sha": inputs.candidate_sha,
            "scope_sha256": inputs.scope_sha256(),
            "owner_event_sha256": receipt["owner_event_sha256"],
            "checkpoint_revision": 18,
            "failure_reason": "FINANCIAL_E1_WRITE_READBACK_FAILED",
            "physical_requests": 6,
        }
    )
    inputs = replace(inputs, candidate_sha="f" * 40)
    receipt["binding"] = dict(receipt["binding"], candidate_sha=inputs.candidate_sha)
    binding = dict(binding, candidate_sha=inputs.candidate_sha)
    receipt.update(
        scope_sha256=inputs.scope_sha256(),
        owner_event_sha256="1" * 64,
        run_id=writer,
        physical_requests=4,
        prior_physical_requests=16,
        reused_responses=16,
    )
    for i, row in enumerate(receipt["slices"]):
        row["writer_run_id"] = writer
        if 5 <= i < 8:
            row["new_physical_requests"] = 0
            sources["pairs"].append(
                {
                    "ordinal": i,
                    "asset_code": row["asset_code"],
                    "acquisition_run_id": third,
                    "originals": {
                        name: dict(pin, egress_audit_id=200 + 2 * i + j, raw_audit_sha256="e" * 64)
                        for j, (name, pin) in enumerate(row["originals"].items())
                    },
                }
            )
        if i >= 8:
            row["acquisition_run_id"] = writer
    return receipt, inputs, binding


def test_three_failed_acquisitions_and_one_new_writer(successor):
    receipt = successor[0]
    assert sum(map(len, check(successor))) == 79
    assert sum(len(row["missing_metrics"]) for row in receipt["slices"]) == 21
    assert [run["physical_requests"] for run in receipt["retained_source_set"]["runs"]] == [2, 8, 6]
    assert sum(row["new_physical_requests"] for row in receipt["slices"]) == 4
    assert receipt["cumulative_physical_requests"] == 20


@pytest.mark.parametrize(
    ("path", "bad"),
    [
        (("retained_source_set", "runs", 2, "scope_sha256"), "1" * 64),
        (("retained_source_set", "runs", 2, "run_id"), "00000000-0000-0000-0000-000000000001"),
        (("retained_source_set", "runs", 2, "physical_requests"), 16),
        (
            ("retained_source_set", "runs", 2, "failure_reason"),
            "financial_native_issuer_value_mismatch",
        ),
        (("retained_source_set", "runs", 2, "checkpoint_revision"), 0),
        (("retained_source_set", "runs", 2, "owner_event_sha256"), None),
        (("retained_source_set", "pairs", 7, "ordinal"), 6),
        (("slices", 4, "writer_run_id"), "original-writer"),
        (("slices", 7, "new_physical_requests"), 2),
        (("slices", 8, "new_physical_requests"), 0),
        (("slices", 9, "fields", 0, "canonical_value"), "9.00"),
        (("slices", 4, "missing_metrics"), []),
        (("physical_requests",), 4.0),
        (("prior_physical_requests",), 10),
        (("reused_responses",), 6),
        (("cumulative_physical_requests",), 24),
    ],
)
def test_successor_rejects_inconsistent_evidence(successor, path, bad):
    node = successor[0]
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = bad
    with pytest.raises(DataValidationError):
        check(successor)


@pytest.mark.parametrize(
    "mutation",
    [
        "same-candidate",
        "old-scope",
        "truncated-prefix",
        "extra-run",
        "shift-origin",
        "repeat-egress",
    ],
)
def test_successor_rejects_splicing(successor, mutation):
    receipt, inputs, _ = successor
    source = receipt["retained_source_set"]
    runs, pairs = source["runs"], source["pairs"]
    if mutation == "same-candidate":
        runs[2].update(candidate_sha=inputs.candidate_sha, scope_sha256=inputs.scope_sha256())
    elif mutation == "old-scope":
        runs[2]["scope_sha256"] = runs[1]["scope_sha256"]
    elif mutation == "truncated-prefix":
        pairs.pop()
        receipt.update(prior_physical_requests=14, reused_responses=14, physical_requests=6)
    elif mutation == "extra-run":
        runs.append(dict(runs[-1]))
    elif mutation == "shift-origin":
        pairs[5]["acquisition_run_id"] = receipt["slices"][5]["acquisition_run_id"] = runs[1][
            "run_id"
        ]
    else:
        endpoint = next(iter(pairs[7]["originals"]))
        pairs[7]["originals"][endpoint]["egress_audit_id"] = pairs[0]["originals"][endpoint][
            "egress_audit_id"
        ]
    with pytest.raises(DataValidationError):
        check(successor)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("retained_source",), {}),
        (("run_id",), "00000000-0000-0000-0000-000000000001"),
        (("physical_requests",), 10.0),
        (("prior_physical_requests",), 2),
        (("reused_responses",), 8),
        (("cumulative_physical_requests",), 22),
        (("securities_written",), 10.0),
        (("retained_source_set", "runs", 0, "candidate_sha"), "d" * 40),
        (("retained_source_set", "runs", 0, "physical_requests"), 0),
        (("retained_source_set", "runs", 1, "failure_reason"), "other"),
        (("retained_source_set", "runs", 1, "run_id"), "00000000-0000-0000-0000-000000000001"),
        (("retained_source_set", "runs", 1, "scope_sha256"), "a" * 64),
        (("retained_source_set", "runs", 1, "physical_requests"), 10),
        (("retained_source_set", "runs", 1, "checkpoint_revision"), True),
        (("retained_source_set", "runs", 0, "extra"), True),
        (("retained_source_set", "previous_fields", "metric-7", "value"), 7.0),
        (("retained_source_set", "previous_plan_sha256"), "f" * 64),
        (("retained_source_set", "pairs", 0, "ordinal"), False),
        (("retained_source_set", "pairs", 4, "asset_code"), "other"),
        (("retained_source_set", "changed_ordinal"), 5),
        (("slices", 4, "acquisition_run_id"), "other"),
        (("slices", 5, "new_physical_requests"), 0),
        (("slices", 0, "writer_run_id"), "other"),
        (("slices", 9, "writer_run_id"), "other"),
        (("slices", 4, "fields", 0, "canonical_value"), "0.00"),
        (("slices", 9, "fields", 0, "fact_pk"), 1),
        (("slices", 4, "missing_metrics"), []),
    ],
)
def test_reject_changed_evidence(reviewed, path, value):
    node = reviewed[0]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    with pytest.raises(DataValidationError):
        check(reviewed)


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate-egress",
        "swapped-endpoints",
        "extra-pin",
        "missing-pin",
        "duplicate-capture",
        "disagreeing-egress",
        "out-of-order",
    ],
)
def test_retained_original_pins(reviewed, mutation):
    receipt = reviewed[0]
    pairs = receipt["retained_source_set"]["pairs"]
    pins = pairs[2]["originals"]
    main, balance = pins
    if mutation == "duplicate-egress":
        pins[main]["egress_audit_id"] = pairs[0]["originals"][main]["egress_audit_id"]
    elif mutation == "swapped-endpoints":
        pins[main], pins[balance] = pins[balance], pins[main]
    elif mutation == "extra-pin":
        pins[main]["extra"] = 1
    elif mutation == "missing-pin":
        del pins[main]["raw_audit_sha256"]
    elif mutation == "duplicate-capture":
        receipt["slices"][6]["originals"][main]["capture_id"] = pins[main]["capture_id"]
    elif mutation == "disagreeing-egress":
        receipt["slices"][2]["originals"][main]["egress_audit_id"] = -1
    else:
        pairs.reverse()
    with pytest.raises(DataValidationError):
        check(reviewed)


@pytest.mark.parametrize(
    "mutation", ["unit", "comparison", "qualification", "precision", "new-metric"]
)
def test_old_scope_hashes_do_not_excuse_contract_drift(reviewed, mutation):
    receipt, inputs, _ = reviewed
    source = receipt["retained_source_set"]
    previous = source["previous_fields"]
    if mutation == "new-metric":
        del previous["metric-0"]
    elif mutation == "precision":
        previous["metric-0"]["value"] = "0.0"
    else:
        previous["metric-0"][mutation] = {
            "unit": "other",
            "comparison": "exact",
            "qualification": "different",
        }[mutation]
    # Recompute BOTH old digests so this probes semantic checks independently of hashing.
    from apps.data_center.infrastructure.financial_native_batch_inputs import _field

    member = inputs.members[4]
    old = replace(
        member,
        fields={k: _field(v) for k, v in previous.items()},
        plan=replace(member.plan, plan_file_sha256=source["previous_plan_sha256"]),
    )
    for run in source["runs"]:
        run["scope_sha256"] = replace(
            inputs,
            members=inputs.members[:4] + (old,) + inputs.members[5:],
            candidate_sha=run["candidate_sha"],
        ).scope_sha256()
    with pytest.raises(DataValidationError):
        check(reviewed)


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("key", ["retained_source_set", "writer_run_id"])
def test_earlier_versions_reject_reviewed_fields(trial, version, key):
    receipt = trial[0]
    if version == 1:
        receipt.update(schema="financial.first-ten-isolated-write.v1", physical_requests=20)
        for field in (
            "retained_source",
            "prior_physical_requests",
            "reused_responses",
            "cumulative_physical_requests",
        ):
            del receipt[field]
        for record in receipt["slices"]:
            del record["acquisition_run_id"], record["new_physical_requests"]
    assert len(check(trial)) == 10
    if key == "retained_source_set":
        receipt[key] = {}
    else:
        receipt["slices"][9][key] = receipt["run_id"]
    with pytest.raises(DataValidationError):
        check(trial)


@pytest.fixture
def completed(successor):
    receipt, inputs, binding = successor
    check(successor)
    source = receipt["retained_source_set"]
    last = receipt["run_id"]
    writer = str(uuid5(UUID(last), "financial-first-ten-reviewed-replay.v1"))
    source["completed_trial_sha256"] = "6" * 64
    source["runs"].append(
        {
            "run_id": last,
            "candidate_sha": inputs.candidate_sha,
            "scope_sha256": inputs.scope_sha256(),
            "owner_event_sha256": receipt["owner_event_sha256"],
            "evidence_ledger_sha256": receipt["evidence_ledger_sha256"],
            "terminal_reason": "financial_native_batch_scope_complete",
            "checkpoint_revision": 21,
            "physical_requests": 4,
        }
    )
    inputs = replace(inputs, candidate_sha="9" * 40)
    receipt.update(
        schema="financial.first-ten-isolated-write.v4",
        scope_sha256=inputs.scope_sha256(),
        run_id=writer,
        physical_requests=0,
        prior_physical_requests=20,
        reused_responses=20,
        binding=dict(receipt["binding"], candidate_sha=inputs.candidate_sha),
    )
    for i, row in enumerate(receipt["slices"]):
        row.update(writer_run_id=writer, new_physical_requests=0)
        if i >= 8:
            source["pairs"].append(
                {
                    "ordinal": i,
                    "asset_code": row["asset_code"],
                    "acquisition_run_id": last,
                    "originals": {
                        name: dict(pin, egress_audit_id=200 + 2 * i + j, raw_audit_sha256="e" * 64)
                        for j, (name, pin) in enumerate(row["originals"].items())
                    },
                }
            )
        row["originals"] = {
            name: dict(pin) for name, pin in source["pairs"][i]["originals"].items()
        }
    return receipt, inputs, dict(binding, candidate_sha=inputs.candidate_sha)


def test_completed_trial_rewrites_ten_without_new_acquisitions(completed):
    receipt, _, _ = completed
    assert list(map(len, check(completed))) == [8, 8, 8, 8, 7, 8, 8, 8, 8, 8]
    assert sum(len(s["missing_metrics"]) for s in receipt["slices"]) == 21
    assert [r["physical_requests"] for r in receipt["retained_source_set"]["runs"]] == [2, 8, 6, 4]


@pytest.mark.parametrize(
    ("path", "bad"),
    [
        (("retained_source_set", "completed_trial_sha256"), "bad"),
        (("retained_source_set", "runs", 3, "terminal_reason"), "failed"),
        (("retained_source_set", "runs", 3, "scope_sha256"), "0" * 64),
        (("retained_source_set", "runs", 3, "owner_event_sha256"), None),
        (("retained_source_set", "runs", 3, "evidence_ledger_sha256"), None),
        (("retained_source_set", "runs", 3, "checkpoint_revision"), True),
        (("retained_source_set", "runs", 3, "physical_requests"), 4.0),
        (("retained_source_set", "runs", 2, "physical_requests"), 10),
        (("retained_source_set", "pairs", 8, "ordinal"), 9),
        (("prior_physical_requests",), 16),
        (("physical_requests",), False),
        (("reused_responses",), 16),
        (("cumulative_physical_requests",), 24),
        (("slices", 9, "new_physical_requests"), 2),
        (("slices", 9, "fields", 0, "canonical_value"), "9.00"),
        (("slices", 4, "missing_metrics"), []),
    ],
)
def test_completed_trial_rejects_invalid_evidence(completed, path, bad):
    node = completed[0]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = bad
    with pytest.raises(DataValidationError):
        check(completed)


@pytest.mark.parametrize(
    "mutation",
    [
        "wrong-fourth-run",
        "same-candidate",
        "same-as-third",
        "wrong-writer",
        "old-slice-writer",
        "shift-acquisition",
        "missing-pin",
        "duplicate-egress",
        "fourth-failure",
        "short-prefix",
        "drop-completed-hash",
        "v3-with-four-runs",
        "v3-eight-with-completed-hash",
    ],
)
def test_completed_trial_rejects_spliced_chain(completed, mutation):
    receipt, inputs, _ = completed
    src = receipt["retained_source_set"]
    runs, pairs = src["runs"], src["pairs"]
    last = runs[3]
    endpoint = next(iter(pairs[9]["originals"]))
    if mutation == "wrong-fourth-run":
        last["run_id"] = runs[1]["run_id"]
    elif mutation == "same-candidate" or mutation == "same-as-third":
        sha = inputs.candidate_sha if mutation == "same-candidate" else runs[2]["candidate_sha"]
        last.update(
            candidate_sha=sha, scope_sha256=replace(inputs, candidate_sha=sha).scope_sha256()
        )
    elif mutation == "wrong-writer":
        receipt["run_id"] = last["run_id"]
    elif mutation == "old-slice-writer":
        receipt["slices"][-1]["writer_run_id"] = last["run_id"]
    elif mutation == "shift-acquisition":
        pairs[8]["acquisition_run_id"] = receipt["slices"][8]["acquisition_run_id"] = runs[2][
            "run_id"
        ]
    elif mutation == "missing-pin":
        del receipt["slices"][9]["originals"][endpoint]["raw_audit_sha256"]
    elif mutation == "duplicate-egress":
        both = pairs[9]["originals"][endpoint]
        both["egress_audit_id"] = pairs[8]["originals"][endpoint]["egress_audit_id"]
        receipt["slices"][9]["originals"][endpoint].update(both)
    elif mutation == "fourth-failure":
        last["failure_reason"] = last.pop("terminal_reason")
    elif mutation == "short-prefix":
        pairs.pop()
        receipt.update(physical_requests=2, prior_physical_requests=18, reused_responses=18)
    elif mutation == "drop-completed-hash":
        del src["completed_trial_sha256"]
    else:
        receipt["schema"] = "financial.first-ten-isolated-write.v3"
        if mutation == "v3-eight-with-completed-hash":
            runs.pop()
            del pairs[8:]
    with pytest.raises(DataValidationError):
        check(completed)
