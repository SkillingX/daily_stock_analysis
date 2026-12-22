# -*- coding: utf-8 -*-
"""Tests for src/repositories/scheduled_task_log_repo.py."""

from datetime import datetime
from unittest.mock import MagicMock

import pytest

from src.storage import ScheduledTaskLog


@pytest.fixture
def mock_db_manager():
    """Return a mock DatabaseManager."""
    db = MagicMock()
    session = MagicMock()
    db.get_session.return_value = session
    return db, session


class TestScheduledTaskLogRepository:
    def test_save_creates_entry(self, mock_db_manager):
        db, session = mock_db_manager
        from src.repositories.scheduled_task_log_repo import ScheduledTaskLogRepository

        repo = ScheduledTaskLogRepository(db_manager=db)
        now = datetime.now()
        repo.save(
            task_name="watchlist_analysis",
            scheduled_at=now,
            status="success",
            started_at=now,
            finished_at=now,
            detail={"total": 3, "success": 3, "failed": 0},
            report_path="/tmp/report.md",
        )

        session.add.assert_called_once()
        session.commit.assert_called_once()
        session.close.assert_called_once()

    def test_save_rolls_back_on_error(self, mock_db_manager):
        db, session = mock_db_manager
        session.commit.side_effect = Exception("db error")
        from src.repositories.scheduled_task_log_repo import ScheduledTaskLogRepository

        repo = ScheduledTaskLogRepository(db_manager=db)
        now = datetime.now()

        with pytest.raises(Exception, match="db error"):
            repo.save(
                task_name="test",
                scheduled_at=now,
                status="failed",
            )

        session.rollback.assert_called_once()
        session.close.assert_called_once()

    def test_get_recent(self, mock_db_manager):
        db, session = mock_db_manager
        mock_entry = MagicMock(spec=ScheduledTaskLog)
        mock_entry.to_dict.return_value = {"task_name": "test"}
        query_mock = MagicMock()
        query_mock.order_by.return_value = query_mock
        query_mock.filter.return_value = query_mock
        query_mock.limit.return_value.all.return_value = [mock_entry]
        session.query.return_value = query_mock

        from src.repositories.scheduled_task_log_repo import ScheduledTaskLogRepository

        repo = ScheduledTaskLogRepository(db_manager=db)
        results = repo.get_recent(task_name="test", limit=5)

        assert len(results) == 1
        session.close.assert_called_once()

    def test_get_latest_by_task(self, mock_db_manager):
        db, session = mock_db_manager
        mock_entry = MagicMock(spec=ScheduledTaskLog)
        query_mock = MagicMock()
        query_mock.filter.return_value = query_mock
        query_mock.order_by.return_value = query_mock
        query_mock.first.return_value = mock_entry
        session.query.return_value = query_mock

        from src.repositories.scheduled_task_log_repo import ScheduledTaskLogRepository

        repo = ScheduledTaskLogRepository(db_manager=db)
        result = repo.get_latest_by_task("watchlist_analysis")

        assert result is mock_entry
        session.close.assert_called_once()


@pytest.fixture
def _isolated_db():
    """每个用例独立 DatabaseManager 单例（复用 test_supply_chain_e2e 隔离惯例）。"""
    from src.storage import DatabaseManager

    DatabaseManager.reset_instance()
    yield
    DatabaseManager.reset_instance()


def _make_repo(tmp_path):
    """真实临时 SQLite + 真实仓储（单例已被 _isolated_db 重置）。"""
    from src.repositories.scheduled_task_log_repo import ScheduledTaskLogRepository
    from src.storage import DatabaseManager

    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'log.sqlite'}")
    return ScheduledTaskLogRepository(db_manager=db)


@pytest.mark.usefixtures("_isolated_db")
class TestSameRoundRunningExclusion:
    """同一轮（同 task_name + 同 scheduled_at）开始行与终态行的读取排除。

    方案验收：后台业务一轮会追加 running 开始行 + 终态行（success/failed/
    partial/skipped，后写 id 更大）。读取路径必须在排序、limit 和分页之前
    精确排除「存在同任务名、同时间、较大 ID 已知终态」的 running 行；
    孤立 running（进程中断无终态）保留，历史数据不丢。
    """

    @pytest.mark.parametrize(
        "terminal_status", ["success", "failed", "partial", "skipped"]
    )
    def test_same_round_running_excluded_once_terminal_exists(
        self, tmp_path, terminal_status
    ):
        repo = _make_repo(tmp_path)
        now = datetime.now()
        repo.save(
            task_name="watchlist_analysis",
            scheduled_at=now,
            status="running",
            started_at=now,
        )
        repo.save(
            task_name="watchlist_analysis",
            scheduled_at=now,
            status=terminal_status,
            started_at=now,
            finished_at=now,
        )

        recent = repo.get_recent(task_name="watchlist_analysis", limit=10)
        assert [entry.status for entry in recent] == [terminal_status]
        assert recent[0].id == 2  # 终态保留原 ID 与字段
        assert recent[0].finished_at is not None

    def test_same_time_other_task_running_kept(self, tmp_path):
        """同时间不同任务互不影响：A 任务终态不排除 B 任务同刻的孤立 running。"""
        repo = _make_repo(tmp_path)
        now = datetime.now()
        repo.save(
            task_name="watchlist_analysis",
            scheduled_at=now,
            status="running",
            started_at=now,
        )
        repo.save(
            task_name="watchlist_analysis",
            scheduled_at=now,
            status="success",
            started_at=now,
            finished_at=now,
        )
        repo.save(
            task_name="market_review",
            scheduled_at=now,
            status="running",
            started_at=now,
        )

        recent = repo.get_recent(limit=10)
        watch = [e for e in recent if e.task_name == "watchlist_analysis"]
        market = [e for e in recent if e.task_name == "market_review"]
        assert [e.status for e in watch] == ["success"]
        assert [e.status for e in market] == ["running"]

    def test_adjacent_rounds_preserved_and_latest_by_task_contract(self, tmp_path):
        """相邻执行：上一轮排除开始行、本轮 running 保留；get_latest_by_task 原契约不变。"""
        repo = _make_repo(tmp_path)
        first_round = datetime(2026, 12, 21, 9, 0, 0)
        second_round = datetime(2026, 12, 22, 9, 0, 0)
        repo.save(
            task_name="watchlist_analysis",
            scheduled_at=first_round,
            status="running",
            started_at=first_round,
        )
        repo.save(
            task_name="watchlist_analysis",
            scheduled_at=first_round,
            status="failed",
            started_at=first_round,
            finished_at=first_round,
        )
        repo.save(
            task_name="watchlist_analysis",
            scheduled_at=second_round,
            status="running",
            started_at=second_round,
        )

        recent = repo.get_recent(task_name="watchlist_analysis", limit=10)
        assert [(entry.scheduled_at, entry.status) for entry in recent] == [
            (second_round, "running"),
            (first_round, "failed"),
        ]
        latest = repo.get_latest_by_task("watchlist_analysis")
        assert latest is not None
        assert (latest.scheduled_at, latest.status) == (second_round, "running")

    def test_exclusion_applies_before_limit(self, tmp_path):
        """排除发生在 limit 之前：被排除的 running 不占用 limit 名额。"""
        repo = _make_repo(tmp_path)
        for seq in range(3):
            round_at = datetime(2026, 12, 20 + seq, 9, 0, 0)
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

        recent = repo.get_recent(task_name="watchlist_analysis", limit=2)
        assert [entry.status for entry in recent] == ["success", "success"]
