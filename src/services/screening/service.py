# -*- coding: utf-8 -*-
"""内置规则选股服务：快照获取、供应商会话判定、规则运行与持久化读回。

本服务是显式启用的内置选股路径（``SCREENING_BUILTIN_ENABLED``），
与外部 AlphaSift 路径互相独立；规则模式全程零模型生成调用。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, cast

import pandas as pd

from src.config import Config
from src.core.trading_calendar import (
    MarketPhase,
    get_effective_trading_date,
    get_market_now,
    infer_market_phase,
)
from src.repositories.screening_repo import ScreeningRunRepository
from src.services.screening import builtin_engine
from src.storage import ScreeningRun

logger = logging.getLogger(__name__)

SNAPSHOT_SOURCE = "akshare_em"
SCREENING_MARKET = "cn"


class ScreeningDisabledError(RuntimeError):
    """内置选股未启用。"""


def _call_akshare_spot_em() -> pd.DataFrame:
    """经现有 AkshareFetcher 的超时封装获取东财全市场 A 股快照原始帧。"""
    from data_provider.akshare_fetcher import AkshareFetcher

    return AkshareFetcher().get_market_snapshot()


def _build_snapshot_fetcher() -> Callable[[], pd.DataFrame]:
    return _call_akshare_spot_em


def resolve_snapshot_session(
    *, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """判定快照观测的权威供应商会话：相位、交易日与观测时刻。

    相位来自交易所日历（fail-closed）；交易日取最新可复用的已完成
    交易日，而非本机抓取墙钟日期。
    """
    market_now = now or get_market_now(SCREENING_MARKET)
    phase_value = infer_market_phase(SCREENING_MARKET, current_time=market_now)
    phase = phase_value.value if isinstance(phase_value, MarketPhase) else str(phase_value)
    session_date = get_effective_trading_date(SCREENING_MARKET, current_time=market_now)
    return {
        "phase": phase,
        "session_date": session_date.isoformat(),
        "observed_at": market_now,
    }


class BuiltinScreeningService:
    def __init__(self, config: Config, db_manager: Optional[Any] = None):
        self.config = config
        self._db_manager = db_manager
        self._repo = ScreeningRunRepository(db_manager=db_manager) if db_manager else None

    def _ensure_repo(self) -> ScreeningRunRepository:
        if self._repo is None:
            self._repo = ScreeningRunRepository()
        return self._repo

    def _fetch_snapshot_frame(self) -> pd.DataFrame:
        frame = cast(pd.DataFrame, _build_snapshot_fetcher()())
        return frame

    def screen(self, *, max_results: int) -> Dict[str, Any]:
        if not bool(getattr(self.config, "screening_builtin_enabled", False)):
            raise ScreeningDisabledError(
                "内置选股未启用：设置 SCREENING_BUILTIN_ENABLED=true 后可用"
            )
        session = resolve_snapshot_session()
        raw = self._fetch_snapshot_frame()
        normalized = builtin_engine.normalize_snapshot(raw, source=SNAPSHOT_SOURCE)
        run_id = uuid.uuid4().hex[:12]
        result = builtin_engine.run_screen(
            normalized,
            max_results=max_results,
            snapshot_source=SNAPSHOT_SOURCE,
            snapshot_as_of=session["observed_at"].isoformat(),
            snapshot_phase=session["phase"],
            session_date=session["session_date"],
        )
        result["run_id"] = run_id
        self._persist_run(result, session)
        return cast(Dict[str, Any], result)

    def _persist_run(
        self,
        result: Dict[str, Any],
        session: Dict[str, Any],
    ) -> None:
        run = ScreeningRun(
            run_id=result["run_id"],
            engine=result["engine"],
            market=result["market"],
            strategy=result["strategy"],
            strategy_version=result["strategy_version"],
            status="completed",
            snapshot_source=result["snapshot_source"],
            snapshot_as_of=session["observed_at"],
            snapshot_phase=result["snapshot_phase"],
            session_date=result["session_date"],
            snapshot_count=int(result["snapshot_count"]),
            eligible_count=int(result["eligible_count"]),
            after_filter_count=int(result["after_filter_count"]),
            candidate_count=int(result["candidate_count"]),
            params_json=builtin_engine.snapshot_result_to_json(builtin_engine.effective_params()),
            result_json=builtin_engine.snapshot_result_to_json(result),
        )
        try:
            self._ensure_repo().save(run)
        except Exception as exc:
            logger.warning("内置选股结果持久化失败 run_id=%s: %s", result["run_id"], exc)
            result["degradation"] = [
                *result.get("degradation", []),
                f"persist_failed: 运行结果未能落库（{type(exc).__name__}），本次结果仅随响应返回",
            ]

    def list_runs(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        return self._ensure_repo().list(limit=limit, engine=builtin_engine.ENGINE_ID)

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        stored = self._ensure_repo().get(run_id)
        if stored is None or stored.get("engine") != builtin_engine.ENGINE_ID:
            return None
        return stored
