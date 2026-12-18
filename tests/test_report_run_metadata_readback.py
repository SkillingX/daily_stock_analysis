# -*- coding: utf-8 -*-
"""Issue #173：run_metadata 持久化与历史读回（隔离 SQLite）。

覆盖验收第 2 条：
- ``SAVE_CONTEXT_SNAPSHOT=false``（save_snapshot=False）时 run_metadata 仍落库，
  完整快照继续关闭；
- 旧记录（无 run_metadata 值）读回 None，既有入口与展示不变；
- 历史 API 详情返回结构化 run_metadata；读取失败不炸接口。
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

try:
    from fastapi.testclient import TestClient
    from api.app import create_app
except ImportError:  # pragma: no cover
    TestClient = None
    create_app = None

import src.auth as auth
from src.config import Config
from src.analyzer import AnalysisResult
from src.storage import DatabaseManager, AnalysisHistory
from src.services.history_service import HistoryService
from src.services.report_input_status import (
    NEWS_STATUS_ALL_FAILED,
    NEWS_STATUS_SUCCESS_WITH_RESULTS,
    compose_report_run_metadata,
    build_news_outcome_from_intel,
)


def _news_metadata(*, status: str = NEWS_STATUS_ALL_FAILED) -> dict:
    outcome = build_news_outcome_from_intel(
        {"latest_news": {"success": False, "results": [], "provider": "bocha",
                         "error_message": "超时"}},
        service_available=True,
    )
    assert outcome["status"] == NEWS_STATUS_ALL_FAILED or status != NEWS_STATUS_ALL_FAILED
    metadata = compose_report_run_metadata(
        news_outcome=outcome,
        quote_provenance={
            "quote_source": "tencent",
            "fallback_from": "efinance",
            "provider_timestamp": None,
            "fields": {
                "current_price": {
                    "source": "tencent",
                    "observed_at": None,
                    "fetched_at": "2026-12-17T10:00:00+00:00",
                    "selection_reason": "primary",
                    "is_stale": None,
                }
            },
        },
        query_id="q-meta",
        stock_code="600519",
    )
    return metadata


def _success_metadata(*, result_count: int = 1) -> dict:
    outcome = build_news_outcome_from_intel(
        {"latest_news": {"success": True, "results": [{"t": i} for i in range(result_count)],
                         "provider": "bocha", "error_message": None}},
        service_available=True,
    )
    return compose_report_run_metadata(
        news_outcome=outcome,
        quote_provenance=None,
        query_id="q-success",
        stock_code="600519",
    )


class RunMetadataPersistenceTestCase(unittest.TestCase):
    """隔离 SQLite：save_analysis_history 独立于快照持久化 run_metadata。"""

    def setUp(self) -> None:
        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._temp_dir.name, "test_run_metadata.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()

    def _build_result(self) -> AnalysisResult:
        return AnalysisResult(
            code="600519",
            name="贵州茅台",
            sentiment_score=70,
            trend_prediction="看多",
            operation_advice="持有",
        )

    def test_run_metadata_persists_while_snapshot_disabled(self) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-meta",
            report_type="simple",
            news_content=None,
            context_snapshot={"enhanced_context": {"code": "600519"}},
            save_snapshot=False,
            run_metadata=_news_metadata(),
        )
        self.assertGreater(saved, 0)

        with self.db.get_session() as session:
            row = session.get(AnalysisHistory, saved)
            self.assertIsNotNone(row)
            self.assertIsNone(row.context_snapshot)  # 完整快照继续关闭
            payload = json.loads(row.run_metadata)
            self.assertEqual(payload["version"], 1)
            self.assertEqual(payload["news"]["status"], NEWS_STATUS_ALL_FAILED)
            self.assertEqual(
                payload["adopted_quote_fields"]["fields"]["current_price"]["source"],
                "tencent",
            )
            # 未知观测时间如实为 null
            self.assertIsNone(
                payload["adopted_quote_fields"]["fields"]["current_price"]["observed_at"]
            )

    def test_run_metadata_persists_alongside_snapshot(self) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-meta-snap",
            report_type="simple",
            news_content="新闻摘要",
            context_snapshot={"enhanced_context": {"code": "600519"}},
            save_snapshot=True,
            run_metadata=_success_metadata(),
        )
        self.assertGreater(saved, 0)
        with self.db.get_session() as session:
            row = session.get(AnalysisHistory, saved)
            self.assertIsNotNone(row.context_snapshot)
            payload = json.loads(row.run_metadata)
            self.assertEqual(payload["news"]["status"], NEWS_STATUS_SUCCESS_WITH_RESULTS)

    def test_legacy_record_without_run_metadata_reads_none(self) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-legacy",
            report_type="simple",
            news_content="新闻摘要",
            context_snapshot=None,
            save_snapshot=False,
        )
        self.assertGreater(saved, 0)
        service = HistoryService(self.db)
        detail = service.resolve_and_get_detail(str(saved))
        self.assertIsNotNone(detail)
        self.assertIsNone(detail.get("run_metadata"))

    def test_detail_dict_parses_run_metadata(self) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-meta",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
            run_metadata=_news_metadata(),
        )
        service = HistoryService(self.db)
        detail = service.resolve_and_get_detail(str(saved))
        self.assertIsNotNone(detail)
        metadata = detail["run_metadata"]
        self.assertEqual(metadata["news"]["status"], NEWS_STATUS_ALL_FAILED)
        self.assertEqual(metadata["stock_code"], "600519")

    def test_corrupted_run_metadata_reads_none(self) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-corrupt",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
        )
        with self.db.get_session() as session:
            row = session.get(AnalysisHistory, saved)
            row.run_metadata = "{broken json"
            session.add(row)
            session.commit()
        service = HistoryService(self.db)
        detail = service.resolve_and_get_detail(str(saved))
        self.assertIsNone(detail.get("run_metadata"))

    def test_invalid_total_results_falls_back_consistently(self) -> None:
        """复审条 6：无效 total_results 在详情与诊断里同样 fallback，不抛错。"""
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-invalid-count",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
        )
        with self.db.get_session() as session:
            row = session.get(AnalysisHistory, saved)
            row.run_metadata = json.dumps(
                {
                    "version": 1,
                    "news": {
                        "status": "success_with_results",
                        "service_available": True,
                        "attempted_dimensions": "not-a-number",
                        "total_results": "abc",
                        "dimensions": [
                            {
                                "dimension": "latest_news",
                                "provider": "bocha",
                                "success": True,
                                "result_count": "also-bad",
                            }
                        ],
                    },
                    "adopted_quote_fields": None,
                }
            )
            session.add(row)
            session.commit()

        service = HistoryService(self.db)
        # 详情与诊断都不抛 ValueError；计数按 0 归一
        detail = service.resolve_and_get_detail(str(saved))
        self.assertIsNotNone(detail)
        news = detail["run_metadata"]["news"]
        self.assertEqual(news["total_results"], 0)
        self.assertEqual(news["attempted_dimensions"], 0)
        self.assertEqual(news["dimensions"][0]["result_count"], 0)
        summary = service.resolve_and_get_diagnostics(str(saved))
        self.assertIsNotNone(summary)

    def test_malformed_attempts_reads_consistently_across_surfaces(self) -> None:
        """四次复审缺陷 3：attempts=1（数字）的历史行在详情/诊断/Markdown
        三面同一优雅读回——attempts 归一为空列表、嵌套条目只留批准投影键、
        不抛错、不记录无效值。"""
        import logging

        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-bad-attempts",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
        )
        with self.db.get_session() as session:
            row = session.get(AnalysisHistory, saved)
            row.run_metadata = json.dumps(
                {
                    "version": 1,
                    "news": {
                        "status": "partial_failure",
                        "service_available": True,
                        "attempted_dimensions": 1,
                        "total_results": 1,
                        "dimensions": [
                            {
                                "dimension": "latest_news",
                                "provider": "bocha",
                                "success": True,
                                "result_count": 1,
                                "error_category": None,
                                "attempts": 1,
                            }
                        ],
                    },
                    "adopted_quote_fields": None,
                }
            )
            session.add(row)
            session.commit()

        service = HistoryService(self.db)
        detail = service.resolve_and_get_detail(str(saved))
        self.assertIsNotNone(detail)
        dim = detail["run_metadata"]["news"]["dimensions"][0]
        self.assertEqual(dim["attempts"], [])
        self.assertNotIn("raw_bogus_key", json.dumps(detail))

        summary = service.resolve_and_get_diagnostics(str(saved))
        self.assertIsNotNone(summary)

        markdown = service.get_markdown_report(str(saved))
        self.assertIsNotNone(markdown)

        # 不记录无效载荷值（读回路径零日志）
        with self.assertNoLogs("src.services.history_service", level="DEBUG"):
            service.resolve_and_get_detail(str(saved))
        with self.assertNoLogs("src.services.report_input_status", level="DEBUG"):
            service.resolve_and_get_diagnostics(str(saved))

    def test_markdown_rebuild_renders_truthful_news_status(self) -> None:
        """复审条 5：进程重启后的历史 Markdown 与通知消费同一份元数据。"""
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-markdown",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
            run_metadata=_news_metadata(),
        )
        service = HistoryService(self.db)
        markdown = service.get_markdown_report(str(saved))
        self.assertIsNotNone(markdown)
        self.assertIn("新闻检索失败", markdown)
        secret_probe = "sk-should-not-appear"
        self.assertNotIn(secret_probe, markdown)

    def test_markdown_rebuild_discloses_adopted_quote_provenance(self) -> None:
        """二次复审条 2：重建 Markdown 披露实际采纳的行情字段来源与观测时间。

        含整源接管前缀、未知时间如实标注；被拒量比（payload 无）不显示。
        三次复审：观测时间按存储时钟显式标注时区（UTC/时区未知），
        不截掉偏移把 UTC 时刻误读为本地时钟。
        """
        outcome = build_news_outcome_from_intel(
            {
                "latest_news": {
                    "success": True,
                    "results": [{"t": 1}],
                    "provider": "bocha",
                    "error_message": None,
                }
            },
            service_available=True,
        )
        metadata = compose_report_run_metadata(
            news_outcome=outcome,
            quote_provenance={
                "quote_source": "tencent",
                "fallback_from": "efinance",
                "provider_timestamp": None,
                "fields": {
                    "price": {
                        "source": "tencent",
                        "observed_at": None,
                        "fetched_at": None,
                        "selection_reason": "primary",
                        "is_stale": None,
                    },
                    "volume_ratio": {
                        "source": "akshare_em",
                        "observed_at": "2026-12-17T09:59:00+00:00",
                        "fetched_at": None,
                        "selection_reason": "quote_supplement",
                        "is_stale": False,
                    },
                    "turnover_rate": {
                        "source": "akshare_em",
                        "observed_at": "2026-12-17T09:59:00",
                        "fetched_at": None,
                        "selection_reason": "quote_supplement",
                        "is_stale": False,
                    },
                },
            },
            query_id="q-markdown-quote",
            stock_code="600519",
        )
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-markdown-quote",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
            run_metadata=metadata,
        )
        service = HistoryService(self.db)
        markdown = service.get_markdown_report(str(saved))
        self.assertIsNotNone(markdown)
        self.assertIn("主源 efinance 失败", markdown)
        self.assertIn("价格", markdown)
        self.assertIn("tencent", markdown)
        self.assertIn("观测时间未知", markdown)
        self.assertIn("量比", markdown)
        self.assertIn("akshare_em", markdown)
        self.assertIn("2026-12-17 09:59 UTC", markdown)
        self.assertIn("2026-12-17 09:59，时区未知", markdown)


class RunMetadataDiagnosticsTestCase(unittest.TestCase):
    """读回诊断：快照缺席时依据 run_metadata 区分失败与零命中。"""

    def test_in_memory_analysis_response_uses_result_metadata(self) -> None:
        """内存分析响应（同步入口）把 result.report_run_metadata 传入诊断。"""
        from src.services.analysis_service import AnalysisService

        result = self._build_result()
        result.report_run_metadata = _news_metadata()
        payload = AnalysisService()._build_analysis_response(
            result, "q-mem", report_type="simple"
        )
        news = payload["diagnostic_summary"]["components"]["news"]
        self.assertEqual(news["status"], "failed")
        self.assertEqual(news["details"]["evidence_scope"], "run_metadata")

    def setUp(self) -> None:
        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._temp_dir.name, "test_run_metadata_diag.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()

    def _build_result(self) -> AnalysisResult:
        return AnalysisResult(
            code="600519",
            name="贵州茅台",
            sentiment_score=70,
            trend_prediction="看多",
            operation_advice="持有",
        )

    def test_diagnostics_distinguish_all_failed_without_snapshot(self) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-diag",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
            run_metadata=_news_metadata(),
        )
        service = HistoryService(self.db)
        summary = service.resolve_and_get_diagnostics(str(saved))
        self.assertIsNotNone(summary)
        news = summary["components"]["news"]
        self.assertEqual(news["status"], "failed")
        self.assertIn("失败", news["message"])

    def test_diagnostics_success_empty_is_degraded_not_failed(self) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-diag-empty",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
            run_metadata=_success_metadata(result_count=0),
        )
        service = HistoryService(self.db)
        summary = service.resolve_and_get_diagnostics(str(saved))
        news = summary["components"]["news"]
        self.assertEqual(news["status"], "degraded")
        self.assertIn("未命中", news["message"])

    def test_diagnostics_never_carry_supplier_appid_strings(self) -> None:
        """复审条 5：appid 形态的供应商字符串不进诊断摘要与消息。"""
        secret = "appid=zz-case-appid-77"
        outcome = build_news_outcome_from_intel(
            {
                "latest_news": {
                    "success": False,
                    "results": [],
                    "provider": "bocha",
                    "error_message": f"request refused: {secret}",
                }
            },
            service_available=True,
        )
        metadata = compose_report_run_metadata(
            news_outcome=outcome,
            quote_provenance=None,
            query_id="q-diag-appid",
            stock_code="600519",
        )
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-diag-appid",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
            run_metadata=metadata,
        )
        service = HistoryService(self.db)
        summary = service.resolve_and_get_diagnostics(str(saved))
        news = summary["components"]["news"]
        self.assertEqual(news["status"], "failed")
        self.assertNotIn("zz-case-appid-77", json.dumps(summary, ensure_ascii=False))
        # 复制文本（copy_text）同样不携带
        self.assertNotIn("zz-case-appid-77", json.dumps(summary.get("copy", "")))


@unittest.skipIf(TestClient is None or create_app is None, "fastapi not installed")
class RunMetadataApiReadbackTestCase(unittest.TestCase):
    """历史 API 详情读回结构化 run_metadata。"""

    def setUp(self) -> None:
        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._temp_dir.name, "test_run_metadata_api.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        static_dir = Path(self._temp_dir.name) / "empty-static"
        static_dir.mkdir(exist_ok=True)
        self.client = TestClient(create_app(static_dir=static_dir))

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()

    def _build_result(self) -> AnalysisResult:
        return AnalysisResult(
            code="600519",
            name="贵州茅台",
            sentiment_score=70,
            trend_prediction="看多",
            operation_advice="持有",
        )

    @patch("src.auth.is_auth_enabled", return_value=False)
    def test_detail_endpoint_returns_run_metadata(self, _mock_auth) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-api",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
            run_metadata=_news_metadata(),
        )
        self.assertGreater(saved, 0)

        response = self.client.get(f"/api/v1/history/{saved}")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        metadata = payload["details"]["run_metadata"]
        self.assertIsNotNone(metadata)
        self.assertEqual(metadata["news"]["status"], NEWS_STATUS_ALL_FAILED)
        self.assertEqual(metadata["news"]["attempted_dimensions"], 1)
        self.assertEqual(
            metadata["adopted_quote_fields"]["quote_source"], "tencent"
        )

    @patch("src.auth.is_auth_enabled", return_value=False)
    def test_detail_endpoint_old_record_has_null_run_metadata(self, _mock_auth) -> None:
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-api-legacy",
            report_type="simple",
            news_content="新闻摘要",
            context_snapshot=None,
            save_snapshot=False,
        )
        response = self.client.get(f"/api/v1/history/{saved}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["details"]["run_metadata"])

    @patch("src.auth.is_auth_enabled", return_value=False)
    def test_detail_endpoint_error_tokens_stay_redacted(self, _mock_auth) -> None:
        """带 token 的供应商错误经生产路径入库后，持久化行与 API 响应都不含 token。"""
        from src.services.report_input_status import (
            build_news_outcome_from_intel,
            compose_report_run_metadata,
        )

        secret = "sk-api-secret-424242"
        outcome = build_news_outcome_from_intel(
            {
                "latest_news": {
                    "success": False,
                    "results": [],
                    "provider": "bocha",
                    "error_message": f"boom with key {secret}",
                }
            },
            service_available=True,
        )
        metadata = compose_report_run_metadata(
            news_outcome=outcome,
            quote_provenance=None,
            query_id="q-api-secret",
            stock_code="600519",
        )
        saved = self.db.save_analysis_history(
            result=self._build_result(),
            query_id="q-api-secret",
            report_type="simple",
            news_content=None,
            context_snapshot=None,
            save_snapshot=False,
            run_metadata=metadata,
        )

        with self.db.get_session() as session:
            row = session.get(AnalysisHistory, saved)
            self.assertIsNotNone(row.run_metadata)
            self.assertNotIn(secret, row.run_metadata)

        response = self.client.get(f"/api/v1/history/{saved}")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(secret, response.text)


if __name__ == "__main__":
    unittest.main()
