"""Protected file-backed ResearchFinancialRetainedCustody with external SHA-256 pins.

The independent controller persists RetainedResearchFinancialActivation records
once and keeps their SHA-256 pins. Every reopen reads from disk (never a memory
cache), verifies the external pin and record shape; PostgresResearchFinancialAuthority
then re-proves every DB-verifiable field on the independent connection.
"""

from __future__ import annotations

import os
import pickle
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

from apps.data_center.application.personal_research_nav_execution import _require

from .research_financial_authority import (
    ResearchFinancialRetainedCustody,
    RetainedResearchFinancialActivation,
)


class ProtectedResearchFinancialCustody(ResearchFinancialRetainedCustody):
    """Immutable on-disk custody for retained releases, NAV mandates and publisher PIDs."""

    def __init__(self, directory: Path, pins: Mapping[str, str]) -> None:
        """Bind a protected directory and external per-activation SHA-256 pins."""
        if (
            not isinstance(directory, Path)
            or not directory.is_absolute()
            or directory.is_symlink()
            or not pins
            or not all(
                isinstance(key, str)
                and key.strip() == key
                and key
                and type(value) is str
                and len(value) == 64
                and set(value) <= set("0123456789abcdef")
                for key, value in pins.items()
            )
        ):
            raise ValueError("Protected custody requires an absolute directory and SHA-256 pins")
        directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        self._directory = directory.resolve()
        self._pins: Mapping[str, str] = MappingProxyType(dict(pins))

    def save(self, record: RetainedResearchFinancialActivation) -> str:
        """Atomically persist a new custody record with fsync and return its SHA-256 pin.

        Existing records are never overwritten with different bytes.
        """
        if not isinstance(record, RetainedResearchFinancialActivation):
            raise ValueError("Protected custody only accepts retained activation records")
        record.release.__post_init__()
        body = pickle.dumps(record, protocol=5)
        digest = sha256(body).hexdigest()
        activation_id = record.release.request.activation_id
        target = self._target(activation_id)
        if target.exists():
            if target.read_bytes() != body:
                raise ValueError("Protected custody records are immutable")
            return digest
        temporary = self._directory / f".{os.getpid()}.{len(body)}.custody.tmp"
        with temporary.open("xb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        if os.name != "nt":
            fd = os.open(self._directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return digest

    def reopen(self, activation_id: str) -> RetainedResearchFinancialActivation | None:
        """Reopen from disk, verify the external SHA-256 pin and typed record identity."""
        if not isinstance(activation_id, str) or activation_id not in self._pins:
            return None
        target = self._target(activation_id)
        if not target.is_file() or target.is_symlink():
            return None
        body = target.read_bytes()
        if sha256(body).hexdigest() != self._pins[activation_id]:
            return None
        value: object = pickle.loads(body)
        if type(value) is not RetainedResearchFinancialActivation:
            return None
        if value.release.request.activation_id != activation_id:
            return None
        try:
            value.__post_init__()
        except ValueError:
            return None
        return value

    def _target(self, activation_id: str) -> Path:
        digest = sha256(activation_id.encode("utf-8")).hexdigest()
        _require(len(digest) == 64, "Custody file key digest invalid")
        return self._directory / f"{digest}.retained"


__all__ = ["ProtectedResearchFinancialCustody"]
