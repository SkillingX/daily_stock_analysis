# -*- coding: utf-8 -*-
"""深度投研双轨引擎 · 11 维度输出契约 + 护栏事件 + LR 标定表。

三层防御：
- Layer 3：本文件全部 Pydantic v2 契约（frozen + Field 范围约束），维度产出在
  编排器边界强制校验，畸形即维度降级重试；
- Layer 2：`src/deep_research_dims/guardrail.py` 与 `bayesian_dim.py` 的 icontract；
- Layer 1：全量类型注解。

设计来源：``docs/deep-research-dual-track-agent-requirements.md``（§4/§5.3/§5.4）。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import ClassVar, Annotated, Any, Dict, Iterable, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import to_json

from data_provider.cross_source_validator import AnchorQuality, AnchorReading

from src.schemas.bayesian_framework import BayesianFramework, EvidenceItem
from src.schemas.investment_conclusion import InvestmentConclusion
from src.schemas.report_schema import (
    DataPerspective,
    Intelligence,
    PhaseDecision,
    PositionStrategy,
    SniperPoints,
)
from src.schemas.research_framework import ResearchFramework
from data_provider.ifind_fundamental_adapter import (
    ConceptMembership,
    IfindShareholders,
    ProductSegments,
)
from src.schemas.supply_chain import SupplyChain
from src.schemas.value_scenarios import AnalystTarget, ValueScenarios


DimId = Literal[
    "signal",
    "data",
    "intel",
    "plan",
    "phase",
    "history",
    "six_dim",
    "bayesian",
    "conclusion",
    "supply_chain",
    "scenarios",
    "fundamental",
    "sector",
    "technical",
    "capital",
    "sentiment",
    "ownership",
    "us_china",
    "business",
]

DIM_IDS: tuple[str, ...] = (
    "signal",
    "data",
    "intel",
    "plan",
    "phase",
    "history",
    "six_dim",
    "bayesian",
    "conclusion",
    "supply_chain",
    "scenarios",
    "fundamental",
    "sector",
    "technical",
    "capital",
    "sentiment",
    "ownership",
    "us_china",
    "business",
)

# issue #64：本版退役维度。DIM_IDS 保留完整历史目录（旧报告解析/子报告切分仍
# 需要）；新报告的可执行范围是 ACTIVE_DIM_IDS（18 项），退役项不再执行、不产
# 生 skipped 占位，也不进入完成分母。
RETIRED_DIM_IDS: tuple[str, ...] = ("ownership",)

# 采纳边界的有界截断提示（orchestrator._bounded 追加）：不是日期或事实正文；渲染层
# 判定事件行是否已展示完整实质日期时把它排除在外。
TRUNCATION_NOTE = "（内容超长，已截断）"

ACTIVE_DIM_IDS: tuple[str, ...] = tuple(
    dim for dim in DIM_IDS if dim not in RETIRED_DIM_IDS
)


class RetiredDimRequestError(ValueError):
    """请求范围仅含本版已停用维度（受理/取数前拒绝，API 转 HTTP 400）。"""


def resolve_dim_selection(dims: Optional[Iterable[str]]) -> Optional[set[str]]:
    """API/服务/编排共用的维度范围解析（issue #64 冻结决策）。

    - None/空 → None（默认全量 = 当前 18 项，由编排器展开）；
    - 先校验未知 ID（ValueError → API 422），再剔除退役 ID；
    - 仅含退役 ID → RetiredDimRequestError（API 转 HTTP 400），不得过滤为
      空后按默认全量启动。

    入参立即物化为列表：调用方可传任意可迭代（含一次性迭代器），本函数两次
    遍历均安全。
    """
    if dims is None:
        return None
    items = list(dims)
    if not items:
        return None  # 空可迭代（含空生成器）与空列表同语义：默认全量
    unknown = [dim for dim in items if dim not in DIM_IDS]
    if unknown:
        raise ValueError(f"未知分析维度：{', '.join(unknown)}")
    kept = {dim for dim in items if dim not in RETIRED_DIM_IDS}
    if not kept:
        raise RetiredDimRequestError(
            f"该研究项本版已停用：{', '.join(RETIRED_DIM_IDS)}"
        )
    return kept

DimStatus = Literal["ok", "degraded", "skipped"]

Rating = Literal["买入", "增持", "中性", "减持"]
Confidence = Literal["高", "中", "低"]

# ---------------------------------------------------------------------------
# 通用信封 + 护栏事件
# ---------------------------------------------------------------------------


class RetainedEvidence(BaseModel):
    """A retrieved reference retained when model research could not finish."""

    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    tool: Annotated[str, Field(min_length=1, max_length=100)]
    title: Annotated[str, Field(min_length=1, max_length=300)]
    url: Annotated[str, Field(pattern=r"^https?://[^\s]+$", max_length=2000)]
    source: Annotated[str, Field(min_length=1, max_length=160)]
    snippet: Annotated[str, Field(max_length=1000)] = ""
    published_date: Annotated[str, Field(max_length=40)] = ""


class RetainedFact(BaseModel):
    """An acquired tool fact, separate from model scores and verified conclusions."""

    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    tool: Annotated[str, Field(min_length=1, max_length=100)]
    label: Annotated[str, Field(min_length=1, max_length=100)]
    value: Annotated[str, Field(min_length=1, max_length=300)]
    source: Annotated[str, Field(min_length=1, max_length=160)]
    period: Annotated[str, Field(max_length=80)] = ""
    unit: Annotated[str, Field(max_length=80)] = ""
    qualification: Annotated[str, Field(max_length=300)] = ""


class DimEnvelope(BaseModel):
    """每个维度产出的统一信封。"""

    model_config = ConfigDict(frozen=True)

    dim: DimId
    status: DimStatus = "ok"
    as_of: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    degraded_reason: Optional[str] = None
    retained_evidence: list[RetainedEvidence] = Field(default_factory=list)
    retained_facts: list[RetainedFact] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def skipped(self) -> bool:
        return self.status == "skipped"


class GuardrailEvent(BaseModel):
    """护栏触发事件（规则 id、维度、处置、理由），随报告持久化并下发前端。"""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    dim: str
    action: str
    reason: str


# ---------------------------------------------------------------------------
# 短线六件套
# ---------------------------------------------------------------------------


class SignalDim(DimEnvelope):
    """S1 信号：评级/目标价/置信度。由 S2+S3+L3 合成，护栏规则 7 裁决一致性。"""

    dim: Literal["signal"] = "signal"
    rating: Rating = "中性"
    target_price: Optional[float] = Field(None, gt=0)
    expected_value: Optional[float] = Field(None, gt=0)
    signal_type: str = ""
    confidence: Confidence = "中"
    one_sentence: str = ""
    narrative: str = ""


# issue #86：本报告实际采用的日线窗口溯源（同一共享帧的确定性事实）。
# 来源为空表示未取得日线；口径只在 iFinD 现金分红前复权窗口存在；
# 截止日是已采用 bar 的最后一日，不是阶段 0 装配时间或供应商 baseDate。
# 旧载荷缺字段解析为 None，不回填、不补查。三个新 I/O 字段严格校验
# （AGENTS §1.4 Layer 3）：来源非空非空白严格字符串、口径为受支持
# Literal、截止日为真实日历日期；既有旧字段的宽松语义不变。
DAILY_CASH_QFQ_MODE = "前复权(现金分红)"


def _validate_daily_as_of(value: Optional[str]) -> Optional[str]:
    if value is None:
        return value
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("daily_history_as_of must be YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("daily_history_as_of is not a real calendar date") from exc
    return value


class DataDim(DimEnvelope):
    """S2 数据透视：趋势/价格/量能，纯规则装配。"""

    dim: Literal["data"] = "data"
    perspective: Optional[DataPerspective] = None
    ma250_deviation_pct: Optional[float] = None
    distance_from_52w_high_pct: Optional[float] = None
    # 个股最新概念归属（issue #51）：阶段 0 已验证供应商结果的确定性采纳，
    # 不依赖模型复述；历史载荷缺该字段解析为 None，不触发任何补查。
    concept_membership: Optional[ConceptMembership] = None
    daily_history_source: Optional[Annotated[str, Field(strict=True, pattern=r"\S+")]] = None
    daily_price_mode: Optional[Literal["前复权(现金分红)"]] = None
    daily_history_as_of: Optional[Annotated[str, Field(strict=True)]] = None
    narrative: str = ""

    @field_validator("daily_history_as_of")
    @classmethod
    def _check_daily_as_of(cls, value: Optional[str]) -> Optional[str]:
        return _validate_daily_as_of(value)


class RootCause(BaseModel):
    """盘面根因四要素（段二数据源）。"""

    model_config = ConfigDict(frozen=True)

    event: str = ""
    mechanism: str = ""
    magnitude: str = ""
    persistence: str = ""


class EventPlan(BaseModel):
    """未来事件 + 事实性可能结果与研究核验/跟踪动作（段三/段五消息面数据源）。

    issue #68：plans 不再是交易预案——独立交易指令在采用边界拒绝，
    plans 只保留研究核验/跟踪动作，操作条件以报告规则作战计划为准。
    """

    model_config = ConfigDict(frozen=True)

    event: str = ""
    date: str = ""
    outcomes: List[str] = Field(default_factory=list)
    plans: List[str] = Field(default_factory=list)


class IntelDim(DimEnvelope):
    """S3 消息面（方案 v2.1 重定义）：探索型 Agent 三分区产出。

    三分区：情报摘要（含证据候选，供 L2 消费）/ 盘面根因四要素 /
    未来事件日历（可能结果 + 研究核验/跟踪动作）。
    """

    dim: Literal["intel"] = "intel"
    intelligence: Optional[Intelligence] = None
    evidence_items: List[EvidenceItem] = Field(default_factory=list)
    unverified_count: int = Field(0, ge=0)
    root_cause: Optional[RootCause] = None
    event_calendar: List[EventPlan] = Field(default_factory=list)
    # 解析层丢弃披露（条数上限超出部分）：随报告保存并在渲染展示，重读/下载可见
    truncation_notes: List[str] = Field(default_factory=list)
    narrative: str = ""


class PlanDim(DimEnvelope):
    """S4 作战计划：ATR 规则点位 + 风控仓位，LLM 仅叙述。"""

    dim: Literal["plan"] = "plan"
    sniper_points: Optional[SniperPoints] = None
    position_strategy: Optional[PositionStrategy] = None
    action_checklist: List[str] = Field(default_factory=list)
    atr14: Optional[float] = Field(None, gt=0)
    basis: str = ""
    narrative: str = ""


class PhaseDim(DimEnvelope):
    """S5 阶段决策：交易日历 + 盘中/盘后时段，纯规则。"""

    dim: Literal["phase"] = "phase"
    phase: Optional[PhaseDecision] = None
    trading_day: bool = True
    narrative: str = ""


class HistoryRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    report_id: str
    created_at: str
    rating_hint: str = ""
    one_sentence: str = ""


class HistoryDim(DimEnvelope):
    """S6 历史对比：历次报告观点与漂移标记，纯规则。"""

    dim: Literal["history"] = "history"
    rows: List[HistoryRow] = Field(default_factory=list)
    drift_flags: List[str] = Field(default_factory=list)
    narrative: str = ""


# ---------------------------------------------------------------------------
# 长线五段式
# ---------------------------------------------------------------------------


class SixDimDim(DimEnvelope):
    """L1 六维评分：scoring 引擎规则分 + LLM 主观键值（basis 标注）。"""

    dim: Literal["six_dim"] = "six_dim"
    framework: Optional[ResearchFramework] = None
    scoring_version: str = "v1"
    warnings: List[str] = Field(default_factory=list)
    narrative: str = ""


class BayesianDim(DimEnvelope):
    """L2 贝叶斯：先验（六维映射）→ 证据 LR（标定表校验）→ 后验。"""

    dim: Literal["bayesian"] = "bayesian"
    bayesian: Optional[BayesianFramework] = None
    evidence_rejected: List[str] = Field(default_factory=list)
    market_implied_basis: str = "industry_baseline"
    narrative: str = ""


class ConclusionDim(DimEnvelope):
    """L3 投资结论：六维+贝叶斯+数据/情报合成，护栏规则 2/3 降级。"""

    dim: Literal["conclusion"] = "conclusion"
    conclusion: Optional[InvestmentConclusion] = None
    rationale: str = ""
    narrative: str = ""


class SupplyChainDim(DimEnvelope):
    """L4 产业链：探索型 Agent（公开双源校验已随 issue #45 退役）。"""

    dim: Literal["supply_chain"] = "supply_chain"
    supply_chain: Optional[SupplyChain] = None
    verification_status: str = "not_applicable"
    narrative: str = ""


