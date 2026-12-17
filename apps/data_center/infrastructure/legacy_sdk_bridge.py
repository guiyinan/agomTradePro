"""Data Center-owned optional provider SDK imports."""

from __future__ import annotations

import logging
from collections.abc import Callable
from importlib import import_module
from inspect import Parameter, signature
from types import ModuleType
from typing import Literal, Protocol, cast

from core.exceptions import DataFetchError

logger = logging.getLogger(__name__)


class _NavFrame(Protocol):
    """Only the SDK frame operations consumed by the NAV adapter."""

    @property
    def empty(self) -> bool: ...

    def to_dict(self, orient: Literal["records"]) -> list[dict[str, object]]: ...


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


def fetch_nav(module: ModuleType, fund_code: str) -> _NavFrame | None:
    """Request the NAV series once, using the installed SDK's code parameter."""
    fetcher = getattr(module, "fund_open_fund_info_em", None)
    if fetcher is None:
        return None
    key = akshare_nav_code_parameter(fetcher)
    data = fetcher(**{key: fund_code.split(".")[0], "indicator": "单位净值走势"})
    return cast("_NavFrame | None", data)


__all__ = ["akshare_nav_code_parameter", "fetch_nav", "get_akshare_module"]
