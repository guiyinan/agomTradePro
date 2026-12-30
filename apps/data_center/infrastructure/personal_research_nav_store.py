"""Only for a dedicated, separately provisioned research database."""

from __future__ import annotations

from dataclasses import astuple
from datetime import datetime
from uuid import UUID

from django.db import connections

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    NavPublication,
    PublicationState,
)
from apps.data_center.application.personal_research_nav_group import (
    l1_nav_proof_hash,
    parse_nav_evidence_timestamp,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavLedgerScope,
    NavReplay,
    ServedNav,
    _validate_book,
)
from apps.data_center.application.personal_research_nav_originals import NavOriginals, l1_nav_extra
from apps.data_center.application.publication_member_scope import PublicationReadScope
from apps.data_center.application.publication_query_bounds import publication_as_of_datetime
from apps.data_center.application.publication_utils import publication_member_manifest_hash
from apps.data_center.application.query_services import _publication_gate
from apps.data_center.domain.entities import raw_audit_content_hash
from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.domain.publication_evidence import validate_publication_evidence
from apps.data_center.domain.publication_snapshot_policy import validate_publication_snapshot_policy

from .catalog_models import DatasetPublicationPolicyModel
from .fact_and_operational_models import RawAuditModel
from .models import FundNavFactModel
from .provider_state_repositories import RawAuditRepository
from .publication_fact_evidence import canonical_fact_content_hash
from .publication_member_store import publication_fact_content_hashes_and_ingested_runs
from .publication_rollback_models import CanonicalPublicationModel, PublicationMemberModel


def require_nav(condition: bool) -> None:
    """Fail the current operation on any missing or inconsistent proof."""
    if condition is not True:
        raise NavExecutionError("isolated NAV evidence or authority differs")


def require_restricted_nav_role() -> None:
    """Reject direct mutation privileges and pin ORM resolution to real tables."""
    with connections["default"].cursor() as cur:
        cur.execute("SET LOCAL search_path = pg_catalog, public, pg_temp")
        cur.execute("""
            SELECT count(*)=12 AND bool_and(
                    c.relkind='r' AND NOT c.relrowsecurity AND NOT c.relhassubclass
                    AND NOT pg_has_role(c.relowner,'MEMBER')
                    AND NOT has_table_privilege(c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                    AND NOT has_any_column_privilege(c.oid,'INSERT,UPDATE')
                    AND NOT has_schema_privilege(c.relnamespace,'CREATE')
                ),
                NOT EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members
                             WHERE member = current_user::regrole),
                NOT has_database_privilege(current_database(),'CREATE')
            FROM pg_catalog.pg_class c WHERE c.oid IN (
                'research_nav.scope'::regclass,'research_nav.journal'::regclass,
                'research_nav.approval'::regclass,'research_nav.audit'::regclass,
                'research_nav.outbox'::regclass,
                'public.data_center_canonical_publication_pointer'::regclass,
                'public.data_center_canonical_publication'::regclass,
                'public.data_center_publication_member'::regclass,
                'public.data_center_raw_audit'::regclass,
                'public.data_center_fund_nav_fact'::regclass,
                'public.data_center_dataset_contract'::regclass,
                'public.data_center_dataset_publication_policy'::regclass)
        """)
        require_nav(cur.fetchone() == (True, True, True))


def lock_nav_book(book: NavLedgerScope) -> None:
    """Take the dedicated book and pointer locks under the restricted login."""
    require_restricted_nav_role()
    with connections["default"].cursor() as cur:
        cur.execute("SELECT research_nav.lock_scope()")
        require_nav(cur.fetchone() == (book.digest,))


def verify_nav_storage(book: NavLedgerScope, state: NavReplay) -> None:
    """Compare the whole journal, audit and outbox to authenticated original bytes."""
    with connections["default"].cursor() as cur:
        cur.execute("""SELECT s.policy, s.pointer_id, s.publication_key, p.publication_id::text,
                         p.publication_hash, p.activation_id
                    FROM research_nav.scope s JOIN ONLY public.data_center_canonical_publication_pointer p
                      ON s.pointer_id=p.pointer_id AND p.dataset_key='fund.nav'
                     AND p.publication_key=s.publication_key""")
        active = state.head.current.publication
        require_nav(
            cur.fetchall()
            == [
                (
                    book.digest,
                    book.pointer_id,
                    book.publication_key,
                    active.publication_id if active else None,
                    active.publication_hash if active else "",
                    state.activation_id or "",
                )
            ]
        )
        cur.execute(
            """SELECT j.seq,j.operation_id::text,j.receipt_id,j.audit_id,j.previous_hash,j.payload,j.digest,
                              a.audit_id,a.digest,o.digest
                         FROM research_nav.journal j
                         FULL JOIN research_nav.audit a ON a.operation_id=j.operation_id
                         FULL JOIN research_nav.outbox o ON o.audit_id=a.audit_id ORDER BY j.seq"""
        )
        require_nav(
            cur.fetchall() == [(*astuple(r), r.audit_id, r.digest, r.digest) for r in state.rows]
        )
        cur.execute(
            """SELECT publication_id::text FROM ONLY public.data_center_canonical_publication
                       WHERE dataset_key='fund.nav' AND publication_key=%s AND state='published'""",
            [book.publication_key],
        )
        require_nav(cur.fetchall() == ([(active.publication_id,)] if active else []))


