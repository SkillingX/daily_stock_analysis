# -*- coding: utf-8 -*-
"""
===================================
数据源基类与管理器
===================================

设计模式：策略模式 (Strategy Pattern)
- BaseFetcher: 抽象基类，定义统一接口
- DataFetcherManager: 策略管理器，实现自动切换

防封禁策略：
1. 每个 Fetcher 内置流控逻辑
2. 失败自动切换到下一个数据源
3. 指数退避重试机制
"""

import logging
import json
import os
import random
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import copy_context
from threading import BoundedSemaphore, RLock, Thread
from abc import ABC, abstractmethod
from dataclasses import replace
from datetime import date as _date_cls, datetime, timezone
from typing import TYPE_CHECKING, Literal, Callable, Optional, List, Tuple, Dict, Any, cast

import pandas as pd
import numpy as np
from icontract import require, ensure
from src.data.stock_index_loader import get_index_stock_name
from src.data.stock_mapping import STOCK_NAME_MAP, is_meaningful_stock_name
from src.core.research_run import current_research, ResearchStopped

if TYPE_CHECKING:
    from data_provider.ifind_fundamental_adapter import ProductSegments
from src.services.run_diagnostics import (
    record_provider_run,
    record_provider_run_started,
)
from .fundamental_adapter import AkshareFundamentalAdapter
from .ifind_fundamental_adapter import IfindFetcher, IfindSource
from .tushare_ifind_fundamental_adapter import TushareIfindFundamentalAdapter
from .yfinance_fundamental_adapter import YfinanceFundamentalAdapter
from .mx_data_adapter import MXSource, _cn_period_to_yyyymmdd
from .realtime_types import (
    CircuitBreaker,
    sanitize_non_finite_quote_scalars,
    strip_rejected_volume_ratio,
)

# 配置日志
logger = logging.getLogger(__name__)

# issue #66：一次指数取数链（先行源 + 全部 fallback 候选，含候选内部多次
# HTTP 请求）共享的任务级截止预算（秒）。复用既有 request_deadline 机制落实到
# HTTP 连接/读取；模块常量而非配置项——与既有局部隔离契约一致，超时按候选
# 隔离保留其他有效结果，不新增可配置面。
INDEX_FETCH_BUDGET_SECONDS = 30.0


# === 标准化列名定义 ===
STANDARD_COLUMNS = [
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "pct_chg",
]


