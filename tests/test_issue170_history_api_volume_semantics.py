# -*- coding: utf-8 -*-
"""Issue #170：历史行情 API 对有限价格与真实零量/缺失量的输出语义。

覆盖 harness replay_170 的两个 HTTP 需求（数据先经真实 BaseFetcher 清洗）：
- 收盘价无效的 K 线不出现在响应中；
- 真实零量输出 0，缺失量输出 null 且该 K 线保留。
"""

from datetime import datetime

import pandas as pd
import pytest

from data_provider.base import BaseFetcher, DataFetcherManager
from src.services.stock_service import StockService

STOCK_CODE = "600519"


class RecordedDailyFetcher(BaseFetcher):
    name = "RecordedDailyFixture"

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def _fetch_raw_data(self, stock_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        return pd.DataFrame(self._rows)

    def _normalize_data(self, raw: pd.DataFrame, stock_code: str) -> pd.DataFrame:
        return raw.rename(columns={"trade_date": "date", "last": "close", "shares": "volume"})


def _served_rows() -> list[dict]:
    dates = pd.bdate_range(end="2026-10-16", periods=36)
    closes = [10] * 29 + [11, 10, 10, float("inf"), 0, float("-inf"), None]
    volumes = [10] * 24 + [0] * 5 + [100, 0, None, 11, 11, 11, 11]
    return [
        {
            "trade_date": day,
            "last": close,
            "open": 9.5,
            "high": 10.5,
            "low": 9.0,
            "shares": vol,
            "amount": 0 if vol == 0 else (None if vol is None else 1000),
            "pct_chg": 0,
        }
        for day, close, vol in zip(dates, closes, volumes)
    ]


@pytest.fixture()
def history_payload(monkeypatch: pytest.MonkeyPatch) -> dict:
    fetcher = RecordedDailyFetcher(_served_rows())
    frame = fetcher.get_daily_data(STOCK_CODE, "2026-08-28", "2026-10-16")
    monkeypatch.setattr(
        DataFetcherManager, "get_daily_data", lambda self, code, days=30: (frame, fetcher.name)
    )
    monkeypatch.setattr(
        DataFetcherManager, "get_stock_name", lambda self, code: "贵州茅台"
    )
    return StockService().get_history_data(STOCK_CODE, days=30)


def _by_date(payload: dict) -> dict:
    return {row["date"]: row for row in payload["data"]}


def test_invalid_closes_never_reach_the_api_payload(history_payload) -> None:
    chart = _by_date(history_payload)
    invalid = {"2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16"}
    assert chart.keys().isdisjoint(invalid)


def test_zero_and_missing_volume_are_distinguishable(history_payload) -> None:
    chart = _by_date(history_payload)

    good = chart["2026-10-09"]
    assert good["close"] == pytest.approx(10.0)
    assert good["volume"] == 0
    assert good["amount"] == 0

    missing = chart["2026-10-12"]
    assert missing["close"] == pytest.approx(10.0)
    assert missing["volume"] is None
    assert missing["amount"] is None


def test_all_candles_carry_finite_prices(history_payload) -> None:
    import math

    for row in history_payload["data"]:
        for field in ("open", "high", "low", "close"):
            value = row[field]
            assert value is not None
            assert math.isfinite(value)
            assert value > 0


def test_datetime_dates_render_as_iso_strings(history_payload) -> None:
    for row in history_payload["data"]:
        assert len(row["date"]) == 10
        datetime.strptime(row["date"], "%Y-%m-%d")


def test_nonfinite_volume_outputs_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = pd.DataFrame(
        {
            "date": [datetime(2026, 10, 15), datetime(2026, 10, 16)],
            "open": [9.5, 9.5],
            "high": [10.5, 10.5],
            "low": [9.0, 9.0],
            "close": [10.0, 10.5],
            "volume": [float("inf"), 100.0],
            "amount": [None, 1000.0],
            "pct_chg": [0.0, 5.0],
        }
    )
    monkeypatch.setattr(
        DataFetcherManager, "get_daily_data", lambda self, code, days=30: (frame, "src")
    )
    monkeypatch.setattr(
        DataFetcherManager, "get_stock_name", lambda self, code: "贵州茅台"
    )

    payload = StockService().get_history_data(STOCK_CODE, days=2)
    volumes = [row["volume"] for row in payload["data"]]
    assert volumes == [None, 100.0]
