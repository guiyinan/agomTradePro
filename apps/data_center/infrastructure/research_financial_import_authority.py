"""Production FinancialImportAuthority backed by durable custody and real DB roles.

The controller archives pinned approved mandates and real captured pins in a
protected directory outside PostgreSQL. Q3 slots are occupied once in SQLite
(synchronous=FULL, atomic transactions) and are never released after a failure.
Approvals are inserted by a separate issuer role connection/transaction; readers
and proof snapshots use separate role connections. Nothing here issues an
approval itself or modifies a publication pointer.
"""

from __future__ import annotations

import os
import pickle
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import cast
from uuid import UUID

from django.db import DatabaseError, IntegrityError, connections, transaction
from django.db.backends.postgresql.base import DatabaseWrapper

from apps.account.application.physical_account_row_observation_v2 import (
    PhysicalAccountRowProviderIdentity,
)
from apps.account.infrastructure import account_authority_generation as account
from apps.data_center.application.financial_market_date_rehearsal import (
    MarketDateRead,
    MarketNativePair,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    _require,
    _utc,
)
from apps.data_center.application.research_financial_settlement import (
    FinancialImportMandate,
    FinancialImportSettlement,
    require_unused_q3,
)
from apps.data_center.domain.financial_currency_attribution import (
    BalanceCurrencyAttributionPolicy,
)
from apps.data_center.domain.financial_market_dates import (
    MarketCalendar,
    MarketDateFact,
    MarketFiling,
)
from apps.data_center.domain.financial_scope_discovery import (
    FinancialScopeDiscoveryCandidate,
)
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY as DATASET
from apps.data_center.domain.numeric_tolerance import NumericTolerancePolicyV2

from .financial_market_date_reader import DjangoMarketDateEvidenceReader
from .financial_native_batch_inputs import NativeBatchInputs
from .financial_publication_capacity_runtime import (
    DjangoFinancialScopeCapacityBindingSource,
)
from .financial_response_artifact_config import (
    resolve_financial_response_artifact_config,
)
from .financial_response_body_store import FinancialResponseBodyStore
from .financial_retained_response import read_retained_financial_response
from .personal_research_nav_postgres_probe import (
    NavAccountFenceIdentity,
    NavPostgresObservation,
)
from .publication_policy_repository import PublicationPolicyRepository
from .research_financial_import import (
    Evidence,
    FinancialImportAuthority,
    Pair,
)

_LIVE_FIELDS = frozenset({"backend_pid", "transaction_id", "process_id"})
_TOKEN = re.compile(r"^[a-z_][a-z_0-9]{0,62}$")


@dataclass(frozen=True, slots=True)
class FinancialAuthorityRoleConnection:
    """One dedicated PostgreSQL login identity for issuer, reader, or proof reads."""

    database: str
    host: str
    port: int
    user: str
    password: str = field(repr=False, compare=False)
    readonly: bool = False

    def __post_init__(self) -> None:
        if (
            not self.database
            or not self.host
            or type(self.port) is not int
            or not 1 <= self.port <= 65535
            or _TOKEN.fullmatch(self.user) is None
            or type(self.password) is not str
            or not self.password
            or type(self.readonly) is not bool
        ):
            raise ValueError("Invalid dedicated PostgreSQL role connection config")


@dataclass(frozen=True, slots=True)
class ApprovedMandatePin:
    """External SHA-256 pin for one immutable approved mandate archive file."""

    operation_id: str
    sha256: str

    def __post_init__(self) -> None:
        _require(
            type(self.sha256) is str and re.fullmatch(r"[0-9a-f]{64}", self.sha256) is not None,
            "Approved mandate pin must carry a lowercase SHA-256 digest",
        )


