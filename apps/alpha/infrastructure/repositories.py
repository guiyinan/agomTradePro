"""Alpha infrastructure repositories."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Any, cast

from django.db import connections, router, transaction

from apps.alpha.domain.entities import AlphaPoolScope, normalize_stock_code
from apps.alpha.infrastructure.cache_validation import (
    READABLE_CACHE_STATUSES,
    cache_scope_matches,
    cache_source_date_error,
    fallback_dates_match,
    is_qlib_fallback,
    scope_metrics_match,
    scores_in_pool,
)
from apps.data_center.application.public import (
    list_active_stock_codes,
    list_published_price_covered_codes,
    list_published_valuation_covered_codes,
)
from core.exceptions import DataValidationError
from core.integration.account_ledger import (
    get_account_portfolio_model,
    get_account_position_model,
)
from core.integration.runtime_settings import get_runtime_alpha_pool_mode

logger = logging.getLogger(__name__)


class AlphaPoolDataRepository:
    """ORM-backed data access for portfolio-driven Alpha pool resolution."""

    def list_active_portfolio_refs(self, *, limit: int | None = 50) -> list[dict[str, Any]]:
        """Return active portfolio identifiers for scheduled scoped Alpha inference."""
        portfolio_model = get_account_portfolio_model()
        queryset = (
            portfolio_model._default_manager.filter(is_active=True)
            .exclude(user_id=None)
            .order_by("-updated_at", "-created_at")
            .values("id", "user_id", "name")
        )
        rows = queryset[:limit] if limit and limit > 0 else queryset
        return [
            {
                "portfolio_id": row["id"],
                "user_id": row["user_id"],
                "name": row.get("name") or "",
            }
            for row in rows
        ]

    def resolve_portfolio(self, *, user_id: int, portfolio_id: int | None) -> Any | None:
        portfolio_model = get_account_portfolio_model()
        queryset = portfolio_model._default_manager.filter(user_id=user_id)
        if portfolio_id is not None:
            return queryset.filter(id=portfolio_id).first()
        portfolio = queryset.filter(is_active=True).order_by("-updated_at", "-created_at").first()
        if portfolio:
            return portfolio
        return queryset.order_by("-updated_at", "-created_at").first()

    def resolve_market(self, *, portfolio_id: int | None, default_market: str) -> str:
        if portfolio_id is None:
            return default_market

        position_model = get_account_position_model()
        position_codes = list(
            position_model._default_manager.filter(
                portfolio_id=portfolio_id, is_closed=False
            ).values_list("asset_code", flat=True)[:20]
        )
        for raw_code in position_codes:
            code = normalize_stock_code(raw_code)
            if code.endswith((".SH", ".SZ", ".BJ")):
                return default_market
        return default_market

    def resolve_pool_mode(self, *, default_mode: str) -> str:
        try:
            return get_runtime_alpha_pool_mode(default_mode) or default_mode
        except Exception as exc:
            logger.warning("AlphaPoolDataRepository: failed to resolve pool mode: %s", exc)
            return default_mode

    def resolve_instrument_codes(
        self, *, market: str, trade_date: date, pool_mode: str
    ) -> list[str]:
        base_codes = self._resolve_market_codes(market=market)
        if not base_codes:
            return []

        if pool_mode == "market":
            return sorted(base_codes)
        if pool_mode == "price_covered":
            price_codes = self._resolve_price_covered_codes(trade_date=trade_date)
            return sorted(base_codes & price_codes)

        valuation_codes = self._resolve_latest_valuation_codes(trade_date=trade_date)
        return sorted(base_codes & valuation_codes)

    def _resolve_market_codes(self, *, market: str) -> set[str]:
        canonical_codes = {normalize_stock_code(code) for code in list_active_stock_codes()}
        if market != "CN":
            return canonical_codes
        return {code for code in canonical_codes if code and code.endswith((".SH", ".SZ", ".BJ"))}

    def _resolve_latest_valuation_codes(self, *, trade_date: date) -> set[str]:
        covered = {
            normalize_stock_code(code)
            for code in list_published_valuation_covered_codes(as_of=trade_date)
        }
        if not covered:
            logger.warning(
                "AlphaPoolDataRepository: no canonical valuation data found before %s", trade_date
            )
        return {code for code in covered if code}

    def _resolve_price_covered_codes(self, *, trade_date: date) -> set[str]:
        return {
            normalize_stock_code(code)
            for code in list_published_price_covered_codes(as_of=trade_date)
            if normalize_stock_code(code)
        }


class QlibModelRegistryRepository:
    """ORM-backed access to Qlib model registry rows."""

    def get_active_model(self) -> Any | None:
        """Return the active qlib model row, if any."""

        from .models import QlibModelRegistryModel

        return QlibModelRegistryModel._default_manager.filter(is_active=True).first()

    def count_activations_on(self, target_date: date) -> int:
        """Return how many models were activated on one day."""

        from .models import QlibModelRegistryModel

        return QlibModelRegistryModel._default_manager.filter(
            activated_at__date=target_date
        ).count()

    def list_recent_metric_rows(self, days: int) -> list[dict[str, Any]]:
        """Return recent metric rows keyed by created date."""

        from .models import QlibModelRegistryModel

        if days <= 0:
            return []

        cutoff_date = date.today() - timedelta(days=max(days - 1, 0))
        rows = (
            QlibModelRegistryModel._default_manager.filter(
                created_at__date__gte=cutoff_date,
            )
            .order_by("created_at")
            .values("created_at", "ic", "icir", "rank_ic")
        )
        return [cast(dict[str, Any], row) for row in rows]

    def get_by_artifact_hash(self, artifact_hash: str) -> Any:
        from .models import QlibModelRegistryModel

        return QlibModelRegistryModel._default_manager.get(artifact_hash=artifact_hash)

    def update_metrics(
        self,
        *,
        artifact_hash: str,
        ic: float | None,
        icir: float | None,
        rank_ic: float | None,
    ) -> Any:
        model = self.get_by_artifact_hash(artifact_hash)

        if ic is not None:
            model.ic = ic
        if icir is not None:
            model.icir = icir
        if rank_ic is not None:
            model.rank_ic = rank_ic

        model.save(update_fields=["ic", "icir", "rank_ic"])
        return model

    def create_model_entry(
        self,
        *,
        model_name: str,
        artifact_hash: str,
        model_type: str,
        universe: str,
        train_config: dict[str, Any],
        feature_set_id: str,
        label_id: str,
        data_version: str,
        ic: float | None,
        icir: float | None,
        rank_ic: float | None,
        model_path: str,
        is_active: bool = False,
    ) -> Any:
        """Create one qlib model registry row."""

        from .models import QlibModelRegistryModel

        return QlibModelRegistryModel._default_manager.create(
            model_name=model_name,
            artifact_hash=artifact_hash,
            model_type=model_type,
            universe=universe,
            train_config=train_config,
            feature_set_id=feature_set_id,
            label_id=label_id,
            data_version=data_version,
            ic=ic,
            icir=icir,
            rank_ic=rank_ic,
            model_path=model_path,
            is_active=is_active,
        )

    def activate_model(self, *, artifact_hash: str, activated_by: str) -> Any:
        """Activate one model entry."""

        model = self.get_by_artifact_hash(artifact_hash)
        model.activate(activated_by=activated_by)
        return model


class AlphaScoreCacheRepository:
    """ORM-backed access to Alpha score cache rows."""

    def normalize_cached_code(self, raw_code: object) -> str:
        """Normalize one raw code stored in alpha cache payloads."""

        from .cache_code_parser import normalize_cached_stock_code

        return normalize_cached_stock_code(raw_code)

    @staticmethod
    def _check_personal_scope(
        *,
        user: object | None,
        universe_id: str,
        trade_date: date,
        model_artifact_hash: str | None,
        scope_hash: str | None,
    ) -> None:
        """Keep preview and upsert consistent with the personal cache unique key."""
        if user is None:
            return
        from .models import AlphaScoreCacheModel

        user_id = getattr(user, "pk", None)
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            raise ValueError("a persisted user is required")

        # The database key includes the owner but not the scope. Never retag a
        # personal row as another scope, or preview an impossible insert.
        if (
            AlphaScoreCacheModel._default_manager.filter(
                user_id=user_id,
                universe_id=universe_id,
                intended_trade_date=trade_date,
                provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
                model_artifact_hash=model_artifact_hash,
            )
            .exclude(scope_hash=scope_hash)
            .exists()
        ):
            raise ValueError("alpha_cache_scope_mismatch")

    def get_upload_target(
        self,
        *,
        user: Any | None,
        universe_id: str,
        intended_trade_date: date,
        model_artifact_hash: str,
    ) -> dict[str, Any] | None:
        """Read the exact Qlib upload target without creating or updating it."""

        from .models import AlphaScoreCacheModel

        self._check_personal_scope(
            user=user,
            universe_id=universe_id,
            trade_date=intended_trade_date,
            model_artifact_hash=model_artifact_hash,
            scope_hash=None,
        )
        row = AlphaScoreCacheModel._default_manager.filter(
            user=user,
            scope_hash=None,
            universe_id=universe_id,
            intended_trade_date=intended_trade_date,
            provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
            model_artifact_hash=model_artifact_hash,
        ).first()
        if row is None:
            return None
        return {
            "id": row.pk,
            "score_count": len(row.scores or []),
            "asof_date": row.asof_date.isoformat() if row.asof_date else None,
            "model_id": row.model_id,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    def list_recent_provider_caches(
        self,
        *,
        provider: str,
        since: datetime,
    ) -> list[Any]:
        """Return recent cache rows for one provider."""

        from .models import AlphaScoreCacheModel

        return list(
            AlphaScoreCacheModel._default_manager.filter(
                provider_source=provider,
                created_at__gte=since,
            )
        )

    def get_latest_cache_for_universe(
        self,
        *,
        universe_id: str,
        since: datetime,
    ) -> Any | None:
        """Return the latest cache row for one universe since a cutoff."""

        from .models import AlphaScoreCacheModel

        return (
            AlphaScoreCacheModel._default_manager.filter(
                universe_id=universe_id,
                created_at__gte=since,
            )
            .order_by("-created_at")
            .first()
        )

    def list_caches_for_model(
        self,
        *,
        model_artifact_hash: str,
        provider_source: str,
    ) -> list[Any]:
        """Return ordered cache rows for one model/provider pair."""

        from .models import AlphaScoreCacheModel

        return list(
            AlphaScoreCacheModel._default_manager.filter(
                model_artifact_hash=model_artifact_hash,
                provider_source=provider_source,
            ).order_by("intended_trade_date")
        )

    def list_today_cache_rows(self, target_date: date) -> list[dict[str, Any]]:
        """Return lightweight cache rows created on one day."""

        from .models import AlphaScoreCacheModel

        rows = AlphaScoreCacheModel._default_manager.filter(created_at__date=target_date).values(
            "provider_source",
            "status",
        )
        return [cast(dict[str, Any], row) for row in rows]

    def list_recent_qlib_caches(self, *, limit: int = 20) -> list[Any]:
        """Return recent qlib cache rows for operational inspection."""

        from .models import AlphaScoreCacheModel

        return list(
            AlphaScoreCacheModel._default_manager.filter(
                provider_source=AlphaScoreCacheModel.PROVIDER_QLIB
            ).order_by("-created_at")[:limit]
        )

    def list_recent_caches(self, *, limit: int = 100) -> list[Any]:
        """Return recent alpha score cache rows for cache warmup."""

        if limit <= 0:
            return []

        from .models import AlphaScoreCacheModel

        return list(AlphaScoreCacheModel._default_manager.order_by("-created_at")[:limit])

    def collect_cache_codes(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        extra_codes: Iterable[str] = (),
    ) -> list[str]:
        """Collect canonical asset codes from alpha score cache payloads."""

        from .cache_code_parser import collect_cached_score_codes, normalize_cached_stock_code
        from .models import AlphaScoreCacheModel

        queryset = AlphaScoreCacheModel._default_manager.order_by("intended_trade_date", "id")
        if start_date is not None:
            queryset = queryset.filter(intended_trade_date__gte=start_date)
        if end_date is not None:
            queryset = queryset.filter(intended_trade_date__lte=end_date)

        normalized_codes: list[str] = []
        seen: set[str] = set()
        for cache in queryset:
            for code in collect_cached_score_codes(cache.scores or []):
                if code in seen:
                    continue
                seen.add(code)
                normalized_codes.append(code)

        for raw_code in extra_codes:
            normalized = normalize_cached_stock_code(raw_code)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            normalized_codes.append(normalized)
        return normalized_codes

    def get_earliest_trade_date(self) -> date | None:
        """Return the earliest intended trade date present in alpha score cache."""

        from .models import AlphaScoreCacheModel

        return (
            AlphaScoreCacheModel._default_manager.order_by("intended_trade_date")
            .values_list("intended_trade_date", flat=True)
            .first()
        )

    def cleanup_before(self, cutoff_date: date) -> int:
        """Delete cache rows older than the cutoff trade date."""

        from .models import AlphaScoreCacheModel

        return AlphaScoreCacheModel._default_manager.filter(
            intended_trade_date__lt=cutoff_date
        ).delete()[0]

    def archive_before(self, cutoff_date: date) -> dict[str, Any]:
        """Archive lightweight monitoring summaries before old cache cleanup."""

        from .models import AlphaMonitoringArchiveModel, AlphaScoreCacheModel

        queryset = AlphaScoreCacheModel._default_manager.filter(
            intended_trade_date__lt=cutoff_date
        ).order_by("intended_trade_date", "id")
        rows = list(
            queryset.values(
                "id",
                "universe_id",
                "scope_hash",
                "scope_label",
                "intended_trade_date",
                "provider_source",
                "asof_date",
                "model_id",
                "model_artifact_hash",
                "status",
                "scores",
                "metrics_snapshot",
                "created_at",
                "updated_at",
            )
        )
        if not rows:
            return {
                "archive_key": "",
                "archive_id": None,
                "archived_count": 0,
            }

        provider_counts: dict[str, int] = {}
        status_counts: dict[str, int] = {}
        archived_rows: list[dict[str, Any]] = []
        for row in rows:
            provider = str(row.get("provider_source") or "")
            status = str(row.get("status") or "")
            provider_counts[provider] = provider_counts.get(provider, 0) + 1
            status_counts[status] = status_counts.get(status, 0) + 1
            scores = row.get("scores") or []
            archived_rows.append(
                {
                    "id": row.get("id"),
                    "universe_id": row.get("universe_id"),
                    "scope_hash": row.get("scope_hash"),
                    "scope_label": row.get("scope_label"),
                    "intended_trade_date": row["intended_trade_date"].isoformat(),
                    "provider_source": provider,
                    "asof_date": row["asof_date"].isoformat() if row.get("asof_date") else None,
                    "model_id": row.get("model_id"),
                    "model_artifact_hash": row.get("model_artifact_hash"),
                    "status": status,
                    "scores_count": len(scores) if isinstance(scores, list) else 0,
                    "metrics_snapshot": row.get("metrics_snapshot") or {},
                    "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
                    "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
                }
            )

        archive_key = f"alpha-score-cache-before-{cutoff_date.isoformat()}"
        archive, _ = AlphaMonitoringArchiveModel._default_manager.update_or_create(
            archive_key=archive_key,
            defaults={
                "archive_type": AlphaMonitoringArchiveModel.ARCHIVE_SCORE_CACHE_CLEANUP,
                "cutoff_date": cutoff_date,
                "row_count": len(archived_rows),
                "payload": {
                    "cutoff_date": cutoff_date.isoformat(),
                    "provider_counts": provider_counts,
                    "status_counts": status_counts,
                    "rows": archived_rows,
                },
            },
        )
        return {
            "archive_key": archive.archive_key,
            "archive_id": archive.id,
            "archived_count": archive.row_count,
        }

    def upsert_qlib_cache(
        self,
        *,
        universe_id: str,
        trade_date: date | None = None,
        intended_trade_date: date | None = None,
        asof_date: date | None = None,
        active_model: Any | None = None,
        model_id: str | None = None,
        model_artifact_hash: str | None = None,
        scores_data: list[dict[str, Any]] | None = None,
        scores: list[dict[str, Any]] | None = None,
        status: str = "available",
        metrics_snapshot: dict[str, Any] | None = None,
        pool_scope: AlphaPoolScope | None = None,
        user: Any | None = None,
        overwrite: bool = True,
    ) -> tuple[Any, bool]:
        """Publish one score target. Fallbacks and non-overwriting imports only fill gaps."""

        from .models import AlphaScoreCacheModel

        resolved_trade_date = trade_date or intended_trade_date
        if resolved_trade_date is None:
            raise ValueError("trade_date or intended_trade_date is required")
        if asof_date is None:
            raise ValueError("asof_date is required")

        resolved_model_id = model_id or getattr(active_model, "model_name", "")
        resolved_artifact_hash = model_artifact_hash or getattr(active_model, "artifact_hash", "")
        resolved_scores = scores_data if scores_data is not None else scores
        if resolved_scores is None:
            resolved_scores = []
        if pool_scope is not None and (
            pool_scope.trade_date != resolved_trade_date
            or pool_scope.universe_id != universe_id
            or not scores_in_pool(resolved_scores, pool_scope)
        ):
            raise ValueError("alpha_cache_scope_mismatch")

        scope_hash = pool_scope.scope_hash if pool_scope else None
        scope_label = pool_scope.display_label if pool_scope else None
        scope_metadata = pool_scope.to_dict() if pool_scope else None
        if not scope_metrics_match(
            metrics_snapshot,
            scope_hash=scope_hash,
            scope_label=scope_label,
            scope_metadata=scope_metadata,
        ):
            raise ValueError("alpha_cache_scope_mismatch")
        self._check_personal_scope(
            user=user,
            universe_id=universe_id,
            trade_date=resolved_trade_date,
            model_artifact_hash=resolved_artifact_hash,
            scope_hash=scope_hash,
        )
        fallback = is_qlib_fallback(metrics_snapshot)
        if fallback and not fallback_dates_match(
            metrics_snapshot,
            asof=asof_date,
            target=resolved_trade_date,
            scope_hash=scope_hash,
        ):
            raise ValueError("alpha_cache_fallback_date_invalid")
        using = router.db_for_write(AlphaScoreCacheModel)
        manager = AlphaScoreCacheModel._default_manager.db_manager(using)
        create_only = fallback or not overwrite
        persist = manager.get_or_create if create_only else manager.update_or_create
        with transaction.atomic(using=using):
            # NULL system owners do not contend on the personal unique key.
            # Lock the absent target before the ORM takes its lookup snapshot.
            if user is None and connections[using].vendor == "postgresql":
                target = json.dumps(
                    [
                        "alpha.qlib.system",
                        universe_id,
                        resolved_trade_date.isoformat(),
                        scope_hash,
                        resolved_artifact_hash,
                    ],
                    separators=(",", ":"),
                )
                with connections[using].cursor() as cursor:
                    cursor.execute("SHOW transaction_isolation")
                    if cursor.fetchone()[0] != "read committed":
                        raise DataValidationError("alpha_cache_requires_read_committed")
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [target]
                    )
            return persist(
                user=user,
                scope_hash=scope_hash,
                universe_id=universe_id,
                intended_trade_date=resolved_trade_date,
                provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
                model_artifact_hash=resolved_artifact_hash,
                defaults={
                    "asof_date": asof_date,
                    "model_id": resolved_model_id,
                    "model_artifact_hash": resolved_artifact_hash,
                    "feature_set_id": getattr(active_model, "feature_set_id", None),
                    "label_id": getattr(active_model, "label_id", None),
                    "data_version": getattr(active_model, "data_version", None),
                    "scores": resolved_scores,
                    "status": status,
                    "metrics_snapshot": metrics_snapshot,
                    "user": user,
                    "scope_label": scope_label,
                    "scope_metadata": scope_metadata,
                },
            )

    def get_latest_qlib_cache(
        self,
        *,
        universe_id: str,
        trade_date: date,
        model_artifact_hash: str,
        scope_hash: str | None = None,
    ) -> Any | None:
        """Choose a verified system cache for the requested model, scope and date."""
        from .models import AlphaScoreCacheModel

        candidates = (
            AlphaScoreCacheModel._default_manager.filter(
                user=None,
                universe_id=universe_id,
                scope_hash=scope_hash,
                status__in=READABLE_CACHE_STATUSES,
                provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
                intended_trade_date__lte=trade_date,
                model_artifact_hash=model_artifact_hash,
            )
            .exclude(scores=[])
            .order_by("-intended_trade_date", "-created_at")[:30]
        )
        for row in candidates.iterator(chunk_size=1):
            if self._can_reuse_qlib_scores(row, trade_date):
                return row
        return None

    @staticmethod
    def _can_reuse_qlib_scores(row: Any, trade_date: date) -> bool:
        """Reject a corrupt source even when its invalid rows would be trimmed."""
        return (
            not is_qlib_fallback(row.metrics_snapshot)
            and cache_scope_matches(row)
            and cache_source_date_error(
                row.scores, row.asof_date, row.intended_trade_date, trade_date
            )
            is None
            and all(isinstance(item, dict) for item in row.scores)
        )

    def get_qlib_cache_for_trade_date(
        self,
        *,
        universe_id: str,
        trade_date: date,
        model_artifact_hash: str | None = None,
        scope_hash: str | None = None,
    ) -> Any | None:
        """Return a system Qlib cache for the exact universe, scope and intended date."""
        from .models import AlphaScoreCacheModel

        queryset = AlphaScoreCacheModel._default_manager.filter(
            user=None,
            scope_hash=scope_hash,
            status__in=READABLE_CACHE_STATUSES,
            universe_id=universe_id,
            intended_trade_date=trade_date,
            provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
        )
        if model_artifact_hash:
            queryset = queryset.filter(model_artifact_hash=model_artifact_hash)
        row = queryset.order_by("-created_at").first()
        return row if row is not None and self._can_reuse_qlib_scores(row, trade_date) else None

    def find_broader_qlib_cache_for_scope(
        self,
        *,
        trade_date: date,
        model_artifact_hash: str,
        scope_hash: str | None,
        allowed_codes: set[str],
        limit: int = 30,
    ) -> tuple[Any, list[dict[str, Any]]] | None:
        """Clip a general system cache to the requested account pool, never another pool."""
        from .models import AlphaScoreCacheModel

        if not allowed_codes or not scope_hash:
            return None

        candidates = (
            AlphaScoreCacheModel._default_manager.filter(
                user=None,
                scope_hash=None,
                status__in=READABLE_CACHE_STATUSES,
                provider_source=AlphaScoreCacheModel.PROVIDER_QLIB,
                intended_trade_date__lte=trade_date,
                model_artifact_hash=model_artifact_hash,
            )
            .exclude(scores=[])
            .order_by("-asof_date", "-intended_trade_date", "-created_at")[:limit]
        )
        for broader_cache in candidates.iterator(chunk_size=1):
            if not self._can_reuse_qlib_scores(broader_cache, trade_date):
                continue
            filtered_scores: list[dict[str, Any]] = []
            for raw_score in broader_cache.scores:
                score_item = dict(raw_score)
                normalized_code = normalize_stock_code(score_item.get("code"))
                if normalized_code and normalized_code in allowed_codes:
                    score_item["code"] = normalized_code
                    filtered_scores.append(score_item)
            if filtered_scores:
                return broader_cache, filtered_scores
        return None


class AlphaAlertRepository:
    """ORM-backed access to alpha alert rows."""

    def get_open_alert(self, *, alert_type: str) -> Any | None:
        from .models import AlphaAlertModel

        return AlphaAlertModel._default_manager.filter(
            alert_type=alert_type,
            is_resolved=False,
        ).first()

    def list_recent_alerts(self, *, limit: int = 20) -> list[Any]:
        """Return recent alpha alerts for operational pages."""
        from .models import AlphaAlertModel

        return list(AlphaAlertModel._default_manager.order_by("-created_at")[:limit])

    def create_alert(
        self,
        *,
        alert_type: str,
        severity: str,
        title: str,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        from .models import AlphaAlertModel

        return AlphaAlertModel._default_manager.create(
            alert_type=alert_type,
            severity=severity,
            title=title,
            message=message,
            metadata=metadata,
        )

    def update_alert(
        self,
        *,
        alert_id: int,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        from .models import AlphaAlertModel

        return (
            AlphaAlertModel._default_manager.filter(id=alert_id).update(
                message=message,
                metadata=metadata,
            )
            > 0
        )
