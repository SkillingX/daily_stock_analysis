# -*- coding: utf-8 -*-
"""基金经理终稿（对标卖方深度研报体）：观点式标题 / 内容概括 / 分节叙事。

3 波 LLM 调用，数字全部来自 dims 事实注入（与 narrate 同套路，禁止改数字）：
    波 A：标题定调 + 内容概括 + 全部节标题（短输出）
    波 B：主干四节叙事（投资判断 / 盘面解读 / 三种世界观 / 估值锚）
    波 C：维度节叙事（业务/消息/情绪/中美）

任一波失败仅该波降级：标题回退规则句、叙事回退研究员原文，报告永远能出。
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any, Dict, List, Optional

from src.deep_research_dims.narrate import load_constitution
from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

logger = logging.getLogger(__name__)

INCOMPLETE_EVIDENCE_NOTE = "财务估值或资金依据不完整，暂不形成综合目标价或操作建议；有效的独立研究见各维度。"

# 仅主动未选信号维度时的首屏结论限制（issue #114 审查追加）：笼统「依据不完整」
# 会把主动未选误报成研究缺口；按实际状态生成简明、准确的限制说明。
SIGNAL_NOT_SELECTED_NOTE = (
    "本次未选择生成信号维度：综合评级与核心判断未参与本次研究；有效的独立研究见各维度。"
)


def investment_evidence_gaps(dims: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the required dimensions that did not complete."""
    return tuple(key for key in ("fundamental", "capital", "scenarios", "conclusion", "signal")
                 if getattr(dims.get(key), "status", None) != "ok")


def manager_evidence_complete(dims: Mapping[str, Any]) -> bool:
    """Global investment prose requires all of its inputs to be available."""
    return not investment_evidence_gaps(dims)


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


# 评级引用遮蔽（issue #68，情报结构化条目与终读自然语言共用同一真源）：豁免与引号
# 风格无关（spec/standards 反例）——评级标签紧邻「评级/评分/rating」语境（之间只
# 允许至多 4 个引号/标点/空白字符）时按引用豁免：维持买入评级、“买入”评级、"买入"
# 评级 语义相同。豁免只遮蔽标签本身：同一文本其他位置的指令（执行"36元买入、
# 仓位3%"）、无评级语境的裸标签（若业绩超预期则"买入"）与非评级交易命令原样接受
# 检测。「核验/若…则」等前缀不豁免指令。英文评级词（buy/sell 等）不在中文指令词表
# 内，无需豁免。
_RATING_LABEL_RE = re.compile(
    "买入|卖出|增持|减持|中性|持有|推荐|看多|看空|回避"
)
# 标签与评级语境之间允许的间隔字符：引号/标点/空白（不含其他文字）。
_RATING_CONTEXT_GAP_CHARS = "\"'“”‘’「」『』()（）[]【】《》、，。；：！？,.;:!?\t \n\r—…·-"
_RATING_CONTEXT_MAX_GAP = 4
_MASKED_CHAR = "▢"
# 标签之前的评级谓语与评级迁移（同一份评级词表的有界语法）：评级为/是/由/从“买入”、
# 评级由/从“持有”降至“买入”（升/降/调整 + 至/到/为）、评级下调至“卖出”。
_RATING_QUOTES = "[\"'“‘「『]"
_RATING_CLOSING_QUOTES = "[\"'”’」』]"
# 开引号与其配对闭引号（槽体完整性判定用，与谓语/迁移语法同一引号族）
_RATING_QUOTE_PAIRS = {"“": "”", "‘": "’", "「": "」", "『": "』", "\"": "\"", "'": "'"}
# 槽的统一右边界（引号槽闭引号之后与裸标签同一判定）：句段结束、分隔标点，或评级
# 迁移连接词（复用谓语迁移的同一词法，须带 至/到/为：「评级由“买入”降至…」的前标签）；
# 其余文字延续不是评级引用。紧邻括注是附属操作参数时是文字延续（槽未闭合），是独立
# 评价或口径括注（「（维持评级）」「（2025年年报口径）」）时不破坏边界、括注之后继续
# 判定；参数形态见 _RATING_SLOT_PARAMETER_RE（执行对象正词与狭义数字单位的完整括注）
_RATING_SLOT_BREAKS = "、，。；：！？,.;:!?—…·-"
_RATING_TRANSITION_TAIL_RE = re.compile(r"\s*(?:下调|上调|降|升|调整)\s*(?:至|到|为)")
_RATING_ANNOTATION_RE = re.compile(r"[（(][^（）()]*[）)]")
_RATING_HEAD_RE = re.compile(
    rf"(?:评级|评分)\s*(?:(?:为|是|由|从)"
    rf"|(?:由|从)\s*{_RATING_QUOTES}?(?:{_RATING_LABEL_RE.pattern}){_RATING_CLOSING_QUOTES}?\s*(?:下调|上调|降|升|调整)\s*(?:至|到|为)"
    rf"|(?:下调|上调|降|升|调整)\s*(?:至|到|为))\s*$"
)


def _rating_slot_is_complete(value: str, start: int, end: int) -> bool:
    """评级标签槽的完整右边界（引号槽与裸标签同一判定）：当前已支持的槽体只装一个
    完整评级标签，槽结束之后须是句段结束、分隔标点、评级迁移连接词，或经已知并列/
    转折连接词独立续接的另一条子句（_STATEMENT_LINK 同一接缝）。

    紧邻开引号（只隔引号/标点/空白）包住标签时，槽体到配对闭引号为止，之间必须整体
    是一个标签（「评级为“买入”」豁免，「评级为“买入300股”」不是评级引用）；裸标签
    跳过空白后即槽尾。槽尾之后是文字延续（含括号内的数量/持仓文字）时槽没有闭合：
    「评级为“买入”300股」「评级为“卖出”全部持仓」「评级为买入（300股）」「评级为买入
    300股」都不豁免；括注按句段规则切段后任一段整体是已知操作参数（_RATING_SLOT_
    PARAMETER_RE）时整条括注是附属操作参数——「（全部持仓，分两批）」「（300股，
    分两批）」的第一段是参数、其后是独立执行片段，与「（全部持仓）」同样不豁免；
    「评级为“买入”，仍需核对合同」「评级为“买入”（维持评级）」「评级为“买入”（2025年
    年报口径），继续核验」「评级为“买入”且维持原目标价」与迁移前标签「评级由“买入”
    降至…」照常豁免（槽后经连词续接的子句里若有独立执行动作，遮蔽只盖标签本身，
    照常接受词表与模式检测）。"""
    open_at = -1
    cursor, skipped = start, 0
    while cursor > 0 and skipped < _RATING_CONTEXT_MAX_GAP and value[cursor - 1] in _RATING_CONTEXT_GAP_CHARS:
        cursor -= 1
        skipped += 1
        if value[cursor] in _RATING_QUOTE_PAIRS:
            open_at = cursor
    if open_at >= 0:
        close = value.find(_RATING_QUOTE_PAIRS[value[open_at]], end)
        if (
            close < 0
            or value[end:close].strip(_RATING_CONTEXT_GAP_CHARS)
            or not _RATING_LABEL_RE.fullmatch(value[open_at + 1:close].strip())
        ):
            return False
        cut = close + 1
    else:
        cut = end
    while cut < len(value) and value[cut] in " \t\n\r":
        cut += 1
    while cut < len(value) and value[cut] in "（(":
        annotation = _RATING_ANNOTATION_RE.match(value, cut)
        if annotation is None or _operand_annotation(annotation.group()[1:-1].strip()):
            return False
        cut = annotation.end()
        while cut < len(value) and value[cut] in " \t\n\r":
            cut += 1
    if cut >= len(value):
        return True
    if _parameter_tail(value, cut):  # 句段/连接边界上的连续参数附着：槽没有闭合
        return False
    return value[cut] in _RATING_SLOT_BREAKS or (
        _RATING_TRANSITION_TAIL_RE.match(value, cut) is not None
    ) or _STATEMENT_LINK_RE.match(value, cut) is not None


def _near_rating_context(value: str, start: int, end: int) -> bool:
    """评级标签出现位置是否紧邻真实评级语境（标签与语境词间只允许间隔字符）：其后是
    评级/评分，或其前是完整评级槽——评级/评分、评级谓语（评级为“买入”）或评级迁移
    （评级由“买入”降至“持有”、评级下调至“卖出”），槽体整体是一个完整评级标签
    （_rating_slot_is_complete）。"""
    cut = end
    skipped = 0
    while cut < len(value) and skipped < _RATING_CONTEXT_MAX_GAP and value[cut] in _RATING_CONTEXT_GAP_CHARS:
        cut += 1
        skipped += 1
    tail = value[cut:]
    if tail.startswith(("评级", "评分")) or tail[:6].lower().startswith("rating"):
        return True
    cut = start
    skipped = 0
    while cut > 0 and skipped < _RATING_CONTEXT_MAX_GAP and value[cut - 1] in _RATING_CONTEXT_GAP_CHARS:
        cut -= 1
        skipped += 1
    head = value[:cut]
    if not (
        head.endswith(("评级", "评分")) or head[-6:].lower().endswith("rating")
        or _RATING_HEAD_RE.search(head)
    ):
        return False
    return _rating_slot_is_complete(value, start, end)


def _mask_rating_citations(value: str) -> str:
    """遮蔽「评级标签紧邻评级语境」的引用字符，供指令检测跳过。

    评级引用是合法研报引用，豁免与引号风格无关；引号本身不是通行证——
    引号内的指令与无评级语境的裸标签不在豁免范围，原样接受词表与模式检测。
    """
    spans = [
        match.span()
        for match in _RATING_LABEL_RE.finditer(value)
        if _near_rating_context(value, match.start(), match.end())
    ]
    if not spans:
        return value
    masked = list(value)
    for start, end in spans:
        for index in range(start, end):
            masked[index] = _MASKED_CHAR
    return "".join(masked)


