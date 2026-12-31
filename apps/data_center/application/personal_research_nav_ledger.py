"""Replay authenticated receipts for one isolated fund.nav publication key.

The ledger interleaves NAV changes with other writers' receipts. A digest binds
bytes, never the source of an approval. The storage adapter must reopen all
originals and compare every row and the complete head under the same lock.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionAction,
    NavExecutionError,
    NavExecutionLease,
    NavExecutionMeter,
    NavExecutionRequest,
    NavMeterKey,
    NavPointer,
    NavPointerHead,
    NavPoolBinding,
    NavPoolKind,
    NavPublication,
    NavTransition,
    _digest,
    _hash,
    _json_value,
    _nav_wire_fields,
    _number,
    _require,
    _text,
    _utc,
    _uuid,
    _validate_head,
    _validate_meter,
    _validate_pool_shape,
    _validate_publication,
    _validate_publication_pair,
    nav_execution_request_hash,
)
from apps.data_center.application.personal_research_nav_group import (
    ApprovedNavMember,
    FrozenNavGroupScope,
    NavGroupManifest,
    nav_group_scope_hash,
    parse_nav_evidence_timestamp,
)
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)


@dataclass(frozen=True, slots=True)
class NavLedgerScope:
    """The independently assigned single pool, subject and shared counting unit."""

    ledger_id: str
    publication_key: str
    pointer_id: UUID
    pool: NavPoolBinding
    tenant_id: str
    owner_id: str
    q3_period: str
    q3_unit: str

    @property
    def digest(self) -> str:
        """Bind the entire policy, including the independently provisioned row."""

        return _hash({**asdict(self), "pointer_id": str(self.pointer_id)})


@dataclass(frozen=True, slots=True)
class SharedCharge:
    """One exact non-NAV fact or approved cumulative Q3 item."""

    category: str
    item_hash: str
    period: str | None = None
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class SharedBatch:
    """Original receipt from another authorized writer sharing this ledger."""

    operation_id: str
    receipt_id: str
    audit_id: str
    day: date
    authorization_hash: str
    audit_hash: str
    charges: tuple[SharedCharge, ...]


@dataclass(frozen=True, slots=True)
class NavChange:
    """A retained transition, including the exact original scope and lease."""

    scope: FrozenNavGroupScope
    group: NavGroupManifest
    request: NavExecutionRequest
    lease: NavExecutionLease
    meter: NavExecutionMeter
    activation_id: str | None
    audit_id: str
    at: datetime


@dataclass(frozen=True, slots=True)
class NavLedgerRow:
    """The immutable body shared by the ledger and its required audit."""

    sequence: int
    operation_id: str
    receipt_id: str
    audit_id: str
    previous_hash: str
    payload: str
    digest: str


@dataclass(frozen=True, slots=True, repr=False)
class ServedNav:
    """One value returned by the published query, independent of the expected original."""

    fund_code: str
    source: str
    nav_date: date
    nav: Decimal
    available_at: datetime | None
    fetched_at: datetime
    available_by: datetime | None = None
    l1_proof_hash: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class NavReadback:
    """Independent activation read. Its provenance still requires the controller's evidence."""

    operation_id: str
    journal_digest: str
    policy_hash: str
    binding_hash: str
    publication_key: str
    publication: NavPublication
    published_at: datetime
    observed_at: datetime
    cutoff: datetime
    rows: tuple[ServedNav, ...]


@dataclass(frozen=True, slots=True)
class NavReplay:
    """Exact observed state, including invisible releases and prior charges."""

    head: NavPointerHead
    activation_id: str | None
    charged: frozenset[NavMeterKey]
    publications: tuple[NavPublication, ...]
    rows: tuple[NavLedgerRow, ...]
    # Replaying a ledger cannot recreate a live observation.
    readback: NavReadback | None = field(default=None, repr=False)


def _validate_book(book: NavLedgerScope) -> None:
    _require(
        type(book) is NavLedgerScope
        and type(book.pointer_id) is UUID
        and book.pointer_id.int > 0
        and all(
            _text(v)
            for v in (
                book.ledger_id,
                book.tenant_id,
                book.owner_id,
                book.publication_key,
                book.q3_period,
                book.q3_unit,
            )
        )
        and len(book.publication_key) <= 300
        and book.publication_key.casefold() not in ("current", "execution")
        and type(book.pool) is NavPoolBinding,
        "isolated ledger binding is invalid",
    )
    _validate_pool_shape(
        book.pool,
        tuple(
            ApprovedNavMember(m.fund_code, m.nav_source or "")
            for m in book.pool.members
            if m.kind is NavPoolKind.LISTED_ETF
        ),
    )


