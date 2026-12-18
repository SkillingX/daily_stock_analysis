# -*- coding: utf-8 -*-
"""
===================================
TickFlowFetcher - market review only
===================================

Issue #632 only requires TickFlow for A-share market review stability.
This fetcher intentionally implements a narrow P0 surface:

1. Main A-share indices quotes
2. A-share market breadth statistics

It does not participate in the general daily-data or per-stock realtime
pipelines and should only be called explicitly by DataFetcherManager.
"""

import logging
import math
from threading import RLock
from time import monotonic
from typing import Any, Dict, List, Optional

import pandas as pd

from .base import (
    BaseFetcher,
    DataFetchError,
    is_bse_code,
    is_kc_cy_stock,
    is_st_stock,
    normalize_stock_code,
)

from datetime import datetime
from zoneinfo import ZoneInfo


# TickFlow Quote.timestamp 是 instrument 市场时区的 epoch 毫秒数（SDK 0.1.25）。
_CN_QUOTE_TZ = ZoneInfo("Asia/Shanghai")


logger = logging.getLogger(__name__)

_CN_MAIN_INDEX_QUOTES = (
    ("000001.SH", "000001", "上证指数"),
    ("399001.SZ", "399001", "深证成指"),
    ("399006.SZ", "399006", "创业板指"),
    ("000688.SH", "000688", "科创50"),
    ("000016.SH", "000016", "上证50"),
    ("000300.SH", "000300", "沪深300"),
)
_MAX_SYMBOLS_PER_QUOTE_REQUEST = 5
_UNIVERSE_PERMISSION_NEGATIVE_CACHE_TTL_SECONDS = 900


def _quote_observation(quote: dict) -> tuple[Optional[str], Optional[str], Optional[datetime]]:
    """从 quote 的 epoch 毫秒时间戳派生 (ISO 本地时点, 本地日期, aware 时刻)。

    畸形不算已知；aware 时刻供字段组盘段一致性判定使用（issue #177）。
    """
    raw = quote.get("timestamp")
    if isinstance(raw, bool):
        return None, None, None
    try:
        milliseconds = float(raw)
    except (TypeError, ValueError):
        return None, None, None
    if not math.isfinite(milliseconds) or milliseconds <= 0:
        return None, None, None
    try:
        moment = datetime.fromtimestamp(milliseconds / 1000, tz=_CN_QUOTE_TZ)
    except (OverflowError, OSError, ValueError):
        return None, None, None
    return moment.isoformat(), moment.date().isoformat(), moment


