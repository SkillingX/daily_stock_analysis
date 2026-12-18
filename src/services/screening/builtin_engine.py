# -*- coding: utf-8 -*-
"""内置 A 股双低规则选股引擎（默认关闭，显式启用）。

策略语义 pinned 自上游 ZhuLinsen/daily_stock_analysis
``src/services/screening/strategies/dual_low.yaml``（version 1.2，
派生自 AlphaSift revision 9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf）。
本模块按上游 Apache-2.0 许可移植其过滤、评分与风控语义，并保留归因。
因子数据全部来自快照时点字段；引擎不消费日线，也不发起任何模型生成调用。
"""

from __future__ import annotations

import json
import logging
import math
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple, cast

import icontract as icontract_mod
import numpy as np
import pandas as pd

from src.core.market_policy import MarketDisabledError, require_market

logger = logging.getLogger(__name__)

STRATEGY_ID = "dual_low"
STRATEGY_VERSION = "1.2"
STRATEGY_MARKET = "cn"
ENGINE_ID = "builtin"
ENGINE_VERSION = 1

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

_DEFAULT_SCORING_PROFILE: Dict[str, float] = {
    "momentum_base": 60.0,
    "momentum_intraday_slope": 5.0,
    "momentum_downside_penalty_slope": 3.0,
    "reversal_ideal_change_pct": -3.0,
    "reversal_distance_penalty_slope": 13.0,
    "reversal_collapse_start_pct": -8.0,
    "reversal_collapse_penalty_slope": 10.0,
    "reversal_chase_start_pct": 1.0,
    "reversal_chase_penalty_slope": 8.0,
    "activity_volume_ratio_distance_slope": 15.0,
    "activity_high_volume_ratio_penalty_slope": 8.0,
    "activity_turnover_distance_slope": 8.0,
    "activity_high_turnover_penalty_slope": 5.0,
    "stability_base": 78.0,
    "stability_change_abs_penalty_slope": 3.0,
    "stability_hot_change_penalty_slope": 5.0,
    "stability_high_turnover_penalty_slope": 2.0,
    "stability_high_volume_ratio_penalty_slope": 4.0,
    "stability_invalid_pe_penalty": 18.0,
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
}

RISK_MAX_PENALTY = 12.0
RISK_VETO_HIGH = False

_ST_DELIST_PATTERN = re.compile(r"ST|退")

_SNAPSHOT_NUMERIC_COLUMNS = (
    "price",
    "change_pct",
    "amount",
    "total_mv",
    "circ_mv",
    "pe_ratio",
    "pb_ratio",
    "volume_ratio",
    "turnover_rate",
)

# akshare（东方财富）全市场快照的中文列 → 标准列。
# 财务口径说明：东财 spot 接口 f9 列「市盈率-动态」是动态市盈率口径，
# 不是 PE(TTM)（f115 未随该接口返回）。本引擎沿用上游 pinned 的
# akshare_em 快照源，pe_ratio 保留该源的动态口径，并在 data_scope 与
# 文档中披露；未把动态口径改标为 TTM（已知上游 normalize 存在同一缺口）。
_AKSHARE_EM_COLUMN_MAP: Dict[str, Tuple[str, ...]] = {
    "code": ("代码",),
    "name": ("名称",),
    "price": ("最新价",),
    "change_pct": ("涨跌幅",),
    "amount": ("成交额",),
    "total_mv": ("总市值",),
    "circ_mv": ("流通市值",),
    "pe_ratio": ("市盈率-动态", "市盈率(动)"),
    "pb_ratio": ("市净率",),
    "volume_ratio": ("量比",),
    "turnover_rate": ("换手率",),
    "industry": ("行业", "所属行业", "行业板块"),
}

PE_RATIO_CALIBER = "eastmoney_dynamic_pe_f9"
PE_RATIO_CALIBER_NOTE = "pe_ratio 为东方财富动态市盈率（f9）口径，非 PE(TTM)"


