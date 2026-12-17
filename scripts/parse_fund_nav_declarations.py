"""Parse retained NAV data as declarations without executing provider code."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import NoReturn

_DECLARATION = re.compile(r"var[ \t]+([A-Za-z_$][A-Za-z0-9_$]*)[ \t]*=[ \t]*")
_SPACE = re.compile(r"[ \t\n\r]+")
_STRING = re.compile(r"'[^'\\\r\n\u2028\u2029]*'")


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("nav_json_duplicate_key")
    return result


def _nonfinite(_: str) -> NoReturn:
    raise ValueError("nav_json_nonfinite")


def _skip(text: str, pos: int) -> int:
    while pos < len(text):
        space = _SPACE.match(text, pos)
        if space:
            pos = space.end()
        elif text.startswith("/*", pos):
            pos = text.index("*/", pos + 2) + 2
        elif text.startswith("//", pos):
            line_end = re.compile(r"[\n\r\u2028\u2029]").search(text, pos + 2)
            pos = line_end.end() if line_end else len(text)
        else:
            break
    return pos


def _trailing_labels(text: str, pos: int) -> int:
    """Skip only the optional terminal array of simple, single-quoted labels."""
    if not text.startswith("[[", pos):
        raise ValueError("nav_label_array_invalid")
    pos += 2
    while True:
        label = _STRING.match(text, pos)
        if label is None:
            raise ValueError("nav_label_invalid")
        pos = label.end()
        if text.startswith("]]", pos):
            return pos + 2
        if text.startswith("],[", pos):
            pos += 3
        elif text.startswith(",", pos):
            pos += 1
        else:
            raise ValueError("nav_label_separator_invalid")


def nav_declaration(text: str, name: str) -> tuple[object, int, int]:
    """Return a unique JSON value and its exact offsets in a bounded capture."""
    if name not in {"fS_code", "Data_netWorthTrend"}:
        raise ValueError("nav_field_unknown")
    decoder = json.JSONDecoder(
        parse_float=Decimal, parse_constant=_nonfinite, object_pairs_hook=_unique
    )
    found: dict[str, tuple[object, int, int]] = {}
    pos = _skip(text, 0)
    while pos < len(text):
        match = _DECLARATION.match(text, pos)
        if match is None or match[1] in found or "swithSameType" in found:
            raise ValueError("nav_declaration_invalid_or_duplicate")
        key, start = match[1], match.end()
        if key == "swithSameType" and text.startswith("[['", start):
            value: object = None
            end = _trailing_labels(text, start)
        else:
            try:
                value, end = decoder.raw_decode(text, start)
            except (ValueError, RecursionError) as exc:
                raise ValueError("nav_assignment_not_json") from exc
        pos = _skip(text, end)
        if not text.startswith(";", pos):
            raise ValueError("nav_assignment_terminator_invalid")
        found[key] = value, start, end
        pos = _skip(text, pos + 1)
    if not {"fS_code", "Data_netWorthTrend"} <= found.keys():
        raise ValueError("nav_assignment_missing")
    return found[name]
