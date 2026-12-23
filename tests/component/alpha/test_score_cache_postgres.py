"""Exercise first writes through separate PostgreSQL connections."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from django.db import connection, transaction

from apps.alpha.infrastructure.models import AlphaScoreCacheModel
from apps.alpha.infrastructure.repositories import AlphaScoreCacheRepository
from core.exceptions import DataValidationError

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="PostgreSQL locking required"),
]
DAY = date(2026, 12, 1)


def _write(day: date, fallback: bool) -> tuple[int, bool]:
    source = day - timedelta(days=1)
    row, created = AlphaScoreCacheRepository().upsert_qlib_cache(
        universe_id="offline",
        trade_date=day,
        model_artifact_hash="demo",
        asof_date=source if fallback else day,
        scores_data=[{"code": "000001", "score": float(not fallback)}],
        status="degraded" if fallback else "available",
        metrics_snapshot=(
            {
                "fallback_source_trade_date": source.isoformat(),
                "fallback_source_asof_date": source.isoformat(),
                "fallback_mode": "forward_fill_latest_qlib_cache",
            }
            if fallback
            else {}
        ),
    )
    return row.pk, created


def _other_writer(day: date, fallback: bool, ids: Queue[int]) -> tuple[int, bool]:
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '12s'")
            cursor.execute("SELECT pg_backend_pid()")
            ids.put(cursor.fetchone()[0])
            return _write(day, fallback)
    finally:
        connection.close()


@pytest.mark.parametrize("first", [False, True])
@pytest.mark.parametrize("second", [False, True])
def test_system_score_first_writes_share_one_target(first: bool, second: bool) -> None:
    ids: Queue[int] = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            pk, created = _write(DAY, first)
            assert created
            future = pool.submit(_other_writer, DAY, second, ids)
            pid = ids.get(timeout=10)
            deadline = monotonic() + 6
            while not future.done() and monotonic() < deadline:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                if cursor.fetchone()[0]:
                    break
                sleep(0.025)
            else:
                pytest.fail("competing writer did not wait for the uncommitted target")
        assert future.result(timeout=15) == (pk, False)

    row = AlphaScoreCacheModel.objects.get(intended_trade_date=DAY)
    assert row.status == ("degraded" if first and second else "available")
    exact = AlphaScoreCacheRepository().get_qlib_cache_for_trade_date(
        universe_id="offline", trade_date=DAY, model_artifact_hash="demo"
    )
    assert exact == (None if first and second else row)


def test_other_date_progresses_and_aborted_target_can_be_retried() -> None:
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            _write(DAY, True)
            other = pool.submit(_other_writer, DAY + timedelta(days=1), False, Queue())
            assert other.result(timeout=10)[1]
            transaction.set_rollback(True)
        assert pool.submit(_other_writer, DAY, False, Queue()).result(timeout=10)[1]
    assert AlphaScoreCacheModel.objects.filter(status="available").count() == 2


def test_fixed_snapshot_cannot_publish_a_system_score() -> None:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(DataValidationError, match="alpha_cache_requires_read_committed"):
            _write(DAY, False)
    assert not AlphaScoreCacheModel.objects.exists()
