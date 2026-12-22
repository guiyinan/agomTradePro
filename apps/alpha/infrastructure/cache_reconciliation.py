"""Read-only checks for persisted Qlib scores, including legacy forward fills."""

from collections import Counter
from datetime import date

from django.db.models import Case, Exists, OuterRef, When

from shared.numeric import safe_float

from .cache_validation import READABLE_CACHE_STATUSES, cache_scope_matches, cache_source_date_error
from .models import AlphaScoreCacheModel


def _date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _reasons(row: AlphaScoreCacheModel) -> list[str]:
    reasons: list[str] = []
    if row.user_id is None and getattr(row, "duplicate_target", False):
        reasons.append("duplicate_system_target")
    if not row.model_artifact_hash or not row.model_artifact_hash.strip():
        reasons.append("model_missing")
    if row.status not in READABLE_CACHE_STATUSES:
        reasons.append("status_unreadable")
    if (
        not isinstance(row.scores, list)
        or not row.scores
        or not all(
            isinstance(item, dict)
            and isinstance(item.get("code"), str)
            and item["code"].strip()
            and not isinstance(item.get("score"), bool)
            and safe_float(item.get("score")) is not None
            for item in row.scores
        )
    ):
        reasons.append("scores_missing_or_invalid")
    error = cache_source_date_error(
        row.scores, row.asof_date, row.intended_trade_date, row.intended_trade_date
    )
    if error:
        reasons.append(error)
    if not cache_scope_matches(row):
        reasons.append("scope_mismatch")

    metadata = row.metrics_snapshot if row.metrics_snapshot is not None else {}
    if not isinstance(metadata, dict):
        reasons.append("metadata_invalid")
        return reasons
    if metadata.get("bootstrap_source") == "bootstrap_alpha_cold_start" and (
        row.user_id is not None or row.scope_hash is not None
    ):
        reasons.append("bootstrap_target_mismatch")
    if (
        metadata.get("fallback_mode") == "forward_fill_latest_qlib_cache"
        or "fallback_source_trade_date" in metadata
        or "fallback_source_asof_date" in metadata
    ):
        # Dates alone cannot establish the original uploader or model identity.
        reasons.append("fallback_origin_unverified")
        source_day = _date(metadata.get("fallback_source_trade_date"))
        source_asof = _date(metadata.get("fallback_source_asof_date"))
        if (
            source_asof != row.asof_date
            or source_day is None
            or not row.asof_date <= source_day <= row.intended_trade_date
        ):
            reasons.append("fallback_date_invalid")
        if row.status != "degraded" or (
            row.asof_date < row.intended_trade_date
            and metadata.get("must_not_use_for_decision") is not True
        ):
            reasons.append("fallback_not_blocked")
    return reasons


def reconcile_score_cache(*, trade_date: date, after_id: int, limit: int) -> dict[str, object]:
    """Read one page of one day, returning row IDs and reason codes only."""
    if type(trade_date) is not date or type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("invalid reconciliation date or page size")
    if type(after_id) is not int or not 0 <= after_id <= 2**63 - 1:
        raise ValueError("invalid reconciliation cursor")

    daily = AlphaScoreCacheModel.objects.filter(
        provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        intended_trade_date=trade_date,
    )
    # Compare the full system upsert target across page boundaries. SQL equality
    # cannot match two NULLs, so general caches need their own predicate.
    duplicates = daily.filter(
        user=None,
        universe_id=OuterRef("universe_id"),
        model_artifact_hash=OuterRef("model_artifact_hash"),
    ).exclude(pk=OuterRef("pk"))
    page = (
        daily.filter(pk__gt=after_id)
        .annotate(
            duplicate_target=Case(
                When(scope_hash__isnull=True, then=Exists(duplicates.filter(scope_hash=None))),
                default=Exists(duplicates.filter(scope_hash=OuterRef("scope_hash"))),
            )
        )
        .order_by("pk")[: limit + 1]
    )
    findings: list[dict[str, object]] = []
    counts: Counter[str] = Counter()
    personal = scanned = 0
    last_id = after_id
    more = False
    for row in page.iterator(chunk_size=1):
        if scanned == limit:
            more = True
            break
        scanned += 1
        last_id = row.pk
        personal += int(row.user_id is not None)
        reasons = _reasons(row)
        if reasons:
            counts.update(reasons)
            findings.append({"id": row.pk, "reasons": reasons})
    return {
        "trade_date": trade_date.isoformat(),
        "after_id": after_id,
        "limit": limit,
        "scanned": scanned,
        "personal": personal,
        "system": scanned - personal,
        "has_more": more,
        "next_after_id": last_id if more else None,
        "outcome": "empty" if not scanned else "review" if findings else "no_findings",
        "reason_counts": dict(counts),
        "findings": findings,
    }
