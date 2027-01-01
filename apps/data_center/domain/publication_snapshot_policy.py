"""Shared policy checks for canonical publication snapshots."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from .contracts import PublicationPolicy
from .control_plane import (
    CanonicalPublication,
    PublicationFactReference,
    PublicationMember,
)
from .financial_batch_dates import DATE_POLICY, FirstBatchDateContract
from .financial_market_dates import MARKET_DATE_REHEARSAL_VERSION
from .financial_research_dates import Q3_DATE_POLICY, ResearchDateContract
from .market_time import cn_market_date_from_observation, cn_market_session_close_utc
from .publication_lanes import FINANCIAL_BATCH_SECURITIES, is_financial_batch_key

SourceSelectionItem = PublicationFactReference | PublicationMember | str


def publication_selected_source_summary(
    items: Sequence[SourceSelectionItem],
) -> str:
    """Return the deterministic selected-source label for frozen members.

    Publication writers select facts from one or more providers.  The
    resulting label is the sorted, comma-separated set of the actual fact
    sources; unusually long labels use the existing canonical multi-source
    sentinel.  Accepting both member and reference value objects keeps the
    rule at the Domain boundary while allowing application rebuild and
    repository validation to share one implementation.
    """

    if not isinstance(items, Sequence) or isinstance(items, (str, bytes, bytearray)):
        raise TypeError("publication source items must be a sequence")
    sources: set[str] = set()
    for item in items:
        if isinstance(item, str):
            source = item
        elif isinstance(item, (PublicationFactReference, PublicationMember)):
            source = item.source
        else:
            raise TypeError("publication source items must contain source-bearing values")
        if not source.strip():
            raise ValueError("publication source cannot be blank")
        sources.add(source)
    source_summary = ",".join(sorted(sources))
    return "canonical-multi-source" if len(source_summary) > 100 else source_summary


def validate_publication_snapshot_policy(
    policy: PublicationPolicy,
    publication: CanonicalPublication,
    *,
    members: Sequence[PublicationMember] | None = None,
    date_contract: FirstBatchDateContract | ResearchDateContract | None = None,
) -> None:
    """Validate policy identity, coverage and selected-source metadata.

    The coverage and conflict rules intentionally mirror the existing
    application publication use case: partial snapshots are allowed when
    their ratio meets ``minimum_coverage_ratio``, and conflicts are rejected
    only when the policy action is ``block``.  Source-summary validation is
    enabled for versioned evidence because p2 publication metadata must agree
    with the immutable selected members; legacy publication hash semantics
    remain unchanged.
    """

    if not isinstance(policy, PublicationPolicy):
        raise TypeError("policy must be a PublicationPolicy")
    if not isinstance(publication, CanonicalPublication):
        raise TypeError("publication must be a CanonicalPublication")
    if publication.dataset_key != policy.dataset.value:
        raise ValueError("Publication policy dataset mismatch")
    if publication.policy_version != policy.identity:
        raise ValueError("Publication policy identity mismatch")
    if policy.policy_version == MARKET_DATE_REHEARSAL_VERSION:
        raise ValueError("An isolated financial date candidate cannot authorize publication")
    market_suspension_scope = is_policy_authorized_market_suspension_scope(policy, publication)
    batch = is_financial_batch_key(publication.dataset_key, publication.publication_key)
    if (
        type(date_contract) is ResearchDateContract
        or policy.policy_version == Q3_DATE_POLICY.policy_version
    ):
        if (
            type(date_contract) is not ResearchDateContract
            or policy != Q3_DATE_POLICY
            or members is None
            or batch
        ):
            raise ValueError("The Q3 date policy requires the exact reviewed research scope")
        date_contract.validate_snapshot(publication, members)
    elif date_contract is not None or policy.policy_version == DATE_POLICY.policy_version:
        if (
            not batch
            or type(date_contract) is not FirstBatchDateContract
            or members is None
            or policy != DATE_POLICY
        ):
            raise ValueError("The financial date policy requires the exact reviewed batch")
        date_contract.validate_snapshot(publication, members)
    if batch:
        coverage = publication.coverage
        if (
            (date_contract is None and policy.policy_version != "3")
            or not publication.run_id
            or publication.scope_blocks
            or coverage.eligible_count != coverage.selected_count
            or coverage.eligible_count != publication.member_count
            or coverage.requested_count != coverage.selected_count + coverage.missing_count
            or coverage.requested_count % FINANCIAL_BATCH_SECURITIES != 0
            or (
                members is not None
                and len({m.natural_key.split(":", 1)[0] for m in members})
                != FINANCIAL_BATCH_SECURITIES
            )
        ):
            raise ValueError("The reviewed financial publication has incomplete batch coverage")
    effective_coverage_ratio = publication_policy_coverage_ratio(policy, publication)
    if effective_coverage_ratio < policy.minimum_coverage_ratio:
        raise ValueError("Publication coverage is below policy threshold")
    if (
        publication.coverage.coverage_ratio < 1.0
        and not policy.allow_partial
        and not market_suspension_scope
        and not batch
    ):
        raise ValueError("Publication policy does not allow partial coverage")
    if publication.scope_blocks and (
        len(publication.scope_blocks) != publication.coverage.missing_count
    ):
        raise ValueError("Publication scope blocks do not match missing coverage")
    if (
        publication.dataset_key == "equity.valuation.fact"
        and publication.publication_key == "current"
        and publication.coverage.missing_count > 0
        and len(publication.scope_blocks) != publication.coverage.missing_count
    ):
        raise ValueError("Partial current valuation requires per-asset scope blocks")
    if (
        publication.dataset_key == "equity.valuation.fact"
        and publication.publication_key == "current"
        and publication.coverage.missing_count > 0
    ):
        _validate_current_valuation_scope_blocks(publication, members)
    if market_suspension_scope:
        _validate_current_market_suspension_scope_blocks(publication, members)
    if publication.conflict_count > 0 and policy.conflict_action == "block":
        raise ValueError("Publication contains conflicts blocked by policy")
    if not policy.uses_versioned_evidence or members is None:
        return
    if not isinstance(members, Sequence) or isinstance(members, (str, bytes, bytearray)):
        raise TypeError("versioned publication members must be a sequence")
    source_summary = publication_selected_source_summary(members)
    if publication.selected_source != source_summary:
        raise ValueError("Publication selected_source does not match member sources")


def publication_policy_coverage_ratio(
    policy: PublicationPolicy,
    publication: CanonicalPublication,
) -> float:
    """Return the policy ratio without treating verified suspensions as eligible rows."""

    if not isinstance(policy, PublicationPolicy):
        raise TypeError("policy must be a PublicationPolicy")
    if not isinstance(publication, CanonicalPublication):
        raise TypeError("publication must be a CanonicalPublication")
    if is_policy_authorized_market_suspension_scope(policy, publication) or is_financial_batch_key(
        publication.dataset_key, publication.publication_key
    ):
        return publication.coverage.eligible_coverage_ratio
    return publication.coverage.coverage_ratio


def is_policy_authorized_market_suspension_scope(
    policy: PublicationPolicy,
    publication: CanonicalPublication,
) -> bool:
    """Return whether policy permits an evidenced quote or price suspension partition."""

    if not isinstance(policy, PublicationPolicy):
        raise TypeError("policy must be a PublicationPolicy")
    if not isinstance(publication, CanonicalPublication):
        raise TypeError("publication must be a CanonicalPublication")
    supported_reasons = {
        "equity.quote.snapshot": "quote_full_day_suspension",
        "equity.price.bar": "price_full_day_suspension",
    }
    expected_reason = supported_reasons.get(publication.dataset_key)
    return (
        policy.uses_versioned_evidence
        and expected_reason is not None
        and publication.publication_key == "current"
        and publication.coverage.missing_count > 0
        and bool(publication.scope_blocks)
        and all(block.reason_code == expected_reason for block in publication.scope_blocks)
    )


def is_policy_authorized_quote_suspension_scope(
    policy: PublicationPolicy,
    publication: CanonicalPublication,
) -> bool:
    """Return whether versioned policy permits a quote-only suspension partition."""

    if not isinstance(policy, PublicationPolicy):
        raise TypeError("policy must be a PublicationPolicy")
    if not isinstance(publication, CanonicalPublication):
        raise TypeError("publication must be a CanonicalPublication")
    return (
        publication.dataset_key == "equity.quote.snapshot"
        and is_policy_authorized_market_suspension_scope(policy, publication)
    )


def _validate_current_market_suspension_scope_blocks(
    publication: CanonicalPublication,
    members: Sequence[PublicationMember] | None,
) -> None:
    """Require a complete target-day evidence chain for each suspended market asset."""

    if members is None or not members:
        raise ValueError("Market suspension scope requires selected members")
    if not publication.run_id.strip():
        raise ValueError("Market suspension scope requires publication run id")
    coverage = publication.coverage
    if (
        coverage.selected_count != coverage.eligible_count
        or coverage.requested_count - coverage.eligible_count != coverage.missing_count
        or coverage.selected_count + coverage.missing_count != coverage.requested_count
    ):
        raise ValueError("Market suspension coverage does not partition requested scope")
    target_trade_dates: set[date] = set()
    blocked_codes = {block.asset_code.strip().upper() for block in publication.scope_blocks}
    for block in publication.scope_blocks:
        if (
            block.target_trade_date is None
            or not block.source
            or not block.publication_run_id
            or not block.policy_version
            or not block.publication_id
            or not block.evidence_source
        ):
            raise ValueError("Market suspension scope block evidence is incomplete")
        if (
            block.source != publication.selected_source
            or block.publication_run_id != publication.run_id
            or block.policy_version != publication.policy_version
            or block.publication_id != publication.publication_id
        ):
            raise ValueError("Market suspension scope block identity differs")
        target_trade_dates.add(block.target_trade_date)
    if len(target_trade_dates) != 1:
        raise ValueError("Market suspension scope blocks must share one target trade date")
    target_trade_date = next(iter(target_trade_dates))
    member_codes: set[str] = set()
    for member in members:
        if member.observed_at is None:
            raise ValueError("Market suspension scope members require observed_at")
        if cn_market_date_from_observation(
            member.observed_at
        ) != target_trade_date or member.observed_at < cn_market_session_close_utc(
            target_trade_date
        ):
            raise ValueError("Market suspension scope member differs from target trade date")
        member_codes.add(member.natural_key.split(":", 1)[0].strip().upper())
    if blocked_codes & member_codes:
        raise ValueError("Market suspension scope block overlaps selected members")


def _validate_current_valuation_scope_blocks(
    publication: CanonicalPublication,
    members: Sequence[PublicationMember] | None,
) -> None:
    """Require a complete and aligned trace for every current valuation gap."""

    if members is None or not members:
        raise ValueError("Partial current valuation requires selected members")
    if not publication.run_id.strip():
        raise ValueError("Partial current valuation requires publication run id")
    target_trade_dates: set[date] = set()
    blocked_codes = {block.asset_code.strip().upper() for block in publication.scope_blocks}
    for block in publication.scope_blocks:
        if (
            block.target_trade_date is None
            or not block.source
            or not block.publication_run_id
            or not block.policy_version
            or not block.publication_id
        ):
            raise ValueError("Partial current valuation scope block evidence is incomplete")
        if (
            block.source != publication.selected_source
            or block.publication_run_id != publication.run_id
            or block.policy_version != publication.policy_version
            or block.publication_id != publication.publication_id
        ):
            raise ValueError("Partial current valuation scope block identity differs")
        if block.reason_code != "valuation_source_data_unavailable":
            raise ValueError("Partial current valuation has an unsupported block reason")
        target_trade_dates.add(block.target_trade_date)
    if len(target_trade_dates) != 1:
        raise ValueError("Partial current valuation scope blocks must share one trade date")
    target_trade_date = next(iter(target_trade_dates))

    member_codes: set[str] = set()
    for member in members:
        parts = member.natural_key.split(":")
        if len(parts) < 3:
            raise ValueError("Current valuation member natural key lacks date and source")
        try:
            member_trade_date = date.fromisoformat(parts[1])
        except ValueError as exc:
            raise ValueError("Current valuation member natural key has invalid date") from exc
        if (
            member_trade_date != target_trade_date
            or member_trade_date.isoformat() != parts[1]
            or ":".join(parts[2:]) != member.source
        ):
            raise ValueError("Current valuation member differs from scope-block identity")
        member_codes.add(parts[0].strip().upper())
    if blocked_codes & member_codes:
        raise ValueError("Partial current valuation block overlaps selected members")


__all__ = [
    "is_policy_authorized_market_suspension_scope",
    "is_policy_authorized_quote_suspension_scope",
    "publication_policy_coverage_ratio",
    "publication_selected_source_summary",
    "validate_publication_snapshot_policy",
]
