"""Active-policy gate for original financial source evidence."""

from __future__ import annotations

from .publication_policy_repository import PublicationPolicyRepository

# A source timestamp always requires the complete original, even if the policy
# omits companion keys. Date-only policies do not request this field.
_FINANCIAL_SOURCE_EVIDENCE_KEYS = frozenset({"published_at"})


def requires_verified_financial_source_evidence() -> bool:
    """Return whether the active financial policy requires original source proof."""

    policy = PublicationPolicyRepository().get_active("equity.financial.fact")
    return policy is not None and _FINANCIAL_SOURCE_EVIDENCE_KEYS.issubset(policy.required_evidence)


__all__ = ["requires_verified_financial_source_evidence"]
