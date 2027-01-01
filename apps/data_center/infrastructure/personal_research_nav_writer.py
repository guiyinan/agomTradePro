"""Fenced NAV execution for an isolated process with out-of-band approval.

No caller-supplied decision or publication key is a write capability. The
managed boundary must independently resolve originals and approve the exact
transaction. There is intentionally no default authority or database route.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol, cast
from uuid import UUID

from django.db import connections, transaction

from apps.data_center.application.personal_research_nav_execution import (
    NavActor,
    NavConnectionEvidence,
    NavDatabaseBinding,
    NavExecutionAction,
    NavExecutionError,
    NavExecutionLease,
    NavExecutionMeter,
    NavExecutionRequest,
    NavPointerHead,
    NavPoolBinding,
    NavPublication,
    PublicationState,
    nav_execution_lease_hash,
)
from apps.data_center.application.personal_research_nav_group import (
    FrozenNavGroupScope,
    NavGroupManifest,
    parse_nav_evidence_timestamp,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    NavLedgerScope,
    NavReadback,
    NavReplay,
    ServedNav,
    SharedBatch,
    SharedCharge,
    replay_nav_ledger,
)
from apps.data_center.application.personal_research_nav_originals import (
    NavGroupArchive,
    NavOriginals,
    verify_nav_originals,
)
from apps.data_center.application.query_services import query_published_fund_nav_series
from apps.data_center.domain.market_time import cn_market_date_from_observation
from shared.numeric import safe_float

from .personal_research_nav_postgres_probe import (
    NavAccountFenceCapture,
    NavAccountFenceIdentity,
    NavPostgresObservation,
    NavPostgresPointerBinding,
    read_nav_postgres_observation,
    validate_nav_postgres_execution,
)
from .personal_research_nav_store import (
    lock_nav_book,
    read_l1_nav_group,
    require_nav,
    require_restricted_nav_role,
    verify_nav_release,
    verify_nav_storage,
)
from .publication_read_snapshot import consistent_publication_read


class NavSettlementUnconfirmed(NavExecutionError):
    """Do not retry. Reconcile the reserved ID against the independent journal."""


@dataclass(frozen=True, slots=True)
class NavMandate:
    """Independently resolved approval, complete prefix and one pending change."""

    book: NavLedgerScope
    binding: NavDatabaseBinding
    history: tuple[NavChange | SharedBatch, ...]
    pending: NavChange
    reader_role: str


class NavManagedAuthority(NavGroupArchive, Protocol):
    """Ports owned by Account, the approval controller and the independent reader."""

    def account_fence(self) -> AbstractContextManager[int]:
        """Enter the caller-owned Account generation fence with a fresh graph proof."""
        ...

    def reserve(self, operation_id: str, identity: NavAccountFenceIdentity) -> NavMandate:
        """Consume once outside the writer transaction, including on unknown outcomes.

        Resolve the original scope, source group, subject, excluded inventory,
        independently complete prefix and current lease. Reject unresolved IDs
        or a previous transition awaiting independent reconciliation.
        """
        ...

    def authenticate(
        self, mandate: NavMandate, observation: NavPostgresObservation
    ) -> NavConnectionEvidence:
        """Authenticate the original approvals and their clocks on each observation.

        Reopen the retained records and source group proofs, including historical
        execution and audit evidence, both complete heads, pool, Q3 policy,
        deployment, unique writer, routing, cache, reader and the live Account graph.
        Reject drift or missing originals, even for an empty retained prefix.
        """
        ...

    def verify_external_write(
        self, book: NavLedgerScope, batch: SharedBatch, item: SharedCharge
    ) -> bool:
        """Authenticate the historical authority and actual same-key write, per item."""
        ...

    def release(self, operation_id: str, observation: NavPostgresObservation, digest: str) -> bool:
        """Independently reconstruct and issue exactly one approval in a separate transaction."""
        ...

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind default to the approved independent, read-only reader for this scope."""
        ...

    def confirm(self, operation_id: str, digest: str) -> bool:
        """Reopen and match the retained commit witness before resolving the reservation."""
        ...


