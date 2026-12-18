# -*- coding: utf-8 -*-
"""
===================================
大盘复盘分析模块
===================================

职责：
1. 获取大盘指数数据（上证、深证、创业板）
2. 搜索市场新闻形成复盘情报
3. 使用大模型生成每日大盘复盘报告
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Optional, Dict, Any, List, cast

import pandas as pd

from src.config import get_config
from src.report_language import normalize_report_language
from src.search_service import SearchService
from src.core.market_evidence import build_market_evidence, render_evidence_section
from src.core.market_profile import get_profile, MarketProfile
from src.core.market_strategy import get_market_strategy_blueprint
from src.schemas.market_light import (
    MarketLightDataQuality,
    MarketLightSnapshot,
    MarketRegion,
)
from src.services.run_diagnostics import record_llm_run, record_llm_run_started
from data_provider.base import DataFetcherManager

logger = logging.getLogger(__name__)


_ENGLISH_SECTION_PATTERNS = {
    "market_summary": r"###\s*(?:1\.\s*)?Market Summary",
    "index_commentary": r"###\s*(?:2\.\s*)?(?:Index Commentary|Major Indices)",
    "sector_highlights": r"###\s*(?:4\.\s*)?(?:Sector Highlights|Sector/Theme Highlights)",
}

_CHINESE_SECTION_PATTERNS = {
    "market_summary": r"###\s*一、(?:盘面总览|市场总结)",
    "index_commentary": r"###\s*二、(?:指数结构|指数点评|主要指数)",
    "sector_highlights": r"###\s*三、(?:板块主线|热点解读|板块表现)",
    "funds_sentiment": r"###\s*四、(?:资金与情绪|资金动向)",
    "news_catalysts": r"###\s*五、(?:消息催化|后市展望)",
}


@dataclass
class MarketIndex:
    """大盘指数数据"""

    code: str  # 指数代码
    name: str  # 指数名称
    # issue #177 复审：None 表示源端未返回可核实的观察价（不产 0.0 占位）。
    current: Optional[float] = 0.0  # 当前点位；缺失为 None
    change: float = 0.0  # 涨跌点数
    # issue #177：None 表示源端未提供可信涨跌幅（明确缺失），真实平盘为 0.0。
    change_pct: Optional[float] = 0.0  # 涨跌幅(%)；缺失为 None
    open: float = 0.0  # 开盘点位
    high: float = 0.0  # 最高点位
    low: float = 0.0  # 最低点位
    prev_close: float = 0.0  # 昨收点位
    volume: float = 0.0  # 成交量（手）
    amount: float = 0.0  # 成交额（元）
    amplitude: float = 0.0  # 振幅(%)
    # issue #177：逐条观测证据；来源未提供时保持未知。
    observed_at: Optional[str] = None  # 源端观测时点
    observed_trade_date: Optional[str] = None  # 源端交易日
    source: Optional[str] = None  # 实际成功的接口标识

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "current": self.current,
            "change": self.change,
            "change_pct": self.change_pct,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "volume": self.volume,
            "amount": self.amount,
            "amplitude": self.amplitude,
            "observed_at": self.observed_at,
            "observed_trade_date": self.observed_trade_date,
            "source": self.source,
        }


@dataclass
class MarketOverview:
    """市场概览数据"""

    date: str  # 日期
    indices: List[MarketIndex] = field(default_factory=list)  # 主要指数
    # issue #171：市场统计逐字段可空——None 表示源端未取得该字段，
    # 真实零（含 0.0）原样保留；渲染与评分不得把缺失折算为零。
    up_count: Optional[int] = None  # 上涨家数
    down_count: Optional[int] = None  # 下跌家数
    flat_count: Optional[int] = None  # 平盘家数
    limit_up_count: Optional[int] = None  # 涨停家数
    limit_down_count: Optional[int] = None  # 跌停家数
    total_amount: Optional[float] = None  # 两市成交额（亿元）
    # north_flow: float = 0.0           # 北向资金净流入（亿元）- 已废弃，接口不可用

    # 板块涨幅榜
    top_sectors: List[Dict[str, Any]] = field(default_factory=list)  # 涨幅前5板块
    bottom_sectors: List[Dict[str, Any]] = field(default_factory=list)  # 跌幅前5板块

    stats_observed_trade_date: Optional[str] = None  # 源端交易日；未提供保持未知
    stats_observed_at: Optional[str] = None  # 源端观测时点；未提供保持未知

    # issue #177：字段组组时钟与统计包来源（价格组为家数背书，金额组独立）。
    breadth_observed_at: Optional[str] = None  # 价格组（家数/涨跌停）观测时点（组内最新）
    breadth_first_observed_at: Optional[str] = None  # 价格组组内最早已证贡献行时点
    breadth_observed_trade_date: Optional[str] = None  # 价格组交易日
    amount_observed_at: Optional[str] = None  # 金额组观测时点（组内最新）
    amount_first_observed_at: Optional[str] = None  # 金额组组内最早已证贡献行时点
    amount_observed_trade_date: Optional[str] = None  # 金额组交易日
    stats_source: Optional[str] = None  # 实际成功的统计接口标识
    # issue #177 复审：统计包是否携带字段组键。新包显式未知保持未知，
    # 不回填整包时点；仅无组键的旧包读取整包观察（旧读档兼容）。
    stats_has_group_clocks: bool = False

    @property
    def has_market_stats(self) -> bool:
        """区分供应商真实响应与概览对象的未取数默认值。"""
        return any(
            value is not None
            for value in (
                self.up_count,
                self.down_count,
                self.flat_count,
                self.limit_up_count,
                self.limit_down_count,
                self.total_amount,
            )
        )


@dataclass
class MarketLightReviewResult:
    """Internal market-review parts built from one overview fetch."""

    overview: MarketOverview
    report: str
    market_light_snapshot: Dict[str, Any]
    structured_payload: Dict[str, Any] = field(default_factory=dict)


class MarketAnalyzer:
    """
    大盘复盘分析器

    功能：
    1. 获取大盘指数实时行情
    2. 获取市场涨跌统计
    3. 获取板块涨跌榜
    4. 搜索市场新闻
    5. 生成大盘复盘报告
    """

    def __init__(
        self,
        search_service: Optional[SearchService] = None,
        analyzer: Any = None,
        region: str = "cn",
        config: Optional[Any] = None,
    ):
        """
        初始化大盘分析器

        Args:
            search_service: 搜索服务实例
            analyzer: AI分析器实例（用于调用LLM）
            region: 市场区域 cn=A股 us=美股
            config: 本次复盘使用的配置；未传时读取全局配置
        """
        self.config = config or get_config()
        self.search_service = search_service
        self.analyzer = analyzer
        self.data_manager = DataFetcherManager()
        self.region: MarketRegion = (
            region if region in ("cn", "us", "hk") else "cn"  # type: ignore[assignment]
        )
        self.profile: MarketProfile = get_profile(self.region)
        self.strategy = get_market_strategy_blueprint(self.region)

    def _log_context(self) -> str:
        return f"component=market_review region={self.region}"

    def _get_review_language(self) -> str:
        return normalize_report_language(
            getattr(getattr(self, "config", None), "report_language", "zh")
        )

    def _get_template_review_language(self) -> str:
        return normalize_report_language(
            getattr(getattr(self, "config", None), "report_language", "zh")
        )

    def _get_market_scope_name(self, review_language: str | None = None) -> str:
        review_language = review_language or self._get_review_language()
        if self.region == "us":
            return "US market" if review_language == "en" else "美股市场"
        if self.region == "hk":
            return "Hong Kong market" if review_language == "en" else "港股市场"
        if review_language == "en":
            return "A-share market"
        return "A股市场"

    def _get_turnover_unit_label(self) -> str:
        """Return the turnover unit label for the current market/language."""
        if self.region == "us":
            return "USD bn" if self._get_review_language() == "en" else "十亿美元"
        if self.region == "hk":
            return "HKD bn" if self._get_review_language() == "en" else "十亿港元"
        return "CNY 100m" if self._get_review_language() == "en" else "亿"

    def _format_turnover_value(self, amount_raw: float) -> str:
        """Format raw turnover according to market-specific units."""
        if amount_raw == 0.0:
            return "N/A"
        if self.region in ("us", "hk"):
            return f"{amount_raw / 1e9:.2f}"
        if amount_raw > 1e6:
            return f"{amount_raw / 1e8:.0f}"
        return f"{amount_raw:.0f}"

    def _get_index_change_arrow(self, change_pct: float) -> str:
        if change_pct == 0:
            return "⚪"
        color_scheme = getattr(
            getattr(self, "config", None), "market_review_color_scheme", "green_up"
        )
        if color_scheme == "red_up":
            return "🔴" if change_pct > 0 else "🟢"
        return "🟢" if change_pct > 0 else "🔴"

    def _get_review_title(self, date: str) -> str:
        if self._get_review_language() == "en":
            market_names = {"us": "US Market Recap", "hk": "HK Market Recap"}
            market_name = market_names.get(self.region, "A-share Market Recap")
            return f"## {date} {market_name}"
        return f"## {date} 大盘复盘"

    def _get_index_hint(self) -> str:
        if self._get_review_language() == "en":
            if self.region == "us":
                return "Analyze the key moves in the S&P 500, Nasdaq, Dow, and other major indices."
            if self.region == "hk":
                return "Analyze the key moves in the HSI, Hang Seng Tech, HSCEI, and other major indices."
            return "Analyze the price action in the SSE, SZSE, ChiNext, and other major indices."
        return self.profile.prompt_index_hint

    def _get_strategy_prompt_block(self) -> str:
        if self.region == "hk" and self._get_review_language() == "en":
            return """## Strategy Blueprint: Hong Kong Market Regime Strategy
Focus on HSI trend, southbound flow dynamics, and sector rotation to define next-session risk posture.

### Strategy Principles
- Read market regime from HSI, HSTECH, and HSCEI alignment first.
- Track southbound capital flow as a key sentiment driver.
- Translate recap into actionable risk-on/risk-off stance with clear invalidation points.

### Analysis Dimensions
- Trend Regime: Classify the market as momentum, range, or risk-off.
  - Are HSI/HSTECH/HSCEI directionally aligned
  - Did volume confirm the move
  - Are key index levels reclaimed or lost
- Capital Flows: Map southbound flow and macro narrative into equity risk appetite.
  - Southbound net flow direction and magnitude
  - USD/HKD and China policy implications
  - Breadth and leadership concentration
- Sector Themes: Identify persistent leaders and vulnerable laggards.
  - Tech/internet platform trend persistence
  - Financials/property sensitivity to policy shifts
  - Defensive vs growth factor rotation

