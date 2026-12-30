"""Task-local Responses adapter for the existing research exploration loop."""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

from src.agent.llm_adapter import (
    LLMResponse, LLMToolAdapter, _aggregate_stream, _collect_native_stream,
)
from src.agent.runner import _build_tool_cache_key
from src.config import Config
from src.core.research_run import ResearchStopped, current_research
from src.llm.analysis_transport import _research_entry, _research_stream
from src.llm.attempt import refine_attempt_parse_error
from src.llm.native_transport import (
    NativeAuthenticationError, NativeRateLimitError, NativeStreamStopRequested, NativeTimeoutError,
    NativeTransportError, stream_stop_probe_scope,
)


def _unique_fields(fields: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous nested JSON before a tool can see a last-key-wins value."""
    result = dict(fields)
    if len(fields) != len(result):
        raise ValueError("Duplicate tool argument")
    return result


class _OutputOrder:
    """Capture only positions and replay fields lost in provider-neutral stream deltas."""

    def __init__(self) -> None:
        self.items: dict[int, dict[str, Any]] = {}
        self.completed: set[int] = set()
        self.fragments: list[dict[str, Any]] = []

    def observe(self, event: dict[str, Any], kind: str) -> None:
        """Reconcile streamed items with late terminal ciphertext in output order."""
        if kind in ("response.output_item.added", "response.output_item.done"):
            item = event.get("item")
            index = event.get("output_index")
            final = kind.endswith(".done")
            if isinstance(item, dict) and item.get("type") == "function_call":
                if final or item.get("arguments"):
                    self.fragments.append(dict(index=index, final=final, text=item.get("arguments")))
            self._record(index, item, final=final)
        elif kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
            final = kind.endswith(".done")
            self.fragments.append(dict(
                index=event.get("output_index"), id=event.get("item_id"), call_id=event.get("call_id"),
                name=event.get("name"), final=final, text=event.get("arguments" if final else "delta"),
            ))
        elif kind == "response.completed":
            response = event.get("response") or {}
            if "output" in response:
                # A removed or replaced item cannot be replayed into the next turn.
                output = response["output"]
                if not isinstance(output, list) or any(
                    i >= len(output) or not isinstance(output[i], dict) or output[i].get("type") != slot["type"]
                    for i, slot in self.items.items()
                ):
                    raise ValueError("Conflicting terminal output")
                self.completed.clear()
                for index, item in enumerate(output):
                    self._record(index, item)

    def _record(self, index: Any, item: Any, *, final: bool = True) -> None:
        """Require stable identities, leaving argument delta assembly to upstream."""
        if not isinstance(item, dict) or item.get("type") not in ("function_call", "reasoning"):
            return
        if type(index) is not int or index < 0:
            raise ValueError("Invalid output position")
        if final and item["type"] == "function_call":
            if (item.get("status") not in (None, "completed") or not item.get("arguments")
                    or not item.get("call_id") or not item.get("name")):
                raise ValueError("Incomplete function item")
            self.completed.add(index)
        slot = self.items.setdefault(index, {})
        for key in ("type", "id", "call_id", "name", "encrypted_content", "arguments"):
            value = item.get(key)
            if value is None or value == "" or (not final and key == "arguments"):
                continue
            # Luna updates the encrypted snapshot between added, done and completed.
            if not isinstance(value, str) or (key != "encrypted_content" and key in slot and slot[key] != value):
                raise ValueError("Conflicting Responses item")
            slot[key] = value

    def _check_fragments(self) -> None:
        """Cross-check even deltas buffered or suppressed by the upstream decoder."""
        offsets: dict[int, int] = {}
        finished: set[int] = set()
        for part in self.fragments:
            index = part["index"]
            if index is None:
                # Early deltas can precede their item. Resolve only after the final identities are known.
                key = "id" if part.get("id") else "call_id"
                matches = [i for i in self.completed if part.get(key) and self.items[i].get(key) == part[key]]
                if len(matches) != 1:
                    raise ValueError("Unbound argument fragment")
                index = matches[0]
            if type(index) is not int or index not in self.completed:
                raise ValueError("Unfinished argument fragment")
            item = self.items[index]
            if any(part.get(k) is not None and part[k] != item.get(k) for k in ("id", "call_id", "name")):
                raise ValueError("Conflicting argument identity")
            text = part["text"]
            if part["final"]:
                if text != item["arguments"]:
                    raise ValueError("Conflicting final arguments")
                finished.add(index)
            else:
                start = offsets.get(index, 0)
                if index in finished or not isinstance(text, str) or not item["arguments"].startswith(text, start):
                    raise ValueError("Conflicting argument delta")
                offsets[index] = start + len(text)

    def validate(
        self, reply: LLMResponse, tools: list[dict[str, Any]], used: set[str], reasoning: dict[str, str | None],
    ) -> list[dict[str, Any]]:
        """Validate the whole batch before the runner can execute any member."""
        self._check_fragments()
        schemas = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
        calls = {call.id: call for call in reply.tool_calls}
        blocks: list[dict[str, Any]] = []
        raw = {tc.id: tc.function.arguments for tc in reply.raw.choices[0].message.tool_calls}
        for index in sorted(self.items):
            item = self.items[index]
            if item["type"] == "reasoning":
                rid = item.get("id")
                if rid:
                    if rid in reasoning:
                        if reasoning[rid] != item.get("encrypted_content"):
                            raise ValueError("Conflicting reasoning identity")
                        continue
                    reasoning[rid] = item.get("encrypted_content")
                if item.get("encrypted_content"):
                    blocks.append({k: item[k] for k in ("type", "id", "encrypted_content") if k in item})
                continue
            cid = item.get("call_id", "")
            call = calls.pop(cid, None)
            if (index not in self.completed or not call or cid in used
                    or call.name not in schemas or call.name != item.get("name")):
                raise ValueError("Unpaired or unauthorized tool call")
            args = item["arguments"]
            schema = dict(schemas[call.name], additionalProperties=False)
            if (args != raw[cid] or json.loads(args, object_pairs_hook=_unique_fields) != call.arguments
                    or not Draft202012Validator(schema).is_valid(call.arguments)):
                raise ValueError("Invalid tool arguments")
            blocks.append(dict(type="function_call", call_id=cid, name=call.name, arguments=args))
        if calls:
            raise ValueError("Missing tool identity")
        return blocks


class ResponsesExploration(LLMToolAdapter):
    """One exploration task. Private replay data never enters runner messages."""

    def __init__(self, config: Config, *, max_output_tokens: int) -> None:
        super().__init__(config)
        self._entry = _research_entry(config)
        self._budget = max_output_tokens
        self._history: list[dict[str, Any]] | None = None
        self._prefix: list[dict[str, Any]] = []
        self._run = current_research.get()
        self._blocks: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        self._used: set[str] = set()
        self._operations: set[str] = set()

    def _history_for_request(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pair results through the existing converter, then attach only this task's ordered items."""
        if self._history is None:
            self._history = messages
        if (messages is not self._history or self._run is not current_research.get()
                or messages[:len(self._prefix)] != self._prefix or _research_entry(self._config) != self._entry):
            raise ValueError("Exploration scope changed")
        converted = self._convert_messages(messages, deployment_scope="responses")
        if len(converted) != len(messages):
            raise ValueError("Unmatched or duplicate tool result")
        pending = list(self._blocks)
        for original, msg in zip(messages, converted):
            if not isinstance(msg.get("content"), (str, type(None))) or original.get("provider_blocks"):
                raise ValueError("Unexpected private history")
            if msg["role"] == "assistant" and msg.get("tool_calls"):
                ids = tuple(tc["id"] for tc in msg["tool_calls"])
                if not pending or ids != pending.pop(0) or len(ids) != len(original["tool_calls"]):
                    raise ValueError("Unrecognized tool round")
                blocks = self._blocks[ids]
                expected = {b["call_id"]: b for b in blocks if b["type"] == "function_call"}
                for tc in original["tool_calls"]:
                    item = expected[tc["id"]]
                    if tc["name"] != item["name"] or tc["arguments"] != json.loads(item["arguments"]):
                        raise ValueError("Tool call changed")
                msg["provider_blocks"] = blocks
        if pending:
            raise ValueError("Incomplete tool results")
        self._prefix = deepcopy(messages)
        return converted

    def call_with_tools(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
        provider: str | None = None, timeout: float | None = None,
    ) -> LLMResponse:
        """Run one authorized round with no parameter, provider or account retry."""
        order = _OutputOrder()
        try:
            history = self._history_for_request(messages)
            with stream_stop_probe_scope(self._stream_stop_check):
                stream = _research_stream(
                    self._config, self._entry, history, self._budget, tools=tools,
                    timeout=timeout, observe=order.observe,
                )
                try:
                    chunks, finish, usage = _collect_native_stream(stream, self._run)
                finally:
                    stream.close()
        except ResearchStopped:
            raise
        except NativeAuthenticationError:
            return LLMResponse(provider="error", content="Responses authorization denied")
        except NativeRateLimitError:
            return LLMResponse(provider="error", content="Responses rate limited")
        except NativeTimeoutError:
            return LLMResponse(provider="error", content="Responses timeout")
        except (NativeTransportError, NativeStreamStopRequested, ValueError, KeyError, TypeError):
            return LLMResponse(provider="error", content="Responses request failed")
        if finish not in ("stop", "tool_calls"):
            return LLMResponse(provider="error", content="Incomplete Responses stream", finish_reason=finish)
        try:
            reply = self._parse_litellm_response(
                _aggregate_stream(chunks, finish), self._entry.alias,
                model_list=self._config.research_deployments, stream_raw_usage=usage,
            )
            reasoning = {
                block["id"]: block["encrypted_content"]
                for previous in self._blocks.values() for block in previous
                if block["type"] == "reasoning" and block.get("id")
            }
            blocks = order.validate(reply, tools, self._used, reasoning)
            if reply.tool_calls:
                operations = {_build_tool_cache_key(tc.name, tc.arguments) for tc in reply.tool_calls}
                if None in operations or len(operations) != len(reply.tool_calls) or operations & self._operations:
                    raise ValueError("Repeated tool operation")
                self._operations.update(key for key in operations if key is not None)
                ids = tuple(tc.id for tc in reply.tool_calls)
                self._blocks[ids] = blocks
                self._used.update(ids)
            elif not (reply.content or "").strip():
                raise ValueError("Missing text")
            reply.raw = reply.reasoning_content = None
            reply.provider_blocks = []
            return reply
        except (ValueError, TypeError, KeyError):
            refine_attempt_parse_error()
            return LLMResponse(provider="error", content="Invalid Responses tool or text output")


class ReportResponses:
    """Pinned dual-track deployment. Only individual exploration loops own private history."""

    def __init__(self, config: Config) -> None:
        from src.llm.analysis_transport import _deployment_id, _preflight_entry

        entry = _research_entry(config)
        effort = _preflight_entry(entry)
        self._config = config
        self.scope = "dual_responses_" + _deployment_id(entry, {"stream": True})
        self.route = {"api_surface": "responses", "model": entry.wire_model, "reasoning_effort": effort}

    def new_exploration(self, max_output_tokens: int = 8192) -> ResponsesExploration:
        """Give each parallel dimension a separate conversation and tool ledger."""
        return ResponsesExploration(self._config, max_output_tokens=max_output_tokens)

    def call_text(
        self, messages: list[dict[str, Any]], *, temperature: float | None = None,
        timeout: float | None = None, max_tokens: int | None = None,
    ) -> LLMResponse:
        """One independent text round. Responses reasoning does not use Chat sampling settings."""
        adapter = self.new_exploration() if max_tokens is None else self.new_exploration(max_tokens)
        return adapter.call_with_tools(messages, [], timeout=timeout)
