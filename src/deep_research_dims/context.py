# -*- coding: utf-8 -*-
"""阶段 0：共享上下文装配（一次取齐，全程复用，as_of 时点诚实声明）。"""

from __future__ import annotations

import asyncio
from contextvars import copy_context
import logging
from time import monotonic
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from src.core.research_run import ResearchRun

logger = logging.getLogger(__name__)

# Stage-zero limitation notes; adopters of a same-run history clear the
# history ones (see orchestrator._reconcile_shared_history).
STAGE_TIMEOUT_NOTE_SUFFIX = "装配超时，本次未采用"
HISTORY_MISSING_NOTE = "日线历史数据缺失"
HISTORY_FAILED_NOTE_PREFIX = "日线历史数据装配失败"


@dataclass
class SharedContext:
    """整份报告共享的数据快照。任一字段失败不致命，记录进 limitations。"""

    stock_code: str
    stock_name: str
    as_of: str  # ISO，阶段 0 装配完成时点
    quote: Dict[str, Any] = field(default_factory=dict)
    history: List[Dict[str, Any]] = field(default_factory=list)  # OHLCV dicts, 升序
    history_source: str = ""  # 阶段 0 日线实际来源（db_cache / 供应商名）
    fundamental: Dict[str, Any] = field(default_factory=dict)
    history_reports: List[Dict[str, Any]] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)
    # 最新概念归属（issue #51）：独立轻量取数，与财务聚合并行，不排在聚合链末尾。
    concept_membership: Dict[str, Any] = field(default_factory=dict)

    def limitation(self, msg: str) -> None:
        if msg not in self.limitations:
            self.limitations.append(msg)


def sync_unmet_history_notes(ctx: SharedContext, run: "ResearchRun | None" = None) -> None:
    """把「未满足扩窗拒绝」注记与 run 内实际需求状态对齐（成文/中断渲染前调用）。

    只管理拒绝形注记（``HISTORY_MISSING_NOTE`` 前缀且含 daily window expansion
    rejected）：仍未被一致采纳满足的需求保留/补录原文；已被满足的（owner 在
    采纳锁内清除）不再残留假警报。通用缺失/失败/超时注记不属于本函数范围，
    既有清理语义不变。本函数不取数；状态经 owner 快照隔离读取（停止后可用）。
    """
    from src.core.research_run import current_research

    active = run if run is not None else current_research.get()
    if active is None:
        return

    def _is_rejection_note(note: str) -> bool:
        return note.startswith(HISTORY_MISSING_NOTE) and "daily window expansion rejected" in note

    ctx.limitations[:] = [note for note in ctx.limitations if not _is_rejection_note(note)]
    unmet = active.unmet_daily_history_snapshot()
    for reason in sorted(unmet.values()):
        ctx.limitation(f"{HISTORY_MISSING_NOTE}: {reason}")


def _safe_history(code: str, days: int, ctx: SharedContext) -> List[Dict[str, Any]]:
    try:
        from src.services.history_loader import load_history_df
        from src.services.run_diagnostics import sanitize_diagnostic_text

        df, source = load_history_df(code, days=days)
        ctx.history_source = str(source or "")
        if df is None or df.empty:
            if source and source != "none":
                # issue #86（PR87 spec）：换源/重叠冲突扩窗的显式拒绝原因进
                # 限制注记（同前缀，后续同 run 采纳仍会清理）。报告披露边界
                # 统一脱敏限长（issue #94 复审收敛）：loader 返回值已是脱敏
                # 原因，此处按同一规范再入库，防其他入口传入原始异常串。
                reason_text = (
                    sanitize_diagnostic_text(source, max_length=300)
                    or "failure reason unavailable"
                )
                ctx.limitation(f"{HISTORY_MISSING_NOTE}: {reason_text}")
            else:
                ctx.limitation(HISTORY_MISSING_NOTE)
            return []
        records: List[Dict[str, Any]] = df.tail(days).to_dict(orient="records")  # type: ignore[assignment]
        for r in records:
            if "date" in r:
                r["date"] = str(r["date"])
        return records
    except Exception as exc:  # noqa: BLE001 - 阶段0装配失败只降级
        from src.services.run_diagnostics import sanitize_diagnostic_text

        safe_reason = (
            sanitize_diagnostic_text(f"{type(exc).__name__}: {exc}", max_length=300)
            or type(exc).__name__
        )
        logger.warning("[DualTrack] 历史数据装配失败 %s: %s", code, safe_reason)
        ctx.limitation(f"{HISTORY_FAILED_NOTE_PREFIX}: {safe_reason}")
        return []


