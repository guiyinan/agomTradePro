"""Unit checks for the PostgreSQL Q3 authority adapter without a database."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from apps.data_center.application.personal_research_financial import (
    ResearchFinancialRelease,
    prepare_research_financial_candidate,
    review_research_dates,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    _json_value,
    _nav_wire_fields,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavLedgerRow,
    SharedCharge,
)
from apps.data_center.application.publication_activation import PublicationActivationRequest
from apps.data_center.infrastructure import research_financial_authority as mod
from apps.data_center.infrastructure.personal_research_nav_writer import NavMandate
from core.integration.data_center_audit import AuditScopeRef
from tests.unit.data_center.test_personal_research_nav_execution import identifier
from tests.unit.data_center.test_personal_research_nav_ledger import batch, change
from tests.unit.data_center.test_research_financial_publication import (
    _publication_observation,
    financial_scope_and_read,
)


def _json(value: object) -> str:
    return json.dumps(
        value,
        default=_json_value,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _payload(book_digest: str, b: Any) -> str:
    return _json(
        {
            "schema": "research-ledger.v1",
            "policy": book_digest,
            "sequence": 4,
            "previous": "0" * 64,
            "entry": asdict(b, dict_factory=_nav_wire_fields),
        }
    )


def _release_bundle():
    scope, read = financial_scope_and_read(continuous=True)
    index = "c" * 64
    dates = review_research_dates(scope, read, index)
    target = prepare_research_financial_candidate(
        scope, read, date_contract=dates, index_sha256=index
    )
    pairs = tuple(pair.evidence for pair in read.pairs)
    observation = replace(
        _publication_observation(target.publication, read),
        raw_audit_id=pairs[0].main.raw_audit_id,
        scope=AuditScopeRef(scope.book.tenant_id, scope.book.owner_id),
    )
    request = PublicationActivationRequest(
        target.publication.dataset_key,
        scope.publication_key,
        target.publication.publication_id,
        target.publication.publication_hash,
        "q3-authority-activation",
        observation,
    )
    cutoff = read.as_of
    raw_batch = replace(batch("q3", 140), day=change(3).scope.nav_date)
    manifest = {
        "operation": raw_batch.operation_id,
        "policy": scope.book.digest,
        "start": (cutoff - timedelta(hours=2)).isoformat(),
        "until": (cutoff + timedelta(hours=2)).isoformat(),
        "at": (cutoff - timedelta(minutes=30)).isoformat(),
        "generation": 7,
        "authorization": raw_batch.authorization_hash,
        "run": request.audit_observation.run_id,
        "index": index,
        "matrix": read.matrix.identity,
        "discovery": read.scope.manifest_sha256,
        "capacity": read.binding.to_dict(),
        "daily_dates": dates.seal(),
        "sources": [item.to_dict() for item in pairs],
        "rows": [
            {
                "code": scope.codes[i // 10],
                "metric": sorted(scope.metrics)[i % 10],
                "fact_pk": str(1000 + i),
                "content_hash": f"{i:064x}",
                "raw_audit_id": "11",
                "charge": asdict(c),
            }
            for i, c in enumerate(raw_batch.charges)
        ],
    }
    manifest_text = _json(manifest)
    release_batch = replace(
        raw_batch,
        audit_hash=sha256(manifest_text.encode()).hexdigest(),
    )
    release = ResearchFinancialRelease(
        scope,
        request,
        release_batch,
        read.binding,
        read.matrix.identity,
        read.scope.manifest_sha256,
        index,
        pairs,
        dates,
    )
    payload_text = _payload(scope.book.digest, release_batch)
    assert payload_text == _json(
        {
            **json.loads(payload_text),
            "entry": asdict(release_batch, dict_factory=_nav_wire_fields),
        }
    )
    nav = change(3)
    q_batch = replace(
        batch("quote", 24),
        operation_id=identifier(601),
        receipt_id="q-receipt",
        audit_id="q-audit",
    )
    t_batch = replace(
        batch("daily_bar", 24),
        operation_id=identifier(602),
        receipt_id="t-receipt",
        audit_id="t-audit",
    )
    nav_mandate = NavMandate(
        book=scope.book,
        binding=scope.binding,
        history=(q_batch, t_batch),
        pending=nav,
        reader_role="nav_reader_role",
    )
    return scope, read, release, manifest_text, payload_text, nav_mandate, cutoff


def _setup(monkeypatch: pytest.MonkeyPatch, *, phase: str = "read"):
    scope, read, release, manifest_text, payload_text, nav_mandate, cutoff = _release_bundle()
    target = scope.binding.target
    nav_writer = "nav_writer_role"
    f_writer, f_issuer = "f_import_writer", "f_import_issuer"
    f_reader, f_pub = scope.reader_role, scope.binding.writer_role
    session_pid = 4321 if phase == "activate" else 9999
    retained_pid = 4321
    role = f_pub if phase == "activate" else f_reader
    ro = "off" if phase == "activate" else "on"
    isolation = "read committed" if phase == "activate" else "repeatable read"
    session_row = (
        target.system_identifier,
        target.database_oid,
        target.database_name,
        role,
        role,
        session_pid,
        ro,
        isolation,
        cutoff + timedelta(seconds=1),
        True,
    )
    binding_row = (nav_writer, f_writer, f_reader, f_issuer, f_pub)
    approved_at = cutoff - timedelta(minutes=10)
    ap_digest = sha256(payload_text.encode()).hexdigest()
    approval_row = (
        f_writer,
        f_issuer,
        approved_at,
        payload_text,
        manifest_text,
        ap_digest,
        "committed",
        True,
    )
    cursor = MagicMock()
    cursor.fetchall.side_effect = [
        [session_row],
        [binding_row],
        [approval_row],
    ]
    cursor.fetchone.return_value = (True,)
    db = MagicMock(vendor="postgresql", alias="default")
    db.in_atomic_block = True
    db.get_autocommit.return_value = False
    db.atomic_blocks = [object()]
    db.cursor.return_value.__enter__.return_value = cursor

    monkeypatch.setattr(mod, "connections", {"default": db})
    monkeypatch.setattr(mod, "require_restricted_nav_role", MagicMock())
    verify_storage = MagicMock()
    monkeypatch.setattr(mod, "verify_nav_storage", verify_storage)
    replay = SimpleNamespace(
        rows=tuple(
            NavLedgerRow(i + 1, "op", "r", "a", "", payload_text if i == 3 else "p", "d")
            for i in range(4)
        )
    )
    monkeypatch.setattr(mod, "replay_nav_ledger", MagicMock(return_value=replay))
    monkeypatch.setattr(mod.transaction, "atomic", lambda **kwargs: nullcontext())

    published_at = cutoff - timedelta(minutes=1)
    pointer_obj = SimpleNamespace(
        publication_id=release.request.candidate_publication_id,
        publication_hash=release.request.candidate_publication_hash,
        activation_id=release.request.activation_id,
        updated_at=published_at,
    )
    pub_obj = SimpleNamespace(
        state="published",
        published_at=published_at,
    )

    def model_mgr(obj):
        mgr = MagicMock()
        mgr.using.return_value = mgr
        mgr.filter.return_value = mgr
        mgr.first.return_value = obj
        return mgr

    monkeypatch.setattr(
        mod,
        "CanonicalPublicationPointerModel",
        SimpleNamespace(_default_manager=model_mgr(pointer_obj)),
    )
    monkeypatch.setattr(
        mod, "CanonicalPublicationModel", SimpleNamespace(_default_manager=model_mgr(pub_obj))
    )
    obs = release.request.audit_observation
    event_id = mod.publication_audit_event_id(
        run_id=obs.run_id,
        ingested_run_id=obs.ingested_run_id,
        dataset_key=obs.dataset_key,
        publication_id=obs.publication_id,
        outcome=obs.outcome,
    )
    pair = SimpleNamespace(
        event=SimpleNamespace(
            event_id=event_id,
            stream_id=f"data.publication:{release.request.dataset_key}",
            scope=obs.scope,
            dataset_key=release.request.dataset_key,
            publication_id=release.request.candidate_publication_id,
            outcome=mod.AuditOutcome.PUBLISHED,
            detail_schema="data.publication.published.v1",
            recorded_at=published_at,
            occurred_at=obs.occurred_at,
            idempotency_key=(
                f"data-publication:{obs.run_id}:{obs.ingested_run_id}:"
                f"{obs.publication_id}:{obs.outcome.value}"
            ),
            detail={
                "publication_key": obs.publication_key,
                "publication_hash": obs.publication_hash,
                "member_count": obs.member_count,
                "coverage_requested_count": obs.coverage_requested_count,
                "coverage_eligible_count": obs.coverage_eligible_count,
                "coverage_selected_count": obs.coverage_selected_count,
            },
            content_hash="e" * 64,
        ),
        outbox_payload_sha256="e" * 64,
        verify_at_cutoff=MagicMock(),
    )
    monkeypatch.setattr(mod, "read_data_center_audit_snapshot", MagicMock(return_value=(pair,)))

    retained = mod.RetainedResearchFinancialActivation(
        release=release,
        nav_mandate=nav_mandate,
        publisher_backend_pid=retained_pid if phase == "read" else None,
    )
    authority = mod.PostgresResearchFinancialAuthority(mod.PinnedResearchFinancialCustody(retained))
    return SimpleNamespace(
        scope=scope,
        release=release,
        authority=authority,
        retained=retained,
        nav_mandate=nav_mandate,
        db=db,
        cursor=cursor,
        verify_storage=verify_storage,
        cutoff=cutoff,
        payload_text=payload_text,
        manifest_text=manifest_text,
        session_row=session_row,
        binding_row=binding_row,
        approval_row=approval_row,
        pair=pair,
        pointer_obj=pointer_obj,
        pub_obj=pub_obj,
    )


def test_read_phase_returns_exact_four_history_and_retained_publisher_pid(monkeypatch):
    s = _setup(monkeypatch, phase="read")
    approved, history, pid = s.authority.reopen(
        s.release.request.activation_id,
        phase="read",
        at=s.cutoff + timedelta(seconds=2),
        cutoff=s.cutoff,
    )
    assert approved == s.release
    assert history == (*s.nav_mandate.history, s.nav_mandate.pending, s.release.batch)
    assert pid == 4321 and pid != s.session_row[5]
    s.verify_storage.assert_called_once()
    assert mod.PinnedResearchFinancialCustody(s.retained).reopen("other") is None


def test_activate_phase_runs_inside_publisher_transaction_without_pointer(monkeypatch):
    s = _setup(monkeypatch, phase="activate")
    approved, history, pid = s.authority.reopen(
        s.release.request.activation_id,
        phase="activate",
        at=s.cutoff + timedelta(seconds=1),
        cutoff=s.cutoff,
    )
    assert approved == s.release and len(history) == 4 and pid == 4321
    s.cursor.execute.assert_called()
    mod.read_data_center_audit_snapshot.assert_not_called()


@pytest.mark.parametrize(
    "mutation",
    [
        "wrong_role",
        "write_on",
        "bad_isolation",
        "nested_uow",
        "same_pid",
        "uncommitted_xid",
        "tampered_manifest",
        "wrong_pointer",
        "missing_audit",
    ],
)
def test_read_phase_fails_closed_on_identity_xid_manifest_or_pointer_drift(monkeypatch, mutation):
    s = _setup(monkeypatch, phase="read")
    db = s.db
    if mutation == "wrong_role":
        row = list(s.session_row)
        row[3] = "other_login"
        db.cursor.return_value.__enter__.return_value.fetchall.side_effect = [
            [tuple(row)],
            [s.binding_row],
            [s.approval_row],
        ]
    elif mutation == "write_on":
        row = list(s.session_row)
        row[6] = "off"
        db.cursor.return_value.__enter__.return_value.fetchall.side_effect = [
            [tuple(row)],
            [s.binding_row],
            [s.approval_row],
        ]
    elif mutation == "bad_isolation":
        row = list(s.session_row)
        row[7] = "read committed"
        db.cursor.return_value.__enter__.return_value.fetchall.side_effect = [
            [tuple(row)],
            [s.binding_row],
            [s.approval_row],
        ]
    elif mutation == "nested_uow":
        db.atomic_blocks = [object(), object()]
    elif mutation == "same_pid":
        object.__setattr__(
            s.authority._custody,
            "retained",
            replace(s.retained, publisher_backend_pid=s.session_row[5]),
        )
    elif mutation == "uncommitted_xid":
        row = list(s.approval_row)
        row[6] = "in progress"
        db.cursor.return_value.__enter__.return_value.fetchall.side_effect = [
            [s.session_row],
            [s.binding_row],
            [tuple(row)],
        ]
    elif mutation == "tampered_manifest":
        row = list(s.approval_row)
        bad_manifest = s.manifest_text.replace(s.release.batch.authorization_hash, "f" * 64)
        row[4] = bad_manifest
        row[5] = sha256(s.payload_text.encode()).hexdigest()
        db.cursor.return_value.__enter__.return_value.fetchall.side_effect = [
            [s.session_row],
            [s.binding_row],
            [tuple(row)],
        ]
    elif mutation == "wrong_pointer":
        s.pointer_obj.activation_id = "different-activation"
    else:
        mod.read_data_center_audit_snapshot.return_value = ()
    with pytest.raises((NavExecutionError, ValueError)):
        s.authority.reopen(
            s.release.request.activation_id,
            phase="read",
            at=s.cutoff + timedelta(seconds=2),
            cutoff=s.cutoff,
        )


def test_autocommit_read_opens_repeatable_read_read_only(monkeypatch):
    s = _setup(monkeypatch, phase="read")
    s.db.in_atomic_block = False
    s.db.atomic_blocks = []
    s.db.get_autocommit.return_value = True

    def atomic_cm(**kwargs):
        s.db.in_atomic_block = True
        s.db.atomic_blocks = [object()]
        return nullcontext()

    monkeypatch.setattr(mod.transaction, "atomic", atomic_cm)
    authority = s.authority
    approved, _, _ = authority.reopen(
        s.release.request.activation_id,
        phase="read",
        at=s.cutoff + timedelta(seconds=1),
        cutoff=s.cutoff,
    )
    assert approved == s.release
    assert any(
        "REPEATABLE READ, READ ONLY" in str(c.args[0]) for c in s.cursor.execute.call_args_list
    )


def test_charge_for_and_verify_external_write(monkeypatch):
    s = _setup(monkeypatch, phase="read")
    b = s.release.batch
    j_digest = sha256(s.payload_text.encode()).hexdigest()
    full_row = (
        s.manifest_text,
        s.payload_text,
        j_digest,
        s.payload_text,
        j_digest,
        "committed",
        True,
    )
    cursor = MagicMock()
    cursor.fetchall.return_value = [full_row]
    s.db.cursor.return_value.__enter__.return_value = cursor
    first = b.charges[7]
    row_manifest = json.loads(s.manifest_text)["rows"][7]
    got = s.authority.charge_for(
        b.operation_id,
        code=row_manifest["code"],
        metric=row_manifest["metric"],
        fact_pk=row_manifest["fact_pk"],
        content_hash=row_manifest["content_hash"],
    )
    assert got == first
    with pytest.raises((NavExecutionError, ValueError)):
        s.authority.charge_for(
            b.operation_id,
            code=row_manifest["code"],
            metric=row_manifest["metric"],
            fact_pk="999999",
            content_hash=row_manifest["content_hash"],
        )

    f_row = (
        s.payload_text,
        j_digest,
        s.manifest_text,
        s.payload_text,
        j_digest,
        "committed",
        True,
    )
    cursor.fetchall.return_value = [f_row]
    assert s.authority.verify_external_write(s.scope.book, b, first) is True
    cursor.fetchall.return_value = [
        (s.payload_text, j_digest, s.manifest_text, s.payload_text, j_digest, "committed", False)
    ]
    assert s.authority.verify_external_write(s.scope.book, b, first) is False

    q_batch = s.nav_mandate.history[0]
    q_item = q_batch.charges[0]
    q_payload = _payload(s.scope.book.digest, q_batch)
    q_digest = sha256(q_payload.encode()).hexdigest()
    cursor.fetchall.return_value = [(q_payload, q_digest, q_digest, q_digest)]
    assert s.authority.verify_external_write(s.scope.book, q_batch, q_item) is True
    cursor.fetchall.return_value = [(q_payload, q_digest, q_digest, "0" * 64)]
    assert s.authority.verify_external_write(s.scope.book, q_batch, q_item) is False
    cursor.fetchall.return_value = []
    assert s.authority.verify_external_write(s.scope.book, q_batch, q_item) is False
    cursor.fetchall.return_value = [(q_payload, q_digest, q_digest, q_digest)]
    checked = []
    ext_auth = mod.PostgresResearchFinancialAuthority(
        mod.PinnedResearchFinancialCustody(s.retained),
        verify_external=lambda book, batch, item: checked.append((book, batch, item)) or True,
    )
    assert ext_auth.verify_external_write(s.scope.book, q_batch, q_item) is True
    assert checked == [(s.scope.book, q_batch, q_item)]
    assert (
        ext_auth.verify_external_write(s.scope.book, q_batch, SharedCharge("quote", "f" * 64))
        is False
    )
