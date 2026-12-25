"""Strict input contracts for staff-only exact evidence reads."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers

from apps.research.application.evidence_definition_workflow import is_catalog_version
from apps.research.domain.evidence_contracts import ClaimKind, DependencyFlag, MethodKind
from apps.research.interface.serializers import StrictFieldsSerializer


class EvidenceIdentityField(serializers.CharField):
    """Validate one bounded Domain identity token without narrowing punctuation."""

    def __init__(self) -> None:
        super().__init__(min_length=1, max_length=192, trim_whitespace=False)

    def to_internal_value(self, data: object) -> str:
        """Reject blank or whitespace-bearing identities."""

        if not isinstance(data, str):
            raise serializers.ValidationError("A string identity token is required.")
        value = super().to_internal_value(data)
        if not value.strip() or any(character.isspace() for character in value):
            raise serializers.ValidationError("A non-blank token without whitespace is required.")
        return value


class SubmitDefinitionSerializer(StrictFieldsSerializer):
    """Accept research semantics only, never permission levels or identity bindings."""

    operator_id = EvidenceIdentityField()
    operator_version = EvidenceIdentityField()
    research_family = EvidenceIdentityField()
    output_artifact_type = EvidenceIdentityField()
    claim_kind = serializers.ChoiceField(choices=[v.value for v in ClaimKind])
    method_kind = serializers.ChoiceField(choices=[v.value for v in MethodKind])
    required_input_roles = serializers.ListField(child=EvidenceIdentityField(), max_length=192)
    dependency_flags = serializers.ListField(
        child=serializers.ChoiceField(choices=[v.value for v in DependencyFlag]),
        max_length=len(DependencyFlag),
    )
    requires_track_record = serializers.BooleanField()
    owner_registration_only = serializers.BooleanField(
        required=False,
        help_text="Explicitly request registration only under a current server exception. Never approvable.",
    )
    valid_until = serializers.DateTimeField(
        required=False,
        help_text="Omit for v1- followed by 64 lowercase hex digits. Required for other versions.",
    )

    def validate(self, attrs: dict[str, object]) -> dict[str, object]:
        """Reject path confusion, duplicates, naive cutoffs and boolean coercion."""
        for key in ("operator_id", "operator_version"):
            value = str(attrs[key])
            if value in (".", "..") or any(ch in value for ch in "/\\?#%"):
                raise serializers.ValidationError({key: "A path-safe identity is required."})
        for key in ("required_input_roles", "dependency_flags"):
            values = attrs[key]
            if not isinstance(values, list) or len(values) != len(set(values)):
                raise serializers.ValidationError({key: "Duplicate entries are not allowed."})
        for field in ("requires_track_record", "owner_registration_only"):
            if field in self.initial_data and type(self.initial_data[field]) is not bool:
                raise serializers.ValidationError({field: "A JSON boolean is required."})
        if is_catalog_version(str(attrs["operator_version"])):
            if "valid_until" in self.initial_data:
                raise serializers.ValidationError({"valid_until": "Expiry is server-managed."})
            return attrs
        if attrs.get("owner_registration_only"):
            raise serializers.ValidationError(
                {"owner_registration_only": "A catalog version is required."}
            )
        raw = self.initial_data.get("valid_until")
        expiry = parse_datetime(raw) if isinstance(raw, str) else None
        if expiry is None or timezone.is_naive(expiry) or expiry <= timezone.now():
            raise serializers.ValidationError(
                {"valid_until": "A future timestamp with timezone is required."}
            )
        return attrs


class ReviewDefinitionSerializer(StrictFieldsSerializer):
    """Select the submitted Risk subject, never an asserted definition."""

    subject_id = EvidenceIdentityField()
    subject_version = EvidenceIdentityField()


class OperatorGrantSerializer(StrictFieldsSerializer):
    """Require the activation receipt that the Owner intends to authorize."""

    operator_id = EvidenceIdentityField()
    operator_version = EvidenceIdentityField()
    activation_hash = serializers.RegexField(regex=r"^[0-9a-f]{64}\Z")


class OperatorRevocationSerializer(OperatorGrantSerializer):
    """Require the exact grant being revoked."""

    grant_hash = serializers.RegexField(regex=r"^[0-9a-f]{64}\Z")


class ExactEvidenceReadSerializer(StrictFieldsSerializer):
    """Require a lowercase content hash and timezone-aware PIT cutoff."""

    expected_content_hash = serializers.RegexField(regex=r"^[0-9a-f]{64}$")
    as_of = serializers.DateTimeField()

    def validate_as_of(self, value: datetime) -> datetime:
        """Reject naive timestamps even if a custom DRF parser produced one."""

        if timezone.is_naive(value):
            raise serializers.ValidationError("A timezone-aware timestamp is required.")
        if value > timezone.now():
            raise serializers.ValidationError("A future PIT cutoff is not permitted.")
        return value


VALUATION_VIEW = "valuation_percentile_history"


class OperatorSpecExactReadSerializer(ExactEvidenceReadSerializer):
    """Validate one exact Operator Spec identity and PIT selector."""

    operator_id = EvidenceIdentityField()
    operator_version = EvidenceIdentityField()
    view = serializers.ChoiceField(choices=[VALUATION_VIEW], required=False)

    def validate_as_of(self, value: datetime) -> datetime:
        """Require an explicit offset for the opt-in view before DRF timezone coercion."""
        if "view" in self.initial_data:
            raw = self.initial_data.get("as_of")
            parsed = parse_datetime(raw) if isinstance(raw, str) else None
            if parsed is None or timezone.is_naive(parsed):
                raise serializers.ValidationError("A timezone-aware timestamp is required.")
        return super().validate_as_of(value)


class ValuationDisplayPointSerializer(StrictFieldsSerializer):
    """One independently verified daily observation, in percent."""

    trade_date = serializers.DateField()
    pe_percentile = serializers.FloatField(min_value=0, max_value=100, allow_null=True)
    pb_percentile = serializers.FloatField(min_value=0, max_value=100)
    composite_percentile = serializers.FloatField(min_value=0, max_value=100)
    composite_method = serializers.CharField()
    pe_basis = serializers.CharField()
    observed_at = serializers.DateTimeField()
    available_at = serializers.DateTimeField()
    revision_number = serializers.IntegerField()
    raw_payload_hash = serializers.CharField()


class HistoricalValuationDisplaySerializer(StrictFieldsSerializer):
    """Optional display under the server-selected fact cutoff, never for decisions."""

    asset_code = serializers.CharField()
    as_of = serializers.DateTimeField()
    data_through = serializers.DateField()
    expires_at = serializers.DateTimeField()
    contract_version = serializers.CharField()
    config_version = serializers.IntegerField()
    unit = serializers.CharField(help_text="percent")
    display_only = serializers.BooleanField()
    must_not_execute = serializers.BooleanField()
    must_not_use_for_decision = serializers.BooleanField()
    points = ValuationDisplayPointSerializer(many=True)

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        """Expose the verified source without shadowing the DRF field binding."""
        fields = super().get_fields()
        fields["source"] = serializers.CharField()
        return fields


class OperatorSpecDetailResponseSerializer(StrictFieldsSerializer):
    """Canonical definition with an optional session-only display representation."""

    operator_id = serializers.CharField()
    operator_version = serializers.CharField()
    research_family = serializers.CharField()
    output_artifact_type = serializers.CharField()
    claim_kind = serializers.CharField()
    method_kind = serializers.CharField()
    required_input_roles = serializers.ListField(child=serializers.CharField())
    dependency_flags = serializers.ListField(child=serializers.CharField())
    maximum_permission = serializers.CharField()
    requires_track_record = serializers.BooleanField()
    activated_at = serializers.DateTimeField()
    valid_until = serializers.DateTimeField()
    content_hash = serializers.CharField()
    valuation_percentile_history = HistoricalValuationDisplaySerializer(required=False)


class TrackRecordExactReadSerializer(ExactEvidenceReadSerializer):
    """Validate one exact Track Record identity and PIT selector."""

    snapshot_id = EvidenceIdentityField()
    snapshot_version = EvidenceIdentityField()


class EnvelopeExactReadSerializer(ExactEvidenceReadSerializer):
    """Validate one owner-qualified output Envelope identity and PIT selector."""

    output_owner = EvidenceIdentityField()
    output_artifact_type = EvidenceIdentityField()
    output_artifact_id = EvidenceIdentityField()
    output_artifact_version = EvidenceIdentityField()


class ActivateOperatorSpecSerializer(StrictFieldsSerializer):
    """Accept only exact definition and approval identities for activation."""

    operator_id = EvidenceIdentityField()
    operator_version = EvidenceIdentityField()
    approval_id = EvidenceIdentityField()
    approval_version = EvidenceIdentityField()


__all__ = [
    "ActivateOperatorSpecSerializer",
    "EnvelopeExactReadSerializer",
    "ExactEvidenceReadSerializer",
    "EvidenceIdentityField",
    "OperatorSpecExactReadSerializer",
    "TrackRecordExactReadSerializer",
]