def plan_has_valid_points(plan: Any) -> bool:
    """规则计划处于完成状态且含全部可执行点位（规则作战计划表与事件表尾注共用判定）。

    状态先行（issue #115 审查反例 3）：未完成/未选的计划即使载荷残留点位
    （旧缓存/异常输入）也不构成有效操作指引，一律按观察处理。
    点位有效性复用规则计划产出同一判定 plan_dim.sniper_relation_violation
    （issue #116 审查反例 2）：四个点位须为正的有限数值且满足多头方案必要
    价格关系（止损 < 补仓 ≤ 首批、止盈 > 首批），顺序颠倒或非有限点位不构成
    有效操作指引；「首批不超过现价」只在规则公式的候选值四舍五入之前约束，
    本判定没有现价入参、显示资格不比较现价；金融公式不变。
    """
    if getattr(plan, "status", None) != "ok":
        return False
    sniper = getattr(plan, "sniper_points", None)
    if sniper is None:
        return False
    from src.deep_research_dims.plan_dim import sniper_relation_violation

    return sniper_relation_violation(sniper) is None


def _prose_carries_directive_outside_scope(text: str, scope_outlet: bool) -> bool:
    """投资判断与走势两节叙事的裸词守卫（合法非估值分支）：先精确移除所有已知固定范围句
    NON_VALUATION_SCOPE 再查其余正文——固定句里的「买卖评级」不是交易动作；原文原样
    交渲染层做精确去重。其余正文仍有交易动作词照旧整块拒绝，其它槽位与已估值分支
    （scope_outlet 为 False）沿用 _prose_carries_directive 原样检查。"""
    if scope_outlet:
        text = str(text or "").replace(NON_VALUATION_SCOPE, "")
    return _prose_carries_directive(text)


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
# 进度」「核验毛利率是否跌破披露阈值」「核验基金退出主要股东名单」是有效
# 核验）——再补充仓位词与 T1 买卖编号（真正交易指令标记）。
# 数字指令模式共享同一真源：「增持至4%」类带数字的调仓指令即使词表豁免裸词
# 「增持」也被模式拒绝；报价触发 + 执行动作的组合语境（「跌破20元立即退出」）
# 同样由模式拒绝，裸词研究语境不扩大拒绝。共享真源在本模块，orchestrator 与
# 渲染层复用同一词表与模式，避免平行词表漂移；槽位逐条拒绝，不拖走同条目的
# 有效证据，经理边界不继承情报侧评级引用豁免。
_SLOT_MANAGER_ONLY_WORDS = frozenset({"增持", "减持", "跌破", "兑现", "首批", "退出"})
SLOT_DIRECTIVE_WORDS = (
    *(word for word in DIRECTIVE_WORDS if word not in _SLOT_MANAGER_ONLY_WORDS),
    "半仓", "满仓", "T1-L", "T1-R", "T1-S1", "T1-SL",
)
SLOT_DIRECTIVE_PATTERNS = (
    r"[增减]持\s*[至到]\s*\d",
    # 报价触发词带价格数字且紧接执行动作（「跌破20元立即退出」「跌破20元后
    # 立即退出」「跌破20元，立即退出」「跌破20元就退出」）：组合语境构成执行
    # 指令。触发与动作之间只容许有限的条件/执行连接词（后/就/则/再/即/立即
    # 等）与常用标点的组合——每个 token 都在词表内、可重复但任意主体文本
    # （「基金是否」「订单」类）断开即不匹配，不跨主体吞入（issue #115 复审：
    # 「核验股价跌破20元后基金是否退出前十大股东」是合法核验）。
    r"(?:跌破|收复|站上|回落至|回落到|触及|到达)\s*\d+(?:\.\d+)?\s*元?\s*"
    r"(?:(?:立即|即刻|马上|直接|一律|全部|后|就|则|再|即|[，,、；;：:])\s*)*"
    r"(?:退出|离场|清仓|卖出|买入|兑现)",
)


def _action_carries_directive(text: str) -> bool:
    masked = mask_research_role_terms(str(text or ""))
    if any(word in masked for word in SLOT_DIRECTIVE_WORDS):
        return True
    return any(re.search(pattern, masked) for pattern in SLOT_DIRECTIVE_PATTERNS)


# 非估值报告的固定结论表述（宪法提示词与非估值信号一句话同一写法）：终读与经理稿里的
# 「行动保持观察与条件跟踪」是综合动作陈述，随规则表固定动作释义一并识别。
OBSERVATION_CONCLUSION = "观察与条件跟踪"
# 核验动词族：事件核验动作的同义归一，也用来认出读者自己的前置核验步骤。
VERIFY_ACTION_VERBS: tuple[str, ...] = ("核验", "复核", "复查", "查对", "核对")
# 并列连词（唯一真源）：祈使动作的收尾识别、指令子句的对齐与终读的总分/综合动作去重共用。
COORDINATORS = r"并且|以及|同时|[且并和与及、]"
# 连接成分：并列协调器加终读常见的转折连词「但/但是」。终读的总分/综合动作陈述边界
# （render 的 _STATEMENT_END）、完整评级槽的闭合右边界与附着操作参数的分段边界共用
# 同一份——槽后经已知并列或转折连词独立续接的子句是另一条语句，不破坏槽边界；槽后
# 直连的操作数文字仍不是。
_STATEMENT_LINK = rf"(?:{COORDINATORS}|但是|但)"
_STATEMENT_LINK_RE = re.compile(_STATEMENT_LINK)
_STATEMENT_LINK_TOKEN_RE = re.compile(rf"(?:{_STATEMENT_LINK})\s*")

# 自然语言研究（旧 playbook、终读研究句）的执行指令边界。结构化动作槽用上面的裸词
# 强守卫；自由文本里「购买设备」「买入评级」「基金持有至年报的原因」「是否退出」
# 「大股东减持至4%」「公司实际卖出价格：28元」都是研究，所以这里只认明确执行
# 模式，并一次扫描完整原文找出指令区间——触发与动作之间的空格、逗号、分号、连接词、
# 限定词都属于同一条指令；当前报告规则计划的权威文本（rule_statements）同属指令
# 区间，不在正则里重抄 builder 的模板。不以裸词全局匹配：动作须由触发、价位或句段
# 起首的祈使引出，并落在句段末尾、连接词或并列连词之前（可带规则计划模板里的常见
# 宾语与口令）；动作后的括注由成对括号层按内容判定，不并入指令区间。
_TRADE_ACTIONS = r"退出|离场|清仓|卖出|买入|兑现|建仓|止损|止盈|加仓|减仓|介入|执行|触发首批|补第[一二三]批"
# 显式「投资者」引导（投资者+应/宜/需/要/可）是读者自己的祈使引导词，与第三方主体不同
# （基金/股东/公司后的动作是研究）：句段起首的祈使、触发与动作之间的连接成分、价位动作
# 与「持有至」的粗匹配共用；不带「投资者」的裸「宜/需/要/可」不扩大为指令。
_INVESTOR_LEAD = r"投资者(?:应|宜|需|要|可)"
# 祈使句段起首的语气/时态引导词；动作前有主语（基金/股东/公司）的是研究。
_READER_LEADS = (
    r"应该|应当|需要|可以|继续|保持|维持|立即|即刻|马上|直接|一律|全部|随即|随后|然后|此后|届时"
    r"|长期|建议|请|可|应|宜|需|仍|暂|先|再|将|即|就"
    rf"|{_INVESTOR_LEAD}"
)
_EXEC_OBJECT = r"(?:(?:全部|所有)(?:持仓|仓位)?|至少一半|一半|半仓|止损纪律|纪律)?"
_ACTION_END = rf"(?=$|[^\u4e00-\u9fff]|再|后|(?:{COORDINATORS}))"
# 附属操作参数形态（评级槽右边界与动作后括注判定共用的同一份已知操作参数语法）：执行
# 对象正词（全部持仓/半仓…）、狭义数字单位（300股/3%/28元）、既有中文数字分批参数
# （分两批，与执行动作里的「补第[一二三]批」同族）或既有按价执行参数括注（按收盘价等）。
# 括注按句段规则切段后判定：任一段是参数（_operand_annotation）时括注是附属操作参数，
# 采用阶段不豁免评级标签；各段全是参数（_parameter_annotation）才随动作整条删除——
# 参数段之后跟独立事实的括注（「（全部持仓，北美订单尚未验收）」）保留独有研究；
# 带日期或文字的口径括注（「（2025年年报口径）」「（维持评级）」）不是参数
_RATING_SLOT_PARAMETER_RE = re.compile(
    rf"(?:{_EXEC_OBJECT}|\d+(?:\.\d+)?\s*[%元股]"
    rf"|分[一两二三四五六七八九十]批"
    rf"|(?:(?:仅|只)?\s*(?:按|在|于)\s*(?:\d+(?:\.\d+)?\s*元?|收盘价|开盘价)))\s*"
)
_ACTION_TAIL = rf"{_EXEC_OBJECT}{_ACTION_END}"
# 附着参数跨句读段推进的真句界上限（「评级为“买入”。20元…」的 20元 是另一句的价格
# 事实，不附着到前一句的评级槽）；整句边界集与 render._SENTENCE_SPLIT_ENDS 同一语义。
# 只用于跨句段附着消费（槽尾判定、跨段推进的完整分隔检查），不是分段器的一部分：
# 括注是封闭单元，_parameter_segments 遍历括注内的全部分段。
_SENTENCE_SCOPE_ENDS = "。．！？!?"


