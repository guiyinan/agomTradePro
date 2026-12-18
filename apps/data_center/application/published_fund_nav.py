"""Validate the requested fund and range within a checked NAV publication."""

from __future__ import annotations

from datetime import date

from apps.data_center.application.publication_member_scope import (
    PublicationReadScope,
    find_scope_block,
    select_asset_members,
)
from apps.data_center.application.publication_query_bounds import blocked_publication_members_result
from apps.data_center.domain.control_plane import PublicationMember
from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.domain.protocols import FundNavRepositoryProtocol
from core.exceptions import DataFetchError


def read_fund_nav_members(
    gate: dict[str, object],
    scope: PublicationReadScope,
    repository: FundNavRepositoryProtocol,
    *,
    fund_code: str,
    start: date | None,
    end: date | None,
    limit: int | None,
) -> dict[str, object]:
    """Require exact fund, date and provider membership before applying the caller's limit."""
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
        return blocked_publication_members_result(gate, reason="fund_nav_limit_invalid")
    code = fund_code.strip().upper()
    block = find_scope_block(scope.blocks, code)
    if block is not None:
        return blocked_publication_members_result(gate, reason=block.reason_code)
    if (
        not code
        or not scope.members
        or any(
            member.fact_table != "data_center_fund_nav_fact" or not member.fact_pk.strip()
            for member in scope.members
        )
    ):
        return blocked_publication_members_result(gate)

    selected: dict[str, PublicationMember] = {}
    for member in select_asset_members(scope.members, code):
        if member.observed_at is None:
            return blocked_publication_members_result(gate)
        day = cn_market_date_from_observation(member.observed_at)
        if member.natural_key != f"{code}:{day.isoformat()}:{member.source}":
            return blocked_publication_members_result(gate, reason="fund_nav_member_mismatch")
        if (start is None or day >= start) and (end is None or day <= end):
            selected[member.natural_key] = member
    if not selected:
        return blocked_publication_members_result(gate)
    try:
        facts = repository.get_series(
            code, start, end, fact_pks=[m.fact_pk for m in selected.values()]
        )
    except DataFetchError as error:
        if error.code != "FUND_NAV_PRECISION_LOSS":
            raise
        return blocked_publication_members_result(gate, reason="fund_nav_precision_loss")
    if not facts:
        return blocked_publication_members_result(gate)
    rows: list[dict[str, object]] = []
    values: dict[date, float] = {}
    for fact in facts:
        key = f"{fact.fund_code}:{fact.nav_date.isoformat()}:{fact.source}"
        bound = selected.pop(key, None)
        if bound is None or fact.fund_code != code or fact.source != bound.source:
            return blocked_publication_members_result(gate, reason="fund_nav_member_mismatch")
        if values.setdefault(fact.nav_date, fact.nav) != fact.nav:
            return blocked_publication_members_result(gate, reason="fund_nav_member_conflict")
        row = fact.to_dict()
        if scope.versioned_evidence:
            # Legacy digests do not bind availability. Never synthesize a
            # missing clock from the NAV day or the retrieval timestamp.
            if bound.available_at is None:
                return blocked_publication_members_result(
                    gate, reason="fund_nav_availability_missing"
                )
            if (
                cn_market_date_from_observation(bound.available_at) < fact.nav_date
                or fact.available_at != bound.available_at
                or fact.fetched_at != bound.fetched_at
                or fact.source_record_id != bound.source_record_id
                or fact.raw_payload_hash != bound.raw_payload_hash
            ):
                return blocked_publication_members_result(gate, reason="fund_nav_member_conflict")
            row["available_at"] = bound.available_at.isoformat()
        rows.append(row)
    if selected:
        return blocked_publication_members_result(gate, reason="fund_nav_member_mismatch")
    return {"rows": rows[:limit], **gate}
