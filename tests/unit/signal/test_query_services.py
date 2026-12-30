from datetime import date
from types import SimpleNamespace

import pytest

from apps.signal.application.query_services import build_signal_management_context


def test_current_regime_payload_preserves_blocked_evidence(monkeypatch):
    monkeypatch.setattr(
        "apps.signal.application.query_services.resolve_current_regime",
        lambda **_: SimpleNamespace(
            dominant_regime="Unknown",
            confidence=0.6,
            observed_at=date(2026, 6, 1),
            distribution={"Recovery": 1.0},
            must_not_use_for_decision=True,
            blocked_reason="regime_macro_observation_stale",
        ),
    )

    from apps.signal.application.query_services import get_current_regime_payload

    payload = get_current_regime_payload()

    assert payload["status"] == "blocked"
    assert payload["observed_at"] == date(2026, 6, 1)
    assert payload["distribution"] == {}
    assert payload["must_not_use_for_decision"] is True
    assert payload["blocked_reason"] == "regime_macro_observation_stale"


@pytest.mark.parametrize("catalog_available", [True, False])
def test_build_signal_management_context_uses_asset_analysis_name_service(
    monkeypatch: pytest.MonkeyPatch, catalog_available: bool
) -> None:
    from apps.asset_analysis.infrastructure import asset_name_resolver

    signal = SimpleNamespace(asset_code="000001.SZ", asset_name="")
    missing = SimpleNamespace(asset_code="600000.SH", asset_name="")
    lookups: list[tuple[str, set[str]]] = []

    def names(source: str, codes: set[str]) -> dict[str, str]:
        lookups.append((source, codes))
        if not catalog_available:
            raise OSError("Local catalog unavailable")
        return {"000001.SZ": "Local name"}

    class StubSignalRepository:
        def list_signal_records(self, *, reader_id, **kwargs):
            assert reader_id == 7
            return [signal, missing]

        def get_signal_management_metadata(self, *, reader_id):
            assert reader_id == 7
            return {
                "stats": {},
                "asset_classes": [],
                "directions": [],
            }

    monkeypatch.setattr(
        "apps.signal.application.query_services.DjangoSignalRepository",
        lambda: StubSignalRepository(),
    )
    monkeypatch.setattr(asset_name_resolver, "_resolve_names", names)
    monkeypatch.setattr(
        "apps.signal.application.query_services.get_current_regime_payload",
        lambda: {"dominant_regime": "Recovery"},
    )
    monkeypatch.setattr(
        "apps.signal.application.query_services.get_recommended_assets_payload",
        lambda regime: {"recommended": [], "neutral": [], "hostile": []},
    )
    monkeypatch.setattr(
        "apps.signal.application.query_services.get_available_indicators_for_frontend",
        lambda: [],
    )
    monkeypatch.setattr(
        "apps.signal.application.query_services.get_eligibility_matrix",
        lambda: {},
    )

    context = build_signal_management_context(reader_id=7)

    assert lookups == [("canonical_asset", {"000001.SZ", "600000.SH"})]
    assert [row.asset_name for row in context["signals"]] == [
        "Local name" if catalog_available else "000001.SZ",
        "600000.SH",
    ]
