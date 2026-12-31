# -*- coding: utf-8 -*-
"""
===================================
A股自选股智能分析系统 - 核心分析流水线
===================================

职责：
1. 管理整个分析流程
2. 协调数据获取、存储、搜索、分析、通知等模块
3. 实现并发控制和异常处理
4. 提供股票分析的核心功能
"""

import logging
import math
import threading
import time
import uuid
from collections import defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from contextvars import copy_context
from datetime import date, datetime, timedelta, timezone
from typing import List, Dict, Any, Optional, Tuple, Callable, cast

import pandas as pd

from src.config import FUNDAMENTAL_STAGE_TIMEOUT_SECONDS_DEFAULT, get_config, Config
from src.scheduler import stop_requested as pipeline_stopped
from src.storage import get_db
from data_provider import DataFetcherManager
from data_provider.base import normalize_stock_code
from data_provider.realtime_types import (
    RealtimeSource,
    safe_float,
    _cn_daily_volume_in_shares,
    drop_rejected_volume_ratio_record,
    project_analytical_quote_payload,
    tencent_provider_volume_ratio,
)
from src.analyzer import (
    GeminiAnalyzer,
    AnalysisResult,
    fill_price_position_if_needed,
    populate_decision_action_fields,
    stabilize_decision_with_structure,
)
from src.notification import NotificationService, NotificationChannel
from src.services.report_input_status import (
    build_news_outcome_from_agent_log,
    build_news_outcome_from_intel,
    build_adopted_news_from_agent_log,
    build_adopted_news_from_intel,
    build_adopted_quote_provenance,
    compose_report_run_metadata,
    render_news_status_text,
    scope_agent_news_tool_log,
)
from src.report_language import (
    infer_decision_type_from_advice,
    localize_confidence_level,
    localize_operation_advice,
    localize_trend_prediction,
    normalize_report_language,
    strip_retired_chip_structure,
)
from src.schemas.decision_action import localize_action_label
from src.search_service import SearchService
from data_provider.ifind_announcements import report_catalog
from src.analysis_context_pack_prompt import format_analysis_context_pack_prompt_section
from src.analysis_context_pack_overview import render_analysis_context_pack_overview
from src.market_phase_summary import (
    MARKET_PHASE_SUMMARY_KEY,
    render_market_phase_summary,
)
from src.daily_market_context_guardrail import (
    align_guarded_sell_position_fields,
    apply_daily_market_context_guardrail,
    dashboard_softening_evidenced,
)
from src.phase_decision_guardrail import apply_phase_decision_guardrails
from src.services.daily_market_context import (
    DailyMarketContext,
    DailyMarketContextService,
    format_daily_market_context_prompt_section,
)
from src.services.analysis_context_builder import (
    AnalysisContextBuilder,
    PipelineAnalysisArtifacts,
)
from src.services.run_diagnostics import (
    activate_run_diagnostic_context,
    current_diagnostic_snapshot,
    get_current_diagnostic_context,
    record_history_run,
    record_llm_run,
    record_llm_run_started,
    record_notification_run,
    reset_run_diagnostic_context,
    sanitize_diagnostic_text,
)
from src.services.decision_signal_extractor import (
    extract_and_persist_from_analysis_result,
)
from src.enums import ReportType
from src.stock_analyzer import StockTrendAnalyzer, TrendAnalysisResult
from src.core.intraday_volume import concat_aligned_daily_frames, ordered_daily_bars
from src.utils.data_processing import (
    finite_nonnegative_volume,
    finite_price_change_ratio,
    finite_volume_change_ratio,
)
from src.core.research_run import ResearchStopped
from src.core.trading_calendar import (
    build_market_phase_context,
    get_effective_trading_date,
    get_market_for_stock,
    get_market_now,
    is_market_open,
    provider_quote_session_admission,
    recent_completed_trading_sessions,
)
from data_provider.us_index_mapping import is_us_stock_code
from bot.models import BotMessage


logger = logging.getLogger(__name__)

# 腾讯昨量比分母必须取 quote session 的上一实际交易日；回溯窗口覆盖两周
# 断档缓存即可，超出视为无法核实（issue #169）。
_CN_PREV_SESSION_LOOKBACK = 10


# 防御性 guard：当实例绕过 __init__（如测试中 __new__）构造时，
# double-check 初始化 _single_stock_notify_lock 仍然线程安全。
_SINGLE_STOCK_NOTIFY_LOCK_INIT_GUARD = threading.Lock()
_DAILY_MARKET_CONTEXT_SERVICE_LOCK_INIT_GUARD = threading.Lock()

# 罗盘只作用于个股/ETF；大盘复盘代码（MARKET）走 §13.3 的部分复用路径，P3 处理。
_COMPASS_EXCLUDED_CODES = {"MARKET"}


