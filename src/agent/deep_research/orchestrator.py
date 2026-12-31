# -*- coding: utf-8 -*-
"""双轨引擎编排器：波次调度 + 降级收集 + 护栏 + Jinja 成文。

波次（需求 §5.2）：
    前置：S2（纯规则，快）
    波次 1：S3/L4 探索 Agent（线程池并行）｜ S5 / S6 / L1 / L5（主线程纯规则）
    波次 2：L2 贝叶斯（←L1,S3）
    波次 3：L3 结论（←L1,L2,L5）→ S4 计划（←S2,L2）→ S1 信号（←S2,S3,L3,L5）
    收尾：护栏 override → 契约重解析 → 成文 → 结构校验
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import ValidationError

from src.agent.deep_research.explore_agents import (  # noqa: F401
    run_business_agent,
    run_capital_agent,
    run_intel_agent,
    run_sentiment_agent,
    run_supply_chain_agent,
    run_technical_agent,
    run_us_china_agent,
)
from src.deep_research_dims.bayesian_dim import build_bayesian_dim
from src.deep_research_dims.conclusion_dim import build_conclusion_dim
from src.deep_research_dims.context import SharedContext, build_shared_context
from src.deep_research_dims.data_dim import (
    adopt_concept_membership,
    build_data_dim,
    daily_provenance,
)
from src.deep_research_dims.dim_cache import quote_market_identity
from src.deep_research_dims.fundamental_dim import build_fundamental_dim, nonvaluation_financial_inputs_ok
from src.deep_research_dims.manager_writeup import (
    SLOT_DIRECTIVE_PATTERNS,
    SLOT_DIRECTIVE_WORDS,
    _mask_rating_citations,
    mask_research_role_terms,
)
from src.deep_research_dims.sector_dim import build_sector_dim
from src.deep_research_dims.guardrail import apply_guardrails
from src.deep_research_dims.history_dim import build_history_dim
from src.deep_research_dims.narrate import narrate
from src.deep_research_dims.phase_dim import build_phase_dim
from src.deep_research_dims.plan_dim import build_plan_dim
from src.deep_research_dims.render import build_view, render_markdown, validate_structure
from src.deep_research_dims.scenarios_dim import build_scenarios_dim
from src.deep_research_dims.signal_dim import build_signal_dim
from src.deep_research_dims.six_dim import build_six_dim
from src.schemas.bayesian_framework import EvidenceItem
from src.schemas.deep_research_dims import (
    ACTIVE_DIM_IDS,
    DIM_IDS,
    DIM_MODELS,
    TRUNCATION_NOTE,
    DataDim,
    DimEnvelope,
    GuardrailEvent,
    IntelDim,
    SupplyChainDim,
)
from src.schemas.report_schema import Intelligence
from src.schemas.supply_chain import SupplyChain

from src.core.research_run import ResearchRun, ResearchStopped, current_research, research_dimension
from src.llm.attempt import (
    ENTRY_AGENT, STATUS_OK, attempts_detail, known_total_tokens, refine_attempt_parse_error, summarize_attempts,
)

logger = logging.getLogger(__name__)

ProgressCb = Optional[Callable[[Dict[str, Any]], None]]

# 维度依赖图（省钱模式 dims 子集自动补依赖闭包，避免产出"无输入的派生维度"）
_DIM_DEPENDENCIES: Dict[str, frozenset] = {
    "data": frozenset(),
    "phase": frozenset(),
    "history": frozenset(),
    "intel": frozenset(),
    "supply_chain": frozenset(),
    "six_dim": frozenset({"data"}),
    "bayesian": frozenset({"six_dim"}),
    "scenarios": frozenset(),
    "conclusion": frozenset({"six_dim", "bayesian", "scenarios"}),
    "plan": frozenset({"data", "bayesian"}),
    "signal": frozenset({"conclusion", "scenarios"}),
}


def expand_dim_selection(dims: Optional[set[str]]) -> set[str]:
    """把用户选择的维度扩展为依赖闭包；None/空 = 当前全部 18 项（issue #64）。

    与 API/服务共用 ``resolve_dim_selection`` 同一解析语义：先校验未知 ID
    （ValueError），再剔除退役 ID；仅退役请求按受理边界同语义拒绝，不得
    静默转成默认全量或带着未知项启动取数。
    """
    from src.schemas.deep_research_dims import (
        ACTIVE_DIM_IDS,
        resolve_dim_selection,
    )

    resolved = resolve_dim_selection(set(dims) if dims else None)
    selected = resolved if resolved is not None else set(ACTIVE_DIM_IDS)
    changed = True
    while changed:
        changed = False
        for dim in list(selected):
            for dep in _DIM_DEPENDENCIES.get(dim, frozenset()):
                if dep not in selected:
                    selected.add(dep)
                    changed = True
    return selected


@dataclass
class DualTrackResult:
    """双轨引擎产出（service 层落盘/推送用）。"""

    success: bool = False
    status: str = "failed"  # success | partial | failed
    markdown: str = ""
    dims: Dict[str, DimEnvelope] = field(default_factory=dict)
    dims_payload: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    guardrail_events: List[GuardrailEvent] = field(default_factory=list)
    total_steps: int = 0
    total_tokens: int = 0
    provider: str = ""
    error: Optional[str] = None
    # 模型尝试账本汇总（issue #55）：total_tokens 只含可确认合计；
    # usage.completeness 区分 complete/partial/unknown/no_outbound，
    # 未知用量不得冒充确认零消耗。
    usage: Dict[str, Any] = field(default_factory=dict)
    # 终读结论（需求 3）：LLM 通读结构化事实写报告级总结；空 = 回退信号一句话
    final_conclusion: str = ""
    # 经理终稿（研报体 v2）：观点式标题/内容概括/分节叙事；空 dict = 模板全降级
    manager_writeup: Dict[str, Any] = field(default_factory=dict)

    @property
    def degraded_dims(self) -> List[str]:
        return [d for d, m in self.dims.items() if m.status == "degraded"]

    @property
    def quality_score(self) -> int:
        executed = [m for m in self.dims.values() if m.status != "skipped"]
        if not executed:
            return 0
        ok = sum(1 for m in executed if m.status == "ok")
        return round(ok / len(executed) * 100)


def _emit(cb: ProgressCb, event: Dict[str, Any]) -> None:
    if cb:
        try:
            cb(event)
        except Exception:  # noqa: BLE001 - 进度回调不得影响主流程
            pass


# 情报正文大界防御（issue #40）：合理长度原文保留，只有极端超长才截断并披露，
# 不再按 200/100/120/80 字符静默硬截半句话。
_ROOT_CAUSE_LIMIT = 2000
_EVIDENCE_LIMIT = 2000
_EVENT_TEXT_LIMIT = 400
_EVENT_DATE_LIMIT = 24  # 与展示层 _clean_event_date 的收口上限一致，避免双层截断吞掉披露
_EVENT_ITEM_LIMIT = 500
_OUTCOMES_MAX = 8
_PLANS_MAX = 8
_CALENDAR_MAX = 10
# us_china_chain 显式不适用说明（600519 真实反例）的独立声明识别（三轮收敛）。
# fullmatch 只认简短独立声明：声明词锚定开头（「并不是不适用」等否定前缀不
# 构成声明）、全部片段拒绝换行（模型原文换行不得改变报告 Markdown 结构）、
# 尾部补充有界。转折后缀（「不适用，但美国客户贡献三成」）与实质关系词
# （制裁/关税等）黑名单另行排除——含任何实质判断的字符串仍走契约失败。
# 披露用固定文案，不嵌入模型原文。
_US_CHAIN_SUBSTANTIVE_PATTERN = re.compile(r"制裁|关税|出口管制|实体清单|脱钩|供应链|替代")
_US_CHAIN_TAIL_BAN_PATTERN = re.compile(r"但|不过|然而|只是")
_US_CHAIN_NA_FULLMATCH = re.compile(
    r"(?:us_china_chain(?:键|字段)?(?:因|为)?|该(?:行业|标的)?)?"
    r"(?:与?中美[^\n，,；;]{0,10})?"
    r"(?:低相关|无关|不相关|关联度低|不适用|不涉及|无需提供)"
    r"(?:[的]?行业|标的?)?"
    r"(?:[（(][^\n，,；;()）]{0,12}[)）])?"
    r"(?:与?中美[^\n，,；;]{0,10}(?:关联度低|低相关|无关|不相关|不适用|不涉及))?"
    r"(?:[，,][^\n]{0,18})?"
    r"(?:us_china_chain(?:键|字段)?)?"
    r"(?:省略[了。]?)?"
)
_US_CHAIN_NA_NOTE = "中美双链分析未适用：该行业与中美双链关联度低，未提供结构化关系。"


def _bounded(text: Any, limit: int) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[:limit] + TRUNCATION_NOTE


# issue #68：情报动作/结果字段只允许研究核验/跟踪动作与事实描述。词表与数字
# 指令模式共享真源在 manager_writeup.SLOT_DIRECTIVE_WORDS / SLOT_DIRECTIVE_
# PATTERNS（issue #115 收敛：情报预案槽位与经理跟踪动作槽位同一词表与模式
# ——剔除研究语境词、补仓位词与 T1 买卖编号，「增持至4%」类数字调仓指令由
# 模式拒绝），不再维护平行定义。只用于 plans/outcomes/evidence_items 结构化
# 条目，不用于事件标题以外的自由叙述（「券商维持增持、目标价29.4」等合法
# 研报引用保留）。评级引用豁免的遮蔽（_mask_rating_citations）共享真源在
# manager_writeup：情报结构化条目与终读自然语言同一判定，不各自维护评级语境。
_PLAN_DIRECTIVE_WORDS = SLOT_DIRECTIVE_WORDS
_DIRECTIVE_PATTERNS = SLOT_DIRECTIVE_PATTERNS


def _directive_hit(text: Any) -> str:
    """返回条目命中的第一个独立交易指令标记；无命中返回空串。

    唯一引用例外：紧邻评级语境的评级标签（维持“买入”评级/维持买入评级/
    维持"买入"评级）按评级引用豁免；研究主体术语「买方/卖方」（issue #68
    反例）先行遮蔽——字面含 买/卖 但属研究指称，不构成交易指令。其余全部
    文本（含引号内）走同一词表与模式——引号不是交易指令通行证，术语出现
    不豁免整句，不增加数字/语句变体解析规则。事件标题与外部证据条目只用
    这一层强守卫。
    """
    masked = _masked_text(text)
    return _directive_hit_masked(masked) if masked else ""


def _masked_text(text: Any) -> str:
    """评级引用与研究主体术语一次性遮蔽后的文本（指令检测各层共用）。"""
    return mask_research_role_terms(_mask_rating_citations(str(text or "")))


def _directive_hit_masked(masked: str) -> str:
    """已遮蔽文本上的词表与数字指令模式检测，返回第一个命中的指令标记。"""
    for word in _PLAN_DIRECTIVE_WORDS:
        if word in masked:
            return word
    for pattern in _DIRECTIVE_PATTERNS:
        match = re.search(pattern, masked)
        if match:
            return match.group(0)
    return ""


def _slot_directive_hit(text: Any) -> str:
    """事件应对预案与可能结果槽位共用的交易指令判定：先沿用原词表（原有拒绝与诊断
    不变），再对同一份评级引用/研究术语遮蔽后的文本复用经理模块的明确执行指令判断，
    兜住「核对公告（立即退出）」「站稳28元立即退出」「核验订单后持有至年报」类上下文；
    「买入（评级）」等评级引用与原词表同一豁免。同一操作放进结果列与放进预案列同一
    判定，两列各自的采用/拒绝披露不变。"""
    from src.deep_research_dims.manager_writeup import research_text

    masked = _masked_text(text)
    if not masked:
        return ""
    hit = _directive_hit_masked(masked)
    if hit:
        return hit
    masked = masked.strip()
    return "执行指令" if masked and research_text(masked)[1] else ""


def _normalize_slot_items(
    raw: Any, slot: str, event_label: str, truncation_notes: List[str]
) -> List[Optional[str]]:
    """归一化事件 outcomes/plans 槽位为条目序列，返回列表中 None 表示该位置
    条目无效（位置计数与原始响应一致）。

    issue #68 真实报告反例（2026-10-30 飞凯材料授权实跑）：槽位契约是字符串
    数组，但真实响应把整个槽位写成单个完整字符串——按序列处理会被按字符
    拆散成伪条目、伪造「超出上限」丢弃披露，指令检测也被字符化绕过。归一化：
    单个字符串是一条完整条目；字符串数组保持原序与既有上限语义；缺失/空
    一致为空；错误容器/标量与非字符串成员不清洗成研究内容、不静默消失，
    拒绝并随截断披露可见，也不拖垮整个研究。
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw] if raw else []
    if isinstance(raw, (list, tuple)):
        normalized: List[Optional[str]] = []
        for index, member in enumerate(raw):
            if isinstance(member, str):
                normalized.append(member)
            else:
                truncation_notes.append(
                    f"事件「{event_label}」第 {index + 1} 条{slot}非字符串"
                    f"（{type(member).__name__}），未采用"
                )
                normalized.append(None)
        return normalized
    truncation_notes.append(
        f"事件「{event_label}」{slot}字段不是字符串或字符串数组"
        f"（{type(raw).__name__}），未采用"
    )
    return []


