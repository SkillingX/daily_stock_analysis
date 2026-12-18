# -*- coding: utf-8 -*-
"""Issue #173 复审：真实 Agent 搜索工具生产者 → 结构化维度证据 → 报告读回。

经真实 tool handler（src/agent/tools/search_tools.py）与下游
build_news_outcome_from_agent_log 联测，覆盖：
- 原生合法空（供应商返回空但成功）→ success_empty，不误判 all_failed；
- 保留成功数据（结果维度带 success/provider）→ success_with_results；
- 失败维度不再静默丢弃（带 success/provider/error_category）→ partial/all_failed。
不解析报告展示字符串，不复制 raw result 内容进持久化元数据。
"""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.search_service import SearchResponse, SearchResult
from src.services.report_input_status import (
    NEWS_STATUS_ALL_FAILED,
    NEWS_STATUS_PARTIAL_FAILURE,
    NEWS_STATUS_SUCCESS_EMPTY,
    NEWS_STATUS_SUCCESS_WITH_RESULTS,
    NEWS_STATUS_UNAVAILABLE,
    build_news_outcome_from_agent_log,
)


def _intel_response(*, success: bool, count: int = 0, provider: str = "bocha",
                    error_category=None) -> SearchResponse:
    results = [
        SearchResult(
            title="贵州茅台发布最新经营数据公告",
            snippet="公司披露季度经营情况。",
            url="https://finance.example.com/news",
            source="finance.example.com",
        )
        for _ in range(count)
    ]
    return SearchResponse(
        query="q",
        results=results,
        provider=provider,
        success=success,
        error_category=error_category,
    )


def _handler_with_intel(intel):
    """加载真实 tool 模块并替换其共享 SearchService。"""
    import src.agent.tools.search_tools as search_tools

    service = MagicMock()
    service.is_available = True
    service.search_comprehensive_intel = MagicMock(return_value=intel)
    service.format_intel_report = MagicMock(return_value="【情报】")
    with patch.object(search_tools, "_get_search_service", return_value=service), patch.object(
        search_tools, "_get_db"
    ):
        return search_tools._handle_search_comprehensive_intel("600519", "贵州茅台")


class AgentToolProducerOutcomeTestCase(unittest.TestCase):
    """真实工具生产者的结构化证据（含失败维度）。"""

    def test_native_legitimate_empty_is_success_empty(self) -> None:
        tool_output = _handler_with_intel(
            {"latest_news": _intel_response(success=True, count=0)}
        )
        self.assertEqual(tool_output["dimensions"]["latest_news"]["success"], True)
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_comprehensive_intel",
                    "success": True,
                    "result": json.dumps(tool_output),
                }
            ]
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_SUCCESS_EMPTY)
        self.assertNotEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)

    def test_retained_success_data_carries_provider_and_success(self) -> None:
        tool_output = _handler_with_intel(
            {"latest_news": _intel_response(success=True, count=2, provider="bocha")}
        )
        dim = tool_output["dimensions"]["latest_news"]
        self.assertEqual(dim["success"], True)
        self.assertEqual(dim["provider"], "bocha")
        self.assertEqual(dim["results_count"], 2)
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_comprehensive_intel",
                    "success": True,
                    "result": json.dumps(tool_output),
                }
            ]
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_SUCCESS_WITH_RESULTS)
        self.assertEqual(outcome["total_results"], 2)

    def test_failed_dimension_is_not_silently_dropped(self) -> None:
        tool_output = _handler_with_intel(
            {
                "latest_news": _intel_response(success=True, count=1),
                "risk_check": _intel_response(
                    success=False, error_category="rate_limited"
                ),
            }
        )
        self.assertIn("risk_check", tool_output["dimensions"])
        failed_dim = tool_output["dimensions"]["risk_check"]
        self.assertEqual(failed_dim["success"], False)
        self.assertEqual(failed_dim["error_category"], "rate_limited")
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_comprehensive_intel",
                    "success": True,
                    "result": json.dumps(tool_output),
                }
            ]
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)

    def test_all_failed_dimensions(self) -> None:
        tool_output = _handler_with_intel(
            {
                "latest_news": _intel_response(success=False, error_category="timeout"),
                "risk_check": _intel_response(
                    success=False, error_category="business_error"
                ),
            }
        )
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_comprehensive_intel",
                    "success": True,
                    "result": json.dumps(tool_output),
                }
            ]
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)
        categories = {
            d["error_category"] for d in outcome["dimensions"]
        }
        self.assertEqual(categories, {"timeout", "business_error"})

    def test_attempts_are_forwarded_and_reducer_reads_partial(self) -> None:
        """二次复审：handler 原样转发 attempts；失败主源+空成功 → partial。"""
        intel_response = _intel_response(success=True, count=0, provider="secondary")
        intel_response.attempts = [
            {"provider": "primary", "success": False, "result_count": 0,
             "error_category": "rate_limited"},
            {"provider": "secondary", "success": True, "result_count": 0,
             "error_category": None},
        ]
        tool_output = _handler_with_intel({"latest_news": intel_response})
        self.assertEqual(len(tool_output["dimensions"]["latest_news"]["attempts"]), 2)
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_comprehensive_intel",
                    "success": True,
                    "result": json.dumps(tool_output),
                }
            ]
        )
        # 修复前：reducer 只按选中响应合成 → success_empty（与普通报告不一致）
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)
        # 失败尝试的渠道名进披露（维度名(渠道)），伪渠道名不得替代真实供应商
        self.assertEqual(outcome["dimensions"][0]["provider"], "secondary")

    def test_supplier_raw_string_never_enters_outcome(self) -> None:
        """即便上游对象错误字段携带文本，产出只含稳定类别。"""
        response = _intel_response(success=False)
        response.error_message = "appid=zz-leak-88 invalid"  # 模拟旧形态
        tool_output = _handler_with_intel({"latest_news": response})
        serialized = json.dumps(tool_output, ensure_ascii=False)
        self.assertNotIn("zz-leak-88", serialized)
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_comprehensive_intel",
                    "success": True,
                    "result": serialized,
                }
            ]
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)
        self.assertEqual(outcome["dimensions"][0]["error_category"], "provider_error")

    def test_service_unavailable_is_unavailable(self) -> None:
        import src.agent.tools.search_tools as search_tools

        service = MagicMock()
        service.is_available = False
        with patch.object(search_tools, "_get_search_service", return_value=service):
            tool_output = search_tools._handle_search_comprehensive_intel(
                "600519", "贵州茅台"
            )
        self.assertEqual(tool_output["error_category"], "unavailable")
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_comprehensive_intel",
                    "success": True,
                    "result": json.dumps(tool_output),
                }
            ]
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_UNAVAILABLE)


