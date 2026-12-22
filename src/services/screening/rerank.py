# -*- coding: utf-8 -*-
"""内置选股的可选模型重排（#187）。

规则引擎（:func:`builtin_engine.run_screen`）仍是唯一候选来源与默认排序；
本模块只对**同一轮**已通过全部硬过滤、软风险叠加与组合约束的最终候选
做可选重排，不改成员、不查新数据、不发明分数。契约：

- 请求沿统一原生生成入口（``LLM_NATIVE_TRANSPORT=native`` 的已验证形态，
  经 :func:`resolve_opted_in_native_plan` + :func:`native_completion_text`），
  共享既有并发名额、逐请求审计（entry=``screen_rerank``）与调用预算；
  路由不可用时不出站，返回同轮规则结果并披露原因（无 LiteLLM 回退路径）。
- 只有供应商显式成功终结（观察到的 ``finish_reason=stop``）才可能采纳：
  截断（``length``/``content_filter``）、缺失/null/``tool_calls``/未知
  终结状态一律回退同轮规则序并披露准确原因；响应必须是候选集的精确
  排列且携带有用的非空白排序依据（``summary`` 作为数据校验：缺失、
  空白、非字符串或含不可序列化的孤立代理都拒绝）。重复键/畸形/超界/
  病态深嵌套 JSON 同样拒绝；绝不为失败结果重跑规则引擎。
- 采纳时采用序只进 ``rerank.order`` additive 元数据：持久化候选与
  flags 保持规则形状（旧 strict reader 可读，回退旧代码读到真实规则
  序），公共响应由 :func:`project_adopted_result` 单一投影恢复采用序
  （live、get/list 历史、重启复算共用，零模型调用）。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

import icontract as icontract_mod
from pydantic import ValidationError

from src.config import Config
from src.services.screening.contract import BuiltinScreeningRerankStatus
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
# 响应解析上界：正常排列响应只有数 KB；超界内容不再进入 json 解析
# （防护超长载荷与病态深嵌套在解码器上放大的成本）。
_MAX_RESPONSE_CHARS = 100_000
# 可在公共回退原因里原样显示的供应商终结枚举（ASCII 有限集；stop 不会
# 进入回退分支）；枚举之外的任何值（含畸形 Unicode）一律显示「未知」。
_KNOWN_FINISH_LABELS = frozenset({"length", "content_filter", "tool_calls", "function_call"})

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


def _serializable_text(text: str) -> bool:
    """文本可无损 UTF-8 序列化（wire 转义的孤立代理对不可）。"""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _reject_duplicate_json_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """``json.loads`` 的 ``object_pairs_hook``：对象出现重复键即整体拒绝。

    Python ``json.loads`` 默认后键覆盖前键：真实网关返回过两个 ``order``
    键（首个含候选集之外的完整计数、第二个是合法排列），后键覆盖后精确
    排列校验完全通过并被采纳。重复键本身就是歧义响应，任一键位（含
    ``summary`` 与嵌套对象）出现重复一律拒绝回退，不做「取哪个键」的猜
    测。直接抛 :class:`RerankRejected`（``json.loads`` 原样传播，外层只
    捕 ValueError/RecursionError）；不回显键名——模型返回的外来标识与
    既有 reason 契约一致不进公共原因。
    """
    obj: Dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise RerankRejected("模型响应 JSON 对象含重复键，拒绝采纳")
        obj[key] = value
    return obj


def parse_model_ranking(content: str, *, valid_codes: Sequence[str]) -> ParsedRanking:
    """严格解析并校验模型排序：精确排列 + 有用非空依据才被接受。

    任何畸形（非法/超界/病态深嵌套或重复键 JSON、形状不符、未知码、
    重复码、漏报）抛 :class:`RerankRejected`——即使数量恰好等于候选数
    （表面满覆盖）也不例外：未知或重复码可能顶替了应出现的候选。
    ``summary`` 是排序依据（prompt 承诺的数据）：缺失、空白、非字符串
    或含孤立代理（采纳会撞 API/存储序列化失败）都拒绝回退，不做清洗
    采纳；有效时截断到存储上界。
    """
    text = _strip_code_fence(content or "")
    if not text:
        raise RerankRejected("模型响应为空，无法解析排序")
    if len(text) > _MAX_RESPONSE_CHARS:
        raise RerankRejected("模型响应超出解析上界，拒绝采纳")
    try:
        parsed = json.loads(text, object_pairs_hook=_reject_duplicate_json_keys)
    except (ValueError, RecursionError):
        # 深嵌套会在解码器触发 RecursionError 而非 ValueError，同样按
        # 畸形响应回退，不让其冒泡成整轮运行失败。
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
    seen = set(codes)
    duplicates_count = len(codes) - len(seen)
    if duplicates_count:
        raise RerankRejected(f"order 含 {duplicates_count} 个重复代码，拒绝采纳")
    missing = [code for code in valid_codes if code not in seen]
    if missing:
        raise RerankRejected(
            f"order 漏报 {len(missing)} 个候选（{'、'.join(missing[:5])}），拒绝采纳"
        )
    summary_value = parsed.get("summary")
    if not isinstance(summary_value, str) or not summary_value.strip():
        raise RerankRejected("模型响应缺少有用的排序依据（summary），拒绝采纳")
    if not _serializable_text(summary_value):
        raise RerankRejected("模型排序依据含不可序列化字符，拒绝采纳")
    return ParsedRanking(
        order=tuple(codes), summary=summary_value.strip()[:MAX_SUMMARY_CHARS]
    )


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
    """发起一次逻辑重排调度；传输层按既有语义可能产生多次物理请求
    （参数恢复重试、备用部署 failover），全部 attempt 由调用方以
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

    含失败/备用部署/排队超时的尝试及其审计行 id。``usage_known`` 的判定
    与 canonical attempt 汇总（``summarize_attempts``）和审计行
    ``completeness`` 同源：供应商实际报了**任一**可归一化核心用量（显式
    零值、仅 total 同样算）即 known；缺报或不可归一为 unknown；未观测
    响应为 None。只观测，不重复记账。
    """
    evidence: List[Dict[str, Any]] = []
    for attempt in attempts:
        known: Optional[bool]
        if attempt.usage_presence == "provided":
            prompt, completion, total = normalize_usage_core(attempt)
            known = any(value is not None for value in (prompt, completion, total))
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
    """保留同轮规则序并披露降级状态（不重跑规则引擎）。

    typed ``rerank`` 块是唯一权威的用户解释（机器状态码留在数据契约）：
    不再向 generic ``degradation`` 追加重复条目，baseline 的市场/数据类
    披露与复算分叉披露不受影响。
    """
    result["rerank"] = {
        "status": status,
        "reason": reason[:_MAX_REASON_CHARS],
        "requested_count": requested_count,
        "model": model[:120],
        "summary": "",
        "attempts": attempts or [],
    }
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
    # 动态输出预算随候选数增长；候选上限（100）时约 2.1k tokens，无需
    # 额外死上界。
    max_tokens = 512 + 16 * len(candidates)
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
    # 只有供应商显式成功终结（观察到的 finish_reason=stop）才可能采纳：
    # 截断、缺失/null/tool_calls/未知终结状态一律 fail-closed 回退（完整
    # JSON 不构成豁免）。公共原因完全不携带供应商原始终结文本：未知/畸
    # 形值（如 wire 转义的孤立代理）一旦插值进 reason，会在持久化/API
    # 序列化处打挂严格契约并丢掉已出站已记账的回退结果——只有已知终结
    # 枚举（ASCII 有限集）原样显示，其余一律归「未知」。
    if attempt is None or attempt.status != "ok" or attempt.finish_reason != "stop":
        finish = attempt.finish_reason if attempt is not None else None
        if not finish:
            finish_display = "缺失"
        elif finish in _KNOWN_FINISH_LABELS:
            finish_display = finish
        else:
            finish_display = "未知"
        return _fallback(
            result,
            status="fallback_truncated",
            reason=(
                "模型响应终结状态不可确认为成功完成"
                f"（finish_reason={finish_display}），拒绝采纳"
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
    # 采用序只进 additive 元数据：持久化候选与 flags 保持规则形状（旧
    # strict reader 可读，回退旧代码读到真实规则序）；公共响应由
    # :func:`project_adopted_result` 单一投影恢复采用序与真实旗标。
    result["rerank"] = {
        "status": "applied",
        "reason": "模型排序已采纳（规则分数与资格不变）",
        "requested_count": len(candidates),
        "order": list(parsed.order),
        "model": wire_model[:120],
        "summary": parsed.summary,
        "attempts": evidence,
    }
    logger.info(
        "[ScreeningRerank] 已采纳模型排序 candidates=%d model=%s attempts=%d",
        len(candidates),
        wire_model or "unknown",
        len(evidence),
    )
    return result


@icontract_mod.ensure(
    lambda result, candidates: (
        result is None
        or (
            len(result) == len(candidates)
            and {str(item.get("code") or "") for item in result}
            == {str(item.get("code") or "") for item in candidates}
            and [item.get("rank") for item in result]
            == list(range(1, len(result) + 1))
            and all(item.get("llm_ranked") is True for item in result)
        )
    ),
    "成功投影保持候选身份与数量、重编连续 1 起 rank 且模型旗标全真（无效排列返回 None）",
)
def _apply_adopted_order(
    candidates: List[Dict[str, Any]], order: Sequence[str]
) -> Optional[List[Dict[str, Any]]]:
    """``order`` 是候选集**精确排列**时返回按序新列表（rank 重编、候选
    级旗标置真与顶层披露一致）；否则 None。

    ``order`` 必须已是字符串列表（类型门在调用侧）；精确排列 = 长度
    相等且集合相等：重复码顶替缺失码在长度相同时也被集合比较拒绝，
    存储元数据损坏不会投影成伪采用序。
    """
    by_code = {str(item.get("code") or ""): item for item in candidates}
    codes = list(order)
    if len(codes) != len(by_code) or set(codes) != set(by_code):
        return None
    ordered: List[Dict[str, Any]] = []
    for index, code in enumerate(codes, start=1):
        item = dict(by_code[code])
        item["rank"] = index
        item["llm_ranked"] = True
        ordered.append(item)
    return ordered


def _project_stored_adoption(
    result: Dict[str, Any], *, diverged_note: str
) -> Dict[str, Any]:
    """统一的 order+flags 投影核心（live / get-list 历史 / 重启复算共用）。

    applied ``rerank.order`` 与候选集合精确一致 → 候选按采用序输出、
    rank 重编、顶层与候选级 ``llm_ranked``/``ranking_mode`` 置真；null/
    absent 块（旧记录）原样返回；**有效**非 applied 块（回退运行）原样
    保留状态与原因；present 块经现行严格状态块 schema 校验，畸形（任意
    字段形状损坏）或 applied 元数据与候选集合不一致（存储损坏/数据漂
    移）→ 投影为 plain rules：清除状态块（只动投影，存储侧 audit 证据
    不变）并如实追加披露，不留下会打挂严格读回或 ``applied`` 配 factor
    旗标的沉默矛盾形状。
    """
    rerank_block = result.get("rerank")
    if rerank_block is None:
        # 旧行的 null/absent 原样 bypass（零语义改写）。
        return result
    validated: Optional[BuiltinScreeningRerankStatus] = None
    if isinstance(rerank_block, dict):
        # 存储投影先按现行严格状态块 schema 校验元数据整体（order/summary/
        # attempts 形状）：历史 result JSON 是任意数据，恰好精确排列但
        # supplemental 字段畸形（如 summary 被替换成对象）的块若原样放
        # 行，会在公共读回的严格序列化处打挂（HTTP 500）。
        try:
            validated = BuiltinScreeningRerankStatus(**rerank_block)
        except ValidationError:
            validated = None
    if validated is not None and validated.status != "applied":
        # 有效非 applied 块（回退/不可用等）：状态与原因原样保留。
        return result
    if validated is None:
        # 畸形 present 块（任意形状损坏，含非 dict）与无效排列一样按损坏
        # 处理：plain-rules 投影 + 如实披露（DB/audit 证据不动），不留
        # 下会让严格读回打挂的形状。
        ordered = None
    else:
        # ``validated.order`` 已是 schema 校验过的字符串列表（缺失时缺省
        # 空 → 精确排列校验失败 → 损坏路径）；不再重复手工类型门。
        ordered = _apply_adopted_order(
            list(result.get("candidates") or []), validated.order
        )
    if ordered is None:
        projected = dict(result)
        projected["rerank"] = None
        projected["degradation"] = [
            *(result.get("degradation") or []),
            diverged_note,
        ]
        return projected
    projected = dict(result)
    projected["candidates"] = ordered
    projected["llm_ranked"] = True
    projected["ranking_mode"] = "model"
    return projected


def project_adopted_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """持久化形状（规则序候选 + ``rerank.order`` 元数据）→ 公共响应形状。

    live 公共结果、get/list 历史读回共用（重启复算经
    :func:`restore_rerank_order_for_replay` 复用同一核心）。
    """
    return _project_stored_adoption(
        result,
        diverged_note=(
            "model_rerank_metadata_diverged: 存储采用序元数据无效或与候选集合不一致，保持规则序"
        ),
    )


def restore_rerank_order_for_replay(
    replay: Dict[str, Any], stored_result: Dict[str, Any]
) -> Dict[str, Any]:
    """重启复算投影：确定性规则重放后按存储采用序恢复（零模型调用）。

    复用与 live/历史相同的 order+flags 投影核心；present 非 null 的原始
    ``rerank`` 元数据块（含非 dict、域外 status 等任意损坏形状）一律进
    该核心——校验与降级披露集中在 :func:`_project_stored_adoption`，replay
    不再绕过它静默返回规则序：有效非 applied 块原样保留（无损坏披露、
    无成功通知），损坏/漂移由核心清除块并如实披露。复算不重新发送模型
    请求，也不假装重新决策；成功复算通知只在真正采纳时附加。
    """
    stored_rerank = stored_result.get("rerank")
    if stored_rerank is None:
        # absent/null（旧记录、规则运行）：replay 原样，零附加语义。
        return replay
    candidate = dict(replay)
    candidate["rerank"] = stored_rerank
    projected = _project_stored_adoption(
        candidate,
        diverged_note=(
            "model_rerank_replay_diverged: 存储采用序元数据无效或与复算结果不一致，保持复算规则序"
        ),
    )
    if projected.get("llm_ranked") is not True:
        # 非采纳路径：有效非 applied 块已原样保留，损坏/漂移路径的块已
        # 清除且 replay_diverged 已披露——都不附加成功复算通知。
        return projected
    projected["degradation"] = [
        *(projected.get("degradation") or []),
        "model_rerank_replay: 复算按存储采用序恢复（零模型调用）",
    ]
    return projected