class ScenariosDim(DimEnvelope):
    """L5 情景：概率和=100% 机器校验 + EV 强制计算 + 估值口径声明。"""

    dim: Literal["scenarios"] = "scenarios"
    scenarios: Optional[ValueScenarios] = None
    probability_sum: float = Field(0.0, ge=0, le=2)
    expected_value: Optional[float] = Field(None, gt=0)
    valuation_basis: Literal["PE_TTM", "PB", "PS", "analyst_consensus", "none"] = "none"
    analyst_target: Optional[AnalystTarget] = None
    target_price: Optional[float] = Field(None, gt=0)
    current_pe_ttm: Optional[float] = None
    # 时间层级路径（段三）：每周期一句"条件→目标位"，由 LLM 生成机器不背书数字
    time_paths: Dict[str, str] = Field(default_factory=dict)
    narrative: str = ""


class FinancialFieldQuality(BaseModel):
    """Read-only projection of the context's adopted field evidence."""
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    reading: Optional[AnchorReading] = None
    quality: AnchorQuality = Field(default_factory=AnchorQuality)
    rule_eligible: bool = False
    input_reasons: tuple[str, ...] = ()
    selection_reason: str = "unknown"
    comparison_readings: tuple[AnchorReading, ...] = ()
    source_errors: tuple[str, ...] = ()


