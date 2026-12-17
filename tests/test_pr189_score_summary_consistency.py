# -*- coding: utf-8 -*-
"""PR #189：最终分数与用户可见解释一致性。

真实 688981 报告（2026-12-17）中模型按旧 prompt 在 ``analysis_summary`` 里
发布了算式（``score = 50 - 30(空头排列) … = 30 → 区间钳至35。``），系统随后
把分数再锚定为权威值，算式与最终分数矛盾并直达浏览器。本文件锁定：

- 摘要投影按 ``_reanchor_log`` 确认的"分数已被超越"窄键删除旧算式、保留其后的
  定性正文；无审计/未超越/形状不符的摘要原样保留；
- 新鲜 LLM 解析路径（真实 raw→report replay）产出权威分数且摘要干净；
- 既有 guardrail 链之后一致性仍成立；
- 存档老行经 history 列表/详情、Markdown 摘要 fallback、完成任务恢复 API
  读取时同样投影，SQLite 行与 raw_result 审计 blob 不被改写。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import MagicMock, patch

try:
    import litellm  # noqa: F401
except ModuleNotFoundError:
    from tests.litellm_stub import ensure_litellm_stub

    ensure_litellm_stub()

try:
    from fastapi.testclient import TestClient

    from api.app import create_app
except ModuleNotFoundError:
    TestClient = None  # type: ignore[assignment]
    create_app = None  # type: ignore[assignment]

from src.analyzer import AnalysisResult, GeminiAnalyzer
from src.config import Config
from src.services.history_service import HistoryService
from src.services.score_reanchor import (
    project_reanchored_summary,
    reanchor_log_from_raw_result,
)
from src.storage import AnalysisHistory, DatabaseManager
import src.auth as auth

# 从真实 688981 报告约简（私有产物不入库；只保留本契约需要的结构）。
_OLD_EQUATION = (
    "score = 50 - 30(空头排列) + 20(乖离率-0.66%安全) + 0(量能缩量回落中性) "
    "+ 0(无重大利空) - 10(PE 119.6倍偏高) - 0(大盘中性) = 30 → 区间钳至35。"
)
_PROSE = "技术面空头排列叠加高估值压制，Q3业绩大增属事件先行、技术待确认，观望为主。"
_OLD_SUMMARY = _OLD_EQUATION + _PROSE
_SUPERSEDED_LOG: Dict[str, Any] = {
    "original_score": 35,
    "recomputed_score": 60,
    "delta": 25,
    "adjustments": [
        {"factor": "bias_ma5", "value": -0.66, "delta": 20},
        {"factor": "risk_alerts", "value": 4, "delta": -10},
    ],
}
_BEARISH_ALIGNMENT = "空头排列：MA5(120.04)<MA10(124.32)<MA20(125.92)"


def _live_shaped_payload() -> Dict[str, Any]:
    """按 prompt schema 复刻真实 raw_response 的必要结构（不含隐私字段）。"""
    return {
        "stock_name": "中芯国际",
        "sentiment_score": 35,
        "trend_prediction": "震荡",
        "operation_advice": "观望",
        "decision_type": "hold",
        "confidence_level": "中",
        "dashboard": {
            "core_conclusion": {"one_sentence": "观望为主，等待技术面确认。"},
            "data_perspective": {
                "trend_status": {
                    "ma_alignment": _BEARISH_ALIGNMENT,
                    "is_bullish": False,
                    "trend_score": 25,
                },
                "price_position": {"bias_ma5": -0.66},
                "volume_analysis": {"volume_status": "缩量"},
            },
            "intelligence": {
                "risk_alerts": ["风险点1", "风险点2", "风险点3", "风险点4"],
            },
        },
        "analysis_summary": _OLD_SUMMARY,
    }


def _legacy_dashboard(with_core_conclusion: bool = True) -> Dict[str, Any]:
    """存档行的 dashboard：携带再锚定审计日志（可选 core_conclusion）。"""
    dashboard: Dict[str, Any] = dict(_live_shaped_payload()["dashboard"])
    dashboard["_reanchor_log"] = json.loads(json.dumps(_SUPERSEDED_LOG))
    dashboard["_reanchor_factors"] = {"is_bullish": None, "bias_ma5": -0.66}
    if not with_core_conclusion:
        dashboard.pop("core_conclusion", None)
    return dashboard


def _legacy_result(with_core_conclusion: bool = True) -> AnalysisResult:
    """按旧 prompt 形状构造"已存档"的分析结果（分数 60 + 算式摘要）。"""
    return AnalysisResult(
        code="688981",
        name="中芯国际",
        sentiment_score=60,
        trend_prediction="震荡",
        operation_advice="观望",
        decision_type="hold",
        confidence_level="中",
        dashboard=_legacy_dashboard(with_core_conclusion),
        analysis_summary=_OLD_SUMMARY,
    )


class SummaryProjectionTestCase(unittest.TestCase):
    """project_reanchored_summary 单元契约。"""

    def test_superseded_equation_is_stripped_and_prose_kept(self) -> None:
        projected = project_reanchored_summary(_OLD_SUMMARY, _SUPERSEDED_LOG)
        self.assertEqual(projected, _PROSE)

    def test_equation_only_summary_strips_to_empty(self) -> None:
        self.assertEqual(project_reanchored_summary(_OLD_EQUATION, _SUPERSEDED_LOG), "")

    def test_row_without_reanchor_log_keeps_stored_summary(self) -> None:
        """无审计的老行从未被超越：模型分数即权威值，摘要不动。"""
        self.assertEqual(project_reanchored_summary(_OLD_SUMMARY, None), _OLD_SUMMARY)

    def test_equal_scores_with_valid_audit_still_projects(self) -> None:
        """有效审计即识别旧 prompt 形状；重算分与原分相等不豁免——后续市场
        guardrail 可能再改最终公布分，公共摘要一律定性。"""
        log = dict(_SUPERSEDED_LOG, recomputed_score=35, delta=0)
        self.assertEqual(project_reanchored_summary(_OLD_SUMMARY, log), _PROSE)

    def test_explicit_none_original_with_real_log_shape_is_genuine_audit(self) -> None:
        """模型省略可选 sentiment_score 时既有契约输出 original_score=None：
        显式 None + 整数重算分 + adjustments 列表仍构成真实审计；缺键的
        无审计 dict 保留原文。"""
        none_original_log = {
            "original_score": None,
            "recomputed_score": 60,
            "delta": None,
            "adjustments": [{"factor": "bias_ma5", "value": -0.66, "delta": 20}],
        }
        self.assertEqual(project_reanchored_summary(_OLD_SUMMARY, none_original_log), _PROSE)
        unaudited = {"recomputed_score": 60, "adjustments": []}
        self.assertEqual(project_reanchored_summary(_OLD_SUMMARY, unaudited), _OLD_SUMMARY)

    def test_english_clamped_equation_is_stripped(self) -> None:
        summary = (
            "score = 50 - 30(bearish alignment) + 20(bias safe) = 40 "
            "→ clamped to 45. Bearish alignment with rich events; stay cautious."
        )
        self.assertEqual(
            project_reanchored_summary(summary, _SUPERSEDED_LOG),
            "Bearish alignment with rich events; stay cautious.",
        )

    def test_definite_equation_without_arrow_is_stripped(self) -> None:
        summary = "score = 50 + 30(多头) + 20(乖离) = 100。业绩稳健，趋势向好。"
        self.assertEqual(
            project_reanchored_summary(summary, _SUPERSEDED_LOG),
            "业绩稳健，趋势向好。",
        )

    def test_clamp_clause_stops_at_first_delimiter_keeping_prose(self) -> None:
        """钳制段止于首个句读：随后的真实正文（含小数、百分号）逐字保留。"""
        summary_zh = (
            "score = 50 - 30(空头排列) + 0(其余) = 30 → 区间钳至35，"
            "ROE 12.6%，等待确认。"
        )
        self.assertEqual(
            project_reanchored_summary(summary_zh, _SUPERSEDED_LOG),
            "ROE 12.6%，等待确认。",
        )
        summary_en = (
            "Score = 50 - 30(bearish alignment) + 0(rest) = 30 → clamped to 35; "
            "margins improved 12.6% this quarter."
        )
        self.assertEqual(
            project_reanchored_summary(summary_en, _SUPERSEDED_LOG),
            "margins improved 12.6% this quarter.",
        )

    def test_negative_preclamp_total_is_stripped(self) -> None:
        summary = "score = 50 - 60(空头) - 20(乖离) = -30 → 钳到 0。技术面极弱。"
        self.assertEqual(
            project_reanchored_summary(summary, _SUPERSEDED_LOG),
            "技术面极弱。",
        )

    def test_clamp_verb_requires_numeric_terminator(self) -> None:
        """钳制动词后无数字（或数字后接正文）不构成确定钳制段：不剥离。"""
        summary = "score = 50 - 30(空头) = 20 → 区间钳制后再观察。观望为主。"
        self.assertEqual(
            project_reanchored_summary(summary, _SUPERSEDED_LOG), summary
        )

    def test_zero_original_score_still_evidences_supersession(self) -> None:
        log = dict(_SUPERSEDED_LOG, original_score=0, recomputed_score=30, delta=30)
        projected = project_reanchored_summary(_OLD_SUMMARY, log)
        self.assertEqual(projected, _PROSE)

    def test_non_matching_shape_is_never_scrubbed(self) -> None:
        """形状不符的摘要（含正当金融数字）不得被泛化清洗。"""
        summary = "PE 119.6倍偏高，score 稳定在 30-35 区间；观望为主。"
        self.assertEqual(project_reanchored_summary(summary, _SUPERSEDED_LOG), summary)

    def test_english_prose_is_untouched(self) -> None:
        summary = "Bearish MA alignment with elevated valuation; stay on the sidelines."
        self.assertEqual(project_reanchored_summary(summary, _SUPERSEDED_LOG), summary)

    def test_log_extraction_from_raw_result(self) -> None:
        raw_result = {"dashboard": {"_reanchor_log": _SUPERSEDED_LOG}}
        self.assertEqual(reanchor_log_from_raw_result(raw_result), _SUPERSEDED_LOG)
        self.assertIsNone(reanchor_log_from_raw_result({"dashboard": {}}))
        self.assertIsNone(reanchor_log_from_raw_result(None))


class FreshReplayTestCase(unittest.TestCase):
    """真实 raw→report 解析路径 replay（离线，无网络/无模型调用）。"""

    _RESPONSE_TEXT = json.dumps(_live_shaped_payload(), ensure_ascii=False)

    def setUp(self) -> None:
        self.analyzer = object.__new__(GeminiAnalyzer)
        self.result = self.analyzer._parse_response(
            self._RESPONSE_TEXT,
            "688981",
            "中芯国际",
        )
        # 与真实 analyze() 入口一致：解析后立即把原始字节挂回结果
        # （src/analyzer.py analyze() 内 result.raw_response = response_text）。
        self.result.raw_response = self._RESPONSE_TEXT

    def test_replay_yields_authoritative_score_and_clean_summary(self) -> None:
        """修复后的因子提取：50-30(MA)+20(乖离)-20(缩量)-10(利空)=10。"""
        self.assertTrue(self.result.success)
        self.assertEqual(self.result.sentiment_score, 10)
        log = self.result.dashboard["_reanchor_log"]
        self.assertEqual(log["original_score"], 35)
        self.assertEqual(log["recomputed_score"], 10)
        factors = [
            adjustment["factor"] for adjustment in log["adjustments"]
        ]
        self.assertIn("ma_alignment", factors)
        self.assertNotIn("score =", self.result.analysis_summary)
        self.assertTrue(self.result.analysis_summary.startswith("技术面空头排列"))
        self.assertEqual(self.result.analysis_summary, _PROSE)

    def test_replay_keeps_technical_values_and_audit_intact(self) -> None:
        trend_status = self.result.dashboard["data_perspective"]["trend_status"]
        self.assertIs(trend_status["is_bullish"], False)
        self.assertEqual(
            trend_status["ma_alignment"],
            _BEARISH_ALIGNMENT,
        )
        # 审计原始字节无条件保留被超越的模型算式；公共摘要则干净。
        self.assertIsNotNone(self.result.raw_response)
        self.assertIn("score = 50", self.result.raw_response)
        self.assertNotIn("score =", self.result.analysis_summary)


class FreshReplayGuardrailTestCase(unittest.TestCase):
    """投影结果穿过既有共享 guardrail 链后仍一致（复用 #172 链序）。"""

    def test_guarded_replay_stays_consistent(self) -> None:
        from src.daily_market_context_guardrail import (
            apply_daily_market_context_guardrail,
        )
        from src.enums import ReportType
        from src.core.pipeline import StockAnalysisPipeline

        analyzer = object.__new__(GeminiAnalyzer)
        result = analyzer._parse_response(
            json.dumps(_live_shaped_payload(), ensure_ascii=False),
            "688981",
            "中芯国际",
        )
        conservative_context = {
            "region": "cn",
            "trade_date": "2026-12-17",
            "summary": "大盘退潮，高风险，建议观望，仓位上限30%。",
            "risk_tags": ["high_risk", "low_position_cap"],
        }
        apply_daily_market_context_guardrail(
            result,
            daily_market_context=conservative_context,
            report_language=result.report_language,
        )
        StockAnalysisPipeline._refresh_decision_action_for_final_result(
            result,
            report_type=ReportType.SIMPLE.value,
            previous_operation_advice="观望",
        )
        self.assertTrue(result.success)
        self.assertEqual(result.sentiment_score, 10)
        self.assertEqual(result.action, "watch")
        self.assertNotIn("score =", result.analysis_summary)
        self.assertTrue(result.analysis_summary.startswith("技术面空头排列"))

    def test_guarded_buy_with_precap_above_52_gets_real_cap(self) -> None:
        """弱市护栏真实执行封顶：pre-cap 100 的买入报告被压到 52 并软化为
        watch，摘要保持定性、审计日志保留。"""
        from src.daily_market_context_guardrail import (
            apply_daily_market_context_guardrail,
        )
        from src.enums import ReportType
        from src.core.pipeline import StockAnalysisPipeline

        payload = _live_shaped_payload()
        payload["sentiment_score"] = 88
        payload["trend_prediction"] = "看多"
        payload["operation_advice"] = "买入"
        payload["decision_type"] = "buy"
        payload["dashboard"]["data_perspective"]["trend_status"] = {
            "ma_alignment": "多头排列：MA5>MA10>MA20",
            "is_bullish": True,
            "trend_score": 80,
        }
        payload["dashboard"]["data_perspective"]["price_position"] = {"bias_ma5": 2.0}
        # 量能状态取既有分类器不映射的值（确认多头下 缩量/平量 会按
        # "上涨乏力" 计 -20，无法构造 pre-cap 100 的买入样本）。
        payload["dashboard"]["data_perspective"]["volume_analysis"] = {
            "volume_status": "量能中性"
        }
        payload["dashboard"]["intelligence"] = {"risk_alerts": []}
        payload["analysis_summary"] = (
            "score = 50 + 30(多头排列) + 20(乖离安全) + 0(量能) + 0(无利空) = 100 "
            "→ 钳到 100。多头排列扎实，量价配合。"
        )
        expected_prose = "多头排列扎实，量价配合。"

        analyzer = object.__new__(GeminiAnalyzer)
        result = analyzer._parse_response(
            json.dumps(payload, ensure_ascii=False), "600519", "贵州茅台"
        )
        self.assertTrue(result.success)
        self.assertEqual(result.sentiment_score, 100)  # 再锚定 pre-cap 权威值

        conservative_context = {
            "region": "cn",
            "trade_date": "2026-12-17",
            "summary": "大盘退潮，高风险，建议观望，仓位上限30%。",
            "risk_tags": ["high_risk", "low_position_cap"],
        }
        apply_daily_market_context_guardrail(
            result,
            daily_market_context=conservative_context,
            report_language=result.report_language,
        )
        StockAnalysisPipeline._refresh_decision_action_for_final_result(
            result,
            report_type=ReportType.SIMPLE.value,
            previous_operation_advice="买入",
        )
        # 封顶真实生效（不是本来就 ≤52 的空过），action 软化为 watch。
        self.assertEqual(result.sentiment_score, 52)
        self.assertEqual(result.action, "watch")
        self.assertNotIn("score =", result.analysis_summary)
        self.assertEqual(result.analysis_summary, expected_prose)
        log = result.dashboard["_reanchor_log"]
        self.assertEqual(log["original_score"], 88)
        self.assertEqual(log["recomputed_score"], 100)


