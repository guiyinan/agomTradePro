"""Verify a bounded, offline R2 archive independently of research approval."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from apps.data_center.domain.research_data_foundation import (
    InvestorFlowMeasureKind,
    InvestorFlowObservation,
    PITAssetGroupMembership,
)

from .research_data_foundation_repository import ResearchDataFoundationRepository

_ROOT = Path("/etc/agomtradepro/data-center/r2-history")
_HEX = re.compile("[0-9a-f]{64}")


def _encoded(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def _time(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("R2 archive clocks must be aware")
    return result


def _file(name: str, limit: int) -> bytes:
    path = _ROOT / name
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("Invalid R2 archive file")
    data = path.read_bytes()
    if not 0 < len(data) <= limit:
        raise ValueError("Invalid R2 archive size")
    return data


@dataclass(frozen=True)
class Capture:
    """An independently authenticated contemporaneous source response."""

    source: str
    digest: str
    published: datetime
    fetched: datetime


def _capture(data: dict[str, Any], key: Ed25519PublicKey) -> Capture:
    event = data["event"]
    if set(data) != {"event", "signature"} or set(event) != {
        "source",
        "locator",
        "sha256",
        "published_at",
        "fetched_at",
    }:
        raise ValueError("Unexpected R2 archive event")
    key.verify(
        bytes.fromhex(data["signature"]), b"agomtradepro:r2:capture:v1\x00" + _encoded(event)
    )
    digest = event["sha256"]
    if (
        not _HEX.fullmatch(digest)
        or not event["locator"].strip()
        or hashlib.sha256(_file(digest + ".raw", 64 * 1024 * 1024)).hexdigest() != digest
    ):
        raise ValueError("R2 archive original differs")
    return Capture(
        event["source"], digest, _time(event["published_at"]), _time(event["fetched_at"])
    )


@dataclass(frozen=True)
class ArchivedFact:
    """One exact normalized payload bound to its capture and review cutoff."""

    capture: Capture
    payload: dict[str, Any]

    def append(self, repo: ResearchDataFoundationRepository) -> int:
        """Use the existing governed append path, never an injected historical clock."""
        p = self.payload
        effective = _time(p["effective_at"])
        end = None if p["effective_to"] is None else _time(p["effective_to"])
        available = _time(p["available_at"])
        if "group_code" in p:
            member = PITAssetGroupMembership(
                p["group_code"],
                p["group_revision"],
                p["asset_code"],
                effective,
                end,
                available,
                p["revision_number"],
                p["source"],
                p["source_record_id"],
            )
            return repo.append_asset_group_membership(member).version_id
        observation = InvestorFlowObservation(
            p["flow_code"],
            p["definition_version"],
            p["scope_type"],
            p["scope_code"],
            effective,
            end,
            available,
            p["revision_number"],
            Decimal(p["value"]),
            InvestorFlowMeasureKind(p["measure_kind"]),
            p["unit"],
            p["frequency"],
            p["source"],
            p["source_record_id"],
            p["is_proxy"],
            p["proxy_target_actor_code"],
            p["proxy_methodology_ref"],
        )
        return repo.append_investor_flow_observation(observation).version_id


@dataclass(frozen=True)
class HistoryArchive:
    """One authorized six-table scope with immutable source identities."""

    approved_at: datetime
    expires_at: datetime
    definitions: dict[tuple[str, int], str]
    facts: dict[str, ArchivedFact]


def _decode(digest: str) -> HistoryArchive:
    if not _HEX.fullmatch(digest):
        raise ValueError("Invalid R2 fingerprint")
    raw = _file(digest + ".json", 32 * 1024 * 1024)
    importer = _file("import.pub", 32)
    witness = _file("capture.pub", 32)
    if importer == witness or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("R2 archive trust separation or fingerprint differs")
    Ed25519PublicKey.from_public_bytes(importer).verify(
        _file(digest + ".sig", 64), b"agomtradepro:r2:import:v1\x00" + raw
    )
    data = json.loads(raw)
    if (
        _encoded(data) != raw
        or set(data) != {"approved_at", "expires_at", "definitions", "captures", "facts"}
        or not all(
            isinstance(data[k], list) and 0 < len(data[k]) <= 50000
            for k in ("facts", "captures", "definitions")
        )
    ):
        raise ValueError("Invalid R2 archive layout")
    approved = _time(data["approved_at"])
    expires = _time(data["expires_at"])
    definitions: dict[tuple[str, int], str] = {}
    for table, pk, content in data["definitions"]:
        if (
            not isinstance(table, str)
            or type(pk) is not int
            or not 0 < pk < 2**63
            or not _HEX.fullmatch(content)
            or (table, pk) in definitions
        ):
            raise ValueError("Invalid R2 definition identity")
        definitions[table, pk] = content
    key = Ed25519PublicKey.from_public_bytes(witness)
    captures = [_capture(item, key) for item in data["captures"]]
    used: set[int] = set()
    facts: dict[str, ArchivedFact] = {}
    for index, item in enumerate(data["facts"]):
        n = item["capture"]
        if (
            set(item) != {"capture", "cutoff", "payload"}
            or type(n) is not int
            or not 0 <= n < len(captures)
        ):
            raise ValueError("Invalid R2 capture index")
        used.add(n)
        capture = captures[n]
        p = item["payload"]
        cutoff = _time(item["cutoff"])
        if (
            not isinstance(p, dict)
            or "source_record_id" in p
            or p["source"] != capture.source
            or type(p["revision_number"]) is not int
            or p["revision_number"] < 1
            or not capture.published <= capture.fetched <= cutoff <= approved < expires
            or not capture.published <= _time(p["available_at"]) <= cutoff
        ):
            raise ValueError("Invalid R2 availability, origin or cutoff")
        identity = f"r2:{digest}:{index}"
        facts[identity] = ArchivedFact(capture, dict(p, source_record_id=identity))
    if len(used) != len(captures):
        raise ValueError("Unused R2 archive capture")
    return HistoryArchive(approved, expires, definitions, facts)


def read_history_archive(digest: str) -> HistoryArchive:
    """Re-read both trust anchors, all signatures and original bytes on every publication check."""
    try:
        return _decode(digest)
    except (
        OSError,
        InvalidSignature,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
        OverflowError,
        RecursionError,
    ) as exc:
        raise ValueError("R2 archive unavailable or invalid") from exc
