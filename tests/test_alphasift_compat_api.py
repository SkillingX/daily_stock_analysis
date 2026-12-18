# -*- coding: utf-8 -*-
"""旧 AlphaSift 兼容路径回归（#182）。

真实包缺失语义：ALPHASIFT_ENABLED=true 且 ``alphasift`` 模块确认缺失时，
省略 engine 的旧客户端请求由内置兼容引擎承接（status/strategies/screen/
任务/历史读回/热点/修复安装）；显式 engine=external 保持外部 424 回退
语义；晋升写入口保持严格显式开关门。缓存命名空间按引擎分离，旧文件只
读回退不覆写。
"""

from __future__ import annotations

import unittest
from typing import Any, Dict
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.endpoints import alphasift as alphasift_endpoint
from src.config import Config
from tests.test_alphasift_api import (
    _COMPAT_SCREEN_RESULT,
    _missing_alphasift_module_diagnostics,
)


def _missing_snapshot() -> Any:
    return ({}, False, _missing_alphasift_module_diagnostics())


def _available_snapshot() -> Any:
    return ({}, True, None)


class AlphaSiftCompatApiTestCase(unittest.TestCase):
    """旧配置 + 外部包缺失：兼容路径承接旧客户端入口。"""

    def setUp(self) -> None:
        Config.reset_instance()
        # 包缺失是兼容路径的前置事实（各测试可再覆盖探测结果）。
        self.snapshot_patcher = patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            side_effect=_missing_snapshot,
        )
        self.snapshot_patcher.start()

    def tearDown(self) -> None:
        self.snapshot_patcher.stop()
        Config.reset_instance()

    def _config(self, **overrides: Any) -> Config:
        return Config(
            alphasift_enabled=True,
            screening_builtin_enabled=False,
            enabled_markets=("cn",),
            **overrides,
        )

    def _client(self, config: Config) -> TestClient:
        app = FastAPI()
        app.include_router(alphasift_endpoint.router, prefix="/api/v1/alphasift")
        app.dependency_overrides[alphasift_endpoint.get_config_dep] = lambda: config
        return TestClient(app)

    def _patch_builtin_service(self, result: Dict[str, Any]) -> Any:
        patcher = patch.object(alphasift_endpoint, "BuiltinScreeningService")
        mock_cls = patcher.start()
        mock_cls.return_value.screen.return_value = dict(result)
        self.addCleanup(patcher.stop)
        return mock_cls

    # --- status / strategies ---

    def test_status_reports_effective_compat_engine(self) -> None:
        config = self._config()
        payload = alphasift_endpoint.alphasift_status(config=config)
        self.assertTrue(payload["enabled"])
        self.assertTrue(payload["available"])
        self.assertEqual(payload["engine"], "builtin")
        self.assertEqual(payload["engine_source"], "alphasift_builtin_compat")
        self.assertTrue(payload["builtin"]["enabled"])
        # 外部缺失诊断如实保留（不吞成静默成功）。
        self.assertEqual(payload["diagnostics"]["reason"], "missing_module")

    def test_status_external_available_keeps_external_engine(self) -> None:
        config = self._config()
        with patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            side_effect=_available_snapshot,
        ):
            payload = alphasift_endpoint.alphasift_status(config=config)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["engine"], "external")
        self.assertEqual(payload["engine_source"], "external_adapter")

    def test_status_unexpected_runtime_error_stays_unavailable(self) -> None:
        """无关 RuntimeError 不是包缺失：不进入兼容路径，保持诊断披露。"""
        config = self._config()
        with patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            return_value=({}, False, {"reason": "unexpected_exception"}),
        ):
            payload = alphasift_endpoint.alphasift_status(config=config)
        self.assertFalse(payload["available"])
        self.assertEqual(payload["engine"], "external")

    def test_strategies_list_pinned_builtin_strategies(self) -> None:
        payload = alphasift_endpoint.alphasift_strategies(
            request=MagicMock(), config=self._config()
        )
        self.assertEqual(payload["engine"], "builtin")
        self.assertEqual(payload["strategy_count"], 8)
        ids = [item["id"] for item in payload["strategies"]]
        self.assertEqual(
            ids,
            sorted(
                [
                    "balanced_alpha",
                    "capital_heat",
                    "dual_low",
                    "momentum_quality",
                    "oversold_reversal",
                    "quality_value",
                    "shrink_pullback",
                    "volume_breakout",
                ]
            ),
        )
        dual_low = next(item for item in payload["strategies"] if item["id"] == "dual_low")
        self.assertIn("双低", dual_low["name"])
        self.assertEqual(dual_low["market"], "cn")

    # --- screen 同步与入队 ---

    def test_screen_omitted_engine_runs_builtin_with_score_alias(self) -> None:
        config = self._config()
        self._patch_builtin_service(dict(_COMPAT_SCREEN_RESULT))
        response = self._client(config).post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "dual_low", "max_results": 5},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["engine"], "builtin")
        self.assertTrue(payload["enabled"])
        candidate = payload["candidates"][0]
        # score 是 final_score 的 REST 别名；严格历史形状不变。
        self.assertEqual(candidate["score"], candidate["final_score"])
        self.assertIn("run_id", payload)

    def test_screen_omitted_engine_unknown_strategy_rejected(self) -> None:
        config = self._config()
        self._patch_builtin_service(dict(_COMPAT_SCREEN_RESULT))
        response = self._client(config).post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "bogus", "max_results": 5},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            "screening_builtin_invalid_target", response.json()["detail"]["error"]
        )

    def test_screen_daily_strategy_accepted_under_compat(self) -> None:
        config = self._config()
        service_mock = self._patch_builtin_service(
            dict(_COMPAT_SCREEN_RESULT, strategy="volume_breakout", strategy_version="1.2")
        )
        response = self._client(config).post(
            "/api/v1/alphasift/screen",
            json={"market": "cn", "strategy": "volume_breakout", "max_results": 5},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["strategy"], "volume_breakout")
        service_mock.return_value.screen.assert_called_once_with(
            max_results=5, strategy="volume_breakout", compat_allowed=True
        )

    def test_queued_compat_task_pins_builtin_engine_and_projects_score(self) -> None:
        import time

        config = self._config()
        service_mock = self._patch_builtin_service(dict(_COMPAT_SCREEN_RESULT))
        task_queue = alphasift_endpoint.get_task_queue()
        task_id = ""
        try:
            accepted_response = self._client(config).post(
                "/api/v1/alphasift/screen/tasks",
                json={"market": "cn", "strategy": "dual_low", "max_results": 3},
            )
            self.assertEqual(accepted_response.status_code, 202)
            accepted = accepted_response.json()
            self.assertEqual(accepted["engine"], "builtin")
            task_id = accepted["task_id"]
            body: Dict[str, Any] = {}
            for _ in range(120):
                status = self._client(config).get(f"/api/v1/alphasift/screen/tasks/{task_id}")
                body = status.json()
                if body["status"] in ("completed", "failed"):
                    break
                time.sleep(0.02)
            self.assertEqual(body["status"], "completed")
            self.assertEqual(body["engine"], "builtin")
            # 任务结果面向旧客户端投影 score 别名（存储仍为严格形状）。
            self.assertEqual(
                body["result"]["candidates"][0]["score"],
                body["result"]["candidates"][0]["final_score"],
            )
            service_mock.return_value.screen.assert_called_once_with(
                max_results=3, strategy="dual_low", compat_allowed=True
            )
        finally:
            task_queue._tasks.pop(task_id, None)

    # --- 历史读回与晋升门 ---

    def test_run_readback_allowed_under_compat_without_flag(self) -> None:
        config = self._config()
        stored = dict(_COMPAT_SCREEN_RESULT)
        stored.update(
            {
                "status": "completed",
                "created_at": "2026-12-18T10:31:00",
                "params": {"requested_max_results": 5},
                "result": dict(_COMPAT_SCREEN_RESULT),
            }
        )
        service_mock = self._patch_builtin_service(dict(_COMPAT_SCREEN_RESULT))
        service_mock.return_value.get_run.return_value = dict(stored)
        response = self._client(config).get("/api/v1/alphasift/screen/runs/compat123456")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["strategy"], "dual_low")

    def test_promote_under_compat_stays_gated(self) -> None:
        """晋升写入口保持严格显式开关门：兼容回退不自动开放写操作。"""
        config = self._config()
        response = self._client(config).post(
            "/api/v1/alphasift/screen/runs/compat123456/promote",
            json={"action": "watchlist", "codes": ["600001"]},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            "screening_builtin_disabled", response.json()["detail"]["error"]
        )

    # --- 修复安装 ---

    def test_install_compat_returns_response_without_installer(self) -> None:
        config = self._config()
        with (
            patch(
                "src.services.alphasift_service._ensure_alphasift_install_access"
            ) as access_mock,
            patch("src.services.alphasift_service._install_alphasift") as install_mock,
            patch("src.services.alphasift_service.subprocess.run") as run_mock,
        ):
            payload = alphasift_endpoint.alphasift_install(
                request=MagicMock(), config=config
            )
        self.assertEqual(payload["installed"], True)
        self.assertEqual(payload["already_installed"], True)
        self.assertIn("install_spec_is_default", payload)
        access_mock.assert_called_once()
        install_mock.assert_not_called()
        run_mock.assert_not_called()

    def test_install_unauthenticated_rejected_before_compat(self) -> None:
        """鉴权门先于兼容响应：无有效会话的修复安装保持 403。"""
        from fastapi import HTTPException

        config = self._config()
        with patch(
            "src.services.alphasift_service._ensure_alphasift_install_access",
            side_effect=HTTPException(
                status_code=403,
                detail={"error": "alphasift_install_access_denied", "message": "denied"},
            ),
        ):
            with self.assertRaises(HTTPException) as caught:
                alphasift_endpoint.alphasift_install(
                    request=MagicMock(), config=config
                )
        self.assertEqual(caught.exception.status_code, 403)

    def test_install_external_available_keeps_installer(self) -> None:
        """外部适配层可用（回退默认外部）：修复安装仍走既有安装器。"""
        config = self._config()
        with (
            patch(
                "src.services.alphasift_service._get_alphasift_status_snapshot",
                side_effect=_available_snapshot,
            ),
            patch(
                "src.services.alphasift_service._ensure_alphasift_install_access"
            ),
            patch(
                "src.services.alphasift_service._install_alphasift",
                return_value={"installed": True, "already_installed": False},
            ) as install_mock,
        ):
            payload = alphasift_endpoint.alphasift_install(
                request=MagicMock(), config=config
            )
        self.assertEqual(payload["already_installed"], False)
        install_mock.assert_called_once()

    # --- 真实服务路径（隔离 SQLite + 冻结时钟 + 合成帧） ---

    def test_real_service_screen_executes_under_compat_config(self) -> None:
        """真实 BuiltinScreeningService：旧配置（flag 关）+ 兼容放行成功运行。

        之前复现过的服务层 403（screen 只查显式开关）在此回归下不可再现：
        compat_allowed=True 时服务执行、持久化并经历史读回一致。
        """
        import tempfile
        from datetime import datetime
        from pathlib import Path
        from zoneinfo import ZoneInfo

        import pandas as pd

        from src.storage import DatabaseManager
        from src.services.screening import service as screening_service
        from tests.test_builtin_screening_daily import _snapshot_frame

        DatabaseManager.reset_instance()
        with tempfile.TemporaryDirectory() as tmpdir:
            db = DatabaseManager(
                f"sqlite:///{Path(tmpdir) / 'compat_screening.db'}"
            )
            try:
                config = self._config()
                # 冻结时钟取周六上午：快照观测（周五 15:00）不晚于评估时钟，
                # 会话窗口归属上一已完成会话（周五 2026-12-18）。
                frozen_session = {
                    "fetched_at": datetime(
                        2026, 12, 19, 10, 31, tzinfo=ZoneInfo("Asia/Shanghai")
                    )
                }
                service = screening_service.BuiltinScreeningService(
                    config, db_manager=db
                )
                with (
                    patch.object(
                        screening_service,
                        "resolve_snapshot_session",
                        return_value=dict(frozen_session),
                    ),
                    patch.object(
                        screening_service,
                        "_fetch_snapshot_frame",
                        return_value=_snapshot_frame(daily_mode=False),
                    ),
                ):
                    # 显式开关关闭：不传 compat_allowed 保持 403 语义。
                    from src.services.screening.service import (
                        ScreeningDisabledError,
                    )

                    with self.assertRaises(ScreeningDisabledError):
                        service.screen(max_results=5, strategy="dual_low")
                    # 兼容放行：真实执行并持久化。
                    result = service.screen(
                        max_results=5, strategy="dual_low", compat_allowed=True
                    )
                self.assertEqual("builtin", result["engine"])
                self.assertTrue(result["persisted"])
                stored = screening_service.BuiltinScreeningService(
                    config, db_manager=db
                ).get_run(result["run_id"])
                self.assertIsNotNone(stored)
                self.assertEqual(
                    [item["code"] for item in result["candidates"]],
                    [item["code"] for item in stored["result"]["candidates"]],
                )
            finally:
                DatabaseManager.reset_instance()


if __name__ == "__main__":
    unittest.main()
