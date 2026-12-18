# -*- coding: utf-8 -*-
"""
选股运行持久化仓储。

内置规则选股（src/services/screening/）的 SQLite 注册表：
按 run_id 幂等保存（含归一化输入快照）、按引擎过滤列出，并提供单次
运行读回。读路径在会话内物化为 dict，避免 detached 实例的属性刷新失败。
"""

import json
import logging
from typing import Any, Dict, List, Optional, cast

from sqlalchemy import select

from src.storage import DatabaseManager, ScreeningRun

logger = logging.getLogger(__name__)


class ScreeningRunRepository:
    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        self.db = db_manager or DatabaseManager.get_instance()

    def save(
        self,
        run: ScreeningRun,
        *,
        snapshot_payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        """按 run_id 幂等保存一次运行；snapshot_payload 为归一化输入（列式）。"""
        if snapshot_payload is not None:
            run.snapshot_json = json.dumps(snapshot_payload, ensure_ascii=False, separators=(",", ":"))
        with self.db.session_scope() as session:
            session.merge(run)

    def get(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self.db.session_scope() as session:
            row = session.get(ScreeningRun, run_id)
            return row.to_dict() if row is not None else None

    def get_snapshot_payload(self, run_id: str) -> Optional[Dict[str, Any]]:
        """读回某次运行的归一化输入快照（复算用）；无记录或为空返回 None。"""
        with self.db.session_scope() as session:
            row = session.get(ScreeningRun, run_id)
            if row is None or not row.snapshot_json:
                return None
            return cast(Dict[str, Any], json.loads(row.snapshot_json))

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
