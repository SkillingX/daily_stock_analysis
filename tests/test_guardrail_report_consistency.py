# -*- coding: utf-8 -*-
"""Issue #172: guarded reports stay consistent from the real analysis entries
(LLM parser and agent converter) through the shared guardrail chain."""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

try:
    import litellm  # noqa: F401
except ModuleNotFoundError:
    from tests.litellm_stub import ensure_litellm_stub

    ensure_litellm_stub()

from src.daily_market_context_guardrail import apply_daily_market_context_guardrail
from src.enums import ReportType

_CONSERVATIVE_CONTEXT = {
    "region": "cn",
    "trade_date": "2026-06-06",
    "summary": "大盘退潮，高风险，建议观望，仓位上限30%。",
    "risk_tags": ["high_risk", "low_position_cap"],
}


def _run_guardrail_chain(result) -> None:
    """Replicate the shared Step 7.6 sequence both pipeline modes execute."""
    apply_daily_market_context_guardrail(
        result,
        daily_market_context=_CONSERVATIVE_CONTEXT,
        report_language=result.report_language,
    )
    from src.core.pipeline import StockAnalysisPipeline

    StockAnalysisPipeline._refresh_decision_action_for_final_result(
        result,
        report_type=ReportType.SIMPLE.value,
        previous_operation_advice="立即买入并积极加仓",
    )


def _assert_guarded_consistency(result) -> None:
    assert result.operation_advice == "观望"
    assert result.sentiment_score == result.dashboard["sentiment_score"]
    assert 0 <= result.sentiment_score <= 52
    assert result.action == "watch"
    assert result.action_label == "观望"
    assert result.decision_type == "hold"


def _make_pipeline():
    with patch("src.core.pipeline.get_config") as mock_config, \
         patch("src.core.pipeline.get_db"), \
         patch("src.core.pipeline.DataFetcherManager"), \
         patch("src.core.pipeline.GeminiAnalyzer"), \
         patch("src.core.pipeline.NotificationService"), \
         patch("src.core.pipeline.SearchService"):
        mock_cfg = MagicMock()
        mock_cfg.max_workers = 2
        mock_cfg.agent_mode = True
        mock_cfg.agent_max_steps = 10
        mock_cfg.agent_orchestrator_timeout_s = 0
        mock_cfg.agent_skills = []
        mock_cfg.bocha_api_keys = []
        mock_cfg.tavily_api_keys = []
        mock_cfg.brave_api_keys = []
        mock_cfg.serpapi_keys = []
        mock_cfg.searxng_base_urls = []
        mock_cfg.searxng_public_instances_enabled = False
        mock_cfg.news_max_age_days = 7
        mock_cfg.enable_realtime_quote = True
        mock_cfg.realtime_source_priority = []
        mock_cfg.save_context_snapshot = False
        mock_config.return_value = mock_cfg

        from src.core.pipeline import StockAnalysisPipeline

        return StockAnalysisPipeline(config=mock_cfg)


def test_agent_mode_guarded_report_is_consistent() -> None:
    """Agent entry: divergent top/dashboard scores converge through the chain."""
    from src.agent.executor import AgentResult

    dashboard = {
        "stock_name": "贵州茅台",
        "sentiment_score": 81,
        "trend_prediction": "看多",
        "operation_advice": "立即买入并积极加仓",
        "decision_type": "buy",
        "confidence_level": "高",
        "dashboard": {
            "sentiment_score": 0,
            "operation_advice": "立即买入并积极加仓",
            "decision_type": "buy",
        },
        "analysis_summary": "Testing",
    }
    agent_result = AgentResult(
        success=True,
        content=json.dumps(dashboard, ensure_ascii=False),
        dashboard=dashboard,
        tool_calls_log=[],
        total_steps=1,
        total_tokens=100,
        provider="gemini",
    )

    result = _make_pipeline()._agent_result_to_analysis_result(
        agent_result, "600519", "贵州茅台", ReportType.SIMPLE, "q-issue172-agent"
    )
    assert result is not None and result.success
    # the converter itself keeps the raw divergence; the guardrail resolves it
    _run_guardrail_chain(result)
    _assert_guarded_consistency(result)
    assert result.sentiment_score == 0


