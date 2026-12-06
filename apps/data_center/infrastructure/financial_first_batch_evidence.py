"""Verify the isolated ten-security write and bind each disclosed value to its own endpoint."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from apps.data_center.application.financial_capacity_models import (
    FIRST_BATCH_WORKFLOW as FIRST_BATCH_WORKFLOW,
)
from apps.data_center.application.financial_capacity_models import (
    _manifest_sha256,
    recovery_run_id,
)
from apps.data_center.domain.publication_lanes import FINANCIAL_BATCH_SECURITIES
from apps.data_center.infrastructure.financial_native_batch_inputs import (
    NativeBatchInputs,
    NativeBatchMember,
)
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


def first_batch_scope(inputs: NativeBatchInputs) -> str:
    """Permit one database workflow, with the exact ordered ten, in both environments."""
    members = tuple(m.item for m in inputs.members)
    digest = inputs.scope_sha256()
    if (
        inputs.workflow_id != FIRST_BATCH_WORKFLOW
        or inputs.scope_import_id is not None
        or members != tuple(sorted(members))
        or len(members) != FINANCIAL_BATCH_SECURITIES
        or _manifest_sha256(members) != inputs.manifest_sha256
    ):
        raise DataValidationError(
            "The first financial batch differs from its ten-security manifest."
        )
    return digest


def _field_text(row: Mapping[str, object], name: str) -> str:
    value = row.get(name)
    if type(value) is not str or not value or value.strip() != value:
        raise DataValidationError(f"The financial readback is missing its {name}.")
    return value


def verify_trial_fields(
    member: NativeBatchMember,
    fields: object,
    endpoints: Mapping[str, tuple[str, str, str]],
) -> list[dict[str, str]]:
    """Reconcile each durable native field, retaining the endpoint's own notice and unit."""
    if not isinstance(fields, list) or len(fields) != len(member.fields):
        raise DataValidationError("The isolated write has a different number of financial fields.")
    plan = member.plan.discovery_plan
    result: dict[str, dict[str, str]] = {}
    for row in fields:
        if not isinstance(row, dict):
            raise DataValidationError("Invalid isolated financial readback row.")
        field = {
            name: _field_text(row, name)
            for name in (
                "asset_code",
                "metric_code",
                "period_end",
                "notice_date",
                "available_at",
                "native_row_id",
                "source_field",
                "source_unit",
                "source_value",
                "canonical_unit",
                "canonical_value",
                "endpoint",
                "qualification",
                "capture_id",
                "raw_audit_id",
                "raw_sha256",
            )
        }
        metric = field["metric_code"]
        issuer = member.fields.get(metric)
        try:
            canonical = Decimal(field["canonical_value"])
            raw = Decimal(field["source_value"])
            available = datetime.fromisoformat(field["available_at"])
            notice = date.fromisoformat(field["notice_date"])
        except (InvalidOperation, ValueError) as exc:
            raise DataValidationError(
                "Invalid source number or time in isolated financial readback."
            ) from exc
        if (
            issuer is None
            or metric in result
            or field["asset_code"] != member.item.asset_code
            or field["period_end"] != plan.period_end.isoformat()
            or field["qualification"] != issuer.qualification
            or not raw.is_finite()
            or not issuer.agrees_with_value(canonical, field["canonical_unit"])
            or available.tzinfo is None
            or available.utcoffset() is None
            or notice < plan.period_end
            or available.date() < notice
            or (
                field["endpoint"] == plan.main_request.endpoint
                and notice != member.item.announcement_date
            )
            or endpoints.get(field["endpoint"])
            != (field["capture_id"], field["raw_audit_id"], field["raw_sha256"])
            or type(row.get("fact_pk")) is not int
            or row["fact_pk"] <= 0
        ):
            raise DataValidationError(
                "An isolated financial field differs from its filing, original or audit."
            )
        result[metric] = field
    return [result[metric] for metric in sorted(result)]


def trial_comparison(field: Mapping[str, str]) -> dict[str, str]:
    """Compare the business values of two runs independently of their new capture identities."""
    return {
        name: value
        for name, value in field.items()
        if name not in {"capture_id", "raw_audit_id", "raw_sha256"}
    }


_RECOVERY_COUNTS = ("prior_physical_requests", "reused_responses", "cumulative_physical_requests")


