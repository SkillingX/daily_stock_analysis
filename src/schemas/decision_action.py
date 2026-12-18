# -*- coding: utf-8 -*-
"""Decision action taxonomy helpers for Issue #1390 P0.

This module is deliberately separate from ``src.agent.protocols``:
``DecisionAction`` is the new eight-state display taxonomy, while
``decision_type`` remains the existing buy/hold/sell statistics contract.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Literal, Optional, TypedDict, get_args

from src.report_language import normalize_report_language

DecisionAction = Literal["buy", "add", "hold", "reduce", "sell", "watch", "avoid", "alert"]


class DecisionActionFields(TypedDict):
    action: Optional[DecisionAction]
    action_label: Optional[str]


_ACTION_VALUES = set(get_args(DecisionAction))
_NON_STOCK_REPORT_TYPES = {"market_review"}

_ACTION_LABELS: Dict[str, Dict[str, str]] = {
    "buy": {"zh": "买入", "en": "Buy"},
    "add": {"zh": "加仓", "en": "Add"},
    "hold": {"zh": "持有", "en": "Hold"},
    "reduce": {"zh": "减仓", "en": "Reduce"},
    "sell": {"zh": "卖出", "en": "Sell"},
    "watch": {"zh": "观望", "en": "Watch"},
    "avoid": {"zh": "回避", "en": "Avoid"},
    "alert": {"zh": "预警", "en": "Alert"},
}

_EXPLICIT_ALIASES: Dict[str, DecisionAction] = {
    "strong buy": "buy",
    "accumulate": "add",
    "trim": "reduce",
    "strong sell": "sell",
    "wait": "watch",
}

_ACTION_PHRASES: Dict[DecisionAction, tuple[str, ...]] = {
    "avoid": (
        "不建议买入",
        "避免买入",
        "do not buy",
        "don't buy",
        "dont buy",
        "回避",
        "规避",
        "avoid",
    ),
    "alert": (
        "风险预警",
        "触发告警",
        "risk alert",
        "警惕",
        "alert",
    ),
    "buy": (
        "强烈买入",
        "strong_buy",
        "strong buy",
        "买入",
        "布局",
        "建仓",
        "buy",
    ),
    "add": (
        "加仓",
        "增持",
        "accumulate",
        "add",
    ),
    "hold": (
        "持有观察",
        "洗盘观察",
        "持有",
        "hold",
    ),
    "watch": (
        "观望",
        "等待",
        "wait",
        "watch",
    ),
    "reduce": (
        "减仓",
        "trim",
        "reduce",
    ),
    "sell": (
        "强烈卖出",
        "strong_sell",
        "strong sell",
        "卖出",
        "清仓",
        "sell",
    ),
}

_NEGATED_ACTION_PHRASES: Dict[DecisionAction, tuple[str, ...]] = {
    "avoid": (
        "暂不买入",
        "不要买入",
        "不宜买入",
        "先不买入",
        "不建议建仓",
        "暂不建仓",
        "不要建仓",
        "不宜建仓",
        "先不建仓",
        "无需建仓",
        "无须建仓",
        "不建议布局",
        "暂不布局",
        "不要布局",
        "不宜布局",
        "先不布局",
        "无需布局",
        "无须布局",
        "无需买入",
        "无须买入",
        "not buy",
        "do not buy",
        "don't buy",
        "dont buy",
        "no buy",
        "no need to buy",
        "need not buy",
        "cannot buy",
        "can't buy",
        "cant buy",
    ),
    "hold": (
        "不建议加仓",
        "无需加仓",
        "不要加仓",
        "不宜加仓",
        "暂不加仓",
        "无须加仓",
        "不建议增持",
        "无需增持",
        "不要增持",
        "不宜增持",
        "暂不增持",
        "无须增持",
        "不建议卖出",
        "无需卖出",
        "不要卖出",
        "不宜卖出",
        "暂不卖出",
        "无须卖出",
        "不建议减仓",
        "无需减仓",
        "不要减仓",
        "不宜减仓",
        "暂不减仓",
        "无须减仓",
        "不建议清仓",
        "无需清仓",
        "不要清仓",
        "不宜清仓",
        "暂不清仓",
        "无须清仓",
        "not add",
        "do not add",
        "don't add",
        "dont add",
        "no add",
        "no need to add",
        "need not add",
        "cannot add",
        "can't add",
        "cant add",
        "not accumulate",
        "do not accumulate",
        "don't accumulate",
        "dont accumulate",
        "no accumulate",
        "no need to accumulate",
        "need not accumulate",
        "cannot accumulate",
        "can't accumulate",
        "cant accumulate",
        "not sell",
        "do not sell",
        "don't sell",
        "dont sell",
        "no sell",
        "no need to sell",
        "need not sell",
        "cannot sell",
        "can't sell",
        "cant sell",
        "not reduce",
        "do not reduce",
        "don't reduce",
        "dont reduce",
        "no reduce",
        "no need to reduce",
        "need not reduce",
        "cannot reduce",
        "can't reduce",
        "cant reduce",
        "not trim",
        "do not trim",
        "don't trim",
        "dont trim",
        "no trim",
        "no need to trim",
        "need not trim",
        "cannot trim",
        "can't trim",
        "cant trim",
    ),
}

_GUARD_ACTIONS: tuple[DecisionAction, ...] = ("avoid", "alert")
# ``_ACTION_PHRASES["avoid"]`` 里明确的中文否定买入短语（区别于泛化 guard
# 短语 回避/规避/avoid）：作为真实否定买入证据参与回测执行覆盖门
# （issue #172 复审）。与上表保持同源，不建平行词表。
_EXPLICIT_CN_BUY_NEGATION_PHRASES: tuple[str, ...] = ("不建议买入", "避免买入")
_ENGLISH_NEGATED_ACTION_TERMS: Dict[DecisionAction, tuple[str, ...]] = {
    "avoid": ("strong buy", "aggressive buy", "buy"),
    "hold": ("strong sell", "add", "accumulate", "sell", "reduce", "trim"),
}
_ENGLISH_AVOIDED_HOLD_ACTION_TERMS = ("adding", "accumulating", "selling", "reducing", "trimming")
_ENGLISH_DEFERRED_ACTION_TERMS = ("buy", "add", "accumulate", "sell", "reduce", "trim")
_FINANCIAL_COMPOUND_SENTINEL = "financialcompound"


def _normalize_key(value: Any) -> str:
    # 英文弯撇号与直撇号在同一动作词表下归一（guardrail 侧已识别 Don’t）。
    return (
        str(value or "")
        .strip()
        .lower()
        .replace("’", "'")
        .replace("_", " ")
        .replace("-", " ")
    )


def _mask_english_financial_compounds(text: str) -> str:
    text = re.sub(
        r"(?<![a-z0-9_])"
        r"(?:not\s+(?:(?:a|an)\s+|to\s+|(?:recommended|advised|suggested)\s+to\s+)?|"
        r"no\s+(?:need\s+to\s+)?|need\s+not\s+|"
        r"cannot\s+|can't\s+|cant\s+|"
        r"do\s+not\s+|don't\s+|dont\s+|"
        r"never\s+|avoid\s+)"
        r"(?:strong\s+|aggressive\s+)?buy(?:ing)?\s+"
        r"(?:on|with|using)\s+(?:margin|leverage)(?![a-z0-9_])",
        _FINANCIAL_COMPOUND_SENTINEL,
        text,
    )
    text = re.sub(
        r"(?<![a-z0-9_])buy\s*back(?![a-z0-9_])",
        _FINANCIAL_COMPOUND_SENTINEL,
        text,
    )
    return re.sub(
        r"(?<![a-z0-9_])sell\s*off(?![a-z0-9_])",
        _FINANCIAL_COMPOUND_SENTINEL,
        text,
    )


def _word_or_substring_match(text: str, phrase: str) -> bool:
    if not text or not phrase:
        return False
    normalized_phrase = _normalize_key(phrase)
    if re.search(r"[a-z]", normalized_phrase):
        return bool(re.search(rf"(?<![a-z0-9_]){re.escape(normalized_phrase)}(?![a-z0-9_])", text))
    return normalized_phrase in text


def _english_negated_action_matches(text: str) -> set[DecisionAction]:
    matches: set[DecisionAction] = set()
    negation_prefix = (
        r"(?:not\s+(?:(?:a|an)\s+|to\s+|(?:recommended|advised|suggested)\s+to\s+)?|"
        r"no\s+(?:need\s+to\s+)?|"
        r"need\s+not\s+|"
        r"never\s+|"
        r"avoid\s+(?:(?:a|an|the)\s+)?|"
        r"cannot\s+|can't\s+|cant\s+|"
        r"do\s+not\s+|don't\s+|dont\s+)"
    )
    for action, terms in _ENGLISH_NEGATED_ACTION_TERMS.items():
        for term in terms:
            if re.search(rf"(?<![a-z0-9_]){negation_prefix}{re.escape(term)}(?![a-z0-9_])", text):
                matches.add(action)
    return matches


def _has_english_avoided_hold_action(text: str) -> bool:
    terms = "|".join(re.escape(term) for term in _ENGLISH_AVOIDED_HOLD_ACTION_TERMS)
    return bool(re.search(rf"(?<![a-z0-9_])avoid\s+(?:{terms})(?![a-z0-9_])", text))


def _has_english_deferred_action(text: str) -> bool:
    terms = "|".join(re.escape(term) for term in _ENGLISH_DEFERRED_ACTION_TERMS)
    if re.search(rf"(?<![a-z0-9_])wait(?:ing)?\s+to\s+(?:{terms})(?![a-z0-9_])", text):
        return True
    return bool(
        re.search(
            rf"(?<![a-z0-9_])waiting\s+(?:for|until)\b.*?(?<![a-z0-9_])(?:{terms})(?![a-z0-9_])",
            text,
        )
    )


def _explicit_action(value: Any) -> Optional[DecisionAction]:
    normalized = _normalize_key(value)
    if not normalized:
        return None
    if normalized in _ACTION_VALUES:
        return normalized  # type: ignore[return-value]
    return _EXPLICIT_ALIASES.get(normalized)


def normalize_decision_action(value: Any) -> Optional[DecisionAction]:
    """Return a unique eight-state action for explicit values or clear text.

    Unknown or ambiguous human-readable advice returns ``None`` rather than
    defaulting to a neutral action.
    """

    explicit = _explicit_action(value)
    if explicit:
        return explicit

    text = _mask_english_financial_compounds(_normalize_key(value))
    if not text:
        return None

    if _has_english_deferred_action(text):
        return None

    negated_matches = _negated_action_evidence(text)
    if len(negated_matches) == 1:
        return next(iter(negated_matches))
    if len(negated_matches) > 1:
        return None

    guard_matches: set[DecisionAction] = set()
    for action in _GUARD_ACTIONS:
        if any(_word_or_substring_match(text, phrase) for phrase in _ACTION_PHRASES[action]):
            guard_matches.add(action)
    if len(guard_matches) == 1:
        return next(iter(guard_matches))
    if len(guard_matches) > 1:
        return None

    matches = _affirmative_action_evidence(text)

    if len(matches) == 1:
        return next(iter(matches))
    return None


def _negated_action_evidence(text: str) -> set[DecisionAction]:
    """文本中的否定动作证据（与 normalize_decision_action 同一词表）。"""
    evidence: set[DecisionAction] = set()
    if _has_english_avoided_hold_action(text):
        evidence.add("hold")
    evidence.update(_english_negated_action_matches(text))
    for action, phrases in _NEGATED_ACTION_PHRASES.items():
        if any(_word_or_substring_match(text, phrase) for phrase in phrases):
            evidence.add(action)
    return evidence


def _affirmative_action_evidence(text: str) -> set[DecisionAction]:
    """文本中的肯定动作证据（guard 动作之外的肯定词表）。"""
    matches: set[DecisionAction] = set()
    for action, phrases in _ACTION_PHRASES.items():
        if action in _GUARD_ACTIONS:
            continue
        if any(_word_or_substring_match(text, phrase) for phrase in phrases):
            matches.add(action)
    return matches


# 否定买入覆盖门让位的「肯定离场」动作：这两类文本的既有 legacy 推断
# 已是更具体的离场语义（down/cash），不用 flat 覆盖。
_AFFIRMATIVE_EXIT_ACTIONS: frozenset[str] = frozenset({"sell", "reduce"})
# 独立肯定子句的豁免集只含敞口动作（buy/add/hold/sell/reduce）：
# watch/wait 子句不豁免覆盖（issue #172 终审）。
_AFFIRMATIVE_EXPOSURE_ACTIONS: frozenset[str] = frozenset(
    {"buy", "add", "hold", "sell", "reduce"}
)
# 子句切分沿用既有句读标点（不做更深句法解析）。
_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?；;，,.]+")


def _clause_is_negated_buy(clause_text: str) -> bool:
    """单个子句是否构成真实的否定买入（共享否定证据 + 显式中文短语）。"""
    if _negated_action_evidence(clause_text) == {"avoid"}:
        return True
    return any(
        _word_or_substring_match(clause_text, phrase)
        for phrase in _EXPLICIT_CN_BUY_NEGATION_PHRASES
    )


def negated_buy_without_affirmative_exit(value: Any) -> bool:
    """真实的否定买入，且无独立于它的敞口动作子句（issue #172 复审）。

    与 :func:`normalize_decision_action` 共用同一否定/肯定词表（不建平行
    正则），按既有句读标点切分子句后逐子句评估：

    - 否定买入证据（英文否定词表含 ``avoid + 可选冠词 + buy 词项``，或
      显式中文否定买入短语「不建议买入/避免买入」——与共享 avoid 词表
      同源；泛化 回避/规避/avoid 裸短语不算）出现在某子句即记为否定；
    - 否定子句内的 buy 词（如「不建议买入」的「买入」）不当作肯定；
    - 同一否定子句内明确肯定卖出/减仓（``Do not buy; sell...``），或任何
      独立敞口动作子句（buy/add/hold/sell/reduce，如 ``Buy at 10.``/
      ``Hold the existing position.``/``先减仓``）→ legacy 语义更具体
      （up/long、not_down/long、down/cash），不覆盖；watch/wait 子句
      （``Wait for confirmation.``）不豁免——统一归一后仍是 non-buy；
    - 全文推迟/条件句（wait to buy 等）不是否定买入。
    """
    text = _mask_english_financial_compounds(_normalize_key(value))
    if not text or _has_english_deferred_action(text):
        return False
    negated_somewhere = False
    for clause in _CLAUSE_SPLIT_RE.split(text):
        clause = clause.strip()
        if not clause:
            continue
        if _clause_is_negated_buy(clause):
            negated_somewhere = True
            if _affirmative_action_evidence(clause) & _AFFIRMATIVE_EXIT_ACTIONS:
                return False
            continue
        if _affirmative_action_evidence(clause) & _AFFIRMATIVE_EXPOSURE_ACTIONS:
            return False
    return negated_somewhere


def localize_action_label(action: Any, language: Optional[str] = "zh") -> Optional[str]:
    """Return a localized display label for a decision action."""

    normalized = _explicit_action(action)
    if not normalized:
        return None
    return _ACTION_LABELS[normalized][normalize_report_language(language)]


def resolve_public_decision_action(
    *,
    operation_advice: Any = None,
    explicit_action: Any = None,
) -> Optional[DecisionAction]:
    """Resolve one public action from advice text and the explicit action.

    Issue #172: the single semantic resolution shared by the visible badge,
    the emitted ``action``/``action_label`` fields, signal extraction and the
    backtest execution override. Agreed values pass through unchanged; on a
    contradiction the stale positive side never wins — an unambiguous negated
    advice keeps its non-buy action over a stale buy/add, and a final
    conservative structured action (e.g. a Compass sell) stays authoritative
    over stale positive prose.
    """

    advice_action = normalize_decision_action(operation_advice)
    explicit = normalize_decision_action(explicit_action)
    if advice_action is None:
        return explicit
    if explicit is None:
        return advice_action
    if advice_action == explicit:
        return advice_action
    if advice_action in ("buy", "add") and explicit in ("buy", "add"):
        # Both sides are bullish: the already-valid explicit action keeps its
        # own strength (buy vs add distinction, e.g. explicit add beside 买入).
        return explicit
    if explicit in ("buy", "add"):
        # Real contradiction: an unambiguous negated/conservative advice beats
        # a stale positive explicit action.
        return advice_action
    return explicit


def build_action_fields(
    *,
    operation_advice: Any = None,
    explicit_action: Any = None,
    report_type: Any = None,
    report_language: Optional[str] = "zh",
) -> DecisionActionFields:
    """Build optional public action fields without mutating legacy contracts."""

    if str(report_type or "").strip().lower() in _NON_STOCK_REPORT_TYPES:
        return {"action": None, "action_label": None}

    action = resolve_public_decision_action(
        operation_advice=operation_advice,
        explicit_action=explicit_action,
    )

    return {
        "action": action,
        "action_label": localize_action_label(action, report_language) if action else None,
    }