class _Verifier:
    """Adapt a transaction-bound authority and verified SQL rows to the existing probe."""

    def __init__(
        self,
        authority: NavManagedAuthority,
        mandate: NavMandate,
        old: NavReplay,
        fresh: NavReplay,
        first: NavPostgresObservation,
    ) -> None:
        self.authority = authority
        self.m = mandate
        self.change = mandate.pending
        self.old = old
        self.fresh = fresh
        self.latest = first
        self.proof: NavConnectionEvidence | None = None

    def check(self, obs: NavPostgresObservation) -> NavConnectionEvidence:
        """Recheck the actual session, independent approvals, clock and lease."""
        prior = self.latest
        lease = self.change.lease
        require_nav(
            obs.wrapper_token is prior.wrapper_token
            and obs.dbapi_token is prior.dbapi_token
            and replace(obs, observed_at=prior.observed_at) == prior
            and self.change.at <= prior.observed_at <= obs.observed_at < lease.valid_until
            and (
                lease.action is NavExecutionAction.ROLLBACK
                or cn_market_date_from_observation(obs.observed_at) == self.change.scope.nav_date
            )
        )
        proof = self.authority.authenticate(self.m, obs)
        require_nav(
            type(proof) is NavConnectionEvidence
            and proof.observed_at == obs.observed_at
            and (
                self.proof is None
                or replace(proof, observed_at=self.proof.observed_at) == self.proof
            )
        )
        self.latest = obs
        self.proof = proof
        return proof

    def read_connection_evidence(
        self,
        *,
        scope: FrozenNavGroupScope,
        binding: NavDatabaseBinding,
        lease: NavExecutionLease,
        observation: NavPostgresObservation,
    ) -> NavConnectionEvidence:
        """Reopen the current independently authenticated deployment and approval."""
        require_nav(
            (scope, binding, lease) == (self.change.scope, self.m.binding, self.change.lease)
        )
        return self.check(observation)

    def verify_group(
        self, scope: FrozenNavGroupScope, group: NavGroupManifest, now: datetime
    ) -> bool:
        """Require the original ten-member group and its independent execution proofs."""
        release = (
            self.change.request.target
            if self.change.request.action is NavExecutionAction.ACTIVATE
            else self.old.head.current.publication
        )
        if release is None:
            return False
        evidence = _originals(self.m, release, self.authority)
        return scope == evidence.scope and (scope, group, now) == (
            self.change.scope,
            self.change.group,
            self.latest.observed_at,
        )

    def verify_database(self, scope: FrozenNavGroupScope, binding: NavDatabaseBinding) -> bool:
        """Require the observed deployment and approved pool."""
        return (
            scope == self.change.scope
            and binding == self.m.binding
            and binding.pool == self.m.book.pool
        )

    def verify_pool(self, scope: FrozenNavGroupScope, pool: NavPoolBinding) -> bool:
        """Match the ledger's frozen pool."""
        return scope == self.change.scope and pool == self.m.book.pool

    def verify_connection(
        self,
        scope: FrozenNavGroupScope,
        binding: NavDatabaseBinding,
        connection: NavConnectionEvidence,
        actor: NavActor,
        lease: NavExecutionLease,
        now: datetime,
    ) -> bool:
        """Require the post-lease proof for this precise subject and session."""
        return (
            self.verify_database(scope, binding)
            and connection == self.proof
            and actor == lease.actor
            and lease == self.change.lease
            and now == self.latest.observed_at
        )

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
        """Reject substitution of another lease or requested action."""
        return (
            self.verify_group(scope, group, now)
            and request == self.change.request
            and self.verify_connection(scope, binding, connection, actor, lease, now)
        )

    def verify_clock(
        self,
        scope: FrozenNavGroupScope,
        connection: NavConnectionEvidence,
        lease: NavExecutionLease,
        now: datetime,
    ) -> bool:
        """Reauthenticate probe times, including the second live clock."""
        if scope != self.change.scope or lease != self.change.lease or connection != self.proof:
            return False
        self.check(replace(self.latest, observed_at=now))
        return True

    def verify_head(
        self,
        scope: FrozenNavGroupScope,
        binding: NavDatabaseBinding,
        connection: NavConnectionEvidence,
        head: NavPointerHead,
        operation_id: str,
    ) -> bool:
        """Compare every retained journal edge under lock."""
        verify_nav_storage(self.m.book, self.old)
        return (
            head == self.old.head
            and operation_id == self.change.request.operation_id
            and self.verify_database(scope, binding)
            and connection == self.proof
        )

    def read_pointer_binding(
        self,
        *,
        scope: FrozenNavGroupScope,
        binding: NavDatabaseBinding,
        lease: NavExecutionLease,
        observation: NavPostgresObservation,
        head: NavPointerHead,
    ) -> NavPostgresPointerBinding:
        """Read activation identity from the complete independently retained journal."""
        require_nav(
            self.verify_database(scope, binding)
            and lease == self.change.lease
            and observation == self.latest
            and head == self.old.head
        )
        return NavPostgresPointerBinding(
            self.m.book.publication_key,
            self.m.book.pointer_id,
            self.old.activation_id,
            head,
            nav_execution_lease_hash(lease),
        )

    def verify_publication(
        self,
        scope: FrozenNavGroupScope,
        group: NavGroupManifest | None,
        binding: NavDatabaseBinding,
        connection: NavConnectionEvidence,
        publication: NavPublication,
        state: PublicationState,
    ) -> bool:
        """Validate the exact database release and active policy for the target."""
        target = publication == self.change.request.target
        verify_nav_release(
            self.m.book,
            publication,
            state,
            self.latest.observed_at,
            active_policy=target,
            originals=_originals(self.m, publication, self.authority),
        )
        return (
            self.verify_database(scope, binding)
            and connection == self.proof
            and (group is None or group == self.change.group)
            and publication in self.fresh.publications
        )

    def verify_meter(
        self,
        scope: FrozenNavGroupScope,
        group: NavGroupManifest,
        connection: NavConnectionEvidence,
        request: NavExecutionRequest,
        meter: NavExecutionMeter,
    ) -> bool:
        """Require the exact receipt recomputed during full replay."""
        return (
            self.verify_group(scope, group, self.latest.observed_at)
            and connection == self.proof
            and request == self.change.request
            and meter == self.change.meter
            and len(self.fresh.charged - self.old.charged) == meter.charged_nav_count
        )