def _safe_quote(code: str, ctx: SharedContext) -> Dict[str, Any]:
    try:
        from src.agent.tools.data_tools import _get_fetcher_manager

        quote = _get_fetcher_manager().get_realtime_quote(code)
        if quote is None:
            ctx.limitation("实时行情缺失")
            return {}
        from data_provider.realtime_types import quote_field_records
        from src.deep_research_dims.dim_cache import valid_quote_price

        price = getattr(quote, "price", None)
        if not valid_quote_price(price):
            # issue #68（spec 反例）：0/负/NaN/Inf/bool 等无效标量不得作为本报告
            # 已采用现价流入任何消费方（情报/经理/技术消息、facts、派生维度、
            # 保存 JSON）；字段解码层同样不会为其生成 current_price 记录。
            # 其余有效字段（成交量/换手/名称等）保留。
            ctx.limitation("实时行情现价无效（非有限正数），本次未采用现价")
            price = None
        return {
            "field_meta": quote_field_records(quote),
            "price": price,
            "change_pct": getattr(quote, "change_percent", None)
            or getattr(quote, "change_pct", None),
            "volume": getattr(quote, "volume", None),
            "turnover": getattr(quote, "turnover", None),
            "name": getattr(quote, "name", None) or ctx.stock_name,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DualTrack] 行情装配失败 %s: %s", code, exc)
        ctx.limitation(f"实时行情装配失败: {exc}")
        return {}


def industry_hint_from_research(research: Dict[str, Any], boards: Any) -> str:
    """共享上下文的行业提示：正式 iFinD 申万行业 > Choice HISSW2021 > 板块兜底。

    issue #71：iFinD 行业要求名称齐备且无错误；供应商未回显分类版本，提示只
    用名称文本，不把请求里的版本写成返回事实；boards 兜底语义不变。
    600519 二轮收敛：严格口径保持——级别/截止日期未回显（仅
    ``industry_metadata_missing``）的名称不作行业提示，不覆盖具备口径的
    Choice 值（与 research_omit 的省去判定同口径）；该名称仅由 sector_dim
    列作低优先级未核验提示，完整正式记录优先。
    """
    hint = ""
    choice_industry = (research or {}).get("industry") or {}
    choice_hint = choice_industry.get("HISSW2021") if isinstance(choice_industry, dict) else None
    if isinstance(choice_hint, str):
        hint = choice_hint.strip()
    ifind_industry = (research or {}).get("industry_ifind") or {}
    if (isinstance(ifind_industry, dict) and ifind_industry.get("name")
            and not ifind_industry.get("errors")):
        hint = str(ifind_industry["name"]).strip()
    if isinstance(boards, dict):
        for key in ("industry", "industry_name", "sw_industry", "sector"):
            value = boards.get(key)
            if not hint and isinstance(value, str) and value.strip():
                hint = value.strip()
                break
    return hint


def stage0_fundamental_cache_key(config: Any, code: str) -> str:
    """阶段 0 基本面持久快照键（公开构造：写入/读取/测试共用）。

    身份段：完整 ``data_source_contract``（含 HTTP 开关段——阶段 0 随开关
    一次性失效重取）+ mapping/cv 版本 + ``_d``（零 Choice 收敛身份，Choice
    主源恒 0）+ ``_h``（HTTP 财务参与段——Choice 主源深研（HTTP 参与）与
    普通专项必须隔离，否则双向串缓存）。手拼此键的测试曾因参与
    段引入而全部失效——统一走本构造防再漂移。
    """
    from data_provider.base import ifind_deep_research_scope_active
    from data_provider.ifind_http_daily_adapter import http_financial_participation_active
    from src.deep_research_dims.dim_cache import FUNDAMENTAL_MAPPING_VERSION

    deep_scope_cached = ifind_deep_research_scope_active(include_sector_flows=False)
    http_participating = http_financial_participation_active()
    ordinary = "_ordinary" if getattr(config, "ordinary_http_financial_active", False) else ""
    return (
        f"stage0_fund_{config.data_source_contract}{config.profile_cache_suffix if config.http_profile_active else ''}"
        f"{config.details_cache_suffix if config.http_details_active else ''}"
        f"_v{FUNDAMENTAL_MAPPING_VERSION}_cv{int(bool(config.deep_research_cross_validate))}"
        f"_d{int(deep_scope_cached)}_h{int(http_participating)}{ordinary}_{code}"
    )