### Action Framework
- Risk-on: broad index breakout with expanding southbound participation.
- Neutral: mixed index signals; focus on selective relative strength.
- Risk-off: failed breakouts and rising volatility; prioritize capital preservation."""
        if self.region == "us" and self._get_review_language() == "zh":
            return """## 美股市场三段式复盘策略
聚焦指数趋势、宏观叙事与板块轮动，给出次日风控与仓位框架。

### 策略原则
- 先看标普500、纳斯达克、道琼斯是否同向，确认主线是否一致。
- 结合宏观与流动性指标，识别风险偏好是修复还是转弱。
- 将复盘输出映射为“进攻/均衡/防守”动作建议，并给出明确触发失效条件。

### 分析维度
- 趋势结构：明确市场处于上冲、震荡还是防守转向，判断是否存在关键支撑位背离。
- 资金与情绪：区分宏观政策、货币面与波动率对权益风险的影响。
- 主题线索：识别持续性最强的主题与板块轮动是否形成可交易主线。

### 行动框架
- 进攻：主板块联动上行且量能/风险位同步改善。
- 均衡：指数分化或量能未明显放大，仓位保守执行。
- 防守：突破失守且波动率抬升时，优先减码并保留反弹可交易性。"""
        if not (self.region == "cn" and self._get_review_language() == "en"):
            return self.strategy.to_prompt_block()
        return """## Strategy Blueprint: A-share Three-Phase Recap Strategy
Focus on index trend, liquidity, and sector rotation to shape the next-session trading plan.

### Strategy Principles
- Read index direction first, then confirm liquidity structure, and finally test sector persistence.
- Every conclusion must map to position sizing, trading pace, and risk-control actions.
- Base judgments on today's data and the latest 3-day news flow without inventing unverified information.

### Analysis Dimensions
- Trend Structure: Determine whether the market is in an uptrend, range, or defensive phase.
  - Are the SSE, SZSE, and ChiNext moving in the same direction
  - Is the market advancing on expanding volume or slipping on contracting volume
  - Have key support or resistance levels been reclaimed or broken
- Liquidity & Sentiment: Identify near-term risk appetite and market temperature.
  - Advance/decline breadth and limit-up/limit-down structure
  - Whether turnover is expanding or fading
  - Whether high-beta leaders are showing divergence
- Leading Themes: Distill tradable leadership and areas to avoid.
  - Whether leading sectors have clear event catalysts
  - Whether sector leaders are pulling the group higher
  - Whether weakness is broadening across lagging sectors

### Action Framework
- Offensive: indices rise in sync, turnover expands, and core themes strengthen.
- Balanced: index divergence or low-volume consolidation; keep sizing controlled and wait for confirmation.
- Defensive: indices weaken and laggards broaden; prioritize risk control and de-risking."""

    def _get_strategy_markdown_block(self, review_language: str | None = None) -> str:
        review_language = review_language or self._get_review_language()
        if self.region == "hk" and review_language == "en":
            return """### 6. Strategy Framework
- **Trend Regime**: Classify the market as momentum, range, or risk-off based on HSI/HSTECH/HSCEI alignment.
- **Capital Flows**: Track southbound flow direction and macro narrative for risk appetite signals.
- **Sector Themes**: Focus on tech/internet platform persistence and financials/property policy sensitivity.
"""
        if self.region == "us" and review_language == "zh":
            return """### 六、策略框架
- **趋势结构**：判断市场在进攻、震荡与防守中的状态是否一致。
- **资金与情绪**：结合波动率、宽度和主题轮动评估风险偏好。
- **主题主线**：识别可延续和可放大的行业主线与防守线索。
"""
        if not (self.region == "cn" and review_language == "en"):
            return self.strategy.to_markdown_block()
        return """### 6. Strategy Framework
