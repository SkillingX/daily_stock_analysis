# -*- coding: utf-8 -*-
"""
Analysis tools — wraps StockTrendAnalyzer as an agent-callable tool.

Tools:
- analyze_trend: comprehensive technical trend analysis
"""

import logging
import math
from datetime import date
from decimal import Decimal, DecimalException
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    import numpy as np

import pandas as pd

from src.agent.tools.registry import ToolParameter, ToolDefinition
from src.utils.data_processing import finite_nonnegative_volume

logger = logging.getLogger(__name__)


def _merge_today_realtime_bar(
    stock_code: str, df: Optional[pd.DataFrame]
) -> Optional[pd.DataFrame]:
    """盘中将今日实时行情合并为 df 最后一根 bar，避免 current_price 用昨收。

    背景：``load_history_df`` 的日线数据收盘后才落库。盘中生成报告时，df 最后一根
    是昨日收盘，导致 ``StockTrendAnalyzer.current_price = 昨收``（如 58.93），而非
    实时价（如 64.82）。本函数在 df 最后一根日期早于今天、且今天为交易日时，取
    实时行情构造今日 bar 并 append，使技术分析（含 current_price/MA/bias）统一基于
    含今日实时的数据。

    守卫（任一不满足则原样返回 df，零行为变化）：
      1. df 为空 / 无 date 列
      2. df 最后一根日期 >= 今天（今日已入库 / 未来日，收盘后场景）
      3. 今天非 A 股交易日（避免周末/假日 append 与昨收重复的 bar 污染 MA）
      4. 实时行情获取失败 / price<=0（优雅降级，不阻塞分析）

    Args:
        stock_code: A 股代码，如 '600176'。
        df: ``load_history_df`` 返回的历史日线 DataFrame。

    Returns:
        合并了今日实时 bar 的 df；不满足守卫时原样返回 df。
    """
    if df is None or df.empty or "date" not in df.columns:
        return df

    try:
        last_date_raw = pd.Timestamp(df.iloc[-1]["date"]).date()
    except (ValueError, TypeError):
        return df
    if not isinstance(last_date_raw, date) or pd.isna(last_date_raw):
        # NaT/畸形日期行无法判定库内窗口，保守不合并。
        return df
    last_date: date = last_date_raw

    # Issue #169 复审：market 与时钟只解析一次，陈旧库判据、交易日判据、
    # session 准入与当日 bar 日期全程使用市场本地日期。宿主时区的
    # ``date.today()`` 在异地宿主上会把前一交易日误判为已入库、把今日盘
    # 中报价盖成宿主日期。
    from src.core.trading_calendar import (
        get_market_for_stock,
        get_market_now,
        is_market_open,
    )

    market = get_market_for_stock(stock_code) or "cn"
    market_now = get_market_now(market)
    today = market_now.date()

    # 守卫 2：今日已入库（收盘后）或 df 含未来日期 → 无需合并
    if last_date >= today:
        return df

    # 守卫 3：今天非交易日 → 不合并（避免污染）。is_market_open 对日历
    # 不可用自带 fail-open（按交易日处理），实时行情本身仍能反映成交。
    if not is_market_open(market, today):
        logger.debug(
            "analyze_trend(%s): 今天非交易日，跳过实时 bar 合并", stock_code
        )
        return df

    # 取实时行情（复用 data_tools 的 fetcher manager singleton）
    try:
        from src.agent.tools.data_tools import _get_fetcher_manager

        quote = _get_fetcher_manager().get_realtime_quote(stock_code)
    except Exception as exc:
        logger.debug(
            "analyze_trend(%s): 实时行情获取异常，回退历史: %s", stock_code, exc
        )
        return df

    if not quote or not quote.price or quote.price <= 0:
        logger.debug(
            "analyze_trend(%s): 实时行情不可用或价格无效，回退历史", stock_code
        )
        return df

    # Issue #169：与主管线共用同一条 Tencent 当日 session 准入与量单位规则。
    # 前一交易日、当日盘前、时间缺失/畸形或超前时钟的腾讯报价不构造当日
    # bar；量维度只在历史行单位可证且报价量非缺失时并入，缺失不伪造为零。
    from data_provider.realtime_types import (
        RealtimeSource,
        _cn_daily_volume_in_shares,
    )
    from src.core.trading_calendar import provider_quote_session_admission

    quote_source = getattr(quote, "source", None)
    tencent_cn = (
        market == "cn"
        and getattr(quote_source, "value", quote_source)
        == RealtimeSource.TENCENT.value
    )
    if tencent_cn:
        if not provider_quote_session_admission(
            quote,
            session_date=today.isoformat(),
            market=market,
            market_now=market_now,
        ):
            logger.debug(
                "analyze_trend(%s): 腾讯报价未通过当日 session 准入，回退历史",
                stock_code,
            )
            return df

    volume_value: Optional[float] = None
    volume_unverified = False
    if tencent_cn:
        if getattr(quote, "volume", None) is None:
            # 报价量缺失：不伪造零，量维度不可核实。
            volume_unverified = True
        else:
            # 单位核实复用共享助手：显式 data_source/dataSource 来源、
            # 已知落库单位来源与成交额×日内价格区间的独立证据都由
            # _cn_daily_volume_in_shares 判定；无法证实的行保持原样
            # （量维度不可核实），bar 不被整体拒绝。
            shares = [
                _cn_daily_volume_in_shares(bar, code=stock_code)
                for bar in df.to_dict("records")
            ]
            if all(value is not None for value in shares):
                df = df.assign(volume=shares)
                volume_value = float(quote.volume)
            else:
                volume_unverified = True
    else:
        # 非 Tencent：量缺失保持缺失（不伪造为零），真零原样写入。
        volume = getattr(quote, "volume", None)
        volume_value = float(volume) if volume is not None else None

    # 构造今日 bar：open/high/low/close/volume/amount/pct_chg 取自实时行情；
    # 其余列（ma5/ma10/volume_ratio 等）留 NaN，由 StockTrendAnalyzer 内部重算。
    new_row = {
        "date": pd.Timestamp(today),
        "open": float(quote.open_price or quote.price),
        "high": float(quote.high or quote.price),
        "low": float(quote.low or quote.price),
        "close": float(quote.price),
        "amount": float(quote.amount or 0),
        "pct_chg": float(getattr(quote, "change_pct", None) or 0),
    }
    if volume_value is not None:
        new_row["volume"] = volume_value
    # 只填充 df 已有的列，缺失列自动 NaN
    row_for_df = {k: v for k, v in new_row.items() if k in df.columns}
    merged = pd.concat([df, pd.DataFrame([row_for_df])], ignore_index=True)
    if volume_unverified:
        # 与主管线同一 attrs 哨兵：量类指标（量比/量能趋势）据此置 null，
        # 避免 analyzer 把缺失量当成正常数值输出。
        merged.attrs["volume_unverified"] = True
    logger.info(
        "analyze_trend(%s): 盘中合并今日实时 bar (price=%.2f, 昨收=%.2f)",
        stock_code,
        quote.price,
        float(df.iloc[-1]["close"]),
    )
    return merged


