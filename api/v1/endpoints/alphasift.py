# -*- coding: utf-8 -*-
"""AlphaSift stock screening API routes."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StrictBool, model_validator

from api.deps import get_config_dep, get_system_config_service
from api.v1.errors import api_error
from src.config import Config
from src.services.alphasift_service import AlphaSiftService
from src.core.market_policy import MarketDisabledError, require_market
from src.services.screening import compat
from src.services.screening.builtin_engine import (
    ENGINE_ID,
    STRATEGY_ID,
    STRATEGY_MARKET,
    STRATEGY_VERSION,
    SnapshotClockUnqualifiedError,
)
from src.services.screening.contract import (
    BuiltinScreeningRunListResponse,
    BuiltinScreeningRunPayload,
    BuiltinScreeningRunResultPayload,
    CandidatePromotionRequest,
    CandidatePromotionResponse,
)
from src.services.screening.legacy_strategies import (
    get_strategy_definition,
    load_screening_strategies,
)
from src.services.screening.promotion import (
    CandidatePromotionService,
    PromotionLedgerUnavailableError,
    ScreeningRunExpiredError,
    ScreeningRunNotFoundError,
)
from src.services.screening.service import (
    BuiltinScreeningService,
    ScreeningDisabledError,
)
from src.services.system_config_service import ConfigConflictError
from src.services.system_config_service import SystemConfigService
from src.services.task_queue import TaskStatus as QueueTaskStatus
from src.services.task_queue import get_task_queue

router = APIRouter()

ScreeningEngine = Literal["external", "builtin"]
_BUILTIN_SCREEN_TASK_TYPE = "builtin_screening"
_EXTERNAL_SCREEN_TASK_TYPE = "alphasift_screen"


class AlphaSiftScreenRequest(BaseModel):
    market: str = Field("cn", min_length=1, max_length=16)
    strategy: str = Field("dual_low", min_length=1, max_length=64)
    # 外部路径保留旧的 lax 收敛行为（字符串 "1" 等可转换值收敛为整数）；
    # 显式 engine=builtin 时经 model_validator 强制严格 JSON 整数（bool 一并拒绝）。
    max_results: Annotated[int, Field(ge=1, le=100)] = 20
    # 省略（或显式 null）＝服务端按当前生效引擎选择（SCREENING_BUILTIN_ENABLED
    # /外部适配层可用性/旧配置兼容回退）；显式 external / builtin 覆盖默认，
    # 已安装外部包的用户可显式回退外部路径。
    engine: Optional[ScreeningEngine] = None
    # #187 逐请求严格 opt-in：builtin 规则轮完成后对同轮最终候选尝试一次
    # 模型重排。StrictBool 全引擎生效——省略 engine 的 builtin 默认部署下
    # "true"/1 之类的 lax 收敛不得变成付费请求；engine=external 时不支持
    # （显式 422，不静默忽略）。重排只经统一原生生成入口发送，路由不可用
    # 或响应不可采纳时保留同轮规则序并在结果 rerank 块披露原因。
    enable_model_rerank: StrictBool = False

    @property
    def engine_explicit(self) -> bool:
        """是否显式指定了 engine（model_fields_set 区分省略与显式）。"""
        return "engine" in self.model_fields_set and self.engine is not None

    @model_validator(mode="before")
    @classmethod
    def _builtin_requires_strict_max_results(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("engine") == "builtin":
            value = data.get("max_results", 20)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("engine=builtin 要求 max_results 为严格 JSON 整数")
        return data


def _resolved_engine(
    request: AlphaSiftScreenRequest,
    resolved: Dict[str, Any],
) -> str:
    """本请求实际生效的引擎：显式指定优先，否则用共享的兼容解析结论。"""
    if request.engine_explicit:
        return str(request.engine)
    return str(resolved["engine"])


def _ensure_rerank_target(
    request: AlphaSiftScreenRequest,
    resolved: Dict[str, Any],
) -> None:
    """模型重排只支持内置引擎（#187）：外部路径显式拒绝，不静默忽略。"""
    if request.enable_model_rerank and _resolved_engine(request, resolved) != "builtin":
        raise api_error(
            422,
            "screening_model_rerank_unsupported",
            "模型重排仅支持内置选股引擎：请显式指定 engine=builtin",
        )


