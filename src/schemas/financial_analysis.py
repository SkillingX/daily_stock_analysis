# -*- coding: utf-8 -*-
"""财务分析模块 Pydantic v2 Schema（Layer 3 三层防御）。

对齐 `src/schemas/sector_analysis.py` 的「strict + frozen + validate-on-assign +
extra='forbid'」基类约定。

字段约束原则：
- Literal 用于有限枚举（status / 通用 band 文案）
- Field(ge/le/min_length/max_length) 用于数值范围和字符串长度
- extra='forbid' 防止未知字段污染；frozen=True 防止下游误改
- 财务字段（如 health_score）必须在 [0, 100]，与 icontract Layer 2 重复校验一次
  （不算重复 — 见 docs/type-contract-data-defense.md 第 3 节）
"""

from __future__ import annotations

from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from src.schemas.deep_research_dims import FinancialFieldQuality


# ---------------------------------------------------------------------------
# 基类
# ---------------------------------------------------------------------------

class _StrictBase(BaseModel):
    """财务分析所有 schema 的基类。"""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        validate_assignment=True,
        extra="forbid",
    )


# ---------------------------------------------------------------------------
# Literal 枚举
# ---------------------------------------------------------------------------

GenerateStatus = Literal["success", "partial", "failed", "already_exists"]
"""success 为完整报告；partial 保留缺口；failed 为生成/落库失败；already_exists 为复用完整报告。"""


# ---------------------------------------------------------------------------
# 四维度子结构
# ---------------------------------------------------------------------------

class FinancialDimension(_StrictBase):
    """单个维度（盈利/成长/安全/估值）的评分 + 标签。"""

    score: Optional[Annotated[float, Field(ge=0.0, le=100.0)]]
    label: Annotated[str, Field(min_length=1, max_length=200)]


class FinancialDims(_StrictBase):
    """四维度分项。"""

    profit: FinancialDimension
    growth: FinancialDimension
    safety: FinancialDimension
    valuation: FinancialDimension


class FinancialValuation(_StrictBase):
    """估值子结构（PE TTM / PB MRQ + 事实呈现；v3 起无评级分，issue #109）。"""

    pe_ttm: Optional[float] = None
    pe_disp: Optional[Annotated[str, Field(max_length=32)]] = None
    pb: Optional[float] = None
    pb_disp: Optional[Annotated[str, Field(max_length=32)]] = None
    summary: Annotated[str, Field(min_length=1, max_length=200)]
    score: Optional[Annotated[float, Field(ge=0.0, le=100.0)]] = None
    observed_at: Optional[Annotated[str, Field(max_length=32)]] = None
    """PE（TTM）读数的实际观测日（合格证据缺失时 None，不代用 PB 日期）。"""
    pb_observed_at: Optional[Annotated[str, Field(max_length=32)]] = None
    """PB 读数的实际观测日（合格证据缺失时 None，不代用 PE 日期）。"""
    note: Optional[Annotated[str, Field(max_length=300)]] = None
    """PE/PB 不适用或缺口原因（估值节说明；无缺口时 None）。"""


class FinancialQuarterlyRow(_StrictBase):
    """季报对比行（service 预计算展示串；缺项为 None 由模板渲染破折号）。"""

    item: Annotated[str, Field(min_length=1, max_length=64)]
    current: Optional[Annotated[str, Field(min_length=1, max_length=64)]] = None
    comparison: Optional[Annotated[str, Field(min_length=1, max_length=64)]] = None
    change: Optional[Annotated[str, Field(min_length=1, max_length=96)]] = None


class FinancialQuarterlySlot(_StrictBase):
    """季报期次采集证据（真实渠道与已验证披露日；#110 修订）。"""

    role: Literal["locked", "prior_ytd", "prior_year_end"]
    period: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    channel: Literal["http", "mcp", "http+mcp"]
    disclosed_at: Optional[Annotated[str, Field(max_length=32)]] = None
    """该期已验证的实际披露日（无合格披露证据时 None，不代拟）。"""
    fallback_reason: Optional[Annotated[str, Field(max_length=64)]] = None
    """采用 MCP 读数时标准 API 的脱敏缺口或失败原因。"""


