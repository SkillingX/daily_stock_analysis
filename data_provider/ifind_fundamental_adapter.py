# -*- coding: utf-8 -*-
"""iFinD MCP adapter: bounded calls and evidence-preserving table mapping.
Choice uses one financial batch; legacy single-anchor/series interfaces remain available.
"""

from __future__ import annotations

import asyncio
from time import monotonic
import json
import logging
import os
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal, DecimalException
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from icontract import ensure
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple

from .cross_source_validator import SourceReadError, source_failure_reason, AnchorReading, PeriodBasis, caliber_from_label, normalize_anchor_value, observation_time_from_fields, reading_input_reasons, report_period_from_fields, select_report_period, normalize_report_period

logger = logging.getLogger(__name__)

# iFinD 锚点 → (tool, query 模板, 表头关键词列表)
# Phase 0 实测：自然语言 query + Markdown 表格返回，单位换算由 _safe_float 处理
_IFIND_ANCHOR_QUERIES: Dict[str, Tuple[str, str, List[str]]] = {
    "current_price": ("get_stock_info", "{code} 收盘价", ["收盘价"]),
    "pe_ratio": (
        "get_stock_info",
        "{code} 市盈率PE TTM",
        ["市盈率(PE,TTM)", "市盈率PE(TTM)"],
    ),
    "pb_ratio": (
        "get_stock_info",
        "{code} 市净率PB",
        ["市净率(PB,最新)", "市净率PB(最新)"],
    ),
    "total_mv": ("get_stock_info", "{code} 总市值", ["总市值（单位：元）", "总市值"]),
    "circ_mv": (
        "get_stock_info",
        "{code} 流通市值",
        ["流通市值（单位：元）", "流通市值"],
    ),
    "revenue": (
        "get_stock_financials",
        "{code} {period} 营业收入",
        ["营业收入（单位：元）", "营业收入"],
    ),
    "net_profit": (
        "get_stock_financials",
        "{code} {period} 归属于母公司所有者的净利润",
        ["归属于母公司所有者的净利润（单位：元）", "归属于母公司所有者的净利润"],
    ),
    "roe": (
        "get_stock_financials",
        "{code} {period} 净资产收益率ROE",
        [
            "净资产收益率ROE（单位：%）",
            "净资产收益率ROE(加权,公布值)（单位：%）",
            "净资产收益率ROE(加权,公布值)",
            "净资产收益率ROE",
        ],
    ),
    # 毛利率 / 营收同比：与 MX 互补，给 growth 块提供第二源（best-effort，受 period 影响）
    "gross_margin": (
        "get_stock_financials",
        "{code} {period} 销售毛利率",
        ["销售毛利率（单位：%）", "销售毛利率", "毛利率"],
    ),
    "revenue_yoy": (
        "get_stock_financials",
        "{code} {period} 营业收入同比增长率",
        [
            "营业收入(同比增长率)",
            "营业收入同比增长率（单位：%）",
            "营业收入同比增长率",
            "营业收入同比增长",
            "营收同比增长",
        ],
    ),
    "net_profit_yoy": (
        "get_stock_financials",
        "{code} {period} 净利润同比",
        [
            "归属母公司股东的净利润(同比增长率)（单位：%）",
            "归属母公司股东的净利润(同比增长率)",
            "净利润(同比增长率)（单位：%）",
            "净利润(同比增长率)",
        ],
    ),
    "margin_balance": (
        "get_stock_performance",
        "{code} 融资余额",
        ["融资余额（单位：元）", "融资余额"],
    ),
    # 主力净流入：「股」单位量级异常（Phase 0：-37631 股 vs MX -8.699亿），
    # direction 验证可参考方向一致性，量级比对仅供参考
    "main_inflow": (
        "get_stock_performance",
        "{code} 主力净流入额",
        [
            "主力净流入额（单位：万元）",
            "主力净流入额（单位：元）",
            "主力净流入额",
            "主力净流入量（单位：股）",
        ],
    ),
}
_PERIOD_FIELDS = {
    "revenue",
    "net_profit",
    "roe",
    "gross_margin",
    "revenue_yoy",
    "net_profit_yoy",
    # issue #71：资产负债与六项财务同一锚点解析/资格层；期间与单季列语义一致。
    "assets",
    "liabilities",
    # issue #110 季报专项新增字段（增量）：期间/基数/单季列排除与六项同语义；
    # 共享快照默认问句与字段集不含这两个字段，行为不受影响。
    "op_cash_flow",
    "operating_cost",
}
# issue #71：资产负债列关键词，与六项财务共用 _parse_ifind_response 单列解析。
_BALANCE_FIELD_KEYWORDS: Dict[str, List[str]] = {
    "assets": ["资产总计（单位：元）", "资产总计"],
    "liabilities": ["负债合计（单位：元）", "负债合计"],
}
# issue #110：季报专项 MCP 批次字段关键词（显式期；问句只含季度组所需字段）。
_QUARTERLY_MCP_FIELD_KEYWORDS: Dict[str, List[str]] = {
    "revenue": _IFIND_ANCHOR_QUERIES["revenue"][2],
    "net_profit": _IFIND_ANCHOR_QUERIES["net_profit"][2],
    "op_cash_flow": [
        "经营活动产生的现金流量净额（单位：元）",
        "经营活动产生的现金流量净额",
        "经营活动现金流净额",
    ],
    "operating_cost": ["营业成本（单位：元）", "营业成本"],
    "assets": _BALANCE_FIELD_KEYWORDS["assets"],
    "liabilities": _BALANCE_FIELD_KEYWORDS["liabilities"],
}
# issue #110 二审：专项批次元数据矛盾与披露占位识别（共享解析默认不变）。
_ADJUSTED_SCOPE_LABELS = {"合并报表(调整)", "合并报表（调整）"}
_RESTATED_ADJUSTMENTS = {"重述", "重述后", "调整后"}
_EXPLICIT_UNADJUSTED_LABELS = {"调整前", "未调整"}
_DISCLOSURE_PLACEHOLDER_CELLS = {"", "--", "—", "-", "‐"}


def _quarterly_row_period(
    row: dict[str, str], label: str = "",
) -> tuple[str | None, PeriodBasis] | None:
    """Reconcile every explicit date and basis in a quarterly response row."""
    evidence = [
        normalize_report_period(row.get(key))
        for key in ("period_end", "report_period", "报告期", "期末日期", "report_date", "报告日期", "日期")
    ]
    bases: set[PeriodBasis] = {basis for _, basis in evidence if basis != "unknown"}
    periods = {period for period, _ in evidence if period is not None}
    for fields, column in (({"period_basis": row.get("period_basis")}, ""), ({}, label)):
        _, basis = report_period_from_fields(fields, column)
        if basis != "unknown":
            bases.add(basis)
    if len(periods) > 1 or len(bases) > 1:
        return None
    resolved_basis: PeriodBasis = next(iter(bases), None) or "unknown"
    return next(iter(periods), None), resolved_basis


def _strict_quarterly_disclosure(
    data: IfindData, code: str | None, actual: Optional[str], disclosure_meta_period: Optional[str],
) -> Optional[str]:
    """季报专项披露行匹配（issue #110 二审；仅 strict_quarterly 路径使用）。

    与金额行核对同样的实际财期字段；占位单元格不作证据；财期与披露
    指标 ``报告期`` 参数矛盾的行拒绝；仅采纳与目标实际期一致的行；同目标
    期出现多个互异披露日期 → 一律不采信（不可任选）。共享默认匹配语义不变。
    """
    import logging

    matched: list[str] = []
    for table in _ifind_tables(data.answer):
        for row in table:
            cell = str(row.get("定期报告实际披露日期") or "").strip()
            if not cell or cell in _DISCLOSURE_PLACEHOLDER_CELLS:
                continue
            if code and not _same_security(row.get("证券代码"), code):
                continue
            row_period = _quarterly_row_period(row)
            if row_period is None or row_period[0] is None:
                continue
            row_actual = row_period[0]
            if disclosure_meta_period and row_actual != disclosure_meta_period:
                logging.getLogger(__name__).warning(
                    "quarterly snapshot 披露行日期 %s 与指标报告期 %s 矛盾，拒绝该行",
                    row_actual, disclosure_meta_period,
                )
                continue
            if row_actual != actual:
                continue
            cell_date, cell_basis = normalize_report_period(cell)
            if cell_date and cell_basis == "unknown":
                matched.append(cell_date)
    if not matched:
        return None
    if len(set(matched)) > 1:
        logging.getLogger(__name__).warning(
            "quarterly snapshot 同报告期出现 %d 个互异披露日期，一律不采信", len(set(matched)))
        return None
    return matched[0]
# ------------------------------------------------------------------
# 解析（纯函数，100% 可单测）
# ------------------------------------------------------------------


_IFIND_TABLE_SEPARATOR = re.compile(r"\s*\|[\s\-:|]+\|\s*")


def _ifind_prose(answer: str) -> str:
    """供应商散文文本（markdown 表格之外的行）：拒绝文案在这里，业务事实在表格里。"""
    lines = answer.splitlines()
    consumed: set[int] = set()
    for index, line in enumerate(lines):
        if index == 0 or index in consumed or not _IFIND_TABLE_SEPARATOR.fullmatch(line):
            continue
        start = index - 1
        end = index
        for row in lines[index + 1:]:
            if not row.strip().startswith("|") or _IFIND_TABLE_SEPARATOR.fullmatch(row):
                break
            end += 1
        consumed.update(range(start, end + 1))
    return "\n".join(line for index, line in enumerate(lines) if index not in consumed)


def _ifind_tables(text: str) -> list[list[dict[str, str]]]:
    """Preserve separate tables and empty cells; reject ragged rows."""
    tables: list[list[dict[str, str]]] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if index == 0 or not _IFIND_TABLE_SEPARATOR.fullmatch(line):
            continue
        headers = [cell.strip() for cell in lines[index - 1].strip().strip("|").split("|")]
        if len(set(headers)) != len(headers):
            raise SourceReadError("ifind", "invalid_response")
        rows = []
        for row in lines[index + 1:]:
            if not row.strip().startswith("|") or _IFIND_TABLE_SEPARATOR.fullmatch(row):
                break
            cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
            if len(cells) != len(headers) or cells == headers:
                break
            rows.append(dict(zip(headers, cells)))
        if rows:
            tables.append(rows)
    return tables


def _parse_ifind_markdown_table(text: str, period: Optional[str] = None, keywords: Optional[List[str]] = None, field: Optional[str] = None) -> Dict[str, str]:
    rows = [row for table in _ifind_tables(text) for row in table]
    if keywords is not None:
        rows = [row for row in rows if _extract_ifind_value(row, keywords, field=field)[0] is not None]
    selected = select_report_period([report_period_from_fields(row) for row in rows], period)
    return rows[selected if selected is not None else 0] if rows else {}