class AlphaSiftStrategyResponse(BaseModel):
    id: str
    name: str = ""
    title: str = ""
    description: str = ""
    category: str = ""
    tag: str = ""
    tags: List[str] = Field(default_factory=list)
    market_scope: List[str] = Field(default_factory=list)
    market: str = ""


class AlphaSiftScreenAccepted(BaseModel):
    task_id: str
    trace_id: str
    status: str = "pending"
    message: str
    strategy: str
    market: str
    max_results: int
    engine: ScreeningEngine = "external"


class AlphaSiftScreenTaskStatus(BaseModel):
    task_id: str
    trace_id: Optional[str] = None
    status: str
    progress: int = 0
    message: Optional[str] = None
    error: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    engine: Optional[ScreeningEngine] = None


def _service(config: Config) -> AlphaSiftService:
    return AlphaSiftService(config=config)


def _builtin_service(config: Config) -> BuiltinScreeningService:
    return BuiltinScreeningService(config)


def _ensure_builtin_enabled(config: Config, *, allow_compat: bool) -> None:
    """内置入口启用判定：``allow_compat`` 时任一 screening 入口启用即可读。

    读回入口（runs 列表/详情）不要求外部导入：内置历史在 SQLite，回切到
    外部引擎（ALPHASIFT_ENABLED=true + 外部包在位）后仍可读取既有的内置
    持久化历史。晋升等写入口保持严格 SCREENING_BUILTIN_ENABLED 门
    （allow_compat=False），不因读回放行而开放写操作。
    """
    if allow_compat:
        gate = (
            bool(getattr(config, "screening_builtin_enabled", False))
            or bool(getattr(config, "alphasift_enabled", False))
        )
    else:
        gate = bool(getattr(config, "screening_builtin_enabled", False))
    if not gate:
        raise api_error(
            403,
            "screening_builtin_disabled",
            "内置选股未启用：设置 SCREENING_BUILTIN_ENABLED=true 后可用",
        )


def _ensure_builtin_target(request: AlphaSiftScreenRequest) -> None:
    """内置路径只接受其 pinned 支持的市场与策略；其余值显式拒绝，不静默忽略。"""
    if request.market != STRATEGY_MARKET:
        raise api_error(
            422,
            "screening_builtin_invalid_target",
            f"内置选股当前仅支持 {STRATEGY_MARKET} 市场，收到 market={request.market}",
        )
    try:
        get_strategy_definition(request.strategy)
    except KeyError:
        supported = "、".join(load_screening_strategies())
        raise api_error(
            422,
            "screening_builtin_invalid_target",
            f"内置选股当前仅提供 {supported} 策略，收到 strategy={request.strategy}",
        )


def _ensure_builtin_request(
    request: AlphaSiftScreenRequest,
    resolved: Dict[str, Any],
    config: Config,
) -> None:
    """builtin 请求前置校验：目标、执行门与市场政策，先于取数与入队。

    执行门（同步 screen 与排队任务共用）：共享解析判定内置实际生效
    （显式 ``SCREENING_BUILTIN_ENABLED`` 或旧配置兼容回退）。历史读回入口
    的任一 flag 宽门（``_ensure_builtin_enabled(allow_compat=True)``）不
    授权执行：外部已装或异常的 legacy-only 部署（仅 ``ALPHASIFT_ENABLED``）
    下 status 如实报告内置不可用，显式 ``engine=builtin`` 在此 403，不产生
    运行记录。``resolved`` 为端点单次共享判定。
    """
    _ensure_builtin_target(request)
    if str(resolved.get("engine")) != "builtin":
        raise api_error(
            403,
            "screening_builtin_disabled",
            "内置选股未启用：设置 SCREENING_BUILTIN_ENABLED=true 后可用",
        )
    try:
        require_market(STRATEGY_MARKET, config.enabled_markets)
    except MarketDisabledError as exc:
        raise api_error(
            403,
            "screening_market_disabled",
            f"当前部署未启用该市场的选股：{exc}",
        ) from exc


