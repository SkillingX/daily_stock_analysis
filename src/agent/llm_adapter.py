# -*- coding: utf-8 -*-
"""
Multi-provider LLM Tool-Calling Adapter.

Normalizes function-calling / tool-use across all providers into a unified
interface consumed by the AgentExecutor via native Chat Completions.
"""

import json
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from types import SimpleNamespace
from src.llm.native_transport import NativeRateLimitError

from src.llm.attempt import (
    STATUS_OK,
    STATUS_PARSE_ERROR,
    last_attempt,
)
from src.config import (
    get_config,
    get_effective_agent_models_to_try,
    model_attempt_config,
    queue_quota_backup,
    get_effective_agent_primary_model,
)
from src.agent.provider_trace import (
    TRACE_MODEL_KEY,
    TRACE_PROVIDER_KEY,
    resolved_model_provider_identity,
    resolved_provider_namespace,
    trace_model_matches,
)
from src.core.research_run import ResearchStopped, current_research
from src.llm.errors import (
    call_litellm_with_param_recovery,
)
from src.llm.generation_params import (
    apply_litellm_generation_params,
    apply_minimax_reasoning_params,
    resolve_litellm_wire_model,
)
from src.llm.native_transport import (
    NativePartialDeliveryError,
    NativeStreamIncompleteError,
    NativeStreamStopRequested,
    dispatch_native_plan,
    resolve_opted_in_native_plan,
    stream_stop_probe_scope,
)
from src.llm.usage import (
    attach_message_hmacs,
    extract_usage_payload,
    normalize_litellm_usage,
)

logger = logging.getLogger(__name__)



_PROGRAM_ERROR_TYPES = (TypeError, AssertionError)
_CHAIN_MAX_OBJECTS = 32
"""真实异常对象链遍历上限：SDK 包装链实测 4 层（InternalServerError →
OpenAIError → APIConnectionError → __cause__ TypeError）；上限只防伪造的
自引用/超长链失控，不是异常分类框架。"""


def _find_program_error(exc: BaseException) -> Optional[BaseException]:
    """在真实异常**对象链**上定位底层程序契约错误（TypeError/AssertionError）。

    仅 opt-in（``propagate_program_errors=True``）路径调用：SDK（LiteLLM/
    OpenAI）会把 httpx 终端程序错误包装成 InternalServerError 等远端异常，
    外层 isinstance 挡不住——真实对象仍记录在 ``__cause__``/``__context__``
    与 SDK 保留的 ``original_exception`` 属性上（root 实录链：
    ``InternalServerError.__context__.__context__.__cause__`` 是原 TypeError）。

    - 只对真实异常对象做 ``isinstance`` 检查，不匹配错误文本/类名子串：
      远端 HTTP500/JSON 消息提到「TypeError」但链上无真实对象时不误判。
    - 有界 + 环安全（visited-id 集合 + 对象数上限）；每个对象只检查一次。
    - 找到 → 返回该底层异常对象（调用方 rethrow 原对象）；链上无 → None
      （保持默认包装异常处理不变）。
    """
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack and len(seen) < _CHAIN_MAX_OBJECTS:
        current = stack.pop()
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        if isinstance(current, _PROGRAM_ERROR_TYPES):
            return current
        for attr in ("__cause__", "__context__", "original_exception"):
            nxt = getattr(current, attr, None)
            if isinstance(nxt, BaseException) and id(nxt) not in seen:
                stack.append(nxt)
    return None


# ============================================================
# Unified response types
# ============================================================


@dataclass
class ToolCall:
    """A single tool call requested by the LLM."""

    id: str
    name: str
    arguments: Dict[str, Any]
    thought_signature: Optional[str] = None
    provider_specific_fields: Dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    """Normalized response from any LLM provider."""

    content: Optional[str] = None  # text response (final answer)
    tool_calls: List[ToolCall] = field(default_factory=list)  # tool calls to execute
    reasoning_content: Optional[str] = (
        None  # Chain-of-thought (CoT) from DeepSeek thinking mode; must be passed back in multi-turn assistant messages; None for other providers
    )
    provider_blocks: List[Dict[str, Any]] = field(
        default_factory=list
    )  # Opaque provider content blocks (e.g. Claude thinking/redacted_thinking)
    usage: Dict[str, Any] = field(default_factory=dict)  # token usage info
    provider: str = ""  # which provider handled this call
    model: str = (
        ""  # full model name used (e.g. gemini/gemini-2.0-flash), for report meta
    )
    raw: Any = None  # raw provider response for debugging
    finish_reason: Optional[str] = None