@dataclass(frozen=True, slots=True)
class FinancialImportAuthoritySettings:
    """Pinned external archive, database roles, and retained evidence inputs."""

    archive_dir: Path
    index_path: Path
    mandate_pins: tuple[ApprovedMandatePin, ...]
    issuer: FinancialAuthorityRoleConnection
    reader: FinancialAuthorityRoleConnection
    reader_role: str
    discovery: FinancialScopeDiscoveryCandidate
    matrix: NumericTolerancePolicyV2
    reviewed_filings: tuple[tuple[MarketFiling, Path], ...]
    calendars: tuple[MarketCalendar, ...]
    resolution_calendars: tuple[MarketCalendar, ...] = ()
    balance_currency_policy: BalanceCurrencyAttributionPolicy | None = None
    proof_database_alias: str = "research_financial_proof_ro"

    def __post_init__(self) -> None:
        _require(
            isinstance(self.archive_dir, Path)
            and self.archive_dir.is_absolute()
            and not self.archive_dir.is_symlink()
            and isinstance(self.index_path, Path)
            and self.index_path.is_absolute()
            and type(self.mandate_pins) is tuple
            and len(self.mandate_pins) > 0
            and len({pin.operation_id for pin in self.mandate_pins}) == len(self.mandate_pins)
            and all(isinstance(pin, ApprovedMandatePin) for pin in self.mandate_pins)
            and self.reader.user == self.reader_role
            and self.issuer.user != self.reader.user
            and _TOKEN.fullmatch(self.reader_role) is not None
            and _TOKEN.fullmatch(self.proof_database_alias) is not None
            and type(self.reviewed_filings) is tuple
            and len(self.reviewed_filings) == 14
            and type(self.calendars) is tuple
            and len(self.calendars) >= 2
            and type(self.resolution_calendars) is tuple,
            "Invalid financial import authority settings",
        )


def _mandate_file(archive_dir: Path, operation_id: str) -> Path:
    _require(
        str(UUID(operation_id)) == operation_id and UUID(operation_id).int > 0,
        "Approved mandate operation_id must be a canonical non-nil UUID",
    )
    return archive_dir / f"{operation_id}.mandate"


