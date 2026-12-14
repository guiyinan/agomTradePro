"""Immutable identities of the single Owner-reviewed date-only recovery."""

from dataclasses import replace
from uuid import UUID

from apps.data_center.application.financial_capacity_models import FinancialCapacityBinding
from apps.data_center.domain.financial_batch_dates import REVIEWED_POLICY_SHA256
from apps.data_center.infrastructure.financial_first_batch_evidence import first_batch_scope
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from core.exceptions import DataValidationError

SOURCE_COMMIT = "edc21898fa23fbe1047aebaf4113966961b079e4"
SOURCE_RUN = UUID("397cccaf-d496-4138-bcc4-cb7f690c2a58")
FIRST_RUN = UUID("3edd6242-cae9-4de5-823d-5d2af6c918ae")
SOURCE_SCOPE = "0038ea5aff54af751e3b49a987a8dde903bee72e0a583f5e8e15041dc1538049"
FACT_MEMBERSHIP = "1fff87cbc479613d731d5043f91128bad148605630dd1dd674fff4c781b39fd5"
ORIGINAL_TRIAL = "06282d306af17469cf7c340b00586fa1b581a032a6525cc2a9df099884df7813"


def require_sealed_date_replay(
    binding: FinancialCapacityBinding,
    inputs: NativeBatchInputs,
    retained_count: int,
    source_receipt: object,
    budget: object,
) -> None:
    """Only the verified complete isolated source can rehearse a zero-request date release."""
    active = PublicationPolicyRepository().get_active("equity.financial.fact")
    if (
        binding.environment != "isolated"
        or not binding.isolation_attestation_sha256
        or binding.candidate_sha == SOURCE_COMMIT
        or inputs.candidate_sha != binding.candidate_sha
        or first_batch_scope(replace(inputs, candidate_sha=SOURCE_COMMIT)) != SOURCE_SCOPE
        or source_receipt != ORIGINAL_TRIAL
        or retained_count != len(inputs.members)
        or type(budget) is not int
        or budget != 0
        or active is None
        or active.content_hash != REVIEWED_POLICY_SHA256
        or binding.publication_policy_sha256 != active.content_hash
        or binding.publication_policy_version != active.policy_version
    ):
        raise DataValidationError(
            "The isolated date rehearsal needs all ten sealed original pairs."
        )
