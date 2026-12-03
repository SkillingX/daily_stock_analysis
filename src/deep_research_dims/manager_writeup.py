# -*- coding: utf-8 -*-
"""基金经理终稿（对标卖方深度研报体）：观点式标题 / 内容概括 / 分节叙事。

3 波 LLM 调用，数字全部来自 dims 事实注入（与 narrate 同套路，禁止改数字）：
    波 A：标题定调 + 内容概括 + 全部节标题（短输出）
    波 B：主干四节叙事（投资判断 / 盘面解读 / 三种世界观 / 估值锚）
    波 C：七维度节叙事（业务/消息/资金/技术/情绪/中美/股权）

任一波失败仅该波降级：标题回退规则句、叙事回退研究员原文，报告永远能出。
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping
from typing import Any, Dict, List, Optional

from src.deep_research_dims.narrate import load_constitution

logger = logging.getLogger(__name__)

INCOMPLETE_EVIDENCE_NOTE = "财务估值或资金依据不完整，暂不形成综合目标价或操作建议；有效的独立研究见各维度。"


def manager_evidence_complete(dims: Mapping[str, Any]) -> bool:
    """Global investment prose combines these inputs and cannot outvote their quality."""
    return all(getattr(dims.get(key), "status", None) == "ok"
               for key in ("fundamental", "capital", "scenarios", "conclusion", "signal"))


# 交易动作词表（issue #39 经理指令拒绝；issue #68 情报事件预案槽位复用同一
# 拒绝原则）。只用于动作槽位（经理字段、事件预案），不得用于自由叙述文本——
# 引用「券商维持增持、目标价29.4」属合法研报引用。
DIRECTIVE_WORDS = (
    "买", "卖", "建仓", "加仓", "补仓", "首批", "低吸", "接回", "挂单", "吸纳",
    "止损", "跌破", "止盈", "减仓", "兑现", "清仓", "入场", "进场", "离场", "平仓",
    "增持", "减持", "仓位", "退出",
)

# issue #68 字面术语反例：买方/卖方是研究主体指称（核对卖方一致预期、核验
# 买方调研纪要），字面含单字 买/卖 但不构成交易指令；检测前只遮蔽这两个精确
# 片段（原文保留用于采用与展示），同一文本其他位置照常接受词表与模式检测
# ——术语出现不豁免整句，「核对卖方预测后在36元买入、仓位3%」仍拒绝。
RESEARCH_ROLE_TERMS = ("买方", "卖方")


def mask_research_role_terms(text: str) -> str:
    """遮蔽检测视图中的字面术语片段，非术语文本原样返回；语义见上方注释。"""
    for term in RESEARCH_ROLE_TERMS:
        text = text.replace(term, "▢" * len(term))
    return text


def plan_has_valid_points(plan: Any) -> bool:
    """规则计划处于完成状态且含全部可执行点位（决策表与事件表尾注共用判定）。

    状态先行（issue #115 审查反例 3）：未完成/未选的计划即使载荷残留点位
    （旧缓存/异常输入）也不构成有效操作指引，一律按观察处理。
    """
    if getattr(plan, "status", None) != "ok":
        return False
    sniper = getattr(plan, "sniper_points", None)
    points = {
        key: getattr(sniper, key, None)
        for key in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit")
    }
    return sniper is not None and all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) > 0
        for v in points.values()
    )


def _rule_decision_matrix(plan: Any) -> List[Dict[str, str]]:
    """操作决策表由规则作战计划统一生成（issue #39 终局语义）。

    可执行动作及触发条件只有一个来源——规则 plan；经理矩阵不采信，
    价格与动作不再经自然语言解析转述（平行解析器既漏检又误删，已移除）。
    """
    if not plan_has_valid_points(plan):
        strategy = getattr(plan, "position_strategy", None)
        entry = str(getattr(strategy, "entry_plan", None) or "").strip()
        rationale = entry[:100] or "未形成可执行方案，保留观察；触发条件见作战计划"
        return [
            {"persona": "所有持仓状态", "action": "观察", "price_range": "—", "rationale": rationale}
        ]

    sniper = getattr(plan, "sniper_points", None)
    points = {
        key: getattr(sniper, key, None)
        for key in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit")
    }

    def _fmt(value: Any) -> str:
        return f"{float(value):g}"

    return [
        {
            "persona": "空仓/未入场",
            "action": "条件买入",
            "price_range": f"{_fmt(points['ideal_buy'])} / {_fmt(points['secondary_buy'])}",
            "rationale": "回落至首批价且量比≥1.5 触发首批，补仓价更低半档；未取得用户持仓成本，非按现价追高",
        },
        {
            "persona": "已持仓（参考）",
            "action": "止损/止盈纪律",
            "price_range": f"{_fmt(points['stop_loss'])} / {_fmt(points['take_profit'])}",
            "rationale": "跌破止损无条件离场，到达止盈分批兑现；止损锚定方案首批成本，已有持仓按自身成本另行评估",
        },
    ]


def _prose_carries_directive(text: str) -> bool:
    """保守拒绝含交易动作的经理内容块，不推断价格距离或自然语言角色。

    操作只采用规则计划；即使是在转述计划或历史交易，也回退既有研究员正文。
    事实数字本身不触发拒绝，原始研究资料与规则表不会被此边界改写。
    研究主体术语「买方/卖方」先行遮蔽（issue #68 反例）：字面含 买/卖 但属
    研究指称，不构成交易指令；经理边界不继承情报侧评级引用豁免。
    """
    masked = mask_research_role_terms(str(text or ""))
    return any(word in masked for word in DIRECTIVE_WORDS)


# 跟踪/预案动作槽位共享词表（issue #68 情报事件预案槽位；issue #115 路径核验
# 动作槽位）：经理词表剔除研究语境词——「增持/减持」（评级引用/股东行为）、
# 「跌破/兑现/首批/退出」（核验动作常见业务语境，如「核验首批交付及订单兑现
# 进度」是有效核验）——再补充仓位词与 T1 买卖编号（真正交易指令标记）。
# 数字指令模式共享同一真源：「增持至4%」类带数字的调仓指令即使词表豁免裸词
# 「增持」也被模式拒绝。共享真源在本模块，orchestrator 与渲染层复用同一词表
# 与模式，避免平行词表漂移；槽位逐条拒绝，不拖走同条目的有效证据，经理边界
# 不继承情报侧评级引用豁免。
_SLOT_MANAGER_ONLY_WORDS = frozenset({"增持", "减持", "跌破", "兑现", "首批", "退出"})
SLOT_DIRECTIVE_WORDS = (
    *(word for word in DIRECTIVE_WORDS if word not in _SLOT_MANAGER_ONLY_WORDS),
    "半仓", "满仓", "T1-L", "T1-R", "T1-S1", "T1-SL",
)
SLOT_DIRECTIVE_PATTERNS = (r"[增减]持\s*[至到]\s*\d",)


def _action_carries_directive(text: str) -> bool:
    masked = mask_research_role_terms(str(text or ""))
    if any(word in masked for word in SLOT_DIRECTIVE_WORDS):
        return True
    return any(re.search(pattern, masked) for pattern in SLOT_DIRECTIVE_PATTERNS)


def qualified_manager_writeup(manager: Dict[str, Any], dims: Mapping[str, Any]) -> Dict[str, Any]:
    """Keep evidenced sections; unstructured global claims cannot be separated safely."""
    result = dict(manager)
    complete = manager_evidence_complete(dims)
    if not complete:
        for key in ("title_angle", "executive_summary"):
            result[key] = ""
        for key in ("thesis_points", "risk_matrix", "money_paths", "decision_matrix"):
            result[key] = []
        for key in ("scenario_triggers", "dim_verdicts"):
            result[key] = {}
    # 可执行动作及触发条件由规则作战计划统一生成（issue #39 终局语义）：
    # 经理矩阵不采信，决策表直接采用规则行（含价格与动作）。
    if complete:
        result["decision_matrix"] = _rule_decision_matrix(dims.get("plan"))
    # 经理只解释事实；交易动作块整块回退，不维护平行的指令/价格解析器。
    # money_paths 的 verifications 是跟踪动作槽位（issue #115）：逐条用动作
    # 槽位词表拒绝，不拖走同路径的有效证据；其余字段仍整块检测。
    cleaned_money_paths = []
    for item in result.get("money_paths") or []:
        if _prose_carries_directive(" ".join(
            str(v) for key, v in (item or {}).items() if key != "verifications"
        )):
            continue
        entry = dict(item or {})
        entry["verifications"] = [
            v for v in (entry.get("verifications") or [])
            if not _action_carries_directive(str((v or {}).get("action") or ""))
        ]
        cleaned_money_paths.append(entry)
    result["money_paths"] = cleaned_money_paths
    for key in ("thesis_points", "risk_matrix"):
        result[key] = [
            item for item in (result.get(key) or [])
            if not _prose_carries_directive(" ".join(str(v) for v in (item or {}).values()))
        ]
    result["section_narratives"] = {
        section: ("" if _prose_carries_directive(value) else value)
        for section, value in (manager.get("section_narratives") or {}).items()
        if complete and ((section in dims and dims[section].status == "ok")
                         or section in SECTION_FALLBACK_TITLES)
    }
    result["section_titles"] = {
        section: value for section, value in (manager.get("section_titles") or {}).items()
        if complete and ((section in dims and dims[section].status == "ok")
                         or section in SECTION_FALLBACK_TITLES)
        and not _prose_carries_directive(value)
    }
    for section, dim in (("market", "data"), ("valuation", "scenarios")):
        evidence = dims.get(dim)
        if evidence is not None:
            result["section_narratives"][section] = evidence.narrative
            result["section_titles"][section] = SECTION_FALLBACK_TITLES[section]
    # issue #66 A.2：已完成单轮研究的维度正文/标题/小计不由经理输出决定。
    # dim 非 ok 时沿用上方 status 过滤（研究员无叙述、经理文本本就不会通过），
    # 不把真实缺失/degraded 改写成有效结论。
    verdicts = result.setdefault("dim_verdicts", {})
    for section in PROTECTED_RESEARCH_SECTIONS:
        evidence = dims.get(section)
        if evidence is None or getattr(evidence, "status", None) != "ok":
            continue
        result["section_narratives"][section] = evidence.narrative
        result["section_titles"][section] = DIM_SECTION_KEYS[section]
        verdict_key = _PROTECTED_VERDICT_KEYS[section]
        verdict = _protected_dim_verdict(dims, verdict_key)
        if verdict:
            verdicts[verdict_key] = verdict
        else:
            # 六维框架缺席时不留经理旧小计（避免「缺数据」类旧定性残留）。
            verdicts.pop(verdict_key, None)
    for key in ("title_angle", "executive_summary"):
        if _prose_carries_directive(result.get(key, "")):
            result[key] = ""
    for key in ("scenario_triggers", "dim_verdicts"):
        result[key] = {
            name: value for name, value in (result.get(key) or {}).items()
            if not _prose_carries_directive(value)
        }
    return result

# 主干节 key → 规则回退标题（LLM 缺席时模板用）
SECTION_FALLBACK_TITLES: Dict[str, str] = {
    "investment": "投资判断",
    "market": "盘面解读",
    "worldview": "走势推演：三种世界观",
    "valuation": "估值锚从哪里来",
}

# 维度节 key → 规则回退标题（issue #64：ownership 已退役，不再出现在新报告）
DIM_SECTION_KEYS: Dict[str, str] = {
    "business": "业务画像与竞争地位",
    "intel": "消息面详析",
    "capital": "资金面分析",
    "technical": "技术面分析",
    "sentiment": "情绪面分析",
    "us_china": "中美竞争分析",
}

ALL_SECTION_KEYS: List[str] = list(SECTION_FALLBACK_TITLES) + list(DIM_SECTION_KEYS)

# issue #66 A.2：capital/technical 已由研究员完成单轮结构化研究，终稿不再要求
# 经理重写这两节；正文直接复用研究员叙述、标题用规则标题、小计用六维框架规则
# 摘要，fake/过期的经理字段（含旧段落、旧标题、旧小计）一律不覆盖。
PROTECTED_RESEARCH_SECTIONS: tuple[str, ...] = ("capital", "technical")

# 经理实际成文的节（受保护节不进波 A 标题契约与波 C 叙述契约）
MANAGER_SECTION_KEYS: List[str] = [
    key for key in ALL_SECTION_KEYS if key not in PROTECTED_RESEARCH_SECTIONS
]
MANAGER_DIM_SECTION_KEYS: List[str] = [
    key for key in DIM_SECTION_KEYS if key not in PROTECTED_RESEARCH_SECTIONS
]

# 受保护节 → 评分表小计（dim_verdicts 键）与六维框架维度的对应关系
_PROTECTED_VERDICT_KEYS: Dict[str, str] = {"technical": "技术面", "capital": "资金面"}

_STYLE_RULES = (
    "写作规范（必须遵守）：\n"
    "1. 面向普通投资人，大白话讲清楚；专业名词（PE/PB/ROE/EV/MACD 等）保留原文。\n"
    "2. 只允许使用输入事实中出现的数字，禁止新增或修改任何数字。\n"
    "3. 节标题必须是斩钉截铁的判断句（例如「不是 X，而是 Y」「为什么 X」「X 背后的 Y」），"
    "不超过 40 字，标题内部不要用冒号（用逗号或顿号代替）。\n"
    "4. 每节叙事按四段式写：先给明确判断 → 再讲机制（为什么会这样）→ 引用数据支撑 → "
    "最后给研究判断的验证条件（例如营收增速低于或毛利率低于某个已知财务阈值，"
    "禁止用「若」「如果」开头的假设句式）。\n"
    "5. 禁用模糊词（零容忍）：可能、或许、大概、也许、一定程度上、或将、有望、预期向好、"
    "存在不确定性、需谨慎、建议关注、值得关注、拭目以待。这些词一个都不允许出现。\n"
    "6. 每个判断必须用确定性动词收口：是/不是、会/不会、已经/尚未、强/弱、值得/不值得、"
    "观察、低估/高估、拐点已到/拐点未到。\n"
    "7. 观点必须独有、有差异化认知：不要重复市场共识（「国产替代空间广阔」「AI 带来增长」这类"
    "所有人都会说的话），必须给出你自己基于输入事实推出的、市场尚未充分定价的判断"
    "（例如「市场按晶闸管给估值，但增长引擎已经切换成 MOSFET，这是定价错位」）。\n"
    "8. 禁用英文内部标签：inferred 写「推断」、unverified 写「未经证实」、data gap 写「数据缺口」。\n"
    "9. 数据缺失就正面说「这一节缺少数据」，禁止编造；更禁止把「检索失败」「搜索源不可用」「数据缺失」"
    "本身当成投资结论。\n"
    "10. 某一节关键数据缺失时，结尾必须给投资人两三条「补齐数据后看什么」的具体建议"
    "（例如：年报披露后看分产品收入拆分；机构持仓季报后看基金进出名单），不要只说缺什么。\n"
    "11. 不要泄露内部流水线状态：禁止出现 score_journal、recommendation_journal、GR8/GR9、"
    "先验 0.27、Edge -0.23 等标签或数值；这些是内部状态，不是投资论点。\n"
    "12. 结论段解释研究依据及下一项待验证的事实；操作及仓位条件只引用报告规则计划，"
    "不得自行生成或重复转述交易指令。\n"
    "13. 全部经理字段（含标题、小计、风险、情景和路径）只作事实分析与定性解释，"
    "不写交易动作或风控执行条件（包括买、卖、建仓、止损、止盈、清仓等表述），"
    "无论是否带价格、是否与方案一致，都不重复；统一写「操作条件见规则作战计划」。"
    "可引用现价、估值、量比等事实数字，财务阈值不等于交易条件。\n"
    "14. 只输出 JSON，不要输出任何 JSON 以外的内容。"
)


# issue #66：终稿输入按字段感知投影组织，替代整个 JSON 硬截字符串。历史
# `_dump` 对整个 JSON 取前 5000 字符：前部长业务资料（含旧新闻摘录）挤掉后部
# 维度（资金/技术完全未发出），且截断点产生非法 JSON。
#
# 投影规则（不做递归字典/键顺序剪枝，核心字段保留不依赖键序）：
# - 信封、全部标量字段（含 0/负数/False/None）与叙述完整保留；只有超长字符串
#   限量并显式标注截断；
# - retained_facts（可追溯工具事实）全部保留：生产者基数有限（research_run
#   每维度封顶 30 条），条目整体保留全部身份键（tool/label/value/source/
#   period/unit/qualification），不做条数或条内剪枝——核心保留不依赖条目顺序；
# - retained_evidence（检索参考资料）作为辅助摘录单独限量：snippet 限量，
#   tool/title/url/source/published_date 完整保留，省略如实标注；
# - 其余结构化字段保留全部键；仅列表条数限量并按路径如实标注省略。
# 最终消息由构造保证是完整合法 JSON，不设总长硬切、不设第二压缩档。
_NARRATIVE_LIMIT = 1200          # 研究叙述（已完成单轮结论）
_FIELD_STRING_LIMIT = 400        # 一般字段字符串
_EVIDENCE_ITEMS = 3              # 参考资料摘录保留条数
_EVIDENCE_SNIPPET_LIMIT = 200    # 参考资料摘录正文上限
_LIST_ITEMS = 8                  # 一般列表字段保留条数


def _bounded_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"…[输入截断，共{len(value)}字]"


def _bounded_structured(
    value: Any, omissions: Dict[str, str], path: str
) -> Any:
    """结构化字段投影：保留全部键与标量（含 0/False/None），仅长字符串限量、
    列表条数限量并按路径如实标注省略；不按键序剪枝。"""
    if isinstance(value, str):
        return _bounded_text(value, _FIELD_STRING_LIMIT)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        if len(value) > _LIST_ITEMS:
            omissions[path] = f"共{len(value)}条，仅保留前{_LIST_ITEMS}条，其余省略"
        return [
            _bounded_structured(item, omissions, path)
            for item in value[:_LIST_ITEMS]
        ]
    if isinstance(value, dict):
        return {
            key: _bounded_structured(
                item, omissions, f"{path}.{key}" if path else key
            )
            for key, item in value.items()
        }
    return _bounded_text(str(value), _FIELD_STRING_LIMIT)


def _bounded_evidence(records: List[Any]) -> tuple[List[Any], int]:
    """检索参考资料（支撑摘录）单独限量：snippet 限量，其余身份键完整保留。"""
    kept = []
    for record in records[:_EVIDENCE_ITEMS]:
        if isinstance(record, dict):
            kept.append({
                key: (
                    _bounded_text(str(item), _EVIDENCE_SNIPPET_LIMIT)
                    if key == "snippet"
                    else item
                )
                for key, item in record.items()
            })
        else:
            kept.append(_bounded_text(str(record), _EVIDENCE_SNIPPET_LIMIT))
    return kept, max(0, len(records) - _EVIDENCE_ITEMS)


def _bounded_dim_payload(dim_key: str, dim: Any) -> Dict[str, Any]:
    """单维度有界载荷：信封+核心标量+叙述+可追溯事实完整，支撑摘录单独限量。"""
    payload = dim.model_dump(mode="json") if hasattr(dim, "model_dump") else dict(dim)
    omissions: Dict[str, str] = {}
    entry: Dict[str, Any] = {}
    for field, value in payload.items():
        if field in ("retained_evidence", "retained_facts", "narrative"):
            continue
        entry[field] = _bounded_structured(value, omissions, field)
    entry["narrative"] = _bounded_text(str(payload.get("narrative") or ""), _NARRATIVE_LIMIT)
    facts = payload.get("retained_facts") or []
    if facts:
        # 可追溯事实全部保留（生产者基数有限且每条身份键完整；核心保留不依赖
        # 条目顺序，晚位记录如支撑/阻力同样完整到达）。
        entry["retained_facts"] = facts
    evidence, evidence_omitted = _bounded_evidence(payload.get("retained_evidence") or [])
    if evidence:
        entry["retained_evidence"] = evidence
    if evidence_omitted:
        omissions["retained_evidence"] = f"共{evidence_omitted + _EVIDENCE_ITEMS}条，仅保留前{_EVIDENCE_ITEMS}条摘录，其余省略"
    if omissions:
        entry["_omissions"] = omissions
    entry.setdefault("dim", dim_key)
    return entry


def _protected_dim_verdict(dims: Mapping[str, Any], verdict_key: str) -> str:
    """受保护节的小计取六维框架同维度规则摘要（≤40字），与评分表引用同一事实。"""
    framework = getattr(dims.get("six_dim"), "framework", None)
    for dimension in (framework.dimensions if framework else []):
        if getattr(dimension, "dimension", None) == verdict_key and dimension.indicators:
            return _clean_dim_verdicts({verdict_key: dimension.indicators[0].summary}).get(verdict_key, "")
    return ""


_EXPERT_PERSONA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "experts", "equity-research", "agents", "equity-research-expert.md",
)
_expert_persona_cache: Optional[str] = None


def _load_expert_persona() -> str:
    """研股股人格文件（WorkBuddy equity-research 2.1.2 vendor 副本）。

    经理终稿三波全部以研股股身份主笔；文件缺失时返回空串降级为宪法+风格规则，
    不影响报告生成。缓存一次避免三波重复读盘。
    """
    global _expert_persona_cache
    if _expert_persona_cache is not None:
        return _expert_persona_cache
    try:
        with open(_EXPERT_PERSONA_PATH, encoding="utf-8") as fh:
            _expert_persona_cache = fh.read()
    except OSError:
        logger.warning("[DualTrack] 研股股人格文件缺失，经理终稿降级为宪法+风格规则: %s", _EXPERT_PERSONA_PATH)
        _expert_persona_cache = ""
    return _expert_persona_cache


def _extract_json(text: str) -> Dict[str, Any]:
    """从 LLM 输出中提取第一个 JSON 对象；失败返回 {}。"""
    text = re.sub(
        r"<think(?:ing)?>.*?</think(?:ing)?>", "", text, flags=re.DOTALL | re.IGNORECASE
    ).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        parsed = json.loads(text[start : end + 1])
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clean_title(value: Any) -> str:
    title = re.sub(r"[#*`>\[\]]", "", str(value or "")).strip()
    # 报告主标题已带「深度投研：」，标题内冒号会造成双冒号，统一改逗号
    return title.replace("：", "，")[:45]


def _clean_narrative(value: Any) -> str:
    text = re.sub(
        r"<think(?:ing)?>.*?</think(?:ing)?>", "", str(value or ""), flags=re.DOTALL | re.IGNORECASE
    ).strip()
    text = re.sub(r"^#+\s*", "", text)
    return text[:1500]


_HEADER_END_PUNCT = "，。、；：！？,.;:!?—-"


def _clean_header(value: Any, limit: int = 20) -> str:
    """论点/路径标题：句读边界截断（不在词中间硬切），strip 尾部标点。

    反例（硬切）：「偏离MA250达-21%，。」「赔率不。」——本函数治这个。
    """
    text = _clean_title(value)
    if len(text) <= limit:
        return text.rstrip(_HEADER_END_PUNCT)
    # 在 limit 内找最后一个句读，切在句读前的完整分句
    cut = max(text.rfind(p, 0, limit + 1) for p in _HEADER_END_PUNCT)
    if cut >= 8:  # 太短的前缀不如直接按字截
        return text[:cut].rstrip(_HEADER_END_PUNCT)
    return text[:limit].rstrip(_HEADER_END_PUNCT)


def _clean_thesis_points(value: Any) -> List[Dict[str, str]]:
    """首屏 ■ 论点清洗：每条 = 粗体判断句 header（≤20字）+ 3-5句含数字 body。"""
    if not isinstance(value, list):
        return []
    out: List[Dict[str, str]] = []
    for item in value[:3]:
        if not isinstance(item, dict):
            continue
        header = _clean_header(item.get("header"))[:20]
        body = _clean_narrative(item.get("body"))[:500]
        if header and len(body) >= 30:
            out.append({"header": header, "body": body})
    return out


def _clean_risk_matrix(value: Any) -> List[Dict[str, str]]:
    """风险矩阵：保留事实风险、影响和研究判断验证条件，不生成交易指令。"""
    if not isinstance(value, list):
        return []
    out: List[Dict[str, str]] = []
    for item in value[:5]:
        if not isinstance(item, dict):
            continue
        risk = _clean_title(item.get("risk"))[:30]
        impact = _clean_narrative(item.get("impact"))[:120]
        trigger = _clean_narrative(item.get("trigger"))[:80]
        if risk and impact:
            out.append({"risk": risk, "impact": impact, "trigger": trigger})
    return out


def _clean_path_verifications(value: Any) -> List[Dict[str, Any]]:
    """赚钱路径核验事项（issue #115）：action 研究核验动作 + event_ref 事件回指。

    event_ref 回指波 B 事实注入 event_calendar_ref 的稳定编号（0/None=无对应
    事件）；编号是否落在日历范围内在渲染层结合 intel 判定，这里只清洗形状。
    """
    if not isinstance(value, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in value[:3]:
        if not isinstance(item, dict):
            continue
        action = _clean_narrative(item.get("action"))[:100]
        ref = item.get("event_ref")
        if isinstance(ref, bool) or not isinstance(ref, int) or ref < 0:
            ref = None
        if action:
            out.append({"action": action, "event_ref": ref})
    return out


def _clean_money_paths(value: Any) -> List[Dict[str, Any]]:
    """三条研究路径：name（路径名）/win_rate（胜率估计）/playbook（验证事实）。

    对标卖方"按确定性排序的路径表"；不超过 3 条。verifications 是每条路径的
    研究核验事项（issue #115），渲染层并入「未来事件与跟踪」。
    """
    if not isinstance(value, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in value[:3]:
        if not isinstance(item, dict):
            continue
        name = _clean_header(item.get("name"), limit=16)
        win_rate = _clean_narrative(item.get("win_rate"))[:20]
        playbook = _clean_narrative(item.get("playbook"))[:200]
        if name and len(playbook) >= 20:
            out.append({
                "name": name,
                "win_rate": win_rate,
                "playbook": playbook,
                "verifications": _clean_path_verifications(item.get("verifications")),
            })
    return out



def _clean_scenario_triggers(value: Any) -> Dict[str, str]:
    """三情景触发条件：{optimistic/neutral/pessimistic: 可验证条件句}。

    只收三个键，其余丢弃；值截断 80 字。
    """
    if not isinstance(value, dict):
        return {}
    out: Dict[str, str] = {}
    for key in ("optimistic", "neutral", "pessimistic"):
        text = _clean_narrative(value.get(key))[:80]
        if text:
            out[key] = text
    return out


_DIM_VERDICT_KEYS = ("基本面", "消息面", "资金面", "情绪面", "技术面", "宏观")


def _clean_dim_verdicts(value: Any) -> Dict[str, str]:
    """六维各一句小计定性（评分表"小计——定性"行的素材）：{维度名: ≤40字判断句}。"""
    if not isinstance(value, dict):
        return {}
    out: Dict[str, str] = {}
    for key in _DIM_VERDICT_KEYS:
        text = _clean_narrative(value.get(key))[:40].rstrip("。.")
        if text:
            out[key] = text
    return out


def _call_wave(
    llm_adapter: Any, system: str, facts: Dict[str, Any], timeout: float = 150.0, *, wave: str = ""
) -> Dict[str, Any]:
    from src.llm.attempt import ENTRY_MANAGER_WRITEUP, attempt_scope

    # issue #66：出站消息整体 json.dumps（各维度已在 facts 构建层有界），不再对
    # 完整 JSON 做字符串硬截——历史上 [:5000] 会产生非法 JSON 并挤掉后部维度。
    with attempt_scope(ENTRY_MANAGER_WRITEUP, wave):
        resp = llm_adapter.call_text(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(facts, ensure_ascii=False, default=str)},
            ],
            temperature=0.4,
            timeout=timeout,
        )
    if getattr(resp, "provider", "") == "error" or getattr(resp, "finish_reason", None) in {"length", "content_filter"}:
        return {}
    parsed = _extract_json((resp.content or "").strip())
    if not parsed:
        from src.llm.attempt import refine_attempt_parse_error

        refine_attempt_parse_error()
    return parsed


def _research_digest(dims: Dict[str, Any], keys: tuple[str, ...], narrative_limit: int) -> Dict[str, Any]:
    """已完成研究维度的有界摘要：状态、实际时点、全部标量、可追溯事实与叙述。

    波 A/波 B 的标题、概括与主干解释引用同一份已完成事实（issue #66 A.2），
    不能因缺少注入而声称已完成维度「缺少数据/行情缺失」。事实条目（含来源/
    时点/单位/资格）全部保留，生产者基数有限，不做条数限量；嵌套
    结构化明细（如分产品逐条）不进入摘要，仍由波 C 有界载荷携带。
    """
    digest: Dict[str, Any] = {}
    for key in keys:
        dim = dims.get(key)
        if dim is None or getattr(dim, "status", None) != "ok":
            continue
        payload = dim.model_dump(mode="json") if hasattr(dim, "model_dump") else dict(dim)
        entry: Dict[str, Any] = {
            "status": payload.get("status"),
            "as_of": payload.get("as_of_date") or payload.get("as_of"),
        }
        reserved = {
            "dim", "status", "as_of", "degraded_reason",
            "retained_evidence", "retained_facts", "narrative",
        }
        for field, value in payload.items():
            if field in reserved:
                continue
            if isinstance(value, (bool, int, float)) or value is None:
                entry[field] = value
            elif isinstance(value, str):
                entry[field] = _bounded_text(value, _FIELD_STRING_LIMIT)
        facts = payload.get("retained_facts") or []
        if facts:
            # 完整身份元组全部保留（A/B 需要来源/时点/单位/资格，晚位记录不丢）。
            entry["retained_facts"] = facts
        narrative = str(payload.get("narrative") or "")
        if narrative:
            entry["narrative"] = _bounded_text(narrative, narrative_limit)
        digest[key] = entry
    return digest


def _adopted_quote_provenance() -> tuple[Dict[str, Any], str, Optional[float]]:
    """本报告已采用行情的依据与有效现价（来源/观测时点/资格），随市场摘要进各经理波。

    现价与 provenance 同源：都取本次 ResearchRun 共享 quote（与情报/缓存同一
    ``valid_quote_price`` 边界）；缺行情、无效标量（0/负/NaN/Inf/bool）或缺依据
    字段时返回披露文案与 None 现价，不用报告装配时间冒充行情观测时点
    （issue #68）。rule_eligible 保留真实三态，未知不冒充 False。
    """
    from src.core.research_run import current_research
    from src.deep_research_dims.dim_cache import valid_quote_price

    run = current_research.get()
    quote = getattr(getattr(run, "context", None), "quote", None) or {}
    raw_price = quote.get("price")
    price: Optional[float] = raw_price if valid_quote_price(raw_price) else None
    if price is None:
        return {}, "本报告未取得有效实时行情，无已采用现价依据；摘录报价属文献，不得当作现价。", None
    meta = (quote.get("field_meta") or {}).get("current_price") or {}
    provenance: Dict[str, Any] = {
        "source": str(meta.get("source") or "未记录"),
        "observed_at": str(meta.get("observed_at") or "未记录"),
        "rule_eligible": meta.get("rule_eligible"),
        # 资格文案只投影资格本身；quality_status（如 verified/conflict）单独
        # 随字段携带，不从 rule_eligible=True 推断「单源/未独立核验」。
        "eligibility": (
            "合格"
            if meta.get("rule_eligible") is True
            else "不合格" if meta.get("rule_eligible") is False else "未知"
        ),
    }
    reasons = [str(reason) for reason in (meta.get("input_reasons") or [])]
    if reasons:
        provenance["input_reasons"] = reasons
    quality_status = str(((meta.get("quality") or {}).get("status")) or "")
    if quality_status:
        provenance["quality_status"] = quality_status
    return provenance, "", price


def _market_digest(dims: Dict[str, Any]) -> Dict[str, Any]:
    """盘面核心标量（现价/年线偏离/52周距离）+ 已采用行情依据，供各波同源引用。

    现价与 provenance 同源（issue #68 P2）：都取本次 ResearchRun 共享 quote；
    data 维度缺席时摘要仍携带已采用现价并如实披露维度缺失。DataDim 的现价锚
    是其历史统计口径：锚与已采用行情不一致（历史回退收盘/缓存旧价）或缺行情
    时，以其计算的年线偏离/52周距离与「现价」叙述不得冒充已采用现价口径随
    摘要下发，一律置空——DataDim 自身历史计算不变。
    """
    data = dims.get("data")
    provenance, quote_note, price = _adopted_quote_provenance()
    data_price = getattr(
        getattr(getattr(data, "perspective", None), "price_position", None),
        "current_price", None,
    )
    matching = price is not None and price == data_price
    entry: Dict[str, Any] = {
        "status": getattr(data, "status", None),
        "current_price": price,
        "ma250_deviation_pct": getattr(data, "ma250_deviation_pct", None) if matching else None,
        "distance_from_52w_high_pct": getattr(data, "distance_from_52w_high_pct", None) if matching else None,
    }
    if data is None:
        entry["data_note"] = "数据维度缺失（无盘面统计与叙述）。"
    if provenance:
        entry["quote_provenance"] = provenance
    if quote_note:
        entry["quote_note"] = quote_note
    if matching and getattr(data, "narrative", ""):
        entry["narrative"] = _bounded_text(data.narrative, 400)
    return entry


def _wave_a_facts(
    stock_name: str,
    stock_code: str,
    dims: Dict[str, Any],
    guardrail_events: List[Any],
) -> Dict[str, Any]:
    """标题与概括只需要评分/信号/根因级别的浓缩事实。"""
    signal = dims.get("signal")
    conclusion = dims.get("conclusion")
    six_dim = dims.get("six_dim")
    intel = dims.get("intel")
    scenarios = dims.get("scenarios")
    framework = getattr(six_dim, "framework", None)
    root_cause = getattr(intel, "root_cause", None)
    # B5：非估值模式事实带范围说明，经理波次不得请求/编造概率、目标价或收益。
    nonvaluation = (
        getattr(scenarios, "status", None) == "ok"
        and getattr(scenarios, "valuation_basis", None) == "none"
        and getattr(scenarios, "target_price", None) is None
    )
    return {
        "stock": f"{stock_name}（{stock_code}）",
        "total_score": getattr(framework, "dimension_total", None),
        "scoring_version": getattr(six_dim, "scoring_version", None),
        "rating": getattr(signal, "rating", None),
        "action": getattr(getattr(conclusion, "conclusion", None), "action", None),
        "one_sentence": getattr(signal, "one_sentence", None),
        "dimension_summaries": {
            d.dimension: (d.indicators[0].summary if d.indicators else "")
            for d in (framework.dimensions if framework else [])
        },
        "root_cause": root_cause,
        "expected_value": getattr(scenarios, "expected_value", None),
        "target_price": getattr(scenarios, "target_price", None),
        "valuation_basis": getattr(scenarios, "valuation_basis", None),
        "nonvaluation_scope": (
            "本报告无目标价，采用非估值分析：不给目标价/预期收益/胜率估计，"
            "不写估值驱动买卖建议；结论表述为观察与条件跟踪。" if nonvaluation else ""
        ),
        # issue #66 A.2：已完成研究员结论（状态/时点/核心字段/叙述）注入波 A，
        # 标题、概括与小计引用同一事实；capital/technical 标题由规则给出。
        "completed_research": {
            **_research_digest(
                dims, tuple(DIM_SECTION_KEYS), narrative_limit=600
            ),
            "market": _market_digest(dims),
        },
        "guardrail_count": len(guardrail_events),
        "guardrail_rules": [getattr(e, "rule_id", "") for e in guardrail_events],
    }


def _wave_b_facts(
    stock_name: str, stock_code: str, dims: Dict[str, Any]
) -> Dict[str, Any]:
    """主干四节：信号/结论/计划/情景/贝叶斯/数据/消息有界事实 + 受保护研究摘要。

    issue #115：事件日历非空时注入稳定编号 event_calendar_ref（ref=1 起，
    与渲染层 _event_plans_view 的日历顺序一致），供 money_paths.verifications
    回指确切事件；编号是否有效在渲染层结合 intel 判定。
    """
    keys = ("signal", "conclusion", "plan", "scenarios", "bayesian", "data", "intel")
    facts: Dict[str, Any] = {
        "stock": f"{stock_name}（{stock_code}）",
        "dims": {
            k: _bounded_dim_payload(k, dims[k])
            for k in keys
            if k in dims
        },
    }
    calendar_ref = [
        {
            "ref": index,
            "event": str(getattr(ev, "event", "") or ""),
            "date": str(getattr(ev, "date", "") or ""),
        }
        for index, ev in enumerate(
            getattr(dims.get("intel"), "event_calendar", []) or [], start=1
        )
    ]
    if calendar_ref:
        facts["event_calendar_ref"] = calendar_ref
    # 主干解释若引用技术/资金，必须与已完成研究同源（issue #66 A.2）。
    protected = _research_digest(
        dims, PROTECTED_RESEARCH_SECTIONS, narrative_limit=600
    )
    market = _market_digest(dims)
    if market:
        protected["market"] = market
    if protected:
        facts["completed_research"] = protected
    return facts


def _wave_c_facts(
    stock_name: str, stock_code: str, dims: Dict[str, Any]
) -> Dict[str, Any]:
    """维度节事实：每个待成文维度有界载荷；受保护维度不再重写。

    issue #68：维度节叙事与波 A/B 使用同一 `_market_digest` 市场依据——
    终稿各波对已采用行情及依据同源，消息节不得沿用摘录报价口径。
    """
    return {
        "stock": f"{stock_name}（{stock_code}）",
        "completed_research": {"market": _market_digest(dims)},
        "dims": {
            k: _bounded_dim_payload(k, dims[k])
            for k in MANAGER_DIM_SECTION_KEYS
            if k in dims
        },
    }


def generate_manager_writeup(
    llm_adapter: Any,
    stock_name: str,
    stock_code: str,
    dims: Dict[str, Any],
    guardrail_events: List[Any],
) -> Dict[str, Any]:
    """生成基金经理终稿；任何一波失败只降级该波，整体不抛异常。"""
    out: Dict[str, Any] = {
        "title_angle": "",
        "executive_summary": "",
        "section_titles": {},
        "section_narratives": {},
        "thesis_points": [],
        "risk_matrix": [],
        "money_paths": [],
        "decision_matrix": [],
        "scenario_triggers": {},
        "dim_verdicts": {},
    }
    if llm_adapter is None:
        return out
    if not manager_evidence_complete(dims):
        # Independent researcher facts remain in dims and the template. A manager
        # rewrite can introduce global actions even inside an otherwise valid section.
        return qualified_manager_writeup(out, dims)

    constitution = load_constitution()
    expert_persona = _load_expert_persona()
    # B5：非估值范围指令一致供给全部波次（base_system 条件注入）——禁止任何
    # 胜率/概率数字、目标价或收益空间猜测；观察结论合法保留。
    scenarios_dim = dims.get("scenarios")
    nonvaluation_active = (
        getattr(scenarios_dim, "status", None) == "ok"
        and getattr(scenarios_dim, "valuation_basis", None) == "none"
        and getattr(scenarios_dim, "target_price", None) is None
    )
    nonvaluation_rule = (
        "\n\n【本报告范围（必须遵守）】该报告无目标价，采用非估值分析：全部输出"
        "（含标题、概括、论点、风险、路径与情景触发）不得出现任何胜率/概率估计"
        "（如「约50%」）、目标价、预期收益或估值驱动买卖建议；路径的 win_rate 一律"
        "写「不提供」；结论表述为观察与条件跟踪，不视为看多或看空。"
        if nonvaluation_active
        else ""
    )
    base_system = (
        constitution
        + ("\n\n" + expert_persona if expert_persona else "")
        + "\n\n你是卖方深度研报的主笔基金经理，正在为这只股票写报告终稿。"
        + _STYLE_RULES
        + nonvaluation_rule
        # issue #68 P2：现价权威口径三波共有一处声明（波内不再重复）——
        # completed_research.market 是唯一已采用现价；dims 携带的 DataDim
        # 历史/缓存统计不得覆盖其现价或缺失披露。
        + "\n\n【现价权威口径（所有波次必须遵守）】completed_research.market 是本报告"
        "唯一已采用现价及依据（quote_provenance/quote_note）：涉及现价、涨跌或盘面"
        "位置时只采用该口径；行情缺失或现价为空时如实说明，禁止用搜索摘录报价或"
        " dims 中的历史/缓存统计（含回退收盘价、年线偏离、52周距离）覆盖或补造本次现价。"
    )

    # 波 A：标题定调 + 内容概括 + 经理所辖节标题（capital/technical 标题由规则给出）
    try:
        parsed = _call_wave(
            llm_adapter,
            base_system
            + "\n\ncompleted_research 是各研究员已完成的结论（含状态、实际时点、核心字段与叙述），"
            "title_angle、executive_summary 与 dim_verdicts 必须与这些已完成事实一致，"
            "禁止对已完成维度声称「缺少数据/行情缺失」；capital/technical 两节的标题与小计由系统按规则给出，无需输出。"
            + "\n\n输出 JSON 契约：{\"title_angle\": \"…(≤25字定性短语)\", "
            "\"executive_summary\": \"…(150-250字，按：定性→判断公式→成立条件→跟踪清单 四句式)\", "
            "\"section_titles\": {"
            + ", ".join(f'\"{k}\": \"…\"' for k in MANAGER_SECTION_KEYS)
            + "}, \"dim_verdicts\": {"
            "\"基本面\": \"…(≤30字小计定性)\", \"消息面\": \"…\", \"情绪面\": \"…\", \"宏观\": \"…\"}}",
            _wave_a_facts(stock_name, stock_code, dims, guardrail_events),
            wave="wave_a_title_summary",
        )
        out["title_angle"] = _clean_title(parsed.get("title_angle"))[:25]
        out["executive_summary"] = _clean_narrative(parsed.get("executive_summary"))[:600]
        titles = parsed.get("section_titles")
        if isinstance(titles, dict):
            for k in MANAGER_SECTION_KEYS:
                t = _clean_title(titles.get(k))
                if t:
                    out["section_titles"][k] = t
        out["dim_verdicts"] = _clean_dim_verdicts(parsed.get("dim_verdicts"))
    except Exception as exc:  # noqa: BLE001 - 单波失败只降级
        logger.warning("[DualTrack] 经理终稿波A失败: %s", exc)

    # 波 B：主干四节叙事 + 首屏论点 + 风险矩阵 + 赚钱路径/情景触发/维度定性（决策表由规则生成，模型不产出）
    try:
        parsed = _call_wave(
            llm_adapter,
            base_system
            + "\n\n输出 JSON 契约：{\"section_narratives\": {"
            + ", ".join(f'\"{k}\": \"…(150-300字四段式论述)\"' for k in SECTION_FALLBACK_TITLES)
            + "}, \"thesis_points\": ["
            "{\"header\": \"…(≤20字斩钉截铁判断句)\", \"body\": \"…(3-5句，第一句必须含数字)\"}"
            " × 3 条], \"risk_matrix\": ["
            "{\"risk\": \"…(≤30字)\", \"impact\": \"…(≤40字影响路径)\", \"trigger\": \"…(≤40字事实验证条件，如 毛利率低于已披露阈值，不写交易条件)\"}"
            " × ≤5 条], \"money_paths\": ["
            "{\"name\": \"…(≤16字路径名，如 财报验证驱动)\", \"win_rate\": \"…(胜率估计，如 约50%)\", "
            "\"playbook\": \"…(研究依据与逻辑，≤80字；操作条件只引用规则作战计划)\", "
            "\"verifications\": [{\"action\": \"…(本路径要核验的事实/事件与核验动作，≤60字，不含交易指令)\", "
            "\"event_ref\": 事件日历编号或0} × ≤3 条]}"
            " × ≤3 条，按确定性降序], \"scenario_triggers\": {"
            "\"optimistic\": \"…(可验证触发条件)\", \"neutral\": \"…\", \"pessimistic\": \"…\"}}"
            "\n\n【事件跟踪回指（必须遵守）】facts.event_calendar_ref 列出本报告事件日历的稳定"
            "编号 ref。money_paths.verifications 把读者要核验的事实归入「未来事件与跟踪」："
            "event_ref 只能取 event_calendar_ref 中已有的 ref 值，确无对应事件写 0；禁止用文字"
            "引用事件或自造编号。同一核验事实若已在对应事件的已有预案中出现，仍按唯一 action "
            "照常输出，系统会精确去重；action 不含交易指令。",
            _wave_b_facts(stock_name, stock_code, dims),
            wave="wave_b_main_sections",
        )
        narratives = parsed.get("section_narratives")
        if isinstance(narratives, dict):
            for k in SECTION_FALLBACK_TITLES:
                n = _clean_narrative(narratives.get(k))
                if len(n) >= 30:
                    out["section_narratives"][k] = n
        out["thesis_points"] = _clean_thesis_points(parsed.get("thesis_points"))
        out["risk_matrix"] = _clean_risk_matrix(parsed.get("risk_matrix"))
        out["money_paths"] = _clean_money_paths(parsed.get("money_paths"))
        out["scenario_triggers"] = _clean_scenario_triggers(parsed.get("scenario_triggers"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DualTrack] 经理终稿波B失败: %s", exc)

    # 波 C：维度节叙事（capital/technical 已完成研究，不再要求经理重写）
    try:
        parsed = _call_wave(
            llm_adapter,
            base_system
            + "\n\n输出 JSON 契约：{\"section_narratives\": {"
            + ", ".join(f'\"{k}\": \"…(150-300字四段式论述)\"' for k in MANAGER_DIM_SECTION_KEYS)
            + "}}",
            _wave_c_facts(stock_name, stock_code, dims),
            wave="wave_c_dim_sections",
        )
        narratives = parsed.get("section_narratives")
        if isinstance(narratives, dict):
            for k in MANAGER_DIM_SECTION_KEYS:
                n = _clean_narrative(narratives.get(k))
                if len(n) >= 30:
                    out["section_narratives"][k] = n
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DualTrack] 经理终稿波C失败: %s", exc)

    return qualified_manager_writeup(out, dims)


def section_title(manager: Optional[Dict[str, Any]], key: str) -> str:
    """模板取标题入口：LLM 标题 → 规则回退。"""
    fallback = SECTION_FALLBACK_TITLES.get(key) or DIM_SECTION_KEYS.get(key) or key
    if not manager:
        return fallback
    title = (manager.get("section_titles") or {}).get(key)
    return title or fallback