class FinancialDataQuality(BaseModel):
    """Acquisition, rule usability and participating components have distinct meanings."""
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    state: Literal["none", "partial", "complete"]
    obtained_count: Annotated[int, Field(ge=0, le=6)]
    rule_usable_count: Annotated[int, Field(ge=0, le=6)]
    health_components: Annotated[int, Field(ge=0, le=5)]
    fields: dict[str, FinancialFieldQuality] = Field(default_factory=dict)
    warnings: tuple[str, ...] = ()


class FundamentalDim(DimEnvelope):
    """F1 财务与基本面（方案 v2.1 新增）：盈利/成长/安全/估值四框架详表。

    数据消费 fundamental_context 的 valuation/growth/institution 块；
    缺数据项按打分纪律记缺口，不编分。
    """

    dim: Literal["fundamental"] = "fundamental"
    data_quality: Optional[FinancialDataQuality] = None
    financial_snapshot: dict[str, FinancialFieldQuality] = Field(default_factory=dict)
    profitability: Dict[str, Any] = Field(default_factory=dict)
    growth_quality: Dict[str, Any] = Field(default_factory=dict)
    financial_safety: Dict[str, Any] = Field(default_factory=dict)
    valuation_detail: Dict[str, Any] = Field(default_factory=dict)
    data_gaps: List[str] = Field(default_factory=list)
    health_score: Optional[float] = Field(None, ge=0, le=100)
    narrative: str = ""