# issue #73：公司资料列 → 内部字段键（消费层映射到 research["company"] 的
# Choice 兼容键）；带单位后缀的列只认可「（单位：…）」这一种后缀形态。
_COMPANY_COLUMNS: Dict[str, str] = {
    "name": "公司中文名称",
    "profile": "公司简介",
    "main_business": "主营业务",
    "main_products": "主营产品名称",
    "controller": "实际控制人",
    "controller_type": "实际控制人类型",
    "holding_ratio": "实际控制人持股比例",
}

_UNIT_SUFFIX_RE = re.compile(r"[（(]单位[：:][^()（）]*[）)]\s*$")


def _strip_recognized_unit_suffix(column: str) -> str:
    """去掉已认可的单位后缀（``（单位：…）``）用于列名精确比较；其余后缀
    （如「类型」）不剥——「实际控制人类型」不得充当「实际控制人」。"""
    return _UNIT_SUFFIX_RE.sub("", column).strip()


def _qualify_pb_reading(reading: AnchorReading, field: str, data: Any, session_window: set[str], as_of: str) -> AnchorReading:
    """当前资料批次的估值读数资格（生产解析后的同一套消费层结论）。

    PB 仅在表头确为「最新」且该列参数 ``基准日=报表截止日期`` 同时成立时按
    供应商证据认定为 MRQ（root 批准的 P2 范围，不做全局「最新→MRQ」词表映射）。
    issue #71：供应商只回显字面「最新」等不可证明观测时间时持久标记
    time_unknown；实际观测日期必须落在最近已完成交易日截至窗口（严格日历
    T/T-1 会话集合）内：缺失/非法 → time_unknown，晚于截至日 → time_in_future，
    早于窗口 → stale；实际 observed_at 保留，请求日期不回填。所有消费层经同一
    reading_input_reasons 得到一致资格结论，不依赖任何合并层补丁。
    """
    if field == "pb_ratio" and reading.caliber is None and "最新" in (reading.raw_label or ""):
        bare = re.sub(r"[（(][^()（）]*单位[^()（）]*[）)]", "", reading.raw_label).strip()
        basis = str(data.indicators_params.get(bare, {}).get("基准日") or "").strip()
        if basis == "报表截止日期":
            reading = replace(reading, caliber="MRQ")
    observed = normalize_report_period(reading.observed_at)[0]
    if not observed:
        return replace(reading, normalization_error=reading.normalization_error or "time_unknown")
    if observed not in session_window:
        return replace(reading, normalization_error=reading.normalization_error or
                       ("time_in_future" if observed > as_of else "stale"))
    return reading


def _safe_float(value: Any) -> Optional[float]:
    """容错转 float（处理数字/科学计数/中文金额单位）。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        if f != f:  # NaN
            return None
        return f
    s = str(value).strip().replace(",", "").replace("%", "").replace("倍", "")
    if not s or s in ("-", "--", "nan", "None", "null"):
        return None
    s = s.replace("元", "")  # 移除单位词「元」（保留量级单位「亿/万」）
    # 中文金额单位（最长匹配，顺序：万亿>千亿>百亿>十亿>亿>万）
    CN_UNIT_FACTORS: Dict[str, float] = {
        "万亿": 1e12,
        "千亿": 1e11,
        "百亿": 1e10,
        "十亿": 1e9,
        "亿": 1e8,
        "万": 1e4,
    }
    factor = 1.0
    for unit, mult in CN_UNIT_FACTORS.items():
        if s.endswith(unit):
            s = s[: -len(unit)].strip()
            factor = mult
            break
    try:
        return float(s) * factor
    except (TypeError, ValueError):
        return None


def _extract_ifind_value(
    table: Dict[str, str], keywords: List[str], field: Optional[str] = None, *, cumulative_only: bool = False,
) -> Tuple[Optional[float], str]:
    """从解析后的表中按关键词取数值。

    返回 (value, used_column)。找不到关键词 → (None, "")。
    中文金额单位（万亿/亿/万）由 ``_safe_float`` 统一换算。
    """
    fallback: Tuple[Optional[float], str] = (None, "")
    for kw in keywords:
        for col, val in table.items():
            if kw in col:
                if cumulative_only and field in _PERIOD_FIELDS and ("单季" in col or "单季度" in col):
                    continue
                v = normalize_anchor_value(field, val, col)[0] if field is not None else _safe_float(val)
                if v is not None:
                    if field is None:
                        return v, col
                    _, unit, currency, error = normalize_anchor_value(field, val, col, unit=table.get("unit"), currency=table.get("currency"))
                    if not reading_input_reasons(AnchorReading("ifind", v, caliber=caliber_from_label(field, col), unit=unit, currency=currency, normalization_error=error), field):
                        return v, col
                    if fallback[0] is None:
                        fallback = (v, col)
    return fallback


class IfindData(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True, allow_inf_nan=False)
    answer: str
    indicators_params: dict[str, dict[str, str | int | float | None]] = Field(default_factory=dict)


class IfindReply(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True, allow_inf_nan=False)
    code: int
    msg: str = ""
    sub_msg: str | None = Field(default=None, validation_alias="subMsg")
    data: IfindData | None = None


class ProductSegment(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    name: Annotated[str, Field(min_length=1)]
    rank: Annotated[int, Field(ge=1)]
    report_date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    revenue: AnchorReading | None = None
    cost: AnchorReading | None = None
    gross_profit: AnchorReading | None = None
    gross_margin: AnchorReading | None = None


class ProductSegments(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    source: Literal["ifind"] = "ifind"
    coverage: Literal["partial"] = "partial"
    items: list[ProductSegment] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    disclosed_at: str | None = None
    original_url: str | None = None
    # issue #73（v5）：正常空覆盖（成功信封+证券/结构/财期证据+明细确为空）的
    # 已证实财期，本期在前、历史候选随后；旧载荷无该字段（空元组）兼容读取。
    no_data_periods: tuple[str, ...] = ()
    # items 为较早财期主营结构参考（本期正常无明细时的唯一历史候选回查采用）。
    earlier_period_reference: bool = False


class CompanyFact(BaseModel):
    """单个公司事实：供应商原文值 + 该列自身截止日期（无则保持 None，不补造）。"""
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    value: Annotated[str, Field(min_length=1)]
    observed_at: str | None = None
    raw_column: str | None = None


class CompanyProfile(BaseModel):
    """iFinD 公司资料（issue #73 深研 scope 的公司事实来源）。

    ``facts`` 键为内部字段名（name/profile/main_business/main_products/
    controller/controller_type/holding_ratio）；消费层映射到既有
    ``research["company"]`` 的 Choice 兼容键，来源标注按 research 块实际
    source 走，不得硬编码 Choice。
    """
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    source: Literal["ifind"] = "ifind"
    facts: dict[str, CompanyFact] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)


class IfindHolder(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    name: Annotated[str, Field(min_length=1)]
    rank: Annotated[int, Field(ge=1, le=10)]
    report_date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    shares: AnchorReading | None = None
    ratio: AnchorReading | None = None


class IfindShareholders(BaseModel):
    security: str | None = None
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    source: Literal["ifind"] = "ifind"
    coverage: Literal["partial", "complete"] = "partial"
    items: list[IfindHolder] = Field(default_factory=list, max_length=10)
    errors: list[str] = Field(default_factory=list)
    disclosed_at: str | None = None
    original_url: str | None = None


@ensure(lambda result: result[0] == result[1] - result[2], "Concentration change is current minus previous in percentage points")
def shareholder_concentration_change(current: IfindShareholders, previous: IfindShareholders) -> tuple[Decimal, Decimal, Decimal]:
    """Compare each period's complete top ten, without matching exits to zero holdings."""
    if current.security != previous.security:
        raise ValueError("holder_security_mismatch")
    totals: list[Decimal] = []
    periods: list[str] = []
    for dataset in (current, previous):
        if dataset.coverage != "complete" or dataset.errors or {item.rank for item in dataset.items} != set(range(1, 11)):
            raise ValueError("top10_incomplete")
        actual = {item.report_date for item in dataset.items}
        if len(actual) != 1 or len({item.name for item in dataset.items}) != 10:
            raise ValueError("holder_identity_or_period_mismatch")
        period = next(iter(actual))
        if normalize_report_period(period)[0] != period or period > date.today().isoformat():
            raise ValueError("holder_period_invalid")
        ratios: list[Decimal] = []
        for item in dataset.items:
            ratio = item.ratio
            if ratio is None or ratio.unit != "percentage_point" or ratio.normalization_error or ratio.period != period:
                raise ValueError("holder_ratio_unqualified")
            value = Decimal(str(ratio.value))
            if not value.is_finite() or not 0 <= value <= 100:
                raise ValueError("holder_ratio_invalid")
            ratios.append(value)
        total = sum(ratios, Decimal(0))
        if total > 100:
            raise ValueError("top10_concentration_exceeds_100")
        totals.append(total)
        periods.append(period)
    if periods[0] <= periods[1]:
        raise ValueError("holder_period_not_increasing")
    return totals[0] - totals[1], totals[0], totals[1]


@dataclass(frozen=True)
class _RankedCell:
    raw: str
    label: str
    params: dict[str, str | int | float | None]


def confirmed_disclosed_period(*sources: object, as_of: str | None = None) -> str | None:
    """Latest period already disclosed by the analysis time. Never invents a date."""
    anchor = (as_of or date.today().isoformat())[:10]
    found: list[str] = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        pairs: list[tuple[object, object]] = [
            (source.get("period"), source.get("disclosed_at")),
            (source.get("report_date"), source.get("disclosure_date")),
        ]
        holders = source.get("holders") if isinstance(source.get("holders"), dict) else {}
        growth = source.get("growth") if isinstance(source.get("growth"), dict) else {}
        growth_data = growth.get("data") if isinstance(growth.get("data"), dict) else growth
        pairs.extend([
            (holders.get("period"), holders.get("disclosed_at")),
            (growth_data.get("report_date"), growth_data.get("disclosure_date")),
        ])
        meta = source.get("field_meta") if isinstance(source.get("field_meta"), dict) else {}
        financial_meta = source.get("financial_field_meta") if isinstance(source.get("financial_field_meta"), dict) else {}
        for record in (*meta.values(), *financial_meta.values()):
            if isinstance(record, dict):
                pairs.append((record.get("period"), record.get("disclosed_at")))
        for period_raw, disclosed_raw in pairs:
            period = normalize_report_period(period_raw)[0]
            disclosed = normalize_report_period(disclosed_raw)[0]
            if not period or not period.endswith(("-03-31", "-06-30", "-09-30", "-12-31")):
                continue
            if anchor and period > anchor:
                continue
            if disclosed and anchor and disclosed > anchor:
                continue
            found.append(period)
    if not found:
        logger.info("confirmed_disclosed_period: 截至 %s 未找到已披露财期，股东查询退回最新一期并要求实际财期", anchor)
        return None
    return max(found)


