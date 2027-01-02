"""Cross-app Account fence adapter for dedicated research financial imports."""

from __future__ import annotations

from contextlib import AbstractContextManager

from django.db import connections, transaction

from apps.account.application.physical_account_row_observation_v2 import (
    PhysicalAccountRowProviderIdentity,
)
from apps.account.infrastructure.account_authority_generation import (
    AccountAuthorityGenerationProof,
    caller_owned_account_authority_generation_fence,
    read_account_authority_generation_proof,
    validate_active_account_authority_physical_provider_identity,
)


def read_research_financial_account_generation(*, proof_alias: str) -> int:
    """Read the current generation in a separate RR read-only transaction."""

    proof_conn = connections[proof_alias]
    try:
        with transaction.atomic(using=proof_alias):
            with proof_conn.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            scanned = read_account_authority_generation_proof(using=proof_alias)
    finally:
        proof_conn.close()
    return int(scanned.generation)


def research_financial_account_generation_fence(
    *, generation: int, using: str = "default"
) -> AbstractContextManager[int]:
    """Return the caller-owned generation fence context for the default book."""

    proof = AccountAuthorityGenerationProof(using=using, generation=generation)
    return caller_owned_account_authority_generation_fence(proof, using=using)


def validate_research_financial_fence_identity(
    identity: object, *, using: str, generation: int
) -> tuple[int, int, str]:
    """Validate the physical row identity and return its generation, PID and XID."""

    if (
        not isinstance(identity, PhysicalAccountRowProviderIdentity)
        or type(identity.generation) is not int
        or identity.generation != generation
    ):
        raise ValueError("physical account fence identity does not match generation")
    validate_active_account_authority_physical_provider_identity(
        identity,
        using=using,
        generation=identity.generation,
    )
    return identity.generation, int(identity.backend_pid), str(identity.transaction_xid)
