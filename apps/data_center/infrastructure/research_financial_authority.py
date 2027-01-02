"""PostgreSQL receipt verification for an already approved Q3 release.

The independent controller supplies retained custody (release, NAV mandate and
publisher PID). This adapter never issues an approval, reserves a key, changes a
pointer or opens a write transaction: it re-proves the database's committed F
approval, journal/audit/outbox bytes, XID visibility, activation audit/outbox pair
and effective pointer before returning the release and exact four-batch history.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from typing import Literal, Protocol, cast
from uuid import UUID

from django.db import connections, transaction

from apps.data_center.application.personal_research_financial import (
    ResearchFinancialAuthority,
    ResearchFinancialRelease,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    _require,
    _utc,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    NavLedgerScope,
    SharedBatch,
    SharedCharge,
    replay_nav_ledger,
)
from core.integration.data_center_audit import (
    AuditOutcome,
    AuditScopeRef,
    publication_audit_event_id,
    read_data_center_audit_snapshot,
)

from .personal_research_nav_store import require_restricted_nav_role, verify_nav_storage
from .personal_research_nav_writer import NavMandate
from .publication_models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
)

ExternalWriteVerifier = Callable[[NavLedgerScope, SharedBatch, SharedCharge], bool]
_BatchTuple = tuple[NavChange | SharedBatch, ...]


@dataclass(frozen=True, slots=True)
class RetainedResearchFinancialActivation:
    """Custody-pinned release and the original NAV mandate for the same shared book."""

    release: ResearchFinancialRelease
    nav_mandate: NavMandate
    publisher_backend_pid: int | None = None

    def __post_init__(self) -> None:
        self.release.__post_init__()
        _require(
            isinstance(self.nav_mandate, NavMandate)
            and self.nav_mandate.book == self.release.scope.book
            and self.nav_mandate.binding.target == self.release.scope.binding.target
            and type(self.nav_mandate.pending) is NavChange
            and len(self.nav_mandate.history) == 2
            and all(isinstance(row, SharedBatch) for row in self.nav_mandate.history)
            and self.release.batch.day == self.nav_mandate.pending.scope.nav_date,
            "retained NAV mandate and Q3 release do not share one book and day",
        )
        if self.publisher_backend_pid is not None:
            _require(
                type(self.publisher_backend_pid) is int and self.publisher_backend_pid > 0,
                "publisher backend PID must be positive when retained",
            )


class ResearchFinancialRetainedCustody(Protocol):
    """Independent controller custody; reopen returns None when revoked or absent."""

    def reopen(self, activation_id: str) -> RetainedResearchFinancialActivation | None:
        """Reopen only independently retained activation material for this exact ID."""
        ...


@dataclass(frozen=True, slots=True)
class PinnedResearchFinancialCustody:
    """Single-run immutable custody pin for a retained activation record."""

    retained: RetainedResearchFinancialActivation

    def __post_init__(self) -> None:
        if not isinstance(self.retained, RetainedResearchFinancialActivation):
            raise ValueError("pinned Q3 custody requires a retained activation record")

    def reopen(self, activation_id: str) -> RetainedResearchFinancialActivation | None:
        """Return the pinned record only when its own approved activation ID matches."""
        release_id = self.retained.release.request.activation_id
        return self.retained if activation_id == release_id else None


def _mapping(value: object) -> Mapping[str, object] | None:
    if type(value) is not dict or not all(type(k) is str for k in value):
        return None
    return cast(Mapping[str, object], value)


def _loads(text: str) -> Mapping[str, object] | None:
    try:
        value: object = json.loads(text)
    except ValueError:
        return None
    return _mapping(value)


def _charge(raw: object) -> SharedCharge | None:
    row = _mapping(raw)
    if row is None or set(row) != {"category", "item_hash", "period", "unit"}:
        return None
    category, item_hash, period, unit = (
        row["category"],
        row["item_hash"],
        row["period"],
        row["unit"],
    )
    if (
        type(category) is not str
        or type(item_hash) is not str
        or (period is not None and type(period) is not str)
        or (unit is not None and type(unit) is not str)
    ):
        return None
    return SharedCharge(category, item_hash, period, unit)


def _batch_from_entry(raw: object) -> SharedBatch | None:
    entry = _mapping(raw)
    if entry is None or set(entry) != {
        "operation_id",
        "receipt_id",
        "audit_id",
        "day",
        "authorization_hash",
        "audit_hash",
        "charges",
    }:
        return None
    charges_raw = entry["charges"]
    day_text = entry["day"]
    if type(charges_raw) is not list or type(day_text) is not str:
        return None
    charges: list[SharedCharge] = []
    for item in charges_raw:
        charge = _charge(item)
        if charge is None:
            return None
        charges.append(charge)
    try:
        day = date.fromisoformat(day_text)
    except ValueError:
        return None
    if day.isoformat() != day_text or not charges:
        return None
    fields = (
        entry["operation_id"],
        entry["receipt_id"],
        entry["audit_id"],
        entry["authorization_hash"],
        entry["audit_hash"],
    )
    if not all(type(item) is str for item in fields):
        return None
    operation_id, receipt_id, audit_id, auth_hash, audit_hash = cast(
        tuple[str, str, str, str, str], fields
    )
    return SharedBatch(
        operation_id, receipt_id, audit_id, day, auth_hash, audit_hash, tuple(charges)
    )


def _manifest_window(manifest: Mapping[str, object]) -> tuple[datetime, datetime] | None:
    start, until = manifest.get("start"), manifest.get("until")
    if type(start) is not str or type(until) is not str:
        return None
    try:
        return _utc(datetime.fromisoformat(start)), _utc(datetime.fromisoformat(until))
    except ValueError:
        return None


def _manifest_rows(manifest: Mapping[str, object], batch: SharedBatch) -> bool:
    rows = manifest.get("rows")
    if type(rows) is not list:
        return False
    charges: list[SharedCharge] = []
    for raw in rows:
        row = _mapping(raw)
        charge = _charge(row.get("charge")) if row is not None else None
        if charge is None:
            return False
        charges.append(charge)
    return tuple(charges) == batch.charges


def _manifest_charge_row(
    manifest: Mapping[str, object], code: str, metric: str, fact_pk: str, content_hash: str
) -> SharedCharge | None:
    rows = manifest.get("rows")
    if type(rows) is not list:
        return None
    found: list[SharedCharge] = []
    for raw in rows:
        row = _mapping(raw)
        if row is None:
            return None
        if (
            row.get("code") == code
            and row.get("metric") == metric
            and row.get("fact_pk") == fact_pk
            and row.get("content_hash") == content_hash
        ):
            charge = _charge(row.get("charge"))
            if charge is None:
                return None
            found.append(charge)
    return found[0] if len(found) == 1 else None


@contextmanager
def _authority_scope(phase: Literal["activate", "read"]) -> Iterator[None]:
    db = connections["default"]
    if phase == "read":
        if db.in_atomic_block:
            yield
        else:
            _require(
                db.get_autocommit(), "Q3 authority read requires autocommit or a caller snapshot"
            )
            with transaction.atomic(using="default"):
                with db.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                yield
        return
    _require(
        db.in_atomic_block and not db.get_autocommit(),
        "Q3 activation reopen must run inside the publisher Account transaction",
    )
    yield


class PostgresResearchFinancialAuthority(ResearchFinancialAuthority):
    """Database-verifiable part of ResearchFinancialAuthority on the default login."""

    def __init__(
        self,
        custody: ResearchFinancialRetainedCustody,
        *,
        verify_external: ExternalWriteVerifier | None = None,
    ) -> None:
        """Bind independent retained custody and optional external Q/T receipt verifier."""
        if not callable(getattr(custody, "reopen", None)):
            raise TypeError("Q3 retained custody must provide reopen(activation_id)")
        if verify_external is not None and not callable(verify_external):
            raise TypeError("external write verifier must be callable")
        self._custody = custody
        self._verify_external = verify_external

    def reopen(
        self,
        activation_id: str,
        *,
        phase: Literal["activate", "read"],
        at: datetime,
        cutoff: datetime,
    ) -> tuple[ResearchFinancialRelease, _BatchTuple, int]:
        """Re-prove session ACLs, committed F approval, four-entry storage and activation."""
        _require(
            type(activation_id) is str
            and phase in ("activate", "read")
            and type(at) is datetime
            and type(cutoff) is datetime,
            "invalid Q3 reopen selector",
        )
        cutoff_utc, at_utc = _utc(cutoff), _utc(at)
        _require(cutoff_utc <= at_utc, "Q3 reopen clock precedes cutoff")
        retained = self._custody.reopen(activation_id)
        if not isinstance(retained, RetainedResearchFinancialActivation):
            raise NavExecutionError("independent retained Q3 release is unavailable or revoked")
        release = retained.release
        release.__post_init__()
        scope, book = release.scope, release.scope.book
        db = connections["default"]
        _require(
            db.vendor == "postgresql" and db.alias == "default",
            "Q3 authority requires the PostgreSQL default connection",
        )
        with _authority_scope(phase), db.cursor() as cur:
            cur.execute(
                """SELECT system_identifier::text,d.oid::bigint,current_database(),current_user,
                          session_user,pg_backend_pid(),current_setting('transaction_read_only'),
                          current_setting('transaction_isolation'),clock_timestamp(),
                          NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole
                               OR r.rolcreatedb OR r.rolreplication)
                       FROM pg_catalog.pg_control_system() CROSS JOIN pg_catalog.pg_database d
                       JOIN pg_catalog.pg_roles r ON r.rolname=current_user
                       WHERE d.datname=current_database()"""
            )
            session_rows = cur.fetchall()
            _require(len(session_rows) == 1, "Q3 session identity is ambiguous")
            (
                system_id,
                db_oid,
                db_name,
                current_role,
                session_role,
                session_pid,
                read_only,
                isolation,
                observed_clock,
                unprivileged,
            ) = session_rows[0]
            target = scope.binding.target
            _require(
                (system_id, db_oid, db_name)
                == (target.system_identifier, target.database_oid, target.database_name)
                and current_role == session_role
                and unprivileged is True
                and type(session_pid) is int
                and isinstance(observed_clock, datetime)
                and observed_clock >= cutoff_utc,
                "Q3 session database identity differs",
            )
            expected_role = scope.binding.writer_role if phase == "activate" else scope.reader_role
            _require(
                current_role == expected_role
                and read_only == ("off" if phase == "activate" else "on")
                and (phase == "activate" or isolation == "repeatable read"),
                "Q3 authority session role or isolation differs",
            )
            if phase == "read":
                require_restricted_nav_role()
                _require(
                    type(retained.publisher_backend_pid) is int
                    and session_pid != retained.publisher_backend_pid
                    and len(getattr(db, "atomic_blocks", ())) == 1,
                    "Q3 independent reader is on the publisher session or nested UOW",
                )

            cur.execute(
                """SELECT n.writer::text,b.writer::text,b.reader::text,b.issuer::text,b.publisher::text
                   FROM research_nav.scope n JOIN research_financial.binding b ON b.policy=n.policy
                   WHERE n.policy=%s""",
                [book.digest],
            )
            binding_rows = cur.fetchall()
            _require(len(binding_rows) == 1, "Q3 ledger/F binding is missing or ambiguous")
            nav_writer, f_writer, f_reader, f_issuer, f_publisher = binding_rows[0]
            _require(
                len({nav_writer, f_writer, f_reader, f_issuer, f_publisher}) == 5
                and f_reader == scope.reader_role
                and f_publisher == scope.binding.writer_role,
                "Q3 role binding overlaps or differs from the approved scope",
            )
            if phase == "read":
                cur.execute(
                    """SELECT NOT has_table_privilege('research_financial.approval','INSERT,UPDATE,DELETE,TRUNCATE')
                              AND NOT has_table_privilege('research_financial.binding','INSERT,UPDATE,DELETE,TRUNCATE')"""
                )
                _require(cur.fetchone() == (True,), "Q3 reader has financial ledger write ACL")

            cur.execute(
                """SELECT writer::text,issuer::text,approved_at,payload,manifest,digest,
                          pg_catalog.pg_xact_status(xid::pg_catalog.xid8),
                          pg_catalog.pg_visible_in_snapshot(xid::pg_catalog.xid8,pg_catalog.pg_current_snapshot())
                   FROM ONLY research_financial.approval WHERE operation_id=%s""",
                [UUID(release.batch.operation_id)],
            )
            approval_rows = cur.fetchall()
            _require(len(approval_rows) == 1, "committed Q3 approval is missing")
            (
                ap_writer,
                ap_issuer,
                approved_at,
                ap_payload,
                ap_manifest,
                ap_digest,
                xid_status,
                xid_visible,
            ) = approval_rows[0]
            manifest_obj = _loads(ap_manifest) if type(ap_manifest) is str else None
            window = _manifest_window(manifest_obj) if manifest_obj is not None else None
            _require(
                (ap_writer, ap_issuer) == (f_writer, f_issuer)
                and xid_status == "committed"
                and xid_visible is True
                and type(ap_payload) is str
                and type(ap_manifest) is str
                and sha256(ap_payload.encode()).hexdigest() == ap_digest
                and sha256(ap_manifest.encode()).hexdigest() == release.batch.audit_hash
                and isinstance(approved_at, datetime)
                and window is not None
                and window[0] <= _utc(approved_at) <= cutoff_utc < window[1]
                and _utc(approved_at) < window[1],
                "Q3 approval hash, writer, issuer, clock or committed XID differs",
            )
            payload_obj = _loads(ap_payload) if type(ap_payload) is str else None
            dates = release.date_contract
            _require(
                payload_obj is not None
                and manifest_obj is not None
                and payload_obj.get("schema") == "research-ledger.v1"
                and payload_obj.get("policy") == book.digest
                and _batch_from_entry(payload_obj.get("entry")) == release.batch
                and manifest_obj.get("operation") == release.batch.operation_id
                and manifest_obj.get("policy") == book.digest
                and manifest_obj.get("authorization") == release.batch.authorization_hash
                and manifest_obj.get("run") == release.request.audit_observation.run_id
                and manifest_obj.get("index") == release.index_sha256
                and manifest_obj.get("matrix") == release.matrix_identity
                and manifest_obj.get("discovery") == release.discovery_manifest_sha256
                and manifest_obj.get("capacity") == release.capacity.to_dict()
                and manifest_obj.get("sources") == [item.to_dict() for item in release.evidence]
                and manifest_obj.get("daily_dates") == (dates.seal() if dates is not None else None)
                and _manifest_rows(manifest_obj, release.batch),
                "Q3 approval manifest or payload differs from the retained release",
            )

            history: _BatchTuple = (
                *retained.nav_mandate.history,
                retained.nav_mandate.pending,
                release.batch,
            )
            replay = replay_nav_ledger(book, history)
            _require(
                len(replay.rows) == 4 and replay.rows[-1].payload == ap_payload,
                "Q3 release batch is not the exact fourth committed ledger row",
            )
            verify_nav_storage(book, replay)

            if phase == "activate":
                writer_pid = cast(int, session_pid)
            else:
                self._verify_activation_published(release, cutoff_utc)
                writer_pid = cast(int, retained.publisher_backend_pid)
        return release, history, writer_pid

    @staticmethod
    def _verify_activation_published(release: ResearchFinancialRelease, cutoff: datetime) -> None:
        pointer = (
            CanonicalPublicationPointerModel._default_manager.using("default")
            .filter(
                dataset_key=release.request.dataset_key,
                publication_key=release.scope.publication_key,
            )
            .first()
        )
        publication = (
            CanonicalPublicationModel._default_manager.using("default")
            .filter(
                publication_id=UUID(release.request.candidate_publication_id),
                dataset_key=release.request.dataset_key,
                publication_key=release.scope.publication_key,
            )
            .first()
        )
        obs_scope = release.request.audit_observation.scope
        if (
            pointer is None
            or publication is None
            or publication.published_at is None
            or obs_scope is None
        ):
            raise ValueError("Q3 published pointer, header or audit scope is missing")
        audit_scope: AuditScopeRef = obs_scope
        _require(
            str(pointer.publication_id) == release.request.candidate_publication_id
            and pointer.publication_hash == release.request.candidate_publication_hash
            and pointer.activation_id == release.request.activation_id
            and pointer.updated_at <= cutoff
            and publication.state == "published"
            and publication.published_at == pointer.updated_at
            and publication.published_at <= cutoff,
            "Q3 effective pointer or published header differs from the activation",
        )
        request = release.request
        obs = request.audit_observation
        stream_id = f"data.publication:{request.dataset_key}"
        pairs = read_data_center_audit_snapshot(
            stream_id=stream_id,
            scope=audit_scope,
            using="default",
            as_of=cutoff,
        )
        expected_id = publication_audit_event_id(
            run_id=obs.run_id,
            ingested_run_id=obs.ingested_run_id,
            dataset_key=obs.dataset_key,
            publication_id=obs.publication_id,
            outcome=obs.outcome,
        )
        selected = [pair for pair in pairs if pair.event.event_id == expected_id]
        _require(
            len(selected) == 1 and publication is not None and publication.published_at is not None,
            "Q3 activation audit missing",
        )
        pair = selected[0]
        event = pair.event
        _require(
            event.stream_id == stream_id
            and event.scope == audit_scope
            and event.dataset_key == request.dataset_key
            and event.publication_id == request.candidate_publication_id
            and event.outcome is AuditOutcome.PUBLISHED
            and event.detail_schema == "data.publication.published.v1"
            and event.recorded_at == publication.published_at
            and event.occurred_at == obs.occurred_at
            and event.idempotency_key
            == f"data-publication:{obs.run_id}:{obs.ingested_run_id}:{obs.publication_id}:{obs.outcome.value}"
            and dict(event.detail)
            == {
                "publication_key": obs.publication_key,
                "publication_hash": obs.publication_hash,
                "member_count": obs.member_count,
                "coverage_requested_count": obs.coverage_requested_count,
                "coverage_eligible_count": obs.coverage_eligible_count,
                "coverage_selected_count": obs.coverage_selected_count,
            }
            and pair.outbox_payload_sha256 == event.content_hash,
            "Q3 activation audit/outbox event does not match the published release",
        )
        pair.verify_at_cutoff(as_of=cutoff)

    def verify_external_write(
        self, book: NavLedgerScope, batch: SharedBatch, item: SharedCharge
    ) -> bool:
        """Verify same-key journal/audit/outbox bytes and committed XID plus optional custody."""
        if (
            not isinstance(book, NavLedgerScope)
            or not isinstance(batch, SharedBatch)
            or not isinstance(item, SharedCharge)
            or item not in batch.charges
        ):
            return False
        if item.category == "q3":
            with connections["default"].cursor() as cur:
                cur.execute(
                    """SELECT j.payload,j.digest,a.manifest,a.payload,a.digest,
                              pg_catalog.pg_xact_status(a.xid::pg_catalog.xid8),
                              pg_catalog.pg_visible_in_snapshot(a.xid::pg_catalog.xid8,pg_catalog.pg_current_snapshot())
                       FROM research_nav.journal j
                       JOIN research_financial.approval a ON a.operation_id=j.operation_id
                       WHERE j.operation_id=%s""",
                    [UUID(batch.operation_id)],
                )
                rows = cur.fetchall()
            if len(rows) != 1:
                return False
            j_payload, j_digest, a_manifest, a_payload, a_digest, status, visible = rows[0]
            if not all(type(text) is str for text in (j_payload, a_manifest, a_payload)):
                return False
            manifest, obj = _loads(a_manifest), _loads(j_payload)
            if (
                j_payload != a_payload
                or j_digest != a_digest
                or sha256(j_payload.encode()).hexdigest() != j_digest
                or status != "committed"
                or visible is not True
                or manifest is None
                or obj is None
                or obj.get("policy") != book.digest
                or sha256(a_manifest.encode()).hexdigest() != batch.audit_hash
                or not _manifest_rows(manifest, batch)
            ):
                return False
            if self._verify_external is None:
                return True
            return self._verify_external(book, batch, item) is True
        with connections["default"].cursor() as cur:
            cur.execute(
                """SELECT j.payload,j.digest,a.digest,o.digest
                   FROM research_nav.journal j
                   JOIN research_nav.audit a
                     ON a.operation_id=j.operation_id AND a.audit_id=j.audit_id
                   JOIN research_nav.outbox o
                     ON o.audit_id=a.audit_id AND o.digest=a.digest
                   WHERE j.operation_id=%s""",
                [UUID(batch.operation_id)],
            )
            jrows = cur.fetchall()
        if len(jrows) != 1 or type(jrows[0][0]) is not str:
            return False
        j_payload, j_digest, audit_digest, outbox_digest = jrows[0]
        if (
            j_digest != audit_digest
            or j_digest != outbox_digest
            or sha256(j_payload.encode()).hexdigest() != j_digest
        ):
            return False
        obj = _loads(j_payload)
        if (
            obj is None
            or obj.get("policy") != book.digest
            or _batch_from_entry(obj.get("entry")) != batch
        ):
            return False
        if self._verify_external is None:
            return True
        return self._verify_external(book, batch, item) is True

    def charge_for(
        self, operation_id: str, *, code: str, metric: str, fact_pk: str, content_hash: str
    ) -> SharedCharge:
        """Reopen one committed F charge by exact fact key from approval and manifest."""
        _require(
            type(operation_id) is str
            and all(type(v) is str for v in (code, metric, fact_pk, content_hash)),
            "invalid Q3 charge selector",
        )
        with connections["default"].cursor() as cur:
            cur.execute(
                """SELECT a.manifest,a.payload,a.digest,j.payload,j.digest,
                          pg_catalog.pg_xact_status(a.xid::pg_catalog.xid8),
                          pg_catalog.pg_visible_in_snapshot(a.xid::pg_catalog.xid8,pg_catalog.pg_current_snapshot())
                   FROM ONLY research_financial.approval a
                   JOIN research_nav.journal j ON j.operation_id=a.operation_id
                   WHERE a.operation_id=%s""",
                [UUID(operation_id)],
            )
            rows = cur.fetchall()
        _require(len(rows) == 1, "Q3 committed approval or journal row missing")
        manifest_text, a_payload, a_digest, j_payload, j_digest, status, visible = rows[0]
        _require(
            a_payload == j_payload
            and a_digest == j_digest
            and sha256(j_payload.encode()).hexdigest() == j_digest
            and status == "committed"
            and visible is True
            and type(manifest_text) is str
            and type(j_payload) is str,
            "Q3 approval is not the committed journal receipt",
        )
        manifest = _loads(manifest_text)
        payload = _loads(j_payload)
        batch = _batch_from_entry(payload.get("entry")) if payload is not None else None
        if manifest is None or batch is None:
            raise NavExecutionError("Q3 manifest debit payload is missing")
        _require(
            manifest.get("operation") == operation_id
            and batch.operation_id == operation_id
            and len(batch.charges) == 140
            and _manifest_rows(manifest, batch),
            "Q3 manifest debit does not match the signed 140-charge journal batch",
        )
        charge = _manifest_charge_row(manifest, code, metric, fact_pk, content_hash)
        if charge is None or charge not in batch.charges:
            raise NavExecutionError("Q3 charge key is not approved")
        return charge


__all__ = [
    "ExternalWriteVerifier",
    "PinnedResearchFinancialCustody",
    "PostgresResearchFinancialAuthority",
    "ResearchFinancialRetainedCustody",
    "RetainedResearchFinancialActivation",
]