def _parse_intel(parsed: Dict[str, Any], steps: int) -> tuple[IntelDim, int]:
    evidence: List[EvidenceItem] = []
    truncation_notes: List[str] = []
    for raw in parsed.get("evidence_items") or []:
        hit = _directive_hit(raw.get("evidence") if isinstance(raw, dict) else raw)
        if hit:
            # issue #68：夹带独立交易指令的证据条目在贝叶斯消费前拒绝并披露，
            # 合法研报引用（含评级引用，与引号风格无关）保留。
            truncation_notes.append(
                f"证据条目含独立交易指令（命中「{hit}」），未采用，不进入贝叶斯证据链"
            )
            continue
        try:
            evidence.append(
                EvidenceItem(
                    evidence=_bounded(raw.get("evidence"), _EVIDENCE_LIMIT),
                    strength=raw.get("strength") or "neutral",
                    lr=float(raw.get("lr") or 1.0),
                    posterior_p=0.5,
                    date=str(raw.get("date") or "")[:10],
                )
            )
        except (ValidationError, ValueError, TypeError):
            continue
    intelligence = Intelligence(
        latest_news=parsed.get("latest_news"),
        risk_alerts=list(parsed.get("risk_alerts") or [])[:10],
        positive_catalysts=list(parsed.get("positive_catalysts") or [])[:10],
        earnings_outlook=parsed.get("earnings_outlook"),
        sentiment_summary=parsed.get("sentiment_summary"),
    )
    rc_raw = parsed.get("root_cause") or {}
    root_cause = None
    if any(rc_raw.get(k) for k in ("event", "mechanism", "magnitude")):
        root_cause = {
            "event": _bounded(rc_raw.get("event"), _ROOT_CAUSE_LIMIT),
            "mechanism": _bounded(rc_raw.get("mechanism"), _ROOT_CAUSE_LIMIT),
            "magnitude": _bounded(rc_raw.get("magnitude"), _ROOT_CAUSE_LIMIT),
            "persistence": _bounded(rc_raw.get("persistence"), _ROOT_CAUSE_LIMIT),
        }
    calendar = []
    dropped_events = 0
    for item in parsed.get("event_calendar") or []:
        if not isinstance(item, dict):
            continue
        if len(calendar) >= _CALENDAR_MAX:
            dropped_events += 1
            continue
        event_label = str(item.get("event") or "未知")[:30]
        # issue #68（root 反例）：事件标题夹带独立交易指令时整个事件条目拒绝，
        # 不清洗标题伪装成合规事件；合法事件标题（披露/解禁/会议等）不受影响。
        event_hit = _directive_hit(item.get("event"))
        if event_hit:
            truncation_notes.append(
                f"事件「{event_label}」标题含独立交易指令（命中「{event_hit}」），整个事件未采用；"
                "操作条件以本报告规则作战计划为准"
            )
            continue
        # issue #68 真实报告反例：槽位先归一化（单字符串=一条完整条目），
        # 再做超限计数与指令检测，避免按字符拆散伪条目与伪造超限披露。
        slot_plans = _normalize_slot_items(
            item.get("plans"), "应对预案", event_label, truncation_notes
        )
        slot_outcomes = _normalize_slot_items(
            item.get("outcomes"), "可能结果", event_label, truncation_notes
        )
        if len(slot_outcomes) > _OUTCOMES_MAX:
            truncation_notes.append(
                f"事件「{event_label}」可能结果超出 {_OUTCOMES_MAX} 条上限，丢弃 {len(slot_outcomes) - _OUTCOMES_MAX} 条"
            )
        if len(slot_plans) > _PLANS_MAX:
            truncation_notes.append(
                f"事件「{event_label}」应对预案超出 {_PLANS_MAX} 条上限，丢弃 {len(slot_plans) - _PLANS_MAX} 条"
            )
        # issue #68：预案槽位只采用研究核验/跟踪动作；结果槽位只采用事实性
        # 可能结果。含独立交易指令（含 T1 买卖编号、仓位/止损类，及「核验」
        # 前缀不豁免的指令）的条目在采用、缓存与派生证据之前拒绝并披露，
        # 不复制进任何可执行字段。有效事件、结果与合规跟踪动作保留。两列共用
        # 同一上下文执行检查（_slot_directive_hit），同一操作不因放进结果列而漏出，
        # 采用/拒绝披露按列各自记录。
        plans: List[str] = []
        rejected_plans = 0
        for position, raw_plan in enumerate(slot_plans[:_PLANS_MAX], start=1):
            if raw_plan is None:
                continue
            hit = _slot_directive_hit(raw_plan)
            if hit:
                rejected_plans += 1
                truncation_notes.append(
                    f"事件「{event_label}」第 {position} 条预案含独立交易指令（命中「{hit}」），"
                    "未采用；事件应对为研究核验/跟踪动作，操作条件以本报告规则作战计划为准"
                )
                continue
            plans.append(_bounded(raw_plan, _EVENT_ITEM_LIMIT))
        outcomes: List[str] = []
        rejected_outcomes = 0
        for position, raw_outcome in enumerate(slot_outcomes[:_OUTCOMES_MAX], start=1):
            if raw_outcome is None:
                continue
            hit = _slot_directive_hit(raw_outcome)
            if hit:
                rejected_outcomes += 1
                truncation_notes.append(
                    f"事件「{event_label}」第 {position} 条可能结果含独立交易指令"
                    f"（命中「{hit}」），未采用；仅保留事实性可能结果"
                )
                continue
            outcomes.append(_bounded(raw_outcome, _EVENT_ITEM_LIMIT))
        if rejected_plans or rejected_outcomes:
            logger.warning(
                "[DualTrack] 事件「%s」拒绝 %d 条独立交易预案、%d 条指令式结果（issue #68 契约）",
                event_label, rejected_plans, rejected_outcomes,
            )
        calendar.append(
            {
                "event": _bounded(item.get("event"), _EVENT_TEXT_LIMIT),
                "date": _bounded(item.get("date"), _EVENT_DATE_LIMIT),
                "outcomes": outcomes,
                "plans": plans,
            }
        )
    if dropped_events:
        truncation_notes.append(
            f"未来事件超出 {_CALENDAR_MAX} 项上限，丢弃 {dropped_events} 项"
        )
        logger.warning(
            "[DualTrack] 事件日历超上限，丢弃 %d 项（上限 %d）", dropped_events, _CALENDAR_MAX
        )
    for note in truncation_notes:
        logger.warning("[DualTrack] %s", note)
    dim = IntelDim(
        intelligence=intelligence,
        evidence_items=evidence,
        unverified_count=int(parsed.get("unverified_count") or 0),
        root_cause=root_cause,
        event_calendar=calendar,
        truncation_notes=truncation_notes,
    )
    return dim, steps