class FinancialQuarterlyField(_StrictBase):
    """标准 API 或 MCP 实际采用字段的逐值证据。"""

    slot: Literal["locked", "prior_ytd", "prior_year_end"]
    field: Annotated[str, Field(min_length=1, max_length=32)]
    channel: Literal["http", "mcp"]
    period: Optional[Annotated[str, Field(max_length=32)]] = None
    period_basis: Optional[Literal["annual", "YTD"]] = None
    unit: Optional[Annotated[str, Field(max_length=32)]] = None
    currency: Optional[Literal["CNY"]] = None
    value: Optional[float] = None
    """实际读数值（含营业成本等无展示键字段；None=无读数）。"""
    statement_scope: Optional[Literal["consolidated", "parent"]] = None
    adjustment: Optional[Literal["restated", "unadjusted"]] = None
    disclosed_at: Optional[Annotated[str, Field(max_length=32)]] = None
    raw_indicator: Optional[Annotated[str, Field(max_length=128)]] = None
    """供应商实际指标标识（MCP 原列名；HTTP 用请求指标名，无读数为 None）。"""


class FinancialQuarterly(_StrictBase):
    """最新已披露季报对比视图（v4 起；issue #110）。

    展示串为 service 以 Decimal 预计算的最终形态（原值元/同比百分比/口径差）；
    渠道与补缺证据以列表承载（``slot:field`` 形态）。无锁定季报时整个视图为
    None（历史报告原样）。
    """

    period: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    """锁定季报期（YYYY-MM-DD，已证实披露）。"""
    label: Annotated[str, Field(min_length=1, max_length=32)]
    disclosed_at: Optional[Annotated[str, Field(max_length=32)]] = None
    period_basis: Optional[Literal["annual", "YTD"]] = None
    statement_scope: Optional[Literal["consolidated", "parent"]] = None
    adjustment: Optional[Literal["restated", "unadjusted"]] = None
    read_channel: Optional[Literal["http", "mcp", "http+mcp"]] = None
    """季报组实际读取渠道（按已选定 slot 的实际接受字段渠道派生；
    http/mcp/http+mcp，无合格 slot 为 None）。"""
    unconfirmed_note: Optional[Annotated[str, Field(max_length=200)]] = None
    """旧版的财期提示。当前报告直接展示所用财期和披露日。"""
    rows: List[FinancialQuarterlyRow] = Field(default_factory=list, max_length=16)
    slots: List[FinancialQuarterlySlot] = Field(default_factory=list, max_length=8)
    """各期次采集证据（本期/上年同期/上年末的真实渠道与披露日）。"""
    field_evidence: List[FinancialQuarterlyField] = Field(default_factory=list, max_length=48)
    """两个渠道的实际采用值，包含用于计算的营业成本。"""
    notes: List[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=10,
    )
    mcp_filled: List[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list, max_length=24,
    )
    """MCP 补缺字段（``slot:field``；同报告期、同口径、披露日已证实）。"""
    cross_checked: List[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list, max_length=24,
    )
    """与标准 API 一致的重合字段（同源核对，同一资格门通过；非独立核验）。"""


