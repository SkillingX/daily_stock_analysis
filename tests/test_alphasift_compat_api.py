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
from src.services import alphasift_service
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
            max_results=5,
            strategy="volume_breakout",
            compat_allowed=True,
            enable_model_rerank=False,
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
                max_results=3,
                strategy="dual_low",
                compat_allowed=True,
                enable_model_rerank=False,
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


class BuiltinExecutionGateTestCase(unittest.TestCase):
    """执行门与历史读回宽门分离（#182 review 修复）。

    legacy-only（仅 ``ALPHASIFT_ENABLED``）且外部已装（installed）或异常
    （broken）时，status 如实报告内置不可用；显式 ``engine=builtin`` 的同步
    与排队请求 403 且零副作用（无运行创建、无任务入队）。显式 flag 与兼容
    生效路径、历史读回宽门、omitted/explicit external 行为保持既有语义。
    """

    # (标签, 外部快照工厂)：installed = 适配层可用；broken = 无关运行时异常。
    _SCENARIOS = (
        ("installed", _available_snapshot),
        (
            "broken",
            lambda: ({}, False, {"reason": "unexpected_exception"}),
        ),
    )

    def setUp(self) -> None:
        Config.reset_instance()

    def tearDown(self) -> None:
        Config.reset_instance()

    def _config(self, **overrides: Any) -> Config:
        defaults = dict(
            alphasift_enabled=True,
            screening_builtin_enabled=False,
            enabled_markets=("cn",),
        )
        defaults.update(overrides)
        return Config(**defaults)

    def _client(self, config: Config) -> TestClient:
        app = FastAPI()
        app.include_router(alphasift_endpoint.router, prefix="/api/v1/alphasift")
        app.dependency_overrides[alphasift_endpoint.get_config_dep] = lambda: config
        return TestClient(app)

    def _patch_builtin_service(self) -> MagicMock:
        patcher = patch.object(alphasift_endpoint, "BuiltinScreeningService")
        mock_cls = patcher.start()
        self.addCleanup(patcher.stop)
        return mock_cls

    def _post_builtin(self, config: Config, *, task: bool) -> Any:
        path = (
            "/api/v1/alphasift/screen/tasks"
            if task
            else "/api/v1/alphasift/screen"
        )
        return self._client(config).post(
            path,
            json={
                "market": "cn",
                "strategy": "dual_low",
                "max_results": 5,
                "engine": "builtin",
            },
        )

    def test_explicit_builtin_gate_sync_and_queue_zero_side_effects(self) -> None:
        """installed/broken × sync/task：403 且不构造服务、不入队。"""
        for label, snapshot in self._SCENARIOS:
            for task in (False, True):
                with self.subTest(scenario=label, entrypoint="task" if task else "sync"):
                    Config.reset_instance()
                    config = self._config()
                    service_mock = self._patch_builtin_service()
                    queue = alphasift_endpoint.get_task_queue()
                    with (
                        patch(
                            "src.services.alphasift_service._get_alphasift_status_snapshot",
                            side_effect=snapshot,
                        ),
                        patch.object(queue, "submit_background_task") as submit_mock,
                    ):
                        response = self._post_builtin(config, task=task)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(
                        "screening_builtin_disabled",
                        response.json()["detail"]["error"],
                    )
                    submit_mock.assert_not_called()
                    service_mock.assert_not_called()

    def test_admitted_forms_keep_execution(self) -> None:
        """显式 flag 与兼容生效两种放行形态照常执行并落账。"""
        for label, overrides, snapshot in (
            ("explicit_flag", {"screening_builtin_enabled": True}, _available_snapshot),
            ("expected_missing", {}, _missing_snapshot),
        ):
            with self.subTest(scenario=label):
                Config.reset_instance()
                config = self._config(**overrides)
                service_mock = self._patch_builtin_service()
                service_mock.return_value.screen.return_value = dict(
                    _COMPAT_SCREEN_RESULT
                )
                with patch(
                    "src.services.alphasift_service._get_alphasift_status_snapshot",
                    side_effect=snapshot,
                ):
                    response = self._post_builtin(config, task=False)
                self.assertEqual(response.status_code, 200)
                service_mock.return_value.screen.assert_called_once_with(
                    max_results=5,
                    strategy="dual_low",
                    compat_allowed=True,
                    enable_model_rerank=False,
                )

    def test_omitted_and_explicit_external_keep_strict_unavailable(self) -> None:
        """broken 外部下 omitted 与 explicit external 都保持既有 424 诊断。"""
        Config.reset_instance()
        config = self._config()
        with patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            side_effect=self._SCENARIOS[1][1],
        ):
            omitted = self._client(config).post(
                "/api/v1/alphasift/screen",
                json={"market": "cn", "strategy": "dual_low", "max_results": 5},
            )
            explicit = self._client(config).post(
                "/api/v1/alphasift/screen",
                json={
                    "market": "cn",
                    "strategy": "dual_low",
                    "max_results": 5,
                    "engine": "external",
                },
            )
        self.assertEqual(omitted.status_code, 424)
        self.assertEqual(explicit.status_code, 424)
        self.assertEqual("alphasift_unavailable", explicit.json()["detail"]["error"])

    def test_history_readback_wide_gate_after_engine_switch(self) -> None:
        """installed 形态下既有内置历史仍可读：任一 flag 宽门只授权读回。"""
        stored = {
            "run_id": "compat123456",
            "engine": "builtin",
            "market": "cn",
            "strategy": "dual_low",
            "strategy_version": "1.0",
            "status": "completed",
            "snapshot_source": "eastmoney_clist",
            "snapshot_as_of": "2026-12-18T15:00:00+08:00",
            "snapshot_observed_at": "",
            "snapshot_phase": "closed",
            "session_date": "2026-12-18",
            "snapshot_count": 10,
            "eligible_count": 5,
            "after_filter_count": 3,
            "candidate_count": 1,
            "created_at": "2026-12-18T15:01:00",
            "params": {},
            "result": dict(_COMPAT_SCREEN_RESULT),
        }
        Config.reset_instance()
        config = self._config()
        service_mock = self._patch_builtin_service()
        service_mock.return_value.list_runs.return_value = [dict(stored)]
        service_mock.return_value.get_run.return_value = dict(stored)
        with patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            side_effect=_available_snapshot,
        ):
            listed = self._client(config).get("/api/v1/alphasift/screen/runs")
            detail = self._client(config).get(
                "/api/v1/alphasift/screen/runs/compat123456"
            )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(detail.status_code, 200)