def _ranked_cells(data: IfindData, code: str, fields: dict[str, str]) -> tuple[dict[tuple[str, int], dict[str, _RankedCell]], list[str]]:
    """Join ranked supplier cells only by returned security, explicit period and rank."""
    joined: dict[tuple[str, int], dict[str, _RankedCell]] = {}
    rejected: set[tuple[str, int]] = set()
    errors: list[str] = []
    for table in _ifind_tables(data.answer):
        for row in table:
            if not _same_security(row.get("证券代码"), code):
                continue
            row_period = normalize_report_period(row.get("日期") or row.get("报告期"))[0]
            for label, raw in row.items():
                stem = re.sub(r"[（(][^()（）]*(?:排名|单位)[^()（）]*[）)]", "", label).strip()
                field = next((name for name, prefix in fields.items() if stem == prefix), None)
                rank_match = re.search(r"第(\d+)名", label)
                if field is None or rank_match is None or not raw.strip():
                    continue
                rank = int(rank_match[1])
                if rank < 1:
                    errors.append("invalid_rank")
                    continue
                options = [params for key, params in data.indicators_params.items() if key.split("__")[0] == stem and str(params.get("排名") or params.get("大股东排名")) == f"第{rank}名"]
                if len(options) > 1:
                    errors.append("ambiguous_indicator")
                    continue
                params = options[0] if options else {}
                parameter_period = normalize_report_period(params.get("报告期") or params.get("截止日期"))[0]
                period = row_period or parameter_period
                if period is None:
                    errors.append("period_unknown")
                    continue
                key = period, rank
                if row_period and parameter_period and row_period != parameter_period:
                    rejected.add(key)
                    errors.append("period_conflict")
                    continue
                cell = _RankedCell(raw, label, params)
                existing = joined.setdefault(key, {}).get(field)
                if existing is not None and existing != cell:
                    rejected.add(key)
                    errors.append("duplicate_rank_conflict")
                else:
                    joined[key][field] = cell
    return {key: cells for key, cells in joined.items() if key not in rejected}, list(dict.fromkeys(errors))


def _same_security(returned: str | None, requested: str) -> bool:
    """Accept a bare A-share code, but never an explicitly different exchange."""
    from data_provider.choice_adapter import ChoiceAdapter
    expected = ChoiceAdapter.stock_code(requested)
    return returned in {expected, expected.split(".")[0]}


# issue #73（v5）：主营分产品字段 → 表头语义前缀（``_ranked_cells`` 与正常空覆盖
# 分类共用同一映射；同表整体财务列（销售毛利率/毛利等）不匹配任何前缀，不充当
# 产品值也不影响空覆盖判定）。
_PRODUCT_FIELD_PREFIXES: dict[str, str] = {
    "name": "主营构成-项目名称(按产品)",
    "revenue": "主营构成-项目收入(按产品)",
    "cost": "主营构成-项目成本(按产品)",
    "gross_profit": "主营构成-项目毛利(按产品)",
    "gross_margin": "主营构成-项目毛利率(按产品)",
}


def _products_no_data_period(data: IfindData, code: str) -> str | None:
    """正常空覆盖分类（issue #73 v5-v7）：仅当成功信封中明确匹配证券的行上，
    产品语义列**结构完整且可按同一合法排名关联**——存在至少一个 rank 同时具有
    名称列结构与至少一种数值明细列结构，且这些列的单元格确为空——单一可解析
    财期证据（行日期/报告期或列参数，与 join 同一冲突规则；结构行缺财期证据
    不可跳过）、财期不晚于当日时，返回该财期；否则 None（维持
    invalid_response/资格拒绝）。规则：
    - 产品语义列的排名必须可解析且合法（≥1）；不可解析/非法排名列不静默
      忽略（含空列，尤其非空非法值），一律整体资格失败；
    - 名称与数值结构必须共享同一合法 rank（不同 rank 拼接不能冒充同一明细
      确为空）；「缺列」≠「值确为空」；
    - 任何产品单元格非空、财期冲突/跨行不一致/未来期均为资格失败；
    - 整体财务列（销售毛利率/毛利等）不匹配产品前缀，不充当数值明细结构。
    """
    matched_period: str | None = None
    name_ranks: set[int] = set()
    value_ranks: set[int] = set()
    for table in _ifind_tables(data.answer):
        for row in table:
            if not _same_security(row.get("证券代码"), code):
                continue
            structure_labels: list[tuple[int, str, object]] = []
            for label, raw in row.items():
                stem = re.sub(r"[（(][^()（）]*(?:排名|单位)[^()（）]*[）)]", "", label).strip()
                if stem not in _PRODUCT_FIELD_PREFIXES.values():
                    continue
                rank_match = re.search(r"第(\d+)名", label)
                if rank_match is None or int(rank_match.group(1)) < 1:
                    return None  # 产品语义列的排名不可解析或非法：结构资格失败
                structure_labels.append((int(rank_match.group(1)), stem, raw))
            if not structure_labels:
                continue
            if any(str(raw).strip() for _rank, _stem, raw in structure_labels):
                return None  # 存在非空产品单元格：走 join/资格路径
            for rank, stem, _raw in structure_labels:
                if stem == _PRODUCT_FIELD_PREFIXES["name"]:
                    name_ranks.add(rank)
                else:
                    value_ranks.add(rank)
            periods: set[str] = set()
            row_period = normalize_report_period(row.get("日期") or row.get("报告期"))[0]
            if row_period:
                periods.add(row_period)
            for _rank, stem, _raw in structure_labels:
                for key, params in data.indicators_params.items():
                    if key.split("__")[0] != stem or str(params.get("排名") or "") != f"第{_rank}名":
                        continue
                    parameter_period = normalize_report_period(params.get("报告期") or params.get("截止日期"))[0]
                    if parameter_period:
                        periods.add(parameter_period)
            if not periods:
                return None  # 结构行缺财期证据：时间不明，不能认定正常空覆盖
            if len(periods) > 1:
                return None  # 财期冲突
            period = next(iter(periods))
            if period > date.today().isoformat():
                return None  # 未来期不可作为正常无覆盖证据
            if matched_period is not None and matched_period != period:
                return None
            matched_period = period
    if matched_period is None or not (name_ranks & value_ranks):
        # 无任何「同一合法排名上名称+数值结构齐备」的关联：结构不完整或不可关联。
        return None
    return matched_period


def _detail_reading(cell: _RankedCell, period: str, field: str) -> AnchorReading | None:
    unit = str(cell.params.get("单位") or "").strip() or None
    raw_currency = str(cell.params.get("币种") or "").strip() or None
    currency = raw_currency or ("CNY" if unit == "元" else None)
    value, normalized, currency, error = _ifind_number(cell.raw, cell.label, unit, field, currency)
    if value is None:
        return None
    return AnchorReading("ifind", value, period=period, unit=normalized, currency=currency,
                         raw_value=cell.raw, raw_label=cell.label, raw_unit=unit, raw_currency=raw_currency,
                         normalization_error=error, fetched_at=datetime.now(timezone.utc).isoformat())


def _ifind_failure_reason(message: str) -> str | None:
    """Keep permission, authentication, throttling and quota distinct.

    HTTP status is not an input: a generic 429 is not quota, and a permission
    phrase is not a login failure.
    """
    lowered = message.lower()
    if any(term in message or term in lowered for term in ("用量已耗尽", "调用次数已达到上限", "额度耗尽", "quota")):
        return "quota_exhausted"
    if any(term in message or term in lowered for term in ("权限不足", "无权限", "permission denied", "permission_denied")):
        return "permission_denied"
    if any(term in message or term in lowered for term in ("未认证", "token已过期", "token invalid", "认证失败", "登录失败")):
        return "authentication_failed"
    if any(term in message or term in lowered for term in ("限流", "频率超限", "too many requests", "rate limit")):
        return "rate_limited"
    return None


def _mcp_payload(result: object) -> object | None:
    """Supplier envelope from structured content, filled from text if needed."""
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    from src.services.mcp_client import json_object_from_text
    texts: list[dict[str, object]] = []
    for block in getattr(result, "content", None) or []:
        parsed = json_object_from_text(getattr(block, "text", None) or "")
        if parsed is not None:
            texts.append(parsed)
    if isinstance(structured, dict):
        merged = dict(structured)
        for payload in texts:
            for key in ("code", "subCode", "sub_code", "msg", "subMsg", "sub_msg", "data"):
                if key not in merged and key in payload:
                    merged[key] = payload[key]
        return merged
    if texts:
        return texts[0]
    return structured if structured is not None else None


def _ifind_data(raw: object) -> IfindData:
    if isinstance(raw, dict) and ("sub_msg" in raw or "subMsg" in raw):
        payload = {key: value for key, value in raw.items() if key != "sub_msg"}
        chosen = payload.get("subMsg")
        alternate = raw.get("sub_msg")
        if (not isinstance(chosen, str) or not chosen) and isinstance(alternate, str) and alternate:
            payload["subMsg"] = alternate
        elif "subMsg" not in payload:
            payload["subMsg"] = alternate
        raw = payload
    try:
        reply = IfindReply.model_validate(raw)
    except ValidationError:
        raise SourceReadError("ifind", "invalid_response") from None
    # Classify the supplier status text plus refusal prose outside business tables.
    # A numeric subCode is not a reason, and table cells are business facts: a value
    # like 受限流通股 must not read as 限流 throttling, while a plain-text refusal
    # (e.g. 用量已耗尽) in the answer still classifies.
    prose = _ifind_prose(reply.data.answer) if reply.data else ""
    message = reply.msg + (reply.sub_msg or "") + prose
    reason = _ifind_failure_reason(message)
    if reason is not None:
        raise SourceReadError("ifind", reason)
    if reply.code != 1:
        raise SourceReadError("ifind", "business_error")
    if reply.data is None or not reply.data.answer.strip():
        raise SourceReadError("ifind", "invalid_response")
    return reply.data