def _parameter_segments(content: str) -> List[tuple[int, int, str]]:
    """附着操作参数的唯一分段决策，中性括号感知扫描：按句段标点与槽闭合/终读陈述
    共用的连接词表 _STATEMENT_LINK 切出的参数分段（同一套括号感知扫描，不做新词表），
    返回 (content 内起点, 终点, 分段文字)，遍历全部内容——括注内部的句读不截断
    （「（全部持仓。北美订单尚未验收）」的两段都可见），真句界上限由跨句段附着消费
    施加（_parameter_tail 的同句范围、跨段推进的完整分隔检查）。「全部持仓，分两批」
    「全部持仓并分两批」「但只按收盘价」都切成参数段，「全部持仓，北美订单尚未验收」
    的第二段是独立事实。"""
    segments: List[tuple[int, int, str]] = []
    for start, end in _segment_ranges(content):
        clause = content[start:end]
        cursor = 0
        for link_start, link_end in _links(clause, 0, len(clause), _STATEMENT_LINK_TOKEN_RE):
            segments.append((start + cursor, start + link_start, clause[cursor:link_start]))
            cursor = link_end
        segments.append((start + cursor, end, clause[cursor:]))
    return segments


def _operand_annotation(content: str) -> bool:
    """括注按参数分段（_parameter_segments）后任一段整体是一个已知操作参数
    （_RATING_SLOT_PARAMETER_RE 完整匹配）：整条括注是附属操作参数、不是独立口径括注
    ——评级槽不豁免（采用阶段的保守方向），「（全部持仓，分两批）」「（全部持仓并
    分两批）」「（全部持仓，北美订单尚未验收）」都不豁免。"""
    return any(
        _RATING_SLOT_PARAMETER_RE.fullmatch(segment.strip())
        for _, _, segment in _parameter_segments(content) if segment.strip()
    )


def _parameter_annotation(content: str) -> bool:
    """括注按参数分段（_parameter_segments）后各段都是已知操作参数（删除方向的全量
    判定）：「（全部持仓，分两批）」全由参数构成，随动作整条删除；参数段之后跟着
    独立事实的括注是研究证据，保留（采用阶段的不豁免判定见 _operand_annotation）。"""
    texts = [segment.strip() for _, _, segment in _parameter_segments(content) if segment.strip()]
    return bool(texts) and all(
        _RATING_SLOT_PARAMETER_RE.fullmatch(segment) for segment in texts
    )


def _parameter_tail(value: str, cut: int) -> bool:
    """槽尾（分隔标点或连接词）之后、同一外层句子内的首个真实分段仍是已知操作参数：
    已知参数经句段/连接边界附着在评级上，边界字符本身不能把它转成独立事实（「评级为
    “卖出”，只按收盘价」「评级为“卖出”并分两批」不豁免）；真句界收口跨句附着（「评级
    为“买入”。20元…」的价格事实是另一句）；是研究文字则槽闭合（「，仍需核对合同」
    「并维持原目标价」「且维持原目标价」豁免）。"""
    scope = next(
        (i for i, char in enumerate(value[cut:]) if char in _SENTENCE_SCOPE_ENDS),
        len(value) - cut,
    )
    segments = [
        segment.strip()
        for _, _, segment in _parameter_segments(value[cut:cut + scope]) if segment.strip()
    ]
    return bool(segments) and _RATING_SLOT_PARAMETER_RE.fullmatch(segments[0]) is not None


def _parameter_prefix_end(text: str, start: int, stop: int) -> int:
    """[start, stop) 上连续已知操作参数前缀的终点（连同紧随的并列/转折连接词）：
    动作后的附属参数序列随动作删除只延伸到这段连续前缀，其后的独立事实保留
    （「…并分两批且合同尚未验收」删到参数前缀末尾，独立事实连同自己的连接词开头
    留给句段装配处理）。调用范围是单个句段（stop 为段界），真句界上限由段边界
    天然保证，不在此重复施加。"""
    end = start
    for _, seg_stop, segment in _parameter_segments(text[start:stop]):
        if not segment.strip():
            continue
        if _RATING_SLOT_PARAMETER_RE.fullmatch(segment.strip()) is None:
            break
        end = start + seg_stop
    if end > start:
        link = _STATEMENT_LINK_TOKEN_RE.match(text, end, stop)
        if link is not None:
            end = link.end()
    return end


_TRADE_ACTION = rf"(?<![不否])(?:{_TRADE_ACTIONS}){_ACTION_TAIL}"
_EXEC_GLUE = (
    rf"\s*(?:(?:{_READER_LEADS}|无条件|重新|以后|之后|则|后|在|于|按|(?:止损|止盈|支撑|压力|阻力)位"
    r"|[，,、；;：:]|\d+(?:\.\d+)?\s*[%元]?)\s*)*"
)
# 句读基础常量：句段切分与祈使句段起首共用（冒号只作起首边界；数字内的半角逗号不切）
_SEGMENT_ENDS = "，,；;。．！？!?"
_CLAUSE_HEAD = rf"(?:^|(?<=[{_SEGMENT_ENDS}：:]))\s*"
# 并列连词之后须带引导词才是明确指令（「…且建议卖出」「…且立即卖出」）；不带引导词的动作
# 承接前一分句的主语，只在相邻前一动作已是读者指令时才承接同一指令语境。
_AFTER_LINK = r"(?:(?<=[且并和与及、])|(?<=并且)|(?<=以及)|(?<=同时))\s*"
# 引导词段命名（head_lead=句段起首、carried_lead=并列承接起首）：命中是否带读者引导
# 由共享分类读模式自己匹配到的这一段（_exec_hit_reader_directive），不从命中串重新分类。
_DIRECTED_HEAD = (
    rf"(?:{_CLAUSE_HEAD}(?P<head_lead>(?:(?:{_READER_LEADS})\s*)*)"
    rf"|{_AFTER_LINK}(?P<carried_lead>(?:(?:{_READER_LEADS})\s*)+))"
)
# 「持有至」另认读者自己的前置核验步骤（「核验订单后持有至年报」是指令）。被核验的是
# 基金/股东等第三方主体自身行为（「基金解禁」「股东减持」「该基金是否于限售解禁」）
# 时，整句是客观事实核验而不是指令；主体只是修饰核验材料（「基金公告」「机构研报」
# 「大股东增持公告」「解禁后发布的公告」）或行为出现在持有之后的期限里时，余下的持有
# 仍是读者指令。正则只粗匹配「核验…后持有至」形态，事实豁免由
# _hold_span_is_third_party_research 绑定持有之前的核验前置段精确判定，不做整句例外。
_INSTITUTION_ACTORS = r"基金|股东|机构|高管|管理层|券商"
# 核验动词后紧跟的独立主体：可带「该」「大」修饰（该基金、大股东），不作任意前缀扫描
_ACTOR_SUBJECT = rf"(?:该|大)?(?:{_INSTITUTION_ACTORS})"
# 「后」与「持有至」之间的整段引导词结构：已知祈使引导词（_READER_LEADS）可叠加，
# 其中含明确祈使词（建议/请/应当/应该/应或显式投资者引导）才是读者指令——「仍应」
# 「仍建议」「就应当」是指令；「仍」「就」单独或叠加只是事实可能的承接标志。整段须
# 全部由已知引导词拼成，「响应」「反应」等含「应」的词拼接不上，不做全句字面匹配。
_HOLD_DIRECTIVE_LEADS_RE = re.compile(
    rf"(?:{_READER_LEADS}\s*)*(?:{_INVESTOR_LEAD}|建议|请|应当|应该|应)(?:{_READER_LEADS}\s*)*"
)
# 已知核验材料尾名（两处材料判定共用这一份词表）：核验的是公告/研报/报道/描述本身
# （「已解禁的公告」「已解禁的最新公告」，材料名前的修饰不影响），其后的持有是读者
# 动作；「公司的锁定期结束」「限制期满」之类期限末尾不是材料。
_MATERIAL_TAILS = r"公告|研报|报道|描述"
_MATERIAL_TAIL_RE = re.compile(rf"(?:{_MATERIAL_TAILS})\s*$")
# 主体修饰核验材料的定语形态：出材料动词（可带体标记「过/了」）加「的」引出材料尾名
# （「在去年发布的公告」「在去年披露过的增持公告」）；定语跨度里跨不过另一个同构的
# 定语标记（出材料动词加「的」），命中的是绑定最终材料的那个动词（内层「公司发布的
# 回购公告后」只是时间参照，末尾「由该基金披露的增持公告」才是核验材料）；材料名里的
# 动词（「预披露公告」）没有「的」不算定语标记；「公司发布最新的回购公告」是出材料的
# 事件（「的」不在动词后），不因句中出现「的」而当成材料。
_ISSUING_VER = r"(?:发布|披露|出具|公布)(?:过|了)?的"
_MATERIALIZED_BY_SUBJECT_RE = re.compile(
    rf"(?P<attribute>{_ISSUING_VER})(?:(?!{_ISSUING_VER}).)*?(?:{_MATERIAL_TAILS})\s*$"
)
# 主体行为的时间从句开头：在/于，可带「是否」「已」（各自独立出现）
_TIME_CLAUSE_RE = re.compile(r"(?:是否)?(?:已)?[在于]")
# 明确发布者片段：绑定最终材料的动词之前、最近一层时间参照（内层「后」）之内的局部
# 槽位须整体是「[普通时间词] [由] [其他] 实体 [普通时间词]」才认发布者（「公司」「公司
# 去年」「去年公司」「去年由该基金」「其他股东」）；「股东大会后」「作为公司股东」「去年」
# 没有可识别发布者。发布者前后复用同一份普通时间词，不用任意短后缀——否则「股东会议」
# 会被当成股东发布者，也不扩展其它自然语言同义词。普通时间词按分组件组合成一个入口：
# 年份（数字年份或去年/今年）可接月、日，月可单独出现或接日，有效 ISO 日期同一语义。
_DATE_YEAR = r"(?:\d{4}年|去年|今年)"
_DATE_MONTH = r"\d{1,2}月"
_DATE_DAY = r"\d{1,2}日"
_ORDINARY_TIME = (
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|{_DATE_YEAR}(?:{_DATE_MONTH}(?:{_DATE_DAY})?)?|{_DATE_MONTH}(?:{_DATE_DAY})?|此前)"
)
_PUBLISHER_SLOT_RE = re.compile(
    rf"(?:{_ORDINARY_TIME})?由?(?P<other>其他)?"
    rf"(?P<publisher>(?:该|大)?(?:公司|{_INSTITUTION_ACTORS}))(?:{_ORDINARY_TIME})?"
)
_HOLDER_SUBJECT_TAIL_RE = re.compile(
    rf"{_ACTOR_SUBJECT}(?:是否)?(?:于|在)?[^{_SEGMENT_ENDS}]*?"
    r"(?:解禁|减持|增持|回购|退出|买入|卖出|清仓|调仓|持有)\s*$"
)
_HOLDER_BARE_TAIL_RE = re.compile(rf"{_ACTOR_SUBJECT}\s*$")
# 「核验…后（引导词）持有至…」指令区间：粗匹配核验宾语（target）+ 连接「后」+ 已知
# 引导词（lead），两个命名组由 _hold_span_is_third_party_research 直接消费，不再对
# 整个命中串二次扫描（引导词「随后」自身含「后」）；没有前置核验的直接命令
# （「建议持有至年报」）两组为空，按指令处理。
_HOLD_DIRECTIVE_PATTERN = re.compile(
    rf"(?:{_DIRECTED_HEAD}"
    rf"|{_CLAUSE_HEAD}(?:{'|'.join(VERIFY_ACTION_VERBS)})"
    rf"(?P<target>[^{_SEGMENT_ENDS}]*?)后\s*(?P<lead>(?:{_READER_LEADS}\s*)*)"
    rf")持有\s*[至到]\s*.+?(?=$|[，,；;。．！？!?（）()]|(?:{COORDINATORS}))"
)