def _count_is(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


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


def _verify_recovery(
    receipt: Mapping[str, object], inputs: NativeBatchInputs, slices: list[object]
) -> None:
    """Bind the child write to a single failed parent and account for each physical send once."""
    source = receipt.get("retained_source")
    if not isinstance(source, dict):
        raise DataValidationError("Missing retained financial source.")
    parent = _field_text(source, "run_id")
    candidate = _field_text(source, "candidate_sha")
    revision = source.get("checkpoint_revision")
    total = 2 * len(inputs.members)
    if (
        not _valid_uuid(parent)
        or receipt["run_id"] != str(recovery_run_id(UUID(parent)))
        or re.fullmatch(r"[0-9a-f]{40}", candidate) is None
        or source.get("scope_sha256") != replace(inputs, candidate_sha=candidate).scope_sha256()
        or not _valid_digest(source.get("owner_event_sha256"))
        or type(revision) is not int
        or revision <= 0
        or source.get("failure_reason") != "FIN_AVAILABILITY_GOVERNANCE_SOURCE_CHANGED"
        or not _count_is(source.get("ordinal"), 0)
        or source.get("asset_code") != inputs.members[0].item.asset_code
        or not _count_is(receipt.get("prior_physical_requests"), 2)
        or not _count_is(receipt.get("reused_responses"), 2)
        or not _count_is(receipt.get("cumulative_physical_requests"), total)
        or not _count_is(receipt.get("physical_requests"), total - 2)
        or not _count_is(receipt.get("securities_written"), len(inputs.members))
    ):
        raise DataValidationError(
            "The retained financial source or physical request counts differ."
        )
    for ordinal, record in enumerate(slices):
        if (
            not isinstance(record, dict)
            or record.get("acquisition_run_id") != (parent if ordinal == 0 else receipt["run_id"])
            or not _count_is(record.get("new_physical_requests"), 0 if ordinal == 0 else 2)
        ):
            raise DataValidationError("The financial slice has a different acquisition history.")
        if ordinal == 0:
            _verify_recovery_pair(source.get("originals"), record.get("originals"))


def verify_trial(
    receipt: Mapping[str, object],
    *,
    inputs: NativeBatchInputs,
    binding: Mapping[str, object],
) -> tuple[tuple[dict[str, str], ...], ...]:
    """Reject synthetic totals, missing members, reused receipts or a different finance contract."""
    slices = receipt.get("slices")
    identity = receipt.get("binding")
    recovery = receipt.get("schema") == "financial.first-ten-isolated-write.v2"
    if (
        (not recovery and receipt.get("schema") != "financial.first-ten-isolated-write.v1")
        or receipt.get("scope_sha256") != first_batch_scope(inputs)
        or not isinstance(identity, dict)
        or identity.get("environment") != "isolated"
        or not _valid_digest(identity.get("isolation_attestation_sha256"))
        or not _valid_digest(receipt.get("owner_event_sha256"))
        or not _valid_digest(receipt.get("evidence_ledger_sha256"))
        or {**identity, "environment": "production", "isolation_attestation_sha256": ""}
        != dict(binding)
        or not isinstance(slices, list)
        or len(slices) != len(inputs.members)
        or receipt.get("securities_written") != len(inputs.members)
        or not _valid_uuid(receipt.get("run_id"))
    ):
        raise DataValidationError(
            "The isolated financial trial does not bind this exact production batch."
        )
    if recovery:
        if identity.get("candidate_sha") != inputs.candidate_sha:
            raise DataValidationError("The recovery trial differs from the approved candidate.")
        _verify_recovery(receipt, inputs, slices)
    elif (
        receipt.get("physical_requests") != 2 * len(inputs.members)
        or any(key in receipt for key in ("retained_source", *_RECOVERY_COUNTS))
        or any(
            isinstance(row, dict)
            and ("acquisition_run_id" in row or "new_physical_requests" in row)
            for row in slices
        )
    ):
        raise DataValidationError(
            "Invalid physical request history for the original financial trial."
        )
    captures: set[str] = set()
    audits: set[str] = set()
    fact_pks: set[int] = set()
    result: list[tuple[dict[str, str], ...]] = []
    for member, record in zip(inputs.members, slices, strict=True):
        if (
            not isinstance(record, dict)
            or record.get("asset_code") != member.item.asset_code
            or record.get("plan_sha256") != member.plan.plan_file_sha256
            or not _valid_digest(record.get("forecast_sha256"))
            or record.get("missing_metrics")
            != sorted(inputs.required_metrics - member.fields.keys())
        ):
            raise DataValidationError(
                "The isolated financial trial changed a plan or its disclosed gaps."
            )
        originals = record.get("originals")
        plan = member.plan.discovery_plan
        if not isinstance(originals, dict) or set(originals) != {
            plan.main_request.endpoint,
            plan.balance_request.endpoint,
        }:
            raise DataValidationError("The isolated financial trial needs both native originals.")
        endpoints: dict[str, tuple[str, str, str]] = {}
        for endpoint, original in originals.items():
            if not isinstance(original, dict):
                raise DataValidationError("Missing isolated financial endpoint evidence.")
            capture = _field_text(original, "capture_id")
            audit = _field_text(original, "raw_audit_id")
            digest = _field_text(original, "body_sha256")
            size = original.get("body_size_bytes")
            if (
                not _valid_uuid(capture)
                or capture in captures
                or audit in audits
                or not _valid_digest(digest)
                or type(size) is not int
                or size <= 0
            ):
                raise DataValidationError(
                    "An isolated financial endpoint evidence identity is invalid."
                )
            captures.add(capture)
            audits.add(audit)
            endpoints[endpoint] = (capture, audit, digest)
        fields = record.get("fields")
        result.append(tuple(verify_trial_fields(member, fields, endpoints)))
        assert isinstance(fields, list)
        pks = {field["fact_pk"] for field in fields}
        if len(pks) != len(fields) or fact_pks & pks:
            raise DataValidationError("The financial trial reuses one fact for multiple fields.")
        fact_pks.update(pks)
    return tuple(result)