class CompatHotspotRefreshFallbackTestCase(unittest.TestCase):
    """兼容热点刷新失败的缓存回退（#182 review 修复）。

    与外部路径同一回退语义：刷新失败读取内置命名空间（未命中只读回退旧
    外部缓存），附实时失败诊断与 stale/source 披露返回缓存；不写入任何
    缓存文件（两个文件保持原位）。无缓存时连接类失败按 unavailable 空载荷
    语义返回。
    """

    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        Config.reset_instance()
        self._tmpdir = tempfile.TemporaryDirectory()
        self._data_dir = Path(self._tmpdir.name) / "alphasift"
        self._data_dir_patcher = patch.dict(
            "os.environ", {"ALPHASIFT_DATA_DIR": str(self._data_dir)}
        )
        self._data_dir_patcher.start()
        # 兼容生效：旧配置 + 外部确认缺失。
        self._snapshot_patcher = patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            side_effect=_missing_snapshot,
        )
        self._snapshot_patcher.start()
        self._builtin_cache = self._data_dir / "hotspots-builtin.json"
        self._legacy_cache = self._data_dir / "hotspots.json"

    def tearDown(self) -> None:
        self._snapshot_patcher.stop()
        self._data_dir_patcher.stop()
        self._tmpdir.cleanup()
        Config.reset_instance()

    def _config(self) -> Config:
        return Config(
            alphasift_enabled=True,
            screening_builtin_enabled=False,
            enabled_markets=("cn",),
        )

    @staticmethod
    def _cache_document(rows: int = 3) -> Dict[str, Any]:
        return {
            "schema_version": 2,
            "cached_at": "2026-12-18T09:00:00Z",
            "metadata": {"provider": "akshare", "schema_version": 2},
            "hotspots": [
                {
                    "topic": f"题材{index}",
                    "name": f"题材{index}",
                    "source": "dsa_eastmoney_board_change",
                    "rank": index + 1,
                    "change_pct": 3.0,
                    "heat_score": 70.0,
                }
                for index in range(rows)
            ],
            "payload": {
                "provider": "akshare",
                "hotspots": [
                    {
                        "topic": f"题材{index}",
                        "name": f"题材{index}",
                        "rank": index + 1,
                        "heat_score": 70.0,
                    }
                    for index in range(rows)
                ],
            },
        }

    def _write_cache(self, path, rows: int = 3) -> None:
        import json

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self._cache_document(rows), ensure_ascii=False),
            encoding="utf-8",
        )

    def _service(self) -> Any:
        from src.services.alphasift_service import AlphaSiftService

        return AlphaSiftService(self._config())

    def _failing_provider(self) -> Any:
        import requests

        return patch.object(
            alphasift_service.DsaEastMoneyHotspotProvider,
            "hotspot_rows",
            side_effect=requests.exceptions.ConnectionError("boom"),
        )

    def test_refresh_builtin_cache_fallback_on_connection_failure(self) -> None:
        self._write_cache(self._builtin_cache)
        with self._failing_provider():
            payload = self._service().hotspots(
                provider="akshare", top=12, refresh=True
            )
        self.assertTrue(payload["cache_used"])
        self.assertTrue(payload["fallback_used"])
        self.assertTrue(
            any("live refresh failed" in err for err in payload["source_errors"])
        )
        self.assertEqual(payload["hotspot_count"], 3)

    def test_refresh_falls_back_to_legacy_cache_readonly(self) -> None:
        """builtin 未命中时只读回退旧缓存：内容承接且旧文件保持原位。"""
        import json

        self._write_cache(self._legacy_cache)
        legacy_before = self._legacy_cache.read_text(encoding="utf-8")
        self.assertFalse(self._builtin_cache.exists())
        with self._failing_provider():
            payload = self._service().hotspots(
                provider="akshare", top=12, refresh=True
            )
        self.assertTrue(payload["cache_used"])
        self.assertTrue(payload["fallback_used"])
        self.assertEqual(payload["hotspot_count"], 3)
        # 只读回退：不写 builtin 命名空间，不迁移/覆写旧文件。
        self.assertFalse(self._builtin_cache.exists())
        self.assertEqual(
            self._legacy_cache.read_text(encoding="utf-8"), legacy_before
        )
        json.loads(legacy_before)

    def test_refresh_without_cache_returns_unavailable_payload(self) -> None:
        self.assertFalse(self._builtin_cache.exists())
        self.assertFalse(self._legacy_cache.exists())
        with self._failing_provider():
            payload = self._service().hotspots(
                provider="akshare", top=12, refresh=True
            )
        self.assertEqual(payload["hotspots"], [])
        self.assertFalse(payload["cache_used"])
        self.assertTrue(
            any(
                err == "eastmoney_hotspot_unavailable"
                for err in payload["source_errors"]
            )
        )
        # 失败不落任何缓存文件。
        self.assertFalse(self._builtin_cache.exists())
        self.assertFalse(self._legacy_cache.exists())

    def test_stale_builtin_cache_reads_after_ttl_with_disclosure(self) -> None:
        """过期缓存读回保留 stale 披露，来源诊断不伪装成新鲜实时。"""
        import json
        from datetime import datetime, timedelta, timezone

        document = self._cache_document()
        stale_at = (
            datetime.now(timezone.utc) - timedelta(hours=48)
        ).isoformat(timespec="seconds").replace("+00:00", "Z")
        document["cached_at"] = stale_at
        document["payload"]["cached_at"] = stale_at
        self._builtin_cache.parent.mkdir(parents=True, exist_ok=True)
        self._builtin_cache.write_text(
            json.dumps(document, ensure_ascii=False), encoding="utf-8"
        )
        with self._failing_provider():
            payload = self._service().hotspots(
                provider="akshare", top=12, refresh=True
            )
        self.assertTrue(payload["cache_used"])
        self.assertTrue(payload["fallback_used"])
        self.assertTrue(
            any("live refresh failed" in err for err in payload["source_errors"])
        )
        self.assertTrue(payload.get("stale") or payload.get("cached_at"))

    def test_prefetch_keeps_list_request_engine_when_status_flips(self) -> None:
        """详情预取沿用列表入口已判定的生效引擎（#194）。

        列表解析时外部确认缺失（builtin 生效），预取期间状态翻转为可用：
        一次列表请求恰好一次外部探测；详情不得改走外部引擎、不得写入旧
        外部命名空间——内置榜单不混外部详情。
        """
        probes = {"count": 0}

        def _flipping_snapshot() -> Any:
            probes["count"] += 1
            return _missing_snapshot() if probes["count"] == 1 else _available_snapshot()

        rows = [
            {
                "topic": "Moly",
                "name": "Moly",
                "source": "dsa_eastmoney_board_change",
                "rank": 1,
                "change_pct": 10.0,
                "heat_score": 96.0,
            }
        ]
        builtin_detail = {
            "topic": "Moly",
            "summary": "Builtin detail",
            "route": [
                {"title": "Catalyst", "description": "Substantive event", "source": "checked_news"}
            ],
            "stocks": [],
            "stock_count": 0,
        }
        external_detail = MagicMock()
        hotspot_module = MagicMock()
        hotspot_module.get_hotspot_detail = external_detail
        with (
            patch(
                "src.services.alphasift_service._get_alphasift_status_snapshot",
                side_effect=_flipping_snapshot,
            ),
            patch(
                "src.services.alphasift_service._import_alphasift_hotspot",
                return_value=hotspot_module,
            ) as import_mock,
            patch.object(
                alphasift_service.DsaEastMoneyHotspotProvider,
                "hotspot_rows",
                return_value=rows,
            ),
            patch.object(
                alphasift_service.DsaEastMoneyHotspotProvider,
                "hotspot_detail",
                return_value=builtin_detail,
            ),
        ):
            payload = self._service().hotspots(
                provider="akshare", top=1, refresh=True, include_details=True
            )
        # 单次探测；内置生效不导入外部热点模块，外部 detail 零调用。
        self.assertEqual(probes["count"], 1)
        import_mock.assert_not_called()
        external_detail.assert_not_called()
        self.assertEqual(payload["details"]["Moly"]["summary"], "Builtin detail")
        # 详情写入内置命名空间；旧外部命名空间不产生任何文件。
        detail_files = list((self._data_dir / "hotspot_details_builtin").glob("*.json"))
        self.assertTrue(detail_files)
        self.assertFalse((self._data_dir / "hotspot_details").exists())