def _independent_publisher(local: str, holder: str) -> bool:
    """绑定最终材料的出材料动词之前、最近一层时间参照之内的局部片段，是否是明确、
    且与核验主体不同的发布者。

    片段须整体匹配发布者形态（_PUBLISHER_SLOT_RE）再比较主体：带「其他」限定的发布者
    与主体同类也明确不同（「其他股东」「其他基金」），其余按主体归一比较——「公司」
    「公司去年」「去年公司」是独立发布者，「去年由该基金」「该基金」的发布者就是核验
    主体本身；「股东大会后」「作为公司股东」「去年」没有可识别发布者，都不豁免。
    """
    publisher = _PUBLISHER_SLOT_RE.fullmatch(local)
    if not publisher:
        return False
    if publisher.group("other"):
        return True
    return publisher.group("publisher").lstrip("该大") != holder.lstrip("该大")


def _hold_span_is_third_party_research(match: re.Match[str]) -> bool:
    """「核验…后（引导词）持有至…」命中是第三方主体行为的客观核验时返回 True（保留
    为研究），直接消费命中的核验宾语（target）与引导词（lead）两个命名组。

    同一个核验前置解析内依次看：引导词整段由已知修饰词叠加明确祈使词或显式投资者
    引导组成时优先判指令（「核验基金解禁后建议持有至年报」「核验基金解禁后仍应持有至
    年报」「核验基金解禁后投资者宜随后持有至年报」）；核验动词后紧跟独立主体时，
    「在/于」或带「是否」「已」的「在/于」开头是主体行为的时间结构（「是否在公司发布
    最新的回购公告后持有至」「已在公司发布的回购公告后仍持有」），其中宾语是主体自己
    出材料的定语（「在去年发布的公告」「在去年披露过的增持公告」）不算——绑定最终材料
    的动词之前、最近一层时间参照之内整体是明确发布者片段、且与核验主体不同时仍是时间
    参照，有无「是否」同判（「是否在公司发布的回购公告后仍持有」「在公司去年披露过的
    回购公告后仍持有」；内层时间参照里的发布者不算，发布者就是主体本身的「由该基金披露
    过」不算独立，「股东大会后」「作为公司股东」里的机构字面不是发布者）；「是否」开头是主体的行为从句，宾语以已知材料尾名
    收尾时是核验材料（「是否已解禁的最新公告」）；宾语直接以主体自身行为收尾（「基金
    解禁」）或宾语即主体（「该基金」）时属事实；主体只是材料定语（「基金公告」）、
    主体行为只是核验材料的修饰（「解禁后发布的公告」）或出现在持有之后的期限里时
    不豁免。"""
    groups = match.groupdict()
    target, lead = groups["target"], groups["lead"]
    if not target:
        return False
    if _HOLD_DIRECTIVE_LEADS_RE.fullmatch((lead or "").strip()):
        return False
    target = target.strip()
    subject = re.match(rf"(?P<holder>{_ACTOR_SUBJECT})(?P<predicate>.*)$", target)
    if subject:
        holder, predicate = subject.group("holder"), subject.group("predicate")
        clause = _TIME_CLAUSE_RE.match(predicate)
        if clause:
            attribute = _MATERIALIZED_BY_SUBJECT_RE.search(target)
            # 发布者只看绑定最终材料的动词之前、最近一层时间参照之内的局部片段
            # （槽位取 target 上时间参照开头到该动词之间的同坐标片段）
            local = (
                target[subject.start("predicate") + clause.end():attribute.start()].rsplit("后", 1)[-1]
                if attribute else ""
            )
            if not attribute or _independent_publisher(local, holder):
                return True
        elif predicate.startswith("是否") and not _MATERIAL_TAIL_RE.search(target):
            return True
    return bool(_HOLDER_SUBJECT_TAIL_RE.search(target) or _HOLDER_BARE_TAIL_RE.search(target))


def _exec_directive_hit_is_valid(pattern: re.Pattern[str], match: re.Match[str]) -> bool:
    """执行指令命中是否有效：直接匹配与并列承接（carried）共用同一判定——持有区间
    是第三方主体行为的客观核验时不作指令（第二句「核验基金解禁后持有至年报披露」
    随明确动作保留）。"""
    return not (pattern is _HOLD_DIRECTIVE_PATTERN and _hold_span_is_third_party_research(match))


def _exec_hit_reader_directive(pattern: re.Pattern[str], match: re.Match[str]) -> bool:
    """一次真实共享命中是否是读者指令；显式祈使证据只取模式自身结构标注的位置。

    触发→动作命中（trigger match source）本身就是读者指令；持有指令命中读它暴露的
    lead 命名组（「核验基金解禁后投资者宜随后持有至年报」「核验基金解禁后建议持有至
    年报」的祈使引导在核验前置段之后，从命中串开头重匹配看不到）；其余命中读模式自己
    匹配到的引导词段（句段起首 head_lead/carried_lead、价位之后 lead：「20元建议买入」
    「20元建议重新买入」——价位段词法允许既有「重新」修饰，组词法已验证段内全是已知
    引导 token，明确性只取段中须出现的既有明确祈使词（search），与整段 fullmatch 同判）。
    没有命名引导词段的命中回退按命中串开头判定（这些模式的头就在命中串开头）。
    actor_fact_spans 与 _directive_spans 消费同一份判定，不做整串二次分类。"""
    if pattern is _TRIGGER_DIRECTIVE_RE:
        return True
    groups = match.groupdict()
    segments = [groups[name] for name in ("lead", "head_lead", "carried_lead") if groups.get(name)]
    if segments:
        return any(_HOLD_DIRECTIVE_LEADS_RE.search(segment.strip()) for segment in segments)
    return bool(_HOLD_DIRECTIVE_LEADS_RE.match(match.group()))


