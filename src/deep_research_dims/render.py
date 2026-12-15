# -*- coding: utf-8 -*-
"""双轨报告成文：Jinja 模板直灌（零 LLM），数字全部来自结构化维度数据。

含成文后结构校验（validator 两层化中的"成文后结构校验"层）。
卖方展示层确定性算术（隐含空间 %、期望值 3×3 敏感性、财务快照表）在此规则装配，
仅加减乘除与取值，不引入业务公式，等价于模板宏的 Python 化。
"""

from __future__ import annotations

import json
import math
import re
import os
from typing import Any, Dict, List, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from src.deep_research_dims.scenarios_dim import (
    NON_VALUATION_SCOPE,
    QUALITATIVE_SCENARIOS_TAIL,
    VALUATION_CASCADE,
    catalyst_segment,
    risk_segment,
)
from src.deep_research_dims.signal_dim import NEUTRAL_OBSERVATION_NOTE
from src.deep_research_dims.dim_cache import valid_quote_price
from src.deep_research_dims.manager_writeup import (
    _ACTOR_SUBJECT,
    _MATERIAL_TAILS,
    _ORDINARY_TIME,
    _STATEMENT_LINK,
    _mask_rating_citations,
    OBSERVATION_CONCLUSION,
    VERIFY_ACTION_VERBS as _VERIFY_ACTION_VERBS,
    _top_level_parens,
    only_parens,
)
from src.deep_research_dims.plan_dim import (
    BUILDER_WATCH_RISK_NOTES,
    RELATION_VIOLATION_ENTRY_TEMPLATE,
    SUPPORT_INVALID_ENTRY_TEMPLATE,
)
from src.schemas.deep_research_dims import (
    TRUNCATION_NOTE,
    BayesianDim,
    ConclusionDim,
    DataDim,
    GuardrailEvent,
    HistoryDim,
    IntelDim,
    PhaseDim,
    PlanDim,
    ScenariosDim,
    SignalDim,
    SixDimDim,
    SupplyChainDim,
)

_TEMPLATE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "templates",
)
_TEMPLATE_NAME_V1 = "deep_research_dual_track.j2"
_TEMPLATE_NAME_V2 = "deep_research_report_v2.j2"
# 新报告一律走 v2 模板（内部自带 LLM 缺席降级）；v1 仅用于历史报告回溯。
_TEMPLATE_NAME = _TEMPLATE_NAME_V2

REQUIRED_HEADINGS = [
    "## 一、结论",
    "## 二、盘面",
    "## 三、走势",
    "## 四、风险矩阵",
    "## 五、评分表",
    "## 六、分项依据",
    "## 附录",
]

# 维度 id → 中文节名（v2 分维度节标题与子报告头共用）
DIM_LABELS: Dict[str, str] = {
    "business": "业务画像与竞争地位",
    "fundamental": "财务与基本面（F1）",
    "sector": "板块分析（F2）",
    "supply_chain": "产业链解读",
    "intel": "消息面详析",
    "capital": "资金面分析",
    "technical": "技术面分析",
    "sentiment": "情绪面分析",
    "us_china": "中美竞争分析",
    "ownership": "股权架构与高管",
    "six_dim": "六维指标明细",
    "scenarios": "情景与时间层级",
    "bayesian": "贝叶斯证据链",
    "conclusion": "投资结论",
    "signal": "信号",
    "data": "数据透视",
    "plan": "作战计划",
    "phase": "阶段决策",
    "history": "历史对比",
}

# v2「七、分维度深度」的节顺序（观点句标题来自经理终稿，缺省用中文节名）
VIEW_DIM_ORDER = [
    "business", "fundamental", "supply_chain", "intel", "capital",
    "technical", "sentiment", "us_china", "ownership",
]


# _format_cn 键名专用中文化（结构与正文替换分离：键名可大胆映射，正文不受影响）
KEY_ZH_MAP: Dict[str, str] = {
    "institution_holding_change": "机构持仓变化", "leverage": "资产负债率（%）", "period": "报告期",
    "value": "数值", "score": "评分", "label": "评价",
    "products": "产品清单", "products_known": "已知产品明细",
    "moat": "护城河", "position": "行业定位", "industry_status": "行业地位",
    "source_grade": "来源等级", "revenue_breakdown": "收入结构",
    "market_benchmark": "同业对比", "broad_market_benchmark": "大盘基准",
    "index_environment_for_context_only": "当日大盘环境（仅背景参考）",
    "current": "现值", "change_pct": "涨跌幅", "source": "来源", "note": "说明",
    "structure": "结构", "name": "名称", "tag": "定位",
    "vs_baijiu_peers": "同业对比", "vs_market": "与大盘对比",
    "moat_gap": "护城河差距", "valuation_premium": "估值溢价",
    "today_indices": "当日指数", "sh000001": "上证指数", "sh000300": "沪深300",
    "sz399006": "创业板指", "sh000688": "科创50",
    "shanghai_change_pct": "上证指数涨跌幅", "shenzhen_change_pct": "深证成指涨跌幅",
    "chinext_change_pct": "创业板指涨跌幅", "csi300_change_pct": "沪深300涨跌幅",
    "star50_change_pct": "科创50涨跌幅",
    "industry_position": "行业地位", "moat_weakness": "护城河短板",
    "benchmark": "对比基准", "sector_peers": "板块同业", "source_level": "来源等级",
    "role_cn": "中国链位置", "role_us": "美国/全球链位置",
    "export_control": "出口管制", "sanction_risk": "制裁风险", "substitution": "替代进度",
}


def _format_holder(value: Any) -> str:
    from src.schemas.deep_research_dims import HolderInfo
    holder = value if isinstance(value, HolderInfo) else HolderInfo.model_validate(value)
    return holder.name + (f"：{holder.detail}" if holder.detail else "") + (f"（来源：{holder.source}）" if holder.source else "")


def normalize_saved_markdown(markdown: str) -> str:
    """Adapt legacy report formatting without changing stored content or code examples."""
    import ast
    fence = ""
    lines = []
    for line in markdown.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            token = marker[1]
            if not fence:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not line[marker.end():].strip():
                fence = ""
            lines.append(line)
            continue
        if fence or line.startswith(("    ", "\t")):
            lines.append(line)
            continue
        if line.strip() == "盈利质量：" and lines and lines[-1].lstrip().startswith("|"):
            lines.append("\n")
        if re.fullmatch(r"\s*(?:</?details>|<!-- dim:[a-z_]+ -->)\s*", line):
            continue
        summary = re.fullmatch(r"\s*<summary>(.*?)</summary>\s*", line)
        if summary:
            line = f"**{summary[1]}**\n"
        if line.startswith("- name=") and " source=" in line:
            try:
                parsed = ast.parse("entry(" + line[2:].strip().replace(" source=", ", source=") + ")", mode="eval").body
                if isinstance(parsed, ast.Call) and not parsed.args:
                    values = {item.arg: ast.literal_eval(item.value) for item in parsed.keywords if item.arg in {"name", "source", "detail"}}
                    if isinstance(values.get("name"), str):
                        line = "- " + _format_holder(values) + "\n"
            except (ValueError, SyntaxError, TypeError, RecursionError):
                pass  # Unknown historical forms remain readable as original text.
        line = line.replace("省钱模式", "分析范围")
        old_note = re.fullmatch(r"⚠️ 本维度生成不充分（(.*?)），以下内容为降级占位。", line.strip())
        if old_note:
            line = f"本节研究尚未完整完成。原记录原因：{old_note[1]}。结论请结合本节资料及限制阅读。\n"
        lines.append(line)
    return "".join(lines)


def _format_cn(value: Any, labels: Optional[Dict[str, str]] = None) -> str:
    """把 dict/list/JSON 字符串递归格式化为中文可读多行文本（治 JSON 裸奔）。

    - 字符串若整体是 JSON 则解析后递归；普通字符串原样返回。
    - dict → 「- **键**：值」分行（键经 KEY_ZH_MAP 中文化）。
    - list → 标量列表逐项 bullet；dict 列表每项一行「键：值」聚合。
    """
    labels = KEY_ZH_MAP if labels is None else labels
    if value is None:
        return "缺失"
    if isinstance(value, str):
        s = value.strip()
        if s.startswith(("{", "[")):
            try:
                return _format_cn(json.loads(s), labels)
            except ValueError:
                return value
        return value
    if isinstance(value, dict):
        lines: List[str] = []
        for k, v in value.items():
            label = labels.get(str(k), ZH_TOKEN_MAP.get(str(k), str(k)))
            if isinstance(v, (dict, list)):
                sub = _format_cn(v, labels)
                if not sub:
                    continue
                lines.append(f"- **{label}**：")
                lines.extend(f"  {line}" for line in sub.split("\n"))
            else:
                cell = "缺失" if v is None else v
                lines.append(f"- **{label}**：{cell}")
        return "\n".join(lines)
    if isinstance(value, list):
        items: List[str] = []
        for entry in value:
            if entry is None:
                items.append("- 缺失")
            elif isinstance(entry, dict):
                flat = "；".join(
                    f"{labels.get(str(k), ZH_TOKEN_MAP.get(str(k), str(k)))}：{_format_cn(v, labels)}"
                    if isinstance(v, (dict, list))
                    else f"{labels.get(str(k), ZH_TOKEN_MAP.get(str(k), str(k)))}：{'缺失' if v is None else v}"
                    for k, v in entry.items()
                )
                items.append(f"- {flat}" if flat else "")
            else:
                items.append(f"- {entry}")
        return "\n".join(i for i in items if i)
    return str(value)


# 财务指标 {value, score, label} 结构 → 投资人可读一行（内部评分降级为括号注）
_FUND_METRIC_ZH: Dict[str, str] = {
    "roe": "ROE（净资产收益率）",
    "gross_margin": "毛利率",
    "revenue_yoy": "营收同比增速",
    "net_profit_yoy": "净利润同比增速",
}


def _format_metric_block(block: Any) -> str:
    """盈利/成长质量的固定结构 dict → 可读行：「- ROE：7.9%（评价：偏弱）」。"""
    if not isinstance(block, dict) or not block:
        return ""
    lines: List[str] = []
    for key, metric in block.items():
        if key == "scissors":
            continue
        zh = _FUND_METRIC_ZH.get(key, key)
        if not isinstance(metric, dict):
            if metric not in (None, "", "缺失"):
                lines.append(f"- {zh}：{metric}")
            continue
        value = metric.get("value")
        if value in (None, "", "缺失"):
            continue
        label = str(metric.get("label") or "").strip()
        suffix = f"（评价：{label}）" if label and label != "数据缺失" else ""
        lines.append(f"- {zh}：{value}%{suffix}" if isinstance(value, (int, float)) else f"- {zh}：{value}{suffix}")
    scissors = block.get("scissors")
    if scissors not in (None, "", "缺失"):
        lines.append(f"- 剪刀差（营收-净利增速差）：{scissors}%")
    return "\n".join(lines)


# 估值级联的同源后缀（scenarios_dim.with_valuation_cascade）：回剥主因、判断走势
# 是否承接级联与首屏/附录的简短回指都用它，不各拼一遍。
_CASCADE_SUFFIX = f"。{VALUATION_CASCADE}"
_CASCADE_REDIRECT = "主缺口与受影响章节见「三、走势」"


def _sanitize_reason(reason: Any) -> str:
    """降级原因对投资人可见：只留首行、截断，校验错误收敛为中文短语。

    with_valuation_cascade 形态先按 VALUATION_CASCADE 精确后缀回剥：主因按
    既有规则清理，固定影响说明（情景、结论与信号受限）完整附回，不因统一
    长度限制截掉可信影响注记。
    """
    first = str(reason or "未知原因").split("\n")[0].strip()
    if first.endswith(_CASCADE_SUFFIX):
        lead = _sanitize_reason(first[: -len(_CASCADE_SUFFIX)])
        return f"{lead}。{VALUATION_CASCADE}"
    if "validation error" in first.lower():
        return "数据校验未通过"
    return first[:60] or "未知原因"


def _scenarios_carries_cascade(scenarios: Any) -> bool:
    """走势维度是否承接完整主因与受影响章节（degraded 且 reason 带同源级联）。

    走势未选/缺席/无级联形态时不承接——首屏保留完整主因，缺口仍有真实原因
    与可读落点（issue #115 复审）。
    """
    return (
        getattr(scenarios, "status", None) == "degraded"
        and str(getattr(scenarios, "degraded_reason", None) or "").strip().endswith(_CASCADE_SUFFIX)
    )


def _cascade_redirect_reason(reason: str, redirect: bool) -> str:
    """走势承接级联时，带同源级联后缀的 reason 改为简短回指（首屏与附录同一
    变换出口）；其余原样，独有原因不误回指。"""
    if redirect and reason.endswith(_CASCADE_SUFFIX):
        return f"{reason[: -len(_CASCADE_SUFFIX)]}；{_CASCADE_REDIRECT}"
    return reason


_EVENT_DATE_MAX = 24


def _clean_event_date(value: Any) -> str:
    """事件日期收口：括号闭合截断 + 长度限制。

    反例（研究员原文直出）：「未知(按A股规则需在2026年4月30日」——括号不闭合、无右界。
    """
    text = str(value or "").strip()
    if not text:
        return "日期待定"
    # 有未闭合的左括号：截到左括号前；有闭合括号且超长：截到右括号
    open_idx = text.find("(")
    open_idx_fw = text.find("（")
    if open_idx == -1 or (open_idx_fw != -1 and open_idx_fw < open_idx):
        open_idx = open_idx_fw
    if open_idx != -1:
        close_idx = max(text.rfind(")"), text.rfind("）"))
        if close_idx <= open_idx:
            text = text[:open_idx].strip()
    if len(text) > _EVENT_DATE_MAX:
        text = text[:_EVENT_DATE_MAX].rstrip("，,。.（(") + "…"
    return text or "日期待定"


def _md_cell(text: str) -> str:
    """表格单元格转义：竖线转义 + 换行折叠，防表格断裂。"""
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _event_plan_follow_note(plan: Any, has_points: bool) -> str:
    """事件核验表尾注按规则计划实际状态说明一次（issue #68；issue #115 三态化）。

    有有效点位时指向规则作战计划（结论节规则作战计划表）；仅观察计划时指向
    观察条件；未完成/未选/缺席时按实际状态如实说明，不提供替代交易点位，
    也不暗示不存在的计划。has_points 是视图对规则计划求过一次的有效点位判定
    （manager_writeup.plan_has_valid_points，状态先行），与规则作战计划表和
    买卖脚注同值。
    """
    if has_points:
        return (
            "操作条件以报告规则作战计划为准（结论节规则作战计划表）；"
            "事件核验/跟踪动作不含交易点位。"
        )
    status = getattr(plan, "status", None)
    if status == "ok":
        return (
            "规则计划未形成有效点位，仅有观察条件（见结论节规则作战计划表观察条件行）；"
            "事件核验/跟踪动作不含交易点位，也不提供替代交易指令。"
        )
    if status == "skipped":
        return (
            "本报告未选择生成规则计划（未生成有效规则计划）："
            "事件核验/跟踪动作不含交易点位，也不提供替代交易指令。"
        )
    if status == "degraded":
        return (
            "本报告规则计划未完整完成（未生成有效规则计划）："
            "事件核验/跟踪动作不含交易点位，也不提供替代交易指令。"
        )
    return "本报告未生成有效规则计划：事件核验/跟踪动作不含交易点位，也不提供替代交易指令。"


