"""Qualification of persisted financial publication references."""

from __future__ import annotations

from dataclasses import replace

from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose,
)
from apps.data_center.application.financial_numeric_verification import (
    FinancialNumericEvidenceVerifier,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactEvidenceVerifier,
    FinancialV3FactVerificationRequest,
)
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY
from apps.data_center.infrastructure.models import FinancialFactModel

from .financial_fact_hydration import financial_fact_from_model
from .financial_fact_publication_helpers import (
    _financial_publication_reference_impl,
)
from .financial_fact_write_guard import (
    FinancialFactProvenanceConflictError,
    FinancialSourceTimeEvidenceVerifier,
)
from .publication_fact_evidence import (
    financial_v3_body_scope,
    publication_fact_reference_for_dataset,
)


def _financial_publication_reference(
    row: FinancialFactModel,
    require_verified_source_evidence: bool = False,
    source_time_evidence_verifier: FinancialSourceTimeEvidenceVerifier | None = None,
    numeric_evidence_verifier: FinancialNumericEvidenceVerifier | None = None,
    v3_evidence_verifier: FinancialV3FactEvidenceVerifier | None = None,
    v3_verification_request: FinancialV3FactVerificationRequest | None = None,
) -> PublicationFactReference:
    """Convert one evidence-safe financial row to a publication reference."""
    fact = financial_fact_from_model(row) if isinstance(row.decision_evidence, dict) else None
    if (
        fact is not None
        and fact.decision_evidence is not None
        and fact.decision_evidence.source_time_witness_v3 is not None
    ):
        # A verified native day may be inspected by the separately scoped
        # batch contract. It must never supply published_at to current.
        if (
            v3_evidence_verifier is None
            or type(v3_verification_request) is not FinancialV3FactVerificationRequest
            or v3_verification_request.purpose
            is not FinancialNumericVerificationPurpose.CURRENT_PUBLICATION
            or v3_evidence_verifier.verify(fact, v3_verification_request) is not True
        ):
            raise FinancialFactProvenanceConflictError(
                "v3 financial publication requires current exact-body and temporal verification"
            )
        try:
            scope = financial_v3_body_scope(row, fact.decision_evidence)
        except ValueError as exc:
            raise FinancialFactProvenanceConflictError(str(exc)) from exc
        reference = publication_fact_reference_for_dataset(
            row, dataset_key=FINANCIAL_FACT_DATASET_KEY
        )
        if reference.source_published_at is not None:
            raise FinancialFactProvenanceConflictError(
                "v3 date-only evidence cannot supply published_at"
            )
        return replace(reference, raw_payload_scope=scope)
    if row.numeric_schema != "legacy-decimal-v1":
        fact = financial_fact_from_model(row)
        if numeric_evidence_verifier is None or not numeric_evidence_verifier(fact):
            raise FinancialFactProvenanceConflictError(
                "native financial publication requires independent catalog and body verification"
            )
    return _financial_publication_reference_impl(
        row,
        require_verified_source_evidence,
        source_time_evidence_verifier,
        publication_fact_reference_for_dataset=publication_fact_reference_for_dataset,
    )