class SectorDim(DimEnvelope):
    """F2 板块分析（方案 v2.1 新增）：政策倾向/行业基率/板块地位/景气。"""

    dim: Literal["sector"] = "sector"
    sector_hint: str = ""
    policy_lean: Optional[str] = None  # supportive / neutral / restrictive
    base_rate: Optional[float] = Field(None, ge=0, le=1)
    base_rate_basis: str = ""
    rankings: Dict[str, Any] = Field(default_factory=dict)
    data_gaps: List[str] = Field(default_factory=list)
    sector_score: Optional[float] = Field(None, ge=0, le=100)
    narrative: str = ""


class TechnicalDim(DimEnvelope):
    """技术研究员：缠论结构 + 支撑压力 + MACD/RSI/波浪。"""

    dim: Literal["technical"] = "technical"
    chanlun_summary: str = ""
    support: Optional[float] = None
    resistance: Optional[float] = None
    indicator_summary: str = ""
    wave_note: str = ""
    score: Optional[float] = Field(None, ge=0, le=100)
    basis: str = ""
    narrative: str = ""


class CapitalAdoptionEvidence(BaseModel):
    """资金评分采纳边界的最小脱敏证据（issue #71）。

    仅形状级事实：字段存在性、JSON 产物的声明类型白名单（归一覆写前捕获）、
    归一后评分的有限性与采纳门裁决枚举。不含原始模型回复/prompt/分值内容，
    无动态键转储（模型不可借输出键注入证据字段）；strict + frozen + 字段封闭，
    未知键与可矫正类型（如 1/"yes" 冒充布尔）在边界被拒。判定顺序与
    explore_agents 采纳分支严格对应：缺失/布尔/类型错/非有限 → 无分析正文；
    评分范围不作重复校验（CapitalDim 契约为唯一范围权威，越界载荷走既有
    契约硬拒绝路径，本证据不扩大失败持久化）。``contract_rejected`` 仅由
    capital 解析窄边界在契约硬拒绝后回写（证据不得在维度被契约拒绝时仍宣称
    adopted），采纳门本身不产出该值。
    """

    model_config = ConfigDict(
        strict=True, frozen=True, validate_assignment=True, extra="forbid"
    )
    outcome: Literal[
        "adopted",
        "score_missing",
        "score_bool",
        "score_invalid",
        "score_nonfinite",
        "analysis_empty",
        "contract_rejected",
    ]
    flow_score_present: bool
    flow_score_declared_type: Literal[
        "absent", "NoneType", "bool", "int", "float", "str", "dict", "list", "other"
    ]
    flow_score_finite: Optional[bool] = None
    analysis_present: bool
    analysis_source: Optional[Literal["narrative", "flow_summary"]] = None


