# -*- coding: utf-8 -*-
"""Issue #175：报告资讯的记录级归属与版本冻结。

覆盖验收：
- 同一 URL 被不同证券 / 同一证券多次报告采用时，各报告读回当次证据和版本；
- 报告保存时冻结本次采用的标准化证据（title/snippet/url/source/date + 归类），
  原子地随报告写入（复用 #173 run_metadata 窄持久化路径）；
- 已知空数组与旧报告无归属信息区分；晚到/后补资讯单独展示；
- 历史资讯读取的 删除/读失败/成功空 三态准确。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.analyzer import AnalysisResult
from src.config import Config
from src.core.pipeline import StockAnalysisPipeline
from src.enums import ReportType
from src.search_service import SearchResponse, SearchResult, SearchService
from src.storage import DatabaseManager
from tests.test_pipeline_news_input_status import _make_pipeline, _stub_history_context

SAME_URL = "https://fixture.invalid/versioned-article"


def _news_response(label: str, *, url: str = SAME_URL, provider: str = "Fixture") -> SearchResponse:
    news = SearchResult(
        title=label,
        url=url,
        snippet=f"{label} 固定测试正文",
        source="模拟新闻响应",
        published_date=datetime.now().astimezone().date().isoformat(),
    )
    return SearchResponse(query=label, results=[news], provider=provider, success=True)


def _multi_news_response(
    count: int,
    *,
    prefix: str = "t",
    provider: str = "Fixture",
    fifth_url: Optional[str] = None,
) -> SearchResponse:
    results = [
        SearchResult(
            title=f"{prefix}{i}",
            url=(fifth_url if i == 4 else f"https://fixture.invalid/{prefix}-{i}"),
            snippet=f"{prefix}{i} 固定测试正文",
            source="模拟新闻响应",
            published_date=datetime.now().astimezone().date().isoformat(),
        )
        for i in range(count)
    ]
    return SearchResponse(query=prefix, results=results, provider=provider, success=True)


class AdoptedNewsFreezeTestCase(unittest.TestCase):
    """普通报告入口：保存时把本次真正采用的资讯证据冻结进 run_metadata。"""

    def _run_analyze(
        self,
        pipeline: StockAnalysisPipeline,
        intel: Optional[Dict[str, SearchResponse]],
    ) -> tuple[Optional[AnalysisResult], Dict[str, Any]]:
        context = {
            "code": "600519",
            "stock_name": "贵州茅台",
            "date": "2026-12-17",
            "today": {"close": 10.0},
            "yesterday": {"close": 10.0},
        }
        with _stub_history_context(context=context), patch(
            "src.core.pipeline.record_llm_run_started"
        ), patch("src.core.pipeline.record_llm_run"), patch(
            "src.core.pipeline.record_history_run"
        ):
            pipeline.search_service.search_comprehensive_intel.return_value = intel
            result = pipeline.analyze_stock("600519", ReportType.SIMPLE, "q-news-175")
        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        return result, kwargs

    def test_normal_path_freezes_adopted_news_evidence(self) -> None:
        pipeline = _make_pipeline(save_context_snapshot=False)
        pipeline.search_service.format_intel_report = SearchService().format_intel_report
        intel = {
            "latest_news": _news_response("A1-original"),
            "risk_check": SearchResponse(
                query="风险", results=[], provider="Fixture", success=False, error_message="限流"
            ),
        }
        result, kwargs = self._run_analyze(pipeline, intel)

        self.assertIsNotNone(result)
        adopted = kwargs["run_metadata"]["adopted_news"]
        self.assertEqual(len(adopted), 1)
        item = adopted[0]
        self.assertEqual(item["title"], "A1-original")
        self.assertEqual(item["url"], SAME_URL)
        self.assertEqual(item["snippet"], "A1-original 固定测试正文")
        self.assertEqual(item["dimension"], "latest_news")
        self.assertEqual(item["provider"], "Fixture")
        self.assertEqual(item["source"], "模拟新闻响应")
        self.assertTrue(item["published_date"])
        # run_metadata 信封整体随报告一次落库（冻结值，不是池行 ID）
        self.assertNotIn("news_intel_id", item)

    def test_adopted_news_matches_real_formatter_projection(self) -> None:
        """冻结证据与真实提示词投影同源：display_order 维度、每维前 4 条。

        协调者根回放反例：第 5 条及非展示维度不进提示词，不得声称 adopted。
        """
        from src.search_service import SearchService as RealSearchService

        pipeline = _make_pipeline(save_context_snapshot=False)
        pipeline.search_service.format_intel_report = RealSearchService().format_intel_report
        fifth_url = "https://fixture.invalid/fifth"
        off_order_url = "https://fixture.invalid/off-order"
        intel = {
            "latest_news": _multi_news_response(5, fifth_url=fifth_url),
            "risk_check": _multi_news_response(2, prefix="风险"),
            # 非展示维度：真实 formatter 不会输出
            "social_sentiment": _news_response("社媒0", url=off_order_url),
        }
        _, kwargs = self._run_analyze(pipeline, intel)

        adopted = kwargs["run_metadata"]["adopted_news"]
        adopted_urls = {item["url"] for item in adopted}
        # 第 5 条与未展示维度不进提示词，也不得进冻结证据
        self.assertNotIn(fifth_url, adopted_urls)
        self.assertNotIn(off_order_url, adopted_urls)
        # 每个展示维度只冻结前 4 条
        latest_adopted = [i for i in adopted if i["dimension"] == "latest_news"]
        risk_adopted = [i for i in adopted if i["dimension"] == "risk_check"]
        self.assertEqual(len(latest_adopted), 4)
        self.assertEqual(len(risk_adopted), 2)
        # 冻结顺序与 formatter 展示顺序一致（latest 4 条在前，risk 2 条在后）
        self.assertEqual(
            [i["dimension"] for i in adopted],
            ["latest_news"] * 4 + ["risk_check"] * 2,
        )
        # 提示词（真实 formatter 输出）与冻结证据一致：第 5 条两边都不出现
        prompt = pipeline.analyzer.analyze.call_args.kwargs.get("news_context") or ""
        self.assertNotIn("t4", prompt)

    def test_normal_path_freezes_known_empty_when_service_unavailable(self) -> None:
        pipeline = _make_pipeline(save_context_snapshot=False)
        pipeline.search_service.is_available = False
        _, kwargs = self._run_analyze(pipeline, None)

        # 检索不可用是"已知零采用"，与旧记录"无归属信息"（缺键）区分
        self.assertEqual(kwargs["run_metadata"]["adopted_news"], [])

    def test_local_directory_without_web_is_not_adopted_news(self) -> None:
        pipeline = _make_pipeline(save_context_snapshot=False)
        pipeline.search_service.is_available = False
        cfg = pipeline.config
        cfg.ifind_http_announcements = cfg.ifind_http_eligible = True
        cfg.ifind_http_refresh_token = "fixture"
        cfg.ifind_http_timeout_seconds = 5
        cfg.get_effective_news_window_days = lambda: 3
        with patch("data_provider.ifind_http_daily_adapter._resolve_access_token", return_value="fixture"), patch(
            "data_provider.ifind_http_daily_adapter._http_api_curl_post",
            return_value=(200, b'{"errorcode":0,"dataVol":0,"tables":[]}'),
        ) as post:
            _, kwargs = self._run_analyze(pipeline, None)
        post.assert_called_once()
        self.assertEqual(kwargs["run_metadata"]["announcements"]["status"], "empty")
        self.assertFalse(kwargs["run_metadata"]["news"]["service_available"])
        self.assertEqual(kwargs["run_metadata"]["adopted_news"], [])

    def test_normal_path_freezes_known_empty_when_zero_results(self) -> None:
        pipeline = _make_pipeline(save_context_snapshot=False)
        _, kwargs = self._run_analyze(pipeline, {})

        self.assertEqual(kwargs["run_metadata"]["adopted_news"], [])

    def test_adopted_news_carries_content_fingerprint(self) -> None:
        """冻结条目携带窄内容指纹：展示截断与版本标识分开（复审反例）。

        真实模型收到超过 150 字的摘要；指纹必须在截断前的完整内容上计算，
        否则同 URL/标题/来源、仅末尾不同的真更正会被当成同一版本消失。
        真实日期变化同样是版本变化。
        """
        pipeline = _make_pipeline(save_context_snapshot=False)
        pipeline.search_service.format_intel_report = SearchService().format_intel_report
        long_snippet = "x" * 150 + "-TAIL-ORIGINAL"
        date_only = datetime.now().astimezone().date().isoformat()
        intel = {
            "latest_news": SearchResponse(
                query="q",
                results=[
                    SearchResult(
                        title="长文",
                        url=SAME_URL,
                        snippet=long_snippet,
                        source="模拟新闻响应",
                        published_date=date_only,
                    )
                ],
                provider="Fixture",
                success=True,
            )
        }
        _, kwargs = self._run_analyze(pipeline, intel)

        adopted = kwargs["run_metadata"]["adopted_news"]
        self.assertEqual(len(adopted), 1)
        item = adopted[0]
        # 展示截断保持 150（提示词契约），指纹基于完整内容
        self.assertEqual(len(item["snippet"]), 150)
        fingerprint = item.get("fingerprint")
        self.assertTrue(fingerprint)
        # 同版本（完整内容一致）指纹稳定
        same = dict(item)
        same["snippet"] = long_snippet
        # 不同末尾 → 不同指纹
        corrected = "x" * 150 + "-TAIL-CORRECTED"
        from src.services.report_input_status import _frozen_news_item

        other = _frozen_news_item(
            title="长文",
            snippet=corrected,
            url=SAME_URL,
            source="模拟新闻响应",
            published_date=date_only,
            dimension="latest_news",
            provider="Fixture",
        )
        self.assertNotEqual(other["fingerprint"], fingerprint)
        # 日期变化 → 不同指纹
        other_date = _frozen_news_item(
            title="长文",
            snippet=long_snippet,
            url=SAME_URL,
            source="模拟新闻响应",
            published_date="2020-01-01",
            dimension="latest_news",
            provider="Fixture",
        )
        self.assertNotEqual(other_date["fingerprint"], fingerprint)

    def test_linkless_same_version_not_republished_as_supplement(self) -> None:
        """无链接同版本行不作为重复 supplement 复发（最终复审 4）。

        冻结 url='' （date-only 发布）与池行内部合成键（no-url:...、
        midnight）指纹应判同版本；公开读取映射不暴露 no-url: 伪链接。
        非午夜的不同发布时间仍是不同版本。
        """
        from src.services.report_input_status import (
            _frozen_news_item,
            news_content_fingerprint,
            public_news_url,
        )

        day = datetime.now().astimezone().date().isoformat()
        frozen = _frozen_news_item(
            title="Identical observed news",
            snippet="Same article and body",
            url="",
            source="Example press",
            published_date=day,
            dimension="latest_news",
            provider="Fixture",
        )
        # 内部合成键在指纹与公开映射里都规范化为空公开 URL
        synthetic_key = f"no-url:600519:{'a' * 32}"
        self.assertEqual(public_news_url(synthetic_key), "")
        self.assertEqual(public_news_url(""), "")
        self.assertEqual(
            news_content_fingerprint(
                url=synthetic_key,
                title="Identical observed news",
                snippet="Same article and body",
                source="Example press",
                published_date=f"{day} 00:00:00",
            ),
            frozen["fingerprint"],
            "date-only 与午夜发布 + 合成键应与冻结同版本指纹一致",
        )
        # 非午夜的不同发布时间是不同版本，不折叠
        timed = news_content_fingerprint(
            url="",
            title="Identical observed news",
            snippet="Same article and body",
            source="Example press",
            published_date=f"{day}T07:30:00",
        )
        self.assertNotEqual(timed, frozen["fingerprint"])
        # date-only 与显式午夜字符串是同一版本
        midnight = news_content_fingerprint(
            url="",
            title="Identical observed news",
            snippet="Same article and body",
            source="Example press",
            published_date=f"{day}T00:00:00",
        )
        self.assertEqual(midnight, frozen["fingerprint"])

    def test_adopted_news_is_bounded(self) -> None:
        pipeline = _make_pipeline(save_context_snapshot=False)
        results = [
            SearchResult(
                title=f"t{i}",
                url=f"u{i}",
                snippet="x" * 500,
                source="源",
                published_date="2026-12-17",
            )
            for i in range(60)
        ]
        intel = {"latest_news": SearchResponse(query="q", results=results, provider="Fixture", success=True)}
        _, kwargs = self._run_analyze(pipeline, intel)

        adopted = kwargs["run_metadata"]["adopted_news"]
        self.assertLessEqual(len(adopted), 50)
        for item in adopted:
            self.assertLessEqual(len(item["snippet"]), 200)


class AgentAdoptedNewsFreezeTestCase(unittest.TestCase):
    """Agent 报告入口：从 tool_calls_log 冻结模型可见的资讯证据。"""

    def _run_agent(
        self, tool_calls_log: List[Dict[str, Any]], *, with_catalog: bool = False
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
        if with_catalog:
            cfg = pipeline.config
            cfg.ifind_http_announcements = cfg.ifind_http_eligible = True
            cfg.ifind_http_refresh_token = "fixture"
            cfg.ifind_http_timeout_seconds = 5
            cfg.get_effective_news_window_days = lambda: 3
        pipeline.search_service.is_available = True
        pipeline.search_service.search_stock_news = MagicMock(
            return_value=SearchResponse(query="q", results=[], provider="Fixture", success=True)
        )
        pipeline._compute_trend = MagicMock(return_value=None)
        pipeline._ensure_agent_history = MagicMock()
        pipeline._load_agent_analysis_context = MagicMock(return_value={})
        pipeline._build_agent_analysis_artifacts = MagicMock(return_value={})
        pipeline._build_analysis_context_pack_outputs = MagicMock(return_value=("", None))
        pipeline._build_context_snapshot = MagicMock(return_value={})

        with patch("src.agent.factory.build_agent_executor") as mock_build, patch(
            "src.core.pipeline.record_llm_run_started"
        ), patch("src.core.pipeline.record_llm_run"), patch(
            "src.core.pipeline.record_history_run"
        ), patch.object(
            pipeline,
            "_agent_result_to_analysis_result",
            return_value=AnalysisResult(
                code="600519",
                name="贵州茅台",
                sentiment_score=62,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
        ):
            executor = MagicMock()
            executor.run.return_value = agent_result
            mock_build.return_value = executor
            result = pipeline._analyze_with_agent(
                "600519",
                ReportType.SIMPLE,
                "q-agent-175",
                "贵州茅台",
                None,
            )
        return result, pipeline

    def test_agent_catalog_failure_independent_from_web(self) -> None:
        with patch("data_provider.ifind_http_daily_adapter._resolve_access_token", return_value="fixture"), patch(
            "data_provider.ifind_http_daily_adapter._http_api_curl_post", return_value=(403, b""),
        ) as post:
            _, pipeline = self._run_agent([], with_catalog=True)
        self.assertEqual(post.call_count, 2)
        metadata = pipeline.db.save_analysis_history.call_args.kwargs["run_metadata"]
        self.assertEqual(metadata["announcements"]["status"], "unavailable")
        self.assertEqual(metadata["adopted_news"], [])

    def test_agent_path_freezes_tool_log_evidence(self) -> None:
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "600519", "stock_name": "贵州茅台"},
                "success": True,
                "result": json.dumps(
                    {
                        "success": True,
                        "provider": "bocha",
                        "results_count": 1,
                        "results": [
                            {
                                "title": "工具返回标题",
                                "snippet": "工具返回摘要",
                                "url": "https://fixture.invalid/tool-article",
                                "source": "工具源",
                                "published_date": "2026-12-17",
                            }
                        ],
                    }
                ),
            }
        ]
        result, pipeline = self._run_agent(log)
        self.assertIsNotNone(result)
        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        adopted = kwargs["run_metadata"]["adopted_news"]
        self.assertEqual(len(adopted), 1)
        self.assertEqual(adopted[0]["title"], "工具返回标题")
        self.assertEqual(adopted[0]["url"], "https://fixture.invalid/tool-article")
        self.assertEqual(adopted[0]["provider"], "bocha")

    def test_agent_adopted_news_scoped_to_current_security(self) -> None:
        """并发比较研究：A 报告只冻结本证券的工具证据（复审反例）。

        runner 记录条目携带 arguments；另一证券（000001）的
        search_stock_news 结果不得进入 600519 报告的 adopted。
        """
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "600519", "stock_name": "贵州茅台"},
                "success": True,
                "result": json.dumps(
                    {
                        "success": True,
                        "provider": "bocha",
                        "results_count": 1,
                        "results": [
                            {
                                "title": "A 的文章",
                                "snippet": "A 正文",
                                "url": "https://fixture.invalid/a-only",
                                "source": "源",
                                "published_date": "2026-12-17",
                            }
                        ],
                    }
                ),
            },
            {
                "step": 2,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "000001", "stock_name": "平安银行"},
                "success": True,
                "result": json.dumps(
                    {
                        "success": True,
                        "provider": "bocha",
                        "results_count": 1,
                        "results": [
                            {
                                "title": "B security only",
                                "snippet": "Text belonging only to B",
                                "url": "https://fixture.invalid/b-only",
                                "source": "源",
                                "published_date": "2026-12-17",
                            }
                        ],
                    }
                ),
            },
            {
                "step": 3,
                "tool": "search_comprehensive_intel",
                "arguments": {"stock_code": "sh600519", "stock_name": "贵州茅台"},
                "success": True,
                "result": json.dumps(
                    {
                        "status": "ok",
                        "dimensions": {
                            "latest_news": {
                                "success": True,
                                "provider": "bocha",
                                "results_count": 1,
                                "results": [
                                    {
                                        "title": "A 综合文章",
                                        "snippet": "A 综合正文",
                                        "url": "https://fixture.invalid/a-intel",
                                        "source": "源",
                                        "published_date": "2026-12-17",
                                    }
                                ],
                            }
                        },
                    }
                ),
            },
        ]
        result, pipeline = self._run_agent(log)
        self.assertIsNotNone(result)
        adopted = pipeline.db.save_analysis_history.call_args.kwargs[
            "run_metadata"
        ]["adopted_news"]
        titles = [i["title"] for i in adopted]
        self.assertIn("A 的文章", titles)
        self.assertIn("A 综合文章", titles, "股票代码变体（sh600519）归一后应匹配")
        self.assertNotIn(
            "B security only", titles, "他证券的工具结果不得进入本报告 adopted"
        )

    def test_agent_path_without_news_tool_freezes_known_empty(self) -> None:
        _, pipeline = self._run_agent([])
        kwargs = pipeline.db.save_analysis_history.call_args.kwargs
        self.assertEqual(kwargs["run_metadata"]["adopted_news"], [])

    def test_agent_news_outcome_scoped_to_current_security(self) -> None:
        """状态聚合与冻结证据用同一份按证券过滤的工具日志（最终复审 1）。

        目标 A 超时、比较研究 B 成功：A 报告的 news 状态是 all_failed、
        零结果、adopted 空（此前状态把 B 的成功计入成 partial_failure）。
        真实 runner 形状：条目带 arguments/status/duration。
        """
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "600519", "stock_name": "贵州茅台"},
                "success": False,
                "status": "timeout",
                "duration": 30.0,
                "result_length": 120,
                "result": json.dumps(
                    {
                        "query": "target stock timeout",
                        "success": False,
                        "error_category": "timeout",
                        "error": "search failed",
                    }
                ),
            },
            {
                "step": 2,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "000001", "stock_name": "平安银行"},
                "success": True,
                "status": "success",
                "duration": 1.2,
                "result_length": 300,
                "result": json.dumps(
                    {
                        "success": True,
                        "provider": "Fixture",
                        "results_count": 1,
                        "results": [
                            {
                                "title": "B security only",
                                "snippet": "Text belonging only to B",
                                "url": "https://fixture.invalid/b-only",
                                "source": "源",
                                "published_date": "2026-12-17",
                            }
                        ],
                    }
                ),
            },
        ]
        result, pipeline = self._run_agent(log)
        self.assertIsNotNone(result)
        metadata = pipeline.db.save_analysis_history.call_args.kwargs["run_metadata"]
        self.assertEqual(metadata["news"]["status"], "all_failed")
        self.assertEqual(metadata["news"]["total_results"], 0)
        self.assertEqual(metadata["adopted_news"], [])

    def test_agent_news_outcome_inverse_success(self) -> None:
        """反向：A 成功、B 失败——A 的状态与冻结都只按 A。"""
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "600519", "stock_name": "贵州茅台"},
                "success": True,
                "status": "success",
                "duration": 1.0,
                "result_length": 300,
                "result": json.dumps(
                    {
                        "success": True,
                        "provider": "Fixture",
                        "results_count": 1,
                        "results": [
                            {
                                "title": "A 的文章",
                                "snippet": "A 正文",
                                "url": "https://fixture.invalid/a-only",
                                "source": "源",
                                "published_date": "2026-12-17",
                            }
                        ],
                    }
                ),
            },
            {
                "step": 2,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "000001", "stock_name": "平安银行"},
                "success": False,
                "status": "timeout",
                "duration": 30.0,
                "result_length": 100,
                "result": json.dumps({"success": False, "error_category": "timeout"}),
            },
        ]
        result, pipeline = self._run_agent(log)
        self.assertIsNotNone(result)
        metadata = pipeline.db.save_analysis_history.call_args.kwargs["run_metadata"]
        self.assertEqual(metadata["news"]["status"], "success_with_results")
        self.assertEqual(metadata["news"]["total_results"], 1)
        adopted = metadata["adopted_news"]
        self.assertEqual([i["title"] for i in adopted], ["A 的文章"])

    def test_agent_legal_target_empty_stays_success_empty(self) -> None:
        """合法目标零命中（无他证券条目干扰）：success_empty、adopted 空。"""
        log = [
            {
                "step": 1,
                "tool": "search_stock_news",
                "arguments": {"stock_code": "600519", "stock_name": "贵州茅台"},
                "success": True,
                "status": "success",
                "duration": 0.8,
                "result_length": 80,
                "result": json.dumps(
                    {"success": True, "provider": "Fixture", "results_count": 0}
                ),
            }
        ]
        result, pipeline = self._run_agent(log)
        self.assertIsNotNone(result)
        metadata = pipeline.db.save_analysis_history.call_args.kwargs["run_metadata"]
        self.assertEqual(metadata["news"]["status"], "success_empty")
        self.assertEqual(metadata["adopted_news"], [])

    def test_agent_comprehensive_handler_payload_matches_report_text(self) -> None:
        """真实综合工具 handler：payload 结构化条数与 report 文本投影一致。

        协调者根回放反例：handler 曾只带前 3 条结构化结果而文本含前 4 条。
        """
        from src.agent.tools import search_tools

        service = MagicMock()
        service.is_available = True
        intel = {
            "latest_news": _multi_news_response(5),
            "risk_check": _multi_news_response(2, prefix="风险"),
        }
        service.search_comprehensive_intel.return_value = intel
        service.format_intel_report = SearchService().format_intel_report
        with patch.object(search_tools, "_get_search_service", return_value=service), patch.object(
            search_tools, "_persist_news_response"
        ):
            payload = search_tools._handle_search_comprehensive_intel(
                "600519", "贵州茅台"
            )

        latest = payload["dimensions"]["latest_news"]
        self.assertEqual(len(latest["results"]), 4)
        self.assertEqual(latest["results"][3]["title"], "t3")
        # report 文本与 payload 同源：都含前 4 条、都不含第 5 条
        report = payload["report"]
        self.assertIn("t3", report)
        self.assertNotIn("t4", report)

        # 同一 payload 冻结出的证据与文本条数一致
        log = [
            {
                "step": 1,
                "tool": "search_comprehensive_intel",
                "arguments": {"stock_code": "600519", "stock_name": "贵州茅台"},
                "success": True,
                "result": json.dumps(payload, ensure_ascii=False),
            }
        ]
        result, pipeline = self._run_agent(log)
        self.assertIsNotNone(result)
        adopted = pipeline.db.save_analysis_history.call_args.kwargs["run_metadata"][
            "adopted_news"
        ]
        latest_adopted = [i for i in adopted if i["dimension"] == "latest_news"]
        self.assertEqual(len(latest_adopted), 4)


class _HistoryNewsFixture:
    """真库 + API 测试共享夹具（不直接收集测试）。"""

    def setUp(self) -> None:
        import src.auth as auth

        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self.report_day = datetime.now().astimezone().date().isoformat()
        self._db_path = os.path.join(self._temp_dir.name, "test_news_evidence.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()

    def _generate(
        self,
        code: str,
        name: str,
        query_id: str,
        label: str,
        *,
        search_available: bool = True,
    ) -> int:
        """经普通分析入口生成一份真库报告，返回记录 ID。"""
        pipeline = _make_pipeline(save_context_snapshot=False)
        pipeline.db = self.db
        pipeline.fetcher_manager.get_stock_name.return_value = name
        pipeline.analyzer.analyze.return_value = AnalysisResult(
            code=code,
            name=name,
            sentiment_score=62,
            trend_prediction="震荡",
            operation_advice="持有",
        )
        pipeline.search_service.is_available = search_available
        pipeline.search_service.search_stock_news = MagicMock(
            return_value=SearchResponse(query="q", results=[], provider="Fixture", success=True)
        )
        pipeline.search_service.format_intel_report = MagicMock(return_value=label)
        if search_available:
            pipeline.search_service.search_comprehensive_intel = MagicMock(
                return_value={"latest_news": _news_response(label)}
            )
        else:
            pipeline.search_service.search_comprehensive_intel = MagicMock(return_value={})
        context = {
            "code": code,
            "stock_name": name,
            "date": "2026-12-17",
            "today": {"close": 10.0},
            "yesterday": {"close": 10.0},
        }
        with _stub_history_context(context=context), patch(
            "src.core.pipeline.record_llm_run_started"
        ), patch("src.core.pipeline.record_llm_run"), patch(
            "src.core.pipeline.record_history_run"
        ):
            result = pipeline.analyze_stock(code, ReportType.SIMPLE, query_id)
        assert result is not None and result.code == code
        from src.storage import AnalysisHistory

        with self.db.get_session() as session:
            record = (
                session.query(AnalysisHistory)
                .filter_by(query_id=query_id, code=code)
                .order_by(AnalysisHistory.id.desc())
                .first()
            )
            assert record is not None
            return int(record.id)

    def _news_client(self):
        from pathlib import Path

        from fastapi.testclient import TestClient

        from api.app import create_app

        DatabaseManager.reset_instance()
        client = TestClient(
            create_app(static_dir=Path(self._temp_dir.name) / "static")
        )
        return client


class HistoryNewsEvidenceReadTestCase(_HistoryNewsFixture, unittest.TestCase):
    """真实 SQLite + 历史 API：读回按记录与证券隔离的证据版本。"""

    def test_same_url_versions_read_back_per_record_and_run(self) -> None:
        """共享批次查询与同证券重跑同 URL 时，各报告读回当次证据和版本。"""
        a1 = self._generate("600519", "贵州茅台", "shared-run", "A1-original")
        b1 = self._generate("000001", "平安银行", "shared-run", "B1-different-security")
        a2 = self._generate("600519", "贵州茅台", "separate-run", "A2-new-run")
        # 晚到的全局 URL 更新：摘要被 UPSERT 改写，不属于任何旧报告的采用版本
        self.db.save_news_intel(
            "600519", "贵州茅台", "later", "outside-run", _news_response("LATE-correction")
        )

        client = self._news_client()
        a1_data = client.get(f"/api/v1/history/{a1}/news").json()
        b1_data = client.get(f"/api/v1/history/{b1}/news").json()
        a2_data = client.get(f"/api/v1/history/{a2}/news").json()

        # A1：读回本次冻结版本，晚到摘要不覆盖
        self.assertEqual(a1_data["evidence_status"], "frozen")
        adopted_a1 = [i for i in a1_data["items"] if i["evidence_class"] == "adopted"]
        self.assertEqual(len(adopted_a1), 1)
        self.assertEqual(adopted_a1[0]["title"], "A1-original")
        self.assertEqual(adopted_a1[0]["snippet"], "A1-original 固定测试正文")
        # 晚到版本单独展示为 supplement
        supplements_a1 = [i for i in a1_data["items"] if i["evidence_class"] == "supplement"]
        self.assertEqual(len(supplements_a1), 1)
        self.assertEqual(supplements_a1[0]["snippet"], "LATE-correction 固定测试正文")

        # B1：不同证券共享批次查询 ID，读回本证券自己的证据，不串到 A1
        self.assertEqual(b1_data["evidence_status"], "frozen")
        adopted_b1 = [i for i in b1_data["items"] if i["evidence_class"] == "adopted"]
        self.assertEqual(len(adopted_b1), 1)
        self.assertEqual(adopted_b1[0]["title"], "B1-different-security")
        self.assertEqual(adopted_b1[0]["snippet"], "B1-different-security 固定测试正文")
        # LATE 行属于 600519，不进入 000001 的补充列表
        self.assertEqual(
            [i for i in b1_data["items"] if i["evidence_class"] == "supplement"], []
        )

        # A2：同证券的另一次运行读回自己的版本
        adopted_a2 = [i for i in a2_data["items"] if i["evidence_class"] == "adopted"]
        self.assertEqual(adopted_a2[0]["title"], "A2-new-run")
        self.assertEqual(adopted_a2[0]["snippet"], "A2-new-run 固定测试正文")

    def test_detail_readback_carries_adopted_news(self) -> None:
        a1 = self._generate("600519", "贵州茅台", "shared-run", "A1-original")
        client = self._news_client()
        detail = client.get(f"/api/v1/history/{a1}").json()
        adopted = detail["details"]["run_metadata"]["adopted_news"]
        self.assertEqual(adopted[0]["title"], "A1-original")
        self.assertEqual(adopted[0]["url"], SAME_URL)

    def test_frozen_known_empty_returns_200(self) -> None:
        record_id = self._generate(
            "600519", "贵州茅台", "empty-run", "none", search_available=False
        )
        client = self._news_client()
        response = client.get(f"/api/v1/history/{record_id}/news")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["evidence_status"], "frozen")
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["items"], [])

    def test_legacy_record_reads_stock_scoped_unknown_evidence(self) -> None:
        """旧记录无 adopted_news：归属未知，且共享查询 ID 不再串证券。"""
        legacy_metadata = {
            "version": 1,
            "query_id": "legacy-q",
            "stock_code": "600519",
            "news": {"status": "success_with_results", "service_available": True},
            "generated_at": "2026-12-01T00:00:00+00:00",
        }
        self.db.save_analysis_history(
            result=AnalysisResult(
                code="600519",
                name="贵州茅台",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="legacy-q",
            report_type="simple",
            news_content=None,
            run_metadata=legacy_metadata,
        )
        with self.db.get_session() as session:
            from src.storage import AnalysisHistory

            record_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="legacy-q", code="600519")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "旧查询",
            _news_response("本证券旧闻", url="https://fixture.invalid/a-stock"),
            query_context={"query_id": "legacy-q"},
        )
        self.db.save_news_intel(
            "000001",
            "平安银行",
            "latest_news",
            "旧查询",
            _news_response("他证券旧闻", url="https://fixture.invalid/other-stock"),
            query_context={"query_id": "legacy-q"},
        )

        client = self._news_client()
        data = client.get(f"/api/v1/history/{record_id}/news").json()
        self.assertEqual(data["evidence_status"], "unknown")
        for item in data["items"]:
            self.assertEqual(item["evidence_class"], "unknown")
        titles = [i["title"] for i in data["items"]]
        self.assertIn("本证券旧闻", titles)
        self.assertNotIn("他证券旧闻", titles)

    def test_missing_record_news_returns_404(self) -> None:
        client = self._news_client()
        response = client.get("/api/v1/history/999999/news")
        self.assertEqual(response.status_code, 404)

    def test_deleted_record_news_returns_404(self) -> None:
        a1 = self._generate("600519", "贵州茅台", "delete-run", "A1-original")
        client = self._news_client()
        deleted = client.request(
            "DELETE", "/api/v1/history", json={"record_ids": [a1]}
        )
        self.assertEqual(deleted.status_code, 200)
        response = client.get(f"/api/v1/history/{a1}/news")
        self.assertEqual(response.status_code, 404)

    def test_storage_failure_returns_500_not_empty(self) -> None:
        """读失败必须报错，不能伪装成空列表。"""
        a1 = self._generate("600519", "贵州茅台", "fail-run", "A1-original")
        client = self._news_client()
        with patch.object(
            DatabaseManager,
            "get_news_intel_in_window",
            side_effect=RuntimeError("disk io error"),
        ):
            response = client.get(f"/api/v1/history/{a1}/news")
        self.assertEqual(response.status_code, 500)
        # 脱敏：错误消息不携带异常细节
        self.assertNotIn("disk io error", response.text)

    def test_b_only_correction_is_visible_to_b_and_not_a(self) -> None:
        """B-only 的同 URL 修正：B 可见为后补，A 不再看到（#175 复审反例）。

        save_news_intel 的 UPSERT 若保留首写 code，修正内容会挂在首写
        证券名下：A 误见他人修正、B 反而看不到自己的修正。
        """
        a1 = self._generate("600519", "贵州茅台", "shared-run", "A1-original")
        b1 = self._generate("000001", "平安银行", "shared-run", "B1-different-security")
        # B-only 修正：同 URL，从 B 的证券与批次写入
        self.db.save_news_intel(
            "000001",
            "平安银行",
            "later",
            "outside-run",
            _news_response("B-only-correction"),
            query_context={"query_id": "shared-run"},
        )

        client = self._news_client()
        a1_data = client.get(f"/api/v1/history/{a1}/news").json()
        b1_data = client.get(f"/api/v1/history/{b1}/news").json()

        a1_supplements = [
            i for i in a1_data["items"] if i["evidence_class"] == "supplement"
        ]
        b1_supplements = [
            i for i in b1_data["items"] if i["evidence_class"] == "supplement"
        ]
        self.assertEqual(
            [i["snippet"] for i in a1_supplements],
            [],
            "A 不得看到只属于 B 的修正内容",
        )
        self.assertEqual(len(b1_supplements), 1)
        # 整版本投影连贯：title/snippet 都来自本次写入，不配首写旧标题
        self.assertEqual(b1_supplements[0]["title"], "B-only-correction")
        self.assertEqual(b1_supplements[0]["snippet"], "B-only-correction 固定测试正文")

    def test_legacy_fallback_anchors_to_resolved_record(self) -> None:
        """legacy 兜底锚定已解析记录：共享 query 下 A 不读 B 的文章。

        协调者反例：兜底曾按 query_id 重选最新报告（B），A 的数字 ID
        读到只有 B 才有的池行。
        """
        legacy_common = {
            "report_type": "simple",
            "news_content": None,
            "run_metadata": None,
        }
        self.db.save_analysis_history(
            result=AnalysisResult(
                code="600519",
                name="贵州茅台",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="legacy-shared-q",
            **legacy_common,
        )
        self.db.save_analysis_history(
            result=AnalysisResult(
                code="000001",
                name="平安银行",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="legacy-shared-q",
            **legacy_common,
        )
        with self.db.get_session() as session:
            from src.storage import AnalysisHistory

            rows = (
                session.query(AnalysisHistory)
                .filter_by(query_id="legacy-shared-q")
                .order_by(AnalysisHistory.id.asc())
                .all()
            )
            record_a = next(r for r in rows if r.code == "600519")
            record_b = next(r for r in rows if r.code == "000001")
        # 只有 B 有池行
        self.db.save_news_intel(
            "000001",
            "平安银行",
            "latest_news",
            "旧查询",
            SearchResponse(
                query="旧查询",
                results=[
                    SearchResult(
                        title="B 的旧闻",
                        url="https://fixture.invalid/b-only-legacy",
                        snippet="B 固定测试正文",
                        source="模拟新闻响应",
                        published_date=record_b.created_at.date().isoformat(),
                    )
                ],
                provider="Fixture",
                success=True,
            ),
            query_context={"query_id": "legacy-shared-q"},
        )

        client = self._news_client()
        a_data = client.get(f"/api/v1/history/{record_a.id}/news").json()
        b_data = client.get(f"/api/v1/history/{record_b.id}/news").json()

        # A：已知空（本证券无池行），不串 B 的文章
        self.assertEqual(a_data["evidence_status"], "unknown")
        self.assertEqual(
            [i["title"] for i in a_data["items"]],
            [],
            "A 不得通过兜底读到 B 的文章",
        )
        # B：合法读回自己的池行
        self.assertEqual(
            [i["title"] for i in b_data["items"]], ["B 的旧闻"]
        )

    def test_supplement_excludes_all_adopted_versions_beyond_limit(self) -> None:
        """supplement 排除在 limit 截断前匹配全部 adopted 版本。

        协调者复审点：同 URL+同 title+同 snippet+同 source 的池行即使不在
        adopted[:limit] 展示范围内，也不得作为"后补"重复出现；同 URL 的
        改写版本仍单独展示。
        """
        adopted_news = [
            {
                "title": f"报告采用{i}",
                "snippet": f"采用版本{i}",
                "url": f"https://fixture.invalid/adopted-{i}",
                "source": "模拟新闻响应",
                "published_date": self.report_day,
                "dimension": "latest_news",
                "provider": "Fixture",
            }
            for i in range(3)
        ]
        self.db.save_analysis_history(
            result=AnalysisResult(
                code="600519",
                name="贵州茅台",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="exclude-run",
            report_type="simple",
            news_content=None,
            run_metadata={
                "version": 1,
                "query_id": "exclude-run",
                "stock_code": "600519",
                "news": {"status": "success_with_results", "service_available": True},
                "adopted_news": adopted_news,
                "generated_at": f"{self.report_day}T00:00:00+00:00",
            },
        )
        with self.db.get_session() as session:
            from src.storage import AnalysisHistory

            record_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="exclude-run", code="600519")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
        # 池行 0：与 adopted[0] 完全同版本（在 limit 内被排除）
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "旧查询",
            SearchResponse(
                query="旧查询",
                results=[
                    SearchResult(
                        title="报告采用0",
                        url="https://fixture.invalid/adopted-0",
                        snippet="采用版本0",
                        source="模拟新闻响应",
                        published_date=self.report_day,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
        )
        # 池行 2：与 adopted[2] 同版本，但不在 limit=1 的展示范围内
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "旧查询",
            SearchResponse(
                query="旧查询",
                results=[
                    SearchResult(
                        title="报告采用2",
                        url="https://fixture.invalid/adopted-2",
                        snippet="采用版本2",
                        source="模拟新闻响应",
                        published_date=self.report_day,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
        )
        # 池行 3：真正的新后补条目 → 单独展示
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "旧查询",
            SearchResponse(
                query="旧查询",
                results=[
                    SearchResult(
                        title="真正后补",
                        url="https://fixture.invalid/genuinely-late",
                        snippet="运行后补充的资讯",
                        source="模拟新闻响应",
                        published_date=self.report_day,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
        )

        client = self._news_client()
        data = client.get(f"/api/v1/history/{record_id}/news", params={"limit": 1}).json()
        # 旧契约：items 总数 ≤ limit（此处只剩 adopted）；分组字段保持完整
        self.assertLessEqual(data["total"], 1)
        supplements = data.get("supplement_items") or []
        self.assertEqual(len(supplements), 1)
        self.assertEqual(supplements[0]["snippet"], "运行后补充的资讯")

    def test_news_limit_bounds_adopted_items(self) -> None:
        pipeline = _make_pipeline(save_context_snapshot=False)
        pipeline.db = self.db
        results = [
            SearchResult(
                title=f"t{i}", url=f"u{i}", snippet="s", source="源", published_date="2026-12-17"
            )
            for i in range(3)
        ]
        pipeline.search_service.search_comprehensive_intel = MagicMock(
            return_value={
                "latest_news": SearchResponse(query="q", results=results, provider="Fixture", success=True)
            }
        )
        pipeline.search_service.format_intel_report = MagicMock(return_value="报告")
        context = {
            "code": "600519",
            "stock_name": "贵州茅台",
            "date": "2026-12-17",
            "today": {"close": 10.0},
            "yesterday": {"close": 10.0},
        }
        with _stub_history_context(context=context), patch(
            "src.core.pipeline.record_llm_run_started"
        ), patch("src.core.pipeline.record_llm_run"), patch(
            "src.core.pipeline.record_history_run"
        ):
            pipeline.analyze_stock("600519", ReportType.SIMPLE, "limit-run")
        from src.storage import AnalysisHistory

        with self.db.get_session() as session:
            record_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="limit-run", code="600519")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
        client = self._news_client()
        data = client.get(f"/api/v1/history/{record_id}/news", params={"limit": 2}).json()
        adopted = [i for i in data["items"] if i["evidence_class"] == "adopted"]
        self.assertEqual(len(adopted), 2)


class NumericIdentityAndSparseUpdateTestCase(_HistoryNewsFixture, unittest.TestCase):
    """复审收敛：数字身份不重投字符串查询；同 URL 稀疏跨证券不拼接。"""

    def test_numeric_id_never_falls_back_to_query_string(self) -> None:
        """删除数字 ID 后，不得经 fallback 读到 query_id 恰为该数字的报告。"""
        a1 = self._generate("600519", "贵州茅台", "q-run-a", "A1-original")
        self._generate("300750", "宁德时代", "legacy-alpha", "幸存报告")
        self.db.save_analysis_history(
            result=AnalysisResult(
                code="000001",
                name="平安银行",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="1",  # legacy query 恰为数字字符串
            report_type="simple",
            news_content=None,
        )
        client = self._news_client()
        deleted = client.request(
            "DELETE", "/api/v1/history", json={"record_ids": [a1]}
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(client.get("/api/v1/history/1/news").status_code, 404)
        self.assertEqual(client.get("/api/v1/history/1").status_code, 404)
        # 非数字 legacy query 入口保留（仍存在的记录可读）
        self.assertEqual(
            client.get("/api/v1/history/legacy-alpha/news").status_code, 200
        )

    def test_orm_load_failure_returns_500_not_404(self) -> None:
        """数字 ID 与非数字 legacy 的 ORM 加载异常都脱敏报 500。"""
        from sqlalchemy import text

        from src.storage import AnalysisHistory

        self._generate("600519", "贵州茅台", "bad-q", "A1-original")
        with self.db.get_session() as session:
            numeric_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="bad-q")
                .first()
                .id
            )
        # 非法日期触发真实 ORM 加载异常（DATETIME processor str_to_datetime
        # 抛 ValueError；协调者 read-failure 证据同型）。get_session 不提交，
        # 注入必须走 session_scope。
        with self.db.session_scope() as session:
            session.execute(
                text("UPDATE analysis_history SET created_at='bad-date' WHERE id=:i"),
                {"i": numeric_id},
            )
        client = self._news_client()
        self.assertEqual(
            client.get(f"/api/v1/history/{numeric_id}/news").status_code, 500
        )
        self.assertNotIn("bad-date", client.get(f"/api/v1/history/{numeric_id}/news").text)

    def test_sparse_cross_security_update_does_not_inherit_fields(self) -> None:
        """B 稀疏更新同 URL：不继承 A 的摘要/来源/日期/查询归属。"""
        from src.storage import AnalysisHistory

        self._generate("600519", "贵州茅台", "sparse-q", "A-full-article")
        self.db.save_analysis_history(
            result=AnalysisResult(
                code="000001",
                name="平安银行",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="sparse-q",
            report_type="simple",
            news_content=None,
        )
        with self.db.get_session() as session:
            b_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="sparse-q", code="000001")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
            a_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="sparse-q", code="600519")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
        # B 稀疏更新：只有新标题
        self.db.save_news_intel(
            "000001",
            "平安银行",
            "latest_news",
            "B查询",
            SearchResponse(
                query="B查询",
                results=[
                    SearchResult(
                        title="B-sparse-title",
                        url=SAME_URL,
                        snippet="",
                        source="",
                        published_date=None,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
            query_context={"query_id": "sparse-q"},
        )
        client = self._news_client()
        b_data = client.get(f"/api/v1/history/{b_id}/news").json()
        self.assertEqual([i["title"] for i in b_data["items"]], ["B-sparse-title"])
        b_item = b_data["items"][0]
        self.assertEqual(b_item["snippet"], "", "不得继承 A 的摘要")
        self.assertIsNone(b_item["source"], "不得继承 A 的来源")
        self.assertIsNone(b_item["published_date"], "不得继承 A 的日期")
        # A 的冻结报告不受影响
        a_data = client.get(f"/api/v1/history/{a_id}/news").json()
        adopted = [i for i in a_data["items"] if i["evidence_class"] == "adopted"]
        self.assertEqual(adopted[0]["title"], "A-full-article")
        self.assertEqual(adopted[0]["snippet"], "A-full-article 固定测试正文")

    def test_same_security_rewrite_follows_new_query(self) -> None:
        """同证券不同查询重写同 URL：行归属跟随本次查询，不吊旧关联。"""
        item = lambda snippet: SearchResult(  # noqa: E731
            title="同证券文章",
            url="https://fixture.invalid/same-sec",
            snippet=snippet,
            source="源",
            published_date="2026-12-17",
        )
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "查询一",
            SearchResponse(query="查询一", results=[item("第一版")], provider="Fixture", success=True),
            query_context={"query_id": "run-1"},
        )
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "查询二",
            SearchResponse(query="查询二", results=[item("第二版")], provider="Fixture", success=True),
            query_context={"query_id": "run-2"},
        )
        self.assertEqual(
            [r.snippet for r in self.db.get_news_intel_by_query_id("run-2", code="600519")],
            ["第二版"],
        )
        self.assertEqual(
            self.db.get_news_intel_by_query_id("run-1", code="600519"),
            [],
            "旧查询关联应已脱开",
        )

    def test_window_filter_precedes_limit_and_uses_report_anchor(self) -> None:
        """窗口条件在 limit 之前：窗外 50 条不挤掉窗内 1 条；23h 报告
        前 2h 的条目（早于 now-24h）不被 now 截断裁掉。"""
        from datetime import timedelta

        from sqlalchemy import update

        from src.storage import AnalysisHistory

        record_id = self._generate("600519", "贵州茅台", "window-q", "A1-original")
        report_time = datetime.now() - timedelta(hours=23)
        with self.db.session_scope() as session:
            session.execute(
                update(AnalysisHistory)
                .where(AnalysisHistory.id == record_id)
                .values(created_at=report_time)
            )
        # 50 条窗外（fetched 于报告窗口之后、now 附近）
        for i in range(50):
            self.db.save_news_intel(
                "600519",
                "贵州茅台",
                "noise",
                f"噪声{i}",
                SearchResponse(
                    query=f"噪声{i}",
                    results=[
                        SearchResult(
                            title=f"噪声{i}",
                            url=f"https://fixture.invalid/noise-{i}",
                            snippet="噪声正文",
                            source="源",
                            published_date=report_time.date().isoformat(),
                        )
                    ],
                    provider="Fixture",
                    success=True,
                ),
            )
        # 窗口内 1 条：fetched 于报告前 2h（约 25h 前，早于 now-24h）
        in_window = SearchResponse(
            query="窗内",
            results=[
                SearchResult(
                    title="窗内条目",
                    url="https://fixture.invalid/in-window",
                    snippet="窗内正文",
                    source="源",
                    published_date=report_time.date().isoformat(),
                )
            ],
            provider="Fixture",
            success=True,
        )
        self.db.save_news_intel(
            "600519", "贵州茅台", "latest_news", "窗内查询", in_window
        )
        with self.db.session_scope() as session:
            from sqlalchemy import text

            row = session.execute(
                text(
                    "SELECT id FROM news_intel WHERE url='https://fixture.invalid/in-window'"
                )
            ).first()
            session.execute(
                text(
                    "UPDATE news_intel SET fetched_at=:t WHERE id=:i"
                ),
                {"t": (report_time - timedelta(hours=2)).isoformat(" "), "i": row.id},
            )
        client = self._news_client()
        data = client.get(f"/api/v1/history/{record_id}/news").json()
        supplements = [i for i in data["items"] if i["evidence_class"] == "supplement"]
        self.assertEqual(
            [i["title"] for i in supplements],
            ["窗内条目"],
            "窗外噪声不得挤掉窗内条目；now-24h 截断不得裁掉报告前 2h 的条目",
        )

    def test_legacy_direct_read_filters_known_stale_publication(self) -> None:
        """legacy 直查行：已知过期发布日期按窗口约定过滤；未知日期保持旧行为。"""
        from datetime import timedelta

        from sqlalchemy import update

        from src.storage import AnalysisHistory

        legacy_metadata = None
        self.db.save_analysis_history(
            result=AnalysisResult(
                code="600519",
                name="贵州茅台",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="legacy-pub-q",
            report_type="simple",
            news_content=None,
            run_metadata=legacy_metadata,
        )
        with self.db.get_session() as session:
            record_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="legacy-pub-q", code="600519")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
        with self.db.session_scope() as session:
            session.execute(
                update(AnalysisHistory)
                .where(AnalysisHistory.id == record_id)
                .values(created_at=datetime.now() - timedelta(days=3))
            )
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "旧查询",
            SearchResponse(
                query="旧查询",
                results=[
                    SearchResult(
                        title="明确过期",
                        url="https://fixture.invalid/stale-pub",
                        snippet="过期正文",
                        source="源",
                        published_date="2020-01-01",
                    )
                ],
                provider="Fixture",
                success=True,
            ),
            query_context={"query_id": "legacy-pub-q"},
        )
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "旧查询",
            SearchResponse(
                query="旧查询",
                results=[
                    SearchResult(
                        title="未知日期",
                        url="https://fixture.invalid/unknown-pub",
                        snippet="未知正文",
                        source="源",
                        published_date=None,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
            query_context={"query_id": "legacy-pub-q"},
        )
        client = self._news_client()
        data = client.get(f"/api/v1/history/{record_id}/news").json()
        self.assertEqual(
            [i["title"] for i in data["items"]],
            ["未知日期"],
            "已知过期发布日期应被过滤；未知日期保持旧行为保留",
        )

    def test_legacy_direct_read_stale_rows_do_not_crowd_limit(self) -> None:
        """直查发布日过滤在 SQL limit 之前：过期行不挤占限额（最终复审 3）。"""
        from datetime import timedelta

        from sqlalchemy import update

        from src.storage import AnalysisHistory

        self.db.save_analysis_history(
            result=AnalysisResult(
                code="600519",
                name="贵州茅台",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="legacy-limit-q",
            report_type="simple",
            news_content=None,
        )
        with self.db.get_session() as session:
            record_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="legacy-limit-q", code="600519")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
        with self.db.session_scope() as session:
            session.execute(
                update(AnalysisHistory)
                .where(AnalysisHistory.id == record_id)
                .values(created_at=datetime.now() - timedelta(days=3))
            )
        # 5 条已知过期行（fetched 最新，直查时排在最前占满 limit）
        for i in range(5):
            self.db.save_news_intel(
                "600519",
                "贵州茅台",
                "latest_news",
                "旧查询",
                SearchResponse(
                    query="旧查询",
                    results=[
                        SearchResult(
                            title=f"过期{i}",
                            url=f"https://fixture.invalid/stale-{i}",
                            snippet="过期正文",
                            source="源",
                            published_date="2020-01-01",
                        )
                    ],
                    provider="Fixture",
                    success=True,
                ),
                query_context={"query_id": "legacy-limit-q"},
            )
        # 1 条未知日期（直查保留）+ 1 条有效发布（窗口内）
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "旧查询",
            SearchResponse(
                query="旧查询",
                results=[
                    SearchResult(
                        title="未知日期",
                        url="https://fixture.invalid/unknown-pub",
                        snippet="未知正文",
                        source="源",
                        published_date=None,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
            query_context={"query_id": "legacy-limit-q"},
        )
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "旧查询",
            SearchResponse(
                query="旧查询",
                results=[
                    SearchResult(
                        title="窗口内发布",
                        url="https://fixture.invalid/fresh-pub",
                        snippet="新鲜正文",
                        source="源",
                        published_date=(datetime.now() - timedelta(days=3))
                        .astimezone()
                        .date()
                        .isoformat(),
                    )
                ],
                provider="Fixture",
                success=True,
            ),
            query_context={"query_id": "legacy-limit-q"},
        )
        client = self._news_client()
        data = client.get(f"/api/v1/history/{record_id}/news", params={"limit": 2}).json()
        titles = [i["title"] for i in data["items"]]
        self.assertEqual(
            sorted(titles),
            sorted(["未知日期", "窗口内发布"]),
            "过期行不得在 SQL limit 之前挤占直查名额",
        )

    def test_fingerprint_discriminates_true_correction_beyond_truncation(self) -> None:
        """长摘要真更正在 150 字展示截断之外：不得被当同一版本折叠消失。"""
        from src.storage import AnalysisHistory

        pipeline = _make_pipeline(save_context_snapshot=False)
        pipeline.db = self.db
        pipeline.fetcher_manager.get_stock_name.return_value = "贵州茅台"
        pipeline.analyzer.analyze.return_value = AnalysisResult(
            code="600519",
            name="贵州茅台",
            sentiment_score=62,
            trend_prediction="震荡",
            operation_advice="持有",
        )
        long_original = "x" * 150 + "-TAIL-ORIGINAL"
        pipeline.search_service.format_intel_report = MagicMock(return_value="报告")
        pipeline.search_service.search_comprehensive_intel = MagicMock(
            return_value={
                "latest_news": SearchResponse(
                    query="q",
                    results=[
                        SearchResult(
                            title="长文",
                            url=SAME_URL,
                            snippet=long_original,
                            source="源",
                            published_date=self.report_day,
                        )
                    ],
                    provider="Fixture",
                    success=True,
                )
            }
        )
        context = {
            "code": "600519",
            "stock_name": "贵州茅台",
            "date": self.report_day,
            "today": {"close": 10.0},
            "yesterday": {"close": 10.0},
        }
        with _stub_history_context(context=context), patch(
            "src.core.pipeline.record_llm_run_started"
        ), patch("src.core.pipeline.record_llm_run"), patch(
            "src.core.pipeline.record_history_run"
        ):
            pipeline.analyze_stock("600519", ReportType.SIMPLE, "fp-run")
        with self.db.get_session() as session:
            record_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="fp-run", code="600519")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
        # 池行 1：同版本（完整原文）→ 指纹相同 → 不重复展示
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "latest_news",
            "同版查询",
            SearchResponse(
                query="同版查询",
                results=[
                    SearchResult(
                        title="长文",
                        url=SAME_URL,
                        snippet=long_original,
                        source="源",
                        published_date=self.report_day,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
        )
        # 池行 2：真更正（前 150 字相同、末尾不同）→ 指纹不同 → 单独展示
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "later",
            "更正查询",
            SearchResponse(
                query="更正查询",
                results=[
                    SearchResult(
                        title="长文",
                        url=SAME_URL,
                        snippet="x" * 150 + "-TAIL-CORRECTED",
                        source="源",
                        published_date=self.report_day,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
        )
        client = self._news_client()
        data = client.get(f"/api/v1/history/{record_id}/news").json()
        supplements = [i for i in data["items"] if i["evidence_class"] == "supplement"]
        self.assertEqual(
            [i["snippet"][-14:] for i in supplements],
            ["TAIL-CORRECTED"],
            "展示截断前缀相同的真更正不得被版本折叠吞掉",
        )

    def test_limit_caps_items_and_group_fields_stay_complete(self) -> None:
        """items 总数受 limit 约束（旧契约）；分组字段各自完整。"""
        adopted_news = [
            {
                "title": f"采用{i}",
                "snippet": f"采用版本{i}",
                "url": f"https://fixture.invalid/lim-{i}",
                "source": "源",
                "published_date": self.report_day,
                "dimension": "latest_news",
                "provider": "Fixture",
            }
            for i in range(2)
        ]
        self.db.save_analysis_history(
            result=AnalysisResult(
                code="600519",
                name="贵州茅台",
                sentiment_score=60,
                trend_prediction="震荡",
                operation_advice="持有",
            ),
            query_id="limit-cap-q",
            report_type="simple",
            news_content=None,
            run_metadata={
                "version": 1,
                "query_id": "limit-cap-q",
                "stock_code": "600519",
                "news": {"status": "success_with_results", "service_available": True},
                "adopted_news": adopted_news,
                "generated_at": f"{self.report_day}T00:00:00+00:00",
            },
        )
        with self.db.get_session() as session:
            from src.storage import AnalysisHistory

            record_id = int(
                session.query(AnalysisHistory)
                .filter_by(query_id="limit-cap-q", code="600519")
                .order_by(AnalysisHistory.id.desc())
                .first()
                .id
            )
        self.db.save_news_intel(
            "600519",
            "贵州茅台",
            "later",
            "后补",
            SearchResponse(
                query="后补",
                results=[
                    SearchResult(
                        title="后补条目",
                        url="https://fixture.invalid/lim-late",
                        snippet="后补正文",
                        source="源",
                        published_date=self.report_day,
                    )
                ],
                provider="Fixture",
                success=True,
            ),
        )
        client = self._news_client()
        data = client.get(f"/api/v1/history/{record_id}/news", params={"limit": 1}).json()
        self.assertLessEqual(data["total"], 1, "旧契约：items 总数不超过 limit")
        self.assertEqual(data["items"][0]["evidence_class"], "adopted")
        self.assertEqual(len(data["adopted_items"]), 1)
        self.assertEqual(len(data["supplement_items"]), 1)
        self.assertEqual(data["supplement_items"][0]["title"], "后补条目")


if __name__ == "__main__":
    unittest.main()
