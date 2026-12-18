# -*- coding: utf-8 -*-
"""DataFetcherManager 采纳边界的供应商量比准入投影（issue #169 复审）。

manager 在 ``_quote_needs_supplement`` / ``_merge_quote_fields`` 之前必须
把未通过当日 session 准入的 Tencent 量比按缺失处理，否则：
- 主源角色：完整报价携带未准入量比会过早停止补源，后续源的合格量比
  被挡在门外（消费端拒绝时已太晚）；
- 补充角色：未准入量比经合并直接进入锚 quote，消费端才拒绝。

测试走 manager 普通获取接口（``get_realtime_quote``），stub fetcher；
同时验证锚点价格/元数据隔离（fetcher 持有的原 quote 不被改写）与
配置顺序/停止判据不变。
"""

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from data_provider.base import DataFetcherManager
from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote


def _quote(source, *, price, volume_ratio, provider_timestamp=None, **extra):
    return UnifiedRealtimeQuote(
        code="600519",
        name="贵州茅台",
        source=source,
        price=price,
        change_pct=1.2,
        volume=1_000_000,
        amount=2.0e7,
        open_price=price - 0.5,
        high=price + 0.5,
        low=price - 1.0,
        pre_close=price - 0.2,
        turnover_rate=1.5,
        amplitude=2.0,
        pe_ratio=30.0,
        pb_ratio=8.0,
        total_mv=2.0e12,
        circ_mv=1.5e12,
        volume_ratio=volume_ratio,
        provider_timestamp=provider_timestamp,
        **extra,
    )


class _SourceRoutingFetcher:
    """按 ``source`` kwarg 分发预设报价的 AkshareFetcher 替身。"""

    name = "AkshareFetcher"
    priority = 1

    def __init__(self, results):
        self._results = results
        self.calls = []

    def get_realtime_quote(self, stock_code, source=None, **kwargs):
        self.calls.append(source)
        return self._results.get(source)


class TestManagerStripsUnadmittedTencentVolumeRatio(unittest.TestCase):
    def _manager(self, fetchers):
        return DataFetcherManager(fetchers=fetchers)

    @patch("src.config.get_config")
    def test_primary_tencent_unadmitted_ratio_falls_back_to_sina(self, mock_get_config):
        """主源角色：Tencent 完整报价 + 未准入量比 7.1 → 继续补源，采纳 Sina 1.7。"""
        mock_get_config.return_value = SimpleNamespace(
            data_source_profile="legacy",
            enable_realtime_quote=True,
            realtime_source_priority="tencent,akshare_sina,akshare_em",
            realtime_cache_ttl=None,
        )
        tencent_quote = _quote(
            RealtimeSource.TENCENT,
            price=10.5,
            volume_ratio=7.1,
            provider_timestamp=None,  # 时间缺失 → session 准入必拒
        )
        sina_quote = _quote(
            RealtimeSource.AKSHARE_SINA,
            price=10.4,
            volume_ratio=1.7,
        )
        akshare = _SourceRoutingFetcher(
            {"tencent": tencent_quote, "sina": sina_quote}
        )
        manager = self._manager([akshare])

        result = manager.get_realtime_quote("600519")

        # 配置顺序与停止判据：两源各调用一次，第三源（em）未被调用。
        self.assertEqual(akshare.calls, ["tencent", "sina"])
        self.assertIsNotNone(result)
        self.assertEqual(result.volume_ratio, 1.7)
        # 锚点价格仍是 Tencent 主源的事实。
        self.assertEqual(result.price, 10.5)
        # 记录承载独立合格补充源的出处。
        record = (result.field_meta or {}).get("volume_ratio")
        self.assertIsNotNone(record)
        self.assertEqual(record.get("source"), "akshare_sina")
        self.assertEqual(record.get("value"), 1.7)
        # fetcher 持有的原 Tencent quote 不被改写（隔离契约同 sanitize：
        # strip/enrich 都发生在副本上，原引用连 enrich 的运行时元数据也没有）。
        self.assertEqual(tencent_quote.volume_ratio, 7.1)
        self.assertIsNone(tencent_quote.fetched_at)

    @patch("src.config.get_config")
    def test_supplement_tencent_unadmitted_ratio_not_merged(self, mock_get_config):
        """补充角色：Efinance 锚缺量比，Tencent 未准入 7.1 不入锚，Sina 1.7 补上。"""
        mock_get_config.return_value = SimpleNamespace(
            data_source_profile="legacy",
            enable_realtime_quote=True,
            realtime_source_priority="efinance,tencent,akshare_sina",
            realtime_cache_ttl=None,
        )
        efinance_quote = _quote(
            RealtimeSource.EFINANCE, price=10.3, volume_ratio=None
        )
        tencent_quote = _quote(
            RealtimeSource.TENCENT,
            price=10.5,
            volume_ratio=7.1,
            provider_timestamp=None,
        )
        sina_quote = _quote(
            RealtimeSource.AKSHARE_SINA,
            price=10.4,
            volume_ratio=1.7,
        )
        efinance_fetcher = _DummyNamedFetcher("EfinanceFetcher", efinance_quote)
        akshare = _SourceRoutingFetcher(
            {"tencent": tencent_quote, "sina": sina_quote}
        )
        manager = self._manager([efinance_fetcher, akshare])

        result = manager.get_realtime_quote("600519")

        self.assertEqual(akshare.calls, ["tencent", "sina"])
        self.assertIsNotNone(result)
        self.assertEqual(result.volume_ratio, 1.7)
        self.assertEqual(result.price, 10.3)  # 锚点价格仍是 efinance
        record = (result.field_meta or {}).get("volume_ratio")
        self.assertIsNotNone(record)
        self.assertEqual(record.get("source"), "akshare_sina")
        # 原 Tencent quote 未被改写。
        self.assertEqual(tencent_quote.volume_ratio, 7.1)

    @patch("src.config.get_config")
    def test_admitted_tencent_ratio_kept_without_extra_calls(self, mock_get_config):
        """对照组：已准入的 Tencent 量比原样保留，不触发多余补源。"""
        mock_get_config.return_value = SimpleNamespace(
            data_source_profile="legacy",
            enable_realtime_quote=True,
            realtime_source_priority="tencent,akshare_sina",
            realtime_cache_ttl=None,
        )
        tencent_quote = _quote(
            RealtimeSource.TENCENT,
            price=10.5,
            volume_ratio=7.1,
            provider_timestamp="2024-06-17T01:40:00+00:00",  # 09:40+08 盘中
        )
        akshare = _SourceRoutingFetcher({"tencent": tencent_quote})
        manager = self._manager([akshare])

        # 准入判定按市场时钟：冻结到报价当日盘中（09:41+08）。
        frozen = datetime(2024, 6, 17, 9, 41, tzinfo=ZoneInfo("Asia/Shanghai"))

        def _frozen_now(market, current_time=None):
            return current_time if current_time is not None else frozen

        with patch(
            "src.core.trading_calendar.get_market_now", side_effect=_frozen_now
        ):
            result = manager.get_realtime_quote("600519")

        self.assertEqual(akshare.calls, ["tencent"])
        self.assertIsNotNone(result)
        self.assertEqual(result.volume_ratio, 7.1)


class _DummyNamedFetcher:
    def __init__(self, name, result):
        self.name = name
        self.priority = 0
        self.result = result
        self.calls = []

    def get_realtime_quote(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.result


if __name__ == "__main__":
    unittest.main()
