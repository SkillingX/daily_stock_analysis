# -*- coding: utf-8 -*-
"""AlphaSift stock screening API routes."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from api.deps import get_config_dep
from api.v1.errors import api_error
from src.config import Config
from src.services.alphasift_service import AlphaSiftService
from src.core.market_policy import MarketDisabledError, require_market
from src.services.screening.builtin_engine import (
    ENGINE_ID,
    STRATEGY_ID,
    STRATEGY_MARKET,
    STRATEGY_VERSION,
    SnapshotClockUnqualifiedError,
)
from src.services.screening.service import (
    BuiltinScreeningService,
    ScreeningDisabledError,
)
from src.services.task_queue import TaskStatus as QueueTaskStatus
from src.services.task_queue import get_task_queue

router = APIRouter()

ScreeningEngine = Literal["external", "builtin"]
_BUILTIN_SCREEN_TASK_TYPE = "builtin_screening"
_EXTERNAL_SCREEN_TASK_TYPE = "alphasift_screen"


class AlphaSiftScreenRequest(BaseModel):
    market: str = Field("cn", min_length=1, max_length=16)
    strategy: str = Field("dual_low", min_length=1, max_length=64)
    # strict=True：拒绝 true/字符串等 lax 数字转换；JSON 整数不受影响。
    max_results: Annotated[int, Field(strict=True, ge=1, le=100)] = 20
    # engine=builtin 时走内置规则选股（显式启用路径）；默认保留外部 AlphaSift 行为。
    engine: ScreeningEngine = "external"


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


# 内置选股载荷：新增路径采用严格 Pydantic 契约（三层防御 Layer 3），
# 不沿袭外部 AlphaSift 路由的宽松风格；旧外部 payload 保持不变。
# 候选形状由 sync、background 与 persisted runs 三个入口共享。
class BuiltinScreeningCandidate(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    rank: Annotated[int, Field(ge=1)]
    code: Annotated[str, Field(pattern=r"^\d{6}$")]
    name: Annotated[str, Field(max_length=80)]
    screen_score: Annotated[float, Field(ge=0.0, le=100.0)]
    final_score: Annotated[float, Field(ge=0.0, le=100.0)]
    price: Optional[float] = None
    change_pct: Optional[float] = None
    amount: Optional[float] = None
    total_mv: Optional[float] = None
    turnover_rate: Optional[float] = None
    volume_ratio: Optional[float] = None
    pe_ttm: Optional[float] = None
    pb_ratio: Optional[float] = None
    industry: Annotated[str, Field(max_length=80)] = ""
    factor_scores: Dict[str, float]
    missing_factors: List[str] = Field(default_factory=list)
    reason: Annotated[str, Field(max_length=500)] = ""
    risk_level: Literal["low", "medium", "high", ""]
    risk_score: Annotated[float, Field(ge=0.0, le=100.0)]
    risk_penalty: Annotated[float, Field(ge=0.0)]
    risk_flags: List[str] = Field(default_factory=list)
    portfolio_penalty: Annotated[float, Field(ge=0.0)]
    portfolio_flags: List[str] = Field(default_factory=list)
    llm_ranked: Literal[False]


class BuiltinScreeningRunResultPayload(BaseModel):
    """内置选股一次运行的结果（同步响应 / 后台任务 result / 持久化 result 同形）。"""

    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    engine: Literal["builtin"]
    run_id: Annotated[str, Field(min_length=6, max_length=32)]
    strategy: Literal["dual_low"]
    strategy_version: Annotated[str, Field(min_length=1, max_length=16)]
    market: Literal["cn"]
    requested_max_results: Annotated[int, Field(strict=True, ge=1, le=100)]
    persisted: bool
    snapshot_count: Annotated[int, Field(ge=0)]
    eligible_count: Annotated[int, Field(ge=0)]
    after_filter_count: Annotated[int, Field(ge=0)]
    returned_count: Annotated[int, Field(ge=0)]
    funnel: List[Dict[str, Any]]
    filter_waterfall: List[Dict[str, Any]]
    qualification_counts: Dict[str, int]
    candidates: List[BuiltinScreeningCandidate]
    candidate_count: Annotated[int, Field(ge=0)]
    factor_data_coverage: Dict[str, int]
    snapshot_source: Annotated[str, Field(min_length=1, max_length=32)]
    snapshot_observed_at: Annotated[str, Field(max_length=64)]
    snapshot_fetched_at: Annotated[str, Field(min_length=10, max_length=64)]
    snapshot_phase: Annotated[str, Field(min_length=1, max_length=16)]
    session_date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    data_scope: Annotated[str, Field(min_length=1, max_length=1000)]
    effective_factor_weights: Dict[str, float]
    llm_ranked: Literal[False]
    ranking_mode: Literal["factor"]
    degradation: List[str]
    risk_enabled: bool
    portfolio_diversity_enabled: bool
    portfolio_concentration_notes: List[str]


class BuiltinScreeningRunPayload(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    run_id: Annotated[str, Field(min_length=6, max_length=32)]
    engine: Literal["builtin"]
    market: Literal["cn"]
    strategy: Annotated[str, Field(min_length=1, max_length=64)]
    strategy_version: Annotated[str, Field(min_length=1, max_length=16)]
    status: Literal["completed"]
    snapshot_source: Annotated[str, Field(min_length=1, max_length=32)]
    snapshot_as_of: Annotated[str, Field(min_length=10, max_length=64)]
    snapshot_phase: Annotated[str, Field(min_length=1, max_length=16)]
    session_date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    snapshot_count: Annotated[int, Field(ge=0)]
    eligible_count: Annotated[int, Field(ge=0)]
    after_filter_count: Annotated[int, Field(ge=0)]
    candidate_count: Annotated[int, Field(ge=0)]
    params: Dict[str, Any]
    result: BuiltinScreeningRunResultPayload
    created_at: Annotated[str, Field(min_length=10, max_length=64)]


class BuiltinScreeningRunListResponse(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    engine: Literal["builtin"]
    total: Annotated[int, Field(ge=0)]
    runs: List[BuiltinScreeningRunPayload]


def _service(config: Config) -> AlphaSiftService:
    return AlphaSiftService(config=config)


def _builtin_service(config: Config) -> BuiltinScreeningService:
    return BuiltinScreeningService(config)


def _ensure_builtin_enabled(config: Config) -> None:
    if not bool(getattr(config, "screening_builtin_enabled", False)):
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
    if request.strategy != STRATEGY_ID:
        raise api_error(
            422,
            "screening_builtin_invalid_target",
            f"内置选股当前仅提供 {STRATEGY_ID} 策略，收到 strategy={request.strategy}",
        )


def _ensure_builtin_request(request: AlphaSiftScreenRequest, config: Config) -> None:
    """builtin 请求前置校验：目标、启用开关与市场政策，先于取数与入队。"""
    _ensure_builtin_target(request)
    _ensure_builtin_enabled(config)
    try:
        require_market(STRATEGY_MARKET, config.enabled_markets)
    except MarketDisabledError as exc:
        raise api_error(
            403,
            "screening_market_disabled",
            f"当前部署未启用该市场的选股：{exc}",
        ) from exc


def _builtin_status_block(config: Config) -> Dict[str, Any]:
    return {
        "enabled": bool(getattr(config, "screening_builtin_enabled", False)),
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
    payload = _service(config).status()
    payload["builtin"] = _builtin_status_block(config)
    return payload


@router.get("/strategies")
def alphasift_strategies(
    request: Request,
    config: Config = Depends(get_config_dep),
) -> Dict[str, Any]:
    return _service(config).strategies()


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
    use_builtin = request.engine == "builtin"
    if use_builtin:
        _ensure_builtin_request(request, config)
    task_id = uuid.uuid4().hex
    task_queue = get_task_queue()

    def run_screen() -> Dict[str, Any]:
        if use_builtin:
            task_queue.update_task_progress(
                task_id,
                20,
                "正在执行内置规则选股（零生成调用）",
            )
            result = _builtin_service(config).screen(max_results=request.max_results)
            # 与同步路径共用同一严格结果模型先行验证；结构损坏的任务按
            # failed 落账，不产生 succeeded 的畸形结果。
            validated = BuiltinScreeningRunResultPayload(**result)
            task_queue.update_task_progress(
                task_id,
                90,
                f"选股已完成，正在整理 {validated.candidate_count} 条候选",
            )
            return validated.model_dump()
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
        engine=request.engine,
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
    _ensure_builtin_enabled(config)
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
    _ensure_builtin_enabled(config)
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


@router.post("/screen")
def alphasift_screen(
    request: AlphaSiftScreenRequest,
    http_request: Request,
    config: Config = Depends(get_config_dep),
) -> Any:
    if request.engine == "builtin":
        _ensure_builtin_request(request, config)
        try:
            result = _builtin_service(config).screen(max_results=request.max_results)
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
        return BuiltinScreeningRunResultPayload(**result)
    return _service(config).screen(
        strategy=request.strategy,
        market=request.market,
        max_results=request.max_results,
    )