def _fetch_trend_data(stock_code: str) -> tuple[Any, str]:
    """Fetch historical OHLCV (DataFrame) for trend analysis. DB first, then DataFetcher fallback.

    盘中会合并今日实时行情 bar（见 _merge_today_realtime_bar），避免 current_price
    使用过时的昨收价。返回 (df, source)；启用窗口路径失败时 source 携带显式原因。
    """
    from src.services.history_loader import load_history_df

    df, source = load_history_df(stock_code, days=60)
    return _merge_today_realtime_bar(stock_code, df), source


def _handle_analyze_trend(stock_code: str) -> dict[str, Any]:
    """Run technical trend analysis on a stock."""
    from src.core.market_policy import require_stock_market
    require_stock_market(stock_code)
    from src.stock_analyzer import StockTrendAnalyzer

    if not (stock_code and str(stock_code).strip()):
        return {"error": "stock_code is required"}

    df, history_source = _fetch_trend_data(stock_code)
    if df is None or df.empty:
        if history_source and history_source != "none":
            # issue #86（PR87 spec）：换源/重叠冲突扩窗的显式拒绝原因到达工具消费方。
            return {
                "error": (
                    f"No historical data available for trend analysis on {stock_code}: {history_source}"
                )
            }
        return {
            "error": f"No historical data available for trend analysis on {stock_code}"
        }

    if len(df) < 20:
        return {
            "error": f"Insufficient data for trend analysis on {stock_code} (need >= 20 days)"
        }

    analyzer = StockTrendAnalyzer()
    try:
        result = analyzer.analyze(df, stock_code)
    except Exception:
        logger.warning(
            "analyze_trend(%s): Trend analysis failed", stock_code, exc_info=True
        )
        return {"error": f"Trend analysis failed for {stock_code}"}

    return {
        "code": result.code,
        "trend_status": result.trend_status.value,
        "ma_alignment": result.ma_alignment,
        "trend_strength": result.trend_strength,
        "ma5": result.ma5,
        "ma10": result.ma10,
        "ma20": result.ma20,
        "ma60": result.ma60,
        "current_price": result.current_price,
        "bias_ma5": round(result.bias_ma5, 2),
        "bias_ma10": round(result.bias_ma10, 2),
        "bias_ma20": round(result.bias_ma20, 2),
        "volume_status": result.volume_status.value,
        "volume_ratio_5d": round(result.volume_ratio_5d, 2) if result.volume_ratio_5d is not None else None,
        "volume_trend": result.volume_trend,
        "support_ma5": result.support_ma5,
        "support_ma10": result.support_ma10,
        "resistance_levels": result.resistance_levels,
        "support_levels": result.support_levels,
        "macd_dif": round(result.macd_dif, 4),
        "macd_dea": round(result.macd_dea, 4),
        "macd_bar": round(result.macd_bar, 4),
        "macd_status": result.macd_status.value,
        "macd_signal": result.macd_signal,
        "rsi_6": round(result.rsi_6, 2),
        "rsi_12": round(result.rsi_12, 2),
        "rsi_24": round(result.rsi_24, 2),
        "rsi_status": result.rsi_status.value,
        "rsi_signal": result.rsi_signal,
        "buy_signal": result.buy_signal.value,
        "signal_score": result.signal_score,
        "signal_reasons": result.signal_reasons,
        "risk_factors": result.risk_factors,
    }


