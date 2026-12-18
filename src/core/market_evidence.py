# -*- coding: utf-8 -*-
"""A 股大盘复盘的结构化证据投影（issue #177）。

职责边界：
- 本模块是纯函数层：输入来自行情源返回的观测元数据（逐指数时点、字段组
  组时钟），输出 JSON 安全的证据字典与报告用 Markdown；不读宿主时钟、
  不发起请求、不编造观测——报告生成时间只属于报告元数据。
- 可比性门槛：指数组与宽度价格组必须同为 A 股市场、同一真实交易日、
  同一连续盘段（上午 / 下午 / 当日收盘后），且每一侧的全部成员都携带
  可核实的时点与阶段；两侧已证时点还须落在既有行情接近时点业务口径
  （``realtime_cache_ttl``，默认 600 秒）之内，宽度组内部明显更早的
  贡献行会使该组保留统计值但关闭跨字段推断。缺日期、日期冲突、跨日、
  盘前、休市、日历未知、盘段混合、两侧盘段不同或时点相距过远，一律判
  不可比——只展示各自事实，不给分化、风格轮动或下一交易日条件等因果
  判断。支持明确可证的收盘期别观测与精确时刻分开判定，date-only 常规
  报价不得强填 15:00。
"""

from __future__ import annotations

from datetime import datetime

from src.core.market_observation import (
    GroupClock,
    parse_aware_moment,
    session_segment_bucket,
)
from typing import Any, Dict, List, Optional, Tuple

# 来源标识 → 报告展示名（未知来源原样展示标识本身）。
_SOURCE_LABELS = {
    "tickflow_index_quotes": {"zh": "TickFlow 指数行情", "en": "TickFlow index quotes"},
    "tickflow_universe_quotes": {"zh": "TickFlow 全市场行情", "en": "TickFlow universe quotes"},
    "efinance_index_realtime": {"zh": "efinance 指数行情", "en": "efinance index quotes"},
    "efinance_full_market": {"zh": "efinance 全市场行情", "en": "efinance full-market quotes"},
    "akshare_eastmoney_index": {"zh": "AkShare 东财指数行情", "en": "AkShare EastMoney index quotes"},
    "akshare_sina_index_spot": {"zh": "AkShare 新浪指数行情", "en": "AkShare Sina index quotes"},
    "akshare_eastmoney_spot": {"zh": "AkShare 东财全市场行情", "en": "AkShare EastMoney full-market quotes"},
    "akshare_sina_spot": {"zh": "AkShare 新浪全市场行情", "en": "AkShare Sina full-market quotes"},
    "tushare_index_daily": {"zh": "Tushare 指数日线", "en": "Tushare index daily"},
    "tushare_daily": {"zh": "Tushare 日线", "en": "Tushare daily"},
    "tushare_rt_k": {"zh": "Tushare rt_k", "en": "Tushare rt_k"},
}

# 连续盘段展示名。
_SEGMENT_LABELS = {
    "am": {"zh": "盘中上午段", "en": "morning session"},
    "pm": {"zh": "盘中下午段", "en": "afternoon session"},
    "close": {"zh": "收盘后（当日已完成收盘）", "en": "post-close (session completed)"},
}

# 风格代表指数成对比较（issue #177 复审）：只对明确的一对代表指数下结论，
# 组内其他成员仅作事实披露，不得以组内最大值代言整组方向。
_STYLE_REPRESENTATIVES = {
    "weight": {"zh": "上证50", "en": "SSE 50", "code": "000016"},
    "growth": {"zh": "创业板指", "en": "ChiNext Composite", "code": "399006"},
}


def normalize_index_code(code: Any) -> str:
    """指数代码归一为 6 位数字（兼容 sh000001 / 000001.SH / 000001）。

    复用 data_provider.base.normalize_stock_code 的既有归一规则。
    """
    from data_provider.base import normalize_stock_code

    normalized = normalize_stock_code(str(code or "").strip())
    return normalized if normalized.isdigit() and len(normalized) == 6 else ""


def source_label(source: Optional[str], language: str) -> str:
    if not source:
        return "unknown" if language == "en" else "未知"
    labels = _SOURCE_LABELS.get(source)
    if labels is None:
        return source
    return labels["en"] if language == "en" else labels["zh"]


def segment_label(segment: Optional[str], language: str) -> str:
    if segment is None:
        return "unknown" if language == "en" else "未知"
    labels = _SEGMENT_LABELS.get(segment)
    if labels is None:
        return segment
    return labels["en"] if language == "en" else labels["zh"]