class StrategiesEngineQueryTestCase(unittest.TestCase):
    """/strategies 可选 engine 查询（#182 review 修复）。

    省略 engine 保持生效默认；显式 engine=builtin 要求内置执行门；显式
    engine=external 保持严格外部语义。双 flag 启用 + 已装外部时省略与
    builtin 返回 pinned 清单，external 返回真实外部目录（与内置 ID 相异）。
    """

    def setUp(self) -> None:
        Config.reset_instance()

    def tearDown(self) -> None:
        Config.reset_instance()

    def _config(self, **overrides: Any) -> Config:
        defaults = dict(
            alphasift_enabled=True,
            screening_builtin_enabled=True,
            enabled_markets=("cn",),
        )
        defaults.update(overrides)
        return Config(**defaults)

    def test_both_flags_omitted_returns_builtin_default(self) -> None:
        with patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            side_effect=_available_snapshot,
        ):
            payload = alphasift_endpoint.alphasift_strategies(
                request=MagicMock(), config=self._config()
            )
        self.assertEqual(payload["engine"], "builtin")
        ids = {item["id"] for item in payload["strategies"]}
        self.assertIn("dual_low", ids)
        self.assertNotIn("custom_market_2026", ids)

    def test_both_flags_explicit_external_returns_real_catalog(self) -> None:
        """双 flag + 已装外部：engine=external 返回真实外部目录（相异 ID）。"""
        external_catalog = [
            {
                "id": "custom_market_2026",
                "name": "自定义市场策略",
                "title": "自定义市场策略",
                "description": "外部适配层目录",
                "category": "自定义",
                "tag": "自定义",
                "tags": ["自定义"],
                "market_scope": ["cn"],
                "market": "cn",
            }
        ]
        with (
            patch(
                "src.services.alphasift_service._get_alphasift_status_snapshot",
                side_effect=_available_snapshot,
            ),
            patch(
                "src.services.alphasift_service._list_strategies",
                return_value=external_catalog,
            ),
        ):
            payload = alphasift_endpoint.alphasift_strategies(
                request=MagicMock(),
                config=self._config(),
                engine="external",
            )
        self.assertEqual(payload["strategy_count"], 1)
        self.assertEqual(payload["strategies"][0]["id"], "custom_market_2026")

    def test_explicit_builtin_returns_pinned_catalog(self) -> None:
        with patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            side_effect=_available_snapshot,
        ):
            payload = alphasift_endpoint.alphasift_strategies(
                request=MagicMock(),
                config=self._config(),
                engine="builtin",
            )
        self.assertEqual(payload["engine"], "builtin")
        ids = {item["id"] for item in payload["strategies"]}
        self.assertIn("dual_low", ids)
        self.assertNotIn("custom_market_2026", ids)

    def test_explicit_builtin_requires_builtin_gate(self) -> None:
        """全关部署显式 engine=builtin：403，不泄露 pinned 清单。"""
        from fastapi import HTTPException

        config = self._config(alphasift_enabled=False, screening_builtin_enabled=False)
        with self.assertRaises(HTTPException) as caught:
            alphasift_endpoint.alphasift_strategies(
                request=MagicMock(), config=config, engine="builtin"
            )
        self.assertEqual(caught.exception.status_code, 403)

    def test_explicit_external_stays_strict_when_unavailable(self) -> None:
        """外部缺失（legacy-only）：显式 engine=external 保持 424 外部诊断。"""
        from fastapi import HTTPException

        config = self._config(alphasift_enabled=True, screening_builtin_enabled=False)
        with patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot",
            side_effect=_missing_snapshot,
        ):
            with self.assertRaises(HTTPException) as caught:
                alphasift_endpoint.alphasift_strategies(
                    request=MagicMock(), config=config, engine="external"
                )
        self.assertEqual(caught.exception.status_code, 424)

    def test_omitted_engine_reuses_single_probe_on_unexpected_failure(self) -> None:
        """同请求共享一次探测：首探异常、二探健康不得把外部目录放行为 200。

        判定按首探结论走 external 后，可用性门复用同一份快照，不得二次
        探测并以健康结论翻转判定；失败诊断保持既有 424 外部语义。
        """
        from fastapi import HTTPException

        config = self._config(alphasift_enabled=True, screening_builtin_enabled=False)
        unexpected_failure = (
            {},
            False,
            {
                "reason": "runtime_error",
                "stage": "status_probe",
                "error_type": "RuntimeError",
            },
        )
        probe = MagicMock(side_effect=[unexpected_failure, ({}, True, None)])
        with patch(
            "src.services.alphasift_service._get_alphasift_status_snapshot", probe
        ):
            with self.assertRaises(HTTPException) as caught:
                alphasift_endpoint.alphasift_strategies(
                    request=MagicMock(), config=config
                )
        self.assertEqual(caught.exception.status_code, 424)
        self.assertEqual(probe.call_count, 1)


if __name__ == "__main__":
    unittest.main()