- **Trend Structure**: Determine whether the market is in an uptrend, range, or defensive phase.
- **Liquidity & Sentiment**: Track breadth, turnover expansion, and whether leaders are diverging.
- **Leading Themes**: Focus on sectors with catalysts and sustained leadership while avoiding broadening weakness.
"""

    def _get_market_mood_text(
        self, mood_key: str, review_language: str | None = None
    ) -> str:
        review_language = review_language or self._get_review_language()
        if review_language == "en":
            mapping = {
                "strong_up": "strong gains",
                "mild_up": "moderate gains",
                "mild_down": "mild losses",
                "strong_down": "clear weakness",
                "range": "range-bound trading",
            }
        else:
            mapping = {
                "strong_up": "强势上涨",
                "mild_up": "小幅上涨",
                "mild_down": "小幅下跌",
                "strong_down": "明显下跌",
                "range": "震荡整理",
            }
        return mapping[mood_key]

    def get_market_overview(self) -> MarketOverview:
        """
        获取市场概览数据

        Returns:
            MarketOverview: 市场概览数据对象
        """
        today = datetime.now().strftime("%Y-%m-%d")
        overview = MarketOverview(date=today)

        # 1. 获取主要指数行情（按 region 切换 A 股/美股）
        overview.indices = self._get_main_indices()

        # 2. 获取涨跌统计（A 股有，美股无等效数据）
        if self.profile.has_market_stats:
            self._get_market_statistics(overview)

        # 3. 获取板块涨跌榜（A 股有，美股暂无）
        if self.profile.has_sector_rankings:
            self._get_sector_rankings(overview)

        # 4. 获取北向资金（可选）
        # self._get_north_flow(overview)

        return overview

    def _get_main_indices(self) -> List[MarketIndex]:
        """获取主要指数实时行情"""
        indices = []

        try:
            logger.info(
                "[大盘] %s action=get_main_indices status=start", self._log_context()
            )

            # 使用 DataFetcherManager 获取指数行情（按 region 切换）
            data_list = self.data_manager.get_main_indices(region=self.region)

            if data_list:
                for item in data_list:
                    index = MarketIndex(
                        code=item["code"],
                        name=item["name"],
                        current=item["current"],
                        change=item["change"],
                        change_pct=item.get("change_pct"),
                        open=item["open"],
                        high=item["high"],
                        low=item["low"],
                        prev_close=item["prev_close"],
                        volume=item["volume"],
                        amount=item["amount"],
                        amplitude=item["amplitude"],
                        observed_at=item.get("observed_at"),
                        observed_trade_date=item.get("observed_trade_date"),
                        source=item.get("source"),
                    )
                    indices.append(index)

            if not indices:
                logger.warning(
                    "[大盘] %s action=get_main_indices status=empty",
                    self._log_context(),
                )
            else:
                logger.info(
                    "[大盘] %s action=get_main_indices status=success count=%d",
                    self._log_context(),
                    len(indices),
                )

        except Exception as e:
            logger.error(
                "[大盘] %s action=get_main_indices status=failed error=%s",
                self._log_context(),
                e,
            )

        return indices

    def _get_market_statistics(self, overview: MarketOverview) -> Any:
        """获取市场涨跌统计"""
        try:
            logger.info(
                "[大盘] %s action=get_market_stats status=start", self._log_context()
            )

            stats = self.data_manager.get_market_stats(
                purpose=f"market_review:{self.region}"
            )

            if stats:
                overview.up_count = stats.get("up_count")
                overview.down_count = stats.get("down_count")
                overview.flat_count = stats.get("flat_count")
                overview.limit_up_count = stats.get("limit_up_count")
                overview.limit_down_count = stats.get("limit_down_count")
                overview.total_amount = stats.get("total_amount")
                overview.stats_observed_trade_date = stats.get("observed_trade_date")
                overview.stats_observed_at = stats.get("observed_at")
                # issue #177：字段组组时钟与来源（键缺省视为未知，旧包兼容）。
                overview.stats_has_group_clocks = (
                    "breadth_observed_at" in stats or "amount_observed_at" in stats
                )
                overview.breadth_observed_at = stats.get("breadth_observed_at")
                overview.breadth_first_observed_at = stats.get("breadth_first_observed_at")
                overview.breadth_observed_trade_date = stats.get("breadth_observed_trade_date")
                overview.amount_observed_at = stats.get("amount_observed_at")
                overview.amount_first_observed_at = stats.get("amount_first_observed_at")
                overview.amount_observed_trade_date = stats.get("amount_observed_trade_date")
                overview.stats_source = stats.get("source")

                logger.info(
                    "[大盘] %s action=get_market_stats status=success up=%s down=%s flat=%s "
                    "limit_up=%s limit_down=%s amount=%s observed_date=%s",
                    self._log_context(),
                    overview.up_count,
                    overview.down_count,
                    overview.flat_count,
                    overview.limit_up_count,
                    overview.limit_down_count,
                    overview.total_amount if overview.total_amount is not None else "missing",
                    overview.stats_observed_trade_date or "unknown",
                )
            else:
                logger.warning(
                    "[大盘] %s action=get_market_stats status=empty",
                    self._log_context(),
                )

        except Exception as e:
            logger.error(
                "[大盘] %s action=get_market_stats status=failed error=%s",
                self._log_context(),
                e,
            )

    def _get_sector_rankings(self, overview: MarketOverview) -> Any:
        """获取板块涨跌榜"""
        try:
            logger.info(
                "[大盘] %s action=get_sector_rankings status=start", self._log_context()
            )

            top_sectors, bottom_sectors = self.data_manager.get_sector_rankings(5)

            if top_sectors or bottom_sectors:
                overview.top_sectors = top_sectors
                overview.bottom_sectors = bottom_sectors

                logger.info(
                    "[大盘] %s action=get_sector_rankings status=success top=%s bottom=%s",
                    self._log_context(),
                    [s["name"] for s in overview.top_sectors],
                    [s["name"] for s in overview.bottom_sectors],
                )
            else:
                logger.warning(
                    "[大盘] %s action=get_sector_rankings status=empty",
                    self._log_context(),
                )

        except Exception as e:
            logger.error(
                "[大盘] %s action=get_sector_rankings status=failed error=%s",
                self._log_context(),
                e,
            )

    # def _get_north_flow(self, overview: MarketOverview):
    #     """获取北向资金流入"""
    #     try:
    #         logger.info("[大盘] 获取北向资金...")
    #
    #         # 获取北向资金数据
    #         df = ak.stock_hsgt_north_net_flow_in_em(symbol="北上")
    #
    #         if df is not None and not df.empty:
    #             # 取最新一条数据
    #             latest = df.iloc[-1]
    #             if '当日净流入' in df.columns:
    #                 overview.north_flow = float(latest['当日净流入']) / 1e8  # 转为亿元
    #             elif '净流入' in df.columns:
    #                 overview.north_flow = float(latest['净流入']) / 1e8
    #
    #             logger.info(f"[大盘] 北向资金净流入: {overview.north_flow:.2f}亿")
    #
    #     except Exception as e:
    #         logger.warning(f"[大盘] 获取北向资金失败: {e}")

    def search_market_news(self) -> List[Dict[str, Any]]:
        """
        搜索市场新闻

        Returns:
            新闻列表
        """
        if not self.search_service:
            logger.warning(
                "[大盘] %s action=search_market_news status=skipped reason=no_search_service",
                self._log_context(),
            )
            return []

        all_news = []

        # 按 region 使用不同的新闻搜索词
        search_queries = self.profile.news_queries
        review_language = self._get_review_language()
        market_names = {
            "cn": "大盘" if review_language == "zh" else "A-share market",
            "us": "美股市场" if review_language == "zh" else "US market",
            "hk": "港股市场" if review_language == "zh" else "HK market",
        }

        try:
            logger.info(
                "[大盘] %s action=search_market_news status=start", self._log_context()
            )

            # 根据 region 设置搜索上下文名称，避免美股搜索被解读为 A 股语境
            market_name = market_names.get(self.region, "大盘")
            for query in search_queries:
                response = self.search_service.search_stock_news(
                    stock_code="market",
                    stock_name=market_name,
                    max_results=3,
                    focus_keywords=query.split(),
                )
                if response and response.results:
                    all_news.extend(response.results)
                    logger.info(
                        "[大盘] %s action=search_market_news status=query_success count=%d",
                        self._log_context(),
                        len(response.results),
                    )

            logger.info(
                "[大盘] %s action=search_market_news status=success count=%d",
                self._log_context(),
                len(all_news),
            )

        except Exception as e:
            logger.error(
                "[大盘] %s action=search_market_news status=failed error=%s",
                self._log_context(),
                e,
            )

        return cast(List[Dict[str, Any]], all_news)

    def generate_market_review(
        self,
        overview: MarketOverview,
        news: List[Any],
        evidence: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        使用大模型生成大盘复盘报告

        Args:
            overview: 市场概览数据
            news: 市场新闻列表 (SearchResult 对象列表)
            evidence: 本次运行已派生的证据投影（可选；缺省自行派生一次）

        Returns:
            大盘复盘报告文本
        """
        if self.profile.has_market_stats and self.region == "cn":
            # issue #177 复审：正文来自确定性模板（受控判断唯一入口），保留
            # 一次既有 generate_text() 作为新闻选取排序——模型可观测地把有效
            # 条目提到「消息催化」首位，却没有可写入受控判断的自由文本位；
            # 选取失败或无新闻回退原顺序。不新增调用次数与配置；港美股路径
            # 保持不变。
            news_order = self._model_news_selection(news)
            logger.info(
                "[大盘] %s action=generate_review status=deterministic_template news_selected=%s",
                self._log_context(),
                bool(news_order),
            )
            report = self._generate_template_review(overview, news, news_order=news_order)
        else:
            report = self._generate_market_review_text(overview, news)
        report = self._append_evidence_section(report, overview, evidence)
        return self._apply_market_stats_limits(report, overview)

    def _build_market_evidence(self, overview: MarketOverview) -> Dict[str, Any]:
        """把概览观测元数据投影为可比性判定与受控推断（issue #177）。

        同一次复盘只派生一次：投影结果挂回概览，报告章节与 payload 共用
        同一份证据对象（单例事实/条件来源）。新包（含组键）读取分组事实，
        显式未知保持未知；无组键的旧包沿用整包观察（旧读档兼容，不为新
        显示背书）。
        """
        from src.core.market_observation import GroupClock

        has_stats = bool(self.profile.has_market_stats and overview.has_market_stats)
        if not has_stats:
            breadth_clock = None
            amount_clock = None
        elif overview.stats_has_group_clocks:
            breadth_clock = GroupClock(
                latest_at=overview.breadth_observed_at,
                earliest_at=overview.breadth_first_observed_at,
                trade_date=overview.breadth_observed_trade_date,
            )
            amount_clock = GroupClock(
                latest_at=overview.amount_observed_at,
                earliest_at=overview.amount_first_observed_at,
                trade_date=overview.amount_observed_trade_date,
            )
        else:
            breadth_clock = GroupClock(
                latest_at=overview.stats_observed_at,
                earliest_at=None,
                trade_date=overview.stats_observed_trade_date,
            )
            amount_clock = GroupClock(
                latest_at=overview.stats_observed_at,
                earliest_at=None,
                trade_date=overview.stats_observed_trade_date,
            )
        raw_ttl = getattr(self.config, "realtime_cache_ttl", None)
        proximity_seconds = (
            int(raw_ttl)
            if isinstance(raw_ttl, (int, float)) and not isinstance(raw_ttl, bool)
            else 600
        )
        evidence = build_market_evidence(
            indices=[idx.to_dict() for idx in overview.indices],
            breadth_counts=(
                {
                    "up": overview.up_count,
                    "down": overview.down_count,
                    "flat": overview.flat_count,
                    "limit_up": overview.limit_up_count,
                    "limit_down": overview.limit_down_count,
                }
                if has_stats
                else None
            ),
            total_amount=overview.total_amount if has_stats else None,
            breadth_clock=breadth_clock,
            amount_clock=amount_clock,
            source=overview.stats_source if has_stats else None,
            proximity_seconds=proximity_seconds,
        )
        return evidence

    _NEWS_SELECTION_LIMIT = 5
    _NEWS_SELECTION_POOL = 8

    def _model_news_selection(self, news: List[Any]) -> Optional[List[int]]:
        """让既有模型按编号选取并排序关注新闻（issue #177 复审最小接缝）。

        只输出受控 JSON（``{"selected": [编号...]}``），编号必须落在已提供
        列表内且不重复；渲染复用既有结构化条目的标题/来源/日期/链接，模型
        没有可写入受控判断的自由文本位。解析失败、编号无法确认、无响应或
        无新闻时返回 ``None``（保留原顺序），不增加调用次数与配置。
        """
        if not news or not self.analyzer or not self.analyzer.is_available():
            return None
        entries = list(news)[: self._NEWS_SELECTION_POOL]
        language = self._get_review_language()
        listing_lines = []
        for number, item in enumerate(entries, 1):
            title = self._compact_news_text(self._get_news_field(item, "title"), limit=90)
            source = self._compact_news_text(self._get_news_field(item, "source"), limit=40)
            published = self._compact_news_text(
                self._get_news_field(item, "published_date"), limit=20
            )
            meta = " / ".join(part for part in (source, published) if part)
            listing_lines.append(f"[{number}] {title}" + (f"（{meta}）" if meta else ""))
        if language == "en":
            prompt = (
                "You are the review news editor. Numbered news items:\n"
                + "\n".join(listing_lines)
                + '\nReturn ONLY a JSON object like {"selected": [number, ...]}: pick the items '
                "most relevant to the next trading session, ordered by value, at most "
                f"{self._NEWS_SELECTION_LIMIT} items, numbers must exist in the list. No other text."
            )
        else:
            prompt = (
                "你是复盘新闻编辑。编号新闻列表：\n"
                + "\n".join(listing_lines)
                + '\n只输出一个 JSON 对象，形如 {"selected": [编号, ...]}：挑出对下一交易日'
                "最值得关注的新闻并按关注价值从高到低排序，"
                f"最多 {self._NEWS_SELECTION_LIMIT} 条，编号必须落在列表内。除该 JSON 外不要输出任何文字。"
            )
        llm_started_at = time.perf_counter()
        try:
            record_llm_run_started(
                provider="litellm",
                model=getattr(self.config, "litellm_model", None),
                call_type="market_review",
            )
            response = self.analyzer.generate_text(prompt, max_tokens=256, temperature=0.0)
        except Exception as exc:
            record_llm_run(
                success=False,
                provider="litellm",
                model=getattr(self.config, "litellm_model", None),
                call_type="market_review",
                duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
                error_type=type(exc).__name__,
                error_message=exc,
            )
            return None
        record_llm_run(
            success=bool(response),
            provider="litellm",
            model=getattr(self.config, "litellm_model", None),
            call_type="market_review",
            duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
            error_type=None if response else "EmptyResponse",
            error_message=None if response else "empty news selection response",
        )
        return self._parse_news_selection(response, len(entries))

    def _parse_news_selection(
        self, response: Optional[str], total: int
    ) -> Optional[List[int]]:
        """校验模型选取 JSON；编号无法确认一律回退原顺序。"""
        if not response:
            return None
        text = str(response).strip()
        candidate: Any = None
        try:
            candidate = json.loads(text)
        except ValueError:
            match = re.search(r"\{.*\}", text, flags=re.DOTALL)
            if match:
                try:
                    candidate = json.loads(match.group())
                except ValueError:
                    return None
        if not isinstance(candidate, dict):
            return None
        selected = candidate.get("selected")
        if not isinstance(selected, list):
            return None
        indices: List[int] = []
        for value in selected:
            if isinstance(value, bool) or not isinstance(value, int):
                return None
            if not 1 <= value <= total:
                return None
            if value - 1 in indices:
                return None
            indices.append(value - 1)
        if not indices:
            return None
        return indices[: self._NEWS_SELECTION_LIMIT]

    def _append_evidence_section(
        self,
        report: str,
        overview: MarketOverview,
        evidence: Optional[Dict[str, Any]] = None,
    ) -> str:
        """在模型/模板正文之后追加确定性证据章节（Web/Markdown/通知共用）。"""
        if not (self.profile.has_market_stats and self.region == "cn"):
            return report
        if evidence is None:
            evidence = self._build_market_evidence(overview)
        section = render_evidence_section(
            evidence,
            language=self._get_review_language(),
            amount_unit=self._get_turnover_unit_label(),
        )
        return f"{(report or '').rstrip()}\n\n{section}\n"

    def _generate_market_review_text(
        self, overview: MarketOverview, news: List[Any]
    ) -> str:
        if not self.analyzer or not self.analyzer.is_available():
            logger.warning(
                "[大盘] %s action=generate_review status=fallback_template reason=no_analyzer",
                self._log_context(),
            )
            return self._generate_template_review(overview, news)

        # 构建 Prompt
        prompt = self._build_review_prompt(overview, news)

        logger.info(
            "[大盘] %s action=generate_review status=start", self._log_context()
        )
        # Use the public generate_text() entry point - never access private analyzer attributes.
        llm_started_at = time.perf_counter()
        try:
            record_llm_run_started(
                provider="litellm",
                model=getattr(self.config, "litellm_model", None),
                call_type="market_review",
            )
            review = self.analyzer.generate_text(
                prompt, max_tokens=8192, temperature=0.7
            )
        except Exception as exc:
            record_llm_run(
                success=False,
                provider="litellm",
                model=getattr(self.config, "litellm_model", None),
                call_type="market_review",
                duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
                error_type=type(exc).__name__,
                error_message=exc,
            )
            raise

        record_llm_run(
            success=bool(review),
            provider="litellm",
            model=getattr(self.config, "litellm_model", None),
            call_type="market_review",
            duration_ms=int((time.perf_counter() - llm_started_at) * 1000),
            error_type=None if review else "EmptyResponse",
            error_message=None if review else "empty market review response",
        )

        if review:
            logger.info(
                "[大盘] %s action=generate_review status=success length=%d",
                self._log_context(),
                len(review),
            )
            # Inject structured data tables into LLM prose sections
            return self._inject_data_into_review(review, overview, news)

        logger.warning(
            "[大盘] %s action=generate_review status=fallback_template reason=empty_llm_response",
            self._log_context(),
        )
        return self._generate_template_review(overview, news)

    def _market_stats_limit_lines(self, overview: MarketOverview) -> List[str]:
        """按逐字段可用性构造数据边界披露行；无缺失时为空。"""
        if not self.profile.has_market_stats:
            return []
        language = self._get_review_language()
        lines: List[str] = []
        if not overview.has_market_stats:
            lines.append(
                "行情源未返回本次市场统计，涨跌家数、涨跌停家数和两市成交额暂无数据。"
                if language != "en"
                else "Quote providers returned no market statistics. Advance/decline counts, limit-up/down counts, and aggregate turnover are unavailable."
            )
            return lines
        if overview.up_count is None:
            lines.append(
                "涨跌家数本次未取得。" if language != "en" else "Advance/decline counts are unavailable."
            )
        if overview.limit_up_count is None:
            lines.append(
                "涨跌停家数本次未取得。" if language != "en" else "Limit-up/down counts are unavailable."
            )
        if overview.total_amount is None:
            lines.append(
                "两市成交额本次未取得。" if language != "en" else "Aggregate turnover is unavailable."
            )
        disclosure = self._observation_disclosure(overview)
        if disclosure:
            lines.append(disclosure)
        return lines

    def _apply_market_stats_limits(
        self, report: str, overview: MarketOverview
    ) -> str:
        """把统计缺失披露追加到报告尾部；已披露过的条目跳过，其余保留。"""
        lines = self._market_stats_limit_lines(overview)
        fresh_lines = [line for line in lines if line not in report]
        if not fresh_lines:
            return report
        language = self._get_review_language()
        title = "Data Limits" if language == "en" else "数据边界"
        section = f"### {title}\n" + "\n".join(f"- {line}" for line in fresh_lines) + "\n"
        return f"{report.rstrip()}\n\n{section}"

    def build_market_review_payload(
        self,
        overview: MarketOverview,
        news: List[Any],
        report: str,
        market_light_snapshot: Optional[Dict[str, Any]] = None,
        evidence: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Build the structured market-review contract consumed by API, Web, and notifications."""
        language = self._get_review_language()
        sections = self._split_report_sections(report)
        title = (
            self._extract_report_title(report)
            or self._get_review_title(overview.date).lstrip("# ").strip()
        )
        light = market_light_snapshot or self.build_market_light_snapshot(overview)
        # issue #171：payload 是否携带 breadth 跟随统计包逐字段接收情况；
        # 部分缺失保持部分字段（缺的为 null），缺失字段名与源端观测时点一并披露。
        has_breadth_data = bool(self.profile.has_market_stats and overview.has_market_stats)

        payload = {
            "version": 1,
            "kind": "market_review",
            "region": self.region,
            "language": language,
            "title": title,
            "generated_at": datetime.now().isoformat(),
            "date": overview.date,
            "market_scope": self._get_market_scope_name(language),
            "market_light": light,
            "indices": [idx.to_dict() for idx in overview.indices],
            "sectors": {
                "top": list(overview.top_sectors or []),
                "bottom": list(overview.bottom_sectors or []),
            },
            "news": [self._normalize_news_item(item) for item in (news or [])[:8]],
            "sections": sections,
            "markdown_report": report,
        }

        if has_breadth_data:
            breadth = {
                "up_count": overview.up_count,
                "down_count": overview.down_count,
                "flat_count": overview.flat_count,
                "limit_up_count": overview.limit_up_count,
                "limit_down_count": overview.limit_down_count,
                "total_amount": overview.total_amount,
                "turnover_unit": self._get_turnover_unit_label(),
            }
            missing = [
                name
                for name, value in (
                    ("up_count", overview.up_count),
                    ("down_count", overview.down_count),
                    ("flat_count", overview.flat_count),
                    ("limit_up_count", overview.limit_up_count),
                    ("limit_down_count", overview.limit_down_count),
                    ("total_amount", overview.total_amount),
                )
                if value is None
            ]
            if missing:
                breadth["missing"] = missing
            # 观测元数据显式可空：Web/旧消费者按键存在与否识别新格式 payload。
            # issue #177 复审：新包（含组键）只读分组事实，显式未知保持未知；
            # 仅无组键的旧包沿用整包观察（兼容不变，不为新显示背书）。
            if overview.stats_has_group_clocks:
                breadth["observed_trade_date"] = overview.breadth_observed_trade_date
                breadth["observed_at"] = overview.breadth_observed_at
                breadth["first_observed_at"] = overview.breadth_first_observed_at
            else:
                breadth["observed_trade_date"] = overview.stats_observed_trade_date
                breadth["observed_at"] = overview.stats_observed_at
            breadth["amount_observed_trade_date"] = overview.amount_observed_trade_date
            breadth["amount_observed_at"] = overview.amount_observed_at
            breadth["amount_first_observed_at"] = overview.amount_first_observed_at
            payload["breadth"] = breadth

        # issue #177：可核验的结构化证据（逐字段来源/时点 + 可比性判定 +
        # 受控推断）。可选结构，追加至现有 v1 payload；旧消费者忽略未知键。
        if self.profile.has_market_stats and self.region == "cn":
            payload["evidence"] = (
                evidence if evidence is not None else self._build_market_evidence(overview)
            )

        return payload

    @staticmethod
    def _extract_report_title(report: str) -> str:
        for line in (report or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                return stripped.lstrip("#").strip()
        return ""

    @classmethod
    def _split_report_sections(cls, report: str) -> List[Dict[str, str]]:
        text = (report or "").strip()
        if not text:
            return []
        matches = list(re.finditer(r"^(#{2,3})\s+(.+?)\s*$", text, flags=re.MULTILINE))
        if not matches:
            return [{"key": "full_review", "title": "Review", "markdown": text}]

        sections: List[Dict[str, str]] = []
        first_match = matches[0]
        starts_with_report_title = (
            first_match.start() == 0 and first_match.group(1) == "##"
        )
        content_start_index = 1 if starts_with_report_title else 0
        intro_start = first_match.end() if starts_with_report_title else 0
        intro_end = (
            matches[1].start()
            if starts_with_report_title and len(matches) > 1
            else (len(text) if starts_with_report_title else matches[0].start())
        )
        intro = text[intro_start:intro_end].strip()
        if intro:
            sections.append({"key": "overview", "title": "Overview", "markdown": intro})

        for index, match in enumerate(
            matches[content_start_index:], start=content_start_index
        ):
            start = match.end()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            title = match.group(2).strip()
            markdown = text[start:end].strip()
            if not markdown:
                continue
            key = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "_", title).strip("_").lower()
            sections.append(
                {
                    "key": key or f"section_{index + 1}",
                    "title": title,
                    "markdown": markdown,
                }
            )
        return sections

    @classmethod
    def _normalize_news_item(cls, item: Any) -> Dict[str, str]:
        return {
            "title": cls._compact_news_text(
                cls._get_news_field(item, "title"), limit=120
            ),
            "snippet": cls._compact_news_text(
                cls._get_news_field(item, "snippet"), limit=260
            ),
            "source": cls._compact_news_text(
                cls._get_news_field(item, "source"), limit=80
            ),
            "published_date": cls._compact_news_text(
                cls._get_news_field(item, "published_date"), limit=40
            ),
            "url": cls._compact_news_text(cls._get_news_field(item, "url"), limit=240),
        }

    def _inject_data_into_review(
        self,
        review: str,
        overview: MarketOverview,
        news: Optional[List[Any]] = None,
    ) -> str:
        """Inject structured data tables into the corresponding LLM prose sections."""
        # Build data blocks
        stats_block = self._build_stats_block(overview)
        indices_block = self._build_indices_block(overview)
        sector_block = self._build_sector_block(overview)
        patterns = (
            _ENGLISH_SECTION_PATTERNS
            if self._get_review_language() == "en"
            else _CHINESE_SECTION_PATTERNS
        )

        if stats_block:
            review = self._insert_after_section(
                review,
                patterns["market_summary"],
                stats_block,
            )

        if indices_block:
            review = self._insert_after_section(
                review,
                patterns["index_commentary"],
                indices_block,
            )

        if sector_block:
            review = self._insert_after_section(
                review,
                patterns["sector_highlights"],
                sector_block,
            )

        return review

    @staticmethod
    def _insert_after_section(text: str, heading_pattern: str, block: str) -> str:
        """Insert a data block at the end of a markdown section (before the next ### heading)."""
        import re

        # Find the heading
        match = re.search(heading_pattern, text)
        if not match:
            return text
        start = match.end()
        # Find the next ### heading after this one
        next_heading = re.search(r"\n###\s", text[start:])
        if next_heading:
            insert_pos = start + next_heading.start()
        else:
            # No next heading — append at end
            insert_pos = len(text)
        # Insert the block before the next heading, with spacing
        return (
            text[:insert_pos].rstrip()
            + "\n\n"
            + block
            + "\n\n"
            + text[insert_pos:].lstrip("\n")
        )

    @staticmethod
    def _format_stat_value(value: Optional[Any], unavailable_text: str) -> str:
        """统计值渲染：缺失字段显示占位文本，绝不插值 None。"""
        return unavailable_text if value is None else str(value)

    def _observation_disclosure(self, overview: MarketOverview) -> str:
        """已收到统计的源端观测披露（未知显式，Markdown 与 prompt 共用）。

        issue #177：字段组组时钟可用时按分组披露（价格组为家数背书，
        成交额组独立），金额专属行的时点不再冒充家数时点；旧包未提供
        组时钟时沿用整包披露格式（兼容既有去重契约）。
        """
        if not (self.profile.has_market_stats and overview.has_market_stats):
            return ""
        en = self._get_review_language() == "en"
        observed = overview.stats_observed_trade_date
        observed_at = overview.stats_observed_at
        if overview.stats_has_group_clocks:
            # 新包：分组事实逐组披露（存在才显示，显式未知如实标注）。
            breadth_present = (
                overview.breadth_observed_trade_date is not None
                or overview.breadth_observed_at is not None
                or overview.up_count is not None
                or overview.limit_up_count is not None
            )
            amount_present = (
                overview.amount_observed_trade_date is not None
                or overview.amount_observed_at is not None
                or overview.total_amount is not None
            )
            breadth_date = overview.breadth_observed_trade_date
            breadth_at = overview.breadth_observed_at
            amount_date = overview.amount_observed_trade_date
            amount_at = overview.amount_observed_at
            if en:
                parts = []
                if breadth_present:
                    parts.append(
                        f"advance/decline group: {breadth_date or 'unknown'} "
                        f"{breadth_at or 'unknown'}"
                    )
                if amount_present:
                    parts.append(
                        f"turnover group: {amount_date or 'unknown'} {amount_at or 'unknown'}"
                    )
                line = "Market stats source observation — " + "; ".join(parts)
            else:
                parts = []
                if breadth_present:
                    parts.append(
                        f"涨跌家数组：{breadth_date or '未知'} {breadth_at or '未知'}"
                    )
                if amount_present:
                    parts.append(
                        f"成交额组：{amount_date or '未知'} {amount_at or '未知'}"
                    )
                line = "市场统计源端观测——" + "；".join(parts)
        else:
            # 无组键的旧包：沿用整包披露格式（兼容不变）。
            if en:
                line = (
                    f"Market stats source trade date: {observed or 'unknown'}; "
                    f"observed at: {observed_at or 'unknown'}"
                )
            else:
                line = (
                    f"市场统计源端交易日：{observed or '未知'}；观测时点：{observed_at or '未知'}"
                )
        if observed is not None and observed != overview.date:
            if en:
                line += (
                    f" (earlier than report date {overview.date}; "
                    "do not treat as today's session)"
                )
            else:
                line += f"（早于报告日 {overview.date}，勿当作今日盘面）"
        return line

    def _build_stats_block(self, overview: MarketOverview) -> str:
        """Build market statistics block."""
        has_stats = bool(self.profile.has_market_stats and overview.has_market_stats)
        if not has_stats:
            return ""
        if self._get_review_language() == "en":
            light = self.build_market_light_snapshot(overview)
            up_count = overview.up_count
            down_count = overview.down_count
            flat_count = overview.flat_count
            limit_up_count = overview.limit_up_count
            limit_down_count = overview.limit_down_count
            total_amount = overview.total_amount
            breadth_line = (
                f"- **Breadth**: "
                + (
                    f"Advancers {self._format_stat_value(up_count, 'N/A')} / "
                    f"Decliners {self._format_stat_value(down_count, 'N/A')} / "
                    f"Flat {self._format_stat_value(flat_count, 'N/A')}"
                )
                + "; "
                + (
                    f"Limit-up {self._format_stat_value(limit_up_count, 'N/A')} / "
                    f"Limit-down {self._format_stat_value(limit_down_count, 'N/A')}"
                )
                + "; "
                + (
                    f"Turnover {total_amount:.0f} ({self._get_turnover_unit_label()})"
                    if total_amount is not None
                    else "Turnover unavailable"
                )
            )
            lines = [
                f"- **Market Signal**: {light['score']}/100 "
                f"({light['temperature_label']}, {light['label']})",
                f"- **Drivers**: {'; '.join(light['reasons'])}",
                f"- **Guidance**: {light['guidance']}",
                "",
                breadth_line,
            ]
            disclosure = self._observation_disclosure(overview)
            if disclosure:
                lines.append(disclosure)
            return "\n".join(lines)
        light = self.build_market_light_snapshot(overview)
        score, label = light["score"], light["temperature_label"]
        up_count = overview.up_count
        down_count = overview.down_count
        flat_count = overview.flat_count
        limit_up_count = overview.limit_up_count
        limit_down_count = overview.limit_down_count
        total_amount = overview.total_amount
        counts_value = (
            f"{self._format_stat_value(up_count, '暂无')} / "
            f"{self._format_stat_value(down_count, '暂无')} / "
            f"{self._format_stat_value(flat_count, '暂无')}"
        )
        # 基线口径：上涨占比按涨跌家数计，不含平盘；双方齐备且非昨日证据才计算。
        if up_count is not None and down_count is not None and self._today_market_stats_usable(overview):
            participation = up_count + down_count
            up_ratio = (up_count / participation) if participation else 0.0
            counts_row = f"| 上涨/下跌/平盘 | {counts_value} | 上涨占比(不含平盘) {up_ratio:.1%} |"
        elif up_count is not None and down_count is not None:
            counts_row = f"| 上涨/下跌/平盘 | {counts_value} | 源端 {overview.stats_observed_trade_date} 观测，不作今日占比 |"
        else:
            counts_row = f"| 上涨/下跌/平盘 | {counts_value} | 源未返回完整涨跌家数 |"
        limits_value = (
            f"{self._format_stat_value(limit_up_count, '暂无')} / "
            f"{self._format_stat_value(limit_down_count, '暂无')}"
        )
        if limit_up_count is not None and limit_down_count is not None:
            limit_spread = limit_up_count - limit_down_count
            limits_row = f"| 涨停/跌停 | {limits_value} | 涨跌停差 {limit_spread:+d} |"
        else:
            limits_row = f"| 涨停/跌停 | {limits_value} | 源未返回完整涨跌停家数 |"
        if total_amount is not None:
            amount_row = f"| 两市成交额 | {total_amount:.0f} 亿 | {self._describe_turnover(total_amount)} |"
        else:
            amount_row = "| 两市成交额 | 暂无 | 源未返回成交额 |"
        lines = [
            f"- **盘面信号**：{score}/100（{label}，{light['label']}）",
            f"- **信号依据**：{'；'.join(light['reasons'])}",
            f"- **操作建议**：{light['guidance']}",
            "",
            "| 指标 | 数值 | 观察 |",
            "|------|------|------|",
            counts_row,
            limits_row,
            amount_row,
        ]
        disclosure = self._observation_disclosure(overview)
        if disclosure:
            lines.append(f"> {disclosure}")
        return "\n".join(lines)

    def build_market_light_snapshot(self, overview: MarketOverview) -> Dict[str, Any]:
        """Build a deterministic market-light snapshot from structured breadth data."""
        scores = self._build_market_light_scores(overview)
        score = int(scores["score"])
        temperature_label = str(scores["temperature_label"])
        status: Literal["green", "yellow", "red"]
        if score >= 60:
            status = "green"
        elif score >= 40:
            status = "yellow"
        else:
            status = "red"

        if self._get_review_language() == "en":
            label_map = {
                "green": "risk-on",
                "yellow": "balanced",
                "red": "risk-off",
            }
            guidance_map = {
                "green": "Risk appetite is acceptable; focus on leading themes and position discipline.",
                "yellow": "Signals are mixed; keep position sizing moderate and wait for confirmation.",
                "red": "Risk is elevated; prioritize drawdown control and avoid chasing weak rebounds.",
            }
            reasons = self._build_market_light_reasons_en(overview, score)
        else:
            label_map = {
                "green": "可进攻",
                "yellow": "需观察",
                "red": "偏防守",
            }
            guidance_map = {
                "green": "风险偏好尚可，关注主线延续与仓位纪律。",
                "yellow": "信号分化，控制仓位并等待量价确认。",
                "red": "风险偏高，优先控制回撤，避免追高弱反弹。",
            }
            reasons = self._build_market_light_reasons_zh(overview, score)

        snapshot = MarketLightSnapshot(
            region=self.region,
            trade_date=overview.date,
            status=status,
            label=label_map[status],
            score=score,
            temperature_label=temperature_label,
            reasons=reasons,
            guidance=guidance_map[status],
            dimensions=scores["dimensions"],
            data_quality=cast(MarketLightDataQuality, str(scores["data_quality"])),
        )
        return snapshot.model_dump()

    def _build_market_light_reasons_zh(
        self, overview: MarketOverview, score: int
    ) -> List[str]:
        stats_usable = self._today_market_stats_usable(overview)
        participation = (
            overview.up_count + overview.down_count
            if stats_usable
            and overview.up_count is not None
            and overview.down_count is not None
            else 0
        )
        up_ratio = overview.up_count / participation if participation else None
        reasons: List[str] = []
        if up_ratio is not None:
            if up_ratio >= 0.6:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，赚钱效应扩散")
            elif up_ratio <= 0.4:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，亏钱效应较强")
            else:
                reasons.append(f"上涨家数占比 {up_ratio:.0%}，市场分化")
        index_changes = [
            idx.change_pct for idx in overview.indices if idx.change_pct is not None
        ]
        if index_changes:
            avg_change = sum(index_changes) / len(index_changes)
            reasons.append(f"主要指数平均涨跌幅 {avg_change:+.2f}%")
        if (
            stats_usable
            and overview.limit_up_count is not None
            and overview.limit_down_count is not None
            and (overview.limit_up_count or overview.limit_down_count)
        ):
            reasons.append(
                f"涨跌停差 {overview.limit_up_count - overview.limit_down_count:+d}"
            )
        if not reasons and stats_usable and overview.total_amount:
            reasons.append(
                f"成交额 {overview.total_amount:.0f} 亿，{self._describe_turnover(overview.total_amount)}"
            )
        if not reasons:
            reasons.append("结构化涨跌数据有限，按可用行情综合判断")
        return reasons[:4]

    def _build_market_light_reasons_en(
        self, overview: MarketOverview, score: int
    ) -> List[str]:
        stats_usable = self._today_market_stats_usable(overview)
        participation = (
            overview.up_count + overview.down_count
            if stats_usable
            and overview.up_count is not None
            and overview.down_count is not None
            else 0
        )
        up_ratio = overview.up_count / participation if participation else None
        reasons: List[str] = []
        if up_ratio is not None:
            if up_ratio >= 0.6:
                reasons.append(f"advancers ratio {up_ratio:.0%}, breadth is expanding")
            elif up_ratio <= 0.4:
                reasons.append(
                    f"advancers ratio {up_ratio:.0%}, downside pressure dominates"
                )
            else:
                reasons.append(f"advancers ratio {up_ratio:.0%}, breadth is mixed")
        index_changes = [
            idx.change_pct for idx in overview.indices if idx.change_pct is not None
        ]
        if index_changes:
            avg_change = sum(index_changes) / len(index_changes)
            reasons.append(f"average major-index change {avg_change:+.2f}%")
        if (
            stats_usable
            and overview.limit_up_count is not None
            and overview.limit_down_count is not None
            and (overview.limit_up_count or overview.limit_down_count)
        ):
            reasons.append(
                f"limit-up/down spread {overview.limit_up_count - overview.limit_down_count:+d}"
            )
        if not reasons and stats_usable and overview.total_amount:
            reasons.append(
                f"turnover {overview.total_amount:.0f} ({self._get_turnover_unit_label()})"
            )
        if not reasons:
            reasons.append(
                "limited structured breadth data; using available market inputs"
            )
        return reasons[:4]

    def _build_indices_block(self, overview: MarketOverview) -> str:
        """构建指数行情表格"""
        if not overview.indices:
            return ""
        if self._get_review_language() == "en":
            lines = [
                f"| Index | Last | Change % | Open | High | Low | Amplitude | Turnover ({self._get_turnover_unit_label()}) |",
                "|-------|------|----------|------|------|-----|-----------|-----------------|",
            ]
        else:
            lines = [
                "| 指数 | 最新 | 涨跌幅 | 开盘 | 最高 | 最低 | 振幅 | 成交额(亿) |",
                "|------|------|--------|------|------|------|------|-----------|",
            ]
        for idx in overview.indices:
            # issue #177：缺失涨跌幅显示「缺失」，不与真实平盘 ⚪ 混淆。
            if idx.change_pct is None:
                change_cell = "N/A" if self._get_review_language() == "en" else "缺失"
            else:
                arrow = self._get_index_change_arrow(idx.change_pct)
                change_cell = f"{arrow} {idx.change_pct:+.2f}%"
            amount_raw = idx.amount or 0.0
            amount_str = self._format_turnover_value(amount_raw)
            if idx.current is None:
                current_cell = "N/A" if self._get_review_language() == "en" else "缺失"
            else:
                current_cell = f"{idx.current:.2f}"
            lines.append(
                f"| {idx.name} | {current_cell} | {change_cell} | "
                f"{self._format_optional_number(idx.open)} | {self._format_optional_number(idx.high)} | "
                f"{self._format_optional_number(idx.low)} | {self._format_optional_pct(idx.amplitude)} | {amount_str} |"
            )
        return "\n".join(lines)

    def _build_sector_block(self, overview: MarketOverview) -> str:
        """Build sector ranking block."""
        if not overview.top_sectors and not overview.bottom_sectors:
            return ""
        lines = []
        if overview.top_sectors:
            if self._get_review_language() == "en":
                lines.extend(
                    [
                        "#### Leading Sectors",
                        "| Rank | Sector | Change |",
                        "|------|--------|--------|",
                    ]
                )
            else:
                lines.extend(
                    [
                        "#### 领涨板块 Top 5",
                        "| 排名 | 板块 | 涨跌幅 |",
                        "|------|------|--------|",
                    ]
                )
            for rank, sector in enumerate(overview.top_sectors[:5], 1):
                lines.append(
                    f"| {rank} | {sector.get('name', '-')} | {self._format_signed_pct(sector.get('change_pct'))} |"
                )
        if overview.bottom_sectors:
            if lines:
                lines.append("")
            if self._get_review_language() == "en":
                lines.extend(
                    [
                        "#### Lagging Sectors",
                        "| Rank | Sector | Change |",
                        "|------|--------|--------|",
                    ]
                )
            else:
                lines.extend(
                    [
                        "#### 领跌板块 Top 5",
                        "| 排名 | 板块 | 涨跌幅 |",
                        "|------|------|--------|",
                    ]
                )
            for rank, sector in enumerate(overview.bottom_sectors[:5], 1):
                lines.append(
                    f"| {rank} | {sector.get('name', '-')} | {self._format_signed_pct(sector.get('change_pct'))} |"
                )
        return "\n".join(lines)

    def _build_news_block(
        self,
        news: List[Any],
        order: Optional[List[int]] = None,
        include_heading: bool = True,
    ) -> str:
        """Build a compact source-aware news catalyst list for the rendered report.

        ``order`` 为 0 基选取序列（模型新闻选取接缝的唯一输出位）：渲染仍
        复用既有结构化条目的标题/来源/日期/链接，不引入模型自由文本。
        ``include_heading=False`` 供模板章节自带标题时避免相邻重复标题。
        """
        if not news:
            return ""
        ordered = list(news)
        if order:
            ordered = [news[index] for index in order if 0 <= index < len(news)]
        if not ordered:
            return ""
        language = self._get_review_language()
        lines: List[str] = []
        if include_heading:
            lines.append(
                "#### News Catalysts" if language == "en" else "#### 近三日市场线索"
            )

        for idx, item in enumerate(ordered[:5], 1):
            lines.append(self._format_news_catalyst_line(idx, item, language=language))
        return "\n".join(lines)

    @staticmethod
    def _get_news_field(item: Any, field: str) -> str:
        if hasattr(item, field):
            value = getattr(item, field, "") or ""
        elif isinstance(item, dict):
            value = item.get(field, "") or ""
        else:
            value = ""
        return str(value).strip()

    @classmethod
    def _format_news_catalyst_line(
        cls, idx: int, item: Any, *, language: str = "zh"
    ) -> str:
        fallback_title = "Untitled catalyst" if language == "en" else "未命名线索"
        title = (
            cls._compact_news_text(cls._get_news_field(item, "title"), limit=90)
            or fallback_title
        )
        source = cls._compact_news_text(cls._get_news_field(item, "source"), limit=40)
        date_text = cls._compact_news_text(
            cls._get_news_field(item, "published_date"), limit=24
        )
        url = cls._compact_news_text(cls._get_news_field(item, "url"), limit=0)
        title_text = cls._escape_markdown_link_label(title)
        if url:
            title_text = f"[{title_text}]({url})"
        meta_parts = [part for part in (source, date_text) if part]
        if language == "en":
            meta = f" ({' / '.join(meta_parts)})" if meta_parts else ""
        else:
            meta = f"（{' / '.join(meta_parts)}）" if meta_parts else ""
        return f"- {idx}. {title_text}{meta}"

    @staticmethod
    def _compact_news_text(value: str, *, limit: int) -> str:
        text = " ".join(str(value or "").split())
        if limit <= 0 or len(text) <= limit:
            return text
        return text[: max(0, limit - 3)].rstrip() + "..."

    @staticmethod
    def _format_optional_number(value: float) -> str:
        return "N/A" if value in (None, 0, 0.0) else f"{value:.2f}"

    @staticmethod
    def _format_optional_pct(value: float) -> str:
        return "N/A" if value in (None, 0, 0.0) else f"{value:.2f}%"

    @staticmethod
    def _format_signed_pct(value: Any) -> str:
        try:
            numeric_value = float(value)
        except (TypeError, ValueError):
            return "N/A"
        return f"{numeric_value:+.2f}%"

    @staticmethod
    def _escape_markdown_link_label(value: str) -> str:
        return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")

    @staticmethod
    def _describe_turnover(total_amount: float) -> str:
        if total_amount >= 15000:
            return "高活跃度"
        if total_amount >= 9000:
            return "中等活跃"
        if total_amount > 0:
            return "缩量观望"
        return "暂无数据"

    def _today_market_stats_usable(self, overview: MarketOverview) -> bool:
        """统计包可否作为今日宽度评分口径（展示与披露不受此影响）。

        issue #171：已知观测日早于报告日的统计是昨日证据——数值保留展示，
        但不参与今日 breadth/limit 维度评分；观测日未知时不视为过期。
        """
        if not (self.profile.has_market_stats and overview.has_market_stats):
            return False
        observed = overview.stats_observed_trade_date
        return observed is None or observed == overview.date

    def _build_market_light_scores(self, overview: MarketOverview) -> Dict[str, Any]:
        """Build the canonical Market Light scores used by reports and alerts."""

        # issue #171：维度可用性跟随统计包逐字段接收情况（可空字段非 None）；
        # 真实零（如未触及涨跌停的 0/0）不视为缺失；成对字段缺一不得把维度
        # 标为可用再静默使用中性分；已知昨日观测不作为今日评分证据。
        stats_received = self._today_market_stats_usable(overview)
        breadth_available = bool(
            stats_received
            and overview.up_count is not None
            and overview.down_count is not None
        )
        limit_available = bool(
            stats_received
            and overview.limit_up_count is not None
            and overview.limit_down_count is not None
        )

        participants = (
            overview.up_count + overview.down_count
            if overview.up_count is not None and overview.down_count is not None
            else 0
        )
        breadth_score = 50
        if breadth_available and participants > 0:
            breadth_score = int(overview.up_count / participants * 100)

        index_changes = [
            idx.change_pct for idx in overview.indices if idx.change_pct is not None
        ]
        index_available = bool(overview.indices and index_changes)
        index_score = 50
        if index_available:
            avg_change = sum(index_changes) / len(index_changes)
            index_score = int(max(0, min(100, 50 + avg_change * 12)))

        limit_total = (
            overview.limit_up_count + overview.limit_down_count
            if overview.limit_up_count is not None and overview.limit_down_count is not None
            else 0
        )
        limit_score = 50
        if limit_available and limit_total > 0:
            limit_score = int(overview.limit_up_count / limit_total * 100)

        dimensions = {
            "breadth": {"score": breadth_score, "available": breadth_available},
            "index": {"score": index_score, "available": index_available},
            "limit": {"score": limit_score, "available": limit_available},
        }

        # 聚合质量保留现有指数要求（alerts 的 skip/比较策略不变）；
        # 维度披露保持逐字段真实，仅指数缺失也如实展示已取得的统计。
        if not index_available:
            data_quality = "unavailable"
        elif all(dimension["available"] for dimension in dimensions.values()):
            data_quality = "ok"
        else:
            data_quality = "partial"

        score = int(
            round(breadth_score * 0.45 + index_score * 0.35 + limit_score * 0.20)
        )
        if self._get_review_language() == "en":
            if score >= 70:
                label = "risk-on"
            elif score >= 55:
                label = "constructive"
            elif score >= 40:
                label = "mixed"
            else:
                label = "defensive"
        else:
            if score >= 70:
                label = "强势"
            elif score >= 55:
                label = "偏暖"
            elif score >= 40:
                label = "震荡"
            else:
                label = "偏弱"
        return {
            "score": score,
            "temperature_label": label,
            "dimensions": dimensions,
            "data_quality": data_quality,
        }

    def _build_market_temperature(self, overview: MarketOverview) -> tuple[int, str]:
        scores = self._build_market_light_scores(overview)
        score = int(scores["score"])
        label = str(scores["temperature_label"])
        return score, label

    def _market_breadth_prompt_block(self, overview: MarketOverview, language: str) -> str:
        """市场统计 prompt 区块：逐字段披露缺失，缺失值不得渲染为零。"""
        if not overview.has_market_stats:
            if language == "en":
                return (
                    "## Market Breadth\n"
                    "(Quote providers returned no market statistics. Advance/decline counts, "
                    "limit-up/down counts, and aggregate turnover are unavailable.)"
                )
            return (
                "## 市场概况\n"
                "（行情源未返回本次市场统计，涨跌家数、涨跌停家数和两市成交额暂无数据。）"
            )

        fmt = self._format_stat_value
        if language == "en":
            counts_known = overview.up_count is not None or overview.down_count is not None
            counts_line = (
                f"- Advancers: {fmt(overview.up_count, 'N/A')} | Decliners: "
                f"{fmt(overview.down_count, 'N/A')} | Flat: "
                f"{fmt(overview.flat_count, 'N/A')}"
                if counts_known
                else "- Advancers/Decliners/Flat: not returned by quote providers"
            )
            limits_known = overview.limit_up_count is not None or overview.limit_down_count is not None
            limits_line = (
                f"- Limit-up: {fmt(overview.limit_up_count, 'N/A')} | Limit-down: "
                f"{fmt(overview.limit_down_count, 'N/A')}"
                if limits_known
                else "- Limit-up/Limit-down: not returned by quote providers"
            )
            amount_line = (
                f"- Turnover: {overview.total_amount:.0f} ({self._get_turnover_unit_label()})"
                if overview.total_amount is not None
                else "- Turnover: not returned by quote providers"
            )
        else:
            counts_known = overview.up_count is not None or overview.down_count is not None
            counts_line = (
                f"- 上涨: {fmt(overview.up_count, '暂无')} 家 | 下跌: "
                f"{fmt(overview.down_count, '暂无')} 家 | 平盘: "
                f"{fmt(overview.flat_count, '暂无')} 家"
                if counts_known
                else "- 涨跌家数：源未返回（勿当作零解读）"
            )
            limits_known = overview.limit_up_count is not None or overview.limit_down_count is not None
            limits_line = (
                f"- 涨停: {fmt(overview.limit_up_count, '暂无')} 家 | 跌停: "
                f"{fmt(overview.limit_down_count, '暂无')} 家"
                if limits_known
                else "- 涨跌停家数：源未返回（勿当作零解读）"
            )
            amount_line = (
                f"- 两市成交额: {overview.total_amount:.0f} 亿元"
                if overview.total_amount is not None
                else "- 两市成交额：源未返回（勿当作零解读）"
            )
        heading = "## Market Breadth" if language == "en" else "## 市场概况"
        lines = [heading, counts_line, limits_line, amount_line]
        # 源端交易日/观测时点对 LLM 显式披露（未知也明示），避免把昨日统计
        # 或未知口径当作今日盘面。
        disclosure = self._observation_disclosure(overview)
        if disclosure:
            lines.append(disclosure)
        return "\n".join(lines)

    def _build_review_prompt(self, overview: MarketOverview, news: List[Any]) -> str:
        """构建复盘报告 Prompt"""
        review_language = self._get_review_language()

        # 指数行情信息（简洁格式，不用emoji）
        indices_text = ""
        missing_change_label = (
            "change missing" if review_language == "en" else "涨跌幅缺失"
        )
        for idx in overview.indices:
            current_label = (
                "N/A" if review_language == "en" else "缺失"
            ) if idx.current is None else f"{idx.current:.2f}"
            if idx.change_pct is None:
                # issue #177：缺失涨跌幅不折算为平盘，Prompt 同样如实标注。
                indices_text += (
                    f"- {idx.name}: {current_label} ({missing_change_label})\n"
                )
                continue
            direction = (
                "↑" if idx.change_pct > 0 else "↓" if idx.change_pct < 0 else "-"
            )
            indices_text += f"- {idx.name}: {current_label} ({direction}{abs(idx.change_pct):.2f}%)\n"

        # 板块信息
        top_sectors_text = ", ".join(
            [f"{s['name']}({s['change_pct']:+.2f}%)" for s in overview.top_sectors[:3]]
        )
        bottom_sectors_text = ", ".join(
            [
                f"{s['name']}({s['change_pct']:+.2f}%)"
                for s in overview.bottom_sectors[:3]
            ]
        )

        # 新闻信息 - 支持 SearchResult 对象或字典
        news_text = ""
        for i, n in enumerate(news[:6], 1):
            # 兼容 SearchResult 对象和字典
            title = self._compact_news_text(self._get_news_field(n, "title"), limit=90)
            snippet = self._compact_news_text(
                self._get_news_field(n, "snippet"), limit=220
            )
            source = self._compact_news_text(
                self._get_news_field(n, "source"), limit=60
            )
            published_date = self._compact_news_text(
                self._get_news_field(n, "published_date"), limit=30
            )
            url = self._compact_news_text(self._get_news_field(n, "url"), limit=180)
            meta_parts = [part for part in (source, published_date) if part]
            meta = f" ({' / '.join(meta_parts)})" if meta_parts else ""
            url_line = f"\n   URL: {url}" if url else ""
            news_text += f"{i}. {title}{meta}\n   {snippet or '-'}{url_line}\n"

        # 按 region 组装市场概况与板块区块（美股无涨跌家数、板块数据）
        stats_block = ""
        sector_block = ""
        if review_language == "en":
            if self.profile.has_market_stats:
                stats_block = self._market_breadth_prompt_block(overview, "en")
            else:
                stats_block = "## Market Breadth\n(No equivalent advance/decline statistics are available for this market.)"

            if self.profile.has_sector_rankings:
                sector_block = f"""## Sector Performance
Leading: {top_sectors_text if top_sectors_text else "N/A"}
Lagging: {bottom_sectors_text if bottom_sectors_text else "N/A"}"""
            else:
                sector_block = "## Sector Performance\n(Sector data not available for this market.)"
        else:
            if self.profile.has_market_stats:
                stats_block = self._market_breadth_prompt_block(overview, "zh")
            else:
                stats_block = "## 市场概况\n（该市场暂无涨跌家数等统计）"

            if self.profile.has_sector_rankings:
                sector_block = f"""## 板块表现
领涨: {top_sectors_text if top_sectors_text else "暂无数据"}
领跌: {bottom_sectors_text if bottom_sectors_text else "暂无数据"}"""
            else:
                sector_block = "## 板块表现\n（该市场暂无板块涨跌数据）"

        data_no_indices_hint = (
            "注意：由于行情数据获取失败，请主要根据【市场新闻】进行定性分析和总结，不要编造具体的指数点位。"
            if not indices_text
            else ""
        )
        if review_language == "en":
            data_no_indices_hint = (
                "Note: Market data fetch failed. Rely mainly on [Market News] for qualitative analysis. Do not invent index levels."
                if not indices_text
                else ""
            )
            indices_placeholder = (
                indices_text if indices_text else "No index data (API error)"
            )
            news_placeholder = news_text if news_text else "No relevant news"
        else:
            indices_placeholder = (
                indices_text if indices_text else "暂无指数数据（接口异常）"
            )
            news_placeholder = news_text if news_text else "暂无相关新闻"

        if review_language == "en":
            report_title = (
                self._get_review_title(overview.date).removeprefix("## ").strip()
            )
            return f"""You are a professional US/A/H market analyst. Please produce a concise market recap report based on the data below.

[Requirements]
- Output pure Markdown only
- No JSON
- No code blocks
- Use emoji sparingly in headings (at most one per heading)
- The entire fixed shell, headings, guidance, and conclusion must be in English

---

# Today's Market Data

## Date
{overview.date}

## Major Indices
{indices_placeholder}

{stats_block}

{sector_block}

## Market News
{news_placeholder}

{data_no_indices_hint}

{self._get_strategy_prompt_block()}

---

# Output Template (follow this structure)

## {report_title}

### 1. Market Summary
(2-3 sentences summarizing overall market tone, index moves, and liquidity.)

### 2. Index Commentary
({self._get_index_hint()})

### 3. Fund Flows
(Interpret what turnover, participation, and flow signals imply.)

### 4. Sector Highlights
(Analyze the drivers behind the leading and lagging sectors or themes.)

### 5. Outlook
(Provide the near-term outlook based on price action and news.)

### 6. Risk Alerts
(List the main risks to monitor.)

### 7. Strategy Plan
(Provide an offensive/balanced/defensive stance, a position-sizing guideline, one invalidation trigger, and end with “For reference only, not investment advice.”)

---

Output the report content directly, no extra commentary.
"""

        # A 股场景使用中文提示语
        return f"""你是一位专业的A/H/美股市场分析师，请根据以下数据生成一份结构化的{self._get_market_scope_name("zh")}大盘复盘报告。

【重要】输出要求：
- 必须输出纯 Markdown 文本格式
- 禁止输出 JSON 格式
- 禁止输出代码块
- emoji 仅在标题处少量使用（每个标题最多1个）
- 报告要像交易员盘后工作台：先给结论，再按数据表、主线、催化、计划展开
- 不要重复列出已由系统注入的表格数据；正文负责解释表格背后的含义

---

# 今日市场数据

## 日期
{overview.date}

## 主要指数
{indices_placeholder}

{stats_block}

{sector_block}

## 市场新闻
{news_placeholder}

{data_no_indices_hint}

{self._get_strategy_prompt_block()}

---

# 输出格式模板（请严格按此格式输出）

## {overview.date} 大盘复盘

> 一句话给出今日市场状态、核心矛盾和明日优先观察方向。

### 一、盘面总览
（2-3句话概括指数、涨跌家数、成交额和情绪温度，明确“强势/偏暖/震荡/偏弱”判断）

### 二、指数结构
（{self._get_index_hint()}，说明谁在护盘、谁在拖累，以及关键支撑/压力）

### 三、板块主线
（分析领涨/领跌板块背后的逻辑、持续性和是否形成主线）

### 四、资金与情绪
（解读成交额、涨跌停结构、市场宽度和风险偏好）

### 五、消息催化
（结合近三日新闻，提炼真正影响明日交易的催化或扰动）

### 六、明日交易计划
（给出进攻/均衡/防守结论、仓位区间、关注方向、回避方向和一个触发失效条件）

### 七、风险提示
（列出需要关注的风险点；最后补充“建议仅供参考，不构成投资建议”。）

---

请直接输出复盘报告内容，不要输出其他说明文字。
"""

    def _cn_factual_summary_line(
        self, overview: MarketOverview, template_language: str
    ) -> str:
        """cn 复盘首段事实契约（中英同式，issue #177 复审）。

        汇总只对已观测指数表述（显式标注覆盖），零均值中性；少于一手
        观测时不把单条方向推广成整体强势；报告生成时间不参与表述。
        """
        zh = template_language != "en"
        market_label = {"cn": "A股", "us": "美股", "hk": "港股"}.get(self.region, "A股")
        # 首段只报计数/覆盖（中英同式），不产生任何指数均值聚合；指数数值
        # 与时点留在既有指数证据表，比较留给单一证据节（issue #177 复审终版）。
        coverage_indices = [
            idx
            for idx in overview.indices
            if idx.change_pct is not None
            and getattr(idx, "observed_trade_date", None) == overview.date
        ]
        total = len(overview.indices)
        tail = (
            "以下按已取得事实表述，优先观察指数承接、成交额变化和板块持续性。"
            if zh
            else "the recap below states observed facts only, prioritising index support, turnover and sector follow-through."
        )
        if zh:
            return (
                f"> 今日{market_label}指数涨跌观测 {len(coverage_indices)}/{total}，{tail}"
            )
        scope = self._get_market_scope_name("en")
        return (
            f"> {scope}: change readings available for {len(coverage_indices)} of {total} tracked indices; {tail}"
        )

    def _generate_template_review(
        self,
        overview: MarketOverview,
        news: List[Any],
        news_order: Optional[List[int]] = None,
    ) -> str:
        """使用模板生成复盘报告（无大模型时的备选方案）"""
        template_language = self._get_template_review_language()
        mood_code = self.profile.mood_index_code
        # 根据 mood_index_code 查找对应指数
        # cn: mood_code="000001"，idx.code 可能为 "sh000001"（以 mood_code 结尾）
        # us: mood_code="SPX"，idx.code 直接为 "SPX"
        mood_index = next(
            (
                idx
                for idx in overview.indices
                if idx.code == mood_code or idx.code.endswith(mood_code)
            ),
            None,
        )
        if mood_index and mood_index.change_pct is not None:
            if mood_index.change_pct > 1:
                market_mood = self._get_market_mood_text("strong_up", template_language)
            elif mood_index.change_pct > 0:
                market_mood = self._get_market_mood_text("mild_up", template_language)
            elif mood_index.change_pct > -1:
                market_mood = self._get_market_mood_text("mild_down", template_language)
            else:
                market_mood = self._get_market_mood_text(
                    "strong_down", template_language
                )
        else:
            # issue #177：情绪锚指数涨跌幅缺失时按「区间震荡」处理，不冒充平盘。
            market_mood = self._get_market_mood_text("range", template_language)

        # 指数行情（简洁格式）
        indices_text = ""
        for idx in overview.indices[:4]:
            template_current = (
                ("N/A" if template_language == "en" else "缺失")
                if idx.current is None
                else f"{idx.current:.2f}"
            )
            if idx.change_pct is None:
                missing_label = "N/A" if template_language == "en" else "缺失"
                indices_text += f"- **{idx.name}**: {template_current} ({missing_label})\n"
                continue
            direction = (
                "↑" if idx.change_pct > 0 else "↓" if idx.change_pct < 0 else "-"
            )
            indices_text += f"- **{idx.name}**: {template_current} ({direction}{abs(idx.change_pct):.2f}%)\n"

        # 板块信息
        separator = ", " if template_language == "en" else "、"
        top_text = separator.join([s["name"] for s in overview.top_sectors[:3]])
        bottom_text = separator.join([s["name"] for s in overview.bottom_sectors[:3]])

        if template_language == "en":
            stats_section = ""
            if self.profile.has_market_stats:
                _na = "N/A"
                turnover = (
                    f"{overview.total_amount:.0f}"
                    if overview.total_amount is not None
                    else _na
                )
                stats_section = f"""
### 3. Breadth & Liquidity
| Metric | Value |
|--------|-------|
| Advancers | {overview.up_count if overview.up_count is not None else _na} |
| Decliners | {overview.down_count if overview.down_count is not None else _na} |
| Limit-up | {overview.limit_up_count if overview.limit_up_count is not None else _na} |
| Limit-down | {overview.limit_down_count if overview.limit_down_count is not None else _na} |
| Turnover ({self._get_turnover_unit_label()}) | {turnover} |
"""
            sector_section = ""
            if self.profile.has_sector_rankings and (top_text or bottom_text):
                sector_section = f"""
### 4. Sector Highlights
- **Leaders**: {top_text or "N/A"}
- **Laggards**: {bottom_text or "N/A"}
"""
            market_names = {"us": "US Market Recap", "hk": "HK Market Recap"}
            market_name = market_names.get(self.region, "A-share Market Recap")
            # issue #177 复审：cn+en 与中文模板同享事实契约——汇总只对已观测
            # 指数表述、零均值中性、选中新闻以既有来源渲染；us/hk 模板不动。
            if self.region == "cn":
                summary_line = self._cn_factual_summary_line(
                    overview, template_language
                )
                news_block_en = self._build_news_block(
                    news, order=news_order, include_heading=False
                )
                news_section_en = (
                    f"\n### 4. News Catalysts\n{news_block_en}\n" if news_block_en else ""
                )
            else:
                summary_line = (
                    f"Today's {self._get_market_scope_name(template_language)} "
                    f"showed **{market_mood}**."
                )
                news_section_en = ""
            report = f"""## {overview.date} {market_name}

### 1. Market Summary
{summary_line}

### 2. Major Indices
{indices_text or "- No index data available"}
{stats_section}
{sector_section}{news_section_en}
### 5. Risk Alerts
Market conditions can change quickly. The data above is for reference only and does not constitute investment advice.

{self._get_strategy_markdown_block(template_language)}

---
*Review Time: {datetime.now().strftime("%H:%M")}*
"""
            return report

        market_labels = {"cn": "A股", "us": "美股", "hk": "港股"}
        market_label = market_labels.get(self.region, "A股")
        dashboard_block = self._build_stats_block(overview)
        indices_block = self._build_indices_block(overview)
        sector_block = self._build_sector_block(overview)
        # issue #171：仅当家数与成交额都已取得且非昨日证据时，
        # 才引导模型结合两者解读；部分已知或全缺时不得使用该文案。
        fund_flow_known = (
            self._today_market_stats_usable(overview)
            and overview.up_count is not None
            and overview.down_count is not None
            and overview.total_amount is not None
        )
        fund_flow_line = (
            "- 结合成交额和涨跌家数看，当前更适合等待确认，避免仅凭单一热点追高。"
            if fund_flow_known
            else "- 本次市场宽度统计不完整，判断以指数表现与已取得数据为主，避免臆测量能。"
        )
        # issue #177 复审：消息催化渲染已取得的新闻事实（模型选取仅影响排序），
        # 无新闻时保留既有提示；已搜集结果不再被一律丢弃。
        news_block = self._build_news_block(news, order=news_order)
        catalyst_block = (
            news_block
            if news_block
            else "- 暂无可用新闻时，应降低对题材持续性的确定性判断。"
        )
        if self.region == "cn":
            # issue #177 复审：与英文模板同享事实首段契约。
            opener = self._cn_factual_summary_line(overview, template_language)
        else:
            opener = (
                f"> 今日{market_label}市场整体呈现**{market_mood}**态势，"
                "优先观察指数承接、成交额变化和板块持续性。"
            )
        return f"""## {overview.date} 大盘复盘

{opener}

### 一、盘面总览
{dashboard_block or "暂无市场宽度数据。"}

### 二、指数结构
{indices_block or indices_text or "暂无指数数据。"}

### 三、板块主线
{sector_block or "- 暂无板块涨跌榜数据。"}

### 四、资金与情绪
{fund_flow_line}

### 五、消息催化
{catalyst_block}

{self._get_strategy_markdown_block(template_language)}

### 七、风险提示
- 市场有风险，投资需谨慎。以上数据仅供参考，不构成投资建议。

---
*复盘时间: {datetime.now().strftime("%H:%M")}*
"""

    def _run_daily_review_parts(self) -> MarketLightReviewResult:
        """Run market review once and keep report/snapshot on the same overview."""
        logger.info("========== 开始大盘复盘分析 ==========")

        # 1. 获取市场概览
        overview = self.get_market_overview()

        # 2. 搜索市场新闻
        news = self.search_market_news()

        # 3. 生成复盘报告（同一次复盘派生一次证据，章节与 payload 共用）
        run_evidence = (
            self._build_market_evidence(overview)
            if self.profile.has_market_stats and self.region == "cn"
            else None
        )
        report = self.generate_market_review(overview, news, evidence=run_evidence)
        snapshot = self.build_market_light_snapshot(overview)
        structured_payload = self.build_market_review_payload(
            overview,
            news,
            report,
            snapshot,
            evidence=run_evidence,
        )

        logger.info("========== 大盘复盘分析完成 ==========")

        return MarketLightReviewResult(
            overview=overview,
            report=report,
            market_light_snapshot=snapshot,
            structured_payload=structured_payload,
        )

    def run_daily_review(self) -> str:
        """
        执行每日大盘复盘流程

        Returns:
            复盘报告文本
        """
        return self.run_daily_review_with_snapshot().report

    def run_daily_review_with_snapshot(self) -> MarketLightReviewResult:
        """Run daily review and return the report plus its structured Market Light snapshot."""
        return self._run_daily_review_parts()


# 测试入口
if __name__ == "__main__":
    import sys

    sys.path.insert(0, ".")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)-20s | %(message)s",
    )

    analyzer = MarketAnalyzer()

    # 测试获取市场概览
    overview = analyzer.get_market_overview()
    missing_text = "暂无"
    print(f"\n=== 市场概览 ===")
    print(f"日期: {overview.date}")
    print(f"指数数量: {len(overview.indices)}")
    for idx in overview.indices:
        change_text = "缺失" if idx.change_pct is None else f"{idx.change_pct:+.2f}%"
        current_text = "缺失" if idx.current is None else f"{idx.current:.2f}"
        print(f"  {idx.name}: {current_text} ({change_text})")
    print(
        f"上涨: {overview.up_count if overview.up_count is not None else missing_text} | "
        f"下跌: {overview.down_count if overview.down_count is not None else missing_text}"
    )
    print(
        f"成交额: {f'{overview.total_amount:.0f}亿' if overview.total_amount is not None else missing_text}"
    )

    # 测试生成模板报告
    report = analyzer._generate_template_review(overview, [])
    print(f"\n=== 复盘报告 ===")
    print(report)
