# -*- coding: utf-8 -*-
"""Issue #173 复审：搜索生产者边界的 wire-shape 回放与有界尝试证据。

只 mock HTTP/MCP 传输层，经真实 MiniMax / Zhipu 适配器验证：
- 合法空供应商载荷（已校验的空）≠ 错误（Zhipu 修复点）；
- 失败响应只携带稳定错误类别，不携带供应商原始字符串（appid/token）；
- ``search_comprehensive_intel`` 的维度尝试证据与覆盖顺序无关
  （空成功+失败 / 失败+空成功 两个方向同为部分失败）。
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.search_service import MiniMaxSearchProvider, SearchService, ZhipuSearchProvider
from src.services.report_input_status import (
    NEWS_STATUS_ALL_FAILED,
    NEWS_STATUS_PARTIAL_FAILURE,
    NEWS_STATUS_SUCCESS_EMPTY,
    build_news_outcome_from_intel,
)


def _minimax_wire_response(*, organic, status_code=200, base_status=0, status_msg=""):
    return SimpleNamespace(
        status_code=status_code,
        json=lambda: {
            "organic": organic,
            "base_resp": {"status_code": base_status, "status_msg": status_msg},
        },
        text="",
    )


def _zhipu_wire(items):
    """MCP 回复形态：text block 内是含 JSON 列表的字符串。"""
    import json

    payload = json.dumps(
        [
            {
                "title": item.get("title", "t"),
                "link": item.get("link", "https://example.com/a"),
                "content": item.get("content", "c"),
                "publish_date": item.get("publish_date"),
            }
            for item in items
        ]
    )
    block = SimpleNamespace(type="text", text=payload)
    return SimpleNamespace(is_error=False, structured_content=None, content=[block])


class MiniMaxWireOutcomeTestCase(unittest.TestCase):
    """MiniMax 适配器 wire 回放（真实 _do_search，mock HTTP）。"""

    def test_valid_empty_wire_is_successful_empty(self) -> None:
        provider = MiniMaxSearchProvider(["k"])
        with patch(
            "src.search_service._post_with_retry",
            return_value=_minimax_wire_response(organic=[]),
        ):
            response = provider.search("q", max_results=5, days=3)
        self.assertTrue(response.success)
        self.assertEqual(response.results, [])

    def test_transport_exception_carries_stable_category_not_raw_text(self) -> None:
        provider = MiniMaxSearchProvider(["k"])
        boom = RuntimeError(
            'request refused: appid=secret-appid-123 key=sk-abc123456789 timeout'
        )
        with patch("src.search_service._post_with_retry", side_effect=boom):
            response = provider.search("q", max_results=5, days=3)
        self.assertFalse(response.success)
        # 稳定类别可存在且属于允许集合
        self.assertTrue(response.error_category)
        self.assertRegex(
            response.error_category, r"^[a-z][a-z0-9_]*$|^http_[1-5][0-9]{2}$"
        )
        # 公开投影路径不携带原始字符串
        service = SearchService()
        service._providers = [provider]
        intel = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=1)
        text = service.format_intel_report(intel, "贵州茅台")
        self.assertNotIn("secret-appid-123", text)
        self.assertNotIn("sk-abc123456789", text)


class ZhipuWireOutcomeTestCase(unittest.TestCase):
    """Zhipu 适配器 wire 回放（真实 _do_search，mock MCP 传输）。"""

    def test_valid_empty_wire_is_successful_empty(self) -> None:
        provider = ZhipuSearchProvider(["k"])
        with patch(
            "src.services.mcp_client.call_mcp_tool",
            return_value=_zhipu_wire([]),
        ):
            response = provider.search("q", max_results=5, days=3)
        # 复审确认点：合法空 ≠ 失败（修复前 success=bool(results) 判失败）
        self.assertTrue(response.success)
        self.assertEqual(response.results, [])

    def test_business_error_wire_keeps_stable_category_without_supplier_text(self) -> None:
        provider = ZhipuSearchProvider(["k"])
        wire = SimpleNamespace(
            is_error=True,
            structured_content=None,
            content=[SimpleNamespace(type="text", text="appid=zz-secret-42 invalid")],
        )
        with patch(
            "src.services.mcp_client.call_mcp_tool",
            return_value=wire,
        ):
            response = provider.search("q", max_results=5, days=3)
        self.assertFalse(response.success)
        self.assertTrue(response.error_category)
        self.assertNotIn("zz-secret-42", response.error_category or "")
        service = SearchService()
        service._providers = [provider]
        intel = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=1)
        text = service.format_intel_report(intel, "贵州茅台")
        self.assertNotIn("zz-secret-42", text)
        self.assertIn("检索失败", text)


class FallbackOrderIndependenceTestCase(unittest.TestCase):
    """覆盖顺序无关：空成功+失败 / 失败+空成功 同为部分失败。"""

    def _service_with(self, first, second) -> SearchService:
        from src.search_service import BaseSearchProvider

        class WireProvider(BaseSearchProvider):
            requires_api_key = False

            def __init__(self, name, wire):
                super().__init__(["k"], name)
                self._wire = wire

            def _do_search(self, query, api_key="", max_results=5, days=7):
                return self._wire

        service = SearchService()
        service._providers = [WireProvider("primary", first), WireProvider("secondary", second)]
        return service

    def test_empty_success_then_failure_is_partial(self) -> None:
        from src.search_service import SearchResponse

        empty_ok = SearchResponse(query="q", results=[], provider="primary", success=True)
        failed = SearchResponse(
            query="q", results=[], provider="secondary", success=False, error_category="timeout"
        )
        intel = self._service_with(empty_ok, failed).search_comprehensive_intel(
            "600519", "贵州茅台", max_searches=1
        )
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)

    def test_failure_then_empty_success_is_partial(self) -> None:
        from src.search_service import SearchResponse

        failed = SearchResponse(
            query="q", results=[], provider="primary", success=False, error_category="timeout"
        )
        empty_ok = SearchResponse(query="q", results=[], provider="secondary", success=True)
        intel = self._service_with(failed, empty_ok).search_comprehensive_intel(
            "600519", "贵州茅台", max_searches=1
        )
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)
        self.assertEqual(outcome["dimensions"][0]["provider"], "secondary")

    def test_all_success_empty_is_success_empty(self) -> None:
        from src.search_service import SearchResponse

        empty_ok = SearchResponse(query="q", results=[], provider="primary", success=True)
        intel = self._service_with(empty_ok, empty_ok).search_comprehensive_intel(
            "600519", "贵州茅台", max_searches=1
        )
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_SUCCESS_EMPTY)

    def test_all_attempts_failed_is_all_failed_regardless_of_last_override(self) -> None:
        from src.search_service import SearchResponse

        failed_a = SearchResponse(
            query="q", results=[], provider="primary", success=False, error_category="timeout"
        )
        failed_b = SearchResponse(
            query="q", results=[], provider="secondary", success=False, error_category="rate_limited"
        )
        intel = self._service_with(failed_a, failed_b).search_comprehensive_intel(
            "600519", "贵州茅台", max_searches=1
        )
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)
        categories = {a["error_category"] for a in outcome["dimensions"][0]["attempts"]}
        self.assertEqual(categories, {"timeout", "rate_limited"})

    def test_failure_then_data_success_keeps_data_and_discloses_failure(self) -> None:
        from datetime import datetime, timedelta, timezone

        from src.search_service import SearchResponse, SearchResult

        fresh_date = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime(
            "%Y-%m-%d"
        )
        failed = SearchResponse(
            query="q", results=[], provider="primary", success=False, error_category="rate_limited"
        )
        with_data = SearchResponse(
            query="q",
            results=[
                SearchResult(
                    title="贵州茅台发布最新经营数据公告",
                    snippet="公司披露季度经营情况，市场关注度提升。",
                    url="https://finance.example.com/news/600519",
                    source="finance.example.com",
                    published_date=fresh_date,
                )
            ],
            provider="secondary",
            success=True,
        )
        service = self._service_with(failed, with_data)
        intel = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=1)
        outcome = build_news_outcome_from_intel(intel, service_available=True)
        # 复审语义：任一供应商真失败而另一成功（含保留数据）→ 部分失败；
        # 结果不被改写（选中响应保留成功数据），失败证据单独披露。
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)
        dim = outcome["dimensions"][0]
        self.assertTrue(dim["success"])
        self.assertEqual(dim["result_count"], 1)
        failed_attempts = [a for a in dim["attempts"] if not a["success"]]
        self.assertEqual(len(failed_attempts), 1)
        self.assertEqual(failed_attempts[0]["error_category"], "rate_limited")


if __name__ == "__main__":
    unittest.main()
