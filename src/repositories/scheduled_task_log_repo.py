# -*- coding: utf-8 -*-
"""Data access layer for scheduled_task_log table."""

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, exists, select
from sqlalchemy.orm import aliased

from src.storage import DatabaseManager, ScheduledTaskLog

logger = logging.getLogger(__name__)

# 已知终态集合：调度一轮会先写 running 开始行、后写终态行（同 task_name、
# 同 scheduled_at、更大 id）。读取时据此精确排除被终态覆盖的开始行。
_TERMINAL_STATUSES: tuple[str, ...] = ("success", "failed", "partial", "skipped")


class ScheduledTaskLogRepository:
    """CRUD for scheduled task execution logs."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def save(
        self,
        task_name: str,
        scheduled_at: datetime,
        status: str,
        started_at: Optional[datetime] = None,
        finished_at: Optional[datetime] = None,
        detail: Optional[Dict[str, Any]] = None,
        report_path: Optional[str] = None,
    ) -> int:
        """Insert a new log entry and return its id."""
        session = self.db.get_session()
        try:
            entry = ScheduledTaskLog(
                task_name=task_name,
                scheduled_at=scheduled_at,
                started_at=started_at,
                finished_at=finished_at,
                status=status,
                detail=json.dumps(detail, ensure_ascii=False) if detail else None,
                report_path=report_path,
            )
            session.add(entry)
            session.commit()
            entry_id = entry.id
            logger.info(
                "scheduled_task_log saved: task=%s status=%s id=%s",
                task_name,
                status,
                entry_id,
            )
            return entry_id
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def get_recent(
        self,
        task_name: Optional[str] = None,
        limit: int = 10,
    ) -> List[ScheduledTaskLog]:
        """Return most recent log entries, newest first.

        同一轮（同 task_name、同 scheduled_at）的 running 开始行在已知终态
        （success/failed/partial/skipped）落库后被精确排除——排序、limit 和
        分页之前生效，终态行保留原 id 与字段。孤立 running（无终态兄弟行，
        如进程中断）与历史数据全部保留；``get_latest_by_task`` 契约不变。
        排除谓词命中现有索引 ``ix_sched_task_name_time``。
        """
        session = self.db.get_session()
        try:
            terminal_sibling = aliased(ScheduledTaskLog, name="sched_terminal_sibling")
            superseded_running = exists(
                select(terminal_sibling.id).where(
                    terminal_sibling.task_name == ScheduledTaskLog.task_name,
                    terminal_sibling.scheduled_at == ScheduledTaskLog.scheduled_at,
                    terminal_sibling.id > ScheduledTaskLog.id,
                    terminal_sibling.status.in_(_TERMINAL_STATUSES),
                )
            )
            # id.desc() 兜底同一次运行的多行（同一 scheduled_at）：
            # 终态行（success/failed/partial）后写、id 更大，必须排在 running 前。
            query = session.query(ScheduledTaskLog).filter(
                ~and_(ScheduledTaskLog.status == "running", superseded_running)
            ).order_by(
                ScheduledTaskLog.scheduled_at.desc(),
                ScheduledTaskLog.id.desc(),
            )
            if task_name:
                query = query.filter(ScheduledTaskLog.task_name == task_name)
            return query.limit(limit).all()
        finally:
            session.close()

    def get_latest_by_task(
        self, task_name: str
    ) -> Optional[ScheduledTaskLog]:
        """Return the most recent log entry for a given task."""
        session = self.db.get_session()
        try:
            return (
                session.query(ScheduledTaskLog)
                .filter(ScheduledTaskLog.task_name == task_name)
                .order_by(ScheduledTaskLog.scheduled_at.desc(), ScheduledTaskLog.id.desc())
                .first()
            )
        finally:
            session.close()