def _parse_supply_chain(
    parsed: Dict[str, Any], steps: int
) -> tuple[SupplyChainDim, int]:
    us_chain_raw: Any = parsed.get("us_china_chain")
    us_chain_note = ""
    if isinstance(us_chain_raw, str) and _US_CHAIN_NA_FULLMATCH.fullmatch(us_chain_raw) \
            and not _US_CHAIN_SUBSTANTIVE_PATTERN.search(us_chain_raw) \
            and not _US_CHAIN_TAIL_BAN_PATTERN.search(us_chain_raw):
        # 真实报告反例（600519 白酒）：提示词允许低相关行业省略 us_china_chain，
        # 模型却把「省略」理解成在该字段写字符串说明，整维 Pydantic 校验失败，
        # 合法产业链内容全部丢弃。简短独立不适用声明按 schema 既有语义取 None
        # （Optional[USChinaChain]=None 本就表示无中美双链分析），披露用固定
        # 文案（不嵌入模型原文，换行/长文不进报告）；否定前缀（「并不是不
        # 适用」）、转折后缀（「不适用，但…」）与实质关系内容仍走契约失败，
        # 不放宽全局契约。披露经 SupplyChainDim.narrative 既有字段随维度载荷
        # 进渲染/API 正常入口。
        us_chain_note = _US_CHAIN_NA_NOTE
        us_chain_raw = None
    try:
        model = SupplyChain(
            company_position=str(parsed.get("company_position") or "数据不足"),
            chain_map=list(parsed.get("chain_map") or []),
            chokepoints=list(parsed.get("chokepoints") or []),
            upstream=list(parsed.get("upstream") or []),
            downstream=list(parsed.get("downstream") or []),
            bargaining_power=parsed.get("bargaining_power"),
            us_china_chain=us_chain_raw,
        )
    except ValidationError as exc:
        raise ValueError(f"产业链契约校验失败: {exc}") from exc
    dim = SupplyChainDim(
        supply_chain=model,
        verification_status=str(parsed.get("verification_status") or "unverified"),
        narrative=us_chain_note,
    )
    return dim, steps


def _generate_final_conclusion(
    llm_adapter: Any,
    stock_name: str,
    stock_code: str,
    dims: Dict[str, DimEnvelope],
    guardrail_events: List[GuardrailEvent],
) -> str:
    """终读结论（需求 3）：输入五段结构化事实，LLM 写 3-5 句投资人向总结。

    数字全部以 JSON 事实注入，LLM 禁止修改或新增数字；输出直接进报告段一与
    done 事件（每日通知消费同一字段）。失败回退空串（模板用信号一句话）。
    """
    import json
    import re
    from src.deep_research_dims.manager_writeup import (
        INCOMPLETE_EVIDENCE_NOTE, manager_evidence_complete,
    )

    # 业务 fallback 字段沿用稳定值 INCOMPLETE_EVIDENCE_NOTE（协调方预验收反例）：
    # final_conclusion 是 SSE/longtrack_conclusion 通知的 standalone payload，
    # 不携带「见三、走势」类报告内回指（通知无报告上下文）；按信号状态细分与
    # 回指的展示文案只在 report view（render 首屏/附录）生成。
    if not manager_evidence_complete(dims):
        return INCOMPLETE_EVIDENCE_NOTE

    signal = dims.get("signal")
    conclusion = dims.get("conclusion")
    plan = dims.get("plan")
    six_dim = dims.get("six_dim")
    intel = dims.get("intel")
    framework = getattr(six_dim, "framework", None)
    sniper = getattr(plan, "sniper_points", None)
    facts: Dict[str, Any] = {
        "stock": f"{stock_name}（{stock_code}）",
        "total_score": getattr(framework, "dimension_total", None),
        "rating": getattr(signal, "rating", None),
        "action": getattr(getattr(conclusion, "conclusion", None), "action", None),
        "ideal_buy": getattr(sniper, "ideal_buy", None),
        "stop_loss": getattr(sniper, "stop_loss", None),
        "take_profit": getattr(sniper, "take_profit", None),
        "dimension_summaries": {
            d.dimension: (d.indicators[0].summary if d.indicators else "")
            for d in (framework.dimensions if framework else [])
        },
        "root_cause_event": (getattr(intel, "root_cause", None).event if getattr(intel, "root_cause", None) else None),
        "guardrail_count": len(guardrail_events),
    }
    system = (
        "你是投研报告的主笔。基于输入的结构化事实，为该股票写一段 3-5 句的中文投资结论，"
        "面向普通投资人，要求：第一句给总评分与建议行动（用给定的行动词）；接着两个最关键论据"
        "（从维度总结中选）；然后说明最影响判断的风险或限制，给出输入可支持的观察重点。解释指标含义，区分事实与推断，"
        "用条件句说明尚待验证的判断，省去内部流程术语。只允许使用输入中的数字，"
        "禁止新增或修改任何数字；禁止 markdown 格式与项目符号。"
    )
    from src.llm.attempt import ENTRY_FINAL_CONCLUSION, attempt_scope

    try:
        with attempt_scope(ENTRY_FINAL_CONCLUSION, "final_read_summary"):
            resp = llm_adapter.call_text(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(facts, ensure_ascii=False, default=str)},
                ],
                temperature=0.3,
                timeout=120.0,
            )
        if getattr(resp, "provider", "") == "error" or getattr(resp, "finish_reason", None) in {"length", "content_filter"}:
            return ""
        text = (resp.content or "").strip()
        text = re.sub(
            r"<think(?:ing)?>.*?</think(?:ing)?>", "", text, flags=re.DOTALL | re.IGNORECASE
        ).strip()
        if len(text) < 30:
            refine_attempt_parse_error()
            return ""
        return text
    except Exception as exc:  # noqa: BLE001 - 结论失败只回退
        logger.warning("[DualTrack] 终读结论生成失败: %s", exc)
        return ""


def _write_reflection_journals(
    stock_code: str,
    stock_name: str,
    dims: Dict[str, DimEnvelope],
    report_id: Optional[str],
    write_cache: bool,
) -> None:
    """自反思日志（方案 v2.1 P2）：操作指令 + 评分快照落库。

    仅 web 全量路径落库（write_cache=True 且 report_id 非空）；批量桥接
    （write_cache=False / report_id=None）不写，避免日报噪音淹没回放样本。
    失败只记日志，绝不影响报告生成。
    """
    if not write_cache or not report_id:
        return
    try:
        import json as _json

        from src.storage import get_db

        signal = dims.get("signal")
        plan = dims.get("plan")
        six_dim = dims.get("six_dim")
        conclusion = dims.get("conclusion")
        sniper = getattr(plan, "sniper_points", None)
        framework = getattr(six_dim, "framework", None)
        get_db().save_recommendation_journal(
            {
                "stock_code": stock_code,
                "stock_name": stock_name,
                "action": str(getattr(getattr(conclusion, "conclusion", None), "action", None) or "观察"),
                "rating": str(getattr(signal, "rating", None) or "中性"),
                "score": float(getattr(framework, "dimension_total", 0.0) or 0.0) or None,
                "ideal_buy": getattr(sniper, "ideal_buy", None),
                "sell_price": getattr(sniper, "take_profit", None),
                "stop_loss": getattr(sniper, "stop_loss", None),
                "take_profit": getattr(sniper, "take_profit", None),
                "report_id": report_id,
                "scoring_version": getattr(six_dim, "scoring_version", None),
            }
        )
        if framework is not None:
            get_db().save_score_journal(
                {
                    "stock_code": stock_code,
                    "total_score": float(framework.dimension_total),
                    "dimensions_json": _json.dumps(
                        {
                            "dimension_total": framework.dimension_total,
                            "dimensions": [
                                {
                                    "dimension": d.dimension,
                                    "score": d.score,
                                    "weight": d.weight,
                                    "indicators": [
                                        {
                                            "name": i.name,
                                            "score": i.score,
                                            "weight": i.weight,
                                            "basis": i.basis,
                                        }
                                        for i in d.indicators
                                    ],
                                }
                                for d in framework.dimensions
                            ],
                        },
                        ensure_ascii=False,
                        default=str,
                    ),
                    "scoring_version": framework.scoring_version,
                    "report_id": report_id,
                }
            )
    except Exception as exc:  # noqa: BLE001 - 日志失败绝不影响主流程
        logger.warning("[DualTrack] 自反思日志写入失败: %s", exc)


def _coerce_researcher_value(key: str, value: Any) -> Any:
    """LLM 输出类型矫正：dict → 提取 summary/note 子字段或紧凑 JSON；score 类字段取数值。"""
    if value is None or isinstance(value, (str, int, float, bool, list)):
        return value
    if isinstance(value, dict):
        if key.endswith("score") or key == "score":
            for sub in ("score", "value", "data"):
                if isinstance(value.get(sub), (int, float)):
                    return value[sub]
            return None
        for sub in ("summary", "note", "text", "reason"):
            if isinstance(value.get(sub), str):
                return value[sub]
        import json as _json

        # 结构化字段（如业务画像 products/position）整存 JSON；截断会制造无效
        # JSON（cn 过滤器无法解析、投资人看到裸 JSON），上限给足常规研报粒度。
        return _json.dumps(value, ensure_ascii=False)[:2000]
    return str(value)


def _parse_researcher(dim_id: str, parsed: Dict[str, Any], steps: int) -> tuple[DimEnvelope, int]:
    """5 新研究员通用解析：字段过滤 + 类型矫正进契约（LLM 多余键丢弃）。"""
    model = DIM_MODELS[dim_id]
    payload = {
        k: _coerce_researcher_value(k, v)
        for k, v in (parsed or {}).items()
        if k in set(model.model_fields)
    }
    payload["status"] = "ok"
    return model(**payload), steps


