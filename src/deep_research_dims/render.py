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

from src.deep_research_dims.scenarios_dim import VALUATION_CASCADE
from src.deep_research_dims.dim_cache import valid_quote_price
from src.schemas.deep_research_dims import (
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
            cell = str(metric) if metric not in (None, "") else "数据缺失"
            lines.append(f"- {zh}：{cell}")
            continue
        value = metric.get("value")
        label = str(metric.get("label") or "").strip()
        if value in (None, "", "缺失"):
            lines.append(f"- {zh}：数据缺失")
        else:
            suffix = f"（评价：{label}）" if label and label != "数据缺失" else ""
            lines.append(f"- {zh}：{value}%{suffix}" if isinstance(value, (int, float)) else f"- {zh}：{value}{suffix}")
    scissors = block.get("scissors")
    if scissors not in (None, "", "缺失"):
        lines.append(f"- 剪刀差（营收-净利增速差）：{scissors}%")
    return "\n".join(lines)


def _sanitize_reason(reason: Any) -> str:
    """降级原因对投资人可见：只留首行、截断，校验错误收敛为中文短语。

    with_valuation_cascade 形态先按 VALUATION_CASCADE 精确后缀回剥：主因按
    既有规则清理，固定影响说明（情景、结论与信号受限）完整附回，不因统一
    长度限制截掉可信影响注记。
    """
    first = str(reason or "未知原因").split("\n")[0].strip()
    cascade_suffix = f"。{VALUATION_CASCADE}"
    if first.endswith(cascade_suffix):
        lead = _sanitize_reason(first[: -len(cascade_suffix)])
        return f"{lead}。{VALUATION_CASCADE}"
    if "validation error" in first.lower():
        return "数据校验未通过"
    return first[:60] or "未知原因"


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


def _event_plan_follow_note(plan: Any) -> str:
    """事件核验表尾注按规则计划实际状态说明一次（issue #68；issue #115 三态化）。

    有有效点位时指向规则作战计划（结论节规则作战计划表）；仅观察计划时指向
    观察条件；未完成/未选/缺席时按实际状态如实说明，不提供替代交易点位，
    也不暗示不存在的计划。点位判定复用 manager_writeup.plan_has_valid_points
    （状态先行，与结论节规则作战计划表同一谓词）。
    """
    from src.deep_research_dims.manager_writeup import plan_has_valid_points

    if plan_has_valid_points(plan):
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

# 规则计划观察分支（plan_dim.build_plan_dim）产出的固定风控说明常量。
_BUILDER_WATCH_RISK_NOTES = (
    "支撑数据无效时无有效方案锚，不生成买卖指令",
    "无有效止损锚，不生成买卖指令；待形成一致价格关系后重估",
)

# 关系违规观察句的可信形态：完整匹配（尾部锚定）+ 括号内无括号 + 观察锚为
# 纯数字（隐含有限正数）。锚数值抽取后重新拼固定文案，原文整句不透传
# （issue #116 二轮审查：追加在尾部的指令、括号内的脏值不得借形态放行）。
_BUILDER_WATCH_ENTRY_RE = re.compile(
    r"^当前价格结构未形成可执行买入方案（[^()（）]*）；保留观察，触发条件："
    r"回落站稳支撑 (\d+(?:\.\d+)?) 且量比放大$"
)
# 支撑无效观察句：形态只用于选择固定文案，括号内脏值原文不透传。
_SUPPORT_INVALID_ENTRY_PREFIX = "支撑位数据无效（"
_SUPPORT_INVALID_ENTRY_SUFFIX = "，本次不形成可执行买入方案；保留观察，待支撑数据修复后重估"
_SUPPORT_INVALID_ENTRY_NOTE = "支撑位数据无效，本次不形成可执行买入方案；保留观察，待支撑数据修复后重估"
# 关系违规观察句固定模板（锚为从可信形态严格抽取的数值）。
_RELATION_VIOLATION_ENTRY_NOTE = (
    "当前价格结构未形成可执行买入方案；保留观察，触发条件：回落站稳支撑 {anchor} 且量比放大"
)
_DEFAULT_WATCH_NOTE = "未形成可执行点位方案，保留观察。"


def _builder_watch_entry_note(text: str) -> str:
    """规则计划观察分支入场说明的安全重拼（issue #116 审查反例 1 及二轮审查）。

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
    return text in _BUILDER_WATCH_RISK_NOTES


def _rule_plan_table(
    plan: Any,
    data: Any,
    signal: Any,
    conclusion: Any,
    investment_available: bool,
    historical_price_row: bool = False,
) -> List[Dict[str, str]]:
    """结论节规则作战计划表（issue #116）：技术点位与按持仓状态的操作合成一张表。

    可执行动作、点位及触发条件均来自规则计划事实，判定状态先行——复用
    manager_writeup.plan_has_valid_points（与事件表尾注同一谓词，点位关系
    判定含 plan_dim.sniper_relation_violation）：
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
    from src.deep_research_dims.manager_writeup import plan_has_valid_points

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

    if plan_has_valid_points(plan):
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


# 旧 playbook 纯规则提示形态（issue #115 二轮审查）：无核验内容、只写「操作
# 条件只引用/见规则作战计划」类提示——语义已由事件表尾注统一承载，不再输出
# 待定行。精确形态匹配（整句 + 允许尾部标点），不做语义模糊判断。
_RULE_HINT_PLAYBOOK_RE = re.compile(
    r"操作条件(只引用|见|以)?(报告)?(规则)?作战计划[。．.；;！!？?]*"
)

# 已知同义核验动词（issue #115 审查：同事件内仅核验动词不同的动作按词面保守
# 归一）：「核验年报毛利率方向」与「复核年报毛利率方向」指向同一核验事实。
# 归一只取首个动词后的剩余词面精确相等，不做通用语义匹配、不做全局去重；
# 动词表只收领域明确的核验同义词（「对照」等复合句式起首不过宽归入），
# 表外或非动词起首的文本原样保留。
_VERIFY_ACTION_VERBS: tuple[str, ...] = ("核验", "复核", "复查", "查对", "核对")
# playbook 完整条款分隔：仅按中文条款句读（全角句号/分号/逗号）确定性切分；
# 半角标点多为数字内分隔（1,500.5），不切；剩余独有条款以「；」重组，
# 无独有条款时整条原文保全（不做模糊拆分）。
_PLAYBOOK_CLAUSE_SPLIT_RE = re.compile(r"[。．；，]")


def _verify_action_normal_form(text: str) -> str:
    """核验动作的保守归一词面：已知同义核验动词起首时取动词后剩余词面。"""
    stripped = str(text or "").strip()
    for verb in _VERIFY_ACTION_VERBS:
        if stripped.startswith(verb):
            return stripped[len(verb):]
    return stripped


def _pending_row(source_name: str, text: str) -> Dict[str, str]:
    """待定事项行素材：无对应日历事件的核验动作或路径 playbook（统一提示）。"""
    return {
        "event": _md_cell(f"{source_name}（路径跟踪事项）" if source_name else "独立跟踪事项"),
        "date": "待定",
        "outcomes_md": "—",
        "plans_md": _md_cell(text),
    }


def _merge_path_verifications(
    calendar: List[Any], money_paths: Optional[List[Dict[str, Any]]]
) -> tuple[List[List[str]], List[Dict[str, str]]]:
    """赚钱路径核验事项并入事件行或转为独立待定事项（issue #115）。

    回指精确化：event_ref 是波 B 契约注入的日历稳定编号（1 起），编号落在
    日历范围内才并入对应事件行的核验清单。去重按事件各自进行（同文异事件
    各自保留）：同一事件内与已有预案/已并入动作 exact 相同、或仅已知同义
    核验动词不同（词面归一相同）时合并，各自独有证据保留。待定事项单独
    精确去重。编号缺失/越界/日历为空时保留独立待定事项（不猜测文字对应、
    不新增模型请求）。

    playbook 与本路径已呈现核验内容按完整条款比对（中文句读确定性切分）：
    无条款可归并时整条原文保全为待定（旧形态不丢失）；部分条款与已呈现动作
    归一相同时只保留剩余独有条款（已关联动作不再在待定整句重复）；全部条款
    已覆盖则不再输出。纯规则提示（无核验内容）语义已由事件表尾注统一承载，
    归并到尾注不重复输出。
    """
    merged: List[List[str]] = [[] for _ in calendar]
    existing: List[List[str]] = [
        [str(p) for p in (getattr(ev, "plans", None) or [])] for ev in calendar
    ]
    pending: List[Dict[str, str]] = []
    pending_seen: set = set()
    for path in money_paths or []:
        path_name = str((path or {}).get("name") or "").strip()
        presented: set = set()
        for item in (path or {}).get("verifications") or []:
            action = str((item or {}).get("action") or "").strip()
            if not action:
                continue
            presented.add(action)
            ref = (item or {}).get("event_ref")
            if isinstance(ref, int) and not isinstance(ref, bool) and 1 <= ref <= len(calendar):
                index = ref - 1
                normal = _verify_action_normal_form(action)
                # 同事件内与已有预案 exact 相同、或仅已知同义核验动词不同
                # （词面归一相同）时合并；各自独有证据保留。
                if not any(
                    normal == _verify_action_normal_form(plan)
                    for plan in existing[index]
                ):
                    existing[index].append(action)
                    merged[index].append(action)
            elif action not in pending_seen:
                pending_seen.add(action)
                pending.append(_pending_row(path_name, action))
        playbook = str((path or {}).get("playbook") or "").strip()
        if (
            not playbook
            or playbook in presented
            or playbook in pending_seen
            or _RULE_HINT_PLAYBOOK_RE.fullmatch(playbook)
        ):
            continue
        presented_normal = {_verify_action_normal_form(text) for text in presented}
        clauses = [c for c in _PLAYBOOK_CLAUSE_SPLIT_RE.split(playbook) if c.strip()]
        kept = [
            clause.strip()
            for clause in clauses
            if _verify_action_normal_form(clause) not in presented_normal
        ]
        if len(kept) == len(clauses):
            # 无条款与已呈现动作归并：整条原文保全（旧形态与独有核验不丢失）。
            pending_seen.add(playbook)
            pending.append(_pending_row(path_name, playbook))
        elif kept:
            # 部分条款已关联事件：只保留剩余独有条款（已关联动作不重复）。
            unique_text = "；".join(kept) + "。"
            if unique_text not in pending_seen:
                pending_seen.add(unique_text)
                pending.append(_pending_row(path_name, unique_text))
    return merged, pending


def _event_plans_view(
    intel: Any, money_paths: Optional[List[Dict[str, Any]]] = None
) -> tuple[List[Dict[str, Any]], bool]:
    """事件日历视图（issue #40；issue #68 语义收敛；issue #115 并入路径核验）：
    日期/事件/可能结果/研究核验跟踪四列表格素材与「存在独立跟踪事项」事实。

    date 经清洗；结果与核验动作是独立清单，数量不等时不逐项配对，
    各自按原顺序编号（模板见 event_plans.j2）；独立交易指令已在采用边界
    （_parse_intel）拒绝并写入 truncation_notes，此层只排版。路径核验事项
    按稳定编号并入对应事件行，无法确认对应的保留为「待定」独立事项行。
    存在判定用合并事实（bool(pending)），不用中文显示字符串反查表格。
    """
    calendar = getattr(intel, "event_calendar", []) or []
    merged, pending = _merge_path_verifications(calendar, money_paths)
    out = []
    for index, ev in enumerate(calendar):
        outcomes = [str(o) for o in (getattr(ev, "outcomes", None) or [])]
        plans = [str(p) for p in (getattr(ev, "plans", None) or [])] + merged[index]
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


def _degraded_note(dim: Any) -> str:
    status = getattr(dim, "status", "ok")
    if status == "degraded":
        return f"本节研究尚未完整完成：{_sanitize_reason(getattr(dim, 'degraded_reason', None))}。结论请结合本节资料及限制阅读。"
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
    b_anchor_f: float = b_anchor
    r_anchor_f: float = r_anchor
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
    for label, key, quality_field in _VALUATION_SNAPSHOT_CELLS:
        value = detail.get(key)
        if value in (None, "", "缺失"):
            if not quality_field:
                cells.append(f"{label}：数据缺失")
            continue
        if _quality_adopts_same_value(fundamental, quality_field, value):
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            cell = f"{value / 100000000:,.2f} 亿元" if key == "market_cap" else f"{value:.2f} 倍"
        else:
            cell = str(value)
        cells.append(f"{label}：{cell}")
    pe_value = detail.get("pe_ttm")
    loss_note = (
        isinstance(pe_value, (int, float))
        and not isinstance(pe_value, bool)
        and pe_value < 0
    )
    if not cells and not loss_note:
        return ""
    lines = [
        "估值快照（PE/PB 期间与核验状态以上方财务核验表为准；市值为估算市场值，未提供报告期）：",
        f"- {' ｜ '.join(cells)}" if cells else "",
    ]
    if loss_note:
        lines.append("- PE：亏损不适用（TTM 净利润为负，市盈率倍数无意义）")
    lines = [line for line in lines if line]
    assessment = str(detail.get("assessment") or "").strip()
    if assessment:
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


# 情景非估值回退叙事的固定风险段标签；与 scenarios_dim 的回退拼接同一常量形态。
_SCENARIO_RISK_SEGMENT = "主要风险/反证："


def _merge_intel_alert_repeats(narrative: str, intel: Any, scenarios: Any) -> str:
    """走势回退叙事与消息面同源风险原文的展示层合并（issue #115 审查追加）。

    完整非估值场景把研究员风险清单原文拼进情景回退叙事，消息面又打印原文。
    用 ScenariosDim 已有的 risks 原始条目重建已知回退的完整风险段，仅对完整
    已知形态做替换（不按「；」拆原始条目，条目内分号安全）；与消息面风险
    警报精确相同的条目去除，独有叙述、观察催化与风险节引导保留。未匹配
    完整回退形态的叙述原样保留；ScenariosDim 载荷与 API 含义不变。
    """
    alerts = {
        str(alert).strip().rstrip("。.")
        for alert in (
            getattr(getattr(intel, "intelligence", None), "risk_alerts", None) or []
        )
    }
    top_risks = [
        str(risk).strip()
        for risk in (getattr(getattr(scenarios, "scenarios", None), "risks", None) or [])[:3]
        if str(risk).strip()
    ]
    if not alerts or not top_risks:
        return narrative
    segment = f"{_SCENARIO_RISK_SEGMENT}{'；'.join(top_risks)}。"
    if not narrative.endswith(segment):
        return narrative
    kept = [risk for risk in top_risks if risk.rstrip("。.") not in alerts]
    head = narrative[: -len(segment)].rstrip()
    if not kept:
        return head
    return head + " " + _SCENARIO_RISK_SEGMENT + "；".join(kept) + "。"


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
        manager_evidence_complete, plan_has_valid_points,
        qualified_manager_writeup, section_title,
    )
    manager = qualified_manager_writeup(manager or {}, dims)
    investment_available = manager_evidence_complete(dims)

    dim_sections = [
        {"id": dim_id, "label": DIM_LABELS[dim_id], "env": dims[dim_id]}
        for dim_id in VIEW_DIM_ORDER
        if dim_id in dims
    ]

    # issue #114 复审：首屏句子优先的局部 exact 去重——整块相等才跳过，
    # 独有文本保留；按渲染顺序检查正文叙事、概括、论点，不做模糊相似度。
    header_sentence = (
        str(getattr(signal, "one_sentence", "") or "").strip() if investment_available else ""
    )
    seen_passages: List[str] = [header_sentence] if header_sentence else []
    investment_narrative = ""
    if investment_available:
        candidate = str(
            (manager.get("section_narratives") or {}).get("investment")
            or getattr(signal, "narrative", "")
            or ""
        ).strip()
        # 正文以完整首句开头且首句构成完整句（自带句读结尾，或其后紧跟句读）
        # 时，确定性剥离完整重复句，保留独有后句；无句界前缀（「需求改善」vs
        # 「需求改善有限」）不剥离，不做模糊相似度。
        if (
            candidate
            and header_sentence
            and candidate.startswith(header_sentence)
            and (
                header_sentence[-1:] in "。；;！？!?…"
                or len(candidate) == len(header_sentence)
                or candidate[len(header_sentence)] in "。；;，,！？!？"
            )
        ):
            candidate = candidate[len(header_sentence):].strip().lstrip("。；;，, ")
        if candidate and candidate not in seen_passages:
            investment_narrative = candidate
            seen_passages.append(candidate)
    executive_summary = str(manager.get("executive_summary") or "").strip()
    if executive_summary and executive_summary in seen_passages:
        executive_summary = ""
    elif executive_summary:
        seen_passages.append(executive_summary)
    kept_points: List[Dict[str, str]] = []
    seen_headers: set = set()
    for point in manager.get("thesis_points") or []:
        header = str((point or {}).get("header") or "").strip()
        body = str((point or {}).get("body") or "").strip()
        # issue #114 复审：标题与正文均无独有信息（正文重复或本就没有正文）
        # 才整条去重；同名异正文的独有审计附注、同正文异标题的独有标题保留。
        if header and header in seen_headers and (not body or body in seen_passages):
            continue
        if header:
            seen_headers.add(header)
        if body and body in seen_passages:
            # body 与已见段落重复：只去掉重复的那部分，独有标题/限制保留。
            kept_points.append({**point, "body": ""})
            continue
        kept_points.append(point)
        if body:
            seen_passages.append(body)

    # issue #115：路径核验事项并入事件行/独立待定行，存在判定用合并事实。
    event_rows, has_pending_verifications = _event_plans_view(
        intel, manager.get("money_paths") or []
    )

    # issue #115 审查反例：走势回退叙事与降级注记重复同一主因时只保留注记
    # 一处。主因比较按现有 VALUATION_CASCADE 的精确后缀回剥得到完整主因文本
    # （合法原因可含多个句号，不按句号截断）；独立叙事照常渲染。
    scenarios_narrative = str(getattr(scenarios, "narrative", "") or "").strip()
    scenarios_reason = str(getattr(scenarios, "degraded_reason", None) or "").strip()
    cascade_suffix = f"。{VALUATION_CASCADE}"
    scenarios_lead = (
        scenarios_reason[: -len(cascade_suffix)].strip()
        if scenarios_reason.endswith(cascade_suffix)
        else scenarios_reason
    )
    if scenarios_narrative and scenarios_narrative in (scenarios_reason, scenarios_lead):
        scenarios_narrative = ""
    # issue #115 审查追加：情景回退叙事与消息面同源的风险原文只在消息面保留
    # 一份，独有叙述/催化保留（展示层合并，不改 ScenariosDim 载荷）。
    scenarios_narrative = _merge_intel_alert_repeats(scenarios_narrative, intel, scenarios)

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
    signal_degraded_reason = (
        _sanitize_reason(getattr(signal, "degraded_reason", None))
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
        "research_summary": " ｜ ".join(f"{label}{sum(getattr(dim, 'status', None) == state for dim in dims.values())}项" for state, label in [("ok", "正常"), ("degraded", "未完整完成"), ("skipped", "主动未选")]),
        "retained_facts": {key: [entry.model_dump() for entry in value.retained_facts] for key, value in dims.items() if value.status == "degraded" and value.retained_facts},
        "retained_evidence": {key: [entry.model_dump() for entry in value.retained_evidence] for key, value in dims.items() if getattr(value, "retained_evidence", None)},
        "stock_name": stock_name,
        "stock_code": stock_code,
        "as_of": as_of,
        "report_id": report_id,
        # 首屏结论限制按实际状态生成（issue #114 审查追加）：仅主动未选信号时
        # 不误报「依据不完整」；信号自身降级时复用可安全展示的真实降级原因。
        # API 终读总结（final_conclusion 传入值）不变。
        "final_conclusion": (
            final_conclusion if investment_available
            else (
                SIGNAL_NOT_SELECTED_NOTE
                if getattr(signal, "status", None) == "skipped"
                else (
                    f"信号未完整完成（{signal_degraded_reason}）；综合评级依据不完整，"
                    "操作建议不可用；有效的独立研究见各维度。"
                    if signal_degraded_reason
                    else INCOMPLETE_EVIDENCE_NOTE
                )
            )
        ),
        "signal_degraded_reason": signal_degraded_reason,
        "investment_available": investment_available,
        "valuation_label": "机构目标价综合值" if scenarios.valuation_basis == "analyst_consensus" else "期望价值 EV",
        "valuation_price": scenarios.target_price if scenarios.target_price is not None else scenarios.expected_value,
        "report_type": "首次覆盖" if not getattr(history, "rows", None) else "跟踪更新",
        "manager": manager,
        "title_angle": str(manager.get("title_angle") or ""),
        "executive_summary": executive_summary,
        "thesis_points": kept_points,
        "investment_narrative": investment_narrative,
        "risk_matrix": manager.get("risk_matrix") or [],
        "money_paths": manager.get("money_paths") or [],
        "scenarios_narrative": scenarios_narrative,
        "plan_rule_table": _rule_plan_table(
            plan, data, signal, conclusion, investment_available,
            historical_price_row=missing_current_price,
        ),
        "plan_rule_has_points": plan_has_valid_points(plan),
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
        "current_price_unavailable": missing_current_price,
        "ev_sensitivity": _ev_sensitivity(scenarios),
        "valuation_snapshot_md": _valuation_snapshot(fundamental),
        "scenarios_pe_line": _scenarios_pe_line(scenarios, fundamental),
        "six_dim_warnings": "；".join(warning_bits),
        "event_plans": event_rows,
        "has_pending_verifications": has_pending_verifications,
        "event_plan_follow_note": _event_plan_follow_note(plan),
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
            or stripped.startswith("<!-- dim:")
            or "<a name=" in line  # 锚点名是机器契约（dim id），不做中文化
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
