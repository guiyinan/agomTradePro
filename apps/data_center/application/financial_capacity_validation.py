"""Primitive validation and canonical hashing for financial capacity evidence."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class FinancialCapacityWorkflowError(ValueError):
    """Raised when checkpoint state cannot safely be created or resumed."""


def _canonical_sha256(payload: object) -> str:

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def _require_sha256(value: object, field_name: str) -> str:

    if type(value) is not str or _SHA256.fullmatch(value) is None:

        raise FinancialCapacityWorkflowError(f"{field_name} must be a lowercase SHA-256 digest")

    return value


def _require_token(value: object, field_name: str) -> str:

    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or len(value) > 300
        or any(character in value for character in ("\r", "\n"))
    ):

        raise FinancialCapacityWorkflowError(f"{field_name} must be a bounded token")

    return value


def _require_utc_datetime(value: object, field_name: str) -> None:
    """Require an explicit timezone-aware timestamp with a zero UTC offset."""

    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
        or value.utcoffset() != timedelta(0)
    ):
        raise FinancialCapacityWorkflowError(f"{field_name} must be a UTC-aware timestamp")
