"""Authenticated staff-only exact reads for canonical Research evidence."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import TypeVar, cast

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.permissions import BasePermission, IsAdminUser, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.research.application.evidence_definition_workflow import SubmitDefinition
from apps.research.application.evidence_operator_spec_lifecycle import (
    EvidenceOperatorSpecConflict,
    EvidenceOperatorSpecCorruption,
    EvidenceOperatorSpecUnavailable,
)
from apps.research.application.evidence_scope_source_v1 import EvidenceScopeSourceV1Corruption
from apps.research.domain.evidence_contracts import (
    ClaimKind,
    DependencyFlag,
    EvidenceEnvelope,
    EvidenceOperatorSpec,
    MethodKind,
    TrackRecordSnapshot,
)
from apps.research.domain.evidence_operator_spec_lifecycle import (
    ActivatedEvidenceOperatorSpec,
)
from apps.research.interface.evidence_serializers import (
    VALUATION_VIEW,
    ActivateOperatorSpecSerializer,
    EnvelopeExactReadSerializer,
    OperatorGrantSerializer,
    OperatorRevocationSerializer,
    OperatorSpecDetailResponseSerializer,
    OperatorSpecExactReadSerializer,
    ReviewDefinitionSerializer,
    SubmitDefinitionSerializer,
    TrackRecordExactReadSerializer,
)
from apps.research.interface.serializers import StrictFieldsSerializer
from core.integration.evidence_definition_workflow import (
    ResearchAuthorRequired,
    Submission,
    activate_operator_spec,
    change_operator_access,
    review_submission,
    submit_definition,
)
from core.integration.evidence_read_runtime import (
    read_owner_scoped_envelope,
    read_owner_scoped_operator_spec,
    read_owner_scoped_track_record,
)
from core.integration.evidence_valuation_display import read_operator_valuation_display


class _StaffExactEvidenceReadView(APIView):
    """Shared deny-by-default policy for canonical evidence detail reads."""

    permission_classes: list[type[BasePermission]] = [IsAuthenticated, IsAdminUser]
    http_method_names: list[str] = ["get", "head", "options"]


class EvidenceDefinitionAction(APIView):
    """Require a CSRF-protected human session for every definition action."""

    authentication_classes = [SessionAuthentication]
    permission_classes: list[type[BasePermission]] = [IsAuthenticated, IsAdminUser]
    parser_classes = [JSONParser]
    http_method_names: list[str] = ["post", "options"]
    serializer_class: type[StrictFieldsSerializer] = SubmitDefinitionSerializer
    action = "submit"

    def post(self, request: Request) -> Response:
        """Translate validated business inputs and return only the signed-in actor's result."""
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            if self.action == "submit":
                result = submit_definition(
                    authenticated_user=request.user,
                    owner_registration_only=v.get("owner_registration_only") is True,
                    command=SubmitDefinition(
                        operator_id=cast(str, v["operator_id"]),
                        operator_version=cast(str, v["operator_version"]),
                        research_family=cast(str, v["research_family"]),
                        output_artifact_type=cast(str, v["output_artifact_type"]),
                        claim_kind=ClaimKind(v["claim_kind"]),
                        method_kind=MethodKind(v["method_kind"]),
                        required_input_roles=tuple(
                            sorted(cast(list[str], v["required_input_roles"]))
                        ),
                        dependency_flags=frozenset(
                            DependencyFlag(item) for item in cast(list[str], v["dependency_flags"])
                        ),
                        requires_track_record=cast(bool, v["requires_track_record"]),
                        valid_until=cast(datetime | None, v.get("valid_until")),
                    ),
                )
                return Response(
                    {"data": _submission_payload(result)}, status=status.HTTP_201_CREATED
                )
            if self.action == "review":
                result = review_submission(
                    authenticated_user=request.user,
                    subject_id=cast(str, v["subject_id"]),
                    subject_version=cast(str, v["subject_version"]),
                )
                return Response({"data": _submission_payload(result)})
            source = change_operator_access(
                authenticated_user=request.user,
                operator_id=cast(str, v["operator_id"]),
                operator_version=cast(str, v["operator_version"]),
                activation_hash=cast(str, v["activation_hash"]),
                revoke_hash=cast(str, v["grant_hash"]) if self.action == "revoke" else None,
            )
            return Response(
                {
                    "data": {
                        "source_id": source.source_id,
                        "source_version": source.source_version,
                        "status": source.status,
                        "content_hash": source.content_hash,
                        "artifact": source.artifact.to_payload(),
                        "recorded_at": _utc_text(source.recorded_at),
                        "valid_until": _utc_text(source.valid_until),
                        "permission": source.permission,
                        "must_not_execute": source.must_not_execute,
                    }
                },
                status=status.HTTP_201_CREATED,
            )
        except ResearchAuthorRequired:
            return _activation_error("operator_spec_author_unavailable", status.HTTP_403_FORBIDDEN)
        except (
            EvidenceOperatorSpecCorruption,
            EvidenceScopeSourceV1Corruption,
        ):
            return _activation_error(
                "operator_spec_integrity_failure", status.HTTP_503_SERVICE_UNAVAILABLE
            )
        except (
            EvidenceOperatorSpecUnavailable,
            EvidenceOperatorSpecConflict,
            TypeError,
            ValueError,
        ):
            return _activation_error("operator_spec_action_unavailable", status.HTTP_409_CONFLICT)


