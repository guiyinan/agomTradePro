"""Read externally pinned financial batch inputs and reconcile native values to issuer disclosures."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from django.utils import timezone

from apps.data_center.application.financial_capacity_models import (
    FinancialPublicationSlice,
    _manifest_sha256,
)
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.financial_e1_execution_plan import FinancialE1PinnedExecutionPlan
from apps.data_center.domain.financial_numeric_source_qualification import (
    FinancialNumericSourceQualification,
)
from apps.data_center.domain.publication_lanes import FINANCIAL_BATCH_SECURITIES
from apps.data_center.infrastructure.financial_e1_execution_plan_file import (
    load_pinned_financial_e1_plan,
)
from core.exceptions import DataValidationError
from core.integration.config_center_runtime import (
    RuntimeConfigDefinitionSpec,
    get_active_runtime_snapshot_evidence,
)

_NAMESPACE = "data_center.financial_native_batch"
_PATH = f"{_NAMESPACE}.path"
_SHA = f"{_NAMESPACE}.sha256"


def native_batch_definitions() -> tuple[RuntimeConfigDefinitionSpec, ...]:
    """Register the jointly activated mounted index and external content digest."""
    return tuple(
        RuntimeConfigDefinitionSpec(
            key=key,
            namespace=_NAMESPACE,
            owner_app="data_center",
            value_type="string",
            criticality="critical",
            description=description,
        )
        for key, description in (
            (_PATH, "Absolute mounted path of the approved native financial batch index."),
            (_SHA, "SHA-256 of the reviewed native financial batch index."),
        )
    )


def current_native_batch_pin() -> tuple[Path, str]:
    """Resolve both scalar settings from the same active production profile."""
    active = get_active_runtime_snapshot_evidence(
        environment="production", definition_keys=(_PATH, _SHA), as_of=timezone.now()
    )
    if active is None:
        raise DataValidationError(
            "The approved native financial batch inputs are unavailable.",
            code="financial_native_batch_input_unavailable",
        )
    values = active.snapshot.resolved_values
    path = Path(_text(values.get(_PATH)))
    if not path.is_absolute():
        raise ValueError("A native financial batch requires an absolute mounted index path.")
    return path, _digest(values.get(_SHA))


@dataclass(frozen=True, slots=True)
class IssuerFieldValue:
    """One issuer-disclosed value in the reviewed canonical unit and printed precision."""

    qualification: str
    unit: str
    value: Decimal
    comparison: Literal["exact", "printed"]

    def agrees(self, fact: FinancialFact) -> bool:
        """Compare exact amounts or round the native value only to the disclosed precision."""
        return self.agrees_with_value(fact.value, fact.unit)

    def agrees_with_value(self, value: object, unit: str) -> bool:
        """Apply the same issuer precision to a forecast or a separately reopened value."""
        if unit != self.unit or type(value) is not Decimal or not value.is_finite():
            return False
        if self.comparison == "exact":
            return value == self.value
        with localcontext() as context:
            context.prec = max(len(value.as_tuple().digits), len(self.value.as_tuple().digits)) + 2
            try:
                return value.quantize(self.value, rounding=ROUND_HALF_UP) == self.value
            except InvalidOperation:
                return False


@dataclass(frozen=True, slots=True)
class NativeBatchMember:
    """One frozen asset, with its external plan pin and finite issuer field selection."""

    item: FinancialPublicationSlice
    plan: FinancialE1PinnedExecutionPlan
    issuer_sha256: str
    fields: Mapping[str, IssuerFieldValue]

    def check_qualifications(
        self, qualifications: tuple[FinancialNumericSourceQualification, ...]
    ) -> None:
        """Verify the field-to-contract mapping and the approved originating issuer filing."""
        if (
            len(qualifications) != len(self.fields)
            or {q.contract.metric_code for q in qualifications} != self.fields.keys()
        ):
            raise DataValidationError(
                "The current qualified fields differ from the pinned selection.",
                code="financial_native_batch_field_drift",
            )
        for qualification in qualifications:
            field = self.fields[qualification.contract.metric_code]
            if (
                field.qualification != qualification.identity
                or field.unit != qualification.contract.canonical_unit
                or self.issuer_sha256 not in qualification.source_applicability.split()
            ):
                raise DataValidationError(
                    "The numeric qualification differs from the reviewed issuer or field.",
                    code="financial_native_issuer_binding_mismatch",
                )

    def check_facts(self, facts: tuple[FinancialFact, ...]) -> None:
        """Reject an extra, missing or numerically different qualified field before writing."""
        selected = {fact.metric_code: fact for fact in facts}
        if (
            len(selected) != len(facts)
            or selected.keys() != self.fields.keys()
            or any(
                fact.asset_code != self.item.asset_code
                or fact.period_end != self.plan.discovery_plan.period_end
                or not self.fields[metric].agrees(fact)
                for metric, fact in selected.items()
            )
        ):
            raise DataValidationError(
                "The native financial forecast differs from the issuer disclosure.",
                code="financial_native_issuer_value_mismatch",
            )


@dataclass(frozen=True, slots=True)
class NativeBatchInputs:
    """Reviewed plan for one candidate, one production import and one batch of new keys."""

    sha256: str
    workflow_id: str
    candidate_sha: str
    scope_import_id: str | None
    manifest_sha256: str
    operator: str
    required_metrics: frozenset[str]
    members: tuple[NativeBatchMember, ...]
    historical_provider_identity_sha256: tuple[str, ...] = ()

    def scope_sha256(self) -> str:
        """Identify the ten-security publication contract before the import UUID is allocated."""
        if (
            len(self.members) != FINANCIAL_BATCH_SECURITIES
            or len({m.item.asset_code for m in self.members}) != FINANCIAL_BATCH_SECURITIES
            or len({m.plan.discovery_plan.period_end for m in self.members}) != 1
        ):
            raise ValueError(
                "A reviewed financial publication requires ten securities in one report period."
            )
        return self._review_digest("financial.ten-security-publication.v1")

    def capacity_scope_sha256(self) -> str:
        """Pin every selected report period before allocating a full-scope import UUID."""
        items = tuple(member.item for member in self.members)
        if (
            not items
            or items != tuple(sorted(items))
            or len({item.asset_code for item in items}) != len(items)
            or self.historical_provider_identity_sha256
            or self.manifest_sha256 != _manifest_sha256(items)
            or any(
                member.plan.discovery_plan.asset_code != member.item.asset_code
                or member.plan.discovery_plan.period_end > member.item.announcement_date
                for member in self.members
            )
        ):
            raise ValueError("Invalid full-scope native financial plan.")
        return self._review_digest("financial.full-native-plan.v1", include_period=True)

    def _review_digest(self, schema: str, *, include_period: bool = False) -> str:
        content = {
            "schema": schema,
            "workflow_id": self.workflow_id,
            "candidate_sha": self.candidate_sha,
            "manifest_sha256": self.manifest_sha256,
            "operator": self.operator,
            "required_metrics": sorted(self.required_metrics),
            **(
                {
                    "historical_provider_identity_sha256": list(
                        self.historical_provider_identity_sha256
                    )
                }
                if self.historical_provider_identity_sha256
                else {}
            ),
            "members": [
                {
                    "asset_code": m.item.asset_code,
                    **(
                        {"period_end": m.plan.discovery_plan.period_end.isoformat()}
                        if include_period
                        else {}
                    ),
                    "announcement_date": m.item.announcement_date.isoformat(),
                    "issuer_sha256": m.issuer_sha256,
                    "plan_sha256": m.plan.plan_file_sha256,
                    "fields": {
                        metric: [
                            field.qualification,
                            field.unit,
                            str(field.value),
                            field.comparison,
                        ]
                        for metric, field in m.fields.items()
                    },
                }
                for m in self.members
            ],
        }
        encoded = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @classmethod
    def load(
        cls, path: Path, expected_sha256: str, *, allow_pending_import: bool = False
    ) -> NativeBatchInputs:
        """Verify the independently supplied index, issuer bytes and each native plan."""
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != _digest(expected_sha256):
            raise ValueError("The financial batch inputs differ from their external digest.")
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
        data = _shape(
            payload,
            {
                "schema",
                "workflow_id",
                "candidate_sha",
                "scope_import_id",
                "manifest_sha256",
                "operator",
                "required_metrics",
                "slices",
                *(
                    ("historical_provider_identity_sha256",)
                    if isinstance(payload, dict)
                    and "historical_provider_identity_sha256" in payload
                    else ()
                ),
            },
        )
        if data["schema"] != "financial.native-batch.v1":
            raise ValueError("Unknown native financial batch input schema.")
        candidate = _text(data["candidate_sha"])
        if re.fullmatch(r"[0-9a-f]{40}", candidate) is None:
            raise ValueError("A native financial batch requires its full candidate SHA.")
        import_id: str | None = None
        if data["scope_import_id"] is not None or not allow_pending_import:
            import_id = _text(data["scope_import_id"])
            if str(UUID(import_id)) != import_id:
                raise ValueError("A native financial batch requires its canonical S6 import ID.")
        required = data["required_metrics"]
        if not isinstance(required, list) or not required:
            raise ValueError("A native financial batch requires explicit metrics.")
        metrics = frozenset(_text(value) for value in required)
        items = data["slices"]
        if len(metrics) != len(required) or not isinstance(items, list) or not items:
            raise ValueError("The financial metric or slice selection is invalid.")
        members = tuple(_member(item, path.parent, metrics) for item in items)
        historical = data.get("historical_provider_identity_sha256", [])
        if not isinstance(historical, list) or not 0 <= len(historical) <= 4:
            raise ValueError("Historical provider identities must be a bounded list.")
        historical_identities = tuple(_digest(value) for value in historical)
        if len(set(historical_identities)) != len(historical_identities):
            raise ValueError("Historical provider identities must be unique.")
        if (
            len({m.item.asset_code for m in members}) != len(members)
            or len({m.plan.simulated_account_id for m in members}) != 1
        ):
            raise ValueError("A native batch requires unique securities belonging to one account.")
        return cls(
            expected_sha256,
            _text(data["workflow_id"]),
            candidate,
            import_id,
            _digest(data["manifest_sha256"]),
            _text(data["operator"]),
            metrics,
            members,
            historical_identities,
        )


def _member(payload: object, root: Path, required: frozenset[str]) -> NativeBatchMember:
    data = _shape(
        payload,
        {
            "asset_code",
            "announcement_date",
            "plan_file",
            "plan_sha256",
            "issuer_file",
            "issuer_sha256",
            "fields",
        },
    )
    notice_text = _text(data["announcement_date"])
    notice = date.fromisoformat(notice_text)
    if notice.isoformat() != notice_text:
        raise ValueError("The reviewed announcement date must use YYYY-MM-DD.")
    item = FinancialPublicationSlice(_text(data["asset_code"]), notice)
    pinned = load_pinned_financial_e1_plan(
        _local_file(root, data["plan_file"]), expected_sha256=_digest(data["plan_sha256"])
    )
    issuer_hash = _digest(data["issuer_sha256"])
    if pinned.discovery_plan.asset_code != item.asset_code:
        raise ValueError("The native financial plan names a different security.")
    with _local_file(root, data["issuer_file"]).open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != issuer_hash:
            raise ValueError("The retained issuer document differs from the reviewed original.")
    field_data = data["fields"]
    if not isinstance(field_data, dict) or not field_data or not field_data.keys() <= required:
        raise ValueError("Issuer fields must be a nonempty subset of the required metrics.")
    fields = {_text(metric): _field(value) for metric, value in field_data.items()}
    if len(fields) != len(pinned.discovery_plan.qualification_identities) or {
        entry.qualification for entry in fields.values()
    } != set(pinned.discovery_plan.qualification_identities):
        raise ValueError("The issuer fields differ from the plan's finite qualifications.")
    return NativeBatchMember(item, pinned, issuer_hash, MappingProxyType(fields))


def _field(payload: object) -> IssuerFieldValue:
    data = _shape(payload, {"qualification", "unit", "value", "comparison"})
    compare = data["comparison"]
    if compare not in ("exact", "printed"):
        raise ValueError("Unsupported issuer precision comparison.")
    try:
        number = Decimal(_text(data["value"]))
    except InvalidOperation as error:
        raise ValueError("The reviewed financial value is not decimal.") from error
    if not number.is_finite():
        raise ValueError("The issuer value must be a finite decimal.")
    return IssuerFieldValue(
        _text(data["qualification"]),
        _text(data["unit"]),
        number,
        "exact" if compare == "exact" else "printed",
    )


def _local_file(root: Path, name: object) -> Path:
    component = _text(name)
    if "/" in component or "\\" in component or ":" in component or component in (".", ".."):
        raise ValueError("The financial input must be a file in the review directory.")
    path = root / component
    if not path.is_file() or path.resolve(strict=True).parent != root.resolve(strict=True):
        raise ValueError("The reviewed financial input is unavailable in the review directory.")
    return path


def _shape(payload: object, keys: set[str]) -> dict[str, object]:
    if not isinstance(payload, dict) or set(payload) != keys:
        raise ValueError("Unexpected fields in native financial batch inputs.")
    return payload


def _text(value: object) -> str:
    if type(value) is not str or not value or value != value.strip() or len(value) > 300:
        raise ValueError("Native financial input requires bounded nonempty text.")
    return value


def _digest(value: object) -> str:
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("Financial inputs must carry lowercase SHA-256 digests.")
    return value


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate keys in native financial batch inputs.")
    return data