def _ifind_number(raw: str, label: str, unit: str | None, field: str, currency: str | None = None) -> tuple[float | None, str | None, str | None, str | None]:
    # The cell's scale abbreviates a value in base units: 元 + 1.2亿 is 1.2e8元.
    # A non-base declared scale (万元 + 1.2亿) is ambiguous and stays a conflict.
    text = raw.strip().replace(",", "")
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(万亿|千亿|百亿|十亿|百万|亿|万|千)", text)
    declared = (unit or "").strip()
    if match and (declared in {"元", "股"} or not declared and re.search(r"单位[：:]\s*(元|股)[）)]", label)):
        scale = {"万亿": 10**12, "千亿": 10**11, "百亿": 10**10, "十亿": 10**9, "百万": 10**6, "亿": 10**8, "万": 10**4, "千": 10**3}[match[2]]
        try:
            text = str(Decimal(match[1]) * scale)
        except DecimalException:
            return None, None, currency, "invalid_value"
    annotation = re.search(r"单位[：:]\s*([^）)；;]+)", label)
    numeric_label = f"(单位：{annotation[1]})" if annotation else label
    value, normalized, currency, error = normalize_anchor_value(field, text, numeric_label, unit=declared or None, currency=currency)
    return value, normalized, currency, error


def _quarterly_money_metadata(
    params: dict[str, Any], row: dict[str, str], field: str,
) -> tuple[str | None, str | None] | None:
    """Reconcile a monetary column's declarations before selecting its unit."""
    units = [str(value).strip() for value in (params.get("单位"), row.get("unit"), row.get("单位"))
             if value is not None and str(value).strip()]
    # A unit amount preserves scale in this comparison, even when the actual cell is zero.
    amounts = [_ifind_number("1", "", unit, field) for unit in dict.fromkeys(units)]
    if any(error for _amount, _unit, _currency, error in amounts):
        return None
    if len({(amount, unit) for amount, unit, _currency, _error in amounts}) > 1:
        return None
    currencies = {currency for _amount, _unit, currency, _error in amounts if currency}
    for value in (params.get("币种"), row.get("currency"), row.get("币种")):
        if value is None or not str(value).strip():
            continue
        _amount, _unit, currency, error = _ifind_number("1", str(value), "元", field)
        if currency is None or error:
            return None
        currencies.add(currency)
    if len(currencies) > 1:
        return None
    return (units[0] if units else None), next(iter(currencies), None)


def _parse_ifind_response(raw_text: str, keywords: List[str], field: str, period: Optional[str], *, code: str | None = None, a_share_contract: bool = False, strict_quarterly: bool = False) -> Optional[AnchorReading]:
    try:
        raw = json.loads(raw_text)
    except (json.JSONDecodeError, TypeError):
        return None
    # Historical parser fixtures may contain only the data envelope; wire replies are validated in query().
    data = IfindData.model_validate(raw["data"]) if isinstance(raw, dict) and "code" not in raw and "data" in raw else _ifind_data(raw)
    candidates: list[AnchorReading] = []
    for table in _ifind_tables(data.answer):
        for row in table:
            if code and not _same_security(row.get("证券代码"), code):
                continue
            value, col = _extract_ifind_value(row, keywords, field=field, cumulative_only=a_share_contract)
            if value is None or field in _PERIOD_FIELDS and caliber_from_label(field, col) is None:
                continue
            bare = re.sub(r"[（(][^()（）]*单位[^()（）]*[）)]", "", col).strip()
            params = data.indicators_params.get(bare, {})
            if strict_quarterly:
                money = _quarterly_money_metadata(params, row, field)
                if money is None:
                    continue
                unit, currency = money
            else:
                unit = str(params["单位"]).strip() if params.get("单位") else row.get("unit")
                currency = str(params.get("币种") or row.get("currency") or "").strip() or None
                currency = {"人民币": "CNY", "人民币元": "CNY", "美元": "USD", "港币": "HKD"}.get(currency, currency)
            raw_currency = currency
            # Explicit deployment decision for this A-share MCP batch, not supplier metadata.
            if a_share_contract and currency is None and (unit == "元" or re.search(r"单位[：:]\s*元[）)]", col)):
                currency = "CNY"
            if strict_quarterly:
                row_period = _quarterly_row_period(row, col)
                if row_period is None:
                    continue
                actual, basis = row_period
            else:
                actual, basis = report_period_from_fields(row, col)
                if actual is None and field in _PERIOD_FIELDS:
                    actual, basis = normalize_report_period(row.get("日期"))
            parameter_period, parameter_basis = normalize_report_period(params.get("报告期"))
            error = None
            if actual and parameter_period and actual != parameter_period:
                error = "period_conflict"
            if strict_quarterly and basis != "unknown" and parameter_basis not in ("unknown", basis):
                continue
            actual = actual or parameter_period
            if basis == "unknown":
                basis = parameter_basis
            # Financial statement totals are cumulative; single-quarter columns remain distinct.
            if actual and basis == "unknown" and field in _PERIOD_FIELDS:
                basis = "single_quarter" if "单季度" in col or "单季" in col else "annual" if actual.endswith("12-31") else "YTD"
            scope = str(params.get("报表类型") or row.get("报表类型") or "")
            adjustment = str(params.get("调整口径") or params.get("数据调整") or row.get("调整口径") or "")
            normalized_adjustment = (
                "restated" if adjustment in _RESTATED_ADJUSTMENTS or scope in _ADJUSTED_SCOPE_LABELS
                else "unadjusted" if adjustment in _EXPLICIT_UNADJUSTED_LABELS else None
            )
            if strict_quarterly:
                scope_labels = {str(value).strip() for value in (
                    params.get("报表类型"), row.get("报表类型"),
                ) if value and str(value).strip()}
                scopes = {"合并报表" if value in _ADJUSTED_SCOPE_LABELS else value for value in scope_labels}
                adjustments = {str(value).strip() for value in (
                    params.get("调整口径"), params.get("数据调整"),
                    row.get("调整口径"), row.get("数据调整"),
                ) if value and str(value).strip()}
                restated = bool(adjustments & _RESTATED_ADJUSTMENTS or scope_labels & _ADJUSTED_SCOPE_LABELS)
                unadjusted = bool(adjustments & _EXPLICIT_UNADJUSTED_LABELS)
                if len(scopes) > 1 or restated and unadjusted:
                    continue
                scope = next(iter(scopes), "")
                normalized_adjustment = "restated" if restated else "unadjusted" if unadjusted else None
            number, normalized_unit, currency, number_error = _ifind_number(row[col], col, unit, field, currency)
            if number is None:
                continue
            disclosure_period = normalize_report_period(data.indicators_params.get("定期报告实际披露日期", {}).get("报告期"))[0]
            if strict_quarterly:
                disclosed = _strict_quarterly_disclosure(data, code, actual, disclosure_period)
            else:
                disclosed = next((r.get("定期报告实际披露日期") for t in _ifind_tables(data.answer) for r in t
                                  if r.get("定期报告实际披露日期") and (not code or _same_security(r.get("证券代码"), code))
                                  and (report_period_from_fields(r)[0] or disclosure_period) == actual
                                  and (not disclosure_period or disclosure_period == actual)), None)
            candidates.append(AnchorReading(
                "ifind", number, caliber=caliber_from_label(field, col),
                period=actual if field in _PERIOD_FIELDS else None, period_basis=basis if field in _PERIOD_FIELDS else "unknown",
                requested_period=period if field in _PERIOD_FIELDS else None,
                observed_at=None if field in _PERIOD_FIELDS else observation_time_from_fields(row) or str(params.get("交易日期") or "") or None,
                fetched_at=datetime.now(timezone.utc).isoformat(), unit=normalized_unit, currency=currency,
                raw_value=row[col], raw_label=col, raw_unit=unit, raw_currency=raw_currency,
                normalization_error=error or number_error,
                statement_scope="consolidated" if scope in {"合并报表", "合并报表(调整)", "合并报表（调整）"} else "parent" if scope == "母公司报表" else "consolidated" if a_share_contract and not scope and field in {"roe", "gross_margin", "revenue_yoy", "net_profit_yoy"} else None,
                adjustment=normalized_adjustment,
                disclosed_at=normalize_report_period(disclosed)[0],
            ))
    from .cross_source_validator import has_current_financial_period
    selected = select_report_period([(r.period, r.period_basis) if not a_share_contract or has_current_financial_period(r) else (None, "unknown") for r in candidates], period)
    if not candidates:
        return None
    reading = candidates[selected if selected is not None else 0]
    identity = (reading.period, reading.period_basis, reading.caliber, reading.observed_at)
    evidence = (reading.value, reading.unit, reading.currency, reading.statement_scope, reading.adjustment, reading.normalization_error)
    if any((other.period, other.period_basis, other.caliber, other.observed_at) == identity
           and (other.value, other.unit, other.currency, other.statement_scope, other.adjustment, other.normalization_error) != evidence
           for other in candidates):
        raise SourceReadError("ifind", "invalid_response")
    return reading


def _parse_industry(data: IfindData, code: str) -> Dict[str, Any]:
    """正式申万行业：系统/级别/代码/名称/截止日期/来源全保留。

    只消费 所属申万行业/所属申万行业代码 列（不把 所属同花顺行业 或概念当
    行业）；供应商未回显分类版本，``classification_version`` 保持 None，
    不把请求文本里的版本写成返回事实。列单元格为 None 时按缺失处理（不得
    经 ``str(None)`` 变成字面 "None" 行业名）；级别/截止日期未回显记
    ``industry_metadata_missing``，正式资格（名称+元数据齐备）判定不变，
    名称仅经 ``industry_name_unverified`` 低优先级提示通道传递。
    """
    errors: list[str] = []
    saw_security_column = False
    matched = False
    field_present = False
    candidates: list[Dict[str, Any]] = []
    for table in _ifind_tables(data.answer):
        for row in table:
            if "证券代码" in row:
                saw_security_column = True
            if not _same_security(row.get("证券代码"), code):
                continue
            matched = True
            raw_name = row.get("所属申万行业")
            name = "" if raw_name is None else str(raw_name).strip()
            if not name:
                continue
            field_present = True
            name_params = data.indicators_params.get("所属申万行业", {})
            raw_code_column = row.get("所属申万行业代码")
            code_column = "" if raw_code_column is None else str(raw_code_column).strip()
            code_params = data.indicators_params.get("所属申万行业代码", {})
            level = str(name_params.get("行业级别") or code_params.get("行业级别") or "").strip() or None
            name_date = normalize_report_period(name_params.get("截止日期"))[0]
            code_date = normalize_report_period(code_params.get("截止日期"))[0]
            if name_date and code_date and name_date != code_date:
                # 名称列与代码列声明互相矛盾的生效日期：整行不可采信
                errors.append("industry_metadata_conflict")
                continue
            candidates.append({"name": name, "code": code_column or None,
                               "level": level, "as_of": name_date or code_date})
    if not candidates:
        if not saw_security_column:
            errors.append("field_error")
        elif not matched:
            errors.append("security_mismatch")
        elif not field_present:
            errors.append("no_sw_industry")
        else:
            errors.append("industry_metadata_conflict")
        return {"source": "ifind", "system": "sw", "classification_version": None,
                "level": None, "code": None, "name": None, "as_of": None, "errors": errors}
    identities = {(item["name"], item["code"], item["level"], item["as_of"]) for item in candidates}
    if len(identities) > 1:
        # 同一证券同批返回互相矛盾的正式行业：整批拒绝，不取第一个当主值
        return {"source": "ifind", "system": "sw", "classification_version": None,
                "level": None, "code": None, "name": None, "as_of": None,
                "errors": ["duplicate_industry_conflict"]}
    found = candidates[0]
    if not found["level"] or not found["as_of"]:
        errors.append("industry_metadata_missing")
    return {"source": "ifind", "system": "sw", "classification_version": None,
            "level": found["level"], "code": found["code"], "name": found["name"],
            "as_of": found["as_of"], "errors": errors}


