# -*- coding: utf-8 -*-
"""内置 A 股规则选股引擎（默认关闭，显式启用）。

策略语义 pinned 自旧 AlphaSift 八策略 YAML（``strategies/screening/``，
派生自 AlphaSift revision 9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf，
Apache-2.0，注册表见 ``legacy_strategies``）。本模块按上游 Apache-2.0
许可移植其过滤、评分与风控语义，并保留归因。

默认策略 :data:`STRATEGY_ID`（dual_low）保持 #180 起的既有行为：因子数据
全部来自快照时点字段，零模型生成调用。其余 pinned 策略中带日线硬过滤的
（volume_breakout / shrink_pullback）经调用方注入的日线取数回调获取严格
合格的已完成日线特征；引擎本身仍无 IO。全部策略不发起任何模型生成调用。
"""

from __future__ import annotations

import json
import logging
import math
import re
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, cast

import icontract as icontract_mod
import numpy as np
import pandas as pd

from src.core.market_policy import MarketDisabledError, require_market
from src.core.trading_calendar import MarketPhase
from src.services.screening.legacy_strategies import (
    STRATEGY_IDS,
    ScreeningStrategyDefinition,
    get_strategy_definition,
)

logger = logging.getLogger(__name__)

STRATEGY_ID = "dual_low"
STRATEGY_VERSION = "1.2"
STRATEGY_MARKET = "cn"
ENGINE_ID = "builtin"
ENGINE_VERSION = 1

# 有日线硬过滤的策略集合（pinned YAML 派生；注册表在导入期静态判定）。
DAILY_FILTER_KEYS = (
    "change_60d_min",
    "change_60d_max",
    "require_ma_bullish",
    "require_price_above_ma20",
    "signal_score_min",
    "macd_status_whitelist",
    "rsi_status_whitelist",
    "breakout_20d_pct_min",
    "breakout_20d_pct_max",
    "range_20d_pct_max",
    "volume_ratio_20d_min",
    "volume_ratio_20d_max",
    "body_pct_min",
    "body_pct_max",
    "pullback_to_ma20_pct_min",
    "pullback_to_ma20_pct_max",
    "consolidation_days_20d_min",
    "consolidation_days_20d_max",
    "volatility_20d_pct_min",
    "volatility_20d_pct_max",
    "max_drawdown_20d_pct_min",
    "max_drawdown_20d_pct_max",
    "atr_20_pct_min",
    "atr_20_pct_max",
)


def requires_daily_features(filters: Mapping[str, Any]) -> bool:
    """该硬过滤配置是否消费日线特征（pinned 策略仅两个命中）。"""
    return any(key in filters for key in DAILY_FILTER_KEYS)


# 旧实现遗留兼容别名：日线特征回调类型。
DailyFeatureFetcher = Callable[[List[str]], Dict[str, Dict[str, Any]]]
DailyFeatureFetcherFactory = Callable[[str], DailyFeatureFetcher]

# --- 策略常量（pinned：上游 dual_low.yaml v1.2） -----------------------------

HARD_FILTERS: Dict[str, Any] = {
    "exclude_st": True,
    "amount_min": 50_000_000,          # 元（当日成交额下限）
    "pe_ttm_min": 0,                   # 包含（>= 0）
    "pe_ttm_max": 15,                  # 包含（<= 15）
    "pb_min": 0,                       # 包含（>= 0）
    "pb_max": 2.0,                     # 包含（<= 2.0）
    "market_cap_min": 5_000_000_000,   # 元（总市值 50 亿）
    "market_cap_max": 300_000_000_000,  # 元（总市值 3000 亿）
    "price_min": 3,                    # 元
    "price_max": 80,                   # 元
    "change_pct_min": -4.5,            # %
    "change_pct_max": 4.5,             # %
}

FACTOR_WEIGHTS: Dict[str, float] = {
    "value": 0.34,
    "stability": 0.20,
    "liquidity": 0.14,
    "momentum": 0.10,
    "activity": 0.10,
    "reversal": 0.06,
    "size": 0.06,
}

# dual_low scoring_profile 对上游默认 profile 的覆盖项；其余沿用上游默认。
SCORING_PROFILE_OVERRIDES: Dict[str, float] = {
    "momentum_chase_start_pct": 2.5,
    "momentum_chase_penalty_slope": 18.0,
    "momentum_downside_start_pct": -2.5,
    "activity_ideal_volume_ratio": 1.2,
    "activity_ideal_turnover_rate": 2.0,
    "activity_high_volume_ratio": 4.0,
    "activity_high_turnover_rate": 8.0,
    "stability_hot_change_pct": 4.0,
    "stability_high_turnover_rate": 8.0,
    "stability_high_volume_ratio": 4.0,
}

RISK_PROFILE_OVERRIDES: Dict[str, float] = {
    "chase_change_pct": 5.0,
    "abnormal_volume_ratio": 4.0,
    "high_turnover_rate": 8.0,
}

PORTFOLIO_BUCKETS: Dict[str, Tuple[str, ...]] = {
    "金融": ("券商", "银行", "保险"),
    "地产链": ("地产", "房地产", "建材", "家居", "物业"),
    "周期": ("钢铁", "煤炭", "有色", "化工"),
}
PORTFOLIO_MAX_SAME_BUCKET = 2
PORTFOLIO_CONCENTRATION_PENALTY = 3.0

# --- 上游默认 scoring / risk profile（仅引擎实际消费的键） --------------------
# 缺省值 pinned 自上游默认 profile；策略 YAML 的 scoring_profile/risk_profile
# 只覆盖这里已存在的键（未知的键忽略，与上游语义一致）。dual_low 的
# overrides 与其 YAML 完全一致，结果与 #180 数值行为相同。

_DEFAULT_SCORING_PROFILE: Dict[str, float] = {
    "momentum_base": 60.0,
    "momentum_intraday_slope": 5.0,
    "momentum_chase_start_pct": 5.0,
    "momentum_chase_penalty_slope": 10.0,
    "momentum_downside_start_pct": -2.0,
    "momentum_downside_penalty_slope": 3.0,
    "momentum_60d_base": 55.0,
    "momentum_60d_slope": 0.9,
    "momentum_60d_overheat_pct": 45.0,
    "momentum_60d_overheat_penalty_slope": 0.8,
    "momentum_60d_breakdown_pct": -20.0,
    "momentum_60d_breakdown_penalty_slope": 0.7,
    "macd_bullish_bonus": 6.0,
    "macd_bearish_penalty": 8.0,
    "reversal_ideal_change_pct": -3.0,
    "reversal_distance_penalty_slope": 13.0,
    "reversal_collapse_start_pct": -8.0,
    "reversal_collapse_penalty_slope": 10.0,
    "reversal_chase_start_pct": 1.0,
    "reversal_chase_penalty_slope": 8.0,
    "rsi_oversold_bonus": 10.0,
    "rsi_overbought_penalty": 14.0,
    "activity_volume_ratio_distance_slope": 15.0,
    "activity_ideal_volume_ratio": 2.0,
    "activity_high_volume_ratio": 5.0,
    "activity_high_volume_ratio_penalty_slope": 8.0,
    "activity_ideal_turnover_rate": 4.0,
    "activity_turnover_distance_slope": 8.0,
    "activity_high_turnover_rate": 12.0,
    "activity_high_turnover_penalty_slope": 5.0,
    "stability_base": 78.0,
    "stability_change_abs_penalty_slope": 3.0,
    "stability_hot_change_pct": 7.0,
    "stability_hot_change_penalty_slope": 5.0,
    "stability_high_turnover_rate": 10.0,
    "stability_high_turnover_penalty_slope": 2.0,
    "stability_high_volume_ratio": 5.0,
    "stability_high_volume_ratio_penalty_slope": 4.0,
    "stability_invalid_pe_penalty": 18.0,
    "stability_low_daily_quality_score": 80.0,
    "stability_low_daily_quality_penalty_slope": 0.35,
    "stability_bad_daily_quality_flag_penalty": 8.0,
    "theme_heat_unknown_score": 50.0,
    "theme_heat_change_slope": 6.0,
    "theme_heat_rank_bonus": 10.0,
    "theme_heat_trend_min_observations": 2.0,
    "theme_heat_trend_slope": 0.8,
    "theme_heat_trend_bonus_cap": 10.0,
    "theme_heat_cooling_penalty_slope": 0.8,
    "theme_heat_cooling_penalty_cap": 12.0,
    "theme_heat_persistence_min_score": 60.0,
    "theme_heat_persistence_slope": 0.08,
    "theme_heat_persistence_bonus_cap": 6.0,
    "theme_heat_cooling_score_penalty_slope": 0.6,
    "theme_heat_cooling_score_penalty_cap": 10.0,
    "theme_heat_overheat_score": 88.0,
    "theme_heat_overheat_penalty_slope": 0.5,
}

_DEFAULT_RISK_PROFILE: Dict[str, float] = {
    "chase_change_pct": 8.0,
    "chase_points": 4.0,
    "breakdown_change_pct": -7.0,
    "breakdown_points": 3.5,
    "abnormal_volume_ratio": 6.0,
    "abnormal_volume_ratio_points": 3.0,
    "high_turnover_rate": 15.0,
    "high_turnover_points": 3.0,
    "invalid_pe_points": 3.0,
    "high_pb": 8.0,
    "high_pb_points": 2.0,
    "weak_signal_score": 45.0,
    "weak_signal_points": 2.5,
    "macd_bearish_points": 2.0,
    "rsi_overbought_points": 1.5,
    "low_daily_quality_score": 70.0,
    "low_daily_quality_points": 2.0,
    "bad_daily_quality_flag_points": 3.0,
    "stale_daily_cache_points": 2.5,
    "fallback_daily_errors_points": 1.5,
    "fetch_failed_daily_points": 6.0,
}

RISK_MAX_PENALTY = 12.0
RISK_VETO_HIGH = False

_ST_DELIST_PATTERN = re.compile(r"ST|退")

# 硬过滤直接消费的数值列：这些列保留原始十进制文本伴随列做精确阈值判定。
_HARD_FILTER_NUMERIC_COLUMNS = (
    "price",
    "change_pct",
    "amount",
    "total_mv",
    "pe_ttm",
    "pb_ratio",
    "volume_ratio",
    "turnover_rate",
)

_SNAPSHOT_NUMERIC_COLUMNS = (
    "price",
    "change_pct",
    "amount",
    "total_mv",
    "circ_mv",
    "pe_ttm",
    "pb_ratio",
    "volume_ratio",
    "turnover_rate",
)

# 评分消费的可选板块热度列：进入规范快照定义（持久化与复算共用），
# 缺失按 NaN 中性处理。这些列非硬过滤，不需要精确文本伴随列。
_THEME_HEAT_NUMERIC_COLUMNS: Tuple[str, ...] = (
    "board_heat_score",
    "board_heat_latest_score",
    "board_heat_trend_score",
    "board_heat_persistence_score",
    "board_heat_cooling_score",
    "board_heat_observations",
    "industry_heat_score",
    "concept_heat_score",
    "industry_change_pct",
    "industry_rank",
)

