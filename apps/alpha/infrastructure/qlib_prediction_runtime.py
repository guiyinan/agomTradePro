"""Qlib prediction, cache reuse, and scope inference runtime helpers."""

from __future__ import annotations

import gc
import logging
import os
import pickle
from collections.abc import Callable, Iterator
from datetime import date
from math import isfinite
from typing import Any, TypedDict, cast

from apps.alpha.application.task_outcome_contracts import stale_prediction_metadata
from apps.alpha.domain.entities import AlphaPoolScope, normalize_stock_code
from apps.alpha.infrastructure.providers import AlphaScoreCacheRepository
from apps.alpha.infrastructure.qlib_runtime_init import (
    _build_outdated_qlib_reason,
    _get_runtime_qlib_config,
    _initialize_qlib_runtime,
    _install_qlib_pandas_compat,
    _make_json_safe,
    _normalize_qlib_instrument_list,
    _normalize_qlib_region,
    _require_usable_qlib_runtime,
    _resolve_qlib_handler_class,
    _resolve_qlib_model_path,
    _resolve_qlib_stock_list,
)
from apps.alpha.infrastructure.qlib_runtime_lock import qlib_runtime_lock
from apps.alpha.infrastructure.qlib_scope_evidence import read_scope_suspensions
from apps.alpha.infrastructure.scientific_runtime import get_pandas
from core.exceptions import DataFetchError, DataValidationError

logger = logging.getLogger(__name__)


class QlibScorePayload(TypedDict):
    """One normalized Qlib prediction score persisted to cache."""

    code: str
    score: float
    rank: int
    factors: dict[str, Any]
    source: str
    confidence: None
    asof_date: str
    intended_trade_date: str
    universe_id: str


def get_alpha_score_cache_repository() -> AlphaScoreCacheRepository:
    """Return the concrete Alpha score cache repository."""
    return AlphaScoreCacheRepository()


def _upsert_qlib_cache(
    active_model: Any,
    universe_id: str,
    trade_date: date,
    asof_date: date,
    scores_data: list[QlibScorePayload] | list[dict[str, Any]],
    status: str,
    metrics_snapshot: dict[str, Any] | None = None,
    pool_scope: Any = None,
) -> tuple[Any, bool]:
    """Persist a qlib cache row for the active model."""
    metadata = dict(metrics_snapshot or {})
    if pool_scope is not None and status == "available":
        suspended = read_scope_suspensions(
            str(_get_runtime_qlib_config()["provider_uri"]),
            asof_date,
            list(pool_scope.instrument_codes),
        )
        if suspended:
            metadata.update(
                verified_suspended_codes=sorted(suspended),
                suspended_last_observed=suspended,
                requested_instrument_count=len(pool_scope.instrument_codes),
                eligible_instrument_count=len(pool_scope.instrument_codes) - len(suspended),
            )
    return get_alpha_score_cache_repository().upsert_qlib_cache(
        universe_id=universe_id,
        trade_date=trade_date,
        asof_date=asof_date,
        active_model=active_model,
        scores_data=cast(list[dict[str, Any]], _make_json_safe(scores_data)),
        status=status,
        metrics_snapshot=cast(
            dict[str, Any] | None,
            _make_json_safe(metadata),
        ),
        pool_scope=pool_scope,
    )


def _normalize_reused_scores(
    scores_data: list[dict[str, Any]],
    top_n: int,
) -> list[dict[str, Any]]:
    """Keep score payloads JSON-safe and re-rank after truncation."""
    normalized_scores: list[dict[str, Any]] = []
    for index, raw_score in enumerate(scores_data[:top_n], start=1):
        score_item = dict(raw_score)
        score_item["rank"] = index
        score_item["source"] = "qlib"
        score_item["confidence"] = None
        normalized_scores.append(score_item)
    return normalized_scores


