"""Read authenticated financial scope authorizations from append-only events."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Literal

from django.db import DatabaseError

from apps.data_center.application.financial_capacity_contracts import (
    GovernedFinancialCapacityRehearsalCeiling,
    GovernedFinancialProductionCeiling,
    GovernedFinancialQualificationCeiling,
)
from apps.data_center.application.financial_scope_capacity_input import (
    FinancialScopeCapacityInputError,
)
from apps.data_center.application.financial_scope_discovery_governance import (
    FinancialScopeSingleOwnerPolicySource,
    parse_financial_scope_discovery_authorization,
    parse_financial_scope_manifest_review,
    parse_financial_scope_single_owner_policy,
)
from apps.data_center.domain.financial_scope_discovery import (
    FinancialScopeDiscoveryAuthorization,
    FinancialScopeDiscoveryBinding,
    FinancialScopeDiscoveryCandidate,
    FinancialScopeDiscoveryError,
    FinancialScopeManifestReview,
    FinancialScopeSingleOwnerPolicy,
)
from apps.data_center.infrastructure.models import (
    AssetMasterModel,
    FinancialCapacityGovernanceRecordModel,
    FinancialCapacityOwnerApprovalEventModel,
)


class DjangoFinancialScopeDiscoveryAuthorizationSource:
    """Return only the unique non-revoked, separately authenticated owner event."""

    def get(
        self,
        *,
        binding: FinancialScopeDiscoveryBinding,
        asset_codes: tuple[str, ...],
        now: datetime,
    ) -> FinancialScopeDiscoveryAuthorization | None:
        """Read an exact owner approval without writing or inferring authority."""

        matches: list[FinancialScopeDiscoveryAuthorization] = []
        rows = (
            FinancialCapacityGovernanceRecordModel._default_manager.filter(
                stage=FinancialCapacityGovernanceRecordModel.SCOPE_DISCOVERY,
                revocation__isnull=True,
            )
            .select_related("owner_approval_event")
            .iterator(chunk_size=100)
        )
        for row in rows:
            if not isinstance(row.record, Mapping):
                continue
            try:
                authorization = parse_financial_scope_discovery_authorization(row.record)
                authorization.validate(binding=binding, asset_codes=asset_codes, now=now)
            except (FinancialScopeDiscoveryError, TypeError, ValueError):
                continue
            if (
                row.approval_id == authorization.approval_id
                and row.created_by == authorization.recorded_by
                and _has_matching_owner_event(row, authorization)
            ):
                matches.append(authorization)
        return matches[0] if len(matches) == 1 else None


class DjangoFinancialScopeSingleOwnerPolicySource:
    """Read the unique active, owner-approved, unrevoked single-owner policy record."""

    def get_active(
        self,
        *,
        environment: Literal["isolated", "production"],
        now: datetime,
    ) -> FinancialScopeSingleOwnerPolicy | None:
        """Return ``None`` (dual control) unless exactly one policy is currently valid."""

        matches: list[FinancialScopeSingleOwnerPolicy] = []
        rows = (
            FinancialCapacityGovernanceRecordModel._default_manager.filter(
                stage=FinancialCapacityGovernanceRecordModel.SINGLE_OWNER_APPROVAL_POLICY,
                revocation__isnull=True,
            )
            .select_related("owner_approval_event")
            .iterator(chunk_size=100)
        )
        for row in rows:
            if not isinstance(row.record, Mapping):
                continue
            try:
                policy = parse_financial_scope_single_owner_policy(row.record)
            except (FinancialScopeDiscoveryError, TypeError, ValueError):
                continue
            event = _owner_event(row)
            if (
                policy.environment == environment
                and policy.approved_at <= now
                and (policy.expires_at is None or now < policy.expires_at)
                and row.approval_id == policy.approval_id
                and row.created_by == policy.recorded_by
                and event is not None
                and event.event_id == policy.event_id
                and event.approved_by == policy.approved_by
                and event.approved_at == policy.approved_at
                and event.approval_receipt_sha256 == policy.receipt_sha256
                and event.record_sha256 == _record_sha256(row.record)
            ):
                matches.append(policy)
        return matches[0] if len(matches) == 1 else None


class DjangoFinancialScopeManifestReviewSource:
    """Return one authenticated owner review and one reviewer event under the active mode.

    Without an active single-owner policy only dual-control reviews are returned.
    """

    def __init__(self, policy_source: FinancialScopeSingleOwnerPolicySource | None = None) -> None:
        """Inject the policy port; the Django reader is the default."""

        self._policy_source: FinancialScopeSingleOwnerPolicySource = (
            policy_source or DjangoFinancialScopeSingleOwnerPolicySource()
        )

    def get(
        self,
        *,
        candidate: FinancialScopeDiscoveryCandidate,
        environment: Literal["isolated", "production"],
        report_sha256: str,
        now: datetime,
    ) -> tuple[FinancialScopeManifestReview, FinancialScopeManifestReview] | None:
        """Read dual approvals bound to exact manifest/report digests and environment."""

        by_role: dict[str, list[FinancialScopeManifestReview]] = {
            "data_owner": [],
            "independent_reviewer": [],
        }
        try:
            # Read the policy only after the stream ends and only when a single-owner review
            # exists, so the default dual-control path issues no extra query.
            pending_single_owner: list[FinancialScopeManifestReview] = []
            rows = (
                FinancialCapacityGovernanceRecordModel._default_manager.filter(
                    stage=FinancialCapacityGovernanceRecordModel.SCOPE_MANIFEST_REVIEW,
                    revocation__isnull=True,
                )
                .select_related("owner_approval_event")
                .iterator(chunk_size=100)
            )
            for row in rows:
                if not isinstance(row.record, Mapping):
                    continue
                try:
                    review = parse_financial_scope_manifest_review(row.record)
                    review.validate(
                        candidate=candidate,
                        environment=environment,
                        report_sha256=report_sha256,
                        now=now,
                    )
                except (FinancialScopeDiscoveryError, TypeError, ValueError):
                    continue
                if (
                    row.approval_id == review.approval_id
                    and row.created_by == review.recorded_by
                    and _has_matching_review_event(row, review)
                ):
                    if review.review_mode == "single_owner":
                        pending_single_owner.append(review)
                    else:
                        by_role[review.role].append(review)
            if pending_single_owner:
                policy = self._policy_source.get_active(environment=environment, now=now)
                for review in pending_single_owner:
                    if policy is not None and policy.permits(review, now=now):
                        by_role[review.role].append(review)
        except DatabaseError:
            raise FinancialScopeCapacityInputError(
                "FINANCIAL_CAPACITY_SCOPE_APPROVAL_REQUIRED"
            ) from None
        if len(by_role["data_owner"]) != 1 or len(by_role["independent_reviewer"]) != 1:
            return None
        return by_role["data_owner"][0], by_role["independent_reviewer"][0]


class DjangoFinancialScopeDiscoveryUniverseSource:
    """Read the complete current active stock universe in deterministic order."""

    def get_active_asset_codes(self) -> tuple[str, ...]:
        """Return every active SSE/SZSE/BSE stock without filtering malformed rows."""

        raw_codes = tuple(
            AssetMasterModel._default_manager.filter(
                asset_type="stock",
                exchange__in=("SSE", "SZSE", "BSE"),
                is_active=True,
            )
            .order_by("code")
            .values_list("code", flat=True)
        )
        if any(type(code) is not str for code in raw_codes):
            raise FinancialScopeDiscoveryError("FINANCIAL_SCOPE_DISCOVERY_UNIVERSE_INVALID")
        return raw_codes


def self_approval_allowed(
    parsed: (
        FinancialScopeDiscoveryAuthorization
        | FinancialScopeManifestReview
        | FinancialScopeSingleOwnerPolicy
        | GovernedFinancialQualificationCeiling
        | GovernedFinancialCapacityRehearsalCeiling
        | GovernedFinancialProductionCeiling
    ),
    *,
    now: datetime,
    policy_source: FinancialScopeSingleOwnerPolicySource | None = None,
) -> bool:
    """Return whether the approver may also be the recorder of this governance record.

    Dual control (the default) never allows it. The single-owner policy itself is the Owner's own
    decision. Reviews and ceilings qualify only while an active policy of the same Owner exists.
    """

    if isinstance(parsed, FinancialScopeSingleOwnerPolicy):
        return True
    if isinstance(parsed, FinancialScopeDiscoveryAuthorization):
        return False
    source = policy_source or DjangoFinancialScopeSingleOwnerPolicySource()
    if isinstance(parsed, FinancialScopeManifestReview):
        policy = source.get_active(environment=parsed.environment, now=now)
        return policy is not None and policy.permits(parsed, now=now)
    environment = parsed.binding.environment
    if environment not in {"isolated", "production"}:
        return False
    policy = source.get_active(
        environment="production" if environment == "production" else "isolated", now=now
    )
    return policy is not None and policy.approved_by == parsed.approved_by


def _has_matching_owner_event(
    row: FinancialCapacityGovernanceRecordModel,
    authorization: FinancialScopeDiscoveryAuthorization,
) -> bool:
    """Check event identity, approval receipt, actor, timestamp, and exact JSON digest."""

    event = _owner_event(row)
    return bool(
        event is not None
        and event.event_id == authorization.event_id
        and event.approved_by == authorization.approved_by
        and event.approved_at == authorization.approved_at
        and event.approval_receipt_sha256 == authorization.receipt_sha256
        and event.record_sha256 == _record_sha256(row.record)
    )


def _has_matching_review_event(
    row: FinancialCapacityGovernanceRecordModel,
    review: FinancialScopeManifestReview,
) -> bool:
    """Check one distinct authenticated reviewer event bound to the saved payload."""

    event = _owner_event(row)
    return bool(
        event is not None
        and event.event_id == review.event_id
        and event.approved_by == review.approved_by
        and event.approved_at == review.approved_at
        and event.approval_receipt_sha256 == review.receipt_sha256
        and event.record_sha256 == _record_sha256(row.record)
    )


def _owner_event(
    row: FinancialCapacityGovernanceRecordModel,
) -> FinancialCapacityOwnerApprovalEventModel | None:
    """Return the related authenticated event, distinguishing absence from other errors."""

    try:
        return row.owner_approval_event
    except FinancialCapacityOwnerApprovalEventModel.DoesNotExist:
        return None


def _record_sha256(record: object) -> str:
    """Hash the exact canonical JSON payload used by the owner approval command."""

    if not isinstance(record, Mapping):
        return ""
    try:
        encoded = json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(encoded).hexdigest()


__all__ = [
    "DjangoFinancialScopeDiscoveryAuthorizationSource",
    "DjangoFinancialScopeManifestReviewSource",
    "DjangoFinancialScopeSingleOwnerPolicySource",
    "self_approval_allowed",
    "DjangoFinancialScopeDiscoveryUniverseSource",
]