def test_llm_mode_guarded_report_is_consistent() -> None:
    """LLM parser entry: a parsed aggressive buy converges through the chain."""
    from src.analyzer import GeminiAnalyzer

    analyzer = object.__new__(GeminiAnalyzer)
    payload = {
        "stock_name": "贵州茅台",
        "sentiment_score": 88,
        "trend_prediction": "看多",
        "operation_advice": "立即买入并积极加仓",
        "decision_type": "buy",
        "confidence_level": "高",
        "dashboard": {"sentiment_score": 88},
        "analysis_summary": "Testing",
    }
    result = analyzer._parse_response(
        json.dumps(payload, ensure_ascii=False), "600519", "贵州茅台"
    )
    assert result.success
    _run_guardrail_chain(result)
    _assert_guarded_consistency(result)


def test_llm_mode_nonfinite_score_keeps_failure_semantics() -> None:
    """Non-finite LLM scores keep the existing malformed-result semantics:
    the parse degrades to an unsuccessful result instead of a guarded report."""
    from src.analyzer import GeminiAnalyzer

    analyzer = object.__new__(GeminiAnalyzer)
    for bad in (float("nan"), float("inf"), float("-inf")):
        payload = {
            "stock_name": "贵州茅台",
            "sentiment_score": bad,
            "trend_prediction": "看多",
            "operation_advice": "立即买入并积极加仓",
            "decision_type": "buy",
            "confidence_level": "高",
        }
        result = analyzer._parse_response(
            json.dumps(payload), "600519", "贵州茅台"
        )
        assert result.success is False
        assert result.sentiment_score == 50


class _AgentModeBoundaryTestCase(unittest.TestCase):
    """Public-boundary malformed behavior (issue #172 review): the actual
    ``analyze_stock`` entry reports a non-finite agent dashboard as no result
    instead of raising; missing scores use existing defaults without losing a
    true 0."""

    def _pipeline_with_agent_result(self, dashboard: dict):
        from src.agent.executor import AgentResult

        with patch("src.core.pipeline.get_config") as mock_config, \
             patch("src.core.pipeline.get_db"), \
             patch("src.core.pipeline.DataFetcherManager"), \
             patch("src.core.pipeline.GeminiAnalyzer"), \
             patch("src.core.pipeline.NotificationService"), \
             patch("src.core.pipeline.SearchService"), \
             patch("src.agent.factory.build_agent_executor") as mock_build_executor, \
             patch("src.agent.executor.AgentExecutor.run") as mock_agent_run:
            mock_cfg = MagicMock()
            mock_cfg.max_workers = 2
            mock_cfg.agent_mode = True
            mock_cfg.agent_max_steps = 10
            mock_cfg.agent_orchestrator_timeout_s = 0
            mock_cfg.agent_skills = []
            mock_cfg.bocha_api_keys = []
            mock_cfg.tavily_api_keys = []
            mock_cfg.brave_api_keys = []
            mock_cfg.serpapi_keys = []
            mock_cfg.searxng_base_urls = []
            mock_cfg.searxng_public_instances_enabled = False
            mock_cfg.news_max_age_days = 7
            mock_cfg.enable_realtime_quote = True
            mock_cfg.realtime_source_priority = []
            mock_cfg.save_context_snapshot = False
            mock_config.return_value = mock_cfg

            from src.core.pipeline import StockAnalysisPipeline

            pipeline = StockAnalysisPipeline(config=mock_cfg)
            agent_result = AgentResult(
                success=True,
                content=json.dumps(dashboard, ensure_ascii=False),
                dashboard=dashboard,
                tool_calls_log=[],
                total_steps=1,
                total_tokens=100,
                provider="gemini",
            )
            executor = MagicMock()
            executor.run.return_value = agent_result
            mock_build_executor.return_value = executor
            mock_agent_run.return_value = agent_result
            pipeline._pending_agent_result = agent_result
            # keep the heavy agent context helpers on deterministic stubs; the
            # conversion and the boundary handling stay real
            pipeline._compute_trend = MagicMock(return_value=None)
            pipeline._ensure_agent_history = MagicMock()
            pipeline._load_agent_analysis_context = MagicMock(return_value={})
            pipeline._build_agent_analysis_artifacts = MagicMock(return_value={})
            pipeline._build_analysis_context_pack_outputs = MagicMock(
                return_value=("", None)
            )
            # the save path is not under test; keep it deterministic
            pipeline._build_context_snapshot = MagicMock(return_value={})
            pipeline.db.save_analysis_history = MagicMock(return_value=101)
            pipeline.search_service.is_available = False
            return pipeline

    def test_nonfinite_agent_score_reports_no_result_at_public_boundary(self) -> None:
        dashboard = {
            "stock_name": "贵州茅台",
            "sentiment_score": float("inf"),
            "trend_prediction": "看多",
            "operation_advice": "立即买入并积极加仓",
            "decision_type": "buy",
            "confidence_level": "高",
            "dashboard": {"sentiment_score": float("inf")},
        }
        pipeline = self._pipeline_with_agent_result(dashboard)
        result = pipeline.analyze_stock("600519", ReportType.SIMPLE, "q-issue172-inf")
        self.assertIsNone(result)

    def test_missing_agent_score_uses_default_and_zero_survives(self) -> None:
        """Documented missing/null score keeps the existing default semantics
        and a true 0 is never lost to a fallback (issue #172 review). The
        default application happens in the same converter the pipeline entry
        uses; rejection semantics are covered by the public boundary above."""
        missing = {
            "stock_name": "贵州茅台",
            "trend_prediction": "看多",
            "operation_advice": "买入",
            "decision_type": "buy",
            "confidence_level": "高",
        }
        pipeline = self._pipeline_with_agent_result(missing)
        result = pipeline._agent_result_to_analysis_result(
            pipeline._pending_agent_result,
            "600519",
            "贵州茅台",
            ReportType.SIMPLE,
            "q-issue172-missing",
        )
        self.assertIsNotNone(result)
        self.assertTrue(result.success)
        self.assertEqual(result.sentiment_score, 50)

        zero = {
            "stock_name": "贵州茅台",
            "sentiment_score": 0,
            "trend_prediction": "看多",
            "operation_advice": "买入",
            "decision_type": "buy",
            "confidence_level": "高",
            "dashboard": {"sentiment_score": 0},
        }
        pipeline = self._pipeline_with_agent_result(zero)
        result = pipeline._agent_result_to_analysis_result(
            pipeline._pending_agent_result,
            "600519",
            "贵州茅台",
            ReportType.SIMPLE,
            "q-issue172-zero",
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.sentiment_score, 0)