# 东财 clist 全市场快照（fetch_full_market_spot_frame 的 raw f 字段）→ 标准列。
# 财务口径：f115 为市盈率 TTM，与 dual_low v1.2 阈值 pe_ttm 名实一致；
# 不使用 f9（动态市盈率），也不做动态口径到 TTM 语义的替换。
# f124 是供应商行情观测时间戳（Unix 秒），用于行级时钟资格与披露。
_EASTMONEY_CLIST_COLUMN_MAP: Dict[str, Tuple[str, ...]] = {
    "code": ("f12",),
    "name": ("f14",),
    "price": ("f2",),
    "change_pct": ("f3",),
    "amount": ("f6",),
    "total_mv": ("f20",),
    "circ_mv": ("f21",),
    "pe_ttm": ("f115",),
    "pb_ratio": ("f23",),
    "volume_ratio": ("f10",),
    "turnover_rate": ("f8",),
    "industry": ("f100",),
    "market_flag": ("f13",),
    "observed_at": ("f124",),
}

PE_TTM_CALIBER = "eastmoney_clist_f115_pe_ttm"
PE_TTM_CALIBER_NOTE = "pe_ttm 为东方财富 clist f115 市盈率 TTM 口径"

# 供应商文本字段（name/industry）的规范长度上限，与内置选股结果契约
# （BuiltinScreeningCandidate.name/industry max_length=80）一致；超出部分
# 在归一化边界一次性截断，超长供应商字段不得制造落库后崩溃历史的运行。
PROVIDER_TEXT_MAX_LENGTH = 80


def normalize_snapshot(raw: pd.DataFrame, *, source: str = "eastmoney_clist") -> pd.DataFrame:
    """把供应商快照原始列归一化为引擎标准列。

    - 东财 clist 源：f 字段按 ``_EASTMONEY_CLIST_COLUMN_MAP`` 绑定解析，
      pe_ttm 取 f115（TTM 口径），observed_at 取 f124（Unix 秒）。
    - 代码只接受整体为 6 位数字的值（拒绝内嵌/混合标识符）；
      f13 市场标志与代码前缀矛盾时该行判为不匹配。
    - 归一化输出即规范快照定义（``SNAPSHOT_STORE_COLUMNS``）：硬过滤数值
      列带原始十进制文本伴随列，非有限数值按缺失处理，文本字段截断到
      契约长度。评分、持久化与重启复算消费同一份规范定义。
    """
    if source != "eastmoney_clist":
        raise ValueError(f"unsupported snapshot source: {source}")
    df = pd.DataFrame(raw).copy()
    for target, candidates in _EASTMONEY_CLIST_COLUMN_MAP.items():
        if target in df.columns:
            continue
        found = next((c for c in candidates if c in df.columns), None)
        if found is not None:
            df = df.rename(columns={found: target})
    for column in (*_SNAPSHOT_NUMERIC_COLUMNS, *_THEME_HEAT_NUMERIC_COLUMNS):
        if column not in df.columns:
            continue
        if column in _HARD_FILTER_NUMERIC_COLUMNS:
            # 硬过滤边界保留供应商原始十进制文本：pd.to_numeric 的 float64
            # 会丢超精度字面量（如 15.000000000000000001 被舍入为 15.0），
            # 阈值判定必须用原始精度，float 转换推迟到资格判定之后。
            df[f"{column}__text"] = df[column].map(_raw_decimal_text)
        numeric = pd.to_numeric(df[column], errors="coerce")
        assert isinstance(numeric, pd.Series), "Series 输入的 to_numeric 返回 Series"
        # 非有限值（±Inf）在归一化边界按缺失处理，评分、风控与覆盖
        # 不再各自兜底。
        df[column] = numeric.replace([np.inf, -np.inf], np.nan)
    if "code" in df.columns:
        df["code"] = df["code"].map(_normalize_a_share_code)
    if "name" in df.columns:
        df["name"] = df["name"].map(_safe_name)
    if "observed_at" in df.columns:
        df["observed_at"] = df["observed_at"].map(_parse_vendor_timestamp)
    if "industry" not in df.columns:
        df["industry"] = ""
    return df.reset_index(drop=True)


def _snapshot_store_columns() -> Tuple[str, ...]:
    """规范快照定义：归一化输出、评分输入与持久化载荷共用的列清单。

    包含全部资格相关字段：身份（code/name/market_flag）、硬过滤数值列及
    其精确十进制文本伴随列、软因子可用性（volume_ratio/turnover_rate）、
    circ_mv、industry、行级观测时钟（observed_at）与评分消费的可选板块
    热度列（缺失按 NaN 中性，复算与 live 同一口径）。
    """
    columns: List[str] = ["code", "name", "market_flag"]
    for column in _SNAPSHOT_NUMERIC_COLUMNS:
        columns.append(column)
        if column in _HARD_FILTER_NUMERIC_COLUMNS:
            columns.append(f"{column}__text")
    columns.extend(("industry", "observed_at"))
    columns.extend(_THEME_HEAT_NUMERIC_COLUMNS)
    return tuple(columns)


SNAPSHOT_STORE_COLUMNS: Tuple[str, ...] = _snapshot_store_columns()


def restore_snapshot_frame(payload: Dict[str, Any]) -> pd.DataFrame:
    """存储的列式快照 JSON → 归一化输入帧（与 normalize_snapshot 同一定义）。

    observed_at 统一按 ISO8601 解析并还原为 Asia/Shanghai 时区时间戳，
    保证重启复算与原始运行的行级时钟、去重签名、会话窗口判定完全一致；
    不按首行推断格式——整数秒与带小数秒的 ISO 混合不得丢行。
    """
    frame = pd.DataFrame(payload["rows"], columns=payload["columns"])
    if "observed_at" in frame.columns:
        parsed = pd.to_datetime(
            frame["observed_at"], utc=True, format="ISO8601", errors="coerce"
        )
        assert isinstance(parsed, pd.Series), "Series 输入的 to_datetime 返回 Series"
        frame["observed_at"] = parsed.dt.tz_convert(ZoneInfo("Asia/Shanghai"))
    return frame


def _raw_decimal_text(value: Any) -> Optional[str]:
    """原始单元格 → 有限十进制文本；缺失/不可解析/非有限返回 None。"""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    return str(number) if number.is_finite() else None


def _parse_vendor_timestamp(value: Any) -> Optional[pd.Timestamp]:
    """东财 f124 Unix 秒 → 带时区（Asia/Shanghai）时间戳；无效返回 None。"""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    try:
        seconds = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not seconds.is_finite() or seconds <= 0:
        return None
    try:
        return pd.Timestamp.fromtimestamp(float(seconds), tz=ZoneInfo("Asia/Shanghai"))
    except (OverflowError, OSError, ValueError):
        return None


def _classify_market_flag(market_flag: Any) -> Tuple[str, Optional[int]]:
    """f13 显式市场标志三态分类：``("missing"|"valid"|"malformed", 归一值)``。

    - ``missing``：真缺失哨兵（None、pandas 缺失填充 NaN、空串/"nan"/
      "none"/"<na>" 占位）——一致性判定不猜，按跳过处理；
    - ``valid``：可明确解释为 0/1 的数值等价（int/float/Decimal 与
      "0"/"1"/"0.0"/"1.0" 等数值文本），直接与 Decimal 0/1 精确比较；
    - ``malformed``：显式给出但无法解释或超出 0/1 域（如 2、"2"、
      1.000000000000000001、false/true 布尔、±Inf）——按市场标志不合格
      剔除并计入 ``market_mismatch_rows`` 披露，不得当作缺失混过一致性
      检查；重放判定与原始运行一致。
    """
    if market_flag is None:
        return "missing", None
    if isinstance(market_flag, bool):
        # bool 是 int 子类，必须先于数值分支：显式 false/true 是畸形标志。
        return "malformed", None
    if isinstance(market_flag, (int, float, Decimal)):
        number = Decimal(str(market_flag))
    else:
        text = str(market_flag).strip()
        if not text or text.lower() in {"nan", "none", "<na>"}:
            return "missing", None
        try:
            number = Decimal(text)
        except InvalidOperation:
            return "malformed", None
    if not number.is_finite():
        if number.is_nan():
            # NaN 是 pandas 缺失填充哨兵（如 dict 行缺键），与真缺失同路径。
            return "missing", None
        # ±Inf 是显式非有限供应商值：不合格计数，不按缺失跳过。
        return "malformed", None
    if number == 0:
        return "valid", 0
    if number == 1:
        return "valid", 1
    return "malformed", None


def _market_flag_matches_code(market_flag: Any, code: str) -> bool:
    """f13 市场标志（1=沪，0=深/北）与 6 位代码前缀一致性。

    缺失不猜（跳过）；显式畸形或域外值判为不匹配，与域矛盾一并计入
    ``market_mismatch_rows`` 披露。
    """
    status, flag = _classify_market_flag(market_flag)
    if status == "missing":
        return True
    if status == "malformed":
        return False
    if flag == 1:
        return code.startswith("6")
    return not code.startswith("6")


def _normalize_a_share_code(value: Any) -> str:
    """A 股 6 位代码归一化：只接受整体为 6 位数字（或等价整数）的值。

    含前后缀、内嵌或混合的标识符（如 ``sh600000``、``600000.SH``、
    ``ABC600000``）一律返回空串，不得从自由文本中抠取代码。
    """
    if value is None:
        return ""
    if isinstance(value, float):
        if math.isnan(value):
            return ""
        if value.is_integer():
            value = int(value)
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "<na>"}:
        return ""
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    if len(text) == 6 and text.isdigit():
        return text
    return ""


def _safe_name(value: Any) -> str:
    """供应商文本字段归一化：strip、哨兵值置空、截断到契约长度。"""
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"nan", "none", "<na>"}:
        return ""
    return text[:PROVIDER_TEXT_MAX_LENGTH]


# 沪/深普通 A 股代码段（沪主板 600/601/603/605、科创板 688 与存托凭证 689、
# 深主板/中小板 000/001/002/003、创业板 300/301）。
_MAIN_BOARD_PREFIXES = (
    "600",
    "601",
    "603",
    "605",
    "688",
    "689",
    "000",
    "001",
    "002",
    "003",
    "300",
    "301",
)


def _is_bse_ordinary_equity(code: str) -> bool:
    """北交所普通股段：430xxx、920xxx、830xxx-839xxx、870xxx-879xxx。

    排除 81xxxx（北交可转债）、82xxxx（优先股）、88xxxx（申购/指数）。
    """
    head = code[:3]
    return (
        head in ("430", "920")
        or "830" <= head <= "839"
        or "870" <= head <= "879"
    )


def is_ordinary_a_share_code(code: str) -> bool:
    """A 股普通股票代码准入：6 位数字且落在已知沪/深/京股票段内。

    `_market_tag` 只能识别外市场（us/hk），不能区分 A 股普通股与
    可转债/ETF/B 股/申购等非股票证券；本准入按公开代码段白名单判定。
    """
    text = str(code or "").strip()
    if len(text) != 6 or not text.isdigit():
        return False
    return text.startswith(_MAIN_BOARD_PREFIXES) or _is_bse_ordinary_equity(text)


