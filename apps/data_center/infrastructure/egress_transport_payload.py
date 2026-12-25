"""Decode EastMoney kline payloads for the HTTP transport."""

from __future__ import annotations

import pandas as pd  # type: ignore[import-untyped]


def _decode_eastmoney_payload(payload: object | None, symbol: str) -> pd.DataFrame:
    """Decode only the documented kline fields into AKShare-compatible columns."""

    if not isinstance(payload, dict):
        raise ValueError("payload_not_object")
    data = payload.get("data")
    if data is None:
        return pd.DataFrame()
    if not isinstance(data, dict):
        raise TypeError("data_not_object")
    klines = data.get("klines")
    if not klines:
        return pd.DataFrame()
    if not isinstance(klines, list):
        raise TypeError("klines_not_list")
    rows: list[list[str]] = []
    for item in klines:
        if not isinstance(item, str) or not item:
            continue
        fields = item.split(",")
        # EastMoney may append an undocumented field when ``f116`` is
        # requested.  The AKShare-compatible schema consumes the stable first
        # eleven kline fields and deliberately ignores that optional suffix.
        if len(fields) < 11:
            raise ValueError("kline_row_has_too_few_fields")
        rows.append(fields[:11])
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["股票代码"] = symbol
    frame.columns = [
        "日期",
        "开盘",
        "收盘",
        "最高",
        "最低",
        "成交量",
        "成交额",
        "振幅",
        "涨跌幅",
        "涨跌额",
        "换手率",
        "股票代码",
    ]
    frame["日期"] = pd.to_datetime(frame["日期"], errors="coerce").dt.date
    for field in (
        "开盘",
        "收盘",
        "最高",
        "最低",
        "成交量",
        "成交额",
        "振幅",
        "涨跌幅",
        "涨跌额",
        "换手率",
    ):
        frame[field] = pd.to_numeric(frame[field], errors="coerce")
    return frame[
        [
            "日期",
            "股票代码",
            "开盘",
            "收盘",
            "最高",
            "最低",
            "成交量",
            "成交额",
            "振幅",
            "涨跌幅",
            "涨跌额",
            "换手率",
        ]
    ]
