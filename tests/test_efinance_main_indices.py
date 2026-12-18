import os
import sys
import time
import types
import unittest
from contextlib import contextmanager
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import data_provider.efinance_fetcher as efinance_fetcher
from data_provider.efinance_fetcher import EfinanceFetcher
from data_provider.realtime_types import CircuitBreaker, get_realtime_circuit_breaker


class TestEfinanceMainIndices(unittest.TestCase):
    def test_get_main_indices_prefers_jinkai_column_for_open_price(self):
        fetcher = EfinanceFetcher()
        fake_df = pd.DataFrame(
            {
                "股票代码": ["000001"],
                "最新价": [3200.0],
                "涨跌幅": [0.63],
                "涨跌额": [20.0],
                "今开": [3188.0],
                "开盘": [0.0],
                "最高": [3215.0],
                "最低": [3170.0],
                "成交量": [123456789],
                "成交额": [9876543210.0],
                "振幅": [1.2],
            }
        )
        fake_efinance = types.SimpleNamespace(
            stock=types.SimpleNamespace(get_realtime_quotes=lambda *args, **kwargs: fake_df)
        )

        with patch.dict(sys.modules, {"efinance": fake_efinance}):
            with patch.object(fetcher, "_set_random_user_agent", return_value=None), patch.object(
                fetcher, "_enforce_rate_limit", return_value=None
            ):
                data = fetcher.get_main_indices(region="cn")

        self.assertIsNotNone(data)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["code"], "sh000001")
        self.assertEqual(data[0]["name"], "上证指数")
        self.assertAlmostEqual(data[0]["open"], 3188.0)
        self.assertAlmostEqual(data[0]["current"], 3200.0)

    def test_get_main_indices_falls_back_to_kaipan_when_jinkai_is_missing(self):
        fetcher = EfinanceFetcher()
        fake_df = pd.DataFrame(
            {
                "股票代码": ["000001"],
                "最新价": [3200.0],
                "涨跌幅": [0.63],
                "涨跌额": [20.0],
                "今开": [""],
                "开盘": [3186.0],
                "最高": [3215.0],
                "最低": [3170.0],
                "成交量": [123456789],
                "成交额": [9876543210.0],
                "振幅": [1.2],
            }
        )
        fake_efinance = types.SimpleNamespace(
            stock=types.SimpleNamespace(get_realtime_quotes=lambda *args, **kwargs: fake_df)
        )

        with patch.dict(sys.modules, {"efinance": fake_efinance}):
            with patch.object(fetcher, "_set_random_user_agent", return_value=None), patch.object(
                fetcher, "_enforce_rate_limit", return_value=None
            ):
                data = fetcher.get_main_indices(region="cn")

        self.assertIsNotNone(data)
        self.assertEqual(len(data), 1)
        self.assertAlmostEqual(data[0]["open"], 3186.0)