def _dec(value: Any) -> Optional[Decimal]:
    """安全转 Decimal；缺失/非有限返回 None（阈值判定按缺失处理）。"""
    if value is None:
        return None
    try:
        if isinstance(value, float) and not math.isfinite(value):
            return None
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not result.is_finite():
        return None
    return result


def _field(row: pd.Series, column: str) -> Any:
    value = row.get(column)
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _is_missing(value: Any) -> bool:
    return _dec(value) is None


@icontract_mod.ensure(
    lambda result, row, column: (result is False) or (not _is_missing(_field(row, column))),
    "硬过滤判定通过时字段不得缺失（未知不得当作通过）",
)
def _passes_numeric_filter(row: pd.Series, column: str, *, min_value: Any, max_value: Any) -> bool:
    """闭区间数值过滤；缺失或不可解析不通过（对齐上游 ge/le + notna）。

    优先使用供应商原始十进制文本（``{column}__text``）做精确阈值判定，
    避免 float64 转换在边界值上改变资格结果。
    """
    raw_text = row.get(f"{column}__text") if hasattr(row, "get") else None
    value = _dec(raw_text) if raw_text else _dec(_field(row, column))
    if value is None:
        return False
    if min_value is not None:
        bound = _dec(min_value)
        if bound is None or value < bound:
            return False
    if max_value is not None:
        bound = _dec(max_value)
        if bound is None or value > bound:
            return False
    return True


def _passes_st_filter(row: pd.Series) -> bool:
    """ST/退市名称排除；名称缺失不通过——未知名称不得当作确认正常。"""
    name = _safe_name(row.get("name"))
    if not name:
        return False
    return _ST_DELIST_PATTERN.search(name) is None


# 过滤器名 → (列, min 键, max 键)；exclude_st 单独处理。
_NUMERIC_FILTER_SPECS: Tuple[Tuple[str, str, Optional[str], Optional[str]], ...] = (
    ("amount_min", "amount", "amount_min", None),
    ("pe_ttm_min", "pe_ttm", "pe_ttm_min", None),
    ("pe_ttm_max", "pe_ttm", None, "pe_ttm_max"),
    ("pb_min", "pb_ratio", "pb_min", None),
    ("pb_max", "pb_ratio", None, "pb_max"),
    ("market_cap_min", "total_mv", "market_cap_min", None),
    ("market_cap_max", "total_mv", None, "market_cap_max"),
    ("price_min", "price", "price_min", None),
    ("price_max", "price", None, "price_max"),
    ("change_pct_min", "change_pct", "change_pct_min", None),
    ("change_pct_max", "change_pct", None, "change_pct_max"),
    ("volume_ratio_min", "volume_ratio", "volume_ratio_min", None),
    ("turnover_rate_min", "turnover_rate", "turnover_rate_min", None),
)

# 日线特征过滤器名 → (特征列, 类型)；数值取 filters[key]，bool 需真值，
# whitelist 需成员命中。特征列在日线富化后存在；缺失即不通过（fail-closed）。
# (过滤键, 特征列)：bool 过滤键带 require_ 前缀，特征列名不带。
_DAILY_BOOL_FILTERS: Tuple[Tuple[str, str], ...] = (
    ("require_ma_bullish", "ma_bullish"),
    ("require_price_above_ma20", "price_above_ma20"),
)
_DAILY_NUMERIC_FILTERS: Tuple[Tuple[str, str], ...] = (
    ("change_60d_min", "change_60d"),
    ("change_60d_max", "change_60d"),
    ("signal_score_min", "signal_score"),
    ("breakout_20d_pct_min", "breakout_20d_pct"),
    ("breakout_20d_pct_max", "breakout_20d_pct"),
    ("range_20d_pct_max", "range_20d_pct"),
    ("volume_ratio_20d_min", "volume_ratio_20d"),
    ("volume_ratio_20d_max", "volume_ratio_20d"),
    ("body_pct_min", "body_pct"),
    ("body_pct_max", "body_pct"),
    ("pullback_to_ma20_pct_min", "pullback_to_ma20_pct"),
    ("pullback_to_ma20_pct_max", "pullback_to_ma20_pct"),
    ("consolidation_days_20d_min", "consolidation_days_20d"),
    ("consolidation_days_20d_max", "consolidation_days_20d"),
    ("volatility_20d_pct_min", "volatility_20d_pct"),
    ("volatility_20d_pct_max", "volatility_20d_pct"),
    ("max_drawdown_20d_pct_min", "max_drawdown_20d_pct"),
    ("max_drawdown_20d_pct_max", "max_drawdown_20d_pct"),
    ("atr_20_pct_min", "atr_20_pct"),
    ("atr_20_pct_max", "atr_20_pct"),
)
_DAILY_WHITELIST_FILTERS: Tuple[Tuple[str, str], ...] = (
    ("macd_status_whitelist", "macd_status"),
    ("rsi_status_whitelist", "rsi_status"),
)


def apply_hard_filters(
    df: pd.DataFrame,
    filters: Optional[Mapping[str, Any]] = None,
) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """按 pinned 顺序逐步应用硬过滤，返回过滤结果与瀑布计数。

    ``filters`` 缺省为 dual_low 的 pinned 常量（向后兼容）。
    """
    active_filters: Mapping[str, Any] = (
        HARD_FILTERS if filters is None else filters
    )
    waterfall: List[Dict[str, Any]] = []
    current = df
    if active_filters.get("exclude_st"):
        mask = current.apply(_passes_st_filter, axis=1)
        assert isinstance(mask, pd.Series), "apply(axis=1) 返回按行 Series"
        removed = int((~mask).sum())
        missing_count = int(current.apply(lambda row: not _safe_name(row.get("name")), axis=1).sum())
        waterfall.append(
            {
                "filter": "exclude_st",
                "before": len(current),
                "after": int(mask.sum()),
                "removed": removed,
                "removed_missing": missing_count,
                "removed_out_of_range": removed - missing_count,
            }
        )
        current = current.loc[mask.to_numpy(dtype=bool)]
    for name, column, min_key, max_key in _NUMERIC_FILTER_SPECS:
        min_value = active_filters.get(min_key) if min_key else None
        max_value = active_filters.get(max_key) if max_key else None
        if min_value is None and max_value is None:
            continue
        missing_count = int(current.apply(lambda row, col=column: _is_missing(_field(row, col)), axis=1).sum())
        mask = current.apply(
            lambda row, col=column, lo=min_value, hi=max_value: _passes_numeric_filter(
                row, col, min_value=lo, max_value=hi
            ),
            axis=1,
        )
        assert isinstance(mask, pd.Series), "apply(axis=1) 返回按行 Series"
        removed = int((~mask).sum())
        waterfall.append(
            {
                "filter": name,
                "before": len(current),
                "after": int(mask.sum()),
                "removed": removed,
                "removed_missing": missing_count,
                "removed_out_of_range": removed - missing_count,
            }
        )
        current = current.loc[mask.to_numpy(dtype=bool)]
    return current, waterfall


def apply_daily_hard_filters(
    df: pd.DataFrame, filters: Mapping[str, Any]
) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """对已富化日线特征的帧应用日线硬过滤（缺失特征即不通过）。

    步骤顺序固定：bool → 数值 min/max → whitelist；命名与 YAML 键一致。
    """
    waterfall: List[Dict[str, Any]] = []
    current = df

    def _record(name: str, mask: pd.Series) -> None:
        nonlocal current
        removed = int((~mask).sum())
        waterfall.append(
            {
                "filter": name,
                "before": len(current),
                "after": int(mask.sum()),
                "removed": removed,
            }
        )
        current = current.loc[mask.to_numpy(dtype=bool)]

    for name, column in _DAILY_BOOL_FILTERS:
        if not filters.get(name):
            continue
        if column not in current.columns:
            current[column] = False
        _record(name, cast(pd.Series, current[column] == True))  # noqa: E712
    for key, column in _DAILY_NUMERIC_FILTERS:
        threshold = filters.get(key)
        if threshold is None:
            continue
        bound = _dec(threshold)
        if bound is None:
            continue
        if column not in current.columns:
            current[column] = np.nan
        numeric = _numeric_column(current, column)
        mask = (
            numeric.ge(float(bound))
            if key.endswith("_min")
            else numeric.le(float(bound))
        ) & numeric.notna()
        _record(key, cast(pd.Series, mask))
    for key, column in _DAILY_WHITELIST_FILTERS:
        allowed = filters.get(key)
        if not allowed:
            continue
        allowed_set = {str(item) for item in allowed}
        if column not in current.columns:
            current[column] = ""
        _record(key, cast(pd.Series, current[column].astype(str).isin(allowed_set)))
    return current, waterfall


# --- 评分（移植上游 scorer.py 公式；排名分依赖同一快照池，可复算） ----------

# 引擎可消费的全部因子（theme_heat 消费板块热度列；topic_alignment 无
# pinned 策略赋权，不实现）。


def normalized_factor_weights(
    weights: Optional[Mapping[str, float]] = None,
) -> Dict[str, float]:
    source = FACTOR_WEIGHTS if weights is None else weights
    normalized = {k: max(float(v), 0.0) for k, v in source.items()}
    total = sum(normalized.values())
    if total <= 0:
        return {"value": 0.4, "liquidity": 0.2, "momentum": 0.2, "activity": 0.2}
    return {k: v / total for k, v in normalized.items()}


def effective_params(strategy_id: str = STRATEGY_ID) -> Dict[str, Any]:
    """本次部署生效的规则参数快照（随运行持久化，供复算与审计）。"""
    definition = get_strategy_definition(strategy_id)
    portfolio = definition.portfolio_profile
    return {
        "engine_id": ENGINE_ID,
        "engine_version": ENGINE_VERSION,
        "strategy_id": definition.strategy_id,
        "strategy_version": definition.version,
        "market": STRATEGY_MARKET,
        "hard_filters": dict(definition.hard_filters),
        "factor_weights": dict(definition.factor_weights),
        "effective_factor_weights": normalized_factor_weights(
            definition.factor_weights
        ),
        "pe_ttm_caliber": PE_TTM_CALIBER,
        "scoring_profile": _scoring_profile(definition),
        "risk_profile": _risk_profile(definition),
        "risk_max_penalty": RISK_MAX_PENALTY,
        "risk_veto_high": RISK_VETO_HIGH,
        "portfolio": {
            "buckets": {
                str(key): [str(item) for item in value]
                for key, value in (portfolio.get("buckets") or {}).items()
            },
            "max_same_bucket": int(
                portfolio.get("max_same_bucket", PORTFOLIO_MAX_SAME_BUCKET)
            ),
            "concentration_penalty": float(
                portfolio.get("concentration_penalty", PORTFOLIO_CONCENTRATION_PENALTY)
            ),
        },
    }