analyze_trend_tool = ToolDefinition(
    name="analyze_trend",
    description="Run comprehensive technical trend analysis on a stock. "
    "Fetches historical data from database or data source. "
    "Returns MA alignment, bias rates, MACD status, RSI levels, "
    "volume analysis, support/resistance levels, and a buy/sell signal "
    "with a score (0-100).",
    parameters=[
        ToolParameter(
            name="stock_code",
            type="string",
            description="Stock code to analyze, e.g., '600519'",
        ),
    ],
    handler=_handle_analyze_trend,
    category="analysis",
)


# ============================================================
# calculate_ma — flexible moving average calculator
# ============================================================


def _handle_calculate_ma(
    stock_code: str, periods: Optional[str] = None, days: int = 120
) -> dict[str, Any]:
    """Calculate moving averages for arbitrary periods from historical K-line data."""
    from src.core.market_policy import require_stock_market
    require_stock_market(stock_code)
    from src.services.history_loader import load_history_df

    df, source = load_history_df(stock_code, days=days)

    if df is None or df.empty:
        if source and source != "none":
            return {"error": f"No historical data for {stock_code}: {source}"}
        return {"error": f"No historical data for {stock_code}"}

    # Parse requested periods (default: 5,10,20,30,60,120,250)
    default_periods = [5, 10, 20, 30, 60, 120, 250]
    if periods:
        try:
            requested = [
                int(p.strip()) for p in periods.split(",") if p.strip().isdigit()
            ]
            period_list = sorted(set(requested)) if requested else default_periods
        except Exception:
            period_list = default_periods
    else:
        period_list = default_periods

    close = df["close"]
    current_price = float(close.iloc[-1])
    result: dict[str, Any] = {
        "code": stock_code,
        "source": source,
        "current_price": round(current_price, 2),
        "data_points": len(df),
        "ma": {},
    }

    for period in period_list:
        if len(close) < period:
            result["ma"][f"ma{period}"] = None
            continue
        ma_val = float(close.rolling(window=period).mean().iloc[-1])
        bias = round((current_price - ma_val) / ma_val * 100, 2) if ma_val else None
        result["ma"][f"ma{period}"] = {
            "value": round(ma_val, 2),
            "bias_pct": bias,
            "price_above": current_price > ma_val,
        }

    # Summary: how many MAs is the price above?
    ma_values = [v for v in result["ma"].values() if v is not None]
    above_count = sum(1 for v in ma_values if v["price_above"])
    result["above_ma_count"] = above_count
    result["total_ma_count"] = len(ma_values)
    result["ma_alignment"] = (
        "多头排列"
        if above_count == len(ma_values)
        else "空头排列"
        if above_count == 0
        else f"混合({above_count}/{len(ma_values)}条均线上方)"
    )
    return result