class ConceptMembership(BaseModel):
    """个股最新概念归属（iFinD，issue #45）。

    只证明查询时点的最新归属：不补造历史日期，不混用行业分类。
    """
    model_config = ConfigDict(strict=True, frozen=True, validate_assignment=True)
    code: str
    concepts: list[str] = Field(default_factory=list)
    source: Literal["ifind"] = "ifind"
    as_of_nature: Literal["latest"] = "latest"
    errors: list[str] = Field(default_factory=list)


def _parse_concepts(data: IfindData, code: str) -> ConceptMembership:
    """所属概念单元格 → 概念名列表。

    无表格/缺列、证券不匹配、空单元格、历史截止日期各自记不同错误。
    历史截止日期不能标成最新，也不补造日期。
    """
    errors: list[str] = []
    concepts: list[str] = []
    matched = False
    saw_security_column = False
    field_present = False
    historical = False
    tables = _ifind_tables(data.answer)
    if not tables:
        return ConceptMembership(code=code, errors=["field_error"])
    for table in tables:
        for row in table:
            if "证券代码" in row:
                saw_security_column = True
            if not _same_security(row.get("证券代码"), code):
                continue
            matched = True
            if "所属概念" not in row:
                continue
            field_present = True
            cutoff = (row.get("截止日期") or "").strip()
            if cutoff and cutoff not in {"最新", "最新日期", "-"} and re.search(r"\d{4}", cutoff):
                historical = True
                continue
            raw = row.get("所属概念", "").strip()
            if raw:
                concepts.extend(name.strip() for name in raw.split(",") if name.strip())
    if historical and not concepts:
        errors.append("historical_cutoff")
    elif not saw_security_column:
        errors.append("field_error")
    elif not matched:
        errors.append("security_mismatch")
    elif not field_present:
        errors.append("field_error")
    elif not concepts:
        errors.append("no_concepts")
    return ConceptMembership(code=code, concepts=list(dict.fromkeys(concepts)), errors=errors)



