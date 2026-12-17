"""Typed R7 owner boundary. Only Risk Center supplies the live adapters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class R7SubjectData:
    """Immutable subject fields shared by the signer and the registration reader."""

    body: str
    scenario_key: str
    revision_id: str
    revision_hash: str
    revision_version: int
    policy_id: str
    policy_version: str
    scope_hash: str
    definition_hash: str
    activated_at: datetime
    valid_until: datetime


@dataclass(frozen=True, slots=True)
class R7Grant:
    """Verified, server-issued authorization for one immutable Research subject."""

    subject: R7SubjectData
    identifier: str
    record_hash: str
    approved_by: str
    issued_at: datetime
    executor: str | None = None
    mandate_id: str | None = None


class R7Review(Protocol):
    """Authenticate a preview, proposal or independent approval."""

    def __call__(
        self,
        *,
        subject: R7SubjectData | None,
        proposal_id: str | None,
        username: str,
        password: str,
        confirm: str | None,
    ) -> dict[str, str]: ...


@dataclass(frozen=True, slots=True)
class R7Owner:
    """Operations provided by the authoritative policy owner."""

    fingerprint: str
    parse: Callable[[object], R7SubjectData]
    review: R7Review
    inspect_grant: Callable[[str, str, str], R7Grant]
    read_grant: Callable[[str, datetime], R7Grant]
    prepare_review: Callable[[str], dict[str, str]]
    delegated_grant: Callable[[str, str, str, str], R7Grant]


_owner: R7Owner | None = None


def configure_r7_owner(owner: R7Owner) -> None:
    """Bind the owner at app startup and reject runtime substitution."""
    global _owner
    if _owner is not None and _owner != owner:
        raise RuntimeError("R7 owner already configured")
    _owner = owner


def get_r7_owner() -> R7Owner:
    """Fail closed before asking for credentials if Risk Center is absent."""
    if _owner is None:
        raise ValueError("R7 owner not configured")
    return _owner
