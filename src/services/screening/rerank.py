# -*- coding: utf-8 -*-
"""内置选股的可选模型重排（#187）。

规则引擎（:func:`builtin_engine.run_screen`）仍是唯一候选来源与默认排序；
本模块只对**同一轮**已通过全部硬过滤、软风险叠加与组合约束的最终候选
做可选重排，不改成员、不查新数据、不发明分数。契约：

- 请求沿统一原生生成入口（``LLM_NATIVE_TRANSPORT=native`` 的已验证形态，
  经 :func:`resolve_opted_in_native_plan` + :func:`native_completion_text`），
  共享既有并发名额、逐请求审计（entry=``screen_rerank``）与调用预算；
  路由不可用时不出站，返回同轮规则结果并披露原因（无 LiteLLM 回退路径）。
- 响应必须是候选集的精确排列：未知码、重复码、漏报、畸形 JSON/形状或
  任何截断信号（attempt ``truncated`` / ``finish_reason=length|content_filter``，
  即使 JSON 语法完整）一律拒绝，保留同轮规则顺序并披露准确原因；绝不
  为失败结果重跑规则引擎。
- 采纳时重排候选顺序并重编 rank，规则分数、因子、风险与漏斗字段原样
  保留；实际采用的排序随既有结果契约持久化，历史读回与重启复算零模型
  调用。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from src.config import Config
from src.llm.attempt import (
    ENTRY_SCREEN_RERANK,
    ModelAttempt,
    attempt_collector,
    normalize_usage_core,
)
from src.llm.native_transport import NativePlan

logger = logging.getLogger(__name__)

# 模型摘要与状态原因的存储上界：紧凑解释，防止单条响应撑爆持久化载荷。
MAX_SUMMARY_CHARS = 300
_MAX_REASON_CHARS = 300

_RERANK_SYSTEM_PROMPT = (
    "你是 A 股候选排序助手。输入 JSON 的 candidates 是已通过全部硬过滤与"
    "风险约束的合格候选（含规则分与因子拆解）。你只对既有候选排序，不得"
    "新增、删除或改写候选。只输出一个 JSON 对象："
    '{"order": [按优先级从高到低排列的全部候选代码], '
    '"summary": "不超过100字的排序依据"}。order 必须恰好包含全部候选代码、'
    "每个恰好一次。不要输出其他内容。"
)


class RerankRejected(Exception):
    """模型响应未通过精确排列校验；``reason`` 面向用户披露。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _RerankUnavailable(Exception):
    """无可用原生模型路由；不出站。"""


class ParsedRanking(NamedTuple):
    order: Tuple[str, ...]
    summary: str


def _strip_code_fence(text: str) -> str:
    """剥一层 Markdown 代码围栏（格式噪声，非语义畸形）。"""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) < 2:
        return stripped
    body_start = 1
    body_end = len(lines)
    if lines[-1].strip().startswith("```"):
        body_end -= 1
    return "\n".join(lines[body_start:body_end]).strip()


def parse_model_ranking(content: str, *, valid_codes: Sequence[str]) -> ParsedRanking:
    """严格解析并校验模型排序：候选集的精确排列才被接受。

    任何畸形（非法 JSON、形状不符、未知码、重复码、漏报）抛
    :class:`RerankRejected`——即使数量恰好等于候选数（表面满覆盖）也不
    例外：未知或重复码可能顶替了应出现的候选。
    """
    text = _strip_code_fence(content or "")
    if not text:
        raise RerankRejected("模型响应为空，无法解析排序")
    try:
        parsed = json.loads(text)
    except ValueError:
        raise RerankRejected("模型响应不是合法 JSON")
    if not isinstance(parsed, dict):
        raise RerankRejected("模型响应不是 JSON 对象")
    order = parsed.get("order")
    if not isinstance(order, list):
        raise RerankRejected("模型响应缺少 order 数组")
    if not order:
        raise RerankRejected("模型 order 为空")
    codes: List[str] = []
    for item in order:
        if not isinstance(item, str):
            raise RerankRejected("order 含非字符串代码")
        codes.append(item)
    # 不回显模型返回的外来标识：未知/重复只报数量，不列举具体码。
    known = set(valid_codes)
    unknown_count = sum(1 for code in codes if code not in known)
    if unknown_count:
        raise RerankRejected(
            f"order 含 {unknown_count} 个候选集之外的未知代码，拒绝采纳"
        )
    duplicates_count = len(codes) - len(set(codes))
    if duplicates_count:
        raise RerankRejected(f"order 含 {duplicates_count} 个重复代码，拒绝采纳")
    missing = [code for code in valid_codes if code not in set(codes)]
    if missing:
        raise RerankRejected(
            f"order 漏报 {len(missing)} 个候选（{'、'.join(missing[:5])}），拒绝采纳"
        )
    summary_value = parsed.get("summary", "")
    if not isinstance(summary_value, str):
        raise RerankRejected("summary 不是字符串")
    return ParsedRanking(order=tuple(codes), summary=summary_value[:MAX_SUMMARY_CHARS])


