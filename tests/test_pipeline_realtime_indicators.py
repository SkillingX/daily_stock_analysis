# -*- coding: utf-8 -*-
"""
Issue #234 盘中实时技术指标的单元测试。

覆盖范围：
- _augment_historical_with_realtime：追加/更新逻辑和防护条件
- _compute_ma_status：均线排列文案
- _enhance_context：使用 realtime + trend_result 覆盖 today
"""

import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
from requests import Response

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from data_provider.akshare_fetcher import AkshareFetcher
from data_provider.realtime_types import UnifiedRealtimeQuote, RealtimeSource
from src.stock_analyzer import StockTrendAnalyzer, TrendAnalysisResult, TrendStatus
from src.core.pipeline import StockAnalysisPipeline


# 意图交易时段夹具的共享固定日期：真实 A 股交易日（周五），邻近用例
# 已采用同一日期。跟随 date.today() 会在周末/节假日运行时让报价
# session 过不了 #169 当日准入，正向覆盖断言误判失败。
TRADING_SESSION_DATE = date(2026, 12, 4)


def _make_realtime_quote(
    price: float = 15.72,
    open_price: float = 15.62,
    high: float = 16.29,
    low: float = 15.55,
    volume: int = 13995600,
    amount: float = None,
    change_pct: float = 0.96,
    **overrides,
) -> UnifiedRealtimeQuote:
    return UnifiedRealtimeQuote(
        code="600519",
        name="贵州茅台",
        source=RealtimeSource.TENCENT,
        price=price,
        open_price=open_price,
        high=high,
        low=low,
        volume=volume,
        amount=amount,
        change_pct=change_pct,
        **overrides,
    )


def _make_historical_df(days: int = 25, last_date: date = None) -> pd.DataFrame:
    """构造历史 OHLCV DataFrame。"""
    if last_date is None:
        last_date = date.today() - timedelta(days=1)
    dates = [last_date - timedelta(days=i) for i in range(days - 1, -1, -1)]
    base = 100.0
    data = []
    for i, d in enumerate(dates):
        close = base + i * 0.5
        data.append({
            "code": "600519",
            "date": d,
            "open": close - 0.2,
            "high": close + 0.3,
            "low": close - 0.3,
            "close": close,
            "volume": 1000000 + i * 10000,
            "amount": close * (1000000 + i * 10000),
            "pct_chg": 0.5,
            "ma5": close,
            "ma10": close - 0.1,
            "ma20": close - 0.2,
            "volume_ratio": 1.0,
        })
    return pd.DataFrame(data)