# 触发 → 连接成分 → 动作：句段位置无关的已知条件指令（「若跌破20元并立即清仓」带主体
# 也成立），终读引文的主体归属判断只消费它的真实命中。
_TRIGGER_DIRECTIVE_RE = re.compile(
    r"(?:跌破|收复|站上|站稳|回落至|回落到|回调至|回调到|触及|到达|低于|高于|突破"
    r"|回踩|企稳|放量|左侧|右侧|逢低|逢高)"
    + _EXEC_GLUE + rf"(?:(?:{COORDINATORS.replace('、', '')})\s*{_EXEC_GLUE})?"
    + rf"(?<![不否])(?:{_TRADE_ACTIONS}|[买卖]){_ACTION_TAIL}"
)
_EXEC_DIRECTIVE_PATTERNS = (
    # 「跌破20元，立即卖出全部持仓」「跌破 94.0 立即止损」「站稳28元，介入」；并列连词
    # （顿号已是连接句读，不重复列入）至多一个可选连接 token，其后仍可接原有的引导词/
    # 价位/句读（「跌破20元，并清仓」「跌破20元，并在20元清仓」「跌破20元，同时重新建仓」，
    # 连词与其后空白一起可选）；连词不进入可重复的连接成分，避免量词内多分支歧义造成的
    # 回溯开销
    _TRIGGER_DIRECTIVE_RE,
    # 句段起首的祈使：「卖出」「建议买入」「立即卖出」；以及「随后/建议/核验订单后持有至…」
    re.compile(_DIRECTED_HEAD + _TRADE_ACTION),
    _HOLD_DIRECTIVE_PATTERN,
    # 紧跟价位的动作，只在句段起首（可带引导词与「在/按」）：「30元买入」「按8.5执行」
    # 「建议在28元重新建仓」；「该基金已在28元卖出」这类带主语的历史事实不匹配。
    # 头部引导词段与句段起首祈使共用 _DIRECTED_HEAD（head_lead），价位之后的整段引导词
    # 命名 lead（捕获组在重复 token 之外，整段读取：「20元建议买入」「20元建议立即买入」
    # 「20元投资者应随后买入」的祈使引导都在价位之后）
    re.compile(
        rf"{_DIRECTED_HEAD}(?:(?:在|按)\s*)?"
        rf"(?<![\d.])\d+(?:\.\d+)?\s*元?\s*(?P<lead>(?:(?:{_READER_LEADS}|重新)\s*)*)" + _TRADE_ACTION
    ),
    # 明确的仓位百分比：「加仓至4%」；增持/减持与仓位须在句段起首（「大股东减持至4%」是研究）
    re.compile(
        r"(?<![不否])(?:(?<![\u4e00-\u9fff])(?:[增减]持|仓位|持仓)|(?:加仓|减仓|建仓|补仓|清仓))"
        r"\s*(?:至|到|为)\s*\d"
    ),
    # 句段起首的操作标签与模拟交易点位：「买入条件：」「首批28元，补仓26元，止损24元」
    re.compile(_CLAUSE_HEAD + rf"(?:{_READER_LEADS})?(?:{_TRADE_ACTIONS})(?:条件|时机|规则|方案)\s*[:：]"),
    re.compile(
        _CLAUSE_HEAD + r"(?:(?:首批|第二批)\s*\d+(?:\.\d+)?\s*元"
        r"|(?:补仓|建仓|加仓|减仓|止损|止盈|入场|离场)(?:入场价|价|价位|价格|位)?\s*[:：]?\s*\d+(?:\.\d+)?)"
    ),
)
# 顺承连接词：句子整理里前一子句尾部的顺承链接，也是机构主体引文里谓语链跨句读续接的
# 具体连接词（「买入300股，随后卖出全部持仓」）
_SEQUENCE_LINKS = r"之后|以后|此后|然后|随后|届时|后"
_SEQUENTIAL_LINK_RE = re.compile(rf"(?:{_SEQUENCE_LINKS})\s*$")
_COORDINATOR_TOKEN_RE = re.compile(rf"(?:{COORDINATORS})\s*")
_COORDINATOR_TAIL_RE = re.compile(rf"\s*(?:{COORDINATORS})\s*$")
# 机构主体引文里谓语链跨句续接时，下一句段起首的顺承连接词
_SEQUENCE_HEAD_RE = re.compile(rf"(?:{_SEQUENCE_LINKS})")
# 动作后括注里的已知简短执行参数（整条括注完整匹配）：真实价位（数字或收盘价/开盘价）
# 或执行时段（「仅按收盘价」「执行时段上午」）。依附于同一动作，不作为新研究；
# 「在北美交付的订单尚未验收」「按收盘价估算的大宗交易折价已收窄」这类事实不匹配。
_TIME_NOTE_RE = re.compile(r"(?:\d{1,2}:\d{2}|[上下]午|盘[前后中]|早盘|午盘|尾盘)\s*(?:以?[前后])?")
_PARAMETER_NOTE_RE = re.compile(
    rf"(?:(?:仅|只)?\s*(?:按|在|于)\s*(?:\d+(?:\.\d+)?\s*元?|收盘价|开盘价)"
    rf"|(?:{_TRADE_ACTIONS})\s*时段\s*{_TIME_NOTE_RE.pattern})"
)
# 权威规则文本的构词单元：数值、空白、≥/≤、句读与其余字面
_RULE_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?|\s+|[≥≤]|[，,、；;：:]|.", re.DOTALL)


def _rule_pattern(statement: str) -> re.Pattern[str]:
    """权威规则文本的可匹配形式：空白（可换成已有连接词）、数值（.0 与整数等价）旁的
    单位与句读宽松，「≥/≤」认文字写法（「到达 106.0 分批止盈至少一半」也匹配
    「到达 106 元后分批止盈至少一半」）。"""

    def flexible(token: str) -> str:
        if token.isspace():
            return rf"(?:\s|[，,、；;])*(?:(?:{_READER_LEADS}|后)\s*(?:\s|[，,、；;])*)*"
        if token[0].isdigit():
            whole, _, decimal = token.partition(".")
            number = re.escape(whole) + (r"(?:\.0+)?" if not decimal.strip("0") else re.escape(f".{decimal}"))
            return number + r"(?:\s*(?:元|%|成))?\s*[，,、；;]?"
        if token == "≥":
            return r"(?:≥|>=|达到|不低于|不小于)"
        if token == "≤":
            return r"(?:≤|<=|不超过|不高于)"
        return r"[，,、；;：:]?" if token in "，,、；;：:" else re.escape(token)

    return re.compile("".join(flexible(token) for token in _RULE_TOKEN_RE.findall(statement)))


def rule_statements(dims: Mapping[str, Any]) -> tuple[re.Pattern[str], ...]:
    """当前报告规则计划与阶段决策的权威规则文本（可匹配形式）。

    同源去重的前提是内容已有落点：只取 status=ok 且规则表实际展示或带明确交易语义的
    内容——入场计划、风险约束、带交易语义的执行清单条目（结构化动作槽的同一裸词
    边界）、阶段即时行动与观察条件，按分号切成明确语句。无点位观察方案里的
    「复核数据源支撑位口径，修复后重新生成方案」是规则表不显示的研究核验，不列入。
    自由文本里与这些文本同源的片段属于规则表出口，由 research_text 按同一执行区间
入口标记完整区间；视图内求一次，终读、旧 playbook、结构化核验与事件表日历两列
（只以规则文本为匹配模式）共用。
    """
    texts: List[str] = []
    plan, phase = dims.get("plan"), dims.get("phase")
    if getattr(plan, "status", None) == "ok":
        strategy = getattr(plan, "position_strategy", None)
        texts += [str(getattr(strategy, name, None) or "") for name in ("entry_plan", "risk_control")]
        texts += [
            str(item) for item in (getattr(plan, "action_checklist", None) or [])
            if _action_carries_directive(item)
        ]
    decision = getattr(phase, "phase", None) if getattr(phase, "status", None) == "ok" else None
    if decision:
        texts.append(str(getattr(decision, "immediate_action", None) or ""))
        texts += [str(item) for item in (getattr(decision, "watch_conditions", None) or [])]
    return tuple(
        _rule_pattern(statement)
        for text in texts for statement in (part.strip() for part in text.split("；")) if statement
    )


def _segment_ranges(
    text: str, separators: str = _SEGMENT_ENDS
) -> List[tuple[int, int]]:
    """括号外句读切出的句段字符区间（separators 为句读集）：括号内的句读、数字内的半角
    逗号与分号（1,500.5）不切。整句切分与子句切分共用这一套括号感知扫描。"""
    ranges: List[tuple[int, int]] = []
    start, depth = 0, 0
    for index, char in enumerate(text):
        if char in "（(":
            depth += 1
        elif char in "）)":
            depth = max(depth - 1, 0)
        elif not depth and char in separators:
            in_number = char in ",;" and index > 0 and text[index - 1].isdigit() and text[index + 1 : index + 2].isdigit()
            if in_number:
                continue
            if text[start:index].strip():
                ranges.append((start, index))
            start = index + 1
    if text[start:].strip():
        ranges.append((start, len(text)))
    return ranges


def segment_pieces(
    text: str, separators: str = _SEGMENT_ENDS
) -> List[tuple[str, str]]:
    """括号外句读切出的（句段, 其后句读），句读原样保留供重接。"""
    ranges = _segment_ranges(text, separators)
    return [
        (text[start:end].strip(), text[end:(ranges[index + 1][0] if index + 1 < len(ranges) else len(text))].strip())
        for index, (start, end) in enumerate(ranges)
    ]


def _top_level_parens(text: str) -> List[tuple[int, int]]:
    """最外层成对括号的区间（未闭合的左括号不计）。"""
    pairs: List[tuple[int, int]] = []
    opened: Optional[int] = None
    depth = 0
    for index, char in enumerate(text):
        if char in "（(":
            if not depth:
                opened = index
            depth += 1
        elif char in "）)" and depth:
            depth -= 1
            if not depth and opened is not None:
                pairs.append((opened, index))
    return pairs