def _build_rerank_messages(candidates: Sequence[Mapping[str, Any]]) -> List[Dict[str, str]]:
    """紧凑请求：只携带候选既有字段（不查新数据、不发明输入）。"""
    compact: List[Dict[str, Any]] = []
    for item in candidates:
        compact.append(
            {
                "code": item.get("code"),
                "name": item.get("name"),
                "screen_score": item.get("screen_score"),
                "industry": item.get("industry"),
                "factor_scores": item.get("factor_scores"),
            }
        )
    return [
        {"role": "system", "content": _RERANK_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps(
                {"count": len(compact), "candidates": compact}, ensure_ascii=False
            ),
        },
    ]


def _resolve_rerank_plan(config: Config) -> NativePlan:
    """解析重排可用的原生部署计划；不可用抛 :class:`_RerankUnavailable`。

    仅接受已验证的原生形态（openai 兼容 + 显式 api_base）；未启用原生
    传输、模型别名缺失或形态不接管时不出站——不新增第二传输路径。
    """
    from src.llm.native_transport import resolve_opted_in_native_plan

    model = (getattr(config, "litellm_model", "") or "").strip()
    if not model:
        raise _RerankUnavailable("未配置模型（LITELLM_MODEL 为空），重排不可用")
    if getattr(config, "llm_native_transport", "") != "native":
        raise _RerankUnavailable(
            "原生模型传输未启用（LLM_NATIVE_TRANSPORT=native），重排不可用"
        )
    plan = resolve_opted_in_native_plan(model, config)
    if plan is None:
        raise _RerankUnavailable(f"模型 {model} 无可接管的原生部署，重排不可用")
    return plan


def _send_rerank_content(
    plan: NativePlan,
    messages: List[Dict[str, str]],
    *,
    max_tokens: int,
    config: Config,
) -> str:
    """发送一次物理重排请求；本次逻辑运行的全部 attempt 由调用方以
    ``attempt_collector`` 收集（异常路径同样可见）。

    经 ``attempt_scope`` 把物理请求归属到 ``screen_rerank`` 审计入口（统
    一名额与逐请求审计）；collector 生命周期归 :func:`apply_model_rerank`
    管理——参数恢复/备用部署的更早尝试及超时/失败的 attempt 都在 admission
    创建时进入收集列表，只观测，不重复记账。
    """
    from src.llm.attempt import attempt_scope
    from src.llm.native_transport import native_completion_text

    with attempt_scope(ENTRY_SCREEN_RERANK, "model_rerank"):
        return native_completion_text(
            plan,
            {
                "messages": messages,
                "temperature": 0,
                "max_tokens": max_tokens,
            },
            config=config,
            logger=logger,
        )


def _attempts_evidence(attempts: Sequence[ModelAttempt]) -> List[Dict[str, Any]]:
    """本次逻辑运行全部物理 attempt 的脱敏证据（权威逐笔行在 llm_usage）。

    含失败/备用部署/排队超时的尝试及其审计行 id（已知零与缺报未知在
    ``usage_known`` 上区分）；只观测，不重复记账。
    """
    evidence: List[Dict[str, Any]] = []
    for attempt in attempts:
        known: Optional[bool]
        if attempt.usage_presence == "provided":
            prompt, completion, _total = normalize_usage_core(attempt)
            known = any(value is not None for value in (prompt, completion))
        elif attempt.usage_presence == "absent":
            known = False
        else:
            known = None
        evidence.append(
            {
                "status": str(attempt.status),
                "outbound": bool(attempt.outbound),
                "wire_model": str(attempt.wire_model or "")[:120],
                "usage_presence": str(attempt.usage_presence),
                "usage_known": known,
                "usage_record_id": attempt.usage_record_id,
            }
        )
    return evidence