class TestAugmentHistoricalWithRealtime(unittest.TestCase):
    """_augment_historical_with_realtime 的测试。"""

    def setUp(self) -> None:
        self._db_path = os.path.join(
            os.path.dirname(__file__), "..", "data", "test_issue234.db"
        )
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        with patch.dict(os.environ, {"DATABASE_PATH": self._db_path}):
            from src.config import Config
            Config._instance = None
            self.config = Config._load_from_env()
        self.pipeline = StockAnalysisPipeline(config=self.config)

    def test_returns_unchanged_when_realtime_none(self) -> None:
        df = _make_historical_df()
        result = self.pipeline._augment_historical_with_realtime(df, None, "600519")
        self.assertIs(result, df)
        self.assertEqual(len(result), len(df))

    def test_returns_unchanged_when_price_invalid(self) -> None:
        df = _make_historical_df()
        quote = _make_realtime_quote(price=0)
        result = self.pipeline._augment_historical_with_realtime(df, quote, "600519")
        self.assertEqual(len(result), len(df))
        quote2 = MagicMock()
        quote2.price = None
        result2 = self.pipeline._augment_historical_with_realtime(df, quote2, "600519")
        self.assertEqual(len(result2), len(df))

    def test_returns_unchanged_when_df_empty(self) -> None:
        df = pd.DataFrame()
        quote = _make_realtime_quote()
        result = self.pipeline._augment_historical_with_realtime(df, quote, "600519")
        self.assertTrue(result.empty)

    def test_returns_unchanged_when_df_missing_close(self) -> None:
        df = pd.DataFrame({"date": [date.today()], "open": [100]})
        quote = _make_realtime_quote()
        result = self.pipeline._augment_historical_with_realtime(df, quote, "600519")
        self.assertEqual(len(result), 1)
        self.assertNotIn("close", result.columns)

    @patch("src.core.pipeline.get_market_now")
    @patch("src.core.pipeline.is_market_open", return_value=True)
    @patch("src.core.pipeline.get_market_for_stock", return_value="cn")
    def test_appends_row_when_last_date_before_today(
        self, _mock_market, _mock_open, mock_now
    ) -> None:
        # 固定真实 A 股交易日（2026-12-04，周五；邻近用例已采用同一日期）：
        # 意图交易时段的夹具不能跟随 date.today()——周末/节假日运行时报价
        # session 过不了 #169 当日准入，正向覆盖断言会误判失败。
        today = TRADING_SESSION_DATE
        # 固定市场时钟为 UTC 当日，使 pipeline 的 market_today 等于夹具当日，
        # 不受 get_market_now 通常使用的市场时区影响（例如 CST=UTC+8）。
        mock_now.return_value = datetime(
            today.year, today.month, today.day, 10, 0, tzinfo=timezone.utc
        )
        df = _make_historical_df(last_date=today - timedelta(days=1))
        # issue #169 起 Tencent 报价须通过当日 session 准入：给当日盘中时间。
        quote = _make_realtime_quote(
            price=15.72, provider_timestamp=f"{today.isoformat()}T07:01:00+00:00"
        )
        result = self.pipeline._augment_historical_with_realtime(df, quote, "600519")
        self.assertEqual(len(result), len(df) + 1)
        last = result.iloc[-1]
        self.assertEqual(last["close"], 15.72)
        self.assertEqual(last["date"], today)

    @patch("src.core.pipeline.get_market_now")
    @patch("src.core.pipeline.is_market_open", return_value=True)
    @patch("src.core.pipeline.get_market_for_stock", return_value="cn")
    def test_updates_last_row_when_last_date_is_today(
        self, _mock_market, _mock_open, mock_now
    ) -> None:
        # 与上一用例同一真实交易日：意图交易时段夹具不跟随 date.today()，
        # 避免周末/节假日运行时报价 session 过不了 #169 当日准入。
        today = TRADING_SESSION_DATE
        # 固定市场时钟为当日，使 last_date >= market_today，从而更新最后一行而不是追加。
        # 这可以避免 CI 在 CST 收盘后运行时出现日期边界偏移。
        mock_now.return_value = datetime(
            today.year, today.month, today.day, 10, 0, tzinfo=timezone.utc
        )
        df = _make_historical_df(last_date=today, days=25)
        df.loc[df.index[-1], "date"] = today
        quote = _make_realtime_quote(
            price=16.0, provider_timestamp=f"{today.isoformat()}T07:01:00+00:00"
        )
        result = self.pipeline._augment_historical_with_realtime(df, quote, "600519")
        self.assertEqual(len(result), len(df))
        self.assertEqual(result.iloc[-1]["close"], 16.0)


class TestComputeMaStatus(unittest.TestCase):
    """_compute_ma_status 的测试。"""

    def test_bullish_alignment(self) -> None:
        status = StockAnalysisPipeline._compute_ma_status(11, 10, 9.5, 9)
        self.assertIn("多头", status)

    def test_bearish_alignment(self) -> None:
        status = StockAnalysisPipeline._compute_ma_status(8, 9, 9.5, 10)
        self.assertIn("空头", status)

    def test_consolidation(self) -> None:
        status = StockAnalysisPipeline._compute_ma_status(10, 10, 10, 10)
        self.assertIn("震荡", status)


