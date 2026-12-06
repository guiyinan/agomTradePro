"""Canonical publication keys owned by the data-center domain."""

import re

M1_REBALANCE_REFERENCE_PUBLICATION_KEY = "m1-rebalance-reference"
"""Publication lane for the explicitly bounded M1 close-reference dataset."""


FINANCIAL_BATCH_SECURITIES = 10


def is_financial_batch_key(dataset_key: str, publication_key: str) -> bool:
    """Identify the separate financial publication named by its reviewed scope digest."""
    return (
        dataset_key == "equity.financial.fact"
        and re.fullmatch(r"batch-[0-9a-f]{64}", publication_key) is not None
    )


__all__ = [
    "FINANCIAL_BATCH_SECURITIES",
    "M1_REBALANCE_REFERENCE_PUBLICATION_KEY",
    "is_financial_batch_key",
]
