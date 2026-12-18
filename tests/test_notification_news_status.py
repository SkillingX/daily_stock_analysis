# -*- coding: utf-8 -*-
"""Issue #173：在用通知渲染的新闻检索状态语义。

普通分析/Agent 固化的新闻检索状态（run_metadata.news）在配置的通知渲染
（jinja 模板路径与 legacy 回退路径）中按同一语义呈现；成功有结果不追加
状态行，失败/零命中/不可用如实披露。
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.analyzer import AnalysisResult
from src.notification import NotificationService
from src.services.report_input_status import (
    compose_report_run_metadata,
    build_news_outcome_from_intel,
)


def _config(**overrides):
    from src.config import Config

    return Config(stock_list=[], **overrides)


def _intel_outcome(*, status: str) -> dict:
    fixtures = {
        "all_failed": (
            {"latest_news": {"success": False, "results": [], "provider": "bocha",
                             "error_message": "超时"}},
            True,
        ),
        "success_empty": (
            {"latest_news": {"success": True, "results": [], "provider": "bocha",
                             "error_message": None}},
            True,
        ),
        "partial_failure": (
            {
                "latest_news": {"success": True, "results": [{"t": 1}],
                                "provider": "bocha", "error_message": None},
                "risk_check": {"success": False, "results": [], "provider": "bocha",
                               "error_message": "限流"},
            },
            True,
        ),
        "unavailable": (None, False),
        "success_with_results": (
            {"latest_news": {"success": True, "results": [{"t": 1}, {"t": 2}],
                             "provider": "bocha", "error_message": None}},
            True,
        ),
    }
    intel, service_available = fixtures[status]
    return build_news_outcome_from_intel(intel, service_available=service_available)


def _result_with_news_status(status: str, *, language: str = "zh") -> AnalysisResult:
    result = AnalysisResult(
        code="600519",
        name="贵州茅台",
        sentiment_score=62,
        trend_prediction="震荡",
        operation_advice="持有",
        analysis_summary="稳健",
        report_language=language,
    )
    result.report_run_metadata = compose_report_run_metadata(
        news_outcome=_intel_outcome(status=status),
        quote_provenance=None,
        query_id="q-notify",
        stock_code="600519",
    )
    return result


class LegacyNotificationNewsStatusTestCase(unittest.TestCase):
    """legacy 渲染路径（report_renderer_enabled=False）。"""

    def setUp(self) -> None:
        self.config_patcher = mock.patch("src.notification.get_config")
        mock_get_config = self.config_patcher.start()
        mock_get_config.return_value = _config(report_renderer_enabled=False)
        self.service = NotificationService()

    def tearDown(self) -> None:
        self.config_patcher.stop()

    def test_dashboard_report_discloses_all_failed(self) -> None:
        out = self.service.generate_dashboard_report(
            [_result_with_news_status("all_failed")], report_date="2026-12-17"
        )
        self.assertIn("新闻检索失败", out)

    def test_partial_failure_via_attempts_has_no_dangling_label(self) -> None:
        """复审二次意见：选中响应成功（空/命中）但存在真实失败尝试时，
        失败披露从 attempts 派生——列出维度与渠道名，无空尾巴。"""
        result = _result_with_news_status("success_empty")
        result.report_run_metadata["news"]["status"] = "partial_failure"
        result.report_run_metadata["news"]["dimensions"] = [
            {
                "dimension": "latest_news",
                "provider": "secondary",
                "success": True,
                "result_count": 0,
                "error_category": None,
                "attempts": [
                    {"provider": "primary", "success": False, "result_count": 0,
                     "error_category": "rate_limited"},
                    {"provider": "secondary", "success": True, "result_count": 0,
                     "error_category": None},
                ],
            }
        ]
        out = self.service.generate_dashboard_report([result], report_date="2026-12-17")
        self.assertIn("部分维度失败", out)
        self.assertIn("latest_news(primary)", out)
        # 选中响应成功 → 无"空尾巴"失败列表
        self.assertNotIn("失败维度 \n", out)
        self.assertNotIn("失败维度：\n", out)

    def test_reversed_fallback_order_renders_same_outcome_text(self) -> None:
        """反序（次源先成功、主源后失败被覆盖）同样披露真实失败尝试。"""
        result = _result_with_news_status("partial_failure")
        result.report_run_metadata["news"]["dimensions"] = [
            {
                "dimension": "latest_news",
                "provider": "secondary",
                "success": True,
                "result_count": 1,
                "error_category": None,
                "attempts": [
                    {"provider": "primary", "success": False, "result_count": 0,
                     "error_category": "timeout"},
                    {"provider": "secondary", "success": True, "result_count": 1,
                     "error_category": None},
                ],
            }
        ]
        out_forward = self.service.generate_dashboard_report(
            [result], report_date="2026-12-17"
        )
        result.report_run_metadata["news"]["dimensions"][0]["attempts"].reverse()
        out_reversed = self.service.generate_dashboard_report(
            [result], report_date="2026-12-17"
        )
        for out in (out_forward, out_reversed):
            self.assertIn("latest_news(primary)", out)
            self.assertIn("部分维度失败", out)
            self.assertNotIn("超时", out)
            self.assertNotIn("限流", out)

    def test_dashboard_report_discloses_partial_failure_with_dimension(self) -> None:
        out = self.service.generate_dashboard_report(
            [_result_with_news_status("partial_failure")], report_date="2026-12-17"
        )
        self.assertIn("部分维度失败", out)
        self.assertIn("risk_check", out)

    def test_dashboard_report_discloses_unavailable(self) -> None:
        out = self.service.generate_dashboard_report(
            [_result_with_news_status("unavailable")], report_date="2026-12-17"
        )
        self.assertIn("不可用", out)

    def test_dashboard_report_success_with_results_adds_no_status_line(self) -> None:
        out = self.service.generate_dashboard_report(
            [_result_with_news_status("success_with_results")],
            report_date="2026-12-17",
        )
        self.assertNotIn("新闻检索失败", out)
        self.assertNotIn("不可用", out)
        self.assertNotIn("未命中", out)

    def test_dashboard_report_english_disclosure(self) -> None:
        out = self.service.generate_dashboard_report(
            [_result_with_news_status("all_failed", language="en")],
            report_date="2026-12-17",
        )
        self.assertIn("News search failed", out)

    def test_single_stock_report_discloses_all_failed(self) -> None:
        out = self.service.generate_single_stock_report(
            _result_with_news_status("all_failed")
        )
        self.assertIn("新闻检索失败", out)

    def test_wechat_dashboard_discloses_all_failed(self) -> None:
        out = self.service.generate_wechat_dashboard(
            [_result_with_news_status("all_failed")]
        )
        self.assertIn("新闻检索失败", out)

    def test_brief_report_discloses_all_failed(self) -> None:
        out = self.service.generate_brief_report(
            [_result_with_news_status("all_failed")], report_date="2026-12-17"
        )
        self.assertIn("新闻检索失败", out)

    def test_result_without_metadata_is_unchanged(self) -> None:
        result = AnalysisResult(
            code="600519",
            name="贵州茅台",
            sentiment_score=62,
            trend_prediction="震荡",
            operation_advice="持有",
        )
        out = self.service.generate_dashboard_report([result], report_date="2026-12-17")
        self.assertNotIn("新闻检索失败", out)


@unittest.skipIf(False, "template rendering")
class TemplateNotificationNewsStatusTestCase(unittest.TestCase):
    """jinja 模板渲染路径（report_renderer_enabled=True，真实模板）。"""

    def setUp(self) -> None:
        self.config_patcher = mock.patch("src.notification.get_config")
        mock_get_config = self.config_patcher.start()
        mock_get_config.return_value = _config(report_renderer_enabled=True)
        self.service = NotificationService()

    def tearDown(self) -> None:
        self.config_patcher.stop()

    def test_template_dashboard_report_discloses_all_failed(self) -> None:
        out = self.service.generate_dashboard_report(
            [_result_with_news_status("all_failed")], report_date="2026-12-17"
        )
        self.assertIn("新闻检索失败", out)

    def test_template_dashboard_report_success_no_status_line(self) -> None:
        out = self.service.generate_dashboard_report(
            [_result_with_news_status("success_with_results")],
            report_date="2026-12-17",
        )
        self.assertNotIn("新闻检索失败", out)

    def test_template_wechat_report_discloses_all_failed(self) -> None:
        out = self.service.generate_wechat_dashboard(
            [_result_with_news_status("all_failed")]
        )
        self.assertIn("新闻检索失败", out)

    def test_template_brief_report_discloses_all_failed(self) -> None:
        out = self.service.generate_brief_report(
            [_result_with_news_status("all_failed")], report_date="2026-12-17"
        )
        self.assertIn("新闻检索失败", out)


if __name__ == "__main__":
    unittest.main()