def write_approved_financial_mandate(
    archive_dir: Path, mandate: FinancialImportMandate
) -> ApprovedMandatePin:
    """Persist an immutable approved mandate template with atomic fsync and return its pin.

    The independent controller calls this once at approval time. Repeating the
    same operation_id with different bytes is refused rather than overwritten.
    """
    if (
        not isinstance(archive_dir, Path)
        or not archive_dir.is_absolute()
        or archive_dir.is_symlink()
        or type(mandate) is not FinancialImportMandate
    ):
        raise ValueError("A protected absolute archive directory and mandate are required")
    archive_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(archive_dir, 0o700)
    except OSError:
        pass
    body = pickle.dumps(mandate, protocol=5)
    digest = sha256(body).hexdigest()
    target = _mandate_file(archive_dir, mandate.operation_id)
    if target.exists():
        existing = target.read_bytes()
        if existing != body:
            raise NavExecutionError("An approved mandate archive entry cannot be rewritten")
        return ApprovedMandatePin(mandate.operation_id, digest)
    temporary = archive_dir / f".{mandate.operation_id}.{os.getpid()}.tmp"
    with temporary.open("xb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)
    if os.name != "nt":
        dir_fd = os.open(archive_dir, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    return ApprovedMandatePin(mandate.operation_id, digest)


def _base_settings(base: Mapping[str, object]) -> dict[str, object]:
    return deepcopy(dict(base))


def _role_database(
    role: FinancialAuthorityRoleConnection, base: Mapping[str, object]
) -> DatabaseWrapper:
    cfg = _base_settings(base)
    opts = cfg.get("OPTIONS")
    base_opts = dict(cast(Mapping[str, object], opts)) if isinstance(opts, dict) else {}
    options = base_opts.get("options")
    extra = "-c default_transaction_read_only=on" if role.readonly else ""
    merged = " ".join(part for part in (options if type(options) is str else "", extra) if part)
    base_opts["options"] = merged
    for forbidden in ("assume_role", "pool", "service"):
        base_opts.pop(forbidden, None)
    cfg["OPTIONS"] = base_opts
    cfg.update(
        NAME=role.database,
        USER=role.user,
        PASSWORD=role.password,
        HOST=role.host,
        PORT=str(role.port),
        ENGINE="django.db.backends.postgresql",
        AUTOCOMMIT=True,
    )
    return DatabaseWrapper(cfg, alias="default")


def _static_equal(a: FinancialImportMandate, b: FinancialImportMandate) -> bool:
    from dataclasses import fields

    names = [f.name for f in fields(FinancialImportMandate) if f.name not in _LIVE_FIELDS]
    return all(getattr(a, name) == getattr(b, name) for name in names)


class PostgresFinancialImportAuthority(FinancialImportAuthority):
    """Real role-connection and durable-custody implementation of FinancialImportAuthority."""

    def __init__(self, settings: FinancialImportAuthoritySettings) -> None:
        """Open/create the durable protected custody store and pin aliases."""
        settings.__post_init__()
        if self._settings_conflicts(settings):
            raise ValueError("Reserved proof database alias is occupied")
        self._settings = settings
        settings.archive_dir.mkdir(parents=True, exist_ok=True)
        self._sqlite_path = settings.archive_dir / "financial-import-custody.sqlite3"
        self._generation: int | None = None
        with self._db() as conn:
            conn.executescript(_SCHEMA)
            conn.commit()
        self._ensure_proof_alias()

    @staticmethod
    def _settings_conflicts(settings: FinancialImportAuthoritySettings) -> bool:
        alias = settings.proof_database_alias
        return (
            alias in ("default", settings.issuer.database, settings.reader.database)
            and alias == "default"
        )

    @property
    def settings(self) -> FinancialImportAuthoritySettings:
        """Return the immutable authority configuration."""
        return self._settings

    def approved_mandate(self, operation_id: str) -> FinancialImportMandate:
        """Reopen the immutable pinned mandate archive template and verify its SHA-256."""
        pins = [p for p in self._settings.mandate_pins if p.operation_id == operation_id]
        _require(len(pins) == 1, "Operation is not in the pinned approved mandate set")
        target = _mandate_file(self._settings.archive_dir, operation_id)
        _require(
            target.is_file() and not target.is_symlink(), "Approved mandate archive file missing"
        )
        raw = target.read_bytes()
        _require(
            sha256(raw).hexdigest() == pins[0].sha256, "Approved mandate archive digest mismatch"
        )
        value: object = pickle.loads(raw)
        if type(value) is not FinancialImportMandate:
            raise NavExecutionError("Approved mandate archive does not contain a typed mandate")
        _require(value.operation_id == operation_id, "Approved mandate operation identity differs")
        return value

    @contextmanager
    def account_fence(self) -> Iterator[int]:
        """Read proof on a separate RR read-only connection, then lock the default fence."""
        alias = self._settings.proof_database_alias
        self._ensure_proof_alias()
        proof_conn = connections[alias]
        try:
            with transaction.atomic(using=alias):
                with proof_conn.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                scanned = account.read_account_authority_generation_proof(using=alias)
            proof = account.AccountAuthorityGenerationProof(
                using="default", generation=scanned.generation
            )
        finally:
            proof_conn.close()
        with account.caller_owned_account_authority_generation_fence(
            proof, using="default"
        ) as generation:
            self._generation = generation
            try:
                yield generation
            finally:
                self._generation = None

    def resolve(
        self, operation_id: str, identity: NavAccountFenceIdentity
    ) -> FinancialImportMandate:
        """Reopen the pinned approved mandate and bind only live session identity fields."""
        if (
            not isinstance(identity, PhysicalAccountRowProviderIdentity)
            or type(identity.generation) is not int
            or self._generation != identity.generation
        ):
            raise NavExecutionError(
                "Approved mandate resolution requires the live default Account fence identity"
            )
        account.validate_active_account_authority_physical_provider_identity(
            identity,
            using="default",
            generation=identity.generation,
        )
        template = self.approved_mandate(operation_id)
        _require(
            template.account_generation == identity.generation
            and template.reader_role == self._settings.reader_role,
            "Approved mandate generation or reader role differs from the active authority",
        )
        return replace(
            template,
            backend_pid=identity.backend_pid,
            transaction_id=identity.transaction_xid,
            process_id=os.getpid(),
        )

    def authenticate(self, m: FinancialImportMandate, obs: NavPostgresObservation) -> bool:
        """Verify pinned mandate equality, Account generation, role/session and lease window."""
        try:
            template = self.approved_mandate(m.operation_id)
        except ValueError:
            return False
        if (
            type(m) is not FinancialImportMandate
            or not _static_equal(m, template)
            or obs.account_generation != m.account_generation
            or obs.role != m.binding.writer_role
            or obs.backend_pid != m.backend_pid
            or obs.transaction_xid != m.transaction_id
            or not m.valid_from <= _utc(obs.observed_at) < m.valid_until
            or (self._generation is not None and self._generation != m.account_generation)
        ):
            return False
        with connections["default"].cursor() as cursor:
            cursor.execute(
                "SELECT generation FROM public.account_authority_generation WHERE singleton=1"
            )
            row = cursor.fetchone()
        if row is None or row[0] != m.account_generation:
            return False
        with self._db() as conn:
            competing = conn.execute(
                "SELECT count(*) FROM reservations WHERE book_digest=? AND operation_id<>? "
                "AND status IN ('reserved','confirmed')",
                [m.scope.book.digest, m.operation_id],
            ).fetchone()
        return competing is not None and competing[0] == 0

    def retained(self, m: FinancialImportMandate) -> tuple[Path, tuple[Pair, ...]]:
        """Reopen the pinned index and all 14 real retained pairs from store and RawAudit."""
        template = self.approved_mandate(m.operation_id)
        _require(_static_equal(m, template), "Retained mandate differs from approved archive")
        inputs = NativeBatchInputs.load(
            self._settings.index_path, m.index_sha256, allow_pending_import=True
        )
        store = self._body_store()
        with self._db() as conn:
            pin_rows = conn.execute(
                "SELECT ordinal,endpoint,capture_id,raw_audit_sha256 FROM capture_pins "
                "WHERE operation_id=? ORDER BY ordinal,endpoint",
                [m.operation_id],
            ).fetchall()
        _require(len(pin_rows) == 28, "Retained custody does not hold exactly 28 capture pins")
        by_key: dict[tuple[int, str], tuple[str, str]] = {}
        for pin_row in pin_rows:
            if not all(type(v) is str for v in pin_row[1:]) or type(pin_row[0]) is not int:
                raise NavExecutionError("Capture pin rows in custody store are malformed")
            by_key[(pin_row[0], cast(str, pin_row[1]))] = (
                cast(str, pin_row[2]),
                cast(str, pin_row[3]),
            )
        pairs: list[Pair] = []
        captures: set[str] = set()
        for ordinal, member in enumerate(inputs.members):
            plan = member.plan.discovery_plan
            loaded = []
            for request in (plan.main_request, plan.balance_request):
                pin = by_key.get((ordinal, request.endpoint))
                if pin is None:
                    raise NavExecutionError("Missing capture pin for an issuer endpoint")
                capture_uuid = UUID(pin[0])
                item = read_retained_financial_response(
                    request, capture_uuid, pin[1], m.capacity.provider_id, store
                )
                _require(
                    str(item.retention.audit.run_id) == str(m.run_id)
                    and item.provider_id == m.capacity.provider_id,
                    "Retained capture run or provider differs from the approved mandate",
                )
                captures.add(pin[0])
                loaded.append(item)
            pairs.append((loaded[0], loaded[1]))
        _require(
            len(captures) == 28 and len(pairs) == 14,
            "Retained pins do not cover 28 distinct originals",
        )
        return self._settings.index_path, tuple(pairs)

    def record_capture_pins(
        self,
        operation_id: str,
        run_id: UUID,
        pairs: tuple[Pair, ...],
    ) -> None:
        """Persist the exact 28 real capture/audit pins atomically without overwriting changes."""
        _require(
            type(pairs) is tuple
            and len(pairs) == 14
            and all(type(pair) is tuple and len(pair) == 2 for pair in pairs),
            "Capture pin custody requires 14 retained pairs",
        )
        _mandate_file(self._settings.archive_dir, operation_id)
        ordered: list[tuple[str, int, str, str, str]] = []
        seen: set[str] = set()
        for ordinal, pair in enumerate(pairs):
            for source in pair:
                audit = source.retention.audit
                capture_id = str(source.retention.reference.capture_id)
                _require(
                    str(audit.run_id) == str(run_id) and capture_id not in seen,
                    "Capture pins must belong to one original run with distinct captures",
                )
                seen.add(capture_id)
                ordered.append(
                    (operation_id, ordinal, source.request.endpoint, capture_id, audit.content_hash)
                )
        _require(len(ordered) == 28, "Capture pins must total 28")
        with self._db() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT ordinal,endpoint,capture_id,raw_audit_sha256 FROM capture_pins WHERE operation_id=?",
                    [operation_id],
                ).fetchall()
                if existing:
                    have = {(int(r[0]), str(r[1]), str(r[2]), str(r[3])) for r in existing}
                    want = {(r[1], r[2], r[3], r[4]) for r in ordered}
                    _require(
                        have == want, "Immutable capture pins already exist with different content"
                    )
                else:
                    conn.executemany(
                        "INSERT INTO capture_pins(operation_id,ordinal,endpoint,capture_id,raw_audit_sha256)"
                        " VALUES(?,?,?,?,?)",
                        ordered,
                    )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def evidence(
        self,
        m: FinancialImportMandate,
        pairs: Evidence,
        facts: tuple[MarketDateFact, ...],
        at: datetime,
    ) -> MarketDateRead:
        """Build a MarketDateRead from original filings/calendars and the just-written facts."""
        _require(
            type(m) is FinancialImportMandate
            and len(facts) == 140
            and self._settings.discovery.manifest_sha256 == m.discovery_manifest_sha256
            and self._settings.matrix.identity == m.matrix_identity,
            "Financial evidence inputs do not match the approved mandate",
        )
        policy = PublicationPolicyRepository().get_active(DATASET)
        if policy is None:
            raise NavExecutionError("Active financial policy is missing during evidence build")
        inputs = NativeBatchInputs.load(
            self._settings.index_path, m.index_sha256, allow_pending_import=True
        )
        reader = DjangoMarketDateEvidenceReader(
            DjangoFinancialScopeCapacityBindingSource(
                isolation_attestation_sha256=m.capacity.isolation_attestation_sha256
            ),
            index=self._settings.index_path,
            index_sha256=m.index_sha256,
            discovery_manifest_sha256=m.discovery_manifest_sha256,
            run_id=m.run_id,
            reviewed_filings=self._settings.reviewed_filings,
            balance_currency_policy=self._settings.balance_currency_policy,
        )
        return MarketDateRead(
            binding=m.capacity,
            scope=self._settings.discovery,
            active_codes=m.scope.codes,
            active_policy=policy,
            matrix=self._settings.matrix,
            run_id=m.run_id,
            as_of=_utc(at),
            filings=tuple(filing for filing, _ in self._settings.reviewed_filings),
            facts=tuple(facts),
            calendars=self._settings.calendars,
            pairs=tuple(
                MarketNativePair(member.plan, ev)
                for member, ev in zip(inputs.members, pairs, strict=True)
            ),
            reader=reader,
            resolution_calendars=self._settings.resolution_calendars,
        )

    def reserve(self, m: FinancialImportMandate, obs: NavPostgresObservation) -> bool:
        """Atomically occupy all 140 logical Q3 slots once; never release on failure."""
        try:
            template = self.approved_mandate(m.operation_id)
        except ValueError:
            return False
        if not _static_equal(m, template) or obs.backend_pid != m.backend_pid:
            return False
        scope = m.scope
        slots = [
            (scope.book.digest, code, metric)
            for code in scope.codes
            for metric in sorted(scope.metrics)
        ]
        if len(slots) != 140 or len(set(slots)) != 140:
            return False
        require_unused_q3(scope, m.history)
        mandate_hash = sha256(__import__("pickle").dumps(template, protocol=5)).hexdigest()
        reserved_at = _utc(obs.observed_at).isoformat()
        try:
            with self._db() as conn:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    other = conn.execute(
                        "SELECT operation_id FROM reservations WHERE book_digest=? AND status IN ('reserved','confirmed')",
                        [scope.book.digest],
                    ).fetchall()
                    if other:
                        conn.rollback()
                        return False
                    conn.execute(
                        "INSERT INTO reservations(operation_id,book_digest,mandate_sha256,status,reserved_at)"
                        " VALUES(?,?,?,'reserved',?)",
                        [m.operation_id, scope.book.digest, mandate_hash, reserved_at],
                    )
                    conn.executemany(
                        "INSERT INTO reservation_slots(book_digest,code,metric,operation_id) VALUES(?,?,?,?)",
                        [(*slot, m.operation_id) for slot in slots],
                    )
                    conn.commit()
                except sqlite3.IntegrityError:
                    conn.rollback()
                    return False
        except sqlite3.Error:
            return False
        return True

    def independent_reader(self) -> AbstractContextManager[None]:
        """Bind a fresh F reader-role DatabaseWrapper on default and restore on exit."""
        return self._reader_scope()

    @contextmanager
    def _reader_scope(self) -> Iterator[None]:
        base = connections["default"].settings_dict
        db = _role_database(self._settings.reader, base)
        saved = connections["default"]
        try:
            connections["default"] = db
            with db.cursor() as cursor:
                cursor.execute(
                    "SELECT current_user,session_user,current_setting('transaction_read_only')"
                )
                row = cursor.fetchone()
            _require(
                row == (self._settings.reader_role, self._settings.reader_role, "on"),
                "Independent financial reader session identity differs",
            )
            yield
        finally:
            connections["default"] = saved
            db.close()

    def confirm(
        self, m: FinancialImportMandate, settlement: FinancialImportSettlement, at: datetime
    ) -> bool:
        """Confirm durable custody only after an independent committed readback matches."""
        try:
            template = self.approved_mandate(m.operation_id)
        except ValueError:
            return False
        if type(settlement) is not FinancialImportSettlement or not _static_equal(m, template):
            return False
        last = settlement.replay.rows[-1]
        if (
            last.digest != settlement.batch_digest()
            if hasattr(settlement, "batch_digest")
            else False
        ):
            return False
        with self.independent_reader():
            with connections["default"].cursor() as cursor:
                cursor.execute(
                    """SELECT j.digest,j.payload,pg_catalog.pg_xact_status(a.xid::pg_catalog.xid8),
                              (SELECT digest FROM research_nav.journal ORDER BY seq DESC LIMIT 1)
                       FROM research_nav.journal j
                       JOIN research_financial.approval a ON a.operation_id=j.operation_id
                       WHERE j.operation_id=%s""",
                    [UUID(m.operation_id)],
                )
                rows = cursor.fetchall()
        if (
            len(rows) != 1
            or rows[0][0] != last.digest
            or rows[0][1] != last.payload
            or rows[0][2] != "committed"
            or rows[0][3] != last.digest
        ):
            return False
        confirmed_at = _utc(at).isoformat()
        try:
            with self._db() as conn:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    cur = conn.execute(
                        "UPDATE reservations SET status='confirmed',confirmed_at=? "
                        "WHERE operation_id=? AND status='reserved'",
                        [confirmed_at, m.operation_id],
                    )
                    if cur.rowcount != 1:
                        conn.rollback()
                        return False
                    conn.executemany(
                        "INSERT INTO reservation_items(book_digest,item_hash,operation_id) VALUES(?,?,?)",
                        [
                            (m.scope.book.digest, item.item_hash, m.operation_id)
                            for item in settlement.batch.charges
                        ],
                    )
                    conn.commit()
                except sqlite3.IntegrityError:
                    conn.rollback()
                    return False
        except sqlite3.Error:
            return False
        return True

    def release(
        self,
        m: FinancialImportMandate,
        obs: NavPostgresObservation,
        settlement: FinancialImportSettlement,
    ) -> bool:
        """Insert the exact settlement approval via a separate issuer DB role connection."""
        if (
            type(settlement) is not FinancialImportSettlement
            or settlement.batch.operation_id != m.operation_id
            or len(settlement.batch.charges) != 140
            or not m.valid_from <= _utc(obs.observed_at) < m.valid_until
            or m.backend_pid != _writer_pid_from_obs(obs)
        ):
            return False
        last = settlement.replay.rows[-1]
        db = _role_database(self._settings.issuer, connections["default"].settings_dict)
        try:
            try:
                with db.cursor() as cursor:
                    cursor.execute(
                        """INSERT INTO research_financial.approval
                           (operation_id,writer,backend_pid,xid,payload,digest,manifest)
                           VALUES(%s,%s,%s,%s,%s,%s,%s)""",
                        (
                            UUID(m.operation_id),
                            m.binding.writer_role,
                            m.backend_pid,
                            m.transaction_id,
                            last.payload,
                            last.digest,
                            settlement.manifest,
                        ),
                    )
            except IntegrityError:
                pass
            with db.cursor() as cursor:
                cursor.execute(
                    """SELECT writer::text,issuer::text,backend_pid,xid,payload,digest,manifest,approved_at
                       FROM research_financial.approval WHERE operation_id=%s""",
                    [UUID(m.operation_id)],
                )
                row = cursor.fetchone()
        except DatabaseError:
            return False
        finally:
            db.close()
        if row is None:
            return False
        approved_at = row[7]
        return (
            tuple(row[:-1])
            == (
                m.binding.writer_role,
                self._settings.issuer.user,
                m.backend_pid,
                m.transaction_id,
                last.payload,
                last.digest,
                settlement.manifest,
            )
            and isinstance(approved_at, datetime)
            and m.valid_from <= _utc(approved_at) < m.valid_until
        )

    def _body_store(self) -> FinancialResponseBodyStore:
        config = resolve_financial_response_artifact_config(environment="isolated")
        if config is None:
            raise NavExecutionError("Isolated financial response store is not configured")
        return FinancialResponseBodyStore(
            config.root,
            encryption_key=config.encryption_key,
            encryption_key_ref=config.encryption_key_ref,
            encryption_key_version=config.encryption_key_version,
            max_body_bytes=config.max_body_bytes,
        )

    def _ensure_proof_alias(self) -> None:
        alias = self._settings.proof_database_alias
        if alias in connections.databases:
            return
        base = connections["default"].settings_dict
        cfg = _base_settings(base)
        opts = cfg.get("OPTIONS")
        base_opts = dict(cast(Mapping[str, object], opts)) if isinstance(opts, dict) else {}
        prior = base_opts.get("options")
        base_opts["options"] = (
            (prior if type(prior) is str else "") + " -c default_transaction_read_only=on"
        ).strip()
        cfg["OPTIONS"] = base_opts
        connections.databases[alias] = cfg

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._sqlite_path), isolation_level=None, timeout=30)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn


