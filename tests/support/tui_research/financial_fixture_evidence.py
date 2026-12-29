"""Exact two-body test evidence for disposable consumer snapshots only."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from django.apps import AppConfig
from django.conf import settings

from apps.data_center.domain.financial_response_artifact import FinancialResponseArtifactRef
from apps.data_center.domain.financial_response_evidence import (
    FinancialRequestScope,
    FinancialResponseBodyScope,
    FinancialResponseEvidence,
    FinancialResponseScope,
    FinancialResponseScopeBasis,
)
from apps.data_center.domain.financial_source_evidence import (
    FINANCIAL_FACT_DATASET_KEY,
    FinancialFactDecisionEvidence,
)
from apps.data_center.domain.financial_source_time_evidence import (
    FINANCIAL_SOURCE_TIME_DATASET_KEY,
    FinancialAvailabilityBasis,
    FinancialSourceTimeArtifactRef,
    FinancialSourceTimePrecision,
    FinancialSourceTimeWitness,
)

_CONTRACT = "test.consumer.exact-notice"
_SOURCE = "synthetic-consumer-fixture"
_SETTINGS = "tests.settings.m5_playwright"


def _read_pair(path: Path) -> FinancialFactDecisionEvidence:
    """Recompute the whole binding from the retained statement and independent notice."""
    notice_path = path.with_suffix(".notice.json")
    if path.is_symlink() or notice_path.is_symlink():
        raise ValueError("Synthetic financial originals cannot be symlinks")
    body, notice = path.read_bytes(), notice_path.read_bytes()
    record, clock = json.loads(body), json.loads(notice)
    if not isinstance(record, dict) or not isinstance(clock, dict):
        raise ValueError("Invalid synthetic body")
    provider = record.get("source", _SOURCE)
    asset = record["asset_code"]
    period = date.fromisoformat(record["period_end"])
    row_id = record["source_record_id"]
    announced = datetime.fromisoformat(clock["announced_at"])
    available = datetime.fromisoformat(clock["available_at"])
    captured = datetime.fromisoformat(clock["captured_at"])
    if (
        record["fixture"] != "tux08-financial-consumer-synthetic"
        or record["dataset_key"] != FINANCIAL_FACT_DATASET_KEY
        or clock["contract"] != _CONTRACT
        or clock["provider"] != provider
        or clock["body_sha256"] != hashlib.sha256(body).hexdigest()
        or clock["announced_at"] != record["announced_at"]
        or clock["available_at"] != record["available_at"]
        or record["report_date"] != announced.date().isoformat()
        or row_id != f"{provider}:{asset}:{period}:{record['metric_code']}"
    ):
        raise ValueError("Synthetic statement and notice do not match")
    metadata = {
        "format_version": "test-json.v1",
        "encryption_algorithm": "test-plaintext",
        "encryption_key_ref": "not-applicable",
        "encryption_key_version": "not-applicable",
    }
    location = f"{path.parent.name}/{path.name}"
    fact_ref = FinancialResponseArtifactRef(
        capture_id=uuid5(NAMESPACE_URL, location),
        location=location,
        evidence=FinancialResponseEvidence(
            body_sha256=clock["body_sha256"],
            body_size_bytes=len(body),
            response_completed_at=captured,
            request_scope=FinancialRequestScope(provider, FINANCIAL_FACT_DATASET_KEY, asset, 1),
            response_scope=FinancialResponseScope((asset,), (period,), 1),
            response_scope_basis=FinancialResponseScopeBasis.PROVIDER_BODY_VERIFIED,
            body_scope=FinancialResponseBodyScope.RECORD,
        ),
        **metadata,
    )
    notice_hash = hashlib.sha256(notice).hexdigest()
    notice_location = f"{path.parent.name}/{notice_path.name}"
    notice_ref = FinancialSourceTimeArtifactRef(
        capture_id=uuid5(NAMESPACE_URL, notice_location),
        location=notice_location,
        provider_name=provider,
        dataset_key=FINANCIAL_SOURCE_TIME_DATASET_KEY,
        requested_asset_code=asset,
        requested_announcement_date=announced.date(),
        body_sha256=notice_hash,
        body_size_bytes=len(notice),
        response_completed_at=captured,
        response_row_count=1,
        **metadata,
    )
    witness = FinancialSourceTimeWitness(
        artifact_reference=notice_ref,
        native_asset_code=asset,
        native_period_end=period,
        financial_native_row_id=row_id,
        financial_announced_date=announced.date(),
        source_native_row_id=f"notice:{row_id}",
        source_timezone="UTC",
        announced_at=announced,
        available_at=available,
        row_projection_sha256=notice_hash,
        governed_match_contract_id=_CONTRACT,
        governed_match_contract_version="test-v1",
        governed_match_contract_sha256=hashlib.sha256(_CONTRACT.encode()).hexdigest(),
        matched_row_count=1,
        availability_basis=FinancialAvailabilityBasis.PROVIDER_NATIVE_EXACT,
        source_time_precision=FinancialSourceTimePrecision.EXACT,
    )
    return FinancialFactDecisionEvidence(
        fact_ref, asset, period, row_id, source_time_witness=witness
    )


def capture_fixture_notice(
    path: Path, provider: str, announced: datetime, available: datetime
) -> FinancialFactDecisionEvidence:
    """Use only caller-supplied disclosure and availability times, recording capture separately."""
    notice = {
        "contract": _CONTRACT,
        "provider": provider,
        "body_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "announced_at": announced.isoformat(),
        "available_at": available.isoformat(),
        "captured_at": datetime.now(UTC).isoformat(),
    }
    path.with_suffix(".notice.json").write_text(
        json.dumps(notice, sort_keys=True), encoding="utf-8"
    )
    return _read_pair(path)


def fixture_transport(decision: FinancialFactDecisionEvidence) -> dict[str, object]:
    """Expose the retained original identities used by the production publication checks."""
    ref, witness = decision.artifact_reference, decision.source_time_witness
    assert witness is not None
    return {
        "fixture_source": "synthetic",
        "financial_response_capture_id": str(ref.capture_id),
        "raw_payload_scope": ref.evidence.body_scope.value,
        "response_scope_basis": ref.evidence.response_scope_basis.value,
        "financial_source_time_capture_id": str(witness.artifact_reference.capture_id),
        "financial_source_time_body_sha256": witness.artifact_reference.body_sha256,
        "financial_source_time_row_sha256": witness.row_projection_sha256,
        "financial_source_time_match_contract_id": witness.governed_match_contract_id,
        "financial_source_time_match_contract_version": witness.governed_match_contract_version,
        "financial_source_time_match_contract_sha256": witness.governed_match_contract_sha256,
        "financial_source_time_matched_row_count": witness.matched_row_count,
    }


def replay_fixture_notice(decision: FinancialFactDecisionEvidence, *, root: Path | None) -> bool:
    """Admit one caller-owned root or the guarded M5 server's dedicated fixture area."""
    from .m5_playwright_fixture_guard import require_m5_valuation_fixture_database

    ref = decision.artifact_reference
    provider = ref.evidence.request_scope.provider_name
    try:
        folder, file = ref.location.split("/")
        if not re.fullmatch(r"financial-consumer-[a-zA-Z0-9_-]+[.]json", file):
            return False
        if root is None:
            if not re.fullmatch("m5-val-[a-f0-9]{32}", provider) or not re.fullmatch(
                "[a-f0-9]{32}", folder
            ):
                return False
            require_m5_valuation_fixture_database(
                base_url=os.environ.get("AGOM_M5_CALENDAR_BASE_URL", "")
            )
            root = Path(settings.BASE_DIR).resolve() / ".tmp" / "m5-valuation-fixtures" / folder
            if root.resolve() != root:
                return False
        elif provider != _SOURCE or root.name != folder:
            return False
        return _read_pair(root / file) == decision
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return False