# 研究员注册表驱动（src/deep_research/researchers/）：新增研究员 = 新模块 + registry 记录。
# 注意：注册表在 run_dual_track 内延迟导入（防循环：researchers → explore_agents → 本包 → researchers）


def _run_dual_track(
    stock_code: str,
    stock_name: str,
    llm_adapter: Any,
    progress_callback: ProgressCb = None,
    explore_max_steps: int = 8,
    force_refresh: bool = False,
    dims_filter: Optional[set] = None,
    skip_narrations: bool = False,
    write_cache: bool = True,
    cache_exclude: Optional[frozenset] = None,
    report_id: Optional[str] = None,
) -> DualTrackResult:
    """执行一次双轨深度投研分析。"""
    result = DualTrackResult()
    run = current_research.get()
    dims: Dict[str, DimEnvelope] = run.dimensions if run is not None else {}
    _perf_t0 = time.time()
    _perf_marks: List[Tuple[str, float]] = []

    def _perf_mark(label: str) -> None:
        _perf_marks.append((label, time.time() - _perf_t0))

    # 维度子集（省钱模式）：未选维度标 skipped，不执行、不入缓存
    selected = expand_dim_selection(dims_filter)
    skipped_ids = [d for d in ACTIVE_DIM_IDS if d not in selected]
    for _d in skipped_ids:
        _emit(progress_callback, {"type": "dim_done", "dim": _d, "status": "skipped"})

    def emit_dim(dim_id: str, status: str) -> None:
        _emit(progress_callback, {"type": "dim_done", "dim": dim_id, "status": status})

    def start_dim(dim_id: str) -> None:
        if run is not None:
            run.check()
        _emit(progress_callback, {"type": "dim_start", "dim": dim_id})

    from src.deep_research_dims.dim_cache import (
        CACHEABLE_DIMS,
        load_cached_dim,
        save_cached_dim,
    )
    from src.schemas.deep_research_dims import parse_dim as _parse_dim

    context_dims = {"data", "technical", "capital", "fundamental", "sector", "six_dim", "scenarios"}

    def try_cache(dim_id: str) -> Optional[DimEnvelope]:
        """命中未过期缓存则直接载入该维度（force_refresh 时跳过）。

        issue #68：intel 缓存读取须与本次已采用行情身份核对，变价/跨观测时点/
        无行情混用一律 miss 重算；身份不足（None）不匹配任何记录。
        """
        if force_refresh or dim_id not in CACHEABLE_DIMS or dim_id in context_dims:
            return None
        identity = quote_market_identity(ctx.quote) if dim_id == "intel" else None
        payload = load_cached_dim(stock_code, dim_id, quote_identity=identity)
        if payload is None:
            return None
        try:
            dim = _parse_dim(dim_id, payload)
        except (ValidationError, ValueError, TypeError):
            return None
        _emit(
            progress_callback,
            {"type": "thinking", "step": 1, "message": f"维度「{dim_id}」命中缓存（未过期，跳过计算）"},
        )
        emit_dim(dim_id, dim.status)
        return dim

    def store_cache(dim_id: str, dim: DimEnvelope) -> None:
        """成功（非降级）的缓存类维度落盘，供同票复用。

        write_cache=False（批量桥接场景）：只读缓存不写。
        cache_exclude：按维度排除——如批量场景跳过情景维度（其叙述为空，固化后
        web 端缓存命中会拿到无叙述 payload）；可复用探索资料允许写入，
        行情派生维度每次按当前快照计算。
        issue #68：intel 保存携带本报告已采用行情身份；身份不足时不落盘
        （下次无法核验复用身份，宁重算不伪造），无行情记 absent 身份。
        """
        if not write_cache or run is not None and (run.stop_reason is not None or run.remaining() <= 0):
            return
        if cache_exclude and dim_id in cache_exclude:
            return
        if dim.status == "ok" and dim_id in CACHEABLE_DIMS and dim_id not in context_dims:
            identity = quote_market_identity(ctx.quote) if dim_id == "intel" else None
            if dim_id == "intel" and identity is None:
                logger.warning(
                    "[DualTrack] 情报维度不落缓存：行情身份不足（有价但缺来源/观测时点），无法核验复用身份"
                )
                return
            save_cached_dim(stock_code, dim_id, dim.model_dump(), quote_identity=identity)

    # ---- 阶段 0 + 前置 S2 ----
    _emit(progress_callback, {"type": "thinking", "step": 0, "message": "装配共享数据快照（行情/日线/基本面/历史）..."})
    from data_provider.mx_data_adapter import financial_refresh
    from uuid import uuid4
    refresh_marker = (stock_code, uuid4().hex) if force_refresh else None
    refresh_token = financial_refresh.set(refresh_marker) if refresh_marker else None
    try:
        if run is not None:
            run.check()
        ctx = build_shared_context(stock_code, stock_name)
        if run is not None:
            run.context = ctx
    finally:
        if refresh_token is not None:
            financial_refresh.reset(refresh_token)
    _perf_mark("stage0_context")

    _emit(progress_callback, {"type": "thinking", "step": 0, "message": "计算数据透视（均线/量比/支撑阻力）..."})
    # ---- 波次 1：探索 Agent 线程池 + 主线程纯规则 ----
    _emit(progress_callback, {"type": "thinking", "step": 1, "message": "并行执行情报/产业链探索与规则维度..."})

    if run is not None:
        run.check()
    steps_total = 0

    def _run_rule_dims() -> None:
        if "phase" in selected:
            start_dim("phase")
            phase_dim = build_phase_dim(ctx)
            dims["phase"] = phase_dim
            emit_dim("phase", phase_dim.status)
        if "history" in selected:
            start_dim("history")
            history_dim = build_history_dim(ctx)
            if history_dim.status == "ok" and not skip_narrations:
                history_dim = history_dim.model_copy(
                    update={
                        "narrative": narrate(
                            llm_adapter, "history", history_dim.model_dump(), history_dim.narrative
                        )
                    }
                )
            dims["history"] = history_dim
            emit_dim("history", history_dim.status)
        if "fundamental" in selected:
            f1_dim = try_cache("fundamental")
            if f1_dim is None:
                start_dim("fundamental")
                f1_dim = build_fundamental_dim(ctx)
                store_cache("fundamental", f1_dim)
                dims["fundamental"] = f1_dim
                emit_dim("fundamental", f1_dim.status)
            else:
                dims["fundamental"] = f1_dim

    def _build_data_dim() -> Optional["DataDim | DimEnvelope"]:
        """S2 数据透视：缓存优先；fresh 时 LLM 叙述（与探索 Agent 并行，叙述耗时隐藏）。

        返回类型实际可能是 ``DimEnvelope``（缓存命中时）或 ``DataDim``（fresh 时）。
        类型注解用 Union 让静态检查通过；运行时 isinstance 校验放在调用点。
        """
        if "data" not in selected:
            return None
        dim = try_cache("data")
        if dim is None:
            start_dim("data")
            dim = build_data_dim(ctx)
            if dim.status == "ok" and not skip_narrations:
                dim = dim.model_copy(
                    update={
                        "narrative": narrate(
                            llm_adapter, "data", dim.model_dump(), dim.narrative
                        )
                    }
                )
            store_cache("data", dim)
            dims["data"] = dim
            emit_dim("data", dim.status)
        else:
            dims["data"] = dim
        return dim

    # ---- 波次 1：八大研究员并行（5 线程，全局 LLM 信号量限流）+ 主线程规则维度 ----
    from src.deep_research.researchers import REGISTRY, RUNNER_NAMES, researcher_dim_ids

    active_researchers = [
        (d, globals()[RUNNER_NAMES[d]]) for d in researcher_dim_ids if d in selected
    ]
    if active_researchers:
        def run_researcher(runner: Callable[..., Dict[str, Any]], dim_id: str) -> Dict[str, Any]:
            token = financial_refresh.set(refresh_marker) if refresh_marker else None
            dim_token = research_dimension.set(dim_id)
            try:
                if run is not None:
                    run.check()
                start_dim(dim_id)
                adapter = llm_adapter.new_exploration() if run and run.model_route else llm_adapter
                return runner(stock_code, stock_name, adapter, progress_callback, explore_max_steps, **({"research": ctx.fundamental.get("research")} if dim_id == "business" else {}))
            finally:
                research_dimension.reset(dim_token)
                if token is not None:
                    financial_refresh.reset(token)

        def collect_researcher(fut: Future[Dict[str, Any]], dim_id: str) -> None:
            nonlocal steps_total
            research = dict(ctx.fundamental.get("research") or {})
            try:
                out = run.wait_for(fut) if run is not None else fut.result(timeout=600)
                research.update(out.get("vendor_research") or {})
                if out.get("ok"):
                    if dim_id == "intel":
                        dim, used = _parse_intel(out["data"], int(out.get("steps") or 0))
                    elif dim_id == "supply_chain":
                        dim, used = _parse_supply_chain(out["data"], int(out.get("steps") or 0))
                    else:
                        dim, used = REGISTRY[dim_id].parser(out["data"], int(out.get("steps") or 0))
                    dims[dim_id] = dim
                    store_cache(dim_id, dim)
                    steps_total += used
                else:
                    dims[dim_id] = DIM_MODELS[dim_id](
                        status="degraded", degraded_reason=str(out.get("error"))
                    )
            except Exception as exc:  # noqa: BLE001
                dims[dim_id] = DIM_MODELS[dim_id](
                    status="degraded", degraded_reason=f"研究员异常: {exc}"
                )
            if run is not None:
                research.update(run.vendor_research.get(dim_id, {}))
            dims[dim_id] = restore_vendor_facts(dim_id, dims[dim_id], research)
            if run is not None and (run.evidence.get(dim_id) or run.facts.get(dim_id)):
                from src.schemas.deep_research_dims import parse_dim
                payload = dims[dim_id].model_dump()
                payload["retained_evidence"] = list(run.evidence.get(dim_id, []))
                payload["retained_facts"] = list(run.facts.get(dim_id, []))
                dims[dim_id] = parse_dim(dim_id, payload)
            emit_dim(dim_id, dims[dim_id].status)

        pool = ThreadPoolExecutor(max_workers=5)
        futures: Dict[Future[Dict[str, Any]], str] = {}
        try:
            for dim_id, runner in active_researchers:
                cached = try_cache(dim_id)
                if cached is not None:
                    dims[dim_id] = cached
                    continue
                _emit(progress_callback, {"type": "dim_queued", "dim": dim_id})
                futures[
                    pool.submit(
                        copy_context().run, run_researcher, runner, dim_id,
                    )
                ] = dim_id
            if run is not None:
                for future in futures:
                    run.track(future)

            data_dim = _build_data_dim()
            _run_rule_dims()

            for fut, dim_id in futures.items():
                collect_researcher(fut, dim_id)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            # Preserve work already complete before freezing an interrupted report.
            for fut, dim_id in futures.items():
                if dim_id not in dims and fut.done() and not fut.cancelled():
                    collect_researcher(fut, dim_id)
    else:
        data_dim = _build_data_dim()
        _run_rule_dims()

    if run is not None:
        run.check()
    _perf_mark("wave1_done")
    _reconcile_shared_history(ctx, dims)

    # ---- 波次 2：F2 板块（带产业链定位文本）→ L1 六维 v2 → L2 贝叶斯 ----
    if "sector" in selected:
        f2_dim = try_cache("sector")
        if f2_dim is None:
            start_dim("sector")
            sc_model = getattr(dims.get("supply_chain"), "supply_chain", None)
            f2_dim = build_sector_dim(
                ctx, str(getattr(sc_model, "company_position", "") or "") or None
            )
            store_cache("sector", f2_dim)
            dims["sector"] = f2_dim
            emit_dim("sector", f2_dim.status)
        else:
            dims["sector"] = f2_dim

    if "six_dim" in selected:
        six_dim = try_cache("six_dim")
        if six_dim is None:
            start_dim("six_dim")
            six_dim = build_six_dim(
                ctx,
                (data_dim.model_dump() if data_dim else {}),
                llm_adapter,
                (dims.get("fundamental").model_dump() if "fundamental" in dims else None),
                (dims.get("sector").model_dump() if "sector" in dims else None),
                (dims.get("intel").model_dump() if "intel" in dims else None),
                (dims.get("technical").model_dump() if "technical" in dims else None),
                (dims.get("capital").model_dump() if "capital" in dims else None),
                (dims.get("sentiment").model_dump() if "sentiment" in dims else None),
            )
            store_cache("six_dim", six_dim)
            dims["six_dim"] = six_dim
            emit_dim("six_dim", six_dim.status)
        else:
            dims["six_dim"] = six_dim

    if "bayesian" in selected:
        _emit(progress_callback, {"type": "thinking", "step": 2, "message": "贝叶斯证据链计算（LR 标定 + 行业基率锚点 + 后验更新）..."})
        from src.deep_research_dims.industry_base_rate import lookup_base_rate

        sc_model = getattr(dims.get("supply_chain"), "supply_chain", None)
        hint_text = " ".join(
            part
            for part in (
                str(ctx.fundamental.get("industry_hint") or ""),
                str(getattr(sc_model, "company_position", "") or ""),
                stock_name,
            )
            if part
        )
        market_implied_p, market_implied_basis = lookup_base_rate(hint_text)
        evidence_dicts = [
            e.model_dump() for e in getattr(dims.get("intel"), "evidence_items", [])
        ]
        start_dim("bayesian")
        bayesian_dim = build_bayesian_dim(
            dims["six_dim"].model_dump(),
            evidence_dicts,
            market_implied_p=market_implied_p,
            market_implied_basis=market_implied_basis,
        )
        dims["bayesian"] = bayesian_dim
        emit_dim("bayesian", bayesian_dim.status)

    if run is not None:
        run.check()
    _perf_mark("wave2_done")

    # ---- 波次 3：L5 → L3 → S4 → S1 ----
    _emit(progress_callback, {"type": "thinking", "step": 3, "message": "合成情景/结论/计划/信号（规则 + 护栏）..."})
    current_price = ctx.quote.get("price")

    scenarios_from_cache = False
    scenarios_dim = None
    if "scenarios" in selected:
        scenarios_dim = try_cache("scenarios")
        if scenarios_dim is None:
            start_dim("scenarios")
            # issue #64 §2.2：接入同报告已有证据（规则装配），支撑合法非估值分支；
            # 缓存/无证据时传 None 语义不变。
            scenarios_dim = build_scenarios_dim(
                ctx,
                float(current_price) if isinstance(current_price, (int, float)) else None,
                _qualitative_evidence_pack(dims),
                llm_adapter,
            )
        else:
            scenarios_from_cache = True
        dims["scenarios"] = scenarios_dim  # 先行入册，供 plan/signal 构建读取

    conclusion_dim = None
    if "conclusion" in selected:
        start_dim("conclusion")
        conclusion_dim = build_conclusion_dim(
            ctx,
            dims["six_dim"].model_dump(),
            dims["bayesian"].model_dump(),
            scenarios_dim.model_dump() if scenarios_dim else {},
        )
        dims["conclusion"] = conclusion_dim
        emit_dim("conclusion", conclusion_dim.status)

    plan_dim = None
    if "plan" in selected:
        position_suggestion = (
            getattr(dims["bayesian"].bayesian, "position_suggestion", None) or "观察"
        )
        start_dim("plan")
        plan_dim = build_plan_dim(ctx, dims["data"].model_dump(), position_suggestion)
        dims["plan"] = plan_dim
        emit_dim("plan", plan_dim.status)

    signal_dim = None
    if "signal" in selected:
        start_dim("signal")
        signal_dim = build_signal_dim(
            ctx,
            dims["conclusion"].model_dump(),
            dims["scenarios"].model_dump(),
        )
        dims["signal"] = signal_dim
        emit_dim("signal", signal_dim.status)

    if scenarios_dim is not None and not scenarios_from_cache:
        store_cache("scenarios", scenarios_dim)
        emit_dim("scenarios", scenarios_dim.status)
    if conclusion_dim is not None:
        dims["conclusion"] = conclusion_dim
    if plan_dim is not None:
        dims["plan"] = plan_dim
    if signal_dim is not None:
        dims["signal"] = signal_dim

    # 未选维度（省钱模式）补 skipped 占位，供成文与契约一致
    for _dim_id in skipped_ids:
        if _dim_id not in dims:
            dims[_dim_id] = DIM_MODELS[_dim_id](
                status="skipped", degraded_reason="省钱模式未选择该维度"
            )

    _perf_mark("wave3_done")

    if run is not None:
        run.check()
    # ---- 护栏层（override 后叙述修订 + 契约重解析）----
    payloads = {d: m.model_dump() for d, m in dims.items()}
    events, adjusted = apply_guardrails(payloads)
    result.guardrail_events = events
    from src.deep_research_dims.guardrail import append_override_note
    from src.schemas.deep_research_dims import parse_dim

    # A3 修复：结论行动/信号评级被 override 时，叙述字段追加修订说明，避免与旧结论矛盾
    old_conclusion_action = str(
        ((payloads.get("conclusion") or {}).get("conclusion") or {}).get("action") or ""
    )
    new_conclusion_action = str(
        ((adjusted.get("conclusion") or {}).get("conclusion") or {}).get("action") or ""
    )
    if new_conclusion_action and new_conclusion_action != old_conclusion_action:
        adjusted["conclusion"] = append_override_note(
            adjusted.get("conclusion") or {}, "行动", old_conclusion_action, new_conclusion_action
        )
    old_rating = str((payloads.get("signal") or {}).get("rating") or "")
    new_rating = str((adjusted.get("signal") or {}).get("rating") or "")
    if new_rating and new_rating != old_rating:
        adjusted["signal"] = append_override_note(
            adjusted.get("signal") or {}, "评级", old_rating, new_rating
        )

    final_dims: Dict[str, DimEnvelope] = {}
    for dim_id, payload in adjusted.items():
        try:
            final_dims[dim_id] = parse_dim(dim_id, payload)
        except (ValidationError, ValueError) as exc:
            logger.warning("[DualTrack] 护栏后契约重解析失败 %s: %s", dim_id, exc)
            final_dims[dim_id] = dims[dim_id]
    dims = final_dims

    _perf_mark("guardrail_done")

    if run is not None:
        run.check()
    # ---- 终读结论（需求 3：通读报告级总结；数字注入式，批量/无 LLM 时回退空串）----
    final_conclusion = ""
    if not skip_narrations and llm_adapter is not None:
        final_conclusion = _generate_final_conclusion(
            llm_adapter, stock_name, stock_code, dims, events
        )
    result.final_conclusion = final_conclusion

    # ---- 经理终稿（研报体 v2：观点式标题 + 内容概括 + 分节叙事；3 波独立容错）----
    manager_writeup: Dict[str, Any] = {}
    if not skip_narrations and llm_adapter is not None:
        try:
            from src.deep_research_dims.manager_writeup import generate_manager_writeup

            manager_writeup = generate_manager_writeup(
                llm_adapter, stock_name, stock_code, dims, events
            )
        except Exception as exc:  # noqa: BLE001 - 终稿失败只降级
            logger.warning("[DualTrack] 经理终稿生成失败: %s", exc)
    result.manager_writeup = manager_writeup

    # ---- 三专项关联（issue #124/#125：终读/终稿之后——主研关键成果先落地，
    #      各专项在剩余预算减收尾余量内以独立身份顺序执行，前一项的预算消耗
    #      经父 run 截止自然收紧后两项上限）----
    # 准入唯一判定见 _fund_specialty_admitted（生产与测试共用，三专项同一
    # 准入）；取消/预算边界由 run.check() 先行收敛——停止后不派发，冻结路径
    # 接管（中断报告经 run 快照如实呈现已采纳的专项状态）。已完成的终读结论
    # 与经理终稿先冻结进 run 快照：专项期间取消成文中断时，局部变量经快照进
    # 冻结报告——只保留已实际完成的结论，不重算、不接受晚到专项。
    if run is not None:
        run.adopt_interrupted_writeup(final_conclusion, manager_writeup)
    fund_specialty: Optional[Dict[str, Any]] = None
    financial_specialty: Optional[Dict[str, Any]] = None
    sector_specialty: Optional[Dict[str, Any]] = None
    if _fund_specialty_admitted(report_id, dims_filter):
        # 取消沿调用栈向上（冻结路径接管）；无状态专项的「未启动」缺口统一
        # 在最终中断路径补登（``run_dual_track`` 的 ResearchStopped 处理）。
        fund_specialty = _link_specialty("fund", stock_code, stock_name, force_refresh, run)
        financial_specialty = _link_specialty("financial", stock_code, stock_name, force_refresh, run)
        sector_specialty = _link_specialty("sector", stock_code, stock_name, force_refresh, run)

    # ---- 成文 ----
    _emit(progress_callback, {"type": "thinking", "step": 4, "message": "生成双轨投研报告（模板直灌）..."})
    # 成文前按 run 实际需求状态对齐未满足扩窗注记（波次内被一致采纳满足的清除）。
    from src.deep_research_dims.context import sync_unmet_history_notes

    sync_unmet_history_notes(ctx)
    view = build_view(
        stock_name, stock_code, ctx.as_of, ctx.limitations, dims, events,
        report_id=report_id or "",
        final_conclusion=final_conclusion,
        manager=manager_writeup,
        # 阶段 0 已采用行情价原值透传（视图内同一 valid_quote_price 谓词判定）：
        # 首屏现价/价差的唯一事实来源，不以历史回退收盘冒充现价。
        adopted_quote_price=ctx.quote.get("price"),
        fund_specialty=fund_specialty,
        financial_specialty=financial_specialty,
        sector_specialty=sector_specialty,
    )
    markdown = render_markdown(view)
    missing = validate_structure(markdown)
    if missing:
        markdown = (
            f"> ⚠️ 报告结构不完整，缺失章节：{', '.join(missing)}\n\n" + markdown
        )

    executed = [d for d, m in dims.items() if m.status != "skipped"]
    degraded = [d for d, m in dims.items() if m.status == "degraded"]
    ok_count = len(executed) - len(degraded)
    valid = _has_useful_data(dims)
    status = "success" if not degraded else "partial" if valid else "failed"

    if status == "success" and run.model_route:
        # A JSON repair supersedes the preceding parse failure in the same
        # exploration. Text stages can fall back to template prose independently.
        outcomes = {
            (a.entry, a.dim, "" if a.entry == ENTRY_AGENT else a.purpose): a.status
            for a in run.attempts
        }
        if any(outcome != STATUS_OK for outcome in outcomes.values()):
            status = "partial" if valid else "failed"
    result.success = status != "failed" and bool(markdown.strip())
    result.status = status
    result.markdown = markdown
    result.dims = dims
    result.dims_payload = {d: m.model_dump(mode="json") for d, m in dims.items()}
    result.total_steps = steps_total
    result.provider = ""
    result.error = None if result.success else "维度降级过多，报告不可用"
    result.usage = summarize_attempts(
        run.attempts,
        origin_run_id=run.run_id if run is not None else None,
        origin_report_id=report_id,
    )
    result.usage["attempt_records"] = attempts_detail(run.attempts)
    result.total_tokens = known_total_tokens(result.usage)
    _write_reflection_journals(
        stock_code, stock_name, dims, report_id, write_cache
    )
    _perf_mark("render_done")
    _perf_summary = " ".join(
        f"{name}={t:.1f}s" for name, t in _perf_marks
    )
    logger.info(
        "[DualTrack][perf] total=%.1fs stages: %s", time.time() - _perf_t0, _perf_summary
    )
    return result


