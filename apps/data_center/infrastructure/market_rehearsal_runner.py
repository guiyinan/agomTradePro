"""Read-only PostgreSQL and real-provider composition for market rehearsals."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from django.db import connection, transaction

from apps.data_center.application.market_calendar import latest_completed_cn_market_session
from apps.data_center.application.market_provider_rehearsal import (
    assess_market_probe,
    rehearsal_digest,
    replenish_quote_sample,
    select_rehearsal_sample,
)
from apps.data_center.application.query_services import list_active_stock_codes_for_backfill
from apps.data_center.composition import get_provider_registry
from apps.data_center.domain.contracts import PublicationPolicy
from apps.data_center.domain.entities import QuoteSnapshot, ValuationFact
from apps.data_center.domain.model_market_data import TargetSessionSuspensionPort
from apps.data_center.domain.protocols import (
    CurrentValuationBatchProviderProtocol,
    SessionQuoteBatchProviderProtocol,
)
from apps.data_center.domain.publication_policy_identity import (
    publication_policy_content_hash,
    publication_policy_content_payload,
)
from apps.data_center.target_date_universe_composition import (
    build_target_date_a_share_universe_scope,
)
from core.exceptions import AgomTradeProException, DataFetchError

from .rehearsal_http_capture import RehearsalHttpCapture
from .rehearsal_identity import (
    RehearsalProviderIdentity,
    parse_rehearsal_identities,
    rehearsal_identities_digest,
    rehearsal_identities_payload,
    rehearsal_identity_matches_adapter_source,
    verify_configured_rehearsal_identities,
)
from .rehearsal_response_store import (
    SUSPENSION_FORMAT,
    TENCENT_PROVIDER_FORMAT,
    TUSHARE_PROVIDER_FORMAT,
    RehearsalResponseContext,
    RehearsalResponseStore,
    safe_rehearsal_response_failure_code,
)


@runtime_checkable
class _SourceIdentity(Protocol):
    def provider_source(self) -> str: ...


def _eligible_scope_error_code(exc: Exception) -> str:
    """Preserve safe provider codes while hiding arbitrary exception text."""

    if isinstance(exc, DataFetchError) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,127}", exc.code):
        return exc.code
    parser_code = safe_rehearsal_response_failure_code(exc)
    return (
        "REHEARSAL_ELIGIBLE_SCOPE_UNAVAILABLE"
        if parser_code == "REHEARSAL_RESPONSE_NOT_RETAINABLE"
        else parser_code
    )


def market_rehearsal_source_digest(root: Path) -> str:
    """Bind actual provider/application source and dependency manifests inside the candidate."""
    if any(not (root / directory).is_dir() for directory in ("apps", "core", "shared")):
        raise ValueError("candidate source tree is incomplete")
    files = sorted(
        path
        for directory in ("apps", "core", "shared")
        for path in (root / directory).rglob("*.py")
        if "__pycache__" not in path.parts
    )
    files.extend(root / name for name in ("pyproject.toml", "requirements-prod.txt"))
    if not files or any(not path.is_file() for path in files):
        raise ValueError("candidate source tree is incomplete")
    manifest = {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in files
    }
    return rehearsal_digest(manifest)


def verify_candidate_source(root: Path, candidate_sha: str) -> str:
    """Bind evidence to either the image build identity or a clean exact Git checkout."""
    identity_path = root / ".agom-build-identity.json"
    if identity_path.is_file():
        try:
            payload: object = json.loads(identity_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("REHEARSAL_CANDIDATE_SOURCE_INVALID") from exc
        if not isinstance(payload, dict) or payload.get("source_commit") != candidate_sha:
            raise ValueError("REHEARSAL_CANDIDATE_SOURCE_MISMATCH")
        release_manifest_value = os.environ.get("AGOM_RELEASE_MANIFEST_PATH", "").strip()
        runtime_image_id = os.environ.get("AGOM_CANDIDATE_IMAGE_ID", "").strip()
        if (
            not release_manifest_value
            or re.fullmatch(r"sha256:[0-9a-f]{64}", runtime_image_id) is None
        ):
            raise ValueError("REHEARSAL_CANDIDATE_SOURCE_UNATTESTED")
        release_manifest_path = Path(release_manifest_value)
        if not release_manifest_path.is_absolute():
            release_manifest_path = root / release_manifest_path
        if release_manifest_path.is_symlink() or not release_manifest_path.is_file():
            raise ValueError("REHEARSAL_CANDIDATE_SOURCE_UNATTESTED")
        try:
            release_payload: object = json.loads(release_manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("REHEARSAL_CANDIDATE_SOURCE_INVALID") from exc
        if (
            not isinstance(release_payload, dict)
            or release_payload.get("source_commit") != candidate_sha
            or release_payload.get("image_id") != runtime_image_id
        ):
            raise ValueError("REHEARSAL_CANDIDATE_SOURCE_MISMATCH")
        return "image_release_manifest"
    if not (root / ".git").exists():
        raise ValueError("REHEARSAL_CANDIDATE_SOURCE_UNATTESTED")
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("REHEARSAL_CANDIDATE_SOURCE_UNATTESTED") from exc
    if head != candidate_sha:
        raise ValueError("REHEARSAL_CANDIDATE_SOURCE_MISMATCH")
    if status:
        raise ValueError("REHEARSAL_CANDIDATE_SOURCE_DIRTY")
    return "clean_git_checkout"


def verify_candidate_release_image(root: Path, candidate_sha: str) -> tuple[str, str]:
    """Require a candidate source attestation backed by the exact runtime image digest."""

    attestation = verify_candidate_source(root, candidate_sha)
    image_id = os.environ.get("AGOM_CANDIDATE_IMAGE_ID", "").strip()
    if (
        attestation != "image_release_manifest"
        or re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is None
    ):
        raise ValueError("REHEARSAL_CANDIDATE_IMAGE_UNATTESTED")
    return attestation, image_id


def canonical_publication_policy_evidence(policy: PublicationPolicy) -> dict[str, object]:
    """Return JSON-safe canonical content, digest and identity for a publication policy."""

    content = publication_policy_content_payload(policy)
    content_hash = publication_policy_content_hash(policy)
    return {
        "content": content,
        "content_sha256": content_hash,
        "identity": policy.identity,
    }


def _probe(
    *,
    dataset: Literal["equity.quote.snapshot", "equity.valuation.fact"],
    fetch: Callable[[], list[QuoteSnapshot] | list[ValuationFact]],
    sample: tuple[str, ...],
    target_date: date,
    capture: RehearsalHttpCapture,
    response_context: RehearsalResponseContext | None = None,
    receipt_start: int | None = None,
    receipt_end: int | None = None,
    captured_started_at: datetime | None = None,
    captured_finished_at: datetime | None = None,
) -> dict[str, object]:
    if (captured_started_at is None) != (captured_finished_at is None):
        raise ValueError("captured probe clocks must be provided together")
    started = captured_started_at or datetime.now(UTC)
    first_receipt = len(capture.receipts) if receipt_start is None else receipt_start
    facts: list[QuoteSnapshot] | list[ValuationFact] = []
    try:
        if captured_started_at is not None:
            facts = fetch()
        else:
            with (
                capture.provider_probe(response_context)
                if response_context is not None
                else nullcontext()
            ):
                facts = fetch()
        finished = captured_finished_at or datetime.now(UTC)
        result = assess_market_probe(
            dataset=dataset,
            facts=facts,
            sample=sample,
            target_date=target_date,
            started_at=started,
            finished_at=finished,
        )
    except (AgomTradeProException, OSError, RuntimeError, ValueError, TypeError) as exc:
        # Provider exception text may contain transport credentials. Keep it out of artifacts.
        error_code = (
            exc.code
            if isinstance(exc, AgomTradeProException)
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,127}", exc.code)
            else "REHEARSAL_PROVIDER_FAILED"
        )
        result = {
            "dataset": dataset,
            "outcome": "failed",
            "requested": len(sample),
            "succeeded": 0,
            "failed": len(sample),
            "stored": 0,
            "issues": [{"code": error_code}],
            "started_at": started.isoformat(),
            "finished_at": (captured_finished_at or datetime.now(UTC)).isoformat(),
            "publication_updated": False,
        }
    last_receipt = len(capture.receipts) if receipt_end is None else receipt_end
    receipts = capture.receipts[first_receipt:last_receipt]
    result["receipt_indexes"] = list(range(first_receipt, last_receipt))
    successful_receipts = [
        receipt
        for receipt in receipts
        if receipt.status_code == 200 and receipt.body_bytes > 0 and not receipt.error_code
    ]
    if not successful_receipts:
        result["outcome"] = "blocked"
        result["transport_error_code"] = "REHEARSAL_REAL_RESPONSE_MISSING"
    if any(receipt.error_code for receipt in receipts):
        result["outcome"] = "blocked"
        result["transport_error_code"] = "REHEARSAL_TRANSPORT_FAILURE"
    if response_context is not None and (
        not receipts or any(receipt.response_artifact is None for receipt in receipts)
    ):
        result["outcome"] = "blocked"
        result["transport_error_code"] = "REHEARSAL_RETAINED_RESPONSE_MISSING"
    response_hashes = {
        receipt.body_sha256 for receipt in successful_receipts if receipt.body_sha256
    }
    if successful_receipts and any(
        isinstance(fact, ValuationFact) and fact.raw_payload_hash not in response_hashes
        for fact in facts
    ):
        result["outcome"] = "blocked"
        result["transport_error_code"] = "REHEARSAL_SOURCE_RESPONSE_MISMATCH"
    return result


def _quote_session_probe(
    provider: SessionQuoteBatchProviderProtocol,
    universe: tuple[str, ...],
    original: tuple[str, ...],
    target: date,
    capture: RehearsalHttpCapture,
    context: RehearsalResponseContext | None,
) -> tuple[dict[str, object], tuple[str, ...], dict[str, object] | None]:
    """Use one daily batch and require separate retained evidence for every halt."""
    started = datetime.now(UTC)
    first = len(capture.receipts)
    with capture.provider_probe(context) if context is not None else nullcontext():
        rows = provider.fetch_quote_snapshots_for_session(list(universe), target)
    returned = {row.asset_code for row in rows}
    if len(returned) != len(rows) or not returned.issubset(universe):
        raise DataFetchError("Quote scope mismatch", code="REHEARSAL_QUOTE_SCOPE_INVALID")
    sample = original
    adjustment: dict[str, object] | None = None
    if context is not None and not returned.issuperset(original):
        gaps = tuple(sorted(set(universe) - returned))
        factory = getattr(provider, "model_market_source", None)
        source = factory(tolerance=0.01) if callable(factory) else None
        if not isinstance(source, TargetSessionSuspensionPort):
            raise DataFetchError("Missing halt source", code="REHEARSAL_SUSPENSION_UNAVAILABLE")
        index = len(capture.receipts)
        halt_context = replace(context, provider_format=SUSPENSION_FORMAT, sample_codes=gaps)
        with capture.provider_probe(halt_context):
            proven = source.target_session_suspensions(gaps, target)
        if proven != gaps or index == first or len(capture.receipts) != index + 1:
            raise DataFetchError("Unverified halt", code="REHEARSAL_SUSPENSION_UNVERIFIED")
        sample = replenish_quote_sample(universe, proven, len(original))
        adjustment = {
            "original_sample": list(original),
            "suspended_codes": list(proven),
            "replacements": sorted(set(sample) - set(original)),
            "receipt_index": index,
        }
    selected = set(sample)
    facts = [row for row in rows if row.asset_code in selected]
    result = _probe(
        dataset="equity.quote.snapshot",
        fetch=lambda: facts,
        sample=sample,
        target_date=target,
        capture=capture,
        response_context=context,
        receipt_start=first,
        captured_started_at=started,
        captured_finished_at=datetime.now(UTC),
    )
    return result, sample, adjustment


def run_market_provider_rehearsal(
    *,
    quote_provider_id: int,
    valuation_provider_id: int,
    candidate_sha: str,
    source_root: Path,
    target_trade_date: date | None = None,
    sample_size: int = 50,
    max_dispatches: int = 100,
    max_seconds: float = 180.0,
    response_evidence_root: Path | None = None,
    provider_identities: tuple[RehearsalProviderIdentity, ...] | None = None,
    max_response_bytes: int = 8_000_000,
    max_total_response_bytes: int = 32_000_000,
) -> dict[str, object]:
    """Probe configured live providers in a database-enforced read-only transaction.

    This command reports provider-read evidence only. Release eligibility also
    requires independent capacity, source-unit, staging-write and regression
    evidence; the probe must never substitute for that combined gate.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", candidate_sha):
        raise ValueError("candidate_sha must be a full lowercase commit SHA")
    if (response_evidence_root is None) != (provider_identities is None):
        raise ValueError("REHEARSAL_RETENTION_CONTEXT_REQUIRED")
    identities: dict[str, RehearsalProviderIdentity] = {}
    identity_digest = ""
    if provider_identities is not None:
        checked = parse_rehearsal_identities(rehearsal_identities_payload(provider_identities))
        identities = {identity.role: identity for identity in checked}
        if identities["quote"].source != "tushare" or identities["valuation"].source not in {
            "tushare",
            "tencent",
        }:
            raise ValueError("REHEARSAL_RESPONSE_FORMAT_UNSUPPORTED")
        if (
            identities["quote"].provider_id != quote_provider_id
            or identities["valuation"].provider_id != valuation_provider_id
        ):
            raise ValueError("REHEARSAL_PROVIDER_IDENTITY_MISMATCH")
        verify_configured_rehearsal_identities(checked)
        identity_digest = rehearsal_identities_digest(checked)
    if connection.vendor != "postgresql" or connection.in_atomic_block:
        raise DataFetchError(
            "Rehearsal requires a fresh PostgreSQL transaction",
            code="REHEARSAL_READ_ONLY_UNAVAILABLE",
        )
    if min(quote_provider_id, valuation_provider_id) <= 0:
        raise ValueError("explicit configured provider ids are required")
    started = datetime.now(UTC)
    source_attestation, candidate_image_id = verify_candidate_release_image(
        source_root, candidate_sha
    )
    source_digest = market_rehearsal_source_digest(source_root)
    response_store = (
        RehearsalResponseStore(
            response_evidence_root,
            max_responses=max_dispatches,
            max_response_bytes=max_response_bytes,
            max_total_bytes=max_total_response_bytes,
        )
        if response_evidence_root is not None
        else None
    )
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", ["30000"])
        candidate_rows = tuple(
            sorted(
                str(code or "").strip().upper() for code in list_active_stock_codes_for_backfill()
            )
        )
        candidate_active_universe = tuple(sorted(set(candidate_rows)))
        registered_universe: tuple[str, ...] = ()
        universe: tuple[str, ...] = ()
        target_scope_evidence: dict[str, object] = {
            "target_date_scope_status": "unavailable",
            "scope_policy": "exclude_only_verified_list_date_after_target",
            "candidate_active_asset_count": len(candidate_active_universe),
            "candidate_active_asset_codes_sha256": rehearsal_digest(candidate_active_universe),
            "target_requested_asset_count": 0,
            "target_requested_asset_codes_sha256": rehearsal_digest(()),
            "excluded_not_yet_listed_count": 0,
            "excluded_not_yet_listed_evidence": [],
            "unknown_listing_date_count": 0,
            "unknown_listing_date_codes": [],
            "unknown_listing_date_codes_sha256": rehearsal_digest(()),
            "unknown_listing_date_codes_sample": [],
        }
        sample: tuple[str, ...] = ()
        adjustment: dict[str, object] | None = None
        eligible_universe: tuple[str, ...] = ()
        excluded_universe: tuple[str, ...] = ()
        valuation_missing_target_session_codes: tuple[str, ...] = ()
        valuation_missing_target_session_reasons: list[dict[str, str]] = []
        valuation_policy_identity = ""
        valuation_minimum_coverage_ratio: float | None = None
        valuation_coverage_ratio: float | None = None
        valuation_outcome = ""
        valuation_sample: tuple[str, ...] = ()
        valuation_policy_sha256 = ""
        valuation_policy_snapshot: dict[str, object] | None = None
        valuation_scope: list[ValuationFact] = []
        valuation_scope_context: RehearsalResponseContext | None = None
        valuation_receipt_start = 0
        valuation_receipt_end = 0
        valuation_call_started: datetime | None = None
        valuation_call_finished: datetime | None = None
        target_date: date | None = target_trade_date
        stage_error_code = ""
        probes: list[dict[str, object]] = []
        capture = (
            RehearsalHttpCapture(max_dispatches=max_dispatches, max_seconds=max_seconds)
            if response_store is None
            else RehearsalHttpCapture(
                max_dispatches=max_dispatches,
                max_seconds=max_seconds,
                max_body_bytes=max_response_bytes,
                response_store=response_store,
            )
        )
        with capture:
            if target_date is None:
                try:
                    target_date = latest_completed_cn_market_session(started)
                except (
                    AgomTradeProException,
                    OSError,
                    PermissionError,
                    RuntimeError,
                    TypeError,
                    ValueError,
                ):
                    stage_error_code = "REHEARSAL_CALENDAR_UNAVAILABLE"
            if target_date is None:
                stage_error_code = stage_error_code or "REHEARSAL_SESSION_UNAVAILABLE"
            if target_date is not None and not stage_error_code:
                try:
                    target_scope = build_target_date_a_share_universe_scope(target_date)
                    if (
                        len(candidate_rows) != len(candidate_active_universe)
                        or target_scope.target_date != target_date
                        or tuple(target_scope.candidate_codes) != candidate_active_universe
                    ):
                        raise ValueError("target-date scope differs from current active universe")
                    registered_universe = tuple(target_scope.requested_codes)
                    universe = registered_universe
                    if not registered_universe:
                        raise ValueError("target-date universe is empty")
                    excluded_evidence = [
                        {
                            "asset_code": item.asset_code,
                            "list_date": item.list_date.isoformat(),
                            "reason_code": item.reason_code,
                            "evidence_source": item.evidence_source,
                        }
                        for item in target_scope.excluded_not_yet_listed
                    ]
                    unknown_codes = tuple(target_scope.unknown_listing_date_codes)
                    target_scope_evidence = {
                        "target_date_scope_status": "resolved",
                        "scope_policy": "exclude_only_verified_list_date_after_target",
                        "candidate_active_asset_count": len(candidate_active_universe),
                        "candidate_active_asset_codes_sha256": rehearsal_digest(
                            candidate_active_universe
                        ),
                        "target_requested_asset_count": len(registered_universe),
                        "target_requested_asset_codes_sha256": rehearsal_digest(
                            registered_universe
                        ),
                        "excluded_not_yet_listed_count": len(excluded_evidence),
                        "excluded_not_yet_listed_evidence": excluded_evidence,
                        "unknown_listing_date_count": len(unknown_codes),
                        "unknown_listing_date_codes": list(unknown_codes),
                        "unknown_listing_date_codes_sha256": rehearsal_digest(unknown_codes),
                        "unknown_listing_date_codes_sample": list(unknown_codes[:20]),
                    }
                except (
                    AgomTradeProException,
                    OSError,
                    PermissionError,
                    RuntimeError,
                    TypeError,
                    ValueError,
                ) as exc:
                    stage_error_code = _eligible_scope_error_code(exc)
                    if stage_error_code == "REHEARSAL_PROVIDER_FAILED":
                        stage_error_code = "REHEARSAL_TARGET_SCOPE_INVALID"
            if target_date is not None and not stage_error_code:
                try:
                    registry = get_provider_registry()
                    quotes = registry.get_by_id(quote_provider_id)
                    valuations = registry.get_by_id(valuation_provider_id)
                except (
                    AgomTradeProException,
                    OSError,
                    PermissionError,
                    RuntimeError,
                    TypeError,
                    ValueError,
                ):
                    stage_error_code = "REHEARSAL_PROVIDER_SETUP_FAILED"
                    quotes = None
                    valuations = None
                if not isinstance(quotes, SessionQuoteBatchProviderProtocol) or not isinstance(
                    valuations, CurrentValuationBatchProviderProtocol
                ):
                    stage_error_code = stage_error_code or "REHEARSAL_PROVIDER_UNAVAILABLE"
                elif identities and any(
                    not isinstance(provider, _SourceIdentity)
                    or not rehearsal_identity_matches_adapter_source(
                        identities[role], adapter_source=provider.provider_source()
                    )
                    for role, provider in (("quote", quotes), ("valuation", valuations))
                ):
                    stage_error_code = "REHEARSAL_PROVIDER_IDENTITY_MISMATCH"
                else:
                    try:
                        assert target_date is not None
                        valuation_scope_context = (
                            RehearsalResponseContext(
                                candidate_sha=candidate_sha,
                                target_trade_date=target_date.isoformat(),
                                universe_sha256=rehearsal_digest(universe),
                                provider_identities_sha256=identity_digest,
                                provider_id=identities["valuation"].provider_id,
                                provider_source=identities["valuation"].source,
                                endpoint_id=identities["valuation"].endpoint_id,
                                dataset="equity.valuation.fact",
                                sample_codes=registered_universe,
                                provider_format=(
                                    TENCENT_PROVIDER_FORMAT
                                    if identities["valuation"].source == "tencent"
                                    else TUSHARE_PROVIDER_FORMAT
                                ),
                            )
                            if identities
                            else None
                        )
                        valuation_receipt_start = len(capture.receipts)
                        valuation_call_started = datetime.now(UTC)
                        with (
                            capture.provider_probe(valuation_scope_context)
                            if valuation_scope_context is not None
                            else nullcontext()
                        ):
                            valuation_scope = valuations.fetch_current_valuations(
                                list(registered_universe), target_date
                            )
                        valuation_call_finished = datetime.now(UTC)
                        valuation_receipt_end = len(capture.receipts)
                        requested = set(registered_universe)
                        returned = [fact.asset_code for fact in valuation_scope]
                        eligible_universe = tuple(
                            sorted(
                                fact.asset_code
                                for fact in valuation_scope
                                if fact.val_date == target_date
                            )
                        )
                        if (
                            not registered_universe
                            or len(returned) != len(set(returned))
                            or len(eligible_universe) != len(set(eligible_universe))
                            or not set(returned).issubset(requested)
                        ):
                            raise ValueError("invalid valuation eligibility scope")
                        valuation_missing_target_session_codes = tuple(
                            sorted(requested - set(eligible_universe))
                        )
                        from .publication_policy_repository import (
                            PublicationPolicyRepository,
                        )

                        policy = PublicationPolicyRepository().get_active("equity.valuation.fact")
                        if policy is None:
                            raise ValueError("valuation policy unavailable")
                        valuation_policy_identity = policy.identity
                        valuation_minimum_coverage_ratio = policy.minimum_coverage_ratio
                        valuation_policy_snapshot = canonical_publication_policy_evidence(policy)
                        valuation_policy_sha256 = str(valuation_policy_snapshot["content_sha256"])
                        valuation_coverage_ratio = len(eligible_universe) / len(registered_universe)
                        if valuation_missing_target_session_codes:
                            if (
                                not policy.allow_partial
                                or not policy.uses_versioned_evidence
                                or valuation_coverage_ratio < policy.minimum_coverage_ratio
                            ):
                                raise ValueError("valuation coverage below active policy")
                            valuation_outcome = "partial"
                            valuation_missing_target_session_reasons = [
                                {
                                    "asset_code": asset_code,
                                    "reason_code": "valuation_source_data_unavailable",
                                }
                                for asset_code in valuation_missing_target_session_codes
                            ]
                        else:
                            valuation_outcome = "success"
                        eligible_universe = registered_universe
                        sample = select_rehearsal_sample(eligible_universe, sample_size)
                        valuation_sample = select_rehearsal_sample(
                            tuple(
                                sorted(
                                    set(registered_universe)
                                    - set(valuation_missing_target_session_codes)
                                )
                            ),
                            sample_size,
                        )
                    except (
                        AgomTradeProException,
                        OSError,
                        PermissionError,
                        RuntimeError,
                        TypeError,
                        ValueError,
                    ) as exc:
                        stage_error_code = _eligible_scope_error_code(exc)

                    def response_context(
                        role: str,
                        dataset: Literal["equity.quote.snapshot", "equity.valuation.fact"],
                    ) -> RehearsalResponseContext | None:
                        if not identities:
                            return None
                        identity = identities[role]
                        assert target_date is not None
                        return RehearsalResponseContext(
                            candidate_sha=candidate_sha,
                            target_trade_date=target_date.isoformat(),
                            universe_sha256=rehearsal_digest(universe),
                            provider_identities_sha256=identity_digest,
                            provider_id=identity.provider_id,
                            provider_source=identity.source,
                            endpoint_id=identity.endpoint_id,
                            dataset=dataset,
                            sample_codes=sample,
                            provider_format=TUSHARE_PROVIDER_FORMAT,
                        )

                    if not stage_error_code:
                        sampled_valuations = [
                            fact
                            for fact in valuation_scope
                            if fact.asset_code in valuation_sample and fact.val_date == target_date
                        ]
                        valuation_probe = _probe(
                            dataset="equity.valuation.fact",
                            fetch=lambda: sampled_valuations,
                            sample=valuation_sample,
                            target_date=target_date,
                            capture=capture,
                            response_context=valuation_scope_context,
                            receipt_start=valuation_receipt_start,
                            receipt_end=valuation_receipt_end,
                            captured_started_at=valuation_call_started,
                            captured_finished_at=valuation_call_finished,
                        )
                        if valuation_probe["outcome"] == "success":
                            valuation_probe.update(
                                {
                                    "outcome": valuation_outcome,
                                    "requested": len(registered_universe),
                                    "succeeded": len(eligible_universe)
                                    - len(valuation_missing_target_session_codes),
                                    "failed": len(valuation_missing_target_session_codes),
                                    "count_unit": "registered_asset",
                                    "valuation_coverage_ratio": valuation_coverage_ratio,
                                    "valuation_policy_identity": valuation_policy_identity,
                                    "valuation_minimum_coverage_ratio": valuation_minimum_coverage_ratio,
                                    "valuation_missing_target_session_codes": list(
                                        valuation_missing_target_session_codes
                                    ),
                                    "valuation_missing_target_session_reasons": (
                                        valuation_missing_target_session_reasons
                                    ),
                                    "issues": [
                                        {
                                            "asset_code": item["asset_code"],
                                            "code": item["reason_code"],
                                        }
                                        for item in valuation_missing_target_session_reasons
                                    ],
                                }
                            )
                        try:
                            quote_probe, sample, adjustment = _quote_session_probe(
                                quotes,
                                registered_universe,
                                sample,
                                target_date,
                                capture,
                                response_context("quote", "equity.quote.snapshot"),
                            )
                            probes = [valuation_probe, quote_probe]
                        except (
                            AgomTradeProException,
                            OSError,
                            RuntimeError,
                            TypeError,
                            ValueError,
                        ) as exc:
                            stage_error_code = _eligible_scope_error_code(exc)
        transport = capture.to_dict()
        within_budget = time.monotonic() - capture.started <= max_seconds
    if provider_identities is not None:
        verify_configured_rehearsal_identities(checked)
    source_unchanged = source_digest == market_rehearsal_source_digest(source_root)
    final_attestation, final_image_id = verify_candidate_release_image(source_root, candidate_sha)
    if final_attestation != source_attestation or final_image_id != candidate_image_id:
        raise ValueError("REHEARSAL_CANDIDATE_IMAGE_CHANGED")
    outcome = (
        "success"
        if within_budget
        and source_unchanged
        and not stage_error_code
        and len(probes) == 2
        and all(
            probe["outcome"]
            == (
                "partial"
                if probe.get("dataset") == "equity.valuation.fact"
                and valuation_outcome == "partial"
                else "success"
            )
            for probe in probes
        )
        else "blocked"
    )
    return {
        "schema": "market.provider-rehearsal.v1",
        "mode": "read_only_live_provider",
        "candidate_sha": candidate_sha,
        "candidate_image_id": candidate_image_id,
        "source_tree_sha256": source_digest,
        "candidate_source_attestation": source_attestation,
        "source_unchanged": source_unchanged,
        "outcome": outcome,
        "release_ready": False,
        "remaining_release_gates": [
            "real_response_unit_replay",
            "full_universe_capacity",
            "isolated_write_rehearsal",
            "candidate_regression_evidence",
        ],
        "started_at": started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "target_trade_date": target_date.isoformat() if target_date is not None else None,
        "stage_error_code": stage_error_code,
        "universe_count": len(universe),
        "registered_universe_count": len(candidate_active_universe),
        **target_scope_evidence,
        "asset_codes": list(universe),
        "universe_sha256": rehearsal_digest(universe),
        "eligible_asset_codes": list(eligible_universe),
        "eligible_asset_count": len(eligible_universe),
        "excluded_asset_codes": list(excluded_universe),
        "excluded_asset_count": len(excluded_universe),
        "valuation_missing_target_session_codes": list(valuation_missing_target_session_codes),
        "valuation_missing_target_session_reasons": valuation_missing_target_session_reasons,
        "valuation_requested_count": len(registered_universe),
        "valuation_returned_count": len(eligible_universe)
        - len(valuation_missing_target_session_codes),
        "valuation_coverage_ratio": valuation_coverage_ratio,
        "valuation_outcome": valuation_outcome,
        "valuation_policy_identity": valuation_policy_identity,
        "valuation_policy_sha256": valuation_policy_sha256,
        "valuation_policy_snapshot": valuation_policy_snapshot,
        "valuation_minimum_coverage_ratio": valuation_minimum_coverage_ratio,
        **({"quote_sample_adjustment": adjustment} if adjustment is not None else {}),
        "sample": list(sample),
        "sample_sha256": rehearsal_digest(sample),
        "sample_size": len(sample),
        "valuation_sample": list(valuation_sample),
        "valuation_sample_sha256": rehearsal_digest(valuation_sample),
        "quote_provider_id": quote_provider_id,
        "provider_identities": rehearsal_identities_payload(provider_identities or ()),
        "provider_identities_sha256": identity_digest,
        "response_retention_enabled": response_store is not None,
        "valuation_provider_id": valuation_provider_id,
        "probes": probes,
        "transport": transport,
        "stored": 0,
        "publication_updated": False,
        "database_read_only": True,
        "capacity_estimate": None,
        "capacity_note": "Transport dispatches are measured; vendor quota, full-scale locks and write cost need separate evidence.",
    }