def _scoring_profile(
    definition: Optional[ScreeningStrategyDefinition] = None,
) -> Dict[str, float]:
    if definition is None or definition.strategy_id == STRATEGY_ID:
        profile = dict(_DEFAULT_SCORING_PROFILE)
        profile.update(SCORING_PROFILE_OVERRIDES)
        return profile
    profile = dict(_DEFAULT_SCORING_PROFILE)
    for key, value in definition.scoring_profile.items():
        if key in profile:
            profile[key] = float(value)
    return profile


def _risk_profile(
    definition: Optional[ScreeningStrategyDefinition] = None,
) -> Dict[str, float]:
    if definition is None or definition.strategy_id == STRATEGY_ID:
        profile = dict(_DEFAULT_RISK_PROFILE)
        profile.update(RISK_PROFILE_OVERRIDES)
        return profile
    profile = dict(_DEFAULT_RISK_PROFILE)
    for key, value in definition.risk_profile.items():
        if key in profile:
            profile[key] = float(value)
    return profile


def _numeric_column(df: pd.DataFrame, column: str) -> pd.Series:
    """类型化边界：把快照列收窄为数值 Series（缺失与非有限 coerce 为 NaN）。

    pandas-stubs 对 ``pd.to_numeric`` 的返回推断过宽；在边界处收窄一次，
    评分表达式内部保持 ``pd.Series`` 类型，无需行级忽略。非有限值在此
    统一按缺失处理，评分、风控与覆盖共用同一语义。
    """
    if column not in df.columns:
        return pd.Series(float("nan"), index=df.index)
    numeric = pd.to_numeric(df[column], errors="coerce")
    assert isinstance(numeric, pd.Series), "Series 输入的 to_numeric 返回 Series"
    return numeric.replace([np.inf, -np.inf], np.nan)


def _log10_series(values: pd.Series) -> pd.Series:
    """类型化边界：np.log10 的返回按 Series 收窄（输入已是正数 clip 后的 Series）。"""
    return cast(pd.Series, np.log10(values))


def _rank_score(series: pd.Series, *, lower_is_better: bool, na_score: float = 50.0) -> pd.Series:
    numeric = pd.to_numeric(series, errors="coerce")
    if int(numeric.notna().sum()) == 0:
        return pd.Series(float(na_score), index=series.index)
    ranks = numeric.rank(ascending=not lower_is_better, na_option="keep", pct=True) * 100
    return ranks.fillna(float(na_score)).clip(0, 100)


def _compute_value_score(df: pd.DataFrame) -> pd.Series:
    score = pd.Series(50.0, index=df.index)
    if "pe_ttm" in df.columns:
        pe = _numeric_column(df, "pe_ttm")
        pe_score = _rank_score(pe.where((pe > 0) & (pe < 500)), lower_is_better=True, na_score=25)
        score = score * 0.35 + pe_score * 0.65
    if "pb_ratio" in df.columns:
        pb = _numeric_column(df, "pb_ratio")
        pb_score = _rank_score(pb.where((pb > 0) & (pb < 50)), lower_is_better=True, na_score=25)
        score = score * 0.55 + pb_score * 0.45
    return score.clip(0, 100)


def _compute_liquidity_score(df: pd.DataFrame) -> pd.Series:
    if "amount" not in df.columns:
        return pd.Series(50.0, index=df.index)
    amount = _numeric_column(df, "amount")
    log_amount = _log10_series(amount.clip(lower=1))
    return _rank_score(log_amount.where(amount > 0), lower_is_better=False, na_score=20)


def _compute_momentum_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    score = pd.Series(50.0, index=df.index)
    if "change_pct" in df.columns:
        change = _numeric_column(df, "change_pct").fillna(0)
        intraday = profile["momentum_base"] + change * profile["momentum_intraday_slope"]
        intraday = intraday - (change - profile["momentum_chase_start_pct"]).clip(lower=0) * profile[
            "momentum_chase_penalty_slope"
        ]
        intraday = intraday - (-change + profile["momentum_downside_start_pct"]).clip(lower=0) * profile[
            "momentum_downside_penalty_slope"
        ]
        score = score * 0.35 + intraday.clip(5, 100) * 0.65
    # 日线特征存在时并入 60 日趋势与日 K 信号（pinned scorer 语义；
    # 快照策略无这些列，保持既有纯快照行为）。
    if "change_60d" in df.columns:
        change_60d = _numeric_column(df, "change_60d").fillna(0)
        trend_score = profile["momentum_60d_base"] + change_60d * profile["momentum_60d_slope"]
        trend_score = trend_score - (
            change_60d - profile["momentum_60d_overheat_pct"]
        ).clip(lower=0) * profile["momentum_60d_overheat_penalty_slope"]
        trend_score = trend_score - (
            -change_60d + profile["momentum_60d_breakdown_pct"]
        ).clip(lower=0) * profile["momentum_60d_breakdown_penalty_slope"]
        score = score * 0.60 + trend_score.clip(5, 100) * 0.40
    if "signal_score" in df.columns:
        signal = _numeric_column(df, "signal_score").fillna(50)
        score = score * 0.70 + signal.clip(0, 100) * 0.30
    if "macd_status" in df.columns:
        macd = df["macd_status"].astype(str)
        score = score + macd.map(
            {
                "bullish": profile["macd_bullish_bonus"],
                "bearish": -profile["macd_bearish_penalty"],
            }
        ).fillna(0)
    return score.clip(5, 100)


def _compute_reversal_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    if "change_pct" not in df.columns:
        return pd.Series(50.0, index=df.index)
    change = _numeric_column(df, "change_pct").fillna(0)
    score = 100 - (change - profile["reversal_ideal_change_pct"]).abs() * profile[
        "reversal_distance_penalty_slope"
    ]
    score = score - (-change + profile["reversal_collapse_start_pct"]).clip(lower=0) * profile[
        "reversal_collapse_penalty_slope"
    ]
    score = score - (change - profile["reversal_chase_start_pct"]).clip(lower=0) * profile[
        "reversal_chase_penalty_slope"
    ]
    # 日线 RSI 分类与 60 日趋势进入反转分（pinned scorer 语义）。
    if "rsi_status" in df.columns:
        rsi = df["rsi_status"].astype(str)
        score = score + rsi.map(
            {
                "oversold": profile["rsi_oversold_bonus"],
                "overbought": -profile["rsi_overbought_penalty"],
            }
        ).fillna(0)
    if "change_60d" in df.columns:
        change_60d = _numeric_column(df, "change_60d").fillna(0)
        score = score - (change_60d - 35).clip(lower=0) * 0.5
        score = score - (-change_60d - 35).clip(lower=0) * 0.8
    return score.clip(5, 100)


def _compute_activity_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    score = pd.Series(50.0, index=df.index)
    if "volume_ratio" in df.columns:
        volume_ratio = _numeric_column(df, "volume_ratio").fillna(1.0)
        vr_score = 100 - (volume_ratio - profile["activity_ideal_volume_ratio"]).abs() * profile[
            "activity_volume_ratio_distance_slope"
        ]
        vr_score = vr_score - (volume_ratio - profile["activity_high_volume_ratio"]).clip(lower=0) * profile[
            "activity_high_volume_ratio_penalty_slope"
        ]
        score = score * 0.45 + vr_score.clip(5, 100) * 0.55
    if "turnover_rate" in df.columns:
        turnover = _numeric_column(df, "turnover_rate").fillna(0)
        turnover_score = 100 - (turnover - profile["activity_ideal_turnover_rate"]).abs() * profile[
            "activity_turnover_distance_slope"
        ]
        turnover_score = turnover_score - (turnover - profile["activity_high_turnover_rate"]).clip(lower=0) * profile[
            "activity_high_turnover_penalty_slope"
        ]
        turnover_score = turnover_score.where(turnover > 0, 40)
        score = score * 0.55 + turnover_score.clip(5, 100) * 0.45
    return score.clip(0, 100)


def _compute_stability_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    score = pd.Series(profile["stability_base"], index=df.index)
    if "change_pct" in df.columns:
        change = _numeric_column(df, "change_pct").fillna(0)
        score -= change.abs().clip(upper=10) * profile["stability_change_abs_penalty_slope"]
        score -= (change - profile["stability_hot_change_pct"]).clip(lower=0) * profile[
            "stability_hot_change_penalty_slope"
        ]
    if "turnover_rate" in df.columns:
        turnover = _numeric_column(df, "turnover_rate").fillna(0)
        score -= (turnover - profile["stability_high_turnover_rate"]).clip(lower=0) * profile[
            "stability_high_turnover_penalty_slope"
        ]
    if "volume_ratio" in df.columns:
        volume_ratio = _numeric_column(df, "volume_ratio").fillna(1)
        score -= (volume_ratio - profile["stability_high_volume_ratio"]).clip(lower=0) * profile[
            "stability_high_volume_ratio_penalty_slope"
        ]
    if "pe_ttm" in df.columns:
        pe = _numeric_column(df, "pe_ttm")
        score = score.where((pe.isna()) | (pe > 0), score - profile["stability_invalid_pe_penalty"])
    # 日线窗口质量进入稳定性（特征列存在时；缺失按无输入处理）。
    # 注：波动率/回撤/ATR 的 stability 分量与对应 profile 键无 pinned
    # 策略消费方（上游未升版新增），本引擎不实现；特征本身仍由
    # daily_features 计算并持久化供诊断与复算。
    if "signal_score" in df.columns:
        signal = _numeric_column(df, "signal_score").fillna(50)
        score = score + (signal - 50) * 0.12
    if "daily_quality_score" in df.columns:
        quality = _numeric_column(df, "daily_quality_score")
        score -= (
            (profile["stability_low_daily_quality_score"] - quality)
            .clip(lower=0)
            .fillna(0)
            * profile["stability_low_daily_quality_penalty_slope"]
        )
    if "daily_quality_flags" in df.columns:
        flags = df["daily_quality_flags"].fillna("").astype(str)
        severe_flags = flags.str.contains(
            "invalid_ohlc|non_positive_price|negative_volume|stale_cache", regex=True
        )
        score -= (
            severe_flags.astype(float)
            * profile["stability_bad_daily_quality_flag_penalty"]
        )
    return score.clip(0, 100)


def _compute_size_score(df: pd.DataFrame) -> pd.Series:
    if "total_mv" not in df.columns:
        return pd.Series(50.0, index=df.index)
    mv = _numeric_column(df, "total_mv")
    log_mv = _log10_series(mv.clip(lower=1))
    return _rank_score(log_mv.where(mv > 0), lower_is_better=False, na_score=35)


