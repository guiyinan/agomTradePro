"""SQLite component evidence for the Research R2 trial-policy registry."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models.deletion import Collector

from apps.research.application.r2_market_structure_trial_policy_registry import (
    R2TrialPolicyRegistryConflict,
    R2TrialPolicyRegistryCorruption,
    R2TrialPolicyRegistryUnavailable,
    RegisterR2MarketStructureTrialPolicyCommand,
)
from apps.research.domain.r2_market_structure_trial_monitoring import (
    R2MarketStructureTrialPolicy,
)
from apps.research.infrastructure.r2_market_structure_trial_monitoring_codec import (
    encode_r2_trial_policy,
)
from apps.research.infrastructure.r2_market_structure_trial_policy_models import (
    R2MarketStructureTrialPolicyLedgerModel,
)
from apps.research.infrastructure.r2_market_structure_trial_policy_repository import (
    _record_values,
)
from apps.research.r2_market_structure_trial_policy_composition import (
    R2RehearsalRelease,
    _build_django_r2_trial_policy_registry_test_runtime,
    _DjangoR2TrialPolicyRegistryTestRuntime,
    build_django_r2_trial_policy_registry_runtime,
)
from tests.unit.research.r2_market_structure_trial_monitoring_factories import (
    NOW,
    build_r2_scenario,
)

LEDGER_TIME = NOW - timedelta(days=30, hours=12)
CUTOFF = NOW - timedelta(days=30, hours=18)

pytestmark = pytest.mark.django_db(transaction=True)


class _Clock:
    def __init__(self, value: datetime = LEDGER_TIME) -> None:
        self.value = value

    @property
    def unit_of_work_key(self) -> str:
        return "django:default"

    def now(self) -> datetime:
        return self.value


class _Owner:
    unit_of_work_key = "django:default"

    def __init__(self, policy: R2MarketStructureTrialPolicy) -> None:
        self.policy = policy
        self.calls: list[datetime] = []
        self.replacement: R2MarketStructureTrialPolicy | None = None

    def get_exact(
        self,
        *,
        policy_id: str,
        policy_version: str,
        as_of: datetime,
    ) -> R2MarketStructureTrialPolicy | None:
        self.calls.append(as_of)
        selected = (
            self.replacement
            if len(self.calls) == 2 and self.replacement is not None
            else self.policy
        )
        if (selected.policy_id, selected.policy_version) != (
            policy_id,
            policy_version,
        ):
            return None
        return selected


def _command(
    policy: R2MarketStructureTrialPolicy,
) -> RegisterR2MarketStructureTrialPolicyCommand:
    return RegisterR2MarketStructureTrialPolicyCommand(
        policy_id=policy.policy_id,
        policy_version=policy.policy_version,
        as_of=CUTOFF,
    )


def _runtime(
    policy: R2MarketStructureTrialPolicy | None = None,
    *,
    owner: _Owner | None = None,
    clock: _Clock | None = None,
) -> _DjangoR2TrialPolicyRegistryTestRuntime:
    selected = policy or build_r2_scenario().policy
    return _build_django_r2_trial_policy_registry_test_runtime(
        definition_provider=owner or _Owner(selected),
        clock=clock or _Clock(),
    )


def test_private_runtime_roundtrip_exact_pit_and_existing_r2_provider() -> None:
    policy = build_r2_scenario().policy
    owner = _Owner(policy)
    clock = _Clock()
    runtime = _runtime(owner=owner, clock=clock)

    record = runtime.register.execute(_command(policy))
    clock.value = policy.selection_as_of + timedelta(seconds=1)

    assert owner.calls == [CUTOFF, LEDGER_TIME]
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 1
    assert (
        runtime.repository.get_record_exact(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            expected_content_hash=policy.content_hash,
            as_of=policy.selection_as_of,
        )
        == record
    )
    assert (
        runtime.provider.get_exact(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            expected_content_hash=policy.content_hash,
            as_of=policy.selection_as_of,
        )
        == policy
    )
    assert (
        runtime.repository.get_record_exact(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            expected_content_hash=policy.content_hash,
            as_of=LEDGER_TIME - timedelta(microseconds=1),
        )
        is None
    )
    assert (
        runtime.provider.get_exact(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            expected_content_hash="f" * 64,
            as_of=policy.selection_as_of,
        )
        is None
    )


def test_identical_winner_version_fork_and_conflicting_fork_are_exact() -> None:
    policy = build_r2_scenario().policy
    runtime = _runtime(policy)
    first = runtime.register.execute(_command(policy))
    assert runtime.register.execute(_command(policy)) == first
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 1

    policy_v2 = replace(policy, policy_version="v2")
    second = _runtime(policy_v2).register.execute(_command(policy_v2))
    assert second.policy.policy_version == "v2"
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 2

    changed_v1 = replace(policy, expected_label_set_hash="f" * 64)
    with pytest.raises(R2TrialPolicyRegistryConflict):
        _runtime(changed_v1).register.execute(_command(changed_v1))
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 2


def test_owner_replacement_and_outer_rollback_leave_zero_rows() -> None:
    policy = build_r2_scenario().policy
    owner = _Owner(policy)
    owner.replacement = replace(policy, expected_label_set_hash="f" * 64)
    with pytest.raises(R2TrialPolicyRegistryUnavailable, match="changed"):
        _runtime(owner=owner).register.execute(_command(policy))
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 0

    class _Rollback(Exception):
        pass

    with pytest.raises(_Rollback), transaction.atomic():
        _runtime(policy).register.execute(_command(policy))
        raise _Rollback
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 0


def test_public_runtime_is_inert_and_empty_db_means_r2_blocked() -> None:
    policy = build_r2_scenario().policy
    runtime = build_django_r2_trial_policy_registry_runtime()

    assert runtime.provider.__slots__ == ("_repository",)
    assert not hasattr(runtime.provider, "append")
    assert (
        runtime.provider.get_exact(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            expected_content_hash=policy.content_hash,
            as_of=policy.selection_as_of,
        )
        is None
    )
    with pytest.raises(R2TrialPolicyRegistryUnavailable, match="provider"):
        runtime.register.execute(_command(policy))
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 0


def test_public_rehearsal_reads_release_and_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = build_r2_scenario().policy
    taxonomy = policy.taxonomy_projection_seal
    calendar_ref = replace(
        policy.calendar_publication_ref,
        owner=taxonomy.reference.owner,
        publication_version=taxonomy.reference.publication_version,
        publication_id=taxonomy.reference.publication_id,
        publication_hash=taxonomy.reference.publication_hash,
    )
    calendar = replace(policy.calendar_projection_seal, reference=calendar_ref)
    policy = replace(
        policy, calendar_publication_ref=calendar_ref, calendar_projection_seal=calendar
    )
    path = tmp_path / "definition.json"
    raw = json.dumps(encode_r2_trial_policy(policy)).encode()
    path.write_bytes(raw)
    release = R2RehearsalRelease(
        path,
        hashlib.sha256(raw).hexdigest(),
        taxonomy,
        calendar,
        selection_as_of=policy.selection_as_of,
    )
    monkeypatch.setattr(
        "apps.research.r2_market_structure_trial_policy_composition.DjangoR2TrialPolicyRegistryClock.now",
        lambda self: LEDGER_TIME,
    )
    runtime = build_django_r2_trial_policy_registry_runtime()
    receipt = runtime.rehearse(_command(policy), release)
    assert receipt.policy == policy
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 0
    wrong = replace(calendar, projection_hash="1" * 64)
    with pytest.raises(R2TrialPolicyRegistryUnavailable, match="projection"):
        runtime.rehearse(_command(policy), replace(release, calendar=wrong))
    path.write_bytes(raw + b" ")
    with pytest.raises(R2TrialPolicyRegistryUnavailable, match="digest"):
        runtime.rehearse(_command(policy), release)
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 0


def test_orm_queryset_bulk_and_collector_mutation_guards() -> None:
    policy = build_r2_scenario().policy
    record = _runtime(policy).register.execute(_command(policy))
    row = R2MarketStructureTrialPolicyLedgerModel.objects.get()

    with pytest.raises(ValidationError):
        row.save()
    with pytest.raises(ValidationError):
        row.save_base(force_update=True)
    with pytest.raises(ValidationError):
        row.delete()
    with pytest.raises(ValidationError):
        R2MarketStructureTrialPolicyLedgerModel.objects.update(policy_version="fork")
    with pytest.raises(ValidationError):
        R2MarketStructureTrialPolicyLedgerModel.objects.all().delete()
    with pytest.raises(ValidationError):
        R2MarketStructureTrialPolicyLedgerModel.objects.bulk_create(
            [R2MarketStructureTrialPolicyLedgerModel(**_record_values(record))]
        )
    with pytest.raises(ValidationError, match="exact insert claim"):
        R2MarketStructureTrialPolicyLedgerModel.objects.create(**_record_values(record))
    collector = Collector(using="default")
    collector.collect([row])
    with pytest.raises(ValidationError):
        with transaction.atomic():
            collector.delete()
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 1


def test_header_tamper_is_detected_by_exact_reader() -> None:
    policy = build_r2_scenario().policy
    clock = _Clock()
    runtime = _runtime(policy, clock=clock)
    runtime.register.execute(_command(policy))
    clock.value = policy.selection_as_of + timedelta(seconds=1)
    table = R2MarketStructureTrialPolicyLedgerModel._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f'UPDATE "{table}" SET taxonomy_publication_hash = %s ' "WHERE policy_id = %s",
            ["0" * 64, policy.policy_id],
        )

    with pytest.raises(R2TrialPolicyRegistryCorruption, match="header"):
        runtime.repository.get_record_exact(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            expected_content_hash=policy.content_hash,
            as_of=policy.selection_as_of,
        )


def test_formal_r2_command_requires_server_authority_and_exact_confirmation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from io import StringIO

    from django.core.management import call_command
    from django.core.management.base import CommandError

    from apps.research.infrastructure import r2_registration as source

    monkeypatch.setattr(source, "_AUTHORITY", tmp_path)
    for args in [(), ("--apply",), ("--confirm", "0" * 64), ("--apply", "--confirm", "0" * 64)]:
        with pytest.raises(CommandError):
            call_command("register_r2_trial_policy", *args, stdout=StringIO())
    assert not R2MarketStructureTrialPolicyLedgerModel.objects.exists()


def test_formal_r2_signed_scope_and_atomic_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decimal import Decimal
    from io import StringIO
    from unittest.mock import Mock

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from apps.data_center.application.publication_utils import member_reference, publication_hash
    from apps.data_center.domain.control_plane import (
        CanonicalPublication,
        CoverageSnapshot,
        PublicationMember,
        PublicationState,
    )
    from apps.research import r2_registration_composition as runtime
    from apps.research.domain.r2_market_structure_trial_contracts import (
        R2EvidenceRef,
        R2ExpectedPeriod,
        R2ExpectedSeriesPeriodEntry,
        R2MeasureKind,
        R2MeasureSemantic,
        R2PublicationProjectionSeal,
        R2PublicationRef,
        derive_r2_pit_manifest_ref,
    )
    from apps.research.infrastructure import r2_registration as source

    def canonical(obj: object) -> bytes:
        return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()

    def digest(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    def date(text: str) -> datetime:
        return datetime.fromisoformat(text + "T00:00:00+08:00")

    now = date("2026-12-17")
    published = now - timedelta(days=2)
    monkeypatch.setattr(runtime.timezone, "now", lambda: now)
    monkeypatch.setattr(source, "_AUTHORITY", tmp_path)
    business = source._BUSINESS
    for path in ("strat-01/r2-market-structure.md", "strat-01-selection-2026-12-16.json"):
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_bytes((business / path).read_bytes())
    monkeypatch.setattr(source, "_BUSINESS", tmp_path)
    name = "strat-01-r2-registration.json"
    spec = json.loads((business / name).read_bytes())
    selection = json.loads((business / "strat-01-selection-2026-12-16.json").read_bytes())[
        "choices"
    ]["R2"]
    scope = selection["selection"]
    cross = spec["cross_border"]
    assert spec["policy_version"] == "1.1.0" and cross["lag_months"] == 3
    assert cross["series"]["is_proxy"] and cross["series"]["measure_kind"] == "stock"
    assert cross["series"]["unit"] == "CNY" and cross["series"]["source"] == "PBOC"
    assert cross["scope_code"] not in scope["etf_codes"]
    for index, old in enumerate(scope["series"]):
        if old["series_code"] == cross["replaces"]:
            scope["series"][index] = cross["series"]
    series = tuple(
        R2MeasureSemantic(**{**s, "measure_kind": R2MeasureKind(s["measure_kind"])})
        for s in scope["series"]
    )
    version = "p2:1:" + digest("policy")
    pub = "1be239af-21df-4707-ac33-e5f2d8cc244b"
    rows: list[PublicationMember] = []

    def add(
        key: str, table: str, at: datetime = published, origin: str = "source"
    ) -> PublicationMember:
        row = PublicationMember(
            str(len(rows) + 1),
            pub,
            "research.market_structure.v1",
            key,
            origin,
            str(len(rows) + 1),
            "data_center_" + table,
            str(len(rows) + 1),
            observed_at=at,
            source_published_at=at,
            available_at=at,
            fetched_at=at,
            fact_content_hash=digest(key),
            raw_payload_hash=digest("raw" + key),
        )
        rows.append(row)
        return row

    add("asset_group:SSE.000688|r1", "asset_group_revision")
    add("calendar:" + spec["calendar_id"], "market_structure_period_calendar")
    for actor in [*scope["unobserved_taxonomy"], *(s.actor_code for s in series)]:
        add("actor:" + actor, "investor_actor_definition")
    for s in series:
        add("series:" + s.series_code + "|" + s.series_version, "market_structure_series")
        add("flow:" + s.series_code, "investor_flow_definition")
    periods = []
    cells = []
    monthly = {}
    start = date("2020-11-01")
    codes = [f"688{i:03}.SH" for i in range(50)]
    for _ in range(72):
        end = (start + timedelta(days=32)).replace(day=1)
        month = start.strftime("%Y%m")
        periods.append(R2ExpectedPeriod(month, start, end))
        monthly[month] = {
            "cutoff": (end + timedelta(days=6, hours=18)).isoformat(),
            "members": codes,
        }
        for asset in codes:
            add(f"member:{month}|SSE.000688|r1|{asset}", "pit_fact_version", start)
        for s in series:
            asset = scope["etf_codes"][0] if s.series_code == spec["etf_series"] else codes[0]
            at = end - timedelta(hours=9)
            if s.series_code == cross["series"]["series_code"]:
                asset = "market:" + cross["scope_code"]
                at = start
                for _ in range(cross["lag_months"]):
                    at = (at - timedelta(days=1)).replace(day=1)
                at = at + timedelta(days=14)
            row = add(
                f"observation:{at:%Y%m}|{s.series_code}|{asset}",
                "pit_fact_version",
                at,
                s.source,
            )
            obs = (R2EvidenceRef(row.fact_pk, "1", row.fact_content_hash),)
            cells.append(
                R2ExpectedSeriesPeriodEntry(
                    month,
                    s.series_code,
                    s.series_version,
                    obs,
                    derive_r2_pit_manifest_ref(
                        period_id=month,
                        series_code=s.series_code,
                        series_version=s.series_version,
                        observation_refs=obs,
                    ),
                )
            )
        start = end
    spec["periods_sha256"] = hashlib.sha256(canonical(monthly)).hexdigest()
    (tmp_path / name).write_bytes(canonical(spec))
    refs = [member_reference(r) for r in sorted(rows, key=lambda r: r.natural_key)]
    root_hash = publication_hash(refs, policy_identity=version)

    def seal(calendar: bool) -> R2PublicationProjectionSeal:
        h = publication_hash(
            [r for r in refs if r.natural_key.startswith("calendar:") == calendar],
            policy_identity=version,
        )
        return R2PublicationProjectionSeal(
            R2PublicationRef("data_center", pub, version, root_hash, h), h, published, published
        )

    taxonomy, calendar = seal(False), seal(True)
    repo = Mock(unit_of_work_key="django:default")
    root = CanonicalPublication(
        pub,
        "research.market_structure.v1",
        scope["group_code"],
        version,
        PublicationState.PUBLISHED,
        "source",
        root_hash,
        CoverageSnapshot("id", pub, len(rows), len(rows), len(rows), generated_at=published),
        len(rows),
        published_at=published,
        as_of=published,
    )
    monkeypatch.setattr(runtime, "get_canonical_publication_repository", lambda: repo)
    repo.list_members.return_value = rows
    repo.get_fact_content_hashes.return_value = {
        (r.fact_table, r.fact_pk): r.fact_content_hash for r in rows
    }
    repo.get_current.return_value = root
    base = build_r2_scenario().policy
    policy = replace(
        base,
        policy_id=spec["policy_id"],
        policy_version=spec["policy_version"],
        measure_semantics=series,
        expected_periods=tuple(periods),
        expected_series_period_entries=tuple(cells),
        taxonomy_publication_ref=taxonomy.reference,
        taxonomy_projection_seal=taxonomy,
        calendar_publication_ref=calendar.reference,
        calendar_projection_seal=calendar,
        cycles=tuple(
            replace(
                c,
                cycle_id=scope["cycles"][i]["id"],
                classification_version=scope["classification_version"],
                cycle_start=periods[i * 36].period_start,
                cycle_end=periods[i * 36 + 35].period_end,
                expected_period_ids=tuple(p.period_id for p in periods[i * 36 : i * 36 + 36]),
            )
            for i, c in enumerate(base.cycles)
        ),
        metric_rules=tuple(
            replace(
                m,
                unit="delta_r2" if m.unit == "delta_r2" else "ratio",
                trial_threshold=Decimal(spec["thresholds"][m.metric_key.value][0]),
                monitoring_threshold=Decimal(spec["thresholds"][m.metric_key.value][1]),
            )
            for m in base.metric_rules
        ),
        minimum_observations_per_series_period=1,
        minimum_monitoring_sample_count=12,
        maximum_monitoring_age_seconds=45 * 86400,
        registered_at=now - timedelta(days=1),
        selection_as_of=datetime.fromisoformat(scope["target_selection_as_of"]),
        active_from=datetime.fromisoformat(spec["active_from"]),
        active_until=datetime.fromisoformat(spec["active_until"]),
    )
    key = Ed25519PrivateKey.generate()
    (tmp_path / "owner.pub").write_bytes(key.public_key().public_bytes_raw())

    def sign(selected: R2MarketStructureTrialPolicy) -> str:
        raw = canonical(
            {
                "action": "register-strat-01-r2.v1",
                "owner": spec["owner"],
                "approval_id": "example",
                "definition_sha256": selection["definition_sha256"],
                "group_revision": 1,
                "periods": monthly,
                "policy": encode_r2_trial_policy(selected),
                "expires_at": date("2026-12-19").isoformat(),
            }
        )
        (tmp_path / "approval.json").write_bytes(raw)
        (tmp_path / "approval.sig").write_bytes(key.sign(b"agomtradepro:strat-01:r2:v1\x00" + raw))
        return hashlib.sha256(raw).hexdigest()

    def run(*args: str) -> dict[str, str]:
        return json.loads(call_command("register_r2_trial_policy", *args, stdout=StringIO()))

    sign(base)
    with pytest.raises(CommandError):
        run()
    fingerprint = sign(policy)
    args = ("--apply", "--confirm", fingerprint)
    with pytest.raises(CommandError):
        run("--apply", "--confirm", "0" * 64)
    (tmp_path / "approval.json").write_bytes(b"{}")
    with pytest.raises(CommandError):
        run(*args)
    sign(policy)
    repo.get_current.return_value = None
    with pytest.raises(CommandError):
        run(*args)
    repo.get_current.return_value = replace(root, as_of=policy.selection_as_of)
    with pytest.raises(CommandError, match="publication"):
        run(*args)
    repo.get_current.return_value = root
    ix = next(i for i, r in enumerate(rows) if r.source == "PBOC")
    early = rows[ix]
    assert early.natural_key.startswith("observation:202008|")
    for wrong in (
        early.natural_key.replace("202008", "202011"),
        early.natural_key.replace(cross["scope_code"], codes[0]),
        early.natural_key.replace("market:", ""),
    ):
        rows[ix] = replace(early, natural_key=wrong)
        with pytest.raises(CommandError):
            run(*args)
    rows[ix] = early
    original = rows[-1]
    rows[-1] = replace(original, fetched_at=published)
    with pytest.raises(CommandError, match="PIT"):
        run(*args)
    rows[-1] = replace(original, available_at=published)
    with pytest.raises(CommandError, match="PIT"):
        run(*args)
    rows[-1] = replace(original, fact_content_hash=digest("wrong"))
    with pytest.raises(CommandError, match="observation"):
        run(*args)
    rows[-1] = original
    repo.get_fact_content_hashes.side_effect = ValueError("owner mismatch")
    with pytest.raises(CommandError):
        run(*args)
    repo.get_fact_content_hashes.side_effect = None
    repo.get_current.side_effect = [root, root, None]
    with pytest.raises(CommandError):
        run(*args)
    repo.get_current.side_effect = None
    assert run()["outcome"] == "preview"
    assert not R2MarketStructureTrialPolicyLedgerModel.objects.exists()
    saved = run(*args)
    assert saved["outcome"] == "registered"
    now += timedelta(hours=1)
    replay = run(*args)
    assert replay == {**saved, "outcome": "replayed"}
    assert R2MarketStructureTrialPolicyLedgerModel.objects.count() == 1
    now += timedelta(days=3)
    with pytest.raises(CommandError):
        run(*args)