def _fund_specialty_admitted(report_id: Optional[str], dims_filter: Optional[set]) -> bool:
    """专项准入唯一判定（生产与测试共用，issue #124 审查收敛）。

    只在正常保存的完整双轨报告上下文内进专项：``report_id`` 由正常落库路径
    传入（web 深研生成路径）——基准脚本、长线批量桥接、旧引擎等无 report_id
    的调用一律不进（其 dims 集合恰好等于全集也不豁免）。范围沿用报告级日
    缓存（``_date_key``）同一谓词：按未展开依赖的请求范围解析（None/空/显式
    全集为全量）。
    """
    if not report_id:
        return False
    from src.schemas.deep_research_dims import resolve_dim_selection

    resolved = resolve_dim_selection(set(dims_filter) if dims_filter else None)
    return resolved is None or resolved == set(ACTIVE_DIM_IDS)


# 深研联动专项的有界等待线程池（issue #125 复审）：进程级共享、不在请求
# 路径上 shutdown/join——专项在窗口内等待，超时后线程独立收尾（存档按独立
# 入口规则保留），主报告按专项截止退让、不被慢专项挡住主稿收尾。
_SPECIALTY_LINK_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="specialty-link")


def _link_specialty(
    kind: str, stock_code: str, stock_name: str, force_refresh: bool, run: Optional[ResearchRun],
) -> Dict[str, Any]:
    """关联同股一个专项（issue #124/#125：fund/financial/sector 共用边界）。

    复用/生成/取消边界全部收敛在各自 ``ensure_specialty_for_deep_research``；
    执行经 ``ResearchRun.wait_for`` 有界等待——专项窗口（父截止减收尾余量）
    到期即退让：主报告继续成文，专项线程沿已有限制（request_deadline/父
    取消回调）独立收尾，晚到存档仅按独立档案规则出现。ResearchStopped 不
    吞（专项执行给主研留收尾，冻结路径接管）；其余单项失败不拖垮主报告
    交付。返回状态采纳进 run（锁内首次采纳），中断报告经快照如实呈现；
    晚到结果不替换已采纳状态。
    """
    from concurrent.futures import Future  # noqa: F401 - 类型标注用途
    from src.core.research_run import (
        SPECIALTY_CLOSING_RESERVE_SECONDS,
        FutureTimeout,
        ResearchStopped,
    )
    from src.services.financial_analysis_service import (
        ensure_specialty_for_deep_research as _ensure_financial,
    )
    from src.services.fundamentals_service import (
        ensure_specialty_for_deep_research as _ensure_fund,
    )
    from src.services.sector_analysis_service import (
        ensure_specialty_for_deep_research as _ensure_sector,
    )

    label = {"fund": "基本面", "financial": "财务", "sector": "板块"}[kind]
    ensures: Dict[str, Callable[..., Dict[str, Any]]] = {
        "fund": _ensure_fund, "financial": _ensure_financial, "sector": _ensure_sector,
    }
    ensure = ensures[kind]
    # 板块 v2 无同日去重（每次生成都是新存档），force_refresh 无语义不透传；
    # 基本面/财务沿用各自同日复用规则，深研强刷时重新生成。
    kwargs: Dict[str, Any] = {} if kind == "sector" else {"force_refresh": force_refresh}
    if run is not None:
        run.check()  # 取消/预算边界：停止后不派发，冻结路径接管
        # 专项窗口（父截止减收尾余量）耗尽即退让，零预算不入队（避免池积压
        # 过期任务）。
        window = max(0.0, run.remaining() - SPECIALTY_CLOSING_RESERVE_SECONDS)
        if window <= 0:
            gap = {"status": "not_generated", "reason": f"剩余预算优先保留主研收尾，{label}专项未启动"}
            run.record_specialty_gap(kind, gap)
            return gap
        # 与研究员同款：copy_context 携带原有请求截止上下文进线程（ensure 的
        # 独立身份 scope 在线程内局部清除深研身份），future 经 run.track 登记
        # 在途——父 run clean/取消与下一轮同键研究不误判，完成自动退出跟踪。
        ensure_future = _SPECIALTY_LINK_EXECUTOR.submit(
            copy_context().run, ensure, stock_code, stock_name, run=run, **kwargs
        )
        run.track(ensure_future)

        def _log_unconsumed(finished: "Future") -> None:
            if finished.cancelled():
                return  # 窗口退让/取消时主动放弃的未开始任务不记异常
            exc = finished.exception()
            if exc is not None and not isinstance(exc, ResearchStopped):
                logger.warning("[DualTrack] %s专项晚到收尾异常: %s", label, exc)

        ensure_future.add_done_callback(_log_unconsumed)
        status: Dict[str, Any]
        try:
            status = dict(run.wait_for(ensure_future, timeout=window))
        except ResearchStopped:
            # ResearchStopped 是 TimeoutError 子类，必须先于窗口超时匹配：
            # 专项线程内的父停止不是预算耗尽。已尝试而未采纳（issue #125
            # 复审）：冻结报告经 run 快照如实呈现「未生成」缺口（#123）。
            ensure_future.cancel()
            run.record_specialty_gap(kind, {
                "status": "not_generated",
                "reason": f"研究已停止，{label}专项未完成，可在{label}分析模块单独生成",
            })
            raise  # 主研收尾：停止沿冻结路径成文，不伪装成正常交付
        except FutureTimeout:
            # 专项窗口退让（issue #125 复审）：先返回主报告；未开始的 future
            # cancel，已在途的沿已有限制（request_deadline/父取消回调）独立
            # 收尾，存档按独立档案规则保留；冻结报告经 gap 如实呈现「未生成」
            # （#123）。
            ensure_future.cancel()
            gap = {"status": "not_generated", "reason": f"{label}专项预算超时，未生成"}
            run.record_specialty_gap(kind, gap)
            logger.warning("[DualTrack] %s专项窗口退让，主报告继续成文", label)
            return gap
        except Exception as exc:  # noqa: BLE001 - 单项失败不拖垮主报告
            logger.warning("[DualTrack] %s专项关联失败: %s", label, exc)
            status = {"status": "not_generated", "reason": f"{label}专项生成或存档失败"}
        # 采纳口按专项窗口复核（issue #125 定点复审）：``wait_for`` 先查
        # future.done()——正文校验刚过专项截止、编排轮询尚未醒时返回值可能
        # 越过边界（板块自身期限也在父窗口内）。窗口耗尽等价于 run 剩余已
        # 进收尾余量（window = remaining - 收尾余量的同一专项绝对截止）——
        # 用 run 自身时钟复核，已完成的越界结果同样不采纳；已发布主稿与
        # 在途跟踪不受影响。
        if run.remaining() <= SPECIALTY_CLOSING_RESERVE_SECONDS:
            ensure_future.cancel()  # 已完成则 no-op
            gap = {"status": "not_generated", "reason": f"{label}专项预算超时，未生成"}
            run.record_specialty_gap(kind, gap)
            logger.warning("[DualTrack] %s专项结果晚于专项截止，本轮不采纳", label)
            return gap
    else:
        # 无父预算上下文（非深研直调路径）：保持同步调用，行为不变。
        try:
            status = ensure(stock_code, stock_name, run=run, **kwargs)
        except Exception as exc:  # noqa: BLE001 - 单项失败不拖垮主报告
            logger.warning("[DualTrack] %s专项关联失败: %s", label, exc)
            status = {"status": "not_generated", "reason": f"{label}专项生成或存档失败"}
    if run is not None:
        # 锁内拒绝（采纳前已取消/终态/预算耗尽）→ 本轮不采纳（晚到不关联）：
        # 主报告如实显示未采纳；专项存档本身保留（独立入口可正常复用）。
        adopted = run.adopt_specialty(kind, status)
        if adopted is None:
            if status.get("status") in ("linked", "generated"):
                # 确有存档/复用结果的晚到：本轮不采纳（独立入口可正常复用）
                reason = f"研究已停止，专项完成但未及采纳，可在{label}分析模块查看"
                status = {"status": "not_generated", "reason": reason}
            else:
                # not_generated：保留原本具体失败/停止原因，不冒充「未及采纳」
                status = dict(status)
            run.record_specialty_gap(kind, status)  # 首次写入语义：已登记缺口不覆盖
        else:
            status = dict(adopted)
    return status


