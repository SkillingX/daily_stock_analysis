# -*- coding: utf-8 -*-
"""
Shared runner — extracted LLM + tool execution loop.

Provides ``run_agent_loop``, the single authoritative implementation of the
ReAct execute-loop that was previously inlined inside ``AgentExecutor._run_loop``.
All current and future agents should delegate to this runner instead of
re-implementing the loop themselves.

Design goals:
- Keep the same observable behaviour as the original ``_run_loop``
- Accept pluggable callbacks for progress, message history, and result handling
- Remain stateless — all mutable state lives in the caller
"""

from __future__ import annotations

import json
import hmac
import secrets
import logging
import re
import time
import contextvars
from concurrent.futures import (
    ThreadPoolExecutor,
    TimeoutError as FuturesTimeoutError,
    as_completed,
)
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, TypedDict

from src.agent.llm_adapter import LLMToolAdapter, ToolCall
from src.agent.tools.registry import ToolRegistry, classify_tool_result
from src.agent.stock_scope import StockScope
from src.llm.attempt import ENTRY_AGENT, attempt_scope, attempt_stock_code

logger = logging.getLogger(__name__)

# Allow the first step even on short budgets. Later rounds need time for a useful reply.
MIN_STEP_BUDGET_S = 8.0


class _ToolExecutionResult(TypedDict):
    tc: ToolCall
    result_str: str


# Tool name → friendly label for progress messages
_THINKING_TOOL_LABELS: Dict[str, str] = {
    "get_realtime_quote": "行情获取",
    "get_daily_history": "K线数据获取",
    "analyze_trend": "技术指标分析",
    "search_stock_news": "新闻搜索",
    "search_comprehensive_intel": "综合情报搜索",
    "get_market_indices": "市场概览获取",
    "get_sector_rankings": "行业板块分析",
    "get_analysis_context": "历史分析上下文",
    "get_stock_info": "基本信息获取",
    "analyze_pattern": "K线形态识别",
    "get_volume_analysis": "量能分析",
    "calculate_ma": "均线计算",
    "get_skill_backtest_summary": "技能回测概览",
    "get_strategy_backtest_summary": "策略回测概览",
    "get_stock_backtest_summary": "个股回测数据",
}


# ============================================================
# RunLoopResult — the output of one run_agent_loop invocation
# ============================================================


@dataclass
class RunLoopResult:
    """Output produced by :func:`run_agent_loop`."""

    success: bool = False
    content: str = ""
    tool_calls_log: List[Dict[str, Any]] = field(default_factory=list)
    total_steps: int = 0
    total_tokens: int = 0
    provider: str = ""
    models_used: List[str] = field(default_factory=list)
    error: Optional[str] = None
    # Raw messages list at the end of the loop (callers may want to persist)
    messages: List[Dict[str, Any]] = field(default_factory=list)
    # [v3] Structured deep dive data from v3 tool calls (populated at loop end)
    deep_dive_obj: Optional[Dict[str, Any]] = None

    @property
    def model(self) -> str:
        """Comma-separated de-duplicated model names used during the run."""
        return ", ".join(dict.fromkeys(m for m in self.models_used if m))


# ============================================================
# Helpers
# ============================================================