def verify_nav_release(
    book: NavLedgerScope,
    release: NavPublication,
    state: PublicationState,
    at: datetime,
    *,
    active_policy: bool,
    originals: NavOriginals,
) -> datetime | None:
    """Verify the sealed release and return its stored publication time, if published."""
    pk = UUID(release.publication_id)
    row = CanonicalPublicationModel.objects.using("default").get(publication_id=pk)
    require_nav(
        originals.publication == release
        and originals.times.published_at <= at
        and (
            row.published_at is None
            or originals.times.published_at <= row.published_at <= originals.times.cutoff
        )
        and row.dataset_key == "fund.nav"
        and row.publication_key == book.publication_key
        and row.state == state
        and row.members_sealed_at is not None
        and row.members_sealed_at <= at
        and row.as_of is not None
        and row.as_of <= at
        and row.publication_hash == release.publication_hash
        and row.policy_version.startswith("p2:")
        and not row.must_not_use_for_decision
        and not row.blocked_reason
        and not row.scope_blocks
        and row.member_count
        == row.coverage_requested_count
        == row.coverage_selected_count
        == row.coverage_eligible_count
        == 10
        and row.coverage_missing_count == row.coverage_conflict_count == row.conflict_count == 0
        and ((state == "candidate") == (row.published_at is None))
        and ((state == "superseded") == (row.superseded_at is not None))
    )
    policy_row = DatasetPublicationPolicyModel.objects.using("default").get(
        dataset_key="fund.nav", policy_version=row.policy_version.split(":")[1]
    )
    policy = policy_row.to_domain()
    require_nav(policy.identity == row.policy_version and (not active_policy or policy_row.active))
    members = tuple(
        m.to_domain()
        for m in PublicationMemberModel.objects.using("default")
        .filter(publication_id=pk)
        .order_by("natural_key")
    )
    require_nav(
        len(members) == 10
        and row.member_manifest_hash
        == release.publication_hash
        == publication_member_manifest_hash(members, policy_identity=policy.identity)
    )
    validate_publication_snapshot_policy(policy, row.to_domain(), members=members)
    validate_publication_evidence(
        policy, members, published_at=row.published_at or at, knowledge_cutoff=at
    )
    hashes, runs = publication_fact_content_hashes_and_ingested_runs(members)
    audits = RawAuditModel.objects.using("default").in_bulk(
        [int(m.raw_audit_id) for m in release.members]
    )
    facts = FundNavFactModel.objects.using("default").in_bulk(
        [int(m.fact_id) for m in release.members]
    )
    originals_by_code = {b.primary.fund_code: b for b in originals.bindings}
    links = {a.primary_request_id: a for a in originals.availability}
    for expected, member in zip(release.members, members, strict=True):
        evidence = originals_by_code[expected.fund_code]
        source = evidence.primary
        link = links[source.request_id]
        proof = l1_nav_proof_hash(originals.scope, source, link)
        fact = facts.get(int(expected.fact_id))
        key = (member.fact_table, member.fact_pk)
        audit = audits.get(int(expected.raw_audit_id))
        require_nav(
            fact is not None
            and fact.nav == evidence.fact_nav_decimal == source.nav_decimal
            and fact.fund_code == source.fund_code
            and fact.nav_date == source.nav_date
            and fact.source == source.source
            and member.source_record_id == fact.source_record_id == source.source_record_id
            and member.fetched_at == fact.fetched_at == source.fetched_at
            and member.available_at == fact.available_at == link.available_at
            and (proof is None or fact.extra == l1_nav_extra(link, proof))
            and member.dataset_key == "fund.nav"
            and member.fact_table == "data_center_fund_nav_fact"
            and member.natural_key
            == f"{expected.fund_code}:{expected.nav_date.isoformat()}:{expected.source}"
            and member.fact_pk == expected.fact_id
            and member.source == expected.source
            and member.raw_payload_hash == expected.raw_payload_hash
            and (
                member.available_at is not None
                or (proof is not None and link.available_by is not None)
            )
            and member.fetched_at is not None
            and hashes.get(key) == member.fact_content_hash == expected.fact_content_hash
            and runs.get(key) == expected.ingested_run_id
            and audit is not None
            and audit.fetched_at == source.fetched_at
            and audit.provider_name == expected.source
            and audit.capability == "fund_nav"
            and audit.status == "ok"
            and audit.row_count > 0
            and audit.redacted
            and audit.response_payload_hash == expected.raw_payload_hash
            and str(audit.run_id) == expected.run_id
            and str(audit.ingested_run_id) == expected.ingested_run_id
            and audit.content_hash
            == expected.raw_audit_hash
            == raw_audit_content_hash(RawAuditRepository._from_model(audit))
        )
    return row.published_at