def _originals(m: NavMandate, release: NavPublication, archive: NavGroupArchive) -> NavOriginals:
    """Reopen each immutable release under its own activation, including after withdrawal."""
    activations = [
        entry
        for entry in (*m.history, m.pending)
        if type(entry) is NavChange
        and entry.request.action is NavExecutionAction.ACTIVATE
        and entry.request.target == release
    ]
    require_nav(len(activations) == 1)
    original = activations[0]
    evidence = verify_nav_originals(
        release, archive.open_group(release.publication_id), original.group, original.at
    )
    require_nav(evidence.scope == original.scope)
    return evidence


def _verify_history(
    m: NavMandate, state: NavReplay, at: datetime, archive: NavGroupArchive
) -> tuple[NavOriginals, datetime] | None:
    """Keep the current release's verified originals and actual publication clock together."""
    verify_nav_storage(m.book, state)
    current = None
    for release in state.publications:
        active = release == state.head.current.publication
        evidence = _originals(m, release, archive)
        published = verify_nav_release(
            m.book,
            release,
            "published" if active else "superseded",
            at,
            active_policy=False,
            originals=evidence,
        )
        if active:
            if current is not None or published is None or published > at:
                raise NavExecutionError("inconsistent active NAV publication")
            current = evidence, published
    require_nav((current is None) == (state.head.current.publication is None))
    return current


class _IndependentReadBinding(Protocol):
    @property
    def binding(self) -> NavDatabaseBinding: ...

    @property
    def reader_role(self) -> str: ...


@contextmanager
def _reader_snapshot(
    m: _IndependentReadBinding, backend_pid: int, writer_wrapper: object | None = None
) -> Iterator[datetime]:
    """Use a separate read-only role on the original instance and approved database."""
    target = m.binding.target
    reader = connections["default"]
    require_nav(
        reader is not writer_wrapper
        and reader.vendor == "postgresql"
        and not reader.in_atomic_block
        and reader.get_autocommit()
        and m.reader_role != m.binding.writer_role
    )
    with consistent_publication_read("fund.nav"):
        require_restricted_nav_role()
        with reader.cursor() as cursor:
            cursor.execute(
                """SELECT system_identifier::text, d.oid::bigint,d.datname,current_user,session_user,
                    pg_backend_pid()<>%s, current_setting('transaction_read_only'),
                    NOT has_function_privilege('research_nav.apply_change(uuid,text)','EXECUTE'),
                    NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication),
                    clock_timestamp()
                FROM pg_catalog.pg_control_system() CROSS JOIN pg_catalog.pg_database d
                CROSS JOIN pg_catalog.pg_roles r WHERE datname=current_database() AND r.rolname=current_user""",
                [backend_pid],
            )
            row = cursor.fetchone()
            require_nav(
                row is not None
                and row[:-1]
                == (
                    target.system_identifier,
                    target.database_oid,
                    target.database_name,
                    m.reader_role,
                    m.reader_role,
                    True,
                    "on",
                    True,
                    True,
                )
            )
        yield cast(datetime, row[-1])


