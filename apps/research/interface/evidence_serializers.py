"""Strict input contracts for staff-only exact evidence reads."""

from __future__ import annotations

from datetime import datetime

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


class OperatorSpecExactReadSerializer(ExactEvidenceReadSerializer):
    """Validate one exact Operator Spec identity and PIT selector."""

    operator_id = EvidenceIdentityField()
    operator_version = EvidenceIdentityField()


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