calculate_ma_tool = ToolDefinition(
    name="calculate_ma",
    description="Calculate moving averages (MA5/10/20/30/60/120/250 or custom periods) "
    "for a stock. Returns each MA value, price bias %, and whether price "
    "is above each MA. Also returns overall MA alignment (多头/空头/混合).",
    parameters=[
        ToolParameter(
            name="stock_code",
            type="string",
            description="Stock code, e.g., '600519'",
        ),
        ToolParameter(
            name="periods",
            type="string",
            description="Comma-separated MA periods to calculate (default: '5,10,20,30,60,120,250'). "
            "E.g., '5,10,20,60'",
            required=False,
            default="5,10,20,30,60,120,250",
        ),
        ToolParameter(
            name="days",
            type="integer",
            description="Number of trading days to fetch history for (default: 120)",
            required=False,
            default=120,
        ),
    ],
    handler=_handle_calculate_ma,
    category="analysis",
)


# ============================================================
# get_volume_analysis — volume-price relationship analysis
# ============================================================


def _handle_get_volume_analysis(stock_code: str, days: int = 30) -> dict[str, Any]:
    """Analyse volume-price patterns over recent trading days."""
    from src.core.market_policy import require_stock_market
    require_stock_market(stock_code)
    from src.services.history_loader import load_history_df

    df, source = load_history_df(stock_code, days=max(days + 20, 60))

    if df is None or df.empty:
        if source and source != "none":
            return {"error": f"No historical data for {stock_code}: {source}"}
        return {"error": f"No historical data for {stock_code}"}

    df = df.tail(days).copy()
    if len(df) < 5:
        return {
            "error": f"Insufficient data for volume analysis (got {len(df)} days, need >= 5)"
        }

    def _finite(value: Any) -> Optional[float]:
        """非有限均值不是测量结果：缺失/不可用统一 null（issue #170）。"""
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        return parsed if math.isfinite(parsed) else None

    close = df["close"]
    volume = df["volume"]

    # Average volumes（窗口内含缺失量时均值可能为 NaN，导出前统一清洗）
    avg_vol_5 = _finite(volume.tail(5).mean())
    avg_vol_10 = _finite(volume.tail(10).mean())
    avg_vol_20 = _finite(volume.tail(20).mean()) if len(df) >= 20 else avg_vol_10
    latest_vol = _finite(volume.iloc[-1])
    vol_ratio_5d = (
        round(latest_vol / avg_vol_5, 2)
        if avg_vol_5 is not None and avg_vol_5 > 0 and latest_vol is not None
        else None
    )
    vol_ratio_20d = (
        round(latest_vol / avg_vol_20, 2)
        if avg_vol_20 is not None and avg_vol_20 > 0 and latest_vol is not None
        else None
    )

    # Price direction for each day
    price_up = (close.diff() > 0)  # type: ignore[operator]  # True = up day

    # Volume-price correlation (last N days)
    try:
        pairs = df[["volume", "close"]].astype(float).replace(
            [math.inf, -math.inf], float("nan")
        ).dropna()
        vp_corr = None
        # Floating-point centering can give a constant decimal series nonzero variance.
        if pairs["volume"].nunique() > 1 and pairs["close"].nunique() > 1:
            corr = float(pairs["volume"].corr(pairs["close"]))
            vp_corr = round(corr, 3) if math.isfinite(corr) else None
    except Exception:
        vp_corr = None

    # Detect shrinking volume on up days (bearish divergence) vs expanding on up days (healthy)
    # 无有效观测的一侧记 None：不得用 0.0 伪造方向性背离（issue #170）。
    up_days = df[price_up]
    down_days = df[~price_up]
    avg_up_vol = _finite(up_days["volume"].mean()) if len(up_days) > 0 else None
    avg_down_vol = _finite(down_days["volume"].mean()) if len(down_days) > 0 else None

    # Volume trend: compare last 5 days vs prior 5 days
    if len(volume) >= 10:
        # 两个窗口都必须有完整的 5 个有效样本：单观测均值不得伪造五日
        # 方向标签（issue #170）。
        recent_qualified = [
            finite_nonnegative_volume(value) for value in volume.tail(5)
        ]
        prior_qualified = [
            finite_nonnegative_volume(value) for value in volume.iloc[-10:-5]
        ]
        if all(v is not None for v in recent_qualified) and all(
            v is not None for v in prior_qualified
        ):
            recent_5_avg = sum(recent_qualified) / 5
            prior_5_avg = sum(prior_qualified) / 5
            if prior_5_avg > 0:
                # 共享资格输入上的算术仍须有限（issue #170 复审）：
                # 5×1e-300 vs 5×1e300 的比值溢出为 inf 不得标「放量」。
                pct_raw = (recent_5_avg - prior_5_avg) / prior_5_avg * 100
                if math.isfinite(pct_raw):
                    vol_trend_pct = round(pct_raw, 1)
                    vol_trend = (
                        "放量"
                        if vol_trend_pct > 20
                        else "缩量"
                        if vol_trend_pct < -20
                        else "量能平稳"
                    )
                else:
                    vol_trend_pct = None
                    vol_trend = "量能不可核实"
            else:
                # 对比基线为零：趋势不可用，不得伪造「量能平稳」。
                vol_trend_pct = None
                vol_trend = "量能不可核实"
        else:
            vol_trend_pct = None
            vol_trend = "量能不可核实"
    else:
        vol_trend_pct = None
        vol_trend = "数据不足"

    # High-volume days (> 2x 20d avg)
    high_vol_days = (
        int((volume > avg_vol_20 * 2).sum()) if avg_vol_20 is not None and avg_vol_20 > 0 else 0
    )

    # Volume-price pattern interpretation
    pattern = "未知"
    if avg_up_vol is not None and avg_down_vol is not None and avg_up_vol > avg_down_vol * 1.3:
        pattern = "量价配合良好（上涨放量、下跌缩量）"
    elif avg_up_vol is not None and avg_down_vol is not None and avg_down_vol > avg_up_vol * 1.3:
        pattern = "量价背离（下跌放量、上涨缩量，偏空）"
    elif vol_ratio_5d and vol_ratio_5d > 1.5:
        pattern = "近期明显放量"
    elif vol_ratio_5d and vol_ratio_5d < 0.6:
        pattern = "近期明显缩量"
    else:
        pattern = "量价关系中性"

    return {
        "code": stock_code,
        "source": source,
        "period_days": len(df),
        "latest_volume": latest_vol,
        "avg_volume_5d": round(avg_vol_5, 0) if avg_vol_5 is not None else None,
        "avg_volume_20d": round(avg_vol_20, 0) if avg_vol_20 is not None else None,
        "volume_ratio_vs_5d": vol_ratio_5d,
        "volume_ratio_vs_20d": vol_ratio_20d,
        "avg_up_day_volume": round(avg_up_vol, 0) if avg_up_vol is not None else None,
        "avg_down_day_volume": round(avg_down_vol, 0) if avg_down_vol is not None else None,
        "volume_trend": vol_trend,
        "volume_trend_pct": vol_trend_pct,
        "high_volume_days": high_vol_days,
        "volume_price_corr": vp_corr,
        "pattern": pattern,
    }