class IfindFetcher:
    """One fresh MCP session per bounded batch; no background loop or hidden retry."""
    _instance: Optional["IfindFetcher"] = None
    financial_fields = ("revenue", "net_profit", "roe", "gross_margin", "revenue_yoy", "net_profit_yoy")
    contract_version = "ifind-financial-v1"

    def __init__(self, endpoint: str | None = None, token: str | None = None, timeout_seconds: float | None = None, *,
                 allow_http_details: bool = True) -> None:
        self._allow_http_details = allow_http_details
        self._endpoint = (os.getenv("IFIND_MCP_ENDPOINT", "") if endpoint is None else endpoint).strip()
        self._token = (os.getenv("IFIND_MCP_TOKEN", "") if token is None else token).strip()
        self._timeout = float(os.getenv("IFIND_MCP_TIMEOUT_SECONDS") or "30") if timeout_seconds is None else timeout_seconds

    @property
    def available(self) -> bool:
        return bool(self._endpoint and self._token)

    @classmethod
    def get_instance(cls) -> "IfindFetcher":
        from src.config import get_config
        config = get_config()
        endpoint = (config.ifind_mcp_endpoint or "").strip() if config.enable_ifind_mcp else ""
        token = (config.ifind_mcp_token or "").strip() if config.enable_ifind_mcp else ""
        timeout = config.ifind_mcp_timeout_seconds
        cached = cls._instance
        if cached is None or (cached._endpoint, cached._token, cached._timeout) != (endpoint, token, timeout):
            cached = cls(endpoint, token, timeout)
            cls._instance = cached
        return cached

    def query(self, tool: str, question: str, *, deadline: float | None = None) -> IfindData:
        from src.core.research_run import ResearchStopped, current_research, supplier_need_key
        from src.patches.eastmoney_patch import request_deadline
        from src.services import mcp_client
        from data_provider.mx_data_adapter import financial_refresh
        run = current_research.get()
        outer = request_deadline.get()
        if outer is not None:
            deadline = outer if deadline is None else min(deadline, outer)
        if run is not None:
            deadline = run.deadline if deadline is None else min(deadline, run.deadline)
        if not self.available:
            raise SourceReadError("ifind", "invalid_configuration")
        timeout = min(self._timeout, deadline - monotonic()) if deadline is not None else self._timeout
        # Issue #51: every iFinD outbound passes this one boundary, so the same
        # report, tool, question, contract and refresh share one tools/call —
        # including the known failure. An already-expired or cancelled call still
        # enters the boundary so the undispatched attempt is recorded.
        def _once() -> IfindData:
            call_token = mcp_client.current_call_id.set(uuid4().hex[:12])
            try:
                coro = self._async_query(tool, question, deadline=deadline)
                raw = asyncio.run(coro if timeout <= 0 else asyncio.wait_for(coro, timeout))
                return _ifind_data(raw)
            finally:
                mcp_client.current_call_id.reset(call_token)
        try:
            stopped = run is not None and (run.stop_reason or run.finalized or run.remaining() <= 0)
            if run is None or stopped:
                return _once()
            refresh = financial_refresh.get()
            marker = refresh[1] if refresh else ""
            from src.config import get_config
            remaining = max(0.0, deadline - monotonic()) if deadline is not None else None
            key = supplier_need_key("ifind", get_config().data_source_contract, tool, question, marker)
            return run.single_fetch(key, _once, timeout=remaining)
        except asyncio.CancelledError:
            # A bare SDK cancellation is a user cancel only when the run's own
            # state says so (issue #58); run.check() translates that state,
            # otherwise the real cancellation keeps propagating instead of
            # becoming a source failure or a mislabelled cancel.
            if run := current_research.get():
                run.check()
            raise
        except ResearchStopped:
            raise
        except SourceReadError:
            raise
        except (Exception, BaseExceptionGroup) as exc:
            # A group carrying a system-exit member keeps propagating: the
            # cancellation/run-state translation below must not absorb it.
            from src.core.research_run import carries_fatal_group_member

            if isinstance(exc, BaseExceptionGroup) and carries_fatal_group_member(exc):
                raise
            if run := current_research.get():
                run.check()
            if isinstance(exc, (json.JSONDecodeError, ValidationError)):
                raise SourceReadError("ifind", "invalid_response") from None
            raise SourceReadError("ifind", source_failure_reason(exc)) from None

    async def _async_query(self, tool: str, question: str, *, deadline: float | None = None) -> object:
        from src.services.mcp_client import call_mcp_tool
        from src.config import get_config
        if not get_config().enable_ifind_mcp:
            raise SourceReadError("ifind", "invalid_configuration")
        result = await call_mcp_tool(self._endpoint, self._token, tool, {"query": question}, timeout_seconds=self._timeout, deadline=deadline)
        payload = _mcp_payload(result)
        is_error = bool(getattr(result, "is_error", getattr(result, "isError", False)))
        if is_error:
            if payload is None:
                raise SourceReadError("ifind", "business_error")
            try:
                _ifind_data(payload)
            except SourceReadError:
                raise
            raise SourceReadError("ifind", "business_error")
        if payload is None:
            raise SourceReadError("ifind", "invalid_response")
        return payload

    def financial_snapshot(
        self, code: str, period: str | None, *, deadline: float,
        include_disclosure_dates: bool = True,
    ) -> dict[str, AnchorReading]:
        from data_provider.choice_adapter import ChoiceAdapter
        today = date.today()
        target = f"报告期{period}" if period else f"查询{date(today.year - 1, today.month, 1)}至{today}每个报告期"
        # ``include_disclosure_dates=False``（2026-12-04 真实探针 300857）：单期
        # 批含「同时查询各期定期报告实际披露日期」子句时供应商整批空返回
        # （tables=0，12-04 深研报告 MCP 补缺同因）——仅深研标准 HTTP 补缺
        # 路径以该形态发批；披露日期不在批内就不标注（disclosed_at=None，
        # 不伪造）。默认 True 保持既有问句逐字不变（其他调用点保留已获实际
        # 披露日的可能性）；多期批（period=None）当前供应商空返回，形态保持
        # 原样并按整批失败如实披露。
        disclosure_clause = "同时查询各期定期报告实际披露日期。" if include_disclosure_dates else ""
        query = f"{ChoiceAdapter.stock_code(code)} {target}的营业收入、归属于母公司所有者净利润、加权ROE、销售毛利率、营业收入同比增长率、归母净利润同比增长率、资产总计、负债合计，合并报表（调整）。结果每行列出证券代码、实际报告期，未披露期不输出；{disclosure_clause}明确单位、币种、报表类型、调整口径；无数据请保留空值，不推算。"
        data = self.query("get_stock_financials", query, deadline=deadline)
        raw = json.dumps({"code": 1, "data": data.model_dump()}, ensure_ascii=False)
        readings = {}
        for field in (*self.financial_fields, "assets", "liabilities"):
            keywords = _IFIND_ANCHOR_QUERIES[field][2] if field in _IFIND_ANCHOR_QUERIES else _BALANCE_FIELD_KEYWORDS[field]
            reading = _parse_ifind_response(raw, keywords, field, period, code=code, a_share_contract=True)
            if reading is not None:
                readings[field] = reading
        if not readings:
            raise SourceReadError("ifind", "invalid_response")
        return readings

    def quarterly_snapshot(
        self, code: str, period: str, *, deadline: float,
        disclosed_at_out: list[str] | None = None,
    ) -> dict[str, AnchorReading]:
        """季报专项显式期批次（issue #110 修订）：问句只含季度组所需字段
        （营收/归母净利/经营现金流净额/营业成本/资产/负债，合并报表（调整）），
        逐字段复用同一解析器出证（实际报告期/单位/币种/口径/披露日期）。

        共享 ``financial_snapshot`` 的默认问句与字段集保持逐字不变（issue
        #109 深研与共享快照语义不受影响）；本方法仅个股财务季报专项路径调用，
        以 ``strict_quarterly=True`` 在既有解析点统一两条专项严格校验（不改
        共享默认行为）：元数据矛盾（报表类型合并调整 vs 显式调整口径相反）
        候选直接跳过；披露行按行级实际期证据严格匹配目标期（占位不作证据、
        日期与指标报告期矛盾拒绝、同目标期互异披露日期不采信）。
        """
        from data_provider.choice_adapter import ChoiceAdapter
        query = (f"{ChoiceAdapter.stock_code(code)} 报告期{period}的营业收入、归属于母公司所有者净利润、"
                 "经营活动产生的现金流量净额、营业成本、资产总计、负债合计，合并报表（调整）。"
                 "结果每行列出证券代码、实际报告期，未披露期不输出；同时查询各期定期报告实际披露日期。"
                 "明确单位、币种、报表类型、调整口径；无数据请保留空值，不推算。")
        data = self.query("get_stock_financials", query, deadline=deadline)
        raw = json.dumps({"code": 1, "data": data.model_dump()}, ensure_ascii=False)
        readings: dict[str, AnchorReading] = {}
        for field, keywords in _QUARTERLY_MCP_FIELD_KEYWORDS.items():
            try:
                reading = _parse_ifind_response(raw, keywords, field, period, code=code,
                                                a_share_contract=True, strict_quarterly=True)
            except SourceReadError as exc:
                if exc.reason_code != "invalid_response":
                    raise
                # Conflicting values do not erase independent disclosure evidence.
                continue
            if reading is not None:
                readings[field] = reading
        if disclosed_at_out is not None:
            target = normalize_report_period(period)[0]
            meta = data.indicators_params.get("定期报告实际披露日期", {})
            disclosed = _strict_quarterly_disclosure(data, code, target, normalize_report_period(meta.get("报告期"))[0])
            if disclosed and target and target < disclosed:
                disclosed_at_out.append(disclosed)
        if not readings and not disclosed_at_out:
            raise SourceReadError("ifind", "invalid_response")
        return readings

    def current_info_snapshot(self, code: str, *, deadline: float | None = None, current_time: Any = None) -> Dict[str, Any]:
        """一次 get_stock_info 批次：实际交易日估值/市值与正式申万行业（issue #71）。

        请求日期来自本地严格交易日历的最近已完成交易日（不用 Choice 登录、不
        用服务器 UTC 或自然日兜底；日历不可用即不发批）；供应商仍须回显实际
        日期（行日期/交易日期参数），请求日期本身不替代返回事实。
        估值复用既有锚点解析；PB 仅在表头确为“最新”且该列参数 ``基准日=
        报表截止日期`` 同时成立时按供应商证据认定为 MRQ（root 批准的 P2 范围，
        不做全局“最新→MRQ”词表映射）；其他缺失口径如实保持未知。
        行业仅消费 所属申万行业 列，分类版本未回显则保持 None，代码列缺席
        时不补造。
        """
        from src.core.trading_calendar import recent_completed_trading_sessions
        from data_provider.choice_adapter import ChoiceAdapter
        sessions = recent_completed_trading_sessions("cn", 2, current_time=current_time)
        if not sessions:
            # 无法证明最近已完成交易日时不得用「最新交易日」措辞发批：
            # 实测供应商会回显字面「最新」，估值观测日期不可证明。
            raise SourceReadError("ifind", "calendar_unavailable")
        as_of = sessions[0].isoformat()
        session_window = {session.isoformat() for session in sessions}
        # issue #73：PB 按真实验证过的精确写法请求（2026-11-02 600176 实测：模糊
        # 「市净率PB(最新)」会被供应商映射为「市净率(中证发布)（单位：%）」，无
        # MRQ 基准、生产解析拒绝）。精确指标名+基准日参数+反混诓名令一次批次
        # 取得合格读数；解析资格（表头/基准日/日期窗口）不放宽。
        question = (f"{ChoiceAdapter.stock_code(code)} 截至{as_of}的市盈率PE(TTM)、市净率(PB,最新)（基准日=报表截止日期，单位为倍）、"
                    "总市值、流通市值，以及所属申万行业（一级行业）名称与代码。每项注明实际交易日期、单位、币种和统计口径；"
                    "行业注明行业级别与截止日期。总市值与流通市值以人民币元返回；"
                    "市净率请使用市净率(PB,最新)，不使用市净率(中证发布)，不将百分比当倍数，"
                    "若此指标不支持请明确说明；无数据请留空，不推算。")
        data = self.query("get_stock_info", question, deadline=deadline)
        raw = json.dumps({"code": 1, "data": data.model_dump()}, ensure_ascii=False)
        valuation: Dict[str, AnchorReading] = {}
        for field in ("pe_ratio", "pb_ratio", "total_mv", "circ_mv"):
            reading = _parse_ifind_response(raw, _IFIND_ANCHOR_QUERIES[field][2], field, None, code=code, a_share_contract=True)
            if reading is None:
                continue
            valuation[field] = _qualify_pb_reading(reading, field, data, session_window, as_of)
        industry = _parse_industry(data, code)
        # issue #71：行业截止日期晚于严格日历请求截至日 = 供应商返回了未来日期，
        # 不可作为当前行业采用：保留实际返回日期，记明确拒绝原因（不填请求日期、
        # 不补造分类/版本），后续消费层经既有 errors 检查回落健康 Choice 补充。
        industry_as_of = str(industry.get("as_of") or "")
        if industry_as_of and industry_as_of > as_of:
            industry = {**industry, "errors": [*(industry.get("errors") or []), "industry_time_in_future"]}
        # issue #73（返修）：PB 缺合格读数时不得静默——本批实际回执含已知误映射
        # 变体（如「市净率(中证发布)（单位：%）」）时记 wrong_indicator_variant，
        # 否则记 no_qualified_reading；均作为字段级未采纳原因随聚合层 field_meta
        # 保留，不补造读数或元数据。
        pb_rejection: tuple[str, ...] = ()
        if valuation.get("pb_ratio") is None:
            pb_rejection = ("wrong_indicator_variant",) if "市净率(中证" in data.answer else ("no_qualified_reading",)
        if not valuation and not industry.get("name"):
            raise SourceReadError("ifind", "invalid_response")
        return {"valuation": valuation, "industry": industry, "requested_date": as_of, "pb_rejection": pb_rejection}

    def directed_pb_snapshot(self, code: str, *, deadline: float | None = None, current_time: Any = None) -> Dict[str, Any]:
        """单指标定向 PB 补查（issue #73 获准的每报告至多一次有界补全）。

        仅在当前资料批次未取得合格 PB（含已知中证/% 误映射变体）时由聚合层
        调用；问句/参数用 root 已捕获验证过的定向写法，解析与资格（表头「最新」
        + ``基准日=报表截止日期`` 双证据 MRQ、严格交易日历 T/T-1 观测窗口）与
        聚合批次完全同一套生产代码，不放宽任何资格。未取得合格读数时如实返回
        拒绝原因（不补造读数/元数据）。
        """
        from src.core.trading_calendar import recent_completed_trading_sessions
        from data_provider.choice_adapter import ChoiceAdapter
        sessions = recent_completed_trading_sessions("cn", 2, current_time=current_time)
        if not sessions:
            raise SourceReadError("ifind", "calendar_unavailable")
        as_of = sessions[0].isoformat()
        session_window = {session.isoformat() for session in sessions}
        question = (f"{ChoiceAdapter.stock_code(code)} 截至{as_of}的市净率(PB,最新)，基准日=报表截止日期，单位为倍。"
                    "请返回实际交易日期及该指标参数。请使用市净率(PB,最新)，不使用市净率(中证发布)，"
                    "不将百分比当倍数；若此指标不支持请明确说明，不推算。")
        data = self.query("get_stock_info", question, deadline=deadline)
        raw = json.dumps({"code": 1, "data": data.model_dump()}, ensure_ascii=False)
        reading = _parse_ifind_response(raw, _IFIND_ANCHOR_QUERIES["pb_ratio"][2], "pb_ratio", None, code=code, a_share_contract=True)
        if reading is not None:
            reading = _qualify_pb_reading(reading, "pb_ratio", data, session_window, as_of)
        # issue #73（v3 返修）：不合格读数（stale/future/口径/单位未知等）的真实
        # 原因同样随 rejection 返回——聚合层经既有 source_errors 边界保留，不
        # 丢弃被拒读数及其原因，也不伪装合格采纳。
        rejection: tuple[str, ...] = ()
        if reading is None:
            rejection = ("wrong_indicator_variant",) if "市净率(中证" in data.answer else ("no_qualified_reading",)
        else:
            reasons = reading_input_reasons(reading, "pb_ratio")
            if reasons:
                rejection = tuple(reasons)
        return {"pb_ratio": reading, "rejection": rejection, "requested_date": as_of}

    def company_profile(self, code: str, *, deadline: float | None = None) -> CompanyProfile:
        """iFinD 公司资料批次（issue #73 深研 scope 公司事实来源）。

        问句为 2026-11-02 root 授权探针真实验证过的写法；每字段保留供应商
        原文值与该列自身截止日期（列参数未提供的字段保持 None，不补造）。
        证券归属只用「证券代码」列并经既有 ``normalize_stock_code`` 规范化
        后精确匹配（叙述文本中的代码字样不构成行归属）；列匹配只接受精确
        语义列名或带认可单位后缀（``（单位：…）``）的同一列名——绝不用
        类型/比例列补控制人，空/占位单元格保持字段缺失；raw_column 记录
        实际命中列名，截止日期按该实际列名取参数元数据。
        """
        from data_provider.base import normalize_stock_code
        from data_provider.choice_adapter import ChoiceAdapter
        today = date.today().isoformat()
        question = (f"{ChoiceAdapter.stock_code(code)} 截至{today}的公司名称、主营业务描述、主要产品、"
                    "公司简介、实际控制人名称及性质。按实际数据列出各字段来源和截止日期，"
                    "无数据留空，不以概念标签推断，不推算。")
        data = self.query("get_stock_info", question, deadline=deadline)
        requested = normalize_stock_code(code)
        rows = [row for table in _ifind_tables(data.answer) for row in table]
        matched = [row for row in rows
                   if row.get("证券代码") is not None
                   and normalize_stock_code(str(row["证券代码"]).strip()) == requested]
        if len(matched) != 1:
            raise SourceReadError("ifind", "invalid_response")
        row = matched[0]
        facts: dict[str, CompanyFact] = {}
        for key, column in _COMPANY_COLUMNS.items():
            hit_column = next((col for col in row
                               if col == column or _strip_recognized_unit_suffix(col) == column), None)
            if hit_column is None:
                continue
            raw_value = str(row.get(hit_column) or "").strip()
            if raw_value in {"", "\t", "-", "--"}:
                continue
            observed = str(data.indicators_params.get(hit_column, {}).get("截止日期")
                           or data.indicators_params.get(column, {}).get("截止日期") or "").strip() or None
            facts[key] = CompanyFact(value=raw_value, observed_at=observed, raw_column=hit_column)
        if not facts:
            raise SourceReadError("ifind", "invalid_response")
        return CompanyProfile(facts=facts)

    def product_segments(self, code: str, period: str | None = None, *, deadline: float | None = None) -> ProductSegments:
        from src.config import get_config
        if self._allow_http_details and get_config().http_details_enabled:
            from data_provider.ifind_http_details import read_details
            result = read_details(code, "products", period, deadline)
            assert isinstance(result, ProductSegments)
            return result
        target = period or f"{date.today().year - 1}-12-31"
        data = self.query("get_stock_financials", f"{code} 报告期{target} 主营构成(按产品)：项目名称、收入、成本、毛利金额、毛利率，列出排名与实际财期、各字段单位、披露日期及原文链接；空值不要推算。", deadline=deadline)
        cells, errors = _ranked_cells(data, code, _PRODUCT_FIELD_PREFIXES)
        if not cells and not errors:
            # issue #73（v5）：无 cells 且无 errors 时不再一律 invalid_response——
            # 仅当成功信封中证券/分产品结构/财期证据齐备且产品单元格确为空时
            # 分类为该财期的正常无覆盖（同表整体财务值不充当产品值）；错证券/
            # 缺结构/期冲突/未来期/非空畸形仍维持原拒绝。
            no_data = _products_no_data_period(data, code)
            if no_data is None:
                raise SourceReadError("ifind", "invalid_response")
            return ProductSegments(items=[], errors=[], no_data_periods=(no_data,))
        names = [(period, row["name"].raw) for (period, rank), row in cells.items() if "name" in row]
        items = []
        for (actual, rank), row in sorted(cells.items()):
            name = row.get("name")
            if name is None or names.count((actual, name.raw)) != 1:
                errors.append("product_identity_missing_or_duplicate")
                continue
            values = {field: _detail_reading(row[field], actual, "gross_margin" if field == "gross_margin" else "revenue") for field in ("revenue", "cost", "gross_profit", "gross_margin") if field in row}
            if not any(value is not None for value in values.values()):
                errors.append("product_values_missing")
                continue
            items.append(ProductSegment(name=name.raw, rank=rank, report_date=actual, **values))
        return ProductSegments(items=items, errors=list(dict.fromkeys(errors)))

    def shareholders(self, code: str, period: str | None = None, *, deadline: float | None = None) -> IfindShareholders:
        from src.config import get_config
        if self._allow_http_details and get_config().http_details_enabled:
            from data_provider.ifind_http_details import read_details
            result = read_details(code, "holders", period, deadline)
            assert isinstance(result, IfindShareholders)
            return result
        requested = normalize_report_period(period)[0] if period else None
        if requested:
            question = f"{code} 报告期{requested} 前十大股东：各排名的股东名称、持股数量(单位股)、持股比例(单位%)；明确实际截止日期、披露日和原文链接，合计比例另列，空值不要推算。"
        else:
            question = f"{code} 截止最新已披露财期 前十大股东：各排名的股东名称、持股数量(单位股)、持股比例(单位%)；明确实际财期、披露日和原文链接，合计比例另列，空值不要推算。"
        data = self.query("get_stock_shareholders", question, deadline=deadline)
        cells, errors = _ranked_cells(data, code, {"name": "股东名称", "shares": "股东持股数量", "ratio": "股东持股比例"})
        if not cells and not errors:
            raise SourceReadError("ifind", "invalid_response")
        periods = {actual for (actual, rank), row in cells.items() if "name" in row}
        actual = max(periods) if periods else None
        names = [row["name"].raw for (row_period, rank), row in cells.items() if row_period == actual and "name" in row]
        items = []
        for (row_period, rank), row in sorted(cells.items()):
            if row_period != actual or not 1 <= rank <= 10:
                continue
            name = row.get("name")
            if name is None or names.count(name.raw) != 1:
                errors.append("holder_identity_missing_or_duplicate")
                continue
            shares = _detail_reading(row["shares"], row_period, "share_count") if "shares" in row else None
            ratio = _detail_reading(row["ratio"], row_period, "gross_margin") if "ratio" in row else None
            if shares is not None and (shares.unit != "shares" or shares.value < 0):
                shares = replace(shares, normalization_error=shares.normalization_error or "invalid_holder_quantity")
            if ratio is not None and (ratio.unit != "percentage_point" or not 0 <= ratio.value <= 100):
                ratio = replace(ratio, normalization_error=ratio.normalization_error or "invalid_holder_ratio")
            items.append(IfindHolder(name=name.raw, rank=rank, report_date=row_period, shares=shares, ratio=ratio))
        if requested and actual and actual != requested:
            errors.append("period_mismatch")
        complete = {item.rank for item in items} == set(range(1, 11)) and all(item.shares is not None and item.ratio is not None and not item.shares.normalization_error and not item.ratio.normalization_error for item in items) and not errors
        return IfindShareholders(items=items, coverage="complete" if complete else "partial", errors=list(dict.fromkeys(errors)))



    def fetch(self, code: str, field: str, period: str | None = None, *, deadline: float | None = None) -> AnchorReading | None:
        if not self.available or field not in _IFIND_ANCHOR_QUERIES:
            return None
        tool, template, keywords = _IFIND_ANCHOR_QUERIES[field]
        data = self.query(tool, template.format(code=code, period=period or ""), deadline=deadline)
        return _parse_ifind_response(json.dumps({"code": 1, "data": data.model_dump()}), keywords, field, period, code=code)

    def concept_membership(self, code: str, *, deadline: float | None = None) -> ConceptMembership:
        """个股最新所属概念（get_stock_info 适配入口，issue #45）。

        只证明最新归属；空结果、字段错误、证券不匹配、鉴权/额度拒绝、超时
        由 SourceReadError 或 ConceptMembership.errors 区分，不补造日期。
        """
        from data_provider.choice_adapter import ChoiceAdapter
        data = self.query("get_stock_info", f"{ChoiceAdapter.stock_code(code)} 所属概念", deadline=deadline)
        return _parse_concepts(data, code)


    def fetch_main_inflow_series(self, code: str, days: int = 12, *, deadline: float | None = None) -> Optional[List[Tuple[str, float]]]:
        if not self.available:
            return None
        from src.config import get_config
        from data_provider.ifind_http_daily_adapter import http_financial_participation_active

        config = get_config()
        if not (config.ifind_http_financial_first and http_financial_participation_active()):
            question = (f"{code} 近{days}个交易日内每个交易日的主力净流入额，按交易日期逐行列出；"
                        "明确真实证券代码、实际交易日期、人民币元金额单位与统计口径；"
                        "不要累计值，不要估算或前向填充。")
            return _parse_main_inflow_series(self.query("get_stock_performance", question, deadline=deadline), code)

        # 短窗口只有缩放预览。显式日历区间取得原始 CSV，补取与首查共享报告内的同一个 Future。
        from datetime import timedelta
        from src.core.trading_calendar import get_market_now
        from src.core.research_run import current_research, supplier_need_key
        from src.patches.eastmoney_patch import request_deadline
        from data_provider.mx_data_adapter import financial_refresh

        end = get_market_now("cn").date()
        start = end - timedelta(days=max(180, days * 2))
        question = (f"{code} {start:%Y%m%d}-{end:%Y%m%d} 每日主力净流入额（元），"
                    "按交易日期逐行列出证券代码、证券简称、日期和主力净流入额，返回完整时间序列或全量CSV导出。")
        run = current_research.get()
        limit = monotonic() + self._timeout
        for parent in (deadline, request_deadline.get(), run.deadline if run else None):
            if parent is not None:
                limit = min(limit, parent)

        from .ifind_daily_adapter import DataFetchError, check_attempt_alive, export_download_url, stream_export_csv
        from src.core.research_run import ResearchStopped

        def fetch() -> list[tuple[str, float]]:
            try:
                data = self.query("get_stock_performance", question, deadline=limit)
            except SourceReadError as exc:
                if run is None or exc.reason_code not in {"timeout", "http_502", "http_503", "http_504"}:
                    raise
                data = None
            check_attempt_alive()
            # 只补取无表无链接的空结果或短暂传输失败。已有表格、身份或单位
            # 证据的响应一律交严格解析，不能用重试覆盖冲突或配额拒绝。
            if run is not None and (data is None or re.fullmatch(
                r"(?:(?:未查询到|未检索到|未找到|暂无|没有|无)(?:相关|符合条件的|查询)?(?:数据|结果)"
                r"|查询结果为空)[。！! ]*",
                data.answer.strip(),
            )):
                # 独立问句避免命中 query 的首查失败；不重置 budget 或通用缓存。
                data = self.query("get_stock_performance", question + "请提供逐日明细的CSV下载链接。", deadline=limit)
                check_attempt_alive()
            assert data is not None
            url = export_download_url(data.answer)
            if not url:
                return _parse_main_inflow_series(data, code)
            try:
                raw = stream_export_csv(url)
            except TimeoutError:
                raise
            except OSError:
                raise SourceReadError("ifind", "source_error") from None
            check_attempt_alive()
            return _parse_inflow_export(data, code, raw, start, end)

        token = request_deadline.set(limit)
        try:
            check_attempt_alive()
            if run is None:
                return fetch()
            refresh = financial_refresh.get()
            key = supplier_need_key("ifind", config.data_source_contract, "flow_csv", question, refresh[1] if refresh else "")
            return run.single_fetch(key, fetch, timeout=max(0.0, limit - monotonic()))
        except ResearchStopped:
            raise
        except TimeoutError:
            raise SourceReadError("ifind", "timeout") from None
        except DataFetchError:
            raise SourceReadError("ifind", "invalid_response") from None
        finally:
            request_deadline.reset(token)