def read_l1_nav_group(
    book: NavLedgerScope, originals: NavOriginals, published: datetime, at: datetime
) -> tuple[ServedNav, ...]:
    """Read the exact isolated snapshot after release, ledger and original verification.

    Apply the same active publication, policy, freshness and mutable-fact gates as
    the public query. Only this dedicated reader accepts an independently verified
    upper bound. No unclocked observation is exposed through the public query.
    """
    _validate_book(book)
    release = originals.publication
    require_nav(
        originals.scope.l1_previous_open is not None
        and release.l1_previous_open == originals.scope.l1_previous_open
        and release.nav_date == originals.scope.nav_date
        and release.pool_hash == book.pool.pool_hash
    )
    scope = PublicationReadScope()
    gate = _publication_gate("fund.nav", book.publication_key, now=at, read_scope=scope)
    if gate is None:
        raise NavExecutionError("missing isolated NAV publication")
    stamp = gate.get("published_at")
    as_of = publication_as_of_datetime(gate)
    if as_of is None or as_of > at:
        raise NavExecutionError("invalid L1 NAV publication boundary")
    require_nav(
        gate.get("must_not_use_for_decision") is False
        and gate.get("dataset_key") == "fund.nav"
        and gate.get("freshness_status") == "fresh"
        and gate.get("blocked_reason") == ""
        and isinstance(stamp, str)
        and parse_nav_evidence_timestamp(stamp) == published
        and gate.get("publication_key") == book.publication_key
        and gate.get("publication_id") == release.publication_id
        and gate.get("publication_hash") == release.publication_hash
        and scope.versioned_evidence
        and not scope.blocks
        and len(scope.members) == 10
    )
    members = {m.fact_pk: m for m in scope.members}
    rows = FundNavFactModel.objects.using("default").in_bulk(
        [int(m.fact_id) for m in release.members]
    )
    sources = {b.primary.fund_code: b.primary for b in originals.bindings}
    links = {link.primary_request_id: link for link in originals.availability}
    served: list[ServedNav] = []
    for expected in release.members:
        fact = rows.get(int(expected.fact_id))
        member = members.pop(expected.fact_id, None)
        primary = sources[expected.fund_code]
        link = links[primary.request_id]
        proof = l1_nav_proof_hash(originals.scope, primary, link)
        if fact is None or member is None or proof is None or not isinstance(fact.extra, dict):
            raise NavExecutionError("missing L1 NAV member or original proof")
        require_nav(
            member.dataset_key == "fund.nav"
            and member.fact_table == "data_center_fund_nav_fact"
            and member.natural_key
            == f"{expected.fund_code}:{expected.nav_date.isoformat()}:{expected.source}"
            and fact.fund_code == primary.fund_code == expected.fund_code
            and fact.nav_date <= cn_market_date_from_observation(as_of)
            and fact.nav_date == primary.nav_date == expected.nav_date
            and fact.nav == primary.nav_decimal
            and fact.source == member.source == primary.source == expected.source
            and fact.available_at == member.available_at == link.available_at
            and fact.fetched_at == member.fetched_at == primary.fetched_at
            and fact.source_record_id == member.source_record_id == primary.source_record_id
            and fact.raw_payload_hash == member.raw_payload_hash == expected.raw_payload_hash
            and member.observed_at is not None
            and cn_market_date_from_observation(member.observed_at) == fact.nav_date
            and canonical_fact_content_hash(fact)
            == member.fact_content_hash
            == expected.fact_content_hash
            and fact.extra == l1_nav_extra(link, proof)
        )
        bound = fact.extra.get("l1_available_by")
        served.append(
            ServedNav(
                fact.fund_code,
                fact.source,
                fact.nav_date,
                fact.nav,
                fact.available_at,
                fact.fetched_at,
                parse_nav_evidence_timestamp(bound) if bound is not None else None,
                fact.extra["l1_nav_proof_hash"],
            )
        )
    require_nav(not members and len(served) == 10)
    return tuple(served)