def _reuse_latest_qlib_cache(
    active_model: Any,
    universe_id: str,
    trade_date: date,
    top_n: int,
    failure_reason: str,
    pool_scope: AlphaPoolScope | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Forward-fill the latest qlib cache into today's active model slot when fresh inference fails."""
    cache_repository = get_alpha_score_cache_repository()
    latest_cache = cache_repository.get_latest_qlib_cache(
        universe_id=universe_id,
        trade_date=trade_date,
        model_artifact_hash=active_model.artifact_hash,
        scope_hash=getattr(pool_scope, "scope_hash", None),
    )
    reused_scores_data: list[dict[str, Any]] | None = None
    if latest_cache is not None and latest_cache.intended_trade_date == trade_date:
        # This is the target itself. Only a different, general pool can seed a same-day copy.
        raise DataValidationError(code="QLIB_FALLBACK_TARGET_EXISTS")
    if pool_scope is not None and not pool_scope.allows_broader_cache:
        return None
    if latest_cache is None and pool_scope is not None:
        broader_cache_result = _find_broader_qlib_cache_for_scope(
            active_model=active_model,
            trade_date=trade_date,
            top_n=top_n,
            pool_scope=pool_scope,
        )
        if broader_cache_result is not None:
            latest_cache, reused_scores_data = broader_cache_result
    if latest_cache is None:
        return None

    scores_data = reused_scores_data or _normalize_reused_scores(latest_cache.scores or [], top_n)
    if not scores_data:
        return None

    metrics_snapshot = dict(latest_cache.metrics_snapshot or {})
    if extra_metadata:
        metrics_snapshot.update(extra_metadata)
    metrics_snapshot.update(
        {
            "fallback_mode": "forward_fill_latest_qlib_cache",
            "fallback_reason": failure_reason,
            "fallback_source_trade_date": latest_cache.intended_trade_date.isoformat(),
            "fallback_source_asof_date": latest_cache.asof_date.isoformat(),
        }
    )
    if reused_scores_data is not None:
        # A validated general source can explicitly store null scope fields.
        # The clipped cache gets its identity from the target pool instead.
        for field in ("scope_hash", "scope_label", "scope_metadata"):
            metrics_snapshot.pop(field, None)
        metrics_snapshot.update(
            {
                "scope_fallback": True,
                "scope_fallback_universe_id": latest_cache.universe_id,
                "scope_fallback_reason": (
                    f"账户池专属 Qlib cache 缺失，已使用 {latest_cache.universe_id} "
                    "的最近缓存并按当前账户池成分裁剪。"
                ),
            }
        )
    if latest_cache.asof_date < trade_date:
        metrics_snapshot.update(stale_prediction_metadata())

    _, created = _upsert_qlib_cache(
        active_model=active_model,
        universe_id=universe_id,
        trade_date=trade_date,
        asof_date=latest_cache.asof_date,
        scores_data=scores_data,
        status="degraded",
        metrics_snapshot=metrics_snapshot,
        pool_scope=pool_scope,
    )
    if not created:
        raise DataValidationError(code="QLIB_FALLBACK_TARGET_EXISTS")

    return {
        **(extra_metadata or {}),
        "status": "success",
        "cache_status": "degraded",
        "fallback_used": True,
        "universe_id": universe_id,
        "trade_date": trade_date.isoformat(),
        "cache_created": created,
        "stock_count": len(scores_data),
        "model_artifact_hash": active_model.artifact_hash,
        "fallback_source_trade_date": latest_cache.intended_trade_date.isoformat(),
        "fallback_source_asof_date": latest_cache.asof_date.isoformat(),
        "scope_fallback_universe_id": (
            latest_cache.universe_id if reused_scores_data is not None else None
        ),
    }


def _find_broader_qlib_cache_for_scope(
    *,
    active_model: Any,
    trade_date: date,
    top_n: int,
    pool_scope: AlphaPoolScope,
) -> tuple[Any, list[dict[str, Any]]] | None:
    """Find a broader qlib cache row and trim it to the current scoped instrument set."""
    if not pool_scope.allows_broader_cache:
        return None
    scope_codes = {
        normalize_stock_code(raw_code)
        for raw_code in getattr(pool_scope, "instrument_codes", ()) or ()
        if normalize_stock_code(raw_code)
    }
    if not scope_codes:
        return None

    broader_cache_result = get_alpha_score_cache_repository().find_broader_qlib_cache_for_scope(
        trade_date=trade_date,
        model_artifact_hash=active_model.artifact_hash,
        scope_hash=getattr(pool_scope, "scope_hash", None),
        allowed_codes=scope_codes,
    )
    if broader_cache_result is not None:
        broader_cache, filtered_scores = broader_cache_result
        normalized_scores = _normalize_reused_scores(filtered_scores, top_n)
        if normalized_scores:
            return broader_cache, normalized_scores
    return None


_DEFAULT_PREDICTION_BATCH_SIZE = 500


def _resolve_prediction_batch_size() -> int:
    """Return the bounded Qlib instrument batch size for one inference task."""
    raw_value = os.getenv(
        "QLIB_PREDICTION_BATCH_SIZE",
        str(_DEFAULT_PREDICTION_BATCH_SIZE),
    )
    try:
        batch_size = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("QLIB_PREDICTION_BATCH_SIZE must be an integer") from exc
    if not 1 <= batch_size <= 5000:
        raise RuntimeError("QLIB_PREDICTION_BATCH_SIZE must be between 1 and 5000")
    return batch_size


def _iter_prediction_batches(
    stock_list: list[str],
    batch_size: int,
) -> Iterator[list[str]]:
    """Yield independent instrument batches without retaining prior batches."""
    for offset in range(0, len(stock_list), batch_size):
        yield stock_list[offset : offset + batch_size]


def _extract_prediction_series(prediction: Any, pandas_module: Any) -> Any:
    """Extract the latest score series from a supported Qlib prediction value."""
    if isinstance(prediction, pandas_module.DataFrame):
        if prediction.empty:
            raise RuntimeError("预测结果为空")
        if isinstance(prediction.index, pandas_module.MultiIndex):
            latest_date = prediction.index.get_level_values(0).max()
            latest_prediction = prediction.xs(latest_date, level=0)
            if isinstance(latest_prediction, pandas_module.DataFrame):
                return latest_prediction.iloc[:, 0]
            return latest_prediction
        return prediction.iloc[:, 0] if prediction.shape[1] else prediction.iloc[-1]
    if isinstance(prediction, pandas_module.Series):
        return prediction
    if isinstance(prediction, dict):
        return pandas_module.Series(prediction)
    raise RuntimeError(f"不支持的预测结果类型: {type(prediction)}")


def _execute_qlib_prediction(
    active_model: Any,
    universe_id: str,
    trade_date: date,
    top_n: int,
    pool_scope: Any = None,
    outdated_reason_builder: Callable[[date], str | None] | None = None,
) -> list[QlibScorePayload]:
    """Read one coherent feature generation, excluding simultaneous builds."""
    if isinstance(top_n, bool) or not 1 <= top_n <= 5000:
        raise ValueError("top_n must be between 1 and 5000")
    config = _get_runtime_qlib_config()
    if not config.get("enabled"):
        raise RuntimeError("Qlib 未启用，无法执行实时预测")
    _require_usable_qlib_runtime(config)
    with qlib_runtime_lock(str(config["provider_uri"]), read_only=True):
        return _execute_qlib_prediction_locked(
            active_model,
            universe_id,
            trade_date,
            top_n,
            pool_scope,
            outdated_reason_builder,
            runtime_config=config,
        )


def _execute_qlib_prediction_locked(
    active_model: Any,
    universe_id: str,
    trade_date: date,
    top_n: int,
    pool_scope: AlphaPoolScope | None = None,
    outdated_reason_builder: Callable[[date], str | None] | None = None,
    *,
    runtime_config: dict[str, Any] | None = None,
) -> list[QlibScorePayload]:
    """
    执行 Qlib 预测

    Args:
        active_model: 激活的模型实例
        universe_id: 股票池标识
        trade_date: 交易日期
        top_n: 返回前 N 只

    Returns:
        评分数据列表
    """
    if isinstance(top_n, bool) or not 1 <= top_n <= 5000:
        raise ValueError("top_n must be between 1 and 5000")
    if pool_scope is not None and not pool_scope.instrument_codes:
        raise DataFetchError("Empty scoped Qlib universe", code="MODEL_MARKET_SCOPE_INCOMPLETE")

    outdated_reason = (outdated_reason_builder or _build_outdated_qlib_reason)(trade_date)
    if outdated_reason:
        raise RuntimeError(outdated_reason)

    try:
        # 尝试导入 Qlib
        pd = cast(Callable[[], Any], get_pandas)()
        import qlib
        from qlib.data import D
        from qlib.data.dataset import DatasetH

        # 获取 Qlib 配置（优先从数据库读取）
        qlib_config = runtime_config if runtime_config is not None else _get_runtime_qlib_config()

        if not qlib_config.get("enabled"):
            raise RuntimeError("Qlib 未启用，无法执行实时预测")
        _require_usable_qlib_runtime(qlib_config)

        _install_qlib_pandas_compat()

        provider_uri = str(qlib_config["provider_uri"])
        region = _normalize_qlib_region(qlib_config.get("region", "CN"))

        # Qlib state is process-global; rebind when the typed runtime path/region changes.
        _initialize_qlib_runtime(
            provider_uri=provider_uri,
            region=region,
            qlib_module=qlib,
        )
        logger.info("Qlib 已绑定: provider=%s, region=%s", provider_uri, region)

        # 加载模型
        model_path = _resolve_qlib_model_path(active_model, qlib_config)
        if not model_path.exists():
            logger.error(f"模型文件不存在: {model_path}")
            raise RuntimeError(f"模型文件不存在: {model_path}")

        with model_path.open("rb") as f:
            model = pickle.load(f)
        if not callable(getattr(model, "predict", None)):
            raise RuntimeError("Qlib 模型不支持 predict()")

        if pool_scope is not None:
            stock_list = _normalize_qlib_instrument_list(list(pool_scope.instrument_codes))
            current = set(
                _resolve_qlib_stock_list(
                    D,
                    universe_id="all",
                    start_time=trade_date.isoformat(),
                    end_time=trade_date.isoformat(),
                )
            )
            missing = set(stock_list) - current
            verified_suspensions = read_scope_suspensions(
                provider_uri,
                trade_date,
                [normalize_stock_code(code) or code for code in stock_list],
            )
            excluded = {
                code
                for code in missing
                if (normalize_stock_code(code) or code) in verified_suspensions
            }
            missing -= excluded
            if missing:
                raise DataFetchError(
                    "Scoped Qlib data does not cover the requested prediction date",
                    code="MODEL_MARKET_SCOPE_INCOMPLETE",
                    details={"requested": len(stock_list), "missing": len(missing)},
                )
            if excluded:
                logger.warning("Qlib verified full-day suspension exclusions: %s", sorted(excluded))
                stock_list = [code for code in stock_list if code not in excluded]
        else:
            stock_list = _resolve_qlib_stock_list(
                D,
                universe_id=universe_id,
                start_time=trade_date.isoformat(),
                end_time=trade_date.isoformat(),
            )
        if not stock_list:
            raise RuntimeError(f"股票池 {universe_id} 无可用成分股")

        handler_cls = _resolve_qlib_handler_class(getattr(active_model, "feature_set_id", None))

        try:
            score_by_code: dict[str, QlibScorePayload] = {}
            batch_size = _resolve_prediction_batch_size()
            total_batches = (len(stock_list) + batch_size - 1) // batch_size
            for batch_number, instrument_batch in enumerate(
                _iter_prediction_batches(stock_list, batch_size),
                1,
            ):
                logger.info(
                    "Qlib 预测分片: universe=%s, batch=%s/%s, instruments=%s",
                    universe_id,
                    batch_number,
                    total_batches,
                    len(instrument_batch),
                )
                handler: Any | None = None
                dataset: Any | None = None
                prediction: Any | None = None
                scores_series: Any | None = None
                try:
                    # 当前 qlib 版本要求通过 DatasetH 进行预测，而不是直接将 handler 传给模型。
                    handler = handler_cls(
                        start_time=f"{trade_date.year - 1}-01-01",
                        end_time=trade_date.isoformat(),
                        fit_start_time=f"{trade_date.year - 1}-01-01",
                        fit_end_time=trade_date.isoformat(),
                        instruments=instrument_batch,
                    )
                    dataset = DatasetH(
                        handler=handler,
                        segments={"test": (pd.Timestamp(trade_date), pd.Timestamp(trade_date))},
                    )
                    prediction = model.predict(dataset)
                    scores_series = _extract_prediction_series(prediction, pd)

                    for stock, pred_score in scores_series.items():
                        if pd.notna(pred_score):
                            normalized_code = normalize_stock_code(stock) or str(stock)
                            numeric_score = float(pred_score)
                            if not isfinite(numeric_score):
                                continue
                            candidate = QlibScorePayload(
                                code=normalized_code,
                                score=numeric_score,
                                rank=0,
                                factors={},
                                source="qlib",
                                # The regression model returns a score only.
                                confidence=None,
                                asof_date=trade_date.isoformat(),
                                intended_trade_date=trade_date.isoformat(),
                                universe_id=universe_id,
                            )
                            existing = score_by_code.get(normalized_code)
                            if existing is None or numeric_score > existing["score"]:
                                score_by_code[normalized_code] = candidate
                finally:
                    # DatasetH/handler retain large pandas frames until released;
                    # explicitly collect before constructing the next batch.
                    del scores_series, prediction, dataset, handler
                    gc.collect()

            scores_data = list(score_by_code.values())
            if not scores_data:
                raise RuntimeError(f"预测结果不包含有限评分: {universe_id}@{trade_date}")

            # 按评分排序
            scores_data.sort(key=lambda item: item["score"], reverse=True)

            # 更新排名
            for i, score in enumerate(scores_data[:top_n], 1):
                score["rank"] = i

            logger.info(f"Qlib 预测成功: {universe_id}@{trade_date}, 共 {len(scores_data)} 只股票")
            return scores_data[:top_n]

        except Exception as handler_error:
            logger.error(f"数据处理器或预测失败: {handler_error}", exc_info=True)
            raise RuntimeError(f"Qlib 预测失败: {handler_error}") from handler_error

    except DataFetchError:
        raise
    except ImportError as e:
        logger.error(f"Qlib 未安装，无法进行预测: {e}")
        raise RuntimeError("Qlib 未安装。请安装 qlib: pip install pyqlib") from e

    except Exception as e:
        logger.error(f"Qlib 预测失败: {e}", exc_info=True)
        raise RuntimeError(f"Qlib 预测失败: {e}") from e


upsert_qlib_cache = _upsert_qlib_cache
normalize_reused_scores = _normalize_reused_scores
reuse_latest_qlib_cache = _reuse_latest_qlib_cache
find_broader_qlib_cache_for_scope = _find_broader_qlib_cache_for_scope
execute_qlib_prediction = _execute_qlib_prediction
