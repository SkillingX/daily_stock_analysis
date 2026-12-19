# -*- coding: utf-8 -*-
"""内置选股 API 测试：引擎分流、启用与市场前置、严格契约、零生成与持久化读回。"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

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
    "requested_max_results": 5,
    "persisted": True,
    "snapshot_count": 5000,
    "eligible_count": 4800,
    "after_filter_count": 42,
    "returned_count": 1,
    "funnel": [
        {"stage": "snapshot_rows", "count_in": 5000, "count_out": 5000},
        {"stage": "a_share_admission", "count_in": 5000, "count_out": 4800},
        {"stage": "hard_filter", "count_in": 4800, "count_out": 42},
        {"stage": "returned", "count_in": 42, "count_out": 1},
    ],
    "filter_waterfall": [
        {"filter": "exclude_st", "before": 4800, "after": 4600, "removed": 200}
    ],
    "qualification_counts": {"duplicates_removed_rows": 3},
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
            "pe_ttm": 9.0,
            "pb_ratio": 1.0,
            "industry": "机械",
            "factor_scores": {"value": 80.0, "stability": 70.0},
            "missing_factors": [],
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
    "factor_data_coverage": {"value": 42, "activity": 40},
    "snapshot_source": "eastmoney_clist",
    "snapshot_observed_at": "2026-12-18T10:30:00+08:00",
    "snapshot_fetched_at": "2026-12-18T10:31:00+08:00",
    "snapshot_as_of": "2026-12-18T10:31:00+08:00",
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
    stored["snapshot_as_of"] = _BUILTIN_RESULT["snapshot_fetched_at"]
    stored["snapshot_observed_at"] = _BUILTIN_RESULT["snapshot_observed_at"]
    stored["params"] = {
        "strategy_version": "1.2",
        "hard_filters": {},
        "effective_factor_weights": {"value": 0.34},
        "requested_max_results": 5,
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

    def _client(self, config: Config) -> TestClient:
        app = FastAPI()
        app.include_router(alphasift_endpoint.router, prefix="/api/v1/alphasift")
        app.dependency_overrides[alphasift_endpoint.get_config_dep] = lambda: config
        return TestClient(app)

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
        self.assertTrue(payload["persisted"])
        self.assertEqual(5, payload["requested_max_results"])
        self.assertFalse(payload["llm_ranked"])
        self.assertEqual(1, payload["candidate_count"])
        candidate = payload["candidates"][0]
        self.assertEqual("600000", candidate["code"])
        self.assertIn("pe_ttm", candidate)
        self.assertIn("missing_factors", candidate)
        self.assertIn("factor_data_coverage", payload)
        self.assertIn("snapshot_observed_at", payload)
        self.assertIn("snapshot_fetched_at", payload)
        self.mock_service.screen.assert_called_once_with(
            max_results=5, strategy="dual_low", compat_allowed=True, enable_model_rerank=False
        )

    def test_builtin_screen_refuses_when_disabled(self) -> None:
        response = self._client(self._config(builtin_enabled=False)).post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual("screening_builtin_disabled", response.json()["detail"]["error"])

    # --- 模型重排逐请求 opt-in（#187）---

    def test_model_rerank_opt_in_passes_through_on_sync(self) -> None:
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        response = self._client(self._config()).post(
            "/api/v1/alphasift/screen",
            json={
                "market": "cn",
                "strategy": "dual_low",
                "max_results": 5,
                "engine": "builtin",
                "enable_model_rerank": True,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.mock_service.screen.assert_called_once_with(
            max_results=5, strategy="dual_low", compat_allowed=True, enable_model_rerank=True
        )

    def test_model_rerank_opt_in_passes_through_on_enqueue(self) -> None:
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        accepted = self._client(self._config()).post(
            "/api/v1/alphasift/screen/tasks",
            json={
                "market": "cn",
                "strategy": "dual_low",
                "max_results": 5,
                "engine": "builtin",
                "enable_model_rerank": True,
            },
        )
        self.assertEqual(accepted.status_code, 202)
        self.mock_service.screen.assert_called_once_with(
            max_results=5, strategy="dual_low", compat_allowed=True, enable_model_rerank=True
        )

    def test_model_rerank_rejected_on_external_engine(self) -> None:
        # 外部引擎不支持内置重排：显式 422，不静默忽略开关。
        response = self._client(self._config()).post(
            "/api/v1/alphasift/screen",
            json={
                "market": "cn",
                "strategy": "dual_low",
                "max_results": 5,
                "engine": "external",
                "enable_model_rerank": True,
            },
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            "screening_model_rerank_unsupported", response.json()["detail"]["error"]
        )

    def test_model_rerank_requires_strict_bool_on_builtin(self) -> None:
        response = self._client(self._config()).post(
            "/api/v1/alphasift/screen",
            json={
                "market": "cn",
                "strategy": "dual_low",
                "max_results": 5,
                "engine": "builtin",
                "enable_model_rerank": "true",
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_model_rerank_requires_strict_bool_with_omitted_engine(self) -> None:
        # builtin 默认部署下省略 engine：lax 值不得收敛成付费请求。
        for lax in ("true", 1):
            with self.subTest(lax=lax):
                response = self._client(self._config()).post(
                    "/api/v1/alphasift/screen",
                    json={
                        "market": "cn",
                        "strategy": "dual_low",
                        "max_results": 5,
                        "enable_model_rerank": lax,
                    },
                )
                self.assertEqual(response.status_code, 422)
        self.mock_service.screen.assert_not_called()

    def test_model_rerank_true_with_omitted_engine_uses_resolved_builtin(self) -> None:
        # 省略 engine 的真布尔 opt-in：生效引擎为内置时放行并逐请求传递。
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        response = self._client(self._config()).post(
            "/api/v1/alphasift/screen",
            json={
                "market": "cn",
                "strategy": "dual_low",
                "max_results": 5,
                "enable_model_rerank": True,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.mock_service.screen.assert_called_once_with(
            max_results=5, strategy="dual_low", compat_allowed=True, enable_model_rerank=True
        )

    def test_builtin_strict_numbers_rejected(self) -> None:
        """max_results 的 true/字符串在 builtin 路径严格拒绝，不被 lax 转换接受。"""
        client = self._client(self._config())
        for bad_value in (True, "5", "1"):
            response = client.post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": bad_value, "engine": "builtin"},
            )
            self.assertEqual(response.status_code, 422, bad_value)
        self.mock_service.screen.assert_not_called()

    def test_external_legacy_max_results_string_coerced(self) -> None:
        """engine 省略的外部路径保留旧 lax 行为：字符串 "1" 收敛为整数 1。"""
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        client = self._client(self._config(builtin_enabled=True))
        with patch.object(
            alphasift_endpoint,
            "_service",
            side_effect=lambda _cfg: _external_service_stub(_cfg),
        ):
            response = client.post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": "1"},
            )
        self.assertEqual(response.status_code, 200)

    def test_external_legacy_bool_max_results_coerced_like_old_model(self) -> None:
        """外部路径保留旧 lax 模型行为：True 按旧契约收敛为 1（builtin 拒绝）。"""
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        client = self._client(self._config(builtin_enabled=True))
        with patch.object(
            alphasift_endpoint,
            "_service",
            side_effect=lambda _cfg: _external_service_stub(_cfg),
        ):
            response = client.post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": True},
            )
        self.assertEqual(response.status_code, 200)

    def test_omitted_engine_resolves_effective_builtin(self) -> None:
        """省略 engine = 服务端生效引擎：显式开关开启时走内置（#182）。"""
        config = self._config(builtin_enabled=True)
        self.mock_service.screen.return_value = dict(_BUILTIN_RESULT)
        client = self._client(config)
        response = client.post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "dual_low", "max_results": 3},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual("builtin", response.json()["engine"])
        self.mock_service.screen.assert_called_once_with(
            max_results=3, strategy="dual_low", compat_allowed=True, enable_model_rerank=False
        )

    def test_explicit_external_stays_external(self) -> None:
        """显式 engine=external 覆盖生效默认（已装外部包用户回退保持外部）。"""
        config = self._config(builtin_enabled=True)
        client = self._client(config)
        with patch.object(
            alphasift_endpoint,
            "_service",
            side_effect=lambda _cfg: _external_service_stub(_cfg),
        ):
            response = client.post(
                "/api/v1/alphasift/screen",
                json={
                    "market": "cn",
                    "strategy": "dual_low",
                    "max_results": 3,
                    "engine": "external",
                },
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
        self.assertEqual(
            "screening_builtin_invalid_target", response.json()["detail"]["error"]
        )

    def test_builtin_rejects_unsupported_target_on_enqueue(self) -> None:
        client = self._client(self._config())
        for body in (
            {"market": "us", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
            {"market": "cn", "strategy": "bogus", "max_results": 5, "engine": "builtin"},
        ):
            accepted = client.post("/api/v1/alphasift/screen/tasks", json=body)
            self.assertEqual(accepted.status_code, 422)
            self.assertEqual(
                "screening_builtin_invalid_target", accepted.json()["detail"]["error"]
            )
        self.mock_service.screen.assert_not_called()

    def test_builtin_cn_disabled_rejects_before_provider_or_enqueue(self) -> None:
        """部署未启用 cn：同步与入队都在 provider 工作/任务提交前 403。"""
        config = self._config()
        config.enabled_markets = ("hk",)
        client = self._client(config)
        with patch.object(
            alphasift_endpoint,
            "BuiltinScreeningService",
            side_effect=AssertionError("拒绝前不得构造服务"),
        ):
            sync_response = client.post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
            )
            enqueue_response = client.post(
                "/api/v1/alphasift/screen/tasks",
                json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
            )
        self.assertEqual(sync_response.status_code, 403)
        self.assertEqual(
            "screening_market_disabled", sync_response.json()["detail"]["error"]
        )
        self.assertEqual(enqueue_response.status_code, 403)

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

    def test_queued_structurally_malformed_result_marks_task_failed(self) -> None:
        """结果先过统一严格模型验证：损坏结果的任务 failed，不产出 succeeded 畸形。"""
        broken = {"engine": "builtin", "run_id": "abc123def456"}  # 缺绝大多数必需字段
        self.mock_service.screen.return_value = broken
        client = self._client(self._config())
        accepted = client.post(
            "/api/v1/alphasift/screen/tasks",
            json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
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
        self.assertEqual("failed", status.json()["status"], status.json())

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
            side_effect=_external_status_stub,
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

    # --- 零生成验证：已配置真实 loopback 模型，两个实际端点零出站 ---

    def test_external_compatibility_test_still_passes_shape(self) -> None:
        """外部路径返回保持旧形状（engine=external 标识，含旧字段）。"""
        config = self._config(builtin_enabled=True)
        with patch.object(
            alphasift_endpoint,
            "_service",
            side_effect=_external_service_stub,
        ):
            response = self._client(config).post(
                "/api/v1/alphasift/screen",
                json={
                    "market": "cn",
                    "strategy": "dual_low",
                    "max_results": 3,
                    "engine": "external",
                },
            )
        payload = response.json()
        self.assertEqual("external", payload["engine"])
        self.assertIn("candidates", payload)
        self.assertIn("candidate_count", payload)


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


# 冻结评估时钟：与 E2E fixture 的 f124（2026-12-18 周五 10:30）同会话，
# 会话窗口判定与运行日期解耦。
_FROZEN_SESSION = {
    "fetched_at": datetime(2026, 12, 18, 10, 31, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
}


def _frozen_clock_patch() -> Any:
    from src.services.screening import service as screening_service

    return patch.object(
        screening_service,
        "resolve_snapshot_session",
        return_value=dict(_FROZEN_SESSION),
    )


_EASTMONEY_FIXTURE_ROWS: List[Dict[str, Any]] = [
    {
        "f12": "600000",
        "f13": 1,
        "f14": "浦发银行",
        "f2": 9.0,
        "f3": 0.6,
        "f6": 300_000_000.0,
        "f8": 0.9,
        "f10": 1.1,
        "f20": 28_000_000_000.0,
        "f21": 26_000_000_000.0,
        "f23": 0.5,
        "f100": "银行",
        "f115": 6.0,
        "f124": 1797561000,
    },
    {
        "f12": "000001",
        "f13": 0,
        "f14": "平安银行",
        "f2": 12.0,
        "f3": 1.0,
        "f6": 500_000_000.0,
        "f8": 1.0,
        "f10": 1.3,
        "f20": 230_000_000_000.0,
        "f21": 220_000_000_000.0,
        "f23": 0.7,
        "f100": "银行",
        "f115": 5.0,
        "f124": 1797561000,
    },
    {"f12": "110001", "f13": 0, "f14": "可转债", "f2": 105.0, "f3": 0.1, "f6": 90_000_000.0, "f115": "-", "f23": "-", "f124": 1797561000},
    {"f12": "510300", "f13": 1, "f14": "沪深300ETF", "f2": 4.0, "f3": 0.2, "f6": 800_000_000.0, "f115": "-", "f23": "-", "f124": 1797561000},
    {"f12": "900001", "f13": 1, "f14": "沪B股", "f2": 0.5, "f3": 1.0, "f6": 60_000_000.0, "f115": 8.0, "f23": 1.0, "f124": 1797561000},
]


class BuiltinScreeningEndToEndApiTestCase(unittest.TestCase):
    """真实服务 + 东财 raw 形状 fixture 经实际 ASGI 端点的端到端验证。"""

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

    def _client(self) -> TestClient:
        app = FastAPI()
        app.include_router(alphasift_endpoint.router, prefix="/api/v1/alphasift")
        app.dependency_overrides[alphasift_endpoint.get_config_dep] = lambda: self.config
        return TestClient(app)

    def test_sync_raw_fixture_excludes_non_equity_and_persists(self) -> None:
        import litellm

        completion_sentinel = MagicMock(side_effect=AssertionError("规则模式不得发起模型生成调用"))
        with _frozen_clock_patch(), patch(
            "src.services.screening.service._fetch_snapshot_frame",
            return_value=pd.DataFrame(_EASTMONEY_FIXTURE_ROWS),
        ), patch.object(litellm, "completion", completion_sentinel):
            response = self._client().post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 10, "engine": "builtin"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual("builtin", payload["engine"])
        self.assertTrue(payload["persisted"])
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
        self.assertIn("+08:00", stored["snapshot_as_of"])
        self.assertTrue(stored["result"].get("persisted"))

    def test_queued_raw_fixture_completes_zero_outbound(self) -> None:
        import litellm

        completion_sentinel = MagicMock(side_effect=AssertionError("规则模式不得发起模型生成调用"))
        with _frozen_clock_patch(), patch(
            "src.services.screening.service._fetch_snapshot_frame",
            return_value=pd.DataFrame(_EASTMONEY_FIXTURE_ROWS),
        ), patch.object(litellm, "completion", completion_sentinel):
            client = self._client()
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
                if task is not None and task.status in (
                    QueueTaskStatus.COMPLETED,
                    QueueTaskStatus.FAILED,
                ):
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


    def test_real_service_loopback_model_zero_outbound_on_both_paths(self) -> None:
        """已配置本机 loopback 模型的真实服务：sync 与 queue 实际端点零出站。"""
        import litellm

        requests_received: List[Any] = []

        class _LoopbackHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                requests_received.append(self.path)
                body = b'{"choices":[{"message":{"content":"{}"}}]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.config.litellm_model = "loopback-test-model"
            self.config.llm_api_key = "sk-loopback"
            self.config.openai_base_url = f"http://127.0.0.1:{server.server_port}/v1"
            completion_sentinel = MagicMock(side_effect=AssertionError("litellm 不得被触达"))
            with _frozen_clock_patch(), patch(
                "src.services.screening.service._fetch_snapshot_frame",
                return_value=pd.DataFrame(_EASTMONEY_FIXTURE_ROWS),
            ), patch.object(litellm, "completion", completion_sentinel):
                client = self._client()
                sync_response = client.post(
                    "/api/v1/alphasift/screen",
                    json={"market": "cn", "strategy": "dual_low", "max_results": 10, "engine": "builtin"},
                )
                self.assertEqual(sync_response.status_code, 200, sync_response.text)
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
                    if task is not None and task.status in (
                        QueueTaskStatus.COMPLETED,
                        QueueTaskStatus.FAILED,
                    ):
                        break
                    time.sleep(0.05)
                    waited += 0.05
                status = client.get(f"/api/v1/alphasift/screen/tasks/{task_id}")
            self.assertEqual("completed", status.json()["status"], status.json())
            self.assertEqual([], requests_received, "已配置模型下规则模式零真实出站")
        finally:
            server.shutdown()
            server.server_close()


    def test_all_valuations_missing_is_disclosed_as_insufficient_data(self) -> None:
        """必需估值字段全部缺失：明确 insufficient_data 披露，不与越界空结果混淆。"""
        import litellm

        rows = [
            {"f12": "600000", "f13": 1, "f14": "缺失估值", "f2": 10.0, "f3": 0.5, "f6": 200_000_000.0, "f8": 2.0, "f10": 1.2, "f20": 20_000_000_000.0, "f23": 1.0, "f115": "-", "f124": 1797561000},
            {"f12": "000001", "f13": 0, "f14": "越界价格", "f2": 100.0, "f3": 0.5, "f6": 200_000_000.0, "f8": 2.0, "f10": 1.2, "f20": 20_000_000_000.0, "f23": 1.0, "f115": 9.0, "f124": 1797561000},
        ]
        with _frozen_clock_patch(), patch(
            "src.services.screening.service._fetch_snapshot_frame",
            return_value=pd.DataFrame(rows),
        ), patch.object(litellm, "completion", MagicMock()):
            response = self._client().post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(0, payload["candidate_count"])
        degradation = " ".join(payload["degradation"])
        self.assertIn("insufficient_data", degradation)
        self.assertNotIn("数据齐备但均不满足阈值", degradation)
        pe_step = next(
            step for step in payload["filter_waterfall"] if step["filter"] == "pe_ttm_min"
        )
        self.assertEqual(1, pe_step["removed_missing"])
        self.assertEqual(0, pe_step["removed_out_of_range"])

    def test_all_future_clocks_surface_unavailable_not_generic_error(self) -> None:
        """全部 f124 在未来：返回文档化的上游数据不可用（424），非 500 或空成功。"""
        import litellm

        rows = [
            {
                "f12": "600000",
                "f13": 1,
                "f14": "未来时钟",
                "f2": 10.0,
                "f3": 0.5,
                "f6": 200_000_000.0,
                "f20": 20_000_000_000.0,
                "f23": 1.0,
                "f115": 9.0,
                "f124": 9999999999,
            }
        ]
        with _frozen_clock_patch(), patch(
            "src.services.screening.service._fetch_snapshot_frame",
            return_value=pd.DataFrame(rows),
        ), patch.object(litellm, "completion", MagicMock()):
            response = self._client().post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 5, "engine": "builtin"},
            )
        self.assertEqual(response.status_code, 424)
        detail = response.json()["detail"]
        self.assertEqual("snapshot_clock_unqualified", detail["error"])
        self.assertIn("snapshot_clock_unavailable", detail["message"])



    def test_malformed_provider_field_never_poisons_history(self) -> None:
        """81 字符行业字段：归一化截断到契约长度，运行成功且历史读回不挂。

        对应独立复审反例：此前超长行业产生 completed 行后把 GET /runs
        打成 500，且同步 500 / 后台 failed 仍各存一行 completed。
        """
        import litellm

        rows = [
            {"f12": "600000", "f13": 1, "f14": "超长行业行", "f2": 10.0, "f3": 0.5,
             "f6": 200_000_000.0, "f8": 2.0, "f10": 1.2, "f20": 20_000_000_000.0,
             "f21": 18_000_000_000.0, "f23": 1.0, "f100": "行" * 81, "f115": 6.0,
             "f124": 1797561000},
        ]
        client = self._client()
        with _frozen_clock_patch(), patch(
            "src.services.screening.service._fetch_snapshot_frame",
            return_value=pd.DataFrame(rows),
        ), patch.object(litellm, "completion", MagicMock()):
            sync = client.post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 10, "engine": "builtin"},
            )
            self.assertEqual(200, sync.status_code, sync.text)
            payload = sync.json()
            self.assertEqual(80, len(payload["candidates"][0]["industry"]))

            queued = client.post(
                "/api/v1/alphasift/screen/tasks",
                json={"market": "cn", "strategy": "dual_low", "max_results": 10, "engine": "builtin"},
            )
            self.assertEqual(202, queued.status_code)
            task_id = queued.json()["task_id"]
            from src.services.task_queue import get_task_queue

            waited = 0.0
            while waited < 5.0:
                task = get_task_queue().get_task(task_id)
                if task is not None and task.status in (
                    QueueTaskStatus.COMPLETED,
                    QueueTaskStatus.FAILED,
                ):
                    break
                time.sleep(0.05)
                waited += 0.05
            task_status = client.get(f"/api/v1/alphasift/screen/tasks/{task_id}")

            history = client.get("/api/v1/alphasift/screen/runs")
        self.assertEqual(200, task_status.status_code)
        self.assertEqual("completed", task_status.json()["status"], task_status.json())
        self.assertEqual(200, history.status_code, history.text)
        runs = history.json()["runs"]
        self.assertEqual(2, len(runs))
        for run in runs:
            self.assertEqual("completed", run["status"])
            for candidate in run["result"]["candidates"]:
                self.assertLessEqual(len(candidate["industry"]), 80)

    def test_run_payload_distinguishes_observed_fetched_and_assessment_clocks(self) -> None:
        """运行载荷分开披露供应商观测、抓取与评估时钟，且读回保持时区。"""
        import litellm

        client = self._client()
        with _frozen_clock_patch(), patch(
            "src.services.screening.service._fetch_snapshot_frame",
            return_value=pd.DataFrame(_EASTMONEY_FIXTURE_ROWS),
        ), patch.object(litellm, "completion", MagicMock()):
            sync = client.post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 10, "engine": "builtin"},
            )
            self.assertEqual(200, sync.status_code, sync.text)
            run_id = sync.json()["run_id"]
            detail = client.get(f"/api/v1/alphasift/screen/runs/{run_id}")
        self.assertEqual(200, detail.status_code, detail.text)
        run = detail.json()
        self.assertEqual("2026-12-18T10:31:00+08:00", run["snapshot_as_of"])
        self.assertEqual("2026-12-18T10:30:00+08:00", run["snapshot_observed_at"])
        self.assertIn("+08:00", run["snapshot_as_of"])
        self.assertIn("+08:00", run["result"]["snapshot_fetched_at"])
        self.assertEqual(run["snapshot_as_of"], run["result"]["snapshot_as_of"])
        self.assertEqual("2026-12-18", run["session_date"])


if __name__ == "__main__":
    unittest.main()