def _validate_authority(book: NavLedgerScope, change: NavChange) -> None:
    scope, group, lease, request = change.scope, change.group, change.lease, change.request
    _validate_pool_shape(book.pool, scope.members)
    _require(
        type(request.action) is NavExecutionAction
        and scope.scope_hash
        == nav_group_scope_hash(
            scope.approval_id,
            scope.nav_date,
            scope.members,
            scope.window_start_literal,
            scope.window_end_literal,
            scope.l1_previous_open,
        )
        and _text(scope.approval_id)
        and scope.approval_id == lease.approval_id
        and type(group) is NavGroupManifest
        and scope.scope_hash == group.scope_hash == lease.scope_hash
        and _digest(group.manifest_hash)
        and group.manifest_hash == lease.group_hash
        and _number(group.member_count)
        and _number(group.primary_request_count)
        and _number(group.supplement_request_count)
        and _number(group.physical_request_count)
        and group.member_count == group.primary_request_count == 10
        and 1 <= group.supplement_request_count <= 10
        and group.physical_request_count == 10 + group.supplement_request_count
        and (lease.actor.tenant_id, lease.actor.owner_id) == (book.tenant_id, book.owner_id)
        and all(
            _text(v)
            for v in (
                lease.actor.operator_id,
                lease.lease_id,
                lease.role,
                lease.runtime_id,
                lease.connection_id,
                lease.transaction_id,
            )
        )
        and _number(lease.account_generation)
        and _number(lease.process_id)
        and lease.process_id > 0
        and _digest(lease.database_binding_hash)
        and _digest(lease.account_graph_hash)
        and lease.operation_id == request.operation_id
        and lease.action is request.action
        and lease.request_hash == nav_execution_request_hash(request)
        and _utc(lease.checked_at)
        <= _utc(lease.acquired_at)
        <= _utc(change.at)
        < _utc(lease.valid_until),
        "historical authority, execution scope or time differs",
    )