class CapitalDim(DimEnvelope):
    """资金研究员：资金流向（issue #64 起机构侧退役，资金流独立完成）。"""

    dim: Literal["capital"] = "capital"
    flow_summary: str = ""
    flow_score: Optional[float] = Field(None, ge=0, le=100)
    institution_summary: str = ""
    institution_score: Optional[float] = Field(None, ge=0, le=100)
    score: Optional[float] = Field(None, ge=0, le=100)
    # issue #64：三窗口实际共同截至日（允许范围内的 T-1 须展示真实日期）与保存
    # 时的预期最新已收盘日，供缓存采用边界校验与展示口径一致。
    as_of_date: Annotated[str, Field(max_length=10)] = ""
    expected_date: Annotated[str, Field(max_length=10)] = ""
    narrative: str = ""
    # issue #71：模型分析未形成可用评分/正文时的最小脱敏证据（存在性/声明类型/
    # 有限性/裁决枚举；不含原始回复文本，无动态键转储），随 typed dim 保存/历史
    # 链路持久化，供失败定位与回放；不改变完成门。历史载荷缺该字段解析为 None。
    adoption_evidence: Optional[CapitalAdoptionEvidence] = None

    @model_validator(mode="before")
    @classmethod
    def _parse_adoption_evidence_json(cls, value: Any) -> Any:
        """把既有适配边界序列化成字符串的采纳证据在契约边界解析回 dict。"""
        # 解析失败原样保留，交字段校验拒绝。
        if isinstance(value, dict):
            raw = value.get("adoption_evidence")
            if isinstance(raw, str):
                try:
                    return {**value, "adoption_evidence": json.loads(raw)}
                except ValueError:
                    return value
        return value


class SentimentDim(DimEnvelope):
    """情绪研究员：机构评价（社区评价已随 issue #46 退休）。"""

    dim: Literal["sentiment"] = "sentiment"
    institute_view: str = ""
    institute_score: Optional[float] = Field(None, ge=0, le=100)
    score: Optional[float] = Field(None, ge=0, le=100)
    narrative: str = ""


class HolderInfo(BaseModel):
    """Named ownership evidence with its original detail and source."""
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    # 空对象/缺名字条目被填入的占位名；适配层用它识别“无实质内容的记录”。
    PLACEHOLDER_NAME: ClassVar[str] = "资料缺失"
    name: str = Field(min_length=1)
    source: Optional[str] = None
    detail: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def parse_report_entry(cls, value: Any) -> Any:
        import ast
        if isinstance(value, str):
            value = {"name": value}
        if not isinstance(value, dict):
            return value
        data = dict(value)
        name = data.get("name")
        if isinstance(name, str) and name.lstrip().startswith("{"):
            try:
                recovered = ast.literal_eval(name)
            except (ValueError, SyntaxError, RecursionError):
                recovered = None
            if isinstance(recovered, dict):
                data = {**recovered, **{key: item for key, item in data.items() if key != "name" and item is not None}}
        title = data.get("name") or data.get("holder_name") or data.get("title") or data.get("rank_or_note") or data.get("role") or cls.PLACEHOLDER_NAME
        parts = [str(data[key]) for key in ("date", "type", "detail", "description", "change", "position", "holding_ratio", "shares") if data.get(key) is not None]
        return {"name": title, "source": data.get("source"), "detail": "；".join(parts) or None}