# ---------------------------------------------------------------------------
# 可比性门槛与推断（issue #177）
# ---------------------------------------------------------------------------

# 观测阶段必须落在这些有效盘段组合内（与 infer_market_phase 对齐）。
_VALID_PHASE_SEGMENTS = {
    "intraday": {"am", "pm"},
    "closing_auction": {"pm"},
    "postmarket": {"close"},
}


def _validated_clock(
    observed_at: Optional[str], observed_trade_date: Optional[str]
) -> Tuple[Optional[str], Optional[str], List[str]]:
    """校验单侧观测时钟，返回 ``(交易日, 盘段, 原因码列表)``。

    拒绝：缺日期、缺/naive 时点、aware 派生日与宣称交易日冲突、盘前、
    午间休市、非交易日、日历未知以及阶段与盘段不符的观测。
    """
    from src.core.trading_calendar import MarketPhase, infer_market_phase

    if not observed_trade_date:
        return None, None, ["date_missing"]
    moment = parse_aware_moment(observed_at)
    if moment is None:
        return observed_trade_date, None, ["segment_unknown"]
    if moment.date().isoformat() != observed_trade_date:
        return None, None, ["time_invalid"]
    phase = infer_market_phase("cn", current_time=moment)
    segment = session_segment_bucket(moment)
    if phase not in _VALID_PHASE_SEGMENTS or segment not in _VALID_PHASE_SEGMENTS.get(
        phase.value if isinstance(phase, MarketPhase) else str(phase), set()
    ):
        return None, None, ["time_invalid"]
    return observed_trade_date, segment, []


