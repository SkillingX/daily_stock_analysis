# -*- coding: utf-8 -*-
"""
选股运行持久化仓储。

内置规则选股（src/services/screening/）的 SQLite 注册表：
按 run_id 幂等保存、按引擎过滤列出，并提供单次运行读回。
读路径在会话内物化为 dict，避免 detached 实例的属性刷新失败。
"""

import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from src.storage import DatabaseManager, ScreeningRun

logger = logging.getLogger(__name__)


class ScreeningRunRepository:
    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def save(self, run: ScreeningRun) -> None:
        """按 run_id 幂等保存一次运行。"""
        with self.db.session_scope() as session:
            session.merge(run)

    def get(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self.db.session_scope() as session:
            row = session.get(ScreeningRun, run_id)
            return row.to_dict() if row is not None else None

    def list(
        self,
        *,
        limit: int = 20,
        engine: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self.db.session_scope() as session:
            stmt = select(ScreeningRun)
            if engine:
                stmt = stmt.where(ScreeningRun.engine == engine)
            stmt = stmt.order_by(
                ScreeningRun.created_at.desc(), ScreeningRun.run_id.desc()
            ).limit(limit)
            return [row.to_dict() for row in session.scalars(stmt)]