def _compute_theme_heat_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    """板块热度分（移植上游 theme_heat 公式）。

    输入为可选的板块热度列（board_heat_score / industry|concept_heat_score /
    industry_change_pct 兜底）；全部缺失按 ``theme_heat_unknown_score``
    中性分处理，调用方以降级披露注明，不影响其余因子。
    """
    base = pd.Series(profile["theme_heat_unknown_score"], index=df.index)
    if "board_heat_score" in df.columns:
        score = _numeric_column(df, "board_heat_score").fillna(base)
    elif "industry_heat_score" in df.columns or "concept_heat_score" in df.columns:
        industry = _numeric_column(df, "industry_heat_score")
        concept = _numeric_column(df, "concept_heat_score")
        score = pd.concat([industry, concept], axis=1).max(axis=1)
        assert isinstance(score, pd.Series), "热度并集取最大值必须为 Series"
        score = score.fillna(base)
    elif "industry_change_pct" in df.columns:
        change = _numeric_column(df, "industry_change_pct").fillna(0)
        score = base + change * profile["theme_heat_change_slope"]
        if "industry_rank" in df.columns:
            rank = _numeric_column(df, "industry_rank")
            score = score + (
                (profile["theme_heat_rank_bonus"] - rank.clip(lower=1, upper=10))
                .clip(lower=0)
                .fillna(0)
            )
    else:
        return base.clip(0, 100)

    if "board_heat_trend_score" in df.columns:
        trend = _numeric_column(df, "board_heat_trend_score").fillna(0)
        if "board_heat_observations" in df.columns:
            observations = _numeric_column(df, "board_heat_observations").fillna(0)
        else:
            observations = pd.Series(
                profile["theme_heat_trend_min_observations"], index=df.index
            )
        trend_is_reliable = observations >= profile["theme_heat_trend_min_observations"]
        trend_bonus = (trend.clip(lower=0) * profile["theme_heat_trend_slope"]).clip(
            upper=profile["theme_heat_trend_bonus_cap"]
        )
        cooling_penalty = (
            (-trend).clip(lower=0) * profile["theme_heat_cooling_penalty_slope"]
        ).clip(upper=profile["theme_heat_cooling_penalty_cap"])
        score = score + (trend_bonus - cooling_penalty).where(trend_is_reliable, 0)

    if "board_heat_persistence_score" in df.columns:
        persistence = _numeric_column(df, "board_heat_persistence_score").fillna(0)
        persistence_bonus = (
            (persistence - profile["theme_heat_persistence_min_score"])
            .clip(lower=0)
            * profile["theme_heat_persistence_slope"]
        ).clip(upper=profile["theme_heat_persistence_bonus_cap"])
        score = score + persistence_bonus

    if "board_heat_cooling_score" in df.columns:
        cooling = _numeric_column(df, "board_heat_cooling_score").fillna(0)
        cooling_penalty = (
            cooling * profile["theme_heat_cooling_score_penalty_slope"]
        ).clip(upper=profile["theme_heat_cooling_score_penalty_cap"])
        score = score - cooling_penalty

    overheat = (score - profile["theme_heat_overheat_score"]).clip(lower=0)
    score = score - overheat * profile["theme_heat_overheat_penalty_slope"]
    assert isinstance(score, pd.Series), "theme 热度分必须为 Series"
    return score.clip(0, 100)


_FACTOR_COMPUTERS = {
    "value": _compute_value_score,
    "liquidity": _compute_liquidity_score,
    "momentum": _compute_momentum_score,
    "reversal": _compute_reversal_score,
    "activity": _compute_activity_score,
    "stability": _compute_stability_score,
    "size": _compute_size_score,
    "theme_heat": _compute_theme_heat_score,
}

_FACTOR_WEIGHT_ORDER = [
    factor
    for factor, _ in sorted(FACTOR_WEIGHTS.items(), key=lambda item: (-item[1], item[0]))
]


def compute_screen_scores(
    df: pd.DataFrame,
    definition: Optional[ScreeningStrategyDefinition] = None,
) -> pd.DataFrame:
    """因子加权综合分（0-100，越高越好）；对齐上游 compute_screen_scores。

    ``definition`` 缺省为 dual_low（既有行为）；权重来自策略定义，
    全部 pinned 策略都配置了 factor_weights，tech_weight 回退路径不触发。
    """
    result = df.copy()
    profile = _scoring_profile(definition)
    weights = normalized_factor_weights(
        FACTOR_WEIGHTS if definition is None else definition.factor_weights
    )
    factors: Dict[str, pd.Series] = {}
    for factor, computer in _FACTOR_COMPUTERS.items():
        if factor in ("momentum", "reversal", "activity", "stability", "theme_heat"):
            factors[factor] = computer(result, profile).round(4)
        else:
            factors[factor] = computer(result).round(4)
        result[f"factor_{factor}_score"] = factors[factor]
    total = pd.Series(0.0, index=result.index)
    for factor, weight in weights.items():
        total = total + factors[factor] * weight
    result["screen_score"] = total.clip(0, 100)
    return result


def _factor_weight_order(weights: Mapping[str, float]) -> List[str]:
    return [
        factor
        for factor, _ in sorted(weights.items(), key=lambda item: (-item[1], item[0]))
    ]


def _sort_screened_candidates(
    df: pd.DataFrame,
    weights: Optional[Mapping[str, float]] = None,
) -> pd.DataFrame:
    """确定性排序：综合分 → 因子分（权重降序）→ 代码升序（稳定归并）。"""
    order = (
        _FACTOR_WEIGHT_ORDER
        if weights is None
        else _factor_weight_order(normalized_factor_weights(weights))
    )
    sort_columns = ["screen_score"] + [f"factor_{factor}_score" for factor in order if f"factor_{factor}_score" in df.columns]
    if "code" in df.columns:
        sort_columns.append("code")
    return df.sort_values(sort_columns, ascending=[False] * (len(sort_columns) - 1) + [True], kind="mergesort")


# --- 风控与组合约束（移植上游 risk.py；全部 pinned 策略仅软扣分，无硬否决） ---


def assess_pick_risk(
    row: pd.Series,
    profile: Optional[Dict[str, float]] = None,
) -> Tuple[float, List[str]]:
    """单候选风险点数与旗标；日线质量特征存在时并入数据质量风险。"""
    active_profile = _risk_profile() if profile is None else profile
    points = 0.0
    flags: List[str] = []
    change = _finite_or_none(row.get("change_pct"))
    change = change if change is not None else 0.0
    if change >= active_profile["chase_change_pct"]:
        points += active_profile["chase_points"]
        flags.append("single_day_chase_risk")
    elif change <= active_profile["breakdown_change_pct"]:
        points += active_profile["breakdown_points"]
        flags.append("single_day_breakdown_risk")
    volume_ratio = _finite_or_none(row.get("volume_ratio"))
    if volume_ratio is not None and volume_ratio >= active_profile["abnormal_volume_ratio"]:
        points += active_profile["abnormal_volume_ratio_points"]
        flags.append("abnormal_volume_ratio")
    turnover = _finite_or_none(row.get("turnover_rate"))
    if turnover is not None and turnover >= active_profile["high_turnover_rate"]:
        points += active_profile["high_turnover_points"]
        flags.append("high_turnover")
    pe = _finite_or_none(row.get("pe_ttm"))
    if pe is not None and pe <= 0:
        points += active_profile["invalid_pe_points"]
        flags.append("negative_or_invalid_pe")
    pb = _finite_or_none(row.get("pb_ratio"))
    if pb is not None and pb >= active_profile["high_pb"]:
        points += active_profile["high_pb_points"]
        flags.append("high_pb")
    signal = _finite_or_none(row.get("signal_score"))
    if signal is not None and signal < active_profile["weak_signal_score"]:
        points += active_profile["weak_signal_points"]
        flags.append("weak_daily_signal")
    if str(row.get("macd_status") or "") == "bearish":
        points += active_profile["macd_bearish_points"]
        flags.append("macd_bearish")
    if str(row.get("rsi_status") or "") == "overbought":
        points += active_profile["rsi_overbought_points"]
        flags.append("rsi_overbought")
    quality_flags_text = str(row.get("daily_quality_flags") or "")
    quality_flags = {
        item.strip()
        for item in quality_flags_text.replace("，", ";").replace(",", ";").split(";")
        if item.strip()
    }
    quality_score = _finite_or_none(row.get("daily_quality_score"))
    if quality_score is not None and quality_score < active_profile["low_daily_quality_score"]:
        points += active_profile["low_daily_quality_points"]
        flags.append("low_daily_quality")
    if "stale_cache" in quality_flags:
        points += active_profile["stale_daily_cache_points"]
        flags.append("daily_stale_cache")
    if "fallback_errors" in quality_flags:
        points += active_profile["fallback_daily_errors_points"]
        flags.append("daily_source_fallback_errors")
    if quality_flags & {"invalid_ohlc", "non_positive_price", "negative_volume"}:
        points += active_profile["bad_daily_quality_flag_points"]
        flags.append("bad_daily_quality_flags")
    return points, flags


_CANONICAL_SECTOR_ALIASES: Dict[str, Tuple[str, ...]] = {
    "券商": ("券商", "证券"),
    "银行": ("银行",),
    "保险": ("保险",),
    "地产": ("地产", "房地产"),
    "医药": ("医药", "医疗", "创新药"),
    "白酒": ("白酒", "酿酒"),
    "半导体": ("半导体", "芯片"),
    "AI算力": ("AI算力", "算力", "数据中心"),
    "新能源": ("新能源", "光伏", "锂电", "电池"),
}


def _canonical_sector(label: str) -> str:
    cleaned = str(label or "").strip()[:40]
    if not cleaned:
        return ""
    for canonical, needles in _CANONICAL_SECTOR_ALIASES.items():
        if any(needle in cleaned for needle in needles):
            return canonical
    return cleaned


def _portfolio_bucket(
    sector: str,
    buckets: Optional[Mapping[str, Any]] = None,
) -> str:
    active_buckets: Mapping[str, Any] = (
        PORTFOLIO_BUCKETS if buckets is None else buckets
    )
    for bucket, needles in active_buckets.items():
        if any(str(needle) in sector for needle in needles):
            return str(bucket)
    return sector