def serialize_tool_result(result: Any) -> str:
    """Serialize a tool result to a JSON string consumable by an LLM."""
    if result is None:
        return json.dumps({"result": None})
    if isinstance(result, str):
        return result
    if isinstance(result, (dict, list)):
        try:
            return json.dumps(result, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(result)
    if hasattr(result, "__dict__"):
        try:
            d = {k: v for k, v in result.__dict__.items() if not k.startswith("_")}
            return json.dumps(d, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(result)
    return str(result)


_SAFE_TERMINAL_CODE = re.compile(r"^[a-z0-9_]{2,48}$")

# 预算停止的模型侧固定错误码（_stopped_tool_outcome 产出；终态文案按同一
# 常量区分「报告预算停止」与「工具等待超时」，两类都呈 timeout 终态）。
_RESEARCH_BUDGET_STOP_ERROR = "Research budget exhausted"


def _tool_terminal_message(status: str, result: Any) -> str:
    """公共终态文案：固定安全短语 + 白名单稳定类别码（issue #174 复审）。

    供应商/生产者的自由错误文本、异常串、原始输入一律不进入 SSE 事件与
    恢复摘要——此前复制 ``error`` 再 sanitize 的方案漏掉 api_key 等形态。
    内部模型侧 result 与 tool_calls_log 不受影响。停止终态（``cancelled``
    与预算停止的 ``timeout``）给固定停止短语，与停止路径的 reason_text
    同源；纯工具等待超时给工具超时固定文案；``failed`` 组合稳定类别码
    （snake_case 白名单形态，如 #173 的 ``error_category`` 与 guard 的
    ``stock_scope_violation``）。
    """
    if status == "cancelled":
        return "用户已取消本次研究"
    if status == "timeout":
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except (TypeError, ValueError):
                result = None
        if isinstance(result, dict) and result.get("error") == _RESEARCH_BUDGET_STOP_ERROR:
            return "报告总时间预算已用完"
        return "工具执行超时"
    if status != "failed":
        return ""
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (TypeError, ValueError):
            result = None
    if isinstance(result, dict):
        for key in ("error_category", "error"):
            value = result.get(key)
            if isinstance(value, str) and _SAFE_TERMINAL_CODE.fullmatch(value):
                return f"工具执行失败（{value}）"
    return "工具执行失败"


def _stopped_tool_outcome(stopped_exc: Any) -> tuple[str, str, str]:
    """一个因取消/预算停止而未完成的调用的终态三元组（issue #174）。

    返回 ``(result_str, status, message)``：用户取消 → ``cancelled``；报告
    预算截止 → ``timeout``（模型侧文案与既有预算分支一致）。可读原因取自
    异常文本（``ResearchStopped(reason_text)``）。
    """
    from src.core.research_run import current_research

    # 异常自带的结构化原因优先（专项独立作用域内 current_research 已清除，
    # 父取消经 parent_check 抛出）；无标注时回退 run 状态/既有 report_budget。
    exc_reason = getattr(stopped_exc, "stop_reason", None)
    run = current_research.get()
    stop_kind = (
        exc_reason
        or (run.stop_reason if run is not None else None)
        or "report_budget"
    )
    cancelled_stop = stop_kind == "cancelled"
    status = "cancelled" if cancelled_stop else "timeout"
    reason_text = str(stopped_exc) or (
        "用户已取消本次研究" if cancelled_stop else "报告总时间预算已用完"
    )
    result_str = json.dumps(
        {"error": reason_text, "cancelled": True}
        if cancelled_stop
        else {"error": _RESEARCH_BUDGET_STOP_ERROR, "timeout": True}
    )
    return result_str, status, reason_text


def _normalize_tool_stock_code(value: Any) -> Any:
    """Canonicalize stock code arguments so equivalent HK variants share one cache key."""
    if not isinstance(value, str):
        return value

    text = value.strip().upper()
    if not text:
        return text

    if text.endswith(".HK"):
        base = text[:-3]
        if base.isdigit() and 1 <= len(base) <= 5:
            return f"HK{base.zfill(5)}"

    if text.startswith("HK"):
        base = text[2:]
        if base.isdigit() and 1 <= len(base) <= 5:
            return f"HK{base.zfill(5)}"

    if text.isdigit() and len(text) == 5:
        return f"HK{text}"

    try:
        from data_provider.base import canonical_stock_code, normalize_stock_code

        return canonical_stock_code(normalize_stock_code(text))
    except Exception:
        return text


def _build_tool_cache_key(tool_name: str, arguments: Dict[str, Any]) -> Optional[str]:
    """Build a stable cache key for tool calls with normalized stock-code arguments."""
    if not isinstance(arguments, dict):
        return None

    normalized_args: Dict[str, Any] = {}
    for key, value in arguments.items():
        if key == "stock_code":
            normalized_args[key] = _normalize_tool_stock_code(value)
        else:
            normalized_args[key] = value

    try:
        payload = json.dumps(
            normalized_args, ensure_ascii=False, sort_keys=True, default=str
        )
    except (TypeError, ValueError):
        return None
    return f"{tool_name}:{payload}"


def _is_non_retriable_tool_result(result: Any) -> bool:
    """Return True when a tool result explicitly tells the agent not to retry."""
    return (
        isinstance(result, dict)
        and bool(result.get("error"))
        and result.get("retriable") is False
    )


def _is_stock_scoped_tool(tool_registry: ToolRegistry, tool_name: str) -> bool:
    tool_def = tool_registry.resolve(tool_name)
    if tool_def is None:
        return False
    return any(param.name == "stock_code" for param in tool_def.parameters)


def _normalize_guard_stock_code(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    raw = value if isinstance(value, str) else str(value)
    normalized = _normalize_tool_stock_code(raw)
    return normalized if isinstance(normalized, str) else str(normalized)


def _guard_tool_stock_scope(
    tool_registry: ToolRegistry,
    tool_name: str,
    arguments: Dict[str, Any],
    stock_scope: Optional[StockScope],
) -> Optional[Dict[str, Any]]:
    if stock_scope is None or not isinstance(arguments, dict):
        return None
    if not _is_stock_scoped_tool(tool_registry, tool_name):
        return None
    if "stock_code" not in arguments:
        return None

    requested = _normalize_guard_stock_code(arguments.get("stock_code"))

    expected = _normalize_guard_stock_code(stock_scope.expected_stock_code)
    allowed = {
        normalized
        for code in stock_scope.allowed_stock_codes
        for normalized in [_normalize_guard_stock_code(code)]
        if normalized
    }
    if requested and (requested == expected or requested in allowed):
        return None

    return {
        "error": "stock_scope_violation",
        "expected_stock_code": expected,
        "requested_stock_code": requested,
        "allowed_stock_codes": sorted(allowed),
        "retriable": False,
    }


def parse_dashboard_json(content: str) -> Optional[Dict[str, Any]]:
    """Extract and parse a Decision Dashboard JSON from agent text.

    Tries multiple strategies:
    1. Markdown code blocks (```json ... ```)
    2. Raw JSON parse
    3. ``json_repair`` library
    4. Brace-delimited substring
    """
    if not content:
        return None

    from json_repair import repair_json

    # Strategy 1: markdown code blocks
    json_blocks = re.findall(r"```(?:json)?\s*\n?(.*?)\n?```", content, re.DOTALL)
    if json_blocks:
        for block in json_blocks:
            parsed = _try_parse_json(block)
            if parsed is not None:
                return parsed
            parsed = _try_repair_json(block, repair_json)
            if parsed is not None:
                return parsed

    # Strategy 2: raw parse
    parsed = _try_parse_json(content)
    if parsed is not None:
        return parsed

    # Strategy 3: json_repair on full content
    parsed = _try_repair_json(content, repair_json)
    if parsed is not None:
        return parsed

    # Strategy 4: brace-delimited
    brace_start = content.find("{")
    brace_end = content.rfind("}")
    if brace_start >= 0 and brace_end > brace_start:
        candidate = content[brace_start : brace_end + 1]
        parsed = _try_parse_json(candidate)
        if parsed is not None:
            return parsed
        parsed = _try_repair_json(candidate, repair_json)
        if parsed is not None:
            return parsed

    logger.warning("Failed to parse dashboard JSON from agent response")
    return None


def try_parse_json(text: str) -> Optional[Dict[str, Any]]:
    """Best-effort JSON dict extraction from LLM text.

    Handles:
    1. Direct JSON parse
    2. Markdown code fences (```json ... ```)
    3. Brace-delimited substring
    4. ``json_repair`` fallback for slightly malformed JSON

    This is the shared utility that all agent ``post_process`` methods
    should use instead of duplicating the same logic.
    """
    if not text:
        return None

    candidates: List[str] = []
    cleaned = text.strip()
    if cleaned:
        candidates.append(cleaned)

    if cleaned.startswith("```"):
        unfenced = re.sub(r"^```(?:json)?\s*", "", cleaned)
        unfenced = re.sub(r"\s*```$", "", unfenced)
        if unfenced:
            candidates.append(unfenced.strip())

    fenced_blocks = re.findall(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
    for block in fenced_blocks:
        block = block.strip()
        if block:
            candidates.append(block)

    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        snippet = text[start : end + 1].strip()
        if snippet:
            candidates.append(snippet)

    seen: set[str] = set()
    unique_candidates: List[str] = []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            unique_candidates.append(candidate)

    for candidate in unique_candidates:
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            continue

    try:
        from json_repair import repair_json
    except Exception:
        repair_json = None  # type: ignore[assignment]

    if repair_json is not None:
        for candidate in unique_candidates:
            repaired = _try_repair_json(candidate, repair_json)
            if repaired is not None:
                return repaired

    return None


# Keep private alias used internally by parse_dashboard_json
_try_parse_json = try_parse_json


def _try_repair_json(
    text: str, repair_fn: Callable[..., Any]
) -> Optional[Dict[str, Any]]:
    try:
        repaired = repair_fn(text)
        obj = json.loads(repaired)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _remaining_timeout_seconds(
    start_time: float,
    max_wall_clock_seconds: Optional[float],
) -> Optional[float]:
    """Return remaining wall-clock budget in seconds, or None when disabled."""
    if max_wall_clock_seconds is None or max_wall_clock_seconds <= 0:
        return None
    return max(0.0, float(max_wall_clock_seconds) - (time.monotonic() - start_time))


def _build_timeout_result(
    *,
    start_time: float,
    max_wall_clock_seconds: float,
    step: int,
    tool_calls_log: List[Dict[str, Any]],
    total_tokens: int,
    provider_used: str,
    models_used: List[str],
    messages: List[Dict[str, Any]],
) -> RunLoopResult:
    elapsed = time.monotonic() - start_time
    return RunLoopResult(
        success=False,
        content="",
        tool_calls_log=tool_calls_log,
        total_steps=step,
        total_tokens=total_tokens,
        provider=provider_used,
        models_used=models_used,
        error=f"Agent timed out after {elapsed:.2f}s (limit: {max_wall_clock_seconds:.2f}s)",
        messages=messages,
    )


def _build_budget_guard_result(
    *,
    start_time: float,
    step: int,
    tool_calls_log: List[Dict[str, Any]],
    total_tokens: int,
    provider_used: str,
    models_used: List[str],
    messages: List[Dict[str, Any]],
    remaining_timeout_s: float,
    min_step_budget_s: float,
) -> RunLoopResult:
    elapsed = time.monotonic() - start_time
    return RunLoopResult(
        success=False,
        content="",
        tool_calls_log=tool_calls_log,
        total_steps=step,
        total_tokens=total_tokens,
        provider=provider_used,
        models_used=models_used,
        error=(
            "Agent step skipped due to insufficient budget: "
            f"{remaining_timeout_s:.2f}s remaining, minimum {min_step_budget_s:.1f}s required"
        ),
        messages=messages,
    )


# ============================================================
# [v3] Deep dive collection helpers
# ============================================================


def matches_report_stock(payload: dict[str, Any], ticker: str) -> bool:
    """比较标的的工具结果不能作为本股供应链结构化数据。"""
    from src.services.stock_code_utils import supply_chain_identity

    expected = supply_chain_identity(ticker)
    return bool(expected and isinstance(payload, dict) and all(
        not payload.get(key) or supply_chain_identity(str(payload[key])) == expected
        for key in ("ticker", "stock_code")
    ))


# ============================================================
# Core loop
# ============================================================


def run_agent_loop(
    *,
    messages: List[Dict[str, Any]],
    tool_registry: ToolRegistry,
    llm_adapter: LLMToolAdapter,
    max_steps: int = 10,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    thinking_labels: Optional[Dict[str, str]] = None,
    max_wall_clock_seconds: Optional[float] = None,
    tool_call_timeout_seconds: Optional[float] = None,
    stock_scope: Optional[StockScope] = None,
    research_deadline: Optional[float] = None,
    reusable_reads: Optional[dict[str, Callable[[str, dict[str, Any], str], bool]]] = None,
) -> RunLoopResult:
    """Execute the ReAct LLM ↔ tool loop.

    This is the *single shared implementation* of the agent execution loop.
    Both the legacy ``AgentExecutor`` and any future multi-agent runner
    should delegate here.

    Args:
        messages: The initial message list (system + user + optional history).
                  **Mutated in-place** — tool results are appended.
        tool_registry: Registry of callable tools.
        llm_adapter: LLM backend (handles multi-provider fallback).
        max_steps: Maximum number of LLM round-trips.
        progress_callback: Optional callback receiving progress dicts.
        thinking_labels: Override map of tool_name → friendly label.
        max_wall_clock_seconds: Optional overall timeout budget for the loop.
        tool_call_timeout_seconds: Optional timeout for one parallel tool batch.
        reusable_reads: Explicitly allowed read-only tools. Cached within this loop only.
        research_deadline: Absolute monotonic deadline for planning/tools; the last
            round uses remaining report time without tools. None preserves existing behavior.

    Returns:
        A :class:`RunLoopResult` with the final content, stats, and the
        (mutated) messages list.
    """
    from src.core.research_run import current_research, parent_cancel_check
    research_run = current_research.get()
    labels = thinking_labels or _THINKING_TOOL_LABELS
    tool_decls = tool_registry.to_openai_tools()

    start_time = time.monotonic()
    tool_calls_log: List[Dict[str, Any]] = []
    non_retriable_tool_results: Dict[str, str] = {}
    read_cache: dict[str, str] = {}
    fingerprint_key = secrets.token_bytes(32) if reusable_reads else b""
    total_tokens = 0
    provider_used = ""
    models_used: List[str] = []

    for step in range(max_steps):
        if research_run is not None and (research_run.stop_reason or research_run.remaining() <= 0):
            research_run.stop(research_run.stop_reason or "report_budget")
            return RunLoopResult(success=False, error=research_run.reason_text, messages=messages,
                                 total_steps=step, tool_calls_log=tool_calls_log)
        remaining_timeout = _remaining_timeout_seconds(
            start_time, max_wall_clock_seconds
        )
        timeout_exhausted = remaining_timeout is not None and remaining_timeout <= 0
        budget_guard_triggered = (
            not timeout_exhausted
            and remaining_timeout is not None
            and step > 0
            and remaining_timeout <= MIN_STEP_BUDGET_S
        )
        if timeout_exhausted or budget_guard_triggered:
            if budget_guard_triggered:
                logger.warning(
                    "Agent budget too low for step %d (%.1fs remaining, min %.1fs)",
                    step + 1,
                    remaining_timeout,
                    MIN_STEP_BUDGET_S,
                )
                return _build_budget_guard_result(
                    start_time=start_time,
                    step=step,
                    tool_calls_log=tool_calls_log,
                    total_tokens=total_tokens,
                    provider_used=provider_used,
                    models_used=models_used,
                    messages=messages,
                    remaining_timeout_s=(
                        remaining_timeout if remaining_timeout is not None else 0.0
                    ),
                    min_step_budget_s=MIN_STEP_BUDGET_S,
                )

            if remaining_timeout is not None and remaining_timeout <= 0:
                logger.warning("Agent timed out before step %d", step + 1)
            return _build_timeout_result(
                start_time=start_time,
                max_wall_clock_seconds=float(max_wall_clock_seconds)
                if max_wall_clock_seconds is not None
                else 0.0,
                step=step,
                tool_calls_log=tool_calls_log,
                total_tokens=total_tokens,
                provider_used=provider_used,
                models_used=models_used,
                messages=messages,
            )

        logger.info("Agent step %d/%d", step + 1, max_steps)

        # --- progress: thinking ---
        if progress_callback:
            if not tool_calls_log:
                thinking_msg = "正在制定分析路径..."
            else:
                last_tool = tool_calls_log[-1].get("tool", "")
                label = labels.get(last_tool, last_tool)
                # issue #174 复审：按共享终态如实措辞——失败/超时的调用不得
                # 在下一步被宣布为「已完成」。
                last_status = tool_calls_log[-1].get("status")
                if last_status == "failed":
                    thinking_msg = f"「{label}」未完成（失败），继续深入分析..."
                elif last_status == "timeout":
                    thinking_msg = f"「{label}」未完成（超时），继续深入分析..."
                elif last_status == "cancelled":
                    thinking_msg = f"「{label}」未完成（已取消），继续深入分析..."
                elif last_status == "partial":
                    thinking_msg = f"「{label}」部分完成，继续深入分析..."
                else:
                    thinking_msg = f"「{label}」已完成，继续深入分析..."
            progress_callback(
                {"type": "thinking", "step": step + 1, "message": thinking_msg}
            )

        # --- LLM call ---
        finalizing = research_deadline is not None and (
            # Do not spend the remaining writing window on a near-expired tool round.
            research_deadline - time.monotonic() <= (MIN_STEP_BUDGET_S if step > 0 else 0.0)
            or step == max_steps - 1
        )
        call_timeout = remaining_timeout
        if finalizing:
            messages.append({"role": "user", "content": "资料阶段已结束。仅用已有证据输出最终结果，缺失信息如实注明，不再调用工具。"})
        elif research_deadline is not None:
            research_remaining = max(0.0, research_deadline - time.monotonic())
            call_timeout = min(call_timeout, research_remaining) if call_timeout is not None else research_remaining
        llm_started = time.monotonic()
        logger.info("Agent LLM step %d started, remaining=%.2fs", step + 1, remaining_timeout if remaining_timeout is not None else -1.0)
        # Per-call usage persistence for attributed entries happens inside the
        # adapter now, so runner and text entries cannot double-record.
        with attempt_scope(ENTRY_AGENT, f"step{step + 1}", stock_code=attempt_stock_code.get()):
            response = llm_adapter.call_with_tools(
                messages,
                [] if finalizing else tool_decls,
                timeout=call_timeout,
            )
        logger.info("Agent LLM step %d finished in %.2fs, provider=%s", step + 1, time.monotonic() - llm_started, response.provider)
        provider_used = response.provider
        total_tokens += (response.usage or {}).get("total_tokens", 0)
        m = getattr(response, "model", "") or response.provider
        if m and m != "error":
            models_used.append(m)

        if research_run is not None and research_run.stop_reason:
            return RunLoopResult(success=False, error=research_run.reason_text, messages=messages,
                                 total_steps=step + 1, tool_calls_log=tool_calls_log,
                                 total_tokens=total_tokens, provider=provider_used, models_used=models_used)
        remaining_timeout = _remaining_timeout_seconds(
            start_time, max_wall_clock_seconds
        )
        if remaining_timeout is not None and remaining_timeout <= 0:
            logger.warning("Agent timed out after LLM call at step %d", step + 1)
            return _build_timeout_result(
                start_time=start_time,
                max_wall_clock_seconds=float(max_wall_clock_seconds)
                if max_wall_clock_seconds is not None
                else 0.0,
                step=step + 1,
                tool_calls_log=tool_calls_log,
                total_tokens=total_tokens,
                provider_used=provider_used,
                models_used=models_used,
                messages=messages,
            )

        finish_reason = getattr(response, "finish_reason", None)
        failure = None
        if finish_reason in {"length", "content_filter"}:
            failure = f"Model response incomplete: {finish_reason}"
        elif finalizing and response.tool_calls:
            failure = "Model requested tools after research closed"
        if failure:
            return RunLoopResult(success=False, error=failure, messages=messages,
                                 total_steps=step + 1, tool_calls_log=tool_calls_log,
                                 total_tokens=total_tokens, provider=provider_used, models_used=models_used)
        if response.tool_calls:
            # ---- tool execution branch ----
            logger.info(
                "Agent requesting %d tool call(s): %s",
                len(response.tool_calls),
                [tc.name for tc in response.tool_calls],
            )

            # Append assistant message (with tool_calls) to history
            assistant_msg: Dict[str, Any] = {
                "role": "assistant",
                "content": response.content,
                "_trace_provider": response.provider,
                "_trace_model": m,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "name": tc.name,
                        "arguments": tc.arguments,
                        **(
                            {"provider_specific_fields": tc.provider_specific_fields}
                            if tc.provider_specific_fields
                            else {}
                        ),
                        **(
                            {"thought_signature": tc.thought_signature}
                            if tc.thought_signature is not None
                            else {}
                        ),
                    }
                    for tc in response.tool_calls
                ],
            }
            if getattr(response, "deployment_scope", None):
                assistant_msg["_dsa_deployment"] = response.deployment_scope
            if response.reasoning_content is not None:
                assistant_msg["reasoning_content"] = response.reasoning_content
            if response.provider_blocks:
                assistant_msg["provider_blocks"] = response.provider_blocks
            messages.append(assistant_msg)

            # Execute tools (parallel when > 1)
            effective_tool_timeout = tool_call_timeout_seconds
            if remaining_timeout is not None:
                effective_tool_timeout = min(
                    remaining_timeout,
                    tool_call_timeout_seconds
                    if tool_call_timeout_seconds and tool_call_timeout_seconds > 0
                    else remaining_timeout,
                )
            if research_deadline is not None:
                research_remaining = max(0.0, research_deadline - time.monotonic())
                effective_tool_timeout = min(effective_tool_timeout, research_remaining) if effective_tool_timeout is not None else research_remaining
            if effective_tool_timeout is not None and effective_tool_timeout <= 0:
                tool_results: List[_ToolExecutionResult] = [
                    {"tc": tc, "result_str": json.dumps({"error": "Research budget exhausted", "timeout": True})}
                    for tc in response.tool_calls
                ]
            else:
                tool_results = _execute_tools(
                    response.tool_calls,
                    tool_registry,
                    step + 1,
                    progress_callback,
                    tool_calls_log,
                    non_retriable_tool_results,
                    tool_wait_timeout_seconds=effective_tool_timeout,
                    reusable_reads=reusable_reads, read_cache=read_cache, fingerprint_key=fingerprint_key,
                    stock_scope=stock_scope,
                )

            # Append tool results preserving original call order
            tc_order = {tc.id: i for i, tc in enumerate(response.tool_calls)}
            tool_results.sort(key=lambda x: tc_order.get(x["tc"].id, 0))
            for tr in tool_results:
                messages.append(
                    {
                        "role": "tool",
                        "name": tr["tc"].name,
                        "tool_call_id": tr["tc"].id,
                        "content": tr["result_str"],
                    }
                )

            # issue #124/#174 复审收尾：专项独立作用域内父取消经窄回调在工具
            # 批次后、下一次模型调用前核对——已停止的 run 不再进入适配器
            # （真实准入会把停止轮转成通用 provider=error，ResearchStopped
            # 必须从正常 runner 边界权威传播）。普通深研 scope 该回调为空，
            # 停止由顶部 research_run 门处理，此处零行为变化。
            parent_check = parent_cancel_check.get()
            if parent_check is not None:
                parent_check()

            remaining_timeout = _remaining_timeout_seconds(
                start_time, max_wall_clock_seconds
            )
            if remaining_timeout is not None and remaining_timeout <= 0:
                logger.warning(
                    "Agent timed out after tool execution at step %d", step + 1
                )
                return _build_timeout_result(
                    start_time=start_time,
                    max_wall_clock_seconds=float(max_wall_clock_seconds)
                    if max_wall_clock_seconds is not None
                    else 0.0,
                    step=step + 1,
                    tool_calls_log=tool_calls_log,
                    total_tokens=total_tokens,
                    provider_used=provider_used,
                    models_used=models_used,
                    messages=messages,
                )

        else:
            # ---- final answer branch ----
            logger.info(
                "Agent completed in %d steps (%.1fs, %d tokens)",
                step + 1,
                time.monotonic() - start_time,
                total_tokens,
            )
            if progress_callback:
                progress_callback(
                    {
                        "type": "generating",
                        "step": step + 1,
                        "message": "正在生成最终分析...",
                    }
                )

            final_content = response.content or ""
            is_error = response.provider == "error"

            return RunLoopResult(
                success=not is_error and bool(final_content),
                content=final_content if not is_error else "",
                tool_calls_log=tool_calls_log,
                total_steps=step + 1,
                total_tokens=total_tokens,
                provider=provider_used,
                models_used=models_used,
                error=final_content if is_error else None,
                messages=messages,
            )

    # Max steps exceeded
    logger.warning("Agent hit max steps (%d)", max_steps)
    return RunLoopResult(
        success=False,
        content="",
        tool_calls_log=tool_calls_log,
        total_steps=max_steps,
        total_tokens=total_tokens,
        provider=provider_used,
        models_used=models_used,
        error=f"Agent exceeded max steps ({max_steps}). Try increasing AGENT_MAX_STEPS if analysis tasks are complex.",
        messages=messages,
    )


# ============================================================
# Internal tool execution
# ============================================================


def _execute_tools(
    tool_calls: List[ToolCall],
    tool_registry: ToolRegistry,
    step: int,
    progress_callback: Optional[Callable[..., Any]],
    tool_calls_log: List[Dict[str, Any]],
    non_retriable_tool_results: Optional[Dict[str, str]] = None,
    tool_wait_timeout_seconds: Optional[float] = None,
    stock_scope: Optional[StockScope] = None,
    reusable_reads: Optional[dict[str, Callable[[str, dict[str, Any], str], bool]]] = None,
    read_cache: Optional[dict[str, str]] = None,
    fingerprint_key: bytes = b"",
) -> List[_ToolExecutionResult]:
    """Execute one or more tool calls, returning ordered result dicts.

    Single tools run inline; multiple tools run in parallel threads.
    """

    from src.patches.eastmoney_patch import eastmoney_patch, request_deadline
    from src.core.research_run import ResearchStopped, completion_tracker, current_research

    if tool_wait_timeout_seconds is not None:
        eastmoney_patch(budget_only=True)
    batch_deadline = time.monotonic() + tool_wait_timeout_seconds if tool_wait_timeout_seconds is not None else None

    # ZhuLinsen 14460e7e: one leader per exact key, one reply per call ID.
    # Never collapse exchange suffixes or combine calls across loop boundaries.
    keys: dict[int, str] = {}
    leaders: dict[str, ToolCall] = {}
    followers: dict[int, list[ToolCall]] = {}
    if reusable_reads and read_cache is not None and fingerprint_key:
        for tc in tool_calls:
            if tc.name not in reusable_reads:
                continue
            try:
                raw = json.dumps([tc.name, tc.arguments], sort_keys=True, allow_nan=False)
            except (TypeError, ValueError):
                continue
            key = hmac.digest(fingerprint_key, raw.encode(), "sha256").hex()
            keys[id(tc)] = key
            leader = leaders.setdefault(key, tc)
            if leader is not tc:
                followers.setdefault(id(leader), []).append(tc)

    def record_reply(tc: ToolCall, result_str: str) -> None:
        results.append({"tc": tc, "result_str": result_str})
        key = keys.get(id(tc))
        if key is None or read_cache is None:
            return
        entry = tool_calls_log[-1]
        entry["argument_fingerprint"] = key[:24]
        if (entry["status"] == "success" and not entry["cached"] and reusable_reads
                and reusable_reads[tc.name](tc.name, tc.arguments, result_str)):
            read_cache[key] = result_str
        for follower in followers.get(id(tc), []):
            tool_calls_log.append({**entry, "arguments": follower.arguments, "duration": 0.0, "cached": True})
            results.append({"tc": follower, "result_str": result_str})
            if progress_callback:
                event = {"type": "tool_done", "step": step, "tool": follower.name,
                         "call_id": follower.id, "success": entry["success"], "duration": 0.0,
                         "status": entry["status"], "cached": True}
                message = _tool_terminal_message(entry["status"], result_str)
                if message:
                    event["message"] = message
                progress_callback(event)

    def _exec_single(
        tc_item: ToolCall,
    ) -> tuple[ToolCall, str, bool, float, bool, Optional[Dict[str, Any]], str]:
        from src.agent.tools.registry import ToolNotFoundError
        from src.core.research_run import ResearchStopped, parent_cancel_check

        t0 = time.monotonic()
        cache_key = _build_tool_cache_key(tc_item.name, tc_item.arguments)
        guard_result = _guard_tool_stock_scope(
            tool_registry, tc_item.name, tc_item.arguments, stock_scope
        )
        if guard_result is not None:
            dur = round(time.monotonic() - t0, 2)
            result_str = serialize_tool_result(guard_result)
            if cache_key and non_retriable_tool_results is not None:
                non_retriable_tool_results[cache_key] = result_str
            logger.warning(
                "Tool '%s' blocked by stock scope: requested=%s expected=%s allowed=%s",
                tc_item.name,
                guard_result.get("requested_stock_code"),
                guard_result.get("expected_stock_code"),
                guard_result.get("allowed_stock_codes"),
            )
            return tc_item, result_str, False, dur, False, guard_result, "failed"

        if (
            cache_key
            and non_retriable_tool_results is not None
            and cache_key in non_retriable_tool_results
        ):
            dur = round(time.monotonic() - t0, 2)
            logger.info(
                "Tool '%s' skipped via non-retriable cache", tc_item.name,
            )
            # 缓存只存放非重试失败结果，命中即终态失败（issue #174）。
            return (
                tc_item,
                non_retriable_tool_results[cache_key],
                False,
                dur,
                True,
                None,
                "failed",
            )

        # Independent-specialty tool admission (issue #124): the parent run
        # is not on current_research here, so the same narrow callback the
        # model admission uses gates each real tool dispatch. A cancel that
        # lands while a tool-call response returns stops outbound fetches.
        try:
            check = parent_cancel_check.get()
            if check is not None:
                check()
        except ResearchStopped as stopped:
            # 准入边界即父已取消（pre-admission）：本次调用从未开始，按既有
            # 契约零供应商出站、结构化取消/预算终态随结果返回，不上抛
            # （issue #124 回归收尾；in-flight 停止仍由外层等待路径权威上抛，
            # 阻断其后的模型/适配器派发）。
            result_str, status, _ = _stopped_tool_outcome(stopped)
            dur = round(time.monotonic() - t0, 2)
            return tc_item, result_str, False, dur, False, None, status
        try:
            token = request_deadline.set(batch_deadline)
            try:
                if batch_deadline is not None and time.monotonic() >= batch_deadline:
                    raise TimeoutError("Tool batch deadline exhausted")
                key = keys.get(id(tc_item))
                if key and read_cache is not None and key in read_cache:
                    return tc_item, read_cache[key], True, 0.0, True, None, "success"
                res = tool_registry.execute(tc_item.name, **tc_item.arguments)
            finally:
                request_deadline.reset(token)
            res_str = serialize_tool_result(res)
            # issue #174：正常返回也要按生产者契约定终态——结构化失败
            # （顶层 error / success=False / 失败 status）不再是成功；
            # 显式部分成功契约保留已验证部分；空列表/零行仍为成功。
            status = classify_tool_result(res)
            ok = status != "failed"
            if (
                cache_key
                and non_retriable_tool_results is not None
                and _is_non_retriable_tool_result(res)
            ):
                non_retriable_tool_results[cache_key] = res_str
        except ResearchStopped:
            # issue #174：取消/预算停止不得降级为工具失败终态；
            # 由 _execute_tools 统一发出 cancelled/timeout 终态后传播。
            raise
        except ToolNotFoundError as e:
            # 本地注册表协议答复（请求名 + 可用名清单，无外部数据），
            # 原样进入模型侧结果供纠错；公共终态文案仍走白名单。
            res_str = json.dumps({"error": str(e), "retriable": False})
            ok = False
            status = "failed"
            logger.warning("Tool '%s' not found in registry", tc_item.name)
        except Exception as e:
            # issue #174 复审：非结构化异常的模型侧结果也用固定安全文案，
            # 原始异常串（供应商/凭据/输入）不进入 outbound tool message；
            # 已知 scope guard 与生产者结构化契约形状不受影响。
            res_str = json.dumps({"error": "Tool execution failed"})
            ok = False
            status = "failed"
            logger.warning("Tool '%s' failed: %s", tc_item.name, e)
        dur = round(time.monotonic() - t0, 2)
        return tc_item, res_str, ok, dur, False, None, status

    results: List[_ToolExecutionResult] = []

    if len(tool_calls) == 1:
        tc = tool_calls[0]
        if progress_callback:
            progress_callback(
                {"type": "tool_start", "step": step, "tool": tc.name, "call_id": tc.id}
            )
        batch_t0 = time.monotonic()
        abandoned = False
        stop_message = ""
        stop_exc: Optional[ResearchStopped] = None
        research_run = current_research.get()
        if (tool_wait_timeout_seconds and tool_wait_timeout_seconds > 0) or research_run is not None:
            # 与并行路径一致：run 在位时经 wait_for 轮询，取消/预算停止
            # 才能在等待循环内被观察，未完成调用各得一个终态（issue #174）。
            pool = ThreadPoolExecutor(max_workers=1)
            ctx = contextvars.copy_context()
            try:
                future = pool.submit(ctx.run, _exec_single, tc)
                if (tracker := completion_tracker()) is not None:  # 在途跟踪（见 completion_tracker）
                    tracker(future)
                try:
                    _, result_str, success, dur, cached, guard_result, status = (
                        research_run.wait_for(future, tool_wait_timeout_seconds) if research_run is not None
                        else future.result(timeout=tool_wait_timeout_seconds)
                    )
                except ResearchStopped as stopped:
                    # issue #174：取消/预算停止各得可读终态，不得误报为超时。
                    abandoned = True
                    future.cancel()
                    result_str, status, stop_message = _stopped_tool_outcome(stopped)
                    success = False
                    dur = round(time.monotonic() - batch_t0, 2)
                    cached = False
                    guard_result = None
                    stop_exc = stopped
                except FuturesTimeoutError:
                    abandoned = True
                    future.cancel()
                    timeout_label = f"{tool_wait_timeout_seconds:.2f}s"
                    logger.warning(
                        "Tool '%s' timed out after %s at step %d",
                        tc.name,
                        timeout_label,
                        step,
                    )
                    result_str = json.dumps(
                        {
                            "error": f"Tool execution timed out after {timeout_label}",
                            "timeout": True,
                        }
                    )
                    success = False
                    status = "timeout"
                    dur = round(tool_wait_timeout_seconds, 2)
                    cached = False
                    guard_result = None
            finally:
                pool.shutdown(wait=not abandoned, cancel_futures=abandoned)
        else:
            try:
                _, result_str, success, dur, cached, guard_result, status = _exec_single(tc)
            except ResearchStopped as stopped:
                # 无等待超时配置时取消同样发生在直接执行路径（issue #174）。
                result_str, status, stop_message = _stopped_tool_outcome(stopped)
                success = False
                dur = round(time.monotonic() - batch_t0, 2)
                cached = False
                guard_result = None
                stop_exc = stopped
        if progress_callback:
            done_event: Dict[str, Any] = {
                "type": "tool_done",
                "step": step,
                "tool": tc.name,
                "success": success,
                "duration": dur,
                "call_id": tc.id,
                "status": status,
            }
            if cached:
                done_event["cached"] = True
            message = stop_message or _tool_terminal_message(status, result_str)
            if message:
                done_event["message"] = message
            progress_callback(done_event)
        log_entry = {
            "step": step,
            "tool": tc.name,
            "arguments": tc.arguments,
            "success": success,
            "status": status,
            "duration": dur,
            "result_length": len(result_str),
            "result": result_str,
            "cached": cached,
        }
        if tool_wait_timeout_seconds and tool_wait_timeout_seconds > 0 and not success:
            try:
                if json.loads(result_str).get("timeout") is True:
                    log_entry["timeout"] = True
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        if status == "cancelled":
            log_entry["cancelled"] = True
        if guard_result is not None:
            log_entry.update(
                {
                    "guarded": True,
                    "expected_stock_code": guard_result.get("expected_stock_code"),
                    "requested_stock_code": guard_result.get("requested_stock_code"),
                    "allowed_stock_codes": guard_result.get("allowed_stock_codes", []),
                }
            )
        tool_calls_log.append(log_entry)
        record_reply(tc, result_str)
        if stop_exc is not None:
            # 已开始调用已拿到终态后，按既有契约把停止传播给上层（issue #174）。
            raise stop_exc
    else:
        for tc in tool_calls:
            if progress_callback:
                progress_callback(
                    {"type": "tool_start", "step": step, "tool": tc.name, "call_id": tc.id}
                )

        pool = ThreadPoolExecutor(max_workers=min(len(tool_calls), 5))
        timeout_triggered = False
        batch_t0 = time.monotonic()
        futures: Dict[Any, Any] = {}
        pending: Set[Any] = set()
        raising_future: Optional[Any] = None
        try:
            futures = {
                pool.submit(contextvars.copy_context().run, _exec_single, tc): tc
                for tc in tool_calls
                if id(tc) not in keys or leaders[keys[id(tc)]] is tc
            }
            if (tracker := completion_tracker()) is not None:  # 在途跟踪（见 completion_tracker）
                for future in futures:
                    tracker(future)
            pending = set(futures)
            research_run = current_research.get()
            completed_futures = (
                research_run.completed(futures, tool_wait_timeout_seconds) if research_run is not None
                else as_completed(futures, timeout=tool_wait_timeout_seconds if tool_wait_timeout_seconds and tool_wait_timeout_seconds > 0 else None)
            )
            for future in completed_futures:
                pending.discard(future)
                # issue #174 复审：记录当前处理的 future——若 future.result()
                # 自身抛出 ResearchStopped（工具在派发后检测到取消），触发
                # 调用已不在 pending 里，except 分支仍须为它补发终态。
                raising_future = future
                tc_item, result_str, success, dur, cached, guard_result, status = (
                    future.result()
                )
                raising_future = None
                if progress_callback:
                    done_event: Dict[str, Any] = {
                        "type": "tool_done",
                        "step": step,
                        "tool": tc_item.name,
                        "success": success,
                        "duration": dur,
                        "call_id": tc_item.id,
                        "status": status,
                    }
                    if cached:
                        done_event["cached"] = True
                    message = _tool_terminal_message(status, result_str)
                    if message:
                        done_event["message"] = message
                    progress_callback(done_event)
                log_entry = {
                    "step": step,
                    "tool": tc_item.name,
                    "arguments": tc_item.arguments,
                    "success": success,
                    "status": status,
                    "duration": dur,
                    "result_length": len(result_str),
                    "result": result_str,
                    "cached": cached,
                }
                # 预准入取消经正常完成路径返回时，与停止路径同一日志标记。
                if status == "cancelled":
                    log_entry["cancelled"] = True
                if guard_result is not None:
                    log_entry.update(
                        {
                            "guarded": True,
                            "expected_stock_code": guard_result.get(
                                "expected_stock_code"
                            ),
                            "requested_stock_code": guard_result.get(
                                "requested_stock_code"
                            ),
                            "allowed_stock_codes": guard_result.get(
                                "allowed_stock_codes", []
                            ),
                        }
                    )
                tool_calls_log.append(log_entry)
                record_reply(tc_item, result_str)
        except ResearchStopped as stopped:
            # issue #174：取消/预算停止时，每个已开始调用在离开前各得一个
            # 终态；迟到完成不再被等待，也不得成为证据。触发调用（result()
            # 处抛出者）已移出 pending，这里一并补发。
            timeout_triggered = True
            stop_result_str, stop_status, stop_reason_text = _stopped_tool_outcome(stopped)
            stop_cancelled = stop_status == "cancelled"
            batch_dur = round(time.monotonic() - batch_t0, 2)
            stopped_pairs: list[tuple[Any, Any]] = []
            if raising_future is not None and raising_future in futures:
                stopped_pairs.append((raising_future, futures[raising_future]))
            stopped_pairs.extend(
                (future, tc_item)
                for future, tc_item in futures.items()
                if future in pending and future is not raising_future
            )
            logger.warning(
                "Tool batch stopped (%s) at step %d; %d call(s) marked %s",
                stop_reason_text,
                step,
                len(stopped_pairs),
                stop_status,
            )
            for future, tc_item in stopped_pairs:
                future.cancel()
                if progress_callback:
                    progress_callback(
                        {
                            "type": "tool_done",
                            "step": step,
                            "tool": tc_item.name,
                            "success": False,
                            "duration": batch_dur,
                            "call_id": tc_item.id,
                            "status": stop_status,
                            "message": stop_reason_text,
                        }
                    )
                tool_calls_log.append(
                    {
                        "step": step,
                        "tool": tc_item.name,
                        "arguments": tc_item.arguments,
                        "success": False,
                        "status": stop_status,
                        "duration": batch_dur,
                        "result_length": len(stop_result_str),
                        "result": stop_result_str,
                        "cached": False,
                        **({"cancelled": True} if stop_cancelled else {"timeout": True}),
                    }
                )
                record_reply(tc_item, stop_result_str)
            raise
        except FuturesTimeoutError:
            timeout_triggered = True
            timeout_label = (
                f"{tool_wait_timeout_seconds:.2f}s"
                if tool_wait_timeout_seconds is not None
                else "the configured limit"
            )
            logger.warning(
                "Tool batch timed out after %s at step %d", timeout_label, step
            )
            for future, tc_item in futures.items():
                if future in pending:
                    future.cancel()
                    result_str = json.dumps(
                        {
                            "error": f"Tool execution timed out after {timeout_label}",
                            "timeout": True,
                        }
                    )
                    if progress_callback:
                        progress_callback(
                            {
                                "type": "tool_done",
                                "step": step,
                                "tool": tc_item.name,
                                "success": False,
                                "duration": round(tool_wait_timeout_seconds or 0.0, 2),
                                "call_id": tc_item.id,
                                "status": "timeout",
                                "message": "工具执行超时",
                            }
                        )
                    tool_calls_log.append(
                        {
                            "step": step,
                            "tool": tc_item.name,
                            "arguments": tc_item.arguments,
                            "success": False,
                            "status": "timeout",
                            "duration": round(tool_wait_timeout_seconds or 0.0, 2),
                            "result_length": len(result_str),
                            "result": result_str,
                            "cached": False,
                            "timeout": True,
                        }
                    )
                    record_reply(tc_item, result_str)
        finally:
            pool.shutdown(wait=not timeout_triggered, cancel_futures=timeout_triggered)

    return results