def normalize_snapshot(raw: pd.DataFrame, *, source: str = "akshare_em") -> pd.DataFrame:
    """把供应商快照列归一化为引擎标准列（对齐上游 _normalize 语义）。"""
    if source != "akshare_em":
        raise ValueError(f"unsupported snapshot source: {source}")
    df = pd.DataFrame(raw).copy()
    for target, candidates in _AKSHARE_EM_COLUMN_MAP.items():
        if target in df.columns:
            continue
        found = next((c for c in candidates if c in df.columns), None)
        if found is not None:
            df = df.rename(columns={found: target})
    for column in _SNAPSHOT_NUMERIC_COLUMNS:
        if column in df.columns:
            df[column] = pd.to_numeric(df[column], errors="coerce")
    if "code" in df.columns:
        df["code"] = df["code"].map(_normalize_a_share_code)
    if "name" in df.columns:
        df["name"] = df["name"].map(_safe_name)
    if "industry" not in df.columns:
        df["industry"] = ""
    return df.reset_index(drop=True)


def _normalize_a_share_code(value: Any) -> str:
    """A 股 6 位代码归一化；无法安全归一化时返回空串。"""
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
    if text.isdigit() and len(text) <= 6:
        return text.zfill(6)
    match = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
    return match.group(1) if match else ""


def _safe_name(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"nan", "none", "<na>"} else text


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
    """闭区间数值过滤；缺失或不可解析不通过（对齐上游 ge/le + notna）。"""
    value = _dec(_field(row, column))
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
    """ST/退市名称排除；名称缺失不匹配（对齐上游 na=False 语义）。"""
    name = _safe_name(row.get("name"))
    if not name:
        return True
    return _ST_DELIST_PATTERN.search(name) is None


# 过滤器名 → (列, min 键, max 键)；exclude_st 单独处理。
_NUMERIC_FILTER_SPECS: Tuple[Tuple[str, str, Optional[str], Optional[str]], ...] = (
    ("amount_min", "amount", "amount_min", None),
    ("pe_ttm_min", "pe_ratio", "pe_ttm_min", None),
    ("pe_ttm_max", "pe_ratio", None, "pe_ttm_max"),
    ("pb_min", "pb_ratio", "pb_min", None),
    ("pb_max", "pb_ratio", None, "pb_max"),
    ("market_cap_min", "total_mv", "market_cap_min", None),
    ("market_cap_max", "total_mv", None, "market_cap_max"),
    ("price_min", "price", "price_min", None),
    ("price_max", "price", None, "price_max"),
    ("change_pct_min", "change_pct", "change_pct_min", None),
    ("change_pct_max", "change_pct", None, "change_pct_max"),
)


def apply_hard_filters(df: pd.DataFrame) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """按 pinned 顺序逐步应用硬过滤，返回过滤结果与瀑布计数。"""
    waterfall: List[Dict[str, Any]] = []
    current = df
    if HARD_FILTERS.get("exclude_st"):
        mask = current.apply(_passes_st_filter, axis=1)
        removed = int((~mask).sum())
        waterfall.append(
            {"filter": "exclude_st", "before": len(current), "after": int(mask.sum()), "removed": removed}
        )
        current = cast(pd.DataFrame, current[mask])
    for name, column, min_key, max_key in _NUMERIC_FILTER_SPECS:
        min_value = HARD_FILTERS.get(min_key) if min_key else None
        max_value = HARD_FILTERS.get(max_key) if max_key else None
        mask = current.apply(
            lambda row, col=column, lo=min_value, hi=max_value: _passes_numeric_filter(
                row, col, min_value=lo, max_value=hi
            ),
            axis=1,
        )
        waterfall.append(
            {"filter": name, "before": len(current), "after": int(mask.sum()), "removed": int((~mask).sum())}
        )
        current = cast(pd.DataFrame, current[mask])
    return current, waterfall


# --- 评分（移植上游 scorer.py 公式；排名分依赖同一快照池，可复算） ----------


