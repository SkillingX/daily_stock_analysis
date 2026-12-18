# -*- coding: utf-8 -*-
"""Tests for market strategy blueprints."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.core.market_strategy import get_market_strategy_blueprint
from src.market_analyzer import MarketAnalyzer, MarketOverview


class TestMarketStrategyBlueprint(unittest.TestCase):
    """Validate CN/US strategy blueprint basics."""

    def test_cn_blueprint_contains_action_framework(self):
        blueprint = get_market_strategy_blueprint("cn")
        block = blueprint.to_prompt_block()

        self.assertIn("A股市场三段式复盘策略", block)
        self.assertIn("Action Framework", block)
        self.assertIn("进攻", block)

    def test_us_blueprint_contains_regime_strategy(self):
        blueprint = get_market_strategy_blueprint("us")
        block = blueprint.to_prompt_block()

        self.assertIn("US Market Regime Strategy", block)
        self.assertIn("Risk-on", block)
        self.assertIn("Macro & Flows", block)


class TestMarketAnalyzerStrategyPrompt(unittest.TestCase):
    """Validate strategy section is injected into prompt/report."""

    def test_cn_prompt_contains_strategy_plan_section(self):
        analyzer = MarketAnalyzer(region="cn")
        prompt = analyzer._build_review_prompt(MarketOverview(date="2026-02-24"), [])

        self.assertIn("明日交易计划", prompt)
        self.assertIn("A股市场三段式复盘策略", prompt)

    def test_us_prompt_contains_strategy_plan_section(self):
        with patch("src.market_analyzer.get_config", return_value=SimpleNamespace(report_language="en")):
            analyzer = MarketAnalyzer(region="us")

        prompt = analyzer._build_review_prompt(MarketOverview(date="2026-02-24"), [])

        self.assertIn("Strategy Plan", prompt)
        self.assertIn("US Market Regime Strategy", prompt)

    def test_us_prompt_localizes_strategy_markdown_when_report_language_is_zh(self):
        with patch("src.market_analyzer.get_config", return_value=SimpleNamespace(report_language="zh")):
            analyzer = MarketAnalyzer(region="us")

        prompt = analyzer._build_review_prompt(MarketOverview(date="2026-02-24"), [])

        self.assertIn("美股市场", prompt)
        self.assertNotIn("US Market Regime Strategy", prompt)
        self.assertNotIn("Strategy Blueprint", prompt)
        self.assertIn("风险偏好", prompt)

    def test_cn_prompt_uses_english_shell_when_report_language_is_en(self):
        with patch("src.market_analyzer.get_config", return_value=SimpleNamespace(report_language="en")):
            analyzer = MarketAnalyzer(region="cn")

        prompt = analyzer._build_review_prompt(MarketOverview(date="2026-02-24"), [])

        self.assertIn("# Today's Market Data", prompt)
        self.assertIn("### 1. Market Summary", prompt)
        self.assertIn("A-share Three-Phase Recap Strategy", prompt)
        self.assertNotIn("### 一、市场总结", prompt)
        self.assertNotIn("A股市场三段式复盘策略", prompt)

    def test_market_stats_passes_market_review_purpose(self):
        analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
        analyzer.region = "hk"
        analyzer.data_manager = MagicMock()
        analyzer.data_manager.get_market_stats.return_value = {
            "up_count": 3,
            "down_count": 2,
            "flat_count": 1,
            "limit_up_count": 0,
            "limit_down_count": 0,
            "total_amount": 12.0,
        }
        overview = MarketOverview(date="2026-02-24")

        analyzer._get_market_statistics(overview)

        analyzer.data_manager.get_market_stats.assert_called_once_with(
            purpose="market_review:hk"
        )
        self.assertEqual(overview.up_count, 3)


class TestMarketStatsFieldAvailability(unittest.TestCase):
    """issue #171：市场统计逐字段可用性契约（真实零、部分缺失、观测时点）。"""

    def _analyzer(self, language: str = "zh") -> MarketAnalyzer:
        analyzer = MarketAnalyzer(
            region="cn", config=SimpleNamespace(report_language=language)
        )
        analyzer.data_manager = MagicMock()
        return analyzer

    def test_partial_packet_keeps_counts_and_marks_missing_turnover(self):
        """价格有效而成交额缺失：家数与真实零涨跌停保留，成交额披露缺失与观测时点。"""
        analyzer = self._analyzer()
        analyzer.data_manager.get_market_stats.return_value = {
            "up_count": 1,
            "down_count": 1,
            "flat_count": 1,
            "limit_up_count": 0,
            "limit_down_count": 0,
            "total_amount": None,
            "observed_trade_date": "2026-12-16",
            "observed_at": "2026-12-16T16:00:00+08:00",
        }
        overview = MarketOverview(date="2026-12-17")
        analyzer._get_market_statistics(overview)

        self.assertTrue(overview.has_market_stats)
        self.assertIsNone(overview.total_amount)
        self.assertEqual(overview.up_count, 1)
        self.assertEqual(overview.stats_observed_trade_date, "2026-12-16")
        self.assertEqual(overview.stats_observed_at, "2026-12-16T16:00:00+08:00")

        payload = analyzer.build_market_review_payload(overview, [], "## R")
        breadth = payload["breadth"]
        self.assertIsNone(breadth["total_amount"])
        self.assertEqual(breadth["limit_up_count"], 0)
        self.assertEqual(breadth["limit_down_count"], 0)
        self.assertEqual(breadth["missing"], ["total_amount"])
        self.assertEqual(breadth["observed_trade_date"], "2026-12-16")
        self.assertEqual(breadth["observed_at"], "2026-12-16T16:00:00+08:00")

    def test_amount_only_packet_marks_counts_missing(self):
        """只有成交额可核实时保持部分包：家数逐字段缺失，不得伪装为零。"""
        analyzer = self._analyzer()
        analyzer.data_manager.get_market_stats.return_value = {
            "up_count": None,
            "down_count": None,
            "flat_count": None,
            "limit_up_count": None,
            "limit_down_count": None,
            "total_amount": 12.0,
            "observed_trade_date": None,
            "observed_at": None,
        }
        overview = MarketOverview(date="2026-12-17")
        overview.indices = [
            MarketAnalyzerMarketIndexStub("sh000001", "上证指数", 3890.6, 0.4)
        ]
        analyzer._get_market_statistics(overview)

        self.assertTrue(overview.has_market_stats)
        self.assertIsNone(overview.up_count)
        self.assertEqual(overview.total_amount, 12.0)
        payload = analyzer.build_market_review_payload(overview, [], "## R")
        breadth = payload["breadth"]
        self.assertIsNone(breadth["up_count"])
        self.assertEqual(breadth["total_amount"], 12.0)
        snapshot = analyzer.build_market_light_snapshot(overview)
        self.assertEqual(snapshot["dimensions"]["breadth"]["available"], False)
        self.assertEqual(snapshot["data_quality"], "partial")

    def test_index_missing_with_breadth_keeps_truthful_dimensions_and_skip_policy(self):
        """指数缺失而家数可用：聚合质量保留指数门槛（alerts skip），维度标注真实。"""
        analyzer = self._analyzer()
        overview = MarketOverview(date="2026-12-17", indices=[])
        overview.up_count, overview.down_count, overview.flat_count = 1, 1, 1
        overview.limit_up_count = 0
        overview.limit_down_count = 0

        snapshot = analyzer.build_market_light_snapshot(overview)

        # 聚合 data_quality 保留现有指数要求（dev reminder policy：缺指数跳过
        # 告警与跨日比较，不产生 fallback 指数分的触发）；维度披露保持真实。
        self.assertEqual(snapshot["data_quality"], "unavailable")
        self.assertTrue(snapshot["dimensions"]["breadth"]["available"])
        self.assertTrue(snapshot["dimensions"]["limit"]["available"])
        self.assertFalse(snapshot["dimensions"]["index"]["available"])

    def test_incomplete_pair_does_not_qualify_dimension(self):
        """成对字段缺一不得把维度标为可用再静默使用中性分；真实 0/0 仍合格。"""
        analyzer = self._analyzer()
        half_breadth = MarketOverview(date="2026-12-17")
        half_breadth.up_count, half_breadth.down_count = 1, None
        snapshot = analyzer.build_market_light_snapshot(half_breadth)
        self.assertFalse(snapshot["dimensions"]["breadth"]["available"])

        half_limit = MarketOverview(date="2026-12-17")
        half_limit.limit_up_count, half_limit.limit_down_count = 0, None
        snapshot = analyzer.build_market_light_snapshot(half_limit)
        self.assertFalse(snapshot["dimensions"]["limit"]["available"])

        real_zero = MarketOverview(date="2026-12-17")
        real_zero.limit_up_count, real_zero.limit_down_count = 0, 0
        snapshot = analyzer.build_market_light_snapshot(real_zero)
        self.assertTrue(snapshot["dimensions"]["limit"]["available"])
        self.assertEqual(snapshot["dimensions"]["limit"]["score"], 50)

    def test_prior_day_observation_does_not_score_as_today(self):
        """已知前一交易日的统计保留展示与披露，但不作为今日宽度的评分证据。"""
        analyzer = self._analyzer()
        overview = MarketOverview(date="2026-12-17")
        overview.indices = [
            MarketAnalyzerMarketIndexStub("sh000001", "上证指数", 3890.6, 0.4)
        ]
        overview.up_count, overview.down_count, overview.flat_count = 3000, 1000, 800
        overview.limit_up_count, overview.limit_down_count = 0, 0
        overview.total_amount = 21.0
        overview.stats_observed_trade_date = "2026-12-16"
        overview.stats_observed_at = "2026-12-16T16:00:00+08:00"

        snapshot = analyzer.build_market_light_snapshot(overview)
        self.assertFalse(snapshot["dimensions"]["breadth"]["available"])
        self.assertFalse(snapshot["dimensions"]["limit"]["available"])

        payload = analyzer.build_market_review_payload(overview, [], "## R")
        # 展示与披露保留：数值与源端观测日仍然可见，缺失列表不含今日字段。
        self.assertEqual(payload["breadth"]["up_count"], 3000)
        self.assertEqual(payload["breadth"]["observed_trade_date"], "2026-12-16")
        self.assertNotIn("missing", payload["breadth"])

        prompt = analyzer._build_review_prompt(overview, [])
        self.assertIn("2026-12-16", prompt)
        self.assertNotIn("上涨占比", prompt)  # stale 家数不产出今日占比口径

    def test_missing_stats_disclose_without_zero_counts_in_prompt(self):
        """家数整体缺失时 prompt 披露缺失，不把缺失渲染成零值统计。"""
        for language, zero_line, disclosure in (
            ("zh", "- 上涨: 0 家", "行情源未返回本次市场统计"),
            ("en", "- Advancers: 0", "Quote providers returned no market statistics"),
        ):
            with self.subTest(language=language):
                analyzer = self._analyzer(language)
                analyzer.data_manager.get_market_stats.return_value = {}
                overview = MarketOverview(date="2026-12-17")
                analyzer._get_market_statistics(overview)

                prompt = analyzer._build_review_prompt(overview, [])

                self.assertNotIn(zero_line, prompt)
                self.assertIn(disclosure, prompt)

    def test_missing_turnover_disclosed_in_markdown_stats_block(self):
        """成交额缺失在 Markdown 表显示为暂无，涨跌停 0/0 真实零保留。"""
        analyzer = self._analyzer()
        overview = MarketOverview(date="2026-12-17")
        overview.up_count, overview.down_count, overview.flat_count = 1, 1, 1
        overview.limit_up_count = 0
        overview.limit_down_count = 0
        overview.total_amount = None

        block = analyzer._build_stats_block(overview)

        self.assertIn("| 涨停/跌停 | 0 / 0 |", block)
        self.assertNotIn("两市成交额 | 0 亿", block)
        self.assertIn("两市成交额 | 暂无", block)

    def test_english_template_keeps_counts_and_marks_missing_turnover(self):
        """en 模板统计表保留有效家数，缺失成交额不得渲染为零。"""
        analyzer = self._analyzer("en")
        overview = MarketOverview(date="2026-12-17")
        overview.up_count, overview.down_count, overview.flat_count = 1, 1, 1
        overview.limit_up_count = 0
        overview.limit_down_count = 0
        overview.total_amount = None

        report = analyzer._generate_template_review(overview, [])

        self.assertIn("| Advancers | 1 |", report)
        self.assertNotIn("| Turnover (CNY 100m) | 0 |", report)
        self.assertIn("| Turnover (CNY 100m) | N/A |", report)

    def test_review_appends_data_limits_for_missing_stats(self):
        """统计缺失时报告尾部追加数据边界；源端观测日与报告日不同时披露。"""
        analyzer = self._analyzer()
        overview = MarketOverview(date="2026-12-17")
        overview.up_count, overview.down_count, overview.flat_count = 1, 1, 1
        overview.limit_up_count = 0
        overview.limit_down_count = 0
        overview.stats_observed_trade_date = "2026-12-16"
        overview.stats_observed_at = "2026-12-16T16:00:00+08:00"

        report = analyzer._apply_market_stats_limits("## 复盘\n", overview)

        self.assertIn("### 数据边界", report)
        self.assertIn("两市成交额本次未取得", report)
        self.assertIn("2026-12-16", report)
        # 无新增披露（报告已含同一披露行）时原样返回
        clean = MarketOverview(date="2026-12-17")
        clean.up_count, clean.down_count, clean.flat_count = 1, 1, 1
        clean.limit_up_count = 0
        clean.limit_down_count = 0
        clean.total_amount = 21.0
        clean.stats_observed_trade_date = "2026-12-17"
        clean.stats_observed_at = "2026-12-17 15:00:00"
        already = "## 复盘\n\n### 数据边界\n- 市场统计源端交易日：2026-12-17；观测时点：2026-12-17 15:00:00\n"
        self.assertEqual(analyzer._apply_market_stats_limits(already, clean), already)

    def test_review_appends_data_limits_when_stats_absent(self):
        """统计整体缺失时报告尾部披露整体缺失，不附零值。"""
        analyzer = self._analyzer()
        overview = MarketOverview(date="2026-12-17")

        report = analyzer._apply_market_stats_limits("## 复盘\n", overview)

        self.assertIn("### 数据边界", report)
        self.assertIn("行情源未返回本次市场统计", report)
        self.assertNotIn("上涨: 0", report)

    def test_template_review_omits_fund_flow_guidance_when_stats_absent(self):
        """统计整体缺失时模板不得引导模型解读成交额与涨跌家数。"""
        analyzer = self._analyzer()
        overview = MarketOverview(date="2026-12-17")

        report = analyzer._generate_template_review(overview, [])

        self.assertNotIn("结合成交额和涨跌家数看", report)
        self.assertIn("暂无市场宽度数据", report)

    def test_fund_flow_guidance_requires_both_counts_and_turnover(self):
        """仅家数或仅成交额已知时，不得使用「结合成交额和涨跌家数」文案。"""
        analyzer = self._analyzer()
        counts_only = MarketOverview(date="2026-12-17")
        counts_only.up_count, counts_only.down_count, counts_only.flat_count = 1, 1, 1
        counts_only.limit_up_count, counts_only.limit_down_count = 0, 0
        counts_only.total_amount = None

        counts_report = analyzer._generate_template_review(counts_only, [])
        self.assertNotIn("结合成交额和涨跌家数看", counts_report)

        full = MarketOverview(date="2026-12-17")
        full.up_count, full.down_count, full.flat_count = 1, 1, 1
        full.limit_up_count, full.limit_down_count = 0, 0
        full.total_amount = 21.0
        full_report = analyzer._generate_template_review(full, [])
        self.assertIn("结合成交额和涨跌家数看", full_report)

    def test_stats_block_renders_partial_siblings_independently(self):
        """部分兄弟字段独立渲染：不插值 Python None，也不伪造占比。"""
        analyzer = self._analyzer()
        overview = MarketOverview(date="2026-12-17")
        overview.up_count, overview.down_count, overview.flat_count = 1, None, 1
        overview.limit_up_count, overview.limit_down_count = 0, None
        overview.total_amount = 12.0

        block = analyzer._build_stats_block(overview)

        self.assertNotIn("None", block)
        self.assertIn("| 上涨/下跌/平盘 | 1 / 暂无 / 1 |", block)
        self.assertIn("| 涨停/跌停 | 0 / 暂无 |", block)
        self.assertNotIn("上涨占比", block)

    def test_discloses_observation_pair_in_all_received_forms(self):
        """同日完整、昨日、未知交易日/时点都披露源端观测对（未知显式）。"""
        analyzer = self._analyzer()

        same_day = MarketOverview(date="2026-12-17")
        same_day.up_count, same_day.down_count, same_day.flat_count = 1, 1, 1
        same_day.limit_up_count, same_day.limit_down_count = 0, 0
        same_day.total_amount = 21.0
        same_day.stats_observed_trade_date = "2026-12-17"
        same_day.stats_observed_at = "2026-12-17 15:00:00"

        unknown = MarketOverview(date="2026-12-17")
        unknown.up_count, unknown.down_count, unknown.flat_count = 1, 1, 1
        unknown.limit_up_count, unknown.limit_down_count = 0, 0
        unknown.total_amount = 21.0

        for overview, day_probe, time_probe, warning in (
            (same_day, "源端交易日：2026-12-17", "观测时点：2026-12-17 15:00:00", False),
            (unknown, "源端交易日：未知", "观测时点：未知", False),
            (self._stale_overview(), "源端交易日：2026-12-16", "观测时点：未知", True),
        ):
            with self.subTest(observed=overview.stats_observed_trade_date):
                report = analyzer._apply_market_stats_limits("## 复盘\n", overview)
                self.assertIn("### 数据边界", report)
                self.assertIn(day_probe, report)
                self.assertIn(time_probe, report)
                self.assertEqual("勿当作今日盘面" in report, warning)

    def _stale_overview(self) -> MarketOverview:
        overview = MarketOverview(date="2026-12-17")
        overview.up_count, overview.down_count, overview.flat_count = 3000, 1000, 800
        overview.limit_up_count, overview.limit_down_count = 0, 0
        overview.total_amount = 21.0
        overview.stats_observed_trade_date = "2026-12-16"
        return overview

    def test_stale_positive_breadth_reasons_exclude_prior_day(self):
        """昨日正宽度样本进入真实模板输出：信号依据不得按今日占比发声。"""
        analyzer = self._analyzer()
        overview = self._stale_overview()
        overview.indices = [
            MarketAnalyzerMarketIndexStub("sh000001", "上证指数", 3890.6, 0.4)
        ]

        report = analyzer._generate_template_review(overview, [])

        # 原始昨日数值保留在标注口径的表格与披露行中，但不产出今日占比依据。
        self.assertIn("| 上涨/下跌/平盘 | 3000 / 1000 / 800 |", report)
        self.assertIn("2026-12-16", report)
        self.assertNotIn("上涨家数占比 75%", report)
        self.assertNotIn("上涨占比(不含平盘) 75.0%", report)

    def test_apply_limits_keeps_distinct_missing_lines(self):
        """报告已含一条披露时，其余缺失条目仍需追加，不得整体跳过。"""
        analyzer = self._analyzer()
        overview = MarketOverview(date="2026-12-17")
        overview.up_count, overview.down_count, overview.flat_count = 1, 1, 1
        overview.limit_up_count, overview.limit_down_count = 0, 0
        overview.total_amount = None
        overview.stats_observed_trade_date = "2026-12-16"
        existing = "## 复盘\n\n- 两市成交额本次未取得。\n"

        report = analyzer._apply_market_stats_limits(existing, overview)

        self.assertIn("两市成交额本次未取得", report)
        self.assertIn("2026-12-16", report)
        # 没有新的缺失项时不重复追加：报告已含披露行时原样返回。
        full = MarketOverview(date="2026-12-17")
        full.up_count, full.down_count, full.flat_count = 1, 1, 1
        full.limit_up_count, full.limit_down_count = 0, 0
        full.total_amount = 21.0
        full.stats_observed_trade_date = "2026-12-17"
        already_disclosed = existing + "\n### 数据边界\n- 市场统计源端交易日：2026-12-17；观测时点：未知\n"
        self.assertEqual(
            analyzer._apply_market_stats_limits(already_disclosed, full), already_disclosed
        )

    def test_prior_day_and_unknown_time_through_report_boundary(self):
        """昨日观测 + 成交额未知走完整复盘边界：披露、payload 与亮灯同口径。"""
        analyzer = self._analyzer()
        analyzer.data_manager.get_market_stats.return_value = {
            "up_count": 1,
            "down_count": 1,
            "flat_count": 1,
            "limit_up_count": 0,
            "limit_down_count": 0,
            "total_amount": None,
            "observed_trade_date": "2026-12-16",
            "observed_at": None,
        }
        overview = MarketOverview(date="2026-12-17")
        overview.indices = [
            MarketAnalyzerMarketIndexStub("sh000001", "上证指数", 3890.6, 0.4)
        ]
        analyzer._get_market_statistics(overview)

        with (
            patch.object(analyzer, "get_market_overview", return_value=overview),
            patch.object(analyzer, "search_market_news", return_value=[]),
            patch.object(analyzer, "generate_market_review", return_value="## Market Recap"),
        ):
            result = analyzer._run_daily_review_parts()

        payload = result.structured_payload
        self.assertEqual(payload["breadth"]["observed_trade_date"], "2026-12-16")
        # 观测元数据显式可空：键存在、值为 None（旧消费者忽略未知字段）。
        self.assertIsNone(payload["breadth"]["observed_at"])
        self.assertEqual(payload["breadth"]["missing"], ["total_amount"])
        snapshot = result.market_light_snapshot
        # 已知昨日观测不计入今日宽度评分；指数可用时其余维度仍真实披露。
        self.assertFalse(snapshot["dimensions"]["breadth"]["available"])
        self.assertFalse(snapshot["dimensions"]["limit"]["available"])
        self.assertTrue(snapshot["dimensions"]["index"]["available"])


class MarketAnalyzerMarketIndexStub:
    """指数对象仅需满足 payload/scores 的最小属性面。"""

    def __init__(self, code, name, current, change_pct):
        self.code = code
        self.name = name
        self.current = current
        self.change = change_pct
        self.change_pct = change_pct
        self.open = None
        self.high = None
        self.low = None
        self.prev_close = None
        self.volume = None
        self.amount = None
        self.amplitude = None

    def to_dict(self):
        return {
            "code": self.code,
            "name": self.name,
            "current": self.current,
            "change": self.change,
            "change_pct": self.change_pct,
        }


if __name__ == "__main__":
    unittest.main()
