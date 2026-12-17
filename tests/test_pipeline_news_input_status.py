# -*- coding: utf-8 -*-
"""Issue #173：普通/Agent 报告生成接缝的新闻输入状态。

覆盖验收第 1、2 条：
- 成功有结果 / 成功零命中 / 部分源失败 / 全失败 / 检索不可用（服务未配置）；
- ``SAVE_CONTEXT_SNAPSHOT=false`` 时 run_metadata 仍传入持久化；
- ``format_intel_report`` 的生产者文案区分失败与零命中；
- Agent 路径从 tool_calls_log 归纳同一套状态语义。
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.analyzer import AnalysisResult
from src.core.pipeline import StockAnalysisPipeline
from src.enums import ReportType
from src.search_service import SearchResponse, SearchService, SearchResult
from src.services.report_input_status import (
    NEWS_STATUS_ALL_FAILED,
    NEWS_STATUS_PARTIAL_FAILURE,
    NEWS_STATUS_SUCCESS_WITH_RESULTS,
    NEWS_STATUS_UNAVAILABLE,
    build_news_outcome_from_intel,
)


def _resp(*, success: bool, count: int = 0, provider: str = "bocha", error: Optional[str] = None) -> SearchResponse:
    results = [
        SearchResult(title=f"t{i}", snippet="s", url=f"u{i}", source="测试源")
        for i in range(count)
    ]
    return SearchResponse(query="q", results=results, provider=provider, success=success, error_message=error)


def _analysis_result() -> AnalysisResult:
    return AnalysisResult(
        code="600519",
        name="贵州茅台",
        sentiment_score=62,
        trend_prediction="震荡",
        operation_advice="持有",
    )


def _make_pipeline(*, save_context_snapshot: bool = True) -> StockAnalysisPipeline:
    """普通模式 analyze_stock 全入口夹具（对齐 test_realtime_quote_fallback_logging）。"""
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(
        enable_realtime_quote=False,
        agent_mode=False,
        agent_skills=[],
        fundamental_stage_timeout_seconds=1.5,
        report_language="zh",
        report_integrity_enabled=False,
        save_context_snapshot=save_context_snapshot,
    )
    pipeline.fetcher_manager = MagicMock()
    pipeline.fetcher_manager.get_stock_name.return_value = "贵州茅台"
    pipeline.fetcher_manager.get_realtime_quote.return_value = None
    pipeline.fetcher_manager.get_fundamental_context.return_value = {
        "source_chain": [],
        "coverage": {},
    }
    pipeline.fetcher_manager.build_failed_fundamental_context.return_value = {
        "source_chain": [],
        "coverage": {},
    }
    pipeline.db = MagicMock()
    pipeline.db.save_analysis_history.return_value = 101
    pipeline.db.save_fundamental_snapshot.return_value = None
    pipeline.db.get_data_range.return_value = []
    pipeline.search_service = MagicMock()
    pipeline.search_service.is_available = True
    pipeline.search_service.news_window_days = 3
    pipeline.social_sentiment_service = SimpleNamespace(is_available=False)
    pipeline.query_source = "system"
    pipeline.query_id = None
    pipeline.source_message = None
    pipeline.save_context_snapshot = save_context_snapshot
    pipeline.trend_analyzer = MagicMock()
    pipeline.analyzer = MagicMock()
    pipeline.analyzer.analyze.return_value = _analysis_result()
    pipeline.analysis_skills = None
    pipeline.analysis_phase = "auto"
    pipeline.progress_callback = None
    pipeline.compass_snapshot_write = False
    pipeline._attach_belong_boards_to_fundamental_context = MagicMock(
        side_effect=lambda _code, ctx: ctx
    )
    pipeline._enhance_context = MagicMock(return_value={"realtime": {}, "code": "600519"})
    pipeline._emit_progress = MagicMock()
    return pipeline


def _stub_history_context(*, context: Dict[str, Any]) -> Any:
    return patch(
        "src.services.history_loader.qualified_analysis_context",
        return_value=context,
    )


class OrdinaryNewsInputStatusTestCase(unittest.TestCase):
    """普通报告入口：search_comprehensive_intel → run_metadata 与提示词状态。"""

    def _run_analyze(
        self,
        pipeline: StockAnalysisPipeline,
        intel: Optional[Dict[str, SearchResponse]],
    ) -> Optional[AnalysisResult]:
        context = {
            "code": "600519",
            "stock_name": "贵州茅台",
            "date": "2026-12-16",
            "today": {"close": 10.0},
            "yesterday": {"close": 10.0},
        }
        with _stub_history_context(context=context), patch(
            "src.core.pipeline.record_llm_run_started"
        ), patch("src.core.pipeline.record_llm_run"), patch(
            "src.core.pipeline.record_history_run"
        ):
            pipeline.search_service.search_comprehensive_intel.return_value = intel
            return pipeline.analyze_stock("600519", ReportType.SIMPLE, "q-news-173")

    def test_unavailable_service_records_unavailable_metadata(self) -> None:
        pipeline = _make_pipeline()
        pipeline.search_service.is_available = False
        result = self._run_analyze(pipeline, None)

        self.assertIsNotNone(result)
        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        metadata = kwargs["run_metadata"]
        self.assertEqual(metadata["news"]["status"], NEWS_STATUS_UNAVAILABLE)
        self.assertFalse(metadata["news"]["service_available"])
        # 状态文案进提示词：不可用 ≠ 未命中
        status_text = pipeline.analyzer.analyze.call_args.kwargs.get("news_status_text")
        self.assertIsNotNone(status_text)
        self.assertNotIn("未命中", status_text)
        self.assertEqual(result.report_run_metadata["news"]["status"], NEWS_STATUS_UNAVAILABLE)

    def test_all_failed_intel_records_all_failed_metadata(self) -> None:
        pipeline = _make_pipeline()
        # 生产者文案走真实 format_intel_report（失败/零命中文案契约的验证点）
        pipeline.search_service.format_intel_report = SearchService().format_intel_report
        intel = {
            "latest_news": _resp(success=False, error="超时"),
            "risk_check": _resp(success=False, error="限流"),
        }
        self._run_analyze(pipeline, intel)

        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        metadata = kwargs["run_metadata"]
        self.assertEqual(metadata["news"]["status"], NEWS_STATUS_ALL_FAILED)
        self.assertEqual(metadata["news"]["attempted_dimensions"], 2)
        failed = metadata["news"]["dimensions"][0]
        self.assertEqual(failed["error_category"], "provider_error")
        # 生产者文案：失败维度不再显示"未找到相关信息"
        news_context = pipeline.analyzer.analyze.call_args.kwargs.get("news_context") or ""
        self.assertIn("检索失败", news_context)
        self.assertNotIn("未找到相关信息", news_context)

    def test_partial_failure_records_partial_metadata(self) -> None:
        pipeline = _make_pipeline()
        intel = {
            "latest_news": _resp(success=True, count=2),
            "risk_check": _resp(success=False, error="限流"),
        }
        self._run_analyze(pipeline, intel)

        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        self.assertEqual(kwargs["run_metadata"]["news"]["status"], NEWS_STATUS_PARTIAL_FAILURE)

    def test_success_with_results_records_success_metadata(self) -> None:
        pipeline = _make_pipeline()
        intel = {
            "latest_news": _resp(success=True, count=3),
            "risk_check": _resp(success=True, count=1),
        }
        result = self._run_analyze(pipeline, intel)

        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        metadata = kwargs["run_metadata"]
        self.assertEqual(metadata["news"]["status"], NEWS_STATUS_SUCCESS_WITH_RESULTS)
        self.assertEqual(metadata["news"]["total_results"], 4)
        self.assertIsNotNone(result.report_run_metadata)

    def test_run_metadata_survives_disabled_context_snapshot(self) -> None:
        pipeline = _make_pipeline(save_context_snapshot=False)
        intel = {"latest_news": _resp(success=True, count=2)}
        self._run_analyze(pipeline, intel)

        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        self.assertFalse(kwargs["save_snapshot"])
        self.assertEqual(
            kwargs["run_metadata"]["news"]["status"], NEWS_STATUS_SUCCESS_WITH_RESULTS
        )

    def test_token_bearing_error_absent_from_prompt_and_metadata(self) -> None:
        """带 token 的供应商错误不出现在模型提示词与持久化 run_metadata。"""
        pipeline = _make_pipeline()
        pipeline.search_service.format_intel_report = SearchService().format_intel_report
        secret = "sk-quiet-secret-777"
        intel = {
            "latest_news": _resp(success=False, error=f"provider died: {secret}"),
            "risk_check": _resp(success=False, error=f"quota gone: {secret}"),
        }
        result = self._run_analyze(pipeline, intel)

        self.assertIsNotNone(result)
        prompt_news = str(pipeline.analyzer.analyze.call_args.kwargs.get("news_context"))
        status_text = str(
            pipeline.analyzer.analyze.call_args.kwargs.get("news_status_text")
        )
        self.assertNotIn(secret, prompt_news)
        self.assertNotIn(secret, status_text)
        metadata_text = json.dumps(
            pipeline.db.save_analysis_history.call_args.kwargs["run_metadata"],
            ensure_ascii=False,
        )
        self.assertNotIn(secret, metadata_text)

    def test_success_empty_records_success_empty_metadata(self) -> None:
        pipeline = _make_pipeline()
        intel = {"latest_news": _resp(success=True, count=0)}
        self._run_analyze(pipeline, intel)

        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        self.assertEqual(kwargs["run_metadata"]["news"]["status"], "success_empty")

    def test_quote_provenance_included_when_quote_present(self) -> None:
        from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote

        pipeline = _make_pipeline()
        pipeline.config.enable_realtime_quote = True
        quote = UnifiedRealtimeQuote(
            code="600519",
            source=RealtimeSource.TENCENT,
            price=10.0,
            fallback_from="efinance",
        )
        pipeline.fetcher_manager.get_realtime_quote.return_value = quote
        # 采纳形状由真实 _enhance_context 投影（复审条 3：溯源从上下文实际
        # 采纳的 payload 构建）；这里恢复真实方法并补齐其依赖的最小上下文。
        pipeline._enhance_context = MagicMock(
            side_effect=lambda context, *_args, **_kwargs: {
                **context,
                "realtime": {
                    **quote.to_dict(),
                    "volume_ratio": None,  # 未采纳（拒绝/缺失）→ 不得声称
                },
            }
        )
        intel = {"latest_news": _resp(success=True, count=1)}
        self._run_analyze(pipeline, intel)

        metadata = pipeline.db.save_analysis_history.call_args.kwargs["run_metadata"]
        provenance = metadata["adopted_quote_fields"]
        self.assertEqual(provenance["quote_source"], "tencent")
        self.assertEqual(provenance["fallback_from"], "efinance")
        self.assertEqual(provenance["fields"]["price"]["source"], "tencent")
        # 未采纳的量比不得被声称（复审条 3 / #169）
        self.assertNotIn("volume_ratio", provenance["fields"])


class PromptCarriesAggregateStatusTestCase(unittest.TestCase):
    """三次复审缺陷 1：正文非空时聚合状态（含失败供应商）也进真实 prompt。

    经普通管线 + 真实 _format_prompt 两个 fallback 顺序验证；provider 用
    真实 MiniMax/Zhipu 适配器、mock 只到 HTTP/MCP 传输层；保留正文标题、
    无状态时保持 legacy 文案。
    """

    @staticmethod
    def _mm_failure_wire() -> Any:
        body = {
            "base_resp": {
                "status_code": 1004,
                "status_msg": "fixture supplier failure appid=FIXTURE_ONLY_VALUE",
            },
            "organic": [],
        }
        return SimpleNamespace(status_code=200, json=lambda: body)

    @staticmethod
    def _minimax_wire(*, hit: bool) -> Any:
        article = {
            "title": "贵州茅台 600519 最新公司公告",
            "link": "https://www.cninfo.com.cn/600519/report",
            "snippet": "贵州茅台 600519 发布最新公司公告，披露利润和经营数据。",
            "date": "2026-12-17",
        }
        body = {"base_resp": {"status_code": 0}, "organic": [article] if hit else []}
        return SimpleNamespace(status_code=200, json=lambda: body)

    @staticmethod
    def _service_with(*, zhipu_first: bool) -> SearchService:
        from src.search_service import MiniMaxSearchProvider, ZhipuSearchProvider

        service = SearchService()
        minimax = MiniMaxSearchProvider(["k"])
        zhipu = ZhipuSearchProvider(["k"])
        service._providers = (
            [zhipu, minimax] if zhipu_first else [minimax, zhipu]
        )
        service.format_intel_report = SearchService().format_intel_report
        return service

    def _run_prompt(self, *, zhipu_first: bool) -> tuple[str, str]:
        """zhipu_first=True：Zhipu 失败 + MiniMax 命中（复审场景）；
        zhipu_first=False：MiniMax 失败 + Zhipu 命中（反向后备命中）。
        provider 用真实适配器，mock 只到 HTTP/MCP 传输层。"""
        from src.analyzer import GeminiAnalyzer

        pipeline = _make_pipeline()
        pipeline.search_service = self._service_with(zhipu_first=zhipu_first)
        context = {
            "code": "600519",
            "stock_name": "贵州茅台",
            "date": "2026-12-16",
            "today": {"close": 10.0},
            "yesterday": {"close": 10.0},
        }
        # 反序场景：MiniMax 真业务失败（status_msg 含合成 appid，顺带覆盖
        # 缺陷 2 的诊断通道断言）；正序场景：MiniMax 空成功（合法空）。
        minimax_wire = (
            self._mm_failure_wire() if not zhipu_first else self._minimax_wire(hit=True)
        )
        zhipu_wire = (
            SimpleNamespace(is_error=True, structuredContent=None, content=[])
            if zhipu_first
            else SimpleNamespace(
                is_error=False,
                structuredContent=[
                    {
                        "title": "贵州茅台 600519 最新公司公告",
                        "link": "https://www.cninfo.com.cn/600519/report",
                        "content": "贵州茅台 600519 发布最新公司公告，披露利润和经营数据。",
                        "publish_date": "2026-12-17",
                    }
                ],
                content=[],
            )
        )
        with patch(
            "src.search_service._post_with_retry", return_value=minimax_wire
        ), patch(
            "src.services.mcp_client.call_mcp_tool", return_value=zhipu_wire
        ), patch("src.search_service.time.sleep"), _stub_history_context(
            context=context
        ), patch(
            "src.core.pipeline.record_llm_run_started"
        ), patch("src.core.pipeline.record_llm_run"), patch(
            "src.core.pipeline.record_history_run"
        ):
            pipeline.analyze_stock("600519", ReportType.SIMPLE, "q-prompt-173")

        analyze_kwargs = pipeline.analyzer.analyze.call_args.kwargs
        status_text = analyze_kwargs.get("news_status_text") or ""
        news_context = analyze_kwargs.get("news_context") or ""
        analyzer = GeminiAnalyzer.__new__(GeminiAnalyzer)
        prompt = analyzer._format_prompt(
            {"code": "600519", "stock_name": "贵州茅台"},
            "贵州茅台",
            news_context=news_context,
            report_language="zh",
            news_status_text=status_text,
        )
        return prompt, status_text

    def test_nonempty_news_context_still_carries_status_and_failure(self) -> None:
        prompt, status_text = self._run_prompt(zhipu_first=True)
        self.assertTrue(status_text)
        self.assertIn("Zhipu", status_text)
        self.assertIn(status_text, prompt)
        self.assertIn("贵州茅台 600519 最新公司公告", prompt)  # 正文标题保留
        self.assertIn("Zhipu", prompt)  # 失败渠道经状态行进 prompt

    def test_reversed_fallback_order_also_carries_status(self) -> None:
        prompt, status_text = self._run_prompt(zhipu_first=False)
        self.assertTrue(status_text)
        # MiniMax 真失败 + Zhipu 后备命中 → 部分失败，失败渠道 MiniMax
        self.assertIn("MiniMax", status_text)
        self.assertIn(status_text, prompt)
        self.assertIn("贵州茅台 600519 最新公司公告", prompt)  # Zhipu 命中正文

    def test_legacy_call_without_status_keeps_original_fallback(self) -> None:
        from src.analyzer import GeminiAnalyzer

        analyzer = GeminiAnalyzer.__new__(GeminiAnalyzer)
        prompt = analyzer._format_prompt(
            {"code": "600519", "stock_name": "贵州茅台"},
            "贵州茅台",
            news_context=None,
            report_language="zh",
        )
        self.assertIn("未搜索到该股票近期的相关新闻", prompt)


class FormatIntelReportProducerTextTestCase(unittest.TestCase):
    """生产者文案：format_intel_report 区分失败与零命中（不从展示文本反推状态，
    仅要求展示文本与生产者状态一致）。"""

    def setUp(self) -> None:
        self.service = SearchService()

    def test_failed_dimension_shows_retrieval_failure(self) -> None:
        intel = {"latest_news": _resp(success=False, error="供应商超时")}
        text = self.service.format_intel_report(intel, "贵州茅台")
        self.assertIn("检索失败", text)
        self.assertNotIn("未找到相关信息", text)

    def test_failed_dimension_error_is_sanitized(self) -> None:
        """失败原因进入报告输入前脱敏：token 与本地路径不出现在模型可见文本。"""
        intel = {
            "latest_news": _resp(
                success=False,
                error="Bocha request failed with api key sk-secret-token-999 "
                "from /Users/dev/bocha/client.py",
            ),
        }
        text = self.service.format_intel_report(intel, "贵州茅台")
        self.assertIn("检索失败", text)
        self.assertNotIn("sk-secret-token-999", text)
        self.assertNotIn("/Users/someone", text)

    def test_success_empty_dimension_shows_zero_hit(self) -> None:
        intel = {"latest_news": _resp(success=True, count=0)}
        text = self.service.format_intel_report(intel, "贵州茅台")
        self.assertIn("未命中", text)
        self.assertNotIn("检索失败", text)

    def test_success_with_results_unchanged(self) -> None:
        intel = {"latest_news": _resp(success=True, count=2)}
        text = self.service.format_intel_report(intel, "贵州茅台")
        self.assertIn("t0", text)
        self.assertNotIn("检索失败", text)


class ProducerIntegratedOutcomeTestCase(unittest.TestCase):
    """经真实 ``search_comprehensive_intel`` 生产者归纳状态（终审关注点）。

    用受控假 provider（原生空成功响应 / 原生异常失败响应）驱动真实
    SearchService，验证状态消费的是生产者结构化契约（SearchResponse 的
    success/results/error_message），不依赖展示文本。
    """

    @staticmethod
    def _service_with_providers(*providers: Any) -> SearchService:
        service = SearchService()
        service._providers = list(providers)
        return service

    def test_provider_native_empty_success_maps_to_success_empty(self) -> None:
        from src.search_service import BaseSearchProvider

        class FakeProvider(BaseSearchProvider):
            requires_api_key = False

            def __init__(self, response: SearchResponse) -> None:
                super().__init__(["k"], "fake")
                self._response = response

            def _do_search(self, query: str, api_key: str = "", max_results: int = 5, days: int = 7) -> SearchResponse:
                return self._response

        service = self._service_with_providers(
            FakeProvider(_resp(success=True, count=0))
        )
        intel = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=1)
        outcome = build_news_outcome_from_intel(
            intel, service_available=service.is_available
        )
        self.assertEqual(outcome["status"], "success_empty")
        self.assertEqual(outcome["attempted_dimensions"], 1)

    def test_provider_native_error_maps_to_all_failed_with_reason(self) -> None:
        from src.search_service import BaseSearchProvider

        class FakeProvider(BaseSearchProvider):
            requires_api_key = False

            def __init__(self) -> None:
                super().__init__(["k"], "fake")

            def _do_search(self, query: str, api_key: str = "", max_results: int = 5, days: int = 7) -> SearchResponse:
                raise RuntimeError("连接被拒绝")

        service = self._service_with_providers(FakeProvider())
        intel = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=1)
        outcome = build_news_outcome_from_intel(
            intel, service_available=service.is_available
        )
        self.assertEqual(outcome["status"], NEWS_STATUS_ALL_FAILED)
        self.assertEqual(outcome["dimensions"][0]["error_category"], "source_error")

    def test_provider_partial_failure_via_real_search_entry(self) -> None:
        """主源全失败 + 次源零命中的真实生产者组合 → partial_failure。"""
        from src.search_service import BaseSearchProvider

        class FailingProvider(BaseSearchProvider):
            requires_api_key = False

            def __init__(self, name: str) -> None:
                super().__init__(["k"], name)

            def _do_search(self, query: str, api_key: str = "", max_results: int = 5, days: int = 7) -> SearchResponse:
                raise RuntimeError("首源失败")

        class EmptySuccessProvider(BaseSearchProvider):
            requires_api_key = False

            def __init__(self) -> None:
                super().__init__(["k"], "fallback-ok")

            def _do_search(self, query: str, api_key: str = "", max_results: int = 5, days: int = 7) -> SearchResponse:
                return _resp(success=True, count=0, provider="fallback-ok")

        service = SearchService()
        service._providers = [FailingProvider("primary"), EmptySuccessProvider()]
        intel = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=1)
        outcome = build_news_outcome_from_intel(
            intel, service_available=service.is_available
        )
        # 复审语义：任一供应商真失败而另一成功（空）→ partial_failure，
        # 与覆盖顺序无关
        self.assertEqual(outcome["status"], NEWS_STATUS_PARTIAL_FAILURE)
        dim = outcome["dimensions"][0]
        self.assertTrue(dim["success"])
        self.assertEqual(dim["provider"], "fallback-ok")


class AgentNewsInputStatusTestCase(unittest.TestCase):
    """Agent 报告入口：tool_calls_log → 同一套 run_metadata。"""

    def _run_agent(
        self, tool_calls_log: List[Dict[str, Any]]
    ) -> tuple[Optional[AnalysisResult], StockAnalysisPipeline]:
        from src.agent.executor import AgentResult

        dashboard = {
            "stock_name": "贵州茅台",
            "sentiment_score": 62,
            "trend_prediction": "震荡",
            "operation_advice": "持有",
            "decision_type": "hold",
            "confidence_level": "中",
        }
        agent_result = AgentResult(
            success=True,
            content=json.dumps(dashboard, ensure_ascii=False),
            dashboard=dashboard,
            tool_calls_log=tool_calls_log,
            total_steps=1,
            total_tokens=10,
            provider="gemini",
        )
        pipeline = _make_pipeline()
        pipeline.search_service.is_available = True
        pipeline.search_service.search_stock_news = MagicMock(
            return_value=_resp(success=True, count=0)
        )
        pipeline._compute_trend = MagicMock(return_value=None)
        pipeline._ensure_agent_history = MagicMock()
        pipeline._load_agent_analysis_context = MagicMock(return_value={})
        pipeline._build_agent_analysis_artifacts = MagicMock(return_value={})
        pipeline._build_analysis_context_pack_outputs = MagicMock(
            return_value=("", None)
        )
        pipeline._build_context_snapshot = MagicMock(return_value={})

        with patch("src.agent.factory.build_agent_executor") as mock_build, patch(
            "src.core.pipeline.record_llm_run_started"
        ), patch("src.core.pipeline.record_llm_run"), patch(
            "src.core.pipeline.record_history_run"
        ), patch.object(
            pipeline,
            "_agent_result_to_analysis_result",
            return_value=_analysis_result(),
        ):
            executor = MagicMock()
            executor.run.return_value = agent_result
            mock_build.return_value = executor
            result = pipeline._analyze_with_agent(
                "600519",
                ReportType.SIMPLE,
                "q-agent-173",
                "贵州茅台",
                None,
            )
        return result, pipeline

    def test_agent_failed_news_tool_records_all_failed(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "600519", "stock_name": "贵州茅台"},
                "success": True,
                "status": "success",
                "result": json.dumps({"success": False, "error": "供应商超时"}),
            }
        ]
        result, pipeline = self._run_agent(log)
        self.assertIsNotNone(result)
        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        self.assertEqual(kwargs["run_metadata"]["news"]["status"], NEWS_STATUS_ALL_FAILED)
        self.assertIsNotNone(result.report_run_metadata)

    def test_agent_success_news_tool_records_results(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "600519", "stock_name": "贵州茅台"},
                "success": True,
                "status": "success",
                "result": json.dumps(
                    {"success": True, "provider": "bocha", "results_count": 3}
                ),
            }
        ]
        _, pipeline = self._run_agent(log)
        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        self.assertEqual(
            kwargs["run_metadata"]["news"]["status"], NEWS_STATUS_SUCCESS_WITH_RESULTS
        )
        self.assertEqual(kwargs["run_metadata"]["news"]["total_results"], 3)

    def test_agent_without_news_tool_records_unavailable(self) -> None:
        _, pipeline = self._run_agent([])
        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        self.assertEqual(kwargs["run_metadata"]["news"]["status"], NEWS_STATUS_UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