def normalized_factor_weights() -> Dict[str, float]:
    weights = {k: max(float(v), 0.0) for k, v in FACTOR_WEIGHTS.items()}
    total = sum(weights.values())
    if total <= 0:
        return {"value": 0.4, "liquidity": 0.2, "momentum": 0.2, "activity": 0.2}
    return {k: v / total for k, v in weights.items()}


def effective_params() -> Dict[str, Any]:
    """本次部署生效的规则参数快照（随运行持久化，供复算与审计）。"""
    return {
        "engine_id": ENGINE_ID,
        "engine_version": ENGINE_VERSION,
        "strategy_id": STRATEGY_ID,
        "strategy_version": STRATEGY_VERSION,
        "market": STRATEGY_MARKET,
        "hard_filters": dict(HARD_FILTERS),
        "factor_weights": dict(FACTOR_WEIGHTS),
        "effective_factor_weights": normalized_factor_weights(),
        "pe_ratio_caliber": PE_RATIO_CALIBER,
        "scoring_profile": _scoring_profile(),
        "risk_profile": _risk_profile(),
        "risk_max_penalty": RISK_MAX_PENALTY,
        "risk_veto_high": RISK_VETO_HIGH,
        "portfolio": {
            "buckets": {k: list(v) for k, v in PORTFOLIO_BUCKETS.items()},
            "max_same_bucket": PORTFOLIO_MAX_SAME_BUCKET,
            "concentration_penalty": PORTFOLIO_CONCENTRATION_PENALTY,
        },
    }


def _scoring_profile() -> Dict[str, float]:
    profile = dict(_DEFAULT_SCORING_PROFILE)
    profile.update(SCORING_PROFILE_OVERRIDES)
    return profile


def _rank_score(series: pd.Series, *, lower_is_better: bool, na_score: float = 50.0) -> pd.Series:
    numeric = pd.to_numeric(series, errors="coerce")
    if int(numeric.notna().sum()) == 0:
        return pd.Series(float(na_score), index=series.index)
    ranks = numeric.rank(ascending=not lower_is_better, na_option="keep", pct=True) * 100
    return ranks.fillna(float(na_score)).clip(0, 100)


def _compute_value_score(df: pd.DataFrame) -> pd.Series:
    score = pd.Series(50.0, index=df.index)
    if "pe_ratio" in df.columns:
        pe = pd.to_numeric(df["pe_ratio"], errors="coerce")
        pe_score = _rank_score(pe.where((pe > 0) & (pe < 500)), lower_is_better=True, na_score=25)  # type: ignore[operator]
        score = score * 0.35 + pe_score * 0.65
    if "pb_ratio" in df.columns:  # type: ignore[operator]
        pb = pd.to_numeric(df["pb_ratio"], errors="coerce")
        pb_score = _rank_score(pb.where((pb > 0) & (pb < 50)), lower_is_better=True, na_score=25)  # type: ignore[operator]
        score = score * 0.55 + pb_score * 0.45
    return score.clip(0, 100)  # type: ignore[operator]


def _compute_liquidity_score(df: pd.DataFrame) -> pd.Series:
    if "amount" not in df.columns:
        return pd.Series(50.0, index=df.index)
    amount = pd.to_numeric(df["amount"], errors="coerce")
    log_amount = np.log10(amount.clip(lower=1))
    return _rank_score(log_amount.where(amount > 0), lower_is_better=False, na_score=20)  # type: ignore[operator]

  # type: ignore[operator]
def _compute_momentum_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    score = pd.Series(50.0, index=df.index)
    if "change_pct" in df.columns:
        change = pd.to_numeric(df["change_pct"], errors="coerce").fillna(0)
        intraday = profile["momentum_base"] + change * profile["momentum_intraday_slope"]  # type: ignore[operator]
        intraday = intraday - (change - profile["momentum_chase_start_pct"]).clip(lower=0) * profile[  # type: ignore[operator]
            "momentum_chase_penalty_slope"  # type: ignore[operator]
        ]  # type: ignore[operator]
        intraday = intraday - (-change + profile["momentum_downside_start_pct"]).clip(lower=0) * profile[  # type: ignore[operator]
            "momentum_downside_penalty_slope"
        ]  # type: ignore[operator]
        score = score * 0.35 + intraday.clip(5, 100) * 0.65
    return score.clip(5, 100)