def _verify_readback(
    m: NavMandate, state: NavReplay, observed_at: datetime, archive: NavGroupArchive
) -> tuple[datetime, datetime, tuple[ServedNav, ...]] | None:
    """Check the original publication, ten served members and all retained receipts."""
    verified = _verify_history(m, state, observed_at, archive)
    candidate = m.pending.request.target
    if (
        m.pending.request.action is NavExecutionAction.ACTIVATE
        and candidate is not None
        and candidate not in state.publications
    ):
        # An aborted activation still needs its own original, unchanged candidate.
        verify_nav_release(
            m.book,
            candidate,
            "candidate",
            observed_at,
            active_policy=False,
            originals=_originals(m, candidate, archive),
        )
    active = state.head.current.publication
    served: list[ServedNav] = []
    strict_members = m.pending.scope.members
    if verified is not None:
        originals, published = verified
        sources = {b.primary.fund_code: b.primary for b in originals.bindings}
        clocks = {a.primary_request_id: a.available_at for a in originals.availability}
        if originals.scope.l1_previous_open is not None:
            require_nav(active == originals.publication)
            served.extend(read_l1_nav_group(m.book, originals, published, observed_at))
            strict_members = ()
    for member in strict_members:
        result = query_published_fund_nav_series(
            member.fund_code, publication_key=m.book.publication_key
        )
        rows = result.get("rows")
        if active is None:
            require_nav(
                result.get("must_not_use_for_decision") is True
                and result.get("publication_id") is None
                and result.get("blocked_reason") == "canonical_publication_missing"
                and rows == []
            )
        else:
            source = sources.get(member.fund_code)
            if (
                source is None
                or type(rows) is not list
                or len(rows) != 1
                or type(rows[0]) is not dict
            ):
                raise NavExecutionError("missing or ambiguous NAV readback member")
            row = rows[0]
            require_nav(
                result.get("must_not_use_for_decision") is False
                and result.get("dataset_key") == "fund.nav"
                and result.get("freshness_status") == "fresh"
                and result.get("blocked_reason") == ""
                and _read_clock(result.get("published_at")) == published
                and result.get("publication_key") == m.book.publication_key
                and result.get("publication_id") == active.publication_id
                and result.get("publication_hash") == active.publication_hash
                and row.get("fund_code") == member.fund_code
                and row.get("source") == member.source
                and row.get("nav_date") == active.nav_date.isoformat()
            )
            value = row.get("nav")
            available_at = _read_clock(row.get("available_at"))
            fetched_at = _read_clock(row.get("fetched_at"))
            require_nav(
                type(value) is float
                and safe_float(value) is not None
                and Decimal(str(value)) == source.nav_decimal
                and available_at == clocks[source.request_id]
                and fetched_at == source.fetched_at
            )
            served.append(
                ServedNav(
                    row["fund_code"],
                    row["source"],
                    date.fromisoformat(row["nav_date"]),
                    Decimal(str(value)),
                    available_at,
                    fetched_at,
                )
            )
    if verified is None or m.pending.request.action is not NavExecutionAction.ACTIVATE:
        return None
    if active != candidate:
        # Reconciliation can be reading the prior release after an aborted activation.
        return None
    require_nav(len(served) == len({item.fund_code for item in served}) == 10)
    return verified[1], verified[0].times.cutoff, tuple(served)


def _read_clock(value: object) -> datetime:
    if not isinstance(value, str):
        raise NavExecutionError("missing NAV readback clock")
    return parse_nav_evidence_timestamp(value)


def _read_finished_at() -> datetime:
    with connections["default"].cursor() as cursor:
        cursor.execute("SELECT pg_catalog.clock_timestamp()")
        return cast(datetime, cursor.fetchone()[0])


def _confirm_readback(
    m: NavMandate, state: NavReplay, writer: NavPostgresObservation, archive: NavGroupArchive
) -> NavReadback | None:
    with _reader_snapshot(m, writer.backend_pid, writer.wrapper_token) as stamp:
        read = _verify_readback(m, state, stamp, archive)
        if m.pending.request.action is not NavExecutionAction.ACTIVATE:
            return None
        active = state.head.current.publication
        if read is None or active is None:
            raise NavExecutionError("missing activation readback")
        published, cutoff, rows = read
        finished = _read_finished_at()
        require_nav(
            state.head.current.epoch
            == state.rows[-1].operation_id
            == m.pending.request.operation_id
            and writer.observed_at <= stamp
            and published <= stamp <= finished <= cutoff
        )
        return NavReadback(
            m.pending.request.operation_id,
            state.rows[-1].digest,
            m.book.digest,
            m.binding.binding_hash,
            m.book.publication_key,
            active,
            published,
            finished,
            cutoff,
            rows,
        )