def _parse_inflow_export(data: IfindData, code: str, raw: str, start: date, end: date) -> list[tuple[str, float]]:
    """仅接收元原表，逐行核对同一回执中按亿元展示的四位小数预览。"""
    import csv
    import io

    params = data.indicators_params.get("主力净流入额", {})
    invalid = SourceReadError("ifind", "invalid_response")
    if str(params.get("单位", "")).strip() != "元" or str(params.get("币种") or "").strip() not in ("", "CNY", "人民币", "人民币元"):
        raise invalid
    tables = _ifind_tables(data.answer)
    preview = "主力净流入额（单位：亿元）"
    if len(tables) != 1 or set(tables[0][0]) != {"证券代码", "证券简称", "日期", preview}:
        raise invalid
    # 通用解析会在破损行处停止。资金表不允许只核对前缀便采纳整个导出。
    if sum(line.strip().startswith("|") for line in data.answer.splitlines()) != len(tables[0]) + 2:
        raise invalid
    rows = csv.reader(io.StringIO(raw), strict=True)
    values: dict[str, Decimal] = {}
    try:
        if next(rows, []) != ["证券代码", "证券简称", "日期", "主力净流入额"]:
            raise invalid
        dates: dict[str, date] = {}
        for security, _, day, amount in rows:
            if not _same_security(security, code) or not re.fullmatch(r"[0-9]{8}", day) or day in dates:
                raise invalid
            dates[day] = datetime.strptime(day, "%Y%m%d").date()
            if not start <= dates[day] <= end:
                raise invalid
            if amount.strip():
                if not re.fullmatch(r"-?[0-9]{1,18}(?:[.][0-9]+)?", amount):
                    raise invalid
                values[day] = Decimal(amount)
        checked: set[str] = set()
        for row in tables[0]:
            day, display = row["日期"], row[preview]
            if not _same_security(row["证券代码"], code) or day not in dates or day in checked or bool(display) != (day in values):
                raise invalid
            if display:
                # 亿元四舍五入至小数点后四位，最大舍入差 5000 元。
                if not re.fullmatch(r"-?[0-9]+(?:[.][0-9]{1,4})?", display) or abs(
                    values[day] - Decimal(display) * 100_000_000
                ) > 5000:
                    raise invalid
                checked.add(day)
        if not checked or max(values) not in checked or not any(abs(values[day]) > 5000 for day in checked):
            raise invalid
        return [(dates[day].isoformat(), float(value)) for day, value in values.items()]
    except (ValueError, DecimalException, csv.Error):
        raise invalid from None


