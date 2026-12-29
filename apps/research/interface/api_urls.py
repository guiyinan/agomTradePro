from django.urls import path

from .api_views import ExperimentListCreateView, PromotionEvaluationView, TrialListCreateView
from .etf_activity_api import EtfActivityView
from .evidence_api_views import (
    EvidenceDefinitionAction,
    EvidenceDefinitionGrantView,
    EvidenceDefinitionReviewView,
    EvidenceDefinitionRevokeView,
    EvidenceEnvelopeDetailView,
    EvidenceOperatorSpecActivateView,
    EvidenceOperatorSpecDetailView,
    EvidenceTrackRecordDetailView,
)

app_name = "research"

urlpatterns = [
    path("etf-activity/", EtfActivityView.as_view(), name="etf-activity"),
    path(
        "evidence/operator-specs/",
        EvidenceDefinitionAction.as_view(),
        name="evidence-operator-spec-submit",
    ),
    path(
        "evidence/operator-spec-reviews/",
        EvidenceDefinitionReviewView.as_view(),
        name="evidence-operator-spec-review",
    ),
    path(
        "evidence/operator-spec-grants/",
        EvidenceDefinitionGrantView.as_view(),
        name="evidence-operator-spec-grant",
    ),
    path(
        "evidence/operator-spec-revocations/",
        EvidenceDefinitionRevokeView.as_view(),
        name="evidence-operator-spec-revoke",
    ),
    path("experiments/", ExperimentListCreateView.as_view(), name="experiment-list"),
    path("trials/", TrialListCreateView.as_view(), name="trial-list"),
    path("trials/<str:trial_id>/promotion/", PromotionEvaluationView.as_view(), name="promotion"),
    path(
        "evidence/operator-spec-activations/",
        EvidenceOperatorSpecActivateView.as_view(),
        name="evidence-operator-spec-activate",
    ),
    path(
        "evidence/operator-specs/<str:operator_id>/versions/<str:operator_version>/",
        EvidenceOperatorSpecDetailView.as_view(),
        name="evidence-operator-spec-detail",
    ),
    path(
        "evidence/track-records/<str:snapshot_id>/versions/<str:snapshot_version>/",
        EvidenceTrackRecordDetailView.as_view(),
        name="evidence-track-record-detail",
    ),
    path(
        "evidence/envelopes/<str:output_owner>/<str:output_artifact_type>/"
        "<str:output_artifact_id>/versions/<str:output_artifact_version>/",
        EvidenceEnvelopeDetailView.as_view(),
        name="evidence-envelope-detail",
    ),
]
