"""Strict JSON decoding helper for the offline EVID snapshot contracts."""

from __future__ import annotations

import json
from typing import cast


class DuplicateJsonKeyError(ValueError):
    """Raised when an input JSON object repeats a key at any nesting level."""


def _object_without_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build one JSON object while preserving every key exactly once."""

    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKeyError("JSON object contains a duplicate key")
        result[key] = value
    return result


def loads_evid_json(payload: str) -> object:
    """Decode JSON while rejecting duplicate object keys at every depth."""

    return cast(object, json.loads(payload, object_pairs_hook=_object_without_duplicate_keys))


__all__ = ["DuplicateJsonKeyError", "loads_evid_json"]
