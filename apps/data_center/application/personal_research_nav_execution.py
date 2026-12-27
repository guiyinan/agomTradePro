"""Pure, fail-closed preflight for an isolated personal research NAV transition.

This module does not connect to a database, grant roles, publish, or issue a
lease. A successful decision is a snapshot, never a reusable write capability.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID

from apps.data_center.application.personal_research_nav_group import (
    ApprovedNavMember,
    FrozenNavGroupScope,
    NavAvailabilityBinding,
    NavExecutionBinding,
    NavGroupEvidenceVerifier,
    NavGroupManifest,
    NavGroupTimes,
    PhysicalNavRequest,
    nav_group_scope_hash,
    parse_nav_evidence_timestamp,
    validate_personal_research_nav_group,
)
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)


class NavExecutionError(ValueError):
    """The isolated NAV operation cannot be proved safe."""


class NavExcludedKind(StrEnum):
    """Databases which the research process must never use."""

    MARKET = "market"
    READ_ONLY = "read_only"


class NavExecutionAction(StrEnum):
    """The two supported pointer transitions."""

    ACTIVATE = "activate"
    ROLLBACK = "rollback"


class NavPoolKind(StrEnum):
    """Asset types recorded in the independently frozen pool."""

    EQUITY = "equity"
    LISTED_ETF = "listed_etf"


@dataclass(frozen=True, slots=True)
class NavPoolMember:
    """One approved asset identity and its explicit NAV source if applicable."""

    fund_code: str
    kind: NavPoolKind
    identity_hash: str
    nav_source: str | None


@dataclass(frozen=True, slots=True)
class NavPoolBinding:
    """The independently approved full pool and exact ETF subset."""

    pool_id: str
    approval_id: str
    pool_hash: str
    etf_hash: str
    members: tuple[NavPoolMember, ...]


@dataclass(frozen=True, slots=True)
class NavDatabaseIdentity:
    """An independently attested instance and PostgreSQL database identity."""

    instance_id: str
    system_identifier: str
    database_oid: int
    database_name: str


@dataclass(frozen=True, slots=True)
class NavExcludedDatabase:
    """A prohibited physical database and its purpose."""

    kind: NavExcludedKind
    identity: NavDatabaseIdentity


@dataclass(frozen=True, slots=True)
class NavDatabaseBinding:
    """An independently approved isolated deployment binding."""

    binding_id: str
    binding_hash: str
    target: NavDatabaseIdentity
    excluded: tuple[NavExcludedDatabase, ...]
    writer_role: str
    runtime_id: str
    generation: int
    pool: NavPoolBinding


@dataclass(frozen=True, slots=True)
class NavRoleEvidence:
    """Observed role capabilities for the exact protected writer path."""

    superuser: bool
    bypass_rls: bool
    create_role: bool
    create_database: bool
    replication: bool
    owns_objects: bool
    privileged_membership: bool
    direct_write: bool
    controlled_writer: bool


@dataclass(frozen=True, slots=True)
class NavConnectionEvidence:
    """A fresh post-lease probe of the actual fenced connection."""

    database: NavDatabaseIdentity
    alias: str
    session_role: str
    current_role: str
    role: NavRoleEvidence
    connection_id: str
    transaction_id: str
    runtime_id: str
    process_id: int
    observed_at: datetime
    primary: bool
    read_write: bool
    outer_transaction: bool
    isolated_routing: bool
    local_cache: bool
    excluded_access_denied: bool
    writer_generation: int
    lease_hash: str


@dataclass(frozen=True, slots=True)
class NavActor:
    """The authenticated Account subject for this operation."""

    tenant_id: str
    owner_id: str
    operator_id: str


@dataclass(frozen=True, slots=True)
class NavPublicationMember:
    """One exact persisted fact and its original execution lineage."""

    fund_code: str
    nav_date: date
    source: str
    fact_id: str
    fact_content_hash: str
    raw_audit_id: str
    raw_audit_hash: str
    run_id: str
    ingested_run_id: str
    raw_payload_hash: str


@dataclass(frozen=True, slots=True)
class NavPublication:
    """One publication and its complete, sealed ten-member group."""

    publication_id: str
    publication_hash: str
    scope_hash: str
    group_hash: str
    nav_date: date
    members: tuple[NavPublicationMember, ...]
    members_hash: str
    pool_id: str
    pool_hash: str
    etf_hash: str
    approval_id: str
    authorization_hash: str
    execution_hash: str


@dataclass(frozen=True, slots=True)
class NavOriginals:
    """Independently retained release and original evidence, never reconstructed from a request."""

    publication: NavPublication
    scope: FrozenNavGroupScope
    requests: tuple[PhysicalNavRequest, ...]
    bindings: tuple[NavExecutionBinding, ...]
    availability: tuple[NavAvailabilityBinding, ...]
    times: NavGroupTimes
    verifier: NavGroupEvidenceVerifier


class NavGroupArchive(Protocol):
    """Independent source of each release's own original approval and evidence."""

    def open_group(self, publication_id: str) -> NavOriginals | None:
        """Authenticate the original release, subject, approval and execution for this ID.

        Supply the independently pinned verifier for that exact historical scope.
        A caller-provided release, current approval or matching hash is insufficient.
        """
        ...