class TestTencentEfinanceVolumeNormalization(unittest.TestCase):
    def setUp(self) -> None:
        self.pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
        self.pipeline.config = SimpleNamespace()
        self.pipeline.search_service = None
        self.trend = TrendAnalysisResult(code="600408", ma5=3.8)
        self.quote = UnifiedRealtimeQuote(
            code="600408",
            source=RealtimeSource.TENCENT,
            price=3.8,
            volume=114_302_600,
            provider_timestamp="2026-12-04T15:00:00+08:00",
        )

    def test_tencent_adapter_date_selects_the_previous_session(self) -> None:
        fields = [""] * 88
        for index, value in {
            1: "sample", 2: "600408", 3: "3.8", 4: "3.9", 5: "3.9", 6: "1200000",
            30: "20261204135900", 33: "3.9", 34: "3.7", 35: "3.8/1200000/456000000",
            36: "1200000", 37: "45600",
        }.items():
            fields[index] = value
        response = Response()
        response.status_code = 200
        response._content = f'v_sh600408="{"~".join(fields)}";'.encode("gbk")
        with patch("data_provider.akshare_fetcher.requests.get", return_value=response):
            quote = AkshareFetcher(sleep_min=0, sleep_max=0)._get_stock_realtime_quote_tencent("600408")
        self.assertEqual(quote.provider_timestamp, "2026-12-04T13:59:00+08:00")

        now = datetime(2026, 12, 4, 14, tzinfo=ZoneInfo("Asia/Shanghai"))
        phase = {"phase": "intraday", "is_trading_day": True, "session_date": "2026-12-04"}
        context = {
            "code": "600408",
            "today": {"date": "2026-12-03", "close": 3.9, "volume": 100000, "data_source": "EfinanceFetcher"},
            "yesterday": {"date": "2026-12-02", "close": 4.0, "volume": 1500000, "data_source": "EfinanceFetcher"},
        }
        with patch("src.core.pipeline.get_market_now", return_value=now):
            enhanced = self.pipeline._enhance_context(
                context, quote, self.trend, fundamental_context={}, market_phase_context=phase,
            )
            quote.provider_timestamp = None
            without_date = self.pipeline._enhance_context(
                context, quote, self.trend, fundamental_context={}, market_phase_context=phase,
            )
        self.assertEqual(enhanced["yesterday"]["date"], "2026-12-03")
        self.assertEqual(enhanced["volume_change_ratio"], 12.0)
        self.assertNotIn("volume_change_ratio", without_date)

    def test_realtime_trend_overlay_compares_history_in_shares(self) -> None:
        frame = _make_historical_df(last_date=date(2026, 12, 3))
        frame["volume"] = 1_368_966
        frame["data_source"] = "EfinanceFetcher"
        frame.loc[frame.index[-1], ["volume", "data_source"]] = [136_896_600, "TushareFetcher"]
        frame["amount"] = 0
        for idx, volume in zip(frame.index[-3:-1], (1_368_966, 136_896_600)):
            frame.loc[idx, ["volume", "data_source", "low", "high", "amount"]] = [
                volume, "AkshareFetcher", 9, 11, 1_368_966_000,
            ]
        now = datetime(2026, 12, 4, 16, tzinfo=ZoneInfo("Asia/Shanghai"))

        with patch("src.core.pipeline.get_market_now", return_value=now), patch(
            "src.core.pipeline.is_market_open", return_value=True
        ):
            result = self.pipeline._augment_historical_with_realtime(frame, self.quote, "600408")
            ambiguous = frame.copy()
            ambiguous.loc[ambiguous.index[-2], "amount"] = 0
            without_volume = self.pipeline._augment_historical_with_realtime(ambiguous, self.quote, "600408")

        self.assertEqual(list(result["volume"].tail(6)), [136_896_600] * 5 + [114_302_600])
        self.assertEqual(frame.iloc[0]["volume"], 1_368_966)
        # 单位不明时不用整窗置 0 的哨兵：历史量保留原样，当日量不写入。
        self.assertTrue(bool(without_volume.attrs.get("volume_unverified")))
        self.assertEqual(without_volume.iloc[0]["volume"], 1_368_966)
        self.assertTrue(pd.isna(without_volume.iloc[-1]["volume"]))
        self.assertEqual(without_volume.iloc[-1]["close"], self.quote.price)
        verified_trend = StockTrendAnalyzer().analyze(result, "600408")
        self.assertIsNotNone(verified_trend.volume_ratio_5d)
        trend = StockTrendAnalyzer().analyze(without_volume, "600408")
        self.assertIsNone(trend.volume_ratio_5d)
        self.assertNotIn("缩量", trend.volume_trend)

    def test_ratio_denominator_requires_previous_completed_session(self) -> None:
        # 真实 2026-12-17 午休报价 + 两周前的缓存：分母不得取 12-04 旧 bar，
        # 必须是 quote session（12-17）的上一实际交易日（12-16）。
        lunch_quote = UnifiedRealtimeQuote(
            code="600408",
            source=RealtimeSource.TENCENT,
            price=3.7,
            volume=44_661_300,
            provider_timestamp="2026-12-17T12:04:26+08:00",
        )
        now = datetime(2026, 12, 17, 12, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
        phase = {
            "phase": "lunch_break", "is_trading_day": True,
            "session_date": "2026-12-17", "effective_daily_bar_date": "2026-12-16",
        }
        stale_context = {
            "code": "600408",
            "today": {"date": "2026-12-04", "close": 3.8, "volume": 1_143_026, "data_source": "EfinanceFetcher"},
            "yesterday": {"date": "2026-12-03", "close": 3.92, "volume": 1_368_966, "data_source": "EfinanceFetcher"},
        }
        with patch("src.core.pipeline.get_market_now", return_value=now):
            stale = self.pipeline._enhance_context(
                stale_context, lunch_quote, self.trend, fundamental_context={}, market_phase_context=phase,
            )
        self.assertNotIn("volume_change_ratio", stale)

        prev_session_context = {
            "code": "600408",
            "today": {"date": "2026-12-16", "close": 3.8, "volume": 1_368_966, "data_source": "EfinanceFetcher"},
            "yesterday": {"date": "2026-12-15", "close": 3.9, "volume": 1_200_000, "data_source": "EfinanceFetcher"},
        }
        with patch("src.core.pipeline.get_market_now", return_value=now):
            matched = self.pipeline._enhance_context(
                prev_session_context, lunch_quote, self.trend, fundamental_context={}, market_phase_context=phase,
            )
        self.assertEqual(matched["yesterday"]["date"], "2026-12-16")
        self.assertEqual(matched["volume_change_ratio"], round(44_661_300 / 136_896_600, 2))

    def test_stale_tencent_quote_does_not_overlay_next_session(self) -> None:
        # 12-17 午休报价回放到 12-18 盘中：不加 12-18 伪 bar，也不覆盖 today。
        stale_quote = UnifiedRealtimeQuote(
            code="600408",
            source=RealtimeSource.TENCENT,
            price=3.7,
            volume=44_661_300,
            provider_timestamp="2026-12-17T12:04:26+08:00",
        )
        frame = _make_historical_df(last_date=date(2026, 12, 17))
        frame["data_source"] = "EfinanceFetcher"
        now = datetime(2026, 12, 18, 13, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
        with patch("src.core.pipeline.get_market_now", return_value=now), patch(
            "src.core.pipeline.is_market_open", return_value=True
        ):
            augmented = self.pipeline._augment_historical_with_realtime(frame, stale_quote, "600408")
        self.assertEqual(len(augmented), len(frame))
        self.assertEqual(str(augmented["date"].max())[:10], "2026-12-17")
        self.assertEqual(augmented.iloc[0]["volume"], frame.iloc[0]["volume"])

        context = {
            "code": "600408",
            "today": {"date": "2026-12-17", "close": 3.84, "volume": 1_143_026, "data_source": "EfinanceFetcher"},
            "yesterday": {"date": "2026-12-16", "close": 3.9, "volume": 1_368_966, "data_source": "EfinanceFetcher"},
        }
        phase = {
            "phase": "intraday", "is_trading_day": True,
            "session_date": "2026-12-18", "effective_daily_bar_date": "2026-12-17",
        }
        with patch("src.core.pipeline.get_market_now", return_value=now):
            enhanced = self.pipeline._enhance_context(
                context, stale_quote, self.trend, fundamental_context={}, market_phase_context=phase,
            )
        self.assertEqual(enhanced["today"]["date"], "2026-12-17")
        self.assertEqual(enhanced["today"]["close"], 3.84)
        self.assertNotIn("volume_change_ratio", enhanced)

    def test_missing_and_zero_quote_volume_differ_in_augment(self) -> None:
        # 真零（停牌）照常写入；缺失（None）不伪造为零，量维度 fail closed。
        frame = _make_historical_df(last_date=date(2026, 12, 17))
        frame["data_source"] = "EfinanceFetcher"
        now = datetime(2026, 12, 18, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
        phase_stamp = "2026-12-18T02:00:00+00:00"
        zero_quote = UnifiedRealtimeQuote(
            code="600408", source=RealtimeSource.TENCENT, price=3.8,
            volume=0, provider_timestamp=phase_stamp,
        )
        missing_quote = UnifiedRealtimeQuote(
            code="600408", source=RealtimeSource.TENCENT, price=3.8,
            volume=None, provider_timestamp=phase_stamp,
        )
        with patch("src.core.pipeline.get_market_now", return_value=now), patch(
            "src.core.pipeline.is_market_open", return_value=True
        ):
            zero = self.pipeline._augment_historical_with_realtime(frame, zero_quote, "600408")
            missing = self.pipeline._augment_historical_with_realtime(frame, missing_quote, "600408")
        self.assertEqual(len(zero), len(frame) + 1)
        self.assertEqual(float(zero.iloc[-1]["volume"]), 0.0)
        self.assertEqual(len(missing), len(frame) + 1)
        self.assertTrue(pd.isna(missing.iloc[-1]["volume"]))
        self.assertTrue(bool(missing.attrs.get("volume_unverified")))
        self.assertEqual(float(missing.iloc[0]["volume"]), frame.iloc[0]["volume"])


class TestEnhanceContextRealtimeOverride(unittest.TestCase):
    """_enhance_context 使用实时行情和趋势结果覆盖 today 的测试。"""

    def setUp(self) -> None:
        self._db_path = os.path.join(
            os.path.dirname(__file__), "..", "data", "test_issue234.db"
        )
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        with patch.dict(os.environ, {"DATABASE_PATH": self._db_path}):
            from src.config import Config
            Config._instance = None
            self.config = Config._load_from_env()
        self.pipeline = StockAnalysisPipeline(config=self.config)

    @patch("src.core.pipeline.get_market_now")
    @patch("src.core.pipeline.get_market_for_stock", return_value="cn")
    def test_today_overridden_when_realtime_and_trend_exist(
        self, _mock_market, mock_now
    ) -> None:
        # 固定真实 A 股交易日（2026-12-04，邻近用例已采用）：意图交易时段
        # 夹具不跟随 date.today()，避免周末/节假日运行时正向覆盖断言失败。
        today = TRADING_SESSION_DATE
        # 固定市场时钟，使 _enhance_context 设置 enhanced['date'] == 夹具当日，
        # 不受 get_market_now 通常使用的市场时区影响（例如 CST=UTC+8）。
        mock_now.return_value = datetime(
            today.year, today.month, today.day, 10, 0, tzinfo=timezone.utc
        )
        context = {
            "code": "600519",
            "date": (today - timedelta(days=1)).isoformat(),
            "today": {"close": 15.0, "ma5": 14.8, "ma10": 14.5},
            "yesterday": {"close": 14.5, "volume": 1000000},
        }
        # issue #169：Tencent 报价须通过当日 session 准入才覆盖 today。
        quote = _make_realtime_quote(
            price=15.72,
            volume=2000000,
            provider_timestamp=f"{today.isoformat()}T07:01:00+00:00",
        )
        trend = TrendAnalysisResult(
            code="600519",
            trend_status=TrendStatus.BULL,
            ma5=15.5,
            ma10=15.2,
            ma20=14.9,
        )
        enhanced = self.pipeline._enhance_context(
            context, quote, trend, "贵州茅台"
        )
        self.assertEqual(enhanced["today"]["close"], 15.72)
        self.assertEqual(enhanced["today"]["ma5"], 15.5)
        self.assertEqual(enhanced["today"]["ma10"], 15.2)
        self.assertEqual(enhanced["today"]["ma20"], 14.9)
        self.assertIn("多头", enhanced["ma_status"])
        self.assertEqual(enhanced["date"], today.isoformat())
        self.assertEqual(enhanced["today"]["date"], today.isoformat())
        self.assertEqual(enhanced["today"]["data_source"], "realtime:tencent")
        self.assertEqual(enhanced["today"]["realtime_source"], "tencent")
        self.assertIn("price_change_ratio", enhanced)
        self.assertNotIn("volume_change_ratio", enhanced)

    @patch("src.core.pipeline.get_market_now")
    @patch("src.core.pipeline.get_market_for_stock", return_value="cn")
    def test_tencent_688691_volume_change_ratio_uses_normalized_share_volume(
        self, _mock_market, mock_now
    ) -> None:
        # 固定真实 A 股交易日（2026-12-04，邻近用例已采用）：意图交易时段
        # 夹具不跟随 date.today()，避免周末运行时报价 session 过不了当日准入。
        today = TRADING_SESSION_DATE
        mock_now.return_value = datetime(
            today.year, today.month, today.day, 10, 0, tzinfo=timezone.utc
        )
        context = {
            "code": "688691",
            "date": (today - timedelta(days=1)).isoformat(),
            "today": {
                "close": 128.46,
                "volume": 19512753,
                "amount": 2487341983,
                "date": today.isoformat(),
                "dataSource": "AkshareFetcher",
            },
            "yesterday": {
                "close": 128.46, "volume": 19512753, "amount": 2487341983,
                "low": 125.0, "high": 130.0, "data_source": "AkshareFetcher",
                "date": (today - timedelta(days=1)).isoformat(),
            },
        }
        quote = UnifiedRealtimeQuote(
            code="688691",
            name="灿芯股份",
            source=RealtimeSource.TENCENT,
            price=122.70,
            open_price=120.09,
            high=125.96,
            low=116.20,
            volume=10931723,
            amount=1327404280,
            change_pct=3.40,
            provider_timestamp=mock_now.return_value.isoformat(),
        )
        trend = TrendAnalysisResult(
            code="688691",
            trend_status=TrendStatus.BULL,
            ma5=120.014,
            ma10=119.425,
            ma20=115.8305,
        )

        enhanced = self.pipeline._enhance_context(
            context, quote, trend, "灿芯股份"
        )

        self.assertEqual(enhanced["today"]["volume"], 10931723)
        self.assertEqual(enhanced["today"]["amount"], 1327404280)
        self.assertEqual(enhanced["volume_change_ratio"], 0.56)
        self.assertEqual(enhanced["today"]["date"], today.isoformat())
        self.assertEqual(enhanced["today"]["data_source"], "realtime:tencent")
        self.assertEqual(enhanced["today"]["realtime_source"], "tencent")
        self.assertNotIn("dataSource", enhanced["today"])

    @patch("src.core.pipeline.get_market_now")
    @patch("src.core.pipeline.get_market_for_stock", return_value="cn")
    def test_realtime_metadata_and_partial_estimated_fields_are_propagated(
        self, _mock_market, mock_now
    ) -> None:
        # 固定真实 A 股交易日（2026-12-04，邻近用例已采用）：意图交易时段
        # 夹具不跟随 date.today()，避免周末运行时报价 session 过不了当日准入。
        today = TRADING_SESSION_DATE
        mock_now.return_value = datetime(
            today.year, today.month, today.day, 10, 0, tzinfo=timezone.utc
        )
        context = {
            "code": "600519",
            "date": (today - timedelta(days=1)).isoformat(),
            "today": {
                "close": 15.0,
                "amount": 999999,
                "date": (today - timedelta(days=1)).isoformat(),
                "dataSource": "AkshareFetcher",
            },
            "yesterday": {"close": 14.5, "volume": 1000000},
        }
        # provider_timestamp 必须与当日 session 一致且不超前时钟：issue #169
        # 起，前一交易日、盘前或无时间的腾讯报价不再覆盖 today。
        quote_session = today.isoformat()
        quote = _make_realtime_quote(
            price=15.72,
            amount=None,
            fetched_at=f"{quote_session}T07:01:05+00:00",
            provider_timestamp=f"{quote_session}T07:01:00+00:00",
            is_stale=False,
            stale_seconds=5,
            fallback_from="efinance",
        )
        trend = TrendAnalysisResult(
            code="600519",
            trend_status=TrendStatus.BULL,
            ma5=15.5,
            ma10=15.2,
            ma20=14.9,
        )

        enhanced = self.pipeline._enhance_context(
            context,
            quote,
            trend,
            "贵州茅台",
            market_phase_context={"is_partial_bar": True},
        )

        self.assertEqual(enhanced["realtime"]["source"], "tencent")
        self.assertEqual(enhanced["realtime"]["fetched_at"], f"{quote_session}T07:01:05+00:00")
        self.assertEqual(enhanced["realtime"]["provider_timestamp"], f"{quote_session}T07:01:00+00:00")
        self.assertIs(enhanced["realtime"]["is_stale"], False)
        self.assertEqual(enhanced["realtime"]["stale_seconds"], 5)
        self.assertEqual(enhanced["realtime"]["fallback_from"], "efinance")
        self.assertTrue(enhanced["today"]["is_partial_bar"])
        self.assertTrue(enhanced["today"]["is_estimated"])
        self.assertEqual(
            enhanced["today"]["estimated_fields"],
            ["close", "open", "high", "low", "ma5", "ma10", "ma20", "volume", "pct_chg"],
        )
        self.assertEqual(enhanced["today"]["fetched_at"], f"{quote_session}T07:01:05+00:00")
        self.assertEqual(enhanced["today"]["provider_timestamp"], f"{quote_session}T07:01:00+00:00")
        self.assertEqual(enhanced["today"]["fallback_from"], "efinance")
        self.assertNotIn("amount", enhanced["today"])
        self.assertNotIn("dataSource", enhanced["today"])

    @patch("src.core.pipeline.get_market_now")
    @patch("src.core.pipeline.get_market_for_stock", return_value="cn")
    def test_realtime_today_does_not_backfill_historical_amount_or_source(
        self, _mock_market, mock_now
    ) -> None:
        # 固定真实 A 股交易日（2026-12-04，邻近用例已采用）：意图交易时段
        # 夹具不跟随 date.today()，避免周末运行时报价 session 过不了当日准入。
        today = TRADING_SESSION_DATE
        mock_now.return_value = datetime(
            today.year, today.month, today.day, 10, 0, tzinfo=timezone.utc
        )
        context = {
            "code": "600519",
            "date": (today - timedelta(days=1)).isoformat(),
            "today": {
                "close": 15.0,
                "amount": 999999,
                "date": (today - timedelta(days=1)).isoformat(),
                "dataSource": "AkshareFetcher",
                "code": "600519",
            },
            "yesterday": {"close": 14.5, "volume": 1000000},
        }
        quote = _make_realtime_quote(
            price=15.72,
            amount=None,
            provider_timestamp=f"{today.isoformat()}T07:01:00+00:00",
        )
        trend = TrendAnalysisResult(
            code="600519",
            trend_status=TrendStatus.BULL,
            ma5=15.5,
            ma10=15.2,
            ma20=14.9,
        )

        enhanced = self.pipeline._enhance_context(
            context, quote, trend, "贵州茅台"
        )

        self.assertNotIn("amount", enhanced["today"])
        self.assertNotIn("dataSource", enhanced["today"])
        self.assertEqual(enhanced["today"]["date"], today.isoformat())
        self.assertEqual(enhanced["today"]["data_source"], "realtime:tencent")
        self.assertEqual(enhanced["today"]["code"], "600519")

    def test_enhance_context_injects_runtime_news_window_days(self) -> None:
        context = {"code": "600519", "today": {"close": 15.0}}
        enhanced = self.pipeline._enhance_context(
            context, None, None, "贵州茅台"
        )
        self.assertEqual(
            enhanced["news_window_days"],
            self.pipeline.search_service.news_window_days,
        )

    def test_today_not_overridden_when_trend_missing(self) -> None:
        context = {"code": "600519", "today": {"close": 15.0}}
        quote = _make_realtime_quote(price=15.72)
        enhanced = self.pipeline._enhance_context(
            context, quote, None, "贵州茅台"
        )
        self.assertEqual(enhanced["today"]["close"], 15.0)

    def test_today_not_overridden_when_realtime_missing(self) -> None:
        context = {"code": "600519", "today": {"close": 15.0}}
        trend = TrendAnalysisResult(code="600519", ma5=15.0, ma10=14.8, ma20=14.5)
        enhanced = self.pipeline._enhance_context(
            context, None, trend, "贵州茅台"
        )
        self.assertEqual(enhanced["today"]["close"], 15.0)

    def test_today_not_overridden_when_trend_ma_zero(self) -> None:
        """StockTrendAnalyzer 因数据不足提前返回 ma5=0.0 时，不应覆盖 today。"""
        context = {"code": "600519", "today": {"close": 15.0, "ma5": 14.8}}
        quote = _make_realtime_quote(price=15.72)
        trend = TrendAnalysisResult(code="600519")  # 默认 ma5=ma10=ma20=0.0
        enhanced = self.pipeline._enhance_context(
            context, quote, trend, "贵州茅台"
        )
        self.assertEqual(enhanced["today"]["close"], 15.0)
        self.assertEqual(enhanced["today"]["ma5"], 14.8)


if __name__ == "__main__":
    unittest.main()
