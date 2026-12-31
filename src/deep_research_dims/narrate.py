# -*- coding: utf-8 -*-
"""叙述型维度的 LLM 单轮调用：数字已由后台代码算好，LLM 只写叙述。

约束（需求 §3-2）：prompt 明令禁止输出/修改任何数字；返回值仅一段叙述文本，
失败静默降级为模板默认句（不阻断维度）。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict

logger = logging.getLogger(__name__)

RESEARCH_PROSE_GUIDANCE = (
    "面向普通投资者写研究正文。先说本节最重要的发现，再解释关键指标或事件与判断的关系；"
    "按内容组织句子。区分已披露事实、来源转述与推断，保留财期、单位及来源。"
    "引用冲突资料时说明差异及采用依据；推断写明条件，缺口说明它限制了哪些判断。"
    "省去内部流程术语与换词重复，保留反面证据和风险。"
)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_AGENTS_DIR = os.path.join(_REPO_ROOT, "data", "deep_research", "agents")

# issue #64：capital 现行退役边界/评分口径随研究员模块 SKILL.md 打包出库，属
# 强制现行范围：本地 data/deep_research/agents/capital.md 不再替换（部署遗留的
# 退役期覆盖不得复活机构持仓/行业资金榜要求）。其余维度维持本地覆盖优先语义。
_MODULE_SKILL_PROMPTS = {
    "capital": os.path.join(
        _REPO_ROOT, "src", "deep_research", "researchers", "capital", "SKILL.md",
    ),
}


def _read_prompt_file(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _strip_skill_frontmatter(text: str) -> str:
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            return parts[2].strip()
    return text.strip()


def load_dim_prompt(dim_id: str) -> str:
    """Prefer local prompt overrides; ship mandatory business rules with the code.

    capital（issue #64）改走打包模块 SKILL（强制现行范围，本地旧覆盖不替换）；
    其余维度维持本地覆盖优先、business 缺省回退打包提示词的既有语义。
    """
    if dim_id in _MODULE_SKILL_PROMPTS:
        return _strip_skill_frontmatter(_read_prompt_file(_MODULE_SKILL_PROMPTS[dim_id]))
    paths = [os.path.join(_AGENTS_DIR, f"{dim_id}.md")]
    if dim_id == "business":
        paths.append(os.path.join(os.path.dirname(__file__), "prompts", "business.md"))
    for path in paths:
        prompt = _read_prompt_file(path)
        if prompt.strip():
            return prompt
    return ""


def load_constitution() -> str:
    return load_dim_prompt("_constitution")


def narrate(
    llm_adapter: Any,
    dim_id: str,
    facts: Dict[str, Any],
    default_sentence: str,
    timeout: float = 90.0,
) -> str:
    """单轮叙述调用。facts 为已算好的结构化结果（JSON 序列化进 prompt）。

    LLM 被明确要求只写叙述、复述数字时不得改动；任何异常/空响应返回 default_sentence。
    """
    # Prices, comparisons and the valuation method already have rule-written prose.
    if default_sentence.strip() or dim_id in {"data", "scenarios", "signal"}:
        return default_sentence
    prompt = load_dim_prompt(dim_id)
    if not prompt or llm_adapter is None:
        return default_sentence
    import json
    import time as _time

    _t0 = _time.time()

    system = (
        load_constitution()
        + "\n\n" + RESEARCH_PROSE_GUIDANCE
        + "\n只输出一段本分区的中文叙述（200 字内），将必要的限制写在同一段，"
        "禁止输出标题/列表/JSON；引用输入中的数字与结论时必须保持原义，不得修改、不得新增数字。"
    )
    user = f"## 分区职责\n{prompt}\n\n## 已算好的事实（JSON）\n```json\n{json.dumps(facts, ensure_ascii=False, default=str)[:3000]}\n```"
    from src.llm.attempt import ENTRY_NARRATE, attempt_scope, refine_attempt_parse_error

    try:
        with attempt_scope(ENTRY_NARRATE, dim_id):
            response = llm_adapter.call_text(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=0.3,
                timeout=timeout,
            )
        if getattr(response, "provider", "") == "error" or getattr(response, "finish_reason", None) in {"length", "content_filter"}:
            return default_sentence
        text = (response.content or "").strip()
        # 推理模型可能泄漏 <think>/<thinking> 思考块（实测 8.9KB 污染），先剥除再用
        text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
        # 只取首段（prompt 要求 200 字内一段；模型偶发多段/编号列表）
        text = text.split("\n\n")[0].strip()
        if len(text) < 20:
            refine_attempt_parse_error()
            return default_sentence
        logger.info(
            "[DualTrack][perf] narrate dim=%s elapsed=%.1fs out=%dB",
            dim_id, _time.time() - _t0, len(text),
        )
        return text
    except Exception as exc:  # noqa: BLE001 - 叙述失败只降级
        logger.warning("[DualTrack] 叙述生成失败 %s: %s", dim_id, exc)
        return default_sentence