def _qualitative_evidence_pack(dims: Dict[str, DimEnvelope]) -> Dict[str, Any]:
    """非估值模式的同报告证据包（issue #64 §2.2，规则装配，零新增模型轮次）。

    只从本报告**已完成（status=ok）**的维度提取实际内容（根因/业务画像/事件
    日历/风险提示/资金与技术观察），承载进情景维度的现有 narrative/catalysts/
    risks 字段；降级维度的残留载荷不作为合格证据。无可用研究时返回空包，
    情景维度按真实缺口降级。
    """
    pack: Dict[str, Any] = {}
    # 核心 gate（R7 最短收敛）：fundamental/capital 两个核心研究任一未正常完成
    # 时，非估值证据不充分——返回空包，情景维度按真实缺口降级。
    # issue #73：F1 整维 gate 的唯一例外**仅限获准的 iFinD 主源深研策略**——F1
    # 不完整只来自 PE/PB 估值输入（四个非估值评分输入为实际 iFinD 合格读数、
    # 无资产负债等非估值缺口，谓词见 nonvaluation_financial_inputs_ok）时，已
    # 采纳财务证据不因可选估值缺口整体作废；F1 自身保持 degraded 并列明真实
    # 缺口。Choice 主源（含 ifind 关闭）与 legacy 策略不适用豁免，维持基线整维
    # gate 行为；资金 gate 不变，核心字段缺失/证据空壳仍不放行。
    from src.config import get_config as _get_pack_config
    _policy = _get_pack_config()
    ifind_primary_deep_policy = (
        _policy.data_source_profile == "choice"
        and _policy.financial_primary_source == "ifind"
        and _policy.enable_ifind_mcp
    )
    for core in ("fundamental", "capital"):
        core_dim = dims.get(core)
        if core_dim is None or core_dim.status != "ok":
            if core == "fundamental" and ifind_primary_deep_policy and nonvaluation_financial_inputs_ok(core_dim):
                continue
            return {}
    intel = dims.get("intel")
    intel_ok = intel is not None and intel.status == "ok"
    root_cause = getattr(intel, "root_cause", None) if intel_ok else None
    if root_cause is not None and str(getattr(root_cause, "event", "") or "").strip():
        pack["industry_space"] = (
            f"盘面根因：{getattr(root_cause, 'event', '') or '未提取'}；"
            f"机制：{getattr(root_cause, 'mechanism', '') or '未提取'}；"
            f"量级：{getattr(root_cause, 'magnitude', '') or '未评估'}"
        )
    business = dims.get("business")
    if business is not None and business.status == "ok" and str(getattr(business, "narrative", "") or "").strip():
        pack["competitive_evolution"] = str(business.narrative)[:400]
    catalysts: List[str] = []
    for item in ((getattr(intel, "event_calendar", None) or []) if intel_ok else [])[:5]:
        label = str(getattr(item, "event", "") or "").strip()
        if label:
            catalysts.append(f"{label}（{getattr(item, 'date', '') or '日期未知'}）")
    if catalysts:
        pack["catalysts"] = catalysts
    risks: List[str] = [
        str(risk).strip()
        for risk in (
            (getattr(getattr(intel, "intelligence", None), "risk_alerts", None) or [])[:5]
            if intel_ok
            else []
        )
        if str(risk).strip()
    ]
    for dim_id, label in (("capital", "资金面"), ("technical", "技术面")):
        dim = dims.get(dim_id)
        if dim is not None and dim.status == "ok" and str(getattr(dim, "narrative", "") or "").strip():
            risks.append(f"{label}观察：{str(dim.narrative)[:160]}")
    if risks:
        pack["risks"] = risks
    return pack


