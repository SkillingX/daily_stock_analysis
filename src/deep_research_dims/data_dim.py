# -*- coding: utf-8 -*-
"""S2 数据透视：纯规则装配（MA/量比/支撑阻力/52周高点距离）。

数据源：SharedContext（阶段 0 快照）。无 LLM。
筹码分布已随 issue #46 退休，数据透视不再装配 chip_structure（API 字段保留兼容为空）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, TypedDict

from pydantic import ValidationError

from data_provider.ifind_fundamental_adapter import ConceptMembership
from src.deep_research_dims.context import SharedContext
from src.deep_research_dims.dim_cache import valid_quote_price
from src.schemas.deep_research_dims import DataDim
from src.schemas.report_schema import (
    DataPerspective,
    PricePosition,
    TrendStatus,
    VolumeAnalysis,
)


def _closes(history: List[Dict[str, Any]]) -> List[float]:
    return [float(r["close"]) for r in history if r.get("close") is not None]


def _ma(values: List[float], n: int) -> Optional[float]:
    if len(values) < n:
        return None
    return round(sum(values[-n:]) / n, 4)


def _ma_alignment(closes: List[float]) -> str:
    ma5, ma10, ma20 = _ma(closes, 5), _ma(closes, 10), _ma(closes, 20)
    if ma5 is None or ma10 is None or ma20 is None:
        return "数据不足"
    if ma5 > ma10 > ma20:
        return "多头排列"
    if ma5 < ma10 < ma20:
        return "空头排列"
    return "纠缠"


def _volume_analysis(history: List[Dict[str, Any]]) -> VolumeAnalysis:
    vols = [float(r["volume"]) for r in history if r.get("volume") is not None]
    if len(vols) < 6:
        return VolumeAnalysis(volume_status="数据不足")
    base = sum(vols[-6:-1]) / 5
    ratio = round(vols[-1] / base, 2) if base else None
    status = "显著放量" if ratio and ratio >= 2 else "温和放量" if ratio and ratio >= 1.2 else "缩量" if ratio and ratio < 0.8 else "平量"
    return VolumeAnalysis(
        volume_ratio=ratio,
        volume_status=status,
        volume_meaning=f"量比 {ratio}（相对 5 日均量）" if ratio else "",
    )


def _support_resistance(history: List[Dict[str, Any]], window: int = 60) -> tuple[Optional[float], Optional[float]]:
    recent = history[-window:]
    lows = [float(r["low"]) for r in recent if r.get("low") is not None]
    highs = [float(r["high"]) for r in recent if r.get("high") is not None]
    return (round(min(lows), 2) if lows else None, round(max(highs), 2) if highs else None)


def adopt_concept_membership(ctx: SharedContext) -> Optional[ConceptMembership]:
    """阶段 0 概念归属快照（issue #51）→ 可持久化维度字段，纯还原不再出站。

    SharedContext 存的是工具公开载荷 {concepts: [{name, source, as_of_nature}],
    source, as_of_nature, error}；这里确定性地还原成已验证供应商结果并标明
    证券代码。快照为空（阶段 0 未运行/取消/超时）返回 None，原因已在
    limitations 中，不伪造空概念、不补造日期。
    """
    payload = ctx.concept_membership
    if not isinstance(payload, dict) or not payload:
        return None
    try:
        return ConceptMembership(
            code=ctx.stock_code,
            concepts=[
                str(entry["name"]).strip()
                for entry in payload.get("concepts") or []
                if isinstance(entry, dict) and str(entry.get("name") or "").strip()
            ],
            source=payload["source"],
            as_of_nature=payload["as_of_nature"],
            errors=[str(payload["error"])] if payload.get("error") else [],
        )
    except (ValidationError, KeyError):
        # 畸形载荷不阻塞报告装配；未采纳原因以阶段 0 limitations 为准。
        return None


class DailyProvenance(TypedDict):
    """DataDim 日线溯源三字段的显式窄化映射（issue #86）。"""

    daily_history_source: Optional[str]
    daily_price_mode: Optional[str]
    daily_history_as_of: Optional[str]