def _research_in_segment(
    text: str, start: int, end: int, spans: List[tuple[int, int]],
    exec_patterns: tuple[re.Pattern[str], ...] = _EXEC_DIRECTIVE_PATTERNS,
    carry: Sequence[tuple[int, int]] = (),
) -> tuple[str, bool, List[tuple[int, int]]]:
    """句段里指令子句之外的研究、指令是否从句段开头起，以及原文坐标的删除区间。

    每个指令区间对齐到它所在的并列子句（两侧最近的并列连词；持有期限、仓位比例等仍是
    同一动作的部分），逐条去掉与指令相交的子句及其连词，两端与两条指令之间的独立事实
    保留；指令之后未被指令覆盖、且不是执行参数类型的括注是研究（「到达 106.0 分批止盈
    至少一半（北美订单尚未验收）」留括注，去掉外层括号）。删除区间是字符串与区间两个
    输出的同一批原始范围（字符串装配由本函数的拼接器一次完成，区间路径透出同一份）：
    carry 是前一句段伸出段尾的附着删除区间，并入本段拼接后继续透传给遍历层。
    """
    links = _links(text, start, end)
    # 串联动作：读者指令状态从其所在子句开头起，只沿相邻连续动作传递（「跌破20元立即止损并
    # 清仓」「买入并持有至年报」），遇到事实或带主语的动作就断开（「…且该基金已买入并持有
    # 至年报」）。承接的下一动作只取既有模式真实匹配到的跨度，其余仍按独有研究处理。
    clause_heads = [start, *(link_end for _, link_end in links)]  # 各并列子句的起点
    known, carried = list(spans), []
    for index, (link_start, link_end) in enumerate(links):
        clause = text[clause_heads[index]:link_start]
        head = clause_heads[index] + len(clause) - len(clause.lstrip())
        if not any(clause_heads[index] <= s <= head and e <= link_start for s, e in known):
            continue
        clause_end = links[index + 1][0] if index + 1 < len(links) else end
        for pattern in exec_patterns:
            match = pattern.search(text[link_end:clause_end])
            if match and _exec_directive_hit_is_valid(pattern, match):
                carried.append((link_end + match.start(), link_end + match.end()))
                known.append(carried[-1])
                break
    removals: List[tuple[int, int]] = [
        span for span in carry if span[0] < end
    ]
    passthrough = [span for span in carry if span[0] >= end]
    for span_start, span_end in (*spans, *carried):
        if span_end <= start or span_start >= end:
            continue
        cut = min(span_end, end)
        left = max((link_start for link_start, link_end in links if link_end <= span_start), default=start)
        link_start, link_end = min(((a, b) for a, b in links if a >= cut), default=(end, end))
        # 动作之后的括注逐个判定：只描述执行参数的随动作去掉，独有研究保留（顺序对称）；
        # 无括注时动作经边界衔接的连续参数前缀（「并分两批」「但只按收盘价」）随动作
        # 删除，只延伸到连续参数前缀，其后的独立事实与后续句子保留
        parens = _trailing_parens(text, cut, link_start)
        removal_end = parens[0][0] if parens else link_end
        if not parens:
            removal_end = max(removal_end, _parameter_prefix_end(text, cut, end))
        removals.append((max(start, left), removal_end))
        removals.extend((opened, closed + 1) for opened, closed in parens if _is_parameter_note(text[opened + 1:closed]))
    if not removals:
        return text[start:end].strip(), False, list(carry)
    segment = text[start:end]
    parts = [
        text[a:b].strip() for a, b in _remaining(start, end, sorted(r for r in removals if r[0] < end))
    ]
    research = "，".join(_bare_notes(part) for part in parts)
    head_removed = min(left for left, _ in removals) <= start + len(segment) - len(segment.lstrip())
    if any(r_end >= end for r_start, r_end in removals if r_start < end):
        # 本段删除触及段尾时，紧邻下一句段起首的连续已知操作参数前缀附着在同一动作上
        # （「评级为“卖出”，全部持仓，分两批」）：单跳伸出一段，链式续接由遍历层把
        # 伸出区间作为 carry 传给下一段完成；分隔检查取到下一段起点的完整分隔——夹在
        # 中间的真句界（「建议立即卖出，。20元…」）之后的文字是新语句，不附着
        ranges = _segment_ranges(text)
        position = next((i for i, (a, b) in enumerate(ranges) if a == start and b == end), None)
        if position is not None and position + 1 < len(ranges):
            next_start = ranges[position + 1][0]
            gap = text[end:next_start]
            prefix_end = _parameter_prefix_end(text, next_start, ranges[position + 1][1])
            if (
                prefix_end > next_start
                and not any(char in _SENTENCE_SCOPE_ENDS for char in gap)
                and not any(r[0] == next_start and r[1] >= prefix_end for r in removals)
            ):
                removals.append((next_start, prefix_end))
    return research, head_removed, sorted({*removals, *passthrough})


def _is_parameter_note(inner: str) -> bool:
    """执行参数括注：直接文本是已知价位/时段参数，内部的括注都是纯时间附注
    （「仅按收盘价（14:55后）」）；或按句段切分后各段都是已知操作参数
    （_parameter_annotation 全量判定，「（全部持仓，分两批）」随动作去掉，参数段后
    跟独立事实的括注保留）。括注里掺有其他内容时整条仍算研究，证据保留。"""
    pairs = _top_level_parens(inner)
    direct, cursor = "", 0
    for opened, closed in pairs:
        if not _TIME_NOTE_RE.fullmatch(inner[opened + 1:closed].strip()):
            return False
        direct, cursor = direct + inner[cursor:opened], closed + 1
    rest = (direct + inner[cursor:]).strip()
    return bool(_PARAMETER_NOTE_RE.fullmatch(rest)) or _parameter_annotation(rest)


def only_parens(text: str, start: int, stop: int) -> List[tuple[int, int]]:
    """[start, stop) 只由括注（括注之间与前后只剩空白）组成时，这些最外层成对括号（可
    嵌套）的区间；否则为空。"""
    region = text[start:stop]
    offset = start + len(region) - len(region.lstrip())
    pairs = [(a + offset, b + offset) for a, b in _top_level_parens(text[offset:stop])]
    edges = [offset, *(edge for pair in pairs for edge in (pair[0], pair[1] + 1)), stop]
    gaps = [text[a:b].strip() for a, b in zip(edges[::2], edges[1::2])]  # 括注之间与前后
    return pairs if pairs and not any(gaps) else []


_trailing_parens = only_parens


def _remaining(start: int, end: int, removals: List[tuple[int, int]]) -> List[tuple[int, int]]:
    """[start, end) 里未被指令子句覆盖的区间。"""
    kept, cursor = [], start
    for left, right in removals:
        if cursor < left:
            kept.append((cursor, left))
        cursor = max(cursor, right)
    return [*kept, (cursor, end)] if cursor < end else kept


def _bare_notes(part: str) -> str:
    """整段是一个括注时去掉最外层括号（内部嵌套事实原样保留）：
    「（北美订单尚未验收（抽样单据待获取））」→「北美订单尚未验收（抽样单据待获取）」。"""
    pairs = _top_level_parens(part)
    return part[1:-1] if len(pairs) == 1 and pairs[0] == (0, len(part) - 1) else part


def _links(
    text: str, start: int, end: int,
    token_re: "re.Pattern[str]" = _COORDINATOR_TOKEN_RE,
) -> List[tuple[int, int]]:
    """句段内括号外的连接词区间（含其后的空白）：默认并列协调器（指令子句对齐），
    参数分段传槽闭合共用的 _STATEMENT_LINK 词表（含转折「但/但是」）；同一括号感知
    扫描，不另做忽略括号层级的 finditer。"""
    links: List[tuple[int, int]] = []
    depth, index = 0, start
    while index < end:
        char = text[index]
        if char in "（(":
            depth += 1
        elif char in "）)":
            depth = max(depth - 1, 0)
        elif not depth and (matched := token_re.match(text, index, end)):
            links.append((index, matched.end()))
            index = matched.end()
            continue
        index += 1
    return links


def _clean_parentheticals(
    text: str, rules: tuple[re.Pattern[str], ...], only_rules: bool = False
) -> tuple[str, bool]:
    """最外层括注内的交易指令用同一守卫清理（嵌套括注在递归里处理），父句的独立研究保留。

    only_rules 透传给 research_text：括注递归同样只以规则文本为匹配模式。

    括注里只描述该执行参数的从属内容不作为新建议；括注清空时连同括号及其两侧的并列
    连词去掉（两侧都是正文时以逗号相接），不因括注里的指令回退删除整段。
    """
    pieces: List[str] = []
    previous_end, hit = 0, False
    for opened, closed in _top_level_parens(text):
        cleaned, cleaned_hit = research_text(text[opened + 1:closed], rules, only_rules=only_rules)
        if not cleaned_hit:
            continue
        cleaned, before, resume = cleaned.strip().rstrip("。"), text[previous_end:opened], closed + 1
        if not cleaned:
            trailing = _COORDINATOR_TAIL_RE.search(before)
            following = _COORDINATOR_TOKEN_RE.match(text[resume:].lstrip())
            resume += len(text[resume:]) - len(text[resume:].lstrip()) + (following.end() if following else 0)
            left, right = before[:trailing.start()] if trailing else before.rstrip(), text[resume:].lstrip()
            # 左侧没有更多文本或右侧只有句读时不补逗号
            before = left + ("，" if right and left and right[0] not in _SEGMENT_ENDS and left[-1] not in _SEGMENT_ENDS else "")
        pieces += [before, f"{text[opened]}{cleaned}{text[closed]}" if cleaned else ""]
        previous_end, hit = resume, True
    return ("".join(pieces) + text[previous_end:]) if hit else text, hit


def research_text(
    text: str, rules: tuple[re.Pattern[str], ...] = (), *, only_rules: bool = False
) -> tuple[str, bool]:
    """自然语言文本去掉明确执行指令后的原文（旧 playbook、终读研究句与结构化核验共用）。

    先清理括注里的指令（父句保留），再在完整原文上找出全部指令区间（明确执行模式 +
    当前报告的权威规则文本），按括号外句读切段，逐条去掉与指令相交的子句及其相连的
    触发与条件主语（「核验订单后，若股价站稳28元，介入」留「核验订单」）。返回（保留
    文本, 是否出现执行指令）；无指令时即原文。

    only_rules：匹配模式只有当前报告的权威规则文本（括注递归与并列承接同样只用这组
    模式），供事件表日历两列清理当前规则镜像——两列在采纳阶段已按情报守卫（含评级引用
    遮蔽）拒绝独立指令，此处不再跑第二套通用守卫，已采纳的「买入（评级）」逐字保留。
    """
    text, hit = _clean_parentheticals(text, rules, only_rules)
    exec_patterns: tuple[re.Pattern[str], ...] = () if only_rules else _EXEC_DIRECTIVE_PATTERNS
    spans = _directive_spans(text, rules, exec_patterns, only_rules)
    if not spans:
        return text, hit
    pieces: List[str] = []
    previous_end, kept = 0, True
    carry: List[tuple[int, int]] = []
    for start, end in _segment_ranges(text):
        research, head_removed, cuts = _research_in_segment(
            text, start, end, spans, exec_patterns, carry)[:3]
        carry = [r for r in cuts if r[0] >= end]
        link = _COORDINATOR_TOKEN_RE.match(research)
        if not kept and link and link.end() < len(research):
            research = research[link.end():]  # 前一句段已去掉：其后由并列连词引出的研究不留孤立的连词
        if head_removed and pieces:
            pieces[-1] = _SEQUENTIAL_LINK_RE.sub("", pieces[-1]).strip()
        kept = bool(research)
        if kept:
            pieces.append(text[previous_end:start].strip() + research if pieces else research)
        previous_end = end
    return ("".join(pieces) + (text[previous_end:].strip() if kept else "。")) if pieces else "", True