def _compute_reversal_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    if "change_pct" not in df.columns:
        return pd.Series(50.0, index=df.index)
    change = pd.to_numeric(df["change_pct"], errors="coerce").fillna(0)
    score = 100 - (change - profile["reversal_ideal_change_pct"]).abs() * profile[  # type: ignore[operator]
        "reversal_distance_penalty_slope"
    ]  # type: ignore[operator]
    score = score - (-change + profile["reversal_collapse_start_pct"]).clip(lower=0) * profile[  # type: ignore[operator]
        "reversal_collapse_penalty_slope"
    ]  # type: ignore[operator]
    score = score - (change - profile["reversal_chase_start_pct"]).clip(lower=0) * profile[  # type: ignore[operator]
        "reversal_chase_penalty_slope"
    ]  # type: ignore[operator]
    return score.clip(5, 100)


def _compute_activity_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    score = pd.Series(50.0, index=df.index)
    if "volume_ratio" in df.columns:
        volume_ratio = pd.to_numeric(df["volume_ratio"], errors="coerce").fillna(1.0)
        vr_score = 100 - (volume_ratio - profile["activity_ideal_volume_ratio"]).abs() * profile[  # type: ignore[operator]
            "activity_volume_ratio_distance_slope"
        ]  # type: ignore[operator]
        vr_score = vr_score - (volume_ratio - profile["activity_high_volume_ratio"]).clip(lower=0) * profile[  # type: ignore[operator]
            "activity_high_volume_ratio_penalty_slope"
        ]  # type: ignore[operator]
        score = score * 0.45 + vr_score.clip(5, 100) * 0.55
    if "turnover_rate" in df.columns:
        turnover = pd.to_numeric(df["turnover_rate"], errors="coerce").fillna(0)
        turnover_score = 100 - (turnover - profile["activity_ideal_turnover_rate"]).abs() * profile[  # type: ignore[operator]
            "activity_turnover_distance_slope"
        ]  # type: ignore[operator]
        turnover_score = turnover_score - (turnover - profile["activity_high_turnover_rate"]).clip(lower=0) * profile[  # type: ignore[operator]
            "activity_high_turnover_penalty_slope"
        ]  # type: ignore[operator]
        turnover_score = turnover_score.where(turnover > 0, 40)  # type: ignore[operator]
        score = score * 0.55 + turnover_score.clip(5, 100) * 0.45
    return score.clip(0, 100)  # type: ignore[operator]


def _compute_stability_score(df: pd.DataFrame, profile: Dict[str, float]) -> pd.Series:
    score = pd.Series(profile["stability_base"], index=df.index)
    if "change_pct" in df.columns:
        change = pd.to_numeric(df["change_pct"], errors="coerce").fillna(0)
        score -= change.abs().clip(upper=10) * profile["stability_change_abs_penalty_slope"]
        score -= (change - SCORING_PROFILE_OVERRIDES["stability_hot_change_pct"]).clip(lower=0) * profile[  # type: ignore[operator]
            "stability_hot_change_penalty_slope"
        ]  # type: ignore[operator]
    if "turnover_rate" in df.columns:
        turnover = pd.to_numeric(df["turnover_rate"], errors="coerce").fillna(0)
        score -= (turnover - SCORING_PROFILE_OVERRIDES["stability_high_turnover_rate"]).clip(lower=0) * profile[  # type: ignore[operator]
            "stability_high_turnover_penalty_slope"
        ]  # type: ignore[operator]
    if "volume_ratio" in df.columns:
        volume_ratio = pd.to_numeric(df["volume_ratio"], errors="coerce").fillna(1)
        score -= (volume_ratio - SCORING_PROFILE_OVERRIDES["stability_high_volume_ratio"]).clip(lower=0) * profile[  # type: ignore[operator]
            "stability_high_volume_ratio_penalty_slope"
        ]  # type: ignore[operator]
    if "pe_ratio" in df.columns:
        pe = pd.to_numeric(df["pe_ratio"], errors="coerce")
        score = score.where((pe.isna()) | (pe > 0), score - profile["stability_invalid_pe_penalty"])  # type: ignore[operator]
    return score.clip(0, 100)
  # type: ignore[operator]