class _Replay:
    def __init__(self, book: NavLedgerScope) -> None:
        self.book = book
        self.head = NavPointerHead(NavPointer(None, None), None, "")
        self.activation: str | None = None
        self.before_activation: str | None = None
        self.activations: set[str] = set()
        self.leases: set[str] = set()
        self.releases: dict[str, NavPublication] = {}
        self.groups: dict[str, NavGroupManifest] = {}
        self.charged: set[NavMeterKey] = set()
        self.external: set[tuple[date | None, SharedCharge]] = set()
        self.counts: Counter[tuple[date, str]] = Counter()
        self.q3 = 0
        self.last_at: datetime | None = None

    def add_external(self, batch: SharedBatch) -> None:
        """Charge distinct daily and cumulative items without touching the NAV pointer."""
        day = batch.day
        _require(
            type(day) is date
            and _digest(batch.authorization_hash)
            and _digest(batch.audit_hash)
            and type(batch.charges) is tuple
            and bool(batch.charges),
            "external receipt is incomplete",
        )
        for item in batch.charges:
            _require(type(item) is SharedCharge and _digest(item.item_hash), "invalid charge")
            cumulative = item.category == "q3"
            key = (None if cumulative else day, item)
            _require(key not in self.external, "duplicate shared charge")
            self.external.add(key)
            if cumulative:
                _require(
                    item.period == self.book.q3_period and item.unit == self.book.q3_unit,
                    "Q3 unit differs",
                )
                self.q3 += 1
            else:
                _require(
                    item.category in ("quote", "daily_bar", "valuation")
                    and item.period is None
                    and item.unit is None,
                    "invalid external daily charge",
                )
                self.counts[day, item.category] += 1
        _require(
            self.q3 <= 140
            and self.counts[day, "quote"] <= 24
            and self.counts[day, "daily_bar"] <= 24
            and self.counts[day, "valuation"] <= 14,
            "external budget exceeded",
        )

    def add_change(self, change: NavChange, digest: str) -> None:
        """Replay a verified command against every historical release."""
        _validate_authority(self.book, change)
        original = self.groups.setdefault(change.group.manifest_hash, change.group)
        _require(original == change.group, "same NAV manifest has different request counts")
        request, scope = change.request, change.scope
        target = request.target
        _require(
            request.expected == self.head.current
            and change.lease.lease_id not in self.leases
            and (self.last_at is None or _utc(change.at) >= self.last_at),
            "stale head, lease or clock",
        )
        self.leases.add(change.lease.lease_id)
        self.last_at = _utc(change.at)
        group_release: NavPublication | None
        if request.action is NavExecutionAction.ACTIVATE:
            if target is None:
                raise NavExecutionError("missing activation target")
            _require(
                cn_market_date_from_observation(change.at) == scope.nav_date
                and change.at >= cn_market_session_close_utc(scope.nav_date)
                and change.at >= parse_nav_evidence_timestamp(scope.window_start_literal)
                and target.publication_id not in self.releases,
                "activation reuses an old release or differs from its approved date",
            )
            _validate_publication(scope, self.book.pool, target)
            for earlier in self.releases.values():
                _validate_publication_pair(earlier, target)
            activation = change.activation_id
            _require(
                activation is not None
                and _text(activation)
                and len(activation) <= 300
                and activation not in self.activations,
                "new activation identity required",
            )
            if activation is not None:
                self.activations.add(activation)
            self.releases[target.publication_id] = target
            group_release = target
        else:
            last = self.head.last
            _require(
                last is not None
                and last.action is NavExecutionAction.ACTIVATE
                and target == last.before.publication
                and change.activation_id == self.before_activation,
                "rollback must restore the precise previous publication and activation",
            )
            group_release = self.head.current.publication
        self._meter(change, group_release)
        self.before_activation, self.activation = self.activation, change.activation_id
        after = NavPointer(target, request.operation_id)
        edge = NavTransition(request.action, request.operation_id, request.expected, after)
        self.head = NavPointerHead(after, edge, digest)
        _validate_head(self.head)

    def _meter(self, change: NavChange, release: NavPublication | None) -> None:
        scope, meter = change.scope, change.meter
        day = scope.nav_date
        if release is None:
            raise NavExecutionError("missing metered publication")
        _require(
            release.approval_id == scope.approval_id
            and release.scope_hash == scope.scope_hash
            and release.group_hash == change.group.manifest_hash
            and release.nav_date == day,
            "original group differs",
        )
        _validate_meter(scope, change.group, release, self.head, change.request, meter)
        _require(
            set(meter.prior_nav_keys) == self.charged.intersection(meter.nav_keys)
            and meter.quote_count == self.counts[day, "quote"]
            and meter.daily_bar_count == self.counts[day, "daily_bar"]
            and meter.valuation_count == self.counts[day, "valuation"]
            and meter.q3_total_count == self.q3,
            "shared meter omits or invents prior charges",
        )
        # Meter real new charges on the review date, even for a prior-open NAV.
        # Natural keys keep their source NAV date so exact reuse never charges twice.
        self.counts[day, "nav"] += len(set(meter.nav_keys) - self.charged)
        self.charged.update(meter.nav_keys)
        _require(self.counts[day, "nav"] <= 10, "daily NAV budget exceeded")


def replay_nav_ledger(
    book: NavLedgerScope, entries: tuple[NavChange | SharedBatch, ...]
) -> NavReplay:
    """Recompute every transition and charge, starting at the authenticated genesis."""

    _validate_book(book)
    state = _Replay(book)
    rows: list[NavLedgerRow] = []
    operations: set[str] = set()
    audits: set[str] = set()
    receipts: set[str] = set()
    previous = ""
    policy = book.digest
    for seq, entry in enumerate(entries, 1):
        if type(entry) is NavChange:
            op, receipt = entry.request.operation_id, entry.meter.receipt_id
        elif type(entry) is SharedBatch:
            op, receipt = entry.operation_id, entry.receipt_id
        else:
            raise NavExecutionError("unknown shared ledger entry")
        audit = entry.audit_id
        _require(
            _uuid(op)
            and op not in operations
            and _text(receipt)
            and receipt not in receipts
            and _text(audit)
            and audit not in audits,
            "missing or replayed operation, audit or receipt",
        )
        operations.add(op)
        receipts.add(receipt)
        audits.add(audit)
        payload = json.dumps(
            {
                "schema": "research-ledger.v1",
                "policy": policy,
                "sequence": seq,
                "previous": previous,
                "entry": asdict(entry, dict_factory=_nav_wire_fields),
            },
            default=_json_value,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        if type(entry) is NavChange:
            state.add_change(entry, digest)
        elif type(entry) is SharedBatch:
            state.add_external(entry)
        rows.append(NavLedgerRow(seq, op, receipt, audit, previous, payload, digest))
        previous = digest
    return NavReplay(
        state.head,
        state.activation,
        frozenset(state.charged),
        tuple(state.releases.values()),
        tuple(rows),
    )
