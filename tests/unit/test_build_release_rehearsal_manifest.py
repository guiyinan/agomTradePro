"""Release manifest builder copies only verified candidate-bound artifact graphs."""

import hashlib
import json
from pathlib import Path

import pytest

from scripts.build_release_rehearsal_manifest import REQUIRED_SCHEMAS, build_manifest


def test_bundle_graph_total_limit_is_separate_from_individual_artifact_limit(
    tmp_path: Path,
) -> None:
    """Several valid ciphertext files must fit the explicit aggregate resource budget."""
    from scripts.build_release_rehearsal_manifest import _copy_graph

    body = b"retained encrypted evidence"
    (tmp_path / "body.frb").write_bytes(body)
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps({"path": "body.frb", "sha256": hashlib.sha256(body).hexdigest()}),
        encoding="utf-8",
    )
    exact_size = report.stat().st_size + len(body)
    destination = tmp_path / "bundle"
    destination.mkdir()
    _, copied = _copy_graph(report, destination, maximum_total_bytes=exact_size)
    assert copied == exact_size
    rejected = tmp_path / "rejected"
    rejected.mkdir()
    with pytest.raises(ValueError, match="REHEARSAL_BUNDLE_SIZE_LIMIT"):
        _copy_graph(report, rejected, maximum_total_bytes=exact_size - 1)


def test_probe_body_digest_requires_a_typed_unambiguous_reference(tmp_path: Path) -> None:
    """An unrelated body hash must not opt arbitrary paths into the bundle."""
    from scripts.build_release_rehearsal_manifest import _copy_graph

    report = tmp_path / "probe.json"
    ref = {"path": "halt.body", "body_sha256": "0" * 64}
    report.write_text(json.dumps(ref), encoding="utf-8")
    _, size = _copy_graph(report, tmp_path / "untyped")
    assert size == report.stat().st_size
    ref["schema"] = "release.provider-response-artifact-ref.v1"
    ref["sha256"] = "1" * 64
    report.write_text(json.dumps(ref), encoding="utf-8")
    with pytest.raises(ValueError, match="REHEARSAL_BUNDLE_DIGEST_MISMATCH"):
        _copy_graph(report, tmp_path / "conflict")
    del ref["body_sha256"]
    report.write_text(json.dumps(ref), encoding="utf-8")
    with pytest.raises(ValueError, match="REHEARSAL_BUNDLE_DIGEST_INVALID"):
        _copy_graph(report, tmp_path / "missing")


