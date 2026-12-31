# -*- coding: utf-8 -*-
"""
===================================
A股自选股智能分析系统 - 主调度程序
===================================

职责：
1. 协调各模块完成股票分析流程
2. 实现低并发的线程池调度
3. 全局异常处理，确保单股失败不影响整体
4. 提供命令行入口

使用方式：
    python main.py              # 正常运行
    python main.py --debug      # 调试模式
    python main.py --dry-run    # 仅获取数据不分析

交易理念（已融入分析）：
- 严进策略：不追高，乖离率 > 5% 不买入
- 趋势交易：只做 MA5>MA10>MA20 多头排列
- 买点偏好：缩量回踩 MA5/MA10 支撑
"""

from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from dotenv import dotenv_values
from src.config import setup_env

_INITIAL_PROCESS_ENV = dict(os.environ)
setup_env()

# 代理配置 - 通过 USE_PROXY 环境变量控制，默认关闭
# GitHub Actions 环境自动跳过代理配置
if (
    os.getenv("GITHUB_ACTIONS") != "true"
    and os.getenv("USE_PROXY", "false").lower() == "true"
):
    # 本地开发环境，启用代理（可在 .env 中配置 PROXY_HOST 和 PROXY_PORT）
    proxy_host = os.getenv("PROXY_HOST", "127.0.0.1")
    proxy_port = os.getenv("PROXY_PORT", "10809")
    proxy_url = f"http://{proxy_host}:{proxy_port}"
    os.environ["http_proxy"] = proxy_url
    os.environ["https_proxy"] = proxy_url

if os.getenv("DSA_PACKAGED_ALPHASIFT_IMPORT_PROBE") == "1":
    import importlib
    import sys

    try:
        importlib.import_module("src.services.screening.service")
    except Exception as exc:
        print(
            f"ERROR: packaged built-in screening import failed: {exc}", file=sys.stderr
        )
        sys.exit(1)

    print("OK: packaged built-in screening import succeeded")
    sys.exit(0)

import argparse
import logging
import sys
import time
import uuid
from datetime import date, datetime, timezone, timedelta

from data_provider.base import canonical_stock_code
from src.webui_frontend import prepare_webui_frontend_assets
from src.config import get_config, Config
from src.logging_config import setup_logging
from src.services.run_diagnostics import sanitize_diagnostic_text
from src.utils.sanitize import sanitize_decision_signal_text


logger = logging.getLogger(__name__)
_RUNTIME_ENV_FILE_KEYS = set()
_PUBLIC_BIND_HOSTS = frozenset({"0.0.0.0", "::", "[::]", "*"})


def _get_active_env_path() -> Path:
    env_file = os.getenv("ENV_FILE")
    if env_file:
        return Path(env_file)
    return Path(__file__).resolve().parent / ".env"


def _is_public_bind_host(host: str) -> bool:
    return (host or "").strip().lower() in _PUBLIC_BIND_HOSTS


def _warn_if_public_webui_without_auth(host: str) -> None:
    if not _is_public_bind_host(host):
        return

    from src.auth import is_auth_enabled

    if is_auth_enabled():
        return
    logger.warning(
        "WEBUI_HOST=%s binds the Web UI to a public interface while "
        "ADMIN_AUTH_ENABLED=false. Keep this service behind a trusted network "
        "boundary or enable admin authentication before exposing it.",
        host,
    )


def _read_active_env_values() -> Optional[Dict[str, str]]:
    env_path = _get_active_env_path()
    if not env_path.exists():
        return {}

    try:
        values = dotenv_values(env_path)
    except Exception as exc:  # pragma: no cover - defensive branch
        logger.warning("读取配置文件 %s 失败，继续沿用当前环境变量: %s", env_path, exc)
        return None

    return {
        str(key): "" if value is None else str(value)
        for key, value in values.items()
        if key is not None
    }


_ACTIVE_ENV_FILE_VALUES = _read_active_env_values() or {}
_RUNTIME_ENV_FILE_KEYS = {
    key for key in _ACTIVE_ENV_FILE_VALUES if key not in _INITIAL_PROCESS_ENV
}

# setup_env() already ran at import time above.
_env_bootstrapped = True


def _bootstrap_environment() -> None:
    """Load .env and apply optional local proxy settings.

    Guarded to be idempotent so it can safely be called from lazy-import
    paths used by API / bot consumers.
    """
    global _env_bootstrapped
    if _env_bootstrapped:
        return

    from src.config import setup_env

    setup_env()

    if (
        os.getenv("GITHUB_ACTIONS") != "true"
        and os.getenv("USE_PROXY", "false").lower() == "true"
    ):
        proxy_host = os.getenv("PROXY_HOST", "127.0.0.1")
        proxy_port = os.getenv("PROXY_PORT", "10809")
        proxy_url = f"http://{proxy_host}:{proxy_port}"
        os.environ["http_proxy"] = proxy_url
        os.environ["https_proxy"] = proxy_url

    _env_bootstrapped = True


def _setup_bootstrap_logging(debug: bool = False) -> None:
    """Initialize stderr-only logging before config is loaded.

    File handlers are deferred until ``config.log_dir`` is known (via the
    subsequent ``setup_logging()`` call) so that healthy runs never create
    log files in a hard-coded directory.
    """
    level = logging.DEBUG if debug else logging.INFO
    root = logging.getLogger()
    root.setLevel(level)
    if not any(
        isinstance(h, logging.StreamHandler)
        and getattr(h, "stream", None) is sys.stderr
        for h in root.handlers
    ):
        handler = logging.StreamHandler(sys.stderr)
        handler.setLevel(level)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        root.addHandler(handler)


def _setup_runtime_logging(log_dir: str, debug: bool = False) -> bool:
    """Switch to configured logging, falling back to console on file I/O errors."""
    try:
        setup_logging(log_prefix="stock_analysis", debug=debug, log_dir=log_dir)
        return True
    except OSError as exc:
        logger.warning(
            "文件日志初始化失败，已降级为控制台日志输出；日志目录 %r 当前不可写或不可创建: %s。"
            "官方 Docker 镜像启动入口会自动修复默认挂载目录权限；若仍失败，"
            "请检查是否使用了 --user、只读挂载、rootless Docker 或 NFS 等限制写入的环境。",
            log_dir,
            exc,
        )
        return False


def _get_stock_analysis_pipeline():
    """Lazily import StockAnalysisPipeline for external consumers.

    Also ensures env/proxy bootstrap has run so that API / bot consumers
    that never call ``main()`` still get ``USE_PROXY`` applied.
    """
    _bootstrap_environment()
    from src.core.pipeline import StockAnalysisPipeline as _Pipeline

    return _Pipeline


class _LazyPipelineDescriptor:
    """Descriptor that resolves StockAnalysisPipeline on first attribute access."""

    _resolved = None

    def __set_name__(self, owner, name):
        self._name = name

    def __get__(self, obj, objtype=None):
        if self._resolved is None:
            self._resolved = _get_stock_analysis_pipeline()
        return self._resolved


class _ModuleExports:
    StockAnalysisPipeline = _LazyPipelineDescriptor()


_exports = _ModuleExports()