# 结论节规则作战计划表（issue #116）：综合评级动作槽位的既有固定释义（原 v2
# 模板硬编码映射，随表格装配迁入 Python，文案不变）。
_PLAN_ACTION_DESC: Dict[str, str] = {
    "建仓": "建议开始分批买入",
    "加仓": "建议增加持仓",
    "持有": "建议维持现有持仓",
    "减仓": "建议降低持仓",
    "止损": "建议止损离场",
    "观察": "建议观望等待",
}

# 终读里的总评分陈述：总分词取报告既有出口（评分表「加权总分」、终读提示词「总评分」），
# 维度分（「情报评分60分」）是研究证据；整条子句（或并列连词分隔的一段）就是该陈述才算，
# 可带短主语。陈述须以子句末尾、括注或并列连词收尾（「总评分50分说明估值偏低」不是）。
# 陈述后的连接成分 _STATEMENT_LINK（并列连词加转折「但/但是」）与完整评级槽闭合右边界
# 同一真源（manager_writeup）
_STATEMENT_END = rf"(?=\s*$|\s*[（(]|\s*{_STATEMENT_LINK})"
_TOTAL_SCORE_CLAUSE_RE = re.compile(
    r"[\u4e00-\u9fff]{0,4}?(?:总评分|综合评分|加权总分|总得分|总分)\s*(?:[:：是为]\s*)?"
    r"\d+(?:\.\d+)?\s*分?(?:\s*/\s*100)?" + _STATEMENT_END
)
# 综合动作陈述由 _PLAN_ACTION_DESC 导出：「建议+行动词」与固定释义去掉「建议」后的表达
# （「开始分批买入」「观望等待」），另加「观察」的释义动作「观望」与非估值报告的固定
# 结论表述（「观察与条件跟踪」）。只认整条子句：带研究宾语的「建议观察订单交付」、
# 标签后的研究建议「操作建议：等待…后复核…」不匹配。
_ACTION_STATEMENT = "|".join(
    [OBSERVATION_CONCLUSION, *_PLAN_ACTION_DESC, *(desc[2:] for desc in _PLAN_ACTION_DESC.values()), "观望"]
)
_ACTION_CLAUSE_RE = re.compile(
    rf"(?:(?:综合结论|结论|综合评级|评级|操作建议|行动建议|建议行动|行动)\s*[:：]\s*)?"
    rf"(?:(?:综合行动|行动)\s*(?:上|是|为)?\s*)?(?:建议\s*[:：]?\s*)?"
    rf"(?:应该|应当|暂时|继续|保持|维持|先|暂|仍|宜|可|应|再)*\s*(?:{_ACTION_STATEMENT})(?:等待|为主)?"
    + _STATEMENT_END
)
_COORDINATOR_RE = re.compile(rf"\s*{_STATEMENT_LINK}\s*")
# 整句边界只认括号外的句号/叹号/问号：分号留给共享的执行指令区间识别与子句处理，
# 否则「核验订单，跌破20元；立即退出」会先被切开而漏出尾动作；括注里的句读不切，
# 否则「北美订单尚未验收（立即卖出。），抽样单据待获取。」会在共享守卫之前被拆散。
_SENTENCE_SPLIT_ENDS = "。．！？!?"
_SENTENCE_ENDS = "。．！？!?；;"


def _split_sentences(text: str) -> List[str]:
    """按真实句界拆句：复用括号感知的句段扫描，只在括号外切整句，句末标点随句
    （已展示内容与终读用同一拆法比较）。"""
    from src.deep_research_dims.manager_writeup import segment_pieces

    return [clause + punctuation for clause, punctuation in segment_pieces(str(text or ""), _SENTENCE_SPLIT_ENDS)]


def _sentence_key(sentence: str) -> str:
    """去重比较键：去两侧空白，只归一陈述句末的句号/句点/分号（「A。」「A；」同句）；问号、
    叹号是语气的一部分，保留在键里——同一字面的问句与陈述句不算同句。不做相似度。"""
    return sentence.strip().rstrip("。．；; \t")


_QUOTE_PAIRS = (("“", "”"), ("「", "」"))


def _quote_spans(text: str) -> List[tuple[int, int]]:
    """最外层配对中文引文（“…”与「…」）的区间（左右引号下标，按左引号位置排序）；嵌在外层
    引文里的内层引号不单列——对引文内容再取一次即得到内层引文。未闭合的左引号不计。"""
    spans: List[tuple[int, int]] = []
    for opening, closing in _QUOTE_PAIRS:
        depth, opened = 0, -1
        for index, char in enumerate(text):
            if char == opening:
                if not depth:
                    opened = index
                depth += 1
            elif char == closing and depth:
                depth -= 1
                if not depth:
                    spans.append((opened, index))
    out: List[tuple[int, int]] = []
    for opened, closed in sorted(spans):
        if not out or opened > out[-1][1]:
            out.append((opened, closed))
    return out


def _protected_spans(text: str) -> List[tuple[int, int]]:
    """带归属的引用区间：最外层括注与配对中文引文。其内的句子是独有材料（旧稿摘录、
    草案标注），展示层去重与同源清理都原样保留，也不拿它顶掉当前出口的同一句。"""
    return [*_top_level_parens(text), *_quote_spans(text)]


def _inside(span: tuple[int, int], protected: List[tuple[int, int]]) -> bool:
    start, end = span
    return any(opened < start and end <= closed for opened, closed in protected)


def _quoted_span(start: int, stop: int, quotes: List[tuple[int, int]]) -> bool:
    """文本区间 [start, stop) 是否带引文归属：与配对引文相交且不是从右引号才开始——引文
    内部的句子与含左引号的承载句算有归属；右引号只是前一句的收尾记号，其后另起的独立句
    不算（照常参与展示去重）。"""
    return any(start < closed and stop > opened for opened, closed in quotes)


def _sentence_pieces(text: str) -> List[tuple[str, str, bool]]:
    """与 _split_sentences 同一句界切出的（句子原文含句末标点, 含句间空白的原文区间, 是否含引文）。右引号是它所收尾的那一句的记号：落在下一句开头时归回
    前一句，其后另起的独立句照常参与比较。"""
    from src.deep_research_dims.manager_writeup import _segment_ranges

    ranges = _segment_ranges(text, _SENTENCE_SPLIT_ENDS)
    quotes = _quote_spans(text)
    pieces: List[tuple[str, str, bool]] = []
    for index, (start, end) in enumerate(ranges):
        stop = ranges[index + 1][0] if index + 1 < len(ranges) else len(text)
        clause, raw = text[start:end], text[start:stop]
        closing = clause[:len(clause) - len(clause.lstrip("”」"))]
        if closing and pieces:
            pieces[-1] = (pieces[-1][0] + closing, pieces[-1][1] + closing, pieces[-1][2])
            clause, raw, start = clause[len(closing):], raw[len(closing):], start + len(closing)
        content_stop = start + len(raw.rstrip())
        pieces.append((clause.strip() + raw[len(clause):].strip(), raw, _quoted_span(start, content_stop, quotes)))
    return pieces


def _drop_seen(text: str, seen: set[str]) -> str:
    """按顺序逐句登记并去掉与已展示内容相同的句子（按句子比较键，只差陈述句读也算相同）：
    新增句与标点保留并即刻计入同一比较状态，同一份正文里靠后的重复句同样去掉；括注或
    配对引文里的句子是带归属的引述，原样保留也不登记（旧稿摘录不顶掉当前出口的同一句）；
    没有重复时原文不动。"""
    kept: List[str] = []
    dropped = False
    for sentence, _, quoted in _sentence_pieces(text):
        if quoted:
            kept.append(sentence)
            continue
        key = _sentence_key(sentence)
        if key in seen:
            dropped = True
            continue
        seen.add(key)
        kept.append(sentence)
    return "".join(kept) if dropped else text


# 合法非估值分支的固定文本（模板「范围说明」与各回退叙事的同源键）：范围句、信号回退里
# 的中性观察解释、情景回退尾句，以及模板提示里的中性观察句本身；模板实际展示的标签与普通
# 「范围说明：」紧接范围句时视作同一句。所有形态并入同一个精确匹配，不做模糊识别。
_NEUTRAL_SIGNAL_NOTE = "信号为中性观察，不代表看多或看空。"
_NON_VALUATION_FIXED_RE = re.compile("|".join(map(re.escape, (
    f"⚠️ **范围说明**：{NON_VALUATION_SCOPE}", f"范围说明：{NON_VALUATION_SCOPE}",
    NON_VALUATION_SCOPE, NEUTRAL_OBSERVATION_NOTE, QUALITATIVE_SCENARIOS_TAIL, _NEUTRAL_SIGNAL_NOTE,
))))


def _without_non_valuation_scope(text: str, non_valuation: bool) -> str:
    """新报告展示层：合法非估值分支的完整范围说明与中性观察解释只在模板「范围说明」
    醒目出现一次（issue #64）——投资叙事、走势文本与终读里所有逐字相同的固定句以这些
    常量为同源键去掉（只做精确字面替换，不做模糊匹配），各出口的独有内容保留；各维度
    载荷、历史报告与 API/SSE 字段不变。

    只整理移除的位置：原句界恰由这条固定句收尾时（左邻是不完整的一句，其后是新句或
    文末），在原地填回它的原尾标点，独有前文留住句号、后续指令仍是独立一句；其余情况
    只去掉固定句及其后紧随的空白，左邻自己的空白与句读、以及不相干段落的文字逐字不动。
    括注或配对引文里带归属的引用（「旧草案标注（…）」「旧方案曾写道“…”」）是独有材料，
    原样保留、不留空括注或只剩句点的引号。清理后没有任何完整句的文本视为空；没有固定句
    被移除时原文逐字返回。"""
    if not non_valuation or not _NON_VALUATION_FIXED_RE.search(text):
        return text
    protected = _protected_spans(text)
    out, cursor, removed = "", 0, False
    for hit in _NON_VALUATION_FIXED_RE.finditer(text):
        if _inside(hit.span(), protected):
            continue
        out += text[cursor:hit.start()]
        rest = text[hit.end():]
        cursor = hit.end() + len(rest) - len(rest.lstrip())  # 固定句后紧随的空白一并让位
        removed = True
        left_core = out.rstrip()
        tail = hit.group(0)[-1:] if hit.group(0)[-1:] in "。；" else ""
        following = rest.lstrip()[:1]
        if not left_core:
            out = ""  # 位于开头：固定句及其后紧随的空白一并让位
        elif (
            left_core[-1] not in _SENTENCE_ENDS and tail
            and (not following or following not in _SENTENCE_ENDS)
        ):
            out = left_core + tail  # 原句界只由这条固定句收尾：原地填回它的原尾标点
        # 其余情况左邻已在句界：只去掉固定句与其后紧随的空白，左邻自己的空白与句读照旧
    if not removed:
        return text
    out = (out + text[cursor:]).strip()
    return out if any(_sentence_key(piece) for piece, *_ in _sentence_pieces(out)) else ""


def _display_narrative(manager_text: str, fallback: str, non_valuation: bool) -> str:
    """结论投资叙事与走势文本共用的展示选择（issue #64）。合法非估值分支：经理文本与
    权威回退先做同一精确清理，再始终按完整同句去重合并（经理独有在前、回退在后，沿用
    _drop_seen 的句子比较键）——经理稿只给独有判断、复述范围或只复述范围时，回退里的
    iFinD/Choice 来源主因、催化与独立技术说明都在，两侧独有信息都保留；其它模式经理
    叙事优先、否则用回退，原文不动。"""
    manager_text = manager_text.strip()
    if not non_valuation:
        return manager_text or fallback.strip()
    manager_text = _without_non_valuation_scope(manager_text, non_valuation)
    fallback = _without_non_valuation_scope(fallback.strip(), non_valuation)
    if not manager_text or not fallback:
        return manager_text or fallback
    seen: set[str] = set()
    kept = [text for text in (_drop_seen(manager_text, seen), _drop_seen(fallback, seen)) if text]
    return _join_evidence_parts(kept) if kept else ""


def _without_band_label(note: str) -> str:
    """区间标签后紧跟歧义低的结构分隔符（全/半角冒号、逗号）时剥标签留研究
    （「中性震荡：客户合同待核」「中性震荡，客户合同待核」）；紧跟配对括注时同样
    去掉标签：余文只由括注组成则保留内层证据（「中性震荡（抽样单据待获取）」，多个
    括注与顶层括注共用同一证据连接，自带终止句读不叠加分隔），余文还有正文则原样
    保留（「中性震荡（抽样单据待获取）但北美订单尚未验收」）；标签后不是括注的整条
    原样。"""
    label = next((item for item in _SCORE_BAND_LABELS if note.startswith(item)), "")
    rest = note[len(label):].strip()
    if label and rest.startswith(("：", ":", "，", ",")):
        return rest[1:].strip()  # 「中性震荡：客户合同待核」→「客户合同待核」
    pairs = only_parens(rest, 0, len(rest)) if label else []
    if pairs:
        return _join_evidence_parts([rest[opened + 1:closed].strip() for opened, closed in pairs])
    return rest if label and rest.startswith(("（", "(")) and _top_level_parens(rest) else note


def _clause_research(clause: str, rules: tuple[re.Pattern[str], ...]) -> Optional[str]:
    """终读子句去掉总评分/综合动作陈述后的研究文本；整条都是陈述返回 None。

    以完整已知陈述为消耗边界：从子句开头反复消耗「陈述 + 并列连词」，陈述后连续的
    成对括注（可嵌套）随陈述一起消费，其中不是区间标签的是独有证据，只在整条陈述
    确认被消耗后保留（括注里的交易指令已在同一执行区间入口清理）。分离出的余文
    原样保全（「总评分为50分且订单仍未验收」留「订单仍未验收」，「行动：观望并建议
    复核年报订单」留「建议复核年报订单」），其中是否仍含交易指令交由同一执行指令
    边界判定；不用研究动词白名单。
    """
    from src.deep_research_dims.manager_writeup import research_text

    rest: str = clause
    evidence: List[str] = []
    consumed = False
    while True:
        match = _TOTAL_SCORE_CLAUSE_RE.match(rest) or _ACTION_CLAUSE_RE.match(rest)
        if not match:
            break
        # 陈述后连续的成对括注（可嵌套）随陈述一起消费：区间标签随总分去掉，其余是证据
        end, notes = match.end(), []
        for opened, closed in _top_level_parens(rest):
            if opened != end + len(rest[end:]) - len(rest[end:].lstrip()):
                break
            notes.append(rest[opened + 1:closed].strip())
            end = closed + 1
        coordinator = _COORDINATOR_RE.match(rest, end) if end < len(rest) else None
        if end < len(rest) and not coordinator:
            break  # 陈述或其括注之后另有说明文字：从这里起是余文，括注随原文
        consumed = True
        evidence.extend(
            kept for note in notes
            if note and (kept := _without_band_label(note)) and kept not in _SCORE_BAND_LABELS
        )
        rest = rest[coordinator.end():] if coordinator else ""
    if not consumed:
        return clause
    if rest:
        rest = research_text(rest, rules)[0].strip()
    # 证据自带的终止句读（「客户续约是否完成？」）保留，其后不再叠加分隔符
    kept = evidence + ([rest] if rest else [])
    return _join_evidence_parts(kept) if kept else None


