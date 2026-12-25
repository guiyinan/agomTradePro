"""Exact Research detail representation and session-only boundaries."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.urls import resolve
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.research.domain.evidence_contracts import (
    ClaimKind,
    DecisionPermission,
    EvidenceOperatorSpec,
    MethodKind,
)
from apps.research.interface import evidence_api_views as views
from core.exceptions import InvalidInputError
from core.integration import evidence_valuation_display as runtime

VIEW = "valuation_percentile_history"


@pytest.fixture
def detail(monkeypatch):
    # Resolve the full URLconf before starting the short test lease.
    operator_id = "equity.valuation_percentile_history"
    path = f"/api/research/evidence/operator-specs/{operator_id}/versions/{runtime._VERSION}/"
    match = resolve(path)
    assert match.view_name == "api_research:evidence-operator-spec-detail"
    now = datetime.now(UTC)
    spec = EvidenceOperatorSpec.create(
        operator_id=operator_id,
        operator_version=runtime._VERSION,
        research_family="equity_valuation",
        output_artifact_type=VIEW,
        claim_kind=ClaimKind.DERIVED,
        method_kind=MethodKind.DETERMINISTIC,
        required_input_roles=("valuation_config", "valuation_history"),
        dependency_flags=frozenset(),
        maximum_permission=DecisionPermission.DISPLAY_ONLY,
        requires_track_record=False,
        activated_at=now - timedelta(hours=1),
        valid_until=now + timedelta(hours=719),
    )
    owner = SimpleNamespace(pk=3, is_authenticated=True, is_staff=True, is_active=True)
    reader = Mock(return_value=spec)
    monkeypatch.setattr(views, "read_owner_scoped_operator_spec", reader)
    cutoff = now - timedelta(days=1)
    expires = now + timedelta(seconds=30)
    pins = {
        "operator_id": spec.operator_id,
        "activation_hash": "a" * 64,
        "grant_hash": "b" * 64,
        "asset_code": "600001.SH",
        "source": "eastmoney",
        "contract_version": spec.operator_version,
        "config_version": 7,
        "config_hash": "c" * 64,
        "reference_digest": "d" * 64,
        "cutoff": cutoff.isoformat(),
        "expires_at": expires.isoformat(),
        "captures": [
            {
                "body_hash": "e" * 64,
                "landing_digest": "sha256:" + "f" * 64,
                "audit": {
                    "raw_audit_id": "1",
                    "version": "1",
                    "content_hash": "1" * 64,
                    "run_id": "a",
                    "ingested_run_id": "b",
                },
            }
        ],
    }
    snapshot = SimpleNamespace(snapshot_id="a", resolved_values={runtime._KEY: pins})
    bundle = SimpleNamespace(snapshot=snapshot)
    lookup = Mock(return_value=bundle)
    monkeypatch.setattr(runtime.workflow, "_catalog_snapshot", lookup)
    points = [
        {
            "trade_date": (date(2025, 1, 1) + timedelta(days=n)).isoformat(),
            "pe_percentile": None,
            "pb_percentile": 0.34,
            "composite_percentile": 0.34,
            "composite_method": "pb_only",
            "pe_basis": "pe_ttm",
            "source": "eastmoney",
            "raw_payload_hash": "e" * 64,
            "revision_number": 2,
            "observed_at": cutoff.isoformat(),
            "available_at": cutoff.isoformat(),
            "as_of": cutoff.isoformat(),
            "contract_version": spec.operator_version,
            "config_version": 7,
            "expires_at": expires.isoformat(),
            "display_only": True,
            "must_not_execute": True,
            "must_not_use_for_decision": True,
            "private_field": "internal",
        }
        for n in range(120)
    ]
    service = Mock(
        return_value=SimpleNamespace(success=True, stock_code=pins["asset_code"], data=points)
    )
    monkeypatch.setattr(runtime, "read_valuation_display", service)

    def get(*, view=VIEW, extra=None, headers=None, forced=False, method="get"):
        params = {"as_of": now.isoformat(), "expected_content_hash": spec.content_hash}
        if view is not None:
            params["view"] = view
        request = getattr(APIRequestFactory(enforce_csrf_checks=True), method)(
            path, params | (extra or {}), HTTP_ACCEPT="application/json", **(headers or {})
        )
        request.user = owner
        if forced:
            force_authenticate(request, user=owner, token=object())
        response = match.func(request, **match.kwargs)
        response.render()
        assert response["Content-Type"].startswith("application/json")
        return response

    return SimpleNamespace(
        get=get,
        service=service,
        reader=reader,
        lookup=lookup,
        bundle=bundle,
        pins=pins,
        points=points,
        owner=owner,
        spec=spec,
    )


def test_exact_session_presents_only_reviewed_percentages(detail):
    response = detail.get()
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    schema = views.OperatorSpecDetailResponseSerializer(data=response.data)
    assert schema.is_valid(), schema.errors
    body = response.data[VIEW]
    assert (
        body["unit"] == "percent"
        and body["display_only"]
        and body["must_not_execute"]
        and body["must_not_use_for_decision"]
    )
    assert (
        body["as_of"] == detail.pins["cutoff"] and body["asset_code"] == detail.pins["asset_code"]
    )
    point = body["points"][0]
    assert point["pe_percentile"] is None and point["composite_percentile"] == 34
    assert point["revision_number"] == 2 and point["raw_payload_hash"] == "e" * 64
    assert "internal" not in response.content.decode()
    detail.service.assert_called_once_with(
        authenticated_user=detail.owner, query=runtime._pins(detail.pins).query
    )


def test_legacy_detail_stays_definition_only(detail):
    response = detail.get(view=None, forced=True)
    assert response.status_code == 200 and VIEW not in response.data
    detail.service.assert_not_called()
    detail.lookup.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        {"forced": True},
        {"headers": {"HTTP_AUTHORIZATION": "Token test"}},
        {"headers": {"HTTP_X_AGOM_INTERNAL_SIGNATURE": "test"}},
    ],
)
def test_display_never_uses_api_credentials(detail, args):
    assert detail.get(**args).status_code == 403
    detail.reader.assert_not_called()
    detail.service.assert_not_called()


@pytest.mark.parametrize(
    "options",
    [
        {"view": "unknown"},
        {"view": [VIEW, VIEW]},
        {"extra": {"source": "eastmoney"}},
        {"extra": {"asset_code": "600001.SH"}},
        {"extra": {"cutoff": "2025-09-01"}},
        {"extra": {"grant_hash": "a" * 64}},
        {"extra": {"as_of": "2025-09-01T00:00:00"}},
    ],
)
def test_reject_extra_or_ambiguous_selectors(detail, options):
    assert detail.get(**options).status_code == 400
    detail.service.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "expired",
        "wrong_spec",
        "wrong_owner",
        "late_revocation",
        "new_snapshot",
        "service_denial",
        "expired_result",
        "source_change",
        "decision",
        "malformed",
        "future",
    ],
)
def test_unavailable_never_returns_partial_data(detail, case):
    if case == "missing":
        detail.lookup.return_value = None
    if case == "expired":
        detail.pins["expires_at"] = datetime.now(UTC).isoformat()
    if case == "wrong_spec":
        detail.pins["operator_id"] = "other"
    if case == "wrong_owner":
        detail.reader.return_value = None
    if case == "late_revocation":
        detail.reader.side_effect = [detail.spec, None]
    if case == "new_snapshot":
        detail.lookup.side_effect = [
            detail.bundle,
            SimpleNamespace(
                snapshot=SimpleNamespace(
                    snapshot_id="b", resolved_values=detail.bundle.snapshot.resolved_values
                )
            ),
        ]
    if case == "service_denial":
        detail.service.side_effect = InvalidInputError("private-source")
    if case == "expired_result":
        detail.points[-1]["expires_at"] = datetime.now(UTC).isoformat()
    if case == "source_change":
        detail.points[-1]["source"] = "alternate"
    if case == "decision":
        detail.points[-1]["must_not_use_for_decision"] = False
    if case == "malformed":
        detail.points[-1]["pb_percentile"] = float("nan")
    if case == "future":
        detail.points[-1]["available_at"] = datetime.now(UTC).isoformat()
    response = detail.get()
    assert response.status_code == 404
    assert VIEW not in response.data and b"private-source" not in response.content
    assert "no-store" in response["Cache-Control"]
    if case in ("missing", "expired", "wrong_spec", "wrong_owner"):
        detail.service.assert_not_called()


@pytest.mark.parametrize(
    "header",
    ["HTTP_AUTHORIZATION", "HTTP_X_AGOM_INTERNAL_SIGNATURE", "HTTP_X_AGOM_INTERNAL_USER_ID"],
)
def test_reject_api_headers_before_authentication(detail, monkeypatch, header):
    check = Mock(side_effect=AssertionError("must not invoke any authenticator"))
    monkeypatch.setattr(views.SessionAuthentication, "authenticate", check)
    response = detail.get(headers={header: "test"})
    assert response.status_code == 403 and "no-store" in response["Cache-Control"]
    check.assert_not_called()
    detail.reader.assert_not_called()
    detail.service.assert_not_called()


@pytest.mark.parametrize(
    "key,value",
    [
        ("contract_version", "v2"),
        ("config_version", 8),
        ("config_version", True),
        ("as_of", "2025-01-01T15:00:00+08:00"),
        ("display_only", False),
        ("must_not_execute", False),
        ("pb_percentile", 1.01),
    ],
)
def test_deny_changed_point_contract(detail, key, value):
    detail.points[-1][key] = value
    assert detail.get().status_code == 404


def test_expiry_during_last_authorization(detail, monkeypatch):
    def authorize(**kwargs):
        if detail.reader.call_count == 2:
            deadline = datetime.fromisoformat(detail.pins["expires_at"])
            monkeypatch.setattr(views.timezone, "now", lambda: deadline)
        return detail.spec

    detail.reader.side_effect = authorize
    assert detail.get().status_code == 404
    assert detail.reader.call_count == 2


@pytest.mark.parametrize("state", ["anonymous", "inactive", "nonstaff", "head"])
def test_session_required_even_with_exact_selectors(detail, state):
    if state == "anonymous":
        detail.owner.is_authenticated = False
    if state == "inactive":
        detail.owner.is_active = False
    if state == "nonstaff":
        detail.owner.is_staff = False
    response = detail.get(method="head" if state == "head" else "get")
    assert response.status_code == 403
    detail.reader.assert_not_called()
    detail.service.assert_not_called()


@pytest.mark.parametrize("suffix", ["+07:60", "+08:60", "+07:59:60", "-00:00"])
@pytest.mark.parametrize(
    "field",
    ["cutoff", "expires_at", "row.as_of", "row.observed_at", "row.available_at", "row.expires_at"],
)
def test_display_refuses_normalized_offset_alias(detail, suffix, field):
    # Preserve the numerical instant after normalization. Only its spelling is invalid.
    target = detail.points[-1] if field.startswith("row.") else detail.pins
    key = field.removeprefix("row.")
    shift = {"+07:60": 8, "+08:60": 9, "+07:59:60": 8, "-00:00": 0}[suffix]
    wall = datetime.fromisoformat(target[key]) + timedelta(hours=shift)
    target[key] = wall.replace(tzinfo=None).isoformat() + suffix
    response = detail.get()
    assert response.status_code == 404 and VIEW not in response.data
    assert "no-store" in response["Cache-Control"]
    if target is detail.pins:
        detail.service.assert_not_called()


@pytest.mark.parametrize("offset", ["Z", "+00:00", "+0800", "+08:00", "-03:30", "+05:45"])
def test_display_accepts_explicit_valid_offsets(offset):
    text = "2026-12-23T12:34:56.123456" + offset
    assert runtime._instant(text) == datetime.fromisoformat(text)


@pytest.mark.parametrize(
    "clock", ["12.5Z", "12:00.5Z", "1200,5+0800", "12:00:00.0000001Z", "12:00:00,1234567-03:30"]
)
def test_display_rejects_lossy_fraction(clock):
    with pytest.raises(InvalidInputError, match="valuation_display_unbound"):
        runtime._instant("2026-12-25T" + clock)


@pytest.mark.parametrize("clock", ["12Z", "12:00+08:00", "120000,123456Z", "12:00:00.123456000Z"])
def test_display_preserves_exact_clock_precision(clock):
    text = "2026-12-25T" + clock
    assert runtime._instant(text) == datetime.fromisoformat(text)
