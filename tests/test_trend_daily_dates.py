"""日线窗口、盘中补齐和趋势计算的日期契约。"""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from src.core.pipeline import StockAnalysisPipeline
from src.stock_analyzer import StockTrendAnalyzer
from src.services.history_loader import _frame_to_df, _history_records


def _history() -> pd.DataFrame:
    return pd.DataFrame({
        "date": pd.bdate_range(end="2026-12-30", periods=60).strftime("%Y-%m-%d"),
        "close": range(1, 61), "high": range(2, 62), "low": range(60),
        "open": range(1, 61), "volume": 100,
    })


def test_shared_window_with_realtime_reaches_trend_analyzer() -> None:
    df = _frame_to_df(_history_records(_history().assign(date=lambda x: pd.to_datetime(x["date"]))))
    assert isinstance(df.iloc[-1]["date"], str)
    original = df.copy()
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(enable_realtime_quote=True)
    pipeline.trend_analyzer = StockTrendAnalyzer()
    quote = SimpleNamespace(price=61.0, volume=200)
    with (
        patch("src.core.pipeline.get_market_now", return_value=datetime(2026, 12, 31, 11)),
        patch("src.core.pipeline.is_market_open", return_value=True),
        patch("data_provider.ifind_daily_adapter.ifind_daily_read_scope", return_value=True),
        patch("src.services.history_loader.current_window_frame", return_value=(df, "ifind")),
    ):
        trend = pipeline._compute_trend("300398", "飞凯材料", quote)
        assert trend is not None
        assert (trend.current_price, trend.ma5, trend.ma20) == (61, 59, 51.5)
        live = pipeline._augment_historical_with_realtime(df, quote, "300398")
        assert live["date"].is_monotonic_increasing
        quote.price = 66.0
        updated = pipeline._augment_historical_with_realtime(live, quote, "300398")
        assert len(updated) == 61
        assert updated.iloc[-1]["close"] == 66
    pd.testing.assert_frame_equal(df, original)


def test_mixed_exchange_dates_sort_locally_and_exclude_invalid_rows() -> None:
    df = _history().astype({"date": object})
    df.loc[59, "date"] = pd.Timestamp("2026-12-30 00:00", tz="Asia/Shanghai")
    df.loc[58, "date"] = date(2026, 12, 29)
    df.loc[0, "date"] = "bad-date"
    df = df.iloc[::-1]
    original = df.copy()
    trend = StockTrendAnalyzer().analyze(df, "300398")
    assert (trend.current_price, trend.ma5) == (60, 58)
    assert StockTrendAnalyzer().analyze(df.tail(20), "300398").current_price == 0
    pd.testing.assert_frame_equal(df, original)


def test_same_day_update_uses_latest_day_not_duplicate_index_labels() -> None:
    df = _history().tail(3).iloc[::-1]
    df.index = [0, 0, 0]
    df.attrs["volume_unverified"] = True
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace()
    with (
        patch("src.core.pipeline.get_market_now", return_value=datetime(2026, 12, 30, 11)),
        patch("src.core.pipeline.is_market_open", return_value=True),
    ):
        updated = pipeline._augment_historical_with_realtime(df, SimpleNamespace(price=70.0), "300398")
    assert updated["close"].tolist() == [58, 59, 70]
    assert updated.attrs["volume_unverified"]
    assert df["close"].tolist() == [60, 59, 58]


def test_unusable_dates_do_not_produce_a_trend() -> None:
    df = _history()
    analyzer = StockTrendAnalyzer()
    assert analyzer.analyze(df.drop(columns="date"), "300398").current_price == 0
    for invalid in ("2026-12-31x", "now", "today", "2026"):
        assert analyzer.analyze(df.assign(date=invalid), "300398").current_price == 0


def test_agent_skips_live_fetch_when_today_precedes_older_rows() -> None:
    from src.agent.tools.analysis_tools import _merge_today_realtime_bar

    df = _history().iloc[::-1]
    with (
        patch("src.core.trading_calendar.get_market_now", return_value=datetime(2026, 12, 30, 11)),
        patch("src.agent.tools.data_tools._get_fetcher_manager") as manager,
    ):
        assert _merge_today_realtime_bar("300398", df) is df
        manager.assert_not_called()
