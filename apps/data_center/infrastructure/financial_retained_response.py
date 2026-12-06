"""Read the audited original used by both financial recovery entry points."""

from __future__ import annotations

import json
from urllib.parse import urlsplit
from uuid import UUID

from apps.data_center.application.financial_e1_capture_use_case import FinancialE1RetainedResponse
from apps.data_center.application.financial_response_artifact import (
    FinancialResponseArtifactRetention,
)
from apps.data_center.domain.financial_e1_capture_contract import FinancialE1EndpointRequest
from apps.data_center.infrastructure.egress_models import EgressRequestAuditModel
from apps.data_center.infrastructure.financial_response_artifact_repository import (
    reference_from_audit,
)
from apps.data_center.infrastructure.financial_response_body_store import FinancialResponseBodyStore
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository


def read_retained_financial_response(
    request: FinancialE1EndpointRequest,
    capture: UUID,
    audit_hash: str,
    provider_id: int,
    store: FinancialResponseBodyStore,
) -> FinancialE1RetainedResponse:
    """Reopen one exact original, verifying its recorded successful physical request."""
    audits = RawAuditRepository().list_by_artifact_capture_id(capture)
    if len(audits) != 1 or audits[0].content_hash != audit_hash:
        raise ValueError("The independently pinned raw audit is absent or ambiguous.")
    audit = audits[0]
    reference = reference_from_audit(audit)
    if reference.capture_id != capture:
        raise ValueError("The retained capture identity differs from the pin.")
    attempts = list(
        EgressRequestAuditModel.objects.filter(request_id=capture).values(
            "provider_id", "dataset_key", "attempt", "outcome", "target_host", "rule_id"
        )
    )
    host = urlsplit(
        request.endpoint if "://" in request.endpoint else "https://" + request.endpoint
    ).hostname
    if len(attempts) != 1:
        raise ValueError("Expected exactly one original egress attempt.")
    attempt = attempts[0]
    if (
        attempt["provider_id"] != provider_id
        or attempt["dataset_key"] != request.dataset_key
        or attempt["attempt"] != 1
        or attempt["outcome"] != "success"
        or attempt["rule_id"] is None
        or attempt["target_host"] != host
    ):
        raise ValueError("Original egress audit differs from the approved endpoint.")
    raw = store.read(reference)
    return FinancialE1RetainedResponse(
        request,
        FinancialResponseArtifactRetention(reference, audit),
        raw,
        provider_id,
        json.loads(raw),
        attempt["attempt"],
    )
