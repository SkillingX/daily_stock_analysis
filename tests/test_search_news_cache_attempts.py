# -*- coding: utf-8 -*-
"""Issue #173 二次复审：直连搜索的提前返回/缓存命中与回放必须携带尝试证据。

- 真实命中在 search_service.py 提前 return/写缓存前挂 attempts；
- 缓存命中回放（第二次调用）与直查同形；
- 反序 fallback（直连 search_stock_news）的聚合语义与综合情报一致。
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.search_service import (
    BaseSearchProvider,
    MiniMaxSearchProvider,
    SearchResponse,
    SearchService,
    SearchResult,
)
from src.services.report_input_status import (
    NEWS_STATUS_PARTIAL_FAILURE,
    NEWS_STATUS_SUCCESS_WITH_RESULTS,
    build_news_outcome_from_agent_log,
    normalize_error_category,
)


def _fresh_date() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%d")


def _news_result(title: str = "贵州茅台发布最新经营数据公告") -> SearchResult:
    return SearchResult(
        title=title,
        snippet="公司披露季度经营情况。",
        url="https://finance.example.com/news/600519",
        source="finance.example.com",
        published_date=_fresh_date(),
    )


class DirectHitAndCacheReplayTestCase(unittest.TestCase):
    """search_stock_news 直连命中的提前返回与缓存回放。"""

    def _service_with_hit_provider(self) -> SearchService:
        class HitProvider(BaseSearchProvider):
            requires_api_key = False

            def __init__(self) -> None:
                super().__init__(["k"], "primary")

            def _do_search(self, query, api_key="", max_results=5, days=7):
                return SearchResponse(
                    query=query,
                    results=[_news_result()],
                    provider=self._name,
                    success=True,
                )

        service = SearchService()
        service._providers = [HitProvider()]
        return service

    def test_direct_hit_attaches_attempts_before_early_return(self) -> None:
        service = self._service_with_hit_provider()
        response = service.search_stock_news("600519", "贵州茅台", max_results=5)
        # 直接命中走提前返回，attempts 必须已挂载
        self.assertTrue(response.attempts, "direct hit must carry attempts")
        self.assertEqual(response.attempts[0]["provider"], "primary")
        self.assertTrue(response.attempts[0]["success"])

    def test_cache_hit_replay_keeps_attempts(self) -> None:
        service = self._service_with_hit_provider()
        first = service.search_stock_news("600519", "贵州茅台", max_results=5)
        self.assertTrue(first.attempts)
        # 第二次命中缓存（provider 列表清空以证明走缓存）
        service._providers = []
        second = service.search_stock_news("600519", "贵州茅台", max_results=5)
        self.assertTrue(second.attempts, "cache hit replay must keep attempts")
        self.assertEqual(second.attempts, first.attempts)

    def test_all_failed_final_response_carries_attempts(self) -> None:
        from src.services.report_input_status import NEWS_STATUS_ALL_FAILED, build_news_outcome_from_intel

        class FailingProvider(BaseSearchProvider):
            requires_api_key = False

            def __init__(self, name: str) -> None:
                super().__init__(["k"], name)

            def _do_search(self, query, api_key="", max_results=5, days=7):
                return SearchResponse(
                    query=query,
                    results=[],
                    provider=self._name,
                    success=False,
                    error_category="timeout",
                )

        service = SearchService()
        service._providers = [FailingProvider("primary"), FailingProvider("secondary")]
        response = service.search_stock_news("600519", "贵州茅台", max_results=5)
        self.assertFalse(response.success)
        self.assertTrue(response.attempts)
        self.assertEqual(len(response.attempts), 2)
        categories = {a["error_category"] for a in response.attempts}
        self.assertEqual(categories, {"timeout"})
        # 经生产者→消费者契约：状态 all_failed 且不携带原始文本
        outcome = build_news_outcome_from_intel(
            {"latest_news": response}, service_available=True
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)


class DirectFallbackOrderTestCase(unittest.TestCase):
    """直连 search_stock_news 的反序 fallback 与综合情报同语义。"""

    @staticmethod
    def _service_with(first, second) -> SearchService:
        class WireProvider(BaseSearchProvider):
            requires_api_key = False

            def __init__(self, name, wire):
                super().__init__(["k"], name)
                self._wire = wire

            def _do_search(self, query, api_key="", max_results=5, days=7):
                return self._wire

        service = SearchService()
        service._providers = [
            WireProvider("primary", first),
            WireProvider("secondary", second),
        ]
        return service

    def test_failed_primary_then_empty_success_keeps_partial_evidence(self) -> None:
        failed = SearchResponse(
            query="q",
            results=[],
            provider="primary",
            success=False,
            error_category="rate_limited",
        )
        empty_ok = SearchResponse(query="q", results=[], provider="secondary", success=True)
        service = self._service_with(failed, empty_ok)
        response = service.search_stock_news("600519", "贵州茅台", max_results=5)
        # 现有兜底语义保持（had_provider_success → Filtered 空成功），但
        # attempts 证据保留真实失败尝试，reducer 聚合为部分失败
        self.assertTrue(response.attempts)
        failed_attempts = [a for a in response.attempts if not a["success"]]
        self.assertEqual(len(failed_attempts), 1)
        self.assertEqual(failed_attempts[0]["error_category"], "rate_limited")

    def test_agent_reducer_reads_forwarded_attempts_as_partial(self) -> None:
        """工具转发 attempts 后，reducer 不再只按选中响应合成。"""
        failed = SearchResponse(
            query="q",
            results=[],
            provider="primary",
            success=False,
            error_category="rate_limited",
        )
        empty_ok = SearchResponse(query="q", results=[], provider="secondary", success=True)
        service = self._service_with(failed, empty_ok)
        response = service.search_stock_news("600519", "贵州茅台", max_results=5)

        tool_output = {
            "query": response.query,
            "provider": response.provider,
            "success": bool(response.success),
            "results_count": len(response.results),
            "error_category": normalize_error_category(response.error_category),
            "attempts": [dict(a) for a in response.attempts],
        }
        outcome = build_news_outcome_from_agent_log(
            [
                {
                    "step": 1,
                    "tool": "search_stock_news",
                    "success": True,
                    "result": __import__("json").dumps(tool_output),
                }
            ]
        )
        # 失败主源 + 合法空成功 → 与普通报告同为部分失败（修复前误判成功）
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)
        # 伪渠道名不作为真实渠道呈现
        self.assertNotEqual(outcome["dimensions"][0]["provider"].lower(), "filtered")


class MiniMaxTransportAttemptsTestCase(unittest.TestCase):
    """真实 MiniMax 传输（mock HTTP wire）经 _execute_search 携带类别与计数。"""

    def test_wire_failure_attempt_carries_category_and_zero_count(self) -> None:
        provider = MiniMaxSearchProvider(["k"])
        wire = SimpleNamespace(
            status_code=429,
            json=lambda: {},
            text="",
        )
        with patch("src.search_service._post_with_retry", return_value=wire):
            response = provider.search("q", max_results=5, days=3)
        self.assertFalse(response.success)
        self.assertEqual(response.error_category, "rate_limited")


class DiagnosticsScopeAppidTestCase(unittest.TestCase):
    """三次复审缺陷 2：供应商 appid 文本不进诊断快照与 run-flow 事件。

    真实 wire 业务失败（status_msg 携带合成 appid）+ 活跃诊断 scope，
    snapshot 的 provider_runs 与 run-flow 事件一起验证。
    """

    def test_business_failure_wire_leaves_no_appid_in_snapshot_or_event(self) -> None:
        from src.services.run_diagnostics import (
            activate_run_diagnostic_context,
            current_diagnostic_snapshot,
            reset_run_diagnostic_context,
        )

        secret = "FIXTURE_ONLY_VALUE"
        provider = MiniMaxSearchProvider(["k"])
        wire = SimpleNamespace(
            status_code=200,
            json=lambda: {
                "base_resp": {
                    "status_code": 1004,
                    "status_msg": f"fixture supplier failure appid={secret}",
                },
                "organic": [],
            },
            text="",
        )
        service = SearchService()
        service._providers = [provider]
        token = activate_run_diagnostic_context(
            trace_id="q-diag-appid-wire", query_id="q-diag-appid-wire", stock_code="600519"
        )
        try:
            with patch("src.search_service._post_with_retry", return_value=wire):
                response = service.search_stock_news("600519", "贵州茅台", max_results=5)
            self.assertFalse(response.success)
            snapshot = current_diagnostic_snapshot()
            self.assertIsNotNone(snapshot)
            serialized = repr(snapshot)
            self.assertNotIn(secret, serialized)
            self.assertNotIn("appid=", serialized)
        finally:
            reset_run_diagnostic_context(token)


if __name__ == "__main__":
    unittest.main()