class TickFlowFetcher(BaseFetcher):
    """TickFlow-backed market review helper."""

    name = "TickFlowFetcher"
    priority = 99

    def __init__(self, api_key: Optional[str], timeout: float = 30.0):
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        self._client = None
        self._client_lock = RLock()
        self._universe_query_supported: Optional[bool] = None
        self._universe_query_checked_at: Optional[float] = None

    def close(self) -> None:
        """Close the underlying TickFlow client if it was created."""
        with self._client_lock:
            client = self._client
            self._client = None
            self._universe_query_supported = None
            self._universe_query_checked_at = None
        if client is not None:
            try:
                client.close()
            except Exception as exc:
                logger.debug("[TickFlowFetcher] 关闭客户端失败: %s", exc)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            # Best-effort cleanup during interpreter shutdown.
            pass

    def _build_client(self):
        from tickflow import TickFlow

        return TickFlow(api_key=self.api_key, timeout=self.timeout)

    def _get_client(self):
        if not self.api_key:
            return None
        if self._client is not None:
            return self._client

        with self._client_lock:
            if self._client is None:
                self._client = self._build_client()
            return self._client

    def _fetch_raw_data(
        self, stock_code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        raise DataFetchError("TickFlowFetcher P0 only supports market review endpoints")

    def _normalize_data(self, df: pd.DataFrame, stock_code: str) -> pd.DataFrame:
        raise DataFetchError("TickFlowFetcher P0 only supports market review endpoints")

    @staticmethod
    def _safe_float(value: Any) -> Optional[float]:
        if value in (None, "", "-"):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _ratio_to_percent(cls, value: Any) -> Optional[float]:
        ratio = cls._safe_float(value)
        if ratio is None:
            return None
        return ratio * 100.0

    @staticmethod
    def _extract_name(quote: Any) -> str:
        ext = quote.get("ext") or {}
        name = ext.get("name") or quote.get("name") or ""
        return str(name).strip()

    @staticmethod
    def _is_universe_permission_error(exc: Exception) -> bool:
        status_code = getattr(exc, "status_code", None)
        code = str(getattr(exc, "code", "") or "").upper()
        message = (f"{getattr(exc, 'message', '')} {exc}").strip().lower()

        if status_code == 403:
            return True
        if code in {"PERMISSION_DENIED", "FORBIDDEN"}:
            return True
        return any(
            keyword in message
            for keyword in (
                "标的池查询",
                "universe",
                "permission",
                "forbidden",
            )
        )

    @staticmethod
    def _is_cn_equity_symbol(symbol: str) -> bool:
        normalized = normalize_stock_code(symbol)
        upper_symbol = (symbol or "").strip().upper()
        return (
            normalized.isdigit()
            and len(normalized) == 6
            and upper_symbol.endswith((".SH", ".SZ", ".BJ"))
        )

    @staticmethod
    def _round_limit_price(prev_close: float, ratio: float) -> float:
        return math.floor(prev_close * (1 + ratio) * 100 + 0.5) / 100.0

    @classmethod
    def _get_limit_ratio(cls, pure_code: str, name: str) -> float:
        if is_bse_code(pure_code):
            return 0.30
        if is_kc_cy_stock(pure_code):
            return 0.20
        if is_st_stock(name):
            return 0.05
        return 0.10

    def get_main_indices(self, region: str = "cn") -> Optional[List[Dict[str, Any]]]:
        """Fetch main A-share indices via TickFlow quotes."""
        if region != "cn":
            return None

        client = self._get_client()
        if client is None:
            return None

        symbols = [symbol for symbol, _, _ in _CN_MAIN_INDEX_QUOTES]
        quotes: List[Any] = []
        for offset in range(0, len(symbols), _MAX_SYMBOLS_PER_QUOTE_REQUEST):
            batch_symbols = symbols[offset : offset + _MAX_SYMBOLS_PER_QUOTE_REQUEST]
            batch_quotes = client.quotes.get(symbols=batch_symbols)
            if batch_quotes:
                quotes.extend(batch_quotes)
        if not quotes:
            logger.warning("[TickFlowFetcher] 指数行情为空")
            return None

        quotes_by_symbol = {
            str(item.get("symbol", "")).upper(): item for item in quotes if item
        }
        results: List[Dict[str, Any]] = []

        for symbol, code, name in _CN_MAIN_INDEX_QUOTES:
            quote = quotes_by_symbol.get(symbol)
            if not quote:
                continue

            ext = quote.get("ext") or {}
            # issue #177：每条指数行情保留自己的观测证据；涨跌幅保留可信
            # 值或明确缺失，缺失不得折算为真实平盘 0.0。
            observed_at, observed_trade_date, _moment = _quote_observation(quote)
            # issue #177 复审：last_price 缺失保持缺失（不产 0.0 占位），
            # 涨跌幅不受缺价影响；有价有昨收才推导涨跌点数。
            current = self._safe_float(quote.get("last_price"))
            prev_close = self._safe_float(quote.get("prev_close"))
            change = self._safe_float(ext.get("change_amount"))
            if change is None:
                if current is not None and prev_close is not None:
                    change = current - prev_close
                else:
                    # issue #177 复审：无前收不得把整笔点位当涨跌点数；
                    # 优先用已返回的真实涨跌点，否则保持未知。
                    change = None
            amplitude = self._ratio_to_percent(ext.get("amplitude"))
            if amplitude is None and prev_close is not None and prev_close > 0:
                high = self._safe_float(quote.get("high")) or 0.0
                low = self._safe_float(quote.get("low")) or 0.0
                amplitude = (high - low) / prev_close * 100

            results.append(
                {
                    "code": code,
                    "name": name,
                    "current": current,
                    "change": change,
                    "change_pct": self._ratio_to_percent(ext.get("change_pct")),
                    "open": self._safe_float(quote.get("open")) or 0.0,
                    "high": self._safe_float(quote.get("high")) or 0.0,
                    "low": self._safe_float(quote.get("low")) or 0.0,
                    "prev_close": prev_close,
                    "volume": self._safe_float(quote.get("volume")) or 0.0,
                    "amount": self._safe_float(quote.get("amount")) or 0.0,
                    "amplitude": amplitude or 0.0,
                    "observed_at": observed_at,
                    "observed_trade_date": observed_trade_date,
                    "source": "tickflow_index_quotes",
                }
            )

        if len(results) != len(_CN_MAIN_INDEX_QUOTES):
            logger.warning(
                "[TickFlowFetcher] 指数行情不完整: %s/%s",
                len(results),
                len(_CN_MAIN_INDEX_QUOTES),
            )
            return None

        return results or None

    def get_market_stats(self) -> Optional[Dict[str, Any]]:
        """Calculate A-share market breadth from TickFlow universe quotes."""
        client = self._get_client()
        if client is None:
            return None

        now = monotonic()
        if self._universe_query_supported is False:
            checked_at = self._universe_query_checked_at or 0.0
            if now - checked_at < _UNIVERSE_PERMISSION_NEGATIVE_CACHE_TTL_SECONDS:
                return None
            self._universe_query_supported = None
            self._universe_query_checked_at = None

        try:
            quotes = client.quotes.get(universes=["CN_Equity_A"])
            self._universe_query_supported = True
            self._universe_query_checked_at = now
        except Exception as exc:
            if self._is_universe_permission_error(exc):
                self._universe_query_supported = False
                self._universe_query_checked_at = now
                logger.info(
                    "[TickFlowFetcher] 当前套餐不支持标的池查询，市场统计回退到现有数据源"
                )
                return None
            raise
        if not quotes:
            logger.warning("[TickFlowFetcher] 市场统计行情为空")
            return None

        stats = {
            "up_count": 0,
            "down_count": 0,
            "flat_count": 0,
            "limit_up_count": 0,
            "limit_down_count": 0,
            "total_amount": 0.0,
        }
        valid_rows = 0
        observed_trade_date: Optional[str] = None
        observed_at: Optional[str] = None
        observation_conflict = False
        # issue #177：价格组与金额组各自收集贡献行时间证据
        # (时点原文, 已验证交易日)，组时钟在包尾统一发布。
        price_group_clocks: List[tuple[Optional[str], Optional[str]]] = []
        amount_group_clocks: List[tuple[Optional[str], Optional[str]]] = []

        def _observe_contribution(
            quote: dict, *, amount_row: bool, price_row: bool
        ) -> None:
            # 观察只取自贡献成交额或进入统计的行情行；畸形值保持未知，
            # 贡献行之间日期冲突时不发布任何一侧（不冒充已核实精度）。
            # 每个贡献行的时间证据同时归入其字段组（issue #177）。
            nonlocal observed_at, observed_trade_date, observation_conflict
            new_at, new_date, _moment = _quote_observation(quote)
            row_clock = (new_at, new_date)
            if amount_row:
                amount_group_clocks.append(row_clock)
            if price_row:
                price_group_clocks.append(row_clock)
            if observation_conflict:
                return
            if new_at is None and new_date is None:
                return
            if observed_at is None and observed_trade_date is None:
                observed_at, observed_trade_date = new_at, new_date
                return
            if new_date is not None and observed_trade_date is not None and new_date != observed_trade_date:
                observed_at = None
                observed_trade_date = None
                observation_conflict = True

        for quote in quotes:
            if not quote:
                continue

            symbol = str(quote.get("symbol") or "").strip().upper()
            if not self._is_cn_equity_symbol(symbol):
                continue

            amount = self._safe_float(quote.get("amount"))
            amount_qualified = (
                amount is not None and math.isfinite(amount) and amount > 0
            )
            if amount_qualified:
                stats["total_amount"] += amount / 1e8

            pure_code = normalize_stock_code(symbol)
            last_price = self._safe_float(quote.get("last_price"))
            prev_close = self._safe_float(quote.get("prev_close"))

            # 真实零成交（停牌）行不计入涨跌家数（既有护栏）；金额未知或
            # 非法（负/非有限）不否定价格行，仍计数。每个实际贡献行（金额
            # 被接受或进入家数统计）只记录一次时间观测（issue #171 复审）。
            row_counts = (
                last_price is not None
                and math.isfinite(last_price)
                and last_price > 0
                and prev_close is not None
                and math.isfinite(prev_close)
                and prev_close > 0
                and not (amount is not None and amount == 0)
            )
            if amount_qualified or row_counts:
                _observe_contribution(quote, amount_row=amount_qualified, price_row=row_counts)

            if not row_counts:
                continue
            if last_price is None or prev_close is None:  # row_counts 已保证；显式收窄类型
                continue

            name = self._extract_name(quote)
            if not name:
                logger.debug("[TickFlowFetcher] 缺少股票名称，按非 ST 处理: %s", symbol)

            ratio = self._get_limit_ratio(pure_code, name)
            limit_up = self._round_limit_price(prev_close, ratio)
            limit_down = math.floor(prev_close * (1 - ratio) * 100 + 0.5) / 100.0
            limit_up_tolerance = round(abs(prev_close * (1 + ratio) - limit_up), 10)
            limit_down_tolerance = round(abs(prev_close * (1 - ratio) - limit_down), 10)

            valid_rows += 1

            if abs(last_price - limit_up) <= limit_up_tolerance:
                stats["limit_up_count"] += 1
            if abs(last_price - limit_down) <= limit_down_tolerance:
                stats["limit_down_count"] += 1

            if last_price > prev_close:
                stats["up_count"] += 1
            elif last_price < prev_close:
                stats["down_count"] += 1
            else:
                stats["flat_count"] += 1

        if valid_rows == 0 and stats["total_amount"] <= 0:
            logger.warning("[TickFlowFetcher] 市场统计未命中有效 A 股行情")
            return None

        # 已知互相矛盾的贡献日不构成单日统计包：混合计数以「未知观测日」
        # 冒充当日宽度。整包放弃，manager 继续尝试下一数据源（issue #171）。
        if observation_conflict:
            logger.warning(
                "[TickFlowFetcher] 市场统计贡献行交易日冲突，放弃该包"
            )
            return None

        priced = valid_rows > 0
        from src.core.market_observation import publish_group_clock

        breadth_clock = publish_group_clock(price_group_clocks)
        amount_clock = publish_group_clock(amount_group_clocks)
        return {
            "up_count": stats["up_count"] if priced else None,
            "down_count": stats["down_count"] if priced else None,
            "flat_count": stats["flat_count"] if priced else None,
            "limit_up_count": stats["limit_up_count"] if priced else None,
            "limit_down_count": stats["limit_down_count"] if priced else None,
            "total_amount": stats["total_amount"] if stats["total_amount"] > 0 else None,
            "observed_trade_date": observed_trade_date,
            "observed_at": observed_at,
            "breadth_observed_at": breadth_clock.latest_at,
            "breadth_first_observed_at": breadth_clock.earliest_at,
            "breadth_observed_trade_date": breadth_clock.trade_date,
            "amount_observed_at": amount_clock.latest_at,
            "amount_first_observed_at": amount_clock.earliest_at,
            "amount_observed_trade_date": amount_clock.trade_date,
            "source": "tickflow_universe_quotes",
        }
