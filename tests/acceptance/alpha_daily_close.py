"""Verify one scheduled CSI 300 close from three existing JSON responses, offline."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

Row = dict[str, Any]
DAILY = ("alpha.qlib_daily_inference", "apps.alpha.application.tasks.qlib_daily_inference")
PREDICT = ("apps.alpha.application.tasks.qlib_predict_scores",)


class EvidenceMissing(ValueError):
    """The supplied snapshots cannot establish the outcome of this particular run."""


class UpdateFailed(ValueError):
    """A recorded stage failed the scheduled close requirements."""


def _object(value: object, stage: str) -> Row:
    if not isinstance(value, dict):
        raise EvidenceMissing(stage)
    return value


def _rows(data: Row, key: str) -> list[Row]:
    rows = data.get(key)
    if not isinstance(rows, list):
        raise EvidenceMissing(key)
    return [_object(row, key) for row in rows]


def _expect(row: Row, stage: str, **fields: object) -> None:
    for name, expected in fields.items():
        if name not in row:
            raise EvidenceMissing(f"{stage}.{name}")
        # JSON true is not a count of one.
        if type(row[name]) is not type(expected) or row[name] != expected:
            raise UpdateFailed(f"{stage}.{name}")


def _positive(row: Row, stage: str, field: str) -> int:
    if field not in row:
        raise EvidenceMissing(f"{stage}.{field}")
    value = row[field]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise UpdateFailed(f"{stage}.{field}")
    return value


def _task(tasks: list[Row], stage: str, task_id: object, names: tuple[str, ...]) -> Row:
    if not isinstance(task_id, str) or not task_id.strip():
        raise EvidenceMissing(f"{stage}.task_id")
    matches = [row for row in tasks if row.get("task_id") == task_id]
    if len(matches) != 1 or matches[0].get("task_name") not in names:
        raise EvidenceMissing(f"{stage}.task_id")
    task = matches[0]
    _expect(task, stage, status="success")
    result = _object(task.get("result"), f"{stage}.result")
    _expect(result, stage, outcome="success", failed=0, universe_id="csi300")
    if result.get("must_not_use_for_decision") or result.get("fallback_mode"):
        raise UpdateFailed(f"{stage}.fallback")
    return result


def _check_refresh(refresh: Row, qlib: Row, day: str) -> None:
    _expect(
        refresh,
        "refresh",
        status="success",
        universes=["csi300"],
        requested_target_date=day,
        effective_target_date=day,
        latest_local_date_after=day,
    )
    _positive(refresh, "refresh", "feature_series_written")
    suspended = refresh.get("suspended_codes")
    if not isinstance(suspended, list) or not all(
        isinstance(x, str) and x.strip() for x in suspended
    ):
        raise EvidenceMissing("refresh.suspended_codes")
    if (
        len(set(suspended)) != len(suspended)
        or _positive(refresh, "refresh", "stock_count") + len(suspended) != 300
    ):
        raise UpdateFailed("refresh.coverage")
    local = _object(qlib.get("local_data_status"), "qlib.local_data_status")
    _expect(local, "qlib", local_data_error=None, latest_trade_date=day)


def _check_page(page: Row, day: str, model: str, size: int) -> None:
    _expect(_object(page.get("pool"), "page.pool"), "page", universe_id="csi300")
    meta = _object(page.get("meta"), "page.meta")
    _expect(
        meta,
        "page",
        alpha_scope="general",
        research_only=True,
        provider_source="qlib",
        status="available",
        freshness_status="fresh",
        is_degraded=False,
        latest_available_qlib_result=True,
        requested_trade_date=day,
        effective_asof_date=day,
    )
    if meta.get("model_hash") and meta["model_hash"] != model:
        raise UpdateFailed("page.model_hash")
    _expect(_object(page.get("contract"), "page.contract"), "page", must_not_use_for_decision=True)
    _expect(page, "page", top_n=10, count=min(10, size))
    items = _rows(page, "items")
    if len(items) != page["count"]:
        raise UpdateFailed("page.items.count")
    codes: set[str] = set()
    for rank, row in enumerate(items, 1):
        _expect(row, f"items[{rank}]", rank=rank, asof_date=day)
        # The visible explanation can still quote yesterday despite fresh structured fields.
        summary = row.get("buy_reason_summary")
        if not isinstance(summary, str):
            raise EvidenceMissing(f"items[{rank}].buy_reason_summary")
        if set(re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", summary)) != {day}:
            raise UpdateFailed(f"items[{rank}].buy_reason_summary")
        code, score = row.get("code"), row.get("alpha_score")
        if not isinstance(code, str) or not code.strip() or code in codes:
            raise UpdateFailed(f"items[{rank}].code")
        codes.add(code)
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or (isinstance(score, float) and not math.isfinite(score))
        ):
            raise UpdateFailed(f"items[{rank}].alpha_score")


def check_close(day: str, daily_id: str, *, ops: Row, qlib: Row, page: Row) -> None:
    """Require the named dispatch, its child, the active general cache and all visible rows."""
    tasks = _rows(ops, "recent_tasks")
    daily = _task(tasks, "daily", daily_id, DAILY)
    _expect(daily, "daily", status="queued", trade_date=day, requested=2, succeeded=2, stored=0)
    _check_refresh(_object(daily.get("refresh_result"), "refresh"), qlib, day)
    size = _positive(daily, "daily", "top_n")
    model = _object(ops.get("active_model"), "active_model").get("artifact_hash")
    if not isinstance(model, str) or not model.strip():
        raise EvidenceMissing("active_model.artifact_hash")
    child = _task(tasks, "prediction", daily.get("task_id"), PREDICT)
    _expect(
        child,
        "prediction",
        status="success",
        requested=1,
        succeeded=1,
        stored=1,
        trade_date=day,
        requested_trade_date=day,
        effective_trade_date=day,
        trade_date_adjusted=False,
        qlib_data_latest_date=day,
        model_artifact_hash=model,
        scope_hash=None,
        stock_count=size,
    )
    caches = [
        row
        for row in _rows(ops, "recent_caches")
        if row.get("universe_id") == "csi300"
        and row.get("intended_trade_date") == day
        and row.get("model_artifact_hash") == model
        and row.get("scope_hash", "") is None
    ]
    if len(caches) != 1:
        raise EvidenceMissing("cache.identity")
    _expect(caches[0], "cache", status="available", asof_date=day, score_count=size)
    _check_page(page, day, model, size)


def _load(path: Path, stage: str) -> Row:
    try:
        envelope = _object(json.loads(path.read_text(encoding="utf-8-sig")), stage)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceMissing(stage) from exc
    if envelope.get("success") is not True:
        raise EvidenceMissing(f"{stage}.response")
    return _object(envelope.get("data"), f"{stage}.data")


def main(argv: list[str] | None = None) -> int:
    """Return 0 for matched evidence, 1 for a failed update and 2 for missing evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trade_date", type=date.fromisoformat)
    parser.add_argument("daily_task_id")
    for name in ("ops", "qlib", "page"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args(argv)
    try:
        check_close(
            args.trade_date.isoformat(),
            args.daily_task_id,
            ops=_load(args.ops, "ops"),
            qlib=_load(args.qlib, "qlib"),
            page=_load(args.page, "page"),
        )
    except EvidenceMissing as exc:
        print(f"INCOMPLETE {exc}", file=sys.stderr)
        return 2
    except UpdateFailed as exc:
        print(f"FAILED {exc}", file=sys.stderr)
        return 1
    print(f"PASS {args.trade_date} csi300 close snapshots")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