def _safe_fundamental(
    code: str, ctx: SharedContext,
    adopted_valuation: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """基本面快照：日内不变，走 24h 快照缓存（实测抓取 25s，为阶段 0 最慢一路）。

    行情/日线/筹码刻意不缓存（价格数据必须新鲜）；基本面缓存失败不缓存，
    保留下次重试机会。
    issue #64：深研阶段 0 与独立专项服务共用本 false-scope 入口（无行业榜/
    股东副作用）；issue #73：零 Choice 收敛由聚合层按真实深研身份
    （active ``ResearchRun`` + iFinD 主源，见
    ``ifind_deep_research_scope_active``）判定——深研 run 内零 Choice，
    独立服务保持既有完整聚合（Choice 补充/目标价/公司）不变，快照缓存
    按深研身份分段互不串用。

    ``adopted_valuation``（issue #125 同轮估值复用）：调用方已确证合资格的
    同轮估值三项（PE/PB/MV，最小 dict）——独立聚合按既有 omit 语义省去
    Choice 估值批次出站，快照三项注入聚合结果的估值位；其余数据（增长/
    六字段核验/来源错误/公司）照常独立取得。``None``（默认）行为不变。
    """
    from src.deep_research_dims.dim_cache import load_snapshot, save_snapshot
    from src.config import get_config
    from src.core.research_run import current_research, ResearchStopped

    config = get_config()
    from src.patches.eastmoney_patch import request_deadline
    deadline = monotonic() + config.fundamental_stage_timeout_seconds
    outer_deadline = request_deadline.get()
    if outer_deadline is not None:
        deadline = min(deadline, outer_deadline)
    # issue #73：深研身份进入缓存身份——深研 run（零 Choice）与独立专项服务的
    # 完整聚合快照互不串用，不把完整聚合的 Choice 证据经缓存带进深研报告。
    # 本轮审查收敛：HTTP 财务参与的来源差异同样进入缓存身份（见
    # ``stage0_fundamental_cache_key``——写入/读取与测试共用同一公开构造，
    # 防手拼键漂移）。
    cache_key = stage0_fundamental_cache_key(config, code)
    cached = load_snapshot(cache_key, ttl_hours=24.0)
    from data_provider.mx_data_adapter import financial_refresh
    refresh = financial_refresh.get()
    financial_keys = ("pe_ttm", "pb", "roe", "gross_margin", "revenue_growth", "net_profit_yoy", "market_cap")
    if cached is not None and all(cached.get(key) is not None for key in financial_keys) and not config.deep_research_cross_validate and not (refresh and refresh[0] == code):
        # issue #64/B2：快照读取边界同受共享资金日期谓词约束——跨收盘越界资金块
        # 剥离（资金走既有有界补查），其余财务证据保留，零出站早返回不变。
        flow_block = cached.get("capital_flow")
        if flow_block is not None:
            from src.deep_research_dims.dim_cache import capital_block_within_date_boundary

            if not capital_block_within_date_boundary(flow_block):
                cached = {key: value for key, value in cached.items() if key != "capital_flow"}
        return cached
    try:
        from src.agent.tools.data_tools import (
            _compact_fundamental_context,
            _get_fetcher_manager,
        )

        manager = _get_fetcher_manager()
        remaining = max(0.0, deadline - monotonic())
        # Verification needs its own share of the same stage budget, not leftover zero.
        verification_budget = 0.0 if config.data_source_profile == "choice" else min(config.fundamental_fetch_timeout_seconds, remaining / 2) if config.deep_research_cross_validate else min(config.fundamental_fetch_timeout_seconds, remaining / 3) if config.enable_fuyao and config.fuyao_api_key else 0.0
        fetch_deadline = deadline - verification_budget
        # issue #64：深研阶段 0 与独立专项服务共用 false-scope 入口（无行业榜/
        # 股东副作用）；issue #73：零 Choice 收敛由聚合层按真实深研身份判定。
        valuation_omit: tuple[str, ...] = ()
        if adopted_valuation is not None and {
            "pe_ratio", "pb_ratio", "total_mv",
        } <= set(adopted_valuation.get("field_meta") or {}):
            # 同轮确证的估值三项：按既有 omit 语义省去 Choice 估值批次出站
            valuation_omit = ("PETTM", "PB", "MV")
        if valuation_omit:
            raw = manager.get_fundamental_context(
                code, budget_seconds=max(0.0, fetch_deadline - monotonic()), include_sector_flows=False,
                valuation_omit=valuation_omit,
            )
        else:
            # 无采纳时保持既有调用签名（既有 Manager API mock/替换不受影响）
            raw = manager.get_fundamental_context(
                code, budget_seconds=max(0.0, fetch_deadline - monotonic()), include_sector_flows=False,
            )
        compact = _compact_fundamental_context(raw)
        for error in dict.fromkeys(compact.get("errors") or []):
            ctx.limitation(f"基本面取数: {error}")
        valuation = (compact.get("valuation") or {}).get("data") or {}
        financial = (compact.get("growth") or {}).get("data") or {}
        boards = (compact.get("boards") or {}).get("data") or {}
        industry_hint = industry_hint_from_research(compact.get("research") or {}, boards)
        research = compact.get("research") or {}
        result: Dict[str, Any] = {
            "pe_ttm": next(
                (valuation[k] for k in ("pe_ratio", "pe_ttm") if valuation.get(k) is not None), None
            ),
            "pb": valuation.get("pb_ratio"),
            "market_cap": next(
                (valuation[k] for k in ("total_mv", "market_cap", "total_market_cap") if valuation.get(k) is not None), None
            ),
            "revenue": financial.get("revenue"),
            "net_profit": financial.get("net_profit"),
            "roe": financial.get("roe"),
            "revenue_growth": next(
                (financial[k] for k in ("revenue_yoy", "revenue_growth") if financial.get(k) is not None), None
            ),
            "net_profit_yoy": financial.get("net_profit_yoy"),
            "gross_margin": financial.get("gross_margin"),
            "industry_hint": industry_hint,
            "research": research,
            # issue #64：机构持仓/两期股东集中度退役——机构块与标量不再是新报告
            # 共享上下文输入（历史保存载荷/原始事实留存展示兼容不变）。
            "balance_sheet": financial.get("balance_sheet") or {},
            # issue #58：保留本报告已取得的资金流块（status/窗口覆盖/来源、单位与
            # 字段资格原样），资金研究员优先复用，不再为同一需求重复出站。
            "capital_flow": compact.get("capital_flow") or {},
            # issue #64：行业资金榜退役——不再作为共享上下文输入装配。
            "stock_name": raw.get("stock_name"),
            "source": raw.get("source", "choice") if config.data_source_profile == "choice" else "fundamental_context",
            "errors": list(compact.get("errors") or []),
            "field_meta": {**((compact.get("valuation") or {}).get("field_meta") or {}), **((compact.get("growth") or {}).get("field_meta") or {})},
        }
        if valuation_omit:
            # 快照确证的估值三项覆盖聚合结果估值位（批次已省去 Choice 出站，
            # 值与 field_meta 来自同轮快照；交易日随实际观测日，不以自然日
            # 或报告期冒充）。market_cap 是本结果的正规值键（缓存资格同键），
            # 不另立 total_mv 并行键；field_meta 按 canonical 字段名。
            for field, key in (("pe_ratio", "pe_ttm"), ("pb_ratio", "pb"), ("total_mv", "market_cap")):
                record = (adopted_valuation.get("field_meta") or {}).get(field)
                if isinstance(record, dict) and record.get("value") is not None:
                    result[key] = record["value"]
                    result["field_meta"][field] = record
        ctx.fundamental = result
        from src.agent.tools.cross_validation_helpers import build_cross_validation_block, field_record_from_validation
        from data_provider.cross_source_validator import AnchorQuality, adopted_field_record, reading_from_field_record
        aliases = {"revenue": "revenue", "net_profit": "net_profit", "pe_ratio": "pe_ttm", "pb_ratio": "pb", "roe": "roe", "gross_margin": "gross_margin", "revenue_yoy": "revenue_growth", "net_profit_yoy": "net_profit_yoy"}
        records = result["field_meta"]
        primary = {}
        for field, key in aliases.items():
            reading = reading_from_field_record(result.get(key), records.get(field))
            if reading is not None:
                primary[field] = reading
                previous = records.get(field) or {}
                conflict = previous.get("value") == reading.value and (previous.get("quality") or {}).get("status") == "conflict"
                if config.data_source_profile != "choice":
                    records[field] = adopted_field_record(field, reading, AnchorQuality(status="conflict" if conflict else "unverified"), previous_record=previous)
        # Reuse the same supplier adapter for missing fields and verification.
        if config.data_source_profile != "choice" and config.enable_fuyao and config.fuyao_api_key:
            from data_provider.fuyao_adapter import FuyaoFetcher, FuyaoSource
            source = FuyaoSource(FuyaoFetcher(endpoint=config.fuyao_endpoint, api_key=config.fuyao_api_key))
            period = next((reading.period for reading in primary.values() if reading.period), None) or ((compact.get("growth") or {}).get("data") or {}).get("report_date")
            fallback_deadline = fetch_deadline if config.deep_research_cross_validate else deadline
            for field, key in aliases.items():
                if result[key] is not None or monotonic() >= fallback_deadline:
                    continue
                reading, error, _ = manager._run_with_timeout(
                    lambda field=field: source.read(code, field, period, deadline=fallback_deadline),
                    min(config.fundamental_fetch_timeout_seconds, max(0.0, fallback_deadline - monotonic())), "fuyao_fallback",
                )
                if error:
                    ctx.limitation(f"Fuyao补值未完成: {error}")
                    result["errors"].append(error)
                    if "quota" in error or "rate_limited" in error or "authentication" in error or "http_" in error:
                        break
                    continue
                if reading is not None:
                    record = adopted_field_record(field, reading, selection_reason="fuyao_fallback")
                    if record["rule_eligible"]:
                        result[key], primary[field], records[field] = record["value"], reading, record
        cross_validation = compact.get("cross_validation") if config.data_source_profile == "choice" else build_cross_validation_block(code, aliases, primary_readings=primary, deadline=deadline)
        if cross_validation:
            result["cross_validation"] = cross_validation
        # Choice's manager already qualified supplements against the snapshot period.
        # Retain rejected candidates as comparison evidence, not newly adopted values.
        if cross_validation and config.data_source_profile != "choice":
            for field, anchor in cross_validation["anchors"].items():
                record = field_record_from_validation(field, anchor)
                if record is None and not result.get(aliases[field]):
                    records[field] = {"quality": anchor.get("quality", {"status": "missing"})}
                if record is not None:
                    records[field] = record
                    key = aliases[field]
                    if result.get(key) is None:
                        result[key] = record["value"]
        run = current_research.get()
        stopped = run is not None and (bool(run.stop_reason) or run.finalized or run.remaining() <= 0)
        if not stopped and not result.get("errors") and all(result.get(key) is not None for key in financial_keys):
            # issue #58：资金块只随本次 run 的装配结果返回，不写入 24h 财务快照；
            # 跨报告/跨交易日的动态资金不得借财务缓存复活，下一报告按既有有界补查取得。
            save_snapshot(cache_key, {key: value for key, value in result.items() if key != "capital_flow"})
        elif not stopped:
            # 已取得指标与未完成查询分开说；部分来源失败不写成全部财务无数据，
            # 逐条来源错误已由上方“基本面取数: …”记录，缓存行为不进用户可见文案。
            labels = {"pe_ttm": "市盈率TTM", "pb": "市净率", "roe": "ROE", "gross_margin": "毛利率", "revenue_growth": "营收同比", "net_profit_yoy": "归母净利同比", "market_cap": "总市值"}
            missing = [key for key in financial_keys if result.get(key) is None]
            notice = f"基本面核心指标已取得 {len(financial_keys) - len(missing)}/{len(financial_keys)} 项"
            if missing:
                notice += f"（未取得：{'、'.join(labels.get(key, key) for key in missing)}）"
            if result.get("errors"):
                notice += "；部分补充查询未完成，已取得指标不受影响"
            ctx.limitation(notice)
        return result
    except ResearchStopped:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DualTrack] 基本面装配失败 %s: %s", code, exc)
        ctx.limitation(f"基本面数据装配失败: {exc}")
        return {}