class TestEfinanceEmptySnapshotRecovery(unittest.TestCase):
    """issue #167：空快照不成为成功缓存，TTL 内 caller 可见恢复。

    验收 seam（caller-visible）：空→有效、有效缓存命中、强制刷新绕过、
    持续空值按既有次序降级。统计行级校验归 issue #171，此处不覆盖。
    """

    def setUp(self):
        self._saved_realtime_cache = dict(efinance_fetcher._realtime_cache)
        self._saved_etf_cache = dict(efinance_fetcher._etf_realtime_cache)
        efinance_fetcher._realtime_cache.update({"data": None, "timestamp": 0, "ttl": 600})
        efinance_fetcher._etf_realtime_cache.update({"data": None, "timestamp": 0, "ttl": 600})
        get_realtime_circuit_breaker().reset()

    def tearDown(self):
        efinance_fetcher._realtime_cache.update(self._saved_realtime_cache)
        efinance_fetcher._etf_realtime_cache.update(self._saved_etf_cache)
        get_realtime_circuit_breaker().reset()

    # -- fixtures -----------------------------------------------------

    @staticmethod
    def _valid_stock_snapshot():
        """模拟 ef.stock.get_realtime_quotes 的全量快照行（列形与真实返回一致）。"""
        return pd.DataFrame(
            {
                "股票代码": ["600519"],
                "股票名称": ["贵州茅台"],
                "最新价": [1500.0],
                "涨跌幅": [1.5],
                "涨跌额": [22.0],
                "昨收": [1490.0],
                "成交量": [1000],
                "成交额": [1_500_000.0],
            }
        )

    @staticmethod
    def _valid_etf_snapshot():
        return pd.DataFrame(
            {
                "股票代码": ["510300"],
                "股票名称": ["沪深300ETF"],
                "最新价": [4.0],
                "涨跌幅": [0.5],
                "涨跌额": [0.02],
                "成交量": [1000],
                "成交额": [100_000.0],
            }
        )

    @staticmethod
    def _scripted_sdk(responses):
        """按调用序返回 responses（用尽后重复最后一个），并记录调用。"""
        calls = []

        def get_realtime_quotes(*args, **kwargs):
            calls.append((args, kwargs))
            index = min(len(calls) - 1, len(responses) - 1)
            return responses[index]

        fake_efinance = types.SimpleNamespace(
            stock=types.SimpleNamespace(get_realtime_quotes=get_realtime_quotes)
        )
        return fake_efinance, calls

    @staticmethod
    def _forbid_sdk_call():
        def get_realtime_quotes(*args, **kwargs):
            raise AssertionError("TTL 内不应再次调用 SDK")

        return types.SimpleNamespace(
            stock=types.SimpleNamespace(get_realtime_quotes=get_realtime_quotes)
        )

    @contextmanager
    def _call_through(self, fake_efinance):
        # 仅注入 SDK 传输 stub；真实限速/UA 逻辑在 sleep_min=sleep_max=0 下
        # 零休眠、零出站，无需 no-op 替身
        with patch.dict(sys.modules, {"efinance": fake_efinance}):
            yield

    # -- seam: empty -> valid within TTL ------------------------------

    def test_stock_quote_recovers_from_empty_snapshot_within_ttl(self):
        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        # None 与空 DataFrame 两种空响应形式均走同一提前退出路径
        fake_efinance, calls = self._scripted_sdk(
            [pd.DataFrame(), None, self._valid_stock_snapshot()]
        )

        with self._call_through(fake_efinance):
            self.assertIsNone(fetcher.get_realtime_quote("600519"))
            self.assertIsNone(efinance_fetcher._realtime_cache["data"])
            self.assertIsNone(fetcher.get_realtime_quote("600519"))
            self.assertIsNone(efinance_fetcher._realtime_cache["data"])

            quote = fetcher.get_realtime_quote("600519")

        self.assertEqual(len(calls), 3)
        self.assertIsNotNone(quote)
        self.assertEqual(quote.code, "600519")
        self.assertEqual(quote.price, 1500.0)
        self.assertIsNotNone(efinance_fetcher._realtime_cache["data"])

    def test_stale_empty_cache_snapshot_is_re_read_within_ttl(self):
        """存量空缓存（时间戳仍新鲜）不得命中：读取 guard 触发重新取数恢复。"""
        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        efinance_fetcher._realtime_cache["data"] = pd.DataFrame()
        efinance_fetcher._realtime_cache["timestamp"] = time.time()
        fake_efinance, calls = self._scripted_sdk([self._valid_stock_snapshot()])

        with self._call_through(fake_efinance):
            quote = fetcher.get_realtime_quote("600519")

        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(quote)
        self.assertEqual(quote.price, 1500.0)

    # -- seam: populated cache hit ------------------------------------

    def test_populated_stock_cache_hits_within_ttl_without_sdk_call(self):
        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        efinance_fetcher._realtime_cache["data"] = self._valid_stock_snapshot()
        efinance_fetcher._realtime_cache["timestamp"] = time.time()

        with self._call_through(self._forbid_sdk_call()):
            quote = fetcher.get_realtime_quote("600519")

        self.assertIsNotNone(quote)
        self.assertEqual(quote.price, 1500.0)

    # -- seam: ETF delegation, empty -> valid within TTL --------------

    def test_etf_quote_recovers_from_empty_snapshot_within_ttl(self):
        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        # None 与空 DataFrame 两种空响应形式均走同一提前退出路径
        fake_efinance, calls = self._scripted_sdk(
            [pd.DataFrame(), None, self._valid_etf_snapshot()]
        )

        with self._call_through(fake_efinance):
            self.assertIsNone(fetcher.get_realtime_quote("510300"))
            self.assertIsNone(efinance_fetcher._etf_realtime_cache["data"])
            self.assertIsNone(fetcher.get_realtime_quote("510300"))
            self.assertIsNone(efinance_fetcher._etf_realtime_cache["data"])

            quote = fetcher.get_realtime_quote("510300")

        self.assertEqual(len(calls), 3)
        # ETF 走专用委托通道（显式 ['ETF'] 参数），非股票全量接口
        self.assertEqual(calls[0][0], (["ETF"],))
        self.assertIsNotNone(quote)
        self.assertEqual(quote.code, "510300")
        self.assertEqual(quote.price, 4.0)

    def test_etf_populated_cache_hits_within_ttl_without_sdk_call(self):
        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        efinance_fetcher._etf_realtime_cache["data"] = self._valid_etf_snapshot()
        efinance_fetcher._etf_realtime_cache["timestamp"] = time.time()

        with self._call_through(self._forbid_sdk_call()):
            quote = fetcher.get_realtime_quote("510300")

        self.assertIsNotNone(quote)
        self.assertEqual(quote.price, 4.0)

    # -- seam: market stats, empty -> valid, shared A-share cache -----

    def test_market_stats_recovers_and_shares_cache_with_stock_quote(self):
        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        fake_efinance, calls = self._scripted_sdk(
            [pd.DataFrame(), pd.DataFrame(), self._valid_stock_snapshot()]
        )

        with self._call_through(fake_efinance):
            # 持续空值阶段：两个 caller 均降级，且各自重新取数（无缓存投毒）
            self.assertIsNone(fetcher.get_market_stats())
            self.assertIsNone(efinance_fetcher._realtime_cache["data"])
            self.assertIsNone(fetcher.get_realtime_quote("600519"))
            self.assertEqual(len(calls), 2)

            # 有效快照后 stock quote 恢复并写入共享 A 股缓存
            quote = fetcher.get_realtime_quote("600519")
            self.assertIsNotNone(quote)

            # market stats 从共享缓存命中恢复，TTL 内不再触发 SDK
            stats = fetcher.get_market_stats()

        self.assertEqual(len(calls), 3)
        self.assertIsNotNone(stats)
        self.assertEqual(stats["up_count"], 1)
        self.assertEqual(stats["down_count"], 0)
        self.assertAlmostEqual(stats["total_amount"], 0.015)

    # -- seam: forced refresh bypass ----------------------------------

    def test_forced_refresh_bypasses_cache_and_retains_valid_cache_on_empty(self):
        from data_provider.mx_data_adapter import financial_refresh

        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        valid_df = self._valid_stock_snapshot()
        efinance_fetcher._realtime_cache["data"] = valid_df.copy()
        efinance_fetcher._realtime_cache["timestamp"] = time.time()

        token = financial_refresh.set(("600519", "refresh-1"))
        fake_efinance, calls = self._scripted_sdk([pd.DataFrame()])
        try:
            with self._call_through(fake_efinance):
                # bypass 生效：缓存有效仍触发 SDK；空结果返回 None
                self.assertIsNone(fetcher.get_realtime_quote("600519"))
            self.assertEqual(len(calls), 1)
            # 空 forced fetch 不得覆盖先前有效缓存
            pd.testing.assert_frame_equal(
                efinance_fetcher._realtime_cache["data"], valid_df
            )
        finally:
            financial_refresh.reset(token)

        # bypass 撤销后回到 TTL 内缓存命中，不触发 SDK
        with self._call_through(self._forbid_sdk_call()):
            quote = fetcher.get_realtime_quote("600519")
        self.assertIsNotNone(quote)
        self.assertEqual(quote.price, 1500.0)

    # -- seam: persistently empty degradation -------------------------

    def test_half_open_empty_probe_stays_open_then_valid_after_cooldown_closes(self):
        from data_provider import realtime_types

        breaker = get_realtime_circuit_breaker()
        # 历史连续失败达到阈值（threshold=3）→ OPEN
        for _ in range(3):
            breaker.record_failure("efinance", "timeout")

        class _Clock:
            def __init__(self, start: float):
                self.now = start

            def time(self) -> float:
                return self.now

            def advance(self, seconds: float) -> None:
                self.now += seconds

        clock = _Clock(time.time())
        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        fake_efinance, calls = self._scripted_sdk(
            [pd.DataFrame(), self._valid_stock_snapshot()]
        )

        with patch.object(
            realtime_types, "time", types.SimpleNamespace(time=clock.time)
        ):
            with self._call_through(fake_efinance):
                # OPEN 且未过冷却：公共入口直接降级，零出站
                self.assertIsNone(fetcher.get_realtime_quote("600519"))
                self.assertEqual(len(calls), 0)

                # 冷却完成进入半开：一次 SDK 探测返回空快照，
                # 不得结算为成功或失败，应退回 OPEN 重新冷却
                clock.advance(301)
                self.assertIsNone(fetcher.get_realtime_quote("600519"))
                self.assertEqual(
                    breaker.get_status()["efinance"], CircuitBreaker.OPEN
                )
                self.assertEqual(len(calls), 1)

                # 再次冷却后半开探测返回有效快照 → 恢复 CLOSED
                clock.advance(301)
                quote = fetcher.get_realtime_quote("600519")

        self.assertEqual(breaker.get_status()["efinance"], CircuitBreaker.CLOSED)
        self.assertEqual(len(calls), 2)
        self.assertIsNotNone(quote)
        self.assertEqual(quote.price, 1500.0)

    def test_persistently_empty_snapshot_degrades_and_manager_falls_back(self):
        from data_provider.base import DataFetcherManager
        from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote

        fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
        fake_efinance, calls = self._scripted_sdk([pd.DataFrame()])

        backup_quote = UnifiedRealtimeQuote(
            code="600519",
            name="回退源行情",
            source=RealtimeSource.AKSHARE_EM,
            price=10.0,
            change_pct=1.0,
        )
        backup_stats = {
            "up_count": 3,
            "down_count": 1,
            "flat_count": 0,
            "limit_up_count": 0,
            "limit_down_count": 0,
            "total_amount": 4.0,
        }
        backup_calls = []

        def backup_realtime_quote(code, **kwargs):
            backup_calls.append(code)
            return backup_quote

        def backup_market_stats(**kwargs):
            backup_calls.append("market_stats")
            return backup_stats

        # 次序确定性：backup 严格排在 efinance 之后，不受 EFINANCE_PRIORITY 环境影响
        backup = types.SimpleNamespace(
            name="AkshareFetcher",
            priority=fetcher.priority + 1,
            get_realtime_quote=backup_realtime_quote,
            get_market_stats=backup_market_stats,
        )
        manager = DataFetcherManager(fetchers=[fetcher, backup])

        # manager 调用也在 SDK stub 上下文内，efinance 持续返回空快照
        with self._call_through(fake_efinance):
            # 每次调用都重新取数：空快照不阻塞后续恢复
            self.assertIsNone(fetcher.get_realtime_quote("600519"))
            self.assertIsNone(fetcher.get_realtime_quote("600519"))
            self.assertEqual(len(calls), 2)
            self.assertIsNone(fetcher.get_realtime_quote("510300"))
            self.assertIsNone(fetcher.get_market_stats())
            self.assertEqual(len(calls), 4)

            with patch("src.config.get_config") as mock_get_config:
                mock_get_config.return_value = types.SimpleNamespace(
                    data_source_profile="legacy",
                    enable_realtime_quote=True,
                    realtime_source_priority="efinance,akshare_em",
                    realtime_cache_ttl=600,
                    enable_eastmoney_patch=False,
                    tickflow_api_key=None,
                )
                quote = manager.get_realtime_quote("600519")
                stats = manager.get_market_stats()

        # 精确次序：manager 两条路径均先由 efinance 实际取数（空→None），backup 后补位
        self.assertEqual(len(calls), 6)
        self.assertEqual(backup_calls, ["600519", "market_stats"])
        self.assertIsNotNone(quote)
        self.assertEqual(quote.source, RealtimeSource.AKSHARE_EM)
        self.assertEqual(quote.price, 10.0)
        self.assertEqual(stats, backup_stats)


if __name__ == "__main__":
    unittest.main()
