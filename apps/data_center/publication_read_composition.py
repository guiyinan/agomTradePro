"""Compose consistent database reads around current publication consumers."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from contextvars import ContextVar
from datetime import UTC, date, datetime
from functools import wraps
from time import monotonic
from typing import TYPE_CHECKING, ParamSpec, TypeVar

from django.db import connections

from apps.data_center.application.personal_research_financial import ResearchFinancialAccess
from apps.data_center.domain.control_plane import CanonicalPublication, PublicationMember
from apps.data_center.infrastructure.publication_read_snapshot import (
    MAX_PUBLICATION_READ_LOCK_SECONDS,
    consistent_publication_read,
)

if TYPE_CHECKING:
    from apps.data_center.infrastructure.research_market_publication import PublishedResearchMarket


# Only open_research_market binds this while the archived pair's original
# repeatable-read transaction is live. The key alone is never sufficient.
_research_read: ContextVar[tuple[PublishedResearchMarket, datetime, object] | None] = ContextVar(
    "research_market_read", default=None
)


def query_research_financial_group(
    access: ResearchFinancialAccess,
    *,
    knowledge_cutoff: datetime,
) -> dict[str, dict[str, object]]:
    """Read the complete restricted group once, retaining the caller's exact PIT cutoff."""
    from apps.data_center.infrastructure.research_financial_publication import (
        read_research_financial_group,
    )

    if (
        type(access) is not ResearchFinancialAccess
        or type(knowledge_cutoff) is not datetime
        or knowledge_cutoff.utcoffset() is None
        or knowledge_cutoff != access.evidence.as_of
        or knowledge_cutoff > datetime.now(UTC)
    ):
        raise ValueError("Explicit research financial cutoff required")
    return read_research_financial_group(access)


def active_research_publication(
    dataset: str,
    key: str,
    at: datetime | None,
) -> (
    tuple[
        CanonicalPublication,
        tuple[PublicationMember, ...],
        dict[tuple[str, str], str],
        datetime,
        date,
    ]
    | None
):
    """Resolve one approved selection only in its original independent snapshot."""
    bound = _research_read.get()
    if bound is None:
        return None
    group, cutoff, transaction = bound
    db = connections["default"]
    if (
        not db.in_atomic_block
        or not db.atomic_blocks
        or db.atomic_blocks[0] is not transaction
        or (at is not None and at != cutoff)
        or key != "research-" + group.market.table_operation_id
    ):
        return None
    from apps.data_center.infrastructure.research_market_source import check_research_members

    (pub,) = (
        p for p in group.publications if p.dataset_key == dataset and p.publication_key == key
    )
    members = tuple(m for m in group.members if m.dataset_key == dataset)
    hashes = check_research_members(group.market, members, frozenset((dataset,)))
    return pub, members, hashes, cutoff, group.market.day


_P = ParamSpec("_P")
_R = TypeVar("_R")


def publication_snapshot(
    dataset_key: str | None = None,
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Keep the policy, frozen members and served facts in one read snapshot."""

    def decorate(function: Callable[_P, _R]) -> Callable[_P, _R]:
        @wraps(function)
        def read(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            selected_dataset = dataset_key
            if selected_dataset is None:
                value = args[0] if args else kwargs.get("dataset_key")
                if not isinstance(value, str) or not value:
                    raise ValueError("A current publication read requires a dataset key")
                selected_dataset = value
            with consistent_publication_read(selected_dataset):
                return function(*args, **kwargs)

        return read

    return decorate


def publication_snapshot_for_datasets(
    dataset_keys: tuple[str, ...],
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Open every selected dataset boundary before a multi-dataset read.

    Dataset keys are acquired in lexical order so nested writable
    READ COMMITTED callers use one deterministic cross-dataset lock order.
    The underlying context preserves its existing isolation rules and bounded
    timeout; any unavailable boundary aborts the whole read.
    """

    normalized_keys = tuple(sorted({key.strip() for key in dataset_keys if key.strip()}))
    if not normalized_keys or len(normalized_keys) != len(dataset_keys):
        raise ValueError("A multi-dataset publication read requires non-empty dataset keys")

    def decorate(function: Callable[_P, _R]) -> Callable[_P, _R]:
        @wraps(function)
        def read(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            deadline = monotonic() + MAX_PUBLICATION_READ_LOCK_SECONDS
            with ExitStack() as stack:
                for selected_dataset in normalized_keys:
                    stack.enter_context(
                        consistent_publication_read(selected_dataset, lock_deadline=deadline)
                    )
                return function(*args, **kwargs)

        return read

    return decorate