def __getattr__(name: str):
    if name == "StockAnalysisPipeline":
        return _exports.StockAnalysisPipeline
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _reload_env_file_values_preserving_overrides() -> None:
    """Refresh `.env`-managed env vars without clobbering process env overrides."""
    global _RUNTIME_ENV_FILE_KEYS

    latest_values = _read_active_env_values()
    if latest_values is None:
        return

    managed_keys = {key for key in latest_values if key not in _INITIAL_PROCESS_ENV}

    for key in _RUNTIME_ENV_FILE_KEYS - managed_keys:
        os.environ.pop(key, None)

    for key in managed_keys:
        os.environ[key] = latest_values[key]

    _RUNTIME_ENV_FILE_KEYS = managed_keys


def parse_arguments() -> argparse.Namespace:
    """解析命令行参数"""
    parser = argparse.ArgumentParser(
        description="A股自选股智能分析系统",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python main.py                    # 正常运行
  python main.py --debug            # 调试模式
  python main.py --dry-run          # 仅获取数据，不进行 AI 分析
  python main.py --stocks 600519,000001  # 指定分析特定股票
  python main.py --no-notify        # 不发送推送通知
  python main.py --check-notify     # 检查通知配置，不发送通知
  python main.py --single-notify    # 启用单股推送模式（每分析完一只立即推送）
  python main.py --schedule         # 启用定时任务模式
  python main.py --market-review    # 仅运行大盘复盘
        """,
    )

    parser.add_argument(
        "--debug", action="store_true", help="启用调试模式，输出详细日志"
    )

    parser.add_argument(
        "--dry-run", action="store_true", help="仅获取数据，不进行 AI 分析"
    )

    parser.add_argument(
        "--stocks", type=str, help="指定要分析的股票代码，逗号分隔（覆盖配置文件）"
    )

    parser.add_argument("--no-notify", action="store_true", help="不发送推送通知")

    parser.add_argument(
        "--check-notify", action="store_true", help="只读检查通知渠道配置，不发送通知"
    )

    parser.add_argument(
        "--single-notify",
        action="store_true",
        help="启用单股推送模式：每分析完一只股票立即推送，而不是汇总推送",
    )

    parser.add_argument(
        "--workers", type=int, default=None, help="并发线程数（默认使用配置值）"
    )

    parser.add_argument(
        "--schedule", action="store_true", help="启用定时任务模式，每日定时执行"
    )

    parser.add_argument(
        "--no-run-immediately", action="store_true", help="定时任务启动时不立即执行一次"
    )

    parser.add_argument(
        "--market-review", action="store_true", help="仅运行大盘复盘分析"
    )

    parser.add_argument(
        "--no-market-review", action="store_true", help="跳过大盘复盘分析"
    )

    parser.add_argument(
        "--force-run",
        action="store_true",
        help="跳过交易日检查，强制执行全量分析（Issue #373）",
    )

    parser.add_argument("--webui", action="store_true", help="启动 Web 管理界面")

    parser.add_argument(
        "--webui-only", action="store_true", help="仅启动 Web 服务，不执行自动分析"
    )

    parser.add_argument(
        "--serve", action="store_true", help="启动 FastAPI 后端服务（同时执行分析任务）"
    )

    parser.add_argument(
        "--serve-only",
        action="store_true",
        help="仅启动 FastAPI 后端服务，不自动执行分析",
    )

    parser.add_argument(
        "--port", type=int, default=8000, help="FastAPI 服务端口（默认 8000）"
    )

    parser.add_argument(
        "--host",
        type=str,
        default="0.0.0.0",
        help="FastAPI 服务监听地址（默认 0.0.0.0）",
    )

    parser.add_argument(
        "--no-context-snapshot", action="store_true", help="不保存分析上下文快照"
    )

    # === Backtest ===
    parser.add_argument(
        "--backtest", action="store_true", help="运行回测（对历史分析结果进行评估）"
    )

    parser.add_argument(
        "--backtest-code", type=str, default=None, help="仅回测指定股票代码"
    )

    parser.add_argument(
        "--backtest-days",
        type=int,
        default=None,
        help="回测评估窗口（交易日数，默认使用配置）",
    )

    parser.add_argument(
        "--backtest-force",
        action="store_true",
        help="强制回测（即使已有回测结果也重新计算）",
    )

    # === 桌面端数据库守护（Issue #179）===
    parser.add_argument(
        "--desktop-db-identity-check",
        type=str,
        default=None,
        help="桌面端启动前校验 SQLite 业务库身份（库路径），校验后立即退出",
    )
    parser.add_argument(
        "--desktop-db-identity-report",
        type=str,
        default=None,
        help="身份校验/逻辑快照结果 JSON 输出路径",
    )
    parser.add_argument(
        "--desktop-db-snapshot",
        type=str,
        default=None,
        help="桌面端把源库（含已提交 WAL）合并为单文件逻辑快照（源库路径），完成后退出",
    )
    parser.add_argument(
        "--desktop-db-snapshot-output",
        type=str,
        default=None,
        help="逻辑快照输出库路径（配合 --desktop-db-snapshot，先写临时名再原子落位）",
    )

    return parser.parse_args()


def _compute_trading_day_filter(
    config: Config,
    args: argparse.Namespace,
    stock_codes: List[str],
) -> Tuple[List[str], Optional[str], bool]:
    """
    Compute filtered stock list and effective market review region (Issue #373).

    Returns:
        (filtered_codes, effective_region, should_skip_all)
        - effective_region None = use config default (check disabled)
        - effective_region '' = all relevant markets closed, skip market review
        - should_skip_all: skip entire run when no stocks and no market review to run
    """
    force_run = getattr(args, "force_run", False)
    if force_run or not getattr(config, "trading_day_check_enabled", True):
        return (stock_codes, None, False)

    from src.core.trading_calendar import (
        get_market_for_stock,
        get_open_markets_today,
        compute_effective_region,
    )

    open_markets = get_open_markets_today()
    filtered_codes = []
    for code in stock_codes:
        mkt = get_market_for_stock(code)
        if mkt in open_markets or mkt is None:
            filtered_codes.append(code)

    if config.market_review_enabled and not getattr(args, "no_market_review", False):
        effective_region = compute_effective_region(
            getattr(config, "market_review_region", "cn") or "cn", open_markets
        )
    else:
        effective_region = None

    should_skip_all = (not filtered_codes) and (effective_region or "") == ""
    return (filtered_codes, effective_region, should_skip_all)


def _run_market_review_with_shared_lock(
    config: Config,
    run_market_review_func: Callable[..., Any],
    **kwargs: Any,
) -> Any:
    from src.core.market_review_lock import (
        release_market_review_lock,
        try_acquire_market_review_lock,
    )

    lock_token = try_acquire_market_review_lock(config)
    if lock_token is None:
        logger.warning("大盘复盘正在执行中，跳过本次大盘复盘")
        return None

    try:
        params = dict(kwargs)
        params.setdefault("config", config)
        return run_market_review_func(**params)
    finally:
        release_market_review_lock(lock_token)


def _is_multi_market_region(region: str) -> bool:
    normalized = str(region or "").strip().lower()
    if not normalized:
        return False
    if normalized == "both":
        return True
    parts = {item.strip() for item in normalized.split(",") if item.strip()}
    return len(parts) > 1


def _refresh_stock_index_cache_for_analysis(config: Config) -> None:
    """Best-effort stock-index refresh for CLI/scheduled analysis paths."""
    try:
        from src.services.stock_index_remote_service import (
            refresh_remote_stock_index_cache,
            settings_from_config,
        )

        result = refresh_remote_stock_index_cache(settings_from_config(config))
        if result.refreshed:
            logger.info("[stock-index] 分析前已刷新股票索引缓存: %s", result.cache_path)
        elif result.error:
            logger.debug(
                "[stock-index] 分析前刷新未完成，继续使用本地索引: %s", result.error
            )
    except Exception as exc:  # noqa: BLE001 - stock index freshness must not block analysis.
        logger.warning("[stock-index] 分析前刷新股票索引失败，继续执行分析: %s", exc)


def _prime_daily_market_context(
    config: Config,
    pipeline: Any,
    *,
    region: str,
    no_market_review: bool,
    allow_generate: bool,
    force_refresh: bool = False,
    target_date: Optional[date] = None,
    return_full_report: bool = False,
    require_current_query_match: bool = False,
) -> Union[str, Tuple[str, str]]:
    """Load/reuse the run's market context, avoiding unbounded background generation."""
    if no_market_review or not region:
        return ("", "") if return_full_report else ""

    from src.services.daily_market_context import DailyMarketContextService

    if not _is_multi_market_region(region):
        service = getattr(pipeline, "_daily_market_context_service", None)
        if service is None:
            service = DailyMarketContextService(db_manager=pipeline.db)
            pipeline._daily_market_context_service = service
    else:
        service = DailyMarketContextService(db_manager=pipeline.db)

    get_context_kwargs = {
        "region": region,
        "config": config,
        "notifier": pipeline.notifier,
        "analyzer": pipeline.analyzer,
        "search_service": pipeline.search_service,
        "force_refresh": force_refresh,
        "allow_generate": allow_generate,
        "persist_market_review_history": False,
        "target_date": target_date,
        "require_query_id_match": require_current_query_match,
    }
    current_query_id = getattr(pipeline, "query_id", None)
    if isinstance(current_query_id, str) and current_query_id.strip():
        get_context_kwargs["current_query_id"] = current_query_id

    context = service.get_context(**get_context_kwargs)
    if context is None:
        return ("", "") if return_full_report else ""

    # Runtime context generation is preload-only and must not replace the full
    # market review run, except the query-scoped fallback after that run fails.
    if context.source != "analysis_history" and not (
        require_current_query_match and context.source == "market_review_runtime"
    ):
        return ("", "") if return_full_report else ""

    summary = str(getattr(context, "summary", ""))
    full_report = str(getattr(context, "full_report", "") or "")
    if return_full_report:
        return summary, full_report
    return summary


def _can_reuse_market_context_for_review(summary: str, region: str) -> bool:
    if not summary:
        return False
    normalized = str(region or "").strip().lower()
    if normalized == "both":
        return False
    parts = {item.strip() for item in normalized.split(",") if item.strip()}
    return len(parts) <= 1


def _resolve_daily_market_context_target_date(
    region: str,
    current_time: datetime,
) -> date:
    normalized_region = str(region or "cn").strip().lower()
    market = normalized_region if normalized_region in {"cn", "hk", "us"} else "cn"

    from src.core.trading_calendar import get_effective_trading_date

    return get_effective_trading_date(market, current_time=current_time)


def _market_review_report_text(review_result: Any) -> str:
    if review_result is None:
        return ""
    report = getattr(review_result, "report", None)
    if isinstance(report, str):
        return report
    return review_result if isinstance(review_result, str) else ""


def _save_reused_market_review_report(
    notifier: Any,
    market_report: str,
    *,
    config: Config,
    trigger_source: str,
    region: str,
) -> None:
    body = str(market_report or "").strip()
    if not body:
        return
    title = (
        "# 🎯 Market Review"
        if str(getattr(config, "report_language", "zh")).strip().lower() == "en"
        else "# 🎯 大盘复盘"
    )
    if not any(
        body.startswith(item) for item in ("# 🎯 大盘复盘", "# 🎯 Market Review")
    ):
        body = f"{title}\n\n{body}"
    try:
        date_str = datetime.now().strftime("%Y%m%d")
        report_filename = f"market_review_{date_str}.md"
        filepath = notifier.save_report_to_file(body, report_filename)
        logger.info(
            "[MarketReview] component=market_review action=save_reused_report "
            "trigger_source=%s region=%s path=%s",
            trigger_source,
            region,
            filepath,
        )
    except Exception as exc:
        logger.warning("复用大盘上下文保存大盘复盘报告失败: %s", exc)


def run_full_analysis(
    config: Config, args: argparse.Namespace, stock_codes: Optional[List[str]] = None
) -> Optional[Tuple[str, List[Tuple[str, str]]]]:
    """
    执行完整的分析流程（个股 + 大盘复盘）

    这是定时任务调用的主函数。

    Returns:
        成功完成个股分析时返回 ``(本轮 query_id, [(股票代码, 该股票 history 记录
        的 query_id), ...])``；history 的 query_id 由 pipeline 按股生成，
        供调用方精确关联后续回填。整体跳过或执行失败时返回 None。
    """
    # Import pipeline modules outside the broad try/except so that import-time
    # failures propagate to the caller instead of being silently swallowed.
    from src.core.market_review import run_market_review
    from src.core.pipeline import StockAnalysisPipeline

    try:
        _refresh_stock_index_cache_for_analysis(config)

        # Issue #529: Hot-reload STOCK_LIST from .env on each scheduled run
        if stock_codes is None:
            config.refresh_stock_list()

        # Issue #373: Trading day filter (per-stock, per-market)
        effective_codes = stock_codes if stock_codes is not None else config.stock_list
        from src.core.market_policy import require_stock_market, MarketDisabledError
        admitted_codes = []
        for code in effective_codes:
            try:
                require_stock_market(code, config.enabled_markets)
                admitted_codes.append(code)
            except MarketDisabledError as exc:
                logger.warning("Skipping %s: %s", code, exc)
        effective_codes = admitted_codes
        filtered_codes, effective_region, should_skip = _compute_trading_day_filter(
            config, args, effective_codes
        )
        if should_skip:
            logger.info(
                "今日所有相关市场均为非交易日，跳过执行。可使用 --force-run 强制执行。"
            )
            return
        if set(filtered_codes) != set(effective_codes):
            skipped = set(effective_codes) - set(filtered_codes)
            logger.info("今日休市股票已跳过: %s", skipped)
        stock_codes = filtered_codes

        # 命令行参数 --single-notify 覆盖配置（#55）
        if getattr(args, "single_notify", False):
            config.single_stock_notify = True

        # Issue #190: 个股与大盘复盘合并推送
        merge_notification = (
            getattr(config, "merge_email_notification", False)
            and config.market_review_enabled
            and not getattr(args, "no_market_review", False)
            and not config.single_stock_notify
        )

        # 创建调度器
        save_context_snapshot = None
        if getattr(args, "no_context_snapshot", False):
            save_context_snapshot = False
        query_id = uuid.uuid4().hex
        market_review_region = (
            effective_region
            if effective_region is not None
            else (getattr(config, "market_review_region", "cn") or "cn")
        )
        should_run_market_review = (
            config.market_review_enabled
            and not args.no_market_review
            and (market_review_region or "") != ""
        )
        should_use_daily_market_context = should_run_market_review and getattr(
            config, "daily_market_context_enabled", True
        )
        analysis_reference_time = datetime.now(timezone.utc)
        daily_market_context_target_date = None
        if should_use_daily_market_context:
            daily_market_context_target_date = (
                _resolve_daily_market_context_target_date(
                    market_review_region,
                    analysis_reference_time,
                )
            )
        market_report = ""
        market_context_summary = ""
        market_context_full_report = ""
        market_context_generated_during_stock = False
        pipeline = StockAnalysisPipeline(
            config=config,
            max_workers=args.workers,
            query_id=query_id,
            query_source="cli",
            scheduled_run=bool(getattr(args, "scheduled_run", False)),
            save_context_snapshot=save_context_snapshot,
            daily_market_context_enabled=should_use_daily_market_context,
            daily_market_context_allow_generate=should_use_daily_market_context,
            # §13.7：罗盘快照仅 cron/批量（run_full_analysis）路径落盘
            compass_snapshot_write=True,
        )
        if should_use_daily_market_context:
            # Prompt-side context can reuse historical summaries, while full-merge
            # content must avoid silently reusing unrelated historical reports.
            _prime_daily_market_context(
                config,
                pipeline=pipeline,
                region=market_review_region,
                no_market_review=args.no_market_review,
                allow_generate=False,
                target_date=daily_market_context_target_date,
                return_full_report=False,
            )
            (
                market_context_summary,
                market_context_full_report,
            ) = _prime_daily_market_context(  # type: ignore[str-unpack]
                config,
                pipeline=pipeline,
                region=market_review_region,
                no_market_review=args.no_market_review,
                allow_generate=False,
                target_date=daily_market_context_target_date,
                return_full_report=True,
                require_current_query_match=True,
            )

        # 1. 运行个股分析
        results = pipeline.run(
            stock_codes=stock_codes,
            dry_run=args.dry_run,
            send_notification=not args.no_notify,
            merge_notification=merge_notification,
            current_time=analysis_reference_time,
        )
        # 每只股票实际落库 history 时使用的 query_id（pipeline 按股生成），
        # 供调用方按 (query_id, code) 精确关联后续回填（如 Serenity 报告回填）
        analyzed_history_refs = [
            (r.code, r.query_id)
            for r in results
            if getattr(r, "code", None) and getattr(r, "query_id", None)
        ]

        if should_use_daily_market_context and not market_context_summary:
            (
                market_context_summary,
                market_context_full_report,
            ) = _prime_daily_market_context(  # type: ignore[str-unpack]
                config,
                pipeline=pipeline,
                region=market_review_region,
                no_market_review=args.no_market_review,
                allow_generate=False,
                target_date=daily_market_context_target_date,
                return_full_report=True,
                require_current_query_match=True,
            )
            market_context_generated_during_stock = bool(market_context_summary)

        # Issue #128: 分析间隔 - 在个股分析和大盘分析之间添加延迟
        analysis_delay = getattr(config, "analysis_delay", 0)

        # 2. 运行大盘复盘（如果启用且不是仅个股模式）
        if should_run_market_review:
            schedule_mode = bool(
                getattr(args, "schedule", False)
                or getattr(config, "schedule_enabled", False)
            )
            review_trigger_source = "schedule" if schedule_mode else "cli"
            can_reuse_market_context = (
                _can_reuse_market_context_for_review(
                    market_context_summary,
                    market_review_region,
                )
                if should_use_daily_market_context
                else False
            )

            can_skip_market_review = (
                (merge_notification or market_context_generated_during_stock)
                and can_reuse_market_context
                and bool(market_context_full_report or market_context_summary)
            )
            if can_skip_market_review:
                market_report = market_context_full_report or market_context_summary
                logger.info("复盘上下文可复用，跳过重复大盘复盘并复用上下文内容。")
                _save_reused_market_review_report(
                    pipeline.notifier,
                    market_report,
                    config=config,
                    trigger_source=review_trigger_source,
                    region=market_review_region,
                )
                if (
                    market_context_generated_during_stock
                    and not merge_notification
                    and not args.no_notify
                    and pipeline.notifier.is_available()
                ):
                    if pipeline.notifier.send(
                        f"# 📈 大盘复盘\n\n{market_report}",
                        email_send_to_all=True,
                        route_type="report",
                    ):
                        logger.info("复用本轮大盘上下文推送大盘复盘成功")
                    else:
                        logger.warning("复用本轮大盘上下文推送大盘复盘失败")

            review_result = None
            if not can_skip_market_review:
                if analysis_delay > 0:
                    logger.info(
                        f"等待 {analysis_delay} 秒后执行大盘复盘（避免API限流）..."
                    )
                    time.sleep(analysis_delay)

                review_result = _run_market_review_with_shared_lock(
                    config,
                    run_market_review,
                    notifier=pipeline.notifier,
                    analyzer=pipeline.analyzer,
                    search_service=pipeline.search_service,
                    send_notification=not args.no_notify,
                    merge_notification=merge_notification,
                    override_region=market_review_region,
                    query_id=query_id,
                    trigger_source=review_trigger_source,
                )
                # 如果复盘仍未执行成功，再做一次复用历史/缓存读取（防止与并发运行竞态）。
                if not review_result and should_use_daily_market_context:
                    (
                        market_context_summary,
                        market_context_full_report,
                    ) = _prime_daily_market_context(  # type: ignore[str-unpack]
                        config,
                        pipeline=pipeline,
                        region=market_review_region,
                        no_market_review=args.no_market_review,
                        allow_generate=False,
                        target_date=daily_market_context_target_date,
                        return_full_report=True,
                        require_current_query_match=True,
                    )
                    can_reuse_market_context = _can_reuse_market_context_for_review(
                        market_context_summary,
                        market_review_region,
                    )
                elif not review_result:
                    can_reuse_market_context = False

            # 如果有结果，赋值给 market_report 用于后续飞书文档生成
            if review_result:
                market_report = _market_review_report_text(review_result)
            elif can_reuse_market_context:
                market_report = market_context_full_report or market_context_summary

        # Issue #190: 合并推送（个股+大盘复盘）
        if merge_notification and (results or market_report) and not args.no_notify:
            parts = []
            if market_report:
                parts.append(f"# 📈 大盘复盘\n\n{market_report}")
            if results:
                dashboard_content = pipeline.notifier.generate_aggregate_report(
                    results,
                    getattr(config, "report_type", "simple"),
                )
                parts.append(f"# 🚀 个股决策仪表盘\n\n{dashboard_content}")
            if parts:
                combined_content = "\n\n---\n\n".join(parts)
                if pipeline.notifier.is_available():
                    if pipeline.notifier.send(
                        combined_content, email_send_to_all=True, route_type="report"
                    ):
                        logger.info("已合并推送（个股+大盘复盘）")
                    else:
                        logger.warning("合并推送失败")

        # 输出摘要
        if results:
            logger.info("\n===== 分析结果摘要 =====")
            for r in sorted(results, key=lambda x: x.sentiment_score, reverse=True):
                emoji = r.get_emoji()
                logger.info(
                    f"{emoji} {r.name}({r.code}): {r.operation_advice} | "
                    f"评分 {r.sentiment_score} | {r.trend_prediction}"
                )

        logger.info("\n任务执行完成")

        # === 新增：生成飞书云文档 ===
        try:
            from src.feishu_doc import FeishuDocManager

            feishu_doc = FeishuDocManager()
            if feishu_doc.is_configured() and (results or market_report):
                logger.info("正在创建飞书云文档...")

                # 1. 准备标题 "01-01 13:01大盘复盘"
                tz_cn = timezone(timedelta(hours=8))
                now = datetime.now(tz_cn)
                doc_title = f"{now.strftime('%Y-%m-%d %H:%M')} 大盘复盘"

                # 2. 准备内容 (拼接个股分析和大盘复盘)
                full_content = ""

                # 添加大盘复盘内容（如果有）
                if market_report:
                    full_content += f"# 📈 大盘复盘\n\n{market_report}\n\n---\n\n"

                # 添加个股决策仪表盘（使用 NotificationService 生成，按 report_type 分支）
                if results:
                    dashboard_content = pipeline.notifier.generate_aggregate_report(
                        results,
                        getattr(config, "report_type", "simple"),
                    )
                    full_content += f"# 🚀 个股决策仪表盘\n\n{dashboard_content}"

                # 3. 创建文档
                doc_url = feishu_doc.create_daily_doc(doc_title, full_content)
                if doc_url:
                    logger.info(f"飞书云文档创建成功: {doc_url}")
                    # 可选：将文档链接也推送到群里
                    if not args.no_notify:
                        pipeline.notifier.send(
                            f"[{now.strftime('%Y-%m-%d %H:%M')}] 复盘文档创建成功: {doc_url}",
                            route_type="report",
                        )

        except Exception as e:
            logger.error(f"飞书文档生成失败: {e}")

        # === Auto backtest ===
        try:
            if getattr(config, "backtest_enabled", False):
                from src.services.backtest_service import BacktestService

                logger.info("开始自动回测...")
                service = BacktestService()
                stats = service.run_backtest(
                    force=False,
                    eval_window_days=getattr(config, "backtest_eval_window_days", 10),
                    min_age_days=getattr(config, "backtest_min_age_days", 14),
                    limit=200,
                )
                logger.info(
                    f"自动回测完成: processed={stats.get('processed')} saved={stats.get('saved')} "
                    f"completed={stats.get('completed')} insufficient={stats.get('insufficient')} errors={stats.get('errors')}"
                )
        except Exception as e:
            logger.warning(f"自动回测失败（已忽略）: {e}")

        return query_id, analyzed_history_refs

    except Exception as e:
        logger.exception(f"分析流程执行失败: {e}")
        return None


def start_api_server(host: str, port: int, config: Config) -> None:
    """
    在后台线程启动 FastAPI 服务

    Args:
        host: 监听地址
        port: 监听端口
        config: 配置对象
    """
    import socket
    import threading
    import uvicorn

    probe = socket.socket(
        socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM
    )
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind((host, port))
    except OSError as exc:
        raise RuntimeError(f"FastAPI port is not available: {host}:{port}") from exc
    finally:
        probe.close()

    def run_server():
        level_name = (config.log_level or "INFO").lower()
        uvicorn.run(
            "api.app:app",
            host=host,
            port=port,
            log_level=level_name,
            log_config=None,
        )

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    logger.info(f"FastAPI 服务已启动: http://{host}:{port}")


def _is_truthy_env(var_name: str, default: str = "true") -> bool:
    """Parse common truthy / falsy environment values."""
    value = os.getenv(var_name, default).strip().lower()
    return value not in {"0", "false", "no", "off"}


def start_bot_stream_clients(config: Config) -> None:
    """Start bot stream clients when enabled in config."""
    # 启动钉钉 Stream 客户端
    if config.dingtalk_stream_enabled:
        try:
            from bot.platforms import (
                start_dingtalk_stream_background,
                DINGTALK_STREAM_AVAILABLE,
            )

            if DINGTALK_STREAM_AVAILABLE:
                if start_dingtalk_stream_background():
                    logger.info("[Main] Dingtalk Stream client started in background.")
                else:
                    logger.warning("[Main] Dingtalk Stream client failed to start.")
            else:
                logger.warning("[Main] Dingtalk Stream enabled but SDK is missing.")
                logger.warning("[Main] Run: pip install dingtalk-stream")
        except Exception as exc:
            logger.error(f"[Main] Failed to start Dingtalk Stream client: {exc}")

    # 启动飞书 Stream 客户端
    if getattr(config, "feishu_stream_enabled", False):
        try:
            from bot.platforms import (
                start_feishu_stream_background,
                FEISHU_SDK_AVAILABLE,
            )

            if FEISHU_SDK_AVAILABLE:
                if start_feishu_stream_background():
                    logger.info("[Main] Feishu Stream client started in background.")
                else:
                    logger.warning("[Main] Feishu Stream client failed to start.")
            else:
                logger.warning("[Main] Feishu Stream enabled but SDK is missing.")
                logger.warning("[Main] Run: pip install lark-oapi")
        except Exception as exc:
            logger.error(f"[Main] Failed to start Feishu Stream client: {exc}")


def _resolve_scheduled_stock_codes(
    stock_codes: Optional[List[str]],
) -> Optional[List[str]]:
    """Scheduled runs should always read the latest persisted watchlist."""
    if stock_codes is not None:
        logger.warning(
            "定时模式下检测到 --stocks 参数；计划执行将忽略启动时股票快照，并在每次运行前重新读取最新的 STOCK_LIST。"
        )
    return None


def _reload_runtime_config() -> Config:
    """Reload config from the latest persisted `.env` values for scheduled runs."""
    _reload_env_file_values_preserving_overrides()
    return Config.reload_for_scheduler()


def _build_schedule_time_provider(default_schedule_time: str):
    """Read the latest schedule time directly from the active config file.

    Fallback order:
    1. Process-level env override (set before launch) → honour it.
    2. Persisted config file value (written by WebUI) → use it.
    3. Documented system default ``"18:00"`` → always fall back here so
       that clearing SCHEDULE_TIME in WebUI correctly resets the schedule.
    """
    from src.core.config_manager import ConfigManager

    _SYSTEM_DEFAULT_SCHEDULE_TIME = "18:00"
    manager = ConfigManager()

    def _provider() -> str:
        if "SCHEDULE_TIME" in _INITIAL_PROCESS_ENV:
            return os.getenv("SCHEDULE_TIME", default_schedule_time)

        config_map = manager.read_config_map()
        schedule_time = (config_map.get("SCHEDULE_TIME", "") or "").strip()
        if schedule_time:
            return schedule_time
        return _SYSTEM_DEFAULT_SCHEDULE_TIME

    return _provider


def main() -> int:
    """
    主入口函数

    Returns:
        退出码（0 表示成功）
    """
    # 解析命令行参数
    args = parse_arguments()

    # 桌面端启动前数据库身份校验/逻辑快照（Issue #179）：独立子命令，
    # 不加载业务配置、不初始化业务日志，校验后立即退出。
    if args.desktop_db_snapshot:
        from src.services.desktop_db_guard import run_desktop_db_snapshot_cli

        return run_desktop_db_snapshot_cli(
            source_path=args.desktop_db_snapshot,
            output_path=args.desktop_db_snapshot_output or "",
            report_path=args.desktop_db_identity_report,
        )

    if args.desktop_db_identity_check:
        from src.services.desktop_db_guard import run_desktop_db_identity_check_cli

        return run_desktop_db_identity_check_cli(
            db_path=args.desktop_db_identity_check,
            report_path=args.desktop_db_identity_report,
        )

    # 在配置加载前先初始化 bootstrap 日志，确保早期失败也能落盘
    try:
        _setup_bootstrap_logging(debug=args.debug)
    except Exception as exc:
        logging.basicConfig(
            level=logging.DEBUG if getattr(args, "debug", False) else logging.INFO,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            stream=sys.stderr,
        )
        logger.warning("Bootstrap 日志初始化失败，已回退到 stderr: %s", exc)

    # 加载配置（在 bootstrap logging 之后执行，确保异常有日志）
    try:
        config = get_config()
    except Exception as exc:
        logger.exception("加载配置失败: %s", exc)
        return 1

    # 配置日志（输出到控制台和文件）
    try:
        _setup_runtime_logging(config.log_dir, debug=args.debug)
    except Exception as exc:
        logger.exception("切换到配置日志目录失败: %s", exc)
        return 1

    logger.info("=" * 60)
    logger.info("A股自选股智能分析系统 启动")
    logger.info(f"运行时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("=" * 60)

    # 验证配置
    warnings = config.validate()
    for warning in warnings:
        logger.warning(warning)

    if getattr(args, "check_notify", False):
        from src.services.notification_diagnostics import (
            format_notification_diagnostics,
            run_notification_diagnostics,
        )

        result = run_notification_diagnostics(config)
        print(format_notification_diagnostics(result))
        return 0 if result.ok else 1

    # 解析股票列表（统一为大写 Issue #355）
    stock_codes = None
    if args.stocks:
        stock_codes = [
            canonical_stock_code(c) for c in args.stocks.split(",") if (c or "").strip()
        ]
        from src.core.market_policy import require_stock_market, MarketDisabledError
        try:
            for code in stock_codes:
                require_stock_market(code, config.enabled_markets)
        except MarketDisabledError as exc:
            logger.error("%s", exc)
            return 1
        logger.info(f"使用命令行指定的股票列表: {stock_codes}")

    # === 处理 --webui / --webui-only 参数，映射到 --serve / --serve-only ===
    if args.webui:
        args.serve = True
    if args.webui_only:
        args.serve_only = True

    # 兼容旧版 WEBUI_ENABLED 环境变量
    if config.webui_enabled and not (args.serve or args.serve_only):
        args.serve = True

    # === 启动 Web 服务 (如果启用) ===
    start_serve = (args.serve or args.serve_only) and os.getenv(
        "GITHUB_ACTIONS"
    ) != "true"

    if (
        start_serve and not args.serve_only
        and (args.schedule or config.schedule_enabled)
        and (os.getenv("SCHEDULER_LITELLM_CONFIG", "").strip()
             or (config.deep_research_engine == "dual_track"
                 and os.getenv("DEEP_RESEARCH_LITELLM_CONFIG", "").strip()))
    ):
        logger.error(
            "SCHEDULER_LITELLM_CONFIG or DEEP_RESEARCH_LITELLM_CONFIG requires separate API and Scheduler processes; "
            "use --serve-only and --schedule in separate processes"
        )
        return 1

    # 兼容旧版 WEBUI_HOST/WEBUI_PORT：如果用户未通过 --host/--port 指定，则使用旧变量
    if start_serve:
        if args.host == "0.0.0.0" and os.getenv("WEBUI_HOST"):
            args.host = os.getenv("WEBUI_HOST")
        if args.port == 8000 and os.getenv("WEBUI_PORT"):
            args.port = int(os.getenv("WEBUI_PORT") or "8000")
        _warn_if_public_webui_without_auth(args.host)

    bot_clients_started = False
    if start_serve:
        if not prepare_webui_frontend_assets():
            logger.warning(
                "前端静态资源未就绪，继续启动 FastAPI 服务（Web 页面可能不可用）"
            )
        try:
            start_api_server(host=args.host, port=args.port, config=config)
            bot_clients_started = True
        except Exception as e:
            logger.error(f"启动 FastAPI 服务失败: {e}")
            if args.serve_only:
                return 1
            start_serve = False

    if bot_clients_started:
        start_bot_stream_clients(config)

    # === 仅 Web 服务模式：不自动执行分析 ===
    if args.serve_only:
        logger.info("模式: 仅 Web 服务")
        logger.info(f"Web 服务运行中: http://{args.host}:{args.port}")
        logger.info("通过 /api/v1/analysis/analyze 接口触发分析")
        logger.info(f"API 文档: http://{args.host}:{args.port}/docs")
        logger.info("按 Ctrl+C 退出...")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("\n用户中断，程序退出")
        return 0

    try:
        # 模式0: 回测
        if getattr(args, "backtest", False):
            logger.info("模式: 回测")
            from src.services.backtest_service import BacktestService

            service = BacktestService()
            stats = service.run_backtest(
                code=getattr(args, "backtest_code", None),
                force=getattr(args, "backtest_force", False),
                eval_window_days=getattr(args, "backtest_days", None),
            )
            logger.info(
                f"回测完成: processed={stats.get('processed')} saved={stats.get('saved')} "
                f"completed={stats.get('completed')} insufficient={stats.get('insufficient')} errors={stats.get('errors')}"
            )
            return 0

        # 模式1: 仅大盘复盘
        if args.market_review:
            from src.core.market_review import run_market_review
            from src.core.market_review_runtime import build_market_review_runtime

            # Issue #373: Trading day check for market-review-only mode.
            # Do NOT use _compute_trading_day_filter here: that helper checks
            # config.market_review_enabled, which would wrongly block an
            # explicit --market-review invocation when the flag is disabled.
            effective_region = None
            if not getattr(args, "force_run", False) and getattr(
                config, "trading_day_check_enabled", True
            ):
                from src.core.trading_calendar import (
                    get_open_markets_today,
                    compute_effective_region as _compute_region,
                )

                open_markets = get_open_markets_today()
                effective_region = _compute_region(
                    getattr(config, "market_review_region", "cn") or "cn", open_markets
                )
                if effective_region == "":
                    logger.info(
                        "今日大盘复盘相关市场均为非交易日，跳过执行。可使用 --force-run 强制执行。"
                    )
                    return 0

            logger.info("模式: 仅大盘复盘")
            notifier, analyzer, search_service = build_market_review_runtime(config)

            _run_market_review_with_shared_lock(
                config,
                run_market_review,
                notifier=notifier,
                analyzer=analyzer,
                search_service=search_service,
                send_notification=not args.no_notify,
                override_region=effective_region,
                trigger_source="cli",
            )
            return 0

        # 模式2: 定时任务模式
        if args.schedule or config.schedule_enabled:
            # 启动入口决定任务身份，运行时配置重载不能把调度批次改成手动 CLI。
            args.scheduled_run = True
            config = _reload_runtime_config()
            logger.info("模式: 定时任务")
            logger.info("Scheduler LLM: model=%s, source=%s", config.litellm_model, config.llm_models_source)
            logger.info(f"每日执行时间: {config.schedule_time}")

            # Determine whether to run immediately:
            # Command line arg --no-run-immediately overrides config if present.
            # Otherwise use config (defaults to True).
            should_run_immediately = config.schedule_run_immediately
            if getattr(args, "no_run_immediately", False):
                should_run_immediately = False

            logger.info(f"启动时立即执行: {should_run_immediately}")

            from src.scheduler import run_with_schedule

            scheduled_stock_codes = _resolve_scheduled_stock_codes(stock_codes)
            schedule_time_provider = _build_schedule_time_provider(config.schedule_time)

            def scheduled_task():
                runtime_config = _reload_runtime_config()
                run_full_analysis(runtime_config, args, scheduled_stock_codes)

            background_tasks = []
            if getattr(config, "agent_event_monitor_enabled", False):
                from src.services.alert_worker import AlertWorker

                interval_minutes = max(
                    1, getattr(config, "agent_event_monitor_interval_minutes", 5)
                )
                alert_worker = AlertWorker(config_provider=_reload_runtime_config)

                def event_monitor_task():
                    stats = alert_worker.run_once()
                    triggered_count = stats.get("triggered", 0)
                    if triggered_count:
                        logger.info(
                            "[EventMonitor] 本轮触发 %d 条提醒", triggered_count
                        )

                background_tasks.append(
                    {
                        "task": event_monitor_task,
                        "interval_seconds": interval_minutes * 60,
                        "run_immediately": True,
                        "name": "agent_event_monitor",
                    }
                )

            # 多任务调度：检查是否配置了独立的自选股分析时间和大盘复盘时间
            watchlist_analysis_time = getattr(
                config, "watchlist_analysis_time", ""
            ).strip()
            market_review_time = getattr(config, "market_review_time", "").strip()

            daily_tasks = []
            if watchlist_analysis_time:

                def watchlist_analysis_task():
                    from src.core.scheduled_task_lock import (
                        acquire_task_lock,
                        release_task_lock,
                    )
                    from src.repositories.scheduled_task_log_repo import (
                        ScheduledTaskLogRepository,
                    )

                    runtime_config = _reload_runtime_config()
                    lock_token = acquire_task_lock(
                        runtime_config, "watchlist_analysis"
                    )
                    if lock_token is None:
                        logger.info(
                            "watchlist_analysis 已在运行中，跳过本次执行。"
                        )
                        return

                    task_repo = ScheduledTaskLogRepository()
                    scheduled_at = datetime.now()
                    task_repo.save(
                        task_name="watchlist_analysis",
                        scheduled_at=scheduled_at,
                        status="running",
                        started_at=scheduled_at,
                    )
                    try:
                        import copy
                        import threading

                        watchlist_args = copy.copy(args)
                        watchlist_args.no_market_review = True
                        analysis_run = run_full_analysis(
                            runtime_config, watchlist_args, scheduled_stock_codes
                        )

                        # [方案 C] 触发 Serenity 深度报告后台生成（fire-and-forget）
                        # 每个股票的 Serenity 报告独立线程生成，互不阻塞。
                        # trace_id 复用该股票 history 记录的 query_id（pipeline 按股生成），
                        # 回填按 (query_id, code) 精确关联。
                        def _spawn_serenity_for_stock(
                            stock_code: str, query_id: str
                        ) -> None:
                            """后台线程：为单只股票生成 Serenity 报告并回填 history 表。"""
                            try:
                                from src.data.stock_index_loader import (
                                    get_index_stock_name,
                                )
                                from src.services.supply_chain_report_service import (
                                    supply_chain_report_service,
                                )

                                stock_name = (
                                    get_index_stock_name(stock_code) or stock_code
                                )
                                result = supply_chain_report_service.generate_report_async(
                                    stock_code=stock_code,
                                    stock_name=stock_name,
                                    trace_id=query_id,
                                )
                                # 生成终态由报告服务的 report_terminal 结构化日志
                                # 统一记录；调用方只负责回填（成败由 helper 记录）。
                                if result.get("report_id") and result.get("status") == "success":
                                    _backfill_serenity_report_url(
                                        stock_code, query_id, result["report_id"], result.get("md_path", "")
                                    )
                            except Exception as exc:
                                logger.error(
                                    "[SerenityAsync] 线程异常: stock_code=%s query_id=%s error=%s",
                                    stock_code,
                                    query_id,
                                    sanitize_diagnostic_text(
                                        sanitize_decision_signal_text(
                                            f"{type(exc).__name__}: {exc}"
                                        )
                                    )
                                    or "",
                                )

                        def _backfill_serenity_report_url(
                            stock_code: str, query_id: str, report_id: str, md_path: str
                        ) -> None:
                            """在 history 表中回填 Serenity 报告的 report_url（按 query_id 精确关联）。

                            回填成败按数据库 update 的返回值记录日志；
                            未找到记录、update 未生效或异常各记跳过/失败。
                            """
                            try:
                                from src.storage import get_db

                                db = get_db()
                                records = db.search_analysis_history(
                                    stock_code=stock_code, query_id=query_id, limit=1
                                )
                                if not records:
                                    logger.warning(
                                        "[SerenityAsync] 回填跳过: 未找到 history 记录 stock_code=%s query_id=%s",
                                        stock_code,
                                        query_id,
                                    )
                                    return
                                record = records[0]
                                # supply_chain JSON 存在 history 表的 supply_chain 列（JSON 文本）
                                import json as _json

                                sc_json = record.supply_chain or "{}"
                                try:
                                    sc = _json.loads(sc_json)
                                except Exception:
                                    sc = {}
                                sc["report_status"] = "ready"
                                sc["report_url"] = md_path
                                sc["report_id"] = report_id
                                sc["report_generated_at"] = datetime.now().isoformat()
                                updated = db.update_analysis_history_supply_chain(
                                    history_id=record.id, supply_chain_json=_json.dumps(sc, ensure_ascii=False)
                                )
                                if updated:
                                    logger.info(
                                        "[SerenityAsync] component=serenity_async action=backfill "
                                        "status=backfilled stock_code=%s query_id=%s report_id=%s",
                                        stock_code,
                                        query_id,
                                        report_id,
                                    )
                                else:
                                    logger.warning(
                                        "[SerenityAsync] 回填失败: update 未生效 stock_code=%s query_id=%s report_id=%s",
                                        stock_code,
                                        query_id,
                                        report_id,
                                    )
                            except Exception as exc2:
                                logger.warning(
                                    "[SerenityAsync] 回填失败: stock_code=%s query_id=%s report_id=%s error=%s",
                                    stock_code,
                                    query_id,
                                    report_id,
                                    sanitize_diagnostic_text(
                                        sanitize_decision_signal_text(
                                            f"{type(exc2).__name__}: {exc2}"
                                        )
                                    )
                                    or "",
                                )

                        from src.scheduler import stop_requested

                        if analysis_run:
                            from src.storage import has_persisted_history_ref

                            _, analyzed_history_refs = analysis_run
                            if not stop_requested() and not has_persisted_history_ref(analyzed_history_refs):
                                raise RuntimeError("run_full_analysis 未产出可回读的股票报告")
                            spawned = 0
                            for code, history_query_id in analyzed_history_refs:
                                # issue #66：每次后台报告衍生前都检查停止意图；
                                # 停止后不再产生新的后台工作。
                                if stop_requested():
                                    logger.warning(
                                        "[SerenityAsync] 收到停止信号，剩余 %d 个后台报告不再派生",
                                        len(analyzed_history_refs) - spawned,
                                    )
                                    break
                                t = threading.Thread(
                                    target=_spawn_serenity_for_stock,
                                    args=(code, history_query_id),
                                    daemon=True,
                                )
                                t.start()
                                spawned += 1
                            if spawned:
                                logger.info(
                                    "[SerenityAsync] 已启动 %d 个后台线程（主任务不等待）",
                                    spawned,
                                )

                        if stop_requested():
                            # 真实终态：本轮被停止打断，不伪称全部成功。
                            task_repo.save(
                                task_name="watchlist_analysis",
                                scheduled_at=scheduled_at,
                                status="partial",
                                started_at=scheduled_at,
                                finished_at=datetime.now(),
                                detail={
                                    "stop_requested": True,
                                    "note": "收到调度停止信号：未开始的股票与重试不再执行；在途工作已按有界调用收尾",
                                },
                            )
                        elif analysis_run is None:
                            # 真实终态（reader 要求）：无停止信号但整体执行失败
                            # （run_full_analysis 返回 None）不得记为 success。
                            task_repo.save(
                                task_name="watchlist_analysis",
                                scheduled_at=scheduled_at,
                                status="failed",
                                started_at=scheduled_at,
                                finished_at=datetime.now(),
                                detail={
                                    "error": "run_full_analysis 未产出结果（详见运行日志）",
                                },
                            )
                        else:
                            task_repo.save(
                                task_name="watchlist_analysis",
                                scheduled_at=scheduled_at,
                                status="success",
                                started_at=scheduled_at,
                                finished_at=datetime.now(),
                            )
                    except Exception as exc:
                        logger.exception(
                            "watchlist_analysis 定时任务执行失败: %s", exc
                        )
                        task_repo.save(
                            task_name="watchlist_analysis",
                            scheduled_at=scheduled_at,
                            status="failed",
                            started_at=scheduled_at,
                            finished_at=datetime.now(),
                            detail={"error": str(exc)},
                        )
                    finally:
                        release_task_lock(lock_token)

                # 支持逗号分隔的多个时间点
                watchlist_times = [
                    t.strip()
                    for t in watchlist_analysis_time.split(",")
                    if t.strip()
                ]
                for idx, wt in enumerate(watchlist_times):
                    slot_name = f"watchlist_analysis_{wt.replace(':', '_')}"
                    daily_tasks.append(
                        {
                            "name": slot_name,
                            "task": watchlist_analysis_task,
                            "schedule_time": wt,
                            "run_immediately": should_run_immediately
                            if idx == 0
                            else False,
                        }
                    )
                logger.info(
                    "已注册自选股分析定时任务，执行时间: %s", watchlist_times
                )

            if market_review_time:

                def market_review_task():
                    from src.core.market_review import run_market_review
                    from src.core.market_review_runtime import (
                        build_market_review_runtime,
                    )
                    from src.core.scheduled_task_lock import (
                        acquire_task_lock,
                        release_task_lock,
                    )
                    from src.repositories.scheduled_task_log_repo import (
                        ScheduledTaskLogRepository,
                    )

                    runtime_config = _reload_runtime_config()
                    lock_token = acquire_task_lock(
                        runtime_config, "market_review"
                    )
                    if lock_token is None:
                        logger.info(
                            "market_review 已在运行中，跳过本次执行。"
                        )
                        return

                    task_repo = ScheduledTaskLogRepository()
                    scheduled_at = datetime.now()
                    task_repo.save(
                        task_name="market_review",
                        scheduled_at=scheduled_at,
                        status="running",
                        started_at=scheduled_at,
                    )
                    try:
                        notifier, analyzer, search_service = (
                            build_market_review_runtime(runtime_config)
                        )
                        review = _run_market_review_with_shared_lock(
                            runtime_config,
                            run_market_review,
                            notifier=notifier,
                            analyzer=analyzer,
                            search_service=search_service,
                            send_notification=not args.no_notify,
                            merge_notification=False,
                            trigger_source="schedule",
                        )
                        if not review:
                            raise RuntimeError("大盘复盘未返回可持久化报告")
                        task_repo.save(
                            task_name="market_review",
                            scheduled_at=scheduled_at,
                            status="success",
                            started_at=scheduled_at,
                            finished_at=datetime.now(),
                        )
                    except Exception as exc:
                        logger.exception(
                            "market_review 定时任务执行失败: %s", exc
                        )
                        task_repo.save(
                            task_name="market_review",
                            scheduled_at=scheduled_at,
                            status="failed",
                            started_at=scheduled_at,
                            finished_at=datetime.now(),
                            detail={"error": str(exc)},
                        )
                    finally:
                        release_task_lock(lock_token)

                daily_tasks.append(
                    {
                        "name": "market_review",
                        "task": market_review_task,
                        "schedule_time": market_review_time,
                        "run_immediately": should_run_immediately,
                    }
                )
                logger.info("已注册大盘复盘定时任务，执行时间: %s", market_review_time)

            heartbeat_path = (
                Path(
                    getattr(config, "database_path", "./data/stock_analysis.db")
                ).parent
                / "scheduler_heartbeat"
            )

            if daily_tasks:
                # 多任务调度模式
                run_with_schedule(
                    daily_tasks=daily_tasks,
                    background_tasks=background_tasks,
                    schedule_time_provider=schedule_time_provider,
                    heartbeat_path=heartbeat_path,
                )
            else:
                # 单任务模式（向后兼容）
                run_with_schedule(
                    task=scheduled_task,
                    schedule_time=config.schedule_time,
                    run_immediately=should_run_immediately,
                    background_tasks=background_tasks,
                    schedule_time_provider=schedule_time_provider,
                    heartbeat_path=heartbeat_path,
                )
            return 0

        # 模式3: 正常单次运行
        if config.run_immediately:
            run_full_analysis(config, args, stock_codes)
        else:
            logger.info("配置为不立即运行分析 (RUN_IMMEDIATELY=false)")

        logger.info("\n程序执行完成")

        # 如果启用了服务且是非定时任务模式，保持程序运行
        keep_running = start_serve and not (args.schedule or config.schedule_enabled)
        if keep_running:
            logger.info("API 服务运行中 (按 Ctrl+C 退出)...")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass

        return 0

    except KeyboardInterrupt:
        logger.info("\n用户中断，程序退出")
        return 130

    except Exception as e:
        logger.exception(f"程序执行失败: {e}")
        return 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
