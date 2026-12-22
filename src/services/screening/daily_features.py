# -*- coding: utf-8 -*-
"""已完成日线的技术特征计算（pinned 旧 AlphaSift 语义）。

公式逐式转录自旧 AlphaSift 安装版（14e74fc0819267f7c04c3117a0dd0fe3f9b19404）
``compute_daily_features``，该实现派生自 AlphaSift revision
9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf（Apache-2.0），保留归属。

与旧实现的有意差异（本工单验收口径，不做旧归一化的补值）：
- 不把缺失 open/high/low/volume 补成 close（旧归一化会发明缺失价格）；
  非有限或非正的 OHLCV 行在资格边界整行剔除，并在质量旗标披露剔除数。
- 日线窗口必须以 as-of 会话日收尾（``as_of_date``）才算完成；迟于 as-of
  的行剔除后若窗口不再收在 as-of，整体不可用（返回 None，fail-closed）。
- 同一会话日的多行观测先折叠/裁定（#194）：完全一致的重复观测折叠为一
  行；同一会话日互相矛盾的观测整组不合格（剔除并披露）——输入行序不
  影响特征与资格；不可能的 K 线关系（low <= min(open, close) 且
  max(open, close) <= high 不成立）整行剔除。as-of 会话日的冲突/畸形行
  剔除后窗口不再收在 as-of，整体不可用（fail-closed）。
- RSI 沿用旧实现的零损失语义：全涨窗口（loss 恒 0）返回 None 并按
  neutral 分类，不把零损失归一化为 RSI=100。
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

import icontract as icontract_mod
import numpy as np
import pandas as pd

# 请求日线时向后取的交易日窗口（与旧实现 lookback 默认一致）。
DAILY_LOOKBACK_DAYS = 120

_DAILY_RENAME_MAP = {
    "日期": "date",
    "收盘": "close",
    "开盘": "open",
    "最高": "high",
    "最低": "low",
    "成交量": "volume",
    "成交额": "amount",
}


@icontract_mod.ensure(
    lambda result, as_of_date: result is None
    or _qualified_frame_invariant(result, pd.Timestamp(as_of_date)),
    "合格日线帧的每行必须满足 low <= min(open, close) <= max(open, close) <= high，"
    "且日期唯一升序并恰好收在 as-of",
)
def strict_completed_daily_frame(
    hist: pd.DataFrame, *, as_of_date: str
) -> Optional[pd.DataFrame]:
    """日线原始帧 → 严格合格帧（有限 OHLCV、按日期升序、收在 as-of）。

    全程向量化、按位置索引（入口 ``reset_index``），不依赖原始行标签与
    行序（#194）：

    - 非有限/非正价格或非有限成交量的行整行剔除（不补值、不外推）；
    - 不可能的 K 线关系（``low <= min(open, close)`` 且
      ``max(open, close) <= high`` 不成立）整行剔除——畸形 K 线不得进入
      特征与资格；
    - 迟于 as-of 的行剔除（post-as-of 数据不得影响资格）；
    - 同一会话日的多行观测在有效性过滤**之前**裁定（畸形竞争观测不能躲
      过冲突裁定）：完全一致的重复观测折叠为一行；存在互异观测的会话日
      整组剔除并在 quality flags 披露；
    - 剔除后最后一行日期必须等于 as_of（窗口以已完成会话收尾），否则
      返回 None（as-of 会话日自身冲突/畸形同样 fail-closed）；
    - ``as_of_date`` 不可解析返回 None（无有效截止即无可用窗口）；
    - 空帧返回 None。
    """
    if hist is None or getattr(hist, "empty", True):
        return None
    try:
        as_of = pd.Timestamp(as_of_date)
    except (TypeError, ValueError):
        # 不可解析的截止日：无法判定窗口完成性，fail-closed。
        return None
    df = hist.rename(columns=_DAILY_RENAME_MAP).reset_index(drop=True)
    if "date" not in df.columns or "close" not in df.columns:
        return None
    parsed = pd.to_datetime(df["date"], errors="coerce")
    numeric: Dict[str, Any] = {"date": parsed}
    for column in ("open", "high", "low", "close", "volume"):
        source = df[column] if column in df.columns else pd.Series(pd.NA, index=df.index)
        numeric[column] = pd.to_numeric(source, errors="coerce")
    normalized = pd.DataFrame(numeric)

    # 同一会话日观测裁定（有效性过滤之前）：完全一致的重复观测折叠为
    # 一行（NaN/pd.NA 按缺失一致语义相等）；折叠后仍有多行互异观测的
    # 会话日为矛盾组，整组剔除并计数。
    identical_collapsed = normalized.drop_duplicates(
        subset=["date", "open", "high", "low", "close", "volume"], keep="first"
    )
    conflicting_dates = identical_collapsed.loc[
        identical_collapsed["date"].duplicated(keep=False), "date"
    ]
    conflict_dropped = int(
        (
            normalized["date"].isin(conflicting_dates)
            & parsed.notna()
            & (parsed <= as_of)
        ).sum()
    )
    resolved = identical_collapsed.loc[~identical_collapsed["date"].isin(conflicting_dates)]

    # 行级有效性：有限正价格、非负有限成交量、K 线价格关系、不迟于 as-of。
    open_values = resolved["open"].to_numpy(dtype="float64", na_value=np.nan)
    high_values = resolved["high"].to_numpy(dtype="float64", na_value=np.nan)
    low_values = resolved["low"].to_numpy(dtype="float64", na_value=np.nan)
    close_values = resolved["close"].to_numpy(dtype="float64", na_value=np.nan)
    volume_values = resolved["volume"].to_numpy(dtype="float64", na_value=np.nan)
    finite_prices = (
        np.isfinite(open_values) & (open_values > 0)
        & np.isfinite(high_values) & (high_values > 0)
        & np.isfinite(low_values) & (low_values > 0)
        & np.isfinite(close_values) & (close_values > 0)
        & np.isfinite(volume_values) & (volume_values >= 0)
    )
    candle_relations = (low_values <= np.minimum(open_values, close_values)) & (
        np.maximum(open_values, close_values) <= high_values
    )
    not_late = resolved["date"].notna() & (resolved["date"] <= as_of)
    valid = (
        pd.Series(finite_prices, index=resolved.index)
        & pd.Series(candle_relations, index=resolved.index)
        & not_late
    )
    qualified = resolved.loc[valid.to_numpy(dtype=bool)].sort_values(
        "date", kind="mergesort"
    )
    if qualified.empty:
        return None
    if qualified["date"].iloc[-1] != as_of:
        # 窗口未收在 as-of（供应商数据陈旧、as-of 会话日观测冲突或被剔除）：
        # 不得用旧窗口冒充。
        return None
    if "amount" in df.columns:
        qualified = qualified.assign(
            amount=pd.to_numeric(
                df.loc[qualified.index, "amount"], errors="coerce"
            ).to_numpy()
        )
    else:
        qualified = qualified.assign(amount=float("nan"))
    qualified = qualified.reset_index(drop=True)
    # 冲突观测审计事实随帧携带（reset_index 后写入，供质量旗标披露）。
    qualified.attrs["strict_conflict_dropped_rows"] = conflict_dropped
    return qualified


def _qualified_frame_invariant(result: pd.DataFrame, as_of: pd.Timestamp) -> bool:
    """:func:`strict_completed_daily_frame` 非空结果的完整不变式（全帧复扫）。"""
    open_values = result["open"].to_numpy(dtype="float64", na_value=np.nan)
    high_values = result["high"].to_numpy(dtype="float64", na_value=np.nan)
    low_values = result["low"].to_numpy(dtype="float64", na_value=np.nan)
    close_values = result["close"].to_numpy(dtype="float64", na_value=np.nan)
    relations = (low_values <= np.minimum(open_values, close_values)) & (
        np.maximum(open_values, close_values) <= high_values
    )
    dates = result["date"]
    return bool(
        relations.all()
        and dates.is_unique
        and bool(dates.is_monotonic_increasing)
        and dates.iloc[-1] == as_of
    )


def compute_daily_features(
    hist: pd.DataFrame, *, as_of_date: str
) -> Optional[Dict[str, Any]]:
    """对一份已完成日线窗口计算 pinned 技术特征；窗口不可用返回 None。

    特征键与旧实现一一对应（含质量旗标），供日线硬过滤、评分与
    风控消费；返回值必须 JSON 可序列化（持久化后供零出站复算）。
    """
    frame = strict_completed_daily_frame(hist, as_of_date=as_of_date)
    if frame is None:
        return None
    dropped = len(pd.DataFrame(hist)) - len(frame) if hist is not None else 0
    close = frame["close"].astype(float)
    ma5 = close.rolling(5).mean()
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()
    last_close = float(close.iloc[-1])
    last_ma5 = _last_float(ma5)
    last_ma20 = _last_float(ma20)
    last_ma60 = _last_float(ma60)

    lookback_idx = max(0, len(close) - 61)
    base_close = float(close.iloc[lookback_idx])
    change_60d = (last_close / base_close - 1.0) * 100 if base_close > 0 else None

    macd_status = _compute_macd_status(close)
    rsi_value = _compute_rsi(close)
    rsi_status = _classify_rsi(rsi_value)
    ma_bullish = bool(
        last_ma5 is not None
        and last_ma20 is not None
        and last_ma60 is not None
        and last_ma5 >= last_ma20 >= last_ma60
    )
    price_above_ma20 = bool(last_ma20 is not None and last_close >= last_ma20)
    signal_score = _compute_signal_score(
        change_60d=change_60d,
        ma_bullish=ma_bullish,
        price_above_ma20=price_above_ma20,
        macd_status=macd_status,
        rsi_status=rsi_status,
    )
    quality = _compute_daily_quality(
        hist, frame, dropped_rows=dropped
    )
    return {
        "daily_data_points": int(len(close)),
        "change_60d": None if change_60d is None else round(float(change_60d), 4),
        "ma5": last_ma5,
        "ma20": last_ma20,
        "ma60": last_ma60,
        "ma_bullish": ma_bullish,
        "price_above_ma20": price_above_ma20,
        "macd_status": macd_status,
        "rsi_status": rsi_status,
        "rsi14": None if rsi_value is None else round(float(rsi_value), 4),
        "signal_score": round(float(signal_score), 4),
        **_compute_shape_features(frame, last_close=last_close, last_ma20=last_ma20),
        **quality,
        "daily_source": str(getattr(hist, "attrs", {}).get("daily_source", "") or ""),
    }


def _compute_daily_quality(
    hist: pd.DataFrame,
    strict: pd.DataFrame,
    *,
    dropped_rows: int,
) -> Dict[str, Any]:
    """日线质量分与紧凑审计旗标（观测口径为剔除前的原始归一帧）。"""
    score = 100.0
    flags: list[str] = []
    points = len(strict)
    if points < 30:
        score -= 35
        flags.append("short_history_lt30")
    elif points < 60:
        score -= 15
        flags.append("short_history_lt60")
    if dropped_rows > 0:
        flags.append(f"strict_ohlcv_dropped_rows={dropped_rows}")
    conflict_dropped = int(
        getattr(strict, "attrs", {}).get("strict_conflict_dropped_rows", 0) or 0
    )
    if conflict_dropped > 0:
        # 同一会话日互相矛盾的重复观测整组剔除数：与畸形/缺失剔除分开披露，
        # 供应商数据冲突可归因。
        flags.append(f"strict_daily_conflict_dropped_rows={conflict_dropped}")
    if bool(getattr(hist, "attrs", {}).get("daily_stale", False)):
        score -= 25
        flags.append("stale_cache")
    source_errors = list(getattr(hist, "attrs", {}).get("source_errors", []) or [])
    if source_errors:
        score -= min(len(source_errors) * 5, 20)
        flags.append("fallback_errors")
    return {
        "daily_quality_score": round(max(score, 0.0), 4),
        "daily_quality_flags": ";".join(flags),
    }


def _compute_shape_features(
    df: pd.DataFrame,
    *,
    last_close: float,
    last_ma20: Optional[float],
) -> Dict[str, Any]:
    previous = df.iloc[:-1].tail(20)
    recent = df.tail(20)
    last = df.iloc[-1]
    prev_high_20d = _series_max(previous["high"])
    range_20d_pct = _range_pct(recent)
    breakout_20d_pct = (
        (last_close / prev_high_20d - 1.0) * 100
        if prev_high_20d is not None and prev_high_20d > 0
        else None
    )
    volume_ratio_20d = _volume_ratio_20d(df)
    body_pct = _body_pct(last)
    pullback_to_ma20_pct = (
        (last_close / last_ma20 - 1.0) * 100
        if last_ma20 is not None and last_ma20 > 0
        else None
    )
    volatility_20d_pct = _volatility_20d_pct(recent["close"])
    max_drawdown_20d_pct = _max_drawdown_pct(recent["close"])
    atr_20_pct = _atr_20_pct(df)
    return {
        "prev_high_20d": _round_or_none(prev_high_20d),
        "range_20d_pct": _round_or_none(range_20d_pct),
        "breakout_20d_pct": _round_or_none(breakout_20d_pct),
        "volume_ratio_20d": _round_or_none(volume_ratio_20d),
        "body_pct": _round_or_none(body_pct),
        "pullback_to_ma20_pct": _round_or_none(pullback_to_ma20_pct),
        "consolidation_days_20d": _consolidation_days(previous),
        "volatility_20d_pct": _round_or_none(volatility_20d_pct),
        "max_drawdown_20d_pct": _round_or_none(max_drawdown_20d_pct),
        "atr_20_pct": _round_or_none(atr_20_pct),
    }


def _series_max(series: pd.Series) -> Optional[float]:
    values = pd.to_numeric(series, errors="coerce").dropna()
    if values.empty:
        return None
    return float(values.max())


def _range_pct(df: pd.DataFrame) -> Optional[float]:
    high = pd.to_numeric(df["high"], errors="coerce").dropna()
    low = pd.to_numeric(df["low"], errors="coerce").dropna()
    if high.empty or low.empty:
        return None
    low_min = float(low.min())
    if low_min <= 0:
        return None
    return (float(high.max()) / low_min - 1.0) * 100


def _volume_ratio_20d(df: pd.DataFrame) -> Optional[float]:
    volume = pd.to_numeric(df["volume"], errors="coerce")
    if len(volume) < 2 or pd.isna(volume.iloc[-1]):
        return None
    previous = volume.iloc[:-1].tail(20).dropna()
    if previous.empty:
        return None
    base = float(previous.mean())
    if base <= 0:
        return None
    return float(volume.iloc[-1]) / base


def _volatility_20d_pct(close: pd.Series) -> Optional[float]:
    values = pd.to_numeric(close, errors="coerce").dropna()
    returns = values.pct_change().dropna()
    if len(returns) < 2:
        return None
    std = float(returns.std())
    if not math.isfinite(std):
        return None
    return float(std * (252 ** 0.5) * 100)


def _max_drawdown_pct(close: pd.Series) -> Optional[float]:
    values = pd.to_numeric(close, errors="coerce").dropna()
    if values.empty:
        return None
    running_high = values.cummax()
    drawdowns = values / running_high - 1.0
    return min(float(drawdowns.min()) * 100, 0.0)


def _atr_20_pct(df: pd.DataFrame) -> Optional[float]:
    high = _numeric_series(df["high"])
    low = _numeric_series(df["low"])
    close = _numeric_series(df["close"])
    previous_close = close.shift(1)
    true_range = _numeric_series(
        pd.concat(
            [
                high - low,
                (high - previous_close).abs(),
                (low - previous_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
    )
    atr = true_range.tail(20).dropna()
    valid_close = close.dropna()
    if atr.empty or valid_close.empty:
        return None
    last_close = float(valid_close.iloc[-1])
    atr_value = float(atr.iloc[-1])
    if math.isnan(atr_value) or last_close <= 0:
        return None
    return atr_value / last_close * 100


def _numeric_series(series: Any) -> pd.Series:
    """类型化边界：pandas-stubs 对 concat/max 的返回推断过宽，收窄一次。"""
    numeric = pd.to_numeric(pd.Series(series), errors="coerce")
    assert isinstance(numeric, pd.Series), "Series 输入的 to_numeric 返回 Series"
    return numeric


def _consolidation_days(
    previous: pd.DataFrame, *, max_range_pct: float = 12.0
) -> Optional[int]:
    if previous.empty:
        return None
    for days in range(min(len(previous), 20), 1, -1):
        window = previous.tail(days)
        range_pct = _range_pct(window)
        if range_pct is not None and range_pct <= max_range_pct:
            return int(days)
    return 0


def _body_pct(row: pd.Series) -> Optional[float]:
    open_price = row.get("open")
    close_price = row.get("close")
    if _is_nan(open_price) or _is_nan(close_price) or float(open_price) <= 0:
        return None
    return (float(close_price) / float(open_price) - 1.0) * 100


def _round_or_none(value: Optional[float]) -> Optional[float]:
    if value is None or _is_nan(value):
        return None
    return round(float(value), 4)


def _is_nan(value: Any) -> bool:
    try:
        return bool(math.isnan(float(value)))
    except (TypeError, ValueError):
        return False


def _compute_macd_status(close: pd.Series) -> str:
    if len(close) < 35:
        return "neutral"
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    diff = ema12 - ema26
    dea = diff.ewm(span=9, adjust=False).mean()
    last_diff = float(diff.iloc[-1])
    last_dea = float(dea.iloc[-1])
    if last_diff > last_dea and last_diff > 0:
        return "bullish"
    if last_diff < last_dea and last_diff < 0:
        return "bearish"
    return "neutral"


def _compute_rsi(close: pd.Series, period: int = 14) -> Optional[float]:
    """pinned 简单均值 RSI：最后 ``period`` 个增量涨/跌均值之比。

    与旧实现一致（Pandas simple rolling mean 口径，非 Wilder 累积平滑）：
    loss 均值为 0（含全涨窗口）时 rs 无定义，返回 None 并由
    :func:`_classify_rsi` 按 neutral 处理，不把零损失归一化为 100。
    """
    if len(close) <= period:
        return None
    close = close.astype(float)
    delta = close.diff()
    if not delta.iloc[1:].ne(0).any():
        return None
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = float(gain.iloc[-period:].mean())
    avg_loss = float(loss.iloc[-period:].mean())
    if avg_loss <= 0:
        return None
    rs = avg_gain / avg_loss
    value = 100.0 - 100.0 / (1.0 + rs)
    return None if not math.isfinite(value) else value


def _classify_rsi(value: Optional[float]) -> str:
    if value is None:
        return "neutral"
    if value <= 35:
        return "oversold"
    if value >= 70:
        return "overbought"
    return "neutral"


def _compute_signal_score(
    *,
    change_60d: Optional[float],
    ma_bullish: bool,
    price_above_ma20: bool,
    macd_status: str,
    rsi_status: str,
) -> float:
    score = 50.0
    if ma_bullish:
        score += 14
    if price_above_ma20:
        score += 10
    if macd_status == "bullish":
        score += 12
    elif macd_status == "bearish":
        score -= 12
    if change_60d is not None:
        if 0 <= change_60d <= 35:
            score += min(change_60d * 0.35, 12)
        elif change_60d > 60:
            score -= min((change_60d - 60) * 0.20, 12)
        elif change_60d < -25:
            score -= min(abs(change_60d + 25) * 0.25, 10)
    if rsi_status == "oversold":
        score += 4
    elif rsi_status == "overbought":
        score -= 6
    return max(0.0, min(score, 100.0))


def _last_float(series: pd.Series) -> Optional[float]:
    value = series.iloc[-1]
    if pd.isna(value):
        return None
    return round(float(value), 4)
