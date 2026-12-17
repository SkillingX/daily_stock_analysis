# -*- coding: utf-8 -*-
"""A 股市场涨跌统计的共享 DataFrame 归约器（issue #171）。

AkShare（东财/新浪）、Efinance、Tushare 的全市场快照 DataFrame 形状一致
（代码/名称/最新价/昨收/成交额，列名各有别名），涨跌统计共用同一套
A 股规则。归约输出逐字段可用的统计包：

- 价格资格与成交额资格相互独立：无效价格行不进家数与涨跌停，但不
  连带丢弃可核实的成交额；真实零（如未触及涨跌停的 0/0）原样保留；
- 只有有限正值构成可核实的成交额合计；±inf/负值/缺失均不合格，
  不得泄漏 inf 或阻止整包无效兜底；
- 缺失字段输出 ``None``；统计维度全部缺失时返回 ``None``，由调用方
  继续现有有界兜底，部分可用时保持部分可用，不做跨源拼接；
- ``observed_trade_date`` / ``observed_at`` 仅取自真正贡献家数或成交
  额的行，日期/时刻成对读取；贡献行日期冲突或格式不可核实时保持
  未知，绝不回填宿主报告时间。
- 字段组组时钟（issue #177）：价格组（家数/涨跌停）与成交额组各自
  收集贡献行的时间证据；仅在组内全部贡献行可证同一交易日、且全部
  aware 时点落在同一连续盘段时发布（``breadth_observed_*`` /
  ``amount_observed_*``），发布值为该组同盘段最新已证贡献行时点
  （与行顺序无关）。首行时间不冒充整组口径，金额组的时点不背书家数。
"""

from __future__ import annotations

import math
import re
from datetime import datetime, time
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .base import is_bse_code, is_kc_cy_stock, is_st_stock, normalize_stock_code
from .realtime_types import safe_float

# aware 时间戳的派生日期按中国市场时区解释后才能与显式交易日比对。
_CN_QUOTE_TZ = ZoneInfo("Asia/Shanghai")

_COLUMN_CANDIDATES: Dict[str, tuple[str, ...]] = {
    "code": ("代码", "股票代码", "ts_code", "stock_code"),
    "name": ("名称", "股票名称", "name"),
    "close": ("最新价", "close", "lastPrice"),
    "pre_close": ("昨收", "昨日收盘", "pre_close", "lastClose"),
    "amount": ("成交额", "amount"),
}
# 真实形状：efinance 原生列为 `最新交易日` + 宿主本地 naive `更新时间`；
# AkShare 新浪快照带 `时间戳`；Tushare daily 携带 `trade_date`、rt_k 携带
# 官方可选 `trade_time`（仅时刻，不发明日期）。
_TRADE_DATE_CANDIDATES = ("交易日期", "最新交易日", "trade_date")
_OBSERVED_AT_CANDIDATES = ("更新时间", "时间戳", "trade_time", "timestamp")
_PLACEHOLDER_TEXTS = {"", "-", "--", "nan", "NaT", "None", "NaTType"}
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_COMPACT_DATE_RE = re.compile(r"\d{8}")


def _pick_column(df: pd.DataFrame, names: tuple[str, ...]) -> Optional[str]:
    for name in names:
        if name in df.columns:
            return name
    return None


def _positive_float(value: Any) -> Optional[float]:
    """价格资格：可解析、有限且为正；停牌占位与非法值一律视为无效。"""
    number = safe_float(value)
    if number is None or not math.isfinite(number) or number <= 0:
        return None
    return number


def _qualified_amount(value: Any) -> Optional[float]:
    """成交额资格：可解析、有限且为正；零/负/±inf 均不合格。"""
    number = safe_float(value)
    if number is None or not math.isfinite(number) or number <= 0:
        return None
    return number


def normalize_trade_date(value: Any) -> Optional[str]:
    """验证并归一为 ISO 日期；格式不可核实的文本保持未知。"""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text or text in _PLACEHOLDER_TEXTS:
        return None
    candidate = text.split()[0]
    if _ISO_DATE_RE.fullmatch(candidate):
        fmt = "%Y-%m-%d"
    elif _COMPACT_DATE_RE.fullmatch(candidate):
        fmt = "%Y%m%d"
    else:
        return None
    try:
        return datetime.strptime(candidate, fmt).date().isoformat()
    except ValueError:
        return None


