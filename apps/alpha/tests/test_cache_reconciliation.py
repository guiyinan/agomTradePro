"""Local contracts for historical Qlib rows and the system bootstrap writer."""

import json
from datetime import date, timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.alpha.domain.entities import AlphaPoolScope
from apps.alpha.infrastructure.models import AlphaScoreCacheModel
from apps.alpha.management.commands import bootstrap_alpha_cold_start as bootstrap
from tests.support.alpha_cache_queries import select_only

DAY = date(2026, 7, 24)
SCORE = {"code": "000001.SZ", "score": 0.7, "rank": 1}
pytestmark = pytest.mark.django_db


def _row(**changes):
    values = {
        "provider_source": "qlib",
        "universe_id": "csi300",
        "model_artifact_hash": "artifact",
        "model_id": "test-model",
        "intended_trade_date": DAY,
        "asof_date": DAY,
        "scores": [dict(SCORE)],
        "status": "available",
    }
    return AlphaScoreCacheModel.objects.create(**{**values, **changes})


@pytest.fixture
def predict(monkeypatch):
    active = SimpleNamespace(
        model_path="unused",
        artifact_hash="artifact",
        model_name="test-model",
        feature_set_id="features",
        label_id="label",
        data_version="sample",
    )
    monkeypatch.setattr(
        bootstrap.QlibModelRegistryModel._default_manager,
        "filter",
        lambda **kw: SimpleNamespace(first=lambda: active),
    )
    prediction = Mock(return_value=[{**SCORE, "score": 0.2, "asof_date": DAY.isoformat()}])
    monkeypatch.setattr(bootstrap, "_execute_qlib_prediction", prediction)
    return prediction


def _bootstrap(overwrite):
    out = StringIO()
    call_command(
        "bootstrap_alpha_cold_start",
        trade_date=DAY.isoformat(),
        universes="csi300",
        overwrite=overwrite,
        stdout=out,
    )
    return out.getvalue()


@pytest.mark.parametrize("overwrite", [False, True])
@pytest.mark.parametrize("existing", ["personal", "scoped"])
def test_bootstrap_only_targets_general_system_cache(
    django_user_model, predict, overwrite, existing
):
    other = _row(
        **(
            {"user": django_user_model.objects.create_user(username="owner")}
            if existing == "personal"
            else {"scope_hash": "another-scope"}
        )
    )
    before = other.updated_at
    assert "applied=1" in _bootstrap(overwrite)
    other.refresh_from_db()
    assert other.updated_at == before and other.scores == [SCORE]
    system = AlphaScoreCacheModel.objects.get(user=None, scope_hash=None)
    assert system.scores == predict.return_value
    assert "skipped=1" in _bootstrap(False)
    assert "applied=1" in _bootstrap(True)
    assert predict.call_count == 2
    assert AlphaScoreCacheModel.objects.count() == 2


@pytest.mark.parametrize("overwrite", [False, True])
def test_bootstrap_honors_overwrite_when_scores_arrive_during_prediction(predict, overwrite):
    def finish_prediction(**kwargs):
        _row()
        return predict.return_value

    predict.side_effect = finish_prediction
    output = _bootstrap(overwrite)
    row = AlphaScoreCacheModel.objects.get()
    assert row.scores == (predict.return_value if overwrite else [SCORE])
    assert f"applied={int(overwrite)}, skipped={int(not overwrite)}" in output


def test_bootstrap_default_day_uses_django_local_date(monkeypatch, predict):
    monkeypatch.setattr(bootstrap.timezone, "localdate", lambda: DAY)
    call_command("bootstrap_alpha_cold_start", stdout=StringIO())
    assert predict.call_args.kwargs["trade_date"] == DAY
    assert AlphaScoreCacheModel.objects.get().intended_trade_date == DAY


def test_bootstrap_rejects_conflicting_dates_before_overwrite(predict):
    original = _row()
    predict.return_value.append({"code": "600519.SH", "asof_date": "2026-07-25"})
    with select_only():
        message = _bootstrap(True)
    assert "applied=0" in message and "skipped=1" in message
    assert "alpha_cache_source_date_conflict" in message
    original.refresh_from_db()
    assert original.scores == [SCORE]


def _report(**options):
    out = StringIO()
    with select_only(expected_count=1):
        call_command(
            "reconcile_alpha_score_cache", trade_date=DAY.isoformat(), stdout=out, **options
        )
    return json.loads(out.getvalue())


def test_reconciliation_is_bounded_private_and_read_only(django_user_model):
    _row(provider_source="simple")
    _row(intended_trade_date=DAY - timedelta(days=1))
    owner = django_user_model.objects.create_user(username="secret-owner")
    _row(user=owner)
    first = _row()
    second = _row(scores=[SCORE, {**SCORE, "code": "600519.SH", "asof_date": "2026-07-25"}])
    _row(universe_id="private-label", scores=[])
    page = _report(limit=2)
    assert page == _report(limit=2)
    assert page["has_more"] and page["next_after_id"] == first.pk
    assert page["scanned"] == 2 and page["personal"] == 1 and page["system"] == 1
    assert page["findings"] == [{"id": first.pk, "reasons": ["duplicate_system_target"]}]
    last = _report(limit=2, after_id=first.pk)
    assert last["scanned"] == 2 and not last["has_more"] and last["next_after_id"] is None
    assert last["findings"][0]["id"] == second.pk
    assert set(last["findings"][0]["reasons"]) == {
        "duplicate_system_target",
        "alpha_cache_source_date_conflict",
    }
    assert last["reason_counts"]["scores_missing_or_invalid"] == 1
    assert _report(after_id=last["findings"][-1]["id"])["outcome"] == "empty"
    for secret in ("secret-owner", "private-label", "000001.SZ", "artifact", "600519.SH"):
        assert secret not in json.dumps([page, last])