def _safe_concepts(code: str, deadline: float, ctx: SharedContext) -> Dict[str, Any]:
    """独立轻量概念归属（issue #51）：与财务聚合并行，不重跑整套财务。

    取消/预算耗尽不发起请求；失败只记原因，不占用后续研究预算。
    """
    from src.core.research_run import current_research, ResearchStopped

    run = current_research.get()
    if run is not None and (run.stop_reason or run.finalized or run.remaining() <= 0):
        ctx.limitation("概念归属: 报告预算已用完，本次未查询")
        return {}
    if deadline <= monotonic():
        ctx.limitation("概念归属: 阶段预算已用完，本次未查询")
        return {}
    try:
        from src.agent.tools.data_tools import _concept_membership

        membership = _concept_membership(code, deadline)
    except ResearchStopped:
        ctx.limitation("概念归属: 研究已停止，本次未查询")
        return {}
    except Exception as exc:  # noqa: BLE001 - 阶段0装配失败只降级
        logger.warning("[DualTrack] 概念归属装配失败 %s: %s", code, exc)
        ctx.limitation(f"概念归属装配失败: {exc}")
        return {}
    if membership.get("error"):
        from data_provider.cross_source_validator import source_failure_text
        ctx.limitation(f"概念归属: {source_failure_text(str(membership['error']))}")
    return membership


