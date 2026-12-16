"""Validate optional navigation targets for a single research snapshot."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, TypedDict, TypeGuard


class TuiResearchParams(TypedDict):
    stock_code: str


class TuiResearchProfessionalTarget(TypedDict, total=False):
    """Caller-filtered target metadata for one optional professional link."""

    screen_key: Literal["research.asset-lab"]
    action_key: Literal["equity.valuation-overview"]
    label: str


class TuiResearchNextStep(TypedDict):
    label: str
    screen_key: Literal["research.asset-lab"]
    action_key: Literal["equity.valuation-overview"]
    params: TuiResearchParams


def parse_research_target(value: object) -> TuiResearchProfessionalTarget | None:
    """Accept only the caller-filtered valuation action and its presentation label."""

    if not isinstance(value, Mapping):
        return None
    if (
        value.get("screen_key") != "research.asset-lab"
        or value.get("action_key") != "equity.valuation-overview"
    ):
        return None
    target: TuiResearchProfessionalTarget = {
        "screen_key": "research.asset-lab",
        "action_key": "equity.valuation-overview",
    }
    label = value.get("label")
    if isinstance(label, str) and label.strip():
        target["label"] = label.strip()
    return target


def build_research_next_steps(
    code: str | None,
    target: TuiResearchProfessionalTarget | None,
) -> list[TuiResearchNextStep]:
    """Build an optional valuation link for a safe canonical code and allowed target."""

    if not _is_canonical_stock_code(code) or target is None:
        return []
    screen_key = target.get("screen_key")
    action_key = target.get("action_key")
    if screen_key != "research.asset-lab" or action_key != "equity.valuation-overview":
        return []
    raw_label = target.get("label")
    label = (
        raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else "打开资产研究"
    )
    params: TuiResearchParams = {"stock_code": code}
    return [
        {
            "label": label,
            "screen_key": screen_key,
            "action_key": action_key,
            "params": params,
        }
    ]


def _is_canonical_stock_code(value: object) -> TypeGuard[str]:
    """Return whether an owner code is safe to copy into a path parameter."""

    if not isinstance(value, str) or not value or len(value) > 32 or value != value.strip():
        return False
    if value in {".", ".."}:
        return False
    if any(
        character.isspace() or ord(character) < 32 or character in "/\\?#" for character in value
    ):
        return False
    return all(character.isalnum() or character in "._*+-" for character in value)