def verify_nav_originals(
    release: NavPublication,
    original: NavOriginals | None,
    manifest: NavGroupManifest,
    activated_at: datetime,
) -> NavOriginals:
    """Revalidate every original response and compare all ten members to the approved release."""
    if type(original) is not NavOriginals or original.verifier is None:
        raise NavExecutionError("original NAV evidence is missing")
    _require(
        original.publication == release
        and original.scope.approval_id == release.approval_id
        and original.scope.scope_hash == release.scope_hash
        and original.scope.nav_date == release.nav_date,
        "original NAV approval or release differs",
    )
    verified = validate_personal_research_nav_group(
        original.scope,
        original.requests,
        original.bindings,
        original.availability,
        original.times,
        original.verifier,
    )
    _require(
        verified == manifest
        and verified.manifest_hash == release.group_hash
        and _utc(original.times.published_at) <= _utc(activated_at) <= _utc(original.times.cutoff),
        "original NAV group or publication time differs",
    )
    exact = tuple(
        NavPublicationMember(
            fund_code=b.primary.fund_code,
            nav_date=b.primary.nav_date,
            source=b.primary.source,
            fact_id=b.fact_id,
            fact_content_hash=b.fact_content_hash,
            raw_audit_id=b.raw_audit_id,
            raw_audit_hash=b.raw_audit_hash,
            run_id=b.run_id,
            ingested_run_id=b.ingested_run_id,
            raw_payload_hash=b.raw_payload_hash,
        )
        for b in sorted(original.bindings, key=lambda item: item.primary.fund_code)
    )
    _require(
        exact == release.members and nav_publication_members_hash(exact) == release.members_hash,
        "original NAV execution differs from the published member",
    )
    return original


@dataclass(frozen=True, slots=True)
class NavPointer:
    """A single pointer with an epoch retained even after withdrawal."""

    publication: NavPublication | None
    epoch: str | None


@dataclass(frozen=True, slots=True)
class NavTransition:
    """One durable pointer edge from the independently verified journal."""

    action: NavExecutionAction
    operation_id: str
    before: NavPointer
    after: NavPointer


@dataclass(frozen=True, slots=True)
class NavPointerHead:
    """The current pointer and verified last edge of its journal."""

    current: NavPointer
    last: NavTransition | None
    journal_hash: str


@dataclass(frozen=True, slots=True)
class NavExecutionRequest:
    """One explicit compare-and-swap request."""

    action: NavExecutionAction
    operation_id: str
    expected: NavPointer
    target: NavPublication | None


@dataclass(frozen=True, slots=True)
class NavExecutionLease:
    """Current Account authority bound to this operation and transaction."""

    lease_id: str
    approval_id: str
    scope_hash: str
    group_hash: str
    database_binding_hash: str
    role: str
    actor: NavActor
    action: NavExecutionAction
    operation_id: str
    request_hash: str
    process_id: int
    runtime_id: str
    connection_id: str
    transaction_id: str
    account_generation: int
    account_graph_hash: str
    checked_at: datetime
    valid_until: datetime
    acquired_at: datetime


@dataclass(frozen=True, slots=True)
class NavMeterKey:
    """A distinct daily NAV fact identity."""

    fund_code: str
    nav_date: date
    source: str
    fact_content_hash: str


@dataclass(frozen=True, slots=True)
class NavExecutionMeter:
    """An independently verified shared-budget receipt for this operation."""

    receipt_id: str
    receipt_hash: str
    scope_hash: str
    group_hash: str
    operation_id: str
    action: NavExecutionAction
    nav_date: date
    nav_keys: tuple[NavMeterKey, ...]
    prior_nav_keys: tuple[NavMeterKey, ...]
    quote_count: int
    daily_bar_count: int
    valuation_count: int
    q3_total_count: int
    charged_nav_count: int


