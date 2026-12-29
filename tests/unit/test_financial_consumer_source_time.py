"""Synthetic financial clocks remain scoped to the exact disposable consumer originals."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from apps.data_center import financial_source_time_composition as source_time
from apps.data_center.application.publication_utils import publication_member_from_reference
from apps.data_center.domain.financial_source_evidence import FinancialFactDecisionEvidence
from apps.data_center.infrastructure.financial_decision_evidence_codec import (
    encode_financial_decision_evidence,
)
from apps.data_center.infrastructure.models import FinancialFactModel
from apps.data_center.infrastructure.publication_fact_evidence import (
    publication_fact_reference_for_dataset,
)
from apps.data_center.infrastructure.publication_member_store import (
    _fact_hash_when_provenance_matches,
)
from tests.support.tui_research import financial_consumer_state as fixture
from tests.support.tui_research import financial_fixture_evidence as evidence


def _synthetic_pair(
    root: Path,
    provider: str = fixture.SOURCE_NAME,
) -> tuple[FinancialFactModel, FinancialFactDecisionEvidence, Path]:
    announced = datetime(2025, 9, 10, 8, 1, tzinfo=UTC)
    available = announced + timedelta(minutes=3)
    period = date(2025, 6, 30)
    metric = fixture.FinancialMetricSeed("revenue", Decimal("123.4500"), "CNY")
    source = fixture._write_source_body(
        root,
        asset_code="000001.SZ",
        period_type="quarterly",
        period_end=period,
        report_date=announced.date(),
        announced_at=announced,
        available_at=available,
        source_record_id=f"{provider}:000001.SZ:{period}:revenue",
        source_name=provider,
        metric=metric,
    )
    decision = evidence.capture_fixture_notice(source.path, provider, announced, available)
    row = FinancialFactModel(
        pk=1,
        asset_code="000001.SZ",
        period_end=period,
        period_type="quarterly",
        metric_code=metric.metric_code,
        unit=metric.unit,
        value=metric.value,
        source=provider,
        report_date=announced.date(),
        announced_at=announced,
        available_at=available,
        fetched_at=datetime.now(UTC),
        source_record_id=source.source_record_id,
        raw_payload_hash=source.body_sha256,
        extra=evidence.fixture_transport(decision),
        decision_evidence=encode_financial_decision_evidence(decision),
    )
    return row, decision, source.path


@pytest.mark.parametrize("mutation", ["fact", "notice"])
def test_only_matching_fixture_originals_are_accepted_for_p3_replay(
    tmp_path: Path,
    mutation: str,
) -> None:
    row, decision, path = _synthetic_pair(tmp_path)
    original = source_time.verify_retained_financial_source_time_evidence
    with evidence.fixture_replay_scope(tmp_path):
        reference = publication_fact_reference_for_dataset(
            row, dataset_key=fixture.DATASET_KEY, require_verified_source_evidence=True
        )
        assert reference.source_published_at == row.announced_at
        member = publication_member_from_reference(
            reference, member_id="a", publication_id="b", dataset_key=fixture.DATASET_KEY
        )
        assert _fact_hash_when_provenance_matches((member,), row) == reference.fact_content_hash
        assert decision.source_time_witness is not None
        forged = replace(
            decision,
            source_time_witness=replace(
                decision.source_time_witness, announced_at=row.announced_at + timedelta(seconds=1)
            ),
        )
        assert not source_time.verify_retained_financial_source_time_evidence(forged)
        damaged = path if mutation == "fact" else path.with_suffix(".notice.json")
        damaged.write_bytes(damaged.read_bytes() + b" ")
        assert _fact_hash_when_provenance_matches((member,), row) is None
    assert source_time.verify_retained_financial_source_time_evidence is original


def test_m5_replay_requires_opt_in_and_its_own_provider_and_artifact_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.conf import settings

    from tests.support.tui_research import m5_playwright_fixture_guard as guard

    root = tmp_path / ".tmp" / "m5-valuation-fixtures" / ("a" * 32)
    root.mkdir(parents=True)
    _, decision, _ = _synthetic_pair(root, "m5-val-" + "b" * 32)
    _, unrelated, _ = _synthetic_pair(root)
    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)
    monkeypatch.delenv("AGOM_M5_PUBLISHED_VALUATION_FIXTURE", raising=False)
    assert not evidence.replay_fixture_notice(decision, root=None)
    monkeypatch.setenv("AGOM_M5_PUBLISHED_VALUATION_FIXTURE", "1")
    monkeypatch.setenv("AGOM_M5_CALENDAR_BASE_URL", "http://127.0.0.1:8000")
    assert not evidence.replay_fixture_notice(decision, root=None)
    monkeypatch.setattr(guard, "require_m5_valuation_fixture_database", lambda **_: tmp_path)
    assert evidence.replay_fixture_notice(decision, root=None)
    assert not evidence.replay_fixture_notice(unrelated, root=None)
    assert not evidence.replay_fixture_notice(decision, root=root)
    assert not evidence.replay_fixture_notice(
        replace(
            decision,
            artifact_reference=replace(
                decision.artifact_reference, location="../" + decision.artifact_reference.location
            ),
        ),
        root=None,
    )


def test_m5_app_checks_its_activation_and_preserves_nonfixture_verification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.apps import AppConfig
    from django.conf import settings

    from tests.support.tui_research import m5_playwright_fixture_guard as guard

    config = AppConfig.create(f"{evidence.__name__}.M5FinancialFixtureConfig")
    monkeypatch.delenv("AGOM_M5_PUBLISHED_VALUATION_FIXTURE", raising=False)
    with pytest.raises(RuntimeError, match="dedicated fixture settings"):
        config.ready()
    monkeypatch.setenv("AGOM_M5_PUBLISHED_VALUATION_FIXTURE", "1")
    monkeypatch.setattr(settings, "SETTINGS_MODULE", "core.settings.development_sqlite")
    with pytest.raises(RuntimeError, match="dedicated fixture settings"):
        config.ready()
    monkeypatch.setattr(settings, "SETTINGS_MODULE", "tests.settings.m5_playwright")
    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)
    monkeypatch.setattr(guard, "require_m5_valuation_fixture_database", lambda **_: tmp_path)
    root = tmp_path / ".tmp" / "m5-valuation-fixtures" / ("a" * 32)
    root.mkdir(parents=True)
    _, decision, _ = _synthetic_pair(root, "m5-val-" + "b" * 32)
    calls = []

    def deny(evidence: FinancialFactDecisionEvidence, **kwargs: object) -> bool:
        calls.append(evidence)
        return False

    monkeypatch.setattr(source_time, "verify_retained_financial_source_time_evidence", deny)
    config.ready()
    verify = source_time.verify_retained_financial_source_time_evidence
    assert verify(decision)
    assert not verify(decision, artifact_storage_root=tmp_path)
    assert decision.source_time_witness is not None
    unrelated = replace(
        decision,
        source_time_witness=replace(
            decision.source_time_witness, governed_match_contract_id="not-a-consumer-fixture"
        ),
    )
    assert not verify(unrelated)
    assert calls == [unrelated]