def build_market_evidence(
    *,
    indices: List[Dict[str, Any]],
    breadth_counts: Optional[Dict[str, Optional[int]]],
    total_amount: Optional[float],
    breadth_clock: Optional[GroupClock],
    amount_clock: Optional[GroupClock],
    source: Optional[str],
    proximity_seconds: int = 600,
) -> Dict[str, Any]:
    """把逐字段观测证据投影为可比性判定与受控推断。

    输入全部来自行情源返回的观测元数据；本函数不读宿主时钟——报告生成
    时间只属于报告元数据，不补任何观测。``proximity_seconds`` 复用仓库
    既有 ``realtime_cache_ttl``（默认 600 秒）作为两侧已证时点的接近
    窗口与组内跨度上限，不新增环境变量。
    """
    reasons: List[str] = []

    # 指数组：每个用于比较的指数都要携带可核实时点与阶段。
    index_facts: List[Dict[str, Any]] = []
    index_dates: set[str] = set()
    index_segments: set[str] = set()
    index_moments: List[datetime] = []
    for fact in indices or []:
        entry = dict(fact)
        entry["in_comparison"] = False
        trade_date, segment, clock_reasons = _validated_clock(
            fact.get("observed_at"), fact.get("observed_trade_date")
        )
        if clock_reasons:
            for code in clock_reasons:
                reasons.append(f"index_{code}")
        else:
            entry["in_comparison"] = True
            index_dates.add(trade_date or "")
            index_segments.add(segment or "")
            moment = parse_aware_moment(fact.get("observed_at"))
            if moment is not None:
                index_moments.append(moment)
        index_facts.append(entry)

    index_group: Optional[Dict[str, Optional[str]]] = None
    if not index_facts:
        reasons.append("indices_missing")
    elif len(index_dates) == 1 and len(index_segments) == 1:
        index_group = {
            "date": next(iter(index_dates)) or None,
            "segment": next(iter(index_segments)) or None,
        }
    else:
        reasons.append("index_date_conflict" if len(index_dates) > 1 else "index_segment_conflict")

    # 宽度价格组：只有价格组自己的组时钟可为家数背书；新包显式未知保持
    # 未知，不回填整包时点。
    breadth_entry: Optional[Dict[str, Any]] = None
    breadth_group: Optional[Dict[str, Optional[str]]] = None
    breadth_latest_moment: Optional[datetime] = None
    range_earliest_moment: Optional[datetime] = None
    if breadth_clock is None and breadth_counts is None:
        reasons.append("breadth_missing")
    else:
        clock = breadth_clock or GroupClock(None, None, None)
        breadth_entry = {
            "observed_at": clock.latest_at,
            "first_observed_at": clock.earliest_at,
            "observed_trade_date": clock.trade_date,
            "source": source,
            # 家数/涨跌停数值随价格组时钟一起披露（None=源端未取得）。
            "counts": {
                "up": (breadth_counts or {}).get("up"),
                "down": (breadth_counts or {}).get("down"),
                "flat": (breadth_counts or {}).get("flat"),
            },
            "limits": {
                "limit_up": (breadth_counts or {}).get("limit_up"),
                "limit_down": (breadth_counts or {}).get("limit_down"),
            },
        }
        trade_date, segment, clock_reasons = _validated_clock(clock.latest_at, clock.trade_date)
        for code in clock_reasons:
            reasons.append(f"breadth_{code}")
        if not clock_reasons:
            breadth_group = {"date": trade_date, "segment": segment}
            breadth_latest_moment = parse_aware_moment(clock.latest_at)
            # 跨组证据门槛要求范围完整：上下界齐备、同交易日、次序有效；
            # 旧整包时点或新包缺一端不当作范围完整（一点组 earliest=latest
            # 已完整）。范围不可证时保留组统计、关闭跨字段推断。
            if clock.earliest_at:
                earliest_moment = parse_aware_moment(clock.earliest_at)
                earliest_segment = (
                    session_segment_bucket(earliest_moment) if earliest_moment else None
                )
                if (
                    earliest_moment is None
                    or breadth_latest_moment is None
                    or earliest_moment.date().isoformat() != trade_date
                    or earliest_moment > breadth_latest_moment
                    # 已解析的最早当地盘段必须与最新已验证盘段一致
                    # （午休/盘前端点与下午段混同不可作范围下界）。
                    or earliest_segment != segment
                ):
                    reasons.append("breadth_range_unknown")
                else:
                    range_earliest_moment = earliest_moment
            else:
                reasons.append("breadth_range_unknown")

    # 金额组独立披露，从不参与可比判定。
    amount_entry: Optional[Dict[str, Any]] = None
    if amount_clock is not None or total_amount is not None:
        clock = amount_clock or GroupClock(None, None, None)
        amount_entry = {
            "total_amount": total_amount,
            "observed_at": clock.latest_at,
            "observed_trade_date": clock.trade_date,
            "source": source,
        }

    comparable = not reasons and index_group is not None and breadth_group is not None
    if comparable and index_group is not None and breadth_group is not None:
        if index_group["date"] != breadth_group["date"]:
            reasons.append("breadth_date_mismatch")
            comparable = False
        elif index_group["segment"] != breadth_group["segment"]:
            reasons.append("segment_mismatch")
            comparable = False
        else:
            # 同一算式约束参与比较的完整观测区间：指数全体 + 宽度组
            # earliest/latest，最大减最小一次（复用 realtime_cache_ttl
            # 业务口径，不另堆隐含阈值；issue #177 复审）。
            span_moments = list(index_moments)
            if breadth_latest_moment is not None:
                span_moments.append(breadth_latest_moment)
            if range_earliest_moment is not None:
                span_moments.append(range_earliest_moment)
            if len(span_moments) >= 2:
                span = (max(span_moments) - min(span_moments)).total_seconds()
                if span > proximity_seconds:
                    reasons.append("observation_range_exceeded")
                    comparable = False

    judgments = _build_judgments(
        index_facts=index_facts,
        comparable=comparable,
        breadth_counts=breadth_counts if comparable else None,
    )

    return {
        "comparable": comparable,
        "reasons": reasons,
        "index_group": index_group,
        "breadth_group": breadth_group,
        "indices": index_facts,
        "breadth": breadth_entry,
        "amount": amount_entry,
        "judgments": judgments,
    }


def _direction(value: float) -> Optional[str]:
    if value > 0:
        return "up"
    if value < 0:
        return "down"
    return None