def _safe_history_reports(code: str, ctx: SharedContext) -> List[Dict[str, Any]]:
    try:
        from src.storage import get_db

        rows, _total = get_db().get_deep_research_reports(
            stock_code=code, limit=10, offset=0
        )
        return [r.to_dict() for r in rows]
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DualTrack] 历史报告读取失败 %s: %s", code, exc)
        ctx.limitation(f"历史报告读取失败: {exc}")
        return []


def build_shared_context(stock_code: str, stock_name: str, *, deadline: float | None = None) -> SharedContext:
    """装配共享快照。设计原则：尽力装配、失败只记录不抛（阶段 0 之后才允许整票失败）。

    行情和日线在线程池运行，与本身已限时的财务装配并行。
    各路共用阶段截止时间；超时保留可用数据及失败证据，不占用后续研究预算。
    概念归属（issue #51）与行情/日线同属轻量路，与财务聚合并行，不排在其末尾。
    筹码分布已随 issue #46 退休，不再装配。
    """
    from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
    from src.core.research_run import completion_tracker, current_research, ResearchStopped

    ctx = SharedContext(
        stock_code=stock_code,
        stock_name=stock_name,
        as_of=datetime.now().isoformat(timespec="seconds"),
    )
    run = current_research.get()
    tracker = completion_tracker()  # 在途 worker 完成跟踪（语义见 completion_tracker）
    if run is not None:
        run.context = ctx
        run.check()
    from concurrent.futures import wait
    from src.config import get_config

    stage_deadline = monotonic() + get_config().fundamental_stage_timeout_seconds
    if deadline is not None:
        stage_deadline = min(stage_deadline, deadline)
    pool = ThreadPoolExecutor(max_workers=3)
    # Each worker owns its limitations so late IO cannot mutate a returned context.
    workers = {key: SharedContext(stock_code, stock_name, ctx.as_of) for key in ("quote", "history", "concept_membership")}
    from src.patches.eastmoney_patch import eastmoney_patch, request_deadline
    eastmoney_patch(budget_only=True)
    if outer := request_deadline.get():
        stage_deadline = min(stage_deadline, outer)
    token = request_deadline.set(stage_deadline)
    futures: dict[str, Future[Any]] = {}
    try:
        futures = {
            "quote": pool.submit(copy_context().run, _safe_quote, stock_code, workers["quote"]),
            "history": pool.submit(copy_context().run, _safe_history, stock_code, 260, workers["history"]),
            "concept_membership": pool.submit(copy_context().run, _safe_concepts, stock_code, stage_deadline, workers["concept_membership"]),
        }
        if tracker is not None:
            for future in futures.values():
                tracker(future)
        # Financial IO already has bounded workers/validation. Assemble its timeout
        # evidence here instead of racing its summary against an identical outer timer.
        ctx.fundamental = _safe_fundamental(stock_code, ctx)
        remaining = max(0.0, stage_deadline - monotonic())
        if run is not None:
            try:
                for _ in run.completed(futures.values(), timeout=remaining):
                    pass
            except FutureTimeout:
                pass
        else:
            wait(futures.values(), timeout=remaining)
    except ResearchStopped:
        # Preserve stage-zero's partial-return contract; the orchestrator checks run.
        pass
    finally:
        # Worker futures are fail-open helpers; a cancellation-shaped escape
        # from one of them must not punch through the stage's partial-return
        # contract (issue #58). Only the run's own state establishes a user
        # cancel or an exhausted budget — run.check() raises the preserved
        # ResearchStopped so the orchestrator folds completed evidence into
        # the interrupted result; a real transport cancellation that is not a
        # run stop stays an honest stage limitation instead of pretending
        # success. A fatal group member (KeyboardInterrupt/SystemExit) is
        # remembered and re-raised only after every remaining future has been
        # collected and the deadline/pool cleanup has run unconditionally.
        from src.core.research_run import carries_fatal_group_member

        cancelled = False
        fatal: Optional[BaseException] = None
        try:
            for key, future in futures.items():
                if future.done():
                    try:
                        setattr(ctx, key, future.result())
                    except asyncio.CancelledError:
                        cancelled = True
                    except BaseExceptionGroup as exc:
                        # A cancellation member never absorbs an unrelated
                        # fatal member (issue #58).
                        if exc.subgroup(asyncio.CancelledError) is None or carries_fatal_group_member(exc):
                            fatal = fatal if fatal is not None else exc
                        else:
                            cancelled = True
                    if key == "history":
                        ctx.history_source = workers[key].history_source
                    for limitation in workers[key].limitations:
                        ctx.limitation(limitation)
                else:
                    future.cancel()
                    ctx.limitation(f"{key} {STAGE_TIMEOUT_NOTE_SUFFIX}")
        finally:
            request_deadline.reset(token)
            pool.shutdown(wait=False, cancel_futures=True)
        if fatal is not None:
            raise fatal
        if cancelled:
            if run is not None:
                run.check()
            ctx.limitation("阶段0装配被中断，部分资料未采用")
    if run is None or not run.stop_reason:
        ctx.history_reports = _safe_history_reports(stock_code, ctx)
    return ctx