class AgentSingleNewsToolOutcomeTestCase(unittest.TestCase):
    """search_stock_news 单条工具的等价语义（稳定类别）。"""

    def test_failed_single_news_uses_stable_category(self) -> None:
        import src.agent.tools.search_tools as search_tools

        service = MagicMock()
        service.is_available = True
        service.search_stock_news = MagicMock(
            return_value=SearchResponse(
                query="q",
                results=[],
                provider="bocha",
                success=False,
                error_message="boom",
                error_category="timeout",
            )
        )
        with patch.object(search_tools, "_get_search_service", return_value=service), patch.object(
            search_tools, "_get_db"
        ):
            tool_output = search_tools._handle_search_stock_news("600519", "贵州茅台")
        self.assertEqual(tool_output["success"], False)
        self.assertEqual(tool_output["error_category"], "timeout")
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_stock_news",
                    "success": True,
                    "result": json.dumps(tool_output),
                }
            ]
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)
        self.assertEqual(outcome["dimensions"][0]["error_category"], "timeout")


if __name__ == "__main__":
    unittest.main()


class ComprehensiveIntelTopLevelStatusTestCase(unittest.TestCase):
    """真实综合情报生产者按已核验维度证据发布安全顶层状态（issue #174 复审）。"""

    def test_partial_when_one_dimension_fails(self) -> None:
        tool_output = _handler_with_intel(
            {
                "latest_news": _intel_response(success=True, count=1),
                "risk_check": _intel_response(success=False, error_category="timeout"),
            }
        )
        self.assertEqual(tool_output["status"], "partial")

    def test_all_failed_dimensions_publish_failed_status(self) -> None:
        tool_output = _handler_with_intel(
            {
                "latest_news": _intel_response(success=False, error_category="timeout"),
                "risk_check": _intel_response(success=False, error_category="rate_limited"),
            }
        )
        self.assertEqual(tool_output["status"], "failed")

    def test_all_success_including_empty_publishes_ok(self) -> None:
        tool_output = _handler_with_intel(
            {
                "latest_news": _intel_response(success=True, count=0),
                "risk_check": _intel_response(success=True, count=2),
            }
        )
        self.assertEqual(tool_output["status"], "ok")

    def test_all_failed_does_not_satisfy_news_tool_coverage(self) -> None:
        """全败综合情报不得满足层级工具组覆盖（#174 复审）。"""
        from src.agent.deep_research_validator import DeepResearchValidator

        tool_output = _handler_with_intel(
            {
                "latest_news": _intel_response(success=False, error_category="timeout"),
                "risk_check": _intel_response(success=False, error_category="rate_limited"),
            }
        )
        validator = DeepResearchValidator()
        result = validator.validate(
            "消息面：新闻显示政策有分歧，市场流动性收紧。",
            [
                {
                    "tool": "search_comprehensive_intel",
                    "success": False,
                    "status": "failed",
                    "result": json.dumps(tool_output),
                }
            ],
        )
        self.assertIn("消息面与产业政策", result.missing_tool_groups)

    def test_successful_empty_satisfies_news_tool_coverage(self) -> None:
        """成功零命中的综合情报是已核验结果，照常满足覆盖。"""
        from src.agent.deep_research_validator import DeepResearchValidator

        tool_output = _handler_with_intel(
            {"latest_news": _intel_response(success=True, count=0)}
        )
        validator = DeepResearchValidator()
        result = validator.validate(
            "消息面：新闻显示政策有分歧，市场流动性收紧。",
            [
                {
                    "tool": "search_comprehensive_intel",
                    "success": True,
                    "status": "success",
                    "result": json.dumps(tool_output),
                },
                {"tool": "get_market_indices", "success": True, "status": "success"},
            ],
        )
        self.assertNotIn("消息面与产业政策", result.missing_tool_groups)