def parse_observed_at(value: Any) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """用 fromisoformat 验证观测时点，返回 (原文, 内嵌日历日, aware 上海日)。

    不预先剥离时区再验证：非法偏移（如 +99:99）与不可能值
    （2026-99-99T29:99:99）经 fromisoformat 直接不合格。time-only 永不
    暗示日期。第二槽是字符串自带的日历日（aware 串取其字面日期）；
    第三槽仅 aware 时间戳非 None——按中国市场时区派生。内嵌日历日是否
    可作交易日期证据由调用方按列合约决定（宿主本地展示串不得采信）。
    """
    if value is None or isinstance(value, bool):
        return None, None, None
    text = str(value).strip()
    if not text or text in _PLACEHOLDER_TEXTS:
        return None, None, None
    candidate = text.replace("T", " ", 1)
    try:
        moment = datetime.fromisoformat(candidate)
    except ValueError:
        moment = None
    if moment is None:
        try:
            time.fromisoformat(candidate)
        except ValueError:
            return None, None, None
        return text, None, None
    calendar_date = moment.date().isoformat()
    if moment.tzinfo is not None:
        shanghai_date = moment.astimezone(_CN_QUOTE_TZ).date().isoformat()
        return text, calendar_date, shanghai_date
    return text, calendar_date, None


def explicit_contradicts(
    explicit_date: Optional[str], aware_date: Optional[str]
) -> bool:
    """aware 时间戳中国市场派生日与同行已验证显式交易日是否矛盾。"""
    return explicit_date is not None and aware_date is not None and aware_date != explicit_date


# 组级贡献行时间证据：(时点原文, 已验证交易日)。
_GroupRowClock = Tuple[Optional[str], Optional[str]]


