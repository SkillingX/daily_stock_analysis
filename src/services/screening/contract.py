# -*- coding: utf-8 -*-
"""内置选股结果契约（三层防御 Layer 3）：同步响应、后台任务、持久化与
历史读回共用同一严格 Pydantic 模型；服务在存储与返回成功前先经本契约
验证，结构不合格的运行不落库、不表现为成功。
"""

from __future__ import annotations

from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.services.screening.legacy_strategies import STRATEGY_IDS

# 抓取/评估时点必须为带时区偏移的 ISO 8601 文本（读回保持时区）。
ISO_OFFSET_DATETIME_PATTERN = (
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)$"
)

_ISO_OFFSET_DATETIME = Annotated[str, Field(pattern=ISO_OFFSET_DATETIME_PATTERN)]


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
    """内置选股一次运行的结果（同步响应 / 后台任务 result / 持久化 result 同形）。

    ``snapshot_fetched_at`` 是抓取墙钟标签；``snapshot_as_of`` 是实际参与
    评估的冻结时钟（默认与抓取时点一致），持久化与重启复算以它为准，
    重放不得暗示另一个 now；``snapshot_observed_at`` 是供应商行级观测
    时钟，三者分开披露且都带时区偏移。
    """

    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    engine: Literal["builtin"]
    run_id: Annotated[str, Field(min_length=6, max_length=32)]
    # 策略域 = pinned 注册表（#180 dual_low 语义经同域保持）；用字段校验
    # 而非动态 Literal，保证类型检查器可静态分析。
    strategy: Annotated[str, Field(min_length=1, max_length=64)]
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
    snapshot_fetched_at: _ISO_OFFSET_DATETIME
    snapshot_as_of: _ISO_OFFSET_DATETIME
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
    # 日线硬过滤策略的富化披露（快照策略恒为 False/0/""，向后兼容缺省）。
    # daily_as_of 是已完成日线的截止交易日（冻结时钟推导），与快照会话日
    # session_date 分开；盘中运行时前者为上一交易日。
    daily_enriched: bool = False
    daily_enrich_count: Annotated[int, Field(ge=0)] = 0
    daily_source: Annotated[str, Field(max_length=200)] = ""
    daily_as_of: Annotated[str, Field(max_length=10, pattern=r"^(\d{4}-\d{2}-\d{2})?$")] = ""

    @field_validator("strategy")
    @classmethod
    def _strategy_in_registry(cls, value: str) -> str:
        if value not in STRATEGY_IDS:
            raise ValueError(f"未知内置选股策略: {value}")
        return value


class BuiltinScreeningRunPayload(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    run_id: Annotated[str, Field(min_length=6, max_length=32)]
    engine: Literal["builtin"]
    market: Literal["cn"]
    strategy: Annotated[str, Field(min_length=1, max_length=64)]
    strategy_version: Annotated[str, Field(min_length=1, max_length=16)]
    status: Literal["completed"]
    snapshot_source: Annotated[str, Field(min_length=1, max_length=32)]
    snapshot_as_of: _ISO_OFFSET_DATETIME
    snapshot_observed_at: Annotated[str, Field(max_length=64)]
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


class CandidatePromotionRequest(BaseModel):
    """POST /screen/runs/{run_id}/promote 请求（#181 候选晋升）。

    ``codes`` 为页面呈现的原始候选码；服务端只以存储的 run 候选做
    canonical 匹配，页面携带的行情、风险标记或元数据不作为权限或资格
    依据。单请求 distinct 规范码上限与现有分析准入一致（50）。
    """

    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    action: Literal["watchlist", "analysis"]
    codes: Annotated[
        List[Annotated[str, Field(min_length=1, max_length=32)]],
        Field(min_length=1, max_length=50),
    ]


class PromotionItemPayload(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    # code 为 canonical 形态：A 股候选规范形（6 位数字）或空串（畸形
    # 输入无法 canonical 化时逐码拒绝，保留 requested_code）——服务端
    # 在匹配前强制该形，保证响应契约有界。
    code: Annotated[str, Field(max_length=16)]
    requested_code: Annotated[str, Field(min_length=1, max_length=32)]
    status: Literal["added", "submitted", "duplicate", "already_promoted", "rejected"]
    task_id: Optional[str] = None
    existing_task_id: Optional[str] = None
    reason: Optional[Literal["not_in_run", "market_disabled", "invalid_code"]] = None


class CandidatePromotionResponse(BaseModel):
    """晋升逐码稳定结果：unlisted/过期/重复输入各自得到确定结局。"""

    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    run_id: Annotated[str, Field(min_length=6, max_length=32)]
    action: Literal["watchlist", "analysis"]
    session_date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    items: List[PromotionItemPayload] = Field(min_length=1)
    added_count: Annotated[int, Field(ge=0)]
    submitted_count: Annotated[int, Field(ge=0)]
    duplicate_count: Annotated[int, Field(ge=0)]
    already_promoted_count: Annotated[int, Field(ge=0)]
    rejected_count: Annotated[int, Field(ge=0)]