def _reconcile_shared_history(ctx: SharedContext, dims: dict[str, Any]) -> None:
    """Adopt a same-session history published during this run before dependent dims."""
    from src.deep_research_dims.context import (
        HISTORY_FAILED_NOTE_PREFIX,
        HISTORY_MISSING_NOTE,
        STAGE_TIMEOUT_NOTE_SUFFIX,
        sync_unmet_history_notes,
    )
    from src.services.history_loader import adopt_published_history

    if not adopt_published_history(ctx):
        return
    # Adoption only resolves the history notes; quote/chip timeout notes stay.
    history_note = f"history {STAGE_TIMEOUT_NOTE_SUFFIX}"
    ctx.limitations[:] = [
        note for note in ctx.limitations
        if not (note.startswith(history_note) or note.startswith(HISTORY_MISSING_NOTE) or note.startswith(HISTORY_FAILED_NOTE_PREFIX))
    ]
    # 换源/重叠冲突的未满足扩窗按 run 实际需求状态对齐：仍未满足的拒绝注记
    # 在复用保留帧的同时如实保留（PR87 R12），已被一致采纳满足的不残留。
    sync_unmet_history_notes(ctx)
    data = dims.get("data")
    if data is not None and data.status == "degraded":
        dims["data"] = build_data_dim(ctx)


def _has_useful_data(dims: dict[str, Any]) -> bool:
    """Use the same acquired-data criterion for normal and interrupted reports."""
    for dim in dims.values():
        if dim.status == "skipped":
            continue
        if dim.status == "ok" or dim.retained_evidence or dim.retained_facts:
            return True
        # 已验证供应商概念名（issue #51）是已取得事实：足以让部分报告成文留存，
        # 不抬升任何评分或投资结论；仅有错误码、无概念名不算可用数据。
        if getattr(getattr(dim, "concept_membership", None), "concepts", None):
            return True
        if any(getattr(dim, field, None) for field in ("business_model", "main_products")):
            return True
        if any(getattr(getattr(dim, field, None), "items", []) for field in ("product_segments",)):
            return True
        # B6（规格 §1）：业务画像叙述中留存的公司原始事实（控制人/带报告期股东
        # 名单）是已取得事实——足以让部分报告成文留存，不抬升评分或结论。
        # issue #73：来源按块内实际 source 标注（Choice/iFinD 同语义）。
        if "原始字段留存，未核实控制链" in str(getattr(dim, "narrative", "") or ""):
            return True
    financial = dims.get("fundamental")
    if financial is None or financial.status == "skipped":
        return False
    return bool(
        financial.data_quality and financial.data_quality.obtained_count > 0
        or any(field.reading is not None for field in financial.financial_snapshot.values())
        or financial.valuation_detail.get("market_cap") is not None
        or financial.financial_safety.get("leverage") is not None
    )


def restore_vendor_facts(dim_id: str, dim: DimEnvelope, research: dict[str, Any]) -> DimEnvelope:
    """Restore only supplier fields after failed research, keeping strict validation.

    B6（规格 §1）：阶段0已取得的公司原始事实（控制人、带报告期十大股东名单）
    在中断/失败路径同样随业务画像资料区留存——与正常路径同一最小投影，不新取
    数、不推断控制链、不评分。
    """
    from src.schemas.deep_research_dims import parse_dim
    from src.core.research_run import research_field_date, vendor_source_label
    if dim_id != "business" or dim.status == "ok":
        return dim
    payload = dim.model_dump()
    company = research.get("company") or {}
    _label = vendor_source_label(research)
    if dim_id == "business":
        for field, key in (("business_model", "MAINBUSINESS"), ("main_products", "MAINPRODUCT")):
            if company.get(key):
                payload[field] = {"value": company[key], "source": f"{_label} {key}，截至 {research_field_date(research, company, key)}"}
        if research.get("product_segments"):
            payload["product_segments"] = research["product_segments"]
        fact_parts = []
        if company.get("AHOLDER"):
            fact_parts.append(
                f"实际控制人（{_label} 原始字段，截至 {research_field_date(research, company, 'AHOLDER')}）：{company['AHOLDER']}"
            )
        holders = research.get("holders") or {}
        holder_names = holders.get("HOLDNAMER")
        if isinstance(holder_names, str) and holder_names.strip():
            names = "；".join(name.strip() for name in holder_names.split(";") if name.strip())
            fact_parts.append(
                f"十大股东名单（{_label} 原始字段，报告期 {holders.get('period') or '未标注'}）：{names}"
            )
        if fact_parts:
            payload["narrative"] = (
                str(payload.get("narrative") or "").rstrip()
                + f"\n\n公司资料（{_label} 原始字段留存，未核实控制链）："
                + "；".join(fact_parts)
                + "。"
            )
    try:
        return parse_dim(dim_id, payload)
    except (ValidationError, ValueError, TypeError) as exc:
        logger.warning("Retained vendor evidence did not pass %s contract: %s", dim_id, type(exc).__name__)
    return dim


