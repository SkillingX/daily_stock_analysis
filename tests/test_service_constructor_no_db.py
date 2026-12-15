# -*- coding: utf-8 -*-
"""服务构造不触碰数据库单例的回归测试（issue #141）。

覆盖：
1. AnalysisService / StockService 构造不得触发 DatabaseManager.get_instance。
2. 正常行情入口（实时 + 历史日线）在供应商边界注入 DTO 数据后的映射行为。
"""

from datetime import datetime

import pandas as pd
import pytest

from data_provider.base import DataFetcherManager
from data_provider.realtime_types import UnifiedRealtimeQuote
from src.services.analysis_service import AnalysisService
from src.services.stock_service import StockService
from src.storage import DatabaseManager


@pytest.fixture
def db_singleton_probe(monkeypatch):
    """以 DatabaseManager.get_instance 为探针，记录构造期是否触碰数据库单例。"""
    calls: list[str] = []

    def _recording_get_instance(cls):
        calls.append("get_instance")
        raise AssertionError("service constructor must not touch the db singleton")

    monkeypatch.setattr(
        DatabaseManager, "get_instance", classmethod(_recording_get_instance)
    )
    return calls


def test_analysis_service_constructor_skips_db_singleton(db_singleton_probe):
    AnalysisService()
    assert db_singleton_probe == []


def test_stock_service_constructor_skips_db_singleton(db_singleton_probe):
    StockService()
    assert db_singleton_probe == []


# ---------- 正常行情路径（供应商边界注入 DTO） ----------

STOCK_CODE = "600519"


def test_get_realtime_quote_maps_unified_dto(monkeypatch):
    quote = UnifiedRealtimeQuote(
        code=STOCK_CODE,
        name="贵州茅台",
        price=1700.5,
        change_amount=12.5,
        change_pct=0.74,
        open_price=1690.0,
        high=1710.0,
        low=1688.0,
        pre_close=1688.0,
        volume=2500000,
        amount=4250000000.0,
    )
    monkeypatch.setattr(
        DataFetcherManager, "get_realtime_quote", lambda self, code: quote
    )

    result = StockService().get_realtime_quote(STOCK_CODE)

    assert result is not None
    assert result["stock_code"] == STOCK_CODE
    assert result["stock_name"] == "贵州茅台"
    assert result["current_price"] == pytest.approx(1700.5)
    assert result["change"] == pytest.approx(12.5)
    assert result["change_percent"] == pytest.approx(0.74)
    assert result["prev_close"] == pytest.approx(1688.0)


def test_get_history_data_maps_daily_dataframe(monkeypatch):
    df = pd.DataFrame(
        {
            "date": [datetime(2024, 1, 2), datetime(2024, 1, 3)],
            "open": [1685.0, 1692.0],
            "high": [1700.0, 1705.0],
            "low": [1680.0, 1690.0],
            "close": [1695.0, 1700.0],
            "volume": [2.1e6, 2.3e6],
            "amount": [3.5e9, 3.9e9],
            "pct_chg": [0.5, 0.3],
        }
    )
    monkeypatch.setattr(
        DataFetcherManager,
        "get_daily_data",
        lambda self, code, days=30: (df, "akshare"),
    )
    monkeypatch.setattr(
        DataFetcherManager, "get_stock_name", lambda self, code: "贵州茅台"
    )

    result = StockService().get_history_data(STOCK_CODE, days=2)

    assert result["stock_code"] == STOCK_CODE
    assert result["stock_name"] == "贵州茅台"
    assert [row["date"] for row in result["data"]] == ["2024-01-02", "2024-01-03"]
    assert result["data"][0]["close"] == pytest.approx(1695.0)
    assert result["data"][1]["change_percent"] == pytest.approx(0.3)