def _builtin_strategies_payload() -> Dict[str, Any]:
    """内置引擎的 pinned 策略清单（与外部 list_strategies 响应同形）。"""
    strategies = []
    for definition in load_screening_strategies().values():
        strategies.append(
            {
                "id": definition.strategy_id,
                "name": definition.display_name,
                "title": definition.display_name,
                "description": definition.description,
                "category": definition.category,
                "tag": definition.category,
                "tags": list(definition.tags),
                "market_scope": list(definition.market_scope),
                "market": STRATEGY_MARKET,
            }
        )
    return {
        "enabled": True,
        "engine": ENGINE_ID,
        "strategies": strategies,
        "strategy_count": len(strategies),
    }


def _project_builtin_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """内置结果的旧 REST 投影：score 为 final_score 的别名（additive）。

    严格归一化历史（契约模型）保持类型化形状；投影只发生在 REST 边界，
    旧客户端按 score 读取候选不破坏内置历史的存储契约。
    """
    payload = dict(result)
    payload["enabled"] = True
    projected: List[Dict[str, Any]] = []
    for item in payload.get("candidates") or []:
        row = dict(item)
        row.setdefault("score", row.get("final_score"))
        projected.append(row)
    payload["candidates"] = projected
    return payload


def _builtin_status_block(resolved: Dict[str, Any]) -> Dict[str, Any]:
    # enabled 报告生效态：显式开关或旧配置兼容回退均视为内置入口可用；
    # 真实的市场准入拒绝仍由各执行入口独立给出。``resolved`` 为入口单次
    # 共享判定，避免重复探测外部。
    return {
        "enabled": str(resolved.get("engine")) == "builtin",
        "engine": ENGINE_ID,
        "strategy": STRATEGY_ID,
        "strategy_version": STRATEGY_VERSION,
        "market": STRATEGY_MARKET,
    }


def _screening_task_not_found(task_id: str) -> HTTPException:
    return api_error(
        404,
        "alphasift_screen_task_not_found",
        f"选股任务 {task_id} 不存在或已过期",
    )


@router.get("/status")
def alphasift_status(config: Config = Depends(get_config_dep)) -> Dict[str, Any]:
    # 入口级单次探测：status 载荷、内置块与兼容语义共享同一外部快照，
    # 返回的 external/builtin 与生效标志不会互相矛盾。
    from src.services.alphasift_service import (
        _compat_probe_of,
        _get_alphasift_status_snapshot,
    )

    snapshot = _get_alphasift_status_snapshot()
    resolved = compat.resolve_screening_engine(
        config, external_probe=_compat_probe_of(snapshot)
    )
    payload = _service(config).status(snapshot=snapshot)
    payload["builtin"] = _builtin_status_block(resolved)
    # 兼容语义（additive）：engine 为省略 engine 字段请求的生效引擎；
    # 旧配置下外部包缺失时 available 描述「启用入口可服务」并披露原因。
    return compat.compat_status_payload(config, payload, resolved=resolved)