# Models that auto-return reasoning_content; do NOT send extra_body (may cause 400).
_AUTO_THINKING_MODELS: List[str] = ["deepseek-reasoner", "deepseek-r1", "qwq"]

# Models that need explicit opt-in via extra_body; payload decoupled from model name.
_OPT_IN_THINKING_MODELS: Dict[str, dict[str, Any]] = {
    "deepseek-chat": {"thinking": {"type": "enabled"}},
}

def _split_provider_model(model: str) -> Tuple[str, str]:
    normalized = (model or "").strip()
    if not normalized:
        return "", ""
    if "/" in normalized:
        provider, remainder = normalized.split("/", 1)
        return provider.lower(), remainder.strip()
    return "openai", normalized


def _object_to_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "model_dump"):
        try:
            dumped = value.model_dump()
            if isinstance(dumped, dict):
                return dumped
        except Exception:
            pass
    if hasattr(value, "dict"):
        try:
            dumped = value.dict()
            if isinstance(dumped, dict):
                return dumped
        except Exception:
            pass
    result: Dict[str, Any] = {}
    for key in ("type", "text", "content", "thinking", "signature", "data"):
        if hasattr(value, key):
            result[key] = getattr(value, key)
    return result


def _provider_specific_fields_from(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    data = _object_to_dict(value)
    return data if isinstance(data, dict) else {}


def _extract_provider_blocks(choice: Any) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Return opaque provider blocks and joined text block content, if present."""
    block_sources = []
    message = getattr(choice, "message", None)
    for owner in (message, choice):
        if owner is None:
            continue
        for attr in ("content", "content_blocks", "provider_blocks", "thinking_blocks"):
            value = getattr(owner, attr, None)
            if isinstance(value, list):
                block_sources.append(value)

    blocks: List[Dict[str, Any]] = []
    text_parts: List[str] = []
    for source in block_sources:
        for raw_block in source:
            block = _object_to_dict(raw_block)
            if not block:
                continue
            blocks.append(block)
            block_type = str(block.get("type") or "")
            text = block.get("text") or block.get("content")
            if block_type == "text" and text:
                text_parts.append(str(text))
    return blocks, ("".join(text_parts).strip() or None)


def _message_trace_matches_target(
    message: Dict[str, Any],
    target_model: Optional[str],
    *,
    target_provider: Optional[str] = None,
) -> bool:
    """Whether provider-specific fields in ``message`` can be sent to target."""
    if not target_model:
        return True
    trace_provider = message.get(TRACE_PROVIDER_KEY)
    trace_model = message.get(TRACE_MODEL_KEY)
    if not trace_provider and not trace_model:
        return True
    return trace_model_matches(
        trace_provider,
        trace_model,
        target_model,
        current_provider=target_provider,
    )


def _model_matches(model: str, entries: List[str]) -> bool:
    """Check if model name matches any entry (exact or prefix with version suffix)."""
    if not model:
        return False
    m = model.lower().strip()
    for e in entries:
        if m == e or m.startswith(e + "-"):
            return True
    return False


def _get_opt_in_payload(
    model: str, opt_in: Dict[str, dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """Return extra_body payload for opt-in thinking models, or None."""
    if not model:
        return None
    m = model.lower().strip()
    for key, payload in opt_in.items():
        if m == key or m.startswith(key + "-"):
            return payload
    return None


def get_thinking_extra_body(model: str) -> Optional[dict[str, Any]]:
    """Return extra_body for thinking mode, or None.

    - Auto-thinking models (_AUTO_THINKING_MODELS: deepseek-reasoner, deepseek-r1, qwq):
      These models automatically return reasoning_content in API responses; sending
      extra_body would cause 400 because the API already enables thinking by default.
      Return None to avoid duplicate activation.
    - Opt-in models (_OPT_IN_THINKING_MODELS: deepseek-chat): Return the activation
      payload to explicitly enable thinking mode.
    - All other models: Return None (no thinking mode).
    """
    if _model_matches(model, _AUTO_THINKING_MODELS):
        return None
    return _get_opt_in_payload(model, _OPT_IN_THINKING_MODELS)


def resolve_fallback_litellm_wire_models(
    model: str,
    model_list: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """Resolve all wire models reachable from a configured alias."""
    normalized_model = (model or "").strip()
    if not normalized_model:
        return []

    resolved: List[str] = []
    if model_list:
        for entry in model_list:
            if not isinstance(entry, dict):
                continue
            entry_model_name = str(entry.get("model_name", "") or "").strip()
            if not entry_model_name:
                entry_params = entry.get("litellm_params", {}) or {}
                entry_model_name = str(entry_params.get("model") or "").strip()
            if entry_model_name != normalized_model:
                continue

            entry_params = entry.get("litellm_params", {}) or {}
            wire_model = str(entry_params.get("model") or normalized_model).strip()
            if wire_model and wire_model not in resolved:
                resolved.append(wire_model)

    if not resolved:
        wire_model = resolve_litellm_wire_model(normalized_model, model_list)
        if wire_model and wire_model not in resolved:
            resolved.append(wire_model)
    return resolved


# ============================================================
# LLM Tool Adapter
# ============================================================


def _refine_parse_error(error: BaseException) -> None:
    """A response returned fine but did not parse; keep the outbound fact."""
    attempt = last_attempt.get()
    if attempt is not None and attempt.status == STATUS_OK:
        attempt.refine_status(STATUS_PARSE_ERROR)


_NON_STREAM_USAGE = object()


def _aggregate_stream(chunks: List[Any], finish: str) -> SimpleNamespace:
    """Join fragmented Chat Completions tool arguments by their wire index."""
    content: List[str] = []
    reasoning: List[str] = []
    calls: Dict[int, SimpleNamespace] = {}
    for chunk in chunks:
        choices = chunk.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        content.append(delta.get("content") or "")
        reasoning.append(delta.get("reasoning_content") or "")
        for part in delta.get("tool_calls") or []:
            index = part["index"]
            if type(index) is not int or index < 0:
                raise ValueError("invalid tool index")
            if index not in calls:
                calls[index] = SimpleNamespace(
                    id="", function=SimpleNamespace(name="", arguments=""), provider_specific_fields={}
                )
            call = calls[index]
            if part.get("id"):
                if call.id and call.id != part["id"]:
                    raise ValueError("conflicting tool id")
                call.id = part["id"]
            function = part.get("function") or {}
            for fragment in (part, function):
                call.provider_specific_fields.update(
                    _provider_specific_fields_from(fragment.get("provider_specific_fields"))
                )
            call.function.name += function.get("name") or ""
            call.function.arguments += function.get("arguments") or ""
    if any(not isinstance(call.id, str) or not call.id.strip() or not call.function.name.strip()
           for call in calls.values()):
        raise ValueError("incomplete tool call")
    if len({call.id for call in calls.values()}) != len(calls):
        raise ValueError("duplicate tool call id")
    message = SimpleNamespace(
        content="".join(content) or None,
        reasoning_content="".join(reasoning) or None,
        tool_calls=[calls[index] for index in sorted(calls)],
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish)])



def _collect_native_stream(
    stream: Any, run: Any
) -> Tuple[List[Any], Optional[str], Optional[Dict[str, Any]]]:
    """Consume one native agent stream inline on the caller thread.

    供应商块按原样收集（dict 形态，不复制进第二套响应模型）；聚合交给
    按 index 聚合交错工具分片和推理文本，保留供应商用量。
    合并（按 index 处理交错分片）、reasoning_content 原样拼接与最终工具
    JSON 校验。本层只额外观察终结证据（finish_reason）与供应商实际用量
    （顶层 usage 尾帧，最后值生效）。

    流内停止由共享泵轮询抛出：owning run 停止保持既有
    :class:`ResearchStopped` 回退语义（边界把停止转成部分交付/传输错误时
    在此收敛回来）；请求级停止（``stream_stop``）与结构化部分交付原样
    上抛——重试决策属于 :meth:`LLMToolAdapter.call_completion`。
    """
    chunks: List[Any] = []
    finish: Optional[str] = None
    raw_usage: Optional[Dict[str, Any]] = None
    try:
        for chunk in stream:
            chunks.append(chunk)
            if not isinstance(chunk, Mapping):
                continue
            usage = chunk.get("usage")
            if isinstance(usage, Mapping):
                raw_usage = dict(usage)
            choices = chunk.get("choices") or []
            if choices and isinstance(choices[0], Mapping):
                chunk_finish = choices[0].get("finish_reason")
                if chunk_finish:
                    finish = str(chunk_finish)
    except Exception as exc:
        if isinstance(exc, ResearchStopped):
            raise
        if run is not None and run.stop_reason:
            # 名额已由 _LimitedStream.__next__ 的分类收尾归还；停止事实
            # 保持既有 ResearchStopped 契约，不被传输错误文案遮蔽。
            raise ResearchStopped(
                run.reason_text, stop_reason=run.stop_reason or "report_budget"
            ) from None
        raise
    return chunks, finish, raw_usage


def _meaningful_stream_delivery(stream: Any) -> bool:
    """已交付文本字符或工具 delta（与传输边界 ``_finalize_stop`` 同一规则）。

    ``stream`` 是共享边界返回的流包装；交付事实经 ``__getattr__`` 委托到
    原生迭代器，非原生包装一律按零交付处理（保持可回退）。
    """
    return (
        int(getattr(stream, "delivered_chars", 0) or 0) > 0
        or bool(getattr(stream, "delivered_tool_calls", False))
    )


class LLMToolAdapter:
    """Native Chat Completions adapter for tool and text rounds."""

    def __init__(self, config=None):
        config = config or get_config()
        self._config = config
        self._native_plan_labels_seen: set[str] = set()
        # 请求级在途流停止探针（问股 SSE 断连收尾用）；默认 None。
        self._stream_stop_check: Any = None

    def bind_stream_stop_check(self, check: Any) -> None:
        """Bind a request-scoped stop probe for in-flight streams.

        问股 SSE 端点在生成器关闭（客户端断开）时置位共享标志并绑定到此
        适配器实例；探针经 :func:`stream_stop_probe_scope` 绑定到派发边界
        （原生与 LiteLLM 路径共用）：原生流在共享泵的有界取块轮询上及时
        收尾——物理连接关闭、名额归还、不产生任何回退出站；两条路径的
        准入排队轮询读同一停止事实——排队等待期间断开的请求同样零出站
        及时终局。探针同时在模型回退循环的每个别名派发前核对：请求已关闭
        时，即使下一个配置的是 LiteLLM 协议别名也不得再出站。只作用于本次
        请求新建的适配器实例，不进入全局状态。
        """
        self._stream_stop_check = check

    def _request_stop_requested(self) -> bool:
        """请求级停止探针当前是否触发（owning 客户端已关闭）。"""
        check = self._stream_stop_check
        return bool(check()) if callable(check) else False

    @property
    def is_available(self) -> bool:
        return bool(get_effective_agent_primary_model(self._config))

    @property
    def primary_provider(self) -> str:
        """Provider name extracted from litellm_model prefix."""
        model = get_effective_agent_primary_model(self._config)
        if "/" in model:
            return model.split("/")[0]
        return model or "none"

    # ============================================================
    # Unified call
    # ============================================================

    def call_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[dict[str, Any]],
        provider: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> LLMResponse:
        """Send messages + tool declarations to LLM, return normalized response.

        Args:
            messages: Conversation history in provider-neutral format:
                      [{"role": "system"/"user"/"assistant"/"tool", "content": ...}, ...]
            tools: OpenAI-format tool declarations.
            provider: Ignored (kept for backward compatibility).

        Returns:
            LLMResponse with either content (final answer) or tool_calls.
        """
        return self.call_completion(
            messages, tools=tools, provider=provider, timeout=timeout,
        )

    def call_text(
        self,
        messages: List[Dict[str, Any]],
        *,
        provider: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        propagate_program_errors: bool = False,
    ) -> LLMResponse:
        """Send a text-only completion through the shared routing stack."""
        return self.call_completion(
            messages,
            tools=None,
            provider=provider,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            propagate_program_errors=propagate_program_errors,
        )

    def call_completion(
        self,
        messages: List[Dict[str, Any]],
        *,
        tools: Optional[List[dict[str, Any]]] = None,
        provider: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        propagate_program_errors: bool = False,
    ) -> LLMResponse:
        """Shared completion path for both tool and text-only calls.

        ``propagate_program_errors``（默认 False，保持全部既有消费者行为不变）：
        为 True 时，fallback 循环内出现的 ``TypeError``/``AssertionError`` 不再
        被吞成 ``provider="error"`` 响应，而是原样 re-raise——调用方（如板块
        研判）必须显式区分「已识别模型/传输失败」与「程序契约错误」，后者不得
        伪装成数据缺失或模型失败。真实 SDK（LiteLLM）会把 httpx 终端程序错误
        包装成 InternalServerError 等远端异常：此时对真实异常对象链（``__cause__``
        /``__context__``/``original_exception``，有界环安全遍历）定位底层
        TypeError/AssertionError 对象并 re-raise 原对象；只查对象不匹配错误
        文本（远端消息提到 TypeError 不误判）。仅改本地异常边界；该标志不进入
        任何 SDK kwargs。
        """
        config = self._config
        models_to_try = get_effective_agent_models_to_try(config)
        if not models_to_try:
            error_msg = (
                "No LLM configured. Please set LITELLM_MODEL, LLM_CHANNELS, "
                "or provider API keys before using Agent."
            )
            logger.error(error_msg)
            return LLMResponse(content=error_msg, provider="error")
        started_at = time.monotonic()

        last_error: Optional[Exception] = None
        hit_rate_limit = False
        for idx, model in enumerate(models_to_try):
            if self._request_stop_requested():
                # 请求级停止跨别名生效：绑定探针的请求（问股 SSE 客户端断
                # 开）在任何后续配置模型——包括 LiteLLM 协议的备用别名——
                # 上不得再产生任何物理出站；重试与退避同样被拦下。
                logger.info(
                    "Agent LLM stream stop requested before %s; ending call "
                    "without further dispatch",
                    model,
                )
                last_error = NativeStreamStopRequested(
                    "native stream stop requested by the owning request"
                )
                break
            remaining_timeout = timeout
            if timeout is not None:
                remaining_timeout = max(
                    0.0, float(timeout) - (time.monotonic() - started_at)
                )
                if remaining_timeout <= 0:
                    last_error = TimeoutError(
                        f"LLM completion timed out before trying fallback model {model}"
                    )
                    break
            try:
                return self._call_litellm_model(
                    messages,
                    tools or [],
                    model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=remaining_timeout,
                )
            except Exception as e:
                if propagate_program_errors:
                    # Opt-in（默认 False）：SDK 包装链上的真实程序契约错误
                    # （TypeError/AssertionError 对象，含 LiteLLM
                    # InternalServerError 等远端异常壳内经 __cause__/
                    # __context__/original_exception 保留的底层对象）保留
                    # 原样身份上抛，不进入「All LLM models failed」聚合，
                    # 不伪装 provider=error。仅查真实异常对象链（不匹配
                    # 错误文本）；链上无真实对象（真远端失败）走既有分支。
                    underlying = _find_program_error(e)
                    if underlying is not None:
                        raise underlying from e
                if getattr(e, "partial_delivery", False):
                    # 原生边界的结构化部分交付：本轮已产生有意义内容（文本
                    # 或工具 delta）后中断。跨部署/跨模型回退会把已交付回合
                    # 当可重放——绝不继续回退，整个调用以失败终局；账本由
                    # 边界保持截断事实，已交付 delta 不会被解析执行。
                    logger.error(
                        "Agent LLM partial delivery on %s; ending call without "
                        "fallback to avoid replaying delivered output: %s",
                        model,
                        e,
                    )
                    last_error = e
                    break
                if getattr(e, "stream_stop", False):
                    # 请求级停止（问股 SSE 客户端断开）：物理流已收尾关闭，
                    # 请求方已不存在——任何后续出站都毫无意义，立即终局。
                    logger.info(
                        "Agent LLM stream stop requested on %s; ending call "
                        "without fallback",
                        model,
                    )
                    last_error = e
                    break
                if isinstance(e, NativeRateLimitError):
                    logger.warning("Agent LLM rate-limited on %s: %s", model, e)
                    last_error = e
                    hit_rate_limit = True
                    if queue_quota_backup(config, models_to_try, idx):
                        continue

                    # Avoid blind backoff across different providers; cross-provider
                    # fallback usually means different accounts/rate-limit buckets.
                    should_backoff = (
                        idx + 1 < len(models_to_try)
                        and self._get_model_provider(model) == self._get_model_provider(models_to_try[idx + 1])
                    )
                    if should_backoff:
                        backoff_sleep = min(2.0, (time.monotonic() - started_at) * 0.1 + 0.5)
                        if timeout is not None:
                            remaining_timeout = max(
                                0.0, float(timeout) - (time.monotonic() - started_at)
                            )
                            if remaining_timeout > 0:
                                time.sleep(min(backoff_sleep, remaining_timeout))
                        else:
                            time.sleep(backoff_sleep)
                    continue
                logger.warning(
                    "Agent LLM call failed with %s: %s",
                    model, str(e) or type(e).__name__,
                )
                last_error = e
                continue

        suffix = " (rate-limit encountered during fallback)" if hit_rate_limit else ""
        # A bare asyncio.wait_for expiry raises TimeoutError whose str() is
        # empty; keep the type name visible so timeout stays recognisable at
        # every downstream text boundary. Non-empty messages pass unchanged.
        last_error_text = str(last_error) or type(last_error).__name__
        if getattr(last_error, "timeout_phase", "") and "timeout" not in last_error_text.lower():
            last_error_text = f"timeout: {last_error_text}"
        error_msg = f"All LLM models failed{suffix}. Last error: {last_error_text}"
        logger.error(error_msg)
        return LLMResponse(content=error_msg, provider="error")

    @staticmethod
    def _get_model_provider(model: str) -> str:
        """Return LiteLLM provider namespace for model fallback grouping."""
        if "/" in model:
            return model.split("/", 1)[0]
        return "openai"

    def _call_litellm_model(
        self,
        messages: List[Dict[str, Any]],
        tools: List[dict[str, Any]],
        model: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> LLMResponse:
        """Call a configured model with OpenAI-format messages and tools."""
        openai_messages = self._convert_messages(messages, target_model=model)

        # Use short model name (without provider prefix) for thinking model lookup
        model_short = model.split("/")[-1] if "/" in model else model
        extra = get_thinking_extra_body(model_short)

        call_kwargs: Dict[str, Any] = {
            "model": model,
            "messages": openai_messages,
            # One streamed upstream response for Router, direct and fallback
            # calls alike; aggregated below into the original full-response
            # contract before the existing parser runs.
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if max_tokens is not None:
            call_kwargs["max_tokens"] = max_tokens
        if timeout is not None:
            call_kwargs["timeout"] = timeout
            call_kwargs["_agent_call_budget"] = True

        if extra:
            call_kwargs["extra_body"] = extra

        if tools:
            call_kwargs["tools"] = tools

        config = model_attempt_config(self._config, model)
        recovery_model_list = config.llm_model_list
        wire_models = resolve_fallback_litellm_wire_models(model, recovery_model_list)
        call_kwargs = apply_minimax_reasoning_params(
            call_kwargs,
            wire_models,
            self._config.minimax_reasoning_effort,
        )
        call_kwargs = apply_litellm_generation_params(
            call_kwargs,
            model,
            self._get_temperature() if temperature is None else temperature,
            model_list=recovery_model_list,
        )
        native_plan = resolve_opted_in_native_plan(
            model, config, labels_seen=self._native_plan_labels_seen
        )
        # 请求级停止探针绑定到派发边界（原生与 LiteLLM 共用同一绑定，typed
        # 且 scoped）：准入排队的轮询切片与传输收尾读同一停止事实——排队等
        # 待期间断开的请求零出站及时终局；未绑定探针（普通报告/渠道测试）
        # 行为不变。
        with stream_stop_probe_scope(
            self._stream_stop_check if callable(self._stream_stop_check) else None
        ):
            if native_plan is not None:
                try:
                    return self._native_call_round(
                        native_plan,
                        call_kwargs,
                        openai_messages,
                        model=model,
                        model_list=recovery_model_list,
                    )
                except Exception as e:
                    # 传输已终结（attempt 由边界收尾）；解析失败是其终态。
                    _refine_parse_error(e)
                    raise
            raise ValueError(f"No supported native deployment for {model}")

    def _native_call_round(
        self,
        native_plan: Any,
        call_kwargs: Dict[str, Any],
        messages: List[Dict[str, Any]],
        *,
        model: str,
        model_list: Optional[List[Dict[str, Any]]],
    ) -> LLMResponse:
        """Run one agent round over the shared native transport boundary.

        准入与逐请求审计在边界内部完成（每个物理请求恰好一条事实；排队
        等待受剩余预算约束，请求级停止与运行取消零出站）。流在调用方线程
        内联消费：``_PumpedByteStream.chunks`` 的取块轮询自带停止核对、
        阶段窗口与共享单调预算，不另起监视线程。运行取消保持既有
        ResearchStopped 语义；已交付内容后中断抛结构化
        :class:`NativePartialDeliveryError`（调用方不得回退重放，由
        :meth:`call_completion` 终局）；纯元数据帧后的失败按剩余预算走
        既有部署/模型回退。参数恢复沿用共享的单次恢复机制。

        与 legacy ``_streamed_completion`` 同一阶段窗口语义：header+首帧
        共享 ``llm_stream_first_chunk_timeout`` 一个窗口，其后逐读受
        ``llm_stream_idle_chunk_timeout`` 约束，均随调用注入共享原生边界。

        返回值与 litellm 聚合路径同一解析契约（:meth:`_parse_litellm_response`）。
        """
        run = current_research.get()
        # 阶段窗口与派发共用同一 adapter Config 快照（不读全局 get_config）。
        windows = (
            float(self._config.llm_stream_first_chunk_timeout),
            float(self._config.llm_stream_idle_chunk_timeout),
        )
        # 逐部署独立消费在派发方调用线程内完成（dispatch 循环边界）：失败
        # 部署的纯元数据帧不进入下一部署的消费结果。流引用经 box 供胜者
        # 交付事实与部分交付终局构造读取（与 _streamed_completion 的
        # attempt_box 同一模式）。
        stream_box: Dict[str, Any] = {}

        def _dispatch(kwargs: Dict[str, Any]) -> Any:
            def _consume(stream: Any) -> Any:
                stream_box["stream"] = stream
                chunks, finish, raw_usage = _collect_native_stream(stream, run)
                if (
                    finish is None
                    and not bool(getattr(stream, "terminal_seen", True))
                    and not _meaningful_stream_delivery(stream)
                ):
                    # 纯元数据流干净结束（无终结帧、零交付）：交还 dispatch
                    # 部署推进——失败部署的元数据帧不进入下一部署的消费结果；
                    # [DONE] 已到但无 finish 的零交付流不在此推进，保持既有
                    # 终结证据回退语义。
                    raise NativeStreamIncompleteError(
                        "native stream ended without terminal frame",
                        failoverable=True,
                    )
                return chunks, finish, raw_usage

            return dispatch_native_plan(
                native_plan,
                kwargs,
                stream_windows=windows,
                stream_consumer=_consume,
            )

        collected = call_litellm_with_param_recovery(
            _dispatch,
            model=model,
            call_kwargs=call_kwargs,
            model_list=model_list,
            logger=logger,
            log_label="[NativeTransport]",
        )
        chunks, finish, raw_usage = collected
        winner_stream = stream_box.get("stream")
        try:
            if finish is None:
                # 与 litellm 路径同一终结证据规则：未见供应商 finish 的流不是
                # 成功响应（attempt 终态由边界裁定为截断/取消）。
                error = ValueError("model stream ended without finish evidence")
                _refine_parse_error(error)
                raise error
            aggregated = _aggregate_stream(chunks, finish)
            if aggregated is None or not getattr(aggregated, "choices", None):
                error = ValueError("model stream produced no aggregated response")
                _refine_parse_error(error)
                raise error
            return self._parse_litellm_response(
                aggregated,
                model,
                messages,
                model_list=model_list,
                stream_raw_usage=raw_usage,
            )
        except Exception as exc:
            if getattr(exc, "partial_delivery", False):
                raise
            if not _meaningful_stream_delivery(winner_stream):
                # 纯元数据流（零内容、零工具 delta）：照旧允许按剩余预算
                # 回退，已交付事实不构成重放风险。
                raise
            # 已交付有意义内容（文本或工具 delta）而终态不可重放（[DONE] 无
            # 供应商 finish、或终结后聚合/解析失败）：跨部署/跨模型回退会把
            # 已交付回合当可重放——转成结构化部分交付终局，调用方零回退、
            # 零执行已交付 delta。
            _refine_parse_error(exc)
            delivered_chars = int(getattr(winner_stream, "delivered_chars", 0) or 0)
            delivered_tool_calls = bool(
                getattr(winner_stream, "delivered_tool_calls", False)
            )
            if finish is None:
                cause = (
                    "done_without_finish"
                    if getattr(winner_stream, "terminal_seen", False)
                    else "eof_without_terminal"
                )
                detail = "provider finish evidence missing"
            else:
                cause = "invalid_payload"
                detail = "aggregated payload failed validation"
            raise NativePartialDeliveryError(
                "native stream delivered "
                f"{delivered_chars} chars"
                + (" with tool deltas" if delivered_tool_calls else "")
                + f" but reached no replayable terminal state ({detail}); "
                "ending without fallback",
                delivered_chars=delivered_chars,
                delivered_tool_calls=delivered_tool_calls,
                cause=cause,
            ) from exc

    def _get_temperature(self) -> float:
        """Return the raw configured temperature before per-model normalization."""
        return float(self._config.llm_temperature)

    def _convert_messages(
        self,
        messages: List[Dict[str, Any]],
        *,
        target_model: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Convert internal message format to OpenAI-compatible format for the model endpoint."""
        openai_messages: List[Dict[str, Any]] = []
        target_provider = self._trace_provider_for_target(target_model)
        for msg in messages:
            trace_matches_target = _message_trace_matches_target(
                msg,
                target_model,
                target_provider=target_provider,
            )
            if not trace_matches_target:
                continue
            if msg["role"] == "tool":
                openai_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg.get("tool_call_id", ""),
                        "content": msg["content"]
                        if isinstance(msg["content"], str)
                        else json.dumps(msg["content"]),
                    }
                )
            elif msg["role"] == "assistant" and msg.get("tool_calls"):
                openai_tc = []
                for tc in msg["tool_calls"]:
                    tc_dict: Dict[str, Any] = {
                        "id": tc.get("id", str(uuid.uuid4())[:8]),
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc["arguments"]),
                        },
                    }
                    provider_specific_fields = dict(
                        tc.get("provider_specific_fields") or {}
                    )
                    sig = tc.get("thought_signature")
                    if sig is not None:
                        provider_specific_fields.setdefault("thought_signature", sig)
                    if provider_specific_fields:
                        tc_dict["provider_specific_fields"] = provider_specific_fields
                    openai_tc.append(tc_dict)
                content = (
                    msg.get("provider_blocks")
                    if msg.get("provider_blocks")
                    else msg.get("content")
                )
                openai_msg: Dict[str, Any] = {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": openai_tc,
                }
                if msg.get("reasoning_content") is not None:
                    openai_msg["reasoning_content"] = msg["reasoning_content"]
                openai_messages.append(openai_msg)
            else:
                openai_messages.append(
                    {
                        "role": msg["role"],
                        "content": msg["content"],
                    }
                )
        return openai_messages

    def _trace_provider_for_target(self, target_model: Optional[str]) -> str:
        if not target_model:
            return ""
        model_list = getattr(getattr(self, "_config", None), "llm_model_list", []) or []
        return resolved_provider_namespace(target_model, model_list)

    def _parse_litellm_response(
        self,
        response: Any,
        model: str,
        messages: Optional[List[Dict[str, Any]]] = None,
        *,
        model_list: Optional[List[Dict[str, Any]]] = None,
        stream_raw_usage: Any = _NON_STREAM_USAGE,
    ) -> LLMResponse:
        """Parse an OpenAI-compatible response into LLMResponse."""
        choice = response.choices[0]
        tool_calls: List[ToolCall] = []

        provider_blocks, provider_text = _extract_provider_blocks(choice)

        # Handle MiniMax-specific content_blocks format
        # MiniMax-M3 may return content_blocks at choice level or inside message
        # Check both possible locations for content_blocks to ensure consistency
        # Concatenate ALL text blocks to avoid truncating multi-block responses
        text_content = choice.message.content
        if isinstance(text_content, list):
            text_content = provider_text
        if text_content is None:
            text_content = provider_text

        # DeepSeek/Qwen thinking mode; not in standard OpenAI type, accessed via getattr
        reasoning_content = getattr(choice.message, "reasoning_content", None)

        if choice.message.tool_calls:
            for tc in choice.message.tool_calls:
                # Tool calls are only executable once the arguments form a
                # complete JSON object. A truncated or non-object payload is
                # a parse failure of the whole response — never a call with
                # guessed arguments, and never a silent `{"raw": ...}` pass.
                raw_arguments = tc.function.arguments or ""
                if raw_arguments.strip():
                    try:
                        args: Dict[str, Any] = json.loads(raw_arguments)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            f"model returned malformed tool arguments for "
                            f"{tc.function.name!r}: not valid JSON"
                        ) from exc
                    if not isinstance(args, dict):
                        raise ValueError(
                            f"model returned malformed tool arguments for "
                            f"{tc.function.name!r}: expected a JSON object"
                        )
                else:
                    args = {}

                provider_specific_fields = _provider_specific_fields_from(
                    getattr(tc, "provider_specific_fields", None)
                )
                provider_specific_fields.update(
                    _provider_specific_fields_from(
                        getattr(tc.function, "provider_specific_fields", None)
                    )
                )
                sig = provider_specific_fields.get("thought_signature")
                if sig is None:
                    sig = getattr(tc, "thought_signature", None)

                tool_calls.append(
                    ToolCall(
                        id=tc.id,
                        name=tc.function.name,
                        arguments=args,
                        thought_signature=sig,
                        provider_specific_fields=provider_specific_fields,
                    )
                )

        usage_model_list = (
            model_list
            if model_list is not None
            else getattr(getattr(self, "_config", None), "llm_model_list", []) or []
        )
        usage_model, provider_name = resolved_model_provider_identity(
            model, usage_model_list
        )
        if stream_raw_usage is _NON_STREAM_USAGE:
            usage_payload = extract_usage_payload(response)
        else:
            # Streamed responses: only the usage keys observed on the raw
            # provider chunks count. LiteLLM fills an aggregated stream
            # response with synthesized estimates when the provider sent no
            # tail, and those must never pass as provider actuals — absent
            # provider usage stays unknown.
            usage_payload = stream_raw_usage or None
        if usage_payload:
            usage = normalize_litellm_usage(
                usage_payload,
                model=usage_model or model,
                provider=provider_name,
            )
            usage = attach_message_hmacs(usage, messages)
        else:
            usage = {}
        return LLMResponse(
            content=text_content,
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
            provider_blocks=provider_blocks,
            usage=usage,
            provider=provider_name,
            model=model,
            raw=response,
            finish_reason=getattr(choice, "finish_reason", None),
        )