def test_agent_mode_nonfinite_score_keeps_failure_semantics() -> None:
    """The agent converter keeps its existing strict coercion: a non-finite
    dashboard score raises instead of producing a guarded report."""
    from src.agent.executor import AgentResult

    dashboard = {
        "stock_name": "贵州茅台",
        "sentiment_score": float("inf"),
        "trend_prediction": "看多",
        "operation_advice": "立即买入并积极加仓",
        "decision_type": "buy",
        "confidence_level": "高",
        "dashboard": {"sentiment_score": float("inf")},
    }
    agent_result = AgentResult(
        success=True,
        content=json.dumps(dashboard),
        dashboard=dashboard,
        tool_calls_log=[],
        total_steps=1,
        total_tokens=100,
        provider="gemini",
    )

    import pytest

    with pytest.raises(OverflowError):
        _make_pipeline()._agent_result_to_analysis_result(
            agent_result, "600519", "贵州茅台", ReportType.SIMPLE, "q-issue172-inf"
        )


def test_llm_entry_negated_advice_emits_nonbuy_action() -> None:
    """Issue #172 review counterexample through the used pipeline entry: the
    configured analyzer accepts explicit buy beside a clearly negated advice;
    the shared output resolution must emit the non-buy action so the final
    refresh, extractor and badge agree (guard leaves the prose intact)."""
    from src.analyzer import GeminiAnalyzer

    analyzer = object.__new__(GeminiAnalyzer)
    # configured-English analyzer, per the reviewed counterexample
    from types import SimpleNamespace

    analyzer._get_runtime_config = lambda: SimpleNamespace(report_language="en")
    payload = {
        "stock_name": "长江电力",
        "sentiment_score": 65,
        "trend_prediction": "Bullish",
        "operation_advice": "Not a strong buy. Keep exposure low.",
        "decision_type": "hold",
        "confidence_level": "Medium",
        "action": "buy",
        "report_language": "en",
    }
    result = analyzer._parse_response(
        json.dumps(payload, ensure_ascii=False), "600900", "长江电力"
    )
    assert result.success
    assert result.action == "avoid"

    # the shared guardrail chain leaves the negated prose intact
    adjustments = apply_daily_market_context_guardrail(
        result,
        daily_market_context={
            "region": "us",
            "trade_date": "2026-06-06",
            "summary": "Risk-off market. Position limit 30%.",
            "risk_tags": [],
        },
        report_language="en",
    )
    assert adjustments == []
    assert result.operation_advice == "Not a strong buy. Keep exposure low."

    from src.core.pipeline import StockAnalysisPipeline

    StockAnalysisPipeline._refresh_decision_action_for_final_result(
        result,
        report_type=ReportType.SIMPLE.value,
        previous_operation_advice=result.operation_advice,
    )
    assert result.action == "avoid"
    assert result.action_label == "Avoid"