def _prepare(
    authority: NavManagedAuthority, m: NavMandate, capture: NavAccountFenceCapture
) -> _Verifier:
    change = m.pending
    first = read_nav_postgres_observation(
        binding=m.binding, lease=change.lease, capture_fence=capture
    )
    require_nav(first.observed_at >= change.at and m.book.pool == m.binding.pool)
    old = replay_nav_ledger(m.book, m.history)
    fresh = replay_nav_ledger(m.book, (*m.history, change))
    verifier = _Verifier(authority, m, old, fresh, first)
    verifier.check(first)
    lock_nav_book(m.book)
    _verify_history(m, old, first.observed_at, authority)
    for batch in m.history:
        if type(batch) is SharedBatch:
            for item in batch.charges:
                require_nav(authority.verify_external_write(m.book, batch, item))
    decision = validate_nav_postgres_execution(
        scope=change.scope,
        group=change.group,
        binding=m.binding,
        actor=change.lease.actor,
        lease=change.lease,
        head=old.head,
        request=change.request,
        meter=change.meter,
        capture_fence=capture,
        verifier=verifier,
    )
    require_nav(decision.after == fresh.head.current and decision.before == old.head.current)
    return verifier


def _checkpoint(verifier: _Verifier, capture: NavAccountFenceCapture) -> None:
    m = verifier.m

    def observe() -> NavPostgresObservation:
        return read_nav_postgres_observation(
            binding=m.binding, lease=m.pending.lease, capture_fence=capture
        )

    verifier.check(observe())
    require_restricted_nav_role()
    # The independent check itself may have outlived the original Account transaction.
    last = observe()
    require_nav(
        last.dbapi_token is verifier.latest.dbapi_token
        and last.wrapper_token is verifier.latest.wrapper_token
        and replace(last, observed_at=verifier.latest.observed_at) == verifier.latest
        and last.observed_at >= verifier.latest.observed_at
        and (
            m.pending.lease.action is NavExecutionAction.ROLLBACK
            or cn_market_date_from_observation(last.observed_at) == m.pending.scope.nav_date
        )
    )


def execute_research_nav(
    *,
    operation_id: str,
    authority: NavManagedAuthority,
    capture_fence: NavAccountFenceCapture,
    check_market: Callable[[NavMandate], None] | None = None,
) -> NavReplay:
    """Execute one reserved operation and require a separate committed business read.

    Never retry an ID. After release, any uncertainty requires out-of-band
    reconciliation of the journal, pointer, account lease and committed evidence.
    """
    db = connections["default"]
    require_nav(
        db.vendor == "postgresql"
        and db.alias == "default"
        and not db.in_atomic_block
        and db.get_autocommit()
        and str(UUID(operation_id)) == operation_id
        and UUID(operation_id).int > 0
    )
    releasing = False
    try:
        with transaction.atomic(using="default", durable=True):
            with authority.account_fence() as generation:
                identity = capture_fence(using="default", connection=db, generation=generation)
                m = authority.reserve(operation_id, identity)
                require_nav(
                    type(m) is NavMandate
                    and type(m.pending) is NavChange
                    and m.pending.request.operation_id == operation_id
                    and m.pending.lease.account_generation == generation
                    and m.pending.lease.transaction_id == identity.transaction_xid
                    and identity.wrapper_token is db
                    and identity.dbapi_token is db.connection
                    and type(m.history) is tuple
                    and bool(m.reader_role)
                    and m.reader_role != m.binding.writer_role
                )
                if check_market is not None:
                    check_market(m)
                verifier = _prepare(authority, m, capture_fence)
                digest = verifier.fresh.rows[-1].digest
                releasing = True
                require_nav(authority.release(operation_id, verifier.latest, digest))
                _checkpoint(verifier, capture_fence)
                with db.cursor() as cursor:
                    cursor.execute(
                        "SELECT research_nav.apply_change(%s,%s)", [UUID(operation_id), digest]
                    )
                    require_nav(cursor.fetchone() == (digest,))
                _checkpoint(verifier, capture_fence)
                _verify_history(m, verifier.fresh, verifier.latest.observed_at, authority)
                _checkpoint(verifier, capture_fence)
        with authority.independent_reader():
            readback = _confirm_readback(m, verifier.fresh, verifier.latest, authority)
        require_nav(authority.confirm(operation_id, digest))
        return replace(verifier.fresh, readback=readback)
    except Exception as exc:
        if releasing:
            raise NavSettlementUnconfirmed(
                "NAV settlement unconfirmed. Reconcile the reserved operation without retry."
            ) from exc
        raise