def actor_fact_spans(content: str, historical: bool = False) -> List[tuple[int, int]]:
    """机构主体引文里属于该主体行为的指令命中区间（不是读者指令）。

    content 是紧挨机构主体的引文内容（去掉内层引号的检测视图）。以共享候选命中为判断
    单位：读者指令命中（共享分类 _exec_hit_reader_directive：触发→动作命中、模式自身
    引导词段里的明确祈使头——建议/请/应当/应、显式「投资者」引导）永远是读者指令，并
    终结其后的归属；其余无主体的动作命中只有承接主体谓语链时才是该主体
    的行为——链从引文开头的命中起；之后的命中须主体带历史语境（historical）且经已知
    连接成分续接：同一句段里紧接在并列连词之后，或下一句段以顺承连接词起头。未加引号
    的同一语句没有这层归属，照旧。
    """
    hits = sorted({
        (
            match.start(),
            match.end(),
            _exec_hit_reader_directive(pattern, match),
        )
        for pattern in _EXEC_DIRECTIVE_PATTERNS
        for match in pattern.finditer(content)
        if _exec_directive_hit_is_valid(pattern, match)
    })
    segments = _segment_ranges(content)
    facts: List[tuple[int, int]] = []
    chain: Optional[tuple[int, int]] = None  # 谓语链上最后一个归属命中（所在句段序号, 命中终点）
    for left, right, explicit in hits:
        if explicit:
            chain = None  # 读者指令之后的动作不再归属
            continue
        index = next((i for i, (a, b) in enumerate(segments) if a <= left < b), None)
        if index is None:
            continue
        if chain is None:
            # 链从引文开头的命中起
            linked = index == 0 and not content[:left].strip()
        else:
            clause, _end = chain
            if index == clause:  # 同一句段：主体带历史语境，命中紧接在并列连词之后
                linked = bool(historical and _COORDINATOR_TAIL_RE.search(content[:left]))
            else:  # 下一句段：主体带历史语境，且句段以顺承连接词起头、其后直接是这一动作
                head = _SEQUENCE_HEAD_RE.match(content[segments[index][0]:]) if index == clause + 1 else None
                linked = bool(historical and head and not content[segments[index][0] + head.end():left].strip())
        if linked:
            facts.append((left, right))
            chain = (index, right)
        elif chain is not None:
            chain = None
    return facts


def _directive_spans(
    text: str,
    rules: tuple[re.Pattern[str], ...],
    exec_patterns: tuple[re.Pattern[str], ...],
    only_rules: bool,
    facts: tuple[tuple[int, int], ...] = (),
) -> List[tuple[int, int]]:
    """明确执行模式 + 当前报告权威规则文本的原生命中区间（research_text 与
    directive_intervals 同一真源）。facts 是已判定为机构主体行为的命中区间（本视图
    坐标）：与之相交的无主体动作命中不是指令；读者指令命中（共享分类
    _exec_hit_reader_directive）不受影响。"""
    return sorted({
        match.span() for pattern in (*exec_patterns, *rules) for match in pattern.finditer(text)
        if (only_rules or _exec_directive_hit_is_valid(pattern, match))
        and not (
            facts
            and not _exec_hit_reader_directive(pattern, match)
            and any(start < match.end() and match.start() < end for start, end in facts)
        )
    })


def directive_intervals(
    text: str, rules: tuple[re.Pattern[str], ...] = (), *, only_rules: bool = False,
    facts: tuple[tuple[int, int], ...] = (),
) -> List[tuple[int, int]]:
    """完整原文上的执行指令区间（research_text 同一识别边界的原文坐标版本，排序合并）。

    与 research_text 识别完全同源：括注层对应 _clean_parentheticals（括注内子区间递归
    求出，整条括注内容被覆盖时连同括号及其相连并列连词并入区间，其余括号外壳保留），
    子句层对应明确执行模式 + 当前报告权威规则文本的匹配区间与 _research_in_segment 的
    子句对齐删除区间（含随动作去掉的参数括注）；落在括注内部的匹配由括注层负责，不在
    子句层重复。facts（actor_fact_spans 在本视图坐标下的结果）供需要原文坐标做字节级
    重组的调用方（终读引文）把机构主体引文的归属传到同一命中判定；research_text 的字符
    串装配结果不受影响。
    """
    exec_patterns: tuple[re.Pattern[str], ...] = () if only_rules else _EXEC_DIRECTIVE_PATTERNS
    intervals: List[tuple[int, int]] = []
    parens = _top_level_parens(text)
    cursor = 0
    for opened, closed in parens:
        inner = text[opened + 1:closed]
        sub = directive_intervals(
            inner, rules, only_rules=only_rules,
            facts=tuple(
                (start - opened - 1, end - opened - 1)
                for start, end in facts if opened < start and end <= closed
            ),
        )
        # 整条括注是指令（research_text 清空同一口径：剩下的只有句读/空白不算内容）；
        # 没有识别出子区间的空/空白括注原样保留，守卫不删
        if sub and not any(
            inner[a:b].strip(" \t\r\n" + _SEGMENT_ENDS) for a, b in _remaining(0, len(inner), sub)
        ):
            # 括号与其后并列连词、其前收尾并列连词（及贴着的空白）一并去掉
            trailing = _COORDINATOR_TAIL_RE.search(text[cursor:opened])
            start = cursor + trailing.start() if trailing else cursor + len(text[cursor:opened].rstrip())
            resume = closed + 1
            following = _COORDINATOR_TOKEN_RE.match(text[resume:].lstrip())
            if following:
                resume += len(text[resume:]) - len(text[resume:].lstrip()) + following.end()
            intervals.append((start, resume))
        else:
            intervals.extend((opened + 1 + a, opened + 1 + b) for a, b in sub)
        cursor = closed + 1
    spans = [
        span for span in _directive_spans(text, rules, exec_patterns, only_rules, facts)
        if not any(opened < span[0] and span[1] <= closed for opened, closed in parens)
    ]
    if not spans:
        return _merge_intervals(intervals)
    carry: List[tuple[int, int]] = []
    for start, end in _segment_ranges(text):
        segment_removals = _research_in_segment(text, start, end, spans, exec_patterns, carry)[2]
        intervals.extend(segment_removals)
        carry = [r for r in segment_removals if r[0] >= end]
    return _merge_intervals(intervals)


def _merge_intervals(intervals: List[tuple[int, int]]) -> List[tuple[int, int]]:
    """排序并合并相交或相接的区间。"""
    merged: List[tuple[int, int]] = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def strip_directives(
    text: str, *, slot_guard: bool = False, rules: tuple[re.Pattern[str], ...] = ()
) -> str:
    """去掉执行指令、保留其余原文；无指令时原文保全。

    slot_guard 用于结构化核验动作槽：沿用裸词强守卫（_action_carries_directive），
    保留文本里仍有任一句段带指令即整条拒绝。
    """
    text = str(text or "").strip()
    kept, _ = research_text(text, rules)
    if slot_guard and any(_action_carries_directive(segment) for segment, _ in segment_pieces(kept)):
        return ""
    return kept


