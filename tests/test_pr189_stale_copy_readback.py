# -*- coding: utf-8 -*-
"""PR #189 后续：存档报告 UI 中两处额外的陈旧摘要副本。

Chromium replay（688981 存档页）确认同一缺陷的两个公开副本：

1. ``investment_conclusion.rationale`` —— ``research_framework_integration
   ._generate_rationale`` 以 ``分析摘要: {analysis_summary[:100]}...`` 复制旧
   摘要，100 字截断发生在钳制段之前，算式正则无法安全识别该衍生字段。
   读回时按审计日志 + audit blob 的完整旧摘要构造精确原文摘录，仅在完全
   相等时替换为投影后摘要的同一衍生格式；其余 rationale 与边缘值不动。
2. ``DecisionSignalRecord.reason`` —— extractor 以 ``_first_text`` 复制旧
   摘要全文。读取时对 ``source_type=analysis`` + ``source_report_id`` 关联的
   行按来源报告审计投影；每个 distinct 报告一次查询，现代正常信号零查询；
   独立撰写 reason、缺失报告/审计与存储行本身原样保留。

两个 producer 都在 fresh 路径投影之后执行，无需改动；本文件只锁读取面。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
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

from src.analyzer import AnalysisResult
from src.config import Config
from src.repositories.decision_signal_repo import DecisionSignalRepository
from src.services.decision_signal_service import DecisionSignalService
from src.services.history_service import HistoryService
from src.storage import AnalysisHistory, DatabaseManager
import src.auth as auth

# 从真实 688981 存档报告约简（私有产物不入库）。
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

# 与 research_framework_integration._generate_rationale 同一衍生格式。
_LEGACY_EXCERPT = f"分析摘要: {_OLD_SUMMARY[:100]}..."
_PROJECTED_EXCERPT = f"分析摘要: {_PROSE}..."
_COGNITIVE_TAIL = "；认知差为负 (-25.1%)，市场可能高估"


def _legacy_dashboard() -> Dict[str, Any]:
    return {
        "data_perspective": {
            "trend_status": {
                "ma_alignment": _BEARISH_ALIGNMENT,
                "is_bullish": False,
                "trend_score": 25,
            }
        },
        "_reanchor_log": json.loads(json.dumps(_SUPERSEDED_LOG)),
    }


def _legacy_result(**overrides: Any) -> AnalysisResult:
    result = AnalysisResult(
        code="688981",
        name="中芯国际",
        sentiment_score=60,
        trend_prediction="震荡",
        operation_advice="观望",
        decision_type="hold",
        confidence_level="中",
        dashboard=_legacy_dashboard(),
        analysis_summary=_OLD_SUMMARY,
        investment_conclusion={
            "position": "观望为主",
            "action": "hold",
            "rationale": _LEGACY_EXCERPT + _COGNITIVE_TAIL,
            "stop_conditions": ["跌破 117.15 元支撑"],
        },
    )
    for key, value in overrides.items():
        setattr(result, key, value)
    return result


class _IsolatedHistoryDbTestCase(unittest.TestCase):
    """共享的无泄漏 SQLite 夹具（patch.dict/patch.object + addCleanup）。"""

    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        db_path = os.path.join(self._temp_dir.name, "test_pr189_stale_copy.db")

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

    def _save_legacy_row(self, query_id: str, **overrides: Any) -> int:
        result = _legacy_result(**overrides)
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


class RationaleReadbackTestCase(_IsolatedHistoryDbTestCase):
    """investment_conclusion.rationale 摘录读回投影。"""

    def test_history_detail_projects_legacy_rationale_excerpt(self) -> None:
        record_id = self._save_legacy_row("query-pr189-rationale")
        service = HistoryService(self.db)

        detail = service.resolve_and_get_detail(str(record_id))
        self.assertIsNotNone(detail)
        conclusion = detail["investment_conclusion"]
        self.assertEqual(conclusion["rationale"], _PROJECTED_EXCERPT + _COGNITIVE_TAIL)
        # 其余键与边缘值不动。
        self.assertEqual(conclusion["position"], "观望为主")
        self.assertEqual(conclusion["stop_conditions"], ["跌破 117.15 元支撑"])

    def test_stored_row_and_raw_result_keep_conclusion_audit(self) -> None:
        record_id = self._save_legacy_row("query-pr189-rationale-audit")
        service = HistoryService(self.db)

        detail = service.resolve_and_get_detail(str(record_id))
        raw_conclusion = detail["raw_result"]["investment_conclusion"]
        self.assertEqual(raw_conclusion["rationale"], _LEGACY_EXCERPT + _COGNITIVE_TAIL)

        with self.db.get_session() as session:
            row = (
                session.query(AnalysisHistory)
                .filter(AnalysisHistory.id == record_id)
                .first()
            )
            self.assertIsNotNone(row)
            self.assertEqual(
                json.loads(row.investment_conclusion)["rationale"],
                _LEGACY_EXCERPT + _COGNITIVE_TAIL,
            )

    def test_no_audit_row_keeps_conclusion_verbatim(self) -> None:
        result = _legacy_result()
        result.dashboard.pop("_reanchor_log", None)
        saved = self.db.save_analysis_history(
            result=result,
            query_id="query-pr189-rationale-no-audit",
            report_type="detailed",
            news_content="新闻摘要",
            context_snapshot=None,
            save_snapshot=False,
        )
        service = HistoryService(self.db)
        detail = service.resolve_and_get_detail(str(saved))
        self.assertEqual(
            detail["investment_conclusion"]["rationale"],
            _LEGACY_EXCERPT + _COGNITIVE_TAIL,
        )

    def test_independently_authored_rationale_untouched(self) -> None:
        authored = "基于长期胜率与估值安全边际，建议分批观察。"
        result = _legacy_result(
            investment_conclusion={"rationale": authored}
        )
        saved = self.db.save_analysis_history(
            result=result,
            query_id="query-pr189-rationale-authored",
            report_type="detailed",
            news_content="新闻摘要",
            context_snapshot=None,
            save_snapshot=False,
        )
        service = HistoryService(self.db)
        detail = service.resolve_and_get_detail(str(saved))
        self.assertEqual(detail["investment_conclusion"]["rationale"], authored)

    def test_mid_text_handquoted_excerpt_is_untouched(self) -> None:
        """后嵌在正文里的手工引用副本不在 producer 位置：整条 rationale 原样。"""
        quoted = f"上下文；{_LEGACY_EXCERPT}；更多独立分析"
        result = _legacy_result(investment_conclusion={"rationale": quoted})
        saved = self.db.save_analysis_history(
            result=result,
            query_id="query-pr189-rationale-midquote",
            report_type="detailed",
            news_content="新闻摘要",
            context_snapshot=None,
            save_snapshot=False,
        )
        service = HistoryService(self.db)
        detail = service.resolve_and_get_detail(str(saved))
        self.assertEqual(detail["investment_conclusion"]["rationale"], quoted)

    def test_equation_only_rationale_excerpt_is_removed(self) -> None:
        """摘录仅由旧算式组成（投影后为空）时删除精确片段与其后分隔符，
        保留其余文字。摘要摘录按 _generate_rationale 的真实衍生格式构造。"""
        from src.services.score_reanchor import summary_excerpt

        equation_only_summary = _OLD_EQUATION
        result = AnalysisResult(
            code="688981",
            name="中芯国际",
            sentiment_score=60,
            trend_prediction="震荡",
            operation_advice="观望",
            decision_type="hold",
            confidence_level="中",
            dashboard=_legacy_dashboard(),
            analysis_summary=equation_only_summary,
            investment_conclusion={
                "rationale": (
                    f"分析摘要: {summary_excerpt(equation_only_summary)}"
                    + _COGNITIVE_TAIL
                ),
            },
        )
        saved = self.db.save_analysis_history(
            result=result,
            query_id="query-pr189-rationale-equation-only",
            report_type="detailed",
            news_content="新闻摘要",
            context_snapshot=None,
            save_snapshot=False,
        )
        service = HistoryService(self.db)
        detail = service.resolve_and_get_detail(str(saved))
        self.assertEqual(
            detail["investment_conclusion"]["rationale"],
            _COGNITIVE_TAIL.lstrip("；"),
        )

    def test_completed_task_restoration_projects_conclusion_rationale(self) -> None:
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
                    "investment_conclusion": {
                        "rationale": _LEGACY_EXCERPT + _COGNITIVE_TAIL,
                    },
                },
                context_snapshot={
                    "enhanced_context": {"realtime": {"price": 120.04}}
                },
                sentiment_score=60,
                operation_advice="观望",
                trend_prediction="震荡",
                analysis_summary=_OLD_SUMMARY,
                investment_conclusion=json.dumps(
                    {"rationale": _LEGACY_EXCERPT + _COGNITIVE_TAIL},
                    ensure_ascii=False,
                ),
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
            result = get_analysis_status("task-pr189-conclusion")

        self.assertEqual(result.status, "completed")
        conclusion = result.result.report["investment_conclusion"]
        # 存储输入是 JSON 字符串时保持形状：有变更重序列化为字符串。
        if isinstance(conclusion, str):
            conclusion = json.loads(conclusion)
        self.assertEqual(conclusion["rationale"], _PROJECTED_EXCERPT + _COGNITIVE_TAIL)


def _signal_fields(**overrides: Any) -> Dict[str, Any]:
    expires_at = datetime.now() + timedelta(days=3)
    fields: Dict[str, Any] = {
        "stock_code": "688981",
        "stock_name": "中芯国际",
        "market": "cn",
        "source_type": "analysis",
        "source_report_id": None,
        "trace_id": "trace-pr189",
        "market_phase": "postmarket",
        "trigger_source": "system",
        "action": "watch",
        "action_label": "观望",
        "confidence": 0.6,
        "score": 60,
        "horizon": "3d",
        "reason": _OLD_SUMMARY,
        "status": "active",
        "expires_at": expires_at,
    }
    fields.update(overrides)
    return fields


class SignalReasonReadbackTestCase(_IsolatedHistoryDbTestCase):
    """DecisionSignal.reason 存档副本读取投影（真实历史正常入口）。"""

    def setUp(self) -> None:
        super().setUp()
        self.report_id = self._save_legacy_row("query-pr189-signal-report")
        self.repo = DecisionSignalRepository(self.db)
        self.service = DecisionSignalService(repo=self.repo, db_manager=self.db)
        self.legacy_signal = self.repo.create(
            _signal_fields(
                source_report_id=self.report_id,
                trace_id="trace-pr189-legacy",
            )
        )
        self.second_legacy_signal = self.repo.create(
            _signal_fields(
                source_report_id=self.report_id,
                trace_id="trace-pr189-legacy-2",
            )
        )

    def test_report_filtered_api_list_projects_reason(self) -> None:
        """真实 API report-filtered 列表投影；独立撰写 reason 原样保留。"""
        if TestClient is None or create_app is None:
            self.skipTest("fastapi is not installed in this test environment")

        static_dir = Path(self._temp_dir.name) / "empty-static"
        static_dir.mkdir(exist_ok=True)
        client = TestClient(create_app(static_dir=static_dir))

        response = client.get(
            f"/api/v1/decision-signals?source_report_id={self.report_id}"
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["total"], 2)
        for item in payload["items"]:
            self.assertEqual(item["reason"], _PROSE)

    def test_signal_detail_projects_reason(self) -> None:
        item = self.service.get_signal(self.legacy_signal.id)
        self.assertEqual(item["reason"], _PROSE)

    def test_latest_active_projects_reason(self) -> None:
        payload = self.service.get_latest_active(stock_code="688981", market="cn")
        reasons = [item["reason"] for item in payload["items"]]
        self.assertTrue(reasons)
        for reason in reasons:
            self.assertIn(reason, (_PROSE, "独立撰写的观察理由"))

    def test_missing_report_and_modern_signals_keep_reason(self) -> None:
        missing_report_signal = self.repo.create(
            _signal_fields(
                source_report_id=999999,
                trace_id="trace-pr189-missing",
            )
        )
        modern_signal = self.repo.create(
            _signal_fields(
                reason="独立撰写的观察理由",
                source_type="manual",
                source_report_id=None,
                trace_id="trace-pr189-manual",
            )
        )

        payload = self.service.list_signals(page=1, page_size=50)
        reasons = {item["id"]: item["reason"] for item in payload["items"]}
        self.assertEqual(reasons[missing_report_signal.id], _OLD_SUMMARY)
        self.assertEqual(reasons[modern_signal.id], "独立撰写的观察理由")
        self.assertEqual(reasons[self.legacy_signal.id], _PROSE)

    def test_handwritten_score_grammar_reason_on_linked_signal_kept(self) -> None:
        """挂在关联信号上但以相似 score 语法开头的手写 reason 原样保留：
        投影要求规范化后的 reason 与来源报告存储摘要相等。"""
        handwritten = self.repo.create(
            _signal_fields(
                reason="score = 50 + 30(多头) = 80，按个人框架记录的观察",
                source_report_id=self.report_id,
                trace_id="trace-pr189-handwritten",
            )
        )
        item = self.service.get_signal(handwritten.id)
        self.assertEqual(
            item["reason"], "score = 50 + 30(多头) = 80，按个人框架记录的观察"
        )

    def test_extra_whitespace_reason_still_projects(self) -> None:
        """writer 规范化（strip/空白归一）后的相等即投影：带多余空白的实际
        存储形状被保护。"""
        spaced = self.repo.create(
            _signal_fields(
                reason=f"  {_OLD_SUMMARY}  ",
                source_report_id=self.report_id,
                trace_id="trace-pr189-spaced",
            )
        )
        item = self.service.get_signal(spaced.id)
        self.assertEqual(item["reason"], _PROSE)

    def test_equation_only_reason_projects_to_empty_display(self) -> None:
        """摘录仅由旧算式组成的 reason 投影为空显示文本（区别于 None 哨兵）。"""
        equation_only_report = self._save_legacy_row(
            "query-pr189-signal-equation-only",
            analysis_summary=_OLD_EQUATION,
        )
        equation_signal = self.repo.create(
            _signal_fields(
                reason=_OLD_EQUATION,
                source_report_id=equation_only_report,
                trace_id="trace-pr189-equation-only",
            )
        )
        item = self.service.get_signal(equation_signal.id)
        self.assertEqual(item["reason"], "")

    def test_patch_and_get_share_projection_with_persisted_reason(self) -> None:
        """GET/PATCH(archive) 响应共用同一只读投影；存储 reason 不动。"""
        if TestClient is None or create_app is None:
            self.skipTest("fastapi is not installed in this test environment")

        static_dir = Path(self._temp_dir.name) / "empty-static"
        static_dir.mkdir(exist_ok=True)
        client = TestClient(create_app(static_dir=static_dir))
        signal_id = self.legacy_signal.id

        patched = client.patch(
            f"/api/v1/decision-signals/{signal_id}/status",
            json={"status": "archived"},
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.json()["reason"], _PROSE)

        fetched = client.get(f"/api/v1/decision-signals/{signal_id}")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["reason"], _PROSE)

        row = self.repo.get(signal_id)
        self.assertIsNotNone(row)
        self.assertEqual(row.reason, _OLD_SUMMARY)

    def test_stored_signal_rows_are_never_rewritten(self) -> None:
        self.service.get_signal(self.legacy_signal.id)
        row = self.repo.get(self.legacy_signal.id)
        self.assertIsNotNone(row)
        self.assertEqual(row.reason, _OLD_SUMMARY)


if __name__ == "__main__":
    unittest.main()