class StockAnalysisPipeline:
    """
    股票分析主流程调度器

    职责：
    1. 管理整个分析流程
    2. 协调数据获取、存储、搜索、分析、通知等模块
    3. 实现并发控制和异常处理
    """

    def __init__(
        self,
        config: Optional[Config] = None,
        max_workers: Optional[int] = None,
        source_message: Optional[BotMessage] = None,
        query_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        query_source: Optional[str] = None,
        save_context_snapshot: Optional[bool] = None,
        progress_callback: Optional[Callable[[int, str], None]] = None,
        analysis_skills: Optional[List[str]] = None,
        analysis_phase: str = "auto",
        portfolio_context: Optional[Dict[str, Any]] = None,
        daily_market_context_enabled: Optional[bool] = None,
        daily_market_context_allow_generate: bool = True,
        compass_snapshot_write: bool = False,
        scheduled_run: bool = False,
    ):
        """
        初始化调度器

        Args:
            config: 配置对象（可选，默认使用全局配置）
            max_workers: 最大并发线程数（可选，默认从配置读取）
        """
        self.config = config or get_config()
        self.max_workers = max_workers or self.config.max_workers
        self.source_message = source_message
        self.query_id = query_id
        self.trace_id = trace_id or query_id
        self.scheduled_run = scheduled_run
        self.query_source = self._resolve_query_source(query_source)
        self.save_context_snapshot = (
            self.config.save_context_snapshot
            if save_context_snapshot is None
            else save_context_snapshot
        )
        self.progress_callback = progress_callback
        self.analysis_skills = (
            list(analysis_skills) if analysis_skills is not None else None
        )
        self.analysis_phase = analysis_phase or "auto"
        self.portfolio_context = (
            dict(portfolio_context) if isinstance(portfolio_context, dict) else None
        )
        self.daily_market_context_enabled = (
            bool(getattr(self.config, "daily_market_context_enabled", True))
            if daily_market_context_enabled is None
            else bool(daily_market_context_enabled)
        )
        self.daily_market_context_allow_generate = daily_market_context_allow_generate
        # §13.7: 罗盘快照仅 cron（定时/批量）路径落盘 context_snapshot；
        # Web/API 手动分析构造 pipeline 时不开启（默认 False）。
        self.compass_snapshot_write = compass_snapshot_write

        # 初始化各模块
        self.db = get_db()
        self.fetcher_manager = DataFetcherManager()
        # 不再单独创建 akshare_fetcher，统一使用 fetcher_manager 获取增强数据
        self.trend_analyzer = StockTrendAnalyzer()  # 技术分析器
        self.analyzer = GeminiAnalyzer(config=self.config, skills=self.analysis_skills)
        self.notifier = NotificationService(source_message=source_message)
        self._single_stock_notify_lock = threading.Lock()
        self._daily_market_context_service_lock = threading.Lock()

        # 初始化搜索服务（可选，初始化失败不应阻断主分析流程）
        try:
            self.search_service: Optional[SearchService] = SearchService(
                bocha_keys=self.config.bocha_api_keys,
                anspire_keys=self.config.anspire_api_keys,
                brave_keys=self.config.brave_api_keys,
                serpapi_keys=self.config.serpapi_keys,
                minimax_keys=self.config.minimax_api_keys,
                search_config=self.config,
                verify_source_dates=getattr(self.config, "news_verify_source_dates", False),
                coding_plan_search_provider=self.config.coding_plan_search_provider,
                zhipu_api_key=self.config.zhipu_api_key,
                searxng_base_urls=self.config.searxng_base_urls,
                searxng_public_instances_enabled=self.config.searxng_public_instances_enabled,
                news_max_age_days=self.config.news_max_age_days,
                news_strategy_profile=getattr(
                    self.config, "news_strategy_profile", "short"
                ),
            )
        except Exception as exc:
            logger.warning(
                "搜索服务初始化失败，将以无搜索模式运行: %s", exc, exc_info=True
            )
            self.search_service = None

        logger.info(f"调度器初始化完成，最大并发数: {self.max_workers}")
        logger.info("已启用技术分析引擎（均线/趋势/量价指标）")
        # 打印实时行情配置状态
        if self.config.enable_realtime_quote:
            logger.info(
                f"实时行情已启用 (优先级: {self.config.realtime_source_priority})"
            )
        else:
            logger.info("实时行情已禁用，将使用历史收盘价")
        if self.search_service is None:
            logger.warning("搜索服务未启用（初始化失败或依赖缺失）")
        elif self.search_service.is_available:
            logger.info("搜索服务已启用")
        else:
            logger.warning("搜索服务未启用（未配置搜索能力）")

    def _emit_progress(self, progress: int, message: str) -> None:
        """Best-effort bridge from pipeline stages to task SSE progress."""
        callback = getattr(self, "progress_callback", None)
        if callback is None:
            return
        try:
            callback(progress, message)
        except Exception as exc:
            query_id = getattr(self, "query_id", None)
            logger.warning(
                "[pipeline] progress callback failed: %s (progress=%s, message=%r, query_id=%s)",
                exc,
                progress,
                message,
                query_id,
                extra={
                    "progress": progress,
                    "progress_message": message,
                    "query_id": query_id,
                },
            )

    def fetch_and_save_stock_data(
        self,
        code: str,
        force_refresh: bool = False,
        current_time: Optional[datetime] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        获取并保存单只股票数据

        断点续传逻辑：
        1. 检查数据库是否已有最新可复用交易日数据
        2. 如果有且不强制刷新，则跳过网络请求
        3. 否则从数据源获取并保存

        Args:
            code: 股票代码
            force_refresh: 是否强制刷新（忽略本地缓存）
            current_time: 本轮运行冻结的参考时间，用于统一断点续传目标交易日判断

        Returns:
            Tuple[是否成功, 错误信息]
        """
        stock_name = code
        try:
            # 首先获取股票名称
            stock_name = (
                self.fetcher_manager.get_stock_name(code, allow_realtime=False) or code
            )

            target_date = self._resolve_resume_target_date(
                code, current_time=current_time
            )

            # iFinD 使用任务内完整同源窗口，不走 DB 断点捷径。存储层排除 HTTP 日线。
            from data_provider.ifind_daily_adapter import ifind_daily_read_scope

            if ifind_daily_read_scope(code):
                logger.info(
                    f"{stock_name}({code}) 启用 iFinD 日线读取范围，经共享窗口入口获取完整窗口"
                )
                try:
                    from src.services.history_loader import load_history_df

                    df, source_name = load_history_df(
                        code,
                        days=90,  # 覆盖趋势 MA60 与今日/昨日上下文的完整窗口
                        target_date=target_date,
                        force_refresh=force_refresh,
                    )
                except ResearchStopped:
                    raise
                except TimeoutError as exc:
                    from src.services.history_loader import propagate_if_control_exhausted

                    propagate_if_control_exhausted(exc)
                    return False, f"获取数据失败: {exc}"
                except Exception as e:
                    return False, f"获取数据失败: {e}"
                if df is None or df.empty:
                    # issue #86（PR87 spec）：换源/重叠冲突扩窗等显式失败原因随
                    # source 传出，取数失败如实报告，不伪装成普通空数据。
                    if source_name and source_name != "none":
                        return False, f"获取数据为空: {source_name}"
                    return False, "获取数据为空"
                from src.services.history_loader import refuse_stopped_or_expired

                refuse_stopped_or_expired()
                saved_count = self.db.save_daily_data(df, code, source_name)
                logger.info(
                    f"{stock_name}({code}) 数据保存成功（来源: {source_name}，新增 {saved_count} 条）"
                )
                return True, None

            # 断点续传检查：如果最新可复用交易日的数据已存在，则跳过。
            # issue #86 revision-2：断点续传同样过 iFinD 遗留行资格边界——目标日
            # 行含本票 iFinD 来源时不走捷径，整窗经原链重取；纯旧源保持原规则。
            if not force_refresh and self.db.has_today_data(code, target_date):
                from src.services.history_loader import db_bars_carry_ifind

                resume_rows = self.db.get_data_range(code, target_date, target_date)
                if resume_rows and db_bars_carry_ifind(resume_rows):
                    logger.info(
                        f"{stock_name}({code}) {target_date} DB 行含遗留 iFinD 来源，拒绝断点续传并整窗重取"
                    )
                else:
                    logger.info(
                        f"{stock_name}({code}) {target_date} 数据已存在，跳过获取（断点续传）"
                    )
                    return True, None

            # 从数据源获取数据
            logger.info(f"{stock_name}({code}) 开始从数据源获取数据...")
            df, source_name = self.fetcher_manager.get_daily_data(code, days=30)

            if df is None or df.empty:
                return False, "获取数据为空"

            # 保存到数据库
            saved_count = self.db.save_daily_data(df, code, source_name)
            logger.info(
                f"{stock_name}({code}) 数据保存成功（来源: {source_name}，新增 {saved_count} 条）"
            )

            return True, None

        except ResearchStopped:
            raise
        except Exception as e:
            from src.services.history_loader import propagate_if_control_exhausted

            propagate_if_control_exhausted(e)
            error_msg = f"获取/保存数据失败: {str(e)}"
            logger.error(f"{stock_name}({code}) {error_msg}")
            return False, error_msg

    def analyze_stock(
        self,
        code: str,
        report_type: ReportType,
        query_id: str,
        current_time: Optional[datetime] = None,
    ) -> Optional[AnalysisResult]:
        """
        分析单只股票（增强版：含量比、换手率、多维度情报）

        流程：
        1. 获取实时行情（量比、换手率）- 通过 DataFetcherManager 自动故障切换
        3. 进行趋势分析（基于交易理念）
        4. 多维度情报搜索（最新消息+风险排查+业绩预期）
        5. 从数据库获取分析上下文
        6. 调用 AI 进行综合分析

        Args:
            query_id: 查询链路关联 id
            code: 股票代码
            report_type: 报告类型
            current_time: 本轮运行冻结的参考时间，用于统一市场阶段上下文

        Returns:
            AnalysisResult 或 None（如果分析失败）
        """
        stock_name = code
        try:
            portfolio_context = getattr(self, "portfolio_context", None)
            if not isinstance(portfolio_context, dict):
                portfolio_context = None
            market = get_market_for_stock(normalize_stock_code(code)) or "cn"
            market_phase_context = build_market_phase_context(
                market=market,
                current_time=current_time,
                trigger_source=self.query_source,
                analysis_phase=getattr(self, "analysis_phase", "auto"),
            )
            market_phase_context_dict = market_phase_context.to_dict()
            market_phase_summary = render_market_phase_summary(
                market_phase_context_dict
            )
            report_language = normalize_report_language(
                getattr(self.config, "report_language", "zh")
            )
            daily_market_target_date = self._coerce_daily_market_context_date(
                getattr(market_phase_context, "effective_daily_bar_date", None)
                or market_phase_context_dict.get("effective_daily_bar_date")
            )
            if daily_market_target_date is None:
                daily_market_target_date = get_effective_trading_date(
                    market,
                    current_time=current_time,
                )
            daily_market_context = self._load_daily_market_context(
                market,
                target_date=daily_market_target_date,
            )

            self._emit_progress(18, f"{code}：正在获取行情数据")
            # 获取股票名称（先走轻量名称路径，后续若 realtime_quote 有 name 再覆盖）
            stock_name = (
                self.fetcher_manager.get_stock_name(code, allow_realtime=False) or code
            )

            # Step 1: 获取实时行情（量比、换手率等）- 使用统一入口，自动故障切换
            realtime_quote = None
            try:
                if self.config.enable_realtime_quote:
                    realtime_quote = self.fetcher_manager.get_realtime_quote(
                        code, log_final_failure=False
                    )
                    if realtime_quote:
                        # 使用实时行情返回的真实股票名称
                        if realtime_quote.name:
                            stock_name = realtime_quote.name
                        # 兼容不同数据源的字段（有些数据源可能没有 volume_ratio）
                        volume_ratio = getattr(realtime_quote, "volume_ratio", None)
                        turnover_rate = getattr(realtime_quote, "turnover_rate", None)
                        logger.info(
                            f"{stock_name}({code}) 实时行情: 价格={realtime_quote.price}, "
                            f"量比={volume_ratio}, 换手率={turnover_rate}% "
                            f"(来源: {realtime_quote.source.value if hasattr(realtime_quote, 'source') else 'unknown'})"
                        )
                    else:
                        logger.warning(
                            f"{stock_name}({code}) 所有实时行情数据源均不可用，已降级为历史收盘价继续分析"
                        )
                else:
                    logger.info(
                        f"{stock_name}({code}) 实时行情已禁用，使用历史收盘价继续分析"
                    )
            except Exception as e:
                logger.warning(
                    f"{stock_name}({code}) 实时行情链路异常，已降级为历史收盘价继续分析: {e}"
                )

            # 如果还是没有名称，使用代码作为名称
            if not stock_name:
                stock_name = f"股票{code}"

            # If agent mode is explicitly enabled, or specific agent skills are configured, use the Agent analysis pipeline.
            # NOTE: use config.agent_mode (explicit opt-in) instead of
            # config.is_agent_available() so that users who only configured an
            # API Key for the traditional analysis path are not silently
            # switched to Agent mode (which is slower and more expensive).
            use_agent = getattr(self.config, "agent_mode", False)
            if not use_agent:
                if self.analysis_skills:
                    use_agent = True
                    logger.info(
                        f"{stock_name}({code}) Auto-enabled agent mode due to request skills: {self.analysis_skills}"
                    )
            if not use_agent:
                # Auto-enable agent mode when specific skills are configured (e.g., scheduled task with strategy)
                configured_skills = getattr(self.config, "agent_skills", [])
                if configured_skills and configured_skills != ["all"]:
                    use_agent = True
                    logger.info(
                        f"{stock_name}({code}) Auto-enabled agent mode due to configured skills: {configured_skills}"
                    )

            self._emit_progress(32, f"{stock_name}：正在聚合基本面与趋势数据")

            # Step 2.5: 基本面能力聚合（统一入口，异常降级）
            # - 失败时返回 partial/failed，不影响既有技术面/新闻链路
            # - 关闭开关时仍返回 not_supported 结构
            fundamental_context = None
            from src.config import ordinary_financial_scope
            try:
                with ordinary_financial_scope(self._ordinary_stock_analysis()):
                    fundamental_context = self.fetcher_manager.get_fundamental_context(
                        code,
                        budget_seconds=getattr(
                            self.config,
                            "fundamental_stage_timeout_seconds",
                            FUNDAMENTAL_STAGE_TIMEOUT_SECONDS_DEFAULT,
                        ),
                    )
            except Exception as e:
                logger.warning(f"{stock_name}({code}) 基本面聚合失败: {e}")
                fundamental_context = (
                    self.fetcher_manager.build_failed_fundamental_context(code, str(e))
                )

            with ordinary_financial_scope(self._ordinary_stock_analysis()):
                fundamental_context = self._attach_belong_boards_to_fundamental_context(
                    code, fundamental_context,
                )

            # P0: write-only snapshot, fail-open, no read dependency on this table.
            try:
                self.db.save_fundamental_snapshot(
                    query_id=query_id,
                    code=code,
                    payload=fundamental_context,
                    source_chain=fundamental_context.get("source_chain", []),
                    coverage=fundamental_context.get("coverage", {}),
                    as_of_date=fundamental_context.get("as_of"),
                )
            except Exception as e:
                logger.debug(f"{stock_name}({code}) 基本面快照写入失败: {e}")

            # Step 3: 趋势分析（基于交易理念）— 在 Agent 分支之前执行，供两条路径共用
            trend_result = self._compute_trend(code, stock_name, realtime_quote)

            if use_agent:
                logger.info(f"{stock_name}({code}) 启用 Agent 模式进行分析")
                self._emit_progress(58, f"{stock_name}：正在切换 Agent 分析链路")
                return self._analyze_with_agent(
                    code,
                    report_type,
                    query_id,
                    stock_name,
                    realtime_quote,
                    fundamental_context,
                    trend_result,
                    market_phase_context=market_phase_context_dict,
                    market_phase_summary=market_phase_summary,
                    daily_market_context=daily_market_context,
                    portfolio_context=portfolio_context,
                )

            # Step 4: 多维度情报搜索（最新消息+风险排查+业绩预期）
            news_context = None
            news_result_count: Optional[int] = None
            # issue #173：每次运行、每只证券固化新闻检索结果状态（成功有结果/
            # 成功零命中/部分源失败/全失败/检索不可用），独立于快照持久化。
            news_service_available = bool(
                self.search_service is not None and self.search_service.is_available
            )
            self._emit_progress(46, f"{stock_name}：正在检索新闻与舆情")
            if news_service_available:
                logger.info(f"{stock_name}({code}) 开始多维度情报搜索...")

                # 使用多维度搜索（最多5次搜索）
                intel_results = self.search_service.search_comprehensive_intel(
                    stock_code=code, stock_name=stock_name, max_searches=5
                )
                news_outcome = build_news_outcome_from_intel(
                    intel_results or {}, service_available=True
                )
                # issue #175：冻结本次真正采用的标准化证据值（与
                # format_intel_report 的输入同一批对象），随报告原子落库。
                adopted_news = build_adopted_news_from_intel(intel_results)

                # 格式化情报报告
                if intel_results:
                    news_context = self.search_service.format_intel_report(
                        intel_results, stock_name
                    )
                    total_results = news_outcome["total_results"]
                    news_result_count = total_results
                    logger.info(
                        f"{stock_name}({code}) 情报搜索完成: 共 {total_results} 条结果"
                    )
                    logger.debug(f"{stock_name}({code}) 情报搜索结果:\n{news_context}")

                    # 保存新闻情报到数据库（用于后续复盘与查询）
                    try:
                        query_context = self._build_query_context(query_id=query_id)
                        for dim_name, response in intel_results.items():
                            if response and response.success and response.results:
                                self.db.save_news_intel(
                                    code=code,
                                    name=stock_name,
                                    dimension=dim_name,
                                    query=response.query,
                                    response=response,
                                    query_context=query_context,
                                )
                    except Exception as e:
                        logger.warning(f"{stock_name}({code}) 保存新闻情报失败: {e}")
            else:
                logger.info(f"{stock_name}({code}) 搜索服务不可用，跳过情报搜索")
                news_outcome = build_news_outcome_from_intel(
                    None, service_available=False
                )
                adopted_news: List[Dict[str, Any]] = []
            news_status_text = render_news_status_text(
                news_outcome, report_language=report_language
            )

            # Step 5: 获取分析上下文（技术面数据）
            self._emit_progress(58, f"{stock_name}：正在整理分析上下文")
            # issue #86：统一资格入口——启用范围内从本次共享窗口派生（同源同
            # 口径并携带真实日线来源）；未启用走 DB 但经 iFinD 遗留行污染判定，
            # 被污染窗口整窗原链重取，获取失败不回退被污染旧行。
            from src.services.history_loader import qualified_analysis_context

            context = qualified_analysis_context(
                code, self.db, analyze_ma=self.db._analyze_ma_status
            )

            if context is None:
                logger.warning(
                    f"{stock_name}({code}) 无法获取历史行情数据，将仅基于新闻和实时行情分析"
                )
                _mkt_date = get_market_now(
                    get_market_for_stock(normalize_stock_code(code))
                ).date()
                context = {
                    "code": code,
                    "stock_name": stock_name,
                    "date": _mkt_date.isoformat(),
                    "data_missing": True,
                    "today": {},
                    "yesterday": {},
                }

            # Step 6: 增强上下文数据（添加实时行情、趋势分析结果、股票名称）
            enhanced_context = self._enhance_context(
                context,
                realtime_quote,
                trend_result,
                stock_name,  # 传入股票名称
                fundamental_context,
                market_phase_context=market_phase_context_dict,
                portfolio_context=portfolio_context,
            )
            enhanced_context["market_phase_context"] = market_phase_context_dict
            self._attach_daily_market_context(
                enhanced_context,
                daily_market_context,
                report_language=report_language,
            )
            # P5-fix: 注入大盘指数 + 市场统计（供 macro 维度 liquidity/monetary 推断）
            # 单只股分析也走这条路径（fail-open：拿不到时不抛异常）
            self._attach_market_overview(enhanced_context, market)
            if portfolio_context is not None:
                enhanced_context["portfolio_context"] = dict(portfolio_context)

            # Step 7: 调用 AI 分析（传入增强的上下文和新闻）
            (
                analysis_context_pack_summary,
                analysis_context_pack_overview,
            ) = self._build_analysis_context_pack_outputs(
                self._build_legacy_analysis_artifacts(
                    code=code,
                    stock_name=stock_name,
                    market=market,
                    phase=market_phase_context_dict,
                    context=context,
                    enhanced_context=enhanced_context,
                    realtime_quote=realtime_quote,
                    trend_result=trend_result,
                    fundamental_context=fundamental_context,
                    news_context=news_context,
                    news_result_count=news_result_count,
                    query_id=query_id,
                    portfolio_context=portfolio_context,
                ),
                report_language=report_language,
                code=code,
                query_id=query_id,
            )
            llm_progress_state = {"last_progress": 64}

            def _on_llm_stream(chars_received: int) -> None:
                dynamic_progress = min(92, 64 + min(chars_received // 80, 28))
                if dynamic_progress <= llm_progress_state["last_progress"]:
                    return
                llm_progress_state["last_progress"] = dynamic_progress
                self._emit_progress(
                    dynamic_progress,
                    f"{stock_name}：LLM 正在生成分析结果（已接收 {chars_received} 字符）",
                )

            self._emit_progress(64, f"{stock_name}：正在请求 LLM 生成报告")
            llm_started_at = time.monotonic()
            try:
                record_llm_run_started(
                    model=getattr(self.config, "litellm_model", None),
                    call_type="analysis",
                )
                result = self.analyzer.analyze(
                    enhanced_context,
                    news_context=news_context,
                    news_status_text=news_status_text,
                    progress_callback=self._emit_progress,
                    stream_progress_callback=_on_llm_stream,
                    analysis_context_pack_summary=analysis_context_pack_summary,
                )
                llm_duration_ms = int((time.monotonic() - llm_started_at) * 1000)
                record_llm_run(
                    success=bool(result and getattr(result, "success", True)),
                    model=getattr(result, "model_used", None) if result else None,
                    call_type="analysis",
                    duration_ms=llm_duration_ms,
                    error_type=(
                        None
                        if result and getattr(result, "success", True)
                        else "AnalysisResultError"
                    ),
                    error_message=(
                        getattr(result, "error_message", None)
                        if result and not getattr(result, "success", True)
                        else ("LLM returned empty result" if result is None else None)
                    ),
                )
            except Exception as exc:
                record_llm_run(
                    success=False,
                    model=getattr(self.config, "litellm_model", None),
                    call_type="analysis",
                    duration_ms=int((time.monotonic() - llm_started_at) * 1000),
                    error_type=type(exc).__name__,
                    error_message=exc,
                )
                raise

            # Step 7.5: 填充分析时的价格信息到 result
            if result:
                self._emit_progress(94, f"{stock_name}：正在校验并整理分析结果")
                result.query_id = query_id
                realtime_data = enhanced_context.get("realtime", {})
                result.current_price = realtime_data.get("price")
                result.change_pct = realtime_data.get("change_pct")

            # Step 7.6: price_position fallback
            if result:
                fill_price_position_if_needed(result, trend_result, realtime_quote)
                action_source_advice = getattr(result, "operation_advice", None)
                stabilize_decision_with_structure(
                    result, trend_result, fundamental_context
                )
                adjustments = apply_phase_decision_guardrails(
                    result,
                    market_phase_summary=market_phase_summary,
                    analysis_context_pack_overview=analysis_context_pack_overview,
                    report_language=cast(
                        str,
                        getattr(result, "report_language", None)
                        or getattr(self.config, "report_language", "zh"),
                    ),
                )
                if adjustments:
                    logger.info(
                        "[phase_decision_guardrail] Applied adjustments for %s: %s",
                        code,
                        adjustments,
                    )
                market_context_adjustments = apply_daily_market_context_guardrail(
                    result,
                    daily_market_context=enhanced_context.get("daily_market_context"),
                    report_language=cast(
                        str,
                        getattr(result, "report_language", None)
                        or getattr(self.config, "report_language", "zh"),
                    ),
                )
                if market_context_adjustments:
                    logger.info(
                        "[daily_market_context_guardrail] Applied adjustments for %s: %s",
                        code,
                        market_context_adjustments,
                    )
                self._apply_midterm_compass(
                    result,
                    code,
                    prior_softened=bool(market_context_adjustments),
                    prior_suppressed=bool(adjustments),
                )
                if isinstance(fundamental_context, dict):
                    result.fundamental_context = fundamental_context
                result.market_phase_summary = market_phase_summary
                result.analysis_context_pack_overview = analysis_context_pack_overview
                self._refresh_decision_action_for_final_result(
                    result,
                    report_type=report_type.value,
                    previous_operation_advice=action_source_advice,
                )

            # Step 7.8: 长线投研框架集成 (Research Framework Integration)
            if result is not None:
                integrated: Optional[AnalysisResult] = (
                    self._integrate_research_framework(result, enhanced_context)
                )
                if integrated is not None:
                    result = integrated

            # Step 8: 保存分析历史记录
            if result and result.success:
                try:
                    self._emit_progress(97, f"{stock_name}：正在保存分析报告")
                    context_snapshot = self._build_context_snapshot(
                        enhanced_context=enhanced_context,
                        news_content=news_context,
                        news_result_count=news_result_count,
                        realtime_quote=realtime_quote,
                        analysis_context_pack_overview=analysis_context_pack_overview,
                        market_phase_summary=market_phase_summary,
                        midtrend_compass=getattr(result, "midtrend_compass", None),
                    )
                    result.diagnostic_context_snapshot = context_snapshot
                    # issue #173：报告输入状态独立于 SAVE_CONTEXT_SNAPSHOT 落库。
                    # 溯源从实际采纳进报告上下文的行情 payload 构建（issue
                    # #173 复审）：被 #169 拒绝/投影剥离的字段不得声称。
                    # issue #175：同时冻结本次采用的资讯证据（adopted_news），
                    # 原子地随报告一次写入；零采用为空列表（已知），非缺键。
                    report_run_metadata = compose_report_run_metadata(
                        announcements=report_catalog(code, self.config),
                        news_outcome=news_outcome,
                        quote_provenance=build_adopted_quote_provenance(
                            enhanced_context.get("realtime"),
                            quote=realtime_quote,
                        ),
                        query_id=query_id,
                        stock_code=code,
                        adopted_news=adopted_news,
                    )
                    result.report_run_metadata = report_run_metadata
                    saved_history_id = self.db.save_analysis_history(
                        result=result,
                        query_id=query_id,
                        report_type=report_type.value,
                        news_content=news_context,
                        context_snapshot=context_snapshot,
                        save_snapshot=self.save_context_snapshot,
                        run_metadata=report_run_metadata,
                    )
                    valid_saved_history_id = (
                        isinstance(saved_history_id, int)
                        and not isinstance(saved_history_id, bool)
                        and saved_history_id > 0
                    )
                    record_history_run(
                        report_saved=bool(saved_history_id),
                        metadata_saved=bool(saved_history_id),
                        analysis_history_id=(
                            saved_history_id if valid_saved_history_id else None
                        ),
                    )
                    if valid_saved_history_id:
                        self._extract_decision_signal_after_history_save(
                            result=result,
                            query_id=query_id,
                            source_report_id=saved_history_id,
                            report_type=report_type.value,
                            context_snapshot=context_snapshot,
                        )
                except Exception as e:
                    record_history_run(
                        report_saved=False,
                        metadata_saved=False,
                        error_message=e,
                    )
                    logger.warning(f"{stock_name}({code}) 保存分析历史失败: {e}")

            return result

        except ResearchStopped:
            raise
        except Exception as e:
            from src.services.history_loader import propagate_if_control_exhausted

            propagate_if_control_exhausted(e)
            logger.error(f"{stock_name}({code}) 分析失败: {e}")
            logger.exception(f"{stock_name}({code}) 详细错误信息:")
            return None

    def _enhance_context(
        self,
        context: Dict[str, Any],
        realtime_quote,
        trend_result: Optional[TrendAnalysisResult],
        stock_name: str = "",
        fundamental_context: Optional[Dict[str, Any]] = None,
        market_phase_context: Optional[Dict[str, Any]] = None,
        portfolio_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        增强分析上下文

        将实时行情、趋势分析结果、股票名称添加到上下文中

        Args:
            context: 原始上下文
            realtime_quote: 实时行情数据（UnifiedRealtimeQuote 或 None）
            trend_result: 趋势分析结果
            stock_name: 股票名称
            market_phase_context: 已构建的市场阶段上下文，用于标记盘中 partial bar

        Returns:
            增强后的上下文
        """
        enhanced = context.copy()
        enhanced["report_language"] = normalize_report_language(
            getattr(self.config, "report_language", "zh")
        )

        # 添加股票名称
        if stock_name:
            enhanced["stock_name"] = stock_name
        elif realtime_quote and getattr(realtime_quote, "name", None):
            enhanced["stock_name"] = realtime_quote.name
        if isinstance(portfolio_context, dict):
            enhanced["portfolio_context"] = dict(portfolio_context)

        # 将运行时搜索窗口透传给 analyzer，避免与全局配置重新读取产生窗口不一致
        enhanced["news_window_days"] = getattr(
            self.search_service, "news_window_days", 3
        )

        # 添加实时行情（兼容不同数据源的字段差异）
        quote_source_name = None
        market_code = None
        market_now = None
        tencent_cn = False
        quote_session_admitted = True
        if realtime_quote:
            # Issue #169：Tencent 报价的当日 session 准入先于任何 today 覆盖
            # 与供应商量比广告。时间缺失/畸形、前一交易日、当日盘前或超前
            # 冻结时钟的报价都不得 stamp 为 current bar，也不广告量比。
            quote_source = getattr(realtime_quote, "source", None)
            quote_source_name = getattr(quote_source, "value", quote_source)
            quote_source_name = (
                str(quote_source_name) if quote_source_name is not None else None
            )
            market_code = get_market_for_stock(
                normalize_stock_code(enhanced.get("code", ""))
            )
            tencent_cn = (
                market_code == "cn"
                and quote_source_name == RealtimeSource.TENCENT.value
            )
            if tencent_cn:
                market_now = get_market_now(market_code)
                phase_ctx = (
                    market_phase_context
                    if isinstance(market_phase_context, dict)
                    else {}
                )
                session_date = str(
                    phase_ctx.get("session_date") or market_now.date().isoformat()
                )[:10]
                quote_session_admitted = provider_quote_session_admission(
                    realtime_quote,
                    session_date=session_date,
                    market=market_code,
                    market_now=market_now,
                )
            else:
                quote_session_admitted = True
            # 供应商量比走共享投影：Tencent 未准入时标记不可用（issue #169）。
            volume_ratio = tencent_provider_volume_ratio(
                realtime_quote,
                market=market_code or "cn",
                market_now=market_now if tencent_cn else None,
            )
            enhanced["realtime"] = {
                "name": getattr(realtime_quote, "name", ""),
                "price": getattr(realtime_quote, "price", None),
                "change_pct": getattr(realtime_quote, "change_pct", None),
                "volume_ratio": volume_ratio,
                "volume_ratio_desc": self._describe_volume_ratio(volume_ratio)
                if volume_ratio
                else "无数据",
                "turnover_rate": getattr(realtime_quote, "turnover_rate", None),
                "pe_ratio": getattr(realtime_quote, "pe_ratio", None),
                "pb_ratio": getattr(realtime_quote, "pb_ratio", None),
                "total_mv": getattr(realtime_quote, "total_mv", None),
                "circ_mv": getattr(realtime_quote, "circ_mv", None),
                "change_60d": getattr(realtime_quote, "change_60d", None),
                "source": quote_source_name,
                "fetched_at": getattr(realtime_quote, "fetched_at", None),
                "provider_timestamp": getattr(
                    realtime_quote, "provider_timestamp", None
                ),
                "is_stale": getattr(realtime_quote, "is_stale", None),
                "stale_seconds": getattr(realtime_quote, "stale_seconds", None),
                "fallback_from": getattr(realtime_quote, "fallback_from", None),
            }
            # 移除 None 值以减少上下文大小
            enhanced["realtime"] = {
                k: v for k, v in enhanced["realtime"].items() if v is not None
            }

        # 添加趋势分析结果
        if trend_result:
            enhanced["trend_analysis"] = {
                "trend_status": trend_result.trend_status.value,
                "ma_alignment": trend_result.ma_alignment,
                "trend_strength": trend_result.trend_strength,
                "bias_ma5": trend_result.bias_ma5,
                "bias_ma10": trend_result.bias_ma10,
                "volume_status": trend_result.volume_status.value,
                "volume_trend": trend_result.volume_trend,
                "buy_signal": trend_result.buy_signal.value,
                "signal_score": trend_result.signal_score,
                "signal_reasons": trend_result.signal_reasons,
                "risk_factors": trend_result.risk_factors,
            }

        # Issue #234：盘中分析使用实时 OHLC 与趋势 MA 覆盖 today。
        # 防护条件：trend_result.ma5 > 0 表示 MA 计算已成功且数据量充足；
        # issue #169 起 Tencent 报价还须先通过当日 session 准入（时间语义）。
        if (
            realtime_quote
            and trend_result
            and trend_result.ma5 > 0
            and quote_session_admitted
        ):
            price = getattr(realtime_quote, "price", None)
            if price is not None and price > 0:
                yesterday_close = None
                if enhanced.get("yesterday") and isinstance(
                    enhanced["yesterday"], dict
                ):
                    yesterday_close = enhanced["yesterday"].get("close")
                orig_today = enhanced.get("today") or {}
                market_now = get_market_now(market_code)
                market_today = market_now.date().isoformat()
                phase_ctx = (
                    market_phase_context
                    if isinstance(market_phase_context, dict)
                    else {}
                )
                session_started = (
                    phase_ctx.get("is_trading_day") is True
                    and phase_ctx.get("phase")
                    in (
                        "intraday",
                        "lunch_break",
                        "closing_auction",
                        "postmarket",
                    )
                )
                session_date = str(phase_ctx.get("session_date") or market_today)[:10]
                orig_today_date = (
                    str(orig_today.get("date") or "")[:10]
                    if isinstance(orig_today, dict)
                    else ""
                )
                if (
                    tencent_cn
                    and session_started
                    and orig_today_date
                    and orig_today_date < session_date
                ):
                    # Tencent 报价已准入当日 session，把 DB 落后的 today 行
                    # 让位为 yesterday；非 Tencent 源不移动 yesterday（issue #169）。
                    enhanced["yesterday"] = dict(orig_today)
                    yesterday_close = orig_today.get("close")
                open_p = (
                    getattr(realtime_quote, "open_price", None)
                    or getattr(realtime_quote, "pre_close", None)
                    or yesterday_close
                    or orig_today.get("open")
                    or price
                )
                high_p = getattr(realtime_quote, "high", None) or price
                low_p = getattr(realtime_quote, "low", None) or price
                vol = getattr(realtime_quote, "volume", None)
                amt = getattr(realtime_quote, "amount", None)
                pct = getattr(realtime_quote, "change_pct", None)
                fetched_at = getattr(realtime_quote, "fetched_at", None)
                provider_timestamp = getattr(realtime_quote, "provider_timestamp", None)
                fallback_from = getattr(realtime_quote, "fallback_from", None)
                realtime_today = {
                    "close": price,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "ma5": trend_result.ma5,
                    "ma10": trend_result.ma10,
                    "ma20": trend_result.ma20,
                    "date": market_today,
                    "data_source": f"realtime:{quote_source_name}",
                    "realtime_source": quote_source_name,
                    "is_estimated": True,
                }
                estimated_fields = [
                    "close",
                    "open",
                    "high",
                    "low",
                    "ma5",
                    "ma10",
                    "ma20",
                ]
                if vol is not None:
                    realtime_today["volume"] = vol
                    estimated_fields.append("volume")
                if amt is not None:
                    realtime_today["amount"] = amt
                    estimated_fields.append("amount")
                if pct is not None:
                    realtime_today["pct_chg"] = pct
                    estimated_fields.append("pct_chg")
                realtime_today["estimated_fields"] = estimated_fields
                if (
                    isinstance(market_phase_context, dict)
                    and "is_partial_bar" in market_phase_context
                ):
                    realtime_today["is_partial_bar"] = market_phase_context.get(
                        "is_partial_bar"
                    )
                if fetched_at is not None:
                    realtime_today["fetched_at"] = fetched_at
                if provider_timestamp is not None:
                    realtime_today["provider_timestamp"] = provider_timestamp
                if fallback_from is not None:
                    realtime_today["fallback_from"] = fallback_from
                realtime_owned_fields = {
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "amount",
                    "pct_chg",
                    "pctChg",
                    "date",
                    "data_source",
                    "dataSource",
                    "source",
                    "realtime_source",
                    "realtimeSource",
                    "is_partial_bar",
                    "isPartialBar",
                    "is_estimated",
                    "isEstimated",
                    "estimated_fields",
                    "estimatedFields",
                    "fetched_at",
                    "fetchedAt",
                    "provider_timestamp",
                    "providerTimestamp",
                    "fallback_from",
                    "fallbackFrom",
                }
                for k, v in orig_today.items():
                    if (
                        k not in realtime_today
                        and k not in realtime_owned_fields
                        and v is not None
                    ):
                        realtime_today[k] = v
                enhanced["today"] = realtime_today
                enhanced["ma_status"] = self._compute_ma_status(
                    price, trend_result.ma5, trend_result.ma10, trend_result.ma20
                )
                enhanced["date"] = market_today
                # 旧的 price/volume_change_ratio 描述的是被替换的历史
                # today 行：替换边界统一摘除（不论源），仅在共享资格检查
                # 给出合格新值时重设——分母失效/溢出等不合格结果按缺失
                # 处理，不残留旧值（issue #169/#170 复审）。
                enhanced.pop("price_change_ratio", None)
                enhanced.pop("volume_change_ratio", None)
                yesterday = enhanced.get("yesterday")
                if yesterday_close is not None:
                    price_change_ratio = finite_price_change_ratio(
                        price, yesterday_close
                    )
                    if price_change_ratio is not None:
                        enhanced["price_change_ratio"] = round(price_change_ratio, 2)
                if vol is not None and isinstance(yesterday, dict):
                    if tencent_cn:
                        yesterday_date = str(yesterday.get("date") or "")[:10]
                        # 分母必须是 quote session 的上一实际交易日，而不是
                        # 任何更早的缓存 bar（issue #169）。
                        prev_session = (
                            self._previous_completed_session_date(
                                market_code, session_date, market_now
                            )
                            if session_date
                            else None
                        )
                        yv = (
                            _cn_daily_volume_in_shares(
                                yesterday, code=str(enhanced.get("code", ""))
                            )
                            if prev_session and yesterday_date == prev_session
                            else None
                        )
                    else:
                        yv = safe_float(yesterday.get("volume"))
                    latest_volume = safe_float(vol)
                    volume_change_ratio = finite_volume_change_ratio(
                        latest_volume, yv
                    )
                    if volume_change_ratio is not None:
                        enhanced["volume_change_ratio"] = round(
                            volume_change_ratio, 2
                        )

        # ETF/index flag for analyzer prompt (Fixes #274)
        enhanced["is_index_etf"] = SearchService.is_index_or_etf(
            context.get("code", ""), enhanced.get("stock_name", stock_name)
        )

        # P0: append unified fundamental block; keep as additional context only
        enhanced["fundamental_context"] = (
            fundamental_context
            if isinstance(fundamental_context, dict)
            else self.fetcher_manager.build_failed_fundamental_context(
                context.get("code", ""),
                "invalid fundamental context",
            )
        )

        return enhanced

    def _attach_belong_boards_to_fundamental_context(
        self,
        code: str,
        fundamental_context: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Attach A-share board membership as a top-level supplemental field.

        Keep this as a shallow copy so cached fundamental contexts are not
        mutated in place after retrieval.
        """
        if isinstance(fundamental_context, dict):
            enriched_context = dict(fundamental_context)
        else:
            enriched_context = self.fetcher_manager.build_failed_fundamental_context(
                code,
                "invalid fundamental context",
            )

        existing_boards = enriched_context.get("belong_boards")
        if isinstance(existing_boards, list):
            enriched_context["belong_boards"] = list(existing_boards)
            self._attach_concept_membership(code, enriched_context)
            return enriched_context

        boards_block = enriched_context.get("boards")
        boards_status = (
            boards_block.get("status") if isinstance(boards_block, dict) else None
        )
        coverage = enriched_context.get("coverage")
        boards_coverage = coverage.get("boards") if isinstance(coverage, dict) else None
        market = enriched_context.get("market")
        if not isinstance(market, str) or not market.strip():
            market = get_market_for_stock(normalize_stock_code(code))

        # For HK/US: the offshore adapter already populates belong_boards from
        # yfinance sector/industry. Don't overwrite it (and we have no AkShare
        # 板块 endpoint for those markets anyway). Default to [] when callers
        # pass a minimal context without the key.
        if market != "cn":
            enriched_context.setdefault("belong_boards", [])
            return enriched_context

        if boards_status == "not_supported" or boards_coverage == "not_supported":
            enriched_context["belong_boards"] = []
            self._attach_concept_membership(code, enriched_context)
            return enriched_context

        # issue #45：个股概念归属走 iFinD，不再调用东财公开所属板块/概念接口。
        # 行业分类留在 Choice research.industry，不把概念写进 belong_boards。
        enriched_context["belong_boards"] = []
        self._attach_concept_membership(code, enriched_context)
        return enriched_context

    @staticmethod
    def _attach_concept_membership(code: str, enriched_context: Dict[str, Any]) -> None:
        """A 股最新概念归属只走 iFinD 适配入口，失败记 error，不打公开探针。"""
        market = enriched_context.get("market")
        if market not in (None, "", "cn"):
            return
        if isinstance(enriched_context.get("concept_membership"), dict):
            return
        from time import monotonic
        from src.config import get_config
        from src.core.research_run import current_research

        # 阶段 0 已独立取得的概念归属（issue #51）只在同一证券上复用。
        run = current_research.get()
        stage_context = getattr(run, "context", None)
        stage_membership = getattr(stage_context, "concept_membership", None)
        stage_code = str(getattr(stage_context, "stock_code", "") or "")
        if (
            isinstance(stage_membership, dict)
            and stage_membership
            and normalize_stock_code(stage_code) == normalize_stock_code(code)
            and normalize_stock_code(code)
        ):
            enriched_context["concept_membership"] = stage_membership
            return
        from src.agent.tools.data_tools import _concept_membership

        config = get_config()
        timeout = config.ifind_http_timeout_seconds if config.http_profile_active else config.ifind_mcp_timeout_seconds
        enriched_context["concept_membership"] = _concept_membership(code, monotonic() + float(timeout))

    def _ensure_agent_history(self, code: str, min_days: int = 240) -> None:
        """Ensure at least *min_days* of K-line history is in DB for agent tools."""
        from src.services.history_loader import (
            db_bars_carry_ifind,
            get_frozen_target_date,
            current_window_frame,
            load_history_df,
        )

        target = get_frozen_target_date()
        if target is None:
            target = self._resolve_resume_target_date(code)
        # issue #86：启用范围内按共享窗口覆盖判断与有界扩窗（同源一致才整窗替换），
        # 不再仅按 DB 行数判足（旧行可能来自旧源/旧基点）。
        from data_provider.ifind_daily_adapter import ifind_daily_read_scope

        if ifind_daily_read_scope(code):
            try:
                from data_provider.ifind_http_daily_adapter import is_ifind_http_daily_source

                window = current_window_frame(code, min_rows=min_days)
                # 趋势允许短历史。仅 HTTP 优先的 Agent 补足请求交给
                # load_history_df 按真实需求跨度判断，不能把跨过昨天当成已覆盖。
                if window is not None and (
                    len(window[0]) >= min_days
                    or not getattr(self.config, "ifind_http_daily_first", False)
                    or not is_ifind_http_daily_source(window[1])
                ):
                    logger.debug("[%s] Agent history: shared window covers %d rows", code, min_days)
                    return
            except ResearchStopped:
                raise
            except Exception as e:
                from src.services.history_loader import propagate_if_control_exhausted

                propagate_if_control_exhausted(e)
                logger.debug("[%s] shared window coverage check failed: %s", code, e)
            try:
                df, source = load_history_df(code, days=min_days, target_date=target)
                from src.services.history_loader import refuse_stopped_or_expired

                refuse_stopped_or_expired()
                if df is not None and not df.empty:
                    self.db.save_daily_data(df, code, source)
                    logger.info(
                        "[%s] Prefetched %d rows of shared-window history for agent (source: %s)",
                        code, len(df), source,
                    )
                else:
                    # 预取边界如实记录显式失败原因（如换源扩窗被拒）。
                    logger.info(
                        "[%s] Agent history prefetch: shared window demand unavailable: %s",
                        code, source,
                    )
            except ResearchStopped:
                raise
            except Exception as e:
                from src.services.history_loader import propagate_if_control_exhausted

                propagate_if_control_exhausted(e)
                logger.warning("[%s] Agent history prefetch failed: %s", code, e)
            return
        start = target - timedelta(days=int(min_days * 1.8))
        bars = self.db.get_data_range(code, start, target)
        # issue #86 revision-2：DB 行数判足同样过 iFinD 遗留行资格边界——含
        # iFinD 行（含混合）不视为充足，整窗走原链重取；纯旧源保持原规则。
        sufficient = bool(bars) and len(bars) >= min(min_days, 200) and not db_bars_carry_ifind(bars)
        if sufficient:
            logger.debug(
                "[%s] Agent history: %d bars in DB, sufficient", code, len(bars)
            )
            return
        try:
            df, source = self.fetcher_manager.get_daily_data(code, days=min_days)
            if df is not None and not df.empty:
                self.db.save_daily_data(df, code, source)
                logger.info(
                    "[%s] Prefetched %d rows of history for agent (source: %s)",
                    code,
                    len(df),
                    source,
                )
        except ResearchStopped:
            raise
        except Exception as e:
            logger.warning("[%s] Agent history prefetch failed: %s", code, e)

    def _compute_trend(
        self, code: str, stock_name: str, realtime_quote
    ) -> Optional[TrendAnalysisResult]:
        """趋势分析：启用范围内只从本次共享完整窗口构造（issue #86）。

        启用且合格的证券在共享窗口获取失败/缺失时**不回退旧 DB**（旧行可能
        来自旧源/旧基点，不能与新失败拼算）；未启用/不合格标的回退既有 DB
        读取（89 自然日），但读取范围含本票遗留 iFinD 行时拒绝该缓存并经
        ``load_history_df`` 整窗走原链重取（纯旧源混存保持既有规则）。
        """
        try:
            from src.services.history_loader import (
                db_bars_carry_ifind,
                get_frozen_target_date,
                current_window_frame,
                load_history_df,
            )

            _mkt = get_market_for_stock(normalize_stock_code(code))
            frozen = get_frozen_target_date()
            end_date = frozen if frozen else get_market_now(_mkt).date()
            start_date = end_date - timedelta(days=89)  # ~60 trading days for MA60
            df: Optional[pd.DataFrame] = None
            from data_provider.ifind_daily_adapter import ifind_daily_read_scope

            enabled_read = ifind_daily_read_scope(code)
            if enabled_read:
                try:
                    window = current_window_frame(code, min_rows=60)
                    if window is not None:
                        df = window[0]
                except ResearchStopped:
                    raise
                except Exception as e:
                    from src.services.history_loader import propagate_if_control_exhausted

                    propagate_if_control_exhausted(e)
                    logger.debug(f"{stock_name}({code}) 共享窗口趋势数据不可用: {e}")
                # 启用范围内共享窗口缺失即趋势缺失：不以旧 DB 行复活。
            else:
                historical_bars = self.db.get_data_range(code, start_date, end_date)
                if historical_bars and db_bars_carry_ifind(historical_bars):
                    logger.info(
                        f"{stock_name}({code}) 趋势 DB 窗口含遗留 iFinD 行，整窗走原链重取"
                    )
                    fresh_df, _fresh_source = load_history_df(code, days=60, target_date=end_date)
                    if fresh_df is not None and not fresh_df.empty:
                        df = fresh_df
                elif historical_bars:
                    df = pd.DataFrame([bar.to_dict() for bar in historical_bars])
            if df is not None and not df.empty:
                # Issue #234: Augment with realtime for intraday MA calculation
                if self.config.enable_realtime_quote and realtime_quote:
                    df = self._augment_historical_with_realtime(df, realtime_quote, code)
                trend_result = self.trend_analyzer.analyze(df, code)
                logger.info(
                    f"{stock_name}({code}) 趋势分析: {trend_result.trend_status.value}, "
                    f"买入信号={trend_result.buy_signal.value}, 评分={trend_result.signal_score}"
                )
                return trend_result
        except ResearchStopped:
            raise
        except Exception as e:
            from src.services.history_loader import propagate_if_control_exhausted

            propagate_if_control_exhausted(e)
            logger.warning(f"{stock_name}({code}) 趋势分析失败: {e}", exc_info=True)
        return None

    def _analyze_with_agent(
        self,
        code: str,
        report_type: ReportType,
        query_id: str,
        stock_name: str,
        realtime_quote: Any,
        fundamental_context: Optional[Dict[str, Any]] = None,
        trend_result: Optional[TrendAnalysisResult] = None,
        *,
        market_phase_context: Optional[Dict[str, Any]] = None,
        market_phase_summary: Optional[Dict[str, Any]] = None,
        daily_market_context: Optional[DailyMarketContext] = None,
        portfolio_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[AnalysisResult]:
        """
        使用 Agent 模式分析单只股票。
        """
        try:
            from src.agent.factory import build_agent_executor

            report_language = normalize_report_language(
                getattr(self.config, "report_language", "zh")
            )

            requested_skills = (
                self.analysis_skills
                if self.analysis_skills is not None
                else (getattr(self.config, "agent_skills", None) or None)
            )
            # Build executor from shared factory (ToolRegistry and SkillManager prototype are cached)
            executor = build_agent_executor(self.config, requested_skills)

            # Build initial context to avoid redundant tool calls
            initial_context: Dict[str, Any] = {
                "stock_code": code,
                "stock_name": stock_name,
                "report_type": report_type.value,
                "report_language": report_language,
                "fundamental_context": fundamental_context,
            }
            if isinstance(portfolio_context, dict):
                initial_context["portfolio_context"] = dict(portfolio_context)
            if self.analysis_skills is not None:
                initial_context["skills"] = self.analysis_skills
            if market_phase_context is not None:
                initial_context["market_phase_context"] = market_phase_context
            self._attach_daily_market_context(
                initial_context,
                daily_market_context,
                report_language=report_language,
            )

            agent_quote_dict: Optional[Dict[str, Any]] = None
            if realtime_quote:
                agent_quote_dict = self._safe_to_dict(realtime_quote) or {}
                # Issue #169：分析视角共用投影——量比随 session 准入，
                # 未准入的 Tencent 报价原始量/额标记不可用（与主管线当日
                # bar 准入同语义），价格与 provenance 原样。
                project_analytical_quote_payload(
                    agent_quote_dict,
                    realtime_quote,
                    market=get_market_for_stock(normalize_stock_code(code)) or "cn",
                )
                drop_rejected_volume_ratio_record(
                    agent_quote_dict, agent_quote_dict["volume_ratio"]
                )
                initial_context["realtime_quote"] = agent_quote_dict
            if trend_result:
                initial_context["trend_result"] = self._safe_to_dict(trend_result)

            # Issue #1066: ensure deep history is in DB before agent tools run
            self._ensure_agent_history(code)

            analysis_context = self._load_agent_analysis_context(code, stock_name)
            market = get_market_for_stock(normalize_stock_code(code)) or "cn"
            (
                analysis_context_pack_summary,
                analysis_context_pack_overview,
            ) = self._build_analysis_context_pack_outputs(
                self._build_agent_analysis_artifacts(
                    code=code,
                    stock_name=stock_name,
                    market=market,
                    phase=market_phase_context,
                    initial_context=initial_context,
                    fundamental_context=fundamental_context,
                    query_id=query_id,
                    base_context=analysis_context,
                    portfolio_context=portfolio_context,
                ),
                report_language=report_language,
                code=code,
                query_id=query_id,
            )
            if analysis_context_pack_summary:
                initial_context["analysis_context_pack_summary"] = (
                    analysis_context_pack_summary
                )

            # 运行 Agent
            if report_language == "en":
                message = f"Analyze stock {code} ({stock_name}) and return the full decision dashboard JSON in English."
            else:
                message = f"请分析股票 {code} ({stock_name})，并生成决策仪表盘报告。"
            llm_started_at = time.monotonic()
            try:
                record_llm_run_started(
                    model=getattr(self.config, "agent_litellm_model", None),
                    call_type="agent_analysis",
                )
                from src.config import agent_profile_scope
                with agent_profile_scope(self._ordinary_stock_analysis()):
                    agent_result = executor.run(message, context=initial_context)
            except Exception as exc:
                record_llm_run(
                    success=False,
                    model=getattr(self.config, "agent_litellm_model", None),
                    call_type="agent_analysis",
                    duration_ms=int((time.monotonic() - llm_started_at) * 1000),
                    error_type=type(exc).__name__,
                    error_message=exc,
                )
                raise

            # 转换为 AnalysisResult
            result = self._agent_result_to_analysis_result(
                agent_result,
                code,
                stock_name,
                report_type,
                query_id,
                trend_result=trend_result,
            )
            record_llm_run(
                success=bool(result and getattr(result, "success", True)),
                model=getattr(result, "model_used", None)
                if result
                else getattr(agent_result, "model", None),
                call_type="agent_analysis",
                duration_ms=int((time.monotonic() - llm_started_at) * 1000),
                error_type=(
                    None
                    if result and getattr(result, "success", True)
                    else "AgentResultError"
                ),
                error_message=(
                    getattr(result, "error_message", None)
                    if result and not getattr(result, "success", True)
                    else ("Agent returned empty result" if result is None else None)
                ),
            )
            if result:
                result.query_id = query_id
            # Agent weak integrity: placeholder fill only, no LLM retry
            if result and getattr(self.config, "report_integrity_enabled", False):
                from src.analyzer import check_content_integrity, apply_placeholder_fill

                pass_integrity, missing = check_content_integrity(
                    result,
                    require_phase_decision=isinstance(market_phase_summary, dict),
                )
                if not pass_integrity:
                    apply_placeholder_fill(result, missing)
                    logger.info(
                        "[LLM完整性] integrity_mode=agent_weak 必填字段缺失 %s，已占位补全",
                        missing,
                    )
            # price_position fallback (same as non-agent path Step 7.6)
            if result:
                fill_price_position_if_needed(result, trend_result, realtime_quote)
                realtime_data = initial_context.get("realtime_quote", {})
                if isinstance(realtime_data, dict):
                    result.current_price = realtime_data.get("price")
                    result.change_pct = realtime_data.get("change_pct")
                action_source_advice = getattr(result, "operation_advice", None)
                stabilize_decision_with_structure(
                    result, trend_result, fundamental_context
                )
                adjustments = apply_phase_decision_guardrails(
                    result,
                    market_phase_summary=market_phase_summary,
                    analysis_context_pack_overview=analysis_context_pack_overview,
                    report_language=cast(
                        str,
                        getattr(result, "report_language", None)
                        or getattr(self.config, "report_language", "zh"),
                    ),
                )
                if adjustments:
                    logger.info(
                        "[phase_decision_guardrail] Applied agent adjustments for %s: %s",
                        code,
                        adjustments,
                    )
                market_context_adjustments = apply_daily_market_context_guardrail(
                    result,
                    daily_market_context=initial_context.get("daily_market_context"),
                    report_language=cast(
                        str,
                        getattr(result, "report_language", None)
                        or getattr(self.config, "report_language", "zh"),
                    ),
                )
                if market_context_adjustments:
                    logger.info(
                        "[daily_market_context_guardrail] Applied agent adjustments for %s: %s",
                        code,
                        market_context_adjustments,
                    )
                self._apply_midterm_compass(
                    result,
                    code,
                    prior_softened=bool(market_context_adjustments),
                    prior_suppressed=bool(adjustments),
                )
                if isinstance(fundamental_context, dict):
                    result.fundamental_context = fundamental_context
                result.market_phase_summary = market_phase_summary
                result.analysis_context_pack_overview = analysis_context_pack_overview
                self._refresh_decision_action_for_final_result(
                    result,
                    report_type=report_type.value,
                    previous_operation_advice=action_source_advice,
                )

            # Agent 路径: 长线投研框架集成 (Research Framework Integration)
            if result is not None:
                # Inject research_framework-compatible keys into initial_context
                # so _extract_raw_data_from_context can find them.
                # Agent path stores raw objects under agent-style keys (realtime_quote,
                # trend_result) but the scoring engine expects enhanced_context-style
                # keys (realtime, trend_analysis, today, yesterday).
                if realtime_quote and agent_quote_dict:
                    # 复用已投影的 agent_quote_dict（副本）：两次独立时钟
                    # 投影可能在收盘边界给出互相矛盾的量比/量额语义。
                    rt = dict(agent_quote_dict)
                    initial_context["realtime"] = rt
                if trend_result:
                    tr = self._safe_to_dict(trend_result) or {}
                    initial_context["trend_analysis"] = tr
                if isinstance(analysis_context, dict):
                    initial_context["today"] = analysis_context.get("today", {})
                    initial_context["yesterday"] = analysis_context.get("yesterday", {})
                integrated: Optional[AnalysisResult] = (
                    self._integrate_research_framework(result, initial_context)
                )
                if integrated is not None:
                    result = integrated

            resolved_stock_name = result.name if result and result.name else stock_name

            # 保存新闻情报到数据库（Agent 工具结果仅用于 LLM 上下文，未持久化，Fixes #396）
            # 使用 search_stock_news（与 Agent 工具调用逻辑一致），仅 1 次 API 调用，无额外延迟
            if self.search_service is not None and self.search_service.is_available:
                try:
                    news_response = self.search_service.search_stock_news(
                        stock_code=code, stock_name=resolved_stock_name, max_results=5
                    )
                    if news_response.success and news_response.results:
                        query_context = self._build_query_context(query_id=query_id)
                        self.db.save_news_intel(
                            code=code,
                            name=resolved_stock_name,
                            dimension="latest_news",
                            query=news_response.query,
                            response=news_response,
                            query_context=query_context,
                        )
                        logger.info(
                            f"[{code}] Agent 模式: 新闻情报已保存 {len(news_response.results)} 条"
                        )
                except Exception as e:
                    logger.warning(f"[{code}] Agent 模式保存新闻情报失败: {e}")

            # 保存分析历史记录
            if result and result.success:
                try:
                    agent_context_snapshot = self._build_context_snapshot(
                        enhanced_context={
                            **self._without_runtime_prompt_context(initial_context),
                            "stock_name": resolved_stock_name,
                        },
                        news_content=initial_context.get("news_context"),
                        realtime_quote=realtime_quote,
                        analysis_context_pack_overview=analysis_context_pack_overview,
                        market_phase_summary=market_phase_summary,
                        midtrend_compass=getattr(result, "midtrend_compass", None),
                    )
                    result.diagnostic_context_snapshot = agent_context_snapshot
                    agent_context_snapshot["stock_name"] = resolved_stock_name
                    # issue #173：Agent 路径同一套新闻输入状态契约——从本次
                    # 运行的新闻工具调用归纳，独立于快照落库。溯源取采纳进
                    # 上下文的投影 payload（agent_quote_dict），不读原始报价。
                    # issue #175：冻结模型可见的工具证据（同次回合记录）；
                    # 模型返回后的报告页补充检索不是模型输入，不进 adopted_news。
                    # 复审 6/最终复审 1：按入参股票选样一次，状态聚合与冻结
                    # 证据消费同一份过滤日志——并发比较研究里另一证券的
                    # 成功/失败都不得进入本报告的新闻状态或 adopted。
                    agent_tool_calls_log = scope_agent_news_tool_log(
                        getattr(agent_result, "tool_calls_log", None),
                        stock_code=code,
                    )
                    agent_run_metadata = compose_report_run_metadata(
                        announcements=report_catalog(code, self.config),
                        news_outcome=build_news_outcome_from_agent_log(
                            agent_tool_calls_log
                        ),
                        quote_provenance=build_adopted_quote_provenance(
                            initial_context.get("realtime_quote"),
                            quote=realtime_quote,
                        ),
                        query_id=query_id,
                        stock_code=code,
                        adopted_news=build_adopted_news_from_agent_log(
                            agent_tool_calls_log
                        ),
                    )
                    result.report_run_metadata = agent_run_metadata
                    saved_history_id = self.db.save_analysis_history(
                        result=result,
                        query_id=query_id,
                        report_type=report_type.value,
                        news_content=None,
                        context_snapshot=agent_context_snapshot,
                        save_snapshot=self.save_context_snapshot,
                        run_metadata=agent_run_metadata,
                    )
                    valid_saved_history_id = (
                        isinstance(saved_history_id, int)
                        and not isinstance(saved_history_id, bool)
                        and saved_history_id > 0
                    )
                    record_history_run(
                        report_saved=bool(saved_history_id),
                        metadata_saved=bool(saved_history_id),
                        analysis_history_id=(
                            saved_history_id if valid_saved_history_id else None
                        ),
                    )
                    if valid_saved_history_id:
                        self._extract_decision_signal_after_history_save(
                            result=result,
                            query_id=query_id,
                            source_report_id=saved_history_id,
                            report_type=report_type.value,
                            context_snapshot=agent_context_snapshot,
                        )
                    latest_diagnostic_snapshot = current_diagnostic_snapshot()
                    if latest_diagnostic_snapshot is not None:
                        agent_context_snapshot["diagnostics"] = (
                            latest_diagnostic_snapshot
                        )
                        result.diagnostic_context_snapshot = agent_context_snapshot
                except Exception as e:
                    record_history_run(
                        report_saved=False,
                        metadata_saved=False,
                        error_message=e,
                    )
                    logger.warning(f"[{code}] 保存 Agent 分析历史失败: {e}")

            return result

        except ResearchStopped:
            raise
        except Exception as e:
            from src.services.history_loader import propagate_if_control_exhausted

            propagate_if_control_exhausted(e)
            logger.error(f"[{code}] Agent 分析失败: {e}")
            logger.exception(f"[{code}] Agent 详细错误信息:")
            return None

    def _load_agent_analysis_context(
        self, code: str, stock_name: str
    ) -> Dict[str, Any]:
        """Load daily-bar context for Agent pack summaries without blocking analysis."""
        # issue #86 revision-2：统一资格入口（共享窗口优先；DB 经 iFinD 遗留行
        # 污染判定，被污染窗口整窗原链重取；获取失败不回退被污染旧行）。
        try:
            from src.services.history_loader import qualified_analysis_context

            shared = qualified_analysis_context(
                code, self.db, analyze_ma=self.db._analyze_ma_status
            )
            if isinstance(shared, dict):
                shared.setdefault("code", code)
                if stock_name:
                    shared.setdefault("stock_name", stock_name)
                return shared
        except ResearchStopped:
            raise
        except Exception as exc:
            from src.services.history_loader import propagate_if_control_exhausted

            propagate_if_control_exhausted(exc)
            logger.debug(
                "[%s] qualified analysis context unavailable: %s", code, exc
            )

        return {
            "code": code,
            "stock_name": stock_name,
            "data_missing": True,
            "today": {},
            "yesterday": {},
        }

    def _load_daily_market_context(
        self,
        market: str,
        *,
        force_refresh: bool = False,
        target_date: Optional[date] = None,
    ) -> Optional[DailyMarketContext]:
        """Load/generate today's market context when market review is explicitly enabled."""
        if getattr(self, "daily_market_context_enabled", True) is not True:
            return None
        if getattr(self.config, "daily_market_context_enabled", True) is not True:
            return None
        if getattr(self.config, "market_review_enabled", None) is not True:
            return None

        try:
            service = getattr(self, "_daily_market_context_service", None)
            if service is None:
                service_lock = self._get_daily_market_context_service_lock()
                with service_lock:
                    service = getattr(self, "_daily_market_context_service", None)
                    if service is None:
                        service = DailyMarketContextService(db_manager=self.db)
                        self._daily_market_context_service = service
            get_context_kwargs: Dict[str, Any] = {
                "region": market,
                "config": self.config,
                "notifier": self.notifier,
                "analyzer": self.analyzer,
                "search_service": self.search_service,
                "force_refresh": force_refresh,
                "allow_generate": getattr(
                    self, "daily_market_context_allow_generate", True
                ),
                "target_date": target_date,
            }
            current_query_id = getattr(self, "query_id", None)
            if isinstance(current_query_id, str) and current_query_id.strip():
                get_context_kwargs["current_query_id"] = current_query_id
            return service.get_context(**get_context_kwargs)
        except Exception as exc:
            logger.warning(
                "加载大盘环境上下文失败，个股分析继续: %s", exc, exc_info=True
            )
            return None

    def _get_daily_market_context_service_lock(self) -> threading.Lock:
        service_lock = getattr(self, "_daily_market_context_service_lock", None)
        if service_lock is not None:
            return cast(threading.Lock, service_lock)
        with _DAILY_MARKET_CONTEXT_SERVICE_LOCK_INIT_GUARD:
            service_lock = getattr(self, "_daily_market_context_service_lock", None)
            if service_lock is None:
                service_lock = threading.Lock()
                self._daily_market_context_service_lock = service_lock
            return service_lock

    @staticmethod
    def _coerce_daily_market_context_date(value: Any) -> Optional[date]:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value[:10])
            except ValueError:
                return None
        return None

    @staticmethod
    def _attach_daily_market_context(
        target_context: Dict[str, Any],
        daily_market_context: Optional[DailyMarketContext],
        *,
        report_language: str,
    ) -> None:
        """Attach only the safe daily market summary to runtime analysis context."""
        if daily_market_context is None:
            return
        safe_context = daily_market_context.to_safe_dict()
        prompt_section = format_daily_market_context_prompt_section(
            safe_context,
            report_language=report_language,
        )
        if not prompt_section:
            return
        target_context["daily_market_context"] = safe_context
        target_context["daily_market_context_summary"] = prompt_section

    def _attach_market_overview(
        self,
        target_context: Dict[str, Any],
        market: str,
    ) -> None:
        """P5-fix: 注入大盘指数 + 市场统计（供 macro 维度推断 liquidity/monetary）。

        单只股分析与批量分析都走这条路径；优先复用 main_indices（已有限时
        缓存），market_stats 单次拉取。失败时静默（target_context 不变），
        不影响后续 LLM / 评分流程。

        Args:
            target_context: enhanced_context（就地修改）
            market: 市场代码（cn / hk / us）
        """
        if not market:
            return
        # issue #66：同一调用者的连续取数都受停止契约约束——指数取数后若已收到
        # 停止，不再进入下一个无界 stats 调用。
        if pipeline_stopped():
            logger.debug("[market_overview] 停止后跳过大盘指数/统计取数")
            return
        try:
            indices = self.fetcher_manager.get_main_indices(market) or []
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "[market_overview] get_main_indices(%s) failed: %s", market, exc
            )
            indices = []
        if indices:
            target_context["main_indices"] = list(indices)
        if pipeline_stopped():
            logger.debug("[market_overview] 停止后跳过 market_stats 取数")
            return
        try:
            stats = self.fetcher_manager.get_market_stats(purpose=f"stock:{market}")
        except Exception as exc:  # noqa: BLE001
            logger.debug("[market_overview] get_market_stats failed: %s", exc)
            stats = None
        if stats:
            target_context["market_stats"] = dict(stats)

    def _agent_result_to_analysis_result(
        self,
        agent_result,
        code: str,
        stock_name: str,
        report_type: ReportType,
        query_id: str,
        trend_result: Optional[TrendAnalysisResult] = None,
    ) -> AnalysisResult:
        """
        将 AgentResult 转换为 AnalysisResult。
        """
        report_language = normalize_report_language(
            getattr(self.config, "report_language", "zh")
        )
        dash = None
        result = AnalysisResult(
            code=code,
            name=stock_name,
            sentiment_score=50,
            trend_prediction="Unknown" if report_language == "en" else "未知",
            operation_advice="Watch" if report_language == "en" else "观望",
            confidence_level=localize_confidence_level("medium", report_language),
            report_language=report_language,
            success=agent_result.success,
            error_message=agent_result.error or None,
            data_sources=f"agent:{agent_result.provider}",
            model_used=agent_result.model or None,
        )

        if agent_result.success and agent_result.dashboard:
            dash = agent_result.dashboard
            ai_stock_name = str(dash.get("stock_name", "")).strip()
            if ai_stock_name and self._is_placeholder_stock_name(stock_name, code):
                result.name = ai_stock_name

            nested_dashboard = dash.get("dashboard") if isinstance(dash, dict) else None

            raw_score = self._agent_dashboard_value(
                dash,
                nested_dashboard,
                "sentiment_score",
                scalar=True,
            )
            if self._is_agent_field_missing(raw_score, scalar=True):
                fallback_score = self._trend_score_fallback(trend_result)
                if fallback_score is not None:
                    result.sentiment_score = fallback_score
                    self._mark_trend_fallback_source(result)
            else:
                result.sentiment_score = self._safe_int(raw_score, 50)

            raw_trend = self._agent_dashboard_value(
                dash,
                nested_dashboard,
                "trend_prediction",
                scalar=True,
                expect_text=True,
            )
            if self._is_agent_field_missing(raw_trend, scalar=True, expect_text=True):
                trend_label = self._trend_label_fallback(
                    trend_result,
                    report_language,
                )
                if trend_label:
                    result.trend_prediction = trend_label
                    self._mark_trend_fallback_source(result)
            else:
                result.trend_prediction = str(raw_trend)

            raw_advice = self._agent_dashboard_value(
                dash,
                nested_dashboard,
                "operation_advice",
                scalar=True,
                allow_dict=True,
                expect_text=True,
            )
            extracted_advice = ""
            if isinstance(raw_advice, dict):
                # LLM may return {"no_position": "...", "has_position": "..."}
                extracted_advice = self._extract_advice_text_from_dict(raw_advice)
                if extracted_advice:
                    result.operation_advice = localize_operation_advice(
                        extracted_advice,
                        report_language,
                    )
                else:
                    signal_label = self._trend_signal_fallback(
                        trend_result,
                        report_language,
                    )
                    if signal_label:
                        result.operation_advice = signal_label
                        self._mark_trend_fallback_source(result)
            elif not self._is_agent_field_missing(
                raw_advice,
                scalar=True,
                allow_dict=True,
                expect_text=True,
            ):
                result.operation_advice = (
                    str(raw_advice)
                    if raw_advice
                    else ("Watch" if report_language == "en" else "观望")
                )
            else:
                signal_label = self._trend_signal_fallback(
                    trend_result, report_language
                )
                if signal_label:
                    result.operation_advice = signal_label
                    self._mark_trend_fallback_source(result)
            from src.agent.protocols import normalize_decision_signal

            raw_decision = self._agent_dashboard_value(
                dash,
                nested_dashboard,
                "decision_type",
                scalar=True,
                expect_text=True,
            )
            if self._is_agent_field_missing(
                raw_decision, scalar=True, expect_text=True
            ):
                trend_decision = self._trend_decision_fallback(trend_result)
                decision_from_advice = infer_decision_type_from_advice(
                    result.operation_advice,
                    default="",
                )
                if decision_from_advice:
                    result.decision_type = decision_from_advice
                    if (
                        self._is_agent_field_missing(
                            raw_advice,
                            scalar=True,
                            allow_dict=True,
                            expect_text=True,
                        )
                        and not extracted_advice
                        and trend_decision
                    ):
                        self._mark_trend_fallback_source(result)
                else:
                    result.decision_type = trend_decision or "hold"
                    if trend_decision:
                        self._mark_trend_fallback_source(result)
            else:
                result.decision_type = normalize_decision_signal(raw_decision)
            result.confidence_level = localize_confidence_level(
                self._agent_dashboard_value(dash, nested_dashboard, "confidence_level")
                or result.confidence_level,
                report_language,
            )
            raw_summary = self._agent_dashboard_value(
                dash,
                nested_dashboard,
                "analysis_summary",
                scalar=True,
                expect_text=True,
            )
            if not self._is_agent_field_missing(
                raw_summary, scalar=True, expect_text=True
            ):
                result.analysis_summary = str(raw_summary)
            else:
                result.analysis_summary = self._summary_fallback_from_result(
                    result, report_language
                )
            top_level_phase_decision = (
                dash.get("phase_decision") if isinstance(dash, dict) else None
            )
            if isinstance(nested_dashboard, dict) and isinstance(
                top_level_phase_decision, dict
            ):
                nested_dashboard = dict(nested_dashboard)
                nested_dashboard.setdefault("phase_decision", top_level_phase_decision)

            # The AI returns a top-level dict that contains a nested 'dashboard' sub-key
            # with core_conclusion / battle_plan / intelligence.  AnalysisResult's helper
            # methods (get_sniper_points, get_core_conclusion, etc.) expect that inner
            # structure, so we unwrap it here.
            adopted_dashboard = nested_dashboard or dash
            # 筹码结构已随 issue #46 退休：与 LLM 路径共用同一采用边界剥离，
            # 新报告不再携带模型返回的 chip_structure；历史存档回放不受影响。
            strip_retired_chip_structure(adopted_dashboard)
            result.dashboard = adopted_dashboard
            self._backfill_agent_dashboard_fields(result, trend_result, report_language)
        else:
            self._apply_trend_fallback(result, trend_result, report_language)
            if trend_result is not None:
                result.analysis_summary = (
                    result.analysis_summary
                    or self._summary_fallback_from_result(result, report_language)
                )
                self._backfill_agent_dashboard_fields(
                    result, trend_result, report_language
                )
            if not result.error_message:
                result.error_message = (
                    "Agent failed to generate a valid decision dashboard"
                    if report_language == "en"
                    else "Agent 未能生成有效的决策仪表盘"
                )

        explicit_action = dash.get("action") if isinstance(dash, dict) else None
        if explicit_action is None:
            dashboard_value = result.dashboard
            if isinstance(dashboard_value, dict):
                explicit_action = dashboard_value.get("action")
        return populate_decision_action_fields(result, explicit_action=explicit_action)

    @staticmethod
    def _refresh_decision_action_for_final_result(
        result: AnalysisResult,
        *,
        report_type: Any,
        previous_operation_advice: Any,
    ) -> AnalysisResult:
        previous_advice = str(previous_operation_advice or "").strip()
        current_advice = str(getattr(result, "operation_advice", None) or "").strip()
        return populate_decision_action_fields(
            result,
            report_type=report_type,
            use_existing_action=(previous_advice == current_advice),
        )

    def _integrate_research_framework(
        self,
        result: Optional[AnalysisResult],
        context: Dict[str, Any],
    ) -> Optional[AnalysisResult]:
        """
        将长线投研框架集成到分析结果中。

        在主分析完成后调用，从上下文提取数据，调用 ResearchScoringService，
        并将结果注入到 AnalysisResult 的 research_framework 和 investment_conclusion 字段。

        Args:
            result: 主分析产生的 AnalysisResult
            context: 分析上下文

        Returns:
            带有长线投研框架数据的 AnalysisResult
        """
        if result is None:
            return None

        enable_rf = getattr(self.config, "enable_research_framework", True)
        if not enable_rf:
            logger.debug("[ResearchFramework] 已禁用，跳过")
            return result

        # 双轨长线桥接（A 股收敛单实现；开关默认关，内含内嵌回退）
        if getattr(self.config, "enable_longtrack_dual_track", False):
            try:
                from src.services.longtrack_bridge import integrate_longtrack_dual

                result = integrate_longtrack_dual(result, context or {})
                logger.info(
                    "[LongTrackBridge] %s 长线段接入完成（source=%s）",
                    result.code,
                    getattr(result, "longtrack_source", "unknown"),
                )
                return result
            except Exception as e:  # noqa: BLE001 - 桥接失败回退原路径
                logger.warning(
                    "[LongTrackBridge] 接入异常，回退内嵌五段式: %s", e
                )

        try:
            from src.services.research_framework_integration import (
                integrate_research_framework as rf_integrate,
            )

            result = rf_integrate(result, context, enable_research_framework=True)
            logger.info(
                f"[ResearchFramework] {result.code} 集成完成: "
                f"dimension_total={result.research_framework.get('dimension_total', 'N/A') if result.research_framework else 'N/A'}"
            )
        except ImportError as e:
            logger.debug(f"[ResearchFramework] 模块不可用: {e}")
        except Exception as e:
            logger.warning(f"[ResearchFramework] 集成失败: {e}")

        return result

    @staticmethod
    def _agent_dashboard_value(
        dash: Dict[str, Any],
        nested_dashboard: Any,
        key: str,
        *,
        scalar: bool = False,
        allow_dict: bool = False,
        expect_text: bool = False,
    ) -> Any:
        """Read a scalar from top-level agent payload, then nested dashboard fallback."""
        value = dash.get(key) if isinstance(dash, dict) else None
        if isinstance(
            nested_dashboard, dict
        ) and StockAnalysisPipeline._is_agent_field_missing(
            value,
            scalar=scalar,
            allow_dict=allow_dict,
            expect_text=expect_text,
        ):
            nested_value = nested_dashboard.get(key)
            if not StockAnalysisPipeline._is_agent_field_missing(
                nested_value,
                scalar=scalar,
                allow_dict=allow_dict,
                expect_text=expect_text,
            ):
                value = nested_value
        return value

    @staticmethod
    def _extract_advice_text_from_dict(raw_advice: dict[str, Any]) -> str:
        for field in ("has_position", "no_position"):
            if isinstance(raw_advice.get(field), str):
                text = cast(str, raw_advice[field]).strip()
                if not StockAnalysisPipeline._is_agent_placeholder_text(text):
                    return text

        for value in raw_advice.values():
            if isinstance(value, str):
                text = value.strip()
                if not StockAnalysisPipeline._is_agent_placeholder_text(text):
                    return text

        return ""

    @staticmethod
    def _is_agent_placeholder_text(text: str) -> bool:
        if not text:
            return True
        return text.lower() in {
            "n/a",
            "na",
            "none",
            "null",
            "unknown",
            "tbd",
        } or text in {
            "未知",
            "待补充",
            "数据缺失",
            "无",
        }

    @staticmethod
    def _is_agent_field_missing(
        value: Any,
        *,
        scalar: bool = False,
        allow_dict: bool = False,
        expect_text: bool = False,
    ) -> bool:
        if scalar and isinstance(value, dict):
            if not allow_dict or not value:
                return True
            return not StockAnalysisPipeline._extract_advice_text_from_dict(value)
        if value is None:
            return True
        if expect_text and scalar:
            if not isinstance(value, str):
                return True
        if isinstance(value, str):
            text = value.strip()
            return StockAnalysisPipeline._is_agent_placeholder_text(text)
        if isinstance(value, dict):
            if scalar:
                return not allow_dict
            return not value
        if scalar and isinstance(value, (list, tuple, set)):
            return True
        return False

    @staticmethod
    def _trend_score_fallback(
        trend_result: Optional[TrendAnalysisResult],
    ) -> Optional[int]:
        if trend_result is None:
            return None
        try:
            score = int(getattr(trend_result, "signal_score", 0))
        except (TypeError, ValueError):
            return None
        return score if score > 0 else None

    @staticmethod
    def _trend_label_fallback(
        trend_result: Optional[TrendAnalysisResult],
        report_language: str = "zh",
    ) -> str:
        if trend_result is None:
            return ""
        trend_status = getattr(trend_result, "trend_status", None)
        value = getattr(trend_status, "value", None) or str(trend_status or "").strip()
        if report_language != "en":
            return value
        return localize_trend_prediction(value, report_language)

    @staticmethod
    def _trend_signal_fallback(
        trend_result: Optional[TrendAnalysisResult],
        report_language: str = "zh",
    ) -> str:
        if trend_result is None:
            return ""
        buy_signal = getattr(trend_result, "buy_signal", None)
        value = getattr(buy_signal, "value", None) or str(buy_signal or "").strip()
        return localize_operation_advice(value, report_language)

    @staticmethod
    def _trend_decision_fallback(
        trend_result: Optional[TrendAnalysisResult],
    ) -> Optional[str]:
        if trend_result is None:
            return None
        signal_name = getattr(
            getattr(trend_result, "buy_signal", None), "name", ""
        ).lower()
        return {
            "strong_buy": "buy",
            "buy": "buy",
            "hold": "hold",
            "wait": "hold",
            "sell": "sell",
            "strong_sell": "sell",
        }.get(signal_name)

    @staticmethod
    def _mark_trend_fallback_source(result: AnalysisResult) -> None:
        if "trend:fallback" in (result.data_sources or ""):
            return
        result.data_sources = (
            f"{result.data_sources},trend:fallback"
            if result.data_sources
            else "trend:fallback"
        )

    @staticmethod
    def _summary_fallback_from_result(
        result: AnalysisResult, report_language: str
    ) -> str:
        trend = (result.trend_prediction or "").strip()
        advice = (result.operation_advice or "").strip()
        if trend and advice:
            if report_language == "en":
                return f"Trend view: {trend}; action advice: {advice}."
            return f"趋势结论：{trend}；操作建议：{advice}。"
        return ""

    def _backfill_agent_dashboard_fields(
        self,
        result: AnalysisResult,
        trend_result: Optional[TrendAnalysisResult],
        report_language: str,
    ) -> None:
        if not isinstance(result.dashboard, dict):
            result.dashboard = {}
        dashboard = result.dashboard

        for key in (
            "sentiment_score",
            "trend_prediction",
            "operation_advice",
            "decision_type",
            "confidence_level",
            "analysis_summary",
        ):
            current = dashboard.get(key)
            if key == "sentiment_score":
                if self._is_agent_field_missing(current, scalar=True):
                    dashboard[key] = getattr(result, key)
            elif self._is_agent_field_missing(current, scalar=True, expect_text=True):
                dashboard[key] = getattr(result, key)

        core = dashboard.get("core_conclusion")
        if not isinstance(core, dict):
            core = {}
            dashboard["core_conclusion"] = core
        if self._is_agent_field_missing(core.get("one_sentence"), scalar=True):
            core["one_sentence"] = (
                result.analysis_summary
                or self._summary_fallback_from_result(
                    result,
                    report_language,
                )
                or ("Analysis pending" if report_language == "en" else "分析待补充")
            )

        intelligence = dashboard.get("intelligence")
        if not isinstance(intelligence, dict):
            intelligence = {}
            dashboard["intelligence"] = intelligence
        risk_alerts = intelligence.get("risk_alerts")
        if (
            "risk_alerts" not in intelligence
            or self._is_agent_field_missing(risk_alerts)
            or not isinstance(risk_alerts, list)
        ):
            risk_factors = getattr(trend_result, "risk_factors", None) or []
            intelligence["risk_alerts"] = list(risk_factors)

        if result.decision_type in ("buy", "hold"):
            battle = dashboard.get("battle_plan")
            if not isinstance(battle, dict):
                battle = {}
                dashboard["battle_plan"] = battle
            sniper_points = battle.get("sniper_points")
            if not isinstance(sniper_points, dict):
                sniper_points = {}
                battle["sniper_points"] = sniper_points
            if self._is_agent_field_missing(
                sniper_points.get("stop_loss"), scalar=True
            ):
                sniper_points["stop_loss"] = self._stop_loss_fallback_from_trend(
                    trend_result,
                    report_language,
                )

    @staticmethod
    def _stop_loss_fallback_from_trend(
        trend_result: Optional[TrendAnalysisResult],
        report_language: str,
    ) -> Any:
        levels = getattr(trend_result, "support_levels", None) if trend_result else None
        if levels:
            return levels[0]
        return "To be completed" if report_language == "en" else "待补充"

    @staticmethod
    def _apply_trend_fallback(
        result: AnalysisResult,
        trend_result: Optional[TrendAnalysisResult],
        report_language: str,
    ) -> None:
        if trend_result is None:
            result.sentiment_score = 50
            result.operation_advice = "Watch" if report_language == "en" else "观望"
            return

        score = getattr(trend_result, "signal_score", None)
        if score is None:
            numeric_score = 50
        else:
            try:
                numeric_score = int(score)
            except (TypeError, ValueError):
                numeric_score = 50
        result.sentiment_score = numeric_score if numeric_score > 0 else 50

        trend_label = StockAnalysisPipeline._trend_label_fallback(
            trend_result, report_language
        )
        if trend_label:
            result.trend_prediction = trend_label

        buy_signal = getattr(trend_result, "buy_signal", None)
        signal_label = StockAnalysisPipeline._trend_signal_fallback(
            trend_result,
            report_language,
        )
        if signal_label:
            result.operation_advice = signal_label
        else:
            result.operation_advice = "Watch" if report_language == "en" else "观望"

        from src.agent.protocols import normalize_decision_signal

        signal_name = getattr(buy_signal, "name", "").lower()
        signal_to_decision = {
            "strong_buy": "buy",
            "buy": "buy",
            "hold": "hold",
            "wait": "hold",
            "sell": "sell",
            "strong_sell": "sell",
        }
        result.decision_type = signal_to_decision.get(
            signal_name, result.decision_type or "hold"
        )
        result.decision_type = normalize_decision_signal(result.decision_type)
        result.data_sources = (
            f"{result.data_sources},trend:fallback"
            if result.data_sources
            else "trend:fallback"
        )

    @staticmethod
    def _is_placeholder_stock_name(name: str, code: str) -> bool:
        """Return True when the stock name is missing or placeholder-like."""
        if not name:
            return True
        normalized = str(name).strip()
        if not normalized:
            return True
        if normalized == code:
            return True
        if normalized.startswith("股票"):
            return True
        if "Unknown" in normalized:
            return True
        return False

    @staticmethod
    def _safe_int(value: Any, default: int = 50) -> int:
        """安全地将值转换为整数。"""
        if value is None:
            return default
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        if isinstance(value, str):
            import re

            match = re.search(r"-?\d+", value)
            if match:
                return int(match.group())
        return default

    def _describe_volume_ratio(self, volume_ratio: float) -> str:
        """
        量比描述

        量比 = 当前成交量 / 过去5日平均成交量
        """
        if volume_ratio < 0.5:
            return "极度萎缩"
        elif volume_ratio < 0.8:
            return "明显萎缩"
        elif volume_ratio < 1.2:
            return "正常"
        elif volume_ratio < 2.0:
            return "温和放量"
        elif volume_ratio < 3.0:
            return "明显放量"
        else:
            return "巨量"

    def _previous_completed_session_date(
        self,
        market_code: Optional[str],
        ref_date: str,
        market_now: Any,
    ) -> Optional[str]:
        """Resolve the trading session immediately before ``ref_date``.

        Strict calendar resolution; None when the calendar is unavailable or
        the reference date falls outside the lookback window (issue #169).
        """
        sessions = recent_completed_trading_sessions(
            market_code or "cn",
            _CN_PREV_SESSION_LOOKBACK,
            current_time=market_now,
        )
        if not sessions:
            return None
        for item in sessions:
            session_text = item.isoformat()
            if session_text < ref_date:
                return session_text
        return None

    @staticmethod
    def _compute_ma_status(close: float, ma5: float, ma10: float, ma20: float) -> str:
        """
        Compute MA alignment status from price and MA values.
        Logic mirrors storage._analyze_ma_status (Issue #234).
        """
        close = close or 0
        ma5 = ma5 or 0
        ma10 = ma10 or 0
        ma20 = ma20 or 0
        if close > ma5 > ma10 > ma20 > 0:
            return "多头排列 📈"
        elif close < ma5 < ma10 < ma20 and ma20 > 0:
            return "空头排列 📉"
        elif close > ma5 and ma5 > ma10:
            return "短期向好 🔼"
        elif close < ma5 and ma5 < ma10:
            return "短期走弱 🔽"
        else:
            return "震荡整理 ↔️"

    def _augment_historical_with_realtime(
        self, df: pd.DataFrame, realtime_quote: Any, code: str
    ) -> pd.DataFrame:
        """
        使用当日实时行情补齐历史 OHLCV，用于盘中 MA 计算。
        Issue #234：技术指标使用实时价格，而不是沿用昨日收盘价。
        """
        if df is None or df.empty or "close" not in df.columns or "date" not in df.columns:
            return df
        if realtime_quote is None:
            return df
        price = getattr(realtime_quote, "price", None)
        if price is None or not (isinstance(price, (int, float)) and price > 0):
            return df

        # 非交易日可跳过实时补齐；异常情况下保持失败开放。
        enable_realtime_tech = getattr(
            self.config, "enable_realtime_technical_indicators", True
        )
        if not enable_realtime_tech:
            return df
        market = get_market_for_stock(code)
        market_now = get_market_now(market)
        market_today = market_now.date()
        if market and not is_market_open(market, market_today):
            return df

        df = ordered_daily_bars(df)
        if df.empty:
            return df
        df["date"] = df["date"].dt.date
        last_date = df.iloc[-1]["date"]
        yesterday_close = float(df.iloc[-1]["close"])
        open_p = (
            getattr(realtime_quote, "open_price", None)
            or getattr(realtime_quote, "pre_close", None)
            or yesterday_close
        )
        high_p = getattr(realtime_quote, "high", None) or price
        low_p = getattr(realtime_quote, "low", None) or price
        source = getattr(realtime_quote, "source", None)
        tencent_cn_quote = (
            market == "cn"
            and getattr(source, "value", source) == RealtimeSource.TENCENT.value
        )
        # Issue #169/#170 复审：量缺失（None）语义对任何源一致——缺失不得
        # 在准入与单位核实前被 or 0 抹平为真实 0（停牌）。
        vol = getattr(realtime_quote, "volume", None)
        amt = getattr(realtime_quote, "amount", None)
        pct = getattr(realtime_quote, "change_pct", None)

        volume_unverified = False
        if tencent_cn_quote:
            # Issue #169：Tencent 报价先过当日 session 准入（含时间语义），
            # volume 的真零/缺失不参与准入判定。
            if not provider_quote_session_admission(
                realtime_quote,
                session_date=market_today.isoformat(),
                market=market,
                market_now=market_now,
            ):
                return df
            if "volume" in df.columns:
                # 当日行将被实时行情覆盖；只核对保留的历史行。来源列缺失
                # 或历史行单位无法证实时放弃混合单位 overlay（bar 原样保留），
                # quote 量缺失（None）同样使量维度不可核实；真零照常写入。
                retained = df.iloc[:-1] if last_date >= market_today else df
                shares = [
                    _cn_daily_volume_in_shares(bar, code=code)
                    for bar in retained.to_dict("records")
                ]
                volume_unverified = any(
                    volume is None for volume in shares
                ) or vol is None
                if not volume_unverified:
                    if last_date >= market_today:
                        shares.append(vol)
                    df = df.assign(volume=shares)
                else:
                    # 历史单位未建立/无法证实或 quote 量缺失：放弃混合单位
                    # overlay，当日量也不写入（缺失不是真零）。
                    vol = None

        if last_date >= market_today:
            # 使用实时收盘价更新最后一行；先复制，避免修改调用方传入的 df。
            df = df.copy()
            idx = df.index[-1]
            df.loc[idx, "close"] = price
            if open_p is not None:
                df.loc[idx, "open"] = open_p
            if high_p is not None:
                df.loc[idx, "high"] = high_p
            if low_p is not None:
                df.loc[idx, "low"] = low_p
            if not volume_unverified and "volume" in df.columns:
                # 当日行被实时 bar 覆盖：有效新测量（真零为停牌语义、非零
                # 为实时量）随报价写入；报价量缺失时保留存量当日行里合格
                # 的量（如收盘后已落库的完整日量，不写成 NaN），存量不可
                # 核实（负/非有限/缺失）则置缺失，不保留坏值前向携带
                # （issue #170 复审）。Tencent 单位不可核实
                # （volume_unverified）当日行量保持原样，不抹掉已落库值。
                if vol is not None:
                    df.loc[idx, "volume"] = vol
                elif finite_nonnegative_volume(df.loc[idx, "volume"]) is None:
                    df.loc[idx, "volume"] = float("nan")
            if amt is not None:
                df.loc[idx, "amount"] = amt
            if pct is not None:
                df.loc[idx, "pct_chg"] = pct
        else:
            # 追加一行虚拟的当日实时 K 线。
            new_row = {
                "code": code,
                "date": market_today,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": price,
                "volume": vol,
                "amount": amt if amt is not None else 0,
                "pct_chg": pct if pct is not None else 0,
            }
            new_df = pd.DataFrame([new_row])
            df = concat_aligned_daily_frames(df, new_df)
        if volume_unverified:
            df.attrs["volume_unverified"] = True
        return df

    def _apply_midterm_compass(
        self,
        result: AnalysisResult,
        code: str,
        *,
        prior_softened: bool,
        prior_suppressed: bool,
    ) -> None:
        """P2 PR-B4: midterm compass rewriter, placed after the daily-market-context
        guardrail in the guardrail chain (plan §4.5.1).

        Fetches daily closes, computes L0/L1/L2/L3 + phase, rewrites the draft
        action per §4.5.2, and writes the most conservative result back to
        ``result``. Degradation (plan §3): any fetch/compute failure logs a
        warning and passes through unchanged. The evaluation snapshot lands on
        ``result.midtrend_compass`` and is persisted only on cron paths
        (§13.7, gated by ``self.compass_snapshot_write``).
        """
        if not getattr(self.config, "compass_enabled", False):
            return
        if result is None or code.upper() in _COMPASS_EXCLUDED_CODES:
            return
        try:
            from src.services.compass import engine as compass_engine
            from src.services.compass import fetcher as compass_fetcher
            from src.services.compass.action_mapper import map_compass_action
            from src.services.compass.rewriter import (
                CompassState,
                infer_bar_status,
                rewrite,
                to_compass_draft,
            )

            daily, weekly, _source = compass_fetcher.fetch_for_compass(
                self.fetcher_manager, code
            )
            if daily is None or len(daily) < 30:
                logger.warning(
                    "[midtrend_compass] insufficient daily bars for %s; skipped", code
                )
                return
            output = compass_engine.compute(daily, weekly)
            last_bar_date = daily.index[-1].date()
            bar_status = infer_bar_status(last_bar_date)
            draft = to_compass_draft(
                getattr(result, "action", None) or getattr(result, "operation_advice", None)
            )
            rewrite_result = rewrite(
                draft,
                CompassState(
                    weekly=output.l0,
                    annual=output.l1,
                    segment=output.l2,
                    rhythm=output.l3,
                    phase=output.phase,
                    bar_status=bar_status,
                ),
                prior_softened=prior_softened,
                prior_suppressed=prior_suppressed,
            )
            changed = rewrite_result.final_action != draft or bool(
                rewrite_result.reason_codes
            )
            if changed:
                mapped = map_compass_action(rewrite_result.final_action)
                result.decision_type = mapped.decision_type
                result.action = mapped.action
                result.operation_advice = mapped.operation_advice
                result.action_label = localize_action_label(
                    mapped.action, getattr(result, "report_language", "zh")
                )
                self._sync_compass_action_to_dashboard(
                    result,
                    decision_type=mapped.decision_type,
                    action=mapped.action,
                    action_label=result.action_label,
                    advice=mapped.operation_advice,
                )
                conclusion = getattr(result, "investment_conclusion", None)
                if isinstance(conclusion, dict):
                    conclusion["action"] = mapped.investment_action
            result.midtrend_compass = {
                "compass_version": "1.0",
                "code": code,
                "as_of_trade_date": last_bar_date.isoformat(),
                "weekly": output.l0,
                "annual": output.l1,
                "segment": output.l2,
                "rhythm": output.l3,
                "phase": output.phase,
                "bar_status": bar_status,
                "initial_action": draft,
                "final_action": rewrite_result.final_action,
                "action_reason_codes": list(rewrite_result.reason_codes),
            }
            if changed:
                logger.info(
                    "[midtrend_compass] %s: %s -> %s (%s)",
                    code,
                    draft,
                    rewrite_result.final_action,
                    rewrite_result.reason_codes,
                )
        except Exception as exc:
            logger.warning(
                "[midtrend_compass] skipped for %s: %s", code, exc, exc_info=True
            )

    @staticmethod
    def _sync_compass_action_to_dashboard(
        result: AnalysisResult,
        *,
        decision_type: str,
        action: Any,
        action_label: Any,
        advice: str,
    ) -> None:
        """Mirror a final Compass action rewrite into the persisted dashboard.

        Issue #172: the dashboard advice/state and the actionable core
        conclusion must agree with the final public action, or notifications
        and read-back show a Sell badge beside a stale Watch core. Original
        model evidence stays in ``midtrend_compass``; the guarded softening
        limitation is untouched.
        """
        dashboard = getattr(result, "dashboard", None)
        if not isinstance(dashboard, dict):
            dashboard = {}
            result.dashboard = dashboard
        dashboard["operation_advice"] = advice
        dashboard["decision_type"] = decision_type
        if "action" in dashboard:
            dashboard["action"] = action
        if "action_label" in dashboard:
            dashboard["action_label"] = action_label
        core = dashboard.get("core_conclusion")
        if isinstance(core, dict):
            core["one_sentence"] = advice
        # Issue #172 review scope: the instruction-only sell alignment is for
        # the guarded shape; a Compass-only sell without market guardrail
        # evidence keeps held-position/position prose untouched.
        if dashboard_softening_evidenced(dashboard):
            align_guarded_sell_position_fields(
                dashboard,
                action=action,
                language=getattr(result, "report_language", "zh"),
            )

    def _build_context_snapshot(
        self,
        enhanced_context: Dict[str, Any],
        news_content: Optional[str],
        realtime_quote: Any,
        news_result_count: Optional[int] = None,
        analysis_context_pack_overview: Optional[Dict[str, Any]] = None,
        market_phase_summary: Optional[Dict[str, Any]] = None,
        midtrend_compass: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        构建分析上下文快照
        """
        snapshot: Dict[str, Any] = {
            "enhanced_context": self._without_runtime_prompt_context(enhanced_context),
            "news_content": news_content,
            "realtime_quote_raw": self._safe_to_dict(realtime_quote),
        }
        if news_content is not None:
            snapshot["news_retrieval_content"] = news_content
        if news_result_count is not None:
            snapshot["news_result_count"] = news_result_count
        if analysis_context_pack_overview is not None:
            snapshot["analysis_context_pack_overview"] = analysis_context_pack_overview
        if market_phase_summary is not None:
            snapshot[MARKET_PHASE_SUMMARY_KEY] = market_phase_summary
        # §13.7：罗盘快照仅 cron（定时/批量）路径落盘，由 compass_snapshot_write 控制。
        if midtrend_compass is not None and self.compass_snapshot_write:
            snapshot["midtrend_compass"] = midtrend_compass
        diagnostic_snapshot = current_diagnostic_snapshot()
        if diagnostic_snapshot is not None:
            snapshot["diagnostics"] = diagnostic_snapshot
        if self.analysis_skills is not None:
            snapshot["skills"] = list(self.analysis_skills)
        return snapshot

    def _extract_decision_signal_after_history_save(
        self,
        *,
        result: AnalysisResult,
        query_id: str,
        source_report_id: int,
        report_type: str,
        context_snapshot: Dict[str, Any],
    ) -> None:
        """Best-effort DecisionSignal extraction after analysis history is saved."""

        assert (
            isinstance(source_report_id, int)
            and not isinstance(source_report_id, bool)
            and source_report_id > 0
        )

        try:
            diagnostic_context = get_current_diagnostic_context()
            trace_id = (
                getattr(diagnostic_context, "trace_id", None)
                or getattr(self, "trace_id", None)
                or query_id
            )
            extract_and_persist_from_analysis_result(
                result,
                context_snapshot=context_snapshot,
                source_report_id=source_report_id,
                trace_id=str(trace_id),
                query_source=getattr(self, "query_source", None) or "system",
                report_type=report_type,
            )
        except Exception as exc:
            logger.warning(
                "Decision signal extraction skipped after history save: query_id=%s stock_code=%s error=%s",
                query_id,
                getattr(result, "code", None),
                exc,
                exc_info=True,
            )

    @staticmethod
    def _build_notification_run_snapshot(
        *,
        channel: str,
        status: str,
        success: bool,
        attempts: int = 1,
        error_message: Optional[Any] = None,
    ) -> Dict[str, Any]:
        payload = {
            "channel": channel,
            "status": status,
            "success": success,
            "attempts": attempts,
            "created_at": datetime.now().isoformat(),
        }
        sanitized_error = sanitize_diagnostic_text(error_message)
        if sanitized_error:
            payload["error_message_sanitized"] = sanitized_error
        return payload

    def _refresh_saved_diagnostic_snapshot(
        self,
        *,
        result: Optional[AnalysisResult] = None,
        results: Optional[List[AnalysisResult]] = None,
        fallback_code: Optional[str] = None,
        notification_run: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Patch persisted history diagnostics with notification outcomes."""
        if not getattr(self, "save_context_snapshot", True):
            return

        db = getattr(self, "db", None)
        updater = getattr(db, "update_analysis_history_diagnostics", None)
        if not callable(updater):
            return

        diagnostic_snapshot = current_diagnostic_snapshot()
        if diagnostic_snapshot is not None:
            query_id = (
                diagnostic_snapshot.get("query_id")
                or getattr(result, "query_id", None)
                or getattr(self, "query_id", None)
            )
            code = (
                getattr(result, "code", None)
                or fallback_code
                or diagnostic_snapshot.get("stock_code")
            )
            if not query_id:
                return
            try:
                updater(query_id=query_id, code=code, diagnostics=diagnostic_snapshot)
            except Exception as exc:
                logger.warning("回写运行诊断快照失败（fail-open）: %s", exc)
            return

        if notification_run is None:
            return

        target_results = list(results or ([] if result is None else [result]))
        for item in target_results:
            query_id = getattr(item, "query_id", None) or getattr(
                self, "query_id", None
            )
            if not query_id:
                continue
            code = getattr(item, "code", None) or fallback_code
            try:
                updater(
                    query_id=query_id,
                    code=code,
                    notification_runs=[notification_run],
                )
            except Exception as exc:
                logger.warning("回写通知诊断快照失败（fail-open）: %s", exc)

    def _build_legacy_analysis_artifacts(
        self,
        *,
        code: str,
        stock_name: str,
        market: str,
        phase: Optional[Dict[str, Any]],
        context: Dict[str, Any],
        enhanced_context: Dict[str, Any],
        realtime_quote: Any,
        trend_result: Optional[TrendAnalysisResult],
        fundamental_context: Optional[Dict[str, Any]],
        news_context: Optional[str],
        news_result_count: Optional[int],
        query_id: str,
        portfolio_context: Optional[Dict[str, Any]] = None,
    ) -> PipelineAnalysisArtifacts:
        return PipelineAnalysisArtifacts(
            code=code,
            stock_name=stock_name,
            market=market,
            phase=phase,
            base_context=context,
            enhanced_context=enhanced_context,
            realtime_quote=realtime_quote,
            trend_result=trend_result,
            fundamental_context=fundamental_context,
            news_context=news_context,
            news_result_count=news_result_count,
            metadata={
                "query_id": query_id,
                "trigger_source": self.query_source,
            },
            portfolio_context=dict(portfolio_context)
            if isinstance(portfolio_context, dict)
            else None,
        )

    def _build_agent_analysis_artifacts(
        self,
        *,
        code: str,
        stock_name: str,
        market: str,
        phase: Optional[Dict[str, Any]],
        initial_context: Dict[str, Any],
        fundamental_context: Optional[Dict[str, Any]],
        query_id: str,
        base_context: Optional[Dict[str, Any]] = None,
        portfolio_context: Optional[Dict[str, Any]] = None,
    ) -> PipelineAnalysisArtifacts:
        context_candidate = base_context
        if not isinstance(context_candidate, dict):
            context_candidate = initial_context.get("analysis_context")
        if isinstance(context_candidate, dict) and context_candidate:
            daily_context = dict(context_candidate)
            daily_context.setdefault("code", code)
            if stock_name:
                daily_context.setdefault("stock_name", stock_name)
        else:
            daily_context = {
                "code": code,
                "stock_name": stock_name,
                "data_missing": True,
                "today": {},
                "yesterday": {},
            }

        return PipelineAnalysisArtifacts(
            code=code,
            stock_name=stock_name,
            market=market,
            phase=phase,
            base_context=daily_context,
            enhanced_context={},
            realtime_quote=initial_context.get("realtime_quote"),
            trend_result=initial_context.get("trend_result"),
            fundamental_context=fundamental_context,
            news_context=initial_context.get("news_context"),
            news_result_count=None,
            metadata={
                "query_id": query_id,
                "trigger_source": self.query_source,
            },
            portfolio_context=dict(portfolio_context)
            if isinstance(portfolio_context, dict)
            else None,
        )

    def _build_analysis_context_pack_outputs(
        self,
        artifacts: PipelineAnalysisArtifacts,
        *,
        report_language: str,
        code: str,
        query_id: str,
    ) -> Tuple[str, Optional[Dict[str, Any]]]:
        try:
            pack = AnalysisContextBuilder.build(artifacts)
            summary = format_analysis_context_pack_prompt_section(
                pack,
                report_language=report_language,
            )
            overview = render_analysis_context_pack_overview(
                pack,
                report_language=report_language,
            )
            return summary, overview
        except Exception as exc:
            logger.warning(
                "AnalysisContextPack output generation failed for %s query_id=%s: %s",
                code,
                query_id,
                exc,
            )
            return "", None

    @staticmethod
    def _without_runtime_prompt_context(context: Dict[str, Any]) -> Dict[str, Any]:
        """
        Return a shallow copy without runtime-only prompt context.

        Market phase and AnalysisContextPack summaries are prompt inputs only.
        P4 stores only the separately rendered public overview at snapshot top level.
        """
        sanitized = dict(context)
        sanitized.pop("market_phase_context", None)
        sanitized.pop("portfolio_context", None)
        sanitized.pop("analysis_context_pack", None)
        sanitized.pop("analysis_context_pack_summary", None)
        sanitized.pop("daily_market_context_summary", None)
        enhanced_context = sanitized.get("enhanced_context")
        if isinstance(enhanced_context, dict):
            enhanced_context = dict(enhanced_context)
            enhanced_context.pop("daily_market_context_summary", None)
            sanitized["enhanced_context"] = enhanced_context
        return sanitized

    _without_market_phase_context = _without_runtime_prompt_context

    @staticmethod
    def _resolve_resume_target_date(
        code: str, current_time: Optional[datetime] = None
    ) -> date:
        """
        Resolve the trading date used by checkpoint/resume checks.
        """
        market = get_market_for_stock(normalize_stock_code(code))
        return get_effective_trading_date(market, current_time=current_time)

    @staticmethod
    def _safe_to_dict(value: Any) -> Optional[Dict[str, Any]]:
        """
        安全转换为字典
        """
        if value is None:
            return None
        if hasattr(value, "to_dict"):
            try:
                return cast(Dict[str, Any], value.to_dict())
            except Exception:
                return None
        if hasattr(value, "__dict__"):
            try:
                return dict(value.__dict__)
            except Exception:
                return None
        return None

    def _resolve_query_source(self, query_source: Optional[str] = None) -> str:
        """
        解析请求来源。

        优先级（从高到低）：
        1. 显式传入的 query_source：调用方明确指定时优先使用，便于覆盖推断结果或兼容未来 source_message 来自非 bot 的场景
        2. 存在 source_message 时推断为 "bot"：当前约定为机器人会话上下文
        3. 存在 query_id 时推断为 "web"：Web 触发的请求会带上 query_id
        4. 默认 "system"：定时任务或 CLI 等无上述上下文时

        Args:
            query_source: 调用方显式指定的来源，如 "bot" / "web" / "cli" / "system"

        Returns:
            归一化后的来源标识字符串，如 "bot" / "web" / "cli" / "system"
        """
        if query_source:
            return query_source
        if getattr(self, "source_message", None):
            return "bot"
        if getattr(self, "query_id", None):
            return "web"
        return "system"

    def _build_query_context(self, query_id: Optional[str] = None) -> Dict[str, str]:
        """
        生成用户查询关联信息
        """
        effective_query_id = query_id or self.query_id or ""

        context: Dict[str, str] = {
            "query_id": effective_query_id,
            "query_source": self.query_source or "",
        }

        if self.source_message:
            context.update(
                {
                    "requester_platform": self.source_message.platform or "",
                    "requester_user_id": self.source_message.user_id or "",
                    "requester_user_name": self.source_message.user_name or "",
                    "requester_chat_id": self.source_message.chat_id or "",
                    "requester_message_id": self.source_message.message_id or "",
                    "requester_query": self.source_message.content or "",
                }
            )

        return context

    def _ordinary_stock_analysis(self) -> bool:
        return (
            getattr(self, "query_source", None) in ("web", "api", "bot", "cli")
            or getattr(self, "scheduled_run", False)
        )

    def process_single_stock(
        self,
        code: str,
        skip_analysis: bool = False,
        single_stock_notify: bool = False,
        report_type: ReportType = ReportType.SIMPLE,
        analysis_query_id: Optional[str] = None,
        current_time: Optional[datetime] = None,
    ) -> Optional[AnalysisResult]:
        """
        处理单只股票的完整流程

        包括：
        1. 获取数据
        2. 保存数据
        3. AI 分析
        4. 单股推送（可选，#55）

        此方法会被线程池调用，需要处理好异常

        Args:
            analysis_query_id: 查询链路关联 id
            code: 股票代码
            skip_analysis: 是否跳过 AI 分析
            single_stock_notify: 是否启用单股推送模式（每分析完一只立即推送）
            report_type: 报告类型枚举（从配置读取，Issue #119）
            current_time: 本轮运行冻结的参考时间，用于统一断点续传目标交易日判断

        Returns:
            AnalysisResult 或 None
        """
        # issue #66：调度停止后不再开始新股票的任何取数/分析工作。
        if pipeline_stopped():
            logger.info(f"[{code}] 收到停止信号，本股票任务不再开始")
            return None

        from src.core.market_policy import require_stock_market
        require_stock_market(code, self.config.enabled_markets)

        logger.info(f"========== 开始处理 {code} ==========")

        from src.services.history_loader import (
            set_frozen_target_date,
            reset_frozen_target_date,
            open_current_stock_scope,
            close_current_stock_scope,
        )

        frozen_td = self._resolve_resume_target_date(code, current_time=current_time)
        token = set_frozen_target_date(frozen_td)
        # issue #86：启用且合格的沪深普通股打开当前任务共享窗口作用域，随
        # frozen_target_date 同生命周期初始化/清理；未启用时不改变既有行为。
        from data_provider.ifind_daily_adapter import ifind_daily_read_scope

        scope_token = None
        # 自选股调度与手动任务共用目标证券作用域，未知入口不扩大出站范围。
        ordinary_http = (
            self._ordinary_stock_analysis()
            and bool(getattr(self.config, "ifind_http_daily_first", False))
        )
        if ifind_daily_read_scope(code, opening_http_analysis=ordinary_http):
            scope_token = open_current_stock_scope(
                code, target_date=frozen_td, http_daily_first=ordinary_http
            )[0]
        effective_query_id = (
            analysis_query_id or getattr(self, "query_id", None) or uuid.uuid4().hex
        )
        effective_trace_id = getattr(self, "trace_id", None) or effective_query_id
        diag_token = None
        if get_current_diagnostic_context() is None:
            diag_token = activate_run_diagnostic_context(
                trace_id=effective_trace_id,
                query_id=effective_query_id,
                stock_code=code,
                trigger_source=getattr(self, "query_source", None),
            )
        try:
            self._emit_progress(12, f"{code}：正在准备分析任务")
            # Step 1: 获取并保存数据
            success, error = self.fetch_and_save_stock_data(
                code, current_time=current_time
            )

            if not success:
                logger.warning(f"[{code}] 数据获取失败: {error}")
                # 即使获取失败，也尝试用已有数据分析
            else:
                self._emit_progress(16, f"{code}：行情数据准备完成")

            # Step 2: AI 分析
            if skip_analysis:
                logger.info(f"[{code}] 跳过 AI 分析（dry-run 模式）")
                return None

            analyze_kwargs: Dict[str, Any] = {"query_id": effective_query_id}
            if current_time is not None:
                analyze_kwargs["current_time"] = current_time
            result = self.analyze_stock(code, report_type, **analyze_kwargs)

            if result and result.success:
                logger.info(
                    f"[{code}] 分析完成: {result.operation_advice}, "
                    f"评分 {result.sentiment_score}"
                )

                # 单股推送模式（#55）：每分析完一只股票立即推送
                if single_stock_notify:
                    self._send_single_stock_notification(
                        result,
                        report_type=report_type,
                        fallback_code=code,
                    )
            elif result:
                logger.warning(
                    f"[{code}] 分析未成功: {result.error_message or '未知错误'}"
                )

            return result

        except ResearchStopped:
            raise
        except Exception as e:
            from src.services.history_loader import propagate_if_control_exhausted

            propagate_if_control_exhausted(e)
            # 捕获所有异常，确保单股失败不影响整体
            logger.exception(f"[{code}] 处理过程发生未知异常: {e}")
            return None
        finally:
            reset_run_diagnostic_context(diag_token)
            if scope_token is not None:
                close_current_stock_scope(scope_token)
            reset_frozen_target_date(token)

    def run(
        self,
        stock_codes: Optional[List[str]] = None,
        dry_run: bool = False,
        send_notification: bool = True,
        merge_notification: bool = False,
        current_time: Optional[datetime] = None,
    ) -> List[AnalysisResult]:
        """
        运行完整的分析流程

        流程：
        1. 获取待分析的股票列表
        2. 使用线程池并发处理
        3. 收集分析结果
        4. 发送通知

        Args:
            stock_codes: 股票代码列表（可选，默认使用配置中的自选股）
            dry_run: 是否仅获取数据不分析
            send_notification: 是否发送推送通知
            merge_notification: 是否合并推送（跳过本次推送，由 main 层合并个股+大盘后统一发送，Issue #190）
            current_time: 本轮运行冻结的参考时间；为空时在 run 内生成

        Returns:
            分析结果列表
        """
        start_time = time.time()

        # 使用配置中的股票列表
        if stock_codes is None:
            self.config.refresh_stock_list()
            stock_codes = self.config.stock_list

        if not stock_codes:
            logger.error("未配置自选股列表，请在 .env 文件中设置 STOCK_LIST")
            return []

        logger.info(f"===== 开始分析 {len(stock_codes)} 只股票 =====")
        logger.info(f"股票列表: {', '.join(stock_codes)}")
        logger.info(
            f"并发数: {self.max_workers}, 模式: {'仅获取数据' if dry_run else '完整分析'}"
        )

        # 冻结本轮运行的统一参考时间，避免跨市场收盘边界时同批股票使用不同目标交易日。
        resume_reference_time = current_time or datetime.now(timezone.utc)

        # === 批量预取实时行情（优化：避免每只股票都触发全量拉取）===
        # 只有股票数量 >= 5 时才进行预取，少量股票直接逐个查询更高效
        # issue #66：停止已到时不再启动预取；上一个预取期间收到停止时，
        # 后续预取不再继续启动。
        if len(stock_codes) >= 5 and not pipeline_stopped():
            prefetch_count = self.fetcher_manager.prefetch_realtime_quotes(stock_codes)
            if prefetch_count > 0:
                logger.info(
                    f"已启用批量预取架构：一次拉取全市场数据，{len(stock_codes)} 只股票共享缓存"
                )

        # Issue #455: 预取股票名称，避免并发分析时显示「股票xxxxx」
        # dry_run 仅做数据拉取，不需要名称预取，避免额外网络开销
        if not dry_run and not pipeline_stopped():
            self.fetcher_manager.prefetch_stock_names(stock_codes, use_bulk=False)

        # 单股推送模式（#55）：从配置读取
        single_stock_notify = getattr(self.config, "single_stock_notify", False)
        # Issue #119: 从配置读取报告类型
        report_type_str = getattr(self.config, "report_type", "simple").lower()
        if report_type_str == "brief":
            report_type = ReportType.BRIEF
        elif report_type_str == "full":
            report_type = ReportType.FULL
        else:
            report_type = ReportType.SIMPLE
        # Issue #128: 从配置读取分析间隔
        analysis_delay = getattr(self.config, "analysis_delay", 0)

        if single_stock_notify:
            logger.info(
                "已启用单股推送模式：分析仍并发执行，通知改为在结果收集侧串行发送（报告类型: %s）",
                report_type_str,
            )

        results: List[AnalysisResult] = []

        # 使用线程池并发处理
        # 注意：max_workers 设置较低（默认3）以避免触发反爬
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            # 提交任务（issue #66：收到所属调度停止后不再提交尚未执行的股票；
            # 已提交但尚未开始的排队 Future 在收集侧取消，运行中的 I/O 不中断）
            future_to_code: Dict[Any, str] = {}
            for code in stock_codes:
                if pipeline_stopped():
                    logger.warning(
                        f"收到停止信号，剩余 {len(stock_codes) - len(future_to_code)} 只股票不再开始"
                    )
                    break
                # copy_context：把调度停止上下文（ContextVar）带入 executor 工作线程
                # （与 src/deep_research_dims/context.py 既有提交模式一致）
                future_to_code[executor.submit(
                    copy_context().run,
                    self.process_single_stock,
                    code,
                    skip_analysis=dry_run,
                    single_stock_notify=False,
                    report_type=report_type,  # Issue #119: 传递报告类型
                    analysis_query_id=uuid.uuid4().hex,
                    current_time=resume_reference_time,
                )] = code

            # 收集结果
            for idx, future in enumerate(as_completed(future_to_code)):
                code = future_to_code[future]
                if pipeline_stopped():
                    # 仅取消尚未运行的排队 Future（cancel() 返回 True 才是已取消）；
                    # 已开始的在途 I/O 沿既有有界调用自然结束，不掩盖存活工作。
                    for pending, pending_code in future_to_code.items():
                        if pending.cancel():
                            logger.info(
                                f"[{pending_code}] 已停止：排队任务取消，不再开始"
                            )
                try:
                    result = future.result()
                    if result and result.success:
                        results.append(result)
                        if single_stock_notify and send_notification and not dry_run:
                            self._send_single_stock_notification(
                                result,
                                report_type=report_type,
                                fallback_code=code,
                            )
                    elif result and not result.success:
                        logger.warning(
                            f"[{code}] 分析结果标记为失败，不计入汇总: "
                            f"{result.error_message or '未知原因'}"
                        )

                    # Issue #128: 分析间隔 - 在个股分析和大盘分析之间添加延迟
                    if (
                        idx < len(stock_codes) - 1
                        and analysis_delay > 0
                        and not pipeline_stopped()
                    ):
                        # 注意：此 sleep 发生在“主线程收集 future 的循环”中，
                        # 并不会阻止线程池中的任务同时发起网络请求。
                        # 因此它对降低并发请求峰值的效果有限；真正的峰值主要由 max_workers 决定。
                        # 该行为目前保留（按需求不改逻辑）。
                        logger.debug(f"等待 {analysis_delay} 秒后继续下一只股票...")
                        time.sleep(analysis_delay)

                except CancelledError:
                    logger.info(f"[{code}] 排队任务已因停止信号取消，未开始")
                except Exception as e:
                    logger.error(f"[{code}] 任务执行失败: {e}")

        # 统计
        elapsed_time = time.time() - start_time

        # dry-run 模式下，数据获取成功即视为成功
        if dry_run:
            # 检查哪些股票的最新可复用交易日数据已存在
            success_count = sum(
                1
                for code in stock_codes
                if self.db.has_today_data(
                    code,
                    self._resolve_resume_target_date(
                        code, current_time=resume_reference_time
                    ),
                )
            )
            fail_count = len(stock_codes) - success_count
        else:
            success_count = len(results)
            fail_count = len(stock_codes) - success_count

        logger.info("===== 分析完成 =====")
        logger.info(
            f"成功: {success_count}, 失败: {fail_count}, 耗时: {elapsed_time:.2f} 秒"
        )

        # 保存报告到本地文件（无论是否推送通知都保存）
        if results and not dry_run:
            self._save_local_report(results, report_type)

        # 发送通知（单股推送模式下跳过汇总推送，避免重复）
        if results and send_notification and not dry_run:
            if single_stock_notify:
                # 单股推送模式：只保存汇总报告，不再重复推送
                logger.info("单股推送模式：跳过汇总推送，仅保存报告到本地")
                self._send_notifications(results, report_type, skip_push=True)
            elif merge_notification:
                # 合并模式（Issue #190）：仅保存，不推送，由 main 层合并个股+大盘后统一发送
                logger.info("合并推送模式：跳过本次推送，将在个股+大盘复盘后统一发送")
                self._send_notifications(results, report_type, skip_push=True)
            else:
                self._send_notifications(results, report_type)

        return results

    def _send_single_stock_notification(
        self,
        result: AnalysisResult,
        report_type: ReportType = ReportType.SIMPLE,
        fallback_code: Optional[str] = None,
    ) -> None:
        """发送单股通知，供直接单股入口和批量串行推送共用。"""
        if not self.notifier.is_available():
            notification_run = self._build_notification_run_snapshot(
                channel="report",
                status="not_configured",
                success=False,
                attempts=0,
            )
            record_notification_run(
                channel="report",
                status="not_configured",
                success=False,
                attempts=0,
            )
            self._refresh_saved_diagnostic_snapshot(
                result=result,
                fallback_code=fallback_code,
                notification_run=notification_run,
            )
            return

        stock_code = getattr(result, "code", None) or fallback_code or "unknown"
        notify_lock = getattr(self, "_single_stock_notify_lock", None)
        if notify_lock is None:
            with _SINGLE_STOCK_NOTIFY_LOCK_INIT_GUARD:
                notify_lock = getattr(self, "_single_stock_notify_lock", None)
                if notify_lock is None:
                    notify_lock = threading.Lock()
                    setattr(self, "_single_stock_notify_lock", notify_lock)

        with notify_lock:
            try:
                if report_type == ReportType.FULL:
                    report_content = self.notifier.generate_dashboard_report([result])
                    logger.info(f"[{stock_code}] 使用完整报告格式")
                elif report_type == ReportType.BRIEF:
                    report_content = self.notifier.generate_brief_report([result])
                    logger.info(f"[{stock_code}] 使用简洁报告格式")
                else:
                    report_content = self.notifier.generate_single_stock_report(result)
                    logger.info(f"[{stock_code}] 使用精简报告格式")

                sent = self.notifier.send(
                    report_content,
                    email_stock_codes=[stock_code],
                    route_type="report",
                    severity="info",
                    dedup_key=f"report:single:{stock_code}:{report_type.value}",
                    cooldown_key=f"report:single:{stock_code}:{report_type.value}",
                )
                notification_run = self._build_notification_run_snapshot(
                    channel="report",
                    status="success" if sent else "failed",
                    success=sent,
                )
                record_notification_run(
                    channel="report",
                    status="success" if sent else "failed",
                    success=sent,
                )
                self._refresh_saved_diagnostic_snapshot(
                    result=result,
                    fallback_code=fallback_code,
                    notification_run=notification_run,
                )
                if sent:
                    logger.info(f"[{stock_code}] 单股推送成功")
                else:
                    logger.warning(f"[{stock_code}] 单股推送失败")
            except Exception as e:
                notification_run = self._build_notification_run_snapshot(
                    channel="report",
                    status="failed",
                    success=False,
                    error_message=e,
                )
                record_notification_run(
                    channel="report",
                    status="failed",
                    success=False,
                    error_message=e,
                )
                self._refresh_saved_diagnostic_snapshot(
                    result=result,
                    fallback_code=fallback_code,
                    notification_run=notification_run,
                )
                logger.error(f"[{stock_code}] 单股推送异常: {e}")

    def _save_local_report(
        self,
        results: List[AnalysisResult],
        report_type: ReportType = ReportType.SIMPLE,
    ) -> None:
        """保存分析报告到本地文件（与通知推送解耦）"""
        try:
            report = self._generate_aggregate_report(results, report_type)
            filepath = self.notifier.save_report_to_file(report)
            logger.info(f"决策仪表盘日报已保存: {filepath}")
        except Exception as e:
            logger.error(f"保存本地报告失败: {e}")

    def _send_notifications(
        self,
        results: List[AnalysisResult],
        report_type: ReportType = ReportType.SIMPLE,
        skip_push: bool = False,
    ) -> None:
        """
        发送分析结果通知

        生成决策仪表盘格式的报告

        Args:
            results: 分析结果列表
            skip_push: 是否跳过推送（仅保存到本地，用于单股推送模式）
        """
        noise_decision = None
        noise_finalized = False
        try:
            logger.info("生成决策仪表盘日报...")
            report = self._generate_aggregate_report(results, report_type)

            # 跳过推送（单股推送模式 / 合并模式：报告已由 _save_local_report 保存）
            if skip_push:
                notification_run = self._build_notification_run_snapshot(
                    channel="report",
                    status="skipped",
                    success=False,
                    attempts=0,
                )
                record_notification_run(
                    channel="report",
                    status="skipped",
                    success=False,
                    attempts=0,
                )
                self._refresh_saved_diagnostic_snapshot(
                    results=results,
                    notification_run=notification_run,
                )
                return

            # 推送通知
            if self.notifier.is_available():
                channels = self.notifier.get_available_channels()
                channels = self.notifier.get_channels_for_route(
                    "report", channels=channels
                )

                def _send_channel_safely(
                    channel_label: str,
                    send_func: Callable[[], bool],
                ) -> tuple[bool, Optional[Exception]]:
                    try:
                        return bool(send_func()), None
                    except Exception as e:
                        logger.exception(
                            "通知渠道 %s 推送异常，继续尝试其他渠道: %s",
                            channel_label,
                            e,
                        )
                        return False, e

                def _record_channel_result(
                    channel_label: str,
                    success: bool,
                    error_message: Optional[Exception] = None,
                    target_results: Optional[List[AnalysisResult]] = None,
                ) -> None:
                    notification_run = self._build_notification_run_snapshot(
                        channel=channel_label,
                        status="success" if success else "failed",
                        success=success,
                        error_message=error_message,
                    )
                    record_notification_run(
                        channel=channel_label,
                        status="success" if success else "failed",
                        success=success,
                        error_message=error_message,
                    )
                    self._refresh_saved_diagnostic_snapshot(
                        results=results if target_results is None else target_results,
                        notification_run=notification_run,
                    )

                send_context = self.notifier.send_to_context(report)
                if send_context:
                    _record_channel_result("__context__", True)

                should_broadcast_static = True
                should_broadcast_static_func = getattr(
                    self.notifier,
                    "should_broadcast_static_channels",
                    None,
                )
                if callable(should_broadcast_static_func):
                    should_broadcast_static = bool(should_broadcast_static_func())
                if not should_broadcast_static:
                    if not send_context:
                        _record_channel_result("__context__", False)
                    if send_context:
                        logger.info("决策仪表盘推送成功")
                    else:
                        logger.warning("决策仪表盘推送失败")
                    logger.info("交互式消息上下文回复模式：已跳过静态通知渠道")
                    return

                if channels and hasattr(self.notifier, "evaluate_noise_control"):
                    report_type_key = (
                        report_type.value
                        if isinstance(report_type, ReportType)
                        else str(report_type)
                    )
                    codes_key = ",".join(
                        sorted(
                            str(getattr(result, "code", "") or "") for result in results
                        )
                    )
                    noise_key = f"report:aggregate:{report_type_key}:{codes_key}"
                    noise_decision = self.notifier.evaluate_noise_control(
                        report,
                        route_type="report",
                        severity="info",
                        dedup_key=noise_key,
                        cooldown_key=noise_key,
                    )
                    if not noise_decision.should_send:
                        notification_run = self._build_notification_run_snapshot(
                            channel="report",
                            status="skipped",
                            success=False,
                            attempts=0,
                        )
                        record_notification_run(
                            channel="report",
                            status="skipped",
                            success=False,
                            attempts=0,
                        )
                        self._refresh_saved_diagnostic_snapshot(
                            results=results,
                            notification_run=notification_run,
                        )
                        logger.info(noise_decision.message)
                        return

                # Issue #455: Markdown 转图片（与 notification.send 逻辑一致）
                from src.md2img import markdown_to_image

                channels_needing_image = {
                    ch
                    for ch in channels
                    if ch.value in self.notifier._markdown_to_image_channels
                    and ch not in {NotificationChannel.NTFY, NotificationChannel.GOTIFY}
                }
                non_wechat_channels_needing_image = {
                    ch
                    for ch in channels_needing_image
                    if ch != NotificationChannel.WECHAT
                }

                def _get_md2img_hint() -> str:
                    try:
                        engine = getattr(get_config(), "md2img_engine", "wkhtmltoimage")
                    except Exception:
                        engine = "wkhtmltoimage"
                    return (
                        "npm i -g markdown-to-file"
                        if engine == "markdown-to-file"
                        else "wkhtmltopdf (apt install wkhtmltopdf / brew install wkhtmltopdf)"
                    )

                image_bytes = None
                if non_wechat_channels_needing_image:
                    image_bytes = markdown_to_image(
                        report, max_chars=self.notifier._markdown_to_image_max_chars
                    )
                    if image_bytes:
                        logger.info(
                            "Markdown 已转换为图片，将向 %s 发送图片",
                            [ch.value for ch in non_wechat_channels_needing_image],
                        )
                    else:
                        logger.warning(
                            "Markdown 转图片失败，将回退为文本发送。请检查 MARKDOWN_TO_IMAGE_CHANNELS 配置并安装 %s",
                            _get_md2img_hint(),
                        )

                # 企业微信：只发精简版（平台限制）
                wechat_success = False
                if NotificationChannel.WECHAT in channels:

                    def _send_wechat_report() -> bool:
                        if report_type == ReportType.BRIEF:
                            dashboard_content = self.notifier.generate_brief_report(
                                results
                            )
                        else:
                            dashboard_content = self.notifier.generate_wechat_dashboard(
                                results
                            )
                        logger.info(
                            f"企业微信仪表盘长度: {len(dashboard_content)} 字符"
                        )
                        logger.debug(f"企业微信推送内容:\n{dashboard_content}")
                        wechat_image_bytes = None
                        if NotificationChannel.WECHAT in channels_needing_image:
                            wechat_image_bytes = markdown_to_image(
                                dashboard_content,
                                max_chars=self.notifier._markdown_to_image_max_chars,
                            )
                            if wechat_image_bytes is None:
                                logger.warning(
                                    "企业微信 Markdown 转图片失败，将回退为文本发送。请检查 MARKDOWN_TO_IMAGE_CHANNELS 配置并安装 %s",
                                    _get_md2img_hint(),
                                )
                        use_image = self.notifier._should_use_image_for_channel(
                            NotificationChannel.WECHAT, wechat_image_bytes
                        )
                        if use_image and wechat_image_bytes:
                            return self.notifier._send_wechat_image(wechat_image_bytes)
                        return self.notifier.send_to_wechat(dashboard_content)

                    wechat_success, wechat_error = _send_channel_safely(
                        NotificationChannel.WECHAT.value,
                        _send_wechat_report,
                    )
                    _record_channel_result(
                        NotificationChannel.WECHAT.value,
                        wechat_success,
                        wechat_error,
                    )

                # 其他渠道：发完整报告（避免自定义 Webhook 被 wechat 截断逻辑污染）
                non_wechat_success = False
                stock_email_groups = (
                    getattr(self.config, "stock_email_groups", []) or []
                )
                for channel in channels:
                    if channel == NotificationChannel.WECHAT:
                        continue
                    if channel == NotificationChannel.FEISHU:
                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            lambda: self.notifier.send_to_feishu(report),
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.TELEGRAM:

                        def _send_telegram_report() -> bool:
                            use_image = self.notifier._should_use_image_for_channel(
                                channel, image_bytes
                            )
                            if use_image and image_bytes:
                                return self.notifier._send_telegram_photo(image_bytes)
                            return self.notifier.send_to_telegram(report)

                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            _send_telegram_report,
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.EMAIL:
                        if stock_email_groups:
                            code_to_emails: Dict[str, Optional[List[str]]] = {}
                            for r in results:
                                if r.code not in code_to_emails:
                                    canonical = normalize_stock_code(r.code)
                                    emails = []
                                    for stocks, emails_list in stock_email_groups:
                                        if canonical in stocks:
                                            emails.extend(emails_list)
                                    code_to_emails[r.code] = (
                                        list(dict.fromkeys(emails)) if emails else None
                                    )
                            emails_to_results: Dict[
                                Optional[Tuple[Any, ...]], List[Any]
                            ] = defaultdict(list)
                            for r in results:
                                recs = code_to_emails.get(r.code)
                                key = tuple(recs) if recs else None
                                emails_to_results[key].append(r)
                            for key, group_results in emails_to_results.items():
                                receivers = list(key) if key is not None else None

                                def _send_email_group(
                                    group_results=group_results,
                                    receivers=receivers,
                                ) -> bool:
                                    grp_report = self._generate_aggregate_report(
                                        group_results, report_type
                                    )
                                    grp_image_bytes = None
                                    if (
                                        channel.value
                                        in self.notifier._markdown_to_image_channels
                                    ):
                                        grp_image_bytes = markdown_to_image(
                                            grp_report,
                                            max_chars=self.notifier._markdown_to_image_max_chars,
                                        )
                                    use_image = (
                                        self.notifier._should_use_image_for_channel(
                                            channel, grp_image_bytes
                                        )
                                    )
                                    if use_image and grp_image_bytes:
                                        return (
                                            self.notifier._send_email_with_inline_image(
                                                grp_image_bytes, receivers=receivers
                                            )
                                        )
                                    return self.notifier.send_to_email(
                                        grp_report, receivers=receivers
                                    )

                                email_label = (
                                    f"{channel.value}:{','.join(receivers)}"
                                    if receivers
                                    else f"{channel.value}:default"
                                )
                                channel_success, channel_error = _send_channel_safely(
                                    email_label,
                                    _send_email_group,
                                )
                                non_wechat_success = (
                                    channel_success or non_wechat_success
                                )
                                _record_channel_result(
                                    email_label,
                                    channel_success,
                                    channel_error,
                                    target_results=group_results,
                                )
                        else:

                            def _send_email_report() -> bool:
                                use_image = self.notifier._should_use_image_for_channel(
                                    channel, image_bytes
                                )
                                if use_image and image_bytes:
                                    return self.notifier._send_email_with_inline_image(
                                        image_bytes
                                    )
                                return self.notifier.send_to_email(report)

                            channel_success, channel_error = _send_channel_safely(
                                channel.value,
                                _send_email_report,
                            )
                            non_wechat_success = channel_success or non_wechat_success
                            _record_channel_result(
                                channel.value,
                                channel_success,
                                channel_error,
                            )
                    elif channel == NotificationChannel.CUSTOM:

                        def _send_custom_report() -> bool:
                            use_image = self.notifier._should_use_image_for_channel(
                                channel, image_bytes
                            )
                            if use_image and image_bytes:
                                return self.notifier._send_custom_webhook_image(
                                    image_bytes, fallback_content=report
                                )
                            return self.notifier.send_to_custom(report)

                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            _send_custom_report,
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.PUSHPLUS:
                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            lambda: self.notifier.send_to_pushplus(report),
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.SERVERCHAN3:
                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            lambda: self.notifier.send_to_serverchan3(report),
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.DISCORD:
                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            lambda: self.notifier.send_to_discord(report),
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.PUSHOVER:
                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            lambda: self.notifier.send_to_pushover(report),
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.NTFY:
                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            lambda: self.notifier.send_to_ntfy(report),
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.GOTIFY:
                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            lambda: self.notifier.send_to_gotify(report),
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.ASTRBOT:
                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            lambda: self.notifier.send_to_astrbot(report),
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    elif channel == NotificationChannel.SLACK:

                        def _send_slack_report() -> bool:
                            use_image = self.notifier._should_use_image_for_channel(
                                channel, image_bytes
                            )
                            if (
                                use_image
                                and image_bytes
                                and self.notifier._slack_bot_token
                                and self.notifier._slack_channel_id
                            ):
                                return self.notifier._send_slack_image(
                                    image_bytes, fallback_content=report
                                )
                            return self.notifier.send_to_slack(report)

                        channel_success, channel_error = _send_channel_safely(
                            channel.value,
                            _send_slack_report,
                        )
                        non_wechat_success = channel_success or non_wechat_success
                        _record_channel_result(
                            channel.value,
                            channel_success,
                            channel_error,
                        )
                    else:
                        logger.warning(f"未知通知渠道: {channel}")

                has_targeted_channels = bool(channels)
                success = wechat_success or non_wechat_success or send_context
                if (
                    (wechat_success or non_wechat_success)
                    and noise_decision is not None
                    and hasattr(self.notifier, "record_noise_control")
                ):
                    self.notifier.record_noise_control(noise_decision)
                    noise_finalized = True
                elif noise_decision is not None and hasattr(
                    self.notifier, "release_noise_control"
                ):
                    self.notifier.release_noise_control(noise_decision)
                    noise_finalized = True
                if success:
                    logger.info("决策仪表盘推送成功")
                else:
                    logger.warning("决策仪表盘推送失败")
                if not has_targeted_channels and not send_context:
                    channel_label = (
                        ",".join(channel.value for channel in channels) or "report"
                    )
                    notification_run = self._build_notification_run_snapshot(
                        channel=channel_label,
                        status="success" if success else "failed",
                        success=success,
                    )
                    record_notification_run(
                        channel=channel_label,
                        status="success" if success else "failed",
                        success=success,
                    )
                    self._refresh_saved_diagnostic_snapshot(
                        results=results,
                        notification_run=notification_run,
                    )
            else:
                notification_run = self._build_notification_run_snapshot(
                    channel="report",
                    status="not_configured",
                    success=False,
                    attempts=0,
                )
                record_notification_run(
                    channel="report",
                    status="not_configured",
                    success=False,
                    attempts=0,
                )
                self._refresh_saved_diagnostic_snapshot(
                    results=results,
                    notification_run=notification_run,
                )
                logger.info("通知渠道未配置，跳过推送")

        except Exception as e:
            notification_run = self._build_notification_run_snapshot(
                channel="report",
                status="failed",
                success=False,
                error_message=e,
            )
            record_notification_run(
                channel="report",
                status="failed",
                success=False,
                error_message=e,
            )
            self._refresh_saved_diagnostic_snapshot(
                results=results,
                notification_run=notification_run,
            )
            if (
                noise_decision is not None
                and not noise_finalized
                and hasattr(self.notifier, "release_noise_control")
            ):
                self.notifier.release_noise_control(noise_decision)
            import traceback

            logger.error(f"发送通知失败: {e}\n{traceback.format_exc()}")

    def _generate_aggregate_report(
        self,
        results: List[AnalysisResult],
        report_type: ReportType,
    ) -> str:
        """Generate aggregate report with backward-compatible notifier fallback."""
        generator: Any = getattr(self.notifier, "generate_aggregate_report", None)
        if callable(generator):
            output: Any = generator(results, report_type)
            return str(output)
        if report_type == ReportType.BRIEF and hasattr(
            self.notifier, "generate_brief_report"
        ):
            return self.notifier.generate_brief_report(results)
        return self.notifier.generate_dashboard_report(results)