_QUOTE_TAILS = _SENTENCE_ENDS + "，,"  # 右引号之后、仍属于这句引文的前导句读
_QUOTE_MARK_CHARS = "“”「」"  # 配对引号字符（检测视图让位/移除的同一字符集）
_QUOTE_CLOSING = {"“": "”", "「": "」"}
# 完整宿主短语起点的边界字符：宿主匹配不从普通前缀文字中间起（「某基金在年报中“…”」
# 的「某」不是宿主的一部分，宿主整体不判死）
_HOST_BOUNDARY_CHARS = frozenset(
    _SENTENCE_ENDS + "，,、：:！?…—（）()【】《》\t \r\n" + _QUOTE_MARK_CHARS + "‘’『』\"'"
)
# 机构主体引文（终读各检测视图共用的归属边界）：开引号紧挨第三方机构主体，可带一个普通
# 时间与一个时态 token（history：主体的历史语境）、一个已知材料的出处修饰——「大股东已
# “减持至4%”」「该基金去年曾“买入300股，随后卖出全部持仓”」「该基金在年报中“卖出全部
# 持仓”」；主体词表、时间语法与材料词表和持有判断同一份。引文里的谓语链由共享守卫判定
# （actor_fact_spans）。
_ACTOR_ASPECT = r"(?:已经|已|曾)"
_ACTOR_BEFORE_QUOTE_RE = re.compile(
    rf"{_ACTOR_SUBJECT}(?:\s*(?P<history>{_ACTOR_ASPECT}\s*(?:{_ORDINARY_TIME})?"
    rf"|{_ORDINARY_TIME}\s*(?:{_ACTOR_ASPECT})?))?(?:\s*在(?:年报|{_MATERIAL_TAILS})中)?\s*$"
)


def _strip_marks(segment: str) -> tuple[str, List[int]]:
    """段落只去掉配对引号字符本身后的检测视图（引文内容留在视图里，嵌套指令链完整
    可见），mapping[检测下标] = 段内原下标。"""
    chars: List[str] = []
    mapping: List[int] = []
    cursor = 0
    for left, right in _quote_spans(segment):
        chars.append(segment[cursor:left])
        mapping.extend(range(cursor, left))
        chars.append(segment[left + 1:right])
        mapping.extend(range(left + 1, right))
        cursor = right + 1
    chars.append(segment[cursor:])
    mapping.extend(range(cursor, len(segment)))
    return "".join(chars), mapping