def _compute_size_score(df: pd.DataFrame) -> pd.Series:
    if "total_mv" not in df.columns:
        return pd.Series(50.0, index=df.index)
    mv = pd.to_numeric(df["total_mv"], errors="coerce")
    log_mv = np.log10(mv.clip(lower=1))
    return _rank_score(log_mv.where(mv > 0), lower_is_better=False, na_score=35)  # type: ignore[operator]

  # type: ignore[operator]
_FACTOR_COMPUTERS = {
    "value": _compute_value_score,
    "liquidity": _compute_liquidity_score,
    "momentum": _compute_momentum_score,
    "reversal": _compute_reversal_score,
    "activity": _compute_activity_score,
    "stability": _compute_stability_score,
    "size": _compute_size_score,
}

_FACTOR_WEIGHT_ORDER = [
    factor
    for factor, _ in sorted(FACTOR_WEIGHTS.items(), key=lambda item: (-item[1], item[0]))
]


def compute_screen_scores(df: pd.DataFrame) -> pd.DataFrame:
    """七因子加权综合分（0-100，越高越好）；对齐上游 compute_screen_scores。"""
    result = df.copy()
    profile = _scoring_profile()
    factors: Dict[str, pd.Series] = {}
    for factor, computer in _FACTOR_COMPUTERS.items():
        if factor == "momentum" or factor == "reversal" or factor == "activity" or factor == "stability":
            factors[factor] = computer(result, profile).round(4)
        else:
            factors[factor] = computer(result).round(4)
        result[f"factor_{factor}_score"] = factors[factor]
    weights = normalized_factor_weights()
    total = pd.Series(0.0, index=result.index)
    for factor, weight in weights.items():
        total = total + factors[factor] * weight
    result["screen_score"] = total.clip(0, 100)
    return result


def _sort_screened_candidates(df: pd.DataFrame) -> pd.DataFrame:
    """确定性排序：综合分 → 因子分（权重降序）→ 代码升序（稳定归并）。"""
    sort_columns = ["screen_score"] + [f"factor_{factor}_score" for factor in _FACTOR_WEIGHT_ORDER if f"factor_{factor}_score" in df.columns]
    if "code" in df.columns:
        sort_columns.append("code")
    return df.sort_values(sort_columns, ascending=[False] * (len(sort_columns) - 1) + [True], kind="mergesort")


# --- 风控与组合约束（移植上游 risk.py；dual_low 仅软扣分，无硬否决） ---------


def _risk_profile() -> Dict[str, float]:
    profile = dict(_DEFAULT_RISK_PROFILE)
    profile.update(RISK_PROFILE_OVERRIDES)
    return profile


def assess_pick_risk(row: pd.Series) -> Tuple[float, List[str]]:
    profile = _risk_profile()
    points = 0.0
    flags: List[str] = []
    change = pd.to_numeric(pd.Series([row.get("change_pct")]), errors="coerce").iloc[0]
    change = float(change) if pd.notna(change) else 0.0
    if change >= profile["chase_change_pct"]:
        points += profile["chase_points"]
        flags.append("single_day_chase_risk")
    elif change <= profile["breakdown_change_pct"]:
        points += profile["breakdown_points"]
        flags.append("single_day_breakdown_risk")
    volume_ratio = row.get("volume_ratio")
    if volume_ratio is not None and pd.notna(volume_ratio) and float(volume_ratio) >= profile["abnormal_volume_ratio"]:
        points += profile["abnormal_volume_ratio_points"]
        flags.append("abnormal_volume_ratio")
    turnover = row.get("turnover_rate")
    if turnover is not None and pd.notna(turnover) and float(turnover) >= profile["high_turnover_rate"]:
        points += profile["high_turnover_points"]
        flags.append("high_turnover")
    pe = row.get("pe_ratio")
    if pe is not None and pd.notna(pe) and float(pe) <= 0:
        points += profile["invalid_pe_points"]
        flags.append("negative_or_invalid_pe")
    pb = row.get("pb_ratio")
    if pb is not None and pd.notna(pb) and float(pb) >= profile["high_pb"]:
        points += profile["high_pb_points"]
        flags.append("high_pb")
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


