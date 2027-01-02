"""Unit tests for production FinancialImportAuthority, custody and pipeline order."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from apps.data_center import research_financial_import_composition as pipe
from apps.data_center.application.financial_e1_discovery_runner import (
    FinancialNativeCapturePair,
)
from apps.data_center.application.personal_research_financial import ResearchFinancialScope
from apps.data_center.application.personal_research_nav_execution import (
    nav_database_binding_hash,
)
from apps.data_center.application.personal_research_nav_ledger import SharedCharge
from apps.data_center.application.research_financial_settlement import (
    FinancialImportMandate,
    FinancialImportSettlement,
)
from apps.data_center.infrastructure import research_financial_import_authority as mod
from apps.data_center.infrastructure.personal_research_nav_postgres_probe import (
    NavPostgresObservation,
)
from apps.data_center.infrastructure.personal_research_nav_writer import NavMandate
from apps.data_center.infrastructure.research_financial_authority import (
    RetainedResearchFinancialActivation,
)
from apps.data_center.infrastructure.research_financial_custody import (
    ProtectedResearchFinancialCustody,
)
from apps.data_center.infrastructure.research_financial_import_authority import (
    FinancialAuthorityRoleConnection,
    FinancialImportAuthoritySettings,
    PostgresFinancialImportAuthority,
    write_approved_financial_mandate,
)
from tests.unit.data_center.test_personal_research_nav_ledger import batch, change
from tests.unit.data_center.test_research_financial_authority import _release_bundle
from tests.unit.data_center.test_research_financial_publication import (
    financial_scope_and_read,
)


def _mandate_fixture(operation_id: str | None = None) -> tuple[FinancialImportMandate, object]:
    scope0, read = financial_scope_and_read(continuous=True)
    pub_b = replace(scope0.binding, writer_role="f_publisher_role")
    pub_b = replace(pub_b, binding_hash=nav_database_binding_hash(pub_b))
    scope = ResearchFinancialScope(
        scope0.book, pub_b, "f_reader_role", scope0.period_end, scope0.metrics
    )
    import_b = replace(scope0.binding, writer_role="f_import_writer")
    import_b = replace(import_b, binding_hash=nav_database_binding_hash(import_b))
    now = datetime.now(UTC)
    m = FinancialImportMandate(
        scope=scope,
        binding=import_b,
        issuer_role="f_issuer_role",
        history=(),
        operation_id=operation_id or str(uuid4()),
        receipt_id="rcpt-" + str(uuid4()),
        audit_id="aud-" + str(uuid4()),
        authorization_hash="a" * 64,
        account_generation=5,
        backend_pid=1111,
        transaction_id="12345",
        process_id=999,
        valid_from=now - timedelta(hours=1),
        valid_until=now + timedelta(hours=2),
        run_id=read.run_id,
        capacity=read.binding,
        index_sha256="c" * 64,
        discovery_manifest_sha256=read.scope.manifest_sha256,
        matrix_identity=read.matrix.identity,
        date_rule_sha256=None,
    )
    return m, read


def _settings(
    tmp_path: Path,
    m: FinancialImportMandate,
    read,
    pins=(),
) -> FinancialImportAuthoritySettings:
    pin = write_approved_financial_mandate(tmp_path, m)
    index_file = tmp_path / "index.json"
    if not index_file.exists():
        index_file.write_text("{}", encoding="utf8")
    paths = tuple(tmp_path / f"listing-{i}.json" for i in range(14))
    reviewed = tuple((f, paths[i]) for i, f in enumerate(read.filings))
    return FinancialImportAuthoritySettings(
        archive_dir=tmp_path,
        index_path=index_file.resolve(),
        mandate_pins=(pin, *pins),
        issuer=FinancialAuthorityRoleConnection("db", "127.0.0.1", 51052, "f_issuer_role", "pw-i"),
        reader=FinancialAuthorityRoleConnection(
            "db", "127.0.0.1", 51052, "f_reader_role", "pw-r", True
        ),
        reader_role="f_reader_role",
        discovery=read.scope,
        matrix=read.matrix,
        reviewed_filings=reviewed,
        calendars=read.calendars,
        resolution_calendars=(),
    )


def _obs(m: FinancialImportMandate) -> NavPostgresObservation:
    return NavPostgresObservation(
        system_identifier="1",
        database_oid=1,
        database_name="db",
        role=m.binding.writer_role,
        backend_pid=m.backend_pid,
        transaction_xid=m.transaction_id,
        account_generation=m.account_generation,
        observed_at=datetime.now(UTC),
        wrapper_token=object(),
        dbapi_token=object(),
    )


def _fake_settlement(m: FinancialImportMandate) -> FinancialImportSettlement:
    charges = tuple(
        SharedCharge("q3", f"{i+5000:064x}", m.scope.book.q3_period, m.scope.book.q3_unit)
        for i in range(140)
    )
    b = replace(
        batch("q3", 140),
        operation_id=m.operation_id,
        receipt_id=m.receipt_id,
        audit_id=m.audit_id,
        authorization_hash=m.authorization_hash,
        audit_hash="b" * 64,
        charges=charges,
    )
    replay = SimpleNamespace(rows=(SimpleNamespace(payload='{"x":1}', digest="d" * 64),))
    return FinancialImportSettlement((), (), "manifest", b, replay, None)


def test_reserve_survives_restart_conflict_and_cross_process(tmp_path: Path, monkeypatch):
    m, read = _mandate_fixture()
    m2, _ = _mandate_fixture()
    pin2 = write_approved_financial_mandate(tmp_path, m2)
    base_settings = _settings(tmp_path, m, read)
    settings = replace(base_settings, mandate_pins=(*base_settings.mandate_pins, pin2))
    authority = PostgresFinancialImportAuthority(settings)
    assert authority.reserve(m, _obs(m)) is True

    restarted = PostgresFinancialImportAuthority(settings)
    assert restarted.reserve(m2, _obs(m2)) is False
    assert restarted.reserve(m, _obs(m)) is False

    with monkeypatch.context() as mp:
        fake_db = MagicMock()
        fake_db.cursor.return_value.__enter__.return_value.fetchall.return_value = []
        mp.setattr(restarted, "independent_reader", lambda: nullcontext())
        mp.setattr(mod, "connections", {"default": fake_db})
        assert restarted.confirm(m, _fake_settlement(m), datetime.now(UTC)) is False

    after = PostgresFinancialImportAuthority(settings)
    assert after.reserve(m2, _obs(m2)) is False
    sqlite_path = tmp_path / "financial-import-custody.sqlite3"
    code = (
        "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]);"
        "print(c.execute('SELECT status FROM reservations WHERE operation_id=?',(sys.argv[2],)).fetchone()[0])"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(sqlite_path), m.operation_id],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()
    assert out == "reserved"
    assert (
        m.operation_id
        in sqlite3.connect(sqlite_path).execute("SELECT operation_id FROM reservations").fetchone()
    )


def test_approved_mandate_archive_immutable_and_tamper_evident(tmp_path: Path):
    m, read = _mandate_fixture()
    settings = _settings(tmp_path, m, read)
    authority = PostgresFinancialImportAuthority(settings)
    assert authority.approved_mandate(m.operation_id).operation_id == m.operation_id
    m_alt = replace(m, receipt_id="different")
    with pytest.raises(ValueError):
        write_approved_financial_mandate(tmp_path, m_alt)
    target = tmp_path / f"{m.operation_id}.mandate"
    target.write_bytes(target.read_bytes() + b"tamper")
    with pytest.raises(ValueError):
        authority.approved_mandate(m.operation_id)
    assert settings.issuer.user == "f_issuer_role"


def test_release_inserts_exact_approval_and_reopens_matching_row(tmp_path: Path, monkeypatch):
    m, read = _mandate_fixture()
    settings = _settings(tmp_path, m, read)
    authority = PostgresFinancialImportAuthority(settings)
    s = _fake_settlement(m)
    last_row = s.replay.rows[-1]
    cur = MagicMock()
    approved_at = datetime.now(UTC)
    cur.fetchone.return_value = (
        m.binding.writer_role,
        "f_issuer_role",
        m.backend_pid,
        m.transaction_id,
        last_row.payload,
        last_row.digest,
        s.manifest,
        approved_at,
    )
    fake_db = MagicMock()
    fake_db.cursor.return_value.__enter__.return_value = cur
    monkeypatch.setattr(mod, "_role_database", lambda role, base: fake_db)
    monkeypatch.setattr(
        mod, "connections", {"default": SimpleNamespace(settings_dict={"OPTIONS": {}})}
    )
    assert authority.release(m, _obs(m), s) is True
    assert cur.execute.call_count == 2
    assert cur.execute.call_args_list[0].args[1][3] == m.transaction_id
    assert cur.execute.call_args_list[0].args[1][2] == m.backend_pid

    cur.fetchone.return_value = tuple(
        "bad" if i == 4 else v for i, v in enumerate(cur.fetchone.return_value)
    )
    assert authority.release(m, _obs(m), s) is False


def test_protected_file_custody_pin_and_tamper_protection(tmp_path: Path):
    _, _, release, _, _, nav_mandate, _ = _release_bundle()
    pending = replace(change(3), scope=SimpleNamespace(nav_date=release.batch.day))
    nav_m = NavMandate(
        book=release.scope.book,
        binding=release.scope.binding,
        history=(batch("quote", 24), batch("daily_bar", 24)),
        pending=pending,
        reader_role="nav_reader",
    )
    record = RetainedResearchFinancialActivation(
        release=release, nav_mandate=nav_m, publisher_backend_pid=4242
    )
    aid = release.request.activation_id
    tmp_dir = tmp_path / "custody"
    import pickle
    from hashlib import sha256

    pin = sha256(pickle.dumps(record, protocol=5)).hexdigest()
    custody = ProtectedResearchFinancialCustody(tmp_dir, {aid: pin})
    assert custody.save(record) == pin
    fresh = ProtectedResearchFinancialCustody(tmp_dir, {aid: pin})
    assert fresh.reopen(aid) == record
    assert fresh.reopen("other") is None
    bad_pin = ProtectedResearchFinancialCustody(tmp_dir, {aid: "0" * 64})
    assert bad_pin.reopen(aid) is None
    with pytest.raises(ValueError):
        custody.save(replace(record, publisher_backend_pid=9999))


def test_pipeline_strict_order_and_hold_on_capture_failure(tmp_path: Path, monkeypatch):
    m, read = _mandate_fixture()
    settings = _settings(tmp_path, m, read)
    authority = PostgresFinancialImportAuthority(settings)
    monkeypatch.setattr(authority, "approved_mandate", lambda op: m)
    events: list[str] = []

    monkeypatch.setattr(
        pipe,
        "claim_research_financial",
        lambda **kw: (events.append("claim"), SimpleNamespace(run_id=str(m.run_id)))[1],
    )
    monkeypatch.setattr(pipe, "forecast_research_financial", lambda **kw: events.append("forecast"))
    monkeypatch.setattr(
        pipe, "ingest_research_financial", lambda **kw: events.append("ingest") or "settled"
    )
    monkeypatch.setattr(
        pipe,
        "preflight_django_financial_e1_actor_simulated_account",
        lambda **kw: SimpleNamespace(assert_current=lambda: None),
    )
    fake_members = tuple(
        SimpleNamespace(
            item=SimpleNamespace(asset_code=f"{i:06d}.SZ"),
            plan=SimpleNamespace(
                simulated_account_id=7,
                discovery_plan=SimpleNamespace(qualification_identities=("q",)),
            ),
        )
        for i in range(14)
    )
    fake_inputs = SimpleNamespace(operator="actor", members=fake_members)
    monkeypatch.setattr(pipe.NativeBatchInputs, "load", staticmethod(lambda *a, **k: fake_inputs))
    monkeypatch.setattr(
        pipe,
        "SyncRunRepository",
        lambda: SimpleNamespace(get=lambda _id: SimpleNamespace(run_id=str(m.run_id))),
    )

    def make_op(plan, **kw):
        def cap(p, run=None, item=None):
            events.append(f"capture:{item.asset_code}")

            def mk(ep):
                return SimpleNamespace(
                    observed_attempts=1,
                    request=SimpleNamespace(endpoint=ep),
                    retention=SimpleNamespace(
                        audit=SimpleNamespace(run_id=str(m.run_id), content_hash="a" * 64),
                        reference=SimpleNamespace(capture_id=uuid4()),
                    ),
                )

            return FinancialNativeCapturePair(mk("main"), mk("balance"), ())

        return SimpleNamespace(collector=SimpleNamespace(capture_capacity_pair=cap))

    monkeypatch.setattr(pipe, "build_django_financial_native_operation", make_op)
    monkeypatch.setattr(pipe, "native_official_expectation", lambda _p: SimpleNamespace())
    original = authority.record_capture_pins
    monkeypatch.setattr(
        authority,
        "record_capture_pins",
        lambda op, rid, pairs: (events.append("pins"), original(op, rid, pairs))[0],
    )
    scope_events = []

    @contextmanager
    def capture_scope():
        scope_events.append("enter")
        yield
        scope_events.append("exit")

    result = pipe.execute_research_financial_import_pipeline(
        operation_id=m.operation_id,
        authority=authority,
        capture_fence=lambda **kw: None,
        capture_scope=capture_scope(),
    )
    assert result == "settled"
    assert events[0] == "claim" and events[-2:] == ["forecast", "ingest"]
    assert "pins" in events and events.index("pins") < events.index("forecast")
    assert sum(1 for e in events if e.startswith("capture:")) == 14
    assert scope_events == ["enter", "exit"]

    events.clear()
    monkeypatch.setattr(
        pipe,
        "claim_research_financial",
        lambda **kw: (events.append("claim"), SimpleNamespace(run_id=str(m.run_id)))[1],
    )
    monkeypatch.setattr(
        pipe,
        "build_django_financial_native_operation",
        lambda *a, **k: SimpleNamespace(
            collector=SimpleNamespace(capture_capacity_pair=lambda *a, **k: SimpleNamespace())
        ),
    )
    with pytest.raises(ValueError):
        pipe.execute_research_financial_import_pipeline(
            operation_id=m.operation_id, authority=authority, capture_fence=lambda **kw: None
        )
    assert events == ["claim"]