def fetch_fuyao_financial_series(
    code: str, limit: int = 4, *, project_balances: bool = False,
) -> Dict[str, Any]:
    """fuyao 多年年报序列（估值快照 + 利润表/负债表/现金流），24h 快照缓存控频。

    ``project_balances``（issue #109 复审）：仅需要核心金额完整性判定的调用方
    （个股财务专项）设 True，把已取得的余额原始值投影为 ``assets_total``/
    ``total_debt`` 字段；默认 False 保持既有共享输出键集不变（业绩分析等
    消费方的既有读取面不受影响，不新增网络出站）。

    Returns:
        {"years": [{year, revenue, net_profit, gross_margin, roe, debt_ratio,
                    op_cash_flow, eps}...], "valuation": {...}, "as_of": str}
        失败返回空结构，不抛异常。
    """
    from src.config import get_config
    from data_provider.base import normalize_stock_code
    code = normalize_stock_code(code)
    if get_config().data_source_profile == "choice":
        from data_provider.choice_adapter import ChoiceAdapter, AnnualReport
        from data_provider.mx_data_adapter import financial_refresh
        from src.deep_research_dims.dim_cache import load_snapshot, save_snapshot
        from src.patches.eastmoney_patch import request_deadline
        adapter = ChoiceAdapter()
        key = f"{adapter.contract_version}_annual_{code}_{limit}"
        refresh = financial_refresh.get()
        cached = None if refresh and refresh[0] == code else load_snapshot(key, ttl_hours=24)
        if cached is not None:
            try:
                cached["years"] = [AnnualReport.from_record(row).as_record() for row in cached["years"]]
                return cached
            except (ValueError, KeyError, TypeError):
                logger.warning("Choice 年报缓存合同无效，重新查询")
        deadline = monotonic()+get_config().fundamental_stage_timeout_seconds
        outer = request_deadline.get()
        if outer is not None:
            deadline = min(deadline, outer)
        result = adapter.annual_reports(code, limit, deadline=deadline)
        if result["status"] == "ok":
            save_snapshot(key, result)
        return result
    import os as _os
    import requests as _rq

    from src.deep_research_dims.dim_cache import load_snapshot, save_snapshot
    from data_provider.mx_data_adapter import financial_refresh

    key = f"fin_series_legacy_v2_{code}"
    refresh = financial_refresh.get()
    # ``project_balances`` 的专项路径不读写该共享缓存（issue #109 复审）：
    # 专项强刷会把带余额投影键的序列写进共享键，业绩分析随后读到会看到
    # 多出的字段；专项的同日报告复用已承载频控，共享形态缓存留给默认
    # legacy 调用方原样使用。
    cached = (
        None
        if (project_balances or (refresh and refresh[0] == code))
        else load_snapshot(key, ttl_hours=24.0)
    )
    if cached is not None:
        return cached

    out: Dict[str, Any] = {"years": [], "valuation": {}, "as_of": ""}
    api_key = (_os.getenv("FUYAO_API_KEY") or "").strip()
    if not api_key:
        return out
    thscode = f"{code}.SH" if code.startswith(("60", "68", "9")) else f"{code}.SZ"

    from src.core.research_run import parent_cancel_check

    def _get(path: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        check = parent_cancel_check.get()
        if check is not None:
            check()  # income/balance/cash 等每类都是新请求：派发前核对父取消（#123）
        try:
            resp = _rq.get(
                f"https://fuyao.aicubes.cn{path}",
                params=params,
                headers={"X-api-key": api_key},
                timeout=20,
            )
            if resp.status_code == 429:
                return []
            body = resp.json()
            if body.get("code") not in (0, None):
                return []
            return (body.get("data") or {}).get("item") or []
        except Exception:  # noqa: BLE001
            return []

    incomes = _get("/api/a-share/financials/income-statements",
                   {"thscode": thscode, "period": "annual", "limit": limit})
    balances = _get("/api/a-share/financials/balance-sheets",
                    {"thscode": thscode, "period": "annual", "limit": limit})
    cashflows = _get("/api/a-share/financials/cash-flow-statements",
                     {"thscode": thscode, "period": "annual", "limit": limit})
    snaps = _get("/api/a-share/valuations/snapshot", {"thscodes": thscode})

    bal_by_year = {b.get("fiscal_year"): b for b in balances}
    cf_by_year = {c.get("fiscal_year"): c for c in cashflows}
    for item in incomes:
        year = item.get("fiscal_year")
        rev = item.get("operating_income")
        cost = item.get("operating_costs")
        np_ = item.get("parent_holder_net_profit")
        bal = bal_by_year.get(year) or {}
        cf = cf_by_year.get(year) or {}
        equity = bal.get("holder_equity_total")
        assets = bal.get("assets_total")
        debt = bal.get("total_debt")
        record: Dict[str, Any] = {
            "year": year,
            "revenue": rev,
            "net_profit": np_,
            "gross_margin": round((rev - cost) / rev * 100, 2) if rev and cost is not None else None,
            "roe": None,
            "ending_equity_return": round(np_ / equity * 100, 2) if np_ is not None and equity else None,
            "roe_method": "unknown",
            "source": "fuyao",
            "debt_ratio": round(debt / assets * 100, 2) if debt is not None and assets else None,
            "op_cash_flow": cf.get("act_cash_flow_net"),
            "eps": item.get("basic_eps"),
        }
        if project_balances:
            # issue #109：五核心金额完整性需要余额原始值（已有证据，不新增
            # 取数）；仅专项调用方投影，共享输出的键集保持不变。
            record["assets_total"] = assets
            record["total_debt"] = debt
        out["years"].append(record)
    if snaps:
        out["valuation"] = snaps[0]
    out["as_of"] = datetime.now().isoformat(timespec="seconds")
    if out["years"] and not project_balances:
        save_snapshot(key, out)
    return out
