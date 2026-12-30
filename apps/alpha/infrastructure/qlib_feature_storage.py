"""Read and merge Qlib float32 day files against a shared calendar."""

from __future__ import annotations

from os import fstat
from pathlib import Path
from struct import Struct

import numpy as np
from numpy.typing import NDArray

from core.exceptions import DataFetchError

FEATURE_NAMES = ("open", "close", "high", "low", "factor", "volume", "change")
_FLOAT = Struct("<f")


def validate_feature_layout(folder: Path, calendar_size: int, asset_code: str) -> None:
    """Check each existing file against the calendar that originally indexed it."""
    if not folder.exists():
        return
    for feature in FEATURE_NAMES:
        path = folder / f"{feature}.day.bin"
        try:
            with path.open("rb") as stream:
                size = fstat(stream.fileno()).st_size
                header = stream.read(_FLOAT.size)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise DataFetchError(
                "Cannot read existing Qlib feature",
                code="MODEL_MARKET_LOCAL_FEATURE_INVALID",
                details={"asset_code": asset_code, "feature": feature},
            ) from exc
        records, partial = divmod(size, _FLOAT.size)
        if len(header) == _FLOAT.size and records >= 2 and not partial:
            start = float(_FLOAT.unpack(header)[0])
            if start.is_integer() and 0 <= start <= calendar_size - (records - 1):
                continue
        raise DataFetchError(
            "Existing Qlib feature is not aligned with its calendar",
            code="MODEL_MARKET_LOCAL_FEATURE_INVALID",
            details={"asset_code": asset_code, "feature": feature},
        )


def write_feature(path: Path, values: NDArray[np.float32], start_index: int) -> None:
    """Merge a new window into a day file after the whole build has passed preflight."""
    existing_start: int | None = None
    existing_values: NDArray[np.float32] = np.array([], dtype=np.float32)
    if path.exists():
        raw = np.fromfile(path, dtype="<f")
        if raw.size > 0:
            existing_start = int(raw[0])
            existing_values = raw[1:].astype(np.float32, copy=False)

    if existing_start is None:
        payload = np.hstack(([float(start_index)], values.astype(np.float32, copy=False)))
        payload.astype("<f").tofile(path)
        return

    end_index = existing_start + len(existing_values) - 1
    new_end_index = start_index + len(values) - 1
    merged_start = min(existing_start, start_index)
    merged_end = max(end_index, new_end_index)
    merged: NDArray[np.float32] = np.full(
        merged_end - merged_start + 1,
        np.nan,
        dtype=np.float32,
    )

    old_offset = existing_start - merged_start
    merged[old_offset : old_offset + len(existing_values)] = existing_values

    new_offset = start_index - merged_start
    candidate: NDArray[np.float32] = values.astype(np.float32, copy=False)
    overwrite_mask = ~np.isnan(candidate)
    merged_slice = merged[new_offset : new_offset + len(candidate)]
    merged_slice[overwrite_mask] = candidate[overwrite_mask]
    merged[new_offset : new_offset + len(candidate)] = merged_slice

    payload = np.hstack(([float(merged_start)], merged))
    payload.astype("<f").tofile(path)