def _portfolio_bucket(sector: str) -> str:
    for bucket, needles in PORTFOLIO_BUCKETS.items():
        if any(needle in sector for needle in needles):
            return bucket
    return sector


def apply_portfolio_overlay(
    picks: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """同桶集中度软扣分（对齐上游 penalty 模式；步长封顶 3 倍）。"""
    ordered = sorted(picks, key=lambda item: item["final_score"], reverse=True)
    if not any(_canonical_sector(str(item.get("industry") or "")) for item in ordered):
        return ordered, []
    bucket_counts: Dict[str, int] = {}
    bucket_penalties: Dict[str, List[Tuple[str, str, float]]] = {}
    penalty_step = max(PORTFOLIO_CONCENTRATION_PENALTY, 0.0)
    for pick in ordered:
        sector = _canonical_sector(str(pick.get("industry") or ""))
        if not sector:
            continue
        bucket = _portfolio_bucket(sector)
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
        excess = bucket_counts[bucket] - PORTFOLIO_MAX_SAME_BUCKET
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
    snapshot_as_of: str,
    snapshot_phase: str,
    session_date: str,
    enabled_markets: Optional[Tuple[str, ...]] = None,
) -> Dict[str, Any]:
    """对一份合格快照运行双低规则引擎（纯函数，无 IO、无模型调用）。"""
    require_market(STRATEGY_MARKET, enabled_markets)

    degradation: List[str] = []
    if snapshot_phase in ("", "unknown"):
        degradation.append("snapshot_session_unknown: 快照会话状态未知，时点披露以观测时间为准")

    df = snapshot if isinstance(snapshot, pd.DataFrame) else pd.DataFrame(snapshot)
    snapshot_count = len(df)

    # 1. A 股准入（沿用统一市场准入；行级按普通 A 股代码段判定）
    if "code" not in df.columns:
        df["code"] = ""
    code_mask = df["code"].map(lambda code: is_ordinary_a_share_code(str(code)))
    eligible = df[code_mask].reset_index(drop=True)
    eligible_count = len(eligible)

    # 2. 硬过滤（缺失即不通过；瀑布逐步披露）
    filtered, waterfall = apply_hard_filters(eligible)
    after_filter_count = len(filtered)

    funnel = [
        {"stage": "snapshot_rows", "count_in": snapshot_count, "count_out": snapshot_count},
        {"stage": "a_share_admission", "count_in": snapshot_count, "count_out": eligible_count},
        {"stage": "hard_filter", "count_in": eligible_count, "count_out": after_filter_count},
    ]

    if after_filter_count == 0:
        degradation.append("hard_filter_empty: 硬过滤后无合格候选")
        return {
            "engine": ENGINE_ID,
            "strategy": STRATEGY_ID,
            "strategy_version": STRATEGY_VERSION,
            "market": STRATEGY_MARKET,
            "run_id": "",
            "snapshot_count": snapshot_count,
            "eligible_count": eligible_count,
            "after_filter_count": 0,
            "funnel": funnel,
            "filter_waterfall": waterfall,
            "candidates": [],
            "candidate_count": 0,
            "snapshot_source": snapshot_source,
            "snapshot_as_of": snapshot_as_of,
            "snapshot_phase": snapshot_phase,
            "session_date": session_date,
            "data_scope": _data_scope_note(
                snapshot_source=snapshot_source,
                snapshot_as_of=snapshot_as_of,
                snapshot_phase=snapshot_phase,
                session_date=session_date,
            ),
            "effective_factor_weights": normalized_factor_weights(),
            "llm_ranked": False,
            "ranking_mode": "factor",
            "degradation": degradation,
            "risk_enabled": True,
            "portfolio_diversity_enabled": True,
            "portfolio_concentration_notes": [],
        }

    # 3. 规则评分与确定性排序
    scored = _sort_screened_candidates(compute_screen_scores(filtered))
    top = scored.head(max_results)

    # 4. 候选投影（因子拆解 + 风险软扣分 + 组合约束）
    picks: List[Dict[str, Any]] = []
    for position, (_, row) in enumerate(top.iterrows(), start=1):
        factor_scores = {
            factor: float(row.get(f"factor_{factor}_score"))
            for factor in FACTOR_WEIGHTS
            if f"factor_{factor}_score" in row.index
        }
        risk_points, risk_flags = assess_pick_risk(row)
        screen_score = round(float(row.get("screen_score") or 0.0), 4)
        pick: Dict[str, Any] = {
            "rank": position,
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
            "pe_ratio": _finite_or_none(row.get("pe_ratio")),
            "pb_ratio": _finite_or_none(row.get("pb_ratio")),
            "industry": _safe_name(row.get("industry")),
            "factor_scores": factor_scores,
            "reason": _format_reason(factor_scores),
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
    picks, portfolio_notes = apply_portfolio_overlay(picks)

    return {
        "engine": ENGINE_ID,
        "strategy": STRATEGY_ID,
        "strategy_version": STRATEGY_VERSION,
        "market": STRATEGY_MARKET,
        "run_id": "",
        "snapshot_count": snapshot_count,
        "eligible_count": eligible_count,
        "after_filter_count": after_filter_count,
        "funnel": funnel,
        "filter_waterfall": waterfall,
        "candidates": picks,
        "candidate_count": len(picks),
        "snapshot_source": snapshot_source,
        "snapshot_as_of": snapshot_as_of,
        "snapshot_phase": snapshot_phase,
        "session_date": session_date,
        "data_scope": _data_scope_note(
            snapshot_source=snapshot_source,
            snapshot_as_of=snapshot_as_of,
            snapshot_phase=snapshot_phase,
            session_date=session_date,
        ),
        "effective_factor_weights": normalized_factor_weights(),
        "llm_ranked": False,
        "ranking_mode": "factor",
        "degradation": degradation,
        "risk_enabled": True,
        "portfolio_diversity_enabled": True,
        "portfolio_concentration_notes": portfolio_notes,
    }


def _data_scope_note(
    *, snapshot_source: str, snapshot_as_of: str, snapshot_phase: str, session_date: str
) -> str:
    """因子数据来源、时点与财务口径的用户可读披露。"""
    return (
        "因子数据全部来自快照时点字段（来源 {source}，观测时点 {as_of}，会话 {phase}，交易日 {session}）；"
        "{caliber}；引擎不消费日线，不存在晚于快照或未完成的日线输入"
    ).format(
        source=snapshot_source,
        as_of=snapshot_as_of,
        phase=snapshot_phase,
        session=session_date,
        caliber=PE_RATIO_CALIBER_NOTE,
    )


def _format_reason(factor_scores: Dict[str, float]) -> str:
    if not factor_scores:
        return ""
    top_factors = sorted(factor_scores.items(), key=lambda item: (-item[1], item[0]))[:3]
    return "因子拆解（快照时点字段）：" + "、".join(f"{name} {score:.1f}" for name, score in top_factors)


def snapshot_result_to_json(payload: Dict[str, Any]) -> str:
    """把运行结果序列化为 JSON 安全文本（非有限数值按 null 落库）。"""
    return json.dumps(_json_safe(payload), ensure_ascii=False, separators=(",", ":"))


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        number = float(value)
        return number if math.isfinite(number) else None
    return value
