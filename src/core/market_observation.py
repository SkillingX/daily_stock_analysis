# -*- coding: utf-8 -*-
"""A 股行情观测时钟的纯函数层（issue #177 复审修订）。

只承载可复用的观测/时钟判定：连续盘段桶、aware 时点解析、字段组组时钟
发布。不包含任何报告文案或渲染——数据适配层（``data_provider``）依赖本
模块，而不是反向依赖含 Markdown 文案的报告业务模块。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, List, Optional, Tuple
from zoneinfo import ZoneInfo

_CN_QUOTE_TZ = ZoneInfo("Asia/Shanghai")

# 连续盘段桶（issue #177）：与 infer_market_phase 的阶段对齐——
# 上午段 09:30（含）～11:30（不含）；下午段 13:00（含）～15:00（不含，
# 收盘竞价属下午连续盘段）；15:00（含）之后为当日收盘后观测。
# 午间休市与盘前不属于任何可比连续盘段。
_AM_START = time(9, 30)
_AM_END = time(11, 30)
_PM_START = time(13, 0)
_PM_END = time(15, 0)

_PLACEHOLDER_TEXTS = {"", "-", "--", "nan", "NaT", "None", "NaTType"}


@dataclass(frozen=True)
class GroupClock:
    """字段组组时钟：同盘段内最新/最早已证贡献行时点与已验证交易日。

    ``latest_at`` 为空表示该组无可发布的统一时钟（缺证据、日期冲突或
    盘段混合）；``earliest_at`` 仅在组时钟可发布时提供范围下界。
    """

    latest_at: Optional[str]
    earliest_at: Optional[str]
    trade_date: Optional[str]


def session_segment_bucket(moment: datetime) -> Optional[str]:
    """A 股上海本地时刻 → 连续盘段桶（``am`` / ``pm`` / ``close``）。

    午间休市、盘前或无法判定的时刻返回 ``None``；naive 时刻不暗示时区，
    视为上海本地墙钟（与既有宿主展示串口径一致，但仅用于桶内一致性，
    不单独构成可比证据）。
    """
    local = moment.timetz().replace(tzinfo=None)
    if _AM_START <= local < _AM_END:
        return "am"
    if _PM_START <= local < _PM_END:
        return "pm"
    if local >= _PM_END:
        return "close"
    return None


def parse_aware_moment(value: Any) -> Optional[datetime]:
    """解析可核实的 aware 观测时点；naive/畸形返回 ``None``（不发明时区）。"""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text or text in _PLACEHOLDER_TEXTS:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("T", " ", 1))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    try:
        return moment.astimezone(_CN_QUOTE_TZ)
    except (OverflowError, OSError, ValueError):
        return None


def publish_group_clock(
    rows: List[Tuple[Optional[str], Optional[str]]],
) -> GroupClock:
    """发布字段组组时钟 ``GroupClock(latest, earliest, trade_date)``。

    组时钟只在组内全部贡献行可证同一交易日、且全部 aware 时点落在同一
    连续盘段时发布；发布值为该组同一盘段内**最新/最早已证贡献行**的
    报价时点（与贡献行的出现顺序无关）。任何一行缺时间证据、日期不全
    或互相冲突、aware 盘段混合（或盘段不可判定）都使该组时钟保持未知
    ——首行时间不冒充整组口径（issue #177）。
    """
    if not rows:
        return GroupClock(None, None, None)
    dates = {row_date for _, row_date in rows}
    group_date: Optional[str] = next(iter(dates)) if len(dates) == 1 else None
    moments = [(parse_aware_moment(row_time), row_time) for row_time, _ in rows]
    buckets = {
        session_segment_bucket(moment) if moment else None
        for moment, _ in moments
    }
    if len(buckets) == 1 and None not in buckets and group_date is not None:
        known = [item for item in moments if item[0] is not None]
        latest = max(known, key=lambda item: item[0])
        earliest = min(known, key=lambda item: item[0])
        return GroupClock(latest[1], earliest[1], group_date)
    return GroupClock(None, None, group_date)
