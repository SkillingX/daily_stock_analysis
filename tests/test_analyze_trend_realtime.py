# -*- coding: utf-8 -*-
"""analyze_trend 盘中实时 bar 合并的离线单元测试。

覆盖 ``_merge_today_realtime_bar`` 守卫矩阵（不依赖网络/真实行情）：
- 盘中 + df 最后一根 < today + 实时可用 → 合并，current_price == 实时价。
- 收盘后（df 最后一根 == today）→ 不合并（零回归核心断言）。
- 非交易日 → 不合并。
- 实时失败 / price<=0 → 不合并、不抛异常、返回原 df。
- df 为空 → 原样返回。
"""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote
from src.agent.tools.analysis_tools import _merge_today_realtime_bar


def _make_history_df(last_date: date, rows: int = 30, base_close: float = 10.0) -> pd.DataFrame:
    """构造历史日线 df，最后一根日期为 last_date，列结构对齐 load_history_df。"""
    dates = [last_date - timedelta(days=rows - 1 - i) for i in range(rows)]
    return pd.DataFrame(
        {
            "date": pd.to_datetime(dates),
            "open": [base_close] * rows,
            "high": [base_close + 0.5] * rows,
            "low": [base_close - 0.5] * rows,
            "close": [base_close + i * 0.01 for i in range(rows)],  # 递增，末值=base_close+(rows-1)*0.01
            "volume": [1000000.0] * rows,
            "amount": [1.0e7] * rows,
            "pct_chg": [0.5] * rows,
            "ma5": [base_close] * rows,
            "ma10": [base_close] * rows,
            "ma20": [base_close] * rows,
            "volume_ratio": [1.0] * rows,
        }
    )


def _make_quote(price: float = 12.34) -> SimpleNamespace:
    """构造一个轻量 realtime quote（字段对齐 UnifiedRealtimeQuote 用法）。"""
    return SimpleNamespace(
        price=price,
        open_price=11.0,
        high=12.5,
        low=10.8,
        volume=2000000,
        amount=2.4e7,
        change_pct=8.5,
    )