def _submission_payload(value: Submission) -> dict[str, object]:
    subject = value.subject
    return {
        "definition": _operator_payload(value.spec),
        "subject_id": subject.subject_id,
        "subject_version": subject.subject_version,
        "subject_hash": subject.content_hash,
        "definition_hash": subject.definition_hash,
        "requested_by": subject.requested_by.actor_id,
        "requested_at": _utc_text(subject.requested_at),
        "valid_until": _utc_text(subject.valid_until),
    }


class EvidenceDefinitionReviewView(EvidenceDefinitionAction):
    """Inspect a pending definition on the independent review boundary."""

    serializer_class = ReviewDefinitionSerializer
    action = "review"


class EvidenceDefinitionGrantView(EvidenceDefinitionAction):
    """Grant exact read access to the current Owner."""

    serializer_class = OperatorGrantSerializer
    action = "grant"


class EvidenceDefinitionRevokeView(EvidenceDefinitionAction):
    """Revoke one exact currently held grant."""

    serializer_class = OperatorRevocationSerializer
    action = "revoke"


class EvidenceOperatorSpecActivateView(APIView):
    """Activate one provider-owned definition through its exact Risk approval."""

    authentication_classes = [SessionAuthentication]
    permission_classes: list[type[BasePermission]] = [IsAuthenticated, IsAdminUser]
    http_method_names: list[str] = ["post", "options"]

    def post(self, request: Request) -> Response:
        """Validate IDs, invoke the cross-App use case, and format its receipt."""

        serializer = ActivateOperatorSpecSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        try:
            activation = activate_operator_spec(
                authenticated_user=request.user,
                operator_id=cast(str, values["operator_id"]),
                operator_version=cast(str, values["operator_version"]),
                approval_id=cast(str, values["approval_id"]),
                approval_version=cast(str, values["approval_version"]),
                as_of=timezone.now(),
            )
        except EvidenceOperatorSpecCorruption:
            return _activation_error(
                "operator_spec_activation_integrity_failure",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except EvidenceOperatorSpecUnavailable:
            return _activation_error(
                "operator_spec_activation_unavailable",
                status.HTTP_409_CONFLICT,
            )
        except (EvidenceOperatorSpecConflict, TypeError, ValueError):
            return _activation_error(
                "operator_spec_activation_conflict",
                status.HTTP_409_CONFLICT,
            )
        return Response({"data": _activation_payload(activation)}, status=status.HTTP_201_CREATED)


_ViewMethod = TypeVar("_ViewMethod", bound=Callable[..., object])
_detail_schema = cast(Callable[..., Callable[[_ViewMethod], _ViewMethod]], extend_schema)


class EvidenceOperatorSpecDetailView(_StaffExactEvidenceReadView):
    """Read an exact content-addressed Operator Spec at a PIT cutoff."""

    def perform_authentication(self, request: Request) -> None:
        """Reject API credentials before token authentication can record usage."""
        if "view" not in request.query_params:
            super().perform_authentication(request)
            return
        self.headers["Cache-Control"] = "private, no-store"
        if (
            request.method != "GET"
            or "HTTP_AUTHORIZATION" in request.META
            or any(key.startswith("HTTP_X_AGOM_INTERNAL_") for key in request.META)
        ):
            raise PermissionDenied("A staff session is required.")
        super().perform_authentication(request)
        if type(request.successful_authenticator) is not SessionAuthentication:
            raise PermissionDenied("A staff session is required.")

    @_detail_schema(
        parameters=[
            OpenApiParameter("expected_content_hash", str, required=True, pattern="^[0-9a-f]{64}$"),
            OpenApiParameter(
                "as_of",
                datetime,
                required=True,
                description="Definition cutoff, not the historical sample cutoff.",
            ),
            OpenApiParameter(
                "view",
                str,
                enum=[VALUATION_VIEW],
                description="Optional historical display. Current Owner staff session and independent grant required. No API credentials.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=OperatorSpecDetailResponseSerializer,
                description="Exact definition. Only the explicit view includes display-only historical percentages with their own cutoff and expiry.",
            ),
            400: OpenApiResponse(description="Invalid selector."),
            403: OpenApiResponse(description="Staff session required for display."),
            404: OpenApiResponse(description="Exact evidence unavailable."),
        },
    )
    def get(self, request: Request, operator_id: str, operator_version: str) -> Response:
        """Return the requested Operator Spec or a non-enumerating 404."""

        serializer = OperatorSpecExactReadSerializer(
            data=_selector_payload(
                request,
                operator_id=operator_id,
                operator_version=operator_version,
            )
        )
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        spec = read_owner_scoped_operator_spec(
            authenticated_user=request.user,
            operator_id=cast(str, values["operator_id"]),
            operator_version=cast(str, values["operator_version"]),
            expected_content_hash=cast(str, values["expected_content_hash"]),
            as_of=cast(datetime, values["as_of"]),
        )
        if spec is None:
            raise NotFound("Exact evidence was not found at the requested cutoff.")
        payload = _operator_payload(spec)
        if VALUATION_VIEW == values.get("view"):
            result = read_operator_valuation_display(authenticated_user=request.user, spec=spec)
            if (
                result is None
                or read_owner_scoped_operator_spec(
                    authenticated_user=request.user,
                    operator_id=operator_id,
                    operator_version=operator_version,
                    expected_content_hash=cast(str, values["expected_content_hash"]),
                    as_of=cast(datetime, values["as_of"]),
                )
                != spec
                or timezone.now() >= result.expires_at
            ):
                raise NotFound("Exact evidence was not found at the requested cutoff.")
            payload[VALUATION_VIEW] = result.payload
        return Response(payload)


class EvidenceTrackRecordDetailView(_StaffExactEvidenceReadView):
    """Read an exact content-addressed Track Record at a PIT cutoff."""

    def get(self, request: Request, snapshot_id: str, snapshot_version: str) -> Response:
        """Return the requested Track Record or a non-enumerating 404."""

        serializer = TrackRecordExactReadSerializer(
            data=_selector_payload(
                request,
                snapshot_id=snapshot_id,
                snapshot_version=snapshot_version,
            )
        )
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        snapshot = read_owner_scoped_track_record(
            authenticated_user=request.user,
            snapshot_id=cast(str, values["snapshot_id"]),
            snapshot_version=cast(str, values["snapshot_version"]),
            expected_content_hash=cast(str, values["expected_content_hash"]),
            as_of=cast(datetime, values["as_of"]),
        )
        if snapshot is None:
            raise NotFound("Exact evidence was not found at the requested cutoff.")
        return Response(_track_record_payload(snapshot))


class EvidenceEnvelopeDetailView(_StaffExactEvidenceReadView):
    """Read an owner-qualified exact Envelope at a PIT cutoff."""

    def get(
        self,
        request: Request,
        output_owner: str,
        output_artifact_type: str,
        output_artifact_id: str,
        output_artifact_version: str,
    ) -> Response:
        """Return the requested Envelope or a non-enumerating 404."""

        serializer = EnvelopeExactReadSerializer(
            data=_selector_payload(
                request,
                output_owner=output_owner,
                output_artifact_type=output_artifact_type,
                output_artifact_id=output_artifact_id,
                output_artifact_version=output_artifact_version,
            )
        )
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        envelope = read_owner_scoped_envelope(
            authenticated_user=request.user,
            output_owner=cast(str, values["output_owner"]),
            output_artifact_type=cast(str, values["output_artifact_type"]),
            output_artifact_id=cast(str, values["output_artifact_id"]),
            output_artifact_version=cast(str, values["output_artifact_version"]),
            expected_content_hash=cast(str, values["expected_content_hash"]),
            as_of=cast(datetime, values["as_of"]),
        )
        if envelope is None:
            raise NotFound("Exact evidence was not found at the requested cutoff.")
        return Response(_envelope_payload(envelope))


def _activation_error(code: str, http_status: int) -> Response:
    """Return one stable activation error without leaking internal selectors."""

    return Response({"code": code}, status=http_status)


def _activation_payload(activation: ActivatedEvidenceOperatorSpec) -> dict[str, object]:
    """Serialize the exact activated definition and approval graph."""

    spec = activation.operator_spec
    return {
        "operator_id": spec.operator_id,
        "operator_version": spec.operator_version,
        "definition_hash": activation.definition.content_hash,
        "approval_id": activation.approval.approval_id,
        "approval_version": activation.approval.approval_version,
        "approval_hash": activation.approval.content_hash,
        "content_hash": activation.content_hash,
        "recorded_at": _utc_text(activation.recorded_at),
        "valid_until": _utc_text(activation.approval.valid_until),
    }


def _selector_payload(request: Request, **identity: str) -> dict[str, object]:
    """Merge path identity and query selectors while rejecting duplicates."""

    payload: dict[str, object] = dict(identity)
    for key, values in request.query_params.lists():
        if key in payload or len(values) != 1:
            payload[key] = values
        else:
            payload[key] = values[0]
    return payload


def _operator_payload(spec: EvidenceOperatorSpec) -> dict[str, object]:
    """Serialize an Operator Spec without changing canonical value semantics."""

    return {
        "operator_id": spec.operator_id,
        "operator_version": spec.operator_version,
        "research_family": spec.research_family,
        "output_artifact_type": spec.output_artifact_type,
        "claim_kind": spec.claim_kind.value,
        "method_kind": spec.method_kind.value,
        "required_input_roles": list(spec.required_input_roles),
        "dependency_flags": sorted(item.value for item in spec.dependency_flags),
        "maximum_permission": spec.maximum_permission.value,
        "requires_track_record": spec.requires_track_record,
        "activated_at": _utc_text(spec.activated_at),
        "valid_until": _utc_text(spec.valid_until),
        "content_hash": spec.content_hash,
    }


def _track_record_payload(snapshot: TrackRecordSnapshot) -> dict[str, object]:
    """Serialize exact Track Record evidence without decimal precision loss."""

    return {
        "snapshot_id": snapshot.snapshot_id,
        "snapshot_version": snapshot.snapshot_version,
        "artifact": snapshot.artifact.to_payload(),
        "target": snapshot.target,
        "horizon": snapshot.horizon,
        "sample_policy_id": snapshot.sample_policy_id,
        "sample_policy_version": snapshot.sample_policy_version,
        "evaluated_at": _utc_text(snapshot.evaluated_at),
        "valid_until": _utc_text(snapshot.valid_until),
        "eligible": snapshot.eligible,
        "resolved": snapshot.resolved,
        "unresolved": snapshot.unresolved,
        "censored": snapshot.censored,
        "invalidated": snapshot.invalidated,
        "n_eff": str(snapshot.n_eff),
        "coverage": str(snapshot.coverage),
        "market_regimes": list(snapshot.market_regimes),
        "primary_metric_code": snapshot.primary_metric_code,
        "primary_metric_unit": snapshot.primary_metric_unit,
        "metric_direction": (
            snapshot.metric_direction.value if snapshot.metric_direction is not None else None
        ),
        "primary_metric_value": _optional_decimal(snapshot.primary_metric_value),
        "benchmark_metric_value": _optional_decimal(snapshot.benchmark_metric_value),
        "skill_delta": _optional_decimal(snapshot.skill_delta),
        "confidence_interval_low": _optional_decimal(snapshot.confidence_interval_low),
        "confidence_interval_high": _optional_decimal(snapshot.confidence_interval_high),
        "drift_detected": snapshot.drift_detected,
        "promotion_ref": snapshot.promotion_ref.to_payload(),
        "outcome_refs": [item.to_payload() for item in snapshot.outcome_refs],
        "content_hash": snapshot.content_hash,
    }


def _envelope_payload(envelope: EvidenceEnvelope) -> dict[str, object]:
    """Serialize an exact Envelope and its fail-closed compatibility flags."""

    return {
        "output_artifact": envelope.output_artifact.to_payload(),
        "operator_spec_ref": envelope.operator_spec_ref.to_payload(),
        "claim_kind": envelope.claim_kind.value,
        "method_kind": envelope.method_kind.value,
        "research_family": envelope.research_family,
        "governance_state": envelope.governance_state.value,
        "permission": envelope.permission.value,
        "lineage": [item.to_payload() for item in envelope.lineage],
        "dependency_flags": sorted(item.value for item in envelope.dependency_flags),
        "track_record_ref": (
            envelope.track_record_ref.to_payload()
            if envelope.track_record_ref is not None
            else None
        ),
        "blockers": [item.value for item in envelope.blockers],
        "evaluated_at": _utc_text(envelope.evaluated_at),
        "valid_until": _utc_text(envelope.valid_until),
        "content_hash": envelope.content_hash,
        "must_not_use_for_decision": envelope.must_not_use_for_decision,
        "must_not_execute": envelope.must_not_execute,
    }


def _optional_decimal(value: Decimal | None) -> str | None:
    """Preserve an optional canonical Decimal as text at the HTTP boundary."""

    return None if value is None else str(value)


def _utc_text(value: datetime) -> str:
    """Return one stable UTC timestamp without replacing source time."""

    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


__all__ = [
    "EvidenceEnvelopeDetailView",
    "EvidenceOperatorSpecActivateView",
    "EvidenceOperatorSpecDetailView",
    "EvidenceTrackRecordDetailView",
]
