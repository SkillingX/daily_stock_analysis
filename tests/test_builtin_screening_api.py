# -*- coding: utf-8 -*-
"""内置选股 API 测试：引擎分流、启用门槛、严格读回契约与零生成验证。"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.endpoints import alphasift as alphasift_endpoint
from src.config import Config
from src.services.task_queue import TaskStatus as QueueTaskStatus

_BUILTIN_RESULT: Dict[str, Any] = {
    "engine": "builtin",
    "run_id": "abc123def456",
    "strategy": "dual_low",
    "strategy_version": "1.2",
    "market": "cn",
    "snapshot_count": 5000,
    "eligible_count": 4800,
    "after_filter_count": 42,
    "funnel": [
        {"stage": "snapshot_rows", "count_in": 5000, "count_out": 5000},
        {"stage": "a_share_admission", "count_in": 5000, "count_out": 4800},
        {"stage": "hard_filter", "count_in": 4800, "count_out": 42},
    ],
    "filter_waterfall": [
        {"filter": "exclude_st", "before": 4800, "after": 4600, "removed": 200}
    ],
    "candidates": [
        {
            "rank": 1,
            "code": "600000",
            "name": "样本股份",
            "screen_score": 72.1,
            "final_score": 70.1,
            "price": 10.0,
            "change_pct": 0.5,
            "amount": 200_000_000.0,
            "total_mv": 20_000_000_000.0,
            "pe_ratio": 9.0,
            "pb_ratio": 1.0,
            "industry": "机械",
            "factor_scores": {"value": 80.0, "stability": 70.0},
            "reason": "因子拆解（快照时点字段）：value 80.0、stability 70.0",
            "risk_level": "low",
            "risk_score": 0.0,
            "risk_penalty": 0.0,
            "risk_flags": [],
            "portfolio_penalty": 0.0,
            "portfolio_flags": [],
            "llm_ranked": False,
        }
    ],
    "candidate_count": 1,
    "snapshot_source": "akshare_em",
    "snapshot_as_of": "2026-12-18T10:30:00+08:00",
    "snapshot_phase": "intraday",
    "session_date": "2026-12-18",
    "data_scope": "因子数据全部来自快照时点字段",
    "effective_factor_weights": {"value": 0.34, "stability": 0.2},
    "llm_ranked": False,
    "ranking_mode": "factor",
    "degradation": [],
    "risk_enabled": True,
    "portfolio_diversity_enabled": True,
    "portfolio_concentration_notes": [],
}


def _stored_run_payload() -> Dict[str, Any]:
    stored = dict(_BUILTIN_RESULT)
    stored["status"] = "completed"
    stored["params"] = {
        "strategy_version": "1.2",
        "hard_filters": {},
        "effective_factor_weights": {"value": 0.34},
    }
    stored["result"] = dict(_BUILTIN_RESULT)
    stored["created_at"] = "2026-12-18T10:31:00"
    return stored


class BuiltinScreeningApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        Config.reset_instance()
        self.service_patcher = patch(
            "api.v1.endpoints.alphasift.BuiltinScreeningService",
        )
        self.mock_service_cls = self.service_patcher.start()
        self.mock_service = self.mock_service_cls.return_value
        self.mock_service.get_run.return_value = None
        self.mock_service.list_runs.return_value = []

    def tearDown(self) -> None:
        self.service_patcher.stop()
        Config.reset_instance()

    def _config(self, *, builtin_enabled: bool = True) -> Config:
        return Config(screening_builtin_enabled=builtin_enabled)

    def _app(self, config: Config) -> FastAPI:
        app = FastAPI()
        app.include_router(alphasift_endpoint.router, prefix="/api/v1/alphasift")
        app.dependency_overrides[alphasift_endpoint.get_config_dep] = lambda: config
        return app

    def _client(self, config: Config) -> TestClient:
        return TestClient(self._app(config))

    # --- 同步端点 ---

    def test_builtin_screen_returns_builtin_payload(self) -> None:
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        response = self._client(self._config()).post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual("builtin", payload["engine"])
        self.assertEqual("1.2", payload["strategy_version"])
        self.assertFalse(payload["llm_ranked"])
        self.assertEqual(1, payload["candidate_count"])
        self.assertIn("funnel", payload)
        self.assertIn("snapshot_as_of", payload)
        self.assertIn("data_scope", payload)
        self.mock_service.screen.assert_called_once_with(max_results=5)

    def test_builtin_screen_refuses_when_disabled(self) -> None:
        response = self._client(self._config(builtin_enabled=False)).post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual("screening_builtin_disabled", response.json()["detail"]["error"])

    def test_engine_default_stays_external(self) -> None:
        """默认（未传 engine）仍走外部 AlphaSift，不触碰内置服务。"""
        config = self._config(builtin_enabled=True)
        client = self._client(config)
        with patch.object(
            alphasift_endpoint,
            "_service",
            side_effect=lambda cfg: _external_service_stub(cfg),
        ):
            response = client.post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 3},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual("external", payload.get("engine", "external"))
        self.mock_service.screen.assert_not_called()

    def test_engine_must_be_known_value(self) -> None:
        response = self._client(self._config()).post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "chatgpt"},
        )
        self.assertEqual(response.status_code, 422)

    def test_builtin_rejects_unsupported_market_on_sync(self) -> None:
        response = self._client(self._config()).post(
            "/api/v1/alphasift/screen",
            json={"market": "us", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(response.status_code, 422)
        detail = response.json()["detail"]
        self.assertEqual("screening_builtin_invalid_target", detail["error"])
        self.assertIn("us", detail["message"])

    def test_builtin_rejects_unsupported_strategy_on_sync(self) -> None:
        response = self._client(self._config()).post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "bogus", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(response.status_code, 422)
        detail = response.json()["detail"]
        self.assertEqual("screening_builtin_invalid_target", detail["error"])
        self.assertIn("bogus", detail["message"])

    def test_builtin_rejects_unsupported_market_on_enqueue(self) -> None:
        accepted = self._client(self._config()).post(
            "/api/v1/alphasift/screen/tasks",
            json={"market": "us", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(accepted.status_code, 422)
        self.assertEqual(
            "screening_builtin_invalid_target", accepted.json()["detail"]["error"]
        )

    def test_builtin_rejects_unsupported_strategy_on_enqueue(self) -> None:
        accepted = self._client(self._config()).post(
            "/api/v1/alphasift/screen/tasks",
            json={"market": "cn", "strategy": "bogus", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(accepted.status_code, 422)
        self.assertEqual(
            "screening_builtin_invalid_target", accepted.json()["detail"]["error"]
        )

    def test_external_path_keeps_legacy_market_strategy_behavior(self) -> None:
        """engine=external 不做 builtin 目标校验，保持旧行为。"""
        config = self._config(builtin_enabled=False)
        with patch.object(
            alphasift_endpoint,
            "_service",
            side_effect=_external_service_stub,
        ):
            response = self._client(config).post(
                "/api/v1/alphasift/screen",
                json={"market": "us", "strategy": "bogus", "max_results": 5},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual("external", response.json().get("engine", "external"))

    # --- 后台任务 ---

    def test_builtin_task_submission_and_polling(self) -> None:
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        client = self._client(self._config())
        accepted = client.post(
            "/api/v1/alphasift/screen/tasks",
            json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(accepted.status_code, 202)
        accepted_payload = accepted.json()
        self.assertEqual("builtin", accepted_payload.get("engine"))
        task_id = accepted_payload["task_id"]

        status = client.get(f"/api/v1/alphasift/screen/tasks/{task_id}")
        self.assertEqual(status.status_code, 200)
        task_payload = status.json()
        self.assertIn(
            task_payload["status"], ("pending", "processing", "completed", "failed")
        )
        if task_payload["status"] == "completed":
            self.assertEqual("builtin", task_payload["result"]["engine"])

    def test_builtin_task_refuses_when_disabled(self) -> None:
        accepted = self._client(self._config(builtin_enabled=False)).post(
            "/api/v1/alphasift/screen/tasks",
            json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(accepted.status_code, 403)

    def test_task_status_rejects_normal_analysis_tasks(self) -> None:
        from src.services.task_queue import get_task_queue

        client = self._client(self._config())
        queue = get_task_queue()
        task = queue.submit_background_task(
            lambda: {"report": "x"},
            stock_code="600000",
            stock_name="普通分析",
            report_type="stock_analysis",
            task_id="normal-analysis-task",
        )
        response = client.get(f"/api/v1/alphasift/screen/tasks/{task.task_id}")
        self.assertEqual(response.status_code, 404)

    # --- 运行读回（严格契约） ---

    def test_list_runs_endpoint(self) -> None:
        self.mock_service.list_runs.return_value = [_stored_run_payload()]
        response = self._client(self._config()).get("/api/v1/alphasift/screen/runs")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(1, len(payload["runs"]))
        run = payload["runs"][0]
        self.assertEqual("builtin", run["engine"])
        self.assertEqual("completed", run["status"])
        self.assertIn("params", run)

    def test_get_run_endpoint(self) -> None:
        self.mock_service.get_run.return_value = _stored_run_payload()
        response = self._client(self._config()).get("/api/v1/alphasift/screen/runs/abc123def456")
        self.assertEqual(response.status_code, 200)
        self.assertEqual("dual_low", response.json()["strategy"])

    def test_get_run_unknown_returns_404(self) -> None:
        self.mock_service.get_run.return_value = None
        response = self._client(self._config()).get("/api/v1/alphasift/screen/runs/missing000")
        self.assertEqual(response.status_code, 404)
        self.assertEqual("screening_run_not_found", response.json()["detail"]["error"])

    # --- status 暴露内置可用性 ---

    def test_status_exposes_builtin_block(self) -> None:
        with patch.object(
            alphasift_endpoint,
            "_service",
            side_effect=lambda cfg: _external_status_stub(cfg),
        ):
            response = self._client(self._config(builtin_enabled=True)).get(
                "/api/v1/alphasift/status"
            )
        self.assertEqual(response.status_code, 200)
        builtin = response.json().get("builtin")
        self.assertIsNotNone(builtin)
        self.assertTrue(builtin["enabled"])
        self.assertEqual("dual_low", builtin["strategy"])
        self.assertEqual("1.2", builtin["strategy_version"])

    # --- 零生成验证 ---

    def test_builtin_sync_path_makes_zero_generation_calls(self) -> None:
        """已配置有效模型时，内置同步路径零模型生成调用。"""
        import litellm

        config = self._config()
        config.litellm_model = "gpt-4o-mini"
        config.llm_api_key = "sk-sentinel"
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        completion_sentinel = MagicMock(side_effect=AssertionError("规则模式不得发起模型生成调用"))
        with patch.object(litellm, "completion", completion_sentinel), patch(
            "src.services.alphasift_service._enrich_candidates_with_dsa",
            side_effect=AssertionError("内置路径不得走外部 AlphaSift 增强"),
        ):
            response = self._client(config).post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
            )
        self.assertEqual(response.status_code, 200)
        completion_sentinel.assert_not_called()

    def test_builtin_background_path_makes_zero_generation_calls(self) -> None:
        """已配置有效模型时，内置后台任务路径零模型生成调用。"""
        import litellm

        config = self._config()
        config.litellm_model = "gpt-4o-mini"
        config.llm_api_key = "sk-sentinel"
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        completion_sentinel = MagicMock(side_effect=AssertionError("规则模式不得发起模型生成调用"))
        with patch.object(litellm, "completion", completion_sentinel):
            client = self._client(config)
            accepted = client.post(
                "/api/v1/alphasift/screen/tasks",
                json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
            )
            self.assertEqual(accepted.status_code, 202)
            task_id = accepted.json()["task_id"]
            from src.services.task_queue import get_task_queue

            deadline = 5.0
            waited = 0.0
            while waited < deadline:
                task = get_task_queue().get_task(task_id)
                if task is not None and task.status in (
                    QueueTaskStatus.COMPLETED,
                    QueueTaskStatus.FAILED,
                ):
                    break
                waited += 0.05
            status = client.get(f"/api/v1/alphasift/screen/tasks/{task_id}")
        self.assertEqual(status.json()["status"], "completed", status.json())
        completion_sentinel.assert_not_called()


def _external_service_stub(_cfg: Any) -> Any:
    """最小外部 AlphaSift 服务替身：screen 返回可识别的外部 payload。"""
    stub = MagicMock()
    stub.screen.return_value = {
        "enabled": True,
        "candidates": [],
        "candidate_count": 0,
        "strategy": "dual_low",
        "market": "cn",
        "engine": "external",
    }
    return stub


def _external_status_stub(_cfg: Any) -> Any:
    stub = MagicMock()
    stub.status.return_value = {"enabled": True, "available": True}
    return stub


_EASTMONEY_FIXTURE_ROWS = [
    {
        "代码": "600000",
        "名称": "浦发银行",
        "最新价": 9.0,
        "涨跌幅": 0.6,
        "成交额": 300_000_000.0,
        "总市值": 28_000_000_000.0,
        "流通市值": 26_000_000_000.0,
        "市盈率-动态": 6.0,
        "市净率": 0.5,
        "量比": 1.1,
        "换手率": 0.9,
        "行业": "银行",
    },
    {
        "代码": "000001",
        "名称": "平安银行",
        "最新价": 12.0,
        "涨跌幅": 1.0,
        "成交额": 500_000_000.0,
        "总市值": 230_000_000_000.0,
        "流通市值": 220_000_000_000.0,
        "市盈率-动态": 5.0,
        "市净率": 0.7,
        "量比": 1.3,
        "换手率": 1.0,
        "行业": "银行",
    },
    # 非股票证券：准入层必须剔除
    {"代码": "110001", "名称": "某可转债", "最新价": 105.0, "涨跌幅": 0.1, "成交额": 90_000_000.0, "总市值": 0, "市盈率-动态": 0, "市净率": 0},
    {"代码": "510300", "名称": "沪深300ETF", "最新价": 4.0, "涨跌幅": 0.2, "成交额": 800_000_000.0, "总市值": 0, "市盈率-动态": 0, "市净率": 0},
    {"代码": "900001", "名称": "某B股", "最新价": 0.5, "涨跌幅": 1.0, "成交额": 60_000_000.0, "总市值": 0, "市盈率-动态": 8.0, "市净率": 1.0},
]


class BuiltinScreeningEndToEndApiTestCase(unittest.TestCase):
    """真实服务 + fixture 快照经实际 ASGI 端点的端到端验证。"""

    def setUp(self) -> None:
        Config.reset_instance()
        from src.storage import DatabaseManager

        DatabaseManager.reset_instance()
        self._tmpdir = tempfile.TemporaryDirectory()
        db_url = f"sqlite:///{Path(self._tmpdir.name) / 'screening_e2e.db'}"
        self.db = DatabaseManager(db_url=db_url)
        self._DatabaseManager = DatabaseManager
        self.config = Config(screening_builtin_enabled=True)

    def tearDown(self) -> None:
        self._DatabaseManager.reset_instance()
        Config.reset_instance()
        self._tmpdir.cleanup()

    def test_sync_endpoint_excludes_non_equity_instruments_and_makes_zero_model_calls(
        self,
    ) -> None:
        import litellm

        app = FastAPI()
        app.include_router(alphasift_endpoint.router, prefix="/api/v1/alphasift")
        app.dependency_overrides[alphasift_endpoint.get_config_dep] = lambda: self.config
        completion_sentinel = MagicMock(side_effect=AssertionError("规则模式不得发起模型生成调用"))

        with patch(
            "src.services.screening.service._build_snapshot_fetcher",
            return_value=lambda: pd.DataFrame(_EASTMONEY_FIXTURE_ROWS),
        ), patch.object(litellm, "completion", completion_sentinel):
            response = TestClient(app).post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 10, "engine": "builtin"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual("builtin", payload["engine"])
        codes = {item["code"] for item in payload["candidates"]}
        self.assertNotIn("110001", codes)
        self.assertNotIn("510300", codes)
        self.assertNotIn("900001", codes)
        admission = next(
            step for step in payload["funnel"] if step["stage"] == "a_share_admission"
        )
        self.assertEqual(5, admission["count_in"])
        self.assertEqual(2, admission["count_out"])
        self.assertEqual(2, payload["eligible_count"])
        completion_sentinel.assert_not_called()

        stored = alphasift_endpoint.BuiltinScreeningService(self.config).get_run(
            payload["run_id"]
        )
        self.assertIsNotNone(stored)
        self.assertEqual(payload["candidate_count"], stored["result"]["candidate_count"])

    def test_queued_endpoint_completes_with_zero_model_calls(self) -> None:
        import litellm

        app = FastAPI()
        app.include_router(alphasift_endpoint.router, prefix="/api/v1/alphasift")
        app.dependency_overrides[alphasift_endpoint.get_config_dep] = lambda: self.config
        completion_sentinel = MagicMock(side_effect=AssertionError("规则模式不得发起模型生成调用"))

        with patch(
            "src.services.screening.service._build_snapshot_fetcher",
            return_value=lambda: pd.DataFrame(_EASTMONEY_FIXTURE_ROWS),
        ), patch.object(litellm, "completion", completion_sentinel):
            client = TestClient(app)
            accepted = client.post(
                "/api/v1/alphasift/screen/tasks",
                json={"market": "cn", "strategy": "dual_low", "max_results": 10, "engine": "builtin"},
            )
            self.assertEqual(accepted.status_code, 202)
            task_id = accepted.json()["task_id"]
            from src.services.task_queue import get_task_queue

            waited = 0.0
            while waited < 5.0:
                task = get_task_queue().get_task(task_id)
                if task is not None and task.status in (QueueTaskStatus.COMPLETED, QueueTaskStatus.FAILED):
                    break
                time.sleep(0.05)
                waited += 0.05
            status = client.get(f"/api/v1/alphasift/screen/tasks/{task_id}")

        payload = status.json()
        self.assertEqual("completed", payload["status"], payload)
        self.assertEqual("builtin", payload["engine"])
        result = payload.get("result") or {}
        codes = {item["code"] for item in result.get("candidates", [])}
        self.assertNotIn("110001", codes)
        self.assertNotIn("510300", codes)
        self.assertNotIn("900001", codes)
        completion_sentinel.assert_not_called()


if __name__ == "__main__":
    unittest.main()