class TestMergeTodayRealtimeBar:
    today = date.today()

    def test_intraday_merges_realtime_bar(self):
        """盘中（df 最后一根 = 昨天）+ 实时可用 → append 今日 bar，current_price=实时价。"""
        df = _make_history_df(self.today - timedelta(days=1))  # 昨日收盘
        before_rows = len(df)
        before_last_close = df.iloc[-1]["close"]

        with patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.return_value = _make_quote(64.82)
            merged = _merge_today_realtime_bar("600176", df)

        assert len(merged) == before_rows + 1, "应 append 一根今日 bar"
        assert pd.Timestamp(merged.iloc[-1]["date"]).date() == self.today
        assert float(merged.iloc[-1]["close"]) == 64.82
        # 历史部分未被破坏
        assert float(merged.iloc[-2]["close"]) == before_last_close

    def test_postmarket_no_merge(self):
        """收盘后（df 最后一根 == today）→ 不合并，行数不变（零回归核心断言）。"""
        df = _make_history_df(self.today)
        before_rows = len(df)

        with patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            merged = _merge_today_realtime_bar("600519", df)
            # fetcher_manager 不应被调用（今日已入库，提前返回）
            mock_mgr.assert_not_called()

        assert len(merged) == before_rows
        assert pd.Timestamp(merged.iloc[-1]["date"]).date() == self.today

    def test_future_dated_df_no_merge(self):
        """df 最后一根日期 > today（异常未来数据）→ 不合并。"""
        df = _make_history_df(self.today + timedelta(days=1))
        merged = _merge_today_realtime_bar("600519", df)
        assert len(merged) == len(df)

    def test_non_trading_day_no_merge(self):
        """非交易日（is_market_open=False）→ 不合并。"""
        df = _make_history_df(self.today - timedelta(days=1))
        with patch(
            "src.core.trading_calendar.is_market_open", return_value=False
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            merged = _merge_today_realtime_bar("600176", df)
            mock_mgr.assert_not_called()
        assert len(merged) == len(df)

    def test_realtime_failure_fallback_no_raise(self):
        """实时获取抛异常 → 不合并、不抛异常、返回原 df。"""
        df = _make_history_df(self.today - timedelta(days=1))
        with patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.side_effect = RuntimeError("net down")
            merged = _merge_today_realtime_bar("600176", df)  # 不应抛异常
        assert len(merged) == len(df)

    @pytest.mark.parametrize("bad_quote", [None, SimpleNamespace(price=None), SimpleNamespace(price=0)])
    def test_invalid_price_no_merge(self, bad_quote):
        """price 为 None / 0 → 不合并。"""
        df = _make_history_df(self.today - timedelta(days=1))
        with patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.return_value = bad_quote
            merged = _merge_today_realtime_bar("600176", df)
        assert len(merged) == len(df)

    def test_empty_df_passthrough(self):
        """df 为空 → 原样返回（不抛异常）。"""
        assert _merge_today_realtime_bar("600519", None) is None
        empty = pd.DataFrame()
        result = _merge_today_realtime_bar("600519", empty)
        assert result is empty

    def test_merged_bar_columns_aligned(self):
        """合并后的今日 bar 只含 df 已有列，缺失列自动 NaN（不破坏 df 结构）。"""
        df = _make_history_df(self.today - timedelta(days=1))
        with patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.return_value = _make_quote(15.0)
            merged = _merge_today_realtime_bar("600176", df)
        # 列集合不变
        assert set(merged.columns) == set(df.columns)
        # 最后一根的 OHLC 来自实时行情
        last = merged.iloc[-1]
        assert float(last["close"]) == 15.0
        assert float(last["high"]) == 12.5


class TestMergeTodayRealtimeBarTencentAdmission:
    """Tencent 报价的当日 session 准入与量单位共用规则（issue #169）。"""

    today = date.today()

    def _history(self):
        df = _make_history_df(self.today - timedelta(days=1))
        df["data_source"] = "EfinanceFetcher"
        return df

    def _quote(self, provider_timestamp, volume=2_000_000):
        return UnifiedRealtimeQuote(
            code="600176",
            source=RealtimeSource.TENCENT,
            price=64.82,
            open_price=63.0,
            high=65.4,
            low=62.7,
            volume=volume,
            amount=2.4e7,
            change_pct=2.9,
            provider_timestamp=provider_timestamp,
        )

    def _merge(self, df, quote):
        # 冻结市场时钟为当日收盘后（postmarket），与收盘时刻的 quote 语义一致。
        frozen = datetime.combine(
            self.today, datetime.min.time(), tzinfo=ZoneInfo("Asia/Shanghai")
        ).replace(hour=16)

        def _frozen_now(market, current_time=None):
            # 透传 quote 自带时间给 phase 推断，仅冻结"现在"。
            return current_time if current_time is not None else frozen

        with patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.core.trading_calendar.get_market_now", side_effect=_frozen_now
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.return_value = quote
            return _merge_today_realtime_bar("600176", df)

    def test_admitted_intraday_quote_merges_and_normalizes_history(self):
        df = self._history()
        quote = self._quote(f"{self.today.isoformat()}T07:01:00+00:00")
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["close"]) == 64.82
        # 历史量（手）×100 归一为股，当日量原值并入。
        assert float(merged.iloc[0]["volume"]) == 100_000_000.0
        assert float(merged.iloc[-1]["volume"]) == 2_000_000.0

    def test_prior_day_and_missing_and_future_and_premarket_do_not_merge(self):
        df = self._history()
        yesterday = (self.today - timedelta(days=1)).isoformat()
        for stamp in (
            f"{yesterday}T07:00:00+08:00",  # 前一交易日
            None,  # 时间缺失
            "not-a-time",  # 畸形
            f"{self.today.isoformat()}T17:00:00+08:00",  # 超前时钟
            f"{self.today.isoformat()}T00:30:00+08:00",  # 当日盘前
        ):
            merged = self._merge(df, self._quote(stamp))
            assert len(merged) == len(df), stamp

    def test_missing_volume_merges_without_fabricated_zero(self):
        df = self._history()
        quote = self._quote(
            f"{self.today.isoformat()}T07:01:00+00:00", volume=None
        )
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["close"]) == 64.82
        assert pd.isna(merged.iloc[-1]["volume"])
        # 历史量保持原样，不与当日量混合成单位不明的列。
        assert float(merged.iloc[0]["volume"]) == 1_000_000.0
        # 公共工具输出证明：attrs 哨兵让量比/量能指标输出 null 而非 NaN 数值。
        assert bool(merged.attrs.get("volume_unverified"))
        from src.stock_analyzer import StockTrendAnalyzer

        trend = StockTrendAnalyzer().analyze(merged, "600176")
        assert trend.volume_ratio_5d is None
        assert trend.volume_trend == "成交量数据无法核实"

    def test_genuine_zero_volume_is_kept(self):
        df = self._history()
        quote = self._quote(f"{self.today.isoformat()}T07:01:00+00:00", volume=0)
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["volume"]) == 0.0

    def test_history_without_source_column_skips_volume_overlay(self):
        df = _make_history_df(self.today - timedelta(days=1))
        quote = self._quote(f"{self.today.isoformat()}T07:01:00+00:00")
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["close"]) == 64.82
        # 来源/单位未建立：当日量不并入，历史 bar 原样。
        assert pd.isna(merged.iloc[-1]["volume"])
        assert float(merged.iloc[0]["volume"]) == 1_000_000.0