class OwnershipDim(DimEnvelope):
    """股权高管研究员：实控人/十大股东/高管背景与变动（同花顺数据源）。"""

    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)

    dim: Literal["ownership"] = "ownership"
    controller: str = ""
    top_holders: List[HolderInfo] = Field(default_factory=list)
    shareholder_details: IfindShareholders | None = None
    executives: List[HolderInfo] = Field(default_factory=list)
    recent_changes: List[HolderInfo] = Field(default_factory=list)
    # None is an older/unclassified assessment; [] explicitly confirms core coverage.
    core_data_gaps: list[Annotated[str, Field(min_length=1)]] | None = None
    data_gaps: List[str] = Field(default_factory=list)
    score: Optional[float] = Field(None, ge=0, le=100)
    narrative: str = ""


class BusinessDim(DimEnvelope):
    """基本面研究员（业务画像）：经营模式/主营产品/竞争地位/与大盘和龙头对比。

    四字段为结构化 Dict（SCHEMA_VERSION 6 定稿）：研究员 LLM 输出 dict 经
    generic_parse 原样放行；渲染层 cn 过滤器递归中文化，杜绝 JSON 裸奔。
    """

    dim: Literal["business"] = "business"
    business_model: Dict[str, Any] = Field(default_factory=dict)
    main_products: Dict[str, Any] = Field(default_factory=dict)
    product_segments: ProductSegments | None = None
    competitive_position: Dict[str, Any] = Field(default_factory=dict)
    vs_market_leader: Dict[str, Any] = Field(default_factory=dict)
    score: Optional[float] = Field(None, ge=0, le=100)
    data_gaps: List[str] = Field(default_factory=list)
    narrative: str = ""


class UsChinaDim(DimEnvelope):
    """中美竞争研究员：适用性/双链位置/出口管制/制裁风险/替代进度。"""

    dim: Literal["us_china"] = "us_china"
    applicability: str = ""
    role_cn: str = ""
    role_us: str = ""
    export_control: str = ""
    sanction_risk: str = ""
    substitution: str = ""
    score: Optional[float] = Field(None, ge=0, le=100)
    narrative: str = ""


DIM_MODELS: Dict[str, type[DimEnvelope]] = {
    "signal": SignalDim,
    "data": DataDim,
    "intel": IntelDim,
    "plan": PlanDim,
    "phase": PhaseDim,
    "history": HistoryDim,
    "six_dim": SixDimDim,
    "bayesian": BayesianDim,
    "conclusion": ConclusionDim,
    "supply_chain": SupplyChainDim,
    "scenarios": ScenariosDim,
    "fundamental": FundamentalDim,
    "sector": SectorDim,
    "technical": TechnicalDim,
    "capital": CapitalDim,
    "sentiment": SentimentDim,
    "ownership": OwnershipDim,
    "us_china": UsChinaDim,
    "business": BusinessDim,
}


def parse_dim(dim: str, payload: Dict[str, Any]) -> DimEnvelope:
    """按维度 id 解析契约（编排器边界统一入口）。"""
    model = DIM_MODELS.get(dim)
    if model is None:
        raise ValueError(f"未知维度: {dim}")
    return model.model_validate_json(to_json(payload)) if dim in {"fundamental", "business", "ownership"} else model.model_validate(payload)


# ---------------------------------------------------------------------------
# LR 标定表（§5.4-2：EvidenceItem.lr 的允许区间，机器校验越界即打回）
# ---------------------------------------------------------------------------

LR_RANGES: Dict[str, tuple[float, float]] = {
    "strong_positive": (2.0, 5.0),
    "weak_positive": (1.2, 2.0),
    "neutral": (0.9, 1.1),
    "weak_negative": (0.5, 0.9),
    "strong_negative": (0.2, 0.5),
}