class _Verifier(Protocol):
    def __call__(
        self,
        decision_evidence: FinancialFactDecisionEvidence,
        *,
        artifact_storage_root: Path | None = None,
    ) -> bool: ...


def _fixture_verifier(original: _Verifier, root: Path | None) -> _Verifier:
    def verify(
        decision_evidence: FinancialFactDecisionEvidence,
        *,
        artifact_storage_root: Path | None = None,
    ) -> bool:
        witness = decision_evidence.source_time_witness
        if witness is None or witness.governed_match_contract_id != _CONTRACT:
            return original(decision_evidence, artifact_storage_root=artifact_storage_root)
        return artifact_storage_root is None and replay_fixture_notice(decision_evidence, root=root)

    return verify


@contextmanager
def fixture_replay_scope(root: Path) -> Iterator[None]:
    """Bind only the current disposable consumer's two exact synthetic originals."""
    from apps.data_center import financial_source_time_composition as source_time

    verify = _fixture_verifier(source_time.verify_retained_financial_source_time_evidence, root)
    with patch.object(source_time, "verify_retained_financial_source_time_evidence", verify):
        yield


class M5FinancialFixtureConfig(AppConfig):
    """Guard the consumer-only replay seam in both opt-in M5 processes."""

    name = __name__
    label = "m5_financial_fixture_evidence"

    def ready(self) -> None:
        """Install only under the dedicated test settings. Recheck admission on every replay."""
        if (
            settings.SETTINGS_MODULE != _SETTINGS
            or os.environ.get("AGOM_M5_PUBLISHED_VALUATION_FIXTURE") != "1"
        ):
            raise RuntimeError("M5 financial replay requires the dedicated fixture settings")
        from apps.data_center import financial_source_time_composition as source_time

        source_time.verify_retained_financial_source_time_evidence = _fixture_verifier(
            source_time.verify_retained_financial_source_time_evidence, None
        )