@router.get("/strategies")
def alphasift_strategies(
    request: Request,
    engine: Optional[ScreeningEngine] = Query(None),
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    """策略目录：省略 engine 返回生效默认引擎目录（additive）。

    显式 ``engine=builtin`` 要求内置执行门（显式开关或实际兼容生效），
    返回 pinned 内置清单；显式 ``engine=external`` 保持严格外部语义（不
    落入兼容回退），外部不可用时按既有 424 诊断失败，与显式 external
    screen 一致。
    """
    # 直接函数调用（非路由解析）时 Query 默认值是 Field 对象，与既有
    # hotspots 入口一致地按实际字符串值收敛。
    engine_value = engine if isinstance(engine, str) else None
    if engine_value is None:
        from src.services.alphasift_service import _resolve_entry_engine

        resolved, snapshot = _resolve_entry_engine(config)
        if resolved["engine"] == "builtin":
            return _builtin_strategies_payload()
        return _service(config).strategies(resolved=resolved, snapshot=snapshot)
    if engine_value == "builtin":
        if not compat.builtin_gate_active(config):
            raise api_error(
                403,
                "screening_builtin_disabled",
                "内置选股未启用：设置 SCREENING_BUILTIN_ENABLED=true 后可用",
            )
        return _builtin_strategies_payload()
    from src.services.alphasift_service import (
        _ensure_alphasift_available_for_use,
        _ensure_alphasift_enabled,
    )

    _ensure_alphasift_enabled(config)
    _ensure_alphasift_available_for_use()
    return _service(config).strategies_payload()


@router.get("/hotspots")
def alphasift_hotspots(
    provider: str = Query("", max_length=32),
    top: int = Query(12, ge=1, le=50),
    refresh: bool = Query(False),
    include_details: bool = Query(False),
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    refresh_value = refresh if isinstance(refresh, bool) else bool(getattr(refresh, "default", False))
    include_details_value = (
        include_details
        if isinstance(include_details, bool)
        else bool(getattr(include_details, "default", False))
    )
    return _service(config).hotspots(
        provider=provider,
        top=top,
        refresh=refresh_value,
        include_details=include_details_value,
    )


@router.get("/hotspots/{topic:path}")
def alphasift_hotspot_detail(
    topic: str,
    provider: str = Query("", max_length=32),
    refresh: bool = Query(False),
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    refresh_value = refresh if isinstance(refresh, bool) else bool(getattr(refresh, "default", False))
    return _service(config).hotspot_detail(topic=topic, provider=provider, refresh=refresh_value)


@router.post("/install")
def alphasift_install(
    request: Request,
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    return _service(config).install(request=request)


@router.post("/screen/tasks", status_code=202, response_model=AlphaSiftScreenAccepted)
def alphasift_start_screen_task(
    request: AlphaSiftScreenRequest,
    http_request: Request,
    config: Config = Depends(get_config_dep),
) -> AlphaSiftScreenAccepted:
    resolved = compat.resolve_screening_engine(config)
    _ensure_rerank_target(request, resolved)
    use_builtin = _resolved_engine(request, resolved) == "builtin"
    if use_builtin:
        _ensure_builtin_request(request, resolved, config)
    # 同一判定结论经不可变闭包传入执行层：兼容生效时服务层放行，不再
    # 重复探测；显式开关路径行为不变。
    compat_allowed = use_builtin
    task_id = uuid.uuid4().hex
    task_queue = get_task_queue()

    def run_screen() -> Dict[str, Any]:
        if use_builtin:
            task_queue.update_task_progress(
                task_id,
                20,
                (
                    "正在执行内置规则选股（含模型重排）"
                    if request.enable_model_rerank
                    else "正在执行内置规则选股（零生成调用）"
                ),
            )
            result = _builtin_service(config).screen(
                max_results=request.max_results,
                strategy=request.strategy,
                compat_allowed=compat_allowed,
                enable_model_rerank=request.enable_model_rerank,
            )
            # 与同步路径共用同一严格结果模型先行验证；结构损坏的任务按
            # failed 落账，不产生 succeeded 的畸形结果。REST 投影附带
            # score 别名（旧客户端读取），存储结果仍为严格形状。
            validated = BuiltinScreeningRunResultPayload(**result)
            task_queue.update_task_progress(
                task_id,
                90,
                f"选股已完成，正在整理 {validated.candidate_count} 条候选",
            )
            return _project_builtin_result(validated.model_dump())
        else:
            task_queue.update_task_progress(
                task_id,
                20,
                "正在执行 AlphaSift 选股，外部数据源较慢时会持续后台运行",
            )
            result = _service(config).screen(
                strategy=request.strategy,
                market=request.market,
                max_results=request.max_results,
            )
        task_queue.update_task_progress(
            task_id,
            90,
            f"选股已完成，正在整理 {result.get('candidate_count', 0)} 条候选",
        )
        return result

    report_type = _BUILTIN_SCREEN_TASK_TYPE if use_builtin else _EXTERNAL_SCREEN_TASK_TYPE
    submitted_message = (
        "内置选股任务已提交" if use_builtin else "AlphaSift 选股任务已提交"
    )
    task = task_queue.submit_background_task(
        run_screen,
        stock_code="alphasift_screen",
        stock_name=f"{request.strategy} / {request.market}",
        report_type=report_type,
        message=submitted_message,
        task_id=task_id,
        trace_id=task_id,
    )
    return AlphaSiftScreenAccepted(
        task_id=task.task_id,
        trace_id=task.trace_id or task.task_id,
        status=task.status.value if isinstance(task.status, QueueTaskStatus) else str(task.status),
        message=task.message or submitted_message,
        strategy=request.strategy,
        market=request.market,
        max_results=request.max_results,
        engine="builtin" if use_builtin else "external",
    )


@router.get("/screen/tasks/{task_id}", response_model=AlphaSiftScreenTaskStatus)
def alphasift_screen_task_status(task_id: str) -> AlphaSiftScreenTaskStatus:
    task = get_task_queue().get_task(task_id)
    if task is None or task.report_type not in (
        _BUILTIN_SCREEN_TASK_TYPE,
        _EXTERNAL_SCREEN_TASK_TYPE,
    ):
        raise _screening_task_not_found(task_id)

    result = task.result if task.status == QueueTaskStatus.COMPLETED and isinstance(task.result, dict) else None
    engine_value = "builtin" if task.report_type == _BUILTIN_SCREEN_TASK_TYPE else "external"
    return AlphaSiftScreenTaskStatus(
        task_id=task.task_id,
        trace_id=task.trace_id or task.task_id,
        status=task.status.value if isinstance(task.status, QueueTaskStatus) else str(task.status),
        progress=task.progress,
        message=task.message,
        error=task.error,
        result=result,
        engine=engine_value,
    )


@router.get("/screen/runs", response_model=BuiltinScreeningRunListResponse)
def builtin_screening_runs(
    limit: int = Query(20, ge=1, le=100),
    config: Config = Depends(get_config_dep),
) -> BuiltinScreeningRunListResponse:
    _ensure_builtin_enabled(config, allow_compat=True)
    try:
        runs = _builtin_service(config).list_runs(limit=limit)
    except Exception as exc:
        raise api_error(
            424,
            "builtin_screening_runs_failed",
            f"内置选股运行历史读取失败：{exc}",
        ) from exc
    return BuiltinScreeningRunListResponse(
        engine="builtin",
        total=len(runs),
        runs=[BuiltinScreeningRunPayload(**run) for run in runs],
    )


@router.get("/screen/runs/{run_id}", response_model=BuiltinScreeningRunPayload)
def builtin_screening_run_detail(
    run_id: str,
    config: Config = Depends(get_config_dep),
) -> BuiltinScreeningRunPayload:
    _ensure_builtin_enabled(config, allow_compat=True)
    try:
        run = _builtin_service(config).get_run(run_id)
    except Exception as exc:
        raise api_error(
            424,
            "builtin_screening_runs_failed",
            f"内置选股运行读取失败：{exc}",
        ) from exc
    if run is None:
        raise api_error(
            404,
            "screening_run_not_found",
            f"选股运行 {run_id} 不存在",
        )
    return BuiltinScreeningRunPayload(**run)


@router.post(
    "/screen/runs/{run_id}/promote",
    response_model=CandidatePromotionResponse,
    summary="晋升内置选股候选",
    description=(
        "把已持久化内置选股 run 的合格候选显式加入自选（watchlist）或提交"
        "现有分析任务（analysis）。服务端校验 run 资格与会话过期，以规范"
        "码匹配存储候选；页面提供的行情、风险标记或元数据不作为权限或资格"
        "依据。同一晋升操作最多产出一份报告，会话滚动后的旧运行不可晋升。"
    ),
)
def promote_screening_run(
    run_id: str,
    request: CandidatePromotionRequest,
    config: Config = Depends(get_config_dep),
    system_config: SystemConfigService = Depends(get_system_config_service),
) -> CandidatePromotionResponse:
    # 晋升写入口保持严格显式开关门（兼容回退只授权筛选与历史读取）。
    _ensure_builtin_enabled(config, allow_compat=False)
    # 共享 app 生命周期的 SystemConfigService：晋升的自选写入必须与
    # settings/watchlist 共享同一 ConfigManager 实例（同一把 mutation
    # lock 与版本 CAS 边界），per-request 新实例会绕开原子性契约。
    service = CandidatePromotionService(
        config, system_config_service=system_config
    )
    try:
        outcome = service.promote(
            run_id=run_id,
            action=request.action,
            codes=list(request.codes),
        )
    except ScreeningRunNotFoundError as exc:
        raise api_error(404, "screening_run_not_found", str(exc))
    except ScreeningRunExpiredError as exc:
        raise api_error(410, "screening_run_expired", str(exc))
    except PromotionLedgerUnavailableError as exc:
        raise api_error(503, "promotion_ledger_unavailable", str(exc))
    except ScreeningDisabledError as exc:
        raise api_error(403, "screening_builtin_disabled", str(exc))
    except ConfigConflictError as exc:
        # watchlist 合并重试耗尽：与 settings 一致的 409 契约（顶层字段）。
        raise HTTPException(
            status_code=409,
            detail={
                "error": "config_version_conflict",
                "message": "自选列表已被并发修改，请刷新后重试",
                "current_config_version": exc.current_version,
            },
        )
    return CandidatePromotionResponse(**outcome)


@router.post("/screen")
def alphasift_screen(
    request: AlphaSiftScreenRequest,
    http_request: Request,
    config: Config = Depends(get_config_dep),
) -> Any:
    resolved = compat.resolve_screening_engine(config)
    _ensure_rerank_target(request, resolved)
    if _resolved_engine(request, resolved) == "builtin":
        _ensure_builtin_request(request, resolved, config)
        try:
            result = _builtin_service(config).screen(
                max_results=request.max_results,
                strategy=request.strategy,
                compat_allowed=True,
                enable_model_rerank=request.enable_model_rerank,
            )
        except (ScreeningDisabledError, MarketDisabledError) as exc:
            raise api_error(
                403,
                "screening_market_disabled",
                f"当前部署未启用该市场的选股：{exc}",
            ) from exc
        except SnapshotClockUnqualifiedError as exc:
            raise api_error(
                424,
                "snapshot_clock_unqualified",
                f"快照供应商时钟不可确认，运行未产出候选：{exc}",
            ) from exc
        except Exception as exc:
            raise api_error(
                424,
                "builtin_screening_failed",
                f"内置选股运行失败：{exc}",
            ) from exc
        validated = BuiltinScreeningRunResultPayload(**result)
        return _project_builtin_result(validated.model_dump())
    return _service(config).screen(
        strategy=request.strategy,
        market=request.market,
        max_results=request.max_results,
    )