def _quote_aware_guard_intervals(text: str, rules: tuple[re.Pattern[str], ...]) -> List[tuple[int, int]]:
    """终读整段的完整语句守卫区间（原文坐标，引文结构感知，排序合并）。

    各遍共用 manager_writeup.directive_intervals 同一识别真源，守卫看到的是完整原句：
    - 压缩视图（引号字符移除）就是未加引文的同一语句，守卫在它上面的区间是原守卫对这
      句话的判定；
    - 每个引文内容单独一遍（内层引号让位，嵌套指令链完整可见）、引号字符让成句读边界
      的归一视图一遍，让守卫看到深层引文里的祈使与隔着引文的触发/动作。
    文献位置在完整原文上一次求出，各视图同样让位：紧邻评级语境的评级标签（含评级谓语
    与评级迁移，情报侧同一遮蔽助手）。机构主体紧挨开引号时，引文里承接主体谓语链的
    动作命中是该主体的行为而不是读者指令（共享守卫 actor_fact_spans 在该引文的检测
    视图上判定一次：触发→动作与带明确祈使头的命中永不归属），这份标注映射到每个视图
    交回同一命中判定，不在展示层另做一套覆盖。影子（等长对齐：引文内已识别的指令字节
    保留、研究字节与引号让位）只负责引文内指令与引文外触发/承接动作的并列承接，结果
    裁剪到引号外的普通字节。区间并集即权威删除范围；引文外壳的去留由其内容的存活字节
    决定。
    """
    from bisect import bisect_left

    from src.deep_research_dims.manager_writeup import (
        _merge_intervals,
        _segment_ranges,
        actor_fact_spans,
        directive_intervals,
    )

    spans = _quote_spans(text)
    if not spans:
        return []
    # 文献位置：完整原文上一次求出（评级引用遮蔽，只遮蔽标签本身、坐标不变）
    cited = {index for index, (char, masked) in enumerate(zip(text, _mask_rating_citations(text))) if char != masked}

    def _view(segment: str, at) -> str:
        """检测视图（坐标不变）：文献位置让成空白；at（视图下标）= 原文下标。"""
        return "".join(" " if at(position) in cited else char for position, char in enumerate(segment))

    def _in(at: List[int], found: List[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
        """原文坐标的区间映射到以 at（视图下标 → 原文下标）为坐标的视图。"""
        mapped = []
        for left, right in found:
            low, high = bisect_left(at, left), bisect_left(at, right)
            if low < high:
                mapped.append((low, high))
        return tuple(mapped)

    def _content(opened: int, closed: int) -> tuple[str, List[int]]:
        stripped, mapping = _strip_marks(text[opened + 1:closed])
        return stripped, [opened + 1 + position for position in mapping]

    plain_at = [index for index, char in enumerate(text) if char not in _QUOTE_MARK_CHARS]

    # 机构主体引文（任意引号层级）里的归属命中：在各自的检测视图上判定一次，记回原文坐标
    attributed: List[tuple[int, int, bool]] = []
    stack: List[int] = []
    for index, char in enumerate(text):
        if char in _QUOTE_CLOSING:
            stack.append(index)
        elif stack and char == _QUOTE_CLOSING[text[stack[-1]]]:
            opened = stack.pop()
            owner = _ACTOR_BEFORE_QUOTE_RE.search(text[:opened])
            if owner:
                attributed.append((opened, index, bool(owner.group("history"))))
    facts: List[tuple[int, int]] = []
    for opened, closed, historical in attributed:
        stripped, at = _content(opened, closed)
        facts.extend(
            (at[left], at[right - 1] + 1)
            for left, right in actor_fact_spans(_view(stripped, at.__getitem__), historical)
        )

    # 完整语句守卫：原守卫对这句话（未加引号）的判定
    full = directive_intervals(
        _view("".join(text[index] for index in plain_at), plain_at.__getitem__),
        rules, facts=_in(plain_at, facts),
    )
    # 局部锚点：每个引文内容一遍、归一视图一遍
    content_intervals: List[List[tuple[int, int]]] = []
    intervals: List[tuple[int, int]] = []
    for opened, closed in spans:
        stripped, at = _content(opened, closed)
        content_intervals.append([
            (at[left], at[right - 1] + 1)
            for left, right in directive_intervals(_view(stripped, at.__getitem__), rules, facts=_in(at, facts))
        ])
    normalized = "".join("，" if char in _QUOTE_MARK_CHARS else char for char in text)
    intervals.extend(
        directive_intervals(_view(normalized, lambda position: position), rules, facts=tuple(facts))
    )
    # 压缩视图上的完整语句区间映射回原文；跟随开引号的冒号出处片段（「旧稿记载：」）
    # 截断清扫，出处跟随存活引文保留
    clause_ranges = _segment_ranges(text)
    for left, right in full:
        origin_left = plain_at[left]
        origin_right = plain_at[right] if right < len(plain_at) else len(text)
        for q_opened, _q_closed in spans:
            if not origin_left < q_opened < origin_right:
                continue
            clause_start = next(
                (start for start, end in clause_ranges if start <= q_opened <= end), origin_left
            )
            if text[clause_start:q_opened].rstrip().endswith(("：", ":")):
                origin_left = max(origin_left, q_opened)
                break
        if origin_left < origin_right:
            intervals.append((origin_left, origin_right))
    # 影子：等长对齐，指令字节保留、研究字节与引号让位（开引号让成句读边界供子句
    # 起首锚使用，闭引号让成空白使并列承接不被子句边界切断）；引文内容以句末标点
    # 收尾时该句读原样保留（按去尾随空白后的末字节判定），历史指令的清理不越过
    # 完整引文吃其后的普通句子
    shadow = list(text)
    for (opened, closed), covered in zip(spans, content_intervals):
        shadow[opened] = "，"
        shadow[closed] = " "
        for index in range(opened + 1, closed):
            shadow[index] = " "
        trimmed = text[opened + 1:closed].rstrip()
        if trimmed and trimmed[-1] in _SENTENCE_SPLIT_ENDS:
            shadow[opened + 1 + len(trimmed) - 1] = trimmed[-1]
        for left, right in covered:
            for index in range(max(left, opened + 1), min(right, closed)):
                shadow[index] = text[index]
    for left, right in directive_intervals("".join(shadow), rules):
        # 影子上的结果裁剪到引号外的普通字节
        cursor = left
        for q_opened, q_closed in spans:
            if cursor >= q_closed + 1 or right <= q_opened:
                continue
            if cursor < q_opened:
                intervals.append((cursor, min(right, q_opened)))
            cursor = max(cursor, q_closed + 1)
        if cursor < right:
            intervals.append((cursor, right))
    return _merge_intervals(intervals)


def _plain_sentence_note(
    sentence: str, seen: set[str], rules: tuple[re.Pattern[str], ...], non_valuation: bool, attribution: bool = False
) -> str:
    """引号外的一个句子走终读原流程：守卫看的是未改写的原始句界；再按逗号子句剥除总评分/
    综合动作陈述（六维评分表与综合评级/规则表已有唯一出口），未改写的句子原文保留、改写
    时沿用原句读；合法非估值分支下拼回后精确去掉与模板「范围说明」同源的固定句（issue
    #64，清理保住原句读）；最后与已展示的结论内容按句子比较、同次终读内用同一个 seen
    去重。attribution：本句是紧挨引文的出处片段——守卫照常，最后一个子句（出处词）原样
    保留、不登记也不参与去重，它前面的普通子句仍走陈述剥除。"""
    from src.deep_research_dims.manager_writeup import research_text, segment_pieces

    cleaned, hit = research_text(sentence, rules)
    clauses = segment_pieces(cleaned)
    researches = [
        clause if attribution and piece == len(clauses) - 1 else _clause_research(clause, rules)
        for piece, (clause, _) in enumerate(clauses)
    ]
    kept_clauses: List[tuple[int, str, str]] = []  # （原子句序号, 保留文本, 其后句读）
    for piece, ((_, clause_end), research) in enumerate(zip(clauses, researches)):
        if research is not None:
            kept_clauses.append((piece, research, clause_end))
    if not kept_clauses:
        return ""
    untouched = not hit and len(kept_clauses) == len(clauses) and all(
        text_ == clauses[piece][0] for piece, text_, _ in kept_clauses
    )
    note = sentence.strip() if untouched else "".join(
        # 子句沿用其原有句读；其后还有被去掉的子句时以句号收尾。括注证据自带的
        # 终止句读原样保留，不叠加外壳分隔符
        text_ + ("" if text_.endswith(tuple(_SENTENCE_ENDS))
                 else (clause_end if position < len(kept_clauses) - 1 or piece == len(clauses) - 1 else "。"))
        for position, (piece, text_, clause_end) in enumerate(kept_clauses)
    )
    # 先拼成合法的完整注释（只处理陈述与标点），再对整段按句比较一次：含逗号的整句
    # 与已展示的标题/判断句同句时整句去掉，剥括注后出现的多个句子走同一判断。
    note = _without_non_valuation_scope(note, non_valuation)
    return note if attribution else _drop_seen(note, seen)


def _final_read_note(
    text: str, seen: set[str], rules: tuple[re.Pattern[str], ...], non_valuation: bool = False
) -> str:
    """终读总结的独有研究句（结论节终读段，issue #114 复审）。

    先按整段已配对的中文引文（“…”/「…」）划分引文与正文，配对引号作为展示结构原样输出
    一次。守卫在完整原句上识别一次指令（_quote_aware_guard_intervals：各检测视图共用
    manager_writeup.directive_intervals 同一识别真源与同一条文献边界，与旧 playbook 同一
    自然语言执行指令边界）——旧稿里被引用的历史评分、范围口径是证据，守卫只清除明确
    执行指令及其相连触发与承接动作；守卫未触及的引文连引号逐字输出，被触及的引文内容
    与普通正文按原文坐标字节级重组，引文整条被守卫清空时连同外壳一起去掉；右引号之后、
    仍属于这句引文的前导句读（“…”？/，/。）贴着引文输出，分隔句读的去留与
    research_text 装配同一口径（下一个子句区间没有存活内容时不留；整句被清除后，其前
    存活的正文已收口时不再重复一次收口）。

    引号外的正文随后逐句走 _plain_sentence_note 的展示清理：总评分/综合动作陈述剥除、
    合法非估值分支的固定范围句清理与 seen 去重只作用于普通正文。紧挨引文之前、原句尚未
    结束的出处片段（「旧草案记载：」）跟随引文：守卫照常但不参与去重，它前面的普通子句
    仍走陈述剥除；引文被守卫整条清空时，只剩尾部冒号出处子句随之去掉，其余普通事实文字
    保留、不因紧挨引文的开引号而被吞掉（「境内公司仍未验收“…”」）。没有引文的段落与
    原有逐句流程逐字相同。
    """
    from src.deep_research_dims.manager_writeup import _segment_ranges, segment_pieces

    spans = _quote_spans(text)
    if not spans:
        return "".join(
            _plain_sentence_note(sentence, seen, rules, non_valuation)
            for sentence, _, _ in _sentence_pieces(text)
        )

    intervals = _quote_aware_guard_intervals(text, rules)
    dead = bytearray(len(text))
    guarded = bytearray(len(text))  # 守卫区间的原始触及范围（不含之后的句读整理）
    for left, right in intervals:
        for index in range(left, right):
            dead[index] = guarded[index] = 1

    # 配对引号字符与其引文同生共死；随后的分隔句读判定以同一存活口径为准，死引文的
    # 外壳不撑活所在子句区间。守卫没有触及的引文原样存活——引号本身可以是独立的引用
    # 材料（「旧表格里的“？”标记」）；被守卫触及的引文只剩句读时才不留空外壳
    mark_state: Dict[int, bool] = {}

    def _kill_owner(opened: int, closed: int) -> None:
        """整条被清除引文的机构主体宿主短语与尾随句读随死（句段边界之后的完整归属短语，
        匹配不从普通前缀文字中间起；宿主之前的独立事实与文字保留）。"""
        for start, end in _segment_ranges(text):
            if start <= opened < end:
                host = _ACTOR_BEFORE_QUOTE_RE.search(text[start:opened])
                if host and (
                    host.start() == 0
                    or text[start + host.start() - 1] in _HOST_BOUNDARY_CHARS
                ):
                    for position in range(start + host.start(), opened):
                        dead[position] = 1
                    tail = closed + 1
                    while tail < len(text) and text[tail] in _QUOTE_TAILS:
                        dead[tail] = 1
                        tail += 1
                break

    def _collect_marks(segment: str, offset: int) -> Dict[int, bool]:
        marks: Dict[int, bool] = {}
        for left, right in _quote_spans(segment):
            inner = _collect_marks(segment[left + 1:right], offset + left + 1)
            # 整条死亡的子引文已在子段递归里随宿主短语判死（死亡标记在同一自底向上遍历
            # 里先于本层存活评估完成），外层内容因此全死时本层外壳一并判死（不留
            # 「历史材料称：「」」类空壳引文），不另做嵌套枚举或重复宿主判定
            alive = not any(guarded[offset + position] for position in range(left, right + 1)) or any(
                (offset + position not in inner or inner[offset + position])
                and not dead[offset + position]
                and not segment[position].isspace()
                and segment[position] not in _SENTENCE_ENDS + "，,、；;：:"
                for position in range(left + 1, right)
            )
            marks[offset + left] = alive
            marks[offset + right] = alive
            if not alive:
                _kill_owner(offset + left, offset + right)
            marks.update(inner)
        return marks

    def byte_alive(index: int) -> bool:
        if index in mark_state:
            return mark_state[index]
        return not dead[index]

    def _closed_before(view: str, start: int, locate) -> bool:
        """视图 start 之前最近的存活非空白、非引号字符是否是句末句读。"""
        for before in range(start - 1, -1, -1):
            if (
                view[before].isspace() or view[before] in _QUOTE_MARK_CHARS
                or not byte_alive(locate(before))
            ):
                continue
            return view[before] in _SENTENCE_SPLIT_ENDS
        return False

    def _kill_seps(view: str, locate, *, mark_aware: bool = False, restore_tail: bool = False) -> None:
        """视图上的分隔句读按 research_text 装配同一口径去留：下一个子句区间没有存活
        内容、或此前没有任何存活区间时不留；整段没有存活内容时句尾句读不留。引文内容
        视图里，收尾子句整条被清空时其前一枚分隔句读按原边界收口保留（其后已无存活
        字节，与 research_text 的「前文。」收口同一位置）。内容视图不含引号字符，判定
        只看存活字节；原文视图按 mark_state 口径，死引文的外壳不撑活所在子句区间。"""
        ranges = _segment_ranges(view)
        flags = []
        for index, (start, sep) in enumerate(ranges):
            flags.append(any(
                (byte_alive(locate(position)) if mark_aware else not dead[locate(position)])
                and not view[position].isspace()
                for position in range(start, sep)
            ))
        for index, (start, sep) in enumerate(ranges):
            if sep >= len(view):
                continue  # 视图未以句读收尾：没有可去留的分隔句读
            position = locate(sep)
            # 整句被清除后留下的句末句读：其前存活的正文已以句末句读收口时，这枚句读
            # 属于被清除的句子，不再重复一次收口（其后另起的事实保持自己的句读）
            removed_tail = (
                mark_aware and not flags[index] and _closed_before(view, start, locate)
            )
            if index + 1 < len(ranges):
                if not (flags[index + 1] and any(flags[: index + 1])):
                    # 收口只认句末句读（research_text 的「前文。」同一位置）且其后没有
                    # 更晚的句末句读（否则由后者收口，不重复句号）；子句逗号照删
                    if (
                        restore_tail and index + 2 == len(ranges)
                        and any(flags[: index + 1]) and view[sep] in _SENTENCE_ENDS
                        and not any(ch in _SENTENCE_ENDS for ch in view[sep + 1:])
                    ):
                        continue
                    dead[position] = 1
                elif removed_tail:
                    dead[position] = 1
            elif not any(flags) or removed_tail:
                dead[position] = 1

    # 守卫没有触及的引文是完整的引用材料：不做句读整理，连引号逐字输出
    untouched = [
        not any(guarded[position] for position in range(opened, closed + 1))
        for opened, closed in spans
    ]
    for qid, (opened, closed) in enumerate(spans):  # 被触及引文内容的句读去留
        if untouched[qid]:
            continue
        content = text[opened + 1:closed]
        stripped, mapping = _strip_marks(content)
        _kill_seps(
            stripped,
            lambda position, mapping=mapping, opened=opened: opened + 1 + mapping[position],
            restore_tail=True,
        )

    mark_state = _collect_marks(text, 0)
    _kill_seps(text, lambda position: position, mark_aware=True)  # 引号外的普通正文

    quote_at: Dict[int, int] = {}
    for qid, (opened, closed) in enumerate(spans):
        for index in range(opened, closed + 1):
            quote_at[index] = qid

    out: List[str] = []
    buffer: List[str] = []

    def flush(attribution: bool = False) -> None:
        unit = "".join(buffer).strip()
        buffer.clear()
        if not unit:
            return
        if not any(_sentence_key(piece) for piece, *_ in _sentence_pieces(unit)):
            # 只剩句读的残余（指令整段清掉后的孤立句号）随前一个输出收口，不单独立句
            if out:
                out[-1] += unit
            return
        out.append(_plain_sentence_note(unit, seen, rules, non_valuation, attribution=attribution))

    index, total = 0, len(text)
    while index < total:
        qid = quote_at.get(index)
        if qid is not None:
            opened, closed = spans[qid]
            if mark_state[opened]:
                # 紧挨引文之前的未完句是出处片段，随引文一起输出（不参与去重）
                flush(attribution=True)
                body = text[opened + 1:closed] if untouched[qid] else "".join(
                    text[position] for position in range(opened + 1, closed) if byte_alive(position)
                ).strip()
                closing = body.rstrip()[-1:]
                emission = text[opened] + body + text[closed]
                cursor = closed + 1
                while cursor < total and quote_at.get(cursor) is None:
                    char = text[cursor]
                    if char.isspace():
                        cursor += 1
                        continue
                    if char not in _QUOTE_TAILS or dead[cursor]:
                        break
                    if closing and closing in _SENTENCE_ENDS and char == closing:
                        cursor += 1  # 引文已以同样的句读收尾：其后重复的句读不重复
                        continue
                    emission += char
                    cursor += 1
                out.append(emission)
                index = cursor
                continue
            # 引文整条被守卫清空：外壳与内容一并跳过；其前未完句只剩尾部冒号出处子句时随之去掉
            pieces = segment_pieces("".join(buffer))
            if pieces and pieces[-1][0].endswith(("：", ":")):
                head = "".join(clause + end for clause, end in pieces[:-1])
                buffer.clear()
                buffer.extend(head)
            index = closed + 1
            continue
        char = text[index]
        if not dead[index]:
            buffer.append(char)
            if char in _SENTENCE_SPLIT_ENDS:
                flush()
        index += 1
    flush()
    return "".join(out)


# 规则计划观察分支的固定文案由 builder 用 plan_dim 的同一模板生成；此处维持原
# 渲染边界做兼容识别与安全重拼——可信形态正则与重拼句都由同一模板派生，括号内
# violation/support 原值只验形态不透传，仅抽取观察锚重拼（issue #116 审查反例 1
# 及二轮审查：追加在尾部的指令、括号内的脏值不得借形态放行）。
_BUILDER_WATCH_ENTRY_RE = re.compile(
    "^" + RELATION_VIOLATION_ENTRY_TEMPLATE.format(violation="[^()（）]*", anchor=r"(\d+(?:\.\d+)?)") + "$"
)
_RELATION_VIOLATION_ENTRY_NOTE = RELATION_VIOLATION_ENTRY_TEMPLATE.replace("（{violation}）", "")
_SUPPORT_INVALID_ENTRY_PREFIX, _SUPPORT_INVALID_ENTRY_SUFFIX = SUPPORT_INVALID_ENTRY_TEMPLATE.split("{support}")
_SUPPORT_INVALID_ENTRY_NOTE = SUPPORT_INVALID_ENTRY_TEMPLATE.replace("（{support}）", "")
_DEFAULT_WATCH_NOTE = "未形成可执行点位方案，保留观察。"


def _builder_watch_entry_note(text: str) -> str:
    """规则计划观察分支入场说明的安全重拼。

    无有效点位时 position_strategy 是自由文本槽位，残留载荷可能携带
    「立即买入123.45」类执行指令。可信形态（builder 固定产出）之外的文本
    一律回退固定安全观察句，不当作观察条件展示：
    - 关系违规句：完整正则匹配（尾部锚定、括号内无括号、锚为纯数字），
      仅抽取锚数值重新拼固定文案，括号内 violation 原文不透传；
    - 支撑无效句：形态识别只用于选择固定文案，括号内脏值原文不透传。
    """
    if not text:
        return ""
    matched = _BUILDER_WATCH_ENTRY_RE.match(text)
    if matched:
        return _RELATION_VIOLATION_ENTRY_NOTE.format(anchor=matched.group(1))
    if text.startswith(_SUPPORT_INVALID_ENTRY_PREFIX) and text.endswith(_SUPPORT_INVALID_ENTRY_SUFFIX):
        return _SUPPORT_INVALID_ENTRY_NOTE
    return ""


def _is_builder_watch_note(text: str) -> bool:
    """规则观察分支风控常量的精确匹配（两条固定解释，无动态内容）。"""
    return text in BUILDER_WATCH_RISK_NOTES


def _rule_plan_table(
    plan: Any,
    data: Any,
    signal: Any,
    conclusion: Any,
    investment_available: bool,
    has_points: bool,
    historical_price_row: bool = False,
) -> List[Dict[str, str]]:
    """结论节规则作战计划表（issue #116）：技术点位与按持仓状态的操作合成一张表。

    可执行动作、点位及触发条件均来自规则计划事实，判定状态先行——has_points
    是视图对规则计划求过一次的有效点位判定（manager_writeup.plan_has_valid_points，
    点位关系判定含 plan_dim.sniper_relation_violation），与事件表尾注、买卖脚注
    同值：
    - 有效点位：编号行（T1-L/T1-R/T1-SL/T1-S1）带适用状态，点位与规则输出
      一致（补仓 T1-R 的适用状态是「首批成交后」——第二批补仓以首批已成交
      为前提，不是空仓动作）；入场计划、仓位、风险约束保留规则原文（含量比
      条件、止损锚点、实际持仓成本未知说明）；综合评级 T1-0 与现价对照行
      仅在此分支保留作为模拟盘台账基准（评级与现价在首屏已有）；
    - 仅有观察条件（status=ok 无有效点位）：position_strategy 自由文本槽位
      不盲信——只展示识别为规则观察分支产出的只读说明，仓位固定「观察」，
      不显示点位行，残留执行指令一律不渲染；表内不并排 T1-0 建仓语义
      （issue #116 终检：观察计划配合格建仓结论时两者同表矛盾）；
    - 未完成（degraded）/未选（skipped）：只显示对应状态说明；残留载荷
      （点位/入场/风控命令/仓位）一律不渲染，不在表内继续输出可操作点位。
      阶段决策 watch_conditions 含「跌破止损位无条件执行」类执行文案
      （phase_dim 固定产出），无有效计划的表内不借其整列表。
    """

    def _row(row_id: str, scope: str, item: str, detail: Any) -> Dict[str, str]:
        text = str(detail).strip() if detail is not None else ""
        return {
            "id": row_id,
            "scope": scope,
            "item": item,
            "detail": _md_cell(text) if text else "N/A",
        }

    rows: List[Dict[str, str]] = []

    strategy = getattr(plan, "position_strategy", None)
    entry = str(getattr(strategy, "entry_plan", "") or "").strip()
    position = str(getattr(strategy, "suggested_position", "") or "").strip()
    risk = str(getattr(strategy, "risk_control", "") or "").strip()

    if has_points:
        # 综合评级行：与技术参考分开标注；依据不足时如实标注，不冒充有效评级。
        conclusion_obj = getattr(conclusion, "conclusion", None)
        if investment_available and conclusion_obj:
            action = str(getattr(conclusion_obj, "action", "") or "").strip() or "观察"
            rating_bit = (
                f"评级：{getattr(signal, 'rating', 'N/A')} ｜ 置信度：{getattr(signal, 'confidence', 'N/A')}"
            )
        else:
            action = "观察"
            rating_bit = "评级：依据不足（综合评级不可用）"
        action_desc = _PLAN_ACTION_DESC.get(action, "建议观望等待")
        rows.append(_row("T1-0", "—", "综合评级（非技术参考）", f"{action}（{action_desc}）｜ {rating_bit}"))
        cur_price = getattr(
            getattr(getattr(data, "perspective", None), "price_position", None), "current_price", None
        )
        # 市场价不可用时保留历史收盘对照但明确非实时现价（与首屏统一判定同一
        # 实际状态），正常有现价报告的字样不变。
        price_label = "历史收盘参考（非实时现价）" if historical_price_row else "现价"
        rows.append(_row("—", "—", price_label, cur_price if cur_price is not None else "N/A"))
        sniper = plan.sniper_points
        rows.extend([
            _row("T1-L", "空仓/未入场", "首批入场", sniper.ideal_buy),
            _row("T1-R", "首批成交后", "补仓", sniper.secondary_buy),
            _row("T1-SL", "已持仓（参考）", "止损", sniper.stop_loss),
            _row("T1-S1", "已持仓（参考）", "止盈", sniper.take_profit),
            _row("—", "空仓/未入场", "入场计划（触发与观察纪律）", entry),
            _row("—", "所有状态", "仓位建议", position),
            _row("—", "所有状态", "风险约束（止损锚定首批入场成本）", risk),
        ])
        return rows

    if getattr(plan, "status", None) == "ok":
        rows.append(_row(
            "—", "所有状态", "观察条件（未形成可执行点位）",
            _builder_watch_entry_note(entry) or _DEFAULT_WATCH_NOTE,
        ))
        rows.append(_row("—", "所有状态", "仓位建议", "观察"))
        rows.append(_row("—", "所有状态", "风险约束", risk if _is_builder_watch_note(risk) else ""))
        return rows

    status = getattr(plan, "status", None)
    if status == "skipped":
        rows.append(_row("—", "所有状态", "规则计划状态", "本报告未选择生成规则计划；本次不提供操作点位。"))
    elif status == "degraded":
        reason = _sanitize_reason(getattr(plan, "degraded_reason", None))
        rows.append(_row(
            "—", "所有状态", "规则计划状态",
            f"规则计划未完整完成（{reason}）；本次不提供操作点位，保留观察。",
        ))
    else:
        rows.append(_row("—", "所有状态", "规则计划状态", "本报告未生成有效规则计划；本次不提供操作点位。"))
    return rows


# 规则提示条款：「操作条件只引用/见/以（本）报告规则作战计划（为准）」。语义由事件
# 表尾注说明一次（issue #115；规格「表尾说明一次」），日历预案、可能结果、经理核验
# 与旧 playbook 共用这一显示边界——精确形态匹配单个句读条款，不做语义模糊判断。
_RULE_HINT_CLAUSE_RE = re.compile(
    r"操作条件(?:只引用|见|以)?(?:本)?(?:报告)?(?:规则)?作战计划(?:为准)?[。．.；;！!？?]*"
)


def _join_evidence_parts(parts: List[str]) -> str:
    """证据片段按顺序重接：自带终止句读（问号/句号等）的证据其后不再叠加分隔符
    （「合同是否完成？订单尚未验收。」），其余以「，」连接。"""
    return "".join(
        part if last or part.endswith(tuple(_SENTENCE_ENDS)) else part + "，"
        for last, part in ((index == len(parts) - 1, part) for index, part in enumerate(parts))
    )


def _join_clause_pieces(pieces: List[tuple[str, str]]) -> str:
    """条款（句段, 其后句读）去重幸存后的重拼：独立陈述条款之间以「；」区分，末条
    保留自身的终止句读（问句/感叹句不因在末条前被降成分号，如「是否已完成回款？
    核对客户合同。」），其后条款已被去掉时悬挂的分隔分号收成句号；其余条款间分隔
    或无句读补「；」；条件+动作原子条款内部的逗号保持原样。"""
    joined: List[str] = []
    for index, (clause, punctuation) in enumerate(pieces):
        last = index == len(pieces) - 1
        if last:
            joined.append(clause + (punctuation if punctuation.endswith(tuple(_SENTENCE_SPLIT_ENDS)) else "。"))
        elif punctuation.endswith(("？", "?", "！", "!")):
            joined.append(clause + punctuation)
        else:
            joined.append(clause + "；")
    return "".join(joined)


def _strip_rule_hints(text: str) -> str:
    """按句读条款去掉规则提示（半角分号/逗号同样分隔，数字内的逗号不切），同条独有核验
    保留；条款边界走同一原子入口，条件+动作不被拆改（条件内部已有的逗号保持原样），
    规则提示连同其专有的条件一起取掉；无提示条款时原文保全。"""
    from src.deep_research_dims.manager_writeup import segment_pieces

    text = str(text or "").strip()
    if not any(_RULE_HINT_CLAUSE_RE.fullmatch(clause) for clause, _ in segment_pieces(text)):
        return text
    kept = _atomic_clause_pieces(text)
    return _join_clause_pieces(kept) if kept else ""

# 已知同义核验动词（issue #115 审查：同事件内仅核验动词不同的动作按词面保守
# 归一）：「核验年报毛利率方向」与「复核年报毛利率方向」指向同一核验事实。
# 归一只取首个动词后的剩余词面精确相等，不做通用语义匹配、不做全局去重；
# 动词表只收领域明确的核验同义词（「对照」等复合句式起首不过宽归入），
# 表外或非动词起首的文本原样保留。


def _verify_action_normal_form(text: str) -> str:
    """核验动作的保守归一词面（只作比较键）：已知同义核验动词起首时取动词后剩余词面，
    句末句读不计（「核验收货金额」与过滤提示后补句号的「复核收货金额。」归一相同）。
    条件原子条款仍是一个比较单位：条件连同其衔接标点留在同一个键里，只对条件之后
    的动作开头应用同一动词归一（「若投产顺延，核验订单交期」与「若投产顺延，核对
    订单交期」同键），有条件与无条件的键不同、不互相合并。"""
    stripped = str(text or "").strip().rstrip(_SENTENCE_ENDS)
    condition = ""
    if _CONDITIONAL_CLAUSE_RE.match(stripped):
        from src.deep_research_dims.manager_writeup import segment_pieces

        pieces = segment_pieces(stripped)
        if len(pieces) > 1:
            condition = pieces[0][0] + pieces[0][1]
            stripped = "".join(clause + punctuation for clause, punctuation in pieces[1:])
    for verb in _VERIFY_ACTION_VERBS:
        if stripped.startswith(verb):
            return condition + stripped[len(verb):]
    return condition + stripped


def _pending_row(source_name: str, text: str) -> Dict[str, str]:
    """待定事项行素材：无对应日历事件的核验动作或路径 playbook（统一提示）。"""
    return {
        "event": _md_cell(f"{source_name}（路径跟踪事项）" if source_name else "独立跟踪事项"),
        "date": "待定",
        "outcomes_md": "—",
        "plans_md": _md_cell(text),
    }


# 条件连词起头的核验条款：与其后逗号衔接的动作视为同一原子条款（三来源共用的比较
# 边界），已有同动作时条件句不被摘掉谓词留成残句（「若越南工厂投产顺延，核对订单
# 交期」整条与已有「核对订单交期」比较）。保守起头词表，不含「如」「当」等列举/
# 时间歧义字。
_CONDITIONAL_CLAUSE_RE = re.compile(r"^(?:若|如果|一旦|待|倘若|若是)")


def _atomic_clause_pieces(text: str) -> List[tuple[str, str]]:
    """括号外句读切分并把条件连词起头的条款与其后逗号衔接的动作合并为原子条款：
    事件去重的比较种子、去重候选与规则提示剔除共用的唯一边界，同一事件里条件版与
    无条件版按各自条款键区分，日历、经理与旧 playbook 三来源同键。

    拼入条件时遇到精确形态的规则提示条款即断开（提示由表尾统一说明，不进入条款）：
    条件后只带提示时两者一起取掉，不生成条件残句；已带核验的原子保留完整的条件+动作
    （「若越南工厂投产顺延，核对订单交期，操作条件…为准。」）；提示之后逗号衔接的
    动作仍承接同一条件，但下一段自己起新条件时是独立条款——前条件照常结束、没有
    核验的前条件连提示一起取掉。已带动作的原子遇到下一条自己起新条件即结束（无论
    其前是否跳过提示），不把新条件及其核验拼入；没有独立新条件的后续核验照旧并入。"""
    from src.deep_research_dims.manager_writeup import segment_pieces

    pieces = segment_pieces(text)
    clauses: List[tuple[str, str]] = []
    for index, (clause, punctuation) in enumerate(pieces):
        hint = _RULE_HINT_CLAUSE_RE.fullmatch(clause) is not None
        previous = clauses[-1] if clauses else None
        if (
            previous is not None
            and _CONDITIONAL_CLAUSE_RE.match(previous[0])
            and previous[1] in ("，", ",")
        ):
            bare = len(segment_pieces(previous[0])) == 1
            if hint:
                # 提示以逗号延续且其后不是另起的新条件时，下一段才承接这个条件
                inherits = (
                    punctuation in ("，", ",")
                    and index < len(pieces) - 1
                    and not _CONDITIONAL_CLAUSE_RE.match(pieces[index + 1][0])
                )
                if bare:
                    # 条件后只有提示（或提示后另起新条件）：裸条件专属于这条提示，一起取掉；
                    # 承接时条件留在原位等待并入
                    if not inherits:
                        clauses.pop()
                else:
                    # 已带核验的原子继承提示的句读；提示以逗号延续但下一段另起新条件
                    # （或提示已是末段）时以句号收尾，承接时其后的动作照旧并入
                    closes = punctuation in ("，", ",") and not inherits
                    clauses[-1] = (previous[0], "。" if closes else punctuation)
            elif not bare and _CONDITIONAL_CLAUSE_RE.match(clause):
                # 已带动作的原子到此结束：下一条自己起新条件，是独立条款
                clauses.append((clause, punctuation))
            else:
                clauses[-1] = (previous[0] + previous[1] + clause, punctuation)
            continue
        if not hint:
            clauses.append((clause, punctuation))
    return clauses


def _unique_clauses(text: str, shown: set[str]) -> str:
    """按句读条款顺序登记并去掉已展示的同义条款（日历自带预案、经理核验并入、同路径
    旧 playbook 共用）：全部重复返回空串，部分重复按条款连接重拼独有条款，无重复时
    原文返回。条款边界与种子同一原子入口（_atomic_clause_pieces）；比较键沿用已知
    同义核验动词的归一，金额与标点沿括号/数字安全的句段边界。"""
    clauses = _atomic_clause_pieces(text)
    unique: List[tuple[str, str]] = []
    for clause, punctuation in clauses:
        key = _verify_action_normal_form(clause)
        if key not in shown:
            shown.add(key)
            unique.append((clause, punctuation))
    if not unique:
        return ""
    return text if len(unique) == len(clauses) else _join_clause_pieces(unique)


def _calendar_prose(text: str, rules: tuple[re.Pattern[str], ...]) -> str:
    """日历两列（应对预案与可能结果）共用的成文清理：先按视图内同一份规则文本去掉当前
    报告规则计划/阶段决策的镜像（只以规则文本为匹配模式，采纳阶段已通过的评级引用等
    原文逐字保留），再去掉由表尾统一说明的规则提示条款；各列只保留自己的去重与排列。"""
    from src.deep_research_dims.manager_writeup import research_text

    return _strip_rule_hints(research_text(str(text), rules, only_rules=True)[0])


def _calendar_plans(event: Any, rules: tuple[re.Pattern[str], ...] = ()) -> List[str]:
    """日历事件自带的研究核验/跟踪预案：与可能结果列共用成文清理（_calendar_prose），
    同一事件内同义条款只留第一条。"""
    shown: set[str] = set()
    plans: List[str] = []
    for item in (getattr(event, "plans", None) or []):
        plan = _unique_clauses(_calendar_prose(item, rules), shown)
        if plan:
            plans.append(plan)
    return plans


def _merge_path_verifications(
    calendar: List[Any], money_paths: Optional[List[Dict[str, Any]]],
    rules: tuple[re.Pattern[str], ...] = (),
) -> tuple[List[List[str]], List[Dict[str, str]]]:
    """每个事件的完整研究核验/跟踪预案（日历预案 + 并入的经理核验）与独立待定事项（issue #115）。

    回指精确化：event_ref 是波 B 契约注入的日历稳定编号（1 起），编号落在
    日历范围内才并入对应事件行的核验清单。去重按事件各自进行（同文异事件
    各自保留）：同一事件内与已有预案/已并入动作 exact 相同、或仅已知同义
    核验动词不同（词面归一相同）时合并，各自独有证据保留。待定事项单独
    精确去重。编号缺失/越界/日历为空时保留独立待定事项（不猜测文字对应、
    不新增模型请求）。

    playbook 与本路径已呈现核验内容按完整条款比对（中文句读确定性切分）：
    无条款可归并时整条原文保全为待定（旧形态不丢失）；部分条款与已呈现动作
    归一相同时只保留剩余独有条款（已关联动作不再在待定整句重复）；全部条款
    已覆盖则不再输出。规则提示条款在日历预案、可能结果、经理核验与旧 playbook
    里统一剔除，语义由事件表尾注说明一次。交易指令守卫已在视图入口执行一次
    （qualified_manager_writeup → strip_directives，playbook 与结构化核验
    同一入口，issue #115 复审），本层拿到的 money_paths 已净化，只做归并比对。
    """
    # 每个事件的完整预案与已展示条款键：日历自带预案（已去提示、去同义、条件+动作
    # 原子化）在前，经理并入动作在后；种子沿用同一原子分词入口，不再按原始句读拆键
    existing: List[List[str]] = [_calendar_plans(ev, rules) for ev in calendar]
    shown = [
        {_verify_action_normal_form(clause) for plan in plans for clause, _ in _atomic_clause_pieces(plan)}
        for plans in existing
    ]
    pending: List[Dict[str, str]] = []
    pending_seen: set[str] = set()
    for path in money_paths or []:
        path_name = str((path or {}).get("name") or "").strip()
        presented: set[str] = set()
        for item in (path or {}).get("verifications") or []:
            action = _strip_rule_hints(str((item or {}).get("action") or ""))
            if not action:
                continue
            presented.add(action)
            ref = (item or {}).get("event_ref")
            if isinstance(ref, int) and not isinstance(ref, bool) and 1 <= ref <= len(calendar):
                index = ref - 1
                merged_action = _unique_clauses(action, shown[index])
                if merged_action:
                    existing[index].append(merged_action)
            elif action not in pending_seen:
                pending_seen.add(action)
                pending.append(_pending_row(path_name, action))
        playbook = _strip_rule_hints((path or {}).get("playbook") or "")
        if not playbook or playbook in presented or playbook in pending_seen:
            continue
        # 与本路径已呈现核验内容按句读条款比对（_unique_clauses）：无重叠时整条原文
        # 保全（旧形态不丢失），部分重叠只保留剩余独有条款（已呈现动作不重复），全部
        # 已呈现则不再输出。
        unique_text = _unique_clauses(
            playbook,
            {_verify_action_normal_form(clause) for text in presented for clause, _ in _atomic_clause_pieces(text)},
        )
        if unique_text and unique_text not in pending_seen:
            pending_seen.add(unique_text)
            pending.append(_pending_row(path_name, unique_text))
    return existing, pending


def _event_plans_view(
    intel: Any, money_paths: Optional[List[Dict[str, Any]]] = None,
    rules: tuple[re.Pattern[str], ...] = (),
) -> tuple[List[Dict[str, Any]], bool]:
    """事件日历视图（issue #40；issue #68 语义收敛；issue #115 并入路径核验）：
    日期/事件/可能结果/研究核验跟踪四列表格素材与「存在独立跟踪事项」事实。

    date 经清洗；结果与核验动作是独立清单，数量不等时不逐项配对，
    各自按原顺序编号（模板见 event_plans.j2）；独立交易指令已在采用边界
    （_parse_intel）对两列整条拒绝并写入 truncation_notes。日历两列在采纳阶段
    没有同报告规则上下文，此层两列共用同一成文清理：按视图内同一份规则文本
    （rule_statements）去掉与当前报告规则计划/阶段决策同源的原文及依附部分，再去掉
    由表尾说明一次的规则提示——独有证据、顺序与日期保留，规则原文仍由规则作战
    计划表承载。路径核验事项
    按稳定编号并入对应事件行，无法确认对应的保留为「待定」独立事项行。
    存在判定用合并事实（bool(pending)），不用中文显示字符串反查表格。
    """
    calendar = getattr(intel, "event_calendar", []) or []
    plans_by_event, pending = _merge_path_verifications(calendar, money_paths, rules)
    out = []
    for index, ev in enumerate(calendar):
        outcomes = [
            kept for outcome in (getattr(ev, "outcomes", None) or [])
            if (kept := _calendar_prose(outcome, rules))
        ]
        plans = plans_by_event[index]
        out.append(
            {
                "event": _md_cell(str(getattr(ev, "event", "") or "").strip()),
                "date": _md_cell(_clean_event_date(getattr(ev, "date", None))),
                "outcomes_md": "<br>".join(
                    f"{i}. {_md_cell(o)}" for i, o in enumerate(outcomes, 1)
                )
                or "—",
                "plans_md": "<br>".join(
                    f"{i}. {_md_cell(p)}" for i, p in enumerate(plans, 1)
                )
                or "—",
            }
        )
    out.extend(pending)
    return out, bool(pending)


def _degraded_note(
    dim: Any, cascade_redirect: bool = False, *, brief: bool = False, include_gaps: bool = False
) -> str:
    """维度降级注记；cascade_redirect 时估值级联主因经同一出口剥级联改回指
    走势（issue #115 复审：完整主因与受影响章节只在走势一处，独有原因保留）。

    include_gaps（brief 态）：同一行追加该维度 data_gaps 的真实缺口名，
    替代以通用缺口文案顶替实际降级原因的做法（#129 复审）。"""
    status = getattr(dim, "status", "ok")
    if status == "degraded":
        reason = _cascade_redirect_reason(
            _sanitize_reason(getattr(dim, "degraded_reason", None)), cascade_redirect
        )
        if brief:
            note = f"> 资料说明：{reason.rstrip('。')}。"
            gaps = getattr(dim, "data_gaps", None) if include_gaps else None
            if gaps:
                # 「资料缺口」而非「未纳入评分」：data_gaps 含资产负债结构等
                # 从不进入五个评分组件的条目，不能宣称其直接影响评分。
                note += f"资料缺口：{'、'.join(map(str, gaps))}。"
            return note
        return f"本节研究尚未完整完成：{reason}。结论请结合本节资料及限制阅读。"
    if status == "skipped":
        return "本节未选择生成，未参与本次研究；默认字段不代表分析结论。"
    return ""


def _dim_indicator_md(six_dim: Any, dim_name: str, dedupe_researcher_text: Optional[str] = None) -> str:
    """六维中某维度指标的预格式化 markdown 行（模板直接输出）。

    dedupe_researcher_text：该维度研究员叙述（issue #117 定向去重）。指标
    basis=llm 且摘要恰为该叙述的前缀截断（``_researcher_score`` 的构造形态）
    时跳过该行——分节正文已完整承载同一叙述，评分依据仍在评分表；规则摘要
    （缠论规则回退、罗盘等）与兜底文案不匹配，原样保留。不做模糊相似度。
    """
    framework = getattr(six_dim, "framework", None)
    if not framework:
        return ""
    source = str(dedupe_researcher_text or "").strip()
    lines: List[str] = []
    for d in framework.dimensions:
        if d.dimension != dim_name:
            continue
        for i in d.indicators:
            summary = str(getattr(i, "summary", "") or "").strip()
            if (
                source
                and summary
                and str(getattr(i, "basis", "") or "") == "llm"
                and source.startswith(summary)
            ):
                continue
            gap = "（缺口）" if getattr(i, "data_gap", False) else ""
            lines.append(
                f"- {i.name}（权重 {round(i.weight * 100)}%）：{i.score} 分 —— {i.summary}{gap}"
            )
    return "\n".join(lines)


def _dedup_history_rows(history: Any, cap: int = 5) -> List[Any]:
    """同日同结论去重（缓存命中会反复写 journal 导致历史刷屏），最多留 cap 条。"""
    seen = set()
    rows: List[Any] = []
    for r in getattr(history, "rows", []) or []:
        key = (str(r.created_at)[:10], str(r.rating_hint), str(r.one_sentence))
        if key in seen:
            continue
        seen.add(key)
        rows.append(r)
    return rows[:cap]


def _pct(value: Any) -> str:
    """机器胜率（0-1 小数）→ 投资人可读百分比；非数值原样返回。"""
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return str(value)


def _num(value: Any, digits: int = 2) -> str:
    """机器精度数字收敛；非数值原样返回。"""
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _bayes_summary(bayesian: Any) -> str:
    """贝叶斯链投资人可读一行（胜率百分比化，Edge 收敛两位）。"""
    b = getattr(bayesian, "bayesian", None)
    if not b:
        return ""
    line = (
        f"- 先验胜率 {_pct(getattr(b, 'prior_p', None))} → 后验胜率 {_pct(getattr(b, 'posterior_p', None))}"
        f" ｜ 认知差 Edge {_num(getattr(b, 'edge', None))}"
        f" ｜ 仓位建议：{getattr(b, 'position_suggestion', None) or 'N/A'}"
    )
    return line


def _to_float(value: Any) -> Optional[float]:
    """宽松转 float；None/非数值/布尔返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _upside_pct(expected_value: Any, current_price: Any) -> Optional[float]:
    """隐含空间 % =（期望值 - 现价）/ 现价；输入不成立返回 None。"""
    ev = _to_float(expected_value)
    price = _to_float(current_price)
    if ev is None or price is None or price <= 0:
        return None
    return round((ev - price) / price * 100, 1)


def _ev_sensitivity(scenarios: Any) -> str:
    """期望值 3×3 敏感性矩阵（全规则）：中性锚 ±10% × 中性概率 40/50/60%。

    回答卖方式问题「情景假设松动能动摇结论吗」。中性概率取 p 时，
    乐观/悲观按原比例瓜分剩余 (1-p)。任一情景缺失即返回空串。
    """
    scs = getattr(getattr(scenarios, "scenarios", None), "scenarios", None)
    if not scs or len(scs) < 3:
        return ""
    by_type: Dict[str, Any] = {}
    for s in scs:
        by_type.setdefault(str(getattr(s, "type", "")), s)
    bull = by_type.get("optimistic") or by_type.get("bullish")
    neutral = by_type.get("neutral")
    bear = by_type.get("pessimistic") or by_type.get("bearish")
    if not (bull and neutral and bear):
        return ""
    n_anchor = _to_float(getattr(neutral, "value_anchor", None))
    b_prob = _to_float(getattr(bull, "probability", None))
    n_prob = _to_float(getattr(neutral, "probability", None))
    r_prob = _to_float(getattr(bear, "probability", None))
    b_anchor = _to_float(getattr(bull, "value_anchor", None))
    r_anchor = _to_float(getattr(bear, "value_anchor", None))
    if None in (n_anchor, b_prob, n_prob, r_prob, b_anchor, r_anchor):
        return ""
    if (
        n_prob <= 0 or n_prob >= 1 or (b_prob is not None and r_prob is not None and b_prob + r_prob <= 0)
    ):  # type: ignore[operator]
        return ""

    # 上面的 None in 检查已排除 None，但 pyright 推不动，加 isinstance narrow：
    assert n_anchor is not None and b_anchor is not None and r_anchor is not None
    n_anchor_f: float = n_anchor
    shifts = [
        ("中性锚 -10%", n_anchor_f * 0.9),  # type: ignore[operator]
        ("中性锚不变", n_anchor_f),  # type: ignore[operator]
        ("中性锚 +10%", n_anchor_f * 1.1),  # type: ignore[operator]
    ]
    probs = [0.4, 0.5, 0.6]
    header = "| 期望值（现价对照） | " + " | ".join(f"中性概率 {int(p * 100)}%" for p in probs) + " |"
    sep = "|" + "---|" * (len(probs) + 1)
    rows = [header, sep]
    b_anchor_f2: float = b_anchor
    r_anchor_f2: float = r_anchor
    for label, anchor in shifts:
        cells = []
        anchor_f: float = anchor
        for p in probs:
            rest = 1.0 - p
            ev = (
                b_anchor_f2 * (rest * b_prob / (b_prob + r_prob))  # type: ignore[operator]
                + anchor_f * p  # type: ignore[operator]
                + r_anchor_f2 * (rest * r_prob / (b_prob + r_prob))  # type: ignore[operator]
            )
            cells.append(f"{ev:.2f}")
        rows.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(rows)


# 估值快照行键（首屏旧财务快照的估值三列归入基本面分节，issue #117；
# ROE/增速四项由盈利/成长质量块承载，同一 profitability/growth_quality 源）。
# 市值无核验字段（估算市场值，未提供报告期）。
_VALUATION_SNAPSHOT_CELLS: List[tuple[str, str, str]] = [
    ("PE(TTM)", "pe_ttm", "pe_ratio"),
    ("PB", "pb", "pb_ratio"),
    ("市值", "market_cap", ""),
]

# 六维总评分区间 → 定性（对标卖方评分卡：分数必须落到一句话区间定位）
_SCORE_BANDS: List[tuple[float, str]] = [
    (75.0, "强烈看多"),
    (60.0, "偏多"),
    (45.0, "中性震荡"),
    (30.0, "观望偏空"),
    (0.0, "强烈看空"),
]
_SCORE_BAND_LABELS = frozenset(label for _, label in _SCORE_BANDS)


def _score_band_view(total: Any, as_of: str) -> Dict[str, str]:
    """评分区间条 + 结算验证日期（生成后 1 个月，评分明细锚点）。"""
    try:
        score = float(total)
    except (TypeError, ValueError):
        score = None
    band = next((label for low, label in _SCORE_BANDS if score is not None and score >= low), "数据不足")
    settlement = "N/A"
    try:
        from datetime import date

        base = date.fromisoformat(str(as_of)[:10])
        month = (base.month % 12) + 1
        year = base.year + (1 if base.month == 12 else 0)
        settlement = date(year, month, base.day).isoformat()
    except ValueError:
        pass
    # 显示原值（与第五节评分表口径一致），不二次四舍五入
    return {"score": "数据不足" if score is None else f"{round(score, 2)}", "band": band, "settlement": settlement}


def _quality_adopts_same_value(fundamental: Any, field_name: str, value: Any) -> bool:
    """核验表已有采用读数且与估值读数同值。

    新报告 valuation_detail 的 PE/PB 与核验表采用值同源（均取自 obtained
    读数），同值即由核验表承载、快照不重复；旧载荷或不同口径的独有数值
    不被承载，照常展示。
    """
    if not field_name or value in (None, "", "缺失") or isinstance(value, bool):
        return False
    quality = getattr(fundamental, "data_quality", None)
    fields = getattr(quality, "fields", None)
    field = fields.get(field_name) if isinstance(fields, dict) else None
    adopted = getattr(getattr(field, "reading", None), "value", None)
    if adopted is None or isinstance(adopted, bool):
        return False
    try:
        return float(adopted) == float(value)
    except (TypeError, ValueError):
        return False


def _valuation_snapshot(fundamental: Any) -> str:
    """估值快照行（基本面分节）：核验表未承载的估值读数、估算市值与评价。

    与上方财务核验表同值同口径的 PE/PB 由核验表承载（issue #117 复审：
    不再重复同源同值行）；旧载荷或不同口径独有数值保留。市值为估算市场
    值，不宣称报告期；PE/PB 缺失由核验表与数据缺口行披露，快照不重复缺
    口行。合法零值按数值呈现不冒充缺失；负 PE 的「亏损不适用」独有口径
    说明在此保留（首屏不再重复该口径）；valuation_detail 缺席时不渲染。
    """
    detail = getattr(fundamental, "valuation_detail", None)
    if not isinstance(detail, dict) or not detail:
        return ""
    cells: List[str] = []
    has_standalone_multiple = False
    for label, key, quality_field in _VALUATION_SNAPSHOT_CELLS:
        value = detail.get(key)
        if value in (None, "", "缺失"):
            continue
        if _quality_adopts_same_value(fundamental, quality_field, value):
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            cell = f"{value / 100000000:,.2f} 亿元" if key == "market_cap" else f"{value:.2f} 倍"
        else:
            cell = str(value)
        cells.append(f"{label}：{cell}")
        has_standalone_multiple = has_standalone_multiple or key != "market_cap"
    pe_value = detail.get("pe_ttm")
    loss_note = (
        isinstance(pe_value, (int, float))
        and not isinstance(pe_value, bool)
        and pe_value < 0
    )
    assessment = str(detail.get("assessment") or "").strip()
    if not cells and not loss_note:
        # 无任何估值读数时不渲染空表头，也不输出「估值数据缺失」类填充
        # 评价（#129 复审：无输入的填充文案由 F1 缺口行承载）。
        if detail.get("score") is not None and assessment:
            return f"- 估值评价：{assessment}"
        return ""
    has_market_cap = detail.get("market_cap") not in (None, "", "缺失")
    market_note = "市值为估算市场值，未提供报告期"
    header = f"估值快照（{market_note}）：" if has_market_cap else "估值快照："
    lines = [
        header,
        f"- {' ｜ '.join(cells)}" if cells else "",
    ]
    if loss_note:
        lines.append("- PE：亏损不适用（TTM 净利润为负，市盈率倍数无意义）")
    lines = [line for line in lines if line]
    # 无 PE/PB 读数且无估值分时不输出「估值数据缺失」填充评价（#129 复审：
    # 该缺口已由 F1 缺口行如实承载，快照不重复空占位）。
    if assessment and (detail.get("score") is not None or has_standalone_multiple):
        lines.append(f"- 估值评价：{assessment}")
    return "\n".join(lines)


def _scenarios_pe_line(scenarios: Any, fundamental: Any) -> str:
    """情景/估值节 TTM PE 读数行（issue #117 复审）。

    build_scenarios_dim 从阶段 0 共享事实取得的合法 TTM PE（current_pe_ttm）
    在仅选情景维度时是全文唯一读数（基本面分节随 F1 未选不渲染）——核验表
    采用读数与估值快照都未承载时在此保留一次，按已知口径标注「阶段 0 快照
    口径，本节未列核验明细」（阶段 0 读数可能已 verified，本行不带数值也无
    核验表，不宣称核验状态），首屏不加回该字段。
    与核验表或快照同值同口径时由既有出口承载，不重复；不同数值（不同期间）
    保留。零值按数值呈现（与估值快照同一纪律）；仅负值沿用既有「亏损不适用」
    口径，不冒充有效估值倍数。
    """
    value = getattr(scenarios, "current_pe_ttm", None)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return ""
    if _quality_adopts_same_value(fundamental, "pe_ratio", value):
        return ""
    detail = getattr(fundamental, "valuation_detail", None)
    if isinstance(detail, dict):
        snapshot_pe = detail.get("pe_ttm")
        if (
            isinstance(snapshot_pe, (int, float))
            and not isinstance(snapshot_pe, bool)
            and float(snapshot_pe) == float(value)
        ):
            return ""
    cell = f"PE(TTM)：{value:.2f} 倍"
    if value < 0:
        cell += "（TTM 净利润为负，市盈率倍数无意义）"
    return f"- {cell}（阶段 0 快照口径，本节未列核验明细）"


def _calendar_catalyst_shown(catalyst: str, intel: Any) -> bool:
    """日历催化（producer 按日历原始 event/date 生成「事件（日期）」）是否与某条日历事件
    精确同源、且该事件行已展示同样的日期信息——只认字段原文完全相同：空日期是已知的
    待定事件（producer「日期未知」与事件行「日期待定」同信息）；非空日期须完整展示
    （上游末尾的固定截断提示不算日期正文），日期正文被截或括号被守卫截掉的催化保留。"""
    for item in getattr(intel, "event_calendar", None) or []:
        label = str(getattr(item, "event", "") or "").strip()
        date = str(getattr(item, "date", "") or "")
        if not label or catalyst != f"{label}（{date or '日期未知'}）":
            continue
        if not date:
            return True
        core = date.removesuffix(TRUNCATION_NOTE).strip()
        return bool(core) and core in _clean_event_date(date)
    return False


def _risk_entries(intel: Any, scenarios: Any) -> tuple[set[str], List[str]]:
    """消息面风险警报的比较键（去两侧空白与句末句读）与情景回退风险段沿用的前三条原始
    条目——条目保持已采纳的原文（上游 160 字裁切可能留下末尾空白，还原整块要用原文），
    去空白与句读只在和警报比较时做；不改任何载荷。"""
    alerts = {
        str(alert).strip().rstrip("。.")
        for alert in (getattr(getattr(intel, "intelligence", None), "risk_alerts", None) or [])
    }
    top_risks = [str(risk) for risk in (getattr(getattr(scenarios, "scenarios", None), "risks", None) or [])[:3]]
    return alerts, top_risks


def _known_blocks(intel: Any, scenarios: Any) -> List[tuple[str, str]]:
    """情景回退里按原始条目重建的两个 builder 完整块：(原文块, 投影后保留块)——催化块去掉
    与事件表同源的条目，风险段去掉与消息面警报精确相同的整条；没有保留条目时保留块为
    空串（不生成空标签）。各自只在这里构造一次。"""
    catalysts = [str(item) for item in (getattr(getattr(scenarios, "scenarios", None), "catalysts", None) or [])[:3]]
    alerts, top_risks = _risk_entries(intel, scenarios)
    return [
        (original, kept_block)
        for original, entries, kept_block in (
            (catalyst_segment(catalysts), catalysts,
             catalyst_segment([item for item in catalysts if not _calendar_catalyst_shown(item, intel)])),
            (risk_segment(top_risks), top_risks,
             risk_segment([risk for risk in top_risks if risk.strip().rstrip("。.") not in alerts])),
        )
        if entries
    ]


def _replace_known_block(text: str, original: str, kept: str) -> str:
    """把文本里的已知完整块换成投影后的保留块（kept 为空即去掉整块）：块在首行、换行后或
    builder 的句间位置都认；去掉整块时若行内嵌在两句事实之间，保留原块的句界（其后仍接
    正文时以句点相接），其余只带走块后紧邻的横向空白，块外文字与换行逐字不动。"""
    if original not in text:
        return text
    protected = _protected_spans(text)
    out, cursor = "", 0
    for hit in re.finditer(re.escape(original), text):
        if _inside(hit.span(), protected):
            continue  # 括注或引文里带归属的引用是独有材料（「草案标注（…）」「写道“…”」），原样保留
        out += text[cursor:hit.start()]
        following = text[hit.end():]
        if kept:
            out += kept
            cursor = hit.end()
            continue
        following = following.lstrip(" \t")
        cursor = len(text) - len(following)
        left_core = out.rstrip()
        if not left_core:
            out = ""
        elif left_core[-1] not in _SENTENCE_ENDS and following[:1] and following[0] not in "\r\n" + _SENTENCE_ENDS:
            out = left_core + "。"
    return (out + text[cursor:]).lstrip() if not out.strip() else out + text[cursor:]


def _drop_manager_free_quotes(text: str, intel: Any) -> str:
    """经理稿自由文本里逐字复述、且独立成句的同源事实只在原出口展示（issue #64）：整条
    消息面风险警报原文（多句警报按同一句界须整条连续出现），以及事件行已展示同样信息的
    单个「事件（日期）」句。一遍扫描：按括号感知的句界取带原句读的比较键，命中整段句子
    后删去其原始区间，其余文字逐字不动；问句、片段、与警报同字面但分属不同事实的句子、
    带独有判断的句子都不会与这些键相等，带引文归属的句子（引文内部与触及引号边界的
    承载句）与带块头的已保留结构块也不受影响。只用于经理稿，不扫描结构化回退。"""
    shapes = [
        [_sentence_key(sentence) for sentence in _split_sentences(str(alert))]
        for alert in (getattr(getattr(intel, "intelligence", None), "risk_alerts", None) or [])
    ]
    pieces = _sentence_pieces(text)
    keys = [_sentence_key(sentence) for sentence, _, _ in pieces]
    matched: set[int] = set()
    for index, key in enumerate(keys):
        if key and not pieces[index][2] and _calendar_catalyst_shown(key, intel):
            matched.add(index)
    for shape in (shape for shape in shapes if all(shape)):
        for index in range(len(keys) - len(shape) + 1):
            if keys[index:index + len(shape)] == shape and not any(piece[2] for piece in pieces[index:index + len(shape)]):
                matched.update(range(index, index + len(shape)))
    if not matched:
        return text
    return "".join(piece[1] for index, piece in enumerate(pieces) if index not in matched)


def _display_trend(manager_text: str, fallback: str, intel: Any, scenarios: Any) -> str:
    """合法非估值分支的走势节展示文本：情景回退里的两个 builder 完整块（催化块、风险段）
    作为原子单位参与合并——从两个选用文本里准确摘出，投影后的保留块只原样附一份（块内
    多句的原始条目不会被经理稿里恰好同字面的句子拆掉）；经理稿只在摘出块之后对剩余自由
    正文做完整逐字引用的精确比较；剩余正文走共用的展示选择（完整同句去重合并）。"""
    tail: List[str] = []
    for original, kept in _known_blocks(intel, scenarios):
        extracted = _replace_known_block(fallback, original, "")
        if extracted != fallback:
            # 回退里的块确实被摘出：经理稿里的同块副本一并摘掉，筛后版本只附一份
            fallback = extracted
            manager_text = _replace_known_block(manager_text, original, "")
            if kept:
                tail.append(kept)
        else:
            manager_text = _replace_known_block(manager_text, original, kept)
    merged = _display_narrative(_drop_manager_free_quotes(manager_text, intel), fallback, True)
    trend = merged + "".join(f" {block}" for block in tail)
    return trend.strip() if trend else ""


def _merge_intel_alert_repeats(narrative: str, intel: Any, scenarios: Any) -> str:
    """走势文本与消息面同源风险原文的展示层合并（issue #115 审查追加；其它模式下在最终
    选中的走势文本上执行）。风险段沿用 _known_blocks 的同一构造：只对按原始条目重建的
    完整块做替换（不按「；」拆原始条目，条目内分号与句号安全），与消息面风险警报精确
    相同的整条去除，独有条目、观察催化与风险节引导保留；未匹配完整形态的叙述原样保留，
    ScenariosDim 载荷与 API 含义不变。"""
    alerts, top_risks = _risk_entries(intel, scenarios)
    if not any(risk.strip().rstrip("。.") in alerts for risk in top_risks):
        return narrative
    return _replace_known_block(narrative, risk_segment(top_risks),
                                risk_segment([risk for risk in top_risks if risk.strip().rstrip("。.") not in alerts]))


# 阶段 0 已采用行情价的「未透传」哨兵（issue #117 复审根因化）：orchestrator
# 两入口总透传真值（有效价或 None），直接渲染/历史 replay 不传时走既有兼容
# 推断——哨兵区分「明确无有效行情」与「未传」。
_QUOTE_PRICE_UNSET = object()


def build_view(
    stock_name: str,
    stock_code: str,
    as_of: str,
    ctx_limitations: List[str],
    dims: Dict[str, Any],
    guardrail_events: List[GuardrailEvent],
    report_id: str = "",
    final_conclusion: str = "",
    manager: Optional[Dict[str, Any]] = None,
    adopted_quote_price: Any = _QUOTE_PRICE_UNSET,
    fund_specialty: Optional[Dict[str, Any]] = None,
    financial_specialty: Optional[Dict[str, Any]] = None,
    sector_specialty: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """把契约模型装配成模板视图（纯数据搬运，不做计算）。"""
    signal: SignalDim = dims["signal"]
    data: DataDim = dims["data"]
    intel: IntelDim = dims["intel"]
    plan: PlanDim = dims["plan"]
    phase: PhaseDim = dims["phase"]
    history: HistoryDim = dims["history"]
    six_dim: SixDimDim = dims["six_dim"]
    bayesian: BayesianDim = dims["bayesian"]
    conclusion: ConclusionDim = dims["conclusion"]
    supply_chain: SupplyChainDim = dims["supply_chain"]
    scenarios: ScenariosDim = dims["scenarios"]
    # 合法非估值分支（issue #64）：与模板「范围说明」同一判定；醒目范围说明只在模板
    # 出现一次，信号与情景回退叙事里的同源固定句在展示层去掉（载荷不变）。
    non_valuation = getattr(scenarios, "status", None) == "ok" and getattr(scenarios, "valuation_basis", None) == "none"
    fundamental: Any = dims["fundamental"]
    business: Any = dims["business"]
    sector: Any = dims["sector"]
    technical: Any = dims["technical"]
    capital: Any = dims["capital"]
    sentiment: Any = dims["sentiment"]
    # issue #64：新报告维度集合为当前 18 项（无 ownership 键）；历史 19 项报告
    # 渲染仍带该维度。
    ownership: Any = dims.get("ownership")
    us_china: Any = dims["us_china"]

    from src.deep_research_dims.manager_writeup import (
        INCOMPLETE_EVIDENCE_NOTE, SIGNAL_NOT_SELECTED_NOTE,
        manager_evidence_complete, plan_has_valid_points, qualified_manager_writeup,
        rule_statements, section_title,
    )
    rules = rule_statements(dims)
    manager = qualified_manager_writeup(manager or {}, dims, rules)
    investment_available = manager_evidence_complete(dims)
    # 规则计划有效点位判定（状态先行）在视图内只求一次：规则作战计划表、事件表
    # 尾注与买卖脚注同值。
    plan_has_points = plan_has_valid_points(plan)

    dim_sections = [
        {"id": dim_id, "label": DIM_LABELS[dim_id], "env": dims[dim_id]}
        for dim_id in VIEW_DIM_ORDER
        if dim_id in dims
    ]

    # issue #114 复审：首屏句子优先的局部 exact 去重，按渲染顺序检查正文叙事、概括、
    # 论点，不做模糊相似度。已展示内容统一登记为句子比较键（去两侧空白与句末句读）：
    # 标题角度与信号一句话是首屏已显示的判断句。
    title_angle = str(manager.get("title_angle") or "").strip() if investment_available else ""
    header_sentence = (
        str(getattr(signal, "one_sentence", "") or "").strip() if investment_available else ""
    )
    seen_keys: set[str] = set()

    def _remember(text: str) -> None:
        """登记已展示的文本：整条键（整段相等的概括/论点正文仍去重）与各句键（终读按句比较）；
        括注或配对引文里的句子是带归属的引述，不登记（不拿旧稿摘录顶掉当前出口的同一句）。"""
        seen_keys.add(_sentence_key(text))
        seen_keys.update(
            _sentence_key(sentence) for sentence, _, quoted in _sentence_pieces(text) if not quoted
        )

    # 首屏先显示核心逻辑；标题副题里的同一句（只差句号也算相同）不再重复，只留独有
    # 后句（多句标题），相似但不同的前缀不算同一句。只影响展示，不改标题字段。
    if header_sentence:
        _remember(header_sentence)
    if title_angle:
        title_angle = _drop_seen(title_angle, seen_keys)
        if title_angle:
            _remember(title_angle)

    investment_narrative = ""
    if investment_available:
        # 经理叙事与信号回退走共用的展示选择。
        candidate = _display_narrative(
            str((manager.get("section_narratives") or {}).get("investment") or ""),
            str(getattr(signal, "narrative", "") or ""),
            non_valuation,
        )
        # 与首屏已显示的判断句（标题角度、信号一句话）相同的句子共用该出口：投资叙事、
        # 概括与论点正文都按句去掉已展示的完整同句，各条独有解释保留；截断标题或相似
        # 但不同的正文不算同一句，没有重复时原文不动。
        candidate = _drop_seen(candidate, seen_keys)
        if candidate:
            investment_narrative = candidate
            _remember(candidate)
    executive_summary = _drop_seen(str(manager.get("executive_summary") or "").strip(), seen_keys)
    if executive_summary:
        _remember(executive_summary)
    kept_points: List[Dict[str, str]] = []
    seen_headers: set[str] = set()
    # 论点标题只对照进入循环前已展示正文句（首屏/叙事/概括）的快照整条比较：
    # 已显示正文里同字论点标题只去标题、独有论点正文保留；标题之间不互相登记
    # （同名异正文的标题都保留），重复条目仍由 seen_headers 原规则整条去重。
    prose_keys = set(seen_keys)
    for point in manager.get("thesis_points") or []:
        raw_header = str((point or {}).get("header") or "").strip()
        header = "" if _sentence_key(raw_header) in prose_keys else raw_header
        body = _drop_seen(str((point or {}).get("body") or "").strip(), seen_keys)
        # issue #114 复审：标题与正文均无独有信息（正文重复或本就没有正文）
        # 才整条去重；同名异正文的独有审计附注、同正文异标题的独有标题保留。
        if not header and not body:
            continue
        if header and header in seen_headers and not body:
            continue
        if header:
            seen_headers.add(header)
            seen_keys.add(_sentence_key(header))
        kept_points.append({**point, "header": header, "body": body})
        if body:
            _remember(body)

    # issue #114 复审：终读独有内容保留——独有论点/解释/风险/核验句在结论节保留
    # 一次；已展示的结论内容（首屏标题与判断句、叙事、概括、论点）按句进入同一个
    # seen 状态，与终读句同粒度比较。不重组全文、降级场景（含传入的降级说明）不进
    # 正文终读段。
    final_note = ""
    if investment_available and final_conclusion:
        # 守卫先看终读原文句界，固定范围句只在展示层按句去掉（_final_read_note 内）；
        # 传入的终读总结与视图原样透传字段（SSE/API 载荷同源）不变。
        final_note = _final_read_note(final_conclusion, seen_keys, rules, non_valuation)

    # issue #115：路径核验事项并入事件行/独立待定行，存在判定用合并事实。
    event_rows, has_pending_verifications = _event_plans_view(
        intel, manager.get("money_paths") or [], rules
    )

    # issue #115 审查反例：走势回退叙事与降级注记重复同一主因时只保留注记
    # 一处。主因比较按现有 VALUATION_CASCADE 的精确后缀回剥得到完整主因文本
    # （合法原因可含多个句号，不按句号截断）；独立叙事照常渲染。
    scenarios_narrative = str(getattr(scenarios, "narrative", "") or "").strip()
    scenarios_reason = str(getattr(scenarios, "degraded_reason", None) or "").strip()
    scenarios_lead = (
        scenarios_reason[: -len(_CASCADE_SUFFIX)].strip()
        if scenarios_reason.endswith(_CASCADE_SUFFIX)
        else scenarios_reason
    )
    if scenarios_narrative and scenarios_narrative in (scenarios_reason, scenarios_lead):
        scenarios_narrative = ""
    # issue #115 审查追加：情景回退叙事与消息面同源的风险原文只在消息面保留
    # 一份，独有叙述/催化保留（展示层合并，不改 ScenariosDim 载荷）。
    # 走势节展示文本由同一视图字段承载：经理世界观叙事与情景回退叙事走共用的展示选择。
    worldview_manager = str((manager.get("section_narratives") or {}).get("worldview") or "")
    if non_valuation:
        # 合法非估值分支两个文本都会展示：builder 完整块作为原子单位投影、经理稿逐字引用
        # 的同源事实归位后，剩余自由正文按完整同句合并。
        scenarios_narrative = _display_trend(worldview_manager, scenarios_narrative, intel, scenarios)
    else:
        # 消息面同源风险原文在最终选中的文本上合并（经理逐字复制情景风险原文时同样去重）。
        scenarios_narrative = _merge_intel_alert_repeats(
            _display_narrative(worldview_manager, scenarios_narrative, non_valuation), intel, scenarios
        )

    # issue #114 终检：真实缺项评分 warning 自带「评分框架 {版本}：」同源版本头，
    # 与评分版本行重复——渲染前剥已知同源前缀，保留具体缺口与纪律说明；版本
    # 不同（旧载荷）或形态不同不剥，六维 warnings 数据载荷不变。
    scoring_version = str(getattr(six_dim, "scoring_version", "") or "").strip()
    warning_bits: List[str] = []
    for warning in getattr(six_dim, "warnings", None) or []:
        text = str(warning).strip()
        version_prefix = f"评分框架 {scoring_version}："
        if scoring_version and text.startswith(version_prefix):
            text = text[len(version_prefix):].strip()
        if text:
            warning_bits.append(text)
    # issue #117 复审：信号降级原因按实际状态展示——真实 build_signal_dim 有
    # 机构目标价但缺现价时 degraded「当前价格缺失或无效，无法计算参考价差」，
    # 首屏与附录不再笼统归为「财务估值或资金依据不完整」、不把占位评级/置信度
    # 当信号；skipped 区别保留，API 终读总结（传入值）不变。
    # issue #115 复审：走势承接完整主因与受影响章节（scenarios degraded 且
    # reason 带同源级联）时，首屏与附录的信号原因剥级联改简短回指；走势未选/
    # 缺席时保留完整主因，缺口仍有真实原因与可读落点。
    cascade_redirect = _scenarios_carries_cascade(scenarios)
    signal_degraded_reason = (
        _cascade_redirect_reason(
            _sanitize_reason(getattr(signal, "degraded_reason", None)), cascade_redirect
        )
        if getattr(signal, "status", None) == "degraded"
        else ""
    )
    # 市场价唯一事实来源（issue #117 复审根因化）：orchestrator 两个入口透传
    # 阶段 0 已采用 quote price 原值（同一 valid_quote_price 谓词判定有效性），
    # 视图按该实际状态统一决定首屏现价、目标价差与规则表行标签——不再逐个
    # 补 signal 状态，也不存在「布尔可用但显示值取自 DataDim」的双源歧义。
    # 缺现价时 DataDim 的历史回退收盘不冒充首屏现价、不以其计算参考价差；
    # 历史行情证据保留（规则表对照行标注历史收盘参考）。
    data_current_price = getattr(
        getattr(getattr(data, "perspective", None), "price_position", None), "current_price", None
    )
    if adopted_quote_price is _QUOTE_PRICE_UNSET:
        # 未透传（直接渲染/历史 replay 兼容）：沿用既有 signal 状态推断，
        # 现价仍从 DataDim 读。
        missing_current_price = (
            getattr(signal, "status", None) == "degraded"
            and getattr(signal, "target_price", None) is not None
        )
        front_price: Optional[float] = None if missing_current_price else data_current_price
    else:
        missing_current_price = not valid_quote_price(adopted_quote_price)
        front_price = None if missing_current_price else adopted_quote_price

    return {
        "fund_specialty": fund_specialty,
        "financial_specialty": financial_specialty,
        "sector_specialty": sector_specialty,
        "retained_facts": {key: [entry.model_dump() for entry in value.retained_facts] for key, value in dims.items() if value.status == "degraded" and value.retained_facts},
        "retained_evidence": {key: [entry.model_dump() for entry in value.retained_evidence] for key, value in dims.items() if getattr(value, "retained_evidence", None)},
        "stock_name": stock_name,
        "stock_code": stock_code,
        "as_of": as_of,
        "report_id": report_id,
        # 首屏结论限制按实际状态生成（issue #114 审查追加），与附录信号行用同一份
        # 已求过的降级原因（仅主动未选信号时不误报「依据不完整」）。这是 report view
        # 的展示文案，不是 SSE/longtrack 的终读载荷：证据不完整时该业务字段恒为稳定
        # 值 INCOMPLETE_EVIDENCE_NOTE（通知无报告上下文，不带章节回指）；证据完整时
        # 传入的终读总结原样透传，不进首屏。
        "final_conclusion": (
            final_conclusion if investment_available
            else (
                SIGNAL_NOT_SELECTED_NOTE
                if getattr(signal, "status", None) == "skipped"
                else (
                    f"本次仅呈现已有研究及观察依据，未提供综合评级或操作建议（{signal_degraded_reason}）。"
                    if signal_degraded_reason
                    else INCOMPLETE_EVIDENCE_NOTE
                )
            )
        ),
        "final_note": final_note,
        "valuation_cascade_redirect": cascade_redirect,
        "investment_available": investment_available,
        "valuation_label": "机构目标价综合值" if scenarios.valuation_basis == "analyst_consensus" else "期望价值 EV",
        "valuation_price": scenarios.target_price if scenarios.target_price is not None else scenarios.expected_value,
        "report_type": "首次覆盖" if not getattr(history, "rows", None) else "跟踪更新",
        "manager": manager,
        "title_angle": title_angle,
        "executive_summary": executive_summary,
        "thesis_points": kept_points,
        "investment_narrative": investment_narrative,
        "risk_matrix": manager.get("risk_matrix") or [],
        "money_paths": manager.get("money_paths") or [],
        "scenarios_narrative": scenarios_narrative,
        # 合法非估值分支的醒目范围说明（与展示文本剥离同一条件）：完整口径直接复用
        # NON_VALUATION_SCOPE；「信号为中性观察」只在信号实际可展示时出现，与首屏
        # 评级同一资格，未选/未完成的信号不描述成中性。
        "non_valuation": non_valuation,
        "non_valuation_scope_note": (
            f"⚠️ **范围说明**：{NON_VALUATION_SCOPE}"
            + (_NEUTRAL_SIGNAL_NOTE if investment_available else "")
        ),
        "plan_rule_table": _rule_plan_table(
            plan, data, signal, conclusion, investment_available, plan_has_points,
            historical_price_row=missing_current_price,
        ),
        "plan_rule_has_points": plan_has_points,
        "scenario_triggers": manager.get("scenario_triggers") or {},
        "dim_verdicts": manager.get("dim_verdicts") or {},
        "score_band": _score_band_view(
            getattr(getattr(six_dim, "framework", None), "dimension_total", None), as_of
        ),
        "upside_pct": (
            None if missing_current_price
            else _upside_pct(
                scenarios.target_price if scenarios.target_price is not None else scenarios.expected_value,
                front_price,
            )
        ),
        "current_price": front_price,
        "ev_sensitivity": _ev_sensitivity(scenarios),
        "valuation_snapshot_md": _valuation_snapshot(fundamental),
        "scenarios_pe_line": _scenarios_pe_line(scenarios, fundamental),
        "six_dim_warnings": "；".join(warning_bits),
        "event_plans": event_rows,
        "has_pending_verifications": has_pending_verifications,
        "event_plan_follow_note": _event_plan_follow_note(plan, plan_has_points),
        "section_title": lambda key: section_title(manager, key),
        "section_narrative": lambda key: str((manager.get("section_narratives") or {}).get(key) or ""),
        "history_rows": _dedup_history_rows(history),
        "dim_sections": dim_sections,
        "ind_capital": _dim_indicator_md(six_dim, "资金面", getattr(capital, "narrative", "")),
        "ind_technical": _dim_indicator_md(six_dim, "技术面", getattr(technical, "narrative", "")),
        "ind_sentiment": _dim_indicator_md(six_dim, "情绪面"),
        "ind_macro": _dim_indicator_md(six_dim, "宏观"),
        "fund_profitability_md": _format_metric_block(getattr(fundamental, "profitability", None)),
        "fund_growth_md": _format_metric_block(getattr(fundamental, "growth_quality", None)),
        "bayes_summary": _bayes_summary(bayesian),
        "dim_anchor_items": [
            {
                "id": dim_id,
                "label": ZH_TOKEN_MAP.get(dim_id, dim_id),
                "anchor": anchor,
            }
            for dim_id, anchor in DIM_SECTION_ANCHORS.items()
        ],
        "signal": signal,
        "data": data,
        "intel": intel,
        "plan": plan,
        "phase": phase,
        "history": history,
        "six_dim": six_dim,
        "bayesian": bayesian,
        "conclusion": conclusion,
        "supply_chain": supply_chain,
        "scenarios": scenarios,
        "fundamental": fundamental,
        "business": business,
        "sector": sector,
        "technical": technical,
        "capital": capital,
        "sentiment": sentiment,
        "ownership": ownership,
        "us_china": us_china,
        "guardrail_events": guardrail_events,
        "limitations": ctx_limitations,
        "degraded_note": _degraded_note,
    }


# 报告中继英→中（专业名词保留：PE/PB/ROE/MACD/RSI/EV/TTM/LR/ATR 等不映射）
ZH_TOKEN_MAP: Dict[str, str] = {
    # 情景类型
    "optimistic": "乐观", "neutral": "中性", "pessimistic": "悲观",
    # 趋势罗盘状态
    "weekly_bull": "周线多头", "weekly_bear": "周线空头",
    "weekly_neutral": "周线中性", "weekly_disabled": "周线样本不足",
    "bullish": "多头", "bearish": "空头",
    # 概率/评分标注
    "strong_positive": "强利好", "weak_positive": "弱利好",
    "weak_negative": "弱利空", "strong_negative": "强利空",
    "industry_base_rate": "行业基率", "neutral_default": "中性默认",
    # 供应链/校验状态
    "existing_report": "复用专项报告", "confirmed": "双源确认",
    "partial": "部分确认", "conflict": "双源冲突",
    "unverified": "未验证", "not_applicable": "不适用",
    # 研究员叙事英文标签
    "inferred": "推断", "data_gap": "数据缺口", "data_gaps": "数据缺口",
    "primary": "公告级信源", "secondary": "次级信源",
    # 维度 id（附录索引展示）
    "signal": "信号", "data": "数据", "intel": "消息", "plan": "计划",
    "phase": "阶段", "history": "历史", "six_dim": "六维", "bayesian": "贝叶斯",
    "conclusion": "结论", "supply_chain": "产业链", "scenarios": "情景",
    "fundamental": "财务", "sector": "板块", "technical": "技术",
    "capital": "资金", "sentiment": "情绪", "ownership": "股权",
    "us_china": "中美", "business": "业务",
}


def _zh_polish(markdown: str, extra_labels: Optional[Dict[str, str]] = None) -> str:
    """已知英文 token 整词替换为中（链接/URL 行跳过，防断路径）。"""
    labels = {**(extra_labels or {}), **ZH_TOKEN_MAP}
    pattern = re.compile(r"\b(" + "|".join(re.escape(key) for key in labels) + r")\b")
    out = []
    for line in markdown.split("\n"):
        stripped = line.strip()
        if (
            "](" in line
            or "http" in line
            or stripped.startswith("<!--")  # HTML 注释是机器契约标记（dim 锚点/
            or "<a name=" in line  # 拆分定位等），token 中文化不得改写
        ):
            out.append(line)
            continue
        out.append(pattern.sub(lambda m: labels[m.group(1)], line))
    return "\n".join(out)


def render_markdown(
    view: Dict[str, Any], template_name: Optional[str] = None
) -> str:
    env = Environment(
        loader=FileSystemLoader(_TEMPLATE_DIR),
        autoescape=select_autoescape(enabled_extensions=()),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["cn"] = _format_cn
    env.filters["holder"] = _format_holder
    template = env.get_template(template_name or _TEMPLATE_NAME)
    financial_labels = getattr(env.get_template("financial_display.j2").module, "LABELS")
    markdown = _zh_polish(template.render(**view), financial_labels)
    # Each cited source stays in its own dimension, so split reports keep it.
    retained = view.get("retained_evidence") or {}
    sections = split_dim_sections(markdown)
    extra_ids = (set(retained) | set(view.get("retained_facts") or {})) - set(sections)
    if extra_ids:
        markdown += "\n\n## 附录：已取得的其他资料\n"
        for dim_id in sorted(extra_ids):
            markdown += f"\n<!-- dim:{dim_id} -->\n### {DIM_LABELS.get(dim_id, dim_id)}\n\n"
        sections = split_dim_sections(markdown)
    for dim_id, section in sections.items():
        items = retained.get(dim_id, [])
        facts = (view.get("retained_facts") or {}).get(dim_id, [])
        if not items and not facts:
            continue
        lines = ["\n\n" + env.get_template("retained_facts.j2").render(facts=facts)] if facts else []
        if items:
            lines.append("\n\n**已取得的参考资料**（检索资料不等于研究结论或独立核验）：\n")
        for item in items:
            title = str(item["title"]).replace("[", "（").replace("]", "）")
            url = str(item["url"]).replace(")", "%29").replace("(", "%28")
            lines.append(f"- [{title}]({url})（{item['source']}，{item.get('published_date') or '日期未提供'}）：{item['snippet']}")
        markdown = markdown.replace(section.rstrip(), section.rstrip() + "\n".join(lines) + "\n", 1)
    return markdown


def validate_structure(markdown: str) -> List[str]:
    """成文后结构校验：返回缺失章节列表（空=通过）。"""
    return [h for h in REQUIRED_HEADINGS if h not in markdown]


# ---------------------------------------------------------------------------
# 按维度切分子报告（方向 A：每维度独立 .md，内容即合并报告对应章节，天然满足
# 「子报告 ≥ 合并报告章节」验收；skipped 维度章节含"未选择生成"注记）
# ---------------------------------------------------------------------------

# 维度 id → 报告章节锚点（#### 级，与五段模板严格对齐；切分子报告用）
DIM_SECTION_ANCHORS: Dict[str, str] = {
    "fundamental": "#### 财务与基本面（F1）",
    "sector": "#### 板块分析（F2）",
    "supply_chain": "#### 产业链解读",
    "intel": "#### 消息面详析",
    "six_dim": "#### 六维指标明细",
    "scenarios": "#### 情景与时间层级",
    "bayesian": "#### 贝叶斯证据链",
    "conclusion": "#### 投资结论",
    "signal": "#### 信号",
    "data": "#### 数据透视",
    "plan": "#### 作战计划",
    "phase": "#### 阶段决策",
    "history": "#### 历史对比",
    "technical": "#### 技术面分析",
    "capital": "#### 资金面分析",
    "sentiment": "#### 情绪面分析",
    "ownership": "#### 股权架构与高管",
    "us_china": "#### 中美竞争分析",
    "business": "#### 业务画像与竞争地位",
}


_DIM_MARKER_PREFIX = "<!-- dim:"

# 待移动业务详文的成对注释标记（deep_research_report_v2.j2 渲染，issue #124
# 可见拆分）：模板只标记待移动字段，发布主文与维度子报告由同一 Markdown
# 派生——子报告保留明细，子报告未写成时主文保留全部明细。标记 token
# （dsa/mv/begin/end）刻意不在 ``ZH_TOKEN_MAP`` 词条内，渲染期中文整词替换
# 不会改写标记文本（``business`` 等业务词会被替换成中文，匹配即失效）。
_MOVABLE_PROFILE_BEGIN = "<!-- dsa-mv:begin -->"
_MOVABLE_PROFILE_END = "<!-- /dsa-mv:begin -->"


def split_movable_business_profile(markdown: str) -> "tuple[str, str]":
    """派生（发布主文, 完整文）二元组（issue #124/#125 可见拆分）。

    模板在「专项已关联且对应维度正常完成」时仅以成对注释标记待移动的详文
    字段（#124 业务详文一段；#125 财务详文一段，标记 token 同名——同一派生
    语义，无标记段落不受影响）。完整文剥掉标记、保留全部内容（维度子报告
    的事实来源，从中可定位明细）；发布主文移除全部标记段之间的整段（去重
    后的主报告视图）。无标记（未关联/未完成/历史/旧报告）或某对标记不完整
    时该段两份等同（明细全部保留）。
    """
    full = markdown.replace(_MOVABLE_PROFILE_BEGIN, "").replace(_MOVABLE_PROFILE_END, "")
    pieces: List[str] = []
    cursor = 0
    while True:
        begin = markdown.find(_MOVABLE_PROFILE_BEGIN, cursor)
        if begin < 0:
            break
        end = markdown.find(_MOVABLE_PROFILE_END, begin + len(_MOVABLE_PROFILE_BEGIN))
        if end < 0:
            # 该对标记不完整：按未拆分处理（明细保留在两份里）
            return full, full
        pieces.append(markdown[cursor:begin])
        cursor = end + len(_MOVABLE_PROFILE_END)
    if not pieces:
        return markdown, markdown
    pieces.append(markdown[cursor:])
    return "".join(pieces), full


def split_dim_sections(markdown: str) -> Dict[str, str]:
    """把整份报告切成 {dim_id: 章节 markdown}。

    v2 报告按 `<!-- dim:{id} -->` 标记切分（观点式标题下锚点不再固定）；
    旧版报告回退到 DIM_SECTION_ANCHORS 锚点行切分，保证历史报告子链接可用。
    章节范围 = 标记行下一行起，到下一个标记/`## ` 标题前。
    """
    lines = markdown.split("\n")

    marker_idx: Dict[str, int] = {}
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith(_DIM_MARKER_PREFIX) and s.endswith("-->"):
            dim_id = s[len(_DIM_MARKER_PREFIX) : -3].strip()
            if dim_id and dim_id not in marker_idx:
                marker_idx[dim_id] = i

    if marker_idx:
        starts = sorted(marker_idx.values())
        sections: Dict[str, str] = {}
        for dim_id, start in sorted(marker_idx.items(), key=lambda x: x[1]):
            end = len(lines)
            for j in starts:
                if j > start:
                    end = j
                    break
            for j in range(start + 1, end):
                if lines[j].strip().startswith("## "):
                    end = j
                    break
            body = "\n".join(lines[start + 1 : end]).strip()
            sections[dim_id] = body + "\n"
        return sections

    # —— 旧版锚点切分（v1 模板历史报告）——
    # 锚点行号（按出现顺序）
    anchors: List[tuple[str, int]] = []
    for dim_id, anchor in DIM_SECTION_ANCHORS.items():
        for i, line in enumerate(lines):
            if line.strip() == anchor:
                anchors.append((dim_id, i))
                break
    anchors.sort(key=lambda x: x[1])

    sections = {}
    for idx, (dim_id, start) in enumerate(anchors):
        end = len(lines)
        for j in range(start + 1, len(lines)):
            stripped = lines[j].strip()
            if (
                stripped.startswith("#### ")
                or stripped.startswith("### ")
                or stripped.startswith("## ")
            ):
                end = j
                break
        sections[dim_id] = "\n".join(lines[start:end]).strip() + "\n"
    return sections


def build_dim_report(
    dim_id: str,
    section_markdown: str,
    stock_name: str,
    stock_code: str,
    as_of: str,
    report_id: str = "",
) -> str:
    """单维度子报告：小头（标题/数据截至/免责）+ 章节正文。"""
    label = DIM_LABELS.get(dim_id, DIM_SECTION_ANCHORS.get(dim_id, dim_id).lstrip("# ").strip())
    header = (
        f"# {stock_name}（{stock_code}）· {label}（子报告）\n\n"
        f"> 数据截至：{as_of}｜摘自双轨深度投研报告，单维度详版\n"
        f"> 本报告链接：查看 /api/v1/deep-research/reports/{report_id}/dims/{dim_id}"
        f" ｜ 下载加 ?download=1\n\n"
    )
    footer = "\n---\n\n*本报告由 AI 生成，不构成投资建议。*\n"
    return header + section_markdown.rstrip() + "\n" + footer