def _build_judgments(
    *,
    index_facts: List[Dict[str, Any]],
    comparable: bool,
    breadth_counts: Optional[Dict[str, Optional[int]]],
) -> Dict[str, Any]:
    """受控推断：只有可比且必需值齐全时才给出；缺失值单列不进方向统计。"""
    judgments: Dict[str, Any] = {
        "divergence": None,
        "style": None,
        "conditions": [],
    }
    comparable_indices = [
        fact for fact in index_facts if fact.get("in_comparison")
    ]
    up = breadth_counts.get("up") if breadth_counts else None
    down = breadth_counts.get("down") if breadth_counts else None

    if not comparable or up is None or down is None or not comparable_indices:
        return judgments

    measured = [fact for fact in comparable_indices if fact.get("change_pct") is not None]
    excluded = [
        str(fact.get("code"))
        for fact in comparable_indices
        if fact.get("change_pct") is None
    ]
    ups = sum(1 for fact in measured if float(fact["change_pct"]) > 0)
    downs = sum(1 for fact in measured if float(fact["change_pct"]) < 0)
    flats = len(measured) - ups - downs
    index_direction: Optional[str] = None
    if ups > downs:
        index_direction = "up"
    elif downs > ups:
        index_direction = "down"
    breadth_direction = _direction(float(up) - float(down))
    participants = [
        {"code": str(fact.get("code")), "name": str(fact.get("name") or fact.get("code"))}
        for fact in measured
    ]
    if index_direction is not None and breadth_direction is not None:
        judgments["divergence"] = {
            "diverged": index_direction != breadth_direction,
            "index_direction": index_direction,
            "breadth_direction": breadth_direction,
            "up_ratio": float(up) / float(up + down) if (up + down) else None,
            "excluded_indices": excluded,
            "flat_count_index": flats,
            "participants": participants,
        }
    elif excluded:
        judgments["divergence"] = {
            "diverged": None,
            "index_direction": index_direction,
            "breadth_direction": breadth_direction,
            "up_ratio": float(up) / float(up + down) if (up + down) else None,
            "excluded_indices": excluded,
            "flat_count_index": flats,
            "participants": participants,
        }

    judgments["style"] = _build_style_judgment(comparable_indices)
    judgments["conditions"] = _build_next_session_conditions(
        divergence=judgments["divergence"],
        up=up,
        down=down,
        measured=measured,
    )
    return judgments