def daily_provenance(ctx: SharedContext) -> DailyProvenance:
    """从同一已采用共享帧确定性提取日线溯源（issue #86）。

    来源优先取 ctx.history_source（阶段 0 装配/同 run 采纳都写入）；无来源
    标签时退回最后一条记录的 data_source。截止日是已采用 bar 的最后一日；
    口径只对 iFinD 现金分红前复权窗口存在，原源兜底不发明口径。没有日线
    时三个字段均为 None，渲染层据此省略整行。
    """
    source = str(ctx.history_source or "").strip()
    if not source and ctx.history:
        last = ctx.history[-1]
        source = str(last.get("data_source") or "").strip()
    if not source or not ctx.history:
        return DailyProvenance(
            daily_history_source=None, daily_price_mode=None, daily_history_as_of=None,
        )
    from data_provider.ifind_daily_adapter import is_ifind_daily_source

    mode: Optional[str] = "前复权(现金分红)" if is_ifind_daily_source(source) else None
    as_of = str(ctx.history[-1].get("date") or "")[:10] or None
    return DailyProvenance(
        daily_history_source=source,
        daily_price_mode=mode,
        daily_history_as_of=as_of,
    )


def build_data_dim(ctx: SharedContext) -> DataDim:
    """S2：从快照装配数据透视。history 不足时维度降级。"""
    # 概念归属是独立的已验证事实（issue #51），不随历史不足降级丢失。
    concept = adopt_concept_membership(ctx)
    provenance = daily_provenance(ctx)
    closes = _closes(ctx.history)
    if len(closes) < 20:
        return DataDim(
            status="degraded",
            degraded_reason="日线历史不足 20 条，无法计算均线与点位",
            concept_membership=concept,
            **provenance,
        )

    # 行情口径（issue #117 复审）：有效实时报价才标「现价」；缺失或无效时以
    # 历史收盘作技术锚，价格序与叙事同步改标「历史收盘」（与首屏「现价不可用」、
    # 结论规则表「历史收盘参考」共用同一 valid_quote_price 边界），不用历史
    # 收盘冒充现价；日线来源已在盘面「日线窗口」行与 provenance 注明。
    has_live_quote = valid_quote_price(ctx.quote.get("price"))
    current = ctx.quote.get("price") if has_live_quote else closes[-1]
    price_label = "现价" if has_live_quote else "历史收盘"
    ma5, ma10, ma20, ma250 = _ma(closes, 5), _ma(closes, 10), _ma(closes, 20), _ma(closes, 250)
    bias = round((current - ma5) / ma5 * 100, 2) if ma5 else None
    support, resistance = _support_resistance(ctx.history)
    highs_52w = [
        float(r["high"]) for r in ctx.history[-250:] if r.get("high") is not None
    ]
    high_52w = max(highs_52w) if highs_52w else None
    dist_high = round((current - high_52w) / high_52w * 100, 2) if high_52w else None
    ma250_dev = round((current - ma250) / ma250 * 100, 2) if ma250 else None

    alignment = _ma_alignment(closes)
    assert ma5 is not None and ma10 is not None and ma20 is not None
    price_levels = sorted(((price_label, current), ("MA5", ma5), ("MA10", ma10), ("MA20", ma20)), key=lambda item: item[1])
    price_order = ""
    for index, (name, value) in enumerate(price_levels):
        if index:
            price_order += " = " if value == price_levels[index-1][1] else " < "
        price_order += f"{name}（{value:.4f}）"
    trend_score = {"多头排列": 75, "纠缠": 50, "空头排列": 30}.get(alignment, 50)
    if bias is not None:
        trend_score += 10 if bias > 3 else -10 if bias < -5 else 0
    trend_score = max(0, min(100, trend_score))

    perspective = DataPerspective(
        trend_status=TrendStatus(
            ma_alignment=alignment,
            is_bullish=alignment == "多头排列",
            trend_score=trend_score,
        ),
        price_position=PricePosition(
            current_price=current,
            ma5=ma5,
            ma10=ma10,
            ma20=ma20,
            bias_ma5=bias,
            bias_status="偏高" if bias and bias > 5 else "偏低" if bias and bias < -5 else "正常",
            support_level=support,
            resistance_level=resistance,
        ),
        volume_analysis=_volume_analysis(ctx.history),
    )
    return DataDim(
        perspective=perspective,
        ma250_deviation_pct=ma250_dev,
        distance_from_52w_high_pct=dist_high,
        concept_membership=concept,
        **provenance,
        narrative=(
            f"均线{alignment}；{price_order}。偏离 MA5 {bias}%，"
            f"距 52 周高点 {dist_high}%。" if dist_high is not None else f"均线{alignment}。"
        ),
    )
