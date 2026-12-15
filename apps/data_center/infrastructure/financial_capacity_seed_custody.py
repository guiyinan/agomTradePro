"""Authenticated copies of full redacted audit rows for a separately reviewed seed only."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from django.db.models import Q

from apps.data_center.akshare_financial_capture_composition import _akshare_request_params
from apps.data_center.application.financial_capacity_models import (
    FinancialCapacityBinding,
    _canonical_sha256,
)
from apps.data_center.application.financial_source_time_artifact import (
    SOURCE_TIME_AUDIT_LINK_SCHEMA,
)
from apps.data_center.domain.entities import ProviderConfig, RawAudit, raw_audit_content_hash
from apps.data_center.domain.financial_source_evidence import FinancialFactDecisionEvidence
from apps.data_center.financial_source_time_composition import (
    _verify_source_time_evidence,
    verify_provider_financial_source_time_evidence,
)
from apps.data_center.infrastructure.financial_decision_evidence_codec import (
    decode_financial_decision_evidence,
    encode_financial_decision_evidence,
)
from apps.data_center.infrastructure.financial_first_batch_release import read_first_batch_json
from apps.data_center.infrastructure.financial_response_artifact_config import (
    FinancialResponseArtifactRuntimeConfig,
)
from apps.data_center.infrastructure.financial_response_body_store import (
    _decrypt_canonical,
    _location_for,
)
from apps.data_center.infrastructure.financial_source_time_audit import (
    DjangoFinancialSourceTimeAuditReader,
)
from apps.data_center.infrastructure.financial_source_time_body_store import (
    source_time_location_for,
)
from apps.data_center.infrastructure.financial_source_time_matchers import (
    AKSHARE_MAIN_FINANCIAL_DATA_ENDPOINT,
)
from apps.data_center.infrastructure.models import RawAuditModel
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from shared.release_rehearsal_file_io import read_regular_file

CUSTODY_SCHEMA = "financial.capacity-typed-seed.v2"
_ARCHIVE = "financial.capacity-seed-audits.v1"
_LIMIT = 64 * 1024 * 1024


def _digest(value: object) -> str:
    if type(value) is not str or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid custody digest")
    return value


def _encode(data: object) -> bytes:
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _project(row: RawAudit) -> dict[str, object]:
    if (
        row.status != "ok"
        or row.redacted is not True
        or row.error_message
        or not re.fullmatch("[1-9][0-9]*", row.raw_audit_id)
        or raw_audit_content_hash(row) != row.content_hash
        or _canonical_sha256(row.request_params) != row.request_params_hash
    ):
        raise ValueError("unverified audit projection")
    values = asdict(row)
    values["fetched_at"] = row.fetched_at.isoformat()
    values["retention_until"] = row.retention_until.isoformat() if row.retention_until else None
    return values


def _restore(raw: object) -> RawAudit:
    if not isinstance(raw, dict):
        raise ValueError("invalid seed audit")
    data: dict[str, Any] = dict(raw)
    data["fetched_at"] = datetime.fromisoformat(data["fetched_at"])
    if data["retention_until"] is not None:
        data["retention_until"] = datetime.fromisoformat(data["retention_until"])
    audit = RawAudit(**data)
    if (
        _encode(_project(audit)) != _encode(raw)
        or type(audit.row_count) is not int
        or type(audit.payload_size_bytes) is not int
        or not isinstance(audit.extra, dict)
        or not isinstance(audit.request_params, dict)
        or audit.fetched_at.utcoffset() is None
    ):
        raise ValueError("lossy seed audit")
    return audit


def _identities(raw: object) -> tuple[UUID, FinancialFactDecisionEvidence]:
    if (
        not isinstance(raw, dict)
        or raw.keys() != {"run_id", "decision_evidence"}
        or type(raw["run_id"]) is not str
    ):
        raise ValueError("invalid seed member")
    run = UUID(raw["run_id"])
    decision = decode_financial_decision_evidence(raw["decision_evidence"])
    if (
        not run.int
        or str(run) != raw["run_id"]
        or decision is None
        or decision.source_time_witness is None
        or _encode(encode_financial_decision_evidence(decision))
        != _encode(raw["decision_evidence"])
    ):
        raise ValueError("invalid seed witness")
    return run, decision


def _cipher_digest(runtime: FinancialResponseArtifactRuntimeConfig, path: str) -> str:
    body = read_regular_file(runtime.root, path, 2 * (runtime.max_body_bytes + 1024 * 1024))
    return hashlib.sha256(body).hexdigest()


def _pair(
    runtime: FinancialResponseArtifactRuntimeConfig,
    provider: ProviderConfig,
    decision: FinancialFactDecisionEvidence,
    financial: RawAudit,
    source: RawAudit,
) -> dict[str, object]:
    witness = decision.source_time_witness
    if witness is None:
        raise ValueError("missing source time")
    first = decision.artifact_reference
    second = witness.artifact_reference
    scope = first.evidence.request_scope
    expected = {
        "endpoint": AKSHARE_MAIN_FINANCIAL_DATA_ENDPOINT,
        "method": "GET",
        "params": _akshare_request_params(
            asset_code=scope.asset_code,
            period_limit=scope.period_limit,
            announcement_date=witness.financial_announced_date,
        ),
    }
    if (
        financial.request_params != expected
        or source.request_params != expected
        or financial.extra
        != {
            "financial_response_artifact": {
                "schema": "financial-response-artifact-link.v1",
                **first.to_dict(),
                "provider_id": provider.id,
            }
        }
        or source.extra
        != {
            "financial_source_time_artifact": {
                "schema": SOURCE_TIME_AUDIT_LINK_SCHEMA,
                **second.to_dict(),
                "provider_id": provider.id,
            }
        }
        or first.location != _location_for(first.capture_id)
        or second.location != source_time_location_for(second.capture_id)
    ):
        raise ValueError("unexpected seed audit scope")
    return {
        "financial": _project(financial),
        "source_time": _project(source),
        "financial_ciphertext_sha256": _cipher_digest(runtime, first.location.split(":///", 1)[1]),
        "source_time_ciphertext_sha256": _cipher_digest(runtime, second.location),
    }


@dataclass(frozen=True, slots=True)
class SeedAuditArchive:
    """Read-only capture index scoped to one authenticated seed document."""

    financial: dict[UUID, RawAudit]
    times: dict[UUID, RawAudit]

    def list_financial(self, capture_id: UUID) -> tuple[RawAudit, ...]:
        """Read the original financial audit with its source database identity."""
        return (self.financial[capture_id],) if capture_id in self.financial else ()

    def list_source_time(self, capture_id: UUID) -> tuple[RawAudit, ...]:
        """Read the original source-time audit with its source database identity."""
        return (self.times[capture_id],) if capture_id in self.times else ()

    def verify(
        self, provider: ProviderConfig, decision: FinancialFactDecisionEvidence, run: UUID
    ) -> bool:
        """Use the ordinary governed matcher and encrypted stores for seed evidence only."""
        if (
            type(provider.id) is not int
            or provider.id <= 0
            or provider.is_active is not True
            or provider.source_type
            != decision.artifact_reference.evidence.request_scope.provider_name
        ):
            return False
        return _verify_source_time_evidence(
            decision,
            environment=None,
            expected_provider_id=provider.id,
            expected_run_id=run,
            seed_audits=self,
        )


def _live_pairs(index: SeedAuditArchive) -> SeedAuditArchive:
    """Load both audit roles in bounded chunks and retain exact cardinality checks."""
    live = SeedAuditArchive({}, {})
    ids = tuple(str(uid) for uid in (*index.financial, *index.times))
    for start in range(0, len(ids), 400):
        chunk = ids[start : start + 400]
        rows = RawAuditModel._default_manager.filter(
            Q(capability="financial", extra__financial_response_artifact__capture_id__in=chunk)
            | Q(
                capability="financial_source_time",
                extra__financial_source_time_artifact__capture_id__in=chunk,
            )
        )
        for model in rows.iterator(chunk_size=400):
            row = RawAuditRepository._from_model(model)
            is_time = row.capability == "financial_source_time"
            link = "financial_source_time_artifact" if is_time else "financial_response_artifact"
            uid = UUID(row.extra[link]["capture_id"])
            expected = index.times if is_time else index.financial
            group = live.times if is_time else live.financial
            if uid not in expected or uid in group:
                raise ValueError("conflicting live capture identity")
            group[uid] = row
    return live


def _source(
    runtime: FinancialResponseArtifactRuntimeConfig, digest: str, binding: FinancialCapacityBinding
) -> dict[str, object]:
    data = read_first_batch_json(runtime.root, f"capacity-seeds/{_digest(digest)}.json", digest)
    if (
        data.get("schema") != "financial.capacity-typed-seed.v1"
        or data.get("candidate_sha") != binding.candidate_sha
        or binding.execution_identity_sha256 is None
        or data.get("execution_identity_sha256") != binding.execution_identity_sha256
        or not isinstance(data.get("rows"), list)
        or not data["rows"]
    ):
        raise ValueError("unbound capacity seed")
    return data


def read_seed_custody(
    data: dict[str, object],
    *,
    runtime: FinancialResponseArtifactRuntimeConfig,
    binding: FinancialCapacityBinding,
    provider: ProviderConfig,
) -> tuple[dict[str, object], SeedAuditArchive]:
    """Verify the signed file identities and both complete source projections before replay."""
    source = _digest(data["source_seed_sha256"])
    archive = _digest(data["audit_archive_sha256"])
    attestation = _digest(data["isolation_attestation_sha256"])
    if (
        data.keys()
        != {"schema", "source_seed_sha256", "audit_archive_sha256", "isolation_attestation_sha256"}
        or data["schema"] != CUSTODY_SCHEMA
        or provider.id != binding.provider_id
        or (
            binding.environment == "isolated"
            and attestation != binding.isolation_attestation_sha256
        )
    ):
        raise ValueError("invalid seed custody")
    original = _source(runtime, source, binding)
    encrypted = read_regular_file(runtime.root, f"capacity-seeds/{archive}.audit", _LIMIT)
    if hashlib.sha256(encrypted).hexdigest() != archive:
        raise ValueError("changed audit archive")
    try:
        raw = _decrypt_canonical(Fernet(runtime.encryption_key), encrypted)
    except InvalidToken:
        raise ValueError("unreadable audit archive") from None
    doc: object = json.loads(raw)
    if (
        not isinstance(doc, dict)
        or _encode(doc) != raw
        or doc.keys() != {"schema", "source_seed_sha256", "isolation_attestation_sha256", "pairs"}
        or doc["schema"] != _ARCHIVE
        or doc["source_seed_sha256"] != source
        or doc["isolation_attestation_sha256"] != attestation
        or not isinstance(doc["pairs"], list)
    ):
        raise ValueError("invalid audit envelope")
    items = original["rows"]
    if not isinstance(items, list) or len(items) != len(doc["pairs"]):
        raise ValueError("incomplete seed coverage")
    index = SeedAuditArchive({}, {})
    ids: set[str] = set()
    members: list[tuple[UUID, UUID]] = []
    for row, pair in zip(items, doc["pairs"], strict=True):
        if not isinstance(pair, dict):
            raise ValueError("invalid audit pair")
        run, decision = _identities(row)
        witness = decision.source_time_witness
        if witness is None:
            raise ValueError("missing audit witness")
        fid = decision.artifact_reference.capture_id
        tid = witness.artifact_reference.capture_id
        first, second = _restore(pair["financial"]), _restore(pair["source_time"])
        if _encode(_pair(runtime, provider, decision, first, second)) != _encode(
            pair
        ) or not first.run_id == second.run_id == first.ingested_run_id == second.ingested_run_id == str(
            run
        ):
            raise ValueError("unbound seed audit")
        members.append((fid, tid))
        index.financial[fid] = first
        index.times[tid] = second
        ids.update((first.raw_audit_id, second.raw_audit_id))
    if len(ids) != 2 * len(items) or len(index.financial.keys() | index.times.keys()) != len(ids):
        raise ValueError("duplicate audit or capture")
    live = _live_pairs(index)
    for fid, tid in members:
        live_a = live.list_financial(fid)
        live_b = live.list_source_time(tid)
        if binding.environment == "isolated" or live_a or live_b:
            if live_a != index.list_financial(fid) or live_b != index.list_source_time(tid):
                raise ValueError("source database audit mismatch")
    return original, index


def _append(root: Path, raw: bytes, suffix: str) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    path = root / "capacity-seeds" / (digest + suffix)
    if len(raw) > _LIMIT or path.parent.resolve(strict=True) != path.parent:
        raise ValueError("invalid audit destination")
    with path.open("xb") as stream:
        stream.write(raw)
    return digest


def prepare_seed_custody(
    *,
    seed_digest: str,
    binding: FinancialCapacityBinding,
    provider: ProviderConfig,
    runtime: FinancialResponseArtifactRuntimeConfig,
) -> str:
    """Seal only independently verified original rows in an isolated deployment."""
    if binding.environment != "isolated" or binding.provider_id != provider.id:
        raise ValueError("expected isolated seed provider")
    source = _source(runtime, seed_digest, binding)
    rows = source["rows"]
    if not isinstance(rows, list):
        raise ValueError("expected seed members")
    reader = DjangoFinancialSourceTimeAuditReader(RawAuditRepository())
    pairs = []
    for row in rows:
        run, decision = _identities(row)
        witness = decision.source_time_witness
        if witness is None or not verify_provider_financial_source_time_evidence(
            provider, decision, expected_run_id=run
        ):
            raise ValueError("unverified source audit")
        (first,) = reader.list_financial(decision.artifact_reference.capture_id)
        (second,) = reader.list_source_time(witness.artifact_reference.capture_id)
        pairs.append(_pair(runtime, provider, decision, first, second))
    identity = {
        "source_seed_sha256": seed_digest,
        "isolation_attestation_sha256": binding.isolation_attestation_sha256,
    }
    plain = _encode({"schema": _ARCHIVE, **identity, "pairs": pairs})
    encrypted = Fernet(runtime.encryption_key).encrypt(plain)
    digest = _append(runtime.root, encrypted, ".audit")
    wrapper: dict[str, object] = {
        "schema": CUSTODY_SCHEMA,
        **identity,
        "audit_archive_sha256": digest,
    }
    seal = _append(runtime.root, _encode(wrapper), ".json")
    persisted = read_first_batch_json(runtime.root, f"capacity-seeds/{seal}.json", seal)
    _, archive = read_seed_custody(persisted, runtime=runtime, binding=binding, provider=provider)
    for row in rows:
        run, decision = _identities(row)
        if not archive.verify(provider, decision, run):
            raise ValueError("audit archive readback failed")
    return seal