def apply_portfolio_overlay(
    picks: List[Dict[str, Any]],
    definition: Optional[ScreeningStrategyDefinition] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """同桶集中度软扣分（对齐上游 penalty 模式；步长封顶 3 倍）。

    桶映射/上限/步长来自策略 portfolio_profile；缺省 dual_low 常量。
    """
    portfolio = {} if definition is None else definition.portfolio_profile
    max_same_bucket = int(
        portfolio.get("max_same_bucket", PORTFOLIO_MAX_SAME_BUCKET) or 1
    )
    buckets = portfolio.get("buckets") or None
    ordered = sorted(picks, key=lambda item: item["final_score"], reverse=True)
    if not any(_canonical_sector(str(item.get("industry") or "")) for item in ordered):
        return ordered, []
    bucket_counts: Dict[str, int] = {}
    bucket_penalties: Dict[str, List[Tuple[str, str, float]]] = {}
    penalty_step = max(
        float(
            portfolio.get("concentration_penalty", PORTFOLIO_CONCENTRATION_PENALTY)
        ),
        0.0,
    )
    for pick in ordered:
        sector = _canonical_sector(str(pick.get("industry") or ""))
        if not sector:
            continue
        bucket = _portfolio_bucket(sector, buckets)
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
        excess = bucket_counts[bucket] - max_same_bucket
        if excess <= 0:
            continue
        penalty = min(penalty_step * excess, penalty_step * 3)
        flag = f"portfolio_sector_concentration:{bucket}"
        pick["portfolio_penalty"] = round(float(pick.get("portfolio_penalty") or 0.0) + penalty, 4)
        pick["portfolio_flags"] = sorted(set([*pick.get("portfolio_flags", []), flag]))
        pick["risk_flags"] = sorted(set([*pick.get("risk_flags", []), flag]))
        pick["final_score"] = round(float(pick["final_score"]) - penalty, 4)
        bucket_penalties.setdefault(bucket, []).append((pick["code"], sector, penalty))
    ordered = sorted(ordered, key=lambda item: item["final_score"], reverse=True)
    notes = [
        f"Portfolio concentration bucket={bucket}: penalized={len(items)}, "
        + ",".join(f"{code}:{sector}(-{penalty:.1f})" for code, sector, penalty in items[:5])
        for bucket, items in bucket_penalties.items()
    ]
    for index, pick in enumerate(ordered, start=1):
        pick["rank"] = index
    return ordered, notes


def _apply_risk_overlay(picks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    for pick in picks:
        points, flags = pick.pop("_risk_points"), pick.pop("_risk_flags")
        penalty = min(points, RISK_MAX_PENALTY)
        pick["risk_penalty"] = round(penalty, 4)
        pick["risk_score"] = round(min(points / RISK_MAX_PENALTY * 100, 100), 4)
        if points >= RISK_MAX_PENALTY * 0.66:
            pick["risk_level"] = "high"
        elif points >= RISK_MAX_PENALTY * 0.33:
            pick["risk_level"] = "medium"
        else:
            pick["risk_level"] = "low"
        pick["risk_flags"] = sorted(set([*pick.get("risk_flags", []), *flags]))
        pick["final_score"] = round(float(pick["final_score"]) - penalty, 4)
    return picks


def _finite_or_none(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# --- 运行入口 ---------------------------------------------------------------


_MIXED_SESSION_WINDOW_HOURS = 4.0


class SnapshotClockUnqualifiedError(RuntimeError):
    """快照供应商时钟整体不可确认（不得表现为空候选或成功）。"""


def _qualification_counts() -> Dict[str, int]:
    return {
        "clock_unknown_rows": 0,
        "clock_future_rows": 0,
        "admission_rejected_rows": 0,
        "market_mismatch_rows": 0,
        "duplicates_removed_rows": 0,
        "duplicate_conflict_rows": 0,
        "stale_session_rows": 0,
    }


def _assessment_clock(snapshot_fetched_at: str, now: Optional[pd.Timestamp]) -> pd.Timestamp:
    """本次评估的冻结时钟：显式 ``now`` 优先，否则取抓取时点，最后回退墙钟。

    服务流程只传 ``snapshot_fetched_at``（取数后固定一次），时钟资格判定、
    会话窗口、结果披露、持久化与重启复算共用同一时钟；结果中的
    ``snapshot_as_of`` 记录实际参与评估的时钟，重放不得暗示另一个 now。
    时区缺失时按 Asia/Shanghai 归位（结果时点必须带偏移）。
    """
    if now is not None:
        clock = now
    else:
        try:
            clock = pd.Timestamp(snapshot_fetched_at)
        except (ValueError, TypeError):
            clock = pd.NaT
        if clock is pd.NaT:
            clock = pd.Timestamp.now(tz=ZoneInfo("Asia/Shanghai"))
    if clock.tzinfo is None:
        clock = clock.tz_localize(ZoneInfo("Asia/Shanghai"))
    assert isinstance(clock, pd.Timestamp), "评估时钟必须为带时区的 Timestamp"
    return clock


def _valid_session_window(now: pd.Timestamp) -> Tuple[pd.Timestamp, str]:
    """now 时刻的权威快照会话窗口（真实交易日历）。

    盘中与收盘后使用当日 session；开盘前与非交易日（周末/假日）使用上一
    已完成 session。返回（窗口开盘, 会话日）。会话日是行级观测时点资格的
    归属交易日：交易所日盘后发布（晚于收盘）的观测仍属于当日会话，而
    周末/假日/盘前抓取时钟一律归属上一已完成会话，绝不把非交易日或盘前
    时钟当作"前一日"数据。
    """
    import exchange_calendars as xcals

    from src.core.trading_calendar import MARKET_EXCHANGE

    calendar = xcals.get_calendar(MARKET_EXCHANGE[STRATEGY_MARKET])
    local_date = now.date()
    if calendar.is_session(local_date):
        session = calendar.date_to_session(local_date, direction="previous")
        session_open = pd.Timestamp(calendar.session_open(session)).tz_convert(now.tz)
        assert isinstance(session_open, pd.Timestamp)
        if now >= session_open:
            return session_open, str(session.date())
        # 开盘前：上一已完成会话
        session = calendar.previous_session(session)
    else:
        session = calendar.date_to_session(local_date, direction="previous")
    session_open = pd.Timestamp(calendar.session_open(session)).tz_convert(now.tz)
    assert isinstance(session_open, pd.Timestamp)
    return session_open, str(session.date())


def _qualify_session_window(
    clocked: pd.DataFrame,
    *,
    now: pd.Timestamp,
    counts: Dict[str, int],
    degradation: List[str],
) -> Tuple[pd.DataFrame, str]:
    """会话窗口资格：观测必须落在当前有效会话内（不早于开盘且属于会话日）。

    仅比较"不早于开盘"会让周六观测或盘前观测冒充上一会话数据；这里同时
    要求观测本地日期等于会话日，供应商收盘后的当日发布不受影响。
    """
    window_open, session_date = _valid_session_window(now)
    observed = clocked["observed_at"]
    session_day = pd.Timestamp(session_date).date()
    in_window = cast(
        pd.Series, (observed >= window_open) & (observed.dt.date == session_day)
    )
    stale_rows = int((~in_window).sum())
    if stale_rows:
        counts["stale_session_rows"] = stale_rows
        degradation.append(
            f"snapshot_stale_session_rows={stale_rows}: 不属于当前有效会话（{session_date}）的观测已剔除，"
            "不参与规则与排名"
        )
    if int(in_window.sum()) == 0:
        raise SnapshotClockUnqualifiedError(
            f"snapshot_stale_unavailable: 快照无任何观测属于当前有效会话（{session_date}），上游数据过期不可用"
        )
    return (
        clocked.loc[in_window.to_numpy(dtype=bool)].reset_index(drop=True),
        session_date,
    )


def _qualify_snapshot_clock(
    df: pd.DataFrame, *, now: pd.Timestamp
) -> Tuple[pd.DataFrame, Dict[str, int], List[str]]:
    """行级供应商时钟资格：未知或严格晚于评估时钟的观测不可作为合格输入。"""
    counts = _qualification_counts()
    degradation: List[str] = []
    if "observed_at" not in df.columns or len(df) == 0:
        counts["clock_unknown_rows"] = len(df)
        raise SnapshotClockUnqualifiedError(
            "snapshot_clock_unknown: 快照缺少可确认的供应商观测时间戳（f124）"
        )
    observed = df["observed_at"]
    known_mask = observed.notna()
    counts["clock_unknown_rows"] = int((~known_mask).sum())
    if int(known_mask.sum()) == 0:
        raise SnapshotClockUnqualifiedError(
            "snapshot_clock_unknown: 快照全部行缺少有效的供应商观测时间戳"
        )
    # 无容差：观测严格晚于评估时钟即不合格（不得当作有效数据）
    future_mask = known_mask & (observed > now)
    counts["clock_future_rows"] = int(future_mask.sum())
    if counts["clock_unknown_rows"]:
        degradation.append(
            f"snapshot_clock_unknown_rows={counts['clock_unknown_rows']}: 该部分行缺少供应商观测时间戳，已按不合格剔除"
        )
    if counts["clock_future_rows"]:
        degradation.append(
            f"snapshot_clock_future_rows={counts['clock_future_rows']}: 观测时间晚于评估时钟的行已剔除，不得当作有效数据"
        )
    qualified = df.loc[(known_mask & ~future_mask).to_numpy(dtype=bool)].reset_index(drop=True)
    if len(qualified) == 0:
        raise SnapshotClockUnqualifiedError(
            "snapshot_clock_unavailable: 快照无可确认的供应商观测时点"
            + (
                f"（全部 {counts['clock_future_rows']} 行观测时间晚于评估时钟，疑似供应商数据异常）"
                if counts["clock_future_rows"]
                else "（全部行缺少有效观测时间戳）"
            )
            + "，上游数据当前不可用"
        )
    return qualified, counts, degradation


def _deduplicate_rows(df: pd.DataFrame, counts: Dict[str, int]) -> pd.DataFrame:
    """按规范代码确定性去重：关键值矛盾的重复整组排除，一致重复保留一行。"""
    if len(df) == 0:
        return df
    key_columns = [
        column
        for column in (
            "name",
            "industry",
            "price",
            "change_pct",
            "amount",
            "total_mv",
            "pe_ttm",
            "pb_ratio",
            "volume_ratio",
            "turnover_rate",
            "observed_at",
            *_THEME_HEAT_NUMERIC_COLUMNS,
        )
        if column in df.columns
    ]
    text_columns = {"name", "industry"}

    def _row_signature(row: pd.Series) -> Tuple[Any, ...]:
        signature: List[Any] = []
        for column in key_columns:
            if column == "observed_at":
                signature.append(row.get(column))
            elif column in text_columns:
                signature.append(_safe_name(row.get(column)))
            else:
                # 硬过滤数值列优先使用规范精确十进制文本：float64 舍入会让
                # "15.000000000000000001" 与 "15" 误判为同一重复，行序反转时
                # 保留行不同导致结果不确定。文本伴随列缺失（软因子列）回退
                # 有限浮点，非有限原始值按缺失归一。
                exact_text = row.get(f"{column}__text") if hasattr(row, "get") else None
                if isinstance(exact_text, str) and exact_text:
                    signature.append(exact_text)
                else:
                    signature.append(_finite_or_none(row.get(column)))
        return tuple(signature)

    group_indexes: Dict[str, List[int]] = {}
    group_signatures: Dict[str, set] = {}
    for index, row in df.iterrows():
        code = str(row.get("code") or "")
        signature = _row_signature(row)
        group_indexes.setdefault(code, []).append(index)
        group_signatures.setdefault(code, set()).add(signature)
    kept_indexes: List[int] = []
    for code, indexes in group_indexes.items():
        if len(group_signatures[code]) > 1:
            counts["duplicate_conflict_rows"] += len(indexes)
            continue
        kept_indexes.extend(indexes[:1])
        counts["duplicates_removed_rows"] += len(indexes) - 1
    kept_indexes.sort()
    return df.loc[kept_indexes].reset_index(drop=True)


_SOFT_FACTOR_INPUTS: Dict[str, Tuple[str, ...]] = {
    "value": ("pe_ttm", "pb_ratio"),
    "liquidity": ("amount",),
    "momentum": ("change_pct",),
    "reversal": ("change_pct",),
    "activity": ("volume_ratio", "turnover_rate"),
    "stability": ("change_pct", "turnover_rate", "volume_ratio"),
    "size": ("total_mv",),
}

_THEME_HEAT_INPUT_COLUMNS: Tuple[str, ...] = (
    "board_heat_score",
    "industry_heat_score",
    "concept_heat_score",
    "industry_change_pct",
)


def _soft_factor_inputs(
    definition: Optional[ScreeningStrategyDefinition] = None,
) -> Dict[str, Tuple[str, ...]]:
    """策略感知的软因子输入表：只有策略赋权的因子参与覆盖与缺失披露。"""
    inputs = dict(_SOFT_FACTOR_INPUTS)
    weights = FACTOR_WEIGHTS if definition is None else definition.factor_weights
    if float(weights.get("theme_heat", 0.0)) > 0:
        inputs["theme_heat"] = ("board_heat_score",)
    return inputs


def _factor_data_coverage(
    df: pd.DataFrame,
    inputs: Optional[Mapping[str, Tuple[str, ...]]] = None,
) -> Dict[str, int]:
    """软因子在合格队列上可联合使用的行数（该因子全部输入齐备）。

    按行联合判定，非有限值视为缺失；因子任一输入列整列缺失时该因子
    没有任何完整观测（计 0），与候选级 missing_factors 一致。
    """
    active_inputs = _SOFT_FACTOR_INPUTS if inputs is None else inputs
    coverage: Dict[str, int] = {}
    for factor, columns in active_inputs.items():
        if any(column not in df.columns for column in columns):
            coverage[factor] = 0
            continue
        joint_mask = pd.Series(True, index=df.index)
        for column in columns:
            joint_mask &= _numeric_column(df, column).notna()
        coverage[factor] = int(joint_mask.sum())
    return coverage


def _candidate_missing_factors(
    row: pd.Series,
    inputs: Optional[Mapping[str, Tuple[str, ...]]] = None,
) -> List[str]:
    active_inputs = _SOFT_FACTOR_INPUTS if inputs is None else inputs
    missing: List[str] = []
    for factor, columns in active_inputs.items():
        if any(
            column not in row.index or _finite_or_none(row.get(column)) is None
            for column in columns
        ):
            missing.append(factor)
    return missing


def _attach_daily_features(
    frame: pd.DataFrame,
    features: Mapping[str, Mapping[str, Any]],
) -> pd.DataFrame:
    """把按代码索引的日线特征挂为行级列（缺失特征的候选列值为空）。"""
    if frame.empty or not features:
        return frame
    keys: List[str] = []
    for payload in features.values():
        for key in payload:
            if key not in keys:
                keys.append(key)
    if not keys:
        return frame
    out = frame.copy()
    codes = out["code"].astype(str)
    for key in keys:
        out[key] = codes.map(
            lambda code, key=key: features.get(code, {}).get(key)
        )
    return out


@icontract_mod.require(lambda snapshot: snapshot is not None, "快照不得为空引用")
@icontract_mod.require(lambda max_results: max_results >= 1, "输出数量必须为正")
@icontract_mod.ensure(lambda result, max_results: len(result["candidates"]) <= max_results, "候选数不得超过请求上限")
@icontract_mod.ensure(
    lambda result: all(0.0 <= c["screen_score"] <= 100.0 and 0.0 <= c["final_score"] <= 100.0 for c in result["candidates"]),
    "候选分数必须在 0-100 区间",
)
def run_screen(
    snapshot: pd.DataFrame,
    *,
    max_results: int,
    snapshot_source: str,
    snapshot_fetched_at: str,
    enabled_markets: Optional[Tuple[str, ...]] = None,
    now: Optional[pd.Timestamp] = None,
    strategy: str = STRATEGY_ID,
    daily_fetch_factory: Optional[DailyFeatureFetcherFactory] = None,
    daily_enrich_max_candidates: int = 100,
) -> Dict[str, Any]:
    """对一份合格快照运行 pinned 规则引擎（纯函数，无 IO、无模型调用）。

    ``strategy`` 取 pinned 注册表中的策略 id（缺省 dual_low，保持既有
    行为）。时钟资格：仅接受可确认、不晚于评估时钟且属于当前有效会话的
    供应商观测（f124）；整体时钟不可确认时抛出
    :class:`SnapshotClockUnqualifiedError`，而不是表现为空候选或成功。
    评估时钟 = 显式 ``now``，否则取 ``snapshot_fetched_at``（服务流程在
    取数后固定一次），并记录在结果的 ``snapshot_as_of`` 中供持久化与重启
    复算使用。观测时点（供应商时钟）、会话日（交易日历）与评估时钟分开
    披露。风险与组合约束应用于全部合格队列后再截取返回 N，使封顶运行
    保持完整最终排序的前缀。

    带日线硬过滤的策略（pinned：volume_breakout / shrink_pullback）先做
    快照侧过滤，再按快照分对临时入围队列做有界日线富化（上限
    ``daily_enrich_max_candidates``，与旧实现的
    daily_enrich_max_candidates 语义一致）：经 ``daily_fetch_factory`` 按
    会话日注入严格合格的已完成日线特征后应用全部硬过滤；回调缺失或特征
    缺失的候选在日线过滤上 fail-closed，并以降级披露。复算时调用方传入
    以存储特征为源的回调即可零出站重放。
    """
    try:
        definition = get_strategy_definition(strategy)
    except KeyError as exc:
        raise ValueError(str(exc)) from exc
    filters = definition.hard_filters
    daily_needed = requires_daily_features(filters)
    snapshot_filters: Dict[str, Any] = {
        key: value for key, value in filters.items() if key not in DAILY_FILTER_KEYS
    }
    require_market(STRATEGY_MARKET, enabled_markets)

    effective_now = _assessment_clock(snapshot_fetched_at, now)
    degradation: List[str] = []
    snapshot_phase = ""

    df = snapshot if isinstance(snapshot, pd.DataFrame) else pd.DataFrame(snapshot)
    snapshot_count = len(df)

    weights = normalized_factor_weights(definition.factor_weights)
    if weights.get("theme_heat", 0.0) > 0 and not any(
        column in df.columns for column in _THEME_HEAT_INPUT_COLUMNS
    ):
        degradation.append(
            "theme_heat_neutral: 当前无板块热度输入，theme_heat 因子按中性分"
            f"{_DEFAULT_SCORING_PROFILE['theme_heat_unknown_score']:.0f}计入（策略权重 "
            f"{weights['theme_heat']:.2f}）"
        )

    # 1. 供应商时钟与会话窗口资格（未知/未来/过期会话行不得进入筛选）
    clocked, counts, clock_degradation = _qualify_snapshot_clock(df, now=effective_now)
    degradation.extend(clock_degradation)
    clocked, session_date = _qualify_session_window(
        clocked, now=effective_now, counts=counts, degradation=degradation
    )
    clocked_count = len(clocked)
    observed_max = clocked["observed_at"].max()
    observed_min = clocked["observed_at"].min()
    if observed_max is not pd.NaT and observed_min is not pd.NaT:
        span_hours = (observed_max - observed_min).total_seconds() / 3600.0
        if span_hours > _MIXED_SESSION_WINDOW_HOURS:
            degradation.append(
                f"snapshot_mixed_session: 行间观测时点跨度 {span_hours:.1f} 小时，跨会话混测已披露"
            )
    snapshot_observed_at = (
        observed_max.isoformat() if observed_max is not pd.NaT else ""
    )
    if observed_max is not pd.NaT:
        snapshot_phase = _infer_phase_at(observed_max)
    vendor_age_hours = (effective_now - observed_max).total_seconds() / 3600.0
    if observed_max is not pd.NaT and vendor_age_hours >= 1.0:
        degradation.append(
            f"snapshot_vendor_clock_age_hours={vendor_age_hours:.1f}: 供应商观测时点早于抓取墙钟"
        )

    # 2. A 股准入：普通股票代码段白名单 + 市场标志一致性
    if "code" not in df.columns:
        clocked["code"] = ""
    code_mask = clocked["code"].map(lambda code: is_ordinary_a_share_code(str(code)))
    admitted = clocked[code_mask].reset_index(drop=True)
    counts["admission_rejected_rows"] = clocked_count - len(admitted)
    if "market_flag" in admitted.columns:
        mismatch_mask = admitted.apply(
            lambda row: not _market_flag_matches_code(row.get("market_flag"), str(row.get("code") or "")),
            axis=1,
        )
        # 计数口径：域矛盾（沪码深标）与显式畸形/域外标志（如 2、false、
        # "2"）都计入 market_mismatch_rows；真缺失（None/NaN）跳过不计数。
        counts["market_mismatch_rows"] = int(mismatch_mask.sum())
        admitted = admitted[~mismatch_mask].reset_index(drop=True)
    admitted_count = len(admitted)

    # 3. 规范代码去重（矛盾重复排除，一致重复合并）
    deduped = _deduplicate_rows(admitted, counts)
    deduped_count = len(deduped)

    # 4. 硬过滤（缺失即不通过；瀑布逐步披露）；日线策略先做快照侧过滤，
    #    富化后再应用全部过滤。
    filtered, waterfall = apply_hard_filters(deduped, snapshot_filters)
    after_filter_count = len(filtered)

    daily_features: Dict[str, Dict[str, Any]] = {}
    daily_enriched = False
    daily_enrich_count = 0
    daily_source = ""
    daily_as_of = ""
    if daily_needed and after_filter_count > 0:
        # 日线 as-of 独立于快照会话日，以入围行行级观测时钟最早值为公共
        # 保守边界（#165）：_qualify_snapshot_clock 已逐行保证观测时钟有效
        # 且不晚于评估时钟，盘中观测的快照即使盘后墙钟抓取，当日收盘 bar
        # 在快照时点不可见；观测已过收盘（>=15:00）时保留当日收盘日线。
        # live 与重放由同一存储输入与同一时钟推导，不暗示另一个日期。
        daily_as_of = _daily_as_of_session(filtered["observed_at"].min())
        provisional = _sort_screened_candidates(
            compute_screen_scores(filtered, definition), definition.factor_weights
        )
        limit = max(1, int(daily_enrich_max_candidates))
        selected = provisional.head(min(limit, len(provisional)))
        requested_codes = [str(code) for code in selected["code"]]
        if daily_fetch_factory is not None:
            fetched = daily_fetch_factory(daily_as_of)(requested_codes)
            daily_features = {
                str(code): dict(payload)
                for code, payload in (fetched or {}).items()
                if isinstance(payload, Mapping) and payload
            }
            daily_enrich_count = len(daily_features)
            sources = sorted(
                {
                    str(payload.get("daily_source") or "")
                    for payload in daily_features.values()
                    if payload.get("daily_source")
                }
            )
            daily_source = "、".join(sources)
            degradation.append(
                f"daily_enrich: 已为 {len(requested_codes)} 只快照入围候选读取截至 "
                f"{daily_as_of} 的已完成日线，合格 {daily_enrich_count} 只"
                + (f"（来源 {daily_source}）" if daily_source else "")
            )
        else:
            degradation.append(
                "daily_enrich_skipped: 策略需要日线硬过滤但本次未提供日线数据来源，"
                "候选将在日线过滤上按缺失处理"
            )
        enriched = _attach_daily_features(filtered, daily_features)
        filtered, daily_waterfall = apply_daily_hard_filters(enriched, filters)
        waterfall.extend(daily_waterfall)
        after_filter_count = len(filtered)
        daily_enriched = True
        if after_filter_count == 0:
            degradation.append(
                "daily_filter_empty: 日线硬过滤后无合格候选（日线特征缺失或不满足阈值）"
            )

    funnel = [
        {"stage": "snapshot_rows", "count_in": snapshot_count, "count_out": snapshot_count},
        {"stage": "clock_qualified", "count_in": snapshot_count, "count_out": clocked_count},
        {"stage": "a_share_admission", "count_in": clocked_count, "count_out": admitted_count},
        {"stage": "dedup", "count_in": admitted_count, "count_out": deduped_count},
        {"stage": "hard_filter", "count_in": deduped_count, "count_out": after_filter_count},
    ]
    qualification_counts = {key: value for key, value in counts.items() if value}

    # 5. 全队列评分 → 排序 → 风险软扣分 → 组合约束 → 重排（封顶保持前缀）；
    #    空结果与非空结果共用同一 payload 结构（漏斗恒含 returned 阶段）。
    returned: List[Dict[str, Any]] = []
    coverage: Dict[str, int] = {}
    portfolio_notes: List[str] = []
    if after_filter_count == 0:
        if deduped_count == 0:
            # 无输入进入硬过滤：区分准入/标志全剔与矛盾重复清空，不得把
            # "无合格输入"误报为"数据齐备但均不满足阈值"。
            if admitted_count == 0:
                degradation.append(
                    f"a_share_admission_empty: 全部 {clocked_count} 行在 A 股准入/市场标志"
                    "判定中被剔除（非股票证券段或不合格市场标志），无可筛输入"
                )
            else:
                degradation.append(
                    f"dedup_conflict_empty: 全部 {admitted_count} 行为同码矛盾重复，"
                    "整组排除后无可筛输入"
                )
        elif not daily_enriched:
            missing_removed_total = sum(
                int(step.get("removed_missing") or 0) for step in waterfall
            )
            if missing_removed_total > 0:
                degradation.append(
                    f"insufficient_data: {missing_removed_total} 行因必需字段缺失被剔除，"
                    "当前数据不足以支撑有效筛选；越界剔除另有计数"
                )
            else:
                degradation.append("hard_filter_empty: 硬过滤后无合格候选（数据齐备但均不满足阈值）")
    else:
        scored = _sort_screened_candidates(
            compute_screen_scores(filtered, definition), definition.factor_weights
        )
        soft_inputs = _soft_factor_inputs(definition)
        coverage = _factor_data_coverage(filtered, soft_inputs)
        ranked = list(scored.iterrows())
        risk_profile = _risk_profile(definition)
        reason_label = (
            "因子拆解（快照时点字段）"
            if not daily_enriched
            else "因子拆解（快照时点字段 + 已完成日线）"
        )
        picks: List[Dict[str, Any]] = []
        for _, row in ranked:
            factor_scores = {
                factor: float(row.get(f"factor_{factor}_score"))
                for factor in definition.factor_weights
                if f"factor_{factor}_score" in row.index
            }
            risk_points, risk_flags = assess_pick_risk(row, risk_profile)
            screen_score = round(float(row.get("screen_score") or 0.0), 4)
            pick: Dict[str, Any] = {
                "rank": 0,
                "code": str(row.get("code") or ""),
                "name": _safe_name(row.get("name")),
                "screen_score": screen_score,
                "final_score": screen_score,
                "price": _finite_or_none(row.get("price")),
                "change_pct": _finite_or_none(row.get("change_pct")),
                "amount": _finite_or_none(row.get("amount")),
                "total_mv": _finite_or_none(row.get("total_mv")),
                "turnover_rate": _finite_or_none(row.get("turnover_rate")),
                "volume_ratio": _finite_or_none(row.get("volume_ratio")),
                "pe_ttm": _finite_or_none(row.get("pe_ttm")),
                "pb_ratio": _finite_or_none(row.get("pb_ratio")),
                "industry": _safe_name(row.get("industry")),
                "factor_scores": factor_scores,
                "missing_factors": _candidate_missing_factors(row, soft_inputs),
                "reason": _format_reason(factor_scores, label=reason_label),
                "risk_level": "",
                "risk_score": 0.0,
                "risk_penalty": 0.0,
                "risk_flags": [],
                "portfolio_penalty": 0.0,
                "portfolio_flags": [],
                "llm_ranked": False,
            }
            pick["_risk_points"] = risk_points
            pick["_risk_flags"] = risk_flags
            picks.append(pick)

        picks = _apply_risk_overlay(picks)
        picks, portfolio_notes = apply_portfolio_overlay(picks, definition)
        returned = picks[:max_results]
        for index, pick in enumerate(returned, start=1):
            pick["rank"] = index

    funnel.append({"stage": "returned", "count_in": after_filter_count, "count_out": len(returned)})

    return {
        "engine": ENGINE_ID,
        "strategy": definition.strategy_id,
        "strategy_version": definition.version,
        "market": STRATEGY_MARKET,
        "run_id": "",
        "snapshot_count": snapshot_count,
        "eligible_count": deduped_count,
        "after_filter_count": after_filter_count,
        "returned_count": len(returned),
        "funnel": funnel,
        "filter_waterfall": waterfall,
        "qualification_counts": qualification_counts,
        "candidates": returned,
        "candidate_count": len(returned),
        "factor_data_coverage": coverage,
        "snapshot_source": snapshot_source,
        "snapshot_observed_at": snapshot_observed_at,
        "snapshot_fetched_at": snapshot_fetched_at,
        "snapshot_as_of": effective_now.isoformat(),
        "snapshot_phase": snapshot_phase,
        "session_date": session_date,
        "data_scope": _data_scope_note(
            snapshot_source=snapshot_source,
            snapshot_observed_at=snapshot_observed_at,
            snapshot_phase=snapshot_phase,
            session_date=session_date,
            daily_enriched=daily_enriched,
            daily_as_of=daily_as_of,
            daily_source=daily_source,
        ),
        "effective_factor_weights": weights,
        "llm_ranked": False,
        "ranking_mode": "factor",
        "degradation": degradation,
        "risk_enabled": True,
        "portfolio_diversity_enabled": True,
        "portfolio_concentration_notes": portfolio_notes,
        "daily_enriched": daily_enriched,
        "daily_enrich_count": daily_enrich_count,
        "daily_source": daily_source,
        "daily_as_of": daily_as_of,
    }


def _infer_phase_at(observed_at: pd.Timestamp) -> str:
    """供应商观测时刻的权威市场相位（真实日历，fail-closed）。"""
    from src.core.trading_calendar import infer_market_phase

    phase_value = infer_market_phase(STRATEGY_MARKET, current_time=observed_at.to_pydatetime())
    phase = phase_value.value if isinstance(phase_value, MarketPhase) else str(phase_value)
    return phase


def effective_session_date(now: Optional[Any] = None) -> str:
    """当前有效快照会话日（真实交易日历）。

    盘中与收盘后为当日 session；开盘前与非交易日为上一已完成 session。
    候选晋升的 run 过期判定以此为唯一口径：run 的 session_date 与当前
    有效会话日一致才可晋升，会话滚动后旧 run 的快照不再代表当前会话。
    ``now`` 可为 datetime 或 pd.Timestamp，缺省为市场当前时钟。
    """
    clock = _assessment_clock("", pd.Timestamp(now) if now is not None else None)
    _window_open, session_date = _valid_session_window(clock)
    return session_date


def _data_scope_note(
    *,
    snapshot_source: str,
    snapshot_observed_at: str,
    snapshot_phase: str,
    session_date: str,
    daily_enriched: bool = False,
    daily_as_of: str = "",
    daily_source: str = "",
) -> str:
    """因子数据来源、时点与财务口径的用户可读披露。

    观测时点为供应商行级时钟（f124）派生，会话日来自交易所日历，两者分开
    表示；日线策略的已完成日线截止日（daily_as_of）与快照会话日分开披露。
    """
    if not daily_enriched:
        return (
            "因子数据全部来自快照时点字段（来源 {source}，供应商观测时点 {observed_at}，会话 {phase}，交易日 {session}）；"
            "{caliber}；引擎不消费日线，不存在晚于快照或未完成的日线输入"
        ).format(
            source=snapshot_source,
            observed_at=snapshot_observed_at or "未知",
            phase=snapshot_phase,
            session=session_date,
            caliber=PE_TTM_CALIBER_NOTE,
        )
    return (
        "因子数据来自快照时点字段与截至 {daily_as_of} 的已完成日线（来源 {source}，供应商观测时点 {observed_at}，"
        "快照会话 {phase}，交易日 {session}）；{caliber}；日线窗口严格收在已完成交易日 {daily_as_of}，"
        "缺失或未完成的日线输入不参与资格"
    ).format(
        daily_as_of=daily_as_of or session_date,
        session=session_date,
        source=daily_source or snapshot_source,
        observed_at=snapshot_observed_at or "未知",
        phase=snapshot_phase,
        caliber=PE_TTM_CALIBER_NOTE,
    )


def _daily_as_of_session(effective_now: pd.Timestamp) -> str:
    """冻结评估时钟下的最新已完成日线交易日（独立于快照会话日）。

    盘中抓取时快照会话日是当日，但已完成日线只到上一交易日；收盘后两者
    一致。用同一冻结时钟推导，live 与重放共用。
    """
    from src.core.trading_calendar import get_effective_trading_date

    return get_effective_trading_date(
        STRATEGY_MARKET, current_time=effective_now.to_pydatetime()
    ).isoformat()


def _format_reason(factor_scores: Dict[str, float], *, label: str = "因子拆解（快照时点字段）") -> str:
    if not factor_scores:
        return ""
    top_factors = sorted(factor_scores.items(), key=lambda item: (-item[1], item[0]))[:3]
    return label + "：" + "、".join(f"{name} {score:.1f}" for name, score in top_factors)


def snapshot_result_to_json(payload: Dict[str, Any]) -> str:
    """把运行结果序列化为 JSON 安全文本（非有限数值按 null 落库）。"""
    return json.dumps(_json_safe(payload), ensure_ascii=False, separators=(",", ":"))


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, Decimal):
        # 供应商 parse_float=Decimal 只让数值列的精确文本伴随列承担资格
        # 判定；数值列本身在归一化时已收敛 float64。这里兜底 market_flag
        # 等未数值化列中的 Decimal：存储精确十进制文本（分类器按数值文本
        # 同精度解析），float 舍入会让「略大于 1 的显式标志」在重放翻转
        # 判定（原始运行拒绝、重放却合格）。
        return str(value) if value.is_finite() else None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        number = float(value)
        return number if math.isfinite(number) else None
    return value
