"""Validate the audit chain of a reviewed financial batch replay."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from uuid import UUID

from apps.data_center.application.financial_first_batch_identity import (
    recovery_run_id,
    reviewed_replay_run_id,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs, _field
from core.exceptions import DataValidationError


def _valid_digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _valid_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _count_is(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _accepts_historical_provider_identity(
    identity: Mapping[str, object],
    binding: Mapping[str, object],
    historical_provider_identity_sha256: tuple[str, ...],
) -> bool:
    """Allow only an Owner-signed provider hash substitution without other drift."""

    actual = identity.get("provider_identity_sha256")
    expected = binding.get("provider_identity_sha256")
    if actual == expected:
        return True
    return (
        isinstance(actual, str)
        and actual in historical_provider_identity_sha256
        and isinstance(expected, str)
        and {**identity, "provider_identity_sha256": expected} == dict(binding)
    )


def _verify_recovery_pair(source_originals: object, slice_originals: object) -> None:
    """Match both retained references to the first slice using their native endpoint keys."""
    if (
        not isinstance(source_originals, dict)
        or not isinstance(slice_originals, dict)
        or len(source_originals) != 2
        or source_originals.keys() != slice_originals.keys()
    ):
        raise DataValidationError("The retained financial pair has different endpoints.")
    egress_ids: set[int] = set()
    for endpoint, source in source_originals.items():
        actual = slice_originals[endpoint]
        if not isinstance(source, dict) or not isinstance(actual, dict):
            raise DataValidationError("Invalid retained financial endpoint.")
        egress = source.get("egress_audit_id")
        if (
            not _valid_digest(source.get("raw_audit_sha256"))
            or type(egress) is not int
            or egress <= 0
            or egress in egress_ids
            or type(source.get("body_size_bytes")) is not int
            or any(
                source.get(key) != actual.get(key)
                for key in ("capture_id", "raw_audit_id", "body_sha256", "body_size_bytes")
            )
            or (
                "raw_audit_sha256" in actual
                and actual["raw_audit_sha256"] != source["raw_audit_sha256"]
            )
            or ("egress_audit_id" in actual and not _count_is(actual["egress_audit_id"], egress))
        ):
            raise DataValidationError("The first financial slice differs from its retained audits.")
        egress_ids.add(egress)


_RUN_KEYS = {
    "run_id",
    "candidate_sha",
    "scope_sha256",
    "owner_event_sha256",
    "checkpoint_revision",
    "failure_reason",
    "physical_requests",
}
_COMPLETED_REASON = "financial_native_batch_scope_complete"
_COMPLETED_RUN_KEYS = (_RUN_KEYS - {"failure_reason"}) | {
    "terminal_reason",
    "evidence_ledger_sha256",
}
_PIN_KEYS = {
    "capture_id",
    "raw_audit_id",
    "body_sha256",
    "body_size_bytes",
    "raw_audit_sha256",
    "egress_audit_id",
}


def _previous_inputs(
    inputs: NativeBatchInputs,
    ordinal: int,
    plan_sha: object,
    previous_fields: object,
) -> NativeBatchInputs:
    member = inputs.members[ordinal]
    if (
        not isinstance(plan_sha, str)
        or not _valid_digest(plan_sha)
        or not isinstance(previous_fields, dict)
        or not member.fields.keys() <= previous_fields.keys() <= inputs.required_metrics
    ):
        raise DataValidationError("Invalid prior financial plan or metric selection.")
    try:
        fields = {metric: _field(payload) for metric, payload in previous_fields.items()}
    except ValueError as exc:
        raise DataValidationError("Invalid prior issuer disclosure.") from exc
    if (
        len({field.qualification for field in fields.values()}) != len(fields)
        or any(
            fields[key].qualification != member.fields[key].qualification
            or (field.unit, field.comparison) != (fields[key].unit, fields[key].comparison)
            or (
                field.comparison == "printed"
                and field.value.as_tuple().exponent != fields[key].value.as_tuple().exponent
            )
            for key, field in member.fields.items()
        )
        or fields == member.fields
    ):
        raise DataValidationError("Invalid correction to the issuer disclosure contract.")
    old_member = replace(
        member, plan=replace(member.plan, plan_file_sha256=plan_sha), fields=fields
    )
    return replace(
        inputs, members=inputs.members[:ordinal] + (old_member,) + inputs.members[ordinal + 1 :]
    )


def previous_qualification_members(inputs: NativeBatchInputs) -> list[dict[str, object]]:
    """Seal the prior identity graph needed to recompute historical run scopes."""
    return [
        {
            "plan_sha256": member.plan.plan_file_sha256,
            "qualifications": {
                metric: field.qualification for metric, field in member.fields.items()
            },
        }
        for member in inputs.members
    ]


def restore_previous_qualifications(
    inputs: NativeBatchInputs, history: object
) -> NativeBatchInputs:
    """Rebuild the prior inputs when only current qualification identities changed."""
    if history is None:
        return inputs
    if not isinstance(history, list) or len(history) != len(inputs.members):
        raise DataValidationError("Invalid prior qualification history.")
    members = []
    for member, record in zip(inputs.members, history, strict=True):
        if not isinstance(record, dict) or record.keys() != {"plan_sha256", "qualifications"}:
            raise DataValidationError("Invalid prior qualification member.")
        plan_sha = record["plan_sha256"]
        qualifications = record["qualifications"]
        if (
            not _valid_digest(plan_sha)
            or not isinstance(qualifications, dict)
            or qualifications.keys() != member.fields.keys()
            or any(not isinstance(value, str) or not value for value in qualifications.values())
            or len(set(qualifications.values())) != len(qualifications)
        ):
            raise DataValidationError("Invalid prior qualification identity graph.")
        fields = {
            metric: replace(field, qualification=qualifications[metric])
            for metric, field in member.fields.items()
        }
        discovery = replace(
            member.plan.discovery_plan,
            qualification_identities=tuple(sorted(qualifications.values())),
        )
        plan = replace(member.plan, discovery_plan=discovery, plan_file_sha256=plan_sha)
        members.append(replace(member, plan=plan, fields=fields))
    return replace(inputs, members=tuple(members))


def _source_run(source: object, previous: NativeBatchInputs, reason: str, count: int) -> UUID:
    completed = reason == _COMPLETED_REASON
    keys = _COMPLETED_RUN_KEYS if completed else _RUN_KEYS
    if not isinstance(source, dict) or source.keys() != keys:
        raise DataValidationError("Invalid retained financial run record.")
    candidate = source["candidate_sha"]
    revision = source["checkpoint_revision"]
    if (
        not _valid_uuid(source["run_id"])
        or not isinstance(candidate, str)
        or re.fullmatch(r"[0-9a-f]{40}", candidate) is None
        or source["scope_sha256"] != replace(previous, candidate_sha=candidate).scope_sha256()
        or not _valid_digest(source["owner_event_sha256"])
        or type(revision) is not int
        or revision <= 0
        or source["terminal_reason" if completed else "failure_reason"] != reason
        or (completed and not _valid_digest(source["evidence_ledger_sha256"]))
        or not _count_is(source["physical_requests"], count)
    ):
        raise DataValidationError(
            "The retained run differs from its prior scope or terminal evidence."
        )
    return UUID(source["run_id"])


def _verify_prefix_pair(
    pair: object,
    record: Mapping[str, object],
    ordinal: int,
    asset: str,
    source: str,
    egress_ids: set[int],
) -> None:
    if (
        not isinstance(pair, dict)
        or pair.keys() != {"ordinal", "asset_code", "acquisition_run_id", "originals"}
        or not _count_is(pair["ordinal"], ordinal)
        or pair["asset_code"] != asset
        or pair["acquisition_run_id"] != source
    ):
        raise DataValidationError("The retained pair differs from its ordered source.")
    originals = pair["originals"]
    _verify_recovery_pair(originals, record.get("originals"))
    for pin in originals.values():
        if pin.keys() != _PIN_KEYS or pin["egress_audit_id"] in egress_ids:
            raise DataValidationError("Invalid or duplicate retained financial egress evidence.")
        egress_ids.add(pin["egress_audit_id"])


def verify_reviewed_replay(
    receipt: Mapping[str, object],
    inputs: NativeBatchInputs,
    slices: list[object],
) -> None:
    """Bind each retained pair to its acquisition and every new write to the same replay."""
    completed = receipt.get("schema") == "financial.first-ten-isolated-write.v4"
    keys = {"runs", "changed_ordinal", "previous_plan_sha256", "previous_fields", "pairs"}
    if completed:
        keys.add("completed_trial_sha256")
    source = receipt.get("retained_source_set")
    if (
        "retained_source" in receipt
        or not isinstance(source, dict)
        or source.keys() not in (keys, keys | {"previous_members"})
        or (completed and not _valid_digest(source["completed_trial_sha256"]))
    ):
        raise DataValidationError("Invalid retained financial source set.")
    changed, pairs, runs = source["changed_ordinal"], source["pairs"], source["runs"]
    size = len(inputs.members)
    if (
        type(changed) is not int
        or not 1 <= changed < size
        or not isinstance(pairs, list)
        or not isinstance(runs, list)
        or len(runs) not in ((4,) if completed else (2, 3))
        or not _count_is(receipt.get("prior_physical_requests"), 2 * len(pairs))
        or not _count_is(receipt.get("reused_responses"), 2 * len(pairs))
        or not _count_is(receipt.get("physical_requests"), 2 * (size - len(pairs)))
        or not _count_is(receipt.get("cumulative_physical_requests"), 2 * size)
        or not _count_is(receipt.get("securities_written"), size)
    ):
        raise DataValidationError("Invalid reviewed financial replay prefix or request counts.")
    corrected_prefix = changed + 1
    successor = len(runs) >= 3
    if successor:
        if changed != 4 or size != 10 or len(pairs) != (size if completed else 8):
            raise DataValidationError("Invalid retained prefix for the financial successor.")
    elif len(pairs) != corrected_prefix:
        raise DataValidationError("Invalid retained prefix for the reviewed financial replay.")
    historical = replace(
        restore_previous_qualifications(inputs, source.get("previous_members")),
        historical_provider_identity_sha256=(),
    )
    prior = _previous_inputs(
        historical, changed, source["previous_plan_sha256"], source["previous_fields"]
    )
    parent = _source_run(runs[0], prior, "FIN_AVAILABILITY_GOVERNANCE_SOURCE_CHANGED", 2)
    child = _source_run(runs[1], prior, "financial_native_issuer_value_mismatch", 2 * changed)
    reviewed = reviewed_replay_run_id(child)
    acquisitions = [parent] + [child] * changed
    if successor:
        # The third acquisition used the corrected filing. Only its candidate changed.
        third = _source_run(
            runs[2],
            historical,
            "FINANCIAL_E1_WRITE_READBACK_FAILED",
            2 * (8 - corrected_prefix),
        )
        if third != reviewed or runs[2]["candidate_sha"] == inputs.candidate_sha:
            raise DataValidationError("Invalid source for the candidate-only financial replay.")
        acquisitions.extend([third] * (8 - corrected_prefix))
        next_writer = reviewed_replay_run_id(third)
        if completed:
            fourth = _source_run(runs[3], historical, _COMPLETED_REASON, 2 * (size - 8))
            if fourth != next_writer or runs[3]["candidate_sha"] in (
                runs[2]["candidate_sha"],
                inputs.candidate_sha,
            ):
                raise DataValidationError("Invalid source for the completed financial replay.")
            acquisitions.extend([fourth] * (size - 8))
            next_writer = reviewed_replay_run_id(fourth)
        writer = str(next_writer)
    else:
        writer = str(reviewed)
    if child != recovery_run_id(parent) or receipt.get("run_id") != writer:
        raise DataValidationError("Invalid reviewed financial replay lineage.")
    egress_ids: set[int] = set()
    for ordinal, (member, record) in enumerate(zip(inputs.members, slices, strict=True)):
        retained = ordinal < len(pairs)
        acquisition = str(acquisitions[ordinal]) if retained else writer
        if (
            not isinstance(record, dict)
            or record.get("acquisition_run_id") != acquisition
            or record.get("writer_run_id") != writer
            or not _count_is(record.get("new_physical_requests"), 0 if retained else 2)
        ):
            raise DataValidationError("Invalid reviewed financial slice acquisition or writer.")
        if retained:
            _verify_prefix_pair(
                pairs[ordinal], record, ordinal, member.item.asset_code, acquisition, egress_ids
            )
            if completed and record.get("originals") != pairs[ordinal]["originals"]:
                raise DataValidationError("The completed replay must bind all six original pins.")