def resolve_daily_end_bound(
    end_date: str, stock_code: str
) -> str:
    """把闭区间日线 ``end_date`` 夹到最近已完成交易日的日历日（issue #168）。

    日线窗口以 ``end_date`` 为闭区间日历日，但请求"今天"时不得泄漏当日未
    完成 bar。最近已完成交易日经严格的 ``recent_completed_trading_sessions``
    在市场本地时区解析（收盘前上一交易日、收盘后当日、休市日回落），与宿主
    机时区无关；历史 ``end_date``（早于已完成交易日）不受影响。严格日历不可
    用或超范围时无法验证今日 session 是否已完成，保守把上限压到市场本地昨日
    自然日——宁可少当日 bar，也不接受当日未完成 bar。

    Args:
        end_date: 闭区间结束日历日（YYYY-MM-DD）
        stock_code: 股票代码（用于推断市场，无法识别时按 A 股处理）

    Returns:
        YYYY-MM-DD 的窗口上限日历日；``end_date`` 无法解析时原样返回。
    """
    try:
        end_day = datetime.strptime(str(end_date)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return end_date

    from src.core.trading_calendar import (
        get_market_for_stock,
        get_market_now,
        recent_completed_trading_sessions,
    )

    market = get_market_for_stock(stock_code) or "cn"
    sessions = recent_completed_trading_sessions(market, 1)
    if sessions is not None:
        completed = sessions[0]
    else:
        from datetime import timedelta

        completed = get_market_now(market).date() - timedelta(days=1)
    return min(end_day, completed).strftime("%Y-%m-%d")


def unwrap_exception(exc: Exception) -> Exception:
    """
    Follow chained exceptions and return the deepest non-cyclic cause.
    """
    current: BaseException = exc
    visited = set()

    while current is not None and id(current) not in visited:
        visited.add(id(current))
        next_exc = current.__cause__ or current.__context__
        if next_exc is None:
            break
        current = next_exc

    if isinstance(current, Exception):
        return current
    return cast(Exception, current)


def summarize_exception(exc: Exception) -> Tuple[str, str]:
    """
    Build a stable summary for logs while preserving the application-layer message.
    """
    root = unwrap_exception(exc)
    error_type = type(root).__name__
    message = str(exc).strip() or str(root).strip() or error_type
    return error_type, " ".join(message.split())


def _capital_block_status(flow_status: Any) -> str:
    """把资金流源块状态映射为基本面块顶层状态（issue #174 复审）。

    ``ok`` → ok；``failed``/``not_supported``/``error`` → failed（全部窗口
    失败且无事实不得伪装 partial）；其余（含显式 ``partial``）→ partial。
    """
    if flow_status == "ok":
        return "ok"
    if flow_status in ("failed", "not_supported", "error"):
        return "failed"
    return "partial"


def stock_identity_mismatch(raw: str) -> bool:
    """在去掉交易所前排除会被误认成沪深个股的指数或冲突代码。"""
    from .ifind_daily_adapter import qualified_daily_identity

    normalized = normalize_stock_code(raw)
    return (normalized != raw and qualified_daily_identity(normalized) is not None
            and qualified_daily_identity(raw) is None)


@require(
    lambda stock_code: isinstance(stock_code, str) and len(stock_code.strip()) > 0,
    "stock_code must be a non-empty string",
)
@ensure(
    lambda result: isinstance(result, str) and len(result) > 0,
    "normalized code must be a non-empty string",
)
def normalize_stock_code(stock_code: str) -> str:
    """
    Normalize stock code by stripping exchange prefixes/suffixes.

    Accepted formats and their normalized results:
    - '600519'      -> '600519'   (already clean)
    - 'SH600519'    -> '600519'   (strip SH prefix)
    - 'SH.600519'   -> '600519'   (strip SH. prefix)
    - 'SZ000001'    -> '000001'   (strip SZ prefix)
    - 'SZ.000001'   -> '000001'   (strip SZ. prefix)
    - 'BJ920748'    -> '920748'   (strip BJ prefix, BSE)
    - 'BJ.920748'   -> '920748'   (strip BJ. prefix, BSE)
    - 'sh600519'    -> '600519'   (case-insensitive)
    - '600519.SH'   -> '600519'   (strip .SH suffix)
    - '000001.SZ'   -> '000001'   (strip .SZ suffix)
    - '920748.BJ'   -> '920748'   (strip .BJ suffix, BSE)
    - 'HK00700'     -> 'HK00700'  (keep HK prefix for HK stocks)
    - '1810.HK'     -> 'HK01810'  (normalize HK suffix to canonical prefix form)
    - 'AAPL'        -> 'AAPL'     (keep US stock ticker as-is)

    This function is applied at the DataProviderManager layer so that
    all individual fetchers receive a clean 6-digit code (for A-shares/ETFs).
    """
    code = stock_code.strip()
    upper = code.upper()

    # Normalize HK prefix to a canonical 5-digit form (e.g. hk1810 -> HK01810)
    if upper.startswith("HK") and not upper.startswith("HK."):
        candidate = upper[2:]
        if candidate.isdigit() and 1 <= len(candidate) <= 5:
            return f"HK{candidate.zfill(5)}"

    # Strip SH/SZ prefix (e.g. SH600519 -> 600519)
    if (
        upper.startswith(("SH", "SZ"))
        and not upper.startswith("SH.")
        and not upper.startswith("SZ.")
    ):
        candidate = code[2:]
        # Only strip if the remainder looks like a valid numeric code
        if candidate.isdigit() and len(candidate) in (5, 6):
            return candidate

    # Strip dotted SH/SZ prefix (e.g. SH.600519 -> 600519)
    if upper.startswith(("SH.", "SZ.")):
        candidate = code[3:]
        if candidate.isdigit() and len(candidate) in (5, 6):
            return candidate

    # Strip BJ prefix (e.g. BJ920748 -> 920748)
    if upper.startswith("BJ") and not upper.startswith("BJ."):
        candidate = code[2:]
        if candidate.isdigit() and len(candidate) == 6:
            return candidate

    # Strip dotted BJ prefix (e.g. BJ.920748 -> 920748)
    if upper.startswith("BJ."):
        candidate = code[3:]
        if candidate.isdigit() and len(candidate) == 6:
            return candidate

    # Strip .SH/.SZ/.BJ suffix (e.g. 600519.SH -> 600519, 920748.BJ -> 920748)
    if "." in code:
        base, suffix = code.rsplit(".", 1)
        if suffix.upper() == "HK" and base.isdigit() and 1 <= len(base) <= 5:
            return f"HK{base.zfill(5)}"
        if base.upper() in ("SH", "SS", "SZ", "BJ") and suffix.isdigit():
            return suffix
        if suffix.upper() in ("SH", "SZ", "SS", "BJ") and base.isdigit():
            return base

    return code


ETF_PREFIXES = ("51", "52", "56", "58", "15", "16", "18")


def _is_us_market(code: str) -> bool:
    """判断是否为美股/美股指数代码（不含中文前后缀）。"""
    from .us_index_mapping import is_us_stock_code, is_us_index_code

    normalized = (code or "").strip().upper()
    return is_us_index_code(normalized) or is_us_stock_code(normalized)


def _is_hk_market(code: str) -> bool:
    """
    判定是否为港股代码。

    支持 `HK00700` 及纯 5 位数字形式（A 股 ETF/股票常见为 6 位）。
    """
    normalized = (code or "").strip().upper()
    if normalized.endswith(".HK"):
        base = normalized[:-3]
        return base.isdigit() and 1 <= len(base) <= 5
    if normalized.startswith("HK"):
        digits = normalized[2:]
        return digits.isdigit() and 1 <= len(digits) <= 5
    if normalized.isdigit() and len(normalized) == 5:
        return True
    return False


def _is_etf_code(code: str) -> bool:
    """判定 A 股 ETF 基金代码（保守规则）。"""
    normalized = normalize_stock_code(code)
    return (
        normalized.isdigit()
        and len(normalized) == 6
        and normalized.startswith(ETF_PREFIXES)
    )


def _market_tag(code: str) -> str:
    """返回市场标签: cn/us/hk."""
    if _is_us_market(code):
        return "us"
    if _is_hk_market(code):
        return "hk"
    return "cn"


@require(lambda code: isinstance(code, str), "code must be a string")
@ensure(lambda result: isinstance(result, bool), "result must be a boolean")
def is_bse_code(code: str) -> bool:
    """
    Check if the code is a Beijing Stock Exchange (BSE) A-share code.

    BSE rules (2026):
    - New format (2024+): 92xxxx main trading codes
    - Historical ranges: 43xxxx, 83xxxx, 87xxxx, 88xxxx
    - Special instruments: 81xxxx convertible bonds, 82xxxx preferred shares
    - Subscription codes: 889xxx
    Note: 900xxx are Shanghai B-shares and must return False.
    """
    c = (code or "").strip().split(".")[0]
    if len(c) != 6 or not c.isdigit():
        return False

    if c.startswith("900"):
        return False

    return c.startswith(("92", "43", "81", "82", "83", "87", "88"))


@require(lambda name: isinstance(name, str), "name must be a string")
@ensure(lambda result: isinstance(result, bool), "result must be a boolean")
def is_st_stock(name: str) -> bool:
    """
    Check if the stock is an ST or *ST stock based on its name.

    ST stocks have special trading rules and typically a ±5% limit.
    """
    n = (name or "").upper()
    return "ST" in n


@require(lambda code: isinstance(code, str), "code must be a string")
@ensure(lambda result: isinstance(result, bool), "result must be a boolean")
def is_kc_cy_stock(code: str) -> bool:
    """
    Check if the stock is a STAR Market (科创板) or ChiNext (创业板) stock based on its code.

    - STAR Market: Codes starting with 688, and 689 for STAR Market CDRs
    - ChiNext: Codes starting with 30 (300, 301)
    Both have a ±20% limit.
    """
    c = (code or "").strip().split(".")[0]
    return c.startswith(("688", "689", "30"))


def canonical_stock_code(code: str) -> str:
    """
    Return the canonical (uppercase) form of a stock code.

    This is a display/storage layer concern, distinct from normalize_stock_code
    which strips exchange prefixes. Apply at system input boundaries to ensure
    consistent case across BOT, WEB UI, API, and CLI paths (Issue #355).

    Examples:
        'aapl'    -> 'AAPL'
        'AAPL'    -> 'AAPL'
        '600519'  -> '600519'  (digits are unchanged)
        'hk00700' -> 'HK00700'
    """
    return (code or "").strip().upper()


class DataFetchError(Exception):
    """数据获取异常基类"""

    pass


class RateLimitError(DataFetchError):
    """API 速率限制异常"""

    pass


class DataSourceUnavailableError(DataFetchError):
    """数据源不可用异常"""

    pass


class BaseFetcher(ABC):
    """
    数据源抽象基类

    职责：
    1. 定义统一的数据获取接口
    2. 提供数据标准化方法
    3. 实现通用的技术指标计算

    子类实现：
    - _fetch_raw_data(): 从具体数据源获取原始数据
    - _normalize_data(): 将原始数据转换为标准格式
    """

    name: str = "BaseFetcher"
    priority: int = 99  # 优先级数字越小越优先
    allow_empty_daily_data: bool = False

    @abstractmethod
    def _fetch_raw_data(
        self, stock_code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        """
        从数据源获取原始数据（子类必须实现）

        Args:
            stock_code: 股票代码，如 '600519', '000001'
            start_date: 开始日期，格式 'YYYY-MM-DD'
            end_date: 结束日期，格式 'YYYY-MM-DD'

        Returns:
            原始数据 DataFrame（列名因数据源而异）
        """
        pass

    @abstractmethod
    def _normalize_data(self, df: pd.DataFrame, stock_code: str) -> pd.DataFrame:
        """
        标准化数据列名（子类必须实现）

        将不同数据源的列名统一为：
        ['date', 'open', 'high', 'low', 'close', 'volume', 'amount', 'pct_chg']
        """
        pass

    def get_main_indices(self, region: str = "cn") -> Optional[List[Dict[str, Any]]]:
        """
        获取主要指数实时行情

        Args:
            region: 市场区域，cn=A股 us=美股

        Returns:
            List[Dict]: 指数列表，每个元素为字典，包含:
                - code: 指数代码
                - name: 指数名称
                - current: 当前点位
                - change: 涨跌点数
                - change_pct: 涨跌幅(%)
                - volume: 成交量
                - amount: 成交额
        """
        return None

    def get_market_stats(self) -> Optional[Dict[str, Any]]:
        """
        获取市场涨跌统计

        Returns:
            Dict: 包含:
                - up_count: 上涨家数
                - down_count: 下跌家数
                - flat_count: 平盘家数
                - limit_up_count: 涨停家数
                - limit_down_count: 跌停家数
                - total_amount: 两市成交额
        """
        return None

    def get_sector_rankings(
        self, n: int = 5
    ) -> Optional[Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]:
        """
        获取板块涨跌榜

        Args:
            n: 返回前n个

        Returns:
            Tuple: (领涨板块列表, 领跌板块列表)
        """
        return None

    def get_concept_rankings(
        self, n: int = 5
    ) -> Optional[Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]:
        """
        获取概念/题材涨跌榜。

        Returns:
            Tuple: (领涨概念列表, 领跌概念列表)
        """
        return None

    def get_hot_stocks(self, n: int = 10) -> Optional[List[Dict[str, Any]]]:
        """
        获取市场人气股榜。

        Returns:
            List[Dict]: 人气股列表
        """
        return None

    def get_limit_up_pool(
        self,
        date: Optional[str] = None,
        n: int = 20,
    ) -> Optional[List[Dict[str, Any]]]:
        """
        获取涨停池/连板梯队。

        Args:
            date: YYYYMMDD，默认由具体数据源决定
            n: 返回条数
        """
        return None

    def get_daily_data(
        self,
        stock_code: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        days: int = 30,
    ) -> pd.DataFrame:
        """
        获取日线数据（统一入口）

        流程：
        1. 计算日期范围
        2. 调用子类获取原始数据
        3. 标准化列名
        4. 计算技术指标

        Args:
            stock_code: 股票代码
            start_date: 开始日期（可选）
            end_date: 结束日期（可选，默认今天）
            days: 获取天数（当 start_date 未指定时使用）

        Returns:
            标准化的 DataFrame，包含技术指标
        """
        # 计算日期范围
        if end_date is None:
            end_date = datetime.now().strftime("%Y-%m-%d")

        if start_date is None:
            # 默认获取最近 30 个交易日（按日历日估算，多取一些）
            from datetime import timedelta

            start_dt = datetime.strptime(end_date, "%Y-%m-%d") - timedelta(
                days=days * 2
            )
            start_date = start_dt.strftime("%Y-%m-%d")

        request_start = time.time()
        logger.info(
            f"[{self.name}] 开始获取 {stock_code} 日线数据: 范围={start_date} ~ {end_date}"
        )

        try:
            # Step 1: 获取原始数据
            raw_df = self._fetch_raw_data(stock_code, start_date, end_date)

            if raw_df is None:
                raise DataFetchError(f"[{self.name}] 未获取到 {stock_code} 的数据")
            if raw_df.empty:
                elapsed = time.time() - request_start
                logger.info(
                    f"[{self.name}] {stock_code} 返回空日线结果: 范围={start_date} ~ {end_date}, "
                    f"elapsed={elapsed:.2f}s"
                )
                if self.allow_empty_daily_data:
                    return pd.DataFrame(columns=STANDARD_COLUMNS)
                raise DataFetchError(f"[{self.name}] 未获取到 {stock_code} 的数据")

            # Step 2: 标准化列名
            df = self._normalize_data(raw_df, stock_code)

            # Step 3: 数据清洗
            df = self._clean_data(df)

            # Step 4: 计算技术指标
            df = self._calculate_indicators(df)

            elapsed = time.time() - request_start
            logger.info(
                f"[{self.name}] {stock_code} 获取成功: 范围={start_date} ~ {end_date}, "
                f"rows={len(df)}, elapsed={elapsed:.2f}s"
            )
            return df

        except ResearchStopped:
            # Cancellation / report-budget stop is a run signal, not a source
            # failure (issue #58): wrap neither the type nor the cause, so the
            # manager keeps recognising the stop and failure counters, circuit
            # breaking and fallback stay clean.
            raise
        except Exception as e:
            elapsed = time.time() - request_start
            error_type, error_reason = summarize_exception(e)
            logger.error(
                f"[{self.name}] {stock_code} 获取失败: 范围={start_date} ~ {end_date}, "
                f"error_type={error_type}, elapsed={elapsed:.2f}s, reason={error_reason}"
            )
            raise DataFetchError(f"[{self.name}] {stock_code}: {error_reason}") from e

    def _clean_data(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        数据清洗

        处理：
        1. 确保日期列格式正确
        2. 数值类型转换
        3. 剔除收盘价无效的整根 K 线
        4. 按日期排序
        """
        df = df.copy()

        # 数值列类型转换
        numeric_cols = ["open", "high", "low", "close", "volume", "amount", "pct_chg"]
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        # 收盘价必须有限且为正：None/0/±inf 的 K 线不能进入下游分析（issue #170）。
        # 成交量/成交额非有限或负值置为缺失（NaN）：价格有效的交易日保留，
        # 量维度不可核实不伪造；日期无法解析的行整行单独丢弃，不拖垮兄弟行。
        if "close" in df.columns:
            close = df["close"]
            valid_close = (
                close.notna()
                & ~close.isin([float("inf"), float("-inf")])
                & (close > 0)
            )
            df = df.loc[valid_close]

        for optional_col in ("volume", "amount"):
            if optional_col in df.columns:
                series = df[optional_col]
                usable = (
                    series.notna()
                    & ~series.isin([float("inf"), float("-inf")])
                    & (series >= 0)
                )
                df[optional_col] = series.where(usable)

        if "date" in df.columns:
            parsed_dates = pd.to_datetime(df["date"], errors="coerce")
            if parsed_dates.isna().any():
                df = df.loc[parsed_dates.notna()]
            df["date"] = parsed_dates.loc[df.index]

        # 按日期升序排序
        df = df.sort_values("date", ascending=True).reset_index(drop=True)

        return df

    def _calculate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        计算技术指标

        计算指标：
        - MA5, MA10, MA20: 移动平均线
        - Volume_Ratio: 量比（今日成交量 / 5日平均成交量）
        """
        df = df.copy()

        # 移动平均线
        df["ma5"] = df["close"].rolling(window=5, min_periods=1).mean()
        df["ma10"] = df["close"].rolling(window=10, min_periods=1).mean()
        df["ma20"] = df["close"].rolling(window=20, min_periods=1).mean()

        # 量比：当日成交量 / 前5日均量（shift 1）
        # 注意：此处的 volume_ratio 是“日线成交量 / 前5日均量(shift 1)”的相对倍数，
        # 与部分交易软件口径的“分时量比（同一时刻对比）”不同，含义更接近“放量倍数”。
        # 该具名量比要求 5 个完整的有限先验样本（min_periods=5）：窗口内有
        # 缺失/非有限/负样本时不产出伪测量值；不可计算一律 NaN（issue #170）。
        # MA 仍为部分序列口径（min_periods=1），按既有政策保留。
        prior_avg = df["volume"].rolling(window=5, min_periods=5).mean().shift(1)
        ratio = df["volume"] / prior_avg.where(prior_avg > 0)
        df["volume_ratio"] = ratio.replace([float("inf"), float("-inf")], float("nan"))

        # 保留2位小数
        for col in ["ma5", "ma10", "ma20", "volume_ratio"]:
            if col in df.columns:
                df[col] = df[col].round(2)

        return df

    @staticmethod
    def random_sleep(min_seconds: float = 1.0, max_seconds: float = 3.0) -> None:
        """
        智能随机休眠（Jitter）

        防封禁策略：模拟人类行为的随机延迟
        在请求之间加入不规则的等待时间
        """
        sleep_time = random.uniform(min_seconds, max_seconds)
        logger.debug(f"随机休眠 {sleep_time:.2f} 秒...")
        time.sleep(sleep_time)


# Slow primaries may consume the whole daily stage budget, leaving nothing for
# fallback sources (issue #33). Keep a bounded slice for the next source.
_DAILY_FALLBACK_RESERVE_SECONDS = 8.0
_DAILY_FALLBACK_RESERVE_RATIO = 0.3


@contextmanager
def daily_attempt_budget(reserve_fallback: bool) -> Iterator[None]:
    """Shrink the request deadline for this source so a later one still gets time."""
    from src.patches.eastmoney_patch import request_deadline

    deadline = request_deadline.get()
    if deadline is None or not reserve_fallback:
        yield
        return
    remaining = deadline - time.monotonic()
    reserve = min(_DAILY_FALLBACK_RESERVE_SECONDS, remaining * _DAILY_FALLBACK_RESERVE_RATIO) if remaining > 1 else 0.0
    token = request_deadline.set(min(deadline, time.monotonic() + max(0.0, remaining - reserve)))
    try:
        yield
    finally:
        request_deadline.reset(token)


def _daily_budget_exhausted(deadline: Optional[float]) -> bool:
    return deadline is not None and deadline <= time.monotonic()


def _raise_if_original_control_exhausted(outer_deadline: Optional[float]) -> None:
    """iFinD 日线专用：外层控制预算已尽则在健康记账之前传出，不记源失败。"""
    from src.core.research_run import current_research

    run = current_research.get()
    if run is not None:
        run.check()
    if _daily_budget_exhausted(outer_deadline):
        raise TimeoutError("daily window deadline exhausted")


_CHOICE_GROWTH_INDICATORS = {
    "revenue": "OPERATEREVENEW",
    "net_profit": "PARENTNETPROFITNEW",
    "roe": "ROEWA",
    "gross_margin": "GPMARGIN",
    "revenue_yoy": "YOYOR",
    "net_profit_yoy": "YOYPNI",
}

# issue #71：合格 iFinD 估值覆盖主值后，对应 Choice 估值指标省去出站。
_CHOICE_VALUATION_INDICATORS = {
    "pe_ratio": "PETTM",
    "pb_ratio": "PB",
    "total_mv": "MV",
}


def ifind_deep_research_scope_active(include_sector_flows: bool = False) -> bool:
    """issue #73：获准的 iFinD 主源深研身份——零 Choice 收敛的唯一判定。

    深研编排（``run_dual_track``/深研服务及其研究员、工具线程经 copy_context）
    全程持有 active ``ResearchRun``，且深研路径沿 issue #64 语义传
    ``include_sector_flows=False``；两者同时成立且财务主源为 ifind 才进入收敛。
    基本面/板块/财务专项等独立服务共用 false-scope 入口但无深研 run——保持其
    既有完整聚合（Choice 补充/目标价/公司）与原 false-scope 副作用（无行业榜/
    股东）逐字不变；仅 ``include_sector_flows=False`` 本身不构成深研身份。
    """
    from src.config import get_config
    from src.core.research_run import current_research
    if get_config().financial_primary_source != "ifind" or include_sector_flows:
        return False
    return current_research.get() is not None


def _qualified_ifind_balance(balance_readings: Dict[str, Any], period: Optional[str]) -> Optional[Dict[str, Any]]:
    """同财期、合并报表(调整)、同币种、单位/日期齐备的 iFinD 资产负债才装配。

    资产与负债必须同时合格且币种一致；任一缺失或混币种保持缺口披露，
    不拼半个资产负债结构，也不为装配结果虚构币种标签。
    """
    if not period:
        return None
    from data_provider.cross_source_validator import _CURRENCY_MARKERS, AnchorReading, reading_input_reasons

    readings: list[AnchorReading] = []
    for field in ("assets", "liabilities"):
        reading = balance_readings.get(field)
        if (reading is None or reading.period != period
                or reading.statement_scope != "consolidated" or reading.adjustment != "restated"
                or reading.unit != "currency_base" or reading.currency not in _CURRENCY_MARKERS
                or reading_input_reasons(reading, field)):
            return None
        readings.append(reading)
    assets, liabilities = readings
    if assets.currency != liabilities.currency:
        return None
    disclosed = next((reading.disclosed_at for reading in readings if reading.disclosed_at), None)
    return {"assets": assets.value, "liabilities": liabilities.value, "period": period,
            "disclosed_at": disclosed, "source": "ifind", "currency": assets.currency, "unit": "currency_base",
            "statement_scope": "consolidated", "adjustment": "restated"}


def _qualified_ifind_choice_omissions(readings: Dict[str, Any]) -> tuple[str, ...]:
    """Omit each qualified iFinD growth field from Choice; unqualified fields stay.

    Uses the same qualification gate as snapshot selection, so a field omitted
    here can never later be dropped as unqualified by select_current_financials.

    issue #71 P1：省查决定与选择保证一致——已批准的公布值比率仅在其财期等于
    iFinD 全体合格（annual/YTD）读数的最大财期、且存在严格 protected 字段锚定
    本次 Choice 快照（Choice 无法前移丢弃已省查的 P1）时才省去；无严格锚定时
    保守保留 Choice 查询（更新期 Choice 必须保留其所需比率）。旧期 P1 候选不授
    旧期保护例外。最大财期以同一资格谓词在 iFinD 侧就地取（不调用
    ``select_current_financials``——该入口消费合并后的双侧读数，而省查时 Choice
    读数尚未取得，时序上不可复用）；一致性由迁移测试的 manager/transport
    矩阵锁定。
    """
    from data_provider.cross_source_validator import _eligible_current_financial, p1_single_source_eligible

    omissions = tuple(
        indicator
        for field, indicator in _CHOICE_GROWTH_INDICATORS.items()
        if _eligible_current_financial(readings.get(field), field)
    )
    p1_fields = ("roe", "gross_margin", "revenue_yoy", "net_profit_yoy")
    # 当前财期投票者仅限实际合格读数（严格 OR 已批准 P1）——未合格/未来候选不得投票
    eligible_periods = [reading.period for field, reading in readings.items()
                        if reading is not None and reading.period is not None
                        and (_eligible_current_financial(reading, field)
                             or p1_single_source_eligible(reading, field))]
    overall_period = max(eligible_periods) if eligible_periods else None
    # 严格锚 = 任一严格合格字段（金额/比率均算）——锚存在时 Choice 无法前移丢弃已省查的 P1
    has_strict_anchor = any(
        _eligible_current_financial(readings.get(field), field) for field in _CHOICE_GROWTH_INDICATORS
    )
    if overall_period and has_strict_anchor:
        omissions = omissions + tuple(
            _CHOICE_GROWTH_INDICATORS[field] for field in p1_fields
            if p1_single_source_eligible(readings.get(field), field)
            and readings[field].period == overall_period
        )
    return omissions


def _prior_product_period_candidate(period: str) -> Optional[str]:
    """本期正常无产品明细时的唯一历史候选财期（issue #73 v5，严格更早）：

    Q3→同年H1、Q1→上年年报、H1→上年年报、年报→同年H1；非规范报告期/
    未知日期不猜测，不循环遍历多年，不取未来期（含当日之后）。候选只是
    尝试日期，是否已披露以供应商实际返回为准。
    """
    from data_provider.cross_source_validator import normalize_report_period
    canonical = normalize_report_period(period)[0]
    if canonical is None:
        return None
    year, month, day = int(canonical[:4]), int(canonical[5:7]), int(canonical[8:10])
    candidate = {
        (9, 30): f"{year}-06-30",
        (3, 31): f"{year - 1}-12-31",
        (6, 30): f"{year - 1}-12-31",
        (12, 31): f"{year}-06-30",
    }.get((month, day))
    if candidate is None or candidate >= canonical:
        return None
    if candidate > _date_cls.today().isoformat():
        return None
    return candidate


@ensure(lambda products, research_period, result: result[0] is None or result[1] is None,
        "Adoption and rejection are mutually exclusive")
@ensure(lambda products, research_period, result: result[0] is None or len({item.report_date for item in result[0].items}) == 1,
        "Adopted initial products must carry a single actual period")
def _initial_products_selection(products: "ProductSegments", research_period: Optional[str]) -> tuple[Optional["ProductSegments"], Optional[str]]:
    """深研初查产品选择（issue #73 v7 四出口之一：初查 items）。

    items 实际期必须单一、非未来：等于研究期正常采用（earlier=False）；严格
    早于研究期可零额外出站直接复用为较早财期参考（earlier=True、保留真实期，
    不在 ``no_data_periods`` 伪造本期无覆盖）；晚于研究期/未来/混期拒绝并返回
    准确原因（initial_period_after_research / initial_period_future /
    initial_period_mixed）。研究期缺失时不猜同期/历史关系，按真实实际期原样
    采用（earlier=False，关系未知）。非 items/含错误输入非本助手职责。
    """
    item_periods = {item.report_date for item in products.items}
    if len(item_periods) != 1:
        return None, "initial_period_mixed"
    actual = next(iter(item_periods))
    if actual > _date_cls.today().isoformat():
        return None, "initial_period_future"
    if research_period is not None:
        if actual > research_period:
            return None, "initial_period_after_research"
        if actual < research_period:
            return products.model_copy(update={"earlier_period_reference": True}), None
    return products, None


@ensure(lambda prior, current_period, result: result is not None or (
    len({item.report_date for item in prior.items}) == 1
    and next(iter({item.report_date for item in prior.items})) < current_period),
    "Qualified prior products must be a single period strictly earlier than the research period")
def _prior_products_period_disqualified(prior: "ProductSegments", current_period: str) -> Optional[str]:
    """历史候选实际财期资格（issue #73 v6 跨字段不变式）。

    采纳为「较早财期主营结构参考」前校验全部 items 的**实际**返回财期：一致、
    严格早于本次研究期、非未来；请求的候选日期不替代回显日期。返回不合格
    原因码（candidate_period_mixed / candidate_period_future /
    candidate_period_not_earlier），合格返回 None。
    """
    from data_provider.ifind_fundamental_adapter import ProductSegments  # noqa: F401  运行时类型契约
    assert isinstance(prior, ProductSegments)
    item_periods = {item.report_date for item in prior.items}
    if len(item_periods) != 1:
        return "candidate_period_mixed"
    actual = next(iter(item_periods))
    if actual > _date_cls.today().isoformat():
        return "candidate_period_future"
    if actual >= current_period:
        return "candidate_period_not_earlier"
    return None


def _ifind_research_omissions(code: str, readings: Dict[str, Any], deadline: float, config: Any, include_holders: bool = True, include_company: bool = False, deep_identity: bool = False, products_deadline: float | None = None, report_date: str | None = None) -> Dict[str, Any]:
    """主营/股东已有合格 iFinD 结果时，跳过对应 Choice 查询并带回结果。

    ``include_company``（issue #73，深研 scope）：公司事实改由 iFinD 提供
    （真实字段/自身日期），替代被收敛的 Choice 公司补查；非深研路径保持
    False（公司资料仍走 Choice 可选补查，基线行为不变）。
    ``deep_identity``（issue #73 v5-v7，仅 iFinD 主源深研身份）：承载本轮全部
    新增自动选择语义——初查产品实际期资格/较早参考零额外采用、本期正常无
    覆盖后至多 1 个严格更早候选回查（公司查询之后、同一绝对 deadline）、
    产品失败/已尝试状态的报告内共享（阻断 business 的 latest_annual 旁路）。
    非深研消费者（普通显式期入口/Choice 主源/股东/独立服务）保持既有重试
    资格与失败语义，不被本函数新增策略改变。
    ``products_deadline``（深研身份）：主营初查的上限＝聚合层为公司资料
    预留后的可选前序截止（``deadline - C``）；None 时保持原 deadline。全局
    停止/返回检查（``_out_of_budget``）、公司查询、历史主营候选与股东仍用
    原阶段 ``deadline``——预留只缩短可选前序，不得把整段函数换短截止而
    提前跳过公司。

    失败不再静默：供应商、操作与原因记入 errors，随 research 一路保留
    （issue #51），且不影响已取得的财务或概念结果。取消/停止不是供应商
    失败（issue #71）：可选查询抛出的 ResearchStopped 就地截停——已取得
    的可选资料照常随块返回，停止后不再发起后续可选出站，聚合继续落位
    已完成的估值/财务/行业/资金事实，停止原因由 run 自身状态真实承载。
    """
    from data_provider.cross_source_validator import SourceReadError, normalize_report_period
    from data_provider.ifind_fundamental_adapter import IfindFetcher, ProductSegments

    period = next((reading.period for reading in readings.values() if getattr(reading, "period", None)), None)
    http_details = config.http_details_active
    if http_details:
        period = report_date or period
    fetcher = IfindFetcher(config.ifind_mcp_endpoint, config.ifind_mcp_token, config.ifind_mcp_timeout_seconds,
                           allow_http_details=http_details)
    omitted: list[str] = []
    payload: Dict[str, Any] = {}
    errors: list[str] = []
    run = current_research.get()

    def _out_of_budget() -> bool:
        """与调用点同一停止语义：过期或已停止都不再发起可选出站。"""
        return time.monotonic() >= deadline or bool(run and (run.stop_reason or run.finalized))

    if _out_of_budget():
        return {"omit": ()}
    # issue #73（v7）四出口状态矩阵（仅 deep_identity 启用新增自动选择语义）：
    #   初查 items  —— 实际期单一/非未来：=研究期正常采用；<研究期零额外出站
    #                  作较早参考（earlier=True，不伪造本期无覆盖）；>研究期/
    #                  未来/混期拒绝并共享准确原因（_initial_products_selection）。
    #   初查 no_data—— 回显期与请求研究期一致才认定本期正常空覆盖，否则
    #                  period_mismatch 拒绝、不回查（不抹其他事实）。
    #   候选 items  —— 实际期单一/严格早于研究期/非未来才作历史参考
    #                  （_prior_products_period_disqualified，v6 已修保持）。
    #   候选 no_data—— 实际回显期必须匹配该次候选查询，否则
    #                  candidate period_mismatch、不合并、不发下一候选。
    # 失败/已尝试状态共享（阻断 business 的 latest_annual 旁路）同样仅 deep
    # 身份；非深研消费者维持既有失败语义与重试资格。
    products_no_data: tuple[str, ...] = ()
    requested_period = normalize_report_period(period)[0] if period else None
    try:
        # 深研身份：初查上限＝可选前序截止（公司预留已划出）；超时仍是真实
        # 供应商失败——失败状态随报告共享（不旁路默认年报），公司随后在原
        # 阶段截止内照常出站。
        products = fetcher.product_segments(
            code, period,
            deadline=deadline if products_deadline is None else products_deadline,
        )
        if products.items and not products.errors:
            adopted, initial_reason = (None, None) if not deep_identity else _initial_products_selection(products, requested_period)
            if initial_reason is not None:
                errors.append(f"ifind:products:{initial_reason}")
                payload["product_segments"] = products.model_copy(
                    update={"items": [], "no_data_periods": (), "errors": [initial_reason]},
                ).model_dump(mode="json")
            else:
                omitted.extend(["MAINBUSINESS", "MAINPRODUCT"])
                payload["product_segments"] = (products if adopted is None else adopted).model_dump(mode="json")
        elif not products.errors and products.no_data_periods:
            # issue #73（v5）：正常无覆盖分类是公共解析语义（两类身份均可见）；
            # 回显期与研究期一致性（v6/v7）与回查触发（v5）仅 deep 身份。
            evidenced = products.no_data_periods[0]
            if deep_identity and requested_period is not None and evidenced != requested_period:
                errors.append("ifind:products:period_mismatch")
                payload["product_segments"] = products.model_copy(
                    update={"no_data_periods": (), "errors": ["period_mismatch"]},
                ).model_dump(mode="json")
            else:
                products_no_data = tuple(products.no_data_periods)
                payload["product_segments"] = products.model_dump(mode="json")
        elif products.errors:
            errors.append(f"ifind:products:{','.join(products.errors)}")
            if deep_identity or http_details:
                # v6/v7：资格失败状态随 research 共享（business 不因缺键另查
                # 默认年报；含错误的聚合不写缓存，无跨报告负缓存）。
                payload["product_segments"] = products.model_dump(mode="json")
    except SourceReadError as exc:
        errors.append(f"ifind:products:{exc.reason_code}")
        if deep_identity or http_details:
            # v6/v7：供应商失败（timeout/权限/额度/认证/invalid_response）状态
            # 随 research 共享并保留真实原因——business 复用失败，不再旁路
            # latest_annual；报告内复用（错误聚合不缓存），新 run/强刷可恢复。
            payload["product_segments"] = ProductSegments(items=[], errors=[exc.reason_code]).model_dump(mode="json")
    except ResearchStopped:
        pass
    if _out_of_budget():
        payload["omit"] = tuple(omitted)
        if errors:
            payload["errors"] = errors
        return payload
    if include_company:
        # issue #73：深研 scope 的公司事实由 iFinD 提供真实字段与自身日期
        # （替代被收敛的 Choice 公司补查）；置于必要财务/估值/资金之后同一
        # deadline 内的有界可选出站，失败/取消照常保留证据，不重试。
        try:
            from data_provider.ifind_http_daily_adapter import company_profile_with_fallback

            profile = company_profile_with_fallback(
                code, deadline=deadline,
                mcp_endpoint=config.ifind_mcp_endpoint,
                mcp_token=config.ifind_mcp_token,
                mcp_timeout=config.ifind_mcp_timeout_seconds,
            )
            company_payload: Dict[str, Any] = {}
            for key, indicator in (("profile", "COMPROFILE"), ("main_business", "MAINBUSINESS"),
                                   ("main_products", "MAINPRODUCT"), ("controller", "AHOLDER"),
                                   ("controller_type", "AHOLDERTYPE")):
                fact = profile.facts.get(key)
                if fact is not None and fact.value:
                    company_payload[indicator] = fact.value
                    if fact.observed_at:
                        company_payload.setdefault("field_dates", {})[indicator] = fact.observed_at
            name_fact = profile.facts.get("name")
            if name_fact is not None and name_fact.value:
                company_payload["NAME"] = name_fact.value
                if name_fact.observed_at:
                    company_payload.setdefault("field_dates", {})["NAME"] = name_fact.observed_at
            if profile.errors:
                # 第五十九轮：API 部分成功+MCP 补缺的 errors 随返回对象传播
                # （原错误披露不丢失——与既有 except 分支同构落到 errors）。
                errors.extend(
                    f"ifind:company:{item}" if not item.startswith("ifind:") else item
                    for item in profile.errors
                )
            if company_payload:
                payload["company"] = company_payload
        except SourceReadError as exc:
            errors.append(f"ifind:company:{exc.reason_code}")
        except ResearchStopped:
            pass
    if products_no_data and deep_identity and not _out_of_budget():
        # issue #73（v5）：本期正常无覆盖时的唯一历史候选回查——置于公司查询
        # 之后（不挤占已验证可用的公司资料机会）、同一绝对 deadline 内、
        # candidate 出站经 IfindFetcher.query 既有 single_fetch 按问句每报告
        # 共享（含已知失败），无重试框架；取消/预算耗尽不发派并保留本期无覆盖
        # 事实，回查失败/无覆盖与本期事实分别披露，不包装为完整明细。
        candidate = _prior_product_period_candidate(products_no_data[0])
        if candidate is not None:
            def _mark_prior_failure(reasons: tuple[str, ...]) -> None:
                """v8：候选失败经既有结构化产品结果传播同一产品失败资格。

                保留本期合法 no_data 事实，同时把候选真实失败原因记入
                product_segments.errors（``prior:<原因>``）——business/维度缓存
                据结构化 errors 识别不可跨报告固化的状态，不从文案猜测。
                """
                current_products = payload.get("product_segments") or {}
                merged = tuple(dict.fromkeys((*current_products.get("errors", []), *(f"prior:{r}" for r in reasons))))
                payload["product_segments"] = {**current_products, "errors": list(merged)}

            try:
                prior = fetcher.product_segments(code, candidate, deadline=deadline)
            except SourceReadError as exc:
                errors.append(f"ifind:products_prior:{exc.reason_code}")
                _mark_prior_failure((exc.reason_code,))
            except ResearchStopped:
                # 停止不是供应商失败：保留已完成资料与本期无覆盖事实，不再出站；
                # 取消不与供应商失败混记，不写入失败资格标记。
                pass
            else:
                combined = tuple(dict.fromkeys((*products_no_data, *prior.no_data_periods)))
                if prior.items and (not prior.errors or http_details):
                    # v6：采纳前校验**实际**返回财期——全部 items 一致、严格早于
                    # 本次研究期、非未来；请求的候选日期不替代回显日期。不合格
                    # 保留本期无覆盖与已取得公司/财务/资金，记录准确原因，不把
                    # 同本期/未来/混期明细伪装成历史参考。
                    disqualified = _prior_products_period_disqualified(prior, products_no_data[0])
                    if disqualified is None:
                        payload["product_segments"] = prior.model_copy(update={
                            "no_data_periods": combined,
                            "earlier_period_reference": True,
                            "errors": [f"prior:{reason}" for reason in prior.errors],
                        }).model_dump(mode="json")
                        errors.extend(f"ifind:products_prior:{reason}" for reason in prior.errors)
                    else:
                        errors.append(f"ifind:products_prior:{disqualified}")
                        _mark_prior_failure((disqualified,))
                elif not prior.errors and prior.no_data_periods:
                    if prior.no_data_periods[0] != candidate:
                        # v7：候选回执的实际回显期不是它声称被验证的那次候选
                        # 查询（请求 H1 却回 Q3 空）——不得静默合并冒充候选正常，
                        # 保留原 Q3 空事实并记录准确拒绝，不发下一候选。
                        errors.append("ifind:products_prior:period_mismatch")
                        _mark_prior_failure(("period_mismatch",))
                    else:
                        payload["product_segments"] = prior.model_copy(update={
                            "no_data_periods": combined,
                        }).model_dump(mode="json")
                else:
                    errors.append(f"ifind:products_prior:{','.join(prior.errors)}")
                    _mark_prior_failure(tuple(prior.errors))
    if _out_of_budget():
        payload["omit"] = tuple(omitted)
        if errors:
            payload["errors"] = errors
        return payload
    if not include_holders:
        # issue #64：深研范围退役机构/股东侧——不发起 iFinD 股东查询；产品保留。
        payload["omit"] = tuple(omitted)
        if errors:
            payload["errors"] = errors
        return payload
    try:
        holders = fetcher.shareholders(code, period, deadline=deadline)
        if holders.items and not holders.errors:
            if not http_details:
                omitted.extend(["AHOLDER", "AHOLDERTYPE"])
            omitted.extend(["HOLDNAMER", "HOLDPCTR"])
            payload["shareholder_details"] = holders.model_dump(mode="json")
        elif holders.errors:
            errors.append(f"ifind:holders:{','.join(holders.errors)}")
    except SourceReadError as exc:
        errors.append(f"ifind:holders:{exc.reason_code}")
    except ResearchStopped:
        pass
    payload["omit"] = tuple(omitted)
    if errors:
        payload["errors"] = errors
    return payload


def _sector_dispatch_allowed() -> bool:
    """排行回退及限速结束时重新核对父任务，避免停止后启动下一次请求。"""
    from src.core.research_run import parent_cancel_check
    from src.patches.eastmoney_patch import request_deadline
    from src.scheduler import stop_requested

    run = current_research.get()
    if run is not None:
        run.check()
    parent = parent_cancel_check.get()
    if parent is not None:
        parent()
    deadline = request_deadline.get()
    return not stop_requested() and (deadline is None or time.monotonic() < deadline)


class DataFetcherManager:
    """
    数据源策略管理器

    职责：
    1. 管理多个数据源（按优先级排序）
    2. 自动故障切换（Failover）
    3. 提供统一的数据获取接口

    切换策略：
    - 优先使用高优先级数据源
    - 失败后自动切换到下一个
    - 所有数据源都失败时抛出异常
    """

    _DAILY_MARKET_FETCHER_SUPPORT = {
        "EfinanceFetcher": {"cn"},
        "TencentFetcher": {"cn"},
        "AkshareFetcher": {"cn", "hk"},
        "TushareFetcher": {"cn", "hk"},
        "PytdxFetcher": {"cn"},
        "BaostockFetcher": {"cn"},
        "YfinanceFetcher": {"cn", "hk", "us"},
        "LongbridgeFetcher": {"hk", "us"},
        "FinnhubFetcher": {"us"},
        "AlphaVantageFetcher": {"us"},
    }
    _daily_source_health = CircuitBreaker(
        failure_threshold=2,  # 优化：从 3 改为 2，更快隔离问题源
        cooldown_seconds=180.0,  # 优化：从 300 改为 180 秒
        half_open_max_calls=2,  # 新增：熔断恢复时允许 2 个测试请求
    )

    def __init__(self, fetchers: Optional[List[BaseFetcher]] = None):
        """
        初始化管理器

        Args:
            fetchers: 数据源列表（可选，默认按优先级自动创建）
        """
        self._fetchers: List[BaseFetcher] = []
        self._fetchers_lock = RLock()
        self._fetchers_by_name: Dict[str, BaseFetcher] = {}
        self._fetcher_call_locks: Dict[int, RLock] = {}
        self._fetcher_call_locks_lock = RLock()
        self._stock_name_cache: Dict[str, str] = {}
        self._stock_name_cache_lock = RLock()

        if fetchers:
            # 按优先级排序
            self._fetchers = sorted(fetchers, key=lambda f: f.priority)
            self._refresh_fetcher_indexes_locked()
        else:
            # 默认数据源将在首次使用时延迟加载
            self._init_default_fetchers()
        self._fundamental_adapter = AkshareFundamentalAdapter()
        self._yfinance_fundamental_adapter = YfinanceFundamentalAdapter()
        # Tushare / iFinD fallback used when the AkShare primary bundle is empty
        # or carries stale fallback text (e.g. 2020-era forecast strings). It
        # is fail-open and never raises; ``available`` is False when neither
        # Tushare token nor iFinD endpoint is configured.
        try:
            tushare_token = os.getenv("TUSHARE_TOKEN")
        except Exception:  # noqa: BLE001
            tushare_token = None
        # 旧 manager 可跨账号重载，仅在实际读取时解析 iFinD 客户端。
        from src.config import get_config
        choice_profile = get_config().data_source_profile == "choice"
        ifind_source = None if choice_profile else IfindSource(from_config=True)
        self._tushare_ifind_adapter = TushareIfindFundamentalAdapter(
            ifind_source=ifind_source, tushare_token=tushare_token
        )
        self._mx_source = None if choice_profile else MXSource()
        self._tickflow_fetcher = None
        self._tickflow_api_key: Optional[str] = None
        self._tickflow_lock = RLock()
        self._fundamental_cache: Dict[str, Dict[str, Any]] = {}
        self._fundamental_cache_lock = RLock()
        self._fundamental_timeout_worker_limit = 8
        self._fundamental_timeout_slots = BoundedSemaphore(
            self._fundamental_timeout_worker_limit
        )

    def _ensure_concurrency_guards(self) -> None:
        """Lazily initialize thread-safety primitives for test scaffolds using __new__."""
        if not hasattr(self, "_fetchers_lock") or self._fetchers_lock is None:
            self._fetchers_lock = RLock()
        if not hasattr(self, "_fetchers_by_name") or self._fetchers_by_name is None:
            self._fetchers_by_name = {}
        if not hasattr(self, "_fetcher_call_locks") or self._fetcher_call_locks is None:
            self._fetcher_call_locks = {}
        if (
            not hasattr(self, "_fetcher_call_locks_lock")
            or self._fetcher_call_locks_lock is None
        ):
            self._fetcher_call_locks_lock = RLock()
        if not hasattr(self, "_stock_name_cache") or self._stock_name_cache is None:
            self._stock_name_cache = {}
        if (
            not hasattr(self, "_stock_name_cache_lock")
            or self._stock_name_cache_lock is None
        ):
            self._stock_name_cache_lock = RLock()

    def _get_fetchers_snapshot(self) -> List[BaseFetcher]:
        self._ensure_concurrency_guards()
        with self._fetchers_lock:
            return list(getattr(self, "_fetchers", []))

    def _refresh_fetcher_indexes_locked(self) -> None:
        self._fetchers_by_name = {fetcher.name: fetcher for fetcher in self._fetchers}

    def _get_fetcher_by_name(
        self, fetcher_name: str, capability: str = ""
    ) -> Optional[BaseFetcher]:
        self._ensure_concurrency_guards()
        with self._fetchers_lock:
            fetcher = self._fetchers_by_name.get(fetcher_name)
            if fetcher is None and self._fetchers:
                self._refresh_fetcher_indexes_locked()
                fetcher = self._fetchers_by_name.get(fetcher_name)
        if fetcher is None:
            return None
        if not self._is_fetcher_available(fetcher, capability=capability):
            return None
        return fetcher

    @staticmethod
    def _call_availability_probe(
        fetcher: BaseFetcher, probe_name: str, capability: str
    ) -> Optional[bool]:
        probe = getattr(fetcher, probe_name, None)
        if not callable(probe):
            return None
        try:
            if probe_name == "is_available_for_request":
                return bool(probe(capability))
            return bool(probe())
        except TypeError:
            return bool(probe())
        except Exception as exc:
            logger.debug(
                "[数据源可用性] %s.%s 检查失败(capability=%s): %s",
                fetcher.name,
                probe_name,
                capability or "default",
                exc,
            )
            return False

    @classmethod
    def _is_fetcher_available(cls, fetcher: BaseFetcher, capability: str = "") -> bool:
        for probe_name in ("is_available_for_request", "is_available", "_is_available"):
            result = cls._call_availability_probe(fetcher, probe_name, capability)
            if result is not None:
                return result
        return True

    def _get_fetcher_call_lock(self, fetcher: BaseFetcher) -> RLock:
        self._ensure_concurrency_guards()
        fetcher_id = id(fetcher)
        with self._fetcher_call_locks_lock:
            lock = self._fetcher_call_locks.get(fetcher_id)
            if lock is None:
                lock = RLock()
                self._fetcher_call_locks[fetcher_id] = lock
            return lock

    def _call_fetcher_method(
        self, fetcher: BaseFetcher, method_name: str, *args: Any, **kwargs: Any
    ) -> Any:
        """Serialize shared fetcher state access through manager-owned per-instance locks."""
        run = current_research.get()
        method = getattr(fetcher, method_name)
        lock = self._get_fetcher_call_lock(fetcher)
        if run is None:
            with lock:
                return method(*args, **kwargs)
        while True:
            run.check()
            if lock.acquire(timeout=min(0.05, run.remaining())):
                break
        try:
            run.check()
            return method(*args, **kwargs)
        finally:
            lock.release()

    @classmethod
    def _filter_daily_fetchers_for_market(
        cls,
        fetchers: List[BaseFetcher],
        market: str,
    ) -> List[BaseFetcher]:
        """Skip built-in daily fetchers that are known not to support a market."""
        if market not in {"cn", "hk", "us"}:
            return fetchers

        kept: List[BaseFetcher] = []
        skipped: List[str] = []
        for fetcher in fetchers:
            supported = cls._DAILY_MARKET_FETCHER_SUPPORT.get(fetcher.name)
            if supported is not None and market not in supported:
                skipped.append(fetcher.name)
            else:
                kept.append(fetcher)

        if skipped:
            logger.info(
                "[数据源路由] %s 日线跳过不支持的数据源: %s",
                market,
                ", ".join(skipped),
            )
        return kept

    @classmethod
    def _filter_fetchers_by_capability(
        cls,
        fetchers: List[BaseFetcher],
        capability: str,
    ) -> List[BaseFetcher]:
        """Skip request-time unavailable fetchers before entering route-specific loops."""
        kept: List[BaseFetcher] = []
        skipped: List[str] = []

        for fetcher in fetchers:
            if cls._is_fetcher_available(fetcher, capability=capability):
                kept.append(fetcher)
            else:
                skipped.append(fetcher.name)

        if skipped:
            logger.info(
                "[数据源路由] %s 跳过暂不可用的数据源: %s",
                capability or "request",
                ", ".join(skipped),
            )

        return kept

    @classmethod
    def _daily_health_key(cls, fetcher: BaseFetcher, market: str) -> str:
        return f"daily_data:{market}:{fetcher.name}"

    @classmethod
    def _is_daily_source_available(
        cls,
        fetcher: BaseFetcher,
        market: str,
    ) -> bool:
        key = cls._daily_health_key(fetcher, market)
        if cls._daily_source_health.is_available(key):
            return True
        logger.info(
            "[数据源健康度] %s 日线跳过短期熔断的数据源: %s",
            market,
            fetcher.name,
        )
        return False

    @staticmethod
    def _daily_source_unavailable_error(fetcher: BaseFetcher) -> str:
        return f"[{fetcher.name}] (CircuitOpen) 数据源短期熔断"

    @classmethod
    def _record_daily_source_success(cls, fetcher: BaseFetcher, market: str) -> None:
        cls._daily_source_health.record_success(cls._daily_health_key(fetcher, market))

    @classmethod
    def _record_daily_source_failure(
        cls, fetcher: BaseFetcher, market: str, error: str
    ) -> None:
        cls._daily_source_health.record_failure(
            cls._daily_health_key(fetcher, market), error=error
        )

    @classmethod
    def reset_daily_source_health(cls) -> None:
        """Reset daily source health state for tests/admin diagnostics."""
        cls._daily_source_health.reset()

    def _get_cached_stock_name(self, stock_code: str) -> Optional[str]:
        self._ensure_concurrency_guards()
        with self._stock_name_cache_lock:
            return self._stock_name_cache.get(stock_code)

    def _cache_stock_name(self, stock_code: str, name: Optional[str]) -> Optional[str]:
        if name is None:
            return None
        self._ensure_concurrency_guards()
        with self._stock_name_cache_lock:
            self._stock_name_cache[stock_code] = name
        return name

    def _get_tickflow_fetcher(self):
        """Lazily create a TickFlow fetcher for market-review-only calls."""
        from src.config import get_config

        config = get_config()
        api_key = (getattr(config, "tickflow_api_key", None) or "").strip()

        if not hasattr(self, "_tickflow_lock") or self._tickflow_lock is None:
            self._tickflow_lock = RLock()

        with self._tickflow_lock:
            current_fetcher = getattr(self, "_tickflow_fetcher", None)
            current_key = getattr(self, "_tickflow_api_key", None)

            if not api_key:
                if current_fetcher is not None and hasattr(current_fetcher, "close"):
                    try:
                        current_fetcher.close()
                    except Exception as exc:
                        logger.debug("[TickFlowFetcher] 关闭旧实例失败: %s", exc)
                self._tickflow_fetcher = None
                self._tickflow_api_key = None
                return None

            if current_fetcher is not None and current_key == api_key:
                return current_fetcher

            if current_fetcher is not None and hasattr(current_fetcher, "close"):
                try:
                    current_fetcher.close()
                except Exception as exc:
                    logger.debug("[TickFlowFetcher] 切换实例时关闭失败: %s", exc)

            try:
                from .tickflow_fetcher import TickFlowFetcher

                fetcher = TickFlowFetcher(api_key=api_key)
                self._tickflow_fetcher = fetcher
                self._tickflow_api_key = api_key
                return fetcher
            except Exception as exc:
                logger.warning("[TickFlowFetcher] 初始化失败: %s", exc)
                self._tickflow_fetcher = None
                self._tickflow_api_key = None
                return None

    def close(self) -> None:
        """Best-effort release of manager-owned resources."""
        if not hasattr(self, "_tickflow_lock") or self._tickflow_lock is None:
            self._tickflow_lock = RLock()

        with self._tickflow_lock:
            current_fetcher = getattr(self, "_tickflow_fetcher", None)
            self._tickflow_fetcher = None
            self._tickflow_api_key = None

        if current_fetcher is not None and hasattr(current_fetcher, "close"):
            try:
                current_fetcher.close()
            except Exception as exc:
                logger.debug("[TickFlowFetcher] 关闭管理器资源失败: %s", exc)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            # Best-effort cleanup during interpreter shutdown.
            pass

    def _get_fundamental_cache_key(
        self, stock_code: str, budget_seconds: Optional[float] = None,
        include_sector_flows: bool = True,
    ) -> str:
        """生成基本面缓存 key（包含预算分桶以避免低预算结果污染高预算请求）。

        issue #64：范围位（sf）隔离深研（无行业榜/股东）与其他消费者的缓存。
        财务主源策略已进入 ``data_source_contract``（-primary-ifind-v1），不在此重复。
        """
        normalized_code = normalize_stock_code(stock_code)
        if budget_seconds is None:
            return f"{normalized_code}|facts=6|budget=default|sf={int(include_sector_flows)}"
        try:
            budget = max(0.0, float(budget_seconds))
        except (TypeError, ValueError):
            budget = 0.0
        # 100ms bucket to balance cache reuse and scenario isolation.
        budget_bucket = int(round(budget * 10))
        return f"{normalized_code}|facts=6|budget={budget_bucket}|sf={int(include_sector_flows)}"

    @staticmethod
    def _capital_within_adoption_boundary(context: Dict[str, Any]) -> Dict[str, Any]:
        """B2/R12：基本面缓存读取边界——越界资金块剥离，其余财务证据保留。

        跨收盘后旧回退资金无法证明仍在允许边界（共享谓词），不得借缓存复活；
        剥离是读取边界过滤（零出站），资金缺口由各消费者的既有有界补查处理。
        fresh 取数路径不经此处，不受影响。
        """
        flow_block = context.get("capital_flow")
        if not flow_block:
            return context
        from src.deep_research_dims.dim_cache import capital_block_within_date_boundary

        if capital_block_within_date_boundary(flow_block):
            return context
        return {key: value for key, value in context.items() if key != "capital_flow"}

    def _prune_fundamental_cache(self, ttl_seconds: int, max_entries: int) -> None:
        """Prune expired and overflow fundamental cache items."""
        with self._fundamental_cache_lock:
            if not self._fundamental_cache:
                return

            now_ts = time.time()
            if ttl_seconds > 0:
                cache_items = list(self._fundamental_cache.items())
                expired_keys = [
                    key
                    for key, value in cache_items
                    if now_ts - float(value.get("ts", 0)) > ttl_seconds
                ]
                for key in expired_keys:
                    self._fundamental_cache.pop(key, None)

            if max_entries > 0 and len(self._fundamental_cache) > max_entries:
                overflow = len(self._fundamental_cache) - max_entries
                sorted_items = sorted(
                    list(self._fundamental_cache.items()),
                    key=lambda item: float(item[1].get("ts", 0)),
                )
                for key, _ in sorted_items[:overflow]:
                    self._fundamental_cache.pop(key, None)

    @staticmethod
    def _try_scalar_isna(value: Any, context: str) -> Optional[bool]:
        """Return scalar ``pd.isna`` result, or ``None`` when callers should use fallback logic."""
        if isinstance(
            value, (dict, list, tuple, set, pd.DataFrame, pd.Series, pd.Index)
        ):
            return None

        if isinstance(value, np.ndarray):
            if value.ndim != 0:
                return None
            value = value.item()

        try:
            isna_result = pd.isna(value)
        except (TypeError, ValueError) as exc:
            if hasattr(value, "__array__"):
                logger.debug(
                    "[%s] pd.isna failed for array-like object; re-raise: value_type=%s error_type=%s",
                    context,
                    type(value).__name__,
                    type(exc).__name__,
                )
                raise
            logger.debug(
                "[%s] pd.isna fallback: value_type=%s error_type=%s",
                context,
                type(value).__name__,
                type(exc).__name__,
            )
            return None

        if isinstance(isna_result, (bool, np.bool_)):
            return bool(isna_result)

        if isinstance(isna_result, np.ndarray):
            if isna_result.ndim == 0:
                return bool(isna_result.item())
            logger.debug(
                "[%s] pd.isna returned non-scalar result: value_type=%s result_type=%s",
                context,
                type(value).__name__,
                type(isna_result).__name__,
            )
            return None

        logger.debug(
            "[%s] pd.isna returned unexpected result type: value_type=%s result_type=%s",
            context,
            type(value).__name__,
            type(isna_result).__name__,
        )
        return None

    @staticmethod
    def _is_missing_board_value(value: Any) -> bool:
        """Return True when a board field value should be treated as missing."""
        if value is None:
            return True
        is_missing = DataFetcherManager._try_scalar_isna(value, "board_value")
        if is_missing is True:
            return True
        text = str(value).strip()
        return text == "" or text.lower() in {"nan", "none", "null", "na", "n/a"}

    @staticmethod
    def _normalize_belong_boards(raw_data: Any) -> List[Dict[str, Any]]:
        """Normalize belong-board results from heterogeneous providers."""
        if DataFetcherManager._is_missing_board_value(raw_data):
            return []

        normalized: List[Dict[str, Any]] = []
        dedupe = set()

        if isinstance(raw_data, pd.DataFrame):
            if raw_data.empty:
                return []
            name_col = next(
                (
                    col
                    for col in raw_data.columns
                    if str(col)
                    in {"板块名称", "板块", "所属板块", "板块名", "name", "industry"}
                ),
                None,
            )
            code_col = next(
                (
                    col
                    for col in raw_data.columns
                    if str(col) in {"板块代码", "代码", "code"}
                ),
                None,
            )
            type_col = next(
                (
                    col
                    for col in raw_data.columns
                    if str(col) in {"板块类型", "类别", "type"}
                ),
                None,
            )
            if name_col is None:
                return []
            for _, row in raw_data.iterrows():
                board_name_raw = row.get(name_col, "")
                if DataFetcherManager._is_missing_board_value(board_name_raw):
                    continue
                board_name = str(board_name_raw).strip()
                if board_name in dedupe:
                    continue
                dedupe.add(board_name)
                item = {"name": board_name}
                if code_col is not None:
                    board_code_raw = row.get(code_col, "")
                    if not DataFetcherManager._is_missing_board_value(board_code_raw):
                        item["code"] = str(board_code_raw).strip()
                if type_col is not None:
                    board_type_raw = row.get(type_col, "")
                    if not DataFetcherManager._is_missing_board_value(board_type_raw):
                        item["type"] = str(board_type_raw).strip()
                normalized.append(item)
            return normalized

        if isinstance(raw_data, dict):
            raw_data = [raw_data]

        if isinstance(raw_data, (list, tuple, set)):
            for item in raw_data:
                if isinstance(item, dict):
                    board_name_raw = (
                        item.get("name")
                        or item.get("board_name")
                        or item.get("板块名称")
                        or item.get("板块")
                        or item.get("所属板块")
                        or item.get("板块名")
                        or item.get("industry")
                        or item.get("行业")
                    )
                    if DataFetcherManager._is_missing_board_value(board_name_raw):
                        continue
                    board_name = str(board_name_raw).strip()
                    if board_name in dedupe:
                        continue
                    dedupe.add(board_name)
                    normalized_item: Dict[str, Any] = {"name": board_name}
                    code_raw = (
                        item.get("code") or item.get("板块代码") or item.get("代码")
                    )
                    if not DataFetcherManager._is_missing_board_value(code_raw):
                        normalized_item["code"] = str(code_raw).strip()
                    type_raw = (
                        item.get("type") or item.get("板块类型") or item.get("类别")
                    )
                    if not DataFetcherManager._is_missing_board_value(type_raw):
                        normalized_item["type"] = str(type_raw).strip()
                    normalized.append(normalized_item)
                    continue
                if DataFetcherManager._is_missing_board_value(item):
                    continue
                board_name = str(item).strip()
                if board_name in dedupe:
                    continue
                dedupe.add(board_name)
                normalized.append({"name": board_name})
            return normalized

        if not DataFetcherManager._is_missing_board_value(raw_data):
            board_name = str(raw_data).strip()
            return [{"name": board_name}]
        return []

    def _init_default_fetchers(self) -> None:
        """
        初始化默认数据源列表

        优先级动态调整逻辑：
        - 如果配置了 TUSHARE_TOKEN：实例化 TushareFetcher，并按其内部逻辑提升优先级
        - 如果配置了 Longbridge OAuth 或 Legacy 凭据：实例化 LongbridgeFetcher 作为美股/港股兜底
        - 未配置的可选数据源不实例化，避免在批量拉取时反复探测无效源
        - 默认优先级：
          0. EfinanceFetcher (Priority 0) - 最高优先级
          1. AkshareFetcher (Priority 1)
          2. PytdxFetcher (Priority 2) - 通达信
          3. BaostockFetcher (Priority 3)
          4. YfinanceFetcher (Priority 4)
        """
        from src.config import get_config
        from .efinance_fetcher import EfinanceFetcher
        from .tencent_fetcher import TencentFetcher
        from .akshare_fetcher import AkshareFetcher
        from .tushare_fetcher import TushareFetcher
        from .pytdx_fetcher import PytdxFetcher
        from .baostock_fetcher import BaostockFetcher
        from .yfinance_fetcher import YfinanceFetcher
        from .longbridge_fetcher import LongbridgeFetcher

        config = get_config()
        # 创建所有数据源实例（优先级在各 Fetcher 的 __init__ 中确定）
        efinance = EfinanceFetcher()
        tencent = TencentFetcher()
        akshare = AkshareFetcher()
        pytdx = PytdxFetcher()  # 通达信数据源（可配 PYTDX_HOST/PYTDX_PORT）
        baostock = BaostockFetcher()
        yfinance = YfinanceFetcher()
        optional_fetchers: List[BaseFetcher] = []

        tushare_token = (getattr(config, "tushare_token", None) or "").strip()
        if tushare_token:
            optional_fetchers.append(
                TushareFetcher()
            )  # 会根据 Token 配置自动调整优先级
        else:
            logger.debug("[数据源初始化] 跳过未配置的 TushareFetcher")

        if LongbridgeFetcher.has_configured_credentials(config):
            optional_fetchers.append(
                LongbridgeFetcher()
            )  # 长桥（美股/港股兜底，懒加载）
        else:
            logger.debug("[数据源初始化] 跳过未配置的 LongbridgeFetcher")

        finnhub_api_key = (getattr(config, "finnhub_api_key", None) or "").strip()
        if finnhub_api_key:
            from .finnhub_fetcher import FinnhubFetcher

            optional_fetchers.append(FinnhubFetcher())
        else:
            logger.debug("[数据源初始化] 跳过未配置的 FinnhubFetcher")

        alphavantage_api_key = (
            getattr(config, "alphavantage_api_key", None) or ""
        ).strip()
        if alphavantage_api_key:
            from .alphavantage_fetcher import AlphaVantageFetcher

            optional_fetchers.append(AlphaVantageFetcher())
        else:
            logger.debug("[数据源初始化] 跳过未配置的 AlphaVantageFetcher")

        # 初始化数据源列表
        self._ensure_concurrency_guards()
        with self._fetchers_lock:
            self._fetchers = [
                efinance,
                tencent,
                akshare,
                pytdx,
                baostock,
                yfinance,
                *optional_fetchers,
            ]

            # 按优先级排序（Tushare 如果配置了 Token 且初始化成功，优先级为 0）
            self._fetchers.sort(key=lambda f: f.priority)
            self._refresh_fetcher_indexes_locked()

        # 构建优先级说明
        priority_info = ", ".join(
            [f"{f.name}(P{f.priority})" for f in self._get_fetchers_snapshot()]
        )
        logger.info(
            f"已初始化 {len(self._fetchers)} 个数据源（按优先级）: {priority_info}"
        )

    def add_fetcher(self, fetcher: BaseFetcher) -> None:
        """添加数据源并重新排序"""
        self._ensure_concurrency_guards()
        with self._fetchers_lock:
            self._fetchers.append(fetcher)
            self._fetchers.sort(key=lambda f: f.priority)
            self._refresh_fetcher_indexes_locked()

    def _prepare_ifind_daily_attempt(
        self, raw_stock_code: str, end_date: Optional[str]
    ) -> Optional[Tuple[BaseFetcher, str, str]]:
        """issue #86：iFinD 日线尝试的准备边界（不注册进通用 fetcher 列表）。

        返回 ``(fetcher, 合格身份, 约束后结束日)``；未启用、证券/日历/时间不
        合格时返回 None（在出站前跳过，不消耗健康计数）。只在 Choice profile +
        ``ENABLE_IFIND_MCP`` + 有效配置下创建一次适配器实例。
        """
        import math

        from src.config import get_config

        config = get_config()
        if config.data_source_profile != "choice" or not config.enable_ifind_mcp:
            return None
        endpoint = (getattr(config, "ifind_mcp_endpoint", None) or "").strip()
        token = (getattr(config, "ifind_mcp_token", None) or "").strip()
        timeout = float(getattr(config, "ifind_mcp_timeout_seconds", 0) or 0)
        if not endpoint or not token or not math.isfinite(timeout) or timeout <= 0:
            return None
        from data_provider.ifind_daily_adapter import daily_routing

        routing = daily_routing(raw_stock_code, end_date)
        if routing is None:
            return None
        identity, clamped_end = routing
        self._ensure_concurrency_guards()
        if getattr(self, "_ifind_daily_fetcher", None) is None:
            with self._fetchers_lock:
                if getattr(self, "_ifind_daily_fetcher", None) is None:
                    from data_provider.ifind_daily_adapter import IfindDailyFetcher

                    self._ifind_daily_fetcher = IfindDailyFetcher()
        fetcher = self._ifind_daily_fetcher
        if fetcher is None or not getattr(fetcher, "available", False):
            return None
        return fetcher, identity, clamped_end

    def _prepare_ifind_http_daily_attempt(
        self, raw_stock_code: str, end_date: Optional[str]
    ) -> Optional[Tuple[BaseFetcher, str, str]]:
        """issue #91：标准 HTTP 日线候选的准备边界（与 MCP 准备边界同构）。

        独立启用条件（``ENABLE_IFIND_HTTP_API`` + refresh_token，与 MCP
        凭据互不混用）；证券资格走 ``http_daily_routing``——沪深普通股
        资格段（第十九轮段级方案，逐股白名单已删除；范围外保持原有候选）。
        预置参与范围另受个股深研执行上下文门限（第二十二轮，见调用点）。
        """
        from data_provider.ifind_http_daily_adapter import (
            IfindHttpDailyFetcher,
            http_daily_routing,
            ifind_http_daily_enabled,
        )

        if not ifind_http_daily_enabled():
            return None
        routing = http_daily_routing(raw_stock_code, end_date)
        if routing is None:
            return None
        identity, clamped_end = routing
        self._ensure_concurrency_guards()
        if getattr(self, "_ifind_http_daily_fetcher", None) is None:
            with self._fetchers_lock:
                if getattr(self, "_ifind_http_daily_fetcher", None) is None:
                    self._ifind_http_daily_fetcher = IfindHttpDailyFetcher()
        fetcher = self._ifind_http_daily_fetcher
        if fetcher is None or not getattr(fetcher, "available", False):
            return None
        return fetcher, identity, clamped_end

    def _attempt_preset_daily_source(
        self,
        fetcher: BaseFetcher,
        identity: str,
        start_date: Optional[str],
        clamped_end: str,
        days: int,
        errors: List[str],
        market: str,
        outer_daily_deadline: Optional[float],
        fetchers: Optional[List[BaseFetcher]] = None,
        *,
        has_fallback: bool,
        attempt_label: str,
        fallback_to: Optional[str],
    ) -> Optional[Tuple[pd.DataFrame, str]]:
        """一次 iFinD 预置候选尝试（MCP issue #86 与标准 HTTP issue #91 共用）。

        预算与 fallback 诊断按受约束后的真实候选链计算（issue #94）：约束
        生效时通用链无同源候选，不为幻影 fallback 预留尝试预算，失败诊断
        不把将被跳过的来源报告为 fallback 目标。``fallback_to`` 由调用方
        按真实候选次序显式传入（预置源不在 ``fetchers`` 通用链内，函数内
        无法推断 MCP 失败后的实际下一跳是标准 HTTP 预置尝试——第五轮修正
        此前一律取通用首源的错误标记）。成功返回 ``(df, 源名)``；空/失败
        记录原因后返回 None（不打乱既有候选相对次序）。
        """
        _raise_if_original_control_exhausted(outer_daily_deadline)
        if not self._is_daily_source_available(fetcher, market):
            errors.append(self._daily_source_unavailable_error(fetcher))
            return None
        attempt_start = time.time()
        try:
            logger.info(
                f"[数据源尝试 iFinD] [{fetcher.name}] 获取 {identity} "
                f"{attempt_label}..."
            )
            record_provider_run_started(
                data_type="daily_data",
                provider=fetcher.name,
                operation="get_daily_data",
            )
            with daily_attempt_budget(reserve_fallback=has_fallback):
                df = self._call_fetcher_method(
                    fetcher,
                    "get_daily_data",
                    stock_code=identity,
                    start_date=start_date,
                    end_date=clamped_end,
                    days=days,
                )
            _raise_if_original_control_exhausted(outer_daily_deadline)
            if df is not None and not df.empty:
                duration_ms = int((time.time() - attempt_start) * 1000)
                record_provider_run(
                    data_type="daily_data",
                    provider=fetcher.name,
                    operation="get_daily_data",
                    success=True,
                    latency_ms=duration_ms,
                    record_count=len(df),
                )
                elapsed = time.time() - attempt_start
                logger.info(
                    f"[数据源完成] {identity} 使用 [{fetcher.name}] 获取成功: "
                    f"rows={len(df)}, elapsed={elapsed:.2f}s"
                )
                self._record_daily_source_success(fetcher, market)
                return df, fetcher.name
            duration_ms = int((time.time() - attempt_start) * 1000)
            record_provider_run(
                data_type="daily_data",
                provider=fetcher.name,
                operation="get_daily_data",
                success=False,
                latency_ms=duration_ms,
                error_type="empty",
                error_message="empty result",
                fallback_to=fallback_to,
                record_count=0,
            )
            if df is not None and df.empty:
                self._record_daily_source_success(fetcher, market)
                errors.append(f"[{fetcher.name}] (empty) iFinD 日线返回空窗口")
        except ResearchStopped:
            raise
        except Exception as e:
            _raise_if_original_control_exhausted(outer_daily_deadline)
            error_type, error_reason = summarize_exception(e)
            duration_ms = int((time.time() - attempt_start) * 1000)
            record_provider_run(
                data_type="daily_data",
                provider=fetcher.name,
                operation="get_daily_data",
                success=False,
                latency_ms=duration_ms,
                error_type=error_type,
                error_message=error_reason,
                fallback_to=fallback_to,
            )
            logger.warning(
                f"[数据源失败 iFinD] [{fetcher.name}] {identity}: "
                f"error_type={error_type}, reason={error_reason}"
                + ("，继续既有候选" if has_fallback else "")
            )
            self._record_daily_source_failure(fetcher, market, error_reason)
            errors.append(f"[{fetcher.name}] ({error_type}) {error_reason}")
        return None

    def get_daily_data(
        self,
        stock_code: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        days: int = 30,
        constraint_source: Optional[str] = None,
        *,
        from_stock_window: bool = False,
    ) -> Tuple[pd.DataFrame, str]:
        """
        获取日线数据（自动切换数据源）

        故障切换策略：
        1. 美股指数/美股股票直接路由到 YfinanceFetcher
        2. 其他代码从最高优先级数据源开始尝试
        3. 捕获异常后自动切换到下一个
        4. 记录每个数据源的失败原因
        5. 所有数据源失败后抛出详细异常

        Args:
            stock_code: 股票代码
            start_date: 开始日期
            end_date: 结束日期
            days: 获取天数
            from_stock_window: 仅当前个股共享窗口取数传入，同股罗盘等直接调用不继承授权。
            constraint_source: 来源约束（issue #94）。已采用日线窗口未被替换前，
                换源候选注定被上层跨源整窗一致性保护拒绝；约束生效时只有同名
                数据源（含 MCP 或 HTTP 各自的日线来源名）出站，
                其余候选跳过并在错误摘要中如实记录「未出站」。尝试级预算预留、
                fallback_to / 数据源切换 / 剩余未尝试计数等预算与诊断均按受约束
                后的真实候选链计算，不为被排除候选预留或报告。不改变任何候选
                的相对次序、采纳语义与可用性判定；默认 None 保持原行为。

        Returns:
            Tuple[DataFrame, str]: (数据, 成功的数据源名称)

        Raises:
            DataFetchError: 所有数据源都失败时抛出
        """
        from .us_index_mapping import is_us_index_code, is_us_stock_code
        from src.patches.eastmoney_patch import request_deadline

        # issue #86：资格判定在规范化之前——显式交易所身份（000001.SH 指数 vs
        # 000001.SZ 银行）只有原始输入才保留；ETF/指数/B 股/北交所/港美股/格式
        # 错误不出站、不计供应商故障，继续原路由。
        raw_stock_code = stock_code
        stock_code = normalize_stock_code(stock_code)
        outer_daily_deadline = request_deadline.get()

        fetchers = self._get_fetchers_snapshot()
        errors = []
        request_start = time.time()

        # 快速路径：美股使用专用数据源路由；港股先过滤不支持港股日线的数据源
        #   - 配置长桥凭据后: Longbridge 为首选, YFinance/AkShare 兜底
        #   - 未配置长桥:     YFinance 为首选（美股）, 通用 fetcher 循环（港股）
        #   - 美股指数:       始终 YFinance 为首选（Longbridge 不提供指数K线）
        is_us_index = is_us_index_code(stock_code)
        is_us = is_us_index or is_us_stock_code(stock_code)
        is_hk = (not is_us) and _is_hk_market(stock_code)
        market = "us" if is_us else "hk" if is_hk else "cn"
        if constraint_source and market != "cn":
            # 来源约束只服务于 A 股已采用窗口的扩窗需求；不适用市场显式失败
            # 而不是静默忽略约束，避免语义含混的出站。
            raise DataFetchError(
                f"{stock_code} 获取失败: 来源约束 [{constraint_source}] 不适用于该市场路由"
            )
        if is_hk:
            fetchers = self._filter_daily_fetchers_for_market(fetchers, "hk")
        fetchers = self._filter_fetchers_by_capability(
            fetchers, capability="daily_data"
        )
        if constraint_source:
            logger.info(
                "[数据源约束] %s: 仅尝试同源候选 [%s]，其余数据源不再出站"
                "（已采用窗口的扩窗需求只能采纳同源整窗候选）",
                stock_code, constraint_source,
            )
        total_fetchers = len(fetchers)

        if total_fetchers == 0:
            market_label = (
                "美股指数"
                if is_us_index
                else "美股"
                if is_us
                else "港股"
                if is_hk
                else "A股"
            )
            error_summary = f"{market_label} {stock_code} 获取失败:\n暂无可用数据源"
            logger.error(f"[数据源终止] {stock_code} 获取失败: {error_summary}")
            raise DataFetchError(error_summary)

        # 美股（含美股指数）使用专用路由；港股走下方通用数据源循环
        # Failover chain: Finnhub(P2) -> AlphaVantage(P3) -> Yfinance(P4) -> Longbridge(P5)
        # When Longbridge preferred: Longbridge -> Finnhub -> AlphaVantage -> Yfinance
        if is_us:
            prefer_lb = (
                self._longbridge_preferred(capability="daily_data") and not is_us_index
            )
            if is_us_index:
                # 指数始终 YFinance 首选（Longbridge 不提供指数K线）
                source_order = ["YfinanceFetcher", "FinnhubFetcher"]
            elif prefer_lb:
                source_order = [
                    "LongbridgeFetcher",
                    "FinnhubFetcher",
                    "AlphaVantageFetcher",
                    "YfinanceFetcher",
                ]
            else:
                source_order = [
                    "FinnhubFetcher",
                    "AlphaVantageFetcher",
                    "YfinanceFetcher",
                    "LongbridgeFetcher",
                ]
            market_label = "美股指数" if is_us_index else "美股"

            for order_index, src_name in enumerate(source_order):
                if _daily_budget_exhausted(outer_daily_deadline):
                    errors.append(
                        f"[budget] 外层预算已耗尽，剩余 {len(source_order) - order_index} 个数据源未尝试"
                    )
                    logger.warning("[数据源终止] %s: 外层预算已耗尽，停止剩余数据源尝试", stock_code)
                    break
                fallback_to = (
                    source_order[order_index + 1]
                    if order_index + 1 < len(source_order)
                    else None
                )
                for attempt, fetcher in enumerate(fetchers, start=1):
                    if fetcher.name != src_name:
                        continue
                    if not self._is_daily_source_available(fetcher, market):
                        errors.append(self._daily_source_unavailable_error(fetcher))
                        break
                    attempt_start = time.time()
                    try:
                        role = "首选" if src_name == source_order[0] else "兜底"
                        logger.info(
                            f"[数据源尝试 {attempt}/{total_fetchers}] [{fetcher.name}] "
                            f"{market_label} {stock_code} {role}路由..."
                        )
                        record_provider_run_started(
                            data_type="daily_data",
                            provider=fetcher.name,
                            operation="get_daily_data",
                        )
                        with daily_attempt_budget(order_index + 1 < len(source_order)):
                            df = self._call_fetcher_method(
                                fetcher,
                                "get_daily_data",
                                stock_code=stock_code,
                                start_date=start_date,
                                end_date=end_date,
                                days=days,
                            )
                        if df is not None and not df.empty:
                            duration_ms = int((time.time() - attempt_start) * 1000)
                            record_provider_run(
                                data_type="daily_data",
                                provider=fetcher.name,
                                operation="get_daily_data",
                                success=True,
                                latency_ms=duration_ms,
                                record_count=len(df),
                            )
                            elapsed = time.time() - request_start
                            logger.info(
                                f"[数据源完成] {stock_code} 使用 [{fetcher.name}] 获取成功: "
                                f"rows={len(df)}, elapsed={elapsed:.2f}s"
                            )
                            self._record_daily_source_success(fetcher, market)
                            return df, fetcher.name
                        duration_ms = int((time.time() - attempt_start) * 1000)
                        record_provider_run(
                            data_type="daily_data",
                            provider=fetcher.name,
                            operation="get_daily_data",
                            success=False,
                            latency_ms=duration_ms,
                            error_type="empty",
                            error_message="empty result",
                            fallback_to=fallback_to,
                            record_count=0,
                        )
                        if df is not None and df.empty:
                            self._record_daily_source_success(fetcher, market)
                    except ResearchStopped:
                        raise
                    except Exception as e:
                        error_type, error_reason = summarize_exception(e)
                        error_msg = f"[{fetcher.name}] ({error_type}) {error_reason}"
                        duration_ms = int((time.time() - attempt_start) * 1000)
                        record_provider_run(
                            data_type="daily_data",
                            provider=fetcher.name,
                            operation="get_daily_data",
                            success=False,
                            latency_ms=duration_ms,
                            error_type=error_type,
                            error_message=error_reason,
                            fallback_to=fallback_to,
                        )
                        logger.warning(
                            f"[数据源失败 {attempt}/{total_fetchers}] [{fetcher.name}] {stock_code}: "
                            f"error_type={error_type}, reason={error_reason}"
                        )
                        self._record_daily_source_failure(fetcher, market, error_reason)
                        errors.append(error_msg)
                    break

            error_summary = f"{market_label} {stock_code} 获取失败:\n" + "\n".join(
                errors
            )
            elapsed = time.time() - request_start
            logger.error(
                f"[数据源终止] {stock_code} 获取失败: elapsed={elapsed:.2f}s\n{error_summary}"
            )
            raise DataFetchError(error_summary)

        # 日线专用授权不改变财务等深研入口。先过滤固定来源，再按策略排序，
        # 让实际出站、整窗扩展和失败诊断共同使用同一候选顺序。
        from .ifind_http_daily_adapter import http_preset_scope_active
        from src.config import get_config
        from src.services.history_loader import ordinary_http_daily_scope

        presets: List[Tuple[BaseFetcher, str, str]] = []
        if market == "cn" and (
            not constraint_source or constraint_source == "IfindDailyFetcher"
        ):
            mcp_daily = self._prepare_ifind_daily_attempt(raw_stock_code, end_date)
            if mcp_daily is not None:
                presets.append(mcp_daily)
        if (
            market == "cn"
            and (not constraint_source or constraint_source == "IfindHttpDailyFetcher")
            and (http_preset_scope_active() or (from_stock_window and ordinary_http_daily_scope(raw_stock_code)))
        ):
            http_daily = self._prepare_ifind_http_daily_attempt(raw_stock_code, end_date)
            if http_daily is not None:
                presets.append(http_daily)
                if getattr(get_config(), "ifind_http_daily_first", False):
                    presets.reverse()

        for index, (preset, identity, clamped_end) in enumerate(presets):
            # 诊断只读熔断状态，不消耗 HALF_OPEN 探测名额。
            next_source = next(
                (candidate.name for candidate, _, _ in presets[index + 1:]
                 if self._daily_source_health.peek_available(self._daily_health_key(candidate, market))),
                fetchers[0].name if fetchers and not constraint_source else None,
            )
            prefix = "标准 HTTP " if preset.name == "IfindHttpDailyFetcher" else ""
            adopted = self._attempt_preset_daily_source(
                preset, identity, start_date, clamped_end, days, errors, market,
                outer_daily_deadline, fetchers=fetchers, has_fallback=next_source is not None,
                attempt_label=f"{prefix}现金分红前复权日线（窗口截止 {clamped_end}）",
                fallback_to=next_source,
            )
            if adopted is not None:
                return adopted

        # issue #94：预算与 fallback 诊断按受约束后的真实候选链计算——被约束
        # 排除的候选不出站，不应获得预留预算、被报告为 fallback 目标，也不
        # 计入「未尝试」剩余数。无约束时两式与原始列表逐位等价，行为不变。
        def _next_eligible_name(after_index: int) -> Optional[str]:
            for candidate in fetchers[after_index + 1:]:
                if not constraint_source or candidate.name == constraint_source:
                    return candidate.name
            return None

        def _remaining_eligible_count(from_index: int) -> int:
            return sum(
                1 for candidate in fetchers[from_index:]
                if not constraint_source or candidate.name == constraint_source
            )

        for attempt, fetcher in enumerate(fetchers, start=1):
            if constraint_source and fetcher.name != constraint_source:
                # issue #94：换源候选注定被上层跨源整窗一致性保护拒绝，不出站；
                # 如实记录跳过原因，不冒充供应商故障。
                errors.append(
                    f"[skip] [{fetcher.name}] 受来源约束跳过（仅尝试 {constraint_source}），未出站"
                )
                continue
            if _daily_budget_exhausted(outer_daily_deadline):
                errors.append(
                    f"[budget] 外层预算已耗尽，剩余 {_remaining_eligible_count(attempt - 1)} 个数据源未尝试"
                )
                logger.warning("[数据源终止] %s: 外层预算已耗尽，停止剩余数据源尝试", stock_code)
                break
            if not self._is_daily_source_available(fetcher, market):
                errors.append(self._daily_source_unavailable_error(fetcher))
                continue
            attempt_start = time.time()
            fallback_to = _next_eligible_name(attempt - 1)
            try:
                logger.info(
                    f"[数据源尝试 {attempt}/{total_fetchers}] [{fetcher.name}] 获取 {stock_code}..."
                )
                record_provider_run_started(
                    data_type="daily_data",
                    provider=fetcher.name,
                    operation="get_daily_data",
                )
                with daily_attempt_budget(fallback_to is not None):
                    df = self._call_fetcher_method(
                        fetcher,
                        "get_daily_data",
                        stock_code=stock_code,
                        start_date=start_date,
                        end_date=end_date,
                        days=days,
                    )

                if df is not None and not df.empty:
                    duration_ms = int((time.time() - attempt_start) * 1000)
                    record_provider_run(
                        data_type="daily_data",
                        provider=fetcher.name,
                        operation="get_daily_data",
                        success=True,
                        latency_ms=duration_ms,
                        record_count=len(df),
                    )
                    elapsed = time.time() - request_start
                    logger.info(
                        f"[数据源完成] {stock_code} 使用 [{fetcher.name}] 获取成功: "
                        f"rows={len(df)}, elapsed={elapsed:.2f}s"
                    )
                    self._record_daily_source_success(fetcher, market)
                    return df, fetcher.name
                duration_ms = int((time.time() - attempt_start) * 1000)
                record_provider_run(
                    data_type="daily_data",
                    provider=fetcher.name,
                    operation="get_daily_data",
                    success=False,
                    latency_ms=duration_ms,
                    error_type="empty",
                    error_message="empty result",
                    fallback_to=fallback_to,
                    record_count=0,
                )
                if df is not None and df.empty:
                    self._record_daily_source_success(fetcher, market)

            except ResearchStopped:
                raise
            except Exception as e:
                error_type, error_reason = summarize_exception(e)
                error_msg = f"[{fetcher.name}] ({error_type}) {error_reason}"
                duration_ms = int((time.time() - attempt_start) * 1000)
                record_provider_run(
                    data_type="daily_data",
                    provider=fetcher.name,
                    operation="get_daily_data",
                    success=False,
                    latency_ms=duration_ms,
                    error_type=error_type,
                    error_message=error_reason,
                    fallback_to=fallback_to,
                )
                logger.warning(
                    f"[数据源失败 {attempt}/{total_fetchers}] [{fetcher.name}] {stock_code}: "
                    f"error_type={error_type}, reason={error_reason}"
                )
                self._record_daily_source_failure(fetcher, market, error_reason)
                errors.append(error_msg)
                if fallback_to:
                    logger.info(
                        f"[数据源切换] {stock_code}: [{fetcher.name}] -> [{fallback_to}]"
                    )
                # 继续尝试下一个数据源
                continue

        # 所有数据源都失败
        error_summary = f"所有数据源获取 {stock_code} 失败:\n" + "\n".join(errors)
        elapsed = time.time() - request_start
        logger.error(
            f"[数据源终止] {stock_code} 获取失败: elapsed={elapsed:.2f}s\n{error_summary}"
        )
        raise DataFetchError(error_summary)

    @property
    def available_fetchers(self) -> List[str]:
        """返回可用数据源名称列表"""
        return [f.name for f in self._get_fetchers_snapshot()]

    def prefetch_realtime_quotes(self, stock_codes: List[str]) -> int:
        """
        批量预取实时行情数据（在分析开始前调用）

        策略：
        1. 检查优先级中是否包含全量拉取数据源（efinance/akshare_em）
        2. 如果不包含，跳过预取（新浪/腾讯是单股票查询，无需预取）
        3. 如果自选股数量 >= 5 且使用全量数据源，则预取填充缓存

        这样做的好处：
        - 使用新浪/腾讯时：每只股票独立查询，无全量拉取问题
        - 使用 efinance/东财时：预取一次，后续缓存命中

        Args:
            stock_codes: 待分析的股票代码列表

        Returns:
            预取的股票数量（0 表示跳过预取）
        """
        # Normalize all codes
        stock_codes = [normalize_stock_code(c) for c in stock_codes]

        from src.config import get_config

        config = get_config()

        # Issue #455: PREFETCH_REALTIME_QUOTES=false 可禁用预取，避免全市场拉取
        if not getattr(config, "prefetch_realtime_quotes", True):
            logger.debug(
                "[预取] component=realtime_prefetch action=skip reason=disabled"
            )
            return 0

        # 如果实时行情被禁用，跳过预取
        if not config.enable_realtime_quote:
            logger.debug(
                "[预取] component=realtime_prefetch action=skip reason=realtime_quote_disabled"
            )
            return 0

        # 检查优先级中是否包含全量拉取数据源
        # 注意：新增全量接口（如 tushare_realtime）时需同步更新此列表
        # 全量接口特征：一次 API 调用拉取全市场 5000+ 股票数据
        priority = config.realtime_source_priority.lower()
        bulk_sources = ["efinance", "akshare_em", "tushare"]  # 全量接口列表

        # 如果优先级中前两个都不是全量数据源，跳过预取
        # 因为新浪/腾讯是单股票查询，不需要预取
        priority_list = [s.strip() for s in priority.split(",")]
        first_bulk_source_index = None
        for i, source in enumerate(priority_list):
            if source in bulk_sources:
                first_bulk_source_index = i
                break

        # 如果没有全量数据源，或者全量数据源排在第 3 位之后，跳过预取
        if first_bulk_source_index is None or first_bulk_source_index >= 2:
            logger.info(
                "[预取] component=realtime_prefetch action=skip reason=no_early_bulk_source priority=%s",
                priority,
            )
            return 0

        # 如果股票数量少于 5 个，不进行批量预取（逐个查询更高效）
        if len(stock_codes) < 5:
            logger.info(
                "[预取] component=realtime_prefetch action=skip reason=small_batch "
                "stock_count=%d threshold=5 bulk_source=%s",
                len(stock_codes),
                priority_list[first_bulk_source_index],
            )
            return 0

        bulk_source = priority_list[first_bulk_source_index]
        logger.info(
            "[预取] component=realtime_prefetch action=start stock_count=%d bulk_source=%s first_code=%s",
            len(stock_codes),
            bulk_source,
            stock_codes[0],
        )

        # 尝试通过 efinance 或 akshare 预取
        # 只需要调用一次 get_realtime_quote，缓存机制会自动拉取全市场数据
        try:
            # 用第一只股票触发全量拉取
            first_code = stock_codes[0]
            quote = self.get_realtime_quote(first_code)

            if quote:
                logger.info(
                    "[预取] component=realtime_prefetch action=complete status=success "
                    "stock_count=%d bulk_source=%s",
                    len(stock_codes),
                    bulk_source,
                )
                return len(stock_codes)
            else:
                logger.warning(
                    "[预取] component=realtime_prefetch action=complete status=failed "
                    "stock_count=%d bulk_source=%s fallback=per_stock",
                    len(stock_codes),
                    bulk_source,
                )
                return 0

        except Exception as e:
            logger.error(
                "[预取] component=realtime_prefetch action=complete status=error "
                "stock_count=%d bulk_source=%s error=%s",
                len(stock_codes),
                bulk_source,
                e,
            )
            return 0

    @staticmethod
    def _utc_now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _parse_realtime_timestamp(value: Any) -> Optional[datetime]:
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            parsed = value
        else:
            text = str(value).strip()
            if not text:
                return None
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError:
                return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _realtime_fetcher_token(fetcher_name: str, **kw) -> str:
        if fetcher_name == "AkshareFetcher" and kw.get("source") == "hk":
            return "akshare_hk"
        mapping = {
            "LongbridgeFetcher": "longbridge",
            "YfinanceFetcher": "yfinance",
            "AkshareFetcher": "akshare",
            "FinnhubFetcher": "finnhub",
            "AlphaVantageFetcher": "alphavantage",
            "EfinanceFetcher": "efinance",
            "TushareFetcher": "tushare",
        }
        return mapping.get(fetcher_name, fetcher_name.replace("Fetcher", "").lower())

    def _enrich_realtime_quote(
        self,
        quote,
        *,
        fallback_from: Optional[str] = None,
        realtime_cache_ttl: Optional[int] = None,
    ):
        """Attach runtime metadata without inventing provider-side timestamps."""
        if quote is None:
            return None

        fetched_at = self._utc_now_iso()
        setattr(quote, "fetched_at", fetched_at)
        if fallback_from:
            setattr(quote, "fallback_from", str(fallback_from))

        provider_dt = self._parse_realtime_timestamp(
            getattr(quote, "provider_timestamp", None)
        )
        if provider_dt is None:
            setattr(quote, "provider_timestamp", None)
            setattr(quote, "stale_seconds", None)
            setattr(quote, "is_stale", None)
            from data_provider.realtime_types import quote_field_records
            quote.field_meta = quote_field_records(quote)
            return quote

        setattr(quote, "provider_timestamp", provider_dt.isoformat())
        fetched_dt = self._parse_realtime_timestamp(fetched_at) or datetime.now(
            timezone.utc
        )
        stale_seconds = max(0, int((fetched_dt - provider_dt).total_seconds()))
        ttl = realtime_cache_ttl if realtime_cache_ttl is not None else 600
        setattr(quote, "stale_seconds", stale_seconds)
        setattr(quote, "is_stale", stale_seconds > int(ttl))
        from data_provider.realtime_types import quote_field_records, QUOTE_ANCHOR_FIELDS
        from data_provider.cross_source_validator import adopted_field_record, reading_from_field_record
        records = quote_field_records(quote)
        for field, record in records.items():
            observed = self._parse_realtime_timestamp(record.get("observed_at"))
            if observed is not None:
                record["is_stale"] = (fetched_dt - observed).total_seconds() > int(ttl)
                # 锚点字段经资格投影重算 rule_eligible；补充字段（量比/换手/振幅）
                # 无锚点语义，只如实更新 is_stale，保留采纳时的来源与时间（issue #93）。
                if field in QUOTE_ANCHOR_FIELDS:
                    reading = reading_from_field_record(record.get("value"), record)
                    if reading is not None:
                        records[field] = adopted_field_record(field, reading, selection_reason=record.get("selection_reason", "primary"), previous_record=record)
        quote.field_meta = records
        return quote

    def get_realtime_quote(self, stock_code: str, *, log_final_failure: bool = True):
        """
        获取实时行情数据（自动故障切换）

        故障切换策略（按配置的优先级）：
        1. 美股：使用 YfinanceFetcher.get_realtime_quote()
        2. EfinanceFetcher.get_realtime_quote()
        3. AkshareFetcher.get_realtime_quote(source="em")  - 东财
        4. AkshareFetcher.get_realtime_quote(source="sina") - 新浪
        5. AkshareFetcher.get_realtime_quote(source="tencent") - 腾讯
        6. 返回 None（降级兜底）

        Args:
            stock_code: 股票代码
            log_final_failure: Whether to emit the final "all sources failed"
                summary log when no realtime quote is available.

        Returns:
            UnifiedRealtimeQuote 对象，所有数据源都失败则返回 None
        """
        raw_stock_code = (stock_code or "").strip()
        # Normalize code (strip SH/SZ prefix etc.)
        stock_code = normalize_stock_code(stock_code)

        from .akshare_fetcher import _is_us_code
        from .us_index_mapping import is_us_index_code
        from src.config import get_config

        config = get_config()

        # 如果实时行情功能被禁用，直接返回 None
        if not config.enable_realtime_quote:
            logger.debug(f"[实时行情] 功能已禁用，跳过 {stock_code}")
            return None

        # ----------------------------------------------------------
        # 美股 (指数 + 个股) / 港股 — 专用双源路由
        #   配置长桥后: Longbridge 首选, YFinance/AkShare 补充
        #   未配置长桥: YFinance/AkShare 首选, Longbridge 补充
        #   美股指数:   始终 YFinance 首选（Longbridge 不提供指数行情）
        # ----------------------------------------------------------
        is_us_index = is_us_index_code(stock_code)
        is_us = is_us_index or _is_us_code(stock_code)
        is_hk = (not is_us) and _is_hk_market(stock_code)

        if is_us or is_hk:
            prefer_lb = self._longbridge_preferred() and not is_us_index
            if is_us:
                primary_src = "LongbridgeFetcher" if prefer_lb else "YfinanceFetcher"
                secondary_src = "YfinanceFetcher" if prefer_lb else "LongbridgeFetcher"
                market_label = "美股指数" if is_us_index else "美股"
                primary_kw: dict[str, Any] = {}
                secondary_kw: dict[str, Any] = {}
            else:
                primary_src = "LongbridgeFetcher" if prefer_lb else "AkshareFetcher"
                secondary_src = "AkshareFetcher" if prefer_lb else "LongbridgeFetcher"
                market_label = "港股"
                primary_kw = {"source": "hk"} if primary_src == "AkshareFetcher" else {}
                secondary_kw = (
                    {"source": "hk"} if secondary_src == "AkshareFetcher" else {}
                )

            primary_token = self._realtime_fetcher_token(primary_src, **primary_kw)
            primary_quote = self._try_fetcher_quote(
                stock_code, primary_src, **primary_kw
            )
            fallback_from = primary_token if primary_quote is None else None
            if primary_quote is not None:
                logger.info(
                    f"[实时行情] {market_label} {stock_code} 成功获取 (来源: {primary_src})"
                )
            primary_quote = self._supplement_quote(
                stock_code,
                primary_quote,
                secondary_src,
                **secondary_kw,
            )
            # 美股个股（非指数）尝试从 Finnhub/AlphaVantage 补充缺失字段
            if is_us and not is_us_index and primary_quote is not None:
                for extra_src in ["FinnhubFetcher", "AlphaVantageFetcher"]:
                    primary_quote = self._supplement_quote(
                        stock_code,
                        primary_quote,
                        extra_src,
                    )
            if primary_quote is not None:
                return self._enrich_realtime_quote(
                    primary_quote,
                    fallback_from=fallback_from,
                    realtime_cache_ttl=getattr(config, "realtime_cache_ttl", None),
                )
            if log_final_failure:
                logger.info(f"[实时行情] {market_label} {stock_code} 无可用数据源")
            return None

        # 获取配置的数据源优先级
        source_priority = [
            source.strip().lower()
            for source in config.realtime_source_priority.split(",")
            if source.strip()
        ]

        errors = []
        failed_sources: List[str] = []
        # primary_quote holds the first successful result; we may supplement
        # missing fields (volume_ratio, turnover_rate, etc.) from later sources.
        primary_quote = None
        primary_fallback_from: Optional[str] = None

        for source_index, source in enumerate(source_priority):
            attempt_start = time.time()
            fallback_to = (
                source_priority[source_index + 1]
                if source_index + 1 < len(source_priority)
                else None
            )
            fetcher = None
            try:
                quote = None

                if source == "efinance":
                    fetcher = self._get_fetcher_by_name(
                        "EfinanceFetcher", capability="realtime_quote"
                    )
                    if fetcher is not None and hasattr(fetcher, "get_realtime_quote"):
                        record_provider_run_started(
                            data_type="realtime_quote",
                            provider=fetcher.name,
                            operation="get_realtime_quote",
                        )
                        quote = self._call_fetcher_method(
                            fetcher, "get_realtime_quote", stock_code
                        )

                elif source == "akshare_em":
                    fetcher = self._get_fetcher_by_name(
                        "AkshareFetcher", capability="realtime_quote"
                    )
                    if fetcher is not None and hasattr(fetcher, "get_realtime_quote"):
                        record_provider_run_started(
                            data_type="realtime_quote",
                            provider=fetcher.name,
                            operation="get_realtime_quote",
                        )
                        quote = self._call_fetcher_method(
                            fetcher, "get_realtime_quote", stock_code, source="em"
                        )

                elif source == "akshare_sina":
                    fetcher = self._get_fetcher_by_name(
                        "AkshareFetcher", capability="realtime_quote"
                    )
                    if fetcher is not None and hasattr(fetcher, "get_realtime_quote"):
                        record_provider_run_started(
                            data_type="realtime_quote",
                            provider=fetcher.name,
                            operation="get_realtime_quote",
                        )
                        quote = self._call_fetcher_method(
                            fetcher, "get_realtime_quote", stock_code, source="sina"
                        )

                elif source in ("tencent", "akshare_qq"):
                    fetcher = self._get_fetcher_by_name(
                        "AkshareFetcher", capability="realtime_quote"
                    )
                    if fetcher is not None and hasattr(fetcher, "get_realtime_quote"):
                        record_provider_run_started(
                            data_type="realtime_quote",
                            provider=fetcher.name,
                            operation="get_realtime_quote",
                        )
                        quote = self._call_fetcher_method(
                            fetcher, "get_realtime_quote", stock_code, source="tencent"
                        )

                elif source == "tushare":
                    fetcher = self._get_fetcher_by_name(
                        "TushareFetcher", capability="realtime_quote"
                    )
                    if fetcher is not None and hasattr(fetcher, "get_realtime_quote"):
                        record_provider_run_started(
                            data_type="realtime_quote",
                            provider=fetcher.name,
                            operation="get_realtime_quote",
                        )
                        quote = self._call_fetcher_method(
                            fetcher, "get_realtime_quote", raw_stock_code or stock_code
                        )

                provider_name = fetcher.name if fetcher is not None else source

                # 可确认的 NaN/±inf 标量在采纳判断前按缺失处理（price=+inf
                # 能通过 price>0，必须在 has_basic_data 之前清理，issue #93
                # 契约）；确有非法字段时返回副本，fetcher 持有的原引用不被改。
                if quote is not None:
                    quote = sanitize_non_finite_quote_scalars(quote)
                if quote is not None:
                    # Issue #169 复审：未准入的供应商量比在补源判据与合并
                    # 之前按缺失处理（主源不早停、补充不入锚），锚点价格
                    # 与其余事实经副本保留。
                    quote = strip_rejected_volume_ratio(quote, market="cn")
                if quote is not None and quote.has_basic_data():
                    record_provider_run(
                        data_type="realtime_quote",
                        provider=provider_name,
                        operation="get_realtime_quote",
                        success=True,
                        latency_ms=int((time.time() - attempt_start) * 1000),
                        fallback_to=fallback_to
                        if primary_quote is None and self._quote_needs_supplement(quote)
                        else None,
                        record_count=1,
                    )
                    if primary_quote is None:
                        # First successful source becomes primary
                        primary_quote = quote
                        primary_fallback_from = (
                            failed_sources[0] if failed_sources else None
                        )
                        logger.info(
                            f"[实时行情] {stock_code} 成功获取 (来源: {source})"
                        )
                        # If all key supplementary fields are present, return early
                        if not self._quote_needs_supplement(primary_quote):
                            return self._enrich_realtime_quote(
                                primary_quote,
                                fallback_from=primary_fallback_from,
                                realtime_cache_ttl=getattr(
                                    config, "realtime_cache_ttl", None
                                ),
                            )
                        # Otherwise, continue to try later sources for missing fields
                        logger.debug(
                            f"[实时行情] {stock_code} 部分字段缺失，尝试从后续数据源补充"
                        )
                    else:
                        # Supplement missing fields entry-by-entry, bounded by the
                        # configured priority list (each list entry is dispatched
                        # at most once per call; duplicates in a custom order are
                        # each attempted as configured). Only still-missing
                        # qualified fields are filled; an entry with nothing
                        # adoptable neither blocks later fallback entries nor
                        # leaves records behind (the default order keeps Eastmoney
                        # last, issue #93 review round 4). Stop as soon as all
                        # key fields are filled.
                        merged = self._merge_quote_fields(primary_quote, quote)
                        if merged:
                            logger.info(
                                f"[实时行情] {stock_code} 从 {source} 补充了缺失字段: {merged}"
                            )
                        # Stop supplementing once all key fields are filled
                        if not self._quote_needs_supplement(primary_quote):
                            break
                else:
                    record_provider_run(
                        data_type="realtime_quote",
                        provider=provider_name,
                        operation="get_realtime_quote",
                        success=False,
                        latency_ms=int((time.time() - attempt_start) * 1000),
                        error_type="empty",
                        error_message="empty or incomplete quote",
                        fallback_to=fallback_to,
                        record_count=0,
                    )
                    if primary_quote is None:
                        failed_sources.append(source)

            except ResearchStopped:
                if primary_quote is not None:
                    break
                raise
            except Exception as e:
                error_msg = f"[{source}] 失败: {str(e)}"
                error_type, error_reason = summarize_exception(e)
                record_provider_run(
                    data_type="realtime_quote",
                    provider=getattr(fetcher, "name", source),
                    operation="get_realtime_quote",
                    success=False,
                    latency_ms=int((time.time() - attempt_start) * 1000),
                    error_type=error_type,
                    error_message=error_reason,
                    fallback_to=fallback_to,
                )
                logger.info(
                    f"[实时行情] {stock_code} {error_msg}，继续尝试下一个数据源"
                )
                errors.append(error_msg)
                if primary_quote is None:
                    failed_sources.append(source)
                continue

        # Return primary even if some fields are still missing
        if primary_quote is not None:
            return self._enrich_realtime_quote(
                primary_quote,
                fallback_from=primary_fallback_from,
                realtime_cache_ttl=getattr(config, "realtime_cache_ttl", None),
            )

        # 所有数据源都失败，返回 None（降级兜底）
        if log_final_failure:
            if errors:
                logger.info(
                    f"[实时行情] {stock_code} 所有数据源均失败: {'; '.join(errors)}"
                )
            else:
                logger.info(f"[实时行情] {stock_code} 无可用数据源")

        return None

    # Fields worth supplementing from secondary sources when the primary
    # source returns None for them. Ordered by importance.
    _SUPPLEMENT_FIELDS = [
        "volume_ratio",
        "turnover_rate",
        "pe_ratio",
        "pb_ratio",
        "total_mv",
        "circ_mv",
        "amplitude",
    ]

    @classmethod
    def _quote_needs_supplement(cls, quote) -> bool:
        """Check if any key supplementary field is still None."""
        for f in cls._SUPPLEMENT_FIELDS:
            if getattr(quote, f, None) is None:
                return True
        return False

    @classmethod
    def _merge_quote_fields(cls, primary, secondary) -> list[Any]:
        """
        Copy non-None fields from *secondary* into *primary* where
        *primary* has None. Returns list of field names that were filled.

        锚点字段经 rule_eligible 资格门控；量比/换手/振幅等非锚点补充字段
        与锚点同契约拒绝已知过期源，并在采纳时写入自身来源与时间的字段
        记录（issue #93：禁止过期数据冒充有效值、逐字段可核实来源）。
        """
        filled = []
        import math

        from data_provider.realtime_types import quote_field_records, QUOTE_SUPPLEMENT_FIELD_UNITS
        primary.field_meta = quote_field_records(primary)
        secondary_meta = quote_field_records(secondary)
        known_currencies = {record.get("currency") for key, record in primary.field_meta.items() if key in {"current_price", "total_mv", "circ_mv"} and record.get("currency")}
        if getattr(primary, "currency", None):
            known_currencies.add(primary.currency)
        from src.config import get_config

        ttl_config = getattr(get_config(), "realtime_cache_ttl", None)
        ttl = int(ttl_config) if ttl_config is not None else 600
        secondary_source = getattr(secondary.source, "value", None) or str(getattr(secondary, "source", "unknown"))
        for f in cls._SUPPLEMENT_FIELDS:
            if getattr(primary, f, None) is None:
                val = getattr(secondary, f, None)
                if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                    continue  # None/bool/非有限值不采纳、不留记录（与锚点 invalid_value 同契约）
                is_anchor = f in {"pe_ratio", "pb_ratio", "total_mv", "circ_mv"}
                record: Optional[Dict[str, Any]] = None
                if is_anchor:
                    if not (secondary_meta.get(f) or {}).get("rule_eligible"):
                        continue
                    if f in secondary_meta:
                        record = {**secondary_meta[f], "selection_reason": "quote_supplement"}
                else:
                    # 非锚点补充字段：与锚点同契约拒绝时间不合格源（已知过期或
                    # 未来值），时间未知不判定不合格、由记录如实披露。
                    staleness = cls._supplement_source_staleness(secondary, ttl)
                    if staleness is True:
                        continue
                    record = {
                        "field": f,
                        "value": val,
                        "source": secondary_source,
                        "unit": QUOTE_SUPPLEMENT_FIELD_UNITS[f],
                        "observed_at": getattr(secondary, "provider_timestamp", None),
                        "fetched_at": getattr(secondary, "fetched_at", None),
                        "is_stale": False if staleness is False else None,
                        "selection_reason": "quote_supplement",
                    }
                if f in {"total_mv", "circ_mv"} and known_currencies and known_currencies != {(secondary_meta.get(f) or {}).get("currency")}:
                    continue
                setattr(primary, f, val)
                if record is not None:
                    primary.field_meta[f] = record
                filled.append(f)
        return filled

    @staticmethod
    def _valuation_anchor_records(quote_payload: Any) -> Dict[str, Dict[str, Any]]:
        """估值块只承载金融锚点字段记录（issue #93 复审问题 1）。

        量比/换手/振幅等非锚点行情记录进入 ``_build_fundamental_block`` 会被
        按 pe/pb/市值语义重建并误标 unit_incompatible/rule_eligible=False，
        污染 valuation.field_meta 与下游 financial_quality；按锚点集合过滤。
        """
        from data_provider.realtime_types import quote_field_records, QUOTE_ANCHOR_FIELDS
        records = quote_field_records(quote_payload)
        return {key: records[key] for key in QUOTE_ANCHOR_FIELDS if key in records}

    @staticmethod
    def _supplement_source_staleness(quote: Any, ttl: int) -> Optional[bool]:
        """补充源的时间资格：True=已知不合格（过期或未来值）；False=已知新鲜；None=时间未知。

        显式 ``is_stale=True``、可解析 provider_timestamp 超过 TTL 或晚于当前
        时间均视为不合格（与锚点 stale/time_in_future 同契约）；时间未知不判定
        不合格（由字段记录如实披露 observed_at=None）。
        """
        if getattr(quote, "is_stale", None) is True:
            return True
        observed = DataFetcherManager._parse_realtime_timestamp(
            getattr(quote, "provider_timestamp", None)
        )
        if observed is None:
            return None
        now = datetime.now(timezone.utc)
        age = (now - observed).total_seconds()
        return age < 0 or age > int(ttl)

    def _longbridge_preferred(self, capability: str = "realtime_quote") -> bool:
        """Return True when Longbridge keys are configured and available.

        When True, non-A-share routing (US & HK) uses Longbridge as the
        primary data source with Yfinance/AkShare as fallback.
        """
        return (
            self._get_fetcher_by_name(
                "LongbridgeFetcher",
                capability=capability,
            )
            is not None
        )

    def _try_fetcher_quote(self, stock_code: str, fetcher_name: str, **kw):
        """Try to get a realtime quote from a named fetcher; returns quote or None."""
        fetcher = self._get_fetcher_by_name(fetcher_name, capability="realtime_quote")
        if fetcher is None or not hasattr(fetcher, "get_realtime_quote"):
            record_provider_run(
                data_type="realtime_quote",
                provider=fetcher_name,
                operation="get_realtime_quote",
                success=False,
                error_type="unavailable",
                error_message="fetcher unavailable",
            )
            return None
        attempt_start = time.time()
        try:
            record_provider_run_started(
                data_type="realtime_quote",
                provider=fetcher.name,
                operation="get_realtime_quote",
            )
            q = self._call_fetcher_method(
                fetcher, "get_realtime_quote", stock_code, **kw
            )
            # 与 A 股循环同契约：异常数值标量先按缺失处理再判基本可用性，
            # 确有非法字段时采纳副本、不改 fetcher 持有的原引用。
            if q is not None:
                q = sanitize_non_finite_quote_scalars(q)
            if q is not None and q.has_basic_data():
                record_provider_run(
                    data_type="realtime_quote",
                    provider=fetcher.name,
                    operation="get_realtime_quote",
                    success=True,
                    latency_ms=int((time.time() - attempt_start) * 1000),
                    record_count=1,
                )
                return q
            record_provider_run(
                data_type="realtime_quote",
                provider=fetcher.name,
                operation="get_realtime_quote",
                success=False,
                latency_ms=int((time.time() - attempt_start) * 1000),
                error_type="empty",
                error_message="empty or incomplete quote",
                record_count=0,
            )
        except ResearchStopped:
            raise
        except Exception as e:
            error_type, error_reason = summarize_exception(e)
            record_provider_run(
                data_type="realtime_quote",
                provider=fetcher.name,
                operation="get_realtime_quote",
                success=False,
                latency_ms=int((time.time() - attempt_start) * 1000),
                error_type=error_type,
                error_message=error_reason,
            )
            logger.debug(f"[实时行情] {stock_code} {fetcher_name} 获取失败: {e}")
        return None

    def _supplement_quote(
        self, stock_code: str, primary_quote, fetcher_name: str, **kw
    ):
        """Supplement *primary_quote* with data from *fetcher_name*.

        If *primary_quote* is None, try *fetcher_name* as the sole source.
        Returns the (potentially enriched) quote, or None.
        """
        if primary_quote is not None:
            if not self._quote_needs_supplement(primary_quote):
                return primary_quote
            try:
                secondary = self._try_fetcher_quote(stock_code, fetcher_name, **kw)
                if secondary is not None:
                    filled = self._merge_quote_fields(primary_quote, secondary)
                    if filled:
                        logger.info(
                            f"[实时行情] {stock_code} 从 {fetcher_name} 补充了: {filled}"
                        )
            except Exception as e:
                logger.debug(f"[实时行情] {stock_code} {fetcher_name} 补充失败: {e}")
            return primary_quote

        q = self._try_fetcher_quote(stock_code, fetcher_name, **kw)
        if q is not None:
            logger.info(
                f"[实时行情] {stock_code} 从 {fetcher_name} 获取成功 (独立数据源)"
            )
        return q

    def _supplement_from_longbridge(self, stock_code: str, primary_quote):
        """Shortcut kept for backward-compat with A-share general loop."""
        return self._supplement_quote(stock_code, primary_quote, "LongbridgeFetcher")

    def get_stock_name(
        self, stock_code: str, allow_realtime: bool = True
    ) -> Optional[str]:
        """
        获取股票中文名称（自动切换数据源）

        尝试从多个数据源获取股票名称：
        1. 先从内存缓存中获取（如果有）
        2. 再尝试本地维护映射与 stocks.index.json 索引
        3. 然后按需查询实时行情
        4. 依次尝试各个数据源的 get_stock_name 方法

        Args:
            stock_code: 股票代码
            allow_realtime: Whether to query realtime quote first. Set False when
                caller only wants lightweight prefetch without triggering heavy
                realtime source calls.

        Returns:
            股票中文名称，所有数据源都失败则返回 None
        """
        raw_stock_code = (stock_code or "").strip()
        # Normalize code (strip SH/SZ prefix etc.)
        stock_code = normalize_stock_code(stock_code)
        static_name = STOCK_NAME_MAP.get(stock_code)

        # 1. 先检查缓存
        cached_name = self._get_cached_stock_name(stock_code)
        if cached_name is not None:
            return cached_name

        if is_meaningful_stock_name(static_name, stock_code):
            return self._cache_stock_name(stock_code, static_name) or static_name

        index_name = get_index_stock_name(stock_code)
        if is_meaningful_stock_name(index_name, stock_code):
            return self._cache_stock_name(stock_code, index_name) or index_name

        # 2. 尝试从实时行情中获取（最快，可按需禁用）
        if allow_realtime:
            quote = self.get_realtime_quote(
                raw_stock_code or stock_code, log_final_failure=False
            )
            if (
                quote
                and hasattr(quote, "name")
                and is_meaningful_stock_name(getattr(quote, "name", ""), stock_code)
            ):
                name = cast(str, quote.name)
                self._cache_stock_name(stock_code, name)
                logger.info(f"[股票名称] 从实时行情获取: {stock_code} -> {name}")
                return name

        # 3. 依次尝试各个数据源
        from .akshare_fetcher import _is_us_code

        is_us = _is_us_code(stock_code)
        _US_CAPABLE_FETCHERS = {
            "YfinanceFetcher",
            "LongbridgeFetcher",
            "FinnhubFetcher",
            "AlphaVantageFetcher",
        }
        for fetcher in self._get_fetchers_snapshot():
            if not hasattr(fetcher, "get_stock_name"):
                continue
            if is_us and fetcher.name not in _US_CAPABLE_FETCHERS:
                continue
            if not self._is_fetcher_available(fetcher, capability="stock_name"):
                continue
            try:
                name = cast(
                    str,
                    self._call_fetcher_method(fetcher, "get_stock_name", stock_code),
                )
                if is_meaningful_stock_name(name, stock_code):
                    self._cache_stock_name(stock_code, name)
                    logger.info(
                        f"[股票名称] 从 {fetcher.name} 获取: {stock_code} -> {name}"
                    )
                    return name
            except ResearchStopped:
                raise
            except Exception as e:
                logger.debug(f"[股票名称] {fetcher.name} 获取失败: {e}")
                continue

        # 4. 所有数据源都失败
        logger.warning(f"[股票名称] 所有数据源都无法获取 {stock_code} 的名称")
        return ""

    def get_belong_boards(self, stock_code: str) -> List[Dict[str, Any]]:
        """
        Get stock membership boards through capability probing.

        Keep this at manager layer to avoid changing BaseFetcher abstraction.
        """
        stock_code = normalize_stock_code(stock_code)
        if _market_tag(stock_code) != "cn":
            return []
        candidate_fetchers = [
            fetcher
            for fetcher in self._fetchers
            if hasattr(fetcher, "get_belong_board")
        ]
        for index, fetcher in enumerate(candidate_fetchers):
            fallback_to = (
                candidate_fetchers[index + 1].name
                if index + 1 < len(candidate_fetchers)
                else None
            )
            start = time.time()
            try:
                record_provider_run_started(
                    data_type="belong_boards",
                    provider=fetcher.name,
                    operation="get_belong_board",
                )
                raw_data = fetcher.get_belong_board(stock_code)  # type: ignore[reportAttributeAccessIssue]
                boards = self._normalize_belong_boards(raw_data)
                if boards:
                    record_provider_run(
                        data_type="belong_boards",
                        provider=fetcher.name,
                        operation="get_belong_board",
                        success=True,
                        latency_ms=int((time.time() - start) * 1000),
                        record_count=len(boards),
                    )
                    logger.info(
                        f"[{fetcher.name}] 获取所属板块成功: {stock_code}, count={len(boards)}"
                    )
                    return boards
                record_provider_run(
                    data_type="belong_boards",
                    provider=fetcher.name,
                    operation="get_belong_board",
                    success=False,
                    latency_ms=int((time.time() - start) * 1000),
                    error_type="empty",
                    error_message="empty belong boards",
                    fallback_to=fallback_to,
                    record_count=0,
                )
            except Exception as e:
                error_type, error_reason = summarize_exception(e)
                record_provider_run(
                    data_type="belong_boards",
                    provider=fetcher.name,
                    operation="get_belong_board",
                    success=False,
                    latency_ms=int((time.time() - start) * 1000),
                    error_type=error_type,
                    error_message=error_reason,
                    fallback_to=fallback_to,
                )
                logger.debug(f"[{fetcher.name}] 获取所属板块失败: {e}")
                continue
        return []

    def prefetch_stock_names(
        self, stock_codes: List[str], use_bulk: bool = False
    ) -> None:
        """
        Pre-fetch stock names into cache before parallel analysis (Issue #455).

        When use_bulk=False, only calls get_stock_name per code (no get_stock_list),
        avoiding full-market fetch. Sequential execution to avoid rate limits.

        Args:
            stock_codes: Stock codes to prefetch.
            use_bulk: If True, may use get_stock_list (full fetch). Default False.
        """
        if not stock_codes:
            return
        stock_codes = [normalize_stock_code(c) for c in stock_codes]
        if use_bulk:
            self.batch_get_stock_names(stock_codes)
            return
        # issue #66：逐股票外查每次查询前读取所属调度停止 Event——首个查询期间
        # 收到停止时，尚未开始的名称查询不再出站。
        from src.scheduler import stop_requested

        for code in stock_codes:
            if stop_requested():
                logger.info(
                    f"[股票名称] 收到停止信号，剩余 {len(stock_codes) - stock_codes.index(code)} 个名称不再查询"
                )
                return
            # Skip realtime lookup to avoid triggering expensive full-market quote
            # requests during the prefetch phase.
            self.get_stock_name(code, allow_realtime=False)

    def batch_get_stock_names(self, stock_codes: List[str]) -> Dict[str, str]:
        """
        批量获取股票中文名称

        先尝试从支持批量查询的数据源获取股票列表，
        然后再逐个查询缺失的股票名称。

        Args:
            stock_codes: 股票代码列表

        Returns:
            {股票代码: 股票名称} 字典
        """
        result = {}
        missing_codes = set(stock_codes)

        # 1. 先检查缓存
        self._ensure_concurrency_guards()
        with self._stock_name_cache_lock:
            for code in stock_codes:
                cached_name = self._stock_name_cache.get(code)
                if cached_name is not None:
                    result[code] = cached_name
                    missing_codes.discard(code)

        if not missing_codes:
            return result

        # 2. 尝试批量获取股票列表
        for fetcher in self._get_fetchers_snapshot():
            if not hasattr(fetcher, "get_stock_list") or not missing_codes:
                continue
            if not self._is_fetcher_available(fetcher, capability="stock_list"):
                continue
            try:
                stock_list = self._call_fetcher_method(fetcher, "get_stock_list")
                if stock_list is not None and not stock_list.empty:
                    cache_updates: Dict[str, str] = {}
                    for _, row in stock_list.iterrows():
                        code = row.get("code")
                        name = row.get("name")
                        if code and name:
                            cache_updates[code] = name
                            if code in missing_codes:
                                result[code] = name
                                missing_codes.discard(code)

                    if cache_updates:
                        with self._stock_name_cache_lock:
                            self._stock_name_cache.update(cache_updates)

                    if not missing_codes:
                        break

                    logger.info(
                        f"[股票名称] 从 {fetcher.name} 批量获取完成，剩余 {len(missing_codes)} 个待查"
                    )
            except Exception as e:
                logger.debug(f"[股票名称] {fetcher.name} 批量获取失败: {e}")
                continue

        # 3. 逐个获取剩余的
        # issue #66：逐股票外查循环每次查询前读取所属调度停止 Event——首个名称
        # 查询期间收到停止时，后续尚未开始的名称不再出站；已取得/已缓存结果保留。
        from src.scheduler import stop_requested

        for code in list(missing_codes):
            if stop_requested():
                logger.info(
                    f"[股票名称] 收到停止信号，剩余 {len(missing_codes)} 个名称不再查询（已缓存结果保留）"
                )
                break
            name = self.get_stock_name(code)
            if name:
                result[code] = name
                missing_codes.discard(code)

        logger.info(f"[股票名称] 批量获取完成，成功 {len(result)}/{len(stock_codes)}")
        return result

    def get_main_indices(self, region: str = "cn") -> List[Dict[str, Any]]:
        """获取主要指数实时行情（自动切换数据源）

        issue #66：本次取数链（先行数据源 + 全部 fallback 候选，含候选内部的
        多次 HTTP 请求）共享一个任务级截止预算，经既有 `request_deadline` +
        `eastmoney_patch` 落实到真正的 HTTP 连接/读取（无 timeout 的第三方
        requests 调用由补丁注入剩余预算，慢速流式读取由 socket 读钩子终止）。
        预算耗尽后按既有局部隔离契约跳过剩余候选，保留已取得的有效结果。
        """
        from src.patches.eastmoney_patch import eastmoney_patch, request_deadline
        from src.core.research_run import current_research
        from src.scheduler import stop_requested

        run = current_research.get()
        if run is not None:
            run.check()
        if stop_requested():
            logger.warning("[指数行情] 收到停止信号，不再开始取数")
            return []
        eastmoney_patch(budget_only=True)
        deadline = time.monotonic() + INDEX_FETCH_BUDGET_SECONDS
        outer = request_deadline.get()
        if outer is not None:
            deadline = min(deadline, outer)
        token = request_deadline.set(deadline)
        try:
            return self._get_main_indices_with_budget(region, deadline)
        finally:
            request_deadline.reset(token)

    def _get_main_indices_with_budget(self, region: str, deadline: float) -> List[Dict[str, Any]]:
        from src.scheduler import stop_requested

        # issue #66 PR 复审 P2：先行 TickFlow 派发前同样受停止/预算门禁——继承的
        # request_deadline 已过期时不得启动任何先行源（含 SDK 源）。
        if stop_requested():
            logger.warning(
                "[指数行情] 收到停止信号，跳过全部数据源（局部隔离，不影响其他数据）"
            )
            return []
        if time.monotonic() >= deadline:
            logger.warning(
                "[指数行情] 共享预算已用尽，跳过全部数据源（局部隔离，不影响其他数据）"
            )
            return []

        if region == "cn":
            tickflow_fetcher = self._get_tickflow_fetcher()
            if tickflow_fetcher is not None:
                # 源选择（懒初始化）期间停止/预算可能变化：SDK 调用前复查。
                if stop_requested():
                    logger.warning(
                        "[指数行情] 收到停止信号，跳过先行数据源（局部隔离，不影响其他数据）"
                    )
                    return []
                if time.monotonic() >= deadline:
                    logger.warning(
                        "[指数行情] 共享预算已用尽，跳过先行数据源（局部隔离，不影响其他数据）"
                    )
                    return []
                try:
                    data = cast(
                        List[Dict[str, Any]],
                        tickflow_fetcher.get_main_indices(region=region),
                    )
                    if data:
                        logger.info("[TickFlowFetcher] 获取指数行情成功")
                        return data
                except Exception as e:
                    logger.warning(f"[TickFlowFetcher] 获取指数行情失败: {e}")

        for fetcher in self._fetchers:
            # issue #66：下一候选前读取所属调度停止 Event（先行源期间收到停止
            # 同样生效）；预算耗尽按既有局部隔离跳过剩余候选。
            if stop_requested():
                logger.warning(
                    "[指数行情] 收到停止信号，跳过剩余数据源（局部隔离，不影响其他数据）"
                )
                break
            if time.monotonic() >= deadline:
                logger.warning(
                    "[指数行情] 共享预算已用尽，跳过剩余数据源（局部隔离，不影响其他数据）"
                )
                break
            try:
                data = cast(
                    List[Dict[str, Any]], fetcher.get_main_indices(region=region)
                )
                if data:
                    logger.info(f"[{fetcher.name}] 获取指数行情成功")
                    return data
            except Exception as e:
                logger.warning(f"[{fetcher.name}] 获取指数行情失败: {e}")
                continue
        return []

    def get_market_stats(self, *, purpose: str = "unspecified") -> Dict[str, Any]:
        """获取市场涨跌统计（自动切换数据源）

        issue #66：与 get_main_indices 同一停止/I/O 契约——共享任务级截止预算
        落实到真正的 HTTP 连接/读取；逐候选前读取所属调度停止 Event；预算耗尽
        按既有局部隔离契约跳过剩余候选。
        """
        from src.patches.eastmoney_patch import eastmoney_patch, request_deadline
        from src.core.research_run import current_research
        from src.scheduler import stop_requested

        run = current_research.get()
        if run is not None:
            run.check()
        if stop_requested():
            logger.warning(
                "[MarketStats] component=market_stats action=stopped purpose=%s", purpose
            )
            return {}
        eastmoney_patch(budget_only=True)
        deadline = time.monotonic() + INDEX_FETCH_BUDGET_SECONDS
        outer = request_deadline.get()
        if outer is not None:
            deadline = min(deadline, outer)
        token = request_deadline.set(deadline)
        try:
            return self._get_market_stats_with_budget(purpose, deadline)
        finally:
            request_deadline.reset(token)

    def _get_market_stats_with_budget(self, purpose: str, deadline: float) -> Dict[str, Any]:
        from src.scheduler import stop_requested

        # issue #66 PR 复审 P2：与 _get_main_indices_with_budget 相同——先行
        # TickFlow 派发前受停止/预算门禁；源选择后、SDK 调用前复查。
        if stop_requested():
            logger.warning(
                "[MarketStats] component=market_stats action=stopped purpose=%s "
                "detail=停止后不启动先行源（局部隔离，不影响其他数据）",
                purpose,
            )
            return {}
        if time.monotonic() >= deadline:
            logger.warning(
                "[MarketStats] component=market_stats action=budget_exhausted purpose=%s "
                "detail=预算耗尽不启动先行源（局部隔离，不影响其他数据）",
                purpose,
            )
            return {}

        logger.info(
            "[MarketStats] component=market_stats action=start purpose=%s", purpose
        )
        tickflow_fetcher = self._get_tickflow_fetcher()
        if tickflow_fetcher is not None:
            if stop_requested():
                logger.warning(
                    "[MarketStats] component=market_stats action=stopped_leading "
                    "purpose=%s detail=源选择期间收到停止，跳过先行源（局部隔离）",
                    purpose,
                )
                return {}
            if time.monotonic() >= deadline:
                logger.warning(
                    "[MarketStats] component=market_stats action=budget_exhausted_leading "
                    "purpose=%s detail=源选择期间预算耗尽，跳过先行源（局部隔离）",
                    purpose,
                )
                return {}
            started_at = time.monotonic()
            try:
                data = cast(Dict[str, Any], tickflow_fetcher.get_market_stats())
                elapsed = time.monotonic() - started_at
                if data:
                    logger.info(
                        "[MarketStats] component=market_stats action=provider_success "
                        "purpose=%s provider=TickFlowFetcher elapsed=%.2fs",
                        purpose,
                        elapsed,
                    )
                    return data
                logger.info(
                    "[MarketStats] component=market_stats action=provider_empty "
                    "purpose=%s provider=TickFlowFetcher elapsed=%.2fs",
                    purpose,
                    elapsed,
                )
            except Exception as e:
                elapsed = time.monotonic() - started_at
                logger.warning(
                    "[MarketStats] component=market_stats action=provider_failed "
                    "purpose=%s provider=TickFlowFetcher elapsed=%.2fs error=%s",
                    purpose,
                    elapsed,
                    e,
                )

        for fetcher in self._fetchers:
            if stop_requested():
                logger.warning(
                    "[MarketStats] component=market_stats action=stopped_remaining "
                    "purpose=%s detail=跳过剩余数据源（局部隔离，不影响其他数据）",
                    purpose,
                )
                break
            if time.monotonic() >= deadline:
                logger.warning(
                    "[MarketStats] component=market_stats action=budget_exhausted "
                    "purpose=%s detail=跳过剩余数据源（局部隔离，不影响其他数据）",
                    purpose,
                )
                break
            started_at = time.monotonic()
            try:
                data = cast(Dict[str, Any], fetcher.get_market_stats())
                elapsed = time.monotonic() - started_at
                if data:
                    logger.info(
                        "[MarketStats] component=market_stats action=provider_success "
                        "purpose=%s provider=%s elapsed=%.2fs",
                        purpose,
                        fetcher.name,
                        elapsed,
                    )
                    return data
                logger.info(
                    "[MarketStats] component=market_stats action=provider_empty "
                    "purpose=%s provider=%s elapsed=%.2fs",
                    purpose,
                    fetcher.name,
                    elapsed,
                )
            except Exception as e:
                elapsed = time.monotonic() - started_at
                logger.warning(
                    "[MarketStats] component=market_stats action=provider_failed "
                    "purpose=%s provider=%s elapsed=%.2fs error=%s",
                    purpose,
                    fetcher.name,
                    elapsed,
                    e,
                )
                continue
        logger.warning(
            "[MarketStats] component=market_stats action=complete status=empty purpose=%s",
            purpose,
        )
        return {}

    def _run_with_timeout(
        self,
        task: Callable[[], Any],
        timeout_seconds: float,
        task_name: str,
    ) -> Tuple[Optional[Any], Optional[str], int]:
        """
        Execute a task in a short-lived thread and enforce a timeout.

        Returns:
            (result, error, duration_ms)
        """
        start = time.time()
        from src.core.research_run import completion_tracker, current_research, ResearchStopped
        run = current_research.get()
        if run is not None:
            run.check()
        tracker = completion_tracker()  # join 超时仍在途的 worker 完成跟踪（见 completion_tracker）
        timeout_value = max(0.0, timeout_seconds)
        if timeout_value <= 0:
            return None, f"{task_name} timeout", 0
        from src.patches.eastmoney_patch import eastmoney_patch, request_deadline
        eastmoney_patch(budget_only=True)
        deadline = time.monotonic() + timeout_value
        result_holder: Dict[str, Any] = {}
        error_holder: Dict[str, Exception] = {}
        from concurrent.futures import Future
        completion: Future[None] | None = Future() if tracker is not None else None

        if not self._fundamental_timeout_slots.acquire(blocking=False):
            return (
                None,
                f"{task_name} timeout worker pool exhausted",
                int(timeout_value * 1000),
            )
        if tracker is not None and completion is not None:
            tracker(completion)

        def runner() -> None:
            token = request_deadline.set(deadline)
            try:
                if run is not None:
                    run.check()
                result_holder["value"] = task()
            except Exception as exc:
                error_holder["value"] = exc
            finally:
                request_deadline.reset(token)
                try:
                    self._fundamental_timeout_slots.release()
                except ValueError:
                    pass
                if completion is not None:
                    completion.set_result(None)

        worker = Thread(target=copy_context().run, args=(runner,), daemon=True, name=f"fundamental-{task_name}")
        try:
            worker.start()
        except Exception as exc:
            try:
                self._fundamental_timeout_slots.release()
            except ValueError:
                pass
            if completion is not None:
                completion.set_result(None)
            return None, str(exc), int((time.time() - start) * 1000)
        worker.join(timeout=timeout_value)
        if worker.is_alive():
            return None, f"{task_name} timeout", int(timeout_value * 1000)
        if "value" in error_holder:
            error = error_holder["value"]
            if isinstance(error, ResearchStopped):
                raise error
            return None, str(error), int((time.time() - start) * 1000)
        return result_holder.get("value"), None, int((time.time() - start) * 1000)

    def _run_with_retry(
        self,
        task: Callable[[], Any],
        timeout_seconds: float,
        task_name: str,
    ) -> Tuple[Optional[Any], Optional[str], int]:
        """
        Execute a task with bounded budget and best-effort retries.

        Returns:
            (result, error, total_duration_ms)
        """
        config = self._get_fundamental_config()
        attempts = max(1, int(config.fundamental_retry_max))
        remaining_seconds = max(0.0, float(timeout_seconds))
        total_cost_ms = 0
        last_error: Optional[str] = None

        from src.scheduler import stop_requested

        for _ in range(attempts):
            # issue #66：下一候选/下一重试前读取所属调度停止 Event——在途有界
            # 调用自然收尾，但停止后不再发起新的重试出站。
            if stop_requested():
                logger.warning(
                    "[%s] 收到停止信号，剩余重试不再执行", task_name
                )
                last_error = last_error or "stopped"
                break
            if remaining_seconds <= 0:
                break
            result, err, cost_ms = self._run_with_timeout(
                task, remaining_seconds, task_name
            )
            total_cost_ms += cost_ms
            remaining_seconds = max(0.0, remaining_seconds - cost_ms / 1000)
            if err is None:
                return result, None, total_cost_ms
            last_error = err
            if remaining_seconds <= 0:
                break

        return None, last_error, total_cost_ms

    def _get_fundamental_config(self):
        from src.config import get_config

        return get_config()

    @staticmethod
    def _normalize_source_chain(
        entries: Any,
        provider: str,
        result: str,
        duration_ms: int,
    ) -> List[Dict[str, Any]]:
        """Normalize free-form source chain entries to structured dict list."""
        if entries is None:
            return [
                {"provider": provider, "result": result, "duration_ms": duration_ms}
            ]

        normalized: List[Dict[str, Any]] = []
        if not isinstance(entries, (list, tuple)):
            entries = [entries]

        for item in entries:
            if isinstance(item, dict):
                normalized.append(
                    {
                        "provider": str(item.get("provider") or provider),
                        "result": str(item.get("result") or result),
                        "duration_ms": int(item.get("duration_ms", duration_ms)),
                    }
                )
                continue

            if item is None:
                continue

            provider_name = str(item)
            normalized.append(
                {
                    "provider": provider_name,
                    "result": result,
                    "duration_ms": duration_ms,
                }
            )

        if not normalized:
            return [
                {"provider": provider, "result": result, "duration_ms": duration_ms}
            ]

        return normalized

    @staticmethod
    def _block_status(payload: Dict[str, Any], available: bool = True) -> str:
        if not available:
            return "not_supported"
        if not payload:
            return "partial"
        return "ok"

    @staticmethod
    def _build_fundamental_block(
        status: str,
        payload: Optional[Dict[str, Any]] = None,
        source_chain: Optional[List[Dict[str, Any]]] = None,
        errors: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        data = dict(payload or {})
        metadata = dict(data.pop("field_meta", {}) or {})
        financial = data.get("financial_report")
        if isinstance(financial, dict) and "field_meta" in financial:
            financial = dict(financial)
            metadata.update(financial.pop("field_meta") or {})
            data["financial_report"] = financial
        from data_provider.cross_source_validator import adopted_field_record, reading_from_field_record
        for field, record in list(metadata.items()):
            reading = reading_from_field_record(record.get("value"), record)
            if reading is not None:
                if reading.period is not None and DataFetcherManager._detect_payload_staleness({"as_of": reading.period}):
                    from dataclasses import replace
                    reading = replace(reading, is_stale=True)
                from data_provider.cross_source_validator import AnchorQuality
                quality = AnchorQuality.model_validate_json(json.dumps(record.get("quality") or {}))
                rebuilt = adopted_field_record(field, reading, quality, selection_reason=record.get("selection_reason", "primary"))
                if record.get("source_errors"):
                    # issue #71/R10：字段级来源失败/拒绝证据（如 Choice 失败 + iFinD
                    # 拒绝原因）是字段诊断的一部分，块重建不丢弃；值/资格/口径仍由
                    # 重建记录承载，无该证据的记录行为不变。
                    rebuilt["source_errors"] = list(record["source_errors"])
                metadata[field] = rebuilt
        return {
            "status": status,
            "coverage": {"status": status},
            "source_chain": source_chain or [],
            "errors": errors or [],
            "data": data,
            "field_meta": metadata,
        }

    @staticmethod
    def _has_meaningful_payload(payload: Any) -> bool:
        if payload is None:
            return False
        if isinstance(payload, str):
            normalized = payload.strip().lower()
            return normalized not in ("", "-", "nan", "none", "null", "n/a", "na")
        if isinstance(payload, dict):
            return any(
                DataFetcherManager._has_meaningful_payload(v)
                for key, v in payload.items() if key not in {"report_date", "field_meta"}
            )
        if isinstance(payload, pd.DataFrame):
            if payload.empty:
                return False
            return any(
                DataFetcherManager._has_meaningful_payload(v)
                for v in payload.to_numpy().flat
            )
        if isinstance(payload, (pd.Series, pd.Index)):
            return any(
                DataFetcherManager._has_meaningful_payload(v) for v in payload.tolist()
            )
        if isinstance(payload, np.ndarray):
            if payload.ndim == 0:
                payload = payload.item()
            else:
                return any(
                    DataFetcherManager._has_meaningful_payload(v) for v in payload.flat
                )
        if isinstance(payload, (list, tuple, set)):
            return any(DataFetcherManager._has_meaningful_payload(v) for v in payload)
        if DataFetcherManager._try_scalar_isna(payload, "fundamental_payload") is True:
            return False
        return True

    @staticmethod
    def _infer_block_status(payload: Any, fallback_status: str) -> str:
        if DataFetcherManager._has_meaningful_payload(payload):
            return "ok"
        if fallback_status in ("failed", "partial", "not_supported"):
            return fallback_status
        return "partial"

    _YEAR_PATTERN = re.compile(r"(?<![0-9])(20\d{2})(?![0-9])")
    _STALENESS_MAX_YEARS_LOOKBACK = 1
    _STALENESS_MIN_HITS = 1

    @classmethod
    def _detect_payload_staleness(
        cls, payload: Any, current_year: Optional[int] = None
    ) -> bool:
        """
        Heuristically detect stale fundamental payload.

        A payload is considered stale when the most recent 4-digit year appearing
        inside string values is older than ``current_year - lookback``. This
        catches cases like ``earnings.forecast_summary="预计2020年1-3月..."`` where
        the block otherwise looks "ok" because the text is non-empty.

        When the caller passes a result context (a dict containing an
        explicit ``as_of`` field written by the data layer) we use that
        authoritative value instead of guessing from a possibly-truncated
        text snippet. Falls back to the text-year scan otherwise.

        Returns False for empty payloads (let other rules decide).
        """
        # Prefer the explicit as_of when the caller passes a result
        # context. This is the path used by the block-level
        # ``_downgrade_for_staleness`` calls below.
        if isinstance(payload, dict) and "as_of" in payload:
            as_of_year = cls._parse_as_of_year(payload.get("as_of"))
            if as_of_year is not None:
                if current_year is None:
                    current_year = datetime.now(timezone.utc).year
                threshold = current_year - cls._STALENESS_MAX_YEARS_LOOKBACK
                return as_of_year < threshold
        if not cls._has_meaningful_payload(payload):
            return False
        if current_year is None:
            current_year = datetime.now(timezone.utc).year
        threshold = current_year - cls._STALENESS_MAX_YEARS_LOOKBACK
        latest = cls._scan_latest_year(payload)
        if latest is None:
            return False
        return latest < threshold

    @staticmethod
    def _parse_as_of_year(as_of: Any) -> Optional[int]:
        """Extract a 4-digit year from an ``as_of`` string.

        Accepts ``YYYY-MM-DD`` and ``YYYYMMDD``. Returns None for
        anything else; the caller is expected to fall back to the text
        year scan in that case.
        """
        if not isinstance(as_of, str):
            return None
        text = as_of.strip()
        if len(text) >= 4 and text[:4].isdigit():
            try:
                return int(text[:4])
            except ValueError:
                return None
        return None

    @classmethod
    def _scan_latest_year(cls, payload: Any) -> Optional[int]:
        latest: Optional[int] = None
        if isinstance(payload, str):
            for match in cls._YEAR_PATTERN.finditer(payload):
                year = int(match.group(1))
                if latest is None or year > latest:
                    latest = year
            return latest
        if isinstance(payload, dict):
            for value in payload.values():
                candidate = cls._scan_latest_year(value)
                if candidate is not None and (latest is None or candidate > latest):
                    latest = candidate
            return latest
        if isinstance(payload, (list, tuple, set)):
            for value in payload:
                candidate = cls._scan_latest_year(value)
                if candidate is not None and (latest is None or candidate > latest):
                    latest = candidate
            return latest
        if isinstance(payload, pd.DataFrame):
            for cell in payload.to_numpy().flat:
                candidate = cls._scan_latest_year(cell)
                if candidate is not None and (latest is None or candidate > latest):
                    latest = candidate
            return latest
        if isinstance(payload, (pd.Series, pd.Index)):
            for value in payload.tolist():
                candidate = cls._scan_latest_year(value)
                if candidate is not None and (latest is None or candidate > latest):
                    latest = candidate
            return latest
        return latest

    @classmethod
    def _downgrade_for_staleness(cls, status: str, payload: Any) -> str:
        if status != "ok":
            return status
        if cls._detect_payload_staleness(payload):
            return "partial"
        return status

    @staticmethod
    def _derive_as_of_date(
        result_ctx: Dict[str, Any],
    ) -> Optional[str]:
        """Latest confirmed response period, without inferring dates from unrelated text."""
        from .cross_source_validator import normalize_report_period, report_period_from_fields

        explicit, _basis = normalize_report_period(result_ctx.get("as_of"))
        if explicit is not None:
            return explicit
        actual_dates: list[str] = []
        for block_name in ("earnings", "growth", "institution", "valuation"):
            block = result_ctx.get(block_name) if isinstance(result_ctx, dict) else None
            if not isinstance(block, dict):
                continue
            data = block.get("data")
            if isinstance(data, dict) and data:
                actual, _basis = report_period_from_fields(data)
                if actual is not None:
                    actual_dates.append(actual)
                report = data.get("financial_report")
                if isinstance(report, dict):
                    actual, _basis = report_period_from_fields(report)
                    if actual is not None:
                        actual_dates.append(actual)
        return max(actual_dates) if actual_dates else None

    @staticmethod
    def _is_growth_block_thin(payload: Dict[str, Any]) -> bool:
        """A growth block needs fallback when any required anchor is missing.
        """
        if not isinstance(payload, dict):
            return True
        keys = ("revenue_yoy", "net_profit_yoy", "roe", "gross_margin")
        return any(payload.get(k) is None for k in keys)

    @classmethod
    def _fill_growth_fields(cls, growth: Dict[str, Any], candidate: Dict[str, Any], reason: str) -> None:
        """Fill only missing individual fields from already acquired valid readings."""
        from data_provider.cross_source_validator import AnchorQuality, adopted_field_record, reading_from_field_record
        for field in ("revenue_yoy", "net_profit_yoy", "roe", "gross_margin"):
            if growth.get(field) is not None:
                continue
            metadata = (candidate.get("field_meta") or {}).get(field) or {}
            reading = reading_from_field_record(candidate.get(field), metadata)
            if reading is None or (reading.period and cls._detect_payload_staleness({"as_of": reading.period})):
                continue
            quality = AnchorQuality(status="conflict") if (metadata.get("quality") or {}).get("status") == "conflict" else None
            record = adopted_field_record(field, reading, quality, selection_reason=reason)
            if record["rule_eligible"]:
                growth[field] = record["value"]
                growth.setdefault("field_meta", {})[field] = record

    @staticmethod
    def _is_earnings_block_thin(payload: Dict[str, Any]) -> bool:
        """Earnings block is thin when both forecast/quick report summaries
        are absent and no financial_report payload exists.
        """
        if not isinstance(payload, dict):
            return True
        if payload.get("forecast_summary"):
            return False
        if payload.get("quick_report_summary"):
            return False
        if isinstance(payload.get("financial_report"), dict):
            return False
        if isinstance(payload.get("dividend"), dict):
            return False
        return True

    @staticmethod
    def _is_institution_block_thin(payload: Dict[str, Any]) -> bool:
        if not isinstance(payload, dict):
            return True
        return (
            payload.get("institution_holding_change") is None
            and payload.get("top10_holder_change") is None
        )

    @staticmethod
    def _is_block_stale_for_fallback(payload: Dict[str, Any]) -> bool:
        """Check if a fundamental block's text content references old years.

        Returns True when text fields (forecast_summary, quick_report_summary,
        financial_report dates) contain a 4-digit year older than the current
        year minus lookback threshold. Used to trigger fallback when the
        primary bundle returned data that is technically non-empty but clearly
        stale (e.g. "预计2020年1-3月..." in 2025).
        """
        if not isinstance(payload, dict):
            return False
        current_year = datetime.now(timezone.utc).year
        threshold = current_year - DataFetcherManager._STALENESS_MAX_YEARS_LOOKBACK
        latest = DataFetcherManager._scan_latest_year(payload)
        if latest is None:
            return False
        return latest < threshold

    @staticmethod
    def _should_cache_fundamental_context(context: Any) -> bool:
        if not isinstance(context, dict):
            return False
        if context.get("market") == "cn":
            valuation = (context.get("valuation") or {}).get("data") or {}
            growth = (context.get("growth") or {}).get("data") or {}
            if any(valuation.get(key) is None for key in ("pe_ratio", "pb_ratio")) or any(growth.get(key) is None for key in ("roe", "gross_margin", "revenue_yoy", "net_profit_yoy")):
                return False
        status = str(context.get("status", "")).strip().lower()
        if status == "ok":
            return True
        if status == "failed":
            return False
        for block in (
            "valuation",
            "growth",
            "earnings",
            "institution",
            "capital_flow",
            "dragon_tiger",
            "boards",
        ):
            payload = context.get(block, {})
            if isinstance(payload, dict) and DataFetcherManager._has_meaningful_payload(
                payload.get("data")
            ):
                return True
        return False

    def _build_market_not_supported(self, market: str, reason: str) -> Dict[str, Any]:
        blocks = {
            "valuation": self._build_fundamental_block(
                "partial" if market == "etf" else "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                [reason],
            ),
            "growth": self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                [reason],
            ),
            "earnings": self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                [reason],
            ),
            "institution": self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                [reason],
            ),
            "capital_flow": self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                [reason],
            ),
            "dragon_tiger": self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                [reason],
            ),
            "boards": self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                [reason],
            ),
        }
        return {
            "market": market,
            "status": "partial" if market == "etf" else "not_supported",
            "coverage": {block: blocks[block]["status"] for block in blocks},
            "source_chain": [
                {
                    "provider": "fundamental_pipeline",
                    "result": "not_supported",
                    "duration_ms": 0,
                }
            ],
            "errors": [reason],
            **blocks,
        }

    def _build_offshore_fundamental_context(
        self,
        stock_code: str,
        market: str,
        budget_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """HK/US fundamental aggregation via yfinance.

        Mirrors :meth:`get_fundamental_context` but skips A-share-specific
        blocks (capital_flow, dragon_tiger, sector rankings). belong_boards is
        sourced from yfinance ``info.sector`` / ``info.industry``.

        Cache, retry and fail-open semantics intentionally match the CN path so
        upstream callers see the same shape regardless of market.
        """
        from src.config import get_config

        config = get_config()
        stage_timeout = float(
            budget_seconds
            if budget_seconds is not None
            else config.fundamental_stage_timeout_seconds
        )
        stage_timeout = max(0.0, stage_timeout)
        fetch_timeout = float(config.fundamental_fetch_timeout_seconds)
        fetch_timeout = max(0.0, fetch_timeout)

        cache_ttl = int(config.fundamental_cache_ttl_seconds)
        cache_max_entries = max(
            0, int(getattr(config, "fundamental_cache_max_entries", 256))
        )
        cache_key = self._get_fundamental_cache_key(stock_code, stage_timeout)
        if cache_ttl > 0:
            self._prune_fundamental_cache(cache_ttl, cache_max_entries)
            with self._fundamental_cache_lock:
                cache_item = self._fundamental_cache.get(cache_key)
                if cache_item:
                    age = time.time() - float(cache_item.get("ts", 0))
                    if age <= cache_ttl and self._should_cache_fundamental_context(cache_item.get("context")):
                        return cast(Dict[str, Any], cache_item.get("context", {}))

        result_ctx: Dict[str, Any] = {
            "market": market,
            "valuation": {},
            "growth": {},
            "earnings": {},
            "institution": {},
            "capital_flow": {},
            "dragon_tiger": {},
            "boards": {},
            "belong_boards": [],
            "coverage": {},
            "source_chain": [],
            "errors": [],
        }
        start_ts = time.time()

        # Valuation: reuse realtime quote payload — yfinance returns pe/pb in the
        # same shape as AkShare, so the existing block formatter still works.
        valuation_timeout = (
            min(fetch_timeout, stage_timeout) if stage_timeout > 0 else 0
        )
        if valuation_timeout > 0:
            quote_payload, valuation_err, valuation_ms = self._run_with_retry(
                lambda: self.get_realtime_quote(stock_code),
                valuation_timeout,
                "fundamental_valuation",
            )
        else:
            quote_payload, valuation_err, valuation_ms = (
                None,
                "fundamental stage timeout",
                0,
            )
        valuation_payload = {
            "pe_ratio": getattr(quote_payload, "pe_ratio", None)
            if quote_payload
            else None,
            "pb_ratio": getattr(quote_payload, "pb_ratio", None)
            if quote_payload
            else None,
            "total_mv": getattr(quote_payload, "total_mv", None)
            if quote_payload
            else None,
            "circ_mv": getattr(quote_payload, "circ_mv", None)
            if quote_payload
            else None,
        }
        if quote_payload is not None:
            valuation_payload["field_meta"] = self._valuation_anchor_records(quote_payload)
        valuation_status = self._infer_block_status(
            valuation_payload,
            "partial" if quote_payload is not None else "not_supported",
        )
        valuation_status = self._downgrade_for_staleness(
            valuation_status, valuation_payload
        )
        if (
            valuation_status == "partial"
            and valuation_err
            and not self._has_meaningful_payload(valuation_payload)
        ):
            valuation_status = "failed"
        result_ctx["valuation"] = self._build_fundamental_block(
            valuation_status,
            valuation_payload,
            self._normalize_source_chain(
                [
                    {
                        "provider": "realtime_quote",
                        "result": valuation_status,
                        "duration_ms": valuation_ms,
                    }
                ],
                "realtime_quote",
                valuation_status,
                valuation_ms,
            ),
            [valuation_err] if valuation_err else [],
        )

        # Fundamental bundle via yfinance.
        bundle_timeout = min(
            fetch_timeout, max(stage_timeout - (time.time() - start_ts), 0.0)
        )
        if bundle_timeout <= 0:
            bundle_payload: Dict[str, Any] = {}
            bundle_err, bundle_ms = "fundamental stage timeout", 0
        else:
            _payload, _err, _ms = self._run_with_retry(
                lambda: self._yfinance_fundamental_adapter.get_fundamental_bundle(
                    stock_code
                ),
                bundle_timeout,
                "fundamental_bundle_yfinance",
            )
            bundle_payload = cast(Dict[str, Any], _payload) if _payload else {}
            bundle_err = _err if _err else ""
            bundle_ms = _ms
        if not isinstance(bundle_payload, dict):
            bundle_payload = {}

        bundle_chain = self._normalize_source_chain(
            bundle_payload.get("source_chain", []),
            "fundamental_bundle_yfinance",
            str(bundle_payload.get("status", "not_supported")),
            bundle_ms,
        )
        adapter_errors = list(bundle_payload.get("errors", []))
        if bundle_err:
            adapter_errors.append(bundle_err)

        growth_payload = (
            bundle_payload.get("growth", {})
            if isinstance(bundle_payload.get("growth"), dict)
            else {}
        )
        earnings_payload = (
            bundle_payload.get("earnings", {})
            if isinstance(bundle_payload.get("earnings"), dict)
            else {}
        )
        belong_boards = (
            bundle_payload.get("belong_boards")
            if isinstance(bundle_payload.get("belong_boards"), list)
            else []
        )

        growth_status = self._infer_block_status(
            growth_payload, str(bundle_payload.get("status", "not_supported"))
        )
        growth_status = self._downgrade_for_staleness(growth_status, growth_payload)
        earnings_status = self._infer_block_status(
            earnings_payload, str(bundle_payload.get("status", "not_supported"))
        )
        earnings_status = self._downgrade_for_staleness(
            earnings_status, earnings_payload
        )

        result_ctx["growth"] = self._build_fundamental_block(
            growth_status,
            growth_payload,
            bundle_chain,
            list(adapter_errors),
        )
        result_ctx["earnings"] = self._build_fundamental_block(
            earnings_status,
            earnings_payload,
            bundle_chain,
            list(adapter_errors),
        )

        # institution / capital_flow / dragon_tiger / boards: keep as not_supported
        # for offshore markets — no equivalent data feed today.
        for block in ("institution", "capital_flow", "dragon_tiger", "boards"):
            result_ctx[block] = self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                ["not supported for offshore market"],
            )

        result_ctx["belong_boards"] = belong_boards

        block_statuses = {
            "valuation": result_ctx["valuation"].get("status", "not_supported"),
            "growth": growth_status,
            "earnings": earnings_status,
            "institution": "not_supported",
            "capital_flow": "not_supported",
            "dragon_tiger": "not_supported",
            "boards": "not_supported",
        }
        result_ctx["coverage"] = block_statuses
        for block in (
            "valuation",
            "growth",
            "earnings",
            "institution",
            "capital_flow",
            "dragon_tiger",
            "boards",
        ):
            result_ctx["errors"].extend(result_ctx[block].get("errors", []))
            result_ctx["source_chain"].extend(result_ctx[block].get("source_chain", []))

        active_statuses = {
            "valuation": valuation_status,
            "growth": growth_status,
            "earnings": earnings_status,
        }
        if all(value == "not_supported" for value in active_statuses.values()):
            result_ctx["status"] = "not_supported"
        elif (
            "failed" in active_statuses.values()
            or "partial" in active_statuses.values()
        ):
            result_ctx["status"] = "partial"
        else:
            result_ctx["status"] = "ok"

        result_ctx["as_of"] = self._derive_as_of_date(result_ctx)
        result_ctx["elapsed_ms"] = int((time.time() - start_ts) * 1000)
        if cache_ttl > 0 and self._should_cache_fundamental_context(result_ctx):
            with self._fundamental_cache_lock:
                self._fundamental_cache[cache_key] = {
                    "ts": time.time(),
                    "context": result_ctx,
                }
            self._prune_fundamental_cache(cache_ttl, cache_max_entries)
        return result_ctx

    def build_failed_fundamental_context(
        self, stock_code: str, reason: str
    ) -> Dict[str, Any]:
        """Build a consistent failed-context payload for caller-side fallback."""
        market = _market_tag(stock_code)
        block_names = (
            "valuation",
            "growth",
            "earnings",
            "institution",
            "capital_flow",
            "dragon_tiger",
            "boards",
        )
        blocks = {
            block: self._build_fundamental_block(
                "failed",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "failed",
                        "duration_ms": 0,
                    }
                ],
                [reason],
            )
            for block in block_names
        }
        return {
            "market": market,
            "status": "failed",
            "coverage": {block: "failed" for block in block_names},
            "source_chain": [
                {
                    "provider": "fundamental_pipeline",
                    "result": "failed",
                    "duration_ms": 0,
                }
            ],
            "errors": [reason],
            **blocks,
        }

    def get_fundamental_context(
        self, stock_code: str, budget_seconds: Optional[float] = None,
        include_sector_flows: bool = True,
        valuation_omit: tuple[str, ...] = (),
    ) -> Dict[str, Any]:
        """
        Aggregate fundamental blocks with fail-open semantics.

        ``include_sector_flows=False``（issue #64 深研阶段 0）：行业资金榜退役，
        个股资金块不取板块榜；其余消费者默认不变。
        ``valuation_omit``（issue #125 同轮估值复用）：调用方已确证合资格的
        Choice 估值指标（PETTM/PB/MV），聚合按既有 omit 语义省去对应出站；
        空元组（默认）行为不变。仅 Choice 主源路径消费。
        """
        from src.config import get_config

        config = get_config()
        if not config.enable_fundamental_pipeline:
            return self._build_market_not_supported(
                market=_market_tag(stock_code),
                reason="fundamental pipeline disabled",
            )

        if stock_identity_mismatch(stock_code):
            return self._build_market_not_supported("cn", "iFinD security identity mismatch")
        stock_code = normalize_stock_code(stock_code)
        market = _market_tag(stock_code)
        is_etf = _is_etf_code(stock_code)
        if market in {"us", "hk"}:
            return self._build_offshore_fundamental_context(
                stock_code,
                market=market,
                budget_seconds=budget_seconds,
            )

        if getattr(config, "data_source_profile", "legacy") == "choice":
            return self._build_choice_fundamental_context(stock_code, budget_seconds, include_sector_flows=include_sector_flows, valuation_omit=valuation_omit)

        stage_timeout = float(
            budget_seconds
            if budget_seconds is not None
            else config.fundamental_stage_timeout_seconds
        )
        stage_timeout = max(0.0, stage_timeout)
        fetch_timeout = float(config.fundamental_fetch_timeout_seconds)
        fetch_timeout = max(0.0, fetch_timeout)

        cache_ttl = int(config.fundamental_cache_ttl_seconds)
        cache_max_entries = max(
            0, int(getattr(config, "fundamental_cache_max_entries", 256))
        )
        cache_key = self._get_fundamental_cache_key(stock_code, stage_timeout, include_sector_flows=include_sector_flows)
        from .mx_data_adapter import financial_refresh
        refresh = financial_refresh.get()
        if cache_ttl > 0 and not (refresh and refresh[0] == stock_code):
            self._prune_fundamental_cache(cache_ttl, cache_max_entries)
            with self._fundamental_cache_lock:
                cache_item = self._fundamental_cache.get(cache_key)
                if cache_item:
                    age = time.time() - float(cache_item.get("ts", 0))
                    if age <= cache_ttl and self._should_cache_fundamental_context(cache_item.get("context")):
                        context = cast(Dict[str, Any], cache_item.get("context", {}))
                        # issue #64/B2：同 Choice 路径——边界只在深研 false-scope 生效。
                        return self._capital_within_adoption_boundary(context) if not include_sector_flows else context

        remaining_seconds = stage_timeout
        stage_deadline = time.monotonic() + stage_timeout
        result_ctx: Dict[str, Any] = {
            "market": market,
            "valuation": {},
            "growth": {},
            "earnings": {},
            "institution": {},
            "capital_flow": {},
            "dragon_tiger": {},
            "boards": {},
            "coverage": {},
            "source_chain": [],
            "errors": [],
        }

        start_ts = time.time()

        def _consume_budget(consumed_ms: int) -> None:
            nonlocal remaining_seconds
            remaining_seconds = max(0.0, min(remaining_seconds - consumed_ms / 1000.0, stage_deadline - time.monotonic()))

        mx_reserved = min(fetch_timeout, stage_timeout / 3) if self._mx_source.available else 0.0
        valuation_timeout = min(fetch_timeout, stage_timeout / 3, max(0.0, remaining_seconds - mx_reserved))
        if valuation_timeout > 0:
            quote_payload, valuation_err, valuation_ms = self._run_with_retry(
                lambda: self.get_realtime_quote(stock_code),
                valuation_timeout,
                "fundamental_valuation",
            )
            _consume_budget(valuation_ms)
        else:
            quote_payload, valuation_err, valuation_ms = (
                None,
                "fundamental stage timeout",
                0,
            )

        valuation_payload: Dict[str, Any] = {
            "pe_ratio": getattr(quote_payload, "pe_ratio", None)
            if quote_payload
            else None,
            "pb_ratio": getattr(quote_payload, "pb_ratio", None)
            if quote_payload
            else None,
            "total_mv": getattr(quote_payload, "total_mv", None)
            if quote_payload
            else None,
            "circ_mv": getattr(quote_payload, "circ_mv", None)
            if quote_payload
            else None,
        }
        if quote_payload is not None:
            valuation_payload["field_meta"] = self._valuation_anchor_records(quote_payload)
        valuation_status = self._infer_block_status(
            valuation_payload,
            "partial" if quote_payload is not None else "not_supported",
        )
        valuation_status = self._downgrade_for_staleness(
            valuation_status, valuation_payload
        )
        if (
            valuation_status == "partial"
            and valuation_err
            and not self._has_meaningful_payload(valuation_payload)
        ):
            valuation_status = "failed"
        result_ctx["valuation"] = self._build_fundamental_block(
            valuation_status,
            valuation_payload,
            self._normalize_source_chain(
                [
                    {
                        "provider": "realtime_quote",
                        "result": valuation_status,
                        "duration_ms": valuation_ms,
                    }
                ],
                "realtime_quote",
                valuation_status,
                valuation_ms,
            ),
            [valuation_err] if valuation_err else [],
        )

        # growth / earnings / institution (one AkShare call)
        if remaining_seconds <= 0:
            bundle_status = "failed"
            bundle_payload: Optional[Dict[str, Any]] = None
            bundle_errors = ["fundamental stage timeout"]
            bundle_ms = 0
        else:
            bundle_timeout = min(fetch_timeout, max(0.0, remaining_seconds - mx_reserved))
            bundle_payload, bundle_err_msg, bundle_ms = self._run_with_retry(
                lambda: self._fundamental_adapter.get_financial_indicators(stock_code),
                bundle_timeout,
                "fundamental_bundle",
            )
            _consume_budget(bundle_ms)
            if not isinstance(bundle_payload, dict):
                bundle_status = "failed"
                bundle_payload = {}
                bundle_errors = ["fundamental_bundle failed"]
                if bundle_err_msg:
                    bundle_errors.append(bundle_err_msg)
            else:
                bundle_status = str(bundle_payload.get("status", "not_supported"))
                bundle_errors = [bundle_err_msg] if bundle_err_msg else []

        bundle_chain = (
            self._normalize_source_chain(
                bundle_payload.get("source_chain", []),
                "fundamental_bundle",
                bundle_status,
                bundle_ms,
            )
            if isinstance(bundle_payload, dict)
            else self._normalize_source_chain(
                None,
                "fundamental_bundle",
                bundle_status,
                bundle_ms,
            )
        )
        growth_payload = (
            bundle_payload.get("growth", {}) if isinstance(bundle_payload, dict) else {}
        )
        earnings_payload = (
            bundle_payload.get("earnings", {})
            if isinstance(bundle_payload, dict)
            else {}
        )
        institution_payload = (
            bundle_payload.get("institution", {})
            if isinstance(bundle_payload, dict)
            else {}
        )
        if not isinstance(growth_payload, dict):
            growth_payload = {}
        else:
            growth_payload = dict(growth_payload)
        if not isinstance(earnings_payload, dict):
            earnings_payload = {}
        else:
            earnings_payload = dict(earnings_payload)
        if not isinstance(institution_payload, dict):
            institution_payload = {}
        else:
            institution_payload = dict(institution_payload)

        self._fill_growth_fields(growth_payload, earnings_payload.get("financial_report") or {}, "primary_earnings")

        # Fallback to Tushare / iFinD when the AkShare bundle came back empty
        # or stale. We only fill in fields that are missing on the primary
        # path; if AkShare already returned a value we trust it. The fallback
        # is fail-open and is skipped when the adapter is unavailable or the
        # AkShare data already looks healthy.
        if self._tushare_ifind_adapter.available and (
            self._is_growth_block_thin(growth_payload)
            or self._is_earnings_block_thin(earnings_payload)
            or (self._is_institution_block_thin(institution_payload) and include_sector_flows)
            or self._is_block_stale_for_fallback(earnings_payload)
        ):
            # The fallback runs in a worker thread via ``_run_with_retry``
            # so a hung iFinD server does not block the rest of the
            # pipeline. We cap the wall clock with the existing
            # ``fetch_timeout``; the adapter's internal ThreadPoolExecutor
            # fans out across anchors inside that budget. ``remaining_seconds``
            # is decremented so subsequent stages (capital_flow, etc.)
            # still get a slice.
            _consume_budget(0)
            fallback_budget = min(fetch_timeout, max(0.0, remaining_seconds - mx_reserved))
            if fallback_budget > 0:
                _fallback_start = time.time()
                fallback_bundle, _fallback_err, _fallback_ms = self._run_with_retry(
                    lambda: self._tushare_ifind_adapter.get_fundamental_bundle(
                        stock_code,
                        fields=tuple(field for field in ("revenue_yoy", "net_profit_yoy", "roe", "gross_margin") if growth_payload.get(field) is None),
                        include_institution=self._is_institution_block_thin(institution_payload) and include_sector_flows,
                        deadline=min(stage_deadline, time.monotonic() + fallback_budget),
                    ),
                    fallback_budget,
                    "fundamental_fallback_tushare_ifind",
                )
                _consume_budget(_fallback_ms)
                if isinstance(fallback_bundle, dict):
                    fb_growth = (
                        fallback_bundle.get("growth", {})
                        if isinstance(fallback_bundle.get("growth"), dict)
                        else {}
                    )
                    fb_earnings = (
                        fallback_bundle.get("earnings", {})
                        if isinstance(fallback_bundle.get("earnings"), dict)
                        else {}
                    )
                    fb_institution = (
                        fallback_bundle.get("institution", {})
                        if isinstance(fallback_bundle.get("institution"), dict)
                        else {}
                    )
                    fallback_chain = self._normalize_source_chain(
                        fallback_bundle.get("source_chain", []),
                        "fundamental_fallback_tushare_ifind",
                        str(fallback_bundle.get("status", "not_supported")),
                        _fallback_ms,
                    )
                    self._fill_growth_fields(growth_payload, fb_growth, "fallback")
                    self._fill_growth_fields(growth_payload, fb_earnings.get("financial_report") or {}, "fallback_earnings")
                    for key, value in fb_earnings.items():
                        if key == "field_meta":
                            continue
                        if value is not None and earnings_payload.get(key) is None:
                            earnings_payload[key] = value
                    for key, value in fb_institution.items():
                        if value is not None and institution_payload.get(key) is None:
                            institution_payload[key] = value
                    # Carry the iFinD/Tushare-reported as_of to the result
                    # context. The bundle's "as_of" is the only authoritative
                    # signal we have when AkShare returned no text period.
                    fb_as_of = fallback_bundle.get("as_of")
                    if isinstance(fb_as_of, str) and fb_as_of:
                        result_ctx.setdefault("as_of", fb_as_of)
                    # Bubble the fallback source chain into the bundle_chain
                    # so downstream block chain still carries provenance.
                    if isinstance(bundle_chain, list):
                        bundle_chain.extend(fallback_chain)
                    fb_errors = fallback_bundle.get("errors", []) or []
                    bundle_errors.extend(fb_errors)

        # Reserve time for configured MX, filling only missing financial/valuation fields.
        # Shared client caches coalesce financial fields into one batch query.
        _consume_budget(0)
        if self._mx_source.available and (self._is_growth_block_thin(growth_payload) or any(valuation_payload.get(field) is None for field in ("pe_ratio", "pb_ratio"))):
            mx_budget = min(fetch_timeout, remaining_seconds)
            if mx_budget > 0:
                _mx_start = time.monotonic()
                mx_deadline = min(stage_deadline, _mx_start + mx_budget)
                _mx_filled = False
                _mx_period_raw: Optional[str] = None
                _mx_bundle: Optional[Dict[str, Any]] = None
                # Batch query (capped at 1 HTTP for budget discipline)
                try:
                    _mx_payload, _mx_error, _ = (None, None, 0)
                    if self._is_growth_block_thin(growth_payload):
                        _mx_payload, _mx_error, _ = self._run_with_timeout(
                            lambda: self._mx_source._client.query_financials(stock_code, None, deadline=mx_deadline),
                            max(0.0, mx_deadline - time.monotonic()), "fundamental_mx_batch",
                        )
                    _mx_bundle = _mx_payload if isinstance(_mx_payload, dict) else None
                    if _mx_error:
                        bundle_errors.append(_mx_error)
                    if isinstance(_mx_bundle, dict) and _mx_bundle.get("error"):
                        bundle_errors.append(str(_mx_bundle["error"]))
                    if isinstance(_mx_bundle, dict) and not _mx_bundle.get("error"):
                        _mx_period_raw = _mx_bundle.get("_mx_period")
                        from data_provider.cross_source_validator import adopted_field_record
                        for field in ("revenue_yoy", "net_profit_yoy", "roe", "gross_margin"):
                            if growth_payload.get(field) is not None:
                                continue
                            reading = self._mx_source.read_bundle(_mx_bundle, field)
                            if reading is None:
                                continue
                            record = adopted_field_record(field, reading, selection_reason="fallback")
                            self._fill_growth_fields(growth_payload, {field: record["value"], "field_meta": {field: record}}, "fallback_mx")
                            _mx_filled = _mx_filled or growth_payload.get(field) is not None
                except Exception as exc:  # noqa: BLE001 — isolated source failure
                    bundle_errors.append(str(exc))
                    _mx_bundle = {"error": str(exc)}

                # If batch query missed any field, fall back to per-field read()
                for _mx_field in (
                    "revenue_yoy",
                    "net_profit_yoy",
                    "roe",
                    "gross_margin",
                ):
                    if growth_payload.get(_mx_field) is None and not (_mx_bundle or {}).get("error"):
                        try:
                            _mx_ar, _mx_error, _ = self._run_with_timeout(
                                lambda field=_mx_field: self._mx_source.read(stock_code, field, deadline=mx_deadline),
                                max(0.0, mx_deadline - time.monotonic()), f"fundamental_mx_{_mx_field}",
                            )
                            if _mx_error:
                                bundle_errors.append(_mx_error)
                            if _mx_ar is not None and _mx_ar.value is not None:
                                from data_provider.cross_source_validator import adopted_field_record
                                _record = adopted_field_record(_mx_field, _mx_ar, selection_reason="fallback")
                                self._fill_growth_fields(growth_payload, {_mx_field: _record["value"], "field_meta": {_mx_field: _record}}, "fallback_mx")
                                if growth_payload.get(_mx_field) is not None:
                                    _mx_filled = True
                                    if _mx_ar.period and not _mx_period_raw:
                                        _mx_period_raw = _mx_ar.period
                        except Exception as exc:  # noqa: BLE001 — isolated source failure
                            bundle_errors.append(str(exc))

                mx_valuation_filled = False
                for field in ("pe_ratio", "pb_ratio"):
                    if valuation_payload.get(field) is not None or time.monotonic() >= mx_deadline:
                        continue
                    reading, error, _ = self._run_with_timeout(
                        lambda field=field: self._mx_source.read(stock_code, field, deadline=mx_deadline),
                        max(0.0, mx_deadline - time.monotonic()), f"fundamental_mx_{field}",
                    )
                    if error:
                        result_ctx["valuation"]["errors"].append(error)
                    if reading is not None:
                        from data_provider.cross_source_validator import adopted_field_record
                        record = adopted_field_record(field, reading, selection_reason="fallback_mx")
                        valuation_payload[field] = record["value"]
                        valuation_payload.setdefault("field_meta", {})[field] = record
                        mx_valuation_filled = True
                if mx_valuation_filled:
                    valuation_chain = result_ctx["valuation"]["source_chain"] + [{
                        "provider": "fundamental_fallback_mx", "result": "ok",
                        "duration_ms": int((time.monotonic() - _mx_start) * 1000),
                    }]
                    result_ctx["valuation"] = self._build_fundamental_block(
                        self._infer_block_status(valuation_payload, "partial"),
                        valuation_payload, valuation_chain, result_ctx["valuation"]["errors"],
                    )
                _mx_ms = int((time.monotonic() - _mx_start) * 1000)
                _consume_budget(_mx_ms)
                if _mx_filled:
                    if isinstance(bundle_chain, list):
                        bundle_chain.append(
                            {
                                "provider": "fundamental_fallback_mx",
                                "result": "ok",
                                "duration_ms": _mx_ms,
                            }
                        )
                    # Carry MX report period as authoritative as_of (overrides
                    # text-scan fallback that may pick up stale "2020" snippets
                    # from earnings forecast strings).
                    mx_period_norm = _cn_period_to_yyyymmdd(_mx_period_raw)
                    if mx_period_norm:
                        # Normalize YYYYMMDD → YYYY-MM-DD for downstream consumers
                        result_ctx["as_of"] = (
                            f"{mx_period_norm[:4]}-{mx_period_norm[4:6]}-{mx_period_norm[6:8]}"
                        )

        # Auxiliary calls may time out; core financials have already been retained.
        _consume_budget(0)
        if remaining_seconds > 0:
            auxiliary, auxiliary_error, auxiliary_ms = self._run_with_timeout(
                lambda: self._fundamental_adapter.get_fundamental_bundle(stock_code, financials={
                    "status": bundle_status, "growth": growth_payload, "earnings": earnings_payload,
                    "institution": institution_payload, "source_chain": [], "errors": [],
                }), min(fetch_timeout, remaining_seconds), "fundamental_auxiliary",
            )
            _consume_budget(auxiliary_ms)
            if isinstance(auxiliary, dict):
                earnings_payload = auxiliary.get("earnings", earnings_payload)
                institution_payload = auxiliary.get("institution", institution_payload)
                bundle_errors.extend(auxiliary.get("errors") or [])
                bundle_chain.extend(self._normalize_source_chain(auxiliary.get("source_chain", []), "fundamental_auxiliary", auxiliary.get("status", "partial"), auxiliary_ms))
            if auxiliary_error:
                bundle_errors.append(auxiliary_error)

        # Derive TTM dividend yield from already-fetched quote price; avoid extra quote calls.
        earnings_extra_errors: List[str] = []
        dividend_payload = earnings_payload.get("dividend")
        if isinstance(dividend_payload, dict):
            dividend_payload = dict(dividend_payload)
            ttm_cash_raw = dividend_payload.get("ttm_cash_dividend_per_share")
            ttm_cash = None
            if ttm_cash_raw is not None:
                try:
                    ttm_cash = float(ttm_cash_raw)
                except (TypeError, ValueError):
                    earnings_extra_errors.append("invalid_ttm_cash_dividend_per_share")
            if isinstance(quote_payload, dict):
                latest_price_raw = quote_payload.get("price")
            else:
                latest_price_raw = (
                    getattr(quote_payload, "price", None) if quote_payload else None
                )
            latest_price = None
            if latest_price_raw is not None:
                try:
                    latest_price = float(latest_price_raw)
                except (TypeError, ValueError):
                    latest_price = None
            ttm_yield = None
            if ttm_cash is not None:
                if latest_price is not None and latest_price > 0:
                    ttm_yield = round(ttm_cash / latest_price * 100.0, 4)
                else:
                    earnings_extra_errors.append("invalid_price_for_ttm_dividend_yield")

            dividend_payload["ttm_dividend_yield_pct"] = ttm_yield
            if ttm_yield is not None:
                dividend_payload["yield_formula"] = (
                    "ttm_cash_dividend_per_share / latest_price * 100"
                )
            earnings_payload["dividend"] = dividend_payload

        adapter_errors = (
            list(bundle_payload.get("errors", []))
            if isinstance(bundle_payload, dict)
            else []
        )
        adapter_errors.extend(bundle_errors)
        growth_errors = list(adapter_errors)
        earnings_errors = list(adapter_errors)
        earnings_errors.extend(earnings_extra_errors)
        institution_errors = list(adapter_errors)

        growth_status = self._infer_block_status(growth_payload, bundle_status)
        growth_status = self._downgrade_for_staleness(growth_status, growth_payload)
        earnings_status = self._infer_block_status(earnings_payload, bundle_status)
        earnings_status = self._downgrade_for_staleness(
            earnings_status, earnings_payload
        )
        institution_status = self._infer_block_status(
            institution_payload, bundle_status
        )
        institution_status = self._downgrade_for_staleness(
            institution_status, institution_payload
        )

        result_ctx["growth"] = self._build_fundamental_block(
            growth_status,
            growth_payload,
            bundle_chain,
            growth_errors,
        )
        result_ctx["earnings"] = self._build_fundamental_block(
            earnings_status,
            earnings_payload,
            bundle_chain,
            earnings_errors,
        )
        result_ctx["institution"] = self._build_fundamental_block(
            institution_status,
            institution_payload,
            bundle_chain,
            institution_errors,
        )

        # capital flow
        if is_etf:
            result_ctx["capital_flow"] = self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                ["etf not fully supported"],
            )
            result_ctx["dragon_tiger"] = self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                ["etf not fully supported"],
            )
            result_ctx["boards"] = self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                ["etf not fully supported"],
            )
            result_ctx["status"] = "partial"
        else:
            capital_flow_budget = min(fetch_timeout, remaining_seconds)
            capital_flow_start = time.time()
            result_ctx["capital_flow"] = self.get_capital_flow_context(
                stock_code,
                budget_seconds=capital_flow_budget,
            )
            _consume_budget(int((time.time() - capital_flow_start) * 1000))

            dragon_tiger_budget = min(fetch_timeout, remaining_seconds)
            dragon_tiger_start = time.time()
            result_ctx["dragon_tiger"] = self.get_dragon_tiger_context(
                stock_code,
                budget_seconds=dragon_tiger_budget,
            )
            _consume_budget(int((time.time() - dragon_tiger_start) * 1000))

            result_ctx["boards"] = self.get_board_context(
                stock_code,
                budget_seconds=min(fetch_timeout, remaining_seconds),
            )

        block_statuses = {
            "valuation": result_ctx["valuation"].get("status", "not_supported"),
            "growth": result_ctx["growth"].get("status", "not_supported"),
            "earnings": result_ctx["earnings"].get("status", "not_supported"),
            "institution": result_ctx["institution"].get("status", "not_supported"),
            "capital_flow": result_ctx["capital_flow"].get("status", "not_supported"),
            "dragon_tiger": result_ctx["dragon_tiger"].get("status", "not_supported"),
            "boards": result_ctx["boards"].get("status", "not_supported"),
        }
        result_ctx["coverage"] = block_statuses
        for block in (
            "valuation",
            "growth",
            "earnings",
            "institution",
            "capital_flow",
            "dragon_tiger",
            "boards",
        ):
            result_ctx["errors"].extend(result_ctx[block].get("errors", []))
            result_ctx["source_chain"].extend(result_ctx[block].get("source_chain", []))

        if is_etf:
            # Keep ETF downgrade semantics for overall status even when valuation is available.
            result_ctx["status"] = (
                "not_supported"
                if all(value == "not_supported" for value in block_statuses.values())
                else "partial"
            )
        elif all(value == "not_supported" for value in block_statuses.values()):
            result_ctx["status"] = "not_supported"
        elif (
            "failed" in block_statuses.values() or "partial" in block_statuses.values()
        ):
            result_ctx["status"] = "partial"
        else:
            result_ctx["status"] = "ok"

        result_ctx["as_of"] = self._derive_as_of_date(result_ctx)
        result_ctx["elapsed_ms"] = int((time.time() - start_ts) * 1000)
        if cache_ttl > 0 and self._should_cache_fundamental_context(result_ctx):
            with self._fundamental_cache_lock:
                self._fundamental_cache[cache_key] = {
                    "ts": time.time(),
                    "context": result_ctx,
                }
            self._prune_fundamental_cache(cache_ttl, cache_max_entries)
        return result_ctx

    def _build_choice_fundamental_context(self, code: str, budget_seconds: Optional[float], include_sector_flows: bool = True, valuation_omit: tuple[str, ...] = ()) -> Dict[str, Any]:
        from src.config import get_config
        from data_provider.mx_data_adapter import financial_refresh
        from data_provider.ifind_http_daily_adapter import http_financial_participation_active
        from src.core.research_run import current_research, supplier_need_key
        run = current_research.get()
        config = get_config()
        budget = max(0.0, config.fundamental_stage_timeout_seconds if budget_seconds is None else budget_seconds)
        # issue #73（v3 返修）：深研身份进入 manager 缓存读写与 single_fetch 键——
        # 非深研 false-scope（独立专项服务，完整聚合含 Choice）与深研 false-scope
        # （零 Choice）在同一 contract/budget/sf 下不得互串缓存或共享出站结果。
        deep_scope_key = ifind_deep_research_scope_active(include_sector_flows)
        # 第二十四轮：财务聚合缓存身份不含 HTTP 日线开关段（与日线口径无关，
        # 开关翻转不再触发财务重取）；深研维度/报告缓存身份保持完整契约。
        # 普通策略已进入财务契约，深研另按参与资格分段。
        key = f"{config.financial_cache_contract}|{self._get_fundamental_cache_key(code, budget_seconds, include_sector_flows=include_sector_flows)}|d{int(deep_scope_key)}"
        if not config.ordinary_http_financial_active and http_financial_participation_active():
            key += "-http-fin-v1"
        refresh = financial_refresh.get()
        self._prune_fundamental_cache(config.fundamental_cache_ttl_seconds, config.fundamental_cache_max_entries)
        if not (refresh and refresh[0] == code):
            with self._fundamental_cache_lock:
                cached = self._fundamental_cache.get(key)
                if cached is not None:
                    context = cast(Dict[str, Any], cached["context"])
                    flow = ((context.get("capital_flow") or {}).get("data") or {}).get("stock_flow") or {}
                    if not include_sector_flows:
                        return self._capital_within_adoption_boundary(context)
                    if flow.get("source") != "ifind" and flow.get("channel") not in ("api", "mcp"):
                        return context
                    # 普通入口无深研补查阶段，iFinD 各渠道跨收盘时重新取数。
                    from src.deep_research_dims.dim_cache import capital_block_within_date_boundary
                    if capital_block_within_date_boundary(flow):
                        return context
        if _is_etf_code(code):
            return self._build_market_not_supported("cn", "Choice financial reports are not applicable to ETFs")
        if run is not None:
            # Issue #51: one financial round-trip per report. The first caller
            # (stage zero) owns the outbound; concurrent researchers share its
            # outcome — success or known failure — instead of re-running the
            # whole aggregation. Run-scoped: nothing is revived across runs.
            need = "fundamental_full" if include_sector_flows else "fundamental_full:no_sector"
            if deep_scope_key:
                need = f"{need}:deep"
            run_key = supplier_need_key("choice", config.financial_cache_contract, need, code, refresh[1] if refresh else "")
            return run.single_fetch(run_key, lambda: self._build_choice_fundamental_context_uncached(code, budget_seconds, run, include_sector_flows=include_sector_flows, valuation_omit=valuation_omit), timeout=max(0.0, budget))
        return self._build_choice_fundamental_context_uncached(code, budget_seconds, run, include_sector_flows=include_sector_flows, valuation_omit=valuation_omit)

    def _build_choice_fundamental_context_uncached(self, code: str, budget_seconds: Optional[float], run: Any, include_sector_flows: bool = True, valuation_omit: tuple[str, ...] = ()) -> Dict[str, Any]:
        from src.config import get_config
        from data_provider.choice_adapter import ChoiceAdapter
        from data_provider.ifind_http_daily_adapter import http_financial_participation_active
        from src.core.research_run import current_research, ResearchStopped
        if run is None:
            run = current_research.get()
        config = get_config()
        budget = max(0.0, config.fundamental_stage_timeout_seconds if budget_seconds is None else budget_seconds)
        deadline = time.monotonic() + budget
        # issue #73（v3 返修）：写入键与读取键同一深研身份段（两处必须一致，
        # 否则深研/非深研结果互串）。HTTP 段用统一参与判定（与读取键/阶段 0
        # 快照/维度缓存一致），非深研键不受开关影响。
        key = f"{config.financial_cache_contract}|{self._get_fundamental_cache_key(code, budget_seconds, include_sector_flows=include_sector_flows)}|d{int(ifind_deep_research_scope_active(include_sector_flows))}"
        if not config.ordinary_http_financial_active and http_financial_participation_active():
            key += "-http-fin-v1"
        from data_provider.cross_source_validator import AnchorQuality, AnchorReading, SourceReadError, adopted_field_record, normalize_report_period, p1_single_source_eligible, reading_input_reasons
        # 未授权 HTTP 的入口在 MCP 关闭时保留 Choice 基线。
        prefer_ifind = config.financial_primary_source == "ifind" and (
            config.enable_ifind_mcp or http_financial_participation_active()
        )
        readings: dict[str, AnchorReading] = {}
        source_error = None
        if prefer_ifind:
            try:
                if http_financial_participation_active():
                    from data_provider.ifind_http_daily_adapter import financial_snapshot_with_fallback

                    readings = financial_snapshot_with_fallback(
                        code, None, deadline=deadline - budget / 2,
                        mcp_endpoint=config.ifind_mcp_endpoint,
                        mcp_token=config.ifind_mcp_token,
                        mcp_timeout=config.ifind_mcp_timeout_seconds,
                    )
                else:
                    # 非深研保持 MCP 原路径（HTTP 接入前的旧行为，等价于
                    # fallback 的 MCP 分支：同一 deadline、同一期次语义）。
                    readings = IfindFetcher(config.ifind_mcp_endpoint, config.ifind_mcp_token, config.ifind_mcp_timeout_seconds).financial_snapshot(
                        code, None, deadline=deadline - budget / 2,
                    )
            except SourceReadError as exc:
                source_error = exc.reason_code
            except ResearchStopped:
                # Keep any completed sources; stopping research is not a vendor failure.
                pass
        # issue #71：同批资产负债独立装配（不在六字段财期选择内投票）；两字段
        # 同财期且口径齐备才成为主值，否则保持既有缺口披露。
        balance_readings: Dict[str, AnchorReading] = {
            field: readings.pop(field) for field in ("assets", "liabilities") if field in readings
        }
        # issue #71：必要当前资料（估值/正式行业/个股资金）在可选 Choice/公共/
        # 主营消费共享剩余预算之前，由 iFinD 主源独立取得并有界；后段消费者复用，
        # 不为同一需求重复出站。单一供应商失败只隔离记录，不拖垮其余当前字段。
        ifind_valuation: Dict[str, AnchorReading] = {}
        valuation_records: Dict[str, Dict[str, Any]] = {}
        valuation_rejections: Dict[str, tuple[str, ...]] = {}
        ifind_industry: Dict[str, Any] = {}
        ifind_capital_flow: Dict[str, Any] | None = None
        ifind_info_error: str | None = None
        research_omit: tuple[str, ...] = ()
        http_profile = config.http_profile_active
        info_batch_attempted = False
        if prefer_ifind and time.monotonic() < deadline and not (run and (run.stop_reason or run.finalized)):
            info_batch_attempted = True
            from data_provider.cross_source_validator import AnchorQuality, adopted_field_record, reading_input_reasons
            # issue #71：必要查询之间做简单剩余预算预留——估值/行业批次超时也
            # 给资金窗口留有界机会；不重置全局截止时间，不加队列。
            flow_budget = min(config.fundamental_fetch_timeout_seconds, budget / 3)
            try:
                if http_profile:
                    from data_provider.ifind_http_daily_adapter import ifind_http_current_info
                    info = ifind_http_current_info(code, deadline=deadline - flow_budget)
                    valuation_rejections.update(info["rejections"])
                else:
                    info = IfindFetcher(config.ifind_mcp_endpoint, config.ifind_mcp_token, config.ifind_mcp_timeout_seconds).current_info_snapshot(
                        code, deadline=deadline - flow_budget,
                    )
            except SourceReadError as exc:
                ifind_info_error = f"ifind:current_info:{exc.reason_code}"
            except ResearchStopped:
                pass
            else:
                ifind_valuation = info.get("valuation") or {}
                ifind_industry = info.get("industry") or {}
                # issue #73（返修）：批次未取得合格 PB 时的真实原因（已知中证/%
                # 误映射变体 → wrong_indicator_variant；否则 no_qualified_reading）
                # 随字段证据保留，不再静默继续。
                if info.get("pb_rejection"):
                    valuation_rejections["pb_ratio"] = tuple(info["pb_rejection"])
            for field, reading in ifind_valuation.items():
                reasons = reading_input_reasons(reading, field)
                if reasons:
                    # issue #71：具体拒绝原因（time_unknown/单位/口径等）经 field_meta
                    # 契约保留到 manager/保存消费层，不得静默丢弃。
                    valuation_rejections[field] = reasons
                    continue
                valuation_records[field] = adopted_field_record(
                    field, reading, AnchorQuality(status="single_source", reason_codes=("single_family",)))
            if ifind_industry.get("name") and not ifind_industry.get("errors"):
                research_omit = ("HISSW2021",)
            try:
                ifind_capital_flow = self.get_capital_flow_context(
                    code,
                    budget_seconds=min(config.fundamental_fetch_timeout_seconds, max(0.0, deadline - time.monotonic())),
                    include_sector_flows=include_sector_flows,
                )
            except ResearchStopped:
                ifind_capital_flow = None
            if isinstance(ifind_capital_flow, dict) and (ifind_capital_flow.get("data") or {}).get("stock_flow"):
                # issue #71：早批资金块即时登记进本报告共享上下文——资金取得之后
                # Choice 快照/可选研究任一点取消（ResearchStopped 传播出本聚合），
                # ctx 已持有的资金事实不随后续退出丢失。登记沿既有 stop/finalized
                # 语义：已停止的冻结 ctx 不接受晚到写入，证券归属不匹配不串写；
                # 幂等，不覆盖既有块。
                stage0_ctx = getattr(run, "context", None)
                if (stage0_ctx is not None
                        and getattr(stage0_ctx, "stock_code", None) == code
                        and not run.stop_reason and not run.finalized
                        and not stage0_ctx.fundamental.get("capital_flow")):
                    stage0_ctx.fundamental["capital_flow"] = ifind_capital_flow
        # 第四十六轮：预留按真正合格的 iFinD 候选能力；第四十八轮修正——
        # 只按**实际开启且合格**的候选计算（HTTP 关闭时不得引入默认
        # http_timeout 虚占：Choice 主源+MCP on(8)+HTTP off+预算 60 的旧
        # 语义 Choice 可用 52 秒，无条件 max 会只剩 30 秒致既有正常请求
        # 超时；HTTP 开启但凭据/资格不满足同样不虚占）。预留自总 deadline
        # 划出，不延长总上限。
        eligible_timeouts: List[float] = []
        if config.enable_ifind_mcp:
            eligible_timeouts.append(float(config.ifind_mcp_timeout_seconds))
        # 仅为当前入口实际参与的 HTTP 核验预留预算。
        if http_financial_participation_active():
            eligible_timeouts.append(float(config.ifind_http_timeout_seconds))
        verification_budget = (
            min(max(eligible_timeouts), budget / 2)
            if eligible_timeouts and not prefer_ifind
            else 0.0
        )
        # issue #73：零 Choice 收敛只在获准的 iFinD 主源深研身份内生效（深研 run
        # 上下文 + issue #64 的 false-scope 开关同时成立）；独立专项服务等非深研
        # 调用者走同一 false-scope 入口时保持既有完整聚合（Choice 补充/目标价/
        # 公司）与原副作用（无行业榜/股东）不变。
        deep_scope = prefer_ifind and ifind_deep_research_scope_active(include_sector_flows)
        # 深研身份：必要财务/当前估值/正式行业/资金窗口完成后，进入定向 PB
        # 与主营等**可选**工作前为公司资料计算一次预留 C=min(8 秒, 30%×R,
        # 配置单次基本面预算)——定向 PB 实际查询与其 single_fetch 等待、主营
        # 初查共享 ``deadline - C``；公司资料与历史主营候选仍用原阶段
        # deadline。预留仅限 **HTTP 实际参与形态**（``http_financial_
        # participation_active``，与公司 API 出站同资格）：HTTP 关闭/缺凭据
        # 时公司 HTTP 不出站、预留无受益方，PB/主营保持原阶段截止；非深研
        # 消费者不套用（公司资料走 Choice 可选补查，基线行为不变）。
        reserve_scope = deep_scope and (http_financial_participation_active() or http_profile)
        company_reserve = 0.0
        optional_deadline = deadline
        if reserve_scope:
            remaining_for_optional = deadline - time.monotonic()
            if remaining_for_optional > 0:
                company_reserve = min(
                    8.0, remaining_for_optional * 0.3,
                    float(config.fundamental_fetch_timeout_seconds))
                optional_deadline = deadline - company_reserve
        # 专用 MRQ 不以 MCP 最新 PB 代填。
        if deep_scope and not http_profile and "pb_ratio" not in valuation_records and time.monotonic() < optional_deadline and not (run and (run.stop_reason or run.finalized)):
            # issue #73（返修）：聚合批次未取得合格 PB（含已知中证/% 误映射变体）
            # 时，用 root 已捕获验证过的单指标定向问句做每报告至多一次有界补全：
            # 同绝对预算（不新增预算，可选前序截止内既有 single_fetch 共享——同
            # 报告同键含已知失败，无重试框架），不覆盖健康合格值，不放宽任何解析
            # 资格；资金窗口预算已在此前预留落位，本可选补查不得侵占。补查仍
            # 不合格/失败保持缺失并保留真实拒绝原因。
            from data_provider.mx_data_adapter import financial_refresh as _pb_refresh
            from src.core.research_run import supplier_need_key as _pb_supplier_need_key
            _refresh = _pb_refresh.get()
            pb_key = _pb_supplier_need_key("ifind", config.financial_cache_contract, "directed_pb", code, _refresh[1] if _refresh else "")

            def _directed_pb() -> Dict[str, Any]:
                return IfindFetcher(config.ifind_mcp_endpoint, config.ifind_mcp_token, config.ifind_mcp_timeout_seconds).directed_pb_snapshot(code, deadline=optional_deadline)

            pb_out: Dict[str, Any] = {}
            # 深研身份本身要求 active run——无 run 的 fallback 是不可达死代码（Ponytail）。
            try:
                pb_out = run.single_fetch(pb_key, _directed_pb, timeout=max(0.0, optional_deadline - time.monotonic())) or {}
            except SourceReadError as exc:
                prior_pb_rejections = valuation_rejections.get("pb_ratio") or ()
                valuation_rejections["pb_ratio"] = tuple(dict.fromkeys((*prior_pb_rejections, f"directed_pb:{exc.reason_code}")))
                pb_out = {}
            except ResearchStopped:
                # issue #73（v3 返修）：取消不是供应商失败——可选补查未完成按缺失
                # 处理，不写任何拒绝原因；已完成的财务/估值/行业/资金事实沿既有
                # 聚合装配照常保留，停止后不再发起新出站，停止原因由 run 自身状态
                # 真实承载（与既有可选查询取消保留边界同语义）。
                pb_out = {}
            pb_reading: AnchorReading | None = pb_out.get("pb_ratio") if isinstance(pb_out, dict) else None
            pb_rejection: tuple[str, ...] = tuple(str(item) for item in (pb_out.get("rejection") or ())) if isinstance(pb_out, dict) else ()
            if pb_reading is not None and not reading_input_reasons(pb_reading, "pb_ratio"):
                ifind_valuation["pb_ratio"] = pb_reading
                valuation_records["pb_ratio"] = adopted_field_record("pb_ratio", pb_reading, AnchorQuality(status="single_source", reason_codes=("single_family",)))
            elif pb_rejection:
                prior_pb_rejections: tuple[str, ...] = valuation_rejections.get("pb_ratio") or ()
                valuation_rejections["pb_ratio"] = tuple(dict.fromkeys((*prior_pb_rejections, *(f"directed_pb:{item}" for item in pb_rejection))))
        omit = _qualified_ifind_choice_omissions(readings) if prefer_ifind else ()
        # 估值仅在记录规则合格（含展示时效）时省去 Choice 出站；内在合格但时效
        # 未达规则的字段仍走 Choice，合并层按来源优先覆盖。
        omit = omit + tuple(indicator for field, indicator in _CHOICE_VALUATION_INDICATORS.items()
                            if field in valuation_records and valuation_records[field]["rule_eligible"])
        # issue #125 同轮估值复用：独立专项调用方已确证合资格的估值指标
        # （同轮快照 PE/PB/MV）按同一 omit 语义省去 Choice 出站；只收敛
        # 已知估值指标集，其余行为不变。
        omit = omit + tuple(indicator for indicator in valuation_omit
                            if indicator in _CHOICE_VALUATION_INDICATORS.values())
        # 必要 Choice 先执行；iFinD 主营/股东再决定可选 Choice 缺项。同一绝对截止时间不重置。
        choice_deadline = deadline - verification_budget
        adapter = ChoiceAdapter()
        if deep_scope:
            # 等价空骨架保持后续合并/投影结构（字段键与非深研 snapshot 同形，
            # 消费层 .get 语义一致）；不再向 Choice 发起任何原生请求。
            snapshot: Dict[str, Any] = {
                "growth": {field: None for field in ("revenue", "net_profit", "roe", "gross_margin", "revenue_yoy", "net_profit_yoy")},
                "valuation": {field: None for field in ("pe_ratio", "pb_ratio", "total_mv")},
                "field_meta": {}, "errors": [], "contract": adapter.contract_version,
            }
        else:
            snapshot = adapter.snapshot(code, deadline=choice_deadline, omit_indicators=omit, include_optional=False)
        if prefer_ifind and valuation_records:
            qualified = {field: record for field, record in valuation_records.items() if record["rule_eligible"]}
            if all(indicator in omit for indicator in _CHOICE_VALUATION_INDICATORS.values()):
                # 估值主值全部来自 iFinD：交易日随实际观测日期走（与 Choice 交易日语义
                # 同形，ISO 日期），不因省去 Choice 估值查询丢失。
                observed = [item
                            for item in (normalize_report_period(ifind_valuation[field].observed_at)[0]
                                         for field in qualified if ifind_valuation[field].observed_at)
                            if item is not None]
                snapshot["valuation"]["trade_date"] = max(observed) if observed else None
                if snapshot.get("as_of") is None:
                    snapshot["as_of"] = snapshot["valuation"].get("trade_date")
            for field, record in qualified.items():
                # 仅规则合格的 iFinD 值覆盖主值；不合格候选不得覆盖健康 Choice 值
                snapshot["valuation"][field] = ifind_valuation[field].value
                snapshot["field_meta"][field] = record
        if prefer_ifind:
            # issue #71/R10：iFinD 估值拒绝/不合格原因独立于是否有合格主值回填——
            # 全部候选不合格时（valuation_records 为空）不得只剩 Choice 失败原因；
            # 缺主值字段合并真实 ifind 原因与既有 Choice source_errors；健康
            # Choice 主值保持值/来源/资格与 input_reasons 不被污染，但被拒 iFinD
            # 候选的拒绝证据（source_errors）仍须随字段记录保留。
            rejected_candidates: list[tuple[str, tuple[str, ...]]] = [
                *valuation_rejections.items(),
                *((field, tuple(record["input_reasons"])) for field, record in valuation_records.items()
                  if not record["rule_eligible"]),
            ]
            if deep_scope and ifind_info_error:
                # issue #73（返修）：当前资料批次实际失败（超时/无效响应等）时，
                # 深研 scope 缺失的估值字段随字段证据保留真实 iFinD 失败原因——
                # 不得让未调用的 Choice 以默认来源身份顶替实际尝试源；已有拒绝
                # 原因的字段合并（如定向补查拒绝与批次超时并存），不去重语义。
                info_reason = ifind_info_error.split(":", 2)[-1]
                deferred_rejections: Dict[str, tuple[str, ...]] = dict(rejected_candidates)
                for field in ("pe_ratio", "pb_ratio", "total_mv"):
                    if snapshot["valuation"].get(field) is None:
                        deferred_rejections[field] = tuple(dict.fromkeys((*(deferred_rejections.get(field) or ()), info_reason)))
                rejected_candidates = list(deferred_rejections.items())
            for field, reasons in rejected_candidates:
                merged = dict(snapshot["field_meta"].get(field) or {})
                source_errors = list(merged.get("source_errors") or [])
                source_errors.extend({"source": "ifind", "reason_code": reason} for reason in reasons)
                if snapshot["valuation"].get(field) is not None:
                    # 健康 Choice 主值：只追加拒绝证据，不动值/来源/资格/input_reasons
                    merged["source_errors"] = source_errors
                    snapshot["field_meta"][field] = merged
                    continue
                merged["input_reasons"] = list(reasons)
                merged["source_errors"] = source_errors
                merged.setdefault("quality", {"status": "missing", "reason_codes": ["no_eligible_current_value"]})
                snapshot["field_meta"][field] = merged
        if ifind_industry.get("name") and not ifind_industry.get("errors"):
            snapshot.setdefault("research", {})["industry_ifind"] = ifind_industry
        else:
            industry_errors = list(ifind_industry.get("errors") or [])
            if ifind_industry.get("name") and industry_errors and all(
                    code == "industry_metadata_missing" for code in industry_errors):
                # 600519 二轮收敛（真实验收证实该批次确实命中 industry_metadata_missing）：
                # 级别/截止日期未回显时名称不作为正式行业——不作提示、不覆盖合格
                # Choice、不标 ok（与 research_omit 省去判定同口径），仅落入独立提示键
                # 供 sector_dim 列作低优先级未核验提示；含任何其他错误码（矛盾/未来
                # 日期等）不写入。
                snapshot.setdefault("research", {})["industry_name_unverified"] = {
                    "name": ifind_industry["name"],
                    "source": "ifind",
                    "errors": industry_errors,
                }
            if prefer_ifind and industry_errors:
                # 行业未合格的原因保留在诊断里，不因估值批次成功而静默丢弃
                # （phase limitations / fundamental warnings 沿既有传播消费）
                research_errors = snapshot.setdefault("research", {}).setdefault("errors", [])
                reason = "ifind:industry:" + ",".join(str(item) for item in industry_errors or ["unknown"])
                if reason not in research_errors:
                    research_errors.append(reason)
        if prefer_ifind and not info_batch_attempted and not (run and (run.stop_reason or run.finalized)):
            # 600519 二轮诊断收敛：iFinD 主源下行业/估值同批因阶段预算耗尽未发出时，
            # 此前零诊断（无 industry record 也无 errors），行业缺失不可归因。已停止
            # 不写拒绝原因（issue #73 语义：取消不是供应商失败），非 iFinD 主源不写
            # ifind 诊断（Choice 路径自带行业诊断）。
            research_errors = snapshot.setdefault("research", {}).setdefault("errors", [])
            if "ifind:current_info:budget_exhausted" not in research_errors:
                research_errors.append("ifind:current_info:budget_exhausted")
        if ifind_info_error:
            snapshot.setdefault("errors", []).append(ifind_info_error)
        ifind_research: Dict[str, Any] = {}
        if (prefer_ifind or config.http_details_active) and time.monotonic() < deadline and not (run and (run.stop_reason or run.finalized)):
            # issue #64：深研 scope（include_sector_flows=False）同时禁 iFinD 股东隐式出站；
            # issue #73：深研身份内公司事实改由 iFinD 提供（include_company），非深研
            # false-scope 调用者保持 Choice 公司补查（基线行为）。主营初查仅在 HTTP
            # 实际参与形态用缩短后的可选前序截止（公司预留），其余出站与全局
            # 停止检查仍用原阶段截止。
            ifind_research = _ifind_research_omissions(
                code, readings, choice_deadline, config,
                include_holders=include_sector_flows, include_company=deep_scope,
                deep_identity=deep_scope or (config.http_details_active and run is not None and not include_sector_flows),
                products_deadline=optional_deadline if reserve_scope else None,
                report_date=snapshot.get("report_date"),
            )
            research_omit = research_omit + tuple(ifind_research.pop("omit", ()))
        if not deep_scope and time.monotonic() < choice_deadline and not (run and (run.stop_reason or run.finalized)):
            adapter.append_optional_research(snapshot, code, deadline=choice_deadline, omit_indicators=(*omit, *research_omit))
        if deep_scope:
            # issue #73：深研 scope 不发起 Choice 目标价/公司补查——research 块按
            # 实际来源标注 ifind（未查询目标价是设计语义，不是供应商失败）；
            # 消费层据 source 区分未查询与 Choice 失败/无覆盖，不伪造 targets 键。
            research_block = snapshot.setdefault("research", {})
            research_block.setdefault("source", "ifind")
            research_block.setdefault("errors", [])
        if ifind_research:
            # Merge, never overwrite: optional iFinD research failures are kept
            # as evidence next to Choice's own research errors.
            research_block = snapshot.setdefault("research", {})
            research_errors = research_block.setdefault("errors", [])
            for research_error in ifind_research.pop("errors", ()):
                if research_error not in research_errors:
                    research_errors.append(research_error)
            research_block.update(ifind_research)
        if deep_scope and not snapshot.get("stock_name"):
            # issue #73（返修）：零 Choice header 后公司名称由 iFinD 公司资料的真实
            # 「公司中文名称」列承载；未取得时保持空（不从请求日期/概念标签补造）。
            ifind_company = (snapshot.get("research") or {}).get("company") or {}
            if ifind_company.get("NAME"):
                snapshot["stock_name"] = str(ifind_company["NAME"])
        errors = snapshot["errors"] + (snapshot.get("research") or {}).get("errors", [])
        if source_error:
            errors.append(f"ifind:{source_error}")
        # Only attempt licensed public supplements for holes, within the same deadline.
        # issue #71 P1：iFinD 主源下同实际财期、仅缺调整口径的公布值比率候选不交给
        # 公共补充，优先走单源采纳路径。
        published_single_source_candidates = frozenset({
            field for field in ("roe", "gross_margin", "revenue_yoy", "net_profit_yoy")
            if prefer_ifind and p1_single_source_eligible(readings.get(field), field)
        })
        missing = tuple(field for field in ("roe", "gross_margin", "revenue_yoy", "net_profit_yoy")
                        if snapshot["growth"].get(field) is None and field not in published_single_source_candidates)
        if missing and snapshot.get("report_date") and self._tushare_ifind_adapter.available and time.monotonic() < deadline and not (run and (run.stop_reason or run.finalized)):
            try:
                bundle, error, _ = self._run_with_timeout(
                    lambda: self._tushare_ifind_adapter.get_fundamental_bundle(code, snapshot["report_date"], fields=missing, include_institution=False, deadline=deadline),
                    # issue #73（v4）：公共补充 helper（tushare/ifind 公共数据）的中性
                    # 阶段名——与同路径 selection_reason=public_supplement 一致；不是
                    # Choice 原生出站，超时证据不得带 choice_ 前缀误导。
                    min(config.fundamental_fetch_timeout_seconds, max(0.0, deadline - time.monotonic())), "public_supplement",
                )
                if error:
                    errors.append(error)
                elif isinstance(bundle, dict):
                    from data_provider.cross_source_validator import reading_from_field_record, reading_input_reasons
                    growth = bundle.get("growth") or {}
                    for field in missing:
                        record = (growth.get("field_meta") or {}).get(field) or {}
                        reading = reading_from_field_record(growth.get(field), record)
                        if reading is not None and not reading_input_reasons(reading, field) and reading.period == snapshot["report_date"] and reading.statement_scope == "consolidated" and reading.adjustment == "restated" and reading.raw_currency == "CNY":
                            snapshot["growth"][field] = reading.value
                            snapshot["field_meta"][field] = {**record, "selection_reason": "public_supplement"}
            except ResearchStopped:
                pass
        cross_validation = None
        # HTTP 可以独立提供同财期读数，MCP 关闭时不参与补缺或核验。
        _http_scope_active = http_financial_participation_active()
        if config.enable_ifind_mcp or _http_scope_active:
            from data_provider.cross_source_validator import CrossSourceValidator, SnapshotSource, adopted_field_record, reading_from_field_record, reading_input_reasons, select_current_financials
            from src.agent.tools.cross_validation_helpers import build_cross_validation_block, field_record_from_validation
            fetcher = IfindFetcher(config.ifind_mcp_endpoint, config.ifind_mcp_token, config.ifind_mcp_timeout_seconds)
            if not prefer_ifind and not (run and (run.stop_reason or run.finalized)):
                if _http_scope_active:
                    try:
                        from data_provider.ifind_http_daily_adapter import financial_snapshot_with_fallback

                        readings = financial_snapshot_with_fallback(
                            code, snapshot.get("report_date"), deadline=deadline,
                            mcp_endpoint=config.ifind_mcp_endpoint,
                            mcp_token=config.ifind_mcp_token,
                            mcp_timeout=config.ifind_mcp_timeout_seconds,
                        )
                    except SourceReadError as exc:
                        source_error = exc.reason_code
                        errors.append(str(exc))
                    except ResearchStopped:
                        pass
                else:
                    # HTTP 未授权：MCP 快照直调（旧行为）；MCP 未配置时
                    # SourceReadError(invalid_configuration) 走同一 except 隔离。
                    try:
                        readings = fetcher.financial_snapshot(
                            code, snapshot.get("report_date"), deadline=deadline,
                        )
                    except SourceReadError as exc:
                        source_error = exc.reason_code
                        errors.append(str(exc))
                    except ResearchStopped:
                        pass
            primary = {}
            choice_readings = {}
            supplement_period = snapshot.get("report_date")
            if not prefer_ifind and _http_scope_active:
                # Choice 缺失时只让合格损益决定主期，不让旧期余额或比率否决本期。
                if not supplement_period:
                    income = {k: v for k, v in readings.items() if k in ("revenue", "net_profit")}
                    supplement_period, selected_income = select_current_financials(income, {})
                    if supplement_period:
                        snapshot["report_date"] = snapshot["growth"]["report_date"] = supplement_period
                        snapshot["growth"]["disclosure_date"] = next(
                            (r.disclosed_at for r in selected_income.values() if r.disclosed_at), None)
                if supplement_period and not snapshot["growth"].get("balance_sheet"):
                    balance = _qualified_ifind_balance(readings, supplement_period)
                    if balance is not None:
                        snapshot["growth"]["balance_sheet"] = balance
            elif not supplement_period:
                candidate_periods = {reading.period for reading in readings.values() if reading.period}
                supplement_period = next(iter(candidate_periods)) if len(candidate_periods) == 1 else None
            for field in fetcher.financial_fields:
                reading = reading_from_field_record(snapshot["growth"].get(field), snapshot["field_meta"].get(field))
                if reading is not None:
                    primary[field] = choice_readings[field] = reading
                candidate = readings.get(field)
                if candidate is not None:
                    reason = "statement_scope_unknown" if candidate.statement_scope is None else "adjustment_unknown" if candidate.adjustment is None else None
                    if reason:
                        readings[field] = replace(candidate, normalization_error=candidate.normalization_error or reason)
                    if not prefer_ifind and snapshot["growth"].get(field) is None and not reading_input_reasons(readings[field], field) and readings[field].period == supplement_period and supplement_period and readings[field].period_basis != "unknown" and readings[field].statement_scope == "consolidated" and readings[field].adjustment == "restated":
                        snapshot["growth"][field] = readings[field].value
                        snapshot["field_meta"][field] = adopted_field_record(field, readings[field], selection_reason="ifind_supplement")
            if prefer_ifind:
                supplement_period, primary = select_current_financials(readings, choice_readings)
                snapshot["report_date"] = snapshot["growth"]["report_date"] = supplement_period
                snapshot["growth"]["disclosure_date"] = next((r.disclosed_at for r in primary.values() if r.disclosed_at), None)
                if (snapshot["growth"].get("balance_sheet") or {}).get("period") != supplement_period:
                    snapshot["growth"].pop("balance_sheet", None)
                # issue #71：同财期合格 iFinD 资产负债优先成为主值；缺口保持如实披露。
                ifind_balance = _qualified_ifind_balance(balance_readings, supplement_period)
                if ifind_balance is not None:
                    snapshot["growth"]["balance_sheet"] = ifind_balance
                for field in fetcher.financial_fields:
                    selected = primary.get(field)
                    snapshot["growth"][field] = selected.value if selected is not None else None
                    if selected is not None and selected.source == "ifind" and selected.adjustment is None and selected.normalization_error == "adjustment_unknown":
                        # issue #71 P1：经共享窄谓词进入选择层的公布值——保留未知口径标注
                        snapshot["field_meta"][field] = adopted_field_record(
                            field, selected, AnchorQuality(status="single_source", reason_codes=("single_family",)),
                            selection_reason="ifind_published_single_source")
                        continue
                    if deep_scope and selected is not None and selected.source == "ifind":
                        # issue #73：深研 scope 不构造核验块——单源 iFinD 事实按实际
                        # 单源标注（不伪装 verified），质量语义与核验层单源结论同形。
                        snapshot["field_meta"][field] = adopted_field_record(
                            field, selected, AnchorQuality(status="single_source", reason_codes=("single_family",)),
                            selection_reason="primary")
                        continue
                    snapshot["field_meta"][field] = adopted_field_record(field, selected, selection_reason="primary" if selected.source == "ifind" else "choice_supplement") if selected is not None else {"quality": {"status": "missing", "reason_codes": ["no_eligible_current_value"]}}
                # Keep rejected periods as evidence; they cannot become automatic main values.
                for dataset in (readings, choice_readings):
                    for field, reading in dataset.items():
                        if reading.period != supplement_period or supplement_period is None:
                            dataset[field] = replace(reading, normalization_error=reading.normalization_error or "period_mismatch")

            groups: dict[str, list[str]] = {}
            for field in fetcher.financial_fields:
                source = primary[field].source if field in primary else "missing"
                groups.setdefault(source, []).append(field)
            anchors = {}
            # issue #73：深研 scope 无 Choice 独立源——不构造核验块（单源事实
            # 经 field_meta 原样投影，不合成 verified 记录），已采纳财务事实
            # 不因核验块缺席丢失（fundamental_dim 投影不依赖 cross_validation）。
            if not deep_scope:
                for source, fields in groups.items():
                    sources = []
                    if source != "ifind":
                        sources.append(SnapshotSource("ifind", readings, source_error))
                    if prefer_ifind and source in {"ifind", "missing"}:
                        choice_error = next((e.rsplit(":", 1)[-1] for e in snapshot["errors"] if e.startswith("choice:")), None) if not choice_readings else None
                        sources.append(SnapshotSource("choice", choice_readings, choice_error))
                    validator = CrossSourceValidator(sources)
                    try:
                        block = build_cross_validation_block(code, fields, period=supplement_period, primary_readings=primary, validator=validator, deadline=deadline)
                        if block:
                            anchors.update(block["anchors"])
                    finally:
                        validator.close()
            if anchors:
                agreed = sum(anchor["quality"]["status"] == "verified" for anchor in anchors.values())
                cross_validation = {"enabled": True, "anchors": anchors, "summary": f"{agreed}/{len(fetcher.financial_fields)} 锚点取得独立来源佐证"}
                for field, anchor in anchors.items():
                    record = field_record_from_validation(field, anchor)
                    selected = snapshot["field_meta"].get(field) or {}
                    if (record is not None and record["value"] == snapshot["growth"].get(field)
                            and record["source"] == selected.get("source")
                            and selected.get("selection_reason") != "ifind_published_single_source"):
                        # issue #71 P1：单源公布值采纳记录的未知口径标注不被核验候选覆盖
                        snapshot["field_meta"][field] = record
        result: Dict[str, Any] = {"market": "cn", "as_of": snapshot.get("as_of"), "data_contract": config.financial_cache_contract,
                                  "stock_name": snapshot.get("stock_name"), "research": snapshot.get("research", {}), "errors": errors, "source_chain": [], "coverage": {}}
        if cross_validation:
            result["cross_validation"] = cross_validation
        for block, fields in {"valuation": ("pe_ratio", "pb_ratio", "total_mv"), "growth": ("revenue", "net_profit", "roe", "gross_margin", "revenue_yoy", "net_profit_yoy")}.items():
            payload = dict(snapshot[block])
            meta: Dict[str, Any] = {field: snapshot["field_meta"].get(field, {"quality": {"status": "missing", "reason_codes": ["missing"]}}) for field in fields}
            if block == "valuation" and snapshot["field_meta"].get("circ_mv") is not None:
                # issue #71：可选流通市值的既有字段记录（来源/单位/时点/资格）随块
                # 投影，市值锚点消费可得；缺记录不合成占位，三必填 status 口径不变
                # （Choice 既有快照不因可选 circ_mv 缺失降级）。
                meta["circ_mv"] = snapshot["field_meta"]["circ_mv"]
            payload["field_meta"] = meta
            status = "ok" if all(payload.get(field) is not None for field in fields) else "partial"
            # issue #73（返修）：来源链默认值按实际尝试源——深研 scope 零 Choice，
            # 估值/财务块缺记录时默认 ifind（本票实际发起的批次），不再把未调用
            # 的 Choice 填为来源；非深研路径默认不变。
            providers = list(dict.fromkeys(record.get("source", "choice") for record in payload["field_meta"].values() if record.get("source"))) or ["ifind" if (block == "growth" or deep_scope) and prefer_ifind else "choice"]
            chain = [{"provider": provider, "result": status, "duration_ms": int((budget - max(0.0, deadline - time.monotonic())) * 1000)} for provider in providers]
            result[block] = self._build_fundamental_block(status, payload, chain, errors)
            result["source_chain"].extend(chain)
        adopted_sources = {item["provider"] for item in result["source_chain"]}
        result["source"] = next(iter(adopted_sources)) if len(adopted_sources) == 1 else "mixed"
        # issue #71：早批已取得的 iFinD 资金块先落位再进入可选公共详情/板块工作，
        # 期间 ResearchStopped 不得以空部分块替换已取得的三窗口资料；未取得时才
        # 在可选路径内有界补查。
        if ifind_capital_flow is not None:
            result["capital_flow"] = ifind_capital_flow
        try:
            if run is not None:
                run.check()
            seed = {"growth": {}, "valuation": {}, "earnings": {}, "institution": {}, "errors": [], "source_chain": []}
            auxiliary, auxiliary_error, cost_ms = self._run_with_timeout(
                lambda: self._fundamental_adapter.get_fundamental_bundle(code, financials=seed),
                # issue #73（v4）：公共详情 helper（公开数据适配器）的中性阶段名——
                # 与下方 source_chain 兜底名 public_details 一致；不是 Choice 原生
                # 出站，零 Choice 深研报告的超时证据不得带 choice_ 前缀误导
                # （2026-11-04 唯一 600176 实报发现 MD/警告误显 choice_public_details）。
                min(config.fundamental_fetch_timeout_seconds, max(0.0, deadline - time.monotonic())), "public_details",
            )
            auxiliary = auxiliary if isinstance(auxiliary, dict) else {}
            auxiliary_errors = auxiliary.get("errors", []) + ([auxiliary_error] if auxiliary_error else [])
            errors.extend(auxiliary_errors)
            for block in ("earnings", "institution"):
                payload = auxiliary.get(block) or {}
                status = "partial" if self._has_meaningful_payload(payload) else "failed" if auxiliary_errors else "not_supported"
                chain = self._normalize_source_chain(auxiliary.get("source_chain", []), "public_details", status, cost_ms)
                result[block] = self._build_fundamental_block(status, payload, chain, auxiliary_errors)
            for block, fetch in (("dragon_tiger", self.get_dragon_tiger_context), ("boards", self.get_board_context)):
                if deep_scope:
                    # 真实 iFinD 主源深研（现成 deep_scope）不消费龙虎榜与板块
                    # 涨跌榜：榜单只含涨跌排名，无法补个股行业（正式行业已由
                    # iFinD 提供），也不进入阶段 0 共享事实——零出站跳过，省下
                    # 预算给公共详情/主营等实际消费方。块保持既有载荷形状，
                    # not_supported 是设计语义（未查询，不是供应商失败），
                    # 不造错误、不发空 fallback 调用；行业提示兜底与 belong_
                    # boards 概念归属路径不受影响（industry_hint 优先 iFinD
                    # 正式行业，概念走 iFinD 独立入口）。非深研调用者不变。
                    result[block] = self._build_fundamental_block(
                        "not_supported",
                        {},
                        [
                            {
                                "provider": "fundamental_pipeline",
                                "result": "not_supported",
                                "duration_ms": 0,
                            }
                        ],
                        [],
                    )
                    continue
                if run is not None:
                    run.check()
                result[block] = fetch(code, budget_seconds=min(config.fundamental_fetch_timeout_seconds, max(0.0, deadline-time.monotonic())))
                errors.extend(result[block].get("errors") or [])
            if run is not None:
                run.check()
            if "capital_flow" not in result:
                result["capital_flow"] = self.get_capital_flow_context(code, budget_seconds=max(0.0, deadline-time.monotonic()), include_sector_flows=include_sector_flows)
            errors.extend(result["capital_flow"].get("errors") or [])
        except ResearchStopped:
            pass
        for block_name in ("earnings", "institution", "capital_flow", "dragon_tiger", "boards"):
            result.setdefault(block_name, self._build_fundamental_block("partial", {}, [], []))
        result["coverage"] = {block: result[block]["status"] for block in ("valuation", "growth", "earnings", "institution", "capital_flow", "dragon_tiger", "boards")}
        result["status"] = "partial"
        if not (run and (run.stop_reason or run.finalized or run.remaining() <= 0)) and not errors and self._should_cache_fundamental_context(result):
            with self._fundamental_cache_lock:
                self._fundamental_cache[key] = {"ts": time.time(), "context": result}
        return result

    def get_ifind_research_context(self, stock_code: str, section: Literal["products", "holders"], *, period: Optional[str] = None, deadline: Optional[float] = None) -> Dict[str, Any]:
        """Optional research facts reuse the existing cache, refresh marker and budget."""
        from src.config import get_config
        from data_provider.ifind_fundamental_adapter import IfindFetcher
        from data_provider.cross_source_validator import SourceReadError
        from data_provider.mx_data_adapter import financial_refresh
        from src.core.research_run import current_research
        config = get_config()
        if section not in ("products", "holders"):
            raise ValueError("unsupported iFinD research section")
        use_http = config.http_details_enabled
        if use_http:
            from data_provider.ifind_http_daily_adapter import _parent_cancel_gate
            _parent_cancel_gate()
            if active_run := current_research.get():
                active_run.check()
        if config.data_source_profile != "choice" or not (config.enable_ifind_mcp or use_http):
            return {}
        if use_http:
            from data_provider.ifind_http_daily_adapter import http_qualified_identity
            if not http_qualified_identity(stock_code):
                return {"source": "ifind", "coverage": "partial", "items": [], "errors": ["ifind:permission_denied"]}
        stock_code = normalize_stock_code(stock_code)
        suffix = config.details_cache_suffix if use_http and not config.http_details_active else ""
        key = f"{config.financial_cache_contract}{suffix}|ifind_{section}|{stock_code}|{period!r}"
        refresh = financial_refresh.get()
        self._prune_fundamental_cache(config.fundamental_cache_ttl_seconds, config.fundamental_cache_max_entries)
        with self._fundamental_cache_lock:
            cached = self._fundamental_cache.get(key)
            if cached is not None and not (refresh and refresh[0] == stock_code):
                return cast(Dict[str, Any], cached["context"])
        limit = time.monotonic() + (config.ifind_http_timeout_seconds if use_http else config.ifind_mcp_timeout_seconds)
        deadline = min(deadline, limit) if deadline is not None else limit

        def _fetch() -> Dict[str, Any]:
            fetcher = IfindFetcher(config.ifind_mcp_endpoint, config.ifind_mcp_token, config.ifind_mcp_timeout_seconds)
            dataset = fetcher.product_segments(stock_code, period, deadline=deadline) if section == "products" else fetcher.shareholders(stock_code, period, deadline=deadline)
            return dataset.model_dump(mode="json")

        run = current_research.get()
        # MCP query 与 HTTP read_details 均按报告共享，包括已知失败。
        # 进程缓存只保留合格结果。
        try:
            result = _fetch()
        except SourceReadError as exc:
            return {"source": "ifind", "coverage": "partial", "items": [], "errors": [str(exc)]}
        if not (run and (run.stop_reason or run.finalized or run.remaining() <= 0)) and result["items"] and not result["errors"]:
            with self._fundamental_cache_lock:
                self._fundamental_cache[key] = {"ts": time.time(), "context": result}
        return result

    def get_capital_flow_context(
        self, stock_code: str, budget_seconds: Optional[float] = None,
        include_sector_flows: bool = True, current_time: Any = None,
    ) -> Dict[str, Any]:
        """资金流向块（fail-open）。

        ``include_sector_flows=False``（issue #64 深研路径）：跳过行业资金榜取数，
        完成状态只由个股资金块决定；其余消费者默认不变。
        """
        from src.config import get_config

        config = get_config()
        if stock_identity_mismatch(stock_code):
            return self._build_fundamental_block("not_supported", {}, [], ["security identity mismatch"])
        stock_code = normalize_stock_code(stock_code)
        timeout = float(
            budget_seconds
            if budget_seconds is not None
            else config.fundamental_fetch_timeout_seconds
        )
        if _market_tag(stock_code) != "cn" or _is_etf_code(stock_code):
            return self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                ["not supported"],
            )

        if timeout <= 0:
            return self._build_fundamental_block(
                "failed",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "failed",
                        "duration_ms": 0,
                    }
                ],
                ["fundamental stage timeout"],
            )
        if config.data_source_profile == "choice":
            from data_provider.capital_flow_provider import get_main_inflow_cumulative
            deadline = time.monotonic() + timeout
            # issue #73：仅 iFinD 主源深研身份内资金失败零 Choice 回退（如实披露
            # 缺口）；非深研 false-scope 消费者保持既有有界回退，不被误收敛。
            stock_flow = get_main_inflow_cumulative(
                stock_code, deadline=deadline, current_time=current_time,
                allow_choice_fallback=not ifind_deep_research_scope_active(include_sector_flows),
            )
            if not include_sector_flows:
                # issue #64：行业资金榜退役路径——零 sector 出站，状态只看个股资金；
                # 退役字段整键缺席（真实报告反例：{} 空占位曾进入模型输入）。
                # issue #174 复审：源块 failed（全部窗口失败、无事实）顶层如实
                # failed，不得伪装 partial；真实 partial（含合法 0.0）保持。
                return self._build_fundamental_block(
                    _capital_block_status(stock_flow["status"]),
                    {"stock_flow": stock_flow},
                    [{"provider": str(stock_flow.get("source") or "choice"), "result": stock_flow["status"], "duration_ms": 0}],
                    stock_flow["errors"],
                )
            # Sector flows have their own definition; retain their public path.
            sector, sector_error, cost_ms = self._run_with_timeout(
                lambda: self._fundamental_adapter.get_capital_flow(stock_code, include_stock=False),
                max(0.0, deadline - time.monotonic()), "capital_sector",
            )
            sector = sector if isinstance(sector, dict) else {}
            stock_ok = stock_flow["status"] == "ok"
            stock_failed = _capital_block_status(stock_flow["status"]) == "failed"
            # 行业榜可用行按既有结果契约判定（top/bottom 任一非空；行由
            # 适配器数值化后产出，缺席/空/不可用行不构成 partial）。
            sector_rankings = sector.get("sector_rankings") or {}
            sector_has_rows = bool(sector_rankings.get("top")) or bool(
                sector_rankings.get("bottom")
            )
            # issue #174 回归收尾：个股全部窗口失败但已独立核验的行业榜有
            # 可用行时，顶层如实 partial（行业-only partial），不得整块误标
            # failed 抹掉有效行业事实；行业榜缺席/空时无任何已验证事实仍为
            # failed。无行业榜（深研范围）不新增出站，状态只看个股资金。
            block_status = (
                "partial"
                if stock_failed and sector_has_rows
                else "failed"
                if stock_failed
                else ("ok" if stock_ok and not sector_error and not sector.get("errors") else "partial")
            )
            return self._build_fundamental_block(
                block_status, {"stock_flow": stock_flow, "sector_rankings": sector_rankings},
                [{"provider": str(stock_flow.get("source") or "choice"), "result": stock_flow["status"], "duration_ms": cost_ms}],
                stock_flow["errors"] + sector.get("errors", []) + ([sector_error] if sector_error else []),
            )
        payload, err, cost_ms = self._run_with_retry(
            lambda: self._fundamental_adapter.get_capital_flow(stock_code, include_sector=include_sector_flows),
            timeout,
            "capital_flow",
        )
        if not isinstance(payload, dict):
            return self._build_fundamental_block(
                "failed",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "failed",
                        "duration_ms": cost_ms,
                    }
                ],
                [err or "capital_flow failed"],
            )

        stock_flow = payload.get("stock_flow") or {}
        sector_rankings = payload.get("sector_rankings") or {}
        has_stock_flow = False
        if isinstance(stock_flow, dict):
            has_stock_flow = self._has_meaningful_payload(stock_flow)
        has_sector_rankings = bool(sector_rankings.get("top")) or bool(
            sector_rankings.get("bottom")
        )
        adapter_status = str(payload.get("status", "not_supported"))
        if has_stock_flow or has_sector_rankings:
            capital_flow_status = "ok"
        elif adapter_status == "not_supported":
            capital_flow_status = "not_supported"
        else:
            capital_flow_status = "partial"

        # issue #64：深研范围（include_sector_flows=False）退役字段整键缺席，
        # 与 Choice 分支收敛；True 时既有公开榜单契约不变。
        block_data: Dict[str, Any] = {"stock_flow": payload.get("stock_flow", {})}
        if include_sector_flows:
            block_data["sector_rankings"] = payload.get("sector_rankings", {})
        return self._build_fundamental_block(
            capital_flow_status,
            block_data,
            self._normalize_source_chain(
                payload.get("source_chain", []),
                "capital_flow",
                capital_flow_status,
                cost_ms,
            ),
            list(payload.get("errors", [])) + ([err] if err else []),
        )

    def get_dragon_tiger_context(
        self, stock_code: str, budget_seconds: Optional[float] = None
    ) -> Dict[str, Any]:
        """龙虎榜块（fail-open）。"""
        from src.config import get_config

        config = get_config()
        stock_code = normalize_stock_code(stock_code)
        timeout = float(
            budget_seconds
            if budget_seconds is not None
            else config.fundamental_fetch_timeout_seconds
        )
        if _market_tag(stock_code) != "cn" or _is_etf_code(stock_code):
            return self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                ["not supported"],
            )

        if timeout <= 0:
            return self._build_fundamental_block(
                "failed",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "failed",
                        "duration_ms": 0,
                    }
                ],
                ["fundamental stage timeout"],
            )
        payload, err, cost_ms = self._run_with_retry(
            lambda: self._fundamental_adapter.get_dragon_tiger_flag(stock_code),
            timeout,
            "dragon_tiger",
        )
        if not isinstance(payload, dict):
            return self._build_fundamental_block(
                "failed",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "failed",
                        "duration_ms": cost_ms,
                    }
                ],
                [err or "dragon_tiger failed"],
            )
        return self._build_fundamental_block(
            str(payload.get("status") or "partial"),
            {
                "is_on_list": bool(payload.get("is_on_list", False)),
                "recent_count": int(payload.get("recent_count", 0)),
                "latest_date": payload.get("latest_date"),
            },
            self._normalize_source_chain(
                payload.get("source_chain", []),
                "dragon_tiger",
                str(payload.get("status", "ok")),
                cost_ms,
            ),
            list(payload.get("errors", [])) + ([err] if err else []),
        )

    def get_board_context(
        self, stock_code: str, budget_seconds: Optional[float] = None
    ) -> Dict[str, Any]:
        """板块榜单块（fail-open）。"""
        from src.config import get_config

        config = get_config()
        stock_code = normalize_stock_code(stock_code)
        timeout = float(
            budget_seconds
            if budget_seconds is not None
            else config.fundamental_fetch_timeout_seconds
        )
        if _market_tag(stock_code) != "cn" or _is_etf_code(stock_code):
            return self._build_fundamental_block(
                "not_supported",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "not_supported",
                        "duration_ms": 0,
                    }
                ],
                ["not supported"],
            )

        if timeout <= 0:
            return self._build_fundamental_block(
                "failed",
                {},
                [
                    {
                        "provider": "fundamental_pipeline",
                        "result": "failed",
                        "duration_ms": 0,
                    }
                ],
                ["fundamental stage timeout"],
            )

        def task() -> Tuple[
            List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], str
        ]:
            return self._get_sector_rankings_with_meta(5)

        rankings, err, cost_ms = self._run_with_retry(task, timeout, "boards")
        if isinstance(rankings, tuple) and len(rankings) == 4:
            top, bottom, chain, chain_error = rankings
            if chain_error and not err:
                err = chain_error
            if not top and not bottom:
                return self._build_fundamental_block(
                    "failed",
                    {},
                    chain
                    if chain
                    else [
                        {
                            "provider": "sector_rankings",
                            "result": "failed",
                            "duration_ms": cost_ms,
                        }
                    ],
                    [err or "boards empty from all sources"],
                )
            board_status = "ok" if top and bottom else "partial"
            return self._build_fundamental_block(
                board_status,
                {"top": top or [], "bottom": bottom or []},
                chain
                if chain
                else self._normalize_source_chain(
                    ["sector_rankings"],
                    "boards",
                    board_status,
                    cost_ms,
                ),
                [err] if err else [],
            )

        return self._build_fundamental_block(
            "failed",
            {},
            [
                {
                    "provider": "sector_rankings",
                    "result": "failed",
                    "duration_ms": cost_ms,
                }
            ],
            [err or "boards failed"],
        )

    def _get_sector_rankings_with_meta(
        self,
        n: int = 5,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], str]:
        """Get sector rankings with ordered fallback chain metadata."""
        source_chain: List[Dict[str, Any]] = []
        last_error = ""

        # 直接遍历管理器已经按 priority 排好序的数据源列表
        for fetcher in self._fetchers:
            if not hasattr(fetcher, "get_sector_rankings"):
                continue

            if not _sector_dispatch_allowed():
                return [], [], source_chain, "板块排行已停止或超出预算"
            start = time.time()
            try:
                data = fetcher.get_sector_rankings(n)
                duration_ms = int((time.time() - start) * 1000)
                if data and data[0] is not None and data[1] is not None:
                    source_chain.append(
                        {
                            "provider": fetcher.name,
                            "result": "ok",
                            "duration_ms": duration_ms,
                        }
                    )
                    logger.info(f"[{fetcher.name}] 获取板块排行成功")
                    return data[0], data[1], source_chain, ""

                last_error = f"{fetcher.name}返回空结果"
                source_chain.append(
                    {
                        "provider": fetcher.name,
                        "result": "empty",
                        "duration_ms": duration_ms,
                        "error": last_error,
                    }
                )
            except ResearchStopped:
                raise
            except Exception as e:
                error_type, error_reason = summarize_exception(e)
                last_error = f"{fetcher.name} ({error_type}) {error_reason}"
                duration_ms = int((time.time() - start) * 1000)
                source_chain.append(
                    {
                        "provider": fetcher.name,
                        "result": "failed",
                        "duration_ms": duration_ms,
                        "error": error_reason,
                    }
                )
                logger.warning(f"[{fetcher.name}] 获取板块排行失败: {error_reason}")

        return [], [], source_chain, last_error

    def get_sector_rankings(
        self, n: int = 5
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """获取板块涨跌榜（自动切换数据源）"""
        # 按需求固定回退顺序：Akshare(EM) -> Akshare(Sina) -> Tushare -> Efinance
        top, bottom, _, last_error = self._get_sector_rankings_with_meta(n)
        if top or bottom:
            return top, bottom
        logger.warning(f"[板块排行] 所有数据源均失败，最终错误: {last_error}")
        return [], []

    def get_concept_rankings(
        self, n: int = 5
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """获取概念/题材涨跌榜（自动切换数据源）。"""
        last_error = ""
        for fetcher in self._fetchers:
            try:
                data = fetcher.get_concept_rankings(n)
                if data and (data[0] or data[1]):
                    logger.info(f"[{fetcher.name}] 获取概念排行成功")
                    return data[0] or [], data[1] or []
                last_error = f"{fetcher.name}返回空结果"
            except Exception as e:
                error_type, error_reason = summarize_exception(e)
                last_error = f"{fetcher.name} ({error_type}) {error_reason}"
                logger.warning(f"[{fetcher.name}] 获取概念排行失败: {error_reason}")
        if last_error:
            logger.warning(f"[概念排行] 所有数据源均失败，最终错误: {last_error}")
        return [], []

    def get_hot_stocks(self, n: int = 10) -> List[Dict[str, Any]]:
        """获取市场人气股榜（自动切换数据源）。"""
        last_error = ""
        for fetcher in self._fetchers:
            try:
                data = fetcher.get_hot_stocks(n)
                if data:
                    logger.info(f"[{fetcher.name}] 获取人气股成功")
                    return data[:n]
                last_error = f"{fetcher.name}返回空结果"
            except Exception as e:
                error_type, error_reason = summarize_exception(e)
                last_error = f"{fetcher.name} ({error_type}) {error_reason}"
                logger.warning(f"[{fetcher.name}] 获取人气股失败: {error_reason}")
        if last_error:
            logger.warning(f"[人气股] 所有数据源均失败，最终错误: {last_error}")
        return []

    def get_limit_up_pool(
        self,
        date: Optional[str] = None,
        n: int = 20,
    ) -> List[Dict[str, Any]]:
        """获取涨停池与连板梯队（自动切换数据源）。"""
        last_error = ""
        for fetcher in self._fetchers:
            try:
                data = fetcher.get_limit_up_pool(date=date, n=n)
                if data:
                    logger.info(f"[{fetcher.name}] 获取涨停池成功")
                    return data[:n]
                last_error = f"{fetcher.name}返回空结果"
            except Exception as e:
                error_type, error_reason = summarize_exception(e)
                last_error = f"{fetcher.name} ({error_type}) {error_reason}"
                logger.warning(f"[{fetcher.name}] 获取涨停池失败: {error_reason}")
        if last_error:
            logger.warning(f"[涨停池] 所有数据源均失败，最终错误: {last_error}")
        return []