def _parse_main_inflow_series(data: IfindData, code: str) -> List[Tuple[str, float]]:
    """严格逐日主力净流入序列：证券身份、金额单位、日期与冲突校验后才返回。

    只接受 证券代码+日期+主力净流入额（单位：元/万元/亿元）形态的行；返回
    证券与请求证券不符、金额列缺失单位或带量/股、同日金额冲突一律按无效
    响应拒绝，不静默降级（issue #71 root 反例边界）。周末空白行不产生数据行；
    金额倍率经既有归一化只换算一次。列头、指标参数与行级的每个明确单位/币种
    声明各自按原文精确校验，单元格取共享归一识别的币种：已识别非人民币、
    单位不明或声明互相矛盾（如参数回显「元」而列头标「亿元」）一律整批
    拒绝，不把外币或单位不明当人民币，不按优先级吞掉冲突；无币种但明确
    人民币金额单位（元/万元/亿元）照常接受。
    """
    series: List[Tuple[str, float]] = []
    seen: Dict[str, float] = {}
    matched = False
    rejected_other_security = False
    # 明确声明按原文精确匹配，不走归一器的模糊标签搜索（「韩元」等一般文本
    # 不得借词尾蒙混）：金额单位白名单与人民币币种别名白名单。
    units = {"元", "万元", "亿元"}
    rmb_currencies = {"人民币", "人民币元", "CNY", "RMB"}
    # issue #71：逐日金额字段按正向身份确认——去单位注解/空白后的实际 bare 必须
    # 精确等于已确认的单日字段「主力净流入额」；近N日/累计等任何其他口径列因此
    # 天然不匹配（root 反例：近5日/近20日主力净流入额曾进入逐日窗口合计），
    # 不维护禁词清单。
    daily_field_identity = "主力净流入额"
    for table in _ifind_tables(data.answer):
        if not table:
            continue
        headers = list(table[0].keys())
        if "证券代码" not in headers:
            # 无证券身份列的表不能证明行归属：整体拒绝，不挑行采用
            raise SourceReadError("ifind", "invalid_response")
        # 2026-12-04 审查补充：扩大单位接受后保留歧义拒绝——同一表内多个同
        # 逻辑金额列（不同单位标注）或单列带不同单位注解都不可解释为唯一金
        # 额列，整批拒绝（不落入首匹配误计）。
        value_columns = [h for h in headers
                         if re.sub(r"[（(][^()（）]*单位[^()（）]*[）)]", "", h).strip() == daily_field_identity]
        if len(value_columns) > 1:
            raise SourceReadError("ifind", "invalid_response")
        value_column = value_columns[0] if value_columns else None
        date_column = next((h for h in headers if h.strip() == "日期"), None)
        if value_column is None or date_column is None:
            continue
        # 列头 = 指标名 + 若干「单位/币种：值」声明（括号与四个分隔符 ；;，,
        # 一致拆分，声明前后空白不计），每个声明逐个校验、不靠首个已识别值：
        # 金额单位须唯一且为元/万元/亿元，币种须为人民币别名；指标名之外的
        # 残余文本不可解释即拒绝。
        pieces = [piece.strip() for piece in re.split(r"[（）()；;|，,]+", value_column) if piece.strip()]
        tokens = [(match[1], match[2].strip()) for piece in pieces
                  if (match := re.fullmatch(r"(单位|币种)[：:](.+)", piece))]
        column_units = {text for kind, text in tokens if kind == "单位"}
        if (len(tokens) != len(pieces) - 1 or len(column_units) > 1 or not column_units <= units
                or any(text not in rmb_currencies for kind, text in tokens if kind == "币种")):
            raise SourceReadError("ifind", "invalid_response")
        column_unit = next(iter(column_units)) if column_units else None
        bare = re.sub(r"[（(][^()（）]*单位[^()（）]*[）)]", "", value_column).strip()
        params = data.indicators_params.get(bare, {})
        param_unit = str(params.get("单位") or "").strip()
        declared = param_unit or column_unit
        if declared not in units or param_unit and column_unit and param_unit != column_unit:
            # 无法证明金额单位（缺单位、量/股、外币计价列），或参数与列头声明
            # 互相矛盾（如参数回显「元」而列头标「亿元」）——不按优先级吞掉冲突。
            logger.warning(
                "iFinD MCP main inflow amount unit rejected: %s",
                "unit_conflict" if param_unit in units and column_unit else "unit_unconfirmed",
            )
            raise SourceReadError("ifind", "invalid_response")
        currency_raw = str(params.get("币种") or "").strip()
        if currency_raw and currency_raw not in rmb_currencies:
            raise SourceReadError("ifind", "invalid_response")
        for row in table:
            if not _same_security(row.get("证券代码"), code):
                rejected_other_security = True
                continue
            # 行级明确声明（空白单元格不算声明）：币种须为人民币别名，单位须为
            # 与列头/参数一致的单位。
            for key in ("currency", "币种"):
                row_currency = str(row.get(key) or "").strip()
                if row_currency and row_currency not in rmb_currencies:
                    raise SourceReadError("ifind", "invalid_response")
            for key in ("unit", "单位"):
                row_unit = str(row.get(key) or "").strip()
                if row_unit and row_unit != declared:
                    # 行级声明与列头/参数确认的单位矛盾：与列头/参数冲突同一
                    # 诊断口径（unit_conflict，不携带原始数据），仍整批拒绝。
                    logger.warning(
                        "iFinD MCP main inflow row unit rejected: unit_conflict"
                    )
                    raise SourceReadError("ifind", "invalid_response")
            raw_date = normalize_report_period(row.get(date_column))[0]
            if raw_date is None or not str(row.get(value_column, "")).strip():
                continue
            # 已核实且一致的单位直接交给共享归一器（不再重复解释列头原注解）；
            # 单元格由共享归一识别的币种不得丢弃：非人民币即拒绝。
            value, _unit, currency, error = _ifind_number(str(row[value_column]), "", declared, "main_inflow")
            if value is None or error or currency not in (None, "CNY"):
                raise SourceReadError("ifind", "invalid_response")
            if raw_date in seen and seen[raw_date] != value:
                raise SourceReadError("ifind", "invalid_response")
            matched = True
            seen[raw_date] = value
            series.append((raw_date, value))
    if not matched or (rejected_other_security and not series):
        raise SourceReadError("ifind", "invalid_response")
    return series


class IfindSource:
    """iFinD 数据源适配器（实现 :class:`SourceAdapter`）。

    依赖注入 fetcher：测试注入同步假 fetcher 覆盖全部映射逻辑；真实
    :class:`IfindFetcher` 通过 ``IfindFetcher.get_instance()`` 注入。
    """

    name = "ifind"

    def __init__(self, fetcher: Optional[IfindFetcher] = None, *, readings: dict[str, AnchorReading] | None = None, error: str | None = None, from_config: bool = False) -> None:
        self._injected = fetcher
        self._from_config = from_config
        self._readings = readings
        self._error = error

    @property
    def _fetcher(self) -> IfindFetcher | None:
        if not self._from_config:
            return self._injected
        from src.config import get_config
        return IfindFetcher.get_instance() if getattr(get_config(), "enable_ifind_mcp", False) else None

    @property
    def available(self) -> bool:
        return bool(getattr(self._fetcher, "available", False))

    def read(
        self, code: str, field: str, period: Optional[str] = None, *, deadline: Optional[float] = None
    ) -> Optional[AnchorReading]:
        """同步读取。无 fetcher / 未知字段 / 失败 → None（fail-open）。"""
        if self._error:
            raise SourceReadError("ifind", self._error)
        if self._readings is not None:
            return self._readings.get(field)
        from src.config import get_config
        # 旧 validator 也可能仍持有已关闭的 MCP 客户端；内存快照无需出站。
        fetcher = self._fetcher
        if fetcher is None or (isinstance(fetcher, IfindFetcher) and not get_config().enable_ifind_mcp):
            return None
        if field not in _IFIND_ANCHOR_QUERIES:
            return None
        from src.core.research_run import ResearchStopped
        try:
            reading = fetcher.fetch(code, field, period, **({"deadline": deadline} if deadline is not None else {}))
        except ResearchStopped:
            raise
        except Exception as exc:  # noqa: BLE001 — fail-open
            logger.debug("[IfindSource] read %s/%s failed: %s", code, field, source_failure_reason(exc))
            raise SourceReadError("ifind", source_failure_reason(exc)) from None
        if reading is None:
            return None
        return replace(reading, source="ifind", requested_period=reading.requested_period if reading.requested_period is not None else period if field in _PERIOD_FIELDS else None)