CANDIDATE = "c" * 40
DATE = "2026-09-24"
UNIVERSE_CODES = ["000001.SZ"]
UNIVERSE = hashlib.sha256(
    json.dumps(UNIVERSE_CODES, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
).hexdigest()
PROVIDER_IDENTITIES: list[dict[str, object]] = [
    {
        "role": "quote",
        "provider_id": 11,
        "source": "tushare",
        "version": "v1",
        "endpoint_id": "quote.daily",
    },
    {
        "role": "valuation",
        "provider_id": 12,
        "source": "tushare",
        "version": "v1",
        "endpoint_id": "quote.daily_basic",
    },
    {
        "role": "akshare_financial_route:13",
        "provider_id": 13,
        "source": "akshare_financial",
        "version": "v1",
        "endpoint_id": "financial.route",
        "deployment_region": "ap-east-1",
    },
]
PROVIDERS = hashlib.sha256(
    json.dumps(PROVIDER_IDENTITIES, sort_keys=True, separators=(",", ":")).encode()
).hexdigest()
IMAGE_ID = "sha256:" + "d" * 64
RELEASE_TAG = "20261009120000"
IMAGE_TAG = f"agomtradepro-web:{RELEASE_TAG}"
POLICY_SETTINGS = {"status": "active", "default_source": "tushare"}
POLICY_SETTINGS_RAW = (
    json.dumps(POLICY_SETTINGS, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
).encode("utf-8")
POLICY_SETTINGS_RAW_SHA256 = hashlib.sha256(POLICY_SETTINGS_RAW).hexdigest()
POLICY_SETTINGS_CANONICAL_SHA256 = hashlib.sha256(
    json.dumps(
        POLICY_SETTINGS,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    ).encode("utf-8")
).hexdigest()


def _write(path: Path, value: object) -> str:
    raw = (json.dumps(value, sort_keys=True) + "\n").encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _reports(tmp_path: Path) -> dict[str, Path]:
    reports: dict[str, Path] = {}
    for kind, schema in REQUIRED_SCHEMAS.items():
        root = tmp_path / kind
        root.mkdir(parents=True)
        receipt = root / "receipt.json"
        receipt_digest = _write(receipt, {"kind": kind, "evidence": "fixture"})
        report = root / "report.json"
        report_payload: dict[str, object] = {
            "schema": schema,
            "kind": kind,
            "outcome": "success",
            "candidate_sha": CANDIDATE,
            "candidate_image_id": IMAGE_ID,
            "target_trade_date": DATE,
            "universe_sha256": UNIVERSE,
            "provider_identities_sha256": PROVIDERS,
            "artifact": {"path": receipt.name, "sha256": receipt_digest},
        }
        if kind == "production_policy_parity":
            report_payload.update(
                {
                    "provider_settings": POLICY_SETTINGS,
                    "provider_settings_raw_file_sha256": POLICY_SETTINGS_RAW_SHA256,
                    "provider_settings_canonical_payload_sha256": (
                        POLICY_SETTINGS_CANONICAL_SHA256
                    ),
                }
            )
        if kind == "full_universe_capacity":
            report_payload.update(
                {
                    "asset_codes": UNIVERSE_CODES,
                    "universe_count": len(UNIVERSE_CODES),
                    "measured_asset_count": len(UNIVERSE_CODES),
                }
            )
        if kind == "akshare_financial_slice":
            report_payload["provider_identities"] = PROVIDER_IDENTITIES
        if kind == "financial_scope_capacity":
            report_payload["release_universe"] = {
                "asset_count": len(UNIVERSE_CODES),
                "asset_codes": UNIVERSE_CODES,
                "sha256": UNIVERSE,
            }
        if kind == "financial_scope_authorization":
            report_payload.update(
                {
                    "evidence_mode": "isolated_personal_system_owner_authorization",
                    "candidate_source_attestation": "image_release_manifest",
                    "database": {
                        "vendor": "postgresql",
                        "scope": "disposable",
                        "release_rehearsal_guard": True,
                        "name": "agom_release_rehearsal_attempt_1234",
                        "host": "agom-s6-postgres-attempt-1234",
                        "isolation_attestation_sha256": "7" * 64,
                    },
                    "authorization": {
                        "mode": "personal_system_owner",
                        "approval_id": "scope-approval-1",
                        "owner_event_id": "scope-event-1",
                        "approved_by": "admin",
                        "recorded_by": "s6.personal-system-operator",
                        "approval_receipt_sha256": "4" * 64,
                        "record_sha256": "8" * 64,
                        "approved_at": "2026-09-24T23:40:00+00:00",
                        "expires_at": "2026-09-25T23:40:00+00:00",
                    },
                    "binding": {
                        "candidate_sha": CANDIDATE,
                        "provider_id": 13,
                        "provider_name": "akshare",
                        "provider_identity_sha256": "1" * 64,
                        "contract_id": "financial-contract",
                        "contract_version": "v1",
                        "contract_sha256": "2" * 64,
                        "parser_id": "financial-parser",
                        "parser_sha256": "3" * 64,
                        "deployment_region": "ap-east-1",
                    },
                    "universe": {"asset_count": 1, "sha256": UNIVERSE},
                    "budget": {
                        "maximum_logical_requests": 2,
                        "maximum_physical_attempts": 4,
                        "maximum_rows_per_asset": 200,
                    },
                    "provider_request_count": 0,
                    "fact_writes": 0,
                    "publication_writes": 0,
                    "production_writes": 0,
                    "production_manifest_review_satisfied": False,
                }
            )
        if kind == "isolated_database_migrations":
            report_payload.pop("artifact")
            pending = [
                "data_center.0090_financial_publication_capacity_workflow",
                "data_center.0091_financial_capacity_governance_record",
                "data_center.0092_financial_capacity_owner_approval_events",
                "data_center.0093_financial_capacity_slice_ledger",
            ]
            report_payload.update(
                {
                    "candidate_source_attestation": "image_release_manifest",
                    "database_name": "agom_release_rehearsal_attempt_1234",
                    "database_host": "agom-s6-postgres-attempt-1234",
                    "database_address": "172.20.0.3",
                    "database_port": 5432,
                    "database_container_id": "e" * 64,
                    "migration_command": (
                        "python -m scripts.manage_vps_migrations migrate --noinput"
                    ),
                    "migrator_database_role": "agomtradepro_migrator",
                    "pending_before": pending,
                    "pending_after": [],
                    "applied_migrations": pending,
                    "started_at": "2026-09-24T23:40:00+00:00",
                    "finished_at": "2026-09-24T23:41:00+00:00",
                    "evidence_mode": "isolated_postgresql_migrations",
                }
            )
        _write(report, report_payload)
        reports[kind] = report
    return reports


def test_builder_copies_hash_linked_graph_and_refuses_overwrite(tmp_path: Path) -> None:
    output = tmp_path / "bundle"
    path = build_manifest(
        reports=_reports(tmp_path),
        output_dir=output,
        candidate_sha=CANDIDATE,
        target_trade_date=DATE,
        universe_sha256=UNIVERSE,
        provider_identities_sha256=PROVIDERS,
        provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
        provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
        candidate_image_id=IMAGE_ID,
        release_tag=RELEASE_TAG,
        image_tag=IMAGE_TAG,
    )
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["provider_settings_raw_file_sha256"] == POLICY_SETTINGS_RAW_SHA256
    assert (
        manifest["provider_settings_canonical_payload_sha256"] == POLICY_SETTINGS_CANONICAL_SHA256
    )

    assert [item["kind"] for item in manifest["reports"]] == list(REQUIRED_SCHEMAS)
    assert all(
        (output / kind / "receipt.json").is_file()
        for kind in REQUIRED_SCHEMAS
        if kind != "isolated_database_migrations"
    )
    with pytest.raises(ValueError, match="OUTPUT_EXISTS"):
        build_manifest(
            reports=_reports(tmp_path / "second"),
            output_dir=output,
            candidate_sha=CANDIDATE,
            target_trade_date=DATE,
            universe_sha256=UNIVERSE,
            provider_identities_sha256=PROVIDERS,
            provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
            provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
            candidate_image_id=IMAGE_ID,
            release_tag=RELEASE_TAG,
            image_tag=IMAGE_TAG,
        )


def test_builder_rejects_tampered_child_and_removes_partial_bundle(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    replay_receipt = reports["real_response_unit_replay"].parent / "receipt.json"
    replay_receipt.write_text("tampered\n", encoding="utf-8")
    output = tmp_path / "bundle"

    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        build_manifest(
            reports=reports,
            output_dir=output,
            candidate_sha=CANDIDATE,
            target_trade_date=DATE,
            universe_sha256=UNIVERSE,
            provider_identities_sha256=PROVIDERS,
            provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
            provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
            candidate_image_id=IMAGE_ID,
            release_tag=RELEASE_TAG,
            image_tag=IMAGE_TAG,
        )

    assert not output.exists()


def test_builder_rejects_runtime_report_from_another_image(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    capacity = reports["full_universe_capacity"]
    payload = json.loads(capacity.read_text(encoding="utf-8"))
    payload["candidate_image_id"] = "sha256:" + "e" * 64
    _write(capacity, payload)

    with pytest.raises(ValueError, match="REPORT_MISMATCH"):
        build_manifest(
            reports=reports,
            output_dir=tmp_path / "bundle",
            candidate_sha=CANDIDATE,
            target_trade_date=DATE,
            universe_sha256=UNIVERSE,
            provider_identities_sha256=PROVIDERS,
            provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
            provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
            candidate_image_id=IMAGE_ID,
            release_tag=RELEASE_TAG,
            image_tag=IMAGE_TAG,
        )


def test_builder_rejects_financial_receipt_that_self_certifies_one_asset_scope(
    tmp_path: Path,
) -> None:
    reports = _reports(tmp_path)
    path = reports["financial_scope_capacity"]
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["release_universe"] = {
        "asset_count": 1,
        "asset_codes": ["000002.SZ"],
        "sha256": hashlib.sha256(
            json.dumps(["000002.SZ"], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }
    _write(path, receipt)

    with pytest.raises(ValueError, match="FINANCIAL_SCOPE_BINDING_INVALID"):
        build_manifest(
            reports=reports,
            output_dir=tmp_path / "bundle",
            candidate_sha=CANDIDATE,
            target_trade_date=DATE,
            universe_sha256=UNIVERSE,
            provider_identities_sha256=PROVIDERS,
            provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
            provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
            candidate_image_id=IMAGE_ID,
            release_tag=RELEASE_TAG,
            image_tag=IMAGE_TAG,
        )


def test_builder_accepts_noop_candidate_migration_report(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    migration_report = reports["isolated_database_migrations"]
    payload = json.loads(migration_report.read_text(encoding="utf-8"))
    payload.update(
        {
            "database_address": "2001:db8::1",
            "pending_before": [],
            "pending_after": [],
            "applied_migrations": [],
        }
    )
    _write(migration_report, payload)

    manifest = build_manifest(
        reports=reports,
        output_dir=tmp_path / "bundle",
        candidate_sha=CANDIDATE,
        target_trade_date=DATE,
        universe_sha256=UNIVERSE,
        provider_identities_sha256=PROVIDERS,
        provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
        provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
        candidate_image_id=IMAGE_ID,
        release_tag=RELEASE_TAG,
        image_tag=IMAGE_TAG,
    )

    manifest_payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert "isolated_database_migrations" in {item["kind"] for item in manifest_payload["reports"]}


def test_builder_requires_isolated_database_migration_report(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    reports.pop("isolated_database_migrations")

    with pytest.raises(ValueError, match="IDENTITY_INVALID"):
        build_manifest(
            reports=reports,
            output_dir=tmp_path / "bundle",
            candidate_sha=CANDIDATE,
            target_trade_date=DATE,
            universe_sha256=UNIVERSE,
            provider_identities_sha256=PROVIDERS,
            provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
            provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
            candidate_image_id=IMAGE_ID,
            release_tag=RELEASE_TAG,
            image_tag=IMAGE_TAG,
        )


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        (
            {"pending_after": ["data_center.0093_financial_capacity_slice_ledger"]},
            "MIGRATION_REPORT_INVALID",
        ),
        (
            {"applied_migrations": ["data_center.0090_financial_publication_capacity_workflow"]},
            "MIGRATION_REPORT_INVALID",
        ),
        ({"candidate_image_id": "sha256:" + "e" * 64}, "REPORT_MISMATCH"),
        ({"database_host": "production-db.internal"}, "MIGRATION_REPORT_INVALID"),
        ({"database_address": "production-db.internal"}, "MIGRATION_REPORT_INVALID"),
        ({"database_address": "172.20.0.3/24"}, "MIGRATION_REPORT_INVALID"),
        ({"database_address": "postgresql://172.20.0.3/db"}, "MIGRATION_REPORT_INVALID"),
        ({"database_port": 65536}, "MIGRATION_REPORT_INVALID"),
        ({"database_port": True}, "MIGRATION_REPORT_INVALID"),
        ({"migration_command": "python manage.py migrate"}, "MIGRATION_REPORT_INVALID"),
        ({"migrator_database_role": "agomtradepro_owner"}, "MIGRATION_REPORT_INVALID"),
        (
            {"database_url": "postgresql://user:secret@production/db"},
            "MIGRATION_REPORT_INVALID",
        ),
    ],
)
def test_builder_rejects_invalid_isolated_migration_evidence(
    tmp_path: Path, mutation: dict[str, object], expected_error: str
) -> None:
    reports = _reports(tmp_path)
    migration_report = reports["isolated_database_migrations"]
    payload = json.loads(migration_report.read_text(encoding="utf-8"))
    payload.update(mutation)
    _write(migration_report, payload)

    with pytest.raises(ValueError, match=expected_error):
        build_manifest(
            reports=reports,
            output_dir=tmp_path / "bundle",
            candidate_sha=CANDIDATE,
            target_trade_date=DATE,
            universe_sha256=UNIVERSE,
            provider_identities_sha256=PROVIDERS,
            provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
            provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
            candidate_image_id=IMAGE_ID,
            release_tag=RELEASE_TAG,
            image_tag=IMAGE_TAG,
        )


def test_builder_rejects_parent_traversal_and_symlink_artifacts(tmp_path: Path) -> None:
    reports = _reports(tmp_path)
    replay = reports["real_response_unit_replay"]
    outside = tmp_path / "outside.json"
    outside_digest = _write(outside, {"outside": True})
    payload = json.loads(replay.read_text(encoding="utf-8"))
    payload["artifact"] = {"path": "../outside.json", "sha256": outside_digest}
    _write(replay, payload)

    with pytest.raises(ValueError, match="PATH_INVALID"):
        build_manifest(
            reports=reports,
            output_dir=tmp_path / "traversal-bundle",
            candidate_sha=CANDIDATE,
            target_trade_date=DATE,
            universe_sha256=UNIVERSE,
            provider_identities_sha256=PROVIDERS,
            provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
            provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
            candidate_image_id=IMAGE_ID,
            release_tag=RELEASE_TAG,
            image_tag=IMAGE_TAG,
        )

    reports = _reports(tmp_path / "symlink-source")
    receipt = reports["full_universe_capacity"].parent / "receipt.json"
    receipt.unlink()
    try:
        receipt.symlink_to(outside)
    except OSError:
        pytest.skip("Symlinks are unavailable on this platform")
    with pytest.raises(ValueError, match="ARTIFACT_INVALID"):
        build_manifest(
            reports=reports,
            output_dir=tmp_path / "symlink-bundle",
            candidate_sha=CANDIDATE,
            target_trade_date=DATE,
            universe_sha256=UNIVERSE,
            provider_identities_sha256=PROVIDERS,
            provider_settings_raw_file_sha256=POLICY_SETTINGS_RAW_SHA256,
            provider_settings_canonical_payload_sha256=POLICY_SETTINGS_CANONICAL_SHA256,
            candidate_image_id=IMAGE_ID,
            release_tag=RELEASE_TAG,
            image_tag=IMAGE_TAG,
        )
