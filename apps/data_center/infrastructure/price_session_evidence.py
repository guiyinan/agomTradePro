"""Verify a price session once per ingestion, never by guessing scope from a row digest."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from decimal import DecimalException
from uuid import UUID

from apps.data_center.application.price_session_capture import replay_price_session
from apps.data_center.domain.entities import RawAudit
from core.exceptions import DataFetchError

from .models import PriceBarModel, RawAuditModel
from .provider_state_repositories import RawAuditRepository
from .raw_landing_repositories import RawLandingRepository


def verified_price_session_pks(rows: Iterable[PriceBarModel]) -> set[int]:
    """Project batch scope only for facts reverified against one unambiguous original."""
    by_run: dict[UUID, list[PriceBarModel]] = defaultdict(list)
    for row in rows:
        if (
            row.source == "tushare"
            and row.ingested_run_id
            and row.freq == "1d"
            and row.adjustment == "none"
            and row.source_record_id.startswith("tushare:daily:")
            and row.raw_payload_hash
        ):
            by_run[row.ingested_run_id].append(row)
    if not by_run:
        return set()
    audits: dict[UUID, list[RawAudit]] = defaultdict(list)
    for model in RawAuditModel._default_manager.filter(ingested_run_id__in=by_run).order_by("pk"):
        if model.ingested_run_id:
            audits[model.ingested_run_id].append(RawAuditRepository._from_model(model))
    verified: set[int] = set()
    landing = RawLandingRepository()
    for run, facts in by_run.items():
        if len(audits[run]) != 1:
            continue
        audit = audits[run][0]
        day = facts[0].bar_date
        if (
            not audit.response_payload_hash
            or not isinstance(audit.extra, dict)
            or "target_price_assets_v1" not in audit.extra
        ):
            continue
        try:
            raw = landing.get_by_hash(audit.response_payload_hash)
            if raw is None:
                continue
            selected = replay_price_session(audit, raw, day)
        except (DataFetchError, ValueError, TypeError, DecimalException, KeyError, RecursionError):
            continue
        digest = raw.payload["response_body_sha256"]
        for row in facts:
            if (
                row.bar_date == day
                and row.raw_payload_hash == digest
                and row.source_record_id
                == f"tushare:daily:{day:%Y%m%d}:{row.asset_code}:{digest[:16]}"
                and selected.get(row.asset_code)
                == (row.open, row.high, row.low, row.close, row.volume, row.amount)
            ):
                verified.add(row.pk)
    return verified
