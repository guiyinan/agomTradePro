"""Optional quote-field adaptation at the gateway boundary."""

import logging
from collections.abc import Callable

from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.domain.quote_change_pct import QuoteChangePctCandidate
from apps.data_center.domain.rules import normalize_asset_code
from apps.data_center.infrastructure.market_gateway_entities import QuoteSnapshot

logger = logging.getLogger(__name__)


def optional_quote_change_pct_candidate(
    quote: object, *, provider_source: str
) -> QuoteChangePctCandidate | None:
    """Keep legacy quote prices readable when no witnessed metric API exists.

    Only the existing gateway candidate method can supply a metric. Missing,
    malformed, or untyped optional output stays unknown; no price arithmetic or
    legacy percentage attribute is used to manufacture a candidate.
    """

    if not isinstance(provider_source, str) or not provider_source.strip():
        return None
    builder = getattr(quote, "to_change_pct_candidate", None)
    if not callable(builder):
        return None
    try:
        candidate = builder(provider_source=provider_source)
    except (TypeError, ValueError):
        return None
    return candidate if isinstance(candidate, QuoteChangePctCandidate) else None


def quote_source(quote: object, fallback_source: str) -> str:
    """Narrow an optional gateway source, retaining the configured fallback."""

    source = getattr(quote, "source", None)
    return source.strip() if isinstance(source, str) and source.strip() else fallback_source.strip()


def optional_quote_source_extra(quote: object) -> dict[str, str]:
    """Publish an actual source only when the gateway supplied its identity."""

    source = getattr(quote, "source", None)
    return {"actual_source": source.strip()} if isinstance(source, str) and source.strip() else {}


def checked_akshare_quotes(
    asset_codes: list[str],
    primary: list[QuoteSnapshot],
    fetch_fallback: Callable[[list[str]], list[QuoteSnapshot]],
) -> list[QuoteSnapshot]:
    """Fill EastMoney gaps only after comparing independent same-session Tencent samples."""
    requested = {normalize_asset_code(code, "akshare") for code in asset_codes}
    quotes = [
        quote
        for quote in primary
        if quote.source == "eastmoney"
        and quote.observed_at is not None
        and quote.price.is_finite()
        and quote.price > 0
    ]
    primary_by_code = {normalize_asset_code(quote.stock_code, "akshare"): quote for quote in quotes}
    if len(primary_by_code) != len(quotes) or not primary_by_code.keys() <= requested:
        logger.warning("AKShare primary quote identities are ambiguous or outside the request")
        return []
    missing = requested - set(primary_by_code)
    if missing:
        if not primary_by_code:
            logger.warning("AKShare quote fallback blocked without an independent primary quote")
            return []
        fallback_quotes = fetch_fallback(asset_codes)
        fallback_by_code = {
            normalize_asset_code(quote.stock_code, "tencent"): quote for quote in fallback_quotes
        }
        overlap = set(primary_by_code) & set(fallback_by_code)
        sessions = {
            cn_market_date_from_observation(quote.observed_at)
            for quote in (*quotes, *fallback_quotes)
            if quote.observed_at is not None
        }
        consistent = (
            bool(overlap)
            and len(sessions) == 1
            and len(fallback_by_code) == len(fallback_quotes)
            and fallback_by_code.keys() <= requested
            and all(
                quote.source == "tencent"
                and quote.observed_at is not None
                and quote.price.is_finite()
                and quote.price > 0
                for quote in fallback_quotes
            )
            and all(
                abs(primary_by_code[code].price - fallback_by_code[code].price) * 100
                <= primary_by_code[code].price
                for code in overlap
            )
        )
        if consistent:
            quotes.extend(
                fallback_by_code[code] for code in sorted(missing & set(fallback_by_code))
            )
        else:
            logger.warning(
                "AKShare quote fallback rejected: missing=%d overlap=%d consistency=%s",
                len(missing),
                len(overlap),
                consistent,
            )
    return quotes
