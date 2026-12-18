# -*- coding: utf-8 -*-
"""内置规则选股服务：快照获取、供应商会话判定、规则运行与持久化读回。

本服务是显式启用的内置选股路径（``SCREENING_BUILTIN_ENABLED``），
与外部 AlphaSift 路径互相独立；规则模式全程零模型生成调用。
市场准入在取数前校验：部署未启用 cn 市场时不发起任何供应商工作。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from src.config import Config
from src.core.trading_calendar import get_market_now
from src.core.market_policy import require_market
from src.repositories.screening_repo import ScreeningRunRepository
from src.services.screening import builtin_engine
from src.services.screening.contract import BuiltinScreeningRunResultPayload
from src.storage import ScreeningRun

logger = logging.getLogger(__name__)

SNAPSHOT_SOURCE = "eastmoney_clist"
SCREENING_MARKET = "cn"


class ScreeningDisabledError(RuntimeError):
    """内置选股未启用。"""


def resolve_snapshot_session(
    *, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """返回冻结评估时钟（取数后固定一次）；相位与交易日由引擎从供应商
    观测时钟判定，不在此背书。该时钟供引擎评分、结果披露、持久化与
    重启复算共用，重放不得暗示另一个 now。"""
    return {"fetched_at": now or get_market_now(SCREENING_MARKET)}


def _fetch_snapshot_frame() -> pd.DataFrame:
    """经现有 AkshareFetcher 的东财 clist 操作获取全市场原始快照帧。"""
    from data_provider.akshare_fetcher import AkshareFetcher

    return AkshareFetcher().get_market_snapshot()


class BuiltinScreeningService:
    def __init__(self, config: Config, db_manager: Optional[Any] = None):
        self.config = config
        self._db_manager = db_manager
        self._repo = ScreeningRunRepository(db_manager=db_manager) if db_manager else None

    def _ensure_repo(self) -> ScreeningRunRepository:
        if self._repo is None:
            self._repo = ScreeningRunRepository()
        return self._repo

    def screen(self, *, max_results: int) -> Dict[str, Any]:
        if not bool(getattr(self.config, "screening_builtin_enabled", False)):
            raise ScreeningDisabledError(
                "内置选股未启用：设置 SCREENING_BUILTIN_ENABLED=true 后可用"
            )
        # 市场准入先于任何供应商工作：部署未启用 cn 时不出站取数。
        require_market(SCREENING_MARKET, self.config.enabled_markets)
        raw = _fetch_snapshot_frame()
        # 冻结评估时钟：取数后固定一次，live 评分与重启复算共用。
        session = resolve_snapshot_session()
        normalized = builtin_engine.normalize_snapshot(raw, source=SNAPSHOT_SOURCE)
        run_id = uuid.uuid4().hex[:12]
        result = builtin_engine.run_screen(
            normalized,
            max_results=max_results,
            snapshot_source=SNAPSHOT_SOURCE,
            snapshot_fetched_at=session["fetched_at"].isoformat(),
        )
        result["run_id"] = run_id
        result["requested_max_results"] = max_results
        # 落库前的诚实状态：是否持久化由 _persist_run 落账后回填。
        result["persisted"] = False
        # 结果契约先于存储与成功：结构不合格的运行不落库、不返回成功，
        # 不得制造能经历史读回把 GET /runs 打挂的 completed 行。
        payload = BuiltinScreeningRunResultPayload(**result).model_dump()
        payload["persisted"] = self._persist_run(payload, normalized)
        return payload

    def _snapshot_store_payload(self, normalized: pd.DataFrame) -> Dict[str, Any]:
        """实际用于本次运行的归一化输入（紧凑列式 JSON，供重启后复算）。

        列清单即引擎的规范快照定义（builtin_engine.SNAPSHOT_STORE_COLUMNS）：
        含硬过滤数值列的精确十进制文本伴随列、f13 市场标志、行业/名称、
        软因子可用性与行级观测时钟，保证重启复算与原始运行完全一致。
        """
        columns = [
            column
            for column in builtin_engine.SNAPSHOT_STORE_COLUMNS
            if column in normalized.columns
        ]
        frame = normalized[columns]
        rows: List[List[Any]] = []
        for _, row in frame.iterrows():
            rows.append([builtin_engine._json_safe(row.get(column)) for column in columns])
        return {"columns": columns, "rows": rows, "source": SNAPSHOT_SOURCE}

    def _persist_run(
        self,
        result: Dict[str, Any],
        normalized: pd.DataFrame,
    ) -> bool:
        """持久化运行与归一化输入；失败如实返回 False，不伪装成功。

        ``snapshot_as_of`` 取引擎结果记录的评估时钟（live 与重放共用同一
        值）。persisted 状态先写入 result 再序列化，读回的 stored result
        含 persisted=true；落库失败时翻转内存对象的 persisted 并披露。
        """
        result["persisted"] = True
        params = builtin_engine.effective_params()
        params["requested_max_results"] = result.get("requested_max_results")
        run = ScreeningRun(
            run_id=result["run_id"],
            engine=result["engine"],
            market=result["market"],
            strategy=result["strategy"],
            strategy_version=result["strategy_version"],
            status="completed",
            snapshot_source=result["snapshot_source"],
            snapshot_as_of=result["snapshot_as_of"],
            snapshot_observed_at=str(result.get("snapshot_observed_at") or ""),
            snapshot_phase=result["snapshot_phase"],
            session_date=result["session_date"],
            snapshot_count=int(result["snapshot_count"]),
            eligible_count=int(result["eligible_count"]),
            after_filter_count=int(result["after_filter_count"]),
            candidate_count=int(result["candidate_count"]),
            params_json=builtin_engine.snapshot_result_to_json(params),
            result_json=builtin_engine.snapshot_result_to_json(result),
        )
        try:
            self._ensure_repo().save(run, snapshot_payload=self._snapshot_store_payload(normalized))
        except Exception as exc:
            logger.warning("内置选股结果持久化失败 run_id=%s: %s", result["run_id"], exc)
            result["persisted"] = False
            result["degradation"] = [
                *result.get("degradation", []),
                f"persist_failed: 运行结果未能落库（{type(exc).__name__}），本次结果不可回读、不可晋升",
            ]
            return False
        return True

    def recompute_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        """用存储的归一化输入与固定记录时钟零出站复算一次运行。

        归一化输入经 ``builtin_engine.restore_snapshot_frame`` 按规范快照
        定义还原（含精确文本伴随列与时区还原），时钟取存储的
        ``snapshot_as_of``——live 评估用的同一时钟。相位、会话日、排名与
        资格计数全部来自同一纯函数；复算只作一致性验证，不回写存储，
        也不通过 Web 暴露原始重放载荷。
        """
        stored = self.get_run(run_id)
        if stored is None:
            return None
        snapshot_payload = self._ensure_repo().get_snapshot_payload(run_id)
        if snapshot_payload is None:
            return None
        frame = builtin_engine.restore_snapshot_frame(snapshot_payload)
        return builtin_engine.run_screen(
            frame,
            max_results=stored["params"].get(
                "requested_max_results", stored["result"].get("requested_max_results", 20)
            ),
            snapshot_source=stored["snapshot_source"],
            snapshot_fetched_at=stored["snapshot_as_of"],
            now=pd.Timestamp(stored["snapshot_as_of"]),
        )

    def list_runs(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        return self._ensure_repo().list(limit=limit, engine=builtin_engine.ENGINE_ID)

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        stored = self._ensure_repo().get(run_id)
        if stored is None or stored.get("engine") != builtin_engine.ENGINE_ID:
            return None
        return stored