def test_legacy_private_bootstrap_and_non_numeric_scores_need_review(django_user_model):
    owner = django_user_model.objects.create_user(username="original-owner")
    _row(user=owner, metrics_snapshot={"bootstrap_source": "bootstrap_alpha_cold_start"})
    _row(scores=[{**SCORE, "score": "nan"}])
    _row(universe_id="separate", scores=[{**SCORE, "score": False}])
    _row(
        universe_id="blocked",
        status="available",
        metrics_snapshot={
            "fallback_source_trade_date": "2026-07-23",
            "fallback_source_asof_date": "2026-07-23",
        },
    )
    assert _report()["reason_counts"] == {
        "bootstrap_target_mismatch": 1,
        "scores_missing_or_invalid": 2,
        "fallback_origin_unverified": 1,
        "fallback_date_invalid": 1,
        "fallback_not_blocked": 1,
    }


def test_historical_fallback_never_claims_verified_origin_from_matching_dates():
    row = _row(
        status="degraded",
        asof_date=DAY - timedelta(days=1),
        metrics_snapshot={
            "fallback_mode": "forward_fill_latest_qlib_cache",
            "fallback_source_asof_date": "2026-07-23",
            "fallback_source_trade_date": "2026-07-23",
            "must_not_use_for_decision": True,
            "fallback_reason": "private-error",
        },
    )
    report = _report()
    assert report["outcome"] == "review"
    assert report["findings"] == [{"id": row.pk, "reasons": ["fallback_origin_unverified"]}]
    assert "private-error" not in str(report)
    row.metrics_snapshot.update(
        fallback_source_trade_date="2026-07-25", must_not_use_for_decision=False
    )
    row.status = "available"
    row.save()
    assert set(_report()["reason_counts"]) == {
        "fallback_origin_unverified",
        "fallback_date_invalid",
        "fallback_not_blocked",
    }


def test_reconciliation_flags_same_target_as_its_own_predecessor():
    _row(
        status="degraded",
        metrics_snapshot={
            "fallback_mode": "forward_fill_latest_qlib_cache",
            "fallback_source_trade_date": DAY.isoformat(),
            "fallback_source_asof_date": DAY.isoformat(),
        },
    )
    assert _report()["reason_counts"] == {
        "fallback_origin_unverified": 1,
        "fallback_date_invalid": 1,
    }


def test_reconciliation_distinguishes_scopes_but_finds_duplicates_across_pages():
    scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        instrument_codes=("000001.SZ",),
        selection_reason="test",
        trade_date=DAY,
        portfolio_id=12,
    )
    fields = {
        "universe_id": scope.universe_id,
        "scope_hash": scope.scope_hash,
        "scope_metadata": scope.to_dict(),
    }
    public = _row(universe_id=scope.universe_id)
    first = _row(**fields)
    assert _report()["outcome"] == "no_findings"
    second = _row(**fields)
    assert _report(limit=1)["outcome"] == "no_findings"
    for cursor, target in [(public, first), (first, second)]:
        report = _report(limit=1, after_id=cursor.pk)
        assert report["findings"] == [{"id": target.pk, "reasons": ["duplicate_system_target"]}]


def test_scope_integrity_and_invalid_historical_payloads():
    scope = AlphaPoolScope(
        pool_type="portfolio_market",
        market="CN",
        pool_mode="price_covered",
        instrument_codes=("000001.SZ",),
        selection_reason="test",
        trade_date=DAY,
        portfolio_id=12,
        portfolio_name="sensitive",
    )
    row = _row(
        universe_id=scope.universe_id, scope_metadata=scope.to_dict(), scope_hash=scope.scope_hash
    )
    assert _report()["outcome"] == "no_findings"
    row.scores = [{**SCORE, "code": "600519.SH"}]
    row.save()
    assert _report()["reason_counts"] == {"scope_mismatch": 1}
    row.scores = [dict(SCORE)]
    row.scope_metadata["portfolio_id"] = 23
    row.save()
    _row(
        universe_id="other",
        scores=[None],
        metrics_snapshot=["unexpected"],
        model_artifact_hash="",
        status="unavailable",
    )
    report = _report()
    assert set(report["reason_counts"]) == {
        "scope_mismatch",
        "scores_missing_or_invalid",
        "metadata_invalid",
        "model_missing",
        "status_unreadable",
    }
    assert "sensitive" not in str(report)


@pytest.mark.parametrize(
    "bad",
    [
        {"trade_date": "20260724"},
        {"trade_date": "2026-02-30"},
        {"limit": 0},
        {"limit": 501},
        {"limit": True},
        {"after_id": -1},
    ],
)
def test_reconcile_invalid_bounds_do_not_query(bad):
    with CaptureQueriesContext(connection) as sql, pytest.raises(CommandError):
        call_command("reconcile_alpha_score_cache", **{"trade_date": DAY.isoformat(), **bad})
    assert not sql


def test_reconciliation_empty_day_is_not_a_clean_result():
    report = _report()
    assert report["outcome"] == "empty" and report["scanned"] == 0
    assert report["findings"] == [] and report["next_after_id"] is None
