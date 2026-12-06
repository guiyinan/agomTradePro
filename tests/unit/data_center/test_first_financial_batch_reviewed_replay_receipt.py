"""Public production verifier for the ten-security reviewed replay receipt."""

from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid5

import pytest

from apps.data_center.infrastructure.financial_first_batch_evidence import verify_trial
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