@dataclass(frozen=True, slots=True)
class NavExecutionDecision:
    """A checked snapshot for a single transition. It cannot authorize a write."""

    scope_hash: str
    group_hash: str
    database_binding_hash: str
    request_hash: str
    lease_id: str
    lease_hash: str
    account_graph_hash: str
    connection_id: str
    transaction_id: str
    checked_at: datetime
    previous_journal_hash: str
    before: NavPointer
    after: NavPointer
    meter_receipt_id: str
    meter_receipt_hash: str
    physical_request_count: int
    charged_nav_count: int


PublicationState = Literal["candidate", "published", "superseded"]


class NavExecutionVerifier(Protocol):
    """Mandatory independent trust boundary for one fenced transition.

    Each method must use the same approved scope. Connection, head, publication,
    meter and Account evidence must be checked on the actual fenced transaction.
    A matching environment variable, custom setting, or caller-supplied digest
    is insufficient. Missing evidence must return false or raise.
    """

    def verify_group(
        self, scope: FrozenNavGroupScope, group: NavGroupManifest, now: datetime
    ) -> bool:
        """Verify the real frozen group, its source evidence and its time."""
        ...

    def verify_database(self, scope: FrozenNavGroupScope, binding: NavDatabaseBinding) -> bool:
        """Verify the approved physical deployment and complete actual exclusion inventories."""
        ...

    def verify_pool(self, scope: FrozenNavGroupScope, pool: NavPoolBinding) -> bool:
        """Verify the independent frozen 24-asset approval and exact ETF sources."""
        ...

    def verify_connection(
        self,
        scope: FrozenNavGroupScope,
        binding: NavDatabaseBinding,
        connection: NavConnectionEvidence,
        actor: NavActor,
        lease: NavExecutionLease,
        now: datetime,
    ) -> bool:
        """Verify a fresh connection probe after lease acquisition on the same transaction.

        Check the live role, routing and exclusive writer. A pre-lease probe,
        matching timestamps or a copied lease hash cannot establish this ordering.
        """
        ...

    def verify_lease(
        self,
        scope: FrozenNavGroupScope,
        group: NavGroupManifest,
        binding: NavDatabaseBinding,
        connection: NavConnectionEvidence,
        actor: NavActor,
        request: NavExecutionRequest,
        lease: NavExecutionLease,
        now: datetime,
    ) -> bool:
        """Verify the live complete Account fence and action-specific lease."""
        ...

    def verify_clock(
        self,
        scope: FrozenNavGroupScope,
        connection: NavConnectionEvidence,
        lease: NavExecutionLease,
        now: datetime,
    ) -> bool:
        """Verify the current transaction clock and reject backdating or clock regression.

        The caller's timestamp is not a clock authority. Authenticate its
        transaction-clock observation, reject regression, and check a fresh
        clock against lease expiry and the activation date. Repeat at the
        write boundary and before commit using a new observation.
        """
        ...

    def verify_head(
        self,
        scope: FrozenNavGroupScope,
        binding: NavDatabaseBinding,
        connection: NavConnectionEvidence,
        head: NavPointerHead,
        operation_id: str,
    ) -> bool:
        """Verify the locked pointer, complete journal and unused operation ID."""
        ...

    def verify_publication(
        self,
        scope: FrozenNavGroupScope,
        group: NavGroupManifest | None,
        binding: NavDatabaseBinding,
        connection: NavConnectionEvidence,
        publication: NavPublication,
        state: PublicationState,
    ) -> bool:
        """Verify exact stored members, lineage, group and expected state.

        A missing group means the original historical group must be verified
        from its independently retained evidence. Verify the original approval at
        its own time, execution lineage and original source evidence. Historical
        evidence cannot inherit the current approval or cross the frozen pool.
        Check candidate identities and immutable content against the complete
        persisted history, including publications no longer visible at the head.
        """
        ...

    def verify_meter(
        self,
        scope: FrozenNavGroupScope,
        group: NavGroupManifest,
        connection: NavConnectionEvidence,
        request: NavExecutionRequest,
        meter: NavExecutionMeter,
    ) -> bool:
        """Verify the complete shared ledger, prior charges and atomic charge.

        The prior keys must include previously charged facts even after a
        withdrawal. Check all other daily categories and the independent Q3
        count on the same transaction. Rollback never refunds a charge.
        """
        ...


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise NavExecutionError(reason)


def _text(value: str) -> bool:
    return type(value) is str and bool(value) and value == value.strip() and len(value) <= 512


