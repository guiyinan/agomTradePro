"""Shared append-only artifact and digest-sidecar writer for EVID recorders."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Final

_NAMESPACE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


class ContentAddressedArtifactError(ValueError):
    """Raised when a local EVID artifact pair is incomplete or inconsistent."""


def append_content_addressed_pair(
    root: Path, *, namespace: str, digest: str, payload: bytes
) -> tuple[Path, bool]:
    """Append or verify one immutable JSON artifact and its matching sidecar."""

    if _NAMESPACE_RE.fullmatch(namespace) is None:
        raise ContentAddressedArtifactError("artifact namespace is not canonical")
    if _SHA256_RE.fullmatch(digest) is None:
        raise ContentAddressedArtifactError("content address is not lowercase SHA-256")
    if type(payload) is not bytes or hashlib.sha256(payload).hexdigest() != digest:
        raise ContentAddressedArtifactError("content address does not match artifact bytes")

    resolved_root = root.resolve()
    artifact_dir = (resolved_root / namespace / digest[:2]).resolve()
    if resolved_root not in artifact_dir.parents:
        raise ContentAddressedArtifactError("output path escapes output root")
    artifact_path = artifact_dir / f"{digest}.json"
    sidecar_path = artifact_dir / f"{digest}.sha256"

    if artifact_path.is_symlink() or sidecar_path.is_symlink():
        raise ContentAddressedArtifactError("artifact pair must use regular files")
    artifact_exists = artifact_path.exists()
    sidecar_exists = sidecar_path.exists()
    if artifact_exists != sidecar_exists:
        raise ContentAddressedArtifactError("artifact and digest sidecar pair is incomplete")
    if artifact_exists:
        if not artifact_path.is_file() or not sidecar_path.is_file():
            raise ContentAddressedArtifactError("artifact pair must use regular files")
        if artifact_path.read_bytes() != payload:
            raise ContentAddressedArtifactError("content-addressed artifact collision")
        if sidecar_path.read_bytes() != f"{digest}\n".encode("ascii"):
            raise ContentAddressedArtifactError("content-addressed digest sidecar collision")
        return artifact_path, False

    artifact_dir.mkdir(parents=True, exist_ok=True)
    with artifact_path.open("xb") as artifact_file:
        artifact_file.write(payload)
    with sidecar_path.open("xb") as sidecar_file:
        sidecar_file.write(f"{digest}\n".encode("ascii"))
    return artifact_path, True


__all__ = ["ContentAddressedArtifactError", "append_content_addressed_pair"]