class StoredRowReadbackTestCase(unittest.TestCase):
    """存档老行经正常 API/服务读取时投影；SQLite 行与审计 blob 不改写。"""

    def setUp(self) -> None:
        """隔离共享全局状态：patch.dict/patch.object + addCleanup 原值还原，
        不把 DATABASE_PATH/auth 开关/Config 单例泄漏给同分片后续用例。"""
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        db_path = os.path.join(self._temp_dir.name, "test_pr189_readback.db")

        env_patcher = patch.dict(os.environ, {"DATABASE_PATH": db_path})
        env_patcher.start()
        self.addCleanup(env_patcher.stop)

        auth_patcher = patch.object(auth, "_auth_enabled", False)
        auth_patcher.start()
        self.addCleanup(auth_patcher.stop)

        config_patcher = patch.object(Config, "_instance", None)
        config_patcher.start()
        self.addCleanup(config_patcher.stop)

        DatabaseManager.reset_instance()
        self.addCleanup(DatabaseManager.reset_instance)
        self.db = DatabaseManager.get_instance()

    def _save_legacy_row(self, query_id: str, with_log: bool = True) -> int:
        result = _legacy_result()
        if not with_log:
            result.dashboard.pop("_reanchor_log", None)
        saved = self.db.save_analysis_history(
            result=result,
            query_id=query_id,
            report_type="detailed",
            news_content="新闻摘要",
            context_snapshot=None,
            save_snapshot=False,
        )
        self.assertGreater(saved, 0)
        return saved

    def test_history_list_and_detail_project_stored_legacy_row(self) -> None:
        record_id = self._save_legacy_row("query-pr189-legacy")
        service = HistoryService(self.db)

        listed = service.get_history_list(stock_code="688981", page=1, limit=5)
        item = listed["items"][0]
        self.assertEqual(item["analysis_summary"], _PROSE)
        self.assertEqual(item["sentiment_score"], 60)

        detail = service.resolve_and_get_detail(str(record_id))
        self.assertIsNotNone(detail)
        self.assertEqual(detail["analysis_summary"], _PROSE)
        self.assertEqual(detail["sentiment_score"], 60)
        self.assertEqual(detail["sentiment_label"], "乐观")

    def test_stored_row_and_raw_result_audit_blob_stay_untouched(self) -> None:
        record_id = self._save_legacy_row("query-pr189-audit")
        service = HistoryService(self.db)

        detail = service.resolve_and_get_detail(str(record_id))
        raw_result = detail["raw_result"]
        self.assertEqual(raw_result["analysis_summary"], _OLD_SUMMARY)
        self.assertEqual(
            raw_result["dashboard"]["_reanchor_log"],
            _SUPERSEDED_LOG,
        )

        with self.db.get_session() as session:
            row = (
                session.query(AnalysisHistory)
                .filter(AnalysisHistory.id == record_id)
                .first()
            )
            self.assertIsNotNone(row)
            self.assertEqual(row.analysis_summary, _OLD_SUMMARY)

    def test_no_audit_row_keeps_summary(self) -> None:
        """兼容无 _reanchor_log 的历史行：摘要保持原样。"""
        self._save_legacy_row("query-pr189-no-audit", with_log=False)
        service = HistoryService(self.db)
        listed = service.get_history_list(stock_code="688981", page=1, limit=5)
        self.assertEqual(listed["items"][0]["analysis_summary"], _OLD_SUMMARY)

    def test_markdown_summary_fallback_omits_superseded_equation(self) -> None:
        """无 core_conclusion.one_sentence 的老行走摘要 fallback 时不得展示算式。"""
        result = _legacy_result(with_core_conclusion=False)
        saved = self.db.save_analysis_history(
            result=result,
            query_id="query-pr189-markdown",
            report_type="detailed",
            news_content="新闻摘要",
            context_snapshot=None,
            save_snapshot=False,
        )
        self.assertGreater(saved, 0)
        service = HistoryService(self.db)
        markdown = service.get_markdown_report(str(saved))
        self.assertIsNotNone(markdown)
        self.assertNotIn("score = 50", markdown)
        self.assertIn(_PROSE, markdown)

    def test_completed_task_restoration_projects_legacy_summary(self) -> None:
        """完成任务恢复（api/v1/endpoints/analysis.py）使用同一投影。"""
        if TestClient is None or create_app is None:
            self.skipTest("analysis endpoint helpers unavailable in this environment")

        from api.v1.endpoints.analysis import get_analysis_status

        mock_queue = MagicMock()
        mock_queue.get_task.return_value = None
        mock_db = MagicMock()
        mock_db.get_analysis_history.return_value = [
            SimpleNamespace(
                id=1,
                code="688981",
                name="中芯国际",
                report_type="detailed",
                raw_result={
                    "report_language": "zh",
                    "model_used": "test-model",
                    "analysis_summary": _OLD_SUMMARY,
                    "dashboard": _legacy_dashboard(),
                },
                context_snapshot={
                    "enhanced_context": {
                        "realtime": {"price": 120.04, "change_pct": -3.14},
                    }
                },
                sentiment_score=60,
                operation_advice="观望",
                trend_prediction="震荡",
                analysis_summary=_OLD_SUMMARY,
                ideal_buy=None,
                secondary_buy=None,
                stop_loss=None,
                take_profit=None,
                created_at=None,
            )
        ]

        with patch(
            "api.v1.endpoints.analysis.get_task_queue", return_value=mock_queue
        ), patch(
            "src.storage.DatabaseManager.get_instance", return_value=mock_db
        ):
            result = get_analysis_status("task-pr189")

        self.assertEqual(result.status, "completed")
        summary = result.result.report["summary"]
        self.assertEqual(summary["analysis_summary"], _PROSE)
        self.assertEqual(summary["sentiment_score"], 60)
        # 审计 blob 不被投影改写
        self.assertEqual(
            result.result.report["details"]["raw_result"]["analysis_summary"],
            _OLD_SUMMARY,
        )


class PromptContractTestCase(unittest.TestCase):
    """公共定性摘要不再索取模型算式；可解析的 sentiment_score 保留。"""

    def _prompt(self, report_language: str) -> str:
        analyzer = object.__new__(GeminiAnalyzer)
        return analyzer._format_prompt(
            {"code": "688981"},
            "中芯国际",
            None,
            report_language,
        )

    def test_chinese_prompt_stops_requesting_score_arithmetic(self) -> None:
        prompt = self._prompt("zh")
        self.assertNotIn("显示你的计算过程", prompt)
        self.assertNotIn("score = 50 + 30(多头)", prompt)
        self.assertIn("analysis_summary", prompt)
        self.assertIn("sentiment_score", prompt)

    def test_scoring_anchor_table_is_preserved(self) -> None:
        prompt = self._prompt("zh")
        self.assertIn("评分锚定", prompt)
        self.assertIn("多头排列（MA5>MA10>MA20）", prompt)

    def test_english_prompt_has_no_arithmetic_instruction(self) -> None:
        prompt = self._prompt("en")
        self.assertNotIn("显示你的计算过程", prompt)
        self.assertNotIn("score = 50", prompt)


if __name__ == "__main__":
    unittest.main()
