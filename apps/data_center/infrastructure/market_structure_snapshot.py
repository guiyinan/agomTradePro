"""Resolve the R2 publication graph from a closed set of canonical fact tables."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.db import models, transaction
from django.utils import timezone

from apps.data_center.application.publication_utils import member_reference
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    PublicationFactReference,
    PublicationMember,
)
from apps.data_center.domain.market_structure import validate_series_against_flow_definition
from apps.data_center.domain.research_data_foundation import (
    ASSET_GROUP_MEMBERSHIP_DATASET,
    INVESTOR_FLOW_OBSERVATION_DATASET,
    InvestorFlowObservation,
    PITAssetGroupMembership,
    validate_asset_group_membership,
    validate_investor_flow_observation,
)

from .market_structure_archive import HistoryArchive, read_history_archive
from .market_structure_models import (
    InvestorActorDefinitionModel,
    MarketStructurePeriodCalendarModel,
    MarketStructureSeriesDefinitionModel,
)
from .pit_models import PITFactVersionModel
from .publication_fact_write_lock import publication_fact_write_lock
from .research_data_foundation_models import AssetGroupRevisionModel, InvestorFlowDefinitionModel
from .research_data_foundation_repository import (
    ResearchDataFoundationRepository,
    _content_hash,
    _utc_iso,
)

MARKET_STRUCTURE_DATASET = "research.market_structure.v1"
MARKET_STRUCTURE_TABLES: tuple[type[models.Model], ...] = (
    AssetGroupRevisionModel,
    InvestorActorDefinitionModel,
    InvestorFlowDefinitionModel,
    MarketStructurePeriodCalendarModel,
    MarketStructureSeriesDefinitionModel,
    PITFactVersionModel,
)
_CN = ZoneInfo("Asia/Shanghai")


def _serialize(value: object) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    raise TypeError("Unsupported governance attribute")


def _definition(row: models.Model) -> PublicationFactReference:
    if isinstance(row, AssetGroupRevisionModel):
        group = row.to_domain()
        key = f"asset_group:{group.group_code}|r{group.revision}"
        body = asdict(group)
        observed = group.effective_at
        recorded = row.updated_at
        source = group.source
    elif isinstance(row, InvestorFlowDefinitionModel):
        flow = row.to_domain()
        key = f"flow:{flow.flow_code}"
        body = asdict(flow)
        observed = flow.effective_at
        recorded = row.updated_at
        source = flow.source
    elif isinstance(
        row,
        (
            InvestorActorDefinitionModel,
            MarketStructureSeriesDefinitionModel,
            MarketStructurePeriodCalendarModel,
        ),
    ):
        obj = row.to_domain()
        if isinstance(row, InvestorActorDefinitionModel):
            key = f"actor:{row.actor_code}"
        elif isinstance(row, MarketStructureSeriesDefinitionModel):
            key = f"series:{row.series_code}|{row.series_version}.0.0"
        else:
            key = f"calendar:{row.calendar_code}"
        body = asdict(obj)
        observed = obj.available_at
        recorded = row.created_at
        source = obj.source
    else:
        raise ValueError("Unexpected R2 table")
    digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), default=_serialize).encode()
    ).hexdigest()
    if not body["is_active"] or observed > recorded:
        raise ValueError("R2 definition unavailable at recording")
    return PublicationFactReference(
        key,
        source,
        digest,
        row._meta.db_table,
        str(row.pk),
        observed,
        available_at=recorded,
        fetched_at=recorded,
        fact_content_hash=digest,
    )


def _pit(
    row: PITFactVersionModel,
    archive: HistoryArchive,
    group: AssetGroupRevisionModel,
    flows: dict[str, InvestorFlowDefinitionModel],
) -> PublicationFactReference:
    p = row.payload
    signed = archive.facts[row.source_record_id]
    if (
        not isinstance(p, dict)
        or row.content_hash != _content_hash(signed.payload)
        or not archive.approved_at <= row.ingested_at < archive.expires_at
        or row.pit_quality != "verified"
        or row.available_at is None
        or row.superseded_at is not None
        or row.revision_number < 1
        or row.content_hash != _content_hash(p)
        or p.get("effective_at") != _utc_iso(row.effective_at)
        or p.get("effective_to") != _utc_iso(row.effective_to)
        or p.get("available_at") != _utc_iso(row.available_at)
        or p.get("source_record_id") != row.source_record_id
        or type(p.get("revision_number")) is not int
        or p["revision_number"] != row.revision_number
    ):
        raise ValueError("R2 PIT row or source binding differs")
    published = signed.capture.published
    if published.tzinfo is None or not published <= row.available_at <= row.ingested_at:
        raise ValueError("R2 PIT source clocks differ")
    month = row.effective_at.astimezone(_CN).strftime("%Y%m")
    if row.dataset == ASSET_GROUP_MEMBERSHIP_DATASET:
        member = PITAssetGroupMembership(
            p["group_code"],
            p["group_revision"],
            p["asset_code"],
            row.effective_at,
            row.effective_to,
            row.available_at,
            row.revision_number,
            p["source"],
            row.source_record_id,
        )
        validate_asset_group_membership(group.to_domain(), member)
        business = f"{member.group_code}|r{member.group_revision}|{member.asset_code}"
        key = f"member:{month}|{business}"
    elif row.dataset == INVESTOR_FLOW_OBSERVATION_DATASET:
        flow = flows[p["flow_code"]].to_domain()
        if (
            p["measure_kind"] != flow.measure_kind.value
            or p["actor_code"] != flow.actor_code
            or p["actor_name"] != flow.actor_name
            or p["scope_type"] not in ("asset", "market")
            or not isinstance(p["value"], str)
            or published < row.effective_at
        ):
            raise ValueError("R2 flow provenance differs")
        value = InvestorFlowObservation(
            p["flow_code"],
            p["definition_version"],
            p["scope_type"],
            p["scope_code"],
            row.effective_at,
            row.effective_to,
            row.available_at,
            row.revision_number,
            Decimal(p["value"]),
            flow.measure_kind,
            p["unit"],
            p["frequency"],
            p["source"],
            row.source_record_id,
            p["is_proxy"],
            p["proxy_target_actor_code"],
            p["proxy_methodology_ref"],
        )
        validate_investor_flow_observation(flow, value)
        business = f"{value.flow_code}|v{value.definition_version}|{value.scope_type}|{value.scope_code}|{p['effective_at']}"
        if ":" in value.scope_code or "|" in value.scope_code:
            raise ValueError("Ambiguous R2 scope")
        token = "market:" + value.scope_code if value.scope_type == "market" else value.scope_code
        key = f"observation:{month}|{value.flow_code}|{token}"
    else:
        raise ValueError("Unexpected R2 PIT dataset")
    if business != row.business_key:
        raise ValueError("R2 PIT business key differs")
    return PublicationFactReference(
        key,
        p["source"],
        row.source_record_id,
        row._meta.db_table,
        str(row.pk),
        row.effective_at,
        raw_payload_hash=signed.capture.digest,
        revision_number=row.revision_number,
        available_at=row.available_at,
        fetched_at=signed.capture.fetched,
        source_published_at=published,
        raw_payload_scope="batch_response_body",
        fact_content_hash=row.content_hash,
    )


def market_structure_references(
    identities: Sequence[tuple[str, int]], *, lock_rows: bool = False
) -> tuple[PublicationFactReference, ...]:
    """Build the P2 hash inputs from stored owners, locking tables and PKs in stable order."""
    allowed = {model._meta.db_table: model for model in MARKET_STRUCTURE_TABLES}
    requested: dict[str, set[int]] = defaultdict(set)
    for table, pk in identities:
        if (
            table not in allowed
            or type(pk) is not int
            or not 0 < pk < 2**63
            or pk in requested[table]
        ):
            raise ValueError("Invalid R2 table or duplicate identity")
        requested[table].add(pk)
    if set(requested) != set(allowed):
        raise ValueError("Incomplete R2 table set")
    rows: list[models.Model] = []
    for table, pks in sorted(requested.items()):
        query = allowed[table]._default_manager.order_by("pk")
        if lock_rows:
            query = query.select_for_update()
        batch = query.in_bulk(sorted(pks))
        if set(batch) != pks:
            raise ValueError("R2 fact row missing")
        rows.extend(batch.values())
    groups = [r for r in rows if isinstance(r, AssetGroupRevisionModel)]
    calendars = [r for r in rows if isinstance(r, MarketStructurePeriodCalendarModel)]
    if len(groups) != 1 or len(calendars) != 1:
        raise ValueError("R2 requires a single calendar and group revision")
    actors = {
        (r.taxonomy_code, r.taxonomy_version, r.actor_code)
        for r in rows
        if isinstance(r, InvestorActorDefinitionModel)
    }
    flows = {r.flow_code: r for r in rows if isinstance(r, InvestorFlowDefinitionModel)}
    series = [r.to_domain() for r in rows if isinstance(r, MarketStructureSeriesDefinitionModel)]
    if (
        len({a[:2] for a in actors}) != 1
        or len(series) != len(flows)
        or {s.series_code for s in series} != set(flows)
    ):
        raise ValueError("R2 taxonomy or flow set differs")
    for s in series:
        if (
            (s.taxonomy_code, s.taxonomy_version, s.actor_code) not in actors
            or s.series_code != s.flow_code
            or s.frequency != calendars[0].frequency
        ):
            raise ValueError("R2 actor, calendar or series binding differs")
        validate_series_against_flow_definition(s, flows[s.flow_code].to_domain())
    pit_ids = [r.source_record_id for r in rows if isinstance(r, PITFactVersionModel)]
    if not pit_ids or not re.fullmatch(r"r2:[0-9a-f]{64}:[0-9]+", pit_ids[0]):
        raise ValueError("R2 publication requires authenticated acquisition evidence")
    archive = read_history_archive(pit_ids[0].split(":")[1])
    if set(pit_ids) != archive.facts.keys() or len(pit_ids) != len(archive.facts):
        raise ValueError("R2 archive differs from the selected facts")
    try:
        refs = tuple(
            sorted(
                (
                    (
                        _pit(r, archive, groups[0], flows)
                        if isinstance(r, PITFactVersionModel)
                        else _definition(r)
                    )
                    for r in rows
                ),
                key=lambda ref: ref.natural_key,
            )
        )
    except (KeyError, InvalidOperation, TypeError, AttributeError) as exc:
        raise ValueError("Malformed R2 evidence") from exc
    if {
        (ref.fact_table, int(ref.fact_pk)): ref.fact_content_hash
        for ref in refs
        if ref.fact_table != PITFactVersionModel._meta.db_table
    } != archive.definitions:
        raise ValueError("R2 archive definition scope differs")
    calendar_months = [d.astimezone(_CN).strftime("%Y%m") for d in calendars[0].to_domain().periods]
    membership_months = {
        ref.natural_key[7:13] for ref in refs if ref.natural_key.startswith("member:")
    }
    if (
        len(set(calendar_months)) != len(calendar_months)
        or set(calendar_months) != membership_months
    ):
        raise ValueError("R2 monthly membership and calendar differ")
    keys = {ref.natural_key for ref in refs}
    if (
        len(keys) != len(refs)
        or not any(k.startswith("member:") for k in keys)
        or {k.split("|")[1] for k in keys if k.startswith("observation:")} != set(flows)
    ):
        raise ValueError("Incomplete or ambiguous R2 snapshot")
    return refs


def verify_market_structure_members(
    members: Sequence[PublicationMember], *, lock_rows: bool
) -> dict[tuple[str, str], str]:
    """Reject any substituted member, including a forged claim retaining the original digest."""
    if any(
        m.dataset_key != MARKET_STRUCTURE_DATASET or not re.fullmatch("[1-9][0-9]{0,18}", m.fact_pk)
        for m in members
    ):
        raise ValueError("Invalid R2 fact identity")
    expected = market_structure_references(
        [(m.fact_table, int(m.fact_pk)) for m in members], lock_rows=lock_rows
    )
    if expected != tuple(
        member_reference(m) for m in sorted(members, key=lambda item: item.natural_key)
    ):
        raise ValueError("R2 member provenance differs")
    return {(r.fact_table, r.fact_pk): r.fact_content_hash for r in expected}


def validate_market_structure_scope(
    publication: CanonicalPublication, members: Sequence[PublicationMember]
) -> None:
    """Keep the P2 root and all member identities in a single complete scope."""
    if (
        not publication.policy_version.startswith("p2:")
        or publication.conflict_count
        or publication.coverage.conflict_count
        or publication.coverage.missing_count
        or publication.coverage.requested_count != len(members)
        or not any(
            m.natural_key.rpartition("|r")[0] == f"asset_group:{publication.publication_key}"
            for m in members
        )
        or any(
            m.dataset_key != publication.dataset_key
            or m.publication_id != publication.publication_id
            for m in members
        )
    ):
        raise ValueError("R2 release scope or coverage differs")


def _archive_pks(fingerprint: str) -> list[int]:
    return list(
        PITFactVersionModel.objects.filter(
            dataset__in=(ASSET_GROUP_MEMBERSHIP_DATASET, INVESTOR_FLOW_OBSERVATION_DATASET),
            source_record_id__startswith=f"r2:{fingerprint}:",
        ).values_list("pk", flat=True)
    )


def history_publication_references(fingerprint: str) -> tuple[PublicationFactReference, ...]:
    """Supply a verified stored archive to the P2 writer without caller-selected row IDs."""
    archive = read_history_archive(fingerprint)
    identities = list(archive.definitions)
    identities.extend((PITFactVersionModel._meta.db_table, pk) for pk in _archive_pks(fingerprint))
    return market_structure_references(identities)


def import_market_structure_history(
    fingerprint: str, *, apply: bool = False
) -> dict[str, str | int]:
    """Append only the signed facts and verify their complete P2 graph before commit."""
    archive = read_history_archive(fingerprint)
    if not archive.approved_at <= timezone.now() < archive.expires_at:
        raise ValueError("R2 historical import authorization is not current")
    with transaction.atomic(durable=True):
        with publication_fact_write_lock(
            PITFactVersionModel, natural_key_tokens=(MARKET_STRUCTURE_DATASET,)
        ):
            repo = ResearchDataFoundationRepository()
            pit = PITFactVersionModel._meta.db_table
            previous = len(_archive_pks(fingerprint))
            identities = list(archive.definitions)
            identities.extend((pit, item.append(repo)) for item in archive.facts.values())
            refs = market_structure_references(identities, lock_rows=True)
            if not archive.approved_at <= timezone.now() < archive.expires_at:
                raise ValueError("R2 historical import expired during verification")
        # PostgreSQL must restore the transaction-local timeout before rollback is marked.
        if not apply:
            transaction.set_rollback(True)
        return {
            "fingerprint": fingerprint,
            "members": len(refs),
            "facts": len(archive.facts),
            "outcome": (
                "preview" if not apply else ("noop" if previous == len(archive.facts) else "stored")
            ),
        }