class FinancialAnalysis(_StrictBase):
    """_score_dims 返回字典的 Pydantic 契约。

    字段名与 service 实际一致（dims / health_score / gaps / years / rev_yoy /
    np_yoy / scissors / cash_quality / ocf / np / valuation）。
    """

    # issue #86：契约串新增 `-ifind-daily-cashqfq-v1` 日线段（ENABLE_IFIND_MCP 下），
    # 旧成功报告不沿用新日线窗口；历史段顺序保持兼容读取。
    data_contract: Annotated[str, Field(pattern=(
        r"^(legacy|choice-v[0-9]+(?:-ifind-financial-v[0-9]+)?(?:-primary-ifind-v[0-9]+)?"
        r"(?:-ifind-daily-cashqfq-v[0-9]+)?(?:-http-fin-v1)?"
        r"(?:-detail1-[0-9]{8}-r[01])?(?:-profile1-(?:[0-9]{8}|unknown))?)$"
    ))] = "legacy"
    financial_snapshot: dict[str, FinancialFieldQuality] = Field(default_factory=dict)
    verification_errors: list[str] = Field(default_factory=list)
    analysis_version: Annotated[int, Field(ge=1)] = 1
    dims: Dict[Annotated[str, Field(min_length=1, max_length=32)], FinancialDimension]
    """服务实际键：profitability / growth / safety / valuation（用 dict 接收，避开字段名漂移）。"""
    health_score: Optional[Annotated[float, Field(ge=0.0, le=100.0)]]
    completeness: Optional[Literal["complete", "partial"]] = None
    """年报证据完整性统一判定（v3 起承载报告状态与同日复用；旧版本 None）。"""
    annual_source: Optional[Annotated[str, Field(max_length=16)]] = None
    """年报实际采用来源（ifind / choice / legacy；证据呈现用）。"""
    annual_routing: Optional[Annotated[str, Field(max_length=16)]] = None
    """最小路由资格（ifind / choice / legacy；同日复用隔离依据）。"""
    annual_fallback_reason: Optional[Annotated[str, Field(max_length=300)]] = None
    """iFinD 整组回退 Choice 的脱敏原因（未回退时 None）。"""
    listed_at: Optional[Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]] = None
    """同证券经 iFinD 标准 API 核实的首次上市日。"""
    pending_annual_year: Optional[Annotated[int, Field(ge=1900, le=9999)]] = None
    no_expected_years: bool = False
    """首次上市前已结束目前所有年度的常规披露窗口。"""
    quarterly: Optional[FinancialQuarterly] = None
    """最新已披露季报对比视图（v4 起；无锁定季报时 None，历史报告保持原样）。"""
    gaps: List[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list,
        max_length=20,
    )
    years: List[Dict[str, Any]] = Field(default_factory=list, max_length=20)
    rev_yoy: Optional[float] = None
    np_yoy: Optional[float] = None
    scissors: Optional[float] = None
    cash_quality: Optional[Annotated[float, Field(allow_inf_nan=False)]] = None
    """OCF/归母净利比率；低利润基数下可大于 10，范围不作人为截断。"""
    gm_trend_note: Optional[Annotated[str, Field(max_length=64)]] = None
    """毛利率趋势事实呈现（service 预计算；仅相邻同口径年比较，否则不比较）。"""
    ocf: Optional[float] = None
    np: Optional[float] = None
    # 预格式化字符串（模板渲染用，避开 |format() 与 % 冲突）
    rev_yoy_fmt: Optional[Annotated[str, Field(max_length=16)]] = None
    np_yoy_fmt: Optional[Annotated[str, Field(max_length=16)]] = None
    scissors_fmt: Optional[Annotated[str, Field(max_length=16)]] = None
    valuation: FinancialValuation


# ---------------------------------------------------------------------------
# API I/O 边界
# ---------------------------------------------------------------------------

class FinancialAnalysisRequest(_StrictBase):
    """POST /api/v1/financial-analysis/generate 请求体。"""

    stock_code: Annotated[str, Field(min_length=6, max_length=6, pattern=r"^\d{6}$")]
    stock_name: Optional[Annotated[str, Field(max_length=64)]] = None


class FinancialAnalysisGenerateResponse(_StrictBase):
    """POST /api/v1/financial-analysis/generate 响应。"""

    report_id: Optional[Annotated[str, Field(min_length=1, max_length=32)]] = None
    """None 表示生成或落库失败（status='failed'）。"""
    stock_code: Annotated[str, Field(min_length=6, max_length=6, pattern=r"^\d{6}$")]
    stock_name: Annotated[str, Field(min_length=1, max_length=64)]
    status: GenerateStatus
    markdown: Annotated[str, Field(min_length=1)]
    analysis: FinancialAnalysis


class FinancialAnalysisReportItem(_StrictBase):
    """报告元数据（list 端点 / 详情端点通用）。"""

    id: Annotated[str, Field(min_length=1, max_length=32)]
    stock_code: Annotated[str, Field(min_length=6, max_length=6, pattern=r"^\d{6}$")]
    stock_name: Optional[Annotated[str, Field(max_length=64)]] = None
    created_at: Annotated[str, Field(min_length=10, max_length=32)]
    """ISO 8601 datetime 字符串。"""
    md_path: Optional[Annotated[str, Field(min_length=1, max_length=512)]] = None
    health_score: Optional[Annotated[float, Field(ge=0.0, le=100.0)]]
    analysis_json: Optional[Dict[str, Any]] = Field(default=None)
    markdown: Optional[Annotated[str, Field(min_length=1)]] = None
    """markdown 全文：详情端点从 md_path 读取后填充；列表端点 None。"""


class FinancialAnalysisListResponse(_StrictBase):
    """GET /api/v1/financial-analysis/reports 响应。"""

    success: bool = True
    data: List[FinancialAnalysisReportItem] = Field(default_factory=list, max_length=200)
    total: Annotated[int, Field(ge=0)]


class FinancialAnalysisDetailResponse(_StrictBase):
    """GET /api/v1/financial-analysis/reports/{id} 响应。"""

    success: bool = True
    data: FinancialAnalysisReportItem


class FinancialAnalysisDeleteResponse(_StrictBase):
    """DELETE /api/v1/financial-analysis/reports/{id} 响应。"""

    success: bool = True
    deleted: Annotated[str, Field(min_length=1, max_length=32)]