def reduce_market_stats_frame(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """把全市场行情快照 DataFrame 归约为逐字段可用的市场统计包。"""
    if df is None or df.empty:
        return None
    code_col = _pick_column(df, _COLUMN_CANDIDATES["code"])
    name_col = _pick_column(df, _COLUMN_CANDIDATES["name"])
    close_col = _pick_column(df, _COLUMN_CANDIDATES["close"])
    pre_close_col = _pick_column(df, _COLUMN_CANDIDATES["pre_close"])
    amount_col = _pick_column(df, _COLUMN_CANDIDATES["amount"])
    has_price_inputs = code_col is not None and close_col is not None and pre_close_col is not None
    if not has_price_inputs and amount_col is None:
        return None

    up_count = down_count = flat_count = 0
    limit_up_count = limit_down_count = 0
    has_priced_rows = False
    amount_total = 0.0
    has_amount_total = False

    # 观察归因：每个贡献行（金额被接受或价格行成立）只记录一次；日期与
    # 时刻按字段独立累积，兼容证据可补充（time-only 行不隐藏后续已验证
    # 日期），贡献行之间日期冲突时丢弃全部歧义证据（不冒充已核实精度）。
    observed_at: Optional[str] = None
    observed_trade_date: Optional[str] = None
    observation_conflict = False
    # issue #177：价格组（家数/涨跌停）与金额组各自收集贡献行时间证据。
    price_group_clocks: List[_GroupRowClock] = []
    amount_group_clocks: List[_GroupRowClock] = []
    date_col = _pick_column(df, _TRADE_DATE_CANDIDATES)
    time_col = _pick_column(df, _OBSERVED_AT_CANDIDATES)

    # 仅 Tushare rt_k 的 trade_time 在供应商合约上是 venue 已知时刻，
    # 其 naive 完整时间戳可作日期证据；其他展示时刻列不暗示日期。
    venue_dated_time_col = time_col == "trade_time"

    def _observe(row_index: int) -> Tuple[Optional[str], Optional[str]]:
        nonlocal observed_at, observed_trade_date, observation_conflict
        if observation_conflict:
            return None, None
        # 每个贡献行都解析时间证据：时间选定后仍需检测后续行的日期冲突。
        row_time, row_embedded_date, row_aware_date = (
            parse_observed_at(df[time_col].iat[row_index])
            if time_col is not None
            else (None, None, None)
        )
        if date_col is not None:
            # 显式交易日列权威；naive 展示时刻的内嵌日历日不作日期证据。
            row_date = normalize_trade_date(df[date_col].iat[row_index])
            if explicit_contradicts(row_date, row_aware_date):
                # aware 时间戳上海日与同行显式交易日矛盾：弃时间戳、保留日期。
                row_time = None
            elif row_date is None:
                # 显式单元格缺失/不可核实的行：回退到该行自身可核实的
                # 证据（aware 派生日，或 venue 已知完整 trade_time 内嵌
                # 日）；naive 展示时刻仍保持未知（issue #171 复审）——
                # 否则 NULL 日期+昨日 aware 时间戳的行会躲过冲突检测，
                # 混合包继续冒充当日宽度。
                row_date = row_aware_date or (
                    row_embedded_date if venue_dated_time_col else None
                )
        else:
            row_date = row_aware_date or (
                row_embedded_date if venue_dated_time_col else None
            )
        if observed_trade_date is None:
            if row_date is not None:
                observed_trade_date = row_date
        elif row_date is not None and row_date != observed_trade_date:
            observed_trade_date = None
            observed_at = None
            observation_conflict = True
            return None, None
        if row_time is not None and observed_at is None:
            observed_at = row_time
        return row_time, row_date

    names = df[name_col] if name_col is not None else pd.Series([None] * len(df))
    amounts_series = df[amount_col] if amount_col is not None else pd.Series([None] * len(df))
    # 价格输入缺失时以全 None 占位占住 zip 位置（该分支只用成交额贡献）。
    codes = df[code_col] if code_col is not None else names
    closes = df[close_col] if close_col is not None else names
    pre_closes = df[pre_close_col] if pre_close_col is not None else names
    for row_index, (code, name, current_price, pre_close, amount) in enumerate(
        zip(codes, names, closes, pre_closes, amounts_series)
    ):
        traded_amount = _qualified_amount(amount)
        raw_amount = safe_float(amount)
        price = _positive_float(current_price)
        previous_close = _positive_float(pre_close)

        # 行贡献只分类一次：金额被接受（有限正值）或价格行成立（有效价格
        # 且非真实零成交）——任一成立即记录一次观测并计入合计来源；时间
        # 证据按行归属到对应字段组（金额组与价格组可不同时钟，issue #177）。
        row_counts = bool(
            has_price_inputs
            and price is not None
            and previous_close is not None
            and not (raw_amount is not None and raw_amount == 0)
        )
        if traded_amount is not None or row_counts:
            row_time, row_group_date = _observe(row_index)
            if traded_amount is not None:
                amount_group_clocks.append((row_time, row_group_date))
            if row_counts:
                price_group_clocks.append((row_time, row_group_date))
        if traded_amount is not None:
            # 先除后加：单个有限元值缩放为亿元再累计，避免超大有限和溢出。
            amount_total += traded_amount / 1e8
            has_amount_total = True
        if not row_counts:
            continue
        if price is None or previous_close is None:  # row_counts 已保证；显式收窄类型
            continue

        has_priced_rows = True
        pure_code = normalize_stock_code(str(code))
        # daily 快照 left join 基础信息后名称可能缺失或为 pd.NA，按非 ST 处理。
        name_text = name if isinstance(name, str) else ("" if name is None else str(name))
        if is_bse_code(pure_code):
            ratio = 0.30
        elif is_kc_cy_stock(pure_code):
            ratio = 0.20
        elif is_st_stock(name_text):
            ratio = 0.05
        else:
            ratio = 0.10

        limit_up_price = np.floor(previous_close * (1 + ratio) * 100 + 0.5) / 100.0
        limit_down_price = np.floor(previous_close * (1 - ratio) * 100 + 0.5) / 100.0
        limit_up_tolerance = round(abs(previous_close * (1 + ratio) - limit_up_price), 10)
        limit_down_tolerance = round(abs(previous_close * (1 - ratio) - limit_down_price), 10)

        if abs(price - limit_up_price) <= limit_up_tolerance:
            limit_up_count += 1
        if abs(price - limit_down_price) <= limit_down_tolerance:
            limit_down_count += 1

        if price > previous_close:
            up_count += 1
        elif price < previous_close:
            down_count += 1
        else:
            flat_count += 1

    # 只有有限正的成交额构成可核实的合计（与 TickFlow 行级累加同口径）；
    # 缩放后聚合仍须有限，溢出合计不构成可信观测。
    total_amount: Optional[float] = None
    if amount_col is not None and has_amount_total and math.isfinite(amount_total):
        total_amount = amount_total

    # 已知互相矛盾的贡献日（如陈旧行与当日行混发）不构成单日统计包：
    # 混合计数会以「未知观测日」冒充当日宽度（82/强告警反例）。整包放弃
    # （返回 None），由既有 manager 继续尝试下一数据源（issue #171 复审）；
    # 真正无日期元数据的源保持既有兼容（观测未知、逐字段可用）。
    if observation_conflict:
        return None

    if not has_priced_rows and total_amount is None:
        return None

    from src.core.market_observation import publish_group_clock

    breadth_clock = publish_group_clock(price_group_clocks)
    amount_clock = publish_group_clock(amount_group_clocks)

    return {
        "up_count": up_count if has_priced_rows else None,
        "down_count": down_count if has_priced_rows else None,
        "flat_count": flat_count if has_priced_rows else None,
        "limit_up_count": limit_up_count if has_priced_rows else None,
        "limit_down_count": limit_down_count if has_priced_rows else None,
        "total_amount": total_amount,
        "observed_trade_date": observed_trade_date,
        "observed_at": observed_at,
        "breadth_observed_at": breadth_clock.latest_at,
        "breadth_first_observed_at": breadth_clock.earliest_at,
        "breadth_observed_trade_date": breadth_clock.trade_date,
        "amount_observed_at": amount_clock.latest_at,
        "amount_first_observed_at": amount_clock.earliest_at,
        "amount_observed_trade_date": amount_clock.trade_date,
    }