def _digest(value: str) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _uuid(value: str) -> bool:
    try:
        return type(value) is str and str(UUID(value)) == value and UUID(value).int != 0
    except (ValueError, TypeError, AttributeError):
        return False


def _number(value: int) -> bool:
    return type(value) is int and value >= 0


def _positive_text(value: str) -> bool:
    return (
        type(value) is str
        and 0 < len(value) <= 512
        and value.isascii()
        and value.isdecimal()
        and int(value) > 0
        and str(int(value)) == value
    )


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise NavExecutionError("an aware execution clock is required")
    return value.astimezone(UTC)


def _json_value(value: object) -> str:
    if isinstance(value, datetime):
        return _utc(value).isoformat(timespec="microseconds")
    if type(value) is date:
        return value.isoformat()
    raise NavExecutionError("unsupported execution evidence value")


def _hash(value: object) -> str:
    raw = json.dumps(
        value, default=_json_value, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def nav_database_binding_hash(binding: NavDatabaseBinding) -> str:
    """Hash the complete deployment binding without its claimed digest."""

    data = asdict(binding)
    del data["binding_hash"]
    return _hash(data)


def nav_pool_hash(pool_id: str, members: tuple[NavPoolMember, ...]) -> str:
    """Hash the complete frozen pool, including asset identities and NAV sources."""

    return _hash(
        (
            pool_id,
            tuple((m.fund_code, m.kind.value, m.identity_hash, m.nav_source) for m in members),
        )
    )


def nav_pool_etf_hash(members: tuple[NavPoolMember, ...]) -> str:
    """Hash the exact ETF subset and its approved sources."""

    return _hash(
        tuple(
            (m.fund_code, m.identity_hash, m.nav_source)
            for m in members
            if m.kind is NavPoolKind.LISTED_ETF
        )
    )


def nav_execution_lease_hash(lease: NavExecutionLease) -> str:
    """Bind a post-lease connection probe to the exact acquired lease."""

    return _hash(asdict(lease))


def _validate_pool(
    scope: FrozenNavGroupScope, pool: NavPoolBinding, verifier: NavExecutionVerifier
) -> None:
    _validate_pool_shape(pool, scope.members)
    _require(
        verifier.verify_pool(scope, pool) is True,
        "frozen pool, ETF identity or approved source differs",
    )


def _validate_pool_shape(pool: NavPoolBinding, members: tuple[ApprovedNavMember, ...]) -> None:
    _require(
        type(pool) is NavPoolBinding
        and _text(pool.pool_id)
        and _text(pool.approval_id)
        and _digest(pool.pool_hash)
        and _digest(pool.etf_hash)
        and type(pool.members) is tuple
        and len(pool.members) == 24
        and all(
            type(m) is NavPoolMember
            and type(m.kind) is NavPoolKind
            and _text(m.fund_code)
            and m.fund_code == m.fund_code.upper()
            and _digest(m.identity_hash)
            for m in pool.members
        ),
        "the independently approved 24-asset pool is incomplete",
    )
    codes = tuple(m.fund_code for m in pool.members)
    _require(
        codes == tuple(sorted(set(codes)))
        and len({m.identity_hash for m in pool.members}) == 24
        and sum(m.kind is NavPoolKind.EQUITY for m in pool.members) == 14
        and sum(m.kind is NavPoolKind.LISTED_ETF for m in pool.members) == 10
        and all(
            (
                (_text(m.nav_source) if m.nav_source is not None else False)
                if m.kind is NavPoolKind.LISTED_ETF
                else m.nav_source is None
            )
            for m in pool.members
        )
        and pool.pool_hash == nav_pool_hash(pool.pool_id, pool.members)
        and pool.etf_hash == nav_pool_etf_hash(pool.members)
        and tuple(
            (m.fund_code, m.nav_source) for m in pool.members if m.kind is NavPoolKind.LISTED_ETF
        )
        == tuple((m.fund_code, m.source) for m in members),
        "frozen pool, ETF identity or approved source differs",
    )


def nav_publication_members_hash(members: tuple[NavPublicationMember, ...]) -> str:
    """Hash the ordered exact members and their execution lineage."""

    return _hash(tuple(asdict(member) for member in members))


def nav_execution_request_hash(request: NavExecutionRequest) -> str:
    """Bind the operation, expected epoch and exact target to the lease."""

    return _hash(asdict(request))


def _validate_identity(identity: NavDatabaseIdentity) -> None:
    _require(
        type(identity) is NavDatabaseIdentity
        and _text(identity.instance_id)
        and _positive_text(identity.system_identifier)
        and type(identity.database_oid) is int
        and identity.database_oid > 0
        and _text(identity.database_name),
        "physical database identity is incomplete",
    )


def _validate_connection(
    scope: FrozenNavGroupScope,
    binding: NavDatabaseBinding,
    connection: NavConnectionEvidence,
    actor: NavActor,
    lease: NavExecutionLease,
    now: datetime,
    verifier: NavExecutionVerifier,
) -> None:
    _require(
        type(binding) is NavDatabaseBinding
        and type(connection) is NavConnectionEvidence
        and type(actor) is NavActor,
        "database or actor evidence is missing",
    )
    _validate_identity(binding.target)
    _require(
        type(binding.excluded) is tuple
        and len(binding.excluded) >= 2
        and all(
            type(item) is NavExcludedDatabase and type(item.kind) is NavExcludedKind
            for item in binding.excluded
        )
        and {item.kind for item in binding.excluded} == set(NavExcludedKind),
        "market and existing read-only database exclusions are required",
    )
    excluded_physical: set[tuple[str, int]] = set()
    for excluded in binding.excluded:
        _validate_identity(excluded.identity)
        physical = (excluded.identity.system_identifier, excluded.identity.database_oid)
        _require(
            (binding.target.system_identifier, binding.target.database_oid) != physical
            and physical not in excluded_physical,
            "excluded physical databases overlap each other or the research database",
        )
        excluded_physical.add(physical)
    _require(
        _text(binding.binding_id)
        and _digest(binding.binding_hash)
        and binding.binding_hash == nav_database_binding_hash(binding)
        and _text(binding.writer_role)
        and _text(binding.runtime_id)
        and type(binding.generation) is int
        and binding.generation > 0
        and verifier.verify_database(scope, binding) is True,
        "independent database binding is missing or changed",
    )
    _validate_pool(scope, binding.pool, verifier)
    role = connection.role
    _require(
        type(role) is NavRoleEvidence
        and all(
            flag is False
            for flag in (
                role.superuser,
                role.bypass_rls,
                role.create_role,
                role.create_database,
                role.replication,
                role.owns_objects,
                role.privileged_membership,
                role.direct_write,
            )
        )
        and role.controlled_writer is True,
        "role can bypass the controlled writer",
    )
    _require(
        connection.database == binding.target
        and connection.alias == "default"
        and connection.session_role == connection.current_role == binding.writer_role
        and connection.runtime_id == binding.runtime_id
        and type(connection.process_id) is int
        and connection.process_id > 0
        and _text(connection.connection_id)
        and _text(connection.transaction_id)
        and _number(connection.writer_generation)
        and connection.writer_generation == binding.generation
        and all(
            flag is True
            for flag in (
                connection.primary,
                connection.read_write,
                connection.outer_transaction,
                connection.isolated_routing,
                connection.local_cache,
                connection.excluded_access_denied,
            )
        )
        and _utc(lease.checked_at)
        <= _utc(lease.acquired_at)
        <= _utc(connection.observed_at)
        <= now
        < _utc(lease.valid_until)
        and connection.lease_hash == nav_execution_lease_hash(lease)
        and all(_text(value) for value in (actor.tenant_id, actor.owner_id, actor.operator_id))
        and verifier.verify_connection(scope, binding, connection, actor, lease, now) is True,
        "live physical connection, role or routing differs",
    )


def _validate_publication(
    scope: FrozenNavGroupScope, pool: NavPoolBinding, publication: NavPublication
) -> None:
    _require(
        type(publication) is NavPublication
        and _uuid(publication.publication_id)
        and _digest(publication.publication_hash)
        and _digest(publication.scope_hash)
        and _digest(publication.group_hash)
        and _digest(publication.members_hash)
        and publication.pool_id == pool.pool_id
        and publication.pool_hash == pool.pool_hash
        and publication.etf_hash == pool.etf_hash
        and _text(publication.approval_id)
        and _digest(publication.authorization_hash)
        and _digest(publication.execution_hash)
        and type(publication.nav_date) is date
        and publication.nav_date <= scope.nav_date
        and type(publication.members) is tuple
        and len(publication.members) == 10
        and all(type(member) is NavPublicationMember for member in publication.members),
        "publication identity or complete membership is missing",
    )
    expected = tuple((member.fund_code, member.source) for member in scope.members)
    _require(
        tuple((member.fund_code, member.source) for member in publication.members) == expected
        and publication.members_hash == nav_publication_members_hash(publication.members),
        "publication membership differs from the frozen ETF scope",
    )
    for member in publication.members:
        _require(
            member.nav_date == publication.nav_date
            and _positive_text(member.fact_id)
            and _positive_text(member.raw_audit_id)
            and _uuid(member.run_id)
            and _uuid(member.ingested_run_id)
            and _digest(member.fact_content_hash)
            and _digest(member.raw_audit_hash)
            and _digest(member.raw_payload_hash),
            "publication member lineage is incomplete",
        )
    _require(
        len({m.fact_id for m in publication.members}) == 10
        and len({m.raw_audit_id for m in publication.members}) == 10,
        "publication facts or original audits are duplicated",
    )


def _validate_pointer(pointer: NavPointer) -> None:
    _require(
        type(pointer) is NavPointer
        and (pointer.epoch is None or _uuid(pointer.epoch))
        and (
            pointer.publication is None
            or (type(pointer.publication) is NavPublication and pointer.epoch is not None)
        ),
        "pointer epoch is incomplete",
    )


def _validate_publication_pair(left: NavPublication, right: NavPublication) -> None:
    """Reject conflicting identities across two independently checked publications."""

    _require(
        left.publication_id != right.publication_id or left == right,
        "one publication identity names different releases",
    )
    for a in left.members:
        for b in right.members:
            same_key = (a.fund_code, a.nav_date, a.source) == (b.fund_code, b.nav_date, b.source)
            if same_key or a.fact_id == b.fact_id or a.raw_audit_id == b.raw_audit_id:
                _require(a == b, "a NAV fact or original audit identity has conflicting content")


def _validate_head(head: NavPointerHead) -> None:
    _require(type(head) is NavPointerHead, "pointer journal is missing")
    _validate_pointer(head.current)
    if head.last is None:
        _require(
            head.current == NavPointer(None, None) and head.journal_hash == "",
            "initial pointer cannot have unjournaled state",
        )
        return
    edge = head.last
    _require(
        type(edge) is NavTransition
        and type(edge.action) is NavExecutionAction
        and _uuid(edge.operation_id)
        and _digest(head.journal_hash),
        "invalid last pointer transition",
    )
    _validate_pointer(edge.before)
    _validate_pointer(edge.after)
    if edge.before.publication is not None and edge.after.publication is not None:
        _require(
            edge.before.publication.publication_id != edge.after.publication.publication_id,
            "a pointer transition must change the publication identity",
        )
    _require(
        edge.after == head.current
        and edge.after.epoch == edge.operation_id
        and edge.before.epoch != edge.operation_id
        and edge.before.publication != edge.after.publication
        and (edge.action is not NavExecutionAction.ACTIVATE or edge.after.publication is not None)
        and (edge.action is not NavExecutionAction.ROLLBACK or edge.before.publication is not None),
        "pointer journal edge is inconsistent",
    )


def _validate_visible_publications(
    scope: FrozenNavGroupScope,
    pool: NavPoolBinding,
    head: NavPointerHead,
    target: NavPublication | None,
) -> None:
    """Compare every visible publication, including the start of a withdrawal."""

    # The last edge's end equals the current pointer, as checked by _validate_head.
    publications: list[NavPublication] = []
    for publication in (
        head.current.publication,
        head.last.before.publication if head.last is not None else None,
        target,
    ):
        if publication is None:
            continue
        _validate_publication(scope, pool, publication)
        for earlier in publications:
            _validate_publication_pair(earlier, publication)
        publications.append(publication)


def _validate_meter(
    scope: FrozenNavGroupScope,
    group: NavGroupManifest,
    current_group: NavPublication,
    head: NavPointerHead,
    request: NavExecutionRequest,
    meter: NavExecutionMeter,
) -> None:
    _require(
        type(meter) is NavExecutionMeter
        and _text(meter.receipt_id)
        and _digest(meter.receipt_hash)
        and meter.scope_hash == scope.scope_hash
        and meter.group_hash == group.manifest_hash
        and meter.operation_id == request.operation_id
        and meter.action is request.action
        and meter.nav_date == scope.nav_date
        and type(meter.nav_keys) is tuple
        and all(type(key) is NavMeterKey for key in meter.nav_keys)
        and type(meter.prior_nav_keys) is tuple
        and all(type(key) is NavMeterKey for key in meter.prior_nav_keys),
        "meter identity differs",
    )
    expected = tuple(
        NavMeterKey(m.fund_code, m.nav_date, m.source, m.fact_content_hash)
        for m in current_group.members
    )
    _require(
        meter.nav_keys == expected
        and len(set(meter.nav_keys)) == 10
        and len(set(meter.prior_nav_keys)) == len(meter.prior_nav_keys)
        and set(meter.prior_nav_keys) <= set(expected),
        "meter does not bind all ten exact NAV facts",
    )
    known_publications = (head.current.publication,) + (
        (head.last.before.publication,) if head.last is not None else ()
    )
    known_keys = {
        NavMeterKey(m.fund_code, m.nav_date, m.source, m.fact_content_hash)
        for publication in known_publications
        if publication is not None
        for m in publication.members
        if m.nav_date == scope.nav_date
    }
    _require(
        known_keys.intersection(expected) <= set(meter.prior_nav_keys),
        "the meter omits previously published NAV facts",
    )
    counts = (
        meter.quote_count,
        meter.daily_bar_count,
        meter.valuation_count,
        meter.q3_total_count,
        meter.charged_nav_count,
    )
    _require(
        all(_number(value) for value in counts)
        and meter.quote_count <= 24
        and meter.daily_bar_count <= 24
        and meter.valuation_count <= 14
        and len(meter.nav_keys) + meter.quote_count + meter.daily_bar_count + meter.valuation_count
        <= 72
        and meter.q3_total_count <= 140
        and meter.charged_nav_count <= 10
        and meter.charged_nav_count
        == (
            len(set(expected) - set(meter.prior_nav_keys))
            if request.action is NavExecutionAction.ACTIVATE
            else 0
        )
        and (
            request.action is not NavExecutionAction.ROLLBACK
            or set(meter.prior_nav_keys) == set(expected)
        ),
        "daily or Q3 budget differs, or rollback attempts a refund",
    )


def validate_nav_execution(
    scope: FrozenNavGroupScope,
    group: NavGroupManifest,
    binding: NavDatabaseBinding,
    connection: NavConnectionEvidence,
    actor: NavActor,
    lease: NavExecutionLease,
    head: NavPointerHead,
    request: NavExecutionRequest,
    meter: NavExecutionMeter,
    now: datetime,
    verifier: NavExecutionVerifier,
) -> NavExecutionDecision:
    """Check one fenced pointer transition without performing any I/O or writes.

    The caller must use a real complete authority fence and transactional CAS,
    revalidate before commit, and atomically persist the journal and required
    audit. The returned snapshot grants no permission on its own.
    """

    now = _utc(now)
    _require(
        type(scope) is FrozenNavGroupScope
        and type(group) is NavGroupManifest
        and _text(scope.approval_id)
        and type(scope.nav_date) is date
        and type(scope.members) is tuple
        and len(scope.members) == 10
        and all(
            type(m) is ApprovedNavMember
            and _text(m.fund_code)
            and m.fund_code == m.fund_code.upper()
            and _text(m.source)
            for m in scope.members
        )
        and tuple(m.fund_code for m in scope.members)
        == tuple(sorted({m.fund_code for m in scope.members}))
        and _digest(scope.scope_hash)
        and scope.scope_hash
        == nav_group_scope_hash(
            scope.approval_id,
            scope.nav_date,
            scope.members,
            scope.window_start_literal,
            scope.window_end_literal,
        )
        and group.scope_hash == scope.scope_hash
        and _digest(group.manifest_hash)
        and type(group.member_count) is int
        and group.member_count == 10
        and type(group.primary_request_count) is int
        and group.primary_request_count == 10
        and type(group.supplement_request_count) is int
        and 1 <= group.supplement_request_count <= 10
        and type(group.physical_request_count) is int
        and group.physical_request_count == 10 + group.supplement_request_count
        and verifier.verify_group(scope, group, now) is True,
        "frozen group or physical request accounting differs",
    )
    _require(
        type(binding) is NavDatabaseBinding
        and type(connection) is NavConnectionEvidence
        and type(actor) is NavActor
        and type(request) is NavExecutionRequest
        and type(request.action) is NavExecutionAction
        and _uuid(request.operation_id)
        and (request.target is None or type(request.target) is NavPublication),
        "invalid transition request",
    )
    _require(
        type(lease) is NavExecutionLease
        and _text(lease.lease_id)
        and type(lease.actor) is NavActor
        and lease.approval_id == scope.approval_id
        and lease.scope_hash == scope.scope_hash
        and lease.group_hash == group.manifest_hash
        and lease.database_binding_hash == binding.binding_hash
        and lease.role == binding.writer_role
        and lease.actor == actor
        and lease.action is request.action
        and lease.operation_id == request.operation_id
        and lease.request_hash == nav_execution_request_hash(request)
        and type(lease.process_id) is int
        and lease.process_id == connection.process_id
        and lease.runtime_id == connection.runtime_id
        and lease.connection_id == connection.connection_id
        and lease.transaction_id == connection.transaction_id
        and _number(lease.account_generation)
        and _digest(lease.account_graph_hash)
        and _utc(lease.checked_at) <= _utc(lease.acquired_at) <= now < _utc(lease.valid_until)
        and verifier.verify_lease(scope, group, binding, connection, actor, request, lease, now)
        is True,
        "Account lease is absent, expired, revoked or bound to another operation",
    )
    _validate_connection(scope, binding, connection, actor, lease, now, verifier)
    _require(
        verifier.verify_clock(scope, connection, lease, now) is True,
        "the live transaction clock is unavailable, backdated or regressed",
    )
    _validate_head(head)
    _validate_pointer(request.expected)
    _require(
        request.expected == head.current
        and request.operation_id != head.current.epoch
        and (head.last is None or request.operation_id != head.last.before.epoch)
        and verifier.verify_head(scope, binding, connection, head, request.operation_id) is True,
        "locked pointer, journal or operation identity differs",
    )
    _validate_visible_publications(scope, binding.pool, head, request.target)
    if request.action is NavExecutionAction.ACTIVATE:
        _require(
            cn_market_date_from_observation(now) == scope.nav_date
            and now >= cn_market_session_close_utc(scope.nav_date)
            and now >= parse_nav_evidence_timestamp(scope.window_start_literal)
            and request.target is not None,
            "activation must follow the approved NAV date, market close and window start",
        )
        target = request.target
        if target is None:
            raise NavExecutionError("activation target is missing")
        _require(
            target.scope_hash == scope.scope_hash
            and target.approval_id == scope.approval_id
            and target.group_hash == group.manifest_hash
            and target.nav_date == scope.nav_date
            and (
                head.current.publication is None
                or target.publication_id != head.current.publication.publication_id
            )
            and verifier.verify_publication(scope, group, binding, connection, target, "candidate")
            is True,
            "activation candidate differs from the approved complete group",
        )
        current_group = target
    else:
        edge = head.last
        _require(
            edge is not None
            and edge.action is NavExecutionAction.ACTIVATE
            and head.current.publication is not None,
            "rollback requires the last actual activation",
        )
        if edge is None or head.current.publication is None:
            raise NavExecutionError("rollback has no active predecessor")
        current_group = head.current.publication
        _require(
            current_group.scope_hash == scope.scope_hash
            and current_group.group_hash == group.manifest_hash
            and current_group.nav_date == scope.nav_date
            and request.target == edge.before.publication,
            "rollback does not restore the exact previous pointer",
        )
        target = request.target
        if target is not None:
            _require(
                verifier.verify_publication(scope, None, binding, connection, target, "superseded")
                is True,
                "previous publication is not the exact superseded group",
            )
        _require(
            verifier.verify_publication(
                scope, group, binding, connection, current_group, "published"
            )
            is True,
            "current publication is not the verified active group",
        )
    if head.current.publication is not None and request.action is NavExecutionAction.ACTIVATE:
        _require(
            verifier.verify_publication(
                scope, None, binding, connection, head.current.publication, "published"
            )
            is True,
            "current publication is not the verified active group",
        )
    _validate_meter(scope, group, current_group, head, request, meter)
    _require(
        verifier.verify_meter(scope, group, connection, request, meter) is True,
        "shared budget receipt is not independently verified",
    )
    _require(
        verifier.verify_clock(scope, connection, lease, now) is True,
        "the transaction clock or lease expired during validation",
    )
    after = NavPointer(request.target, request.operation_id)
    return NavExecutionDecision(
        scope_hash=scope.scope_hash,
        group_hash=group.manifest_hash,
        database_binding_hash=binding.binding_hash,
        request_hash=nav_execution_request_hash(request),
        lease_id=lease.lease_id,
        lease_hash=nav_execution_lease_hash(lease),
        account_graph_hash=lease.account_graph_hash,
        connection_id=connection.connection_id,
        transaction_id=connection.transaction_id,
        checked_at=now,
        previous_journal_hash=head.journal_hash,
        before=head.current,
        after=after,
        meter_receipt_id=meter.receipt_id,
        meter_receipt_hash=meter.receipt_hash,
        physical_request_count=group.physical_request_count,
        charged_nav_count=meter.charged_nav_count,
    )