def _writer_pid_from_obs(obs: NavPostgresObservation) -> int:
    return obs.backend_pid if type(obs.backend_pid) is int else -1


_SCHEMA = """
CREATE TABLE IF NOT EXISTS reservations (
    operation_id TEXT PRIMARY KEY,
    book_digest TEXT NOT NULL,
    mandate_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('reserved', 'confirmed')),
    reserved_at TEXT NOT NULL,
    confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS reservation_slots (
    book_digest TEXT NOT NULL,
    code TEXT NOT NULL,
    metric TEXT NOT NULL,
    operation_id TEXT NOT NULL REFERENCES reservations(operation_id),
    PRIMARY KEY (book_digest, code, metric)
);
CREATE TABLE IF NOT EXISTS reservation_items (
    book_digest TEXT NOT NULL,
    item_hash TEXT NOT NULL,
    operation_id TEXT NOT NULL REFERENCES reservations(operation_id),
    PRIMARY KEY (book_digest, item_hash)
);
CREATE TABLE IF NOT EXISTS capture_pins (
    operation_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    endpoint TEXT NOT NULL,
    capture_id TEXT NOT NULL,
    raw_audit_sha256 TEXT NOT NULL,
    PRIMARY KEY (operation_id, ordinal, endpoint)
);
"""


__all__ = [
    "ApprovedMandatePin",
    "FinancialAuthorityRoleConnection",
    "FinancialImportAuthoritySettings",
    "PostgresFinancialImportAuthority",
    "write_approved_financial_mandate",
]
