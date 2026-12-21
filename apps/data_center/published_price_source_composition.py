"""Compose exact price-source reads inside the established publication snapshot."""

from __future__ import annotations

from datetime import date, datetime

from django.db import DatabaseError

from apps.data_center.application.market_calendar import latest_closed_cn_market_session
from apps.data_center.application.publication_query_bounds import (
    all_members_match_completed_session,
)
from apps.data_center.application.published_price_source import (
    ClosedSessionPriceSourceResult,
    PublishedPriceSourceResult,
    ReadPublishedPriceSource,
    validate_price_source_request,
)
from apps.data_center.application.query_services import get_current_publication_gate
from apps.data_center.composition import get_canonical_publication_repository
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.infrastructure.published_price_source_repository import (
    DjangoPublishedPriceSourceRepository,
)
from apps.data_center.publication_read_composition import publication_snapshot
from core.exceptions import DataFetchError, DataValidationError


def read_published_price_source(
    asset_code: str,
    *,
    trade_date: date,
    knowledge_cutoff: datetime,
    publication_key: str,
) -> PublishedPriceSourceResult:
    """Read the decision-gated source without accepting a valuation exception."""
    return _read_validated_source(
        asset_code,
        trade_date=trade_date,
        knowledge_cutoff=knowledge_cutoff,
        publication_key=publication_key,
        closed_session_only=False,
    )


def read_closed_session_price_source(
    asset_code: str,
    *,
    trade_date: date,
    knowledge_cutoff: datetime,
    publication_key: str,
) -> ClosedSessionPriceSourceResult:
    """Expose only a valuation result even when the decision gate independently passes."""
    result = _read_validated_source(
        asset_code,
        trade_date=trade_date,
        knowledge_cutoff=knowledge_cutoff,
        publication_key=publication_key,
        closed_session_only=True,
    )
    return ClosedSessionPriceSourceResult(result.evidence, result.blocked_reason)


def _read_validated_source(
    asset_code: str,
    *,
    trade_date: date,
    knowledge_cutoff: datetime,
    publication_key: str,
    closed_session_only: bool,
) -> PublishedPriceSourceResult:
    """Validate explicit request inputs and fail closed if the consistent read is unavailable."""
    try:
        validate_price_source_request(asset_code, trade_date, knowledge_cutoff, publication_key)
        return _read_source_snapshot(
            asset_code,
            trade_date=trade_date,
            knowledge_cutoff=knowledge_cutoff,
            publication_key=publication_key,
            closed_session_only=closed_session_only,
        )
    except DataValidationError as error:
        return PublishedPriceSourceResult(None, error.code or "price_source_request_invalid")
    except (DataFetchError, DatabaseError):
        return PublishedPriceSourceResult(None, "price_source_read_unavailable")
    except (TypeError, ValueError, OverflowError):
        return PublishedPriceSourceResult(None, "price_source_evidence_invalid")


@publication_snapshot("equity.price.bar")
def _read_source_snapshot(
    asset_code: str,
    *,
    trade_date: date,
    knowledge_cutoff: datetime,
    publication_key: str,
    closed_session_only: bool,
) -> PublishedPriceSourceResult:
    """Keep current policy, publication members and sealed source inputs in one read boundary."""
    gate = get_current_publication_gate(
        "equity.price.bar", publication_key, as_of=knowledge_cutoff, asset_code=asset_code
    )
    if gate is None:
        return PublishedPriceSourceResult(None, "canonical_publication_missing")
    reason = gate.get("blocked_reason")
    freshness = gate.get("freshness_status")
    # Age alone can disqualify a Friday close at Monday's open. Never waive
    # scope, policy, knowledge, integrity or execution blocks for a valuation.
    age_only = (
        closed_session_only
        and gate.get("must_not_use_for_decision") is True
        and reason == "canonical_publication_stale"
        and freshness == "stale"
    )
    if not age_only and gate.get("must_not_use_for_decision") is not False:
        return PublishedPriceSourceResult(
            None, reason if isinstance(reason, str) and reason else "canonical_publication_missing"
        )
    if closed_session_only and (
        publication_key == "execution"
        or gate.get("freshness_scope") != "asset"
        or gate.get("asset_code") != asset_code
        or gate.get("dataset_key") != "equity.price.bar"
        or gate.get("publication_key") != publication_key
        or (not age_only and (reason or freshness not in ("fresh", "latest_completed_session")))
    ):
        return PublishedPriceSourceResult(None, "closed_session_publication_unqualified")
    publication_repository = get_canonical_publication_repository()
    publication = publication_repository.get_current("equity.price.bar", publication_key)
    if (
        publication is None
        or publication.publication_id != gate.get("publication_id")
        or publication.publication_hash != gate.get("publication_hash")
        or publication.dataset_key != "equity.price.bar"
        or publication.publication_key != publication_key
        or not isinstance(freshness, str)
        or not freshness
    ):
        return PublishedPriceSourceResult(None, "price_source_publication_identity_mismatch")
    members = tuple(publication_repository.list_members(publication.publication_id))
    if closed_session_only and not all_members_match_completed_session(
        members,
        cn_market_session_close_utc(trade_date),
        knowledge_cutoff,
        latest_closed_cn_market_session,
    ):
        return PublishedPriceSourceResult(None, "price_source_closed_session_mismatch")
    return ReadPublishedPriceSource(DjangoPublishedPriceSourceRepository()).execute(
        asset_code=asset_code,
        trade_date=trade_date,
        knowledge_cutoff=knowledge_cutoff,
        publication=publication,
        members=members,
        freshness_status=freshness,
    )