get_volume_analysis_tool = ToolDefinition(
    name="get_volume_analysis",
    description="Analyse volume-price relationship for a stock. Returns volume ratios, "
    "average volume on up vs down days, volume trend (expanding/shrinking), "
    "and pattern interpretation (量价配合/背离). Useful for confirming trend "
    "strength and detecting distribution or accumulation phases.",
    parameters=[
        ToolParameter(
            name="stock_code",
            type="string",
            description="Stock code, e.g., '600519'",
        ),
        ToolParameter(
            name="days",
            type="integer",
            description="Number of recent trading days to analyse (default: 30)",
            required=False,
            default=30,
        ),
    ],
    handler=_handle_get_volume_analysis,
    category="analysis",
)


# ============================================================
# analyze_pattern — candlestick / chart pattern recognition
# ============================================================


def _handle_analyze_pattern(stock_code: str, days: int = 60) -> dict[str, Any]:
    """Detect common candlestick and chart patterns in recent price history."""
    from src.core.market_policy import require_stock_market
    require_stock_market(stock_code)
    from src.services.history_loader import load_history_df

    df, source = load_history_df(stock_code, days=max(days, 120))

    if df is None or df.empty:
        if source and source != "none":
            return {"error": f"No historical data for {stock_code}: {source}"}
        return {"error": f"No historical data for {stock_code}"}

    df = df.tail(days).copy().reset_index(drop=True)
    if len(df) < 10:
        return {
            "error": f"Insufficient data for pattern analysis (got {len(df)} days, need >= 10)"
        }

    o: Any = df["open"].values
    h: Any = df["high"].values
    l: Any = df["low"].values  # noqa: E741
    c: Any = df["close"].values

    def has_breakout_volume() -> bool:
        """放量突破必须有完整 5 日基线与有效的当日量（issue #170）。

        只看本次实际加载的窗口；issue #169 的 volume_unverified 哨兵仅对
        携带它的那个 frame 生效，pd.NA 的真值歧义按无效量处理。
        """
        if "volume" not in df:
            return False
        try:
            if df.attrs.get("volume_unverified"):
                return False
            # Decimal 拒绝布尔/None/非有限等不可证实值，并在 1.5 倍边界保持
            # 精确相等语义（浮点 sum/除法会在边界漂移）。
            volumes = [Decimal(str(value)) for value in df["volume"].tail(6)]
            if not all(v.is_finite() and v >= 0 for v in volumes):
                return False
            avg_5d = sum(volumes[:-1], Decimal("0")) / 5
            return avg_5d > 0 and volumes[-1] > avg_5d * Decimal("1.5")
        except (DecimalException, TypeError, ValueError):
            return False

    patterns_detected = []
    n = len(c)

    # ---- Helpers ----
    def body(i: int) -> float:
        return float(abs(c[i] - o[i]))

    def upper_shadow(i: int) -> float:
        return float(h[i] - max(c[i], o[i]))

    def lower_shadow(i: int) -> float:
        return float(min(c[i], o[i]) - l[i])

    def is_bullish(i: int) -> bool:
        return bool(c[i] > o[i])

    def is_bearish(i: int) -> bool:
        return bool(c[i] < o[i])

    avg_body = sum(body(i) for i in range(n)) / n if n > 0 else 1

    # --- Single-candle patterns (last 3 days) ---
    for i in range(max(0, n - 3), n):
        bd = body(i)
        us = upper_shadow(i)
        ls = lower_shadow(i)

        # Doji
        if bd < avg_body * 0.1 and (us + ls) > bd * 3:
            patterns_detected.append(
                {
                    "pattern": "十字星 (Doji)",
                    "type": "reversal_signal",
                    "day_offset": -(n - 1 - i),
                    "strength": "弱",
                    "desc": "多空平衡，可能变盘信号",
                }
            )

        # Hammer / Hanging Man
        if ls > body(i) * 2 and us < body(i) * 0.5:
            label = (
                "锤子线 (Hammer)"
                if i == 0 or c[i] >= c[i - 1]
                else "上吊线 (Hanging Man)"
            )
            patterns_detected.append(
                {
                    "pattern": label,
                    "type": "reversal_signal",
                    "day_offset": -(n - 1 - i),
                    "strength": "中",
                    "desc": "下影线长，潜在支撑/反转",
                }
            )

        # Shooting Star / Inverted Hammer
        if us > body(i) * 2 and ls < body(i) * 0.5:
            label = "流星线 (Shooting Star)" if is_bearish(i) else "倒锤子"
            patterns_detected.append(
                {
                    "pattern": label,
                    "type": "bearish_signal",
                    "day_offset": -(n - 1 - i),
                    "strength": "中",
                    "desc": "上影线长，潜在压力/反转",
                }
            )

        # Big bullish / bearish candle
        if bd > avg_body * 2.5:
            label = "大阳线" if is_bullish(i) else "大阴线"
            t = "bullish" if is_bullish(i) else "bearish"
            patterns_detected.append(
                {
                    "pattern": label,
                    "type": t,
                    "day_offset": -(n - 1 - i),
                    "strength": "强",
                    "desc": "实体大，方向明确",
                }
            )

    # --- Multi-candle patterns (use last 10 days) ---
    if n >= 3:
        i = n - 1
        # Morning Star (早晨之星) — bottom reversal
        if (
            is_bearish(i - 2)
            and body(i - 2) > avg_body * 1.5
            and body(i - 1) < avg_body * 0.4
            and is_bullish(i)
            and body(i) > avg_body * 1.5
            and c[i] > (o[i - 2] + c[i - 2]) / 2
        ):
            patterns_detected.append(
                {
                    "pattern": "早晨之星 (Morning Star)",
                    "type": "bullish_reversal",
                    "day_offset": -2,
                    "strength": "强",
                    "desc": "三根K线底部反转形态",
                }
            )

        # Evening Star (黄昏之星) — top reversal
        if (
            is_bullish(i - 2)
            and body(i - 2) > avg_body * 1.5
            and body(i - 1) < avg_body * 0.4
            and is_bearish(i)
            and body(i) > avg_body * 1.5
            and c[i] < (o[i - 2] + c[i - 2]) / 2
        ):
            patterns_detected.append(
                {
                    "pattern": "黄昏之星 (Evening Star)",
                    "type": "bearish_reversal",
                    "day_offset": -2,
                    "strength": "强",
                    "desc": "三根K线顶部反转形态",
                }
            )

        # Engulfing (吞没形态)
        if is_bullish(i) and is_bearish(i - 1) and o[i] < c[i - 1] and c[i] > o[i - 1]:
            patterns_detected.append(
                {
                    "pattern": "看涨吞没 (Bullish Engulfing)",
                    "type": "bullish_reversal",
                    "day_offset": -1,
                    "strength": "强",
                    "desc": "阳线完全覆盖前一阴线",
                }
            )
        elif (
            is_bearish(i) and is_bullish(i - 1) and o[i] > c[i - 1] and c[i] < o[i - 1]
        ):
            patterns_detected.append(
                {
                    "pattern": "看跌吞没 (Bearish Engulfing)",
                    "type": "bearish_reversal",
                    "day_offset": -1,
                    "strength": "强",
                    "desc": "阴线完全覆盖前一阳线",
                }
            )

    # --- Chart patterns over the window ---
    # Double bottom detection (简化版: 两个相近低点 + 中间高点)
    recent_lows_idx = sorted(range(n), key=lambda i: l[i])[:5]
    if len(recent_lows_idx) >= 2:
        lo1, lo2 = sorted(recent_lows_idx[:2])
        if lo2 - lo1 >= 5 and abs(l[lo1] - l[lo2]) / max(l[lo1], l[lo2]) < 0.03:
            mid_high = max(h[lo1 : lo2 + 1])
            if mid_high > l[lo1] * 1.03:
                patterns_detected.append(
                    {
                        "pattern": "双底 (Double Bottom)",
                        "type": "bullish_reversal",
                        "day_offset": -(n - 1 - lo2),
                        "strength": "强",
                        "desc": "两个相近低点，W型底部形态",
                    }
                )

    # Upward breakout: closes above 20d high (excluding last day itself)
    if n >= 21:
        high_20d = max(h[n - 21 : n - 1])
        if c[-1] > high_20d and has_breakout_volume():
            patterns_detected.append(
                {
                    "pattern": "放量突破20日高点",
                    "type": "bullish_breakout",
                    "day_offset": 0,
                    "strength": "强",
                    "desc": "收盘突破近20日最高，量能配合",
                }
            )

    # Price in consolidation box (box oscillation)
    if n >= 10:
        recent_high = max(h[n - 10 :])
        recent_low = min(l[n - 10 :])
        box_range_pct = (
            (recent_high - recent_low) / recent_low * 100 if recent_low > 0 else 0
        )
        if box_range_pct < 8:
            patterns_detected.append(
                {
                    "pattern": "箱体震荡",
                    "type": "consolidation",
                    "day_offset": 0,
                    "strength": "中",
                    "desc": f"近10日波幅 {box_range_pct:.1f}%，价格在区间内震荡",
                }
            )

    # Deduplicate by pattern name, keep most recent
    seen: set[Any] = set()
    unique_patterns: list[dict[str, Any]] = []
    for p in reversed(patterns_detected):
        if p["pattern"] not in seen:
            seen.add(p["pattern"])
            unique_patterns.append(p)
    unique_patterns = list(reversed(unique_patterns))

    return {
        "code": stock_code,
        "source": source,
        "period_days": len(df),
        "current_price": round(float(c[-1]), 2),
        "patterns_count": len(unique_patterns),
        "patterns": unique_patterns,
        "summary": (
            "未发现明显形态"
            if not unique_patterns
            else "、".join(p["pattern"] for p in unique_patterns)
        ),
    }


analyze_pattern_tool = ToolDefinition(
    name="analyze_pattern",
    description="Detect candlestick and chart patterns in recent price history. "
    "Identifies: Doji, Hammer, Shooting Star, Morning/Evening Star, Engulfing, "
    "Double Bottom, upward breakout, box oscillation, and more. "
    "Returns pattern list with type (bullish/bearish/reversal) and strength.",
    parameters=[
        ToolParameter(
            name="stock_code",
            type="string",
            description="Stock code, e.g., '600519'",
        ),
        ToolParameter(
            name="days",
            type="integer",
            description="Number of recent trading days to scan (default: 60)",
            required=False,
            default=60,
        ),
    ],
    handler=_handle_analyze_pattern,
    category="analysis",
)


ALL_ANALYSIS_TOOLS = [
    analyze_trend_tool,
    calculate_ma_tool,
    get_volume_analysis_tool,
    analyze_pattern_tool,
]