def _interrupted_result(run: ResearchRun, stock_code: str, stock_name: str, selected: set[str], report_id: str | None) -> DualTrackResult:
    """Freeze completed results and render without starting any new model/tool work."""
    from datetime import datetime
    from src.schemas.deep_research_dims import parse_dim
    dims = dict(run.dimensions)
    ctx = run.context or SharedContext(stock_code, stock_name, datetime.now().isoformat(timespec="seconds"))
    # Stage zero can have facts even if cancellation preceded rule dimension assembly.
    if "fundamental" in selected and "fundamental" not in dims:
        dims["fundamental"] = build_fundamental_dim(ctx).model_copy(update={"status": "degraded", "degraded_reason": run.reason_text})
    if "data" in selected and "data" not in dims:
        from src.core.research_run import retained_tool_facts
        facts = retained_tool_facts("get_realtime_quote", ctx.quote)
        facts += retained_tool_facts("get_daily_history", {"data": ctx.history})
        # 中断报告同样保留阶段 0 已取得的概念归属（issue #51）；已采用的
        # 日线窗口经同一规范投影携带来源/口径/实际截止（issue #86），不重取。
        dims["data"] = DIM_MODELS["data"](
            status="degraded",
            degraded_reason=run.reason_text,
            retained_facts=facts,
            concept_membership=adopt_concept_membership(ctx),
            **daily_provenance(ctx),
        )
    if "capital" in selected:
        # issue #71：取消早于资金研究员启动时，阶段 0 早批已取得的合格资金块
        # （manager 侧已登记进 ctx）同样随中断报告留存——零新增出站，只做既有
        # tool-result 投影 + 标量抽取，不重跑资格门、不触发跨源验证。
        # 已取得的合格市值标量（ctx.field_meta 既有 get_stock_info 记录）同理
        # 留存：资格/来源/实际日期/单位币种原样随行，不因缺资金块或已有降级
        # 资金维度而丢失；此处只做中断组装内的局部投影，不改冻结的 ctx/run。
        from src.core.research_run import retained_tool_facts
        fundamental = (getattr(ctx, "fundamental", None) or {})
        same_security = getattr(ctx, "stock_code", None) == stock_code
        capital_facts: list[dict[str, str]] = []
        flow_block = fundamental.get("capital_flow")
        if isinstance(flow_block, dict) and same_security and flow_block.get("data", {}).get("stock_flow"):
            from src.agent.tools.data_tools import _capital_flow_tool_result
            capital_facts = retained_tool_facts("get_capital_flow", _capital_flow_tool_result(stock_code, flow_block))
        cap_meta = fundamental.get("field_meta") or {}
        cap_records = {}
        for key in ("total_mv", "circ_mv"):
            record = cap_meta.get(key)
            if isinstance(record, dict) and record.get("value") is not None \
                    and record.get("rule_eligible") and not record.get("normalization_error"):
                cap_records[key] = record
        if cap_records and same_security:
            capital_facts += retained_tool_facts(
                "get_stock_info",
                {**{key: record["value"] for key, record in cap_records.items()}, "field_meta": cap_records},
            )
        if capital_facts:
            if "capital" not in dims:
                dims["capital"] = DIM_MODELS["capital"](
                    status="degraded",
                    degraded_reason=run.reason_text,
                    retained_facts=capital_facts,
                )
            else:
                # 已有资金维度（研究员半程被停）：本地追加/去重同源事实，
                # 不改动 run.dimensions 里的冻结模型实例。
                payload = dims["capital"].model_dump()
                existing_facts = payload.get("retained_facts") or []
                payload["retained_facts"] = [
                    *existing_facts,
                    *(fact for fact in capital_facts if fact not in existing_facts),
                ][-30:]
                dims["capital"] = parse_dim("capital", payload)
    if "sector" in selected and "sector" not in dims:
        # issue #71：取消前已取得的正式 iFinD 行业随中断报告留存——复用既有纯
        # sector 构建器投影（真实来源/级别/截止日期，分类版本未回显按未知），
        # 仅状态改降级；无行业提示时维持 generic 降级，不编造行业或评分。
        sector_dim = build_sector_dim(ctx)
        if sector_dim.sector_hint:
            dims["sector"] = sector_dim.model_copy(update={"status": "degraded", "degraded_reason": run.reason_text})
    for dim_id in ACTIVE_DIM_IDS:
        if dim_id not in dims:
            dims[dim_id] = DIM_MODELS[dim_id](
                status="degraded" if dim_id in selected else "skipped",
                degraded_reason=run.reason_text if dim_id in selected else "本次分析范围未选择",
                retained_evidence=run.evidence.get(dim_id, []),
                retained_facts=run.facts.get(dim_id, []),
            )
        elif dim_id in selected and (run.evidence.get(dim_id) or run.facts.get(dim_id)):
            payload = dims[dim_id].model_dump()
            payload["retained_evidence"] = run.evidence.get(dim_id, [])
            existing_facts = payload.get("retained_facts", [])
            payload["retained_facts"] = [
                *existing_facts,
                *(fact for fact in run.facts.get(dim_id, []) if fact not in existing_facts),
            ][-30:]
            dims[dim_id] = parse_dim(dim_id, payload)
    for dim_id in selected & {"business"}:
        research = {**(ctx.fundamental.get("research") or {}), **run.vendor_research.get(dim_id, {})}
        dims[dim_id] = restore_vendor_facts(dim_id, dims[dim_id], research)
    events, adjusted = apply_guardrails({key: value.model_dump() for key, value in dims.items()})
    dims = {key: parse_dim(key, value) for key, value in adjusted.items()}
    # 中断渲染前同样按 run 实际需求状态对齐未满足扩窗注记（不取数）。
    from src.deep_research_dims.context import sync_unmet_history_notes

    sync_unmet_history_notes(ctx, run)
    # 专项派发前已完成的主结果成文（终读结论/经理终稿）经 run 快照保留；
    # 未及生成（取消早于终读）时为空，模板按既有降级分支呈现。同一份值同时
    # 进视图与返回对象：SSE done 与同步 API 从 DualTrackResult 读取结构化
    # final_conclusion，不能只在 Markdown 中出现。
    writeup = run.interrupted_writeup_snapshot() or {}
    final_conclusion = str(writeup.get("final_conclusion") or "")
    manager_writeup = dict(writeup.get("manager_writeup") or {})
    view = build_view(
        stock_name, stock_code, ctx.as_of, ctx.limitations, dims, events,
        report_id=report_id or "",
        final_conclusion=final_conclusion,
        manager=manager_writeup,
        adopted_quote_price=ctx.quote.get("price"),
        fund_specialty=run.specialty_snapshot("fund"),
        financial_specialty=run.specialty_snapshot("financial"),
        sector_specialty=run.specialty_snapshot("sector"),
    )
    markdown = render_markdown(view)
    valid = _has_useful_data(dims)
    interrupted_usage = summarize_attempts(run.attempts, origin_run_id=run.run_id, origin_report_id=report_id)
    interrupted_usage["attempt_records"] = attempts_detail(run.attempts)
    return DualTrackResult(success=bool(valid), status="partial" if valid else "failed", markdown=markdown if valid else "",
                           dims=dims, dims_payload={key: value.model_dump(mode="json") for key, value in dims.items()},
                           guardrail_events=events, error=run.reason_text,
                           usage=interrupted_usage, total_tokens=known_total_tokens(interrupted_usage),
                           final_conclusion=final_conclusion, manager_writeup=manager_writeup)


def run_dual_track(
    stock_code: str, stock_name: str, llm_adapter: Any, progress_callback: ProgressCb = None,
    explore_max_steps: int = 8, force_refresh: bool = False, dims_filter: Optional[set[str]] = None,
    skip_narrations: bool = False, write_cache: bool = True,
    cache_exclude: Optional[frozenset[str]] = None, report_id: Optional[str] = None,
) -> DualTrackResult:
    from src.config import get_config
    existing = current_research.get()
    run = existing or ResearchRun(get_config().deep_research_timeout_seconds)
    with run.bind():
        try:
            result = _run_dual_track(stock_code, stock_name, llm_adapter, progress_callback,
                                     explore_max_steps, force_refresh, dims_filter, skip_narrations,
                                     write_cache, cache_exclude, report_id)
            run.check()
            return result
        except ResearchStopped:
            # 已准入专项的停止（#123 Story11 / #126 复审）：取消早于专项块时
            # 冻结报告同样呈现「未启动」缺口——同一准入谓词（raw dims_filter；
            # quick/custom/无 report_id 不准入）；record_specialty_gap 原子保留
            # 已采纳/已登记状态，无需预查快照。
            if _fund_specialty_admitted(report_id, dims_filter):
                for kind, label in (("fund", "基本面"), ("financial", "财务"), ("sector", "板块")):
                    run.record_specialty_gap(kind, {
                        "status": "not_generated",
                        "reason": f"研究已停止，{label}专项未启动",
                    })
            return _interrupted_result(run, stock_code, stock_name, expand_dim_selection(dims_filter), report_id)
        finally:
            if existing is None:
                run.finish()
