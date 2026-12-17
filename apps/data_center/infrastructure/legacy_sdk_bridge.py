"""Data Center-owned optional provider SDK imports."""

from __future__ import annotations

import logging
from collections.abc import Callable
from importlib import import_module
from inspect import Parameter, signature
from types import ModuleType

from core.exceptions import DataFetchError

logger = logging.getLogger(__name__)


def get_akshare_module() -> ModuleType:
    """Import AKShare lazily at the Data Center infrastructure boundary."""

    return import_module("akshare")


def akshare_nav_code_parameter(fetcher: Callable[..., object]) -> str:
    """Select the installed SDK's NAV code keyword without making a trial request."""
    try:
        parameters = signature(fetcher).parameters
    except (TypeError, ValueError) as exc:
        logger.warning("AKShare NAV callable signature is unavailable")
        raise DataFetchError(
            "AKShare NAV signature unavailable", code="AKSHARE_NAV_SIGNATURE_INVALID"
        ) from exc
    for name in ("symbol", "fund"):
        if name in parameters and parameters[name].kind in (
            Parameter.POSITIONAL_OR_KEYWORD,
            Parameter.KEYWORD_ONLY,
        ):
            return name
    if any(p.kind == Parameter.VAR_KEYWORD for p in parameters.values()):
        return "symbol"
    logger.warning("AKShare NAV callable signature is unsupported")
    raise DataFetchError("AKShare NAV signature unsupported", code="AKSHARE_NAV_SIGNATURE_INVALID")


__all__ = ["akshare_nav_code_parameter", "get_akshare_module"]