def _fallback(
    result: Dict[str, Any],
    *,
    status: str,
    reason: str,
    requested_count: int,
    model: str = "",
    attempts: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """保留同轮规则序并披露降级状态（不重跑规则引擎）。"""
    result["rerank"] = {
        "status": status,
        "reason": reason[:_MAX_REASON_CHARS],
        "requested_count": requested_count,
        "model": model[:120],
        "summary": "",
        "attempts": attempts or [],
    }
    result["degradation"] = [
        *result.get("degradation", []),
        f"model_rerank_{status}: {reason[:_MAX_REASON_CHARS]}",
    ]
    return result


def apply_model_rerank(result: Dict[str, Any], *, config: Config) -> Dict[str, Any]:
    """对规则轮最终候选做可选模型重排；任何失败保留同轮规则顺序。

    候选集合取规则引擎最终 ``candidates``（已过全部硬过滤、软风险叠加、
    组合约束与 max_results 截断；当前 pinned 策略无已启用硬风险否决谓
    词）。空池、路由不可用、超时、供应商失败、截断与校验失败都不出第
    二次规则运行，只在原结果上附 ``rerank`` 状态块与降级披露。
    """
    candidates: List[Dict[str, Any]] = result.get("candidates") or []
    if not candidates:
        return _fallback(
            result, status="no_candidates", reason="无合格候选，无需重排", requested_count=0
        )
    valid_codes = tuple(str(item.get("code") or "") for item in candidates)
    try:
        plan = _resolve_rerank_plan(config)
    except _RerankUnavailable as exc:
        return _fallback(
            result, status="unavailable", reason=str(exc), requested_count=len(candidates)
        )
    messages = _build_rerank_messages(candidates)
    max_tokens = min(512 + 16 * len(candidates), 4096)
    # collector 在本层管理：异常路径同样能取到已收集的物理 attempt。
    collected: List[ModelAttempt] = []
    collector_token = attempt_collector.set(collected)
    try:
        content = _send_rerank_content(
            plan, messages, max_tokens=max_tokens, config=config
        )
    except TimeoutError as exc:
        return _fallback(
            result,
            status="fallback_timeout",
            reason=f"模型重排请求超时：{type(exc).__name__}",
            requested_count=len(candidates),
            attempts=_attempts_evidence(collected),
        )
    except Exception as exc:  # noqa: BLE001 — 回退是唯一出口，不吞入成功路径
        return _fallback(
            result,
            status="fallback_provider_error",
            reason=f"模型重排请求失败：{type(exc).__name__}",
            requested_count=len(candidates),
            attempts=_attempts_evidence(collected),
        )
    finally:
        attempt_collector.reset(collector_token)
    # owning attempt = 产出返回内容的最后一次物理请求（collected 末位）。
    attempt = collected[-1] if collected else None
    evidence = _attempts_evidence(collected)
    wire_model = str(attempt.wire_model or "") if attempt is not None else ""
    if attempt is None or attempt.status == "truncated" or attempt.finish_reason in {
        "length",
        "content_filter",
    }:
        return _fallback(
            result,
            status="fallback_truncated",
            reason=(
                "模型响应被截断或终结状态不可确认"
                + (f"（finish_reason={attempt.finish_reason}）" if attempt else "")
                + "，拒绝采纳"
            ),
            requested_count=len(candidates),
            model=wire_model,
            attempts=evidence,
        )
    try:
        parsed = parse_model_ranking(content or "", valid_codes=valid_codes)
    except RerankRejected as exc:
        return _fallback(
            result,
            status="fallback_invalid_response",
            reason=exc.reason,
            requested_count=len(candidates),
            model=wire_model,
            attempts=evidence,
        )
    by_code = {str(item.get("code") or ""): item for item in candidates}
    ordered = [by_code[code] for code in parsed.order]
    for index, item in enumerate(ordered, start=1):
        item["rank"] = index
    result["candidates"] = ordered
    result["llm_ranked"] = True
    result["ranking_mode"] = "model"
    # 采用是成功结局而非降级：不追加 degradation。
    result["rerank"] = {
        "status": "applied",
        "reason": "模型排序已采纳（规则分数与资格不变）",
        "requested_count": len(candidates),
        "model": wire_model[:120],
        "summary": parsed.summary,
        "attempts": evidence,
    }
    logger.info(
        "[ScreeningRerank] 已采纳模型排序 candidates=%d model=%s attempts=%d",
        len(ordered),
        wire_model or "unknown",
        len(evidence),
    )
    return result


def restore_rerank_order_for_replay(
    replay: Dict[str, Any], stored_result: Dict[str, Any]
) -> Dict[str, Any]:
    """重启复算投影：确定性规则重放后按存储采用序恢复（零模型调用）。

    存储运行是模型采用序（``llm_ranked=True``）且复算候选集合与存储一致
    时，复算候选按存储顺序输出并重编 rank，重排状态块为存储事实的重投
    影——复算不重新发送模型请求，也不假装重新决策；复算集合与存储集合
    不一致（数据漂移）时保持复算规则序原样返回，不伪装一致。
    """
    stored_candidates = list(stored_result.get("candidates") or [])
    if not stored_result.get("llm_ranked") or not stored_candidates:
        return replay
    replay_candidates = list(replay.get("candidates") or [])
    stored_order = [str(item.get("code") or "") for item in stored_candidates]
    replay_codes = {str(item.get("code") or "") for item in replay_candidates}
    if len(stored_order) != len(replay_candidates) or set(stored_order) != replay_codes:
        replay["degradation"] = [
            *(replay.get("degradation") or []),
            "model_rerank_replay_diverged: 存储采用序的候选集合与复算结果不一致，保持复算规则序",
        ]
        return replay
    by_code = {str(item.get("code") or ""): item for item in replay_candidates}
    ordered = [by_code[code] for code in stored_order]
    for index, item in enumerate(ordered, start=1):
        item["rank"] = index
    replay["candidates"] = ordered
    replay["llm_ranked"] = True
    replay["ranking_mode"] = "model"
    stored_rerank = stored_result.get("rerank")
    if isinstance(stored_rerank, dict):
        replay["rerank"] = dict(stored_rerank)
    replay["degradation"] = [
        *(replay.get("degradation") or []),
        "model_rerank_replay: 复算按存储采用序恢复（零模型调用）",
    ]
    return replay
