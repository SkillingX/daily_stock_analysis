# -*- coding: utf-8 -*-
"""
Score Reanchor (P1 fix 2026-07-17).

LLMs score inconsistently even with the same prompt: across 5 runs of the
same 11-stock batch we saw ±15 to ±55 drift. Temperature scaling doesn't
help thinking models (the thinking chain is sampled separately). Telling
the LLM "you MUST follow these weights" in the prompt doesn't work
either — observed in batches 3-5 where the LLM ignored the table.

The fix: do not let the LLM score. After parsing, re-compute the score
deterministically from the factors the LLM *did* report (ma_alignment,
bias_ma5, volume_status, risk_alerts count, pe_ratio,
market_high_risk). The original LLM score is preserved in
``_reanchor_log.original_score`` for audit, and the recomputed value
replaces ``sentiment_score``.

Output of ``reanchor_score`` is a 0-100 integer with a guaranteed
explanation string in ``_reanchor_log.factors``.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from icontract import ensure

logger = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# 因子提取（与 P0 共享同一套逻辑，但接口更直接）
# ----------------------------------------------------------------------


def _coerce_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("true", "yes", "多头", "bullish", "看多", "↑"):
            return True
        if v in ("false", "no", "空头", "bearish", "看空", "↓", "缠绕"):
            return False
    return None


def _coerce_float(value: Any) -> Optional[float]:
    if value is None or value == "" or value == "N/A":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_bullish_volume(volume_status: Any) -> Optional[bool]:
    """Map volume_status text to a bullish/bearish/null signal.

    Note: "缩量" in a downtrend is generally bullish (less selling pressure).
    In an uptrend, "缩量" is bearish (no conviction). Without a trend
    context, treat 缩量 as neutral (None).
    """
    if not isinstance(volume_status, str):
        return None
    v = volume_status.strip()
    if v in ("放量", "放量杀跌", "放量上涨"):
        # Treat as bearish (volume confirms move; we can't tell direction)
        return False
    if v in ("平量",):
        return None
    if v in ("缩量",):
        return None
    return None


def _classify_volume(
    volume_status: Any, is_bullish_trend: Optional[bool]
) -> Optional[bool]:
    """Refined volume classification: bullish = volume supports trend."""
    raw = _is_bullish_volume(volume_status)
    if raw is None:
        # 缩量/平量: in downtrend, no conviction = mildly bearish
        if isinstance(volume_status, str) and volume_status in ("缩量", "平量"):
            if is_bullish_trend is False:
                return False  # 空头 + 缩量 = 弱势但稳
            elif is_bullish_trend is True:
                return False  # 多头 + 缩量 = 上涨乏力
        return None
    return raw


_AFFIRMATIVE_BEARISH_TOKENS = (
    "空头排列",
    "空头",
    "看空",
    "bearish alignment",
    "bearish",
)
# 规范中性/无方向标注（缠论缠绕、横盘等）：与标量 true 同样构成矛盾，
# 不解析为确认多头。词集保持小而聚焦。
_EXPLICIT_NEUTRAL_TOKENS = (
    "缠绕",
    "横盘",
    "中性",
    "sideways",
    "neutral",
)


_STRUCTURE_SPLIT_RE = re.compile(r"[:：（(]")
_MA_ANNOTATION_RE = re.compile(r"^ma\s*\d", re.IGNORECASE)


def _canonical_alignment_parts(ma_alignment: Any) -> Tuple[str, str]:
    """(规范标注词, 结构分隔符后的剩余标注)。

    按结构分隔符（中英冒号/括号）切一刀取首段并归一小写；逗号引导的描述性
    正文不是结构分隔符，整体不构成显式标注（``非空头排列``、
    ``空头排列尚未确认``、``bearish alignment not confirmed``、
    ``尚未形成空头排列，等待确认`` 均不匹配词表）。
    """
    if not isinstance(ma_alignment, str):
        return "", ""
    parts = _STRUCTURE_SPLIT_RE.split(ma_alignment.strip(), maxsplit=1)
    label = parts[0].strip().lower()
    remainder = parts[1].strip() if len(parts) == 2 else ""
    return label, remainder


def _canonical_alignment_label(ma_alignment: Any) -> str:
    return _canonical_alignment_parts(ma_alignment)[0]


def _affirms_bearish_with_annotation(ma_alignment: Any) -> bool:
    """偏空确认证据：裸规范词，或结构分隔符后跟显式 MA 技术标注。

    真实捕获形态 ``空头排列：MA5(120.04)<…`` 算确认；括号限定语
    （``空头排列（尚未确认）``、``bearish alignment (not yet confirmed)``）
    与其他散文后续缺少肯定性技术证据，保持中性。
    """
    label, remainder = _canonical_alignment_parts(ma_alignment)
    if label not in _AFFIRMATIVE_BEARISH_TOKENS:
        return False
    return not remainder or bool(_MA_ANNOTATION_RE.match(remainder))


@ensure(
    lambda result: result in (True, False, None),
    "MA 信号是三值结果：确认多头 / 确认空头 / 中性",
)
@ensure(
    lambda is_bullish, ma_alignment, result: (
        (result is False)
        == (is_bullish is False and _affirms_bearish_with_annotation(ma_alignment))
    ),
    "确认空头当且仅当标量 false 且偏空标注带肯定性 MA 证据（或裸规范词）",
)
@ensure(
    lambda is_bullish, ma_alignment, result: (
        (result is True)
        == (
            is_bullish is True
            and _canonical_alignment_label(ma_alignment)
            not in _AFFIRMATIVE_BEARISH_TOKENS
            and _canonical_alignment_label(ma_alignment)
            not in _EXPLICIT_NEUTRAL_TOKENS
        )
    ),
    "确认多头当且仅当标量 true 且规范标注词无偏空/中性矛盾",
)
def resolve_ma_alignment_signal(
    is_bullish: Optional[bool], ma_alignment: Any
) -> Optional[bool]:
    """MA 信号资格判定（Layer 2 跨字段契约，PR #189）。

    标量 ``is_bullish`` 与文本 ``ma_alignment`` 是两个独立上报的因子，两者
    一致才构成确认信号，供 ``reanchor_score`` 施加 ±30 权重：

    - ``true`` 且规范标注词无偏空/中性矛盾 → ``True``（确认多头，+30）；
    - ``false`` 且偏空标注带肯定性 MA 证据（或裸规范词）→ ``False``
      （确认空头，-30）；
    - 无偏空佐证的 ``false``（另一生产方对任何"非多头"都写 false，含
      括号限定语 ``空头排列（尚未确认）``）、与明确偏空或显式中性
      （缠绕/横盘/sideways）矛盾的 ``true``、以及未知输入 → ``None``
      （中性，不导入推断出的金融事实）。
    """
    label = _canonical_alignment_label(ma_alignment)
    if is_bullish is True:
        if label in _AFFIRMATIVE_BEARISH_TOKENS or label in _EXPLICIT_NEUTRAL_TOKENS:
            return None
        return True
    if is_bullish is False:
        if _affirms_bearish_with_annotation(ma_alignment):
            return False
        return None
    return None


# ----------------------------------------------------------------------
# 评分
# ----------------------------------------------------------------------

SCORE_BASE = 50
SCORE_RANGE = (0, 100)


def _clamp(score: int) -> int:
    lo, hi = SCORE_RANGE
    return max(lo, min(hi, score))


def extract_reanchor_inputs(
    raw: Any,
) -> Dict[str, Any]:
    """Pull the factors the LLM *did* report from the parsed JSON."""
    if not isinstance(raw, dict):
        raw = {}

    def _nested_dict(parent: Any, key: str) -> Dict[str, Any]:
        v = parent.get(key)
        return v if isinstance(v, dict) else {}

    dash: Dict[str, Any] = _nested_dict(raw, "dashboard")
    dp: Dict[str, Any] = _nested_dict(dash, "data_perspective")
    intel: Dict[str, Any] = _nested_dict(dash, "intelligence")

    trend_status: Dict[str, Any] = _nested_dict(dp, "trend_status")
    # P1-fix (PR #189): trend_status 是对象、is_bullish 是标量布尔（prompt
    # schema 与真实模型 JSON 均如此）。旧读取把标量值当 dict 取，丢弃了
    # 权重最大的 MA 项。标量与 ma_alignment 文本的跨字段资格判定见
    # resolve_ma_alignment_signal（Layer 2 契约）。
    is_bullish = resolve_ma_alignment_signal(
        _coerce_bool(trend_status.get("is_bullish")),
        trend_status.get("ma_alignment"),
    )
    bias_ma5 = _coerce_float(_nested_dict(dp, "price_position").get("bias_ma5"))
    volume_status = _nested_dict(dp, "volume_analysis").get("volume_status")
    risk_alerts = intel.get("risk_alerts")
    risk_count = len(risk_alerts) if isinstance(risk_alerts, list) else 0

    ctx_snapshot: Dict[str, Any] = _nested_dict(raw, "context_snapshot")
    pe_ratio: Optional[float] = _coerce_float(raw.get("pe_ratio"))
    if pe_ratio is None:
        pe_ratio = _coerce_float(ctx_snapshot.get("pe_ratio"))

    market_high_risk = False
    risk_tags = ctx_snapshot.get("risk_tags") or []
    if isinstance(risk_tags, list):
        market_high_risk = any(
            isinstance(t, str) and t.lower() in ("high_risk", "market_cooling")
            for t in risk_tags
        )

    return {
        "is_bullish": is_bullish,
        "bias_ma5": bias_ma5,
        "bias_ma5_safe": (bias_ma5 is not None and abs(bias_ma5) < 5.0),
        "volume_status": volume_status,
        "volume_supports_trend": _classify_volume(volume_status, is_bullish),
        "risk_alert_count": risk_count,
        "pe_ratio": pe_ratio,
        "market_high_risk": market_high_risk,
    }


def reanchor_score(
    raw: Dict[str, Any],
    inputs: Optional[Dict[str, Any]] = None,
) -> Tuple[int, Dict[str, Any], Dict[str, Any]]:
    """Re-compute sentiment_score from observed factors.

    Returns:
        (new_score, factors_dict, log_dict).
        - new_score: clamped integer in [0, 100]
        - factors_dict: the inputs used
        - log_dict: {"original_score", "recomputed_score", "delta", "adjustments": [...]}
    """
    factors = inputs if inputs is not None else extract_reanchor_inputs(raw)
    adjustments: List[Dict[str, Any]] = []

    score = SCORE_BASE

    # 均线排列
    if factors.get("is_bullish") is True:
        score += 30
        adjustments.append({"factor": "ma_alignment", "value": True, "delta": 30})
    elif factors.get("is_bullish") is False:
        score -= 30
        adjustments.append({"factor": "ma_alignment", "value": False, "delta": -30})

    # 乖离率
    if factors.get("bias_ma5_safe") is True:
        score += 20
        adjustments.append(
            {"factor": "bias_ma5", "value": factors.get("bias_ma5"), "delta": 20}
        )
    elif factors.get("bias_ma5") is not None:
        score -= 20
        adjustments.append(
            {"factor": "bias_ma5", "value": factors.get("bias_ma5"), "delta": -20}
        )

    # 量能
    vol_supports = factors.get("volume_supports_trend")
    if vol_supports is False:
        score -= 20
        adjustments.append(
            {"factor": "volume", "value": factors.get("volume_status"), "delta": -20}
        )
    elif vol_supports is True:
        score += 20
        adjustments.append(
            {"factor": "volume", "value": factors.get("volume_status"), "delta": 20}
        )
    # None: 不动

    # 利空事件
    if factors.get("risk_alert_count", 0) > 0:
        score -= 10
        adjustments.append(
            {
                "factor": "risk_alerts",
                "value": factors["risk_alert_count"],
                "delta": -10,
            }
        )

    # PE
    pe = factors.get("pe_ratio")
    if pe is not None and pe > 0:
        if pe < 50:
            score += 10
            adjustments.append({"factor": "pe", "value": pe, "delta": 10})
        elif pe >= 50:
            score -= 10
            adjustments.append({"factor": "pe", "value": pe, "delta": -10})

    # 大盘高风险
    if factors.get("market_high_risk"):
        score -= 5
        adjustments.append({"factor": "market_risk", "value": "high", "delta": -5})

    new_score = _clamp(score)
    original_score: Optional[int] = None
    if isinstance(raw, dict):
        try:
            raw_score = raw.get("sentiment_score")
            if raw_score is not None and not isinstance(raw_score, bool):
                original_score = int(raw_score)
        except (TypeError, ValueError):
            original_score = None

    log = {
        "original_score": original_score,
        "recomputed_score": new_score,
        "delta": (new_score - original_score) if original_score is not None else None,
        "adjustments": adjustments,
    }
    return new_score, factors, log


# ----------------------------------------------------------------------
# PR #189：旧 prompt 形状的算式摘要与最终权威分数的一致性投影
# ----------------------------------------------------------------------

# 旧 prompt（评分锚定 C 修复）要求模型在 analysis_summary 里发布算式，例如
# "score = 50 - 30(空头排列) + … = 30 → 区间钳至35。"（英文变体
# "Score = … → clamped to 35."；钳制前总和可为负；也存在无箭头的确定算式
# "score = 50 + 30(多头) … = 130"）。该算式描述的是模型自己的初始分，与
# 系统再锚定后的权威分数矛盾。投影只匹配这种窄算式语法：行首
# "score = 50"、至少一个 ±数字(标签) 项、以 "= <数字>" 收尾（带箭头形状
# 还要求显式钳制动词 + 数字并止于句读），其后正文原样保留。
_EQUATION_HEAD = (
    r"^[Ss]core\s*=\s*50\b"
    r"(?:\s*[+\-]\s*\d+(?:\.\d+)?(?:\s*\([^()]*\))?)+"
    r"\s*=\s*-?\d+(?:\.\d+)?"
)
_SUPERSEDED_EQUATION_RES = (
    # 带箭头钳制段：段内不越过句读，钳制动词后必须是（可选"至/到/to"连接词
    # 的）数字并紧接句读或摘要结尾——钳制动词与正文之间不允许任意文本。
    re.compile(
        _EQUATION_HEAD
        + r"\s*→\s*[^。.\n，,；;]*?(?:钳|clamped)\s*(?:至|到|to)?\s*-?\d+"
        + r"(?:[。.，,；;]|$)"
    ),
    # 无箭头的确定算式。
    re.compile(_EQUATION_HEAD + r"(?:[。.，,；;]|$)"),
)


def reanchor_log_from_raw_result(raw_result: Any) -> Optional[Dict[str, Any]]:
    """Read the reanchor audit log from a persisted raw_result dict (or None)."""
    if not isinstance(raw_result, dict):
        return None
    dashboard = raw_result.get("dashboard")
    if not isinstance(dashboard, dict):
        return None
    log = dashboard.get("_reanchor_log")
    return log if isinstance(log, dict) else None


def _reanchor_audit_valid(reanchor_log: Any) -> bool:
    """True when a parsable reanchor audit identifies the legacy prompt shape.

    不要求 ``original_score != recomputed_score``：后续市场 guardrail 可能
    再次修改最终公布分，凡携带有效再锚定审计的报告，其公共摘要都应是
    纯定性正文。``original_score`` 允许显式 ``None``（模型省略可选的
    ``sentiment_score`` 时 ``reanchor_score`` 的既有输出），但键必须存在、
    ``recomputed_score`` 必须是整数且带 adjustments 列表；缺键/缺列表的
    无审计历史 dict 保留原文。
    """
    if not isinstance(reanchor_log, dict):
        return False
    if "original_score" not in reanchor_log or "recomputed_score" not in reanchor_log:
        return False
    original = reanchor_log.get("original_score")
    if original is not None and (
        not isinstance(original, int) or isinstance(original, bool)
    ):
        return False
    recomputed = reanchor_log.get("recomputed_score")
    if not isinstance(recomputed, int) or isinstance(recomputed, bool):
        return False
    return isinstance(reanchor_log.get("adjustments"), list)


def project_reanchored_summary(
    analysis_summary: Any,
    reanchor_log: Any,
) -> Any:
    """Project a legacy arithmetic summary onto the final authoritative score.

    PR #189: 当 ``_reanchor_log`` 是有效再锚定审计时，把旧 prompt 形状的行首
    算式从用户可见摘要中移除，保留其后的定性正文。窄键：无审计日志的历史行
    （分数从未被再锚定）与形状不符的摘要一律原样返回，不做泛化自然语言
    清洗，不改动存档行。仅算式独占摘要时结果为空串。
    """
    if not isinstance(analysis_summary, str) or not analysis_summary:
        return analysis_summary
    if not _reanchor_audit_valid(reanchor_log):
        return analysis_summary
    projected = analysis_summary
    for equation_re in _SUPERSEDED_EQUATION_RES:
        projected = equation_re.sub("", projected, count=1)
        if projected != analysis_summary:
            break
    return projected.lstrip() if projected != analysis_summary else projected


_LEGACY_SUMMARY_HEAD_RE = re.compile(r"^[Ss]core\s*=\s*50\b")


def legacy_score_summary_candidate(text: Any) -> bool:
    """文本是否以旧 prompt 算式 head 开头（窄候选谓词，不做完整解析）。

    供派生副本（决策信号 reason 等）在读取面圈定需要审计查证的候选；
    现代正常文本不匹配 → 调用方零额外查询。
    """
    return isinstance(text, str) and bool(_LEGACY_SUMMARY_HEAD_RE.match(text))


def summary_excerpt(summary: Any) -> str:
    """``分析摘要`` 衍生摘录的共享截断格式（与 ``_generate_rationale`` 同源）。"""
    if not isinstance(summary, str) or not summary:
        return ""
    return f"{summary[:100]}..."


def project_investment_conclusion_readback(conclusion: Any, raw_result: Any) -> Any:
    """存档老行投资结论读回投影：rationale 内精确复制的摘要摘录按审计替换。

    ``investment_conclusion.rationale`` 由 ``_generate_rationale`` 以
    ``分析摘要: {analysis_summary[:100]}...`` 衍生；老摘录在钳制段之前被
    100 字截断，算式正则无法安全识别该衍生字段。因此用审计日志 + audit
    blob 的完整旧摘要构造精确原文摘录，仅在完全相等时替换为投影后摘要的
    同一衍生格式；rationale 其余文字与 Bayesian/认知差等其他键一律不动。
    摘录仅由旧算式组成（投影后为空）时，删除该精确片段与其后分隔符。
    非 dict、无审计、audit blob 缺旧摘要或不含该摘录时原样返回；返回
    投影后的浅拷贝，不修改传入 dict。字符串输入（任务恢复透传的存储列
    形状）保持字符串契约：无实际变更时逐字返回原文，仅在实际变更时
    重新序列化。
    """
    if isinstance(conclusion, str):
        try:
            parsed = json.loads(conclusion)
        except (json.JSONDecodeError, ValueError):
            return conclusion
        if not isinstance(parsed, dict):
            return conclusion
        projected = project_investment_conclusion_readback(parsed, raw_result)
        if projected is parsed:
            return conclusion
        return json.dumps(projected, ensure_ascii=False)
    if not isinstance(conclusion, dict):
        return conclusion
    log = reanchor_log_from_raw_result(raw_result)
    if not _reanchor_audit_valid(log):
        return conclusion
    rationale = conclusion.get("rationale")
    if not isinstance(rationale, str) or not rationale:
        return conclusion
    legacy_summary = (
        raw_result.get("analysis_summary") if isinstance(raw_result, dict) else None
    )
    if not isinstance(legacy_summary, str) or not legacy_summary:
        return conclusion
    legacy_excerpt = f"分析摘要: {summary_excerpt(legacy_summary)}"
    # producer 把摘录写为 rationale 的第一个 `；` 段；仅接受整条摘录或
    # “摘录+分隔符”打头两种形态并原样拼接其后缀——不做 `in`/replace，
    # 避免改动后嵌在正文里的手工引用副本。
    if rationale == legacy_excerpt:
        suffix = ""
    elif rationale.startswith(legacy_excerpt + "；"):
        suffix = rationale[len(legacy_excerpt) + len("；") :]
    else:
        return conclusion
    projected = project_reanchored_summary(legacy_summary, log)
    if projected:
        projected_excerpt = f"分析摘要: {summary_excerpt(projected)}"
        new_rationale = projected_excerpt + (f"；{suffix}" if suffix else "")
        return {**conclusion, "rationale": new_rationale}
    # 摘录仅由旧算式组成（投影后为空）：删除摘录段（含分隔符），保留后缀。
    return {**conclusion, "rationale": suffix}
