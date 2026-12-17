"""Management-only registration of a signed R2 policy from a published snapshot."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from django.db import connection, transaction
from django.utils import timezone

from apps.data_center.application.publication_utils import member_reference, publication_hash
from apps.data_center.composition import get_canonical_publication_repository
from apps.data_center.domain.control_plane import PublicationMember, PublicationState
from apps.research.application.r2_market_structure_trial_policy_registry import (
    R2TrialPolicyRegistryUnavailable as Unavailable,
)
from apps.research.application.r2_market_structure_trial_policy_registry import (
    RegisterR2MarketStructureTrialPolicy,
    RegisterR2MarketStructureTrialPolicyCommand,
)
from apps.research.domain.r2_market_structure_trial_contracts import (
    R2MarketStructureTrialPolicy,
    R2PublicationProjectionSeal,
    R2PublicationRef,
)
from apps.research.infrastructure.r2_market_structure_trial_policy_repository import (
    DjangoR2TrialPolicyRegistryClock,
    _DjangoR2TrialPolicyRegistryStore,
)
from apps.research.infrastructure.r2_registration import (
    R2OwnerRelease,
    locked_r2_record,
    read_r2_authorization,
)

_DATASET = "research.market_structure.v1"
_PIT = "data_center_pit_fact_version"


def _verify_scope(release: R2OwnerRelease, rows: list[PublicationMember]) -> None:
    policy = release.policy
    expected = {
        f"asset_group:{release.group}|r{release.revision}": "data_center_asset_group_revision",
        f"calendar:{release.calendar_id}": "data_center_market_structure_period_calendar",
        **{f"actor:{actor}": "data_center_investor_actor_definition" for actor in release.actors},
        **{
            f"member:{month}|{release.group}|r{release.revision}|{code}": _PIT
            for month, codes in release.members.items()
            for code in codes
        },
    }
    series = {s.series_code: s for s in policy.measure_semantics}
    for code, semantic in series.items():
        expected[f"series:{code}|{semantic.series_version}"] = "data_center_market_structure_series"
        expected[f"flow:{code}"] = "data_center_investor_flow_definition"
    periods = {p.period_id: p for p in policy.expected_periods}
    refs = {
        (cell.period_id, cell.series_code, ref.evidence_id, ref.evidence_version, ref.content_hash)
        for cell in policy.expected_series_period_entries
        for ref in cell.expected_observation_refs
    }
    for row in rows:
        role, _, identity = row.natural_key.partition(":")
        if role != "observation" and expected.pop(row.natural_key, None) != row.fact_table:
            raise Unavailable("R2 publication scope or fact table differs")
        if role not in {"member", "observation"}:
            continue
        month = identity.partition("|")[0]
        if (
            row.observed_at is None
            or row.observed_at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y%m") != month
        ):
            raise Unavailable("R2 observation month differs")
        foreign = role == "observation" and identity.split("|")[1] == release.foreign_series
        if foreign:
            # Source keys keep the actual observation month. Only the research cell is shifted.
            year, index = divmod(int(month[4:]) - 1 + release.lag_months, 12)
            month = f"{int(month[:4])+year:04d}{index+1:02d}"
        period = periods.get(month)
        if (
            period is None
            or row.observed_at is None
            or row.source_published_at is None
            or row.available_at is None
            or row.observed_at >= period.period_end
            or row.fetched_at is None
            or not row.source_published_at <= row.fetched_at <= release.cutoffs[month]
            or not row.source_published_at <= row.available_at <= release.cutoffs[month]
            or not re.fullmatch("[0-9a-f]{64}", row.raw_payload_hash)
        ):
            raise Unavailable("R2 PIT evidence missing or late")
        if role == "observation":
            _, code, asset = identity.split("|")
            ref = (month, code, row.fact_pk, str(row.revision_number), row.fact_content_hash)
            if (
                row.fact_table != _PIT
                or ref not in refs
                or row.source != series[code].source
                or row.observed_at > row.source_published_at
                or (foreign and asset != "market:" + release.foreign_scope)
                or (
                    not foreign
                    and asset
                    not in (release.etfs if code == release.etf_series else release.members[month])
                )
            ):
                raise Unavailable("R2 observation binding differs")
            refs.remove(ref)
    if expected or refs:
        raise Unavailable("R2 release omits required facts")


def _verify_publication(release: R2OwnerRelease) -> None:
    policy = release.policy
    repository = get_canonical_publication_repository()
    if repository.unit_of_work_key != "django:default":
        raise Unavailable("R2 publication must share the ledger transaction")
    root = repository.get_current(_DATASET, release.group)
    if (
        root is None
        or root.dataset_key != _DATASET
        or root.publication_key != release.group
        or root.state is not PublicationState.PUBLISHED
        or root.must_not_use_for_decision
        or root.blocked_reason
        or root.scope_blocks
        or root.superseded_at is not None
        or root.reinstated_at is not None
        or root.conflict_count
        or root.as_of is None
        or root.published_at is None
        or not max(release.cutoffs.values())
        <= root.as_of
        <= root.published_at
        <= policy.registered_at
        or root.publication_id != policy.taxonomy_publication_ref.publication_id
        or root.publication_hash != policy.taxonomy_publication_ref.publication_hash
        or root.coverage.publication_id != root.publication_id
        or root.coverage.missing_count
        or root.coverage.conflict_count
        or root.coverage.requested_count != root.member_count
        or root.coverage.selected_count != root.member_count
    ):
        raise Unavailable("R2 current complete publication unavailable")
    rows = sorted(repository.list_members(root.publication_id), key=lambda r: r.natural_key)
    if (
        len(rows) != root.member_count
        or len({r.member_id for r in rows}) != len(rows)
        or len({r.natural_key for r in rows}) != len(rows)
        or len({(r.fact_table, r.fact_pk) for r in rows}) != len(rows)
        or any(
            r.publication_id != root.publication_id
            or r.dataset_key != _DATASET
            or r.quality_status != "accepted"
            or not re.fullmatch("[0-9a-f]{64}", r.fact_content_hash)
            or r.observed_at is None
            or r.observed_at > root.as_of
            or r.available_at is None
            or r.available_at > root.published_at
            or r.fetched_at is None
            or r.fetched_at > root.published_at
            or (r.source_published_at is not None and r.source_published_at > r.available_at)
            for r in rows
        )
    ):
        raise Unavailable("R2 publication membership or knowledge clocks differ")
    _verify_scope(release, rows)
    if repository.get_fact_content_hashes(tuple(rows)) != {
        (r.fact_table, r.fact_pk): r.fact_content_hash for r in rows
    }:
        raise Unavailable("R2 current fact readback differs")
    refs = [member_reference(row) for row in rows]
    if publication_hash(refs, policy_identity=root.policy_version) != root.publication_hash:
        raise Unavailable("R2 published member digest differs")
    for calendar, seal in (
        (True, policy.calendar_projection_seal),
        (False, policy.taxonomy_projection_seal),
    ):
        digest = publication_hash(
            [r for r in refs if r.natural_key.startswith("calendar:") == calendar],
            policy_identity=root.policy_version,
        )
        ref = R2PublicationRef(
            "data_center", root.publication_id, root.policy_version, root.publication_hash, digest
        )
        if seal != R2PublicationProjectionSeal(ref, digest, root.published_at, root.published_at):
            raise Unavailable("R2 exact projection differs")


@dataclass(frozen=True)
class _OwnerProvider:
    release: R2OwnerRelease
    unit_of_work_key = "django:default"

    def get_exact(
        self, *, policy_id: str, policy_version: str, as_of: datetime
    ) -> R2MarketStructureTrialPolicy:
        """Revalidate the independently mounted authorization on each owner read."""
        current = read_r2_authorization(as_of)
        if current != self.release or (policy_id, policy_version) != (
            current.policy.policy_id,
            current.policy.policy_version,
        ):
            raise Unavailable("R2 signed authorization changed")
        _verify_publication(current)
        return current.policy


def register_authorized_r2(*, confirm: str | None) -> dict[str, str]:
    """Roll a preview back or durably register one confirmed owner fingerprint."""
    now = timezone.now()
    release = read_r2_authorization(now)
    if confirm is not None and confirm != release.fingerprint:
        raise Unavailable("R2 approval fingerprint differs")
    policy = release.policy
    command = RegisterR2MarketStructureTrialPolicyCommand(
        policy.policy_id, policy.policy_version, now
    )
    with transaction.atomic(durable=True):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        provider = _OwnerProvider(release)
        previous = locked_r2_record(policy)
        if previous is None:
            record = RegisterR2MarketStructureTrialPolicy(
                definition_provider=provider,
                store=_DjangoR2TrialPolicyRegistryStore(),
                clock=DjangoR2TrialPolicyRegistryClock(),
            ).execute(command)
        else:
            record = previous
        if locked_r2_record(policy) != record:
            raise Unavailable("R2 immutable readback differs")
        provider.get_exact(
            policy_id=policy.policy_id, policy_version=policy.policy_version, as_of=timezone.now()
        )
        if confirm is None:
            transaction.set_rollback(True)
    result = {
        "approval_id": release.approval_id,
        "fingerprint": release.fingerprint,
        "policy_id": policy.policy_id,
        "policy_version": policy.policy_version,
        "policy_hash": policy.content_hash,
        "publication_id": policy.taxonomy_publication_ref.publication_id,
        "outcome": "preview" if confirm is None else "replayed" if previous else "registered",
    }
    if confirm is not None:
        result.update(
            record_hash=record.record_hash, ledger_recorded_at=record.ledger_recorded_at.isoformat()
        )
    return result