def _build_style_judgment(comparable_indices: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """风格代表指数成对比较：一次观测只能作「轮动线索」，持平或缺代表不给出。"""
    sides: Dict[str, Tuple[str, float]] = {}
    for side, spec in _STYLE_REPRESENTATIVES.items():
        for fact in comparable_indices:
            if (
                normalize_index_code(fact.get("code")) == spec["code"]
                and fact.get("change_pct") is not None
            ):
                sides[side] = (str(fact.get("name") or fact.get("code")), float(fact["change_pct"]))
                break
    if {"weight", "growth"} - set(sides):
        return None
    weight_name, weight_change = sides["weight"]
    growth_name, growth_change = sides["growth"]
    if weight_change == growth_change:
        return None
    if weight_change > growth_change:
        leader = "weight"
        leader_name, leader_change = weight_name, weight_change
        laggard_name, laggard_change = growth_name, growth_change
    else:
        leader = "growth"
        leader_name, leader_change = growth_name, growth_change
        laggard_name, laggard_change = weight_name, weight_change
    return {
        "leader": leader,
        "leader_name": leader_name,
        "leader_change": leader_change,
        "laggard_name": laggard_name,
        "laggard_change": laggard_change,
    }


def _build_next_session_conditions(
    *,
    divergence: Optional[Dict[str, Any]],
    up: int,
    down: int,
    measured: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """下一交易日关注条件（语言无关结构；文本在渲染时生成）。

    阈值只使用已核实的家数占比与「各自本次观测价」；不跨不同指数点位
    合成单一价格阈值，也不使用 0 占位（issue #177 复审）。
    """
    if up + down <= 0 or not measured:
        return []
    up_ratio = float(up) / float(up + down)
    direction = divergence.get("index_direction") if divergence else None
    # 联合条件需要两个方向都明确：指数平盘、家数持平或成员缺失导致
    # 方向无法判断时，只保留可用事实并暂停条件，绝不走单侧看多默认。
    if divergence is None or divergence.get("diverged") is None or direction is None:
        return []
    prices_available = all(
        isinstance(fact.get("current"), (int, float))
        and not isinstance(fact.get("current"), bool)
        and float(fact["current"]) > 0
        for fact in measured
    )
    if divergence is not None and divergence.get("diverged"):
        index_up = divergence.get("index_direction") == "up"
        breadth_up = divergence.get("breadth_direction") == "up"
        # 方向感知：指数偏强看家数回升、指数偏弱看指数修复；
        # 指数续跌对「指数弱/家数强」是分化加深，不是观察作废（issue #177 复审）。
        return [
            {
                "kind": "converge",
                "index_up": index_up,
                "breadth_up": breadth_up,
                "up_ratio": up_ratio,
                "prices_available": prices_available,
            },
            {
                "kind": "void" if index_up else "deepen",
                "index_up": index_up,
                "breadth_up": breadth_up,
                "up_ratio": up_ratio,
                "prices_available": prices_available,
            },
        ]
    return [
        {
            "kind": "continue",
            "up_ratio": up_ratio,
            "direction": direction,
            "prices_available": prices_available,
        },
        {
            "kind": "invalidate",
            "up_ratio": up_ratio,
            "direction": direction,
            "prices_available": prices_available,
        },
    ]


def condition_text(condition: Dict[str, Any], language: str) -> str:
    zh = language != "en"
    ratio_text = f"{float(condition.get('up_ratio') or 0.0):.0%}"
    kind = condition.get("kind")
    index_up = condition.get("index_up") is not False
    weak = condition.get("direction") == "down"
    prices = condition.get("prices_available") is not False
    levels = (
        ("各自本次观测价" if zh else "their respective observed levels")
        if prices
        else ("当日收盘方向" if zh else "this session's closing direction")
    )

    if zh:
        if kind == "converge":
            if prices:
                if index_up:
                    return (
                        "确认条件：若下一交易日上涨家数占比回升至 50% 上方"
                        "且可比指数保持在各自本次观测价上方，指数与宽度的分化趋于收敛。"
                    )
                return (
                    "确认条件：若下一交易日可比指数回升至各自本次观测价上方"
                    "且上涨家数占比保持在 50% 上方，指数与宽度的分化趋于收敛。"
                )
            if index_up:
                return (
                    "确认条件（多头收敛）：若下一交易日多数可比指数延续收涨"
                    "且上涨家数占比不低于 50%，指数与宽度的分化趋于收敛。"
                )
            return (
                "确认条件（空头收敛）：若下一交易日多数可比指数止跌收平或收涨"
                "且上涨家数占比保持在 50% 上方，指数与宽度的分化趋于收敛。"
            )
        if kind == "void":
            if prices:
                return (
                    "失效条件：若下一交易日可比指数多数跌破各自本次观测价，分化观察作废。"
                )
            return "失效条件（同向失效）：若下一交易日多数可比指数转为收跌，分化观察作废。"
        if kind == "deepen":
            if prices:
                return (
                    "加深条件：若下一交易日可比指数继续跌破各自本次观测价"
                    "且上涨家数仍占多数，分化进一步扩大。"
                )
            return (
                "加深条件（同向延续）：若下一交易日多数可比指数延续收跌"
                "且上涨家数仍占多数，分化进一步扩大。"
            )
        # continue / invalidate（同向延续与失效）
        if prices:
            if weak:
                if kind == "continue":
                    return (
                        "延续条件：可比指数保持在各自本次观测价下方"
                        f"且上涨家数占比不高于 {ratio_text}。"
                    )
                return (
                    f"失效条件：任一可比指数升破各自本次观测价或上涨占比高于 {ratio_text}。"
                )
            if kind == "continue":
                return (
                    "延续条件：可比指数保持在各自本次观测价上方"
                    f"且上涨家数占比不低于 {ratio_text}。"
                )
            return (
                f"失效条件：任一可比指数跌破各自本次观测价或上涨占比低于 {ratio_text}。"
            )
        if weak:
            if kind == "continue":
                return (
                    "延续条件（同向延续）：若下一交易日多数可比指数延续收跌"
                    f"且上涨家数占比不高于 {ratio_text}。"
                )
            return (
                f"失效条件：若下一交易日多数可比指数转为收涨或上涨占比高于 {ratio_text}。"
            )
        if kind == "continue":
            return (
                "延续条件（同向延续）：若下一交易日多数可比指数延续收涨"
                f"且上涨家数占比不低于 {ratio_text}。"
            )
        return (
            f"失效条件：若下一交易日多数可比指数转为收跌或上涨占比低于 {ratio_text}。"
        )

    if not prices:
        # 缺真实观察价：仅用已定义的涨跌方向（多头/空头收敛、同向延续/
        # 失效），不做价格点位表述。
        if kind == "converge":
            if index_up:
                return (
                    "Confirmation (bullish convergence): if a majority of the comparable indices close higher "
                    "next session and the advancer ratio stays at or above 50%, "
                    "the index/breadth divergence converges."
                )
            return (
                "Confirmation (bearish convergence): if a majority of the comparable indices stop falling or close flat "
                "next session while the advancer ratio stays above 50%, "
                "the index/breadth divergence converges."
            )
        if kind == "void":
            return (
                "Invalidation (same-direction invalidation): if a majority of the comparable indices close lower "
                "next session, the divergence watch is void."
            )
        if kind == "deepen":
            return (
                "Escalation (same-direction continuation): if a majority of the comparable indices keep closing lower "
                "while advancers stay in the majority, the divergence widens."
            )
        if weak:
            if kind == "continue":
                return (
                    "Continuation (same-direction continuation): if a majority of the comparable indices keep closing lower "
                    f"next session and the advancer ratio stays at or below {ratio_text}."
                )
            return (
                f"Invalidation: if a majority of the comparable indices turn higher or the advancer ratio rises above {ratio_text}."
            )
        if kind == "continue":
            return (
                "Continuation (same-direction continuation): if a majority of the comparable indices keep closing higher "
                f"next session and the advancer ratio stays at or above {ratio_text}."
            )
        return (
            f"Invalidation: if a majority of the comparable indices turn lower or the advancer ratio drops below {ratio_text}."
        )
    if kind == "converge":
        if index_up:
            return (
                "Confirmation: if the advancer ratio recovers above 50% next session while the comparable indices "
                "hold above their respective observed levels, the index/breadth divergence converges."
            )
        return (
            "Confirmation: if the comparable indices recover above their respective observed levels next session "
            "while the advancer ratio stays above 50%, the index/breadth divergence converges."
        )
    if kind == "void":
        return (
            "Invalidation: if a majority of the comparable indices fall below their respective observed levels "
            "next session, the divergence watch is void."
        )
    if kind == "deepen":
        return (
            "Escalation: if the comparable indices keep falling below their respective observed levels "
            "while advancers stay in the majority, the divergence widens."
        )
    if weak:
        if kind == "continue":
            return (
                "Continuation: comparable indices hold below their respective observed levels "
                f"and the advancer ratio stays at or below {ratio_text}."
            )
        return (
            f"Invalidation: any comparable index rises above its respective observed level "
            f"or the advancer ratio rises above {ratio_text}."
        )
    if kind == "continue":
        return (
            "Continuation: comparable indices hold above their respective observed levels "
            f"and the advancer ratio stays at or above {ratio_text}."
        )
    return (
        f"Invalidation: any comparable index falls below its respective observed level "
        f"or the advancer ratio drops below {ratio_text}."
    )

def _format_change_pct(change_pct: Any, language: str) -> str:
    if change_pct is None:
        return "missing" if language == "en" else "缺失"
    return f"{float(change_pct):+.2f}%"


def divergence_statement(divergence: Optional[Dict[str, Any]], language: str) -> str:
    zh = language != "en"
    if divergence is None:
        return (
            "可比时段内指数方向未定，分化判断不给出。"
            if zh
            else "Index direction is undecided in the comparable window; no divergence judgment is issued."
        )
    if divergence.get("diverged") is None:
        return (
            "部分可比指数涨跌幅缺失（已单列），分化判断不给出。"
            if zh
            else "Some comparable index changes are missing (listed separately); no divergence judgment is issued."
        )
    if divergence.get("diverged"):
        if divergence.get("index_direction") == "up":
            return (
                "可比时段内指数偏强（多数上涨）而下跌家数占多，指数与宽度出现分化。"
                if zh
                else "In the comparable window indices lean positive (majority up) while decliners dominate: index and breadth diverge."
            )
        return (
            "可比时段内指数偏弱（多数下跌）而上涨家数占多，指数与宽度出现分化。"
            if zh
            else "In the comparable window indices lean negative (majority down) while advancers dominate: index and breadth diverge."
        )
    return (
        "可比时段内指数与涨跌家数方向一致，未出现分化事实。"
        if zh
        else "In the comparable window index direction and breadth agree; no divergence fact is observed."
    )


def style_statement(style: Optional[Dict[str, Any]], language: str) -> Optional[str]:
    if style is None:
        return None
    zh = language != "en"
    leader_name = str(style.get("leader_name") or "")
    laggard_name = str(style.get("laggard_name") or "")
    leader_change = style.get("leader_change")
    laggard_change = style.get("laggard_change")
    if zh:
        return (
            f"代表指数成对比较：{leader_name}（{float(leader_change):+.2f}%）强于"
            f"{laggard_name}（{float(laggard_change):+.2f}%）"
            "——一次观测仅作轮动线索；组内其余代理仅在上表按事实披露，不作组内推断。"
        )
    return (
        f"Representative pair: {leader_name} ({float(leader_change):+.2f}%) led "
        f"{laggard_name} ({float(laggard_change):+.2f}%)"
        " — a single observation, cited only as a rotation clue; other proxies are disclosed as facts above without group inference."
    )


# 观测/推断边界的原因码 → 报告展示文案。
_REASON_TEXTS = {
    "indices_missing": {"zh": "指数行情缺失", "en": "index quotes missing"},
    "breadth_missing": {"zh": "市场统计缺失", "en": "market stats missing"},
    "index_date_missing": {"zh": "指数观测日未知", "en": "index observation date unknown"},
    "index_segment_unknown": {"zh": "指数观测时点缺失或不可核实盘段", "en": "index observation time missing or unverifiable session"},
    "index_time_invalid": {"zh": "指数观测时点无效（盘前/休市/非交易日/日历未知/与宣称日期冲突）", "en": "index observation time invalid (pre-market/non-trading/unknown calendar/date conflict)"},
    "index_date_conflict": {"zh": "指数观测日互相冲突", "en": "index observation dates conflict"},
    "index_segment_conflict": {"zh": "指数观测盘段不一致", "en": "index observation sessions differ"},
    "breadth_date_missing": {"zh": "家数观测日未知", "en": "breadth observation date unknown"},
    "breadth_segment_unknown": {"zh": "家数观测时点缺失或不可核实盘段", "en": "breadth observation time missing or unverifiable session"},
    "breadth_time_invalid": {"zh": "家数观测时点无效（盘前/休市/非交易日/日历未知/与宣称日期冲突）", "en": "breadth observation time invalid"},
    "breadth_date_mismatch": {"zh": "家数与指数观测日不同", "en": "breadth and index observation dates differ"},
    "segment_mismatch": {"zh": "家数与指数观测盘段不同（同日上/下午）", "en": "breadth and index observation sessions differ (same day)"},
    "observation_range_exceeded": {"zh": "参与比较的观测时点范围超过行情接近窗口", "en": "observation time range exceeds the realtime proximity window"},
    "breadth_range_unknown": {"zh": "宽度组观测范围不完整（缺少最早/最新下界或次序无效）", "en": "breadth observation range incomplete (missing earliest/latest bound or invalid order)"},
}


def _reason_text(code: str, language: str) -> str:
    texts = _REASON_TEXTS.get(code)
    if texts is None:
        return code
    return texts["en"] if language == "en" else texts["zh"]


def render_evidence_section(
    evidence: Dict[str, Any],
    language: str = "zh",
    amount_unit: str = "亿",
) -> str:
    """把证据投影渲染为报告用的确定性 Markdown 章节。"""
    zh = language != "en"
    title = "### 数据核验（事实与推断边界）" if zh else "### Data Verification (facts vs. inference boundary)"
    preamble = (
        "> 下列字段逐项来自行情源返回的观测；推断仅在证据可比时给出，报告生成时间不作为观测时点。"
        if zh
        else "> Every field below comes from provider-reported observations. Inference is issued only when evidence is comparable; the report generation time is never used as an observation time."
    )
    unknown = "unknown" if language == "en" else "未知"
    missing = "missing" if language == "en" else "缺失"
    header = (
        "| 字段 | 数值 | 观测时点 | 源端交易日 | 来源 |\n"
        "|------|------|----------|------------|------|"
        if zh
        else
        "| Field | Value | Observed time | Source trade date | Source |\n"
        "|------|------|---------------|-------------------|--------|"
    )

    rows: List[str] = []
    change_label = "change %" if language == "en" else "涨跌幅"
    for fact in evidence.get("indices") or []:
        name = str(fact.get("name") or fact.get("code") or unknown)
        value = _format_change_pct(fact.get("change_pct"), language)
        at_cell = str(fact.get("observed_at")) if fact.get("observed_at") else unknown
        date_cell = str(fact.get("observed_trade_date")) if fact.get("observed_trade_date") else unknown
        source_cell = source_label(fact.get("source"), language)
        rows.append(f"| {name} {change_label} | {value} | {at_cell} | {date_cell} | {source_cell} |")

    breadth = evidence.get("breadth")
    breadth_observed_cell = ""
    breadth_date_cell = ""
    if breadth is not None:
        # 观测列：组内最新已证时点，双界齐备时附最早补注；源端交易日独立成列。
        breadth_observed_cell = (
            str(breadth.get("observed_at")) if breadth.get("observed_at") else unknown
        )
        first_at = breadth.get("first_observed_at")
        if first_at and breadth.get("observed_at"):
            breadth_observed_cell += (
                f"（最早 {first_at}）" if zh else f" (earliest {first_at})"
            )
        breadth_date_cell = (
            str(breadth.get("observed_trade_date"))
            if breadth.get("observed_trade_date")
            else unknown
        )
    breadth_source_cell = source_label((breadth or {}).get("source"), language)
    judgments = evidence.get("judgments") or {}
    divergence = judgments.get("divergence")
    # 家数/涨跌停数值经由分析层注入 evidence.breadth.counts / limits。
    counts = breadth.get("counts") if isinstance(breadth, dict) else None
    limits = breadth.get("limits") if isinstance(breadth, dict) else None
    if isinstance(counts, dict):
        up, down, flat = counts.get("up"), counts.get("down"), counts.get("flat")
        counts_value = "/".join(missing if v is None else str(v) for v in (up, down, flat))
        rows.append(
            f"| {'涨跌家数（涨/跌/平）' if zh else 'Advancers/Decliners/Flat'} | {counts_value} "
            f"| {breadth_observed_cell} | {breadth_date_cell} | {breadth_source_cell} |"
        )
    if isinstance(limits, dict):
        limit_up, limit_down = limits.get("limit_up"), limits.get("limit_down")
        limits_value = "/".join(missing if v is None else str(v) for v in (limit_up, limit_down))
        rows.append(
            f"| {'涨停/跌停' if zh else 'Limit-up/Down'} | {limits_value} "
            f"| {breadth_observed_cell} | {breadth_date_cell} | {breadth_source_cell} |"
        )

    amount = evidence.get("amount")
    if amount is not None and amount.get("total_amount") is not None:
        at_cell = str(amount.get("observed_at")) if amount.get("observed_at") else unknown
        date_cell = (
            str(amount.get("observed_trade_date")) if amount.get("observed_trade_date") else unknown
        )
        value_text = f"{float(amount['total_amount']):.1f} ({amount_unit})"
        rows.append(
            f"| {'两市成交额' if zh else 'Aggregate turnover'} | {value_text} | {at_cell} | {date_cell} "
            f"| {source_label(amount.get('source'), language)} |"
        )

    lines: List[str] = [title, "", preamble, "", header]
    lines.extend(rows)

    comparable = bool(evidence.get("comparable"))
    index_group = evidence.get("index_group") or {}
    breadth_group = evidence.get("breadth_group") or {}
    if comparable:
        same_date = index_group.get("date") or breadth_group.get("date")
        same_segment = segment_label(index_group.get("segment"), language)
        verdict = (
            f"- {'证据可比性' if zh else 'Comparability'}: "
            + (
                f"可比——同市场、同交易日 {same_date}、同为{same_segment}。"
                if zh
                else f"comparable — same market, same trade date {same_date}, same {same_segment}."
            )
        )
        lines.append(verdict)
    else:
        reasons = "；".join(_reason_text(code, language) for code in evidence.get("reasons") or [])
        lines.append(
            f"- {'证据可比性' if zh else 'Comparability'}: "
            + (f"不可比（{reasons}）——仅展示上述事实，分化、风格轮动与下一交易日条件本次不给出。"
               if zh
               else f"not comparable ({reasons}) — facts only; divergence, rotation and next-session conditions are withheld.")
        )

    if divergence is not None or comparable:
        lines.append(
            f"- {'指数与宽度分化（推断）' if zh else 'Index/breadth divergence (inference)'}: "
            + divergence_statement(divergence if comparable else None, language)
        )
    style_text = style_statement(judgments.get("style") if comparable else None, language)
    if style_text:
        lines.append(
            f"- {'风格相对强弱（轮动线索）' if zh else 'Style relative strength (rotation clue)'}: {style_text}"
        )
    conditions = judgments.get("conditions") if comparable else []
    if conditions:
        lines.append(
            f"- {'下一交易日关注条件（推断）' if zh else 'Next-session watch conditions (inference)'}:"
        )
        lines.extend(f"  - {condition_text(condition, language)}" for condition in conditions)

    return "\n".join(lines)
