# -*- coding: utf-8 -*-
"""analyze_trend 盘中实时 bar 合并的离线单元测试。

覆盖 ``_merge_today_realtime_bar`` 守卫矩阵（不依赖网络/真实行情/宿主墙钟）：
- 所有用例钉住市场时钟（freeze ``get_market_now``），日期从冻结时钟推导；
- 盘中（市场本地今日）+ 实时可用 → 合并，bar 日期 == 市场本地今日；
- 市场时钟判定今日已入库 / 非交易日 / 实时失败 / price<=0 → 不合并；
- Tencent 报价的当日 session 准入与共享量单位规则（issue #169 及复审）。
"""

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote
from src.agent.tools.analysis_tools import _merge_today_realtime_bar

# 市场本地盘中时刻：2024-06-17（周一）09:40 Asia/Shanghai。
MARKET_TODAY = date(2024, 6, 17)
MARKET_PRIOR_SESSION = date(2024, 6, 14)
MARKET_INTRADAY_NOW = datetime(
    2024, 6, 17, 9, 40, tzinfo=ZoneInfo("Asia/Shanghai")
)
MARKET_POSTMARKET_NOW = datetime(
    2024, 6, 17, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai")
)


def _freeze_market_clock(now: datetime):
    """把 ``get_market_now`` 冻结到指定市场时刻（透传显式 current_time）。"""

    def _frozen(market, current_time=None):
        return current_time if current_time is not None else now

    return patch("src.core.trading_calendar.get_market_now", side_effect=_frozen)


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
    @pytest.mark.parametrize("frozen_now", [MARKET_INTRADAY_NOW, MARKET_POSTMARKET_NOW])
    def test_merges_realtime_bar_on_market_local_today(self, frozen_now):
        """盘中/收盘后（df 最后一根 = 市场本地上一交易日）→ append 市场本地今日 bar。"""
        df = _make_history_df(MARKET_PRIOR_SESSION)
        before_rows = len(df)
        before_last_close = df.iloc[-1]["close"]

        with _freeze_market_clock(frozen_now), patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.return_value = _make_quote(64.82)
            merged = _merge_today_realtime_bar("600176", df)

        assert len(merged) == before_rows + 1, "应 append 一根今日 bar"
        assert pd.Timestamp(merged.iloc[-1]["date"]).date() == MARKET_TODAY
        assert float(merged.iloc[-1]["close"]) == 64.82
        # 历史部分未被破坏
        assert float(merged.iloc[-2]["close"]) == before_last_close

    def test_stale_db_at_market_morning_still_merges_not_host_suppressed(self):
        """市场早盘（09:40）+ 库内最后一根为上一真实交易日 → 合并不被抑制。

        复审场景：宿主本地还是「昨天」时，宿主墙钟会把上一交易日库误判为
        已入库并抑制报价；市场本地时钟必须接管全部日期语义。
        """
        df = _make_history_df(MARKET_PRIOR_SESSION)
        with _freeze_market_clock(MARKET_INTRADAY_NOW), patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.return_value = _make_quote(64.82)
            merged = _merge_today_realtime_bar("600176", df)

        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["close"]) == 64.82

    def test_postmarket_no_merge(self):
        """收盘后（df 最后一根 == 市场本地今日）→ 不合并，行数不变。"""
        df = _make_history_df(MARKET_TODAY)
        before_rows = len(df)

        with _freeze_market_clock(MARKET_POSTMARKET_NOW), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            merged = _merge_today_realtime_bar("600519", df)
            # fetcher_manager 不应被调用（今日已入库，提前返回）
            mock_mgr.assert_not_called()

        assert len(merged) == before_rows
        assert pd.Timestamp(merged.iloc[-1]["date"]).date() == MARKET_TODAY

    def test_future_dated_df_no_merge(self):
        """df 最后一根日期 > 市场本地今日（异常未来数据）→ 不合并。"""
        df = _make_history_df(MARKET_TODAY + timedelta(days=1))
        with _freeze_market_clock(MARKET_INTRADAY_NOW):
            merged = _merge_today_realtime_bar("600519", df)
        assert len(merged) == len(df)

    def test_non_trading_day_no_merge(self):
        """非交易日（is_market_open=False，按市场本地日期判定）→ 不合并。"""
        df = _make_history_df(MARKET_PRIOR_SESSION)
        with _freeze_market_clock(MARKET_INTRADAY_NOW), patch(
            "src.core.trading_calendar.is_market_open", return_value=False
        ) as mock_open, patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            merged = _merge_today_realtime_bar("600176", df)
            mock_open.assert_called_once_with("cn", MARKET_TODAY)
            mock_mgr.assert_not_called()
        assert len(merged) == len(df)

    def test_nat_last_date_no_merge(self):
        """库内末根日期为 NaT/畸形 → 保守不合并。"""
        df = _make_history_df(MARKET_PRIOR_SESSION)
        df.iloc[-1, df.columns.get_loc("date")] = pd.NaT
        with _freeze_market_clock(MARKET_INTRADAY_NOW), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            merged = _merge_today_realtime_bar("600176", df)
            mock_mgr.assert_not_called()
        assert len(merged) == len(df)

    def test_realtime_failure_fallback_no_raise(self):
        """实时获取抛异常 → 不合并、不抛异常、返回原 df。"""
        df = _make_history_df(MARKET_PRIOR_SESSION)
        with _freeze_market_clock(MARKET_INTRADAY_NOW), patch(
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
        df = _make_history_df(MARKET_PRIOR_SESSION)
        with _freeze_market_clock(MARKET_INTRADAY_NOW), patch(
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
        df = _make_history_df(MARKET_PRIOR_SESSION)
        with _freeze_market_clock(MARKET_INTRADAY_NOW), patch(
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

    def test_non_tencent_missing_volume_not_fabricated_zero(self):
        """非 Tencent 报价量缺失（None）→ 当日 bar 量缺失，不伪造 0（issue #170 复审）。"""
        df = _make_history_df(MARKET_PRIOR_SESSION)
        quote = _make_quote(15.0)
        quote.volume = None
        with _freeze_market_clock(MARKET_INTRADAY_NOW), patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.return_value = quote
            merged = _merge_today_realtime_bar("600176", df)
        assert len(merged) == len(df) + 1
        assert pd.isna(merged.iloc[-1]["volume"])
        # 历史量原样保留，未与伪零混合
        assert float(merged.iloc[0]["volume"]) == 1_000_000.0


class TestMergeTodayRealtimeBarTencentAdmission:
    """Tencent 报价的当日 session 准入与量单位共用规则（issue #169）。"""

    def _history(self):
        df = _make_history_df(MARKET_PRIOR_SESSION)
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

    def _merge(self, df, quote, frozen_now=MARKET_POSTMARKET_NOW):
        # 默认冻结市场时钟为当日收盘后（postmarket），与收盘时刻的 quote
        # 语义一致；显式传盘中时刻用于准入通过的当日盘中快照。
        with _freeze_market_clock(frozen_now), patch(
            "src.core.trading_calendar.is_market_open", return_value=True
        ), patch(
            "src.core.trading_calendar.get_market_for_stock", return_value="cn"
        ), patch(
            "src.agent.tools.data_tools._get_fetcher_manager"
        ) as mock_mgr:
            mock_mgr.return_value.get_realtime_quote.return_value = quote
            return _merge_today_realtime_bar("600176", df)

    def test_completed_session_quote_merges_and_normalizes_history(self):
        df = self._history()
        quote = self._quote(f"{MARKET_TODAY.isoformat()}T07:01:00+00:00")  # 15:01+08
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert pd.Timestamp(merged.iloc[-1]["date"]).date() == MARKET_TODAY
        assert float(merged.iloc[-1]["close"]) == 64.82
        # 历史量（手）×100 归一为股，当日量原值并入。
        assert float(merged.iloc[0]["volume"]) == 100_000_000.0
        assert float(merged.iloc[-1]["volume"]) == 2_000_000.0

    def test_intraday_admitted_quote_uses_market_session_date(self):
        """盘中 09:39 的腾讯报价在市场本地当日 09:40 通过准入并并入。"""
        df = self._history()
        quote = self._quote("2024-06-17T01:39:00+00:00")  # 09:39+08
        merged = self._merge(df, quote, frozen_now=MARKET_INTRADAY_NOW)
        assert len(merged) == len(df) + 1
        assert pd.Timestamp(merged.iloc[-1]["date"]).date() == MARKET_TODAY

    def test_prior_day_and_missing_and_future_and_premarket_do_not_merge(self):
        df = self._history()
        yesterday = MARKET_PRIOR_SESSION.isoformat()
        for stamp in (
            f"{yesterday}T07:00:00+08:00",  # 前一交易日
            None,  # 时间缺失
            "not-a-time",  # 畸形
            f"{MARKET_TODAY.isoformat()}T17:00:00+08:00",  # 超前时钟
            f"{MARKET_TODAY.isoformat()}T00:30:00+08:00",  # 当日盘前
        ):
            merged = self._merge(df, self._quote(stamp))
            assert len(merged) == len(df), stamp

    def test_missing_volume_merges_without_fabricated_zero(self):
        df = self._history()
        quote = self._quote(
            f"{MARKET_TODAY.isoformat()}T07:01:00+00:00", volume=None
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
        quote = self._quote(f"{MARKET_TODAY.isoformat()}T07:01:00+00:00", volume=0)
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["volume"]) == 0.0

    def test_history_without_source_column_uses_shared_unit_evidence(self):
        """无来源列的历史行：单位核实交给共享助手的独立证据（成交额×价格区间）。"""
        df = _make_history_df(MARKET_PRIOR_SESSION)  # 无 data_source 列
        quote = self._quote(f"{MARKET_TODAY.isoformat()}T07:01:00+00:00")
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["close"]) == 64.82
        # amount/low/high 与「股」口径自洽 → 历史行单位可证实，当日量并入。
        assert float(merged.iloc[-1]["volume"]) == 2_000_000.0
        assert float(merged.iloc[0]["volume"]) == 1_000_000.0
        assert not merged.attrs.get("volume_unverified")

    def test_history_with_datasource_alias_column_qualifies_units(self):
        """``dataSource``（非 snake_case 别名）列同样参与共享单位核实。"""
        df = _make_history_df(MARKET_PRIOR_SESSION)
        df["dataSource"] = "EfinanceFetcher"
        quote = self._quote(f"{MARKET_TODAY.isoformat()}T07:01:00+00:00")
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["volume"]) == 2_000_000.0
        assert float(merged.iloc[0]["volume"]) == 100_000_000.0

    def test_unresolvable_history_units_stay_unverified(self):
        """无来源列且金额/价格区间证据不足 → 量维度不可核实，bar 原样保留。"""
        df = _make_history_df(MARKET_PRIOR_SESSION)
        df = df.drop(columns=["amount", "low", "high"])
        quote = self._quote(f"{MARKET_TODAY.isoformat()}T07:01:00+00:00")
        merged = self._merge(df, quote)
        assert len(merged) == len(df) + 1
        assert float(merged.iloc[-1]["close"]) == 64.82
        # 单位不可证实：当日量不并入，历史量不被重标。
        assert pd.isna(merged.iloc[-1]["volume"])
        assert float(merged.iloc[0]["volume"]) == 1_000_000.0
        assert bool(merged.attrs.get("volume_unverified"))
