"""Both owner catalogs are independent of the registration ledgers."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from importlib import import_module
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.state import ProjectState

from apps.data_center.infrastructure.macro_factor_research_source_repository import (
    DjangoMacroFactorResearchSourceDefinitionOwner,
    _DjangoMacroFactorResearchSourceStore,
)
from apps.data_center.infrastructure.macro_source_owner_models import (
    MacroFactorSourceOwnerModel,
    MacroFactorSourceOwnerReader,
)
from apps.research.infrastructure.r3_macro_factor_runner_spec_codec import (
    encode_runner_owner_definition,
)
from apps.research.infrastructure.r3_macro_factor_runner_spec_repository import (
    DjangoR3MacroFactorRunnerSpecDefinitionProvider,
    _DjangoR3MacroFactorRunnerSpecStore,
)
from apps.research.infrastructure.r3_runner_spec_owner_models import (
    R3RunnerSpecOwnerModel,
    R3RunnerSpecOwnerReader,
)
from tests.unit.data_center.test_macro_factor_research_source import _definition
from tests.unit.macro_factor.runner_factories import runner_spec

pytestmark = pytest.mark.django_db


def _record(kind: str) -> tuple[Any, Any, dict[str, object]]:
    body = runner_spec() if kind == "spec" else _definition()
    known = body.registered_at + timedelta(minutes=1)
    values: dict[str, object] = {
        "known_at": known,
        "recorded_at": known + timedelta(minutes=1),
        "registered_at": body.registered_at,
        "valid_until": known + timedelta(days=10),
        "authority_ref": "fixture-only",
        "authority_sha256": "a" * 64,
        "content_hash": body.content_hash,
    }
    if kind == "spec":
        values.update(
            spec_id=body.run_key,
            spec_version=body.run_version,
            payload=encode_runner_owner_definition(body),
        )
        model = R3RunnerSpecOwnerModel
    else:
        values.update(
            source_id=body.source_id,
            source_version=body.source_version,
            payload=body.canonical_payload(),
        )
        model = MacroFactorSourceOwnerModel
    row = model(**values)
    return row, body, values


def _insert(row: Any) -> None:
    """Seed the isolated test DB without adding an application insert capability."""
    fields = [field for field in row._meta.concrete_fields if not field.primary_key]
    args = [field.get_db_prep_save(field.value_from_object(row), connection) for field in fields]
    names = ",".join(connection.ops.quote_name(field.column) for field in fields)
    table = connection.ops.quote_name(row._meta.db_table)
    placeholders = ",".join(["%s"] * len(fields))
    with connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {table} ({names}) VALUES ({placeholders})", args)


def _reader(row: Any) -> Any:
    if isinstance(row, R3RunnerSpecOwnerModel):
        return R3RunnerSpecOwnerReader(expected_binding_hash=row.binding_hash())
    return MacroFactorSourceOwnerReader(expected_binding_hash=row.binding_hash())


def _lookup(reader: Any, row: Any, **changes: object) -> Any:
    args = {"as_of": row.recorded_at}
    if isinstance(row, R3RunnerSpecOwnerModel):
        args.update(spec_id=row.spec_id, spec_version=row.spec_version)
    else:
        args.update(
            source_id=row.source_id,
            source_version=row.source_version,
            expected_content_hash=row.content_hash,
        )
    return reader.get_exact(**{**args, **changes})


@pytest.mark.parametrize("kind", ["source", "spec"])
def test_exact_owner_round_trip(kind: str) -> None:
    row, body, _ = _record(kind)
    _insert(row)
    provider = _reader(row)
    with transaction.atomic():
        assert _lookup(provider, row) == body
        assert _lookup(provider, row, as_of=row.recorded_at - timedelta(microseconds=1)) is None
        assert _lookup(provider, row, as_of=row.valid_until) is None
        if kind == "spec":
            assert _lookup(provider, row, spec_version=True) is None
            assert _lookup(provider, row, spec_version=2) is None
        else:
            assert _lookup(provider, row, source_version="other") is None
            assert _lookup(provider, row, expected_content_hash="f" * 64) is None


@pytest.mark.parametrize("kind", ["source", "spec"])
def test_db_version_and_immutable_rows(kind: str) -> None:
    row, _, values = _record(kind)
    _insert(row)
    cls = type(row)
    with pytest.raises(IntegrityError), transaction.atomic():
        _insert(cls(**{**values, "content_hash": "b" * 64}))
    with pytest.raises(IntegrityError), transaction.atomic():
        _insert(
            cls(
                **(
                    {**values, "spec_version": 2}
                    if kind == "spec"
                    else {**values, "source_version": "v2"}
                )
            )
        )
    with pytest.raises(ValidationError):
        row.save()
    with pytest.raises(ValidationError):
        cls.objects.bulk_create([row])
    with pytest.raises(ValidationError):
        cls.objects.all().update(authority_ref="other")
    with pytest.raises(ValidationError):
        cls.objects.all().delete()
    table = connection.ops.quote_name(row._meta.db_table)
    for sql in [f"UPDATE {table} SET authority_ref='other'", f"DELETE FROM {table}"]:
        with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql)
    assert cls.objects.count() == 1


@pytest.mark.parametrize("kind", ["source", "spec"])
def test_invalid_header_and_knowledge_windows(kind: str) -> None:
    row, _, values = _record(kind)
    version = {"spec_version": 0} if kind == "spec" else {"source_version": "bad version"}
    for change in (
        version,
        {"known_at": row.registered_at - timedelta(seconds=1)},
        {"recorded_at": row.valid_until},
        {"authority_ref": ""},
        {"authority_sha256": "q" * 64},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            _insert(type(row)(**{**values, **change}))
    assert type(row).objects.count() == 0


@pytest.mark.parametrize("kind", ["source", "spec"])
def test_drifted_binding_and_noncanonical_payload(kind: str) -> None:
    row, _, _ = _record(kind)
    row.payload["extra"] = 0
    _insert(row)
    provider = _reader(row)
    with transaction.atomic():
        assert _lookup(replace(provider, expected_binding_hash="c" * 64), row) is None
        with pytest.raises(ValueError):
            _lookup(provider, row)
        with pytest.raises(ValueError):
            _lookup(provider, row, as_of=row.registered_at.replace(tzinfo=None))


@pytest.mark.parametrize("kind", ["source", "spec"])
def test_header_must_match_body(kind: str) -> None:
    row, _, _ = _record(kind)
    row.content_hash = "c" * 64
    _insert(row)
    with transaction.atomic(), pytest.raises(ValueError):
        _lookup(_reader(row), row)


def test_same_transaction_replay_and_rollback() -> None:
    spec, runner, _ = _record("spec")
    src, definition, _ = _record("source")
    a = _DjangoR3MacroFactorRunnerSpecStore()
    b = _DjangoMacroFactorResearchSourceStore()
    rp = DjangoR3MacroFactorRunnerSpecDefinitionProvider(_reader(spec))
    dp = DjangoMacroFactorResearchSourceDefinitionOwner(_reader(src), token=b.token)
    assert rp.unit_of_work_key == dp.unit_of_work_key == a.unit_of_work_key == b.unit_of_work_key
    with pytest.raises(ValidationError):
        _lookup(rp, spec)
    with pytest.raises(ValidationError):
        _lookup(dp, src)
    with pytest.raises(IntegrityError), a.atomic(), b.atomic():
        _insert(spec)
        _insert(src)
        for provider, row, body in ((rp, spec, runner), (dp, src, definition)):
            assert _lookup(provider, row) == body
            assert _lookup(provider, row, as_of=row.recorded_at + timedelta(seconds=1)) == body
        _insert(src)
    assert R3RunnerSpecOwnerModel.objects.count() == 0
    assert MacroFactorSourceOwnerModel.objects.count() == 0


@pytest.mark.parametrize("kind", ["source", "spec"])
def test_distinct_versions_never_fall_back_to_latest(kind: str) -> None:
    old, original, data = _record(kind)
    _insert(old)
    if kind == "spec":
        new = replace(original, run_version=original.run_version + 1)
        data.update(spec_version=new.run_version, payload=encode_runner_owner_definition(new))
    else:
        new = type(original).create(
            source_id=original.source_id,
            source_version="source.v2",
            target_code=original.target_code,
            candidate_asset_codes=original.candidate_asset_codes,
            manifest_calendar_version="fixture-cal.v2",
            calendar=original.calendar,
            source_contract=original.source_contract,
            knowledge_scope=original.knowledge_scope,
            members=original.members,
            coverage_policy=original.coverage_policy,
            registered_at=original.registered_at,
            valid_until=original.valid_until,
        )
        data.update(source_version=new.source_version, payload=new.canonical_payload())
    data.update(content_hash=new.content_hash, recorded_at=old.recorded_at + timedelta(hours=1))
    latest = type(old)(**data)
    _insert(latest)
    with transaction.atomic():
        assert _lookup(_reader(old), old, as_of=latest.recorded_at) == original
        assert _lookup(_reader(old), latest) is None
        assert _lookup(_reader(latest), latest, as_of=old.recorded_at) is None
        assert _lookup(_reader(latest), latest) == new


def test_runner_cannot_be_first_recorded_at_selection() -> None:
    row, body, _ = _record("spec")
    row.recorded_at = min(x.selection_as_of for x in body.plan.outer_folds)
    row.valid_until = row.recorded_at + timedelta(days=1)
    _insert(row)
    with transaction.atomic(), pytest.raises(ValueError, match="Owner body"):
        _lookup(_reader(row), row)


def test_source_expiry_cannot_be_extended_by_catalog() -> None:
    row, body, _ = _record("source")
    row.valid_until = body.valid_until + timedelta(days=1)
    _insert(row)
    with transaction.atomic(), pytest.raises(ValueError, match="Owner body"):
        _lookup(_reader(row), row)


def _reverse_owner(kind: str) -> None:
    label, name = (
        ("research", "0032_r3_runner_spec_owner")
        if kind == "spec"
        else ("data_center", "0121_macro_source_owner")
    )
    migration = import_module(f"apps.{label}.migrations.{name}").Migration(name, label)
    assert migration.atomic and connection.in_atomic_block
    # Reuse the test savepoint. Opening a new SQLite editor would toggle FK checks.
    editor = connection.schema_editor(atomic=False)
    editor.deferred_sql = []
    migration.unapply(ProjectState(), editor)


@pytest.mark.parametrize("kind", ["source", "spec"])
def test_empty_owner_reversal(kind: str) -> None:
    row, _, _ = _record(kind)
    with transaction.atomic():
        _reverse_owner(kind)
        assert row._meta.db_table not in connection.introspection.table_names()
        transaction.set_rollback(True)
    assert row._meta.db_table in connection.introspection.table_names()


@pytest.mark.parametrize("kind", ["source", "spec"])
def test_nonempty_reversal_retains_body_and_guards(kind: str) -> None:
    row, body, _ = _record(kind)
    _insert(row)
    with pytest.raises(IrreversibleError, match="nonempty"), transaction.atomic():
        _reverse_owner(kind)
    table = connection.ops.quote_name(row._meta.db_table)
    for sql in (f"UPDATE {table} SET authority_ref=authority_ref", f"DELETE FROM {table}"):
        with (
            pytest.raises(IntegrityError, match="immutable"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql)
    with transaction.atomic():
        assert _lookup(_reader(row), row) == body
