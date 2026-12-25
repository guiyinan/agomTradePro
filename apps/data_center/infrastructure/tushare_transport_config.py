"""Tushare transport mode, endpoint validation and host-scoped proxy settings."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from shared.config.tushare import (
    TUSHARE_REQUEST_MODE_REST_PATH,
    TUSHARE_REQUEST_MODE_SDK_PATH,
    TUSHARE_REQUEST_MODE_UNIFIED_RELAY,
    TushareRequestMode,
)


def validate_tushare_request_mode(request_mode: str | None) -> TushareRequestMode:
    """Return one supported Tushare transport mode."""

    normalized = (request_mode or TUSHARE_REQUEST_MODE_SDK_PATH).strip().lower()
    if normalized == TUSHARE_REQUEST_MODE_SDK_PATH:
        return TUSHARE_REQUEST_MODE_SDK_PATH
    if normalized == TUSHARE_REQUEST_MODE_UNIFIED_RELAY:
        return TUSHARE_REQUEST_MODE_UNIFIED_RELAY
    if normalized == TUSHARE_REQUEST_MODE_REST_PATH:
        return TUSHARE_REQUEST_MODE_REST_PATH
    raise ValueError("Tushare request mode is unsupported")


def validate_tushare_http_url(http_url: str | None) -> str | None:
    """Return one credential-free HTTP(S) endpoint URL."""

    normalized = (http_url or "").strip()
    if not normalized:
        return None
    if len(normalized) > 2048 or any(ord(char) < 32 for char in normalized):
        raise ValueError("Tushare HTTP URL has invalid format")
    parsed = urlsplit(normalized)
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Tushare HTTP URL has invalid format") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Tushare HTTP URL has invalid format")
    return normalized


def append_tushare_endpoint_to_no_proxy(normalized_http_url: str | None) -> None:
    """Add a validated custom endpoint host to both NO_PROXY spellings."""

    if not normalized_http_url:
        return
    hostname = urlsplit(normalized_http_url).hostname
    if not hostname:
        return
    for variable_name in ("NO_PROXY", "no_proxy"):
        current_entries = [
            entry.strip() for entry in os.environ.get(variable_name, "").split(",") if entry.strip()
        ]
        normalized_entries = {entry.casefold() for entry in current_entries}
        if "*" in normalized_entries or hostname.casefold() in normalized_entries:
            continue
        os.environ[variable_name] = ",".join([*current_entries, hostname])
