# -*- coding: utf-8 -*-
"""内置规则选股服务：快照获取、供应商会话判定、规则运行与持久化读回。

本服务是显式启用的内置选股路径（``SCREENING_BUILTIN_ENABLED`` 与旧
AlphaSift 兼容路径共用），与外部 AlphaSift 路径互相独立；规则模式全程
零模型生成调用。市场准入在取数前校验：部署未启用 cn 市场时不发起任何
供应商工作。带日线硬过滤的 pinned 策略经 :class:`_CapturingDailyFetch`
注入严格合格的已完成日线特征，实际消费的特征随运行持久化供零出站复算。
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from src.config import Config
from src.core.trading_calendar import get_market_now
from src.core.market_policy import require_market
from src.repositories.screening_repo import ScreeningRunRepository
from src.services.screening import builtin_engine
from src.services.screening import rerank
from src.services.screening.contract import BuiltinScreeningRunResultPayload
from src.services.screening.rerank import restore_rerank_order_for_replay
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


class _CapturingDailyFetch:
    """包装 live 日线回调工厂，捕获引擎实际消费的特征供持久化。

    引擎按会话日调用 ``factory`` 得到按代码取特征的回调；包装层记录每次
    返回的特征映射（有界：仅临时入围队列），落库时作为 ``daily`` 段写入
    规范快照载荷。
    """

    def __init__(
        self,
        inner: Optional[builtin_engine.DailyFeatureFetcherFactory],
    ) -> None:
        self._inner = inner
        self.captured: Dict[str, Dict[str, Any]] = {}

    @property
    def factory(self) -> Optional[builtin_engine.DailyFeatureFetcherFactory]:
        inner = self._inner
        if inner is None:
            return None

        def make_fetcher(session_date: str) -> builtin_engine.DailyFeatureFetcher:
            fetcher = inner(session_date)

            def fetch_codes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
                features = fetcher(codes) or {}
                self.captured.update(features)
                return features

            return fetch_codes

        return make_fetcher


class BuiltinScreeningService:
    def __init__(self, config: Config, db_manager: Optional[Any] = None):
        self.config = config
        self._db_manager = db_manager
        self._repo = ScreeningRunRepository(db_manager=db_manager) if db_manager else None

    def _ensure_repo(self) -> ScreeningRunRepository:
        if self._repo is None:
            self._repo = ScreeningRunRepository()
        return self._repo

    def screen(
        self,
        *,
        max_results: int,
        strategy: str = builtin_engine.STRATEGY_ID,
        compat_allowed: bool = False,
        enable_model_rerank: bool = False,
    ) -> Dict[str, Any]:
        """运行一次 pinned 规则选股并持久化。

        ``compat_allowed`` 由调用方传入一次共享的兼容判定结论（API 层在
        resolved engine=builtin 时传 True）：显式开关关闭但旧配置回退生效
        时放行执行，市场准入照常在取数前独立校验。直接调用方不传该参数
        时保持 #180 的严格开关语义。

        ``enable_model_rerank`` 是逐请求显式 opt-in（#187）：True 时规则
        轮完成后对同轮最终候选尝试一次模型重排——规则默认行为（零模型
        调用、载荷形状）不变，失败一律保留同轮规则序并披露原因。
        """
        flag_enabled = bool(getattr(self.config, "screening_builtin_enabled", False))
        if not flag_enabled and not compat_allowed:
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
        captured = _CapturingDailyFetch(self._daily_fetch_factory())
        daily_enrich_max_candidates = int(
            getattr(self.config, "screening_daily_enrich_max_candidates", 100)
        )
        result = builtin_engine.run_screen(
            normalized,
            max_results=max_results,
            snapshot_source=SNAPSHOT_SOURCE,
            snapshot_fetched_at=session["fetched_at"].isoformat(),
            strategy=strategy,
            daily_fetch_factory=captured.factory,
            daily_enrich_max_candidates=daily_enrich_max_candidates,
        )
        result["run_id"] = run_id
        result["requested_max_results"] = max_results
        # 落库前的诚实状态：是否持久化由 _persist_run 落账后回填。
        result["persisted"] = False
        if enable_model_rerank:
            # 同一轮结果上的可选重排：任何失败保留本规则序并披露（不重跑
            # 规则引擎），随后经同一严格结果契约验证与持久化。采用序只进
            # rerank 元数据，持久化候选保持规则形状。
            result = rerank.apply_model_rerank(result, config=self.config)
        # 结果契约先于存储与成功：结构不合格的运行不落库、不返回成功，
        # 不得制造能经历史读回把 GET /runs 打挂的 completed 行。
        payload = BuiltinScreeningRunResultPayload(**result).model_dump()
        payload["persisted"] = self._persist_run(
            payload,
            normalized,
            captured.captured,
            daily_enrich_max_candidates=daily_enrich_max_candidates,
        )
        # 公共响应 = 单一投影：applied 时恢复采用序与真实旗标；存储形状
        # 保持规则序（get/list 历史与重启复算共用同一投影）。
        return rerank.project_adopted_result(payload)

    def _daily_fetch_factory(
        self,
    ) -> builtin_engine.DailyFeatureFetcherFactory:
        """live 日线特征回调工厂：按会话日取严格合格的已完成日线特征。

        只有带日线硬过滤的策略会被引擎调用该工厂；serial 获取与旧实现
        单 worker 语义一致。单只证券的读取/特征失败按缺失处理并披露，
        不拖垮整轮运行。
        """
        from src.services.screening import daily_features
        from src.services.history_loader import load_history_df

        def factory(session_date: str) -> builtin_engine.DailyFeatureFetcher:
            def fetch_codes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
                out: Dict[str, Dict[str, Any]] = {}
                for code in codes:
                    try:
                        frame, source = load_history_df(
                            code,
                            days=daily_features.DAILY_LOOKBACK_DAYS,
                            target_date=date.fromisoformat(session_date),
                            # 特征需要 SMA60 / 60 日涨幅：DB 只刷新了短窗口
                            # （如 30 根）时提高命中阈值，经现有 fetcher 补齐
                            # 完整历史；真实较短的 provider 响应（IPO 等）仍
                            # 按既有资格规则如实分级。
                            min_records=61,
                        )
                    except Exception as exc:  # noqa: BLE001 — 单源失败按缺失披露
                        logger.warning("内置选股日线读取失败 %s: %s", code, exc)
                        continue
                    if frame is None or frame.empty:
                        continue
                    try:
                        features = daily_features.compute_daily_features(
                            frame, as_of_date=session_date
                        )
                    except Exception as exc:  # noqa: BLE001 — 特征失败按缺失披露
                        logger.warning("内置选股日线特征失败 %s: %s", code, exc)
                        continue
                    if features:
                        # 真实数据来源进入特征（持久化与降级披露消费），
                        # 不得假装来源为空。
                        features.setdefault("daily_source", "")
                        if not features.get("daily_source") and source:
                            features["daily_source"] = str(source)
                        out[code] = features
                return out

            return fetch_codes

        return factory

    def _snapshot_store_payload(
        self,
        normalized: pd.DataFrame,
        daily_features: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """实际用于本次运行的归一化输入（紧凑列式 JSON，供重启后复算）。

        列清单即引擎的规范快照定义（builtin_engine.SNAPSHOT_STORE_COLUMNS）：
        含硬过滤数值列的精确十进制文本伴随列、f13 市场标志、行业/名称、
        软因子可用性与行级观测时钟，保证重启复算与原始运行完全一致。
        带日线硬过滤的策略附 ``daily`` 段（按代码索引的实际特征输入），
        复算经存储特征零出站重放。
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
        payload: Dict[str, Any] = {
            "columns": columns,
            "rows": rows,
            "source": SNAPSHOT_SOURCE,
        }
        if daily_features:
            payload["daily"] = {
                "features": {
                    code: builtin_engine._json_safe(dict(features))
                    for code, features in daily_features.items()
                }
            }
        return payload

    def _persist_run(
        self,
        result: Dict[str, Any],
        normalized: pd.DataFrame,
        daily_features: Optional[Dict[str, Dict[str, Any]]] = None,
        *,
        daily_enrich_max_candidates: Optional[int] = None,
    ) -> bool:
        """持久化运行与归一化输入；失败如实返回 False，不伪装成功。

        ``snapshot_as_of`` 取引擎结果记录的评估时钟（live 与重放共用同一
        值）。persisted 状态先写入 result 再序列化，读回的 stored result
        含 persisted=true；落库失败时翻转内存对象的 persisted 并披露。
        ``daily_features`` 是引擎本次实际消费的日线特征（快照策略为空）。
        ``daily_enrich_max_candidates`` 冻结本次实际应用的日线富化上限到
        params：重启复算与配置变更后的重放使用同一边界，保证存储输入的
        精确入围与诊断可复现；缺省（直接调用方）不写该键。
        """
        result["persisted"] = True
        params = builtin_engine.effective_params(result["strategy"])
        params["requested_max_results"] = result.get("requested_max_results")
        if daily_enrich_max_candidates is not None:
            params["daily_enrich_max_candidates"] = int(daily_enrich_max_candidates)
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
            self._ensure_repo().save(
                run,
                snapshot_payload=self._snapshot_store_payload(normalized, daily_features),
            )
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
        ``snapshot_as_of``——live 评估用的同一时钟。带日线段的运行经存储
        特征回调零出站重放（live 与重放共用同一纯函数与同一时钟）。相位、
        会话日、排名与资格计数全部来自同一纯函数；复算只作一致性验证，
        不回写存储，也不通过 Web 暴露原始重放载荷。

        读同一原始存储行（引擎门保留）：重排 overlay 必须看到未经公共投
        影的 ``rerank`` 元数据——投影会在损坏时清除 applied 块，丢失文档
        承诺的损坏/漂移披露原因；原始形状经既有 overlay 逻辑统一给出损
        坏或一致结局，全程零模型调用。
        """
        stored = self._ensure_repo().get(run_id)
        if stored is None or stored.get("engine") != builtin_engine.ENGINE_ID:
            return None
        snapshot_payload = self._ensure_repo().get_snapshot_payload(run_id)
        if snapshot_payload is None:
            return None
        frame = builtin_engine.restore_snapshot_frame(snapshot_payload)
        daily_payload = snapshot_payload.get("daily")
        stored_features = (
            dict(daily_payload.get("features") or {})
            if isinstance(daily_payload, dict)
            else {}
        )

        def stored_fetch(session_date: str) -> builtin_engine.DailyFeatureFetcher:
            def fetch_codes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
                return {
                    code: dict(stored_features[code])
                    for code in codes
                    if code in stored_features
                }

            return fetch_codes

        replay = builtin_engine.run_screen(
            frame,
            max_results=stored["params"].get(
                "requested_max_results", stored["result"].get("requested_max_results", 20)
            ),
            snapshot_source=stored["snapshot_source"],
            snapshot_fetched_at=stored["snapshot_as_of"],
            now=pd.Timestamp(stored["snapshot_as_of"]),
            strategy=stored["strategy"],
            daily_fetch_factory=stored_fetch,
            # 冻结的日线富化上限随 run 复放：配置变更后的重放仍与 live 的
            # 存储输入精确一致；旧记录无该键时回落引擎默认（100）。
            daily_enrich_max_candidates=int(
                stored["params"].get("daily_enrich_max_candidates", 100)
            ),
        )
        # overlay 取原始存储 rerank 元数据（零模型调用）：损坏/漂移经投影
        # 核心如实披露 replay_diverged，不静默丢失原始 applied 形状。
        return restore_rerank_order_for_replay(replay, stored.get("result") or {})

    def list_runs(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        # 历史读回 = 同一公共投影：存储保持规则形状，applied 行恢复采用序
        # （零模型调用；规则序旧行原样）。
        return [
            {**row, "result": rerank.project_adopted_result(row.get("result") or {})}
            for row in self._ensure_repo().list(
                limit=limit, engine=builtin_engine.ENGINE_ID
            )
        ]

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        stored = self._ensure_repo().get(run_id)
        if stored is None or stored.get("engine") != builtin_engine.ENGINE_ID:
            return None
        stored["result"] = rerank.project_adopted_result(stored.get("result") or {})
        return stored
