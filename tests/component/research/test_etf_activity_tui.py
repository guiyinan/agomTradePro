"""Read-only research tasks over a signed-in TUI session and isolated materials."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.data_center.infrastructure.models import ProviderConfigModel
from apps.data_center.institutional_calendar_import import import_nbs_calendar_originals
from apps.research.infrastructure import etf_public_snapshot
from tests.support.institutional_calendar_world import retained_originals
from tests.support.runtime_config import configure_critical_runtime

pytestmark = pytest.mark.django_db
PATH = "/api/research/etf-activity/"
ETF = "research.etf-activity-read"
CAL = "data-center.institutional-calendar-read"
TASKS = {
    "research.etf-activity": ETF,
    "research.institutional-calendar": CAL,
}


@pytest.fixture
def ordinary(client, django_user_model):
    configure_critical_runtime()
    user = django_user_model.objects.create_user(username="cal-reader")
    profile = user.account_profile
    profile.approval_status = "approved"
    profile.save(update_fields=["approval_status"])
    client.force_login(user)
    return client


@pytest.fixture
def trial(tmp_path, monkeypatch):
    """Small local trial using the exact file bindings, clocks and 20-day calculation."""

    def save(name, data):
        body = json.dumps(data).encode()
        (tmp_path / name).write_bytes(body)
        return hashlib.sha256(body).hexdigest()

    dates = [(date(2024, 1, 1) + timedelta(days=n)).isoformat() for n in range(21)]
    clock = "2026-12-16T15:00:00+00:00"
    inputs = {"calendar.json": save("calendar.json", dates)}
    receipts = []
    holdings = []
    for code, target in (("AAA", 400), ("BBB", 100)):
        holdings.append({"code": code, "year": "2022", "admit": "2023-04-01", "matches": [["1"]]})
        bars = [[int(d.replace("-", "")), 100] for d in dates[:-1]] + [[20240121, target]]
        for suffix, rows in [("0-750", bars), ("-2800--1", [])]:
            name = f"{code}-days-{suffix}.json"
            inputs[name] = save(name, {"code": code, "kline": rows})
            receipts.append({"name": name, "status": 200, "recorded": clock})
    inputs["holdings.json"] = save("holdings.json", holdings)
    receipts_body = b"\n".join(json.dumps(r).encode() for r in receipts)
    (tmp_path / "receipts.jsonl").write_bytes(receipts_body)
    spec = save("spec.json", {"id": "trial", "inputs": inputs})

    def bind(*, scale=100, ratio=2.5):
        daily = save(
            "daily.json",
            [
                {
                    "day": dates[-1],
                    "nav": {"AAA": scale, "BBB": 100},
                    "activity": {"ratio": ratio, "activity": "elevated"},
                }
            ],
        )
        result = save(
            "result.json",
            {
                "snapshot_at": clock,
                "last": dates[-1],
                "spec": spec,
                "observation_file": daily,
            },
        )
        index = save(
            "index.json",
            {
                "sha256": {
                    "receipts.jsonl": hashlib.sha256(receipts_body).hexdigest(),
                    "result.json": result,
                }
            },
        )
        monkeypatch.setattr(etf_public_snapshot, "_INDEX_DIGEST", index)

    bind()
    monkeypatch.setenv("CAL05_ETF_SNAPSHOT_DIR", str(tmp_path))
    return bind


@pytest.fixture
def calendar():
    schedule, actual = retained_originals()
    import_nbs_calendar_originals(
        schedule=schedule,
        actual=actual,
        content_title="居民消费价格指数月度报告",
        event_id_prefix="nbs-cpi",
    )
    return {
        "date_from": "2026-11-01",
        "date_to": "2026-12-31",
        "known_at": actual.recorded_at.isoformat(),
        "mode": "system_known",
    }


def _run(client, action, params):
    response = client.post(
        f"/api/tui/actions/{action}/run/", {"params": params}, content_type="application/json"
    )
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("application/json")
    body = response.json()
    assert body["debug"]["raw_available"] is False
    assert body["response"]["status_code"] == 200
    return body


def test_no_local_evidence_is_never_a_normal_day(ordinary, monkeypatch):
    monkeypatch.delenv("CAL05_ETF_SNAPSHOT_DIR", raising=False)
    reply = ordinary.get(PATH)
    assert reply.status_code == 200
    assert reply.headers["Content-Type"].startswith("application/json")
    assert reply.json()["outcome"] == "blocked"
    assert reply.json()["data"]["rows"] == []
    assert "未配置" in reply.json()["data"]["summary"]


def test_reject_anonymous_writes_and_untrusted_sources(ordinary):
    for reply, status in [
        (Client().get(PATH), 403),
        (ordinary.post(PATH), 405),
        (ordinary.get(PATH + "?source=evil"), 400),
        (ordinary.get(PATH + "?day=2024-10-15&day=2024-10-14"), 400),
        (ordinary.get(PATH + "?day="), 400),
        (ordinary.get(PATH + "?day=bad"), 400),
    ]:
        assert reply.status_code == status
        assert reply.headers["Content-Type"].startswith("application/json")


def test_unauthorized_catalog_direct_and_action_requests_do_not_disclose(ordinary):
    anonymous = Client()
    forced = APIClient()
    forced.force_authenticate(user=ordinary.get("/api/tui/catalog/").wsgi_request.user)
    assert anonymous.get("/api/tui/catalog/").status_code == 403
    for key, action in TASKS.items():
        assert anonymous.get(f"/api/tui/screens/{key}/").status_code == 403
        for client in (anonymous, forced):
            reply = client.post(
                f"/api/tui/actions/{action}/run/", {}, content_type="application/json"
            )
            assert reply.status_code == 403
            assert "view_model" not in reply.json()
            assert "rows" not in reply.json()
    assert ordinary.get("/api/tui/screens/data-center.calendar-workbench/").status_code == 403


@pytest.mark.parametrize("role", ["owner", "read_only"])
def test_repeated_reads_only_write_terminal_audit(ordinary, calendar, trial, role, tmp_path):
    profile = ordinary.get(PATH).wsgi_request.user.account_profile
    profile.rbac_role = role
    profile.save(update_fields=["rbac_role"])
    catalog = ordinary.get("/api/tui/catalog/").json()
    visible = {
        item["key"]
        for group in catalog["groups"]
        for module in group["modules"]
        for item in module["screens"]
    }
    assert TASKS.keys() <= visible
    for key, action in TASKS.items():
        direct = ordinary.get(f"/api/tui/screens/{key}/").json()
        assert direct["screen"]["default_action_key"] == action
        assert [item["key"] for item in direct["actions"]] == [action]
        assert direct["actions"][0]["session_auth_required"] is True
        assert direct["actions"][0]["effect"] == "read"
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json*")}
    with CaptureQueriesContext(connection) as sql:
        for _ in range(2):
            result = _run(ordinary, ETF, {"day": "2024-01-21"})
            assert result["outcome"] == "partial"
            assert "放大" in result["business_summary"] and "2.5000" in result["business_summary"]
            assert "份额变化未知" in result["business_summary"]
            assert "净买入" in result["blocking_reason"] and "交易主体" in result["blocking_reason"]
            assert result["view_model"]["rows"][0]["contribution"] == "80.0%"
            result = _run(ordinary, CAL, calendar)
            assert "已确认" in result["business_summary"]
            assert result["view_model"]["rows"][0]["event_on"] == "2026-11-09"
            assert "六候" in result["blocking_reason"]
    writes = [
        q["sql"][:100] for q in sql if re.match(r"(?i)\s*(insert|update|delete|replace)", q["sql"])
    ]
    assert all("terminal_audit_log" in query for query in writes), writes
    assert before == {p.name: p.read_bytes() for p in tmp_path.glob("*.json*")}


def test_coverage_failure_saved_mismatch_unobserved_and_tamper(ordinary, trial, tmp_path):
    stale = _run(ordinary, ETF, {"day": "2026-01-21"})
    assert stale["outcome"] == "blocked" and "超出留存范围" in stale["business_summary"]
    trial(scale=None)
    assert ordinary.get(PATH).json()["data"]["reason"] == "SNAPSHOT_COVERAGE"
    trial(ratio=2.4)
    assert ordinary.get(PATH).json()["data"]["reason"] == "SNAPSHOT_MISMATCH"
    trial()
    missing = _run(ordinary, ETF, {"day": "2024-01-20"})
    assert "未收录" in missing["business_summary"] and missing["outcome"] == "blocked"
    (tmp_path / "AAA-days-0-750.json").write_bytes(b"{}")
    failed = _run(ordinary, ETF, {"day": "2024-01-21"})
    assert failed["outcome"] == "blocked" and failed["view_model"]["rows"] == []
    assert "校验失败" in failed["business_summary"] and str(tmp_path) not in str(failed)
    (tmp_path / "index.json").unlink()
    assert ordinary.get(PATH).json()["data"]["reason"] == "SNAPSHOT_UNAVAILABLE"


def test_calendar_clock_replay_empty_source_expiry_and_failure(ordinary, calendar):
    historical = _run(
        ordinary, CAL, {**calendar, "mode": "market_available", "known_at": "2026-11-09T01:29:00Z"}
    )
    assert "暂定" in historical["business_summary"] and "已确认" not in str(historical)
    empty = _run(ordinary, CAL, {**calendar, "date_from": "2027-01-01", "date_to": "2027-01-31"})
    assert "未查到" in empty["business_summary"] and empty["outcome"] == "blocked"
    source = ProviderConfigModel.objects.get(name="nbs_calendar_qa")
    extra = source.extra_config
    extra["institutional_calendar"]["valid_until"] = (
        datetime.now(UTC) - timedelta(days=1)
    ).isoformat()
    ProviderConfigModel.objects.filter(pk=source.pk).update(extra_config=extra)
    expired = _run(ordinary, CAL, calendar)
    assert "已过期" in expired["business_summary"] and "已确认" not in str(expired)
    ProviderConfigModel.objects.filter(pk=source.pk).update(is_active=False)
    failed = _run(ordinary, CAL, calendar)
    assert "缺失或不唯一" in failed["business_summary"] and "已确认" not in str(failed)
