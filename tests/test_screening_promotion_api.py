# -*- coding: utf-8 -*-
"""候选晋升 API 测试：路由契约、错误码映射与逐码结果形状。

run 存储与 watchlist 写入走真实实现（临时 SQLite / 临时 .env）；队列以
契约同形替身注入（执行层由 tests/test_screening_promotion_flow.py 用
真实模型/行情 fixture 回归）。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.endpoints import alphasift as alphasift_endpoint
from src.config import Config
from src.core.config_manager import ConfigManager
from src.services.system_config_service import SystemConfigService
from tests.test_screening_promotion_service import _RecordingTaskQueue

_RUN_ID = "abc123def456"


def _run_payload(session_date: str = "2026-12-18") -> Dict[str, Any]:
    return {
        "run_id": _RUN_ID,
        "engine": "builtin",
        "strategy": "dual_low",
        "status": "completed",
        "session_date": session_date,
        "result": {
            "persisted": True,
            "session_date": session_date,
            "candidates": [
                {"rank": 1, "code": "600000", "name": "样本股份"},
                {"rank": 2, "code": "000001", "name": "平安银行"},
            ],
        },
    }


class PromotionApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        from src.storage import DatabaseManager

        DatabaseManager.reset_instance()
        self.db = DatabaseManager(
            db_url=f"sqlite:///{Path(self._tmp.name) / 'promo_api.db'}"
        )
        self.env_path = Path(self._tmp.name) / ".env"
        self.env_path.write_text("STOCK_LIST=600519\n", encoding="utf-8")
        self._seed_run(_run_payload())
        self.queue = _RecordingTaskQueue()
        # patch promotion 命名空间中的队列引用（服务按名字导入），
        # 避免端点惰性解析到真实队列并执行真实分析。
        self._queue_patcher = patch(
            "src.services.screening.promotion.get_task_queue", return_value=self.queue
        )
        self._queue_patcher.start()
        # 冻结晋升资格时钟：seed run 的 session_date 为固定值，跨日运行
        # 本套件时资格判定保持确定（不依赖真实交易日历的当天会话）。
        self._clock_patcher = patch(
            "src.services.screening.builtin_engine.effective_session_date",
            return_value="2026-12-18",
        )
        self._clock_patcher.start()
        self.app = FastAPI()
        self.app.include_router(alphasift_endpoint.router, prefix="/api/v1/alphasift")
        config = Config(screening_builtin_enabled=True)
        config.enabled_markets = ("cn",)
        self.app.dependency_overrides[alphasift_endpoint.get_config_dep] = (
            lambda: config
        )
        # 晋升端点经 get_system_config_service 取 app 共享服务：必须精确
        # override 到临时 .env 的实例，否则默认构造会落到项目根 .env。
        self.app.dependency_overrides[alphasift_endpoint.get_system_config_service] = (
            lambda: SystemConfigService(
                manager=ConfigManager(env_path=self.env_path)
            )
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self._clock_patcher.stop()
        self._queue_patcher.stop()
        from src.config import Config as _Config
        from src.storage import DatabaseManager

        DatabaseManager.reset_instance()
        _Config.reset_instance()
        self._tmp.cleanup()

    def _seed_run(self, run: Dict[str, Any]) -> None:
        from src.repositories.screening_repo import ScreeningRunRepository
        from src.storage import ScreeningRun

        ScreeningRunRepository(db_manager=self.db).save(
            ScreeningRun(
                run_id=run["run_id"],
                engine=run["engine"],
                market="cn",
                strategy=run["strategy"],
                strategy_version="1.2",
                status="completed",
                snapshot_source="eastmoney_clist",
                snapshot_as_of="2026-12-18T10:31:00+08:00",
                snapshot_observed_at="2026-12-18T10:30:00+08:00",
                snapshot_phase="intraday",
                session_date=run["session_date"],
                snapshot_count=100,
                eligible_count=90,
                after_filter_count=2,
                candidate_count=2,
                params_json="{}",
                result_json=json.dumps(run["result"], ensure_ascii=False),
            )
        )

    def _promote(self, *, run_id: str = _RUN_ID, body: Dict[str, Any]):
        return self.client.post(
            f"/api/v1/alphasift/screen/runs/{run_id}/promote", json=body
        )

    # --- 请求形状与错误码 ---

    def test_unknown_run_returns_404(self) -> None:
        response = self._promote(
            run_id="missing000001", body={"action": "watchlist", "codes": ["600000"]}
        )
        self.assertEqual(404, response.status_code)
        self.assertEqual(
            "screening_run_not_found", response.json()["detail"]["error"]
        )
        self.assertEqual([], self.queue.submitted)

    def test_expired_run_returns_410(self) -> None:
        self._seed_run(
            {**_run_payload(), "run_id": "olddue0000001", "session_date": "2026-12-10"}
        )
        response = self._promote(
            run_id="olddue0000001", body={"action": "watchlist", "codes": ["600000"]}
        )
        self.assertEqual(410, response.status_code)
        self.assertEqual(
            "screening_run_expired", response.json()["detail"]["error"]
        )

    def test_disabled_builtin_returns_403_without_side_effects(self) -> None:
        self.app.dependency_overrides[alphasift_endpoint.get_config_dep] = (
            lambda: Config(screening_builtin_enabled=False)
        )
        response = self._promote(
            body={"action": "watchlist", "codes": ["600000"]}
        )
        self.assertEqual(403, response.status_code)
        self.assertEqual(
            "screening_builtin_disabled", response.json()["detail"]["error"]
        )
        self.assertEqual([], self.queue.submitted)

    def test_request_shape_errors_return_422_without_writes(self) -> None:
        for body in (
            {"action": "watchlist", "codes": []},
            {"action": "watchlist", "codes": [str(i).zfill(6) for i in range(51)]},
            {"action": "delete", "codes": ["600000"]},
            {"action": "watchlist", "codes": [42]},
            {"codes": ["600000"]},
        ):
            response = self._promote(body=body)
            self.assertEqual(422, response.status_code, body)
        self.assertEqual([], self.queue.submitted)
        self.assertEqual(
            "600519", self.env_path.read_text(encoding="utf-8").strip().split("=")[1]
        )

    # --- watchlist 动作 ---

    def test_watchlist_promotion_adds_candidates_and_reports_variants(self) -> None:
        response = self._promote(
            body={"action": "watchlist", "codes": ["600000", "600519.SH"]}
        )
        self.assertEqual(200, response.status_code, response.text)
        payload = response.json()
        by_code = {item["code"]: item for item in payload["items"]}
        # 600000 是该 run 候选：加入；600519 不在候选列表：逐码拒绝
        # 已在自选也不构成晋升资格：资格只来自存储的 run 候选。
        self.assertEqual("added", by_code["600000"]["status"])
        self.assertEqual("rejected", by_code["600519"]["status"])
        self.assertEqual("not_in_run", by_code["600519"]["reason"])
        self.assertEqual(1, payload["added_count"])
        self.assertEqual(1, payload["rejected_count"])
        self.assertEqual(
            "STOCK_LIST=600519,600000",
            self.env_path.read_text(encoding="utf-8").strip(),
        )

    def test_watchlist_promotion_repeat_via_alias_is_duplicate(self) -> None:
        self._promote(body={"action": "watchlist", "codes": ["600000"]})
        repeat = self._promote(body={"action": "watchlist", "codes": ["600000.SH"]})
        self.assertEqual(200, repeat.status_code, repeat.text)
        item = repeat.json()["items"][0]
        self.assertEqual("600000", item["code"])
        self.assertEqual("600000.SH", item["requested_code"])
        self.assertEqual("duplicate", item["status"])
        self.assertEqual(0, repeat.json()["added_count"])
        self.assertEqual(
            "STOCK_LIST=600519,600000",
            self.env_path.read_text(encoding="utf-8").strip(),
        )

    # --- analysis 动作（提交面） ---

    def test_analysis_promotion_submits_and_reports_tasks(self) -> None:
        response = self._promote(
            body={"action": "analysis", "codes": ["600000", "000001"]}
        )
        self.assertEqual(200, response.status_code, response.text)
        payload = response.json()
        self.assertEqual(2, payload["submitted_count"])
        self.assertEqual([["600000", "000001"]], self.queue.submitted)
        task_ids = {item["task_id"] for item in payload["items"]}
        self.assertEqual(2, len(task_ids))

    def test_analysis_promotion_repeat_is_stable_after_completion(self) -> None:
        first = self._promote(body={"action": "analysis", "codes": ["600000"]})
        task_id = first.json()["items"][0]["task_id"]
        self.queue.finish(task_id)
        repeat = self._promote(body={"action": "analysis", "codes": ["600000"]})
        self.assertEqual(200, repeat.status_code, repeat.text)
        item = repeat.json()["items"][0]
        self.assertEqual("already_promoted", item["status"])
        self.assertEqual(task_id, item["existing_task_id"])
        self.assertEqual(1, len(self.queue.submitted))


if __name__ == "__main__":
    unittest.main()
