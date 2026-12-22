# -*- coding: utf-8 -*-
"""Tests for schedule API endpoints."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from api.app import create_app


def _make_client():
    temp_dir = tempfile.TemporaryDirectory()
    return temp_dir, TestClient(create_app(static_dir=Path(temp_dir.name)))


class ScheduleStatusEndpointTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp_dir, cls.client = _make_client()

    @classmethod
    def tearDownClass(cls):
        cls._temp_dir.cleanup()

    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    def test_get_schedule_status_returns_200(self, MockRepo):
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo
        mock_repo.get_recent.return_value = []

        resp = self.client.get("/api/v1/schedule/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("recent_logs", body)
        self.assertIn("next_runs", body)
        self.assertIn("health", body)

    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    def test_get_schedule_status_with_logs(self, MockRepo):
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo
        mock_entry = MagicMock()
        mock_entry.to_dict.return_value = {
            "id": 1,
            "task_name": "watchlist_analysis",
            "status": "success",
        }
        mock_repo.get_recent.return_value = [mock_entry]

        resp = self.client.get("/api/v1/schedule/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(len(body["recent_logs"]), 1)
        self.assertEqual(body["recent_logs"][0]["task_name"], "watchlist_analysis")


class ScheduleTriggerEndpointTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp_dir, cls.client = _make_client()

    @classmethod
    def tearDownClass(cls):
        cls._temp_dir.cleanup()

    @patch("src.core.scheduled_task_lock.acquire_task_lock")
    @patch("src.core.scheduled_task_lock.release_task_lock")
    @patch("api.v1.endpoints.schedule.get_task_queue")
    def test_trigger_watchlist_returns_202_with_task_id(
        self, mock_get_queue, mock_release, mock_acquire
    ):
        mock_acquire.return_value = MagicMock()
        mock_task = MagicMock()
        mock_task.task_id = "abc123"
        mock_task.trace_id = "abc123"
        mock_get_queue.return_value.submit_background_task.return_value = mock_task

        resp = self.client.post(
            "/api/v1/schedule/trigger",
            json={"task": "watchlist"},
        )
        self.assertEqual(resp.status_code, 202)
        body = resp.json()
        self.assertEqual(body["task"], "watchlist")
        self.assertEqual(body["task_id"], "abc123")
        self.assertEqual(body["status"], "accepted")
        mock_get_queue.return_value.submit_background_task.assert_called_once()
        # The lock stays held by the background task; released on submit failure only.
        mock_release.assert_not_called()

    @patch("src.core.market_review_lock.try_acquire_market_review_lock")
    @patch("src.core.market_review_lock.release_market_review_lock")
    @patch("api.v1.endpoints.schedule.get_task_queue")
    def test_trigger_market_review_returns_202(
        self, mock_get_queue, mock_release, mock_acquire
    ):
        mock_acquire.return_value = MagicMock()
        mock_task = MagicMock()
        mock_task.task_id = "def456"
        mock_task.trace_id = "def456"
        mock_get_queue.return_value.submit_background_task.return_value = mock_task

        resp = self.client.post(
            "/api/v1/schedule/trigger",
            json={"task": "market_review"},
        )
        self.assertEqual(resp.status_code, 202)
        body = resp.json()
        self.assertEqual(body["task"], "market_review")
        self.assertEqual(body["task_id"], "def456")
        mock_release.assert_not_called()

    @patch("src.core.scheduled_task_lock.acquire_task_lock")
    @patch("src.core.scheduled_task_lock.release_task_lock")
    @patch("api.v1.endpoints.schedule.get_task_queue")
    def test_trigger_submit_failure_releases_lock(
        self, mock_get_queue, mock_release, mock_acquire
    ):
        mock_acquire.return_value = MagicMock()
        mock_get_queue.return_value.submit_background_task.side_effect = RuntimeError(
            "queue full"
        )

        client = TestClient(
            self.client.app, raise_server_exceptions=False
        )
        resp = client.post(
            "/api/v1/schedule/trigger",
            json={"task": "watchlist"},
        )
        self.assertEqual(resp.status_code, 500)
        mock_release.assert_called_once()

    def test_trigger_invalid_task(self):
        resp = self.client.post(
            "/api/v1/schedule/trigger",
            json={"task": "invalid_task"},
        )
        self.assertEqual(resp.status_code, 400)

    @patch("src.core.scheduled_task_lock.acquire_task_lock")
    def test_trigger_duplicate_task(self, mock_acquire):
        mock_acquire.return_value = None
        resp = self.client.post(
            "/api/v1/schedule/trigger",
            json={"task": "watchlist"},
        )
        self.assertEqual(resp.status_code, 409)

    @patch("src.core.market_review_lock.try_acquire_market_review_lock")
    def test_trigger_duplicate_market_review(self, mock_acquire):
        mock_acquire.return_value = None
        resp = self.client.post(
            "/api/v1/schedule/trigger",
            json={"task": "market_review"},
        )
        self.assertEqual(resp.status_code, 409)

    @patch("api.v1.endpoints.schedule._run_watchlist_task")
    @patch("api.v1.endpoints.schedule.get_db")
    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    @patch("src.core.scheduled_task_lock.release_task_lock")
    def test_watchlist_background_wrapper_writes_task_log(
        self, mock_release, MockRepo, mock_get_db, mock_run
    ):
        from api.v1.endpoints.schedule import _run_watchlist_background

        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo
        # 持久化复核命中：首个 (code, query_id) 精确查询返回已落库记录。
        mock_db = MagicMock()
        mock_get_db.return_value = mock_db
        mock_db.search_analysis_history.return_value = [MagicMock()]
        run_result = ("q1", [("600002", "q1"), ("600519", "q2")])
        mock_run.return_value = run_result

        result = _run_watchlist_background(MagicMock(), MagicMock())

        statuses = [c.kwargs["status"] for c in mock_repo.save.call_args_list]
        self.assertEqual(statuses, ["running", "success"])
        mock_run.assert_called_once()
        mock_release.assert_called_once()
        # 队列拿到 run_full_analysis 既有的非空结果元组（真实逐股引用）。
        self.assertEqual(result, run_result)

    @patch("api.v1.endpoints.schedule._run_watchlist_task")
    @patch("api.v1.endpoints.schedule.get_db")
    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    @patch("src.core.scheduled_task_lock.release_task_lock")
    def test_watchlist_background_wrapper_fails_when_refs_not_persisted(
        self, mock_release, MockRepo, mock_get_db, mock_run
    ):
        """refs 非空但 history 写入丢失（精确查询无记录）时，终态保持 failed。"""
        from api.v1.endpoints.schedule import _run_watchlist_background

        mock_run.return_value = ("q1", [("600002", "q1")])
        mock_db = MagicMock()
        mock_get_db.return_value = mock_db
        mock_db.search_analysis_history.return_value = []
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo

        with self.assertRaises(RuntimeError):
            _run_watchlist_background(MagicMock(), MagicMock())

        statuses = [c.kwargs["status"] for c in mock_repo.save.call_args_list]
        self.assertEqual(statuses, ["running", "failed"])
        detail = mock_repo.save.call_args_list[-1].kwargs["detail"]
        self.assertIn("未持久化", detail["error"])
        mock_release.assert_called_once()

    @patch("api.v1.endpoints.schedule._run_watchlist_task")
    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    @patch("src.core.scheduled_task_lock.release_task_lock")
    def test_watchlist_background_wrapper_logs_failure(
        self, mock_release, MockRepo, mock_run
    ):
        from api.v1.endpoints.schedule import _run_watchlist_background

        mock_run.side_effect = RuntimeError("boom")
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo

        with self.assertRaises(RuntimeError):
            _run_watchlist_background(MagicMock(), MagicMock())

        statuses = [c.kwargs["status"] for c in mock_repo.save.call_args_list]
        self.assertEqual(statuses, ["running", "failed"])
        mock_release.assert_called_once()

    @patch("api.v1.endpoints.schedule._run_watchlist_task")
    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    @patch("src.core.scheduled_task_lock.release_task_lock")
    def test_watchlist_background_wrapper_fails_without_result(
        self, mock_release, MockRepo, mock_run
    ):
        """run_full_analysis 返回 None（跳过/整体失败）时，任务日志与队列一致记失败。"""
        from api.v1.endpoints.schedule import _run_watchlist_background

        mock_run.return_value = None
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo

        with self.assertRaises(RuntimeError):
            _run_watchlist_background(MagicMock(), MagicMock())

        statuses = [c.kwargs["status"] for c in mock_repo.save.call_args_list]
        self.assertEqual(statuses, ["running", "failed"])
        detail = mock_repo.save.call_args_list[-1].kwargs["detail"]
        self.assertIn("run_full_analysis", detail["error"])
        mock_release.assert_called_once()

    @patch("api.v1.endpoints.schedule._run_watchlist_task")
    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    @patch("src.core.scheduled_task_lock.release_task_lock")
    def test_watchlist_background_wrapper_fails_without_reports(
        self, mock_release, MockRepo, mock_run
    ):
        """run_full_analysis 只返回空逐股引用（无实际报告）时同样记失败。"""
        from api.v1.endpoints.schedule import _run_watchlist_background

        mock_run.return_value = ("q1", [])
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo

        with self.assertRaises(RuntimeError):
            _run_watchlist_background(MagicMock(), MagicMock())

        statuses = [c.kwargs["status"] for c in mock_repo.save.call_args_list]
        self.assertEqual(statuses, ["running", "failed"])
        detail = mock_repo.save.call_args_list[-1].kwargs["detail"]
        self.assertIn("股票报告", detail["error"])
        mock_release.assert_called_once()

    def test_build_default_args_mirrors_cli_workers_default(self):
        """手动触发沿用 argparse 默认契约：workers=None 走配置并发数。"""
        from api.v1.endpoints.schedule import _build_default_args

        self.assertIsNone(_build_default_args().workers)


class ScheduleLogsEndpointTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp_dir, cls.client = _make_client()

    @classmethod
    def tearDownClass(cls):
        cls._temp_dir.cleanup()

    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    def test_get_logs_returns_200(self, MockRepo):
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo
        mock_repo.get_recent.return_value = []

        resp = self.client.get("/api/v1/schedule/logs")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("total", body)
        self.assertIn("logs", body)

    @patch("api.v1.endpoints.schedule.ScheduledTaskLogRepository")
    def test_get_logs_pagination(self, MockRepo):
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo
        mock_repo.get_recent.return_value = []

        resp = self.client.get("/api/v1/schedule/logs?page=2&page_size=10")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["page"], 2)
        self.assertEqual(body["page_size"], 10)


def test_schedule_read_apis_exclude_superseded_running_before_paging(
    tmp_path, monkeypatch
):
    """两条读取 API 经真实仓储（临时 SQLite）证明分页前排除同轮 running 行。

    repo 层场景细节见 test_scheduled_task_log_repo.py；此处以最小数据集
    （两轮完整的 running+success）覆盖 /schedule/status 与 /schedule/logs
    两条真实读取路径。total 沿用现有口径（len(get_recent(limit=page*page_size))）。
    """
    from src.repositories.scheduled_task_log_repo import ScheduledTaskLogRepository
    from src.storage import DatabaseManager

    DatabaseManager.reset_instance()
    try:
        db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'schedule.sqlite'}")
        repo = ScheduledTaskLogRepository(db_manager=db)
        first_round = datetime(2026, 12, 21, 9, 0, 0)
        second_round = datetime(2026, 12, 22, 9, 0, 0)
        for round_at in (first_round, second_round):
            repo.save(
                task_name="watchlist_analysis",
                scheduled_at=round_at,
                status="running",
                started_at=round_at,
            )
            repo.save(
                task_name="watchlist_analysis",
                scheduled_at=round_at,
                status="success",
                started_at=round_at,
                finished_at=round_at,
            )
        monkeypatch.setattr(
            "api.v1.endpoints.schedule.ScheduledTaskLogRepository", lambda: repo
        )
        client = TestClient(create_app(static_dir=Path(tmp_path)))

        status_body = client.get("/api/v1/schedule/status").json()
        assert [entry["status"] for entry in status_body["recent_logs"]] == [
            "success",
            "success",
        ]  # 不是 4 行：两轮开始行已排除
        assert [entry["id"] for entry in status_body["recent_logs"]] == [4, 2]

        page1 = client.get("/api/v1/schedule/logs?page=1&page_size=1").json()
        assert page1["total"] == 1  # 现有口径：total = len(get_recent(limit=1))
        assert [entry["id"] for entry in page1["logs"]] == [4]  # 最新轮终态原 ID

        page2 = client.get("/api/v1/schedule/logs?page=2&page_size=1").json()
        assert page2["total"] == 2  # limit=2 → 排除后恰为 2 行（分页前排除证据）
        assert [entry["id"] for entry in page2["logs"]] == [2]  # 上一轮终态原 ID
    finally:
        DatabaseManager.reset_instance()