def qualified_manager_writeup(
    manager: Dict[str, Any],
    dims: Mapping[str, Any],
    rules: Optional[tuple[re.Pattern[str], ...]] = None,
) -> Dict[str, Any]:
    """Keep evidenced sections; unstructured global claims cannot be separated safely.

    rules 是视图内求过一次的权威规则文本（rule_statements）；未传时在此求出，
    单独调用保持 (manager, dims) 签名可用。
    """
    result = dict(manager)
    rules = rule_statements(dims) if rules is None else rules
    complete = manager_evidence_complete(dims)
    # issue #116：操作条件由渲染层规则作战计划表直接从规则计划事实装配
    # （issue #39 终局语义不变），经理终稿不再携带 decision_matrix 字段；
    # 输入残留（旧调用方/旧测试夹具）一律剔除，不进入输出契约。
    result.pop("decision_matrix", None)
    if not complete:
        for key in ("title_angle", "executive_summary"):
            result[key] = ""
        for key in ("thesis_points", "risk_matrix", "money_paths"):
            result[key] = []
        for key in ("scenario_triggers", "dim_verdicts"):
            result[key] = {}
    # 经理只解释事实；交易动作块整块回退，不维护平行的指令/价格解析器。
    # money_paths 的 playbook（旧稿操作手册）与 verifications（结构化核验）是
    # 跟踪动作出口（issue #115）：净化只在视图入口执行一次（payload 与事件表
    # 同一出处）。旧 playbook 是自然语言研究，只按明确执行模式去掉指令；结构化
    # 核验是动作槽，沿用裸词强守卫并从同一执行指令边界保留独立核验；其余字段
    # 仍整块检测。
    cleaned_money_paths = []
    for item in result.get("money_paths") or []:
        entry = dict(item or {})
        if _prose_carries_directive(" ".join(
            str(v) for key, v in entry.items() if key not in ("verifications", "playbook")
        )):
            continue
        if entry.get("playbook"):
            entry["playbook"] = strip_directives(str(entry["playbook"]), rules=rules)
        entry["verifications"] = [
            {**(verification or {}), "action": action}
            for verification in (entry.get("verifications") or [])
            if (action := strip_directives(
                str((verification or {}).get("action") or ""), slot_guard=True, rules=rules
            ))
        ]
        cleaned_money_paths.append(entry)
    result["money_paths"] = cleaned_money_paths
    for key in ("thesis_points", "risk_matrix"):
        result[key] = [
            item for item in (result.get(key) or [])
            if not _prose_carries_directive(" ".join(str(v) for v in (item or {}).values()))
        ]
    # 合法非估值分支：投资判断与走势两节叙事可逐字引用固定范围句（固定句里的「买卖
    # 评级」不是交易动作），守卫只查去掉该固定句后的其余正文，原文交渲染层精确去重；
    # 其余槽位与已估值分支沿用原裸词守卫。
    scenarios = dims.get("scenarios")
    non_valuation = (
        getattr(scenarios, "status", None) == "ok" and getattr(scenarios, "valuation_basis", None) == "none"
    )
    scope_outlets = ("investment", "worldview") if non_valuation else ()
    result["section_narratives"] = {
        section: (
            "" if _prose_carries_directive_outside_scope(value, section in scope_outlets) else value
        )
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
    "worldview": "走势情景及成立条件",
    "valuation": "估值依据",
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
    "1. 用普通投资者能理解的中文写作，先说具体发现，再解释指标与判断有什么关系。"
    "PE、PB、ROE 等常用术语在影响理解时用一句话解释。\n"
    "2. 只允许使用输入事实中出现的数字，禁止新增或修改任何数字。引用时保留主体、"
    "财期、单位和来源。供应商读数按实际来源归因，无独立原文核验时不得称为公告核验；"
    "缺少记录、来源未查询、查询得到空结果分别按实际状态描述。材料冲突时说明差异和采用依据。\n"
    "3. 标题点明本节发现，证据不足时可用中性标题。不超过 40 字，标题内部不要用冒号。\n"
    "4. 按证据多少自然分段。开头给主要发现和依据，后续段落补充独有的机制、"
    "限制或核验条件；同一观点不换词复述。\n"
    "5. 写清哪些来自已披露事实、哪些来自转述、哪些属于推断。"
    "允许用「如果」说明条件，用「尚不能确认」表达证据边界。\n"
    "6. 把空泛的「值得关注」「有望向好」写成具体事实或可验证的观察。"
    "缺少依据时不强求独特观点或断言市场定价有误。\n"
    "7. 禁用英文内部标签：inferred 写「推断」、unverified 写「未经证实」、data gap 写「数据缺口」。\n"
    "8. 数据缺失就正面说「这一节缺少数据」，禁止编造；更禁止把「检索失败」「搜索源不可用」「数据缺失」"
    "本身当成投资结论。\n"
    "9. 某一节关键数据缺失时，说明缺口如何影响判断，并指出有依据的下一项核验"
    "（例如：年报披露后看分产品收入拆分；机构持仓季报后看基金进出名单），不要只说缺什么。\n"
    "10. 不要泄露内部流水线状态：禁止出现 score_journal、recommendation_journal、GR8/GR9、"
    "先验 0.27、Edge -0.23 等标签或数值；这些是内部状态，不是投资论点。\n"
    "11. 结论段解释研究依据及下一项待验证的事实；操作及仓位条件只引用报告规则计划，"
    "不得自行生成或重复转述交易指令。\n"
    "12. 全部经理字段（含标题、小计、风险、情景和路径）只作事实分析与定性解释，"
    "不写交易动作或风控执行条件（包括买、卖、建仓、止损、止盈、清仓等表述），"
    "无论是否带价格、是否与方案一致，都不重复；统一写「操作条件见规则作战计划」。"
    "可引用现价、估值、量比等事实数字，财务阈值不等于交易条件。\n"
    "13. 只输出 JSON，不要输出任何 JSON 以外的内容。"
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
        parsed, stop = json.JSONDecoder().raw_decode(text, start)
    except ValueError:
        return {}
    # Keep the existing prose wrapper rule. Luna also emitted a complete
    # standalone object followed by exactly one extra closing brace.
    if stop != end + 1 and not (start == 0 and text[stop:].strip() == "}"):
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
    """结论节论点：清理标题和基于证据的正文，过滤空标题或过短的正文。"""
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
    """三条研究路径：name（路径名）/win_rate（胜率估计，可选）/playbook（验证事实，可选）。

    对标卖方"按确定性排序的路径表"；不超过 3 条。verifications 是每条路径的
    研究核验事项（issue #115），是波 B 的结构化事实/动作出口：结构化动作
    独立受资格与逐条交易守卫，不被旧 playbook 长度门槛早退吞掉；旧纯
    playbook 输入（旧缓存/旧测试夹具）的资格与安全语义保留。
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
        verifications = _clean_path_verifications(item.get("verifications"))
        if name and (len(playbook) >= 20 or verifications):
            out.append({
                "name": name,
                "win_rate": win_rate,
                "playbook": playbook,
                "verifications": verifications,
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
            f"不写估值驱动买卖建议；结论表述为{OBSERVATION_CONCLUSION}。" if nonvaluation else ""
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
    from src.llm.attempt import refine_attempt_parse_error
    out: Dict[str, Any] = {
        "title_angle": "",
        "executive_summary": "",
        "section_titles": {},
        "section_narratives": {},
        "thesis_points": [],
        "risk_matrix": [],
        "money_paths": [],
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
        "（如「约50%」）、目标价、预期收益或估值驱动买卖建议；路径不提供胜率；"
        f"结论表述为{OBSERVATION_CONCLUSION}，不视为看多或看空。"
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
            "\n内容概括选有明确来源的发现，并说明一项可核验的观察。"
            "事实须在同一句交代来自供应商读数、公告还是研报转述，未核验的因素写为待核实。"
            "不把新闻线索和管理层计划写成已经证实的增长原因。省去重复的评分、评级、估值和现价，必要数字要保留来源和原始口径。"
            + "\n\n输出 JSON 契约：{\"title_angle\": \"…(≤25字定性短语)\", "
            "\"executive_summary\": \"…(简短说明主要证据及一项后续观察)\", "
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
        if parsed and not any(out.values()):
            refine_attempt_parse_error()
    except Exception as exc:  # noqa: BLE001 - 单波失败只降级
        logger.warning("[DualTrack] 经理终稿波A失败: %s", exc)

    # 波 B：主干四节叙事 + 首屏论点 + 风险矩阵 + 赚钱路径/情景触发/维度定性（操作表由渲染层规则作战计划表装配，模型不产出）
    try:
        parsed = _call_wave(
            llm_adapter,
            base_system
            + "\n\n输出 JSON 契约：{\"section_narratives\": {"
            + ", ".join(f'\"{k}\": \"…(具体发现、独有解释和证据限制，正文至少30字，按需要组织段落)\"' for k in SECTION_FALLBACK_TITLES)
            + "}, \"thesis_points\": ["
            "{\"header\": \"…(≤20字，点明论点)\", \"body\": \"…(用能追溯的证据解释论点，正文至少30字，无独有内容时省略条目)\"}"
            " × ≤3 条], \"risk_matrix\": ["
            "{\"risk\": \"…(≤30字)\", \"impact\": \"…(≤40字影响路径)\", \"trigger\": \"…(≤40字事实验证条件，如 毛利率低于已披露阈值，不写交易条件)\"}"
            " × ≤5 条], \"money_paths\": ["
            "{\"name\": \"…(≤16字路径名，如 财报验证驱动)\", "
            "\"verifications\": [{\"action\": \"…(本路径要核验的事实/事件与核验动作，≤60字，不含交易指令)\", "
            "\"event_ref\": 事件日历编号或0} × ≤3 条]}"
            " × ≤3 条，按确定性降序；不输出胜率与操作条件，路径核验统一走"
            " verifications], \"scenario_triggers\": {"
            "\"optimistic\": \"…(可验证触发条件)\", \"neutral\": \"…\", \"pessimistic\": \"…\"}}"
            "\n\n【事件跟踪回指（必须遵守）】facts.event_calendar_ref 列出本报告事件日历的稳定"
            "编号 ref。money_paths.verifications 把读者要核验的事实归入「未来事件与跟踪」："
            "event_ref 只能取 event_calendar_ref 中已有的 ref 值，确无对应事件写 0；禁止用文字"
            "引用事件或自造编号。同一核验事实若已在对应事件的已有预案中出现（含仅核验动词"
            "不同的同义表述），仍按唯一 action 照常输出，系统会按事件归并；action 不含交易指令。",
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
        if parsed and not any(out[k] for k in (
            "section_narratives", "thesis_points", "risk_matrix", "money_paths", "scenario_triggers",
        )):
            refine_attempt_parse_error()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[DualTrack] 经理终稿波B失败: %s", exc)

    # 波 C：维度节叙事（capital/technical 已完成研究，不再要求经理重写）
    try:
        parsed = _call_wave(
            llm_adapter,
            base_system
            + "\n\n输出 JSON 契约：{\"section_narratives\": {"
            + ", ".join(f'\"{k}\": \"…(具体发现、独有解释和证据限制，正文至少30字，按需要组织段落)\"' for k in MANAGER_DIM_SECTION_KEYS)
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
        if parsed and not any(k in out["section_narratives"] for k in MANAGER_DIM_SECTION_KEYS):
            refine_attempt_parse_error()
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
