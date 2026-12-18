# -*- coding: utf-8 -*-
"""
===================================
股票数据服务层
===================================

职责：
1. 封装股票数据获取逻辑
2. 提供实时行情和历史数据接口
"""

import logging
import math
from datetime import datetime
from typing import Optional, Dict, Any, List

from pandas import isna as pd_isna

logger = logging.getLogger(__name__)


class StockService:
    """
    股票数据服务

    封装股票数据获取的业务逻辑
    """

    def get_realtime_quote(self, stock_code: str) -> Optional[Dict[str, Any]]:
        """
        获取股票实时行情

        Args:
            stock_code: 股票代码

        Returns:
            实时行情数据字典
        """
        from src.core.market_policy import require_stock_market
        require_stock_market(stock_code)

        try:
            # 调用数据获取器获取实时行情
            from data_provider.base import DataFetcherManager

            manager = DataFetcherManager()
            quote = manager.get_realtime_quote(stock_code)

            if quote is None:
                logger.warning(f"获取 {stock_code} 实时行情失败")
                return None

            # UnifiedRealtimeQuote 是 dataclass，使用 getattr 安全访问字段
            # 字段映射: UnifiedRealtimeQuote -> API 响应
            # - code -> stock_code
            # - name -> stock_name
            # - price -> current_price
            # - change_amount -> change
            # - change_pct -> change_percent
            # - open_price -> open
            # - high -> high
            # - low -> low
            # - pre_close -> prev_close
            # - volume -> volume
            # - amount -> amount
            return {
                "stock_code": getattr(quote, "code", stock_code),
                "stock_name": getattr(quote, "name", None),
                "current_price": getattr(quote, "price", 0.0) or 0.0,
                "change": getattr(quote, "change_amount", None),
                "change_percent": getattr(quote, "change_pct", None),
                "open": getattr(quote, "open_price", None),
                "high": getattr(quote, "high", None),
                "low": getattr(quote, "low", None),
                "prev_close": getattr(quote, "pre_close", None),
                "volume": getattr(quote, "volume", None),
                "amount": getattr(quote, "amount", None),
                "update_time": datetime.now().isoformat(),
            }

        except ImportError:
            logger.warning("DataFetcherManager 未找到，使用占位数据")
            return self._get_placeholder_quote(stock_code)
        except Exception as e:
            logger.error(f"获取实时行情失败: {e}", exc_info=True)
            return None

    def get_history_data(
        self, stock_code: str, period: str = "daily", days: int = 30
    ) -> Dict[str, Any]:
        """
        获取股票历史行情

        Args:
            stock_code: 股票代码
            period: K 线周期 (daily/weekly/monthly)
            days: 获取天数

        Returns:
            历史行情数据字典

        Raises:
            ValueError: 当 period 不是 daily 时抛出（weekly/monthly 暂未实现）
        """
        from src.core.market_policy import require_stock_market
        require_stock_market(stock_code)

        # 验证 period 参数，只支持 daily
        if period != "daily":
            raise ValueError(
                f"暂不支持 '{period}' 周期，目前仅支持 'daily'。"
                "weekly/monthly 聚合功能将在后续版本实现。"
            )

        try:
            # 调用数据获取器获取历史数据
            from data_provider.base import DataFetcherManager

            manager = DataFetcherManager()
            df, source = manager.get_daily_data(stock_code, days=days)

            if df is None or df.empty:
                logger.warning(f"获取 {stock_code} 历史数据失败")
                return {"stock_code": stock_code, "period": period, "data": []}

            # 获取股票名称
            stock_name = manager.get_stock_name(stock_code)

            # 转换为响应格式
            def _opt_float(value: Any) -> Optional[float]:
                if value is None or pd_isna(value):
                    return None
                parsed = float(value)
                # 非有限值（±inf）不是测量结果：缺失/不可用统一输出 null，
                # 避免响应体出现 JSON Infinity（issue #170）。
                return parsed if math.isfinite(parsed) else None

            def _typed_price(value: Any) -> Optional[float]:
                """价格字段：None/NaN/±inf/非正都不可用，不伪造 0（issue #170）。"""
                if value is None or pd_isna(value):
                    return None
                parsed = float(value)
                return parsed if math.isfinite(parsed) and parsed > 0 else None

            data: List[Dict[str, Any]] = []
            for _, row in df.iterrows():
                row_dict: Dict[str, Any] = dict(row)
                # 日期缺失/NaT 的异型行整行跳过（strftime 前判定），有效兄弟行保留；
                # 不伪造日期（issue #170）。
                raw_date = row_dict.get("date")
                if raw_date is None or pd_isna(raw_date):
                    logger.warning(
                        "获取 %s 历史数据: 日期缺失的 K 线行已跳过", stock_code
                    )
                    continue
                date_str: str = (
                    raw_date.strftime("%Y-%m-%d")
                    if hasattr(raw_date, "strftime")
                    else str(raw_date)
                )

                prices = {
                    field: _typed_price(row_dict.get(field))
                    for field in ("open", "high", "low", "close")
                }
                # 价格 K 线四字段必须同为有限正值：任一坏字段会使整根 K 线失真
                # （孤儿 OHLC 造出错误蜡烛），整行跳过；量/额缺失不影响保留。
                if any(price is None for price in prices.values()):
                    logger.warning(
                        "获取 %s 历史数据: 价格字段无效的 K 线行(%s)已跳过",
                        stock_code,
                        date_str,
                    )
                    continue

                data.append(
                    {
                        "date": date_str,
                        "open": prices["open"],
                        "high": prices["high"],
                        "low": prices["low"],
                        "close": prices["close"],
                        "volume": _opt_float(row_dict.get("volume")),
                        "amount": _opt_float(row_dict.get("amount")),
                        "change_percent": _opt_float(row_dict.get("pct_chg")),
                    }
                )

            return {
                "stock_code": stock_code,
                "stock_name": stock_name,
                "period": period,
                "data": data,
            }

        except ImportError:
            logger.warning("DataFetcherManager 未找到，返回空数据")
            return {"stock_code": stock_code, "period": period, "data": []}
        except Exception as e:
            logger.error(f"获取历史数据失败: {e}", exc_info=True)
            return {"stock_code": stock_code, "period": period, "data": []}

    def _get_placeholder_quote(self, stock_code: str) -> Dict[str, Any]:
        """
        获取占位行情数据（用于测试）

        Args:
            stock_code: 股票代码

        Returns:
            占位行情数据
        """
        return {
            "stock_code": stock_code,
            "stock_name": f"股票{stock_code}",
            "current_price": 0.0,
            "change": None,
            "change_percent": None,
            "open": None,
            "high": None,
            "low": None,
            "prev_close": None,
            "volume": None,
            "amount": None,
            "update_time": datetime.now().isoformat(),
        }
