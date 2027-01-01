"""Canonical publication keys owned by the data-center domain."""

import re
from uuid import UUID

from .raw_audit_manifest import CURRENT_MARKET_PUBLICATION_DATASETS

M1_REBALANCE_REFERENCE_PUBLICATION_KEY = "m1-rebalance-reference"
"""Publication lane for the explicitly bounded M1 close-reference dataset."""


FINANCIAL_BATCH_SECURITIES = 10


def is_financial_batch_key(dataset_key: str, publication_key: str) -> bool:
    """Identify the separate financial publication named by its reviewed scope digest."""
    return (
        dataset_key == "equity.financial.fact"
        and re.fullmatch(r"batch-[0-9a-f]{64}", publication_key) is not None
    )


def is_research_market_key(dataset_key: str, publication_key: str) -> bool:
    """Recognize only the isolated three-dataset lane for one canonical table operation."""
    if dataset_key not in CURRENT_MARKET_PUBLICATION_DATASETS or not publication_key.startswith(
        "research-"
    ):
        return False
    try:
        operation = UUID(publication_key.removeprefix("research-"))
    except ValueError:
        return False
    return operation.int != 0 and publication_key == f"research-{operation}"


__all__ = [
    "is_research_market_key",
    "FINANCIAL_BATCH_SECURITIES",
    "M1_REBALANCE_REFERENCE_PUBLICATION_KEY",
    "is_financial_batch_key",
]
